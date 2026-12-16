import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../chrome_extension/conversation_persistent_pool_v132.js", import.meta.url), "utf8");
const tabs = new Map([[11, {id:11,windowId:101,url:"https://chatgpt.com/",status:"loading"}]]);
const windows = new Map([[101,{id:101,tabId:11}]]);
const storage = {
  chat2apiPersistentWindowPoolV132: {target:2,source:"test"},
  chatgptLoginState:"ready",chatgptLoginComposerReady:true,
  chat2apiWorkerMasterDisabledV61:false,
};
const tabUpdated = [], tabRemoved = [], windowCreated = [], windowRemoved = [];
let created=0, removed=0, checked=0, healthy=false, draftVerified=false;
let runtimeProof=true;
const draftProbes = [];
const dirtyTabs = new Set();
const listeners = [];
let writing = false;
let backgroundSettles = 0;
const chrome = {
  storage:{
    local:{
      async get(defaults={}) {return {...(typeof defaults==="object" && defaults || {}),...storage};},
      async set(values) {Object.assign(storage,values);},
      async remove(key) {delete storage[key];},
    },
    onChanged:{addListener(){}},
  },
  windows:{
    async getAll() {return [...windows.values()].map(win=>({
      id:win.id,tabs:[{...tabs.get(win.tabId)}],
    }));},
    async create(options) {
      const id=200+(++created), tabId=300+created;
      tabs.set(tabId,{id:tabId,windowId:id,url:options.url,status:"loading"});
      windows.set(id,{id,tabId});
      return {id,tabs:[{...tabs.get(tabId)}]};
    },
    async remove(id) {removed++;const win=windows.get(id);if(win)tabs.delete(win.tabId);windows.delete(id);},
    onCreated:{addListener(fn){windowCreated.push(fn);}},
    onRemoved:{addListener(fn){windowRemoved.push(fn);}},
  },
  tabs:{
    async get(id){if(!tabs.has(id))throw Error("missing tab");return {...tabs.get(id)};},
    async update(id,change){Object.assign(tabs.get(id),change);return {...tabs.get(id)};},
    async query({windowId}={}){return [...tabs.values()].filter(t=>windowId==null||t.windowId===windowId);},
    async sendMessage(id, message) {
      assert.equal(message.type, "chat2api.draft.pool-status");
      assert.equal(message.requestId, "");
      assert.equal(message.recover, message.backgroundSettle);
      draftProbes.push({id,recover:message.recover,backgroundSettle:message.backgroundSettle});
      if (dirtyTabs.has(id)) return {
        ok:true, revision:1, composer_present:true, composer_empty:false,
        mutation_pending:false, active_request:false, standby_ready:false,
        draft_automation_owned:true, draft_record_status:"terminal",
        draft_human_touched:false, safe_to_quarantine:true,
      };
      if (!draftVerified) return null;
      return {ok:true, revision:1, composer_present:true, composer_empty:true, standby_ready:true};
    },
    onUpdated:{addListener(fn){tabUpdated.push(fn);}},
    onRemoved:{addListener(fn){tabRemoved.push(fn);}},
  },
  alarms:{create:async()=>{},clear:async()=>{},onAlarm:{addListener(){}}},
  runtime:{onMessage:{addListener(fn){listeners.push(fn);}}},
};
const sandbox={
  chrome,URL,Date,console,
  setTimeout:(fn, delay)=>{
    if (delay===300) {backgroundSettles++;queueMicrotask(fn);}
    else if (delay===150) queueMicrotask(fn);
    return 1;
  },clearTimeout:()=>{},
  setInterval:()=>1,clearInterval:()=>{},
  ensureContent:async()=>{checked++;if(!healthy)throw Error("document not ready");return runtimeProof;},
  resolveTargetTabForRequest:async()=>null,
  __CHAT2API_BACKGROUND_RUNTIME_PREFLIGHT_V71__:{revision:71},
  __CHAT2API_CONVERSATION_ROUTING_V1__:{loaded:true,routes:{},activeRequests:new Map(),terminalSettlements:new Map()},
  __CHAT2API_COMPOSER_WINDOW_COORDINATOR_V1__:{
    pending:new Set(),
    snapshot:()=>({prompt_write_active:writing,mutation_tab_id:writing?11:null}),
    async registerPendingWindow(token,tabId,windowId){this.pending.add(tabId);return true;},
    async markWindowReady(tabId){this.pending.delete(tabId);return true;},
  },
};
sandbox.globalThis=sandbox;
sandbox.chat2apiCreateWindowStaggered=async (options,meta={})=>{
  if(typeof meta.beforeCreate==="function") await meta.beforeCreate();
  const created=await chrome.windows.create(options);
  if(meta.trackComposerReady===true){
    const tab=Array.isArray(created?.tabs)?created.tabs.find(item=>Number.isInteger(item?.id)):null;
    if(!tab?.id || !await sandbox.__CHAT2API_COMPOSER_WINDOW_COORDINATOR_V1__.registerPendingWindow("test",tab.id,created.id,meta.reason)){
      throw new Error("test window could not register pending composer proof");
    }
  }
  return created;
};
sandbox.chat2apiWithComposerWindowPermit=async (reason,task)=>task({
  registerPendingWindow:async()=>true,
});
vm.createContext(sandbox);
vm.runInContext(source,sandbox,{filename:"conversation_persistent_pool_v132.js"});
const pool=sandbox.__CHAT2API_PERSISTENT_WINDOW_POOL_V132__;
assert.ok(pool);
await pool.reconcile("windows-loading-initial");
assert.equal(windows.size,2,"one existing loading tab must count toward physical capacity");
assert.equal(created,1);
assert.equal(checked,0,"runtime preflight must not touch loading tabs");
assert.equal(removed,0);
await pool.reconcile("windows-loading-repeat");
assert.equal(created,1,"loading tabs cannot trigger repeated creation");
assert.equal(removed,0);

