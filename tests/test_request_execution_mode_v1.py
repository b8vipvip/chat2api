from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

import app.main as main_module
import app.web_chat_identity_v1 as web_chat_identity
from app.api_keys import ApiPrincipal
from app.config import Settings
from app.main import create_app
from app.v7_patch import install_v7_patch
from app.v8_patch import install_v8_patch
from app.voice_patch import install_voice_patch


def _app(tmp_path: Path):
    app = create_app(Settings(
        CHAT2API_API_KEY="mode-history-master-key",
        CHAT2API_PAIRING_CODE="mode-history-pair-code",
        CHAT2API_PUBLIC_URL="https://chat2api.example.test",
        CHAT2API_DATA_DIR=tmp_path,
        CHAT2API_REQUEST_TIMEOUT_SECONDS=10,
        CHAT2API_DESKTOP_WAKE_TIMEOUT_SECONDS=2,
    ))
    install_voice_patch(app)
    install_v7_patch(app)
    install_v8_patch(app)
    return app


def test_mode1_web_chat_and_mode2_api_ingress_are_stamped_from_real_entrypoints(tmp_path, monkeypatch):
    app = _app(tmp_path)
    monkeypatch.setattr(main_module, "same_origin_admin_request", lambda request: True)

    async def resolve_principal(request, requested_user_key_id=None):
        return (
            {"user_id": "user-mode1", "enabled": True, "is_guest": False},
            ApiPrincipal(
                key_id="shared-mode1-key", name="Web Chat",
                kind="web_chat", scopes=("chat", "models"),
            ),
        )

    monkeypatch.setattr(web_chat_identity, "resolve_web_chat_principal", resolve_principal)
    monkeypatch.setattr(
        web_chat_identity, "web_chat_model_decision",
        lambda request_app, principal, model: {"allowed": True, "model": model},
    )

    async def mode1_adapter(body, request, client_id, request_id, principal):
        await request.app.state.telemetry.upsert({
            "request_id": "req_mode1_history_probe_123456",
            "status": "running",
            "web_chat_mode": True,
            "auth_kind": principal.kind,
        })
        return JSONResponse({"ok": True})

    app.state.chat_completions_adapter = mode1_adapter

    @app.get("/v1/_request_mode_history_probe")
    async def mode2_probe(request: Request):
        await request.app.state.telemetry.upsert({
            "request_id": "req_mode2_history_probe_123456",
            "status": "running",
            "auth_kind": "managed",
        })
        return {"ok": True}

    with TestClient(app) as client:
        mode1 = client.post("/api/user/chat/completions", json={
            "model": "gpt-6",
            "messages": [{"role": "user", "content": "hello"}],
        })
        assert mode1.status_code == 200, mode1.text
        mode2 = client.get("/v1/_request_mode_history_probe")
        assert mode2.status_code == 200, mode2.text

        store = client.app.state.telemetry
        assert store.get("req_mode1_history_probe_123456")["execution_mode"] == "mode1"
        assert store.get("req_mode2_history_probe_123456")["execution_mode"] == "mode2"


def test_legacy_mode_inference_uses_only_unambiguous_v1_request_types():
    from app.telemetry import request_execution_mode_value

    assert request_execution_mode_value({"request_type": "responses"}) == "mode2"
    assert request_execution_mode_value({"request_type": "image_generation"}) == "mode2"
    assert request_execution_mode_value({"request_type": "text"}) == "unknown"
    assert request_execution_mode_value({"web_chat_mode": True, "request_type": "text"}) == "mode1"


