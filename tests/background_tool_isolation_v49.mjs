import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync(
  new URL("../chrome_extension/background_tool_isolation_v49.js", import.meta.url),
  "utf8",
);

function harness() {
  const handled = [];
  const diagnostics = [];
  const context = {
    handleServerMessage: async message => { handled.push(message); },
    trySendSocket: async message => { diagnostics.push(message); },
  };
  vm.createContext(context);
  vm.runInContext(source, context, {filename:"background_tool_isolation_v49.js"});
  return {context,handled,diagnostics};
}

test("Web Chat planner can select only explicitly listed server-side read-only tools", async () => {
  const h = harness();
  const prompt = [
    "[User]",
    "@github 读取我已连接的仓库",
    "[System]",
    "[chat2api Web Chat plugin-planner system instruction]",
    "chat2api read-only tool allowlist (JSON schemas). 可用工具定义：github.list_user_repositories",
    "只输出 JSON tool_calls。",
  ].join("\n");
  await h.context.handleServerMessage({type:"chat.request",request_id:"req-planner",prompt});
  assert.equal(h.handled.length,1);
  const isolated = h.handled[0];
  assert.match(isolated.prompt,/must not call ChatGPT-native GitHub/i);
  assert.match(isolated.prompt,/explicitly contains the chat2api planner system instruction/i);
  assert.match(isolated.prompt,/allowlisted read-only tool names plus JSON schemas/i);
  assert.equal(isolated.options.chat2api_tool_isolation.external_account_tools_policy,"deny");
  assert.equal(isolated.options.chat2api_tool_isolation.native_github_tool_policy,"deny");
  assert.equal(h.diagnostics[0].diagnostics.external_account_tools_policy,"deny");
});

test("ordinary requests still treat plugin mentions as text and cannot use native account tools", async () => {
  const h = harness();
  await h.context.handleServerMessage({
    type:"chat.request",request_id:"req-ordinary",prompt:"[User]\n@github list my repositories",
  });
  const isolated = h.handled[0];
  assert.match(isolated.prompt,/if no explicit planner instruction and tool allowlist are present/i);
  assert.match(isolated.prompt,/This is not permission to call native Worker\/ChatGPT tools or access any account directly/i);
});