await assert.rejects(
  pool.claimSlotForRequest({routing:{api_key_id:"key_1"}}),
  e=>e.code==="worker_window_runtime_pending",
  "admission must wait for an existing loading tab instead of replacing it",
);
assert.equal(created,1);

for(const tab of tabs.values()){
  tab.status="complete";
  for(const fn of tabUpdated)fn(tab.id,{status:"complete"},tab);
}
await pool.reconcile("document-just-completed");
assert.equal(checked,0,"document_idle modules must receive a settling grace period");
assert.equal(removed,0);
for(const id of tabs.keys())pool.runtimePageCompleteAt.set(id,Date.now()-6000);
await pool.reconcile("document-runtime-stale");
assert.equal(checked,2,"one runtime check per settled tab");
assert.equal(removed,0,"a runtime failure is not a window deletion signal");
assert.equal(created,1,"runtime failures must not create replacement tabs");
const checkedAfterFailure=checked;
await pool.reconcile("runtime-cooldown");
assert.equal(checked,checkedAfterFailure,"preflight reloads must be rate-limited during recovery");
healthy=true;
// Match the real v71 contract: only explicit true authorizes draft sampling.
// A resolved promise without a positive proof is not a healthy document.
for(const invalidProof of [undefined,false]){
  runtimeProof=invalidProof;
  draftVerified=true;
  const previousChecks=checked;
  for(const id of tabs.keys())pool.runtimeRetryAfter.delete(id);
  await pool.reconcile("runtime-proof-missing");
  const pending=await pool.snapshot();
  assert.equal(checked,previousChecks+2);
  assert.equal(pending.runtime_ready_total,0,"missing or negative runtime proof cannot promote a window");
  assert.equal(pending.standby,0);
  assert.equal(draftProbes.length,0,"draft sampling must not substitute for runtime proof");
  assert.equal(removed,0);
  assert.equal(created,1);
}
runtimeProof=true;
draftVerified=false;
for(const id of tabs.keys())pool.runtimeRetryAfter.delete(id);
await pool.reconcile("runtime-without-draft-proof");
assert.equal((await pool.snapshot()).runtime_ready_total,0,
  "a loaded runtime alone cannot promote a tab without verified draft state");
