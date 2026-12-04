from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github" / "gptauto"))
import runtime_hotfix


def test_exact_sha_ci_terminal_failure_is_rejected_without_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(
        runtime_hotfix, "github_ci_status",
        lambda *_args: ("failure", "Required exact-SHA GitHub Actions failed: CI=cancelled", "CI=cancelled"),
    )
    monkeypatch.setattr(runtime_hotfix.time, "sleep", lambda seconds: sleeps.append(seconds))
    status, detail, failed = runtime_hotfix.wait_for_github_ci_result(
        "chat2api", "a" * 40, ("CI",), max_wait_seconds=420,
    )
    assert status == "failure"
    assert "cancelled" in detail
    assert failed == "CI=cancelled"
    assert sleeps == []


def test_exact_sha_ci_api_errors_stop_after_three_short_retries(monkeypatch):
    sleeps = []
    monkeypatch.setattr(
        runtime_hotfix, "github_ci_status",
        lambda *_args: (_ for _ in ()).throw(OSError("GitHub API rate limit")),
    )
    monkeypatch.setattr(runtime_hotfix.time, "sleep", lambda seconds: sleeps.append(seconds))
    status, detail, failed = runtime_hotfix.wait_for_github_ci_result(
        "chat2api", "d" * 40, ("CI",), max_wait_seconds=420,
    )
    assert status == "unavailable"
    assert "3/3" in detail and "rate limit" in detail
    assert failed == ""
    assert sleeps == [5, 5]


def test_exact_sha_ci_invalid_api_payload_is_not_misreported_as_pending(monkeypatch):
    import io

    monkeypatch.setattr(
        runtime_hotfix.urllib.request, "urlopen",
        lambda *_args, **_kwargs: io.BytesIO(b'{"message":"unexpected response"}'),
    )
    status, detail, failed = runtime_hotfix.github_ci_status(
        "chat2api", "f" * 40, ("CI",))
    assert status == "unavailable"
    assert "invalid workflow_runs payload" in detail
    assert failed == ""


def test_exact_sha_ci_latest_attempt_failure_overrides_older_success(monkeypatch):
    import io

    sha = "e" * 40
    payload = {"workflow_runs": [
        {"id":10,"name":"CI","head_sha":sha,"event":"push","status":"completed",
         "conclusion":"success","created_at":"2026-12-04T10:00:00Z","run_attempt":1},
        {"id":11,"name":"CI","head_sha":sha,"event":"push","status":"completed",
         "conclusion":"failure","created_at":"2026-12-04T10:05:00Z","run_attempt":1},
    ]}
    monkeypatch.setattr(
        runtime_hotfix.urllib.request, "urlopen",
        lambda *_args, **_kwargs: io.BytesIO(json.dumps(payload).encode("utf-8")),
    )
    status, detail, failed = runtime_hotfix.github_ci_status("chat2api", sha, ("CI",))
    assert status == "failure"
    assert "run #11" in detail
    assert failed == "CI=failure (run #11)"


def test_exact_sha_ci_pending_then_success_uses_bounded_poll(monkeypatch):
    states = iter([
        ("pending", "Required exact-SHA GitHub Actions are still pending: CI", ""),
        ("success", "All required exact-SHA GitHub Actions succeeded", ""),
    ])
    sleeps = []
    monkeypatch.setattr(runtime_hotfix, "github_ci_status", lambda *_args: next(states))
    monkeypatch.setattr(runtime_hotfix.time, "sleep", lambda seconds: sleeps.append(seconds))
    status, _detail, failed = runtime_hotfix.wait_for_github_ci_result(
        "chat2api", "b" * 40, ("CI",), max_wait_seconds=60, poll_seconds=7,
    )
    assert status == "success"
    assert failed == ""
    assert sleeps == [7]


def test_github_ci_status_reports_completed_cancelled_and_success(monkeypatch):
    import io

    sha = "c" * 40
    payload = {"workflow_runs": [
        {"name":"CI","head_sha":sha,"event":"push","status":"completed","conclusion":"cancelled"},
        {"name":"Production image smoke","head_sha":sha,"event":"push","status":"completed","conclusion":"success"},
    ]}
    monkeypatch.setattr(
        runtime_hotfix.urllib.request, "urlopen",
        lambda *_args, **_kwargs: io.BytesIO(json.dumps(payload).encode("utf-8")),
    )
    status, detail, failed = runtime_hotfix.github_ci_status(
        "chat2api", sha, ("CI", "Production image smoke"))
    assert status == "failure"
    assert "cancelled" in detail
    assert failed == "CI=cancelled"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink and hard-link assertions")
@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_runtime_hotfix_does_not_accept_linked_state_as_deployment_proof(
    tmp_path, monkeypatch, link_kind,
):
    from_sha = "a" * 40
    outside = tmp_path / "outside-runtime-state.json"
    outside.write_text(json.dumps({
        "deployed_sha": from_sha,
        "container_id": "container-1",
        "image_id": "sha256:trusted",
    }), encoding="utf-8")
    state = tmp_path / "runtime-state.json"
    if link_kind == "symlink":
        state.symlink_to(outside)
    else:
        os.link(outside, state)

    calls = []

    def fake_run(*args, **kwargs):
        calls.append(args)
        if args[:2] == ("docker", "inspect"):
            return json.dumps([{
                "Config": {"Env": [f"CHAT2API_BUILD_COMMIT={from_sha}"]},
            }])
        raise AssertionError(f"unexpected Docker command: {args}")

    monkeypatch.setattr(runtime_hotfix, "run", fake_run)
    runtime_hotfix.verify_current_container(
        "container-1", from_sha, state, "sha256:trusted",
        "CHAT2API_BUILD_COMMIT",
    )
    assert calls == [("docker", "inspect", "container-1")]
    assert json.loads(outside.read_text(encoding="utf-8"))["deployed_sha"] == from_sha
