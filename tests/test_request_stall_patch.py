from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from app.broker import RequestBroker
from app import request_stall_patch


class FakeTelemetry:
    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}

    def get(self, request_id: str):
        row = self.rows.get(str(request_id))
        return dict(row) if row is not None else None

    async def upsert(
        self, item: dict, *, merge_diagnostics: bool = False,
        reconcile_running: bool = False, create_only: bool = False,
        protected_request_ids: set[str] | None = None,
    ):
        request_id = str(item.get("request_id") or "")
        existing = self.rows.get(request_id)
        if reconcile_running and str((existing or {}).get("status") or "").lower() != "running":
            return {}
        if protected_request_ids is not None and request_id in protected_request_ids:
            return dict(existing or {})
        if create_only and existing is not None:
            return dict(existing)
        row = dict(existing or {})
        diagnostics = item.get("diagnostics")
        for key, value in item.items():
            if key == "diagnostics" and isinstance(value, dict):
                if merge_diagnostics:
                    row[key] = {**(row.get(key) if isinstance(row.get(key), dict) else {}), **value}
                else:
                    row[key] = dict(value)
            else:
                row[key] = value
        self.rows[request_id] = row
        return dict(row)


class FakeRegistry:
    def __init__(self) -> None:
        self.sockets = {}
        self.sent: list[tuple[str, dict]] = []

    async def send(self, client_id: str, payload: dict) -> None:
        self.sent.append((client_id, dict(payload)))

    async def attach(self, client_id: str, websocket) -> None:
        self.sockets[client_id] = websocket

    async def detach(self, client_id: str, websocket) -> None:
        if self.sockets.get(client_id) is websocket:
            self.sockets.pop(client_id, None)

    def summaries(self) -> list[dict]:
        return [{"client_id": client_id} for client_id in sorted(self.sockets)]


def make_app():
    broker = RequestBroker()
    broker.client_active_requests = {}

    async def create_concurrent(request_id: str, client_id: str):
        state = await RequestBroker.create(broker, request_id, client_id)
        broker.client_active_requests.setdefault(client_id, {})[request_id] = 1
        return state

    async def release_concurrent(request_id: str) -> None:
        state = broker.requests.get(request_id)
        if state is not None:
            active = broker.client_active_requests.get(state.client_id, {})
            active.pop(request_id, None)
            if not active:
                broker.client_active_requests.pop(state.client_id, None)
        await RequestBroker.release(broker, request_id)

    def capacity_snapshot(client_id: str) -> dict:
        active = broker.client_active_requests.get(client_id, {})
        return {
            "used_units": len(active),
            "active_requests": len(active),
            "request_weights": dict(active),
        }

    broker.create = create_concurrent
    broker.release = release_concurrent
    broker.capacity_snapshot = capacity_snapshot
    registry = FakeRegistry()
    telemetry = FakeTelemetry()
    app = SimpleNamespace(state=SimpleNamespace(broker=broker, registry=registry, telemetry=telemetry))
    request_stall_patch.install_request_stall_patch(app)
    return app, broker, registry


def test_silent_extension_dispatch_fails_fast(monkeypatch):
    async def scenario() -> None:
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 0.03)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 0.2)
        _app, broker, registry = make_app()
        state = await broker.create("req_silent", "ext_silent")

        with pytest.raises(RuntimeError, match="did not acknowledge browser dispatch"):
            await asyncio.wait_for(state.final_future, timeout=0.2)

        assert state.diagnostics["extension_dispatch_watchdog_fired"] is True
        assert state.diagnostics["request_stall_guard"] == "request-stall-v38"
        assert any(payload.get("type") == "chat.cancel" for _client, payload in registry.sent)
        await broker.release(state.request_id)

    asyncio.run(scenario())


def test_extension_activity_cancels_dispatch_watchdog(monkeypatch):
    async def scenario() -> None:
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 0.03)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 0.2)
        monkeypatch.setattr(request_stall_patch, "POST_SUBMIT_START_TIMEOUT_SECONDS", 0.2)
        _app, broker, _registry = make_app()
        state = await broker.create("req_ack", "ext_ack")
        await broker.publish(
            state.request_id,
            {
                "type": "chat.diagnostics",
                "request_id": state.request_id,
                "diagnostics": {"submit_stage": "confirmed", "submission_confirmed": True},
            },
        )
        await asyncio.sleep(0.06)
        assert state.final_future is not None and not state.final_future.done()
        assert state.diagnostics.get("extension_dispatch_ack_ms") is not None
        assert state.diagnostics.get("extension_submit_ack_ms") is not None
        await broker.release(state.request_id)

    asyncio.run(scenario())


