/* Browser-side Chat2API GPT-Live client for Web Chat. */
(() => {
  "use strict";

  const INPUT_RATE = 16000;
  const OUTPUT_RATE = 24000;
  const MAX_VIDEO_FRAME_BYTES = 2 * 1024 * 1024;
  const MAX_VIDEO_TOTAL_BYTES = 64 * 1024 * 1024;
  const MAX_VIDEO_FRAMES = 300;
  const VIDEO_FRAME_INTERVAL_MS = 200;
  // The Broker allows up to 5 seconds for the Worker to drain its final
  // interruption snapshot. Leave network/terminal-delivery margin before the
  // browser gives up and closes the public WebSocket.
  const SESSION_CLOSE_TIMEOUT_MS = 8000;
  const SESSION_READY_TIMEOUT_MS = 90000;
  const SESSION_CREATE_TIMEOUT_MS = 20000;
  const VIDEO_UPLOAD_TIMEOUT_MS = 15000;
  const HEARTBEAT_INTERVAL_MS = 20000;
  const HEARTBEAT_TIMEOUT_MS = 40000;
  const DEFAULT_SESSION_INSTRUCTIONS = "请用自然、清晰、简洁的中文与用户进行实时语音对话。需要时结合用户提供的摄像头画面回答。";
  const MAX_SESSION_INSTRUCTIONS_CHARS = 4000;
  const MAX_SESSION_CONTEXT_CHARS = 8000;

  function sliceCodePoints(value, start, end) {
    return Array.from(String(value || "")).slice(start, end).join("");
  }

  function resamplePcm16(input, inputRate, outputRate = INPUT_RATE) {
    if (!input || typeof input.length !== "number" || !Number.isFinite(inputRate) ||
        !Number.isFinite(outputRate) || inputRate < outputRate || outputRate < 8000 ||
        outputRate > 48000) {
      throw new TypeError("Invalid PCM resampling input");
    }
    const count = Math.floor(input.length * outputRate / inputRate);
    if (!count) return new ArrayBuffer(0);
    const buffer = new ArrayBuffer(count * 2);
    const view = new DataView(buffer);
    const ratio = inputRate / outputRate;
    for (let index = 0; index < count; index += 1) {
      const start = Math.floor(index * ratio);
      const end = Math.min(input.length, Math.max(start + 1, Math.floor((index + 1) * ratio)));
      let sum = 0;
      for (let sample = start; sample < end; sample += 1) sum += input[sample];
      const value = Math.max(-1, Math.min(1, sum / (end - start)));
      view.setInt16(index * 2, value < 0 ? value * 0x8000 : value * 0x7fff, true);
    }
    return buffer;
  }

  function encodePcm16(samples) {
    const buffer = new ArrayBuffer(samples.length * 2);
    const view = new DataView(buffer);
    for (let index = 0; index < samples.length; index += 1) {
      const value = Math.max(-1,Math.min(1,samples[index]));
      view.setInt16(index * 2,value < 0 ? value * 0x8000 : value * 0x7fff,true);
    }
    return buffer;
  }

  // Keep the fractional input position and one previous sample across audio
  // callbacks. Stateless per-buffer rounding otherwise accumulates clock drift.
  function resamplePcm16Stream(input,inputRate,state,outputRate = INPUT_RATE) {
    if (!input || typeof input.length !== "number" || !state ||
        !Number.isFinite(inputRate) || inputRate < outputRate ||
        outputRate < 8000 || outputRate > 48000) {
      throw new TypeError("Invalid streaming PCM resampling input");
    }
    const pending = state.pending instanceof Float32Array ? state.pending : new Float32Array(0);
    const combined = new Float32Array(pending.length + input.length);
    combined.set(pending,0);
    combined.set(input,pending.length);
    let position = Math.max(0,Number(state.position) || 0);
    const step = inputRate / outputRate;
    const output = [];
    while (position + 1 < combined.length) {
      const index = Math.floor(position);
      const fraction = position - index;
      output.push(combined[index] * (1 - fraction) + combined[index + 1] * fraction);
      position += step;
    }
    const drop = Math.max(0,Math.floor(position) - 1);
    state.pending = combined.slice(drop);
    state.position = position - drop;
    return encodePcm16(output);
  }

  function decodePcm16(buffer) {
    if (!(buffer instanceof ArrayBuffer) || buffer.byteLength % 2 !== 0) return null;
    const view = new DataView(buffer);
    const output = new Float32Array(buffer.byteLength / 2);
    for (let index = 0; index < output.length; index += 1) {
      output[index] = view.getInt16(index * 2, true) / 32768;
    }
    return output;
  }

  function arrayBufferToBase64(buffer, encode = value => btoa(value)) {
    const bytes = new Uint8Array(buffer);
    let binary = "";
    for (let offset = 0; offset < bytes.length; offset += 0x8000) {
      binary += String.fromCharCode(...bytes.subarray(offset, Math.min(bytes.length, offset + 0x8000)));
    }
    return encode(binary);
  }

  function create(options = {}) {
    const token = String(options.apiToken || "");
    const sessionEndpoint = String(options.sessionEndpoint || "/v1/audio/realtime/sessions");
    const fileUploadEndpoint = String(options.fileUploadEndpoint || "/v1/files");
    const userKeyId = String(options.userKeyId || "");
    // Web Chat authenticates with its same-origin account cookie. The key
    // ID is an ownership hint, not a bearer credential; Mode 2 still needs one.
    const webChatSession = sessionEndpoint === "/api/user/chat/voice-session";
    const webChatFiles = fileUploadEndpoint === "/api/user/chat/files";
    const instructions = sliceCodePoints(String(options.instructions || DEFAULT_SESSION_INSTRUCTIONS).trim(),0,MAX_SESSION_INSTRUCTIONS_CHARS);
    const context = sliceCodePoints(String(options.context || "").trim(),0,MAX_SESSION_CONTEXT_CHARS);
    const beforeConnect = typeof options.beforeConnect === "function" ? options.beforeConnect : null;
    const fetcher = options.fetcher || window.fetch.bind(window);
    const WebSocketImpl = options.WebSocketImpl || window.WebSocket;
    const AudioContextImpl = options.AudioContextImpl || window.AudioContext || window.webkitAudioContext;
    const mediaDevices = options.mediaDevices || window.navigator?.mediaDevices;
    const location = options.location || window.location;
    const onEvent = typeof options.onEvent === "function" ? options.onEvent : () => {};
    const onState = typeof options.onState === "function" ? options.onState : () => {};
    const timers = options.timers || window;
    const clock = typeof options.now === "function"
      ? options.now
      : () => (typeof window.performance?.now === "function" ? window.performance.now() : Date.now());

    let socket = null;
    let audioContext = null;
    let audioContextStateListener = null;
    let microphoneStream = null;
    let microphoneSource = null;
    let microphoneProcessor = null;
    let silentGain = null;
    let cameraStream = null;
    let cameraTimer = null;
    let heartbeatTimer = null;
    let heartbeatPending = null;
    let heartbeatSequence = 0;
    let videoElement = null;
    let canvas = null;
    let nextPlaybackTime = 0;
    let activePlaybackSources = new Set();
    let ready = false;
    let started = false;
    let starting = false;
    let stopping = false;
    let cleaned = false;
    let cameraGeneration = 0;
    let cameraStartingGeneration = null;
    let cleanupPromise = null;
    let readyResolve = null;
    let readyReject = null;
    let closeResolve = null;
    let videoPending = false;
    let pendingVideoItemId = "";
    let pendingVideoSequence = -1;
    let pendingVideoTimestampMs = -1;
    let pendingVideoBytes = 0;
    let videoSequence = 0;
    let videoFrameCount = 0;
    let videoFrameBytes = 0;
    let videoModeNoticeSent = false;
    let sessionStartedAt = 0;
    let audioFrameSequence = 0;
    let lastAudioTimestampMs = -1;
    let lastVideoTimestampMs = -1;
    let lastVideoCaptureAt = -Infinity;
    let supportsVideoFrames = false;
    let readyTimeoutId = null;
    let sessionCreateController = null;
    let videoUploadController = null;
    let pendingVideoDispatched = false;
    let closeTimeoutId = null;
    let sessionEpoch = 0;
    let playbackEpoch = 0;
    let stopPromise = null;
    let stopInProgress = false;
    let cleanupComplete = true;

    function monotonicNow() { return clock(); }
    function state(status, detail = "") {
      try { onState(status, detail); } catch {}
    }
    function event(payload) {
      try { onEvent(payload); } catch {}
    }
    function socketOpen() {
      return socket && socket.readyState === WebSocketImpl.OPEN;
    }
    function sendJson(payload) {
      if (!socketOpen()) return false;
      socket.send(JSON.stringify(payload));
      return true;
    }
    function stopPlayback() {
      playbackEpoch += 1;
      nextPlaybackTime = audioContext ? audioContext.currentTime : 0;
      for (const source of activePlaybackSources) {
        try { source.stop(); } catch {}
      }
      activePlaybackSources.clear();
    }
    function failIfAudioContextSuspended() {
      if (!audioContext || cleaned || stopping ||
          typeof audioContext.state !== "string" || audioContext.state === "running") return false;
      const message = "浏览器音频输出上下文已暂停（" + audioContext.state + "），实时语音已停止，请重新连接";
      event({type:"client.error",message});
      if (!ready && readyReject) {
        const reject = readyReject;
        readyReject = null;
        readyResolve = null;
        reject(new Error(message));
      }
      void cleanup();
      return true;
    }
    function playPcm(buffer) {
      if (!audioContext || cleaned || failIfAudioContextSuspended()) return;
      const samples = decodePcm16(buffer);
      if (!samples || !samples.length) return;
      const audio = audioContext.createBuffer(1, samples.length, OUTPUT_RATE);
      audio.copyToChannel(samples, 0);
      const source = audioContext.createBufferSource();
      source.buffer = audio;
      source.connect(audioContext.destination);
      const startAt = Math.max(nextPlaybackTime, audioContext.currentTime + 0.015);
      nextPlaybackTime = startAt + audio.duration;
      activePlaybackSources.add(source);
      source.onended = () => activePlaybackSources.delete(source);
      source.start(startAt);
    }
    function startMicrophonePipeline() {
      if (!microphoneStream || !audioContext || microphoneProcessor) return;
      if (typeof audioContext.createScriptProcessor !== "function") {
        throw new Error("当前浏览器不支持实时音频采集处理器");
      }
      microphoneSource = audioContext.createMediaStreamSource(microphoneStream);
      microphoneProcessor = audioContext.createScriptProcessor(4096, 1, 1);
      const resamplerState = {pending:new Float32Array(0),position:0};
      silentGain = audioContext.createGain();
      silentGain.gain.value = 0;
      microphoneProcessor.onaudioprocess = input => {
        if (!ready || stopping || !socketOpen()) return;
        const channel = input.inputBuffer?.getChannelData?.(0);
        if (!channel || !channel.length) return;
        try {
          const frame = resamplePcm16Stream(channel, audioContext.sampleRate, resamplerState, INPUT_RATE);
          if (frame.byteLength && frame.byteLength <= 64 * 1024) {
            // Audio and camera frames share the same monotonic session clock.
            // Timestamp the first sample in this PCM block, not the callback
            // completion time, so the Worker can schedule both tracks together.
            const frameStartMs = Math.max(0, Math.floor(
              monotonicNow() - sessionStartedAt -
              channel.length / Math.max(1,audioContext.sampleRate) * 1000,
            ));
            const timestampMs = Math.max(lastAudioTimestampMs + 1, frameStartMs);
            const sequence = audioFrameSequence++;
            if (!sendJson({type:"input_audio.timestamp",sequence,timestamp_ms:timestampMs})) return;
            socket.send(frame);
            lastAudioTimestampMs = timestampMs;
          }
        } catch (error) {
          event({type:"client.error",message:String(error?.message || error)});
        }
      };
      microphoneSource.connect(microphoneProcessor);
      microphoneProcessor.connect(silentGain);
      silentGain.connect(audioContext.destination);
    }
    function stopMicrophone() {
      if (microphoneProcessor) {
        microphoneProcessor.onaudioprocess = null;
        try { microphoneProcessor.disconnect(); } catch {}
      }
      if (microphoneSource) {
        try { microphoneSource.disconnect(); } catch {}
      }
      if (silentGain) {
        try { silentGain.disconnect(); } catch {}
      }
      microphoneProcessor = null;
      microphoneSource = null;
      silentGain = null;
      if (microphoneStream) {
        microphoneStream.getTracks().forEach(track => { try { track.stop(); } catch {} });
      }
      microphoneStream = null;
    }
    function stopCamera() {
      // Invalidate a getUserMedia()/play()/frame-upload continuation that is
      // still awaiting permission or I/O. It must not resurrect a stopped camera.
      cameraGeneration += 1;
      videoUploadController?.abort();
      // An unsent frame has no server ACK to wait for. A dispatched frame
      // retains its slot until the matching ACK/error settles its budget.
      if (videoPending && !pendingVideoDispatched) clearPendingVideoFrame();
      if (cameraTimer !== null) timers.clearInterval(cameraTimer);
      cameraTimer = null;
      if (cameraStream) cameraStream.getTracks().forEach(track => { try { track.stop(); } catch {} });
      cameraStream = null;
      if (videoElement) {
        try { videoElement.pause(); } catch {}
        videoElement.srcObject = null;
      }
      state(ready ? "ready" : "idle", "实时视频已停止");
    }
    async function cleanup() {
      if (cleanupPromise) return cleanupPromise;
      if (cleaned) return;
      cleaned = true;
      cleanupComplete = false;
      cleanupPromise = (async () => {
        // A socket may never emit close (e.g. a suspended browser). Settle
        // startup ourselves before cancelling its only remaining timeout.
        const reject = readyReject;
        readyReject = null;
        readyResolve = null;
        if (reject) reject(new Error("GPT-Live startup was cancelled"));
        ready = false;
        started = false;
        stopping = true;
        sessionCreateController?.abort();
        if (heartbeatTimer !== null) timers.clearInterval(heartbeatTimer);
        if (readyTimeoutId !== null) timers.clearTimeout(readyTimeoutId);
        if (closeTimeoutId !== null) timers.clearTimeout(closeTimeoutId);
        heartbeatTimer = null;
        heartbeatPending = null;
        readyTimeoutId = null;
        closeTimeoutId = null;
        stopCamera();
        clearPendingVideoFrame();
        stopMicrophone();
        stopPlayback();
        if (audioContext && audioContextStateListener) {
          try { audioContext.removeEventListener?.("statechange",audioContextStateListener); } catch {}
        }
        audioContextStateListener = null;
        if (audioContext && typeof audioContext.close === "function") {
          try { await audioContext.close(); } catch {}
        }
        audioContext = null;
        if (socket && socket.readyState < WebSocketImpl.CLOSING) {
          try { socket.close(); } catch {}
        }
        if (closeResolve) closeResolve();
        closeResolve = null;
        cleanupComplete = true;
        state("closed");
      })();
      return cleanupPromise;
    }
    function handleJson(payload) {
      if (!payload || typeof payload !== "object") return;
      if (payload.type === "pong") {
        if (heartbeatPending && payload.timestamp === heartbeatPending.id) heartbeatPending = null;
        return;
      }
      if (payload.type === "session.ready") {
        if (cleaned || stopping) {
          // A late ready frame must not resurrect a session that the user has
          // already stopped while the permission/socket handshake was pending.
          try { socket?.close(); } catch {}
          return;
        }
        // Replayed ready events must not shift the camera timestamp origin.
        if (ready || failIfAudioContextSuspended()) return;
        ready = true;
        supportsVideoFrames = Array.isArray(payload.supports) && payload.supports.includes("input_video.frame");
        sessionStartedAt = monotonicNow();
        audioFrameSequence = 0;
        lastAudioTimestampMs = -1;
        if (readyResolve) readyResolve(payload);
        readyResolve = null;
        readyReject = null;
        state("ready", "GPT-Live 已连接");
      } else if (payload.type === "session.closed") {
        event(payload);
        if (closeResolve) closeResolve();
        void cleanup();
        return;
      } else if (payload.type === "input_video.frame.sent") {
        if (payload.item_id === pendingVideoItemId &&
            Number(payload.sequence) === pendingVideoSequence &&
            Number(payload.timestamp_ms) === pendingVideoTimestampMs) {
          videoFrameBytes += pendingVideoBytes;
          clearPendingVideoFrame();
          if (payload.video_track === true && payload.video_track_mode === "web_rtc") {
            state(
              cameraStream ? "camera_ready" : "ready",
              cameraStream
                ? "WebRTC 实时视频轨道已连接（最高 5 FPS，最多 300 帧 / 64 MiB）"
                : "实时视频已停止",
            );
          } else {
            const detail = "当前上游未建立 WebRTC 摄像头轨道，已降级为图片帧输入；处理速度取决于上游";
            state(cameraStream ? "camera_ready" : "ready",cameraStream ? detail : "实时视频已停止");
            if (!videoModeNoticeSent) {
              videoModeNoticeSent = true;
              event({
                type:"client.notice",
                message:detail,
                video_track_mode:"snapshot_fallback",
                video_track_error:String(payload.video_track_error || ""),
              });
            }
          }
        }
      } else if (payload.type === "error") {
        if (payload.item_id && payload.item_id === pendingVideoItemId) {
          // The server releases the corresponding frame slot on every
          // item-scoped error. Keep the browser's frame budget in sync so a
          // retryable Worker timeout does not consume the whole session cap.
          videoFrameCount = Math.max(0,videoFrameCount - 1);
          clearPendingVideoFrame();
          if (payload.retryable !== true) stopCamera();
        }
        event(payload);
      }
      if (payload.type === "input_audio_buffer.speech_started" ||
          payload.type === "response.interrupted") stopPlayback();
      if (payload.type !== "error" && payload.type !== "session.closed") event(payload);
    }
    function handleMessage(message) {
      if (message.data instanceof ArrayBuffer) {
        if (ready && !stopping && !cleaned) playPcm(message.data);
        return;
      }
      if (typeof Blob !== "undefined" && message.data instanceof Blob) {
        const epoch = playbackEpoch;
        const session = sessionEpoch;
        if (!ready || stopping || cleaned) return;
        void message.data.arrayBuffer().then(buffer => {
          if (epoch === playbackEpoch && session === sessionEpoch && ready && !stopping && !cleaned) playPcm(buffer);
        }).catch(() => {});
        return;
      }
      if (typeof message.data !== "string" || message.data.length > 64 * 1024) return;
      try { handleJson(JSON.parse(message.data)); }
      catch { event({type:"client.error",message:"服务端返回了无效的实时语音事件"}); }
    }
    async function start() {
      if (started || starting) return;
      if (stopInProgress || !cleanupComplete) throw new Error("GPT-Live previous session is still closing");
      if (webChatSession) {
        if (!userKeyId || !webChatFiles) throw new Error("Web Chat 语音账户身份或上传端点无效");
      } else if (!token) {
        throw new Error("请先选择一个 API Key");
      }
      if (!mediaDevices || typeof mediaDevices.getUserMedia !== "function") {
        throw new Error("当前浏览器无法访问麦克风");
      }
      if (!WebSocketImpl || !AudioContextImpl) throw new Error("当前浏览器缺少 WebSocket 或 Web Audio 支持");
      starting = true;
      const epoch = ++sessionEpoch;
      cleaned = false;
      cleanupPromise = null;
      stopPromise = null;
      stopping = false;
      socket = null;
      clearPendingVideoFrame();
      cameraStartingGeneration = null;
      videoSequence = 0;
      videoFrameCount = 0;
      videoFrameBytes = 0;
      videoModeNoticeSent = false;
      supportsVideoFrames = false;
      lastVideoTimestampMs = -1;
      lastVideoCaptureAt = -Infinity;
      nextPlaybackTime = 0;
      const cancelled = () => cleaned || stopping;
      const assertNotCancelled = () => {
        if (cancelled()) throw new Error("GPT-Live startup was cancelled");
      };
      state("requesting_microphone", "等待麦克风授权");
      try {
      // Unlock the browser audio graph synchronously from the user's click
      // before any network or permission prompt can consume transient activation.
      audioContext = new AudioContextImpl();
      audioContextStateListener = () => {
        if ((ready || starting) && !stopping && !cleaned) failIfAudioContextSuspended();
      };
      audioContext.addEventListener?.("statechange",audioContextStateListener);
      if (typeof audioContext.resume === "function") await audioContext.resume();
      if (typeof audioContext.state === "string" && audioContext.state !== "running") {
        throw new Error("浏览器音频输出上下文未进入运行状态（" + audioContext.state + "）");
      }
      assertNotCancelled();
      if (beforeConnect) await beforeConnect();
      assertNotCancelled();
      const requestedMicrophoneStream = await mediaDevices.getUserMedia({
        audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:true},
        video:false,
      });
      if (cancelled()) {
        requestedMicrophoneStream?.getTracks?.().forEach(track => { try { track.stop(); } catch {} });
        throw new Error("GPT-Live startup was cancelled");
      }
      microphoneStream = requestedMicrophoneStream;
      const sessionHeaders = {Accept:"application/json"};
      if (token && !webChatSession) sessionHeaders.Authorization = "Bearer " + token;
      if (userKeyId) sessionHeaders["X-Chat2API-User-Key-ID"] = userKeyId;
      const createController = new AbortController();
      sessionCreateController = createController;
      let createTimedOut = false;
      const createTimer = timers.setTimeout(() => {
        createTimedOut = true;
        createController.abort();
      },SESSION_CREATE_TIMEOUT_MS);
      let response, session = {};
      try {
        response = await fetcher(sessionEndpoint, {
          method:"POST",
          credentials:"same-origin",
          headers:sessionHeaders,
          signal:createController.signal,
        });
        assertNotCancelled();
        try { session = await response.json(); }
        catch (error) { if (createController.signal.aborted) throw error; }
        assertNotCancelled();
        if (createController.signal.aborted) throw new Error("Voice session creation aborted");
      } catch (error) {
        if (cancelled()) throw new Error("GPT-Live startup was cancelled");
        if (createTimedOut) throw new Error("创建 GPT-Live 会话超时，请重试");
        throw error;
      } finally {
        timers.clearTimeout(createTimer);
        if (sessionCreateController === createController) sessionCreateController = null;
      }
      if (!response.ok || typeof session.websocket_path !== "string") {
        throw new Error(session.detail || "无法创建 GPT-Live 会话，HTTP " + response.status);
      }
      const pageUrl = new URL(location.href);
      const url = new URL(session.websocket_path, pageUrl);
      if (url.origin !== pageUrl.origin) {
        throw new Error("Live WebSocket must use the same-origin Chat2API endpoint");
      }
      url.protocol = pageUrl.protocol === "https:" ? "wss:" : "ws:";
      assertNotCancelled();
      socket = new WebSocketImpl(url.href);
      const currentSocket = socket;
      const isCurrentSocket = () => socket === currentSocket && sessionEpoch === epoch && !cleaned;
      currentSocket.binaryType = "arraybuffer";
      const readyPromise = new Promise((resolve,reject) => {
        readyResolve = resolve;
        readyReject = reject;
        readyTimeoutId = timers.setTimeout(() => {
          const error=new Error("等待 GPT-Live 就绪超时");
          error.code="GPT_LIVE_TRANSPORT_LOST";error.retryable=true;
          readyReject?.(error);
          readyReject = null;
        },SESSION_READY_TIMEOUT_MS);
        currentSocket.onopen = () => {
          if (!isCurrentSocket()) return;
          if (cancelled()) {
            try { socket.close(); } catch {}
            return;
          }
          socket.send(JSON.stringify({
            type:"session.start",
            model:"gpt-live",
            instructions,
            context,
          }));
        };
        currentSocket.onmessage = message => { if (isCurrentSocket()) handleMessage(message); };
        currentSocket.onerror = () => {
          if (!isCurrentSocket()) return;
          if (readyReject) {
            const error=new Error("GPT-Live WebSocket 连接失败");
            error.code="GPT_LIVE_TRANSPORT_LOST";error.retryable=true;
            readyReject(error);
            readyReject = null;
          }
        };
        currentSocket.onclose = () => {
          if (!isCurrentSocket()) return;
          if (ready && !stopping && !cleaned) {
            event({type:"client.error",code:"GPT_LIVE_TRANSPORT_LOST",retryable:true,
              message:"实时语音连接意外关闭。"});
          }
          if (readyReject) {
            const error=new Error("GPT-Live 连接在就绪前关闭");
            error.code="GPT_LIVE_TRANSPORT_LOST";error.retryable=true;
            readyReject(error);
            readyReject = null;
          }
          if (closeResolve) closeResolve();
          void cleanup();
        };
        const finishReady = readyResolve;
        readyResolve = payload => {
          if (readyTimeoutId !== null) timers.clearTimeout(readyTimeoutId);
          readyTimeoutId = null;
          finishReady(payload);
        };
      });
      await readyPromise;
      assertNotCancelled();
      if (!ready) throw new Error("GPT-Live 会话未能保持连接");
      startMicrophonePipeline();
      heartbeatTimer = timers.setInterval(() => {
        if (cleaned || stopping || !ready) return;
        const at = monotonicNow();
        if (heartbeatPending && at - heartbeatPending.sentAt < HEARTBEAT_TIMEOUT_MS) return;
        try {
          if (!heartbeatPending) {
            const id = ++heartbeatSequence;
            if (sendJson({type:"ping",timestamp:id})) {
              heartbeatPending = {id,sentAt:at};
              return;
            }
          }
        } catch {}
        // No response from the server: stop capture and preserve transcript
        // rather than silently pretending the original upstream call survived.
        event({type:"client.error",code:"GPT_LIVE_TRANSPORT_LOST",retryable:true,
          message:"实时语音连接超时，已停止采集；请重新开始通话以继续。"});
        void cleanup();
      },HEARTBEAT_INTERVAL_MS);
      started = true;
      state("ready","麦克风已连接");
      } catch (error) {
        await cleanup();
        throw error;
      } finally {
        starting = false;
      }
    }
    async function blobBase64(blob) {
      const buffer = await blob.arrayBuffer();
      return arrayBufferToBase64(buffer, value => window.btoa(value));
    }
    function clearPendingVideoFrame() {
      videoPending = false;
      pendingVideoItemId = "";
      pendingVideoSequence = -1;
      pendingVideoTimestampMs = -1;
      pendingVideoBytes = 0;
      pendingVideoDispatched = false;
    }
    function releaseUnsentVideoFrame(itemId,epoch) {
      if (epoch !== sessionEpoch || pendingVideoItemId !== itemId) return;
      clearPendingVideoFrame();
    }
    function cameraCaptureIsCurrent(generation,itemId,epoch) {
      return epoch === sessionEpoch && generation === cameraGeneration &&
        pendingVideoItemId === itemId && ready && !stopping && Boolean(cameraStream);
    }
    async function captureAndSendFrame() {
      if (!ready || stopping || !cameraStream || videoPending || videoFrameCount >= MAX_VIDEO_FRAMES) return;
      const captureGeneration = cameraGeneration;
      const captureEpoch = sessionEpoch;
      const captureAt = monotonicNow();
      if (captureAt - lastVideoCaptureAt < VIDEO_FRAME_INTERVAL_MS) return;
      const width = Number(videoElement?.videoWidth || 0);
      const height = Number(videoElement?.videoHeight || 0);
      if (!width || !height) return;
      lastVideoCaptureAt = captureAt;
      videoPending = true;
      const sequence = videoSequence++;
      const itemId = "webchat-video-" + sequence;
      pendingVideoItemId = itemId;
      pendingVideoSequence = sequence;
      try {
        const scale = Math.min(1,1280 / width,720 / height);
        const targetWidth = Math.max(1,Math.round(width * scale));
        const targetHeight = Math.max(1,Math.round(height * scale));
        canvas = canvas || window.document.createElement("canvas");
        canvas.width = targetWidth;
        canvas.height = targetHeight;
        const context = canvas.getContext("2d",{alpha:false});
        context.drawImage(videoElement,0,0,targetWidth,targetHeight);
        let blob = await new Promise(resolve => canvas.toBlob(resolve,"image/jpeg",0.72));
        if (!cameraCaptureIsCurrent(captureGeneration,itemId,captureEpoch)) {
          releaseUnsentVideoFrame(itemId,captureEpoch);
          return;
        }
        if (!blob) throw new Error("无法编码摄像头画面");
        if (blob.size > MAX_VIDEO_FRAME_BYTES) {
          blob = await new Promise(resolve => canvas.toBlob(resolve,"image/jpeg",0.48));
          if (!cameraCaptureIsCurrent(captureGeneration,itemId,captureEpoch)) {
            releaseUnsentVideoFrame(itemId,captureEpoch);
            return;
          }
        }
        if (!blob || blob.size > MAX_VIDEO_FRAME_BYTES) throw new Error("摄像头画面超过 2 MiB 限制");
        if (videoFrameBytes + blob.size > MAX_VIDEO_TOTAL_BYTES) {
          releaseUnsentVideoFrame(itemId,captureEpoch);
          event({type:"client.notice",message:"已达到本次实时视频总数据量上限，实时视频已停止"});
          stopCamera();
          return;
        }
        pendingVideoBytes = blob.size;
        const timestampMs = Math.max(
          lastVideoTimestampMs + 1,
          Math.floor(captureAt - sessionStartedAt),
        );
        lastVideoTimestampMs = timestampMs;
        pendingVideoTimestampMs = timestampMs;
        const dataBase64 = await blobBase64(blob);
        if (!cameraCaptureIsCurrent(captureGeneration,itemId,captureEpoch)) {
          releaseUnsentVideoFrame(itemId,captureEpoch);
          return;
        }
        const uploadHeaders = {
          "Content-Type":"application/json",
          "X-Chat2API-Source":"web-chat",
        };
        if (token && !webChatSession) uploadHeaders.Authorization = "Bearer " + token;
        if (userKeyId) uploadHeaders["X-Chat2API-User-Key-ID"] = userKeyId;
        const uploadController = new AbortController();
        videoUploadController = uploadController;
        let uploadTimedOut = false;
        const uploadTimer = timers.setTimeout(() => {
          uploadTimedOut = true;
          uploadController.abort();
        },VIDEO_UPLOAD_TIMEOUT_MS);
        let upload, file = {};
        try {
          upload = await fetcher(fileUploadEndpoint, {
            method:"POST",
            credentials:"same-origin",
            headers:uploadHeaders,
            signal:uploadController.signal,
            body:JSON.stringify({
              filename:"webchat-camera-" + sequence + ".jpg",
              mime_type:"image/jpeg",
              data_base64:dataBase64,
              purpose:"vision",
            }),
          });
          if (!cameraCaptureIsCurrent(captureGeneration,itemId,captureEpoch)) {
            releaseUnsentVideoFrame(itemId,captureEpoch);
            return;
          }
          try { file = await upload.json(); }
          catch (error) { if (uploadController.signal.aborted) throw error; }
          if (uploadController.signal.aborted) throw new Error("Video upload aborted");
        } catch (error) {
          if (uploadTimedOut) throw new Error("摄像头画面上传超时，请重新开启摄像头");
          throw error;
        } finally {
          timers.clearTimeout(uploadTimer);
          if (videoUploadController === uploadController) videoUploadController = null;
        }
        if (!cameraCaptureIsCurrent(captureGeneration,itemId,captureEpoch)) {
          releaseUnsentVideoFrame(itemId,captureEpoch);
          return;
        }
        const fileId = String(file.id || "");
        if (!upload.ok || !/^file_[A-Za-z0-9]{8,64}$/.test(fileId)) {
          throw new Error(file.detail || "摄像头画面上传失败");
        }
        if (!sendJson({
          type:"input_video.frame",
          item_id:itemId,
          sequence,
          timestamp_ms:timestampMs,
          file_id:fileId,
          text:"摄像头画面",
        })) throw new Error("实时语音连接已断开");
        pendingVideoDispatched = true;
        videoFrameCount += 1;
        event({type:"input_video.frame.queued",sequence});
        if (videoFrameCount >= MAX_VIDEO_FRAMES) {
          stopCamera();
          event({type:"client.notice",message:"已达到本次语音会话 300 帧上限，实时视频已停止"});
        }
      } catch (error) {
        const stillCurrent = cameraCaptureIsCurrent(captureGeneration,itemId,captureEpoch);
        releaseUnsentVideoFrame(itemId,captureEpoch);
        if (!stillCurrent) return;
        stopCamera();
        event({type:"client.error",message:String(error?.message || error)});
      }
    }
    async function startCamera(targetVideo) {
      if (!ready || stopping || cleaned) throw new Error("请先连接 GPT-Live 语音");
      if (!supportsVideoFrames) throw new Error("当前 Worker 会话不支持实时视频轨道");
      if (videoFrameCount >= MAX_VIDEO_FRAMES) throw new Error("本次语音会话已达到 300 帧上限");
      if (videoPending) throw new Error("上一张摄像头画面尚未得到 Worker 确认，请稍后重试");
      if (cameraStream) return;
      if (cameraStartingGeneration !== null) throw new Error("摄像头权限请求正在进行，请稍后重试");
      if (!mediaDevices || typeof mediaDevices.getUserMedia !== "function") {
        throw new Error("当前浏览器无法访问摄像头");
      }
      if (!targetVideo) throw new Error("摄像头预览元素不可用");
      const generation = ++cameraGeneration;
      cameraStartingGeneration = generation;
      const cancelled = () => generation !== cameraGeneration || stopping || cleaned || !ready;
      state("camera_starting","正在请求摄像头权限");
      videoElement = targetVideo;
      let requestedCameraStream = null;
      try {
        requestedCameraStream = await mediaDevices.getUserMedia({
          video:{facingMode:"environment",width:{ideal:1280},height:{ideal:720}},
          audio:false,
        });
        if (cancelled()) {
          requestedCameraStream.getTracks().forEach(track => { try { track.stop(); } catch {} });
          throw new Error("摄像头启动已取消");
        }
        cameraStream = requestedCameraStream;
        videoElement.srcObject = cameraStream;
        if (typeof videoElement.play === "function") await videoElement.play();
        if (cancelled()) {
          requestedCameraStream.getTracks().forEach(track => { try { track.stop(); } catch {} });
          if (cameraStream === requestedCameraStream) cameraStream = null;
          if (videoElement?.srcObject === requestedCameraStream) videoElement.srcObject = null;
          throw new Error("摄像头启动已取消");
        }
        cameraTimer = timers.setInterval(() => { void captureAndSendFrame(); },VIDEO_FRAME_INTERVAL_MS);
        void captureAndSendFrame();
        state("camera_ready","摄像头已开启（最高 5 FPS，最多 300 帧 / 64 MiB）");
      } catch (error) {
        if (generation === cameraGeneration) stopCamera();
        throw error;
      } finally {
        if (cameraStartingGeneration === generation) cameraStartingGeneration = null;
      }
    }
    function stop() {
      if (stopPromise) return stopPromise;
      stopInProgress = true;
      stopping = true;
      stopPromise = Promise.resolve().then(stopOnce).finally(() => { stopInProgress = false; });
      return stopPromise;
    }
    async function stopOnce() {
      if (!socket || !socketOpen()) {
        await cleanup();
        return;
      }
      stopping = true;
      stopCamera();
      stopMicrophone();
      stopPlayback();
      if (!ready) {
        try { socket.close(); } catch {}
        await cleanup();
        return;
      }
      state("stopping","正在结束实时语音");
      const closed = new Promise(resolve => {
        closeResolve = resolve;
        closeTimeoutId = timers.setTimeout(resolve,SESSION_CLOSE_TIMEOUT_MS);
      });
      sendJson({type:"session.finish"});
      await closed;
      if (socket && socket.readyState < WebSocketImpl.CLOSING) {
        try { socket.close(); } catch {}
      }
      await cleanup();
    }
    return Object.freeze({
      start,
      stop,
      startCamera,
      stopCamera,
      isActive:() => ready && !stopping,
      isCameraActive:() => Boolean(cameraStream),
    });
  }

  window.Chat2APIVoiceClientV1 = Object.freeze({create,resamplePcm16,resamplePcm16Stream,decodePcm16});
})();