import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

// Execute the actual request-v6 dispatch-stage helpers, not a second copy of
// their logic. Chrome extension diagnostics may wait indefinitely for a
// background runtime response; such a delay must never pause request startup.
const source = fs.readFileSync("chrome_extension/content_request_v6.js", "utf8");
const start = source.indexOf("  function dispatchElapsedMs(");
const end = source.indexOf("  function dispatchEnter(element) {", start);
assert.ok(start >= 0 && end > start, "request-v6 dispatch helpers must exist");

let now = 100;
const diagnosticReports = [];
const sandbox = {
  performance: { now: () => ++now },
  diagnostic: (_active, stage, extra) => {
    diagnosticReports.push({ stage, extra });
    return new Promise(() => {}); // unresolved background diagnostic ACK
  },
};
const dispatchHelpers = vm.runInNewContext(
  source.slice(start, end) + "\n({ runDispatchStage, dispatchElapsedMs });", sandbox,
  { timeout: 2000 },
);
const dispatchStage = dispatchHelpers.runDispatchStage;
const dispatchElapsedMs = dispatchHelpers.dispatchElapsedMs;
// performance.now() is allowed to return exactly zero at document start.
// Zero is a valid monotonic timestamp, not a missing-value sentinel.
assert.equal(dispatchElapsedMs({ dispatchTimingStartedAt: 0 }, 0), 0);
assert.equal(dispatchElapsedMs({ dispatchTimingStartedAt: 0 }, 12.5), 12.5);
assert.equal(dispatchElapsedMs({ dispatchTimingStartedAt: null }, 12.5), null);
const active = { dispatchTimingStartedAt: 90, dispatchStageEvidence: {} };

async function withoutDiagnosticWait(operation) {
  const timeout = new Promise(resolve => setTimeout(() => resolve({ timeout: true }), 200));
  return Promise.race([operation(), timeout]);
}

let promptWrites = 0;
const promptResult = await withoutDiagnosticWait(() =>
  dispatchStage(active, "write_prompt", async () => {
    promptWrites += 1;
    return "prompt-written";
  }),
);
assert.equal(promptResult, "prompt-written", "prompt write cannot wait for diagnostics");
assert.equal(promptWrites, 1);
assert.equal(active.dispatchStageEvidence.write_prompt.status, "completed");

const skipped = await withoutDiagnosticWait(() =>
  dispatchStage(active, "resolve_blocking_interruption", null),
);
assert.equal(skipped, undefined, "optional readiness should not wait for diagnostics");
assert.equal(active.dispatchStageEvidence.resolve_blocking_interruption.status, "skipped");

const failed = await withoutDiagnosticWait(() =>
  dispatchStage(active, "submit_and_confirm", async () => {
    throw new TypeError("send rejected");
  }).then(() => "unexpected-success", error => error.message),
);
assert.equal(failed, "send rejected", "original submission error must propagate");
assert.equal(active.dispatchStageEvidence.submit_and_confirm.status, "failed");
assert.equal(active.dispatchStageEvidence.submit_and_confirm.error_type, "TypeError");

const reportStates = diagnosticReports
  .filter(report => report.stage === "dispatch-stage")
  .map(report => report.extra.request_v6_dispatch_stage_evidence_v1);
assert.ok(reportStates.length >= 5, "started, completed, skipped, failed stages captured");
assert.ok(reportStates.some(x => x.write_prompt?.status === "started"));
assert.ok(reportStates.some(x => x.write_prompt?.status === "completed"));
assert.ok(reportStates.some(x => x.submit_and_confirm?.status === "started"));
assert.ok(reportStates.some(x => x.submit_and_confirm?.status === "failed"));
assert.equal(reportStates.find(x => x.write_prompt?.status === "started").write_prompt.status, "started",
  "prior stage snapshots must not mutate when a later state is recorded");

console.log("R-06 nonblocking browser dispatch diagnostics: pass");