assert.deepEqual(new Set(draftProbes.map(probe=>probe.id)),new Set(tabs.keys()));
assert.ok(draftProbes.every(probe=>probe.recover), "failed first samples must not request a second sample");
assert.equal(backgroundSettles,0);
assert.equal(removed,0);
assert.equal(created,1);
draftVerified=true;
draftProbes.length=0;
for(const id of tabs.keys())pool.runtimeRetryAfter.delete(id);
await pool.reconcile("runtime-recovered");
const snapshot=await pool.snapshot();
assert.equal(snapshot.standby,2,"healthy existing pages become available without reopening");
assert.equal(snapshot.runtime_ready_total,2);
assert.equal(draftProbes.filter(probe=>probe.recover && probe.backgroundSettle===true).length,2,
  "each recovered window must request one ownership-safe background settle");
for (const id of tabs.keys()) {
  assert.deepEqual(draftProbes.filter(probe=>probe.id===id).map(probe=>probe.recover),[true,false,false,false],
    "three settled read-only samples must follow the ownership-safe first probe");
}
assert.equal(removed,0);
assert.equal(created,1);

// Quarantine the contaminated page, keep replenishing, and admit only
// verified slots. A real write must still defer the physical create.
const dirtyId = [...tabs.keys()][0];
const retiredId = [...tabs.keys()].find(id => id !== dirtyId);
assert.ok(Number.isInteger(dirtyId) && Number.isInteger(retiredId));
const dirtyWindowId = tabs.get(dirtyId).windowId;
const retiredWindowId = tabs.get(retiredId).windowId;
dirtyTabs.add(dirtyId);
tabs.delete(retiredId);
windows.delete(retiredWindowId);
pool.runtimeReadyTabs.set(dirtyId,false);
pool.runtimePageCompleteAt.set(dirtyId,Date.now()-6000);
pool.runtimeRetryAfter.delete(dirtyId);

writing=true;
await pool.reconcile("request-writing");
assert.equal(created,1,"an actual prompt write must exclude creation");
assert.equal((await pool.snapshot()).last_result.composer_open_barrier.reason,"composer_mutation_in_progress");
writing=false;
await pool.reconcile("idle-prompt-residue");
assert.equal(created,2,"the dirty idle page must not block replenishment");
assert.equal(windows.size,2);
let quarantined = await pool.snapshot();
assert.equal(quarantined.total,2);
assert.equal(quarantined.quarantined_physical_total,1);
assert.equal(quarantined.quarantined_dirty_standby_tabs,1);
assert.equal(quarantined.required_idle,1,"the dirty physical window is unavailable capacity");
assert.equal(quarantined.standby,0,"a dirty composer must never be admitted as standby");
assert.equal(quarantined.target_reached,false);
assert.equal(quarantined.last_result.composer_open_barrier.reason,"clear");
assert.equal(removed,0,"the dirty tab must not be erased as a substitute for proving it empty");

dirtyTabs.delete(dirtyId);
pool.runtimePageCompleteAt.set(dirtyId,Date.now()-6000);
pool.runtimeRetryAfter.delete(dirtyId);
await pool.reconcile("dirty-composer-verified-empty");
assert.equal(created,2,"recovery must not exceed the configured total");
assert.equal(windows.size,2);
const cleanId = [...tabs.keys()].find(id => id !== dirtyId);
assert.ok(Number.isInteger(cleanId));
tabs.get(cleanId).status="complete";
pool.runtimePageCompleteAt.set(cleanId,Date.now()-6000);
pool.runtimeRetryAfter.delete(cleanId);
await pool.reconcile("new-window-runtime-ready");
quarantined = await pool.snapshot();
assert.equal(quarantined.total,2);
assert.equal(quarantined.quarantined_physical_total,0);
assert.equal(quarantined.required_idle,2);
assert.equal(quarantined.standby,2,"both clean windows become available after composer verification");
assert.equal(quarantined.runtime_ready_total,2);
assert.equal(quarantined.target_reached,true);
assert.equal(quarantined.verified_ready_window_ids.length,2);
assert.ok(quarantined.verified_ready_window_ids.includes(dirtyWindowId),
  "the former dirty window may be admitted only after it is reverified empty");
