"""Regression tests for device-wide websocket command ownership."""

import asyncio
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scripts import linux_worker_device_controller as controller


class _Socket:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.sent = []
        self.entered = asyncio.Event()
        self.exited = asyncio.Event()

    async def __aenter__(self):
        self.entered.set()
        return self

    async def __aexit__(self, *args):
        self.exited.set()

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    async def recv(self):
        message = await self.incoming.get()
        if isinstance(message, Exception):
            raise message
        return json.dumps(message)

    def command(self, request_id, command, target="wrk_primary", **arguments):
        self.incoming.put_nowait({
            "type": "command", "request_id": request_id,
            "command": command, "target_worker_id": target, "arguments": arguments,
        })

    def result(self, request_id):
        return next((item["result"] for item in self.sent
                     if item.get("request_id") == request_id), None)


async def _wait_for(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(wait(), 6)


async def _idle_binding(*args):
    await asyncio.Future()


class CommandOwnershipTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.first = _Socket()
        self.second = _Socket()
        self.sockets = iter([self.first, self.second])
        self.child = {"worker_id": "wrk_original", "worker_slot": 2, "device_name": "test"}
        self.rows = [self.child]
        self.config = SimpleNamespace(read_text=lambda **kwargs: json.dumps({
            "worker_id": "wrk_primary", "worker_token": "local-fixture",
            "websocket_url": "ws://invalid.local",
        }))
        self.calls = []
        self.block_first = threading.Event()
        self.block_cancel = threading.Event()
        self.addCleanup(self.block_first.set)
        self.addCleanup(self.block_cancel.set)
        self.patches = [
            patch.object(controller, "CONFIG", self.config),
            patch.object(controller, "_registry_rows", lambda: list(self.rows)),
            patch.object(controller, "_health", lambda slot: {}),
            patch.object(controller, "_binding_loop", _idle_binding),
            patch.object(controller.websockets, "connect", lambda *args, **kwargs: next(self.sockets)),
            patch.object(controller, "_execute", self.execute),
        ]
        for mock in self.patches:
            mock.start()
            self.addCleanup(mock.stop)
        self.main = asyncio.create_task(controller.main())
        await asyncio.wait_for(self.first.entered.wait(), 2)

    async def asyncTearDown(self):
        # Ensure that even the failing baseline cannot leave host threads
        # running or cause IsolatedAsyncioTestCase's executor shutdown to hang.
        self.block_first.set()
        self.block_cancel.set()
        self.main.cancel()
        await asyncio.gather(self.main, return_exceptions=True)

    def execute(self, config, target, command, arguments):
        self.calls.append((command, target["worker_id"]))
        if command in {"remove_worker", "resource_diagnostic_collect"}:
            if not self.block_first.wait(6):
                raise RuntimeError("fixture wait timed out")
            if command == "remove_worker":
                self.rows.clear()
        elif command == "resource_diagnostic_cancel":
            if not self.block_cancel.wait(6):
                raise RuntimeError("fixture wait timed out")
        return {"ok": True}

    async def test_old_queue_invalidated_and_reconnect_keeps_running_operation_fenced(self):
        self.first.command("removal", "remove_worker")
        await _wait_for(lambda: ("remove_worker", "wrk_primary") in self.calls)
        self.first.command("stale", "health_check", "wrk_original")
        await _wait_for(lambda: self.first.incoming.empty())
        self.first.incoming.put_nowait(ConnectionError("fixture disconnected"))
        await asyncio.wait_for(self.second.entered.wait(), 5)
        self.second.command("new", "provision_worker")
        await _wait_for(lambda: self.second.incoming.empty())
        await asyncio.sleep(0.05)
        self.assertNotIn(("provision_worker", "wrk_primary"), self.calls)
        self.block_first.set()
        await _wait_for(lambda: self.second.result("new") is not None)
        self.assertNotIn(("health_check", "wrk_original"), self.calls)
        self.assertIsNone(self.second.result("removal"))
        self.assertIsNone(self.second.result("stale"))
        self.assertIsNone(self.first.result("removal"))
        self.assertIsNone(self.first.result("stale"))

    async def test_reconnected_cancel_can_interrupt_old_session_collect_without_old_result(self):
        self.first.command("old_collect", "resource_diagnostic_collect", "wrk_original", job_id="b" * 32)
        await _wait_for(lambda: ("resource_diagnostic_collect", "wrk_original") in self.calls)
        self.first.incoming.put_nowait(ConnectionError("fixture disconnected"))
        await asyncio.wait_for(self.second.entered.wait(), 5)
        self.second.command("new_cancel", "resource_diagnostic_cancel", "wrk_original", job_id="b" * 32)
        await _wait_for(lambda: ("resource_diagnostic_cancel", "wrk_original") in self.calls)
        self.block_first.set()
        self.block_cancel.set()
        await _wait_for(lambda: self.second.result("new_cancel") is not None)
        self.second.command("barrier", "health_check")
        await _wait_for(lambda: self.second.result("barrier") is not None)
        self.assertIsNone(self.second.result("old_collect"))
        self.assertIsNone(self.first.result("old_collect"))

    async def test_queued_target_revalidated_under_same_connection_fence(self):
        self.first.command("removal", "remove_worker")
        await _wait_for(lambda: ("remove_worker", "wrk_primary") in self.calls)
        self.first.command("stale", "health_check", "wrk_original")
        await _wait_for(lambda: self.first.incoming.empty())
        await asyncio.sleep(0.05)
        self.block_first.set()
        await _wait_for(lambda: self.first.result("stale") is not None)
        self.assertEqual(self.first.result("stale"), {"ok": False, "error": "unknown_target_worker"})
        self.assertNotIn(("health_check", "wrk_original"), self.calls)

    async def test_matching_diagnostic_cancel_can_interrupt_but_must_drain_before_reuse(self):
        self.first.command("collect", "resource_diagnostic_collect", "wrk_original", job_id="a" * 32)
        await _wait_for(lambda: ("resource_diagnostic_collect", "wrk_original") in self.calls)
        self.first.command("cancel", "resource_diagnostic_cancel", "wrk_original", job_id="a" * 32)
        await _wait_for(lambda: ("resource_diagnostic_cancel", "wrk_original") in self.calls)
        self.first.command("remove", "remove_worker")
        await _wait_for(lambda: self.first.incoming.empty())
        self.block_first.set()
        await asyncio.sleep(0.05)
        self.assertNotIn(("remove_worker", "wrk_primary"), self.calls)
        self.block_cancel.set()
        await _wait_for(lambda: self.first.result("remove") is not None)

    async def test_unmatched_diagnostic_cancel_cannot_bypass_lifecycle_fence(self):
        self.first.command("removal", "remove_worker")
        await _wait_for(lambda: ("remove_worker", "wrk_primary") in self.calls)
        self.first.command("cancel", "resource_diagnostic_cancel", "wrk_original", job_id="a" * 32)
        await _wait_for(lambda: self.first.incoming.empty())
        await asyncio.sleep(0.05)
        self.assertNotIn(("resource_diagnostic_cancel", "wrk_original"), self.calls)
        self.block_first.set()
        await _wait_for(lambda: self.first.result("cancel") is not None)
        self.assertEqual(self.first.result("cancel"), {"ok": False, "error": "unknown_target_worker"})
