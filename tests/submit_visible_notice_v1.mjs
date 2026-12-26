import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const content = readFileSync("chrome_extension/content_request_v6.js", "utf8");
const start = content.indexOf("  function upstreamRateLimitFailure(");
const end = content.indexOf("  async function rewriteDriftedDraft(", start);
assert.ok(start >= 0 && end > start);
const notice = (text, {visible=true, conversation=false}={}) => ({
  innerText:text, visible, closest:()=>conversation ? {} : null,
});
function fixture({baseline=[], frames=[], baselineUnavailable=false, confirmed=false}={}) {
  let nodes=baseline, scanningBaseline=true, monotonic=0;
  const checks=[];
  const ctx={
    Date, performance:{now:()=>monotonic+=300}, normalize:value=>String(value||"").trim(),
    visible:node=>node.visible, document:{querySelectorAll:()=>{
      if(scanningBaseline && baselineUnavailable)throw Error("synthetic DOM unavailable");
      return nodes;
    }},
    composerText:()=>"",findComposer:()=>null,isGenerating:()=>false,
    classifySubmissionState:()=>confirmed ? {reason:"request-scoped-sse-accepted"} : null,
    diagnostic:async()=>{},
    waitFor:async(predicate,budget)=>{
      checks.push(budget);
      for(const frame of frames.shift() || [[]]){
        nodes=frame;
        const value=predicate();
        if(value)return value;
      }
      return null;
    },
  };
  vm.runInNewContext(content.slice(start,end)+
    "\nthis.prepare = typeof prepareSubmitVisibleNoticeObservation === 'function' ? prepareSubmitVisibleNoticeObservation : null; this.wait = waitAfterSend; this.settle = settleAfterPromptLeftComposer;",ctx);
  const active={submitStartedAt:1,prompt:"fixture",options:{timeout_seconds:60},
    attachmentCount:0,cancelled:false,dispatchTimingStartedAt:0};
  ctx.prepare?.(active);
  scanningBaseline=false;
  return {active,ctx,checks};
}
async function unconfirmed(f,expected,baselineSeen) {
  assert.equal(await f.ctx.wait(f.active,"click",6000),null);
  await assert.rejects(f.ctx.settle(f.active,1),error=>{
    assert.match(error.message,/duplicate send was suppressed/);
    assert.equal(f.active.composerFailureCode,"composer_send_unconfirmed");
    assert.equal(error.diagnostics?.submit_visible_notice_v1,expected);
    assert.equal(error.diagnostics?.submit_visible_notice_baseline_seen,baselineSeen);
    assert.doesNotMatch(JSON.stringify(error.diagnostics),/private-fixture/);
    return true;
  });
  assert.deepEqual(f.checks,[6000,20000]);
}

await unconfirmed(fixture({
  baseline:[notice("Something went wrong")],
  frames:[[[notice("Something went wrong"),notice("Network error private-fixture",{visible:false}),
    notice("Network error private-fixture",{conversation:true})]], [[]]],
}),"no-new-allowlisted-notice",true);
await unconfirmed(fixture({
  baseline:[],
  frames:[[[notice("Network error private-fixture")],[]],[[]]],
}),"new-network-error-notice",false);
await unconfirmed(fixture({
  baseline:[notice("Something went wrong: old")],
  frames:[[[notice("Something went wrong: changed"),notice("Please try again later")]], [[]]],
}),"new-retry-notice",true);
await unconfirmed(fixture({baselineUnavailable:true,frames:[[[notice("Network error")]], [[]]]}),"not-sampled",undefined);

// A notice is diagnostic only: genuine same-request acceptance still wins,
// and a quota/HTTP failure remains under the original terminal authority.
const accepted=fixture({confirmed:true,frames:[[[notice("Something went wrong")]]]});
assert.equal((await accepted.ctx.wait(accepted.active,"click",6000)).reason,
  "click-request-scoped-sse-accepted");
const rejected=fixture({frames:[[[notice("Network error")]]]});
Object.assign(rejected.active,{networkUpstreamResponseStatus:403,networkUpstreamResponseAt:2,networkUpstreamResponseId:"synthetic"});
await assert.rejects(rejected.ctx.wait(rejected.active,"click",6000),/HTTP 403/);
assert.equal(rejected.active.composerFailureCode,"upstream_http_403");
console.log("post-Send visible notice observations retain proof and fail-closed send policy");
