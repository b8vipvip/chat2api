from __future__ import annotations

from types import SimpleNamespace

from scripts.linux_worker_device_controller import _websocket_failure_details


def test_invalid_status_reports_http_response_without_url_secrets() -> None:
    response = SimpleNamespace(
        status_code=403,
        reason_phrase="Forbidden",
        headers={"Server": "nginx", "Content-Type": "text/html"},
    )
    exc = RuntimeError("handshake rejected")
    exc.response = response  # type: ignore[attr-defined]

    result = _websocket_failure_details(
        exc, "wss://worker.example.test/api/workers/connect?token=do-not-log"
    )

    assert result["error_type"] == "RuntimeError"
    assert result["http_status"] == 403
    assert result["http_reason"] == "Forbidden"
    assert result["server"] == "nginx"
    assert result["content_type"] == "text/html"
    assert result["host"] == "worker.example.test"
    assert result["path"] == "/api/workers/connect"
    assert "token" not in str(result)
    assert "do-not-log" not in str(result)


def test_network_failure_without_http_response_is_still_classified() -> None:
    result = _websocket_failure_details(
        ConnectionRefusedError("connection refused"),
        "wss://worker.example.test/api/workers/connect",
    )

    assert result["error_type"] == "ConnectionRefusedError"
    assert result["http_status"] is None
    assert result["host"] == "worker.example.test"
