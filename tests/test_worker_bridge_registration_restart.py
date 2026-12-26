"""Crash/restart recovery for the scoped Worker↔Bridge registration boundary."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.linux_worker_bridge_binding import install_linux_worker_bridge_binding_patch
from app.linux_worker_pairing_patch import install_linux_worker_pairing_patch
from app.linux_workers import LinuxWorkerStore
from app.pairing import PairingStore
from app.registry import ClientRegistry
from app.worker_authorization import WorkerAuthorizations


DEVICE_KEY = "linux:fixture-device"
PROFILE_ID = "chrome-profile-fixture"
SLOT = 2


def app_for(path: Path):
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=path, resolved_public_url=lambda _: "https://fixture.invalid")
    app.state.registry = ClientRegistry(path)
    asyncio.run(app.state.registry.load())
    app.state.linux_workers = LinuxWorkerStore(path)
    app.state.pairings = PairingStore(path)
    asyncio.run(app.state.pairings.ensure_loaded())
    app.state.linux_worker_installs = {}
    app.state.worker_sockets = {}
    app.state.worker_authorizations = WorkerAuthorizations(app, {}, "agent-fixture")
    install_linux_worker_bridge_binding_patch(app)
    install_linux_worker_pairing_patch(app)
    return app


def enrolled(store, name):
    code = store.create_enrollment(name)["code"]
    return store.enroll(code, {"hostname": name, "platform": "linux"})


class WorkerBridgeRestartTest(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.path = Path(self.scratch.name)
        self.app = app_for(self.path)
        self.controller = enrolled(self.app.state.linux_workers, "controller")
        self.child = enrolled(self.app.state.linux_workers, "disposable")
        self.wid = self.child["worker_id"]
        row, _ = asyncio.run(self.app.state.pairings.create(
            "exact slot", device_key=DEVICE_KEY, worker_slot=SLOT, request_id="fixture-reservation"))
        self.pid = row["pairing_id"]
        worker = self.app.state.linux_workers.data["workers"][self.wid]
        worker["metadata"] = {
            "worker_scoped": True, "controller_worker_id": self.controller["worker_id"],
            "device_id_v124": DEVICE_KEY.split(":", 1)[1],
            "worker_slot": SLOT, "provision_state": "provisioned",
            "worker_pairing": {"pairing_id": self.pid, "status": "pending"},
        }
        self.app.state.linux_workers._save()
        self.headers = {"X-Worker-ID": self.controller["worker_id"],
                        "X-Worker-Token": self.controller["worker_token"],
                        "X-Target-Worker-ID": self.wid}

    def claim(self, app, profile=PROFILE_ID, **credentials):
        with TestClient(app, raise_server_exceptions=False) as client:
            issued = client.post("/api/workers/extension-binding-ticket", headers=self.headers)
            self.assertEqual(issued.status_code, 200, issued.text)
            return client.post("/api/extensions/worker-bind", json={
                "ticket": issued.json()["ticket"], "device_id": profile,
                "name": "fixture Chrome", "version": "0.22.414", **credentials,
            })

    def crash_after_registry_registration(self):
        # The first durable store write has committed. Simulate abrupt
        # failure before the Worker reference can be persisted; no token
        # response reaches the synthetic Chrome client.
        original_register = self.app.state.registry.register

        async def capture_fixture_token(*args, **kwargs):
            result = await original_register(*args, **kwargs)
            self.fixture_token = result[1]
            return result

        with patch.object(self.app.state.registry, "register", capture_fixture_token), \
                patch.object(self.app.state.linux_workers, "bind_extension",
                             side_effect=RuntimeError("simulated process crash")):
            failure = self.claim(self.app)
        self.assertEqual(failure.status_code, 500)
        self.assertEqual(len(self.app.state.registry.clients), 1)
        self.assertEqual(self.app.state.linux_workers.data["workers"][self.wid]["extension_client_id"], "")
        self.assertIsNone(self.app.state.pairings.get(self.pid).bound_client_id)
        return next(iter(self.app.state.registry.clients))

    def test_restart_recovers_same_pending_client_without_duplicate(self):
        previous = self.crash_after_registry_registration()
        old_hash = self.app.state.registry.clients[previous].token_hash
        restarted = app_for(self.path)
        response = self.claim(restarted)
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(len(restarted.state.registry.clients), 1, "restart must not append a second Bridge row")
        self.assertEqual(payload["client_id"], previous)
        self.assertEqual(list(restarted.state.registry.clients), [previous])
        self.assertNotEqual(restarted.state.registry.clients[previous].token_hash, old_hash)
        self.assertTrue(payload["reused"])
        self.assertTrue(asyncio.run(restarted.state.registry.authenticate(previous, payload["token"])))
        worker = restarted.state.linux_workers.data["workers"][self.wid]
        self.assertEqual(worker["extension_client_id"], previous)
        self.assertEqual(worker["metadata"]["worker_pairing"]["status"], "bound")
        self.assertEqual(restarted.state.pairings.get(self.pid).bound_client_id, previous)
        self.assertEqual(restarted.state.registry.pending_worker_registrations, {})
        self.assertNotIn(payload["token"], (self.path / "clients.json").read_text())
        final = app_for(self.path)
        self.assertEqual(list(final.state.registry.clients), [previous])
        self.assertEqual(final.state.registry.pending_worker_registrations, {})

    def test_unmarked_orphan_refused_without_mutation(self):
        previous = self.crash_after_registry_registration()
        self.app.state.registry.pending_worker_registrations.clear()
        asyncio.run(self.app.state.registry.save())
        restarted = app_for(self.path)
        old_hash = restarted.state.registry.clients[previous].token_hash
        response = self.claim(restarted)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(list(restarted.state.registry.clients), [previous])
        self.assertEqual(restarted.state.registry.clients[previous].token_hash, old_hash)

    def test_online_ever_connected_and_foreign_profile_refused(self):
        previous = self.crash_after_registry_registration()
        restarted = app_for(self.path)
        old_hash = restarted.state.registry.clients[previous].token_hash
        restarted.state.registry.sockets[previous] = object()
        self.assertEqual(self.claim(restarted).status_code, 409)
        self.assertEqual(self.claim(restarted, client_id=previous, client_token=self.fixture_token).status_code, 409)
        restarted.state.registry.sockets.clear()
        restarted.state.registry.clients[previous].last_seen_at = "2026-12-26T00:00:00+00:00"
        self.assertEqual(self.claim(restarted).status_code, 409)
        restarted.state.registry.clients[previous].last_seen_at = None
        self.assertEqual(self.claim(restarted, profile="foreign-chrome-profile").status_code, 409)
        self.assertEqual(list(restarted.state.registry.clients), [previous])
        self.assertEqual(restarted.state.registry.clients[previous].token_hash, old_hash)

    def test_conflicting_or_stale_marker_and_multiple_rows_refused(self):
        previous = self.crash_after_registry_registration()
        restarted = app_for(self.path)
        marker = restarted.state.registry.pending_worker_registrations[previous]
        old_hash = restarted.state.registry.clients[previous].token_hash
        marker["worker_slot"] = 3
        self.assertEqual(self.claim(restarted).status_code, 409)
        marker["worker_slot"] = SLOT
        duplicate, _ = asyncio.run(restarted.state.registry.register(
            "ambiguous", "Chrome", "0.22.414", {"linux_worker_id": self.wid},
            device_id=PROFILE_ID, pairing_id=self.pid))
        self.assertEqual(self.claim(restarted).status_code, 409)
        self.assertEqual(set(restarted.state.registry.clients), {previous, duplicate})
        self.assertEqual(restarted.state.registry.clients[previous].token_hash, old_hash)

    def test_other_worker_reference_and_failed_rotation_keep_pending_proof(self):
        previous = self.crash_after_registry_registration()
        restarted = app_for(self.path)
        old_hash = restarted.state.registry.clients[previous].token_hash
        other = enrolled(restarted.state.linux_workers, "conflicting")
        restarted.state.linux_workers.data["workers"][other["worker_id"]]["extension_client_id"] = previous
        self.assertEqual(self.claim(restarted).status_code, 409)
        restarted.state.linux_workers.data["workers"][other["worker_id"]]["extension_client_id"] = ""
        restarted.state.linux_workers.data["workers"][other["worker_id"]]["metadata"]["bridge"] = {"client_id": previous}
        self.assertEqual(self.claim(restarted).status_code, 409)
        restarted.state.linux_workers.data["workers"][other["worker_id"]]["metadata"].pop("bridge")
        real_save = restarted.state.registry.save

        async def fail_save():
            raise OSError("fixture rotation save failure")

        with patch.object(restarted.state.registry, "save", fail_save):
            self.assertEqual(self.claim(restarted).status_code, 500)
        self.assertEqual(restarted.state.registry.clients[previous].token_hash, old_hash)
        self.assertIn(previous, restarted.state.registry.pending_worker_registrations)
        asyncio.run(real_save())
        final = app_for(self.path)
        self.assertEqual(self.claim(final).status_code, 200)
        self.assertEqual(list(final.state.registry.clients), [previous])

    def test_pairing_commit_failure_keeps_intent_and_does_not_duplicate(self):
        async def fail_reconciliation(_worker_id):
            return {"status": "failed"}
        with patch.object(self.app.state, "reconcile_worker_authorization", fail_reconciliation):
            self.assertEqual(self.claim(self.app).status_code, 409)
        previous = next(iter(self.app.state.registry.clients))
        self.assertIn(previous, self.app.state.registry.pending_worker_registrations)
        restarted = app_for(self.path)
        # This row has already passed internal telemetry/bind stages, and
        # cannot be proven never-connected from durable state. Refuse a new
        # credential claim rather than silently deleting/rotating it.
        self.assertEqual(self.claim(restarted).status_code, 409)
        self.assertEqual(list(restarted.state.registry.clients), [previous])
        self.assertIn(previous, restarted.state.registry.pending_worker_registrations)

    def test_committed_response_loss_reuses_same_never_attached_identity(self):
        first = self.claim(self.app)
        self.assertEqual(first.status_code, 200, first.text)
        old = first.json()["client_id"]
        old_hash = self.app.state.registry.clients[old].token_hash
        self.assertEqual(self.app.state.linux_workers.data["workers"][self.wid]["extension_client_id"], old)
        self.assertEqual(self.app.state.pairings.get(self.pid).bound_client_id, old)
        self.assertIn(old, self.app.state.registry.unacknowledged_worker_registrations)
        # Discard the response as if the connection failed before Chrome
        # stored any credentials, then restart all persistent server stores.
        restarted = app_for(self.path)
        retry = self.claim(restarted)
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual(retry.json()["client_id"], old, "lost response must not delete a committed never-attached ID")
        self.assertEqual(list(restarted.state.registry.clients), [old])
        self.assertNotEqual(restarted.state.registry.clients[old].token_hash, old_hash)
        self.assertEqual(restarted.state.pairings.get(self.pid).bound_client_id, old)
        self.assertTrue(asyncio.run(restarted.state.registry.authenticate(old, retry.json()["token"])))
        self.assertFalse(asyncio.run(restarted.state.registry.authenticate(old, first.json()["token"])))
        self.assertIn(old, restarted.state.registry.unacknowledged_worker_registrations)
        again = app_for(self.path)
        repeat = self.claim(again)
        self.assertEqual(repeat.status_code, 200)
        self.assertEqual(repeat.json()["client_id"], old)
        proof = self.claim(again, client_id=old, client_token=repeat.json()["token"])
        self.assertEqual(proof.status_code, 200)
        self.assertEqual(again.state.registry.unacknowledged_worker_registrations, {})
        self.assertEqual(app_for(self.path).state.registry.unacknowledged_worker_registrations, {})

    def test_real_socket_attachment_acknowledges_and_preserves_offline_profile_loss_policy(self):
        first = self.claim(self.app)
        old, token = first.json()["client_id"], first.json()["token"]
        self.assertIn(old, self.app.state.registry.unacknowledged_worker_registrations)

        async def socket_session():
            registry = self.app.state.registry
            self.assertTrue(await registry.authenticate(old, token))
            socket = object()
            await registry.attach(old, socket)
            self.assertNotIn(old, registry.unacknowledged_worker_registrations)
            await registry.detach(old, socket)

        asyncio.run(socket_session())
        restarted = app_for(self.path)
        retry = self.claim(restarted)
        self.assertEqual(retry.status_code, 200)
        self.assertNotEqual(retry.json()["client_id"], old,
                            "an actually connected offline profile still uses existing replacement policy")
        self.assertEqual(list(restarted.state.registry.clients), [retry.json()["client_id"]])

    def test_unacknowledged_foreign_stale_or_active_marker_refuses_rotation(self):
        first = self.claim(self.app)
        old = first.json()["client_id"]
        restarted = app_for(self.path)
        marker = restarted.state.registry.unacknowledged_worker_registrations[old]
        old_hash = restarted.state.registry.clients[old].token_hash
        self.assertEqual(self.claim(restarted, profile="foreign-chrome-profile").status_code, 409)
        marker["worker_slot"] = 3
        self.assertEqual(self.claim(restarted).status_code, 409)
        marker["worker_slot"] = SLOT
        restarted.state.registry.socket_guards[old] = object()
        self.assertEqual(self.claim(restarted).status_code, 409)
        self.assertEqual(restarted.state.registry.clients[old].token_hash, old_hash)
        self.assertEqual(list(restarted.state.registry.clients), [old])

    def test_socket_ack_save_failure_cannot_lose_marker_or_install_socket(self):
        first = self.claim(self.app)
        old = first.json()["client_id"]

        async def fail_save():
            raise OSError("fixture")

        async def failed_attach():
            registry = self.app.state.registry
            self.assertTrue(await registry.authenticate(old, first.json()["token"]))
            with patch.object(registry, "save", fail_save):
                with self.assertRaises(OSError):
                    await registry.attach(old, object())
            self.assertNotIn(old, registry.sockets)
            self.assertIn(old, registry.unacknowledged_worker_registrations)

        asyncio.run(failed_attach())
        restarted = app_for(self.path)
        self.assertIn(old, restarted.state.registry.unacknowledged_worker_registrations)
        self.assertEqual(self.claim(restarted).json()["client_id"], old)
