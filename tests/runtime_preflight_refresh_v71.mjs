import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync(new URL("../chrome_extension/background_runtime_preflight_v48.js", import.meta.url), "utf8");
const requiredBundle = source.match(/const REQUIRED_BUNDLE = "([^"]+)"/)?.[1];
assert.ok(requiredBundle, "preflight must declare its required Worker bundle");

function currentContract(nativeGate = true, nativeIdentity = true) {
  return {
    ok: true,
    contract_revision: 71,
    native_tool_stream_revision: 63,
    multimodal_revision: 85,
    terminal_prompt_revision: 88,
    conversation_quota_failover_revision: 95,
    ui_hygiene_revision: 101,
    marker: { bundle: requiredBundle, revision: 71 },
    modules: {
      request_v6: true,
      native_scope_gate_v287: nativeGate,
      native_message_identity_v291: nativeIdentity,
      rich_response_v69: true,
      model_evidence_v144: true,
      model_evidence_main_v144: true,
      network_stream_recovery_v55: true,
      native_tool_stream_v63: true,
      native_tool_stream_main_v63: true,
      multimodal_v78: true,
      multimodal_v84: true,
      multimodal_v85: true,
      multimodal_main_v78: true,
      terminal_prompt_v88: true,
      conversation_quota_failover_v95: true,
      ui_hygiene_v101: true,
      tool_isolation_v49: true,
      tool_isolation_composer_guard_v1: true,
      draft_pool_guard_v1: true,
    },
  };
}

async function runScenario({ hotHealWorks, staleScopeGate = false, isolationReplies = null, expectIsolationFailure = false }) {
  let isolationChecks = 0;
  let injected = 0;
  let clockAdvance = 0;
  let reloads = 0;
  let baseEnsures = 0;
  const saved = [];
  const worlds = [];
  const injectedFiles = [];

  const chrome = {
    scripting: {
      async executeScript(options) {
        injected += 1;
        worlds.push(options?.world || "ISOLATED");
        injectedFiles.push(...(options?.files || []));
        return [];
      },
    },
    tabs: {
      async sendMessage(_tabId, message) {
        if (message?.type === "chat2api.tool-isolation.preflight") {
          const reply = isolationReplies ? isolationReplies[Math.min(isolationChecks,isolationReplies.length-1)] : {};
          isolationChecks++;
          if(reply===null)return null;
          return {
          ok: true,
          version: 49,
          external_account_tools_policy: "deny",
          native_github_tool_policy: "deny",
          safe_to_dispatch: true,
          selected_app_controls: 0,
          unresolved_connection_dialogs: 0,
          composer_present: true,
          ...reply,
        };
        }
        if (message?.type !== "chat2api.runtime.contract.v71") return null;
        // An old request-v6 one-shot controller can coexist with a fresh
        // v287 bundle marker and a freshly injected contract script.
        // It must force a full document reload, not pass the fast path.
        if (staleScopeGate && reloads === 0) return currentContract(false);
        if (hotHealWorks && injected >= 2) return currentContract();
        if (reloads > 0) return currentContract();
        return null;
      },
      async reload() { reloads += 1; },
      async get() { return { status: "loading", url: "https://chatgpt.com/" }; },
    },
    storage: { local: { async set(value) { saved.push(value); } } },
  };

  const context = {
    chrome,
    console,
    Promise,
    Date: staleScopeGate ? {now: () => Date.now() + (clockAdvance += 150)} : Date,
    setTimeout(callback) { return setImmediate(callback); },
    clearTimeout(handle) { clearImmediate(handle); },
    ensureContent: async () => { baseEnsures += 1; return true; },
  };
  context.globalThis = context;
  vm.createContext(context);
  vm.runInContext(source, context, { filename: "background_runtime_preflight_v48.js" });

  let failure=null;
  try {await context.ensureContent(123);} catch(error){if(!expectIsolationFailure)throw error;failure=error;}
  if(expectIsolationFailure)assert.equal(failure?.code,"worker_tool_isolation_preflight_failed");
  return { injected, reloads, baseEnsures, saved, worlds, injectedFiles, isolationChecks, failure, state: context.__CHAT2API_BACKGROUND_RUNTIME_PREFLIGHT_V71__ };
}