def test_mode_filter_matches_table_and_batch_log_export_and_keeps_legacy_unknown(tmp_path, monkeypatch):
    app = _app(tmp_path)
    monkeypatch.setattr(main_module, "same_origin_admin_request", lambda request: True)

    async def resolve_principal(request, requested_user_key_id=None):
        return (
            {"user_id": "user-mode1", "enabled": True, "is_guest": False},
            ApiPrincipal(
                key_id="shared-mode1-key", name="Web Chat",
                kind="web_chat", scopes=("chat", "models"),
            ),
        )

    monkeypatch.setattr(web_chat_identity, "resolve_web_chat_principal", resolve_principal)
    monkeypatch.setattr(
        web_chat_identity, "web_chat_model_decision",
        lambda request_app, principal, model: {"allowed": True, "model": model},
    )

    async def mode1_adapter(body, request, client_id, request_id, principal):
        await request.app.state.telemetry.upsert({
            "request_id": "req_mode1_export_probe_123456",
            "status": "completed",
            "web_chat_mode": True,
            "auth_kind": principal.kind,
            "requested_model": body.model,
            "response_text": "mode1 answer",
        })
        return JSONResponse({"ok": True})

    app.state.chat_completions_adapter = mode1_adapter

    @app.get("/v1/_request_mode_export_probe")
    async def mode2_probe(request: Request):
        await request.app.state.telemetry.upsert({
            "request_id": "req_mode2_export_probe_123456",
            "status": "completed",
            "auth_kind": "managed",
            "requested_model": "gpt-6",
            "response_text": "mode2 answer",
        })
        return {"ok": True}

    headers = {"Authorization": "Bearer mode-history-master-key"}
    with TestClient(app) as client:
        mode1 = client.post("/api/user/chat/completions", json={
            "model": "gpt-6",
            "messages": [{"role": "user", "content": "mode one"}],
        })
        assert mode1.status_code == 200, mode1.text
        mode2 = client.get("/v1/_request_mode_export_probe")
        assert mode2.status_code == 200, mode2.text
        # An unmarked historical row is deliberately not guessed to be Mode 2.
        legacy = {
            "request_id": "req_legacy_unknown_mode_123456",
            "status": "completed",
            "requested_model": "gpt-6",
        }
        # Load the legacy shape through the retained archive, not a cache
        # mutation that bypasses the storage read used by both API routes.
        with client.app.state.telemetry.path.open("a", encoding="utf-8") as history:
            history.write(json.dumps(legacy) + "\n")

        for mode, expected_id in (
            ("mode1", "req_mode1_export_probe_123456"),
            ("mode2", "req_mode2_export_probe_123456"),
            ("unknown", "req_legacy_unknown_mode_123456"),
        ):
            listed = client.get(
                "/api/admin/requests",
                params={"execution_mode": mode, "limit": 100},
                headers=headers,
            )
            assert listed.status_code == 200, listed.text
            rows = listed.json()["data"]
            assert [row["request_id"] for row in rows] == [expected_id]
            assert rows[0]["execution_mode"] == mode
            assert listed.json()["applied_filters"]["execution_mode"] == mode

        exported = client.get(
            "/api/admin/requests/logs/batch",
            params={"execution_mode": "mode1"},
            headers=headers,
        )
        assert exported.status_code == 200, exported.text
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            manifest = json.loads(archive.read("index.json"))
            assert manifest["filters"]["execution_mode"] == "mode1"
            assert manifest["requests"][0]["execution_mode"] == "mode1"
            report = json.loads(archive.read(manifest["requests"][0]["filename"]))
            assert report["request"]["execution_mode"] == "mode1"


