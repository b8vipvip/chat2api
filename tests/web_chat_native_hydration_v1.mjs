import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const source = readFileSync("app/chat_client_v1.js","utf8");
const onceStart = source.indexOf("  async function hydrateNativeSnapshotOnce(");
const onceEnd = source.indexOf("  async function refreshNativeSnapshot(",onceStart);
assert.ok(onceStart >= 0 && onceEnd > onceStart);
const start = source.indexOf("  async function hydrateNativeSnapshots(");
const end = source.indexOf("  function resumePendingMessages(",start);
assert.ok(start >= 0 && end > start);

const latest = {
  id:"latest-conversation",
  model:"gpt-5.6-sol",
  messages:[
    {role:"assistant",requestId:"latest-1"},
    {role:"user",content:"A question"},
    {role:"assistant",requestId:"latest-2"},
  ],
};
const older = {
  id:"older-conversation",
  model:"gpt-5.6-sol",
  messages:Array.from({length:30},(_,index)=>({
    role:"assistant",
    requestId:"older-" + (index + 1),
    pending:index === 29,
  })),
};
const state = {
  activeConversationId:latest.id,
  conversations:[latest,older],
  voiceActive:false,
  streaming:false,
  pendingConversationDeletes:new Set(),
  nativeSnapshots:new Map(),
  nativeSnapshotHydrationInFlight:new Set(),
  nativeSnapshotNotFound:new Set(),
  pendingImages:[],
  pendingImagesConversationId:"",
  pendingFiles:[],
  pendingFilesConversationId:"",
  selectedModel:"gpt-5.6-sol",
  models:[{id:"gpt-5.6-sol",capabilities:["text"]}],
};
const fetched = [];
const streams = [];
const hydrateNativeSnapshots = vm.runInNewContext(
  source.slice(onceStart,onceEnd) + "\n" + source.slice(start,end) + "\nhydrateNativeSnapshots",
  {
    state,
    refreshNativeSnapshot:async requestId=>{fetched.push(requestId);return true;},
    streamNativeContent:requestId=>{streams.push(requestId);return Promise.resolve();},
    Promise,Set,
  },
);
await hydrateNativeSnapshots();
assert.deepEqual(fetched,["latest-1","latest-2"],
  "bootstrap must hydrate the active conversation, not the last 24 requests of an older conversation");
assert.deepEqual(streams,[]);

const switchStart = source.indexOf("  function setActiveConversation(");
const switchEnd = source.indexOf("  function deleteConversation(",switchStart);
assert.ok(switchStart >= 0 && switchEnd > switchStart);
const urlSyncStart = source.indexOf("  function setSidebarLocation(");
const urlSyncEnd = source.indexOf("  function createConversation(",urlSyncStart);
assert.ok(urlSyncStart >= 0 && urlSyncEnd > urlSyncStart);
const location = {href:"https://chat.example/chat?view=new&keep=1#history"};
const historyState = {restoreScroll:true};
const historyUpdates = [];
const history = {
  state:historyState,
  replaceState(value, title, url) {
    assert.equal(value,historyState);
    assert.equal(title,"");
    assert.equal(url.origin,"https://chat.example");
    location.href = url.href;
    historyUpdates.push(url.href);
  },
};
let rendered = 0;
let lastRequestedConversation = "";
const modelSelectorStart = source.indexOf("  function selectAvailableTextModel(");
const modelSelectorEnd = source.indexOf("  async function loadModels(",modelSelectorStart);
assert.ok(modelSelectorStart >= 0 && modelSelectorEnd > modelSelectorStart);
const switchConversation = vm.runInNewContext(
  source.slice(modelSelectorStart,modelSelectorEnd) + source.slice(urlSyncStart,urlSyncEnd) +
  source.slice(switchStart,switchEnd) + "\nsetActiveConversation",
  {
    state, URL, window:{location,history},
    toast(){throw Error("switch should be allowed");},
    currentConversation:()=>state.conversations.find(c=>c.id === state.activeConversationId),
    $:()=>({value:""}),
    loadModels(){},
    renderAll(){rendered+=1;},
    pruneInactiveNativeSnapshots(){},
    hydrateNativeSnapshots:async conversationId=>{
      lastRequestedConversation=conversationId;
      return hydrateNativeSnapshots(conversationId);
    },
    document:{body:{classList:{remove(){}}}},
  },
);
fetched.length = 0;
switchConversation(older.id);
await new Promise(resolve=>setImmediate(resolve));
assert.equal(rendered,1);
assert.equal(state.activeConversationId,older.id);
assert.equal(lastRequestedConversation,older.id);
assert.deepEqual(historyUpdates,["https://chat.example/chat?keep=1&conversation=older-conversation#history"],
  "a sidebar switch replaces the stale draft route without losing unrelated URL state");
assert.deepEqual(fetched,["older-30",...Array.from({length:8},(_,index)=>"older-" + (index + 22))],
  "switching must hydrate the pending request plus only the latest eight completed snapshots");
assert.deepEqual(streams,["older-30"],
  "pending native content must restart its sidecar stream when the conversation is selected");

// GET hydration and the SSE sidecar race independently. A delayed GET (or
// 404) must never overwrite the revision or archive state received meanwhile.
const byteSizeStart = source.indexOf("  function nativeSnapshotByteSize(");
const byteSizeEnd = source.indexOf("\n  function selectNativeSnapshotEvictions(",byteSizeStart);
assert.ok(byteSizeStart >= 0 && byteSizeEnd > byteSizeStart);
const snapshotStart = source.indexOf("  function assistantMessageForRequest(");
const snapshotEnd = source.indexOf("  function consumeNativeSseFrame(",snapshotStart);
assert.ok(snapshotStart >= 0 && snapshotEnd > snapshotStart);
const target = {role:"assistant",requestId:"native-race"};
const targetConversation = {id:"race-conversation",messages:[target]};
const raceState = {conversations:[targetConversation],nativeSnapshots:new Map(),nativeSnapshotNotFound:new Set(),nativeInterruptedSnapshots:new WeakSet(),nativeSnapshotHydrationInFlight:new Set()};
let finishFetch;
let fallbackResponse = {ok:false,status:404};
let raceRenders = 0;
const {applyNativeSnapshot,refreshNativeSnapshot,hydrateNativeSnapshotOnce,nativeSnapshotForMessage,pruneInactiveNativeSnapshots} = vm.runInNewContext(
  source.slice(byteSizeStart,byteSizeEnd) + "\n" + source.slice(snapshotStart,snapshotEnd) + "\n({applyNativeSnapshot,refreshNativeSnapshot,hydrateNativeSnapshotOnce,nativeSnapshotForMessage,pruneInactiveNativeSnapshots})",
  {
    state:raceState,
    MAX_NATIVE_SNAPSHOT_NOT_FOUND:256,
    window:{Chat2APINativeRendererV1:{validateSnapshot:s=>Boolean(s && Number.isInteger(s.revision))}},
    currentConversation:()=>targetConversation,
    renderMessages:()=>{raceRenders+=1;},
    fetch:url=>String(url).endsWith("/native-content/recovery-preview")
      ? Promise.resolve(fallbackResponse)
      : new Promise(resolve=>{finishFetch=resolve;}),
  },
);
const snapshot = (revision,finality="live-provisional",assets=[])=>({
  revision,finality,assets,files:[],root:{tag:"div",text:"revision "+revision},
});
const v1 = snapshot(1);
const v2 = snapshot(2);
const v2WithMedia = snapshot(2,"live-provisional",["verified-media"]);
const v2Final = snapshot(2,"verified-final",["verified-media"]);
assert.equal(applyNativeSnapshot("native-race",v1),true);
let hydration = refreshNativeSnapshot("native-race");
assert.equal(applyNativeSnapshot("native-race",v2),true);
finishFetch({ok:true,status:200,json:async()=>v1});
assert.equal(await hydration,false);
assert.equal(raceState.nativeSnapshots.get("native-race"),v2);
const beforeStaleRender = raceRenders;
assert.equal(applyNativeSnapshot("native-race",v1),false);
assert.equal(raceRenders,beforeStaleRender);

