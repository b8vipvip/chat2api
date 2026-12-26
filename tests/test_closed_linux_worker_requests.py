"""Durable idempotency for closed Linux Worker reservation requests."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from fastapi import HTTPException
from app import pairing
from app.linux_workers import LinuxWorkerStore, iso, utcnow
from app.worker_authorization import WorkerAuthorizations

DEVICE = "install-fixture"
KEY = "linux:" + DEVICE
CONTROLLER = "wrk_controller_fixture"
OLD = "old-request-that-must-not-be-resurrected"


class ReservationFixture:
    def __init__(self, data: Path):
        self.store = LinuxWorkerStore(data)
        self.codes = pairing.PairingStore(data)
        if CONTROLLER not in self.store.data["workers"]:
            self.store.data["workers"][CONTROLLER] = {
                "worker_id": CONTROLLER, "created_at": iso(utcnow()), "platform": "linux",
                "metadata": {"device_id_v124": DEVICE, "worker_slot": 1, "controller_only": True},
            }
            self.store._save()
        self.install = {"install_id": DEVICE, "worker_id": CONTROLLER, "name": "fixture",
                        "metadata": {"install_kind": "device", "device_name": "fixture",
                                     "worker_scoped": True}}
        self.app = SimpleNamespace(state=SimpleNamespace(
            pairings=self.codes, linux_workers=self.store, linux_worker_installs={DEVICE: self.install},
            worker_sockets={}))
        self.auth = WorkerAuthorizations(self.app, {}, "fixture-version")

    async def reserve(self, request_id):
        # The actual API uses this same device lock around reserve().
        async with self.auth.locks.setdefault(DEVICE, asyncio.Lock()):
            return await self.auth.reserve(KEY, request_id)

    async def close(self, reserved):
        # Equivalent persisted state of a successfully verified deletion:
        # actual PairingStore delete then the exact Worker row is retired.
        # No host command, provisioning or production operation.
        await self.codes.delete(reserved["worker"]["pairing_id"])
        self.store.data["workers"].pop(reserved["worker_id"])
        self.store._save()


class ClosedLinuxWorkerRequestTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)

    async def test_active_replay_then_closed_slot_reuse_and_delayed_old_replay(self):
        f = ReservationFixture(self.data)
        await f.reserve("primary")
        old = await f.reserve(OLD)
        self.assertEqual(old["worker_slot"], 2)
        active = await f.reserve(OLD)
        self.assertTrue(active["reused"])
        self.assertEqual(active["worker_id"], old["worker_id"])
        await f.close(old)
        new = await f.reserve("new-independent-request")
        self.assertEqual(new["worker_slot"], 2)
        self.assertNotEqual(new["worker_id"], old["worker_id"])
        before_pairings = f.codes.path.read_bytes()
        before_workers = f.store.path.read_bytes()
        syncs = []
        original_sync = f.auth.sync
        async def sync(install):
            syncs.append(install)
            await original_sync(install)
        f.auth.sync = sync
        with self.assertRaises(HTTPException) as exc:
            await f.reserve(OLD)
        self.assertEqual(exc.exception.status_code, 409)
        self.assertEqual(syncs, [])
        self.assertEqual(f.codes.path.read_bytes(), before_pairings)
        self.assertEqual(f.store.path.read_bytes(), before_workers)
        # Real process-equivalent store reopen: exact historical request still
        # closed and the distinct current request still idempotent.
        restored = ReservationFixture(self.data)
        with self.assertRaises(HTTPException) as exc:
            await restored.reserve(OLD)
        self.assertEqual(exc.exception.status_code, 409)
        current = await restored.reserve("new-independent-request")
        self.assertEqual(current["worker_id"], new["worker_id"])
        self.assertTrue(current["reused"])
        payload = json.loads(restored.codes.path.read_text())
        digests = payload["closed_linux_worker_requests"]
        self.assertEqual(len(digests), 1)
        self.assertEqual(len(digests[0]), 64)
        self.assertNotIn(OLD, restored.codes.path.read_text())
        self.assertNotIn(old["worker"]["pairing_id"], restored.codes.path.read_text())

    async def test_closed_and_distinct_requests_concurrently_use_exact_device_lock(self):
        f = ReservationFixture(self.data)
        await f.reserve("primary")
        old = await f.reserve(OLD)
        await f.close(old)
        rejected, new = await asyncio.gather(f.reserve(OLD), f.reserve("new"), return_exceptions=True)
        self.assertIsInstance(rejected, HTTPException)
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(new["worker_slot"], 2)
        self.assertNotEqual(new["worker_id"], old["worker_id"])
        self.assertEqual(len(f.auth.by_slot(DEVICE)), 2)

    async def test_closed_digest_device_scoped_and_no_effect_on_unkeyed_windows(self):
        codes = pairing.PairingStore(self.data)
        row, _ = await codes.create(device_key=KEY, worker_slot=2, request_id=OLD)
        await codes.delete(row["pairing_id"])
        self.assertTrue(codes.linux_worker_request_closed(KEY, OLD))
        self.assertFalse(codes.linux_worker_request_closed("linux:other-device", OLD))
        with self.assertRaises(pairing.ClosedWorkerReservation):
            await codes.create(device_key=KEY, worker_slot=2, request_id=OLD)
        different, _ = await codes.create(device_key="linux:other-device", worker_slot=2, request_id=OLD)
        self.assertIsNotNone(codes.get(different["pairing_id"]))
        windows, _ = await codes.create(device_key="windows:fixture", worker_slot=1, request_id=OLD)
        await codes.delete(windows["pairing_id"])
        self.assertFalse(codes.linux_worker_request_closed("windows:fixture", OLD))
        unkeyed, _ = await codes.create(device_key=KEY, worker_slot=2)
        await codes.delete(unkeyed["pairing_id"])
        self.assertEqual(len(codes.closed_linux_worker_requests), 1)

    async def test_delete_write_failure_rolls_back_pairing_and_tombstone(self):
        codes = pairing.PairingStore(self.data)
        row, _ = await codes.create(device_key=KEY, worker_slot=2, request_id=OLD)
        before = codes.path.read_bytes()
        save = codes.save
        async def failed_save():
            raise OSError("fixture atomic write failure")
        codes.save = failed_save
        with self.assertRaises(OSError):
            await codes.delete(row["pairing_id"])
        self.assertIsNotNone(codes.get(row["pairing_id"]))
        self.assertFalse(codes.linux_worker_request_closed(KEY, OLD))
        self.assertEqual(codes.path.read_bytes(), before)
        reopened = pairing.PairingStore(self.data)
        await reopened.load()
        self.assertIsNotNone(reopened.get(row["pairing_id"]))
        self.assertFalse(reopened.linux_worker_request_closed(KEY, OLD))
        codes.save = save
        await codes.delete(row["pairing_id"])
        reopened = pairing.PairingStore(self.data)
        await reopened.load()
        self.assertIsNone(reopened.get(row["pairing_id"]))
        self.assertTrue(reopened.linux_worker_request_closed(KEY, OLD))

    async def test_old_schema_loads_but_corrupted_closed_history_fails_closed(self):
        codes = pairing.PairingStore(self.data)
        row, _ = await codes.create(device_key=KEY, worker_slot=2, request_id=OLD)
        payload = json.loads(codes.path.read_text())
        payload.pop("closed_linux_worker_requests", None)
        codes.path.write_text(json.dumps(payload))
        reopened = pairing.PairingStore(self.data)
        await reopened.load()
        self.assertIsNotNone(reopened.get(row["pairing_id"]))
        payload["closed_linux_worker_requests"] = ["invalid-digest"]
        codes.path.write_text(json.dumps(payload))
        before = codes.path.read_bytes()
        broken = pairing.PairingStore(self.data)
        with self.assertRaises(RuntimeError):
            await broken.create(device_key=KEY, worker_slot=3, request_id=OLD)
        self.assertEqual(codes.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
