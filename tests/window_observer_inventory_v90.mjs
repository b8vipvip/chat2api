import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../chrome_extension/background_window_observer_v90.js", import.meta.url), "utf8");
const windowId = 17;
const tabId = 51;
const storageKey = "chat2apiWindowObserverV90";
const live = [{ id: windowId, tabs: [{ id: tabId, url: "https://chatgpt.com/", status: "complete" }] }];

async function boot({ stored = undefined, firstInventory = () => Promise.resolve(live) } = {}) {
  let inventory = firstInventory;
  let removed;
  const writes = [];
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
    runtime: { onMessage: { addListener() {} } },
  };
  const context = vm.createContext({
    chrome, URL,
    __CHAT2API_PERSISTENT_WINDOW_POOL_V132__: { version: 132, runtimeReadyTabs: new Map([[tabId, true]]) },
    // Background timers are irrelevant to these explicit inventory and Chrome event steps.
    setTimeout: () => 1, clearTimeout() {},
  });
  vm.runInContext(source, context, { filename: "background_window_observer_v90.js" });
  // Let the startup inventory report finish before mutating the mock.
  await new Promise(resolve => setImmediate(resolve));
  const observer = context.chat2apiWindowObserverV90;
  assert.equal(observer.snapshot().active[0].status, "ready");
  assert.equal(observer.snapshot().closed.length, 0);
  return { observer, writes, setInventory: next => { inventory = next; }, remove: () => removed(windowId) };
}

for (const [label, incomplete] of [
  ["rejected", () => Promise.reject(new Error("synthetic inventory unavailable"))],
  ["null", () => Promise.resolve(null)],
  ["missing tabs", () => Promise.resolve([{ id: windowId }])],
]) {
  const { observer, writes, setInventory, remove } = await boot();
  const writesBefore = writes.length;
  const ready = observer.snapshot().active[0];
  setInventory(incomplete);
  const failedRefresh = await observer.report(true);
  assert.equal(failedRefresh.active[0]?.window_id, windowId, label + " must not close tracked window");
  assert.equal(failedRefresh.active[0].last_seen_at_ms, ready.last_seen_at_ms, label + " must not claim a fresh sighting");
  assert.equal(failedRefresh.closed.length, 0, label);
  assert.equal(writes.length, writesBefore, label + " must not persist an inferred close");
  setInventory(() => Promise.resolve(live));
  const refreshed = await observer.report(true);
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
assert.equal(restarted.observer.snapshot().active[0].window_id, windowId);
assert.equal(restarted.writes.length, 0, "failed startup inventory must not overwrite persisted observations");
restarted.setInventory(() => Promise.resolve(live));
assert.equal((await restarted.observer.report(true)).active[0].window_no, persisted.active[0].window_no);

const { observer, setInventory } = await boot();
setInventory(() => Promise.resolve([]));
const empty = await observer.report(true);
assert.equal(empty.active.length, 0);
assert.equal(empty.closed[0].close_reason, "window-missing-after-service-worker-restart");
console.log("Window observer inventory VM contract passed");
