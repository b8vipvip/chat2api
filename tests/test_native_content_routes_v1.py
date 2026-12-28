import asyncio
import pytest
from pathlib import Path
from types import SimpleNamespace
from fastapi.testclient import TestClient
from app.config import Settings
from app.main import create_app, _publish_worker_event_with_native_snapshot_persistence
from app.web_chat_integration_v1 import _native_interrupted_preview_root

def _publish_verified_native_fixture(app, request_id, owner, snapshot):
    """These route tests exercise authenticated display, not finality failure.

    Set real same-revision finality evidence for synthetic completed requests.
    Separate finality tests intentionally omit it and assert forensic-only.
    This is structural publication proof, never a visual/SHA identity claim.
    """
    row = app.state.telemetry.get(request_id) or {}
    if row.get("status") == "completed":
        async def record_ack():
            await app.state.telemetry.merge_diagnostics(request_id, {
                "native_snapshot_terminal_complete": True,
                "native_capture_revision": snapshot["revision"],
                "native_final_capture_committed": True,
                "native_chunk_complete": True,
                "native_snapshot_persisted": True,
                "native_reply_scope_verified": True,
            })
        asyncio.run(record_ack())
    return app.state.native_content.publish(request_id, owner, snapshot)



def test_native_snapshot_is_persisted_before_broker_releases_completed_request():
    request_id = "req_native_terminal_order123"
    state = SimpleNamespace(
        diagnostics={}, terminal_event_type=None, completed_mono=None,
    )
    order = []

    class Telemetry:
        def get(self, rid):
            assert rid == request_id
            return {"api_key_id": "key_native_owner"}

    class NativeContent:
        def persist(self, rid, owner):
            order.append(("persist", rid, owner))
            return True

    class Broker:
        async def publish_worker_event(self, rid, message, **kwargs):
            assert rid == request_id
            assert message["type"] == "chat.completed"
            assert state.diagnostics["native_snapshot_persisted"] is True
            order.append(("broker", rid))
            return True

    accepted = asyncio.run(_publish_worker_event_with_native_snapshot_persistence(
        Broker(), NativeContent(), Telemetry(), request_id, state,
        "chat.completed", {"type": "chat.completed", "text": "final reply"},
    ))
    assert accepted is True
    assert order == [
        ("persist", request_id, "key_native_owner"),
        ("broker", request_id),
    ]


def test_failed_native_snapshot_is_persisted_before_error_broker_terminal():
    request_id = "req_native_error_order123"
    state = SimpleNamespace(diagnostics={}, terminal_event_type=None, completed_mono=None)
    order = []

    class Telemetry:
        def get(self, rid):
            assert rid == request_id
            return {"api_key_id": "key_native_owner"}

    class NativeContent:
        def persist(self, rid, owner):
            order.append(("persist", rid, owner))
            return True

    class Broker:
        async def publish_worker_event(self, rid, message, **kwargs):
            assert message["type"] == "chat.error"
            assert state.diagnostics["native_interrupted_preview_persisted"] is True
            assert "native_snapshot_persisted" not in state.diagnostics
            order.append(("broker", rid))
            return True

    accepted = asyncio.run(_publish_worker_event_with_native_snapshot_persistence(
        Broker(), NativeContent(), Telemetry(), request_id, state,
        "chat.error", {"type": "chat.error", "error": "interrupted"},
    ))
    assert accepted is True
    assert order == [("persist", request_id, "key_native_owner"), ("broker", request_id)]


