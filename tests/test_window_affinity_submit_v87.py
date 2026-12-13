from __future__ import annotations

import json
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_legacy_v87_reserve_affinity_source_is_retired_from_production() -> None:
    source = text("chrome_extension/background_window_affinity_v87.js")
    entry = text("chrome_extension/background_entry.js")
    assert '"background_window_affinity_v87.js"' not in entry
    assert '"conversation_routing.js"' in entry
    assert "async function immediateWarmClaimable" in source
    assert "async function claimReadyReserve" in source
    assert "if (await immediateWarmClaimable(message)) return null" in source
    assert 'conversation_reserve_fallback_reason: "warm-not-immediately-claimable"' in source
    assert 'route.last_rotation_reason = "reserve-fallback-v87"' in source
    assert "reserve.reserveSlots.delete(selectedKey)" in source


def test_successful_route_five_minute_lease_is_owned_by_v30_router_in_production() -> None:
    legacy = text("chrome_extension/background_window_affinity_v87.js")
    router = text("chrome_extension/conversation_routing.js")
    entry = text("chrome_extension/background_entry.js")
    assert "const IDLE_CLOSE_MS = 5 * 60 * 1000" in legacy
    assert "selected.route.close_after = now + IDLE_CLOSE_MS" in legacy
    assert 'action: "successful-route-protected-5m"' in legacy
    assert '"background_window_affinity_v87.js"' not in entry
    assert "const IDLE_CLOSE_MS = 5 * 1000" in router
    assert 'authority: "single-route-window-authority-v30"' in router


def test_legacy_spare_lease_refresh_layers_are_not_loaded_in_no_speculation_runtime() -> None:
    source = text("chrome_extension/background_window_affinity_v87.js")
    boot = text("chrome_extension/background_standby_storage_lease_v87.js")
    entry = text("chrome_extension/background_entry.js")
    assert "LEASE_TOUCH_AGE_MS = 10 * 60 * 1000" in source
    assert "LEASE_REFRESH_INTERVAL_MS = 5 * 60 * 1000" in source
    assert "async function refreshHealthySpareLeases" in source
    assert source.count("slot.ready_at_ms = now") >= 2
    assert 'action: "healthy-spare-lease-refreshed"' in source
    for retired in (
        "background_standby_storage_lease_v87.js",
        "background_window_affinity_v87.js",
        "conversation_warm_pool_v2.js",
        "background_reserve_pool_v29.js",
    ):
        assert f'"{retired}"' not in entry
    assert 'const WARM_KEY = "chat2apiConversationWarmPoolV2"' in boot
    assert 'const RESERVE_KEY = "chat2apiReservePoolV29"' in boot
    assert "standby_lease_recovered_v87" in boot


def test_legacy_orphan_cleanup_is_retired_and_v30_router_owns_replacement() -> None:
    source = text("chrome_extension/background_orphan_route_cleanup_v87.js")
    router = text("chrome_extension/conversation_routing.js")
    entry = text("chrome_extension/background_entry.js")
    assert '"background_orphan_route_cleanup_v87.js"' not in entry
    assert '"background_window_affinity_v87.js"' not in entry
    assert "if (route.inflight_request_id) return false" in source
    assert 'route.last_rotation_reason = "orphan-route-cleanup-v87"' in source
    assert "await chrome.windows.remove(oldWindowId)" in source
    assert 'action: "orphan-route-cleaned"' in source
    assert "return baseResolver(message)" in source
    assert 'authority: "single-route-window-authority-v30"' in router
    assert "async function retireRoute" in router


def test_submit_path_remains_single_owner_and_waits_without_replaying() -> None:
    source = text("chrome_extension/content_request_v6.js")
    manifest = json.loads(text("chrome_extension/manifest.json"))
    preflight = text("chrome_extension/background_runtime_preflight_v48.js")
    isolated = next(item for item in manifest["content_scripts"] if item.get("world") != "MAIN")
    scripts = isolated["js"]
    assert "content_submit_rescue_v87.js" not in scripts
    assert "content_submit_rescue_v87.js" not in preflight
    submit = source.split("async function submitAndConfirm(", 1)[1].split(
        "async function updateCapturedText(", 1
    )[0]
    assert submit.count("ready.button.click()") == 1
    after_click = submit.split("ready.button.click()", 1)[1]
    assert after_click.index('waitAfterSend(active, "click", 6000)') < after_click.index(
        "settleAfterPromptLeftComposer(active, attempts)"
    )
    assert "dispatchEnter(" not in after_click
    assert 'diagnostic(active, "enter-fallback"' not in after_click
    assert 'waitAfterSend(active, "enter",' not in after_click


def test_v87_runtime_preflight_uses_whole_path_wall_clock_budgets() -> None:
    source = text("chrome_extension/background_runtime_preflight_v48.js")
    assert "CONTRACT_TIMEOUT_MS = 700" in source
    assert "HOT_HEAL_BUDGET_MS = 2400" in source
    assert "RELOAD_BUDGET_MS = 3500" in source
    assert "FINAL_HEAL_BUDGET_MS = 1800" in source
    assert 'mode: "repair-budget-exhausted-v145"' in source
    assert "missing_modules: missing" in source
    assert 'error.code = "chatgpt_runtime_preflight_budget"' in source


def test_chat_request_visibility_lease_checks_focus_and_recovers_only_in_the_foreground_worker_window() -> None:
    dispatch = text("chrome_extension/conversation_dispatch.js")
    request = text("chrome_extension/content_request_v6.js")
    assert "async function readWorkerPageState(tabId)" in dispatch
    assert 'before === "visible" && beforeState?.has_focus === true' in dispatch
    assert "async function recoverRequestPageVisibility(requestId, senderTabId)" in dispatch
    assert 'message?.type === "chat2api.page.visibility.recover"' in dispatch
    assert 'worker-window-no-longer-foreground' in dispatch
    assert 'worker-window-minimized-or-unavailable' in dispatch
    assert "page-visibility-hidden-during-request" in request
    assert 'type:"chat2api.page.visibility.recover"' in request
    assert "readySamples<2" in request
    assert "submit_page_visibility_state: ready.pageVisibilityState" in request


def test_v87_javascript_assets_parse() -> None:
    for path in [
        "chrome_extension/background_standby_storage_lease_v87.js",
        "chrome_extension/background_window_affinity_v87.js",
        "chrome_extension/background_orphan_route_cleanup_v87.js",
        "chrome_extension/background_runtime_preflight_v48.js",
        "chrome_extension/content_request_v6.js",
        "chrome_extension/conversation_dispatch.js",
        "app/admin_prompt_config_v75.js",
    ]:
        result = subprocess.run(
            ["node", "--check", str(ROOT / path)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert result.returncode == 0, f"{path}: {result.stderr}"
