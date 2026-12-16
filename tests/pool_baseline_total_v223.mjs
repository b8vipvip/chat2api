import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const poolSource = fs.readFileSync(new URL('../chrome_extension/conversation_persistent_pool_v132.js', import.meta.url), 'utf8');
const start = poolSource.indexOf('  function requiredWindowTotal(');
const stop = poolSource.indexOf('  function snapshotFrom(', start);
assert.ok(start > 0 && stop > start, 'real v132 policy must exist');
const context = { MAX_TARGET: 32, MAX_PHYSICAL_WINDOWS: 32, normalizeTarget: value => Number(value) >= 1 && Number(value) <= 32 ? Math.floor(Number(value)) : null };
const policy = vm.runInNewContext(poolSource.slice(start, stop) + '\nrequiredWindowTotal', context);
const cases = [[0,3,3],[1,3,2],[2,3,1],[3,3,0],[2,3,1],[0,3,3]];
for (const [busy,total,idle] of cases) {
  assert.equal(policy(3,busy,busy),total,`busy ${busy}: window_count 3 requires total ${total}`);
  assert.equal(total-busy,idle);
}
assert.equal(policy(3,4,4),4,'existing in-flight routes are protected if legacy state briefly exceeds target');
assert.equal(policy(3,2,3),3,'route leases and reservations are included in total');
assert.equal(policy(3,6,3),6,'distinct route-owned and busy windows are both counted in the physical union');
assert.equal(policy(3,32,32),32);
assert.equal(policy(32,32,32),32);
assert.equal(policy(3,2,2,true),1,'explicit logout compact mode');
assert.match(poolSource,/const MAX_PHYSICAL_WINDOWS = MAX_TARGET;/);
// Drive the actual snapshot accounting rather than requiring a specific Set literal.
const snapshotStop = poolSource.indexOf('  async function snapshot()', stop);
assert.ok(snapshotStop > stop, 'real v132 snapshot must exist');
const snapshotState = {
  target: 5,
  dirtyStandbyTabs: new Set([105]),
  replenishableDirtyStandbyTabs: new Set([105]),
  protectedDirtyStandbyTabs: new Set(),
  runtimeFailureByTab: new Map(),
  runtimeRetryAfter: new Map(),
  reservations: new Map(),
};
const snapshot = vm.runInNewContext(
  poolSource.slice(start, snapshotStop) + '\nsnapshotFrom',
  { ...context, state: snapshotState, STANDBY_SEMANTICS_REVISION: 1,
    ONLINE_INTEGRITY_INTERVAL_MS: 0, routeByWindow: value => value.routes,
    busyWindowIds: value => value.busy, standbyRows: rows => rows.filter(row => row.runtime_ready),
    stalledLoading: () => false },
);
const rows = [1, 2, 3, 4, 5].map(id => ({
  window_id: id, tab_id: id + 100, status: 'complete', routable: id !== 5, runtime_ready: id !== 5,
}));
const value = { routes: new Map(), busy: new Set() };
const withDirty = snapshot(rows, value, { ready: true }, false);
assert.equal(withDirty.required_total, 5, 'one quarantined window plus four clean windows is five, not six');
assert.equal(withDirty.unavailable_physical_total, 1);
assert.equal(withDirty.quarantined_physical_total, 1);
assert.equal(withDirty.required_idle, 4);
assert.equal(withDirty.target_reached, true);
assert.ok(!withDirty.verified_ready_window_ids.includes(5), 'quarantine is not ready capacity');

// A protected human/unknown draft has identical physical accounting: preserve
// its tab, exclude it from admission, and still use the remaining N-1 slots.
snapshotState.replenishableDirtyStandbyTabs.clear();
snapshotState.protectedDirtyStandbyTabs.add(105);
const withProtectedDirty = snapshot(rows, value, { ready: true }, false);
assert.equal(withProtectedDirty.required_total, 5);
assert.equal(withProtectedDirty.unavailable_physical_total, 1);
assert.equal(withProtectedDirty.protected_dirty_physical_total, 1);
assert.equal(withProtectedDirty.quarantined_physical_total, 0);
assert.equal(withProtectedDirty.required_idle, 4);
assert.equal(withProtectedDirty.target_reached, true);
assert.ok(!withProtectedDirty.verified_ready_window_ids.includes(5),
  'protected draft remains excluded from request admission');

