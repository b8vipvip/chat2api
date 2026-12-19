from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app.worker_model_tasks_v147_patch import install_manual_worker_text_model_tasks_v147_patch


class Registry:
    def __init__(self):
        self.clients = {
            "ext_paid": SimpleNamespace(name="TX03", metadata={
                "model_validation_state": "discovered",
                "model_validation_revision": 145,
                "model_observed_choices": [{"id": "gpt-5.6-sol", "label": "Sol"}],
            }),
            "ext_free": SimpleNamespace(name="Free", metadata={}),
        }
        self.sent = []
        self.online = ["ext_paid", "ext_free"]
        self.fail_next_send = set()

    def online_client_ids(self):
        return list(self.online)

    def chatgpt_routing_ready(self, client_id):
        return client_id == "ext_paid"

    def supports_model(self, client_id, model_id):
        item = self.clients.get(client_id)
        metadata = getattr(item, "metadata", {}) if item else {}
        if metadata.get("model_validation_state") not in {"discovered", "validated"}:
            return False
        return any(
            isinstance(row, dict) and row.get("id") == model_id and row.get("selectable") is not False
            for row in metadata.get("model_observed_choices", [])
        )

    def client_models(self, client_id):
        return []

    def model_catalog(self, online_only=True):
        rows = []
        for client_id, item in self.clients.items():
            if online_only and not self.chatgpt_routing_ready(client_id):
                continue
            metadata = getattr(item, "metadata", {})
            if metadata.get("model_validation_state") not in {"discovered", "validated"}:
                continue
            for model in metadata.get("model_observed_choices", []):
                if isinstance(model, dict) and model.get("selectable") is not False:
                    rows.append({
                        "id": model["id"], "validated": False,
                        "source": "worker-picker-observed-unverified",
                    })
        return rows

    async def touch(self, client_id, metadata=None, *, websocket=None):
        self.clients[client_id].metadata.update(metadata or {})
        return True

    async def send(self, client_id, payload):
        if client_id in self.fail_next_send:
            self.fail_next_send.remove(client_id)
            raise RuntimeError("transient socket send failure")
        self.sent.append((client_id, payload))


def setup(tmp_path):
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)
    registry = Registry()
    app.state.registry = registry
    app.state.worker_text_model_management_v146_snapshot = lambda: {
        "disabled": [],
        "data": [{"id": "gpt-5.6-sol", "enabled": True, "custom": False}],
    }

    def guard(authorization: str | None = Header(default=None)):
        if authorization != "Bearer admin-token":
            raise HTTPException(401, "Administrator credential required")

    @app.get("/api/admin/overview", dependencies=[Depends(guard)])
    def overview():
        return {"ok": True}

    install_manual_worker_text_model_tasks_v147_patch(app)
    return app, registry, TestClient(app)