@pytest.mark.parametrize("capture_stream", ["new-2", "old-1"])
def test_mode1_abort_tail_diagnostic_reaches_admin_archive_without_final_reply(tmp_path, monkeypatch, caplog, capture_stream):
    from concurrent.futures import ThreadPoolExecutor

    app = _app(tmp_path)
    # The new server-authoritative model router intentionally refuses to
    # dispatch the API alias "default" unless an enabled discovered default
    # exists. Give this archive-focused integration test a deterministic
    # server model catalog so it exercises the intended Worker/Broker path.
    app.state.worker_text_model_management_v146_snapshot = lambda: {
        "default_model": "gpt-5.5-mini",
        "data": [{"id": "gpt-5.5-mini", "enabled": True, "custom": False}],
    }
    monkeypatch.setattr(main_module, "same_origin_admin_request", lambda _request: True)

    async def resolve_principal(_request, requested_user_key_id=None):
        return (
            {"user_id": "user-mode1", "enabled": True, "is_guest": False},
            ApiPrincipal(
                key_id="shared-mode1-key", name="Web Chat",
                kind="web_chat", scopes=("chat", "models"),
            ),
        )

    monkeypatch.setattr(web_chat_identity, "resolve_web_chat_principal", resolve_principal)
    monkeypatch.setattr(
        web_chat_identity, "web_chat_model_decision",
        lambda _app, _principal, model: {"allowed": True, "model": model},
    )
    headers = {"Authorization": "Bearer mode-history-master-key"}
    evidence_key = "network_stream_parser_post_marker_state"
    anchor_key = "response_recovery_roleless_last_anchor_state_v1"
    scope_key = "response_recovery_capture_scope_v1"
    scope_counts = {"mode": "native-scope", "parts": 3, "outside": 1, "ancestors": 1}
    shape_key = "network_stream_first_content_patch_v1"
    shape = {"op":"append","path_kind":"message-first-part","snapshot_chars_before":1,
             "fallback_chars_before":0,"direct_seed_present":True,
             "explicit_message_id_match":False,"root_role":"unknown"}
    caplog.set_level("INFO", logger="app.broker")
    with TestClient(app) as client:
        paired = client.post(
            "/api/extensions/register",
            headers={"X-Pairing-Code": "mode-history-pair-code"},
            json={"name": "Synthetic Tail Worker", "version": "0.4.0"},
        )
        assert paired.status_code == 200, paired.text
        worker = paired.json()
        app.state.registry.clients[worker["client_id"]].metadata.update({
            "chatgpt_login_state": "ready", "chatgpt_login_composer_ready": True,
        })
        with client.websocket_connect(
            f"/ws/extensions/{worker['client_id']}?token={worker['token']}"
        ) as socket, ThreadPoolExecutor(max_workers=1) as pool:
            assert socket.receive_json()["type"] == "server.hello"
            pending = pool.submit(client.post, "/api/user/chat/completions", json={
                "model": "default", "stream": True,
                "messages": [{"role": "user", "content": "Synthetic tail diagnostic"}],
            })
            dispatched = socket.receive_json()
            assert dispatched["type"] == "chat.request"
            request_id = dispatched["request_id"]
            def stream_event(stream_id, phase, *, stale=False, **extra):
                socket.send_json({
                    "type": "chat.diagnostics", "request_id": request_id,
                    "diagnostics": {
                        "network_stream_id": stream_id,
                        "network_stream_phase": phase,
                        "network_stream_stale_relative_to_request": stale,
                        "network_stream_event_stream": True,
                        "network_stream_http_status": 200,
                        **extra,
                    },
                })

            stream_event("old-1", "response")
            stream_event("new-2", "response")
            stream_event("new-2", "terminal-hint", network_stream_terminal_marker_seen=True,
                         **{shape_key:{**shape,"raw":"must-not-leak"}})
            stream_event("old-1", "terminal-hint", stale=True, network_stream_terminal_marker_seen=True,
                         **{shape_key:{**shape,"op":"replace"}})
            stream_event("new-2", "error", **{
                evidence_key: "buffered-data",
                "network_stream_terminal_marker_seen": True,
                "network_stream_terminal_marker_abort_order": "marker-observed-before-abort",
                "network_stream_marker_to_native_abort_bucket_v1": "50-249ms",
                "network_stream_terminal_proof": False,
                scope_key: {**scope_counts, "raw": "must-not-leak"},
            })
            stream_event("old-1", "error", stale=True, **{
                "network_stream_terminal_marker_abort_order": "no-marker-observed",
                "network_stream_marker_to_native_abort_bucket_v1": "5s-or-more",
                "network_stream_terminal_marker_seen": False,
                "network_stream_terminal_proof": False,
            })
            socket.send_json({
                "type": "chat.error", "request_id": request_id,
                "message": "Synthetic stream did not reach a verified terminal",
                "error_code": "network_stream_unverified_terminal",
                "diagnostics": {
                    anchor_key: "normalization-mismatch",
                    scope_key: scope_counts,
                    "network_stream_id": capture_stream,
                    "network_unverified_stream_id": capture_stream,
                    "network_terminal_stream_id": capture_stream,
                },
            })
            response = pending.result(timeout=12)
            assert response.status_code == 200, response.text
            assert scope_key not in response.text
            assert "must-not-leak" not in response.text
        journal = app.state.broker.event_journal
        events = client.portal.call(journal.events_after, request_id, "shared-mode1-key", 0)["events"]
        assert events and scope_key not in json.dumps(events)
        assert "must-not-leak" not in json.dumps(events)
        scoped_logs = [r.getMessage() for r in caplog.records if "Mode 1 aborted capture scope" in r.getMessage()]
        if capture_stream == "new-2":
            assert scoped_logs == [
                f"Mode 1 aborted capture scope request_id={request_id} mode=native-scope parts=3 outside=1 ancestors=1"
            ]
        else:
            assert not scoped_logs
        path = f"/api/admin/requests/{request_id}"
        assert client.get(path + "/log").status_code == 401
        detail = client.get(path, headers=headers)
        exported = client.get(path + "/log", headers=headers)
        assert detail.status_code == exported.status_code == 200
        report = exported.json()
        for row in (detail.json(), report["request"]):
            assert row["request_id"] == request_id
            assert row["execution_mode"] == "mode1"
            assert row["status"] == "error"
            diagnostics = row["diagnostics"]
            assert diagnostics["network_stream_id"] == "old-1"
            assert diagnostics[evidence_key] is None
            assert diagnostics["network_stream_abort_evidence_v1"] == {
                "stream_id": "new-2",
                "phase": "error",
                "post_marker_state": "buffered-data",
                "marker_abort_order": "marker-observed-before-abort",
                "marker_seen": True,
                "marker_to_native_abort_bucket_v1": "50-249ms",
            }
            assert "network_stream_marker_to_native_abort_bucket_v1" not in diagnostics
            assert diagnostics[anchor_key] == "normalization-mismatch"
            assert diagnostics[shape_key] == shape
            assert scope_key not in diagnostics
            assert row["diagnostics"]["network_stream_terminal_proof"] is False
            assert not row["response_text"]
        assert report["native_delivery_integrity_v296"]["finality"] != "verified-final"


