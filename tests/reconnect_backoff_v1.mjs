import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../chrome_extension/background_reconnect_backoff_v1.js", import.meta.url), "utf8");
let now = 0;
let nextTimer = 0;
const timers = new Map();
const sandbox = {
  performance: { now: () => now }, console, Promise, Math: Object.create(Math),
  setTimeout(fn, delay) { const id = ++nextTimer; timers.set(id, { fn, delay }); return id; },
  clearTimeout(id) { timers.delete(id); },
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(`
  let socket = null;
  let reconnectTimer = null;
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

const run = code => vm.runInContext(code, sandbox);
sandbox.Math.random = () => 0.999999;
for (let i = 0; i < 50; ++i) {
  const [id, timer] = [...timers.entries()][0];
  assert.equal(timers.size, 1);
  assert.ok(timer.delay <= 30000);
  if (i > 0) assert.ok(timer.delay >= Math.min(30000, 2000 * 2 ** i) * 0.8);
  await run("connectSocket()"); // keepalive / startup / popup cannot skip the timer
  assert.equal(sandbox.h.calls, i);
  timers.delete(id);
  timer.fn();
  assert.equal(sandbox.h.calls, i + 1);
  const connection = { readyState: 1 };
  sandbox.h.setSocket(connection);
  state.opened(connection);
  await run('updateState("connected")');
  now += 100;
  state.closed(connection);
  sandbox.h.setSocket(null);
  run("scheduleReconnect()");
}
assert.equal(state.attempt, 5);
const stale = [...timers.values()][0];
await run("connectSocket({newIdentity:true})");
assert.equal(timers.size, 0);
stale.fn();
assert.equal(sandbox.h.calls, 51, "cancelled callback cannot create another socket");
run("scheduleReconnect()");
const healthy = {readyState: 1};
sandbox.h.setSocket(healthy);
state.opened(healthy);
assert.equal(timers.size, 0);
now += 30001;
state.closed(healthy);
assert.equal(state.attempt, 0);

const hardening = readFileSync(new URL("../chrome_extension/background_hardening.js", import.meta.url), "utf8");
vm.runInContext(hardening, sandbox);
sandbox.h.setSocket(null);
let cleared = 0;
sandbox.chrome = {storage: {local: {set() {cleared++;}}}};
sandbox.config = async () => ({clientId:"a", clientToken:"new"});
await sandbox.recoverRejectedToken({clientId:"a", clientToken:"old"});
assert.equal(cleared, 0);
await sandbox.recoverRejectedToken(await sandbox.config());
assert.equal(cleared, 1);
console.log("reconnect_backoff_v1 VM contract passed");
