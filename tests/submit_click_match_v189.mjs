import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

// Compile the *real* v6 submitter, with a deterministic fake Lexical editor.
// React clears the editor synchronously in button.click(): diagnostics must
// retain the match that authorized that click, never read an empty draft after.
const source = readFileSync("chrome_extension/content_request_v6.js", "utf8");
const begin = source.indexOf("  async function recoverPageVisibility(active, trigger) {");
const end = source.indexOf("  async function updateCapturedText(active, text, previous) {", begin);
assert.ok(begin >= 0 && end > begin);
const settlingStart = source.indexOf("  async function settleAfterPromptLeftComposer(");
const settlingEnd = source.indexOf("  async function rewriteDriftedDraft(", settlingStart);
assert.ok(settlingStart >= 0 && settlingEnd > settlingStart);
const noticeStart = source.indexOf("  function submitVisibleNoticeKinds() {");
const noticeEnd = source.indexOf("  async function waitAfterSend(", noticeStart);
assert.ok(noticeStart >= 0 && noticeEnd > noticeStart);
const controller = source.slice(noticeStart, noticeEnd) + source.slice(settlingStart, settlingEnd) + source.slice(begin, end);

let text = "exact prompt";
let clickCount = 0;
const traces = [];
const editor = {isConnected:true, textContent:"exact prompt"};
const button = {
  scrollIntoView(){},
  click() { clickCount++; text = ""; editor.textContent = ""; },
};
const composerAuthority={
  composerAuthorityRevision:1,
  resolveComposer:()=>({editor,scope:editor,scanRoot:editor}),
};
const isolationAuthority={
  composerGuardRevision:4,
  inspectSurfaces:()=>({safe_to_dispatch:true,selected_app_controls:0,unresolved_connection_dialogs:0}),
};
const ctx = {
  globalThis:{
    __CHAT2API_LOGIN_DETECTOR_V27__:composerAuthority,
    __CHAT2API_TOOL_ISOLATION_V49__:isolationAuthority,
  }, state:{active:null}, Date, Math, String, Number, Boolean, performance:{now:()=>123},
  document:{visibilityState:"visible",hasFocus:()=>true},
  composerHoldingPrompt:()=>editor, findComposer:()=>editor,
  sendButton:()=>button,
  buttonReady:()=>true,
  assertUiMutationLease:()=>true,
  promptMatchesComposer:(node, active)=>text===active.promptNormalized,
  promptMatchEvidence:(value, active)=>value===active.promptNormalized?"exact":"none",
  promptDriftSummary:()=>({send_prompt_drift_kind:"content_changed"}),
  composerText:()=>text,
  normalize:value=>String(value || "").trim(),
  refreshAssistantBaseline:active=>{active.baselineCount=0;},
  diagnostic:async (_active, stage, details)=>{traces.push({stage, details});},
  waitFor:async predicate=>{
    let result=null;
    for(let i=0;i<3;i+=1) {
      await Promise.resolve();
      result=predicate();
      if(result) return result;
    }
    return result;
  },
  isGenerating:()=>false,
  composerCandidates:()=>[editor],
  rewriteDriftedDraft:async()=>false,
  waitAfterSend:async()=>({reason:"current-user-turn-visible"}),
  delay:async()=>{},
};
vm.runInNewContext(controller + "\nglobalThis.submit = submitAndConfirm; globalThis.recover = recoverPageVisibility;", ctx);
const active = {
  cancelled:false, options:{timeout_seconds:60}, prompt:"exact prompt",
  promptNormalized:"exact prompt", promptComposer:editor,
  requestId:"req_success", attachmentCount:0,
};
await ctx.globalThis.submit(active);
assert.equal(clickCount, 1);
assert.equal(text, "");
const clicked = traces.find(item=>item.stage==="clicked");
assert.ok(clicked);
assert.equal(clicked.details.send_prompt_match, "exact",
  "post-click editor clear must not overwrite pre-click evidence with none");
assert.equal(clicked.details.send_prompt_match_source, "rendered-composer");
assert.equal(clicked.details.submit_page_visibility_state, "visible");
assert.equal(clicked.details.submit_page_has_focus, true);
assert.equal(clicked.details.submit_ready_stable_samples, 2);
assert.equal(traces.filter(item=>item.stage==="confirmed").length, 1);

