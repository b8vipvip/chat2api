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


def _interleaved_replay_fixture(tmp_path, status, prefix="A😀", worker_suffix=" B", tail=" C"):
    """Capture actual owner-scoped replay and later completed snapshot in isolation."""
    import asyncio
    from app.web_chat_event_journal_v1 import WebChatEventJournal

    journal = WebChatEventJournal(tmp_path)
    asyncio.run(journal.open())
    # Model an already durably delivered prefix, a later Worker checkpoint,
    # then the idempotent missing canonical delivery suffix. Only the isolated
    # journal is used; no real request, model, or provider is contacted.
    asyncio.run(journal.append_worker_event(
        REQUEST_ID, OWNER_KEY, {"type": "chat.delta", "delta": prefix},
    ))
    consumed = asyncio.run(journal.append_delivery(REQUEST_ID, OWNER_KEY, prefix))
    cursor = consumed["chunk_event_ids"][-1]
    checkpoint = asyncio.run(journal.append_worker_event(
        REQUEST_ID, OWNER_KEY, {"type": "chat.delta", "delta": worker_suffix},
    ))
    final = prefix + worker_suffix + tail
    delivered = asyncio.run(journal.append_delivery(REQUEST_ID, OWNER_KEY, final))
    assert checkpoint > cursor and delivered["chunk_event_ids"][0] > checkpoint
    terminal_cursor = asyncio.run(journal.append_delivery_terminal(REQUEST_ID, OWNER_KEY, delivered["text_chars"]))
    app, _, _ = make_fixture()
    app.state.web_chat_event_journal = journal
    row = app.state.telemetry.get_archived(REQUEST_ID)
    row["status"] = status
    app.state.telemetry.get = app.state.telemetry.get_archived
    if status == "recovering":
        app.state.broker.requests.clear()
    path = f"/api/user/chat/requests/{REQUEST_ID}/events"
    with TestClient(app) as client:
        client.cookies.set(USER_SESSION_COOKIE, "other")
        assert client.get(path + f"?after={cursor}").status_code == 404
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        response = client.get(path + f"?after={cursor}")
        assert response.status_code == 200
        expected_preview = "recovery.delta" if status == "running" else "recovery.partial.snapshot"
        assert f"id: {checkpoint}\nevent: {expected_preview}" in response.text
        assert "event: delivery.delta" in response.text and "event: delivery.completed" in response.text
        # The fixture now supplies a genuinely completed archive row, then
        # obtains the actual owner-scoped recovery response for that row.
        row.update(status="completed", response_text=final, response_text_available=True)
        client.cookies.set(USER_SESSION_COOKIE, "other")
        assert client.get(path.removesuffix("/events") + "/recovery").status_code == 404
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        completed = client.get(path.removesuffix("/events") + "/recovery")
        assert completed.status_code == 200
        assert completed.json()["response_text_available"] is True
        assert completed.json()["response_text"] == final
    return {"sse": response.text, "cursor": cursor, "terminalCursor": terminal_cursor,
            "requestId": REQUEST_ID, "prefix": prefix, "final": final, "completed": completed.json()}


