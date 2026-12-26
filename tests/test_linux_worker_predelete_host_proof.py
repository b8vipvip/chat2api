"""Exercise the actual root helper function with all host operations stubbed.

The shell runs only the precise removal/verification functions, with paths
relocated to a nonexistent fixture directory and mutating calls replaced by
markers. No service, Worker, or filesystem deletion is performed.
"""
from pathlib import Path
import json
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "linux_worker_device_controller_helper.sh"

MOCKS = r'''
set -euo pipefail
TEST_ROOT="$1"
FAULT="$2"
SLOT=2
PROFILE_DIR="$TEST_ROOT/profiles/chat2api-chrome-worker-02"
DISPLAY_NUM=100
CDP_PORT=9223
CHROME_UNIT="chat2api-chrome-slot2.service"
XVFB_UNIT="chat2api-xvfb-slot2.service"

slot_lock() { return 0; }
timeout() { shift; "$@"; }
systemctl() {
  local action="$1" unit="${!#}"
  case "$action" in
    disable)
      [[ "$unit" == "$CHROME_UNIT" || "$unit" == "$XVFB_UNIT" ]] || exit 99
      case "$FAULT" in dbus_error|disable_failed_loaded|not_found_retry) return 1 ;; esac
      ;;
    show)
      [[ "$unit" == "$CHROME_UNIT" || "$unit" == "$XVFB_UNIT" ]] || exit 99
      case "$FAULT" in
        dbus_error|dbus_error_after_disable) echo "D-Bus unavailable" >&2; return 1 ;;
        xvfb_probe_error) if [[ "$unit" == "$XVFB_UNIT" ]]; then return 1; fi ;;
        malformed) printf 'LoadState=loaded\nSubState=dead\n'; return 0 ;;
        duplicate) printf 'LoadState=loaded\nLoadState=not-found\n'; return 0 ;;
        stderr_warning) echo "unverified unit state" >&2 ;;
        unknown_load) printf 'LoadState=error\nActiveState=inactive\nSubState=dead\nMainPID=0\nControlPID=0\n'; return 0 ;;
        active) printf 'LoadState=loaded\nActiveState=active\nSubState=running\nMainPID=27\nControlPID=0\n'; return 0 ;;
        transitioning) printf 'LoadState=loaded\nActiveState=deactivating\nSubState=stop-sigterm\nMainPID=0\nControlPID=0\n'; return 0 ;;
        failed_pid) printf 'LoadState=loaded\nActiveState=failed\nSubState=failed\nMainPID=27\nControlPID=0\n'; return 0 ;;
        failed_control_pid) printf 'LoadState=loaded\nActiveState=failed\nSubState=failed\nMainPID=0\nControlPID=27\n'; return 0 ;;
        missing_pid) printf 'LoadState=loaded\nActiveState=inactive\nSubState=dead\n'; return 0 ;;
        not_found_retry) printf 'LoadState=not-found\nActiveState=inactive\nSubState=dead\n'; return 0 ;;
        failed_quiescent) printf 'LoadState=loaded\nActiveState=failed\nSubState=failed\nMainPID=0\nControlPID=0\n'; return 0 ;;
      esac
      printf 'LoadState=loaded\nActiveState=inactive\nSubState=dead\nMainPID=0\nControlPID=0\n'
      ;;
    is-active) return 4 ;; # old helper misclassified unknown/failed query as stopped
    daemon-reload) printf 'MUTATION: daemon-reload\n' ;;
    *) exit 99 ;;
  esac
}
ps() {
  [[ "$FAULT" != "ps_failed" ]] || return 1
  # A sibling Worker is always present to prove exact target scoping.
  printf '/usr/bin/Xvfb :101 -nolisten tcp\n'
  printf 'chrome --user-data-dir=%s/profiles/chat2api-chrome-worker-03\n' "$TEST_ROOT"
  case "$FAULT" in
    target_xvfb) printf '/usr/bin/Xvfb :100 -nolisten tcp\n' ;;
    target_chrome) printf 'chrome --user-data-dir=%s\n' "$PROFILE_DIR" ;;
    target_chrome_split) printf 'chrome --user-data-dir %s\n' "$PROFILE_DIR" ;;
  esac
}
ss() {
  [[ "$FAULT" != "ss_failed" ]] || return 1
  [[ "$FAULT" != "ss_listener" ]] || printf 'LISTEN 0 128 127.0.0.1:9223\n'
}
rm() {
  # Do not execute the real command, including on success paths.
  printf 'MUTATION: rm %s\n' "$*"
}
'''


def run_removal(source, fixture, fault):
    start = source.index("remove_worker() {")
    end = source.index("uninstall_device() {", start)
    functions = source[start:end]
    functions = functions.replace("/home/chat2api/.config", "${TEST_ROOT}/profiles")
    functions = functions.replace("/etc/systemd/system", "${TEST_ROOT}/units")
    return subprocess.run(
        ["bash", "-c", MOCKS + functions + "\nremove_worker\n", "worker-removal-test", str(fixture), fault],
        capture_output=True, text=True, check=False, timeout=10,
    )


@pytest.mark.parametrize("fault", [
    "dbus_error", "dbus_error_after_disable", "xvfb_probe_error",
    "malformed", "duplicate", "stderr_warning", "unknown_load", "active", "transitioning",
    "failed_pid", "failed_control_pid", "missing_pid", "disable_failed_loaded",
    "target_xvfb", "target_chrome", "target_chrome_split", "ps_failed",
    "ss_failed", "ss_listener",
])
def test_root_helper_refuses_deletion_when_unit_or_host_absence_is_unproven(tmp_path, fault):
    completed = run_removal(HELPER.read_text(encoding="utf-8"), tmp_path, fault)
    assert completed.returncode in (4, 5), (completed.stdout, completed.stderr)
    assert "MUTATION:" not in completed.stdout
    assert '"ok":true' not in completed.stdout


@pytest.mark.parametrize("fault", ["good", "not_found_retry", "failed_quiescent"])
def test_root_helper_accepts_positive_stopped_proof_without_touching_sibling(tmp_path, fault):
    completed = run_removal(HELPER.read_text(encoding="utf-8"), tmp_path, fault)
    assert completed.returncode == 0, (completed.stdout, completed.stderr)
    assert "MUTATION: rm " in completed.stdout
    assert "MUTATION: daemon-reload" in completed.stdout
    assert "slot3.service" not in completed.stdout
    assert json.loads(completed.stdout.splitlines()[-1])["slot"] == 2
