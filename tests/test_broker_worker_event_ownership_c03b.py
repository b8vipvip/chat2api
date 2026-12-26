from __future__ import annotations

import asyncio
from pathlib import Path

from app.broker import RequestBroker, _worker_terminal_error_provenance


ROOT = Path(__file__).resolve().parents[1]


def test_worker_terminal_error_is_bounded_redacted_and_attached_to_request_state() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("req_worker_error_diagnostics_123", "worker-a")
        worker_socket = object()
        state.dispatch_socket = worker_socket
        event = {
            "type": "chat.error",
            "request_id": state.request_id,
            "error": "Network error Authorization: Bearer secret-token sk-supersecret-token",
            "error_code": "upstream_network_error",
            "code": "untrusted raw code",
            "diagnostics": {
                "network_stream_unverified_end": True,
                "network_unverified_fail_closed_after_page_idle": True,
                "network_unverified_elapsed_ms": 24500,
                "network_unverified_page_working": False,
                "network_unverified_generation_control": False,
                "network_terminal_transport_error": "network-observer-read-AbortError",
                "network_terminal_evidence_source": "assistant-end-turn-patch",
                "native_identity_abort_candidate_seen": False,
                "untrusted_prompt": "must not be persisted",
            },
        }
        assert await broker.publish_worker_event(
            state.request_id, event, client_id="worker-a",
            websocket=worker_socket, current_socket=worker_socket,
        )
        assert state.terminal_event_type == "chat.error"
        assert state.diagnostics["worker_terminal_event_type"] == "chat.error"
        assert state.diagnostics["worker_terminal_error_code"] == (
            "upstream_network_error"
        )
        message = state.diagnostics["worker_terminal_error_message"]
        assert "Network error" in message
        assert "Bearer [redacted]" in message
        assert "sk-supersecret-token" not in message
        assert "secret-token" not in message
        assert state.diagnostics["network_stream_unverified_end"] is True
        assert state.diagnostics["network_unverified_fail_closed_after_page_idle"] is True
        assert state.diagnostics["network_unverified_elapsed_ms"] == 24500
        assert state.diagnostics["network_unverified_page_working"] is False
        assert state.diagnostics["network_terminal_transport_error"] == (
            "network-observer-read-AbortError"
        )
        assert state.diagnostics["network_terminal_evidence_source"] == "assistant-end-turn-patch"
        assert "untrusted_prompt" not in state.diagnostics
        assert state.final_future is not None
        assert str(state.final_future.exception()) == (
            "Network error Authorization: Bearer [redacted] [redacted]"
        )
        queued = state.queue.get_nowait()
        assert queued["error"] == (
            "Network error Authorization: Bearer [redacted] [redacted]"
        )
        assert "secret-token" not in queued["error"]
        assert queued["error_code"] == "upstream_network_error"
        assert "code" not in queued
        assert queued["diagnostics"]["network_stream_unverified_end"] is True
        assert queued["diagnostics"]["network_terminal_evidence_source"] == "assistant-end-turn-patch"
        assert "untrusted_prompt" not in queued["diagnostics"]
        await broker.release(state.request_id)

    asyncio.run(scenario())



def test_worker_terminal_error_only_persists_fixed_terminal_marker_names() -> None:
    for source in (
        "sse-protocol-complete", "sse-done-marker",
        "assistant-end-turn-patch", "sse-eof-confirmed-explicit-marker",
    ):
        data = _worker_terminal_error_provenance({"diagnostics": {
            "network_terminal_evidence_source": source,
        }})
        assert data["network_terminal_evidence_source"] == source
    for source in ("stream-eof", "", "secret-looking-value", "Bearer abc", [], {}):
        data = _worker_terminal_error_provenance({"diagnostics": {
            "network_terminal_evidence_source": source,
        }})
        assert "network_terminal_evidence_source" not in data