def test_native_sidecar_is_authenticated_and_independent_of_terminal(tmp_path: Path):
    app = create_app(Settings(CHAT2API_API_KEY="test-key",
        CHAT2API_PAIRING_CODE="test-pair", CHAT2API_DATA_DIR=tmp_path))
    with TestClient(app) as client:
        rid = "req_native12345678"
        async def record():
            await app.state.telemetry.upsert({
                "request_id": rid, "api_key_id": "master", "status": "completed",
                "response_media": [{"url": "https://media.example.com/api/media/med_12345678/tokenABC12345678"}],
            })
        asyncio.run(record())
        assert _publish_verified_native_fixture(app, rid, "master", {
            "version": 1, "revision": 1,
            "root": {"tag": "div", "children": [
                {"tag": "p", "text": "Hello"}, {"tag": "img", "media_index": 0},
            ]}})
        assert client.get(f"/v1/native-content/{rid}").status_code == 401
        auth = {"Authorization": "Bearer test-key"}
        out = client.get(f"/v1/native-content/{rid}", headers=auth)
        assert out.status_code == 200
        assert out.json()["root"]["children"][1] == {"tag": "img", "media_index": 0}
        assert out.json()["assets"] == []  # No source SHA; cannot claim identity.
        stream = client.get(f"/v1/native-content/{rid}/events", headers=auth)
        assert stream.status_code == 200
        assert "event: native.snapshot" in stream.text
        assert "event: native.end" in stream.text
        assert app.state.telemetry.get(rid)["status"] == "completed"


def test_verified_owned_url_takes_priority_over_original_source(tmp_path: Path):
    app = create_app(Settings(CHAT2API_API_KEY="test-key",
        CHAT2API_PAIRING_CODE="test-pair", CHAT2API_DATA_DIR=tmp_path))
    with TestClient(app) as client:
        rid = "req_ownedmedia12345"
        async def record():
            await app.state.telemetry.upsert({
                "request_id": rid, "api_key_id": "master", "status": "completed",
                "response_media": [{
                    "url": "https://chatgpt.com/upstream-internal-image",
                    "owned_url": "https://media.example.com/api/media/med_owned12345/assetTOKEN1234567",
                }],
            })
        asyncio.run(record())
        _publish_verified_native_fixture(app, rid, "master", {
            "version": 1, "revision": 3, "root": {"tag": "img", "media_index": 0},
        })
        response = client.get(f"/v1/native-content/{rid}",
                              headers={"Authorization": "Bearer test-key"})
        assert response.status_code == 200
        assert response.json()["assets"] == []  # Owning the URL alone does not prove DOM image identity.


def test_media_ready_updates_same_native_revision():
    from app.native_content_v1 import native_delivery_fingerprint, native_layout_summary
    early = {"version": 1, "revision": 4,
             "root": {"tag": "div", "style": {"display": "grid"},
                      "children": [{"tag": "img", "media_index": 0}]}, "assets": []}
    ready = {**early, "assets": ["https://media.example.com/api/media/med_12345678/assetTOKEN1234567"]}
    assert native_delivery_fingerprint(early) != native_delivery_fingerprint(ready)
    assert native_delivery_fingerprint(ready) == native_delivery_fingerprint(ready.copy())
    summary = native_layout_summary(early, 0)
    assert summary["images"] == 1 and summary["grid"] == 1
    assert summary["media_mapping_complete"] is False
    assert "assetTOKEN" not in str(summary)


def test_privileged_native_layout_evidence_does_not_expose_asset_tokens(tmp_path: Path):
    app = create_app(Settings(CHAT2API_API_KEY="test-key",
        CHAT2API_PAIRING_CODE="test-pair", CHAT2API_DATA_DIR=tmp_path))
    with TestClient(app) as client:
        rid = "req_layout12345678"
        async def record():
            await app.state.telemetry.upsert({
                "request_id": rid, "api_key_id": "master", "status": "completed",
                "response_media": [{
                    "id": "med_12345678", "mime": "image/png",
                    "width": 512, "height": 512,
                    "url": "https://media.example.com/api/media/med_12345678/secretToken1234567",
                }],
            })
        asyncio.run(record())
        _publish_verified_native_fixture(app, rid, "master", {
            "version": 1, "revision": 5,
            "root": {"tag": "div", "style": {"display": "grid"},
                     "children": [{"tag": "img", "media_index": 0}]},
        })
        route = f"/api/admin/requests/{rid}/native-content"
        assert client.get(route).status_code == 401
        out = client.get(route, headers={"Authorization": "Bearer test-key"})
        assert out.status_code == 200
        payload = out.json()
        assert payload["layout_summary"]["media_mapping_complete"] is True
        assert payload["snapshot"]["root"]["children"][0]["media_index"] == 0
        assert payload["media_metadata"][0]["width"] == 512
        assert "secretToken" not in out.text
        assert out.headers["cache-control"] == "private, no-store"


