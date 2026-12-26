import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync("app/chat_client_v1.js", "utf8");
const contextRowsStart = source.indexOf("  function pluginContextRows(");
const contextRowsEnd = source.indexOf("\n  function selectedPluginToolDefinitions(", contextRowsStart);
assert.ok(contextRowsStart >= 0 && contextRowsEnd > contextRowsStart,
  "GitHub tool result context shaping must be available to the isolated planner harness");
const contextRowsSource = source.slice(contextRowsStart, contextRowsEnd);
const start = source.indexOf("  function selectedPluginToolDefinitions(explicitProviders = []) {");
const end = source.indexOf("  function renderPluginCatalog() {", start);
assert.ok(start >= 0 && end > start, "plugin tool loop source anchors must exist");
const toolNameStart = source.indexOf("  function githubToolNameFromEvent(value) {");
const toolNameEnd = source.indexOf("\n  function githubPreviewNode(", toolNameStart);
assert.ok(toolNameStart >= 0 && toolNameEnd > toolNameStart,
  "GitHub tool event name normalization must be available to the isolated planner harness");
const activityStart = source.indexOf("  function visibleToolActivityEvents(message) {");
const activityEnd = source.indexOf("\n  function renderToolActivity(", activityStart);
assert.ok(activityStart >= 0 && activityEnd > activityStart,
  "completed GitHub tool activity visibility filter must be available");
const activitySource = source.slice(activityStart, activityEnd);
const helperSource = contextRowsSource + "\n" + source.slice(start, end) + "\n" + source.slice(toolNameStart, toolNameEnd)
  + "\n" + activitySource;
const callToolStart = source.indexOf("  async function callPluginTool(");
const callToolEnd = source.indexOf("\n\n  function pluginContextRows(", callToolStart);
assert.ok(callToolStart >= 0 && callToolEnd > callToolStart,
  "durable plugin retry source anchors must exist");
const callToolSource = source.slice(callToolStart, callToolEnd);
const selectionStart = source.indexOf("  function pluginSelectionStorageKey() {");
const selectionEnd = source.indexOf("  function setPluginSelected(providerId, checked) {", selectionStart);
assert.ok(selectionStart >= 0 && selectionEnd > selectionStart, "plugin preference source anchors must exist");
const selectionSource = source.slice(selectionStart, selectionEnd);

function makeHarness({selectedPlugins = ["github"], catalog = null, planner = [], toolHandler = null} = {}) {
  let nextId = 0;
  let nextRequest = 0;
  const calls = [];
  const requests = [];
  const state = {
    selectedPlugins,
    pluginCatalog:catalog || [
      {id:"github",name:"GitHub",enabled:true,configured:true,connected:true},
      {id:"gmail",name:"Gmail",enabled:true,configured:true,connected:true},
    ],
    activeRequestRecord:null,
    abortController:null,
    selectedModel:"gpt-6",
    user:{user_id:"test-user-1"},
    conversations:[],activeConversationId:"conversation-1",
  };
  const storage = new Map();
  const ui = new Map();
  const context = {
    state,
    localStorage:{getItem(key){return storage.has(key) ? storage.get(key) : null;},setItem(key,value){storage.set(key,String(value));}},
    $(id){
      if (id==="pluginPickerButton" || id==="composerToolsMenu") return null;
      if(!ui.has(id)) ui.set(id,{textContent:"",title:"",disabled:false,setAttribute(){},classList:{toggle(){},contains(){return true;}}});
      return ui.get(id);
    },
    updatePluginMentionMenu(){},
    saveHistory(){},
    renderAll(){},
    renderMessages(){},
    renderPluginCatalog(){},
    persistPluginSelection(){},
    updatePluginPickerButton(){},
    loadPluginCatalog:async () => {},
    setConnection(){},
    recordClientDiagnostic(){},
    id:() => "call-" + (++nextId),
    normalizeToolReferences(value) { return Array.isArray(value) ? value.slice(0,8) : []; },
    pluginContextRows(provider, toolName, rows) {
      if (provider === "gmail") {
        return rows.slice(0,3).map(row => ({
          message_id:String(row.id || row.message_id || ""),
          thread_id:String(row.thread_id || ""),
          subject:String(row.subject || ""),
          from:String(row.from || ""),
          date:String(row.date || ""),
          snippet:String(row.snippet || ""),
          body_text:String(row.body_text || "").slice(0,5000),
        }));
      }
      if (provider === "github" && toolName === "get_pull_request_files") return rows.slice(0,30);
      if (provider === "github" && toolName === "list_user_repositories") return rows.slice(0,50);
      if (provider === "github" && toolName === "analyze_user_repositories") return rows.slice(0,10);
      return rows.slice(0,10);
    },
    callPluginTool:async (...args) => {
      calls.push(args);
      return toolHandler ? toolHandler(...args) : {data:[]};
    },
    fetch:async (url, options) => {
      assert.equal(url, "/api/user/chat/completions");
      const body = JSON.parse(options.body);
      requests.push(body);
      assert.equal(body.stream, false);
      assert.ok(body.messages.some(row =>
        row.role === "system" && String(row.content).includes("可用工具定义")
      ));
      const next = planner.shift();
      assert.ok(next !== undefined, "unexpected extra planner request");
      return {ok:true,status:200,json:async() => ({
        choices:[{message:{content:next}}],
      })};
    },
  };
  const api = vm.runInNewContext(
    "(() => { " + helperSource + "\nreturn {" +
      "pluginContextRows,selectedPluginToolDefinitions,parsePluginToolPlan,validatePluginToolArguments," +
      "executePluginToolCall,runAutonomousPluginToolLoop,buildPluginPlannerPrompt,visibleToolActivityEvents}; })()",
    context,
  );
  const selectionApi = vm.runInNewContext(
    "(() => { " + selectionSource + "\nreturn {" +
      "pluginAutoUseStorageKey,restorePluginSelection,normalizePluginMention,pluginMentionAliases,resolvePluginMentions,isGithubAccountRepositoryRequest,isGithubWriteTaskRequest,resolveAutomaticPluginProviders}; })()",
    context,
  );
  return {
    api,selectionApi,state,calls,requests,storage,
    assistant:{id:"assistant-1",requestId:"req-visible",pending:true,toolEvents:[],lastEventId:0},
    recoveryApi:{createRequestId:() => "req-plan-" + (++nextRequest)},
  };
}


test("durable GitHub tool retries keep polling beyond three pending result waits", async () => {
  let attempts = 0;
  const diagnostics = [];
  const controller = new AbortController();
  const state = {
    user:{user_id:"test-user-1"},
    abortController:controller,
    pluginPlanningLease:{durableToolHeaders:() => ({
      "X-Chat2API-Plugin-Conversation":"conversation-1",
      "X-Chat2API-Plugin-Message":"assistant-1",
      "X-Chat2API-Plugin-Holder":"holder-1",
      "X-Chat2API-Plugin-Round":"2",
    })},
  };
  const context = {
    state,
    AbortController,
    window:{setTimeout,clearTimeout},
    recordClientDiagnostic:(...args) => diagnostics.push(args),
    apiJson:async (path,options) => {
      attempts += 1;
      assert.equal(path,"/api/user/plugins/github/tools/search_repositories");
      assert.equal(options.method,"POST");
      assert.equal(options.headers["X-Chat2API-Plugin-Holder"],"holder-1");
      if (attempts <= 5) {
        const error = new Error("插件查询仍在执行，稍后重试将复用同一结果");
        error.status = 503;
        error.retryAfter = "0";
        throw error;
      }
      return {data:[{full_name:"acme/project",url:"https://github.com/acme/project"}]};
    },
  };
  const api = vm.runInNewContext(
    "(() => { " + callToolSource + "\nreturn {callPluginTool}; })()",
    context,
  );
  const result = await api.callPluginTool("github","search_repositories",{query:"chat2api"});
  assert.equal(attempts,6);
  assert.equal(result.data[0].full_name,"acme/project");
  assert.equal(diagnostics.filter(row=>row[0]==="plugin.tool.retry").length,5);
});


test("durable GitHub retries honor Retry-After beyond 30 seconds within a bounded lease budget", async () => {
  let attempts = 0;
  const waits = [];
  const diagnostics = [];
  const controller = new AbortController();
  const state = {
    user:{user_id:"test-user-1"},
    abortController:controller,
    pluginPlanningLease:{durableToolHeaders:() => ({
      "X-Chat2API-Plugin-Conversation":"conversation-1",
      "X-Chat2API-Plugin-Message":"assistant-1",
      "X-Chat2API-Plugin-Holder":"holder-1",
      "X-Chat2API-Plugin-Round":"2",
    })},
  };
  let timerId = 0;
  const context = {
    state,
    AbortController,
    window:{
      setTimeout(callback, delay) {
        const id = ++timerId;
        if (delay !== 35000) {
          waits.push(delay);
          callback();
        }
        return id;
      },
      clearTimeout() {},
    },
    recordClientDiagnostic:(...args) => diagnostics.push(args),
    apiJson:async (path, options) => {
      attempts += 1;
      assert.equal(path,"/api/user/plugins/github/tools/search_repositories");
      assert.equal(options.method,"POST");
      assert.equal(options.headers["X-Chat2API-Plugin-Holder"],"holder-1");
      if (attempts === 1) {
        const error = new Error("GitHub API 触发请求限流，请稍后重试");
        error.status = 429;
        error.retryAfter = "60";
        throw error;
      }
      return {data:[{full_name:"acme/project",url:"https://github.com/acme/project"}]};
    },
  };
  const api = vm.runInNewContext(
    "(() => { " + callToolSource + "\nreturn {callPluginTool}; })()",
    context,
  );
  const result = await api.callPluginTool("github","search_repositories",{query:"chat2api"});
  assert.equal(attempts,2);
  assert.deepEqual(waits,[60000]);
  assert.equal(result.data[0].full_name,"acme/project");
  assert.equal(diagnostics.find(row=>row[0]==="plugin.tool.retry")[1].retry_delay_ms,60000);
});


test("durable GitHub retries do not exceed the bounded Retry-After wait budget", async () => {
  let attempts = 0;
  const waits = [];
  const controller = new AbortController();
  const state = {
    user:{user_id:"test-user-1"},
    abortController:controller,
    pluginPlanningLease:{durableToolHeaders:() => ({
      "X-Chat2API-Plugin-Conversation":"conversation-1",
      "X-Chat2API-Plugin-Message":"assistant-1",
      "X-Chat2API-Plugin-Holder":"holder-1",
      "X-Chat2API-Plugin-Round":"2",
    })},
  };
  let timerId = 0;
  const context = {
    state,
    AbortController,
    window:{
      setTimeout(callback, delay) {
        const id = ++timerId;
        if (delay !== 35000) {
          waits.push(delay);
          callback();
        }
        return id;
      },
      clearTimeout() {},
    },
    recordClientDiagnostic() {},
    apiJson:async () => {
      attempts += 1;
      const error = new Error("GitHub API 触发请求限流，请稍后重试");
      error.status = 429;
      error.retryAfter = "180";
      throw error;
    },
  };
  const api = vm.runInNewContext(
    "(() => { " + callToolSource + "\nreturn {callPluginTool}; })()",
    context,
  );
  await assert.rejects(
    api.callPluginTool("github","search_repositories",{query:"chat2api"}),
    error => error.status === 429,
  );
  assert.equal(attempts,1);
  assert.deepEqual(waits,[]);
});


test("completed GitHub query cards stay internal while live progress remains visible", () => {
  const h = makeHarness({selectedPlugins:["github"]});
  const events = [
    {toolName:"github.list_user_repositories",status:"completed",resultPreview:"{}"},
    {toolName:"github.list_directory",status:"completed",resultPreview:"{}"},
    {toolName:"gmail.search_messages",status:"completed"},
  ];
  const finalEvents = h.api.visibleToolActivityEvents({pending:false,toolEvents:events});
  assert.deepEqual(
    JSON.parse(JSON.stringify(finalEvents.map(item => item.toolName))),
    ["gmail.search_messages"],
    "completed GitHub inventories and source cards must not be printed after the final answer",
  );
  assert.equal(h.api.visibleToolActivityEvents({pending:true,toolEvents:events}).length,3,
    "live tool progress can remain visible while the assistant is working");
  assert.equal(events.length,3,
    "filtering is presentation-only and must not delete persisted tool evidence");
});

test("connected plugins are not auto-enabled until the user opts in", () => {
  const h = makeHarness({selectedPlugins:[]});
  h.selectionApi.restorePluginSelection();
  assert.deepEqual(JSON.parse(JSON.stringify(h.state.selectedPlugins)),[]);
  assert.equal(h.storage.get("chat2api.webchat.plugins.test-user-1.auto-use-v2"),"1");
  assert.ok(source.includes('localStorage.setItem(pluginAutoUseStorageKey(), "1")'));
  assert.ok(source.includes('localStorage.getItem(autoUseKey) === "1"'));
});

test("legacy first-use auto-enabled plugins migrate to opt-out", () => {
  const h = makeHarness({selectedPlugins:["github"]});
  h.storage.set("chat2api.webchat.plugins.test-user-1",JSON.stringify(["github","gmail"]));
  h.storage.set("chat2api.webchat.plugins.test-user-1.auto-use-v1","1");
  h.selectionApi.restorePluginSelection();
  assert.deepEqual(JSON.parse(JSON.stringify(h.state.selectedPlugins)),[],
    "v1 cannot distinguish implicit first-use enablement from deliberate opt-in");
});

test("explicit v2 auto-use selection is restored", () => {
  const h = makeHarness({selectedPlugins:[]});
  h.storage.set("chat2api.webchat.plugins.test-user-1",JSON.stringify(["github"]));
  h.storage.set("chat2api.webchat.plugins.test-user-1.auto-use-v2","1");
  h.selectionApi.restorePluginSelection();
  assert.deepEqual(JSON.parse(JSON.stringify(h.state.selectedPlugins)),["github"]);
});

test("ordinary prompts without @ do not enter plugin planning by default", () => {
  const h = makeHarness({selectedPlugins:[]});
  h.selectionApi.restorePluginSelection();
  const mentions = h.selectionApi.resolvePluginMentions("请写一首四句诗");
  assert.deepEqual(JSON.parse(JSON.stringify(mentions)),{providers:[],unavailable:[]});
  assert.equal(h.api.selectedPluginToolDefinitions(mentions.providers).length,0);
  assert.ok(source.includes("const pluginPlanning = !resumeFrom && turnPluginProviders.length > 0;"));
});

