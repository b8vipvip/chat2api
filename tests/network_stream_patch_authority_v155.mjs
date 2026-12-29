import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import {TextEncoder,TextDecoder} from "node:util";

const source=fs.readFileSync(new URL("../chrome_extension/network_stream_main_v55.js",import.meta.url),"utf8");
const encoder=new TextEncoder();
const tick=()=>new Promise(resolve=>setTimeout(resolve,0));
const marker="FDEX_CODEX_SMOKE_example_TOOLS";
const valid='<<<CHAT2API_RESPONSES_TOOL_V109>>>\n{"kind":"final","text":"'+marker+'"}\n<<<END_CHAT2API_RESPONSES_TOOL_V109>>>';
const terminalProof=[
  {"p":"/message/status","o":"replace","v":"finished_successfully"},
  {"p":"/message/end_turn","o":"add","v":true},
];

async function collect(events){
  const messages=[];
  const data=events.map(item=>encoder.encode("data: "+JSON.stringify(item)+"\n\n"));
  let index=0;
  const reader={async read(){return index<data.length?{done:false,value:data[index++]}:{done:true}},releaseLock(){}};
  const response={ok:true,status:200,body:{},headers:{get:()=>"text/event-stream"},clone:()=>({body:{getReader:()=>reader}})};
  const ctx={TextDecoder,structuredClone,URL,Date,Math,setTimeout,
    location:{href:"https://chatgpt.com/"},document:{documentElement:{setAttribute(){}}},
    postMessage:m=>messages.push(m),fetch:async()=>response};
  ctx.globalThis=ctx;
  vm.createContext(ctx);
  vm.runInContext(source,ctx);
  await ctx.fetch("https://chatgpt.com/backend-api/f/conversation",{method:"POST"});
  for(let i=0;i<20;i++)await tick();
  return messages;
}

const root={p:"",o:"add",v:{message:{author:{role:"assistant"},content:{parts:[valid+"TRAILING_NOISE"]},status:"in_progress"}}};
const rewrite={p:"/message/content/parts/0",o:"replace",v:valid};
const frames=await collect([root,rewrite,...terminalProof]);
const snapshots=frames.filter(e=>e.phase==="assistant-snapshot");
assert.equal(snapshots.at(-1).text,valid,
  "latest authoritative JSON Patch must replace even a longer prefix-compatible draft");
const completed=frames.filter(e=>e.phase==="assistant-complete");
assert.equal(completed.length,1);
assert.equal(completed[0].text,valid,"terminal SSE text must be the final reconstructed body");
assert.ok(!completed[0].text.includes("TRAILING_NOISE"));

const fragmented=await collect([
  {p:"",o:"add",v:{message:{author:{role:"assistant"},content:{parts:["fragment"]},status:"in_progress"}}},
  {p:"/message/content/parts/0",o:"replace",v:valid},
  {type:"text_delta",delta:"UNTRUSTED_FALLBACK_LONGER_THAN_AUTHENTIC_REPLY".repeat(5)},
  ...terminalProof,
]);
assert.equal(fragmented.filter(x=>x.phase==="assistant-complete")[0]?.text,valid,
  "supplementary deltas cannot supersede assistant JSON Patch ownership");
console.log("Responses SSE parser preserves JSON Patch final text despite rewrite and mixed deltas");


// Direct assistant body's first byte must not disappear when the SAME
// explicit message identity carries the later deltas. This fixture is a
// local reproduction of a prefix-divergent stream, not proof of EOF.
const exactId = "01234567-89ab-cdef-0123-456789abcdef";
const otherId = "abcdef01-2345-6789-abcd-ef0123456789";
const bodyTail = ' 验收记录\n\n| 项目 | 状态 |\n|---|---|\n| 文本 | 正常 |\n\n```python\nprint("ok")\n```';
const direct = {message:{id:exactId,author:{role:"assistant"},content:{parts:["#"]},status:"in_progress"}};
const markerEnd = {type:"message_stream_complete"};
const seeded = await collect([direct,{type:"assistant_delta",message_id:exactId,delta:bodyTail},markerEnd]);
const seedTerm = seeded.find(e=>e.phase==="assistant-complete");
assert.equal(seedTerm?.text,"#"+bodyTail,"same explicit assistant ID preserves initial direct byte");
assert.equal(seedTerm?.parser_snapshot_source,"assistant-identity-delta");
assert.equal(seeded.filter(e=>e.phase==="assistant-complete").length,1);

