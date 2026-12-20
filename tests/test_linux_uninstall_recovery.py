"""Exercise the real recovery decision and callback loop with inert host actions."""
import json
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
HELPER = (ROOT / "scripts/linux_worker_device_controller_helper.sh").read_text()
RUNNER = HELPER.split("<<'UNINSTALL'\n", 1)[1].split("\nUNINSTALL\n", 1)[0]


def test_recovery_unit_ready_before_uninstall_commit():
    bootstrap = (ROOT / "scripts/bootstrap_linux_worker.sh").read_text()
    assert "ReadWritePaths=/var/lib/chat2api-device-uninstall" in bootstrap
    assert 'local script="$receipt_dir/resume.sh"' in HELPER
    assert "ExecStart=/bin/bash /var/lib/chat2api-device-uninstall/resume.sh" in HELPER
    assert bootstrap.index("receipt.json") < bootstrap.index('set_stage "cleanup"')
    assert HELPER.index("systemctl enable chat2api-device-uninstall.service") < HELPER.index(
        "os.replace(tmp, path)") < HELPER.index("systemctl enable --now chat2api-device-uninstall.timer")
    assert RUNNER.index('touch "$receipt_dir/host-clean"') < RUNNER.index("while true; do")
    assert "systemctl reset-failed" not in RUNNER
    assert 'rm -rf --one-file-system -- "/home/chat2api/.config/chat2api-chrome-worker-' in RUNNER
    subprocess.run(["bash", "-n"], input=RUNNER, text=True, check=True)


@pytest.mark.parametrize("reply", ["<html>unavailable</html>", '{"deleted":true,"device_id":"other"}',
                                    '{"deleted":false,"device_id":"device_a"}', "offline"])
def test_restart_after_host_cleanup_retries_receipt_only(tmp_path, reply):
    receipt = tmp_path / "receipt.json"
    receipt.write_text(json.dumps({"device_id": "device_a", "completion_token": "a"*40,
                                   "server_url": "https://example.invalid"}))
    # Retain only validation, the phase guard and the callback loop. Never
    # execute real service, network, package or host deletion commands here.
    before = RUNNER.split("# Acquire every Slot lock", 1)[0]
    after = RUNNER.split('sync -f "$receipt_dir"\nfi', 1)[1].split("# Server acknowledgement", 1)[0]
    script = before.replace('/var/lib/chat2api-device-uninstall', str(tmp_path)) + """
echo teardown >> phases
touch "$receipt_dir/host-clean"
fi
curl() {
  cat > request.json
  [[ "$*" != *aaaaaaaaaa* ]] || exit 90
  [[ "$1" == "-fsS" ]] || exit 91
  [[ "$reply" != "offline" ]] || return 7
  printf '%s' "$reply"
}
sleep() { exit 42; }
""" + after + '\necho accepted >> phases\n'
    def run(response):
        return subprocess.run(["bash", "-c", 'reply="$1"\n' + script, "test", response],
                              text=True, cwd=tmp_path, timeout=5, capture_output=True)
    first = run(reply)
    assert first.returncode == 42, first.stderr
    assert (tmp_path / "host-clean").exists() and receipt.exists()
    assert json.loads((tmp_path / "request.json").read_text()) == {
        "device_id": "device_a", "completion_token": "a"*40}
    retry = run('{"deleted":true,"already_completed":true,"device_id":"device_a"}')
    assert retry.returncode == 0, retry.stderr
    assert (tmp_path / "phases").read_text().splitlines() == ["teardown", "accepted"]
