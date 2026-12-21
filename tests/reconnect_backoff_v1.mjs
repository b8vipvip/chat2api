import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../chrome_extension/background_reconnect_backoff_v1.js", import.meta.url), "utf8");
let nextTimer = 0;
const timers = new Map();
const sandbox = {
  console, Promise, Math: Object.create(Math),
  setTimeout(fn, delay) { const id = ++nextTimer; timers.set(id, { fn, delay }); return id; },
  clearTimeout(id) { timers.delete(id); },
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(`
  let socket = null;
  let calls = 0;
  let lastState = "";
  function socketReady() { return Boolean(socket && socket.readyState === 1); }
  async function connectSocket() { calls += 1; }
  function scheduleReconnect() {}
  async function updateState(value) { lastState = value; }
  globalThis.h = { get calls(){return calls;}, get lastState(){return lastState;},
    setSocket(value){socket=value;} };
`, sandbox);
vm.runInContext(source, sandbox);

vm.runInContext("scheduleReconnect(); scheduleReconnect(); scheduleReconnect();", sandbox);
const state = sandbox.__CHAT2API_RECONNECT_BACKOFF_V1__;
assert.equal(state.scheduled, 1, "concurrent close/error paths must share one retry timer");
assert.equal(state.joined, 2);
assert.ok(state.lastDelayMs >= 1600 && state.lastDelayMs <= 2400, "first retry uses bounded jitter around 2 seconds");

await vm.runInContext('updateState("connected")', sandbox);
assert.equal(timers.size, 0, "successful connection cancels pending retry");
assert.equal(state.attempt, 0, "successful connection resets backoff");

vm.runInContext("scheduleReconnect()", sandbox);
assert.equal(state.scheduled, 2, "a later disconnect may schedule a new retry");
const [id, timer] = [...timers.entries()][0];
timers.delete(id);
timer.fn();
await Promise.resolve();
assert.equal(sandbox.h.calls, 1, "retry invokes the existing single-flight connect entrypoint");

console.log("reconnect_backoff_v1 VM contract passed");
