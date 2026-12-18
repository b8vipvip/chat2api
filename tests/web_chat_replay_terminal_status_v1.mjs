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
