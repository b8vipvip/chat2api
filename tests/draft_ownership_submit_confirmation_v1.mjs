import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const source = readFileSync("chrome_extension/content_draft_ownership_v43.js", "utf8");
const requestSource = readFileSync("chrome_extension/content_request_v6.js", "utf8");
const start = source.indexOf("  function submissionConfirmed(active) {");
const end = source.indexOf("  async function getRecord(requestId) {", start);
assert.ok(start >= 0 && end > start, "missing draft submission-ownership helpers");

const normalize = value => String(value || "").trim();
const context = {globalThis: {}, normalize};
vm.runInNewContext(
  source.slice(start, end) +
  "\nglobalThis.probe = {submissionConfirmed, shouldRemoveRecord, recoverableRecordStatus};",
  context,
);
const {submissionConfirmed, shouldRemoveRecord, recoverableRecordStatus} = context.globalThis.probe;

const failedBeforeSubmit = {
  submissionConfirmed: false,
  responseStarted: false,
  dispatchStageEvidence: {submit_and_confirm: {status: "failed"}},
};
assert.equal(submissionConfirmed(failedBeforeSubmit), false);
assert.equal(
  shouldRemoveRecord(failedBeforeSubmit, true, "", "long planner prompt", "draft_written"),
  false,
  "an empty editor before submit confirmation must retain the cleanup record",
);
assert.equal(
  shouldRemoveRecord(failedBeforeSubmit, false, "", "long planner prompt", "draft_written"),
  false,
  "an empty editor after an unconfirmed request ends must remain recoverable",
);
assert.equal(
  shouldRemoveRecord(failedBeforeSubmit, false, "human-authored draft", "long planner prompt", "draft_written"),
  true,
  "a different non-empty human draft must release the old request's ownership record",
);
assert.equal(
  shouldRemoveRecord(failedBeforeSubmit, false, "long planner prompt", "long planner prompt", "draft_written"),
  false,
  "an exact owned prompt remains eligible for safe cleanup",
);

const confirmed = {
  submissionConfirmed: true,
  dispatchStageEvidence: {submit_and_confirm: {status: "completed"}},
};
assert.equal(submissionConfirmed(confirmed), true);
assert.equal(
  shouldRemoveRecord(confirmed, true, "", "long planner prompt", "draft_written"),
  false,
  "a confirmed send must retain ownership while the editor is empty",
);
assert.equal(
  shouldRemoveRecord(null, false, "", "long planner prompt", "submitted"),
  false,
  "an empty composer after a confirmed send must retain ownership in case ChatGPT rehydrates the draft",
);
assert.equal(
  shouldRemoveRecord(null, false, "different human draft", "long planner prompt", "submitted"),
  false,
  "submitted ownership remains until terminal settlement; human interaction marks a separate veto",
);

assert.equal(recoverableRecordStatus("prepared"), true);
assert.equal(recoverableRecordStatus("draft_written"), true);
assert.equal(recoverableRecordStatus("submitted"), true,
  "confirmed submitted drafts remain eligible for exact-match stale-draft recovery");
assert.equal(recoverableRecordStatus("submission_attempted_unconfirmed"), true);
assert.equal(recoverableRecordStatus("terminal"), true);
assert.equal(recoverableRecordStatus("human_touched"), false);
assert.ok(requestSource.includes("active.submissionConfirmed = true;"));
assert.ok(requestSource.includes("await globalThis.__CHAT2API_DRAFT_OWNERSHIP_V44__?.markSubmitted?.(active.requestId);"));
assert.ok(source.includes("stale_draft_retained_for_recovery"));
assert.ok(source.includes("request-ended-after-confirmed-submit"));
assert.ok(source.includes("cleanup_after_confirmed_submit"));

const preflightStart = source.indexOf("  async function standbyDraftPreflight(");
const preflightEnd = source.indexOf("  function publishIdleDraftState(", preflightStart);
assert.ok(preflightStart >= 0 && preflightEnd > preflightStart);
const preflightContext = {
  state:{humanComposerInteractionAt:0},
  poolDraftStatus:()=>({
    active_request:false, mutation_pending:false, composer_present:true,
    composer_empty:false, standby_ready:false,
  }),
  composerText:()=>"stale automation prompt",
  composer:()=>({}), clearIdlePoolResidue:async()=>null,
  matchingRecord:async()=>({automation_owned:true,status:"terminal"}),
  clearIfStillOwned:async()=>({cleared:false,reason:"ui-mutation-lease-unavailable"}),
  delay:async()=>{},
};
const preflight = vm.runInNewContext(
  source.slice(preflightStart,preflightEnd)+"\nstandbyDraftPreflight",
  preflightContext,
);
const terminalDraft = await preflight(true);
assert.equal(terminalDraft.safe_to_quarantine,true,
  "only a terminal automation-owned draft may be quarantined");
assert.equal(terminalDraft.draft_record_status,"terminal");
assert.equal(terminalDraft.draft_human_touched,false);
const humanPreflightContext = {
  ...preflightContext,
  matchingRecord:async()=>null,
};
const humanPreflight = vm.runInNewContext(
  source.slice(preflightStart,preflightEnd)+"\nstandbyDraftPreflight",
  humanPreflightContext,
);
const humanDraft = await humanPreflight(true);
assert.equal(humanDraft.safe_to_quarantine,false);
assert.equal(humanDraft.draft_human_touched,true);

