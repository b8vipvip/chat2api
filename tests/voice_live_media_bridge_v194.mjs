import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const liveClient = readFileSync("app/chat_voice_client_v1.js", "utf8");
const liveMain = readFileSync("chrome_extension/voice_live_main.js", "utf8");
const liveContent = readFileSync("chrome_extension/content_voice_live.js", "utf8");
const liveText = readFileSync("chrome_extension/content_voice_live_text_v24.js", "utf8");
const voiceMain = readFileSync("chrome_extension/voice_main.js", "utf8");
const liveRouting = readFileSync("chrome_extension/audio_routing_live.js", "utf8");
for (const src of [liveClient, liveMain, liveContent, liveText, voiceMain, liveRouting]) new vm.Script(src);
assert.ok(liveClient.includes('type:"input_audio.timestamp"'), "PCM blocks must carry the browser session clock");
assert.ok(liveClient.includes("frameStartMs"), "PCM timestamps must refer to the first sample in the block");
assert.ok(liveClient.indexOf('sendJson({type:"input_audio.timestamp"') < liveClient.indexOf("socket.send(frame)"), "the audio clock control must precede its paired binary PCM frame");
assert.ok(liveMain.includes("state.remoteTrack"), "stream from actual WebRTC track");
assert.ok(!liveMain.includes("state?.recorder?.stream"), "never wait on an unarmed MediaRecorder");
assert.ok(!liveMain.includes("recorderChunks.splice"), "live stream cannot mutate batch recording");
assert.ok(liveContent.includes('voice.live.remote.ready'), "ready only after PCM processor starts");
assert.ok(liveContent.includes('voice.mic.synthetic'), "ready only after microphone acquisition");
assert.ok(!liveContent.includes("ready when you are"), "generic body text is not Voice UI readiness");
assert.ok(liveText.includes("baselineUsers"), "text receipt needs a real new ChatGPT user turn");
assert.ok(liveText.includes("assertComposerDraftSafe"), "live input must not overwrite a user-owned composer draft");
assert.ok(liveText.includes("sendLiveVideoFrame"), "timestamped camera frames must use the dedicated video-track bridge");
assert.ok(liveText.includes('type: "chat2api.attachment.fetch"'), "the Worker must fetch the owner-scoped frame bytes");
assert.ok(liveText.includes('postMain("voice.live.video.frame"'), "the frame must be delivered into the MAIN-world camera track");
assert.ok(liveText.includes("video_track: true"), "the Broker must acknowledge the frame as track delivery");
assert.ok(liveText.includes('video_track_mode: "web_rtc"'), "the Worker must identify successful WebRTC sender attachment");
assert.ok(liveText.includes('video_track_mode: "snapshot_fallback"'), "unsupported camera controls must be explicitly reported as snapshot fallback");
assert.ok(liveText.includes("active.videoTrackMode = \"snapshot_fallback\""), "unsupported upstream camera controls must retain the safe snapshot fallback");
assert.ok(voiceMain.includes("LIVE_VIDEO_FRAME_RATE = 5"), "the synthetic camera must use a bounded 5 FPS capture rate");
assert.ok(voiceMain.includes("canvas.captureStream(0)"), "the synthetic camera must support timestamp-driven manual frame requests");
assert.ok(voiceMain.includes("state.liveVideoTrack.requestFrame()"), "each camera frame must be captured on the shared audio clock when supported");
assert.ok(liveMain.includes("LIVE_AV_SYNC_BUFFER_SECONDS"), "input PCM must use a bounded A/V jitter buffer");
assert.ok(liveContent.includes("timestamp_ms: message.timestampMs"), "audio clock metadata must reach the MAIN-world audio graph");
assert.ok(liveRouting.includes("timestampMs: message.timestamp_ms"), "the Worker router must preserve audio timestamps");
assert.ok(liveText.includes("received.sync_skew_ms !== null"), "arrival fallback must not be misreported as a measured zero-skew frame");
assert.ok(voiceMain.includes('voice.live.video.sender.attached'), "the bridge must verify that the upstream PeerConnection attached the video track");
assert.ok(voiceMain.includes('voice.live.video.sender.detached'), "replacing the synthetic sender must be observable");
assert.ok(voiceMain.includes('voice.live.video.track.ended'), "an ended synthetic track must be observable");
assert.ok(liveText.includes('item.type === "voice.live.video.sender.detached"'), "a replaced sender must trigger explicit snapshot fallback");
assert.ok(liveText.includes('item.type === "voice.live.video.track.ended"'), "an ended sender must trigger explicit snapshot fallback");
assert.ok(voiceMain.includes("voice.live.video.frame.received"), "the exact frame sequence must be acknowledged after rendering");
const avClockStart=voiceMain.indexOf("  async function waitForLiveAVFrameClock(");
const avClockEnd=voiceMain.indexOf("  async function drawLiveVideoFrame(",avClockStart);
assert.ok(avClockStart>=0 && avClockEnd>avClockStart);
const avClockState={
  requestId:"av-clock-test",
  liveAVClock:{requestId:"av-clock-test",clientOriginMs:100,audioOriginSec:1.0},
  micContext:{currentTime:1.1},
};
const avClockWait=vm.runInNewContext(
  voiceMain.slice(avClockStart,avClockEnd)+"\nwaitForLiveAVFrameClock",
  {state:avClockState,delay:async ms=>{avClockState.micContext.currentTime+=ms/1000;}},
);
const alignedFrame=JSON.parse(JSON.stringify(await avClockWait("av-clock-test",500)));
assert.equal(alignedFrame.mode,"shared_audio_context");
assert.equal(alignedFrame.syncSkewMs,0,
  "video drawing must wait for the timestamp-matched synthetic microphone clock");
