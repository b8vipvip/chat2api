from __future__ import annotations

import asyncio
import json
import subprocess
import tempfile
import time
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI

from app.runtime_contract import RELEASE_VERSION as CURRENT_RELEASE_VERSION
from app.broker import RequestBroker
from app.capacity_queue_v57_patch import install_capacity_queue_v57_patch
from app.capacity_scheduler_v58 import install_capacity_scheduler_v58


ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


class FakeRegistry:
    def __init__(self) -> None:
        self.routing_key_context: ContextVar[str | None] = ContextVar("test_routing_key", default=None)
        self.clients = {"ext_test": SimpleNamespace(metadata={"account_type": "paid"}, connection_enabled=True)}
        self.sent: list[tuple[str, dict]] = []

    def online_client_ids(self) -> list[str]:
        return ["ext_test"]

    def summaries(self) -> list[dict]:
        return [{"client_id": "ext_test"}]

    async def send(self, client_id: str, message: dict) -> None:
        self.sent.append((client_id, dict(message)))


def build_v57(tmp: str) -> tuple[FastAPI, FakeRegistry, RequestBroker]:
    app = FastAPI()
    registry = FakeRegistry()
    broker = RequestBroker()
    broker.client_active_requests = {}
    app.state.registry = registry
    app.state.broker = broker
    app.state.settings = SimpleNamespace(data_dir=Path(tmp))
    app.state.concurrency_config = {}
    install_capacity_queue_v57_patch(app)
    return app, registry, broker


def build_v58(tmp: str) -> tuple[FastAPI, FakeRegistry, RequestBroker]:
    app = FastAPI()
    registry = FakeRegistry()
    broker = RequestBroker()
    broker.client_active_requests = {}
    app.state.registry = registry
    app.state.broker = broker
    app.state.settings = SimpleNamespace(data_dir=Path(tmp))
    app.state.concurrency_config = {}
    install_capacity_scheduler_v58(app)
    return app, registry, broker


def test_v57_remains_historical_but_v58_is_final_entry_owner() -> None:
    hook = read("app/server_worker_sync_lifespan_patch.py")
    old = read("app/capacity_queue_v57_patch.py")
    new = read("app/capacity_scheduler_v58.py")
    assert 'PATCH_ID = "worker-key-capacity-queue-v57"' in old
    assert "install_capacity_queue_v57_patch" not in hook
    assert "install_capacity_scheduler_v58" in hook
    assert 'PATCH_ID = "server-single-authority-window-count-v59"' in new
    assert 'broker.create = create' in new
    assert 'broker.release = release' in new
    assert '"api_key_capacity_limit": None' in new
    assert '"browser_side_api_fifo": False' in new
    assert '"reserve_window_target": 0' in new


def test_v58_hard_concurrency_cap_keeps_overflow_spare_unadmitted_and_fifo() -> None:
    async def scenario() -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _app, registry, broker = build_v58(tmp)
            token = registry.routing_key_context.set("key_a")
            first = await broker.create("req_a1", "ext_test")
            second = await asyncio.wait_for(broker.create("req_a2", "ext_test"), timeout=0.5)
            registry.routing_key_context.reset(token)
            token = registry.routing_key_context.set("key_b")
            third = await asyncio.wait_for(broker.create("req_b1", "ext_test"), timeout=0.5)
            registry.routing_key_context.reset(token)
            assert broker.capacity_snapshot("ext_test")["active_requests"] == 3

            # Even if Chrome reports two extra ready tabs, neither may
            # increase the administrator's configured max-concurrency cap.
            registry.clients["ext_test"].metadata.update({
                "worker_pool_admission_revision": 224,
                "worker_pool_ready_window_ids": [104, 105],
                "worker_pool_active_windows": 3,
                "worker_pool_login_ready": True,
            })
            registry.worker_pool_capacity_received_at = {"ext_test": time.monotonic()}
            fourth = asyncio.create_task(broker.create("req_a3", "ext_test"))
            fifth = asyncio.create_task(broker.create("req_a4", "ext_test"))
            await asyncio.sleep(0.06)
            assert not fourth.done() and not fifth.done()
            snapshot = broker.capacity_snapshot("ext_test")
            assert snapshot["limit_units"] == 3
            assert snapshot["available_units"] == 0
            assert snapshot["queued_requests"] == 2
            assert snapshot["verified_pool_capacity"]["unclaimed_ready_windows"] == 2
            assert snapshot["standby_admission_permits"] == 0

            # Only a finished request opens a slot, even with a live spare.
            await broker.release(first.request_id)
            admitted_fourth = await asyncio.wait_for(fourth, timeout=1.6)
            assert admitted_fourth.diagnostics["worker_verified_spare_window_claim"] == 104
            assert not fifth.done()
            assert broker.capacity_snapshot("ext_test")["active_requests"] == 3
            await registry.send("ext_test", {"type": "chat.request", "request_id": "req_a3"})
            assert registry.sent[-1][1]["routing"]["worker_limit"] == 3
            assert registry.sent[-1][1]["routing"]["worker_verified_spare_window_claim"] == 104

            await broker.release(second.request_id)
            admitted_fifth = await asyncio.wait_for(fifth, timeout=1.6)
            assert admitted_fifth.diagnostics["worker_verified_spare_window_claim"] == 105
            assert broker.capacity_snapshot("ext_test")["active_requests"] == 3
            assert third.diagnostics["api_key_capacity_limit"] is None
            for state in (third, admitted_fourth, admitted_fifth):
                await broker.release(state.request_id)

    asyncio.run(scenario())


