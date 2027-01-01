import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync("app/chat_client_v1.js", "utf8");
const start = source.indexOf("  function messageContentWeight(");
const end = source.indexOf("  async function syncServerConversations(", start);
assert.ok(start >= 0 && end > start, "conversation merge helpers must remain extractable");
const retentionHelpers = source.slice(
  source.indexOf("  function hasPersistableConversation("),
  source.indexOf("  function messageContentWeight("),
);
assert.ok(retentionHelpers.includes("function retainRecentConversations("));
const userMessage = (content) => ({role:"user",content});
const referenceHelpersStart = source.indexOf("  function cleanToolReferenceText(");
const referenceHelpersEnd = source.indexOf("  function toolReferencesEqual(", referenceHelpersStart);
assert.ok(referenceHelpersStart >= 0 && referenceHelpersEnd > referenceHelpersStart,
  "production citation normalization helpers must remain extractable");
const context = vm.createContext({
  MAX_MESSAGES:100,
  URL,
  window:{location:{origin:"https://chat.example"}},
});
vm.runInContext(source.slice(referenceHelpersStart, referenceHelpersEnd), context);
const mergeConversation = vm.runInContext(
  source.slice(start, end) + "\nmergeConversation",
  context,
);


test("conversation merge preserves 100 server messages when local cache has only 30", () => {
  const messages = Array.from({length:100},(_,index)=>({
    id:"message_server_" + String(index).padStart(4,"0"),
    role:index % 2 ? "assistant" : "user",
    content:"message " + index,
    createdAt:"2026-11-20T00:" + String(Math.floor(index / 60)).padStart(2,"0") + ":" + String(index % 60).padStart(2,"0") + "Z",
    pending:false,
  }));
  const server = {
    id:"c2a_long_history_0001",
    title:"long server history",
    updatedAt:"2026-11-20T02:00:00Z",
    serverRevision:8,
    messages,
  };
  const local = {
    ...server,
    updatedAt:"2026-11-20T02:00:01Z",
    messages:messages.slice(-30),
  };
  const merged = mergeConversation(server,local);
  assert.equal(merged.messages.length,100);
  assert.equal(merged.messages[0].id,"message_server_0000");
  assert.equal(merged.messages.at(-1).id,"message_server_0099");
});

test("conversation merge keeps remote messages and local-only turns", () => {
  const server = {
    id: "c2a_merge_test_0001",
    title: "server title",
    updatedAt: "2026-11-20T00:00:03Z",
    serverRevision: 3,
    messages: [
      {id: "message_user_0001", role: "user", content: "hello", createdAt: "2026-11-20T00:00:00Z"},
      {id: "message_assistant_01", role: "assistant", content: "partial", pending: true, recoveryStatus: "streaming", createdAt: "2026-11-20T00:00:01Z"},
    ],
  };
  const local = {
    id: server.id,
    title: "local newer title",
    updatedAt: "2026-11-20T00:00:04Z",
    serverRevision: 1,
    messages: [
      {id: "message_user_0001", role: "user", content: "hello", createdAt: "2026-11-20T00:00:00Z"},
      {id: "message_assistant_01", role: "assistant", content: "partial answer with more text", pending: true, recoveryStatus: "streaming", createdAt: "2026-11-20T00:00:01Z"},
      {id: "message_user_0002", role: "user", content: "follow up", createdAt: "2026-11-20T00:00:02Z"},
    ],
  };
  const merged = mergeConversation(server, local);
  assert.equal(merged.title, "local newer title");
  assert.equal(merged.serverRevision, 3);
  assert.equal(merged.messages.length, 3);
  assert.equal(merged.messages[1].content, "partial answer with more text");
  assert.equal(merged.messages[2].id, "message_user_0002");
});

test("a verified completed remote reply wins over a longer stale pending stream", () => {
  const server = {
    id: "c2a_merge_test_0002",
    updatedAt: "2026-11-20T00:00:05Z",
    serverRevision: 4,
    messages: [
      {id: "message_assistant_02", role: "assistant", content: "final", pending: false, recoveryStatus: "completed"},
    ],
  };
  const local = {
    id: server.id,
    updatedAt: "2026-11-20T00:00:06Z",
    messages: [
      {id: "message_assistant_02", role: "assistant", content: "longer but incomplete partial text", pending: true, recoveryStatus: "streaming"},
    ],
  };
  const merged = mergeConversation(server, local);
  assert.equal(merged.messages[0].content, "final");
  assert.equal(merged.messages[0].pending, false);
});

test("a locally completed reply wins over a stale pending server placeholder", () => {
  const server = {
    id: "c2a_merge_test_0003",
    updatedAt: "2026-11-20T00:00:05Z",
    serverRevision: 2,
    messages: [
      {id: "message_assistant_03", role: "assistant", content: "a very long unverified server draft that must never replace the final local answer", pending: true, recoveryStatus: "streaming"},
    ],
  };
  const local = {
    id: server.id,
    updatedAt: "2026-11-20T00:00:06Z",
    messages: [
      {id: "message_assistant_03", role: "assistant", content: "final local reply", pending: false, recoveryStatus: "completed"},
    ],
  };
  const merged = mergeConversation(server, local);
  assert.equal(merged.messages[0].content, "final local reply");
  assert.equal(merged.messages[0].pending, false);
});



test("a same-request completed reply never adopts a longer non-completed history body", () => {
  const final={id:"reply_final_conflict",role:"assistant",requestId:"req_final_conflict_1234",
    content:"confirmed reply",pending:false,recoveryStatus:"completed",lastEventId:8};
  const row=(reply)=>({id:"conv_final_conflict",messages:[reply],serverRevision:4});
  for (const status of ["error","cancelled","stalled","completed_without_text","not_found",
    "request_mismatch","invalid_request",""]) {
    const stale={...final,content:"Unverified or fallback reply from the earlier attempt ".repeat(4),
      recoveryStatus:status,lastEventId:7};
    const result=mergeConversation(row(stale),row(final)).messages[0];
    assert.equal(result.content,final.content,status+" must not be copied into a completed reply");
    assert.equal(result.recoveryStatus,"completed");
    assert.equal(result.pending,false);
    assert.equal(result.lastEventId,8);
  }
  const nativeOnly={...final,content:""};
  const terminalFallback={...final,content:"server generated fallback",recoveryStatus:"error"};
  assert.equal(mergeConversation(row(terminalFallback),row(nativeOnly)).messages[0].content,"",
    "native-only completed replies must not acquire an unrelated fallback body");
  const remoteFinal={...final,content:"authoritative server final"};
  assert.equal(mergeConversation(row(remoteFinal),row(final)).messages[0].content,remoteFinal.content);
  const pending={...final,pending:true,recoveryStatus:"recovering",content:"stale pending ".repeat(10)};
  assert.equal(mergeConversation(row(pending),row(final)).messages[0].content,final.content);
  const unrelated={...final,requestId:"req_other_conflict_1234",content:"other reply",recoveryStatus:"error"};
  assert.equal(mergeConversation(row(unrelated),row(final)).messages[0].content,unrelated.content);
});

test("conversation sync retries transient transport failures with bounded backoff", async () => {
  const syncStart = source.indexOf("  function scheduleConversationSync(");
  const syncEnd = source.indexOf("  async function deleteConversationFromServer(", syncStart);
  assert.ok(syncStart >= 0 && syncEnd > syncStart);

  const conversation = {
    id:"c2a_sync_retry_0001",
    title:"retry me",
    model:"gpt-5.6-sol",
    apiKeyId:"",
    createdAt:"2026-11-23T00:00:00Z",
    updatedAt:"2026-11-23T00:00:01Z",
    messages:[userMessage("retry me")],
    serverRevision:0,
  };
  const state = {
    remoteSyncReady:true,
    remoteSyncTimers:new Map(),
    remoteSyncInFlight:new Map(),
    remoteSyncAgain:new Set(),
    remoteSyncFingerprints:new Map(),
    remoteSyncRetryCounts:new Map(),
    remoteSyncWarned:false,
    conversations:[conversation],
    activeConversationId:conversation.id,
  };
  const timers = new Map();
  let nextTimerId = 0;
  let calls = 0;
  const context = vm.createContext({
    state, AbortController,
    window:{
      setTimeout(callback,delay) {
        const id = ++nextTimerId;
        timers.set(id,{callback,delay});
        return id;
      },
      clearTimeout(id) { timers.delete(id); },
    },
    fetch:async (_url,options) => {
      calls += 1;
      if (calls === 1) throw new TypeError("network offline");
      const body = JSON.parse(options.body);
      return {
        ok:true,status:200,
        json:async () => ({
          conversation:{
            ...body.conversation,
            revision:1,
            updatedAt:body.conversation.updatedAt,
          },
        }),
      };
    },
    serverConversationPayload:row => ({
      id:row.id,title:row.title,model:row.model,apiKeyId:row.apiKeyId,
      createdAt:row.createdAt,updatedAt:row.updatedAt,messages:row.messages,
    }),
    normalizeConversationRow:row => ({...row,serverRevision:Number(row.revision || 0)}),
    mergeConversation:(_server,local) => local,
    persistHistorySnapshot() {},
    renderAll() {},
    toast() {},
  });
  const api = vm.runInContext(
    retentionHelpers + source.slice(syncStart,syncEnd) + "\n({scheduleConversationSync,syncConversationToServer})",
    context,
  );

  await api.syncConversationToServer(conversation.id);
  assert.equal(calls,1);
  assert.equal(state.remoteSyncRetryCounts.get(conversation.id),1);
  assert.equal(timers.size,1);
  assert.equal([...timers.values()][0].delay,1000);

  const timerId = state.remoteSyncTimers.get(conversation.id);
  context.window.clearTimeout(timerId);
  state.remoteSyncTimers.delete(conversation.id);
  await api.syncConversationToServer(conversation.id);

  assert.equal(calls,2);
  assert.equal(conversation.serverRevision,1);
  assert.equal(state.remoteSyncRetryCounts.has(conversation.id),false);
  assert.equal(state.remoteSyncFingerprints.has(conversation.id),true);
});


test("ordinary sync defers server-owned pending Mode 2 turns until terminal delta", () => {
  const syncStart = source.indexOf("  function scheduleConversationSync(");
  const syncEnd = source.indexOf("  async function deleteConversationFromServer(", syncStart);
  assert.ok(syncStart >= 0 && syncEnd > syncStart);
  const conversation = {id:"c2a_server_owned_plugin_0001",messages:[
    {id:"assistant",role:"assistant",content:"",requestId:"",pending:true,recoveryStatus:"tool_planning"},
  ]};
  const state = {remoteSyncReady:true,pendingConversationDeletes:new Set(),
    remoteSyncTimers:new Map(),remoteSyncRetryCounts:new Map(),conversations:[conversation]};
  const timers = new Map();
  let nextId = 0;
  const context = vm.createContext({state,hasPersistableConversation:()=>true,serverConversationPayload:row=>row,
    window:{setTimeout(callback,delay){const id=++nextId;timers.set(id,{callback,delay});return id;},
      clearTimeout(id){timers.delete(id);}},
  });
  const schedule = vm.runInContext(source.slice(syncStart,syncEnd)+"\nscheduleConversationSync",context);
  schedule(conversation.id);
  assert.equal(timers.size,0);
  assert.equal(state.remoteSyncTimers.size,0);
  conversation.messages[0].pending=false;
  conversation.messages[0].recoveryStatus="completed";
  conversation.messages[0].content="已完成并通过回读验证。";
  schedule(conversation.id);
  assert.equal(timers.size,1);
  assert.equal(state.remoteSyncTimers.size,1);
});


test("conversation sync does not retry permanent client errors", async () => {
  const syncStart = source.indexOf("  function scheduleConversationSync(");
  const syncEnd = source.indexOf("  async function deleteConversationFromServer(", syncStart);
  assert.ok(syncStart >= 0 && syncEnd > syncStart);

  const conversation = {
    id:"c2a_sync_retry_0002",title:"oversized",model:"gpt-5.6-sol",
    apiKeyId:"",createdAt:"2026-11-23T00:00:00Z",
    updatedAt:"2026-11-23T00:00:01Z",messages:[],serverRevision:0,
  };
  const state = {
    remoteSyncReady:true,remoteSyncTimers:new Map(),
    remoteSyncInFlight:new Map(),remoteSyncAgain:new Set(),
    remoteSyncFingerprints:new Map(),remoteSyncRetryCounts:new Map(),
    remoteSyncWarned:false,conversations:[conversation],
    activeConversationId:conversation.id,
  };
  const timers = new Map();
  let nextTimerId = 0;
  const context = vm.createContext({
    state, AbortController,
    window:{
      setTimeout(callback,delay) { const id=++nextTimerId;timers.set(id,{callback,delay});return id; },
      clearTimeout(id) { timers.delete(id); },
    },
    fetch:async () => ({
      ok:false,status:413,json:async () => ({detail:"conversation is too large"}),
    }),
    serverConversationPayload:row => ({
      id:row.id,title:row.title,model:row.model,apiKeyId:row.apiKeyId,
      createdAt:row.createdAt,updatedAt:row.updatedAt,messages:row.messages,
    }),
    normalizeConversationRow:row => ({...row,serverRevision:Number(row.revision || 0)}),
    mergeConversation:(_server,local) => local,
    persistHistorySnapshot() {},
    renderAll() {},
    toast() {},
  });
  const api = vm.runInContext(
    source.slice(syncStart,syncEnd) + "\n({scheduleConversationSync,syncConversationToServer})",
    context,
  );

  await api.syncConversationToServer(conversation.id);
  assert.equal(timers.size,0);
  assert.equal(state.remoteSyncRetryCounts.has(conversation.id),false);
});