const fallbackClockState={requestId:"av-fallback-test",liveAVClock:null,micContext:null};
const avClockFallback=vm.runInNewContext(
  voiceMain.slice(avClockStart,avClockEnd)+"\nwaitForLiveAVFrameClock",
  {state:fallbackClockState,delay:async()=>{}},
);
assert.deepEqual(JSON.parse(JSON.stringify(await avClockFallback("av-fallback-test",500))),
  {mode:"arrival_fallback",syncSkewMs:null});

assert.ok(liveText.includes("videoSenderUnavailable(active)"),
  "sender removal during frame upload or rendering must be rechecked before a positive WebRTC ACK");
assert.ok(liveText.includes("videoFrameMayHaveBeenRendered = true"),
  "a sender-loss race after MAIN-world submission must not duplicate the frame through snapshot fallback");
const senderStateStart = liveText.indexOf("  function latestVideoSenderState(active) {");
const senderStateEnd = liveText.indexOf("  function liveCameraButton()",senderStateStart);
assert.ok(senderStateStart >= 0 && senderStateEnd > senderStateStart);
let senderStateEvents = [{type:"voice.live.video.sender.attached"}];
const senderStateHelpers = vm.runInNewContext(
  liveText.slice(senderStateStart,senderStateEnd)
    + "\n({latestVideoSenderState,videoSenderUnavailable,markVideoSenderUnavailable})",
  {liveMainEvents(){return senderStateEvents;},String,Boolean},
);
const attachedVideoSession = {videoTrackReady:true};
assert.equal(senderStateHelpers.videoSenderUnavailable(attachedVideoSession),false);
senderStateEvents = [
  {type:"voice.live.video.sender.attached"},
  {type:"voice.live.video.sender.detached",reason:"sender-replaced"},
];
assert.equal(senderStateHelpers.videoSenderUnavailable(attachedVideoSession),true,
  "a detach event arriving while the browser uploads a frame must invalidate the sender");
senderStateHelpers.markVideoSenderUnavailable(attachedVideoSession);
assert.equal(attachedVideoSession.videoTrackUnavailable,true);
assert.equal(attachedVideoSession.videoTrackMode,"snapshot_fallback");
assert.equal(attachedVideoSession.videoTrackError,"sender-replaced");
senderStateEvents = [
  {type:"voice.live.video.sender.detached"},
  {type:"voice.live.video.sender.attached"},
];
assert.equal(senderStateHelpers.videoSenderUnavailable(attachedVideoSession),false,
  "a newer verified attachment supersedes an older detach event");
const ensureStart = liveText.indexOf("  async function ensureLiveVideoTrack(active) {");
const ensureEnd = liveText.indexOf("  async function sendLiveVideoFrame(",ensureStart);
const ensureHelpersStart = liveText.indexOf("  function latestVideoSenderState(active) {");
const ensureHelpersEnd = liveText.indexOf("  function liveCameraButton()",ensureHelpersStart);
assert.ok(ensureStart >= 0 && ensureEnd > ensureStart);
assert.ok(ensureHelpersStart >= 0 && ensureHelpersEnd > ensureHelpersStart);
let senderEvents = [
  {type:"voice.live.video.sender.attached"},
  {type:"voice.live.video.sender.detached",reason:"sender-replaced"},
];
const ensureLiveVideoTrack = vm.runInNewContext(
  liveText.slice(ensureHelpersStart,ensureHelpersEnd)
    + "\n" + liveText.slice(ensureStart,ensureEnd)
    + "\nensureLiveVideoTrack",
  {
    assertLiveTurnOwner(){},
    liveMainEvents(){return senderEvents;},
  },
);
const replacedSenderSession = {requestId:"voice-test",videoTrackReady:true};
assert.equal(await ensureLiveVideoTrack(replacedSenderSession),false);
assert.equal(replacedSenderSession.videoTrackUnavailable,true);
assert.equal(replacedSenderSession.videoTrackMode,"snapshot_fallback");
assert.equal(replacedSenderSession.videoTrackError,"sender-replaced");
senderEvents = [
  {type:"voice.live.video.sender.attached"},
  {type:"voice.live.video.track.ended"},
];
const endedTrackSession = {requestId:"voice-test",videoTrackReady:true};
assert.equal(await ensureLiveVideoTrack(endedTrackSession),false);
assert.equal(endedTrackSession.videoTrackUnavailable,true);
senderEvents = [
  {type:"voice.live.video.sender.detached"},
  {type:"voice.live.video.sender.attached"},
];
const reattachedSession = {
  requestId:"voice-test",
  videoTrackReady:false,
  videoTrackUnavailable:true,
  videoTrackMode:"snapshot_fallback",
  videoTrackError:"sender-replaced",
};
assert.equal(await ensureLiveVideoTrack(reattachedSession),true,
  "a newer verified sender attachment must recover a previously unavailable WebRTC track");
