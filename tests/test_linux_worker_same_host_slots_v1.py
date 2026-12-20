from pathlib import Path
import subprocess

from app.runtime_contract import RELEASE_VERSION

ROOT = Path(__file__).resolve().parents[1]


def test_v127_single_device_controller_retires_per_slot_agents_and_installers():
    runtime = (ROOT / "app" / "runtime_contract.py").read_text(encoding="utf-8")
    docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    bootstrap = (ROOT / "scripts" / "bootstrap_linux_worker.sh").read_text(encoding="utf-8")
    assert f'SERVER_RUNTIME_VERSION = "{RELEASE_VERSION}"' in runtime.splitlines()
    assert '"linux_worker_device_controller_agent_v127": True' in runtime
    assert '"linux_worker_shared_device_pairing_v127": False' in runtime
    assert '"linux_worker_shared_device_proxy_v127": True' in runtime
    assert '"linux_worker_profile_only_isolation_v127": True' in runtime
    assert '"linux_worker_same_host_slots_v1": False' in runtime
    assert 'linux_worker_device_controller.py' in bootstrap
    assert 'linux_worker_slot_agent.py' not in docker
    assert 'linux_worker_slot_install.sh' not in docker
    assert 'linux_worker_slot_install_reported.sh' not in docker


def test_worker_add_uses_own_authorization_and_shares_device_proxy():
    authority = (ROOT / "app" / "linux_worker_device_authority_v124_patch.py").read_text(encoding="utf-8")
    ui = (ROOT / "app" / "admin_linux_device_authority_v124.js").read_text(encoding="utf-8")
    assert '"provision_worker"' in authority
    assert 'shared_device_pairing' in authority
    assert 'shared_device_proxy' in authority
    assert 'profile_only_isolation' in authority
    add = authority.split('async def add_linux_device_worker',1)[1].split('@app.delete',1)[0]
    assert 'pairing_id' not in add
    assert 'proxy_id' not in add
    assert 'create_install(' not in add
    assert 'auth.reserve("linux:" + device_id' in add
    service = (ROOT / "app" / "worker_authorization.py").read_text(encoding="utf-8")
    assert '"shared_pairing": False' in service
    assert '"provision_worker"' in service
    assert 'linux_worker_slot_install' not in authority
    assert 'slot_installations' not in authority
    assert 'id="linuxAddWorkerV124"' not in ui
    assert 'Worker ${r.worker_slot} 已由设备总控 Agent 创建' in ui


def test_v127_device_and_worker_ui_contract():
    ui = (ROOT / "app" / "admin_linux_device_authority_v124.js").read_text(encoding="utf-8")
    device_header = ui.split('id="linuxDeviceTableV124"', 1)[1].split('</thead>', 1)[0]
    worker_header = ui.split('id="linuxWorkerTableV155"', 1)[1].split('</thead>', 1)[0]
    assert '<th>设备状态</th>' in device_header
    assert '<th>Worker数量</th>' in device_header
    assert '<th>Worker ID</th>' not in device_header
    assert '<th>ChatGPT</th>' not in device_header
    assert '<th>Worker ID</th>' in worker_header
    assert '<th>ChatGPT</th>' in worker_header
    assert 'deviceInstallStatus' in ui
    manager = ui.split('function renderManager()', 1)[1].split('function renamePairingHeader', 1)[0]
    workers = ui.split('function renderWorkers()', 1)[1].split('function renderManager()', 1)[0]
    assert 'data-worker-action="initialize"' not in manager
    assert 'data-login-worker=' not in manager
    assert 'data-diagnostics=' not in manager
    assert 'data-worker-action="initialize"' in workers
    assert 'data-login-worker=' in workers
    assert 'data-diagnostics=' in workers


def test_controller_and_root_helper_parse():
    py = subprocess.run(['python','-m','py_compile',str(ROOT/'scripts/linux_worker_device_controller.py')],capture_output=True,text=True,check=False)
    assert py.returncode == 0, py.stderr
    sh = subprocess.run(['bash','-n',str(ROOT/'scripts/linux_worker_device_controller_helper.sh')],capture_output=True,text=True,check=False)
    assert sh.returncode == 0, sh.stderr


