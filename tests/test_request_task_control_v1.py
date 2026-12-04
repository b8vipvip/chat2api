from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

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
