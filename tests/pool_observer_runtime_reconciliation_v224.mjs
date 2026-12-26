import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const poolSource = readFileSync(new URL("../chrome_extension/conversation_persistent_pool_v132.js", import.meta.url), "utf8");
const observerSource = readFileSync(new URL("../chrome_extension/background_window_observer_v90.js", import.meta.url), "utf8");

const flush = async () => {
  for (let i = 0; i < 4; i++) await new Promise(resolve => setImmediate(resolve));
};
const windows = Array.from({ length: 5 }, (_, i) => ({
  id: 100 + i,
  tabs: [{ id: 200 + i, windowId: 100 + i, url: "https://chatgpt.com/", status: "complete" }],
}));

async function boot() {
  let now = 10000;
  let physical = windows;
  let beforeReport = null;
  let onPoolStatus = null;
  let inventoryReads = 0;
  const sent = [];
  const checks = [];
  const tabsUpdated = [];
  const messageListeners = [];
  const stored = {
    chat2apiPersistentWindowPoolV132: { target: 5, source: "test" },
    chatgptLoginState: "ready", chatgptLoginComposerReady: true,
  };
  const event = { addListener() {} };
  const chrome = {
    storage: {
      local: {
        async get(defaults) { return { ...defaults, ...stored }; },
        async set(data) { Object.assign(stored, data); },
      },
      onChanged: event,
    },
    windows: {
      async getAll(options) {
        assert.equal(options.populate, true);
        inventoryReads++;
        return physical;
      },
      onCreated: event, onRemoved: event,
    },
    tabs: {
      onUpdated: { addListener(fn) { tabsUpdated.push(fn); } },
      onRemoved: event,
      async get(id) { return physical.flatMap(win => win.tabs).find(tab => tab.id === id); },
      async sendMessage(_id, message) {
        assert.equal(message.type, "chat2api.draft.pool-status");
        return {
          ok: true, revision: 1, standby_ready: true,
          composer_present: true, composer_empty: true, active_request: false,
          mutation_pending: false,
        };
      },
    },
    runtime: { onMessage: { addListener(fn) { messageListeners.push(fn); } } },
    alarms: { onAlarm: event, async create() {} },
  };
  const context = vm.createContext({
    chrome, URL, console,
    Date: class extends Date {
      constructor(...args) { super(...(args.length ? args : [now])); }
      static now() { return now; }
    },
    async ensureContent(id) { checks.push(id); return true; },
    __CHAT2API_BACKGROUND_RUNTIME_PREFLIGHT_V71__: {},
    __CHAT2API_COMPOSER_WINDOW_COORDINATOR_V1__: { async markWindowReady() { return true; } },
    __CHAT2API_CONVERSATION_ROUTING_V1__: { loaded: true, routes: {} },
    // Only run the actual draft sample delay. Drive the reconciliation
    // watchdog and Chrome event timings explicitly for deterministic tests.
    setTimeout(fn, delay) { return delay === 150 ? setImmediate(fn) : {}; },
    clearTimeout(handle) { if (handle?._onImmediate) clearImmediate(handle); },
    setInterval() { return 1; },
    async trySendSocket(payload) {
      sent.push(payload);
      if (payload.metadata?.worker_pool_admission_revision && onPoolStatus) onPoolStatus();
      if (payload.metadata?.window_manager_v90 && beforeReport) await beforeReport();
      return true;
    },
  });
  vm.runInContext(poolSource, context, { filename: "conversation_persistent_pool_v132.js" });
  vm.runInContext(observerSource, context, { filename: "background_window_observer_v90.js" });
  await flush();
  const pool = context.__CHAT2API_PERSISTENT_WINDOW_POOL_V132__;
  const observer = context.__CHAT2API_WINDOW_OBSERVER_V90__;
  const poolReports = () => sent.filter(row => row.metadata?.worker_pool_admission_revision === 224);
  const observerReports = () => sent.filter(row => row.metadata?.window_manager_v90);
  const latest = () => observerReports().at(-1).metadata.window_manager_v90;
  assert.equal(latest().active.length, 5);
  assert.ok(latest().active.every(row => row.status === "runtime_pending"));
  // A complete event starts the actual four-second settle window.
  for (const tab of windows.flatMap(win => win.tabs)) {
    for (const listener of tabsUpdated) listener(tab.id, { status: "complete" });
  }
  const early = await pool.reconcile("before-document-settle");
  await flush();
  assert.equal(early.standby, 0);
  assert.equal(checks.length, 0);
  return {
    pool, observer, checks, latest, poolReports, observerReports,
    advance(value) { now = value; },
    blockReport(fn) { beforeReport = fn; },
    onPoolStatus(fn) { onPoolStatus = fn; },
    setPhysical(value) { physical = value; },
    reads() { return inventoryReads; },
  };
}