def test_post_submit_without_generation_fails_and_force_releases(monkeypatch):
    async def scenario() -> None:
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "POST_SUBMIT_START_TIMEOUT_SECONDS", 0.03)
        monkeypatch.setattr(request_stall_patch, "ORPHAN_RELEASE_GRACE_SECONDS", 0.02)
        _app, broker, registry = make_app()
        state = await broker.create("req_post_submit_stall", "ext_post_submit")
        await broker.publish(
            state.request_id,
            {
                "type": "chat.diagnostics",
                "request_id": state.request_id,
                "diagnostics": {
                    "submit_stage": "confirmed",
                    "submission_confirmed": True,
                    "generating_observed": False,
                },
            },
        )

        with pytest.raises(RuntimeError, match="response generation did not start"):
            await asyncio.wait_for(state.final_future, timeout=0.2)

        assert state.diagnostics["post_submit_generation_watchdog_fired"] is True
        assert any(payload.get("type") == "chat.cancel" for _client, payload in registry.sent)
        # The watchdog emits the terminal before scheduling a separate
        # orphan-release task. On a busy CI runner, that task can execute
        # after an arbitrary 50ms sleep even though it releases correctly.
        # Wait for the actual invariant, with a strict deadline.
        deadline = asyncio.get_running_loop().time() + 1.5
        while state.request_id in broker.requests and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.01)
        assert state.request_id not in broker.requests
        assert broker.capacity_snapshot("ext_post_submit")["used_units"] == 0

    asyncio.run(scenario())


def test_generation_start_prevents_post_submit_false_positive(monkeypatch):
    async def scenario() -> None:
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "POST_SUBMIT_START_TIMEOUT_SECONDS", 0.03)
        _app, broker, _registry = make_app()
        state = await broker.create("req_generation_started", "ext_generation")
        await broker.publish(
            state.request_id,
            {
                "type": "chat.diagnostics",
                "request_id": state.request_id,
                "diagnostics": {"submit_stage": "confirmed", "submission_confirmed": True},
            },
        )
        await asyncio.sleep(0.01)
        await broker.publish(state.request_id, {"type": "chat.started", "request_id": state.request_id})
        await asyncio.sleep(0.05)

        assert state.final_future is not None and not state.final_future.done()
        assert state.diagnostics.get("extension_generation_started_ms") is not None
        assert state.diagnostics.get("post_submit_generation_watchdog_fired") is not True
        await broker.release(state.request_id)

    asyncio.run(scenario())


def test_generation_activity_watchdog_reclaims_started_but_silent_request(monkeypatch):
    async def scenario() -> None:
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "POST_SUBMIT_START_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "GENERATION_ACTIVITY_TIMEOUT_SECONDS", 0.03)
        monkeypatch.setattr(request_stall_patch, "ORPHAN_RELEASE_GRACE_SECONDS", 0.02)
        _app, broker, registry = make_app()
        state = await broker.create("req_generation_silent", "ext_generation_silent")
        await broker.publish(state.request_id, {"type": "chat.started", "request_id": state.request_id})

        with pytest.raises(RuntimeError, match="stopped making observable progress"):
            await asyncio.wait_for(state.final_future, timeout=0.2)
        assert state.diagnostics["generation_activity_watchdog_fired"] is True
        assert any(payload.get("type") == "chat.cancel" for _client, payload in registry.sent)
        await asyncio.sleep(0.05)
        assert state.request_id not in broker.requests
        assert broker.capacity_snapshot("ext_generation_silent")["used_units"] == 0

    asyncio.run(scenario())


def test_generation_activity_watchdog_tracks_deltas_without_false_positive(monkeypatch):
    async def scenario() -> None:
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "POST_SUBMIT_START_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "GENERATION_ACTIVITY_TIMEOUT_SECONDS", 0.04)
        _app, broker, _registry = make_app()
        state = await broker.create("req_generation_active", "ext_generation_active")
        await broker.publish(state.request_id, {"type": "chat.started", "request_id": state.request_id})
        await asyncio.sleep(0.025)
        await broker.publish(
            state.request_id,
            {"type": "chat.delta", "request_id": state.request_id, "delta": "a"},
        )
        await asyncio.sleep(0.025)
        await broker.publish(
            state.request_id,
            {"type": "chat.delta", "request_id": state.request_id, "delta": "b"},
        )
        await asyncio.sleep(0.025)
        await broker.publish(
            state.request_id,
            {"type": "chat.completed", "request_id": state.request_id, "text": "ab"},
        )

        assert await asyncio.wait_for(state.final_future, timeout=0.1) == "ab"
        assert state.diagnostics.get("generation_activity_watchdog_fired") is not True
        await broker.release(state.request_id)

    asyncio.run(scenario())


def test_absolute_request_lease_reclaims_abandoned_handler(monkeypatch):
    async def scenario() -> None:
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "POST_SUBMIT_START_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "ABSOLUTE_REQUEST_TIMEOUT_GRACE_SECONDS", -0.97)
        monkeypatch.setattr(request_stall_patch, "ORPHAN_RELEASE_GRACE_SECONDS", 0.02)
        _app, broker, registry = make_app()
        state = await broker.create("req_absolute_lease", "ext_lease")
        await registry.send(
            "ext_lease",
            {
                "type": "chat.request",
                "request_id": state.request_id,
                "options": {"timeout_seconds": 1},
            },
        )

        with pytest.raises(RuntimeError, match="browser lease"):
            await asyncio.wait_for(state.final_future, timeout=0.2)
        assert state.diagnostics["absolute_request_lease_watchdog_fired"] is True
        await asyncio.sleep(0.05)
        assert state.request_id not in broker.requests
        assert broker.capacity_snapshot("ext_lease")["used_units"] == 0

    asyncio.run(scenario())


