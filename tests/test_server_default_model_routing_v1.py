from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app.worker_text_model_management_v146_patch import install_worker_text_model_management_v146_patch
from app.worker_model_tasks_v147_patch import install_manual_worker_text_model_tasks_v147_patch


ROOT = Path(__file__).resolve().parents[1]


class Registry:
    def __init__(self):
        self.clients = {
            "ext_paid": SimpleNamespace(name="Paid Worker", connection_enabled=True, metadata={
                "account_type": "paid",
                "extension_version": "0.22.385",
                "model_validation_state": "discovered",
                "model_validation_revision": 145,
                "model_observed_choices": [
                    {"id": "gpt-6", "label": "GPT-6", "selectable": True},
                    {"id": "gpt-6.2", "label": "GPT-6.2", "selectable": True},
                ],
            }),
        }
        self.sockets = {"ext_paid": object()}
        self.busy_clients = set()

    def online_client_ids(self):
        return list(self.sockets)

    def chatgpt_routing_ready(self, client_id):
        return client_id in self.sockets

    def generation_backend_routable(self, client_id):
        return client_id in self.sockets

    def client_models(self, client_id):
        return list(self.clients[client_id].metadata.get("models") or [])

    def supports_model(self, client_id, model_id):
        return model_id in {
            row["id"] for row in self.clients[client_id].metadata.get("model_observed_choices", [])
        }

    def model_catalog(self, online_only=True):
        rows = []
        for client_id, client in self.clients.items():
            if online_only and client_id not in self.sockets:
                continue
            for row in client.metadata.get("model_observed_choices", []):
                rows.append({
                    "id": row["id"], "object": "model", "created": 0,
                    "owned_by": "chat2api", "label": row["label"],
                    "capabilities": ["text"], "clients": [client_id],
                    "validated": False, "source": "worker-picker-observed-unverified",
                })
        rows.append({
            "id": "stale-static-model", "object": "model", "created": 0,
            "owned_by": "chat2api", "capabilities": ["text"], "clients": [],
        })
        return rows

    async def touch(self, client_id, metadata=None, *, websocket=None):
        self.clients[client_id].metadata.update(metadata or {})
        return True


def setup(tmp_path):
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)
    app.state.registry = Registry()

    def guard(authorization: str | None = Header(default=None)):
        if authorization != "Bearer admin-token":
            raise HTTPException(401, "Administrator credential required")

    @app.get("/api/admin/overview", dependencies=[Depends(guard)])
    def overview():
        return {"ok": True}

    @app.get("/v1/models")
    def public_models():
        return {"object": "list", "data": app.state.registry.model_catalog(online_only=True)}

    install_worker_text_model_management_v146_patch(app)
    install_manual_worker_text_model_tasks_v147_patch(app)
    return app, TestClient(app)


def test_model_management_is_the_public_model_allowlist_and_custom_models_are_explicit(tmp_path):
    app, client = setup(tmp_path)
    auth = {"Authorization": "Bearer admin-token"}

    before = client.get("/v1/models").json()["data"]
    assert {row["id"] for row in before} == {"gpt-6", "gpt-6.2"}

    added = client.post("/api/admin/text-models/custom", headers=auth, json={
        "model_id": "vendor-custom-chat", "label": "Vendor Custom Chat",
    })
    assert added.status_code == 200, added.text
    assert client.post("/api/admin/text-models/custom", headers=auth, json={
        "model_id": "gpt-6", "label": "Duplicate",
    }).status_code == 409

    public_ids = {row["id"] for row in client.get("/v1/models").json()["data"]}
    assert public_ids == {"gpt-6", "gpt-6.2", "vendor-custom-chat"}

    disabled = client.patch("/api/admin/text-models/vendor-custom-chat", headers=auth, json={"enabled": False})
    assert disabled.status_code == 200
    public_ids = {row["id"] for row in client.get("/v1/models").json()["data"]}
    assert public_ids == {"gpt-6", "gpt-6.2"}

    assert client.delete("/api/admin/text-models/custom/vendor-custom-chat", headers=auth).status_code == 200
    assert client.get("/api/admin/text-models/custom/vendor-custom-chat", headers=auth).status_code == 405


