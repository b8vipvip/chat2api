"""Regression for the real child JSON-line refusal and live session preservation."""
import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from scripts import dot_compute_runner as runner


pytestmark = pytest.mark.skipif(os.name != "posix", reason="Linux nonblocking desktop IPC")
ROOT = Path(__file__).resolve().parents[1]
OWNER = "a" * 64
TASK = "12345678-1234-1234-1234-123456789abc"
BASE_RESPONSE = {"ok": False, "status": 422, "workspace_rejected": True}
DIAGNOSTIC_RESPONSE = {**BASE_RESPONSE, "error_type": "ValueError", "error_stage": "save_workspace"}
# Exact real child main/command/export_workspace logic, with only the GUI
# constructor and screenshot/environment replaced by synthetic test fixtures.
CHILD = """
import base64,os,sys
from dot_compute import desktop
desk=desktop.Desktop.__new__(desktop.Desktop)
desk.children=[];desk.apps=[];desk.app_names={}
desk.workspace_fd=os.open(sys.argv[1],os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
desk.export_environment=lambda: {"apps":[],"config":[]}
desk.screenshot=lambda: base64.b64encode(b"\\xff\\xd8\\xff\\xd9").decode("ascii")
desktop.Desktop=lambda:desk
desktop.main()
"""


@contextmanager
def child_process(code, *args):
    process = subprocess.Popen(
        [sys.executable, "-B", "-c", code, *map(str,args)], cwd=ROOT,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        os.set_blocking(process.stdin.fileno(), False)
        os.set_blocking(process.stdout.fileno(), False)
        yield process
    finally:
        process.stdin.close()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        process.stdout.close()
        process.stderr.close()


@pytest.fixture
def rejected_workspace(tmp_path):
    # Synthetic malformed filename exercises the actual export_workspace
    # admission failure, with no user data or X server.
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    invalid = workspace / "unsafe\nname"
    invalid.write_bytes(b"synthetic")
    return workspace, invalid


def test_actual_child_emits_bounded_diagnostic_422(rejected_workspace):
    workspace, _ = rejected_workspace
    process = subprocess.run([sys.executable, "-B", "-c", CHILD, str(workspace)],
                             cwd=ROOT, input=b'{"action":"save_workspace"}\n',
                             capture_output=True, timeout=5, check=True)
    assert json.loads(process.stdout) == DIAGNOSTIC_RESPONSE


def test_actual_child_refusal_then_retry_preserves_usable_ipc(rejected_workspace):
    workspace, invalid = rejected_workspace
    with child_process(CHILD, workspace) as proc:
        with pytest.raises(runner.WorkspaceRejected, match="Workspace rejected by desktop"):
            runner.desktop_exchange(proc, {"action": "save_workspace"}, None)
        assert proc.poll() is None
        invalid.unlink()
        result = runner.desktop_exchange(proc, {"action": "save_workspace"}, None)
        assert result["workspace"] == []
        assert result["environment"] == {"apps": [], "config": []}
        assert base64.b64decode(result["frame"]) == b"\xff\xd8\xff\xd9"


@pytest.mark.parametrize("tool", ["save_workspace", "save_close"])
def test_actual_wire_refusal_keeps_manual_desktop_open(tool, rejected_workspace, monkeypatch):
    workspace, _ = rejected_workspace
    with child_process(CHILD, workspace) as proc:
        session = {"task": TASK, "process": proc, "last": time.monotonic()}
        monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED", "1")
        monkeypatch.setattr(runner, "DESKTOP_SESSIONS", {OWNER: session})
        monkeypatch.setattr(runner, "reap_sessions", lambda: None)
        monkeypatch.setattr(runner, "desktop_task_retired", lambda *_: False)
        monkeypatch.setattr(runner, "desktop_state_config", lambda: None)
        monkeypatch.setattr(runner, "desktop_checkpoint",
                            lambda *a, **k: pytest.fail("rejected workspace was committed"))
        monkeypatch.setattr(runner, "desktop_rootfs_snapshot",
                            lambda *a, **k: pytest.fail("rejected workspace saved rootfs"))
        monkeypatch.setattr(runner, "close_session",
                            lambda *a, **k: pytest.fail("read-only save refusal destroyed desktop"))
        with pytest.raises(runner.WorkspaceRejected, match="Workspace rejected by desktop"):
            runner.desktop_command(OWNER, TASK, tool, {}, manual=True)
        assert runner.DESKTOP_SESSIONS[OWNER] is session
        assert proc.poll() is None


def test_actual_wire_autosave_refusal_preserves_session_and_checkpoint(rejected_workspace, monkeypatch):
    workspace, _ = rejected_workspace
    with child_process(CHILD, workspace) as proc:
        now = time.monotonic()
        cancel = threading.Event()
        session = {"task": TASK, "process": proc, "last": now, "created": now,
                   "autosave": True, "autosave_until": now + 60, "autosave_cancel": cancel,
                   "io_lock": threading.Lock()}
        monkeypatch.setattr(runner, "DESKTOP_SESSIONS", {OWNER: session})
        monkeypatch.setattr(runner, "desktop_task_retired", lambda *_: False)
        monkeypatch.setattr(runner, "desktop_autosave_enabled", lambda: True)
        monkeypatch.setattr(runner, "desktop_state_config", lambda: None)
        monkeypatch.setattr(runner, "desktop_checkpoint",
                            lambda *a, **k: pytest.fail("rejected autosave was committed"))
        monkeypatch.setattr(runner, "close_session",
                            lambda *a, **k: pytest.fail("read-only autosave refusal destroyed desktop"))
        runner.desktop_autosave_worker(OWNER, session, cancel)
        assert session["autosave_status"] == "rejected"
        assert session["autosave"] is True
        assert runner.DESKTOP_SESSIONS[OWNER] is session and proc.poll() is None


@pytest.mark.parametrize("response", [BASE_RESPONSE, DIAGNOSTIC_RESPONSE])
def test_exact_legacy_and_diagnostic_refusal_both_accepted(response):
    responder = "import sys;sys.stdin.readline();print(" + repr(json.dumps(response)) + ",flush=True);sys.stdin.readline()"
    with child_process(responder) as proc:
        with pytest.raises(runner.WorkspaceRejected, match="Workspace rejected by desktop"):
            runner.desktop_exchange(proc, {"action": "save_workspace"}, None)


@pytest.mark.parametrize("response,action", [
    ({**BASE_RESPONSE, "ok": 0}, "save_workspace"),
    ({**BASE_RESPONSE, "status": 422.0}, "save_workspace"),
    ({**BASE_RESPONSE, "status": "422"}, "save_workspace"),
    ({**BASE_RESPONSE, "workspace_rejected": 1}, "save_workspace"),
    ({**DIAGNOSTIC_RESPONSE, "error_type": "/private/file"}, "save_workspace"),
    ({**DIAGNOSTIC_RESPONSE, "error_type": "x" * 65}, "save_workspace"),
    ({**DIAGNOSTIC_RESPONSE, "error_stage": "restore_workspace"}, "save_workspace"),
    ({**BASE_RESPONSE, "error_type": "ValueError"}, "save_workspace"),
    ({**DIAGNOSTIC_RESPONSE, "workspace": []}, "save_workspace"),
    ({**DIAGNOSTIC_RESPONSE, "error_detail": "secret"}, "save_workspace"),
    (DIAGNOSTIC_RESPONSE, "observe"),
])
def test_malformed_or_other_action_error_stays_generic_failure(response, action):
    responder = "import sys;sys.stdin.readline();print(" + repr(json.dumps(response)) + ",flush=True);sys.stdin.readline()"
    with child_process(responder) as proc:
        with pytest.raises(RuntimeError, match="Desktop operation failed") as exc:
            runner.desktop_exchange(proc, {"action": action}, None)
        assert not isinstance(exc.value, runner.WorkspaceRejected)