assert.equal(reattachedSession.videoTrackUnavailable,false);
assert.equal(reattachedSession.videoTrackMode,"web_rtc");
assert.equal(reattachedSession.videoTrackError,"");
senderEvents = [{type:"voice.live.video.sender.attached",track_state:"ended"}];
const endedSenderSession = {
  requestId:"voice-test",videoTrackReady:false,videoTrackUnavailable:true,
  videoTrackMode:"snapshot_fallback",
};
assert.equal(await ensureLiveVideoTrack(endedSenderSession),false,
  "an attachment event for an already-ended track must not restore WebRTC delivery");
const staleEndedSenderSession = {
  requestId:"voice-test",videoTrackReady:true,videoTrackUnavailable:false,
};
assert.equal(await ensureLiveVideoTrack(staleEndedSenderSession),false,
  "an ended attachment must invalidate a stale ready flag");
assert.equal(staleEndedSenderSession.videoTrackUnavailable,true);
senderEvents = [];
const reattachedAfterHistoryPrune = {
  requestId:"voice-test",
  videoTrackReady:false,
  videoTrackUnavailable:true,
  videoTrackMode:"snapshot_fallback",
  videoSenderState:{
    type:"voice.live.video.sender.attached",
    track_state:"live",
  },
};
assert.equal(await ensureLiveVideoTrack(reattachedAfterHistoryPrune),true,
  "the latest sender state must survive bounded diagnostic-event pruning");
assert.equal(reattachedAfterHistoryPrune.videoTrackUnavailable,false);

assert.ok(liveRouting.includes("videoFrame: message.video_frame || null"), "the Broker must forward frame timestamps to the Worker tab");
assert.ok(liveText.includes("refusing to overwrite it"), "draft conflicts must fail closed");
assert.ok(liveText.includes("const hasNewUserTurn = () =>"), "composer lag must be checked against the new user turn");
assert.ok(liveText.includes("if (!sent && !hasNewUserTurn() && !dispatchedEnter)"),
  "a second Enter must never be sent after ChatGPT already accepted the turn");
assert.ok(liveContent.includes("function latestRoleMessage(role)"), "Voice transcript polling tracks the actual ChatGPT message node");
assert.ok(liveContent.includes("lastUserMessageKey"), "Voice transcript polling remembers the last user message identity");
assert.ok(liveContent.includes("userMessageKey !== state.lastUserMessageKey || userText !== state.lastUserText"),
  "two consecutive identical user utterances must still produce two transcript events");
assert.ok(liveContent.includes("assistantBaselineMessageKey"),
  "each assistant response must capture its own prior-message identity");
assert.ok(liveContent.includes("belongsToCurrentResponse"),
  "a completed response must not reuse the previous assistant turn's text");
assert.ok(liveContent.includes("function assistantTextForResponse(node)"),
  "a reused ChatGPT assistant DOM node must contribute only the new response suffix");
assert.ok(liveContent.includes("waitForMainStop(active"),
  "the isolated-world bridge must wait for main-world shutdown acknowledgement");
assert.ok(liveMain.includes('post("voice.live.stopped"'),
  "the main-world bridge acknowledges after final response stop events");

// Exercise the transcript poller with two distinct ChatGPT user message nodes
// containing the same text. The second utterance must not be deduplicated.
const transcriptIntervals = new Map();
const transcriptEvents = [];
const contentMessageListeners = [];
let transcriptTimerId = 0;
let userNodes = [makeTranscriptNode("repeat this phrase", "user-1")];
let assistantNodes = [makeTranscriptNode("previous answer", "assistant-1")];
function makeTranscriptNode(text, messageId) {
  return {
    innerText:text,
    textContent:text,
    getAttribute(name){return name==="data-message-id" ? messageId : null;},
    getBoundingClientRect(){return {width:100,height:20};},
  };
}
const transcriptWindow = {
  addEventListener(type,listener){if(type==="message")contentMessageListeners.push(listener);},
};
const transcriptChrome = {
  runtime:{
    onMessage:{addListener(){}},
    sendMessage:async message=>{transcriptEvents.push(message);return {ok:true};},
  },
};
const transcriptSandbox = vm.createContext({
  window:transcriptWindow,
  chrome:transcriptChrome,
  document:{querySelectorAll(selector){
    if(selector.includes("data-message-author-role='user'")) return userNodes;
    if(selector.includes("data-message-author-role='assistant'")) return assistantNodes;
    return [];
  }},
  getComputedStyle:()=>({display:"block",visibility:"visible"}),
  setInterval(fn){const id=++transcriptTimerId;transcriptIntervals.set(id,fn);return id;},
  clearInterval(id){transcriptIntervals.delete(id);},
  setTimeout,
  clearTimeout,
  Date,Math,Promise,String,Number,Set,Array,
});
const closingIife = liveContent.lastIndexOf("})();");
assert.ok(closingIife >= 0,"content script IIFE terminator exists");
const instrumentedContent = liveContent.slice(0,closingIife) +
  "globalThis.__voiceTranscriptTest = {startTranscriptPolling,state}; " +
  liveContent.slice(closingIife);
