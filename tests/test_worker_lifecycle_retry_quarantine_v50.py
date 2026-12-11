from __future__ import annotations

import json
from pathlib import Path

from app.runtime_contract import RELEASE_VERSION as CURRENT_RELEASE_VERSION

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "chrome_extension"


def test_runtime_versions_and_features() -> None:
    source = (ROOT / "app" / "runtime_contract.py").read_text(encoding="utf-8")
    assert f'CHROME_BRIDGE_BUNDLE_VERSION = "{CURRENT_RELEASE_VERSION}"' in source
    assert '"network_response_recovery": True' in source
    assert '"single_response_observer": True' in source
    assert '"worker_content_runtime_epoch_v71": True' in source


def test_manifest_loads_lifecycle_and_retry_overlays_in_order() -> None:
    manifest = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == CURRENT_RELEASE_VERSION
    assert "network_stream_main_v55.js" in manifest["content_scripts"][0]["js"]
    scripts = manifest["content_scripts"][1]["js"]
    assert scripts.index("content_rate_limit_guard_v52.js") < scripts.index("content_request_v5.js") < scripts.index("content_request_v6.js")
    assert scripts.index("content_request_v6.js") < scripts.index("content_request_lifecycle_v50.js")
    assert scripts.index("content_draft_ownership_v43.js") < scripts.index("content_draft_managed_recovery_v55.js")
    assert scripts.index("content_network_stream_recovery_v55.js") < scripts.index("content_response_semantic_recovery_v51.js") < scripts.index("content_transient_retry_v50.js")
    assert "content_response_stream_recovery_v49.js" not in scripts
    assert "content_response_stream_recovery_v69.js" not in scripts
    assert scripts.index("content_transient_retry_v50.js") < scripts.index("content_runtime_contract_v48.js")


def test_draft_managed_recovery_prefers_v44_owner_on_fresh_worker_tabs() -> None:
    source = (EXT / "content_draft_managed_recovery_v55.js").read_text(encoding="utf-8")
    contract = (ROOT / "app" / "runtime_contract.py").read_text(encoding="utf-8")
    assert "globalThis.__CHAT2API_DRAFT_OWNERSHIP_V44__ || globalThis.__CHAT2API_DRAFT_OWNERSHIP_V43__" in source
    assert "worker-draft-managed-recovery-v55-uses-v44-owner-v1" in contract


def test_busy_tab_is_rejected_explicitly_instead_of_silent_promise_failure() -> None:
    source = (EXT / "content_request_lifecycle_v50.js").read_text(encoding="utf-8")
    controller = (EXT / "content_request_v6.js").read_text(encoding="utf-8")
    assert "read-only-lifecycle-status" in source
    assert "chat2api.lifecycle-status.v50" in source
    assert "removeListener(oldListener)" in source
    assert 'type: "chat.error"' not in source
    assert "This ChatGPT tab is already handling another request" in controller
    assert 'reason:"busy"' in controller


def test_transient_retry_is_bounded_and_excludes_non_retryable_states() -> None:
    source = (EXT / "content_transient_retry_v50.js").read_text(encoding="utf-8")
    assert "const MAX_RETRIES = 2" in source
    assert "transient_retry_same_request: true" in source
    assert "resetRecoveryClock" in source


def test_background_entry_retires_quarantine_and_uses_v30_router() -> None:
    source = (EXT / "background_entry.js").read_text(encoding="utf-8")
    assert source.index('"browser_tabs.js"') < source.index('"background_rate_limit_guard_v52.js"')
    assert '"conversation_workers_v25.js"' not in source
    assert '"background_route_quarantine_v50.js"' not in source
    assert '"background_request_recovery_v40.js"' not in source
    assert source.index('"background_route_close_terminal_v91.js"') < source.index('"conversation_routing.js"')
    assert source.index('"conversation_routing.js"') < source.index('"conversation_dispatch.js"')


def test_runtime_preflight_requires_request_v6_and_evidence_overlays() -> None:
    source = (EXT / "background_runtime_preflight_v48.js").read_text(encoding="utf-8")
    contract = (EXT / "content_runtime_contract_v48.js").read_text(encoding="utf-8")
    marker = (EXT / "content_bundle_marker_v48.js").read_text(encoding="utf-8")
    assert f'const REQUIRED_BUNDLE = "{CURRENT_RELEASE_VERSION}"' in source
    assert 'const MAIN_FILES = ["network_stream_main_v55.js", "model_evidence_main_v144.js", "multimodal_main_v78.js"]' in source
    for token in ('"content_request_v6.js"','"content_model_evidence_v144.js"','"content_rate_limit_guard_v52.js"','"content_request_lifecycle_v50.js"','"content_draft_managed_recovery_v55.js"','"content_network_stream_recovery_v55.js"','"content_response_semantic_recovery_v51.js"','"content_transient_retry_v50.js"'):
        assert token in source
    assert '"content_response_stream_recovery_v69.js"' not in source
    assert f'const REQUIRED_BUNDLE = "{CURRENT_RELEASE_VERSION}"' in contract
    for token in ("request_v6","rate_limit_guard_v52","request_lifecycle_v50","draft_managed_recovery_v55","network_stream_recovery_v55","network_stream_main_v55","response_semantic_recovery_v51","semanticHelper?.timer == null","transient_retry_v50"):
        assert token in contract
    assert 'response_single_owner_v53' not in contract
    assert f'bundle: "{CURRENT_RELEASE_VERSION}"' in marker