hydration = refreshNativeSnapshot("native-race");
assert.equal(applyNativeSnapshot("native-race",v2WithMedia),true);
finishFetch({ok:true,status:200,json:async()=>v2});
assert.equal(await hydration,false,"same-revision archive data must not regress");
assert.equal(JSON.stringify(raceState.nativeSnapshots.get("native-race")),JSON.stringify(v2WithMedia));
// A late same-revision SSE replay without archived media must not erase the
// media envelope that arrived first. A conflicting DOM tree cannot reuse a revision.
assert.equal(applyNativeSnapshot("native-race",v2),false,"same-revision SSE replay cannot remove media");
assert.equal(raceState.nativeSnapshots.get("native-race").assets[0],"verified-media");
const conflictingTree = snapshot(2,"live-provisional",["verified-media"]);
conflictingTree.root.text = "conflicting tree";
assert.equal(applyNativeSnapshot("native-race",conflictingTree),false,"one DOM revision identifies one immutable tree");

const processingFile = snapshot(2,"live-provisional",["verified-media"]);
processingFile.files = [{filename:"report.pdf",mime_type:"application/pdf",bytes:12,status:"processing"}];
assert.equal(applyNativeSnapshot("native-race",processingFile),true);
const readyFile = snapshot(2,"live-provisional",["verified-media"]);
readyFile.files = [{filename:"report.pdf",mime_type:"application/pdf",bytes:12,status:"ready",url:"https://chat.example/api/generated-files/abcdef/token_12345678"}];
assert.equal(applyNativeSnapshot("native-race",readyFile),true);
assert.equal(raceState.nativeSnapshots.get("native-race").files[0].status,"ready");
assert.equal(applyNativeSnapshot("native-race",processingFile),false,"late archive-pending event cannot downgrade a ready file");
assert.equal(raceState.nativeSnapshots.get("native-race").files[0].url,readyFile.files[0].url);

// A same-revision GET that completes after a concurrent SSE update may still
// contribute a newer archive envelope without replacing the immutable tree.
hydration = refreshNativeSnapshot("native-race");
const v2ReadyWithLaterFile = snapshot(2,"live-provisional",["verified-media"]);
v2ReadyWithLaterFile.files = [{filename:"audio.wav",mime_type:"audio/wav",bytes:42,status:"ready",url:"https://chat.example/api/generated-files/ghijkl/token_abcdefgh"}];
finishFetch({ok:true,status:200,json:async()=>v2ReadyWithLaterFile});
assert.equal(await hydration,true);
assert.equal(raceState.nativeSnapshots.get("native-race").files.length,2);

hydration = refreshNativeSnapshot("native-race");
const v3 = snapshot(3);
assert.equal(applyNativeSnapshot("native-race",v3),true);
finishFetch({ok:false,status:404});
assert.equal(await hydration,false);
assert.equal(raceState.nativeSnapshots.get("native-race"),v3,"stale 404 must not erase a fresh snapshot");
assert.equal(raceState.nativeSnapshotNotFound.has("native-race"),false,"stale 404 must not poison later hydration after a concurrent positive snapshot");

hydration = refreshNativeSnapshot("native-race");
finishFetch({ok:false,status:404});
assert.equal(await hydration,false);
assert.equal(raceState.nativeSnapshots.has("native-race"),false,"current provisional 404 still clears stale content");
assert.equal(target.nativeFinality,undefined);

assert.equal(applyNativeSnapshot("native-race",v2WithMedia),true);
hydration = refreshNativeSnapshot("native-race");
finishFetch({ok:true,status:200,json:async()=>v2Final});
assert.equal(await hydration,true,"a current GET can promote the same revision to verified final");
assert.equal(target.nativeFinality,"verified-final");
assert.equal(applyNativeSnapshot("native-race",v2WithMedia),false,"same-revision provisional replay cannot downgrade finality");
assert.equal(JSON.stringify(raceState.nativeSnapshots.get("native-race")),JSON.stringify(v2Final));

// A pending request can legitimately have no native archive yet. A 404
// from before finality must not suppress later owner-scoped hydration.
for (const completeDuringFetch of [false,true]) {
  const pendingTarget={role:"assistant",requestId:"native-pending-404-"+completeDuringFetch,
    pending:true,recoveryStatus:"recovering",content:"received text"};
  targetConversation.messages.push(pendingTarget);
  fallbackResponse={ok:false,status:404};
  hydration=hydrateNativeSnapshotOnce(pendingTarget.requestId);
  if(completeDuringFetch){pendingTarget.pending=false;pendingTarget.recoveryStatus="completed";}
  finishFetch({ok:false,status:404});
  assert.equal(await hydration,false);
  assert.equal(raceState.nativeSnapshotNotFound.has(pendingTarget.requestId),false,
    "an archive 404 that began pending is not terminal evidence");
  pendingTarget.pending=false;pendingTarget.recoveryStatus="completed";
  hydration=hydrateNativeSnapshotOnce(pendingTarget.requestId);
  finishFetch({ok:true,status:200,json:async()=>snapshot(1,"verified-final")});
  assert.equal(await hydration,true,"later final archive remains recoverable");
  assert.equal(nativeSnapshotForMessage(pendingTarget).finality,"verified-final");
  assert.equal(raceState.nativeSnapshotHydrationInFlight.size,0);
}
const trulyAbsent={role:"assistant",requestId:"native-terminal-404",pending:false,recoveryStatus:"error"};
targetConversation.messages.push(trulyAbsent);
hydration=hydrateNativeSnapshotOnce(trulyAbsent.requestId);
finishFetch({ok:false,status:404});
assert.equal(await hydration,false);
assert.equal(raceState.nativeSnapshotNotFound.has(trulyAbsent.requestId),true,
  "a current terminal 404 must still suppress repeated automatic reads");
assert.equal(await hydrateNativeSnapshotOnce(trulyAbsent.requestId),false);

// A failed request can hydrate its separately persisted inert recovery tree.
raceState.user = {user_id:"preview-owner"};
raceState.storageKey = "preview-storage";
const interruptedSnapshot = {...snapshot(3),interrupted_preview:true};
fallbackResponse = {ok:true,status:200,json:async()=>interruptedSnapshot};
hydration = refreshNativeSnapshot("native-interrupted");
finishFetch({ok:false,status:404});
assert.equal(await hydration,true);
const interruptedAccepted = raceState.nativeSnapshots.get("native-interrupted");
assert.equal(interruptedAccepted.interrupted_preview,true);
assert.equal(raceState.nativeInterruptedSnapshots.has(interruptedAccepted),true,
  "recovery preview must enter the interrupted, read-only rendering lane");

// The recovery endpoint is a different, inert projection of the same revision.
// The ordinary same-revision DOM invariant must remain strict on the normal lane.
raceState.user = {user_id:"preview-owner"};
raceState.storageKey = "preview-storage";
const interruptedTarget = {role:"assistant",requestId:"native-preview-race",pending:false,recoveryStatus:"error"};
targetConversation.messages.push(interruptedTarget);
const livePreview = {...snapshot(4,"live-provisional",["prior-media"]),
  root:{tag:"div",children:[{tag:"p",text:"reply"},{tag:"button",text:"copy"}]}};
const inertPreview = {...snapshot(4),interrupted_preview:true,
  root:{tag:"div",children:[{tag:"p",text:"reply"}]}};
assert.equal(applyNativeSnapshot(interruptedTarget.requestId,livePreview),true);
assert.equal(applyNativeSnapshot(interruptedTarget.requestId,inertPreview),false,
  "ordinary native snapshots cannot replace a same-revision tree");
