from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute

from app.config import Settings
from app.main import create_app

from app.broker import RequestBroker
from app.request_task_control_v1 import expire_stale_running_requests
from app.telemetry import TelemetryStore


class FakeRegistry:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict]] = []

    async def send(self, client_id: str, payload: dict) -> None:
        self.sent.append((client_id, dict(payload)))


def test_request_delivery_pause_retains_events_and_excludes_pause_from_deadline() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("req_pause_delivery", "ext_pause_delivery")
        started = asyncio.get_running_loop().time()
        assert state.pause_delivery() is True
        await broker.publish(
            state.request_id,
            {"type": "chat.delta", "request_id": state.request_id, "delta": "held"},
        )

        with pytest.raises(asyncio.TimeoutError):
            await state.next_event(timeout=0.02)

        await asyncio.sleep(0.03)
        paused_elapsed = state.active_elapsed_seconds(started)
        assert paused_elapsed < 0.02

        assert state.resume_delivery() is True
        event = await state.next_event(timeout=0.1)
        assert event["delta"] == "held"
        assert state.delivery_paused is False
        assert state.delivery_paused_total_seconds >= 0.02
        await broker.release(state.request_id)

    asyncio.run(scenario())


def test_stale_running_request_is_cancelled_and_persisted_as_timeout(tmp_path) -> None:
    async def scenario() -> None:
        telemetry = TelemetryStore(tmp_path)
        broker = RequestBroker()
        registry = FakeRegistry()
        now = datetime.now(timezone.utc)
        request_id = "req_stale_timeout"
        await telemetry.upsert({
            "request_id": request_id,
            "status": "running",
            "recorded_at": (now - timedelta(minutes=16)).isoformat(),
            "diagnostics": {},
        })
        state = await broker.create(request_id, "ext_timeout")

        expired = await expire_stale_running_requests(
            telemetry, broker, registry, now=now,
        )

        saved = telemetry.get(request_id)
        assert expired == 1
        assert saved is not None and saved["status"] == "timeout"
        assert saved["diagnostics"]["admin_request_timeout"] is True
        assert state.terminal_event_type == "chat.error"
        assert registry.sent == [(
            "ext_timeout",
            {"type": "chat.cancel", "request_id": request_id},
        )]
        await broker.release(request_id)

    asyncio.run(scenario())


def test_paused_duration_is_excluded_from_the_fifteen_minute_limit(tmp_path) -> None:
    async def scenario() -> None:
        telemetry = TelemetryStore(tmp_path)
        broker = RequestBroker()
        registry = FakeRegistry()
        now = datetime.now(timezone.utc)
        request_id = "req_paused_timeout"
        await telemetry.upsert({
            "request_id": request_id,
            "status": "running",
            "recorded_at": (now - timedelta(minutes=16)).isoformat(),
            "diagnostics": {"admin_paused_total_seconds": 1200},
        })

        expired = await expire_stale_running_requests(
            telemetry, broker, registry, now=now,
        )

        assert expired == 0
        assert telemetry.get(request_id)["status"] == "running"
        assert registry.sent == []

    asyncio.run(scenario())


def test_timeout_is_a_terminal_telemetry_status(tmp_path) -> None:
    async def scenario() -> None:
        telemetry = TelemetryStore(tmp_path)
        await telemetry.upsert({"request_id": "req_timeout_terminal", "status": "timeout"})
        await telemetry.upsert({"request_id": "req_timeout_terminal", "status": "running"})
        assert telemetry.get("req_timeout_terminal")["status"] == "timeout"

    asyncio.run(scenario())


def test_stale_image_request_uses_image_cancel_terminal(tmp_path) -> None:
    async def scenario() -> None:
        telemetry = TelemetryStore(tmp_path)
        broker = RequestBroker()
        registry = FakeRegistry()
        now = datetime.now(timezone.utc)
        request_id = "req_stale_image_timeout"
        await telemetry.upsert({
            "request_id": request_id,
            "request_type": "image_generation",
            "status": "running",
            "recorded_at": (now - timedelta(minutes=16)).isoformat(),
            "diagnostics": {},
        })
        state = await broker.create(request_id, "ext_image_timeout")

        expired = await expire_stale_running_requests(
            telemetry, broker, registry, now=now,
        )

        assert expired == 1
        assert telemetry.get(request_id)["status"] == "timeout"
        assert state.terminal_event_type == "image.error"
        assert registry.sent == [(
            "ext_image_timeout",
            {"type": "image.cancel", "request_id": request_id},
        )]
        await broker.release(request_id)

    asyncio.run(scenario())


