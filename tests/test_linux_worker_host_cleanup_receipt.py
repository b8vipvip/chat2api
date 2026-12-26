"""Exact removal route and receipt validation with disposable stores/transport."""
from __future__ import annotations

import ast
import asyncio
import logging
import json
import subprocess
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest

from fastapi import HTTPException
from app.linux_workers import LinuxWorkerStore
from app import worker_authorization as authorization

ROOT = Path(__file__).resolve().parents[1]
CONTROLLER, CHILD, DEVICE, PAIR, CLIENT = "wrk_controller", "wrk_child", "device", "pair-child", "ext-child"
VERSION = "0.3.20"


def receipt(**changes):
    return {"ok": True, "worker_id": CHILD, "worker_slot": 2, "slot": 2,
            "host_cleanup_verified": True, **changes}


class Pairings:
    def __init__(self, bound=True):
        self.items = {PAIR: SimpleNamespace(device_key="linux:"+DEVICE, worker_slot=2,
                                            bound_client_id=CLIENT, enabled=True)} if bound else {}
        self.lock = asyncio.Lock()
    def get(self, key):
        return self.items.get(key)
    async def ensure_loaded(self):
        return None
    async def delete(self, key):
        self.items.pop(key)
    async def save(self):
        return None


class Registry:
    def __init__(self, bound=True):
        self.clients = {CLIENT: SimpleNamespace(pairing_id=PAIR, metadata={"linux_worker_id": CHILD})} if bound else {}
        self.lock = asyncio.Lock()
    async def delete_client(self, key):
        self.clients.pop(key)
    async def save(self):
        return None


class RouteFixture:
    def __init__(self, data, *, legacy=False, version=VERSION):
        self.store = LinuxWorkerStore(data)
        self.store.data["workers"].update({
            CONTROLLER: {"worker_id": CONTROLLER, "agent_version": version, "metadata": {
                "device_id_v124": DEVICE, "worker_slot": 1}},
            CHILD: {"worker_id": CHILD, "extension_client_id": CLIENT if not legacy else "",
                    "metadata": {"worker_scoped": True, "device_id_v124": DEVICE,
                                 "controller_worker_id": CONTROLLER, "worker_slot": 2,
                                 "worker_pairing": {"pairing_id": PAIR},
                                 "provision_state": "provisioned"}},
        })
        if legacy:
            self.store.data["workers"][CHILD]["slot_cleanup"] = {
                "worker_id": CHILD, "device_id": DEVICE, "controller_id": CONTROLLER,
                "slot": 2, "pairing_id": PAIR, "client_id": CLIENT,
                "phase": "cleanup_verified", "updated_at": time.time(),
            }
        self.store._save()
        self.codes, self.registry = Pairings(not legacy), Registry(not legacy)
        self.calls, self.receipts = [], []
        self.draining = set()
        self.authorizations = SimpleNamespace(
            locks={}, installs={DEVICE: {"worker_id": CONTROLLER}}, tasks={}, retry_at={},
            controller_version=VERSION,
            orphan_slot_owner_is_reclaimable=lambda *args: args == ("wrk_old", DEVICE, CONTROLLER, 2))
        app = SimpleNamespace(state=SimpleNamespace(
            pairings=self.codes, registry=self.registry, worker_authorizations=self.authorizations,
            worker_sockets={CONTROLLER: object()}, broker=SimpleNamespace(requests={})))
        self.app = app
        self.revoked = []
        login_sessions = SimpleNamespace(revoke=lambda worker_id: self.revoked.append(worker_id))

        # Execute the exact implementation of the actual route's inner
        # lifecycle function, not a reimplementation of its proof gate.
        tree = ast.parse((ROOT/"app/linux_worker_patch.py").read_text())
        route = next(node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef)
                     and node.name == "remove_worker")
        env = {"__name__": "app.linux_worker_patch", "__package__": "app",
               "asyncio": asyncio, "time": time, "HTTPException": HTTPException,
               "Any": object, "app": app, "store": self.store,
               "send_worker_command": self.send, "draining": self.draining,
               "login_sessions": login_sessions, "logger": logging.getLogger(__name__)}
        exec(compile(ast.Module(body=[route], type_ignores=[]), "actual_remove_worker", "exec"), env)
        self.remove = env["remove_worker"]

    async def send(self, controller, command, args, **kwargs):
        assert controller == CONTROLLER and command == "remove_worker_slot"
        self.calls.append(args)
        return {"result": self.receipts.pop(0)}

    def job(self):
        return self.store.data["workers"][CHILD]["slot_cleanup"]