def test_v58_even_one_verified_spare_cannot_overrun_single_request_cap() -> None:
    async def scenario() -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "capacity_v57.json"
            path.write_text('{"workers":{"ext_test":{"max_concurrency":1}}}', encoding="utf-8")
            _app, registry, broker = build_v58(tmp)
            first = await broker.create("req_1", "ext_test")
            registry.clients["ext_test"].metadata.update({
                "worker_pool_admission_revision": 224,
                "worker_pool_ready_window_ids": [201],
                "worker_pool_active_windows": 1,
                "worker_pool_login_ready": True,
            })
            registry.worker_pool_capacity_received_at = {"ext_test": time.monotonic()}
            pending = asyncio.create_task(broker.create("req_2", "ext_test"))
            await asyncio.sleep(0.05)
            assert not pending.done()
            assert broker.capacity_snapshot("ext_test")["limit_units"] == 1
            await broker.release(first.request_id)
            second = await asyncio.wait_for(pending, timeout=1.6)
            assert second.diagnostics["worker_verified_spare_window_claim"] == 201
            await broker.release(second.request_id)

    asyncio.run(scenario())



def test_v59_legacy_focus_flag_does_not_reduce_configured_window_count() -> None:
    async def scenario() -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Existing max_concurrency=5 is migrated to the new total window_count.
            (Path(tmp) / "capacity_v57.json").write_text(json.dumps({
                "version": 58,
                "workers": {"ext_test": {"max_concurrency": 5}},
            }), encoding="utf-8")
            _app, registry, broker = build_v58(tmp)
            # Older Workers may retain this metadata until their next status update.
            registry.clients["ext_test"].metadata["worker_page_focus_required"] = True
            states = [await broker.create(f"focus_req_{i}", "ext_test") for i in range(1, 6)]
            snapshot = broker.capacity_snapshot("ext_test")
            assert snapshot["limit_units"] == 5
            assert snapshot["configured_limit_units"] == 5
            assert snapshot["window_count"] == 5
            assert snapshot["limit_source"] == "configured-window-count-v59"
            assert "worker_page_focus_required" not in snapshot
            assert snapshot["active_requests"] == 5

            sixth_task = asyncio.create_task(broker.create("focus_req_6", "ext_test"))
            await asyncio.sleep(0.06)
            assert not sixth_task.done()
            await registry.send("ext_test", {"type": "chat.request", "request_id": states[0].request_id})
            routing = registry.sent[-1][1]["routing"]
            assert routing["worker_limit"] == 5
            assert routing["window_count"] == 5
            assert routing["worker_page_focus_required"] is False
            assert routing["worker_focus_serialization_required"] is False
            await broker.release(states[0].request_id)
            sixth = await asyncio.wait_for(sixth_task, timeout=1.6)
            for state in (*states[1:], sixth):
                await broker.release(state.request_id)

    asyncio.run(scenario())

def test_v58_retains_worker_window_limits_without_per_key_limit() -> None:
    source = read("app/capacity_scheduler_v58.py")
    assert '"default_reserve_windows": 0' in source
    assert '"speculative_window_pool": False' in source
    assert '"api_key_capacity_limit": None' in source
    assert '"strict_api_fifo": False' in source
    assert '"browser_side_api_fifo": False' in source
    assert '"default_key_concurrency": 1' not in source
    assert '"per_api_key_limit": 1' not in source


