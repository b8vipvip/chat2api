from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

from fastapi import FastAPI

from app.worker_upgrade_drain_patch import install_worker_upgrade_drain_patch



def client_maintenance_active(client) -> bool:
    marker = (getattr(client, "metadata", None) or {}).get("worker_maintenance")
    return isinstance(marker, dict) and marker.get("active") is True


def test_upgrade_command_waits_for_all_same_host_requests_before_restarting(tmp_path) -> None:
    workers = {
        "wrk_primary": {
            "worker_id": "wrk_primary",
            "platform": "linux",
            "hostname": "ubuntu-worker",
            "device_id": "device-1",
            "extension_client_id": "ext_primary",
            "metadata": {},
        },
        "wrk_slot2": {
            "worker_id": "wrk_slot2",
            "platform": "linux",
            "hostname": "ubuntu-worker",
            "device_id": "device-1",
            "extension_client_id": "ext_slot2",
            "metadata": {},
        },
    }
    store = SimpleNamespace(data={"workers": workers}, _lock=threading.RLock())
    registry = SimpleNamespace(
        clients={
            "ext_primary": SimpleNamespace(metadata={}),
            "ext_slot2": SimpleNamespace(metadata={}),
        },
        chatgpt_routing_ready=lambda client_id: True,
        online_client_ids=lambda: ["ext_primary", "ext_slot2"],
    )
    broker = SimpleNamespace(
        client_active_requests={
            "ext_primary": {"req_primary": 1},
            "ext_slot2": {"req_slot2": 1},
        },
        client_requests={},
        requests={},
    )
    sent: list[tuple[str, str]] = []

    async def send(worker_id, command, arguments, *, wait, timeout):
        sent.append((worker_id, command))
        return {"accepted": True, "result": {"ok": True, "scheduled": True}}

    app = FastAPI()
    app.state.linux_workers = store
    app.state.registry = registry
    app.state.broker = broker
    app.state.send_linux_worker_command = send
    app.state.worker_upgrade_drain_timeout_seconds = 2.0
    app.state.worker_upgrade_drain_settle_seconds = 0.05
    install_worker_upgrade_drain_patch(app)

    async def scenario():
        task = asyncio.create_task(
            app.state.send_linux_worker_command(
                "wrk_primary", "upgrade_worker", {}, wait=True, timeout=20
            )
        )
        await asyncio.sleep(0.05)

        # Selection remains available; the canonical Broker FIFO sees the
        # maintenance marker and queues new requests without dispatching them.
        assert registry.chatgpt_routing_ready("ext_primary") is True
        assert registry.chatgpt_routing_ready("ext_slot2") is True
        assert registry.online_client_ids() == ["ext_primary", "ext_slot2"]
        assert client_maintenance_active(registry.clients["ext_primary"])
        assert client_maintenance_active(registry.clients["ext_slot2"])
        assert sent == []

        broker.client_active_requests["ext_primary"] = {}
        broker.client_active_requests["ext_slot2"] = {}
        result = await task

        assert result["result"]["ok"] is True
        assert sent == [("wrk_primary", "upgrade_worker")]
        assert registry.chatgpt_routing_ready("ext_primary") is True
        assert registry.chatgpt_routing_ready("ext_slot2") is True

        await app.state.clear_worker_upgrade_drain("wrk_primary")
        assert registry.chatgpt_routing_ready("ext_primary") is True
        assert registry.chatgpt_routing_ready("ext_slot2") is True

    asyncio.run(scenario())


def test_upgrade_drain_timeout_does_not_restart_worker_and_releases_routing() -> None:
    store = SimpleNamespace(
        data={
            "workers": {
                "wrk_test": {
                    "worker_id": "wrk_test",
                    "platform": "linux",
                    "hostname": "ubuntu-worker",
                    "extension_client_id": "ext_test",
                    "metadata": {},
                }
            }
        },
        _lock=threading.RLock(),
    )
    registry = SimpleNamespace(
        clients={"ext_test": SimpleNamespace(metadata={})},
        chatgpt_routing_ready=lambda client_id: True,
        online_client_ids=lambda: ["ext_test"],
    )
    broker = SimpleNamespace(client_active_requests={"ext_test": {"req_active": 1}})
    sent: list[str] = []

    async def send(worker_id, command, arguments, *, wait, timeout):
        sent.append(command)
        return {"accepted": True, "result": {"ok": True, "scheduled": True}}

    app = FastAPI()
    app.state.linux_workers = store
    app.state.registry = registry
    app.state.broker = broker
    app.state.send_linux_worker_command = send
    app.state.worker_upgrade_drain_timeout_seconds = 0.1
    app.state.worker_upgrade_drain_settle_seconds = 0.0
    install_worker_upgrade_drain_patch(app)

    async def scenario():
        result = await app.state.send_linux_worker_command(
            "wrk_test", "upgrade_worker", {}, wait=True, timeout=20
        )
        assert result["accepted"] is False
        assert result["result"]["error"] == "worker_active_requests_drain_timeout"
        assert sent == []
        assert registry.chatgpt_routing_ready("ext_test") is True

    asyncio.run(scenario())