const hot = await runScenario({ hotHealWorks: true });
assert.equal(hot.reloads, 0, "a stale tab that can be hot-healed must not be reloaded");
assert.ok(hot.injected >= 2);
assert.equal(hot.worlds[0], "MAIN");
assert.ok(hot.injectedFiles.includes("model_evidence_main_v144.js"));
assert.ok(hot.injectedFiles.includes("content_model_evidence_v144.js"));
assert.ok(hot.injectedFiles.includes("content_native_message_identity_v291.js"));
assert.equal(hot.state.last?.ok, true);

const stale = await runScenario({ hotHealWorks: true, staleScopeGate: true });
assert.equal(stale.reloads, 1,
  "an old request-v6 listener must be reloaded despite a current bundle marker");
assert.equal(stale.state.last?.ok, true);
assert.equal(stale.state.last?.reloaded, true);

const retry = await runScenario({hotHealWorks:true,isolationReplies:[null,{}]});
assert.equal(retry.isolationChecks,2,"no-response preflight is retried without resubmitting the request");
assert.equal(retry.state.last.ok,true);
const blocked=await runScenario({hotHealWorks:true,isolationReplies:[{safe_to_dispatch:false,selected_app_controls:1}],expectIsolationFailure:true});
assert.equal(blocked.isolationChecks,3);
assert.equal(blocked.failure.routingDiagnostics.worker_tool_isolation_preflight_v49.selected_app_controls,1);
assert.equal(blocked.failure.routingDiagnostics.worker_tool_isolation_preflight_v49.preflight_attempts,3);
assert.equal(blocked.state.last.ok,false,"a real selected app is never permitted after retries");

// Diagnostic evidence must survive the actual background rejection path,
// without exporting page text, URLs, or arbitrary nested fields.
const missingComposer=await runScenario({hotHealWorks:true,expectIsolationFailure:true,
  isolationReplies:[{safe_to_dispatch:false,composer_present:false,composer_probe:{
    candidate_matches:3,visible_editor_matches:2,dialog_editor_matches:0,
    layoutless_scope_matches:0,control_matches:0,login_composer_ready:true,
    login_detector_available:true,strategy:"not_found",page_text:"private draft",
    document_url:"https://example.invalid/private",arbitrary:{secret:true},
  }}]});
const evidence=missingComposer.failure.routingDiagnostics.worker_tool_isolation_preflight_v49;
assert.equal(evidence.composer_present,false);
assert.equal(evidence.composer_probe.visible_editor_matches,2);
assert.equal(evidence.composer_probe.login_composer_ready,true);
assert.equal(evidence.composer_probe.strategy,"not_found");
assert.equal("page_text" in evidence.composer_probe,false);
assert.equal("document_url" in evidence.composer_probe,false);
assert.equal("arbitrary" in evidence.composer_probe,false);
assert.equal(missingComposer.state.last.tool_preflight.composer_probe.visible_editor_matches,2);
assert.equal(missingComposer.isolationChecks,3);

const loading = await runScenario({ hotHealWorks: false });
assert.equal(loading.reloads, 1, "reload remains a bounded fallback when hot-heal cannot establish the epoch");
assert.equal(loading.state.last?.ok, true);

