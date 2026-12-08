from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.control_plane_v1_patch import install_control_plane_v1
from app.main import create_app
from app.model_entitlement_v1_patch import install_model_entitlements
from app.tenant_membership import TenantMembershipStore
from app.user_console_v104_patch import install_user_console_v104_patch
from app.web_chat_integration_v1 import install_web_chat_features_v1


def test_web_chat_model_list_uses_available_models_and_labels_default_mapping(tmp_path: Path):
    app = create_app(Settings(CHAT2API_DATA_DIR=str(tmp_path)))
    install_control_plane_v1(app)
    app.state.control_plane.update_client({"web_chat_enabled": True})
    install_user_console_v104_patch(app)
    install_web_chat_features_v1(app)
    shared_public, _shared_token = asyncio.run(app.state.api_keys.create("web-chat-shared"))
    app.state.control_plane.update_client({"api_key_id": shared_public["key_id"]})

    async def available_models():
        return {
            "available_models": [
                {"id": "default", "label": "默认模型（实际型号不可见）", "is_default_only": True},
                {"id": "gpt-5.5", "label": "gpt-5.5"},
                {"id": "gpt-5.4", "label": "gpt-5.4"},
                {"id": "gpt-image", "label": "ChatGPT Images browser route"},
            ],
            "available_models_default_mapping": "gpt-5.6-sol",
        }

    app.state.worker_model_tasks_v147_snapshot = available_models
    app.state.worker_text_model_management_v146_snapshot = lambda: {"disabled": ["gpt-5.4"]}
    with TestClient(app) as client:
        registered = client.post("/api/user/register", json={
            "email": "model-catalog@example.com",
            "password": "web-chat-password-123",
        })
        assert registered.status_code == 200, registered.text

        response = client.get("/api/user/chat/models")
        assert response.status_code == 200, response.text
        rows = response.json()["data"]
        ids = [row["id"] for row in rows]
        assert ids == ["default", "gpt-5.5"]
        default = rows[0]
        assert default["label"] == "gpt-5.6-sol"
        assert default["mapped_model_id"] == "gpt-5.6-sol"
        assert "gpt-image" not in ids



def test_web_chat_admin_projection_does_not_restore_denied_models(tmp_path: Path):
    app = create_app(Settings(CHAT2API_DATA_DIR=str(tmp_path)))
    install_control_plane_v1(app)
    app.state.control_plane.update_client({"web_chat_enabled": True})
    install_user_console_v104_patch(app)
    app.state.tenant_memberships = TenantMembershipStore(tmp_path)
    install_model_entitlements(app)
    install_web_chat_features_v1(app)
    shared, _ = asyncio.run(app.state.api_keys.create("web-chat-shared"))
    app.state.control_plane.update_client({"api_key_id": shared["key_id"]})

    async def available_models():
        return {
            "available_models": [
                {"id": "default"},
                {"id": "gpt-5.5"},
                {"id": "gpt-5.6-sol"},
                {"id": "gpt-6-sol"},
            ],
            "available_models_default_mapping": "gpt-5.6-sol",
        }

    app.state.worker_model_tasks_v147_snapshot = available_models
    disabled = []
    app.state.worker_text_model_management_v146_snapshot = lambda: {
        "disabled": disabled,
        "legacy_minimum_model": "gpt-5.6-sol",
    }
    # Stub only the downstream adapter. If an invalid request reaches it,
    # the admission assertion below fails; model policies are real.
    from fastapi.responses import JSONResponse
    dispatched = []

    async def adapter(body, request, client_id, request_id, principal):
        dispatched.append(body.model)
        return JSONResponse({"model": body.model})

    app.state.chat_completions_adapter = adapter
    origin = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    with TestClient(app) as client:
        registered = client.post("/api/user/register", json={
            "email": "model-entitlement@example.com",
            "password": "web-chat-password-123",
        })
        assert registered.status_code == 200, registered.text
        user_id = registered.json()["user"]["user_id"]
        store = app.state.model_entitlements

        def ids():
            response = client.get("/api/user/chat/models")
            assert response.status_code == 200, response.text
            return [row["id"] for row in response.json()["data"]]

        def send(model):
            return client.post("/api/user/chat/completions", headers=origin, json={
                "model": model,
                "messages": [{"role": "user", "content": "hello"}],
                "stream": False,
            })

        assert ids() == ["default", "gpt-5.5", "gpt-5.6-sol", "gpt-6-sol"]
        # The administrator toggle also applies to a previously cached default.
        disabled.append("gpt-5.6-sol")
        assert ids() == ["gpt-5.5", "gpt-6-sol"]
        blocked = send("default")
        assert blocked.status_code == 403, blocked.text
        assert blocked.json()["detail"]["reason"] == "admin_model_disabled"
        assert send("gpt-5.6-sol").status_code == 403
        assert dispatched == []
        disabled.clear()

        # A configured default alias is checked against its concrete mapping,
        # not rejected as an unresolved logical ID by an otherwise valid allowlist.
        store.upsert("global", "default", "allow", ["gpt-5.5", "gpt-5.6-sol", "gpt-6-sol"])
        store.upsert("key", shared["key_id"], "deny", ["gpt-5.5"])
        store.upsert("user", user_id, "deny", ["gpt-6-sol"])
        assert ids() == ["default", "gpt-5.6-sol"]
        for model in ("gpt-5.5", "gpt-6-sol"):
            response = send(model)
            assert response.status_code == 403, response.text
            assert response.json()["detail"]["code"] == "model_not_entitled"
        allowed_default = send("default")
        assert allowed_default.status_code == 200, allowed_default.text
        assert dispatched == ["default"]
        allowed = send("gpt-5.6-sol")
        assert allowed.status_code == 200, allowed.text
        assert dispatched == ["default", "gpt-5.6-sol"]

        # A deny on the mapped concrete target must also deny the logical alias.
        store.upsert("key", shared["key_id"], "deny", ["gpt-5.5", "gpt-5.6-sol"])
        assert ids() == []
        denied_default = send("default")
        assert denied_default.status_code == 403, denied_default.text
        assert denied_default.json()["detail"]["code"] == "model_not_entitled"
        assert dispatched == ["default", "gpt-5.6-sol"]


