import asyncio

from app.telemetry import TelemetryStore


def test_restart_recovery_survives_display_eviction(tmp_path):
    async def run():
        before = TelemetryStore(tmp_path, max_items=1)
        await before.upsert({"request_id": "old-running", "api_key_id": "test", "web_chat_mode": True, "status": "running"})
        await before.upsert({"request_id": "old-recovery", "api_key_id": "test", "web_chat_mode": True, "status": "recovering",
                             "diagnostics": {"web_chat_recovery_deadline_at": 1}})
        await before.upsert({"request_id": "new", "status": "completed"})
        store = TelemetryStore(tmp_path, max_items=1)
        await store.load()
        assert store.get("old-running") is None
        assert await store.recover_running_after_restart() == 1
        assert store.get_archived("old-running")["status"] == "recovering"
        assert await store.expire_recovering_after_restart(now=2) == 1
        assert store.get_archived("old-recovery")["status"] == "stalled"
        assert await store.expire_recovering_after_restart(now=2) == 0
        assert store.get_archived("new")["status"] == "completed"
    asyncio.run(run())


def test_durable_expiry_batches_and_preserves_new_deadline(tmp_path):
    async def run():
        store = TelemetryStore(tmp_path, max_items=1)
        def row(request_id, deadline):
            return {"request_id": request_id, "api_key_id": "test", "web_chat_mode": True, "status": "recovering",
                    "diagnostics": {"web_chat_recovery_deadline_at": deadline}}
        for index in range(66):
            await store.upsert(row(str(index), 1))

        class Journal:
            async def snapshot(self, request_id, owner):
                if request_id == "0":
                    await store.upsert(row("0", 50))
                return {}
            async def append_terminal(self, request_id, owner, status, error):
                assert request_id != "0"
                assert status == "stalled"

        assert await store.expire_recovering_after_restart(Journal(), now=2, protected_request_ids={"1"}) == 62
        assert await store.expire_recovering_after_restart(now=2, protected_request_ids={"1"}) == 2
        assert await store.expire_recovering_after_restart(now=2, protected_request_ids={"1"}) == 0
        assert await store.expire_recovering_after_restart(now=2) == 1
        current = store.get_archived("0")
        assert current["status"] == "recovering"
        assert current["diagnostics"]["web_chat_recovery_deadline_at"] == 50
    asyncio.run(run())


def test_startup_does_not_count_a_terminal_that_wins_journal_wait(tmp_path):
    async def run():
        store = TelemetryStore(tmp_path, max_items=1)
        row = {"request_id": "old", "api_key_id": "test", "web_chat_mode": True, "status": "running"}
        await store.upsert(row)

        class Journal:
            async def snapshot(self, request_id, owner):
                await store.upsert({**row, "status": "completed", "response_text": "verified"})
                await store.upsert({"request_id": "new", "status": "completed"})
                return {}

        assert await store.recover_running_after_restart(event_journal=Journal()) == 0
        assert store.get("old") is None
        assert store.get_archived("old")["response_text"] == "verified"
        assert store.get_archived("old")["status"] == "completed"
    asyncio.run(run())


def test_recovery_projection_backfills_preexisting_archive_index(tmp_path):
    import sqlite3

    async def run():
        before = TelemetryStore(tmp_path, max_items=1)
        await before.upsert({"request_id": "old", "api_key_id": "test", "web_chat_mode": True, "status": "running"})
        await before.upsert({"request_id": "recent", "status": "completed"})
        assert before.get_archived("old")["status"] == "running"
        # The previous release already indexed the full JSONL, without the
        # recovery projection. Opening that DB must not skip its old rows.
        with sqlite3.connect(before.archive_index.path) as conn:
            conn.execute("DROP TABLE archive_recovery")
            conn.execute("DROP TABLE archive_recovery_initialized")
        recovered = TelemetryStore(tmp_path, max_items=1)
        await recovered.load()
        assert await recovered.recover_running_after_restart() == 1
        assert recovered.get_archived("old")["status"] == "recovering"
    asyncio.run(run())


