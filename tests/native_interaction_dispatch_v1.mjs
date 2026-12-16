import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import vm from "node:vm";

const source = await readFile(
  new URL("../chrome_extension/conversation_dispatch.js", import.meta.url),
  "utf8",
);
const listeners=[];
const sent=[];
const socketEvents=[];
const removed=[];
const focusOps=[];
const storageData={};
let focusedWindowId=99;
let forceHiddenVisibility=false;
let forceTabInactive=false;
let coveredWhileFocused=false;
let chromeHasFocus=true;
const tab={id:17,windowId:4,url:"https://chatgpt.com/"};
const context={
  chrome:{
    tabs:{
      get:async id=>id===tab.id?tab:null,
      update:async(id,details)=>{focusOps.push({kind:"tab.update",id,details});if(details?.active)forceTabInactive=false;return {...tab,...details};},
      sendMessage:async (id,message)=>{
        if(message?.type==="chat2api.page.visibility"){const hidden=forceTabInactive||(forceHiddenVisibility&&focusedWindowId!==tab.windowId);return {visibility_state:hidden||coveredWhileFocused?"hidden":"visible",has_focus:!hidden};}
        sent.push({id,message});
        return {ok:true,revision:Number(message.revision)+1};
      },
      onRemoved:{addListener:fn=>removed.push(fn)},
    },
    windows:{
      getLastFocused:async()=>({id:focusedWindowId,focused:chromeHasFocus,state:"normal"}),
      get:async id=>({id,state:"normal",focused:id===focusedWindowId && chromeHasFocus}),
      update:async(id,details)=>{focusOps.push({kind:"window.update",id,details});if(details?.focused){focusedWindowId=id;coveredWhileFocused=false;}return {id,state:details?.state||"normal",focused:details?.focused===true};},
    },
    runtime:{onMessage:{addListener:fn=>listeners.push(fn)}},
    storage:{local:{set:async value=>Object.assign(storageData,value),get:async()=>({nativeRequestTabsV1:storageData.nativeRequestTabsV1,chat2apiVisibilityFocusLeasesV1:storageData.chat2apiVisibilityFocusLeasesV1})}},
  },
  isChatGptUrl:url=>String(url).startsWith("https://chatgpt.com/"),
  trySendSocket:async event=>{socketEvents.push(event);return true;},
  resolveTargetTab:async()=>tab,
  resolveTargetTabForRequest:async()=>tab,
  handleServerMessage:async message=>({handled:true,type:message.type}),
};
vm.createContext(context);
vm.runInContext(source,context,{filename:"conversation_dispatch.js"});
const requestId="req_native_dispatch_1234";
const dispatched=await context.handleServerMessage({
  type:"chat.request",
  request_id:requestId,
  routing:{api_key_id:"user-key"},
});
assert.equal(dispatched.handled,true);
const state=context.__CHAT2API_CONVERSATION_DISPATCH_V1__;
assert.equal(state.nativeRequestTabs.get(requestId).tabId,tab.id);
assert.equal(state.requestTabs.get(requestId).tabId,tab.id);

state.nativeRequestTabs.get(requestId).expiresAt=Date.now()-1;
listeners[0]({
  type:"chat2api.event",
  event:{type:"chat.completed",request_id:requestId},
});
assert.equal(state.requestTabs.has(requestId),false);
assert.equal(state.nativeRequestTabs.has(requestId),true,
  "completed requests retain a bounded native action route");

assert.ok(state.nativeRequestTabs.get(requestId).expiresAt>Date.now()+1700000,
  "a long generation gets a full interaction lease on completion");
assert.ok(Array.isArray(storageData.nativeRequestTabsV1));