fallbackResponse = {ok:true,status:200,json:async()=>inertPreview};
hydration = refreshNativeSnapshot(interruptedTarget.requestId);
finishFetch({ok:false,status:404});
assert.equal(await hydration,true,"authoritative interrupted recovery must use its own inert projection");
const recovered = raceState.nativeSnapshots.get(interruptedTarget.requestId);
assert.equal(recovered.root.children.length,1);
assert.equal(recovered.assets.length,0);
assert.equal(recovered.files.length,0);
assert.equal(raceState.nativeInterruptedSnapshots.has(recovered),true);
assert.equal(nativeSnapshotForMessage(interruptedTarget).root.children.length,1);
interruptedTarget.recoveryStatus="stalled";
assert.equal(nativeSnapshotForMessage(interruptedTarget).root.children.length,1,
  "authoritative stalled recovery preview must render through the existing inert lane");
assert.equal(nativeSnapshotForMessage(interruptedTarget).assets.length,0);
assert.equal(nativeSnapshotForMessage(interruptedTarget).files.length,0);
interruptedTarget.pending=true;
assert.equal(nativeSnapshotForMessage(interruptedTarget),null);
interruptedTarget.pending=false;
interruptedTarget.recoveryStatus="completed";
assert.equal(nativeSnapshotForMessage(interruptedTarget),null);
interruptedTarget.recoveryStatus="error";
assert.equal(applyNativeSnapshot(interruptedTarget.requestId,livePreview),false,
  "the original live replay cannot replace the inert projection");

assert.equal(applyNativeSnapshot(interruptedTarget.requestId,snapshot(6)),false,
  "a later live-only replay cannot reactivate an already interrupted preview");
const envelopeTarget={role:"assistant",requestId:"native-preview-envelope",pending:false,recoveryStatus:"error"};
targetConversation.messages.push(envelopeTarget);
const mediaEnvelope = snapshot(4,"live-provisional",["old-media"]);
mediaEnvelope.files=[{filename:"report.pdf",status:"processing"}];
assert.equal(applyNativeSnapshot(envelopeTarget.requestId,mediaEnvelope),true);
const sameTreeProjection={...snapshot(4),interrupted_preview:true};
fallbackResponse={ok:true,status:200,json:async()=>sameTreeProjection};
hydration=refreshNativeSnapshot(envelopeTarget.requestId);
finishFetch({ok:false,status:404});
assert.equal(await hydration,true);
assert.equal(raceState.nativeSnapshots.get(envelopeTarget.requestId).assets.length,0);
assert.equal(raceState.nativeSnapshots.get(envelopeTarget.requestId).files.length,0,
  "a recovery projection must not inherit previous live file envelopes");

// A verified final snapshot and a newer live revision are not downgraded by a
// delayed recovery response.
fallbackResponse = {ok:true,status:200,json:async()=>({...snapshot(2),interrupted_preview:true})};
hydration = refreshNativeSnapshot("native-race");
finishFetch({ok:false,status:404});
assert.equal(await hydration,false);
assert.equal(raceState.nativeSnapshots.get("native-race").finality,"verified-final");
const newerTarget={role:"assistant",requestId:"native-preview-newer",pending:false,recoveryStatus:"error"};
targetConversation.messages.push(newerTarget);
assert.equal(applyNativeSnapshot(newerTarget.requestId,snapshot(5)),true);
fallbackResponse={ok:true,status:200,json:async()=>inertPreview};
hydration=refreshNativeSnapshot(newerTarget.requestId);
finishFetch({ok:false,status:404});
assert.equal(await hydration,false);
assert.equal(raceState.nativeSnapshots.get(newerTarget.requestId).revision,5);

// A previously received, explicitly interrupted local tree is preserved only
// after an actual archive 404 in this opt-in, owner-scoped lane. Ordinary
// provisional 404 clearance above still applies to all other callers.
const retained404Target={role:"assistant",requestId:"native-local-404",pending:false,recoveryStatus:"error"};
targetConversation.messages.push(retained404Target);
const retained404Snapshot={...snapshot(7,"live-provisional",["live-media"]),root:{tag:"table",children:[]}};
assert.equal(applyNativeSnapshot(retained404Target.requestId,retained404Snapshot),true);
raceState.nativeInterruptedSnapshots.add(retained404Snapshot);
fallbackResponse={ok:false,status:404};
hydration=refreshNativeSnapshot(retained404Target.requestId,{preserveInterruptedPreview:true});
finishFetch({ok:false,status:404});
assert.equal(await hydration,false);
assert.equal(raceState.nativeSnapshots.get(retained404Target.requestId),retained404Snapshot);
assert.equal(raceState.nativeSnapshotNotFound.has(retained404Target.requestId),true,"only actual 404 is cached");
assert.equal(nativeSnapshotForMessage(retained404Target).assets.length,0);
assert.equal(nativeSnapshotForMessage(retained404Target).files.length,0);
retained404Target.recoveryStatus="completed";
assert.equal(nativeSnapshotForMessage(retained404Target),null);
retained404Target.recoveryStatus="error";

// A malformed recovery response must not replace any previous native tree.
for(const payload of [{...inertPreview,interrupted_preview:false},{...inertPreview,assets:["nonempty"]},{...inertPreview,files:[{status:"ready"}]},{...inertPreview,finality:"verified-final"}]){
  fallbackResponse={ok:true,status:200,json:async()=>payload};
  hydration=refreshNativeSnapshot(interruptedTarget.requestId);
  finishFetch({ok:false,status:404});
  assert.equal(await hydration,false);
  assert.equal(raceState.nativeSnapshots.get(interruptedTarget.requestId),recovered);
}

// A fetch from the old account must not populate the new account's cache.
raceState.user = {user_id:"old-owner"};
raceState.storageKey = "old-storage";
hydration = refreshNativeSnapshot("native-race");
raceState.user = {user_id:"new-owner"};
raceState.storageKey = "new-storage";
finishFetch({ok:true,status:200,json:async()=>snapshot(99)});
assert.equal(await hydration,false);
assert.equal(raceState.nativeSnapshots.get("native-race").revision,2);

const pollStart = source.indexOf("  async function refreshInteractiveNativeSnapshots(");
const pollEnd = source.indexOf("  async function hydrateNativeSnapshots(",pollStart);
const pollMessages = Array.from({length:6},(_,index)=>({role:"assistant",requestId:"poll-"+index}));
const pollConversation = {id:"poll-chat",messages:pollMessages};
const pollState = {user:{user_id:"owner"},nativeSnapshots:new Map(pollMessages.map(message=>[
  message.requestId,{finality:"verified-final",revision:1,root:{tag:"input",interaction_id:"nc_1_1"}}
]))};
const polled = [],canvasPolled=[],controlPolled=[];
const pollDocument={hidden:false};
let afterRefresh=null;
const poll = vm.runInNewContext(source.slice(pollStart,pollEnd)+"\nrefreshInteractiveNativeSnapshots",{
  state:pollState,currentConversation:()=>pollConversation,document:pollDocument,
  refreshNativeSnapshot:async id=>{polled.push(id);afterRefresh?.();},
  submitNativeInteraction:async (id,action)=>{
    (action.action==="refresh_controls"?controlPolled:canvasPolled).push([id,action]);
  },
});
await poll();
assert.deepEqual(polled,["poll-5","poll-4","poll-3"]);
pollState.streaming = true;
await poll();
assert.equal(polled.length,3);
pollState.streaming=false;
await poll();
assert.deepEqual(polled.slice(3),["poll-2","poll-1","poll-0","poll-4"],"older native controls must not starve");
assert.deepEqual(controlPolled.map(row=>row[0]),["poll-5","poll-4"]);
assert.equal(controlPolled[1][1].revision,1);
for(const message of pollMessages) pollState.nativeSnapshots.set(message.requestId,{
  finality:"verified-final",revision:1,root:{tag:"canvas_raster"}});