def test_v57_rate_limit_behavior_remains_available_to_v58() -> None:
    old = read("app/capacity_queue_v57_patch.py")
    new = read("app/capacity_scheduler_v58.py")
    content = read("chrome_extension/content_rate_limit_guard_v52.js")
    for source in (old, new):
        assert '"too many requests"' in source
        assert "RATE_LIMIT_DEFAULT_SECONDS = 300" in source
        assert "rate_limit_cooldown_active" in source
    assert "signalActiveRequest" in content
    assert 'type: "chat.error"' not in content
    assert "active.rateLimitTerminalError" in content


def test_release_contract_is_v02275_and_worker_bundle_0831() -> None:
    runtime = read("app/runtime_contract.py")
    manifest = read("chrome_extension/manifest.json")
    marker = read("chrome_extension/content_bundle_marker_v48.js")
    preflight = read("chrome_extension/background_runtime_preflight_v48.js")
    contract = read("chrome_extension/content_runtime_contract_v48.js")
    assert f'SERVER_RUNTIME_VERSION = "{CURRENT_RELEASE_VERSION}"' in runtime
    assert f'CHROME_BRIDGE_BUNDLE_VERSION = "{CURRENT_RELEASE_VERSION}"' in runtime
    assert f'"version": "{CURRENT_RELEASE_VERSION}"' in manifest
    assert f'bundle: "{CURRENT_RELEASE_VERSION}"' in marker
    assert f'REQUIRED_BUNDLE = "{CURRENT_RELEASE_VERSION}"' in preflight
    assert f'REQUIRED_BUNDLE = "{CURRENT_RELEASE_VERSION}"' in contract
    assert '"capacity_scheduler_v58": True' in runtime
    assert '"worker_single_route_authority_v30": True' in runtime
    assert '"window_observer_v90": True' in runtime
    assert '"unexpected_route_close_terminal_v91": True' in runtime


