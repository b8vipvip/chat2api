from pathlib import Path
import subprocess

from app.runtime_contract import RELEASE_VERSION as CURRENT_RELEASE_VERSION
from app.linux_worker_diagnostics_patch import _patch_bootstrap as patch_diagnostics_bootstrap
from app.linux_worker_initialize_patch import _patch_bootstrap as patch_initialize_bootstrap
from app.linux_worker_install_ux_patch import _patch_bootstrap as patch_install_ux_bootstrap
from app.linux_worker_upgrade_patch import _patch_bootstrap as patch_upgrade_bootstrap


ROOT = Path(__file__).resolve().parents[1]


def test_bootstrap_installs_v44_agent_and_fixed_online_upgrade_helper():
    source = (ROOT / "scripts" / "bootstrap_linux_worker.sh").read_text(encoding="utf-8")
    patched = patch_upgrade_bootstrap(patch_initialize_bootstrap(patch_diagnostics_bootstrap(patch_install_ux_bootstrap(source))))
    assert "${WORKER_DIR}/scripts/linux_worker_device_controller.py" in patched
    assert 'install -o root -g root -m 755 "$WORKER_DIR/scripts/linux_worker_upgrade.sh" /usr/local/sbin/chat2api-worker-upgrade' in patched
    assert "/usr/local/sbin/chat2api-worker-upgrade" in patched
    assert 'echo "Worker Agent: 0.3.14 (支持后台一键更新 / 实时进度)"' in patched


def test_online_upgrade_helper_and_agent_shim_have_valid_syntax():
    shell = subprocess.run(["bash", "-n", str(ROOT / "scripts" / "linux_worker_upgrade.sh")], capture_output=True, text=True, check=False)
    assert shell.returncode == 0, shell.stderr
    python = subprocess.run(["python", "-m", "py_compile", str(ROOT / "scripts" / "linux_worker_agent_v44.py")], capture_output=True, text=True, check=False)
    assert python.returncode == 0, python.stderr


def test_worker_upgrade_ui_has_update_button_live_polling_and_one_time_compatibility_path():
    source = (ROOT / "app" / "admin_linux_worker_upgrade_v44.js").read_text(encoding="utf-8")
    for token in ('button.textContent = "更新"', "/upgrade-status", "setTimeout(tick, 1000)", 'button.textContent = `更新 ${', "needs_bootstrap_once", "复制启用命令", "实时进度记录"):
        assert token in source
    result = subprocess.run(["node", "--check", str(ROOT / "app" / "admin_linux_worker_upgrade_v44.js")], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


def test_online_upgrade_control_plane_is_worker_authenticated_and_progress_survives_agent_restart():
    source = (ROOT / "app" / "linux_worker_upgrade_patch.py").read_text(encoding="utf-8")
    helper = (ROOT / "scripts" / "linux_worker_upgrade.sh").read_text(encoding="utf-8")
    entry = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    runtime = (ROOT / "app" / "runtime_contract.py").read_text(encoding="utf-8")
    for token in ('@app.post("/api/workers/{worker_id}/upgrade-progress")','store.authenticate(worker_id, token)','@app.post("/api/admin/linux-workers/{worker_id}/upgrade")','"upgrade_worker"','needs_bootstrap_once','TARGET_AGENT_VERSION = LINUX_WORKER_DEVICE_CONTROLLER_VERSION'):
        assert token in source
    assert 'systemd-run --quiet --collect --no-block' in helper
    assert 'X-Worker-Token' in helper
    assert 'bash "$bootstrap" --server "$SERVER_URL" --upgrade' in helper
    assert "install_linux_worker_upgrade_patch(app)" in entry
    assert entry.index("install_linux_worker_initialize_patch(app)") < entry.index("install_linux_worker_upgrade_patch(app)")
    assert entry.rindex("install_worker_disable_authority_patch(app)") > entry.rindex("install_server_worker_sync_patch(app)")
    assert 'LEGACY_SERVER_RUNTIME_VERSION = "0.22.62"' in runtime
    assert f'CHROME_BRIDGE_BUNDLE_VERSION = "{CURRENT_RELEASE_VERSION}"' in runtime
    assert '"linux_worker_online_upgrade": True' in runtime
    assert '"linux_worker_upgrade_live_progress": True' in runtime
    assert '"linux_worker_sudoers_guard": True' in runtime
    assert '"linux_worker_autoreload_self_heal": True' in runtime
    assert '"linux_worker_disable_authority": True' in runtime


def test_installed_device_controller_version_matches_server_upgrade_target_and_enrollment():
    from app.runtime_contract import LINUX_WORKER_DEVICE_CONTROLLER_VERSION
    from app.linux_worker_upgrade_patch import TARGET_AGENT_VERSION

    controller = (ROOT / "scripts" / "linux_worker_device_controller.py").read_text(encoding="utf-8")
    bootstrap = (ROOT / "scripts" / "bootstrap_linux_worker.sh").read_text(encoding="utf-8")
    device_authority = (ROOT / "app" / "linux_worker_device_authority_v124_patch.py").read_text(encoding="utf-8")
    assert TARGET_AGENT_VERSION == LINUX_WORKER_DEVICE_CONTROLLER_VERSION == "0.3.14"
    assert f'AGENT_VERSION = "{TARGET_AGENT_VERSION}"' in controller
    assert f'agent_version:"{TARGET_AGENT_VERSION}"' in bootstrap
    assert "LINUX_WORKER_DEVICE_CONTROLLER_VERSION" in device_authority


def test_server_authorized_default_fallback_survives_v13_worker_send_wrapping():
    from app.v13_patch import _server_routing_model

    target = {"model": "gpt-5.6-sol"}
    options = {"model": "gpt-5.6-sol", "_chat2api_server_routing_model": "default"}
    assert _server_routing_model(target, options) == "default"
    assert "_chat2api_server_routing_model" not in options
    assert _server_routing_model(target, {"model": "gpt-5.6-sol"}) == "gpt-5.6-sol"
    assert _server_routing_model(target, {"_chat2api_server_routing_model": "gpt-5.5"}) == "gpt-5.5"
