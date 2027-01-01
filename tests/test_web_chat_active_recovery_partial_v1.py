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
