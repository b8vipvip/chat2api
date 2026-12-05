import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source=readFileSync("chrome_extension/content_native_content_v1.js","utf8");
const batchStart=source.indexOf("  function takeNativeVideoBatch(state)");
const batchEnd=source.indexOf("  async function flushNativeVideoBatch(state)",batchStart);
const encodeStart=source.indexOf("  function encodeNativeVideoSourceFrame(state,sourceFrame,now)");
const encodeEnd=source.indexOf("  async function consumeNativeVideoTrack(state,stream)",encodeStart);
assert.ok(batchStart>=0 && batchEnd>batchStart && encodeStart>=0 && encodeEnd>encodeStart);
const code=source.slice(batchStart,batchEnd)+source.slice(encodeStart,encodeEnd);
const hashes=[11,12,12,13,14];
const encoded=[];
const configured=[];
class FakeVideoFrame {
  constructor(canvas,options){this.canvas=canvas;this.timestamp=options.timestamp;this.duration=options.duration;this.closed=false;}
  close(){this.closed=true;}
}
const context=vm.createContext({
  Math,Number,Object,Array,Uint8Array,VideoFrame:FakeVideoFrame,
  nativeVideoFrameSampleHash(){return hashes.shift()??null;},
  stopNativeVideoStream(){},
});
const helpers=vm.runInContext(code+"\n({takeNativeVideoBatch,encodeNativeVideoSourceFrame})",context);
const state={
  stopped:false,failed:false,streamId:"stream",
  pendingBitrate:0,bitrate:400000,encoderConfig:{bitrate:400000,framerate:30},
  currentFps:30,fps:30,
  encoder:{
    encodeQueueSize:0,
    encode(frame,options){encoded.push({timestamp:frame.timestamp,duration:frame.duration,keyFrame:options.keyFrame,frame});state.sequence++;},
    configure(config){configured.push({...config});},
  },
  output:{},outputContext:{clearRect(){},drawImage(){}},
  lastCapture:0,lastKeyframeAt:-Infinity,lastTimestamp:-1,startedAt:100,
  captureTimestampOrigin:null,captureMonotonicOrigin:null,lastSampleHash:null,
  forceKeyframe:true,waitingKeyframe:true,sequence:0,
};
helpers.encodeNativeVideoSourceFrame(state,{timestamp:10000},200);
helpers.encodeNativeVideoSourceFrame(state,{timestamp:43333},234);
helpers.encodeNativeVideoSourceFrame(state,{timestamp:76666},268);
helpers.encodeNativeVideoSourceFrame(state,{timestamp:110000},302);
assert.deepEqual(encoded.map(frame=>frame.timestamp),[100000,133333,200000],
  "Worker monotonic timestamps must preserve source-frame deltas and skip duplicate frames");
assert.equal(encoded[0].keyFrame,true);
assert.equal(encoded[1].keyFrame,false);
assert.ok(encoded[0].duration>0 && encoded[1].duration>0);
assert.ok(encoded.every((frame,index)=>index===0 || frame.timestamp>encoded[index-1].timestamp));

// Capture cadence is bounded by the adaptive FPS, and encoder queue pressure
// lowers the rate without enqueuing more work.
const beforeThrottle=encoded.length;
helpers.encodeNativeVideoSourceFrame(state,{timestamp:120000},312);
assert.equal(encoded.length,beforeThrottle,"frames inside the current FPS interval are skipped");
state.encoder.encodeQueueSize=3;
helpers.encodeNativeVideoSourceFrame(state,{timestamp:143333},336);
assert.equal(encoded.length,beforeThrottle,"a full encoder queue must apply backpressure");
assert.equal(state.currentFps,25);
assert.equal(state.forceKeyframe,true);
state.encoder.encodeQueueSize=0;
state.pendingBitrate=250000;
helpers.encodeNativeVideoSourceFrame(state,{timestamp:166666},380);
assert.equal(state.bitrate,250000);
assert.equal(configured.length,1);
assert.equal(state.forceKeyframe,false,"a reconfigured encoder must resume with a keyframe");

// WebGL context loss pauses frame encoding without destroying the stream;
// context restoration resumes with a fresh keyframe and monotonic PTS.
const beforeContextLoss=encoded.length;
state.contextLost=true;
helpers.encodeNativeVideoSourceFrame(state,{timestamp:200000},500);
assert.equal(encoded.length,beforeContextLoss,
  "a lost WebGL context must not enqueue blank frames");