def test_mode1_abort_tail_diagnostic_drops_unknown_worker_values():
    from app.broker import _merge_request_v6_dispatch_diagnostics

    key = "network_stream_parser_post_marker_state"
    archive = {}
    for value in ("snapshot", "no-marker", "snapshot-and-buffered-data",
                  "no-snapshot-or-buffered-data", "buffered-data"):
        _merge_request_v6_dispatch_diagnostics(archive, {key: value})
        assert archive[key] == value
    _merge_request_v6_dispatch_diagnostics(archive, {"other_observation": True})
    assert archive[key] == "buffered-data"
    for value in (None, "unrecognized worker value", {"unrecognized": "data"}, True):
        _merge_request_v6_dispatch_diagnostics(archive, {key: value})
        assert archive[key] is None



def test_mode1_atomic_abort_log_keeps_legacy_workers_and_new_streams_separate():
    from app.broker import _merge_request_v6_dispatch_diagnostics

    key = "network_stream_abort_evidence_v1"
    marker = "network_stream_parser_post_marker_state"
    archive = {}

    def event(stream_id, phase, **extra):
        _merge_request_v6_dispatch_diagnostics(archive, {
            "network_stream_id": stream_id, "network_stream_phase": phase,
            "network_stream_stale_relative_to_request": False,
            "network_stream_event_stream": True,
            "network_stream_http_status": 200,
            **extra,
        })

    event("legacy-1", "response")
    event("legacy-1", "error", **{key: {"stream_id": "not-the-current-stream"}})
    assert archive[key] == {
        "stream_id": "legacy-1", "phase": "error", "post_marker_state": None,
        "marker_abort_order": None, "marker_seen": None,
    }
    event("current-2", "response")
    event("legacy-1", "error", **{marker: "buffered-data"})
    assert archive[key] == {"stream_id": "current-2", "phase": "response"}
    assert archive[marker] is None