// A prompt that never matches is not allowed to click merely because Send is
// enabled. This safeguards against accepting arbitrary one-character changes.
text="mutated prompt";editor.textContent=text;traces.length=0;
await assert.rejects(ctx.globalThis.submit({...active,requestId:"req_mismatch"}), /ChatGPT send button did not become ready/);
assert.equal(clickCount, 1);
assert.ok(traces.some(item=>item.stage==="send-readiness-failed"));

// A hidden or blurred Worker page must not click Send, even when the prompt
// matches and the button appears enabled.
text="exact prompt";editor.textContent=text;traces.length=0;
ctx.document.visibilityState="hidden";
ctx.document.hasFocus=()=>false;
await assert.rejects(ctx.globalThis.submit({...active,requestId:"req_hidden"}),
  /Worker ChatGPT page lost foreground before submission/);
assert.equal(clickCount, 1);
assert.ok(traces.some(item=>item.stage==="send-readiness-failed"
  && item.details.send_page_visibility_state==="hidden"));
// Exercise the final authorization barrier, not just the earlier ready probe.
ctx.document.visibilityState="visible";
ctx.document.hasFocus=()=>true;
for(const scenario of ["missing-authority","changed-editor","missing-isolation","selected-app","connection-dialog","unsafe"]){
  text="exact prompt";editor.textContent=text;traces.length=0;
  ctx.globalThis.__CHAT2API_LOGIN_DETECTOR_V27__=scenario==="missing-authority"?undefined:
    scenario==="changed-editor"?{resolveComposer:()=>({editor:{},scanRoot:editor})}:composerAuthority;
  ctx.globalThis.__CHAT2API_TOOL_ISOLATION_V49__=scenario==="missing-isolation"?undefined:
    {inspectSurfaces:()=>({safe_to_dispatch:scenario!=="unsafe",
      selected_app_controls:scenario==="selected-app"?1:0,
      unresolved_connection_dialogs:scenario==="connection-dialog"?1:0})};
  const request={...active,requestId:"req_"+scenario,submitStartedAt:0};
  await assert.rejects(ctx.globalThis.submit(request),error=>error.code==="worker_pre_submit_authority_changed");
  assert.equal(clickCount,1,scenario+" must not click");
  assert.equal(request.submitStartedAt,0,scenario+" must remain unsent");
  assert.equal(text,"exact prompt",scenario+" must preserve draft");
  assert.equal(traces.some(item=>item.stage==="clicked"||item.stage==="confirmed"),false);
}
ctx.globalThis.__CHAT2API_LOGIN_DETECTOR_V27__=composerAuthority;
ctx.globalThis.__CHAT2API_TOOL_ISOLATION_V49__=isolationAuthority;
// Exercise the real draft matcher with the logged length and four inserted
// layout spaces. A missed page event and an unsuccessful early recovery must
// both still permit one guarded recovery at the point of submission.
const matcher = source.slice(source.indexOf("  function editorLayoutWhitespaceEvidence("),
  source.indexOf("  function promptMatchesComposer("));
vm.runInNewContext(matcher,ctx);
ctx.promptMatchesComposer = (_editor, active) => ctx.promptMatchesText(text,active);
const prompt = "a".repeat(57029) + "b".repeat(54568);
const draft = prompt.slice(0,57029) + "    " + prompt.slice(57029);
for (const missedEvent of [true,false]) {
  const request = {...active, submitStartedAt:0, prompt, promptNormalized:prompt,
    visibilityRecoveryTriggers:new Set(), requestId:"req_foreground"};
  ctx.state.active=request;
  ctx.document.visibilityState="hidden";
  ctx.document.hasFocus=()=>true;
  text=draft;editor.textContent=text;traces.length=0;
  let recoveryCalls=0;
  ctx.chrome={runtime:{sendMessage:async message=>{
    assert.equal(message.requestId, request.requestId);
    recoveryCalls++;
    if (!missedEvent && recoveryCalls===1) return {ok:false,reason:"request-tab-visibility-not-restored"};
    ctx.document.visibilityState="visible";
    return {ok:true};
  }}};
  if (!missedEvent) await ctx.globalThis.recover(request,"page-event");
  const before=clickCount;
  await ctx.globalThis.submit(request);
  assert.equal(clickCount,before+1);
  assert.equal(recoveryCalls,missedEvent?1:2);
  const sent=traces.find(item=>item.stage==="clicked").details;
  assert.equal(sent.send_prompt_match,"rich-editor-whitespace");
  assert.equal(sent.submit_ready_stable_samples,2);
}
const refused = {...active, prompt, promptNormalized:prompt, submitStartedAt:0,
  requestId:"req_other_window", visibilityRecoveryTriggers:new Set()};
