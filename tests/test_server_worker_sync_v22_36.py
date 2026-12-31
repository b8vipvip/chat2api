from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from app.linux_worker_upgrade_patch import TARGET_AGENT_VERSION
from app.linux_workers import LinuxWorkerStore
from app.runtime_contract import CHROME_BRIDGE_BUNDLE_VERSION, SERVER_RUNTIME_VERSION
from app.server_worker_sync_patch import ServerWorkerSyncCoordinator, worker_update_path

PREVIOUS = "1" * 40
TARGET = "2" * 40


def _write(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


def _worker(*, agent: str = TARGET_AGENT_VERSION, bundle: str = CHROME_BRIDGE_BUNDLE_VERSION, controller: str = "") -> dict:
    metadata = {"controller_worker_id": controller} if controller else {}
    return {"worker_id":"wrk_test","name":"ubuntu03","token_hash":"test","revoked_at":None,"created_at":"2026-08-29T00:00:00Z","last_seen_at":"2026-08-29T00:00:00Z","status":"ready","network_status":"ok","proxy_status":"connected","chatgpt_status":"ready","extension_client_id":"ext_test","extension_device_id":"device_test","hostname":"ubuntu03","platform":"linux","arch":"x86_64","os_version":"Ubuntu","agent_version":agent,"chrome_bridge_version":bundle,"metadata":metadata}


def _coordinator(tmp_path: Path, *, worker: dict, online: bool = True):
    store = LinuxWorkerStore(tmp_path)
    store.data["workers"][worker["worker_id"]] = worker
    store._save()
    calls: list[tuple[str, str]] = []
    async def send(worker_id: str, command: str, arguments: dict, *, wait: bool, timeout: float):
        calls.append((worker_id, command))
        return {"accepted": True, "result": {"ok": True, "scheduled": True, "unit": "chat2api-upgrade"}}
    controller_id = str((worker.get("metadata") or {}).get("controller_worker_id") or worker["worker_id"])
    state = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path), linux_workers=store, worker_sockets={controller_id: object()} if online else {}, send_linux_worker_command=send)
    app = SimpleNamespace(state=state)
    _write(tmp_path / "deployment.json", {"commit": TARGET, "previous_commit": PREVIOUS})
    _write(tmp_path / "admin-update-status.json", {"status": "succeeded"})
    return ServerWorkerSyncCoordinator(app), store, calls


def _decision(required: bool):
    async def value(previous: str, target: str) -> dict:
        assert previous == PREVIOUS
        assert target == TARGET
        return {"known":True,"required":required,"changed_paths":["chrome_extension/background_entry.js"] if required else ["app/playground_random_prompt_patch.py"],"worker_changed_paths":["chrome_extension/background_entry.js"] if required else [],"compare_error":"","truncated":False}
    return value


def test_worker_update_path_distinguishes_worker_payload_from_server_only_changes() -> None:
    assert worker_update_path("chrome_extension/background_entry.js")
    assert worker_update_path("scripts/linux_worker_upgrade.sh")
    assert worker_update_path("scripts/linux_extension_autoreload.sh")
    assert worker_update_path("scripts/bootstrap_linux_worker.sh")
    assert worker_update_path("scripts/native_page_diagnostic_v1.py")
    assert worker_update_path("scripts/native_page_tool_control.py")
    assert worker_update_path("app/linux_worker_upgrade_patch.py")
    assert not worker_update_path("app/playground_random_prompt_patch.py")
    assert not worker_update_path("app/admin_server_update.js")
    assert not worker_update_path("README.md")


def test_server_health_check_must_finish_before_worker_sync(tmp_path: Path) -> None:
    coordinator, _, calls = _coordinator(tmp_path, worker=_worker(bundle="0.8.7"), online=True)
    _write(tmp_path / "admin-update-status.json", {"status": "running", "stage": "health"})
    result = asyncio.run(coordinator.run_once())
    assert result["state"] == "waiting-server"
    assert calls == []


