import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";
import {TextDecoder, TextEncoder} from "node:util";

const isolated = readFileSync("chrome_extension/content_network_stream_recovery_v55.js","utf8");
const main = readFileSync("chrome_extension/network_stream_main_v55.js","utf8");
const tick = () => new Promise(resolve=>setTimeout(resolve,0));

async function isolatedSession(){
  const frames=[], handlers=[];
  const active={requestId:"req_eof_228",cancelled:false,
    networkTerminalTransportErrorAt:0,networkStreamEndedWithoutTerminalAt:0};
  const ctx={
    Date,Number,Map,Math,String,globalThis:null,
    __CHAT2API_REQUEST_CONTENT_V6__:{active},
    chrome:{runtime:{sendMessage:async item=>(frames.push(item.event),{ok:true})}},
    addEventListener:(event,callback)=>{if(event==="message")handlers.push(callback)},
  };
  ctx.globalThis=ctx;
  vm.createContext(ctx);
  vm.runInContext(isolated,ctx);
  const pageWindow = vm.runInContext("globalThis",ctx);
  function send(stream_id,phase,other={}){
    handlers[0]({source:pageWindow,data:{source:"chat2api-network-stream-v55",
      stream_id,phase,...other}});
  }
  send("stream-old","response",{event_stream:true,status:200});
  send("stream-old","assistant-snapshot",{text:"first old answer",sequence:1,parser_source:"json-patch"});
  await tick();
  send("stream-new","response",{event_stream:true,status:200});
  send("stream-new","assistant-snapshot",{text:"verified current answer",sequence:1,parser_source:"json-patch"});
  await tick();
  // Explicit proof was verified by the parser at EOF; isolated observer
  // receives the confirmation only in the final done frame.
  send("stream-new","done",{completion_hint:true,sequence:3,chunks:2,bytes:123});
  for(let i=0;i<8;i++)await tick();
  assert.equal(active.networkTerminalText,"verified current answer");
  assert.equal(active.networkTerminalTransportStreamId,"stream-new");
  assert.ok(active.networkTerminalTransportDoneAt>0);
  assert.equal(active.networkTerminalTransportErrorAt,0,
    "EOF verified terminal proof cannot be ordered after an error decision");
  assert.equal(active.networkStreamEndedWithoutTerminalAt,0);
  // Old stream errors must not overwrite newer successfully verified output.
  send("stream-old","error",{error:"signal is aborted without reason",error_name:"AbortError",
    failure_stage:"read",signal_aborted:true});
  for(let i=0;i<8;i++)await tick();
  assert.equal(active.networkTerminalTransportErrorAt,0);
  assert.equal(active.networkTerminalTransportStreamId,"stream-new");
  assert.equal(active.networkStreamEndedWithoutTerminalAt,0,
    "stale stream errors cannot invalidate a later verified EOF");
  assert.ok(frames.some(f=>f?.diagnostics?.network_stream_failure_stage==="read"));
  assert.ok(frames.some(f=>f?.diagnostics?.network_stream_error_name==="AbortError"));
  assert.ok(frames.some(f=>f?.diagnostics?.network_stream_abort_signal===true));
  const finalDiag=frames.find(f=>f?.diagnostics?.network_stream_phase==="done-with-verified-eof-proof");
  assert.ok(finalDiag);
  assert.equal(finalDiag.diagnostics.network_stream_terminal_proof,true,
    "only matching stream with clean verified EOF supplies transport proof");
  assert.equal(finalDiag.diagnostics.generating_observed,false);
  assert.equal(frames.filter(f=>["chat.completed","chat.error","chat.snapshot","chat.delta"].includes(f?.type)).length,0);

  send("unverified","response",{event_stream:true,status:200});
  send("unverified","assistant-snapshot",{text:"partial answer",sequence:1});
  await tick();
  send("unverified","done",{completion_hint:false,chunks:1,bytes:10});
  for(let i=0;i<8;i++)await tick();
  assert.ok(active.networkTerminalTransportErrorAt>0,
    "bare EOF without assistant marker cannot falsely complete");
  const unverifiedDiag = frames.find(f => f?.diagnostics?.network_stream_phase === "done-without-assistant-terminal");
  assert.equal(unverifiedDiag?.diagnostics?.network_stream_terminal_proof, false);

  // A parser may have observed an end_turn marker before the browser aborts.
  // This is diagnostic marker evidence, NOT a clean transport completion.
  send("marker-aborted","response",{event_stream:true,status:200});
  send("marker-aborted","assistant-snapshot",{text:"partial response",sequence:1});
  await tick();
  send("marker-aborted","assistant-complete",{text:"partial response",sequence:2,
    completion_hint:true,terminal_evidence_source:"assistant-end-turn-patch"});
  await tick();
  send("marker-aborted","error",{error:"signal is aborted without reason",
    error_name:"AbortError",completion_hint:true,signal_aborted:true,
    terminal_marker_abort_order:"marker-observed-before-abort",
    marker_to_native_abort_bucket_v1:"50-249ms"});
  for(let i=0;i<8;i++)await tick();
  const abortDiag = frames.find(f => f?.diagnostics?.network_stream_phase === "error" &&
    f?.diagnostics?.network_stream_id === "marker-aborted");
  assert.equal(abortDiag?.diagnostics?.network_stream_terminal_marker_seen,true);
  assert.equal(abortDiag?.diagnostics?.network_stream_terminal_marker_abort_order,
    "marker-observed-before-abort");
  assert.equal(abortDiag?.diagnostics?.network_stream_marker_to_native_abort_bucket_v1,"50-249ms");
  assert.equal(abortDiag?.diagnostics?.network_stream_terminal_proof,false,
    "aborted reader may not advertise clean EOF completion");

  // A stale aborted clone must not suppress a newer same-request SSE.
  send("current-old","response",{event_stream:true,status:200});
  send("current-old","assistant-snapshot",{text:"old short lead-in",sequence:1});
  await tick();
  send("current-old","error",{error:"signal is aborted without reason",
    error_name:"AbortError",signal_aborted:true});
  for(let i=0;i<3;i++)await tick();
  assert.equal(active.networkUnverifiedStreamId,"current-old");
  assert.ok(active.networkStreamEndedWithoutTerminalAt>0);
  send("current-new","response",{event_stream:true,status:200});
  await tick();
  assert.equal(active.networkStreamResponseId,"current-new");
  assert.equal(active.networkStreamEndedWithoutTerminalAt,0,
    "new accepted SSE clears stale unverified ending");
  assert.equal(active.networkTerminalTransportErrorAt,0);
  assert.equal(active.networkUnverifiedStreamId,"");
  assert.equal(active.networkObservedText,"",
    "new response must not inherit old assistant evidence before any new bytes");
  assert.equal(active.networkObservedAt,0);
  send("current-old","assistant-snapshot",{text:"stale longer text",sequence:3});
  send("current-old","error",{error:"late stale AbortError",signal_aborted:true,
    terminal_marker_abort_order:"unrecognized source data",
    marker_to_native_abort_bucket_v1:"private synthetic datum",
    parser_post_marker_state:"buffered-data"});
  for(let i=0;i<6;i++)await tick();
  assert.equal(active.networkStreamEndedWithoutTerminalAt,0);
  assert.equal(active.networkTerminalTransportErrorAt,0);
  assert.notEqual(active.networkObservedText,"stale longer text");
  const staleDiag = frames.filter(f=>f?.diagnostics?.network_stream_phase==="error" &&
    f?.diagnostics?.network_stream_id==="current-old").at(-1);
  assert.equal(staleDiag?.diagnostics?.network_stream_terminal_marker_abort_order,null);
  assert.equal(Object.hasOwn(staleDiag.diagnostics,"network_stream_marker_to_native_abort_bucket_v1"),false);
  send("current-new","assistant-snapshot",{text:"new complete reply",sequence:1,
    parser_source:"json-patch"});
  await tick();
  send("current-new","done",{completion_hint:true,sequence:2,chunks:2,bytes:100});
  for(let i=0;i<6;i++)await tick();
  assert.equal(active.networkTerminalText,"new complete reply");
  assert.equal(active.networkTerminalTransportStreamId,"current-new");
  assert.equal(active.networkTerminalTransportErrorAt,0);
  assert.equal(active.networkStreamEndedWithoutTerminalAt,0);
  // A late rich suffix can follow an explicit marker. The full body may be
  // observable on that clone, but still gives no transport proof on abort.
  const beginning="| Product | Value |\n| --- | --- |\n| A | 7 |";
  const full=beginning+"\n\n> Tail: [Reference](https://example.com)";
  for(const [stream,tail,outcome] of [
    ["truncated-abort",false,"error"], ["late-tail-abort",true,"error"], ["late-tail-eof",true,"done"],
  ]) {
    send(stream,"response",{event_stream:true,status:200});
    send(stream,"assistant-snapshot",{text:beginning,sequence:1,parser_source:"json-patch"});
    send(stream,"assistant-complete",{text:beginning,sequence:2,
      completion_hint:true,terminal_evidence_source:"sse-protocol-complete"});
    if(tail) send(stream,"assistant-snapshot",{text:full,sequence:3,parser_source:"json-patch"});
    await tick();
    assert.equal(active.networkTerminalText,tail ? full : beginning);
    assert.equal(active.networkTerminalTransportDoneAt,0,"visible text is only an observation");
    send(stream,outcome,{completion_hint:true,sequence:4,error:"network-observer-read-AbortError",
      parser_post_marker_state:"unrecognized source data"});
    await tick();
    assert.equal(Boolean(active.networkTerminalTransportDoneAt),outcome==="done");
    assert.equal(Boolean(active.networkTerminalTransportErrorAt),outcome==="error");
    if(outcome==="error"){
      const diag=frames.find(f=>f.diagnostics?.network_stream_id===stream && f.diagnostics.network_stream_phase==="error");
      assert.equal(diag?.diagnostics.network_stream_parser_post_marker_state,null);
    }
  }
  send("overlap-old","response",{event_stream:true,status:200});
  send("overlap-new","response",{event_stream:true,status:200});
  send("overlap-old","error",{parser_post_marker_state:"buffered-data"});
  await tick();
  const overlapError=frames.find(f=>f.diagnostics?.network_stream_id==="overlap-old"
    && f.diagnostics.network_stream_phase==="error");
  assert.equal(overlapError?.diagnostics.network_stream_stale_relative_to_request,true);
  assert.equal(Object.hasOwn(overlapError.diagnostics,"network_stream_parser_post_marker_state"),false);
  assert.ok(frames.some(f=>f?.diagnostics?.network_stream_stale_relative_to_request===true),
    "stale errors may be observed diagnostically but never own request terminal");
}

