import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const source=readFileSync("chrome_extension/content_native_tool_stream_v63.js","utf8");
const sent=[];
const listeners=new Map();
const context={
  URL,
  chrome:{runtime:{sendMessage:async message=>{sent.push(message);return {ok:true};}}},
  addEventListener:(name,callback)=>listeners.set(name,callback),
};
context.globalThis=context;
context.__CHAT2API_REQUEST_CONTENT_V6__={
  active:{requestId:"req_refs_12345678",cancelled:false}
};
vm.runInNewContext(source,context);
const vmGlobal=vm.runInNewContext("globalThis",context);
const onMessage=listeners.get("message");
assert.equal(typeof onMessage,"function");
const referenceEvents=()=>sent.map(item=>item.event).filter(event=>event?.type==="chat.references");

const firstMetadata={
  citations:[{
    title:"Official source",ref_id:"turn0search0",
    url:"https://docs.example.org/source",start_index:0,end_index:12,
    large_unrelated_payload:"x".repeat(200000)
  },{
    title:"Unsafe HTTP",url:"http://example.org/insecure"
  },{
    title:"Private IP",url:"https://127.0.0.1/private"
  }]
};
onMessage({source:vmGlobal,data:{
  source:"chat2api-native-tool-stream-v63",phase:"final-snapshot",
  message_id:"native-message-1",text:"Read this source.",metadata:firstMetadata
}});
await new Promise(resolve=>setImmediate(resolve));
assert.equal(referenceEvents().length,1,"large unrelated metadata must not suppress a valid citation event");
const firstReferenceEvent=referenceEvents()[0];
assert.deepEqual(JSON.parse(JSON.stringify(firstReferenceEvent.references)),[{
  url:"https://docs.example.org/source",title:"Official source",snippet:"",
  id:"turn0search0",start_index:0,end_index:12
}]);
assert.equal(
  JSON.stringify(context.__CHAT2API_REQUEST_CONTENT_V6__.active.nativeCitationMetadata.references),
  JSON.stringify(firstReferenceEvent.references)
);

onMessage({source:vmGlobal,data:{
  source:"chat2api-native-tool-stream-v63",phase:"final-complete",
  message_id:"native-message-1",text:"Read this source.",
  metadata:{citations:[{
    title:"Second source",citation_id:"turn0search1",
    url:"https://library.example.org/second"
  }]}
}});
await new Promise(resolve=>setImmediate(resolve));
assert.equal(referenceEvents().length,2,"later final metadata should enrich, not replace, earlier sources");
const mergedReferenceEvent=referenceEvents()[1];
assert.equal(mergedReferenceEvent.references.length,2);
assert.deepEqual(JSON.parse(JSON.stringify(mergedReferenceEvent.references)).map(item=>item.id),["turn0search0","turn0search1"]);
assert.equal(context.__CHAT2API_REQUEST_CONTENT_V6__.active.nativeCitationMetadata.references.length,2);

onMessage({source:vmGlobal,data:{
  source:"chat2api-native-tool-stream-v63",phase:"final-complete",
  message_id:"native-message-1",text:"The final complete answer.",
  metadata:{}
}});
await new Promise(resolve=>setImmediate(resolve));
assert.equal(referenceEvents().length,2,"a metadata-free terminal snapshot must not emit an empty citation event");
assert.equal(context.__CHAT2API_REQUEST_CONTENT_V6__.active.nativeCitationText,"The final complete answer.");


const oversizedToolMetadata={
  search_results:[{snippet:"x".repeat(200000)}],
  citations:[{
    title:"Tool result source",
    ref_id:"turnTool0",
    url:"https://tool.example.org/source",
  }],
};
onMessage({source:vmGlobal,data:{
  source:"chat2api-native-tool-stream-v63",
  phase:"tool-result",
  message_id:"native-tool-result-1",
  tool_name:"browser.search",
  call_id:"call-search-1",
  result_id:"result-search-1",
  output:"Found one source.",
  status:"completed",
  metadata:oversizedToolMetadata,
}});
await new Promise(resolve=>setImmediate(resolve));
const toolResultEvent=sent.map(item=>item.event)
  .find(event=>event?.type==="chat.tool.result" && event.result_id==="result-search-1");
assert.ok(toolResultEvent,"native tool result should still be forwarded");
assert.deepEqual(JSON.parse(JSON.stringify(toolResultEvent.references)),[{
  url:"https://tool.example.org/source",
  title:"Tool result source",
  snippet:"",
  id:"turnTool0",
}],"citations after large search payloads must survive metadata truncation");
assert.equal(
  context.__CHAT2API_REQUEST_CONTENT_V6__.active.nativeCitationText,
  "The final complete answer.",
  "tool reference extraction must not overwrite final citation text matching state"
);

const oversizedAnnotationsMetadata={
  search_result_groups:Array.from({length:32},()=>({
    results:Array.from({length:16},()=>({snippet:"x".repeat(420)}))
  })),
  annotations:[{
    type:"url_citation",
    url_citation:{
      url:"https://docs.example.org/large-metadata",
      title:"Late annotation source",
      ref_id:"turnLate0"
    }
  }]
};
assert.ok(JSON.stringify(oversizedAnnotationsMetadata).length>180000,
  "regression metadata must exceed the 180KB projection budget");
onMessage({source:vmGlobal,data:{
  source:"chat2api-native-tool-stream-v63",
  phase:"tool-result",
  message_id:"native-tool-result-large-annotations",
  tool_name:"browser.search",
  call_id:"call-search-large",
  result_id:"result-search-large",
  output:"Large search result payload with one citation.",
  status:"completed",
  metadata:oversizedAnnotationsMetadata,
}});
await new Promise(resolve=>setImmediate(resolve));
const largeMetadataEvent=sent.map(item=>item.event)
  .find(event=>event?.type==="chat.tool.result" && event.result_id==="result-search-large");
assert.ok(largeMetadataEvent,"large tool result must still be forwarded");
assert.equal(largeMetadataEvent.metadata.truncated,true,
  "unrelated metadata remains bounded on the transport");
assert.deepEqual(JSON.parse(JSON.stringify(largeMetadataEvent.references)),[{
  url:"https://docs.example.org/large-metadata",
  title:"Late annotation source",
  snippet:"",
  id:"turnLate0",
}],"late citation annotations must survive metadata larger than 180KB");

console.log("native-tool-stream-bounded-citations-passed");