def test_worker_event_publication_requires_assigned_worker_and_current_socket() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("req_worker_binding_123", "worker-a")
        worker_a_socket = object()
        worker_b_socket = object()
        stale_worker_a_socket = object()
        reconnected_worker_a_socket = object()
        state.dispatch_socket = worker_a_socket

        forged_terminal = {
            "type": "chat.completed",
            "request_id": state.request_id,
            "text": "forged cross-worker answer",
        }

        # A different authenticated Worker cannot complete another Worker's
        # request even if it knows the request ID and uses its current socket.
        assert not await broker.publish_worker_event(
            state.request_id,
            forged_terminal,
            client_id="worker-b",
            websocket=worker_b_socket,
            current_socket=worker_b_socket,
        )
        # A replaced/stale socket cannot publish for the same Worker identity.
        assert not await broker.publish_worker_event(
            state.request_id,
            forged_terminal,
            client_id="worker-a",
            websocket=stale_worker_a_socket,
            current_socket=worker_a_socket,
        )
        # A new socket with the same client_id is still not the socket that
        # received the original dispatch and cannot inherit the request.
        assert not await broker.publish_worker_event(
            state.request_id,
            forged_terminal,
            client_id="worker-a",
            websocket=reconnected_worker_a_socket,
            current_socket=reconnected_worker_a_socket,
        )

        assert state.terminal_event_type is None
        assert state.queue.empty()
        assert state.final_future is not None and not state.final_future.done()

        # Only the currently authenticated socket assigned by the Broker can
        # publish the authoritative terminal and resolve the request future.
        assert await broker.publish_worker_event(
            state.request_id,
            {
                "type": "chat.completed",
                "request_id": state.request_id,
                "text": "authoritative answer",
            },
            client_id="worker-a",
            websocket=worker_a_socket,
            current_socket=worker_a_socket,
        )
        assert state.terminal_event_type == "chat.completed"
        assert state.final_future is not None and state.final_future.result() == "authoritative answer"

        # The first terminal remains final; a second terminal is rejected.
        assert not await broker.publish_worker_event(
            state.request_id,
            {"type": "chat.error", "request_id": state.request_id, "error": "late"},
            client_id="worker-a",
            websocket=worker_a_socket,
            current_socket=worker_a_socket,
        )
        assert state.terminal_event_type == "chat.completed"
        # Release the first lease before simulating a separate request on the
        # same Worker; one Worker cannot own two concurrent Broker requests.
        await broker.release(state.request_id)

        # An API/server timeout can close the response before the Worker
        # terminal arrives. completed_mono is therefore also a terminal
        # cutoff even when no Worker terminal_event_type was observed.
        timed_out = await broker.create("req_server_timeout_123", "worker-a")
        timed_out.dispatch_socket = worker_a_socket
        timed_out.completed_mono = 123.0
        late_worker_terminal = {
            "type": "chat.completed",
            "request_id": timed_out.request_id,
            "text": "late after API timeout",
        }
        assert not await broker.publish_worker_event(
            timed_out.request_id,
            late_worker_terminal,
            client_id="worker-a",
            websocket=worker_a_socket,
            current_socket=worker_a_socket,
        )
        assert not await broker.publish(timed_out.request_id, late_worker_terminal)
        assert timed_out.terminal_event_type is None
        assert timed_out.queue.empty()
        assert timed_out.final_future is not None and not timed_out.final_future.done()
        await broker.release(timed_out.request_id)

    asyncio.run(scenario())


def test_mode1_tool_event_keeps_durable_journal_cursor_after_normalization() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("req_tool_event_cursor_123", "worker-a")
        state.mode1_web_chat = True
        worker_socket = object()
        state.dispatch_socket = worker_socket
        assert await broker.publish_worker_event(
            state.request_id,
            {
                "type": "chat.tool.call",
                "request_id": state.request_id,
                "event_id": 17,
                "tool_name": "search",
                "call_id": "call-17",
                "arguments": "{\"query\":\"test\"}",
                "status": "running",
            },
            client_id="worker-a",
            websocket=worker_socket,
            current_socket=worker_socket,
        )
        published = state.queue.get_nowait()
        assert published["type"] == "chat.tool.call"
        assert published["event_id"] == 17
        assert published["call_id"] == "call-17"

    asyncio.run(scenario())