def test_linux_device_cleanup_is_controller_only_and_never_touches_worker_state():
    controller = (ROOT / "scripts" / "linux_worker_device_controller.py").read_text(encoding="utf-8")
    helper = (ROOT / "scripts" / "linux_worker_device_controller_helper.sh").read_text(encoding="utf-8")
    authority = (ROOT / "app" / "linux_worker_device_authority_v124_patch.py").read_text(encoding="utf-8")
    ui = (ROOT / "app" / "admin_linux_device_authority_v124.js").read_text(encoding="utf-8")

    assert 'if command in {"cleanup_device", "preview_device_cleanup"}' in controller
    assert 'if not primary:' in controller.split('if command in {"cleanup_device", "preview_device_cleanup"}:', 1)[1].split('if command == "test_proxy":', 1)[0]
    cleanup = helper.split("cleanup_device() {", 1)[1].split("\nremove_worker() {", 1)[0]
    assert 'apt-get clean' in cleanup
    assert 'journalctl --vacuum-time=14d' in cleanup
    assert 'command -v fuser' in cleanup
    assert '("/tmp", 7), ("/var/tmp", 30)' in cleanup
    assert 'info.st_uid != 0 or info.st_nlink != 1' in cleanup
    assert 'check.returncode != 1 or check.stderr' in cleanup
    assert 'os.unlink(entry.name, dir_fd=fd)' in cleanup
    assert 'os.O_NOFOLLOW' in cleanup and 'stat.S_ISREG' in cleanup
    assert 'RuntimeMaxSec=165s' in cleanup and 'ProtectSystem=strict' in cleanup
    assert 'candidates >= 128' in cleanup and '256 * 1024 * 1024' in cleanup
    assert 'cleanup-preview' in ui and 'body:{confirmation}' in ui
    assert 'cleanup_previews.pop(device_id, None)' in authority
    assert 'system_temp_cleanup_requires_fuser' in cleanup
    for forbidden in ("systemctl restart", "rm -rf", "PROFILE_DIR", "xray.json", "worker.json"):
        assert forbidden not in cleanup
    assert 'cleanup-device) cleanup_device ;;' in helper
    assert '"cleanup_device"' in authority
    assert '@app.post("/api/admin/linux-devices/{device_id}/cleanup")' in authority
    assert 'data-device-cleanup=' in ui
    assert 'deviceCleanup' in ui
    assert '清理中…' in ui


def test_linux_worker_delete_requires_verified_host_slot_removal():
    patch = (ROOT / "app" / "linux_worker_patch.py").read_text(encoding="utf-8")
    controller = (ROOT / "scripts" / "linux_worker_device_controller.py").read_text(encoding="utf-8")
    helper = (ROOT / "scripts" / "linux_worker_device_controller_helper.sh").read_text(encoding="utf-8")
    ui = (ROOT / "app" / "admin_linux_device_authority_v124.js").read_text(encoding="utf-8")

    delete_route = patch.split('@app.delete("/api/admin/linux-workers/{worker_id}")', 1)[1].split('@app.post("/api/admin/linux-workers/{worker_id}/commands")', 1)[0]
    assert 'send_worker_command(' in delete_route
    assert '"remove_worker_slot"' in delete_route
    assert 'locks.setdefault(device_id, asyncio.Lock())' in delete_route
    assert 'controller_meta.get("device_id_v124")' in delete_route
    assert 'provision_state": "deprovisioning"' in delete_route
    assert 'pending_task.cancel()' in delete_route
    assert 'if exc.status_code != 504' in delete_route
    assert 'provision_state": previous_provision_state' in delete_route
    assert delete_route.index('provision_state": "deprovisioning"') < delete_route.index('"remove_worker_slot"')
    assert 'store.data.get("workers", {}).pop(worker_id, None)' in delete_route
    assert 'store._save()' in delete_route
    assert delete_route.index('result.get("ok") is not True') < delete_route.index('store.data.get("workers", {}).pop(worker_id, None)')
    assert delete_route.index('login_sessions.revoke(worker_id)') > delete_route.index('result.get("ok") is not True')
    assert 'if not primary:' in controller.split('if command == "remove_worker_slot":', 1)[1].split('if command in {"cleanup_device", "preview_device_cleanup"}:', 1)[0]
    assert '_run_helper("remove-worker", child_slot' in controller
    removal = controller.split('if command == "remove_worker_slot":', 1)[1].split('if command in {"cleanup_device", "preview_device_cleanup"}:', 1)[0]
    assert 'worker_registry_missing_host_artifacts_present' in removal

    removal = helper.split('remove_worker() {', 1)[1].split('resource_diagnostic_paths() {', 1)[0]
    assert '(( SLOT >= 2 ))' in removal
    assert 'slot_lock' in helper
    assert 'flock -x 9' in helper
    assert 'flock -x "$lock_fd"' in helper
    assert 'systemctl disable --now "$CHROME_UNIT"' in removal
    assert 'systemctl disable --now "$XVFB_UNIT"' in removal
    assert 'rm -rf --one-file-system -- "$PROFILE_DIR"' in removal
    assert 'shared_xray' in removal
    assert '不会撤销授权' in ui