def test_stale_worker_is_upgraded_even_when_server_commit_is_server_only(tmp_path: Path) -> None:
    coordinator, store, calls = _coordinator(tmp_path, worker=_worker(bundle="0.8.7"), online=True)
    coordinator._compare_decision = _decision(False)
    result = asyncio.run(coordinator.run_once())
    assert calls == [("wrk_test", "upgrade_worker")]
    assert result["state"] == "syncing"
    assert result["scheduled"] == 1
    sync = store.data["workers"]["wrk_test"]["metadata"]["server_update_sync"]
    assert sync["state"] == "scheduled"
    assert sync["reason"] == "version-mismatch"
    assert sync["target_commit"] == TARGET


def test_current_worker_is_not_touched_for_server_only_update(tmp_path: Path) -> None:
    coordinator, _, calls = _coordinator(tmp_path, worker=_worker(), online=True)
    coordinator._compare_decision = _decision(False)
    result = asyncio.run(coordinator.run_once())
    assert calls == []
    assert result["state"] == "completed"
    assert result["up_to_date"] == 1
    assert result["worker_update_required_by_commit"] is False


def test_worker_payload_change_forces_refresh_even_when_versions_match(tmp_path: Path) -> None:
    coordinator, store, calls = _coordinator(tmp_path, worker=_worker(), online=True)
    coordinator._compare_decision = _decision(True)
    result = asyncio.run(coordinator.run_once())
    assert calls == [("wrk_test", "upgrade_worker")]
    assert result["worker_update_required_by_commit"] is True
    sync = store.data["workers"]["wrk_test"]["metadata"]["server_update_sync"]
    assert sync["reason"] == "worker-payload-changed"
    assert sync["state"] == "scheduled"


def test_offline_worker_stays_pending_and_updates_after_reconnect(tmp_path: Path) -> None:
    coordinator, store, calls = _coordinator(tmp_path, worker=_worker(bundle="0.8.7"), online=False)
    coordinator._compare_decision = _decision(False)
    first = asyncio.run(coordinator.run_once())
    assert calls == []
    assert first["pending_offline"] == 1
    assert store.data["workers"]["wrk_test"]["metadata"]["server_update_sync"]["state"] == "pending-offline"
    coordinator.app.state.worker_sockets["wrk_test"] = object()
    second = asyncio.run(coordinator.run_once())
    assert calls == [("wrk_test", "upgrade_worker")]
    assert second["scheduled"] == 1


def test_force_refresh_is_completed_only_after_upgrade_terminal_success(tmp_path: Path) -> None:
    coordinator, store, calls = _coordinator(tmp_path, worker=_worker(), online=True)
    coordinator._compare_decision = _decision(True)
    first = asyncio.run(coordinator.run_once())
    assert first["scheduled"] == 1
    assert calls == [("wrk_test", "upgrade_worker")]
    with store._lock:
        upgrade = store.data["workers"]["wrk_test"]["metadata"]["worker_upgrade"]
        upgrade["state"] = "succeeded"
        upgrade["stage"] = "completed"
        upgrade["percent"] = 100
        upgrade["completed_at"] = "2026-08-29T23:59:59Z"
        store._save()
    second = asyncio.run(coordinator.run_once())
    sync = store.data["workers"]["wrk_test"]["metadata"]["server_update_sync"]
    assert second["state"] == "completed"
    assert second["up_to_date"] == 1
    assert sync["state"] == "synced"
    assert sync["last_synced_commit"] == TARGET
    assert len(calls) == 1



def test_child_worker_update_uses_online_device_controller_socket(tmp_path: Path) -> None:
    controller_id = "wrk_controller"
    worker = _worker(bundle="0.8.7", controller=controller_id)
    coordinator, store, calls = _coordinator(tmp_path, worker=worker, online=True)
    coordinator._compare_decision = _decision(False)

    result = asyncio.run(coordinator.run_once())

    # The physical controller owns the websocket, but the command remains
    # scoped to the requested child Worker ID and its Chrome Profile.
    assert calls == [("wrk_test", "upgrade_worker")]
    assert result["scheduled"] == 1
    assert result["pending_offline"] == 0
    assert result["workers"][0]["online"] is True
    sync = store.data["workers"]["wrk_test"]["metadata"]["server_update_sync"]
    assert sync["state"] == "scheduled"