assert.notEqual(instrumentedContent,liveContent,"transcript poller test hook must be injected");
vm.runInContext(instrumentedContent,transcriptSandbox);
const transcriptTest = transcriptSandbox.__voiceTranscriptTest;
const transcriptSession = {requestId:"voice-request-1",sessionId:"voice-session-1"};
transcriptTest.state.active = transcriptSession;
transcriptTest.startTranscriptPolling(transcriptSession);
const pollTranscript = [...transcriptIntervals.values()][0];
pollTranscript();
userNodes = [makeTranscriptNode("repeat this phrase", "user-2")];
pollTranscript();
await flush();
const repeatedTurns = transcriptEvents
  .map(message=>message.event)
  .filter(event=>event?.live_event==="transcript.final");
assert.equal(repeatedTurns.length,1);
assert.equal(repeatedTurns[0].text,"repeat this phrase");

function dispatchVoiceMain(type,responseId,reason="") {
  for(const listener of contentMessageListeners) listener({
    source:transcriptWindow,
    data:{
      source:"chat2api-main",
      request_id:"voice-request-1",
      session_id:"voice-session-1",
      type,
      response_id:responseId,
      reason,
    },
  });
}
// A response with no new assistant DOM turn must not publish the previous
// answer again as if it were generated by the current response.
dispatchVoiceMain("voice.live.response.started","response-empty");
dispatchVoiceMain("voice.live.response.stopped","response-empty","silence");
await flush();
const emptyResponse = transcriptEvents
  .map(message=>message.event)
  .find(event=>event?.live_event==="response.done" && event.response_id==="response-empty");
assert.ok(emptyResponse,"a stopped response still emits its completion event");
assert.equal(emptyResponse.text,"",
  "an unchanged previous assistant message must never be replayed as the new response");
// When the current assistant turn has a new message identity, capture its
// latest text synchronously even if the 250 ms polling interval has not run.
dispatchVoiceMain("voice.live.response.started","response-new");
assistantNodes = [makeTranscriptNode("new assistant answer","assistant-2")];
dispatchVoiceMain("voice.live.response.stopped","response-new","silence");
await flush();
const newResponse = transcriptEvents
  .map(message=>message.event)
  .find(event=>event?.live_event==="response.done" && event.response_id==="response-new");
assert.equal(newResponse?.text,"new assistant answer");

// Some Voice UI revisions reuse the same assistant message node after a
// barge-in. The new response must contain only the appended suffix.
assistantNodes = [makeTranscriptNode("older partial","assistant-3")];
dispatchVoiceMain("voice.live.response.started","response-reused-node");
assistantNodes[0].innerText = "older partial continuation";
assistantNodes[0].textContent = "older partial continuation";
dispatchVoiceMain("voice.live.response.stopped","response-reused-node","silence");
await flush();
const reusedNodeResponse = transcriptEvents
  .map(message=>message.event)
  .find(event=>event?.live_event==="response.done" && event.response_id==="response-reused-node");
assert.equal(reusedNodeResponse?.text,"continuation",
  "the next response must not repeat the previous partial text when the DOM node is reused");

// A user ending the Voice session while ChatGPT is still speaking must be
// persisted as an interrupted/partial turn, not a successful response.done.
assistantNodes = [makeTranscriptNode("previous assistant text","assistant-4")];
dispatchVoiceMain("voice.live.response.started","response-session-stop");
assistantNodes[0].innerText = "previous assistant text plus interrupted tail";
assistantNodes[0].textContent = "previous assistant text plus interrupted tail";
dispatchVoiceMain("voice.live.response.stopped","response-session-stop","session_stop");
await flush();
const stoppedResponse = transcriptEvents
  .map(message=>message.event)
  .find(event=>event?.live_event==="response.interrupted" && event.response_id==="response-session-stop");
assert.equal(stoppedResponse?.reason,"session_stop");
assert.equal(stoppedResponse?.text,"plus interrupted tail",
  "session shutdown must carry the latest DOM suffix even if the polling interval did not run");
assert.equal(transcriptEvents.map(message=>message.event).some(
  event=>event?.live_event==="response.done" && event.response_id==="response-session-stop",
),false,"session stop must never mark an unfinished answer as complete");

// A lost/replaced remote WebRTC track is also a partial response boundary.
assistantNodes = [makeTranscriptNode("earlier answer","assistant-5")];
dispatchVoiceMain("voice.live.response.started","response-track-ended");
assistantNodes[0].innerText = "earlier answer with track-lost tail";
assistantNodes[0].textContent = "earlier answer with track-lost tail";
dispatchVoiceMain("voice.live.response.stopped","response-track-ended","track_ended");
await flush();
const trackEndedResponse = transcriptEvents
  .map(message=>message.event)
  .find(event=>event?.live_event==="response.interrupted" && event.response_id==="response-track-ended");
assert.equal(trackEndedResponse?.reason,"track_ended");
assert.equal(trackEndedResponse?.text,"with track-lost tail");
assert.equal(transcriptEvents.map(message=>message.event).some(
  event=>event?.live_event==="response.done" && event.response_id==="response-track-ended",
),false,"a lost remote track must not mark an unfinished answer as complete");