class CleanupReceiptTests(unittest.TestCase):
    def fixture(self, **kwargs):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return RouteFixture(Path(tmp.name), **kwargs)

    def test_identity_only_or_truthy_host_proof_cannot_revoke(self):
        for proof in (None, False, 1, "true"):
            with self.subTest(proof=proof):
                f = self.fixture()
                ack = receipt(host_cleanup_verified=proof)
                if proof is None:
                    ack.pop("host_cleanup_verified")
                f.receipts.append(ack)
                with self.assertRaises(HTTPException) as exc:
                    asyncio.run(f.remove(CHILD, durable=True))
                self.assertEqual(exc.exception.status_code, 502)
                self.assertEqual(f.job()["phase"], "cleanup_pending")
                self.assertNotIn("host_cleanup_verified", f.job())
                self.assertIn(CLIENT, f.registry.clients)
                self.assertIn(PAIR, f.codes.items)
                self.assertEqual(f.revoked, [])
                f.receipts.append(receipt())
                self.assertTrue(asyncio.run(f.remove(CHILD, durable=True))["deleted"])
                self.assertNotIn(CHILD, f.store.data["workers"])

    def test_old_partial_revoke_receipt_revalidated_before_retirement(self):
        f = self.fixture(legacy=True)
        socket = f.app.state.worker_sockets.pop(CONTROLLER)
        pending = asyncio.run(f.remove(CHILD, durable=True))
        self.assertTrue(pending["pending"])
        self.assertTrue(f.job()["legacy_verified_recheck"])
        self.assertEqual(f.calls, [])
        self.assertEqual(f.revoked, [])
        f.app.state.worker_sockets[CONTROLLER] = socket
        f.receipts.append({"ok": True, "worker_id": CHILD, "worker_slot": 2, "already_removed": True})
        with self.assertRaises(HTTPException):
            asyncio.run(f.remove(CHILD, durable=True))
        self.assertTrue(f.job()["legacy_verified_recheck"])
        self.assertEqual(f.revoked, [])
        f.receipts.append({"ok": True, "worker_id": CHILD, "worker_slot": 2,
                           "already_removed": True, "host_cleanup_verified": True})
        self.assertTrue(asyncio.run(f.remove(CHILD, durable=True))["deleted"])
        self.assertEqual(f.revoked, [CHILD])

    def test_old_checkpoint_cannot_reverify_mismatched_pairing_or_slot(self):
        f = self.fixture(legacy=True)
        f.store.data["workers"][CHILD]["metadata"]["worker_pairing"]["pairing_id"] = "changed"
        with self.assertRaises(HTTPException) as exc:
            asyncio.run(f.remove(CHILD, durable=True))
        self.assertEqual(exc.exception.status_code, 409)
        self.assertEqual(f.calls, [])
        self.assertEqual(f.revoked, [])

    def test_legacy_direct_controller_version_gate_and_durable_pending(self):
        f = self.fixture(version="0.0.1")
        with self.assertRaises(HTTPException) as exc:
            asyncio.run(f.remove(CHILD, durable=False))
        self.assertEqual(exc.exception.status_code, 409)
        self.assertTrue(asyncio.run(f.remove(CHILD, durable=True))["pending"])
        self.assertEqual(f.calls, [])
        self.assertIn(PAIR, f.codes.items)

    def test_orphan_exact_proof_required_and_positive_receipt_accepted(self):
        for valid in (False, True):
            with self.subTest(valid=valid):
                f = self.fixture()
                orphan = receipt(orphan_owner_removed=True, previous_worker_id="wrk_old")
                if not valid:
                    orphan.pop("host_cleanup_verified")
                f.receipts += [{"ok": False, "error": "worker_slot_owned_by_another_identity",
                                "worker_id": "wrk_old", "worker_slot": 2}, orphan]
                if valid:
                    self.assertTrue(asyncio.run(f.remove(CHILD, durable=False))["deleted"])
                else:
                    with self.assertRaises(HTTPException) as exc:
                        asyncio.run(f.remove(CHILD, durable=False))
                    self.assertEqual(exc.exception.status_code, 502)
                    self.assertEqual(f.job()["phase"], "cleanup_pending")
                    self.assertIn(PAIR, f.codes.items)
                    self.assertEqual(f.revoked, [])
                self.assertEqual(f.calls[-1]["expected_previous_worker_id"], "wrk_old")

    def test_malformed_orphan_conflict_does_not_dispatch_destructive_retry(self):
        for slot in (2.0, "2", True, 3):
            with self.subTest(slot=slot):
                f = self.fixture()
                f.receipts.append({"ok": False, "error": "worker_slot_owned_by_another_identity",
                                   "worker_id": "wrk_old", "worker_slot": slot})
                with self.assertRaises(HTTPException) as exc:
                    asyncio.run(f.remove(CHILD, durable=False))
                self.assertEqual(exc.exception.status_code, 409)
                self.assertEqual(len(f.calls), 1)
                self.assertEqual(f.revoked, [])
                self.assertIn(PAIR, f.codes.items)

    def test_orphan_provision_cannot_retry_until_host_absence_proof(self):
        for valid, reported_slot in ((False, 2), (True, 2), (False, 2.0), (False, "2"), (False, True)):
            with self.subTest(valid=valid, reported_slot=reported_slot):
                f = self.fixture()
                child = f.store.data["workers"][CHILD]
                child["metadata"].update(provision_state="provisioning", device_name="fixture")
                auth = authorization.WorkerAuthorizations.__new__(authorization.WorkerAuthorizations)
                auth.store, auth.codes, auth.app = f.store, f.codes, f.app
                auth.installs = f.authorizations.installs
                auth.controller_version, auth.retry_at = VERSION, {}
                auth.by_slot = lambda _: {2: child}
                async def prepare(_):
                    return None
                auth.prepare = prepare
                calls = []
                orphan = receipt(orphan_owner_removed=True, previous_worker_id="wrk_old")
                if not valid:
                    orphan.pop("host_cleanup_verified")
                responses = [{"ok": False, "error": "worker_slot_already_owned",
                              "worker_id": "wrk_old", "worker_slot": reported_slot}, orphan,
                             {"ok": True, "worker_id": CHILD, "worker_slot": 2}]
                async def send(controller, command, args, **kwargs):
                    calls.append(command)
                    return {"result": responses.pop(0)}
                f.app.state.send_linux_worker_command = send
                asyncio.run(auth.provision(CONTROLLER))
                if valid:
                    self.assertEqual(calls, ["provision_worker", "remove_worker_slot", "provision_worker"])
                    self.assertEqual(child["metadata"]["provision_state"], "provisioned")
                else:
                    self.assertEqual(calls, ["provision_worker", "remove_worker_slot"]
                                     if type(reported_slot) is int and reported_slot == 2
                                     else ["provision_worker"])
                    self.assertEqual(child["metadata"]["provision_state"], "provisioning_unknown")
                    self.assertIn(PAIR, f.codes.items)

    def test_current_controller_produces_proof_in_all_three_success_paths(self):
        source = (ROOT/"scripts/linux_worker_device_controller.py").read_text()
        execute = next(node for node in ast.walk(ast.parse(source))
                       if isinstance(node, ast.FunctionDef) and node.name == "_execute")
        for kind in ("normal", "already_removed", "orphan"):
            with self.subTest(kind=kind):
                rows = [] if kind == "already_removed" else [
                    {"worker_id": "wrk_old" if kind == "orphan" else CHILD, "worker_slot": 2}]
                def save(new):
                    rows[:] = new
                env = {"Any": object, "subprocess": subprocess, "json": json, "REMOTE_MODULES": {},
                       "_registry_rows": lambda: list(rows), "_save_registry": save,
                       "_run_helper": lambda *args, **kwargs: subprocess.CompletedProcess(
                           [], 0, json.dumps({"ok": True, "slot": 2}), ""),
                       "_removed_slot_artifacts": lambda _: []}
                exec(compile(ast.Module(body=[execute], type_ignores=[]), "actual_controller", "exec"), env)
                args = {"worker_id": CHILD, "worker_slot": 2}
                expected = ""
                if kind == "orphan":
                    expected = "wrk_old"
                    args["expected_previous_worker_id"] = expected
                actual = env["_execute"]({"worker_id": CONTROLLER}, {"worker_id": CONTROLLER, "worker_slot": 1},
                                        "remove_worker_slot", args)
                self.assertIs(actual.get("host_cleanup_verified"), True, actual)
                self.assertTrue(authorization.host_cleanup_receipt_verified(
                    actual, CHILD, 2, previous_worker_id=expected))
                self.assertEqual(rows, [])

    def test_receipt_shapes_strict_types_and_idempotent_proof(self):
        verify = getattr(authorization, "host_cleanup_receipt_verified", None)
        self.assertTrue(callable(verify))
        self.assertTrue(verify(receipt(), CHILD, 2))
        self.assertTrue(verify({"ok": True, "worker_id": CHILD, "worker_slot": 2,
                                "already_removed": True, "host_cleanup_verified": True}, CHILD, 2))
        for bad in (receipt(worker_slot=2.0), receipt(slot=2.0), receipt(worker_slot=True),
                    receipt(host_cleanup_verified=1), receipt(orphan_owner_removed=True),
                    {"ok": True, "worker_id": CHILD, "worker_slot": 2, "host_cleanup_verified": True}):
            self.assertFalse(verify(bad, CHILD, 2), bad)
        orphan = receipt(orphan_owner_removed=True, previous_worker_id="wrk_old")
        self.assertTrue(verify(orphan, CHILD, 2, previous_worker_id="wrk_old"))
        self.assertFalse(verify(orphan, CHILD, 2, previous_worker_id="wrk_wrong"))


if __name__ == "__main__":
    unittest.main()
