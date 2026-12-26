const DEFAULT_SERVER_URL = "https://api.numbot.cn";
const LEGACY_DEFAULT_SERVER_URL = "https://chat2api.mv3.cn";
const DEFAULTS = {
  serverUrl: DEFAULT_SERVER_URL,
  pairingCode: "",
  clientId: "",
  clientToken: "",
  extensionName: "Chrome",
  boundTabId: null,
  autoBind: false,
  socketState: "disconnected",
  socketError: "",
  models: [],
  currentModel: "default",
  modelsUpdatedAt: 0,
};
const CHATGPT_URLS = ["https://chatgpt.com/*", "https://www.chatgpt.com/*", "https://chat.openai.com/*"];
const NATIVE_CAPACITY_CONTROL_VERSION = 36;
globalThis.__CHAT2API_NATIVE_CAPACITY_CONTROL_VERSION__ = NATIVE_CAPACITY_CONTROL_VERSION;
globalThis.__CHAT2API_NATIVE_CAPACITY_DISPATCH_V37__ = true;
// The per-background-instance identity changes after a Chrome restart.
const WORKER_RUNTIME_EPOCH = crypto.randomUUID();
let socket = null;
let reconnectTimer = null;
let reconnectAttempt = 0;
let keepAliveTimer = null;
let modelDiscoveryInFlight = null;

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function isLegacyDefaultServer(value) {
  try {
    const url = new URL(String(value || ""));
    return url.origin === LEGACY_DEFAULT_SERVER_URL &&
      (url.pathname === "/" || url.pathname === "") &&
      !url.search && !url.hash;
  } catch (_) {
    return false;
  }
}
async function config() {
  const settings = await chrome.storage.local.get(DEFAULTS);
  // Migrate only the exact historical repository default. Explicit custom
  // server origins and reverse-proxy paths remain untouched.
  if (isLegacyDefaultServer(settings.serverUrl)) {
    settings.serverUrl = DEFAULTS.serverUrl;
    await chrome.storage.local.set({ serverUrl: settings.serverUrl });
  }
  return settings;
}
async function updateState(socketState, socketError = "") {
  await chrome.storage.local.set({ socketState, socketError, socketUpdatedAt: new Date().toISOString() });
}
function wsUrl(serverUrl, clientId, token) {
  const url = new URL(serverUrl);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  url.pathname = `/ws/extensions/${encodeURIComponent(clientId)}`;
  url.search = `?token=${encodeURIComponent(token)}`;
  return url.toString();
}
function serverHost(serverUrl) {
  try { return new URL(serverUrl).host; }
  catch (_) { return "invalid-server-url"; }
}
function isChatGptUrl(value = "") {
  try { return ["chatgpt.com", "www.chatgpt.com", "chat.openai.com"].includes(new URL(value).hostname); }
  catch (_) { return false; }
}
async function chatTabs() {
  const tabs = await chrome.tabs.query({ url: CHATGPT_URLS });
  return tabs.filter(tab => Number.isInteger(tab.id) && isChatGptUrl(tab.url || tab.pendingUrl || ""));
}
async function ensureContent(tabId) {
  try {
    const response = await chrome.tabs.sendMessage(tabId, { type: "chat2api.ping" });
    if (response?.ok) return;
  } catch (_) {}
  await chrome.scripting.executeScript({ target: { tabId }, files: ["content.js", "content_multimodal.js"] });
  await sleep(180);
  const response = await chrome.tabs.sendMessage(tabId, { type: "chat2api.ping" });
  if (!response?.ok) throw new Error("ChatGPT page controller did not respond. Reload the tab.");
}
async function maybeAutoBind() {
  const settings = await config();
  if (Number.isInteger(settings.boundTabId) || !settings.autoBind) return null;
  const tabs = await chatTabs();
  if (tabs.length !== 1) return null;
  await ensureContent(tabs[0].id);
  await chrome.storage.local.set({ boundTabId: tabs[0].id });
  return tabs[0];
}
async function resolveTargetTab() {
  const settings = await config();
  if (Number.isInteger(settings.boundTabId)) {
    try {
      const tab = await chrome.tabs.get(settings.boundTabId);
      if (isChatGptUrl(tab.url || tab.pendingUrl || "")) return tab;
    } catch (_) {}
    await chrome.storage.local.set({ boundTabId: null });
  }
  await maybeAutoBind();
  const refreshed = await config();
  if (Number.isInteger(refreshed.boundTabId)) {
    const tab = await chrome.tabs.get(refreshed.boundTabId);
    if (isChatGptUrl(tab.url || tab.pendingUrl || "")) return tab;
  }
  const tabs = await chatTabs();
  if (!tabs.length) throw new Error("No ChatGPT tab is open.");
  if (tabs.length > 1) throw new Error("Multiple ChatGPT tabs are open. Bind the target tab in the extension popup.");
  return tabs[0];
}
// Each chunk ACK is tied to the original WebSocket object. Never interpret a
// locally enqueued socket.send as persisted server-side bytes.
const pendingFileChunkAcks = new Map();
const fileChunkKey = event => [event?.request_id, event?.upload_id, event?.sequence].join(":");
function rejectPendingFileChunks(reason) {
  for (const [key, row] of pendingFileChunkAcks) {
    clearTimeout(row.timer);
    pendingFileChunkAcks.delete(key);
    row.resolve({ok:false,error:reason});
  }
}
function awaitFileChunkAck(event) {
  if (!socketReady()) return Promise.resolve({ok:false,error:"socket-disconnected"});
  if (event?.type !== "chat.file.chunk" || !/^[a-f0-9]{32}$/.test(String(event.upload_id || ""))
      || !Number.isInteger(event.sequence) || event.sequence < 0
      || !String(event.request_id || "")) return Promise.resolve({ok:false,error:"invalid-chunk-envelope"});
  const key = fileChunkKey(event);
  if (pendingFileChunkAcks.has(key)) return Promise.resolve({ok:false,error:"chunk-pending"});
  const sentOn = socket;
  return new Promise(resolve => {
    const timer = setTimeout(() => {
      pendingFileChunkAcks.delete(key);
      resolve({ok:false,error:"chunk-ack-timeout"});
    }, 20000);
    pendingFileChunkAcks.set(key,{resolve,timer,socket:sentOn});
    if (sentOn !== socket || !socketReady()) {
      clearTimeout(timer);pendingFileChunkAcks.delete(key);
      resolve({ok:false,error:"socket-replaced"});return;
    }
    try { sentOn.send(JSON.stringify(event)); }
    catch (_) {
      clearTimeout(timer);pendingFileChunkAcks.delete(key);
      resolve({ok:false,error:"chunk-send-failed"});
    }
  });
}
// Native-rich transport is optional presentation, but must never mistake a
// successful local WebSocket enqueue for server-side snapshot publication.
// The ACK is tied to the original socket and the exact request/revision/chunk.
const pendingNativeAcks = new Map();
// Snapshot revisions are carried inside snapshot.revision, while chunk
// revisions (and server ACK revisions) are top-level. A previous v639 check
// rejected every ordinary snapshot as invalid-native-envelope before send.
const nativeAckRevision = event =>
  event?.type === "chat.native.snapshot"
    ? event?.snapshot?.revision : event?.revision;
