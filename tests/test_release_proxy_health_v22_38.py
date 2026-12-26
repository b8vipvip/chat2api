from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_network_health_v56_retires_proxy_cell_repaint_loop() -> None:
    source = read("app/admin_linux_worker_chinese_progress.js")
    stable = read("app/linux_worker_table_stability_patch.py")
    assert "__CHAT2API_LINUX_WORKER_NETWORK_HEALTH_V56__" in source
    assert '__CHAT2API_LINUX_WORKER_PROXY_HEALTH_V55__ = "retired-by-v56"' in source
    assert "observedProxyCells" not in source
    assert "observeProxyCell" not in source
    assert "proxyCell.innerHTML" not in source
    assert "progressCell.innerHTML" not in source
    assert 'new MutationObserver(() => syncDom()).observe(tbody, {childList:true,subtree:false})' in source
    assert 'globalThis.__CHAT2API_LINUX_WORKER_CHINESE_PROGRESS_V22_18__=true;' in stable


def test_network_column_owns_proxy_health_and_proxy_column_is_hidden() -> None:
    source = read("app/admin_linux_worker_chinese_progress.js")
    for token in ('#view-linux-workers th:nth-child(7)','#view-linux-workers td:nth-child(7){display:none!important}','#view-linux-workers td:nth-child(6)::before','#view-linux-workers td:nth-child(6)::after','cell.dataset.chat2apiNetworkMain = view.main','cell.dataset.chat2apiNetworkSub = view.sub','cell.dataset.chat2apiNetworkTone = view.tone','cell.dataset.chat2apiNetworkOwner = "v56"','"网络正常"','"网络异常"','"GPT正常"','"GPT异常"','command:"test_proxy"',"HEALTH_TTL_MS = 60000","HEALTH_RETRY_MS = 20000",'parseProbe(result, "network_access")','"chatgpt_home","conversation_route","sentinel_route"'):
        assert token in source


def test_network_health_script_parses() -> None:
    result = subprocess.run(["node", "--check", str(ROOT / "app" / "admin_linux_worker_chinese_progress.js")], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


def test_release_versions_are_explicit_and_consistent() -> None:
    runtime = read("app/runtime_contract.py")
    manifest = json.loads(read("chrome_extension/manifest.json"))
    marker = read("chrome_extension/content_bundle_marker_v48.js")
    marker71 = read("chrome_extension/content_bundle_marker_v71.js")
    preflight = read("chrome_extension/background_runtime_preflight_v48.js")
    contract = read("chrome_extension/content_runtime_contract_v48.js")
    contract71 = read("chrome_extension/content_runtime_contract_v71.js")
    package = read("app/__init__.py")
    project = read("pyproject.toml")
    # The unified release may advance, but every independently shipped copy
    # must still advertise that exact version.
    release_match = re.search(r'^RELEASE_VERSION = "(\d+\.\d+\.\d+)"$', runtime, re.MULTILINE)
    assert release_match is not None, "runtime must declare an explicit release version"
    release = release_match.group(1)
    for name in ("SERVER_RUNTIME_VERSION", "CHROME_BRIDGE_VERSION", "CHROME_BRIDGE_BUNDLE_VERSION"):
        assert re.findall(rf'^{name} = "(.*?)"$', runtime, re.MULTILINE) == [release], name
    assert manifest["version"] == release
    assert f'bundle: "{release}"' in marker
    assert f'bundle: "{release}"' in marker71
    assert f'REQUIRED_BUNDLE = "{release}"' in preflight
    assert f'REQUIRED_BUNDLE = "{release}"' in contract
    assert f'REQUIRED_BUNDLE = "{release}"' in contract71
    assert '__version__ = "0.7.4"' in package
    assert 'version = "0.7.4"' in project

    for token in (
        '"network_response_recovery": True',
        '"network_response_parser_v62": True',
        '"linux_worker_master_switch": True',
        '"linux_worker_disable_authority": True',
        '"worker_live_occupancy": True',
        '"worker_device_name_column": True',
        '"worker_pairing_rename": True',
        '"multimodal_upload_confirmation_v64": True',
        '"multimodal_upload_v68": True',
        '"api_key_console_v68": True',
        '"rich_response_v69": True',
        '"request_response_epoch_v69": True',
        '"worker_content_runtime_epoch_v71": True',
        '"linux_worker_proxy_health_facets": True',
        '"active_rate_limit_terminal_error": True',
        '"routed_dispatch_terminal_error": True',
        '"unexpected_route_close_terminal_v91": True',
        '"admin_single_render_owner": True',
        '"worker_disabled_window_guard_v86": True',
        '"successful_route_preservation_v86": True',
        '"runtime_preflight_fast_path_v86": True',
        '"request_prompt_viewer_repair_v86": True',
        '"runtime_preflight_budget_v87": True',
        '"capacity_scheduler_v58": True',
        '"server_side_same_api_fifo_v58": False',
        '"same_api_parallel_requests": True',
        '"worker_single_route_authority_v30": True',
        '"window_observer_v90": True',
        '"browser_side_same_api_queue": False',
        '"speculative_worker_windows": False',
        '"worker_key_capacity_fifo_queue": False',
        '"worker_sequential_affinity_v27": False',
        '"worker_single_route_v28": False',
        '"worker_strict_api_fifo_v29": False',
        '"window_affinity_v87": False',
        '"healthy_spare_lease_refresh_v87": False',
        '"stale_route_window_cleanup_v87": False',
        '"worker_window_fifo_manager_v88": False',
        '"worker_window_lifecycle_observer_v88": False',
        '"request_window_observability_v117": False',
    ):
        assert token in runtime


def test_release_workflow_creates_one_release_per_runtime_version() -> None:
    workflow = read(".github/workflows/release.yml")
    assert "workflow_run:" in workflow
    assert "branches: [main]" in workflow
    assert "workflow_dispatch:" in workflow
    assert "contents: write" in workflow
    assert 'tag=v{server}' in workflow
    # An authenticated paginated release list also includes drafts. The old
    # view-only check treated an API error as absence and allowed image push
    # and manifest replacement on subsequent successful workflow triggers.
    assert 'gh api --paginate --slurp "repos/$GITHUB_REPOSITORY/releases?per_page=100"' in workflow
    assert 'chat2api_release_state.py inspect "$work/releases.json" "$TAG"' in workflow
    assert "steps.existing.outputs.action == 'create'" in workflow
    assert "steps.existing.outputs.action == 'reuse'" in workflow
    assert '--draft' in workflow
    assert '--verify-tag' in workflow
    assert '--clobber' not in workflow
    assert 'gh release create "$TAG"' in workflow
    assert '--target "$SOURCE_SHA"' in workflow
    assert '--generate-notes' in workflow