test("stale same-query search responses cannot overwrite a newer search", async () => {
  const start = source.indexOf("  async function searchConversationsOnServer(");
  const end = source.indexOf("  function onConversationSearchInput(", start);
  assert.ok(start >= 0 && end > start);
  const state = {searchController:null,searchResults:null,searchQuery:"",searchWarned:false};
  const requests = [];
  let renders = 0, warnings = 0;
  const context = vm.createContext({
    state, AbortController,
    $:()=>({value:"same"}),
    fetch:(_url,options)=>new Promise((resolve,reject)=>requests.push({resolve,reject,signal:options.signal})),
    normalizeConversationRow:row=>({...row}),
    renderSidebar:()=>{renders += 1;},
    toast:()=>{warnings += 1;},
  });
  const search = vm.runInContext(source.slice(start,end)+"\nsearchConversationsOnServer",context);
  const reply = id=>({ok:true,json:async()=>({data:[{id,serverRevision:1}]})});
  const first = search("same");
  // Simulate a transport that resolves despite cancellation.
  state.searchController.abort();
  const second = search("same");
  requests[1].resolve(reply("new"));
  await second;
  requests[0].resolve(reply("old"));
  await first;
  assert.equal(state.searchResults[0].id,"new");
  assert.equal(renders,1);

  const third = search("same");
  state.searchController.abort();
  const fourth = search("same");
  requests[3].resolve(reply("newer"));
  await fourth;
  requests[2].reject(new Error("late network error"));
  await third;
  assert.equal(state.searchResults[0].id,"newer");
  assert.equal(warnings,0);
  assert.equal(renders,2);
});


function deleteHarness(fetcher) {
  const row = {id:"c2a_delete_test_001",title:"original",serverRevision:3,messages:[{id:"m1",role:"user",content:"unsynced text"}]};
  const other = {id:"c2a_delete_test_002",title:"other",serverRevision:1,messages:[]};
  const searchController = new AbortController();
  const state = {
    storageKey:"owner-a",conversations:[row,other],activeConversationId:row.id,
    pendingConversationDeletes:new Set(),remoteSyncTimers:new Map(),remoteSyncRetryCounts:new Map(),
    remoteSyncInFlight:new Map(),remoteSyncAgain:new Set(),remoteSyncFingerprints:new Map(),
    searchResults:[row,other],searchController,pendingImages:[],pendingFiles:[],
  };
  const saves = [], warnings = [];
  const context = vm.createContext({
    state,MAX_CONVERSATIONS:15,AbortController,
    window:{confirm:()=>true,setTimeout,clearTimeout},
    interruptedTextCache:(op,id)=>{state.previewDeletion=[op,id];},
    fetch:fetcher,
    normalizeConversationRow:value=>({...value,serverRevision:value.revision}),
    mergeConversation:(server,local)=>({...local,...server}),
    persistHistorySnapshot:()=>saves.push(state.conversations.map(item=>item.id)),
    renderAll(){},toast:value=>warnings.push(value),
  });
  const deleteStart=source.indexOf("  async function deleteConversationFromServer(");
  const deleteEnd=source.indexOf("  function saveHistory(",deleteStart);
  const uiStart=source.indexOf("  function deleteConversation(");
  const uiEnd=source.indexOf("  function renameConversation(",uiStart);
  const mutationStart=source.indexOf("  async function fetchConversationMutation(");
  const mutationEnd=source.indexOf("  async function syncConversationToServer(",mutationStart);
  const api=vm.runInContext(retentionHelpers+source.slice(mutationStart,mutationEnd)+source.slice(deleteStart,deleteEnd)+source.slice(uiStart,uiEnd)+
    "\n({deleteConversation,deleteConversationFromServer})",context);
  return {state,row,other,api,saves,warnings,searchController};
}

test("conversation deletion retains local history until a verified server tombstone", async () => {
  let resolve;
  const h=deleteHarness(()=>new Promise(r=>{resolve=r;}));
  h.api.deleteConversation(h.row.id);
  assert.equal(h.state.pendingConversationDeletes.has(h.row.id),true);
  assert.equal(h.state.conversations[0],h.row);
  assert.equal(h.state.activeConversationId,h.other.id);
  assert.equal(h.state.previewDeletion,undefined);
  h.api.deleteConversation(h.row.id); // duplicate click must not dispatch again
  resolve({ok:true,status:200,json:async()=>({conversation:{id:h.row.id,deleted:true,revision:4}})});
  await new Promise(r=>setImmediate(r));
  assert.equal(h.state.pendingConversationDeletes.size,0);
  assert.equal(h.state.conversations.some(row=>row.id===h.row.id),false);
  assert.equal(h.state.searchResults.some(row=>row.id===h.row.id),false);
  assert.equal(h.searchController.signal.aborted,true);
  assert.deepEqual(h.state.previewDeletion,["delete",h.row.id]);
  assert.deepEqual(Array.from(h.saves.at(-1)),[h.other.id]);
});

test("failed or unconfirmed DELETE keeps the original conversation and clears the pending state", async () => {
  for (const fetcher of [
    async()=>{throw new Error("offline");},
    async()=>({ok:true,status:200,json:async()=>({})}),
    async()=>({ok:false,status:409,json:async()=>({conversation:null})}),
  ]) {
    const h=deleteHarness(fetcher);
    h.api.deleteConversation(h.row.id);
    await new Promise(r=>setImmediate(r));
    assert.equal(h.state.pendingConversationDeletes.size,0);
    assert.equal(h.state.previewDeletion,undefined);
    assert.equal(h.state.conversations.find(row=>row.id===h.row.id).messages[0].content,"unsynced text");
    assert.equal(h.warnings.length,1);
    assert.ok(h.saves.at(-1).includes(h.row.id));
  }
});

test("delete conflict keeps the latest server revision for explicit reconfirmation", async () => {
  const h=deleteHarness(async()=>({ok:false,status:409,json:async()=>({
    conversation:{id:"c2a_delete_test_001",revision:7,title:"remote edit",messages:[userMessage("unsynced text")]}
  })}));
  h.api.deleteConversation(h.row.id);
  await new Promise(r=>setImmediate(r));
  assert.equal(h.state.pendingConversationDeletes.size,0);
  assert.equal(h.state.conversations.find(row=>row.id===h.row.id).title,"remote edit");
  assert.equal(h.state.conversations.find(row=>row.id===h.row.id).serverRevision,7);
  assert.match(h.warnings[0],/再次确认删除/);
});

test("import does not switch away from a Voice session started while import was in flight", async () => {
  const state={streaming:false,voiceActive:false,pendingImages:[],pendingFiles:[],
    activeConversationId:"voice-chat",conversations:[
      ...Array.from({length:14},(_,i)=>({id:"older-"+i,messages:[userMessage("saved history")]})),
      {id:"voice-chat",messages:[userMessage("start voice")]}
    ],remoteSyncFingerprints:new Map()};
  let resolve;
  const context=vm.createContext({state,MAX_CONVERSATIONS:15,
    fetch:()=>new Promise(r=>{resolve=r;}),
    normalizeConversationRow:row=>({...row}),serverConversationPayload:row=>row,
    currentConversation:()=>state.conversations.find(row=>row.id===state.activeConversationId),
    persistHistorySnapshot(){},renderAll(){},toast(){},
    $:()=>({value:""}),
  });
  const start=source.indexOf("  async function importConversationJson(");
  const end=source.indexOf("  async function bootstrap(",start);
  const run=vm.runInContext(retentionHelpers+source.slice(start,end)+"\nimportConversationJson",context);
  const file={size:2,text:async()=>"{}"};
  state.voiceActive=true;
  await assert.rejects(run(file),/实时语音/);
  state.voiceActive=false;
  const task=run(file);
  await new Promise(r=>setImmediate(r));
  state.voiceActive=true;
  resolve({ok:true,json:async()=>({conversation:{id:"imported",revision:1,updatedAt:"2026-12-04T00:00:00Z",messages:[userMessage("imported history")]}})});
  await task;
  assert.equal(state.activeConversationId,"voice-chat");
  const recent=state.conversations.slice(0,15);
  assert.equal(recent[0].id,"imported");
  assert.equal(recent.length,15);
  assert.ok(!recent.some(row=>row.id==="voice-chat"),"older Voice must not displace newer history in the sidebar");
  assert.deepEqual(Array.from(state.conversations.slice(15),row=>row.id),["voice-chat"],
    "keep the older active Voice conversation in memory without switching away");
});


test("conversation mutation timeout covers the response body and releases the timer", async () => {
  let expire, cleared=0, signal;
  const context=vm.createContext({
    AbortController,window:{setTimeout(fn){expire=fn;return 1;},clearTimeout(){cleared++;}},
    fetch:async(_url,options)=>{
      signal=options.signal;
      return {ok:true,json:()=>new Promise((_resolve,reject)=>{
        signal.addEventListener("abort",()=>reject(new Error("aborted")),{once:true});
      })};
    },
  });
  const start=source.indexOf("  async function fetchConversationMutation(");
  const end=source.indexOf("  async function syncConversationToServer(",start);
  const mutate=vm.runInContext(source.slice(start,end)+"\nfetchConversationMutation",context);
  const pending=mutate("/test",{method:"DELETE"});
  await new Promise(r=>setImmediate(r));
  expire();
  await assert.rejects(pending,/aborted/);
  assert.equal(signal.aborted,true);
  assert.equal(cleared,1);
});


test("stale image model in a conversation cannot override the server text default", async () => {
  const start = source.indexOf("  function selectAvailableTextModel(");
  const end = source.indexOf("  function exportConversation(",start);
  assert.ok(start >= 0 && end > start,"the production model picker must be exercised");
  const legacy = {id:"older",model:"gpt-image",messages:[]};
  const state = {
    models:[],selectedModel:"gpt-image",conversations:[legacy],
    activeConversationId:"older",modelCatalogLoadedAt:0,webChatKeyId:"key-1"
  };
  let modelLoads=0;
  const ctx=vm.createContext({
    state,Date,Promise,
    modelCatalogLoadPromise:null,
    currentConversation:()=>legacy,selectedKeyId:()=>"key-1",
    apiJson:async()=>{modelLoads++;return {data:[
      {id:"default",label:"gpt-5.6-sol",mapped_model_id:"gpt-5.6-sol",capabilities:["text"]},
      {id:"gpt-image",capabilities:["image"]},
      {id:"gpt-live",capabilities:["audio"]}
    ]};},
    recordClientDiagnostic(){},setConnection(){},resizeComposer(){},
  });
  const api=vm.runInContext(
    "let modelCatalogLoadPromise = null;\n"+source.slice(start,end)+
    "\n({selectAvailableTextModel,loadModels})",ctx);
  await api.loadModels();
  assert.equal(modelLoads,1);
  assert.equal(state.models.length,1);
  assert.equal(state.selectedModel,"default");
  assert.equal(legacy.model,"gpt-image","historical provenance remains unchanged until sending a new turn");
  state.selectedModel="gpt-image";
  assert.equal(api.selectAvailableTextModel(legacy),"default");
  legacy.model="gpt-5.6-sol";
  assert.equal(api.selectAvailableTextModel(legacy),"default",
    "a Free-account mapped label must resolve to the concrete routable default alias");
  state.models=[{id:"gpt-6",capabilities:["text"]},{id:"default",label:"gpt-5.6-sol",capabilities:["text"]}];
  legacy.model="unknown-retired-model";
  assert.equal(api.selectAvailableTextModel(legacy),"default",
    "an unknown historical model prefers the configured default over unrelated catalog order");
  legacy.model="gpt-6";
  assert.equal(api.selectAvailableTextModel(legacy),"gpt-6");
  state.models=[];
  assert.equal(api.selectAvailableTextModel(legacy),"","no catalog must fail closed");
});