console.log("Worker draft ownership now requires request-scoped submit confirmation before releasing recovery state");


// A startup monitor or a previous request's async cleanup must not clear a
// live editor, even when the next request contains the exact same prompt.
const guardStart = source.indexOf("  function canClearOwnedDraft(");
const guardEnd = source.indexOf("  async function clearIfStillOwned(", guardStart);
assert.ok(guardStart >= 0 && guardEnd > guardStart);
const guardState = { dispatchingRequestId: "", humanComposerInteractionAt: 0, tabId: 11, managed: true, managedSource: "bound" };
const v5 = { active: null };
const guardContext = {state: guardState, v5, submissionConfirmed};
vm.runInNewContext(source.slice(guardStart, guardEnd) + "\nthis.canClear = canClearOwnedDraft;", guardContext);
const owned = {request_id: "req_old", status: "draft_written", origin_tab_id: 11};
assert.equal(guardContext.canClear(owned, "startup-restored-owned-draft"), true);
guardState.dispatchingRequestId = "req_new";
assert.equal(guardContext.canClear(owned, "startup-restored-owned-draft"), false);
guardState.dispatchingRequestId = "";
v5.active = {requestId: "req_new"};
assert.equal(guardContext.canClear(owned, "request-failed-before-submit"), false);
v5.active = {requestId: "req_old"};
assert.equal(guardContext.canClear(owned, "startup-restored-owned-draft"), false);
assert.equal(guardContext.canClear(owned, "request-failed-before-submit"), true);
owned.status = "submission_attempted_unconfirmed";
assert.equal(guardContext.canClear(owned, "request-failed-before-submit"), false);
assert.equal(guardContext.canClear(owned, "request-ended-before-submit"), false);
// Even a recovery reason cannot clear a prompt while its request is still active.
assert.equal(guardContext.canClear(owned, "startup-restored-owned-draft"), false);
assert.equal(guardContext.canClear(owned, "preflight-owned-draft"), false);
v5.active = null;
assert.equal(guardContext.canClear(owned, "startup-restored-owned-draft"), true);
assert.equal(guardContext.canClear(owned, "preflight-owned-draft"), true);
guardState.humanComposerInteractionAt = Date.now();
assert.equal(guardContext.canClear(owned, "startup-restored-owned-draft"), false);
guardState.humanComposerInteractionAt = 0;
v5.active = {requestId: "req_old", submitStartedAt: 123};
assert.equal(guardContext.canClear(owned, "request-failed-before-submit"), false);
v5.active.submitStartedAt = 0;
v5.active.submissionConfirmed = true;
assert.equal(guardContext.canClear(owned, "request-failed-before-submit"), false);
v5.active = null;
guardState.tabId = 22;
guardState.managed = true;
guardState.managedSource = "persistent-pool";
const crossTabTerminal = {request_id:"req_terminal",status:"terminal",origin_tab_id:11};
assert.equal(guardContext.canClear(crossTabTerminal,"startup-restored-owned-draft"),true);
crossTabTerminal.status = "submitted";
assert.equal(guardContext.canClear(crossTabTerminal,"startup-restored-owned-draft"),false);
crossTabTerminal.status = "terminal";
guardState.managedSource = "bound";
assert.equal(guardContext.canClear(crossTabTerminal,"startup-restored-owned-draft"),false,
  "a non-pool managed tab cannot clear another tab's terminal prompt");
guardState.managed = false;
assert.equal(guardContext.canClear(crossTabTerminal,"startup-restored-owned-draft"),false);
assert.ok(source.includes("origin_tab_id"));
assert.ok(source.includes("terminalPoolRecovery"));
assert.ok(source.includes('state.managedSource === "persistent-pool"'));
assert.ok(source.includes("chrome.storage.onChanged"));
assert.ok(source.includes("terminalRecoveryObserver"));
assert.ok(source.includes('updateRecord(record.request_id, "terminal")'));
assert.ok(source.includes('updateRecord(requestId, "submission_attempted_unconfirmed")'));
assert.ok(source.includes('if (saved?.status === "submission_attempted_unconfirmed")'));
assert.ok(source.includes("humanComposerInteractionAt"));
assert.ok(source.includes('updateRecord(record.request_id, "human_touched")'));
assert.ok(source.includes("__CHAT2API_DRAFT_OWNERSHIP_V44__"));
assert.ok(requestSource.includes("__CHAT2API_DRAFT_OWNERSHIP_V44__"));
assert.ok(requestSource.includes("submit_attempted: Number(active.submitStartedAt || 0) > 0"));
assert.ok(requestSource.includes("cleanupFailedRequest?.(active)"));