def test_evicted_completion_keeps_worker_scope_and_expiry_fence(tmp_path):
    from app.web_chat_terminal_replay_v1 import is_replayed_mode1_terminal

    async def run():
        store = TelemetryStore(tmp_path, max_items=1)
        row = {"request_id": "old", "api_key_id": "test", "client_id": "worker-a", "web_chat_mode": True,
               "status": "recovering", "diagnostics": {"web_chat_recovery_deadline_at": 1}}
        await store.upsert(row)
        await store.upsert({"request_id": "new", "status": "completed"})
        assert store.get("old") is None
        recovered = store._read_durable_restart_row("old")
        message = {"type": "chat.completed", "diagnostics": {
            "worker_transport_replayed": True, "worker_transport_recovery": "transport-outbox-v47",
        }}
        assert is_replayed_mode1_terminal(recovered, message, "worker-a")
        assert not is_replayed_mode1_terminal(recovered, message, "worker-other")
        assert not is_replayed_mode1_terminal({**recovered, "api_key_id": "master"}, message, "worker-a")
        assert await store.expire_recovering_after_restart(now=2, protected_request_ids={"old"}) == 0
        assert store._read_durable_restart_row("old") == recovered
        await store.upsert({**row, "status": "completed", "response_text": "verified"})
        assert await store.expire_recovering_after_restart(now=2) == 0
        assert store.get_archived("old")["response_text"] == "verified"
    asyncio.run(run())


def test_composed_entry_evicted_outbox_completion(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    script = r"""
from collections import deque
import time
from app.entry import app
from fastapi.testclient import TestClient

telemetry = app.state.telemetry
journal = app.state.web_chat_event_journal
master = {"Authorization": "Bearer evicted-replay-master"}

with TestClient(app, base_url="https://testserver", headers={"Origin": "https://testserver"}) as client:
    login = client.post("/api/admin/auth/login", json={"username": "evicted-replay", "password": "evicted-replay-test-password"})
    assert login.status_code == 200, login.text
    def pair(name):
        code = client.post("/api/admin/pairing-codes", headers=master, json={"name": name})
        assert code.status_code == 200, code.text
        r = client.post("/api/extensions/register", headers={"X-Pairing-Code": code.json()["code"]},
                        json={"name": name, "device_id": "profile-" + name[-1], "version": "0.22.415",
                              "metadata": {"platform_os": "win"}})
        assert r.status_code == 200, r.text
        return r.json()["client_id"], r.json()["token"]
    worker_a, token_a = pair("Worker A")
    worker_b, token_b = pair("Worker B")
    r = client.post("/api/admin/keys", headers=master, json={"name": "test-owner"})
    assert r.status_code == 200, r.text
    owner = r.json()["key"]["key_id"]
    other = client.post("/api/admin/keys", headers=master, json={"name": "other-owner"}).json()["key"]["key_id"]
    rid = "req_evicted_replay_1210"
    no_proof = "req_evicted_missing_admission"
    wrong_owner = "req_evicted_master_owner"

    def row(request, key):
        return {"request_id": request, "client_id": worker_a, "api_key_id": key,
                "auth_kind": "managed", "response_id": "resp_" + request, "requested_model": "gpt-5.6",
                "request_type": "web_chat", "web_chat_mode": True, "status": "recovering", "stream": True,
                "prompt_chars": 4, "usage": {"prompt_tokens": 3, "completion_tokens": 0, "total_tokens": 3},
                "diagnostics": {"web_chat_request_recovery": "awaiting-worker-terminal-replay",
                                "web_chat_recovery_deadline_at": time.time()+120}}
    async def seed():
        telemetry.items = deque(telemetry.items, maxlen=1)
        await telemetry.upsert(row(rid, owner))
        await journal.append_worker_event(rid, owner, {"type": "chat.delta", "delta": "partial"})
        await telemetry.upsert({**row(no_proof, owner), "usage": {}})
        await telemetry.upsert(row(wrong_owner, "master"))
        await telemetry.upsert({"request_id": "recent", "status": "completed"})
        assert telemetry.get(rid) is None and telemetry.get(no_proof) is None
    client.portal.call(seed)

    terminal_text = "A synthetic durable terminal response."
    def event(request):
        return {"type": "chat.completed", "request_id": request, "text": terminal_text,
                "diagnostics": {"worker_transport_replayed": True,
                                "worker_transport_recovery": "transport-outbox-v47"}}
    with client.websocket_connect(f"/ws/extensions/{worker_b}?token={token_b}") as ws:
        assert ws.receive_json()["type"] == "server.hello"
        ws.send_json(event(rid))
        assert ws.receive_json()["accepted"] is False
    assert telemetry.get_archived(rid)["status"] == "recovering"
    with client.websocket_connect(f"/ws/extensions/{worker_a}?token={token_a}") as ws:
        assert ws.receive_json()["type"] == "server.hello"
        ws.send_json(event(wrong_owner))
        assert ws.receive_json()["accepted"] is False
        ws.send_json(event(no_proof))
        assert ws.receive_json()["accepted"] is False
        ws.send_json(event(rid))
        ack = ws.receive_json()
        assert ack["accepted"] is True and ack["recovered"] is True, ack
    recovered = telemetry.get_archived(rid)
    assert recovered["status"] == "completed"
    assert recovered["api_key_id"] == owner and recovered["client_id"] == worker_a
    assert recovered["stream"] is True and recovered["response_text"] == terminal_text
    assert recovered["response_text_available"] is True
    assert telemetry.get_archived(no_proof)["status"] == "recovering"
    assert telemetry.get_archived(wrong_owner)["status"] == "recovering"
    assert not client.portal.call(journal.snapshot, no_proof, owner).get("terminal_status")
    snapshot = client.portal.call(journal.snapshot, rid, owner)
    assert snapshot["terminal_status"] == "completed" and snapshot["delivered_text"] == terminal_text
    foreign = client.portal.call(journal.snapshot, rid, other)
    assert not foreign.get("delivered_text") and not foreign.get("terminal_status")
    assert client.portal.call(lambda: telemetry.expire_recovering_after_restart(journal, now=time.time())) == 0
    print("evicted authenticated Worker replay completed")
"""
    env = dict(os.environ, CHAT2API_DATA_DIR=str(tmp_path / "app-entry"),
               CHAT2API_API_KEY="evicted-replay-master", CHAT2API_PAIRING_CODE="evicted-replay-pair",
               CHAT2API_ADMIN_USERNAME="evicted-replay", CHAT2API_ADMIN_PASSWORD="evicted-replay-test-password")
    for key in ("WEB_CONCURRENCY", "UVICORN_WORKERS", "GUNICORN_WORKERS"):
        env.pop(key, None)
    result = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
                            env=env, capture_output=True, text=True, timeout=100)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "evicted authenticated Worker replay completed" in result.stdout


