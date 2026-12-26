"""Restart the ASGI server processes against the same isolated Worker stores."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]


def test_child_cleanup_survives_restart_disconnect_and_partial_revoke(tmp_path):
    env = dict(os.environ, CHAT2API_DATA_DIR=str(tmp_path), PYTHONPATH=str(ROOT),
               CHAT2API_PAIRING_CODE="", CHAT2API_ADMIN_PASSWORD="Fixture-WorkerCleanup-Only")
    for step in ["reserve", "lost-ack", "false-ack", "verified",
                 "legacy-checkpoint", "legacy-false-ack", "legacy-reverified", "finish"]:
        subprocess.run([sys.executable, str(Path(__file__).resolve()), step], cwd=ROOT, env=env,
                       timeout=35, check=True)


def wait_until(predicate):
    for _ in range(250):
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("Worker cleanup did not reach expected phase")


def scenario(step):
    from fastapi.testclient import TestClient
    from app.entry import app
    from app.runtime_contract import LINUX_WORKER_DEVICE_CONTROLLER_VERSION as version

    origin = "https://testserver"
    state = app.state
    fixture = state.settings.data_dir / "cleanup-fixture.json"
    workers = state.linux_workers.data["workers"]
    with TestClient(app, base_url=origin, headers={"Origin": origin}) as client:
        def api(route, body=None, method=None, headers=None, status=200):
            response = client.request(method or ("GET" if body is None else "POST"), "/api/" + route,
                                      json=body, headers=headers or {})
            assert response.status_code == status, (route, response.status_code)
            return response.json()

        api("admin/auth/login", {"username": "admin", "password": os.environ["CHAT2API_ADMIN_PASSWORD"]})
        if step == "reserve":
            device = api("admin/unified-devices", {"device_name": "fixture", "system": "Linux"})
            for num in [1, 2]:
                created = api("admin/unified-devices/workers", {
                    "device_key": device["device_key"], "request_id": str(num)})
            parts = shlex.split(device["install_command"])
            auth = api("workers/enroll", {"enroll_code": parts[parts.index("--enroll-code") + 1],
                                          "platform": "linux", "agent_version": version})
            primary = auth["worker_id"]
            headers = {"x-worker-id": primary, "x-worker-token": auth["worker_token"]}
            with client.websocket_connect("/api/workers/connect", headers=headers) as ws:
                msg = ws.receive_json()
                assert msg["command"] == "provision_worker"
                child = msg["arguments"]["worker_id"]
                ws.send_json({"type": "command.result", "request_id": msg["request_id"],
                              "result": {"ok": True, "worker_id": child, "worker_slot": 2}})
                wait_until(lambda: workers[child]["metadata"]["provision_state"] == "provisioned")
                ids = []
                for slot, worker in enumerate([primary, child], 1):
                    ticket = api("workers/extension-binding-ticket", {},
                                 headers={**headers, "x-target-worker-id": worker})
                    ids.append(api("extensions/worker-bind", {"ticket": ticket["ticket"],
                                                              "device_id": f"device-profile-{slot}"})["client_id"])
                client_id = ids[1]
                state.broker.requests["active"] = SimpleNamespace(client_id=client_id, completed_mono=None)
                route = "admin/linux-workers/" + child
                api(route, method="DELETE", status=409)
                assert not workers[child].get("slot_cleanup")
                pending = api(route + "?resume=1", method="DELETE")
                assert pending["pending"] and not pending["deleted"] and "在途" in pending["detail"]
                assert state.registry.removing_worker_clients == {client_id}
                assert not state.registry.chatgpt_routing_ready(client_id)
                api("workers/extension-binding-ticket", {}, headers={**headers, "x-target-worker-id": child},
                    status=409)
                api("admin/linux-workers/" + primary + "?resume=1", method="DELETE", status=409)
                state.broker.requests.pop("active")
            wait_until(lambda: primary not in state.worker_sockets)
            offline = api(route + "?resume=1", method="DELETE")
            assert offline["pending"] and "离线" in offline["detail"]
            assert state.pairings.get(created["worker"]["pairing_id"]).bound_client_id == client_id
            fixture.write_text(json.dumps([headers, child, ids, created["worker"]["pairing_id"], device["device_key"]]))
            return

        headers, child, ids, pairing_id, key = json.loads(fixture.read_text())
        primary = headers["x-worker-id"]
        assert workers[primary]["extension_client_id"] == ids[0]
        assert state.registry.removing_worker_clients == {ids[1]}
        assert workers[child]["slot_cleanup"]["worker_id"] == child
        if step == "legacy-checkpoint":
            # Simulate the precise old-release checkpoint after some stores
            # were already revoked, but before the Worker row could commit.
            job = workers[child]["slot_cleanup"]
            assert job["phase"] == "cleanup_verified" and job["host_cleanup_verified"] is True
            assert not state.pairings.get(pairing_id) and ids[1] not in state.registry.clients
            job.pop("receipt_version")
            job.pop("host_cleanup_verified")
            state.linux_workers._save()
            pending = api("admin/linux-workers/" + child + "?resume=1", method="DELETE")
            assert pending["pending"] and not pending["deleted"]
            assert workers[child]["slot_cleanup"]["legacy_verified_recheck"] is True
            assert workers[child]["slot_cleanup"]["phase"] == "cleanup_pending"
            return
        if step == "finish":
            assert workers[child]["slot_cleanup"]["phase"] == "cleanup_verified"
            assert workers[child]["slot_cleanup"]["receipt_version"] == 1
            assert workers[child]["slot_cleanup"]["host_cleanup_verified"] is True
            assert not state.pairings.get(pairing_id)
            # A read/prepare cannot recreate the authorization in this gap.
            before = api("admin/linux-devices")["data"][0]
            assert before["worker_count"] == 2 and not state.pairings.get(pairing_id)
            with client.websocket_connect("/api/workers/connect", headers=headers) as ws:
                wait_until(lambda: child not in workers)
                ws.send_json({"type": "heartbeat", "data": {"agent_version": version}})
                assert ws.receive_json()["type"] == "heartbeat.ack"
                assert ids[1] not in state.registry.clients and ids[0] in state.registry.clients
                assert not state.registry.removing_worker_clients
                assert not state.pairings.get(pairing_id)
                # This server process restarted after pairing deletion. The
                # old add request remains closed despite slot 2 being free.
                api("admin/unified-devices/workers", {"device_key": key, "request_id": "2"}, status=409)
                replacement = api("admin/unified-devices/workers", {"device_key": key, "request_id": "replacement"})
                assert replacement["worker"]["worker_slot"] == 2 and replacement["worker_id"] != child
                command = ws.receive_json()
                assert command["command"] == "provision_worker"
                assert command["arguments"]["worker_id"] == replacement["worker_id"]
                ws.send_json({"type": "command.result", "request_id": command["request_id"],
                              "result": {"ok": True, "worker_id": replacement["worker_id"], "worker_slot": 2}})
                api("admin/unified-devices/workers", {"device_key": key, "request_id": "2"}, status=409)
                replay = api("admin/unified-devices/workers", {"device_key": key, "request_id": "replacement"})
                assert replay["reused"] and replay["worker_id"] == replacement["worker_id"]
            return

        if step in {"verified", "legacy-reverified"}:
            original_save = state.linux_workers._save
            def interrupt_final_save():
                if child not in workers:
                    raise OSError("simulated shutdown after pairing deletion")
                return original_save()
            state.linux_workers._save = interrupt_final_save
        with client.websocket_connect("/api/workers/connect", headers=headers) as ws:
            msg = ws.receive_json()
            assert msg["command"] == "remove_worker_slot" and msg["target_worker_id"] == primary
            assert msg["arguments"] == {"worker_id": child, "worker_slot": 2}
            if step == "lost-ack":
                return  # Drop the socket with the host outcome still unknown.
            receipt = {"ok": True, "worker_id": child, "worker_slot": 2, "already_removed": True}
            if step not in {"false-ack", "legacy-false-ack"}:
                receipt["host_cleanup_verified"] = True
            ws.send_json({"type": "command.result", "request_id": msg["request_id"], "result": receipt})
            wait_until(lambda: primary not in state.worker_authorizations.tasks)
            job = workers[child]["slot_cleanup"]
            if step in {"false-ack", "legacy-false-ack"}:
                assert job["phase"] == "cleanup_pending" and "host_cleanup_verified" not in job
                assert state.registry.removing_worker_clients == {ids[1]}
                if step == "false-ack":
                    assert state.pairings.get(pairing_id).bound_client_id == ids[1]
                    assert ids[1] in state.registry.clients
                else:
                    assert job["legacy_verified_recheck"] is True
                    assert not state.pairings.get(pairing_id) and ids[1] not in state.registry.clients
            else:
                assert job["phase"] == "cleanup_verified" and job["receipt_version"] == 1
                assert job["host_cleanup_verified"] is True
                assert not state.pairings.get(pairing_id) and ids[1] not in state.registry.clients
            assert workers[primary]["extension_client_id"] == ids[0]


if __name__ == "__main__":
    scenario(sys.argv[1])


def test_drain_blocks_a_waiting_send_but_preserves_cancel_and_sibling(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock
    import pytest
    from app.registry import ClientRegistry

    async def exercise():
        registry = ClientRegistry(tmp_path)
        for name in ("primary", "child"):
            registry.clients[name] = SimpleNamespace(connection_enabled=True, metadata={})
            registry.sockets[name] = SimpleNamespace(send_json=AsyncMock())
        registry.chatgpt_routing_ready = lambda _: True
        lock = registry.socket_locks["child"] = asyncio.Lock()
        async with lock:
            task = asyncio.create_task(registry.send("child", {"type": "chat.request"}))
            await asyncio.sleep(0)
            assert not task.done()
            registry.removing_worker_clients.add("child")
        with pytest.raises(RuntimeError, match="draining"):
            await task
        assert registry.online_client_ids() == ["primary"]
        registry.sockets["child"].send_json.assert_not_awaited()
        registry.request_broker = SimpleNamespace(requests={
            "old": SimpleNamespace(client_id="child", dispatch_socket=registry.sockets["child"])})
        cancel = {"type": "chat.cancel", "request_id": "old"}
        await registry.send("child", cancel)
        registry.sockets["child"].send_json.assert_awaited_once_with(cancel)

    asyncio.run(exercise())