test("conversation switching and bootstrap cannot resurrect an image-only model", async () => {
  const start=source.indexOf("  function setActiveConversation(");
  const end=source.indexOf("  function deleteConversation(",start);
  assert.ok(start>=0&&end>start);
  const old={id:"old",model:"gpt-image",messages:[]},recent={id:"new",model:"default",messages:[]};
  const state={
    conversations:[old,recent],activeConversationId:"new",selectedModel:"default",
    models:[{id:"default",mapped_model_id:"gpt-5.6-sol",capabilities:["text"]}],
    voiceActive:false,streaming:false,pendingImages:[],pendingFiles:[],
    pendingConversationDeletes:new Set()
  };
  const sourceSelector=source.slice(source.indexOf("  function selectAvailableTextModel("),
    source.indexOf("  async function loadModels("));
  const context=vm.createContext({
    state,currentConversation:()=>state.conversations.find(row=>row.id===state.activeConversationId),
    loadModels:async()=>{},renderAll(){},hydrateNativeSnapshots:async()=>{},pruneInactiveNativeSnapshots(){},
    setSidebarLocation(){},
    toast(message){throw new Error(message)},document:{body:{classList:{remove(){}}}},
  });
  const select=vm.runInContext(sourceSelector+source.slice(start,end)+"\nsetActiveConversation",context);
  select("old");
  assert.equal(state.activeConversationId,"old");
  assert.equal(state.selectedModel,"default");
  const bootStart=source.indexOf("  async function bootstrap(");
  const bootEnd=source.indexOf("  if (window.Chat2APIImageDropV1)",bootStart);
  assert.ok(bootStart>=0&&bootEnd>bootStart);
  const bootstrap=source.slice(bootStart,bootEnd);
  assert.ok(bootstrap.includes("selectAvailableTextModel(currentConversation());"));
  assert.equal(bootstrap.includes("state.selectedModel = currentConversation().model"),false);
  const sendStart=source.indexOf("  async function sendMessage(");
  const sendEnd=source.indexOf("  async function loadWebChatSession(",sendStart);
  const send=source.slice(sendStart,sendEnd);
  assert.ok(send.includes("const requestModelId = selectAvailableTextModel(currentConversation()) ||"));
  assert.ok(send.includes("(state.modelCatalogLoading || state.modelCatalogFailed)"));
  assert.ok(send.includes("model: requestModelId,"));
  assert.ok(!send.includes("model: state.selectedModel"));
  assert.ok(source.includes("model:requestModelId,\n          messages:plannerMessages,"));
});


test("a stale search result cannot roll back acknowledged conversation revision", () => {
  const local={id:"conversation-test",serverRevision:9,title:"new",messages:[]};
  const old={id:local.id,serverRevision:3,title:"old",messages:[]};
  const state={conversations:[local],searchResults:[old]};
  const ctx=vm.createContext({state,mergeConversation(){throw Error("stale snapshot must not merge");}});
  const start=source.indexOf("  function hydrateSearchConversation(");
  const end=source.indexOf("  async function searchConversationsOnServer(",start);
  const hydrate=vm.runInContext(source.slice(start,end)+"\nhydrateSearchConversation",ctx);
  assert.equal(hydrate(old),local);
  assert.equal(local.serverRevision,9);
  assert.equal(local.title,"new");
});

test("text-only merge keeps a newer replay cursor even without tool evidence", () => {
  const remote={id:"conv",serverRevision:2,messages:[{id:"m",content:"longer text",lastEventId:1,pending:true}]};
  const local={id:"conv",messages:[{id:"m",content:"text",lastEventId:8,pending:true}]};
  const merged=mergeConversation(remote,local);
  assert.equal(merged.messages[0].lastEventId,8);
});

test("model directory cache and in-flight responses are isolated by account and key", async () => {
  const state={user:{user_id:"alice"},webChatKeyId:"a",models:[],selectedModel:"default"};
  const requests=[];
  const ctx=vm.createContext({
    state,currentConversation:()=>null,selectedKeyId:()=>state.webChatKeyId,
    apiJson:(_path,options)=>new Promise(resolve=>requests.push({resolve,key:options.headers["X-Chat2API-User-Key-ID"]})),
    resizeComposer(){},setConnection(){},recordClientDiagnostic(){},
  });
  const start=source.indexOf("  function selectAvailableTextModel(");
  const end=source.indexOf("  function exportConversation(",start);
  const api=vm.runInContext("let modelCatalogLoadPromise=null;\n"+source.slice(start,end)+"\n({loadModels})",ctx);
  const old=api.loadModels();
  state.user={user_id:"bob"};state.webChatKeyId="b";
  const current=api.loadModels();
  assert.equal(requests.length,2);
  assert.equal(state.selectedModel,"");
  requests[1].resolve({data:[{id:"gpt-6-sol",capabilities:["text"]}]});
  await current;
  requests[0].resolve({data:[{id:"default",capabilities:["text"]}]});
  await old;
  assert.equal(state.selectedModel,"gpt-6-sol");
  assert.equal(state.models[0].id,"gpt-6-sol");
  state.webChatKeyId="other-key";
  const switched=api.loadModels();
  assert.equal(requests.length,3);
  assert.equal(state.selectedModel,"");
  requests[2].resolve({data:[{id:"gpt-5.6-sol",capabilities:["text"]}]});
  await switched;
  assert.equal(state.selectedModel,"gpt-5.6-sol");
});


test("plugin catalog ignores old account responses and clears stale grants on failure", async () => {
  const requests=[];
  const mentionMenuSnapshots=[];
  const state={user:{user_id:"a"},pluginCatalog:[],selectedPlugins:[]};
  const ctx=vm.createContext({
    state,$:()=>null,apiJson:()=>new Promise((resolve,reject)=>requests.push({resolve,reject})),
    updatePluginPickerButton(){},renderPluginCatalog(){},restorePluginSelection(){},recordClientDiagnostic(){},
    updatePluginMentionMenu(){
      mentionMenuSnapshots.push({
        catalog:Array.from(state.pluginCatalog,plugin=>plugin.id),
        selected:Array.from(state.selectedPlugins),
      });
    },
  });
  const start=source.indexOf("  async function loadPluginCatalog(");
  const end=source.indexOf("  function renderLibrary(",start);
  const load=vm.runInContext(source.slice(start,end)+"\nloadPluginCatalog",ctx);
  const a=load();
  state.user={user_id:"b"};
  const b=load();
  requests[1].resolve({data:[{id:"gmail",connected:true}]});
  await b;
  requests[0].resolve({data:[{id:"github",connected:true}]});
  await a;
  assert.equal(state.pluginCatalog[0].id,"gmail");
  assert.deepEqual(mentionMenuSnapshots,[{catalog:["gmail"],selected:[]}],
    "the stale response must not repopulate the mention menu");
  state.selectedPlugins=["gmail"];
  const refresh=load(true);
  requests[2].reject(new Error("offline"));
  await refresh;
  assert.equal(state.pluginCatalog.length,0);
  assert.equal(state.pluginCatalogLoaded,false);
  assert.equal(state.selectedPlugins.length,0);
  assert.deepEqual(mentionMenuSnapshots,[{catalog:["gmail"],selected:[]},{catalog:[],selected:[]}],
    "a failed refresh must remove stale grants from the mention menu");
});


test("failed initial history hydration retries once at a time and waits for an idle client", async () => {
  const state={user:{user_id:"a"},webChatKeyId:"key",remoteSyncReady:false,remoteSyncRetryNeeded:true,
    pendingImages:[],pendingFiles:[],recoveryInFlight:new Set(),pendingConversationDeletes:new Set(),
    streaming:true};
  let calls=0,complete,rendered=0,pulled=0;
  const streams=[];
  class EventSource {
    constructor(url) {this.url=url;this.closed=false;streams.push(this);}
    addEventListener(name,callback) {assert.equal(name,"changed");this.changed=callback;}
    close(){this.closed=true;}
  }
  const ctx=vm.createContext({state,window:{EventSource},
    pullConversationDelta(){pulled++;},
    syncServerConversations:()=>{calls++;return new Promise(resolve=>{complete=resolve;});},
    currentConversation:()=>null,selectAvailableTextModel(){},loadModels(){},
    renderAll(){rendered++;},resumePendingMessages(){},hydrateNativeSnapshots(){},recordClientDiagnostic(){},
  });
  const check=source.slice(source.indexOf("  function canRetryInitialConversationSync("),
    source.indexOf("  async function syncServerConversations("));
  const retry=source.slice(source.indexOf("  async function retryInitialConversationSync("),
    source.indexOf("  function canPullConversationDelta("));
  const api=vm.runInContext(check+retry+"\n({retryInitialConversationSync,startConversationChangeStream})",ctx);
  const run=api.retryInitialConversationSync;
  api.startConversationChangeStream(); // bootstrap attempted while initial sync was unavailable
  await run();
  assert.equal(calls,0);
  assert.equal(streams.length,0);
  state.streaming=false;
  const first=run();
  await run();
  assert.equal(calls,1);
  complete(false);await first;
  assert.equal(rendered,0);
  assert.equal(streams.length,0,"an unsuccessful retry must not subscribe");
  const next=run();
  assert.equal(calls,2);
  state.remoteSyncReady=true;state.remoteSyncRetryNeeded=false;
  complete(true);await next;
  assert.equal(rendered,1);
  assert.equal(streams.length,1,"successful retry immediately restores real-time invalidations");
  assert.equal(streams[0].url,"/api/user/chat/conversations/changes");
  streams[0].changed();
  assert.equal(pulled,1);
  api.startConversationChangeStream(); // a subsequent fallback timer must not duplicate it
  await run();
  assert.equal(calls,2);
  assert.equal(streams.length,1);
  state.user={user_id:"b"};
  streams[0].changed();
  assert.equal(streams[0].closed,true);
  assert.equal(pulled,1,"an event owned by the previous account must not trigger a pull");
});


test("model selector rejects a catalog from another history identity and retries failed loads", async () => {
  const state={user:{user_id:"owner"},webChatKeyId:"a",models:[],selectedModel:""};
  let calls=0;
  const ctx=vm.createContext({
    state,currentConversation:()=>null,selectedKeyId:()=>state.webChatKeyId,
    apiJson:async()=>{
      calls++;
      if(calls===2) throw Error("offline");
      return {data:[{id:"default",capabilities:["text"]}]};
    },
    resizeComposer(){},setConnection(){},recordClientDiagnostic(){},
  });
  const start=source.indexOf("  function selectAvailableTextModel(");
  const end=source.indexOf("  function exportConversation(",start);
  const api=vm.runInContext("let modelCatalogLoadPromise=null;\n"+source.slice(start,end)+"\n({loadModels,selectAvailableTextModel})",ctx);
  await api.loadModels();
  assert.equal(state.selectedModel,"default");
  state.webChatKeyId="b";
  assert.equal(api.selectAvailableTextModel(null),"");
  await api.loadModels();
  assert.equal(state.modelCatalogLoadedAt,0);
  assert.equal(state.modelCatalogFailed,true);
  assert.equal(state.selectedModel,"default");
  await api.loadModels();
  assert.equal(calls,3);
  assert.equal(state.selectedModel,"default");
});


test("ordinary conversation switching remains available while another conversation generates", () => {
  const assistant={id:"assistant",content:"live",pending:true};
  const origin={id:"origin",messages:[assistant]};
  const target={id:"target",messages:[]};
  const state={conversations:[origin,target],activeConversationId:origin.id,streaming:true,
    streamingConversationId:origin.id,streamingMessageId:assistant.id,voiceActive:false,
    pendingConversationDeletes:new Set(),pendingImages:[],pendingFiles:[],sidebarPage:"",
    forceScrollToBottom:false};
  let renders=0, nativeHydrations=0;
  const ctx=vm.createContext({state,toast(){throw Error("ordinary conversation switch must not be blocked");},
    pruneInactiveNativeSnapshots(){},currentConversation(){return state.conversations.find(row=>row.id===state.activeConversationId);},
    selectAvailableTextModel(){return "gpt-6";},loadModels(){return Promise.resolve();},
    renderAll(){renders++;},hydrateNativeSnapshots(){nativeHydrations++;},
    setSidebarLocation(){},
    document:{body:{classList:{remove(){}}}},
  });
  const start=source.indexOf("  function setActiveConversation(");
  const end=source.indexOf("  function deleteConversation(",start);
  const open=vm.runInContext(source.slice(start,end)+"\nsetActiveConversation",ctx);
  open(target.id);
  assert.equal(state.activeConversationId,target.id);
  assert.equal(state.streaming,true);
  assert.equal(state.streamingConversationId,origin.id);
  assert.equal(state.streamingMessageId,assistant.id);
  assert.equal(renders,1);
  assert.equal(nativeHydrations,1);
});


