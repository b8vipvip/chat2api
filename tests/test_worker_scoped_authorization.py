"""Run the actual ASGI patch stack with isolated storage and a simulated Agent."""
import os
from pathlib import Path
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_production_worker_authorization(tmp_path):
    env = dict(os.environ, CHAT2API_DATA_DIR=str(tmp_path), CHAT2API_PAIRING_CODE="",
               CHAT2API_ADMIN_PASSWORD="Test-Worker-Auth-Only-1729", PYTHONPATH=str(ROOT))
    subprocess.run([sys.executable, str(Path(__file__).resolve())], cwd=ROOT, check=True, timeout=60, env=env)


def scenario():
    import asyncio
    from fastapi.testclient import TestClient
    from app.entry import app
    from app.pairing import PairingStore
    from app.runtime_contract import LINUX_WORKER_DEVICE_CONTROLLER_VERSION

    origin = "https://testserver"
    with TestClient(app, base_url=origin, headers={"Origin": origin}) as client:
        def call(path, body=None, *, method=None, status=200, headers=None):
            response = client.request(method or ("POST" if body is not None else "GET"), "/api/" + path,
                                      json=body, headers=headers or {})
            assert response.status_code == status, (path, response.status_code)
            return response.json()

        def create(system):
            return call("admin/unified-devices", {"device_name": "同名设备", "system": system})

        def add(device, request_id):
            return call("admin/unified-devices/workers", {"device_key": device["device_key"],
                                                          "request_id": request_id})["worker"]

        def secret(code):
            return call("admin/pairing-codes/" + code["pairing_id"] + "/secret")["code"]

        def remove(device):
            return call("admin/unified-devices", {"device_key": device["device_key"],
                                                  "confirm": "DELETE_DEVICE"}, method="DELETE")

        def enroll(device):
            parts = shlex.split(device["install_command"])
            assert "--pairing-code" not in parts
            code = parts[parts.index("--enroll-code") + 1]
            return call("workers/enroll", {"enroll_code": code, "platform": "linux",
                                           "agent_version": LINUX_WORKER_DEVICE_CONTROLLER_VERSION})

        call("admin/unified-devices", {"device_name": "no", "system": "Linux"}, status=401)
        call("admin/auth/login", {"username": "admin", "password": os.environ["CHAT2API_ADMIN_PASSWORD"]})
        call("admin/unified-devices", {"device_name": "  ", "system": "Windows"}, status=422)
        call("admin/unified-devices", {"device_name": "test", "system": "Mac"}, status=422)
        win, linux = create("Windows"), create("Linux")
        assert "install_command" not in win
        assert call("admin/extensions")["pairing_codes"] == []
        assert call("admin/linux-devices")["data"][0]["worker_count"] == 0
        remove(create("Windows"))
        first, second = add(win, "a"), add(win, "b")
        assert add(win, "a")["pairing_id"] == first["pairing_id"]
        assert first["worker_slot"] == 1 and second["worker_slot"] == 2
        raw = [secret(first), secret(second)]
        assert raw[0] != raw[1]
        ids = []
        for index, value in enumerate(raw):
            bridge = call("extensions/register", {"device_id": f"profile-{index}", "metadata": {"platform_os": "win"}},
                          headers={"x-pairing-code": value})
            ids.append(bridge["client_id"])
        assert ids[0] != ids[1]
        call("extensions/register", {"device_id": "other-profile"}, headers={"x-pairing-code": raw[0]}, status=409)
        call("admin/unified-devices", {"device_key": win["device_key"], "device_name": "Windows office"},
             method="PATCH")
        rows = call("admin/extensions")["pairing_codes"]
        assert all(c["name"] == "Windows office" and c["device_key"] == win["device_key"] for c in rows)
        assert not any(value in str(rows) for value in raw)
        # Two reservations made before installation must survive a reload.
        l1, l2 = add(linux, "1"), add(linux, "2")
        stored = PairingStore(app.state.settings.data_dir)
        asyncio.run(stored.load())
        assert stored.windows_devices[win["device_key"]] == "Windows office"
        assert stored.get(l2["pairing_id"]).worker_slot == 2
        assert asyncio.run(stored.reveal_or_rotate(l1["pairing_id"])) == (secret(l1), False)
        assert secret(l1) != secret(l2)
        assert secret(l1) not in str(call("admin/linux-devices"))
        assert call("admin/linux-devices")["data"][0]["worker_count"] == 2
        call("extensions/register", {"device_id": "other-profile"}, headers={"x-pairing-code": secret(l1)}, status=409)
        controller = enroll(linux)
        auth = {"x-worker-id": controller["worker_id"], "x-worker-token": controller["worker_token"]}
        with client.websocket_connect("/api/workers/connect", headers=auth) as ws:
            cmd = ws.receive_json()
            assert cmd["command"] == "provision_worker" and cmd["arguments"]["worker_slot"] == 2
            assert "pair-" not in str(cmd)
            child_id = cmd["arguments"]["worker_id"]
            ws.send_json({"type": "command.result", "request_id": cmd["request_id"], "result": {"ok": True}})
            ws.send_json({"type": "worker.heartbeat", "worker_id": child_id, "data": {
                "metadata": {"device_controller_revision": 130, "worker_slot": 1, "worker_pairing": {}}}})
            ws.send_json({"type": "heartbeat", "data": {"metadata": {"device_controller_revision": 130}}})
            assert ws.receive_json()["type"] == "heartbeat.ack"
            workers = call("admin/linux-devices")["data"][0]["workers"]
            assert [w["worker_slot"] for w in workers] == [1, 2]
            assert workers[1]["metadata"]["worker_pairing"]["pairing_id"] == l2["pairing_id"]
            assert not call("admin/linux-legacy-records")["workers"]
            for slot, worker in enumerate(workers, 1):
                headers = {**auth, "x-target-worker-id": worker["worker_id"]}
                ticket = call("workers/extension-binding-ticket", {}, headers=headers)
                claim = {"ticket": ticket["ticket"], "device_id": f"linux-profile-{slot}"}
                bridge = call("extensions/worker-bind", claim)
                call("extensions/worker-bind", claim, status=401)
                assert bridge["bound"] and bridge["worker_id"] == worker["worker_id"]
                code = app.state.pairings.get((l1 if slot == 1 else l2)["pairing_id"])
                assert code.bound_client_id == bridge["client_id"]
            # Adding to a running controller uses its socket, no new install.
            l3 = add(linux, "3")
            cmd = ws.receive_json()
            assert cmd["arguments"]["worker_slot"] == l3["worker_slot"] == 3
            ws.send_json({"type": "command.result", "request_id": cmd["request_id"], "result": {"ok": True}})
        assert len(call("admin/linux-devices")["data"]) == 1
        # Enrolling an empty host must not mint a Worker or a usable binding ticket.
        empty = create("Linux")
        bare = enroll(empty)
        empty_auth = {"x-worker-id": bare["worker_id"], "x-worker-token": bare["worker_token"]}
        call("workers/extension-binding-ticket", {}, headers=empty_auth, status=409)
        call("workers/extension-binding-ticket", {}, headers={**empty_auth, "x-target-worker-id": child_id}, status=403)
        assert not any(c["device_key"] == empty["device_key"] for c in call("admin/extensions")["pairing_codes"])
        assert add(empty, "first")["worker_slot"] == 1
        assert call("workers/extension-binding-ticket", {}, headers=empty_auth)["ticket"]
        remove(empty)
        assert len(remove(linux)["pairing_ids"]) == 3
        assert len(call("admin/extensions")["pairing_codes"]) == 2
        remove(win)
        assert not call("admin/extensions")["pairing_codes"]
        assert not call("admin/extensions")["windows_devices"]


if __name__ == "__main__":
    scenario()