def test_child_worker_is_offline_when_its_controller_socket_is_missing(tmp_path: Path) -> None:
    controller_id = "wrk_controller"
    worker = _worker(bundle="0.8.7", controller=controller_id)
    coordinator, store, calls = _coordinator(tmp_path, worker=worker, online=False)
    coordinator._compare_decision = _decision(False)

    result = asyncio.run(coordinator.run_once())

    assert calls == []
    assert result["pending_offline"] == 1
    assert result["workers"][0]["online"] is False
    assert store.data["workers"]["wrk_test"]["metadata"]["server_update_sync"]["state"] == "pending-offline"



def test_stale_running_upgrade_is_marked_failed_and_retried(tmp_path: Path) -> None:
    coordinator, store, calls = _coordinator(tmp_path, worker=_worker(bundle="0.8.7"), online=True)
    coordinator._compare_decision = _decision(False)
    worker = store.data["workers"]["wrk_test"]
    worker["metadata"]["server_update_sync"] = {
        "target_commit": TARGET,
        "state": "running",
        "attempts": 0,
        "last_attempt_epoch": time.time() - 1800,
    }
    worker["metadata"]["worker_upgrade"] = {
        "state": "running",
        "stage": "scheduled",
        "percent": 2,
        "message": "old scheduled task",
        "started_at": "2026-12-20T08:00:00+00:00",
        "updated_at": "2026-12-20T08:00:00+00:00",
    }
    store._save()

    result = asyncio.run(coordinator.run_once())

    assert calls == [("wrk_test", "upgrade_worker")]
    assert result["scheduled"] == 1
    sync = store.data["workers"]["wrk_test"]["metadata"]["server_update_sync"]
    upgrade = store.data["workers"]["wrk_test"]["metadata"]["worker_upgrade"]
    assert sync["state"] == "scheduled"
    assert sync["attempts"] == 1
    assert upgrade["state"] == "running"
    assert upgrade["stage"] == "scheduled"


def test_fresh_running_upgrade_is_not_duplicated(tmp_path: Path) -> None:
    coordinator, store, calls = _coordinator(tmp_path, worker=_worker(bundle="0.8.7"), online=True)
    coordinator._compare_decision = _decision(False)
    now = datetime.now(timezone.utc).isoformat()
    worker = store.data["workers"]["wrk_test"]
    worker["metadata"]["server_update_sync"] = {
        "target_commit": TARGET,
        "state": "running",
        "attempts": 1,
        "last_attempt_epoch": time.time(),
    }
    worker["metadata"]["worker_upgrade"] = {
        "state": "running",
        "stage": "downloading",
        "percent": 25,
        "message": "download in progress",
        "started_at": now,
        "updated_at": now,
    }
    store._save()

    result = asyncio.run(coordinator.run_once())

    assert calls == []
    assert result["scheduled"] == 1
    assert store.data["workers"]["wrk_test"]["metadata"]["worker_upgrade"]["stage"] == "downloading"


def test_runtime_and_entry_expose_auto_sync_contract() -> None:
    assert SERVER_RUNTIME_VERSION
    assert CHROME_BRIDGE_BUNDLE_VERSION == "0.22.522"
    root = Path(__file__).resolve().parents[1]
    entry = root.joinpath("app", "entry.py").read_text(encoding="utf-8")
    runtime = root.joinpath("app", "runtime_contract.py").read_text(encoding="utf-8")
    assert "install_server_worker_sync_patch(app)" in entry
    assert entry.index("install_linux_worker_upgrade_patch(app)") < entry.index("install_server_worker_sync_patch(app)")
    assert entry.index("install_server_update_patch(app)") < entry.index("install_server_worker_sync_patch(app)")
    assert '"server_update_worker_auto_sync": True' in runtime

