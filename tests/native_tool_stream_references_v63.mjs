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

console.log("native-tool-stream-bounded-citations-passed");