def test_probe_zip_includes_safe_full_native_layout_snapshot(tmp_path: Path):
    import io
    import json
    import zipfile
    app = create_app(Settings(CHAT2API_API_KEY="test-key",
        CHAT2API_PAIRING_CODE="test-pair", CHAT2API_DATA_DIR=tmp_path))
    with TestClient(app) as client:
        rid = "req_ziprich12345678"
        async def record():
            await app.state.telemetry.upsert({
                "request_id": rid, "api_key_id": "master", "status": "completed",
            })
        asyncio.run(record())
        assert _publish_verified_native_fixture(app, rid, "master", {
            "version": 1, "revision": 2,
            "root": {"tag": "div", "style": {"display": "grid",
                     "gridTemplateColumns": "1fr 1fr 1fr"},
                     "children": [{"tag": "p", "text": "用户内容"}]},
        })
        url = f"/api/admin/requests/{rid}/probes/download"
        assert client.get(url).status_code == 401
        response = client.get(url, headers={"Authorization": "Bearer test-key"})
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            assert "native-rich/layout-snapshot.json" in archive.namelist()
            snapshot = json.loads(archive.read("native-rich/layout-snapshot.json"))
            assert snapshot["root"]["style"]["gridTemplateColumns"] == "1fr 1fr 1fr"
            assert snapshot["root"]["children"][0]["text"] == "用户内容"
            assert "assets" not in snapshot
            assert "checksums.sha256" in archive.namelist()


def test_owned_file_manifest_and_native_stream_same_revision(tmp_path: Path):
    app = create_app(Settings(CHAT2API_API_KEY="test-key",
        CHAT2API_PAIRING_CODE="test-pair", CHAT2API_DATA_DIR=tmp_path))
    with TestClient(app) as client:
        rid = "req_verifiedfiles12345"
        url = "https://files.example.com/api/generated-files/pending/pgen_" + "a" * 32 + "/" + "B" * 24
        ignored = "https://other.example.com/api/generated-files/file_123456789/token123456789"
        async def record():
            await app.state.telemetry.upsert({
                "request_id": rid, "api_key_id": "master", "status": "completed",
                "response_text": f"Here are the files: [📎 plan.xlsx]({url})",
                "response_generated_files": [
                    {"filename": "plan.xlsx", "url": url, "bytes": 1234,
                     "status": "processing"},
                    # Never export unlinked/stale records from the request row.
                    {"filename": "wrong.zip", "url": ignored, "bytes": 23,
                     "status": "archived"},
                    # Model-origin unsafe URLs are never file-card targets.
                    {"filename": "unsafe.json", "url": "https://evil.example/malware",
                     "bytes": 99, "status": "ready"},
                ],
            })
        asyncio.run(record())
        _publish_verified_native_fixture(app, rid, "master", {
            "version": 1, "revision": 2, "root": {"tag": "p", "text": "Here are the files:"},
        })
        auth = {"Authorization": "Bearer test-key"}
        output = client.get(f"/v1/native-content/{rid}", headers=auth)
        assert output.status_code == 200
        assert output.json()["files"] == [{
            "filename": "plan.xlsx", "url": url, "bytes": 1234, "status": "processing",
        }]
        streamed = client.get(f"/v1/native-content/{rid}/events", headers=auth)
        assert streamed.status_code == 200
        assert '"files":' in streamed.text and "plan.xlsx" in streamed.text
        assert "wrong.zip" not in streamed.text
        assert client.get(f"/v1/native-content/{rid}").status_code == 401