const nativeAckKey = event => [
  event?.request_id, nativeAckRevision(event),
  event?.type === "chat.native.snapshot" || event?.kind === "snapshot" ? "snapshot" : "chunk",
  event?.type === "chat.native.snapshot" || event?.kind === "snapshot" ? -1 : event?.index,
].join(":");
function rejectPendingNativeAcks(reason) {
  for (const [key, row] of pendingNativeAcks) {
    clearTimeout(row.timer);
    pendingNativeAcks.delete(key);
    row.resolve({ok:false,committed:false,error:reason});
  }
}
function awaitNativeAck(event) {
  if (!socketReady()) return Promise.resolve({ok:false,committed:false,error:"socket-disconnected"});
  if (!["chat.native.snapshot","chat.native.chunk"].includes(event?.type)
      || !/^[a-zA-Z0-9_-]{6,120}$/.test(String(event?.request_id || ""))
      || !Number.isInteger(nativeAckRevision(event)) || nativeAckRevision(event) < 1
      || (event.type === "chat.native.chunk"
          && (!Number.isInteger(event.index) || event.index < 0)))
    return Promise.resolve({ok:false,committed:false,error:"invalid-native-envelope"});
  const key = nativeAckKey(event);
  if (pendingNativeAcks.has(key))
    return Promise.resolve({ok:false,committed:false,error:"native-ack-pending"});
  const sentOn = socket;
  return new Promise(resolve => {
    const timer = setTimeout(() => {
      pendingNativeAcks.delete(key);
      resolve({ok:false,committed:false,error:"native-server-ack-timeout"});
    }, 12000);
    pendingNativeAcks.set(key,{resolve,timer,socket:sentOn});
    if (sentOn !== socket || !socketReady()) {
      clearTimeout(timer);pendingNativeAcks.delete(key);
      resolve({ok:false,committed:false,error:"native-socket-replaced"});return;
    }
    try { sentOn.send(JSON.stringify(event)); }
    catch (_) {
      clearTimeout(timer);pendingNativeAcks.delete(key);
      resolve({ok:false,committed:false,error:"native-send-failed"});
    }
  });
}
const pendingNativeVideoAcks = new Map();
const pendingNativeVideoHeartbeats = new Map();
const nativeVideoHeartbeatKey = event => [event?.request_id,event?.stream_id,event?.heartbeat_id].join(":");
function handleNativeVideoHeartbeatAck(message,sourceSocket){
  const key=nativeVideoHeartbeatKey(message),pending=pendingNativeVideoHeartbeats.get(key);
  if(!pending || pending.socket!==sourceSocket || pending.revision!==message.revision)return false;
  clearTimeout(pending.timer);pendingNativeVideoHeartbeats.delete(key);
  pending.resolve({ok:message.accepted===true,rejected:message.accepted===false});
  return true;
}
function awaitNativeVideoHeartbeat(event){
  if(!socketReady() || pendingNativeVideoHeartbeats.size>=16 || socket.bufferedAmount>2*1024*1024)
    return Promise.resolve({ok:false});
  const key=nativeVideoHeartbeatKey(event);
  if(pendingNativeVideoHeartbeats.has(key))return Promise.resolve({ok:false});
  const sentOn=socket;
  return new Promise(resolve=>{
    const timer=setTimeout(()=>{
      pendingNativeVideoHeartbeats.delete(key);resolve({ok:false});
    },2500);
    pendingNativeVideoHeartbeats.set(key,{resolve,timer,socket:sentOn,revision:event.revision});
    if(sentOn!==socket || !socketReady()){
      clearTimeout(timer);pendingNativeVideoHeartbeats.delete(key);resolve({ok:false});return;
    }
    try{sentOn.send(JSON.stringify(event));}
    catch(_){clearTimeout(timer);pendingNativeVideoHeartbeats.delete(key);resolve({ok:false});}
  });
}
async function renewNativeVideoTabRoute(requestId,sender){
  if(sender?.frameId!==0 || !sender.tab)return false;
  return globalThis.__CHAT2API_CONVERSATION_DISPATCH_V1__?.renewNativeVideoRoute?.(requestId,sender.tab);
}
const nativeVideoAckKey = event => [event?.request_id,event?.stream_id,event?.batch_id].join(":");
function rejectPendingNativeVideoAcks(reason,targetSocket=null){
  for(const [key,row] of pendingNativeVideoHeartbeats){
    if(targetSocket && row.socket!==targetSocket)continue;
    clearTimeout(row.timer);pendingNativeVideoHeartbeats.delete(key);
    row.resolve({ok:false});
  }
  for(const [key,row] of pendingNativeVideoAcks){
    if(targetSocket && row.socket!==targetSocket)continue;
    clearTimeout(row.timer);pendingNativeVideoAcks.delete(key);
    row.resolve({ok:false,error:String(reason||"video-ack-unavailable")});
  }
}
function handleNativeVideoAck(message,sourceSocket){
  const key=nativeVideoAckKey(message),pending=pendingNativeVideoAcks.get(key);
  if(!pending || pending.socket!==sourceSocket)return false;
  clearTimeout(pending.timer);pendingNativeVideoAcks.delete(key);
  pending.resolve({ok:message.accepted===true,error:String(message.reason||"").slice(0,100),
    last_sequence:Number.isInteger(message.last_sequence)?message.last_sequence:-1});
  return true;
}
function awaitNativeVideoAck(event){
  if(!socketReady())return Promise.resolve({ok:false,error:"socket-disconnected"});
  if(event?.type!=="chat.native.video.chunk" ||
      !/^[A-Za-z0-9_-]{6,129}$/.test(String(event.request_id||"")) ||
      !/^[a-f0-9]{32}$/.test(String(event.stream_id||"")) ||
      !/^[a-f0-9]{32}$/.test(String(event.batch_id||"")) ||
      !Array.isArray(event.frames) || event.frames.length<1 || event.frames.length>8)
    return Promise.resolve({ok:false,error:"invalid-video-envelope"});
  if(pendingNativeVideoAcks.size>=8 || socket.bufferedAmount>2*1024*1024)
    return Promise.resolve({ok:false,error:"video-transport-backpressure"});
  const key=nativeVideoAckKey(event);
  if(pendingNativeVideoAcks.has(key))return Promise.resolve({ok:false,error:"video-batch-pending"});
  const sentOn=socket;
  return new Promise(resolve=>{
    const timer=setTimeout(()=>{
      pendingNativeVideoAcks.delete(key);
      resolve({ok:false,error:"video-server-ack-timeout"});
    },2500);
    pendingNativeVideoAcks.set(key,{resolve,timer,socket:sentOn});
    if(sentOn!==socket || !socketReady()){
      clearTimeout(timer);pendingNativeVideoAcks.delete(key);
      resolve({ok:false,error:"video-socket-replaced"});return;
    }
    try{sentOn.send(JSON.stringify(event));}
    catch(_){
      clearTimeout(timer);pendingNativeVideoAcks.delete(key);
      resolve({ok:false,error:"video-send-failed"});
    }
  });
}
// Voice event delivery is complete only after the authenticated Worker socket
// receives the server's broker-publication ACK. WebSocket.send() succeeding is
// merely a local enqueue and is not evidence that the Broker accepted the event.
const pendingVoiceEventAcks = new Map();
function rejectPendingVoiceEventAcks(reason, targetSocket = null) {
  for (const [eventId, row] of pendingVoiceEventAcks) {
    if (targetSocket && row.socket !== targetSocket) continue;
    clearTimeout(row.timer);
    pendingVoiceEventAcks.delete(eventId);
    row.resolve({ok:false,error:String(reason || "voice-event-ack-unavailable")});
  }
}
function handleVoiceEventAck(message, sourceSocket) {
  const eventId = String(message?.event_id || "");
  const pending = pendingVoiceEventAcks.get(eventId);
  if (!pending || pending.socket !== sourceSocket ||
      pending.requestId !== String(message?.request_id || "")) return false;
  clearTimeout(pending.timer);
  pendingVoiceEventAcks.delete(eventId);
  pending.resolve({
    ok:message.accepted === true,
    error:message.accepted === true ? "" : String(message.reason || "voice-event-rejected").slice(0,120),
  });
  return true;
}
async function awaitVoiceEventAck(event) {
  if (!event || !["image.started","image.progress","image.diagnostics"].includes(event.type) ||
      event.kind !== "voice-live" || !String(event.request_id || "")) {
    return {ok:false,error:"invalid-voice-event-envelope"};
  }
  const resumeGate=await voiceResumeGate;
  if(resumeGate?.ambiguous===true)
    return {ok:false,error:"voice-session-recovery-ambiguous"};
  if(resumeGate?.requestId===String(event.request_id) && resumeGate.resumed!==true)
    return {ok:false,error:"voice-session-not-resumable"};
  if (!socketReady()) return {ok:false,error:"socket-disconnected"};
  if (pendingVoiceEventAcks.size >= 128) {
    return {ok:false,error:"voice-event-ack-backpressure"};
  }
  const eventId = crypto.randomUUID();
  const sentOn = socket;
  return await new Promise(resolve => {
    const timer = setTimeout(() => {
      pendingVoiceEventAcks.delete(eventId);
      resolve({ok:false,error:"voice-event-broker-ack-timeout"});
    }, 8000);
    pendingVoiceEventAcks.set(eventId,{
      resolve,timer,socket:sentOn,requestId:String(event.request_id),
    });
    if (sentOn !== socket || !socketReady()) {
      clearTimeout(timer);
      pendingVoiceEventAcks.delete(eventId);
      resolve({ok:false,error:"socket-replaced-before-voice-event-send"});
      return;
    }
    try {
      sentOn.send(JSON.stringify({...event,worker_event_ack_id:eventId}));
    } catch (_) {
      clearTimeout(timer);
      pendingVoiceEventAcks.delete(eventId);
      resolve({ok:false,error:"voice-event-send-failed"});
    }
  });
}
const pendingVoiceSessionResumeAcks = new Map();
let voiceResumeGate=Promise.resolve({requestId:"",resumed:false,ambiguous:false});
let voiceResumeGateResolver=null;
let voiceResumeGateSocket=null;
let voiceResumeGateTimer=null;
function beginVoiceResumeGate(connection) {
  if(voiceResumeGateResolver)
    finishVoiceResumeGate(voiceResumeGateSocket,{requestId:"",resumed:false,ambiguous:true});
  voiceResumeGateSocket=connection;
  voiceResumeGate=new Promise(resolve=>{
    voiceResumeGateResolver=resolve;
    voiceResumeGateTimer=setTimeout(()=>{
      finishVoiceResumeGate(connection,{requestId:"",resumed:false,ambiguous:true});
    },12000);
  });
}
function finishVoiceResumeGate(connection,result) {
  if(connection!==voiceResumeGateSocket || !voiceResumeGateResolver)return false;
  const resolve=voiceResumeGateResolver;
  clearTimeout(voiceResumeGateTimer);
  voiceResumeGateTimer=null;
  voiceResumeGateResolver=null;
  voiceResumeGateSocket=null;
  resolve(result && typeof result==="object"
    ? result : {requestId:"",resumed:false,ambiguous:true});
  return true;
}
const voiceResumeKey = (requestId,sessionId) => String(requestId||"")+":"+String(sessionId||"");
function rejectPendingVoiceSessionResumeAcks(reason,targetSocket=null) {
  for(const [key,row] of pendingVoiceSessionResumeAcks){
    if(targetSocket && row.socket!==targetSocket)continue;
    clearTimeout(row.timer);
    pendingVoiceSessionResumeAcks.delete(key);
    row.resolve({ok:false,error:String(reason||"voice-session-resume-unavailable")});
  }
}
function handleVoiceSessionResumeAck(message,sourceSocket) {
  const key=voiceResumeKey(message?.request_id,message?.session_id);
  const pending=pendingVoiceSessionResumeAcks.get(key);
  if(!pending || pending.socket!==sourceSocket)return false;
  clearTimeout(pending.timer);
  pendingVoiceSessionResumeAcks.delete(key);
  pending.resolve({
    ok:message.accepted===true,
    error:message.accepted===true?"":String(message.reason||"voice-session-not-resumable").slice(0,120),
  });
  return true;
}
function awaitVoiceSessionResume(requestId,sessionId,connection=socket) {
  if(!connection || connection!==socket || connection.readyState!==WebSocket.OPEN)
    return Promise.resolve({ok:false,error:"socket-disconnected"});
  if(!/^[A-Za-z0-9_-]{6,129}$/.test(String(requestId||"")) ||
      !/^gptlive_[a-f0-9]{32}$/.test(String(sessionId||"")))
    return Promise.resolve({ok:false,error:"invalid-voice-session-resume-envelope"});
  const key=voiceResumeKey(requestId,sessionId);
  if(pendingVoiceSessionResumeAcks.has(key))
    return Promise.resolve({ok:false,error:"voice-session-resume-pending"});
  return new Promise(resolve=>{
    const timer=setTimeout(()=>{
      pendingVoiceSessionResumeAcks.delete(key);
      resolve({ok:false,error:"voice-session-resume-ack-timeout"});
    },5000);
    pendingVoiceSessionResumeAcks.set(key,{resolve,timer,socket:connection});
    if(connection!==socket || connection.readyState!==WebSocket.OPEN){
      clearTimeout(timer);
      pendingVoiceSessionResumeAcks.delete(key);
      resolve({ok:false,error:"socket-replaced-before-voice-session-resume"});
      return;
    }
    try{
      connection.send(JSON.stringify({
        type:"voice.session.resume",
        request_id:String(requestId),
        session_id:String(sessionId),
      }));
    }catch(_){
      clearTimeout(timer);
      pendingVoiceSessionResumeAcks.delete(key);
      resolve({ok:false,error:"voice-session-resume-send-failed"});
    }
  });
}
async function recoverPageOwnedVoiceSession(connection=socket) {
  if(connection!==socket || !connection || connection.readyState!==WebSocket.OPEN)
    return {requestId:"",resumed:false,ambiguous:true};
  let tabs=[];
  try{tabs=await chatTabs();}catch(_){return {requestId:"",resumed:false,ambiguous:true};}
  const candidates=await Promise.all(tabs.map(async tab=>{
    try{
      const response=await chrome.tabs.sendMessage(tab.id,{
        type:"chat2api.voice.live.recovery.status",
      });
      return response?.ok===true && response.present===true
        ? {
            tab,active:response.active===true,
            requestId:String(response.requestId||""),
            sessionId:String(response.sessionId||""),
          }
        : null;
    }catch(_){return null;}
  }));
  const pageStates=candidates.filter(Boolean);
  const owned=pageStates.filter(row=>row.requestId && row.sessionId);
  const active=owned.filter(row=>row.active);
  if(active.length>1 || owned.length>1)
    return {requestId:"",resumed:false,ambiguous:true};
  if(owned.length===0)return {requestId:"",resumed:false,ambiguous:false};
  const session=owned[0];
  // The isolated controller may still own a request while the MAIN-world
  // bridge is being re-established. Do not send its queued events until the
  // matching MAIN-world probe succeeds; block only that request ID.
  if(!session.active || active.length!==1)
    return {requestId:session.requestId,resumed:false,ambiguous:false};
  const result=await awaitVoiceSessionResume(session.requestId,session.sessionId,connection);
  if(!result.ok)console.warn("chat2api Voice session resume rejected",result.error);
  return {requestId:session.requestId,resumed:result.ok===true,ambiguous:false};
}