def test_broker_normalizes_tool_ids_and_preserves_pre_normalized_citations() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("req_tool_normalize_123", "worker-a")
        state.mode1_web_chat = True
        worker_socket = object()
        state.dispatch_socket = worker_socket
        assert await broker.publish_worker_event(
            state.request_id,
            {
                "type": "chat.tool.call",
                "request_id": state.request_id,
                "id": "call-from-native-id",
                "tool_name": "browser.search",
                "arguments": "{\"query\":\"docs\"}",
                "status": "running",
                "references": [{
                    "url": "https://docs.python.org/3/library/",
                    "title": "Python docs",
                }],
            },
            client_id="worker-a",
            websocket=worker_socket,
            current_socket=worker_socket,
        )
        published = state.queue.get_nowait()
        assert published["call_id"] == "call-from-native-id"
        assert published["references"][0]["url"] == "https://docs.python.org/3/library/"

        assert await broker.publish_worker_event(
            state.request_id,
            {
                "type": "chat.references",
                "request_id": state.request_id,
                "message_id": "assistant-1",
                "references": [{
                    "url": "https://fastapi.tiangolo.com/",
                    "title": "FastAPI docs",
                }],
            },
            client_id="worker-a",
            websocket=worker_socket,
            current_socket=worker_socket,
        )
        reference_event = state.queue.get_nowait()
        assert reference_event["type"] == "chat.references"
        assert reference_event["references"][0]["url"] == "https://fastapi.tiangolo.com/"

    asyncio.run(scenario())


def test_worker_event_replay_with_lost_ack_does_not_duplicate_mode2_delta() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("req_worker_event_dedupe_123", "worker-a")
        worker_socket = object()
        state.dispatch_socket = worker_socket
        event = {
            "type": "chat.delta",
            "request_id": state.request_id,
            "worker_event_id": f"{state.request_id}:1",
            "delta": "one token",
        }
        assert await broker.publish_worker_event(
            state.request_id, event, client_id="worker-a",
            websocket=worker_socket, current_socket=worker_socket,
        )
        # Simulate the server ACK being lost: the Worker replays the exact
        # event ID. It must not append the same token twice to Mode 2 state.
        assert await broker.publish_worker_event(
            state.request_id, event, client_id="worker-a",
            websocket=worker_socket, current_socket=worker_socket,
        )
        assert state.text == "one token"
        assert state.queue.qsize() == 1
        assert state.worker_event_ids == {f"{state.request_id}:1"}

    asyncio.run(scenario())


def test_all_request_scoped_worker_sidecars_require_original_dispatch_socket() -> None:
    source = (ROOT / "app/main.py").read_text(encoding="utf-8")
    # File chunks, DOM evidence, native sidecars, probes and generic
    # Chat/Image progress+terminal ingress must share the exact socket check.
    assert source.count(".owns_dispatch_socket(") == 7
    assert "retry_event_id = await event_journal.append_worker_event(" in source
    retry_ingress = source.split("not terminal_journaled", 1)[1].split("retry_event_id = await event_journal.append_worker_event(", 1)[0]
    assert "active_state.owns_dispatch_socket(" in retry_ingress
    assert "client_id, websocket, registry.sockets.get(client_id)" in retry_ingress
    assert "web_chat_worker_terminal_journaled_event_id" in source
    assert "state.completed_mono is None" in source
    assert "active_state.completed_mono is None" in source


def test_extension_websocket_routes_all_request_events_through_worker_binding() -> None:
    source = (ROOT / "app/main.py").read_text(encoding="utf-8")
    event_handler = source.split('if request_id and message_type in {', 1)[1].split(
        "except WebSocketDisconnect as exc:", 1
    )[0]
    assert "_publish_worker_event_with_native_snapshot_persistence(" in event_handler
    assert "await broker.publish(request_id, message)" not in event_handler

    # The only direct Broker publication in this socket handler is the
    # server-owned disconnect failure, restricted to requests whose
    # dispatch_socket is the exact socket being closed.
    disconnect_handler = source.split("except WebSocketDisconnect as exc:", 1)[1]
    assert "state.client_id == client_id" in disconnect_handler
    assert 'getattr(state, "dispatch_socket", None) is websocket' in disconnect_handler


