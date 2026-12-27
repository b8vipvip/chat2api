from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_linux_device_table_exposes_device_diagnostics_download():
    source = (ROOT / "app" / "admin_unified_workers_v153.js").read_text(encoding="utf-8")
    assert 'data-device-diagnostics=' in source
    assert '/api/admin/linux-devices/"+encodeURIComponent(id)+"/diagnostics/logs' in source
    assert 'chat2api-device-'+ '"+id+"' +'-diagnostics.zip' in source


def test_linux_device_diagnostics_route_exports_each_active_worker_and_pending_state():
    source = (ROOT / "app" / "linux_worker_diagnostics_patch.py").read_text(encoding="utf-8")
    assert '@app.get("/api/admin/linux-devices/{device_id}/diagnostics/logs")' in source
    assert 'str(metadata.get("device_id_v124") or "") == device_id' in source
    assert 'metadata.get("provision_state")' in source
    assert 'metadata.get("provision_last_error")' in source
    assert 'send_linux_worker_command(worker_id, "get_logs"' in source
    assert 'MAX_DIAGNOSTICS_BYTES - total_bytes' in source
    assert 'device-summary.json' in source

def test_controller_emits_durable_provision_stage_markers():
    source = (ROOT / "scripts" / "linux_worker_device_controller.py").read_text(encoding="utf-8")
    for stage in ("received", "helper_started", "helper_succeeded", "helper_failed",
                  "helper_timeout", "recovered_after_timeout", "registry_commit_failed", "completed"):
        assert '"stage": stage' in source or f'provision_event("{stage}"' in source
    assert "[chat2api-provision] " in source
    assert "elapsed_ms" in source


def test_device_diagnostics_does_not_wait_on_unregistered_child_slots():
    source = (ROOT / "app" / "linux_worker_diagnostics_patch.py").read_text(encoding="utf-8")
    assert 'can_collect = worker_id == primary_id or item["online"]' in source
    assert 'bridge_offline_or_not_registered' in source
    assert 'send_linux_worker_command(worker_id, "get_logs", {}, wait=True, timeout=35)' in source


def test_uncertain_add_worker_refreshes_and_preserves_original_identity():
    source = (ROOT / "app" / "admin_linux_device_authority_v124.js").read_text(encoding="utf-8")
    assert 'await refreshAll(true);const device=state.devices.find' in source
    assert 'provisioning_unknown' in source
    assert '不会重复创建' in source

def test_timeout_recovery_requires_profile_process_and_cdp_readiness():
    source = (ROOT / "scripts" / "linux_worker_device_controller.py").read_text(encoding="utf-8")
    assert "def _slot_runtime_ready(slot: int)" in source
    assert '"--user-data-dir=" + profile' in source
    assert '/json/version' in source
    assert 'if runtime["ready"]:' in source
    assert '"profile_process": profile_process' in source
    assert '"cdp_ready": cdp_ready' in source


def test_diagnostic_export_redacts_credentials_before_archiving():
    from app.linux_worker_diagnostics_patch import _redact_diagnostic_text

    source = (
        'Authorization: Bearer bearer-secret\n'
        'Cookie: sessionid=session-secret\n'
        '{"worker_token":"worker-secret","api_key":"api-secret",'
        '"password":"password-secret","totp_secret":"totp-secret"}\n'
        'https://example.invalid/path?access_token=query-secret&safe=1\n'
        '-----BEGIN PRIVATE KEY-----\nprivate-key-secret\n-----END PRIVATE KEY-----'
    )
    cleaned = _redact_diagnostic_text(source)
    for secret in (
        "bearer-secret", "session-secret", "worker-secret", "api-secret",
        "password-secret", "totp-secret", "query-secret", "private-key-secret",
    ):
        assert secret not in cleaned
    assert "[REDACTED]" in cleaned
    assert "safe=1" in cleaned
    patch = (ROOT / "app" / "linux_worker_diagnostics_patch.py").read_text(encoding="utf-8")
    assert 'archive.writestr("server-extension-state.json", _redact_diagnostic_text(' in patch
    assert 'archive.writestr("device-summary.json", _redact_diagnostic_text(' in patch
    assert 'archive.writestr("pairing.log", _redact_diagnostic_text(' in patch