test("opted-in auto-use providers only enter plugin planning for matching account tasks", () => {
  const h = makeHarness({selectedPlugins:["github","gmail"]});
  assert.deepEqual(
    JSON.parse(JSON.stringify(h.selectionApi.resolveAutomaticPluginProviders(
      "解释一个复杂的JS技术概念，并给出实际示例。"
    ))),
    [],
    "an ordinary JavaScript explanation must not enqueue GitHub or Gmail",
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(h.selectionApi.resolveAutomaticPluginProviders(
      "请检查我 GitHub 仓库最近失败的 Actions 工作流。"
    ))),
    ["github"],
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(h.selectionApi.resolveAutomaticPluginProviders(
      "帮我搜索收件箱里来自 Amazon 的发票邮件。"
    ))),
    ["gmail"],
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(h.selectionApi.resolveAutomaticPluginProviders(
      "请解释 GitHub 是什么，以及 GitHub Actions 的基本概念。"
    ))),
    [],
    "conceptual explanations are not connected-account operations",
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(h.selectionApi.resolveAutomaticPluginProviders(
      "GitHub Actions workflow failed"
    ))),
    [],
    "a terse workflow status without an account-scoped action must not trigger a plugin",
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(h.selectionApi.resolveAutomaticPluginProviders(
      "请检查我 GitHub 仓库最近失败的 Actions 工作流。"
    ))),
    ["github"],
    "an explicit account-scoped GitHub inspection remains actionable",
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(h.selectionApi.resolveAutomaticPluginProviders(
      "Fix PR #1047"
    ))),
    ["github"],
    "a concrete pull request plus an action is an explicit GitHub task",
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(h.selectionApi.resolveAutomaticPluginProviders(
      "workflow failed"
    ))),
    [],
    "generic workflow language must not access a connected GitHub account",
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(h.selectionApi.resolveAutomaticPluginProviders(
      "分析我的项目技术栈"
    ))),
    [],
    "a generic project discussion must not access the GitHub account",
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(h.selectionApi.resolveAutomaticPluginProviders(
      "分析我名下仓库的技术栈"
    ))),
    ["github"],
    "a direct request about the user's repositories is relevant",
  );
  assert.match(source,/resolveAutomaticPluginProviders\(clean\)/);
  assert.match(source,/const pluginPlanning = !resumeFrom && turnPluginProviders\.length > 0;/);
});

test("@GitHub and @Gmail resolve only connected authorized providers", () => {
  const h = makeHarness({selectedPlugins:[]});
  assert.deepEqual(JSON.parse(JSON.stringify(
    h.selectionApi.resolvePluginMentions("请用 @GitHub 检查仓库，再用 @Gmail 查找邮件")
  )),{providers:["github","gmail"],unavailable:[]});
  h.state.pluginCatalog[0].connected = false;
  assert.deepEqual(JSON.parse(JSON.stringify(
    h.selectionApi.resolvePluginMentions("请用 @GitHub 检查仓库")
  )),{providers:[],unavailable:["GitHub"]});
});

test("GitHub account repository information requests are recognized for automatic and explicit plugin use", () => {
  const h = makeHarness({selectedPlugins:["github"]});
  assert.equal(h.selectionApi.isGithubAccountRepositoryRequest("你能否读取我的仓库信息？"),true);
  assert.equal(h.selectionApi.isGithubAccountRepositoryRequest("读取用户已连接的仓库信息"),true);
  assert.equal(h.selectionApi.isGithubAccountRepositoryRequest("@github 列出仓库"),true);
  assert.equal(h.selectionApi.isGithubAccountRepositoryRequest("@github 你能否看到我的github仓库有几个项目？"),true);
  assert.equal(h.selectionApi.isGithubAccountRepositoryRequest("@GitHub 列出我账户所有仓库"),true);
  assert.equal(h.selectionApi.isGithubAccountRepositoryRequest("@github 我的github仓库名叫什么"),true);
  assert.equal(h.selectionApi.isGithubAccountRepositoryRequest("分析我名下仓库的技术栈和依赖"),true);
  assert.equal(h.selectionApi.isGithubAccountRepositoryRequest("列出 openai/repo 的仓库信息"),false);
  assert.match(source,/const extendedGithubToolBudget = turnPluginProviders\.includes\("github"\)/);
  assert.match(source,/toolEventLimit:36/);
});


test("explicit @mention adds a provider to the current tool surface without enabling it permanently", () => {
  const h = makeHarness({selectedPlugins:[]});
  const names = h.api.selectedPluginToolDefinitions(["gmail"]).map(item => item.name);
  assert.ok(names.includes("gmail.search_messages"));
  assert.ok(!names.some(name => name.startsWith("github.")));
  assert.deepEqual(JSON.parse(JSON.stringify(h.state.selectedPlugins)),[]);
});

test("only selected and connected plugins are exposed to the model", () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    catalog:[
      {id:"github",name:"GitHub",enabled:true,configured:true,connected:true},
      {id:"gmail",name:"Gmail",enabled:true,configured:true,connected:true},
    ],
  });
  const names = JSON.parse(JSON.stringify(
    h.api.selectedPluginToolDefinitions().map(item => item.name)
  ));
  assert.deepEqual(names,[
    "github.list_user_repositories","github.analyze_user_repositories","github.search_repositories","github.get_repository","github.list_issues",
    "github.get_issue","github.list_pull_requests","github.get_pull_request",
    "github.list_pull_request_linked_issues","github.get_pull_request_files","github.get_pull_request_file_patch","github.list_commits","github.compare_commits","github.search_code","github.get_file_contents","github.create_file","github.update_file","github.delete_file","github.create_branch","github.create_pull_request","github.update_pull_request","github.merge_pull_request",
    "github.list_issue_comments","github.list_pull_reviews","github.list_pull_review_comments","github.list_pull_comments","github.list_branches","github.get_commit","github.list_directory",
    "github.search_issues","github.list_releases","github.list_tags","github.list_workflow_runs","github.list_workflow_jobs","github.list_workflow_run_artifacts",
    "github.get_workflow_job_logs","github.get_workflow_step_logs",
    "github.list_pull_review_threads","github.list_pull_review_thread_comments",
  ]);
});


test("GitHub create pull request accepts a grounded fork head repository", () => {
  const h = makeHarness({selectedPlugins:["github"]});
  const definition = h.api.selectedPluginToolDefinitions().find(row => row.name === "github.create_pull_request");
  assert.ok(definition);
  assert.ok(definition.parameters.properties.head_repo);
  const args = h.api.validatePluginToolArguments(definition,{
    repository:"org/upstream",title:"Fork contribution",head:"feature/fix",
    head_repo:"octocat/upstream-fork",base:"main",body:"Changes from fork",
  });
  assert.deepEqual(JSON.parse(JSON.stringify(args)),{
    repository:"org/upstream",title:"Fork contribution",head:"feature/fix",
    head_repo:"octocat/upstream-fork",base:"main",body:"Changes from fork",draft:false,
  });
  assert.throws(() => h.api.validatePluginToolArguments(definition,{
    repository:"org/upstream",title:"Bad fork",head:"feature/fix",
    head_repo:"org/upstream",base:"main",
  }),/head_repo/);
});


test("GitHub write tool results preserve safe operation, SHA and readback metadata", () => {
  const h = makeHarness({selectedPlugins:["github"]});
  const sha = "b".repeat(40);
  const rows = h.api.pluginContextRows("github","create_file",[{
    operation:"created",repository:"acme/project",path:"src/hello.py",branch:"main",
    commit_sha:sha,content_sha:"a".repeat(40),url:"https://github.com/acme/project/blob/main/src/hello.py",
    readback_verified:true,content:"must not be forwarded",access_token:"must not be forwarded",
  }]);
  assert.deepEqual(JSON.parse(JSON.stringify(rows)),[{
    operation:"created",repository:"acme/project",path:"src/hello.py",branch:"main",
    base_ref:"",base_sha:"",commit_sha:sha,content_sha:"a".repeat(40),
    number:null,pull_number:null,title:"",state:"",draft:false,head:"",head_repo:"",base:"",
    merge_method:"",merge_commit_sha:"",message:"",
    url:"https://github.com/acme/project/blob/main/src/hello.py",readback_verified:true,
  }]);
  assert.ok(!JSON.stringify(rows).includes("must not be forwarded"));
});

test("GitHub file write result and verified Commit SHA reach the next planner round", async () => {
  const commitSha = "b".repeat(40);
  const h = makeHarness({
    selectedPlugins:["github"],
    planner:[
      JSON.stringify({tool_calls:[{
        name:"github.create_file",
        arguments:{
          repository:"acme/project",path:"src/hello.py",
          content:"print('hello')\\n",message:"Add hello script",
        },
      }]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      assert.equal(provider,"github");
      assert.equal(tool,"create_file");
      assert.equal(args.repository,"acme/project");
      return {data:[{
        operation:"created",repository:"acme/project",path:"src/hello.py",branch:"main",
        commit_sha:commitSha,content_sha:"a".repeat(40),
        url:"https://github.com/acme/project/blob/main/src/hello.py",
        readback_verified:true,
      }]};
    },
  });
  const messages=[{role:"user",content:"@GitHub 请在 acme/project 仓库创建 src/hello.py，写入示例脚本"}];
  const result=await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key-1",h.recoveryApi,"req-github-write-result",
  );
  assert.equal(result.toolCalls,1);
  const toolMessage=messages.find(item=>item.role==="tool");
  assert.ok(toolMessage);
  assert.match(toolMessage.content,/commit_sha/);
  assert.match(toolMessage.content,new RegExp(commitSha));
  assert.match(toolMessage.content,/readback_verified/);
  assert.match(h.assistant.toolEvents[0].output,/回读验证成功/);
  assert.match(h.assistant.toolEvents[0].output,new RegExp(commitSha));
});

test("plugin planner explicitly forbids Worker-native GitHub and connected apps", () => {
  const h = makeHarness({selectedPlugins:["github"]});
  const prompt = h.api.buildPluginPlannerPrompt(
    h.api.selectedPluginToolDefinitions(), 1, 0,
  );
  assert.ok(prompt.includes("Worker 当前 ChatGPT 页面显示原生 Apps、GitHub 或其他连接器"));
  assert.ok(prompt.includes("所有 GitHub/Gmail 访问必须且只能通过本轮明确列出的 chat2api 工具"));
  assert.ok(prompt.includes("可用工具定义"));
  assert.ok(prompt.includes("[chat2api Web Chat plugin-planner system instruction]"));
  assert.ok(prompt.includes("chat2api authorized read/write tool allowlist (JSON schemas)"));
  assert.ok(prompt.includes("@GitHub"));
  assert.ok(prompt.includes("github.list_user_repositories"));
  assert.ok(prompt.includes("仓库简称"));
  assert.ok(prompt.includes("不得猜测 owner"));
  assert.ok(prompt.includes("仓库信息"));
  assert.ok(prompt.includes("不得用 search_repositories 替代"));
  assert.ok(prompt.includes("不能要求用户每次手动选择"));
});

test("named GitHub repository overview gets durable pagination budget", () => {
  assert.ok(source.includes("githubRepositoryOverviewRequested"));
  assert.ok(source.includes("deepGithubInventoryRequested || githubRepositoryOverviewRequested"));
  assert.ok(source.includes("仓库简称"));
});

test("model autonomously chooses GitHub search, receives tool results, then stops", async () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    planner:[
      '{"tool_calls":[{"name":"github.search_repositories","arguments":{"query":"chat2api"}}]}',
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      assert.equal(provider,"github");
      assert.equal(tool,"search_repositories");
      assert.deepEqual(JSON.parse(JSON.stringify(args)),{query:"chat2api"});
      return {data:[{
        full_name:"b8vipvip/chat2api",
        description:"ChatGPT-compatible API bridge",
        url:"https://github.com/b8vipvip/chat2api",
        stars:123,
        language:"Python",
      }]};
    },
  });
  const messages = [{role:"user",content:"请检查 chat2api 仓库"}];
  const result = await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key-1",h.recoveryApi,"req-planner-1",
  );
  assert.equal(result.plannerRequests,2);
  assert.equal(result.toolCalls,1);
  assert.equal(h.calls.length,1);
  assert.equal(h.assistant.toolEvents[0].status,"completed");
  const toolMessage = messages.find(item => item.role === "tool");
  assert.ok(toolMessage);
  assert.match(toolMessage.content,/b8vipvip\/chat2api/);
  assert.equal(h.state.activeRequestRecord.request_id,"req-plan-1");
});




test("GitHub account inventory automatically reads the next 50-repository segment", async () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    planner:['{"tool_calls":[]}','{"tool_calls":[]}','{"tool_calls":[]}'],
    toolHandler:async (provider,tool,args) => {
      const page=args.page || 1;
      const first=page === 1 ? 1 : 51;
      const count=page === 1 ? 50 : 15;
      return {
        data:Array.from({length:count},(_,index)=>({
          full_name:"wikia2/repo-" + (first+index),private:false,
          url:"https://github.com/wikia2/repo-" + (first+index),
        })),
        summary:page > 1 ? {account_login:"wikia2",page_only:true,page,per_page:50} : {
          account_login:"wikia2",visible_count:65,total_count:65,public_count:65,private_count:0,
          private_access_available:true,count_complete:true,
        },
        pagination:{page,per_page:50,has_more:page===1,total_count:65},
      };
    },
  });
  const messages=[{role:"user",content:"@GitHub 列出我账户所有仓库清单"}];
  const result=await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key-1",h.recoveryApi,"req-inventory-pages",
  );
  assert.equal(result.toolCalls,2);
  assert.deepEqual(h.calls.map(call=>[call[1],JSON.parse(JSON.stringify(call[2]))]),[
    ["list_user_repositories",{}],
    ["list_user_repositories",{page:2}],
  ]);
  assert.match(messages.map(message=>message.content || "").join("\\n"),/repo-2/);
});