// Explicit barge-in sends response.stopped(client_cancel) followed by
// response.interrupted. Keep the baseline until the second event can snapshot
// the current assistant DOM text.
assistantNodes = [makeTranscriptNode("previous answer","assistant-6")];
dispatchVoiceMain("voice.live.response.started","response-client-cancel");
assistantNodes[0].innerText = "previous answer interrupted by user";
assistantNodes[0].textContent = "previous answer interrupted by user";
dispatchVoiceMain("voice.live.response.stopped","response-client-cancel","client_cancel");
dispatchVoiceMain("voice.live.response.interrupted","response-client-cancel","client_cancel");
await flush();
const clientCancelledResponse = transcriptEvents
  .map(message=>message.event)
  .find(event=>event?.live_event==="response.interrupted" && event.response_id==="response-client-cancel");
assert.equal(clientCancelledResponse?.text,"interrupted by user",
  "client_cancel must retain the baseline until the explicit interruption event captures its partial text");

// A setup bridge must positively acknowledge the isolated upstream user turn.
// A resolved promise or an empty object is not enough to mark context/instructions
// as applied or let the public session become ready.
{
  const setupAckListeners = [];
  const setupAckMessages = [];
  const setupAckWindow = {
    addEventListener(type,listener) {
      if(type === "message") setupAckListeners.push(listener);
    },
    postMessage(message) {
      if(message?.source !== "chat2api-isolated") return;
      const dispatch = type => Promise.resolve().then(() => setupAckListeners.forEach(listener=>listener({
        source:setupAckWindow,
        data:{
          source:"chat2api-main",
          request_id:message.request_id,
          session_id:message.session_id,
          type,
        },
      })));
      if(message.type === "voice.live.prepare") dispatch("voice.live.prepared");
      if(message.type === "voice.live.stop") dispatch("voice.live.stopped");
    },
  };
  const setupAckSandbox = vm.createContext({
    window:setupAckWindow,
    chrome:{
      runtime:{
        onMessage:{addListener(){}},
        sendMessage:async message=>{setupAckMessages.push(message);return {ok:true};},
      },
    },
    __CHAT2API_VOICE_LIVE_TEXT_V24__:{
      prepareContext:async()=>({acknowledged:false,responseText:""}),
    },
    document:{visibilityState:"visible",querySelectorAll(){return[];}},
    getComputedStyle:()=>({display:"block",visibility:"visible"}),
    setTimeout,clearTimeout,setInterval,clearInterval,
    Date,Math,Promise,String,Number,Set,Array,Map,
  });
  const instrumentedSetupAck = liveContent.slice(0,closingIife) +
    "globalThis.__voiceSetupAckTest = {startLive,state}; " +
    liveContent.slice(closingIife);
  vm.runInContext(instrumentedSetupAck,setupAckSandbox);
  const setupAckTest = setupAckSandbox.__voiceSetupAckTest;
  await assert.rejects(
    setupAckTest.startLive({
      requestId:"voice-setup-unacknowledged",
      sessionId:"voice-session-unacknowledged",
      options:{model:"gpt-live",instructions:"用简洁中文回答。",context:"用户：上一轮问题"},
    }),
    /did not acknowledge the Live Voice setup turn/,
  );
  const setupEvents = setupAckMessages.map(message=>message.event?.live_event);
  assert.equal(setupEvents.includes("session.ready"),false,
    "an unacknowledged setup turn must never be reported as a ready Voice session");
  assert.equal(setupAckMessages.some(message=>message.event?.type==="image.started"),false,
    "an unacknowledged setup turn must not emit image.started");
  assert.equal(setupAckTest.state.active,null,
    "the failed setup must release its active content-session ownership");
}

// Stopping while the extension is still waiting for ChatGPT's Voice UI
// must abort startup instead of publishing a late image.started/session.ready.
const startupListeners = [];
const startupMessages = [];
const startupPartialText = "partial answer captured at stop";
const startupWindow = {
  addEventListener(type,listener){if(type==="message")startupListeners.push(listener);},
  postMessage(message) {
    if(message?.source!=="chat2api-isolated") return;
    if(message.type==="voice.live.prepare") {
      queueMicrotask(()=>startupListeners.forEach(listener=>listener({
        source:startupWindow,
        data:{
          source:"chat2api-main",
          request_id:message.request_id,
          session_id:message.session_id,
          type:"voice.live.prepared",
        },
      })));
    } else if(message.type==="voice.live.stop") {
      queueMicrotask(()=>{
        const sendMainEvent=(type,more={})=>startupListeners.forEach(listener=>listener({
          source:startupWindow,
          data:{
            source:"chat2api-main",
            request_id:message.request_id,
            session_id:message.session_id,
            type,
            ...more,
          },
        }));
        sendMainEvent("voice.live.response.started",{response_id:"startup-partial"});
        startupAssistantNode.innerText=startupPartialText;
        startupAssistantNode.textContent=startupPartialText;
        sendMainEvent("voice.live.response.stopped",{response_id:"startup-partial",reason:"session_stop"});
        sendMainEvent("voice.live.stopped");
      });
    }
  },
};
let startupAssistantInnerText = "";
let startupPartialWasRead = false;
const startupAssistantNode = {
  get innerText(){
    if (startupAssistantInnerText === startupPartialText) startupPartialWasRead = true;
    return startupAssistantInnerText;
  },
  set innerText(value){startupAssistantInnerText = value;},
  textContent:"",
  getAttribute(name){return name==="data-message-id" ? "startup-assistant" : null;},
  getBoundingClientRect(){return {width:100,height:20};},
};
let endVoiceClickedAfterPartial = false;
const startupEndButton = {
  innerText:"End voice",
  textContent:"End voice",
  disabled:false,
  getAttribute(name){return name==="aria-label" ? "End voice" : null;},
  getBoundingClientRect(){return {width:100,height:20};},
  click(){
    // Capture is synchronous, but delivery to the broker runs on an async queue.
    endVoiceClickedAfterPartial = startupPartialWasRead;
    // Simulate ChatGPT tearing down its visible response DOM when End Voice is clicked.
    startupAssistantNode.innerText="";
    startupAssistantNode.textContent="";
  },
};
let startupRuntimeListener = null;
const startupChrome = {
  runtime:{
    onMessage:{addListener(listener){startupRuntimeListener=listener;}},
    sendMessage:async message=>{startupMessages.push(message);return {ok:true};},
  },
};
const startupSandbox = vm.createContext({
  window:startupWindow,
  chrome:startupChrome,
  __CHAT2API_VOICE_LIVE_TEXT_V24__:{
    prepareContext:async()=>({acknowledged:true,responseText:"已准备好"}),
  },
  document:{
    visibilityState:"visible",
    querySelectorAll(selector){
      if(selector.includes("data-message-author-role='assistant'")) return [startupAssistantNode];
      if(selector==="button") return [startupEndButton];
      return [];
    },
  },
  getComputedStyle:()=>({display:"block",visibility:"visible"}),
  setTimeout,
  clearTimeout,
  setInterval,
  clearInterval,
  Date,Math,Promise,String,Number,Set,Array,Map,
});
const instrumentedStartup = liveContent.slice(0,closingIife) +
  "globalThis.__voiceStartupTest = {startLive,stopLive,state}; " +
  liveContent.slice(closingIife);