function socketReady() { return Boolean(socket && socket.readyState === WebSocket.OPEN); }
async function sendSocket(payload) {
  if (!socketReady()) throw new Error("Server WebSocket is not connected");
  socket.send(JSON.stringify(payload));
}
async function trySendSocket(payload) {
  if (!socketReady()) return false;
  try { socket.send(JSON.stringify(payload)); return true; }
  catch (_) { return false; }
}
function nativeCapacityControlMetadata() {
  const controller = globalThis.__CHAT2API_CAPACITY_CONTROL_V35__;
  const ready = Boolean(controller && typeof controller.handle === "function" && typeof controller.snapshot === "function");
  return {
    extension_control_version: ready ? NATIVE_CAPACITY_CONTROL_VERSION : 0,
    extension_control_ready: ready,
    extension_control_transport: ready ? "background-native-dispatch-v37" : "background-native-controller-pending-v37",
    extension_control_last_error: ready ? null : "Capacity controller v35 is not ready",
    extension_control_capability_reporter: 37,
    extension_control_capability_reported_at: new Date().toISOString(),
  };
}

async function discoverModels(tab, force = false) {
  if (!tab?.id) return { models: [], current_model: "default" };
  const settings = await config();
  if (!force && settings.modelsUpdatedAt && Date.now() - Number(settings.modelsUpdatedAt) < 300000) {
    return { models: settings.models || [], current_model: settings.currentModel || "default" };
  }
  if (modelDiscoveryInFlight) return modelDiscoveryInFlight;
  modelDiscoveryInFlight = (async () => {
    try {
      await ensureContent(tab.id);
      const response = await chrome.tabs.sendMessage(tab.id, { type: "chat2api.models.discover" });
      if (!response?.ok) throw new Error(response?.error || "Model discovery failed");
      const data = response.data || {};
      await chrome.storage.local.set({
        models: Array.isArray(data.models) ? data.models : [],
        currentModel: data.current_model || "default",
        modelsUpdatedAt: Date.now(),
        modelDiscoveryError: "",
      });
      return data;
    } catch (error) {
      await chrome.storage.local.set({ modelDiscoveryError: String(error?.message || error) });
      return { models: settings.models || [], current_model: settings.currentModel || "default" };
    } finally { modelDiscoveryInFlight = null; }
  })();
  return modelDiscoveryInFlight;
}

