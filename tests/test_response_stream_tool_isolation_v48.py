import json
import subprocess
from pathlib import Path

from app.runtime_contract import RELEASE_VERSION as CURRENT_RELEASE_VERSION
from app.runtime_contract import CHROME_BRIDGE_BUNDLE_VERSION, SERVER_RUNTIME_VERSION, version_contract_payload
from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[1]

NEW_JS = [
    "chrome_extension/content_bundle_marker_v48.js", "chrome_extension/content_bundle_marker_v71.js",
    "chrome_extension/content_rate_limit_guard_v52.js", "chrome_extension/content_tool_isolation_v49.js",
    "chrome_extension/content_request_lifecycle_v50.js", "chrome_extension/content_rich_response_v69.js",
    "chrome_extension/content_request_v6.js", "chrome_extension/content_network_stream_recovery_v55.js",
    "chrome_extension/content_native_tool_stream_v63.js", "chrome_extension/native_tool_stream_main_v63.js",
    "chrome_extension/content_response_semantic_recovery_v51.js", "chrome_extension/content_transient_retry_v50.js",
    "chrome_extension/content_generation_liveness_v49.js", "chrome_extension/content_runtime_contract_v48.js",
    "chrome_extension/content_runtime_contract_v71.js", "chrome_extension/network_stream_main_v55.js",
    "chrome_extension/background_rate_limit_guard_v52.js", "chrome_extension/background_tool_isolation_v49.js",
    "chrome_extension/background_runtime_preflight_v48.js", "chrome_extension/background_route_close_terminal_v91.js",
]


def test_v48_javascript_assets_parse():
    for filename in NEW_JS:
        result = subprocess.run(["node", "--check", str(ROOT / filename)], capture_output=True, text=True, check=False)
        assert result.returncode == 0, f"{filename}: {result.stderr}"


