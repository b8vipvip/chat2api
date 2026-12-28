import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";
import test from "node:test";

const source=readFileSync("app/chat_stream_recovery_v1.js","utf8");
const api=vm.runInNewContext(source+"\nwindow.Chat2APIStreamRecoveryV1", {
  window:{}, AbortController, setTimeout, clearTimeout, TextDecoder,
});
const input={request_id:"req_replay_test42",assistant_message_id:"message_replay_42"};
const frame=(id,event,data)=>"id: "+id+"\nevent: "+event+"\ndata: "+JSON.stringify(data)+"\n\n";

async function replay(frames, observed=[]){
  const methods=[];
  const controller=api.create({onEvent:event=>observed.push(event),fetcher:async (url,options)=>{
    assert.match(url,/\/requests\/req_replay_test42\/events\?after=7$/);
    methods.push(options.method);
    return {ok:true,body:new ReadableStream({start(body){
      for(const row of frames) body.enqueue(new TextEncoder().encode(row));
      body.close();
    }})};
  }});
  try { return await controller.replay(input,7); }
  finally { assert.deepEqual(methods,["GET"],"replay must never resubmit the original turn"); }
}

test("invalid frame data does not interrupt replay or advance the UI cursor",async()=>{
  const seen=[];
  const result=await replay([
    frame(8,"delivery.error", null),
    frame(9,"delivery.delta",{delta:"partial"}),
    frame(10,"delivery.completed",{}),
  ],seen);
  assert.deepEqual(seen.map(e=>e.id),[9,10]);
  assert.equal(result.status,"completed");
  assert.equal(result.terminal,true);
});

test("delivery.stalled retains its non-success status and partial response on replay",async()=>{
  const result=await replay([frame(8,"delivery.stalled",{partial_text:"partial"})]);
  assert.equal(result.status,"stalled");
  assert.equal(result.partial_text,"partial");
  assert.equal(result.terminal,true);
  const cancelled=await replay([frame(8,"delivery.cancelled",{})]);
  assert.equal(cancelled.status,"cancelled");
});

function interruptedBody() {
  return new Response(new ReadableStream({start(body) {
    body.error(new TypeError("fixture: response body interrupted after headers"));
  }}),{status:200,headers:{"Content-Type":"application/json"}});
}

test("recovery retries an interrupted successful response body without resending",async()=>{
  const calls=[], updates=[];
  const controller=api.create({pollIntervalMs:250,maxDurationMs:3000,
    onUpdate:u=>updates.push(u.status),fetcher:async (url,options)=>{
      calls.push([url, options.method]);
      if(calls.length===1) return interruptedBody();
      return new Response(JSON.stringify({
        request_id:input.request_id,status:"completed",terminal:true,
        response_text_available:true,response_text:"fixture complete",
      }),{headers:{"Content-Type":"application/json"}});
    }});
  const result=await controller.resume(input);
  assert.equal(result.status,"completed");
  assert.equal(result.response_text,"fixture complete");
  assert.deepEqual(updates,["recovering","reconnecting","completed"]);
  assert.equal(calls.length,2);
  assert.ok(calls.every(([url,method])=>method==="GET" && url.endsWith("/req_replay_test42/recovery")));
});

test("recovery does not retry malformed JSON or bypass an authentication response",async()=>{
  let calls=0;
  let controller=api.create({fetcher:async()=>{calls++;return new Response("not json");}});
  assert.equal((await controller.resume(input)).status,"invalid_response");
  assert.equal(calls,1);
  calls=0;
  controller=api.create({pollIntervalMs:250,maxDurationMs:3000,fetcher:async()=>{
    calls++;return calls===1?interruptedBody():new Response("",{status:401});
  }});
  assert.equal((await controller.resume(input)).status,"auth_required");
  assert.equal(calls,2);
});

test("recurring interrupted body reads stay nonterminal and stop at recovery deadline",async()=>{
  let calls=0;
  const controller=api.create({pollIntervalMs:250,maxDurationMs:1000,fetcher:async()=>{
    calls++;return interruptedBody();
  }});
  const result=await controller.resume(input);
  assert.equal(result.status,"recovery_timeout");
  assert.equal(result.terminal,false);
  assert.ok(calls>=2 && calls<=4);
});

test("HTTP 408 recovery timeout retries the original GET and accepts the later snapshot",async()=>{
  const calls=[],updates=[];
  const controller=api.create({pollIntervalMs:250,maxDurationMs:3000,
    onUpdate:u=>updates.push(u.status),fetcher:async(url,options)=>{
      calls.push([url,options.method]);
      return calls.length===1?new Response("",{status:408}):new Response(JSON.stringify({
        request_id:input.request_id,status:"completed",terminal:true,
        response_text_available:true,response_text:"fixture complete",
      }),{headers:{"Content-Type":"application/json"}});
    }});
  const result=await controller.resume(input);
  assert.equal(result.status,"completed");
  assert.equal(result.response_text,"fixture complete");
  assert.deepEqual(updates,["recovering","reconnecting","completed"]);
  assert.equal(calls.length,2);
  assert.ok(calls.every(([url,method])=>method==="GET" && url.endsWith("/req_replay_test42/recovery")));
});