async function sendExtensionStatus(forceModelDiscovery = false) {
  const settings = await config();
  const tabs = await chatTabs();
  let bound = null;
  if (Number.isInteger(settings.boundTabId)) bound = tabs.find(tab => tab.id === settings.boundTabId) || null;
  if (!bound && settings.autoBind && tabs.length === 1) bound = await maybeAutoBind();
  let modelData = { models: settings.models || [], current_model: settings.currentModel || "default" };
  if (bound && forceModelDiscovery) modelData = await discoverModels(bound, true);
  const nativeTool=await (globalThis.__CHAT2API_WINDOWS_NATIVE_PAGE_DIAG_V1__?.getToolStatus?.()
    || Promise.resolve({})).catch(()=>({}));
  await trySendSocket({
    type: "extension.status",
    metadata: {
      extension_version: chrome.runtime.getManifest().version,
      worker_page_focus_required: false,
      tab_count: tabs.length,
      bound_tab_id: bound?.id || null,
      bound_url: bound?.url || "",
      bound_title: bound?.title || "",
      models: modelData.models || [],
      current_model: modelData.current_model || "default",
      capabilities: ["text", "vision", "file-understanding", "image-generation", "model-selection", "diagnostics", "estimated-token-usage"],
      windows_native_page_diagnostic_version:globalThis.__CHAT2API_WINDOWS_NATIVE_PAGE_DIAG_V1__?.version || "",
      windows_native_tool_version:nativeTool.version||"",
      windows_native_tool_sha256:nativeTool.sha256||"",
      windows_native_tool_ready:nativeTool.ready===true,
      ...nativeCapacityControlMetadata(),
    },
  });
}

