from __future__ import annotations

import asyncio
import json
import time
import tempfile
from pathlib import Path

from app.account_generation_admission_patch import install_account_generation_admission_patch
from app.capacity_scheduler_v58 import install_capacity_scheduler_v58
from app.config import Settings
from app.main import create_app
from app.model_capability_routing_patch import _MODEL_CONTEXT, install_model_capability_routing_patch
from app.v21_patch import install_v21_patch
from app.v21_routing_patch import install_v21_routing_patch
from app.v21_1_patch import install_v21_1_patch


def build_app(data_dir: Path):
    settings = Settings(
        CHAT2API_API_KEY="test-master-key",
        CHAT2API_PAIRING_CODE="test-pair-code",
        CHAT2API_ADMIN_USERNAME="admin",
        CHAT2API_ADMIN_PASSWORD="strong-password-for-generation-admission",
        CHAT2API_PUBLIC_URL="https://chat2api.example.test",
        CHAT2API_DATA_DIR=data_dir,
        CHAT2API_REQUEST_TIMEOUT_SECONDS=30,
        CHAT2API_DESKTOP_WAKE_TIMEOUT_SECONDS=2,
    )
    app = create_app(settings)
    install_v21_patch(app)
    install_v21_routing_patch(app)
    install_v21_1_patch(app)
    install_model_capability_routing_patch(app)
    install_account_generation_admission_patch(app)
    return app


async def add_online_client(app, name: str, account_type: str, models: list[str]):
    client_id, _token = await app.state.registry.register(
        name,
        "Chrome",
        "0.8.11",
        {
            "account_type": account_type,
            "models": models,
            "chatgpt_login_state": "ready",
            "chatgpt_login_composer_ready": True,
        },
    )
    # These are generation-admission tests, so the synthetic online Worker must
    # also represent a positively confirmed logged-in ChatGPT page. No websocket
    # send is performed by these tests.
    app.state.registry.sockets[client_id] = object()
    return client_id


def test_free_account_uses_one_generation_slot_but_keeps_configured_capacity():
    async def scenario():
        with tempfile.TemporaryDirectory() as tmp:
            app = build_app(Path(tmp))
            free_id = await add_online_client(app, "free", "free", ["gpt-5.5-mini"])
            app.state.concurrency_config["client_limits"][free_id] = 5
            broker = app.state.broker

            first = await broker.create("req_free_1", free_id)
            snapshot = broker.capacity_snapshot(free_id)
            assert snapshot["configured_limit_units"] == 5
            assert snapshot["limit_units"] == 1
            assert snapshot["account_type"] == "free"
            assert snapshot["account_generation_queue"] is True
            assert not broker.can_accept(free_id, 1)

            second_task = asyncio.create_task(broker.create("req_free_2", free_id))
            await asyncio.sleep(0.05)
            assert not second_task.done(), "second Free request must wait instead of dispatching concurrently"

            await broker.release(first.request_id)
            second = await asyncio.wait_for(second_task, timeout=1.0)
            assert second.request_id == "req_free_2"
            assert second.diagnostics["account_generation_limit"] == 1
            assert second.diagnostics["account_generation_configured_limit"] == 5
            assert second.diagnostics["extension_capacity_wait_ms"] >= 40
            await broker.release(second.request_id)

    asyncio.run(scenario())


def test_busy_free_worker_is_queued_candidate_instead_of_no_compatible_worker_503():
    async def scenario():
        with tempfile.TemporaryDirectory() as tmp:
            app = build_app(Path(tmp))
            free_id = await add_online_client(app, "free", "free", ["gpt-5.5-mini"])
            app.state.concurrency_config["client_limits"][free_id] = 5
            broker = app.state.broker
            first = await broker.create("req_free_active", free_id)

            token = _MODEL_CONTEXT.set({"model": "gpt-5.5-mini", "needs_multimodal": False})
            try:
                selected = app.state.registry.resolve_client(None)
            finally:
                _MODEL_CONTEXT.reset(token)
            assert selected == free_id

            await broker.release(first.request_id)

    asyncio.run(scenario())


def test_paid_account_preserves_configured_parallel_generation_capacity():
    async def scenario():
        with tempfile.TemporaryDirectory() as tmp:
            app = build_app(Path(tmp))
            paid_id = await add_online_client(app, "paid", "paid", ["gpt-5.6-sol", "gpt-5.5-mini"])
            app.state.concurrency_config["client_limits"][paid_id] = 5
            broker = app.state.broker

            states = [await broker.create(f"req_paid_{index}", paid_id) for index in range(3)]
            snapshot = broker.capacity_snapshot(paid_id)
            assert snapshot["configured_limit_units"] == 5
            assert snapshot["limit_units"] == 5
            assert snapshot["active_requests"] == 3
            assert broker.can_accept(paid_id, 1)

            for state in states:
                await broker.release(state.request_id)

    asyncio.run(scenario())


