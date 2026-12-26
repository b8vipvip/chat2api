"""Run the real Reconcile release-proof Bash with synthetic GitHub responses."""
import copy
import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
pytestmark = pytest.mark.skipif(
    not hasattr(os, "memfd_create") or not shutil.which("jq") or not shutil.which("bash"),
    reason="requires Linux anonymous file descriptors, Bash and jq",
)


def run_row(run, *, status="completed", conclusion="success", attempt=1, **extra):
    return {"id": run, "workflow_id": 42, "name": "Release", "head_sha": SHA,
            "head_branch": "main", "event": "workflow_run", "run_attempt": attempt,
            "status": status, "conclusion": conclusion,
            "created_at": f"2026-12-26T00:00:{run:02}Z", **extra}


def pending_job(run=2, attempt=1):
    successes = ["Set up job", "Resolve candidate source commit", "Verify both post-merge validations",
                 "Peer validation still pending", "Complete job"]
    skipped = ["Checkout validated source", "Resolve and validate release versions",
               "Check whether release already exists", "Set up Docker Buildx", "Log in to GHCR",
               "Build and publish validated chat2api image", "Build and publish validated video-renderer image",
               "Prepare immutable image digest manifest", "Create GitHub Release draft with immutable asset",
               "Verify and publish complete immutable draft", "Release already exists"]
    return {"total_count": 1, "jobs": [{"id": 101, "run_id": run, "run_attempt": attempt,
            "head_sha": SHA, "head_branch": "main", "workflow_name": "Release", "name": "release",
            "status": "completed", "conclusion": "success",
            "steps": [{"name": name, "status": "completed", "conclusion": conclusion}
                      for names, conclusion in [(successes, "success"), (skipped, "skipped")]
                      for name in names]}]}


FAKE = r'''
git() { true; }
python() { cat; }  # Existing ancestry-proof result, tested separately.
timeout() { shift 3; "$@"; }
sleep() { SECONDS=$((SECONDS + 300)); }
gh() {
  case "$*" in
    *"/releases?per_page=100"*)
      n="$(cat "$FAKE_COUNT")"
      if (( n >= PROOF_AT )); then
        printf '%s\n' '{"id":123,"tag":"v1.0.0","sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}'
      else
        printf '%s\n' null
      fi
      ;;
    *"/actions/workflows?per_page=100"*)
      printf '%s\n' '[{"workflows":[{"id":42,"name":"Release","path":".github/workflows/release.yml","state":"active"}]}]'
      ;;
    *"/actions/runs/"*"/attempts/"*"/jobs?per_page=100"*)
      printf '%s\n' "$FAKE_JOB"
      ;;
    *"/actions/runs?head_sha="*)
      n="$(cat "$FAKE_COUNT")"
      printf '%s' "$((n + 1))" > "$FAKE_COUNT"
      jq -c --argjson n "$n" '{"workflow_runs": .[([$n, (length - 1)] | min)]}' <<<"$FAKE_RUNS"
      ;;
    *"/commits/main"*) printf '%s\n' "$MERGE_SHA" ;;
    "workflow view "*) printf 'on:\n  workflow_dispatch:\n    inputs:\n      source_sha:\n' ;;
    "workflow run "*) printf 'FAKE_DISPATCH\n' ;;
    *) echo "Unexpected fake gh invocation: $*" >&2; return 2 ;;
  esac
}
'''


def execute(sequence, jobs, *, proof_at=99):
    source = (ROOT / ".github/workflows/gptauto-reconcile.yml").read_text(encoding="utf-8")
    block = source.split("- name: Require published release evidence", 1)[1].split("\n      - name: ", 1)[0]
    script = textwrap.dedent(block.split("run: |\n", 1)[1])
    count = os.memfd_create("release-proof-count")
    workflow = os.memfd_create("release-proof-workflow")
    try:
        os.write(count, b"0")
        script = script.replace("/tmp/gptauto-release-workflow.yml", f"/dev/fd/{workflow}")
        env = {**os.environ, "FAKE_COUNT": f"/dev/fd/{count}", "FAKE_RUNS": json.dumps(sequence),
               "FAKE_JOB": json.dumps(jobs), "PROOF_AT": str(proof_at), "GITHUB_OUTPUT": "/dev/stdout",
               "REPOSITORY": "b8vipvip/chat2api", "MERGE_SHA": SHA, "DEFAULT_BRANCH": "main",
               "RELEASE_REQUIRED": "true", "PR_NUMBER": ""}
        return subprocess.run(["bash", "-c", FAKE + "\n" + script], pass_fds=(count, workflow),
                              env=env, text=True, capture_output=True, timeout=15)
    finally:
        os.close(count)
        os.close(workflow)


