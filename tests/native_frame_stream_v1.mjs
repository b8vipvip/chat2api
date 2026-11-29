import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import vm from "node:vm";

const source=await readFile(new URL("../chrome_extension/content_native_content_v1.js",import.meta.url),"utf8");
const start=source.indexOf("  const NATIVE_FRAME_MAX_BYTES=");
const end=source.indexOf("  const IDENTITY_MIMES",start);
assert(start>=0 && end>start,"native frame helper source must exist");
const helper=source.slice(start,end).replace(
  "const NATIVE_FRAME_INTERVAL_MS=250;","const NATIVE_FRAME_INTERVAL_MS=5;",
);
const sent=[];
let firstFrame;
const frameReady=new Promise(resolve=>{firstFrame=resolve;});
const stopped=[];
const track={requestFrame(){},stop(){stopped.push(true);}};
const stream={getVideoTracks:()=>[track],getTracks:()=>[track]};
const originalCanvas={
  isConnected:true,
  captureStream(fps){assert.equal(fps,5);return stream;},
  getContext(){throw new Error("must not read the original WebGL/2D context");},
};
const root={isConnected:true};
const context={
  document:{
    hidden:false,
    createElement(tag){
      if(tag==="video")return {
        muted:false,playsInline:false,autoplay:false,readyState:2,videoWidth:1920,videoHeight:1080,
        srcObject:null,play:async()=>{},pause(){},
        requestVideoFrameCallback(callback){setTimeout(()=>callback(),0);},
      };
      assert.equal(tag,"canvas");
      return {
        width:0,height:0,
        getContext(type){assert.equal(type,"2d");return {drawImage(){}};},
        toBlob(callback,type,quality){
          assert.equal(type,"image/jpeg");
          assert(quality>0 && quality<=1);
          callback(new Blob([new Uint8Array([0xff,0xd8,0xff,0xd9])],{type:"image/jpeg"}));
        },
      };
    },
  },
  chrome:{runtime:{sendMessage:async message=>{
    sent.push(message.event);
    firstFrame();
    return {ok:true};
  }}},
  crypto:{getRandomValues(bytes){bytes.fill(7);return bytes;}},
  setTimeout,clearTimeout,requestAnimationFrame:fn=>setTimeout(fn,0),
  Promise,Map,Uint8Array,Blob,btoa,Math,String,Number,Array,
  addEventListener(){},
};
vm.createContext(context);
const api=vm.runInNewContext("const nativeFrameStreams=new Map();"+helper+
  "\n({startNativeFrameStream,stopNativeFrameStream})",context);
api.startNativeFrameStream({requestId:"req_native_frame_12345"},
  {roots:[root],canvasTargets:[originalCanvas]},7);
await Promise.race([frameReady,new Promise((_,reject)=>setTimeout(()=>reject(new Error("frame timeout")),1500))]);
api.stopNativeFrameStream("req_native_frame_12345");
assert.equal(sent.length,1);
assert.equal(sent[0].type,"chat.native.frame");
assert.equal(sent[0].request_id,"req_native_frame_12345");
assert.equal(sent[0].surface_id,0);
assert.equal(sent[0].sequence,1);
assert.equal(sent[0].revision,7);
assert.equal(sent[0].mime_type,"image/jpeg");
assert.equal(sent[0].width,1920);
assert.equal(sent[0].height,1080);
assert.match(sent[0].frame_id,/^[a-f0-9]{32}$/);
assert.equal(atob(sent[0].data).length,4);
assert.equal(stopped.length,1);
console.log("native-independent-frame-stream-passed");