await poll();
assert.equal(canvasPolled.length,1);
assert.equal(canvasPolled[0][0],"poll-5");
assert.equal(canvasPolled[0][1].action,"refresh_canvas");
for(const message of pollMessages) pollState.nativeSnapshots.set(message.requestId,{
  finality:"verified-final",revision:2,root:{tag:"div",children:[
    {tag:"input",interaction_id:"nc_2_1"},{tag:"img",media_index:0}
  ]}});
await poll();
assert.equal(canvasPolled.length,2);
assert.equal(canvasPolled[1][1].action,"refresh_media");
assert.equal(canvasPolled[1][1].revision,2);
assert.equal(canvasPolled[1][0],"poll-4");
for(let i=0;i<4;i++) await poll();
assert.deepEqual(canvasPolled.map(row=>row[0]),["poll-5","poll-4","poll-3","poll-2","poll-1","poll-0"],"every media card receives a sample even with six cards");
const beforeHidden=polled.length;
pollDocument.hidden=true;
await poll();
assert.equal(polled.length,beforeHidden);
pollDocument.hidden=false;
afterRefresh=()=>{pollState.voiceActive=true;};
await poll();
assert.equal(canvasPolled.length,6,"Voice start during snapshot GET fences frame submission");
assert.equal(polled.length,beforeHidden+1,"no more GETs after Voice starts");
afterRefresh=null;
pollState.voiceActive=false;
pollState.user={user_id:"other-owner"};
await poll();
assert.equal(canvasPolled.at(-1)[0],"poll-5","account change resets the media cursor");


console.log("web-chat-native-hydration-v1-passed");



target.content="authoritative final answer";
target.pending=false;
target.recoveryStatus="completed";
assert.equal(applyNativeSnapshot("native-race",snapshot(3)),false,"provisional revisions cannot hide verified-final content");
assert.equal(nativeSnapshotForMessage(target).finality,"verified-final");
assert.equal(applyNativeSnapshot("native-race",snapshot(3,"verified-final")),true);
raceState.nativeSnapshots.set("native-race",snapshot(4));
assert.equal(nativeSnapshotForMessage(target),null,"completed authoritative text must remain visible during native archive lag");
target.pending=true;
assert.equal(nativeSnapshotForMessage(target).revision,4);
target.pending=false;
target.content="";
assert.equal(nativeSnapshotForMessage(target).revision,4,"native-only answers remain visible while final archive catches up");

targetConversation.messages=Array.from({length:50},(_,i)=>({role:"assistant",requestId:"long-"+i}));
for(let i=0;i<50;i++) assert.equal(applyNativeSnapshot("long-"+i,snapshot(1,"verified-final")),true);
for(let i=0;i<50;i++) assert(raceState.nativeSnapshots.has("long-"+i),"active long conversation cannot evict its own native history");
for(let i=0;i<40;i++) applyNativeSnapshot("inactive-"+i,snapshot(1));
assert.equal([...raceState.nativeSnapshots.keys()].filter(id=>id.startsWith("inactive-")).length,24);

const largeNativeSnapshot=snapshot(1);
largeNativeSnapshot.root.text="a".repeat(1024*1024);
for(let i=0;i<10;i++) applyNativeSnapshot("large-inactive-"+i,largeNativeSnapshot);
const inactiveBytes=[...raceState.nativeSnapshots].filter(([id])=>!id.startsWith("long-"))
  .reduce((sum,[,item])=>sum+JSON.stringify(item).length*2,0);
assert(inactiveBytes<=12*1024*1024,"inactive cache must respect the byte budget");
for(let i=0;i<50;i++) assert(raceState.nativeSnapshots.has("long-"+i));


targetConversation.messages=[];
pruneInactiveNativeSnapshots();
assert(raceState.nativeSnapshots.size<=24);
assert([...raceState.nativeSnapshots.values()].reduce((sum,item)=>sum+JSON.stringify(item).length*2,0)<=12*1024*1024);
const deferStart=source.indexOf("  function nativeSnapshotCanDeferLayout(");
const deferEnd=source.indexOf("  function renderMessages(",deferStart);
const canDefer=vm.runInNewContext(source.slice(deferStart,deferEnd)+"\nnativeSnapshotCanDeferLayout",{});
assert.equal(canDefer(snapshot(1,"verified-final")),true);
for(const tag of ["canvas_raster","img","input","select","details"]){
  assert.equal(canDefer({...snapshot(1,"verified-final"),root:{tag}}),false);
}
assert.equal(canDefer({...snapshot(1,"verified-final"),files:[{filename:"a.mp4"}]}),false);
assert.equal(canDefer(snapshot(1,"live-provisional")),false);

const dynamicStart=source.indexOf("  async function refreshDynamicNativeCanvasFrames(");
const dynamicEnd=source.indexOf("  async function refreshInteractiveNativeSnapshots(",dynamicStart);
assert.ok(dynamicStart>=0 && dynamicEnd>dynamicStart);
const dynamicSource=source.slice(dynamicStart,dynamicEnd);
assert.match(source,/void refreshDynamicNativeCanvasFrames\(\);\s*\}, 1500\);/,
  "visible Web Chat schedules bounded live Canvas/WebGL refreshes"
);
const conversation={id:"canvas-conversation",messages:[
  {id:"old",role:"assistant",requestId:"req_canvas_old_123456"},
  {id:"new",role:"assistant",requestId:"req_canvas_new_123456"},
  {id:"live",role:"assistant",requestId:"req_canvas_live_123456"},
  {id:"static",role:"assistant",requestId:"req_text_123456"},
]};
const canvas=(revision,tag="canvas_raster")=>({revision,finality:"verified-final",root:{tag:"div",children:[{tag}]}});
const canvasState={user:{user_id:"owner"},storageKey:"owner-key",streaming:false,voiceActive:false,
  nativeInteractionRefreshInFlight:false,nativeSnapshots:new Map([
    ["req_canvas_old_123456",canvas(4)],["req_canvas_new_123456",canvas(7)],
    ["req_canvas_live_123456",canvas(8,"canvas_surface")],
    ["req_text_123456",{revision:1,finality:"verified-final",root:{tag:"p",text:"plain"}}],
  ])};
const actions=[];
const refreshDynamic=vm.runInNewContext(dynamicSource+"\nrefreshDynamicNativeCanvasFrames",{
  state:canvasState,document:{hidden:false},
  currentConversation:()=>conversation,
  refreshNativeSnapshot:async()=>false,
  submitNativeInteraction:async(id,value)=>{actions.push([id,value]);return {ok:true};},
  Date,Set,Promise,
});
await refreshDynamic();
await refreshDynamic();
assert.deepEqual(actions.map(item=>item[0]),["req_canvas_live_123456","req_canvas_new_123456"],
  "dynamic canvas refresh rotates through the latest bounded set of native replies");
assert.deepEqual(actions.map(item=>item[1].action),["refresh_canvas","refresh_canvas"]);
assert.ok(actions.every(item=>item[1].interaction_id==="native_refresh" && item[1].value===null));
assert.equal(canvasState.nativeInteractionRefreshInFlight,false);
canvasState.nativeCanvasRefreshRetryAt=Date.now()+10000;
const beforeBackoff=actions.length;
await refreshDynamic();
assert.equal(actions.length,beforeBackoff,"transient Worker failures use bounded backoff");
canvasState.nativeCanvasRefreshRetryAt=0;
canvasState.streaming=true;
await refreshDynamic();
assert.equal(actions.length,beforeBackoff,"do not poll while a user turn is streaming");
canvasState.streaming=false;
canvasState.voiceActive=true;
await refreshDynamic();
assert.equal(actions.length,beforeBackoff,"do not poll during Voice");