async function handleServerMessage(message) {
  if (message.type === "heartbeat.ack" || message.type === "server.hello") return;
  if (message.type === "extension.control") {
    const controller = globalThis.__CHAT2API_CAPACITY_CONTROL_V35__;
    if (controller && typeof controller.handle === "function") {
      return controller.handle(message);
    }
    const error = "Native capacity dispatcher is ready but Capacity controller v35 is unavailable";
    await trySendSocket({
      type: "extension.control.result",
      control_id: String(message?.control_id || ""),
      action: String(message?.action || ""),
      ok: false,
      data: {},
      error,
      metadata: {
        ...nativeCapacityControlMetadata(),
        extension_control_last_error: error,
      },
    });
    return;
  }
  if (message.type === "chat.request") {
    const handlerStarted = performance.now();
    const timing = value => typeof value === "number" && Number.isFinite(value) && value >= 0
      ? Math.round(value * 10) / 10 : null;
    const workerTimings = {
      worker_dispatch_queue_wait_ms: timing(message.__chat2api_worker_dispatch_queue_wait_ms),
      worker_route_resolve_ms: timing(message.__chat2api_worker_route_resolve_ms),
      worker_route_reallocation_ms: timing(message.__chat2api_worker_route_reallocation_ms),
      worker_target_tab_lookup_ms: null,
      worker_ensure_content_ms: null,
      worker_tabs_send_message_ms: null,
    };
    let failureStage = "target-tab-lookup";
    try {
      let stageStarted = performance.now();
      const tab = await resolveTargetTab();
      workerTimings.worker_target_tab_lookup_ms = Math.max(0, Math.round((performance.now() - stageStarted) * 10) / 10);
      failureStage = "ensure-content";
      stageStarted = performance.now();
      await ensureContent(tab.id);
      workerTimings.worker_ensure_content_ms = Math.max(0, Math.round((performance.now() - stageStarted) * 10) / 10);
      failureStage = "content-script-message";
      stageStarted = performance.now();
      // Exact local fence: cancellation may have arrived while routing or
      // injecting this tab. Do not send a late command after that intent.
      if (typeof message.__chat2api_before_content_send === "function")
        message.__chat2api_before_content_send();
      const response = await chrome.tabs.sendMessage(tab.id, {
        type: "chat2api.request",
        requestId: message.request_id,
        prompt: message.prompt,
        attachments: message.attachments || [],
        options: message.options || {},
      });
      workerTimings.worker_tabs_send_message_ms = Math.max(0, Math.round((performance.now() - stageStarted) * 10) / 10);
      if (!response?.ok) throw new Error(response?.error || "ChatGPT tab rejected the request");
      // This response is the content-script's request-v6 acceptance ACK, not
      // proof that ChatGPT has started generating or that the request succeeded.
      if (response.controller === "request-v6" && !response.reroute_pending &&
          (response.request_id === undefined || response.request_id === message.request_id)) {
        await trySendSocket({
          type: "chat.diagnostics",
          request_id: message.request_id,
          diagnostics: {
            worker_content_dispatch_ack_v1: true,
            worker_content_dispatch_ack_source: "background-tabs-sendMessage-request-v6",
            ...workerTimings,
            worker_tab_handler_to_content_ack_ms: Math.max(0, Math.round((performance.now() - handlerStarted) * 10) / 10),
          },
        });
      }
    } catch (error) {
      if (error?.code === "chat_cancelled_before_content_dispatch") throw error;
      const detail = String(error?.message || error);
      if (message?.routing?.api_key_id && /No tab with id:\s*\d+/i.test(detail)) {
        // Only the conversation dispatcher may reallocate a routed tab.
        // No chat2api.request ACK was received, so a single pre-dispatch
        // retry is safe and must not emit a competing terminal here.
        error.code = "routed_tab_disappeared_before_ack";
        error.stage = "tab-dispatch";
        throw error;
      }
      await trySendSocket({
        type: "chat.error", request_id: message.request_id, error: detail,
        diagnostics: {
          ...workerTimings,
          worker_dispatch_failure_stage: failureStage,
          worker_tab_handler_to_failure_ms: Math.max(0, Math.round((performance.now() - handlerStarted) * 10) / 10),
        },
      });
    }
    return;
  }
  if (message.type === "chat.cancel") {
    try {
      const tab = await resolveTargetTab();
      await ensureContent(tab.id);
      const response = await chrome.tabs.sendMessage(tab.id, { type: "chat2api.cancel", requestId: message.request_id });
      await trySendSocket({type:"chat.diagnostics",request_id:message.request_id,
        diagnostics:{worker_cancel_delivery:response?.matched_request === true ? "matched-active-request" :
          response?.matched_request === false ? "not-active" : "unverified-ack"}});
    } catch (error) {
      // A failed delivery does not prove that the original request stopped.
      // Keep the Broker's existing terminal/watchdog authority; report only
      // bounded delivery evidence rather than inventing chat.cancelled.
      await trySendSocket({type:"chat.diagnostics",request_id:message.request_id,
        diagnostics:{worker_cancel_delivery:"delivery-failed"}});
    }
  }
}