for (const delta of [
  {type:"assistant_delta",message_id:otherId,delta:bodyTail},
  {type:"assistant_delta",delta:bodyTail},
]) {
  const frames = await collect([direct,delta,markerEnd]);
  const terminal=frames.find(e=>e.phase==="assistant-complete");
  assert.equal(terminal?.text,bodyTail,"unproven or different message identity must not splice direct prefix");
  assert.notEqual(terminal?.parser_snapshot_source,"assistant-identity-delta");
}
const override = await collect([
  direct,{type:"assistant_delta",message_id:exactId,delta:bodyTail},
  {p:"/message/content/parts/0",o:"replace",v:"Authoritative replacement"},
  ...terminalProof
]);
assert.equal(override.find(e=>e.phase==="assistant-complete")?.text,"Authoritative replacement",
  "explicit JSON patch ownership continues to supersede scoped fallback");
console.log("Correlated direct-to-delta prefix reproduction and negative identities passed");

// Content-free provenance on the exact terminal marker: production .484-F
// reported assistant-content-patch, but the actual first operation/seed
// relationship remains unknown. Keep this diagnostic independent of proof.
const unresolvedRoot={p:"/metadata/state",o:"add",v:"init"};
const firstPatch={message_id:exactId,patches:[{p:"/message/content/parts/0",o:"append",v:bodyTail}]};
const shapeFrames=await collect([unresolvedRoot,direct,firstPatch,markerEnd]);
const shapeMarker=shapeFrames.find(e=>e.phase==="assistant-complete");
assert.equal(shapeMarker.parser_snapshot_source,"assistant-content-patch");
assert.equal(shapeMarker.text,bodyTail,"diagnostics must not change existing recovery authority");
assert.deepEqual(JSON.parse(JSON.stringify(shapeMarker.parser_first_content_patch_v1)),{
  op:"append",path_kind:"message-first-part",snapshot_chars_before:1,fallback_chars_before:0,
  direct_seed_present:true,explicit_message_id_match:true,root_role:"unknown"
});
const unrelatedPath="/metadata/SECRET_VALUE/content/parts/7";
const privateFrames=await collect([unresolvedRoot,direct,{message_id:otherId,
  patches:[{p:unrelatedPath,o:"append",v:"private-value"}]},markerEnd]);
const bounded=privateFrames.find(e=>e.phase==="assistant-complete").parser_first_content_patch_v1;
assert.equal(bounded.path_kind,"content-part");
assert.equal(bounded.explicit_message_id_match,false);
assert.ok(!JSON.stringify(bounded).includes("SECRET_VALUE"));
assert.ok(!JSON.stringify(bounded).includes("private-value"));
assert.ok(!JSON.stringify(bounded).includes(otherId));

// The isolated bridge accepts only the bounded knowable diagnostic shape.
const bridge=fs.readFileSync(new URL("../chrome_extension/content_network_stream_recovery_v55.js",import.meta.url),"utf8");
const diagStart=bridge.indexOf("  function sanitizeParserFirstContentPatch(");
const diagEnd=bridge.indexOf("  async function diagnostics(",diagStart);
assert.ok(diagStart>=0&&diagEnd>diagStart);
const sanitize=vm.runInNewContext(bridge.slice(diagStart,diagEnd)+"\nsanitizeParserFirstContentPatch");
const clean=JSON.parse(JSON.stringify(sanitize({...bounded,raw_path:unrelatedPath,raw_message_id:otherId})));
assert.deepEqual(clean,JSON.parse(JSON.stringify(bounded)));
for(const bad of [{...bounded,op:"PRIVATE"},{...bounded,path_kind:unrelatedPath},{...bounded,snapshot_chars_before:32001},
  {...bounded,fallback_chars_before:NaN},{...bounded,explicit_message_id_match:otherId},{...bounded,root_role:"PRIVATE"}]){
  assert.equal(sanitize(bad),null);
}
assert.match(bridge,/currentStream && phase === "terminal-hint"[\s\S]{0,1200}network_stream_first_content_patch_v1/);
console.log("First content patch shape is bounded, content-free and diagnostic only");

// Production .485-G now proves a system patch root, an already rendered
// first byte and first /message/content/parts/0 append with empty fallback.
// A new complete, identity-bearing assistant message envelope may establish
// the new assistant patch root; unbound anonymous or nested cards may not.
const systemRoot={p:"",o:"add",v:{message:{id:"11111111-2222-3333-4444-555555555555",
  author:{role:"system"}, content:{parts:["system-only"]}, status:"finished_successfully"}}};
