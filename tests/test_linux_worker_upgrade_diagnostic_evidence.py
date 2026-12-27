from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/linux_worker_diagnostics.sh"


def _run(tmp_path: Path, state: Path, *, failed_sample=False):
    source = SCRIPT.read_text(encoding="utf-8")
    start = source.index("run_upgrade_execution_evidence() {")
    end = source.index("run_extension_runtime_probe() {", start)
    assert source.rstrip().endswith("run_upgrade_execution_evidence")
    assert source.index("===== recent journal") < source.rindex("run_upgrade_execution_evidence")
    command_dir = tmp_path / "commands"
    command_dir.mkdir(exist_ok=True)
    systemctl = command_dir / "systemctl"
    systemctl.write_text(
        "#!/bin/bash\n"
        + ("exit 1\n" if failed_sample else
           "test \"$*\" = 'list-units --all --plain --no-legend --no-pager chat2api-worker-upgrade-*' || exit 99\n"
           "printf '%s\\n' 'chat2api-worker-upgrade-1798298277-3367827.service loaded active running arbitrary-private-text' "
           "'unrelated.service loaded active running arbitrary-private-text' "
           "'chat2api-worker-upgrade-2-3.service loaded active arbitrary-private-text'\n"),
        encoding="utf-8",
    )
    systemctl.chmod(0o755)
    env = {**os.environ, "STATE_DIR": str(state),
           "PATH": str(command_dir) + ":" + os.environ["PATH"]}
    result = subprocess.run(
        ["bash", "-c", source[start:end] + "\nrun_upgrade_execution_evidence"],
        capture_output=True, text=True, timeout=10, env=env,
    )
    assert result.returncode == 0, result.stderr
    assert "arbitrary-private-text" not in result.stdout
    return dict(line.split("=", 1) for line in result.stdout.splitlines() if line.startswith("upgrade_evidence_"))


@pytest.mark.skipif(os.name != "posix" or not shutil.which("bash"), reason="Linux diagnostic shell")
def test_upgrade_evidence_reports_only_fixed_local_metadata_and_current_unit(tmp_path: Path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "upgrade-state.json").write_text(json.dumps({
        "state": "succeeded", "stage": "complete", "percent": 100,
        "updated_at": "2026-12-26T15:18:22Z",
        "message": "arbitrary-private-text",
        "worker_token": "arbitrary-private-text",
    }), encoding="utf-8")
    (state / "upgrade.log").write_text("arbitrary-private-text", encoding="utf-8")
    observed = _run(tmp_path, state)
    assert json.loads(observed["upgrade_evidence_receipt"]) == {
        "status": "present", "state": "succeeded", "stage": "complete", "percent": 100,
        "updated_at": "2026-12-26T15:18:22Z",
        "evidence": "local-last-receipt-not-attempt-correlated",
    }
    assert json.loads(observed["upgrade_evidence_log_metadata"])["bytes"] == len("arbitrary-private-text")
    assert observed["upgrade_evidence_unit_sample"] == "available"
    assert observed["upgrade_evidence_unit"] == "chat2api-worker-upgrade-1798298277-3367827.service loaded active running"
    server = (ROOT / "app/linux_worker_diagnostics_patch.py").read_text(encoding="utf-8")
    assert '"worker-upgrade-evidence.log": ("upgrade_evidence_",)' in server


@pytest.mark.skipif(os.name != "posix" or not shutil.which("bash"), reason="Linux diagnostic shell")
def test_upgrade_evidence_rejects_symlink_oversize_and_invalid_record(tmp_path: Path):
    state = tmp_path / "state"
    state.mkdir()
    secret = tmp_path / "private-fixture"
    secret.write_text("arbitrary-private-text", encoding="utf-8")
    receipt = state / "upgrade-state.json"
    receipt.symlink_to(secret)
    (state / "upgrade.log").symlink_to(secret)
    observed = _run(tmp_path, state, failed_sample=True)
    assert json.loads(observed["upgrade_evidence_receipt"])["status"] == "unavailable"
    assert json.loads(observed["upgrade_evidence_log_metadata"])["status"] == "not-regular"
    assert observed["upgrade_evidence_unit_sample"] == "unavailable"
    receipt.unlink()
    receipt.write_text("x" * 9000, encoding="utf-8")
    assert json.loads(_run(tmp_path, state)["upgrade_evidence_receipt"])["status"] == "invalid"
    receipt.write_text(json.dumps({"state": "succeeded", "stage": "arbitrary-private-text",
                                   "percent": 100, "updated_at": "2026-12-26T15:18:22Z"}),
                       encoding="utf-8")
    assert json.loads(_run(tmp_path, state)["upgrade_evidence_receipt"])["status"] == "invalid"