vm.runInContext(instrumentedStartup,startupSandbox);
const startupTest = startupSandbox.__voiceStartupTest;
const pendingStartup = startupTest.startLive({
  requestId:"voice-start-cancel",
  sessionId:"voice-session-start-cancel",
  options:{model:"gpt-live"},
});
await new Promise(resolve=>setTimeout(resolve,80));
const startupActive = startupTest.state.active;
assert.ok(startupActive,"the extension should have entered the Voice UI readiness phase");
const stopAckResult = await new Promise(resolve=>{
  const handled = startupRuntimeListener({
    type:"chat2api.voice.live.stop",
    requestId:startupActive.requestId,
  },{},resolve);
  assert.equal(handled,true,"background stop message must keep the response channel open while draining");
});
assert.equal(stopAckResult?.ok,true,"background stop receives the drained content-script acknowledgement");
await pendingStartup;
const startupLiveEvents = startupMessages.map(message=>message.event?.live_event);
assert.equal(startupLiveEvents.includes("session.ready"),false,
  "a stopped extension startup must never publish a late session.ready");
assert.equal(startupMessages.some(message=>message.event?.type==="image.started"),false,
  "a stopped extension startup must never publish a late image.started event");
const partialIndex = startupLiveEvents.indexOf("response.interrupted");
const closedIndex = startupLiveEvents.indexOf("session.closed");
assert.ok(partialIndex >= 0 && closedIndex > partialIndex,
  "session.closed must wait until the final interruption snapshot is forwarded");
assert.equal(startupMessages[partialIndex].event.text,startupPartialText,
  "the interrupted event must forward the actual text after teardown clears the DOM");
assert.equal(endVoiceClickedAfterPartial,true,
  "ChatGPT's End Voice button must not clear the DOM before the final partial snapshot is captured");

// If the main-world stop acknowledgement never arrives, do not fabricate a
// successful session.closed event; surface a bounded terminal error instead.
const noAckMessages = [];
const noAckWindow = {addEventListener(){},postMessage(){}};
const noAckChrome = {
  runtime:{
    onMessage:{addListener(){}},
    sendMessage:async message=>{noAckMessages.push(message);return {ok:true};},
  },
};
const noAckSandbox = vm.createContext({
  window:noAckWindow,
  chrome:noAckChrome,
  document:{querySelectorAll(){return [];}},
  getComputedStyle:()=>({display:"block",visibility:"visible"}),
  setTimeout:(fn,ms)=>setTimeout(fn,Math.min(ms,5)),
  clearTimeout,
  setInterval,
  clearInterval,
  Date,Math,Promise,String,Number,Set,Array,Map,
});
const instrumentedNoAck = liveContent.slice(0,closingIife) +
  "globalThis.__voiceStopTimeoutTest = {stopLive,state}; " +
  liveContent.slice(closingIife);
vm.runInContext(instrumentedNoAck,noAckSandbox);
const noAckTest = noAckSandbox.__voiceStopTimeoutTest;
const noAckActive = {requestId:"voice-stop-no-ack",sessionId:"voice-stop-no-ack-session",stopped:false};
noAckTest.state.active = noAckActive;
await noAckTest.stopLive(noAckActive,true);
const noAckEvents = noAckMessages.map(message=>message.event?.live_event);
assert.ok(noAckEvents.includes("error"));
assert.equal(noAckEvents.includes("session.closed"),false,
  "a missing main-world acknowledgement must never be reported as a drained close");
assert.equal(noAckMessages.find(message=>message.event?.live_event==="error")?.event?.code,
  "VOICE_STOP_ACK_TIMEOUT");