def test_manual_model_discovery_targets_all_online_and_logs_are_scoped(tmp_path):
    app, registry, client = setup(tmp_path)
    assert client.post("/api/admin/text-model-tasks/discover").status_code == 401
    auth = {"Authorization": "Bearer admin-token"}
    response = client.post("/api/admin/text-model-tasks/discover", headers=auth)
    assert response.status_code == 200
    data = response.json()
    assert set(data["workers"]) == {"ext_paid", "ext_free"}
    assert {payload["type"] for _, payload in registry.sent} == {"model.task.v147"}
    assert all(payload["task_id"] == data["id"] for _, payload in registry.sent)
    assert client.get("/api/admin/text-model-tasks", headers=auth).json()["data"][0]["id"] == data["id"]

    asyncio.run(registry.touch("ext_paid", {"model_task_report_v147": {
        "task_id": data["id"], "state": "completed", "progress": 100,
        "models": ["gpt-5.6-sol"], "logs": ["Worker picker opened", "Found Sol"],
    }}))
    task = client.get("/api/admin/text-model-tasks", headers=auth).json()["data"][0]
    assert task["workers"]["ext_paid"]["state"] == "completed"
    assert task["workers"]["ext_paid"]["models"] == ["gpt-5.6-sol"]
    snapshot = client.get("/api/admin/text-model-tasks", headers=auth).json()
    assert [row["id"] for row in snapshot["available_models"]] == ["gpt-5.6-sol"]
    assert snapshot["available_models"][0]["workers"][0]["client_id"] == "ext_paid"
    asyncio.run(registry.touch("ext_free", {"model_task_report_v147": {
        "task_id": data["id"], "state": "completed", "progress": 100,
        "models": ["default"], "logs": ["Free account default model"],
    }}))
    snapshot = client.get("/api/admin/text-model-tasks", headers=auth).json()
    assert {row["id"] for row in snapshot["available_models"]} == {"default", "gpt-5.6-sol"}
    default_row = next(row for row in snapshot["available_models"] if row["id"] == "default")
    assert default_row["is_default_only"] is True
    assert default_row["workers"][0]["client_id"] == "ext_free"
    output = client.get(f"/api/admin/text-model-tasks/{data['id']}/logs", headers=auth)
    assert output.status_code == 200
    assert "Found Sol" in output.text
    scoped = client.get(f"/api/admin/text-model-tasks/{data['id']}/logs?worker=ext_paid", headers=auth)
    assert "ext_free" not in scoped.text
    assert client.get(f"/api/admin/text-model-tasks/{data['id']}/logs").status_code == 401
    assert (tmp_path/"worker_text_model_tasks_v147.json").exists()


def test_observed_model_is_callable_before_explicit_validation(tmp_path):
    app, registry, client = setup(tmp_path)
    assert registry.supports_model("ext_paid", "gpt-5.6-sol")
    assert not registry.supports_model("ext_free", "gpt-5.6-sol")
    rows = registry.model_catalog()
    assert len(rows) == 1
    assert rows[0]["validated"] is False
    assert rows[0]["source"] == "worker-picker-observed-unverified"
    registry.clients["ext_paid"].metadata["model_validation_state"] = "pending"
    assert not registry.supports_model("ext_paid", "gpt-5.6-sol")
    assert not registry.model_catalog()
    registry.clients["ext_paid"].metadata["model_validation_state"] = "discovered"

    auth = {"Authorization": "Bearer admin-token"}
    task = client.post("/api/admin/text-models/gpt-5.6-sol/validate", headers=auth)
    assert task.status_code == 200
    assert set(task.json()["workers"]) == {"ext_paid"}
    unknown = client.post("/api/admin/text-models/gpt-6/validate", headers=auth)
    assert unknown.status_code == 409


def test_manual_only_no_automatic_model_discovery_and_unified_id_column():
    root = Path(__file__).resolve().parents[1]
    bg = (root/"chrome_extension/background_model_library_v145.js").read_text("utf-8")
    router = (root/"chrome_extension/model_routing_v2.js").read_text("utf-8")
    ui = (root/"app/admin_text_model_tasks_v147.js").read_text("utf-8")
    unified = (root/"app/admin_unified_workers_v153.js").read_text("utf-8")
    assert "model.task.v147" in bg
    assert 'schedule("worker-restart"' not in bg
    assert 'schedule("worker-connect"' not in bg
    assert 'schedule("worker-enable"' not in bg
    assert 'schedule("model-validation-retry"' not in bg
    assert "modelObservedChoices" in router
    assert "同步模型" in ui
    assert "任务记录" in ui
    assert "可用模型" in ui
    assert "modelAvailableModelsTableV147" in ui
    assert 'String(state.worker_id || "").startsWith("ext_")' in unified
    assert '(linuxBind.extension_client_id || "—（ext_ 扩展未绑定）")' in unified

    import shutil
    import subprocess
    if shutil.which("node"):
        for script in ("admin_text_model_tasks_v147.js",):
            p=root/"app"/script
            result=subprocess.run(["node","--check",str(p)],text=True,capture_output=True,timeout=20)
            assert result.returncode == 0, result.stderr
        for script in ("background_model_library_v145.js","model_routing_v2.js"):
            p=root/"chrome_extension"/script
            result=subprocess.run(["node","--check",str(p)],text=True,capture_output=True,timeout=20)
            assert result.returncode == 0, result.stderr

