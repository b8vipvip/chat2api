"""Exercise persisted shared-host wait recovery against the real coordinator."""
import asyncio
import json
from datetime import timedelta
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from app.linux_workers import LinuxWorkerStore, iso, utcnow
from app.runtime_contract import CHROME_BRIDGE_BUNDLE_VERSION, SERVER_RUNTIME_VERSION
from app.linux_worker_upgrade_patch import TARGET_AGENT_VERSION
from app.server_worker_sync_patch import ServerWorkerSyncCoordinator
from app.same_host_worker_sync_patch import install_same_host_worker_sync_patch, is_undispatched_shared_host_waiter

TARGET = "2" * 40
PREVIOUS = "1" * 40


def row(worker_id, slot, *, device="device-a", controller="primary", authority=True):
    metadata = {"bridge": {"client_id": "ext-"+worker_id,
                           "extension_version": CHROME_BRIDGE_BUNDLE_VERSION, "online": True,
                           "heartbeat_at": iso(utcnow() - timedelta(seconds=1))}}
    if authority:
        metadata.update({"device_id_v124": device, "worker_slot": slot})
        if slot != 1:
            metadata["controller_worker_id"] = controller
    return {"worker_id": worker_id, "created_at": f"2026-01-0{slot}T00:00:00Z",
            "hostname": "identical-host-label", "device_id": "identical-device-label",
            "platform": "linux", "agent_version": TARGET_AGENT_VERSION,
            "chrome_bridge_version": CHROME_BRIDGE_BUNDLE_VERSION,
            "extension_client_id": "ext-"+worker_id,
            "last_seen_at": iso(utcnow() - timedelta(seconds=2)), "metadata": metadata}


