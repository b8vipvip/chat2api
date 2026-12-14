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
      draftProbes.push({id,recover:message.recover});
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
  runtime:{onMessage:{addListener(){}}},
};
const sandbox={
  chrome,URL,Date,console,
  setTimeout:(fn, delay)=>{
    if (delay===300) {backgroundSettles++;queueMicrotask(fn);}
    return 1;
  },clearTimeout:()=>{},
  setInterval:()=>1,clearInterval:()=>{},
  ensureContent:async()=>{checked++;if(!healthy)throw Error("document not ready");return runtimeProof;},
  resolveTargetTabForRequest:async()=>null,
  __CHAT2API_BACKGROUND_RUNTIME_PREFLIGHT_V71__:{revision:71},
  __CHAT2API_CONVERSATION_ROUTING_V1__:{loaded:true,routes:{},activeRequests:new Map()},
};
sandbox.globalThis=sandbox;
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
assert.equal(backgroundSettles,2,"each recovered window waits once in the background");
for (const id of tabs.keys()) {
  assert.deepEqual(draftProbes.filter(probe=>probe.id===id).map(probe=>probe.recover),[true,false],
    "a settled read-only second sample must follow the ownership-safe first probe");
}
assert.equal(removed,0);
assert.equal(created,1);

// A dirty standby is quarantined, not allowed to deadlock all pool warming.
// Simulate one request-scoped window being retired while the remaining standby
// contains unsent text but has no active request or pending mutation.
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

await pool.reconcile("dirty-standby-quarantine");
assert.equal(created,2,"a dirty standby must not block clean replacement-window creation");
assert.equal(windows.size,2,"the pool must restore the configured physical total without N+1 overflow");
let quarantined = await pool.snapshot();
assert.equal(quarantined.total,2);
assert.equal(quarantined.quarantined_physical_total,1);
assert.equal(quarantined.quarantined_dirty_standby_tabs,1);
assert.equal(quarantined.required_idle,1,"the quarantined physical window is unavailable capacity");
assert.equal(quarantined.standby,0,"a dirty composer must never be admitted as standby");
assert.equal(quarantined.last_result.composer_open_barrier.reason,"clear_with_quarantined_dirty_standby");

const cleanId = [...tabs.keys()].find(id => id !== dirtyId);
assert.ok(Number.isInteger(cleanId));
tabs.get(cleanId).status="complete";
pool.runtimePageCompleteAt.set(cleanId,Date.now()-6000);
pool.runtimeRetryAfter.delete(cleanId);
await pool.reconcile("dirty-standby-replacement-ready");
quarantined = await pool.snapshot();
assert.equal(quarantined.total,2);
assert.equal(quarantined.quarantined_physical_total,1);
assert.equal(quarantined.required_idle,1);
assert.equal(quarantined.standby,1,"one clean replacement must be available beside the quarantined tab");
assert.equal(quarantined.runtime_ready_total,1);
assert.equal(quarantined.target_reached,true);
assert.equal(quarantined.verified_ready_window_ids.length,1);
assert.ok(!quarantined.verified_ready_window_ids.includes(dirtyWindowId),
  "the dirty composer must remain excluded from verified admission");
assert.equal(removed,0,"quarantine must preserve the existing tab rather than erase unsent text");
assert.equal(created,2);
console.log("Windows loading window lifecycle VM contract passed");