test("search opening is rejected before hydration while generation is active", () => {
  const assistant={id:"assistant",content:"live",pending:true};
  const active={id:"active",messages:[assistant]};
  const older={id:"old",messages:[]};
  const state={conversations:[active],activeConversationId:active.id,streaming:true,
    pendingConversationDeletes:new Set(),pendingImages:[],pendingFiles:[]};
  let hydrations=0;
  const ctx=vm.createContext({state,toast(){},pruneInactiveNativeSnapshots(){},
    hydrateSearchConversation(){hydrations++;throw Error("must not hydrate");}
  });
  const start=source.indexOf("  function setActiveConversation(");
  const end=source.indexOf("  function deleteConversation(",start);
  const open=vm.runInContext(source.slice(start,end)+"\nsetActiveConversation",ctx);
  open(older.id,older);
  assert.equal(hydrations,0);
  assert.equal(state.conversations[0],active);
  assert.equal(active.messages[0],assistant);
});

test("search hydration does not replace live messages or evict the active conversation", () => {
  const assistant={id:"assistant",content:"live",pending:true};
  const active={id:"active",messages:[assistant],serverRevision:2};
  const state={conversations:[active],activeConversationId:active.id,streaming:true,searchResults:[]};
  let warnings=0;
  const ctx=vm.createContext({state,MAX_CONVERSATIONS:1,toast(){warnings++;},
    mergeConversation(){throw Error("live message must not be replaced");},
    persistHistorySnapshot(){throw Error("live snapshot must not be promoted");}
  });
  const start=source.indexOf("  function hydrateSearchConversation(");
  const end=source.indexOf("  async function searchConversationsOnServer(",start);
  const hydrate=vm.runInContext(source.slice(start,end)+"\nhydrateSearchConversation",ctx);
  assert.equal(hydrate({id:"active",serverRevision:3,messages:[]}),active);
  assert.equal(active.messages[0],assistant);
  assert.equal(hydrate({id:"older",messages:[]}),null);
  assert.equal(state.conversations[0],active);
  assert.equal(warnings,1);
});


test("a revision conflict or tombstone cannot detach a live assistant from the conversation", async () => {
  for (const [deleted,mode] of [[false,"stream"],[true,"stream"],[true,"voice"],[true,"replay"]]) {
    const assistant={id:"m1",role:"assistant",requestId:"req_active",pending:true,content:"live"};
    const conversation={id:"c2a_live_conflict",serverRevision:1,messages:[assistant]};
    const state={remoteSyncReady:true,remoteSyncTimers:new Map(),remoteSyncInFlight:new Map(),
      remoteSyncAgain:new Set(),remoteSyncFingerprints:new Map(),remoteSyncRetryCounts:new Map(),
      activeConversationId:conversation.id,streamingConversationId:conversation.id,streaming:mode==="stream",
      voiceActive:mode==="voice",voiceConversationId:conversation.id,
      recoveryInFlight:new Set(mode==="replay"?["req_active:m1"]:[]),conversations:[conversation]};
    const timers=new Map();let timerId=0,puts=0;
    const ctx=vm.createContext({state,AbortController,
      window:{setTimeout(fn,delay){const id=++timerId;timers.set(id,{fn,delay});return id;},
        clearTimeout(id){timers.delete(id);}},
      serverConversationPayload:row=>row,
      fetch:async()=>{puts++;return {ok:false,status:409,json:async()=>({
        conversation:{id:conversation.id,deleted,revision:2,messages:[]}
      })};},
      mergeConversation(){throw Error("must defer live conflict");},
      persistHistorySnapshot(){},renderAll(){},toast(){},
    });
    const start=source.indexOf("  function scheduleConversationSync(");
    const end=source.indexOf("  async function deleteConversationFromServer(",start);
    const sync=vm.runInContext(retentionHelpers+source.slice(start,end)+"\nsyncConversationToServer",ctx);
    await sync(conversation.id);
    assert.equal(state.conversations[0],conversation);
    assert.equal(conversation.messages[0],assistant);
    assert.equal(conversation.serverRevision,1);
    assert.equal([...timers.values()][0].delay,2000);
    // New stream fragments can schedule saves; once a live conflict is known,
    // repeated retries must not send the same stale revision.
    for(let i=0;i<4;i++)await sync(conversation.id);
    assert.equal(puts,1,"repeated live retries must not PUT the same stale revision");
    state.activeConversationId="another-conversation";
    await sync(conversation.id);
    assert.equal(puts,1,"switching the selected chat cannot release a live stream conflict hold");
    assert.equal(conversation.messages[0],assistant);
    state.streaming=false;
    state.voiceActive=false;
    state.recoveryInFlight.clear();
    if(deleted){
      await sync(conversation.id);
      assert.equal(puts,2,"tombstone must be reconciled once the live turn ends");
      assert.equal(state.conversations.length,0);
    }
  }
});


test("incremental conversation pull applies tombstones and rejects an in-flight stale snapshot", async () => {
  const a={id:"old",serverRevision:1,messages:[userMessage("removed history")],updatedAt:"1"};
  const b={id:"new",serverRevision:1,messages:[userMessage("retained history")],updatedAt:"2"};
  const state={user:{user_id:"u"},storageKey:"u",remoteSyncReady:true,conversations:[a,b],
    activeConversationId:"old",pendingImages:[],pendingFiles:[],recoveryInFlight:new Set(),
    pendingConversationDeletes:new Set(),remoteSyncInFlight:new Map(),remoteSyncTimers:new Map(),
    remoteSyncFingerprints:new Map(),remoteSyncRetryCounts:new Map()};
  let reply, sent, renders=0;
  const ctx=vm.createContext({state,MAX_CONVERSATIONS:15,
    fetchConversationMutation:(_url,opts)=>{sent=JSON.parse(opts.body);return new Promise(r=>reply=r);},
    normalizeConversationRow:row=>({...row}),mergeConversation:(remote)=>remote,
    serverConversationPayload:row=>row,persistHistorySnapshot(){},scheduleConversationSync(){},
    selectAvailableTextModel(){},currentConversation(){},renderAll(){renders++;},
    hydrateNativeSnapshots(){},recordClientDiagnostic(){},
  });
  const start=source.indexOf("  function canPullConversationDelta(");
  const end=source.indexOf("  function scheduleConversationSync(",start);
  const pull=vm.runInContext(retentionHelpers+source.slice(start,end)+"\npullConversationDelta",ctx);
  const stale=pull();
  assert.equal(sent.known.old,1);
  state.streaming=true;
  reply({response:{ok:true},result:{data:[{id:"old",revision:2,deleted:true}]}});
  await stale;
  assert.equal(state.conversations.length,2);
  state.streaming=false;
  const fresh=pull();
  reply({response:{ok:true},result:{data:[{id:"old",revision:2,deleted:true}]}});
  await fresh;
  assert.equal(state.conversations.length,1);
  assert.equal(state.activeConversationId,"new");
  assert.equal(renders,1);
});



test("queued plugin turn immediately retries a delta skipped while streaming was active", () => {
  const branch = source.indexOf('if (diagnosticOutcome === "plugin_queued")');
  assert.ok(branch > 0);
  const streamingReleased = source.lastIndexOf("state.streaming = false;", branch);
  const immediatePull = source.indexOf("void pullConversationDelta();", branch);
  assert.ok(streamingReleased > 0 && immediatePull > streamingReleased,
    "the plugin enqueue finally block must pull after releasing the local streaming gate");
});

test("server-finalized Mode 1 answer is delivered over conversation delta", async () => {
  const conversation = {
    id:"c2a_final_delta_0001",title:"GitHub write",updatedAt:"2026-12-09T10:00:00Z",serverRevision:1,
    messages:[
      {id:"user",role:"user",content:"@github write the game",createdAt:"2026-12-09T09:59:00Z"},
      {id:"assistant",role:"assistant",content:"",requestId:"",pending:true,recoveryStatus:"tool_planning",
        createdAt:"2026-12-09T09:59:01Z"},
    ],
  };
  const finalRow = {
    ...conversation,revision:2,updatedAt:"2026-12-09T10:01:00Z",
    messages:[
      conversation.messages[0],
      {id:"assistant",role:"assistant",content:"GitHub 写入已通过服务端回读验证。\n\n- owner/repo/game.py（Commit "+"a".repeat(40)+"）",
        requestId:"req_plugin_final_12345678",pending:false,recoveryStatus:"completed",
        createdAt:"2026-12-09T09:59:01Z"},
    ],
  };
  const state = {
    user:{user_id:"alice"},storageKey:"alice",remoteSyncReady:true,
    streaming:false,voiceActive:false,pendingImages:[],pendingFiles:[],
    recoveryInFlight:new Map(),pendingConversationDeletes:new Set(),
    remoteSyncInFlight:new Map(),remoteSyncTimers:new Map([["c2a_final_delta_0001",123]]),remoteDeltaInFlight:false,
    remoteSyncFingerprints:new Map(),remoteSyncRetryCounts:new Map(),
    conversations:[conversation],activeConversationId:conversation.id,
    streamingConversationId:"",searchController:null,searchResults:null,sidebarPage:"",
  };
  let renders=0;
  const ctx=vm.createContext({
    state,MAX_CONVERSATIONS:15,mergeConversation,
    fetchConversationMutation:async()=>({response:{ok:true},result:{data:[finalRow]}}),
    normalizeConversationRow:row=>({...row,serverRevision:row.revision}),
    serverConversationPayload:row=>row,
    persistHistorySnapshot(){},scheduleConversationSync(){},
    selectAvailableTextModel(){},currentConversation(){return state.conversations[0];},
    renderAll(){renders++;},hydrateNativeSnapshots(){},loadLibraryPage(){},
    recordClientDiagnostic(){},
  });
  const start=source.indexOf("  function canPullConversationDelta(");
  const end=source.indexOf("  function scheduleConversationSync(",start);
  assert.ok(start>=0&&end>start);
  const pull=vm.runInContext(retentionHelpers+source.slice(start,end)+"\npullConversationDelta",ctx);
  await pull();
  const delivered=state.conversations[0].messages.find(message=>message.id==="assistant");
  assert.equal(delivered.content,finalRow.messages[1].content);
  assert.equal(delivered.pending,false);
  assert.equal(delivered.recoveryStatus,"completed");
  assert.equal(state.conversations[0].serverRevision,2);
  assert.equal(renders,1);
});


test("conversation debounce timers do not starve a server-finalized Mode 1 answer", async () => {
  const conversation = {
    id:"c2a_delta_debounce_0001",title:"local title",updatedAt:"2026-12-09T10:02:00Z",serverRevision:1,
    messages:[
      {id:"user",role:"user",content:"@github write the game"},
      {id:"assistant",role:"assistant",content:"",requestId:"",pending:true,recoveryStatus:"tool_planning"},
    ],
  };
  const finalRow = {
    ...conversation,title:"server title",updatedAt:"2026-12-09T10:01:00Z",revision:2,
    messages:[
      conversation.messages[0],
      {id:"assistant",role:"assistant",content:"verified final answer",requestId:"req_plugin_final_debounce",
        pending:false,recoveryStatus:"completed"},
    ],
  };
  const state = {
    user:{user_id:"alice"},storageKey:"alice",remoteSyncReady:true,
    streaming:false,voiceActive:false,pendingImages:[],pendingFiles:[],
    recoveryInFlight:new Set(),pendingConversationDeletes:new Set(),
    remoteSyncInFlight:new Map(),remoteSyncTimers:new Map([[conversation.id,99]]),
    remoteDeltaInFlight:false,remoteDeltaPending:false,
    remoteSyncFingerprints:new Map(),remoteSyncRetryCounts:new Map(),
    conversations:[conversation],activeConversationId:conversation.id,
    streamingConversationId:"",searchController:null,searchResults:null,sidebarPage:"",
  };
  let renders=0;
  const ctx=vm.createContext({
    state,MAX_CONVERSATIONS:15,mergeConversation,
    fetchConversationMutation:async()=>({response:{ok:true},result:{data:[finalRow]}}),
    normalizeConversationRow:row=>({...row,serverRevision:row.revision}),
    serverConversationPayload:row=>row,
    persistHistorySnapshot(){},scheduleConversationSync(){},
    selectAvailableTextModel(){},currentConversation(){return state.conversations[0];},
    renderAll(){renders++;},hydrateNativeSnapshots(){},loadLibraryPage(){},
    recordClientDiagnostic(){},
  });
  const start=source.indexOf("  function canPullConversationDelta(");
  const end=source.indexOf("  function scheduleConversationSync(",start);
  const pull=vm.runInContext(retentionHelpers+source.slice(start,end)+"\npullConversationDelta",ctx);
  await pull();
  const delivered=state.conversations[0].messages.find(message=>message.id==="assistant");
  assert.equal(delivered.content,"verified final answer");
  assert.equal(delivered.pending,false);
  assert.equal(delivered.recoveryStatus,"completed");
  assert.equal(state.conversations[0].title,"local title","local unsynced metadata is preserved");
  assert.equal(state.conversations[0].serverRevision,2);
  assert.equal(renders,1);
});


