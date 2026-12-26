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
    import time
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
            if device.get("system") == "Linux":
                state = app.state
                install = state.linux_worker_installs.data["installs"][device["device_id"]]
                controller_id = install["worker_id"]
                worker = state.linux_workers.data["workers"][controller_id]
                from datetime import datetime, timezone
                worker["last_seen_at"] = datetime.now(timezone.utc).isoformat()
                worker["metadata"]["worker_slot"] = 1
                class FakeSocket:
                    async def close(self, *args, **kwargs):
                        return None
                state.worker_sockets[controller_id] = FakeSocket()
                previous_sender = state.send_linux_worker_command
                scheduled_arguments = {}
                async def schedule_uninstall(target_id, command, arguments, *, wait, timeout):
                    assert target_id == controller_id and command == "uninstall_device"
                    assert wait and timeout == 30
                    assert arguments["device_id"] == device["device_id"]
                    assert arguments["server_url"] == origin
                    scheduled_arguments.update(arguments)
                    return {"result": {"ok": True, "scheduled": True, "delay_seconds": 15}}
                state.send_linux_worker_command = schedule_uninstall
                try:
                    pending = call("admin/unified-devices", {"device_key": device["device_key"],
                                    "confirm": "DELETE_DEVICE"}, method="DELETE")
                    assert pending["pending"] and not pending["deleted"]
                    assert state.linux_worker_installs.get(device["device_id"])["metadata"]["uninstall_state"] == "scheduled"
                    call("admin/unified-devices/workers", {"device_key": device["device_key"],
                         "request_id": "blocked-during-uninstall"}, status=409)
                    call("workers/device-uninstall/complete",
                         {"device_id": device["device_id"], "completion_token": "invalid-token-123456789012345678901234567890123456"}, status=403)
                    completed = call("workers/device-uninstall/complete",
                                     {"device_id": device["device_id"],
                                      "completion_token": scheduled_arguments["completion_token"]})
                    assert completed["deleted"] and not completed["already_completed"]
                    duplicate = call("workers/device-uninstall/complete",
                                     {"device_id": device["device_id"],
                                      "completion_token": scheduled_arguments["completion_token"]})
                    assert duplicate["deleted"] and duplicate["already_completed"]
                    assert state.linux_worker_installs.get(device["device_id"])["metadata"]["uninstall_state"] == "completed"
                    return {**pending, **completed}
                finally:
                    state.send_linux_worker_command = previous_sender
                    state.worker_sockets.pop(controller_id, None)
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
            ws.send_json({"type": "command.result", "request_id": cmd["request_id"], "result": {"ok": True,
                          "worker_id": cmd["arguments"]["worker_id"], "worker_slot": cmd["arguments"]["worker_slot"]}})
            ws.send_json({"type": "worker.heartbeat", "worker_id": child_id, "data": {
                "metadata": {"device_controller_revision": 130, "worker_slot": 1, "worker_pairing": {}}}})
            ws.send_json({"type": "heartbeat", "data": {"metadata": {"device_controller_revision": 130}}})
            assert ws.receive_json()["type"] == "heartbeat.ack"
            workers = call("admin/linux-devices")["data"][0]["workers"]
            assert [w["worker_slot"] for w in workers] == [1, 2]
            assert workers[1]["metadata"]["worker_pairing"]["pairing_id"] == l2["pairing_id"]
            for lifecycle_command in ("remove_worker_slot", "provision_worker", "uninstall_device", "cleanup_device", "preview_device_cleanup"):
                call("admin/linux-workers/" + controller["worker_id"] + "/commands",
                     {"command": lifecycle_command}, status=400)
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
            # Recreate a lost offline registry row only with this slot's ticket.
            original_secret = secret(l2)
            lost_id = bridge["client_id"]
            state = app.state
            state.registry.clients.pop(lost_id)
            ticket = call("workers/extension-binding-ticket", {}, headers=headers)
            restored = call("extensions/worker-bind", {"ticket": ticket["ticket"],
                            "device_id": "linux-profile-2", "client_id": lost_id, "client_token": bridge["token"]})
            assert restored["client_id"] != lost_id and code.bound_client_id == restored["client_id"]
            assert secret(l2) == original_secret
            # Adding to a running controller uses its socket, no new install.
            l3 = add(linux, "3")
            cmd = ws.receive_json()
            assert cmd["arguments"]["worker_slot"] == l3["worker_slot"] == 3
            third_id = cmd["arguments"]["worker_id"]
            former_id = "wrk_fixture_orphan_slot3"
            ws.send_json({"type": "command.result", "request_id": cmd["request_id"], "result": {
                "ok": False, "error": "worker_slot_already_owned",
                "worker_id": former_id, "worker_slot": 3}})
            orphan = ws.receive_json()
            assert orphan["command"] == "remove_worker_slot"
            assert orphan["arguments"] == {"worker_id": third_id, "worker_slot": 3,
                                           "expected_previous_worker_id": former_id}
            orphan_receipt = {"ok": True, "worker_id": third_id, "worker_slot": 3, "slot": 3,
                              "orphan_owner_removed": True, "previous_worker_id": former_id}
            ws.send_json({"type": "command.result", "request_id": orphan["request_id"], "result": orphan_receipt})
            for _ in range(200):
                if state.linux_workers.data["workers"][third_id]["metadata"]["provision_state"] == "provisioning_unknown":
                    break
                time.sleep(0.02)
            else:
                raise AssertionError("Unverified orphan ACK incorrectly allowed reprovision")
            assert state.pairings.get(l3["pairing_id"])
            for _ in range(200):
                if controller["worker_id"] not in state.worker_authorizations.tasks:
                    break
                time.sleep(0.02)
            assert controller["worker_id"] not in state.worker_authorizations.tasks
            state.worker_authorizations.retry_at[controller["worker_id"]] = 0
            ws.send_json({"type": "heartbeat", "data": {"agent_version": LINUX_WORKER_DEVICE_CONTROLLER_VERSION}})
            assert ws.receive_json()["type"] == "heartbeat.ack"
            retry = ws.receive_json()
            assert retry["command"] == "provision_worker" and retry["arguments"]["worker_id"] == third_id
            ws.send_json({"type": "command.result", "request_id": retry["request_id"], "result": {
                "ok": False, "error": "worker_slot_already_owned", "worker_id": former_id, "worker_slot": 3}})
            orphan = ws.receive_json()
            assert orphan["command"] == "remove_worker_slot" and orphan["arguments"]["expected_previous_worker_id"] == former_id
            ws.send_json({"type": "command.result", "request_id": orphan["request_id"],
                          "result": {**orphan_receipt, "host_cleanup_verified": True}})
            retry = ws.receive_json()
            assert retry["command"] == "provision_worker" and retry["arguments"]["worker_id"] == third_id
            ws.send_json({"type": "command.result", "request_id": retry["request_id"],
                          "result": {"ok": True, "worker_id": third_id, "worker_slot": 3}})
            # Delete a child Worker through the real DELETE route while the
            # primary Agent is connected. The host ACK must precede revocation.
            import concurrent.futures
            child = next(w for w in workers if w["worker_slot"] == 2)
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                path = "admin/linux-devices/" + linux["device_id"] + "/cleanup"
                call(path, {}, status=409)
                call(path + "-preview", {"path": "/tmp"}, status=400)
                # Legacy controller previews must not authorize destructive
                # cleanup when apt/journal scope and partial estimates are absent.
                legacy_estimate = pool.submit(call, path + "-preview", {}, status=502)
                legacy_cmd = ws.receive_json()
                assert legacy_cmd["command"] == "preview_device_cleanup" and legacy_cmd["arguments"] == {}
                ws.send_json({"type": "command.result", "request_id": legacy_cmd["request_id"],
                              "result": {"ok": True, "preview": True, "estimated_bytes": 42, "temp_files": 1}})
                assert "confirmation" not in legacy_estimate.result(timeout=15)
                call(path, {"confirmation": "legacy"}, status=409)

                estimate = pool.submit(call, path + "-preview", {})
                preview_cmd = ws.receive_json()
                assert preview_cmd["command"] == "preview_device_cleanup" and preview_cmd["arguments"] == {}
                scope = {"ok": True, "preview": True, "scope_version": 1,
                         "estimated_bytes": 42, "apt_cache_estimated_bytes": 30,
                         "temp_estimated_bytes": 12, "apt_cache_estimate_complete": False,
                         "journal_estimated_bytes": None, "journal_retention_days": 14,
                         "temp_files": 1, "limited": 0}
                ws.send_json({"type": "command.result", "request_id": preview_cmd["request_id"],
                              "result": scope})
                accepted = estimate.result(timeout=15)
                assert accepted["preview"] == scope
                ticket = {"confirmation": accepted["confirmation"]}
                call(path, {"confirmation": "bad"}, status=409)
                cleanup = pool.submit(call, path, ticket)
                cleanup_cmd = ws.receive_json()
                assert cleanup_cmd["command"] == "cleanup_device" and cleanup_cmd["arguments"] == {}
                assert cleanup_cmd["target_worker_id"] == controller["worker_id"]
                ws.send_json({"type": "command.result", "request_id": cleanup_cmd["request_id"],
                              "result": {"ok": True, "scope_version": 1, "freed_bytes": 42,
                                         "cleaned": ["apt_download_cache"], "skipped": []}})
                assert cleanup.result(timeout=15)["cleanup"]["freed_bytes"] == 42
                call(path, ticket, status=409)
                failed_delete = pool.submit(call, "admin/linux-workers/" + child["worker_id"],
                                            None, method="DELETE", status=502)
                failed_removal = ws.receive_json()
                assert failed_removal["command"] == "remove_worker_slot"
                ws.send_json({"type": "command.result", "request_id": failed_removal["request_id"],
                              "result": {"ok": False, "error": "simulated_worker_stop_failure"}})
                failure = failed_delete.result(timeout=15)
                assert "未完成卸载" in failure["detail"]
                still_present = app.state.linux_workers.data["workers"][child["worker_id"]]
                assert still_present["metadata"].get("provision_state") != "deprovisioning"

                for bad_ack in ({"ok": True, "worker_id": child_id, "worker_slot": 2, "slot": 2},
                                {"ok": True, "worker_id": child_id, "worker_slot": 2, "slot": 2, "host_cleanup_verified": 1},
                                {"ok": True}, {"ok": True, "worker_id": child["worker_id"], "worker_slot": 3},
                                {"ok": True, "worker_id": "wrk_other", "worker_slot": 2},
                                {"ok": False, "error": "worker_disconnected"}):
                    uncertain = pool.submit(call, "admin/linux-workers/" + child["worker_id"],
                                            None, method="DELETE", status=502)
                    sent = ws.receive_json()
                    assert sent["command"] == "remove_worker_slot"
                    ws.send_json({"type": "command.result", "request_id": sent["request_id"], "result": bad_ack})
                    assert uncertain.result(timeout=15)["detail"]
                    assert state.linux_workers.data["workers"][child_id]["metadata"]["provision_state"] == "deprovisioning"
                    assert secret(l2) == original_secret
                    assert state.linux_workers.data["workers"][child_id]["slot_cleanup"]["phase"] == "cleanup_pending"
                    assert not state.linux_workers.data["workers"][child_id]["slot_cleanup"].get("host_cleanup_verified")

                pending_delete = pool.submit(call, "admin/linux-workers/" + child["worker_id"],
                                             None, method="DELETE", status=200)
                removal = ws.receive_json()
                assert removal["command"] == "remove_worker_slot"
                assert removal["target_worker_id"] == controller["worker_id"]
                assert removal["arguments"] == {"worker_id": child["worker_id"], "worker_slot": 2}
                ws.send_json({"type": "command.result", "request_id": removal["request_id"],
                              "result": {"ok": True, "worker_id": child_id, "worker_slot": 2, "slot": 2,
                                         "host_cleanup_verified": True, "removed": ["chrome_unit", "xvfb_unit", "chrome_profile"]}})
                deleted = pending_delete.result(timeout=15)
            assert deleted["deleted"] and deleted["host_removed"]
            remaining = call("admin/linux-devices")["data"][0]["workers"]
            assert [w["worker_slot"] for w in remaining] == [1, 3]
            assert all(w["worker_id"] != child["worker_id"] for w in remaining)
            # Delayed replay of the logically closed add must not recreate it
            # even before a different authorized request reuses the free slot.
            call("admin/unified-devices/workers", {"device_key": linux["device_key"], "request_id": "2"}, status=409)
            assert [w["worker_slot"] for w in call("admin/linux-devices")["data"][0]["workers"]] == [1, 3]
            reused = add(linux, "after-host-delete-slot-reuse")
            assert reused["worker_slot"] == 2
            reused_worker = next(
                w for w in app.state.linux_workers.data["workers"].values()
                if (w.get("metadata") or {}).get("worker_pairing", {}).get("pairing_id") == reused["pairing_id"]
            )
            assert reused_worker["worker_id"] != child["worker_id"]
            recreate = ws.receive_json()
            assert recreate["command"] == "provision_worker"
            assert recreate["arguments"]["worker_slot"] == 2
            assert recreate["arguments"]["worker_id"] == reused_worker["worker_id"]
            ws.send_json({"type": "command.result", "request_id": recreate["request_id"],
                          "result": {"ok": True, "worker_id": reused_worker["worker_id"], "worker_slot": 2}})
            call("admin/unified-devices/workers", {"device_key": linux["device_key"], "request_id": "2"}, status=409)
            active_replay = call("admin/unified-devices/workers", {"device_key": linux["device_key"],
                                "request_id": "after-host-delete-slot-reuse"})
            assert active_replay["reused"] and active_replay["worker_id"] == reused_worker["worker_id"]
            assert [w["worker_slot"] for w in call("admin/linux-devices")["data"][0]["workers"]] == [1, 2, 3]
        call("admin/linux-devices/" + linux["device_id"] + "/cleanup", {}, status=409)
        assert len(call("admin/linux-devices")["data"]) == 1
        # Enrolling an empty host must not mint a Worker or a usable binding ticket.
        empty = create("Linux")
        bare = enroll(empty)
        empty_auth = {"x-worker-id": bare["worker_id"], "x-worker-token": bare["worker_token"]}
        call("workers/extension-binding-ticket", {}, headers=empty_auth, status=409)
        call("workers/extension-binding-ticket", {}, headers={**empty_auth, "x-target-worker-id": reused_worker["worker_id"]}, status=403)
        assert not any(c["device_key"] == empty["device_key"] for c in call("admin/extensions")["pairing_codes"])
        assert add(empty, "first")["worker_slot"] == 1
        assert call("workers/extension-binding-ticket", {}, headers=empty_auth)["ticket"]
        remove(empty)
        assert len(remove(linux)["pairing_ids"]) == 3
        assert len(call("admin/extensions")["pairing_codes"]) == 2
        remove(win)
        assert not call("admin/extensions")["pairing_codes"]
        assert not call("admin/extensions")["windows_devices"]

        # Simulate an already installed v127 device with a v130 heartbeat, an
        # existing primary secret and an unpaired child sharing the old ID.
        legacy = create("Linux")
        primary = enroll(legacy)
        state = app.state
        install = state.linux_worker_installs.data["installs"][legacy["device_id"]]
        old = call("admin/pairing-codes", {"name": "legacy"})
        pid = old["pairing"]["pairing_id"]
        registered = call("extensions/register", {"device_id": "old-profile-id"},
                          headers={"x-pairing-code": old["code"]})
        store = state.linux_workers
        host = store.data["workers"][primary["worker_id"]]
        host["metadata"].update(controller_only=False, device_pairing_id=pid)
        store.bind_extension(primary["worker_id"], registered["client_id"], "old-profile-id")
        install["metadata"].update(worker_scoped=False, pairing_id=pid)
        from app.linux_worker_device_authority_v124_patch import _create_controller_child
        previous_child = _create_controller_child(store, device=legacy, primary=host, slot=2)
        child_meta = store.data["workers"][previous_child["worker_id"]]["metadata"]
        child_meta.update(device_controller_revision=130, shared_device_pairing=True, device_pairing_id=pid,
                          provision_state="provisioning_unknown")
        migrated = call("admin/linux-devices")["data"][0]
        assert migrated["worker_count"] == 2
        assert migrated["workers"][0]["extension_client_id"] == registered["client_id"]
        assert secret(old["pairing"]) == old["code"]
        second_pid = migrated["workers"][1]["metadata"]["worker_pairing"]["pairing_id"]
        assert second_pid != pid
        retry = call("admin/linux-devices/" + legacy["device_id"] + "/workers", {})
        assert retry["reused"] and retry["worker_id"] == previous_child["worker_id"]
        assert retry["worker"]["pairing_id"] == second_pid
        assert len(call("admin/extensions")["pairing_codes"]) == 2
        assert not call("admin/linux-legacy-records")["workers"]
        assert len(remove(legacy)["pairing_ids"]) == 2


def test_provision_failure_preserves_helper_exit_without_leaking_stderr():
    from app.linux_worker_device_authority_v124_patch import _provision_failure

    result = {"error": "worker_provision_failed", "helper_exit_code": 17, "detail": "private logs"}
    assert _provision_failure(result, ValueError()) == "worker_provision_failed · exit=17"
    assert _provision_failure({"error": "pair-private"}, TimeoutError()) == "TimeoutError"


if __name__ == "__main__":
    scenario()