// A small playback ACK must never make a stale tab authoritative for the
// whole conversation. Preserve the original timestamp when promoting a
// periodic checkpoint, and do not replay after an account switch.
{
  const extract=(name,next)=>{
    const start=source.indexOf("  function "+name+"(");
    const end=source.indexOf("  function "+next+"(",start+1);
    assert.ok(start>=0 && end>start);
    return source.slice(start,end);
  };
  const msg={id:"message_media_01",requestId:"req_media_123456",role:"assistant"};
  const conv={id:"conv_media_01",serverRevision:3,messages:[msg]};
  const playbackState={storageKey:"owner-a",user:{user_id:"owner-a"},conversations:[conv],remoteSyncReady:true};
  const writes=[],syncs=[];
  const options=vm.runInNewContext(
    extract("normalizeMediaPlayback","mergeConversation")+"\n"+
    extract("nativePlaybackOptions","nativeSnapshotForMessage")+"\nnativePlaybackOptions",
    {state:playbackState,Date,Map,Number,JSON,encodeURIComponent,
      persistHistorySnapshot(){},
      scheduleConversationSync:id=>syncs.push(id),
      fetch:async(url,opts)=>{writes.push({url,opts});return {ok:true,json:async()=>({revision:99})};}}
  )(conv,msg);
  const stamp=Date.now()-100;
  options.onPlayback("gen_media_1234",12000,false,stamp);
  assert.equal(writes.length,0);
  options.onPlayback("gen_media_1234",12000,true,stamp);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(writes.length,1);
  assert.equal(writes[0].opts.keepalive,true);
  assert.equal(JSON.parse(writes[0].opts.body).updated_at,stamp);
  assert.equal(conv.serverRevision,3,"metadata ACK must not bypass full conversation CAS");
  options.onPlayback("gen_media_1234",1000,true,stamp-1);
  assert.equal(writes.length,1,"stale playback cannot overwrite newer progress");
  playbackState.user={user_id:"owner-b"};
  options.onPlayback("gen_media_1234",3000,true,stamp+1);
  assert.equal(writes.length,1,"stale account must not send a checkpoint");
  assert.equal(msg.mediaPlayback[0].positionMs,12000);
}


// Worker wall-clock to browser performance-clock conversion uses consistent
// wall timestamps for NTP and performance timestamps only for elapsed RTT.
{
  const start=source.indexOf("  function nativeVideoPresentationOrigin(");
  const end=source.indexOf("  const nativeVideoSessions=new Map();",start);
  assert.ok(start>=0 && end>start);
  const helper=vm.runInNewContext(source.slice(start,end)+"\nnativeVideoPresentationOrigin",{Number});
  const opened={
    server_received_at_ms:2000000000000,
    server_sent_at_ms:2000000000005,
    worker_clock:{offset_ms:30,uncertainty_ms:5,worker_wall_start_ms:2000000000400},
  };
  const origin=helper(opened,1999999999900,2000000000050,5000,5150);
  assert.ok(origin);
  assert.equal(origin.timestamp,0);
  assert.ok(Math.abs(origin.wall-5602.5)<0.01);
  assert.equal(origin.uncertainty_ms,77.5);
  assert.equal(helper({...opened,worker_clock:{...opened.worker_clock,uncertainty_ms:200}},
    1999999999900,2000000000050,5000,5150),null,"high uncertainty falls back to local playout anchoring");
  assert.equal(helper(opened,1999999999900,2000000000050,5000,5150+100),null,
    "a wall-clock jump falls back instead of corrupting the media timeline");
}


// Stopping a live preview releases its decoder canvas and restores the
// verified static PNG fallback instead of leaving a stale last video frame.
{
  const canvas={hidden:false,width:640,height:360,parentElement:{
    querySelector:()=>image,
  }};
  const image={style:{visibility:"hidden"}};
  const decoder={closed:false,close(){this.closed=true;}};
  const controller={aborted:false,abort(){this.aborted=true;}};
  const sessions=new Map([["req_stop_video",{stopped:false,channels:new Map([
    [0,{index:0,decoder}],
  ]),controller,streamId:"a".repeat(32)}]]);
  const start=source.indexOf("  async function stopNativeVideoPreview(");
  const end=source.indexOf("  async function requestNativeVideoKeyframe(",start);
  assert.ok(start>=0 && end>start);
  const stop=vm.runInNewContext(source.slice(start,end)+"\nstopNativeVideoPreview",{
    nativeVideoSessions:sessions,nativeVideoCanvas:()=>canvas,
  });
  await stop("req_stop_video",false);
  assert.equal(sessions.size,0);
  assert.equal(decoder.closed,true);
  assert.equal(controller.aborted,true);
  assert.equal(canvas.hidden,true);
  assert.equal(canvas.width,0);
  assert.equal(canvas.height,0);
  assert.equal(image.style.visibility,"");
}


// A single native Canvas may use 4K UHD; simultaneous channels share
// a bounded 12MP decoded-pixel budget and retain unique surface identities.
{
  const start=source.indexOf("  function nativeVideoChannelListValid(");
  const end=source.indexOf("  function nativeVideoPresentationOrigin(",start);
  assert.ok(start>=0 && end>start);
  const valid=vm.runInNewContext(source.slice(start,end)+"\nnativeVideoChannelListValid",{Array,Number,Set});
  assert.equal(valid([{index:0,width:3840,height:2160}]),true);
  assert.equal(valid([{index:0,width:4096,height:2160}]),true);
  assert.equal(valid([{index:0,width:4096,height:2161}]),false);
  assert.equal(valid([{index:0,width:3840,height:2160},{index:1,width:3840,height:2160}]),false);
  assert.equal(valid([{index:0,width:1280,height:720},{index:0,width:640,height:360}]),false);
  assert.equal(valid(Array.from({length:4},(_,index)=>({index,width:3072,height:960}))),true);
}


// The 1.5-second static snapshot refresh must not replace the Worker capture
// context underneath an active or currently starting continuous video stream.
{
  const activeVideos=new Map([["req_canvas_new_123456",{}]]);
  const startingVideos=new Map([["req_canvas_old_123456",{}]]);
  const guardedState={...canvasState,nativeInteractionRefreshInFlight:false,
    nativeCanvasRefreshRetryAt:0,nativeCanvasRefreshCursor:null};
  const guardedActions=[];
  const guardedRefresh=vm.runInNewContext(dynamicSource+"\nrefreshDynamicNativeCanvasFrames",{
    state:guardedState,document:{hidden:false},currentConversation:()=>conversation,
    refreshNativeSnapshot:async()=>true,
    submitNativeInteraction:async(id,value)=>{guardedActions.push([id,value]);return {ok:true};},
    nativeVideoSessions:activeVideos,nativeVideoStartTasks:startingVideos,
    Date,Set,Promise,WeakMap,
  });
  await guardedRefresh();
  assert.equal(guardedActions.length,0,
    "active and starting video streams are excluded from periodic PNG recapture");
}


// Interactive/media refresh must also leave a live Canvas capture context alone.
{
  const start=source.indexOf("  async function refreshInteractiveNativeSnapshots()");
  const end=source.indexOf("  async function hydrateNativeSnapshots(",start);
  assert.ok(start>=0 && end>start);
  const interactiveSource=source.slice(start,end);
  const requestId="req_canvas_live_123456";
  const interactiveState={user:{user_id:"owner"},storageKey:"owner-key",streaming:false,voiceActive:false,
    nativeInteractionRefreshInFlight:false,nativeSnapshots:new Map([[requestId,{
      revision:1,finality:"verified-final",root:{tag:"div",children:[
        {tag:"canvas_raster"},{tag:"button",interaction_id:"native_control_1"},
      ]},
    }]])};
  const conversationWithCanvas={id:"canvas-live",messages:[{role:"assistant",requestId}]};
  const active=new Map([[requestId,{}]]);
  const calls=[];
  const refreshInteractive=vm.runInNewContext(interactiveSource+"\nrefreshInteractiveNativeSnapshots",{
    state:interactiveState,document:{hidden:false},currentConversation:()=>conversationWithCanvas,
    nativeVideoSessions:active,nativeVideoStartTasks:new Map(),
    refreshNativeSnapshot:async id=>calls.push(["snapshot",id]),
    submitNativeInteraction:async(id,value)=>calls.push(["interaction",id,value]),
    Date,Set,Promise,
  });
  await refreshInteractive();
  assert.equal(calls.length,0,"periodic control/media recapture is skipped for active video streams");
}