const listeners = [];
const posted = [];
const timers = new Map();
let timerSequence = 0;
let realAudioSource = null;
let remoteProcessor = null;
const remoteSources = [];
const remoteProcessors = [];
const sources = [];
function makeTrack(name) {
  const listeners = new Map();
  return {
    name, kind:"audio", readyState:"live",
    addEventListener(type,callback) {
      if (!listeners.has(type)) listeners.set(type,[]);
      listeners.get(type).push(callback);
    },
    end() {
      this.readyState = "ended";
      for (const callback of listeners.get("ended") || []) callback();
    },
  };
}
const firstTrack = makeTrack("first");
const window = {
  addEventListener(type, callback) { if (type === "message") listeners.push(callback); },
  postMessage(message) { posted.push(message); },
};
const currentVoiceState = {
  requestId: "live-v194",
  remoteTrack: firstTrack,
  recorder: null,
  recorderChunks: [],
  micDestination: { id: "outbound-mic" },
  micContext: {
    currentTime: 0,
    resume: async () => {},
    createBuffer(_channels, count, rate) {
      return {duration:count/rate,copyToChannel(samples){this.data=new Float32Array(samples);}};
    },
    createBufferSource() {
      const src = {connect(){},start(at){sources.push(at);},stop(){},onended:null};
      return src;
    },
  },
};
class FakeAudioContext {
  constructor(){this.state="running";this.sampleRate=44100;this.destination={};}
  createMediaStreamSource(stream){realAudioSource=stream;remoteSources.push(stream.tracks[0]);return {connect(){},disconnect(){}};}
  createScriptProcessor(){remoteProcessor={connect(v){return v;},disconnect(){},onaudioprocess:null};remoteProcessors.push(remoteProcessor);return remoteProcessor;}
  createGain(){return {gain:{value:1},connect(){},disconnect(){}};}
  resume(){return Promise.resolve();}
  close(){return Promise.resolve();}
}
class FakeMediaStream {constructor(tracks){this.tracks=tracks;}}
const sandbox=vm.createContext({
  window,
  globalThis:{__CHAT2API_VOICE_MAIN_V1__:currentVoiceState},
  AudioContext:FakeAudioContext,
  MediaStream:FakeMediaStream,
  atob:s=>Buffer.from(s,"base64").toString("binary"),
  btoa:s=>Buffer.from(s,"binary").toString("base64"),
  crypto:{randomUUID:()=>"v194"},
  performance:{now:()=>0},
  setInterval(fn){const id=++timerSequence;timers.set(id,fn);return id;},
  clearInterval(id){timers.delete(id);},
  Uint8Array,Float32Array,DataView,Promise,Date,Math,Set,Array,String,Number,
});
vm.runInContext(liveMain,sandbox);
assert.equal(listeners.length,1);
function send(type, more={}) {
  listeners[0]({source:window,data:{source:"chat2api-isolated",
    type,request_id:"live-v194",session_id:"session-v194",...more}});
}
function tick() { for(const fn of [...timers.values()])fn(); }
async function flush(){await new Promise(resolve=>setImmediate(resolve));}

send("voice.live.prepare");
currentVoiceState.requestId="another-request";
tick();await flush();
assert.equal(realAudioSource,null, "wrong request WebRTC track cannot be captured");
currentVoiceState.requestId="live-v194";
tick();await flush();
assert.ok(realAudioSource instanceof FakeMediaStream,
  "live remote source must attach directly to the WebRTC track without MediaRecorder");
assert.equal(realAudioSource.tracks[0],currentVoiceState.remoteTrack);
assert.ok(posted.some(x=>x.type==="voice.live.remote.ready"));

// The bridge must detach the old processor and attach a replacement track
// after WebRTC renegotiation; a stale processor may not emit duplicate PCM.
const oldProcessor = remoteProcessor;
firstTrack.end();
const replacementTrack = makeTrack("replacement");
currentVoiceState.remoteTrack = replacementTrack;
tick();await flush();
assert.equal(remoteSources.length,2);
assert.equal(remoteSources[1],replacementTrack);
assert.notEqual(remoteProcessor,oldProcessor);
assert.equal(oldProcessor.onaudioprocess,null);

const audio = new Float32Array(2048).fill(0.18);
remoteProcessor.onaudioprocess({inputBuffer:{getChannelData:()=>audio}});
assert.ok(posted.some(x=>x.type==="voice.live.response.started"));
const packet=posted.find(x=>x.type==="voice.live.audio");
assert.ok(packet && packet.pcm_base64 && packet.sample_rate===24000);
assert.ok(Buffer.from(packet.pcm_base64,"base64").byteLength>0);

// 44.1 kHz -> 24 kHz is a fractional ratio. Resampling each 2048-sample
// callback independently would round every frame and accumulate clock drift.
const beforeLongRun = posted.length;
const blockCount = 500;
for (let index = 0; index < blockCount; index += 1) {
  remoteProcessor.onaudioprocess({inputBuffer:{getChannelData:()=>audio}});
}
const longRunPackets = posted.slice(beforeLongRun).filter(item=>item.type==="voice.live.audio");
const longRunSamples = longRunPackets.reduce((sum,item)=>
  sum + Buffer.from(item.pcm_base64,"base64").byteLength / 2,0);