def test_manifest_requires_request_v6_terminal_owner_and_passive_recovery():
    manifest = json.loads((ROOT / "chrome_extension" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == CHROME_BRIDGE_BUNDLE_VERSION == CURRENT_RELEASE_VERSION
    main_scripts = manifest["content_scripts"][0]["js"]
    scripts = manifest["content_scripts"][1]["js"]
    assert "network_stream_main_v55.js" in main_scripts
    assert "native_tool_stream_main_v63.js" in main_scripts
    assert main_scripts.index("network_stream_main_v55.js") < main_scripts.index("native_tool_stream_main_v63.js")
    assert "content_tool_isolation_v49.js" in scripts
    assert "content_tool_isolation_v48.js" not in scripts
    assert scripts.index("content_request_v5.js") < scripts.index("content_rich_response_v69.js") < scripts.index("content_request_v6.js") < scripts.index("content_request_lifecycle_v50.js")
    assert scripts.index("content_response_capture_v41.js") < scripts.index("content_network_stream_recovery_v55.js") < scripts.index("content_native_tool_stream_v63.js") < scripts.index("content_response_semantic_recovery_v51.js") < scripts.index("content_transient_retry_v50.js")
    for retired in ("content_response_stream_recovery_v49.js", "content_response_stream_recovery_v69.js", "content_terminal_integrity_v89.js"):
        assert retired not in scripts
    assert scripts.index("content_runtime_contract_v48.js") < scripts.index("content_runtime_contract_v71.js")
    assert scripts[-1] == "content_runtime_contract_v71.js"


def test_dynamic_bootstrap_cannot_resurrect_retired_terminal_owners():
    bootstrap = (ROOT / "chrome_extension" / "content_bootstrap.js").read_text(encoding="utf-8")
    assert "content_bundle_marker_v48.js" not in bootstrap
    for token in ("network_stream_main_v55.js","native_tool_stream_main_v63.js","content_rate_limit_guard_v52.js","content_tool_isolation_v49.js","content_draft_managed_recovery_v55.js","content_rich_response_v69.js","content_request_v6.js","content_network_stream_recovery_v55.js","content_native_tool_stream_v63.js","content_generation_liveness_v49.js","content_runtime_contract_v48.js","content_runtime_contract_v71.js"):
        assert token in bootstrap
    for retired in ("content_response_stream_recovery_v49.js", "content_response_stream_recovery_v69.js", "content_terminal_integrity_v89.js"):
        assert retired not in bootstrap


def test_background_preflight_requires_canonical_terminal_path_only():
    preflight = (ROOT / "chrome_extension" / "background_runtime_preflight_v48.js").read_text(encoding="utf-8")
    legacy_contract = (ROOT / "chrome_extension" / "content_runtime_contract_v48.js").read_text(encoding="utf-8")
    contract = (ROOT / "chrome_extension" / "content_runtime_contract_v71.js").read_text(encoding="utf-8")
    assert f'REQUIRED_BUNDLE = "{CURRENT_RELEASE_VERSION}"' in preflight
    assert "tool_isolation_v49" in preflight
    assert "worker_tool_isolation_preflight_failed" in preflight
    assert "safe_to_dispatch === true" in preflight
    for token in ('"content_request_v6.js"','"content_network_stream_recovery_v55.js"','"content_response_semantic_recovery_v51.js"','"content_runtime_contract_v71.js"'):
        assert token in preflight
    assert '"content_response_stream_recovery_v49.js"' not in preflight
    assert '"content_response_stream_recovery_v69.js"' not in preflight
    assert f'REQUIRED_BUNDLE = "{CURRENT_RELEASE_VERSION}"' in legacy_contract
    assert f'REQUIRED_BUNDLE = "{CURRENT_RELEASE_VERSION}"' in contract
    assert 'response_terminal_owner: "request-v6"' in contract
    assert "__CHAT2API_REQUEST_CONTENT_V6__" in contract
    assert "__CHAT2API_NETWORK_STREAM_RECOVERY_V55__" in contract
    assert "__CHAT2API_RESPONSE_STREAM_RECOVERY_V49__" not in contract
    assert "__CHAT2API_RESPONSE_STREAM_RECOVERY_V69__" not in contract


def test_native_github_tool_event_aborts_active_worker_turn():
    result = subprocess.run(
        ["node", "--test", str(ROOT / "tests" / "native_tool_isolation_v49.mjs")],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_worker_native_connected_app_isolation_is_fail_closed_and_audited():
    content = (ROOT / "chrome_extension" / "content_tool_isolation_v49.js").read_text(encoding="utf-8")
    background = (ROOT / "chrome_extension" / "background_tool_isolation_v49.js").read_text(encoding="utf-8")
    bridge = (ROOT / "chrome_extension" / "content_native_tool_stream_v63.js").read_text(encoding="utf-8")
    request = (ROOT / "chrome_extension" / "content_request_v6.js").read_text(encoding="utf-8")
    manifest = json.loads((ROOT / "chrome_extension" / "manifest.json").read_text(encoding="utf-8"))
    entry = (ROOT / "chrome_extension" / "background_entry.js").read_text(encoding="utf-8")
    contract = (ROOT / "chrome_extension" / "content_runtime_contract_v71.js").read_text(encoding="utf-8")
    assert "safe_to_dispatch: Boolean(composer) && selected.length === 0 && unresolvedDialogs === 0" in content
    assert 'native_github_tool_policy: "deny"' in content
    assert 'native_account_authorization_state: "not-inspected-by-worker-ui"' in content
    assert "const protectedAuth = authDanger.test(context);" in content
    assert "match.protectedAuth" in content
    assert 'native_github_tool_policy: "deny"' in background
    assert "tool-isolation-v49" in background
    assert "tool_isolation_v49:" in contract
    assert "native_tool_stream_v63: Number(nativeTool?.revision || 0) >= 64" in contract
    assert "background_tool_isolation_v49.js" in entry
    assert "content_tool_isolation_v49.js" in manifest["content_scripts"][1]["js"]
    assert "blockNativeExternalAccountTool" in bridge
    assert "native_external_tool_abort_requested: true" in bridge
    assert "native_external_tool_prevented_before_execution: false" in bridge
    assert 'String(active.cancelReason || "Cancelled by API client")' in request
    assert 'message?.type === "chat2api.page.visibility"' in content
    assert 'visibility_state: String(document.visibilityState || "unknown")' in content
    assert 'page_visibility_state: String(document.visibilityState || "unknown")' in content
    preflight = (ROOT / "chrome_extension" / "background_runtime_preflight_v48.js").read_text(encoding="utf-8")
    assert 'page_visibility_state: String(result?.page_visibility_state || "unavailable")' in preflight
    dispatch = (ROOT / "chrome_extension" / "conversation_dispatch.js").read_text(encoding="utf-8")
    assert "ensureVisibleRoutedTab(live, requestId" in dispatch
    assert 'chrome.windows.update(tab.windowId,{state:"normal",focused:true})' in dispatch
    assert 'chrome.tabs.update(tab.id,{active:true})' in dispatch
    assert "restoreVisibilityFocusLease(requestId)" in dispatch
    assert "worker_page_visibility_before_dispatch" in dispatch


def test_network_stream_recovery_is_evidence_only():
    network = (ROOT / "chrome_extension" / "content_network_stream_recovery_v55.js").read_text(encoding="utf-8")
    network_main = (ROOT / "chrome_extension" / "network_stream_main_v55.js").read_text(encoding="utf-8")
    assert 'owner: "network-stream-evidence-v57"' in network
    assert 'network_response_recovery: "evidence-only-v57"' in network
    assert 'network_terminal_authority: "request-v6"' in network
    assert 'type: "chat.snapshot"' not in network
    assert "active.networkObservedText = value" in network
    assert 'type: "chat.completed"' not in network
    assert 'active.cancelled = true' not in network
    assert 'const PARSER_REVISION = 63;' in network_main


def test_runtime_contract_still_exposes_supported_features():
    app = FastAPI(version=SERVER_RUNTIME_VERSION)
    payload = version_contract_payload(app)
    assert payload["server"]["runtime_version"] == SERVER_RUNTIME_VERSION
    assert payload["chrome_bridge"]["bundle_version"] == CURRENT_RELEASE_VERSION
    assert payload["features"]["network_response_recovery"] is True
    assert payload["features"]["single_response_observer"] is True
    assert payload["features"]["external_account_tool_isolation_fail_closed_v49"] is True
    assert payload["features"]["worker_content_runtime_epoch_v71"] is True


def test_worker_tool_isolation_accepts_layoutless_composer_in_real_chromium():
    import pytest

    playwright = pytest.importorskip("playwright.sync_api")
    source = ROOT / "chrome_extension" / "content_tool_isolation_v49.js"
    login_source = ROOT / "chrome_extension" / "content_login_v27.js"
    editor = '<div id="prompt-textarea" contenteditable="true" style="width:300px;height:40px"> </div>'
    wrapper = '<div style="display:contents">' + editor + '</div>'
    cases = [
        ('<form data-type="unified-composer" style="display:contents">' + wrapper + '</form>', True, True, 0),
        ('<form style="display:contents">' + wrapper + '</form>', True, True, 0),
        ('<form data-type="unified-composer" style="display:contents">' + wrapper + '<button aria-pressed="true">GitHub</button></form>', True, False, 1),
        ('<form data-type="unified-composer" aria-hidden="true" style="display:contents">' + wrapper + '</form>', False, False, 0),
        ('<form data-type="unified-composer" inert style="display:contents">' + wrapper + '</form>', False, False, 0),
        ('<form><textarea placeholder="Search"></textarea></form>', False, False, 0),
    ]
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            for html, present, safe, selected in cases:
                page = browser.new_page()
                try:
                    page.set_content(html)
                    page.evaluate("""() => {
                      globalThis.chrome = globalThis.chrome || {};
                      globalThis.chrome.runtime = {onMessage:{addListener(){}},sendMessage:async()=>({ok:true})};
                    }""")
                    page.add_script_tag(path=str(login_source))
                    page.add_script_tag(path=str(source))
                    observed = page.evaluate("() => globalThis.__CHAT2API_TOOL_ISOLATION_V49__.inspectSurfaces()")
                    assert observed["composer_present"] is present
                    assert observed["safe_to_dispatch"] is safe
                    assert observed["selected_app_controls"] == selected
                    if present:
                        assert observed["composer_probe"]["layoutless_scope_matches"] >= 1
                        assert page.locator("form").evaluate("el => el.getBoundingClientRect().width") == 0
                        assert page.locator("#prompt-textarea").evaluate("el => el.getBoundingClientRect().width") > 0
                finally:
                    page.close()
        finally:
            browser.close()


def test_canonical_composer_without_known_container_uses_conservative_shared_authority():
    """Historical v0.22.344 canonical fallback vs v3 scope failure, same fixture.
    This is a synthetic fixture based on the incident, not captured production HTML.
    """
    import pytest

    playwright = pytest.importorskip("playwright.sync_api")
    login = ROOT / "chrome_extension" / "content_login_v27.js"
    isolation = ROOT / "chrome_extension" / "content_tool_isolation_v49.js"
    cases = [
        ("", True, "canonical_document_scan"),
        ('<button aria-pressed="true">GitHub</button>', False, "canonical_document_scan"),
        ('<div id="prompt-textarea" contenteditable="true" style="width:250px;height:40px"></div>', False, "ambiguous_editor"),
    ]
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            for extra, safe, strategy in cases:
                page = browser.new_page()
                try:
                    page.set_content('<main><section><div><div id="prompt-textarea" contenteditable="true" style="width:300px;height:40px"> </div></div></section>' + extra + '</main>')
                    page.evaluate("""() => {
                      globalThis.chrome = globalThis.chrome || {};
                      globalThis.chrome.runtime = {onMessage:{addListener(){}},sendMessage:async()=>({ok:true})};
                    }""")
                    # Exact historical canonical-root expression from 140576bcc1a7.
                    assert page.evaluate("""() => {
                      const editor=document.querySelector("#prompt-textarea");
                      return Boolean(editor?.closest("form") || editor?.parentElement?.parentElement || document.querySelector("form"));
                    }""")
                    page.add_script_tag(path=str(login))
                    page.add_script_tag(path=str(isolation))
                    observed = page.evaluate("""() => {
                      const a=globalThis.__CHAT2API_LOGIN_DETECTOR_V27__;
                      const r=a.resolveComposer({diagnostics:true});
                      const isolation=globalThis.__CHAT2API_TOOL_ISOLATION_V49__.inspectSurfaces();
                      return {strategy:r.probe.strategy, scoped:Boolean(r.scope),
                        editor:r.editor===document.querySelector("#prompt-textarea"),
                        safe:isolation.safe_to_dispatch, shapes:r.probe.ancestor_shapes,
                        selected:isolation.selected_app_controls};
                    }""")
                    assert observed["strategy"] == strategy
                    assert observed["safe"] is safe
                    assert observed["scoped"] is False
                    if strategy == "canonical_document_scan":
                        assert observed["editor"] is True
                    assert observed["shapes"]
                    assert all(len(shape) <= 160 for shape in observed["shapes"])
                    if "GitHub" in extra:
                        assert observed["selected"] == 1
                finally:
                    page.close()
        finally:
            browser.close()