def test_archived_original_generated_file_is_ready_not_stuck_processing(tmp_path: Path):
    """Stored original bytes + permanent URL are ready; pending URLs are not."""
    app = create_app(Settings(CHAT2API_API_KEY="test-key",
        CHAT2API_PAIRING_CODE="test-pair", CHAT2API_DATA_DIR=tmp_path))
    rid = "req_archivedready12345"
    permanent = ("https://files.example.com/api/generated-files/"
                 "file_123456789/tokenABC123456789")
    inconsistent_pending = ("https://files.example.com/api/generated-files/pending/"
                            "pgen_" + "a" * 32 + "/" + "B" * 24)

    async def record():
        await app.state.telemetry.upsert({
            "request_id": rid, "api_key_id": "master",
            "status": "completed",
            "response_text": (
                f"[📎 source.py]({permanent}) "
                f"[📎 pending.zip]({inconsistent_pending})"
            ),
            "response_generated_files": [
                {"filename": "source.py", "url": permanent,
                 "bytes": 4096, "status": "archived"},
                {"filename": "pending.zip", "url": inconsistent_pending,
                 "bytes": 1024, "status": "archived"},
            ],
        })

    with TestClient(app) as client:
        asyncio.run(record())
        assert _publish_verified_native_fixture(app, rid, "master", {
            "version": 1, "revision": 3, "root": {
                "tag": "p", "text": "File cards",
            },
        })
        auth = {"Authorization": "Bearer test-key"}
        response = client.get(f"/v1/native-content/{rid}", headers=auth)
        assert response.status_code == 200
        assert response.json()["files"] == [
            {"filename": "source.py", "url": permanent,
             "bytes": 4096, "status": "ready"},
            {"filename": "pending.zip", "url": inconsistent_pending,
             "bytes": 1024, "status": "processing"},
        ]
        stream = client.get(f"/v1/native-content/{rid}/events", headers=auth)
        assert stream.status_code == 200
        assert 'event: native.snapshot' in stream.text
        assert '"status": "ready"' in stream.text
        assert app.state.telemetry.get(rid)["status"] == "completed"


def test_file_manifest_changes_are_new_sse_state_without_dom_revision():
    from app.native_content_v1 import native_delivery_fingerprint
    original = {"version": 1, "revision": 7, "assets": [], "files": []}
    ready = {**original, "files": [{
        "filename": "plan.xlsx", "url": "https://example.com/api/generated-files/pending/file/token",
        "bytes": 100, "status": "processing",
    }]}
    assert native_delivery_fingerprint(original) != native_delivery_fingerprint(ready)
    assert native_delivery_fingerprint(ready) == native_delivery_fingerprint(dict(ready))


