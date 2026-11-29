import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import vm from "node:vm";

const workerSource=await readFile(new URL("../chrome_extension/content_request_v6.js",import.meta.url),"utf8");
const relaySource=await readFile(new URL("../chrome_extension/content.js",import.meta.url),"utf8");
const clientSource=await readFile(new URL("../app/chat_client_v1.js",import.meta.url),"utf8");
const journalSource=await readFile(new URL("../app/web_chat_event_journal_v1.py",import.meta.url),"utf8");
const conversationSource=await readFile(new URL("../app/web_chat_conversations_v1.py",import.meta.url),"utf8");

const replyStart=workerSource.indexOf("  function assistantOnlyReplyText(");
const replyEnd=workerSource.indexOf("\n  function ",replyStart+1);
assert.ok(replyStart>=0 && replyEnd>replyStart,"Worker reply boundary helper must exist");
const updateStart=workerSource.indexOf("  async function updateCapturedText(");
const updateEnd=workerSource.indexOf("\n  function preferredResponseText(",updateStart);
assert.ok(updateStart>=0 && updateEnd>updateStart,"Worker streaming delta helper must exist");
const emitted=[];
const workerUpdate=vm.runInNewContext(
  workerSource.slice(replyStart,replyEnd)+"\n"+
  workerSource.slice(updateStart,updateEnd)+"\nupdateCapturedText",
  {
    document:{querySelectorAll:()=>[]},
    normalize:value=>String(value||"").replace(/\s+/g," ").trim(),
    transientText:()=>false,
    bindNativeReplyScope:()=>{},
    native:null,
    emit:async event=>emitted.push(event),
    Date,Set,Map,String,Math,
  },
);

// Use an exact 200k fixture to cross the old Web Chat truncation boundary.
const replyUnit="完整 Worker 长回复内容。";
const longReply=replyUnit.repeat(Math.ceil(200_000/replyUnit.length)).slice(0,200_000);
const active={requestId:"req_worker_long_123456",promptNormalized:""};
const captured=await workerUpdate(active,longReply,"");
assert.equal(captured,longReply);
assert.equal(emitted.length,1);
assert.equal(emitted[0].type,"chat.delta");
assert.equal(emitted[0].request_id,active.requestId);
assert.equal(emitted[0].delta,longReply,
  "the real Worker DOM-capture helper must emit the entire 200k-character delta");

const relayStart=relaySource.indexOf("  async function updateCapturedText(");
const relayEnd=relaySource.indexOf("\n  async function monitor(",relayStart);
assert.ok(relayStart>=0 && relayEnd>relayStart,"Worker content relay helper must exist");
const relayed=[];
const relay=vm.runInNewContext(
  relaySource.slice(relayStart,relayEnd)+"\nupdateCapturedText",
  {
    emit:async event=>relayed.push(event),
    nextWorkerEventId:()=> "req_worker_long_123456:1",
    String,
  },
);
assert.equal(await relay(active,longReply,""),longReply);
assert.equal(relayed.length,1);
assert.equal(relayed[0].type,"chat.delta");
assert.equal(relayed[0].delta.length,longReply.length);
assert.equal(relayed[0].delta,longReply,
  "the content-script relay must not truncate the Worker delta");

assert.match(workerSource,/content\.length > 300000/);
assert.match(journalSource,/_MAX_TEXT_CHARS = 2_000_000/);
assert.match(journalSource,/_MAX_EVENT_CHARS = 1_000_000/);
assert.match(clientSource,/MAX_ASSISTANT_MESSAGE_CHARS = 256000/);
assert.match(conversationSource,/_MAX_ASSISTANT_MESSAGE_CHARS = 256000/);
console.log("web-chat-real-worker-long-reply-capture-relay-and-journal-passed");
