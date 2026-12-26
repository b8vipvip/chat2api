"""Worker route/preflight cancellation never sends a late content request."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js required")
def test_exact_routed_chat_pre_content_cancel_and_ack():
    script = r"""
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const bg=fs.readFileSync("chrome_extension/background.js","utf8");
const start=bg.indexOf("async function handleServerMessage(");
const end=bg.indexOf("async function pair(",start);
assert(start>=0&&end>start);
const base=bg.slice(start,end);
const model=fs.readFileSync("chrome_extension/model_routing_v2.js","utf8");
const dispatch=fs.readFileSync("chrome_extension/conversation_dispatch.js","utf8");
function gate(){let release; const promise=new Promise(resolve=>release=resolve);return {promise,release};}
function setup({holdPreflight=false,holdSend=false,response={ok:true,controller:"request-v6"},
  cancelResponse={ok:true,matched_request:false},cancelThrows=false}={}) {
  const preflight=gate(),preflightEntered=gate(),send=gate(),sendEntered=gate();
  const browser=[],socket=[],retired=[];
  const router={async failRequest(id,reason){retired.push({id,reason});return true;}};
  const context={console,Date,Map,Set,Promise,performance,
    chrome:{
      runtime:{onMessage:{addListener(){}}},
      tabs:{async get(id){assert.equal(id,42);return {id:42,windowId:41};},
        async sendMessage(tab,msg){
          assert.equal(tab,42);browser.push(msg.type);
          if(msg.type==="chat2api.page.visibility")return {visibility_state:"visible",has_focus:true};
          if(msg.type==="chat2api.request.preflight"){
            preflightEntered.release();
            if(holdPreflight)await preflight.promise;
            return {ok:true,data:{}};
          }
          if(msg.type==="chat2api.request"){
            sendEntered.release();
            if(holdSend)await send.promise;
            return response;
          }
          if(msg.type==="chat2api.cancel"){
            if(cancelThrows)throw Error("delivery unavailable");
            return cancelResponse;
          }
          throw Error("unexpected "+msg.type);
        }},
      storage:{local:{async get(){return {};},async set(){}}},
    },
    async resolveTargetTab(){return {id:42,windowId:41};},
    async resolveTargetTabForRequest(){return {id:42,windowId:41};},
    async ensureContent(){},async sleep(){},
    async trySendSocket(event){socket.push(event);return true;},
    discoverModels(){},sendExtensionStatus(){},
    __CHAT2API_CONVERSATION_ROUTING_V1__:router,
  };
  context.globalThis=context;
  vm.createContext(context);
  vm.runInContext(base,context,{filename:"background.js:handleServerMessage"});
  vm.runInContext(model,context,{filename:"model_routing_v2.js"});
  vm.runInContext(dispatch,context,{filename:"conversation_dispatch.js"});
  const rid="req_pre_content_12345678";
  const request=()=>context.handleServerMessage({type:"chat.request",request_id:rid,
    prompt:"harmless",routing:{api_key_id:"test"},options:{}});
  const cancel=()=>context.handleServerMessage({type:"chat.cancel",request_id:rid});
  const acks=()=>socket.filter(e=>e.diagnostics?.worker_content_dispatch_ack_v1===true);
  const cancelled=()=>socket.filter(e=>e.type==="chat.cancelled");
  return {request,cancel,browser,socket,retired,acks,cancelled,preflight,preflightEntered,send,sendEntered,
    dispatcher:context.__CHAT2API_CONVERSATION_DISPATCH_V1__};
}
const deadline=setTimeout(()=>{console.error("test did not settle");process.exitCode=1;},3000);
(async()=>{
  // Actual model-routing awaits preflight, not the base background request.
  const a=setup({holdPreflight:true});
  const run=a.request();
  await a.preflightEntered.promise;
  await a.cancel();
  assert.equal(a.browser.includes("chat2api.request"),false);
  assert.equal(a.cancelled().length,0,"not terminal before exact route cleanup");
  a.preflight.release();
  await run;
  assert.equal(a.browser.includes("chat2api.request"),false,"cancelled request must not be sent later");
  assert.equal(a.cancelled().length,1);
  assert.equal(a.acks().length,0);
  assert.equal(a.retired.length,1);
  assert.equal(a.dispatcher.pendingChatDispatches.size,0);

  // Once the physical content send was attempted, there can be no fabricated
  // cancellation. The exact routed cancel is delivered only after handoff.
  const b=setup({holdSend:true});
  const sent=b.request();
  await b.sendEntered.promise;
  const stop=b.cancel();
  await Promise.resolve();
  assert.equal(b.cancelled().length,0);
  b.send.release();
  await sent;await stop;
  assert.equal(b.acks().length,1);
  assert.equal(b.acks()[0].diagnostics.worker_content_dispatch_ack_source,"background-tabs-sendMessage-request-v6");
  assert.equal(b.browser.filter(x=>x==="chat2api.cancel").length,1);
  assert.equal(b.cancelled().length,0);
  assert.ok(b.socket.some(e=>e.diagnostics?.worker_cancel_delivery==="not-active"));

  // Neither reroute nor another request's response can prove acceptance.
  for(const response of [
    {ok:true,controller:"request-v6",reroute_pending:true},
    {ok:true,controller:"request-v6",request_id:"req_other"},
    {ok:true,controller:"legacy"}
  ]){
    const c=setup({response});
    await c.request();
    assert.equal(c.acks().length,0);
  }
  const c=setup({cancelThrows:true});
  await c.request();await c.cancel();
  assert.equal(c.cancelled().length,0);
  assert.ok(c.socket.some(e=>e.diagnostics?.worker_cancel_delivery==="delivery-failed"));

  const content=fs.readFileSync("chrome_extension/content_request_v6.js","utf8");
  const listenerStart=content.lastIndexOf("  const listener = (message, sender, sendResponse) => {");
  const listenerEnd=content.indexOf("  state.listener = listener;",listenerStart);
  assert(listenerStart>=0&&listenerEnd>listenerStart);
  const contentState={active:{requestId:"req_owned",cancelled:false}};
  const leases=[];
  const listenerContext={state:contentState,priorListener:null,
    runRequest(){},
    __CHAT2API_DRAFT_OWNERSHIP_V44__:{cancelUiMutationLease:id=>leases.push(id)}};
  listenerContext.globalThis=listenerContext;
  vm.createContext(listenerContext);
  const listener=vm.runInContext(content.slice(listenerStart,listenerEnd)+"\nlistener",listenerContext);
  let ack;
  listener({type:"chat2api.cancel",requestId:"req_other"},null,value=>ack=value);
  assert.equal(ack.matched_request,false);
  assert.equal(contentState.active.cancelled,false);
  listener({type:"chat2api.cancel",requestId:"req_owned"},null,value=>ack=value);
  assert.equal(ack.matched_request,true);
  assert.equal(contentState.active.cancelled,true);
  assert.deepEqual(leases,["req_owned"]);
})().then(()=>{clearTimeout(deadline);console.log("exact pre-content cancellation and ACK passed");})
.catch(err=>{clearTimeout(deadline);console.error(err);process.exitCode=1;});
"""
    subprocess.run(["node", "-e", script], cwd=ROOT, check=True, timeout=20)