def test_native_file_status_follows_deferred_archive_after_openai_completed(tmp_path: Path):
    import sqlite3
    app = create_app(Settings(CHAT2API_API_KEY="test-key",
        CHAT2API_PAIRING_CODE="test-pair", CHAT2API_DATA_DIR=tmp_path))
    with TestClient(app) as client:
        rid = "req_filelifecycle1234"
        pending_id = "pgen_" + "a" * 32
        token = "Z" * 24
        url = f"https://files.example.com/api/generated-files/pending/{pending_id}/{token}"
        async def record():
            await app.state.telemetry.upsert({
                "request_id": rid, "api_key_id": "master", "status": "completed",
                "response_text": f"[📎 plan.xlsx]({url})",
                "response_generated_files": [{
                    "filename": "plan.xlsx", "url": url, "bytes": 1234,
                    "status": "processing",
                }],
            })
        asyncio.run(record())
        assert _publish_verified_native_fixture(app, rid, "master", {
            "version": 1, "revision": 7,
            "root": {"tag": "p", "text": "Your plan"},
        })
        # The durable pending manifest is the source of truth after the
        # request-history row is frozen as completed.
        with sqlite3.connect(app.state.generated_files.db_path) as conn:
            conn.execute("""INSERT INTO deferred_generated_files
                (id,token,owner,request_id,filename,mime,size,sha256,
                 state,file_id,file_token,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (pending_id, token, "master", rid, "plan.xlsx",
                 "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                 1234, "a" * 64, "processing", None, None,
                 "2026-10-30T00:00:00+00:00", "2026-10-30T00:00:00+00:00"))
        auth = {"Authorization": "Bearer test-key"}
        route = f"/v1/native-content/{rid}"
        first = client.get(route, headers=auth)
        assert first.status_code == 200
        assert first.json()["files"][0]["status"] == "processing"
        from app.native_content_v1 import native_delivery_fingerprint
        with sqlite3.connect(app.state.generated_files.db_path) as conn:
            conn.execute("UPDATE deferred_generated_files SET state='ready' WHERE id=?", (pending_id,))
        second = client.get(route, headers=auth)
        assert second.status_code == 200
        assert second.json()["files"][0]["status"] == "ready"
        assert native_delivery_fingerprint(first.json()) != native_delivery_fingerprint(second.json())
        with sqlite3.connect(app.state.generated_files.db_path) as conn:
            conn.execute("UPDATE deferred_generated_files SET state='failed' WHERE id=?", (pending_id,))
        third = client.get(route, headers=auth)
        assert third.json()["files"][0]["status"] == "failed"
        assert native_delivery_fingerprint(second.json()) != native_delivery_fingerprint(third.json())
        assert client.get(route).status_code == 401


def test_slow_deferred_file_status_does_not_block_http_event_loop(tmp_path: Path, monkeypatch):
    import time
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from app.generated_file_deferred_v247 import DeferredGeneratedFiles

    app = create_app(Settings(CHAT2API_API_KEY="test-key",
        CHAT2API_PAIRING_CODE="test-pair", CHAT2API_DATA_DIR=tmp_path))
    with TestClient(app) as client:
        rid = "req_asyncfilestatus123"
        pending_id = "pgen_" + "b" * 32
        token = "C" * 24
        url = f"https://files.example.com/api/generated-files/pending/{pending_id}/{token}"

        async def record():
            await app.state.telemetry.upsert({
                "request_id": rid, "api_key_id": "master", "status": "completed",
                "response_text": f"[📎 plan.xlsx]({url})",
                "response_generated_files": [{"filename": "plan.xlsx", "url": url,
                                              "bytes": 321, "status": "processing"}],
            })
        asyncio.run(record())
        assert _publish_verified_native_fixture(app, rid, "master", {
            "version": 1, "revision": 3,
            "root": {"tag": "p", "text": "A spreadsheet"},
        })
        began, release = threading.Event(), threading.Event()

        def blocked_status(self, file_id, access_token):
            assert file_id == pending_id and access_token == token
            began.set()
            release.wait(timeout=2)
            return {"status": "processing", "filename": "plan.xlsx"}

        monkeypatch.setattr(DeferredGeneratedFiles, "status", blocked_status)
        auth = {"Authorization": "Bearer test-key"}
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(
                client.get, f"/v1/native-content/{rid}", headers=auth,
            )
            try:
                assert began.wait(timeout=3)
                start = time.monotonic()
                health = client.get("/healthz")
                elapsed = time.monotonic() - start
                assert health.status_code == 200
                # A synchronous SQLite read in an async route would prevent
                # /healthz from executing until the 2-second writer wait ended.
                assert elapsed < 1.3
            finally:
                release.set()
            completed = result.result(timeout=5)
            assert completed.status_code == 200
            assert completed.json()["files"][0]["status"] == "processing"


def test_native_file_sqlite_failure_stays_processing_without_http_500(tmp_path: Path, monkeypatch):
    import sqlite3
    from app.generated_file_deferred_v247 import DeferredGeneratedFiles

    app = create_app(Settings(CHAT2API_API_KEY="test-key",
        CHAT2API_PAIRING_CODE="test-pair", CHAT2API_DATA_DIR=tmp_path))
    with TestClient(app) as client:
        rid = "req_sqlitefallback123"
        file_id = "pgen_" + "c" * 32
        token = "D" * 24
        url = f"https://files.example.com/api/generated-files/pending/{file_id}/{token}"

        async def record():
            await app.state.telemetry.upsert({
                "request_id": rid, "api_key_id": "master", "status": "completed",
                "response_text": f"[📎 report.xlsx]({url})",
                "response_generated_files": [{
                    "filename": "report.xlsx", "url": url,
                    "bytes": 1234, "status": "processing",
                }],
            })
        asyncio.run(record())
        assert _publish_verified_native_fixture(app, rid, "master", {
            "version": 1, "revision": 2,
            "root": {"tag": "p", "text": "Your spreadsheet"},
        })

        def failed_status(self, pending_id, access_token):
            assert pending_id == file_id and access_token == token
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(DeferredGeneratedFiles, "status", failed_status)
        auth = {"Authorization": "Bearer test-key"}
        response = client.get(f"/v1/native-content/{rid}", headers=auth)
        assert response.status_code == 200
        assert response.json()["files"] == [{
            "filename": "report.xlsx", "url": url,
            "bytes": 1234, "status": "processing",
        }]
        streamed = client.get(f"/v1/native-content/{rid}/events", headers=auth)
        assert streamed.status_code == 200
        assert "event: native.snapshot" in streamed.text
        assert "event: native.end" in streamed.text
        assert "database is locked" not in streamed.text
        assert app.state.telemetry.get(rid)["status"] == "completed"


def test_public_native_v1_remains_compatible_with_strict_legacy_image_nodes(tmp_path):
    app=create_app(Settings(CHAT2API_API_KEY="test-key",
        CHAT2API_PAIRING_CODE="test-pair", CHAT2API_DATA_DIR=tmp_path))
    rid="req_compatdimensions001"
    async def record():
        await app.state.telemetry.upsert({
            "request_id":rid,"api_key_id":"master","status":"completed",
            "response_media":[{"url":"https://media.example.com/api/media/med_12345678/tokenABC12345678",
                               "width":900,"height":900}],
        })
    with TestClient(app) as client:
        asyncio.run(record())
        assert _publish_verified_native_fixture(app, rid,"master",{
            "version":1,"revision":1,
            "root":{"tag":"img","media_index":0,
                    "intrinsic_width":900,"intrinsic_height":900},
        })
        auth={"Authorization":"Bearer test-key"}
        public=client.get(f"/v1/native-content/{rid}",headers=auth)
        assert public.status_code==200
        assert public.json()["root"]=={"tag":"img","media_index":0}
        assert public.json()["image_asset_candidates"]=={
            "status":"unique-dimensions-unverified","indices":[0]}
        private=client.get(f"/api/admin/requests/{rid}/native-content",headers=auth)
        assert private.status_code==200
        assert private.json()["snapshot"]["root"]["intrinsic_width"]==900


def test_native_v1_reorders_only_unique_owned_dimension_subset(tmp_path):
    """Legacy clients consume assets[N] and MUST not get wrong archived order."""
    app=create_app(Settings(CHAT2API_API_KEY="test-key",
        CHAT2API_PAIRING_CODE="test-pair", CHAT2API_DATA_DIR=tmp_path))
    rid="req_subsetownership123456"
    raw=[(320,240),(900,900),(400,300),(1200,687)]
    urls=[f"https://media.example.com/api/media/med_subset{i:06d}/assetTOKEN1234567"
          for i in range(len(raw))]
    async def record():
        await app.state.telemetry.upsert({
            "request_id":rid,"api_key_id":"master","status":"completed",
            "response_media":[{"owned_url":url,"width":w,"height":h}
                              for url,(w,h) in zip(urls,raw)],
        })
    with TestClient(app) as client:
        asyncio.run(record())
        assert _publish_verified_native_fixture(app, rid,"master",{
            "version":1,"revision":5,"root":{"tag":"div","children":[
                {"tag":"img","media_index":0,"intrinsic_width":1200,"intrinsic_height":687},
                {"tag":"img","media_index":1,"intrinsic_width":900,"intrinsic_height":900},
            ]},
        })
        headers={"Authorization":"Bearer test-key"}
        reply=client.get(f"/v1/native-content/{rid}",headers=headers)
        assert reply.status_code==200
        assert reply.json()["assets"] == []  # Unique dimensions are still not pixel identity.
        assert reply.json()["root"]["children"]==[
            {"tag":"img","media_index":0},{"tag":"img","media_index":1}]
        assert reply.json()["image_asset_candidates"]=={
            "status":"unique-dimensions-unverified","indices":[3,1]}
        # Events feed the same correctly ordered assets, not the full list.
        streamed=client.get(f"/v1/native-content/{rid}/events",headers=headers)
        assert streamed.status_code==200
        assert 'event: native.snapshot' in streamed.text
        assert all(url not in streamed.text for url in urls)
        # Same valid owner and request, but an ambiguous dimension must fail
        # closed instead of returning an ordinal guess.
        row=app.state.telemetry.get(rid)
        row["response_media"][0]["width"]=900
        row["response_media"][0]["height"]=900
        asyncio.run(app.state.telemetry.upsert(row))
        failed=client.get(f"/v1/native-content/{rid}",headers=headers)
        assert failed.status_code==200
        assert failed.json()["assets"]==[]
        assert failed.json()["image_asset_candidates"]["status"]=="unavailable"


def test_verified_image_hash_reorders_public_and_admin_assets_even_same_size(tmp_path: Path):
    app=create_app(Settings(CHAT2API_API_KEY="test-key",
        CHAT2API_PAIRING_CODE="test-pair", CHAT2API_DATA_DIR=tmp_path))
    rid="req_identityproof001122"
    a,b="a"*64,"b"*64
    assets=[
        "https://media.example.com/api/media/med_hasha123/assetTOKEN1234567",
        "https://media.example.com/api/media/med_hashb123/assetTOKEN1234567",
    ]
    with TestClient(app) as client:
        async def record():
            await app.state.telemetry.upsert({
                "request_id":rid,"api_key_id":"master","status":"completed",
                "response_media":[
                    {"url":assets[0],"owned_url":assets[0],"width":1290,
                     "height":860,"sha256":a,"id":"med_hasha123"},
                    {"url":assets[1],"owned_url":assets[1],"width":1290,
                     "height":860,"sha256":b,"id":"med_hashb123"}],
            })
        asyncio.run(record())
        _publish_verified_native_fixture(app, rid,"master",{
            "version":1,"revision":12,"root":{"tag":"div","children":[
                {"tag":"img","media_index":0,"source_sha256":b,
                 "intrinsic_width":1290,"intrinsic_height":860},
                {"tag":"img","media_index":1,"source_sha256":a,
                 "intrinsic_width":1290,"intrinsic_height":860}]},
        })
        auth={"Authorization":"Bearer test-key"}
        public=client.get(f"/v1/native-content/{rid}",headers=auth)
        assert public.status_code==200,public.text
        assert public.json()["image_asset_candidates"]=={
            "status":"verified-sha256","indices":[1,0]}
        assert public.json()["assets"]==[assets[1],assets[0]]
        assert "source_sha256" not in str(public.json()["root"])
        private=client.get(f"/api/admin/requests/{rid}/native-content",headers=auth)
        assert private.status_code==200
        assert private.json()["image_asset_candidates"]["status"]=="verified-sha256"
        assert private.json()["media_metadata"][0]["sha256"]==a



def test_interrupted_native_preview_sanitizer_removes_actions_links_and_media():
    root = {
        "tag": "div",
        "children": [
            {"tag": "h1", "text": "Interrupted heading"},
            {"tag": "a", "href": "https://example.org/private", "text": "external link"},
            {"tag": "button", "interaction_id": "secret-action", "text": "Run"},
            {"tag": "img", "src": "/api/media/private/image12345678", "alt": "preview image"},
            {"tag": "p", "text": "The response was interrupted."},
        ],
    }
    safe = _native_interrupted_preview_root(root)
    assert safe["children"][0] == {"tag": "h1", "text": "Interrupted heading"}
    assert safe["children"][1] == {"tag": "span", "text": "external link"}
    assert safe["children"][2] == {"tag": "span", "text": "Run"}
    assert safe["children"][3] == {"tag": "span", "text": "preview image"}
    assert safe["children"][4]["text"] == "The response was interrupted."
    encoded = repr(safe)
    assert "example.org" not in encoded
    assert "secret-action" not in encoded
    assert "/api/media/" not in encoded


@pytest.mark.parametrize("terminal_status", ["error", "stalled"])
def test_interrupted_preview_route_is_owner_scoped_media_free_and_nonfinal(tmp_path: Path, terminal_status):
    from app.control_plane_v1_patch import install_control_plane_v1
    from app.user_commerce import USER_SESSION_COOKIE
    from app.user_console_v104_patch import install_user_console_v104_patch
    from app.web_chat_integration_v1 import install_web_chat_features_v1

    app = create_app(Settings(
        CHAT2API_API_KEY="test-key",
        CHAT2API_DATA_DIR=tmp_path,
    ))
    install_control_plane_v1(app)
    shared_key, _ = asyncio.run(app.state.api_keys.create("Interrupted native preview shared"))
    app.state.control_plane.update_client({"api_key_id": shared_key["key_id"]})
    install_user_console_v104_patch(app)
    install_web_chat_features_v1(app)

    with TestClient(app) as client:
        headers = {"Origin": "http://testserver"}
        alice = client.post("/api/user/register", headers=headers, json={
            "email": "native-preview-alice@example.test",
            "password": "native-preview-alice-password",
        })
        assert alice.status_code == 200, alice.text
        alice_cookie = client.cookies.get(USER_SESSION_COOKIE)
        assert alice_cookie
        owner_session = client.get("/api/user/chat/session")
        assert owner_session.status_code == 200, owner_session.text
        owner_key = owner_session.json()["key_id"]

        request_id = "req_native_preview123"
        async def record_error():
            await app.state.telemetry.upsert({
                "request_id": request_id,
                "api_key_id": owner_key,
                "shared_api_key_id": shared_key["key_id"],
                "web_chat_mode": True,
                "status": terminal_status,
                "finished_at": "2026-01-01T00:01:00Z",
                "response_text": "partial response before interruption",
            })
        asyncio.run(record_error())

        snapshot = {
            "version": 1,
            "revision": 7,
            "root": {
                "tag": "div",
                "children": [
                    {"tag": "p", "text": "Partial response before interruption"},
                    {"tag": "a", "href": "https://example.org/private", "text": "Open link"},
                ],
            },
        }
        assert app.state.native_content.publish(request_id, owner_key, snapshot)
        assert app.state.native_content.persist(request_id, owner_key)

        route = f"/api/user/chat/requests/{request_id}/native-content/recovery-preview"
        if terminal_status == "stalled":
            # A terminal archive racing a still-live Broker lease must not
            # open the stalled recovery projection until the lease retires.
            app.state.broker.requests[request_id] = object()
            try:
                assert client.get(route).status_code == 404
            finally:
                app.state.broker.requests.pop(request_id, None)
        response = client.get(route)
        assert client.get(f"/api/user/chat/requests/{request_id}/native-content").status_code == 404
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["finality"] == "live-provisional"
        assert payload["interrupted_preview"] is True
        assert payload["assets"] == []
        assert payload["files"] == []
        assert payload["root"]["children"][0]["text"] == "Partial response before interruption"
        assert payload["root"]["children"][1] == {"tag": "span", "text": "Open link"}
        assert "example.org" not in response.text
        assert response.headers["cache-control"] == "private, no-store"
        assert response.headers["x-content-type-options"] == "nosniff"

        client.cookies.clear()
        assert client.get(route).status_code == 401
        bob = client.post("/api/user/register", headers=headers, json={
            "email": "native-preview-bob@example.test",
            "password": "native-preview-bob-password",
        })
        assert bob.status_code == 200, bob.text
        bob_session = client.get("/api/user/chat/session")
        assert bob_session.status_code == 200, bob_session.text
        assert bob_session.json()["key_id"] != owner_key
        assert client.get(route).status_code == 404

        client.cookies.clear()
        client.cookies.set(USER_SESSION_COOKIE, alice_cookie)
        completed_id = "req_native_preview_done123"
        async def record_completed():
            await app.state.telemetry.upsert({
                "request_id": completed_id,
                "api_key_id": owner_key,
                "shared_api_key_id": shared_key["key_id"],
                "web_chat_mode": True,
                "status": "completed",
                "response_text": "authoritative completed response",
            })
        asyncio.run(record_completed())
        completed_snapshot = {
            "version": 1,
            "revision": 1,
            "root": {"tag": "p", "text": "authoritative completed response"},
        }
        assert app.state.native_content.publish(completed_id, owner_key, completed_snapshot)
        assert app.state.native_content.persist(completed_id, owner_key)
        completed_route = (
            f"/api/user/chat/requests/{completed_id}/native-content/recovery-preview"
        )
        completed_preview = client.get(completed_route)
        assert completed_preview.status_code == 404
