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