// The managed recovery overlay must bind to the current v44 owner on a fresh
// page load. The legacy v43-only lookup made this overlay silently return early.
const managedRecoverySource = readFileSync("chrome_extension/content_draft_managed_recovery_v55.js", "utf8");
const registeredListeners = [];
const removedListeners = [];
const managedCalls = [];
const composerNode = {
  value: "orphaned automation prompt",
  getBoundingClientRect: () => ({width: 320, height: 40}),
};
const composerForm = {
  getBoundingClientRect: () => ({width: 320, height: 80}),
  querySelector: () => composerNode,
  querySelectorAll: () => [composerNode],
};
const ownerListener = (_message, _sender, sendResponse) => {
  managedCalls.push("owner");
  sendResponse({ok: true, controller: "draft-ownership-v44"});
  return false;
};
const managedListener = (_message, _sender, sendResponse) => {
  managedCalls.push("managed");
  sendResponse({ok: true, controller: "request-hygiene-v42"});
  return false;
};
const managedContext = {
  __CHAT2API_DRAFT_OWNERSHIP_V44__: {
    version: 44,
    listener: ownerListener,
    matchingRecord: async () => null,
  },
  __CHAT2API_REQUEST_HYGIENE_V42__: {listener: managedListener},
  document: {querySelectorAll: () => [composerForm]},
  getComputedStyle: () => ({display: "block", visibility: "visible"}),
  chrome: {runtime: {onMessage: {
    removeListener: listener => removedListeners.push(listener),
    addListener: listener => registeredListeners.push(listener),
  }}},
};
managedContext.globalThis = managedContext;
vm.runInNewContext(managedRecoverySource, managedContext);
const managedOverlay = managedContext.__CHAT2API_DRAFT_MANAGED_RECOVERY_V55__;
assert.equal(typeof managedOverlay?.listener, "function",
  "v55 must install when only the current v44 ownership global exists");
assert.deepEqual(removedListeners, [ownerListener]);
assert.equal(registeredListeners.length, 1);
const managedFallbackResponse = await new Promise(resolve => {
  managedOverlay.listener({type: "chat2api.request.preflight"}, {}, resolve);
});
assert.deepEqual(managedFallbackResponse, {ok: true, controller: "request-hygiene-v42"});
assert.deepEqual(managedCalls, ["managed"]);
assert.equal(managedOverlay.managedFallbacks, 1);

managedContext.__CHAT2API_DRAFT_OWNERSHIP_V44__.matchingRecord = async () => ({request_id: "req_owned"});
const ownedDraftResponse = await new Promise(resolve => {
  managedOverlay.listener({type: "chat2api.request.preflight"}, {}, resolve);
});
assert.deepEqual(ownedDraftResponse, {ok: true, controller: "draft-ownership-v44"});
assert.deepEqual(managedCalls, ["managed", "owner"]);
assert.equal(managedOverlay.persistentFallbacks, 1);


// The composer is a single shared UI resource: write/send and recovery cleanup
// must serialize through one lease, and cancellation must invalidate the holder.
const leaseStart = source.indexOf("  const UI_MUTATION_LEASE_STALE_MS = ");
const leaseEnd = source.indexOf("  function visible(", leaseStart);
assert.ok(leaseStart >= 0 && leaseEnd > leaseStart, "missing shared UI mutation lease helpers");
const leaseState = {uiMutationLease: null};
const leaseV5 = {active: null};
const profileLeaseState = {lease:null,refCount:0,token:"profile-lock-token",renewCount:0};
let heartbeatCallback = null;
const clearedHeartbeats = new Set();
const leaseContext = {
  state: leaseState,
  v5: leaseV5,
  delay: ms => new Promise(resolve => setTimeout(resolve, ms)),
  setInterval: callback => { heartbeatCallback = callback; return 1; },
  clearInterval: id => { clearedHeartbeats.add(id); },
  chrome: {runtime:{sendMessage:async message => {
    if (message.type === "chat2api.composer-profile.acquire") {
      if (!profileLeaseState.lease) {
        profileLeaseState.lease = {requestId:message.requestId,token:profileLeaseState.token};
        profileLeaseState.refCount = 1;
        return {ok:true,token:profileLeaseState.token};
      }
      if (profileLeaseState.lease.requestId === message.requestId) {
        profileLeaseState.refCount += 1;
        return {ok:true,token:profileLeaseState.token,reentrant:true};
      }
      return {ok:false,busy:true,reason:"another_tab_is_writing_composer"};
    }
    if (message.type === "chat2api.composer-profile.renew") {
      const ok = profileLeaseState.lease?.requestId === message.requestId
        && profileLeaseState.lease?.token === message.token;
      if (ok) profileLeaseState.renewCount += 1;
      return ok ? {ok:true} : {ok:false,lost:true};
    }
    if (message.type === "chat2api.composer-profile.release") {
      if (profileLeaseState.lease?.requestId !== message.requestId
          || profileLeaseState.lease?.token !== message.token) return {ok:false};
      profileLeaseState.refCount -= 1;
      if (profileLeaseState.refCount <= 0) profileLeaseState.lease = null;
      return {ok:true};
    }
    return {ok:false,error:"unexpected-message"};
  }}},
};
vm.runInNewContext(
  source.slice(leaseStart, leaseEnd) + String.fromCharCode(10) +
  "this.leaseProbe = {acquireUiMutationLease, cancelUiMutationLease};",
  leaseContext,
);
const {acquireUiMutationLease, cancelUiMutationLease} = leaseContext.leaseProbe;
const firstLease = await acquireUiMutationLease("req_write", "write-submit", 1000);
assert.equal(typeof heartbeatCallback, "function",
  "profile lease starts an independent heartbeat for long native writes/uploads");
