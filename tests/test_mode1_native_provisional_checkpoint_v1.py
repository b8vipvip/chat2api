"""Failed native plaintext is an exact owner-bound provisional checkpoint only."""
import asyncio
import os
import sys
import shutil
import subprocess
from pathlib import Path

import pytest

from app.web_chat_event_journal_v1 import WebChatEventJournal
from app.telemetry import _restart_provisional_prefix

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js required")
def test_live_exact_native_provisional_checkpoint():
    result = subprocess.run(["node", str(ROOT / "tests/native_provisional_checkpoint_v1.mjs")],
                            cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Native provisional checkpoint:" in result.stdout


def _checkpoint_event(rid, text):
    return {
        "type": "chat.error", "request_id": rid,
        "error_code": "network_stream_unverified_terminal",
        "error": "unverified terminal",
        "native_provisional_checkpoint_v1": {"version": 1, "stream_id": "stream-1", "text": text},
        "diagnostics": {
            "network_stream_id": "stream-1", "network_unverified_stream_id": "stream-1",
            "network_terminal_stream_id": "stream-1",
            "network_terminal_transport_error": "network-observer-read-AbortError",
            "native_message_identity_bound": True,
            "native_message_identity_reason": "verified-native-message-id",
            "native_reply_scope_bound": True,
            "native_identity_abort_base_gates_satisfied": True,
            "native_boundary_candidate_kind": "fresh-roleless-compact-div-v248",
            "native_provisional_checkpoint_gate": "checkpoint-captured",
        },
    }


def test_journal_native_checkpoint_extends_only_compatible_owner_prefix(tmp_path):
    async def scenario():
        journal = WebChatEventJournal(tmp_path)
        await journal.open()
        owner = "owner-checkpoint"
        text = "| Name | Value |\n| --- | --- |\n| A | 7 |\n| B | 8 |\nEND-TABLE-17"

        accepted = "req_native_compatible_1210"
        await journal.append_worker_event(accepted, owner, {"type": "chat.delta", "delta": "|"})
        await journal.append_worker_event(accepted, owner, _checkpoint_event(accepted, text))
        snapshot = await journal.snapshot(accepted, owner)
        assert snapshot["worker_partial_text"] == "|"
        assert snapshot["native_partial_text"] == text
        assert snapshot["delivered_text"] == ""
        assert snapshot["terminal_status"] == ""
        assert (await journal.snapshot(accepted, "different-owner"))["worker_partial_text"] == ""
        await journal.append_terminal(accepted, owner, "error", "unverified terminal")
        snapshot = await journal.snapshot(accepted, owner)
        assert snapshot["terminal_status"] == "error"
        assert snapshot["delivered_text"] == ""
        assert snapshot["worker_partial_text"] == "|"
        assert snapshot["native_partial_text"] == text

        conflicting = "req_native_conflict_1210"
        await journal.append_worker_event(conflicting, owner, {"type": "chat.delta", "delta": "X"})
        await journal.append_worker_event(conflicting, owner, _checkpoint_event(conflicting, text))
        conflict_snapshot = await journal.snapshot(conflicting, owner)
        assert conflict_snapshot["worker_partial_text"] == "X"
        assert conflict_snapshot["native_partial_text"] == text
        page = await journal.events_after(conflicting, owner, 0)
        terminal = next(event["data"] for event in page["events"] if event["type"] == "worker.terminal")
        assert terminal["native_checkpoint_status"] == "retained-independent"
        assert terminal["native_partial_text_unverified"] is True

        for index, patch in enumerate(("wrong-request", "wrong-stream", "missing-proof", "link", "bad-code", "oversized")):
            rid = f"req_native_bad_{index}_1210"
            await journal.append_worker_event(rid, owner, {"type": "chat.delta", "delta": "|"})
            event = _checkpoint_event(rid, text)
            if patch == "wrong-request":
                event["request_id"] = "req_other"
            elif patch == "wrong-stream":
                event["diagnostics"]["network_terminal_stream_id"] = "old"
            elif patch == "missing-proof":
                event["diagnostics"]["native_message_identity_bound"] = False
            elif patch == "link":
                event["native_provisional_checkpoint_v1"]["text"] = "| Name https://example.invalid/private"
            elif patch == "bad-code":
                event["error_code"] = "another_error"
            elif patch == "oversized":
                event["native_provisional_checkpoint_v1"]["text"] = "|" * 32001
            await journal.append_worker_event(rid, owner, event)
            invalid_snapshot = await journal.snapshot(rid, owner)
            assert invalid_snapshot["worker_partial_text"] == "|"
            assert invalid_snapshot["native_partial_text"] == ""

        # A failed durable append is not a checkpoint or a terminal.
        failed = "req_native_failed_persist_1210"
        await journal.append_worker_event(failed, owner, {"type": "chat.delta", "delta": "|"})
        original_append = journal._append_records
        def fail_append(*args, **kwargs):
            raise OSError("synthetic persistence failure")
        journal._append_records = fail_append
        try:
            with pytest.raises(OSError):
                await journal.append_worker_event(failed, owner, _checkpoint_event(failed, text))
        finally:
            journal._append_records = original_append
        failed_snapshot = await journal.snapshot(failed, owner)
        assert failed_snapshot["worker_partial_text"] == "|"
        assert failed_snapshot["native_partial_text"] == ""
        assert failed_snapshot["delivered_text"] == ""
        assert failed_snapshot["terminal_status"] == ""

        late = "req_native_late_1210"
        await journal.append_worker_event(late, owner, {"type": "chat.delta", "delta": "|"})
        await journal.append_terminal(late, owner, "error", "already finalized")
        await journal.append_worker_event(late, owner, _checkpoint_event(late, text))
        late_snapshot = await journal.snapshot(late, owner)
        assert late_snapshot["worker_partial_text"] == "|"
        assert late_snapshot["native_partial_text"] == ""

    asyncio.run(scenario())



def test_restart_provisional_prefix_keeps_native_dom_text_independent():
    row = {"response_text_provisional": "#"}
    snapshot = {
        "delivered_text": "",
        "worker_partial_text": "#",
        "native_partial_text": "Heading without the Markdown marker",
    }
    assert _restart_provisional_prefix(row, snapshot) == snapshot["native_partial_text"]

    # A longer native representation can be selected, but is never appended
    # to or merged with an incompatible Worker/delivery stream.
    snapshot["native_partial_text"] = "A longer native-only provisional response."
    assert _restart_provisional_prefix(row, snapshot) == snapshot["native_partial_text"]

    # If the prior forensic candidate is longer, preserve it rather than
    # replacing it with a shorter native checkpoint.
    row["response_text_provisional"] = "Existing longer provisional candidate"
    snapshot["native_partial_text"] = "Short native"
    assert _restart_provisional_prefix(row, snapshot) == row["response_text_provisional"]


def test_production_entry_native_checkpoint_remains_nonfinal_owner_recovery(tmp_path):
    import inspect
    script = inspect.getsource(_checkpoint_event) + r"""
import asyncio
from app.entry import app
from fastapi.testclient import TestClient

shared,_=asyncio.run(app.state.api_keys.create("native-checkpoint-production"))
app.state.control_plane.update_client({"web_chat_enabled":True,"api_key_id":shared["key_id"]})
app.state.worker_text_model_management_v146_snapshot=lambda:{
    "data":[{"id":"gpt-5.6-sol","enabled":True,"custom":False}],
    "disabled":[],"default_model":"gpt-5.6-sol",
}
rid="req_native_checkpoint_production_1210"
partial="| Name | Value |\n| --- | --- |\n| A | 7 |\n| B | 8 |\nEND-TABLE-17"
owner=[]
dispatched=[]
async def dispatch(client_id, **kwargs):
    state=app.state.broker.requests[rid]
    assert state.mode1_owner_key_id==owner[0]
    admission=app.state.user_billing.reservation_for_request(rid)
    assert admission["user_id"]==app.state.user_accounts.owner_for_key(owner[0])
    assert admission["state"]=="released"
    assert admission["release_reason"]=="billing_disabled_at_admission"
    dispatched.append(client_id)
    journal=app.state.web_chat_event_journal
    delta={"type":"chat.delta","request_id":rid,"delta":"|","worker_event_id":rid+":delta:1"}
    assert await journal.append_worker_event(rid,owner[0],delta)
    assert await app.state.broker.publish(rid,delta)
    assert (await journal.snapshot(rid,owner[0]))["worker_partial_text"]=="|"
    terminal=_checkpoint_event(rid,partial)
    terminal["worker_event_id"]=rid+":terminal:1"
    assert await journal.append_worker_event(rid,owner[0],terminal)
    assert await app.state.broker.publish(rid,terminal)
    snapshot=await journal.snapshot(rid,owner[0])
    assert snapshot["worker_partial_text"]=="|"
    assert snapshot["native_partial_text"]==partial

app.state.chat_request_service.dispatch=dispatch
origin={"Origin":"http://testserver","Sec-Fetch-Site":"same-origin"}
with TestClient(app) as client:
    # Synthetic Worker transport only: the composed production Mode 1
    # admission, quota/wallet policy and terminal projection still execute.
    app.state.registry.online_client_ids=lambda:["idle-worker"]
    app.state.registry.chatgpt_routing_ready=lambda client_id:True
    app.state.registry.rate_limit_remaining_seconds=lambda client_id:0.0
    registered=client.post("/api/user/register",json={
        "email":"native-checkpoint-production@example.test","password":"web-chat-password-123"})
    assert registered.status_code==200,registered.text
    session=client.get("/api/user/chat/session")
    assert session.status_code==200,session.text
    owner.append(session.json()["key_id"])
    response=client.post("/api/user/chat/completions",
        headers={**origin,"X-Chat2API-User-Key-ID":owner[0],"X-Chat2API-Request-ID":rid},
        json={"model":"default","messages":[{"role":"user","content":"test checkpoint"}],"stream":True})
    assert response.status_code==200,response.text
    assert dispatched==["idle-worker"],response.text
    assert "data: [DONE]" in response.text
    assert "END-TABLE-17" not in response.text
    row=app.state.telemetry.get(rid)
    assert row["status"]=="error"
    assert row["completion_chars"]==0
    assert row["response_text"]==""
    assert row["response_text_available"] is False
    assert row["response_text_provisional"]==partial
    assert row["response_text_provisional_unverified"] is True
    recovered=client.get(f"/api/user/chat/requests/{rid}/recovery")
    assert recovered.status_code==200,recovered.text
    result=recovered.json()
    assert result["status"]=="error" and result["terminal"] is True
    assert result["response_text_available"] is False
    assert result["partial_text"]==partial
    assert result["partial_text_unverified"] is True
    assert result["fallback_text_available"] is True
    assert "END-TABLE-17" not in result["fallback_text"]
    assert client.post("/api/user/logout").status_code==200
    other=client.post("/api/user/register",json={
        "email":"native-checkpoint-other@example.test","password":"web-chat-password-123"})
    assert other.status_code==200,other.text
    assert client.get(f"/api/user/chat/requests/{rid}/recovery").status_code==404
print("production native provisional checkpoint passed")
"""
    env = os.environ.copy()
    env["CHAT2API_DATA_DIR"] = str(tmp_path / "isolated-native-checkpoint")
    env["CHAT2API_API_KEY"] = "native-checkpoint-production-test-key"
    env["CHAT2API_ADMIN_USERNAME"] = "native-checkpoint-root"
    env["CHAT2API_ADMIN_PASSWORD"] = "native-checkpoint-root-test-password"
    for name in ("WEB_CONCURRENCY", "UVICORN_WORKERS", "GUNICORN_WORKERS"):
        env.pop(name, None)
    result = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "production native provisional checkpoint passed" in result.stdout