def test_active_request_details_expose_stage_and_age(monkeypatch):
    async def scenario() -> None:
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "POST_SUBMIT_START_TIMEOUT_SECONDS", 1.0)
        _app, broker, registry = make_app()
        registry.sockets["ext_state"] = object()
        state = await broker.create("req_state", "ext_state")
        await broker.publish(
            state.request_id,
            {
                "type": "chat.diagnostics",
                "request_id": state.request_id,
                "diagnostics": {"submit_stage": "confirmed", "submission_confirmed": True},
            },
        )
        rows = registry.summaries()
        details = rows[0]["active_request_details"]
        assert rows[0]["active_api_calls"] == 1
        assert details[0]["request_id"] == "req_state"
        assert details[0]["stage"] == "submitted_waiting_generation"
        assert details[0]["last_event_type"] == "chat.diagnostics"
        assert details[0]["age_seconds"] >= 0
        await broker.release(state.request_id)

    asyncio.run(scenario())


def test_stale_replaced_socket_cannot_fail_new_connection_request(monkeypatch):
    async def scenario() -> None:
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "POST_SUBMIT_START_TIMEOUT_SECONDS", 1.0)
        _app, broker, registry = make_app()
        state = await broker.create("req_socket_race", "ext_race")
        old_socket = object()
        new_socket = object()
        old_ready = asyncio.Event()
        release_old = asyncio.Event()

        async def old_handler() -> None:
            await registry.attach("ext_race", old_socket)
            old_ready.set()
            await release_old.wait()
            await broker.publish(
                state.request_id,
                {
                    "type": "chat.error",
                    "request_id": state.request_id,
                    "error": "Chrome extension disconnected",
                },
            )
            await registry.detach("ext_race", old_socket)

        async def new_handler() -> None:
            await old_ready.wait()
            await registry.attach("ext_race", new_socket)
            await broker.publish(
                state.request_id,
                {
                    "type": "chat.diagnostics",
                    "request_id": state.request_id,
                    "diagnostics": {"submit_stage": "confirmed", "submission_confirmed": True},
                },
            )

        old_task = asyncio.create_task(old_handler())
        await new_handler()
        release_old.set()
        await old_task

        assert registry.sockets.get("ext_race") is new_socket
        assert state.final_future is not None and not state.final_future.done()
        assert state.diagnostics.get("stale_extension_disconnect_ignored") is True
        await broker.release(state.request_id)

    asyncio.run(scenario())


def test_preflight_error_is_terminal_but_never_a_submission_ack(monkeypatch):
    async def scenario() -> None:
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 10.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 10.0)
        _app, broker, _registry = make_app()
        state = await broker.create("req_preflight_failed", "ext_preflight")
        accepted = await broker.publish(
            state.request_id,
            {"type": "chat.error", "request_id": state.request_id,
             "error": "reasoning_state_untrusted"},
        )
        assert accepted is True
        assert state.terminal_event_type == "chat.error"
        assert state.completed_mono is not None
        assert getattr(state, "_chat2api_extension_dispatch_ack", False) is False
        assert getattr(state, "_chat2api_submit_ack", False) is False
        assert "extension_submit_ack_ms" not in state.diagnostics
        with pytest.raises(RuntimeError, match="reasoning_state_untrusted"):
            await state.final_future
        await broker.release(state.request_id)

    asyncio.run(scenario())


def test_watchdog_terminal_uses_final_broker_publisher_and_release(monkeypatch):
    async def scenario() -> None:
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 0.02)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 10.0)
        monkeypatch.setattr(request_stall_patch, "ORPHAN_RELEASE_GRACE_SECONDS", 0.02)
        _app, broker, _registry = make_app()
        original_publish, original_release = broker.publish, broker.release
        accepted, released = [], []

        async def outer_publish(request_id, event):
            result = await original_publish(request_id, event)
            if result and event.get("type") == "chat.error":
                accepted.append(request_id)
            return result

        async def outer_release(request_id):
            released.append(request_id)
            await original_release(request_id)

        broker.publish = outer_publish
        broker.release = outer_release
        state = await broker.create("req_watchdog_owner", "ext_watchdog")
        with pytest.raises(RuntimeError, match="did not acknowledge browser dispatch"):
            await asyncio.wait_for(state.final_future, timeout=0.25)
        await asyncio.sleep(0.06)
        assert accepted == [state.request_id]
        assert released.count(state.request_id) == 1
        assert state.request_id not in broker.requests

    asyncio.run(scenario())


def test_broker_release_reconciles_worker_error_when_telemetry_is_still_running():
    async def scenario() -> None:
        app, broker, _registry = make_app()
        request_id = "req_release_missing_error_status"
        await app.state.telemetry.upsert({"request_id": request_id, "status": "running"})
        state = await broker.create(request_id, "ext_release_error")
        await broker.publish(
            request_id,
            {"type": "chat.error", "request_id": request_id, "error": "upstream failed"},
        )
        with pytest.raises(RuntimeError):
            await state.final_future
        await broker.release(request_id)

        saved = app.state.telemetry.get(request_id)
        assert saved is not None and saved["status"] == "error"
        assert saved["diagnostics"]["broker_failure_status_reconciled"] is True
        assert saved["diagnostics"]["broker_failure_status_source"] == "request_stall_release"

    asyncio.run(scenario())