def test_tool_activity_is_bounded_nonterminal_and_original_socket_scoped() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("req_tool_activity_123", "worker-tool")
        socket = object()
        state.dispatch_socket = socket

        call = {
            "type": "chat.tool.call", "request_id": state.request_id,
            "tool_name": "browser.search", "call_id": "call-123",
            "status": "in_progress", "arguments": "x" * 10000,
        }
        assert not await broker.publish_worker_event(
            state.request_id, call, client_id="other-worker",
            websocket=socket, current_socket=socket,
        )
        assert await broker.publish_worker_event(
            state.request_id, call, client_id="worker-tool",
            websocket=socket, current_socket=socket,
        )
        observed = await state.queue.get()
        assert observed["type"] == "chat.tool.call"
        assert observed["status"] == "running"
        assert len(observed["arguments"]) == 8000
        assert state.text == ""
        assert state.terminal_event_type is None
        assert state.completed_mono is None

        result = {
            "type": "chat.tool.result", "request_id": state.request_id,
            "tool_name": "browser.search", "call_id": "call-123",
            "result_id": "result-123", "status": "finished_successfully",
            "output": "found two useful pages",
            "metadata": {"unbounded": "must not be forwarded"},
        }
        assert await broker.publish_worker_event(
            state.request_id, result, client_id="worker-tool",
            websocket=socket, current_socket=socket,
        )
        observed_result = await state.queue.get()
        assert observed_result == {
            "type": "chat.tool.result", "tool_name": "browser.search",
            "call_id": "call-123", "status": "completed",
            "output": "found two useful pages", "result_id": "result-123",
        }
        assert state.text == "" and state.terminal_event_type is None

        assert await broker.publish_worker_event(
            state.request_id,
            {"type": "chat.completed", "request_id": state.request_id, "text": "done"},
            client_id="worker-tool", websocket=socket, current_socket=socket,
        )
        assert not await broker.publish_worker_event(
            state.request_id, result, client_id="worker-tool",
            websocket=socket, current_socket=socket,
        )
        await broker.release(state.request_id)

    asyncio.run(scenario())


def test_mode1_tool_reference_cards_are_bounded_and_public_https_only() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("req_tool_refs_123", "worker-tool-refs")
        socket = object()
        state.dispatch_socket = socket
        state.mode1_web_chat = True
        event = {
            "type": "chat.tool.result",
            "request_id": state.request_id,
            "tool_name": "browser.search",
            "call_id": "call-refs-123",
            "result_id": "result-refs-123",
            "status": "completed",
            "output": "Found sources.",
            "metadata": {
                "content_references": [{
                    "title": "Python docs",
                    "snippet": "Official documentation",
                    "safe_urls": ["https://docs.python.org/3/library/"],
                }, {
                    "title": "Private address",
                    "url": "https://127.0.0.1/private",
                }],
                "search_result_groups": [{
                    "entries": [{
                        "title": "Second source",
                        "url": "https://example.org/reference",
                    }],
                }],
                "unrelated": {"url": "https://ignored.example.net/private"},
            },
        }
        assert await broker.publish_worker_event(
            state.request_id, event, client_id="worker-tool-refs",
            websocket=socket, current_socket=socket,
        )
        observed = await state.queue.get()
        assert observed["references"] == [
            {
                "url": "https://docs.python.org/3/library/",
                "title": "Python docs",
                "snippet": "Official documentation",
            },
            {
                "url": "https://example.org/reference",
                "title": "Second source",
                "snippet": "",
            },
        ]
        assert "metadata" not in observed
        assert state.text == "" and state.terminal_event_type is None
        await broker.release(state.request_id)

    asyncio.run(scenario())


def test_mode1_tool_events_use_the_existing_worker_and_web_chat_stream_only() -> None:
    source = (ROOT / "app/main.py").read_text(encoding="utf-8")
    event_handler = source.split('if request_id and message_type in {', 1)[1].split(
        "except WebSocketDisconnect as exc:", 1
    )[0]
    assert '"chat.tool.call", "chat.tool.result"' in event_handler
    assert 'request.scope.get("chat2api_mode1_web_chat") is True' in source
    assert '"chat2api_tool": tool_delta' in source

