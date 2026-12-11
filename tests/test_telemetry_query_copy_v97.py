from __future__ import annotations

import asyncio

from app.telemetry import TelemetryStore


def test_query_rows_are_copies_so_list_redaction_cannot_destroy_detail_text(tmp_path) -> None:
    store = TelemetryStore(tmp_path)
    asyncio.run(
        store.upsert(
            {
                "request_id": "req_12345678",
                "status": "completed",
                "final_prompt": "prompt body",
                "response_text": "reply body",
            }
        )
    )

    result = store.query(limit=10)
    row = result["data"][0]
    row.pop("final_prompt")
    row.pop("response_text")

    detail = store.get("req_12345678")
    assert detail is not None
    assert detail["final_prompt"] == "prompt body"
    assert detail["response_text"] == "reply body"


def test_create_only_rejects_duplicate_request_id_without_rewriting_history(tmp_path) -> None:
    from app.telemetry import DuplicateRequestIdentity

    store = TelemetryStore(tmp_path)
    first = asyncio.run(store.upsert({
        "request_id": "req_unique_123456",
        "status": "completed",
        "response_text": "original answer",
    }, create_only=True))

    try:
        asyncio.run(store.upsert({
            "request_id": "req_unique_123456",
            "status": "error",
            "response_text": "replayed request",
        }, create_only=True))
    except DuplicateRequestIdentity:
        pass
    else:
        raise AssertionError("duplicate request identity was accepted")

    assert store.get("req_unique_123456") == first


def test_archive_pagination_survives_cache_eviction_and_restart(tmp_path):
    store = TelemetryStore(tmp_path, max_items=3)
    for index in range(9):
        asyncio.run(store.upsert({
            "request_id": f"req_archive_{index:04d}", "status": "completed",
            "final_prompt": f"prompt {index}", "response_text": f"answer {index}",
        }))
    asyncio.run(store.upsert({"request_id": "req_archive_0008", "status": "completed", "response_text": "latest"}))
    assert len(store.items) == 3
    restarted = TelemetryStore(tmp_path, max_items=3)
    asyncio.run(restarted.load())
    assert len(restarted.items) == 3
    first = restarted.query(limit=4, include_archived=True)
    second = restarted.query(limit=4, offset=4, include_archived=True)
    last = restarted.query(limit=4, offset=8, include_archived=True)
    assert first["total"] == second["total"] == last["total"] == 9
    rows = first["data"] + second["data"] + last["data"]
    assert len({row["request_id"] for row in rows}) == 9
    assert rows[0]["response_text"] == "latest"
    assert restarted.get("req_archive_0000") is None
    assert restarted.get_archived("req_archive_0000")["final_prompt"] == "prompt 0"
    assert restarted.get_many_archived({"req_archive_0000", "req_archive_0008"})["req_archive_0008"]["response_text"] == "latest"
    assert restarted.query(limit=10, q="req_archive_0000", include_archived=True)["total"] == 1
    assert len(restarted.items) == 3



def test_archive_index_snapshot_and_duplicate_identity_after_eviction(tmp_path):
    from app.telemetry import DuplicateRequestIdentity
    import pytest
    store = TelemetryStore(tmp_path, max_items=2)
    for i in range(5):
        asyncio.run(store.upsert({"request_id": f"req_index_{i}", "status": "running"}))
    initial = store.query(limit=2, include_archived=True)
    assert initial["total"] == 5
    token = initial["archive_snapshot"]
    original = (tmp_path / "request_history.jsonl").read_bytes()
    with pytest.raises(DuplicateRequestIdentity):
        asyncio.run(store.upsert({"request_id": "req_index_0", "status": "running"}, create_only=True))
    assert (tmp_path / "request_history.jsonl").read_bytes() == original
    asyncio.run(store.upsert({"request_id": "req_index_0", "status": "completed",
                              "recorded_at": "2000-01-01T00:00:00Z"}))
    asyncio.run(store.upsert({"request_id": "req_index_new", "status": "running"}))
    page = store.query(limit=5, offset=2, include_archived=True, archive_snapshot=token)
    assert page["total"] == 5
    assert [r["request_id"] for r in page["data"]] == ["req_index_2", "req_index_1", "req_index_0"]
    assert page["data"][-1]["status"] == "running"
    assert store.get_archived("req_index_0")["recorded_at"] != "2000-01-01T00:00:00Z"
    restarted = TelemetryStore(tmp_path, max_items=2)
    assert restarted.query(limit=1, include_archived=True)["total"] == 6
    assert restarted.get_archived("req_index_0")["status"] == "completed"
    assert (tmp_path / "request_history_index_v1.sqlite3").is_file()


