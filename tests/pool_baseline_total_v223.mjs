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
assert.match(poolSource,/const unavailableIds = new Set\(\[\.\.\.routedRows\.map\(row => row\.window_id\), \.\.\.physicalBusyIds\]\)/);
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
