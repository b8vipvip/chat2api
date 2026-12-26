import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const source=fs.readFileSync("chrome_extension/content_request_v6.js","utf8");
const policySource=fs.readFileSync("chrome_extension/short_reply_stability_policy_v1.js","utf8");
const helperStart=source.indexOf("  const shortReplyStabilityPolicy =");
const helperEnd=source.indexOf("\n  // #560:",helperStart);
const monitorStart=source.indexOf("\n  async function monitor(active) {",helperEnd);
assert.ok(helperStart>=0&&helperEnd>helperStart&&monitorStart>helperEnd);
let monotonicNow=100;
const context={performance:{now:()=>monotonicNow}};
vm.runInNewContext(policySource,context);
vm.runInNewContext(source.slice(helperStart,helperEnd)+
  "\nthis.threshold=abortedReplyStableThreshold;"+
  "\nthis.stableSince=abortedReplyStableSince;",context);
const threshold=context.threshold;
assert.equal(threshold({shortTextVerified:true}),4500);
assert.equal(threshold({shortTextVerified:true,rolelessRichVerified:true}),8000);
assert.equal(threshold({shortTextVerified:false,rolelessRichVerified:true}),8000);
assert.equal(threshold({}),8000);
assert.equal(threshold(null),8000);
assert.equal(context.stableSince(100,{shortTextVerified:true}),false);
monotonicNow=4600;
assert.equal(context.stableSince(100,{shortTextVerified:true}),true);
monotonicNow=8099;
assert.equal(context.stableSince(100,{shortTextVerified:false}),false);
monotonicNow=8100;
assert.equal(context.stableSince(100,{shortTextVerified:false}),true);

const monitor=source.slice(monitorStart);
assert.ok(monitor.includes("!captureMedia && !fileCreationRequested && !imageCreationRequested"),
  "media-producing requests never use aborted text-only fast completion");
assert.ok(monitor.includes("!generating && !upstreamStillWorking()"),
  "active generation must never complete from a static DOM");
assert.ok(monitor.includes("rendered.finishAction?.isConnected"),
  "same-request finish toolbar must exist");
assert.ok(monitor.includes('&& rolelessAnchorState === "matched"'),
  "rich reply must pass first/last block integrity check");
assert.ok(monitor.includes("response_recovery_rich_tail_complete:"),
  "rich serialization failures need read-only evidence");
assert.ok(monitor.includes("response_recovery_serializer_chars:"),
  "capture length must be measurable without logging user content");
const intentStart=source.indexOf("  function requestedUserText(prompt)");
const intentEnd=source.indexOf("function isLocalImageBuildCommand",intentStart);
assert.ok(intentStart>=0&&intentEnd>intentStart);
const intentContext={};
vm.runInNewContext(source.slice(intentStart,intentEnd)+
  "\nthis.isImageCreationRequest=isImageCreationRequest;",intentContext);
const ordinaryCustomerServicePrompt=[
  "system: 你是淘宝店铺客服助手。",
  "真人客服式会话规则：生成答案后如果买家又发来新消息，旧答案应作废，结合新消息重新生成。看到[图片]、[视频]、[语音]等占位符时，不得假装看懂。",
  "user: [2026-12-05 14:03:12 买家] [图片]"
].join("\n");
assert.equal(intentContext.isImageCreationRequest(ordinaryCustomerServicePrompt),false,
  "a style instruction saying 生成答案 and later mentioning [图片] is not image generation");
assert.equal(intentContext.isImageCreationRequest("请生成一张猫咪的图片，背景为蓝色。"),true,
  "a direct image object after the creation verb remains an image request");
assert.equal(intentContext.isImageCreationRequest("Generate an image of a cat."),true,
  "English direct image-generation intent remains supported");
assert.equal(intentContext.isImageCreationRequest("生成一份交接说明，包含图片链接。"),false,
  "an image mentioned in a later clause is not the direct output object");

const identityStart=source.indexOf("  function verifiedNativeIdentityAbortedShortCandidate");
const identityEnd=source.indexOf("// v246:",identityStart);
assert.ok(identityStart>=0&&identityEnd>identityStart);
const replyText="验证码收到，稍等我这边处理。";
const candidate={isConnected:true,innerText:replyText,textContent:replyText};
const scope={isConnected:true,innerText:replyText,textContent:replyText,
  contains:node=>node===candidate};
const identityHelper={resolveRequest:(_active,node)=>({
  ok:node===candidate,node:scope,candidate_count:node===candidate?1:0
})};
const identityContext={
  normalize:value=>String(value||"").replace(/\s+/g," ").trim().normalize("NFC"),
  shortRolelessSourceOverlap:(answer,observed)=>{
    const text=String(answer||"").replace(/\s+/g," ").trim();
    const source=String(observed||"").replace(/\s+/g," ").trim();
    if(source.length<3||!text)return false;
    if(text.includes(source))return true;
    const width=source.length>=12?8:source.length;
    for(let i=0;i+width<=source.length;i++)if(text.includes(source.slice(i,i+width)))return true;
    return false;
  },
  upstreamStillWorking:()=>false,
  promptStillPresent:()=>false,
  transientText:()=>false,
  internalToolPayload:()=>false,
  visible:()=>true,
  document:{},
  globalThis:{__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__:identityHelper},
};
vm.runInNewContext(source.slice(identityStart,identityEnd)+
  "\nthis.verify=verifiedNativeIdentityAbortedShortCandidate;",identityContext);