def test_scanning_archive_does_not_block_lookup_or_catchup(tmp_path):
    import json
    import os
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from app.request_archive_index import RequestArchiveIndex

    path = tmp_path / "archive.jsonl"

    def append(request_id, status):
        with path.open("a", encoding="utf-8") as log:
            log.write(json.dumps({"request_id": request_id, "status": status}) + "\n")

    def new_index():
        return RequestArchiveIndex(path, lambda: os.open(path, os.O_RDONLY), lambda row: row)

    append("first", "running")
    append("second", "running")
    reader = new_index()
    other_index = new_index()  # Independent instance uses the same SQLite file.
    assert reader.query(lambda _: True, 1, 0)[1] == 2
    entered, release = Event(), Event()

    def hold_scan(row):
        entered.set()
        assert release.wait(15), "test did not release the archive reader"
        return row["status"] == "running"

    def catch_up():
        append("third", "running")
        append("first", "completed")
        return other_index.get_many({"first", "third"})

    with ThreadPoolExecutor(max_workers=3) as pool:
        frozen = pool.submit(reader.query, hold_scan, 2, 0)
        try:
            assert entered.wait(5)
            # Test both the in-process reader lock and the writer lock across
            # index instances while the original scan is still blocked.
            direct = pool.submit(reader.get_many, {"second"})
            current = pool.submit(catch_up)
            assert direct.result(timeout=5)["second"]["status"] == "running"
            assert current.result(timeout=5) == {
                "first": {"request_id": "first", "status": "completed"},
                "third": {"request_id": "third", "status": "running"},
            }
        finally:
            release.set()
        rows, total, token = frozen.result(timeout=5)
        assert total == 2
        assert [(row["request_id"], row["status"]) for row in rows] == [
            ("second", "running"), ("first", "running"),
        ]
    assert reader.query(lambda row: row["status"] == "running", 2, 0, token) == (rows, 2, token)
    latest, total, _ = reader.query(lambda row: row["status"] == "running", 2, 0)
    assert total == 2
    assert [row["request_id"] for row in latest] == ["third", "second"]


def test_archive_reader_reopens_log_if_generation_changes_between_transactions(tmp_path, monkeypatch):
    import json
    import os

    import pytest

    from app.request_archive_index import ArchiveSnapshotExpired, RequestArchiveIndex

    path = tmp_path / "archive.jsonl"
    path.write_text(json.dumps({"request_id": "before_replace"}) + "\n")
    reader, indexer = (
        RequestArchiveIndex(path, lambda: os.open(path, os.O_RDONLY), lambda row: row)
        for _ in range(2)
    )
    _, _, old_snapshot = reader.query(lambda _: True, 1, 0)
    state = reader._state
    state_calls = 0

    def rotate_before_read(conn):
        nonlocal state_calls
        state_calls += 1
        if state_calls == 2:  # After catch-up commits, before pinning the WAL reader.
            replacement = path.with_suffix(".new")
            replacement.write_text(json.dumps({"request_id": "new_file"}) + "\n")
            replacement.replace(path)
            assert "new_file" in indexer.get_many({"new_file"})
        return state(conn)

    monkeypatch.setattr(reader, "_state", rotate_before_read)
    rows, total, new_snapshot = reader.query(lambda _: True, 1, 0)
    assert rows == [{"request_id": "new_file"}]
    assert total == 1
    assert new_snapshot.split(":")[0] != old_snapshot.split(":")[0]
    with pytest.raises(ArchiveSnapshotExpired):
        reader.query(lambda _: True, 1, 0, old_snapshot)