def test_live_voice_resume_requires_same_device_session_and_active_grace_lease() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("live_resume_request_123", "worker-a")
        old_socket = object()
        new_socket = object()
        other_socket = object()
        state.dispatch_socket = old_socket
        state.diagnostics.update({
            "voice_session_id": "gptlive_" + "a" * 32,
            "voice_worker_disconnected": True,
            "voice_worker_resume_deadline_mono": 200.0,
        })
        state.voice_worker_reconnected.clear()

        assert not await broker.resume_voice_worker_request(
            state.request_id, client_id="worker-b",
            session_id="gptlive_" + "a" * 32,
            websocket=new_socket, current_socket=new_socket, now=100.0,
        )
        assert not await broker.resume_voice_worker_request(
            state.request_id, client_id="worker-a",
            session_id="gptlive_" + "b" * 32,
            websocket=new_socket, current_socket=new_socket, now=100.0,
        )
        assert not await broker.resume_voice_worker_request(
            state.request_id, client_id="worker-a",
            session_id="gptlive_" + "a" * 32,
            websocket=other_socket, current_socket=new_socket, now=100.0,
        )
        assert not await broker.resume_voice_worker_request(
            state.request_id, client_id="worker-a",
            session_id="gptlive_" + "a" * 32,
            websocket=new_socket, current_socket=new_socket, now=201.0,
        )
        assert state.dispatch_socket is old_socket
        assert not state.voice_worker_reconnected.is_set()

        assert await broker.resume_voice_worker_request(
            state.request_id, client_id="worker-a",
            session_id="gptlive_" + "a" * 32,
            websocket=new_socket, current_socket=new_socket, now=150.0,
        )
        assert state.dispatch_socket is new_socket
        assert state.voice_worker_reconnected.is_set()
        assert state.diagnostics["voice_worker_disconnected"] is False
        assert state.diagnostics["voice_worker_resume_count"] == 1
        # A repeat probe from the current owner acknowledges the same lease
        # without rebinding or opening another recovery window.
        assert await broker.resume_voice_worker_request(
            state.request_id, client_id="worker-a",
            session_id="gptlive_" + "a" * 32,
            websocket=new_socket, current_socket=new_socket, now=151.0,
        )
        assert state.dispatch_socket is new_socket
        assert state.diagnostics["voice_worker_resume_count"] == 1
        assert state.diagnostics["voice_worker_resumed_at_mono"] == 150.0
        assert "voice_worker_resume_deadline_mono" not in state.diagnostics

        assert not await broker.publish_worker_event(
            state.request_id,
            {"type": "image.progress", "request_id": state.request_id, "kind": "voice-live"},
            client_id="worker-a", websocket=old_socket, current_socket=new_socket,
        )
        assert await broker.publish_worker_event(
            state.request_id,
            {"type": "image.progress", "request_id": state.request_id, "kind": "voice-live"},
            client_id="worker-a", websocket=new_socket, current_socket=new_socket,
        )
        await broker.release(state.request_id)

        terminal = await broker.create("live_resume_terminal_123", "worker-a")
        terminal.dispatch_socket = old_socket
        terminal.diagnostics.update({
            "voice_session_id": "gptlive_" + "c" * 32,
            "voice_worker_disconnected": True,
            "voice_worker_resume_deadline_mono": 200.0,
        })
        terminal.completed_mono = 120.0
        assert not await broker.resume_voice_worker_request(
            terminal.request_id, client_id="worker-a",
            session_id="gptlive_" + "c" * 32,
            websocket=new_socket, current_socket=new_socket, now=150.0,
        )
        await broker.release(terminal.request_id)

    asyncio.run(scenario())