const renewBeforeHeartbeat = profileLeaseState.renewCount;
heartbeatCallback();
await new Promise(resolve => setTimeout(resolve, 0));
assert.ok(profileLeaseState.renewCount > renewBeforeHeartbeat,
  "the heartbeat renews the Worker-wide lease even without a UI assertion");
assert.equal(firstLease.assertActive(), true);
assert.equal(cancelUiMutationLease("other_request"), false);
let secondLeaseAcquired = false;
const secondLeasePromise = acquireUiMutationLease("req_cleanup", "draft-cleanup", 1000)
  .then(lease => { secondLeaseAcquired = true; return lease; });
await new Promise(resolve => setTimeout(resolve, 20));
assert.equal(secondLeaseAcquired, false, "cleanup must wait while write/send owns the composer");
assert.equal(cancelUiMutationLease("req_write"), true);
assert.throws(() => firstLease.assertActive(), /cancelled/);
firstLease.release();
const secondLease = await secondLeasePromise;
assert.equal(secondLeaseAcquired, true);
assert.equal(secondLease.assertActive(), true);
leaseV5.active = {requestId: "req_other_active"};
assert.throws(() => secondLease.assertActive(), /another active request/);
leaseV5.active = null;
secondLease.release();
assert.ok(clearedHeartbeats.has(1),
  "releasing the last profile lease stops its renewal heartbeat");
assert.equal(leaseState.uiMutationLease, null);
assert.equal(profileLeaseState.lease, null,
  "the profile-wide lease must release only after the last local/reentrant owner exits");
const deferredLease = await acquireUiMutationLease("req_deferred", "request-compose-submit", 1000);
const deferredProfileLease = deferredLease.profileLease;
deferredLease.release({deferProfileRelease:true});
assert.equal(profileLeaseState.lease?.requestId, "req_deferred",
  "request error handling must keep the profile lock while failed-draft cleanup runs");
await deferredProfileLease.release();
assert.equal(profileLeaseState.lease, null);
assert.ok(source.includes("acquireUiMutationLease(record.request_id"));
assert.ok(source.includes("state.acquireUiMutationLease = acquireUiMutationLease"));
assert.ok(requestSource.includes("acquireUiMutationLease?.("));
assert.ok(requestSource.includes("cancelUiMutationLease?.(message.requestId)"));
assert.ok(requestSource.includes("assertUiMutationLease(active);"));
assert.ok(requestSource.includes("profile_composer_empty_after_submit"));
assert.ok(requestSource.includes("markProfileComposerDirty?.("));
assert.ok(source.includes("confirmed-submit-prompt-restored"));
assert.ok(source.includes('"chat2api.composer-profile.mark-dirty"'));
assert.ok(source.includes('"chat2api.composer-profile.mark-clean"'));
assert.ok(source.includes('await preserveDirty("submission-outcome-unconfirmed")'));
assert.ok(source.includes("await markProfileComposerClean()"));

const cleanupStart = source.indexOf("  async function cleanupFailedRequest(active) {");
const cleanupEnd = source.indexOf("  async function startupRecovery() {", cleanupStart);
assert.ok(cleanupStart >= 0 && cleanupEnd > cleanupStart);
const dirtyCalls = [];
const cleanupContext = {
  composerText: () => "unsent prompt residue",
  submissionConfirmed: () => false,
  getRecord: async () => ({request_id:"req_ambiguous",status:"draft_written"}),
  updateRecord: async () => true,
  markProfileComposerDirty: async (id,reason) => {dirtyCalls.push({id,reason});return true;},
};
const cleanup = vm.runInNewContext(
  source.slice(cleanupStart,cleanupEnd)+String.fromCharCode(10)+"cleanupFailedRequest",
  cleanupContext,
);
const ambiguous = await cleanup({requestId:"req_ambiguous",prompt:"unsent prompt residue",submitStartedAt:123});
assert.equal(ambiguous.reason,"submission-outcome-unconfirmed");
assert.deepEqual(dirtyCalls,[{id:"req_ambiguous",reason:"submission-outcome-unconfirmed"}],
  "an ambiguous submit with non-empty composer persists a profile-wide dirty marker");

const cleanStart = source.indexOf("  async function markProfileComposerClean() {");
const cleanEnd = source.indexOf("  function uiMutationLeaseHandle(", cleanStart);
assert.ok(cleanStart >= 0 && cleanEnd > cleanStart);
let cleanSamples = ["", "", "rehydrated prompt"];
const cleanMessages = [];
const cleanContext = {
  state:{tabId:11},
  composerText:()=>cleanSamples.shift() || "",
  delay:async()=>{},
  chrome:{runtime:{sendMessage:async message=>{cleanMessages.push(message);return {ok:true};}}},
};
const markClean = vm.runInNewContext(
  source.slice(cleanStart,cleanEnd)+String.fromCharCode(10)+"markProfileComposerClean",
  cleanContext,
);
assert.equal(await markClean(),false,
  "a prompt restored during the empty sampling window must keep the profile dirty");
