import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const source=readFileSync("chrome_extension/background.js","utf8");
const mainSource=readFileSync("chrome_extension/voice_live_main.js","utf8");
const contentSource=readFileSync("chrome_extension/content_voice_live.js","utf8");
assert.match(mainSource,/voice\.live\.recovery\.probe/);
assert.match(mainSource,/voice\.live\.recovery\.status/);
assert.match(mainSource,/probe_id/);
assert.match(contentSource,/chat2api\.voice\.live\.recovery\.status/);
assert.match(contentSource,/present:true/);
const start=source.indexOf("const pendingVoiceSessionResumeAcks = new Map();");
const end=source.indexOf("function socketReady()",start);
assert.ok(start>=0 && end>start,"production Voice resume handshake must remain extractable");
const implementation=source.slice(start,end);

function waitForSend(firstSend,completion) {
  return Promise.race([
    firstSend,
    completion.then(()=>{throw new Error("Voice transport completed before sending to the server");}),
  ]);
}

function harness(rows) {
  const sent=[];
  const timers=new Map();
  let nextTimer=1;
  let markFirstSend;
  const firstSend=new Promise(resolve=>{markFirstSend=resolve;});
  const connection={
    readyState:1,
    send(raw){const message=JSON.parse(raw);sent.push(message);markFirstSend(message);},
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
  return {api,connection,sent,timers,context,firstSend};
}

{
  const requestId="live_1234567890abcdef1234567890abcdef";
  const sessionId="gptlive_"+"a".repeat(32);
  const h=harness([{status:{ok:true,present:true,active:true,requestId,sessionId}}]);
  const pending=h.api.recoverPageOwnedVoiceSession(h.connection);
  await waitForSend(h.firstSend,pending);
  assert.deepEqual(h.sent,[{
    type:"voice.session.resume",request_id:requestId,session_id:sessionId,
  }],"the replacement Worker must ask the server to reclaim the exact page-owned call");
  assert.equal(h.api.pendingVoiceSessionResumeAcks.size,1);
  assert.equal(h.api.handleVoiceSessionResumeAck({
    type:"voice.session.resume.ack",request_id:requestId,session_id:sessionId,accepted:true,
  },{}),false,"the resume acknowledgement must come from the current Worker socket");
  assert.equal(h.api.pendingVoiceSessionResumeAcks.size,1);
  assert.equal(h.api.handleVoiceSessionResumeAck({
    type:"voice.session.resume.ack",request_id:requestId,session_id:sessionId,
    accepted:true,reason:"",
  },h.connection),true);
  assert.deepEqual({...await pending},{requestId,resumed:true,ambiguous:false});
  assert.equal(h.api.pendingVoiceSessionResumeAcks.size,0);
}

{
  const h=harness([
    {status:{ok:true,present:true,active:true,requestId:"live_1234567890abcdef1234567890abcdef",
      sessionId:"gptlive_"+"b".repeat(32)}},
    {status:{ok:true,present:true,active:true,requestId:"live_abcdef1234567890abcdef1234567890",
      sessionId:"gptlive_"+"c".repeat(32)}},
  ]);
  assert.deepEqual({...await h.api.recoverPageOwnedVoiceSession(h.connection)},
    {requestId:"",resumed:false,ambiguous:true},
    "ambiguous multiple active ChatGPT tabs must never be guessed");
  assert.equal(h.sent.length,0);
}

{
  const h=harness([{status:{ok:true,present:true,active:true,requestId:"bad id",sessionId:"gptlive_"+"d".repeat(32)}}]);
  assert.deepEqual({...await h.api.recoverPageOwnedVoiceSession(h.connection)},
    {requestId:"bad id",resumed:false,ambiguous:false},
    "malformed page state must not be sent to the authenticated Worker socket");
  assert.equal(h.sent.length,0);
}

{
  const h=harness([{status:{ok:true,present:true,active:false,requestId:"",sessionId:""}}]);
  assert.deepEqual({...await h.api.recoverPageOwnedVoiceSession(h.connection)},
    {requestId:"",resumed:false,ambiguous:false},
    "an injected but idle ChatGPT tab must not block a brand-new Voice session");
  assert.equal(h.sent.length,0);
}

{
  const h=harness([{throw:true}]);
  assert.deepEqual({...await h.api.recoverPageOwnedVoiceSession(h.connection)},
    {requestId:"",resumed:false,ambiguous:false},
    "a page without the original Content Script cannot resume a Voice call");
  assert.equal(h.sent.length,0);
}


const eventStart=source.indexOf("async function awaitVoiceEventAck(event) {");
const eventEnd=source.indexOf("\nconst pendingVoiceSessionResumeAcks",eventStart);
assert.ok(eventStart>=0 && eventEnd>eventStart,
  "production Voice event sender must wait for the reconnect ownership gate");
const eventImplementation=source.slice(eventStart,eventEnd);

function eventHarness(gate) {
  const sent=[];
  const pending=new Map();
  let markFirstSend;
  const firstSend=new Promise(resolve=>{markFirstSend=resolve;});
  const connection={readyState:1,send(raw){const message=JSON.parse(raw);sent.push(message);markFirstSend(message);}};
  const context={
    voiceResumeGate:gate,
    socket:connection,
    socketReady:()=>true,
    pendingVoiceEventAcks:pending,
    crypto:{randomUUID:()=>"voice-event-id"},
    setTimeout:fn=>({fn}),
    clearTimeout:()=>{},
    Promise,Map,String,JSON,WebSocket:{OPEN:1},
  };
  const send=vm.runInNewContext(eventImplementation+"\nawaitVoiceEventAck",context);
  return {send,sent,pending,connection,firstSend};
}

{
  let resolveGate;
  const gate=new Promise(resolve=>{resolveGate=resolve;});
  const h=eventHarness(gate);
  const event={type:"image.progress",kind:"voice-live",request_id:"live_reconnected_123",
    live_event:"response.audio.delta",pcm_base64:"AAAA"};
  const pending=h.send(event);
  await Promise.resolve();
  assert.equal(h.sent.length,0,
    "queued page events must not reach the Broker before the new socket reclaims the original lease");
  resolveGate({requestId:event.request_id,resumed:true,ambiguous:false});
  await waitForSend(h.firstSend,pending);
  assert.equal(h.sent.length,1);
  const row=h.pending.get("voice-event-id");
  assert.ok(row);
  row.resolve({ok:true});
  assert.deepEqual(await pending,{ok:true});
}

{
  const event={type:"image.progress",kind:"voice-live",request_id:"live_rejected_123",
    live_event:"response.audio.delta",pcm_base64:"AAAA"};
  const h=eventHarness(Promise.resolve({
    requestId:event.request_id,resumed:false,ambiguous:false,
  }));
  assert.deepEqual({...await h.send(event)},{ok:false,error:"voice-session-not-resumable"});
  assert.equal(h.sent.length,0,
    "an unclaimed old session must fail closed without publishing into the Broker");
}

{
  const h=eventHarness(Promise.resolve({requestId:"",resumed:false,ambiguous:true}));
  assert.deepEqual({...await h.send({
    type:"image.progress",kind:"voice-live",request_id:"live_ambiguous_123",
    live_event:"response.audio.delta",
  })},{ok:false,error:"voice-session-recovery-ambiguous"});
  assert.equal(h.sent.length,0);
}

console.log("voice-live-recovery-v1-passed");