def test_live_voice_resume_requires_exact_session_current_socket_and_grace_deadline() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("voicereq_resume_binding_12345678", "worker-a")
        original_socket = object()
        replacement_socket = object()
        unrelated_current_socket = object()
        state.dispatch_socket = original_socket
        state.diagnostics.update({
            "voice_session_id": "gptlive_" + "a" * 32,
            "voice_worker_disconnected": True,
            "voice_worker_resume_deadline_mono": 100.0,
        })

        assert not await broker.resume_voice_worker_request(
            state.request_id, client_id="worker-b",
            session_id=state.diagnostics["voice_session_id"],
            websocket=replacement_socket, current_socket=replacement_socket, now=99.0,
        )
        assert not await broker.resume_voice_worker_request(
            state.request_id, client_id="worker-a", session_id="gptlive_" + "b" * 32,
            websocket=replacement_socket, current_socket=replacement_socket, now=99.0,
        )
        assert not await broker.resume_voice_worker_request(
            state.request_id, client_id="worker-a",
            session_id=state.diagnostics["voice_session_id"],
            websocket=replacement_socket, current_socket=unrelated_current_socket, now=99.0,
        )
        assert not await broker.resume_voice_worker_request(
            state.request_id, client_id="worker-a",
            session_id=state.diagnostics["voice_session_id"],
            websocket=replacement_socket, current_socket=replacement_socket, now=100.0,
        ), "the lease expires at the exact monotonic deadline"
        assert not await broker.resume_voice_worker_request(
            state.request_id, client_id="worker-a",
            session_id=state.diagnostics["voice_session_id"],
            websocket=replacement_socket, current_socket=replacement_socket, now=101.0,
        )
        assert state.dispatch_socket is original_socket
        assert state.diagnostics["voice_worker_disconnected"] is True
        assert not state.voice_worker_reconnected.is_set()

        assert await broker.resume_voice_worker_request(
            state.request_id, client_id="worker-a",
            session_id=state.diagnostics["voice_session_id"],
            websocket=replacement_socket, current_socket=replacement_socket, now=99.0,
        )
        assert state.dispatch_socket is replacement_socket
        assert state.diagnostics["voice_worker_disconnected"] is False
        assert state.diagnostics["voice_worker_resume_count"] == 1
        assert "voice_worker_resume_deadline_mono" not in state.diagnostics
        assert state.voice_worker_reconnected.is_set()

        # A retry of the same authenticated resume is idempotent; it does not
        # rotate the lease or inflate the recovery count.
        assert await broker.resume_voice_worker_request(
            state.request_id, client_id="worker-a",
            session_id=state.diagnostics["voice_session_id"],
            websocket=replacement_socket, current_socket=replacement_socket, now=99.5,
        )
        assert state.diagnostics["voice_worker_resume_count"] == 1

        stale_event = {
            "type": "image.progress", "request_id": state.request_id,
            "kind": "voice-live", "live_event": "response.done",
        }
        assert not await broker.publish_worker_event(
            state.request_id, stale_event, client_id="worker-a",
            websocket=original_socket, current_socket=replacement_socket,
        )
        assert await broker.publish_worker_event(
            state.request_id, stale_event, client_id="worker-a",
            websocket=replacement_socket, current_socket=replacement_socket,
        )
        await broker.release(state.request_id)

        terminal = await broker.create("voicereq_resume_terminal_12345678", "worker-a")
        terminal.dispatch_socket = original_socket
        terminal.diagnostics.update({
            "voice_session_id": "gptlive_" + "c" * 32,
            "voice_worker_disconnected": True,
            "voice_worker_resume_deadline_mono": 100.0,
        })
        terminal.terminal_event_type = "image.error"
        assert not await broker.resume_voice_worker_request(
            terminal.request_id, client_id="worker-a",
            session_id=terminal.diagnostics["voice_session_id"],
            websocket=replacement_socket, current_socket=replacement_socket, now=99.0,
        )
        await broker.release(terminal.request_id)

    asyncio.run(scenario())