def test_broker_release_marks_unreported_expired_request_as_timeout():
    async def scenario() -> None:
        app, broker, _registry = make_app()
        request_id = "req_release_missing_timeout_status"
        await app.state.telemetry.upsert({"request_id": request_id, "status": "running"})
        state = await broker.create(request_id, "ext_release_timeout")
        state.created_mono = time.monotonic() - 2.0
        state.diagnostics["request_timeout_seconds"] = 1.0
        state.completed_mono = time.monotonic()
        await broker.release(request_id)

        saved = app.state.telemetry.get(request_id)
        assert saved is not None and saved["status"] == "timeout"
        assert saved["diagnostics"]["broker_failure_status_reconciled"] is True

    asyncio.run(scenario())


def test_duplicate_divergent_worker_snapshots_do_not_refresh_generation_activity(monkeypatch):
    async def scenario() -> None:
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "POST_SUBMIT_START_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "GENERATION_ACTIVITY_TIMEOUT_SECONDS", 1.0)
        _app, broker, _registry = make_app()
        state = await broker.create("req_replayed_snapshot", "ext_replayed_snapshot")
        try:
            await broker.publish(state.request_id, {"type": "chat.delta", "delta": "accepted prefix"})
            await broker.publish(state.request_id, {"type": "chat.snapshot", "text": "divergent preview"})
            first = state._chat2api_last_generation_activity_mono
            assert state.text == "accepted prefix"
            assert state.diagnostics["snapshot_text_source"] == "divergent-ignored"
            for _ in range(5):
                await broker.publish(state.request_id, {"type": "chat.snapshot", "text": "divergent preview"})
                assert state._chat2api_last_generation_activity_mono == first
            await broker.publish(state.request_id, {"type": "chat.snapshot", "text": "divergent preview grows"})
            assert state._chat2api_last_generation_activity_mono > first
            assert state.text == "accepted prefix"
            previous = state._chat2api_last_generation_activity_mono
            await broker.publish(state.request_id, {"type": "chat.snapshot", "text": "accepted prefix grows"})
            assert state._chat2api_last_generation_activity_mono > previous
            assert state.text == "accepted prefix grows"
            previous = state._chat2api_last_generation_activity_mono
            await broker.publish(state.request_id, {"type": "chat.snapshot", "text": "accepted prefix grows"})
            assert state._chat2api_last_generation_activity_mono == previous
            await broker.publish(state.request_id, {"type": "chat.snapshot", "text": ""})
            assert state._chat2api_last_generation_activity_mono == previous
            assert not state.final_future.done()
        finally:
            await broker.release(state.request_id)
    asyncio.run(scenario())


def test_repeated_divergent_snapshot_cannot_hold_stalled_capacity(monkeypatch):
    async def scenario() -> None:
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "POST_SUBMIT_START_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "GENERATION_ACTIVITY_TIMEOUT_SECONDS", 0.06)
        monkeypatch.setattr(request_stall_patch, "ORPHAN_RELEASE_GRACE_SECONDS", 0.02)
        _app, broker, registry = make_app()
        state = await broker.create("req_snapshot_stall", "ext_snapshot_stall")
        await broker.publish(state.request_id, {"type": "chat.delta", "delta": "accepted prefix"})
        async def replay() -> None:
            while not state.final_future.done():
                await broker.publish(state.request_id, {"type": "chat.snapshot", "text": "same divergent preview"})
                await asyncio.sleep(0.005)
        task = asyncio.create_task(replay())
        try:
            with pytest.raises(RuntimeError, match="stopped making observable progress"):
                await asyncio.wait_for(asyncio.shield(state.final_future), timeout=1.0)
            assert state.diagnostics["generation_activity_watchdog_fired"] is True
            assert any(payload.get("type") == "chat.cancel" for _client, payload in registry.sent)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await broker.release(state.request_id)
    asyncio.run(scenario())


def test_watchdog_persists_only_existing_mode1_owner_native_preview_before_failure(monkeypatch):
    async def scenario(mode1, owner, persisted, raises=False):
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 0.02)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "ORPHAN_RELEASE_GRACE_SECONDS", 0.02)
        app, broker, registry = make_app()
        state = await broker.create("req_native_timeout_preview", "ext_test")
        state.mode1_web_chat = mode1
        state.mode1_owner_key_id = owner
        state.diagnostics["native_snapshot_persisted"] = False
        calls = []
        class Store:
            def persist(self, request_id, owner_key):
                calls.append((request_id, owner_key, state.final_future.done()))
                if raises:
                    raise OSError("local archive failure")
                return persisted
        app.state.native_content = Store()
        try:
            with pytest.raises(RuntimeError, match="did not acknowledge browser dispatch"):
                await asyncio.wait_for(state.final_future, timeout=0.5)
            if mode1 and owner:
                assert calls == [(state.request_id, owner, False)]
                assert state.diagnostics["native_interrupted_preview_persisted"] is (persisted and not raises)
            else:
                assert calls == []
                assert "native_interrupted_preview_persisted" not in state.diagnostics
            assert state.diagnostics["native_snapshot_persisted"] is False
            assert state.terminal_event_type == "chat.error"
            assert any(payload.get("type") == "chat.cancel" for _, payload in registry.sent)
        finally:
            await broker.release(state.request_id)
    for mode1, owner, persisted, raises in (
        (True, "owner-key", True, False), (True, "owner-key", False, False),
        (True, "owner-key", True, True), (True, "", True, False),
        (False, "owner-key", True, False),
    ):
        asyncio.run(scenario(mode1, owner, persisted, raises))