def test_entry_installs_account_admission_after_final_model_routing():
    root = Path(__file__).resolve().parents[1]
    entry = (root / "app" / "entry.py").read_text(encoding="utf-8")
    patch = (root / "app" / "account_generation_admission_patch.py").read_text(encoding="utf-8")

    assert "FREE_ACCOUNT_GENERATION_LIMIT = 1" in patch
    assert "DEFAULT_FREE_QUEUE_WAIT_SECONDS = 300.0" in patch
    assert "MAX_FREE_QUEUE_WAIT_SECONDS = 600.0" in patch
    assert '"account_generation_admission": PATCH_ID' in patch
    assert "install_account_generation_admission_patch(app)" in entry
    assert entry.index("install_model_capability_routing_patch(app)") < entry.index("install_account_generation_admission_patch(app)")
    assert entry.index("install_account_generation_admission_patch(app)") < entry.index("install_server_worker_sync_patch(app)")
    lifespan = (root / "app" / "server_worker_sync_lifespan_patch.py").read_text(encoding="utf-8")
    assert "install_capacity_scheduler_v58(app)" in lifespan


def _write_final_window_capacity(data_dir: Path, client_id: str) -> None:
    (data_dir / "capacity_v57.json").write_text(
        json.dumps({
            "default_window_count": 5,
            "workers": {
                client_id: {"window_count": 5, "max_concurrency": 5, "reserve_windows": 0}
            },
        }),
        encoding="utf-8",
    )


def test_final_worker_fifo_preserves_free_account_limit_without_shrinking_warm_pool():
    async def scenario():
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            app = build_app(data_dir)
            free_id = await add_online_client(app, "free-final", "free", ["gpt-5.5-mini"])
            app.state.concurrency_config["client_limits"][free_id] = 5
            _write_final_window_capacity(data_dir, free_id)

            # Production installs this final FIFO during lifespan, after the
            # account-generation patch. It must compose with, not overwrite,
            # the Free-account safety cap.
            install_capacity_scheduler_v58(app)
            broker = app.state.broker

            first = await broker.create("req_final_free_1", free_id)
            snapshot = broker.capacity_snapshot(free_id)
            assert snapshot["configured_limit_units"] == 5
            assert snapshot["window_count"] == 5
            assert snapshot["limit_units"] == 5
            assert snapshot["generation_limit_units"] == 1
            assert snapshot["generation_available_units"] == 0
            assert snapshot["account_generation_limit"] == 1
            assert snapshot["account_type"] == "free"
            assert snapshot["limit_source"] == "configured-window-count-v59"
            assert snapshot["generation_limit_source"] == "account-free-safety"
            summary = next(row for row in app.state.registry.summaries() if row["client_id"] == free_id)
            assert summary["busy"] is True
            assert summary["account_generation_limit"] == 1
            assert summary["account_generation_configured_limit"] == 5
            assert summary["max_concurrency"] == 5
            assert not broker.can_accept(free_id, 1)

            second_task = asyncio.create_task(broker.create("req_final_free_2", free_id))
            await asyncio.sleep(0.05)
            assert not second_task.done(), "final FIFO must not dispatch a second Free generation"

            await broker.release(first.request_id)
            second = await asyncio.wait_for(second_task, timeout=1.0)
            assert second.request_id == "req_final_free_2"
            assert second.diagnostics["extension_capacity_limit_units"] == 1
            assert second.diagnostics["account_generation_limit"] == 1
            assert second.diagnostics["account_generation_account_type"] == "free"
            assert second.diagnostics["account_generation_configured_limit"] == 5
            await broker.release(second.request_id)

    asyncio.run(scenario())


def test_final_worker_fifo_keeps_paid_account_configured_parallel_capacity():
    async def scenario():
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            app = build_app(data_dir)
            paid_id = await add_online_client(app, "paid-final", "paid", ["gpt-5.6-sol", "gpt-5.5-mini"])
            app.state.concurrency_config["client_limits"][paid_id] = 5
            _write_final_window_capacity(data_dir, paid_id)
            install_capacity_scheduler_v58(app)
            broker = app.state.broker

            states = [await broker.create(f"req_final_paid_{index}", paid_id) for index in range(3)]
            snapshot = broker.capacity_snapshot(paid_id)
            assert snapshot["configured_limit_units"] == 5
            assert snapshot["limit_units"] == 5
            assert snapshot["generation_limit_units"] == 5
            assert snapshot["account_type"] == "paid"
            assert snapshot["active_requests"] == 3
            assert broker.can_accept(paid_id, 1)

            for state in states:
                await broker.release(state.request_id)

    asyncio.run(scenario())


