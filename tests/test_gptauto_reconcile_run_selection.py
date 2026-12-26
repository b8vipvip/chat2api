"""Exercise the actual Reconcile Bash steps with a fake gh API and real jq."""
import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
NEXT_SHA = "b" * 40
WORKFLOW_ID = 42
pytestmark = pytest.mark.skipif(
    not hasattr(os, "memfd_create") or not shutil.which("jq") or not shutil.which("bash"),
    reason="requires Linux anonymous file descriptors, Bash and jq",
)


def run_row(run_id, *, status="queued", conclusion=None, event="push",
            sha=SHA, branch="main", workflow_id=WORKFLOW_ID, attempt=1):
    return {"id": run_id, "workflow_id": workflow_id, "name": "CI",
            "head_sha": sha, "head_branch": branch, "event": event,
            "status": status, "conclusion": conclusion, "run_attempt": attempt,
            "created_at": f"2026-12-26T00:00:{run_id:02}Z"}


def payload(*runs):
    return {"workflow_runs": list(runs)}


FAKE_GH = r'''
gh() {
  case "$*" in
    *"/actions/workflows?per_page=100"*)
      printf '%s\n' '[{"workflows":[{"id":42,"name":"CI","path":".github/workflows/ci.yml","state":"active"}]}]'
      ;;
    *"/actions/workflows/42/runs?"*|*"/actions/runs?"*)
      n="$(cat "$FAKE_COUNT")"
      printf '%s' "$((n + 1))" > "$FAKE_COUNT"
      jq -c --argjson n "$n" '.[([$n, (length - 1)] | min)]' <<<"$FAKE_RUNS"
      ;;
    *"/commits/main"*)
      printf '%s\n' "$FAKE_MAIN"
      ;;
    "variable get GPTAUTO_POST_MERGE_WORKFLOW"*)
      return 1
      ;;
    "workflow view "*)
      printf 'on:\n  workflow_dispatch:\n'
      ;;
    "workflow run "*)
      printf 'FAKE_DISPATCH %s\n' "$*"
      ;;
    *) echo "Unexpected fake gh invocation: $*" >&2; return 2 ;;
  esac
}
sleep() { SECONDS=$((SECONDS + $1)); }
'''


def execute_step(step, sequence, *, main=SHA, run_id=None):
    source = (ROOT / ".github" / "workflows" / "gptauto-reconcile.yml").read_text(encoding="utf-8")
    block = source.split("- name: " + step, 1)[1].split("\n      - name: ", 1)[0]
    script = textwrap.dedent(block.split("run: |\n", 1)[1])
    # Anonymous files keep the test independent of /tmp and prevent hard-coded
    # workflow paths from affecting another running test.
    count = os.memfd_create("reconcile-gh-index")
    required = os.memfd_create("reconcile-required")
    product = os.memfd_create("reconcile-product")
    try:
        os.write(count, b"0")
        os.write(required, b"CI\n")
        script = script.replace("/tmp/gptauto-required-workflows.txt", f"/dev/fd/{required}")
        script = script.replace("/tmp/gptauto-product-workflow.yml", f"/dev/fd/{product}")
        if run_id is not None:
            script = script.replace("${{ steps.validation-plan.outputs.validation-run-id }}", str(run_id))
            script = script.replace("${{ steps.validation-plan.outputs.workflow-id }}", str(WORKFLOW_ID))
        env = {**os.environ, "FAKE_COUNT": f"/dev/fd/{count}",
               "FAKE_RUNS": json.dumps(sequence), "FAKE_MAIN": main,
               "GITHUB_OUTPUT": "/dev/stdout", "REPOSITORY": "b8vipvip/chat2api",
               "MERGE_SHA": SHA, "DEFAULT_BRANCH": "main",
               "RELEASE_REQUIRED": "false", "TASK_ID": "test-task"}
        return subprocess.run(["bash", "-c", FAKE_GH + "\n" + script],
                              pass_fds=(count, required, product), env=env,
                              text=True, capture_output=True, timeout=15)
    finally:
        os.close(count)
        os.close(required)
        os.close(product)


def plan(sequence, *, main=SHA):
    return execute_step("Resolve and dispatch canonical post-merge validation gate",
                        sequence, main=main)


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting", "requested", "pending"])
def test_reconcile_binds_existing_pending_push_without_dispatch(status):
    result = plan([payload(run_row(1, status=status))], main=NEXT_SHA)
    assert result.returncode == 0, result.stderr
    assert "validation-run-id=1" in result.stdout
    assert "FAKE_DISPATCH" not in result.stdout