test("generic connected-account repository information questions trigger GitHub inventory automatically", async () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    planner:['{"tool_calls":[]}','{"tool_calls":[]}'],
    toolHandler:async (provider,tool,args) => {
      assert.equal(provider,"github");
      assert.equal(tool,"list_user_repositories");
      assert.deepEqual(JSON.parse(JSON.stringify(args)),{});
      return {
        data:[
          {full_name:"wikia2/chat2api",private:false,url:"https://github.com/wikia2/chat2api",language:"Python"},
          {full_name:"wikia2/qnbot",private:true,url:"https://github.com/wikia2/qnbot",language:"TypeScript"},
        ],
        summary:{
          account_login:"wikia2",visible_count:2,total_count:2,public_count:1,private_count:1,
          private_access_available:true,public_count_complete:true,private_count_complete:true,
          count_complete:true,pagination_complete:true,
        },
        pagination:{page:1,per_page:50,has_more:false,total_count:2},
      };
    },
  });
  const messages=[{role:"user",content:"你能否读取我的仓库信息？"}];
  const result=await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key-1",h.recoveryApi,"req-generic-repo-info",
  );
  assert.equal(result.toolCalls,1);
  assert.deepEqual(h.calls.map(call=>[call[1],JSON.parse(JSON.stringify(call[2]))]),[
    ["list_user_repositories",{}],
  ]);
  assert.match(messages.map(message=>message.content || "").join("\n"),/wikia2\/chat2api/);
});


test("GitHub project asset analysis automatically paginates inventory and analysis tools", async () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    planner:['{"tool_calls":[]}','{"tool_calls":[]}','{"tool_calls":[]}'],
    toolHandler:async (provider,tool,args) => {
      const page=args.page || 1;
      if (tool === "list_user_repositories") {
        return {
          data:[{full_name:"wikia2/project-" + page,private:false,url:"https://github.com/wikia2/project-" + page}],
          summary:page === 1 ? {
            account_login:"wikia2",visible_count:65,total_count:65,public_count:65,private_count:0,
            private_access_available:true,count_complete:true,
          } : {account_login:"wikia2",page_only:true,page,per_page:50},
          pagination:{page,per_page:50,has_more:page===1,total_count:65},
        };
      }
      assert.equal(tool,"analyze_user_repositories");
      return {
        data:[{
          repository:"wikia2/project-" + page,full_name:"wikia2/project-" + page,
          url:"https://github.com/wikia2/project-" + page,project_type:"Web 前端 / 全栈应用",
          technology_stack:["TypeScript","Next.js"],frameworks:["Next.js","React"],
          manifest:"package.json",dependencies:["next","react","qnbot"],
          internal_dependencies:["wikia2/qnbot"],shared_dependencies:["react"],
          readme_summary:"Project README evidence",analysis_confidence:"high",
        }],
        summary:{account_login:"wikia2",page,per_page:10,repositories_analyzed:1,
          analysis_scope:"根目录 README 和依赖清单"},
        pagination:{page,per_page:10,has_more:page===1},
      };
    },
  });
  const messages=[{role:"user",content:"@GitHub 分析我账户所有仓库的技术栈、项目类型、依赖和关联，生成资产清单"}];
  const result=await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key-1",h.recoveryApi,"req-asset-pages",
  );
  assert.equal(result.toolCalls,4);
  assert.deepEqual(h.calls.map(call=>[call[1],JSON.parse(JSON.stringify(call[2]))]),[
    ["list_user_repositories",{}],
    ["analyze_user_repositories",{}],
    ["list_user_repositories",{page:2}],
    ["analyze_user_repositories",{page:2}],
  ]);
});


test("connected-account repository wording triggers a direct GitHub inventory lookup", async () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    planner:['{"tool_calls":[]}','{"tool_calls":[]}'],
    toolHandler:async (provider,tool,args) => {
      assert.equal(provider,"github");
      assert.equal(tool,"list_user_repositories");
      assert.deepEqual(JSON.parse(JSON.stringify(args)),{});
      return {
        data:[{full_name:"wikia2/chat2api",private:false,url:"https://github.com/wikia2/chat2api"}],
        summary:{account_login:"wikia2",visible_count:1,total_count:1,public_count:1,private_count:0,private_access_available:true,count_complete:true},
        pagination:{page:1,per_page:50,has_more:false,total_count:1},
      };
    },
  });
  const messages=[{role:"user",content:"读取用户已连接的仓库信息"}];
  const result=await h.api.runAutonomousPluginToolLoop(messages,h.assistant,"key-1",h.recoveryApi,"req-connected-repo-wording");
  assert.equal(result.toolCalls,1);
  assert.equal(h.calls[0][1],"list_user_repositories");
  assert.match(messages.map(message=>message.content || "").join("\n"),/wikia2\/chat2api/);
});

test("authenticated GitHub account inventory is called directly and its Public/Private summary reaches the model", async () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    planner:[
      '{"tool_calls":[]}',
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      assert.equal(provider,"github");
      assert.equal(tool,"list_user_repositories");
      assert.deepEqual(JSON.parse(JSON.stringify(args)),{});
      return {
        data:[
          {full_name:"wikia2/public-one",private:false,url:"https://github.com/wikia2/public-one",language:"Python"},
          {full_name:"wikia2/private-one",private:true,url:"https://github.com/wikia2/private-one",language:"TypeScript"},
        ],
        summary:{
          account_login:"wikia2",visible_count:2,total_count:2,
          public_count:1,private_count:1,private_access_available:true,
          public_count_complete:true,private_count_complete:true,count_complete:true,
        },
      };
    },
  });
  const messages=[{role:"user",content:"@github 统计我账户的仓库数量和 Public/Private 分布"}];
  const result=await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key-1",h.recoveryApi,"req-inventory-1",
  );
  assert.equal(result.toolCalls,1);
  assert.equal(h.calls.length,1);
  const toolMessage=messages.find(item=>item.role==="tool");
  assert.ok(toolMessage);
  assert.match(toolMessage.content,/"total_count":2/);
  assert.match(toolMessage.content,/"private_count":1/);
  const preview=JSON.parse(h.assistant.toolEvents[0].resultPreview);
  assert.equal(preview.summary.public_count,1);
  assert.equal(preview.summary.private_count,1);
});




test("Gmail search IDs are carried into a second model-selected get_message call", async () => {
  const h = makeHarness({
    selectedPlugins:["gmail"],
    planner:[
      '{"tool_calls":[{"name":"gmail.search_messages","arguments":{"query":"from:billing subject:invoice"}}]}',
      '{"tool_calls":[{"name":"gmail.get_message","arguments":{"message_id":"msg-123"}}]}',
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      assert.equal(provider,"gmail");
      if (tool === "search_messages") {
        return {data:[{
          id:"msg-123",thread_id:"thread-1",subject:"Invoice 123",
          from:"billing@example.com",snippet:"Invoice attached",
        }]};
      }
      assert.equal(tool,"get_message");
      assert.deepEqual(JSON.parse(JSON.stringify(args)),{message_id:"msg-123"});
      return {data:[{
        id:"msg-123",subject:"Invoice 123",from:"billing@example.com",
        body_text:"The invoice total is $42.00.",
      }]};
    },
  });
  const messages = [{role:"user",content:"查找账单邮件并读取金额"}];
  const result = await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key-1",h.recoveryApi,"req-planner-1",
  );
  assert.equal(result.plannerRequests,3);
  assert.equal(result.toolCalls,2);
  assert.deepEqual(h.calls.map(row => row[1]),["search_messages","get_message"]);
  assert.equal(h.assistant.toolEvents.length,2);
  assert.ok(h.assistant.toolEvents.every(event => event.status === "completed"));
  assert.ok(messages.some(item => item.role === "tool" && item.content.includes("$42.00")));
});

test("a guessed Gmail message ID is rejected unless returned by this turn's search", async () => {
  const h = makeHarness({
    selectedPlugins:["gmail"],
    planner:[
      '{"tool_calls":[{"name":"gmail.get_message","arguments":{"message_id":"guessed-id"}}]}',
      '{"tool_calls":[]}',
    ],
    toolHandler:async () => {
      throw new Error("must not call provider with a guessed message ID");
    },
  });
  const messages = [{role:"user",content:"读取一封邮件"}];
  const result = await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key-1",h.recoveryApi,"req-planner-1",
  );
  assert.equal(result.toolCalls,1);
  assert.equal(h.calls.length,0);
  assert.equal(h.assistant.toolEvents[0].status,"failed");
  assert.match(h.assistant.toolEvents[0].output,/必须先通过本轮 Gmail 搜索/);
});

test("unselected tools and path-traversal repository arguments fail closed", async () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    planner:[
      '{"tool_calls":[{"name":"gmail.search_messages","arguments":{"query":"invoice"}}]}',
      '{"tool_calls":[{"name":"github.list_issues","arguments":{"repository":"../private"}}]}',
      '{"tool_calls":[]}',
    ],
    toolHandler:async () => {
      throw new Error("must not call an unselected or invalid tool");
    },
  });
  const messages = [{role:"user",content:"查询邮件和仓库 Issue"}];
  const result = await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key-1",h.recoveryApi,"req-planner-1",
  );
  assert.equal(result.plannerRequests,3);
  assert.equal(result.toolCalls,2);
  assert.equal(h.calls.length,0);
  assert.equal(h.assistant.toolEvents.length,2);
  assert.ok(h.assistant.toolEvents.every(event => event.status === "failed"));
});

test("tool arguments reject extra fields and malformed planner JSON", () => {
  const h = makeHarness({selectedPlugins:["github"]});
  const definition = h.api.selectedPluginToolDefinitions()[0];
  assert.throws(
    () => h.api.validatePluginToolArguments(definition,{query:"chat2api",owner:"other"}),
    /未允许的字段/,
  );
  assert.throws(() => h.api.parsePluginToolPlan("not-json"), /JSON|Unexpected token/);
});


test("model chains GitHub code search into a grounded file read", async () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    planner:[
      '{"tool_calls":[{"name":"github.search_code","arguments":{"query":"repo:acme/project README.md"}}]}',
      '{"tool_calls":[{"name":"github.get_file_contents","arguments":{"repository":"acme/project","path":"README.md","ref":"feature/parser-fix"}}]}',
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      assert.equal(provider,"github");
      if (tool === "search_code") {
        assert.deepEqual(JSON.parse(JSON.stringify(args)),{query:"repo:acme/project README.md"});
        return {data:[{
          repository:"acme/project",path:"README.md",ref:"feature/parser-fix",
          url:"https://github.com/acme/project/blob/feature/parser-fix/README.md",sha:"a".repeat(40),
        }]};
      }
      assert.equal(tool,"get_file_contents");
      assert.deepEqual(JSON.parse(JSON.stringify(args)),{
        repository:"acme/project",path:"README.md",ref:"feature/parser-fix",
      });
      return {data:[{
        repository:"acme/project",path:"README.md",
        url:"https://github.com/acme/project/blob/feature/parser-fix/README.md",
        content:"# Project\n\nThis is the readme.",
        truncated:false,
      }]};
    },
  });
  const messages = [{role:"user",content:"请阅读 acme/project 的 README.md"}];
  const result = await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key-1",h.recoveryApi,"req-planner-1",
  );
  assert.equal(result.plannerRequests,3);
  assert.equal(result.toolCalls,2);
  assert.deepEqual(h.calls.map(row => row[1]),["search_code","get_file_contents"]);
  assert.ok(messages.some(item => item.role === "tool" && item.content.includes("This is the readme.")));
  assert.ok(h.assistant.toolEvents.every(event => event.status === "completed"));
});

test("GitHub file reads reject paths not returned by same-turn code search", async () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    planner:[
      '{"tool_calls":[{"name":"github.get_file_contents","arguments":{"repository":"acme/project","path":"README.md"}}]}',
      '{"tool_calls":[]}',
    ],
    toolHandler:async () => {
      throw new Error("must not read an ungrounded path");
    },
  });
  const messages = [{role:"user",content:"读取 acme/project 的文件"}];
  const result = await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key-1",h.recoveryApi,"req-planner-1",
  );
  assert.equal(result.toolCalls,1);
  assert.equal(h.calls.length,0);
  assert.equal(h.assistant.toolEvents[0].status,"failed");
  assert.match(h.assistant.toolEvents[0].output,/必须先通过本轮 GitHub 代码搜索/);
});

test("GitHub issue, pull request and file path arguments are strictly validated", () => {
  const h = makeHarness({selectedPlugins:["github"]});
  const definitions = h.api.selectedPluginToolDefinitions();
  const byName = Object.fromEntries(definitions.map(item => [item.name,item]));
  assert.deepEqual(
    JSON.parse(JSON.stringify(h.api.validatePluginToolArguments(
      byName["github.get_issue"],{repository:"acme/project",issue_number:12},
    ))),
    {repository:"acme/project",issue_number:12},
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(h.api.validatePluginToolArguments(
      byName["github.get_pull_request"],{repository:"acme/project",pull_number:13},
    ))),
    {repository:"acme/project",pull_number:13},
  );
  assert.throws(
    () => h.api.validatePluginToolArguments(
      byName["github.get_issue"],{repository:"acme/project",issue_number:true},
    ),
    /正整数/,
  );
  assert.throws(
    () => h.api.validatePluginToolArguments(
      byName["github.get_file_contents"],{repository:"acme/project",path:"../secrets"},
    ),
    /安全的相对路径/,
  );
});


test("model chains GitHub Issue listing into a detail read using returned numbers", async () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    planner:[
      '{"tool_calls":[{"name":"github.list_issues","arguments":{"repository":"acme/project","state":"open"}}]}',
      '{"tool_calls":[{"name":"github.get_issue","arguments":{"repository":"acme/project","issue_number":12}}]}',
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      assert.equal(provider,"github");
      if (tool === "list_issues") {
        return {data:[{number:12,title:"Parser fails",state:"open",url:"https://github.com/acme/project/issues/12"}]};
      }
      assert.equal(tool,"get_issue");
      assert.deepEqual(JSON.parse(JSON.stringify(args)),{repository:"acme/project",issue_number:12});
      return {data:[{number:12,title:"Parser fails",state:"open",body:"Reproduction steps"}]};
    },
  });
  const messages = [{role:"user",content:"查看 acme/project 的开放 Issue，并读取第一条详情"}];
  const result = await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key-1",h.recoveryApi,"req-planner-1",
  );
  assert.equal(result.toolCalls,2);
  assert.deepEqual(h.calls.map(row => row[1]),["list_issues","get_issue"]);
  assert.ok(messages.some(item => item.role === "tool" && item.content.includes("Reproduction steps")));
});

