import asyncio
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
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


def _exercise_worker_connection_generation(app):
    """Exercise the actual ingress and registry without external sockets."""
    class Socket:
        def __init__(self):
            self.incoming = asyncio.Queue()
            self.outgoing = asyncio.Queue()

        async def accept(self):
            pass

        async def close(self, code=1000, reason=None):
            self.incoming.put_nowait(WebSocketDisconnect(code))

        async def send_json(self, payload):
            self.outgoing.put_nowait(payload)

        async def receive_json(self):
            message = await self.incoming.get()
            if isinstance(message, Exception):
                raise message
            return message

    async def scenario():
        registry = app.state.registry
        cid, token = await registry.register("worker", "Chrome", "1.0", {})
        endpoint = next(route.endpoint for route in app.routes
                        if getattr(route, "path", None) == "/ws/extensions/{client_id}")
        old = Socket()
        old_task = asyncio.create_task(endpoint(old, cid, token))
        try:
            assert (await asyncio.wait_for(old.outgoing.get(), 2))["type"] == "server.hello"
            guard = registry.socket_guards[cid]
            for _ in range(2):
                old.incoming.put_nowait({"type": "heartbeat"})
                assert (await asyncio.wait_for(old.outgoing.get(), 2))["type"] == "heartbeat.ack"
            assert guard.generation == 1
            assert old._chat2api_worker_socket_generation == 1
            prior_heartbeat = (guard.last_heartbeat, guard.heartbeat_gap_ms)

            # Durable credential acknowledgement fails before socket install.
            # The still-current predecessor's generation and heartbeat are
            # unchanged even though another admission credit was consumed.
            registry.unacknowledged_worker_registrations[cid] = {"synthetic": True}
            async def failed_save():
                raise OSError("synthetic durable attach failure")
            failed = Socket()
            with patch.object(registry, "save", side_effect=failed_save):
                await asyncio.wait_for(endpoint(failed, cid, token), 2)
            assert registry.sockets[cid] is old
            assert failed.outgoing.empty()
            assert not hasattr(failed, "_chat2api_worker_socket_generation")
            assert guard.generation == 1
            assert guard.replacements == 0
            assert (guard.last_heartbeat, guard.heartbeat_gap_ms) == prior_heartbeat
            assert cid in registry.unacknowledged_worker_registrations

            # A genuine replacement advances only at installation, resetting
            # heartbeat evidence and retaining exact-socket detach ownership.
            replacement = Socket()
            replacement_task = asyncio.create_task(endpoint(replacement, cid, token))
            try:
                assert (await asyncio.wait_for(replacement.outgoing.get(), 2))["type"] == "server.hello"
                await asyncio.wait_for(old_task, 2)
                assert registry.sockets[cid] is replacement
                assert guard.generation == 2
                assert old._chat2api_worker_socket_generation == 1
                assert replacement._chat2api_worker_socket_generation == 2
                assert guard.replacements == 1
                assert guard.last_heartbeat is None and guard.heartbeat_gap_ms is None
                replacement.incoming.put_nowait({"type": "heartbeat"})
                assert (await asyncio.wait_for(replacement.outgoing.get(), 2))["type"] == "heartbeat.ack"
                assert guard.last_heartbeat is not None
            finally:
                await replacement.close()
                await asyncio.wait_for(replacement_task, 2)
        finally:
            if not old_task.done():
                await old.close()
                await asyncio.wait_for(old_task, 2)
            if registry._telemetry_timer is not None:
                registry._telemetry_timer.cancel()

    asyncio.run(scenario())


def test_failed_worker_attach_does_not_advance_live_generation(tmp_path):
    app = create_app(Settings(CHAT2API_DATA_DIR=tmp_path, CHAT2API_API_KEY="test-key"))
    _exercise_worker_connection_generation(app)


def test_production_entry_generation_survives_attach_wrappers(tmp_path):
    # Linux bridge, request stall and model-management wrap attach without
    # returning a value. The socket-bound diagnostic receipt must survive the
    # complete production entry composition without changing these contracts.
    script = (
        "from app.entry import app\n"
        "import runpy\n"
        "runpy.run_path('tests/test_worker_storm_guard.py')"
        "['_exercise_worker_connection_generation'](app)\n"
    )
    env = os.environ.copy()
    env.update(
        CHAT2API_DATA_DIR=str(tmp_path / "entry-data"),
        CHAT2API_API_KEY="synthetic-entry-key",
        CHAT2API_ADMIN_USERNAME="fixture-root",
        CHAT2API_ADMIN_PASSWORD="synthetic-fixture-password",
    )
    for name in ("WEB_CONCURRENCY", "UVICORN_WORKERS", "GUNICORN_WORKERS"):
        env.pop(name, None)
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
        env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