@pytest.mark.parametrize("status", ["running", "recovering"])
def test_interleaved_recovery_preview_and_delivery_keep_consumed_canonical_prefix(tmp_path, status):
    """Actual owner journal replay must not turn a consumed prefix into a preview."""
    import json
    import shutil
    import subprocess
    from pathlib import Path

    if not shutil.which("node"):
        pytest.skip("Node.js required for exact client parser check")
    fixture = _interleaved_replay_fixture(tmp_path, status)
    # Execute the production client parser against the exact server response,
    # starting from the actual already-consumed delivery cursor. The marker
    # still requires a separate owner GET; this test does not certify completion.
    script = r"""
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const fixture=JSON.parse(fs.readFileSync(0,"utf8"));
const source=fs.readFileSync("app/chat_client_v1.js","utf8");
const constants=source.split("\n").filter(line=>line.startsWith("  const MAX_ASSISTANT_MESSAGE_CHARS =")||
  line.startsWith("  const ASSISTANT_TRUNCATION_NOTICE =")).join("\n");
const parts=[constants,
  source.slice(source.indexOf("  function limitAssistantText("),source.indexOf("  function normalizeMessageContent(")),
  source.slice(source.indexOf("  function appendDelta("),source.indexOf("  class StreamResponseError")),
  source.slice(source.indexOf("  function consumeSseFrame("),source.indexOf("  function recoveryStatusLabel("))];
const parse=vm.runInNewContext(parts.join("\n")+"\nconsumeSseFrame",{
  applyMessageReferences(row,refs){row.references=refs;}
});
const row={id:"fixture_reply",role:"assistant",requestId:fixture.requestId,pending:true,
  content:"A😀",lastEventId:fixture.cursor};
let terminal=false;
for(const frame of fixture.sse.split(/\r?\n\r?\n/).filter(Boolean)){
  terminal=parse(frame,row)||terminal;
}
assert.equal(row.content,"A😀 B C","replay must retain the already consumed prefix");
assert.notEqual(row.provisionalRecoveryText,true);
assert.equal(row.pending,true);
assert.equal(row.lastEventId,fixture.terminalCursor);
assert.equal(terminal,true);
assert.equal(row.replayTerminalStatus,"completed");
const frame=(id,event,data)=>"id: "+id+"\nevent: "+event+"\ndata: "+JSON.stringify(data)+"\n\n";
for(const event of ["recovery.delta","recovery.partial.snapshot"]){
  const prefix={role:"assistant",requestId:fixture.requestId,pending:true,content:"A😀"};
  const refs=[{id:"fixture-reference",title:"Fixture source",url:"https://example.invalid/source"}];
  const payload=event==="recovery.delta"?{delta:" B",offset:3,partial_text_unverified:true}:
    {partial_text:"A😀 B",partial_text_unverified:true,references:refs};
  for(const control of [{...prefix,lastEventId:0},{...prefix,lastEventId:fixture.cursor,provisionalRecoveryText:true}]){
    parse(frame(fixture.cursor+1,event,payload),control);
    assert.equal(control.content,"A😀 B","no consumed canonical prefix: existing provisional progression");
    assert.equal(control.provisionalRecoveryText,true);
  }
  const canonical={...prefix,lastEventId:fixture.cursor};
  parse(frame(fixture.cursor+1,event,payload),canonical);
  assert.equal(canonical.content,"A😀");
  assert.notEqual(canonical.provisionalRecoveryText,true);
  assert.equal(canonical.lastEventId,fixture.cursor+1);
  if(event==="recovery.partial.snapshot")assert.equal(canonical.references[0].id,"fixture-reference");
}
"""
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(["node", "-e", script], cwd=root,
        input=json.dumps(fixture),
        text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def test_owner_journal_replay_preserves_mixed_content_across_browser_reload(tmp_path):
    """Actual SQLite responses travel through browser recovery and final Markdown."""
    import json
    from pathlib import Path
    from playwright.sync_api import sync_playwright

    root = Path(__file__).resolve().parents[1] / "app"
    client = (root / "chat_client_v1.js").read_text(encoding="utf-8")
    constants = "\n".join(next(line for line in client.splitlines() if line.startswith("  const " + name + " ="))
                          for name in ("MAX_CONVERSATIONS", "MAX_MESSAGES", "MAX_LOCAL_MESSAGES",
                                       "MAX_LOCAL_HISTORY_CHARS", "MAX_LOCAL_MESSAGE_CHARS",
                                       "MAX_ASSISTANT_MESSAGE_CHARS", "MAX_USER_MESSAGE_CHARS",
                                       "LOCAL_TRUNCATION_NOTICE", "ASSISTANT_TRUNCATION_NOTICE"))
    source = "\n".join([
        constants,
        client[client.index("  function id("):client.index("  const CLIENT_DIAGNOSTIC_DETAIL_KEYS")],
        client[client.index("  function limitAssistantText("):client.index("  async function syncServerConversations(")],
        client[client.index("  function appendDelta("):client.index("  class StreamResponseError")],
        client[client.index("  function consumeSseFrame("):client.index("  function recoveryStatusLabel(")],
        client[client.index("  function makeRecoveryController("):client.index("  function assistantMessageForRequest(")],
    ])
    exercise = r"""async ({source,fixture,seed})=>{
      const state={user:{user_id:"fixture-owner"},storageKey:"fixture-owner-history",selectedModel:"fixture",
        activeConversationId:"conversation",conversations:[],dirtyConversationIds:new Set(),
        outboxEntries:new Map(),recoveryInFlight:new Set()};
      const realRecovery=window.Chat2APIStreamRecoveryV1;
      const recoveryWindow={crypto:window.crypto,location:window.location,Chat2APIStreamRecoveryV1:{
        create:options=>realRecovery.create({...options,pollIntervalMs:250,maxDurationMs:10000})
      }};
      const api=Function("state","window","toast",source+`
        function currentConversation(){return state.conversations[0];}
        function renderMessages(){}
        function resizeComposer(){}
        function applyMessageReferences(){}
        function saveHistory(){persistHistorySnapshot();}
        return {loadHistory,persistHistorySnapshot,recoverPendingMessage};
      `)(state,recoveryWindow,msg=>{throw Error("unexpected warning "+msg);});
      if(seed){
        state.conversations=[{id:"conversation",updatedAt:"2027-01-02T00:00:01Z",
          messages:[{id:"message_fixture_544",role:"assistant",requestId:fixture.requestId,
            content:fixture.prefix,pending:true,recoveryStatus:"recovering",lastEventId:fixture.cursor}]}];
        api.persistHistorySnapshot();
        return true;
      }
      state.conversations=api.loadHistory();
      const row=state.conversations[0],reply=row.messages[0];
      const inspect=()=>({identity:reply.id==="message_fixture_544"&&reply.requestId===fixture.requestId,
        content:reply.content,cursor:reply.lastEventId,pending:reply.pending,
        provisional:reply.provisionalRecoveryText===true});
      const before=inspect();
      const result=await api.recoverPendingMessage(row,reply);
      const cache=JSON.parse(localStorage.getItem(state.storageKey))[0].messages[0];
      // Only the later owner-confirmed final body gets the normal renderer.
      // An isolated fixture does not establish any upstream native UI behavior.
      let view=null;
      if(!reply.pending&&reply.recoveryStatus==="completed"&&window.Chat2APISafeRenderer){
        const host=document.querySelector("main");
        window.Chat2APISafeRenderer.renderMarkdown(host,reply.content);
        view={title:host.textContent.includes("A😀"),
          cells:[...host.querySelectorAll("th,td")].map(node=>node.textContent),
          code:[...host.querySelectorAll(".code-block pre code")].map(node=>node.textContent),
          end:host.textContent.includes("End marker")};
      }
      return {before,after:inspect(),status:result.status,cached:cache.content===reply.content&&
        cache.lastEventId===reply.lastEventId&&cache.requestId===fixture.requestId&&cache.pending===reply.pending,
        view,inFlight:state.recoveryInFlight.size};
    }"""
    fixtures = {
        status: _interleaved_replay_fixture(tmp_path / status, status,
            prefix="A😀\n\n| Item | Count |\n| --- | --- |\n",
            worker_suffix="| Apple | 2 |\n",
            tail="\n```python\nprint(7)\n```\n\nEnd marker")
        for status in ("running", "recovering")
    }
    origin = "https://webchat-journal-replay-fixture.invalid"
    base = origin + "/api/user/chat/requests/" + REQUEST_ID
    with sync_playwright() as playwright:
        for engine_name in ("chromium", "firefox", "webkit"):
            browser = getattr(playwright, engine_name).launch(
                headless=True, args=["--no-sandbox"] if engine_name == "chromium" else [],
            )
            try:
                for status, fixture in fixtures.items():
                    context = browser.new_context()
                    try:
                        page = context.new_page()
                        phase = "first"
                        calls = []

                        def route_fixture(route):
                            req = route.request
                            if req.url == origin + "/" and req.is_navigation_request():
                                return route.fulfill(status=200, content_type="text/html", body="<main></main>")
                            if req.method != "GET" or not req.url.startswith(base + "/"):
                                return route.abort()
                            calls.append((phase, req.url, req.headers.get("last-event-id")))
                            if phase == "first" and req.url == base + f"/events?after={fixture['cursor']}":
                                return route.fulfill(status=200, content_type="text/event-stream", body=fixture["sse"])
                            if phase == "final" and req.url == base + f"/events?after={fixture['terminalCursor']}":
                                return route.fulfill(status=503, body="")
                            if req.url == base + "/recovery":
                                # First transport interruption is an explicit test fault.
                                # Final owner snapshot is the actual FastAPI GET result.
                                data = "{" if phase == "first" else json.dumps(fixture["completed"])
                                return route.fulfill(status=200, content_type="application/json", body=data)
                            return route.abort()

                        page.route("**/*", route_fixture)
                        page.goto(origin + "/")
                        page.add_script_tag(path=str(root / "chat_stream_recovery_v1.js"))
                        assert page.evaluate(exercise, {"source": source, "fixture": fixture, "seed": True})
                        page.reload()
                        page.add_script_tag(path=str(root / "chat_stream_recovery_v1.js"))
                        interrupted = page.evaluate(exercise, {"source": source, "fixture": fixture, "seed": False})
                        phase = "final"
                        page.reload()
                        page.add_script_tag(path=str(root / "chat_stream_recovery_v1.js"))
                        page.add_script_tag(path=str(root / "chat_renderer_v2.js"))
                        completed = page.evaluate(exercise, {"source": source, "fixture": fixture, "seed": False})
                        initial = {"identity": True, "content": fixture["prefix"], "cursor": fixture["cursor"],
                                   "pending": True, "provisional": False}
                        recovered = {**initial, "content": fixture["final"], "cursor": fixture["terminalCursor"]}
                        assert interrupted == {"before": initial, "after": recovered, "status": "recovery_unavailable",
                                               "cached": True, "view": None, "inFlight": 0}, (engine_name, status, interrupted)
                        assert completed == {"before": recovered, "after": {**recovered, "pending": False},
                                             "status": "completed", "cached": True, "inFlight": 0,
                                             "view": {"title": True, "cells": ["Item", "Count", "Apple", "2"],
                                                      "code": ["print(7)"], "end": True}}, (engine_name, status, completed)
                        assert calls == [
                            ("first", base + f"/events?after={fixture['cursor']}", str(fixture["cursor"])),
                            ("first", base + "/recovery", None),
                            ("final", base + f"/events?after={fixture['terminalCursor']}", str(fixture["terminalCursor"])),
                            ("final", base + "/recovery", None),
                        ], (engine_name, status, calls)
                    finally:
                        context.close()
            finally:
                browser.close()


def _compacted_reference_fixture(tmp_path, monkeypatch, status, *, aliases=False, archive=None):
    """Capture owner GET and first reset frame with the request still active."""
    import asyncio
    import json
    from fastapi import Request, Response
    import app.web_chat_event_journal_v1 as journal_module

    # Real retention leaves only the last Worker delta but not its preceding
    # reference event. The existing bounded journal summary retains it.
    monkeypatch.setattr(journal_module, "_MAX_EVENTS_PER_REQUEST", 1)
    journal = journal_module.WebChatEventJournal(tmp_path)
    asyncio.run(journal.open())
    reference = {"id": "turn0search0", "title": "Fixture source", "url": "https://docs.example.org/source"}
    ref_id = asyncio.run(journal.append_worker_event(
        REQUEST_ID, OWNER_KEY, {"type": "chat.references", "references": [reference]},
    ))
    if aliases:
        asyncio.run(journal.append_worker_event(
            REQUEST_ID, OWNER_KEY, {"type": "chat.references", "references": [
                {**reference, "id": "turn0search1"},
            ]},
        ))
    last_id = asyncio.run(journal.append_worker_event(
        REQUEST_ID, OWNER_KEY, {"type": "chat.delta", "delta": "durable partial"},
    ))
    page = asyncio.run(journal.events_after(REQUEST_ID, OWNER_KEY, 0))
    snapshot = asyncio.run(journal.snapshot(REQUEST_ID, OWNER_KEY))
    assert ref_id < page["first_event_id"] == last_id
    assert snapshot["references"] and snapshot["references"][0]["id"] == reference["id"]
    assert snapshot["terminal_status"] == ""
    if aliases:
        assert len(snapshot["references"]) == 1
        assert snapshot["references"][0]["ids"] == ["turn0search0", "turn0search1"]
    app, _, _ = make_fixture()
    app.state.web_chat_event_journal = journal
    row = app.state.telemetry.get_archived(REQUEST_ID)
    row["status"] = status
    if archive is not None:
        row.update(response_text_provisional=archive, response_text_provisional_unverified=True)
    app.state.telemetry.get = app.state.telemetry.get_archived
    if status == "recovering":
        app.state.broker.requests.clear()
    base = f"/api/user/chat/requests/{REQUEST_ID}"
    with TestClient(app) as client:
        client.cookies.set(USER_SESSION_COOKIE, "other")
        assert client.get(base + "/recovery").status_code == 404
        assert client.get(base + "/events?after=0").status_code == 404
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        active = client.get(base + "/recovery")
        assert active.status_code == 200
        payload = active.json()
        assert payload["terminal"] is False and payload["active"] is True
        assert payload["response_text_available"] is False and payload["last_event_id"] == last_id
        assert payload["partial_text_unverified"] is True

    # Consume just the actual route's first frame while the request stays
    # active. Close the isolated iterator without changing request truth.
    endpoint = next(route.endpoint for route in app.routes
                    if getattr(route, "path", None) == "/api/user/chat/requests/{request_id}/events")

    async def first_frame():
        request = Request({"type": "http", "method": "GET", "path": base + "/events",
            "headers": [(b"cookie", f"{USER_SESSION_COOKIE}=owner".encode())], "app": app})
        stream = await endpoint(REQUEST_ID, request, Response(), after=0, last_event_id=None)
        try:
            return await anext(stream.body_iterator)
        finally:
            await stream.body_iterator.aclose()

    frame = asyncio.run(first_frame())
    assert f"id: {last_id - 1}\nevent: replay.reset" in frame
    reset = json.loads(next(line[6:] for line in frame.splitlines() if line.startswith("data: ")))
    assert reset["status"] == status and reset["terminal"] is False
    assert reset["partial_text_unverified"] is True
    assert "response_text" not in reset
    return journal, app, row, payload, snapshot, frame, reset


@pytest.mark.parametrize("status", ["running", "recovering"])
@pytest.mark.parametrize("transport", ["get", "reset", "controller"])
def test_active_compaction_recovers_existing_owner_references(tmp_path, monkeypatch, status, transport):
    """Compaction and polling must retain already received owner-bound citations."""
    import asyncio
    import json
    import shutil
    import subprocess
    from pathlib import Path

    journal, _, row, payload, snapshot, _, reset = _compacted_reference_fixture(tmp_path, monkeypatch, status)
    if transport == "get":
        assert payload.get("references") == snapshot["references"]
    elif transport == "reset":
        assert reset.get("references") == snapshot["references"]
    else:
        if not shutil.which("node"):
            pytest.skip("Node.js required for exact polling controller")
        script = r"""
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const fixture=JSON.parse(fs.readFileSync(0,"utf8"));
const source=fs.readFileSync("app/chat_stream_recovery_v1.js","utf8");
const api=vm.runInNewContext(source+"\nwindow.Chat2APIStreamRecoveryV1",
  {window:{},AbortController,TextDecoder,setTimeout,clearTimeout});
(async()=>{
 const updates=[],calls=[];
 const recovery=api.create({onUpdate:update=>updates.push(update),pollIntervalMs:250,maxDurationMs:3000,
   fetcher:async(url,options)=>{
     calls.push([url,options.method,options.credentials]);
     return calls.length===1?new Response(JSON.stringify(fixture.payload)):new Response("{");
   }});
 const result=await recovery.resume({request_id:fixture.payload.request_id,assistant_message_id:"fixture_reply"});
 assert.equal(result.status,"invalid_response");
 const running=updates.find(x=>x.status==="running");
 assert.ok(running&&running.terminal===false&&running.partial_text_unverified===true);
 assert.deepEqual(JSON.parse(JSON.stringify(running.references||[])),fixture.references);
 assert.ok(calls.every(([u,m,c])=>u.includes(fixture.payload.request_id)&&m==="GET"&&c==="same-origin"));
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(["node", "-e", script], cwd=root,
            input=json.dumps({"payload": payload, "references": snapshot["references"]}),
            text=True, capture_output=True, timeout=15)
        assert result.returncode == 0, result.stdout + result.stderr
    assert row["status"] == status
    assert asyncio.run(journal.snapshot(REQUEST_ID, OWNER_KEY))["terminal_status"] == ""


@pytest.mark.parametrize("mode,with_reference,expected", [
    (True, True, True), (False, True, False), (True, False, False),
])
def test_bodyless_active_reference_poll_is_mode_and_evidence_bound(tmp_path, mode, with_reference, expected):
    import asyncio
    from app.web_chat_event_journal_v1 import WebChatEventJournal

    journal = WebChatEventJournal(tmp_path)
    asyncio.run(journal.open())
    if with_reference:
        asyncio.run(journal.append_worker_event(REQUEST_ID, OWNER_KEY, {
            "type": "chat.references",
            "references": [{"id": "turn0search0", "title": "Fixture source", "url": "https://docs.example.org/source"}],
        }))
    app, _, _ = make_fixture(mode=mode)
    app.state.web_chat_event_journal = journal
    with TestClient(app) as client:
        client.cookies.set(USER_SESSION_COOKIE, "other")
        assert client.get(f"/api/user/chat/requests/{REQUEST_ID}/recovery").status_code == 404
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        payload = client.get(f"/api/user/chat/requests/{REQUEST_ID}/recovery").json()
    assert payload["status"] == "running" and payload["terminal"] is False
    assert payload["response_text_available"] is False and not payload.get("partial_text")
    assert bool(payload.get("references")) is expected
    if expected:
        assert payload["references"][0]["id"] == "turn0search0"


@pytest.mark.parametrize("aliases,tool_event,archive", [
    (False, False, None), (True, False, None), (True, True, None),
    (False, False, "durable partial 😀 archived suffix"),
], ids=["single-id", "two-aliases", "tool-event-alias", "archive-checkpoint"])
def test_compacted_owner_references_survive_browser_recovery_and_reload(tmp_path, monkeypatch, aliases, tool_event, archive):
    """Actual owner references and archived checkpoints survive recovery and reload."""
    import asyncio
    import json
    from pathlib import Path
    from playwright.sync_api import sync_playwright

    root = Path(__file__).resolve().parents[1] / "app"
    client = (root / "chat_client_v1.js").read_text(encoding="utf-8")
    constants = "\n".join(next(line for line in client.splitlines() if line.startswith("  const " + name + " ="))
                          for name in ("MAX_CONVERSATIONS", "MAX_MESSAGES", "MAX_LOCAL_MESSAGES",
                                       "MAX_LOCAL_HISTORY_CHARS", "MAX_LOCAL_MESSAGE_CHARS",
                                       "MAX_ASSISTANT_MESSAGE_CHARS", "MAX_USER_MESSAGE_CHARS",
                                       "LOCAL_TRUNCATION_NOTICE", "ASSISTANT_TRUNCATION_NOTICE"))
    source = "\n".join([
        constants,
        client[client.index("  function id("):client.index("  const CLIENT_DIAGNOSTIC_DETAIL_KEYS")],
        client[client.index("  function limitAssistantText("):client.index("  async function syncServerConversations(")],
        client[client.index("  function appendDelta("):client.index("  function recoveryStatusLabel(")],
        client[client.index("  function makeRecoveryController("):client.index("  function assistantMessageForRequest(")],
    ])
    render_source = client[client.index("  function appendTabInterruptedPreview("):client.index("  function syncSidebarNav(")]
    exercise = r"""async ({source,renderSource,fixture,reload,readOnly=false})=>{
      const state={user:{user_id:"fixture-owner"},storageKey:"fixture-owner-history",selectedModel:"fixture",
        activeConversationId:"conversation",conversations:[],dirtyConversationIds:new Set(),
        outboxEntries:new Map(),recoveryInFlight:new Set(),streaming:false,forceScrollToBottom:false};
      const realRecovery=window.Chat2APIStreamRecoveryV1;
      const recoveryWindow={crypto:window.crypto,location:window.location,
        Chat2APISafeRenderer:window.Chat2APISafeRenderer,
        Chat2APIStreamRecoveryV1:{create:options=>realRecovery.create({...options,
          pollIntervalMs:250,maxDurationMs:10000})}};
      const api=Function("state","window","toast",source+renderSource+`
        function currentConversation(){return state.conversations[0];}
        function $(id){return document.getElementById(id);}
        function shouldAutoScroll(){return false;}
        function showOnly(){}
        function nativeSnapshotForMessage(){return null;}
        function nativePlaybackOptions(){return null;}
        function recoveryStatusLabel(status){return status;}
        function createThinkingSummaryNode(){return null;}
        function buildPluginResumeEvidence(){return [];}
        function interruptedTextCache(){return "";}
        function reconcileMessageArticles(root,articles){root.replaceChildren(...articles);}
        function ensureNativeSnapshotObserver(){return null;}
        function observeNativeSnapshotArticle(){}
        function hydrateNativeSnapshotsNearViewport(){}
        function bindNativeSnapshotScrollPruning(){}
        function pruneActiveNativeSnapshots(){}
        function nativeSnapshotCanDeferLayout(){return false;}
        function nativeSnapshotCanEvict(){return false;}
        function submitNativeInteraction(){throw Error("unexpected interaction");}
        function resizeComposer(){}
        function saveHistory(){persistHistorySnapshot();}
        return {loadHistory,recoverPendingMessage,renderMessages,citationTextForMessage,serverConversationPayload,applyToolEvent};
      `)(state,recoveryWindow,msg=>{throw Error("unexpected warning "+msg);});
      if(reload)state.conversations=api.loadHistory();
      else state.conversations=[{id:"conversation",updatedAt:"2027-01-02T00:00:01Z",
        messages:[{id:"message_fixture_545",role:"assistant",requestId:fixture.requestId,
          content:"",pending:true,recoveryStatus:"recovering",lastEventId:0}]}];
      const row=state.conversations[0],reply=row.messages[0];
      const inspect=()=>({identity:reply.id==="message_fixture_545"&&reply.requestId===fixture.requestId,
        body:reply.content,cursor:reply.lastEventId,pending:reply.pending,
        provisional:reply.provisionalRecoveryText===true,
        refs:(reply.references||[]).map(ref=>[ref.id,ref.title,ref.url,ref.ids||[]])});
      const before=inspect();
      const result=readOnly?{status:reply.recoveryStatus}:await api.recoverPendingMessage(row,reply);
      if(!readOnly && result.status==="completed" && fixture.toolEvent){
        if(!api.applyToolEvent(reply,fixture.toolEvent))throw Error("valid tool result not applied");
      }
      api.renderMessages();
      const cache=JSON.parse(localStorage.getItem(state.storageKey))[0].messages[0];
      const body=document.querySelector(".message-body");
      if(reply.pending && fixture.archive){
        if(!body.textContent.includes(fixture.archive))throw Error("unverified archived checkpoint not visible");
        if(cache.content!==fixture.archive || cache.lastEventId!==reply.lastEventId ||
           cache.provisionalRecoveryText!==true) throw Error("archived checkpoint not persisted with provenance");
      }
      const view={unverified:body.textContent.includes("未确认完整"),
        inline:[...body.querySelectorAll("a.inline-citation")].map(a=>[a.textContent,a.href]),
        standalone:[...body.querySelectorAll("a.message-tool-reference")].map(a=>[a.textContent,a.href]),
        links:body.querySelectorAll("a").length,
        toolStatuses:[...body.querySelectorAll(".message-tool-event-status")].map(el=>el.textContent),
        referenceHeadings:[...body.querySelectorAll(".message-tool-event-label")].map(el=>el.textContent)};
      const saved=api.serverConversationPayload(row).messages[0];
      return {before,after:inspect(),status:result.status,view,
        copyText:reply.pending?null:api.citationTextForMessage(reply),
        serverRefs:(saved.references||[]).map(ref=>[ref.id,ref.title,ref.url,ref.ids||[]]),
        serverToolRefs:(saved.toolEvents||[]).map(ev=>[ev.callId,ev.resultId,ev.status,
          (ev.references||[]).map(ref=>[ref.id,ref.title,ref.url,ref.ids||[]])]),
        cached:cache.requestId===reply.requestId&&cache.pending===reply.pending&&
          JSON.stringify(cache.references||[])===JSON.stringify(reply.references||[])&&
          JSON.stringify(cache.toolEvents||[])===JSON.stringify(reply.toolEvents||[]),
        inFlight:state.recoveryInFlight.size};
    }"""
    fixtures = {}
    for status in ("running", "recovering"):
        journal, app, row, payload, snapshot, frame, _ = _compacted_reference_fixture(
            tmp_path / status, monkeypatch, status, aliases=aliases, archive=archive)
        if archive is not None:
            assert payload["partial_text"] == archive
        final_text = "Reference answer \uE200cite\uE202turn0search0\uE201"
        if aliases:
            final_text += " again \uE200cite\uE202turn0search1\uE201 and \uE200cite\uE202turn0search0\uE202turn0search1\uE201"
        delivery = asyncio.run(journal.append_delivery(REQUEST_ID, OWNER_KEY, final_text))
        asyncio.run(journal.append_delivery_terminal(REQUEST_ID, OWNER_KEY, delivery["text_chars"]))
        row.update(status="completed", response_text=final_text, response_text_available=True)
        with TestClient(app) as client:
            client.cookies.set(USER_SESSION_COOKIE, "owner")
            final = client.get(f"/api/user/chat/requests/{REQUEST_ID}/recovery").json()
        assert final["terminal"] is True and final["response_text"] == final_text
        assert final["references"] == snapshot["references"]
        fixtures[status] = {"requestId": REQUEST_ID, "active": payload, "reset": frame,
                            "final": final, "resetCursor": payload["last_event_id"] - 1, "archive": archive,
                            "refs": [[r["id"], r["title"], r["url"], r.get("ids", [])] for r in snapshot["references"]]}
        if tool_event:
            ref = {k: v for k, v in final["references"][0].items() if k != "ids"}
            ref["id"] = "turn0search1"
            fixtures[status]["toolEvent"] = {
                "phase": "result", "tool_name": "browser.search", "call_id": "call-fixture",
                "result_id": "result-fixture", "status": "completed", "references": [ref],
            }
    origin = "https://webchat-compacted-reference-fixture.invalid"
    base = origin + "/api/user/chat/requests/" + REQUEST_ID
    with sync_playwright() as playwright:
        for engine_name in ("chromium", "firefox", "webkit"):
            browser = getattr(playwright, engine_name).launch(
                headless=True, args=["--no-sandbox"] if engine_name == "chromium" else [],
            )
            try:
                for status, fixture in fixtures.items():
                    for transport in ("get", "reset"):
                        context = browser.new_context()
                        try:
                            page = context.new_page()
                            phase = "first"
                            polls = 0
                            calls = []
                            cursor = fixture["active"]["last_event_id"] if transport == "get" else fixture["resetCursor"]

                            def route_fixture(route):
                                nonlocal polls
                                req = route.request
                                if req.url == origin + "/" and req.is_navigation_request():
                                    return route.fulfill(status=200, content_type="text/html",
                                        body='<main id="chatScreen"><section id="messages"></section></main>')
                                if req.method != "GET" or not req.url.startswith(base + "/"):
                                    return route.abort()
                                calls.append((phase, req.url, req.headers.get("last-event-id")))
                                if phase == "first" and req.url == base + "/events?after=0":
                                    if transport == "reset":
                                        return route.fulfill(status=200, content_type="text/event-stream", body=fixture["reset"])
                                    return route.fulfill(status=503, body="")
                                if phase == "final" and req.url == base + f"/events?after={cursor}":
                                    return route.fulfill(status=503, body="")
                                if req.url == base + "/recovery":
                                    if phase == "final":
                                        data = json.dumps(fixture["final"])
                                    elif transport == "get" and polls == 0:
                                        polls += 1
                                        data = json.dumps(fixture["active"])
                                    else:
                                        data = "{"
                                    return route.fulfill(status=200, content_type="application/json", body=data)
                                return route.abort()

                            page.route("**/*", route_fixture)
                            page.goto(origin + "/")
                            for name in ("chat_stream_recovery_v1.js", "chat_renderer_v2.js"):
                                page.add_script_tag(path=str(root / name))
                            args = {"source": source, "renderSource": render_source, "fixture": fixture, "reload": False}
                            first = page.evaluate(exercise, args)
                            phase = "final"
                            page.reload()
                            for name in ("chat_stream_recovery_v1.js", "chat_renderer_v2.js"):
                                page.add_script_tag(path=str(root / name))
                            if archive is not None:
                                # Render the actual persisted pending row before
                                # allowing the later owner-confirmed final GET.
                                reloaded_preview = page.evaluate(exercise, {**args, "reload": True, "readOnly": True})
                                assert reloaded_preview["after"] == first["after"]
                                assert reloaded_preview["view"] == first["view"]
                            final = page.evaluate(exercise, {**args, "reload": True})
                            initial = {"identity": True, "body": "", "cursor": 0, "pending": True,
                                       "provisional": False, "refs": []}
                            retained = {**initial, "body": archive or "durable partial", "cursor": cursor,
                                        "provisional": True, "refs": fixture["refs"]}
                            assert first == {"before": initial, "after": retained, "status": "invalid_response",
                                             "view": {"unverified": True, "inline": [], "standalone": [], "links": 0,
                                                      "toolStatuses": [], "referenceHeadings": []},
                                             "cached": True, "inFlight": 0,
                                             "copyText": None, "serverRefs": fixture["refs"], "serverToolRefs": []}, (engine_name, status, transport, first)
                            ref_url = fixture["refs"][0][2]
                            final_row = {**retained, "body": fixture["final"]["response_text"],
                                         "pending": False, "provisional": False}
                            expected_final = {"before": retained, "after": final_row,
                                "status": "completed", "cached": True, "inFlight": 0,
                                "copyText": "Reference answer  [1]" + (" again  [1] and  [1]" if aliases else ""),
                                "serverRefs": fixture["refs"],
                                "serverToolRefs": [["call-fixture", "result-fixture", "completed",
                                    [["turn0search1", "Fixture source", ref_url, []]]]] if tool_event else [],
                                "view": {"unverified": False, "inline": [["[1]", ref_url]] * (3 if aliases else 1),
                                         "standalone": [["[1] Fixture source", ref_url]],
                                         "toolStatuses": ["browser · 插件调用 · 已完成"] if tool_event else [],
                                         "referenceHeadings": ["参考来源"] if tool_event else ["引用来源"],
                                         "links": 4 if aliases else 2}}
                            assert final == expected_final, (engine_name, status, transport, final)
                            # No further recovery or external navigation on a second real reload:
                            # verify the complete body and alias set are in durable browser cache.
                            phase = "persisted"
                            page.reload()
                            for name in ("chat_stream_recovery_v1.js", "chat_renderer_v2.js"):
                                page.add_script_tag(path=str(root / name))
                            persisted = page.evaluate(exercise, {**args, "reload": True, "readOnly": True})
                            assert persisted == {**expected_final, "before": final_row}, (
                                engine_name, status, transport, persisted)
                            expected = [("first", base + "/events?after=0", "0"),
                                        ("first", base + "/recovery", None)]
                            if transport == "get":
                                expected.append(("first", base + "/recovery", None))
                            expected += [("final", base + f"/events?after={cursor}", str(cursor)),
                                         ("final", base + "/recovery", None)]
                            assert calls == expected, (engine_name, status, transport, calls)
                        finally:
                            context.close()
            finally:
                browser.close()


def test_owner_reference_aliases_survive_client_history_copy_and_inline_renderer(tmp_path):
    """One already known source may have multiple durable citation marker IDs."""
    import asyncio
    import json
    import shutil
    import subprocess
    from pathlib import Path
    from app.web_chat_event_journal_v1 import WebChatEventJournal

    if not shutil.which("node"):
        pytest.skip("Node.js required")
    journal = WebChatEventJournal(tmp_path)
    asyncio.run(journal.open())
    refs = [{"id": "turn0search0", "title": "Fixture source", "url": "https://docs.example.org/source"},
            {"id": "turn0search1", "title": "Same source", "url": "https://docs.example.org/source"}]
    for ref in refs:
        asyncio.run(journal.append_worker_event(REQUEST_ID, OWNER_KEY, {"type": "chat.references", "references": [ref]}))
    body = "Read \uE200cite\uE202turn0search0\uE201 again \uE200cite\uE202turn0search1\uE201"
    delivery = asyncio.run(journal.append_delivery(REQUEST_ID, OWNER_KEY, body))
    asyncio.run(journal.append_delivery_terminal(REQUEST_ID, OWNER_KEY, delivery["text_chars"]))
    app, _, _ = make_fixture()
    app.state.web_chat_event_journal = journal
    row = app.state.telemetry.get_archived(REQUEST_ID)
    row.update(status="completed", response_text=body, response_text_available=True)
    app.state.telemetry.get = app.state.telemetry.get_archived
    with TestClient(app) as client:
        client.cookies.set(USER_SESSION_COOKIE, "other")
        assert client.get(f"/api/user/chat/requests/{REQUEST_ID}/recovery").status_code == 404
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        response = client.get(f"/api/user/chat/requests/{REQUEST_ID}/recovery").json()
    assert response["response_text"] == body and response["response_text_available"] is True
    assert len(response["references"]) == 1
    assert response["references"][0]["ids"] == ["turn0search0", "turn0search1"]
    script = r"""
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const fixture=JSON.parse(fs.readFileSync(0,"utf8"));
const s=fs.readFileSync("app/chat_client_v1.js","utf8");
const r=fs.readFileSync("app/chat_renderer_v2.js","utf8");
const constants=s.split("\n").filter(line=>["MAX_CONVERSATIONS","MAX_MESSAGES","MAX_LOCAL_MESSAGES",
  "MAX_LOCAL_HISTORY_CHARS","MAX_LOCAL_MESSAGE_CHARS","MAX_ASSISTANT_MESSAGE_CHARS","MAX_USER_MESSAGE_CHARS",
  "LOCAL_TRUNCATION_NOTICE","ASSISTANT_TRUNCATION_NOTICE"].some(name=>line.startsWith("  const "+name+" ="))).join("\n");
const client=vm.runInNewContext(constants+"\n"+s.slice(s.indexOf("  function id("),s.indexOf("  const CLIENT_DIAGNOSTIC_DETAIL_KEYS"))+
  s.slice(s.indexOf("  function limitAssistantText("),s.indexOf("  async function syncServerConversations("))+
  "\n({normalizeConversationRow,serverConversationPayload,citationTextForMessage,normalizeToolReferences,toolReferencesEqual})",
  {state:{selectedModel:"fixture"},URL,window:{location:{origin:"https://fixture.invalid"}}});
const original={id:"fixture",messages:[{id:"fixture_reply",role:"assistant",requestId:fixture.request_id,
  pending:false,recoveryStatus:"completed",content:fixture.response_text,references:fixture.references}]};
const saved=client.serverConversationPayload(client.normalizeConversationRow(original));
const msg=client.normalizeConversationRow(saved).messages[0];
assert.equal(msg.references.length,1);
assert.deepEqual(JSON.parse(JSON.stringify(msg.references[0].ids||[])),["turn0search0","turn0search1"]);
assert.equal(client.citationTextForMessage(msg),"Read  [1] again  [1]");
const node=(tag)=>({tag,children:[],appendChild(n){this.children.push(n);},setAttribute(){}});
const document={createElement:node,createTextNode:text=>({tag:"#text",textContent:text}),baseURI:"https://fixture.invalid/"};
const renderer=vm.runInNewContext(r.split("\n").filter(line=>line.startsWith("  const CITE_")).join("\n")+"\n"+
  r.slice(r.indexOf("  function node("),r.indexOf("  const sourcePopoverDocuments"))+
  r.slice(r.indexOf("  function safeUrl("),r.indexOf("  function appendLink("))+
  r.slice(r.indexOf("  function safeCitationUrl("),r.indexOf("  function safeMarkdownImageUrl("))+
  r.slice(r.indexOf("  function appendCitationMarker("),r.indexOf("  function inline(",r.indexOf("  function appendCitationMarker(")))+
  "\n({normalizeCitationReferences,appendCitationMarker})",{URL,document,window:{location:{origin:"https://fixture.invalid"}}});
const normalized=renderer.normalizeCitationReferences(msg.references);
const frame=ids=>"\uE200cite\uE202"+ids.join("\uE202")+"\uE201";
for(const ids of [["turn0search0"],["turn0search1"],["turn0search0","turn0search1"]]){
  const host=node("main");renderer.appendCitationMarker(host,frame(ids),normalized);
  const links=host.children.filter(x=>x.tag==="a");
  assert.equal(links.length,1,"both aliases refer to the same single card");
  assert.equal(links[0].href,fixture.references[0].url);
  assert.equal(links[0].textContent,"[1]");
  assert.equal(host.children.some(x=>x.className==="citation-unresolved"),false);
}
const originalRef=fixture.references[0];
const one=client.normalizeToolReferences([{...originalRef,ids:["turn0search0"]}]);
const enriched=client.normalizeToolReferences([...one,originalRef]);
assert.equal(client.toolReferencesEqual(one,enriched),false,"a newly received alias causes a real update");
assert.equal(client.toolReferencesEqual(enriched,client.normalizeToolReferences(enriched)),true);
assert.deepEqual(JSON.parse(JSON.stringify(enriched[0].ids)),originalRef.ids);
const olderLocal=client.normalizeToolReferences([{...originalRef,id:"turn0search1",ids:undefined},originalRef]);
assert.equal(olderLocal.length,1);
assert.deepEqual(JSON.parse(JSON.stringify(olderLocal[0].ids)),["turn0search1","turn0search0"]);
assert.equal(olderLocal[0].id,"turn0search1");
assert.equal(client.citationTextForMessage({...msg,references:olderLocal}),"Read  [1] again  [1]");
const conflicting={id:"turn0search2",ids:["turn0search2","turn0search1"],url:"https://docs.example.org/other",title:"Other source"};
const ambiguous=client.normalizeToolReferences([...msg.references,conflicting]);
const host=node("main");
renderer.appendCitationMarker(host,frame(["turn0search1"]),renderer.normalizeCitationReferences(ambiguous));
assert.equal(host.children.filter(x=>x.tag==="a").length,0,"ambiguous alias must not choose a different source");
assert.equal(host.children.some(x=>x.className==="citation-unresolved"),true);
assert.ok(!client.citationTextForMessage({...msg,references:ambiguous,content:frame(["turn0search1"])}).includes("["));
const invalid=client.normalizeToolReferences([{...originalRef,ids:["turn0search0","bad id","turn0search1","x".repeat(129)]},
 {id:"turn0search9",ids:["turn0search9","turn0search8"],url:"javascript:alert(1)"}]);
assert.equal(invalid.length,1);
assert.deepEqual(JSON.parse(JSON.stringify(invalid[0].ids)),originalRef.ids);
const otherUrl=client.normalizeToolReferences([...msg.references,{...originalRef,
  ids:["turn0search0","turn0search9"],url:"https://docs.example.org/other"}]);
assert.deepEqual(JSON.parse(JSON.stringify(otherUrl[0].ids)),originalRef.ids);
const richWindow={location:{origin:"https://fixture.invalid"}};
vm.runInNewContext(r,{URL,document,window:richWindow});
const rich=richWindow.Chat2APISafeRenderer;
for(const part of [{type:"citation",id:"turn0search1",url:originalRef.url},
                   {type:"citation",url:originalRef.url}]){
  const main=node("main");rich.renderRichBlocks(main,[part],[...msg.references,conflicting].filter(x=>x!==conflicting||
    part.id===undefined));
  assert.equal(main.children[0].children[0].className,"inline-citation");
  assert.equal(main.children[0].children[0].href,originalRef.url);
}
const mismatch=node("main");
rich.renderRichBlocks(mismatch,[{type:"citation",id:"turn0search1",url:"https://docs.example.org/other"}],msg.references);
assert.equal(mismatch.children[0].children[0].textContent,"引用链接（未验证）：");
"""
    result = subprocess.run(["node", "-e", script], cwd=Path(__file__).resolve().parents[1],
                            input=json.dumps(response), text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def _late_terminal_preview_fixture(tmp_path, monkeypatch):
    """Actual owner recovery reads with and without the terminal journal available."""
    import asyncio
    from app.web_chat_event_journal_v1 import WebChatEventJournal

    prefix = "Received A😀"
    full = prefix + " B"
    fallback = "Fixture request failed"
    journal = WebChatEventJournal(tmp_path)
    asyncio.run(journal.open())
    asyncio.run(journal.append_worker_event(REQUEST_ID, OWNER_KEY, {"type": "chat.delta", "delta": full}))
    asyncio.run(journal.append_terminal(REQUEST_ID, OWNER_KEY, "error", "fixture"))
    app, _, _ = make_fixture()
    app.state.web_chat_event_journal = journal
    app.state.broker.requests.clear()
    row = app.state.telemetry.get_archived(REQUEST_ID)
    row.update(status="error", response_text_provisional=prefix,
               web_chat_fallback_available=True, web_chat_fallback_text=fallback)
    path = f"/api/user/chat/requests/{REQUEST_ID}/recovery"

    async def unavailable_snapshot(*args):
        raise OSError("isolated transient journal read failure")

    with TestClient(app) as client:
        client.cookies.set(USER_SESSION_COOKIE, "other")
        assert client.get(path).status_code == 404
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        with monkeypatch.context() as mp:
            mp.setattr(journal, "snapshot", unavailable_snapshot)
            short_response = client.get(path)
        full_response = client.get(path)
    assert short_response.status_code == full_response.status_code == 200
    short, long = short_response.json(), full_response.json()
    for payload, expected in ((short, prefix), (long, full)):
        assert payload["request_id"] == REQUEST_ID and payload["status"] == "error"
        assert payload["terminal"] is True and payload["response_text_available"] is False
        assert payload["partial_text"] == expected and payload["partial_text_unverified"] is True
        assert payload["fallback_text"] == fallback
    assert asyncio.run(journal.snapshot(REQUEST_ID, OWNER_KEY))["terminal_status"] == "error"
    return short, long


def test_late_terminal_read_with_journal_unavailable_does_not_shrink_saved_preview(tmp_path, monkeypatch):
    """Two owner GETs can race: the older read lacks a durable journal suffix."""
    import json
    import shutil
    import subprocess
    from pathlib import Path

    if not shutil.which("node"):
        pytest.skip("Node.js required")
    short, long = _late_terminal_preview_fixture(tmp_path, monkeypatch)
    script = r"""
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const fixture=JSON.parse(fs.readFileSync(0,"utf8"));
const source=fs.readFileSync("app/chat_client_v1.js","utf8");
const slice=(a,b)=>source.slice(source.indexOf(a),source.indexOf(b,source.indexOf(a)));
const reply={id:"reply",role:"assistant",requestId:fixture.long.request_id,
  pending:false,recoveryStatus:"error",content:fixture.long.fallback_text};
const conversation={id:"conversation",messages:[reply]};
const state={user:{user_id:"owner"},storageKey:"owner-history",conversations:[conversation]};
const data=new Map(),calls=[],notices=[];
let releaseOld, renders=0, saves=0;
const doc={createElement(tag){return {tag,children:[],style:{},disabled:false,
  appendChild(node){this.children.push(node)},append(...nodes){this.children.push(...nodes)},
  addEventListener(_event,fn){this.click=fn}}}};
const api=vm.runInNewContext(
  slice("  const previewCacheKey =", "  function consumeNativeSseFrame(")
  +slice("  async function reconcileServerFallbackTerminal(", "  function recoveryStatusLabel(")
  +"\n({interruptedTextCache,rememberFailedRecoveryPreview,renderFailedRecoveryPreview,reconcileServerFallbackTerminal})",
  {state,document:doc,window:{},AbortController,setTimeout,clearTimeout,
    sessionStorage:{getItem:k=>data.get(k)||null,setItem:(k,v)=>data.set(k,v),removeItem:k=>data.delete(k)},
    currentConversation:()=>conversation,renderMessages:()=>renders++,saveHistory:()=>saves++,
    limitAssistantText:v=>v,toast:m=>notices.push(m),
    fetch:(url,options)=>{
      calls.push([url,options.method,options.credentials,options.cache]);
      if(calls.length===1)return new Promise(resolve=>{
        releaseOld=()=>resolve({ok:true,json:async()=>fixture.short});
      });
      return Promise.resolve({ok:true,json:async()=>fixture.long});
    }});
(async()=>{
  // The older fallback reconciliation got a valid terminal row while
  // journal reading was unavailable. The independent manual owner read
  // returns first, and has the exact longer persisted preview.
  const waiting=api.reconcileServerFallbackTerminal(conversation,reply);
  const button=api.renderFailedRecoveryPreview(conversation,reply).children[0];
  await button.click();
  assert.equal(api.interruptedTextCache("read-worker",conversation.id,reply.requestId),fixture.long.partial_text);
  api.interruptedTextCache("save",conversation.id,reply.requestId,{tag:"p",text:"independent native preview"});
  const beforeStale=JSON.parse(data.get("chat2api.interrupted.text.v1")).find(row=>row.source==="worker-journal");
  releaseOld();
  await waiting;
  assert.equal(api.interruptedTextCache("read-worker",conversation.id,reply.requestId),
    fixture.long.partial_text,"late same-request exact prefix must not erase already saved journal text");
  assert.equal(api.interruptedTextCache("read",conversation.id,reply.requestId),"independent native preview");
  assert.deepEqual(JSON.parse(data.get("chat2api.interrupted.text.v1")).find(row=>row.source==="worker-journal"),
    beforeStale,"a stale shorter prefix must not rewrite or refresh an existing checkpoint");
  assert.equal(reply.content,fixture.long.fallback_text);
  assert.equal(reply.recoveryStatus,"error");
  assert.equal(reply.pending,false);
  assert.deepEqual(notices,[]);
  const endpoint="/api/user/chat/requests/"+reply.requestId+"/recovery";
  assert.deepEqual(calls,[[endpoint,"GET","same-origin","no-store"],[endpoint,"GET","same-origin","no-store"]]);
  // Controls: another valid longer checkpoint progresses; a divergent
  // representation is not joined/guessed; a different owner or request has
  // no access to the saved preview.
  const save=text=>api.rememberFailedRecoveryPreview(conversation,reply,
    {...fixture.long,partial_text:text},"owner","owner-history");
  assert.equal(save(fixture.long.partial_text+" C"),true);
  assert.equal(api.interruptedTextCache("read-worker",conversation.id,reply.requestId),fixture.long.partial_text+" C");
  assert.equal(save("Different unverified representation"),true);
  assert.equal(api.interruptedTextCache("read-worker",conversation.id,reply.requestId),"Different unverified representation");
  assert.equal(api.rememberFailedRecoveryPreview(conversation,reply,
    {...fixture.short,request_id:"req_other_fixture"},"owner","owner-history"),false);
  assert.equal(api.interruptedTextCache("read-worker",conversation.id,"req_other_fixture"),"");
  state.user={user_id:"other"};
  assert.equal(api.interruptedTextCache("read-worker",conversation.id,reply.requestId),"");
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", script], cwd=Path(__file__).resolve().parents[1],
                            input=json.dumps({"short": short, "long": long}), text=True,
                            capture_output=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def test_late_terminal_preview_survives_real_browser_reload(tmp_path, monkeypatch):
    """The actual failed-preview button and fallback reconciliation race in a browser."""
    import json
    from pathlib import Path
    from playwright.sync_api import sync_playwright

    short, long = _late_terminal_preview_fixture(tmp_path, monkeypatch)
    root = Path(__file__).resolve().parents[1] / "app"
    client = (root / "chat_client_v1.js").read_text(encoding="utf-8")

    def extract(start, end):
        return client[client.index(start):client.index(end)]

    source = (extract("  const previewCacheKey =", "  function consumeNativeSseFrame(") +
              extract("  async function reconcileServerFallbackTerminal(", "  function recoveryStatusLabel("))
    bootstrap = r"""({source,fixture})=>{
      const reply={id:"reply",role:"assistant",requestId:fixture.request_id,
        pending:false,recoveryStatus:"error",content:fixture.fallback_text};
      const conversation={id:"conversation",messages:[reply]};
      const state={user:{user_id:"owner"},storageKey:"owner-history",conversations:[conversation]};
      const notices=[];
      let waiting=null;
      window.fixture=Function("state","conversation","reply","toast",source+`
        function currentConversation(){return conversation;}
        function limitAssistantText(value){return value;}
        function saveHistory(){}
        function renderMessages(){
          document.getElementById("fallback").textContent=reply.content;
          const host=document.getElementById("preview");
          const area=renderFailedRecoveryPreview(conversation,reply);
          host.replaceChildren(...(area?[area]:[]));
        }
        function inspect(){
          const rows=JSON.parse(sessionStorage.getItem(previewCacheKey)||"[]");
          const checkpoint=rows.find(row=>row.source==="worker-journal"&&row.owner===state.user.user_id);
          return {status:reply.recoveryStatus,pending:reply.pending,content:reply.content,
            worker:interruptedTextCache("read-worker",conversation.id,reply.requestId),
            native:interruptedTextCache("read",conversation.id,reply.requestId),
            checkpoint:checkpoint||null,links:document.querySelectorAll("#preview a").length,
            buttons:document.querySelectorAll("#preview button").length,
            text:document.getElementById("preview").textContent};
        }
        renderMessages();
        return {begin:()=>reconcileServerFallbackTerminal(conversation,reply),
          addNative:()=>interruptedTextCache("save",conversation.id,reply.requestId,
            {tag:"p",text:"independent native preview"}),inspect,
          changeOwner:()=>{state.user={user_id:"other"};state.storageKey="other-history";renderMessages();}};
      `)(state,conversation,reply,msg=>notices.push(msg));
      window.fixture.start=()=>{waiting=window.fixture.begin();};
      window.fixture.wait=()=>waiting;
      window.fixture.notices=()=>notices;
    }"""
    origin = "https://webchat-terminal-preview-fixture.invalid"
    endpoint = origin + f"/api/user/chat/requests/{REQUEST_ID}/recovery"
    html = '<main><div id="fallback"></div><div id="preview"></div></main>'
    with sync_playwright() as playwright:
        for engine_name in ("chromium", "firefox", "webkit"):
            browser = getattr(playwright, engine_name).launch(
                headless=True, args=["--no-sandbox"] if engine_name == "chromium" else [],
            )
            try:
                context = browser.new_context()
                try:
                    page = context.new_page()
                    calls, delayed, unexpected = [], [], []

                    def route_fixture(route):
                        req = route.request
                        if req.url == origin + "/" and req.is_navigation_request():
                            return route.fulfill(status=200, content_type="text/html", body=html)
                        if req.url != endpoint or req.method != "GET":
                            unexpected.append((req.method, req.url))
                            return route.abort()
                        calls.append((req.method, req.url))
                        if len(calls) == 1:
                            delayed.append(route)
                            return
                        if len(calls) == 2:
                            return route.fulfill(status=200, content_type="application/json", body=json.dumps(long))
                        return route.abort()

                    page.route("**/*", route_fixture)
                    page.goto(origin + "/")
                    page.add_script_tag(path=str(root / "chat_renderer_v2.js"))
                    args = {"source": source, "fixture": long}
                    page.evaluate(bootstrap, args)
                    with page.expect_request(lambda req: req.url == endpoint):
                        page.evaluate("window.fixture.start()")
                    page.get_by_role("button", name="查看已保存的未完成正文").click()
                    page.get_by_text(long["partial_text"], exact=True).wait_for()
                    page.evaluate("window.fixture.addNative()")
                    before = page.evaluate("window.fixture.inspect()")
                    assert before["worker"] == long["partial_text"] and before["buttons"] == 0
                    assert before["native"] == "independent native preview"
                    assert len(delayed) == 1
                    delayed[0].fulfill(status=200, content_type="application/json", body=json.dumps(short))
                    page.evaluate("window.fixture.wait()")
                    after = page.evaluate("window.fixture.inspect()")
                    assert after == before, (engine_name, after, before)
                    assert after["status"] == "error" and after["pending"] is False
                    assert after["content"] == long["fallback_text"]
                    assert "未确认完整" in after["text"] and long["partial_text"] in after["text"]
                    assert after["links"] == 0
                    assert page.evaluate("window.fixture.notices()") == []
                    page.reload()
                    page.add_script_tag(path=str(root / "chat_renderer_v2.js"))
                    page.evaluate(bootstrap, args)
                    assert page.evaluate("window.fixture.inspect()") == before, engine_name
                    page.evaluate("window.fixture.changeOwner()")
                    other = page.evaluate("window.fixture.inspect()")
                    assert other["worker"] == other["native"] == "" and other["checkpoint"] is None
                    assert long["partial_text"] not in other["text"] and other["buttons"] == 1
                    assert calls == [("GET", endpoint), ("GET", endpoint)], (engine_name, calls)
                    assert unexpected == [], (engine_name, unexpected)
                finally:
                    context.close()
            finally:
                browser.close()


@pytest.mark.parametrize("status,compacted,mode", [
    ("running", True, True), ("recovering", True, True), ("recovering", False, True),
    ("running", True, False), ("recovering", True, False), ("recovering", False, False),
])
@pytest.mark.parametrize("archive", ["durable partial 😀 archived suffix", "durable"])
def test_replay_matches_get_for_existing_archive_checkpoint(tmp_path, monkeypatch, status, compacted, mode, archive):
    """Actual retained SQLite frames shouldn't hide a longer owner checkpoint."""
    import asyncio
    import json
    from fastapi import Request, Response
    import app.web_chat_event_journal_v1 as journal_module

    if compacted:
        monkeypatch.setattr(journal_module, "_MAX_EVENTS_PER_REQUEST", 1)
    journal = journal_module.WebChatEventJournal(tmp_path)
    asyncio.run(journal.open())
    first = asyncio.run(journal.append_worker_event(
        REQUEST_ID, OWNER_KEY, {"type": "chat.delta", "delta": "durable "},
    ))
    last = asyncio.run(journal.append_worker_event(
        REQUEST_ID, OWNER_KEY, {"type": "chat.delta", "delta": "partial"},
    ))
    page = asyncio.run(journal.events_after(REQUEST_ID, OWNER_KEY, 0))
    assert (page["first_event_id"] == last) is compacted
    assert first < last
    app, _, _ = make_fixture()
    app.state.web_chat_event_journal = journal
    row = app.state.telemetry.get_archived(REQUEST_ID)
    row.update(status=status, web_chat_mode=mode, response_text_provisional=archive,
               response_text_provisional_unverified=True,
               response_text="not available as a formal response")
    app.state.telemetry.get = app.state.telemetry.get_archived
    if status == "recovering":
        app.state.broker.requests.clear()
    base = f"/api/user/chat/requests/{REQUEST_ID}"
    with TestClient(app) as client:
        client.cookies.set(USER_SESSION_COOKIE, "other")
        assert client.get(base + "/recovery").status_code == 404
        assert client.get(base + "/events").status_code == 404
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        active = client.get(base + "/recovery")
        assert active.status_code == 200
        eligible = status == "recovering" or mode
        expected = max(archive, "durable partial", key=len) if eligible else "durable partial"
        if eligible:
            assert active.json()["partial_text"] == expected
            assert active.json()["partial_text_unverified"] is True
        else:
            assert not active.json().get("partial_text")
        assert active.json()["response_text"] == ""
        assert active.json()["response_text_available"] is False
        assert active.json()["terminal"] is False

    endpoint = next(route.endpoint for route in app.routes
                    if getattr(route, "path", None) == "/api/user/chat/requests/{request_id}/events")

    async def first_frame():
        request = Request({"type": "http", "method": "GET", "path": base + "/events",
            "headers": [(b"cookie", f"{USER_SESSION_COOKIE}=owner".encode())], "app": app})
        stream = await endpoint(REQUEST_ID, request, Response(), after=0, last_event_id=None)
        try:
            return await anext(stream.body_iterator)
        finally:
            await stream.body_iterator.aclose()

    frame = asyncio.run(first_frame())
    event = "replay.reset" if compacted else "recovery.partial.snapshot"
    assert f"id: {last - 1 if compacted else first}\nevent: {event}" in frame
    body = json.loads(next(line[6:] for line in frame.splitlines() if line.startswith("data: ")))
    assert body["partial_text_unverified"] is True
    assert body["partial_text"] == expected
    assert "response_text" not in body and body.get("terminal") is not True
    assert row["status"] == status
    assert asyncio.run(journal.snapshot(REQUEST_ID, OWNER_KEY))["terminal_status"] == ""


def _failed_terminal_timing_fixture(tmp_path, monkeypatch, transport, status, *, server_fallback=True):
    """Recovering a failed turn preserves actual persisted request times, not reconnect time."""
    import asyncio
    import json
    import app.telemetry as telemetry_module
    import app.web_chat_event_journal_v1 as journal_module

    # Both persistence authorities are real: a private temporary telemetry
    # archive and the durable SQLite journal. Only account and Broker state
    # are isolated; no model request or external service is involved.
    if transport == "compacted":
        monkeypatch.setattr(journal_module, "_MAX_EVENTS_PER_REQUEST", 1)
    journal = journal_module.WebChatEventJournal(tmp_path)
    asyncio.run(journal.open())
    telemetry = telemetry_module.TelemetryStore(tmp_path)
    start = "2027-01-02T10:00:00.000+08:00"
    finish = "2027-01-02T10:00:37.000+08:00"
    monkeypatch.setattr(telemetry_module, "utc_now", lambda: start)
    asyncio.run(telemetry.upsert({
        "request_id": REQUEST_ID, "api_key_id": OWNER_KEY, "status": "running",
        "web_chat_mode": True, "response_text": "", "response_text_available": False,
    }))
    asyncio.run(journal.append_worker_event(
        REQUEST_ID, OWNER_KEY, {"type": "chat.delta", "delta": "received partial 😀"},
    ))
    lost = transport.startswith("lost_")
    if transport != "lost_replay":
        asyncio.run(journal.append_terminal(REQUEST_ID, OWNER_KEY, status, "fixture failure"))
    monkeypatch.setattr(telemetry_module, "utc_now", lambda: finish)
    if not lost:
        asyncio.run(telemetry.upsert({
            "request_id": REQUEST_ID, "status": status,
            "response_text": "received partial 😀" if server_fallback else "",
            "response_text_available": False,
            **({"web_chat_fallback_text": "system notice", "web_chat_fallback_available": True}
               if server_fallback else {"response_text_provisional": "received partial 😀",
                                        "response_text_provisional_unverified": True}),
        }))
    app, _, _ = make_fixture()
    app.state.broker.requests.clear()
    app.state.telemetry = telemetry
    app.state.web_chat_event_journal = journal
    base = f"/api/user/chat/requests/{REQUEST_ID}"
    event = None
    with TestClient(app) as client:
        client.cookies.set(USER_SESSION_COOKIE, "other")
        assert client.get(base + "/recovery").status_code == 404
        assert client.get(base + "/events").status_code == 404
        assert telemetry.get_archived(REQUEST_ID)["status"] == ("running" if lost else status)
        client.cookies.set(USER_SESSION_COOKIE, "owner")
        if transport == "lost_get":
            initial = client.get(base + "/recovery")
            assert initial.status_code == 200
            body = initial.json()
        else:
            cursor = (asyncio.run(journal.snapshot(REQUEST_ID, OWNER_KEY))["last_event_id"]
                      if transport == "tail" else 0)
            initial = client.get(base + f"/events?after={cursor}")
            assert initial.status_code == 200
            frames = [dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
                      for block in initial.text.strip().split("\n\n")]
            last = frames[-1]
            event = last["event"]
            assert event == ("recovery.stalled" if transport == "lost_replay" else
                             "replay.reset" if transport == "compacted" else
                             "recovery.terminal" if transport == "tail" else "delivery." + status)
            body = json.loads(last["data"])
        # Compare the very first terminal delivery with the exact later GET
        # after the real persisted failure. Later reconnect must not change
        # the actual error, body provenance or timestamp.
        monkeypatch.setattr(telemetry_module, "utc_now", lambda: "2027-01-02T10:10:00+08:00")
        subsequent = client.get(base + "/recovery").json()
        assert subsequent["status"] == body["status"] == status
        assert subsequent["terminal"] is True and subsequent["response_text_available"] is False
        assert subsequent["partial_text"] == body["partial_text"] == "received partial 😀"
        assert body["partial_text_unverified"] is True
        if not lost:
            assert body["fallback_text_available"] is server_fallback
            if server_fallback:
                assert body["fallback_text"] == "system notice"
        assert subsequent["started_at"] == start and subsequent["finished_at"] == finish
        assert body.get("started_at") == subsequent["started_at"]
        assert body.get("finished_at") == subsequent["finished_at"]
        if event is None:
            assert body["updated_at"] == subsequent["updated_at"]
        assert telemetry.get_archived(REQUEST_ID)["finished_at"] == finish
        assert not app.state.broker.requests

    return {"requestId": REQUEST_ID, "status": status, "event": event,
            "cursor": cursor if event else 0, "body": initial.text,
            "start": start, "finish": finish, "fallback": subsequent.get("fallback_text"),
            "partial": subsequent["partial_text"], "recovery": subsequent}


@pytest.mark.parametrize("transport,status", [
    ("lost_get", "stalled"), ("lost_replay", "stalled"),
    ("normal", "error"), ("compacted", "error"), ("tail", "error"),
    ("normal", "cancelled"), ("compacted", "cancelled"), ("tail", "cancelled"),
    ("normal", "stalled"), ("compacted", "stalled"), ("tail", "stalled"),
])
def test_failed_terminal_transports_preserve_durable_request_timing(tmp_path, monkeypatch, transport, status):
    import json
    import shutil
    import subprocess
    from pathlib import Path

    fixture = _failed_terminal_timing_fixture(tmp_path, monkeypatch, transport, status)
    if shutil.which("node"):
        # The actual JS recovery controller must carry the archived timestamps
        # to recoverPendingMessage, which uses them for the message duration.
        script = r"""
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const fixture=JSON.parse(fs.readFileSync(0,"utf8"));
const api=vm.runInNewContext(fs.readFileSync("app/chat_stream_recovery_v1.js","utf8")+
  "\nwindow.Chat2APIStreamRecoveryV1",{window:{},AbortController,TextDecoder,setTimeout,clearTimeout});
(async()=>{
  const calls=[];
  const controller=api.create({maxDurationMs:3000,fetcher:async(url,options)=>{
    calls.push([url,options.method,options.credentials]);
    return new Response(fixture.body,{status:200});
  }});
  const record={request_id:fixture.requestId,assistant_message_id:"fixture_message"};
  const result=fixture.event?await controller.replay(record,fixture.cursor):await controller.resume(record);
  assert.equal(result.status,fixture.status);
  assert.equal(result.terminal,true);
  assert.equal(result.started_at,fixture.start);
  assert.equal(result.finished_at,fixture.finish);
  assert.equal(Date.parse(result.finished_at)-Date.parse(result.started_at),37000);
  assert.equal(calls.length,1);
  assert.ok(calls[0][0].includes(fixture.requestId)&&calls[0][1]==="GET"&&calls[0][2]==="same-origin");
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        result = subprocess.run(["node", "-e", script], cwd=Path(__file__).resolve().parents[1],
            input=json.dumps(fixture),
            text=True, capture_output=True, timeout=15)
        assert result.returncode == 0, result.stdout + result.stderr


def test_failed_request_duration_survives_browser_reload(tmp_path, monkeypatch):
    """Replay and direct SSE fallback use durable owner timing in all three browsers."""
    from pathlib import Path
    from playwright.sync_api import sync_playwright

    root = Path(__file__).resolve().parents[1] / "app"
    client = (root / "chat_client_v1.js").read_text(encoding="utf-8")

    def extract(start, end):
        return client[client.index(start):client.index(end)]

    constants = "\n".join(next(line for line in client.splitlines() if line.startswith("  const " + name + " ="))
                          for name in ("MAX_CONVERSATIONS", "MAX_MESSAGES", "MAX_LOCAL_MESSAGES",
                                       "MAX_LOCAL_HISTORY_CHARS", "MAX_LOCAL_MESSAGE_CHARS",
                                       "MAX_ASSISTANT_MESSAGE_CHARS", "MAX_USER_MESSAGE_CHARS",
                                       "LOCAL_TRUNCATION_NOTICE", "ASSISTANT_TRUNCATION_NOTICE"))
    source = "\n".join([
        constants,
        extract("  function id(", "  const CLIENT_DIAGNOSTIC_DETAIL_KEYS"),
        extract("  function limitAssistantText(", "  async function syncServerConversations("),
        extract("  function appendDelta(", "  function recoveryStatusLabel("),
        extract("  function recoveryStatusLabel(", "  function assistantMessageForRequest("),
        extract("  function appendTabInterruptedPreview(", "  function syncSidebarNav("),
        extract("  const previewCacheKey =", "  function consumeNativeSseFrame("),
    ])
    exercise = r"""async ({source,fixture,reload})=>{
      const state={user:{user_id:"owner"},storageKey:"fixture-owner-history",selectedModel:"fixture",
        activeConversationId:"conversation",conversations:[],dirtyConversationIds:new Set(),
        outboxEntries:new Map(),recoveryInFlight:new Set(),streaming:false,forceScrollToBottom:false};
      const realRecovery=window.Chat2APIStreamRecoveryV1;
      const recoveryWindow={crypto:window.crypto,location:window.location,
        Chat2APISafeRenderer:window.Chat2APISafeRenderer,
        Chat2APIStreamRecoveryV1:{create:options=>realRecovery.create({...options,
          pollIntervalMs:250,maxDurationMs:10000})}};
      const api=Function("state","window","toast",source+`
        function currentConversation(){return state.conversations[0];}
        function $(id){return document.getElementById(id);}
        function shouldAutoScroll(){return false;}
        function showOnly(){}
        function nativeSnapshotForMessage(){return null;}
        function nativePlaybackOptions(){return null;}
        function createThinkingSummaryNode(){return null;}
        function buildPluginResumeEvidence(){return [];}
        function reconcileMessageArticles(root,articles){root.replaceChildren(...articles);}
        function ensureNativeSnapshotObserver(){return null;}
        function observeNativeSnapshotArticle(){}
        function hydrateNativeSnapshotsNearViewport(){}
        function bindNativeSnapshotScrollPruning(){}
        function pruneActiveNativeSnapshots(){}
        function nativeSnapshotCanDeferLayout(){return false;}
        function nativeSnapshotCanEvict(){return false;}
        function submitNativeInteraction(){throw Error("unexpected interaction");}
        function resizeComposer(){}
        function saveHistory(){persistHistorySnapshot();}
        return {loadHistory,recoverPendingMessage,reconcileServerFallbackTerminal,renderMessages,interruptedTextCache};
      `)(state,recoveryWindow,msg=>{throw Error("unexpected warning "+msg);});
      if(reload)state.conversations=api.loadHistory();
      else state.conversations=[{id:"conversation",updatedAt:"2027-01-02T02:10:00Z",
        messages:[{id:"message_fixture_550",role:"assistant",requestId:fixture.requestId,
          createdAt:"2027-01-02T02:10:00Z", startedAt:"2027-01-02T02:10:00Z",
          content:fixture.direct?fixture.fallback:"",pending:!fixture.direct,
          recoveryStatus:fixture.direct?"error":"recovering",lastEventId:0,
          ...(fixture.direct?{finishedAt:"2027-01-02T02:10:01Z"}:{})}]}];
      const row=state.conversations[0],reply=row.messages[0];
      let result;
      if(reload)result={status:reply.recoveryStatus};
      else if(fixture.direct){
        await api.reconcileServerFallbackTerminal(row,reply);
        result={status:reply.recoveryStatus};
      }else result=await api.recoverPendingMessage(row,reply);
      api.renderMessages();
      const saved=JSON.parse(localStorage.getItem(state.storageKey))[0].messages[0];
      const body=document.querySelector(".message-body");
      const header=document.querySelector(".message-time");
      const preview=[...document.querySelectorAll(".native-interrupted-preview")]
        .find(el=>el.textContent.includes(fixture.partial));
      return {id:reply.requestId,pending:reply.pending,status:result.status,body:reply.content,
        started:reply.startedAt,finished:reply.finishedAt,
        header:header.textContent,headerTitle:header.title,
        label:document.querySelector(".recovery-status").textContent,
        saved:saved.startedAt===reply.startedAt&&saved.finishedAt===reply.finishedAt&&
          saved.requestId===reply.requestId&&saved.recoveryStatus===reply.recoveryStatus&&saved.content===reply.content,
        worker:api.interruptedTextCache("read-worker",row.id,reply.requestId),
        preview:preview?.textContent||"",fallbackVisible:body.textContent.includes(fixture.fallback),
        links:document.querySelectorAll(".message-body a,.native-interrupted-preview a").length,
        verified:body.hasAttribute("data-chat2api-native-render-finality"),
        inFlight:state.recoveryInFlight.size};
    }"""
    fixtures = {"normal": _failed_terminal_timing_fixture(tmp_path / "normal", monkeypatch, "normal", "stalled")}
    for status in ("error", "stalled", "cancelled"):
        kind = "fallback_" + status
        fixtures[kind] = {**_failed_terminal_timing_fixture(tmp_path / kind, monkeypatch, "normal", status),
                          "direct": True}
    # Compaction changes the module limit; build the ordinary fixtures first.
    fixtures["compacted"] = _failed_terminal_timing_fixture(tmp_path / "compacted", monkeypatch, "compacted", "stalled")
    origin = "https://webchat-failed-timing-fixture.invalid"
    base = origin + f"/api/user/chat/requests/{REQUEST_ID}"
    with sync_playwright() as playwright:
        for engine_name in ("chromium", "firefox", "webkit"):
            browser = getattr(playwright, engine_name).launch(
                headless=True, args=["--no-sandbox"] if engine_name == "chromium" else [],
            )
            try:
                for kind, fixture in fixtures.items():
                    context = browser.new_context()
                    try:
                        page = context.new_page()
                        calls, unexpected = [], []

                        def route_fixture(route):
                            req = route.request
                            if req.url == origin + "/" and req.is_navigation_request():
                                return route.fulfill(status=200, content_type="text/html",
                                    body='<main id="chatScreen"><section id="messages"></section></main>')
                            if fixture.get("direct") and req.method == "GET" and req.url == base + "/recovery":
                                import json
                                calls.append((req.method, req.url))
                                return route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps(fixture["recovery"]))
                            if not fixture.get("direct") and req.method == "GET" and req.url == base + "/events?after=0":
                                calls.append((req.method, req.url))
                                return route.fulfill(status=200, content_type="text/event-stream", body=fixture["body"])
                            unexpected.append((req.method, req.url))
                            return route.abort()

                        page.route("**/*", route_fixture)
                        page.goto(origin + "/")
                        for name in ("chat_stream_recovery_v1.js", "chat_renderer_v2.js"):
                            page.add_script_tag(path=str(root / name))
                        args = {"source": source, "fixture": fixture, "reload": False}
                        recovered = page.evaluate(exercise, args)
                        assert recovered["header"] == "思考了 37s 2027-01-02 10:00", (engine_name, kind, recovered)
                        assert recovered["id"] == REQUEST_ID and recovered["pending"] is False
                        assert recovered["status"] == fixture["status"]
                        assert recovered["label"] == {"error": "请求失败", "stalled": "请求停滞",
                                                      "cancelled": "已取消"}[fixture["status"]]
                        assert recovered["started"] == fixture["start"] and recovered["finished"] == fixture["finish"]
                        assert recovered["saved"] and recovered["body"] == fixture["fallback"]
                        assert recovered["worker"] == fixture["partial"] and recovered["fallbackVisible"]
                        assert "未确认完整" in recovered["preview"] and fixture["partial"] in recovered["preview"]
                        assert recovered["links"] == 0 and not recovered["verified"] and recovered["inFlight"] == 0
                        page.reload()
                        for name in ("chat_stream_recovery_v1.js", "chat_renderer_v2.js"):
                            page.add_script_tag(path=str(root / name))
                        assert page.evaluate(exercise, {**args, "reload": True}) == recovered, (engine_name, kind)
                        assert calls == [("GET", base + ("/recovery" if fixture.get("direct") else "/events?after=0"))]
                        assert unexpected == []
                    finally:
                        context.close()
            finally:
                browser.close()


@pytest.mark.parametrize("status", ["error", "stalled", "cancelled"])
def test_fallback_send_reconciles_actual_owner_archive_timing(tmp_path, monkeypatch, status):
    """The first SSE fallback and later owner GET must use the same durable times."""
    import json
    import os
    import shutil
    import subprocess
    from pathlib import Path

    if not shutil.which("node"):
        pytest.skip("Node.js required for real client send/reconcile path")
    fixture = _failed_terminal_timing_fixture(tmp_path, monkeypatch, "normal", status)
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", str(root / "tests/web_chat_fallback_terminal_reconciliation_v1.mjs")],
        cwd=root, env={**os.environ, "CHAT2API_TEST_FALLBACK_ARCHIVE": json.dumps(fixture["recovery"])},
        text=True, capture_output=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_explicit_sse_error_recovers_actual_owner_archive(tmp_path, monkeypatch):
    """A real failed owner record without server fallback remains recoverable after SSE error."""
    import json
    import os
    import shutil
    import subprocess
    from pathlib import Path

    if not shutil.which("node"):
        pytest.skip("Node.js required for actual Web Chat send path")
    fixture = _failed_terminal_timing_fixture(tmp_path, monkeypatch, "normal", "error",
                                              server_fallback=False)
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", str(root / "tests/web_chat_fallback_terminal_reconciliation_v1.mjs")],
        cwd=root, env={**os.environ, "CHAT2API_TEST_EXPLICIT_ERROR_ARCHIVE": json.dumps(fixture["recovery"])},
        text=True, capture_output=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
