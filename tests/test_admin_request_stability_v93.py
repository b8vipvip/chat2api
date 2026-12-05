from __future__ import annotations

from pathlib import Path

from app import admin as admin_module
from app.request_history_v94_patch import PATCH_ID, _normalize_admin_html, compile_legacy_admin_asset


ROOT = Path(__file__).resolve().parents[1]


def test_request_history_v94_feature_assets_do_not_own_table_rendering() -> None:
    identity = (ROOT / "app" / "admin_request_device_identity_v47.js").read_text(encoding="utf-8")
    prompt72 = (ROOT / "app" / "admin_prompt_config_v72.js").read_text(encoding="utf-8")
    prompt75 = (ROOT / "app" / "admin_prompt_config_v75.js").read_text(encoding="utf-8")
    window = (ROOT / "app" / "admin_window_manager_v88.js").read_text(encoding="utf-8")

    for source in (identity, prompt72, prompt75, window):
        assert 'document.getElementById("rqBody")' not in source
        assert '$("rqBody")' not in source
        assert "MutationObserver" not in source

    assert "window.loadRequests" not in prompt72
    assert "loadRequests" not in prompt75
    assert "structural_owner: false" in identity
    assert "structural_owner: false" in prompt75
    assert 'structural_owner: "window-manager-only"' in window


def test_request_history_v94_compiles_historical_request_owners_out_before_delivery() -> None:
    for filename in ("admin_v7.js", "admin_v8.js", "admin_v10.js"):
        source = (ROOT / "app" / filename).read_text(encoding="utf-8")
        compiled = compile_legacy_admin_asset(filename, source)
        assert "rqBody" not in compiled
        assert "loadRequestsV7" not in compiled
        assert "loadRequestsV8" not in compiled
    v8 = (ROOT / "app" / "admin_v8.js").read_text(encoding="utf-8")
    assert "data-chat2api-log" not in v8
    assert "loadRequestsV8" not in v8
    v10 = compile_legacy_admin_asset("admin_v10.js", (ROOT / "app" / "admin_v10.js").read_text(encoding="utf-8"))
    assert '"recentBody", "keysBody", "testHistory"' in v10
    assert '"#recentBody,#testHistory"' in v10


def test_request_history_v94_normalizer_replaces_base_owner_instead_of_wrapping_it() -> None:
    html = _normalize_admin_html(admin_module.ADMIN_HTML)

    assert html.count("async function loadRequests()") == 1
    assert html.count("$('rqGo').onclick=loadRequests;") == 1
    assert "时间（北京时间）" in html
    request_section = html.split('<section class="view" id="view-requests">', 1)[1].split("</section>", 1)[0]
    assert "<th>请求ID</th>" in request_section
    assert "<th>设备标识</th>" in request_section
    assert "<th>操作</th>" not in request_section
    assert "<th>对话</th>" in request_section
    assert request_section.count("<th>日志</th>") == 1
    assert "requestHistoryActionCell" not in html
    assert "available_actions" not in html
    assert "colSpan=14" in html
    assert "body.replaceChildren()" in html
    assert "requestHistoryCell" in html
    assert "requestHistoryButton" in html
    assert "textContent=requestHistoryText(value)" in html
    assert "requestId.slice(-4)" in html
    assert "查看对话" in html
    assert "requestHistoryShowConversation" in html
    assert "生成回复" in html
    assert "requestHistoryDownload" in html
    assert "async function requestDetail(" not in html
    assert "window.requestDetail" not in html
    assert "requestDetail(" not in html
    assert "$('rqBody')?.addEventListener('click',event=>" not in html
    assert "下载诊断日志包" not in html
    assert "下载日志" in html
    assert ".innerHTML=d.data.map" not in html


def test_request_history_v94_persists_reply_outside_list_payload() -> None:
    patch = (ROOT / "app" / "request_history_v94_patch.py").read_text(encoding="utf-8")

    assert '"response_text": response_text' in patch
    assert 'row.pop("response_text", None)' in patch
    assert 'event_type in {"chat.completed", "chat.error", "chat.cancelled"}' in patch


def test_request_history_v94_is_installed_after_prompt_ui_and_is_fail_fast() -> None:
    entry = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    patch = (ROOT / "app" / "request_history_v94_patch.py").read_text(encoding="utf-8")

    assert entry.index("install_prompt_config_v72_patch(app)") < entry.index("install_request_history_v94_patch(app)")
    assert "expected exactly one base request-history header" in patch
    assert "expected exactly one base loadRequests owner" in patch
    assert "legacy admin asset routes missing" in patch
    assert f'PATCH_ID = "{PATCH_ID}"' in patch
