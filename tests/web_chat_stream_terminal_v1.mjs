import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync("app/chat_client_v1.js", "utf8");
const recoverySource = readFileSync("app/chat_stream_recovery_v1.js", "utf8");
const assistantLimit = Number(source.match(/const MAX_ASSISTANT_MESSAGE_CHARS = (\d+);/)[1]);
const assistantNotice = JSON.parse(source.match(/const ASSISTANT_TRUNCATION_NOTICE = ("(?:\\.|[^"\\])*");/)[1]);
const limitStart = source.indexOf("  function limitAssistantText(");
const limitEnd = source.indexOf("\n  function ", limitStart + 1);
assert.ok(limitStart >= 0 && limitEnd > limitStart);
const productionLimit = vm.runInNewContext(source.slice(limitStart, limitEnd) + "\nlimitAssistantText", {
  MAX_ASSISTANT_MESSAGE_CHARS:assistantLimit, ASSISTANT_TRUNCATION_NOTICE:assistantNotice,
});

const intentStart = source.indexOf("  function pluginSelectionStorageKey(");
const intentEnd = source.indexOf("\n  function setPluginSelected(", intentStart + 1);
assert.ok(intentStart >= 0 && intentEnd > intentStart);
const intentHelper = source.slice(intentStart, intentEnd);
assert.ok(intentHelper.includes("function isGithubWriteTaskRequest("));
const replyStart = source.indexOf("  function replyVariantGroups(");
const replyEnd = source.indexOf("  function retryUserForMessage(", replyStart + 1);
assert.ok(replyStart >= 0 && replyEnd > replyStart);
const replyHelpers = source.slice(replyStart, replyEnd);
assert.ok(replyHelpers.includes("function selectedReplyMessages("));
const start = source.indexOf("  function appendDelta(");
const end = source.indexOf("  async function loadModels(", start);
assert.ok(start >= 0 && end > start);

const delta = (text) => "data: " + JSON.stringify({choices: [{delta: {content: text}}]});
const terminal = "data: [DONE]";

async function send(chunks, close = true, onCancel = () => {}, scenario = {}) {
  const conversation = {id: "conversation-test", messages: [...(scenario.history || [])]};
  const messages = [];
  const leaseOperations = [];
  let plannerCalls = 0, queued = null, completionPosts = 0, completionHistory = null;
  const pluginScenario=Boolean(scenario.serverPlugin || scenario.pluginFailure || scenario.cancelDuringClaim);
  const body = new ReadableStream({
    start(controller) {
      const encoder = new TextEncoder();
      chunks.forEach((chunk) => controller.enqueue(encoder.encode(chunk)));
      if (close) controller.close();
    },
    cancel: onCancel,
  });
  const node = {value: "", classList: {add() {}, remove() {}}, focus() {}};
  const sidebarAttributes = new Map();
  const newChatLink = {setAttribute: (name, value) => sidebarAttributes.set(name, value)};
  const context = vm.createContext({
    MAX_ASSISTANT_MESSAGE_CHARS:assistantLimit,
    ASSISTANT_TRUNCATION_NOTICE:assistantNotice,
    limitAssistantText:productionLimit,
    appendAssistantText:(assistant,value)=>{assistant.content=String(assistant.content || "")+String(value || "");},
    state: {
      webChatKeyId: "test-key", webChatScopes: ["chat", "models", "files", "audio"],
      user: {user_id: "user-a"},
      selectedModel: "test-model",
      models: [{id:"test-model",capabilities:["text"]}],
      streaming: false,
      voiceActive: false,
      selectedPlugins: pluginScenario ? ["github"] : [],
      remoteSyncReady:pluginScenario,storageKey:"user-a",
      remoteSyncInFlight:new Map(),remoteSyncTimers:new Map(),remoteSyncFingerprints:new Map(),
      recoveryInFlight: new Set(),
      conversations:[conversation],
      nativeSnapshots: new Map(),
      pendingImages: [],
      pendingImagesConversationId: "",
      pendingFiles: [],
      pendingFilesConversationId: "",
    },
    currentConversation: () => conversation,
    // Image/document attachment helpers are outside the extracted sendMessage slice.
    selectedKeyId: () => "test-key",
    selectedKeyHasScope: () => true,
    setConnection() {},
    recordClientDiagnostic() {},
    flushClientDiagnostics: async () => {},
    renderPendingImages() {},
    renderPendingFiles() {},
    showOnly() {},
    id: () => String(conversation.messages.length),
    apiJson: async () => ({user: {user_id: "user-a"}}),
    fetch: async (_url, options) => {
      completionPosts+=1;
      if (scenario.history) completionHistory = JSON.parse(options.body).messages;
      if (scenario.networkFailure) throw new Error("connection lost before headers");
      return {ok: true, body};
    },
    // Exercise the actual lease wrapper declared inside the extracted source.
    serverConversationPayload: row=>({...row,messages:row.messages.map(m=>({...m}))}),
    persistHistorySnapshot(){},
    pullConversationDelta:async()=>{},
    fetchConversationMutation: async (_url, options) => {
      const body=JSON.parse(options.body);
      if(body.plugin_start){
        queued=body.plugin_start;
        leaseOperations.push("enqueue");
        if(scenario.pluginFailure) throw new Error("atomic queue acknowledgement lost");
        if(scenario.cancelDuringClaim) context.state.abortController.abort();
        return {response:{ok:true,status:200},result:{plugin_queued:true,
          conversation:{id:conversation.id,revision:1,updatedAt:conversation.updatedAt}}};
      }
      const operation = body.operation;
      leaseOperations.push(operation);
      return {response:{ok:true},result:{
        state: operation === "claim" || operation === "renew" ? "running" : operation,
        granted:true,server_finalized:operation==="cancel",
      }};
    },
    runAutonomousPluginToolLoop: async (_messages,assistant) => {
      plannerCalls += 1;
      assistant.toolEvents.push({callId:"plugin-call",status:"completed"});
      throw new Error("planner interrupted");
    },
    toast: (message) => messages.push(message),
    $: (name) => name === "newChatButton" ? newChatLink : node,
    autoTitle() {},
    saveHistory() {},
    resizeComposer() {},
    renderAll() {},
    renderMessages() {},
    AbortController,
    TextDecoder,
    // The production client now requires the recovery module before sending.
    // Keep the stream-terminal unit test isolated from its separate polling lifecycle.
    window: {
      clearTimeout() {},
      setTimeout() { return 0; },
      setInterval() { return 1; },
      clearInterval() {},
      Chat2APIStreamRecoveryV1: {
        createRequestId: () => "req_request_test",
        create: () => ({resume: async () => ({status: "recovery_timeout", terminal: false})}),
      },
    },
  });
  // Keep the separate native-content sidecar out of this generation-stream test.
  const sendSource = intentHelper + "\n" + replyHelpers + "\n" + source.slice(start, end).replace("      void streamNativeContent(requestId);\n", "");
  assert.ok(!sendSource.includes("void streamNativeContent(requestId);"));
  const sendMessage = vm.runInContext(sendSource + "\nsendMessage", context);
  await sendMessage(pluginScenario ? "检查 GitHub PR #123 的 CI 状态和失败记录" : "test question");
  assert.equal(sidebarAttributes.get("aria-disabled"), "false",
    "ordinary generation must leave the new-chat link available");
  // The production client deliberately starts recovery without blocking sendMessage.
  // Let its Promise chain settle before asserting the user-visible recovery notice.
  await new Promise((resolve) => setImmediate(resolve));
  return {
    messages,
    replies: conversation.messages.filter(({role}) => role === "assistant").map(({content}) => content),
    locked: body.locked,
    ...(scenario.history ? {completionHistory} : {}),
    ...(scenario.captureTerminalStatus ? {terminalStatus:conversation.messages.at(-1)?.recoveryStatus} : {}),
    ...(scenario.networkFailure || pluginScenario ? {
      pending:conversation.messages.find(row=>row.role==="assistant")?.pending,
      status:conversation.messages.find(row=>row.role==="assistant")?.recoveryStatus,
      leaseOperations,
      plannerCalls,
      ...(pluginScenario ? {queued,completionPosts} : {}),
    } : {}),
  };
}

test("send uses only the selected earlier reply in the completion history", async () => {
  const history = [
    {id:"old-user",role:"user",content:"earlier question",selectedReplyId:"original"},
    {id:"original",role:"assistant",content:"selected answer"},
    {id:"regenerated",role:"assistant",content:"unselected retry",retryOf:"old-user"},
  ];
  const result = await send([delta("new answer")+"\n\n"+terminal+"\n\n"],true,()=>{}, {history});
  assert.deepEqual(result.messages, []);
  assert.deepEqual(result.completionHistory.map(({role,content})=>[role,content]), [
    ["user","earlier question"], ["assistant","selected answer"], ["user",[{type:"text",text:"test question"}]],
  ]);
  assert.deepEqual(result.replies, ["selected answer","unselected retry","new answer"]);
});

test("a server fallback closes delivery without claiming assistant completion", async () => {
  const trailer = (requestId, serverGenerated = true) => "data: " + JSON.stringify({
    choices:[{delta:{},finish_reason:"stop"}],
    chat2api:{request_id:requestId,fallback:{kind:"worker_failed",server_generated:serverGenerated}}
  });
  const run = async frame => send([delta("请求中断，请重试")+"\n\n"+frame+"\n\n"+terminal+"\n\n"],
    true,()=>{},{captureTerminalStatus:true});
  const failed = await run(trailer("req_request_test"));
  assert.equal(failed.terminalStatus,"error");
  assert.deepEqual(failed.replies,["请求中断，请重试"]);
  assert.equal((await run(trailer("req_another_test"))).terminalStatus,"completed");
  assert.equal((await run(trailer("req_request_test",false))).terminalStatus,"completed");
});

test("retains authoritative cancel and stall states when the live stream ends", async () => {
  for (const [name, payload, status] of [
    ["delivery.cancelled", {partial_text:"partial"}, "cancelled"],
    ["delivery.stalled", {partial_text:"partial"}, "stalled"],
    ["recovery.stalled", {partial_text:"partial", status:"stalled"}, "stalled"],
    ["recovery.terminal", {partial_text:"partial", status:"error"}, "error"],
    ["recovery.terminal", {partial_text:"partial", status:"unexpected"}, "error"],
    ["recovery.terminal", {response_text:"verified", status:"completed"}, "completed"],
  ]) {
    const frame = "event: " + name + "\ndata: " + JSON.stringify(payload) + "\n\n";
    const result = await send([frame + terminal + "\n\n"], true, () => {},
      {captureTerminalStatus:true});
    assert.equal(result.terminalStatus, status, name);
    assert.deepEqual(result.replies, [status === "completed" ? "verified" : "partial"]);
  }
});

test("failed or unfinished assistant rows are not forwarded in the next model context", async () => {
  const history = [
    {id:"prior-user",role:"user",content:"previous question"},
    {id:"failed",role:"assistant",content:"请重试 · incomplete preview",recoveryStatus:"error"},
    {id:"stalled",role:"assistant",content:"unfinished work",recoveryStatus:"stalled"},
    {id:"cancelled",role:"assistant",content:"cancelled work",recoveryStatus:"cancelled"},
    {id:"complete",role:"assistant",content:"verified answer",recoveryStatus:"completed"},
  ];
  const result = await send([delta("new answer")+"\n\n"+terminal+"\n\n"],true,()=>{},{history});
  assert.deepEqual(result.completionHistory.map(({role,content})=>[role,content]),[
    ["user","previous question"],["assistant","verified answer"],["user",[{type:"text",text:"test question"}]],
  ]);
  assert.ok(result.replies.includes("请重试 · incomplete preview"),"failed replies stay visible in local history");
});

test("provides a fallback for in-band server errors and preserves delivered content", async () => {
  const error = 'data: {"error":{"type":"timeout_error","message":"Timed out waiting for ChatGPT"}}';
  const fallback = "本次请求暂时未能完成。你的消息已保留，请稍后重试；无需切换 API Key 或 Worker。";
  for (const replies of [[], ["partial"]]) {
    const chunks = [...replies.map((text) => delta(text) + "\n\n"), error + "\n\n" + terminal + "\n\n"];
    let cancelled = false;
    const result = await send(chunks, false, () => {
      cancelled = true;
      throw new Error("cancellation failed");
    });
    assert.deepEqual(result, {
      messages: ["请求未能完成：Timed out waiting for ChatGPT"],
      replies: replies.length ? [replies[0] + "\n\n" + fallback] : [fallback],
      locked: false,
    });
    assert.equal(cancelled, true);
  }
});

test("accepts CRLF separators split across chunks and releases the response on DONE", async () => {
  let cancelled = false;
  const result = await send([delta("完整回复") + "\r\n\r", "\n" + terminal + "\r", "\n\r\n"], false, () => {
    cancelled = true;
  });
  assert.deepEqual(result, {messages: [], replies: ["完整回复"], locked: false});
  assert.equal(cancelled, false);
});

test("reports truncation even without content or with an unframed DONE marker", async () => {
  const warning = "连接已结束但未收到流结束标记；请求状态：恢复超时";
  assert.deepEqual(await send([]), {messages: [warning], replies: [""], locked: false});
  assert.deepEqual(await send([delta("partial") + "\n\n" + terminal]),
    {messages: [warning], replies: ["partial"], locked: false});
  assert.deepEqual(await send([terminal + "\n\n"]),
    {messages: ["文本为空，正在等待原生内容归档。"], replies: [""], locked: false});
});


test("does not advance the durable SSE cursor on malformed or empty unknown frames", () => {
  const start = source.indexOf("  function consumeSseFrame(");
  const end = source.indexOf("  function recoveryStatusLabel(",start);
  assert.ok(start >= 0 && end > start);
  const parser = vm.runInNewContext(
    source.slice(start,end) + "\nconsumeSseFrame",
    {
      appendDelta:(assistant,value)=>{assistant.content += String(value || "");},
      limitAssistantText:productionLimit,
      Number,JSON,Array,String,Object,
    },
  );
  const assistant = {content:"",lastEventId:7};
  assert.equal(parser("id: 999\nevent: delivery.delta\ndata: {not-json\n\n",assistant),false);
  assert.equal(assistant.lastEventId,7,
    "a malformed JSON frame must not poison the persisted replay cursor");
  assert.equal(parser("id: 888\nevent: unknown.heartbeat\n\n",assistant),false);
  assert.equal(assistant.lastEventId,7,
    "unknown empty frames must not silently skip valid events");
  assert.equal(parser("id: 8\nevent: delivery.delta\ndata: {\"delta\":\"hello\"}\n\n",assistant),false);
  assert.equal(assistant.lastEventId,8);
  assert.equal(assistant.content,"hello");
  assert.equal(parser("id: 9\nevent: cursor\n\n",assistant),false);
  assert.equal(assistant.lastEventId,9,
    "explicit cursor-only heartbeats can safely advance after validation");
  assert.equal(parser(
    "id: 10\nevent: recovery.delta\ndata: " +
      JSON.stringify({delta:" resumed",offset:5,partial_text_unverified:true}) + "\n\n",
    assistant,
  ),false);
  assert.equal(assistant.content,"hello resumed");
  assert.equal(assistant.lastEventId,10);
  assert.equal(parser(
    "id: 10\nevent: recovery.delta\ndata: " +
      JSON.stringify({delta:" resumed",offset:5,partial_text_unverified:true}) + "\n\n",
    assistant,
  ),false);
  assert.equal(assistant.content,"hello resumed",
    "duplicate replay cursors must not append the same Worker delta twice");
  assert.equal(assistant.lastEventId,10);
  const restoredWithoutCursor = {content:"hello resumed",lastEventId:0};
  assert.equal(parser(
    "id: 10\nevent: recovery.delta\ndata: " +
      JSON.stringify({delta:" resumed",offset:5,partial_text_unverified:true}) + "\n\n",
    restoredWithoutCursor,
  ),false);
  assert.equal(restoredWithoutCursor.content,"hello resumed",
    "UTF-16 offsets must prevent duplicate provisional text after cursor loss");
  assert.equal(parser(
    "id: 11\nevent: delivery.delta\ndata: " +
      JSON.stringify({delta:"authoritative final answer"}) + "\n\n",
    assistant,
  ),false);
  assert.equal(assistant.content,"authoritative final answer",
    "the canonical final delivery must replace unverified recovery text");
  assert.equal(assistant.provisionalRecoveryText,false);
  const resetAssistant = {content:"",lastEventId:0};
  assert.equal(parser(
    "id: 13\nevent: replay.reset\ndata: " +
      JSON.stringify({
        status:"running",partial_text:"recovered prefix",
        partial_text_unverified:true,
      }) + "\n\n",
    resetAssistant,
  ),false);
  assert.equal(resetAssistant.content,"recovered prefix");
  assert.equal(resetAssistant.provisionalRecoveryText,true);
  const fallbackResetAssistant = {content:"",lastEventId:0};
  assert.equal(parser(
    "id: 14\nevent: replay.reset\ndata: " +
      JSON.stringify({
        status:"error",terminal:true,
        fallback_text:"Worker unavailable; retry later",
        fallback_text_available:true,
      }) + "\n\n",
    fallbackResetAssistant,
  ),true);
  assert.equal(fallbackResetAssistant.content,"Worker unavailable; retry later");
  const fallbackTerminalAssistant = {content:"",lastEventId:0};
  assert.equal(parser(
    "id: 15\nevent: recovery.terminal\ndata: " +
      JSON.stringify({
        status:"error",terminal:true,
        fallback_text:"Worker unavailable; retry later",
        fallback_text_available:true,
      }) + "\n\n",
    fallbackTerminalAssistant,
  ),true);
  assert.equal(fallbackTerminalAssistant.content,"Worker unavailable; retry later");
  assert.equal(parser("id: 12\ndata: [DONE]\n\n",assistant),true);
  assert.equal(assistant.lastEventId,12);
  const alreadyDelivered = {content:"authoritative answer",lastEventId:5};
  assert.equal(parser(
    "data: " + JSON.stringify({choices:[{delta:{chat2api_event_id:10}}]}) + "\n\n",
    alreadyDelivered,
  ),false);
  assert.equal(alreadyDelivered.lastEventId,10);
  assert.equal(parser(
    "id: 8\nevent: delivery.delta\ndata: " +
      JSON.stringify({delta:"authoritative answer"}) + "\n\n",
    alreadyDelivered,
  ),false);
  assert.equal(alreadyDelivered.content,"authoritative answer",
    "a replay after an idempotent terminal send must not duplicate the final answer");
});

test("preserves request-scoped tool calls and results as safe presentation state", () => {
  const start = source.indexOf("  function appendDelta(");
  const end = source.indexOf("  function recoveryStatusLabel(", start);
  assert.ok(start >= 0 && end > start);
  let saved = 0;
  const document = {
    createElement(tag) {
      return {
        tag, className: "", textContent: "", open: false, children: [],
        appendChild(child) { this.children.push(child); },
        append(...children) { this.children.push(...children); },
      };
    },
  };
  const referenceStart = source.indexOf("  function cleanToolReferenceText(");
  const referenceEnd = source.indexOf("  function normalizeToolEvents(", referenceStart);
  assert.ok(referenceStart >= 0 && referenceEnd > referenceStart);
  const context = vm.createContext({
    saveHistory() { saved += 1; }, document, URL,
    MAX_ASSISTANT_MESSAGE_CHARS:assistantLimit,
    ASSISTANT_TRUNCATION_NOTICE:assistantNotice,
    limitAssistantText:productionLimit,
    appendAssistantText:(assistant,value)=>{assistant.content=String(assistant.content || "")+String(value || "");},
    safeToolName(value) { return String(value || "tool").slice(0,80); },
  });
  const api = vm.runInContext(
    source.slice(referenceStart, referenceEnd) + "\n" + source.slice(start, end)
      + "\n({applyToolEvent,consumeSseFrame,renderToolActivity,renderStandaloneMessageReferences})",
    context,
  );
  const assistant = {content: "", toolEvents: []};
  const frame = (tool) => "data: " + JSON.stringify({
    choices: [{delta: {chat2api_tool: tool}}],
  }) + "\n\n";

  assert.equal(api.consumeSseFrame(frame({
    phase: "call", tool_name: "browser.search", call_id: "call-123",
    status: "running", arguments: '{"query":"test"}',
    references: [
      {id:"turn0search0",url:"https://docs.python.org/3/library/",title:"Python docs",snippet:"Official reference"},
      {url:"javascript:alert(1)",title:"Unsafe"},
      {url:"https://127.0.0.1/private",title:"Private"},
    ],
  }), assistant), false);
  assert.equal(assistant.toolEvents.length, 1);
  assert.equal(assistant.toolEvents[0].status, "running");
  assert.deepEqual(JSON.parse(JSON.stringify(assistant.toolEvents[0].references)), [{
    id:"turn0search0",url:"https://docs.python.org/3/library/",title:"Python docs",snippet:"Official reference",
  }]);

  api.consumeSseFrame(frame({
    phase: "call", tool_name: "browser.search", call_id: "call-123",
    status: "completed", arguments: '{"query":"test"}',
  }), assistant);
  api.consumeSseFrame(frame({
    phase: "result", tool_name: "browser.search", call_id: "call-123",
    result_id: "result-123", status: "completed",
    output: "<img src=x onerror=alert(1)>",
  }), assistant);

  assert.equal(assistant.toolEvents.length, 1);
  assert.equal(assistant.toolEvents[0].status, "completed");
  assert.equal(assistant.toolEvents[0].output, "<img src=x onerror=alert(1)>");
  assert.ok(saved >= 3);

  const body = {children: [], appendChild(child) { this.children.push(child); }};
  api.renderToolActivity(body, assistant);
  assert.equal(body.children.length, 1);
  const status = body.children[0].children[0];
  assert.equal(status.tag, "div");
  assert.equal(status.className, "message-tool-event-status");
  assert.equal(status.textContent, "browser · 插件调用 · 已完成");
  assert.equal(body.children[0].children.some(node => node.tag === "pre"), false,
    "raw provider output must never be rendered as chat content");
  assert.equal(body.children[0].children.some(node =>
    node.textContent === "<img src=x onerror=alert(1)>"), false);
  const referenceBox = body.children[0].children.find(node => node.className === "message-tool-references");
  assert.ok(referenceBox);
  const referenceLink = referenceBox.children.find(node => node.tag === "a");
  assert.equal(referenceLink.href, "https://docs.python.org/3/library/");
  assert.equal(referenceLink.children[0].textContent, "[1] Python docs");
  assert.equal(referenceLink.rel, "noopener noreferrer nofollow");
  assert.equal(referenceLink.referrerPolicy, "no-referrer");

  // A valid source can have a primary marker on the message and a second
  // marker on a tool event (e.g. retained at different times by history).
  // These are one normalized URL, not two distinct numbered sources.
  const aliasAssistant = {
    role:"assistant", pending:false, recoveryStatus:"completed",
    references:[{id:"turn0search0",ids:["turn0search0","turn0search1"],
      url:"https://docs.python.org/3/library/",title:"Python docs"}],
    toolEvents:[{toolName:"browser.search",callId:"call-alias",status:"completed",
      references:[{id:"turn0search1",url:"https://docs.python.org/3/library/",title:"Python docs"}]}],
  };
  const aliasBody={children:[],appendChild(child){this.children.push(child);}};
  api.renderToolActivity(aliasBody,aliasAssistant);
  api.renderStandaloneMessageReferences(aliasBody,aliasAssistant);
  const linksIn=node=>[...(node.tag==="a"?[node]:[]),...(node.children||[]).flatMap(linksIn)];
  assert.deepEqual(linksIn(aliasBody).map(link=>[link.href,link.children[0].textContent]),[
    ["https://docs.python.org/3/library/","[1] Python docs"],
  ],"an exact URL under two valid marker IDs must be one numbered source card");
  // Distinct validated sources remain distinct and use canonical numbering,
  // while an ID on a conflicting URL cannot borrow another source's number.
  aliasAssistant.references.push({id:"turn0search2",url:"https://docs.python.org/3/tutorial/",title:"Tutorial"});
  const distinctBody={children:[],appendChild(child){this.children.push(child);}};
  api.renderToolActivity(distinctBody,aliasAssistant);
  api.renderStandaloneMessageReferences(distinctBody,aliasAssistant);
  assert.deepEqual(linksIn(distinctBody).map(link=>[link.href,link.children[0].textContent]),[
    ["https://docs.python.org/3/library/","[1] Python docs"],
    ["https://docs.python.org/3/tutorial/","[2] Tutorial"],
  ]);
  const conflictingBody={children:[],appendChild(child){this.children.push(child);}};
  api.renderToolActivity(conflictingBody,{...aliasAssistant,toolEvents:[
    {...aliasAssistant.toolEvents[0],references:[
      {id:"turn0search0",url:"https://docs.python.org/3/other/",title:"Different source"},
    ]},
  ]});
  assert.equal(linksIn(conflictingBody)[0].children[0].textContent,"Different source",
    "a conflicting ID on a different URL cannot borrow the canonical number");

  const replayAssistant = {content:"",lastEventId:0,toolEvents:[]};
  assert.equal(api.consumeSseFrame([
    "id: 41", "event: delivery.delta", 'data: {"delta":"replayed"}',
  ].join("\n"), replayAssistant), false);
  assert.equal(replayAssistant.content, "replayed");
  assert.equal(replayAssistant.lastEventId, 41);
  assert.equal(api.consumeSseFrame([
    "id: 42", "event: delivery.completed", 'data: {"text_chars":8}',
  ].join("\n"), replayAssistant), true);
  assert.equal(replayAssistant.replayTerminalStatus, "completed");
  assert.equal(replayAssistant.lastEventId, 42);
});


test("normalizes persisted tool events without accepting unsafe IDs or control characters", () => {
  const start = source.indexOf("  function safeToolName(");
  const end = source.indexOf("  function normalizeConversationRow(", start);
  assert.ok(start >= 0 && end > start);
  const statusStart = source.indexOf("  function normalizeToolStatus(");
  const statusEnd = source.indexOf("  function applyToolEvent(", statusStart);
  assert.ok(statusStart >= 0 && statusEnd > statusStart);
  const normalizeToolStatus = vm.runInContext(
    source.slice(statusStart, statusEnd) + "\nnormalizeToolStatus",
    vm.createContext({}),
  );
  const context = vm.createContext({URL, normalizeToolStatus});
  const normalizeToolEvents = vm.runInContext(
    source.slice(start, end) + "\nnormalizeToolEvents",
    context,
  );
  const rows = normalizeToolEvents([{
    toolName: "browser.search" + String.fromCharCode(10) + "<script>",
    callId: "call-123",
    resultId: "result-123",
    status: "completed",
    arguments: "x".repeat(3000),
    output: "ok",
    references: [
      {url:"https://docs.python.org/3/library/",title:"Python docs",snippet:"Reference"},
      {url:"javascript:alert(1)",title:"Unsafe"},
    ],
  }, {
    toolName: "forged", callId: "bad id", status: "completed",
  }], "assistant");
  assert.equal(rows.length, 1);
  assert.equal(rows[0].toolName.includes(String.fromCharCode(10)), false);
  assert.equal(rows[0].arguments.length, 1200);
  assert.equal(rows[0].references.length, 1);
  assert.equal(rows[0].references[0].url, "https://docs.python.org/3/library/");
  assert.deepEqual(JSON.parse(JSON.stringify(normalizeToolEvents(rows, "user"))), []);
});



test("keeps nonterminal recovery-unavailable turns pending for a later retry", async () => {
  const start = source.indexOf("  async function recoverPendingMessage(");
  const end = source.indexOf("  function assistantMessageForRequest(", start);
  assert.ok(start >= 0 && end > start);

  const conversation = {id:"conversation-recovery",messages:[],updatedAt:""};
  const assistant = {
    id:"message-recovery",role:"assistant",requestId:"req_12345678",
    pending:true,content:"partial",lastEventId:0,
  };
  conversation.messages.push(assistant);
  const context = vm.createContext({
    state:{recoveryInFlight:new Set(),conversations:[conversation]},
    MAX_ASSISTANT_MESSAGE_CHARS:assistantLimit,
    ASSISTANT_TRUNCATION_NOTICE:assistantNotice,
    limitAssistantText:productionLimit,
    currentConversation:() => conversation,
    makeRecoveryController:() => null,
    saveHistory() {},
    renderMessages() {},
    resizeComposer() {},
    applyMessageReferences() {},
  });
  const recover = vm.runInContext(
    source.slice(start,end) + "\nrecoverPendingMessage",
    context,
  );

  const missingTransport = await recover(conversation,assistant);
  assert.equal(missingTransport.status,"recovery_unavailable");
  assert.equal(assistant.pending,true);
  assert.equal(assistant.recoveryStatus,"recovery_unavailable");

  const laterController = {
    replay:async () => ({status:"replay_unavailable",terminal:false}),
    resume:async () => ({status:"recovery_unavailable",terminal:false}),
  };
  const unavailable = await recover(conversation,assistant,laterController);
  assert.equal(unavailable.status,"recovery_unavailable");
  assert.equal(assistant.pending,true);
  assert.equal(assistant.recoveryStatus,"recovery_unavailable");
  assert.equal(context.state.recoveryInFlight.size,0);
});



test("hydrates the authoritative answer snapshot after a replay terminal marker", async () => {
  const start = source.indexOf("  async function recoverPendingMessage(");
  const end = source.indexOf("  function assistantMessageForRequest(", start);
  assert.ok(start >= 0 && end > start);

  const conversation = {id:"conversation-terminal",messages:[],updatedAt:""};
  const assistant = {
    id:"message-terminal",role:"assistant",requestId:"req_87654321",
    pending:true,content:"",lastEventId:0,
  };
  let snapshotCalls = 0;
  conversation.messages.push(assistant);
  const context = vm.createContext({
    state:{recoveryInFlight:new Set(),conversations:[conversation]},
    MAX_ASSISTANT_MESSAGE_CHARS:assistantLimit,
    ASSISTANT_TRUNCATION_NOTICE:assistantNotice,
    limitAssistantText:productionLimit,
    currentConversation:() => conversation,
    makeRecoveryController:() => null,
    saveHistory() {},
    renderMessages() {},
    resizeComposer() {},
    applyMessageReferences() {},
  });
  const recover = vm.runInContext(
    source.slice(start,end) + "\nrecoverPendingMessage",
    context,
  );
  const controller = {
    replay:async () => ({status:"completed",terminal:true,active:false}),
    resume:async () => {
      snapshotCalls += 1;
      return {
        status:"completed",terminal:true,active:false,
        response_text:"完整的最终回复",
        references:[],
      };
    },
  };

  const result = await recover(conversation,assistant,controller);
  assert.equal(snapshotCalls,1);
  assert.equal(result.status,"completed");
  assert.equal(assistant.pending,false);
  assert.equal(assistant.content,"完整的最终回复");
});



test("bounds a stalled same-origin cancellation handshake", async () => {
  const context = vm.createContext({
    window:{},
    AbortController,
    setTimeout,
    clearTimeout,
  });
  const api = vm.runInContext(
    recoverySource + "\nwindow.Chat2APIStreamRecoveryV1",
    context,
  );
  const controller = api.create({
    AbortController,
    cancelTimeoutMs:25,
    fetcher:(_url,options) => new Promise((_resolve,reject) => {
      options.signal.addEventListener("abort",() => {
        const error = new Error("cancel transport timed out");
        error.name = "AbortError";
        reject(error);
      },{once:true});
    }),
  });
  const result = await controller.cancel({
    request_id:"req_cancel_test123",
    assistant_message_id:"message_cancel_123",
  });
  assert.equal(result.status,"cancel_unavailable");
  assert.equal(result.cancel_requested,false);
  assert.equal(result.terminal,false);
});


test("cross-device conversation merge never revives terminal requests from stale pending snapshots", () => {
  const extractFunction = name => {
    const start = source.indexOf("  function " + name + "(");
    assert.ok(start >= 0, "missing " + name);
    const next = source.slice(start + 1).search(/\n  (?:(?:async )?function |class )/);
    return source.slice(start, next < 0 ? source.length : start + 1 + next);
  };
  const context = vm.createContext({
    MAX_MESSAGES:100,
    normalizeToolReferences:value => Array.isArray(value) ? value : [],
  });
  const merge = vm.runInNewContext([
    extractFunction("toolActivityWeight"),
    extractFunction("messageContentWeight"),
    extractFunction("messageBodyWeight"),
    extractFunction("mergeConversation"),
    "mergeConversation",
  ].join("\n"),context);

  const stalled = merge({
    id:"conversation",updatedAt:"2026-11-23T10:00:00.000Z",serverRevision:4,
    messages:[{
      id:"assistant-1",role:"assistant",content:"partial",pending:false,
      recoveryStatus:"stalled",toolEvents:[],createdAt:"2026-11-23T09:00:00.000Z",
    }],
  },{
    id:"conversation",updatedAt:"2026-11-23T10:01:00.000Z",
    messages:[{
      id:"assistant-1",role:"assistant",content:"partial answer recovered from another device",
      pending:true,recoveryStatus:"recovery_pending",
      toolEvents:[{status:"running",arguments:"longer tool state"}],
      createdAt:"2026-11-23T09:00:00.000Z",
    }],
  }).messages[0];
  assert.equal(stalled.pending,false);
  assert.equal(stalled.recoveryStatus,"stalled");
  assert.equal(stalled.content,"partial answer recovered from another device");
  assert.equal(stalled.toolEvents.length,1);

  const cancelled = merge({
    id:"conversation",updatedAt:"2026-11-23T10:01:00.000Z",serverRevision:5,
    messages:[{
      id:"assistant-2",role:"assistant",content:"a longer partial answer from server",
      pending:true,recoveryStatus:"recovery_pending",
      toolEvents:[{status:"completed",output:"authoritative tool result"}],
      createdAt:"2026-11-23T09:02:00.000Z",
    }],
  },{
    id:"conversation",updatedAt:"2026-11-23T10:02:00.000Z",
    messages:[{
      id:"assistant-2",role:"assistant",content:"partial",
      pending:false,recoveryStatus:"cancelled",toolEvents:[],
      createdAt:"2026-11-23T09:02:00.000Z",
    }],
  }).messages[0];
  assert.equal(cancelled.pending,false);
  assert.equal(cancelled.recoveryStatus,"cancelled");
  assert.equal(cancelled.content,"a longer partial answer from server");
  assert.equal(cancelled.toolEvents[0].output,"authoritative tool result");

  const completed = merge({
    id:"conversation",updatedAt:"2026-11-23T10:00:00.000Z",serverRevision:6,
    messages:[{
      id:"assistant-3",role:"assistant",content:"authoritative final answer",
      pending:false,recoveryStatus:"completed",toolEvents:[],
      createdAt:"2026-11-23T09:03:00.000Z",
    }],
  },{
    id:"conversation",updatedAt:"2026-11-23T10:03:00.000Z",
    messages:[{
      id:"assistant-3",role:"assistant",content:"stale pending text that is longer than final",
      pending:true,recoveryStatus:"recovery_pending",
      toolEvents:[{status:"completed",output:"late tool observation"}],
      createdAt:"2026-11-23T09:03:00.000Z",
    }],
  }).messages[0];
  assert.equal(completed.pending,false);
  assert.equal(completed.recoveryStatus,"completed");
  assert.equal(completed.content,"authoritative final answer");
  assert.equal(completed.toolEvents[0].output,"late tool observation");

  const localCompleted = merge({
    id:"conversation",updatedAt:"2026-11-23T10:00:00.000Z",serverRevision:7,
    messages:[{
      id:"assistant-4",role:"assistant",content:"the full server-side partial response is longer",
      pending:false,recoveryStatus:"stalled",toolEvents:[],
      createdAt:"2026-11-23T09:04:00.000Z",
    }],
  },{
    id:"conversation",updatedAt:"2026-11-23T10:04:00.000Z",
    messages:[{
      id:"assistant-4",role:"assistant",content:"short local cache copy",
      pending:false,recoveryStatus:"completed",toolEvents:[],
      createdAt:"2026-11-23T09:04:00.000Z",
    }],
  }).messages[0];
  assert.equal(localCompleted.pending,false);
  assert.equal(localCompleted.recoveryStatus,"completed");
  assert.equal(localCompleted.content,"the full server-side partial response is longer");
});


test("reconnects an interrupted native-content sidecar and receives its terminal marker", async () => {
  const start = source.indexOf("  async function streamNativeContent(");
  const end = source.indexOf("  async function hydrateNativeSnapshots(", start);
  assert.ok(start >= 0 && end > start);

  let fetchCalls = 0, refreshCalls = 0, snapshotFrames = 0;
  const encoder = new TextEncoder();
  let interruptedChunkDelivered = false;
  const interruptedBody = new ReadableStream({
    pull(controller) {
      if (!interruptedChunkDelivered) {
        interruptedChunkDelivered = true;
        controller.enqueue(encoder.encode("event: native.snapshot\ndata: {}\n\n"));
        return;
      }
      controller.error(new Error("simulated network interruption"));
    },
  });
  const terminalBody = new ReadableStream({
    start(controller) {
      controller.enqueue(encoder.encode("event: native.end\ndata: {}\n\n"));
      controller.close();
    },
  });
  const context = vm.createContext({
    state:{nativeStreams:new Map()},
    AbortController, TextDecoder, TextEncoder, ReadableStream,
    encodeURIComponent,
    fetch:async (_url,options) => {
      assert.equal(options.credentials,"same-origin");
      fetchCalls += 1;
      return fetchCalls === 1
        ? {ok:true,status:200,body:interruptedBody}
        : {ok:true,status:200,body:terminalBody};
    },
    consumeNativeSseFrame(frame) {
      if (frame.includes("native.snapshot")) snapshotFrames += 1;
      return frame.includes("event: native.end");
    },
    refreshNativeSnapshot:async () => { refreshCalls += 1; return true; },
    window:{setTimeout(callback) { callback(); return 0; }},
  });
  const stream = vm.runInNewContext(
    source.slice(start,end) + "\nstreamNativeContent",
    context,
  );
  await stream("req_native_reconnect");
  assert.equal(fetchCalls,2);
  assert.equal(snapshotFrames,1);
  assert.ok(refreshCalls >= 2);
  assert.equal(context.state.nativeStreams.size,0);
});

test("does not retry a native-content sidecar after an owner/auth 404", async () => {
  const start = source.indexOf("  async function streamNativeContent(");
  const end = source.indexOf("  async function hydrateNativeSnapshots(", start);
  let fetchCalls = 0;
  const context = vm.createContext({
    state:{nativeStreams:new Map()},
    AbortController, TextDecoder, encodeURIComponent,
    fetch:async () => { fetchCalls += 1; return {ok:false,status:404,body:null}; },
    consumeNativeSseFrame:() => false,
    refreshNativeSnapshot:async () => false,
    window:{setTimeout(callback) { callback(); return 0; }},
  });
  const stream = vm.runInNewContext(source.slice(start,end) + "\nstreamNativeContent",context);
  await stream("req_native_missing");
  assert.equal(fetchCalls,1);
  assert.equal(context.state.nativeStreams.size,0);
});


test("keeps the reader anchored unless the viewport is already near the bottom", () => {
  const start = source.indexOf("  function shouldAutoScroll(");
  const end = source.indexOf("  function renderMessages(", start);
  assert.ok(start >= 0 && end > start);
  const shouldAutoScroll = vm.runInNewContext(
    source.slice(start,end) + "\nshouldAutoScroll",
    vm.createContext({}),
  );
  const viewport = {scrollHeight:1800,scrollTop:220,clientHeight:600};
  assert.equal(shouldAutoScroll(viewport),false);
  viewport.scrollTop = 1110;
  assert.equal(shouldAutoScroll(viewport),true);
  viewport.scrollTop = 1080;
  assert.equal(shouldAutoScroll(viewport),false);
});


test("persists longer assistant responses while keeping user and local-cache bounds", () => {
  const extractFunction = name => {
    const start = source.indexOf("  function " + name + "(");
    assert.ok(start >= 0, "missing " + name);
    const next = source.slice(start + 1).search(/\n  (?:(?:async )?function |class )/);
    return source.slice(start, next < 0 ? source.length : start + 1 + next);
  };
  const context = vm.createContext({
    MAX_ASSISTANT_MESSAGE_CHARS:assistantLimit,
    MAX_USER_MESSAGE_CHARS:8000,
    ASSISTANT_TRUNCATION_NOTICE:assistantNotice,
  });
  const helpers = vm.runInNewContext([
    extractFunction("limitAssistantText"),
    extractFunction("appendAssistantText"),
    extractFunction("normalizeMessageContent"),
    extractFunction("appendDelta"),
    "({limitAssistantText,normalizeMessageContent,appendDelta})",
  ].join("\n"),context);

  assert.equal(helpers.normalizeMessageContent("a".repeat(20000),"assistant").length,20000);
  assert.equal(helpers.normalizeMessageContent("u".repeat(9000),"user").length,8000);
  assert.equal(helpers.normalizeMessageContent("a".repeat(20000),"assistant",8000).length,8000);

  const longReply = "长".repeat(200000);
  assert.equal(helpers.limitAssistantText(longReply),longReply,
    "200k-character Worker replies must survive the Web Chat client limit");

  const truncated = helpers.limitAssistantText("a".repeat(300000));
  assert.equal(truncated.length,256000);
  assert.ok(truncated.includes("后续内容未保存"));

  const assistant = {content:""};
  helpers.appendDelta(assistant,"a".repeat(200000));
  helpers.appendDelta(assistant,"b".repeat(100000));
  assert.equal(assistant.content.length,256000);
  assert.ok(assistant.content.includes("后续内容未保存"));
});


test("a POST transport failure before headers retains the durable request for recovery", async () => {
  const result = await send([],true,()=>{},{networkFailure:true});
  assert.equal(result.pending,true);
  assert.equal(result.status,"recovery_timeout");
  assert.equal(result.replies.length,1);
});

test("selected plugin sends a single atomic queue mutation and no browser planner or completion", async () => {
  const result = await send([],true,()=>{},{serverPlugin:true});
  assert.equal(result.pending,true);
  assert.equal(result.status,"tool_planning");
  assert.deepEqual(result.leaseOperations,["enqueue"]);
  assert.deepEqual(result.queued.providers,["github"]);
  assert.equal(result.plannerCalls,0);
  assert.equal(result.completionPosts,0);
});

test("lost plugin queue ACK preserves pending turn without replaying it", async () => {
  const result = await send([],true,()=>{},{pluginFailure:true});
  assert.equal(result.pending,true);
  assert.equal(result.status,"tool_planning");
  assert.deepEqual(result.leaseOperations,["enqueue"]);
  assert.equal(result.completionPosts,0);
  assert.match(result.messages.join(" "),/提交状态待确认/);
});

test("stop during atomic queue submission cancels the confirmed server turn", async () => {
  const result = await send([],true,()=>{},{cancelDuringClaim:true});
  assert.equal(result.plannerCalls,0);
  assert.deepEqual(result.leaseOperations,["enqueue","cancel"]);
  assert.equal(result.completionPosts,0);
});


test("replay callbacks deliver new events before advancing the cursor", () => {
  const assistant={id:"message-1",requestId:"req_replay_1234",content:"",lastEventId:0};
  const conversation={id:"conversation-1",messages:[assistant]};
  const recoveryState={user:{user_id:"owner-1"},storageKey:"owner-1-history",conversations:[conversation]};
  let handlers;
  const ctx=vm.createContext({
    state:recoveryState,
    window:{Chat2APIStreamRecoveryV1:{create:options=>{handlers=options;return {};}}},
    consumeSseFrame:(frame,row)=>{
      const eventId=Number(frame.split("\n")[0].slice(4));
      if(eventId<=row.lastEventId)return false;
      row.lastEventId=eventId;
      row.content+=JSON.parse(frame.split("\n")[2].slice(6)).delta;
      return false;
    },
    saveHistory(){},currentConversation:()=>conversation,renderMessages(){},
  });
  const start=source.indexOf("  function makeRecoveryController(");
  const end=source.indexOf("  async function recoverPendingMessage(",start);
  vm.runInContext(source.slice(start,end)+"\nmakeRecoveryController",ctx)(conversation,assistant);
  const event={request_id:assistant.requestId,assistant_message_id:assistant.id,id:4,event:"delivery.delta",data:{delta:"answer"}};
  handlers.onEvent(event);
  handlers.onEvent(event);
  assert.equal(assistant.content,"answer");
  assert.equal(assistant.lastEventId,4);
  // A callback still queued after an account switch must not advance the
  // cursor or append the previous owner's content to the message.
  recoveryState.user={user_id:"owner-2"};
  recoveryState.storageKey="owner-2-history";
  handlers.onEvent({...event,id:5,data:{delta:"stale owner"}});
  assert.equal(assistant.content,"answer");
  assert.equal(assistant.lastEventId,4);
  recoveryState.user={user_id:"owner-1"};
  recoveryState.storageKey="owner-1-history";
  assistant.requestId="req_replacement_5678";
  handlers.onEvent({...event,request_id:assistant.requestId,id:6,data:{delta:"stale request"}});
  assert.equal(assistant.content,"answer");
  assert.equal(assistant.lastEventId,4);
});

test("a terminal replay marker without a retrievable final snapshot stays recoverable",async()=>{
  const assistant={id:"message-1",requestId:"req_replay_1234",content:"partial",pending:true,lastEventId:4};
  const conversation={id:"conversation-1",messages:[assistant]};
  const ctx=vm.createContext({state:{recoveryInFlight:new Set(),conversations:[conversation]},currentConversation:()=>conversation,
    saveHistory(){},renderMessages(){},resizeComposer(){},
  });
  const start=source.indexOf("  async function recoverPendingMessage(");
  const end=source.indexOf("  function assistantMessageForRequest(",start);
  const run=vm.runInContext(source.slice(start,end)+"\nrecoverPendingMessage",ctx);
  const result=await run(conversation,assistant,{
    replay:async()=>({status:"completed",terminal:true}),
    resume:async()=>({status:"recovery_timeout",terminal:false}),
  });
  assert.equal(result.status,"recovery_unavailable");
  assert.equal(assistant.pending,true);
  assert.equal(assistant.content,"partial");
});


test("saved plugin evidence continuation accepts only completed bounded GitHub previews",()=>{
  const ctx=vm.createContext({normalizeToolReferences:()=>[]});
  const start=source.indexOf("  function buildPluginResumeEvidence(");
  const end=source.indexOf("  async function sendMessage(",start);
  const build=vm.runInContext(source.slice(start,end)+"\nbuildPluginResumeEvidence",ctx);
  const preview=JSON.stringify({tool:"github.list_issues",results:[{number:42}]});
  const message={role:"assistant",pending:false,recoveryStatus:"error",toolEvents:[
    {status:"completed",resultPreview:preview,arguments:"{}"},
    {status:"running",resultPreview:preview},
    {status:"completed",resultPreview:"not JSON"},
    {status:"completed",resultPreview:JSON.stringify({tool:"gmail.get_message",results:[{}]})},
  ]};
  assert.equal(build(message).length,1);
  assert.equal(build(message)[0].preview.results[0].number,42);
  assert.equal(build({...message,pending:true}).length,0);
  assert.equal(build({...message,recoveryStatus:"completed"}).length,0);
});

test("a peer waits for an initial plugin claim before terminalizing a missing lease", async () => {
  let now = 1000, taskState = "missing", saved = 0;
  const message = {id:"message",role:"assistant",pending:true,recoveryStatus:"tool_planning",toolEvents:[]};
  const conversation = {id:"conversation",messages:[message]};
  const state = {user:{user_id:"owner"},remoteSyncReady:true,conversations:[conversation]};
  const context = vm.createContext({
    state, Date:{now:()=>now},
    pluginTaskOperation:async()=>({state:taskState}),
    saveHistory:()=>{saved+=1;}, renderAll:()=>{},
  });
  const start = source.indexOf("  async function reconcileInterruptedPluginTasks(");
  const end = source.indexOf("  function resumePendingMessages(",start);
  assert.ok(start >= 0 && end > start);
  const reconcile = vm.runInContext(source.slice(start,end)+"\nreconcileInterruptedPluginTasks",context);
  await reconcile();
  assert.equal(message.pending,true);
  now += 25000;
  await reconcile();
  assert.equal(message.pending,true);
  taskState = "running";
  await reconcile();
  now += 40000;
  taskState = "missing";
  await reconcile();
  assert.equal(message.pending,true);
  now += 30000;
  await reconcile();
  assert.equal(message.pending,false);
  assert.equal(message.recoveryStatus,"error");
  assert.equal(saved,1);
});

test("interrupted plugin recovery restores a server checkpoint missed by the debounced PUT", async () => {
  const durable = {callId:"plugin-call",resultId:"plugin-result",status:"completed",
    toolName:"GitHub",arguments:"{}",output:"done",resultPreview:'{"tool":"github.list_issues","results":[{"number":42}]}'};
  const message = {id:"message",role:"assistant",pending:true,recoveryStatus:"tool_planning",
    toolEvents:[{callId:"plugin-call",status:"running"}]};
  const conversation = {id:"conversation",messages:[message]};
  const state = {user:{user_id:"owner"},remoteSyncReady:true,conversations:[conversation]};
  let saved = 0;
  const context = vm.createContext({state,
    pluginTaskOperation:async()=>({state:"interrupted",checkpoint:{rounds:1,tool_calls:1,tool_events:[durable]}}),
    normalizeToolEvents:value=>value || [],normalizeToolReferences:value=>value || [],
    saveHistory:()=>{saved+=1;},renderAll(){},
  });
  const start = source.indexOf("  async function reconcileInterruptedPluginTasks(");
  const end = source.indexOf("  function resumePendingMessages(",start);
  const reconcile = vm.runInContext(source.slice(start,end)+"\nreconcileInterruptedPluginTasks",context);
  await reconcile();
  assert.equal(message.pending,false);
  assert.equal(message.toolEvents.length,1);
  assert.equal(message.toolEvents[0].status,"completed");
  assert.equal(message.toolEvents[0].resultPreview,durable.resultPreview);
  assert.equal(saved,1);
});


test("local cache keeps the active long reply first within a bounded global text budget", () => {
  const start=source.indexOf("  function persistHistorySnapshot(");
  const next=source.slice(start+1).search(/\n  (?:(?:async )?function |class )/);
  assert.ok(start>=0 && next>0,"persistHistorySnapshot must exist");
  const persistSource=source.slice(start,next<0?source.length:start+1+next);
  const helperStart=source.indexOf("  function hasPersistableConversation(");
  const helperEnd=source.indexOf("\n  function retainRecentConversations(",helperStart);
  assert.ok(helperStart>=0 && helperEnd>helperStart,
    "the production persistability predicate must remain available to the cache writer");
  const persistHarnessSource=persistSource+"\n"+source.slice(helperStart,helperEnd);
  let saved="";
  const state={
    storageKey:"chat-history-test",
    activeConversationId:"current",
    conversations:[
      {id:"older",updatedAt:"2026-01-01T00:00:00Z",messages:[
        {id:"old-1",role:"assistant",content:"o".repeat(256000)},
      ]},
      {id:"current",updatedAt:"2026-01-02T00:00:00Z",messages:
        Array.from({length:6},(_,index)=>({
          id:"current-"+index,role:"assistant",content:String(index).repeat(256000),
        }))},
    ],
  };
  const persist=vm.runInNewContext(
    persistHarnessSource+"\npersistHistorySnapshot",
    {
      state,
      MAX_CONVERSATIONS:15,
      MAX_LOCAL_MESSAGES:30,
      MAX_LOCAL_MESSAGE_CHARS:256000,
      MAX_LOCAL_HISTORY_CHARS:1200000,
      LOCAL_TRUNCATION_NOTICE:"\n\n[本地缓存仅保留部分内容；完整回答会在服务端同步后恢复]",
      normalizeMessageContent:(content,_role,limit)=>String(content||"").slice(0,limit),
      localStorage:{setItem:(_key,value)=>{saved=value;}},
      toast:()=>{},
      JSON,Map,Math,String,
    },
  );
  persist();
  const payload=JSON.parse(saved);
  const current=payload.find(row=>row.id==="current");
  const older=payload.find(row=>row.id==="older");
  assert.equal(current.messages.length,5);
  assert.equal(current.messages[4].content.length,256000);
  assert.ok(current.messages[0].content.includes("本地缓存仅保留部分内容"));
  assert.deepEqual(older.messages,[]);
  const storedChars=payload.flatMap(row=>row.messages).reduce((sum,message)=>sum+message.content.length,0);
  assert.ok(storedChars<=1200000,"local cache must stay inside the global text budget");
});

test("retains only an already received, read-only native preview after an authorized interruption", async () => {
  const start = source.indexOf("  const previewCacheKey =");
  assert.ok(start >= 0);
  const end = source.indexOf("  async function refreshDynamicNativeCanvasFrames(", start);
  const viewStart = source.indexOf("  function nativeSnapshotForMessage(");
  const viewEnd = source.indexOf("  function mergeNativeSnapshot(", viewStart);
  const requestId = "req_mode1_preview_fixture";
  const encoder = new TextEncoder();

  async function exercise({proof = true, oldStatus = "error", laterStatus = oldStatus, switchAccount = false,
                          httpStatus = 200, received = true} = {}) {
    const message = {requestId,pending:oldStatus !== "error",recoveryStatus:oldStatus,content:"fallback notice"};
    const conversation = {id:"current",messages:[message]};
    const state = {user:{user_id:"owner"},storageKey:"owner-scope",nativeStreams:new Map(),
      nativeSnapshots:new Map(),nativeInterruptedSnapshots:new WeakSet()};
    const tree = {version:1,revision:1,finality:"live-provisional",root:{tag:"table",children:[{tag:"td",text:"preview body"}]},assets:["asset"],files:["file"]};
    let refreshes = 0, misses = 0, stored = null;
    const context = vm.createContext({
      state,AbortController,TextDecoder,TextEncoder,ReadableStream,encodeURIComponent,
      sessionStorage:{getItem:()=>stored,setItem:(key,value)=>{stored=value;}},
      currentConversation:()=>conversation,assistantMessageForRequest:id=>id===requestId?{message,conversation}:null,
      renderMessages(){}, markNativeSnapshotNotFound(){misses += 1;},
      applyNativeSnapshot(id,value){state.nativeSnapshots.set(id,value);},
      refreshNativeSnapshot:async (_id,{preserveInterruptedPreview=false}={}) => {
        refreshes += 1;
        if (!preserveInterruptedPreview || !state.nativeInterruptedSnapshots.has(state.nativeSnapshots.get(requestId)))
          state.nativeSnapshots.delete(requestId);
        return false;
      },
      fetch:async () => {
        if (httpStatus !== 200) return {status:httpStatus,ok:false};
        const body = new ReadableStream({start(c){
          if (received) c.enqueue(encoder.encode("event: native.snapshot\ndata: "+JSON.stringify(tree)+"\n\n"));
          c.enqueue(encoder.encode("event: native.end\ndata: "+JSON.stringify(proof?{interrupted_preview:true}:{})+"\n\n"));
          if(switchAccount)state.storageKey="owner-replaced";
          c.close();
        }});
        return {status:200,ok:true,body};
      },
      window:{setTimeout(f){f();}},
    });
    const methods = vm.runInNewContext(source.slice(viewStart,viewEnd)+source.slice(start,end)+
      "\n({streamNativeContent,nativeSnapshotForMessage})",context);
    await methods.streamNativeContent(requestId);
    if(proof && received && httpStatus===200 && !switchAccount) {
      assert.equal(JSON.parse(stored)[0].text,"preview body");
      assert.doesNotMatch(stored,/asset|file/);
    } else assert.equal(stored,null);
    const before = methods.nativeSnapshotForMessage(message);
    message.pending = false;
    message.recoveryStatus = laterStatus;
    const after = methods.nativeSnapshotForMessage(message);
    return {refreshes,misses,before:before?.root?.tag||null,after:after?.root?.tag||null,
      assets:after?.assets?.length??null,files:after?.files?.length??null,finality:after?.finality??null};
  }
  assert.deepEqual(await exercise(),{refreshes:1,misses:0,before:"table",after:"table",
    assets:0,files:0,finality:"live-provisional"});
  const reordered = await exercise({oldStatus:"generating",laterStatus:"error"});
  assert.equal(reordered.before,null);
  assert.equal(reordered.after,"table");
  assert.equal((await exercise({laterStatus:"completed"})).after,null);
  for(const options of [{proof:false},{switchAccount:true},{httpStatus:404},{received:false}]) {
    const result = await exercise(options);
    assert.equal(result.after,null);
    assert.equal(result.refreshes,options.switchAccount?0:1);
    assert.equal(result.misses,0);
  }
});

// Mixed interruption can expose an initial prefix and then a longer, divergent
// unverified checkpoint. Length alone cannot prove either text is canonical.
test("provisional replay snapshots preserve the existing exact prefix",()=>{
  const start=source.indexOf("  function consumeSseFrame(");
  const end=source.indexOf("  function recoveryStatusLabel(",start);
  const parser=vm.runInNewContext(source.slice(start,end)+"\nconsumeSseFrame",{
    appendDelta:(row,value)=>{row.content+=String(value||"");},limitAssistantText:productionLimit,Number,JSON,Array,String,Object,
  });
  const prefix="493-U 验收",row={content:prefix,lastEventId:10,provisionalRecoveryText:true};
  const frame=(id,event,data)=>`id: ${id}\nevent: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
  assert.equal(parser(frame(11,"recovery.partial.snapshot",{partial_text_unverified:true,partial_text:"-U 验收\n| Item | Result |"}),row),false);
  assert.equal(row.content,prefix,"a longer divergent snapshot must not silently replace previously shown text");
  assert.equal(row.lastEventId,11,"validated divergent evidence still advances its replay cursor once");
  parser(frame(12,"replay.reset",{status:"running",partial_text_unverified:true,partial_text:"494-U 验收"}),row);
  assert.equal(row.content,prefix,"same-length but different reset is not replacement evidence");
  parser(frame(13,"recovery.partial.snapshot",{partial_text_unverified:true,partial_text:"493-U"}),row);
  assert.equal(row.content,prefix,"shorter prefix cannot regress visible text");
  parser(frame(14,"recovery.partial.snapshot",{partial_text_unverified:true,partial_text:prefix+"\nmore"}),row);
  assert.equal(row.content,prefix+"\nmore");assert.equal(row.provisionalRecoveryText,true);
  parser(frame(15,"delivery.delta",{delta:"authoritative final"}),row);
  assert.equal(row.content,"authoritative final");assert.equal(row.provisionalRecoveryText,false);
  assert.equal(parser(frame(16,"delivery.completed",{}),row),true);
});

test("polling accepts only exact provisional extensions and reconciles authoritative delivery",()=>{
  const assistant={id:"fixture-message",requestId:"req_fixture_prefix",content:"",pending:true,lastEventId:0};
  const conversation={id:"fixture-conversation",messages:[assistant]};
  const state={user:{user_id:"a"},storageKey:"fixture-owner-a",conversations:[conversation]};
  let handlers;
  const ctx=vm.createContext({state,window:{Chat2APIStreamRecoveryV1:{create:o=>{handlers=o;return {};}}},
    appendDelta:(row,v)=>{row.content+=String(v||"");},limitAssistantText:productionLimit,
    saveHistory(){},currentConversation:()=>conversation,renderMessages(){},Number,JSON,Array,String,Object});
  const sseStart=source.indexOf("  function consumeSseFrame(");
  const sseEnd=source.indexOf("  function recoveryStatusLabel(",sseStart);
  const start=source.indexOf("  function makeRecoveryController(");
  const end=source.indexOf("  async function recoverPendingMessage(",start);
  vm.runInContext(source.slice(sseStart,sseEnd)+"\n"+source.slice(start,end)+"\nmakeRecoveryController",ctx)(conversation,assistant);
  const update=(text,id)=>({request_id:assistant.requestId,assistant_message_id:assistant.id,status:"running",terminal:false,partial_text_unverified:true,partial_text:text,last_event_id:id});
  handlers.onUpdate(update("493-U 验收",1));
  assert.equal(assistant.content,"493-U 验收");
  assert.equal(assistant.provisionalRecoveryText,true,"poll-derived unverified content must be explicitly provisional");
  handlers.onUpdate(update("-U 验收\nlonger conflicting checkpoint",2));
  assert.equal(assistant.content,"493-U 验收");
  assert.equal(assistant.lastEventId,2);
  handlers.onUpdate(update("493-U 验收\nmore",3));
  assert.equal(assistant.content,"493-U 验收\nmore");
  state.storageKey="other-owner-history";
  handlers.onUpdate(update("493-U 验收\nmore\nforbidden owner",4));
  assert.equal(assistant.content,"493-U 验收\nmore");assert.equal(assistant.lastEventId,3);
  state.storageKey="fixture-owner-a";
  handlers.onEvent({request_id:assistant.requestId,assistant_message_id:assistant.id,id:5,event:"delivery.delta",data:{delta:"canonical body"}});
  assert.equal(assistant.content,"canonical body","authoritative delivery replaces, not appends to, provisional polling text");
  assert.equal(assistant.provisionalRecoveryText,false);
  assistant.provisionalRecoveryText=true;
  handlers.onUpdate({...update("irrelevant provisional",6),status:"completed",terminal:true,response_text:"canonical completed body"});
  assert.equal(assistant.content,"canonical completed body");
  assert.equal(assistant.provisionalRecoveryText,false);
});

test("recovery delta requires an exact numeric UTF-16 offset and never guesses legacy text", () => {
  const start = source.indexOf("  function consumeSseFrame(");
  const end = source.indexOf("  function recoveryStatusLabel(", start);
  const parser = vm.runInNewContext(source.slice(start,end) + "\nconsumeSseFrame", {
    appendDelta:(assistant,value)=>{assistant.content += String(value || "");},
    limitAssistantText:productionLimit, Number,JSON,Array,String,Object,
  });
  const replay = (assistant,id,eventName,data) =>
    parser("id: "+id+"\nevent: "+eventName+"\ndata: "+JSON.stringify(data)+"\n\n",assistant);
  for (const offset of [undefined, null, -1, 0.5, "4", "", false, [], {}, 9007199254740992]) {
    const assistant={content:"A😀B",lastEventId:0,provisionalRecoveryText:true};
    replay(assistant,1,"recovery.delta",{delta:"B",offset,partial_text_unverified:true});
    assert.equal(assistant.content,"A😀B","invalid offset "+JSON.stringify(offset));
    assert.equal(assistant.lastEventId,1);
    replay(assistant,2,"recovery.partial.snapshot",{partial_text:"A😀BC",partial_text_unverified:true});
    assert.equal(assistant.content,"A😀BC");
  }
  const empty={content:"",lastEventId:0};
  replay(empty,1,"recovery.delta",{delta:"unlocated suffix",partial_text_unverified:true});
  assert.equal(empty.content,"");
  assert.notEqual(empty.provisionalRecoveryText,true);
  replay(empty,2,"recovery.delta",{delta:"A😀B",offset:0,partial_text_unverified:true});
  assert.equal(empty.content,"A😀B");
  replay(empty,3,"recovery.delta",{delta:"B",offset:3,partial_text_unverified:true});
  assert.equal(empty.content,"A😀B");
  replay(empty,4,"recovery.delta",{delta:"C",offset:4,partial_text_unverified:true});
  assert.equal(empty.content,"A😀BC");
  replay(empty,5,"delivery.delta",{delta:"canonical"});
  assert.equal(empty.content,"canonical");
  assert.equal(empty.provisionalRecoveryText,false);
});

test("recovery replay ignores nonterminal or unknown status in generic terminal envelopes",async()=>{
  const api=vm.runInNewContext(recoverySource+"\nwindow.Chat2APIStreamRecoveryV1",
    {window:{},AbortController,TextDecoder,setTimeout,clearTimeout});
  const bad=[
    ["recovery.terminal",{status:"running",terminal:true}],
    ["recovery.terminal",{status:"completed",terminal:false,response_text:"unconfirmed"}],
    ["replay.reset",{status:"mystery",terminal:true}],
    ["replay.reset",{status:"completed",terminal:false,response_text:"unconfirmed"}],
  ];
  const run=async(frames)=>{
    const events=[];
    const stream=frames.map(([name,data],index)=>"id: "+(index+1)+"\nevent: "+name+"\ndata: "+JSON.stringify(data)+"\n\n").join("");
    const controller=api.create({onEvent:event=>events.push(event.event),
      fetcher:async()=>new Response(stream,{headers:{"Content-Type":"text/event-stream"}})});
    const result=await controller.replay({request_id:"req_test_replay_terminal_123",assistant_message_id:"msg_test_terminal_123"});
    return {result,events};
  };
  for(const invalid of bad){
    const alone=await run([invalid]);
    assert.equal(alone.result.terminal,false);
    assert.deepEqual(alone.events,[]);
    const followed=await run([invalid,["recovery.terminal",{status:"completed",terminal:true,response_text:"confirmed"}]]);
    assert.equal(followed.result.status,"completed");
    assert.equal(followed.result.response_text,"confirmed");
    assert.deepEqual(followed.events,["recovery.terminal"]);
  }
  const running=await run([["replay.reset",{status:"running",terminal:false,partial_text:"p",partial_text_unverified:true}]]);
  assert.equal(running.result.terminal,false);
  assert.deepEqual(running.events,["replay.reset"]);
  for(const status of ["error","cancelled","stalled"]){
    const valid=await run([["recovery.terminal",{status,terminal:true}]]);
    assert.equal(valid.result.status,status);
    assert.equal(valid.result.terminal,true);
  }
});

test("compacted completed replay returns existing citations even if the UI event observer fails",async()=>{
  const api=vm.runInNewContext(recoverySource+"\nwindow.Chat2APIStreamRecoveryV1",
    {window:{},AbortController,TextDecoder,setTimeout,clearTimeout});
  const ref={id:"test_ref_1",url:"https://example.com/source",title:"Local test source"};
  const assistant={id:"message_replay_ref_123",role:"assistant",requestId:"req_replay_ref_1234",
    content:"",pending:true,lastEventId:0};
  const conversation={id:"conversation-1",messages:[assistant]};
  const start=source.indexOf("  async function recoverPendingMessage(");
  const end=source.indexOf("  function assistantMessageForRequest(",start);
  const run=vm.runInNewContext(source.slice(start,end)+"\nrecoverPendingMessage",{
    state:{recoveryInFlight:new Set(),user:{user_id:"test-owner"},storageKey:"test-owner-history",conversations:[conversation]},
    currentConversation:()=>conversation,saveHistory(){},renderMessages(){},resizeComposer(){},
    limitAssistantText:productionLimit,
    applyMessageReferences:(message,references)=>{message.references=references;},
  });
  const payload={status:"completed",terminal:true,response_text:"Test answer",references:[ref]};
  const frame="id: 4\nevent: replay.reset\ndata: "+JSON.stringify(payload)+"\n\n";
  const controller=api.create({
    onEvent:()=>{throw new Error("transient UI observer failure");},
    fetcher:async(url)=>{assert.match(url,/\/events\?after=0$/);return new Response(frame);},
  });
  const result=await run(conversation,assistant,controller);
  assert.equal(result.status,"completed");
  assert.equal(assistant.content,"Test answer");
  assert.equal(assistant.pending,false);
  assert.ok(Array.isArray(result.references),"terminal reset must return its existing references");
  assert.deepEqual(JSON.parse(JSON.stringify(result.references)),[ref]);
  assert.deepEqual(JSON.parse(JSON.stringify(assistant.references)),[ref]);
});

test("terminal reset references tolerate absent or nonarray metadata without changing terminal status",async()=>{
  const api=vm.runInNewContext(recoverySource+"\nwindow.Chat2APIStreamRecoveryV1",
    {window:{},AbortController,TextDecoder,setTimeout,clearTimeout});
  for(const references of [undefined,null,"untrusted scalar",{id:"not an array"}]){
    const payload={status:"completed",terminal:true,response_text:"Test answer",references};
    const controller=api.create({fetcher:async()=>new Response(
      "id: 4\nevent: replay.reset\ndata: "+JSON.stringify(payload)+"\n\n")});
    const result=await controller.replay({request_id:"req_reset_refs_1234",assistant_message_id:"msg_reset_refs_1234"});
    assert.equal(result.status,"completed");
    assert.equal(result.response_text,"Test answer");
    assert.equal(result.terminal,true);
    assert.equal(result.references.length,0);
  }
});

test("nonterminal recovery read failure keeps original reply retryable without a new request",async()=>{
  const api=vm.runInNewContext(recoverySource+"\nwindow.Chat2APIStreamRecoveryV1",
    {window:{},AbortController,TextDecoder,setTimeout,clearTimeout});
  const start=source.indexOf("  async function recoverPendingMessage(");
  const end=source.indexOf("  function assistantMessageForRequest(",start);
  const runOne=async({response,status,pending})=>{
    const assistant={id:"msg_failed_read_123",role:"assistant",requestId:"req_failed_read_1234",
      pending:true,content:"already received",lastEventId:3};
    const conversation={id:"conversation",messages:[assistant]};
    const requests=[];
    const controller=api.create({fetcher:async(url,options)=>{
      requests.push([url,options.method]);
      return url.includes("/events?")?new Response("",{status:503}):response;
    }});
    const run=vm.runInNewContext(source.slice(start,end)+"\nrecoverPendingMessage",{
      state:{recoveryInFlight:new Set(),user:{user_id:"test-owner"},storageKey:"test-owner-history",conversations:[conversation]},
      currentConversation:()=>conversation,saveHistory(){},renderMessages(){},resizeComposer(){},
    });
    const result=await run(conversation,assistant,controller);
    assert.equal(result.status,status);
    assert.equal(result.terminal,false);
    assert.equal(assistant.pending,pending,status+" must preserve its intended recovery state");
    assert.equal(assistant.recoveryStatus,status);
    assert.equal(assistant.content,"already received");
    assert.equal(assistant.lastEventId,3);
    assert.equal(requests.length,2);
    assert.ok(requests.every(([url,method])=>url.includes(assistant.requestId)&&method==="GET"));
  };
  await runOne({response:new Response("{",{status:200}),status:"invalid_response",pending:true});
  await runOne({response:new Response("",{status:422}),status:"recovery_failed",pending:true});
  await runOne({response:new Response("",{status:403}),status:"auth_required",pending:true});
  await runOne({response:new Response("",{status:404}),status:"not_found",pending:false});
  await runOne({response:new Response(JSON.stringify({request_id:"req_another_request_1234",status:"completed",terminal:true,response_text_available:true,response_text:"must not display"})),status:"request_mismatch",pending:false});
});

test("failed recovery read followed by a verified completion reconciles text provenance and exact-reply references", async()=>{
  const api=vm.runInNewContext(recoverySource+"\nwindow.Chat2APIStreamRecoveryV1",
    {window:{},AbortController,TextDecoder,setTimeout,clearTimeout});
  const ref={id:"local_source",url:"https://docs.example.org/source",title:"Owned fixture",snippet:""};
  const assistant={id:"msg_combined_1234",role:"assistant",requestId:"req_combined_1234",
    content:"provisional",pending:true,lastEventId:3,provisionalRecoveryText:true,references:[]};
  const conversation={id:"conversation-1",messages:[assistant]};
  const other={id:assistant.id,role:"assistant",requestId:"req_different_1234",content:"unrelated",references:[]};
  const unrelated={id:"conversation-2",messages:[other]};
  let active=unrelated;
  const requests=[];
  const state={recoveryInFlight:new Set(),user:{user_id:"test-owner"},storageKey:"test-owner-history",conversations:[conversation,unrelated]};
  const refStart=source.indexOf("  function cleanToolReferenceText(");
  const refEnd=source.indexOf("  function referencesForMessage(",refStart);
  const applyStart=source.indexOf("  const messageReferenceRenderSignatures = new WeakMap();");
  const applyEnd=source.indexOf("\n  function ",source.indexOf("  function applyMessageReferences(",applyStart)+1);
  const start=source.indexOf("  async function recoverPendingMessage(");
  const end=source.indexOf("  function assistantMessageForRequest(",start);
  const ctx=vm.createContext({state,URL,currentConversation:()=>active,saveHistory(){},renderMessages(){},resizeComposer(){},
    limitAssistantText:productionLimit});
  const helpers=vm.runInContext(source.slice(refStart,refEnd)+"\n"+source.slice(applyStart,applyEnd)+"\n"+
    source.slice(start,end)+"\n({recoverPendingMessage,applyMessageReferences})",ctx);
  const recordRequest=(url,options)=>{requests.push([url,options.method]);};
  const failing=api.create({fetcher:async(url,options)=>{
    recordRequest(url,options);
    return url.includes("/events?")?new Response("",{status:503}):new Response("{",{status:200});
  }});
  assert.equal((await helpers.recoverPendingMessage(conversation,assistant,failing)).status,"invalid_response");
  assert.equal(assistant.pending,true);
  assert.equal(assistant.content,"provisional");
  assert.equal(assistant.lastEventId,3);
  assert.equal(assistant.provisionalRecoveryText,true);
  const payload={status:"completed",terminal:true,response_text:"verified fixture answer",references:[ref]};
  const completed=api.create({
    onEvent:()=>{throw new Error("transient local observer failure");},
    fetcher:async(url,options)=>{
      recordRequest(url,options);
      return new Response("id: 4\nevent: replay.reset\ndata: "+JSON.stringify(payload)+"\n\n");
    },
  });
  const result=await helpers.recoverPendingMessage(conversation,assistant,completed);
  assert.equal(result.status,"completed");
  assert.equal(assistant.pending,false);
  assert.equal(assistant.content,"verified fixture answer");
  assert.equal(assistant.provisionalRecoveryText,false,"verified final text must clear the live provisional marker, even without an observer");
  assert.deepEqual(JSON.parse(JSON.stringify(assistant.references)),[ref]);
  assert.equal(other.content,"unrelated");
  assert.deepEqual(other.references,[]);
  active=conversation;
  helpers.applyMessageReferences(assistant,[ref]);
  assert.equal(helpers.applyMessageReferences(assistant,[ref]),false);
  assert.equal(assistant.references.length,1);
  assert.equal(requests.length,3);
  assert.ok(requests.every(([url,method])=>url.includes(assistant.requestId)&&method==="GET"));
});

test("late recovery callbacks cannot complete a deleted or replaced reply",async()=>{
  for(const action of ["delete","replace","navigate"]){
    const assistant={id:"msg_detached_123",role:"assistant",requestId:"req_detached_1234",
      content:"pending text",pending:true,lastEventId:3};
    const conversation={id:"conversation-1",messages:[assistant],updatedAt:"initial"};
    const other={id:"conversation-2",messages:[]};
    const state={user:{user_id:"owner"},storageKey:"owner-history",conversations:[conversation,other],recoveryInFlight:new Set()};
    let active=conversation,handlers,finish,saves=0,renders=0,drains=0,events=0;
    const controller={
      replay:()=>new Promise(resolve=>{finish=resolve;}),
      resume:async()=>{throw new Error("unexpected recovery read");},
    };
    const start=source.indexOf("  function makeRecoveryController(");
    const end=source.indexOf("  function assistantMessageForRequest(",start);
    const helpers=vm.runInNewContext(source.slice(start,end)+"\n({makeRecoveryController,recoverPendingMessage})",{
      state,window:{Chat2APIStreamRecoveryV1:{create:options=>{handlers=options;return controller;}}},
      currentConversation:()=>active,saveHistory(){saves++;},renderMessages(){renders++;},resizeComposer(){},
      drainPendingConversationDelta(){drains++;},limitAssistantText:productionLimit,
      consumeSseFrame(){events++;return false;},applyMessageReferences(){},
    });
    const pending=helpers.recoverPendingMessage(conversation,assistant);
    assert.equal(typeof finish,"function");
    active=other;
    if(action==="delete")state.conversations=[other];
    if(action==="replace")conversation.messages=[{...assistant}];
    const previousSaves=saves,previousRenders=renders,previousUpdated=conversation.updatedAt;
    handlers.onUpdate({request_id:assistant.requestId,assistant_message_id:assistant.id,
      status:"running",last_event_id:4,partial_text_unverified:true,partial_text:"pending text extended"});
    handlers.onEvent({request_id:assistant.requestId,assistant_message_id:assistant.id,id:5,event:"fixture",data:{}});
    finish({status:"completed",terminal:true,response_text:"confirmed fixture"});
    const result=await pending;
    assert.equal(state.recoveryInFlight.size,0);
    assert.equal(drains,1,"settling an own-account recovery releases the deferred sync gate");
    if(action==="navigate"){
      assert.equal(result.status,"completed");
      assert.equal(assistant.content,"confirmed fixture");
      assert.equal(assistant.pending,false);
      assert.equal(events,1);
    }else{
      assert.equal(result.status,"not_pending","detached recovery must not claim completion");
      assert.equal(assistant.content,"pending text");
      assert.equal(assistant.lastEventId,3);
      assert.equal(assistant.pending,true);
      assert.equal(events,0);
      assert.equal(saves,previousSaves);
      assert.equal(renders,previousRenders);
      assert.equal(conversation.updatedAt,previousUpdated);
    }
  }
});

test("an empty failed or textless recovered reply does not stop another reply's read-aloud", () => {
  const extract=name=>{
    const start=source.indexOf("  function "+name+"(");
    const end=source.indexOf("\n  function ",start+1);
    assert.ok(start>=0 && end>start);
    return source.slice(start,end);
  };
  const existing={messageId:"previous",owner:"account-1"};
  const state={storageKey:"account-1",readAloud:existing};
  const notices=[],spoken=[];
  let cancels=0;
  const window={speechSynthesis:{cancel(){cancels++},speak(utterance){spoken.push(utterance.text)}},
    SpeechSynthesisUtterance:class{constructor(text){this.text=text}}};
  const toggle=vm.runInNewContext([
    extract("messageText"),extract("updateReadAloudButtons"),extract("stopMessageReadAloud"),extract("toggleMessageReadAloud"),
    "toggleMessageReadAloud"
  ].join("\n"),{state,window,document:{querySelectorAll:()=>[]},toast:text=>notices.push(text)});
  for(const status of ["error","stalled","cancelled","completed_without_text"]){
    toggle({id:"empty-"+status,role:"assistant",recoveryStatus:status,content:"  "});
    assert.equal(state.readAloud,existing,"an empty reply must not interrupt a different reply");
    assert.equal(cancels,0);
    assert.equal(spoken.length,0);
  }
  assert.equal(notices.length,4);
  toggle({id:"new",role:"assistant",recoveryStatus:"completed",content:"verified fixture"});
  assert.equal(cancels,1);
  assert.equal(state.readAloud.messageId,"new");
  assert.deepEqual(spoken,["verified fixture"]);
  toggle({id:"new",role:"assistant",recoveryStatus:"completed",content:"verified fixture"});
  assert.equal(cancels,2);
  assert.equal(state.readAloud,null);
});

test("unavailable replay reader falls back to the owned snapshot instead of invalidating the request",async()=>{
  const api=vm.runInNewContext(recoverySource+"\nwindow.Chat2APIStreamRecoveryV1",
    {window:{},AbortController,TextDecoder,setTimeout,clearTimeout});
  const start=source.indexOf("  async function recoverPendingMessage(");
  const end=source.indexOf("  function assistantMessageForRequest(",start);
  for(const scenario of ["completed","invalid_response","request_mismatch"]){
    const assistant={id:"msg_locked_reader_123",role:"assistant",requestId:"req_locked_reader_123",
      pending:true,content:"already received",lastEventId:3};
    const conversation={id:"conversation",messages:[assistant]};
    const requests=[];
    const response=new Response("fixture replay");
    const held=response.body.getReader();
    try{
      const controller=api.create({fetcher:async(url,options)=>{
        requests.push({url,method:options.method,signal:options.signal});
        if(url.includes("/events?"))return response;
        if(scenario==="invalid_response")return new Response("{",{status:200});
        return new Response(JSON.stringify({
          request_id:scenario==="request_mismatch"?"req_different_1234":assistant.requestId,
          assistant_message_id:assistant.id,status:"completed",terminal:true,
          response_text_available:true,response_text:"verified local fixture",
        }));
      }});
      const run=vm.runInNewContext(source.slice(start,end)+"\nrecoverPendingMessage",{
        state:{recoveryInFlight:new Set(),user:{user_id:"test-owner"},storageKey:"test-owner-history",conversations:[conversation]},
        currentConversation:()=>conversation,saveHistory(){},renderMessages(){},resizeComposer(){},
        limitAssistantText:productionLimit,applyMessageReferences:(message,references)=>{message.references=references;},
      });
      const result=await run(conversation,assistant,controller);
      assert.equal(result.status,scenario);
      assert.equal(assistant.pending,scenario==="invalid_response");
      assert.equal(assistant.content,scenario==="completed"?"verified local fixture":"already received");
      assert.equal(assistant.lastEventId,3);
      assert.equal(requests.length,2);
      assert.ok(requests.every(({url,method})=>url.includes(assistant.requestId)&&method==="GET"));
      assert.equal(requests[0].signal.aborted,true,"failed replay GET must release its own transport");
      assert.equal(response.body.locked,true,"cannot release a reader owned by another consumer");
    }finally{held.releaseLock();}
  }
});

test("copying a reply excludes delivery-status UI and never clears clipboard for a textless status",async()=>{
  const start=source.indexOf("  async function copyMessageRichText(");
  const end=source.indexOf("  function showMessageShareDialog(",start);
  assert.ok(start>=0&&end>start);
  const writes=[];
  const clipboard={write:async items=>writes.push(items),writeText:async text=>writes.push(text)};
  class ClipboardItemFixture{constructor(data){this.data=data}}
  const context={ClipboardItem:ClipboardItemFixture,Blob,navigator:{clipboard}};
  const copy=vm.runInNewContext(source.slice(start,end)+"\ncopyMessageRichText",context);
  const body=(content)=>{
    const original=[{tag:"div",className:"native-delivery-state",text:"终态快照已校验"},...content];
    return {cloneNode(){
      const nodes=original.map(x=>({...x}));
      const toElement=n=>({tagName:n.tag.toUpperCase(),attributes:[],getAttribute:()=>null,removeAttribute(){},
        remove(){const i=nodes.indexOf(n);if(i>=0)nodes.splice(i,1)}});
      return {
        get textContent(){return nodes.map(n=>n.text).join("")},
        get innerHTML(){return nodes.map(n=>"<"+n.tag+">"+n.text+"</"+n.tag+">").join("")},
        querySelectorAll(selector){
          return nodes.filter(n=>selector==="*"||selector.split(",").some(s=>s.startsWith(".")
             ?n.className===s.slice(1):n.tag===s)).map(toElement);
        },
      };
    },original};
  };
  const statusOnly=body([]);
  const emptyResult=await copy(statusOnly,"");
  assert.equal(writes.length,0,"a status-only reply must not overwrite clipboard");
  assert.equal(emptyResult,false);
  assert.equal(statusOnly.original[0].text,"终态快照已校验");
  const actual=body([{tag:"p",text:"verified fixture"}]);
  assert.equal(await copy(actual,"verified fixture"),true);
  assert.equal(writes.length,1);
  assert.equal(await writes[0][0].data["text/plain"].text(),"verified fixture");
  assert.equal(await writes[0][0].data["text/html"].text(),"<p>verified fixture</p>");
  assert.equal(actual.original.length,2,"the visible source DOM is unchanged");
  assert.equal(await copy(actual,""),true,"existing native-only visible content can still be copied in HTML");
  assert.equal(await writes[1][0].data["text/html"].text(),"<p>verified fixture</p>");
  assert.equal(await writes[1][0].data["text/plain"].text(),"");
  context.ClipboardItem=undefined;
  assert.equal(await copy(statusOnly,""),false);
  assert.equal(writes.length,2);
  assert.equal(await copy(actual,"fallback fixture"),true);
  assert.equal(writes.at(-1),"fallback fixture");
});

test("copy button reports unavailable text instead of claiming a clipboard write",async()=>{
  const start=source.indexOf('      copy.addEventListener("click", async () => {');
  const end=source.indexOf("      if(!interruptedUnverified)actions.appendChild(copy);",start);
  assert.ok(start>=0&&end>start);
  let click;
  const notices=[];
  let available=false;
  vm.runInNewContext(source.slice(start,end),{
    copy:{addEventListener:(_type,fn)=>{click=fn}},body:{},message:{},
    referencesForMessage:()=>[],citationTextForMessage:()=>available?"existing reply":"",
    messageImageIds:()=>[],messageFileAttachments:()=>[],
    copyMessageRichText:async()=>available,toast:value=>notices.push(value),
  });
  await click();
  assert.deepEqual(notices,["没有可复制的内容"]);
  available=true;
  await click();
  assert.deepEqual(notices,["没有可复制的内容","消息已复制"]);
});

test("manual interrupted preview reads are bounded and ignore late results after a reply changes state",async()=>{
  const start=source.indexOf("  function renderFailedRecoveryPreview(");
  const end=source.indexOf("  function consumeNativeSseFrame(",start);
  assert.ok(start>=0&&end>start);
  const requestId="req_preview_read_1234";
  const assistant={role:"assistant",id:"reply",requestId,pending:false,recoveryStatus:"error"};
  const conversation={id:"conv",messages:[assistant]};
  const state={user:{user_id:"owner"},storageKey:"owner-history",conversations:[conversation]};
  let timer, cleared=0, renders=0, saved=0, fetches=0, mode="stall", finish, startedBody;
  const bodyStarted=new Promise(resolve=>{startedBody=resolve});
  const notices=[];
  const payload={request_id:requestId,status:"error",terminal:true,partial_text_unverified:true,partial_text:"existing fixture"};
  const doc={createElement(tag){return{tag,children:[],disabled:false,style:{},
    appendChild(node){this.children.push(node)},addEventListener(_type,fn){this.click=fn}}}};
  const ctx={state,document:doc,AbortController,
    ownsFailedRecoveryPreview:(c,m,o,k,r)=>c===conversation&&m===assistant&&o===state.user.user_id&&k===state.storageKey&&r===assistant.requestId,
    interruptedTextCache:()=>"",rememberFailedRecoveryPreview:()=>{saved++;return true;},
    currentConversation:()=>conversation,renderMessages:()=>{renders++;},toast:value=>notices.push(value),
    setTimeout:(fn,ms)=>{assert.equal(ms,10000);timer=fn;return 1;},clearTimeout:id=>{assert.equal(id,1);cleared++;},
    fetch:(url,options)=>{
      fetches++;
      assert.equal(url,"/api/user/chat/requests/"+requestId+"/recovery");
      assert.equal(options.method,"GET");
      if(mode==="stall")return new Promise((resolve,reject)=>{
        if(!options.signal){finish=()=>reject(new Error("unbounded old read"));return;}
        options.signal.addEventListener("abort",()=>reject(new Error("aborted")),{once:true});
      });
      if(mode==="body_stall")return Promise.resolve({ok:true,json:()=>new Promise((_resolve,reject)=>{
        options.signal.addEventListener("abort",()=>reject(new Error("aborted body")),{once:true});
        startedBody();
      })});
      if(mode==="late")return new Promise(resolve=>{finish=()=>resolve({ok:true,json:async()=>payload})});
      return Promise.resolve({ok:true,json:async()=>payload});
    }
  };
  const render=vm.runInNewContext(source.slice(start,end)+"\nrenderFailedRecoveryPreview",ctx);
  const button=render(conversation,assistant).children[0];
  const pending=button.click();
  assert.equal(button.disabled,true);
  if(!timer){finish();await pending;assert.fail("preview GET had no deadline");}
  timer();await pending;
  assert.equal(button.disabled,false);
  assert.equal(saved,0);
  assert.equal(cleared,1);
  assert.equal(notices.length,1);
  mode="body_stall";
  const bodyPending=button.click();
  await bodyStarted;
  timer();await bodyPending;
  assert.equal(button.disabled,false);
  assert.equal(saved,0);
  assert.equal(notices.length,2);
  assert.equal(cleared,2);
  mode="success";await button.click();
  assert.equal(saved,1);
  assert.equal(renders,1);
  assert.equal(fetches,3);
  mode="late";
  const late=button.click();
  assistant.recoveryStatus="completed";
  finish();await late;
  assert.equal(saved,1,"a completed reply cannot acquire late failure-preview evidence");
  assert.equal(renders,1);
  assert.equal(notices.length,2);
  assert.equal(cleared,4);
  assert.equal(button.disabled,false);
  await button.click();
  assert.equal(fetches,4,"a stale failed-preview button cannot start a read for a completed reply");
});

test("an explicitly unverified interrupted reply exposes only recovery actions, not answer feedback or read-aloud",()=>{
  const start=source.indexOf('      const actions = document.createElement("div");');
  const end=source.indexOf("      // A failed Worker checkpoint",start);
  assert.ok(start>=0&&end>start);
  class Element{
    constructor(){this.children=[];this.attrs={};this.classList={add(){}};this.dataset={};}
    appendChild(node){this.children.push(node);return node;}
    append(...nodes){this.children.push(...nodes);}
    setAttribute(name,value){this.attrs[name]=value;}
    addEventListener(){}
  }
  for(const interruptedUnverified of [true,false]){
    const message={id:"reply",role:"assistant",pending:false,recoveryStatus:interruptedUnverified?"error":"completed"};
    const user={id:"prompt",role:"user",content:"fixture"},conversation={id:"conv",messages:[user,message]},article={};
    const actions=vm.runInNewContext(source.slice(start,end)+"\nactions",{
      message,conversation,article,interruptedUnverified,replyGroup:null,body:{},
      document:{createElement:()=>new Element()},
      state:{storageKey:"fixture-owner",streaming:false,voiceActive:false,selectedPlugins:[],pendingImages:[],pendingFiles:[]},
      buildPluginResumeEvidence:()=>[],currentConversation:()=>conversation,retryUserForMessage:()=>user,
      localStorage:{getItem:()=>null},saveHistory(){},toggleMessageReadAloud(){},showMessageShareDialog(){},
    });
    article.chat2apiRefreshMessageActions();
    const labels=Array.from(actions.children,node=>node.attrs["aria-label"]||node.textContent);
    assert.deepEqual(labels,interruptedUnverified?["重新生成此回复"]:
      ["复制","赞同","不赞同","朗读","分享回复","重新生成此回复"]);
    assert.equal(actions.children.at(-1).disabled,false);
  }
});

test("an inert incomplete table preview requires a real closing separator, not an escaped literal pipe",()=>{
  const rendererSource=readFileSync("app/chat_renderer_v2.js","utf8");
  class Element{
    constructor(tag){this.tag=tag;this.children=[];this.style={};this.attrs={};this.textContent="";}
    appendChild(child){this.children.push(child);return child;}
    setAttribute(key,value){this.attrs[key]=value;}
  }
  const renderer=vm.runInNewContext(rendererSource+"\nwindow.Chat2APISafeRenderer",
    {window:{},document:{createElement:tag=>new Element(tag)}});
  const header="| one | two |",delimiter="| --- | --- |";
  for(const lines of [
    [header,delimiter,"| alpha | beta "+String.fromCharCode(92)+"|"],
    ["| one | two "+String.fromCharCode(92)+"|",delimiter,"| alpha | beta |"],
  ]){
    const host=new Element("host");
    assert.equal(renderer.renderInertTablePreview(host,lines.join("\n")),false,
      "escaped final pipe is literal content, not proof of a closed row");
    assert.equal(host.children.length,0,"unrecognized projection must leave raw preview unchanged");
  }
  for(const [row,expected] of [
    ["| alpha | beta |","beta"],
    ["| alpha | beta "+String.fromCharCode(92)+"||","beta |"],
    ["| alpha | beta "+String.fromCharCode(92,92)+"|","beta "+String.fromCharCode(92,92)],
  ]){
    const host=new Element("host");
    assert.equal(renderer.renderInertTablePreview(host,[header,delimiter,row].join("\n")),true);
    const table=host.children[0];
    assert.equal(table.tag,"table");
    assert.equal(table.children[1].children[0].children[1].textContent,expected);
  }
});

test("a display-limit cut inside a table delimiter or row never invents a complete structure",()=>{
  const rendererSource=readFileSync("app/chat_renderer_v2.js","utf8");
  class Element{
    constructor(tag){this.tag=tag;this.children=[];this.style={};this.attrs={};this.value="";}
    appendChild(child){this.children.push(child);return child;}
    setAttribute(key,value){this.attrs[key]=value;}
    set textContent(value){this.value=String(value);}
    get textContent(){return this.value+this.children.map(c=>c.textContent).join("");}
  }
  const doc={createElement:tag=>new Element(tag),createTextNode:text=>({textContent:text})};
  const renderer=vm.runInNewContext(rendererSource+"\nwindow.Chat2APISafeRenderer",
    {window:{},document:doc});
  const cut=(tail,suffix)=>{
    const text="x".repeat(120000-tail.length-2)+"\n\n"+tail+suffix;
    const host=new Element("host");
    renderer.renderMarkdown(host,text);
    return host;
  };
  const header="| one | two |",delimiter="| --- | --- |",row="| a | b |";
  let host=cut(header+"\n"+delimiter," trailing literal");
  assert.equal(host.children.filter(c=>c.tag==="table").length,0,"cut delimiter is not a proven table");
  assert.ok(host.textContent.includes(delimiter),"received delimiter remains visible");
  host=cut([header,delimiter,row,"| partial |"].join("\n")," actual second value |");
  const table=host.children.find(c=>c.tag==="table");
  assert.ok(table);
  assert.equal(table.children[1].children.length,1,"cut row is not padded with invented blank cells");
  assert.ok(host.children.some(c=>c.tag==="p"&&c.textContent==="| partial |"),"received partial row is preserved verbatim");
  host=cut([header,delimiter,row].join("\n"),"\nnext line");
  assert.equal(host.children.find(c=>c.tag==="table").children[1].children.length,1,"complete boundary still renders table");
  const complete=new Element("host");
  renderer.renderMarkdown(complete,[header,delimiter,row].join("\n"));
  assert.equal(complete.children.find(c=>c.tag==="table").children[1].children.length,1);
});

test("a display-limit cut cannot turn a formula fragment into a completed display equation",()=>{
  const rendererSource=readFileSync("app/chat_renderer_v2.js","utf8");
  class Element{
    constructor(tag){this.tag=tag;this.children=[];this.style={};this.attrs={};this.value="";}
    appendChild(child){this.children.push(child);return child;}
    setAttribute(key,value){this.attrs[key]=value;}
    set textContent(value){this.value=String(value);}
    get textContent(){return this.value+this.children.map(c=>c.textContent).join("");}
  }
  const doc={createElement:tag=>new Element(tag),createTextNode:text=>({textContent:text})};
  const math=[];
  const renderer=vm.runInNewContext(rendererSource+"\nwindow.Chat2APISafeRenderer",
    {window:{katex:{render:(tex,target,options)=>{math.push([tex,options.displayMode]);target.textContent=tex;}}},document:doc});
  const cut=(tail,suffix)=>{
    const host=new Element("host");
    math.length=0;
    renderer.renderMarkdown(host,"x".repeat(120000-tail.length-2)+"\n\n"+tail+suffix);
    return host;
  };
  for(const tail of ["$$a+b$$","$$\na+b\n$$","\\[a+b\\]","\\[\na+b\n\\]"]){
    const host=cut(tail," literal continuation");
    assert.equal(math.length,0,"a delimiter at the incomplete display boundary is not a closed equation");
    assert.ok(host.textContent.includes(tail.replaceAll("\n","")),"all already visible formula markers are preserved");
    cut(tail,"\nnext line");
    assert.deepEqual(math,[["a+b",true]],"a proven line boundary still renders the completed equation");
    math.length=0;
    renderer.renderMarkdown(new Element("host"),tail);
    assert.deepEqual(math,[["a+b",true]],"normal equation behavior is unchanged");
  }
});

test("a failed preview storage write is not reported as recovered, and the original read can be retried",async()=>{
  const start=source.indexOf("  const previewCacheKey =");
  const end=source.indexOf("  function consumeNativeSseFrame(",start);
  assert.ok(start>=0&&end>start);
  const requestId="req_preview_storage_1234";
  const assistant={role:"assistant",id:"reply",requestId,content:"failure notice",pending:false,recoveryStatus:"error"};
  const conversation={id:"conv",messages:[assistant]};
  const state={user:{user_id:"owner"},storageKey:"owner-history",conversations:[conversation]};
  const payload={request_id:requestId,status:"error",terminal:true,partial_text_unverified:true,partial_text:"received fragment"};
  const entries=new Map(),notices=[],calls=[];
  let denied=false,renders=0;
  const sessionStorage={getItem:key=>entries.get(key),setItem:(key,value)=>{
    if(denied)throw Error("storage quota");entries.set(key,value);
  },removeItem:key=>entries.delete(key)};
  const document={createElement(tag){return{tag,children:[],disabled:false,style:{},
    appendChild(node){this.children.push(node)},addEventListener(_type,fn){this.click=fn}}}};
  const api=vm.runInNewContext(source.slice(start,end)+
    "\n({interruptedTextCache,rememberFailedRecoveryPreview,renderFailedRecoveryPreview})",{
      state,sessionStorage,document,window:{},AbortController,setTimeout,clearTimeout,
      currentConversation:()=>conversation,renderMessages:()=>renders++,toast:value=>notices.push(value),
      fetch:async(url,options)=>{calls.push({url,options});return {ok:true,json:async()=>payload}}
    });
  api.interruptedTextCache("save",conversation.id,requestId,{tag:"p",text:"existing independent preview"});
  denied=true;
  assert.equal(api.rememberFailedRecoveryPreview(conversation,assistant,payload,"owner","owner-history"),false,
    "a thrown cache write cannot count as a stored preview");
  const button=api.renderFailedRecoveryPreview(conversation,assistant).children[0];
  await button.click();
  assert.equal(renders,0,"do not imply the preview is visible when storage failed");
  assert.equal(button.disabled,false,"the user can retry the original read");
  assert.deepEqual(notices,["未完成正文暂时无法显示，可稍后重试"]);
  assert.equal(api.interruptedTextCache("read-worker",conversation.id,requestId),"");
  assert.equal(api.interruptedTextCache("read",conversation.id,requestId),"existing independent preview");
  denied=false;await button.click();
  assert.equal(renders,1);
  assert.equal(api.interruptedTextCache("read-worker",conversation.id,requestId),"received fragment");
  assert.equal(api.interruptedTextCache("read",conversation.id,requestId),"existing independent preview");
  assert.equal(assistant.content,"failure notice");
  assert.equal(assistant.recoveryStatus,"error");
  assert.equal(calls.length,2);
  assert.ok(calls.every(({url,options})=>url==="/api/user/chat/requests/"+requestId+"/recovery"&&options.method==="GET"));
});

test("valid interrupted previews remain readable when optional cache pruning fails",()=>{
  const start=source.indexOf("  const previewCacheKey =");
  const end=source.indexOf("  function consumeNativeSseFrame(",start);
  assert.ok(start>=0&&end>start);
  const state={user:{user_id:"owner"},storageKey:"scope"};
  let now=100000,stored="",denied=false;
  const sessionStorage={getItem:()=>stored,setItem:(_key,value)=>{
    if(denied)throw Error("storage write denied");stored=value;
  },removeItem:()=>{stored="";}};
  const cache=vm.runInNewContext(source.slice(start,end)+"\ninterruptedTextCache",
    {state,sessionStorage,Date:{now:()=>now}});
  const request="req_preview_existing_1234",conversation="conv";
  cache("save-worker",conversation,request,"expired previous fixture");
  now+=1800001;
  const expired=JSON.parse(stored)[0];
  cache("save-worker",conversation,request,"existing received fragment");
  cache("save",conversation,request,{tag:"p",text:"independent interrupted preview"});
  const valid=JSON.parse(stored);
  stored=JSON.stringify([expired,{...expired,owner:"other",scope:"other",until:now+1000,text:"other account"},...valid]);
  denied=true;
  assert.equal(cache("read-worker",conversation,request),"existing received fragment");
  assert.equal(cache("read",conversation,request),"independent interrupted preview");
  assert.equal(cache("read-worker",conversation,"req_different_1234"),"");
  state.user.user_id="unrelated";state.storageKey="unrelated";
  assert.equal(cache("read-worker",conversation,request),"");
  state.user.user_id="owner";state.storageKey="scope";
  now+=1800001;
  assert.equal(cache("read-worker",conversation,request),"","expired text is still rejected");
  assert.equal(cache("read",conversation,request),"");
  denied=false;
  assert.equal(cache("read-worker",conversation,request),"");
  assert.equal(stored,"[]","normal optional pruning resumes");
});

test("bounded interrupted previews never retain half of a Unicode character at the display limit",()=>{
  const start=source.indexOf("  const previewCacheKey =");
  const end=source.indexOf("  function consumeNativeSseFrame(",start);
  assert.ok(start>=0&&end>start);
  const state={user:{user_id:"owner"},storageKey:"scope"};
  let stored="";
  const sessionStorage={getItem:()=>stored,setItem:(_key,value)=>{stored=value;},removeItem:()=>{stored="";}};
  const cache=vm.runInNewContext(source.slice(start,end)+"\ninterruptedTextCache",
    {state,sessionStorage,Date:{now:()=>100000}});
  const conversation="conv",request="req_preview_unicode_1234";
  const split="x".repeat(31999),fits="x".repeat(31998)+"😀";
  for(const [raw,expected] of [[split+"😀tail",split],[fits+"tail",fits],["ordinary 😀 text","ordinary 😀 text"]]){
    assert.equal(cache("save-worker",conversation,request,raw),true);
    assert.equal(cache("read-worker",conversation,request),expected);
    cache("save",conversation,request,{tag:"p",text:raw});
    assert.equal(cache("read",conversation,request),expected);
  }
  cache("save",conversation,request,{tag:"div",children:[{tag:"span",text:"x".repeat(31998)},
    {tag:"span",text:"a😀tail"},{tag:"span",text:"must not replace clipped character"}]});
  assert.equal(cache("read",conversation,request),"x".repeat(31998)+"a");
  assert.equal(cache("read-worker",conversation,request),"ordinary 😀 text","the independent checkpoint remains unchanged");
  cache("save",conversation,request,{tag:"span",text:"a".repeat(40000)});
  assert.equal(cache("read",conversation,request).length,32000);
});

test("a clipped Markdown line does not make the partial end of a URL clickable",()=>{
  const rendererSource=readFileSync("app/chat_renderer_v2.js","utf8");
  class Element{
    constructor(tag){this.tag=tag;this.children=[];this.style={};this.attrs={};this.value="";}
    appendChild(child){this.children.push(child);return child;}
    setAttribute(key,value){this.attrs[key]=value;}
    set textContent(value){this.value=String(value);}
    get textContent(){return this.value+this.children.map(c=>c.textContent).join("");}
  }
  const doc={createElement:tag=>new Element(tag),createTextNode:text=>({textContent:text})};
  const renderer=vm.runInNewContext(rendererSource+"\nwindow.Chat2APISafeRenderer",
    {window:{},document:doc,URL});
  const allLinks=host=>[...(host.tag==="a"?[host]:[]),...(host.children||[]).flatMap(allLinks)];
  for(const prefix of ["","## ","- ","- [x] ","- item\n  ","- parent\n  - ","> "]){
    const tail=prefix+"See https://example.test/complete and https://example.test/par";
    const cut=suffix=>{
      const host=new Element("host");
      renderer.renderMarkdown(host,"x".repeat(120000-tail.length-2)+"\n\n"+tail+suffix);
      return host;
    };
    const clipped=cut("tial");
    assert.deepEqual(allLinks(clipped).map(a=>a.href),["https://example.test/complete"],
      "the cutoff URL prefix must not become a different clickable destination: "+prefix);
    assert.ok(clipped.textContent.includes("https://example.test/par"));
    assert.deepEqual(allLinks(cut("\nnext line")).map(a=>a.href),
      ["https://example.test/complete","https://example.test/par"]);
    const complete=new Element("host");
    renderer.renderMarkdown(complete,tail);
    assert.deepEqual(allLinks(complete).map(a=>a.href),
      ["https://example.test/complete","https://example.test/par"]);
  }
});

test("a clipped Markdown opening fence keeps the received delimiter visible, not an empty code toolbar",()=>{
  const rendererSource=readFileSync("app/chat_renderer_v2.js","utf8");
  class Element{
    constructor(tag){this.tag=tag;this.children=[];this.style={};this.attrs={};this.value="";this.className="";}
    appendChild(child){this.children.push(child);return child;}
    append(...children){this.children.push(...children);}
    setAttribute(key,value){this.attrs[key]=value;}
    addEventListener(){}
    set textContent(value){this.value=String(value);}
    get textContent(){return this.value+this.children.map(c=>c.textContent).join("");}
  }
  const doc={createElement:tag=>new Element(tag),createTextNode:text=>({textContent:text})};
  const renderer=vm.runInNewContext(rendererSource+"\nwindow.Chat2APISafeRenderer",
    {window:{},document:doc});
  const collect=(host,tag)=>[...(host.tag===tag?[host]:[]),...(host.children||[]).flatMap(c=>collect(c,tag))];
  const fence=String.fromCharCode(96).repeat(3);
  for(const [prefix,opening,suffix] of [
    ["",fence+"py","thon"],["","~~~py","thon"],["- ",fence+"py","thon"],
    ["- item\n  ",fence+"py","thon"],["> ",fence+"py","thon"],["Python\n",fence,"python"],
  ]){
    const tail=prefix+opening;
    const render=suffix=>{
      const host=new Element("host");
      renderer.renderMarkdown(host,"x".repeat(120000-tail.length-2)+"\n\n"+tail+suffix);
      return host;
    };
    const cut=render(suffix+"\nprint(1)");
    assert.equal(collect(cut,"pre").length,0,"clipped opener is not a proven code block: "+prefix);
    assert.equal(collect(cut,"button").length,0,"there is no empty code-copy toolbar");
    assert.ok(cut.textContent.includes(opening),"visible received delimiter is preserved");
    const boundary=render("\nprint(1)");
    assert.equal(collect(boundary,"pre").length,1,"complete opening line still renders code");
    assert.equal(collect(boundary,"button").length,2,"existing code actions unchanged");
  }
});

test("local assistant history truncation retains complete UTF-16 pairs even at the shared cache boundary",()=>{
  const start=source.indexOf("  function persistHistorySnapshot(");
  const end=source.indexOf("  function serverConversationPayload(",start);
  assert.ok(start>=0&&end>start);
  const notice="\n\n[本地缓存仅保留部分内容；完整回答会在服务端同步后恢复]";
  const cases=[
    {limit:80, prefix:79-notice.length, suffix:notice},
    {limit:5,prefix:4,suffix:""},
  ];
  for(const {limit,prefix,suffix} of cases){
    const raw="a".repeat(prefix)+"😀"+"b".repeat(90);
    const prim={id:"reply",role:"assistant",content:raw};
    const state={storageKey:"own-cache",activeConversationId:"own",conversations:[
      {id:"own",updatedAt:"2026-01-01",messages:[prim]},
    ]};
    let saved="";
    const persist=vm.runInNewContext(source.slice(start,end)+"\npersistHistorySnapshot",{
      state,MAX_CONVERSATIONS:10,MAX_LOCAL_MESSAGES:10,MAX_LOCAL_MESSAGE_CHARS:256000,
      MAX_LOCAL_HISTORY_CHARS:limit,LOCAL_TRUNCATION_NOTICE:notice,
      hasPersistableConversation:()=>true,compareRecentConversations:()=>0,
      normalizeMessageContent:(content,_role,n)=>content.slice(0,n),
      localStorage:{setItem:(_key,value)=>{saved=value}},toast(){},
    });
    persist();
    const actual=JSON.parse(saved)[0].messages[0].content;
    assert.equal(actual,"a".repeat(prefix)+suffix,"must not persist the first half of the next character");
    assert.equal(prim.content,raw,"in-memory received text must not change");
    assert.ok(actual.length<=limit);
    prim.content="a".repeat(prefix-1)+"😀"+"b".repeat(90);
    persist();
    assert.equal(JSON.parse(saved)[0].messages[0].content,"a".repeat(prefix-1)+"😀"+suffix,
      "a complete pair at the boundary must remain intact");
  }
});

test("read-only interrupted text projection preserves already received leading and trailing whitespace",()=>{
  const start=source.indexOf("  const previewCacheKey =");
  const end=source.indexOf("  function consumeNativeSseFrame(",start);
  assert.ok(start>=0&&end>start);
  const state={user:{user_id:"owner"},storageKey:"scope"};
  let stored="";
  const sessionStorage={getItem:()=>stored,setItem:(_key,value)=>{stored=value;},removeItem:()=>{stored="";}};
  const cache=vm.runInNewContext(source.slice(start,end)+"\ninterruptedTextCache",
    {state,sessionStorage,Date:{now:()=>100000}});
  const conversation="conv",request="req_preview_spaces_1234";
  const code="    print('ok')\n  ";
  cache("save-worker",conversation,request,"independent checkpoint");
  cache("save",conversation,request,{tag:"div",children:[
    {tag:"div",children:[]},
    {tag:"pre",children:[{tag:"code",text:code}]},
    {tag:"button",text:"must not enter preview",control:true},
    {tag:"div",children:[]},
  ]});
  assert.equal(cache("read",conversation,request),code,
    "original indentation and trailing whitespace are not projection delimiters");
  cache("save",conversation,request,{tag:"div",children:[
    {tag:"p",text:"ordinary first"},{tag:"p",text:"second  "},
  ]});
  assert.equal(cache("read",conversation,request),"ordinary first\nsecond  ",
    "interior block delimiters remain, synthetic trailing delimiters do not");
  const prefix="x".repeat(31999);
  cache("save",conversation,request,{tag:"div",children:[
    {tag:"div",children:[]},{tag:"pre",text:prefix+"😀tail"},
  ]});
  assert.equal(cache("read",conversation,request),prefix,
    "leading synthetic separators cannot consume the UTF-16 lookahead");
  cache("save",conversation,request,{tag:"div",text:"   \n  "});
  assert.equal(cache("read",conversation,request),"","whitespace-only preview is still empty");
  assert.equal(cache("read-worker",conversation,request),"independent checkpoint");
});

test("cancelled unverified replies use the same inert presentation as interrupted failures",()=>{
  const start=source.indexOf("        const nativeRenderer = window.Chat2APINativeRendererV1;");
  const end=source.indexOf("          if (!message.pending && message.recoveryStatus === \"completed\" &&",start);
  assert.ok(start>=0&&end>start);
  // Exercise the actual render decision in isolation; no requests or controls
  // are executed, and the fixture does not establish any terminal evidence.
  const render=(recoveryStatus,snapshot)=>{
    const calls=[];
    const message={role:"assistant",requestId:"req_local_cancelled_1234",pending:false,recoveryStatus,content:"received fragment"};
    const body={setAttribute(){}};
    const result=vm.runInNewContext("let nativeRendered=false,interruptedUnverified=false; if(true){"+source.slice(start,end)+
      "\n}}; ({nativeRendered,interruptedUnverified})",{
        window:{
          Chat2APINativeRendererV1:{renderNativeSnapshot:(_body,_snapshot,_refs,interaction,options)=>{
            calls.push(["native",typeof interaction,options?.interruptedPreview===true]);return true;
          }},
          Chat2APISafeRenderer:{renderMarkdown:()=>calls.push(["ordinary"])},
        },
        message,body,snapshot,conversation:{id:"conv"},
        referencesForMessage:()=>[],
        nativePlaybackOptions:()=>({playback:true}),
        interruptedTextCache:()=>"independent partial",
        renderInterruptedFallback:(_body,primary,preview)=>calls.push(["inert",primary,preview]),
        submitNativeInteraction:()=>{throw Error("fixture must not dispatch")},
      });
    return {nativeRendered:result.nativeRendered,interruptedUnverified:result.interruptedUnverified,calls};
  };
  for(const status of ["cancelled","error","stalled"]){
    const fallback=render(status,null);
    assert.equal(fallback.interruptedUnverified,true,status);
    assert.deepEqual(fallback.calls,[["inert","received fragment","independent partial"]],status);
    const provisional=render(status,{finality:"live-provisional",revision:1});
    assert.equal(provisional.interruptedUnverified,true,status);
    assert.deepEqual(provisional.calls,[["native","object",true]],status);
  }
  for(const status of ["not_found","request_mismatch","invalid_request"]){
    const fallback=render(status,null);
    assert.equal(fallback.interruptedUnverified,true,status);
    assert.deepEqual(fallback.calls,[["inert","received fragment","independent partial"]],status);
    const provisional=render(status,{finality:"live-provisional",revision:1});
    assert.equal(provisional.interruptedUnverified,true,status);
    assert.deepEqual(provisional.calls,[["native","object",true]],status);
    const verified=render(status,{finality:"verified-final",revision:1});
    assert.equal(verified.interruptedUnverified,false,status+": retain verified rendering");
    assert.deepEqual(verified.calls,[["native","object",false]],status+": no remote interaction");
  }
  const complete=render("completed",null);
  assert.equal(complete.interruptedUnverified,false);
  assert.deepEqual(complete.calls,[["ordinary"]]);
  const verified=render("completed",{finality:"verified-final",revision:1});
  assert.equal(verified.interruptedUnverified,false);
  assert.deepEqual(verified.calls,[["native","function",false]]);
});

test("overlong formula display preserves the exact complete Unicode prefix before its notice",()=>{
  const rendererSource=readFileSync("app/chat_renderer_v2.js","utf8");
  class Element{
    constructor(tag){this.tag=tag;this.children=[];this.style={};this.value="";}
    appendChild(child){this.children.push(child);return child;}
    set textContent(value){this.value=String(value);}
    get textContent(){return this.value+this.children.map(c=>c.textContent).join("");}
  }
  const doc={createElement:tag=>new Element(tag),createTextNode:text=>({textContent:text})};
  const rendered=[];
  const renderer=vm.runInNewContext(rendererSource+"\nwindow.Chat2APISafeRenderer",
    {window:{katex:{render:(tex,target,options)=>{rendered.push([tex,options.displayMode]);target.textContent=tex;}}},document:doc});
  const limit=4096, notice="\n[公式过长，未完整渲染]";
  const prefix="a".repeat(limit-1), split=prefix+"😀"+"+b";
  const renderers=[
    (host,tex)=>renderer.renderMarkdown(host,"$$"+tex+"$$"),
    (host,tex)=>renderer.renderMarkdown(host,"Formula $"+tex+"$"),
    (host,tex)=>renderer.renderRichBlocks(host,[{type:"math",tex}]),
  ];
  for(const render of renderers){
    rendered.length=0;
    const host=new Element("host");
    render(host,split);
    assert.equal(rendered.length,0,"overlong formula must not invoke KaTeX");
    assert.ok(host.textContent.endsWith(prefix+notice),"a partial Unicode character is not displayable formula source");
    assert.ok(!host.textContent.includes("\uD83D"),"no unpaired high surrogate before the truncation notice");
    const completePair=new Element("host");
    render(completePair,"a".repeat(limit-2)+"😀"+"+b");
    assert.ok(completePair.textContent.endsWith("a".repeat(limit-2)+"😀"+notice));
    const ordinary=new Element("host");
    render(ordinary,"a".repeat(limit)+"+b");
    assert.ok(ordinary.textContent.endsWith("a".repeat(limit)+notice));
    rendered.length=0;
    const exact=new Element("host");
    render(exact,"a".repeat(limit-2)+"😀");
    assert.equal(rendered.length,1,"exactly bounded valid formula still reaches KaTeX");
    assert.ok(exact.textContent.endsWith("a".repeat(limit-2)+"😀"));
  }
});


test("durable pending SSE retains the unverified exact prefix when fallback GET cannot complete",async()=>{
  const assistant={id:"message_pending_fixture",requestId:"req_pending_fixture_529",role:"assistant",
    content:"A😀",pending:true,lastEventId:7};
  const conversation={id:"fixture-conversation",messages:[assistant]};
  const state={user:{user_id:"owner"},storageKey:"fixture-owner",conversations:[conversation],recoveryInFlight:new Set()};
  const payload={status:"recovering",terminal:false,persistence_pending:true,
    partial_text:"A😀B",partial_text_available:true,partial_text_unverified:true};
  const frame="event: recovery.pending\ndata: "+JSON.stringify(payload)+"\n\n";
  const api=vm.runInNewContext(recoverySource+"\nwindow.Chat2APIStreamRecoveryV1",
    {window:{},AbortController,TextDecoder,setTimeout,clearTimeout});
  const calls=[];
  const ctx={state,window:{Chat2APIStreamRecoveryV1:{create:config=>api.create({...config,
    maxDurationMs:1000,pollIntervalMs:250,fetcher:async(url,options)=>{
      calls.push({url,method:options.method,credentials:options.credentials});
      if(url.endsWith("/events?after=7"))return new Response(frame,{headers:{"Content-Type":"text/event-stream"}});
      assert.ok(url.endsWith("/recovery"));
      // The real polling controller must time out without redispatching.
      return new Response("",{status:503});
    }})}},appendDelta:(row,v)=>{row.content+=String(v||"");},limitAssistantText:productionLimit,
    saveHistory(){},currentConversation:()=>conversation,renderMessages(){},resizeComposer(){},
    applyMessageReferences:()=>{throw Error("pending must not attach references");}};
  const parserStart=source.indexOf("  function consumeSseFrame(");
  const parserEnd=source.indexOf("  function recoveryStatusLabel(",parserStart);
  const start=source.indexOf("  function makeRecoveryController(");
  const end=source.indexOf("  function assistantMessageForRequest(",start);
  const run=vm.runInNewContext(source.slice(parserStart,parserEnd)+"\n"+source.slice(start,end)+"\nrecoverPendingMessage",ctx);
  const result=await run(conversation,assistant);
  assert.equal(result.status,"recovery_timeout");
  assert.equal(assistant.pending,true);
  assert.equal(assistant.recoveryStatus,"recovery_timeout");
  assert.equal(assistant.content,"A😀B","received checkpoint must not be hidden while the original GET is temporarily unavailable");
  assert.equal(assistant.provisionalRecoveryText,true);
  assert.equal(assistant.lastEventId,7);
  assert.ok(!assistant.replayTerminalStatus);
  assert.ok(calls.length>=2);
  assert.equal(calls[0].url,"/api/user/chat/requests/"+assistant.requestId+"/events?after=7");
  assert.ok(calls.every(c=>c.method==="GET"&&c.credentials==="same-origin"&&c.url.includes(assistant.requestId)));
  assert.ok(calls.slice(1).every(c=>c.url.endsWith("/recovery")));
  assert.equal(state.recoveryInFlight.size,0);
});

test("bare completion replay marker never certifies retained provisional text when final GET is unavailable",async()=>{
  const api=vm.runInNewContext(recoverySource+"\nwindow.Chat2APIStreamRecoveryV1",
    {window:{},AbortController,TextDecoder,setTimeout,clearTimeout});
  const prefix="[received fragment](https://example.org/fixture)";
  for(const outcome of ["invalid","unavailable","complete","canonical-delta","empty-delivery","empty-choice"]){
    const assistant={id:"message_marker_fixture",requestId:"req_marker_fixture_532",role:"assistant",
      content:prefix,pending:true,lastEventId:7,provisionalRecoveryText:true};
    const conversation={id:"fixture-conversation",messages:[assistant]};
    const state={user:{user_id:"owner"},storageKey:"fixture-owner",conversations:[conversation],recoveryInFlight:new Set()};
    const calls=[];
    const marker="id: 9\nevent: delivery.completed\ndata: {\"text_chars\":8}\n\n";
    const delta="id: 8\nevent: delivery.delta\ndata: {\"delta\":\"canonical fragment\"}\n\n";
    const emptyDelivery="id: 8\nevent: delivery.delta\ndata: {\"delta\":\"\"}\n\n";
    const emptyChoice="id: 8\nevent: message\ndata: {\"choices\":[{\"delta\":{\"content\":null}}]}\n\n";
    const ctx={state,window:{Chat2APIStreamRecoveryV1:{create:config=>api.create({...config,
      maxDurationMs:1000,pollIntervalMs:250,fetcher:async(url,options)=>{
        calls.push([url,options.method]);
        if(url.endsWith("/events?after=7"))return new Response((outcome==="canonical-delta"?delta:outcome==="empty-delivery"?emptyDelivery:outcome==="empty-choice"?emptyChoice:"")+marker);
        assert.ok(url.endsWith("/recovery"));
        if(outcome==="complete")return new Response(JSON.stringify({request_id:assistant.requestId,
          status:"completed",terminal:true,response_text_available:true,response_text:"authoritative final"}));
        if(outcome==="unavailable")return new Response("",{status:503});
        return new Response("{",{status:200});
      }})}},appendDelta:(row,v)=>{row.content+=String(v||"");},limitAssistantText:productionLimit,
      saveHistory(){},currentConversation:()=>conversation,renderMessages(){},resizeComposer(){},applyMessageReferences(){}};
    const parserStart=source.indexOf("  function consumeSseFrame(");
    const parserEnd=source.indexOf("  function recoveryStatusLabel(",parserStart);
    const start=source.indexOf("  function makeRecoveryController(");
    const end=source.indexOf("  function assistantMessageForRequest(",start);
    const run=vm.runInNewContext(source.slice(parserStart,parserEnd)+"\n"+source.slice(start,end)+"\nrecoverPendingMessage",ctx);
    const result=await run(conversation,assistant);
    assert.equal(assistant.lastEventId,9);
    if(outcome==="complete"){
      assert.equal(result.status,"completed");
      assert.equal(assistant.content,"authoritative final");
      assert.equal(assistant.pending,false);
      assert.equal(assistant.provisionalRecoveryText,false);
    }else{
      assert.equal(result.status,"recovery_unavailable");
      assert.equal(assistant.pending,true);
      assert.equal(assistant.recoveryStatus,"recovery_unavailable");
      assert.equal(assistant.content,outcome==="canonical-delta"?"canonical fragment":prefix);
      assert.equal(assistant.provisionalRecoveryText,outcome!=="canonical-delta",
        "a marker is not received canonical body evidence");
    }
    assert.ok(calls.length>=2);
    assert.ok(calls.every(([url,method])=>method==="GET"&&url.includes(assistant.requestId)));
    assert.equal(state.recoveryInFlight.size,0);
  }
});

test("bodyless completed recovery terminal/reset keeps an unverified body until owner GET confirms availability",async()=>{
  const api=vm.runInNewContext(recoverySource+"\nwindow.Chat2APIStreamRecoveryV1",
    {window:{},AbortController,TextDecoder,setTimeout,clearTimeout});
  for(const eventName of ["recovery.terminal","replay.reset"]){
    for(const mode of ["invalid","textless","final"]){
      const prefix="received unverified table fragment";
      const assistant={id:"message_textless_fixture",requestId:"req_textless_fixture_533",role:"assistant",
        content:prefix,pending:true,lastEventId:7,provisionalRecoveryText:true};
      const conversation={id:"fixture-conversation",messages:[assistant]};
      const state={user:{user_id:"owner"},storageKey:"fixture-owner",conversations:[conversation],recoveryInFlight:new Set()};
      const calls=[];
      const marker="id: 8\nevent: "+eventName+"\ndata: "+JSON.stringify({status:"completed",terminal:true})+"\n\n";
      const ctx={state,window:{Chat2APIStreamRecoveryV1:{create:config=>api.create({...config,
        fetcher:async(url,options)=>{
          calls.push([url,options.method]);
          if(url.endsWith("/events?after=7"))return new Response(marker);
          assert.ok(url.endsWith("/recovery"));
          if(mode==="invalid")return new Response("{",{status:200});
          return new Response(JSON.stringify({request_id:assistant.requestId,status:"completed",terminal:true,
            response_text_available:mode==="final",response_text:mode==="final"?"authoritative final":""}));
        }})}},appendDelta:(row,v)=>{row.content+=String(v||"");},limitAssistantText:productionLimit,
        saveHistory(){},currentConversation:()=>conversation,renderMessages(){},resizeComposer(){},applyMessageReferences(){}};
      const parserStart=source.indexOf("  function consumeSseFrame(");
      const parserEnd=source.indexOf("  function recoveryStatusLabel(",parserStart);
      const start=source.indexOf("  function makeRecoveryController(");
      const end=source.indexOf("  function assistantMessageForRequest(",start);
      const run=vm.runInNewContext(source.slice(parserStart,parserEnd)+"\n"+source.slice(start,end)+"\nrecoverPendingMessage",ctx);
      const result=await run(conversation,assistant);
      assert.equal(assistant.lastEventId,8);
      assert.equal(assistant.pending,mode==="invalid");
      assert.equal(result.status,mode==="invalid"?"recovery_unavailable":mode==="textless"?"completed_without_text":"completed");
      assert.equal(assistant.content,mode==="final"?"authoritative final":prefix);
      assert.equal(assistant.provisionalRecoveryText,mode!=="final",eventName+" "+mode);
      assert.equal(calls.length,2);
      assert.ok(calls.every(([url,method])=>method==="GET"&&url.includes(assistant.requestId)));
    }
  }
});

test("pending checkpoint cannot regress, advance cursor, attach references or become terminal",()=>{
  const start=source.indexOf("  function consumeSseFrame(");
  const end=source.indexOf("  function recoveryStatusLabel(",start);
  const parser=vm.runInNewContext(source.slice(start,end)+"\nconsumeSseFrame",{
    appendDelta:(row,v)=>{row.content+=String(v||"");},limitAssistantText:productionLimit,
    applyMessageReferences:()=>{throw Error("pending must not attach references");}
  });
  const good={status:"recovering",terminal:false,persistence_pending:true,partial_text:"A😀BC",
    partial_text_available:true,partial_text_unverified:true};
  const frame=(data,id=null)=>(id===null?"":"id: "+id+"\n")+"event: recovery.pending\ndata: "+JSON.stringify(data)+"\n\n";
  for(const [data,id] of [
    [{...good,terminal:true},null],[{...good,status:"completed"},null],
    [{...good,persistence_pending:false},null],[{...good,partial_text_available:false},null],
    [{...good,partial_text_unverified:false},null],[{...good,partial_text:null},null],
    [{...good,partial_text:"A"},null],[{...good,partial_text:"A😀"},null],
    [{...good,partial_text:"Z😀BCDEF"},null],[good,8]
  ]){
    const row={content:"A😀",lastEventId:7,pending:true};
    assert.equal(parser(frame(data,id),row),false);
    assert.equal(row.content,"A😀");
    assert.equal(row.lastEventId,7);
    assert.notEqual(row.provisionalRecoveryText,true);
    assert.equal(row.pending,true);
  }
  const row={content:"A😀",lastEventId:7,pending:true};
  assert.equal(parser(frame({...good,references:[{id:"not-an-authoritative-reference"}]}),row),false);
  assert.equal(row.content,"A😀BC");
  assert.equal(row.lastEventId,7);
  assert.equal(row.provisionalRecoveryText,true);
  parser("id: 8\nevent: delivery.delta\ndata: "+JSON.stringify({delta:"authoritative fixture"})+"\n\n",row);
  assert.equal(row.content,"authoritative fixture");
  assert.equal(row.provisionalRecoveryText,false);
  assert.equal(row.lastEventId,8);
});


test("pending read failures keep explicitly provisional checkpoints inert without closing recovery",()=>{
  const start=source.indexOf("        const nativeRenderer = window.Chat2APINativeRendererV1;");
  const end=source.indexOf("          if (!message.pending && message.recoveryStatus === \"completed\" &&",start);
  assert.ok(start>=0&&end>start);
  const render=(recoveryStatus,snapshot=null,provisionalRecoveryText=true,pending=true,nativeAccept=true)=>{
    const calls=[];
    const message={role:"assistant",requestId:"req_pending_read_fixture",pending,recoveryStatus,
      provisionalRecoveryText,content:"received fragment"};
    const body={setAttribute(){}};
    const result=vm.runInNewContext("let nativeRendered=false,interruptedUnverified=false; if(true){"+source.slice(start,end)+
      "\n}}; ({nativeRendered,interruptedUnverified})",{
        window:{
          Chat2APINativeRendererV1:{renderNativeSnapshot:(_body,_snapshot,_refs,interaction,options)=>{
            calls.push(["native",typeof interaction,options?.interruptedPreview===true,options?.playback===true]);return nativeAccept;
          }},
          Chat2APISafeRenderer:{renderMarkdown:()=>calls.push(["ordinary"])},
        },
        message,body,snapshot,conversation:{id:"conv"},
        referencesForMessage:()=>[],
        nativePlaybackOptions:()=>({playback:true}),
        interruptedTextCache:()=>"independent partial",
        renderInterruptedFallback:(_body,primary,preview,_textless,unavailable)=>calls.push(["inert",primary,preview,unavailable]),
        submitNativeInteraction:()=>{throw Error("fixture must not dispatch")},
      });
    assert.equal(message.pending,pending);
    assert.equal(message.recoveryStatus,recoveryStatus);
    assert.equal(message.content,"received fragment");
    return {nativeRendered:result.nativeRendered,interruptedUnverified:result.interruptedUnverified,calls};
  };
  for(const status of ["recovery_timeout","polling_stopped","auth_required","recovery_unavailable","invalid_response","recovery_failed","recovery_error"]){
    const fallback=render(status);
    assert.equal(fallback.interruptedUnverified,true,status);
    assert.deepEqual(fallback.calls,[["inert","received fragment","independent partial",true]],status);
    const provisional=render(status,{finality:"live-provisional",revision:1});
    assert.equal(provisional.interruptedUnverified,true,status);
    assert.deepEqual(provisional.calls,[["native","object",true,false]],status);
    const unsafe=render(status,{finality:"live-provisional",revision:1},true,true,false);
    assert.deepEqual(unsafe.calls,[["native","object",true,false],["inert","received fragment","independent partial",true]]);
    const verified=render(status,{finality:"verified-final",revision:1});
    assert.equal(verified.interruptedUnverified,false,status+": independently verified content remains readable");
    assert.deepEqual(verified.calls,[["native","object",false,false]],status+": no remote callback");
    const rejectedVerified=render(status,{finality:"verified-final",revision:1},true,true,false);
    assert.equal(rejectedVerified.interruptedUnverified,true);
    assert.deepEqual(rejectedVerified.calls,[["native","object",false,false],["inert","received fragment","independent partial",true]]);
    const ordinary=render(status,null,false);
    assert.equal(ordinary.interruptedUnverified,false,status+": do not infer provenance");
    assert.deepEqual(ordinary.calls,[["ordinary"]],status);
  }
  for(const status of ["streaming","running","recovering","queued"]){
    const live=render(status);
    assert.equal(live.interruptedUnverified,false,status+": ordinary active streaming unchanged");
    assert.deepEqual(live.calls,[["ordinary"]],status);
  }
  assert.deepEqual(render("completed",null,false,false).calls,[["ordinary"]]);
});

test("content-free delivery events cannot erase a received provisional checkpoint",()=>{
  const deltaStart=source.indexOf("  function appendDelta(");
  const deltaEnd=source.indexOf("  class StreamResponseError",deltaStart);
  const textStart=source.indexOf("  function appendAssistantText(");
  const textEnd=source.indexOf("  function normalizeMessageContent(",textStart);
  const parserStart=source.indexOf("  function consumeSseFrame(");
  const parserEnd=source.indexOf("  function recoveryStatusLabel(",parserStart);
  const parser=vm.runInNewContext(source.slice(textStart,textEnd)+"\n"+source.slice(deltaStart,deltaEnd)+"\n"+
    source.slice(parserStart,parserEnd)+"\nconsumeSseFrame",{limitAssistantText:productionLimit});
  const prefix="received provisional | A | B |";
  const events=[
    ["delivery.delta",{}],["delivery.delta",{delta:""}],["delivery.delta",{delta:null}],
    ["message",{choices:[{delta:{content:""}}]}],
    ["message",{choices:[{delta:{content:null}}]}],
    ["message",{choices:[{delta:{content:[]}}]}],
    ["message",{choices:[{delta:{content:[{text:""},{type:"image",image_url:"fixture"}]}}]}],
    ["message",{choices:[{delta:{content:[{text:"",content:"ignored by appendDelta"}]}}]}],
  ];
  const observed=[];
  for(const [event,payload] of events){
    const row={content:prefix,provisionalRecoveryText:true,lastEventId:7};
    const frame=(seq,name,data)=>"id: "+seq+"\nevent: "+name+"\ndata: "+JSON.stringify(data);
    assert.equal(parser(frame(8,event,payload),row),false);
    observed.push([event,JSON.stringify(payload),row.content,row.provisionalRecoveryText,row.lastEventId]);
    assert.equal(parser(frame(9,"delivery.completed",{}),row),true);
    observed.push([event,"after marker",row.content,row.provisionalRecoveryText,row.lastEventId]);
  }
  assert.deepEqual(observed,events.flatMap(([event,payload])=>[[event,JSON.stringify(payload),prefix,true,8],[event,"after marker",prefix,true,9]]));
  for(const [event,payload,expected] of [
    ["delivery.delta",{delta:" "}," "],
    ["delivery.delta",{delta:"canonical"},"canonical"],
    ["message",{choices:[{delta:{content:[{text:""},{content:"canonical"},{text:"!"}]}}]},"canonical!"],
    ["message",{choices:[{delta:{content:"canonical"}}]},"canonical"],
  ]){
    const row={content:prefix,provisionalRecoveryText:true,lastEventId:7};
    assert.equal(parser("id: 8\nevent: "+event+"\ndata: "+JSON.stringify(payload),row),false);
    assert.equal(row.content,expected);
    assert.equal(row.provisionalRecoveryText,false);
    assert.equal(row.lastEventId,8);
  }
});

test("long assistant body cutoff preserves complete UTF-16 characters and a stable truncation marker",()=>{
  const textStart=source.indexOf("  function limitAssistantText(");
  const textEnd=source.indexOf("  function normalizeMessageContent(",textStart);
  const deltaStart=source.indexOf("  function appendDelta(");
  const deltaEnd=source.indexOf("  class StreamResponseError",deltaStart);
  const {limitAssistantText,appendDelta}=vm.runInNewContext(source.slice(textStart,textEnd)+"\n"+
    source.slice(deltaStart,deltaEnd)+"\n({limitAssistantText,appendDelta})",{
      MAX_ASSISTANT_MESSAGE_CHARS:assistantLimit,ASSISTANT_TRUNCATION_NOTICE:assistantNotice});
  const available=assistantLimit-assistantNotice.length;
  const prefix="长".repeat(available-1);
  const raw=prefix+"😀"+"后".repeat(assistantNotice.length+5);
  const shown=limitAssistantText(raw);
  assert.equal(shown===prefix+"\n"+assistantNotice,true,"omit only the cut pair and use a separator before the existing truncation notice");
  assert.equal(shown.length,assistantLimit);
  assert.ok(!/[\uD800-\uDFFF]/u.test(shown));
  assert.equal(limitAssistantText(shown),shown);
  const row={content:""};
  appendDelta(row,prefix);
  appendDelta(row,"😀"+"后".repeat(assistantNotice.length+5));
  assert.equal(row.content,shown);
  for(const extra of ["x","xyz","😀",[{text:"more"}]]){
    appendDelta(row,extra);
    assert.equal(row.content,shown,"later deltas must not change the truncation notice or invent a suffix");
  }
  const exact="长".repeat(available-2)+"😀";
  assert.equal(limitAssistantText(exact+"后".repeat(assistantNotice.length+1)),exact+assistantNotice);
  const short="长".repeat(assistantLimit-2)+"😀";
  assert.equal(limitAssistantText(short),short);
  assert.equal(limitAssistantText("x".repeat(assistantLimit+1)),"x".repeat(available)+assistantNotice);
});

async function assertCanonicalCursorSurvivesPollFailure(activeCases){
  const api=vm.runInNewContext(recoverySource+"\nwindow.Chat2APIStreamRecoveryV1",
    {window:{},AbortController,TextDecoder,setTimeout,clearTimeout});
  for(const active of activeCases){
    const assistant={id:"message_poll_cursor_fixture",requestId:"req_poll_cursor_fixture_541",role:"assistant",
      content:"A😀",pending:true,lastEventId:7};
    const conversation={id:"fixture-conversation",messages:[assistant]};
    const state={user:{user_id:"owner"},storageKey:"fixture-owner",conversations:[conversation],recoveryInFlight:new Set()};
    const calls=[];
    let round=0,polls=0;
    const ctx={state,window:{Chat2APIStreamRecoveryV1:{create:config=>api.create({...config,
      maxDurationMs:1000,pollIntervalMs:250,fetcher:async(url,options)=>{
        calls.push([round,url,options.method,options.credentials,options.headers["Last-Event-ID"]]);
        if(url.includes("/events?after=")){
          if(round===0)return new Response("",{status:503});
          // The owner journal returns only events after the caller's cursor.
          const after=Number(new URL(url,"https://fixture.invalid").searchParams.get("after"));
          const frames=[{id:8,delta:" B"},{id:9,delta:" C"}]
            .filter(item=>item.id>after).map(item=>"id: "+item.id+"\nevent: delivery.delta\ndata: "+
              JSON.stringify({delta:item.delta})+"\n\n").join("");
          return new Response(frames);
        }
        assert.ok(url.endsWith("/recovery"));
        if(round===2)return new Response(JSON.stringify({request_id:assistant.requestId,status:"completed",
          terminal:true,response_text_available:true,response_text:"A😀 B C final"}));
        if(round===0&&polls++===0)return new Response(JSON.stringify({request_id:assistant.requestId,
          terminal:false,active:true,recoverable:true,retry_after_ms:250,
          last_event_id:9,response_text:"",response_text_available:false,...active}));
        // The next read cannot settle this request; leave it recoverable.
        return new Response("{",{status:200});
      }})}},appendAssistantText:(row,v)=>{row.content=productionLimit(row.content+v);},
      limitAssistantText:productionLimit,saveHistory(){},currentConversation:()=>conversation,
      renderMessages(){},resizeComposer(){},applyMessageReferences(){}};
    const appendStart=source.indexOf("  function appendDelta(");
    const appendEnd=source.indexOf("  class StreamResponseError",appendStart);
    const parserStart=source.indexOf("  function consumeSseFrame(");
    const parserEnd=source.indexOf("  function recoveryStatusLabel(",parserStart);
    const start=source.indexOf("  function makeRecoveryController(");
    const end=source.indexOf("  function assistantMessageForRequest(",start);
    const run=vm.runInNewContext(source.slice(appendStart,appendEnd)+
      source.slice(parserStart,parserEnd)+source.slice(start,end)+"\nrecoverPendingMessage",ctx);
    const result=await run(conversation,assistant);
    assert.equal(result.status,"invalid_response");
    assert.equal(assistant.content,"A😀","unverified polling snapshot may not replace the consumed canonical prefix");
    assert.equal(assistant.pending,true);
    assert.notEqual(assistant.provisionalRecoveryText,true);
    const observed=assistant.lastEventId;
    round=1;
    const next=await run(conversation,assistant);
    assert.equal(observed,7,"active journal head is not a consumed delivery cursor");
    assert.equal(next.status,"invalid_response");
    assert.equal(assistant.content,"A😀 B C","both durable unconsumed deltas must be replayed");
    assert.equal(assistant.lastEventId,9);
    assert.equal(assistant.pending,true);
    assert.notEqual(assistant.provisionalRecoveryText,true);
    assert.equal(state.recoveryInFlight.size,0);
    assert.ok(calls.every(([,url,method,credentials])=>url.includes(assistant.requestId)&&
      method==="GET"&&credentials==="same-origin"));
    assert.ok(calls.some(([r,url,,,header])=>r===1&&url.endsWith("/events?after=7")&&header==="7"));
    round=2;
    const final=await run(conversation,assistant);
    assert.equal(final.status,"completed");
    assert.equal(assistant.content,"A😀 B C final");
    assert.equal(assistant.pending,false);
    assert.notEqual(assistant.provisionalRecoveryText,true);
    assert.ok(calls.some(([r,url,,,header])=>r===2&&url.endsWith("/events?after=9")&&header==="9"));
  }
}

test("bodyless active recovery GET does not skip unconsumed canonical delta on next replay",async()=>{
  await assertCanonicalCursorSurvivesPollFailure([
    {status:"queued",phase:"admission"},
    {status:"running",phase:"generating"},
    {status:"running",phase:"finalizing"},
    {status:"running",partial_text_available:true,partial_text_unverified:true,partial_text:""},
  ]);
});

test("active unverified polling snapshots cannot replace an already consumed canonical prefix",async()=>{
  await assertCanonicalCursorSurvivesPollFailure(["A😀 B","A😀","A","different longer snapshot"]
    .map(partial_text=>({status:"running",phase:"generating",partial_text_available:true,
      partial_text_unverified:true,partial_text})));
});