ctx.state.active=refused;
ctx.document.visibilityState="hidden";
text=draft;editor.textContent=text;
let refusals=0;
ctx.chrome.runtime.sendMessage=async () => {
  refusals++;
  return {ok:false, reason:"worker-window-no-longer-foreground"};
};
const priorClicks=clickCount;
await assert.rejects(ctx.globalThis.submit(refused), /lost foreground before submission/);
assert.equal(refusals,1);
assert.equal(clickCount,priorClicks);
assert.equal(text,draft);
console.log("v6 submitter verifies stable editor/button state and refuses hidden-page sends");


// Production 8112: response evidence arrives after the initial six-second
// wait, during editor rehydration. The first click must remain the only send.
text="exact prompt";editor.textContent=text;traces.length=0;
ctx.document.visibilityState="visible";
ctx.document.hasFocus=()=>true;
ctx.promptMatchesComposer=(_node,request)=>text===request.promptNormalized;
const lateChecks=[];
ctx.waitAfterSend=async(request, prefix, budget)=>{
  assert.ok(request.submitStartedAt>0);
  lateChecks.push([prefix,budget]);
  return prefix==="late" ? {reason:"late-request-scoped-sse-accepted"} : null;
};
ctx.dispatchEnter=()=>{throw Error("unexpected duplicate send");};
const delayed={...active,requestId:"req_8112_delayed",submitStartedAt:0};
const beforeDelayed=clickCount;
await ctx.globalThis.submit(delayed);
assert.equal(clickCount,beforeDelayed+1);
assert.deepEqual(lateChecks,[["click",6000],["late",20000]]);
assert.equal(delayed.submissionConfirmed,true);
assert.equal(traces.filter(item=>item.stage==="clicked").length,1);
assert.equal(traces.filter(item=>item.stage==="confirmed").length,1);
// No accepted evidence: fail once without another click or Enter.
text="exact prompt";editor.textContent=text;
traces.length=0;
const unconfirmedChecks=[];
ctx.waitAfterSend=async(_request,prefix,budget)=>{
  unconfirmedChecks.push([prefix,budget]);
  return null;
};
const beforeUnconfirmed=clickCount;
await assert.rejects(ctx.globalThis.submit({...active,requestId:"req_unconfirmed",submitStartedAt:0,attachmentCount:1}),
  /accepted user turn or response evidence.*duplicate send was suppressed/);
assert.equal(clickCount,beforeUnconfirmed+1);
assert.deepEqual(unconfirmedChecks,[["click",6000],["late",45000]]);
assert.ok(traces.some(item=>item.stage==="post-click-settling"
  && item.details.submission_retry_suppressed===true));
assert.equal(traces.filter(item=>item.stage==="confirmed").length,0);
console.log("v6 post-click settling confirms late evidence or fails without another submit");

// A large text request can receive its first request-bound ACK after the
// old late window. No additional click, rewrite or synthetic Enter is safe.
for (const [timeout, expected, accepted] of [[120,45000,true],[12,12000,false]]) {
  const prompt = "a".repeat(34000);
  editor.textContent=text=prompt;
  const current={...active,prompt,promptNormalized:prompt,submitStartedAt:0,
    requestId:"req_late_large_"+timeout,options:{timeout_seconds:timeout},submissionConfirmed:false};
  const checks=[];
  ctx.waitAfterSend=async(request,prefix,budget)=>{
    checks.push([prefix,budget]);
    return prefix==="late" && budget>=30000 ? {reason:"late-request-scoped-sse-accepted"} : null;
  };
  const count=clickCount;
  if(accepted)await ctx.globalThis.submit(current);
  else {
    await assert.rejects(ctx.globalThis.submit(current),/duplicate send was suppressed/);
    assert.equal(current.composerFailureCode,"composer_send_unconfirmed");
  }
  assert.equal(clickCount,count+1);
  assert.equal(current.submissionConfirmed,accepted);
  assert.deepEqual(checks,[["click",6000],["late",expected]]);
}