def test_mode1_marker_abort_gap_keeps_unknown_and_conflicting_reports_out():
    from app.broker import _merge_request_v6_dispatch_diagnostics

    key = "network_stream_abort_evidence_v1"
    sent = "network_stream_marker_to_native_abort_bucket_v1"
    archive = {}
    event = {
        "network_stream_id": "accepted-1",
        "network_stream_stale_relative_to_request": False,
        "network_stream_event_stream": True,
        "network_stream_http_status": 200,
    }
    _merge_request_v6_dispatch_diagnostics(archive, {**event,
        "network_stream_phase": "response", sent: "lt-50ms"})
    assert sent not in archive and "marker_to_native_abort_bucket_v1" not in archive[key]
    for order, marker, bucket in [
        ("marker-observed-before-abort", True, "private source"),
        ("marker-observed-before-abort", True, ["lt-50ms"]),
        ("marker-observed-before-abort", False, "lt-50ms"),
        ("marker-observed-after-abort", True, "lt-50ms"),
    ]:
        _merge_request_v6_dispatch_diagnostics(archive, {**event,
            "network_stream_phase": "error",
            "network_stream_terminal_marker_abort_order": order,
            "network_stream_terminal_marker_seen": marker,
            sent: bucket,
        })
        assert sent not in archive and "marker_to_native_abort_bucket_v1" not in archive[key]


def test_mode1_roleless_anchor_evidence_rejects_unbounded_or_mixed_stream_facts():
    from app.broker import _merge_request_v6_dispatch_diagnostics, _worker_terminal_error_provenance

    key = "response_recovery_roleless_last_anchor_state_v1"
    archive = {}
    _merge_request_v6_dispatch_diagnostics(archive, {key: "matched"})
    assert key not in archive
    event = {
        "type": "chat.error", "error_code": "network_stream_unverified_terminal",
        "diagnostics": {
            "network_stream_id": "test-stream-2", "network_unverified_stream_id": "test-stream-2",
        },
    }
    event["diagnostics"][key] = "missing-last-anchor"
    assert _worker_terminal_error_provenance(event)[key] == "missing-last-anchor"
    for value in (None, True, {"raw": "not a state"}, "synthetic private body"):
        event["diagnostics"][key] = value
        assert key not in _worker_terminal_error_provenance(event)
    event["diagnostics"][key] = "missing-last-anchor"
    assert key not in _worker_terminal_error_provenance({**event, "error_code": "other"})
    event["diagnostics"]["network_unverified_stream_id"] = "test-stream-1"
    assert key not in _worker_terminal_error_provenance(event)


def test_abort_capture_scope_allowlist_rejects_unbounded_or_conflicting_reports():
    from app.broker import _safe_aborted_capture_scope_observation

    key = "response_recovery_capture_scope_v1"
    fields = {"mode": "native-scope", "parts": 3, "outside": 1, "ancestors": 1}
    raw = {"network_stream_id": "new", "network_unverified_stream_id": "new",
           "network_terminal_stream_id": "new", key: fields}
    assert _safe_aborted_capture_scope_observation(raw) == fields
    assert _safe_aborted_capture_scope_observation({**raw, "network_terminal_stream_id": "other"}) is None
    for wrong in ({"parts": True}, {"parts": 65}, {"outside": 3}, {"outside": -1},
                  {"mode": "merged-parts"}, {"mode": "unknown"}, {"raw": "private"}):
        assert _safe_aborted_capture_scope_observation({**raw, key: {**fields, **wrong}}) is None