assert.equal(cleanMessages.length,0);
cleanSamples = ["","","","",""];
assert.equal(await markClean(),true,
  "only four stable empty samples may clear the profile-wide dirty marker");
assert.equal(cleanMessages.length,1);
assert.equal(cleanMessages[0].type,"chat2api.composer-profile.mark-clean");

const humanStart = source.indexOf("  function noteHumanComposerInteraction(event) {");
const humanEnd = source.indexOf("  for (const type of", humanStart);
const humanHandler = source.slice(humanStart, humanEnd);
assert.ok(humanHandler.includes("const persistOwnership ="));
assert.ok(humanHandler.includes('updateRecord(record.request_id, "human_touched")'));

console.log("Worker composer write/send/cancel/cleanup now share a tab-local and profile-wide mutation lease");


// Pool ownership authorizes only fingerprinted terminal recovery; unknown
// composer text on an idle pool tab must still use the conservative owner.
managedContext.__CHAT2API_DRAFT_OWNERSHIP_V44__.managedSource = "persistent-pool";
managedContext.__CHAT2API_DRAFT_OWNERSHIP_V44__.matchingRecord = async () => null;
const poolUnknownDraftResponse = await new Promise(resolve => {
  managedOverlay.listener({type:"chat2api.request.preflight"}, {}, resolve);
});
assert.deepEqual(poolUnknownDraftResponse, {ok:true,controller:"draft-ownership-v44"});
assert.deepEqual(managedCalls, ["managed","owner","owner"]);
assert.equal(managedOverlay.persistentFallbacks, 2);

const routingSource = readFileSync("chrome_extension/conversation_routing.js", "utf8");
assert.ok(routingSource.includes("markDraftOwnershipTerminal"));
assert.ok(routingSource.includes('status: "terminal"'));


// Preserve request-scoped submit proof for recovery. It no longer owns
// the global opening decision.
const statusStart=source.indexOf("  function poolDraftStatus(");
const statusEnd=source.indexOf("  async function standbyDraftPreflight(",statusStart);
const live={requestId:"req_long",submissionConfirmed:false};
const poolState={dispatchingRequestId:"",uiMutationLease:null};
let editorText="partial prompt";
const poolCtx={state:poolState,v5:{active:live},composer:()=>({}),composerText:()=>editorText,generating:()=>false};
vm.createContext(poolCtx);
const status=vm.runInContext(source.slice(statusStart,statusEnd)+"\npoolDraftStatus",poolCtx);
assert.equal(status("req_long").safe_to_open,false);
editorText="";
assert.equal(status("req_long").safe_to_open,false);
live.submissionConfirmed=true;poolState.uiMutationLease={};
assert.equal(status("req_long").safe_to_open,false);
poolState.uiMutationLease=null;
assert.equal(status("req_other").safe_to_open,false);
assert.equal(status("req_long").safe_to_open,true);
poolCtx.v5.active=null;editorText="restored prompt";
assert.equal(status().standby_ready,false);
editorText="";
assert.equal(status().standby_ready,true);
assert.equal(shouldRemoveRecord(failedBeforeSubmit,true,"partial or rehydrated draft","long planner prompt","draft_written"),false);


// Test the actual pool barrier, including the admission reservation gap and
// persisted route state after a background service worker restart.
const poolSource=readFileSync("chrome_extension/conversation_persistent_pool_v132.js","utf8");
const barrierStart=poolSource.indexOf("  async function composerOpenBarrier(");
const barrierEnd=poolSource.indexOf("  async function ensureRuntimeCurrent(",barrierStart);
const backgroundPoolState={
  reservations:new Map(),dirtyStandbyTabs:new Set(),uncertainDirtyStandbyTabs:new Set(),
  replenishableDirtyStandbyTabs:new Set(),protectedDirtyStandbyTabs:new Set(),
};
let proof={ok:true,revision:1,safe_to_open:false,submission_confirmed:false,composer_empty:false,mutation_pending:true};
const checks=[];
let writing=true;
let physical=[{id:1,tabs:[{id:101},{id:103}]}];
const barrierContext={state:backgroundPoolState,chrome:{windows:{getAll:async()=>physical}},
  routerReady:async()=>null,
  __CHAT2API_COMPOSER_WINDOW_COORDINATOR_V1__:{snapshot:()=>({prompt_write_active:writing})},
  readDraftStatus:async(tab,id)=>{checks.push([tab,id]);return proof;}};
vm.createContext(barrierContext);
const barrier=vm.runInContext(poolSource.slice(barrierStart,barrierEnd)+"\ncomposerOpenBarrier",barrierContext);
const router={loaded:true,routes:{a:{inflight_request_id:"req_long",tab_id:101}},activeRequests:new Map(),terminalSettlements:new Map()};
assert.equal(await barrier({loaded:false,routes:{},activeRequests:new Map(),terminalSettlements:new Map()}),false,
  "an unhydrated route snapshot must never authorize a new ChatGPT window");