// A stuck Chrome loading flag must never trigger a destructive repair.
// The actual page must prove complete, current bundle and isolated tools.
async function settledLoadingScenario({readyState="complete", pendingUrl, stale=false, unsafe=false, changed=false}={}) {
  let reloads=0, injections=0, isolationChecks=0, tabReads=0;
  const context={
    Date, Promise, console,
    setTimeout(callback){return setImmediate(callback);},
    clearTimeout(handle){clearImmediate(handle);},
    ensureContent:async()=>{injections++;},
    chrome:{
      tabs:{
        async get(){tabReads++;return {id:123,status:"loading",url:changed&&tabReads>1?"https://chatgpt.com/c/other":"https://chatgpt.com/",pendingUrl};},
        async reload(){reloads++;},
        async sendMessage(_id,message){
          if(message.type==="chat2api.runtime.contract.v71")return {
            ...currentContract(!stale),document_ready_state:readyState,document_url:"https://chatgpt.com/",
          };
          if(message.type==="chat2api.tool-isolation.preflight"){
            isolationChecks++;return {ok:true,version:49,external_account_tools_policy:"deny",
              native_github_tool_policy:"deny",safe_to_dispatch:!unsafe,selected_app_controls:unsafe?1:0,
              unresolved_connection_dialogs:0};
          }
          return null;
        },
      },
      scripting:{async executeScript(){injections++;return [];}},
      storage:{local:{async set(){}}},
    },
  };
  vm.createContext(context);
  vm.runInContext(source,context);
  let ready=false;
  try{ready=await context.__CHAT2API_BACKGROUND_RUNTIME_PREFLIGHT_V71__.verifySettledLoadingDocument(123);}
  catch(error){assert.equal(error.code,"worker_tool_isolation_preflight_failed");}
  assert.equal(reloads,0,"loading fallback must not reload");
  assert.equal(injections,0,"loading fallback must not inject");
  return {ready,isolationChecks};
}
assert.equal((await settledLoadingScenario()).ready,true);
assert.equal((await settledLoadingScenario({readyState:"loading"})).isolationChecks,0);
assert.equal((await settledLoadingScenario({readyState:"interactive"})).ready,false);
assert.equal((await settledLoadingScenario({pendingUrl:"https://chatgpt.com/c/next"})).ready,false);
assert.equal((await settledLoadingScenario({stale:true})).ready,false);
assert.equal((await settledLoadingScenario({unsafe:true})).ready,false);
assert.equal((await settledLoadingScenario({changed:true})).ready,false);

// Exercise the real content contract: a fresh marker cannot prove that an
// old one-shot request-v6 listener was replaced inside a persistent tab.
const contentContractSource = fs.readFileSync(
  new URL("../chrome_extension/content_runtime_contract_v71.js", import.meta.url), "utf8");
const contractContext = {
  __CHAT2API_CONTENT_BUNDLE_MARKER_V71__: {bundle:"0.22.291",revision:71},
  __CHAT2API_REQUEST_CONTENT_V6__: {revision:69},
  __CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__: {version:291},
  document:{documentElement:{getAttribute(){return null;}},readyState:"complete"},
  location:{href:"https://chatgpt.com/"},
  Date,
  chrome:{runtime:{onMessage:{addListener(){},removeListener(){}}}},
};
contractContext.globalThis=contractContext;
vm.createContext(contractContext);
vm.runInContext(contentContractSource, contractContext);
const snapshot=contractContext.__CHAT2API_CONTENT_RUNTIME_CONTRACT_V71__.snapshot;
assert.equal(snapshot().modules.native_scope_gate_v287, false);
contractContext.__CHAT2API_REQUEST_CONTENT_V6__.nativeScopeGateRevision=287;
assert.equal(snapshot().modules.native_scope_gate_v287, true);
assert.equal(snapshot().modules.native_message_identity_v291, false,
  "new helper cannot mask a retained request controller");
