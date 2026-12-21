"""A second, signed-out Worker must not hold its healthy sibling in warmup."""
import asyncio
import time
from contextvars import ContextVar
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI

from app.capacity_scheduler_v58 import install_capacity_scheduler_v58


def test_post_upgrade_warmup_admits_only_fresh_individually_ready_worker(tmp_path):
    async def scenario():
        app = FastAPI()
        now = time.monotonic()
        marker = dict(active=True, reason="worker-upgrade", phase="draining",
                      expires_at_epoch=time.time()+1800, upgrade_terminal_at_monotonic=now)
        def client(login):
            return SimpleNamespace(metadata=dict(
                worker_maintenance=marker.copy(), worker_pool_admission_revision=224,
                worker_pool_login_ready=login, worker_pool_ready_window_ids=[41],
                window_manager_v90={"revision":90,"active":[{"window_id":41,"status":"ready"}]}))
        clients = {"primary":client(True), "sibling":client(False)}
        received = dict.fromkeys(clients, now)
        app.state.settings = SimpleNamespace(data_dir=tmp_path)
        app.state.registry = SimpleNamespace(
            clients=clients, online_client_ids=lambda:list(clients),
            worker_pool_capacity_received_at=received, routing_key_context=ContextVar("key", default=None),
            send=AsyncMock(), summaries=AsyncMock())
        broker = app.state.broker = SimpleNamespace(
            requests={}, client_requests={}, release=AsyncMock(), publish=AsyncMock())
        install_capacity_scheduler_v58(app)
        condition = broker._chat2api_v21_condition

        async def tick():
            async with condition:
                condition.notify_all()
            await asyncio.sleep(0.03)

        primary = asyncio.create_task(broker.create("p", "primary"))
        sibling = asyncio.create_task(broker.create("s", "sibling"))
        await tick()
        assert not primary.done() and not sibling.done()
        for item in clients.values():
            item.metadata["worker_maintenance"]["phase"] = "warmup"
        received["primary"] = now - 1
        await tick()
        assert not primary.done()
        row = clients["primary"].metadata["window_manager_v90"]["active"][0]
        row["route_key"] = "busy"
        received["primary"] = time.monotonic()
        await tick()
        assert not primary.done()
        row.pop("route_key")
        await tick()
        state = await asyncio.wait_for(primary, timeout=0.5)
        assert state.diagnostics["worker_verified_spare_window_claim"] == 41
        assert not sibling.done()
        assert clients["sibling"].metadata["worker_maintenance"]["active"]
        clients["sibling"].metadata["worker_pool_login_ready"] = True
        received["sibling"] = time.monotonic()
        await tick()
        assert (await asyncio.wait_for(sibling, timeout=0.5)).request_id == "s"

    asyncio.run(scenario())
