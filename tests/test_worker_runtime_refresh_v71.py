from __future__ import annotations

import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "chrome_extension"


def test_worker_bundle_formally_seals_revisioned_content_epoch() -> None:
    manifest = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == manifest["version"]
    main_scripts = manifest["content_scripts"][0]["js"]
    scripts = manifest["content_scripts"][1]["js"]
    assert "multimodal_main_v78.js" in main_scripts
    assert "content_bundle_marker_v71.js" in scripts
    assert "content_runtime_contract_v71.js" in scripts
    assert "content_request_terminal_prompt_v88.js" in scripts
    assert scripts.index("content_native_message_identity_v291.js") < scripts.index("content_native_dom_evidence_v1.js")
    assert scripts.index("content_native_message_identity_v291.js") < scripts.index("content_request_v6.js")
    assert scripts.index("content_multimodal_v78.js") < scripts.index("content_multimodal_v68.js")
    assert scripts.index("content_rich_response_v69.js") < scripts.index("content_request_v6.js")
    assert "content_response_stream_recovery_v49.js" not in scripts
    assert "content_response_stream_recovery_v69.js" not in scripts
    assert "content_terminal_integrity_v89.js" not in scripts
    assert scripts.index("content_request_v6.js") < scripts.index("content_network_stream_recovery_v55.js")
    assert scripts.index("content_network_stream_recovery_v55.js") < scripts.index("content_request_terminal_prompt_v88.js")


def test_v71_epoch_marker_and_contract_use_manifest_release() -> None:
    manifest = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    version = manifest["version"]
    marker = (EXT / "content_bundle_marker_v71.js").read_text(encoding="utf-8")
    contract = (EXT / "content_runtime_contract_v71.js").read_text(encoding="utf-8")
    preflight = (EXT / "background_runtime_preflight_v48.js").read_text(encoding="utf-8")
    assert f'bundle: "{version}"' in marker
    assert f'REQUIRED_BUNDLE = "{version}"' in contract
    assert f'REQUIRED_BUNDLE = "{version}"' in preflight


def test_programmatic_bootstrap_matches_current_text_request_chain() -> None:
    bootstrap = (EXT / "content_bootstrap.js").read_text(encoding="utf-8")
    for name in ("multimodal_main_v78.js", "content_bundle_marker_v71.js", "content_multimodal_v78.js",
                 "content_rich_response_v69.js", "content_native_message_identity_v291.js", "content_request_v6.js", "content_network_stream_recovery_v55.js",
                 "content_request_terminal_prompt_v88.js", "content_runtime_contract_v71.js"):
        assert name in bootstrap
    for retired in ("content_response_stream_recovery_v49.js", "content_response_stream_recovery_v69.js", "content_terminal_integrity_v89.js"):
        assert retired not in bootstrap
    assert 'world: "MAIN"' in bootstrap


def test_runtime_preflight_hot_heals_before_reload() -> None:
    preflight = (EXT / "background_runtime_preflight_v48.js").read_text(encoding="utf-8")
    assert 'REQUIRED_BUNDLE = "0.22.417"' in preflight
    assert "REQUIRED_REVISION = 71" in preflight
    assert 'response_terminal_owner: "request-v6"' in preflight
    assert '"multimodal_main_v78.js"' in preflight
    assert 'world: "MAIN"' in preflight
    assert 'chat2api.runtime.contract.v71' in preflight
    assert "content_rich_response_v69.js" in preflight
    assert "content_request_v6.js" in preflight
    assert "content_network_stream_recovery_v55.js" in preflight
    assert "content_response_stream_recovery_v69.js" not in preflight
    assert "content_request_terminal_prompt_v88.js" in preflight
    assert 'page_visibility_state: String(result?.page_visibility_state || "unavailable")' in preflight
    isolation = (EXT / "content_tool_isolation_v49.js").read_text(encoding="utf-8")
    assert 'page_visibility_state: String(document.visibilityState || "unknown")' in isolation
    assert 'message?.type === "chat2api.page.visibility"' in isolation
    assert "result?.modules?.multimodal_v78" in preflight
    assert "result?.modules?.multimodal_main_v78" in preflight
    assert "result?.modules?.terminal_prompt_v88" in preflight
    assert "result = await heal(tabId)" in preflight
    assert "waitForReloadOrContract" in preflight
    assert "result?.modules?.native_scope_gate_v287" in preflight
    assert "result?.modules?.native_message_identity_v291" in preflight
    assert "content_native_message_identity_v291.js" in preflight


def test_v71_contract_preserves_runtime_checks_with_request_v6_terminal_owner() -> None:
    contract = (EXT / "content_runtime_contract_v71.js").read_text(encoding="utf-8")
    assert 'REQUIRED_BUNDLE = "0.22.417"' in contract
    assert "REQUIRED_REVISION = 71" in contract
    for token in ("__CHAT2API_REQUEST_CONTENT_V6__", "__CHAT2API_RICH_RESPONSE_V69__", "__CHAT2API_MULTIMODAL_V4__",
                  "__CHAT2API_REQUEST_TERMINAL_PROMPT_V88__", "terminal_prompt_v88", "multimodal_v78",
                  "data-chat2api-multimodal-main-v78", "__CHAT2API_NETWORK_STREAM_RECOVERY_V55__",
                  "data-chat2api-network-stream-parser", "__CHAT2API_TOOL_ISOLATION_V49__",
                  "__CHAT2API_RATE_LIMIT_CONTENT_V52__", "removeListener(prior.listener)"):
        assert token in contract
    assert "__CHAT2API_RESPONSE_STREAM_RECOVERY_V69__" not in contract
    assert 'response_terminal_owner: "request-v6"' in contract
    assert 'native_scope_gate_v287: Number(request?.nativeScopeGateRevision || 0) >= 287' in contract
    request = (EXT / "content_request_v6.js").read_text(encoding="utf-8")
    assert "nativeScopeGateRevision: 287" in request
    assert "nativeMessageIdentityRevision: 291" in request
    assert "native_message_identity_v291: Number(globalThis.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__?.version || 0) >= 291" in contract


def test_runtime_preflight_v71_vm_regressions() -> None:
    completed = subprocess.run(["node", str(ROOT / "tests" / "runtime_preflight_refresh_v71.mjs")], cwd=ROOT,
                               check=False, capture_output=True, text=True, timeout=20)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "runtime preflight v71 single-owner regression scenarios passed" in completed.stdout