class SharedHostWaitTests(unittest.TestCase):
    def setup_coordinator(self, rows, *, forced=True, known=True):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data = Path(temp.name)
        store = LinuxWorkerStore(data)
        for worker in rows:
            store.data["workers"][worker["worker_id"]] = worker
        store._save()
        calls = []

        async def send(worker_id, command, args, **kwargs):
            calls.append((worker_id, command))
            return {"result": {"ok": True, "scheduled": True}}

        sockets = {w["worker_id"]: object() for w in rows
                   if not w["metadata"].get("controller_worker_id")}
        app = SimpleNamespace(state=SimpleNamespace(
            settings=SimpleNamespace(data_dir=data), linux_workers=store,
            worker_sockets=sockets, send_linux_worker_command=send))
        coordinator = ServerWorkerSyncCoordinator(app)
        app.state.server_worker_sync = coordinator
        install_same_host_worker_sync_patch(app)
        (data / "deployment.json").write_text(json.dumps({"commit": TARGET, "previous_commit": PREVIOUS}))
        (data / "admin-update-status.json").write_text(json.dumps({"status": "succeeded"}))

        async def decision(previous, target):
            return {"known": known, "required": forced, "worker_changed_paths": [], "changed_paths": []}

        coordinator._compare_decision = decision
        return coordinator, store, calls

    def persisted_waiters(self, *, child_state="running", leader_stage="complete"):
        leader, child, second = row("primary", 1), row("child", 2), row("second", 3)
        now = utcnow()
        start = iso(now - timedelta(seconds=45))
        completed = iso(now - timedelta(seconds=25))
        leader["metadata"].update({
            "server_update_sync": {"target_commit": TARGET, "last_synced_commit": TARGET,
                                   "scheduled_commit": TARGET, "state": "synced", "attempt_started_at": start},
            "worker_upgrade": {"state": "succeeded", "stage": leader_stage, "percent": 100,
                               "started_at": start, "completed_at": completed,
                               "updated_at": completed, "target_server_runtime": SERVER_RUNTIME_VERSION,
                               "target_agent_version": TARGET_AGENT_VERSION,
                               "target_chrome_bridge_version": CHROME_BRIDGE_BUNDLE_VERSION},
        })
        for item in (child, second):
            item["metadata"].update({
                "server_update_sync": {"target_commit": TARGET, "last_synced_commit": PREVIOUS,
                                       "state": child_state, "attempts": 0,
                                       "shared_runtime_leader": "primary", "shared_runtime_host": True},
                "worker_upgrade": {"state": "running", "stage": "shared-host-waiting",
                                   "started_at": "2026-01-01T00:00:00Z", "updated_at": start},
            })
        return leader, child, second

    def test_real_persisted_running_waiters_reconcile_in_same_scan(self):
        coordinator, store, calls = self.setup_coordinator(self.persisted_waiters())
        result = asyncio.run(coordinator.run_once())
        self.assertEqual(calls, [])
        self.assertEqual(result["state"], "completed")
        self.assertEqual(result["up_to_date"], 3)
        for child_id in ("child", "second"):
            meta = store.data["workers"][child_id]["metadata"]
            self.assertEqual(meta["server_update_sync"]["last_synced_commit"], TARGET)
            self.assertEqual(meta["worker_upgrade"]["stage"], "shared-host-complete")

    def test_waiters_require_fresh_child_heartbeat_after_completion(self):
        leader, child, _ = self.persisted_waiters(child_state="shared-host-waiting")
        child["last_seen_at"] = iso(utcnow() - timedelta(seconds=60))
        coordinator, store, calls = self.setup_coordinator([leader, child])
        first = asyncio.run(coordinator.run_once())
        self.assertEqual(first["state"], "syncing")
        self.assertEqual(calls, [])
        self.assertEqual(store.data["workers"]["child"]["metadata"]["server_update_sync"]["state"],
                         "shared-host-waiting")
        store.heartbeat("child", {"agent_version": TARGET_AGENT_VERSION})
        second = asyncio.run(coordinator.run_once())
        self.assertEqual(second["state"], "completed")
        self.assertEqual(calls, [])

    def test_no_nominal_version_shortcut_without_terminal_leader(self):
        leader, child, _ = self.persisted_waiters()
        leader["metadata"]["worker_upgrade"]["state"] = "failed"
        coordinator, store, calls = self.setup_coordinator([leader, child], forced=False, known=False)
        result = asyncio.run(coordinator.run_once())
        self.assertEqual(result["state"], "syncing")
        self.assertEqual(result["scheduled"], 1)
        self.assertEqual(calls, [])
        self.assertEqual(store.data["workers"]["child"]["metadata"]["server_update_sync"]["last_synced_commit"], PREVIOUS)

    def test_status_separates_logical_waiters_from_scheduled_primary(self):
        from copy import deepcopy
        for variant, expected, unknown in (
            ("server-timeout", "leader-server-timeout-result-unknown", 2),
            ("fresh-progress", "leader-progress-reported", 0),
            ("terminal-proof", "leader-completion-verified-child-pending", 0),
            ("reported-complete-stale-current", "leader-completion-reported-verification-pending", 2),
            ("reported-complete-stale-heartbeat", "leader-completion-reported-verification-pending", 2),
            ("reported-complete-wrong-version", "leader-result-unverified", 2),
            ("reported-complete-prior-attempt", "leader-result-unverified", 2),
            ("reported-complete-inconsistent-time", "leader-result-unverified", 2),
            ("reported-complete-incomplete-percent", "leader-result-unverified", 2),
            ("reported-complete-missing-start", "leader-result-unverified", 2),
            ("wrong-target", "leader-result-unverified", 2),
            ("wrong-host", "leader-authority-unverified", 2),
            ("offline-leader", "leader-authority-unverified", 2),
        ):
            with self.subTest(variant=variant):
                leader, child, second = self.persisted_waiters(child_state="shared-host-waiting")
                sync = leader["metadata"]["server_update_sync"]
                upgrade = leader["metadata"]["worker_upgrade"]
                if variant == "server-timeout":
                    sync.update(state="failed", attempts=18, last_synced_commit=PREVIOUS)
                    upgrade.update(state="failed", stage="stale-timeout", percent=2)
                elif variant == "fresh-progress":
                    sync.update(state="scheduled", attempts=1, last_synced_commit=PREVIOUS)
                    upgrade.update(state="running", stage="scheduled", percent=2)
                elif variant.startswith("reported-complete-"):
                    sync.update(state="running", attempts=1, last_synced_commit=PREVIOUS)
                    if variant == "reported-complete-stale-current":
                        leader["chrome_bridge_version"] = "0.0.1"
                        leader["metadata"]["bridge"]["extension_version"] = "0.0.1"
                    elif variant == "reported-complete-stale-heartbeat":
                        leader["last_seen_at"] = iso(utcnow() - timedelta(seconds=60))
                        leader["metadata"]["bridge"]["heartbeat_at"] = leader["last_seen_at"]
                    elif variant == "reported-complete-wrong-version":
                        upgrade["target_chrome_bridge_version"] = "0.0.1"
                    elif variant == "reported-complete-prior-attempt":
                        sync["attempt_started_at"] = iso(utcnow() - timedelta(seconds=5))
                    elif variant == "reported-complete-inconsistent-time":
                        upgrade["completed_at"] = iso(utcnow() - timedelta(seconds=60))
                    elif variant == "reported-complete-incomplete-percent":
                        upgrade["percent"] = 99
                    elif variant == "reported-complete-missing-start":
                        upgrade.pop("started_at")
                elif variant == "wrong-target":
                    sync.update(target_commit=PREVIOUS, scheduled_commit=PREVIOUS)
                elif variant == "wrong-host":
                    child["metadata"]["device_id_v124"] = "unrelated"
                    second["metadata"]["device_id_v124"] = "unrelated"
                coordinator, store, calls = self.setup_coordinator([leader, child, second])
                if variant == "offline-leader":
                    coordinator.app.state.worker_sockets.clear()
                before = deepcopy(store.data)
                status = coordinator._summary(TARGET, True, {"known": True})
                self.assertEqual(status["shared_host_waiting"], 2)
                self.assertEqual(status["shared_host_result_unverified"], unknown)
                if variant == "server-timeout":
                    self.assertEqual(status["scheduled"], 2)  # legacy compatibility
                    self.assertEqual(status["scheduled_non_waiters"], 0)
                    self.assertEqual(status["failed"], 1)
                elif variant == "fresh-progress":
                    self.assertEqual(status["scheduled"], 3)
                    self.assertEqual(status["scheduled_non_waiters"], 1)
                children = [r for r in status["workers"] if r["worker_id"] in {"child", "second"}]
                self.assertEqual(len(children), 2)
                self.assertTrue(all(r["shared_host_wait_evidence"] == expected for r in children))
                self.assertTrue(all(r["state"] == "shared-host-waiting" for r in children))
                self.assertEqual(store.data, before)
                self.assertEqual(calls, [])

    def test_stale_leader_status_neither_releases_waiters_nor_runs_new_attempt(self):
        from copy import deepcopy
        leader, child, second = self.persisted_waiters(child_state="shared-host-waiting")
        leader["metadata"]["server_update_sync"].update(
            state="failed", attempts=18, last_synced_commit=PREVIOUS)
        leader["metadata"]["worker_upgrade"].update(
            state="failed", stage="stale-timeout", percent=2)
        coordinator, store, calls = self.setup_coordinator([leader, child, second])
        before = deepcopy({name: store.data["workers"][name]["metadata"] for name in ("child", "second")})
        result = asyncio.run(coordinator.run_once())
        self.assertEqual(result["state"], "attention-required")
        self.assertEqual(result["scheduled"], 2)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["shared_host_waiting"], 2)
        self.assertEqual(result["shared_host_result_unverified"], 2)
        self.assertEqual(result["scheduled_non_waiters"], 0)
        self.assertEqual(coordinator.status()["shared_host_result_unverified"], 2)
        self.assertEqual(calls, [])
        self.assertEqual({name: store.data["workers"][name]["metadata"] for name in ("child", "second")}, before)

    def test_reject_wrong_attempt_target_authority_or_leader(self):
        for variant in ("prior-attempt", "wrong-target", "wrong-device", "wrong-leader", "stale-leader",
                        "wrong-version", "stale-bridge", "foreign-bridge", "unbound-bridge", "offline-bridge",
                        "wrong-scheduled-commit", "wrong-runtime", "wrong-terminal-version"):
            with self.subTest(variant=variant):
                leader, child, _ = self.persisted_waiters()
                if variant == "prior-attempt":
                    leader["metadata"]["server_update_sync"]["attempt_started_at"] = iso(utcnow() - timedelta(seconds=5))
                elif variant == "wrong-target":
                    leader["metadata"]["server_update_sync"]["last_synced_commit"] = PREVIOUS
                elif variant == "wrong-scheduled-commit":
                    leader["metadata"]["server_update_sync"]["scheduled_commit"] = PREVIOUS
                elif variant == "wrong-runtime":
                    leader["metadata"]["worker_upgrade"]["target_server_runtime"] = "0.0.1"
                elif variant == "wrong-terminal-version":
                    leader["metadata"]["worker_upgrade"]["target_chrome_bridge_version"] = "0.0.1"
                elif variant == "wrong-device":
                    child["metadata"]["device_id_v124"] = "unrelated"
                elif variant == "wrong-leader":
                    child["metadata"]["server_update_sync"]["shared_runtime_leader"] = "another"
                elif variant == "stale-leader":
                    leader["last_seen_at"] = iso(utcnow() - timedelta(seconds=120))
                elif variant == "wrong-version":
                    child["agent_version"] = "0.0.1"
                elif variant == "stale-bridge":
                    child["metadata"]["bridge"]["heartbeat_at"] = iso(utcnow() - timedelta(seconds=60))
                elif variant == "foreign-bridge":
                    child["metadata"]["bridge"]["client_id"] = "ext-foreign"
                elif variant == "offline-bridge":
                    child["metadata"]["bridge"]["online"] = False
                elif variant == "unbound-bridge":
                    child.pop("extension_client_id")
                    child["metadata"].pop("bridge")
                coordinator, store, calls = self.setup_coordinator([leader, child])
                asyncio.run(coordinator.run_once())
                self.assertEqual(store.data["workers"]["child"]["metadata"]["server_update_sync"]["last_synced_commit"], PREVIOUS)
                self.assertNotIn(("child", "upgrade_worker"), calls)

    def test_offline_wait_survives_and_requires_post_completion_proof(self):
        leader, child, _ = self.persisted_waiters(child_state="shared-host-waiting")
        child["last_seen_at"] = iso(utcnow() - timedelta(seconds=60))
        coordinator, store, calls = self.setup_coordinator([leader, child], forced=False, known=False)
        socket = coordinator.app.state.worker_sockets.pop("primary")
        first = asyncio.run(coordinator.run_once())
        self.assertEqual(first["pending_offline"], 1)
        self.assertEqual(store.data["workers"]["child"]["metadata"]["server_update_sync"]["state"],
                         "shared-host-waiting")
        coordinator.app.state.worker_sockets["primary"] = socket
        store.heartbeat("child", {"agent_version": TARGET_AGENT_VERSION})
        result = asyncio.run(coordinator.run_once())
        self.assertEqual(result["state"], "completed")
        self.assertEqual(calls, [])


    def test_new_target_holds_prior_unknown_physical_result_and_all_exact_host_slots(self):
        from copy import deepcopy
        leader, child, second = self.persisted_waiters(child_state="shared-host-waiting")
        for item in (leader, child, second):
            item["chrome_bridge_version"] = "0.22.428"
            item["metadata"]["server_update_sync"].update(target_commit=PREVIOUS, last_synced_commit="0"*40)
        leader["metadata"]["server_update_sync"].update(
            scheduled_commit=PREVIOUS, state="failed", attempts=18)
        leader["metadata"]["worker_upgrade"].update(
            state="failed", stage="stale-timeout", percent=2)
        independent = row("independent", 1, device="other-authority")
        coordinator, store, calls = self.setup_coordinator(
            [leader, child, second, independent], forced=False, known=False)
        before = deepcopy(store.data["workers"])
        result = asyncio.run(coordinator.run_once())
        self.assertEqual(calls, [])
        self.assertEqual(store.data["workers"], before)
        self.assertEqual(result["state"], "attention-required")
        self.assertEqual(result["held_previous_upgrade"], 3)
        self.assertEqual(result["manual_repair_required"], 3)
        self.assertEqual(result["up_to_date"], 1)
        held = [r for r in result["workers"] if r["held_previous_upgrade"]]
        self.assertEqual({r["worker_id"] for r in held}, {"primary","child","second"})
        self.assertTrue(all(r["reason"] == "previous-upgrade-result-unknown" for r in held))
        # Repeated scan and scheduling entry both preserve the prior receipt.
        again = asyncio.run(coordinator.run_once())
        self.assertEqual(again["held_previous_upgrade"], 3)
        asyncio.run(coordinator._schedule_worker("primary", TARGET, "version-mismatch"))
        asyncio.run(coordinator._schedule_worker("child", TARGET, "version-mismatch"))
        self.assertEqual(calls, [])
        self.assertEqual(store.data["workers"], before)

    def test_new_deployment_retires_only_old_logical_wait_without_forging_success(self):
        leader, child, _ = self.persisted_waiters()
        leader["metadata"]["server_update_sync"].update(
            target_commit=PREVIOUS, scheduled_commit=PREVIOUS, last_synced_commit=PREVIOUS)
        child["metadata"]["server_update_sync"].update(target_commit=PREVIOUS, last_synced_commit="0"*40)
        coordinator, store, calls = self.setup_coordinator([leader, child], forced=False, known=False)
        asyncio.run(coordinator.run_once())
        meta = store.data["workers"]["child"]["metadata"]
        self.assertEqual(meta["server_update_sync"]["state"], "superseded")
        self.assertEqual(meta["server_update_sync"]["target_commit"], PREVIOUS)
        self.assertEqual(meta["server_update_sync"]["last_synced_commit"], "0"*40)
        self.assertEqual(meta["worker_upgrade"]["state"], "superseded")
        self.assertEqual(meta["worker_upgrade"]["completed_at"], "")
        self.assertEqual(calls, [])

    def test_never_retire_old_wait_with_possible_prior_physical_attempt(self):
        for attempt in ({"attempts": 1}, {"attempt_started_at": iso(utcnow() - timedelta(seconds=20))},
                        {"scheduled_commit": PREVIOUS}, {"attempts": True}):
            with self.subTest(attempt=attempt):
                leader, child, _ = self.persisted_waiters()
                child["metadata"]["server_update_sync"].update(
                    target_commit=PREVIOUS, last_synced_commit="0"*40, **attempt)
                coordinator, store, calls = self.setup_coordinator([leader, child], forced=False, known=False)
                asyncio.run(coordinator.run_once())
                meta = store.data["workers"]["child"]["metadata"]
                self.assertEqual(meta["server_update_sync"]["state"], "running")
                self.assertEqual(meta["server_update_sync"]["last_synced_commit"], "0"*40)
                self.assertEqual(meta["worker_upgrade"]["stage"], "shared-host-waiting")
                self.assertEqual(calls, [])

    def test_new_worker_payload_retargets_child_without_old_leader_credit(self):
        leader, child, _ = self.persisted_waiters()
        leader["metadata"]["server_update_sync"].update(
            target_commit=PREVIOUS, scheduled_commit=PREVIOUS, last_synced_commit=PREVIOUS)
        child["metadata"]["server_update_sync"].update(target_commit=PREVIOUS, last_synced_commit="0"*40)
        coordinator, store, calls = self.setup_coordinator([leader, child])
        asyncio.run(coordinator.run_once())
        meta = store.data["workers"]["child"]["metadata"]
        self.assertEqual(meta["server_update_sync"]["target_commit"], TARGET)
        self.assertEqual(meta["server_update_sync"]["last_synced_commit"], "0"*40)
        self.assertEqual(meta["server_update_sync"]["state"], "shared-host-waiting")
        self.assertEqual(meta["worker_upgrade"]["stage"], "shared-host-waiting")
        self.assertEqual(calls, [("primary", "upgrade_worker")])

    def test_legacy_label_collision_never_coalesces_distinct_workers(self):
        a, b = row("a", 1, authority=False), row("b", 2, authority=False)
        a["agent_version"] = b["agent_version"] = "0.0.1"
        coordinator, _, calls = self.setup_coordinator([a, b])
        asyncio.run(coordinator.run_once())
        self.assertCountEqual(calls, [("a", "upgrade_worker"), ("b", "upgrade_worker")])

    def test_exact_authority_schedules_only_primary_not_children(self):
        # Prior creation time ordering must not decide the actual controller.
        leader, child, second = row("primary", 1), row("child", 2), row("second", 3)
        leader["created_at"] = "2026-12-01T00:00:00Z"
        for item in (leader, child, second):
            item["agent_version"] = "0.0.1"
        coordinator, store, calls = self.setup_coordinator([child, leader, second])
        asyncio.run(coordinator.run_once())
        self.assertEqual(calls, [("primary", "upgrade_worker")])
        for child_id in ("child", "second"):
            meta = store.data["workers"][child_id]["metadata"]
            self.assertEqual(meta["server_update_sync"]["state"], "shared-host-waiting")
            self.assertEqual(meta["server_update_sync"]["shared_runtime_leader"], "primary")


    def disabled_primary_current_child(self):
        # .484: exact controller scheduling ACK and terminal report, disabled
        # primary Bridge remains .468; enabled Slot 2 freshly observes .484.
        leader, child, _ = self.persisted_waiters(child_state="shared-host-waiting")
        now = utcnow()
        attempt = iso(now - timedelta(minutes=20, seconds=10))
        accepted = iso(now - timedelta(minutes=20, seconds=9))
        completed = iso(now - timedelta(minutes=20))
        sync = leader["metadata"]["server_update_sync"]
        sync.update(state="running", attempts=1, last_synced_commit=PREVIOUS,
                    attempt_started_at=attempt, schedule_receipt={
                        "target_commit": TARGET, "attempt": 1,
                        "request_id": "cmd_"+"a"*32, "unit": "chat2api-worker-upgrade-1798529813-1421381",
                        "kind": "new-unit-acknowledged", "accepted_at": accepted,
                        "evidence": "control-plane-acknowledgement-only"})
        leader["metadata"]["worker_upgrade"].update(started_at=attempt,
            completed_at=completed, updated_at=completed)
        leader["chrome_bridge_version"] = "0.22.468"
        leader["metadata"]["admin_master_switch"] = {"enabled": False}
        leader["metadata"]["bridge"].update(online=False, connection_enabled=False,
            extension_version="0.22.468", heartbeat_at=iso(now-timedelta(days=1)))
        child["metadata"]["admin_master_switch"] = {"enabled": True}
        child["metadata"]["bridge"]["connection_enabled"] = True
        child["metadata"]["worker_upgrade"].update(started_at=attempt, updated_at=attempt)
        return leader, child

    def test_expired_logical_wait_is_not_a_physical_upgrade_timeout(self):
        from copy import deepcopy
        leader, child = self.disabled_primary_current_child()
        coordinator, store, calls = self.setup_coordinator([leader, child])
        before = deepcopy(store.data["workers"]["child"]["metadata"])
        result = asyncio.run(coordinator.run_once())
        self.assertEqual(store.data["workers"]["child"]["metadata"], before,
                         "a logical wait has no installer to time out or retry")
        self.assertEqual(calls, [])
        self.assertEqual(result["scheduled"], 2)
        self.assertEqual(result["shared_host_waiting"], 1)
        self.assertEqual(result["shared_host_result_unverified"], 1)
        self.assertEqual(result["shared_host_disabled_leader_bridge_pending"], 1)
        self.assertEqual(result["state"], "syncing")
        self.assertIn("禁用主槽", result["message"])
        row = next(r for r in result["workers"] if r["worker_id"] == "child")
        self.assertEqual(row["shared_host_wait_evidence"], "leader-disabled-bridge-stale-child-current")
        self.assertEqual(row["state"], "shared-host-waiting")

    def test_only_exact_undispatched_wait_is_exempt_from_physical_timeout(self):
        from copy import deepcopy
        _, child = self.disabled_primary_current_child()
        sync = child["metadata"]["server_update_sync"]
        upgrade = child["metadata"]["worker_upgrade"]
        self.assertTrue(is_undispatched_shared_host_waiter("child", child, sync, upgrade, TARGET))
        for changes in ({"attempts": 1}, {"attempts": True},
                        {"attempt_started_at": iso(utcnow())}, {"scheduled_commit": TARGET},
                        {"scheduled_at": iso(utcnow())}, {"schedule_receipt": {"unit":"existing"}},
                        {"shared_runtime_leader":"wrong-controller"}, {"target_commit":PREVIOUS}):
            with self.subTest(changes=changes):
                candidate=deepcopy(sync)
                candidate.update(changes)
                self.assertFalse(is_undispatched_shared_host_waiter("child", child, candidate, upgrade, TARGET))
        wrong=deepcopy(child)
        wrong["metadata"]["controller_worker_id"]="other"
        self.assertFalse(is_undispatched_shared_host_waiter("child", wrong, sync, upgrade, TARGET))

    def test_disabled_leader_diagnostic_requires_exact_receipt_and_fresh_bound_child(self):
        from copy import deepcopy
        for variant in ("missing-receipt", "wrong-receipt-target", "wrong-receipt-attempt",
                        "unidentified-unit", "late-receipt", "unknown-request",
                        "enabled-leader", "connected-leader", "stale-child",
                        "unbound-child", "disabled-child", "stale-leader-agent"):
            with self.subTest(variant=variant):
                leader, child = self.disabled_primary_current_child()
                sync = leader["metadata"]["server_update_sync"]
                receipt = sync["schedule_receipt"]
                if variant == "missing-receipt": sync.pop("schedule_receipt")
                elif variant == "wrong-receipt-target": receipt["target_commit"] = PREVIOUS
                elif variant == "wrong-receipt-attempt": receipt["attempt"] = 2
                elif variant == "unidentified-unit": receipt["unit"] = "existing"
                elif variant == "late-receipt": receipt["accepted_at"] = iso(utcnow())
                elif variant == "unknown-request": receipt["request_id"] = ""
                elif variant == "enabled-leader": leader["metadata"]["admin_master_switch"]["enabled"] = True
                elif variant == "connected-leader": leader["metadata"]["bridge"]["connection_enabled"] = True
                elif variant == "stale-child": child["metadata"]["bridge"]["heartbeat_at"] = iso(utcnow()-timedelta(days=1))
                elif variant == "unbound-child": child["metadata"]["bridge"]["client_id"] = "ext-foreign"
                elif variant == "disabled-child": child["metadata"]["admin_master_switch"]["enabled"] = False
                elif variant == "stale-leader-agent": leader["last_seen_at"] = iso(utcnow()-timedelta(days=1))
                coordinator, store, calls = self.setup_coordinator([leader, child])
                before = deepcopy(store.data)
                result = coordinator._summary(TARGET, True, {"known": True})
                self.assertEqual(result["shared_host_disabled_leader_bridge_pending"], 0)
                self.assertEqual(result["shared_host_result_unverified"], 1)
                self.assertEqual(result["workers"][1]["shared_host_wait_evidence"],
                                 "leader-completion-reported-verification-pending")
                self.assertEqual(store.data, before)
                self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