@pytest.mark.parametrize("alternate", ["accepted prefix", "different preview"])
def test_two_alternating_snapshot_texts_cannot_keep_stalled_capacity(monkeypatch, alternate):
    """Real request evidence showed two equal-length hashes alternating 1411 times."""
    async def scenario() -> None:
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "POST_SUBMIT_START_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "GENERATION_ACTIVITY_TIMEOUT_SECONDS", 0.06)
        monkeypatch.setattr(request_stall_patch, "ORPHAN_RELEASE_GRACE_SECONDS", 0.02)
        _app, broker, registry = make_app()
        state = await broker.create("req_alternating_snapshot_stall", "ext_snapshot_stall")
        await broker.publish(state.request_id, {"type": "chat.delta", "delta": "accepted prefix"})
        async def replay() -> None:
            while not state.final_future.done():
                for candidate in ("divergent preview", alternate, ""):
                    if state.final_future.done():
                        break
                    await broker.publish(state.request_id, {"type": "chat.snapshot", "text": candidate})
                    await asyncio.sleep(0.005)
        task = asyncio.create_task(replay())
        try:
            with pytest.raises(RuntimeError, match="stopped making observable progress"):
                await asyncio.wait_for(asyncio.shield(state.final_future), timeout=1.0)
            assert state.diagnostics["generation_activity_watchdog_fired"] is True
            assert any(payload.get("type") == "chat.cancel" for _client, payload in registry.sent)
            assert state.text == "accepted prefix"
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await broker.release(state.request_id)
    asyncio.run(scenario())


def test_snapshot_activity_history_is_bounded_and_new_observations_progress(monkeypatch):
    async def scenario() -> None:
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 2.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 2.0)
        monkeypatch.setattr(request_stall_patch, "GENERATION_ACTIVITY_TIMEOUT_SECONDS", 2.0)
        _app, broker, _registry = make_app()
        state = await broker.create("req_snapshot_history_bound", "ext_snapshot_history")
        try:
            await broker.publish(state.request_id, {"type": "chat.delta", "delta": "accepted prefix"})
            limit = request_stall_patch.SNAPSHOT_ACTIVITY_DIGEST_LIMIT
            for i in range(limit + 5):
                await broker.publish(state.request_id, {"type": "chat.snapshot", "text": f"distinct preview {i}"})
            assert len(state._chat2api_observed_snapshot_digests) <= limit
            previous = state._chat2api_last_generation_activity_mono
            for repeat in (limit + 2, limit + 3, limit + 2, limit + 4, limit + 3):
                await broker.publish(state.request_id, {"type": "chat.snapshot", "text": f"distinct preview {repeat}"})
                assert state._chat2api_last_generation_activity_mono == previous
            await broker.publish(state.request_id, {"type": "chat.snapshot", "text": "accepted prefix grows"})
            assert state._chat2api_last_generation_activity_mono > previous
            assert state.text == "accepted prefix grows"
            assert not state.final_future.done()
        finally:
            await broker.release(state.request_id)
    asyncio.run(scenario())


@pytest.mark.parametrize("timer_failure", ["cancelled", "obsolete-event"])
def test_accepted_replayed_snapshots_enforce_overdue_generation_deadline_if_timer_unavailable(
    monkeypatch, timer_failure
):
    """The live .475 request showed an overdue idle age while snapshots continued.

    Inject independent timer loss or an obsolete wait event, without claiming
    which fault caused the production timer to miss its deadline.
    """
    async def scenario():
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 2.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 2.0)
        monkeypatch.setattr(request_stall_patch, "POST_SUBMIT_START_TIMEOUT_SECONDS", 2.0)
        monkeypatch.setattr(request_stall_patch, "GENERATION_ACTIVITY_TIMEOUT_SECONDS", 0.04)
        monkeypatch.setattr(request_stall_patch, "ORPHAN_RELEASE_GRACE_SECONDS", 0.02)
        app, broker, registry = make_app()
        state = await broker.create("req_overdue_generation", "ext_overdue")
        timer = state._chat2api_generation_activity_watchdog_task
        await asyncio.sleep(0)
        if timer_failure == "cancelled":
            timer.cancel()
            await asyncio.gather(timer, return_exceptions=True)
        else:
            state._chat2api_generation_started_event = asyncio.Event()
        state.mode1_web_chat = True
        state.mode1_owner_key_id = "exact-owner"
        saved = []
        app.state.native_content = SimpleNamespace(
            persist=lambda request_id, owner: saved.append((request_id, owner)) or True
        )
        try:
            await broker.publish(state.request_id, {
                "type": "chat.diagnostics",
                "diagnostics": {"generating_observed": True, "submission_confirmed": True},
            })
            await broker.publish(state.request_id, {"type": "chat.delta", "delta": "accepted prefix"})
            await broker.publish(state.request_id, {"type": "chat.snapshot", "text": "divergent text!"})
            await broker.publish(state.request_id, {"type": "chat.snapshot", "text": "accepted prefix"})
            activity = state._chat2api_last_generation_activity_mono
            await asyncio.sleep(0.06)
            assert not state.final_future.done()
            assert time.perf_counter() - activity >= 0.04
            # Both observations have been seen; neither changes the real age.
            for candidate in ("divergent text!", "accepted prefix"):
                await broker.publish(state.request_id, {"type": "chat.snapshot", "text": candidate})
            with pytest.raises(RuntimeError, match="stopped making observable progress"):
                await asyncio.wait_for(asyncio.shield(state.final_future), timeout=0.20)
            assert state.diagnostics["generation_activity_watchdog_fired"] is True
            assert state.diagnostics["native_interrupted_preview_persisted"] is True
            assert state.diagnostics.get("native_snapshot_persisted") is not True
            assert saved == [(state.request_id, "exact-owner")]
            assert state._chat2api_last_generation_activity_mono == activity
            assert state.terminal_event_type == "chat.error"
            assert len([p for _, p in registry.sent if p.get("type") == "chat.cancel"]) == 1
            await asyncio.sleep(0.04)
            assert broker.requests.get(state.request_id) is None
        finally:
            await broker.release(state.request_id)
    asyncio.run(scenario())


