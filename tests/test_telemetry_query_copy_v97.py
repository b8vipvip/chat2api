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