state.contextLost=false;
state.lastCapture=0;
state.lastSampleHash=null;
state.waitingKeyframe=true;
state.forceKeyframe=true;
helpers.encodeNativeVideoSourceFrame(state,{timestamp:200000},540);
assert.equal(encoded.length,beforeContextLoss+1);
assert.equal(encoded.at(-1).keyFrame,true,
  "restoring WebGL must resume with a keyframe instead of a dependent delta frame");
assert.ok(encoded.at(-1).timestamp>encoded.at(-2).timestamp,
  "WebGL context restoration must preserve monotonic frame timestamps");

// A fatal encode error must stop the stream and close the VideoFrame even
// when WebCodecs throws synchronously from encode().
let stopCalls=0;
const closedFrames=[];
class ThrowingVideoFrame {
  constructor(canvas,options){this.canvas=canvas;this.timestamp=options.timestamp;this.duration=options.duration;this.closed=false;closedFrames.push(this);}
  close(){this.closed=true;}
}
const failingContext=vm.createContext({
  Math,Number,Object,Array,Uint8Array,VideoFrame:ThrowingVideoFrame,
  nativeVideoFrameSampleHash(){return 99;},
  stopNativeVideoStream(){stopCalls++;},
});
const failingHelpers=vm.runInContext(code+"\n({encodeNativeVideoSourceFrame})",failingContext);
const failingState={
  stopped:false,failed:false,streamId:"failing-stream",pendingBitrate:0,bitrate:300000,
  encoderConfig:{bitrate:300000,framerate:30},currentFps:30,fps:30,
  encoder:{encodeQueueSize:0,encode(){throw new Error("encoder-closed");},configure(){}},
  output:{},outputContext:{clearRect(){},drawImage(){}},
  lastCapture:0,lastKeyframeAt:-Infinity,lastTimestamp:-1,startedAt:100,
  captureTimestampOrigin:null,captureMonotonicOrigin:null,lastSampleHash:null,
  forceKeyframe:true,waitingKeyframe:true,pending:[],
};
failingHelpers.encodeNativeVideoSourceFrame(failingState,{timestamp:10000},200);
assert.equal(failingState.failed,true);
assert.equal(stopCalls,1);
assert.equal(closedFrames.length,1);
assert.equal(closedFrames[0].closed,true,"failed VideoFrame must be released in finally");

// Batches are bounded by both frame count and encoded byte size.
const pendingState={pending:Array.from({length:8},(_,i)=>({sequence:i,data:"x".repeat(1000)}))};
const batch=helpers.takeNativeVideoBatch(pendingState);
assert.equal(batch.length,6);
assert.equal(pendingState.pending.length,2);
const invalidState={pending:[{sequence:1,data:"x".repeat(699053)}],waitingKeyframe:false,forceKeyframe:false};
assert.equal(helpers.takeNativeVideoBatch(invalidState).length,0);
assert.equal(invalidState.pending.length,0);
assert.equal(invalidState.waitingKeyframe,true);
assert.equal(invalidState.forceKeyframe,true);

// A restarted Worker creates a new encoder state for the new stream ID.
// Sequence/timestamps start fresh and the first encoded frame is always a keyframe.
const restartState={
  stopped:false,failed:false,streamId:"new-worker-stream",pendingBitrate:0,bitrate:400000,
  encoderConfig:{bitrate:400000,framerate:30},currentFps:30,fps:30,
  encoder:{encodeQueueSize:0,encode(frame,options){encoded.push({timestamp:frame.timestamp,duration:frame.duration,keyFrame:options.keyFrame,streamId:restartState.streamId});restartState.sequence++;},configure(){}},
  output:{},outputContext:{clearRect(){},drawImage(){}},
  lastCapture:0,lastKeyframeAt:-Infinity,lastTimestamp:-1,startedAt:500,
  captureTimestampOrigin:null,captureMonotonicOrigin:null,lastSampleHash:null,
  forceKeyframe:true,waitingKeyframe:true,sequence:0,
};
const beforeRestart=encoded.length;
helpers.encodeNativeVideoSourceFrame(restartState,{timestamp:9000},600);
assert.equal(encoded.length,beforeRestart+1);
assert.equal(encoded.at(-1).streamId,"new-worker-stream");
assert.equal(encoded.at(-1).keyFrame,true);
assert.equal(restartState.sequence,1);
const startFn=source.slice(source.indexOf("  async function startNativeVideoStream("),
  source.indexOf("  async function stopNativeVideoStream(",source.indexOf("  async function startNativeVideoStream(")));