assert.equal(removed,0);
assert.equal(created,2);
// Reproduce the two-physical/one-ready/target-five diagnostic. The first
// tab fails cleanup, the second accepts work and all three missing slots open.
await pool.setTarget(5);
dirtyTabs.add(dirtyId);
pool.runtimeReadyTabs.delete(dirtyId);
pool.runtimeRetryAfter.delete(dirtyId);
await pool.reconcile("one-dirty-one-clean-target-five");
const replenished=await pool.snapshot();
assert.equal(replenished.total,5);
assert.equal(replenished.standby,1);
assert.equal(replenished.runtime_loading_total,3);
assert.equal(removed,0);
assert.equal(created,5);
assert.deepEqual([...replenished.verified_ready_window_ids],[tabs.get(cleanId).windowId]);
await assert.rejects(pool.claimSlotForRequest({routing:{api_key_id:"bad",worker_verified_spare_window_claim:dirtyWindowId}}),
  error=>error.code==="worker_verified_window_claim_stale");
const claim=await pool.claimSlotForRequest({routing:{api_key_id:"ok",worker_verified_spare_window_claim:tabs.get(cleanId).windowId}});
assert.equal(claim.tab_id,cleanId);
assert.equal(windows.size,5);

// Use the actual content-side preflight and the real background approval
// listener. A partial prompt has no matching ownership fingerprint.
const owner=readFileSync(new URL("../chrome_extension/content_draft_ownership_v43.js",import.meta.url),"utf8");
const editor={isConnected:true,text:"partial restored prompt"};
let editCount=0, duringApproval=()=>{}, generating=false;
const page={
  state:{recovered:0},v5:{active:null},composer:()=>editor,composerText:()=>editor.text,
  generating:()=>generating,matchingRecord:async()=>null,resetLegacyMarkers:()=>{},
  setComposerText:(node,text)=>{assert.equal(node,editor);assert.equal(text,"");editCount++;node.text=text;},
  chrome:{runtime:{sendMessage:async message=>{
    assert.equal(message.type,"chat2api.draft.can-clear-idle");
    assert.deepEqual(Object.keys(message),["type"]);
    const result=await new Promise(resolve=>{
      const handled=listeners.some(fn=>fn(message,{tab:tabs.get(dirtyId)},resolve)===true);
      assert.ok(handled);
    });
    duringApproval();
    return result;
  }}},
};
vm.runInNewContext(owner.slice(owner.indexOf("  function poolDraftStatus("),
  owner.indexOf("  function publishIdleDraftState("))+"\nthis.verify=standbyDraftPreflight;",page);
const router=sandbox.__CHAT2API_CONVERSATION_ROUTING_V1__;
const rejectCleanup=async()=>{
  assert.equal((await page.verify(true)).standby_ready,false);
  assert.equal(editCount,0);
};
router.activeRequests.set("live",{tab_id:dirtyId});
await rejectCleanup();
router.activeRequests.clear();
pool.reservations.set("hold",dirtyWindowId);
await rejectCleanup();
pool.reservations.delete("hold");
router.routes.leased={tab_id:dirtyId,window_id:dirtyWindowId};
await rejectCleanup();
delete router.routes.leased;
sandbox.__CHAT2API_NATIVE_PAGE_DIAG_TAB_IDS_V1__=new Set([dirtyId]);
await rejectCleanup();
sandbox.__CHAT2API_NATIVE_PAGE_DIAG_TAB_IDS_V1__.clear();
generating=true;
await rejectCleanup();
generating=false;
for (const controller of ["__CHAT2API_IMAGE_CONTROLLER_V3__","__CHAT2API_VOICE_CONTENT_V2__","__CHAT2API_VOICE_LIVE_CONTENT_V2__"]){
  page[controller]={active:{requestId:"live"}};
  await rejectCleanup();
  delete page[controller];
}
duringApproval=()=>{page.v5.active={requestId:"new-request"};};
await rejectCleanup();
page.v5.active=null;
duringApproval=()=>{page.state.dispatchingRequestId="preparing";};
await rejectCleanup();
page.state.dispatchingRequestId="";
duringApproval=()=>{editor.text="changed during authorization";};
await rejectCleanup();
duringApproval=()=>{};
const recovered=await page.verify(true);
assert.equal(recovered.draft_cleanup_reason,"idle-pool-residue-cleared");
assert.equal(editor.text,"");
assert.equal(editCount,1);
assert.equal(page.state.recovered,1);
assert.equal(recovered.standby_ready,true);
assert.equal((await page.verify(true)).standby_ready,true);
assert.equal(editCount,1,"empty editor is left alone");
console.log("Windows loading window lifecycle VM contract passed");