// Hidden persistent Worker windows must be foregrounded only for the exact
// request. The previous user window is restored after terminal completion.
const hiddenRequestId="req_visibility_focus_12345";
forceHiddenVisibility=true;
focusedWindowId=99;
focusOps.length=0;
const hiddenDispatch=await context.handleServerMessage({
  type:"chat.request",request_id:hiddenRequestId,routing:{api_key_id:"user-key"},
});
assert.equal(hiddenDispatch.handled,true);
assert.equal(focusedWindowId,tab.windowId);
assert.ok(focusOps.some(x=>x.kind==="window.update"&&x.id===tab.windowId&&x.details.focused===true));
assert.ok(focusOps.some(x=>x.kind==="tab.update"&&x.id===tab.id&&x.details.active===true));
assert.equal(state.visibilityFocusLeases.get(hiddenRequestId).previousWindowId,99);
// A request tab that becomes inactive inside the still-foreground Worker
// window is safely reactivated without stealing focus from another window.
forceTabInactive=true;
const visibilityRecovery = await new Promise(resolve => {
  const keepAlive = listeners[0](
    {type:"chat2api.page.visibility.recover",requestId:hiddenRequestId},
    {tab:{id:tab.id}},
    resolve,
  );
  assert.equal(keepAlive,true);
});
assert.equal(visibilityRecovery.ok,true);
assert.equal(visibilityRecovery.reason,"worker-tab-reactivated-in-foreground-window");
assert.equal(forceTabInactive,false);
// The six failed sends reported hidden + hasFocus even with the tab active.
const recover = () => new Promise(resolve => listeners[0](
  {type:"chat2api.page.visibility.recover",requestId:hiddenRequestId}, {tab:{id:tab.id}}, resolve,
));
coveredWhileFocused=true;
focusOps.length=0;
assert.equal((await recover()).ok,true);
assert.deepEqual(focusOps.map(op => [op.kind,op.id]), [["tab.update",tab.id],["window.update",tab.windowId]]);
assert.equal(coveredWhileFocused,false);
chromeHasFocus=false;
focusOps.length=0;
assert.equal((await recover()).reason,"worker-window-no-longer-foreground");
assert.equal(focusOps.length,0);
chromeHasFocus=true;
{
  const beforeSubmit=()=>new Promise(resolve=>listeners[0](
    {type:"chat2api.page.visibility.recover",requestId:hiddenRequestId,prepareSubmit:true},
    {tab:{id:tab.id}},resolve));
  const peer={id:27,windowId:7,active:true,url:"https://chatgpt.com/"};
  state.requestTabs.set("req_peer",{tabId:peer.id,windowId:peer.windowId});
  state.visibilityFocusLeases.set("req_peer",{workerWindowId:peer.windowId});
  const get=context.chrome.tabs.get;
  context.chrome.tabs.get=async id=>id===peer.id?peer:{...await get(id),active:true};
  const owner={mutation_active:true,mutation_request_id:hiddenRequestId,mutation_tab_id:tab.id};
  context.__CHAT2API_COMPOSER_WINDOW_COORDINATOR_V1__={
    snapshot:()=>owner,mutation:{purpose:"request-compose-submit"}};
  focusedWindowId=99;
  assert.equal((await beforeSubmit()).ok,false,"an unrelated foreground window stays focused");
  focusedWindowId=peer.windowId;
  assert.equal((await recover()).ok,false,"passive events cannot switch Worker windows");
  owner.mutation_request_id="req_peer";
  assert.equal((await beforeSubmit()).ok,false,"a waiting request cannot take focus");
  owner.mutation_request_id=hiddenRequestId;
  peer.active=false;
  assert.equal((await beforeSubmit()).ok,false);
  peer.active=true;
  assert.equal(focusOps.length,0);
  assert.equal((await beforeSubmit()).ok,true);
  assert.equal(focusedWindowId,tab.windowId);
  assert.equal(focusOps.length,1);
  context.chrome.tabs.get=get;
  state.requestTabs.delete("req_peer");
  state.visibilityFocusLeases.delete("req_peer");
  delete context.__CHAT2API_COMPOSER_WINDOW_COORDINATOR_V1__;
}
listeners[0]({type:"chat2api.event",event:{type:"chat.completed",request_id:hiddenRequestId}});
await new Promise(resolve=>setTimeout(resolve,0));
assert.equal(focusedWindowId,99,"terminal event restores the user's previous window");
assert.equal(state.visibilityFocusLeases.has(hiddenRequestId),false);

