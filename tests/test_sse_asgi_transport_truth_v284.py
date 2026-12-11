"""ASGI receive/send evidence for 2–3s client/SDK SSE disconnect forensics.

The proof is strictly transport-level. Passing bytes to ASGI send is NOT
evidence of client receipt, rendering or application acceptance.
"""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.sse_asgi_transport_truth_v284 import SSETransportTruth

RID = "req_asgi_sse_transport_proof123"
SECRET = "DO_NOT_PERSIST_BEARER_SECRET"


class FakeTelemetry:
    def __init__(self):
        self.rows = {RID: {"request_id": RID, "status": "running",
                           "diagnostics": {"request_admission_stage": "sent"}}}
        self.writes = []

    def get(self, request_id):
        current = self.rows.get(request_id)
        return dict(current) if current else None

    async def update(self, request_id, changes):
        self.writes.append((request_id, changes))
        self.rows[request_id] = {**self.rows[request_id], **changes}
        return self.rows[request_id]

    async def merge_diagnostics(self, request_id, patch):
        self.writes.append((request_id, {"diagnostics_patch": patch}))
        row = self.rows[request_id]
        row["diagnostics"] = {**row.get("diagnostics", {}), **patch}
        return dict(row)


def run(app, *, path="/v1/chat/completions", peer_disconnect=False,
        failing_send=False):
    scope = {"type": "http", "path": path, "method": "POST"}
    outbound = []

    async def receive():
        return {"type": "http.disconnect"} if peer_disconnect else {
            "type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if failing_send and message["type"] == "http.response.body":
            raise OSError(SECRET)
        outbound.append(message)

    async def execute():
        await app(scope, receive, send)

    if failing_send:
        with pytest.raises(OSError, match=SECRET):
            asyncio.run(execute())
    else:
        asyncio.run(execute())
    return scope, outbound


def test_normal_asgi_stream_does_not_claim_client_received_final_text():
    telemetry = FakeTelemetry()
    state = SimpleNamespace(diagnostics={"worker_terminal": "chat.completed"})

    async def app(scope, receive, send):
        scope["chat2api_sse_request_id"] = RID
        scope["chat2api_sse_broker_state"] = state
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream; charset=utf-8")]})
        await send({"type": "http.response.body", "body": b"data: {\"hello\":true}\n\n",
                    "more_body": True})
        await send({"type": "http.response.body", "body": b"data: [DONE]\n\n",
                    "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    _, outbound = run(SSETransportTruth(app, telemetry))
    assert len(outbound) == 4
    diagnostics = telemetry.get(RID)["diagnostics"]
    evidence = diagnostics["api_stream_transport_truth"]
    assert diagnostics["api_delivery_state"] == "asgi-complete-unconfirmed"
    assert evidence["asgi_done_frame_sent"] is True
    assert evidence["asgi_final_body_sent"] is True
    assert evidence["asgi_body_chunks_sent"] == 3
    assert evidence["asgi_body_bytes_sent"] == len(b'data: {"hello":true}\n\n') + len(b"data: [DONE]\n\n")
    assert diagnostics["api_stream_peer_disconnect_seen"] is False
    assert diagnostics["request_admission_stage"] == "sent"
    assert state.diagnostics["worker_terminal"] == "chat.completed"


def test_real_http_disconnect_before_done_is_captured_from_receive():
    telemetry = FakeTelemetry()
    state = SimpleNamespace(diagnostics={})

    async def app(scope, receive, send):
        scope["chat2api_sse_request_id"] = RID
        scope["chat2api_sse_broker_state"] = state
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")]})
        await send({"type": "http.response.body", "body": b"data: {}\n\n", "more_body": True})
        assert (await receive())["type"] == "http.disconnect"

    scope, _ = run(SSETransportTruth(app, telemetry), peer_disconnect=True)
    assert scope["chat2api_sse_transport_truth"]["http_disconnect_seen"] is True
    row = telemetry.get(RID)
    evidence = row["diagnostics"]["api_stream_transport_truth"]
    assert row["status"] == "running"  # Worker/Broker terminal stays authoritative
    assert row["diagnostics"]["api_delivery_state"] == "disconnected"
    assert row["diagnostics"]["api_stream_peer_disconnect_seen"] is True
    assert evidence["http_disconnect_ms"] is not None
    assert evidence["asgi_done_frame_sent"] is False
    assert state.diagnostics["api_delivery_state"] == "disconnected"
    assert state.diagnostics["api_stream_transport_truth"]["http_disconnect_seen"] is True


def test_cancelled_empty_final_body_after_done_does_not_mean_early_disconnect():
    # Reproduces req_5692be71: a 181s real SSE reached the browser
    # stop+[DONE] but Starlette's empty final ASGI body was cancelled.
    telemetry = FakeTelemetry()
    state = SimpleNamespace(diagnostics={})

    async def app(scope, receive, send):
        scope["chat2api_sse_request_id"] = RID
        scope["chat2api_sse_broker_state"] = state
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")]})
        await send({"type": "http.response.body",
                    "body": b"data: [DONE]\n\n", "more_body": True})
        await send({"type": "http.response.body",
                    "body": b"", "more_body": False})

    async def sender(message):
        if message["type"] == "http.response.body" and not message.get("more_body", True):
            raise asyncio.CancelledError()

    async def run_cancelled():
        await SSETransportTruth(app, telemetry)(
            {"type": "http", "method": "POST", "path": "/v1/chat/completions"},
            lambda: {"type": "http.request", "body": b"", "more_body": False},
            sender,
        )

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run_cancelled())
    diag = telemetry.get(RID)["diagnostics"]
    assert diag["api_stream_peer_disconnect_seen"] is False
    assert diag["api_delivery_state"] == "asgi-done-sent-close-cancelled-unconfirmed"
    truth = diag["api_stream_transport_truth"]
    assert truth["asgi_done_frame_sent"] is True
    assert truth["asgi_final_body_sent"] is False
    assert truth["asgi_send_error"] == "CancelledError"


def test_send_error_keeps_actual_exception_and_classifies_delivery_state():
    telemetry = FakeTelemetry()
    state = SimpleNamespace(diagnostics={})

    async def app(scope, receive, send):
        scope["chat2api_sse_request_id"] = RID
        scope["chat2api_sse_broker_state"] = state
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")]})
        await send({"type": "http.response.body", "body": SECRET.encode(), "more_body": True})

    run(SSETransportTruth(app, telemetry), failing_send=True)
    diag = telemetry.get(RID)["diagnostics"]
    assert diag["api_delivery_state"] == "asgi-send-error"
    assert diag["api_stream_transport_truth"]["asgi_send_error"] == "OSError"
    assert diag["api_stream_transport_truth"]["asgi_body_bytes_sent"] == 0
    assert SECRET not in str(diag)


def test_generated_sse_json_text_that_mentions_done_is_not_done_frame():
    telemetry = FakeTelemetry()

    async def app(scope, receive, send):
        scope["chat2api_sse_request_id"] = RID
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")]})
        await send({"type": "http.response.body",
                    "body": b'data: {"content":"data: [DONE]"}\n\n', "more_body": False})

    run(SSETransportTruth(app, telemetry))
    diag = telemetry.get(RID)["diagnostics"]
    assert diag["api_stream_transport_truth"]["asgi_done_frame_sent"] is False
    assert diag["api_delivery_state"] == "asgi-incomplete"


def test_unrelated_route_and_nonstream_json_are_passthrough_without_telemetry():
    for path, mime in (("/healthz", b"text/event-stream"),
                       ("/v1/chat/completions", b"application/json")):
        telemetry = FakeTelemetry()

        async def app(scope, receive, send):
            scope["chat2api_sse_request_id"] = RID
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", mime)]})
            await send({"type": "http.response.body", "body": b"ok", "more_body": False})

        run(SSETransportTruth(app, telemetry), path=path)
        assert telemetry.writes == []


def test_sse_transport_fields_are_bounded_and_do_not_store_credential_payload():
    telemetry = FakeTelemetry()

    async def app(scope, receive, send):
        scope["chat2api_sse_request_id"] = RID
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")]})
        await send({"type": "http.response.body",
                    "body": b"data: " + SECRET.encode() * 1000 + b"\n\n",
                    "more_body": True})

    run(SSETransportTruth(app, telemetry))
    diag = telemetry.get(RID)["diagnostics"]
    assert SECRET not in str(diag)
    assert diag["api_stream_transport_truth"]["asgi_body_bytes_sent"] > 5000
    assert diag["api_delivery_state"] == "asgi-incomplete"


def test_main_wires_same_request_broker_state_and_no_request_body_copy():
    server = (Path(__file__).resolve().parents[1] / "app/main.py").read_text("utf8")
    assert "app.add_middleware(SSETransportTruth, telemetry=telemetry)" in server
    assert 'request.scope["chat2api_sse_broker_state"] = state' in server
    assert 'request.scope["chat2api_sse_request_id"] = request_id' in server
    assert "chat2api_sse_transport_truth" in server


@pytest.mark.parametrize(
    ("frames", "expected_done"),
    [
        # ASGI servers are free to combine several SSE events into one send.
        ([b'data: {"step":1}\n\ndata: [DONE]\n\n'], True),
        # TCP/ASGI boundaries need not align with an SSE line or event.
        ([b"data: [DO", b"NE]\r\n", b"\r\n"], True),
        ([b"data: [DONE]\n", b"\n"], True),
        # A textual mention in another data value must not be a DONE event.
        ([b'data: {"content":"data: [DONE]"}\n\n'], False),
        # A second data field invalidates the whole candidate event.
        ([b"data: [DONE]\ndata: more\n\n"], False),
        # Closing the event with no blank line is not a complete SSE frame.
        ([b"data: [DONE]\n"], False),
        # Huge data fields are skipped without keeping response bytes.
        ([b"data: " + b"X" * 100_000 + b"\n\n", b"data: [DONE]\n\n"], True),
    ],
)
def test_sse_done_detection_follows_event_framing_across_body_sends(
    frames, expected_done,
):
    telemetry = FakeTelemetry()

    async def app(scope, receive, send):
        scope["chat2api_sse_request_id"] = RID
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")]})
        for frame in frames:
            await send({"type": "http.response.body", "body": frame,
                        "more_body": True})
        await send({"type": "http.response.body", "body": b"",
                    "more_body": False})

    run(SSETransportTruth(app, telemetry))
    evidence = telemetry.get(RID)["diagnostics"]["api_stream_transport_truth"]
    assert evidence["asgi_done_frame_sent"] is expected_done
    assert evidence["asgi_body_bytes_sent"] == sum(map(len, frames))
    assert evidence["asgi_receive_calls"] == 0
    assert evidence["asgi_receive_messages"] == 0
    assert evidence["asgi_receive_last_ms"] is None
    assert telemetry.get(RID)["diagnostics"]["api_delivery_state"] == (
        "asgi-complete-unconfirmed" if expected_done else "asgi-incomplete"
    )


def test_disconnect_absence_has_observation_coverage_not_false_negative_proof():
    telemetry = FakeTelemetry()

    async def app(scope, receive, send):
        scope["chat2api_sse_request_id"] = RID
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")]})
        assert (await receive())["type"] == "http.request"
        await send({"type": "http.response.body", "body": b": alive\n\n",
                    "more_body": True})

    run(SSETransportTruth(app, telemetry))
    evidence = telemetry.get(RID)["diagnostics"]["api_stream_transport_truth"]
    assert evidence["http_disconnect_seen"] is False
    assert evidence["asgi_receive_calls"] == 1
    assert evidence["asgi_receive_messages"] == 1
    assert evidence["asgi_receive_last_ms"] is not None


def test_done_detection_does_not_scan_failed_asgi_send():
    telemetry = FakeTelemetry()

    async def app(scope, receive, send):
        scope["chat2api_sse_request_id"] = RID
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")]})
        await send({"type": "http.response.body", "body": b"data: [DONE]\n\n",
                    "more_body": True})

    run(SSETransportTruth(app, telemetry), failing_send=True)
    evidence = telemetry.get(RID)["diagnostics"]["api_stream_transport_truth"]
    assert evidence["asgi_done_frame_sent"] is False
    assert evidence["asgi_send_error"] == "OSError"



def test_atomic_sse_diagnostics_merge_preserves_concurrent_worker_fields(tmp_path):
    """An old diagnostic snapshot cannot erase a newly committed terminal.

    The SSE observer used to read diagnostics outside TelemetryStore's lock,
    then call update() with an entire stale dictionary. The new patch must
    coexist with finalization, native-content evidence, file status, and
    existing response payload even when writes are scheduled concurrently.
    """
    from app.telemetry import TelemetryStore

    async def scenario():
        store = TelemetryStore(tmp_path)
        await store.upsert({
            "request_id": RID, "status": "running",
            "diagnostics": {"request_admission_stage": "accepted"},
        })
        # A Worker terminal may arrive before HTTP finally unwinds.
        await store.update(RID, {
            "status": "completed",
            "response_text": "worker original reply",
            "diagnostics": {
                "request_admission_stage": "accepted",
                "worker_terminal": "chat.completed",
                "native_snapshot_terminal_complete": True,
                "generated_files_ready": 3,
            },
        })
        await asyncio.gather(*(
            store.merge_diagnostics(RID, {f"concurrent_proof_{n}": n})
            for n in range(12)
        ))
        await store.merge_diagnostics(RID, {
            "api_delivery_state": "disconnected",
            "api_stream_peer_disconnect_seen": True,
        })
        row = store.get(RID)
        diag = row["diagnostics"]
        assert row["status"] == "completed"
        assert row["response_text"] == "worker original reply"
        assert diag["request_admission_stage"] == "accepted"
        assert diag["worker_terminal"] == "chat.completed"
        assert diag["native_snapshot_terminal_complete"] is True
        assert diag["generated_files_ready"] == 3
        assert diag["api_delivery_state"] == "disconnected"
        assert all(diag[f"concurrent_proof_{n}"] == n for n in range(12))

    asyncio.run(scenario())


def test_atomic_sse_evidence_patch_does_not_resurrect_evicted_request(tmp_path):
    from app.telemetry import TelemetryStore

    async def scenario():
        store = TelemetryStore(tmp_path, max_items=1)
        with pytest.raises(KeyError, match="Unknown request"):
            await store.merge_diagnostics(RID, {"api_delivery_state": "disconnected"})
        assert store.recent() == []
        await store.upsert({"request_id": RID, "status": "running"})
        await store.upsert({"request_id": "req_later_eviction", "status": "running"})
        archived = store.get_archived(RID)
        assert archived is not None
        with pytest.raises(KeyError, match="Unknown request"):
            await store.merge_diagnostics(RID, {"api_delivery_state": "disconnected"})
        assert len(store.recent()) == 1
        assert store.get(RID) is None
        assert store.get_archived(RID) == archived

    asyncio.run(scenario())


def test_sse_middleware_merges_late_transport_truth_after_worker_finalization(tmp_path):
    from app.telemetry import TelemetryStore

    async def scenario():
        store = TelemetryStore(tmp_path)
        await store.upsert({"request_id": RID, "status": "running",
                            "diagnostics": {"request_admission_stage": "sent"}})
        state = SimpleNamespace(diagnostics={"worker_terminal": "chat.completed"})
        scope = {"type": "http", "path": "/v1/chat/completions", "method": "POST"}

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            return None

        async def app(scope, receive, send):
            scope["chat2api_sse_request_id"] = RID
            scope["chat2api_sse_broker_state"] = state
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"text/event-stream")]})
            await send({"type": "http.response.body", "body": b": keepalive\n\n",
                        "more_body": True})
            assert (await receive())["type"] == "http.disconnect"
            # Finalization races with the middleware unwind.
            await store.update(RID, {
                "status": "completed",
                "response_text": "owned-by-Worker",
                "diagnostics": {
                    "native_capture_revision": 42,
                    "request_admission_stage": "sent",
                    "worker_terminal": "chat.completed",
                },
            })

        await SSETransportTruth(app, store)(scope, receive, send)
        row = store.get(RID)
        assert row["status"] == "completed"
        assert row["response_text"] == "owned-by-Worker"
        assert row["diagnostics"]["native_capture_revision"] == 42
        assert row["diagnostics"]["worker_terminal"] == "chat.completed"
        assert row["diagnostics"]["api_delivery_state"] == "disconnected"
        assert state.diagnostics["api_delivery_state"] == "disconnected"

    asyncio.run(scenario())