assert.match(startFn,/sequence:0/);
assert.match(startFn,/forceKeyframe:true/);
assert.match(startFn,/waitingKeyframe:true/);

// Exercise the actual WebGL context lifecycle listeners, not only the
// encoder's manually toggled contextLost flag.
{
  const lifecycleStart=source.indexOf("  function bindNativeVideoContextListeners(");
  const lifecycleEnd=source.indexOf("  async function consumeNativeVideoTrack",lifecycleStart);
  assert.ok(lifecycleStart>=0 && lifecycleEnd>lifecycleStart,
    "WebGL context lifecycle helpers must remain independently testable");
  const lifecycle=vm.runInNewContext(
    source.slice(lifecycleStart,lifecycleEnd)+
      "\n({bindNativeVideoContextListeners,removeNativeVideoContextListeners})",
    {},
  );
  const listeners=new Map(),removed=[];
  const sourceCanvas={
    addEventListener(type,handler,options){listeners.set(type,{handler,options});},
    removeEventListener(type,handler,options){
      removed.push({type,handler,options});
      if(listeners.get(type)?.handler===handler)listeners.delete(type);
    },
  };
  const state={
    source:sourceCanvas,contextLost:false,pending:[{sequence:1},{sequence:2}],
    waitingKeyframe:false,forceKeyframe:false,lastSampleHash:"sample-hash",
    lastCapture:250,lastKeyframeAt:500,
  };
  assert.equal(lifecycle.bindNativeVideoContextListeners(state),true);
  assert.equal(listeners.size,2);
  let prevented=false;
  listeners.get("webglcontextlost").handler({preventDefault(){prevented=true;}});
  assert.equal(prevented,true,"the browser must be allowed to restore the lost context");
  assert.equal(state.contextLost,true);
  assert.equal(state.pending.length,0);
  assert.equal(state.waitingKeyframe,true);
  assert.equal(state.forceKeyframe,true);
  assert.equal(state.lastSampleHash,null);
  state.lastCapture=900;
  state.lastKeyframeAt=950;
  listeners.get("webglcontextrestored").handler();
  assert.equal(state.contextLost,false);
  assert.equal(state.lastCapture,0);
  assert.equal(state.lastSampleHash,null);
  assert.equal(state.waitingKeyframe,true);
  assert.equal(state.forceKeyframe,true);
  assert.equal(state.lastKeyframeAt,-Infinity);
  lifecycle.removeNativeVideoContextListeners(state);
  assert.equal(listeners.size,0,"stopped streams must remove both context listeners");
  assert.deepEqual(removed.map(row=>row.type).sort(),[
    "webglcontextlost","webglcontextrestored",
  ]);
  assert.equal(state.webglContextLostHandler,null);
  assert.equal(state.webglContextRestoredHandler,null);
}

// WebGL-backed HTMLCanvasElements use a capture-stream track and processor
// when the browser exposes them; rAF remains the bounded compatibility path.
assert.ok(source.includes('source.addEventListener("webglcontextlost"'),
  "WebGL context loss must be observed for every captured canvas");
assert.ok(source.includes('source.addEventListener("webglcontextrestored"'),
  "WebGL context restoration must resume the existing stream");
assert.ok(source.includes("event?.preventDefault?.()"),
  "the loss handler must permit the browser to restore the WebGL context");
assert.ok(source.includes('removeEventListener("webglcontextlost"') &&
  source.includes('removeEventListener("webglcontextrestored"'),
  "context listeners must be released on stream stop and startup rollback");