def test_overdue_recheck_does_not_reject_new_progress_or_already_committed_terminal(monkeypatch):
    async def scenario():
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 2.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 2.0)
        monkeypatch.setattr(request_stall_patch, "GENERATION_ACTIVITY_TIMEOUT_SECONDS", 0.04)
        _app, broker, registry = make_app()
        state = await broker.create("req_recheck_progress", "ext_progress")
        timer = state._chat2api_generation_activity_watchdog_task
        timer.cancel()
        await asyncio.gather(timer, return_exceptions=True)
        try:
            await broker.publish(state.request_id, {"type": "chat.delta", "delta": "prefix"})
            await broker.publish(state.request_id, {"type": "chat.snapshot", "text": "prefix"})
            state._chat2api_last_generation_activity_mono -= 1.0
            await broker.publish(state.request_id, {"type": "chat.snapshot", "text": "prefix grows"})
            await asyncio.sleep(0)
            assert state.text == "prefix grows" and not state.final_future.done()
            assert not getattr(state, "_chat2api_generation_idle_recheck_task", None)
            state._chat2api_last_generation_activity_mono -= 1.0
            await broker.publish(state.request_id, {"type": "chat.snapshot", "text": "prefix grows"})
            # A valid terminal may commit before the detached recheck gets CPU.
            await broker.publish(state.request_id, {"type": "chat.completed", "text": "prefix grows"})
            await asyncio.sleep(0.02)
            assert state.terminal_event_type == "chat.completed"
            assert state.final_future.done() and not state.final_future.cancelled()
            assert not state.diagnostics.get("generation_activity_watchdog_fired")
            assert not any(p.get("type") == "chat.cancel" for _, p in registry.sent)
        finally:
            await broker.release(state.request_id)
    asyncio.run(scenario())


def test_admin_active_details_report_fixed_timer_states_without_task_contents():
    async def scenario():
        _app, broker, _registry = make_app()
        state = await broker.create("req_watchdog_state", "ext_watchdog")
        timer = state._chat2api_generation_activity_watchdog_task
        try:
            row = broker.active_request_details(state.client_id)[0]
            assert row["generation_watchdog_timer_state"] == "pending"
            assert row["generation_watchdog_recheck_state"] == "missing"
            assert row["generation_watchdog_event_set"] is False
            timer.cancel()
            await asyncio.gather(timer, return_exceptions=True)
            await broker.publish(state.request_id, {"type": "chat.delta", "delta": "prefix"})
            row = broker.active_request_details(state.client_id)[0]
            assert row["generation_watchdog_timer_state"] == "cancelled"
            assert row["generation_watchdog_event_set"] is True
        finally:
            await broker.release(state.request_id)
    asyncio.run(scenario())