def test_stale_active_request_outside_recent_window_is_still_timed_out(tmp_path) -> None:
    async def scenario() -> None:
        telemetry = TelemetryStore(tmp_path, max_items=2)
        broker = RequestBroker()
        registry = FakeRegistry()
        now = datetime.now(timezone.utc)
        request_id = "req_stale_outside_recent_window"
        await telemetry.upsert({
            "request_id": request_id,
            "status": "running",
            "recorded_at": (now - timedelta(minutes=16)).isoformat(),
            "diagnostics": {},
        })
        state = await broker.create(request_id, "ext_timeout_old")

        # Evict the active row from the in-memory display cache while keeping
        # its durable JSONL record and Broker lease alive.
        await telemetry.upsert({"request_id": "req_recent_a", "status": "completed"})
        await telemetry.upsert({"request_id": "req_recent_b", "status": "completed"})
        assert telemetry.get(request_id) is None

        expired = await expire_stale_running_requests(
            telemetry, broker, registry, now=now,
        )

        assert expired == 1
        saved = telemetry.get(request_id)
        assert saved is not None and saved["status"] == "timeout"
        assert state.terminal_event_type == "chat.error"
        assert registry.sent == [(
            "ext_timeout_old",
            {"type": "chat.cancel", "request_id": request_id},
        )]
        await broker.release(request_id)

    asyncio.run(scenario())


def test_terminal_paused_request_cannot_be_resumed_or_offered_actions(tmp_path) -> None:
    async def scenario() -> None:
        app = create_app(Settings(CHAT2API_DATA_DIR=tmp_path))
        request_id = "req_terminal_while_paused"
        await app.state.telemetry.upsert({
            "request_id": request_id,
            "request_type": "text",
            "status": "completed",
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        })
        state = await app.state.broker.create(request_id, "ext_terminal_paused")
        assert state.pause_delivery()
        state.terminal_event_type = "chat.completed"
        state.completed_mono = time.monotonic()

        def route_call(path: str):
            return next(
                route.dependant.call for route in app.routes
                if isinstance(route, APIRoute) and route.path == path
            )

        list_call = route_call("/api/admin/requests")
        listed = await list_call(
            limit=100, offset=0, status_filter=None, model=None,
            key_id=None, q=None, source=None, execution_mode=None,
            since=None, current_version_only=False, archive_snapshot=None,
        )
        row = next(item for item in listed["data"] if item["request_id"] == request_id)
        assert row["available_actions"] == []

        control_call = route_call("/api/admin/requests/{request_id}/control")
        with pytest.raises(HTTPException) as error:
            await control_call(request_id=request_id, payload={"action": "start"})
        assert error.value.status_code == 409
        assert state.delivery_paused is True

    asyncio.run(scenario())


