from __future__ import annotations

import json
from pathlib import Path

from app.linux_worker_upgrade_patch import TARGET_AGENT_VERSION
from app.worker_limits_clipboard_v121_patch import (
    _load_window_limits,
    _normalize_limit,
    _save_window_limits,
)


ROOT = Path(__file__).resolve().parents[1]


def test_window_limit_config_round_trip_and_bounds(tmp_path: Path) -> None:
    path = tmp_path / "worker_window_limits.json"
    _save_window_limits(path, {"ext_b": 7, "ext_a": 2})
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert payload["mode"] == "per-extension-routed-window-limit"
    assert payload["clients"] == {"ext_a": 2, "ext_b": 7}
    assert _load_window_limits(path) == {"ext_a": 2, "ext_b": 7}
    assert _normalize_limit(0) == 1
    assert _normalize_limit(99) == 32


def test_window_limit_guard_remains_compatibility_admission_layer_for_persistent_pool() -> None:
    entry = (ROOT / "chrome_extension/background_entry.js").read_text(encoding="utf-8")
    router = (ROOT / "chrome_extension/conversation_routing.js").read_text(encoding="utf-8")
    guard = (ROOT / "chrome_extension/background_window_limit_v121.js").read_text(encoding="utf-8")
    pool = (ROOT / "chrome_extension/conversation_persistent_pool_v132.js").read_text(encoding="utf-8")
    control = (ROOT / "chrome_extension/background_capacity_control_v35.js").read_text(encoding="utf-8")
    server = (ROOT / "app/worker_limits_clipboard_v121_patch.py").read_text(encoding="utf-8")

    router_index = entry.index('"conversation_routing.js"')
    guard_index = entry.index('"background_window_limit_v121.js"')
    pool_index = entry.index('"conversation_persistent_pool_v132.js"')
    dispatch_index = entry.index('"conversation_dispatch.js"')
    assert router_index < guard_index < pool_index < dispatch_index

    assert "chrome.windows.create" not in guard
    assert "chrome.windows.remove" not in guard
    assert 'typeof value.retireRoute !== "function"' in guard
    assert 'value.retireRoute(entry.key, route, "", reason)' in guard
    assert "state.retireRoute = retireRoute" in router
    assert "route.inflight_request_id" in guard
    assert "worker_window_limit_exhausted" in guard
    assert "worker-window-limit-admission" in guard

    assert "chat2apiCreateWindowStaggered" in pool
    assert "chrome.windows.create" not in pool
    assert "trackComposerReady: true" in pool
    assert "beforeCreate: async () =>" in pool
    assert "chrome.windows.remove" in pool
    assert "persistent-prewarmed-window-count-v153" in pool
    assert 'standby_excludes_routed_windows: true' in pool
    assert 'route.window_owned = true' in pool
    assert 'post-admission-window-count-v153' in pool
    assert 'action === "windows.limit"' in control
    assert 'window_decision_authority: "persistent-window-pool-v132"' in control
    assert 'routing["worker_window_limit"] = window_limit_for(client_id)' in server
    assert 'return window_count_for(client_id)' in server
    assert 'status_code=409' in server



def test_online_worker_receives_server_authoritative_standby_target_without_waiting_for_request() -> None:
    server = (ROOT / "app" / "worker_limits_clipboard_v121_patch.py").read_text(encoding="utf-8")
    main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    pool = (ROOT / "chrome_extension" / "conversation_persistent_pool_v132.js").read_text(encoding="utf-8")
    linux_launcher = (ROOT / "scripts" / "linux_worker_chrome_launcher.sh").read_text(encoding="utf-8")

    assert 'async def sync_online_window_target(client_id: str)' in server
    assert '"action": "windows.limit"' in server
    assert '"payload": {"target": int(target), "source": str(source)[:40]}' in server
    assert '"sync_reason": "websocket-online-v153"' in server
    assert '"sync_online": sync_online_window_target' in server
    assert '"sync_trigger": "extension-hello-or-first-ready-status-v153"' in server

    # One socket generation gets one successful authoritative push. A hello that
    # arrives before control readiness may retry on the first ready status only.
    assert 'window_target_synced = False' in main
    assert 'message_type in {"extension.hello", "extension.status"} and not window_target_synced' in main
    assert 'sync_online = window_runtime.get("sync_online")' in main
    assert 'sync_result = await sync_online(client_id)' in main
    assert 'window_target_synced = bool(sync_result.get("sent"))' in main

    # The server transports only the configured target; all physical create/close
    # decisions remain in the one browser authority shared by Windows and Linux.
    sync_start = server.index('async def sync_online_window_target(client_id: str)')
    sync_end = server.index('# v121 decorates summaries', sync_start)
    sync_body = server[sync_start:sync_end]
    assert 'chrome.windows.create' not in sync_body
    assert 'chrome.windows.remove' not in sync_body
    assert 'await asyncio.sleep' not in sync_body
    assert 'window_decision_authority: "persistent-window-pool-v132"' in pool
    assert '--load-extension="$EXTENSION_DIR"' in linux_launcher