// Reproduce the post-restart production signature with the real v132
// reconcile/preflight and real v90 listener/report functions in one VM.
const promoted = await boot();
promoted.advance(15000);
const result = await promoted.pool.reconcile("after-document-settle");
await flush();
assert.equal(promoted.checks.length, 5);
assert.equal(result.standby, 5);
assert.equal(promoted.poolReports().at(-1).metadata.reserve_window_live_diagnostics.ready, 5);
const expectedIds = windows.map(win => win.id);
assert.deepEqual(Array.from(promoted.poolReports().at(-1).metadata.worker_pool_ready_window_ids), expectedIds);
assert.deepEqual(Array.from(promoted.latest().active.filter(row => row.status === "ready"), row => row.window_id), expectedIds,
  "pool promotion must trigger an independent fresh observer report, without another Chrome event");
assert.equal(promoted.latest().inventory_verified_at_ms, 15000);
const previousReads = promoted.reads();
promoted.advance(30000);
await promoted.pool.reconcile("online-integrity-15s");
await flush();
assert.ok(promoted.reads() > previousReads);
assert.equal(promoted.latest().inventory_verified_at_ms, 30000, "unchanged ready identities must still prove inventory freshness");

// A status report sampled before promotion is deliberately blocked in flight.
// Reconcile must request a new independent inventory after that report drains.
const overlap = await boot();
let releaseOld;
let oldBegan;
const began = new Promise(resolve => { oldBegan = resolve; });
overlap.blockReport(() => new Promise(resolve => { releaseOld = resolve; oldBegan(); }));
const pending = overlap.observer.report(true);
await began;
overlap.blockReport(null);
overlap.advance(15000);
await overlap.pool.reconcile("promotion-during-report");
assert.equal(overlap.latest().standby_count, 0);
const readsBeforeRelease = overlap.reads();
releaseOld();
await pending;
await flush();
assert.equal(overlap.latest().standby_count, 5, "fresh observation must not be coalesced into pre-promotion report");
assert.ok(overlap.reads() > readsBeforeRelease, "observer must obtain a separate Chrome inventory");
assert.equal(overlap.latest().inventory_verified_at_ms, 15000);

// A tab can be replaced between the pool inventory and the independent
// observer call. A matching window ID alone must never confer readiness.
const replacement = await boot();
replacement.advance(15000);
replacement.onPoolStatus(() => {
  replacement.onPoolStatus(null);
  replacement.setPhysical(windows.map(win => win.id === 104
    ? { ...win, tabs: [{ ...win.tabs[0], id: 999 }] } : win));
});
await replacement.pool.reconcile("replacement-after-pool-inventory");
await flush();
assert.equal(replacement.poolReports().at(-1).metadata.worker_pool_ready_windows, 5);
assert.equal(replacement.latest().standby_count, 4);
const replaced = replacement.latest().active.find(row => row.window_id === 104);
assert.equal(replaced.tab_id, 999);
assert.equal(replaced.status, "runtime_pending", "do not blindly copy admission IDs to observer");

console.log("Pool observer runtime reconciliation VM contract passed");