def test_pending_current_tip_never_causes_duplicate_dispatch():
    active = run_row(1, status="in_progress")
    would_be_duplicate = run_row(2, event="workflow_dispatch")
    result = plan([payload(active), payload(active, would_be_duplicate)])
    assert result.returncode == 0, result.stderr
    assert "validation-run-id=1" in result.stdout
    assert "FAKE_DISPATCH" not in result.stdout


def test_failed_latest_with_older_active_does_not_dispatch_another():
    older = run_row(1, status="in_progress")
    latest = run_row(2, status="completed", conclusion="failure")
    result = plan([payload(older, latest)])
    assert result.returncode != 0
    assert "FAKE_DISPATCH" not in result.stdout
    assert "validation-run-id=" not in result.stdout


def test_reconcile_prefers_latest_active_dispatch_over_older_success():
    older = run_row(1, status="completed", conclusion="success")
    latest = run_row(2, event="workflow_dispatch", status="in_progress")
    result = plan([payload(older, latest)])
    assert result.returncode == 0, result.stderr
    assert "validation-run-id=2" in result.stdout
    assert "FAKE_DISPATCH" not in result.stdout


def test_reconcile_reuses_latest_exact_success_after_main_advances():
    result = plan([payload(run_row(1, status="completed", conclusion="success"))], main=NEXT_SHA)
    assert result.returncode == 0, result.stderr
    assert "validation-run-id=1" in result.stdout
    assert "FAKE_DISPATCH" not in result.stdout


def test_latest_failed_generation_only_retries_exact_main_tip():
    older = run_row(1, status="completed", conclusion="success")
    failed = run_row(2, status="completed", conclusion="failure")
    retry = run_row(3, event="workflow_dispatch")
    result = plan([payload(older, failed), payload(older, failed), payload(older, failed, retry)])
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("FAKE_DISPATCH") == 1
    assert "validation-run-id=3" in result.stdout

    advanced = plan([payload(older, failed)], main=NEXT_SHA)
    assert advanced.returncode != 0
    assert "FAKE_DISPATCH" not in advanced.stdout
    assert "validation-run-id=" not in advanced.stdout


def test_reconcile_ignores_pr_wrong_branch_wrong_sha_and_wrong_workflow():
    unrelated = [
        run_row(1, event="pull_request", status="completed", conclusion="success"),
        run_row(2, branch="feature", status="completed", conclusion="success"),
        run_row(3, sha=NEXT_SHA, status="completed", conclusion="success"),
        run_row(4, workflow_id=77, status="completed", conclusion="success"),
    ]
    correct = run_row(5, event="workflow_dispatch")
    result = plan([payload(*unrelated)] * 4 + [payload(*unrelated, correct)])
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("FAKE_DISPATCH") == 1
    assert "validation-run-id=5" in result.stdout


def test_reconcile_detects_late_push_registration_before_dispatch():
    pending = run_row(1)
    for sequence in ([payload(), payload(pending)],
                     [payload()] * 3 + [payload(pending)]):
        result = plan(sequence)
        assert result.returncode == 0, result.stderr
        assert "validation-run-id=1" in result.stdout
        assert "FAKE_DISPATCH" not in result.stdout


@pytest.mark.parametrize("invalid", [
    {"message": "invalid response"},
    payload(run_row(1, status="new-unknown-status")),
    payload(run_row(1, status="completed", conclusion=None)),
    payload(run_row(1, status="completed", conclusion="unrecognized")),
])
def test_invalid_or_unknown_run_state_never_dispatches(invalid):
    result = plan([invalid])
    assert result.returncode != 0
    assert "FAKE_DISPATCH" not in result.stdout
    assert "validation-run-id=" not in result.stdout


def test_wait_step_only_accepts_bound_exact_canonical_run():
    latest = run_row(2, status="completed", conclusion="success")
    other = run_row(3, status="completed", conclusion="success")
    valid = execute_step("Wait for terminal post-merge validation gates",
                         [payload(latest, other)], run_id=2)
    assert valid.returncode == 0, valid.stderr
    assert "main-ci-run-id=2" in valid.stdout

    wrong = {**latest, "event": "pull_request"}
    invalid = execute_step("Wait for terminal post-merge validation gates",
                           [payload(wrong, other)], run_id=2)
    assert invalid.returncode != 0
    assert "main-ci-run-id=" not in invalid.stdout

    failure = {**latest, "conclusion": "failure"}
    failed = execute_step("Wait for terminal post-merge validation gates",
                          [payload(failure, other)], run_id=2)
    assert failed.returncode != 0
    assert "finished with failure" in failed.stdout
    assert "main-ci-run-id=" not in failed.stdout
