(() => {
  const KEY = "__CHAT2API_VOICE_LIVE_MAIN_V2__";
  if (globalThis[KEY]) return;

  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
  const LIVE_AV_SYNC_BUFFER_SECONDS = 0.16;
  const LIVE_AV_SYNC_REBASE_SECONDS = 0.25;
  const live = {
    requestId: null,
    sessionId: null,
    prepared: false,
    inputNextAt: 0,
    inputSources: new Set(),
    inputSpeaking: false,
    inputLastSoundAt: 0,
    inputSpeechTimer: null,
    remoteContext: null,
    remoteSource: null,
    remoteProcessor: null,
    remoteTrack: null,
    remoteResampler: null,
    remoteSink: null,
    remoteWatchTimer: null,
    inputQueue: Promise.resolve(),
    inputQueued: 0,
    speaking: false,
    responseId: null,
    lastSoundAt: 0,
    suppressed: false,
    seq: 0,
  };
  globalThis[KEY] = live;

  const base = () => globalThis.__CHAT2API_VOICE_MAIN_V1__ || null;
  const post = (type, data = {}) => window.postMessage({
    source: "chat2api-main",
    type,
    request_id: live.requestId,
    session_id: live.sessionId,
    ...data,
  }, "*");

  function decodeBase64(value) {
    const raw = atob(String(value || ""));
    const bytes = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i += 1) bytes[i] = raw.charCodeAt(i);
    return bytes;
  }

  function encodeBase64(bytes) {
    let binary = "";
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
    return btoa(binary);
  }

  function pcm16ToFloat(bytes) {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const output = new Float32Array(Math.floor(bytes.byteLength / 2));
    for (let i = 0; i < output.length; i += 1) output[i] = view.getInt16(i * 2, true) / 32768;
    return output;
  }

  // Resample remote WebRTC audio continuously. Rounding each 2048-sample
  // callback independently drifts at non-integer ratios (for example 44.1 kHz
  // to 24 kHz), so preserve the fractional source position and boundary sample.
  function resampleStream(input, sourceRate, targetRate, state) {
    if (!input || !input.length || !Number.isFinite(sourceRate) ||
        !Number.isFinite(targetRate) || sourceRate <= 0 || targetRate <= 0 ||
        !state || typeof state !== "object") return new Float32Array();
    if (sourceRate === targetRate) return new Float32Array(input);
    if (state.sourceRate !== sourceRate || state.targetRate !== targetRate) {
      state.sourceRate = sourceRate;
      state.targetRate = targetRate;
      state.pending = new Float32Array(0);
      state.position = 0;
    }
    const pending = state.pending instanceof Float32Array ? state.pending : new Float32Array(0);
    const combined = new Float32Array(pending.length + input.length);
    combined.set(pending, 0);
    combined.set(input, pending.length);
    let position = Math.max(0, Number(state.position) || 0);
    const step = sourceRate / targetRate;
    const output = [];
    while (position + 1 < combined.length) {
      const index = Math.floor(position);
      const fraction = position - index;
      output.push(combined[index] * (1 - fraction) + combined[index + 1] * fraction);
      position += step;
    }
    const drop = Math.max(0, Math.floor(position) - 1);
    state.pending = combined.slice(drop);
    state.position = position - drop;
    return Float32Array.from(output);
  }

  function floatToPcm16Bytes(input) {
    const bytes = new Uint8Array(input.length * 2);
    const view = new DataView(bytes.buffer);
    for (let i = 0; i < input.length; i += 1) {
      const sample = Math.max(-1, Math.min(1, input[i]));
      view.setInt16(i * 2, sample < 0 ? Math.round(sample * 32768) : Math.round(sample * 32767), true);
    }
    return bytes;
  }

  function rmsOf(samples) {
    if (!samples.length) return 0;
    let sum = 0;
    for (let i = 0; i < samples.length; i += 1) sum += samples[i] * samples[i];
    return Math.sqrt(sum / samples.length);
  }

  function updateInputSpeech(samples) {
    const now = Date.now();
    const audible = rmsOf(samples) > 0.012;
    if (audible) {
      live.inputLastSoundAt = now;
      if (!live.inputSpeaking) {
        live.inputSpeaking = true;
        post("voice.live.input.speech_started");
      }
    }
  }

  function startInputSpeechTimer() {
    clearInterval(live.inputSpeechTimer);
    live.inputSpeechTimer = setInterval(() => {
      if (!live.prepared || !live.inputSpeaking || !live.inputLastSoundAt) return;
      if (Date.now() - live.inputLastSoundAt < 600) return;
      live.inputSpeaking = false;
      live.inputLastSoundAt = 0;
      post("voice.live.input.speech_stopped");
    }, 120);
  }

  function stopInputSpeechTimer() {
    clearInterval(live.inputSpeechTimer);
    live.inputSpeechTimer = null;
    if (live.inputSpeaking) post("voice.live.input.speech_stopped");
    live.inputSpeaking = false;
    live.inputLastSoundAt = 0;
  }

  async function waitForSyntheticMic(timeoutMs = 12000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const state = base();
      if (state?.micContext && state?.micDestination) {
        try {
          await state.micContext.resume();
        } catch (error) {
          throw new Error("ChatGPT Voice synthetic microphone AudioContext could not resume: " + String(error?.message || error));
        }
        if (typeof state.micContext.state === "string" && state.micContext.state !== "running") {
          throw new Error("ChatGPT Voice synthetic microphone AudioContext is not running (" + state.micContext.state + ")");
        }
        const micTracks = state.micDestination.stream?.getAudioTracks?.();
        if (Array.isArray(micTracks) &&
            (!micTracks.length || micTracks.some(track => track.readyState === "ended"))) {
          throw new Error("ChatGPT Voice synthetic microphone track is no longer live");
        }
        return state;
      }
      await delay(40);
    }
    throw new Error("ChatGPT Voice synthetic microphone did not become ready");
  }

  async function pushInput(encoded, sourceRate = 16000, sequence = null, timestampMs = null) {
    if (!live.prepared || !encoded) return;
    const ownerRequestId = live.requestId;
    const state = await waitForSyntheticMic();
    if (!live.prepared || live.requestId !== ownerRequestId ||
        state.requestId !== ownerRequestId) return;
    const bytes = decodeBase64(encoded);
    if (bytes.byteLength < 2) return;
    const samples = pcm16ToFloat(bytes);
    updateInputSpeech(samples);
    const context = state.micContext;
    const buffer = context.createBuffer(1, samples.length, Number(sourceRate || 16000));
    buffer.copyToChannel(samples, 0);
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(state.micDestination);
    const earliest = context.currentTime + 0.025;
    let startAt;
    const hasClock = Number.isSafeInteger(sequence) && sequence >= 0
      && Number.isSafeInteger(timestampMs) && timestampMs >= 0;
    if (hasClock) {
      let clock = state.liveAVClock;
      if (!clock || clock.requestId !== ownerRequestId) {
        clock = {
          requestId:ownerRequestId,
          clientOriginMs:timestampMs,
          audioOriginSec:context.currentTime + LIVE_AV_SYNC_BUFFER_SECONDS,
          lastAudioSequence:-1,
          lastAudioTimestampMs:-1,
          audioScheduledUntil:0,
          rebaseCount:0,
        };
        state.liveAVClock = clock;
      }
      if (sequence <= clock.lastAudioSequence || timestampMs <= clock.lastAudioTimestampMs) {
        return; // Duplicate/out-of-order PCM must not move the shared media clock.
      }
      const targetStart = clock.audioOriginSec + (timestampMs - clock.clientOriginMs) / 1000;
      startAt = Math.max(earliest,live.inputNextAt || earliest,targetStart);
      const lateBy = startAt - targetStart;
      if (lateBy > LIVE_AV_SYNC_REBASE_SECONDS) {
        // Network jitter can make a frame arrive after its ideal playback slot.
        // Rebase both tracks together instead of building an ever-growing queue.
        clock.audioOriginSec += lateBy;
        clock.rebaseCount += 1;
        startAt = Math.max(earliest,live.inputNextAt || startAt);
      }
      clock.lastAudioSequence = sequence;
      clock.lastAudioTimestampMs = timestampMs;
      clock.audioScheduledUntil = startAt + buffer.duration;
    } else {
      // Backward-compatible fallback for older Workers that do not forward
      // the audio frame clock. New clients always use the shared-clock path.
      startAt = Math.max(earliest,live.inputNextAt || earliest);
    }
    live.inputNextAt = startAt + buffer.duration;
    live.inputSources.add(source);
    source.onended = () => live.inputSources.delete(source);
    source.start(startAt);
  }

  function newResponseId() {
    try { return `gptlive_${crypto.randomUUID()}`; }
    catch (_) { return `gptlive_${Date.now()}_${Math.random().toString(16).slice(2)}`; }
  }

  function beginRemoteSpeech() {
    if (live.speaking) return;
    live.speaking = true;
    live.responseId = newResponseId();
    live.lastSoundAt = Date.now();
    live.suppressed = false;
    post("voice.live.response.started", { response_id: live.responseId });
  }

  function endRemoteSpeech(reason = "silence") {
    if (!live.speaking || !live.responseId) return;
    const responseId = live.responseId;
    live.speaking = false;
    live.responseId = null;
    live.lastSoundAt = 0;
    post("voice.live.response.stopped", { response_id: responseId, reason });
  }

  async function attachRemoteStream(stream) {
    if (!live.prepared || live.remoteProcessor || !stream) return;
    const ownerRequestId = live.requestId;
    const remoteTrack = typeof stream.getAudioTracks === "function"
      ? stream.getAudioTracks()[0] : stream.tracks?.[0];
    if (!remoteTrack || remoteTrack.kind !== "audio" || remoteTrack.readyState === "ended") return;
    const context = new AudioContext();
    const source = context.createMediaStreamSource(stream);
    const processor = context.createScriptProcessor(2048, 1, 1);
    const sink = context.createGain();
    sink.gain.value = 0;
    source.connect(processor);
    processor.connect(sink).connect(context.destination);
    live.remoteContext = context;
    live.remoteSource = source;
    live.remoteProcessor = processor;
    live.remoteTrack = remoteTrack;
    live.remoteResampler = {
      pending:new Float32Array(0),
      position:0,
      sourceRate:context.sampleRate,
      targetRate:24000,
    };
    live.remoteSink = sink;
    remoteTrack.addEventListener?.("ended", () => {
      if (live.prepared && live.requestId === ownerRequestId && live.remoteTrack === remoteTrack) {
        cleanupRemote("track_ended", false);
      }
    }, {once:true});
    try {
      await context.resume();
    } catch (error) {
      throw new Error("GPT-Live remote audio AudioContext could not resume: " + String(error?.message || error));
    }
    if (typeof context.state === "string" && context.state !== "running") {
      throw new Error("GPT-Live remote audio AudioContext is not running (" + context.state + ")");
    }
    if (!live.prepared || live.requestId !== ownerRequestId ||
        live.remoteProcessor !== processor || live.remoteTrack !== remoteTrack) return;

    processor.onaudioprocess = event => {
      if (!live.prepared || live.requestId !== ownerRequestId ||
          live.remoteProcessor !== processor || live.remoteTrack !== remoteTrack) return;
      const samples = event.inputBuffer.getChannelData(0);
      const rms = rmsOf(samples);
      const now = Date.now();
      const audible = rms > 0.0055;
      if (audible) {
        if (!live.speaking) beginRemoteSpeech();
        live.lastSoundAt = now;
      }
      if (live.speaking && !audible && live.lastSoundAt && now - live.lastSoundAt > 900) {
        endRemoteSpeech("silence");
        live.suppressed = false;
        return;
      }
      if (!live.speaking || live.suppressed || !live.responseId) return;
      const pcm = floatToPcm16Bytes(resampleStream(samples, context.sampleRate, 24000, live.remoteResampler));
      if (!pcm.byteLength) return;
      live.seq += 1;
      post("voice.live.audio", {
        response_id: live.responseId,
        seq: live.seq,
        sample_rate: 24000,
        pcm_base64: encodeBase64(pcm),
      });
    };
    post("voice.live.remote.ready", { sample_rate: context.sampleRate });
  }

  function watchRemoteTrack() {
    clearInterval(live.remoteWatchTimer);
    live.remoteWatchTimer = setInterval(() => {
      if (!live.prepared) return;
      const state = base();
      // Track identity can change after WebRTC renegotiation. Keep the current
      // processor attached only while it owns the current live audio track.
      const track = state?.requestId === live.requestId ? state.remoteTrack : null;
      if (live.remoteProcessor) {
        if (track === live.remoteTrack && track?.readyState !== "ended") return;
        cleanupRemote(track === live.remoteTrack ? "track_ended" : "track_replaced", false);
      }
      // The live bridge MUST consume the actual WebRTC remote track.
      // Waiting for state.recorder.stream deadlocks: response-only recording
      // is intentionally never armed during a bidirectional live session.
      if (!track || track.kind !== "audio" || track.readyState === "ended") return;
      attachRemoteStream(new MediaStream([track]))
        .catch(error => post("voice.live.error", { error: String(error?.message || error) }));
    }, 80);
  }

  function cleanupRemote(reason = "session_stop", stopWatcher = true) {
    if (stopWatcher) {
      clearInterval(live.remoteWatchTimer);
      live.remoteWatchTimer = null;
    }
    try {
      if (live.remoteProcessor) live.remoteProcessor.onaudioprocess = null;
      live.remoteProcessor?.disconnect();
    } catch (_) {}
    try { live.remoteSource?.disconnect(); } catch (_) {}
    try { live.remoteSink?.disconnect(); } catch (_) {}
    try { live.remoteContext?.close(); } catch (_) {}
    live.remoteProcessor = null;
    live.remoteSource = null;
    live.remoteTrack = null;
    live.remoteResampler = null;
    live.remoteSink = null;
    live.remoteContext = null;
    if (live.speaking) endRemoteSpeech(reason);
  }

  function reset() {
    const previousRequestId = live.requestId;
    const previousVoiceState = base();
    if (previousVoiceState?.liveAVClock?.requestId === previousRequestId) {
      previousVoiceState.liveAVClock = null;
    }
    live.prepared = false;
    live.suppressed = false;
    live.inputNextAt = 0;
    live.inputQueue = Promise.resolve();
    live.inputQueued = 0;
    stopInputSpeechTimer();
    for (const source of [...live.inputSources]) {
      try { source.stop(); } catch (_) {}
    }
    live.inputSources.clear();
    cleanupRemote();
    live.requestId = null;
    live.sessionId = null;
  }

  window.addEventListener("message", event => {
    if (event.source !== window || event.data?.source !== "chat2api-isolated") return;
    const message = event.data;
    if (message.type === "voice.live.recovery.probe") {
      const current=base();
      const active=Boolean(live.prepared && live.requestId===message.request_id &&
        live.sessionId===message.session_id && current?.requestId===live.requestId);
      post("voice.live.recovery.status",{
        active,probe_id:String(message.probe_id||"").slice(0,80),
      });
    } else if (message.type === "voice.live.prepare") {
      reset();
      live.requestId = message.request_id || null;
      live.sessionId = message.session_id || null;
      live.prepared = true;
      live.inputNextAt = 0;
      live.seq = 0;
      startInputSpeechTimer();
      watchRemoteTrack();
      post("voice.live.prepared");
    } else if (message.type === "voice.live.audio.push" && message.request_id === live.requestId) {
      // Preserve WebSocket PCM frame order across asynchronous AudioContext
      // resume/decode operations. Reject a jammed queue rather than allow
      // unbounded buffers to build up when the browser audio graph stalls.
      if (live.inputQueued >= 100) {
        post("voice.live.error", { error: "Live microphone audio queue exceeded 100 frames" });
        return;
      }
      const ownerRequestId = live.requestId;
      live.inputQueued += 1;
      live.inputQueue = live.inputQueue
        .then(() => live.prepared && live.requestId === ownerRequestId
          ? pushInput(message.pcm_base64, Number(message.sample_rate || 16000), message.sequence, message.timestamp_ms)
          : undefined)
        .catch(error => post("voice.live.error", { error: String(error?.message || error) }))
        .finally(() => { if (live.requestId === ownerRequestId) live.inputQueued -= 1; });
    } else if (message.type === "voice.live.cancel" && message.request_id === live.requestId) {
      live.suppressed = true;
      if (live.responseId) {
        const responseId = live.responseId;
        endRemoteSpeech("client_cancel");
        post("voice.live.response.interrupted", { response_id: responseId, reason: "client_cancel" });
      }
    } else if (message.type === "voice.live.stop" && message.request_id === live.requestId) {
      // reset() emits response.stopped synchronously when an answer is still
      // playing. Acknowledge only after that final event has been posted so
      // the isolated-world bridge can drain it before session.closed.
      const requestId = live.requestId;
      const sessionId = live.sessionId;
      reset();
      post("voice.live.stopped", { request_id: requestId, session_id: sessionId });
    }
  });
})();