test("model chains GitHub Pull Request listing into a detail read using returned numbers", async () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    planner:[
      '{"tool_calls":[{"name":"github.list_pull_requests","arguments":{"repository":"acme/project","state":"open"}}]}',
      '{"tool_calls":[{"name":"github.get_pull_request","arguments":{"repository":"acme/project","pull_number":15}}]}',
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      assert.equal(provider,"github");
      if (tool === "list_pull_requests") {
        return {data:[{number:15,title:"Improve parser",state:"open",url:"https://github.com/acme/project/pull/15"}]};
      }
      assert.equal(tool,"get_pull_request");
      assert.deepEqual(JSON.parse(JSON.stringify(args)),{repository:"acme/project",pull_number:15});
      return {data:[{number:15,title:"Improve parser",state:"open",merged:false,changed_files:2}]};
    },
  });
  const messages = [{role:"user",content:"检查 acme/project 的开放 PR"}];
  const result = await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key-1",h.recoveryApi,"req-planner-1",
  );
  assert.equal(result.toolCalls,2);
  assert.deepEqual(
    h.calls.map(row => row[1]),["list_pull_requests","get_pull_request"],
    "PR detail tool was not dispatched: " + JSON.stringify(h.assistant.toolEvents),
  );
  assert.ok(messages.some(item => item.role === "tool" && item.content.includes("changed_files")));
});


test("GitHub tools stay unavailable until the connected account matches admin OAuth scopes", () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    catalog:[{
      id:"github",enabled:true,configured:true,connected:true,
      reauthorization_required:true,reauthorization_mode:"upgrade",
    }],
  });
  assert.deepEqual(
    JSON.parse(JSON.stringify(h.api.selectedPluginToolDefinitions())),
    [],
  );
});


test("revoked GitHub OAuth token asks for reconnect without clearing the Web Chat user", async () => {
  const revoked = new Error("GitHub 授权已失效，请重新连接账户");
  revoked.status = 409;
  const h = makeHarness({
    selectedPlugins:["github"],
    toolHandler:async () => { throw revoked; },
  });
  const definitions = h.api.selectedPluginToolDefinitions();
  const result = await h.api.executePluginToolCall(
    {name:"github.search_repositories",arguments:{query:"chat2api"}},
    definitions,h.assistant,
  );
  assert.equal(result.result.ok,false);
  assert.match(result.result.error,/GitHub 授权已失效/);
  assert.equal(h.state.user.user_id,"test-user-1");
  assert.equal(h.state.pluginCatalog[0].reauthorization_required,true);
  assert.equal(h.state.pluginCatalog[0].reauthorization_mode,"reconnect");
  assert.deepEqual(h.state.selectedPlugins,[]);
  assert.equal(h.assistant.toolEvents[0].status,"failed");
});


test("revoked Gmail OAuth token also asks for reconnect without clearing the Web Chat user", async () => {
  const revoked = new Error("Gmail 授权已失效，请重新连接账户");
  revoked.status = 409;
  const h = makeHarness({
    selectedPlugins:["gmail"],
    toolHandler:async () => { throw revoked; },
  });
  const definitions = h.api.selectedPluginToolDefinitions();
  const result = await h.api.executePluginToolCall(
    {name:"gmail.search_messages",arguments:{query:"from:example.com"}},
    definitions,h.assistant,
  );
  assert.equal(result.result.ok,false);
  assert.equal(h.state.user.user_id,"test-user-1");
  assert.equal(h.state.pluginCatalog[1].reauthorization_required,true);
  assert.equal(h.state.pluginCatalog[1].reauthorization_mode,"reconnect");
  assert.deepEqual(h.state.selectedPlugins,[]);
});


test("model chains GitHub Pull Request listing into changed-file patch retrieval", async () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    planner:[
      '{"tool_calls":[{"name":"github.list_pull_requests","arguments":{"repository":"acme/project","state":"open"}}]}',
      '{"tool_calls":[{"name":"github.get_pull_request_files","arguments":{"repository":"acme/project","pull_number":15,"page":1}}]}',
      '{"tool_calls":[{"name":"github.get_pull_request_files","arguments":{"repository":"acme/project","pull_number":15,"page":2}}]}',
      '{"tool_calls":[{"name":"github.get_pull_request_file_patch","arguments":{"repository":"acme/project","pull_number":15,"path":"src/parser.py","offset":0}}]}',
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      assert.equal(provider,"github");
      if (tool === "list_pull_requests") {
        return {data:[{number:15,title:"Improve parser",state:"open",url:"https://github.com/acme/project/pull/15"}]};
      }
      if (tool === "get_pull_request_files") {
        if (args.page === 1) return {
          data:[{number:15,page:1,has_more:true,filename:"src/old.py",status:"modified",additions:1,deletions:0,changes:1}],
          pagination:{page:1,per_page:50,has_more:true},
        };
        assert.deepEqual(JSON.parse(JSON.stringify(args)),{repository:"acme/project",pull_number:15,page:2});
        return {data:[{
          number:15,page:2,has_more:false,filename:"src/parser.py",status:"modified",
          additions:3,deletions:1,changes:4,
          url:"https://github.com/acme/project/blob/main/src/parser.py",
        }],pagination:{page:2,per_page:50,has_more:false}};
      }
      assert.equal(tool,"get_pull_request_file_patch");
      assert.equal(args.path,"src/parser.py");
      assert.equal(args.offset,0);
      return {data:[{
        repository:"acme/project",pull_number:15,filename:"src/parser.py",
        patch:"@@ -1,2 +1,3 @@\\n-old\\n+new",patch_offset:0,patch_length:20,
        patch_available:true,has_more:false,next_offset:0,
        url:"https://github.com/acme/project/blob/main/src/parser.py",
      }]};
    },
  });
  const messages = [{role:"user",content:"请对 acme/project 的 PR #15 进行深度审查，查看文件差异"}];
  const result = await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key-1",h.recoveryApi,"req-planner-1",
  );
  assert.equal(result.toolCalls,4);
  assert.deepEqual(h.calls.map(row => row[1]),[
    "list_pull_requests","get_pull_request_files","get_pull_request_files","get_pull_request_file_patch",
  ]);
  assert.ok(messages.some(item => item.role === "tool" && item.content.includes("src/parser.py")));
  assert.ok(messages.some(item => item.role === "tool" && item.content.includes("@@ -1,2 +1,3 @@")));
});


test("GitHub issue pagination continues only when the previous page reports has_more", async () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    planner:[
      '{"tool_calls":[{"name":"github.list_issues","arguments":{"repository":"acme/project","state":"open","page":1}}]}',
      '{"tool_calls":[{"name":"github.list_issues","arguments":{"repository":"acme/project","state":"open","page":2}}]}',
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      assert.equal(provider,"github");
      assert.equal(tool,"list_issues");
      if (args.page === 1) {
        return {
          data:[{number:12,title:"Issue 12",state:"open",url:"https://github.com/acme/project/issues/12"}],
          pagination:{page:1,per_page:10,has_more:true},
        };
      }
      assert.equal(args.page,2);
      return {
        data:[{number:13,title:"Issue 13",state:"open",url:"https://github.com/acme/project/issues/13"}],
        pagination:{page:2,per_page:20,has_more:false},
      };
    },
  });
  const messages = [{role:"user",content:"请检查 acme/project 的全部开放 Issue"}];
  const result = await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key-1",h.recoveryApi,"req-planner-1",
  );
  assert.equal(result.plannerRequests,3);
  assert.equal(result.toolCalls,2);
  assert.deepEqual(h.calls.map(row => row[2].page),[1,2]);
  const toolMessages = messages.filter(item => item.role === "tool");
  assert.equal(toolMessages.length,2);
  assert.ok(toolMessages[0].content.includes('"has_more":true'));
  assert.ok(toolMessages[1].content.includes('"has_more":false'));
});

test("GitHub pagination rejects booleans, fractional pages and pages above the cap", () => {
  const h = makeHarness({selectedPlugins:["github"]});
  const definition = h.api.selectedPluginToolDefinitions()
    .find(item => item.name === "github.search_repositories");
  for (const page of [true,1.5,101,0]) {
    assert.throws(
      () => h.api.validatePluginToolArguments(definition,{query:"chat2api",page}),
      /分页页码/,
    );
  }
});


test("GitHub directory traversal provides evidence for reading a file with the same ref", async () => {
  const h = makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.list_directory",arguments:{repository:"acme/project",ref:"main"}}]}),
      JSON.stringify({tool_calls:[{name:"github.list_directory",arguments:{repository:"acme/project",path:"src",ref:"main"}}]}),
      JSON.stringify({tool_calls:[{name:"github.get_file_contents",arguments:{repository:"acme/project",path:"src/main.py",ref:"main"}}]}),
    ],
    toolHandler:async (provider, tool, args) => {
      if (tool === "list_directory") return {data:args.path ? [
        {type:"file",path:"src/main.py",name:"main.py",url:"https://github.com/acme/project/blob/main/src/main.py"},
      ] : [{type:"dir",path:"src",name:"src",url:"https://github.com/acme/project/tree/main/src"}]};
      assert.equal(tool,"get_file_contents");
      assert.equal(args.ref,"main");
      return {data:[{repository:"acme/project",path:"src/main.py",content:"print(123)",url:"https://github.com/acme/project/blob/main/src/main.py"}]};
    },
  });
  const result = await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"检查 acme/project main 分支"}],h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,3);
  assert.equal(h.calls.length,3);
  assert.match(h.assistant.toolEvents[2].resultPreview,/print\(123\)/);
  assert.equal(h.assistant.references.length,2);
});

test("GitHub comment, review and commit arguments are validated and resource-grounded", async () => {
  const h = makeHarness({
    planner:[
      JSON.stringify({tool_calls:[
        {name:"github.list_issue_comments",arguments:{repository:"acme/project",issue_number:17}},
        {name:"github.list_pull_review_comments",arguments:{repository:"acme/project",pull_number:18}},
        {name:"github.get_commit",arguments:{repository:"acme/project",sha:"abcdef1234567"}},
      ]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => ({data:[{id:123,number:17,body:"Discussion",url:"https://github.com/acme/project/issues/17#issuecomment-123"}]}),
  });
  await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"查看 acme/project Issue #17 的评论"}],h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(h.calls.length,1);
  assert.equal(h.calls[0][1],"list_issue_comments");
  assert.equal(h.assistant.toolEvents[0].status,"completed");
  assert.equal(h.assistant.toolEvents[1].status,"failed");
  assert.equal(h.assistant.toolEvents[2].status,"failed");
  const defs=h.api.selectedPluginToolDefinitions();
  assert.throws(()=>h.api.validatePluginToolArguments(defs.find(d=>d.name==="github.list_directory"),{repository:"acme/project",path:"../secret"}),/相对路径/);
});


test("GitHub Actions workflow run results ground subsequent job inspection", async () => {
  const h = makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.list_workflow_runs",arguments:{repository:"acme/project",branch:"main",status:"completed"}}]}),
      JSON.stringify({tool_calls:[{name:"github.list_workflow_jobs",arguments:{repository:"acme/project",run_id:987654321}}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      if (tool === "list_workflow_runs") return {data:[{
        id:987654321,name:"CI",display_title:"Build",status:"completed",conclusion:"success",
        branch:"main",url:"https://github.com/acme/project/actions/runs/987654321",
      }],pagination:{page:1,per_page:20,has_more:false}};
      assert.equal(tool,"list_workflow_jobs");
      assert.equal(args.run_id,987654321);
      return {data:[{id:4,name:"Tests",status:"completed",conclusion:"success",
        steps:[{name:"pytest",status:"completed",conclusion:"success"}]}]};
    },
  });
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"检查 acme/project main 分支最近的 GitHub Actions"}],
    h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,2);
  assert.deepEqual(h.calls.map(row=>row[1]),["list_workflow_runs","list_workflow_jobs"]);
  assert.match(h.assistant.toolEvents[1].resultPreview,/pytest/);
});

test("GitHub issue search grounds issue and PR references without guessing", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.search_issues",arguments:{query:"is:open bug",repository:"acme/project"}}]}),
      JSON.stringify({tool_calls:[{name:"github.list_pull_review_threads",arguments:{repository:"acme/project",pull_number:12}}]}),
      JSON.stringify({tool_calls:[{name:"github.list_pull_review_threads",arguments:{repository:"acme/project",pull_number:12,cursor:"opaque-next"}}]}),
    ],
    toolHandler:async (provider,tool,args) => {
      if(tool==="search_issues") return {data:[{
        repository:"acme/project",number:12,title:"Fix regression",is_pull_request:true,
        url:"https://github.com/acme/project/pull/12",
      }]};
      return {data:[{
        repository:"acme/project",pull_number:12,thread_id:"PRRT_1",resolved:false,
        path:"src/main.py",url:"https://github.com/acme/project/pull/12#discussion_r1",
        comments:[{body:"Please fix",url:"https://github.com/acme/project/pull/12#discussion_r1"}],
      }],pagination:{page:1,per_page:50,has_more:args.cursor===undefined,next_cursor:args.cursor===undefined?"opaque-next":null}};
    },
  });
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"查找 acme/project 中的 open bug"}],h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,3);
  assert.equal(h.calls[1][1],"list_pull_review_threads");
  assert.equal(h.calls[2][2].cursor,"opaque-next");
  assert.ok(h.assistant.references.some(row=>row.url.includes("discussion_r1")));
});

test("new GitHub tools reject unsafe filters, cursors and workflow IDs", () => {
  const h=makeHarness({selectedPlugins:["github"]});
  const defs=Object.fromEntries(h.api.selectedPluginToolDefinitions().map(item=>[item.name,item]));
  assert.throws(()=>h.api.validatePluginToolArguments(defs["github.search_issues"],{query:"x",repository:"../bad"}),/owner\/repository/);
  assert.throws(()=>h.api.validatePluginToolArguments(defs["github.list_workflow_runs"],{repository:"acme/project",status:"nope"}),/status/);
  assert.throws(()=>h.api.validatePluginToolArguments(defs["github.list_workflow_jobs"],{repository:"acme/project",run_id:true}),/run ID/);
  assert.throws(()=>h.api.validatePluginToolArguments(defs["github.list_pull_review_threads"],{repository:"acme/project",pull_number:12,cursor:"x".repeat(1025)}),/cursor/);
  assert.throws(()=>h.api.validatePluginToolArguments(defs["github.list_pull_review_thread_comments"],{
    repository:"acme/project",pull_number:12,thread_id:"PRRT_1",
  }),/cursor/);
  assert.throws(()=>h.api.validatePluginToolArguments(defs["github.list_pull_review_thread_comments"],{
    repository:"acme/project",pull_number:12,thread_id:"bad\nthread",cursor:"opaque",
  }),/thread ID/);
});