test("deferred conversation deltas drain when sync, delete and recovery gates release", () => {
  const syncStart=source.indexOf("  async function syncConversationToServer(");
  const deleteStart=source.indexOf("  async function deleteConversationFromServer(",syncStart);
  const recoveryStart=source.indexOf("  async function recoverPendingMessage(");
  const recoveryEnd=source.indexOf("  function assistantMessageForRequest(",recoveryStart);
  assert.ok(syncStart>0&&deleteStart>syncStart&&recoveryStart>0&&recoveryEnd>recoveryStart);
  assert.match(source.slice(syncStart,deleteStart),/inFlight\.delete\(conversationId\);[\s\S]*drainPendingConversationDelta\(\);/);
  assert.match(source.slice(deleteStart,recoveryStart),/pendingDeletes\.delete\(conversationId\);[\s\S]*drainPendingConversationDelta\(\);/);
  assert.match(source.slice(recoveryStart,recoveryEnd),/recoveryInFlight\.delete\(recoveryKey\);[\s\S]*drainPendingConversationDelta\(\);/);
});


test("longer Voice checkpoints cannot overwrite the confirmed final transcript",()=>{
  const checkpoint={id:"voice-id",role:"assistant",content:"a longer but unconfirmed transcript",recoveryStatus:"voice_checkpoint"};
  const final={...checkpoint,content:"final",recoveryStatus:"completed"};
  const row=(message,updatedAt)=>({id:"voice-conv",messages:[message],updatedAt,serverRevision:2});
  assert.equal(mergeConversation(row(final,"1"),row(checkpoint,"2")).messages[0].content,"final");
  assert.equal(mergeConversation(row(checkpoint,"2"),row(final,"1")).messages[0].content,"final");
  const interrupted={...checkpoint,recoveryStatus:"voice_partial",content:"interrupted"};
  assert.equal(mergeConversation(row(checkpoint,"2"),row(interrupted,"1")).messages[0].content,"interrupted");
});


test("normalization retains request-bound native-only completed replies on reload",()=>{
  const start=source.indexOf("  function hasPersistableMessageContent(");
  const end=source.indexOf("  function loadHistory(",start);
  const normalize=vm.runInNewContext(source.slice(start,end)+"\nnormalizeConversationRow",{
    MAX_MESSAGES:100,state:{selectedModel:"default"},id:()=>"generated",
    normalizeMessageContent:value=>value,normalizeToolEvents:()=>[],
    normalizeToolReferences:()=>[],messageAttachmentIds:()=>[],normalizeMediaPlayback:()=>[],
  });
  const row=normalize({id:"native-conversation",messages:[
    {id:"native",role:"assistant",content:"",requestId:"req_native_only_123456",recoveryStatus:"completed"},
    {id:"invalid",role:"assistant",content:"",recoveryStatus:"completed"},
    {id:"user",role:"user",content:"question"},
  ]});
  assert.deepEqual(Array.from(row.messages,message=>message.id),["native","user"]);
  assert.equal(row.messages[0].content,"");
  assert.equal(row.messages[0].requestId,"req_native_only_123456");
});


test("native media resume merges per file without losing a newer seek on another device",()=>{
  const row=(positionMs,updatedAt)=>({id:"conversation",messages:[
    {id:"message",role:"assistant",requestId:"req_native_playback_1234",content:"video",recoveryStatus:"completed",
      mediaPlayback:[{fileId:"file_1234",positionMs,updatedAt}]}
  ]});
  const merged=mergeConversation(row(42000,200),row(1000,300));
  assert.deepEqual(JSON.parse(JSON.stringify(merged.messages[0].mediaPlayback)),
    [{fileId:"file_1234",positionMs:1000,updatedAt:300}]);
});

test("outbound sync excludes empty orphan placeholders while retaining valid terminal request identities",()=>{
  const start=source.indexOf("  function hasPersistableMessageContent(");
  const end=source.indexOf("  function messageContentWeight(",start);
  const api=vm.runInNewContext(source.slice(start,end)+"\n({normalizeConversationRow,serverConversationPayload})",{
    MAX_MESSAGES:100,state:{selectedModel:"default"},id:()=>"generated",
    normalizeMessageContent:value=>value,normalizeToolEvents:value=>value||[],
    normalizeToolReferences:value=>value||[],messageAttachmentIds:()=>[],normalizeMediaPlayback:value=>value||[],
  });
  const messages=[
    {id:"user",role:"user",content:"question"},
    {id:"native",role:"assistant",content:"",requestId:"req_native_only_123456",recoveryStatus:"completed"},
    {id:"cancelled",role:"assistant",content:"",requestId:"req_cancelled_123456",recoveryStatus:"cancelled"},
    {id:"refs",role:"assistant",content:"",references:[{url:"https://docs.python.org/3/",title:"source"}]},
    {id:"pending",role:"assistant",content:"",pending:true,recoveryStatus:"tool_planning",
      thinkingSummary:"正在读取仓库。",thinkingSteps:["读取仓库","核对文件"]},
    {id:"orphan",role:"assistant",content:"",recoveryStatus:"error"},
    {id:"spaces",role:"assistant",content:"  "},
    {id:"empty-user",role:"user",content:""},
  ];
  const row={id:"native-conversation",messages};
  const payload=api.serverConversationPayload(row);
  assert.deepEqual(Array.from(payload.messages,m=>m.id),messages.slice(0,5).map(m=>m.id));
  assert.deepEqual(Array.from(api.normalizeConversationRow(payload).messages,m=>m.id),messages.slice(0,5).map(m=>m.id));
  assert.equal(payload.messages[4].thinkingSummary,"正在读取仓库。");
  assert.deepEqual(Array.from(payload.messages[4].thinkingSteps),["读取仓库","核对文件"]);
  assert.equal(api.normalizeConversationRow(payload).messages[4].thinkingSummary,"正在读取仓库。");
  assert.deepEqual(Array.from(api.normalizeConversationRow(payload).messages[4].thinkingSteps),["读取仓库","核对文件"]);
  assert.equal(row.messages.length,8);
});


test("outbound history sanitizes only actual control characters in assistant summary and steps",()=>{
  const start=source.indexOf("  function hasPersistableMessageContent(");
  const end=source.indexOf("  function messageContentWeight(",start);
  const api=vm.runInNewContext(source.slice(start,end)+"\n({normalizeConversationRow,serverConversationPayload})",{
    MAX_MESSAGES:100,state:{selectedModel:"default"},id:()=>"generated",
    normalizeMessageContent:value=>value,normalizeToolEvents:value=>value||[],
    normalizeToolReferences:value=>value||[],messageAttachmentIds:()=>[],normalizeMediaPlayback:value=>value||[],
  });
  const summary="Checked API v2.0 / file_7f 😀\u0000\nOK\u007f";
  const steps=["Read src/main.js #123 \u0001done","核对 A-Z 0-9 / path\\name","\u0000\u007f","x".repeat(230)];
  const row={id:"summary-fixture",messages:[{id:"reply_summary",role:"assistant",
    requestId:"req_summary_fixture_1234",pending:true,recoveryStatus:"recovering",
    content:"already received",thinkingSummary:summary,thinkingSteps:steps,lastEventId:7}]};
  const expectedSummary="Checked API v2.0 / file_7f 😀  OK";
  const expectedSteps=["Read src/main.js #123  done","核对 A-Z 0-9 / path\\name","x".repeat(220)];
  const payload=api.serverConversationPayload(row);
  const normalized=api.normalizeConversationRow(row).messages[0];
  const roundtrip=api.normalizeConversationRow(payload).messages[0];
  for (const message of [payload.messages[0],normalized,roundtrip]){
    assert.equal(message.thinkingSummary,expectedSummary);
    assert.deepEqual(Array.from(message.thinkingSteps),expectedSteps);
    assert.equal(message.content,"already received");
    assert.equal(message.pending,true);
    assert.equal(message.lastEventId,7);
    assert.equal(message.requestId,row.messages[0].requestId);
  }
  assert.equal(row.messages[0].thinkingSummary,summary);
  assert.deepEqual(row.messages[0].thinkingSteps,steps);
});

test("empty draft conversations stay out of local history and remote synchronization", () => {
  const draft={id:"draft_empty_0001",title:"新对话",updatedAt:"2026-12-04T00:00:02Z",messages:[]};
  const real={id:"real_history_0001",title:"真实对话",updatedAt:"2026-12-04T00:00:01Z",
    messages:[{id:"message_user_0001",role:"user",content:"hello"}]};
  const state={storageKey:"history-owner",conversations:[draft,real],
    activeConversationId:draft.id,remoteSyncReady:true};
  const scheduled=[];
  let savedRows=[];
  const context=vm.createContext({
    state,MAX_CONVERSATIONS:15,MAX_LOCAL_MESSAGES:30,
    MAX_LOCAL_HISTORY_CHARS:10000,MAX_LOCAL_MESSAGE_CHARS:10000,
    LOCAL_TRUNCATION_NOTICE:"[truncated]",
    serverConversationPayload:row=>({messages:Array.isArray(row.messages)?row.messages:[]}),
    normalizeMessageContent:content=>content,
    localStorage:{setItem(_key,value){savedRows=JSON.parse(value);}},
    scheduleConversationSync:id=>scheduled.push(id),
  });
  const helperStart=source.indexOf("  function hasPersistableConversation(");
  const helperEnd=source.indexOf("  function messageContentWeight(",helperStart);
  const persistStart=source.indexOf("  function persistHistorySnapshot(");
  const persistEnd=source.indexOf("  function serverConversationPayload(",persistStart);
  const saveStart=source.indexOf("  function saveHistory(");
  const saveEnd=source.indexOf("  function currentConversation(",saveStart);
  assert.ok(helperStart>=0&&helperEnd>helperStart&&persistStart>=0&&persistEnd>persistStart&&saveStart>=0&&saveEnd>saveStart);
  const run=vm.runInContext(
    source.slice(helperStart,helperEnd)+source.slice(persistStart,persistEnd)+
      source.slice(saveStart,saveEnd)+"\nsaveHistory",context
  );
  run();
  assert.deepEqual(Array.from(savedRows,row=>row.id),[real.id]);
  assert.deepEqual(scheduled,[real.id]);
  assert.equal(state.conversations[0].id,draft.id,"the active blank draft remains usable in memory");
});

test("an empty draft cannot issue a server conversation PUT",async()=>{
  const draft={id:"draft_empty_0002",messages:[]};
  let fetches=0;
  const state={
    remoteSyncReady:true,pendingConversationDeletes:new Set(),remoteSyncInFlight:new Map(),
    remoteSyncAgain:new Set(),remoteSyncFingerprints:new Map(),remoteSyncRetryCounts:new Map(),
    storageKey:"owner",user:{user_id:"owner"},conversations:[draft],
  };
  const context=vm.createContext({
    state,serverConversationPayload:row=>({messages:row.messages||[]}),
    hasPersistableConversation:row=>Array.isArray(row.messages)&&row.messages.length>0,
    fetchConversationMutation:async()=>{fetches++;throw Error("must not fetch");},
  });
  const start=source.indexOf("  function scheduleConversationSync(");
  const end=source.indexOf("  async function deleteConversationFromServer(",start);
  assert.ok(start>=0&&end>start);
  const sync=vm.runInContext(source.slice(start,end)+"\nsyncConversationToServer",context);
  await sync(draft.id);
  assert.equal(fetches,0);
});


test("an empty request-bound assistant placeholder alone is not a history conversation",()=>{
  const start=source.indexOf("  function hasPersistableConversation(");
  const end=source.indexOf("  function messageContentWeight(",start);
  assert.ok(start>=0&&end>start);
  const hasPersistable=vm.runInNewContext(
    source.slice(start,end)+"\nhasPersistableConversation",
    {serverConversationPayload:row=>({messages:row.messages||[]}),MAX_CONVERSATIONS:15,
      state:{activeConversationId:""}}
  );
  assert.equal(hasPersistable({messages:[{
    id:"orphan",role:"assistant",content:"",requestId:"req_orphan_123456",
    pending:false,toolEvents:[],references:[],
  }]}),false);
  assert.equal(hasPersistable({messages:[{id:"user",role:"user",content:"question"}]}),true);
});