async function mainWorldSession(kind){
  const posts=[], encoder = new TextEncoder();
  const signal={aborted:kind==="clone"};
  const reader={async read(){const err=new Error("signal is aborted without reason");
      err.name="AbortError";throw err;},releaseLock(){}};
  const response=kind==="outer-observer"
    ? {status:200,headers:{get:()=> "text/event-stream"},
       get ok(){throw new Error("private page info in observer exception");}}
    : {ok:true,status:200,body:{locked:false},bodyUsed:false,
       headers:{get:()=> "text/event-stream"},
       clone(){
         if(kind==="clone") {const e=new Error("body already used");e.name="TypeError";throw e;}
         if(kind==="get-reader")return {body:{getReader(){throw new Error("reader locked")}}};
         return {body:{getReader:()=>reader}};
       }};
  const ctx={TextDecoder,TextEncoder,structuredClone,URL,Date,Math,setTimeout,
    location:{href:"https://chatgpt.com/"},document:{documentElement:{setAttribute(){}}},
    postMessage:m=>posts.push(m),fetch:async()=>response};
  ctx.globalThis=ctx;
  vm.runInNewContext(main,ctx);
  await ctx.fetch("https://chatgpt.com/backend-api/f/conversation",{method:"POST",signal});
  for(let i=0;i<8;i++)await tick();
  const error=posts.find(f=>f.phase==="error");
  assert.ok(error,kind+" must have an explicit diagnostic");
  if(kind==="outer-observer"){
    assert.equal(error.failure_stage,"observer");
    assert.equal(error.error_name,"Error");
    assert.equal(error.error,"network-observer-observer-Error");
    assert.ok(!JSON.stringify(posts).includes("private page info"),
      "page-controlled exception text must never enter observer diagnostics");
  }else{
    assert.equal(error.failure_stage,kind==="get-reader"?"get-reader":kind==="clone"?"clone":"read");
    assert.equal(error.signal_aborted,kind==="clone");
    assert.equal(error.error_name,kind==="clone"?"TypeError":kind==="get-reader"?"Error":"AbortError");
  }
  assert.ok(!posts.some(f=>f.phase==="assistant-complete"));
  assert.ok(!posts.some(f=>f.phase==="done"));
  assert.equal(encoder.encode("ok").length,2);
}