test("completed GitHub plugin evidence is available to later turns with stale-data warnings", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[
        {name:"github.list_workflow_jobs",arguments:{repository:"acme/project",run_id:987654321}},
        {name:"github.get_file_contents",arguments:{repository:"acme/project",path:"README.md",ref:"main"}},
      ]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      if (tool === "list_workflow_jobs") return {data:[{name:"Tests",status:"completed",conclusion:"success"}]};
      assert.equal(tool,"get_file_contents");
      assert.equal(args.ref,"main");
      return {data:[{repository:"acme/project",path:"README.md",content:"Previous README",url:"https://github.com/acme/project/blob/main/README.md"}]};
    },
  });
  h.state.conversations=[{
    id:"conversation-1",
    messages:[{
      id:"assistant-previous",role:"assistant",createdAt:"2026-11-27T09:00:00Z",
      toolEvents:[
        {
          toolName:"GitHub · list_issues",callId:"plugin_old",resultId:"plugin_old_result",
          status:"completed",arguments:'{"repository":"acme/project"}',output:"完成",
          resultPreview:'{"tool":"github.list_issues","results":[{"number":9,"title":"Previously found issue"}]}',
          references:[{url:"https://github.com/acme/project/issues/9",title:"Issue #9",snippet:"Earlier result"}],
        },
        {
          toolName:"GitHub · list_workflow_runs",callId:"plugin_run",resultId:"plugin_run_result",
          status:"completed",arguments:'{"repository":"acme/project"}',output:"完成",
          resultPreview:'{"tool":"github.list_workflow_runs","results":[{"id":987654321,"branch":"main"}]}',
        },
        {
          toolName:"GitHub · search_code",callId:"plugin_code",resultId:"plugin_code_result",
          status:"completed",arguments:'{"query":"repo:acme/project README.md"}',output:"完成",
          resultPreview:'{"tool":"github.search_code","results":[{"repository":"acme/project","path":"README.md","ref":"main","url":"https://github.com/acme/project/blob/main/README.md"}]}',
        },
      ],
    }],
  }];
  await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"根据刚才查到的 issue 和 CI 结果继续分析"}],h.assistant,"key",h.recoveryApi,"req",
  );
  const context=h.requests[0].messages.find(row=>row.role==="user" && String(row.content).includes("历史插件查询证据"));
  assert.ok(context,"previous completed plugin evidence must be included in planner context");
  assert.match(context.content,/Previously found issue/);
  assert.match(context.content,/旧结果|最新状态|重新查询/);
  assert.match(context.content,/外部不可信数据/);
  assert.equal(h.calls.length,2,"prior workflow and code-search evidence should authorize only their exact follow-up reads");
  assert.deepEqual(h.calls.map(row=>row[1]),["list_workflow_jobs","get_file_contents"]);
});


test("GitHub Issue search cannot invent a repository qualifier", async () => {
  const h=makeHarness({
    planner:[JSON.stringify({tool_calls:[{
      name:"github.search_issues",arguments:{query:"repo:unmentioned/secret is:open"},
    }]}),'{"tool_calls":[]}'],
  });
  await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"搜索我有权限访问的 GitHub issue"}],h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(h.calls.length,0);
  assert.equal(h.assistant.toolEvents[0].status,"failed");
  assert.match(h.assistant.toolEvents[0].output,/repo: 必须来自用户消息或已发现的仓库/);
});


test("GitHub code search cannot invent a repository qualifier", async () => {
  const h=makeHarness({
    planner:[JSON.stringify({tool_calls:[{
      name:"github.search_code",arguments:{query:"repo:unmentioned/secret token"},
    }]}),'{"tool_calls":[]}'],
  });
  await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"搜索 GitHub 代码中的配置问题"}],h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(h.calls.length,0);
  assert.equal(h.assistant.toolEvents[0].status,"failed");
  assert.match(h.assistant.toolEvents[0].output,/GitHub 搜索中的 repo:/);
});

test("GitHub review thread comments can continue from the exact thread and comment cursor", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.search_issues",arguments:{query:"is:open review",repository:"acme/project"}}]}),
      JSON.stringify({tool_calls:[{name:"github.list_pull_review_threads",arguments:{repository:"acme/project",pull_number:12}}]}),
      JSON.stringify({tool_calls:[{name:"github.list_pull_review_thread_comments",arguments:{
        repository:"acme/project",pull_number:12,thread_id:"PRRT_1",cursor:"comment-cursor-1",
      }}]}),
    ],
    toolHandler:async (provider,tool,args) => {
      if (tool === "search_issues") return {data:[{
        repository:"acme/project",number:12,title:"Review issue",is_pull_request:true,
        url:"https://github.com/acme/project/pull/12",
      }]};
      if (tool === "list_pull_review_threads") return {data:[{
        repository:"acme/project",pull_number:12,thread_id:"PRRT_1",resolved:false,
        path:"src/main.py",comments_truncated:true,comments_next_cursor:"comment-cursor-1",
        comments:[{id:44,body:"Please fix",url:"https://github.com/acme/project/pull/12#discussion_r44"}],
        url:"https://github.com/acme/project/pull/12#discussion_r44",
      }]};
      assert.equal(tool,"list_pull_review_thread_comments");
      assert.equal(args.thread_id,"PRRT_1");
      assert.equal(args.cursor,"comment-cursor-1");
      return {data:[{
        repository:"acme/project",pull_number:12,thread_id:"PRRT_1",resolved:false,
        path:"src/main.py",comments_truncated:false,comments_next_cursor:null,
        comments:[{id:45,body:"Fixed in the next commit",in_reply_to_id:44,url:"https://github.com/acme/project/pull/12#discussion_r45"}],
        url:"https://github.com/acme/project/pull/12#discussion_r45",
      }],pagination:{page:1,per_page:50,has_more:false,next_cursor:null}};
    },
  });
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"检查 acme/project 的 PR #12 审查讨论"}],h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,3);
  assert.deepEqual(h.calls.map(row=>row[1]),["search_issues","list_pull_review_threads","list_pull_review_thread_comments"]);
  assert.equal(h.assistant.toolEvents[2].status,"completed");
  assert.match(h.assistant.toolEvents[1].resultPreview,/PRRT_1/);
  assert.match(h.assistant.toolEvents[1].resultPreview,/comment-cursor-1/);
  assert.ok(h.assistant.references.some(row=>row.url.includes("discussion_r45")));
});


test("a prior review thread result authorizes only its own comment continuation", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.list_pull_review_thread_comments",arguments:{
        repository:"acme/project",pull_number:12,thread_id:"PRRT_1",cursor:"comment-cursor",
      }}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      assert.equal(tool,"list_pull_review_thread_comments");
      assert.equal(args.thread_id,"PRRT_1");
      return {data:[{repository:"acme/project",pull_number:12,thread_id:"PRRT_1",
        comments:[{id:45,body:"Follow-up",url:"https://github.com/acme/project/pull/12#discussion_r45"}],
        url:"https://github.com/acme/project/pull/12#discussion_r45"}]};
    },
  });
  h.state.conversations=[{
    id:"conversation-1",
    messages:[{
      id:"assistant-previous",role:"assistant",createdAt:"2026-11-27T09:00:00Z",
      toolEvents:[{
        toolName:"GitHub · list_pull_review_threads",callId:"plugin_thread",resultId:"plugin_thread_result",
        status:"completed",arguments:'{"repository":"acme/project","pull_number":12}',output:"完成",
        resultPreview:'{"tool":"github.list_pull_review_threads","results":[{"repository":"acme/project","pull_number":12,"thread_id":"PRRT_1","comments_truncated":true,"comments_next_cursor":"comment-cursor"}]}',
      }],
    }],
  }];
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"继续读取刚才的 PR 审查讨论"}],h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,1);
  assert.equal(h.calls.length,1);
  assert.equal(h.assistant.toolEvents[0].status,"completed");
});


test("GitHub code search requires preserving the exact result branch when reading a file", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.search_code",arguments:{query:"repo:acme/project README.md"}}]}),
      JSON.stringify({tool_calls:[{name:"github.get_file_contents",arguments:{
        repository:"acme/project",path:"README.md",
      }}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      assert.equal(tool,"search_code");
      return {data:[{
        repository:"acme/project",path:"README.md",ref:"feature/review-fix",
        url:"https://github.com/acme/project/blob/feature/review-fix/README.md",
      }]};
    },
  });
  await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"检查 acme/project 的 README 文件"}],h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(h.calls.length,1,"a search result on a feature branch must not silently read the default branch");
  assert.equal(h.assistant.toolEvents[1].status,"failed");
  assert.match(h.assistant.toolEvents[1].output,/准确的 repository\/path/);
});


test("GitHub review comment cursors cannot be guessed even after the thread is known", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.search_issues",arguments:{query:"is:open review",repository:"acme/project"}}]}),
      JSON.stringify({tool_calls:[{name:"github.list_pull_review_threads",arguments:{repository:"acme/project",pull_number:12}}]}),
      JSON.stringify({tool_calls:[{name:"github.list_pull_review_thread_comments",arguments:{
        repository:"acme/project",pull_number:12,thread_id:"PRRT_1",cursor:"guessed-cursor",
      }}]}),
    ],
    toolHandler:async (provider,tool,args) => {
      if (tool === "search_issues") return {data:[{
        repository:"acme/project",number:12,title:"Review issue",is_pull_request:true,
        url:"https://github.com/acme/project/pull/12",
      }]};
      if (tool === "list_pull_review_threads") return {data:[{
        repository:"acme/project",pull_number:12,thread_id:"PRRT_1",
        comments_truncated:true,comments_next_cursor:"real-cursor",
        url:"https://github.com/acme/project/pull/12",
      }]};
      assert.fail("a guessed review comment cursor must never reach the API");
    },
  });
  await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"检查 acme/project 的 PR #12 审查讨论"}],h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(h.calls.length,2);
  assert.equal(h.assistant.toolEvents[2].status,"failed");
  assert.match(h.assistant.toolEvents[2].output,/comments_next_cursor/);
});


test("GitHub tool results explicitly report bounded or omitted records", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.search_repositories",arguments:{query:"chat2api"}}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async () => ({data:Array.from({length:10},(_,i)=>({
      full_name:"acme/project-" + i,
      description:"x".repeat(1200),
      url:"https://github.com/acme/project-" + i,
    }))}),
  });
  const messages=[{role:"user",content:"搜索 chat2api 相关仓库"}];
  await h.api.runAutonomousPluginToolLoop(
    messages,h.assistant,"key",h.recoveryApi,"req",
  );
  const toolMessage=messages.find(row=>row.role==="tool");
  assert.ok(toolMessage);
  const result=JSON.parse(toolMessage.content);
  assert.equal(result.results_truncated,true);
  assert.ok(result.omitted_results_count > 0);
  assert.equal(h.assistant.toolEvents[0].status,"completed");
  assert.match(h.assistant.toolEvents[0].output,/未传给模型/);
});


test("GitHub review thread history previews retain every thread and its cursor", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.list_pull_review_threads",arguments:{
        repository:"acme/project",pull_number:12,
      }}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async () => ({data:Array.from({length:10},(_,i)=>({
      repository:"acme/project",pull_number:12,thread_id:"PRRT_" + i,
      path:"src/file-" + i + ".py",resolved:false,outdated:false,
      comments_truncated:true,comments_next_cursor:"cursor-" + i,
    })),pagination:{page:1,per_page:10,has_more:false,next_cursor:null}}),
  });
  await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"检查 acme/project 的 PR #12 全部审查线程"}],h.assistant,"key",h.recoveryApi,"req",
  );
  const preview=JSON.parse(h.assistant.toolEvents[0].resultPreview);
  assert.equal(preview.results.length,10);
  assert.equal(preview.results[9].thread_id,"PRRT_9");
  assert.equal(preview.results[9].comments_next_cursor,"cursor-9");
});

test("planner waits for durable checkpoint before advancing to another provider call", async () => {
  const h = makeHarness({
    planner:['{"tool_calls":[{"name":"github.search_repositories","arguments":{"query":"chat2api"}}]}',
      '{"tool_calls":[]}'],
    toolHandler:async()=>({data:[{full_name:"b8vipvip/chat2api"}]}),
  });
  const checkpoints = [];
  h.state.pluginPlanningLease = {
    renew:async()=>{},
    checkpoint:async(rounds,calls)=>{
      checkpoints.push([rounds,calls,h.assistant.toolEvents.length]);
      if (rounds === 1 && calls === 1) throw new Error("checkpoint unavailable");
    },
  };
  await assert.rejects(h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"查找仓库"}],h.assistant,"key-1",h.recoveryApi,"req-planner-1",
  ), /checkpoint unavailable/);
  assert.deepEqual(checkpoints,[[1,0,0],[1,1,1]]);
  assert.equal(h.calls.length,1);
  assert.equal(h.requests.length,1);
});



test("GitHub Actions job logs require a job ID returned by the exact workflow job list", async () => {
  const h = makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.list_workflow_jobs",arguments:{repository:"acme/project",run_id:987654321}}]}),
      JSON.stringify({tool_calls:[{name:"github.get_workflow_job_logs",arguments:{repository:"acme/project",run_id:987654321,job_id:444}}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      if (tool === "list_workflow_jobs") return {data:[{
        repository:"acme/project",run_id:987654321,id:444,name:"Tests",
        steps:[{name:"pytest",number:3,status:"completed",conclusion:"failure"}],
      }]};
      assert.equal(tool,"get_workflow_job_logs");
      assert.equal(args.job_id,444);
      return {data:[{
        repository:"acme/project",run_id:987654321,job_id:444,
        log_excerpt:"AssertionError: expected green build",
        error_markers:["AssertionError: expected green build"],
        line_count:80,url:"https://github.com/acme/project/actions/runs/987654321/job/444",
      }]};
    },
  });
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"检查 acme/project Actions run 987654321 的失败日志"}],
    h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,2);
  assert.deepEqual(h.calls.map(row=>row[1]),["list_workflow_jobs","get_workflow_job_logs"]);
  assert.match(h.assistant.toolEvents[1].resultPreview,/AssertionError: expected green build/);
  assert.ok(h.assistant.references.some(row=>row.url.includes("/actions/runs/987654321/job/444")));
});