def test_admin_pause_and_timeout_are_serialized_by_request_event_lock(tmp_path) -> None:
    async def scenario() -> None:
        async def run_race(name: str, *, pause_first: bool) -> None:
            app = create_app(Settings(CHAT2API_DATA_DIR=tmp_path / name))
            request_id = "req_control_race_" + name.replace("_", "")
            old = datetime.now(timezone.utc) - timedelta(minutes=30)
            await app.state.telemetry.upsert({
                "request_id": request_id,
                "request_type": "text",
                "status": "running",
                "recorded_at": old.isoformat(),
            })
            state = await app.state.broker.create(request_id, "ext_control_race")
            control_call = next(
                route.dependant.call for route in app.routes
                if isinstance(route, APIRoute)
                and route.path == "/api/admin/requests/{request_id}/control"
            )
            await state.worker_event_lock.acquire()
            if pause_first:
                pause_task = asyncio.create_task(
                    control_call(request_id=request_id, payload={"action": "pause"})
                )
                await asyncio.sleep(0)
                timeout_task = asyncio.create_task(expire_stale_running_requests(
                    app.state.telemetry, app.state.broker, FakeRegistry(),
                    now=datetime.now(timezone.utc),
                ))
            else:
                timeout_task = asyncio.create_task(expire_stale_running_requests(
                    app.state.telemetry, app.state.broker, FakeRegistry(),
                    now=datetime.now(timezone.utc),
                ))
                await asyncio.sleep(0)
                pause_task = asyncio.create_task(
                    control_call(request_id=request_id, payload={"action": "pause"})
                )
            await asyncio.sleep(0)
            state.worker_event_lock.release()

            if pause_first:
                paused = await pause_task
                assert paused["status"] == "paused"
                assert await timeout_task == 0
                assert app.state.telemetry.get(request_id)["status"] == "paused"
                assert state.delivery_paused is True
            else:
                assert await timeout_task == 1
                with pytest.raises(HTTPException) as error:
                    await pause_task
                assert error.value.status_code == 409
                assert app.state.telemetry.get(request_id)["status"] == "timeout"
                assert state.terminal_event_type == "chat.error"
        await run_race("pause_first", pause_first=True)
        await run_race("timeout_first", pause_first=False)
    asyncio.run(scenario())


def test_worker_error_terminal_reconciles_running_telemetry_before_release(tmp_path) -> None:
    async def scenario() -> None:
        telemetry = TelemetryStore(tmp_path)
        broker = RequestBroker()
        registry = FakeRegistry()
        request_id = "req_terminal_error_reconcile"
        now = datetime.now(timezone.utc)
        await telemetry.upsert({
            "request_id": request_id,
            "status": "running",
            "recorded_at": now.isoformat(),
            "diagnostics": {},
        })
        state = await broker.create(request_id, "ext_terminal_error")
        await broker.publish(
            request_id,
            {"type": "chat.error", "request_id": request_id, "error": "upstream failed"},
        )

        reconciled = await expire_stale_running_requests(
            telemetry, broker, registry, now=now,
        )
        saved = telemetry.get(request_id)
        assert reconciled == 1
        assert saved is not None and saved["status"] == "error"
        assert saved["diagnostics"]["broker_failure_status_source"] == "request_task_control_watchdog"
        with pytest.raises(RuntimeError):
            await state.final_future
        await broker.release(request_id)

    asyncio.run(scenario())


def test_completed_broker_state_without_terminal_event_becomes_timeout(tmp_path) -> None:
    async def scenario() -> None:
        telemetry = TelemetryStore(tmp_path)
        broker = RequestBroker()
        registry = FakeRegistry()
        request_id = "req_completed_without_terminal"
        now = datetime.now(timezone.utc)
        await telemetry.upsert({
            "request_id": request_id,
            "status": "running",
            "recorded_at": (now - timedelta(minutes=16)).isoformat(),
            "diagnostics": {},
        })
        state = await broker.create(request_id, "ext_missing_terminal")
        state.created_mono = time.monotonic() - 16 * 60
        state.completed_mono = time.monotonic()
        state.diagnostics["request_timeout_seconds"] = 15 * 60

        reconciled = await expire_stale_running_requests(
            telemetry, broker, registry, now=now,
        )
        saved = telemetry.get(request_id)
        assert reconciled == 1
        assert saved is not None and saved["status"] == "timeout"
        assert saved["diagnostics"]["broker_failure_status_reconciled"] is True
        assert registry.sent == []
        await broker.release(request_id)

    asyncio.run(scenario())


def test_orphaned_stale_running_request_evicted_from_cache_is_timed_out(tmp_path) -> None:
    async def scenario() -> None:
        telemetry = TelemetryStore(tmp_path, max_items=2)
        broker = RequestBroker()
        registry = FakeRegistry()
        now = datetime.now(timezone.utc)
        request_id = "req_orphan_stale_after_release"
        await telemetry.upsert({
            "request_id": request_id,
            "status": "running",
            "recorded_at": (now - timedelta(minutes=16)).isoformat(),
            "diagnostics": {},
        })
        await telemetry.upsert({"request_id": "req_recent_one", "status": "completed"})
        await telemetry.upsert({"request_id": "req_recent_two", "status": "completed"})
        assert telemetry.get(request_id) is None
        assert request_id not in broker.requests

        expired = await expire_stale_running_requests(telemetry, broker, registry, now=now)

        assert expired == 1
        saved = telemetry.get(request_id)
        assert saved is not None and saved["status"] == "timeout"
        assert saved["diagnostics"]["admin_request_timeout"] is True
        assert registry.sent == []

    asyncio.run(scenario())


