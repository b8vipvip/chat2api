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
  true,
  "a confirmed send may release its draft ownership record",
);
assert.equal(
  shouldRemoveRecord(null, false, "", "long planner prompt", "submitted"),
  true,
  "persisted submitted state is not a stale-draft recovery candidate",
);

assert.equal(recoverableRecordStatus("prepared"), true);
assert.equal(recoverableRecordStatus("draft_written"), true);
assert.equal(recoverableRecordStatus("submitted"), false);
assert.equal(recoverableRecordStatus("submission_attempted_unconfirmed"), true);
assert.equal(recoverableRecordStatus("human_touched"), false);
assert.ok(requestSource.includes("active.submissionConfirmed = true;"));
assert.ok(requestSource.includes("await globalThis.__CHAT2API_DRAFT_OWNERSHIP_V44__?.markSubmitted?.(active.requestId);"));
assert.ok(source.includes("stale_draft_retained_for_recovery"));

console.log("Worker draft ownership now requires request-scoped submit confirmation before releasing recovery state");


// A startup monitor or a previous request's async cleanup must not clear a
// live editor, even when the next request contains the exact same prompt.
const guardStart = source.indexOf("  function canClearOwnedDraft(");
const guardEnd = source.indexOf("  async function clearIfStillOwned(", guardStart);
assert.ok(guardStart >= 0 && guardEnd > guardStart);
const guardState = { dispatchingRequestId: "" };
const v5 = { active: null };
const guardContext = {state: guardState, v5, submissionConfirmed};
vm.runInNewContext(source.slice(guardStart, guardEnd) + "\nthis.canClear = canClearOwnedDraft;", guardContext);
const owned = {request_id: "req_old", status: "draft_written"};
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
assert.ok(source.includes('updateRecord(active.requestId, "submission_attempted_unconfirmed")'));
assert.ok(source.includes('if (saved?.status === "submission_attempted_unconfirmed")'));
assert.ok(source.includes("humanComposerInteractionAt"));
assert.ok(source.includes('updateRecord(record.request_id, "human_touched")'));
assert.ok(source.includes("__CHAT2API_DRAFT_OWNERSHIP_V44__"));
assert.ok(requestSource.includes("__CHAT2API_DRAFT_OWNERSHIP_V44__"));
assert.ok(requestSource.includes("submit_attempted: Number(active.submitStartedAt || 0) > 0"));
assert.ok(requestSource.includes("cleanupFailedRequest?.(active)"));
