"""Regression: exact-SHA CI transport failures must fail closed and retry."""
import http.client
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github" / "gptauto"))
import runtime_hotfix as hotfix


SHA = "a" * 40


def workflow(run_id, conclusion, created_at):
    return {"id": run_id, "name": "CI", "head_sha": SHA, "event": "push",
            "status": "completed", "conclusion": conclusion,
            "created_at": created_at, "run_attempt": 1}


def response(runs, *, missing_bytes=0):
    # Actual HTTP framing over a local socket pair. Content-Length exceeds
    # received bytes when truncated, even if those bytes are valid JSON.
    body = json.dumps({"workflow_runs": runs}).encode("utf-8")
    reader, writer = socket.socketpair()
    with writer, reader:
        writer.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                       + b"Content-Length: " + str(len(body) + missing_bytes).encode("ascii")
                       + b"\r\n\r\n" + body)
        writer.shutdown(socket.SHUT_WR)
        reply = http.client.HTTPResponse(reader)
        reply.begin()
        return reply


def test_truncated_http_success_body_is_never_accepted(monkeypatch):
    older = workflow(1, "success", "2026-12-26T00:01:00Z")
    newer = workflow(2, "failure", "2026-12-26T00:02:00Z")
    calls = []
    sleeps = []

    def urlopen(request, timeout):
        calls.append((request.full_url, timeout))
        return (response([older], missing_bytes=20) if len(calls) == 1
                else response([older, newer]))

    monkeypatch.setattr(hotfix.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(hotfix.time, "sleep", sleeps.append)
    status, detail, failed = hotfix.wait_for_github_ci_result(
        "chat2api", SHA, ("CI",), max_wait_seconds=60)
    assert status == "failure"
    assert "run #2" in detail
    assert failed == "CI=failure (run #2)"
    assert len(calls) == 2
    assert calls[0] == calls[1]
    assert "head_sha=" + SHA in calls[0][0]
    assert sleeps == [5]


def test_truncated_http_body_retries_and_only_complete_response_can_pass(monkeypatch):
    latest = workflow(4, "success", "2026-12-26T00:03:00Z")
    calls = []
    sleeps = []

    def urlopen(request, timeout):
        calls.append(request.full_url)
        return response([latest], missing_bytes=13 if len(calls) == 1 else 0)

    monkeypatch.setattr(hotfix.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(hotfix.time, "sleep", sleeps.append)
    status, detail, failed = hotfix.wait_for_github_ci_result(
        "chat2api", SHA, ("CI",), max_wait_seconds=60)
    assert status == "success"
    assert failed == ""
    assert calls == [calls[0]] * 2
    assert sleeps == [5]
    assert "succeeded" in detail


def test_ci_cli_truncated_http_exhaustion_is_explicit_unavailable(monkeypatch, capsys):
    latest = workflow(5, "success", "2026-12-26T00:04:00Z")
    calls = []
    sleeps = []

    def urlopen(request, timeout):
        calls.append(request.full_url)
        return response([latest], missing_bytes=10)

    monkeypatch.setattr(hotfix.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(hotfix.time, "sleep", sleeps.append)
    monkeypatch.setattr(sys, "argv", ["runtime_hotfix.py", "--check-ci-only",
                        "--repo", "chat2api", "--target-sha", SHA,
                        "--required-check", "CI", "--ci-max-wait-seconds", "60"])
    assert hotfix.main() == 3
    result = capsys.readouterr()
    payload = json.loads(result.out)
    assert payload["ci_status"] == payload["status"] == "unavailable"
    assert "3/3" in payload["detail"]
    assert "IncompleteRead" in payload["detail"]
    assert payload["failed_check"] == ""
    assert payload["rollback_result"] == "not_required"
    assert payload["rollback_succeeded"] is False
    assert "Traceback" not in result.err
    assert calls == [calls[0]] * 3
    assert sleeps == [5, 5]


def test_compat_ci_wrapper_returns_false_on_incomplete_read(monkeypatch):
    latest = workflow(6, "success", "2026-12-26T00:05:00Z")
    monkeypatch.setattr(hotfix.urllib.request, "urlopen",
                        lambda *_args, **_kwargs: response([latest], missing_bytes=7))
    assert hotfix.github_ci_succeeded("chat2api", SHA, ("CI",)) is False


@pytest.mark.skipif(os.name != "posix", reason="host Bash updater uses POSIX file descriptors")
@pytest.mark.parametrize("payload, expected", [
    (b"", "unavailable"),
    (b"{}", "unavailable"),
    (b"[]", "unavailable"),
    (b'{"status":', "unavailable"),
    (b'{"status":null,"ci_status":null}', "unavailable"),
    (b'{"status":"success"}', "unavailable"),
    (b'{"status":"failure","ci_status":"success"}', "unavailable"),
    (b'{"status":"pending","ci_status":"pending"}', "unavailable"),
    (b'{"status":"success","ci_status":"success"}', "success"),
    (b'{"status":"unavailable","ci_status":"unavailable"}', "unavailable"),
    (b'{"status":"failure","ci_status":"failure"}', "failure"),
    (b'{"status":"timeout","ci_status":"timeout"}', "timeout"),
])
def test_host_shell_result_parser_rejects_absent_or_invalid_status(payload, expected):
    source = (ROOT / "scripts" / "chat2api_server_update.sh").read_text(encoding="utf-8")
    parser = source.split("ci_fields=\"$(python3 - \"$CI_RESULT_FILE\" <<'PY'\n", 1)[1]
    parser = parser.split("\nPY\n", 1)[0]
    reader, writer = os.pipe()
    try:
        try:
            os.write(writer, payload)
        finally:
            os.close(writer)
        result = subprocess.run([sys.executable, "-", f"/dev/fd/{reader}"],
                                input=parser, pass_fds=(reader,), text=True,
                                check=True, capture_output=True)
    finally:
        os.close(reader)
    fields = result.stdout.rstrip("\n").split("\x1f")
    assert fields[0] == expected
    assert len(fields) == 5
    assert fields[0] != "None"