async function markerOrderSession(expected, abortPoint, includeMarker=true, delay=0, bucket=null){
  const posts=[], encoder=new TextEncoder();
  const controller=new AbortController();
  const chunks=[
    {message:{author:{role:"assistant"},content:{parts:["synthetic answer"]}}},
    ...(includeMarker ? [{type:"message_stream_complete"}] : []),
  ];
  let index=0, monotonic=100;
  const reader={async read(){
    if(index===abortPoint) {monotonic+=delay;controller.abort(new Error("private synthetic reason"));}
    if(index<chunks.length) {
      return {done:false,value:encoder.encode("data: "+JSON.stringify(chunks[index++])+"\n\n")};
    }
    const e=new Error("synthetic reader failure"); e.name="AbortError"; throw e;
  },releaseLock(){}};
  const response={ok:true,status:200,body:{},headers:{get:()=>"text/event-stream"},
    clone:()=>({body:{getReader:()=>reader}})};
  const ctx={TextDecoder,TextEncoder,structuredClone,URL,Date,Math,setTimeout,
    performance:{now:()=>monotonic},
    location:{href:"https://chatgpt.com/"},document:{documentElement:{setAttribute(){}}},
    postMessage:m=>posts.push(m),fetch:async()=>response};
  ctx.globalThis=ctx;
  vm.runInNewContext(main,ctx);
  await ctx.fetch("https://chatgpt.com/backend-api/f/conversation",
    {method:"POST",signal:controller.signal});
  for(let i=0;i<4;i++) await tick();
  const error=posts.find(f=>f.phase==="error");
  assert.ok(error);
  assert.equal(error.terminal_marker_abort_order,expected);
  assert.equal(error.marker_to_native_abort_bucket_v1,bucket);
  assert.equal(error.completion_hint,includeMarker);
  assert.equal(error.parser_post_marker_state, includeMarker ? "no-snapshot-or-buffered-data" : "no-marker");
  assert.equal(posts.some(f=>f.phase==="done"),false,"classified errors remain unverified");
  assert.equal(JSON.stringify(error).includes("private synthetic reason"),false);
}

