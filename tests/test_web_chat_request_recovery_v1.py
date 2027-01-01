"""W-04 recovery contract: owner-scoped snapshots and no duplicate dispatch."""
import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Response
from fastapi.testclient import TestClient

from app.user_commerce import USER_SESSION_COOKIE
import app.web_chat_event_journal_v1 as event_journal_module

from app.config import Settings
from app.main import create_app
from app.user_console_v104_patch import install_user_console_v104_patch
from app.web_chat_recovery_api import install_web_chat_recovery_api, _completed_delivery_text
from app.web_chat_cancellation_v1 import (
    WebChatAdmissionCancelled, WebChatCancellationSignal,
    await_worker_admission_or_cancel,
)


ROOT = Path(__file__).resolve().parents[1]
RECOVERY_JS = ROOT / "app" / "chat_stream_recovery_v1.js"



@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the Web Chat stream harness")
def test_in_band_stream_failure_settles_without_recovery_polling():
    harness = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/chat_client_v1.js', 'utf8');
const conversation = {messages: []};
const notices = [];
let polls = 0;
const node = {classList: {add() {}, remove() {}}, focus() {}};
const sidebarAttributes = new Map();
const newChatLink = {setAttribute: (name, value) => sidebarAttributes.set(name, value)};
const body = new ReadableStream({
  start(controller) {
    const stream = 'data: {"error":{"type":"browser_error","message":"Worker failed"}}\r\n\r\ndata: [DONE]\r\n\r\n';
    controller.enqueue(new TextEncoder().encode(stream));
    controller.close();
  },
});
const context = {
  state: {voiceActive: false, webChatKeyId: 'key-a', webChatScopes: ['chat', 'models'], user: {user_id: 'user-a'}, selectedModel: 'model', models: [{id:'model', capabilities:['text']}], pendingImages: [], pendingImagesConversationId: '', pendingFiles: [], pendingFilesConversationId: ''},
  currentConversation: () => conversation,
  window: {Chat2APIStreamRecoveryV1: {createRequestId: () => 'req_webchat_error'}},
  apiJson: async () => ({user: {user_id: 'user-a'}}),
  fetch: async () => ({ok: true, body}),
  // The test extracts sendMessage independently of the native sidecar module.
  streamNativeContent: () => Promise.resolve(),
  makeRecoveryController: () => null,
  selectedKeyId: () => 'key-a',
  selectedKeyHasScope: () => true,
  uploadPendingImages: async () => {},
  uploadPendingFiles: async () => {},
  renderPendingImages() {},
  renderPendingFiles() {},
  setConnection() {},
  recordClientDiagnostic() {},
  flushClientDiagnostics: async () => {},
  recoverPendingMessage: async () => { polls++; return {status: 'completed'}; },
  id: () => String(conversation.messages.length),
  toast: (message) => notices.push(message),
  $: (name) => name === 'newChatButton' ? newChatLink : node,
  autoTitle() {}, saveHistory() {}, resizeComposer() {}, renderAll() {}, renderMessages() {},
  AbortController, TextDecoder,
};
const readFrame = source.slice(source.indexOf('  class StreamResponseError'), source.indexOf('  function recoveryStatusLabel'));
const pluginStart = source.indexOf('  function pluginSelectionStorageKey(');
const pluginEnd = source.indexOf('  function setPluginSelected(', pluginStart + 1);
const pluginHelpers = source.slice(pluginStart, pluginEnd);
const selection = source.slice(source.indexOf('  function selectAvailableTextModel('),
  source.indexOf('  async function loadModels('));
