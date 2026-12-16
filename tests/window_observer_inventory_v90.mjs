import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../chrome_extension/background_window_observer_v90.js", import.meta.url), "utf8");
const windowId = 17;
const tabId = 51;
const storageKey = "chat2apiWindowObserverV90";
const live = [{ id: windowId, tabs: [{ id: tabId, url: "https://chatgpt.com/", status: "complete" }] }];

async function boot({ stored = undefined, firstInventory = () => Promise.resolve(live), expectedActive = 1 } = {}) {
  let inventory = firstInventory;
  let removed;
  let onMessage;
  const writes = [];
  const sent = [];
  let now = 1000;
  const chrome = {
    storage: { local: { get: async () => ({ [storageKey]: stored }), set: async data => { writes.push(data[storageKey]); } } },
    windows: {
      getAll: options => {
        assert.equal(options.populate, true);
        return inventory();
      },
      onRemoved: { addListener: callback => { removed = callback; } },
      onCreated: { addListener() {} },
    },
    tabs: { onUpdated: { addListener() {} } },
    runtime: { onMessage: { addListener: callback => { onMessage = callback; } } },
  };
  const context = vm.createContext({
    chrome, URL,
    Date: class extends Date { static now() { return now; } },
    handleServerMessage: async () => {},
    trySendSocket: async report => { sent.push(report); return true; },
    __CHAT2API_PERSISTENT_WINDOW_POOL_V132__: { version: 132, runtimeReadyTabs: new Map([[tabId, true]]) },
    // Background timers are irrelevant to these explicit inventory and Chrome event steps.
    setTimeout: () => 1, clearTimeout() {},
  });
  vm.runInContext(source, context, { filename: "background_window_observer_v90.js" });
  // Let the startup inventory report finish before mutating the mock.
  await new Promise(resolve => setImmediate(resolve));
  vm.runInContext(readFileSync(new URL("../chrome_extension/background_window_refresh_v129.js", import.meta.url), "utf8"), context);
  const observer = context.chat2apiWindowObserverV90;
  assert.equal(observer.snapshot().active.length, expectedActive);
  if (expectedActive) assert.equal(observer.snapshot().active[0].status, "ready");
  assert.equal(observer.snapshot().closed.length, 0);
  return { observer, writes, sent, context, onMessage, setNow: value => { now = value; }, refresh: () => context.handleServerMessage({ type: "window.manager.refresh", control_id: "test" }), setInventory: next => { inventory = next; }, remove: () => removed(windowId) };
}

for (const [label, incomplete] of [
  ["rejected", () => Promise.reject(new Error("synthetic inventory unavailable"))],
  ["null", () => Promise.resolve(null)],
  ["missing tabs", () => Promise.resolve([{ id: windowId }])],
]) {
  const { observer, writes, sent, refresh, setNow, setInventory, remove } = await boot();
  const writesBefore = writes.length;
  const ready = observer.snapshot().active[0];
  assert.equal(observer.snapshot().inventory_verified_at_ms, 1000, label);
  setNow(1500);
  setInventory(incomplete);
  await refresh();
  const failedRefresh = sent.at(-2).metadata.window_manager_v88;
  assert.equal(failedRefresh.updated_at_ms, 1500, label + " status is newly published");
  assert.equal(failedRefresh.inventory_verified_at_ms, 1000, label + " inventory proof is old");
  assert.equal(failedRefresh.active[0]?.window_id, windowId, label + " must not close tracked window");
  assert.equal(failedRefresh.active[0].last_seen_at_ms, ready.last_seen_at_ms, label + " must not claim a fresh sighting");
  assert.equal(failedRefresh.closed.length, 0, label);
  assert.equal(writes.length, writesBefore, label + " must not persist an inferred close");
  setNow(1600);
  setInventory(() => Promise.resolve(live));
  const refreshed = await observer.report(true);
  assert.equal(refreshed.inventory_verified_at_ms, 1600, label + " no-op inventory still proves freshness");
  assert.equal(refreshed.active[0].status, "ready", label);
  assert.equal(refreshed.active[0].window_no, ready.window_no, label + " preserves logical identity");
  remove();
  assert.equal(observer.snapshot().active.length, 0, label + " real removal still closes");
  assert.equal(observer.snapshot().closed[0].close_reason, "chrome-window-removed", label);
}

const previous = await boot();
const persisted = previous.writes.at(-1);
assert.equal(persisted.active.length, 1);
const restarted = await boot({
  stored: persisted,
  firstInventory: () => Promise.reject(new Error("synthetic inventory unavailable at startup")),
});
assert.equal(restarted.observer.snapshot().inventory_verified_at_ms, 0);
assert.equal(restarted.observer.snapshot().active[0].window_id, windowId);
assert.equal(restarted.writes.length, 0, "failed startup inventory must not overwrite persisted observations");
restarted.setInventory(() => Promise.resolve(live));
assert.equal((await restarted.observer.report(true)).active[0].window_no, persisted.active[0].window_no);

