"""Owner-scoped GET fallback keeps active durable text explicitly provisional."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.user_commerce import USER_SESSION_COOKIE
from app.web_chat_recovery_api import install_web_chat_recovery_api


REQUEST_ID = "req_active_partial_fixture"
OWNER_KEY = "key_active_partial_fixture"


class Accounts:
    def authenticate(self, token):
        return {"user_id": token} if token in {"owner", "other"} else None

    def owns_key(self, owner, key):
        return owner == "owner" and key == OWNER_KEY


def make_fixture(*, mode=True, checkpoint="durable partial", journal_terminal="",
                 worker_terminal=None):
    app = FastAPI()
    row = {
        "request_id": REQUEST_ID, "api_key_id": OWNER_KEY,
        "status": "running", "web_chat_mode": mode,
        "response_text": "", "response_text_available": False,
    }
    journal_reads = []

    async def snapshot(request_id, key_id):
        journal_reads.append((request_id, key_id))
        return {
            "last_event_id": 9, "terminal_status": journal_terminal,
            "worker_partial_text": checkpoint,
        }

    state = SimpleNamespace(terminal_event_type=worker_terminal)
    app.state.user_accounts = Accounts()
    app.state.telemetry = SimpleNamespace(
        get_archived=lambda request_id: row if request_id == REQUEST_ID else None,
    )
    app.state.broker = SimpleNamespace(requests={REQUEST_ID: state})
    app.state.web_chat_event_journal = SimpleNamespace(snapshot=snapshot)
    install_web_chat_recovery_api(app)
    return app, state, journal_reads


@pytest.mark.parametrize("worker_terminal,phase", [(None, "generating"), ("chat.completed", "finalizing")])
def test_live_mode1_poll_recovers_only_existing_provisional_checkpoint(worker_terminal, phase):
    app, state, reads = make_fixture(worker_terminal=worker_terminal)
    path = f"/api/user/chat/requests/{REQUEST_ID}/recovery"
    with TestClient(app) as client:
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "private, no-store"
        payload = response.json()
        assert payload["request_id"] == REQUEST_ID
        assert payload["status"] == "running" and payload["terminal"] is False
        assert payload["phase"] == phase and payload["recoverable"] is True
        assert payload["active"] is True and payload["last_event_id"] == 9
        assert payload["partial_text"] == "durable partial"
        assert payload["partial_text_available"] is True
        assert payload["partial_text_unverified"] is True
        assert payload["response_text"] == "" and payload["response_text_available"] is False
        assert app.state.broker.requests[REQUEST_ID] is state
        assert reads == [(REQUEST_ID, OWNER_KEY)]

        client.cookies.set(USER_SESSION_COOKIE, "other")
        denied = client.get(path)
        assert denied.status_code == 404
        assert denied.headers["cache-control"] == "private, no-store"
        assert reads == [(REQUEST_ID, OWNER_KEY)]  # No other owner's journal read.


@pytest.mark.parametrize("options", [
    {"mode": False},
    {"checkpoint": ""},
    {"journal_terminal": "completed"},
    {"journal_terminal": "error"},
])
def test_active_poll_does_not_invent_partial_or_promote_terminal(options):
    app, _, _ = make_fixture(**options)
    with TestClient(app) as client:
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        response = client.get(f"/api/user/chat/requests/{REQUEST_ID}/recovery")
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "running" and payload["terminal"] is False
        assert not payload.get("partial_text")
        assert not payload.get("partial_text_unverified")
        assert payload["response_text"] == "" and payload["response_text_available"] is False


@pytest.mark.parametrize("transport,write_result,expected_phase", [
    ("recovery", "saved", None),
    ("recovery", "raises", "persisting_terminal"),
    ("recovery", "conflict", "rechecking_terminal"),
    ("events", "saved", None),
    ("events", "raises", None),
])
@pytest.mark.parametrize("checkpoint", ["durable partial", ""])
def test_lost_broker_checkpoint_keeps_unverified_provenance(transport, write_result, expected_phase, checkpoint):
    import json

    app, _, reads = make_fixture(journal_terminal="stalled", checkpoint=checkpoint)
    app.state.broker.requests.clear()
    writes = []

    async def upsert(record, **kwargs):
        writes.append((record, kwargs))
        if write_result == "raises":
            raise OSError("fixture write failure")
        if write_result == "conflict":
            return None
        return {**record}

    async def events_after(request_id, key_id, cursor, limit):
        assert (request_id, key_id) == (REQUEST_ID, OWNER_KEY)
        return {"events": [], "last_event_id": 9}

    async def append_terminal(request_id, key_id, status, message):
        assert (request_id, key_id, status) == (REQUEST_ID, OWNER_KEY, "stalled")

    app.state.telemetry.upsert = upsert
    app.state.telemetry.get = app.state.telemetry.get_archived
    app.state.web_chat_event_journal.events_after = events_after
    app.state.web_chat_event_journal.append_terminal = append_terminal
    path = f"/api/user/chat/requests/{REQUEST_ID}/{transport}"
    with TestClient(app) as client:
        client.cookies.set(USER_SESSION_COOKIE, "other")
        assert client.get(path).status_code == 404
        assert not reads and not writes
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        response = client.get(path)
        assert response.status_code == 200
        if transport == "events":
            assert ("event: recovery.stalled" if write_result == "saved"
                    else "event: recovery.pending") in response.text
            payload = json.loads(next(line[6:] for line in response.text.splitlines()
                                      if line.startswith("data: ")))
        else:
            payload = response.json()
            assert payload["request_id"] == REQUEST_ID
            if expected_phase:
                assert payload["phase"] == expected_phase
                assert payload["recoverable"] is True
            else:
                assert payload["response_text"] == ""
                assert payload["response_text_available"] is False
        assert payload["status"] == ("stalled" if write_result == "saved" else "recovering")
        assert payload["terminal"] is (write_result == "saved")
        assert payload["partial_text"] == checkpoint
        assert payload["partial_text_available"] is bool(checkpoint)
        assert payload["partial_text_unverified"] is bool(checkpoint)
        assert all(key == OWNER_KEY and rid == REQUEST_ID for rid, key in reads)
        assert len(writes) == 1 and writes[0][1]["reconcile_running"] is True
        assert writes[0][0]["status"] == "stalled"
        assert writes[0][0]["response_text_available"] is False
        assert not app.state.broker.requests


@pytest.mark.parametrize("compacted", [False, True])
def test_reconnect_never_exposes_stalled_before_telemetry_is_durable(tmp_path, monkeypatch, compacted):
    import asyncio
    import json
    import app.web_chat_event_journal_v1 as journal_module

    # Use the real SQLite journal and let normal retention compact the earlier
    # Worker frame. Only archival writes are deliberately failed in this test.
    if compacted:
        monkeypatch.setattr(journal_module, "_MAX_EVENTS_PER_REQUEST", 1)
    journal = journal_module.WebChatEventJournal(tmp_path)
    asyncio.run(journal.open())
    asyncio.run(journal.append_worker_event(
        REQUEST_ID, OWNER_KEY, {"type": "chat.delta", "delta": "durable partial"},
    ))
    app, _, _ = make_fixture()
    app.state.broker.requests.clear()
    app.state.web_chat_event_journal = journal
    row = app.state.telemetry.get_archived(REQUEST_ID)
    app.state.telemetry.get = app.state.telemetry.get_archived
    writes = []

    async def upsert(record, **kwargs):
        writes.append((record, kwargs))
        if len(writes) <= 2:
            raise OSError("isolated archive write failure")
        row.update(record)
        return dict(row)

    app.state.telemetry.upsert = upsert
    path = f"/api/user/chat/requests/{REQUEST_ID}/events"

    def frames(response):
        assert response.status_code == 200
        parsed = []
        for block in response.text.strip().split("\n\n"):
            fields = dict(line.split(": ", 1) for line in block.splitlines()
                          if ": " in line)
            if "data" in fields:
                parsed.append((fields.get("id"), fields.get("event"), json.loads(fields["data"])))
        return parsed

    with TestClient(app) as client:
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        first = frames(client.get(path))
        assert first[-1][0:2] == (None, "recovery.pending")
        assert first[-1][2]["terminal"] is False and row["status"] == "running"
        snapshot = asyncio.run(journal.snapshot(REQUEST_ID, OWNER_KEY))
        assert snapshot["terminal_status"] == "stalled"
        terminal_id = snapshot["last_event_id"]
        page = asyncio.run(journal.events_after(REQUEST_ID, OWNER_KEY, 0))
        assert (page["first_event_id"] > 1) is compacted

        client.cookies.set(USER_SESSION_COOKIE, "other")
        assert client.get(path).status_code == 404
        assert len(writes) == 1
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        second = frames(client.get(path))
        assert second[-1][0:2] == (None, "recovery.pending")
        assert second[-1][2]["terminal"] is False
        assert second[-1][2]["partial_text"] == "durable partial"
        assert second[-1][2]["partial_text_unverified"] is True
        assert all(frame[0] != str(terminal_id) and frame[2].get("terminal") is not True
                   for frame in second)
        assert len(writes) == 2 and row["status"] == "running"
        assert asyncio.run(journal.snapshot(REQUEST_ID, OWNER_KEY))["last_event_id"] == terminal_id

        third = frames(client.get(path))
        assert third[-1][0:2] == (str(terminal_id), "recovery.stalled")
        assert third[-1][2]["terminal"] is True
        assert third[-1][2]["partial_text_unverified"] is True
        assert row["status"] == "stalled" and row["response_text_available"] is False
        assert len(writes) == 3
        # After successful persistence, normal replay/compaction remains
        # terminal and idempotent, with exactly the original journal cursor.
        fourth = frames(client.get(path))
        assert fourth[-1][0] == str(terminal_id)
        assert fourth[-1][1] == ("replay.reset" if compacted else "delivery.stalled")
        assert fourth[-1][2]["partial_text_unverified"] is True
        assert len(writes) == 3
        assert not app.state.broker.requests


def test_compacted_snapshot_rechecks_stall_written_after_page_read(tmp_path, monkeypatch):
    import asyncio
    import json
    import app.web_chat_event_journal_v1 as journal_module

    monkeypatch.setattr(journal_module, "_MAX_EVENTS_PER_REQUEST", 1)
    journal = journal_module.WebChatEventJournal(tmp_path)
    asyncio.run(journal.open())
    for delta in ("durable ", "partial"):
        asyncio.run(journal.append_worker_event(REQUEST_ID, OWNER_KEY, {"type": "chat.delta", "delta": delta}))
    app, _, _ = make_fixture()
    app.state.broker.requests.clear()
    app.state.web_chat_event_journal = journal
    app.state.telemetry.get = app.state.telemetry.get_archived
    row = app.state.telemetry.get_archived(REQUEST_ID)
    original_page = journal.events_after
    writes = []

    async def racing_page(*args, **kwargs):
        page = await original_page(*args, **kwargs)
        assert page["first_event_id"] > 1 and not page["terminal_status"]
        # Another request's first durable append wins after the page read,
        # before this reconnect reads its compacted summary.
        await journal.append_terminal(REQUEST_ID, OWNER_KEY, "stalled", "fixture lost lease")
        return page

    async def fail_write(record, **kwargs):
        writes.append(record)
        raise OSError("isolated archive write failure")

    journal.events_after = racing_page
    app.state.telemetry.upsert = fail_write
    with TestClient(app) as client:
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        response = client.get(f"/api/user/chat/requests/{REQUEST_ID}/events")
    assert response.status_code == 200
    assert "event: recovery.pending" in response.text
    assert "event: replay.reset" not in response.text and "id: " not in response.text
    payload = json.loads(next(line[6:] for line in response.text.splitlines() if line.startswith("data: ")))
    assert payload["terminal"] is False and payload["partial_text_unverified"] is True
    assert payload["partial_text"] == "durable partial"
    assert row["status"] == "running" and len(writes) == 1
    assert asyncio.run(journal.snapshot(REQUEST_ID, OWNER_KEY))["terminal_status"] == "stalled"


@pytest.mark.parametrize("formal_available,archived,delivered", [
    (False, "retained unverified archive candidate", ""),
    (False, "", ""),
    (False, "retained unverified archive candidate", "retained unverified archive candidate"),
    (True, "authoritative final answer", "authoritative final answer"),
    (True, "authoritative final answer", ""),
])
def test_completed_replay_never_exposes_unavailable_archive_text_as_final(
    tmp_path, formal_available, archived, delivered,
):
    import asyncio
    import json
    from app.web_chat_event_journal_v1 import WebChatEventJournal

    journal = WebChatEventJournal(tmp_path)
    asyncio.run(journal.open())
    asyncio.run(journal.append_worker_event(
        REQUEST_ID, OWNER_KEY, {"type": "chat.delta", "delta": "owned checkpoint"},
    ))
    if delivered:
        asyncio.run(journal.append_delivery(REQUEST_ID, OWNER_KEY, delivered))
    initial = asyncio.run(journal.snapshot(REQUEST_ID, OWNER_KEY))
    assert initial["terminal_status"] == ""
    app, _, _ = make_fixture()
    app.state.web_chat_event_journal = journal
    app.state.broker.requests.clear()
    row = app.state.telemetry.get_archived(REQUEST_ID)
    row.update(status="completed", response_text=archived,
               response_text_available=formal_available)
    app.state.telemetry.get = app.state.telemetry.get_archived
    path = f"/api/user/chat/requests/{REQUEST_ID}"

    with TestClient(app) as client:
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        before = client.get(path + "/recovery").json()
        assert before["status"] == "completed" and before["terminal"] is True
        assert before["response_text_available"] is formal_available
        assert before["response_text"] == (archived if formal_available else "")
        client.cookies.set(USER_SESSION_COOKIE, "other")
        assert client.get(path + "/events").status_code == 404
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        response = client.get(path + f"/events?after={initial['last_event_id']}")
        assert response.status_code == 200
        assert "event: recovery.terminal" in response.text
        frame = json.loads(next(line[6:] for line in response.text.splitlines()
                                if line.startswith("data: ")))
        assert frame["status"] == "completed" and frame["terminal"] is True
        after = asyncio.run(journal.snapshot(REQUEST_ID, OWNER_KEY))
        if formal_available:
            assert frame["response_text"] == archived
            assert (after["terminal_status"] == "completed") is (archived == delivered)
        else:
            assert "response_text" not in frame, "a receipt with no available body carries no authoritative text"
            assert after["terminal_status"] == "", "do not create missing delivery proof from unavailable text"
        recovered = client.get(path + "/recovery").json()
        assert recovered["response_text_available"] is formal_available
        assert recovered["response_text"] == (archived if formal_available else "")