const send = source.slice(source.indexOf('  async function sendMessage'), source.indexOf('  async function loadWebChatSession'));
const replyStart = source.indexOf('  function replyVariantGroups(');
const replyEnd = source.indexOf('  function retryUserForMessage(', replyStart + 1);
assert.ok(replyStart >= 0 && replyEnd > replyStart);
const replies = source.slice(replyStart, replyEnd);
const sendMessage = vm.runInNewContext(readFrame + pluginHelpers + selection + replies + send + '\nsendMessage', context);
(async () => {
  await sendMessage('question');
  assert.equal(sidebarAttributes.get('aria-disabled'), 'false');
  assert.deepEqual(notices, ['请求未能完成：Worker failed']);
  assert.deepEqual(conversation.messages.map(message => message.role), ['user', 'assistant']);
  assert.match(conversation.messages[1].content, /本次请求暂时未能完成/);
  assert.match(conversation.messages[1].content, /无需切换 API Key 或 Worker/);
  assert.equal(conversation.messages[1].pending, false);
  assert.equal(polls, 0);
  assert.equal(body.locked, false);
})().catch((error) => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run(["node", "-e", harness], cwd=ROOT, check=True, timeout=20)



def make_app(data_dir: Path):
    app = create_app(Settings(CHAT2API_API_KEY="w04-test-key", CHAT2API_DATA_DIR=str(data_dir)))
    install_user_console_v104_patch(app)
    install_web_chat_recovery_api(app)
    install_web_chat_recovery_api(app)
    return app


def register(client: TestClient, email: str) -> str:
    response = client.post(
        "/api/user/register",
        json={"email": email, "password": "secure-password-123"},
    )
    assert response.status_code == 200, response.text
    return response.json()["user"]["user_id"]


def remember(app, request_id: str, user_key: str, **changes):
    app.state.telemetry._remember({
        "request_id": request_id,
        "api_key_id": user_key,
        "status": "running",
        "updated_at": "2026-11-12T08:00:00+00:00",
        **changes,
    })



def test_native_interrupted_preview_client_fallback_is_explicit_and_nonfinal():
    source = (Path(__file__).resolve().parents[1] / "app" / "chat_client_v1.js").read_text("utf-8")
    assert '"/native-content/recovery-preview"' in source
    assert "snapshot.interrupted_preview === true" in source
    assert "state.nativeInterruptedSnapshots.add(accepted)" in source
    # Error, retired terminal stall and cancellation share the same local inert rendering lane.
    # A textless terminal receipt is also inert without a separate verified native snapshot.
    # These preview states must not supply the native interaction callback or playback options.
    assert 'message.requestId && !["error","stalled","cancelled"].includes(message.recoveryStatus) && !unverifiedTextless && !unavailableRecovery && !pendingUnverifiedRecovery' in source
    assert 'const completedWithoutText = !message.pending && message.recoveryStatus === "completed_without_text";' in source
    assert 'const unverifiedTextless = completedWithoutText && nativeSnapshot?.finality !== "verified-final";' in source
    assert 'const unavailableRecovery = !message.pending && ["not_found","request_mismatch","invalid_request"].includes(message.recoveryStatus);' in source
    assert 'const pendingUnverifiedRecovery = message.pending === true && message.provisionalRecoveryText === true' in source
    assert '(["error","stalled","cancelled"].includes(message.recoveryStatus) || unverifiedTextless || unavailableRecovery || pendingUnverifiedRecovery)\n              ? ((!message.pending || pendingUnverifiedRecovery) && nativeSnapshot.finality !== "verified-final"' in source
    assert '{interruptedPreview:true} : null' in source
    assert 'return !message.pending && ["error","stalled"].includes(message.recoveryStatus)' in source
    assert 'assets: [], files: []' in source or 'assets:[],files:[]' in source

def test_completed_recovery_prefers_canonical_text_when_delivery_journal_was_truncated():
    canonical = "authoritative response " * 150_000
    truncated = canonical[:2_000_000]
    row = {"response_text":canonical}
    snapshot = {
        "terminal_status":"completed",
        "delivered_text":truncated,
        "delivered_text_truncated":True,
    }
    assert len(truncated) < len(canonical)
    assert _completed_delivery_text(row,snapshot) == canonical

    complete_snapshot = {
        **snapshot,
        "delivered_text":canonical,
        "delivered_text_truncated":False,
    }
    assert _completed_delivery_text(row,complete_snapshot) == canonical


def test_sse_event_replay_is_owner_scoped_and_honors_last_event_id(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_eventreplay123"
    with TestClient(app) as alice, TestClient(app) as bob:
        alice_id = register(alice, "replay-alice@example.org")
        bob_id = register(bob, "replay-bob@example.org")
        app.state.user_accounts.attach_key(alice_id, "key_replay_alice")
        app.state.user_accounts.attach_key(bob_id, "key_replay_bob")
        remember(
            app, request_id, "key_replay_alice", status="completed",
            response_text="complete", response_text_available=True,
        )
        delivery = asyncio.run(app.state.web_chat_event_journal.append_delivery(
            request_id, "key_replay_alice", "x" * 5000,
        ))
        first_id, second_id = delivery["chunk_event_ids"]
        terminal_id = asyncio.run(app.state.web_chat_event_journal.append_delivery_terminal(
            request_id, "key_replay_alice", delivery["text_chars"],
        ))

        replay = alice.get(
            f"/api/user/chat/requests/{request_id}/events",
            headers={"Last-Event-ID": str(first_id)},
        )
        assert replay.status_code == 200, replay.text
        assert replay.headers["content-type"].startswith("text/event-stream")
        assert replay.headers["cache-control"] == "private, no-store"
        assert f"id: {second_id}\nevent: delivery.delta" in replay.text
        assert f"id: {terminal_id}\nevent: delivery.completed" in replay.text
        assert f"id: {first_id}\nevent: delivery.delta" not in replay.text

        denied = bob.get(f"/api/user/chat/requests/{request_id}/events")
        assert denied.status_code == 404
        assert denied.headers["cache-control"] == "private, no-store"

        invalid_cursor = alice.get(
            f"/api/user/chat/requests/{request_id}/events",
            headers={"Last-Event-ID": "not-a-number"},
        )
        assert invalid_cursor.status_code == 400

        future_cursor = alice.get(
            f"/api/user/chat/requests/{request_id}/events",
            headers={"Last-Event-ID": str(terminal_id + 100000)},
        )
        assert future_cursor.status_code == 200, future_cursor.text
        assert "event: recovery.terminal" in future_cursor.text
        assert '"status":"completed"' in future_cursor.text
        assert '"response_text":"xxxxx' in future_cursor.text
        assert "event: delivery.delta" not in future_cursor.text


def test_running_sse_replay_resumes_durable_worker_deltas_from_cursor(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_running_worker_delta_replay"
    with TestClient(app) as client:
        user_id = register(client, "worker-delta-replay@example.org")
        key_id = "key_worker_delta_replay"
        app.state.user_accounts.attach_key(user_id, key_id)
        remember(
            app, request_id, key_id, status="running",
            web_chat_mode=True, response_text="", response_text_available=False,
        )
        first_id = asyncio.run(app.state.web_chat_event_journal.append_worker_event(
            request_id, key_id,
            {"type": "chat.delta", "worker_event_id": f"{request_id}:1", "delta": "already received "},
        ))
        second_id = asyncio.run(app.state.web_chat_event_journal.append_worker_event(
            request_id, key_id,
            {"type": "chat.delta", "worker_event_id": f"{request_id}:2", "delta": "missing suffix"},
        ))

        received = []
        with client.stream(
            "GET",
            f"/api/user/chat/requests/{request_id}/events",
            headers={"Last-Event-ID": str(first_id)},
        ) as replay:
            assert replay.status_code == 200
            for line in replay.iter_lines():
                received.append(line)
                if line.startswith("data: ") and "missing suffix" in line:
                    break

        body = "\n".join(received)
        assert f"id: {second_id}\nevent: recovery.delta" in body
        assert "already received" not in body
        assert '"partial_text_unverified":true' in body


def test_running_sse_legacy_worker_delta_replays_owner_snapshot_not_unlocated_suffix(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_legacy_worker_delta_replay"
    key_id = "key_legacy_worker_delta"
    with TestClient(app) as client:
        user_id = register(client, "legacy-worker-delta@example.org")
        app.state.user_accounts.attach_key(user_id, key_id)
        remember(app, request_id, key_id, status="running", web_chat_mode=True,
                 response_text="", response_text_available=False)
        journal = app.state.web_chat_event_journal
        ids = [
            asyncio.run(journal.append_worker_event(
                request_id, key_id,
                {"type": "chat.delta", "worker_event_id": f"{request_id}:{index}", "delta": delta},
            ))
            for index, delta in enumerate(["A😀", "B", "C"], 1)
        ]
        # Model actual legacy rows from before the journal persisted offsets.
        # Only the isolated fixture database is changed, never live records.
        with journal._connect() as conn:
            for sequence, data in zip(ids[:2], [{"delta": "A😀"}, {"delta": "B", "offset": False}]):
                conn.execute(
                    "UPDATE web_chat_events SET payload=? WHERE request_id=? AND sequence=?",
                    (json.dumps(data, ensure_ascii=False), request_id, sequence),
                )
        with client.stream("GET", f"/api/user/chat/requests/{request_id}/events",
                           headers={"Last-Event-ID": "0"}) as replay:
            assert replay.status_code == 200
            received = []
            for line in replay.iter_lines():
                received.append(line)
                if line.startswith("data: ") and '"offset":4' in line:
                    break
        body = "\n".join(received)
        assert f"id: {ids[0]}\nevent: recovery.partial.snapshot" in body
        assert '"partial_text":"A😀BC"' in body
        assert '"partial_text_unverified":true' in body
        assert f"id: {ids[1]}\nevent: cursor" in body
        assert f"id: {ids[2]}\nevent: recovery.delta" in body
        assert '"offset":4' in body
        assert '"status":"completed"' not in body


def test_replay_cursor_gap_restores_latest_unverified_worker_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(event_journal_module, "_MAX_EVENTS_PER_REQUEST", 1)
    app = make_app(tmp_path)
    request_id = "req_replay_cursor_gap_123"
    with TestClient(app) as client:
        user_id = register(client, "cursor-gap@example.org")
        key_id = "key_cursor_gap"
        app.state.user_accounts.attach_key(user_id, key_id)
        remember(
            app, request_id, key_id, status="running",
            web_chat_mode=True, response_text="", response_text_available=False,
        )
        first_id = asyncio.run(app.state.web_chat_event_journal.append_worker_event(
            request_id, key_id,
            {"type": "chat.delta", "worker_event_id": f"{request_id}:1", "delta": "first "},
        ))
        second_id = asyncio.run(app.state.web_chat_event_journal.append_worker_event(
            request_id, key_id,
            {"type": "chat.delta", "worker_event_id": f"{request_id}:2", "delta": "latest"},
        ))
        page = asyncio.run(app.state.web_chat_event_journal.events_after(
            request_id, key_id, 0, limit=8,
        ))
        assert page["first_event_id"] == second_id
        assert page["last_event_id"] == second_id

        replay = client.get(
            f"/api/user/chat/requests/{request_id}/events",
            headers={"Last-Event-ID": "0"},
        )
        assert replay.status_code == 200, replay.text
        assert "event: replay.reset" in replay.text
        assert '"status":"running"' in replay.text
        assert '"partial_text":"first latest"' in replay.text
        assert '"partial_text_unverified":true' in replay.text
        assert f"id: {second_id}\nevent: recovery.delta" in replay.text


def test_completed_sse_replay_repairs_missing_delivery_terminal_after_crash(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_completed_delivery_terminal_repair"
    final_text = "A fully persisted answer whose terminal marker was interrupted."
    with TestClient(app) as client:
        user_id = register(client, "delivery-terminal-repair@example.org")
        app.state.user_accounts.attach_key(user_id, "key_delivery_terminal_repair")
        remember(
            app, request_id, "key_delivery_terminal_repair",
            status="completed", web_chat_mode=True,
            response_text=final_text, response_text_available=True,
        )
        asyncio.run(app.state.web_chat_event_journal.append_delivery(
            request_id, "key_delivery_terminal_repair", final_text,
        ))
        before = asyncio.run(app.state.web_chat_event_journal.snapshot(
            request_id, "key_delivery_terminal_repair",
        ))
        assert before["terminal_status"] == ""

        replay = client.get(f"/api/user/chat/requests/{request_id}/events")
        assert replay.status_code == 200, replay.text
        assert "event: recovery.terminal" in replay.text
        assert final_text in replay.text

        after = asyncio.run(app.state.web_chat_event_journal.snapshot(
            request_id, "key_delivery_terminal_repair",
        ))
        assert after["terminal_status"] == "completed"
        assert after["delivered_text"] == final_text


def test_recovering_sse_replay_surfaces_unverified_worker_progress_before_terminal(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_recoveryprogress123"
    with TestClient(app) as client:
        user_id = register(client, "recovery-progress@example.org")
        app.state.user_accounts.attach_key(user_id, "key_recovery_progress")
        remember(
            app, request_id, "key_recovery_progress",
            status="recovering", web_chat_mode=True,
            response_text="", response_text_available=False,
        )
        asyncio.run(app.state.web_chat_event_journal.append_worker_event(
            request_id, "key_recovery_progress",
            {"type": "chat.delta", "delta": "provisional worker answer"},
        ))
        asyncio.run(app.state.web_chat_event_journal.append_terminal(
            request_id, "key_recovery_progress", "stalled", "worker lease expired",
        ))
        replay = client.get(f"/api/user/chat/requests/{request_id}/events")
        assert replay.status_code == 200
        assert "event: recovery.partial.snapshot" in replay.text
        assert '"partial_text":"provisional worker answer"' in replay.text
        assert '"partial_text_unverified":true' in replay.text
        assert "event: delivery.stalled" in replay.text


def test_completed_snapshot_is_returned_only_to_key_owner_and_never_cached(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_12345678"
    with TestClient(app) as alice, TestClient(app) as bob:
        alice_id = register(alice, "alice@example.org")
        bob_id = register(bob, "bob@example.org")
        app.state.user_accounts.attach_key(alice_id, "key_alice")
        app.state.user_accounts.attach_key(bob_id, "key_bob")
        remember(
            app, request_id, "key_alice", status="completed",
            response_text="Final assistant answer",
            response_text_available=True,
        )

        response = alice.get(f"/api/user/chat/requests/{request_id}/recovery")
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "completed"
        assert response.json()["terminal"] is True
        assert response.json()["response_text"] == "Final assistant answer"
        assert response.headers["cache-control"] == "private, no-store"
        assert "cookie" in {value.strip().lower() for value in response.headers["vary"].split(",")}

        denied = bob.get(f"/api/user/chat/requests/{request_id}/recovery")
        assert denied.status_code == 404
        assert denied.headers["cache-control"] == "private, no-store"
        assert "cookie" in {value.strip().lower() for value in denied.headers["vary"].split(",")}



def test_cancel_signal_is_owner_scoped_idempotent_and_not_a_terminal_owner(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_cancel123"
    sent = []

    async def fake_send(client_id, payload):
        sent.append((client_id, dict(payload)))

    with TestClient(app) as alice, TestClient(app) as bob:
        alice_id = register(alice, "cancel-alice@example.org")
        bob_id = register(bob, "cancel-bob@example.org")
        app.state.user_accounts.attach_key(alice_id, "key_cancel_alice")
        app.state.user_accounts.attach_key(bob_id, "key_cancel_bob")
        remember(app, request_id, "key_cancel_alice")
        state = SimpleNamespace(
            client_id="ext_worker123",
            terminal_event_type=None,
            diagnostics={},
        )
        app.state.broker.requests[request_id] = state
        app.state.registry.send = fake_send
        path = f"/api/user/chat/requests/{request_id}/cancel"

        missing_origin = alice.post(path)
        assert missing_origin.status_code == 403
        assert missing_origin.headers["cache-control"] == "private, no-store"

        denied = bob.post(path, headers={"Origin": "http://testserver"})
        assert denied.status_code == 404
        assert denied.headers["cache-control"] == "private, no-store"
        assert sent == []

        cancelled = alice.post(path, headers={"Origin": "http://testserver"})
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["cancel_requested"] is True
        assert cancelled.json()["terminal"] is False
        assert cancelled.json()["active"] is True
        assert cancelled.headers["cache-control"] == "private, no-store"
        assert "cookie" in {value.strip().lower() for value in cancelled.headers["vary"].split(",")}
        assert sent == [("ext_worker123", {"type": "chat.cancel", "request_id": request_id})]
        assert state.terminal_event_type is None

        repeated = alice.post(path, headers={"Origin": "http://testserver"})
        assert repeated.status_code == 200
        assert repeated.json()["already_requested"] is True
        assert len(sent) == 1
        assert state.terminal_event_type is None


def test_terminal_request_cancel_is_idempotent_and_never_signals_worker(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_done1234"
    with TestClient(app) as client:
        user_id = register(client, "cancel-terminal@example.org")
        app.state.user_accounts.attach_key(user_id, "key_cancel_terminal")
        remember(
            app, request_id, "key_cancel_terminal", status="completed",
            response_text="final", response_text_available=True,
        )
        sent = []

        async def fake_send(client_id, payload):
            sent.append((client_id, payload))

        app.state.registry.send = fake_send
        response = client.post(
            f"/api/user/chat/requests/{request_id}/cancel",
            headers={"Origin": "http://testserver"},
        )
        assert response.status_code == 200
        assert response.json()["terminal"] is True
        assert response.json()["cancel_requested"] is False
        assert sent == []


def test_queued_cancel_signals_admission_and_waits_for_terminal_projection(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_queuedcancel1"
    with TestClient(app) as client:
        user_id = register(client, "cancel-queued@example.org")
        app.state.user_accounts.attach_key(user_id, "key_cancel_queued")
        remember(app, request_id, "key_cancel_queued", status="queued")
        signal = WebChatCancellationSignal()
        signal.finalized.set()
        app.state.web_chat_cancel_events[request_id] = signal

        response = client.post(
            f"/api/user/chat/requests/{request_id}/cancel",
            headers={"Origin": "http://testserver"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["queued"] is True
        assert response.json()["cancel_requested"] is True
        assert response.json()["terminal"] is False
        assert signal.requested.is_set()
        assert app.state.broker.requests.get(request_id) is None

        repeated = client.post(
            f"/api/user/chat/requests/{request_id}/cancel",
            headers={"Origin": "http://testserver"},
        )
        assert repeated.status_code == 200
        assert repeated.json()["already_requested"] is True
        assert signal.requested.is_set()


def test_worker_admission_wait_is_interruptible_without_redispatch() -> None:
    async def scenario() -> None:
        signal = WebChatCancellationSignal()
        started = asyncio.Event()

        async def wait_for_worker() -> str:
            started.set()
            await asyncio.Event().wait()
            return "worker-never-selected"

        task = asyncio.create_task(await_worker_admission_or_cancel(wait_for_worker, signal))
        await started.wait()
        signal.requested.set()
        try:
            await task
        except WebChatAdmissionCancelled:
            pass
        else:
            raise AssertionError("queued cancellation must interrupt Worker admission")

        async def ready_worker() -> str:
            return "worker-a"

        result = await await_worker_admission_or_cancel(ready_worker, WebChatCancellationSignal())
        assert result == "worker-a"

    asyncio.run(scenario())


def test_cancel_delivery_failure_does_not_leave_false_idempotency_marker(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_cancelfail"
    with TestClient(app) as client:
        user_id = register(client, "cancel-failure@example.org")
        app.state.user_accounts.attach_key(user_id, "key_cancel_failure")
        remember(app, request_id, "key_cancel_failure")
        state = SimpleNamespace(
            client_id="ext_worker123",
            terminal_event_type=None,
            diagnostics={},
        )
        app.state.broker.requests[request_id] = state

        async def fail_send(client_id, payload):
            raise RuntimeError("worker offline")

        app.state.registry.send = fail_send
        response = client.post(
            f"/api/user/chat/requests/{request_id}/cancel",
            headers={"Origin": "http://testserver"},
        )
        assert response.status_code == 409
        assert response.headers["cache-control"] == "private, no-store"
        assert "web_chat_cancel_requested" not in state.diagnostics

def test_running_request_is_pollable_but_stale_running_state_is_not_replayed(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_abcdefgh"
    with TestClient(app) as client:
        user_id = register(client, "running@example.org")
        app.state.user_accounts.attach_key(user_id, "key_running")
        remember(app, request_id, "key_running")
        app.state.broker.requests[request_id] = SimpleNamespace(terminal_event_type=None)
        active = client.get(f"/api/user/chat/requests/{request_id}/recovery")
        assert active.status_code == 200
        assert active.json()["recoverable"] is True
        assert active.json()["active"] is True
        assert active.json()["phase"] == "generating"
        assert active.json()["response_text"] == ""
        assert active.json()["response_text_available"] is False
        del app.state.broker.requests[request_id]

        stale = client.get(f"/api/user/chat/requests/{request_id}/recovery")
        assert stale.status_code == 200
        assert stale.json()["status"] == "unknown"
        assert stale.json()["recoverable"] is False
        assert stale.json()["response_text"] == ""


def test_recovering_mode1_request_waits_for_worker_terminal_outbox_without_redispatch(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_recovering123"
    with TestClient(app) as client:
        user_id = register(client, "recovering@example.org")
        app.state.user_accounts.attach_key(user_id, "key_recovering")
        remember(
            app, request_id, "key_recovering",
            status="recovering", web_chat_mode=True,
            client_id="ext_worker123",
            response_text="", response_text_available=False,
            response_text_provisional="",
            diagnostics={"web_chat_request_recovery":"awaiting-worker-terminal-replay"},
        )
        # Simulate Worker deltas durably journaled before the Broker process
        # restarted, while Telemetry never received its provisional snapshot.
        app.state.web_chat_event_journal._append_records(
            request_id, "key_recovering",
            [("worker.delta", {"delta": "journal partial"})],
        )
        response = client.get(f"/api/user/chat/requests/{request_id}/recovery")
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "recovering"
        assert payload["terminal"] is False
        assert payload["recoverable"] is True
        assert payload["active"] is True
        assert payload["phase"] == "reconnecting"
        assert payload["partial_text"] == "journal partial"
        assert payload["partial_text_available"] is True
        assert payload["partial_text_unverified"] is True
        assert payload["response_text"] == ""
        assert payload["response_text_available"] is False


def test_queued_admission_and_failed_partial_text_are_not_misreported(tmp_path):
    app = make_app(tmp_path)
    queued_id, failed_id = "req_queued123", "req_failed123"
    with TestClient(app) as client:
        user_id = register(client, "states@example.org")
        app.state.user_accounts.attach_key(user_id, "key_states")
        remember(app, queued_id, "key_states", status="queued")
        queued = client.get(f"/api/user/chat/requests/{queued_id}/recovery").json()
        assert queued["recoverable"] is True and queued["phase"] == "admission"
        assert queued["response_text"] == ""
        assert queued["response_text_available"] is False

        remember(
            app, failed_id, "key_states", status="stalled",
            response_text="",
            response_text_available=False,
            response_text_provisional="unverified partial output",
        )
        failed = client.get(f"/api/user/chat/requests/{failed_id}/recovery").json()
        assert failed["terminal"] is True
        assert failed["status"] == "stalled"
        assert failed["response_text"] == ""
        assert failed["response_text_available"] is False
        assert failed["partial_text"] == "unverified partial output"
        assert failed["partial_text_available"] is True



def test_recovery_reads_owner_bound_archive_after_telemetry_eviction(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_oldrecord1"
    with TestClient(app) as client:
        user_id = register(client, "retention@example.org")
        app.state.user_accounts.attach_key(user_id, "key_retention")
        store = app.state.telemetry

        async def persist_and_evict():
            await store.upsert({
                "request_id": request_id, "api_key_id": "key_retention",
                "status": "completed", "response_text": "old final answer",
                "response_text_available": True,
            })
            for index in range(store.items.maxlen):
                await store.upsert({
                    "request_id": f"req_new{index:08d}", "api_key_id": "key_retention",
                    "status": "completed",
                })

        asyncio.run(persist_and_evict())
        assert store.get(request_id) is None
        response = client.get(f"/api/user/chat/requests/{request_id}/recovery")
        assert response.status_code == 200
        assert response.json()["response_text"] == "old final answer"
        assert response.json()["finished_at"]
        assert response.json()["started_at"]

        client.cookies.clear()
        other_user_id = register(client, "other-retention@example.org")
        app.state.user_accounts.attach_key(other_user_id, "key_other")
        denied = client.get(f"/api/user/chat/requests/{request_id}/recovery")
        assert denied.status_code == 404
        assert "old final answer" not in denied.text

def test_unknown_and_malformed_ids_are_not_disclosed(tmp_path):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        register(client, "unknown@example.org")
        unknown = client.get("/api/user/chat/requests/req_12345678/recovery")
        malformed = client.get("/api/user/chat/requests/not-a-request/recovery")
        assert unknown.status_code == 404
        assert malformed.status_code == 404
        assert unknown.headers["cache-control"] == "private, no-store"
        assert malformed.headers["cache-control"] == "private, no-store"
    with TestClient(app) as anonymous:
        unauthorized = anonymous.get("/api/user/chat/requests/req_12345678/recovery")
        assert unauthorized.status_code == 401
        assert unauthorized.headers["cache-control"] == "private, no-store"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the recovery state-machine harness")
def test_client_polls_same_request_with_get_and_never_redispatches():
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
const window = {};
const calls = [];
const updates = [];
const replies = [
  {status:200, ok:true, json:async()=>({
    request_id:"req_12345678", status:"running", terminal:false,
    recoverable:true, active:true, phase:"reconnecting", retry_after_ms:250,
    partial_text_available:true, partial_text_unverified:true,
    partial_text:"durable partial"
  })},
  {status:200, ok:true, json:async()=>({
    request_id:"req_12345678", status:"completed", terminal:true,
    recoverable:false, active:false, response_text_available:true,
    response_text:"final answer",
    references:[{id:"turn0search0",url:"https://docs.example.org/",title:"Documentation",snippet:""}]
  })}
];
const fetcher = async (url, options) => {
  calls.push({url, method:options.method, credentials:options.credentials});
  return replies.shift();
};
vm.runInNewContext(src, {
  window, AbortController, Date, Promise, Math,
  setTimeout, clearTimeout
});
const api = window.Chat2APIStreamRecoveryV1;
assert(api && api.isRequestId("req_12345678"));
assert(!api.isRequestId("bad"));
assert(/^req_[A-Za-z0-9_-]{8,120}$/.test(api.createRequestId({randomUUID:()=>"12345678-1234-1234-1234-123456789012"})));
(async()=>{
  const result = await api.create({
    fetcher, onUpdate:value=>updates.push(value), pollIntervalMs:250
  }).resume({request_id:"req_12345678", assistant_message_id:"message_123456"});
  assert.strictEqual(result.status, "completed");
  assert.strictEqual(result.response_text, "final answer");
  assert.strictEqual(result.references[0].id, "turn0search0");
  assert(updates.some(value=>value.status==="completed" && value.references?.[0]?.id==="turn0search0"));
  assert.strictEqual(calls.length, 2);
  assert(calls.every(call=>call.method==="GET"));
  assert(calls.every(call=>call.credentials==="same-origin"));
  assert(calls.every(call=>call.url==="/api/user/chat/requests/req_12345678/recovery"));
  assert(updates.some(value=>value.status==="running" && value.partial_text==="durable partial" && value.partial_text_unverified===true));
  assert(updates.some(value=>value.status==="completed"));
  const replayWindow = {};
  vm.runInNewContext(src, {
    window:replayWindow, AbortController, Date, Promise, Math, TextDecoder,
    setTimeout:()=>1, clearTimeout:()=>{},
  });
  const replayApi = replayWindow.Chat2APIStreamRecoveryV1;
  const replayCalls = [], replayEvents = [];
  const replayFrames = [
    "id: 7\nevent: cursor\ndata: {}\n\n",
    "id: 8\nevent: delivery.delta\ndata: {\"delta\":\"replayed answer\"}\n\n",
    "id: 9\nevent: recovery.terminal\ndata: {\"status\":\"completed\",\"terminal\":true,\"response_text\":\"replayed answer\",\"references\":[{\"id\":\"turn0search0\",\"url\":\"https://docs.example.org/\",\"title\":\"Documentation\",\"snippet\":\"\"}]}\n\n",
  ].join("");
  const replayBytes = new TextEncoder().encode(replayFrames);
  let replayRead = false;
  const replayController = replayApi.create({
    fetcher:async(url, options)=>{
      replayCalls.push({url,method:options.method,headers:options.headers});
      return {
        status:200,ok:true,
        body:{getReader:()=>({
          read:async()=> replayRead ? {done:true} : (replayRead=true,{done:false,value:replayBytes}),
          cancel:async()=>{},releaseLock(){},
        })},
      };
    },
    onEvent:value=>replayEvents.push(value),
  });
  const replayResult = await replayController.replay({
    request_id:"req_12345678",assistant_message_id:"message_123456"
  }, 6);
  assert.strictEqual(replayResult.status,"completed");
  assert.strictEqual(replayResult.terminal,true);
  assert.strictEqual(replayResult.references[0].id,"turn0search0");
  assert.strictEqual(replayEvents.length,3);
  assert.strictEqual(replayEvents[1].id,8);
  assert.strictEqual(replayEvents[1].data.delta,"replayed answer");
  assert.strictEqual(replayCalls.length,1);
  assert.strictEqual(replayCalls[0].method,"GET");
  assert.strictEqual(replayCalls[0].url,
    "/api/user/chat/requests/req_12345678/events?after=6");
  assert.strictEqual(replayCalls[0].headers["Last-Event-ID"],"6");

  const inconsistent = await api.create({
    fetcher:async()=>({status:200,ok:true,json:async()=>({
      request_id:"req_12345678", status:"completed", terminal:false,
      recoverable:false, active:false, response_text_available:true,
      response_text:"must not be accepted"
    })})
  }).resume({request_id:"req_12345678", assistant_message_id:"message_123456"});
  assert.strictEqual(inconsistent.status, "invalid_response");

  const cancelCalls = [];
  const cancelController = api.create({
    fetcher:async(url, options)=>{
      cancelCalls.push({url,method:options.method,credentials:options.credentials});
      return {status:200,ok:true,json:async()=>({
        request_id:"req_12345678", status:"cancellation_requested",
        terminal:false, active:true, cancel_requested:true, queued:true
      })};
    }
  });
  const cancelResult = await cancelController.cancel({
    request_id:"req_12345678", assistant_message_id:"message_123456"
  });
  assert.strictEqual(cancelResult.status, "cancellation_requested");
  assert.strictEqual(cancelResult.cancel_requested, true);
  assert.strictEqual(cancelResult.queued, true);
  assert.strictEqual(cancelCalls.length, 1);
  assert.strictEqual(cancelCalls[0].method, "POST");
  assert.strictEqual(cancelCalls[0].credentials, "same-origin");
  assert.strictEqual(cancelCalls[0].url, "/api/user/chat/requests/req_12345678/cancel");
  assert(!cancelCalls.some(call=>call.url.includes("/v1/chat/completions")));

  const unavailable = await api.create({
    fetcher:async()=>({status:409,ok:false})
  }).cancel({request_id:"req_12345678",assistant_message_id:"message_123456"});
  assert.strictEqual(unavailable.status, "cancel_unavailable");

  const finalizing = await api.create({
    fetcher:async()=>({status:200,ok:true,json:async()=>({
      request_id:"req_12345678", status:"finalizing",
      terminal:false, active:true, cancel_requested:false,
      already_terminal:true
    })})
  }).cancel({request_id:"req_12345678",assistant_message_id:"message_123456"});
  assert.strictEqual(finalizing.status, "finalizing");
  assert.strictEqual(finalizing.terminal, false);
  // Native fetch aborts both the response headers and body when its signal fires.
  const stall = signal => new Promise((resolve,reject)=>{
    const aborted = () => reject(Object.assign(new Error("aborted"), {name:"AbortError"}));
    if (signal.aborted) aborted();
    else signal.addEventListener("abort",aborted,{once:true});
  });
  const record = {request_id:"req_12345678", assistant_message_id:"message_123456"};
  const blockedHeaders = api.create({
    maxDurationMs:1000,fetcher:(_url,options)=>stall(options.signal)
  });
  const timedOut = await blockedHeaders.resume(record);
  assert.strictEqual(timedOut.status,"recovery_timeout");
  assert.strictEqual(timedOut.terminal,false);
  // Verify the controller slot is released, not permanently stuck.
  assert.strictEqual((await blockedHeaders.resume(record)).status,"recovery_timeout");

  const blockedBody = api.create({
    maxDurationMs:1000,
    fetcher:async(_url,options)=>({status:200,ok:true,json:()=>stall(options.signal)})
  });
  assert.strictEqual((await blockedBody.resume(record)).status,"recovery_timeout");
  const stopped = blockedBody.resume(record);
  blockedBody.stop();
  assert.strictEqual((await stopped).status,"polling_stopped");

  const blockedCancel = api.create({
    cancelTimeoutMs:1000,
    fetcher:async(_url,options)=>({status:200,ok:true,json:()=>stall(options.signal)})
  });
  const cancelTimeout = await blockedCancel.cancel(record);
  assert.strictEqual(cancelTimeout.status,"cancel_unavailable");
  assert.strictEqual(cancelTimeout.terminal,false);
  assert.strictEqual(cancelTimeout.cancel_requested,false);
  console.log("recovery-harness-passed");
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    result = subprocess.run(
        ["node", "-e", harness, str(RECOVERY_JS)],
        check=False, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "recovery-harness-passed" in result.stdout


def test_long_lived_replay_revalidates_user_session_and_key_ownership(monkeypatch, tmp_path):
    app = make_app(tmp_path)
    request_id = "req_reauthreplay123"
    with TestClient(app) as client:
        user_id = register(client, "replay-reauth@example.org")
        app.state.user_accounts.attach_key(user_id, "key_replay_reauth")
        remember(app, request_id, "key_replay_reauth", web_chat_mode=True)
        app.state.broker.requests[request_id] = SimpleNamespace(terminal_event_type=None)
        cookie = client.cookies.get(USER_SESSION_COOKIE)
        original_user = app.state.user_accounts.authenticate(cookie)
        calls = []

        def revoke_after_initial_auth(value):
            calls.append(value)
            return original_user if len(calls) == 1 else None

        monkeypatch.setattr(app.state.user_accounts, "authenticate", revoke_after_initial_auth)

        class RequestStub:
            def __init__(self, application, session_cookie):
                self.app = application
                self.cookies = {USER_SESSION_COOKIE: session_cookie}

            async def is_disconnected(self):
                return False

        route = next(
            item for item in app.routes
            if getattr(item, "path", "") == "/api/user/chat/requests/{request_id}/events"
        )
        response = asyncio.run(route.endpoint(
            request_id, RequestStub(app, cookie), Response(), after=0, last_event_id=None,
        ))

        async def no_wait(_seconds):
            return None

        monkeypatch.setattr("app.web_chat_recovery_api.asyncio.sleep", no_wait)

        async def consume():
            async for _ in response.body_iterator:
                pass

        asyncio.run(asyncio.wait_for(consume(), timeout=2))
        assert len(calls) >= 2



def test_recovery_prefers_longest_unverified_partial_across_worker_and_delivery_journals(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_longpartial123"
    with TestClient(app) as client:
        user_id = register(client, "long-partial@example.org")
        app.state.user_accounts.attach_key(user_id, "key_long_partial")
        remember(
            app, request_id, "key_long_partial",
            status="recovering", web_chat_mode=True,
            response_text_provisional="short provisional",
        )
        asyncio.run(app.state.web_chat_event_journal.append_delivery(
            request_id, "key_long_partial", "short delivered",
        ))
        asyncio.run(app.state.web_chat_event_journal.append_worker_event(
            request_id, "key_long_partial",
            {"type": "chat.delta", "delta": "worker partial response is longer"},
        ))

        recovery = client.get(
            f"/api/user/chat/requests/{request_id}/recovery"
        )
        assert recovery.status_code == 200
        assert recovery.json()["partial_text"] == "worker partial response is longer"
        assert recovery.json()["partial_text_unverified"] is True

        asyncio.run(app.state.web_chat_event_journal.append_terminal(
            request_id, "key_long_partial", "stalled", "worker lease expired",
        ))
        replay = client.get(f"/api/user/chat/requests/{request_id}/events")
        assert replay.status_code == 200
        assert '"partial_text":"worker partial response is longer"' in replay.text
        assert "event: recovery.partial.snapshot" in replay.text
        assert "event: delivery.stalled" in replay.text



@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the Web Chat renderer harness")
def test_recovery_partial_snapshot_never_regresses_displayed_client_text():
    harness = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/chat_client_v1.js', 'utf8');
const start = source.indexOf('  function appendDelta(');
const end = source.indexOf('  function recoveryStatusLabel(', start);
const helperStart = source.indexOf('  function limitAssistantText(');
const helperEnd = source.indexOf('  function normalizeMessageContent(', helperStart);
assert.ok(start >= 0 && end > start && helperStart >= 0 && helperEnd > helperStart);
const context = vm.createContext({
  MAX_ASSISTANT_MESSAGE_CHARS: 32000,
  ASSISTANT_TRUNCATION_NOTICE: '\n\n[回答超过 Web Chat 的 32,000 字符上限，后续内容未保存]',
});
const api = vm.runInContext(
  source.slice(helperStart, helperEnd) + source.slice(start, end) + '\n({consumeSseFrame})',
  context,
);
""";
    result = subprocess.run(
        ["node", "-e", harness], cwd=ROOT,
        check=False, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_recovering_sse_replays_citations_from_canonical_worker_terminal(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_terminalcitation123"
    with TestClient(app) as client:
        user_id = register(client, "terminal-citation@example.org")
        app.state.user_accounts.attach_key(user_id, "key_terminal_citation")
        remember(
            app, request_id, "key_terminal_citation",
            status="recovering", web_chat_mode=True,
            response_text="", response_text_available=False,
        )
        asyncio.run(app.state.web_chat_event_journal.append_worker_event(
            request_id, "key_terminal_citation",
            {
                "type": "chat.completed",
                "message_id": "assistant-final",
                "text": "The API is documented here.",
                "metadata": {
                    "annotations": [{
                        "type": "url_citation",
                        "start_index": 0,
                        "end_index": 26,
                        "url_citation": {
                            "url": "https://docs.example.org/api",
                            "title": "API reference",
                            "ref_id": "turn0search0",
                        },
                    }],
                },
            },
        ))
        asyncio.run(app.state.web_chat_event_journal.append_terminal(
            request_id, "key_terminal_citation", "stalled", "worker lease expired",
        ))
        replay = client.get(f"/api/user/chat/requests/{request_id}/events")
        assert replay.status_code == 200, replay.text
        assert "event: recovery.partial.snapshot" in replay.text
        assert '"id":"turn0search0"' in replay.text
        assert '"message_id":"assistant-final"' in replay.text
        assert "event: chat.references" not in replay.text
        assert "event: delivery.stalled" in replay.text


def test_completed_sse_replay_surfaces_terminal_citations_without_recovery_snapshot(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_completedcitation123"
    with TestClient(app) as client:
        user_id = register(client, "completed-citation@example.org")
        app.state.user_accounts.attach_key(user_id, "key_completed_citation")
        remember(
            app, request_id, "key_completed_citation",
            status="completed", web_chat_mode=True,
            response_text="The API is documented here.", response_text_available=True,
        )
        asyncio.run(app.state.web_chat_event_journal.append_worker_event(
            request_id, "key_completed_citation",
            {
                "type": "chat.completed",
                "message_id": "assistant-final",
                "text": "The API is documented here.",
                "metadata": {
                    "annotations": [{
                        "type": "url_citation",
                        "start_index": 0,
                        "end_index": 26,
                        "url_citation": {
                            "url": "https://docs.example.org/api",
                            "title": "API reference",
                            "ref_id": "turn0search0",
                        },
                    }],
                },
            },
        ))
        delivery = asyncio.run(app.state.web_chat_event_journal.append_delivery(
            request_id, "key_completed_citation", "The API is documented here.",
        ))
        asyncio.run(app.state.web_chat_event_journal.append_delivery_terminal(
            request_id, "key_completed_citation", delivery["text_chars"],
        ))
        replay = client.get(f"/api/user/chat/requests/{request_id}/events")
        assert replay.status_code == 200, replay.text
        assert "event: chat.references" in replay.text
        assert '"id":"turn0search0"' in replay.text
        assert "event: delivery.completed" in replay.text
        assert "event: recovery.partial.snapshot" not in replay.text


def test_completed_recovery_prefers_exact_delivery_projection_and_references(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_citation_delivery123"
    raw_text = "Read the docs"
    marker = "\uE200cite\uE202turn0search0\uE201"
    delivered_text = raw_text + marker
    metadata = {
        "annotations": [{
            "type": "url_citation",
            "start_index": 0,
            "end_index": len(raw_text),
            "url_citation": {
                "url": "https://docs.example.org/",
                "title": "Documentation",
                "ref_id": "turn0search0",
            },
        }],
    }
    expected_references = [{
        "url": "https://docs.example.org/",
        "title": "Documentation",
        "snippet": "",
        "id": "turn0search0",
        "start_index": 0,
        "end_index": len(raw_text),
    }]

    with TestClient(app) as client:
        user_id = register(client, "citation-delivery@example.org")
        app.state.user_accounts.attach_key(user_id, "key_citation_delivery")
        remember(
            app, request_id, "key_citation_delivery",
            status="completed",
            response_text=raw_text,
            response_text_available=True,
        )
        asyncio.run(app.state.web_chat_event_journal.append_worker_event(
            request_id, "key_citation_delivery",
            {"type": "chat.references", "metadata": metadata},
        ))
        asyncio.run(app.state.web_chat_event_journal.append_worker_event(
            request_id, "key_citation_delivery",
            {
                "type": "chat.completed",
                "text": raw_text,
                "metadata": metadata,
            },
        ))
        asyncio.run(app.state.web_chat_event_journal.append_delivery(
            request_id, "key_citation_delivery", delivered_text,
        ))
        asyncio.run(app.state.web_chat_event_journal.append_delivery_terminal(
            request_id, "key_citation_delivery", len(delivered_text),
        ))

        recovery = client.get(f"/api/user/chat/requests/{request_id}/recovery")
        assert recovery.status_code == 200
        assert recovery.json()["response_text"] == delivered_text
        assert recovery.json()["references"] == expected_references

        snapshot = asyncio.run(app.state.web_chat_event_journal.snapshot(
            request_id, "key_citation_delivery",
        ))
        assert snapshot["references"] == expected_references

        # Simulate journal compaction removing the early references event.
        # The canonical worker terminal and durable snapshot must still carry
        # enough information to render the citation after replay.reset.
        with app.state.web_chat_event_journal._connect() as connection:
            connection.execute(
                "DELETE FROM web_chat_events WHERE request_id=? AND sequence=1",
                (request_id,),
            )
        reset = client.get(f"/api/user/chat/requests/{request_id}/events?after=0")
        assert reset.status_code == 200
        assert "event: replay.reset" in reset.text
        assert delivered_text in reset.text
        assert '"id":"turn0search0"' in reset.text

        replay = client.get(
            f"/api/user/chat/requests/{request_id}/events?after={snapshot['last_event_id']}"
        )
        assert replay.status_code == 200
        assert "event: recovery.terminal" in replay.text
        assert delivered_text in replay.text
        assert '"id":"turn0search0"' in replay.text


def test_broker_state_lost_recovery_does_not_emit_terminal_before_telemetry_persists(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_stalledpersist123"
    with TestClient(app) as client:
        user_id = register(client, "stalled-persist@example.org")
        app.state.user_accounts.attach_key(user_id, "key_stalled_persist")
        remember(
            app, request_id, "key_stalled_persist",
            status="running", web_chat_mode=True,
            response_text="", response_text_available=False,
            response_text_provisional="unverified worker progress",
        )

        original_upsert = app.state.telemetry.upsert
        failed_writes = {"remaining": 2}

        async def fail_stalled_writes(record, **kwargs):
            if record.get("status") == "stalled" and failed_writes["remaining"]:
                failed_writes["remaining"] -= 1
                raise OSError("simulated telemetry disk failure")
            return await original_upsert(record, **kwargs)

        app.state.telemetry.upsert = fail_stalled_writes

        first = client.get(f"/api/user/chat/requests/{request_id}/events")
        assert first.status_code == 200, first.text
        assert "event: recovery.pending" in first.text
        assert "event: recovery.stalled" not in first.text
        assert app.state.telemetry.get(request_id)["status"] == "running"
        first_snapshot = asyncio.run(app.state.web_chat_event_journal.snapshot(
            request_id, "key_stalled_persist",
        ))
        assert first_snapshot["terminal_status"] == "stalled"

        # The client's polling fallback must remain recoverable while the
        # telemetry projection is unavailable, then settle on a later retry.
        pending = client.get(f"/api/user/chat/requests/{request_id}/recovery")
        assert pending.status_code == 200, pending.text
        assert pending.json()["status"] == "recovering"
        assert pending.json()["terminal"] is False
        assert pending.json()["recoverable"] is True

        recovered = client.get(f"/api/user/chat/requests/{request_id}/recovery")
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["status"] == "stalled"
        assert recovered.json()["terminal"] is True
        assert app.state.telemetry.get(request_id)["status"] == "stalled"
        second_snapshot = asyncio.run(app.state.web_chat_event_journal.snapshot(
            request_id, "key_stalled_persist",
        ))
        assert second_snapshot["terminal_status"] == "stalled"

        replay = client.get(f"/api/user/chat/requests/{request_id}/events")
        assert replay.status_code == 200, replay.text
        assert "event: delivery.stalled" in replay.text


def test_recovery_preserves_long_owner_bound_journal_without_false_completion(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_long_checkpoint_1210"
    partial = "未完成正文🙂" * 15_000
    with TestClient(app) as client, TestClient(app) as other:
        user_id = register(client, "long-checkpoint@example.org")
        app.state.user_accounts.attach_key(user_id, "key_long_checkpoint")
        remember(
            app, request_id, "key_long_checkpoint",
            status="recovering", web_chat_mode=True,
            response_text_provisional=partial[:1200],
        )
        for offset in range(0, len(partial), 12_000):
            asyncio.run(app.state.web_chat_event_journal.append_worker_event(
                request_id, "key_long_checkpoint",
                {"type": "chat.delta", "delta": partial[offset:offset + 12_000]},
            ))
        path = f"/api/user/chat/requests/{request_id}"
        response = client.get(path + "/recovery")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "recovering" and data["terminal"] is False
        assert data["partial_text"] == partial
        assert data["partial_text_unverified"] is True
        assert data["response_text_available"] is False

        asyncio.run(app.state.web_chat_event_journal.append_terminal(
            request_id, "key_long_checkpoint", "stalled", "worker lease expired",
        ))
        replay = client.get(path + "/events")
        assert replay.status_code == 200
        snapshots = [
            json.loads(line.removeprefix("data: "))
            for line in replay.text.splitlines() if line.startswith("data: {")
        ]
        assert any(frame.get("partial_text") == partial for frame in snapshots)
        assert "event: delivery.stalled" in replay.text
        assert "event: delivery.completed" not in replay.text

        register(other, "other-long-checkpoint@example.org")
        assert other.get(path + "/recovery").status_code == 404
        assert other.get(path + "/events").status_code == 404


def test_lost_broker_replay_archives_long_prefix_bound_provisional_text(tmp_path):
    app = make_app(tmp_path)
    request_id = "req_lost_broker_long_1210"
    partial = "恢复中断请求🙂" * 13_000
    with TestClient(app) as client:
        user_id = register(client, "lost-broker-long@example.org")
        app.state.user_accounts.attach_key(user_id, "key_lost_broker_long")
        remember(
            app, request_id, "key_lost_broker_long",
            status="running", web_chat_mode=True,
            response_text="", response_text_available=False,
            response_text_provisional=partial[:1000],
        )
        for offset in range(0, len(partial), 12_000):
            asyncio.run(app.state.web_chat_event_journal.append_worker_event(
                request_id, "key_lost_broker_long",
                {"type": "chat.delta", "delta": partial[offset:offset + 12_000]},
            ))
        path = f"/api/user/chat/requests/{request_id}"
        replay = client.get(path + "/events")
        assert replay.status_code == 200
        assert "event: recovery.stalled" in replay.text
        stored = app.state.telemetry.get(request_id)
        assert stored["status"] == "stalled"
        assert stored["response_text"] == ""
        assert stored["response_text_available"] is False
        assert stored["response_text_provisional"] == partial
        assert stored["response_text_provisional_chars"] == len(partial)
        result = client.get(path + "/recovery").json()
        assert result["status"] == "stalled" and result["terminal"] is True
        assert result["partial_text"] == partial
        assert result["response_text_available"] is False

        # A later conflicting forensic candidate must not overwrite it.
        asyncio.run(app.state.telemetry.upsert({
            "request_id": request_id, "status": "stalled",
            "response_text": "其他内容" * 30_000,
            "diagnostics": {"web_chat_request_recovery": "broker-state-lost-during-replay"},
        }))
        assert app.state.telemetry.get(request_id)["response_text_provisional"] == partial


def test_recovery_partial_bound_keeps_longest_candidate_without_merging():
    from app.web_chat_recovery_api import _best_partial_text, _terminal_failure_fields

    first = "a" * 256_001
    longer = "b" * 270_000
    assert _best_partial_text(first, longer) == longer[:256_000]
    fields = _terminal_failure_fields(
        {"web_chat_fallback_available": True, "web_chat_fallback_text": "明确失败提示"},
        {"worker_partial_text": longer},
    )
    assert fields["partial_text"] == longer[:256_000]
    assert fields["partial_text_unverified"] is True
    assert fields["fallback_text"] == "明确失败提示"
    assert fields["fallback_text_available"] is True


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for Web Chat fallback reconciliation")
def test_server_fallback_reconciles_exact_owner_terminal_without_redispatch():
    subprocess.run(["node", str(ROOT / "tests" / "web_chat_fallback_terminal_reconciliation_v1.mjs")],
                   cwd=ROOT, check=True, timeout=20)



@pytest.mark.parametrize("archive_status,expected", [
    ("stalled", "stalled"), ("error", "error"),
    ("cancelled", "error"), ("completed", "error"),
])
@pytest.mark.parametrize("cursor_gap", [False, True])
def test_replay_generic_error_projects_only_archived_stalled_status(
    tmp_path, monkeypatch, archive_status, expected, cursor_gap,
):
    if cursor_gap:
        monkeypatch.setattr(event_journal_module, "_MAX_EVENTS_PER_REQUEST", 1)
    app = make_app(tmp_path)
    request_id = "req_replay_archived_failure_1210"
    key_id = "key_replay_archived_1210"
    partial = "fixture partial"
    fallback = "fixture server fallback"
    with TestClient(app) as client, TestClient(app) as other:
        owner_id = register(client, "archive-failure-owner@example.org")
        app.state.user_accounts.attach_key(owner_id, key_id)
        register(other, "archive-failure-other@example.org")
        remember(
            app, request_id, key_id, status=archive_status, web_chat_mode=True,
            response_text_provisional=partial, response_text_available=False,
            web_chat_fallback_available=True, web_chat_fallback_text=fallback,
        )
        journal = app.state.web_chat_event_journal
        first_id = asyncio.run(journal.append_worker_event(request_id, key_id, {
            "type": "chat.delta", "delta": partial,
        }))
        terminal_id = asyncio.run(journal.append_terminal(request_id, key_id, "error", "fixture failure"))
        path = f"/api/user/chat/requests/{request_id}"
        if archive_status == "stalled":
            snapshot = client.get(path + "/recovery")
            assert snapshot.status_code == 200 and snapshot.json()["status"] == "stalled"
        cursor = 0 if cursor_gap else first_id
        replay = client.get(path + f"/events?after={cursor}")
        assert replay.status_code == 200, replay.text
        assert replay.headers["cache-control"] == "private, no-store"
        frames = [
            (next((line.split(": ", 1)[1] for line in frame.splitlines() if line.startswith("id: ")), ""),
             next((line.split(": ", 1)[1] for line in frame.splitlines() if line.startswith("event: ")), ""),
             json.loads(next(line.removeprefix("data: ") for line in frame.splitlines() if line.startswith("data: "))))
            for frame in replay.text.split("\n\n") if "data: " in frame
        ]
        event = "replay.reset" if cursor_gap else "delivery." + expected
        assert len(frames) == 1
        event_id, event_name, data = frames[0]
        assert event_id == str(terminal_id)
        assert event_name == event
        assert data["status"] == expected
        assert data["partial_text"] == partial and data["partial_text_unverified"] is True
        assert data["fallback_text"] == fallback and data["fallback_text_available"] is True
        assert "response_text" not in data
        assert "delivery.completed" not in replay.text
        assert asyncio.run(journal.snapshot(request_id, key_id))["terminal_status"] == "error"
        denied = other.get(path + "/events")
        assert denied.status_code == 404 and denied.headers["cache-control"] == "private, no-store"
