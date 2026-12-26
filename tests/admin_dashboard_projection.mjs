import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const source = readFileSync("app/admin.py", "utf8");
const start = source.indexOf("const INITIAL_VIEW");
const end = source.indexOf("// Preserve the operator selection");
assert.ok(start >= 0 && end > start);
const elements = {};
const requests = [];
const handlers = {};
const get = id => elements[id] ??= {
  classList: {toggle() {}, add() {}, remove() {}},
  innerHTML: "",
  textContent: "",
};
const ui = vm.runInNewContext(source.slice(start, end) + "\n({show,loadOverview})", {
  window: {addEventListener: (name, callback) => { handlers[name] = callback; }},
  document: {getElementById: get, querySelectorAll: () => []},
  sessionStorage: {getItem: () => "fixture"},
  location: {hash: ""},
  fillModels() {},
  fetch: (url, options) => new Promise((resolve, reject) => requests.push({url, options, resolve, reject})),
});
ui.show("overview");
assert.equal(requests[0].url, "/api/admin/overview?view=dashboard");
assert.equal(requests[0].options.headers.Authorization, "Bearer fixture");
assert.match(get("status").textContent, /正在加载/);
const refresh = ui.loadOverview();
requests[1].resolve({ok: true, text: async () => JSON.stringify({
  version: "2", clients: [{name: "Fixture"}], recent_requests: [{status: "completed"}],
})});
await refresh;
requests[0].resolve({ok: true, text: async () => JSON.stringify({version: "1"})});
await new Promise(resolve => setImmediate(resolve));
assert.match(get("status").textContent, /v2/);
assert.match(get("extBody").innerHTML, /Fixture/);
assert.match(get("recentBody").innerHTML, /completed/);
const fail = ui.loadOverview();
requests[2].reject(Error("offline"));
await fail;
assert.match(get("status").textContent, /显示上次数据/);
assert.match(get("extBody").innerHTML, /Fixture/);

const pending = ui.loadOverview();
handlers["chat2api-admin-session-changed"]({
  detail: {authenticated: true, username: "other", role: "super_admin"},
});
requests[3].resolve({ok: true, text: async () => JSON.stringify({version: "old"})});
assert.equal(await pending, undefined);
assert.doesNotMatch(get("status").textContent, /vold/);
assert.equal(get("extBody").textContent, "");