def test_first_content_patch_evidence_uses_only_current_marker_and_bounded_values():
    from app.broker import _merge_request_v6_dispatch_diagnostics
    key = "network_stream_first_content_patch_v1"
    archive = {}
    shape = {"op":"append", "path_kind":"message-first-part",
             "snapshot_chars_before":1, "fallback_chars_before":0,
             "direct_seed_present":True, "explicit_message_id_match":True,
             "root_role":"unknown"}

    def event(stream,phase,stale=False,**extra):
        _merge_request_v6_dispatch_diagnostics(archive,{
            "network_stream_id":stream,"network_stream_phase":phase,
            "network_stream_stale_relative_to_request":stale,
            "network_stream_event_stream":True,"network_stream_http_status":200,**extra,
        })

    event("old-1","response")
    event("new-2","response")
    event("old-1","terminal-hint",stale=True,network_stream_terminal_marker_seen=True,
          **{key:{**shape,"raw":"stale-secret"}})
    assert key not in archive
    event("new-2","chunk",network_stream_terminal_marker_seen=True,**{key:shape})
    assert key not in archive
    event("new-2","terminal-hint",network_stream_terminal_marker_seen=True,
          **{key:{**shape,"raw_pointer":"/private/path","raw":"must-not-leak"}})
    assert archive[key]==shape
    event("old-1","terminal-hint",stale=True,network_stream_terminal_marker_seen=True,
          **{key:{**shape,"op":"replace"}})
    assert archive[key]==shape
    for bad in ({**shape,"op":"SECRET"},{**shape,"path_kind":"/secret/path"},
                {**shape,"snapshot_chars_before":True},{**shape,"fallback_chars_before":32001},
                {**shape,"explicit_message_id_match":True,"direct_seed_present":False},
                {**shape,"root_role":"private"}):
        event("new-2","terminal-hint",network_stream_terminal_marker_seen=True,**{key:bad})
        assert archive[key]==shape
    event("new-2","error",network_stream_terminal_marker_seen=True)
    assert archive[key]==shape
    event("next-3","response")
    assert key not in archive


def test_direct_root_candidate_diagnostic_is_optional_bounded_and_content_free():
    from app.broker import _safe_first_content_patch_shape
    base = {"op":"append","path_kind":"message-first-part",
            "snapshot_chars_before":1,"fallback_chars_before":0,
            "direct_seed_present":False,"explicit_message_id_match":False,"root_role":"system"}
    observation = {"kind":"v-message","id_present":True,"eligible":True,"rebound":False}
    key = "direct_root_candidate_v1"
    assert _safe_first_content_patch_shape(base) == base
    assert _safe_first_content_patch_shape({**base,key:{**observation,"raw_id":"private","raw":"secret"}}) == {
        **base,key:observation}
    for bad in ({**observation,"kind":"private"},{**observation,"id_present":False},
                {**observation,"eligible":False,"rebound":True},{**observation,"rebound":"yes"}):
        assert _safe_first_content_patch_shape({**base,key:bad}) == base


def test_direct_root_blocker_diagnostic_uses_enum_and_boolean_only():
    from app.broker import _safe_first_content_patch_shape
    base={"op":"append","path_kind":"message-first-part","snapshot_chars_before":1,
          "fallback_chars_before":0,"direct_seed_present":False,"explicit_message_id_match":False,
          "root_role":"system"}
    root={"kind":"v-message","id_present":True,"eligible":False,"rebound":False}
    key="direct_root_candidate_v1"
    safe={**root,"blocked_by":"outer-shape","counter_present":True}
    assert _safe_first_content_patch_shape({**base,key:{**safe,"secret":"raw-value"}})=={**base,key:safe}
    for bad in ({**safe,"blocked_by":"private/raw"},{**safe,"counter_present":"yes"},
                {**safe,"blocked_by":"none"}):
        assert _safe_first_content_patch_shape({**base,key:bad})=={**base,key:root}
    assert _safe_first_content_patch_shape({**base,key:root})=={**base,key:root}
