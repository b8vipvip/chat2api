import asyncio
import json
import logging
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.config import Settings
from app.linux_worker_bridge_binding import install_linux_worker_bridge_binding_patch
from app.linux_workers import LinuxWorkerStore
from app.main import create_app
from app.runtime_contract import install_runtime_contract
from app.registry import ClientRegistry, token_hash
from app.runtime_logs import _transport_filter
from app.worker_socket_guard import WorkerSocketGuard


def test_worker_refill_and_rate_limited_warning(caplog):
    guard = WorkerSocketGuard()
    assert sum(guard.admit("worker", 0) for _ in range(1000)) == 6
    assert not guard.admit("worker", 4.9)
    assert guard.admit("worker", 5)
    assert len(caplog.records) == 1
    assert guard.admit("worker", 70)
    assert len(guard.accepted) == 1


def test_storm_does_not_evict_live_connection_or_block_other_worker(tmp_path):
    app = create_app(Settings(CHAT2API_DATA_DIR=tmp_path, CHAT2API_API_KEY="test-key"))
    install_runtime_contract(app)
    registry = app.state.registry
    with TestClient(app) as client:
        def url():
            cid, token = client.portal.call(registry.register, "worker", "Chrome", "1.0", {})
            return f"/ws/extensions/{cid}?token={token}", cid

        primary, cid = url()
        other, _ = url()
        with client.websocket_connect(primary) as live:
            assert live.receive_json()["type"] == "server.hello"
            registry.socket_guards[cid].credits = 0
            for _ in range(12):
                with pytest.raises(WebSocketDisconnect) as rejected:
                    with client.websocket_connect(primary):
                        pytest.fail("excess connection accepted")
                assert rejected.value.code == 1013
            assert registry.socket_guards[cid].generation == 1
            assert client.get("/version").status_code == 200
            with client.websocket_connect(other) as second:
                assert second.receive_json()["type"] == "server.hello"
                live.send_json({"type": "heartbeat"})
                assert live.receive_json()["type"] == "heartbeat.ack"


def test_three_worker_burst_coalesces_disk_io_preserving_identity_and_login(tmp_path):
    async def run():
        app = FastAPI()
        registry = app.state.registry = ClientRegistry(tmp_path)
        store = app.state.linux_workers = LinuxWorkerStore(tmp_path)
        install_linux_worker_bridge_binding_patch(app)
        sockets = {}
        for i in range(3):
            device = f"device-{i}"
            cid, _ = await registry.register(device, "Chrome", "1.0", {}, device_id=device)
            worker = store.enroll(store.create_enrollment(device)["code"], {"hostname": device})
            store.bind_extension(worker["worker_id"], cid, device)
            sockets[cid] = object()
            await registry.attach(cid, sockets[cid])
        with patch.object(store, "_save", wraps=store._save) as disk, \
             patch.object(registry, "save", wraps=registry.save) as clients:
            for i in range(1000):
                for cid, sock in sockets.items():
                    assert await registry.touch(cid, websocket=sock)
                    assert await registry.touch(cid, {"chatgpt_login_checked_at_ms": i}, websocket=sock)
            assert disk.call_count == clients.call_count == 0
            await registry.flush_telemetry()
            assert clients.call_count == 1
            assert json.loads(registry.path.read_text())["clients"][0]["metadata"]["chatgpt_login_checked_at_ms"] == 999
            assert await registry.touch(cid, {"chatgpt_login_state": "ready",
                                              "chatgpt_login_composer_ready": True}, websocket=sock)
            assert disk.call_count == 1
            assert store.worker_for_extension(cid)["metadata"]["bridge"]["chatgpt_logged_in"]
            _, token = await registry.rotate_token(cid)
            await registry.flush_telemetry()
            assert clients.call_count == 2
            assert json.loads(registry.path.read_text())["clients"][-1]["token_hash"] == token_hash(token)
            await registry.detach(cid, sock)
            await registry.delete_client(cid)
            assert not any(c["client_id"] == cid for c in json.loads(registry.path.read_text())["clients"])

    asyncio.run(run())


def test_console_query_redaction_preserves_uvicorn_formatter_arguments():
    for name, fmt, args in [
        ("uvicorn.error", '%s - "WebSocket %s" [accepted]', ("source", "/ws/extensions/a?token=hidden")),
        ("uvicorn.access", '%s - "%s %s HTTP/%s" %d', ("source", "GET", "/?x=1&token=hidden", "1.1", 200)),
    ]:
        record = logging.LogRecord(name, logging.INFO, "", 1, fmt, args, None)
        assert _transport_filter.filter(record)
        assert "hidden" not in record.getMessage() and len(record.args) == len(args)