def test_due_recovery_query_uses_both_deadline_bounds(tmp_path):
    from app.request_archive_index import _DUE_RECOVERY_PAGE_SQL

    index = TelemetryStore(tmp_path).archive_index
    conn = index._connect()
    try:
        with conn:
            # Use the actual index schema, but synthetic offsets: the query
            # plan test measures index visits, not reading JSONL payloads.
            future = [(str(i), i, "recovering", 10000 + i) for i in range(10000)]
            conn.executemany("INSERT INTO archive_recovery VALUES(?,?,?,?)", future)
            conn.executemany("INSERT INTO archive_versions VALUES(?,?,?,?)",
                             [(i, str(i), 1, "{}") for i in range(10000)])
        args = (2, float("-inf"), -1, 64)
        plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + _DUE_RECOVERY_PAGE_SQL, args)]
        assert any("archive_recovery_status_deadline_pos" in item and "deadline" in item
                   for item in plan), plan
        assert not any("SCAN " in item or "TEMP B-TREE" in item for item in plan), plan

        operations = 0
        def progress():
            nonlocal operations
            operations += 1
            return 0
        conn.set_progress_handler(progress, 1)
        assert list(conn.execute(_DUE_RECOVERY_PAGE_SQL, args)) == []
        assert operations < 1000, operations
        conn.set_progress_handler(None, 0)
        with conn:
            for offset in range(10000, 10066):
                conn.execute("INSERT INTO archive_recovery VALUES(?,?,?,?)",
                             (str(offset), offset, "recovering", 1 if offset % 2 else 2))
                conn.execute("INSERT INTO archive_versions VALUES(?,?,?,?)",
                             (offset, str(offset), 1, "{}"))
        operations = 0
        conn.set_progress_handler(progress, 1)
        first = list(conn.execute(_DUE_RECOVERY_PAGE_SQL, args))
        assert len(first) == 64
        assert operations < 4000, operations
        cursor = first[-1][:2]
        second = list(conn.execute(_DUE_RECOVERY_PAGE_SQL, (2, *cursor, 64)))
        assert len(second) == 2
        assert len({row[1] for row in first + second}) == 66
    finally:
        conn.close()
