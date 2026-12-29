"""Exact secondary-slot startup recovery: no real services, CDP or browser state."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/linux_worker_slot_service_worker_recovery.py"
spec = importlib.util.spec_from_file_location("slot_recovery", SCRIPT)
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)

UNIT = "chat2api-chrome-slot2.service"
EXT = "a" * 32


def fixture(tmp_path):
    profile = tmp_path / "profile"
    default = profile / "Default"
    sw = default / "Service Worker"
    sw.mkdir(parents=True)
    (sw / "old-registration").write_text("old")
    (default / "Cookies").write_text("cookie-sentinel")
    (default / "Local Storage").mkdir()
    (default / "Local Storage" / "sentinel").write_text("unchanged")
    rt = m.Runtime(UNIT, 2, 100, profile, 9223, EXT)
    new_rt = m.Runtime(UNIT, 2, 101, profile, 9223, EXT)
    backup = tmp_path / "backup"
    backup.mkdir()
    calls = []
    def ctl(*args):
        calls.append(args)
        if args[0] == "is-active":
            return SimpleNamespace(returncode=1)
        if args[0] == "start":
            if not sw.exists():
                sw.mkdir()
                (sw / "new-registration").write_text("new")
        return SimpleNamespace(returncode=0)
    return rt, new_rt, sw, backup, calls, ctl


def test_ready_and_unverified_startup_never_mutate(tmp_path):
    rt, _, sw, _, calls, ctl = fixture(tmp_path)
    with patch.object(m, "discover", return_value=rt), patch.object(m, "_systemctl", side_effect=ctl), \
         patch.object(m, "wait_ready", return_value=True), patch.object(m, "create_backup_directory") as backup:
        assert m.recover(UNIT) == "already-ready"
        backup.assert_not_called()
    with patch.object(m, "discover", return_value=rt), patch.object(m, "_systemctl", side_effect=ctl), \
         patch.object(m, "wait_ready", return_value=False), patch.object(m, "startup_failure_proven", return_value=False), \
         patch.object(m, "create_backup_directory") as backup:
        assert m.recover(UNIT) == "startup-failure-unverified"
        backup.assert_not_called()
    with patch.object(m, "discover", return_value=rt), patch.object(m, "_systemctl", side_effect=ctl), \
         patch.object(m, "wait_ready", return_value=None), patch.object(m, "create_backup_directory") as backup:
        assert m.recover(UNIT) == "startup-failure-unverified"
        backup.assert_not_called()
    assert calls == []
    assert (sw / "old-registration").read_text() == "old"


def test_recovery_retains_old_state_and_cookie_on_exact_failure(tmp_path):
    rt, new_rt, sw, backup, calls, ctl = fixture(tmp_path)
    with patch.object(m, "discover", return_value=rt), patch.object(m, "_systemctl", side_effect=ctl), \
         patch.object(m, "wait_ready", side_effect=[False, True]), patch.object(m, "startup_failure_proven", return_value=True), \
         patch.object(m, "target_ready", return_value=False), patch.object(m, "profile_in_use", return_value=False), \
         patch.object(m, "create_backup_directory", return_value=backup), patch.object(m, "wait_new_runtime", return_value=new_rt):
        assert m.recover(UNIT) == "recovered-original-preserved"
    assert calls == [("stop", UNIT), ("is-active", "--quiet", UNIT), ("start", UNIT)]
    assert (backup / "service-worker-before" / "old-registration").read_text() == "old"
    assert (sw / "new-registration").read_text() == "new"
    assert (sw.parent / "Cookies").read_text() == "cookie-sentinel"
    assert (sw.parent / "Local Storage" / "sentinel").read_text() == "unchanged"


def test_unverified_recovery_restores_old_state_without_deletion(tmp_path):
    rt, new_rt, sw, backup, calls, ctl = fixture(tmp_path)
    with patch.object(m, "discover", return_value=rt), patch.object(m, "_systemctl", side_effect=ctl), \
         patch.object(m, "wait_ready", side_effect=[False, False]), patch.object(m, "startup_failure_proven", return_value=True), \
         patch.object(m, "target_ready", return_value=False), patch.object(m, "profile_in_use", return_value=False), \
         patch.object(m, "create_backup_directory", return_value=backup), patch.object(m, "wait_new_runtime", return_value=new_rt):
        assert m.recover(UNIT) == "recovery-unverified"
    assert calls == [("stop", UNIT), ("is-active", "--quiet", UNIT), ("start", UNIT), ("stop", UNIT), ("start", UNIT)]
    assert (sw / "old-registration").read_text() == "old"
    assert (backup / "service-worker-after-failure" / "new-registration").read_text() == "new"
    assert (sw.parent / "Cookies").read_text() == "cookie-sentinel"


def test_profile_still_open_preserves_old_state(tmp_path):
    rt, _, sw, backup, calls, ctl = fixture(tmp_path)
    with patch.object(m, "discover", return_value=rt), patch.object(m, "_systemctl", side_effect=ctl), \
         patch.object(m, "wait_ready", return_value=False), patch.object(m, "startup_failure_proven", return_value=True), \
         patch.object(m, "target_ready", return_value=False), patch.object(m, "profile_in_use", return_value=True), \
         patch.object(m, "create_backup_directory", return_value=backup):
        assert m.recover(UNIT) == "profile-still-in-use"
    assert calls == [("stop", UNIT), ("is-active", "--quiet", UNIT), ("start", UNIT)]
    assert (sw / "old-registration").read_text() == "old"
    assert list(backup.iterdir()) == []


def test_proof_ignores_old_instance_wrong_pid_and_wrong_extension(tmp_path):
    rt, _, _, _, _, _ = fixture(tmp_path)
    def row(stamp, pid, ext):
        return json.dumps({"__MONOTONIC_TIMESTAMP": str(stamp), "MESSAGE":
                           f"[{pid}:{pid}:ERROR] DidStartWorkerFail {ext}: 5"})
    lines = [row(99,100,EXT), row(101,99,EXT), row(102,100,"b"*32),row(103,100,EXT)]
    with patch.object(m, "_systemctl", return_value=SimpleNamespace(returncode=0, stdout="100")), \
         patch.object(m.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="\n".join(lines))):
        assert not m.startup_failure_proven(rt)
    lines.append(row(104,100,EXT))
    with patch.object(m, "_systemctl", return_value=SimpleNamespace(returncode=0, stdout="100")), \
         patch.object(m.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="\n".join(lines))):
        assert m.startup_failure_proven(rt)


def test_only_secondary_units_and_packaged_after_drained_upgrade():
    assert m.discover("chat2api-chrome.service") is None
    assert m.discover("chat2api-chrome-slot1.service") is None
    assert m.discover("chat2api-chrome-slot33.service") is None
    assert m.discover("chat2api-chrome-slot02.service") is None
    script = (ROOT / "scripts/linux_worker_upgrade.sh").read_text()
    start = script.index("restart_same_host_slots() {")
    end = script.index("run_upgrade() {", start)
    body = script[start:end]
    assert "restarted_chrome_units" in body
    assert "linux_worker_slot_service_worker_recovery.py" in body
    assert "recovery_deadline" in body
    assert "scripts/linux_worker_slot_service_worker_recovery.py" in (ROOT / "Dockerfile").read_text()
    assert "!scripts/linux_worker_slot_service_worker_recovery.py" in (ROOT / ".dockerignore").read_text().splitlines()