def test_terminal_worker_error_repairs_running_telemetry_row(tmp_path) -> None:
    async def scenario() -> None:
        telemetry = TelemetryStore(tmp_path)
        broker = RequestBroker()
        registry = FakeRegistry()
        now = datetime.now(timezone.utc)
        request_id = "req_terminal_error_not_persisted"
        await telemetry.upsert({
            "request_id": request_id,
            "status": "running",
            "recorded_at": (now - timedelta(seconds=20)).isoformat(),
            "diagnostics": {},
        })
        state = await broker.create(request_id, "ext_terminal_error")
        state.terminal_event_type = "chat.error"
        state.completed_mono = time.monotonic()
        state.diagnostics["worker_terminal_error_message"] = "model_not_available"

        expired = await expire_stale_running_requests(telemetry, broker, registry, now=now)

        saved = telemetry.get(request_id)
        assert expired == 1
        assert saved is not None and saved["status"] == "error"
        assert saved["error"] == "model_not_available"
        assert saved["diagnostics"]["broker_failure_status_reconciled"] is True
        assert registry.sent == []
        await broker.release(request_id)

    asyncio.run(scenario())



def test_terminal_worker_error_repairs_running_row_evicted_from_memory_cache(tmp_path) -> None:
    async def scenario() -> None:
        telemetry = TelemetryStore(tmp_path, max_items=2)
        broker = RequestBroker()
        registry = FakeRegistry()
        request_id = "req_terminal_error_evicted_from_cache"
        await telemetry.upsert({
            "request_id": request_id,
            "status": "running",
            "recorded_at": (datetime.now(timezone.utc) - timedelta(seconds=20)).isoformat(),
            "diagnostics": {},
        })
        await telemetry.upsert({"request_id": "req_terminal_cache_one", "status": "completed"})
        await telemetry.upsert({"request_id": "req_terminal_cache_two", "status": "completed"})
        assert telemetry.get(request_id) is None

        state = await broker.create(request_id, "ext_terminal_error_evicted")
        state.terminal_event_type = "chat.error"
        state.completed_mono = time.monotonic()
        state.diagnostics["worker_terminal_error_message"] = "model_not_available"

        reconciled = await expire_stale_running_requests(
            telemetry, broker, registry, now=datetime.now(timezone.utc),
        )

        saved = telemetry.get(request_id)
        assert reconciled == 1
        assert saved is not None and saved["status"] == "error"
        assert saved["error"] == "model_not_available"
        assert saved["diagnostics"]["broker_failure_status_reconciled"] is True

    asyncio.run(scenario())


def test_broker_reconciliation_does_not_create_or_rewrite_terminal_rows(tmp_path) -> None:
    async def scenario() -> None:
        telemetry = TelemetryStore(tmp_path, max_items=1)
        terminal_id = "req_terminal_owner"
        await telemetry.upsert({
            "request_id": terminal_id, "status": "error",
            "error": "first terminal", "diagnostics": {"original_evidence": True},
        })
        await telemetry.upsert({"request_id": "req_evict_terminal_owner", "status": "running"})
        original = telemetry.get_archived(terminal_id)
        assert telemetry.get(terminal_id) is None

        for request_id in (terminal_id, "req_missing_terminal_owner"):
            saved = await telemetry.upsert({
                "request_id": request_id, "status": "error",
                "error": "late terminal", "diagnostics": {"late_evidence": True},
            }, merge_diagnostics=True, reconcile_running=True)
            assert saved == {}
            assert telemetry.get(request_id) is None
        assert telemetry.get_archived(terminal_id) == original
        assert telemetry.get_archived("req_missing_terminal_owner") is None

    asyncio.run(scenario())
