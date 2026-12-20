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

    assert 'if command == "cleanup_device"' in controller
    assert 'if not primary:' in controller.split('if command == "cleanup_device":', 1)[1].split('if command == "test_proxy":', 1)[0]
    cleanup = helper.split("cleanup_device() {", 1)[1].split("\nresource_diagnostic_paths()", 1)[0]
    assert 'apt-get clean' in cleanup
    assert 'journalctl --vacuum-time=14d' in cleanup
    for forbidden in ("systemctl restart", "rm -rf", "PROFILE_DIR", "xray.json", "worker.json"):
        assert forbidden not in cleanup
    assert 'cleanup-device) cleanup_device ;;' in helper
    assert '"cleanup_device"' in authority
    assert '@app.post("/api/admin/linux-devices/{device_id}/cleanup")' in authority
    assert 'data-device-cleanup=' in ui
    assert 'deviceCleanup' in ui
    assert '清理中…' in ui