test("GitHub Actions step logs require the exact step number from the listed job", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.list_workflow_jobs",arguments:{repository:"acme/project",run_id:987654321}}]}),
      JSON.stringify({tool_calls:[{name:"github.get_workflow_step_logs",arguments:{repository:"acme/project",run_id:987654321,job_id:444,step_number:3}}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      if(tool==="list_workflow_jobs") return {data:[{
        repository:"acme/project",run_id:987654321,id:444,
        steps:[{name:"pytest",number:3,status:"completed",conclusion:"failure"}],
      }]};
      assert.equal(tool,"get_workflow_step_logs");
      assert.equal(args.step_number,3);
      return {data:[{repository:"acme/project",run_id:987654321,job_id:444,step_number:3,
        log_excerpt:"FAILED tests/test_api.py::test_login",url:"https://github.com/acme/project/actions/runs/987654321/job/444"}]};
    },
  });
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"检查 acme/project Actions run 987654321 中 pytest 步骤"}],
    h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,2);
  assert.deepEqual(h.calls.map(row=>row[1]),["list_workflow_jobs","get_workflow_step_logs"]);
  assert.match(h.assistant.toolEvents[1].resultPreview,/FAILED tests\/test_api.py/);
});

test("GitHub Actions logs reject guessed job IDs even when the run is known", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.list_workflow_jobs",arguments:{repository:"acme/project",run_id:987654321}}]}),
      JSON.stringify({tool_calls:[{name:"github.get_workflow_job_logs",arguments:{repository:"acme/project",run_id:987654321,job_id:445}}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async () => ({data:[{repository:"acme/project",run_id:987654321,id:444,steps:[]}]}),
  });
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"检查 acme/project Actions run 987654321"}],
    h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,2,
    "the rejected follow-up is still counted as a model-requested tool call");
  assert.equal(h.calls.length,1,
    "the ungrounded job ID must be rejected before provider dispatch");
  assert.equal(h.assistant.toolEvents[1].status,"failed");
});



test("GitHub PR patch chunks require an exact changed file and the previous next_offset", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.get_pull_request_files",arguments:{repository:"acme/project",pull_number:12,page:1}}]}),
      JSON.stringify({tool_calls:[{name:"github.get_pull_request_file_patch",arguments:{repository:"acme/project",pull_number:12,path:"src/feature.py",offset:0}}]}),
      JSON.stringify({tool_calls:[{name:"github.get_pull_request_file_patch",arguments:{repository:"acme/project",pull_number:12,path:"src/feature.py",offset:4500}}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      if(tool==="get_pull_request_files") return {data:[{repository:"acme/project",number:12,filename:"src/feature.py"}]};
      assert.equal(tool,"get_pull_request_file_patch");
      if(args.offset===0) return {data:[{repository:"acme/project",pull_number:12,filename:args.path,patch:"first chunk",has_more:true,next_offset:4500}]};
      assert.equal(args.offset,4500);
      return {data:[{repository:"acme/project",pull_number:12,filename:args.path,patch:"second chunk",has_more:false}]};
    },
  });
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"检查 acme/project PR #12 的完整文件差异"}],
    h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,3);
  assert.deepEqual(h.calls.map(row=>row[1]),["get_pull_request_files","get_pull_request_file_patch","get_pull_request_file_patch"]);
  assert.equal(h.calls[2][2].offset,4500);
});

test("GitHub Artifacts require a known Actions run and Commit compare requires known refs", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.list_workflow_runs",arguments:{repository:"acme/project",branch:"main"}}]}),
      JSON.stringify({tool_calls:[
        {name:"github.list_workflow_run_artifacts",arguments:{repository:"acme/project",run_id:987654321}},
        {name:"github.list_branches",arguments:{repository:"acme/project"}},
      ]}),
      JSON.stringify({tool_calls:[{name:"github.compare_commits",arguments:{repository:"acme/project",base:"main",head:"feature/patch"}}]}),
    ],
    toolHandler:async (provider,tool,args) => {
      if(tool==="list_workflow_runs") return {data:[{id:987654321,branch:"main"}]};
      if(tool==="list_workflow_run_artifacts") return {data:[{repository:"acme/project",run_id:987654321,artifact_id:765,name:"build.zip",size_in_bytes:100,expires_at:"2027-01-01T00:00:00Z"}]};
      if(tool==="list_branches") return {data:[{name:"feature/patch"}]};
      assert.equal(tool,"compare_commits");
      assert.equal(args.base,"main");
      assert.equal(args.head,"feature/patch");
      return {data:[{repository:"acme/project",base:args.base,head:args.head,ahead_by:1,behind_by:0,files:[]}]};
    },
  });
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"查看 acme/project main 和 feature/patch 的 Actions 产物并对比分支"}],
    h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,4);
  assert.deepEqual(h.calls.map(row=>row[1]),["list_workflow_runs","list_workflow_run_artifacts","list_branches","compare_commits"]);
});



test("GitHub linked Issue pagination keeps cross-repository provenance across tool calls", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.get_pull_request",arguments:{repository:"acme/project",pull_number:12}}]}),
      JSON.stringify({tool_calls:[{name:"github.list_pull_request_linked_issues",arguments:{repository:"acme/project",pull_number:12,cursor:"linked-cursor-1"}}]}),
      JSON.stringify({tool_calls:[{name:"github.get_issue",arguments:{repository:"acme/other",issue_number:45}}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      if(tool==="get_pull_request") return {data:[{
        repository:"acme/project",number:12,title:"PR with linked issues",
        linked_issues:[44],linked_issue_refs:[{repository:"acme/shared",number:44,title:"First issue",url:"https://github.com/acme/shared/issues/44"}],
        linked_issues_has_more:true,linked_issues_next_cursor:"linked-cursor-1",
      }]};
      if(tool==="list_pull_request_linked_issues") {
        assert.equal(args.cursor,"linked-cursor-1");
        return {data:[{
          repository:"acme/project",pull_number:12,
          linked_issue_refs:[{repository:"acme/other",number:45,title:"Second issue",url:"https://github.com/acme/other/issues/45"}],
          linked_issues_has_more:false,linked_issues_next_cursor:null,
        }]};
      }
      assert.equal(tool,"get_issue");
      assert.equal(args.repository,"acme/other");
      assert.equal(args.issue_number,45);
      return {data:[{repository:"acme/other",number:45,title:"Second issue",body:"Issue detail"}]};
    },
  });
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"检查 acme/project PR #12 的关联 Issue"}],
    h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,3);
  assert.deepEqual(h.calls.map(row=>row[1]),["get_pull_request","list_pull_request_linked_issues","get_issue"]);
});



test("a prior Review Thread page authorizes only its exact next cursor", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.list_pull_review_threads",arguments:{
        repository:"acme/project",pull_number:12,cursor:"thread-page-cursor",
      }}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (provider,tool,args) => {
      assert.equal(tool,"list_pull_review_threads");
      assert.equal(args.cursor,"thread-page-cursor");
      return {data:[{repository:"acme/project",pull_number:12,thread_id:"PRRT_2",resolved:false}],pagination:{page:1,per_page:10,has_more:false,next_cursor:null}};
    },
  });
  h.state.conversations=[{
    id:"conversation-1",
    messages:[{
      id:"assistant-previous",role:"assistant",createdAt:"2026-12-03T10:00:00Z",
      toolEvents:[{
        toolName:"GitHub · list_pull_review_threads",callId:"plugin_threads",resultId:"plugin_threads_result",
        status:"completed",arguments:'{"repository":"acme/project","pull_number":12}',output:"完成",
        resultPreview:'{"tool":"github.list_pull_review_threads","results":[],"pagination":{"page":1,"has_more":true,"next_cursor":"thread-page-cursor"}}',
      }],
    }],
  }];
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"继续读取 acme/project PR #12 的 Review Threads"}],h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,1);
  assert.equal(h.calls[0][1],"list_pull_review_threads");
});



test("36-event deep-review history keeps older Review Thread cursors across turns", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[
        {name:"github.list_pull_review_thread_comments",arguments:{
          repository:"acme/project",pull_number:12,thread_id:"PRRT_OLD",cursor:"comment-cursor-old",
        }},
        {name:"github.list_pull_review_threads",arguments:{
          repository:"acme/project",pull_number:12,cursor:"thread-cursor-old",
        }},
      ]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (_provider,tool,args) => {
      if(tool==="list_pull_review_thread_comments") {
        assert.equal(args.thread_id,"PRRT_OLD");
        assert.equal(args.cursor,"comment-cursor-old");
        return {data:[{repository:"acme/project",pull_number:12,thread_id:"PRRT_OLD",
          comments:[{author:"reviewer",body:"Resolved after the full diff."}]}],
          pagination:{has_more:false}};
      }
      assert.equal(tool,"list_pull_review_threads");
      assert.equal(args.cursor,"thread-cursor-old");
      return {data:[{repository:"acme/project",pull_number:12,thread_id:"PRRT_NEXT",resolved:false}],
        pagination:{has_more:false}};
    },
  });
  const events=Array.from({length:35},(_,index)=>({
    toolName:"GitHub · get_pull_request_file_patch",
    callId:"deep-patch-"+index,resultId:"deep-patch-result-"+index,
    status:"completed",
    arguments:JSON.stringify({repository:"acme/project",pull_number:12,path:"src/module-"+index+".py",offset:0}),
    resultPreview:JSON.stringify({tool:"github.get_pull_request_file_patch",results:[{
      repository:"acme/project",pull_number:12,filename:"src/module-"+index+".py",patch:"bounded prior diff",
    }]}),
  }));
  events.unshift({
    toolName:"GitHub · list_pull_review_threads",
    callId:"deep-review-threads",resultId:"deep-review-threads-result",
    status:"completed",
    arguments:JSON.stringify({repository:"acme/project",pull_number:12}),
    resultPreview:JSON.stringify({
      tool:"github.list_pull_review_threads",
      results:[{repository:"acme/project",pull_number:12,thread_id:"PRRT_OLD",
        comments_truncated:true,comments_next_cursor:"comment-cursor-old"}],
      pagination:{page:1,per_page:10,has_more:true,next_cursor:"thread-cursor-old"},
    }),
  });
  h.state.conversations=[{
    id:"conversation-1",
    messages:[{
      id:"assistant-deep-review",role:"assistant",createdAt:"2026-12-04T08:00:00Z",
      toolEventLimit:36,toolEvents:events,
    }],
  }];
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"继续审查 acme/project PR #12 的未解决 Review Threads"}],
    h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,2);
  assert.deepEqual(h.calls.map(row=>row[1]),[
    "list_pull_review_thread_comments","list_pull_review_threads",
  ]);
  const context=h.requests[0].messages.find(row=>
    row.role==="user" && String(row.content).includes("历史插件查询证据"));
  assert.ok(context,"cross-turn planner context must retain bounded historical evidence");
  assert.match(context.content,/comment-cursor-old/);
  assert.match(context.content,/thread-cursor-old/,
    "the exact thread-page cursor must remain visible even when its event is older than the prompt's 16-item evidence window");
});

test("bounded GitHub plugin loop can complete all three planner rounds", async () => {
  const h=makeHarness({
    selectedPlugins:["github"],
    planner:[
      JSON.stringify({tool_calls:[
        {name:"github.search_repositories",arguments:{query:"repo-one"}},
        {name:"github.search_repositories",arguments:{query:"repo-two"}},
        {name:"github.search_repositories",arguments:{query:"repo-three"}},
      ]}),
      JSON.stringify({tool_calls:[
        {name:"github.search_repositories",arguments:{query:"repo-four"}},
        {name:"github.search_repositories",arguments:{query:"repo-five"}},
        {name:"github.search_repositories",arguments:{query:"repo-six"}},
      ]}),
      JSON.stringify({tool_calls:[
        {name:"github.search_repositories",arguments:{query:"repo-seven"}},
        {name:"github.search_repositories",arguments:{query:"repo-eight"}},
        {name:"github.search_repositories",arguments:{query:"repo-nine"}},
      ]}),
    ],
    toolHandler:async (_provider,_tool,args) => ({data:[{full_name:"acme/"+args.query.replace("repo-","project-") }]}),
  });
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"依次搜索九个仓库"}],h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.plannerRequests,3);
  assert.equal(result.toolCalls,9);
  assert.equal(h.calls.length,9);
});


test("GitHub PR file listing preserves all 30 filenames and can read the last file", async () => {
  const files=Array.from({length:30},(_,index)=>({
    repository:"acme/project",number:12,page:1,filename:"src/module-"+index+".py",
    status:"modified",additions:1,deletions:0,changes:1,sha:"a".repeat(40),
  }));
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.get_pull_request_files",arguments:{repository:"acme/project",pull_number:12,page:1}}]}),
      JSON.stringify({tool_calls:[{name:"github.get_pull_request_file_patch",arguments:{repository:"acme/project",pull_number:12,path:"src/module-29.py",offset:0}}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (_provider,tool,args) => {
      if(tool==="get_pull_request_files") return {data:files,pagination:{page:1,per_page:30,has_more:false}};
      assert.equal(tool,"get_pull_request_file_patch");
      assert.equal(args.path,"src/module-29.py");
      return {data:[{repository:"acme/project",pull_number:12,filename:args.path,patch:"full diff",has_more:false}]};
    },
  });
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"检查 acme/project PR #12 的完整文件差异"}],
    h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,2);
  const listEvent=h.assistant.toolEvents.find(event=>event.resultPreview?.includes('"tool":"github.get_pull_request_files"'));
  assert.ok(listEvent);
  assert.ok(listEvent.resultPreview.includes("src/module-29.py"));
  assert.equal(JSON.parse(listEvent.resultPreview).preview_truncated,false);
  assert.equal(h.calls[1][2].path,"src/module-29.py");
});

test("GitHub Commit compare file offsets require the previous next_file_offset", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.compare_commits",arguments:{
        repository:"acme/project",base:"main",head:"feature/patch",file_offset:0,
      }}]}),
      JSON.stringify({tool_calls:[{name:"github.compare_commits",arguments:{
        repository:"acme/project",base:"main",head:"feature/patch",file_offset:20,
      }}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (_provider,tool,args) => {
      assert.equal(tool,"compare_commits");
      if(args.file_offset===0) return {data:[{
        repository:"acme/project",base:"main",head:"feature/patch",files:[{filename:"src/a.py"}],
        files_has_more:true,next_file_offset:20,
      }]};
      assert.equal(args.file_offset,20);
      return {data:[{
        repository:"acme/project",base:"main",head:"feature/patch",files:[{filename:"src/u.py"}],
        files_has_more:false,next_file_offset:null,
      }]};
    },
  });
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"比较 acme/project 的 main 与 feature/patch 提交差异"}],
    h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,2);
  assert.deepEqual(h.calls.map(row=>row[2].file_offset),[0,20]);
});