def test_authoritative_v58_dispatch_initializes_generation_watchdogs_and_times_out_without_more_events(
    monkeypatch, tmp_path
):
    """Production entry installs the v58 create owner after request_stall.

    Real .476 activity diagnostics showed the idle timer missing and its
    generation event unset, despite an active same-request snapshot stream.
    Exercise the actual late scheduler composition, not a fake replacement.
    """
    from contextvars import ContextVar
    from fastapi import FastAPI
    from app.capacity_scheduler_v58 import install_capacity_scheduler_v58

    async def scenario():
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "POST_SUBMIT_START_TIMEOUT_SECONDS", 1.0)
        monkeypatch.setattr(request_stall_patch, "GENERATION_ACTIVITY_TIMEOUT_SECONDS", 0.04)
        monkeypatch.setattr(request_stall_patch, "ORPHAN_RELEASE_GRACE_SECONDS", 0.02)
        app=FastAPI()
        broker=RequestBroker()
        broker.client_active_requests={}
        registry=FakeRegistry()
        registry.clients={"ext_v58":SimpleNamespace(metadata={"account_type":"paid"},connection_enabled=True)}
        registry.routing_key_context=ContextVar("test_v58_request_key",default=None)
        registry.online_client_ids=lambda: ["ext_v58"]
        registry.sockets["ext_v58"]=object()
        app.state.broker=broker
        app.state.registry=registry
        app.state.telemetry=FakeTelemetry()
        app.state.settings=SimpleNamespace(data_dir=tmp_path)
        app.state.concurrency_config={}
        request_stall_patch.install_request_stall_patch(app)
        install_capacity_scheduler_v58(app)
        state=await broker.create("req_v58_watchdog","ext_v58")
        try:
            # v58 creates the state itself. The request-stall wrapper is not
            # the final create authority; no new admission or queue is needed.
            assert not hasattr(state, "_chat2api_generation_activity_watchdog_task")
            assert state.diagnostics["server_api_fifo_revision"]==58
            await registry.send("ext_v58",{"type":"chat.request","request_id":state.request_id,
                                              "options":{"timeout_seconds":2}})
            assert state.diagnostics["request_stall_watchdogs_init_source"]=="dispatch"
            timer=state._chat2api_generation_activity_watchdog_task
            started=state._chat2api_generation_started_event
            assert isinstance(timer,asyncio.Task) and not timer.done()
            assert isinstance(started,asyncio.Event) and not started.is_set()
            assert isinstance(state._chat2api_dispatch_watchdog_task,asyncio.Task)
            await broker.publish(state.request_id,{"type":"chat.delta","delta":"partial"})
            assert started.is_set()
            row=broker.active_request_details("ext_v58")[0]
            assert row["generation_watchdog_timer_state"]=="pending"
            assert row["generation_watchdog_event_set"] is True
            assert row["generation_watchdogs_init_source"]=="dispatch"
            # No subsequent event: the restored periodic timer must do the
            # work itself, rather than relying on #1439's event recheck.
            with pytest.raises(RuntimeError,match="stopped making observable progress"):
                await asyncio.wait_for(asyncio.shield(state.final_future),timeout=0.4)
            assert state.diagnostics["generation_activity_watchdog_fired"] is True
            assert state.diagnostics.get("absolute_request_lease_watchdog_fired") is not True
            assert len([p for _,p in registry.sent if p.get("type")=="chat.cancel"])==1
            await asyncio.sleep(0.05)
            assert broker.requests.get(state.request_id) is None
        finally:
            await broker.release(state.request_id)
    asyncio.run(scenario())


def test_dispatch_initialization_is_idempotent_and_keeps_existing_generation_progress(monkeypatch):
    async def scenario():
        monkeypatch.setattr(request_stall_patch, "GENERATION_ACTIVITY_TIMEOUT_SECONDS", 2.0)
        _app,broker,registry=make_app()
        state=await broker.create("req_dispatch_watchdogs","ext_dispatch")
        try:
            timer=state._chat2api_generation_activity_watchdog_task
            event=state._chat2api_generation_started_event
            await broker.publish(state.request_id,{"type":"chat.delta","delta":"prefix"})
            observed=state._chat2api_last_generation_activity_mono
            for _ in range(2):
                await registry.send("ext_dispatch",{"type":"chat.request","request_id":state.request_id,
                                                       "options":{"timeout_seconds":2}})
            assert state._chat2api_generation_activity_watchdog_task is timer
            assert state._chat2api_generation_started_event is event and event.is_set()
            assert state._chat2api_last_generation_activity_mono==observed
            assert state.diagnostics["request_stall_watchdogs_init_source"]=="create"
            assert not state.final_future.done()
        finally:
            await broker.release(state.request_id)
    asyncio.run(scenario())


