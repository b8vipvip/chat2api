import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const source=readFileSync("chrome_extension/background.js","utf8");
const start=source.indexOf("const pendingVoiceSessionResumeAcks = new Map();");
const end=source.indexOf("function socketReady()",start);
assert.ok(start>=0 && end>start,"production Voice resume handshake must remain extractable");
const implementation=source.slice(start,end);

function harness(rows) {
  const sent=[];
  const timers=new Map();
  let nextTimer=1;
  const connection={
    readyState:1,
    send(raw){sent.push(JSON.parse(raw));},
  };
  const tabs=rows.map((row,index)=>({id:index+1}));
  const context={
    socket:connection,
    WebSocket:{OPEN:1},
    chrome:{tabs:{sendMessage:async tabId=>{
      const row=rows[tabId-1];
      if(row?.throw)throw new Error("content script unavailable");
      return row?.status || {ok:true,active:false};
    }}},
    chatTabs:async()=>tabs,
    setTimeout(fn,ms){const id=nextTimer++;timers.set(id,{fn,ms});return id;},
    clearTimeout(id){timers.delete(id);},
    Promise,Map,String,Number,JSON,console,
  };
  const api=vm.runInNewContext(
    implementation+"\n({recoverPageOwnedVoiceSession,handleVoiceSessionResumeAck,awaitVoiceSessionResume,pendingVoiceSessionResumeAcks})",
    context,
  );
  return {api,connection,sent,timers,context};
}

{
  const requestId="live_1234567890abcdef1234567890abcdef";
  const sessionId="gptlive_"+"a".repeat(32);
  const h=harness([{status:{ok:true,active:true,requestId,sessionId}}]);
  const pending=h.api.recoverPageOwnedVoiceSession(h.connection);
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
  assert.deepEqual(h.sent,[{
    type:"voice.session.resume",request_id:requestId,session_id:sessionId,
  }],"the replacement Worker must ask the server to reclaim the exact page-owned call");
  assert.equal(h.api.pendingVoiceSessionResumeAcks.size,1);
  assert.equal(h.api.handleVoiceSessionResumeAck({
    type:"voice.session.resume.ack",request_id:requestId,session_id:sessionId,
    accepted:true,reason:"",
  },h.connection),true);
  assert.equal(await pending,true);
  assert.equal(h.api.pendingVoiceSessionResumeAcks.size,0);
}

{
  const h=harness([
    {status:{ok:true,active:true,requestId:"live_1234567890abcdef1234567890abcdef",
      sessionId:"gptlive_"+"b".repeat(32)}},
    {status:{ok:true,active:true,requestId:"live_abcdef1234567890abcdef1234567890",
      sessionId:"gptlive_"+"c".repeat(32)}},
  ]);
  assert.equal(await h.api.recoverPageOwnedVoiceSession(h.connection),false,
    "ambiguous multiple active ChatGPT tabs must never be guessed");
  assert.equal(h.sent.length,0);
}

{
  const h=harness([{status:{ok:true,active:true,requestId:"bad id",sessionId:"gptlive_"+"d".repeat(32)}}]);
  assert.equal(await h.api.recoverPageOwnedVoiceSession(h.connection),false,
    "malformed page state must not be sent to the authenticated Worker socket");
  assert.equal(h.sent.length,0);
}

{
  const h=harness([{throw:true}]);
  assert.equal(await h.api.recoverPageOwnedVoiceSession(h.connection),false,
    "a page without the original Content Script cannot resume a Voice call");
  assert.equal(h.sent.length,0);
}

console.log("voice-live-recovery-v1-passed");