def test_web_chat_ready_page_default_survives_failed_manual_model_sync(tmp_path: Path):
    app = create_app(Settings(CHAT2API_DATA_DIR=str(tmp_path)))
    install_control_plane_v1(app)
    app.state.control_plane.update_client({"web_chat_enabled": True})
    install_user_console_v104_patch(app)
    app.state.tenant_memberships = TenantMembershipStore(tmp_path)
    install_model_entitlements(app)
    install_web_chat_features_v1(app)
    shared, _ = asyncio.run(app.state.api_keys.create("web-chat-default-route"))
    app.state.control_plane.update_client({"api_key_id": shared["key_id"]})

    sync_rows = []
    async def last_sync():
        return {
            "available_models": sync_rows,
            "available_models_default_mapping": "gpt-5.6-sol",
            "available_models_task": {"state": "failed", "completed_workers": 0, "total_workers": 1},
        }

    ready_workers = ["free-worker"]
    disabled = []
    app.state.worker_model_tasks_v147_snapshot = last_sync
    app.state.worker_text_model_management_v146_snapshot = lambda: {
        "data": [{"id": "default", "enabled": True, "routable_by": ready_workers,
                  "state": "default-unverified"}],
        "legacy_minimum_model": "gpt-5.6-sol",
        "disabled": disabled,
    }
    # A concrete-model allowlist must authorize the mapped logical default.
    app.state.model_entitlements.upsert("global", "default", "allow", ["gpt-5.6-sol"])
    from fastapi.responses import JSONResponse
    calls = []
    async def adapter(body, request, client_id, request_id, principal):
        calls.append((body.model, request.scope.get("chat2api_mode1_web_chat")))
        return JSONResponse({"model": body.model})
    app.state.chat_completions_adapter = adapter
    with TestClient(app) as client:
        registered = client.post("/api/user/register", json={
            "email": "failed-model-sync@example.com", "password": "web-chat-password-123",
        })
        assert registered.status_code == 200, registered.text
        def models():
            response = client.get("/api/user/chat/models")
            assert response.status_code == 200, response.text
            return response.json()["data"]

        rows = models()
        assert [row["id"] for row in rows] == ["default"]
        assert rows[0]["mapped_model_id"] == "gpt-5.6-sol"
        sent = client.post("/api/user/chat/completions", headers={"Origin": "http://testserver"}, json={
            "model": "default", "messages": [{"role": "user", "content": "hello"}], "stream": False,
        })
        assert sent.status_code == 200, sent.text
        assert calls == [("default", True)]
        disabled.append("gpt-5.6-sol")
        assert models() == []
        disabled.clear()
        app.state.model_entitlements.upsert("key", shared["key_id"], "deny", ["gpt-5.6-sol"])
        assert models() == []
        # An old successful sync is not proof of current readiness.
        sync_rows.append({"id": "default"})
        ready_workers.clear()
        assert models() == []