def test_capacity_and_runtime_javascript_parse() -> None:
    for path in (
        "app/admin_v21_5.js",
        "chrome_extension/background_capacity_control_v35.js",
        "chrome_extension/background_worker_disabled_window_guard_v86.js",
        "chrome_extension/background_worker_master_switch_v61.js",
        "chrome_extension/background_runtime_preflight_v48.js",
        "chrome_extension/background_route_close_terminal_v91.js",
        "chrome_extension/content_runtime_contract_v48.js",
        "chrome_extension/content_runtime_contract_v71.js",
        "chrome_extension/conversation_routing.js",
        "chrome_extension/conversation_dispatch.js",
        "chrome_extension/background_window_observer_v90.js",
    ):
        result = subprocess.run(
            ["node", "--check", str(ROOT / path)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, f"{path}: {result.stderr}"

def test_v241_verified_zero_ready_windows_stays_in_one_fifo_until_physical_ready() -> None:
    async def scenario() -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, registry, broker = build_v58(tmp)
            registry.clients["ext_test"].metadata.update({
                "worker_pool_admission_revision": 224,
                "worker_pool_ready_window_ids": [],
                "worker_pool_active_windows": 2,
                "worker_pool_login_ready": True,
            })
            registry.worker_pool_capacity_received_at = {"ext_test": time.monotonic()}
            first = asyncio.create_task(broker.create("req_first", "ext_test"))
            await asyncio.sleep(0.07)
            assert not first.done()
            snap = broker.capacity_snapshot("ext_test")
            assert snap["queued_requests"] == 1
            assert snap["verified_pool_capacity"]["fresh"] is True
            assert snap["verified_pool_capacity"]["unclaimed_ready_windows"] == 0
            # A Chrome runtime-ready window is reported later, without
            # raising the configured limit or creating another queue.
            registry.clients["ext_test"].metadata["worker_pool_ready_window_ids"] = [301]
            registry.worker_pool_capacity_received_at["ext_test"] = time.monotonic()
            admitted = await asyncio.wait_for(first, timeout=2.0)
            assert admitted.diagnostics["worker_verified_spare_window_claim"] == 301
            assert broker.capacity_snapshot("ext_test")["active_requests"] == 1
            assert broker.capacity_snapshot("ext_test")["limit_units"] == 3
            await broker.release(admitted.request_id)

    asyncio.run(scenario())



def test_v58_filters_closed_or_routed_ids_against_live_window_manager_inventory() -> None:
    async def scenario() -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _app, registry, broker = build_v58(tmp)
            registry.clients["ext_test"].metadata.update({
                "worker_pool_admission_revision": 224,
                "worker_pool_ready_window_ids": [265051153, 265051159],
                "worker_pool_active_windows": 0,
                "worker_pool_login_ready": True,
                "window_manager_v90": {
                    "revision": 90,
                    "updated_at_ms": int(time.time() * 1000),
                    "active": [
                        {"window_id": 265051159, "status": "ready", "route_key": None,
                         "request_id": None, "source": "standby-observer-v152"},
                        {"window_id": 265051171, "status": "leased", "route_key": "key_a::request::other",
                         "request_id": None, "source": "route-observer-v152"},
                    ],
                    "closed": [{"window_id": 265051153, "status": "closed"}],
                },
            })
            registry.worker_pool_capacity_received_at = {"ext_test": time.monotonic()}
            state = await broker.create("req_window_inventory_crosscheck", "ext_test")
            evidence = state.diagnostics["worker_verified_pool_capacity_at_admission"]
            assert evidence["window_manager_crosscheck"] is True
            assert evidence["window_manager_reported_ready_windows"] == 1
            assert evidence["window_manager_filtered_window_ids"] == [265051153]
            assert evidence["available_window_ids"] == [265051159]
            assert state.diagnostics["worker_verified_spare_window_claim"] == 265051159
            await broker.release(state.request_id)

    asyncio.run(scenario())


def test_mode1_cancel_interrupts_warmup_queue_without_touching_worker_gate() -> None:
    from app.web_chat_cancellation_v1 import (
        WebChatAdmissionCancelled, WebChatCancellationSignal,
        await_worker_admission_or_cancel,
    )
    async def scenario() -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, registry, broker = build_v58(tmp)
            metadata = registry.clients["ext_test"].metadata
            metadata["worker_maintenance"] = {
                "active": True, "phase": "warmup", "reason": "worker-upgrade",
            }
            entered = asyncio.Event()
            signal = WebChatCancellationSignal()
            async def reserve():
                entered.set()
                return await broker.create("queued_cancel", "ext_test")
            pending = asyncio.create_task(await_worker_admission_or_cancel(
                reserve, signal,
                discard_result=lambda state: broker.release("queued_cancel", expected_state=state),
            ))
            await asyncio.wait_for(entered.wait(), timeout=0.5)
            assert broker.capacity_snapshot("ext_test")["queued_requests"] == 1
            signal.requested.set()
            try:
                await asyncio.wait_for(pending, timeout=0.5)
            except WebChatAdmissionCancelled:
                pass
            else:
                raise AssertionError("cancelled queue obtained a reservation")
            assert broker.capacity_snapshot("ext_test")["queued_requests"] == 0
            assert broker.capacity_snapshot("ext_test")["active_requests"] == 0
            assert "queued_cancel" not in broker.requests
            assert metadata["worker_maintenance"]["active"] is True
            assert registry.sent == []

    asyncio.run(scenario())


def test_mode1_cancel_wins_simultaneous_acquisition_without_retiring_window() -> None:
    from app.web_chat_cancellation_v1 import (
        WebChatAdmissionCancelled, WebChatCancellationSignal,
        await_worker_admission_or_cancel,
    )
    async def scenario() -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, registry, broker = build_v58(tmp)
            registry.clients["ext_test"].metadata.update({
                "worker_pool_admission_revision": 224,
                "worker_pool_ready_window_ids": [301],
                "worker_pool_login_ready": True,
            })
            registry.worker_pool_capacity_received_at = {"ext_test": time.monotonic()}
            signal = WebChatCancellationSignal()
            acquired = []
            async def reserve():
                state = await broker.create("simultaneous_cancel", "ext_test")
                assert state.diagnostics["worker_verified_spare_window_claim"] == 301
                acquired.append(state)
                signal.requested.set()
                return state
            try:
                await asyncio.wait_for(await_worker_admission_or_cancel(
                    reserve, signal,
                    discard_result=lambda state: broker.release("simultaneous_cancel", expected_state=state),
                ), timeout=0.5)
            except WebChatAdmissionCancelled:
                pass
            else:
                raise AssertionError("cancellation did not win")
            assert len(acquired) == 1
            assert broker.capacity_snapshot("ext_test")["active_requests"] == 0
            assert broker.capacity_snapshot("ext_test")["queued_requests"] == 0
            assert "simultaneous_cancel" not in broker.requests
            assert registry.sent == []
            # Same physical window has never been dispatched and stays eligible.
            next_state = await asyncio.wait_for(
                broker.create("simultaneous_cancel", "ext_test"), timeout=0.5,
            )
            assert next_state.diagnostics["worker_verified_spare_window_claim"] == 301
            # Replaying stale cleanup cannot release a replacement state.
            await broker.release("simultaneous_cancel", expected_state=acquired[0])
            assert broker.requests["simultaneous_cancel"] is next_state
            await broker.release("simultaneous_cancel")

    asyncio.run(scenario())