const appendPart={p:"/message/content/parts/0",o:"append",v:bodyTail};
for(const envelope of [direct,{v:direct}]){
  const frames=await collect([systemRoot,envelope,appendPart,markerEnd]);
  const term=frames.find(e=>e.phase==="assistant-complete");
  assert.equal(term?.text,"#"+bodyTail,"full explicit assistant envelope must displace the earlier system patch root");
  assert.equal(term?.parser_snapshot_source,"json-patch");
  assert.equal(term?.parser_first_content_patch_v1.root_role,"assistant");
  const root=term.parser_first_content_patch_v1.direct_root_candidate_v1;
  assert.deepEqual(JSON.parse(JSON.stringify(root)),{kind:envelope.v?"v-message":"message",
    id_present:true,eligible:true,rebound:true,blocked_by:"none",counter_present:false});
  const sanitized=sanitize({...term.parser_first_content_patch_v1,
    direct_root_candidate_v1:{...root,raw_id:exactId}});
  assert.deepEqual(JSON.parse(JSON.stringify(sanitized.direct_root_candidate_v1)),JSON.parse(JSON.stringify(root)));
  assert.equal(sanitize({...term.parser_first_content_patch_v1,
    direct_root_candidate_v1:{...root,id_present:false}}).direct_root_candidate_v1,undefined);
}
for(const [name,envelope] of [
  ["no-id",{v:{message:{author:{role:"assistant"},content:{parts:["#"]},status:"in_progress"}}}],
  ["wrong-id",{v:direct,message_id:otherId}],
  ["nested-card",{metadata:{v:direct}}],
  ["reasoning-channel",{v:{message:{...direct.message,channel:"analysis"}}}],
  ["tool-recipient",{v:{message:{...direct.message,recipient:"python"}}}],
  ["multi-part",{v:{message:{...direct.message,content:{parts:["#","other"]}}}}],
]){
  const frames=await collect([systemRoot,envelope,appendPart,markerEnd]);
  const term=frames.find(e=>e.phase==="assistant-complete");
  assert.notEqual(term?.parser_snapshot_source,"json-patch",name+" must not rebind the patch document");
  assert.equal(term?.parser_first_content_patch_v1.root_role,"system");
  assert.equal(term?.parser_first_content_patch_v1.direct_root_candidate_v1.rebound,false);
}
const userRoot={p:"",o:"add",v:{message:{...systemRoot.v.message,author:{role:"user"}}}};
const wrongRoot=await collect([userRoot,{v:direct},appendPart,markerEnd]);
assert.notEqual(wrongRoot.find(e=>e.phase==="assistant-complete")?.parser_snapshot_source,"json-patch");
const existingAuthoritative=await collect([root,systemRoot,{v:direct},appendPart,markerEnd]);
assert.equal(existingAuthoritative.find(e=>e.phase==="assistant-complete")?.text,valid+"TRAILING_NOISE",
  "a later system frame and assistant-looking envelope cannot replace already authoritative patch state");
const noEnd=await collect([systemRoot,{v:direct},appendPart]);
assert.equal(noEnd.filter(e=>e.phase==="assistant-complete").length,0,
  "root reconstruction alone cannot manufacture completion");
console.log("Explicit assistant envelope replaces only a non-authoritative system patch root");

// A v-message wrapper may carry a bounded transport counter. It is not an
// assistant identity, but does not invalidate a complete explicit envelope.
const withCounter=await collect([systemRoot,{v:direct,c:0},appendPart,markerEnd]);
const counterTerm=withCounter.find(e=>e.phase==="assistant-complete");
assert.equal(counterTerm?.text,"#"+bodyTail);
assert.equal(counterTerm?.parser_snapshot_source,"json-patch");
const rootProof=counterTerm.parser_first_content_patch_v1.direct_root_candidate_v1;
assert.equal(rootProof.blocked_by,"none");
assert.equal(rootProof.counter_present,true);
for(const [envelope,reason] of [
  [{v:direct,c:"0"},"outer-counter"],
  [{v:direct,c:-1},"outer-counter"],
  [{v:direct,c:1e20},"outer-counter"],
  [{...direct,c:0},"outer-counter"],
  [{v:direct,unrecognized:{secret:"must-not-leak"}},"outer-shape"],
  [{v:{message:{...direct.message,status:"complete"}}},"message-status"],
  [{v:{message:{...direct.message,channel:"analysis"}}},"message-channel"],
  [{v:direct,message_id:otherId},"outer-identity"],
]){
  const frames=await collect([systemRoot,envelope,appendPart,markerEnd]);
  const evidence=frames.find(e=>e.phase==="assistant-complete")?.parser_first_content_patch_v1.direct_root_candidate_v1;
  assert.equal(evidence?.rebound,false);
  assert.equal(evidence?.blocked_by,reason);
  assert.ok(!JSON.stringify(evidence).includes("must-not-leak"));
}
const safeProof=sanitize({...counterTerm.parser_first_content_patch_v1,
  direct_root_candidate_v1:{...rootProof,blocked_by:"SECRET_RAW",counter_present:"private"}});
assert.deepEqual(JSON.parse(JSON.stringify(safeProof.direct_root_candidate_v1)),
  {kind:"v-message",id_present:true,eligible:true,rebound:true});