def test_worker_drain_timeout_is_deferred_and_retried_without_stuck_queued_state(tmp_path: Path) -> None:
    coordinator, store, calls = _coordinator(tmp_path, worker=_worker(bundle="0.8.7"), online=True)
    coordinator._compare_decision = _decision(False)

    async def send(worker_id: str, command: str, arguments: dict, *, wait: bool, timeout: float):
        calls.append((worker_id, command))
        if len(calls) == 1:
            return {
                "accepted": False,
                "result": {
                    "ok": False,
                    "error": "worker_active_requests_drain_timeout",
                    "detail": "still active",
                    "retryable": True,
                },
            }
        return {"accepted": True, "result": {"ok": True, "scheduled": True, "unit": "chat2api-upgrade"}}

    coordinator.app.state.send_linux_worker_command = send
    first = asyncio.run(coordinator.run_once())
    assert first["busy"] == 1
    assert calls == [("wrk_test", "upgrade_worker")]
    upgrade = store.data["workers"]["wrk_test"]["metadata"]["worker_upgrade"]
    assert upgrade["state"] == "queued"
    assert upgrade["stage"] == "drain-deferred"

    with store._lock:
        sync = store.data["workers"]["wrk_test"]["metadata"]["server_update_sync"]
        sync["last_attempt_epoch"] = 0
        store._save()

    second = asyncio.run(coordinator.run_once())
    assert calls == [("wrk_test", "upgrade_worker"), ("wrk_test", "upgrade_worker")]
    assert second["scheduled"] == 1
    sync = store.data["workers"]["wrk_test"]["metadata"]["server_update_sync"]
    assert sync["state"] == "scheduled"
    assert store.data["workers"]["wrk_test"]["metadata"]["worker_upgrade"]["stage"] == "scheduled"



def test_cleanup_helper_full_upgrade_when_extension_only_is_current_and_compare_unavailable(tmp_path: Path) -> None:
    """A new Chrome manifest alone must not hide an old controller helper."""
    coordinator, store, calls = _coordinator(
        tmp_path, worker=_worker(agent="0.3.19", bundle=CHROME_BRIDGE_BUNDLE_VERSION), online=True,
    )

    async def unavailable(previous: str, target: str) -> dict:
        assert previous == PREVIOUS and target == TARGET
        return {"known": False, "required": False, "changed_paths": [],
                "worker_changed_paths": [], "compare_error": "unavailable",
                "truncated": False}

    coordinator._compare_decision = unavailable
    result = asyncio.run(coordinator.run_once())
    assert result["decision_known"] is False
    assert calls == [("wrk_test", "upgrade_worker")]
    assert result["scheduled"] == 1
    assert store.data["workers"]["wrk_test"]["metadata"]["server_update_sync"]["reason"] == "version-mismatch"
    # On the next independent sync after the new Agent is observed, same
    # current Bridge does not trigger another unnecessary refresh.
    assert coordinator._needs_sync(_worker(agent=TARGET_AGENT_VERSION), TARGET, False) == (False, "up-to-date")


def test_attempt_budget_is_scoped_to_actual_scheduled_target_commit(tmp_path: Path) -> None:
    coordinator, store, calls = _coordinator(tmp_path, worker=_worker(bundle="0.8.7"), online=True)
    coordinator._compare_decision = _decision(False)
    worker = store.data["workers"]["wrk_test"]
    worker["metadata"]["server_update_sync"] = {
        "target_commit": PREVIOUS,
        "state": "failed",
        "attempts": 17,
        "last_attempt_epoch": time.time(),
        "last_synced_commit": "0" * 40,
    }
    store._save()

    async def send(worker_id: str, command: str, arguments: dict, *, wait: bool, timeout: float):
        # Metadata-only synthetic terminal failure. No actual Worker socket or
        # command transport is invoked by this fixture.
        calls.append((worker_id, command))
        return {"accepted": False, "result": {"ok": False, "error": "synthetic-retryable-failure"}}

    coordinator.app.state.send_linux_worker_command = send
    from app.server_worker_sync_patch import MAX_AUTO_ATTEMPTS_PER_COMMIT
    assert MAX_AUTO_ATTEMPTS_PER_COMMIT == 3
    for attempt in range(1, MAX_AUTO_ATTEMPTS_PER_COMMIT + 1):
        result = asyncio.run(coordinator.run_once())
        sync = worker["metadata"]["server_update_sync"]
        assert sync["target_commit"] == TARGET
        assert sync["attempts"] == attempt
        assert sync["last_synced_commit"] == "0" * 40
        assert len(calls) == attempt
        assert result["workers"][0]["attempts"] == attempt
        assert result["retry_wait"] == int(attempt < MAX_AUTO_ATTEMPTS_PER_COMMIT)
        assert result["failed"] == int(attempt == MAX_AUTO_ATTEMPTS_PER_COMMIT)
        # A fresh failure of the same commit cannot immediately retry. Only
        # advance fixture metadata to represent expiry; do not modify clocks
        # or the production backoff/stale policy.
        asyncio.run(coordinator.run_once())
        assert len(calls) == attempt
        worker["metadata"]["server_update_sync"]["last_attempt_epoch"] = 0
        store._save()

    result = asyncio.run(coordinator.run_once())
    assert result["failed"] == 1 and len(calls) == MAX_AUTO_ATTEMPTS_PER_COMMIT
    assert all(call == ("wrk_test", "upgrade_worker") for call in calls)


