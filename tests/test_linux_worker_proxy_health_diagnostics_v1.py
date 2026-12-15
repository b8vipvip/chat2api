from __future__ import annotations

import subprocess
from pathlib import Path

from app.linux_worker_diagnostics_patch import _safe_generation_backend_health


ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_worker_health_diagnostics_keeps_only_safe_probe_fields() -> None:
    result = _safe_generation_backend_health({
        "ready": False,
        "checked_at_epoch": 1797335000,
        "age_seconds": 12,
        "fresh": True,
        "source": "linux-worker-watchdog-generation-v54",
        "probes": [
            {
                "name": "conversation_route",
                "ok": False,
                "http_status": "000",
                "curl_exit": 35,
                "connect_s": "5.001",
                "tls_s": "0.000",
                "total_s": "8.000",
                "url": "https://chatgpt.com/backend-api/f/conversation",
                "authorization": "must-not-export",
            },
            {
                "name": "sentinel_route",
                "ok": True,
                "http_status": "403",
                "curl_exit": 0,
            },
            {"name": "untrusted_probe", "ok": False, "curl_exit": 99},
        ],
    })
    assert result is not None
    assert result["ready"] is False
    assert result["fresh"] is True
    assert result["failed_probes"] == ["conversation_route"]
    assert [item["name"] for item in result["probes"]] == ["conversation_route", "sentinel_route"]
    assert "url" not in result["probes"][0]
    assert "authorization" not in result["probes"][0]


def test_watchdog_persists_probe_output_and_shell_syntax_is_valid() -> None:
    source = read("scripts/linux_worker_watchdog.sh")
    assert '--arg probe_output "${probe_output:0:4096}"' in source
    assert "'{ready:$ready,checked_at_epoch:$checked_at_epoch,source:$source,probe_output:$probe_output}'" in source
    assert 'write_generation_health true "${output}"' in source
    assert 'write_generation_health false "${output}"' in source
    result = subprocess.run(
        ["bash", "-n", str(ROOT / "scripts" / "linux_worker_watchdog.sh")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_agent_heartbeat_and_worker_download_include_probe_details() -> None:
    agent = read("scripts/linux_worker_agent_v44.py")
    diagnostics = read("app/linux_worker_diagnostics_patch.py")
    assert 'value.get("probe_output")' in agent
    assert 'parsed = _probe_line(line)' in agent
    assert '"failed_probes":' in agent
    assert "_safe_generation_backend_health" in diagnostics
    assert '"worker_generation_backend_health": worker_generation_health' in diagnostics