const { observer, setNow, setInventory } = await boot();
setNow(1700);
setInventory(() => Promise.resolve([]));
const empty = await observer.report(true);
assert.equal(empty.inventory_verified_at_ms, 1700);
assert.equal(empty.active.length, 0);
assert.equal(empty.closed[0].close_reason, "window-missing-after-service-worker-restart");
// A later response from an older inventory read must not make that read look newer.
const overlap = await boot();
let finishInventory;
overlap.setNow(1800);
overlap.setInventory(() => new Promise(resolve => { finishInventory = resolve; }));
const pending = overlap.observer.report(true);
await new Promise(resolve => setImmediate(resolve));
overlap.setNow(1900);
let forced = 0;
overlap.setInventory(() => { forced += 1; return Promise.resolve(live); });
const requested = overlap.refresh();
await new Promise(resolve => setImmediate(resolve));
assert.equal(forced, 0, "explicit refresh waits for the outstanding status report");
finishInventory(live);
const old = await pending;
await requested;
assert.equal(old.inventory_verified_at_ms, 1800);
assert.equal(old.updated_at_ms, 1900);
assert.equal(overlap.sent.at(-2).metadata.window_manager_v88.inventory_verified_at_ms, 1900);
assert.equal(forced, 1, "the bridge performs a new Chrome inventory after waiting");

const outside = [{ id: windowId, tabs: [{ id: tabId, url: "https://example.test/", status: "complete" }] }];
const parked = await boot();
const originalNo = parked.observer.snapshot().active[0].window_no;
parked.setInventory(() => Promise.resolve(outside));
let inactive = await parked.observer.report(true);
assert.equal(inactive.active.length, 0, "present but ineligible, not active");
assert.equal(inactive.standby_count, 0);
assert.equal(inactive.closed.length, 0, "a present window must not be listed as closed");
assert.equal(inactive.events.filter(event => event.type === "removed").length, 0);
assert.equal(JSON.stringify(inactive).includes("example.test"), false);
await assert.rejects(parked.observer.capture(windowId), /Unknown active Worker route window/);

// A terminal event may update historical accounting, but cannot activate
// a window that no longer has a tracked tab.
parked.context.__CHAT2API_CONVERSATION_ROUTING_V1__ = {
  routes: { "route::request::synthetic": { window_id: windowId, tab_id: tabId, inflight_request_id: "synthetic" } },
};
parked.onMessage({ type: "chat2api.event", event: { request_id: "synthetic", type: "chat.completed" } });
assert.equal(parked.observer.snapshot().active.length, 0);

const parkedStorage = parked.writes.at(-1);
const offOriginRestart = await boot({
  stored: parkedStorage, firstInventory: () => Promise.resolve(outside), expectedActive: 0,
});
offOriginRestart.setInventory(() => Promise.resolve(live));
const returned = await offOriginRestart.observer.report(true);
assert.equal(returned.active[0].window_no, originalNo);
assert.equal(returned.closed.length, 0);
assert.equal(returned.events.filter(event => event.type === "created").length, 1);
parked.remove();
parked.remove();
assert.equal(parked.observer.snapshot().closed.length, 1, "real onRemoved still closes once while parked");
assert.equal(parked.observer.snapshot().events.filter(event => event.type === "removed").length, 1);

const missingDuringRestart = await boot({
  stored: parkedStorage, firstInventory: () => Promise.reject(new Error("test unavailable")), expectedActive: 0,
});
assert.equal(missingDuringRestart.observer.snapshot().closed.length, 0);
missingDuringRestart.setInventory(() => Promise.resolve([]));
assert.equal((await missingDuringRestart.observer.report(true)).closed.length, 1);


const removedDuringRead = await boot();
let returnStaleWindows;
removedDuringRead.setNow(2000);
removedDuringRead.setInventory(() => new Promise(resolve => { returnStaleWindows = resolve; }));
const latePhysicalReport = removedDuringRead.observer.report(true);
await new Promise(resolve => setImmediate(resolve));
removedDuringRead.remove();
const unaffected = { id: windowId + 1, tabs: [{ id: tabId + 1, url: "https://chatgpt.com/", status: "complete" }] };
returnStaleWindows([...live, unaffected]);
const afterPhysicalRemoval = await latePhysicalReport;
assert.deepEqual([...afterPhysicalRemoval.active].map(row => row.window_id), [unaffected.id],
  "a stale listing must not resurrect the removed window or discard an independent window");
assert.equal(afterPhysicalRemoval.standby_count, 0);
assert.equal(afterPhysicalRemoval.closed.length, 1, "the real Chrome removal stays in history");
assert.equal(afterPhysicalRemoval.events.filter(event => event.type === "created" && event.window_id === windowId).length, 1);

