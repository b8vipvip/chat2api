from __future__ import annotations

from pathlib import Path

from app.linux_worker_diagnostics_patch import (
    _safe_generation_backend_health,
    _safe_live_proxy_probe,
)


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
    })
    assert result is not None
    assert result["ready"] is False
    assert result["fresh"] is True
    assert result["probes"] == []


def test_live_proxy_probe_sanitizes_and_reports_failed_routes() -> None:
    result = _safe_live_proxy_probe({
        "ok": False,
        "generation_backend_ready": False,
        "http_status": "000",
        "error": "generation_backend_connectivity_test_failed",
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
    assert result["ok"] is False
    assert result["failed_probes"] == ["conversation_route"]
    assert [item["name"] for item in result["probes"]] == ["conversation_route", "sentinel_route"]
    assert "url" not in result["probes"][0]
    assert "authorization" not in result["probes"][0]


def test_worker_diagnostic_export_runs_existing_test_proxy_and_adds_probe_json() -> None:
    source = read("app/linux_worker_diagnostics_patch.py")
    assert 'worker_id, "test_proxy", {}, wait=True, timeout=40' in source
    assert "_safe_live_proxy_probe(probe_result)" in source
    assert '"worker-generation-proxy-probe.json"' in source
    assert '"worker_generation_backend_health": worker_generation_health' in source
    assert '"worker_generation_backend_live_probe": live_proxy_probe' in source


def test_generation_backend_routing_reports_probe_details_when_available() -> None:
    source = read("app/generation_backend_routing_patch.py")
    assert '"failed_probes": failed_probes' in source
    assert "Failed probes:" in source
    assert "curl=" in source