def test_daily_model_sync_persists_and_deduplicates(tmp_path):
    from datetime import datetime, timezone
    app, registry, client = setup(tmp_path)
    auth = {"Authorization": "Bearer admin-token"}
    endpoint = "/api/admin/text-model-sync-schedule"
    assert client.get(endpoint).status_code == 401
    assert client.patch(endpoint, headers=auth, json={"enabled": True, "time": "08:30", "utc_offset_minutes": 480}).status_code == 200
    assert client.patch(endpoint, headers=auth, json={"enabled": True, "time": "25:00", "utc_offset_minutes": 480}).status_code == 422
    before = datetime(2026, 11, 25, 0, 29, tzinfo=timezone.utc)
    due = datetime(2026, 11, 25, 0, 30, tzinfo=timezone.utc)
    asyncio.run(app.state.model_sync_schedule_tick(before))
    assert registry.sent == []
    asyncio.run(app.state.model_sync_schedule_tick(due))
    assert len(registry.sent) == 2
    assert all(payload["action"] == "sync" for _, payload in registry.sent)
    asyncio.run(app.state.model_sync_schedule_tick(due))
    assert len(registry.sent) == 2
    assert client.get(endpoint, headers=auth).json()["last_scheduled_day"] == "2026-11-25"
    app2, registry2, client2 = setup(tmp_path)
    asyncio.run(app2.state.model_sync_schedule_tick(due))
    assert registry2.sent == []
    assert client2.get(endpoint, headers=auth).json()["enabled"] is True

def test_sync_endpoint_all_online_and_duplicate_guard(tmp_path):
    app, registry, client = setup(tmp_path)
    auth = {"Authorization": "Bearer admin-token"}
    response = client.post("/api/admin/text-model-tasks/sync", headers=auth)
    assert response.status_code == 200
    assert response.json()["kind"] == "sync"
    assert set(response.json()["workers"]) == {"ext_paid", "ext_free"}
    assert client.post("/api/admin/text-model-tasks/sync", headers=auth).status_code == 409
    assert client.post("/api/admin/text-models/gpt-5.6-sol/validate", headers=auth).status_code == 409


def test_scheduler_retries_when_no_workers_online_and_expires_tasks_when_disabled(tmp_path):
    from datetime import datetime, timezone
    import time
    app, registry, client = setup(tmp_path)
    auth = {"Authorization": "Bearer admin-token"}
    endpoint = "/api/admin/text-model-sync-schedule"
    assert client.patch(endpoint, headers=auth, json={"enabled": True, "time": "08:30", "utc_offset_minutes": 480}).status_code == 200
    registry.online = []
    due = datetime(2026, 11, 25, 0, 30, tzinfo=timezone.utc)
    asyncio.run(app.state.model_sync_schedule_tick(due))
    assert client.get(endpoint, headers=auth).json()["last_scheduled_day"] == ""
    assert registry.sent == []
    registry.online = ["ext_paid"]
    registry.fail_next_send = {"ext_paid"}
    asyncio.run(app.state.model_sync_schedule_tick(due))
    assert len(registry.sent) == 1, "transient dispatch failure should be retried"
    assert client.get(endpoint, headers=auth).json()["last_scheduled_day"] == "2026-11-25"
    app.state.model_sync_tasks[0]["started_epoch"] = time.time() - 151
    assert client.patch(endpoint, headers=auth, json={"enabled": False, "time": "08:30", "utc_offset_minutes": 480}).status_code == 200
    asyncio.run(app.state.model_sync_schedule_tick(due))
    refreshed = client.get("/api/admin/text-model-tasks", headers=auth).json()["data"][0]
    assert refreshed["workers"]["ext_paid"]["state"] == "timed_out"


def test_model_task_single_flight_is_symmetric(tmp_path):
    app, registry, client = setup(tmp_path)
    auth = {"Authorization": "Bearer admin-token"}
    validation = client.post("/api/admin/text-models/gpt-5.6-sol/validate", headers=auth)
    assert validation.status_code == 200
    assert client.post("/api/admin/text-model-tasks/sync", headers=auth).status_code == 409
