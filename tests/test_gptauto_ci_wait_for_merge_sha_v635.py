"""Regression for PR-merge CI timing and exact-SHA hotfix safety."""
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github" / "gptauto"))
import runtime_hotfix as hotfix


def _run(name, sha, event, status, conclusion, *, run_id, created_at, attempt=1):
    return {"name": name, "head_sha": sha, "event": event,
            "status": status, "conclusion": conclusion, "id": run_id,
            "created_at": created_at, "run_attempt": attempt}


def test_exact_sha_ci_rejects_pr_success_and_pending_merge(monkeypatch):
    tested_sha = "a" * 40
    merged_sha = "b" * 40
    merge_run = _run("CI", merged_sha, "push", "in_progress", None,
                     run_id=102, created_at="2026-01-01T00:01:00Z")
    payload = {"workflow_runs": [
        _run("CI", tested_sha, "pull_request", "completed", "success",
             run_id=101, created_at="2026-01-01T00:00:00Z"),
        _run("CI", merged_sha, "pull_request", "completed", "success",
             run_id=103, created_at="2026-01-01T00:02:00Z"),
        merge_run,
    ]}
    observed_urls = []

    def urlopen(req, timeout=18):
        observed_urls.append(req.full_url)
        return io.BytesIO(json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(hotfix.urllib.request, "urlopen", urlopen)
    assert not hotfix.github_ci_succeeded("chat2api", merged_sha, ("CI",))
    assert observed_urls == [
        "https://api.github.com/repos/b8vipvip/chat2api/actions/runs"
        "?head_sha=" + merged_sha + "&per_page=100"
    ]
    # Polling the API again returns the same push run in its new state.
    merge_run.update(status="completed", conclusion="success")
    assert hotfix.github_ci_succeeded("chat2api", merged_sha, ("CI",))
    assert not hotfix.github_ci_succeeded(
        "chat2api", merged_sha, ("CI", "Production image smoke")
    )


def test_newest_exact_sha_run_blocks_older_success_until_retry_passes(monkeypatch):
    sha = "b" * 40
    older = _run("CI", sha, "push", "completed", "success",
                 run_id=201, created_at="2026-01-01T00:00:00Z")
    newest = _run("CI", sha, "workflow_dispatch", "queued", None,
                  run_id=202, created_at="2026-01-01T00:01:00Z")
    payload = {"workflow_runs": [newest, older]}
    monkeypatch.setattr(hotfix.urllib.request, "urlopen",
                        lambda req, timeout=18: io.BytesIO(json.dumps(payload).encode("utf-8")))

    assert hotfix.github_ci_status("chat2api", sha, ("CI",))[0] == "pending"
    newest.update(status="completed", conclusion="failure")
    assert hotfix.github_ci_status("chat2api", sha, ("CI",))[0] == "failure"
    newest.update(status="in_progress", conclusion=None, run_attempt=2)
    assert hotfix.github_ci_status("chat2api", sha, ("CI",))[0] == "pending"
    newest.update(status="completed", conclusion="success")
    assert hotfix.github_ci_succeeded("chat2api", sha, ("CI",))


def test_exact_sha_ci_wait_handles_pending_until_success(monkeypatch, capsys):
    sha = "c" * 40
    calls = []
    clock = [0.0]

    def probe(repo, value, checks):
        calls.append((repo, value, checks))
        if len(calls) >= 3:
            return ("success", "All required exact-SHA GitHub Actions succeeded", "")
        return ("pending", "Required exact-SHA GitHub Actions are still pending: CI", "")

    def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(hotfix, "github_ci_status", probe)
    monkeypatch.setattr(hotfix.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(hotfix.time, "sleep", sleep)
    assert hotfix.wait_for_github_ci(
        "chat2api", sha, ("CI",), max_wait_seconds=120, poll_seconds=20
    )
    assert clock[0] == 40
    assert len(calls) == 3
    assert all(call == ("chat2api", sha, ("CI",)) for call in calls)
    output = capsys.readouterr().err
    assert "GPTAuto exact-SHA CI pending" in output
    assert "GPTAuto exact-SHA CI success" in output


def test_exact_sha_ci_wait_times_out_without_deploy(monkeypatch):
    sha = "d" * 40
    clock = [0.0]
    calls = []

    def no_success(repo, value, checks):
        calls.append((repo, value, checks))
        return ("pending", "Required exact-SHA GitHub Actions are still pending: CI", "")

    monkeypatch.setattr(hotfix, "github_ci_status", no_success)
    monkeypatch.setattr(hotfix.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(hotfix.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    assert not hotfix.wait_for_github_ci(
        "chat2api", sha, ("CI",), max_wait_seconds=45, poll_seconds=20
    )
    assert clock[0] == 45
    assert len(calls) == 4
    assert all(call[1] == sha for call in calls)


def test_ci_wait_rejects_invalid_identity_or_unbounded_poll(monkeypatch):
    monkeypatch.setattr(hotfix, "github_ci_succeeded",
                        lambda *args: (_ for _ in ()).throw(AssertionError("unexpected CI call")))
    assert not hotfix.wait_for_github_ci("chat2api", "not-a-sha", ("CI",))
    assert not hotfix.wait_for_github_ci("unknown", "e" * 40, ("CI",))
    assert not hotfix.wait_for_github_ci("chat2api", "e" * 40, ())
    import pytest
    with pytest.raises(ValueError, match="budget"):
        hotfix.wait_for_github_ci("chat2api", "e" * 40, ("CI",),
                                 max_wait_seconds=10000)


def test_workflow_dispatch_ci_isolated_from_main_push_concurrency():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "github.event_name == 'workflow_dispatch' && github.run_id || 'branch'" in workflow
    assert "cancel-in-progress: true" in workflow


def test_reconcile_reuses_exact_sha_run_after_main_has_advanced():
    workflow = (ROOT / ".github" / "workflows" / "gptauto-reconcile.yml").read_text(encoding="utf-8")
    plan = workflow.split("- name: Resolve and dispatch canonical post-merge validation gate", 1)[1]
    plan = plan.split("- name: Wait for terminal post-merge validation gates", 1)[0]
    select_reusable = plan.index('validation_run_id="$(reusable_id')
    reuse_branch = plan.index('if [[ -n "$validation_run_id" ]]; then')
    branch_tip_guard = plan.index("current_main=")
    assert select_reusable < reuse_branch < branch_tip_guard
    assert "no reusable exact-SHA validation exists" in plan


def test_reconcile_has_one_terminal_evidence_path():
    workflow = (ROOT / ".github" / "workflows" / "gptauto-reconcile.yml").read_text(encoding="utf-8")
    for line in (
        "        id: terminal",
        "      - name: Publish post-merge recovery handoff",
        "      - uses: ./.github/actions/upload-gptauto-log",
        "      - name: Publish terminal foreground receipt",
        "      - name: Terminal receipt summary",
    ):
        assert workflow.splitlines().count(line) == 1, line