def test_peer_pending_waits_for_later_release_with_actual_published_proof():
    early = run_row(2)
    building = run_row(3, status="in_progress", conclusion=None)
    final = run_row(3)
    result = execute([[], [early], [early, building], [early, final]], pending_job(), proof_at=4)
    assert result.returncode == 0, result.stderr + result.stdout
    assert "verified peer-pending evidence" in result.stdout
    assert "release-run-id=3" in result.stdout
    assert "release-published=true" in result.stdout
    assert "release-id=123" in result.stdout
    assert result.stdout.count("FAKE_DISPATCH") == 1


def test_peer_pending_never_becomes_publication_proof_and_deadline_is_bounded():
    result = execute([[], [run_row(2)]], pending_job())
    assert result.returncode != 0
    assert "Timed out waiting" in result.stdout
    assert result.stdout.count("verified peer-pending evidence") == 1
    assert "release-published=true" not in result.stdout


@pytest.mark.parametrize("change", ["wrong_sha", "wrong_run", "wrong_attempt", "wrong_branch",
    "wrong_workflow", "missing_step", "duplicate_step", "extra_job", "publication_ran", "peer_skipped",
    "job_failed", "malformed"])
def test_unproven_pending_never_suppresses_missing_release_failure(change):
    jobs = pending_job()
    job = jobs["jobs"][0]
    if change == "wrong_sha":
        job["head_sha"] = "b" * 40
    elif change == "wrong_run":
        job["run_id"] = 3
    elif change == "wrong_attempt":
        job["run_attempt"] = 2
    elif change == "wrong_branch":
        job["head_branch"] = "feature"
    elif change == "wrong_workflow":
        job["workflow_name"] = "other"
    elif change == "missing_step":
        job["steps"].pop()
    elif change == "duplicate_step":
        job["steps"].append(copy.deepcopy(job["steps"][0]))
    elif change == "extra_job":
        jobs["jobs"].append(copy.deepcopy(job))
        jobs["total_count"] = 2
    elif change == "publication_ran":
        next(s for s in job["steps"] if s["name"] == "Verify and publish complete immutable draft")["conclusion"] = "success"
    elif change == "peer_skipped":
        next(s for s in job["steps"] if s["name"] == "Peer validation still pending")["conclusion"] = "skipped"
    elif change == "job_failed":
        job["conclusion"] = "failure"
    elif change == "malformed":
        jobs = {"message": "error"}
    result = execute([[], [run_row(2)]], jobs)
    assert result.returncode != 0
    assert "succeeded but no published release tag" in result.stdout
    assert "verified peer-pending evidence" not in result.stdout


def test_later_terminal_release_failure_remains_failure():
    result = execute([[], [run_row(2)], [run_row(3, conclusion="failure")]], pending_job())
    assert result.returncode != 0
    assert "Release workflow failed with failure (run 3)" in result.stdout
    assert "release-published=true" not in result.stdout


def test_wrong_workflow_run_cannot_supply_pending_evidence():
    wrong = run_row(2, workflow_id=99)
    result = execute([[], [wrong]], pending_job())
    assert result.returncode != 0
    assert "Timed out waiting" in result.stdout
    assert "verified peer-pending evidence" not in result.stdout


def test_older_release_can_publish_while_latest_peer_pending_remains():
    early = run_row(2)
    older = run_row(1, status="in_progress", conclusion=None)
    published_older = run_row(1)
    result = execute([[older], [older, early], [published_older, early]],
                     pending_job(), proof_at=3)
    assert result.returncode == 0, result.stderr + result.stdout
    assert "verified peer-pending evidence" in result.stdout
    assert "release-published=true" in result.stdout
    assert "release-id=123" in result.stdout
    # Never label the proven skip as the publication run, or accidentally
    # pick it again via the generic successful-workflow fallback.
    assert "release-run-id=\n" in result.stdout
    assert "release-run-id=2" not in result.stdout