def test_linux_device_uninstall_is_scheduled_by_primary_and_scoped_to_chat2api():
    controller = (ROOT / "scripts" / "linux_worker_device_controller.py").read_text(encoding="utf-8")
    helper = (ROOT / "scripts" / "linux_worker_device_controller_helper.sh").read_text(encoding="utf-8")
    authority = (ROOT / "app" / "linux_worker_device_authority_v124_patch.py").read_text(encoding="utf-8")
    ui = (ROOT / "app" / "admin_linux_device_authority_v124.js").read_text(encoding="utf-8")

    command = controller.split('if command == "uninstall_device":', 1)[1].split('if command in {"cleanup_device", "preview_device_cleanup"}:', 1)[0]
    assert 'if not primary:' in command
    assert '_run_helper("uninstall-device", 1' in command
    uninstall = helper[helper.index("uninstall_device() {"):helper.index("resource_diagnostic_paths() {")]
    assert 'chat2api-device-uninstall.service' in uninstall
    assert 'chat2api-device-uninstall.timer' in uninstall
    assert 'systemctl enable --now chat2api-device-uninstall.timer' in uninstall
    assert 'systemd-run --quiet --unit=chat2api-device-uninstall' not in uninstall
    assert 'chat2api-worker-agent.service' in uninstall
    assert 'chat2api-chrome-slot' in uninstall
    assert '/opt/chat2api-worker' in uninstall
    assert '/etc/chat2api-worker' in uninstall
    assert '/var/lib/chat2api-worker' in uninstall
    assert '/home/chat2api/.config/chat2api-chrome-worker-$(printf' in uninstall
    assert '/home/chat2api/.config/chat2api-chrome-worker-*' not in uninstall
    assert '/etc/chat2api-worker-slot*' not in uninstall
    assert 'for slot in $(seq 1 32)' in uninstall
    assert 'google_chrome_package' in uninstall
    assert 'uninstall-device) uninstall_device ;;' in helper
    deletion = authority.split('@app.delete("/api/admin/unified-devices")', 1)[1].split('@app.get("/api/admin/linux-legacy-records")', 1)[0]
    assert 'send_linux_worker_command(' in deletion
    assert '"uninstall_device"' in deletion
    assert 'controller_slot != 1' in deletion
    assert '中心端记录保持不变' in deletion

    assert '"uninstall_device"' in authority
    assert 'send_linux_worker_command(' in authority
    assert '暂不删除设备' in authority
    assert 'device_key:"linux:"+id' in ui