const active={
  nativeMessageIdentityBound:true,
  nativeMessageIdentityReason:"verified-native-message-id",
  nativeVerifiedReplyScope:scope,
  networkTerminalText:replyText,
  networkObservedText:replyText,
  networkTerminalStreamId:"stream-1",
  networkStreamResponseId:"stream-1",
  networkUnverifiedStreamId:"stream-1",
  networkTerminalAt:1000,
  networkTerminalTransportErrorAt:1200,
  networkTerminalTransportDoneAt:0,
  networkTerminalEvidenceSource:"sse-protocol-complete",
  networkTerminalTransportErrorReason:"network-observer-read-AbortError",
  networkStreamSeen:true,
  networkStreamResponseStatus:200,
  promptNormalized:"处理当前买家消息",
};
const current={reason:"fresh-roleless-short-answer-v245",isNew:true,
  latest:candidate,text:replyText};
const accepted=identityContext.verify(active,current,false);
assert.ok(accepted,"explicit SSE terminal plus a unique same-request native message ID can recover a short reply");
assert.equal(accepted.streamId,"stream-1");
assert.equal(identityContext.verify(active,current,true),null,
  "an active generation can never be completed from DOM stability alone");
assert.equal(identityContext.verify({...active,nativeMessageIdentityBound:false},current,false),null,
  "without the shared native message identity the abort remains unverified");
assert.equal(identityContext.verify({...active,networkUnverifiedStreamId:"stream-2"},current,false),null,
  "a newer or mismatched stream cannot inherit the old terminal");
assert.equal(identityContext.verify({...active,networkTerminalTransportErrorReason:"network-observer-read-TypeError"},current,false),null,
  "only the observed page-owned AbortError recovery path is eligible");
assert.equal(identityContext.verify({...active,networkTerminalEvidenceSource:"stream-eof"},current,false),null,
  "an EOF label without an explicit terminal source is not accepted");

assert.ok(monitor.includes("verifiedNativeIdentityAbortedShortCandidate(active,current,generating)"));
assert.ok(monitor.includes("native.capture(active,true).then(()=>{finalCaptureSettled=true;})"));
// Evaluate the actual final-capture race expression instead of assuming the
// old single literal delay. Short replies keep the 8s bound; a proven same-
// stream structured candidate can only shorten that delay to its own deadline.
const captureTimeout=monitor.match(/const nativeIdentityAbortFinalCaptureTimeoutMs = (\d+);/);
assert.ok(captureTimeout);
assert.equal(Number(captureTimeout[1]),8000);
const captureDelay=monitor.match(/native\.capture\(active,true\)\.then\(\(\)=>\{finalCaptureSettled=true;\}\),\s*(delay\([\s\S]*?\)),\s*\]\);/);
assert.ok(captureDelay,"the real native capture must still race a bounded delay");
function finalCaptureDelay(structure,settlement,now=1000){
  return vm.runInNewContext(captureDelay[1],{
    delay:value=>value,structure,nativeIdentityAbortSettlement:settlement,
    nativeIdentityAbort:{streamId:"stream-1"},nativeIdentityAbortFinalCaptureTimeoutMs:Number(captureTimeout[1]),
    Date:{now:()=>now},Math,
  });
}
assert.equal(finalCaptureDelay(null,null),8000);
assert.equal(finalCaptureDelay(null,{streamId:"stream-1",deadlineAt:1200}),8000);
assert.equal(finalCaptureDelay({}, {streamId:"stream-1",deadlineAt:3500}),2500);
assert.equal(finalCaptureDelay({}, {streamId:"stream-1",deadlineAt:21000}),8000);
assert.equal(finalCaptureDelay({}, {streamId:"stream-1",deadlineAt:900}),1);
assert.equal(finalCaptureDelay({}, {streamId:"other",deadlineAt:1200}),8000);
assert.ok(monitor.includes("Promise.race(["));
assert.ok(monitor.includes("active.nativeFinalCaptureCommitted!==true"));
assert.ok(monitor.includes("abortedReplyStableSince(nativeIdentityAbortCandidateSince"));
assert.ok(monitor.includes("verified-aborted-sse-native-message-id-v291"));
const failureStart=source.indexOf('error: "ChatGPT network stream ended without a verified assistant completion"');
const failureEnd=source.indexOf("        return;",failureStart);
assert.ok(failureStart>=0 && failureEnd>failureStart);
const failureDiagnostics=source.slice(failureStart,failureEnd);
for(const field of ["network_terminal_evidence_source","network_terminal_stream_matches_response",
  "native_message_identity_bound","native_message_identity_reason","native_final_capture_committed",
  "native_chunk_complete","native_transport_ack_error","network_unverified_elapsed_ms"])
  assert.ok(failureDiagnostics.includes(field), "unverified network failure must preserve " + field);
console.log("Image-intent clause boundary and native-ID aborted-SSE recovery contracts passed");

console.log("Short-only stable gate, monotonic policy and rich recovery evidence passed");