def test_final_worker_fifo_keeps_requests_queued_during_planned_maintenance():
    async def scenario():
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            app = build_app(data_dir)
            free_id = await add_online_client(app, "free-maintenance", "free", ["gpt-5.5-mini"])
            app.state.concurrency_config["client_limits"][free_id] = 5
            app.state.worker_capacity_queue_wait_seconds = 0.1
            _write_final_window_capacity(data_dir, free_id)
            install_capacity_scheduler_v58(app)
            broker = app.state.broker
            registry = app.state.registry

            first = await broker.create("req_maintenance_first", free_id)
            second_task = asyncio.create_task(
                broker.create("req_maintenance_waiter", free_id)
            )
            await asyncio.sleep(0.05)
            assert not second_task.done()

            client = registry.clients[free_id]
            metadata = dict(client.metadata or {})
            base_online_client_ids = registry.online_client_ids
            metadata["worker_maintenance"] = {
                "active": True,
                "phase": "draining",
                "expires_at_epoch": time.time() + 30,
            }
            client.metadata = metadata

            # Match worker_upgrade_drain_patch: the socket remains connected,
            # but the planned-maintenance marker temporarily hides the Worker
            # from new routing decisions.
            def online_client_ids():
                online = base_online_client_ids()
                marker = (registry.clients[free_id].metadata or {}).get("worker_maintenance")
                if (
                    isinstance(marker, dict)
                    and marker.get("active") is True
                    and str(marker.get("phase") or "draining") != "warmup"
                ):
                    return [item for item in online if item != free_id]
                return online

            registry.online_client_ids = online_client_ids
            await broker.release(first.request_id)
            await asyncio.sleep(0.2)
            assert not second_task.done(), "planned maintenance must not fail queued requests even beyond the normal queue deadline"

            next_metadata = dict(client.metadata or {})
            next_metadata.pop("worker_maintenance", None)
            client.metadata = next_metadata
            second = await asyncio.wait_for(second_task, timeout=2.0)
            assert second.request_id == "req_maintenance_waiter"
            assert second.diagnostics["worker_maintenance_waited"] is True
            assert second.diagnostics["worker_maintenance_wait_ms"] > 0
            await broker.release(second.request_id)

    asyncio.run(scenario())


def test_final_worker_fifo_bounds_queue_wait_when_no_ready_window_appears():
    async def scenario():
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            app = build_app(data_dir)
            free_id = await add_online_client(app, "free-timeout", "free", ["gpt-5.5-mini"])
            app.state.concurrency_config["client_limits"][free_id] = 5
            app.state.worker_capacity_queue_wait_seconds = 0.1
            _write_final_window_capacity(data_dir, free_id)
            install_capacity_scheduler_v58(app)
            registry = app.state.registry
            client = registry.clients[free_id]
            metadata = dict(client.metadata or {})
            metadata.update({
                "worker_pool_admission_revision": 224,
                "worker_pool_active_windows": 0,
                "worker_pool_ready_window_ids": [],
                "worker_pool_login_ready": True,
            })
            client.metadata = metadata
            if not hasattr(registry, "worker_pool_capacity_received_at"):
                registry.worker_pool_capacity_received_at = {}
            registry.worker_pool_capacity_received_at[free_id] = time.monotonic()

            try:
                await app.state.broker.create("req_final_queue_timeout", free_id)
            except RuntimeError as error:
                assert "worker_capacity_queue_timeout" in str(error)
            else:
                raise AssertionError("an unavailable Worker pool must not leave a request queued indefinitely")

            assert app.state.broker.capacity_snapshot(free_id)["queued_requests"] == 0

    asyncio.run(scenario())


def test_worker_queue_timeout_and_planned_offline_are_retryable_503s():
    root = Path(__file__).resolve().parents[1]
    responses = (root / "app" / "responses_v108_patch.py").read_text(encoding="utf-8")
    main = (root / "app" / "main.py").read_text(encoding="utf-8")
    for source in (responses, main):
        assert '"worker_capacity_queue_timeout" in' in source
        assert '"selected extension went offline while waiting in the canonical api queue" in' in source
        assert "status_code=503" in source
        assert '"Retry-After": "2"' in source