test("repeated HTTP 408 recovery responses remain nonterminal and stop at the existing deadline",async()=>{
  let calls=0;
  const controller=api.create({pollIntervalMs:250,maxDurationMs:1000,fetcher:async()=>{
    calls++;return new Response("",{status:408});
  }});
  const result=await controller.resume(input);
  assert.equal(result.status,"recovery_timeout");
  assert.equal(result.terminal,false);
  assert.ok(calls>=2 && calls<=4);
});

test("HTTP 408 recovery retry still stops on a later authorization response",async()=>{
  let calls=0;
  const controller=api.create({pollIntervalMs:250,maxDurationMs:3000,fetcher:async()=>{
    calls++;return new Response("",{status:calls===1?408:403});
  }});
  assert.equal((await controller.resume(input)).status,"auth_required");
  assert.equal(calls,2);
});

test("replay cleanup does not hold terminal state hostage to a stalled stream cancel",async()=>{
  let cancelCalls=0,abortCalls=0,fetchCalls=0;
  let finishCancel;
  const cancelPending=new Promise(resolve=>{finishCancel=resolve;});
  let firstStream;
  const controller=api.create({maxReplayDurationMs:1000,fetcher:async(url,options)=>{
    assert.equal(options.method,"GET");
    assert.match(url,/\/requests\/req_replay_test42\/events\?after=7$/);
    fetchCalls++;
    if(fetchCalls===1){
      options.signal.addEventListener("abort",()=>{abortCalls++;});
      firstStream=new ReadableStream({start(body){
        body.enqueue(new TextEncoder().encode(frame(8,"delivery.stalled",{partial_text:"partial",partial_text_unverified:true})));
      },cancel(){cancelCalls++;return cancelPending;}});
      return new Response(firstStream);
    }
    return new Response(new ReadableStream({start(body){
      body.enqueue(new TextEncoder().encode(frame(9,"delivery.cancelled",{})));body.close();
    }}));
  }});
  const pending=controller.replay(input,7);
  let timer;
  try {
    const result=await Promise.race([pending,new Promise(resolve=>{timer=setTimeout(()=>resolve({status:"fixture_cleanup_hung"}),200);})]);
    assert.equal(result.status,"stalled");
    assert.equal(result.terminal,true);
    assert.equal(result.partial_text,"partial");
    assert.equal(cancelCalls,1);
    assert.equal(abortCalls,1);
    assert.equal(firstStream.locked,false);
    assert.equal((await controller.replay(input,7)).status,"cancelled");
    assert.equal(fetchCalls,2);
  }finally{clearTimeout(timer);finishCancel();await pending;}
});

test("replay interrupted body cleanup releases the active reader and accepts a later GET",async()=>{
  let seen=0, signal;
  const controller=api.create({fetcher:async(url,options)=>{
    assert.equal(options.method,"GET");signal=options.signal;seen++;
    if(seen===1)return new Response(new ReadableStream({start(body){body.error(new TypeError("fixture broken body"));}}));
    return new Response(new ReadableStream({start(body){body.enqueue(new TextEncoder().encode(frame(9,"delivery.completed",{})));body.close();}}));
  }});
  const first=await controller.replay(input,7);
  assert.equal(first.status,"replay_interrupted");
  assert.equal(first.terminal,false);
  assert.equal(signal.aborted,true);
  assert.equal((await controller.replay(input,7)).status,"completed");
});

test("replay cancellation rejection never invents success or traps a later replay",async()=>{
  let calls=0;
  const controller=api.create({fetcher:async(url,options)=>{
    assert.equal(options.method,"GET");calls++;
    if(calls===1)return new Response(new ReadableStream({start(body){
      body.enqueue(new TextEncoder().encode(frame(8,"delivery.delta",{delta:"fixture"})));
      body.enqueue(new TextEncoder().encode(frame(9,"delivery.error",{status:"error"})));
    },cancel(){return Promise.reject(new Error("fixture cancel cleanup rejected"));}}));
    return new Response(new ReadableStream({start(body){
      body.enqueue(new TextEncoder().encode(frame(10,"delivery.delta",{delta:"incomplete"})));body.close();
    }}));
  }});
  const first=await controller.replay(input,7);
  assert.equal(first.status,"error");
  assert.equal(first.terminal,true);
  const next=await controller.replay(input,7);
  assert.equal(next.status,"replay_interrupted");
  assert.equal(next.terminal,false);
  assert.equal(calls,2);
});