contractContext.__CHAT2API_REQUEST_CONTENT_V6__.nativeMessageIdentityRevision=291;
assert.equal(snapshot().modules.native_message_identity_v291,true);
assert.equal(snapshot().modules.tool_isolation_composer_guard_v1,false);
assert.equal(snapshot().modules.draft_pool_guard_v1,false);
contractContext.__CHAT2API_TOOL_ISOLATION_V49__={version:49,composerGuardRevision:1};
assert.equal(snapshot().modules.tool_isolation_composer_guard_v1,false,"regressed v1 guard must not pass current contract");
contractContext.__CHAT2API_TOOL_ISOLATION_V49__={version:49,composerGuardRevision:2};
assert.equal(snapshot().modules.tool_isolation_composer_guard_v1,false,"v2 rejects layoutless composer scopes");
contractContext.__CHAT2API_TOOL_ISOLATION_V49__={version:49,composerGuardRevision:3};
contractContext.__CHAT2API_DRAFT_OWNERSHIP_V44__={poolDraftStatus(){}};
assert.equal(snapshot().modules.tool_isolation_composer_guard_v1,false,"v3 independent resolver is not current");
contractContext.__CHAT2API_TOOL_ISOLATION_V49__={version:49,composerGuardRevision:4};
contractContext.__CHAT2API_LOGIN_DETECTOR_V27__={composerAuthorityRevision:1,resolveComposer(){}};
contractContext.__CHAT2API_REQUEST_CONTENT_V6__.composerAuthorityRevision=1;
assert.equal(snapshot().modules.tool_isolation_composer_guard_v1,false,"retained independent draft controller must not pass");
contractContext.__CHAT2API_DRAFT_OWNERSHIP_V44__.composerAuthorityRevision=1;
assert.equal(snapshot().modules.tool_isolation_composer_guard_v1,true);
assert.equal(snapshot().modules.draft_pool_guard_v1,true);
delete contractContext.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__;
assert.equal(snapshot().modules.native_message_identity_v291,false,
  "a fresh request controller cannot pass without the actual shared helper");

console.log("runtime preflight v71 single-owner regression scenarios passed");


// Execute the actual MAIN scripts with document_start before <html> exists.
// The old scripts silently lost markers, including after reinjection.
for (const [file,key,markers] of [
  ["network_stream_main_v55.js","__CHAT2API_NETWORK_STREAM_MAIN_V55__",{"data-chat2api-network-stream-main-v55":"55","data-chat2api-network-stream-parser":"63"}],
  ["model_evidence_main_v144.js","__CHAT2API_MODEL_EVIDENCE_MAIN_V144__",{"data-chat2api-model-evidence-main-v144":"144"}],
  ["native_tool_stream_main_v63.js","__CHAT2API_NATIVE_TOOL_STREAM_MAIN_V63__",{"data-chat2api-native-tool-stream":"63"}],
  ["multimodal_main_v78.js","__CHAT2API_MULTIMODAL_MAIN_V78__",{"data-chat2api-multimodal-main-v78":"78"}],
]) {
  const attrs=new Map(), events=[];
  const document={documentElement:null,addEventListener(type,callback,options){assert.equal(type,"DOMContentLoaded");assert.equal(options.once,true);events.push(callback);}};
  class WebSocket {send(){}}
  class MessageEvent {get data(){return "";}}
  let messageListeners=0;
  const context={document,WebSocket,MessageEvent,Date,URL,TextDecoder,console,
    fetch:async()=>({}),addEventListener(){messageListeners++;},postMessage(){}};
  context.window=context;
  vm.createContext(context);
  const script=fs.readFileSync(new URL("../chrome_extension/"+file,import.meta.url),"utf8");
  vm.runInContext(script,context);
  assert.equal(attrs.size,0);
  assert.equal(events.length,1,file+" must defer missing root marker");
  const installed=context[key], wrappedFetch=context.fetch, wrappedSend=WebSocket.prototype.send;
  const listenerCount=messageListeners;
  document.documentElement={setAttribute(k,v){attrs.set(k,v);}};
  events[0]();
  for(const [k,v] of Object.entries(markers))assert.equal(attrs.get(k),v,file);
  attrs.clear();
  vm.runInContext(script,context);
  for(const [k,v] of Object.entries(markers))assert.equal(attrs.get(k),v,file+" hot heal");
  assert.equal(context[key],installed);
  assert.equal(context.fetch,wrappedFetch);
  assert.equal(WebSocket.prototype.send,wrappedSend);
  assert.equal(messageListeners,listenerCount,"do not reinstall listeners");
}