def test_remote_login_unicode_clipboard_is_ticket_scoped_and_bidirectional() -> None:
    helper = (ROOT / "scripts/linux_worker_remote_clipboard_v45.py").read_text(encoding="utf-8")
    agent = (ROOT / "scripts/linux_worker_agent_v44.py").read_text(encoding="utf-8")
    server = (ROOT / "app/worker_limits_clipboard_v121_patch.py").read_text(encoding="utf-8")
    console = (ROOT / "app/admin_worker_limits_clipboard_v121.js").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert 'Input.insertText' in helper
    assert 'Runtime.evaluate' in helper
    assert '"down", "move", "up"' in helper
    assert "xclip" not in helper
    assert 'import linux_worker_remote_clipboard_v45 as remote_clipboard' in agent
    assert f'AGENT_VERSION = "{TARGET_AGENT_VERSION}"' in agent
    assert "scripts/linux_worker_remote_clipboard_v45.py" in dockerfile

    assert 'LOGIN_TICKET_HEADER = "x-chat2api-login-ticket"' in server
    assert 'login_sessions.require(worker_id, ticket, touch=True)' in server
    assert '"kind": "clipboard", "action": "paste"' in server
    assert '"kind": "clipboard", "action": "copy_selection"' in server
    assert "MAX_CLIPBOARD_CHARS = 16_384" in server

    assert "粘贴到远程（中文）" in console
    assert "复制远程选中文本" in console
    assert 'clipboardCommand("paste"' in console
    assert 'clipboardCommand("copy_selection")' in console
    assert 'sendMouse("down"' in console
    assert 'sendMouse("move"' in console
    assert 'sendMouse("up"' in console
    assert 'event.stopImmediatePropagation()' in console


def test_worker_settings_ui_has_one_hard_concurrency_field_and_no_standby_override() -> None:
    behavior = (ROOT / "app" / "admin_worker_limits_clipboard_v121.js").read_text(encoding="utf-8")
    canonical = (ROOT / "app" / "admin_extension_columns.js").read_text(encoding="utf-8")
    presentation = (ROOT / "app" / "worker_presentation_v64_patch.py").read_text(encoding="utf-8")
    entry = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    patch = (ROOT / "app" / "worker_limits_clipboard_v121_patch.py").read_text(encoding="utf-8")
    identity = (ROOT / "app" / "admin_worker_identity_v131.js").read_text(encoding="utf-8")

    assert '{key: "worker_settings", label: "窗口数量"}' in canonical
    assert '/capacity-v57`' in behavior
    assert '/windows/limit`' not in behavior
    assert '[data-v121-windows]' not in behavior
    assert 'data-v121-windows' not in canonical
    assert "data-v121-limit-summary" in canonical
    assert "data-v121-edit-limits" in canonical
    assert "data-v121-inline-input" in behavior
    assert "v240WorkerConcurrencyDialog" not in behavior
    assert "data-v121-limit-popover" not in canonical
    assert "restoreLimitEditor(editor)" in behavior
    assert "editor.append(input,save,note)" in behavior
    assert 'install_worker_limits_clipboard_v121_patch(app)' in entry
    assert 'install_worker_limits_clipboard_v121_patch(app)' not in presentation
    assert '?v={ASSET_RELEASE}' in patch
    assert "窗口数量=Worker 需要保持打开的窗口总数，包含正在执行请求的窗口" in behavior
    assert "data-v121-limit-note" in behavior
    assert "data-v121-save-limits" in behavior
    assert "data-v121-inline-input" in behavior
    assert "data-v121-concurrency" not in canonical
    assert "extensionDeviceBody" not in identity

    # v121 no longer owns rows, fetches extension data, or adds delayed passes.
    assert 'renderer: "canonical-worker-list-v153"' in behavior
    assert 'jsonRequest("/api/admin/extensions")' not in behavior
    assert "installWorkerHooks" not in behavior
    assert "setTimeout(() => { installWorkerHooks" not in behavior