def test_server_default_must_be_an_enabled_discovered_model_and_is_persisted(tmp_path):
    app, client = setup(tmp_path)
    auth = {"Authorization": "Bearer admin-token"}
    response = client.patch("/api/admin/text-model-minimum", headers=auth, json={"model_id": "gpt-6"})
    assert response.status_code == 200
    assert response.json()["default_model"] == "gpt-6"
    assert client.get("/api/admin/text-models", headers=auth).json()["default_model"] == "gpt-6"

    assert client.post("/api/admin/text-models/custom", headers=auth, json={
        "model_id": "vendor-alias",
    }).status_code == 200
    invalid = client.patch("/api/admin/text-model-minimum", headers=auth, json={"model_id": "vendor-alias"})
    assert invalid.status_code == 400

    # The configured default cannot be deleted through custom-model management.
    assert client.delete("/api/admin/text-models/custom/vendor-alias", headers=auth).status_code == 200
    assert client.patch("/api/admin/text-models/gpt-6", headers=auth, json={"enabled": False}).status_code == 409
    assert client.patch("/api/admin/text-model-minimum", headers=auth, json={"model_id": "gpt-6.2"}).status_code == 200
    assert client.patch("/api/admin/text-models/gpt-6", headers=auth, json={"enabled": False}).status_code == 200


def test_server_default_authority_uses_canonical_worker_transport_id():
    from app.model_catalog import model_transport_id, normalize_concrete_model_id

    # API aliases are retained separately, but the actual ChatGPT wire request
    # must use the canonical Worker transport slug for the configured default.
    assert normalize_concrete_model_id("gpt-6-sol") == "gpt-6-sol"
    assert model_transport_id("gpt-6-sol") == "gpt-6-sol-wm"
    assert model_transport_id("gpt-6-sol") == "gpt-6-sol-wm"
    assert model_transport_id("gpt-5.6-sol") == "gpt-5.6-sol-wm"
    assert model_transport_id("vendor-custom-chat") == "vendor-custom-chat"


def test_chat_and_responses_dispatch_server_default_without_worker_picker_or_reasoning(tmp_path):
    main = (ROOT / "app/main.py").read_text("utf-8")
    responses = (ROOT / "app/responses_v108_patch.py").read_text("utf-8")
    worker = (ROOT / "chrome_extension/model_routing_v2.js").read_text("utf-8")
    model_library = (ROOT / "chrome_extension/background_model_library_v145.js").read_text("utf-8")
    admin_ui = (ROOT / "app/admin_text_model_tasks_v147.js").read_text("utf-8")
    assert '"model": "default"' in main
    assert '"_chat2api_server_routing_model": "default"' in main
    assert '"model": "default"' in responses
    assert '"_chat2api_server_routing_model": "default"' in responses
    assert '"model_authority": {' in main
    assert '"model_authority": {' in responses
    handler = worker[worker.index("handleServerMessage = async function handleDynamicModelRouting"):
                    worker.index("\n  };\n})();", worker.index("handleServerMessage = async function handleDynamicModelRouting"))]
    assert "const defaultModelRequested = true;" in handler
    assert 'let requestedReasoning = "";' in handler
    assert "selectValidatedModel(tab.id" not in handler
    assert "safeConfirmBeforeRequest" not in handler
    assert "prepareReasoning(tab.id" in handler  # Empty reasoning returns before any UI probe.
    assert 'reason:"admin-model-sync-only"' in model_library
    assert "void syncObservedChoices(forceModelDiscovery" not in worker
    assert "void syncObservedChoices(forceModelDiscovery" not in model_library
    assert '<select id="modelDefaultMappingV147">' in admin_ui
    assert '"/api/admin/text-models/custom"' in admin_ui
    assert '"/api/admin/text-models/custom/"+encodeURIComponent' in admin_ui

def test_main_world_fetch_rewrite_uses_server_authority_transport_not_external_alias():
    root = Path(__file__).resolve().parents[1]
    main_world = (root / "chrome_extension" / "model_evidence_main_v144.js").read_text(encoding="utf-8")
    router = (root / "chrome_extension" / "model_routing_v2.js").read_text(encoding="utf-8")
    assert 'const target = normalizeModel(authority?.routed_model);' in main_world
    assert 'const transport = String(authority?.transport_model || "").trim() || target;' in main_world
    assert "payload.model = chosenWire;" in main_world
    assert "request_wire_model:" in main_world
    assert 'model_selection_strategy: "server-default-no-ui"' in router
    assert "server_default_model" in router
    assert "model_authority" in router
    assert "await selectValidatedModel(tab.id, requestedModel)" not in router