def test_entry_installs_upgrade_drain_before_server_worker_auto_sync() -> None:
    from pathlib import Path

    entry = Path("app/entry.py").read_text(encoding="utf-8")
    assert "install_worker_upgrade_drain_patch(app)" in entry
    assert entry.index("install_linux_worker_upgrade_patch(app)") < entry.index(
        "install_worker_upgrade_drain_patch(app)"
    )
    assert entry.index("install_worker_upgrade_drain_patch(app)") < entry.index(
        "install_server_worker_sync_patch(app)"
    )


def test_upgrade_drain_falls_back_to_broker_requests_when_client_index_is_empty() -> None:
    store = SimpleNamespace(
        data={"workers": {"wrk_test": {
            "worker_id": "wrk_test", "platform": "linux", "hostname": "ubuntu-worker",
            "extension_client_id": "ext_test", "metadata": {},
        }}},
        _lock=threading.RLock(),
    )
    registry = SimpleNamespace(
        clients={"ext_test": SimpleNamespace(metadata={})},
        chatgpt_routing_ready=lambda client_id: True,
        online_client_ids=lambda: ["ext_test"],
    )
    broker = SimpleNamespace(
        client_active_requests={},
        client_requests={},
        requests={"req_live": SimpleNamespace(client_id="ext_test", completed_mono=None)},
    )
    sent: list[str] = []

    async def send(worker_id, command, arguments, *, wait, timeout):
        sent.append(command)
        return {"accepted": True, "result": {"ok": True, "scheduled": True}}

    app = FastAPI()
    app.state.linux_workers = store
    app.state.registry = registry
    app.state.broker = broker
    app.state.send_linux_worker_command = send
    app.state.worker_upgrade_drain_timeout_seconds = 0.1
    app.state.worker_upgrade_drain_settle_seconds = 0.0
    install_worker_upgrade_drain_patch(app)

    async def scenario():
        result = await app.state.send_linux_worker_command(
            "wrk_test", "upgrade_worker", {}, wait=True, timeout=20
        )
        assert result["accepted"] is False
        assert result["result"]["error"] == "worker_active_requests_drain_timeout"
        assert sent == []
        assert registry.chatgpt_routing_ready("ext_test") is True

    asyncio.run(scenario())


def test_worker_upgrade_stays_in_warmup_until_a_fresh_ready_window_is_reported() -> None:
    store = SimpleNamespace(
        data={"workers": {"wrk_test": {
            "worker_id": "wrk_test",
            "platform": "linux",
            "hostname": "ubuntu-worker",
            "extension_client_id": "ext_test",
            "metadata": {},
        }}},
        _lock=threading.RLock(),
    )
    client = SimpleNamespace(metadata={
        "worker_maintenance": {
            "active": True,
            "phase": "draining",
            "expires_at_epoch": time.time() + 30,
        },
        "worker_pool_admission_revision": 224,
        "worker_pool_login_ready": True,
        "worker_pool_ready_window_ids": ["stale-window-before-upgrade"],
    })
    registry = SimpleNamespace(
        clients={"ext_test": client},
        chatgpt_routing_ready=lambda client_id: True,
        online_client_ids=lambda: ["ext_test"],
        worker_pool_capacity_received_at={"ext_test": time.monotonic()},
    )
    broker = SimpleNamespace(client_active_requests={"ext_test": {}}, client_requests={}, requests={})

    async def send(worker_id, command, arguments, *, wait, timeout):
        return {"accepted": True, "result": {"ok": True}}

    app = FastAPI()
    app.state.linux_workers = store
    app.state.registry = registry
    app.state.broker = broker
    app.state.send_linux_worker_command = send
    app.state.worker_upgrade_warmup_timeout_seconds = 1.0
    app.state.worker_upgrade_warmup_poll_seconds = 0.01
    install_worker_upgrade_drain_patch(app)

    async def scenario():
        task = await app.state.begin_worker_upgrade_warmup("wrk_test")
        assert task is not None
        assert client.metadata["worker_maintenance"]["phase"] == "warmup"
        assert registry.chatgpt_routing_ready("ext_test") is True
        assert registry.online_client_ids() == ["ext_test"]
        await asyncio.sleep(0.05)
        assert "worker_maintenance" in client.metadata

        client.metadata.update({
            "worker_pool_login_ready": True,
            "worker_pool_ready_window_ids": ["window-ready-1"],
        })
        registry.worker_pool_capacity_received_at["ext_test"] = time.monotonic()
        await asyncio.wait_for(task, timeout=1.0)

        assert "worker_maintenance" not in client.metadata
        assert registry.chatgpt_routing_ready("ext_test") is True

    asyncio.run(scenario())


def test_terminal_upgrade_progress_starts_pool_warmup_instead_of_clearing_drain_immediately() -> None:
    from pathlib import Path

    source = Path("app/worker_upgrade_drain_patch.py").read_text(encoding="utf-8")
    assert "await begin_worker_upgrade_warmup(worker_id)" in source
    assert '"phase": "warmup"' in source
    assert "worker_pool_ready_window_ids" in source