// A newer verified snapshot must start a fresh video stream after an older
// start request settles; it must not be lost behind the in-flight promise.
{
  const start=source.indexOf("  const nativeVideoStartTasks=new Map();");
  const end=source.indexOf("  function resumeVisibleNativeVideo()",start);
  assert.ok(start>=0 && end>start);
  const starts=[],resolvers=[];
  const wrapper=vm.runInNewContext(source.slice(start,end)+"\nstartNativeVideoPreview",{
    startNativeVideoPreviewInner:async(_id,snapshot)=>new Promise(resolve=>{
      starts.push(snapshot.revision);resolvers.push(resolve);
    }),
    Promise,Map,
  });
  const first=wrapper("req_video_revision_123456",{revision:1});
  const second=wrapper("req_video_revision_123456",{revision:2});
  assert.deepEqual(starts,[1],"same request does not start two encoders concurrently");
  resolvers[0]();
  await first;
  await Promise.resolve();await Promise.resolve();
  assert.deepEqual(starts,[1,2],"newer revision is queued after the old start finishes");
  resolvers[1]();
  await second;
}


// The Worker monotonic media timeline is mapped onto the browser performance
// clock using bounded NTP offset and request/response transit uncertainty.
{
  const syncStart=source.indexOf("  function nativeVideoPresentationOrigin(");
  const syncEnd=source.indexOf("  const nativeVideoSessions",syncStart);
  assert.ok(syncStart>=0 && syncEnd>syncStart);
  const estimate=vm.runInNewContext(
    source.slice(syncStart,syncEnd)+"\nnativeVideoPresentationOrigin",
    {Number,Math},
  );
  const opened={
    server_received_at_ms:100020,
    server_sent_at_ms:100080,
    worker_clock:{offset_ms:10,uncertainty_ms:10,worker_wall_start_ms:100050},
  };
  const origin=estimate(opened,100000,100100,5000,5100);
  assert.equal(origin.timestamp,0);
  assert.equal(origin.wall,5200);
  assert.equal(origin.uncertainty_ms,30);
  assert.equal(estimate({...opened,worker_clock:{...opened.worker_clock,uncertainty_ms:90}},
    100000,100100,5000,5100),null,"uncertain cross-device offsets fall back to a local monotonic clock");
  assert.equal(estimate(opened,100000,100200,5000,5100),null,
    "wall-clock jumps are rejected instead of shifting the media timeline");
}

{
  const window={};
  vm.runInNewContext(readFileSync("app/chat_native_renderer_v1.js","utf8"),{window,URL,Set,Map,WeakMap});
  const scroll={tag:"button",interaction_id:"nc_1_1",control:{kind:"action",label:"Scroll to bottom",disabled:false}};
  const root={tag:"div",children:[{tag:"div",children:[scroll,{tag:"pre",text:"a = 1"}]}]};
  const state={user:{user_id:"owner"},storageKey:"one",nativeSnapshots:new Map([
    ["code",{revision:1,finality:"verified-final",root}]])};
  const calls=[];
  const refresh=vm.runInNewContext(source.slice(pollStart,pollEnd)+"\nrefreshInteractiveNativeSnapshots",{
    window,state,document:{hidden:false},currentConversation:()=>({id:"c",messages:[{role:"assistant",requestId:"code"}]}),
    refreshNativeSnapshot:async id=>calls.push("get"),submitNativeInteraction:async(id,action)=>calls.push(action.action)
  });
  await refresh();
  assert.deepEqual(calls,[],"static editor controls do not cause remote readbacks");
  state.nativeSnapshots.set("code",{revision:2,finality:"verified-final",root:{tag:"div",children:[root,
    {tag:"button",interaction_id:"nc_2_1",control:{kind:"action",label:"Run"}}]}});
  await refresh();
  assert.deepEqual(calls,["get","refresh_controls"]);
  const start=source.indexOf("  async function submitNativeInteraction(");
  const end=source.indexOf("  function consumeNativeSseFrame(",start);
  const action={interaction_id:"native_refresh",action:"refresh_controls",revision:2,value:null};
  let now=1000, status=409, detail="native-interaction-route-unavailable", sends=0;
  const submit=vm.runInNewContext(source.slice(start,end)+"\nsubmitNativeInteraction",{
    state,Date:{now:()=>now},refreshNativeSnapshot:async()=>{},fetch:async()=>{
      sends++;return {status,ok:status===200,json:async()=>({detail,ok:status===200,revision:2})};
    }
  });
  await assert.rejects(submit("code",action),/route-unavailable/);
  now+=60000;
  assert.equal((await submit("code",action)).deferred,true);
  assert.equal(sends,1);
  status=200;
  await submit("code",{...action,interaction_id:"nc_2_1",action:"activate"});
  assert.equal(sends,2,"a real user action must still reach the server");
  status=429;detail="rate limit";
  await assert.rejects(submit("code",{...action,revision:3}),/rate limit/);
  assert.equal((await submit("code",{...action,revision:3})).deferred,true);
  now+=15001;status=200;
  await submit("code",{...action,revision:3});
  state.storageKey="two";
  await submit("code",action);
  assert.equal(sends,5);
}


// Reload the client with only the tab's storage left. A failed preview is
// inert, scoped, bounded and never becomes assistant message content.
{
  const start=source.indexOf("  const previewCacheKey =");
  const end=source.indexOf("  function consumeNativeSseFrame(",start);
  assert.ok(start>0 && end>start);
  const state={user:{user_id:"A"},storageKey:"owner-A"};
  let now=1000;
  const entries=new Map();
  const sessionStorage={getItem:k=>entries.get(k),setItem:(k,v)=>entries.set(k,v),removeItem:k=>entries.delete(k)};
  const reload=()=>vm.runInNewContext(source.slice(start,end)+"\ninterruptedTextCache",
    {state,sessionStorage,Date:{now:()=>now}});
  const tree={tag:"div",children:[{tag:"p",text:"END_398"},
    {tag:"button",text:"hidden action"},{tag:"img",src:"private-url"},
    {tag:"div",control:{kind:"action"},children:[{tag:"span",text:"secret"}]}]};
  reload()("save","c","r",tree);
  assert.equal(reload()("read","c","r"),"END_398");
  assert.equal(reload()("read","c","other"),"");
  assert.equal(reload()("read","other","r"),"");
  assert.doesNotMatch([...entries.values()].join(""),/private-url|hidden action|secret/);
  reload()("delete","c");
  assert.equal(reload()("read","c","r"),"");
  reload()("save","c","r",{tag:"pre",text:"a".repeat(40000)});
  assert.equal(reload()("read","c","r").length,32000);
  now+=1800001;
  assert.equal(reload()("read","c","r"),"");
  reload()("save","c","r",tree);
  state.user.user_id="B";
  assert.equal(reload()("read","c","r"),"");
  reload()("clear");
  assert.equal(entries.size,0);
  sessionStorage.getItem=()=>{throw new Error("denied")};
  assert.equal(reload()("read","c","r"),"");
}


