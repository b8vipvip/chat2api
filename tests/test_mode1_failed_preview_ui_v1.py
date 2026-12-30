"""Failed Mode 1 recovery is separately displayed, scoped and never final."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js required")
def test_failed_recovery_preview_cache_and_inert_dom():
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs'), vm = require('node:vm');
const source = fs.readFileSync('app/chat_client_v1.js','utf8');
const extract = (begin,end) => {
  const a=source.indexOf(begin), b=source.indexOf(end,a+1);
  assert(a>=0 && b>a); return source.slice(a,b);
};
const storage=new Map();
const sessionStorage={getItem:key=>storage.get(key)||null,setItem:(key,value)=>storage.set(key,value),
  removeItem:key=>storage.delete(key)};
class Element {
  constructor(tag){this.tagName=tag.toUpperCase();this.children=[];this.style={};this.events={};this.textContent="";}
  append(...nodes){this.children.push(...nodes);}
  appendChild(node){this.children.push(node);return node;}
  addEventListener(name,callback){this.events[name]=callback;}
  set innerHTML(value){throw Error("unverified preview must not parse HTML");}
}
const document={createElement:tag=>new Element(tag)};
const assistant={id:"message-a",role:"assistant",requestId:"req_test_12345678",
  content:"old provisional",pending:false,recoveryStatus:"error"};
const conversation={id:"conversation-a",messages:[assistant]};
const state={user:{user_id:"owner-a"},storageKey:"owner-a-key",conversations:[conversation]};
const owner="owner-a",scope="owner-a-key",rid=assistant.requestId;
const partial='<img src="https://example.invalid/secret">\n'+'x'.repeat(40000);
const fallback="system failure notice";
const payload={request_id:rid,status:"error",terminal:true,partial_text_unverified:true,
  partial_text:partial,fallback_text_available:true,fallback_text:fallback};
let fetchCalls=[],renders=0;
const context={state,sessionStorage,document,limitAssistantText:String,
  currentConversation:()=>conversation,renderMessages:()=>renders++,toast:()=>{},
  fetch:async(url,options)=>{fetchCalls.push({url,options});return {ok:true,json:async()=>payload};},
  applyMessageReferences(){},window:{},Date,JSON,Boolean,String,Array,Object,Number,Math,AbortController,setTimeout,clearTimeout};
const api=vm.runInNewContext(extract('  const previewCacheKey =','  function consumeNativeSseFrame(')+
  extract('  function consumeSseFrame(','  function recoveryStatusLabel(')+
  '\n({interruptedTextCache,rememberFailedRecoveryPreview,renderFailedRecoveryPreview,consumeSseFrame})',context);
(async()=>{
  assert.equal(api.rememberFailedRecoveryPreview(conversation,assistant,{...payload,partial_text_unverified:false},owner,scope),false);
  assert.equal(api.rememberFailedRecoveryPreview(conversation,assistant,{...payload,request_id:"req_other_12345678"},owner,scope),false);
  assert.equal(api.interruptedTextCache("read-worker",conversation.id,rid),"");
  // Retained raw terminal payload updates only the failure notice, not answer.
  assert.equal(api.consumeSseFrame("event: delivery.error\ndata: "+JSON.stringify(payload),assistant),true);
  assert.equal(assistant.content,fallback);
  assert.equal(assistant.replayTerminalStatus,"error");
  assert.equal(api.rememberFailedRecoveryPreview(conversation,assistant,payload,owner,scope),true);
  assert.equal(api.interruptedTextCache("read-worker",conversation.id,rid),partial.slice(0,32000));
  const preview=api.renderFailedRecoveryPreview(conversation,assistant);
  assert.equal(preview.tagName,"ASIDE");
  assert.match(preview.children[0].textContent,/未完成正文.*未确认完整/);
  assert.equal(preview.children[1].textContent,partial.slice(0,32000));
  assert.equal(preview.children[1].children.length,0);
  assert.equal(assistant.content,fallback);
  // Native interruption arriving late must not replace the Worker checkpoint.
  api.interruptedTextCache("save",conversation.id,rid,{tag:"div",text:"late DOM"});
  assert.equal(api.interruptedTextCache("read-worker",conversation.id,rid),partial.slice(0,32000));
  assert.equal(api.interruptedTextCache("read",conversation.id,rid),"late DOM");
  // 471-A: both arrival orders preserve independently sourced, unverified
  // text when the Worker checkpoint contains only the opening Markdown '#'.
  for (const workerFirst of [true,false]) {
    api.interruptedTextCache("delete",conversation.id);
    const native={tag:"div",children:[{tag:"h1",text:"验收记录"},
      {tag:"p",text:"验收结束 471-A"}]};
    const saveNative=()=>api.interruptedTextCache("save",conversation.id,rid,native);
    const saveWorker=()=>api.rememberFailedRecoveryPreview(conversation,assistant,
      {...payload,partial_text:"#"},owner,scope);
    if(workerFirst){saveWorker();saveNative();}else{saveNative();saveWorker();}
    assert.equal(api.interruptedTextCache("read-worker",conversation.id,rid),"#");
    assert.match(api.interruptedTextCache("read",conversation.id,rid),/验收结束 471-A/);
    // A second GET after reload must not erase the separately retained text.
    saveWorker();
    assert.match(api.interruptedTextCache("read",conversation.id,rid),/验收结束 471-A/);
    assert.equal(assistant.content,fallback);
  }
  api.rememberFailedRecoveryPreview(conversation,assistant,payload,owner,scope);
  // Rich copy body excludes the separately appended preview.
  assert.ok(source.includes("content.append(header, body);"));
  assert.ok(source.includes("content.appendChild(preview);"));
  assert.ok(source.includes("copyMessageRichText(body,copied)"));
  // Terminal state alone is insufficient across another account or request.
  const oldPreview=api.renderFailedRecoveryPreview(conversation,assistant);
  state.user={user_id:"owner-b"};state.storageKey="owner-b-key";
  assert.equal(api.rememberFailedRecoveryPreview(conversation,assistant,payload,owner,scope),false);
  assert.equal(api.interruptedTextCache("read-worker",conversation.id,rid),"");
  state.user={user_id:owner};state.storageKey=scope;
  // Cache loss/refresh is recoverable via explicit owner-scoped GET, no POST.
  api.interruptedTextCache("delete",conversation.id);
  const buttonArea=api.renderFailedRecoveryPreview(conversation,assistant);
  assert.equal(buttonArea.children[0].tagName,"BUTTON");
  await buttonArea.children[0].events.click();
  assert.equal(fetchCalls.length,1);
  assert.equal(fetchCalls[0].url,"/api/user/chat/requests/"+rid+"/recovery");
  assert.equal(fetchCalls[0].options.method,"GET");
  assert.equal(fetchCalls[0].options.credentials,"same-origin");
  assert.ok(fetchCalls[0].options.signal instanceof AbortSignal);
  assert.equal(fetchCalls[0].options.signal.aborted,false);
  assert.equal(renders,1);
  assert.equal(api.interruptedTextCache("read-worker",conversation.id,rid),partial.slice(0,32000));
  // A previously opened callback cannot read/write after switching accounts.
  api.interruptedTextCache("delete",conversation.id);
  const staleButton=api.renderFailedRecoveryPreview(conversation,assistant).children[0];
  state.user={user_id:"owner-b"};state.storageKey="owner-b-key";
  await staleButton.events.click();
  assert.equal(fetchCalls.length,1);
  state.user={user_id:owner};state.storageKey=scope;
  assistant.recoveryStatus="completed";
  assert.equal(api.renderFailedRecoveryPreview(conversation,assistant),null);
  api.interruptedTextCache("clear");
  assert.equal(storage.size,0);
})().catch(err=>{console.error(err);process.exitCode=1;});
"""
    subprocess.run(["node", "-e", script], check=True, cwd=ROOT, timeout=20)
