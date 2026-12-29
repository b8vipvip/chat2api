"""Regression for package-lock contention during a Linux Worker maintenance install."""
import os
import subprocess
from pathlib import Path

import pytest


BOOTSTRAP = Path(__file__).resolve().parents[1] / "scripts" / "bootstrap_linux_worker.sh"


def package_stage():
    source = BOOTSTRAP.read_text(encoding="utf-8")
    begin = source.index('set_stage "packages"')
    end = source.index('set_stage "worker-bundle"', begin)
    return source[begin:end]


def run_package_stage(chrome_present: bool, fail_install: bool):
    # Run only the actual package-stage commands, with shell stubs. Never
    # install packages, access the network or manipulate any real lock.
    stub = r'''
set -euo pipefail
set_stage() { STAGE="$1"; }
report_progress() { :; }
command() { if [[ "$*" == "-v google-chrome" ]]; then [[ "$CHROME_PRESENT" == 1 ]]; else builtin command "$@"; fi; }
curl() { printf 'MOCK_CURL\n'; }
rm() { printf 'MOCK_RM\n'; }
apt-get() {
  printf 'APT %s\n' "$*"
  if [[ " $* " == *" install "* ]]; then
    [[ " $* " == *" DPkg::Lock::Timeout=120 "* ]] || return 100
    [[ "$FAIL_INSTALL" == 0 ]] || return 100
  fi
}
'''
    return subprocess.run(
        ["bash", "-c", stub + "\n" + package_stage() + "\necho PACKAGE_DONE"],
        env={**os.environ, "CHROME_PRESENT": str(int(chrome_present)), "FAIL_INSTALL": str(int(fail_install))},
        capture_output=True, text=True, timeout=10,
    )


@pytest.mark.parametrize("chrome_present", [True, False])
def test_package_installs_wait_for_dpkg_lock_with_a_finite_native_timeout(chrome_present):
    result = run_package_stage(chrome_present, False)
    assert result.returncode == 0, result.stdout + result.stderr
    installs = [line for line in result.stdout.splitlines() if line.startswith("APT ") and " install " in line]
    assert len(installs) == (1 if chrome_present else 2)
    assert all("DPkg::Lock::Timeout=120" in line for line in installs)
    assert result.stdout.endswith("PACKAGE_DONE\n")


def test_package_failure_never_advances_to_bundle_or_cuts_package_lock():
    result = run_package_stage(False, True)
    assert result.returncode == 100
    assert "PACKAGE_DONE" not in result.stdout
    assert "MOCK_CURL" not in result.stdout
    assert "MOCK_RM" not in result.stdout