@pytest.mark.parametrize("replacement", [False, True])
def test_terminal_stream_release_does_not_cancel_winning_watchdog_before_worker_cancel(monkeypatch,replacement):
    """A terminal SSE waiter may release while the full publisher is yielding.

    Reproduce the missing exact Worker cancel opportunity without claiming
    this is the only reason the real .476 physical window retired late.
    """
    async def scenario():
        monkeypatch.setattr(request_stall_patch, "DISPATCH_ACK_TIMEOUT_SECONDS", 2.0)
        monkeypatch.setattr(request_stall_patch, "SUBMIT_ACK_TIMEOUT_SECONDS", 2.0)
        monkeypatch.setattr(request_stall_patch, "GENERATION_ACTIVITY_TIMEOUT_SECONDS", 0.04)
        monkeypatch.setattr(request_stall_patch, "ORPHAN_RELEASE_GRACE_SECONDS", 0.02)
        _app,broker,registry=make_app()
        state=await broker.create("req_terminal_release_race","ext_old")
        timer=state._chat2api_generation_activity_watchdog_task
        timer.cancel()
        await asyncio.gather(timer,return_exceptions=True)
        await broker.publish(state.request_id,{"type":"chat.delta","delta":"prefix"})
        await broker.publish(state.request_id,{"type":"chat.snapshot","text":"prefix"})
        state._chat2api_last_generation_activity_mono-=1.0
        base=broker.publish
        committed=asyncio.Event()
        released=asyncio.Event()
        async def yield_after_terminal(request_id,event):
            accepted=await base(request_id,event)
            if accepted and event.get("type")=="chat.error" and request_id==state.request_id:
                committed.set()
                await released.wait()
            return accepted
        broker.publish=yield_after_terminal
        new_state=None
        try:
            await broker.publish(state.request_id,{"type":"chat.snapshot","text":"prefix"})
            await asyncio.wait_for(committed.wait(),timeout=0.5)
            with pytest.raises(RuntimeError,match="stopped making observable progress"):
                await asyncio.shield(state.final_future)
            # The exact active-lease cancel has already been attempted
            # before the terminal gate closes; the stream can now release.
            before_release=[(client,p) for client,p in registry.sent if p.get("type")=="chat.cancel"]
            assert before_release==[("ext_old",{"type":"chat.cancel","request_id":state.request_id})]
            await asyncio.wait_for(broker.release(state.request_id),timeout=0.5)
            assert broker.requests.get(state.request_id) is None
            if replacement:
                new_state=await broker.create(state.request_id,"ext_new")
            released.set()
            await asyncio.sleep(0.08)
            sent=[(client,p) for client,p in registry.sent if p.get("type")=="chat.cancel"]
            assert sent==before_release,"no post-terminal or replacement cancellation may be dispatched"
            assert state.diagnostics["watchdog_cancel_dispatch_returned"] is True
            if replacement:
                assert broker.requests.get(state.request_id) is new_state
                assert not new_state.final_future.done()
        finally:
            released.set()
            await broker.release(state.request_id)
    asyncio.run(scenario())


@pytest.mark.parametrize("reconnected", [False, True])
def test_watchdog_uses_real_registry_active_lease_and_original_socket_before_terminal(monkeypatch,tmp_path,reconnected):
    """Production .477 showed the watchdog cancel returned false after terminal.

    Exercise the unchanged real Registry gate with a local socket fixture:
    normal same-lease preterminal cancellation reaches the original socket;
    reconnect or post-terminal controls remain forbidden.
    """
    from app.registry import ClientRegistry
    class Socket:
        def __init__(self, broker):
            self.broker=broker
            self.sent=[]
            self.cancel_states=[]
        async def send_json(self,payload):
            self.sent.append(dict(payload))
            if payload.get("type")=="chat.cancel":
                active=self.broker.requests.get(payload["request_id"])
                self.cancel_states.append((active,active.terminal_event_type if active else None))

    async def scenario():
        monkeypatch.setattr(request_stall_patch,"DISPATCH_ACK_TIMEOUT_SECONDS",2.0)
        monkeypatch.setattr(request_stall_patch,"SUBMIT_ACK_TIMEOUT_SECONDS",2.0)
        monkeypatch.setattr(request_stall_patch,"GENERATION_ACTIVITY_TIMEOUT_SECONDS",0.04)
        monkeypatch.setattr(request_stall_patch,"ORPHAN_RELEASE_GRACE_SECONDS",0.2)
        broker=RequestBroker()
        broker.client_active_requests={}
        registry=ClientRegistry(tmp_path)
        registry.request_broker=broker
        registry.clients["ext_registry"]=SimpleNamespace(connection_enabled=True)
        registry.chatgpt_routing_ready=lambda _client: True  # locally admitted fixture only
        original=Socket(broker)
        replacement=Socket(broker)
        registry.sockets["ext_registry"]=original
        app=SimpleNamespace(state=SimpleNamespace(broker=broker,registry=registry,telemetry=FakeTelemetry()))
        request_stall_patch.install_request_stall_patch(app)
        state=await broker.create("req_real_registry_watchdog","ext_registry")
        try:
            await registry.send("ext_registry",{"type":"chat.request","request_id":state.request_id,
                                                   "options":{"timeout_seconds":2}})
            assert state.dispatch_socket is original
            if reconnected:
                registry.sockets["ext_registry"]=replacement
            await broker.publish(state.request_id,{"type":"chat.delta","delta":"prefix"})
            with pytest.raises(RuntimeError,match="stopped making observable progress"):
                await asyncio.wait_for(asyncio.shield(state.final_future),timeout=0.5)
            assert state.terminal_event_type=="chat.error"
            if reconnected:
                assert original.cancel_states==[]
                assert replacement.cancel_states==[]
                assert state.diagnostics["watchdog_cancel_dispatch_returned"] is False
                assert state.diagnostics["watchdog_cancel_dispatch_status"]=="rejected"
            else:
                assert original.cancel_states==[(state,None)]
                assert state.diagnostics["watchdog_cancel_dispatch_returned"] is True
                assert state.diagnostics["watchdog_cancel_dispatch_status"]=="returned"
            # The real gate remains strict after terminal, even if the old
            # socket is restored; never weaken it to make late cancel pass.
            registry.sockets["ext_registry"]=original
            with pytest.raises(RuntimeError,match="Request Worker connection changed or is unavailable"):
                await registry.send("ext_registry",{"type":"chat.cancel","request_id":state.request_id})
            assert len(original.cancel_states)==(0 if reconnected else 1)
        finally:
            await broker.release(state.request_id)
    asyncio.run(scenario())