assert.equal(backgroundPoolState.composerOpenBarrierDiagnostic.reason,"router_not_ready");
assert.equal(await barrier(router),false);
assert.equal(backgroundPoolState.composerOpenBarrierDiagnostic.reason,"composer_mutation_in_progress");
assert.equal(checks.length,0,"opening need not probe every composer");
writing=false;
assert.equal(await barrier(router),true,"an active request alone cannot veto opening");
backgroundPoolState.reservations.set("pending",102);
router.terminalSettlements.set("finished",true);
assert.equal(await barrier(router),true,"reservation and terminal bookkeeping do not write prompts");
backgroundPoolState.reservations.clear();
router.terminalSettlements.clear();
backgroundPoolState.dirtyStandbyTabs.add(103);
backgroundPoolState.replenishableDirtyStandbyTabs.add(103);
assert.equal(await barrier(router),true);
assert.equal(backgroundPoolState.composerOpenBarrierDiagnostic.dirty_standby_tabs,1);
backgroundPoolState.dirtyStandbyTabs.clear();
backgroundPoolState.replenishableDirtyStandbyTabs.clear();
proof=null;
assert.equal(await barrier(router),true,"ordinary creation does not wait for submit proof");
router.activeRequests.set("req_long",{tab_id:101});
const restore={allowUnsubmittedRequestId:"req_long",allowTabId:101};
assert.equal(await barrier(router,restore),false,"reset of the actual route still requires live evidence");
proof={ok:true,revision:1,composer_present:true,composer_empty:true,mutation_pending:false,
  submission_confirmed:false,active_request:true,active_request_matches:true};
assert.equal(await barrier(router,restore),true);
assert.deepEqual(checks.at(-1),[101,"req_long"]);
assert.equal(await barrier(router,{...restore,allowTabId:103}),false);
router.activeRequests.clear();

// Unknown and dirty observations revoke only that tab's eligibility.
const publishStart=source.indexOf("  function publishIdleDraftState(");
const publishEnd=source.indexOf("  function scheduleTerminalRecovery(",publishStart);
assert.ok(publishStart>=0 && publishEnd>publishStart);
const published=[];
let observed={composer_present:false,composer_empty:false,standby_ready:false};
const publishContext={state:{lastIdleDraftState:null},poolDraftStatus:()=>observed,
  chrome:{runtime:{sendMessage:async message=>{published.push(message);}}}};
const publish=vm.runInNewContext(source.slice(publishStart,publishEnd)+"\npublishIdleDraftState",publishContext);
publish();
assert.equal(published.length,1);
assert.equal(published[0].dirty,null);
assert.equal(published[0].standby_ready,false);
publish();
assert.equal(published.length,1,"unchanged observation is deduplicated");
observed={composer_present:true,composer_empty:false,standby_ready:false};
publish();
assert.equal(published.at(-1).dirty,true);
observed={composer_present:true,composer_empty:true,standby_ready:false};
publish();
assert.equal(published.at(-1).dirty,false,"generation is not a draft");
assert.equal(published.at(-1).standby_ready,false);
observed={composer_present:true,composer_empty:true,standby_ready:true};
publish();
assert.equal(published.at(-1).standby_ready,true);
const applyStart=poolSource.indexOf("  function applyIdleDraftState(");
const applyEnd=poolSource.indexOf("  chrome.runtime.onMessage.addListener(",applyStart);
assert.ok(applyStart>=0 && applyEnd>applyStart);
Object.assign(backgroundPoolState,{runtimeDocumentEpoch:new Map(),runtimeReadyTabs:new Map([[103,true]]),runtimeRetryAfter:new Map()});
const apply=vm.runInNewContext(poolSource.slice(applyStart,applyEnd)+"\napplyIdleDraftState",{state:backgroundPoolState});
apply(103,published[0]);
assert.equal(backgroundPoolState.runtimeReadyTabs.has(103),false);
assert.equal(backgroundPoolState.dirtyStandbyTabs.has(103),false);
assert.equal(backgroundPoolState.uncertainDirtyStandbyTabs.has(103),true);
const idleRouter={loaded:true,routes:{},activeRequests:new Map(),terminalSettlements:new Map()};
assert.equal(await barrier(idleRouter),true,"an unknown idle editor is local to its tab");
assert.equal(backgroundPoolState.composerOpenBarrierDiagnostic.uncertain_dirty_standby_tabs,1);
apply(103,published[1]);
assert.equal(backgroundPoolState.protectedDirtyStandbyTabs.has(103),true);
assert.equal(backgroundPoolState.dirtyStandbyTabs.has(103),true);
assert.equal(backgroundPoolState.runtimeReadyTabs.has(103),false,
  "unverified composer residue must remain excluded from request admission");
assert.equal(await barrier(idleRouter),true);
assert.equal(backgroundPoolState.composerOpenBarrierDiagnostic.reason,"clear");
apply(103,published[0]);
assert.equal(backgroundPoolState.dirtyStandbyTabs.has(103),true,
  "an unknown observation cannot erase a confirmed dirty-draft classification");