{
  // Explicit interrupted sidecar evidence must not permanently suppress the
  // separately authenticated, inert server archive hydration.
  const start=source.indexOf("  function consumeNativeSseFrame(");
  const end=source.indexOf("  async function refreshDynamicNativeCanvasFrames(",start);
  async function runInterruptedStream({switchAccount=false}={}) {
    const requestId="req_exact_preview";
    const snapshot={revision:1,finality:"live-provisional",root:{tag:"div",text:"partial"}};
    const conversation={id:"test-conversation",messages:[{role:"assistant",requestId}]};
    const state={user:{user_id:"owner-test"},storageKey:"scope-test",nativeStreams:new Map(),
      nativeSnapshots:new Map([[requestId,snapshot]]),nativeInterruptedSnapshots:new WeakSet()};
    const calls=[];
    const replacement=new AbortController();
    let reads=0;
    const stream=vm.runInNewContext(source.slice(start,end)+"\nstreamNativeContent",{
      state,AbortController,TextDecoder,TextEncoder,window:{setTimeout},
      fetch:async()=>({ok:true,status:200,body:{getReader:()=>({
        read:async()=>reads++?{done:true}:{done:false,value:new TextEncoder().encode(
          'event: native.end\ndata: {"interrupted_preview":true}\n\n')},
        releaseLock(){},cancel:async()=>{}
      })}}),
      assistantMessageForRequest:()=>({conversation,message:conversation.messages[0]}),
      currentConversation:()=>conversation,
      interruptedTextCache:(...args)=>calls.push(["retain",args[0],args[1],args[2]]),
      markNativeSnapshotNotFound:id=>calls.push(["not-found",id]),
      refreshNativeSnapshot:async (id,options)=>calls.push(["owner-preview-refresh",id,options?.preserveInterruptedPreview]),
      renderMessages:()=>{
        if(switchAccount) {
          state.user={user_id:"other-owner"};
          state.storageKey="other-scope";
          state.nativeStreams.set(requestId,replacement);
        }
      },
      applyNativeSnapshot:()=>{throw Error("no snapshot frame expected");}
    });
    await stream(requestId);
    return {calls,state,replacement,requestId};
  }
  const normal=await runInterruptedStream();
  assert.deepEqual(normal.calls,[
    ["retain","save","test-conversation","req_exact_preview"],
    ["owner-preview-refresh","req_exact_preview",true]
  ],"interrupted stream retains local fallback and performs a single owner-checked archived hydration");
  assert.equal(normal.state.nativeStreams.size,0);
  const switched=await runInterruptedStream({switchAccount:true});
  assert.deepEqual(switched.calls,[["retain","save","test-conversation","req_exact_preview"]],
    "account switch during render cannot hydrate previous owner's preview");
  assert.equal(switched.state.nativeStreams.get(switched.requestId),switched.replacement,
    "old observer must not delete a replacement stream");
}
console.log("Interrupted sidecar hydrates the owner-scoped archive exactly once");

// Production .484-F had a 91-character Markdown body plus a second long
// tab-only preview after a failed native completion and refresh. Preserve the
// raw source without displaying it as a second apparent answer by default.
{
  const raw='验收记录\n项目\t状态\n文本\t正常\n表格\t正常\nPython\nprint("ok")\n验收结束 484-F';
  const primary=' 验收记录\n\n| 项目 | 状态 |\n| --- | --- |\n| 文本 | 正常 |\n| 表格 | 正常 |\n\n```python\nprint("ok")\n```\n\n验收结束 484-F';
  const make=(tag,text="")=>({tag,textContent:text,children:[],style:{},appendChild(child){this.children.push(child);return child;}});
  const document={createElement:tag=>make(tag)};
  const helperStart=source.indexOf("  function appendTabInterruptedPreview(");
  const helperEnd=source.indexOf("  function renderMessages(",helperStart);
  let append;
  if(helperStart>=0&&helperEnd>helperStart){
    append=vm.runInNewContext(source.slice(helperStart,helperEnd)+"\nappendTabInterruptedPreview",{document});
  }else{
    // Run the actual old fallback block, not a rewritten old-code simulation.
    const start=source.indexOf("            if (text) {\n              const preview=document.createElement");
    const end=source.indexOf("\n          }\n          if (!message.pending",start);
    assert.ok(start>=0&&end>start);
    append=vm.runInNewContext("(body,primary,text)=>{"+source.slice(start,end)+"}",{document});
  }
  const rich=make("div","验收记录 项目 状态 文本 正常 表格 正常 Python print(\"ok\") 验收结束 484-F");
  append(rich,primary,raw);
  const panel=rich.children[0];
  assert.equal(panel.tag,"details","existing body plus tab-only preview should have an explicit disclosure");
  assert.equal(panel.open,false,"substantial already-rendered body keeps the alternate view collapsed");
  assert.equal(panel.children[0].tag,"summary");
  assert.match(panel.children[0].textContent,/未确认完整/);
  assert.equal(panel.children[1].textContent,raw,"the alternate source is unchanged and remains available");

  for(const [bodyText,content] of [["#","#"],["",""],["","substantial but not visibly rendered"]]){
    const body=make("div",bodyText);
    append(body,content,raw);
    assert.equal(body.children[0].open,true,"absent or sparse primary body must show the preview immediately");
    assert.equal(body.children[0].children[1].textContent,raw);
  }
  const hostile='<img src=x onerror=alert(1)>';
  const body=make("div",""),before=body.children.length;
  append(body,"","");
  assert.equal(body.children.length,before);
  append(body,"",hostile);
  assert.equal(body.children[0].children[1].textContent,hostile,"never parse preview HTML or restore controls");
  assert.equal(body.children[0].children[1].children.length,0);
}

