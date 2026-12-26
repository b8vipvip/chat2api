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

        assert await store.expire_recovering_after_restart(Journal(), now=2) == 63
        assert await store.expire_recovering_after_restart(now=2) == 2
        assert await store.expire_recovering_after_restart(now=2) == 0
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