// If the user deliberately changes windows during generation, terminal cleanup
// must not steal focus back from the user's newly selected window.
const switchedRequestId="req_visibility_focus_switch_12345";
focusedWindowId=99;
await context.handleServerMessage({
  type:"chat.request",request_id:switchedRequestId,routing:{api_key_id:"user-key"},
});
assert.equal(focusedWindowId,tab.windowId);
focusedWindowId=101;
listeners[0]({type:"chat2api.event",event:{type:"chat.completed",request_id:switchedRequestId}});
await new Promise(resolve=>setTimeout(resolve,0));
assert.equal(focusedWindowId,101,"terminal cleanup must respect a user-initiated window switch");
forceHiddenVisibility=false;
assert.equal(storageData.nativeRequestTabsV1[0][0],requestId);

// Simulate an MV3 service-worker restart: the new background context has no
// in-memory route map, so it must restore only the bounded local tab binding.
const sentAfterRestart=[];
const socketEventsAfterRestart=[];
const removedAfterRestart=[];
const restartedContext={
  chrome:{
    tabs:{
      get:async id=>id===tab.id?tab:null,
      sendMessage:async (id,message)=>{
        if(message?.type==="chat2api.page.visibility")return {visibility_state:"visible",has_focus:true};
        sentAfterRestart.push({id,message});
        return {ok:true,revision:Number(message.revision)+1};
      },
      onRemoved:{addListener:fn=>removedAfterRestart.push(fn)},
    },
    runtime:{onMessage:{addListener:fn=>listeners.push(fn)}},
    storage:{local:{set:async value=>Object.assign(storageData,value),get:async()=>({nativeRequestTabsV1:storageData.nativeRequestTabsV1})}},
  },
  isChatGptUrl:url=>String(url).startsWith("https://chatgpt.com/"),
  trySendSocket:async event=>{socketEventsAfterRestart.push(event);return true;},
  resolveTargetTab:async()=>tab,
  resolveTargetTabForRequest:async()=>tab,
  handleServerMessage:async message=>({handled:true,type:message.type}),
};
vm.createContext(restartedContext);
vm.runInContext(source,restartedContext,{filename:"conversation_dispatch-restarted.js"});
const restartedState=restartedContext.__CHAT2API_CONVERSATION_DISPATCH_V1__;
assert.equal(restartedState.nativeRequestTabs.size,0);
const actionId="a".repeat(32);
const result=await restartedContext.handleServerMessage({
  type:"chat.native.interaction",
  request_id:requestId,
  action_id:actionId,
  revision:3,
  interaction_id:"nc_3_1",
  action:"set_checked",
  value:true,
});
assert.equal(result.ok,true);
assert.equal(restartedState.nativeRequestTabs.get(requestId).tabId,tab.id);
assert.equal(sentAfterRestart.length,1);
assert.equal(sentAfterRestart[0].id,tab.id);
assert.equal(sentAfterRestart[0].message.type,"chat2api.native.interaction");
assert.equal(socketEventsAfterRestart.length,1);
assert.equal(socketEventsAfterRestart[0].type,"chat.native.interaction.ack");
assert.equal(socketEventsAfterRestart[0].request_id,requestId);
assert.equal(socketEventsAfterRestart[0].action_id,actionId);
assert.equal(socketEventsAfterRestart[0].revision,3);
assert.equal(socketEventsAfterRestart[0].ok,true);

