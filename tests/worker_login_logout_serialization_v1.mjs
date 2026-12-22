import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../chrome_extension/background_login_autofill_v154.js", import.meta.url), "utf8");
const messages = [];
let releaseDetect;
let detectCalls = 0;
let openCalls = 0;
let executeCalls = 0;

const sandbox = {
  console,
  URL,
  Date,
  Promise,
  setTimeout,
  clearTimeout,
  trySendSocket: async message => { messages.push(message); return true; },
  sendExtensionStatus: async () => true,
  handleServerMessage: async () => {},
  chrome: {
    tabs: { get: async () => ({ url: "https://chatgpt.com/" }) },
    scripting: { executeScript: async () => { executeCalls += 1; return [{ result: { phase: "password_submitted" } }]; } },
  },
};
sandbox.globalThis = sandbox;
sandbox.__CHAT2API_LOGIN_READINESS_V27__ = {
  openAutomaticLoginWindow: async () => ({ tab_id: ++openCalls }),
  detect: async () => {
    detectCalls += 1;
    if (detectCalls === 1) return new Promise(resolve => { releaseDetect = resolve; });
    return { state: "login_required" };
  },
};
vm.createContext(sandbox);
vm.runInContext(source, sandbox);

const attempt = "login_attempt_123";
await sandbox.handleServerMessage({
  type: "worker.login.start.v154",
  attempt_id: attempt,
  started_at_ms: Date.now(),
  username: "user@example.com",
  password: "must-not-be-submitted-after-cancel",
});

for (let i = 0; i < 20 && !releaseDetect; i += 1) await Promise.resolve();
assert.equal(typeof releaseDetect, "function", "login must be waiting in its async readiness probe");

await sandbox.handleServerMessage({
  type: "worker.login.logout.v157",
  attempt_id: "logout_attempt_456",
  worker_id: "worker-1",
  started_at_ms: Date.now(),
});
assert.equal(sandbox.__CHAT2API_WORKER_AUTO_LOGIN_V154__.cancelled, true,
  "logout must cancel the active login before waiting for its task");

releaseDetect({ state: "unknown" });
for (let i = 0; i < 100; i += 1) {
  await new Promise(resolve => setTimeout(resolve, 0));
  if (messages.some(item => item.metadata?.worker_login_recovery_state === "logged_out")) break;
}

assert.equal(openCalls, 2, "logout window must open only after the previous login task settles");
assert.equal(executeCalls, 0, "cancelled login must not inject credentials after its pending probe resolves");
assert.ok(messages.some(item => item.metadata?.worker_login_recovery_state === "logged_out"),
  "logout must finish only after a fresh login_required observation");
assert.equal(sandbox.__CHAT2API_WORKER_AUTO_LOGIN_V154__.active, null);
console.log("worker login/logout serialization VM contract passed");


// Script injection failures must terminate the matching login attempt with a
// diagnosable failure instead of being converted into an endless page wait.
const failureMessages = [];
const failureSandbox = {
  console, URL, Date, Promise, setTimeout, clearTimeout,
  trySendSocket: async message => { failureMessages.push(message); return true; },
  sendExtensionStatus: async () => true,
  handleServerMessage: async () => {},
  chrome: {
    tabs: { get: async () => ({ url: "https://chatgpt.com/" }) },
    scripting: { executeScript: async () => { throw new Error("injection-denied"); } },
  },
};
failureSandbox.globalThis = failureSandbox;
failureSandbox.__CHAT2API_LOGIN_READINESS_V27__ = {
  openAutomaticLoginWindow: async () => ({ tab_id: 99 }),
  detect: async () => ({ state: "login_required", checked_at_ms: Date.now() }),
};
vm.createContext(failureSandbox);
vm.runInContext(source, failureSandbox);
await failureSandbox.handleServerMessage({
  type: "worker.login.start.v154",
  attempt_id: "login_failure_123",
  started_at_ms: Date.now(),
  username: "user@example.com",
  password: "test-only-secret",
});
for (let i = 0; i < 100; i += 1) {
  await new Promise(resolve => setTimeout(resolve, 0));
  if (failureMessages.some(item => item.metadata?.worker_login_recovery_state === "failed")) break;
}
const injectionFailure = failureMessages.find(item => item.metadata?.worker_login_recovery_state === "failed");
assert.ok(injectionFailure, "injection exception must be reported as failed");
assert.match(injectionFailure.metadata.worker_login_progress, /自动化脚本/);
assert.doesNotMatch(JSON.stringify(failureMessages), /test-only-secret/);
console.log("worker login injection failure contract passed");


// Logout script injection failures must be explicit terminal failures too.
const logoutFailureMessages = [];
const logoutFailureSandbox = {
  console, URL, Date, Promise, setTimeout, clearTimeout,
  trySendSocket: async message => { logoutFailureMessages.push(message); return true; },
  sendExtensionStatus: async () => true,
  handleServerMessage: async () => {},
  chrome: {
    tabs: { get: async () => ({ url: "https://chatgpt.com/" }) },
    scripting: { executeScript: async () => { throw new Error("logout-injection-denied"); } },
  },
};
logoutFailureSandbox.globalThis = logoutFailureSandbox;
logoutFailureSandbox.__CHAT2API_LOGIN_READINESS_V27__ = {
  openAutomaticLoginWindow: async () => ({ tab_id: 101 }),
  detect: async () => ({ state: "ready", composer_ready: true, checked_at_ms: Date.now() }),
};
vm.createContext(logoutFailureSandbox);
vm.runInContext(source, logoutFailureSandbox);
await logoutFailureSandbox.handleServerMessage({
  type: "worker.login.logout.v157",
  attempt_id: "logout_failure_789",
  worker_id: "worker-1",
  started_at_ms: Date.now(),
});
for (let i = 0; i < 100; i += 1) {
  await new Promise(resolve => setTimeout(resolve, 0));
  if (logoutFailureMessages.some(item => item.metadata?.worker_login_recovery_state === "logout_failed")) break;
}
const logoutInjectionFailure = logoutFailureMessages.find(item => item.metadata?.worker_login_recovery_state === "logout_failed");
assert.ok(logoutInjectionFailure, "logout injection exception must be reported as logout_failed");
assert.match(logoutInjectionFailure.metadata.worker_login_progress, /退出脚本/);
console.log("worker logout injection failure contract passed");