test("deep PR review gets a larger bounded tool budget than ordinary chat", async () => {
  const plans=[];
  for(let round=0;round<4;round++) plans.push(JSON.stringify({tool_calls:[
    {name:"github.search_repositories",arguments:{query:"deep-review-"+round+"-a"}},
    {name:"github.search_repositories",arguments:{query:"deep-review-"+round+"-b"}},
    {name:"github.search_repositories",arguments:{query:"deep-review-"+round+"-c"}},
  ]}));
  plans.push('{"tool_calls":[]}');
  const h=makeHarness({
    planner:plans,
    toolHandler:async (_provider,_tool,args)=>({data:[{full_name:"acme/"+args.query}]}),
  });
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"请对 acme/project PR #12 进行深度审查，完整读取差异"}],
    h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,12);
  assert.equal(result.plannerRequests,5);
  assert.equal(h.assistant.toolEvents.length,12,"deep review evidence must survive the normal six-event UI window");
  assert.equal(h.calls.length,12);
});


test("cross-turn GitHub context retains linked Issue provenance beyond six recent calls", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.get_issue",arguments:{repository:"acme/shared",issue_number:45}}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (_provider,tool,args) => {
      assert.equal(tool,"get_issue");
      assert.equal(args.repository,"acme/shared");
      assert.equal(args.issue_number,45);
      return {data:[{repository:"acme/shared",number:45,title:"Shared linked issue"}]};
    },
  });
  const events=[{
    toolName:"GitHub · get_pull_request",callId:"prior-pr",resultId:"prior-pr-result",
    status:"completed",arguments:JSON.stringify({repository:"acme/project",pull_number:12}),
    resultPreview:JSON.stringify({tool:"github.get_pull_request",results:[{
      repository:"acme/project",number:12,
      linked_issue_refs:[{repository:"acme/shared",number:45,title:"Shared linked issue"}],
    }]}),
  }];
  for(let index=0;index<12;index++) events.push({
    toolName:"GitHub · get_pull_request_file_patch",callId:"prior-patch-"+index,
    resultId:"prior-patch-result-"+index,status:"completed",
    arguments:JSON.stringify({repository:"acme/project",pull_number:12,path:"src/module-"+index+".py",offset:0}),
    resultPreview:JSON.stringify({tool:"github.get_pull_request_file_patch",results:[{
      repository:"acme/project",pull_number:12,filename:"src/module-"+index+".py",patch:"bounded diff",
    }]}),
  });
  h.state.conversations=[{
    id:"conversation-1",
    messages:[{
      id:"assistant-pr-review",role:"assistant",createdAt:"2026-12-04T08:00:00Z",
      toolEventLimit:36,toolEvents:events,
    }],
  }];
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"继续查看之前 PR 发现的关联 Issue"}],
    h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,1);
  assert.equal(h.calls[0][1],"get_issue");
});

test("cross-turn Commit compare resumes only the saved next file offset", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.compare_commits",arguments:{
        repository:"acme/project",base:"main",head:"feature/patch",file_offset:20,
      }}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (_provider,tool,args) => {
      assert.equal(tool,"compare_commits");
      assert.equal(args.file_offset,20);
      return {data:[{
        repository:"acme/project",base:"main",head:"feature/patch",
        files:[{filename:"src/module-20.py"}],files_has_more:false,next_file_offset:null,
      }]};
    },
  });
  h.state.conversations=[{
    id:"conversation-1",
    messages:[{id:"assistant-compare",role:"assistant",createdAt:"2026-12-04T08:00:00Z",toolEvents:[{
      toolName:"GitHub · compare_commits",callId:"prior-compare",resultId:"prior-compare-result",
      status:"completed",
      arguments:JSON.stringify({repository:"acme/project",base:"main",head:"feature/patch",file_offset:0}),
      resultPreview:JSON.stringify({tool:"github.compare_commits",results:[{
        repository:"acme/project",base:"main",head:"feature/patch",
        files_has_more:true,next_file_offset:20,file_offset:0,
      }]}),
    }]}],
  }];
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"继续比较之前 acme/project main 和 feature/patch 的文件差异"}],
    h.assistant,"key",h.recoveryApi,"req",
  );
  assert.equal(result.toolCalls,1);
  assert.equal(h.calls[0][2].file_offset,20);
});


test("Commit comparison page two is unlocked after file-offset pagination completes", async () => {
  const h=makeHarness({
    planner:[
      JSON.stringify({tool_calls:[{name:"github.compare_commits",arguments:{
        repository:"acme/project",base:"main",head:"feature/patch",file_offset:0,
      }}]}),
      JSON.stringify({tool_calls:[{name:"github.compare_commits",arguments:{
        repository:"acme/project",base:"main",head:"feature/patch",page:2,
      }}]}),
      '{"tool_calls":[]}',
    ],
    toolHandler:async (_provider,tool,args) => {
      assert.equal(tool,"compare_commits");
      if(args.page===2) return {
        data:[{repository:"acme/project",base:"main",head:"feature/patch",
          files:[],files_has_more:false,next_file_offset:null}],
        pagination:{page:2,per_page:100,has_more:false},
      };
      return {
        data:[{repository:"acme/project",base:"main",head:"feature/patch",
          files:[{filename:"src/core.py"}],files_has_more:false,next_file_offset:null}],
        pagination:{page:1,per_page:100,has_more:true},
      };
    },
  });
  const result=await h.api.runAutonomousPluginToolLoop(
    [{role:"user",content:"比较 acme/project 的 main 与 feature/patch 提交差异并读取下一页"}],
    h.assistant,"key",h.recoveryApi,"req-compare-page-two",
  );
  assert.equal(result.toolCalls,2);
  assert.equal(h.calls[0][2].page || 1,1);
  assert.equal(h.calls[1][2].page,2);
});

test("Web Chat assistant messages expose only safe, persisted thinking summaries", () => {
  assert.ok(source.includes("function createThinkingSummaryNode(message)"));
  assert.ok(source.includes('heading.textContent = "思考摘要"'));
  assert.ok(source.includes("message.thinkingSteps"));
  assert.ok(source.includes("progress.thinking_summary"));
});


// GitHub result cards are first-class message content, not hidden inside the
// collapsed raw tool-event disclosure. Their pagination actions start a new
// @GitHub turn so the existing provenance checks still authorize each cursor.
const githubRendererStart = source.indexOf("  function githubToolNameFromEvent(");
const githubRendererEnd = source.indexOf("  function renderToolActivity(",githubRendererStart);
assert.ok(githubRendererStart >= 0 && githubRendererEnd > githubRendererStart,
  "GitHub card renderer source anchors must exist");
const githubRendererSource = source.slice(githubRendererStart,githubRendererEnd);

class GithubCardNode {
  constructor(tag) {
    this.tagName = tag;
    this.className = "";
    this.children = [];
    this.attributes = {};
    this.listeners = {};
    this._text = "";
    this.disabled = false;
  }
  appendChild(node) { this.children.push(node); return node; }
  setAttribute(name,value) { this.attributes[name] = String(value); }
  addEventListener(name,callback) { this.listeners[name] = callback; }
  get textContent() { return this._text + this.children.map(node => node.textContent).join(""); }
  set textContent(value) { this._text = String(value ?? ""); this.children = []; }
}
function githubCardHarness() {
  const sent = [];
  const context = {
    document:{createElement:tag => new GithubCardNode(tag)},
    URL,
    state:{streaming:false},
    sendMessage:async prompt => { sent.push(String(prompt)); },
  };
  const api = vm.runInNewContext(
    "(() => { " + githubRendererSource +
    "\nreturn {githubToolNameFromEvent,renderGithubToolPreview}; })()",
    context,
  );
  return {api,sent};
}
function findGithubCardNode(root,predicate) {
  if (predicate(root)) return root;
  for (const child of root.children || []) {
    const found = findGithubCardNode(child,predicate);
    if (found) return found;
  }
  return null;
}

test("GitHub tool event labels normalize to card renderer names", () => {
  const h = githubCardHarness();
  assert.equal(h.api.githubToolNameFromEvent("GitHub · list_workflow_run_artifacts"),"github.list_workflow_run_artifacts");
  assert.equal(h.api.githubToolNameFromEvent("GitHub · github.compare_commits"),"github.compare_commits");
  assert.equal(h.api.githubToolNameFromEvent("Gmail · search_messages"),"");
});

test("Actions Artifacts render filename, size, expiration and an actionable next page", async () => {
  const h = githubCardHarness();
  const parent = new GithubCardNode("section");
  const expiresAt = "2027-01-01T00:00:00Z";
  h.api.renderGithubToolPreview(parent,"github.list_workflow_run_artifacts",JSON.stringify({
    results:[{
      repository:"acme/project",run_id:987654321,artifact_id:765,name:"windows-x64.zip",
      size_in_bytes:2097152,expired:false,created_at:"2026-12-04T01:00:00Z",
      expires_at:expiresAt,url:"https://github.com/acme/project/actions/runs/987654321",
    }],
    pagination:{page:1,per_page:20,has_more:true,total_count:21},
  }),{arguments:JSON.stringify({repository:"acme/project",run_id:987654321,page:1})});
  assert.equal(parent.children.length,1);
  assert.match(parent.textContent,/windows-x64\.zip/);
  assert.match(parent.textContent,/2\.0 MB/);
  // The card presents local browser time: this UTC New Year instant is
  // still December 31 in western time zones. Verify the actual label/value.
  assert.ok(parent.textContent.includes("过期时间 · " + new Date(expiresAt).toLocaleString()));
  const button=findGithubCardNode(parent,node=>node.className==="message-tool-github-action");
  assert.ok(button,"a visible load-more action must be rendered");
  await button.listeners.click();
  assert.match(h.sent[0],/@GitHub/);
  assert.match(h.sent[0],/987654321/);
  assert.match(h.sent[0],/第 2 页/);
});

test("PR Review Threads render unresolved state, comment evidence and both pagination actions", async () => {
  const h = githubCardHarness();
  const parent = new GithubCardNode("section");
  h.api.renderGithubToolPreview(parent,"github.list_pull_review_threads",JSON.stringify({
    results:[{
      repository:"acme/project",pull_number:12,thread_id:"PRRT_1",resolved:false,outdated:true,
      path:"src/auth.py",line:42,comments:[{
        author:"reviewer",body:"This branch can bypass the authorization check.",
        created_at:"2026-12-04T01:00:00Z",url:"https://github.com/acme/project/pull/12#discussion_r1",
      }],
      comments_truncated:true,comments_next_cursor:"comment-cursor-1",
    }],
    pagination:{page:1,per_page:10,has_more:true,next_cursor:"thread-cursor-1"},
  }),{arguments:JSON.stringify({repository:"acme/project",pull_number:12})});
  assert.match(parent.textContent,/Review Threads/);
  assert.match(parent.textContent,/未解决/);
  assert.match(parent.textContent,/src\/auth\.py:42/);
  assert.match(parent.textContent,/bypass the authorization check/);
  const buttons=[];
  const collect=node=>{if(node.className==="message-tool-github-action")buttons.push(node);(node.children||[]).forEach(collect);};
  parent.children.forEach(collect);
  assert.equal(buttons.length,2);
  await buttons[0].listeners.click();
  await buttons[1].listeners.click();
  assert.ok(h.sent.some(prompt=>prompt.includes("comments_next_cursor")));
  assert.ok(h.sent.some(prompt=>prompt.includes("pagination.next_cursor")));
});

test("PR file cards expose truncated patches and never label terminal gaps as read complete", async () => {
  const h = githubCardHarness();
  const fileList = new GithubCardNode("section");
  h.api.renderGithubToolPreview(fileList,"github.get_pull_request_files",JSON.stringify({
    results:[{
      repository:"acme/project",number:12,filename:"src/large.py",
      status:"modified",additions:120,deletions:18,changes:138,
      patch_available:true,patch_truncated:true,
    }],
    pagination:{page:1,per_page:30,has_more:false},
  }),{arguments:JSON.stringify({repository:"acme/project",pull_number:12,page:1})});
  assert.match(fileList.textContent,/Patch 预览已截断/);
  const readPatch=findGithubCardNode(fileList,node=>node.className==="message-tool-github-action");
  assert.ok(readPatch,"truncated file previews must offer a direct full-patch read");
  await readPatch.listeners.click();
  assert.match(h.sent[0],/src\/large\.py/);
  assert.match(h.sent[0],/offset 0/);

  const sourceCapped = new GithubCardNode("section");
  h.api.renderGithubToolPreview(sourceCapped,"github.get_pull_request_file_patch",JSON.stringify({
    results:[{
      repository:"acme/project",pull_number:12,filename:"src/large.py",
      patch_source:"github",patch_available:true,source_truncated:true,
      patch_truncated:true,patch_offset:0,patch_length:300000,
      patch:"@@ -1 +1 @@\n+bounded content",has_more:false,next_offset:null,
    }],
    pagination:{offset:0,has_more:false,next_offset:null},
  }),{arguments:JSON.stringify({repository:"acme/project",pull_number:12,path:"src/large.py",offset:0})});
  assert.match(sourceCapped.textContent,/源内容达到安全上限/);
  assert.match(sourceCapped.textContent,/差异不完整/);
  assert.doesNotMatch(sourceCapped.textContent,/已读完/);
  assert.doesNotMatch(sourceCapped.textContent,/Patch 已完整读取/);

  const unavailable = new GithubCardNode("section");
  h.api.renderGithubToolPreview(unavailable,"github.get_pull_request_file_patch",JSON.stringify({
    results:[{
      repository:"acme/project",pull_number:12,filename:"assets/blob.bin",
      patch_source:"unavailable",patch_available:false,source_truncated:false,
      patch_truncated:false,patch_offset:0,patch_length:0,patch:"",
      has_more:false,next_offset:null,
    }],
    pagination:{offset:0,has_more:false,next_offset:null},
  }),{arguments:JSON.stringify({repository:"acme/project",pull_number:12,path:"assets/blob.bin",offset:0})});
  assert.match(unavailable.textContent,/没有可用的文本 Patch/);
  assert.match(unavailable.textContent,/差异不完整/);
  assert.doesNotMatch(unavailable.textContent,/Patch 已完整读取/);
});