assert.ok(source.includes("state.stopped || state.failed || state.contextLost"));
assert.ok(source.includes("source.captureStream(fps)"));
assert.ok(source.includes("new MediaStreamTrackProcessor({track})"));
assert.ok(source.includes("else state.raf=requestAnimationFrame(tick)"));
assert.ok(source.includes("type:\"chat.native.video.heartbeat\""));
assert.ok(source.includes("clearInterval(stream.heartbeatTimer)"));
assert.ok(source.includes("fps<5 || fps>30"),"Worker must accept the adaptive 5fps floor");
assert.ok(source.includes("width>4096 || height>2160"),"Worker must accept 4K canvas dimensions");
assert.ok(source.includes("totalPixels>12*1024*1024"),"Worker must enforce an aggregate 12MP capture budget");
assert.ok(source.includes("chunk.byteLength>512*1024"),"Worker must cap encoded frame size at the server's 512KiB limit");
assert.ok(source.includes("next.data.length>699052"),"base64 frame cap must match the server decoder");
assert.ok(source.includes("encodedBytes+next.data.length>1400*1024"),"Worker batches must stay within the bounded 1.4MiB envelope");
assert.ok(source.includes("Math.max(5,state.currentFps-5)"),"backpressure must not lower FPS below 5");
const trackStart=source.indexOf("async function consumeNativeVideoTrack");
const trackEnd=source.indexOf("async function startNativeVideoStream",trackStart);
assert.ok(trackStart>=0 && trackEnd>trackStart);
assert.equal(source.slice(trackStart,trackEnd).includes('document.visibilityState==="hidden"'),false,
  "a backgrounded Worker tab must keep its live capture stream rather than stopping it");
const tickStart=source.indexOf("const tick=now=>",source.indexOf("nativeVideoStreams.set(streamId,stream)"));
assert.ok(tickStart>=0);
assert.equal(source.slice(tickStart,tickStart+500).includes('document.visibilityState==="hidden"'),false,
  "the rAF compatibility path must not be cancelled solely by background visibility");
console.log("Native WebCodecs encoder cadence, timestamp, deduplication and backpressure tests passed");


// JPEG fallback is independent of VideoEncoder and suppresses exact duplicates,
// but must send the same frame after a keyframe recovery request.
const jpegState={codec:"jpeg",stopped:false,failed:false,currentFps:5,lastCapture:0,
  output:{toDataURL:()=>"data:image/jpeg;base64,abcd"},outputContext:{clearRect(){},drawImage(){}},
  width:320,height:240,startedAt:0,lastTimestamp:-1,sequence:0,pending:[],forceKeyframe:true};
helpers.encodeNativeVideoSourceFrame(jpegState,{},200);
assert.equal(jpegState.pending[0].data,"abcd");
assert.equal(jpegState.pending[0].keyframe,true);
helpers.encodeNativeVideoSourceFrame(jpegState,{},400);
assert.equal(jpegState.sequence,1);
jpegState.forceKeyframe=true;
helpers.encodeNativeVideoSourceFrame(jpegState,{},600);
assert.equal(jpegState.sequence,2);


// If the browser cannot play the captureStream video element, the Worker must
// release that track and resume bounded rAF capture from the verified source canvas.
{
  const start=source.indexOf("  function nativeVideoFrameSource(state,now)");
  const end=source.indexOf("  async function startNativeVideoStream(",start);
  assert.ok(start>=0 && end>start,"the JPEG video-element fallback must have an independent recovery helper");
  const choose=vm.runInNewContext(
    source.slice(start,end)+"\\n nativeVideoFrameSource",
    {},
  );
  const sourceCanvas={kind:"verified-source-canvas"};
  let stopped=0,paused=0;
  const track={stop(){stopped++;}};
  const video={readyState:0,srcObject:{},pause(){paused++;}};
  const state={
    source:sourceCanvas,video,videoStartedAt:100,videoPlayFailed:false,
    captureTrack:track,captureStream:{getTracks:()=>[track]},
  };
  assert.equal(choose(state,1000),null,
    "the Worker should allow the capture video a short startup window");
  state.videoPlayFailed=true;
  assert.equal(choose(state,1001),sourceCanvas,
    "a rejected video.play() must fall back to the original verified Canvas");
  assert.equal(state.video,null);
  assert.equal(state.captureStream,null);
  assert.equal(state.captureTrack,null);
  assert.equal(video.srcObject,null);
  assert.equal(paused,1);
  assert.equal(stopped,1,"the abandoned capture track must be released exactly once");
  assert.equal(choose(state,1100),sourceCanvas,
    "subsequent frames must continue using the Canvas without reopening the failed video");

  let timeoutStopped=0;
  const timeoutState={
    source:sourceCanvas,video:{readyState:0,pause(){},srcObject:{}},
    videoStartedAt:100,videoPlayFailed:false,
    captureStream:{getTracks:()=>[{stop(){timeoutStopped++;}}]},
  };
  assert.equal(choose(timeoutState,1599),null);
  assert.equal(choose(timeoutState,1600),sourceCanvas,
    "a video element that never produces a frame must time out to Canvas capture");
  assert.equal(timeoutStopped,1);
}