def test_target_change_does_not_duplicate_fresh_prior_running_upgrade(tmp_path: Path) -> None:
    coordinator, store, calls = _coordinator(tmp_path, worker=_worker(bundle="0.8.7"), online=True)
    coordinator._compare_decision = _decision(False)
    now = datetime.now(timezone.utc).isoformat()
    worker = store.data["workers"]["wrk_test"]
    worker["metadata"]["server_update_sync"] = {
        "target_commit": PREVIOUS, "state": "scheduled", "attempts": 17,
        "scheduled_commit": PREVIOUS, "last_attempt_epoch": time.time(),
    }
    worker["metadata"]["worker_upgrade"] = {
        "state": "running", "stage": "scheduled", "percent": 2,
        "started_at": now, "updated_at": now,
    }
    store._save()

    result = asyncio.run(coordinator.run_once())
    assert calls == []
    assert result["scheduled"] == 1
    assert worker["metadata"]["worker_upgrade"]["started_at"] == now
    assert worker["metadata"]["worker_upgrade"]["stage"] == "scheduled"
    assert worker["metadata"]["server_update_sync"]["state"] == "running"

def test_auto_upgrade_retains_bounded_schedule_ack_not_physical_start(tmp_path: Path) -> None:
    coordinator, store, calls = _coordinator(tmp_path, worker=_worker(bundle="0.8.7"))
    coordinator._compare_decision = _decision(False)
    async def send(worker_id, command, arguments, *, wait, timeout):
        calls.append((worker_id, command))
        return {"accepted": True, "request_id": "cmd_" + "a" * 32,
                "result": {"ok": True, "scheduled": True,
                           "unit": "chat2api-worker-upgrade-1798386500-1234"}}
    coordinator.app.state.send_linux_worker_command = send
    result = asyncio.run(coordinator.run_once())
    assert calls == [("wrk_test", "upgrade_worker")]
    receipt = result["workers"][0]["schedule_receipt"]
    assert receipt["target_commit"] == TARGET
    assert receipt["attempt"] == 1
    assert receipt["request_id"] == "cmd_" + "a" * 32
    assert receipt["unit"] == "chat2api-worker-upgrade-1798386500-1234"
    assert receipt["kind"] == "new-unit-acknowledged"
    assert receipt["evidence"] == "control-plane-acknowledgement-only"
    assert result["scheduled"] == 1
    assert store.data["workers"]["wrk_test"]["metadata"]["server_update_sync"]["schedule_receipt"] == receipt
    assert store.data["workers"]["wrk_test"]["metadata"]["worker_upgrade"]["stage"] == "scheduled"
    # Preserve read-only evidence across server snapshots. No state/hold bypass.
    again = asyncio.run(coordinator.run_once())
    assert again["workers"][0]["schedule_receipt"] == receipt
    assert len(calls) == 1