test("conversation delta coalesces an SSE event received during an in-flight pull", async () => {
  const conversation = {
    id:"c2a_delta_coalesce_0001",title:"GitHub write",updatedAt:"2026-12-09T10:00:00Z",serverRevision:1,
    messages:[
      {id:"user",role:"user",content:"@github write the game",createdAt:"2026-12-09T09:59:00Z"},
      {id:"assistant",role:"assistant",content:"",requestId:"",pending:true,recoveryStatus:"tool_planning",
        createdAt:"2026-12-09T09:59:01Z"},
    ],
  };
  const finalRow = {
    ...conversation,revision:2,updatedAt:"2026-12-09T10:01:00Z",
    messages:[
      conversation.messages[0],
      {id:"assistant",role:"assistant",content:"GitHub 写入已通过服务端回读验证。\n\n- owner/repo/game.py（Commit "+"b".repeat(40)+"）",
        requestId:"req_plugin_final_delta_coalesce",pending:false,recoveryStatus:"completed",
        createdAt:"2026-12-09T09:59:01Z"},
    ],
  };
  const state = {
    user:{user_id:"alice"},storageKey:"alice",remoteSyncReady:true,
    remoteDeltaInFlight:false,remoteDeltaPending:false,
    streaming:false,voiceActive:false,pendingImages:[],pendingFiles:[],
    recoveryInFlight:new Set(),pendingConversationDeletes:new Set(),
    remoteSyncInFlight:new Map(),remoteSyncTimers:new Map(),
    remoteSyncFingerprints:new Map(),remoteSyncRetryCounts:new Map(),
    conversations:[conversation],activeConversationId:conversation.id,
    streamingConversationId:"",searchController:null,searchResults:null,sidebarPage:"",
  };
  let calls=0,firstReply,secondReply,renders=0,finishSecond;
  const secondRendered = new Promise(resolve=>{finishSecond=resolve;});
  const ctx=vm.createContext({
    state,MAX_CONVERSATIONS:15,mergeConversation,
    fetchConversationMutation:()=>{
      calls++;
      if(calls===1) return new Promise(resolve=>{firstReply=resolve;});
      if(calls===2) return new Promise(resolve=>{secondReply=resolve;});
      throw new Error("unexpected extra delta pull");
    },
    normalizeConversationRow:row=>({...row,serverRevision:row.revision}),
    serverConversationPayload:row=>row,
    persistHistorySnapshot(){},scheduleConversationSync(){},
    selectAvailableTextModel(){},currentConversation(){return state.conversations[0];},
    renderAll(){renders++;finishSecond();},hydrateNativeSnapshots(){},
    recordClientDiagnostic(){},
  });
  const start=source.indexOf("  function canPullConversationDelta(");
  const end=source.indexOf("  function scheduleConversationSync(",start);
  const pull=vm.runInContext(retentionHelpers+source.slice(start,end)+"\npullConversationDelta",ctx);

  const first=pull();
  assert.equal(calls,1);
  await pull(); // second SSE event arrives while the first delta is still in flight
  assert.equal(state.remoteDeltaPending,true);
  assert.equal(calls,1);

  firstReply({response:{ok:true},result:{data:[]}});
  await first;
  assert.equal(calls,2,"the pending event must start a follow-up pull after the first one releases its lock");
  assert.equal(state.remoteDeltaInFlight,true);
  secondReply({response:{ok:true},result:{data:[finalRow]}});
  await secondRendered;

  const delivered=state.conversations[0].messages.find(message=>message.id==="assistant");
  assert.equal(delivered.content,finalRow.messages[1].content);
  assert.equal(delivered.pending,false);
  assert.equal(delivered.recoveryStatus,"completed");
  assert.equal(state.conversations[0].serverRevision,2);
  assert.equal(state.remoteDeltaPending,false);
  assert.equal(renders,1);
});


test("recent list sorts real instants with stable ID tie-breaks and does not displace latest rows for an older active conversation",()=>{
  const rows=[{id:"older-active",updatedAt:"2026-12-10T00:00:00Z",messages:[userMessage("old")]},
    {id:"z",updatedAt:"2026-12-11T09:00:00+08:00",messages:[userMessage("z")]},
    {id:"a",updatedAt:"2026-12-11T01:00:00Z",messages:[userMessage("a")]},
    {id:"b",updatedAt:"2026-12-11T00:59:00Z",messages:[userMessage("b")]}];
  const ctx=vm.createContext({state:{activeConversationId:"older-active"},MAX_CONVERSATIONS:2,
    serverConversationPayload:row=>({messages:row.messages})});
  const retain=vm.runInContext(retentionHelpers+"\nretainRecentConversations",ctx);
  assert.deepEqual(Array.from(retain(rows),r=>r.id),["a","z","older-active"]);
});



test("unsynced older conversation survives the recent cache boundary",()=>{
  const old={id:"dirty",updatedAt:"2026-12-01T00:00:00Z",messages:[userMessage("unsynced")]};
  const rows=[old,...Array.from({length:20},(_,i)=>({id:"new-"+i,updatedAt:"2026-12-11T00:"+String(i).padStart(2,"0")+":00Z",messages:[userMessage("synced")]}))];
  const ctx=vm.createContext({state:{dirtyConversationIds:new Set(["dirty"]),activeConversationId:""},MAX_CONVERSATIONS:15});
  const retain=vm.runInContext(retentionHelpers+"\nretainRecentConversations",ctx);
  assert.equal(retain(rows).length,16);
  assert.equal(retain(rows).at(-1).id,"dirty");
});



test("reply variants retain the original answer but use one selected answer as context",()=>{
  const start=source.indexOf("  function replyVariantGroups(");
  const end=source.indexOf("  function retryUserForMessage(",start);
  const ctx=vm.createContext({});
  const selected=vm.runInContext(source.slice(start,end)+"\nselectedReplyMessages",ctx);
  const rows=[{id:"u",role:"user",selectedReplyId:"a1"},{id:"a1",role:"assistant",content:"old"},
    {id:"a2",role:"assistant",retryOf:"u",content:"new"},{id:"u2",role:"user"}];
  assert.deepEqual(Array.from(selected(rows),r=>r.id),["u","a1","u2"]);
  rows[0].selectedReplyId="a2";
  assert.deepEqual(Array.from(selected(rows),r=>r.id),["u","a2","u2"]);
  rows[2].pending=true;rows[0].selectedReplyId="a1";
  assert.deepEqual(Array.from(selected(rows),r=>r.id),["u","a2","u2"]);
});


test("an idle 409 with an identical canonical conversation settles without a redundant PUT", async () => {
  const run=async({different=false,foreign=false}={})=>{
    const messages=[{id:"u",role:"user",content:"test",createdAt:"2026-12-29T08:44:00Z",pending:false},
      {id:"a",role:"assistant",content:"验收文本 485-H 正常",createdAt:"2026-12-29T08:44:01Z",
       requestId:"req_exact_owner_123",pending:false,recoveryStatus:"completed"}];
    const conversation={id:"c2a_conflict_exact_0001",title:"test",model:"default",apiKeyId:"",
      createdAt:"2026-12-29T08:44:00Z",updatedAt:"2026-12-29T08:44:24Z",messages:structuredClone(messages),serverRevision:2};
    if(different)conversation.title="local renamed title";
    const remote={...conversation,id:foreign?"c2a_foreign_0001":conversation.id,title:"test",
      revision:7,updatedAt:"2026-12-29T08:44:23Z",messages:structuredClone(messages)};
    const state={remoteSyncReady:true,remoteSyncTimers:new Map(),remoteSyncInFlight:new Map(),
      remoteSyncAgain:new Set(),remoteSyncFingerprints:new Map(),remoteSyncRetryCounts:new Map(),
      pendingConversationDeletes:new Set(),remoteSyncWarned:false,conversations:[conversation],
      activeConversationId:conversation.id,user:{user_id:"test-owner"},storageKey:"test-owner-scope"};
    let calls=0,ack=0; const toPayload=row=>({id:row.id,title:row.title,model:row.model,apiKeyId:row.apiKeyId,
      createdAt:row.createdAt,updatedAt:row.updatedAt,messages:row.messages.map(m=>{
        const out={id:m.id,role:m.role,content:m.content,createdAt:m.createdAt,pending:!!m.pending};
        if(m.requestId)out.requestId=m.requestId;if(m.recoveryStatus)out.recoveryStatus=m.recoveryStatus;return out;
      })});
    const context=vm.createContext({state,AbortController,
      window:{setTimeout:()=>1,clearTimeout(){}},
      fetch:async(_url,options)=>{
        calls++;const body=JSON.parse(options.body);
        if(calls>1 && different && !foreign){
          assert.equal(body.expected_revision,7);
          assert.equal(body.conversation.title,"local renamed title");
          return {ok:true,status:200,json:async()=>({conversation:{...body.conversation,revision:8}})};
        }
        return {ok:false,status:409,json:async()=>({conversation:remote})};
      },
      serverConversationPayload:toPayload,
      normalizeConversationRow:row=>({...row,serverRevision:row.revision}),
      mergeConversation,
      persistHistorySnapshot(){},renderAll(){},toast(){},
      acknowledgePendingConversation(){ack++;},
    });
    const start=source.indexOf("  function scheduleConversationSync(");
    const end=source.indexOf("  async function deleteConversationFromServer(",start);
    const sync=vm.runInContext(retentionHelpers+source.slice(start,end)+"\nsyncConversationToServer",context);
    await sync(conversation.id);
    return {calls,ack,state,conversation,remote};
  };
  let a=await run();
  assert.equal(a.calls,1,"exact owner conflict must not be rewritten merely to converge revision/time");
  assert.equal(a.conversation.updatedAt,a.remote.updatedAt);
  assert.equal(a.conversation.serverRevision,7);
  assert.equal(a.ack,1);
  assert.equal(a.state.remoteSyncWarned,false);
  assert.ok(a.state.remoteSyncFingerprints.has(a.conversation.id));
  a=await run({different:true});
  assert.equal(a.calls,2,"an actual local edit must still be written");
  assert.equal(a.conversation.title,"local renamed title");
  a=await run({foreign:true});
  assert.equal(a.ack,0,"a mismatched conflict row cannot acknowledge the local conversation");
  assert.equal(a.conversation.id,"c2a_conflict_exact_0001");
});

test("remote delta with only a local timestamp difference does not schedule an echo PUT",async()=>{
  for(const realEdit of [false,true]){
    const remote={id:"delta_timestamp_only",revision:4,title:"server title",updatedAt:"2026-12-29T12:00:00Z",
      messages:[{id:"u",role:"user",content:"hello"}]};
    const local={...remote,revision:undefined,serverRevision:3,title:realEdit?"local edit":"server title",
      updatedAt:"2026-12-29T12:00:01Z"};
    const state={user:{user_id:"u"},storageKey:"u",remoteSyncReady:true,conversations:[local],
      activeConversationId:local.id,pendingImages:[],pendingFiles:[],recoveryInFlight:new Set(),
      pendingConversationDeletes:new Set(),remoteSyncInFlight:new Map(),remoteSyncTimers:new Map(),
      remoteSyncFingerprints:new Map(),remoteSyncRetryCounts:new Map()};
    const scheduled=[];
    const toPayload=row=>({id:row.id,title:row.title,updatedAt:row.updatedAt,messages:row.messages.map(m=>({id:m.id,role:m.role,content:m.content,lastEventId:Number(m.lastEventId||0)}))});
    const ctx=vm.createContext({state,MAX_CONVERSATIONS:15,
      fetchConversationMutation:async()=>({response:{ok:true},result:{data:[remote]}}),
      normalizeConversationRow:row=>({...row,serverRevision:row.revision}),mergeConversation,
      serverConversationPayload:toPayload,persistHistorySnapshot(){},scheduleConversationSync:id=>scheduled.push(id),
      selectAvailableTextModel(){},currentConversation(){},renderAll(){},hydrateNativeSnapshots(){},recordClientDiagnostic(){},
    });
    const start=source.indexOf("  function canPullConversationDelta(");
    const end=source.indexOf("  function scheduleConversationSync(",start);
    const pull=vm.runInContext(retentionHelpers+source.slice(start,end)+"\npullConversationDelta",ctx);
    await pull();
    assert.equal(state.conversations[0].serverRevision,4);
    assert.equal(state.conversations[0].title,realEdit?"local edit":"server title");
    assert.equal(state.conversations[0].updatedAt,realEdit?local.updatedAt:remote.updatedAt);
    assert.deepEqual(scheduled,realEdit?[remote.id]:[]);
  }
});