def test_terminal_snapshot_cannot_erase_authoritative_asgi_transport_proof(tmp_path):
    """A stale Worker diagnostics snapshot must not erase later ASGI truth.

    This is the reverse race of PR #703. A passive observer can save the
    actual terminal frames before a detached finalizer performs a full
    diagnostics upsert from a previously taken snapshot. Preserve only the
    server-authored transport proof, never freeze unrelated Worker evidence.
    """
    from app.telemetry import TelemetryStore

    async def scenario():
        store = TelemetryStore(tmp_path)
        await store.upsert({
            "request_id": RID, "status": "running",
            "diagnostics": {"worker_phase": "dispatched"},
        })
        proof = {
            "http_disconnect_seen": False,
            "asgi_done_frame_sent": True,
            "asgi_final_body_sent": True,
            "asgi_body_chunks_sent": 13,
        }
        await store.merge_diagnostics(RID, {
            "api_stream_transport_truth": proof,
            "api_stream_peer_disconnect_seen": False,
            "api_delivery_state": "asgi-complete-unconfirmed",
        })
        # A detached task writes an older pre-observation snapshot.
        await store.upsert({
            "request_id": RID, "status": "completed",
            "response_text": "Worker authoritative final text",
            "diagnostics": {"worker_terminal": "chat.completed"},
        })
        row = store.get(RID)
        assert row["status"] == "completed"
        assert row["response_text"] == "Worker authoritative final text"
        diag = row["diagnostics"]
        assert diag["worker_terminal"] == "chat.completed"
        assert diag["api_stream_transport_truth"] == proof
        assert diag["api_stream_peer_disconnect_seen"] is False
        assert diag["api_delivery_state"] == "asgi-complete-unconfirmed"

        # A second late full update cannot fabricate a different transport
        # verdict. A real observer patch, on the other hand, can replace its
        # own authority when the actual HTTP disconnect is observed.
        await store.update(RID, {"diagnostics": {
            "worker_terminal": "chat.completed",
            "api_delivery_state": "stale-worker-assumption",
        }})
        assert store.get(RID)["diagnostics"]["api_delivery_state"] == (
            "asgi-complete-unconfirmed"
        )
        await store.merge_diagnostics(RID, {
            "api_stream_transport_truth": {
                "http_disconnect_seen": True,
                "asgi_done_frame_sent": False,
                "asgi_final_body_sent": False,
            },
            "api_stream_peer_disconnect_seen": True,
            "api_delivery_state": "disconnected",
        })
        assert store.get(RID)["diagnostics"]["api_delivery_state"] == "disconnected"
        assert store.get(RID)["diagnostics"]["api_stream_peer_disconnect_seen"] is True

    asyncio.run(scenario())


def test_absent_sse_transport_proof_does_not_freeze_other_delivery_state(tmp_path):
    from app.telemetry import TelemetryStore

    async def scenario():
        store = TelemetryStore(tmp_path)
        await store.upsert({"request_id": RID, "status": "running",
                            "diagnostics": {"api_delivery_state": "pending"}})
        await store.upsert({"request_id": RID,
                            "diagnostics": {"api_delivery_state": "completed"}})
        assert store.get(RID)["diagnostics"]["api_delivery_state"] == "completed"

    asyncio.run(scenario())