def test_schedule_receipt_rejects_unbounded_and_mismatched_values(tmp_path: Path) -> None:
    coordinator, store, calls = _coordinator(tmp_path, worker=_worker(bundle="0.8.7"))
    coordinator._compare_decision = _decision(False)
    async def send(worker_id, command, arguments, *, wait, timeout):
        calls.append((worker_id, command))
        return {"accepted": True, "request_id": "arbitrary-private-data",
                "result": {"ok": True, "scheduled": True, "unit": "not-a-unit; arbitrary-private-data"}}
    coordinator.app.state.send_linux_worker_command = send
    result = asyncio.run(coordinator.run_once())
    receipt = result["workers"][0]["schedule_receipt"]
    assert receipt["request_id"] == receipt["unit"] == ""
    assert receipt["kind"] == "unit-unavailable"
    assert result["scheduled"] == 1
    worker = store.data["workers"]["wrk_test"]
    sync = worker["metadata"]["server_update_sync"]
    sync["schedule_receipt"]["attempt"] = 9
    result = coordinator._summary(TARGET, False, {"known": True})
    assert result["workers"][0]["schedule_receipt"] is None
    assert result["scheduled"] == 1
    assert len(calls) == 1


def test_legacy_schedule_status_does_not_invent_receipt_and_existing_unit_is_unidentified(tmp_path: Path) -> None:
    coordinator, store, calls = _coordinator(tmp_path, worker=_worker(bundle="0.8.7"))
    coordinator._compare_decision = _decision(False)
    legacy = coordinator._summary(TARGET, False, {"known": True})
    assert legacy["workers"][0]["schedule_receipt"] is None
    async def send(worker_id, command, arguments, *, wait, timeout):
        calls.append((worker_id, command))
        return {"accepted": True, "request_id": "cmd_" + "b" * 32,
                "result": {"ok": True, "scheduled": True, "unit": "existing"}}
    coordinator.app.state.send_linux_worker_command = send
    current = asyncio.run(coordinator.run_once())
    receipt = current["workers"][0]["schedule_receipt"]
    assert receipt["kind"] == "existing-unit-unidentified"
    assert receipt["unit"] == ""
    assert receipt["evidence"] == "control-plane-acknowledgement-only"
    assert current["scheduled"] == 1
    assert len(calls) == 1

def test_held_previous_upgrade_receipt_is_read_only_and_never_releases_hold(tmp_path: Path) -> None:
    coordinator, store, calls = _coordinator(tmp_path, worker=_worker(bundle="0.8.7"))
    coordinator._compare_decision = _decision(False)
    worker = store.data["workers"]["wrk_test"]
    old = {
        "target_commit": PREVIOUS, "scheduled_commit": PREVIOUS,
        "state": "failed", "attempts": 1,
        "attempt_started_at": "2026-12-26T15:48:20Z",
        "schedule_receipt": {
            "target_commit": PREVIOUS, "attempt": 1,
            "request_id": "cmd_" + "c" * 32,
            "unit": "chat2api-worker-upgrade-1798386500-1234",
            "kind": "new-unit-acknowledged",
            "accepted_at": "2026-12-26T15:48:20.761Z",
            "evidence": "control-plane-acknowledgement-only",
        },
    }
    worker["metadata"]["server_update_sync"] = old.copy()
    worker["metadata"]["worker_upgrade"] = {
        "state": "failed", "stage": "stale-timeout", "percent": 2,
        "started_at": "2026-12-26T15:48:20Z",
        "updated_at": "2026-12-26T16:03:23Z",
    }
    store._save()
    result = asyncio.run(coordinator.run_once())
    row = result["workers"][0]
    assert row["held_previous_upgrade"] is True
    assert row["schedule_receipt"]["target_commit"] == PREVIOUS
    assert row["schedule_receipt"]["evidence"] == "control-plane-acknowledgement-only"
    assert calls == [] and result["scheduled"] == result["busy"] == 0
    assert store.data["workers"]["wrk_test"]["metadata"]["server_update_sync"] == old