const expectedLongRunSamples = audio.length * blockCount * 24000 / 44100;
assert.ok(Math.abs(longRunSamples - expectedLongRunSamples) <= 2,
  "remote PCM resampling must preserve the aggregate 44.1 kHz to 24 kHz clock");

// Small PCM WebSocket frames must be played in arrival order by the fake mic,
// despite each AudioContext.resume() being asynchronous.
const pcm=Buffer.alloc(640);
pcm.writeInt16LE(4200,0);
const encoded=pcm.toString("base64");
send("voice.live.audio.push",{pcm_base64:encoded,sample_rate:16000,sequence:0,timestamp_ms:100});
send("voice.live.audio.push",{pcm_base64:encoded,sample_rate:16000});
send("voice.live.audio.push",{pcm_base64:encoded,sample_rate:16000});
await flush();await flush();await flush();
assert.equal(sources.length,3);
assert.ok(sources[0]<sources[1] && sources[1]<sources[2], "PCM frames in same order as received");
assert.ok(Math.abs(sources[0]-0.16)<1e-6, "the first timestamped PCM frame must start at the shared-clock jitter-buffer origin");
assert.equal(currentVoiceState.liveAVClock.clientOriginMs,100);
assert.equal(currentVoiceState.liveAVClock.lastAudioSequence,0);

// Duplicate/out-of-order PCM must not alter the shared A/V clock.
const beforeDuplicate = sources.length;
send("voice.live.audio.push",{pcm_base64:encoded,sample_rate:16000,sequence:0,timestamp_ms:100});
await flush();
assert.equal(sources.length,beforeDuplicate);
assert.equal(currentVoiceState.liveAVClock.rebaseCount||0,0);

// A late audio block rebases the shared origin once; the matching video frame
// must then wait for that same AudioContext presentation time.
currentVoiceState.micContext.currentTime=1.0;
send("voice.live.audio.push",{pcm_base64:encoded,sample_rate:16000,sequence:1,timestamp_ms:110});
await flush();
assert.equal(sources.length,beforeDuplicate+1);
assert.equal(currentVoiceState.liveAVClock.rebaseCount,1);
const rebasedAVState={
  requestId:"live-v194",
  liveAVClock:currentVoiceState.liveAVClock,
  micContext:currentVoiceState.micContext,
};
const waitAfterRebase=vm.runInNewContext(
  voiceMain.slice(avClockStart,avClockEnd)+"\nwaitForLiveAVFrameClock",
  {state:rebasedAVState,delay:async ms=>{rebasedAVState.micContext.currentTime+=ms/1000;}},
);
const alignedAfterRebase=JSON.parse(JSON.stringify(await waitAfterRebase("live-v194",110)));
assert.equal(alignedAfterRebase.mode,"shared_audio_context");
assert.equal(alignedAfterRebase.syncSkewMs,0,
  "video and late-arriving audio must share the rebased presentation timeline");

// Rebase while the video frame itself is awaiting its original audio slot.
// The wait must re-read the clock and wait against the new origin.
const concurrentRebaseState={
  requestId:"live-v194",
  liveAVClock:{requestId:"live-v194",clientOriginMs:100,audioOriginSec:1.0},
  micContext:{currentTime:1.0},
};
let concurrentRebaseDelays=0;
const waitDuringRebase=vm.runInNewContext(
  voiceMain.slice(avClockStart,avClockEnd)+"\nwaitForLiveAVFrameClock",
  {state:concurrentRebaseState,delay:async ms=>{
    concurrentRebaseDelays+=1;
    concurrentRebaseState.micContext.currentTime+=ms/1000;
    if(concurrentRebaseDelays===1)
      concurrentRebaseState.liveAVClock.audioOriginSec+=0.3;
  }},
);
const alignedDuringRebase=JSON.parse(JSON.stringify(
  await waitDuringRebase("live-v194",110)
));
assert.equal(concurrentRebaseDelays,2,
  "a frame must recalculate its wait after the shared audio origin changes");
assert.equal(alignedDuringRebase.mode,"shared_audio_context");
assert.equal(alignedDuringRebase.syncSkewMs,0,
  "a frame waiting across a clock rebase must render against the latest shared origin");

assert.equal(currentVoiceState.recorder,null, "live mode must not start batch recorder");
assert.deepEqual(currentVoiceState.recorderChunks,[], "live stream must not touch recorder chunks");
const stopEventStart = posted.length;
send("voice.live.stop");
assert.equal(timers.size,0, "stop terminates PCM and speech timers");
const stopEvents = posted.slice(stopEventStart);
const stoppedResponseIndex = stopEvents.findIndex(item=>item.type==="voice.live.response.stopped");
const stopAckIndex = stopEvents.findIndex(item=>item.type==="voice.live.stopped");
assert.ok(stoppedResponseIndex >= 0 && stopAckIndex > stoppedResponseIndex,
  "main-world stop acknowledgement must follow the final response.stopped snapshot");
assert.equal(stopEvents[stopAckIndex].request_id,"live-v194");
assert.equal(stopEvents[stopAckIndex].session_id,"session-v194");
assert.equal(currentVoiceState.liveAVClock,null,"stopping a Voice session must clear its shared A/V clock");
console.log("Live Voice binds WebRTC track directly, streams PCM and preserves ordered microphone input");
