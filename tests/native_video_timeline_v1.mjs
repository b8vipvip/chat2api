import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source=readFileSync("app/chat_client_v1.js","utf8");
const channelStart=source.indexOf("  function nativeVideoChannelListValid(");
const channelEnd=source.indexOf("\n  function nativeVideoPresentationOrigin",channelStart);
assert.ok(channelStart>=0 && channelEnd>channelStart,"native video channel validator must exist");
const start=source.indexOf("  function nativeVideoPresentationOrigin(");
const end=source.indexOf("  const nativeVideoSessions",start);
assert.ok(start>=0 && end>start,"native video clock mapper must exist");
const keyframeStart=source.indexOf("  function nativeVideoKeyframeRequestAllowed(");
const keyframeEnd=source.indexOf("  async function requestNativeVideoKeyframe(",keyframeStart);
assert.ok(keyframeStart>=0 && keyframeEnd>keyframeStart,"per-channel keyframe limiter must exist");
const helpers=source.slice(channelStart,channelEnd)+source.slice(start,end)+source.slice(keyframeStart,keyframeEnd);
const {nativeVideoChannelListValid,nativeVideoPresentationOrigin,nativeVideoKeyframeRequestAllowed}=vm.runInNewContext(
  helpers+"\n({nativeVideoChannelListValid,nativeVideoPresentationOrigin,nativeVideoKeyframeRequestAllowed})",
  {Number,Math,Date,Map},
);

assert.equal(nativeVideoChannelListValid([{index:0,width:3840,height:2160}]),true,
  "a single 4K UHD canvas must be accepted");
assert.equal(nativeVideoChannelListValid([{index:0,width:4096,height:2160}]),true,
  "the bounded 4096x2160 surface must be accepted");
assert.equal(nativeVideoChannelListValid([{index:0,width:4096,height:2161}]),false,
  "canvas dimensions above the 4K envelope must be rejected");
assert.equal(nativeVideoChannelListValid([
  {index:0,width:3840,height:2160},{index:1,width:3840,height:2160},
]),false,"multiple 4K surfaces must respect the aggregate 12MP budget");
assert.equal(nativeVideoChannelListValid(Array.from({length:4},(_,index)=>({
  index,width:3072,height:960,
}))),true,"four channels within the aggregate pixel budget remain valid");

const opened={
  server_received_at_ms:1000030,
  server_sent_at_ms:1000080,
  worker_clock:{
    offset_ms:50,
    uncertainty_ms:30,
    worker_wall_start_ms:2000000,
  },
};
const origin=nativeVideoPresentationOrigin(opened,1000000,1000050,5000,5050);
assert.deepEqual(JSON.parse(JSON.stringify(origin)),{
  timestamp:0,wall:1005080,uncertainty_ms:30,
},"Worker monotonic PTS must map to the client monotonic clock with measured offsets");
assert.equal(nativeVideoPresentationOrigin({...opened,worker_clock:{...opened.worker_clock,uncertainty_ms:101}},
  1000000,1000050,5000,5050),null,"uncertain clock estimates must use arrival-time fallback");
assert.equal(nativeVideoPresentationOrigin(opened,1000000,1000200,5000,5200),null,
  "wall-clock discontinuities must reject the cross-device estimate");

const session={lastKeyframeRequestAt:new Map()};
assert.equal(nativeVideoKeyframeRequestAllowed(session,0,1000),true);
assert.equal(nativeVideoKeyframeRequestAllowed(session,0,1200),false,
  "one Canvas channel must be rate-limited independently");
assert.equal(nativeVideoKeyframeRequestAllowed(session,1,1200),true,
  "a stalled channel must not block keyframe recovery on another channel");
assert.equal(nativeVideoKeyframeRequestAllowed(session,0,1500),true);
assert.ok(source.includes("function recoverNativeVideoPreview(session)"),
  "polling must recover a lost Worker stream instead of permanently stopping the preview");
assert.ok(source.includes("response.status===404 || response.status===410"),
  "expired server streams must enter the reconnect path");
assert.ok(source.includes("nativeVideoRecoveryScopeActive(session)"),
  "reconnect must remain scoped to the same user, conversation, revision and visible host");
assert.ok(source.includes("const delay=Math.min(30000,250*Math.pow(2,attempt++))"),
  "reconnect attempts must use exponential backoff capped at 30 seconds");
assert.ok(source.includes('window.addEventListener("pageshow",()=>resumeVisibleNativeVideo())') &&
  source.includes('window.addEventListener("focus",()=>resumeVisibleNativeVideo())'),
  "visible previews must resume after browser page restore or focus");

console.log("Native video 4K limits, cross-device clock mapping, reconnect and keyframe fairness passed");
