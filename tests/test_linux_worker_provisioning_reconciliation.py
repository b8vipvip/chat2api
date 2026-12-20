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


def test_reconcile_stale_slot_owner_reclaims_only_when_runtime_is_fully_stopped(tmp_path, monkeypatch):
    registry = tmp_path / "workers.json"
    monkeypatch.setattr(controller, "REGISTRY", registry)
    controller._register_child("wrk_orphan", 2, "tx-03a")
    controller._register_child("wrk_other", 3, "tx-03a")
    monkeypatch.setattr(controller, "_slot_runtime_ready", lambda slot: {
        "xvfb_active": False, "chrome_active": False, "profile_process": False,
        "cdp_ready": False, "ready": False,
    })

    result = controller._reconcile_stale_slot_owner("wrk_current", 2, "tx-03a")

    assert result["reclaimed"] is True
    assert result["previous_worker_id"] == "wrk_orphan"
    assert result["profile_preserved"] is True
    payload = json.loads(registry.read_text(encoding="utf-8"))
    assert {row["worker_slot"]: row["worker_id"] for row in payload["workers"]} == {
        2: "wrk_current", 3: "wrk_other"
    }


def test_reconcile_stale_slot_owner_fails_closed_when_any_runtime_component_is_active(tmp_path, monkeypatch):
    registry = tmp_path / "workers.json"
    monkeypatch.setattr(controller, "REGISTRY", registry)
    controller._register_child("wrk_orphan", 2, "tx-03a")
    before = registry.read_text(encoding="utf-8")
    monkeypatch.setattr(controller, "_slot_runtime_ready", lambda slot: {
        "xvfb_active": False, "chrome_active": True, "profile_process": False,
        "cdp_ready": False, "ready": False,
    })

    result = controller._reconcile_stale_slot_owner("wrk_current", 2, "tx-03a")

    assert result["reclaimed"] is False
    assert result["reason"] == "slot_runtime_active"
    assert registry.read_text(encoding="utf-8") == before


def test_reconcile_stale_slot_owner_preserves_existing_chrome_profile(tmp_path, monkeypatch):
    registry = tmp_path / "workers.json"
    profile = tmp_path / "chrome-profile"
    profile.mkdir()
    (profile / "Preferences").write_text("keep-session", encoding="utf-8")
    monkeypatch.setattr(controller, "REGISTRY", registry)
    controller._register_child("wrk_orphan", 2, "tx-03a")
    monkeypatch.setattr(controller, "_slot_runtime_ready", lambda slot: {
        "xvfb_active": False, "chrome_active": False, "profile_process": False,
        "cdp_ready": False, "ready": False,
    })

    controller._reconcile_stale_slot_owner("wrk_current", 2, "tx-03a")

    assert (profile / "Preferences").read_text(encoding="utf-8") == "keep-session"


def test_admin_provisioning_keeps_uncertain_worker_identity_and_serializes_per_device():
    source = (Path(__file__).resolve().parents[1] / "app" / "linux_worker_device_authority_v124_patch.py").read_text(encoding="utf-8")
    route = source.split('@app.post("/api/admin/linux-devices/{device_id}/workers")', 1)[1]
    route = route.split("\n    @app.", 1)[0]

    assert "device_worker_locks.setdefault(device_id, asyncio.Lock())" in route
    assert 'auth.reserve("linux:" + device_id' in route
    route = (Path(__file__).resolve().parents[1] / "app" / "worker_authorization.py").read_text(encoding="utf-8")
    assert 'in {"provisioning", "provisioning_unknown"}' in route
    assert '"provision_state": "provisioning_unknown"' in route
    assert '"provision_state": "provisioned"' in route
    assert "_delete_worker(workers, child_id)" not in route
    assert "self.retry_at[controller_id]" in route


def test_missing_registry_is_a_valid_empty_first_boot_state(tmp_path, monkeypatch):
    registry = tmp_path / "workers.json"
    monkeypatch.setattr(controller, "REGISTRY", registry)
    assert controller._registry_rows() == []


@pytest.mark.parametrize("raw", [
    "{truncated",
    '{"revision": 127}',
    '{"revision": 127, "workers": [null]}',
    '{"revision": 127, "workers": [{"worker_id": "wrk_bad", "worker_slot": 1}]}',
    '{"revision": 127, "workers": [{"worker_id": "wrk_same", "worker_slot": 2}, {"worker_id": "wrk_same", "worker_slot": 3}]}',
    '{"revision": 127, "workers": [{"worker_id": "wrk_a", "worker_slot": 2}, {"worker_id": "wrk_b", "worker_slot": 2}]}',
])
def test_corrupt_registry_fails_closed_without_overwriting_original(tmp_path, monkeypatch, raw):
    registry = tmp_path / "workers.json"
    registry.write_text(raw, encoding="utf-8")
    monkeypatch.setattr(controller, "REGISTRY", registry)

    with pytest.raises(ValueError):
        controller._registry_rows()
    with pytest.raises(ValueError):
        controller._register_child("wrk_new", 4, "new-device")

    assert registry.read_text(encoding="utf-8") == raw


def test_registry_permission_or_io_error_does_not_become_empty(tmp_path, monkeypatch):
    registry = tmp_path / "workers.json"
    monkeypatch.setattr(controller, "REGISTRY", registry)

    def denied(*args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_text", denied)
    with pytest.raises(PermissionError):
        controller._registry_rows()