assert.equal(backgroundPoolState.protectedDirtyStandbyTabs.has(103),true);
assert.equal(backgroundPoolState.uncertainDirtyStandbyTabs.has(103),true,
  "unknown state must demote the tab to protected without making it routable");
assert.equal(await barrier(idleRouter),true);
assert.equal(backgroundPoolState.composerOpenBarrierDiagnostic.protected_dirty_standby_tabs,1);
apply(103,published[2]);
assert.equal(await barrier(idleRouter),true,"verified empty composer releases draft protection");
assert.equal(backgroundPoolState.runtimeReadyTabs.has(103),false,"idle report never promotes admission");


// A restored dirty tab must not trigger a blocking sweep of idle composers.
barrierContext.readVerifiedStandbyDraft=async()=>assert.fail("unexpected idle sweep");
physical=[{id:1,tabs:[{id:101},{id:103,status:"complete",url:"https://chatgpt.com/"}]}];
apply(103,published[1]);
assert.equal(await barrier(idleRouter),true);
assert.equal(backgroundPoolState.runtimeReadyTabs.has(103),false);

const pruneStart=routingSource.indexOf("  async function pruneMissingRoutes(");
const pruneEnd=routingSource.indexOf("  state.pruneMissingRoutes=",pruneStart);
let persisted=0;
const orphanState={routes:{missing:{tab_id:201,window_id:2,inflight_request_id:"req_missing",request_scoped:true},
  live:{tab_id:101,window_id:1,inflight_request_id:"req_live",request_scoped:true}},
  activeRequests:new Map(),routeAllocations:new Map(),openings:new Map()};
const pruneCtx={state:orphanState,ensureLoaded:async()=>{},clearCloseTimer:()=>{},
  reportUnexpectedWindowLoss:()=>{},markDraftOwnershipTerminal:async()=>{},
  persist:async()=>{persisted++;}};
vm.createContext(pruneCtx);
const prune=vm.runInContext(routingSource.slice(pruneStart,pruneEnd)+"\npruneMissingRoutes",pruneCtx);
assert.equal(await prune(null),0);
assert.equal(await prune([{id:1}]),0);
assert.equal(await prune(physical),1);
assert.equal(persisted,1);
assert.equal(orphanState.routes.missing,undefined);
assert.equal(orphanState.routes.live.inflight_request_id,"req_live");
router.routes={old:{tab_id:201,inflight_request_id:"req_missing"}};
router.pruneMissingRoutes=async()=>{delete router.routes.old;};
backgroundPoolState.dirtyStandbyTabs.add(999);
assert.equal(await barrier(router),true,"missing historical route and dirty tab must not deadlock bootstrap");
physical=null;
assert.equal(await barrier(router),false,"failed physical inventory must fail closed");

// Restore a complete inventory for the subsequent draft-only barrier cases.
physical=[{id:1,tabs:[{id:101},{id:103}]}];


// Exercise the actual split standby proof. No page timer is needed for the
// background-owned settle interval, but both samples must remain valid.
const draftStart = source.indexOf("  async function standbyDraftPreflight(");
const draftEnd = source.indexOf("  function publishIdleDraftState(",draftStart);
assert.ok(draftStart>=0 && draftEnd>draftStart);
let pageDelayCalls=0;
const cleanStatus={ok:true,revision:1,composer_present:true,composer_empty:true,standby_ready:true};
const standbyContext={state:{humanComposerInteractionAt:0},poolDraftStatus:()=>cleanStatus,composerText:()=>"",
  delay:async()=>{pageDelayCalls++;}};
vm.runInNewContext(source.slice(draftStart,draftEnd)+"\nthis.probe=standbyDraftPreflight;",standbyContext);
assert.equal((await standbyContext.probe(true)).standby_ready,true);
assert.equal(pageDelayCalls,0,"background-owned settle must not wait on hidden page timer");
await standbyContext.probe();
assert.equal(pageDelayCalls,1,"legacy callers retain second page sample");

const splitProofSource=readFileSync("chrome_extension/conversation_persistent_pool_v132.js","utf8");
const proofStart=splitProofSource.indexOf("  async function readVerifiedStandbyDraft(");
const proofEnd=splitProofSource.indexOf("  async function composerOpenBarrier(",proofStart);
assert.ok(proofStart>=0 && proofEnd>proofStart);
async function sampleProof({first=cleanStatus,second=cleanStatus,navigate=false,remove=false}={}){
  const calls=[];
  const state={runtimeDocumentEpoch:new Map()};
  const ctx={state,readDraftStatus:async(...args)=>{calls.push(args);return calls.length===1?first:second;},
    sleep:async(ms)=>{assert.equal(ms,150);if(navigate)state.runtimeDocumentEpoch.set(7,{});if(remove)state.runtimeDocumentEpoch.delete(7);}};
  vm.runInNewContext(splitProofSource.slice(proofStart,proofEnd)+"\nthis.probe=readVerifiedStandbyDraft;",ctx);
  return {result:await ctx.probe(7),calls};
}
const goodProof=await sampleProof();
assert.equal(goodProof.result.standby_ready,true);
assert.equal(goodProof.calls.length,4);
assert.deepEqual(goodProof.calls[0],[7,"",true,true]);
assert.ok(goodProof.calls.slice(1).every(args=>JSON.stringify(args)==JSON.stringify([7])));
assert.equal((await sampleProof({first:null})).calls.length,1);
assert.equal((await sampleProof({second:{...cleanStatus,standby_ready:false}})).result.standby_ready,false);
assert.equal((await sampleProof({second:null})).result,null);
assert.equal((await sampleProof({navigate:true})).result,null);
assert.equal((await sampleProof({remove:true})).result,null);
const laterCalls=[];
const later={state:{runtimeDocumentEpoch:new Map(),idleComposerClears:0},sleep:async()=>{},
  readDraftStatus:async(...args)=>{
    laterCalls.push(args);
    if(laterCalls.length===2)return {...cleanStatus,composer_empty:false,standby_ready:false};
    if(laterCalls.length===3)return {...cleanStatus,draft_cleanup_reason:"idle-pool-residue-cleared"};
    return cleanStatus;
  }};