def test_worker_upgrade_control_plane_evidence_projects_only_exact_ack():
    from app.linux_worker_diagnostics_patch import _upgrade_control_plane_evidence
    commit = "a" * 40
    worker = {"metadata": {
        "server_update_sync": {
            "target_commit": commit, "scheduled_commit": commit, "attempts": 2, "state": "failed",
            "schedule_receipt": {
                "target_commit": commit, "attempt": 2, "request_id": "cmd_" + "b" * 32,
                "unit": "chat2api-worker-upgrade-1798298277-3367827", "kind": "new-unit-acknowledged",
                "accepted_at": "2026-12-26T15:48:20.761Z",
            },
            "last_error": "arbitrary-private-text",
        },
        "worker_upgrade": {
            "state": "failed", "stage": "stale-timeout", "percent": 2,
            "started_at": "2026-12-26T15:48:20Z", "updated_at": "2026-12-26T16:03:23Z",
            "message": "arbitrary-private-text", "history": [{"message": "arbitrary-private-text"}],
        },
    }}
    proof = _upgrade_control_plane_evidence(worker)
    assert proof["evidence_scope"] == "server-record-only-not-physical-start-or-terminal"
    assert proof["target_commit"] == commit and proof["scheduled_commit"] == commit
    assert proof["attempts"] == 2 and proof["upgrade_stage"] == "stale-timeout"
    assert proof["upgrade_percent"] == 2 and proof["upgrade_updated_at"] == "2026-12-26T16:03:23Z"
    assert proof["schedule_receipt"]["unit"] == "chat2api-worker-upgrade-1798298277-3367827"
    assert proof["schedule_receipt"]["evidence"] == "control-plane-acknowledgement-only"
    assert "arbitrary-private-text" not in str(proof)
    worker["metadata"]["server_update_sync"]["schedule_receipt"]["attempt"] = 3
    assert _upgrade_control_plane_evidence(worker)["schedule_receipt"] is None


def test_worker_upgrade_control_plane_evidence_absent_invalid_and_both_zip_paths():
    from app.linux_worker_diagnostics_patch import _upgrade_control_plane_evidence

    empty = _upgrade_control_plane_evidence({})
    assert empty["schedule_receipt"] is None and empty["target_commit"] is None
    invalid = _upgrade_control_plane_evidence({"metadata": {
        "server_update_sync": {"target_commit": "arbitrary-private-text", "attempts": True, "state": "arbitrary-private-text"},
        "worker_upgrade": {"stage": "arbitrary-private-text", "updated_at": "arbitrary-private-text", "percent": 101}
    }})
    assert invalid["target_commit"] is invalid["attempts"] is invalid["sync_state"] is None
    assert invalid["upgrade_stage"] is invalid["upgrade_updated_at"] is invalid["upgrade_percent"] is None
    assert "arbitrary-private-text" not in str(invalid)
    source = (ROOT / "app" / "linux_worker_diagnostics_patch.py").read_text(encoding="utf-8")
    assert 'archive.writestr("worker-upgrade-control-plane.json", json.dumps(_upgrade_control_plane_evidence(worker)' in source
    assert 'archive.writestr(prefix + "/worker-upgrade-control-plane.json", json.dumps(_upgrade_control_plane_evidence(worker)' in source

def test_diagnostic_zip_includes_control_plane_and_local_evidence_without_new_commands():
    import io
    import json
    import zipfile
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.admin_auth import SESSION_COOKIE
    from app.linux_worker_diagnostics_patch import install_linux_worker_diagnostics_patch

    worker = {"worker_id": "wrk_test", "metadata": {
        "worker_slot": 1,
        "server_update_sync": {"target_commit": "a" * 40, "scheduled_commit": "a" * 40, "attempts": 1, "state": "failed"},
        "worker_upgrade": {"state": "failed", "stage": "stale-timeout", "percent": 2, "message": "private-fixture-message"},
    }}
    calls = []
    async def send(worker_id, command, arguments, *, wait, timeout):
        calls.append((worker_id, command))
        assert worker_id == "wrk_test" and arguments == {} and wait is True
        if command == "get_logs":
            return {"result": {"ok": True, "logs": 'upgrade_evidence_receipt={"status":"unavailable"}\n'}}
        assert command == "test_proxy"
        return {"result": {"ok": False, "error": "fixture"}}

    app = FastAPI()
    app.state.admin_sessions = SimpleNamespace(authenticate=lambda value: value == "fixture")
    app.state.linux_workers = SimpleNamespace(data={"workers": {"wrk_test": worker}}, list_public=lambda: [worker])
    app.state.registry = SimpleNamespace(clients={}, sockets={})
    app.state.linux_worker_installs = SimpleNamespace(list_admin=lambda: [{
        "worker_id": "wrk_test", "metadata": {
            "device_id": "dev_test", "device_authority_revision": 124, "install_kind": "device",
        },
    }])
    app.state.send_linux_worker_command = send
    install_linux_worker_diagnostics_patch(app)
    with TestClient(app) as client:
        unauth = client.get("/api/admin/linux-worker/wrk_test/diagnostics/logs")
        assert unauth.status_code == 401 and calls == []
        for url, name, expected in (
            ("/api/admin/linux-worker/wrk_test/diagnostics/logs", "worker-upgrade-control-plane.json",
             [("wrk_test", "get_logs"), ("wrk_test", "test_proxy")]),
            ("/api/admin/linux-devices/dev_test/diagnostics/logs", "workers/slot-1-wrk_test/worker-upgrade-control-plane.json",
             [("wrk_test", "get_logs")]),
        ):
            calls.clear()
            response = client.get(url, cookies={SESSION_COOKIE: "fixture"})
            assert response.status_code == 200, response.text[:200] if response.status_code != 200 else ""
            assert calls == expected
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                raw = archive.read(name)
                evidence = json.loads(raw)
                assert evidence["schedule_receipt"] is None
                assert evidence["upgrade_stage"] == "stale-timeout"
                assert evidence["evidence_scope"] == "server-record-only-not-physical-start-or-terminal"
                assert b"private-fixture-message" not in raw
