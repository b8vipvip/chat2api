"""Regression: controller command and heartbeat ownership follows the socket."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI, WebSocketDisconnect
from fastapi.testclient import TestClient

from app.linux_worker_patch import install_linux_worker_patch


class ControllerSocketEpochTest(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.app = FastAPI()
        self.app.state.settings = SimpleNamespace(
            data_dir=Path(self.scratch.name), resolved_public_url=lambda _: "https://fixture.invalid")
        install_linux_worker_patch(self.app)
        self.store = self.app.state.linux_workers
        enrollment = self.store.create_enrollment("fixture-controller")
        credentials = self.store.enroll(enrollment["code"], {"hostname": "fixture-controller"})
        self.wid = credentials["worker_id"]
        self.headers = {"X-Worker-ID": self.wid, "X-Worker-Token": credentials["worker_token"]}
        enrollment = self.store.create_enrollment("fixture-child")
        child = self.store.enroll(enrollment["code"], {"hostname": "fixture-child"})
        self.child = child["worker_id"]
        row = self.store.data["workers"][self.child]
        row["metadata"] = {"controller_worker_id": self.wid, "worker_slot": 2}
        self.store._save()

    def open_socket(self, client):
        return client.websocket_connect("/api/workers/connect", headers=self.headers)

    def heartbeat(self, socket, version, child_version=None):
        if child_version:
            socket.send_json({"type": "worker.heartbeat", "worker_id": self.child,
                              "data": {"agent_version": child_version}})
        socket.send_json({"type": "heartbeat", "data": {"agent_version": version}})
        self.assertEqual(socket.receive_json()["type"], "heartbeat.ack")

    def start_command(self, client, target):
        async def command():
            return await self.app.state.send_linux_worker_command(
                target, "health_check", {}, wait=True, timeout=5)
        return client.portal.start_task_soon(command)

    def test_old_finally_settles_only_old_command_and_preserves_new_session(self):
        with TestClient(self.app) as client, patch.object(
                self.app.state.worker_login_sessions, "revoke",
                wraps=self.app.state.worker_login_sessions.revoke) as revoke:
            old_context = self.open_socket(client)
            old = old_context.__enter__()
            try:
                self.heartbeat(old, "old-agent")
                old_waiter = self.start_command(client, self.wid)
                self.assertEqual(old.receive_json()["type"], "command")
                with self.open_socket(client) as new:
                    self.heartbeat(new, "new-agent")
                    new_waiter = self.start_command(client, self.child)
                    request = new.receive_json()
                    self.assertEqual(request["target_worker_id"], self.child)
                    # Exit the old ASGI task while the new command is still
                    # waiting for its response. Its finally is now complete.
                    old_context.__exit__(None, None, None)
                    old_context = None
                    self.assertEqual(old_waiter.result(timeout=3)["result"]["error"], "worker_disconnected")
                    self.assertFalse(new_waiter.done(), "old disconnect must not settle the new socket's command")
                    self.assertEqual(revoke.call_count, 0, "stale socket must not revoke current session")
                    new.send_json({"type": "command.result", "request_id": request["request_id"],
                                   "result": {"ok": True, "sentinel": "new-only"}})
                    self.assertEqual(new_waiter.result(timeout=3)["result"], {"ok": True, "sentinel": "new-only"})
                self.assertEqual(revoke.call_count, 1, "only the current socket's actual disconnect revokes")
            finally:
                if old_context is not None:
                    old_context.__exit__(None, None, None)

    def test_replaced_socket_cannot_publish_late_heartbeat_or_result(self):
        with TestClient(self.app) as client:
            old_context = self.open_socket(client)
            old = old_context.__enter__()
            try:
                self.heartbeat(old, "old-agent", "old-child")
                with self.open_socket(client) as new:
                    self.heartbeat(new, "new-agent", "new-child")
                    new_waiter = self.start_command(client, self.child)
                    request = new.receive_json()
                    # Deliver a synthetic stale result and a heartbeat fence
                    # from the replaced transport. On the old implementation
                    # the forged/replayed request ID wins and metadata regresses.
                    try:
                        old.send_json({"type": "command.result", "request_id": request["request_id"],
                                       "result": {"ok": False, "error": "stale-result"}})
                        self.heartbeat(old, "stale-agent", "stale-child")
                    except (WebSocketDisconnect, RuntimeError):
                        pass
                    self.assertEqual(self.store.data["workers"][self.wid]["agent_version"], "new-agent")
                    self.assertEqual(self.store.data["workers"][self.child]["agent_version"], "new-child")
                    new.send_json({"type": "command.result", "request_id": request["request_id"],
                                   "result": {"ok": True}})
                    self.assertEqual(new_waiter.result(timeout=3)["result"], {"ok": True})
                old_context.__exit__(None, None, None)
                old_context = None
            finally:
                if old_context is not None:
                    old_context.__exit__(None, None, None)

    def test_current_disconnect_finishes_own_pending_command(self):
        with TestClient(self.app) as client:
            with self.open_socket(client) as socket:
                self.heartbeat(socket, "current")
                waiting = self.start_command(client, self.child)
                self.assertEqual(socket.receive_json()["target_worker_id"], self.child)
            self.assertEqual(waiting.result(timeout=3)["result"], {"ok": False, "error": "worker_disconnected"})
            self.assertNotIn(self.wid, self.app.state.worker_sockets)

    def test_authentication_rechecked_after_websocket_accept(self):
        with TestClient(self.app) as client, patch.object(
                self.store, "authenticate", side_effect=[True, False]):
            with self.open_socket(client) as socket:
                socket.send_json({"type": "heartbeat", "data": {"agent_version": "must-not-attach"}})
                with self.assertRaises(WebSocketDisconnect) as disconnected:
                    socket.receive_json()
                self.assertEqual(disconnected.exception.code, 4401)
            self.assertNotIn(self.wid, self.app.state.worker_sockets)