// Drive the actual fetch wrapper and isolated observer together over a real
// Response/clone. Record the page's original bytes independently of parser
// output, so the stream adapter cannot supply its own expected evidence.
async function richTailAcrossResponseClone(mode){
  const token="TAIL-WCT-雪-1163";
  const beginning="| Item | Count |\n| --- | --- |\n| A | 7 |";
  const answer=beginning+"\n\n> "+token+" [Source](https://example.com)";
  const message=text=>({message:{author:{role:"assistant"},content:{parts:[text]}}});
  const enc=new TextEncoder();
  const event=payload=>enc.encode("data: "+JSON.stringify(payload)+"\n\n");
  const head=event(message(beginning));
  const marker=event({type:"message_stream_complete"});
  const tail=event(message(answer));
  const split=tail.indexOf(0xe9)+1; // Split inside the multibyte character.
  assert.ok(split>1);
  const supplied=[], received=[], posts=[], diagnostics=[], handlers=[];
  const active={requestId:"req_synthetic_tail",cancelled:false};
  const isolatedCtx=vm.createContext({
    Date,Number,Map,Math,String,__CHAT2API_REQUEST_CONTENT_V6__:{active},
    chrome:{runtime:{sendMessage:async item=>(diagnostics.push(item.event),{ok:true})}},
    addEventListener:(type,cb)=>{if(type==="message")handlers.push(cb)},
  });
  vm.runInContext(isolated,isolatedCtx);
  const windowProxy=vm.runInContext("globalThis",isolatedCtx);
  let stream;
  const response=new Response(new ReadableStream({start(c){stream=c;}}),{
    headers:{"Content-Type":"text/event-stream"},
  });
  const ctl=new AbortController();
  const ctx={
    TextDecoder,TextEncoder,structuredClone,URL,Date,Math,setTimeout,
    location:{href:"https://chatgpt.com/"},document:{documentElement:{setAttribute(){}}},
    postMessage(frame){
      posts.push(frame);
      handlers[0]({source:windowProxy,data:frame});
    },
    fetch:async()=>response,
  };
  vm.runInNewContext(main,ctx);
  const original=await ctx.fetch("https://chatgpt.com/backend-api/f/conversation",
    {method:"POST",signal:ctl.signal});
  assert.equal(original,response,"observer must preserve the page's original response");
  const page=original.body.getReader();
  const pageDecoder=new TextDecoder();
  async function feed(bytes){
    supplied.push(Buffer.from(bytes));
    stream.enqueue(bytes);
    const part=await page.read();
    assert.equal(part.done,false);
    received.push(pageDecoder.decode(part.value,{stream:true}));
  }
  async function until(check, description){
    for(let i=0;i<100;i++) {if(check()) return;await tick();}
    assert.fail(description);
  }
  await feed(head);
  await feed(marker);
  await until(()=>posts.some(f=>f.phase==="assistant-complete"),"marker parsed");
  const tailSent=mode!=="missing-tail-abort";
  const tailParsed=tailSent&&mode!=="unframed-tail-abort";
  if(tailSent){
    await feed(tail.subarray(0,split));
    // Keep the JSON bytes but omit the event delimiter in the partial frame.
    await feed(tail.subarray(split,tailParsed ? tail.length : tail.length-2));
    await until(()=>posts.some(f=>f.phase==="chunk"&&f.chunks===4),"tail bytes read");
    if(tailParsed){
      assert.ok(posts.some(f=>f.phase==="assistant-snapshot"&&f.text===answer),
        "late tail parsed after split UTF-8");
    }
  }
  const bufferedExtra=mode==="late-tail-plus-buffer-abort";
  if(bufferedExtra){
    await feed(enc.encode('data: {"omitted":"private synthetic piece"'));
    await until(()=>posts.some(f=>f.phase==="chunk"&&f.chunks===5),"extra partial frame read");
  }
  const clean=mode==="late-tail-eof";
  if(clean){
    stream.close();
    assert.equal((await page.read()).done,true);
  } else {
    ctl.abort();
    stream.error(new DOMException("synthetic abort","AbortError"));
    await assert.rejects(page.read(),{name:"AbortError"});
  }
  await until(()=>posts.some(f=>f.phase===(clean?"done":"error")),"observer ended");
  const parsed=posts.filter(f=>f.phase==="assistant-snapshot").at(-1);
  const streamIds=new Set(posts.filter(f=>f.stream_id).map(f=>f.stream_id));
  assert.equal(streamIds.size,1,"all evidence must come from the same stream");
  assert.equal(Buffer.concat(supplied).toString("utf8").includes(token),tailSent);
  assert.equal(received.join("").includes(token),tailSent);
  assert.equal(parsed?.text,tailParsed?answer:beginning);
  assert.equal(active.networkTerminalText,tailParsed?answer:beginning);
  assert.equal(Boolean(active.networkTerminalTransportDoneAt),clean);
  assert.equal(Boolean(active.networkTerminalTransportErrorAt),!clean);
  assert.equal(diagnostics.some(f=>f?.diagnostics?.network_stream_terminal_proof===true),clean);
  if(!clean){
    const expected=bufferedExtra ? "snapshot-and-buffered-data"
      : tailParsed ? "snapshot" : tailSent ? "buffered-data" : "no-snapshot-or-buffered-data";
    const failure=posts.find(f=>f.phase==="error");
    assert.equal(failure?.parser_post_marker_state,expected);
    assert.equal(JSON.stringify(failure).includes(token),false);
    assert.equal(JSON.stringify(failure).includes("private synthetic piece"),false);
    const diag=diagnostics.find(f=>f.diagnostics?.network_stream_phase==="error");
    assert.equal(diag?.diagnostics.network_stream_parser_post_marker_state,expected);
  }
  console.log(mode+": supplied/page/parser="+[tailSent,tailSent,tailParsed].join("/")+
    "; terminal="+clean);
}


await isolatedSession();
for(const mode of ["missing-tail-abort","unframed-tail-abort","late-tail-abort",
  "late-tail-plus-buffer-abort","late-tail-eof"])
  await richTailAcrossResponseClone(mode);
for (const [delay,bucket] of [[0,"lt-50ms"],[49,"lt-50ms"],[50,"50-249ms"],
  [249,"50-249ms"],[250,"250-999ms"],[1000,"1-4s"],[5000,"5s-or-more"]]) {
  await markerOrderSession("marker-observed-before-abort",2,true,delay,bucket);
}
await markerOrderSession("marker-observed-after-abort",1);
await markerOrderSession("no-marker-observed",1,false);
await markerOrderSession("no-native-abort",null);
for(const kind of ["clone","get-reader","read","outer-observer"])await mainWorldSession(kind);
console.log("v228 terminal-at-EOF ordering, stale stream isolation and clone error diagnostics passed");