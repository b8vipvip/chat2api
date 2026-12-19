import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync(new URL("../chrome_extension/model_routing_v2.js", import.meta.url), "utf8");

async function runCase({account="free", confidence="high", picker=false, requested="gpt-5.6-sol", freeDefaultRoute=true, reasoning=null, planConfirmed=true, composerReady=true, proofTab=4}={}) {
  const frames=[], outgoing=[];
  let accountProbeCalls=0;
  const storage={
    models: [], modelValidationState: "failed", modelValidationRevision: 145,
    accountType: account,
    chatgptAccountProfileV20: {
      account_type: account, confidence, model_control_present: picker,
      composer_ready: true, checked_at_ms: Date.now(),
    },
    currentModel: null,
  };
  const ctx={
    handleServerMessage: async()=>{throw new Error("unexpected base handler");},
    discoverModels: async()=>{},
    sendExtensionStatus: async()=>{},
    resolveTargetTab: async()=>({id:4}),
    ensureContent: async()=>{},
    chat2apiDetectAccountProfileV20:async()=>{
      accountProbeCalls++;
      throw new Error("real requests must not probe account/model-picker state");
    },
    trySendSocket: async msg=>{frames.push(msg);return true;},
    chrome: {
      storage: {local:{
        get: async defaults=>({...defaults,...storage}),
        set: async fields=>{Object.assign(storage,fields);},
      }},
      runtime:{getManifest:()=>({version:"0.22.130"})},
      tabs:{
        sendMessage: async(_tab, msg)=>{
          if(msg.type==="chat2api.request.preflight")return {ok:true,data:{ready:true}};
          if(msg.type==="chat2api.request"){outgoing.push(msg);return{ok:true};}
          if(msg.type==="chat2api.reasoning.prepare.v7") {
            return {ok:false,code:"reasoning_state_untrusted",
              error:"ChatGPT reasoning level could not be verified",
              diagnostics:{verification:{ok:false,code:"reasoning_state_untrusted"}}};
          }
          if(msg.type==="chat2api.model.select.v145"){
            throw new Error("model picker should not be used for unvalidated Free Mini");
          }
          return{ok:true,data:{}};
        },
      },
    },
    globalThis:null,
  };
  ctx.globalThis=ctx;
  vm.runInNewContext(source,ctx);
  let failure=null;
  try {
    await ctx.handleServerMessage({
      type:"chat.request",request_id:"req_test",
      prompt:"ping",options:{
        model:requested,server_requested_model:requested,server_default_model:"gpt-6-sol",
        model_authority:{requested_model:requested,routed_model:"gpt-6-sol",transport_model:"gpt-6-sol-wm",source:"server-model-management-default"},
        free_default_route:freeDefaultRoute,...(reasoning?{reasoning_effort:reasoning}:{}),
      },
    });
  } catch(error) { failure=error; }
  return{frames,outgoing,storage,failure,accountProbeCalls};
}

const free=await runCase();
assert.equal(free.outgoing.length,1,"Free composer should receive the request without a picker");
assert.equal(free.outgoing[0].options.model,"chatgpt-web");
assert.equal(free.outgoing[0].options.requested_model,"gpt-5.6-sol");
assert.equal(free.outgoing[0].options.model_authority.routed_model,"gpt-6-sol");
assert.equal(free.outgoing[0].options.model_authority.transport_model,"gpt-6-sol-wm");
assert.equal(free.outgoing[0].options.effective_model,null,
  "The Worker must not claim the ChatGPT page's selected model was verified");
assert.equal(free.outgoing[0].options.chat2api_diagnostics.model_selection_validated,false);
assert.equal(free.outgoing[0].options.chat2api_diagnostics.model_library_authority,"server-default-no-ui");
assert.equal(free.accountProbeCalls,0);
assert.ok(!free.frames.some(x=>x.type==="chat.error"));

for (const options of [
  {account:"paid"},
  {confidence:"low"},
  {picker:true},
  {requested:"gpt-5.5",freeDefaultRoute:false},
  {freeDefaultRoute:false},
  {planConfirmed:false},
  {composerReady:false},
  {proofTab:9},
]) {
  const result=await runCase(options);
  assert.equal(result.outgoing.length,1,"every server-mapped text request executes without account/picker probing");
  assert.equal(result.failure,null);
  assert.equal(result.accountProbeCalls,0);
  assert.equal(result.outgoing[0].options.chat2api_diagnostics.model_selection_strategy,"server-default-no-ui");
}

const untrustedEffort=await runCase({reasoning:"medium"});
assert.equal(untrustedEffort.outgoing.length,1,"reasoning strength never blocks a ready default request");
assert.equal(untrustedEffort.outgoing[0].options.reasoning_effort,undefined);
assert.equal(untrustedEffort.outgoing[0].options.effective_reasoning,null);
assert.equal(untrustedEffort.outgoing[0].options.chat2api_diagnostics.logical_requested_reasoning,null);
assert.equal(untrustedEffort.outgoing[0].options.chat2api_diagnostics.reasoning_default_unverified,true);
assert.equal(untrustedEffort.accountProbeCalls,0);
console.log("Server-default request execution skips account, model-picker and reasoning UI probes");
