import json
from pathlib import Path

import pytest

from scripts import linux_worker_device_controller as controller


def test_register_child_is_idempotent_for_same_worker_and_slot(tmp_path, monkeypatch):
    registry = tmp_path / "workers.json"
    monkeypatch.setattr(controller, "REGISTRY", registry)

    controller._register_child("wrk_same", 2, "tx-03a")
    controller._register_child("wrk_same", 2, "tx-03a-renamed")

    payload = json.loads(registry.read_text(encoding="utf-8"))
    assert payload["workers"] == [
        {"worker_id": "wrk_same", "worker_slot": 2, "device_name": "tx-03a-renamed"}
    ]


def test_register_child_never_replaces_another_worker_in_the_same_slot(tmp_path, monkeypatch):
    registry = tmp_path / "workers.json"
    monkeypatch.setattr(controller, "REGISTRY", registry)

    controller._register_child("wrk_original", 2, "tx-03a")
    before = registry.read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="worker_slot_already_owned"):
        controller._register_child("wrk_duplicate", 2, "tx-03a")

    assert registry.read_text(encoding="utf-8") == before


def test_register_child_rejects_moving_an_existing_worker_to_another_slot(tmp_path, monkeypatch):
    registry = tmp_path / "workers.json"
    monkeypatch.setattr(controller, "REGISTRY", registry)

    controller._register_child("wrk_original", 2, "tx-03a")
    before = registry.read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="worker_identity_slot_conflict"):
        controller._register_child("wrk_original", 3, "tx-03a")

    assert registry.read_text(encoding="utf-8") == before


def test_admin_provisioning_keeps_uncertain_worker_identity_and_serializes_per_device():
    source = (Path(__file__).resolve().parents[1] / "app" / "linux_worker_device_authority_v124_patch.py").read_text(encoding="utf-8")
    route = source.split('@app.post("/api/admin/linux-devices/{device_id}/workers")', 1)[1]
    route = route.split("\n    @app.", 1)[0]

    assert "device_worker_locks.setdefault(device_id, asyncio.Lock())" in route
    assert 'in {"provisioning", "provisioning_unknown"}' in route
    assert '"provision_state": "provisioning_unknown"' in route
    assert '"provision_state": "provisioned"' in route
    assert "_delete_worker(workers, child_id)" not in route
    assert "已保留原 Worker 身份" in route