async function pair({ serverUrl, pairingCode, extensionName, force = false, autoBind = undefined }) {
  const cleanServer = String(serverUrl || DEFAULTS.serverUrl).trim().replace(/\/$/, "");
  const savedPairingCode = String(pairingCode || "");
  const savedExtensionName = String(extensionName || "Chrome").trim() || "Chrome";
  const existing = await config();
  const sameServer = cleanServer === String(existing.serverUrl || "").replace(/\/$/, "");
  if (!force && sameServer && existing.clientId && existing.clientToken) {
    await chrome.storage.local.set({
      serverUrl: cleanServer,
      pairingCode: savedPairingCode || existing.pairingCode,
      extensionName: savedExtensionName,
      autoBind: autoBind === undefined ? existing.autoBind : Boolean(autoBind),
    });
    if (socket) socket.close(4000, "Reconnect requested");
    await connectSocket();
    return { client_id: existing.clientId, reused: true };
  }
  const response = await fetch(`${cleanServer}/api/extensions/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Pairing-Code": savedPairingCode },
    body: JSON.stringify({ name: savedExtensionName, browser_name: "Chrome", version: chrome.runtime.getManifest().version, metadata: { runtime_id: chrome.runtime.id } }),
  });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try { detail = (await response.json()).detail || detail; } catch (_) {}
    throw new Error(detail);
  }
  const result = await response.json();
  await chrome.storage.local.set({
    serverUrl: cleanServer,
    pairingCode: savedPairingCode,
    extensionName: savedExtensionName,
    clientId: result.client_id,
    clientToken: result.token,
    autoBind: autoBind === undefined ? existing.autoBind : Boolean(autoBind),
    pairedAt: new Date().toISOString(),
  });
  if (socket) socket.close(4000, "Re-pairing");
  await connectSocket({ newIdentity: true });
  return result;
}

async function connectSocket() {
  clearTimeout(reconnectTimer);
  clearInterval(keepAliveTimer);
  const settings = await config();
  if (!settings.clientId || !settings.clientToken) { await updateState("unpaired"); return; }
  if (socket && [WebSocket.OPEN, WebSocket.CONNECTING].includes(socket.readyState)) return;
  if (socket) rejectPendingVoiceEventAcks("socket-replaced-before-broker-ack",socket);
  await updateState("connecting");
  // The eager startup call can predate installation of the single-flight wrapper.
  if (socket && [WebSocket.OPEN, WebSocket.CONNECTING].includes(socket.readyState)) return;
  let connection;
  try {
    connection = new WebSocket(wsUrl(settings.serverUrl, settings.clientId, settings.clientToken));
    connection.chat2apiCreatedAt = Date.now();
    socket = connection;
    beginVoiceResumeGate(connection);
  } catch (error) {
    await updateState("error", `${String(error?.message || error)} · server=${serverHost(settings.serverUrl)}`);
    scheduleReconnect();
    return;
  }
  // Every handler belongs to the exact socket it was created for. A delayed
  // close/error from a replaced socket must never mark the new socket offline.
  connection.onopen = async () => {
    let voiceRecovery={requestId:"",resumed:false,ambiguous:true};
    try {
      if (socket !== connection) return;
      globalThis.__CHAT2API_RECONNECT_BACKOFF_V1__?.opened(connection);
      reconnectAttempt = 0;
      await updateState("connected");
      if (socket !== connection) return;
      const nativeTool=await (globalThis.__CHAT2API_WINDOWS_NATIVE_PAGE_DIAG_V1__?.getToolStatus?.()
        || Promise.resolve({})).catch(()=>({}));
      if (socket !== connection) return;
      await sendSocket({
        type: "extension.hello",
        metadata: {
          extension_version: chrome.runtime.getManifest().version,
          worker_page_focus_required: false,
          runtime_id: chrome.runtime.id,
          transport_runtime_epoch: WORKER_RUNTIME_EPOCH,
          windows_native_page_diagnostic_version:globalThis.__CHAT2API_WINDOWS_NATIVE_PAGE_DIAG_V1__?.version || "",
          ...nativeCapacityControlMetadata(),
        },
      });
      if (socket !== connection) return;
      // Probe first: unrelated tab binding or status refresh failures must not
      // leave an existing Voice event queue blocked during Worker recovery.
      // The ChatGPT page owns the upstream WebRTC session.
      voiceRecovery=await recoverPageOwnedVoiceSession(connection);
      if (socket !== connection) return;
      await maybeAutoBind();
      if (socket !== connection) return;
      await sendExtensionStatus(false);
      if (socket !== connection) return;
      keepAliveTimer = setInterval(() => {
        if (socket === connection) trySendSocket({ type: "heartbeat", ts: Date.now() });
      }, 20000);
    } catch(error) {
      console.error("chat2api extension socket initialization failed",error);
      if(socket===connection){
        await updateState("error",String(error?.message||error));
        try{connection.close();}catch(_){}
      }
    } finally {
      finishVoiceResumeGate(connection,voiceRecovery);
    }
  };
  connection.onmessage = event => {
    if (socket !== connection) return;
    try {
      const message = JSON.parse(event.data);
      if (message?.type === "chat.native.video.heartbeat.ack") {
        handleNativeVideoHeartbeatAck(message,event.target);
        return;
      }
      if (message?.type === "chat.native.video.ack") {
        handleNativeVideoAck(message,event.target);
        return;
      }
      if (message?.type === "voice.event.ack") {
        handleVoiceEventAck(message,event.target);
        return;
      }
      if (message?.type === "voice.session.resume.ack") {
        handleVoiceSessionResumeAck(message,event.target);
        return;
      }
      if (message?.type === "chat.native.ack") {
        const key = nativeAckKey(message);
        const pending = pendingNativeAcks.get(key);
        if (!pending || pending.socket !== event.target) return;
        clearTimeout(pending.timer);
        pendingNativeAcks.delete(key);
        pending.resolve({ok:message.ok===true,committed:message.committed===true,
          error:String(message.error || "").slice(0,80)});
        return;
      }
      if (message?.type === "chat.file.chunk.ack") {
        const key = fileChunkKey(message);
        const pending = pendingFileChunkAcks.get(key);
        if (!pending || pending.socket !== event.target && pending.socket !== socket) return;
        clearTimeout(pending.timer);
        pendingFileChunkAcks.delete(key);
        pending.resolve({ok:message.ok===true,error:String(message.error || "").slice(0,100)});
        return;
      }
      handleServerMessage(message).catch(console.error);
    } catch (error) { console.warn("chat2api invalid server message", error); }
  };
  connection.onerror = () => {
    if (socket !== connection) return;
    finishVoiceResumeGate(connection,{requestId:"",resumed:false,ambiguous:true});
    updateState("error", `WebSocket connection error · server=${serverHost(settings.serverUrl)}`);
  };
  connection.onclose = event => {
    rejectPendingNativeVideoAcks("socket-closed-before-video-ack",connection);
    rejectPendingVoiceEventAcks("socket-closed-before-broker-ack",connection);
    rejectPendingVoiceSessionResumeAcks("socket-closed-before-voice-session-resume",connection);
    finishVoiceResumeGate(connection,{requestId:"",resumed:false,ambiguous:true});
    const isCurrentConnection = socket === connection;
    const cutoffWallMs = isCurrentConnection ? Date.now() : Number(socket?.chat2apiCreatedAt || Date.now());
    void stopNativeVideoStreamsOnDisconnect(cutoffWallMs);
    if (!isCurrentConnection) return;
    globalThis.__CHAT2API_RECONNECT_BACKOFF_V1__?.closed(connection);
    socket = null;
    rejectPendingFileChunks("socket-closed-before-server-ack");
    rejectPendingNativeAcks("socket-closed-before-native-ack");
    clearInterval(keepAliveTimer);
    if (event.code === 4401 && globalThis.recoverRejectedToken) {
      globalThis.__CHAT2API_RECONNECT_BACKOFF_V1__?.reset();
      globalThis.recoverRejectedToken(settings).catch(console.warn);
      return;
    }
    const detail = event.reason || `WebSocket closed (${event.code}${event.wasClean ? ", clean" : ", abnormal"})`;
    updateState("disconnected", `${detail} · server=${serverHost(settings.serverUrl)}`);
    scheduleReconnect();
  };
}
async function stopNativeVideoStreamsOnDisconnect(cutoffWallMs){
  try{
    const tabs=await chrome.tabs.query({url:["https://chatgpt.com/*","https://www.chatgpt.com/*","https://chat.openai.com/*"]});
    await Promise.all(tabs.filter(tab=>Number.isInteger(tab.id)).map(tab=>
      chrome.tabs.sendMessage(tab.id,{type:"chat2api.native.video.stop-before",
        cutoff_wall_ms:Number(cutoffWallMs)}).catch(()=>null)));
  }catch(_){}
}
function scheduleReconnect() {
  clearTimeout(reconnectTimer);
  reconnectAttempt += 1;
  reconnectTimer = setTimeout(() => connectSocket().catch(console.error), Math.min(30000, 1000 * 2 ** Math.min(reconnectAttempt, 5)));
}

function arrayBufferToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  return btoa(binary);
}
async function fetchAttachment(fileId, requestId) {
  const settings = await config();
  if (!settings.clientId || !settings.clientToken) throw new Error("Extension is not paired");
  const request = String(requestId || "");
  if (!/^[A-Za-z0-9_-]{6,120}$/.test(request)) {
    throw new Error("Attachment download requires its original request ID");
  }
  const url = `${String(settings.serverUrl).replace(/\/$/, "")}/api/extensions/files/${encodeURIComponent(fileId)}?request_id=${encodeURIComponent(request)}&client_id=${encodeURIComponent(settings.clientId)}&token=${encodeURIComponent(settings.clientToken)}`;
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) throw new Error(`Attachment ${fileId} download failed: HTTP ${response.status}`);
  const encodedFilename = response.headers.get("X-Chat2API-Filename") || fileId;
  const filenameEncoding = response.headers.get("X-Chat2API-Filename-Encoding") || "";
  let filename = encodedFilename;
  if (filenameEncoding === "percent-utf8") {
    try {
      filename = decodeURIComponent(encodedFilename);
    } catch {
      filename = fileId;
    }
  }
  const mimeType = response.headers.get("Content-Type") || "application/octet-stream";
  const buffer = await response.arrayBuffer();
  return { file_id: fileId, filename, mime_type: mimeType, size: buffer.byteLength, base64: arrayBufferToBase64(buffer) };
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message.type === "chat2api.native.video.heartbeat") {
    const event=message.event;
    if(event?.type!=="chat.native.video.heartbeat" ||
        !/^[A-Za-z0-9_-]{6,120}$/.test(String(event.request_id||"")) ||
        !/^[a-f0-9]{32}$/.test(String(event.stream_id||"")) ||
        !Number.isInteger(event.revision) || event.revision<1 ||
        !/^[a-f0-9]{32}$/.test(String(event.heartbeat_id||""))){
      sendResponse({ok:false,error:"invalid-video-heartbeat"});
      return false;
    }
    awaitNativeVideoHeartbeat(event).then(async result=>{
      if(result.ok)await renewNativeVideoTabRoute(event.request_id,_sender);
      sendResponse(result);
    }).catch(()=>sendResponse({ok:false}));
    return true;
  }
  if (message.type === "chat2api.native.video.batch") {
    awaitNativeVideoAck(message.event).then(async result=>{
      if(result.ok)await renewNativeVideoTabRoute(message.event.request_id,_sender);
      sendResponse(result);
    })
      .catch(error=>sendResponse({ok:false,error:String(error?.message || error)}));
    return true;
  }
  if (message.type === "chat2api.native.ack") {
    awaitNativeAck(message.event).then(sendResponse)
      .catch(error=>sendResponse({ok:false,committed:false,error:String(error?.message || error)}));
    return true;
  }
  if (message.type === "chat2api.file.chunk") {
    awaitFileChunkAck(message.event).then(sendResponse)
      .catch(error=>sendResponse({ok:false,error:String(error?.message || error)}));
    return true;
  }
  if (message.type === "chat2api.event") {
    const event = message.event;
    if (event?.kind === "voice-live" &&
        ["image.started","image.progress","image.diagnostics"].includes(event.type)) {
      awaitVoiceEventAck(event).then(sendResponse)
        .catch(error=>sendResponse({ok:false,error:String(error?.message || error)}));
      return true;
    }
    trySendSocket(event).then(sent => sendResponse({
      ok: sent,
      error: sent ? "" : "server-websocket-disconnected-or-send-failed",
    }));
    return true;
  }
  if (message.type === "chat2api.attachment.fetch") {
    fetchAttachment(message.fileId, message.requestId).then(data => sendResponse({ ok: true, data })).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }));
    return true;
  }
  if (message.type === "popup.status") { Promise.all([config(), chatTabs()]).then(([settings, tabs]) => sendResponse({ ok: true, settings, tabs })); return true; }
  if (message.type === "popup.pair") { pair(message).then(data => sendResponse({ ok: true, data })).catch(error => sendResponse({ ok: false, error: String(error?.message || error) })); return true; }
  if (message.type === "popup.connect") { connectSocket().then(() => sendResponse({ ok: true })).catch(error => sendResponse({ ok: false, error: String(error?.message || error) })); return true; }
  if (message.type === "popup.discoverModels") {
    resolveTargetTab().then(tab => discoverModels(tab, true)).then(data => sendExtensionStatus(false).then(() => sendResponse({ ok: true, data }))).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }));
    return true;
  }
  if (message.type === "popup.bind") {
    chrome.tabs.query({ active: true, currentWindow: true }).then(async tabs => {
      const tab = tabs[0];
      if (!tab?.id || !isChatGptUrl(tab.url || "")) throw new Error("The active tab is not ChatGPT");
      await ensureContent(tab.id);
      await chrome.storage.local.set({ boundTabId: tab.id, autoBind: false, modelsUpdatedAt: 0 });
      await sendExtensionStatus(false);
      sendResponse({ ok: true, tab: { id: tab.id, title: tab.title, url: tab.url } });
    }).catch(error => sendResponse({ ok: false, error: String(error?.message || error) }));
    return true;
  }
  if (message.type === "popup.unbind") {
    chrome.storage.local.set({ boundTabId: null }).then(async () => { await sendExtensionStatus(false); sendResponse({ ok: true }); });
    return true;
  }
  return false;
});
chrome.tabs.onRemoved.addListener(tabId => { config().then(settings => { if (settings.boundTabId === tabId) chrome.storage.local.set({ boundTabId: null }); }); });
chrome.tabs.onUpdated.addListener((_tabId, changeInfo) => { if (changeInfo.status === "complete") maybeAutoBind().then(() => sendExtensionStatus(false)).catch(() => {}); });
chrome.alarms.create("chat2api-keepalive", { periodInMinutes: 1 });
chrome.alarms.onAlarm.addListener(alarm => {
  if (alarm.name !== "chat2api-keepalive") return;
  if (socketReady()) { trySendSocket({ type: "heartbeat", ts: Date.now() }); sendExtensionStatus(false).catch(() => {}); }
  else connectSocket().catch(() => {});
});
chrome.runtime.onInstalled.addListener(() => connectSocket().catch(console.error));
chrome.runtime.onStartup.addListener(() => connectSocket().catch(console.error));
connectSocket().catch(console.error);
