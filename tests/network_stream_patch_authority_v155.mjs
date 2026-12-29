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
