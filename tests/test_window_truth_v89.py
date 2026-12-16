from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_v89_browser_truth_refresh_is_retired_and_v90_observer_is_loaded() -> None:
    entry = text("chrome_extension/background_entry.js")
    for retired in (
        "background_window_manager_v88.js",
        "background_window_lifecycle_observer_v88.js",
        "background_window_truth_refresh_v89.js",
    ):
        assert f'"{retired}"' not in entry
    assert '"conversation_routing.js"' in entry
    assert '"background_window_observer_v90.js"' in entry
    assert '"background_window_refresh_v129.js"' in entry
    assert '__CHAT2API_WINDOW_OBSERVER_V90__?.report?.(true)' in entry


def test_v129_refresh_bridge_forces_a_fresh_v90_physical_report() -> None:
    source = text("chrome_extension/background_window_refresh_v129.js")
    assert 'message?.type !== "window.manager.refresh"' in source
    assert "observer.reportInFlight" in source
    assert "await observer.report(true)" in source
    assert 'type: "window.manager.refresh.result"' in source
    assert 'globalThis.__CHAT2API_WINDOW_OBSERVER_V90__' in source


def test_legacy_v89_refresh_source_remains_inspectable_but_v90_observer_owns_reporting() -> None:
    source = text("chrome_extension/background_window_truth_refresh_v89.js")
    observer = text("chrome_extension/background_window_observer_v90.js")
    assert 'message?.type === "window.manager.refresh"' in source
    assert "physical.reconcile()" in source
    assert "manager.reconcile(true)" in source
    assert "manager.report(true)" in source
    assert 'refreshPhysicalTruth("service-worker-start")' in source
    assert "updated_at_ms" in source

    assert 'policy: "observe-only-single-route-authority-v90"' in observer
    assert "state.reconcile = liveRoutes" in observer
    assert "state.report = report" in observer
    assert 'const POOL_KEY = "__CHAT2API_PERSISTENT_WINDOW_POOL_V132__"' in observer
    assert 'window_decision_authority: pool ? "persistent-window-pool-v132" : "conversation-routing-v30"' in observer
    assert 'logical_route_authority: "conversation-routing-v30"' in observer
    assert "decision_authority: false" in observer
    assert "chrome.windows.create" not in observer
    assert "chrome.windows.remove" not in observer


def test_server_never_promotes_cached_active_rows_without_fresh_proof() -> None:
    source = text("app/window_manager_v88_patch.py")
    assert "LIVE_TRUTH_REVISION = 90" in source
    assert "LIVE_TRUTH_MIN_BUNDLE = (0, 8, 27)" in source
    assert '"type": "window.manager.refresh"' in source
    assert "_inventory_verified_at(row) > before.get(client_id, 0)" in source
    assert "if live_verified and login_ready:" in source
    assert '"cached_active_rows_suppressed"' in source
    assert 'truth_status = "upgrade-required"' in source
    verified_index = source.index("if live_verified and login_ready:", source.index("def window_rows"))
    append_index = source.index("active.append(item)", verified_index)
    next_closed_loop = source.index('for raw in snapshot.get("closed")', verified_index)
    assert verified_index < append_index < next_closed_loop


def test_admin_surfaces_verified_standby_and_suppressed_history_state() -> None:
    ui = text("app/admin_window_manager_v88.js")
    worker_ui = text("app/admin_extension_columns.js")
    retired = text("app/admin_worker_presentation_v66.js")
    assert "wmTruthStatus" in ui
    assert "实时物理核验" in ui
    assert "历史缓存" in ui
    assert "当前窗口数" in ui
    assert "正在接待" in ui
    assert "已关闭" in ui
    assert '{key: "occupancy", label: "请求 / 当前窗口"}' in worker_ui
    assert 'api("/api/admin/window-manager")' in worker_ui
    assert "function truthByClient(payload)" in worker_ui
    assert "current_window_count" in worker_ui
    assert 'retired_renderer: true' in retired


def test_v89_javascript_syntax() -> None:
    node = shutil.which("node")
    if not node:
        return
    for filename in (
        "chrome_extension/background_entry.js",
        "chrome_extension/background_window_truth_refresh_v89.js",
        "chrome_extension/background_window_refresh_v129.js",
        "app/admin_window_manager_v88.js",
        "app/admin_worker_presentation_v66.js",
        "app/admin_extension_columns.js",
        "app/admin_linux_device_authority_v124.js",
    ):
        completed = subprocess.run(
            [node, "--check", str(ROOT / filename)],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert completed.returncode == 0, completed.stderr