// Exercise actual renderMessages and the real Markdown presenter before an
// owner-scoped native recovery response arrives. This is the .493 mixed
// error/reload window, not a simulated successful native terminal.
{
  class FixtureNode {
    constructor(tagName, text="") {
      this.tagName=tagName;this.nodeType=tagName==="#text"?3:1;this._text=String(text);
      this.childNodes=[];this.style={};this.attributes={};this.dataset={};this.className="";
      this.classList={add:name=>{if(!this.className.split(/\s+/).includes(name))this.className+=` ${name}`;},
        contains:name=>this.className.split(/\s+/).includes(name),remove:name=>{this.className=this.className.split(/\s+/).filter(x=>x!==name).join(" ");}};
    }
    get children(){return this.childNodes.filter(n=>n.nodeType===1);}
    get textContent(){return this._text+this.childNodes.map(n=>n.textContent).join("");}
    set textContent(value){this._text=String(value);this.childNodes=[];}
    appendChild(child){child.parentElement=this;this.childNodes.push(child);return child;}
    append(...children){children.forEach(n=>this.appendChild(n));}
    insertBefore(child,before){const i=this.childNodes.indexOf(before);if(i<0)return this.appendChild(child);this.childNodes.splice(i,0,child);return child;}
    replaceChildren(...children){this._text="";this.childNodes=[];this.append(...children);}
    setAttribute(name,value){this.attributes[name]=String(value);}
    getAttribute(name){return Object.hasOwn(this.attributes,name)?this.attributes[name]:null;}
    removeAttribute(name){delete this.attributes[name];}
    addEventListener(){}
    querySelectorAll(selector){const matches=selector.split(",").map(x=>x.trim());return this.children.flatMap(n=>[
      ...(matches.some(x=>x[0]==="."?n.className.split(/\s+/).includes(x.slice(1)):n.tagName===x)?[n]:[]),...n.querySelectorAll(selector)]);}
    querySelector(selector){return this.querySelectorAll(selector)[0]||null;}
  }
  const doc={baseURI:"https://fixture.example/",body:new FixtureNode("body"),
    createElement:tag=>new FixtureNode(tag),createTextNode:t=>new FixtureNode("#text",t),
    querySelector:()=>null,querySelectorAll:()=>[],addEventListener(){}};
  const win={location:{origin:"https://fixture.example"},addEventListener(){}};
  const root=new FixtureNode("main"),screen={scrollTop:0,scrollHeight:0};
  const text="partial marker\n\n| Item | Result |\n| --- | --- |\n| U | OK |\n\n```python\nx = 1\nprint(x)\n```\n\n[unconfirmed link](https://example.org/preview)";
  const requestId="req_fixture_493_U",tabText="493-U recovered original\n"+text;
  const message={id:"assistant-fixture",role:"assistant",requestId,pending:false,recoveryStatus:"error",content:text};
  const conversation={id:"fixture-conversation",messages:[message]};
  let snapshot=null,refsRendered=0;
  const state={storageKey:"fixture-owner",nativeSnapshots:new Map(),streaming:false,forceScrollToBottom:false};
  const env={window:win,document:doc,URL,Set,Map,WeakMap,state,
    $:name=>name==="messages"?root:screen,shouldAutoScroll:()=>false,currentConversation:()=>conversation,
    showOnly(){},nativeSnapshotForMessage:()=>snapshot,referencesForMessage:()=>[],
    nativePlaybackOptions:()=>null,recoveryStatusLabel:s=>s,interruptedTextCache:(op,c,r)=>op==="read"&&c===conversation.id&&r===requestId?tabText:"",
    createThinkingSummaryNode:()=>null,buildPluginResumeEvidence:()=>[],renderToolActivity(){},renderStandaloneMessageReferences(b){refsRendered++;const a=doc.createElement("a");a.textContent="unconfirmed source";b.appendChild(a);},
    localStorage:{getItem:()=>null},reconcileMessageArticles:(r,items)=>r.replaceChildren(...items),
    ensureNativeSnapshotObserver:()=>null,observeNativeSnapshotArticle(){},hydrateNativeSnapshotsNearViewport(){},
    bindNativeSnapshotScrollPruning(){},pruneActiveNativeSnapshots:()=>false,nativeSnapshotCanDeferLayout:()=>false,nativeSnapshotCanEvict:()=>false};
  vm.runInNewContext(readFileSync("app/chat_renderer_v2.js","utf8"),env);
  vm.runInNewContext(readFileSync("app/chat_native_renderer_v1.js","utf8"),env);
  const start=source.indexOf("  function appendTabInterruptedPreview(");
  const end=source.indexOf("  function syncSidebarNav(",start);
  const render=vm.runInNewContext(source.slice(start,end)+"\nrenderMessages",env);
  const body=()=>root.querySelector(".message-body");
  const buttons=()=>root.querySelectorAll("button").map(n=>n.getAttribute("aria-label")||n.textContent);
  render();
  assert.equal(body().querySelectorAll(".code-copy").length,0,"error fallback before hydration must not expose the ordinary Markdown code-copy action");
  assert.equal(body().querySelectorAll("a").length,0,"unconfirmed markdown and standalone citations must be inert");
  assert.match(body().textContent,/未确认完整/);
  assert.ok(body().textContent.includes(text),"partial archive remains readable verbatim");
  assert.ok(body().textContent.includes(tabText),"tab-only checkpoint remains readable, not a final answer");
  assert.equal(refsRendered,0);
  assert(!buttons().includes("复制"));assert(!buttons().includes("分享回复"));
  assert(buttons().includes("重新生成此回复"));

  // The same message may be re-rendered when the inert projection arrives.
  // Missing, empty and stalled fallback cases are independent of the cache.
  snapshot={version:1,revision:1,finality:"live-provisional",interrupted_preview:true,assets:[],files:[],
    root:{tag:"div",children:[{tag:"p",text:"493-U recovered original"},{tag:"pre",children:[{tag:"code",text:"x = 1\nprint(x)"}]}]}};
  render();
  assert.equal(body().querySelectorAll("pre").length,1);
  assert.equal(body().querySelectorAll(".native-code-copy").length,0);
  assert.match(body().textContent,/未确认完整/);
  assert(!buttons().includes("复制"));assert(!buttons().includes("分享回复"));
  snapshot=null;message.recoveryStatus="stalled";message.content="";render();
  assert.match(body().textContent,/未确认完整/);
  assert.ok(body().textContent.includes(tabText));
  message.requestId="req_fixture_no_cache";render();
  assert.match(body().textContent,/暂无可显示的未完成正文/);
  assert(!buttons().includes("复制"));
  message.requestId=requestId;message.content=text;
  // A genuine completed-without-text recovery does not establish the
  // retained partial body as an answer. It remains readable, not actionable.
  message.recoveryStatus="completed_without_text";message.provisionalRecoveryText=true;
  render();
  assert.match(body().textContent,/未确认完整/);
  assert.ok(body().textContent.includes(text),"received text remains visible verbatim");
  assert.equal(body().querySelectorAll("a").length,0);
  assert.equal(body().querySelectorAll(".code-copy").length,0);
  for(const action of ["复制","分享回复","赞同","不赞同","朗读"])assert(!buttons().includes(action),action);
  assert(buttons().includes("重新生成此回复"));
  snapshot={version:1,revision:1,finality:"live-provisional",interrupted_preview:true,assets:[],files:[],
    root:{tag:"div",children:[{tag:"p",text:"received fragment"},{tag:"pre",children:[{tag:"code",text:"x = 1"}]}]}};
  render();
  assert.equal(body().querySelectorAll("pre").length,1);
  assert.equal(body().querySelectorAll(".native-code-copy").length,0);
  assert(!buttons().includes("复制"));
  // A verified native snapshot remains renderable, including without text.
  snapshot={version:1,revision:2,finality:"verified-final",assets:[],files:[],
    root:{tag:"pre",children:[{tag:"code",text:"x = 1"}]}};
  render();
  assert.equal(body().querySelectorAll(".native-code-copy").length,1);
  assert(buttons().includes("复制"));
  // A missing, mismatched, or locally invalid recovery record has no
  // authority to promote already received partial text to an ordinary reply.
  for(const status of ["not_found","request_mismatch","invalid_request"]){
    message.recoveryStatus=status; snapshot=null; render();
    assert.match(body().textContent,/未确认完整/,status);
    assert.ok(body().textContent.includes(text),status+": retained original text");
    assert.equal(body().querySelectorAll("a").length,0,status);
    assert.equal(body().querySelectorAll(".code-copy").length,0,status);
    for(const action of ["复制","分享回复","赞同","不赞同","朗读"])assert(!buttons().includes(action),status+" "+action);
    assert(buttons().includes("重新生成此回复"),status);
    snapshot={version:1,revision:1,finality:"live-provisional",interrupted_preview:true,assets:[],files:[],
      root:{tag:"pre",children:[{tag:"code",text:"x = 1"}]}};
    render();
    assert.equal(body().querySelectorAll("pre").length,1,status);
    assert.equal(body().querySelectorAll(".native-code-copy").length,0,status);
    assert(!buttons().includes("复制"),status);
    snapshot={version:1,revision:2,finality:"verified-final",assets:[],files:[],
      root:{tag:"pre",children:[{tag:"code",text:"x = 1"}]}};
    render();
    assert.equal(body().querySelectorAll(".native-code-copy").length,1,status+": preserve verified local code");
  }
  snapshot=null;
  delete message.provisionalRecoveryText;
  // Normal final/statusless legacy answers retain normal actions and markup.
  message.recoveryStatus="completed";render();
  assert.equal(body().querySelectorAll(".code-copy").length,1);
  assert(buttons().includes("复制"));assert(buttons().includes("分享回复"));
  snapshot={version:1,revision:2,finality:"verified-final",assets:[],files:[],root:{tag:"pre",children:[{tag:"code",text:"x = 1\nprint(x)"}]}};
  render();
  assert.equal(body().querySelectorAll(".native-code-copy").length,1,"verified-final native code copy remains available");
  assert(buttons().includes("复制"));assert(buttons().includes("分享回复"));
  snapshot=null;message.recoveryStatus="error";message.requestId="";render();
  assert.equal(body().querySelectorAll(".code-copy").length,1,"unrelated legacy conversation without a request identity is unchanged");
  assert(buttons().includes("复制"));
}