def test_live_voice_resume_serializes_with_inflight_old_socket_publish() -> None:
    async def scenario() -> None:
        broker = RequestBroker()
        state = await broker.create("live_resume_publish_race_123", "worker-a")
        old_socket = object()
        new_socket = object()
        state.dispatch_socket = old_socket
        state.diagnostics.update({
            "voice_session_id": "gptlive_" + "e" * 32,
            "voice_worker_disconnected": True,
            "voice_worker_resume_deadline_mono": 200.0,
        })
        assert not await broker.resume_voice_worker_request(
            state.request_id, client_id="worker-a",
            session_id=state.diagnostics["voice_session_id"],
            websocket=new_socket, current_socket=new_socket, now=150.0,
            current_socket_check=lambda: False,
        )
        assert state.dispatch_socket is old_socket

        publish_entered = asyncio.Event()
        release_publish = asyncio.Event()
        original_publish = broker.publish

        async def delayed_publish(request_id, event):
            publish_entered.set()
            await release_publish.wait()
            return await original_publish(request_id, event)

        broker.publish = delayed_publish
        event_task = asyncio.create_task(broker.publish_worker_event(
            state.request_id,
            {"type": "image.progress", "request_id": state.request_id, "kind": "voice-live"},
            client_id="worker-a", websocket=old_socket, current_socket=old_socket,
        ))
        await asyncio.wait_for(publish_entered.wait(), 1)

        resume_task = asyncio.create_task(broker.resume_voice_worker_request(
            state.request_id, client_id="worker-a",
            session_id=state.diagnostics["voice_session_id"],
            websocket=new_socket, current_socket=new_socket, now=150.0,
        ))
        await asyncio.sleep(0)
        assert not resume_task.done(), "resume must wait for the old socket's in-flight publish"

        release_publish.set()
        assert await event_task is True
        assert await resume_task is True
        assert state.dispatch_socket is new_socket
        assert not await broker.publish_worker_event(
            state.request_id,
            {"type": "image.progress", "request_id": state.request_id, "kind": "voice-live"},
            client_id="worker-a", websocket=new_socket, current_socket=new_socket,
            current_socket_check=lambda: False,
        )

        # Even a stale caller that captured the old socket as current before
        # the handoff cannot publish after the new lease has been accepted.
        assert not await broker.publish_worker_event(
            state.request_id,
            {"type": "image.progress", "request_id": state.request_id, "kind": "voice-live"},
            client_id="worker-a", websocket=old_socket, current_socket=old_socket,
        )
        assert await broker.publish_worker_event(
            state.request_id,
            {"type": "image.progress", "request_id": state.request_id, "kind": "voice-live"},
            client_id="worker-a", websocket=new_socket, current_socket=new_socket,
        )
        await broker.release(state.request_id)

    asyncio.run(scenario())

def test_mode1_journal_write_and_worker_publish_share_voice_resume_lock() -> None:
    source = (ROOT / "app/main.py").read_text(encoding="utf-8")
    start = source.index("async with active_state.worker_event_lock:")
    end = source.index('worker_event_id = str(message.get("worker_event_id")', start)
    protected = source[start:end]
    assert "event_journal.append_worker_event(" in protected
    assert "_publish_worker_event_with_native_snapshot_persistence(" in protected
    assert "lock_held=True" in protected
    assert "current_socket_check=lambda: registry.sockets.get(client_id) is websocket" in protected
    assert "current_socket_check=lambda: registry.sockets.get(client_id) is websocket" in source


def test_unconfirmed_send_visible_notice_provenance_is_fixed_and_scoped():
    event = {
        "type": "chat.error",
        "error_code": "composer_send_unconfirmed",
        "diagnostics": {
            "submit_visible_notice_v1": "new-network-error-notice",
            "submit_visible_notice_baseline_seen": False,
            "submit_visible_notice_text": "private-fixture",
        },
    }
    safe = _worker_terminal_error_provenance(event)
    assert safe["submit_visible_notice_v1"] == "new-network-error-notice"
    assert safe["submit_visible_notice_baseline_seen"] is False
    assert "submit_visible_notice_text" not in safe
    for wrong in (
        {**event, "type": "chat.completed"},
        {**event, "error_code": "response_boundary_unverified"},
        {**event, "diagnostics": {
            "submit_visible_notice_v1": "private-fixture",
            "submit_visible_notice_baseline_seen": True,
        }},
    ):
        result = _worker_terminal_error_provenance(wrong)
        assert "submit_visible_notice_v1" not in result
        assert "submit_visible_notice_baseline_seen" not in result
    result = _worker_terminal_error_provenance({**event, "diagnostics": {
        "submit_visible_notice_v1": "not-sampled",
        "submit_visible_notice_baseline_seen": "private-fixture",
    }})
    assert result["submit_visible_notice_v1"] == "not-sampled"
    assert "submit_visible_notice_baseline_seen" not in result