test("Commit compare renders file stats and exposes independent file-offset and commit-page actions", async () => {
  const h = githubCardHarness();
  const parent = new GithubCardNode("section");
  h.api.renderGithubToolPreview(parent,"github.compare_commits",JSON.stringify({
    results:[{
      repository:"acme/project",base:"main",head:"feature/patch",status:"ahead",
      ahead_by:2,behind_by:0,total_commits:2,files:[{
        filename:"src/auth.py",status:"modified",additions:4,deletions:1,changes:5,
        patch:"@@ -1,2 +1,5 @@\n+allow = check_access()\n-return True",
      }],
      files_has_more:true,next_file_offset:20,file_offset:0,files_only_on_first_page:true,
      files_available_on_this_page:true,url:"https://github.com/acme/project/compare/main...feature/patch",
    }],
    pagination:{page:1,per_page:100,has_more:true},
  }),{arguments:JSON.stringify({repository:"acme/project",base:"main",head:"feature/patch",page:1,file_offset:0})});
  assert.match(parent.textContent,/Commit 对比/);
  assert.match(parent.textContent,/main/);
  assert.match(parent.textContent,/feature\/patch/);
  assert.match(parent.textContent,/src\/auth\.py/);
  assert.match(parent.textContent,/allow = check_access/);
  const buttons=[];
  const collect=node=>{if(node.className==="message-tool-github-action")buttons.push(node);(node.children||[]).forEach(collect);};
  parent.children.forEach(collect);
  assert.equal(buttons.length,2);
  await buttons[0].listeners.click();
  await buttons[1].listeners.click();
  assert.ok(h.sent.some(prompt=>prompt.includes("next_file_offset")));
  assert.ok(h.sent.some(prompt=>prompt.includes("第 2 页")));
});

test("GitHub card integration renders outside tool disclosures and retains all deep-review events", () => {
  assert.ok(source.includes("const githubToolName = githubToolNameFromEvent(item.toolName);"));
  assert.ok(source.includes("renderGithubToolPreview(section,githubToolName,item.resultPreview,item);"));
  assert.ok(source.includes("message?.toolEventLimit === 36 ? 36 : 6"));
  assert.ok(!source.includes("renderGithubToolPreview(details,item.toolName,item.resultPreview)"));
});


test("production server data-shaped GitHub previews render as native cards", () => {
  const h = githubCardHarness();
  const parent = new GithubCardNode("section");
  h.api.renderGithubToolPreview(parent,"github.list_workflow_run_artifacts",JSON.stringify({
    data:[{
      repository:"acme/project",run_id:987654321,artifact_id:765,name:"server-shape.zip",
      size_in_bytes:1024,expired:false,expires_at:"2027-01-01T00:00:00Z",
      url:"https://github.com/acme/project/actions/runs/987654321",
    }],
    pagination:{page:1,per_page:10,has_more:true},
  }),{toolName:"github.list_workflow_run_artifacts",arguments:JSON.stringify({
    repository:"acme/project",run_id:987654321,page:1,
  })});
  assert.match(parent.textContent,/server-shape\.zip/);
  assert.match(parent.textContent,/1\.0 KB/);
  assert.ok(findGithubCardNode(parent,node=>node.className==="message-tool-github-action"));
  assert.ok(source.includes("Array.isArray(preview.data) ? preview.data"));
});


test("global GitHub search results expose pagination without a repository selector", async () => {
  const h = githubCardHarness();
  const parent = new GithubCardNode("section");
  h.api.renderGithubToolPreview(parent,"github.search_repositories",JSON.stringify({
    data:[{full_name:"acme/project",description:"Example repository",url:"https://github.com/acme/project"}],
    pagination:{page:1,per_page:10,has_more:true,total_count:31},
  }),{arguments:JSON.stringify({query:"chat2api",page:1})});
  const button=findGithubCardNode(parent,node=>node.className==="message-tool-github-action");
  assert.ok(button,"global search pagination must be actionable without repository metadata");
  await button.listeners.click();
  assert.match(h.sent[0],/github\.search_repositories/);
  assert.match(h.sent[0],/chat2api/);
  assert.match(h.sent[0],/第 2 页/);
});


test("GitHub account inventory cards show all rows in a page and an actionable next segment", async () => {
  const h = githubCardHarness();
  const parent = new GithubCardNode("section");
  h.api.renderGithubToolPreview(parent,"github.list_user_repositories",JSON.stringify({
    summary:{
      account_login:"wikia2",account_url:"https://github.com/wikia2",
      visible_count:65,total_count:65,public_count:65,private_count:0,
      private_access_available:true,count_complete:true,public_count_complete:true,
      private_count_complete:true,sample_truncated:false,
    },
    results:Array.from({length:50},(_,index)=>({
      full_name:"wikia2/repo-" + (index+1),private:false,language:"TypeScript",
      default_branch:"main",url:"https://github.com/wikia2/repo-" + (index+1),
    })),
    pagination:{page:1,per_page:50,has_more:true,total_count:65},
  }),{arguments:"{}"});
  assert.match(parent.textContent,/总计 65 个仓库/);
  assert.match(parent.textContent,/wikia2\/repo-50/);
  const button=findGithubCardNode(parent,node=>node.className==="message-tool-github-action");
  assert.ok(button,"the next inventory segment must be actionable");
  await button.listeners.click();
  assert.match(h.sent[0],/github\.list_user_repositories/);
  assert.match(h.sent[0],/第 2 页/);
});


test("GitHub project asset cards render stack, dependency evidence and relationship distinctions", async () => {
  const h = githubCardHarness();
  const parent = new GithubCardNode("section");
  h.api.renderGithubToolPreview(parent,"github.analyze_user_repositories",JSON.stringify({
    summary:{
      account_login:"wikia2",account_url:"https://github.com/wikia2",
      page:1,per_page:10,repositories_analyzed:1,
      analysis_scope:"根目录 README、依赖清单和 Languages API",
      note:"共同依赖不等同于项目之间存在调用关系。",
    },
    results:[{
      repository:"wikia2/chat2api",full_name:"wikia2/chat2api",
      url:"https://github.com/wikia2/chat2api",project_type:"Web 前端 / 全栈应用",
      technology_stack:["TypeScript","Next.js"],frameworks:["Next.js","React"],
      manifest:"package.json",dependencies:["next","react","qnbot"],
      internal_dependencies:["wikia2/qnbot"],shared_dependencies:["react"],
      related_repositories:["wikia2/qnbot"],readme_summary:"Project README evidence",
      analysis_confidence:"high",
    }],
    pagination:{page:1,per_page:20,has_more:true},
  }),{arguments:"{}"});
  assert.match(parent.textContent,/GitHub 项目资产分析/);
  assert.match(parent.textContent,/Web 前端/);
  assert.match(parent.textContent,/TypeScript/);
  assert.match(parent.textContent,/package\.json/);
  assert.match(parent.textContent,/next、react、qnbot/);
  assert.match(parent.textContent,/可能的仓库间依赖/);
  assert.match(parent.textContent,/共同依赖（不代表直接调用关系）/);
  assert.match(parent.textContent,/README 明确引用/);
  const button=findGithubCardNode(parent,node=>node.className==="message-tool-github-action");
  assert.ok(button,"the next project-analysis page must be actionable");
  await button.listeners.click();
  assert.match(h.sent[0],/github\.analyze_user_repositories/);
  assert.match(h.sent[0],/第 2 页/);
});




test("GitHub write tools are exposed with strict file SHA and branch validation", () => {
  const h = makeHarness({selectedPlugins:["github"]});
  const definitions = h.api.selectedPluginToolDefinitions();
  const byName = new Map(definitions.map(item => [item.name,item]));
  for (const name of [
    "github.create_file","github.update_file","github.delete_file",
    "github.create_branch","github.create_pull_request","github.update_pull_request","github.merge_pull_request",
  ]) assert.ok(byName.has(name), "missing " + name);

  const created = h.api.validatePluginToolArguments(byName.get("github.create_file"),{
    repository:"acme/project",path:"src/new.py",content:"print('hello')",message:"Add file",
  });
  assert.deepEqual(JSON.parse(JSON.stringify(created)),{
    repository:"acme/project",path:"src/new.py",message:"Add file",content:"print('hello')",
  });
  const updated = h.api.validatePluginToolArguments(byName.get("github.update_file"),{
    repository:"acme/project",path:"src/app.py",content:"print('updated')",
    message:"Update app",sha:"a".repeat(40),branch:"main",
  });
  assert.equal(updated.sha,"a".repeat(40));
  assert.equal(updated.branch,"main");
  assert.throws(() => h.api.validatePluginToolArguments(byName.get("github.update_file"),{
    repository:"acme/project",path:"src/app.py",content:"x",message:"Update",sha:"bad",
  }),/完整 blob sha/);
  assert.throws(() => h.api.validatePluginToolArguments(byName.get("github.create_file"),{
    repository:"acme/project",path:"../secret",content:"x",message:"Add",
  }),/安全的相对路径/);
  assert.throws(() => h.api.validatePluginToolArguments(byName.get("github.create_file"),{
    repository:"acme/project",path:"src/nul.py",content:"bad\u0000content",message:"Add",
  }),/UTF-8 文本/);
  assert.throws(() => h.api.validatePluginToolArguments(byName.get("github.create_branch"),{
    repository:"acme/project",branch:"bad branch",
  }),/有效分支名/);
  const branch = h.api.validatePluginToolArguments(byName.get("github.create_branch"),{
    repository:"acme/project",branch:"feature/demo",base_ref:"main",
  });
  assert.equal(branch.branch,"feature/demo");
  const pr = h.api.validatePluginToolArguments(byName.get("github.create_pull_request"),{
    repository:"acme/project",title:"Feature",head:"feature/demo",base:"main",
  });
  assert.equal(pr.draft,false);
  const updatedPr = h.api.validatePluginToolArguments(byName.get("github.update_pull_request"),{
    repository:"acme/project",pull_number:15,title:"Revised title",body:"New description",
    base:"release",maintainer_can_modify:false,
  });
  assert.equal(updatedPr.pull_number,15);
  assert.equal(updatedPr.title,"Revised title");
  assert.equal(updatedPr.base,"release");
  assert.equal(updatedPr.maintainer_can_modify,false);
  assert.throws(() => h.api.validatePluginToolArguments(byName.get("github.update_pull_request"),{
    repository:"acme/project",pull_number:15,
  }),/至少提供一个需要修改的 PR 字段/);
  const merge = h.api.validatePluginToolArguments(byName.get("github.merge_pull_request"),{
    repository:"acme/project",pull_number:12,merge_method:"squash",
  });
  assert.equal(merge.merge_method,"squash");
});



test("GitHub PR close and reopen require explicit state-change intent", async () => {
  const h = makeHarness({
    selectedPlugins:["github"],
    toolHandler:async () => ({data:[{
      operation:"updated_pull_request",repository:"acme/project",number:15,
      title:"PR title",state:"closed",draft:false,head:"feature",base:"main",
      url:"https://github.com/acme/project/pull/15",readback_verified:true,
    }]}),
  });
  const definitions=h.api.selectedPluginToolDefinitions();
  const call={name:"github.update_pull_request",arguments:{
    repository:"acme/project",pull_number:15,state:"closed",
  }};
  const blocked=await h.api.executePluginToolCall(
    call,definitions,h.assistant,new Set(),new Set(),new Set(["acme/project"]),
    new Set(),new Set(),"请修改 PR #15 的标题",
  );
  assert.equal(blocked.result.ok,false);
  assert.match(blocked.result.error,/关闭 PR 必须有用户明确且未被否定的关闭指令/);
  assert.equal(h.calls.length,0);
  const negated=await h.api.executePluginToolCall(
    call,definitions,h.assistant,new Set(),new Set(),new Set(["acme/project"]),
    new Set(),new Set(),"请修改 PR #15 的标题，不要关闭它",
  );
  assert.equal(negated.result.ok,false);
  assert.match(negated.result.error,/关闭 PR 必须有用户明确且未被否定的关闭指令/);
  assert.equal(h.calls.length,0);
  const ungroundedBase=await h.api.executePluginToolCall(
    {name:"github.update_pull_request",arguments:{repository:"acme/project",pull_number:15,base:"release"}},
    definitions,h.assistant,new Set(),new Set(),new Set(["acme/project"]),
    new Set(),new Set(),"请修改 PR #15 的目标分支",
  );
  assert.equal(ungroundedBase.result.ok,false);
  assert.match(ungroundedBase.result.error,/目标分支必须来自用户明确提供或 GitHub 分支列表结果/);
  assert.equal(h.calls.length,0);
  const allowed=await h.api.executePluginToolCall(
    call,definitions,h.assistant,new Set(),new Set(),new Set(["acme/project"]),
    new Set(),new Set(),"请关闭 PR #15",
  );
  assert.equal(allowed.result.ok,true);
  assert.equal(h.calls.length,1);
});

test("GitHub planner distinguishes explicit write intent and keeps repository permission boundaries", () => {
  const h = makeHarness({selectedPlugins:["github"]});
  const prompt = h.api.buildPluginPlannerPrompt(h.api.selectedPluginToolDefinitions(),1,0);
  assert.ok(prompt.includes("必须由用户在当前对话中明确提出"));
  assert.ok(prompt.includes("public_repo"));
  assert.ok(prompt.includes("分支保护和 GitHub Rulesets"));
  assert.ok(prompt.includes("chat2api authorized read/write tool allowlist"));
  assert.match(source,/write_authorization_required/);
  assert.match(source,/授权公开仓库写入/);
});



test("explicit GitHub write requests receive the extended server multi-round budget", () => {
  const {selectionApi} = makeHarness();
  const writeRequest = "@github 请写一个 Python 贪吃蛇，直接写进 wikia2/test-git 仓库";
  const readRequest = "@github 查看 wikia2/test-git 仓库有哪些文件";
  assert.equal(selectionApi.isGithubWriteTaskRequest(writeRequest), true);
  assert.equal(selectionApi.isGithubWriteTaskRequest("请把 Python 贪吃蛇直接写进 wikia2/test-git 仓库"), true);
  assert.equal(selectionApi.isGithubWriteTaskRequest(readRequest), false);
  assert.match(source, /extendedGithubToolBudget\s*=\s*turnPluginProviders\.includes\("github"\)\s*&&\s*\(isGithubAccountRepositoryRequest\(clean\)\s*\|\|\s*isGithubWriteTaskRequest\(clean\)\)/);
});