// The first new dispatch after restart must retain previously completed routes.
const newRequestId="req_native_dispatch_new";
const cold={...restartedContext};
delete cold.__CHAT2API_CONVERSATION_DISPATCH_V1__;
cold.handleServerMessage=async message=>({handled:true,type:message.type});
cold.resolveTargetTab=async()=>tab;
vm.createContext(cold);
vm.runInContext(source,cold);
await cold.handleServerMessage({type:"chat.request",request_id:newRequestId,routing:{api_key_id:"user-key"}});
assert.equal(cold.__CHAT2API_CONVERSATION_DISPATCH_V1__.nativeRequestTabs.has(requestId),true);
assert.equal(cold.__CHAT2API_CONVERSATION_DISPATCH_V1__.nativeRequestTabs.has(newRequestId),true);
// A verified sample near expiry renews the exact route; other routes are untouched.
restartedState.nativeRequestTabs.get(requestId).expiresAt=Date.now()+1000;
await restartedContext.handleServerMessage({type:"chat.native.interaction",request_id:requestId,
  action_id:"b".repeat(32),revision:4,interaction_id:"nc_4_1",action:"set_checked",value:true});
assert.ok(restartedState.nativeRequestTabs.get(requestId).expiresAt>Date.now()+1700000);
// The complete post-action DOM can exceed the old 768 KiB ACK limit.
const largeSnapshot={version:1,revision:5,root:{tag:"div",text:"中文🙂".repeat(70000)}};
restartedContext.chrome.tabs.sendMessage=async()=>({ok:true,recapture_status:"verified",snapshot:largeSnapshot});
socketEventsAfterRestart.length=0;
await restartedContext.handleServerMessage({type:"chat.native.interaction",request_id:requestId,
  action_id:"c".repeat(32),revision:4,interaction_id:"nc_4_1",action:"set_checked",value:true});
const parts=socketEventsAfterRestart.filter(event=>event.snapshot_chunk).map(event=>event.snapshot_chunk);
const ack=socketEventsAfterRestart.at(-1);
assert(parts.length>1);
assert.equal(ack.snapshot_chunk_count,parts.length);
assert.equal(ack.snapshot,undefined);
assert.deepEqual(JSON.parse(parts.map(part=>part.data).join("")),largeSnapshot);
assert(parts.every(part=>part.data.length<=128*1024));
// The server's negotiated 5fps floor must survive the Worker dispatcher.
const videoCalls=[];
restartedContext.chrome.tabs.sendMessage=async(id,message)=>{videoCalls.push(message);return {ok:true};};
for(const codec of ["vp8","jpeg"]){
  const lowFps=await restartedContext.handleServerMessage({type:"chat.native.video.control",
    request_id:requestId,stream_id:"e".repeat(32),action:"start",revision:5,codec,fps:5,
    canvases:[{index:0,width:640,height:360}]});
  assert.equal(lowFps.ok,true);
  assert.equal(videoCalls.at(-1).codec,codec);
  assert.equal(videoCalls.at(-1).fps,5);
}
const rejectedJpeg=await restartedContext.handleServerMessage({type:"chat.native.video.control",
  request_id:requestId,stream_id:"e".repeat(32),action:"start",revision:5,codec:"jpeg",fps:30,
  canvases:[{index:0,width:640,height:360}]});
assert.equal(rejectedJpeg.ok,false);
assert.equal(videoCalls.length,2);
const nearExpiry=Date.now()+1000;
restartedState.nativeRequestTabs.get(requestId).expiresAt=nearExpiry;
assert.equal(await restartedState.renewNativeVideoRoute(requestId,{...tab,id:99}),false);
assert.equal(restartedState.nativeRequestTabs.get(requestId).expiresAt,nearExpiry);
assert.equal(await restartedState.renewNativeVideoRoute(requestId,tab),true);
assert.ok(restartedState.nativeRequestTabs.get(requestId).expiresAt>Date.now()+1700000);
restartedState.nativeRequestTabs.get(requestId).expiresAt=Date.now()-1;
assert.equal(await restartedState.renewNativeVideoRoute(requestId,tab),false);
removedAfterRestart[0](tab.id);
assert.equal(restartedState.nativeRequestTabs.has(requestId),false);
assert.equal(storageData.nativeRequestTabsV1.length,0);
console.log("native-interaction-original-worker-tab-dispatch-passed");
