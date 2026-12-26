"""Worker upgrade initialization failures emit a terminal receipt without running installer."""
from pathlib import Path
import os
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


def invoke_upgrade(tmp_path, mode, *, fail_report=False):
    # Run the exact updater function with isolated paths and stubs for every
    # deployment side effect. No systemd, network, identity or real device.
    script = (ROOT / "scripts/linux_worker_upgrade.sh").read_text()
    function = script[script.index("run_upgrade() {"):script.index('\nif [[ "$EUID"')]
    logfile = tmp_path / "upgrade.log"
    if mode == "log":
        logfile.mkdir()
    bootstrap = tmp_path / "installer.sh"
    bootstrap.write_text("must never be executed")
    fixture = r'''
set -Eeuo pipefail
LOCK_FILE=/dev/null
STATE_DIR="$TEST_DIR"
LOG_FILE="$TEST_LOG"
SERVER_URL=https://fixture.invalid
flock() { return 0; }
sleep() { return 0; }
install() { return 0; }
report() {
    printf 'REPORT %s %s %s\n' "$1" "$2" "$3"
    if [[ "$1" == failed && "$FAIL_REPORT" == yes ]]; then return 74; fi
}
mktemp() {
    if [[ "$TEST_MODE" == temp ]]; then return 73; fi
    printf '%s\n' "$TEST_BOOTSTRAP"
}
curl() { printf 'DOWNLOAD\n'; }
chmod() { return 0; }
stdbuf() { printf '[health] ready\n'; }
stage_percent() { printf '94\n'; }
repair_same_host_slot_privileged_helpers() { printf 'REPAIR\n'; }
restart_same_host_slots() { printf 'RESTART\n'; }
log() { printf 'LOG %s\n' "$*"; }
'''
    return subprocess.run(
        ["bash", "-c", fixture + "\n" + function + "\nrun_upgrade\n"],
        env=dict(os.environ, TEST_MODE=mode, TEST_DIR=str(tmp_path),
                 TEST_LOG=str(logfile), TEST_BOOTSTRAP=str(bootstrap),
                 FAIL_REPORT="yes" if fail_report else "no"),
        capture_output=True, text=True, timeout=5,
    )


@pytest.mark.parametrize("mode,expected", [("log", 1), ("temp", 73)])
def test_initialization_failure_reports_failed_without_downloading(tmp_path, mode, expected):
    result = invoke_upgrade(tmp_path, mode)
    assert result.returncode == expected
    reports = [line for line in result.stdout.splitlines() if line.startswith("REPORT ")]
    assert reports == (["REPORT failed starting 2"] if mode == "log"
                       else ["REPORT running starting 2", "REPORT failed starting 2"])
    assert "DOWNLOAD" not in result.stdout
    assert "REPAIR" not in result.stdout and "RESTART" not in result.stdout


def test_initialization_failure_still_exits_nonzero_if_reporting_fails(tmp_path):
    result = invoke_upgrade(tmp_path, "temp", fail_report=True)
    assert result.returncode != 0
    assert "DOWNLOAD" not in result.stdout
    assert "REPAIR" not in result.stdout and "RESTART" not in result.stdout


def test_normal_upgrade_progress_and_completion_are_unchanged(tmp_path):
    result = invoke_upgrade(tmp_path, "ok")
    assert result.returncode == 0, result.stdout + result.stderr
    reports = [line for line in result.stdout.splitlines() if line.startswith("REPORT ")]
    assert reports == [
        "REPORT running starting 2",
        "REPORT running download 4",
        "REPORT running health 94",
        "REPORT running shared-slots 98",
        "REPORT succeeded complete 100",
    ]
    assert result.stdout.count("DOWNLOAD") == 1
    assert result.stdout.count("REPAIR") == result.stdout.count("RESTART") == 1