test("initial history merge uses server time for identical content and preserves real edits",async()=>{
  for(const realEdit of [false,true]){
    const remote={id:"initial_timestamp_only",revision:5,title:"server",updatedAt:"2026-12-29T12:00:00Z",
      messages:[{id:"u",role:"user",content:"hello"}]};
    const local={...remote,revision:undefined,serverRevision:4,title:realEdit?"edited":"server",updatedAt:"2026-12-29T12:00:01Z"};
    const state={user:{user_id:"u"},storageKey:"u",conversations:[local],activeConversationId:local.id,
      remoteSyncReady:false,remoteSyncFingerprints:new Map(),dirtyConversationIds:new Set()};
    const toPayload=row=>({id:row.id,title:row.title,updatedAt:row.updatedAt,messages:row.messages.map(m=>({id:m.id,role:m.role,content:m.content,lastEventId:Number(m.lastEventId||0)}))});
    const ctx=vm.createContext({state,MAX_CONVERSATIONS:15,
      fetchConversationMutation:async()=>({response:{ok:true},result:{data:[remote]}}),
      normalizeConversationRow:row=>({...row,serverRevision:row.revision}),mergeConversation,
      serverConversationPayload:toPayload,persistHistorySnapshot(){},scheduleConversationSync(){},recordClientDiagnostic(){},
    });
    const start=source.indexOf("  async function syncServerConversations(");
    const end=source.indexOf("  async function retryInitialConversationSync(",start);
    const sync=vm.runInContext(retentionHelpers+source.slice(start,end)+"\nsyncServerConversations",ctx);
    assert.equal(await sync(),true);
    const merged=state.conversations[0];
    assert.equal(merged.serverRevision,5);
    assert.equal(merged.title,realEdit?"edited":"server");
    assert.equal(merged.updatedAt,realEdit?local.updatedAt:remote.updatedAt);
    assert.equal(JSON.stringify(toPayload(merged))===state.remoteSyncFingerprints.get(remote.id),!realEdit);
  }
});

test("unchanged global autosaves preserve a conversation's scheduled retry while real edits restart it",()=>{
  const row={id:"same_payload",title:"initial",messages:[userMessage("hello")]};
  const state={remoteSyncReady:true,user:{user_id:"owner"},storageKey:"owner",conversations:[row],
    remoteSyncTimers:new Map(),remoteSyncRetryCounts:new Map([[row.id,2]]),pendingConversationDeletes:new Set()};
  const timers=new Map();let next=0, syncs=0;
  const ctx=vm.createContext({state,hasPersistableConversation:()=>true,
    serverConversationPayload:r=>({id:r.id,title:r.title,messages:r.messages}),
    window:{setTimeout(fn,delay){const id=++next;timers.set(id,{fn,delay});return id;},clearTimeout(id){timers.delete(id);}},
    syncConversationToServer(){syncs++;},
  });
  const start=source.indexOf("  function scheduleConversationSync(");
  const end=source.indexOf("  async function fetchConversationMutation(",start);
  const schedule=vm.runInContext(source.slice(start,end)+"\nscheduleConversationSync",ctx);
  schedule(row.id,4000);
  const retry=state.remoteSyncTimers.get(row.id);
  const staleCallback=timers.get(retry).fn;
  for(let i=0;i<10;i++)schedule(row.id);
  assert.equal(state.remoteSyncTimers.get(row.id),retry,"unrelated autosaves must not restart unchanged backoff");
  assert.equal(state.remoteSyncRetryCounts.get(row.id),2);
  assert.equal(timers.get(retry).delay,4000);
  row.title="actual edit";
  schedule(row.id);
  const fresh=state.remoteSyncTimers.get(row.id);
  assert.notEqual(fresh,retry);
  assert.equal(state.remoteSyncRetryCounts.has(row.id),false);
  assert.equal(timers.get(fresh).delay,450);
  staleCallback();
  assert.equal(syncs,0,"stale timer callback may not dispatch a write");
  assert.equal(state.remoteSyncTimers.get(row.id),fresh);
  const switchedCallback=timers.get(fresh).fn;
  state.user={user_id:"other"};state.storageKey="other";
  switchedCallback();
  assert.equal(syncs,0,"old account timer must not dispatch against another account");
  assert.equal(state.remoteSyncTimers.has(row.id),false);
});

test("pending recovery provenance survives local and server conversation serialization",()=>{
  const start=source.indexOf("  function hasPersistableMessageContent(");
  const end=source.indexOf("  function messageContentWeight(",start);
  const api=vm.runInNewContext(source.slice(start,end)+"\n({normalizeConversationRow,serverConversationPayload})",{
    MAX_MESSAGES:100,state:{selectedModel:"default"},id:()=>"generated",
    normalizeMessageContent:value=>value,normalizeToolEvents:value=>value||[],
    normalizeToolReferences:value=>value||[],messageAttachmentIds:()=>[],normalizeMediaPlayback:value=>value||[],
  });
  const eventStart=source.indexOf("  function consumeSseFrame(");
  const eventEnd=source.indexOf("  function recoveryStatusLabel(",eventStart);
  const parser=vm.runInNewContext(source.slice(eventStart,eventEnd)+"\nconsumeSseFrame",{
    appendDelta:(assistant,value)=>{assistant.content += String(value || "");},
    limitAssistantText:x=>x,Number,JSON,Array,String,Object,
  });
  const response={id:"reply_pending",role:"assistant",content:"A😀B",pending:true,
    requestId:"req_pending_recovery_1234",recoveryStatus:"recovering",lastEventId:3,provisionalRecoveryText:true};
  const row={id:"pending-recovery",messages:[response]};
  for(const stored of [row,api.serverConversationPayload(row)]){
    const restored=api.normalizeConversationRow(JSON.parse(JSON.stringify(stored))).messages[0];
    assert.equal(restored.lastEventId,3);
    parser("id: 4\nevent: delivery.delta\ndata: "+JSON.stringify({delta:"canonical"})+"\n\n",restored);
    assert.equal(restored.content,"canonical","first canonical chunk must replace the persisted provisional body");
    assert.equal(restored.provisionalRecoveryText,false);
  }
  for(const value of [
    {...response,pending:false,recoveryStatus:"completed"},
    {...response,role:"user"},
    {...response,requestId:""},
    {...response,content:""},
    {...response,provisionalRecoveryText:"true"},
  ]){
    const normalized=api.normalizeConversationRow({id:"invalid-recovery",messages:[value]});
    const payload=api.serverConversationPayload({id:"invalid-recovery",messages:[value]});
    assert.notEqual(normalized.messages[0]?.provisionalRecoveryText,true);
    assert.notEqual(payload.messages[0]?.provisionalRecoveryText,true);
  }
});

test("equal pending snapshots merge the exact same body and cursor provenance only",()=>{
  const pending={id:"reply",role:"assistant",requestId:"req_recovery_merge_1234",
    content:"partial",pending:true,recoveryStatus:"recovering",lastEventId:8};
  const row=message=>({id:"conv",messages:[message],serverRevision:2});
  const marked={...pending,provisionalRecoveryText:true};
  assert.equal(mergeConversation(row(pending),row(marked)).messages[0].provisionalRecoveryText,true);
  assert.equal(mergeConversation(row(marked),row(pending)).messages[0].provisionalRecoveryText,true);
  for(const other of [
    {...marked,requestId:"req_other_recovery_1234"},
    {...marked,lastEventId:7},
    {...marked,content:"another"},
  ]){
    assert.notEqual(mergeConversation(row(pending),row(other)).messages[0].provisionalRecoveryText,true);
  }
  const completed={...pending,pending:false,recoveryStatus:"completed",content:"official"};
  assert.notEqual(mergeConversation(row(completed),row(marked)).messages[0].provisionalRecoveryText,true);
  assert.equal(mergeConversation(row(completed),row(marked)).messages[0].content,"official");
});

test("same pending request checkpoint keeps its longer matching text independently of tool metadata",()=>{
  const short={id:"reply",role:"assistant",requestId:"req_merge_body_123456",
    content:"A😀",pending:true,recoveryStatus:"recovering",lastEventId:8,
    provisionalRecoveryText:true,toolEvents:[{callId:"call_1",status:"completed",output:"metadata ".repeat(40)}]};
  const long={...short,content:"A😀B",toolEvents:[]};
  const row=message=>({id:"conv",messages:[message],serverRevision:2});
  for(const [remote,local] of [[short,long],[long,short]]){
    const result=mergeConversation(row(remote),row(local)).messages[0];
    assert.equal(result.content,"A😀B");
    assert.equal(result.lastEventId,8);
    assert.equal(result.provisionalRecoveryText,true);
    assert.equal(result.toolEvents[0].callId,"call_1");
  }
});

test("idless persisted pending checkpoints retain their longer exact prefix across history sync",()=>{
  const short={id:"reply",role:"assistant",requestId:"req_zero_cursor_123456",
    content:"A😀",pending:true,recoveryStatus:"recovering",lastEventId:0,
    provisionalRecoveryText:true,toolEvents:[{callId:"call_1",status:"completed",output:"metadata ".repeat(40)}]};
  const long={...short,content:"A😀B",toolEvents:[]};
  const row=message=>({id:"conv",messages:[message],serverRevision:2});
  for(const [remote,local] of [[short,long],[long,short]]){
    const result=mergeConversation(row(remote),row(local)).messages[0];
    assert.equal(result.content,"A😀B");
    assert.equal(result.lastEventId,0);
    assert.equal(result.pending,true);
    assert.equal(result.provisionalRecoveryText,true);
    assert.equal(result.toolEvents[0].callId,"call_1");
  }
});

test("zero-cursor prefix merge requires explicit matching pending provenance and exact identity",()=>{
  const short={id:"reply",role:"assistant",requestId:"req_zero_cursor_123456",
    content:"A😀",pending:true,recoveryStatus:"recovering",lastEventId:0,
    provisionalRecoveryText:true,toolEvents:[{callId:"call_1",status:"completed",output:"metadata ".repeat(40)}]};
  const long={...short,content:"A😀B",toolEvents:[]};
  const row=message=>({id:"conv",messages:[message],serverRevision:2});
  for(const other of [
    {...long,lastEventId:1},
    {...long,lastEventId:undefined},
    {...long,lastEventId:"0"},
    {...long,requestId:"req_other_cursor_123456"},
    {...long,provisionalRecoveryText:false},
    {...long,content:"different"},
  ]){
    const result=mergeConversation(row(short),row(other)).messages[0];
    assert.equal(result.content,"A😀");
    assert.equal(result.provisionalRecoveryText,true);
  }
  const terminal={...short,pending:false,recoveryStatus:"completed",content:"official",provisionalRecoveryText:false};
  const result=mergeConversation(row(terminal),row(long)).messages[0];
  assert.equal(result.content,"official");
  assert.equal(result.pending,false);
  assert.notEqual(result.provisionalRecoveryText,true);
});

test("preview prefix merge does not infer provenance or replace divergent or terminal text",()=>{
  const short={id:"reply",role:"assistant",requestId:"req_merge_body_123456",
    content:"A😀",pending:true,recoveryStatus:"recovering",lastEventId:8,
    provisionalRecoveryText:true,toolEvents:[{callId:"call_1",status:"completed",output:"metadata ".repeat(40)}]};
  const row=message=>({id:"conv",messages:[message],serverRevision:2});
  for(const other of [
    {...short,content:"A😀B",lastEventId:9,toolEvents:[]},
    {...short,content:"A😀B",provisionalRecoveryText:false,toolEvents:[]},
    {...short,content:"different",toolEvents:[]},
  ]){
    const result=mergeConversation(row(short),row(other)).messages[0];
    assert.equal(result.content,"A😀");
    assert.equal(result.provisionalRecoveryText,true);
  }
  const terminal={...short,pending:false,recoveryStatus:"completed",content:"final",provisionalRecoveryText:false};
  const result=mergeConversation(row(terminal),row({...short,content:"A😀B"})).messages[0];
  assert.equal(result.content,"final");
  assert.equal(result.pending,false);
  assert.notEqual(result.provisionalRecoveryText,true);
});

test("conflicting explicit request identities cannot contaminate the stored conversation reply",()=>{
  const serverReply={id:"same-message-id",role:"assistant",requestId:"req_server_owned_1234",
    content:"server answer",pending:true,recoveryStatus:"recovering",lastEventId:4,
    references:[{id:"server_ref",title:"Server fixture",url:"https://docs.example.org/server"}],
    toolEvents:[{callId:"server_call",status:"completed",output:"server evidence"}],
    thinkingSteps:["server step"],provisionalRecoveryText:true};
  const conflicting={...serverReply,requestId:"req_local_conflict_1234",content:"unrelated completed reply",
    pending:false,recoveryStatus:"completed",lastEventId:99,provisionalRecoveryText:false,
    references:[{id:"local_ref",title:"Local fixture",url:"https://docs.example.org/local"}],
    toolEvents:[{callId:"local_call",status:"completed",output:"local evidence"}],
    thinkingSteps:["local step"],finishedAt:"2026-12-30T19:01:00Z"};
  const server=message=>({id:"conv",messages:[message],updatedAt:"2026-12-30T19:00:00Z",serverRevision:8});
  const local=message=>({id:"conv",messages:[message,{id:"local-only",role:"user",content:"next question"}],
    updatedAt:"2026-12-30T19:01:00Z",serverRevision:7});
  for(const remote of [serverReply,...["error","completed"].map(status=>({...serverReply,pending:false,
    recoveryStatus:status,provisionalRecoveryText:false}))]){
    const out=mergeConversation(server(remote),local(conflicting));
    const reply=out.messages.find(m=>m.id===remote.id);
    assert.deepEqual(JSON.parse(JSON.stringify(reply)),remote,"conflicting request cannot replace or contribute any metadata");
    assert.equal(out.serverRevision,8);
    assert.ok(out.messages.some(m=>m.id==="local-only"),"preserve unrelated local-only turns");
  }
  const sameRequest={...conflicting,requestId:serverReply.requestId};
  const merged=mergeConversation(server(serverReply),local(sameRequest)).messages.find(m=>m.id===serverReply.id);
  assert.equal(merged.content,sameRequest.content);
  assert.equal(merged.pending,false);
  assert.equal(merged.lastEventId,99);
  assert.deepEqual(Array.from(merged.toolEvents,event=>event.callId),["server_call","local_call"]);
});