def test_production_web_chat_catalog_uses_live_concrete_models_not_sync_history(tmp_path: Path):
    app = create_app(Settings(CHAT2API_DATA_DIR=str(tmp_path)))
    install_control_plane_v1(app)
    app.state.control_plane.update_client({"web_chat_enabled": True})
    install_user_console_v104_patch(app)
    app.state.tenant_memberships = TenantMembershipStore(tmp_path)
    install_model_entitlements(app)
    install_web_chat_features_v1(app)
    shared, _ = asyncio.run(app.state.api_keys.create("web-chat-live"))
    app.state.control_plane.update_client({"api_key_id": shared["key_id"]})
    app.state.worker_text_model_management_v146_snapshot = lambda: {
        "data": [], "disabled": [], "legacy_minimum_model": "gpt-5.6-sol",
    }

    # A broken historical task store cannot suppress live picker choices.
    async def broken_sync():
        raise RuntimeError("historical model sync unavailable")
    app.state.worker_model_tasks_v147_snapshot = broken_sync
    live = [
        {"id":"gpt-6-sol","clients":["paid"],"capabilities":["text"],"selectable":True},
        {"id":"gpt-5.5","clients":[],"capabilities":["text"],"validated":True},
        {"id":"gpt-5.6-sol","clients":["free"],"capabilities":["text"],"selectable":False,"validated":False},
        {"id":"gpt-image","clients":["paid"],"capabilities":["image-generation"]},
    ]
    app.state.registry.model_catalog = lambda online_only=True: live
    with TestClient(app) as client:
        registered = client.post("/api/user/register", json={
            "email":"live-model-catalog@example.com","password":"web-chat-password-123",
        })
        assert registered.status_code == 200, registered.text
        def ids():
            response = client.get("/api/user/chat/models")
            assert response.status_code == 200, response.text
            return [row["id"] for row in response.json()["data"]]
        assert ids() == ["gpt-6-sol"]
        app.state.model_entitlements.upsert("key", shared["key_id"], "deny", ["gpt-6-sol"])
        assert ids() == []
        async def stale_sync():
            return {"available_models":[{"id":"gpt-5.5"},{"id":"gpt-6-sol"}]}
        app.state.worker_model_tasks_v147_snapshot = stale_sync
        live.clear()
        # The real registry always retains these fixed route aliases even when
        # every Worker is offline. They are not evidence of a live text model.
        live.extend([
            {"id":"default","clients":[],"capabilities":["text"]},
            {"id":"chatgpt-web","clients":[],"capabilities":["text"]},
            {"id":"gpt-image","clients":[],"capabilities":["image-generation"]},
            {"id":"gpt-live","clients":[],"capabilities":["voice-generation","text"]},
            {"id":"gpt-live-mini","clients":[],"capabilities":["voice-generation","text"]},
        ])
        # A socket can be present without a ChatGPT-ready browser/session.
        # That must behave like an unavailable Worker pool, not suppress default.
        app.state.registry.online_client_ids = lambda: ["connected-but-not-ready"]
        # No connected Workers keeps the policy-checked default alias available;
        # stale concrete picker entries are not resurrected from the sync cache.
        rows = client.get("/api/user/chat/models").json()["data"]
        assert [row["id"] for row in rows] == ["default"]
        assert rows[0]["source"] == "worker-unavailable-default"
        assert rows[0]["worker_available"] is False



def test_web_chat_page_default_follows_ready_worker_after_switch(tmp_path: Path, monkeypatch):
    from app import model_capability_routing_patch
    app = create_app(Settings(CHAT2API_DATA_DIR=str(tmp_path)))
    install_control_plane_v1(app)
    app.state.control_plane.update_client({"web_chat_enabled": True})
    install_user_console_v104_patch(app)
    install_web_chat_features_v1(app)
    shared, _ = asyncio.run(app.state.api_keys.create("web-chat-worker-switch"))
    app.state.control_plane.update_client({"api_key_id": shared["key_id"]})
    online = ["linux"]
    ready = {"linux"}
    registry = app.state.registry
    registry.online_client_ids = lambda: list(online)
    registry.model_catalog = lambda online_only=True: []
    app.state.worker_text_model_management_v146_snapshot = lambda: {
        "data": [], "disabled": [], "legacy_minimum_model": "gpt-5.6-sol",
    }
    monkeypatch.setattr(model_capability_routing_patch, "_compatible",
                        lambda registry, worker, model: worker in ready and model == "default")
    with TestClient(app) as client:
        assert client.post("/api/user/register", json={
            "email": "worker-switch@example.com", "password": "web-chat-password-123",
        }).status_code == 200

        def ids():
            response = client.get("/api/user/chat/models")
            assert response.status_code == 200, response.text
            return [row["id"] for row in response.json()["data"]]

        assert ids() == ["default"]
        online[:] = ["windows"]
        ready.clear()
        # A connected but not-yet-routable Worker is still unavailable for
        # this turn. Keep the logical default so the server can return fallback.
        response = client.get("/api/user/chat/models")
        assert response.status_code == 200, response.text
        rows = response.json()["data"]
        assert [row["id"] for row in rows] == ["default"]
        assert rows[0]["source"] == "worker-unavailable-default"
        assert rows[0]["worker_available"] is False
        ready.add("windows")
        assert ids() == ["default"]
        online.clear()
        # Offline Workers must not erase the logical model route or disable
        # Web Chat's composer; the completion endpoint returns a fallback.
        assert ids() == ["default"]