def test_linux_device_delete_waits_for_host_completion_receipt_before_server_revocation():
    authority = (ROOT / "app" / "linux_worker_device_authority_v124_patch.py").read_text(encoding="utf-8")
    authorization = (ROOT / "app" / "worker_authorization.py").read_text(encoding="utf-8")
    controller = (ROOT / "scripts" / "linux_worker_device_controller.py").read_text(encoding="utf-8")
    helper = (ROOT / "scripts" / "linux_worker_device_controller_helper.sh").read_text(encoding="utf-8")
    ui = (ROOT / "app" / "admin_linux_device_authority_v124.js").read_text(encoding="utf-8")

    deletion = authority.split('@app.delete("/api/admin/unified-devices")', 1)[1].split(
        '@app.post("/api/workers/device-uninstall/complete")', 1)[0]
    receipt = authority.split('@app.post("/api/workers/device-uninstall/complete")', 1)[1].split(
        '@app.get("/api/admin/linux-legacy-records")', 1)[0]
    assert '"uninstall_state": "scheduling"' in deletion
    assert '"uninstall_state": "scheduled"' in deletion
    assert '"uninstall_state": "schedule_unknown"' in deletion
    assert "uninstall_token_hashes" in deletion
    assert '"completion_token": completion_token' in deletion
    assert '"pending": True' in deletion and '"deleted": False' in deletion
    assert deletion.index('"uninstall_state": "scheduled"') < deletion.index('"pending": True')
    assert deletion.index('latest_uninstall_state == "completed"') < deletion.index('"uninstall_state": "scheduled"')
    assert "token_hash(completion_token)" in deletion
    assert "secrets.compare_digest" in receipt
    assert 'metadata.get("uninstall_state") not in {"scheduling", "scheduled", "schedule_unknown"}' in receipt
    assert 'metadata.get("uninstall_state") == "completed"' in receipt
    assert 'metadata={"uninstall_state": "completed"' in receipt
    assert "already_completed" in receipt
    assert "_delete_install_and_enrollment(app, plan[\"install_id\"])" not in receipt

    reserve = authorization.split("async def reserve(", 1)[1].split("def by_slot(", 1)[0]
    assert 'uninstall_state in {"scheduling", "scheduled", "schedule_unknown"}' in reserve
    assert 'uninstall_state == "completed"' in reserve
    prepare = authorization.split("async def prepare(", 1)[1].split("def schedule(", 1)[0]
    assert '"completed"}' in prepare

    command = controller.split('if command == "uninstall_device":', 1)[1].split(
        'if command in {"cleanup_device", "preview_device_cleanup"}:', 1)[0]
    assert 'extra_args=(server_url, device_id, completion_token)' in command
    assert "device_uninstall_invalid_receipt" in command
    assert "api/workers/device-uninstall/complete" in helper
    assert "CHAT2API_UNINSTALL_TOKEN" in helper
    assert "receipt.json" in helper
    assert helper.index('receipt_dir="/var/lib/chat2api-device-uninstall"') < helper.index('systemctl disable --now "$unit"')
    assert 'chat2api-device-uninstall.service' in helper
    assert 'chat2api-device-uninstall.timer' in helper
    assert 'OnActiveSec=1s' in helper and 'OnBootSec=' not in helper
    assert 'ExecStartPre=/bin/sleep 15' in helper
    assert 'ConditionPathExists=/var/lib/chat2api-device-uninstall/receipt.json' in helper
    assert 'Restart=on-failure' in helper and 'RestartSec=60' in helper
    assert 'Type=simple' in helper
    assert 'systemctl enable chat2api-device-uninstall.service' in helper
    assert 'systemctl enable --now chat2api-device-uninstall.timer' in helper
    assert helper.count('systemctl disable chat2api-device-uninstall.service') >= 3
    assert 'fsync(stream.fileno())' in helper and 'fsync(dir_fd)' in helper
    assert 'systemd-run --quiet --unit=chat2api-device-uninstall' not in helper
    assert 'rm -f -- "$receipt_file" "$receipt_file.tmp"' in helper
    callback = helper.split('while true; do', 1)[1].split('done', 1)[0]
    assert 'curl -fsS' in callback
    assert 'sleep 60' in callback
    assert 'exit 8' not in callback
    assert "uninstallPending" in ui
    assert "等待主机确认" in ui

def test_deprovisioning_state_is_not_reprovisioned_after_agent_restart():
    authorization = (ROOT / "app" / "worker_authorization.py").read_text(encoding="utf-8")
    provision = authorization.split("async def provision(", 1)[1]
    state_guard = provision.split("child_id = child[\"worker_id\"]", 1)[0]
    assert '"provisioning", "provisioning_unknown"' in state_guard
    assert '"deprovisioning"' not in state_guard
    assert "provision_state" in state_guard