const ownership = fs.readFileSync("chrome_extension/content_draft_ownership_v43.js", "utf8");
const profileStart = ownership.indexOf("  function mutationWaitBudget(");
const profileEnd = ownership.indexOf("  async function markProfileComposerDirty(", profileStart);
const uiStart = ownership.indexOf("  async function acquireUiMutationLease(");
const uiEnd = ownership.indexOf("  function cancelUiMutationLease(", uiStart);
assert.ok(profileStart >= 0 && profileEnd > profileStart && uiStart >= 0 && uiEnd > uiStart);

let clock = 0;
const owner = { requestId: "private-owner", acquiredAt: 0 };
const draftState = { uiMutationLease: owner };
let sequences;
let waitCalls;
const { acquireUiMutationLease } = vm.runInNewContext(
  ownership.slice(profileStart, profileEnd) + ownership.slice(uiStart, uiEnd)
    + "\n({ acquireUiMutationLease });",
  {
    state: draftState, v5: { active: owner }, UI_MUTATION_LEASE_STALE_MS: 30000,
    Date: { now: () => clock }, performance: { now: () => clock },
    delay: async ms => {
      clock += ms;
      if (draftState.uiMutationLease === owner) draftState.uiMutationLease = null;
    },
    setInterval: () => 1, clearInterval: () => {},
    uiMutationLeaseHandle: lease => lease,
    chrome: { runtime: { sendMessage: async message => {
      assert.equal(message.type, "chat2api.composer-profile.acquire");
      waitCalls += 1;
      const [duration, response] = sequences.shift();
      clock += duration;
      if (response instanceof Error) throw response;
      return { unrelated_field: "private-token", ...response };
    } } },
  },
);
const busy = phase => ({
  busy: true, reason: "another_tab_is_writing_composer", blocking_phase: phase,
});
async function composerStage(evidence) {
  return withoutDiagnosticWait(() => dispatchStage(
    active, "wait_for_composer", () => acquireUiMutationLease(
      "private-request", "request-compose-submit", 210000, () => false, evidence,
    ), evidence,
  ));
}

const evidence = {};
waitCalls = 0;
sequences = [
  [89975, busy("writing")],
  [30, busy("awaiting_submit")],
  [10, busy("cleanup")],
  [10, busy("private-phase")],
  [20, { ok: true, token: "private-token" }],
];
const lease = await composerStage(evidence);
assert.equal(lease.profileLease.token, "private-token");
assert.equal(waitCalls, 5);
const completed = active.dispatchStageEvidence.wait_for_composer;
assert.equal(completed.status, "completed");
assert.deepEqual(JSON.parse(JSON.stringify(completed.composer_wait_v1)), {
  same_tab_lease_ms: 25, coordinator_rpc_ms: 90045,
  writer_observed_ms: 250, awaiting_submit_observed_ms: 250,
  cleanup_observed_ms: 250, unspecified_owner_observed_ms: 250,
});
assert.doesNotMatch(JSON.stringify(completed), /private-/);
evidence.same_tab_lease_ms = 0;
assert.equal(completed.composer_wait_v1.same_tab_lease_ms, 25);

clock = 0;
waitCalls = 0;
draftState.uiMutationLease = null;
sequences = [
  [1, { busy: true, reason: "new_window_not_verified" }],
  [305000, new Error("synthetic disconnected runtime")],
];
assert.equal(await composerStage({}).then(() => "unexpected", error => error.message),
  "Worker-wide composer/window coordinator is unavailable");
assert.equal(waitCalls, 2);
const waitFailure = active.dispatchStageEvidence.wait_for_composer;
assert.equal(waitFailure.status, "failed");
assert.deepEqual(JSON.parse(JSON.stringify(waitFailure.composer_wait_v1)), {
  coordinator_rpc_ms: 300000, profile_gate_observed_ms: 50,
});
console.log("R-06 composer wait buckets: >60s completion, capped failed RPC: pass");
