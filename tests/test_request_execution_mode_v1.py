from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

import app.main as main_module
import app.web_chat_identity_v1 as web_chat_identity
from app.api_keys import ApiPrincipal
from app.config import Settings
from app.main import create_app
from app.v7_patch import install_v7_patch
from app.v8_patch import install_v8_patch
from app.voice_patch import install_voice_patch


def _app(tmp_path: Path):
    app = create_app(Settings(
        CHAT2API_API_KEY="mode-history-master-key",
        CHAT2API_PAIRING_CODE="mode-history-pair-code",
        CHAT2API_PUBLIC_URL="https://chat2api.example.test",
        CHAT2API_DATA_DIR=tmp_path,
        CHAT2API_REQUEST_TIMEOUT_SECONDS=10,
        CHAT2API_DESKTOP_WAKE_TIMEOUT_SECONDS=2,
    ))
    install_voice_patch(app)
    install_v7_patch(app)
    install_v8_patch(app)
    return app


def test_mode1_web_chat_and_mode2_api_ingress_are_stamped_from_real_entrypoints(tmp_path, monkeypatch):
    app = _app(tmp_path)
    monkeypatch.setattr(main_module, "same_origin_admin_request", lambda request: True)

    async def resolve_principal(request, requested_user_key_id=None):
        return (
            {"user_id": "user-mode1", "enabled": True, "is_guest": False},
            ApiPrincipal(
                key_id="shared-mode1-key", name="Web Chat",
                kind="web_chat", scopes=("chat", "models"),
            ),
        )

    monkeypatch.setattr(web_chat_identity, "resolve_web_chat_principal", resolve_principal)
    monkeypatch.setattr(
        web_chat_identity, "web_chat_model_decision",
        lambda request_app, principal, model: {"allowed": True, "model": model},
    )

    async def mode1_adapter(body, request, client_id, request_id, principal):
        await request.app.state.telemetry.upsert({
            "request_id": "req_mode1_history_probe_123456",
            "status": "running",
            "web_chat_mode": True,
            "auth_kind": principal.kind,
        })
        return JSONResponse({"ok": True})

    app.state.chat_completions_adapter = mode1_adapter

    @app.get("/v1/_request_mode_history_probe")
    async def mode2_probe(request: Request):
        await request.app.state.telemetry.upsert({
            "request_id": "req_mode2_history_probe_123456",
            "status": "running",
            "auth_kind": "managed",
        })
        return {"ok": True}

    with TestClient(app) as client:
        mode1 = client.post("/api/user/chat/completions", json={
            "model": "gpt-6",
            "messages": [{"role": "user", "content": "hello"}],
        })
        assert mode1.status_code == 200, mode1.text
        mode2 = client.get("/v1/_request_mode_history_probe")
        assert mode2.status_code == 200, mode2.text

        store = client.app.state.telemetry
        assert store.get("req_mode1_history_probe_123456")["execution_mode"] == "mode1"
        assert store.get("req_mode2_history_probe_123456")["execution_mode"] == "mode2"


def test_legacy_mode_inference_uses_only_unambiguous_v1_request_types():
    from app.telemetry import request_execution_mode_value

    assert request_execution_mode_value({"request_type": "responses"}) == "mode2"
    assert request_execution_mode_value({"request_type": "image_generation"}) == "mode2"
    assert request_execution_mode_value({"request_type": "text"}) == "unknown"
    assert request_execution_mode_value({"web_chat_mode": True, "request_type": "text"}) == "mode1"


def test_mode_filter_matches_table_and_batch_log_export_and_keeps_legacy_unknown(tmp_path, monkeypatch):
    app = _app(tmp_path)
    monkeypatch.setattr(main_module, "same_origin_admin_request", lambda request: True)

    async def resolve_principal(request, requested_user_key_id=None):
        return (
            {"user_id": "user-mode1", "enabled": True, "is_guest": False},
            ApiPrincipal(
                key_id="shared-mode1-key", name="Web Chat",
                kind="web_chat", scopes=("chat", "models"),
            ),
        )

    monkeypatch.setattr(web_chat_identity, "resolve_web_chat_principal", resolve_principal)
    monkeypatch.setattr(
        web_chat_identity, "web_chat_model_decision",
        lambda request_app, principal, model: {"allowed": True, "model": model},
    )

    async def mode1_adapter(body, request, client_id, request_id, principal):
        await request.app.state.telemetry.upsert({
            "request_id": "req_mode1_export_probe_123456",
            "status": "completed",
            "web_chat_mode": True,
            "auth_kind": principal.kind,
            "requested_model": body.model,
            "response_text": "mode1 answer",
        })
        return JSONResponse({"ok": True})

    app.state.chat_completions_adapter = mode1_adapter

    @app.get("/v1/_request_mode_export_probe")
    async def mode2_probe(request: Request):
        await request.app.state.telemetry.upsert({
            "request_id": "req_mode2_export_probe_123456",
            "status": "completed",
            "auth_kind": "managed",
            "requested_model": "gpt-6",
            "response_text": "mode2 answer",
        })
        return {"ok": True}

    headers = {"Authorization": "Bearer mode-history-master-key"}
    with TestClient(app) as client:
        mode1 = client.post("/api/user/chat/completions", json={
            "model": "gpt-6",
            "messages": [{"role": "user", "content": "mode one"}],
        })
        assert mode1.status_code == 200, mode1.text
        mode2 = client.get("/v1/_request_mode_export_probe")
        assert mode2.status_code == 200, mode2.text
        # An unmarked historical row is deliberately not guessed to be Mode 2.
        legacy = {
            "request_id": "req_legacy_unknown_mode_123456",
            "status": "completed",
            "requested_model": "gpt-6",
        }
        # Load the legacy shape through the retained archive, not a cache
        # mutation that bypasses the storage read used by both API routes.
        with client.app.state.telemetry.path.open("a", encoding="utf-8") as history:
            history.write(json.dumps(legacy) + "\n")

        for mode, expected_id in (
            ("mode1", "req_mode1_export_probe_123456"),
            ("mode2", "req_mode2_export_probe_123456"),
            ("unknown", "req_legacy_unknown_mode_123456"),
        ):
            listed = client.get(
                "/api/admin/requests",
                params={"execution_mode": mode, "limit": 100},
                headers=headers,
            )
            assert listed.status_code == 200, listed.text
            rows = listed.json()["data"]
            assert [row["request_id"] for row in rows] == [expected_id]
            assert rows[0]["execution_mode"] == mode
            assert listed.json()["applied_filters"]["execution_mode"] == mode

        exported = client.get(
            "/api/admin/requests/logs/batch",
            params={"execution_mode": "mode1"},
            headers=headers,
        )
        assert exported.status_code == 200, exported.text
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            manifest = json.loads(archive.read("index.json"))
            assert manifest["filters"]["execution_mode"] == "mode1"
            assert manifest["requests"][0]["execution_mode"] == "mode1"
            report = json.loads(archive.read(manifest["requests"][0]["filename"]))
            assert report["request"]["execution_mode"] == "mode1"
