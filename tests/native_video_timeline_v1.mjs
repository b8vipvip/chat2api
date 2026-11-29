import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source=readFileSync("app/chat_client_v1.js","utf8");
const start=source.indexOf("  function nativeVideoPresentationOrigin(");
const end=source.indexOf("  const nativeVideoSessions",start);
assert.ok(start>=0 && end>start,"native video clock mapper must exist");
const keyframeStart=source.indexOf("  function nativeVideoKeyframeRequestAllowed(");
const keyframeEnd=source.indexOf("  async function requestNativeVideoKeyframe(",keyframeStart);
assert.ok(keyframeStart>=0 && keyframeEnd>keyframeStart,"per-channel keyframe limiter must exist");
const helpers=source.slice(start,end)+source.slice(keyframeStart,keyframeEnd);
const {nativeVideoPresentationOrigin,nativeVideoKeyframeRequestAllowed}=vm.runInNewContext(
  helpers+"\\n({nativeVideoPresentationOrigin,nativeVideoKeyframeRequestAllowed})",
  {Number,Math,Date,Map},
);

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
assert.equal(nativeVideoPresentationOrigin(opened,1000000,1000200,5000,5050),null,
  "wall-clock discontinuities must reject the cross-device estimate");

const session={lastKeyframeRequestAt:new Map()};
assert.equal(nativeVideoKeyframeRequestAllowed(session,0,1000),true);
assert.equal(nativeVideoKeyframeRequestAllowed(session,0,1200),false,
  "one Canvas channel must be rate-limited independently");
assert.equal(nativeVideoKeyframeRequestAllowed(session,1,1200),true,
  "a stalled channel must not block keyframe recovery on another channel");
assert.equal(nativeVideoKeyframeRequestAllowed(session,0,1500),true);
console.log("Native video cross-device clock mapping and per-channel keyframe fairness passed");