vm.runInNewContext(splitProofSource.slice(proofStart,proofEnd)+"\nthis.probe=readVerifiedStandbyDraft;",later);
assert.equal((await later.probe(7)).standby_ready,true);
assert.equal(later.state.idleComposerClears,1);
assert.deepEqual(laterCalls.map(args=>args[2]===true),[true,false,true,false,false,false]);
console.log("Background standby proof restarts four stable samples after late restoration and rejects navigation races");


// The complete preflight, not only the split draft sampling, is epoch fenced.
const terminalStart=splitProofSource.indexOf("  async function verifyRuntimeAndDraft(");
const terminalEnd=splitProofSource.indexOf("  async function waitForReady(",terminalStart);
assert.ok(terminalStart>=0 && terminalEnd>terminalStart);
async function epochTerminalCase({phase="runtime",reject=false,remove=false}={}){
  const maps=["runtimeDocumentEpoch","runtimeLoadingSince","runtimeReadyTabs",
    "runtimeFailureByTab","runtimeRetryAfter"];
  const state={runtimeChecks:0,runtimeFailures:0,dirtyStandbyTabs:new Set()};
  for(const key of maps)state[key]=new Map();
  let resume,entered;
  const reached=new Promise(resolve=>{entered=resolve;});
  const pause=()=>new Promise((resolve,rejectPromise)=>{
    resume=()=>reject?rejectPromise(new Error("late failure")):resolve(true);
    entered();
  });
  const context={state,ensureContent:async()=>phase==="runtime"?pause():true,
    readVerifiedStandbyDraft:async()=>{if(phase==="draft")await pause();return cleanStatus;}};
  const verify=vm.runInNewContext(splitProofSource.slice(terminalStart,terminalEnd)+"\nverifyRuntimeAndDraft",context);
  const task=verify(77,false);
  await reached;
  if(remove)state.runtimeDocumentEpoch.delete(77);
  else{
    state.runtimeDocumentEpoch.set(77,{});
    state.runtimeReadyTabs.set(77,true);
    state.runtimeFailureByTab.set(77,{code:"new-document"});
  }
  resume();
  await assert.rejects(task);
  assert.equal(state.runtimeReadyTabs.get(77),remove?undefined:true);
  assert.equal(state.runtimeFailureByTab.get(77)?.code,remove?undefined:"new-document");
  assert.equal(state.runtimeFailures,0,"superseded proof cannot publish competing terminal");
}
await epochTerminalCase();
await epochTerminalCase({reject:true});
await epochTerminalCase({phase:"draft"});
await epochTerminalCase({phase:"draft",remove:true});

// A waiting text request can outlive the former one-minute limit while
// another writer is progressing. Never type if cancelled during acquisition.
{
  let elapsed=0, released=0, cancelled=false, reason="another_tab_is_writing_composer";
  const context={state:{uiMutationLease:null},v5:{active:null},Date:{now:()=>elapsed},
    delay:async ms=>{elapsed+=ms;},setInterval:()=>1,clearInterval:()=>{},
    chrome:{runtime:{sendMessage:async message=>{
      if(message.type.endsWith(".release")){released++;return {ok:true};}
      if(elapsed<70000)return {ok:false,busy:true,reason};
      if(message.requestId==="req_cancelled")cancelled=true;
      return {ok:true,token:"t"};
    }}}};
  const acquire=vm.runInNewContext(source.slice(leaseStart,leaseEnd)+"\nacquireUiMutationLease",context);
  const lease=await acquire("req_queued","request-compose-submit",120000);
  assert.ok(elapsed>=70000);
  lease.release();
  assert.equal(released,1);
  elapsed=0;
  await assert.rejects(acquire("req_short","request-compose-submit",3000),{code:"composer_writer_timeout"});
  assert.equal(elapsed,3000);
  elapsed=0;
  await assert.rejects(acquire("req_cancelled","request-compose-submit",120000,()=>cancelled),/cancelled/);
  assert.equal(released,2);
  assert.equal(context.state.uiMutationLease,null);
  elapsed=0;reason="profile_composer_dirty";
  await assert.rejects(acquire("req_dirty","request-compose-submit",120000),{code:"composer_dirty"});
  assert.equal(elapsed,60000);
}