def test_status_refreshes_runtime_contract_without_changing_historical_upgrade_receipt(tmp_path: Path):
    coordinator, _, calls = _coordinator(tmp_path, worker=_worker(bundle="0.22.480"))
    recorded = {
        "state": "attention-required",
        "server_runtime": "0.22.291",
        "target_agent_version": "0.0.1",
        "target_worker_bundle_version": "0.22.291",
        "target_commit": PREVIOUS,
        "held_previous_upgrade": 1,
        "workers": [{
            "worker_id": "wrk_test",
            "worker_bundle_version": "0.22.480",
            "reason": "previous-upgrade-result-unknown",
            "schedule_receipt": {"target_commit": PREVIOUS, "request_id": "", "unit": ""},
            "held_previous_upgrade": True,
        }],
    }
    _write(coordinator.status_path, recorded)
    before = coordinator.status_path.read_bytes()

    status = coordinator.status()

    assert status["server_runtime"] == SERVER_RUNTIME_VERSION
    assert status["target_agent_version"] == TARGET_AGENT_VERSION
    assert status["target_worker_bundle_version"] == CHROME_BRIDGE_BUNDLE_VERSION
    for key in ("state", "target_commit", "held_previous_upgrade", "workers"):
        assert status[key] == recorded[key]
    assert coordinator.status_path.read_bytes() == before
    assert calls == []


def test_drain_deduplication_is_not_a_physical_upgrade_ack(tmp_path: Path) -> None:
    from fastapi import FastAPI
    from app.worker_upgrade_drain_patch import install_worker_upgrade_drain_patch

    coordinator, store, calls = _coordinator(tmp_path, worker=_worker(bundle="0.22.480"))
    old_upgrade = {"state": "failed", "stage": "packages", "message": "old terminal",
                   "updated_at": "2026-12-26T15:48:20Z"}
    worker = store.data["workers"]["wrk_test"]
    worker["metadata"] = {"worker_upgrade": dict(old_upgrade)}
    store._save()
    app = FastAPI()
    app.state.settings = coordinator.app.state.settings
    app.state.linux_workers = store
    app.state.worker_sockets = coordinator.app.state.worker_sockets
    app.state.send_linux_worker_command = coordinator.app.state.send_linux_worker_command
    marker = {"active": True, "expires_at_epoch": time.time() + 600}
    app.state.registry = SimpleNamespace(
        clients={"ext_test": SimpleNamespace(metadata={"worker_maintenance": dict(marker)})},
        chatgpt_routing_ready=lambda client_id: True,
        online_client_ids=lambda: ["ext_test"],
    )
    app.state.broker = SimpleNamespace(client_active_requests={})
    coordinator.app = app
    install_worker_upgrade_drain_patch(app)

    asyncio.run(coordinator._schedule_worker("wrk_test", TARGET, "version-mismatch"))

    assert calls == []
    meta = worker["metadata"]
    assert meta["worker_upgrade"] == old_upgrade
    sync = meta["server_update_sync"]
    assert sync["state"] == "busy"
    assert sync["attempts"] == 0
    assert sync.get("schedule_receipt") is None
    assert app.state.registry.clients["ext_test"].metadata["worker_maintenance"] == marker
    summary = coordinator._summary(TARGET, False, {"known": True})
    assert summary["scheduled"] == 0
    assert summary["busy"] == 1
    assert summary["held_previous_upgrade"] == 0
    assert summary["workers"][0]["schedule_receipt"] is None


def test_drain_deduplication_does_not_overwrite_intervening_physical_progress(tmp_path: Path) -> None:
    coordinator, store, calls = _coordinator(tmp_path, worker=_worker(bundle="0.22.480"))
    progress = {"state": "running", "stage": "packages", "message": "physical progress"}

    async def send(worker_id, command, arguments, *, wait, timeout):
        worker = store.data["workers"][worker_id]
        worker["metadata"]["worker_upgrade"] = dict(progress)
        return {"accepted": True, "worker_upgrade_drain_deduplicated": True,
                "result": {"ok": True, "scheduled": True, "already_scheduled": True, "unit": "existing"}}

    coordinator.app.state.send_linux_worker_command = send
    asyncio.run(coordinator._schedule_worker("wrk_test", TARGET, "version-mismatch"))
    meta = store.data["workers"]["wrk_test"]["metadata"]
    assert meta["worker_upgrade"] == progress
    assert meta["server_update_sync"]["state"] == "busy"
    assert meta["server_update_sync"]["attempts"] == 0
    assert meta["server_update_sync"]["schedule_receipt"] is None