test("request-bound textless terminal and unavailable recovery history survives save and reload",()=>{
  const retainedStatuses=["completed","completed_without_text","error","stalled","cancelled","not_found","request_mismatch","invalid_request"];
  const conversations=retainedStatuses.map((status,index)=>({id:"terminal_"+status,updatedAt:"2026-12-30T20:00:00Z",
    messages:[{id:"reply_"+index,role:"assistant",content:"",requestId:"req_terminal_fixture_"+index,
      pending:false,recoveryStatus:status,lastEventId:4}]}));
  const excluded=[
    {id:"empty_draft",messages:[]},
    {id:"orphan",messages:[{id:"orphan_reply",role:"assistant",content:"",requestId:"req_orphan_fixture_123",pending:false}]},
    {id:"invalid_request",messages:[{id:"invalid_reply",role:"assistant",content:"",requestId:"bad-id",
      pending:false,recoveryStatus:"completed"}]},
    {id:"unknown_status",messages:[{id:"unknown_reply",role:"assistant",content:"",requestId:"req_unknown_fixture_123",
      pending:false,recoveryStatus:"unknown"}]},
    {id:"nonterminal",messages:[{id:"nonterminal_reply",role:"assistant",content:"",requestId:"req_nonterminal_fixture_123",
      pending:false,recoveryStatus:"running"}]},
    {id:"malformed_unavailable",messages:[{id:"bad",role:"assistant",content:"",requestId:"bad-id",pending:false,recoveryStatus:"request_mismatch"}]},
    {id:"missing_unavailable",messages:[{id:"missing",role:"assistant",content:"",requestId:"",pending:false,recoveryStatus:"invalid_request"}]},
  ];
  const state={storageKey:"fixture_history",selectedModel:"default",conversations:[...conversations,...excluded],
    activeConversationId:"",remoteSyncReady:true};
  const stored=new Map();
  const localStorage={get length(){return stored.size},key:i=>[...stored.keys()][i],
    getItem:key=>stored.get(key)||null,setItem:(key,value)=>stored.set(key,value)};
  const begin=source.indexOf("  function hasPersistableMessageContent(");
  const end=source.indexOf("  function messageContentWeight(",begin);
  const api=vm.runInNewContext(source.slice(begin,end)+"\n({serverConversationPayload,persistHistorySnapshot,loadHistory,hasPersistableConversation})",{
    state,localStorage,MAX_MESSAGES:100,MAX_CONVERSATIONS:15,MAX_LOCAL_MESSAGES:30,
    MAX_LOCAL_HISTORY_CHARS:10000,MAX_LOCAL_MESSAGE_CHARS:10000,LOCAL_TRUNCATION_NOTICE:"[truncated]",
    id:()=>"fixture_id",normalizeMessageContent:value=>value,normalizeToolEvents:value=>value||[],
    normalizeToolReferences:value=>value||[],messageAttachmentIds:()=>[],normalizeMediaPlayback:value=>value||[],
    toast:()=>{},
  });
  for(const row of conversations){
    assert.equal(api.serverConversationPayload(row).messages[0].requestId,row.messages[0].requestId);
    assert.equal(api.hasPersistableConversation(row),true,"explicit known state must retain its original history: "+row.messages[0].recoveryStatus);
  }
  for(const row of excluded)assert.equal(api.hasPersistableConversation(row),false);
  api.persistHistorySnapshot();
  const saved=JSON.parse(stored.get(state.storageKey));
  assert.deepEqual(saved.map(row=>row.id).sort(),conversations.map(row=>row.id).sort());
  const restored=api.loadHistory();
  assert.deepEqual(Array.from(restored,row=>row.id).sort(),conversations.map(row=>row.id).sort());
  for(const row of restored){
    const original=conversations.find(item=>item.id===row.id).messages[0];
    assert.equal(row.messages[0].requestId,original.requestId);
    assert.equal(row.messages[0].recoveryStatus,original.recoveryStatus);
    assert.equal(row.messages[0].pending,false);
    assert.equal(row.messages[0].content,"");
    assert.equal(row.messages[0].lastEventId,4);
  }
});

test("clipped local provisional history remains an exact prefix for same-request recovery",()=>{
  const begin=source.indexOf("  function hasPersistableMessageContent(");
  const end=source.indexOf("  function messageContentWeight(",begin);
  const limitBegin=source.indexOf("  function limitAssistantText(");
  const limitEnd=source.indexOf("  function messageText(",limitBegin);
  const eventBegin=source.indexOf("  function consumeSseFrame(");
  const eventEnd=source.indexOf("  function recoveryStatusLabel(",eventBegin);
  const localNotice="\n\n[本地缓存仅保留部分内容；完整回答会在服务端同步后恢复]";
  const storage=new Map();
  const localStorage={get length(){return storage.size},key:i=>[...storage.keys()][i],
    getItem:key=>storage.get(key)||null,setItem:(key,value)=>storage.set(key,value)};
  const state={storageKey:"owner-fixture",selectedModel:"default",conversations:[],
    activeConversationId:"active",dirtyConversationIds:new Set(),user:{user_id:"owner-fixture"}};
  const api=vm.runInNewContext(source.slice(limitBegin,limitEnd)+source.slice(begin,end)
    +source.slice(eventBegin,eventEnd)+"\n({persistHistorySnapshot,loadHistory,consumeSseFrame,serverConversationPayload})",{
    state,localStorage,MAX_MESSAGES:500,MAX_CONVERSATIONS:15,MAX_LOCAL_MESSAGES:30,
    MAX_LOCAL_HISTORY_CHARS:1200000,MAX_LOCAL_MESSAGE_CHARS:256000,
    MAX_ASSISTANT_MESSAGE_CHARS:256000,MAX_USER_MESSAGE_CHARS:8000,
    LOCAL_TRUNCATION_NOTICE:localNotice,ASSISTANT_TRUNCATION_NOTICE:"[limit]",
    id:()=>"fixture-id",normalizeToolEvents:value=>value||[],
    normalizeToolReferences:value=>value||[],messageAttachmentIds:()=>[],normalizeMediaPlayback:value=>value||[],
    appendDelta:(row,value)=>{row.content+=String(value||"")},toast:()=>{},
  });
  const active={id:"active",updatedAt:"2027-01-02T00:00:02Z",messages:
    Array.from({length:4},(_,i)=>({id:"full-"+i,role:"assistant",content:"x".repeat(256000),pending:false,recoveryStatus:"completed"}))};
  const prefix=localNotice+"a".repeat(175999-localNotice.length);
  const full=prefix+"😀tail";
  const original={id:"partial",role:"assistant",requestId:"req_cache_prefix_1234",content:full,
    pending:true,provisionalRecoveryText:true,recoveryStatus:"recovering",lastEventId:7};
  const row=message=>({id:"recovering",updatedAt:"2027-01-02T00:00:01Z",messages:[message]});
  const restore=message=>{
    state.conversations=[active,row(message)];
    api.persistHistorySnapshot();
    return api.loadHistory().find(item=>item.id==="recovering").messages[0];
  };
  const restored=restore(original);
  assert.equal(restored.content===prefix,true,"cache budget must retain a complete-character real prefix, not inject notice into evidence");
  assert.equal(restored.lastEventId,7);
  assert.equal(restored.requestId,original.requestId);
  assert.equal(restored.pending,true);
  assert.equal(restored.provisionalRecoveryText,true);
  api.consumeSseFrame("id: 8\nevent: recovery.partial.snapshot\ndata: "+JSON.stringify({
    partial_text_unverified:true,partial_text:full+" more"})+"\n\n",restored);
  assert.equal(restored.content===full+" more",true,"same-request exact snapshot must extend the restored prefix");
  assert.equal(restored.lastEventId,8);
  assert.equal(restored.provisionalRecoveryText,true);
  // Divergence still cannot replace evidence; empty/cursor-only frames do not clear it.
  api.consumeSseFrame("id: 9\nevent: recovery.partial.snapshot\ndata: "+JSON.stringify({
    partial_text_unverified:true,partial_text:"other "+full})+"\n\n",restored);
  assert.equal(restored.content===full+" more",true);
  api.consumeSseFrame('id: 10\nevent: delivery.delta\ndata: {"delta":"canonical"}\n\n',restored);
  assert.equal(restored.content,"canonical");
  assert.equal(restored.provisionalRecoveryText,false);
  assert.equal(original.content===full,true,"live memory is untouched");
  // A canonical pending reply already consumed delivery cursor 7. If the
  // older clean cache clips it, replay begins at cursor 8 and appends after
  // an artificial notice (or missing received bytes) until owner GET works.
  // Keep the recoverable body intact when the aggregate budget can fit it
  // by spending less on ordinary history, not by resetting its cursor.
  const canonical=restore({...original,provisionalRecoveryText:false});
  api.consumeSseFrame('id: 8\nevent: delivery.delta\ndata: {"delta":" more"}\n\n',canonical);
  assert.equal(canonical.content===full+" more",true,"next canonical delta must append to all received text at its existing cursor");
  assert.equal(canonical.lastEventId,8);
  assert.equal(canonical.pending,true);
  assert.notEqual(canonical.provisionalRecoveryText,true);
  const snapshot=JSON.parse(storage.get(state.storageKey));
  assert.equal(snapshot.flatMap(row=>row.messages).reduce((sum,msg)=>sum+msg.content.length,0)<=1200000,true);
  assert.equal(snapshot.find(row=>row.id==="active").messages.some(msg=>msg.content.endsWith(localNotice)),true,
    "ordinary history still displays truthful truncation instead of losing recovery bytes");
  assert.equal(active.messages.every(msg=>msg.content.length===256000),true,"live completed history is untouched");
  for(const message of [{...original,pending:false,recoveryStatus:"completed"},
    {...original,requestId:"bad-id",provisionalRecoveryText:false},
    {...original,lastEventId:0,provisionalRecoveryText:false},
    {...original,lastEventId:"7",provisionalRecoveryText:false}]){
    const control=restore(message);
    assert.equal(control.content.endsWith(localNotice),true,"ordinary cache truncation keeps the existing notice");
  }
  // Multiple recoverable bodies still fit the total budget. Ordinary rows
  // with exhausted unreserved space are skipped, not allowed to steal it.
  const pending=Array.from({length:3},(_,i)=>({...original,id:"pending-"+i,
    requestId:"req_cache_multiple_"+i,content:String(i).repeat(256000),provisionalRecoveryText:false,lastEventId:8+i}));
  state.conversations=[active,{id:"recovering",updatedAt:"2027-01-02T00:00:01Z",messages:pending}];
  api.persistHistorySnapshot();
  const multiple=api.loadHistory().find(item=>item.id==="recovering").messages;
  assert.deepEqual(Array.from(multiple,m=>m.id),pending.map(m=>m.id));
  assert.equal(multiple.every((m,i)=>m.content===pending[i].content&&m.lastEventId===pending[i].lastEventId),true);
  const multiCache=JSON.parse(storage.get(state.storageKey));
  assert.equal(multiCache.flatMap(row=>row.messages).reduce((sum,msg)=>sum+msg.content.length,0),1200000);
  // A structured user text part's serialized overhead can exceed the
  // remaining unreserved code-unit budget. It must not steal reserved room.
  const nearFull=[...pending,{...pending[0],id:"pending-3",requestId:"req_cache_multiple_3"},
    {...pending[0],id:"pending-4",requestId:"req_cache_multiple_4",content:"z".repeat(175999)}];
  state.conversations=[{...active,messages:[{id:"user-part",role:"user",content:[{type:"text",text:"hi"}]}]},
    {id:"recovering",updatedAt:"2027-01-02T00:00:01Z",messages:nearFull}];
  api.persistHistorySnapshot();
  const nearCache=JSON.parse(storage.get(state.storageKey));
  const recovered=api.loadHistory().find(item=>item.id==="recovering").messages;
  assert.equal(recovered.length,nearFull.length);
  assert.equal(recovered.every((msg,i)=>msg.content===nearFull[i].content&&msg.lastEventId===nearFull[i].lastEventId),true);
  assert.equal(nearCache.flatMap(row=>row.messages).reduce((sum,msg)=>sum+
    (typeof msg.content==="string"?msg.content.length:JSON.stringify(msg.content).length),0),1199999);
});