snapshotState.replenishableDirtyStandbyTabs.add(105);
snapshotState.protectedDirtyStandbyTabs.clear();
const busyAndDirty = snapshot(rows, { ...value, busy: new Set([5, 999]) }, { ready: true }, false);
assert.equal(busyAndDirty.unavailable_physical_total, 1, 'coincident dirty/reserved windows count once and stale IDs do not count');
assert.match(poolSource,/while \(rows\.length < requiredTotal && rows\.length < MAX_PHYSICAL_WINDOWS\)/);
assert.doesNotMatch(poolSource,/createStandby\("request-admission"\)/);
assert.match(poolSource,/request-window-not-ready-v153/);
const legacy=fs.readFileSync(new URL('../chrome_extension/background_window_limit_v121.js',import.meta.url),'utf8');
const cap=fs.readFileSync(new URL('../chrome_extension/background_routed_window_cap_v111.js',import.meta.url),'utf8');
assert.match(legacy,/if \(globalThis\.__CHAT2API_PERSISTENT_WINDOW_POOL_V132__\) return false/);
assert.match(cap,/owner: "persistent-window-pool-v132", closed: 0/);
const router=fs.readFileSync(new URL('../chrome_extension/conversation_routing.js',import.meta.url),'utf8');
assert.match(router,/const IDLE_CLOSE_MS = 5 \* 1000/);
console.log('v153 total window-count policy verified');

const slice=(a,b)=>poolSource.slice(poolSource.indexOf(a),poolSource.indexOf(b,poolSource.indexOf(a)+1));
const compile=()=>slice("  function routeEntries(","  async function clearRouteAlarm")+slice("  async function closeWindow(","  async function protectedWindowIds")+slice("  async function shrinkStandby(","  async function reconcileNow")+slice("  chrome.tabs.onUpdated.addListener(","  chrome.tabs.onRemoved.addListener(")+"\nshrinkStandby";
async function scenario(mode,{event="loading"}={}){
 const state={runtimeReadyTabs:new Map([[1,true],[2,true],[3,true]]),reservations:new Map(),closed:0};
 for(const k of ["runtimeDocumentEpoch","dirtyStandbyTabs","uncertainDirtyStandbyTabs","replenishableDirtyStandbyTabs","protectedDirtyStandbyTabs","runtimePageCompleteAt","runtimeLoadingSince","runtimeRetryAfter","runtimeFailureByTab"])state[k]=new Map();
 let handler, release, started;
 const began=new Promise(r=>{started=r});
 const calls=[], router={routes:{}};
 const chrome={tabs:{async get(id){return {id,windowId:id===2 && event==="replacement"?88:id};},onUpdated:{addListener(fn){handler=fn}}},windows:{remove(id){calls.push(id); if(id===1)return new Promise(r=>{release=r;started()});return Promise.resolve()}}};
 const context={state,chrome,ROUTER_KEY:"router",router,scheduleReconcile(){},protectedWindowIds:async()=>new Set()};
 const shrink=vm.runInNewContext(compile(),context);
 const rows=[1,2,3].map(id=>({window_id:id,tab_id:id,routable:true,runtime_ready:true}));
 const result=shrink(router,rows,1,mode,mode==="compact");
 await began;
 if(event==="loading"){handler(2,{status:"loading"});assert.equal(state.runtimeReadyTabs.has(2),false);}
 if(event==="route"){router.routes.normal={window_id:2};}
 release();const out=await result;
 return {calls,closed:out.closed,deferred:out.deferred};
}

assert.deepEqual(await scenario("normal"),{calls:[1],closed:1,deferred:1},
  "navigation while a prior removal is pending must defer the remaining normal trim");
assert.deepEqual(await scenario("compact"),{calls:[1,2],closed:2,deferred:0},
  "valid explicit compaction is not blocked by runtime readiness loss");
assert.deepEqual(await scenario("normal",{event:"replacement"}),{calls:[1],closed:1,deferred:1},
  "do not remove a window after its original tab moves away");
assert.deepEqual(await scenario("compact",{event:"replacement"}),{calls:[1,3],closed:2,deferred:0},
  "explicit compaction can continue, but must never remove a replacement");
assert.deepEqual(await scenario("normal",{event:"route"}),{calls:[1,3],closed:2,deferred:0},
  "new route ownership remains protected");
