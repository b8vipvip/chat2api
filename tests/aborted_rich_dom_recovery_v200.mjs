import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";

const source=readFileSync(new URL("../chrome_extension/content_request_v6.js", import.meta.url),"utf8");
const helperStart=source.indexOf("  function replyScopeForFinishAction(candidate, button) {");
const helperEnd=source.indexOf("  // A redesigned reply can render",helperStart);
const start=source.indexOf("  function verifiedRenderedAbortCandidate(active, current) {");
const end=source.indexOf("  function renderedNetworkCorrelatedTurn(active) {",start);
assert.ok(start>0 && end>start,"recovery guard must be in sole request-v6 controller");

function candidate({hasToolbar=true, after=true, baseline=false, aborted=true,
                    newDOM=true, size=1000, promptEcho=false, networkSeen=true}={}){
  const root={contains:x=>x===node||x===action,matches:()=>false,querySelector:()=>null};
  const node={id:"new-response",parentElement:root};
  const action={id:"copy-reply",parentElement:root,getAttribute:()=>""};
  const active={
    networkStreamSeen:networkSeen, submitStartedAt:100, networkObservedAt:101,
    networkTerminalTransportErrorAt:aborted?150:0,
    networkStreamEndedWithoutTerminalAt:aborted?151:0,
    baselineRenderedText:new Map(),baselineFinishActions:new Set(baseline?[action]:[]),
    promptNormalized:"A unique user prompt cannot be copied into an assistant answer.",
  };
  const current={isNew:newDOM, latest:node,
    reason:"verified-rendered-dom-baseline-v191",
    text:promptEcho?active.promptNormalized+" ".repeat(300):"商业执行方案".repeat(Math.ceil(size/6))};
  const ctx={
    responseFinishActions:()=>hasToolbar?[action]:[],
    renderedResponseBoundaryEvidence:()=>({nodes:[node],complete_scope:true,candidate_chars:1000,independent_count:0}),
    turnFollows:(n,a)=>n===node&&a===action&&after,
    normalize:value=>String(value).trim(),
    internalToolPayload:()=>false,
    promptStillPresent:()=>false,
  };
  const guard=runInNewContext(source.slice(helperStart,helperEnd)+source.slice(start,end)+"\nverifiedRenderedAbortCandidate",ctx);
  return guard(active,current);
}
test("TX03 aborted 733KB stream: new 5006-char answer with fresh finished toolbar is recoverable",()=>{
  const result=candidate();
  assert.ok(result,"DOM may recover only with positive UI completion proof");
  assert.equal(result.finishActionCount,1);
});
test("No SSE abort, no new DOM, stale toolbar, or user-copy toolbar cannot finalize",()=>{
  for(const opts of [{aborted:false},{newDOM:false},{hasToolbar:false},
    {baseline:true},{after:false},{size:20},{promptEcho:true},{networkSeen:false}]){
    assert.equal(candidate(opts),null,JSON.stringify(opts));
  }
});
test("Controller never treats paused DOM or generic network bytes as a terminal",()=>{
  assert.match(source,/abortedReplyStableSince\(abortedRenderedCandidateSince, rendered\)/);
  assert.match(source,/shortReplyStabilityPolicy\?\.requiredStableMs\(rendered\) \?\? 8000/);
  assert.match(source,/Date\.now\(\) - active\.networkObservedAt >= 10000/);
  assert.match(source,/response_terminal_source: rendered\.rolelessRichVerified/);
  assert.match(source,/: rendered\.shortTextVerified/);
  assert.match(source,/fresh-roleless-rich-answer-v246/);
  assert.match(source,/verified-aborted-stream-rendered-dom-v200/);
  assert.match(source,/!confirmedTransportTerminal\(active\)/);
  assert.match(source,/response_recovery_finish_actions/);
  assert.match(source,/!isGenerating\(\)/);
  assert.ok(!/type:\\s*["\x27]chat\\.completed["\x27]/.test(
    readFileSync(new URL("../chrome_extension/content_network_stream_recovery_v55.js",import.meta.url),"utf8")
  ),"network observer cannot claim completion");
});

test("aborted capture scope only reports connected, same-stream topology without inspecting content", () => {
  function node(parentElement = null) {
    return {parentElement,isConnected:true,
      contains(other) {
        for (let p = other; p; p = p.parentElement) if (p === this) return true;
        return false;
      },
      get innerText() { throw Error("unexpected raw DOM read"); },
      get href() { throw Error("unexpected URL read"); }};
  }
  const from=source.indexOf("  function abortedCaptureScopeEvidence(");
  assert.ok(from >= 0);
  const {observe, read} = runInNewContext(source.slice(from,end) +
    "\n({observe:abortedCaptureScopeEvidence,read:readAbortedCaptureScopeObservation})");
  const root=node(), coverage=node(root), ancestor=node(coverage), native=node(ancestor);
  const inside=node(native), outside=node(coverage);
  const inspection=observe([inside,outside,ancestor], native, coverage);
  const inspect = v => v == null ? v : JSON.parse(JSON.stringify(v));
  assert.deepEqual(inspect(inspection()), {mode:"native-scope",parts:3,outside:1,ancestors:1});
  assert.deepEqual(inspect(observe([inside,outside],null,coverage)()),
    {mode:"merged-parts",parts:2,outside:0,ancestors:0});
  const rd={requestId:"r",networkStreamResponseId:"s",networkUnverifiedStreamId:"s",
    networkTerminalStreamId:"s",nativeVerifiedReplyScope:coverage};
  const sample={requestId:"r",streamId:"s",requestScope:coverage,inspect:inspection};
  assert.equal(read(rd,sample).outside, 1);
  for (const [k,v] of Object.entries({requestId:"different",networkStreamResponseId:"different",
    networkUnverifiedStreamId:"different",networkTerminalStreamId:"different",
    nativeVerifiedReplyScope:null,cancelled:true})) {
    assert.equal(read({...rd,[k]:v},sample),null,k);
  }
  assert.equal(observe([node(root)],native,coverage),null);
  assert.equal(observe(Array(65).fill(inside),native,coverage),null);
  outside.parentElement=native;
  assert.equal(read(rd,sample),null);
  const next=observe([inside,outside],native,coverage);
  outside.isConnected=false;
  assert.equal(next(),null);
});