const olderEmpty = await boot();
let releaseOlderEmpty;
olderEmpty.setNow(2100);
olderEmpty.setInventory(() => new Promise(resolve => { releaseOlderEmpty = resolve; }));
const olderReport = olderEmpty.observer.report(true);
await new Promise(resolve => setImmediate(resolve));
olderEmpty.setNow(2200);
olderEmpty.setInventory(() => Promise.resolve(live));
await olderEmpty.observer.reconcile();
releaseOlderEmpty([]);
const afterOlderEmpty = await olderReport;
assert.equal(afterOlderEmpty.active.length, 1, "an older valid listing cannot overwrite a newer successful inventory");
assert.equal(afterOlderEmpty.closed.length, 0);
assert.equal(afterOlderEmpty.inventory_verified_at_ms, 2200);
// A progress event caches a request's assignment. It must never make
// an earlier unrelated route eligible when completion arrives.
const terminalRouting = await boot();
const trackedKey = "target-conversation";
const otherKey = "other::request::other-request";
const trackedRoute = { window_id: windowId, tab_id: tabId, inflight_request_id: "target-request" };
const otherRoute = { window_id: unaffected.id, tab_id: tabId + 1, inflight_request_id: "other-request" };
terminalRouting.context.__CHAT2API_CONVERSATION_ROUTING_V1__ = {
  routes: { [otherKey]: otherRoute, [trackedKey]: trackedRoute },
};
terminalRouting.setInventory(() => Promise.resolve([...live, unaffected]));
await terminalRouting.observer.reconcile();
const runtimeEvent = (type, request_id = "target-request") =>
  terminalRouting.onMessage({ type: "chat2api.event", event: { type, request_id } });
const rowFor = id => terminalRouting.observer.snapshot().active.find(row => row.window_id === id);
runtimeEvent("chat.delta");
delete trackedRoute.inflight_request_id;
runtimeEvent("chat.completed");
assert.equal(rowFor(unaffected.id).status, "in_use", "completion cannot change a different in-flight window");
assert.equal(rowFor(unaffected.id).request_id, "other-request");
assert.equal(rowFor(windowId).last_terminal_request_id, "target-request");
assert.equal(rowFor(windowId).status, "leased");

const switched = await boot();
const sharedRoute = { window_id: windowId, tab_id: tabId, inflight_request_id: "former" };
switched.context.__CHAT2API_CONVERSATION_ROUTING_V1__ = { routes: { "shared::request::former": sharedRoute } };
const switchedEvent = request_id => switched.onMessage({
  type: "chat2api.event", event: { type: request_id === "former" ? "chat.completed" : "chat.delta", request_id },
});
switched.onMessage({ type: "chat2api.event", event: { type: "chat.delta", request_id: "former" } });
sharedRoute.inflight_request_id = "current";
switchedEvent("current");
switchedEvent("former");
assert.equal(switched.observer.snapshot().active[0].request_id, "current",
  "late completion cannot overwrite the newer owner of the same live route");
assert.equal(switched.observer.snapshot().active[0].status, "in_use");


const afterRemoval = await boot();
const residualRoute = { window_id: windowId, tab_id: tabId, inflight_request_id: "removed-request" };
afterRemoval.context.__CHAT2API_CONVERSATION_ROUTING_V1__ = { routes: { residual: residualRoute } };
afterRemoval.onMessage({ type: "chat2api.event", event: { type: "chat.delta", request_id: "removed-request" } });
afterRemoval.setInventory(() => Promise.reject(new Error("inventory unavailable")));
afterRemoval.setNow(2000);
afterRemoval.remove();
const closed = afterRemoval.observer.snapshot().closed[0];
afterRemoval.setNow(2100);
for (const type of ["chat.delta", "chat.completed"]) {
  afterRemoval.onMessage({ type: "chat2api.event", event: { type, request_id: "removed-request" } });
  const snapshot = await afterRemoval.refresh();
  const published = afterRemoval.sent.at(-2).metadata.window_manager_v88;
  assert.equal(published.active.length, 0, "a residual route event cannot recreate a removed window");
  assert.equal(published.closed.length, 1);
  assert.equal(published.closed[0].closed_at_ms, closed.closed_at_ms);
  assert.equal(published.closed[0].close_reason, "unexpected-window-removal-during-active-request");
}
delete afterRemoval.context.__CHAT2API_CONVERSATION_ROUTING_V1__.routes.residual;
afterRemoval.setInventory(() => Promise.resolve([{ id: windowId, tabs: [{ id: tabId + 1, url: "https://chatgpt.com/", status: "complete" }] }]));
await afterRemoval.observer.reconcile();
assert.equal(afterRemoval.observer.snapshot().active[0].tab_id, tabId + 1,
  "new Chrome inventory remains authoritative even if a window identifier reappears");

console.log("Window observer inventory VM contract passed");
