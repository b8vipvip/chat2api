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


def test_stopped_slot_still_needs_server_authorization_before_reuse(tmp_path, monkeypatch):
    registry = tmp_path / "workers.json"
    monkeypatch.setattr(controller, "REGISTRY", registry)
    controller._register_child("wrk_orphan", 2, "tx-03a")
    controller._register_child("wrk_other", 3, "tx-03a")
    monkeypatch.setattr(controller, "_slot_runtime_ready", lambda slot: {
        "xvfb_active": False, "chrome_active": False, "profile_process": False,
        "cdp_ready": False, "ready": False,
    })

    result = controller._reconcile_stale_slot_owner("wrk_current", 2, "tx-03a")

    assert result["reclaimed"] is False
    assert result["previous_worker_id"] == "wrk_orphan"
    assert result["reason"] == "slot_owner_confirmation_required"
    payload = json.loads(registry.read_text(encoding="utf-8"))
    assert {row["worker_slot"]: row["worker_id"] for row in payload["workers"]} == {
        2: "wrk_orphan", 3: "wrk_other"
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

    monkeypatch.setattr(controller, "_slot_layout", lambda slot: {"profile": str(profile)})
    monkeypatch.setattr(controller, "_run_helper", lambda *a, **kw: pytest.fail("unapproved helper call"))
    result = controller._execute({"worker_id": "wrk_controller"},
                                 {"worker_id": "wrk_controller", "worker_slot": 1},
                                 "provision_worker", {"worker_id": "wrk_current", "worker_slot": 2})
    assert result["error"] == "worker_slot_already_owned"
    assert result["worker_id"] == "wrk_orphan"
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



def test_remove_worker_slot_requires_server_authorized_exact_orphan_identity(tmp_path, monkeypatch):
    from subprocess import CompletedProcess

    registry = tmp_path / "workers.json"
    monkeypatch.setattr(controller, "REGISTRY", registry)
    controller._register_child("wrk_orphan", 2, "tx-03a")
    monkeypatch.setattr(controller, "_run_helper", lambda *args, **kwargs: CompletedProcess(
        args[0] if args else [], 0, '{"ok":true,"slot":2,"removed":["chrome_unit","xvfb_unit","chrome_profile"]}\n', ""
    ))
    monkeypatch.setattr(controller, "_slot_runtime_ready", lambda slot: {
        "xvfb_active": False, "chrome_active": False, "profile_process": False,
        "cdp_ready": False, "cdp_browser": "",
    })
    profile = controller.Path(controller._slot_layout(2)["profile"])
    monkeypatch.setattr(controller.Path, "exists", lambda self: False if str(self) == str(profile) else False)
    monkeypatch.setattr(controller, "_load_remote_modules", lambda slot: (None, None))

    target = {"worker_id": "wrk_controller", "worker_slot": 1, "device_name": "tx-03a"}
    result = controller._execute(
        {"worker_id": "wrk_controller"}, target, "remove_worker_slot",
        {"worker_id": "wrk_new", "worker_slot": 2, "expected_previous_worker_id": "wrk_orphan"},
    )

    assert result["ok"] is True
    assert result["orphan_owner_removed"] is True
    assert result["previous_worker_id"] == "wrk_orphan"
    assert controller._registry_rows() == []


def test_remove_worker_slot_refuses_unapproved_or_changed_orphan_identity(tmp_path, monkeypatch):
    registry = tmp_path / "workers.json"
    monkeypatch.setattr(controller, "REGISTRY", registry)
    controller._register_child("wrk_orphan", 2, "tx-03a")
    called = []
    monkeypatch.setattr(controller, "_run_helper", lambda *args, **kwargs: called.append(args))
    target = {"worker_id": "wrk_controller", "worker_slot": 1, "device_name": "tx-03a"}

    result = controller._execute(
        {"worker_id": "wrk_controller"}, target, "remove_worker_slot",
        {"worker_id": "wrk_new", "worker_slot": 2, "expected_previous_worker_id": "wrk_someone_else"},
    )

    assert result["ok"] is False
    assert result["error"] == "worker_slot_owned_by_another_identity"
    assert called == []
    assert controller._registry_rows()[0]["worker_id"] == "wrk_orphan"


def test_worker_authorization_reclaims_only_server_proven_orphan_slots_and_reports_progress():
    source = (Path(__file__).resolve().parents[1] / "app" / "worker_authorization.py").read_text(encoding="utf-8")
    assert "orphan_slot_owner_is_reclaimable" in source
    assert '"expected_previous_worker_id": previous_id' in source
    assert '"provision_stage": "reconciling_orphan_slot"' in source
    assert '"provision_stage": "waiting_extension_binding"' in source
    assert '"provision_stage": "retry_wait"' in source



def test_server_authorization_only_reclaims_missing_or_revoked_exact_same_device_slot():
    from types import SimpleNamespace
    from app.worker_authorization import WorkerAuthorizations

    auth = WorkerAuthorizations.__new__(WorkerAuthorizations)
    auth.store = SimpleNamespace(data={"workers": {}})
    auth.app = SimpleNamespace(state=SimpleNamespace(
        worker_sockets={},
        registry=SimpleNamespace(clients={}),
    ))

    assert auth.orphan_slot_owner_is_reclaimable("wrk_missing", "device_a", "wrk_primary", 2)
    auth.app.state.worker_sockets["wrk_missing"] = object()
    assert not auth.orphan_slot_owner_is_reclaimable("wrk_missing", "device_a", "wrk_primary", 2)
    auth.app.state.worker_sockets.clear()
    assert not auth.orphan_slot_owner_is_reclaimable("wrk_primary", "device_a", "wrk_primary", 2)
    assert not auth.orphan_slot_owner_is_reclaimable("wrk_missing", "device_a", "wrk_primary", 1)

    auth.store.data["workers"]["wrk_live"] = {
        "worker_id": "wrk_live",
        "metadata": {
            "device_id_v124": "device_a",
            "controller_worker_id": "wrk_primary",
            "worker_slot": 2,
        },
    }
    assert not auth.orphan_slot_owner_is_reclaimable("wrk_live", "device_a", "wrk_primary", 2)

    auth.store.data["workers"]["wrk_revoked"] = {
        "worker_id": "wrk_revoked",
        "revoked_at": "2026-12-20T00:00:00Z",
        "metadata": {
            "device_id_v124": "device_a",
            "controller_worker_id": "wrk_primary",
            "worker_slot": 2,
        },
    }
    assert auth.orphan_slot_owner_is_reclaimable("wrk_revoked", "device_a", "wrk_primary", 2)
    assert not auth.orphan_slot_owner_is_reclaimable("wrk_revoked", "device_b", "wrk_primary", 2)
    assert not auth.orphan_slot_owner_is_reclaimable("wrk_revoked", "device_a", "wrk_other", 2)
    assert not auth.orphan_slot_owner_is_reclaimable("wrk_revoked", "device_a", "wrk_primary", 3)

    auth.app.state.worker_sockets["wrk_revoked"] = object()
    assert not auth.orphan_slot_owner_is_reclaimable("wrk_revoked", "device_a", "wrk_primary", 2)
    auth.app.state.worker_sockets.clear()
    auth.app.state.registry.clients["ext_stale"] = SimpleNamespace(metadata={"linux_worker_id": "wrk_revoked"})
    assert not auth.orphan_slot_owner_is_reclaimable("wrk_revoked", "device_a", "wrk_primary", 2)


def test_delayed_orphan_cleanup_never_deletes_the_replacement(tmp_path, monkeypatch):
    monkeypatch.setattr(controller, "REGISTRY", tmp_path / "workers.json")
    controller._register_child("wrk_new", 2, "device")
    monkeypatch.setattr(controller, "_run_helper", lambda *a, **kw: pytest.fail("stale cleanup ran"))
    result = controller._execute({"worker_id": "wrk_controller"},
                                 {"worker_id": "wrk_controller", "worker_slot": 1},
                                 "remove_worker_slot", {"worker_id": "wrk_new", "worker_slot": 2,
                                                        "expected_previous_worker_id": "wrk_old"})
    assert result["error"] == "orphan_worker_owner_changed"
    assert controller._registry_rows()[0]["worker_id"] == "wrk_new"


def test_wrong_helper_slot_keeps_registry(tmp_path, monkeypatch):
    from subprocess import CompletedProcess

    monkeypatch.setattr(controller, "REGISTRY", tmp_path / "workers.json")
    controller._register_child("wrk_target", 2, "device")
    monkeypatch.setattr(controller, "_run_helper", lambda *a, **kw: CompletedProcess(
        [], 0, '{"ok":true,"slot":3}', ""))
    result = controller._execute({"worker_id": "wrk_controller"},
                                 {"worker_id": "wrk_controller", "worker_slot": 1},
                                 "remove_worker_slot", {"worker_id": "wrk_target", "worker_slot": 2})
    assert result["error"] == "worker_host_removal_unconfirmed"
    assert controller._registry_rows()[0]["worker_id"] == "wrk_target"


def test_server_owns_provisioning_progress_across_heartbeats(tmp_path):
    from app.linux_workers import LinuxWorkerStore

    store = LinuxWorkerStore(tmp_path)
    progress = {"provision_state": "provisioning_unknown", "provision_stage": "retry_wait",
                "provision_stage_updated_at": 123, "provision_last_error": "worker_provision_timeout"}
    store.data["workers"]["wrk_child"] = {"worker_id": "wrk_child", "metadata": progress.copy()}
    store.heartbeat("wrk_child", {"metadata": {k: "forged" for k in progress}})
    assert all(store.data["workers"]["wrk_child"]["metadata"][k] == v for k, v in progress.items())


def test_slot_locks_use_same_root_managed_directory_inside_agent_sandbox():
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    helper = (scripts / "linux_worker_device_controller_helper.sh").read_text()
    bootstrap = (scripts / "bootstrap_linux_worker.sh").read_text()
    assert "ProtectSystem=strict" in bootstrap and "ReadWritePaths=/etc/chat2api-worker " in bootstrap
    assert "install -d -o root -g root -m 700 /etc/chat2api-worker/.slot-locks" in helper
    for var in ("SLOT", "slot"):
        assert "/etc/chat2api-worker/.slot-locks/chat2api-worker-slot-${" + var + "}.lock" in helper
    assert "/run/lock/chat2api-worker-slot-" not in helper
