import json
import tomllib
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.testclient import TestClient

import app as package
from app.live_voice_patch import LIVE_PROTOCOL_VERSION
from app.runtime_contract import (
    ADMIN_EXTENSION_COLUMNS_ASSET,
    ADMIN_VERSION_ASSET,
    CHROME_BRIDGE_BUNDLE_VERSION,
    LINUX_WORKER_DEVICE_CONTROLLER_VERSION,
    RELEASE_VERSION,
    CHROME_BRIDGE_VERSION,
    PACKAGE_VERSION,
    PRODUCTION_ENTRYPOINT,
    RUNTIME_FEATURE_REVISION,
    SERVER_RUNTIME_VERSION,
    install_runtime_contract,
    version_contract_payload,
)


ROOT = Path(__file__).resolve().parents[1]



def test_server_worker_auto_sync_logs_actual_and_target_versions():
    sync = (ROOT / "app" / "server_worker_sync_patch.py").read_text(encoding="utf-8")
    assert "Worker auto-sync scheduling upgrade worker_id=%s reason=%s" in sync
    assert "actual_agent_version=%s target_agent_version=%s" in sync
    assert "actual_bridge_version=%s target_bridge_version=%s" in sync


def test_linux_worker_controller_version_is_shared_by_upgrade_and_device_admission():
    from app.linux_worker_upgrade_patch import TARGET_AGENT_VERSION

    controller = (ROOT / "scripts" / "linux_worker_device_controller.py").read_text(encoding="utf-8")
    bootstrap = (ROOT / "scripts" / "bootstrap_linux_worker.sh").read_text(encoding="utf-8")
    authority = (ROOT / "app" / "linux_worker_device_authority_v124_patch.py").read_text(encoding="utf-8")
    assert LINUX_WORKER_DEVICE_CONTROLLER_VERSION == TARGET_AGENT_VERSION == "0.3.20"
    assert f'AGENT_VERSION = "{TARGET_AGENT_VERSION}"' in controller
    assert f'agent_version:"{TARGET_AGENT_VERSION}"' in bootstrap
    assert "LINUX_WORKER_DEVICE_CONTROLLER_VERSION" in authority


def test_python_package_versions_are_aligned():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert package.__version__ == PACKAGE_VERSION == pyproject["project"]["version"]


def test_chrome_bridge_contract_matches_manifest_bundle():
    manifest = json.loads((ROOT / "chrome_extension" / "manifest.json").read_text(encoding="utf-8"))
    assert RELEASE_VERSION == SERVER_RUNTIME_VERSION == CHROME_BRIDGE_VERSION == CHROME_BRIDGE_BUNDLE_VERSION
    assert RELEASE_VERSION == "0.22.473"
    assert manifest["version"] == RELEASE_VERSION


def test_v373_web_chat_plugin_code_card_and_responses_fallback_features_are_advertised():
    payload = version_contract_payload(FastAPI(version=SERVER_RUNTIME_VERSION))
    assert payload["features"]["web_chat_plugin_auto_use_intent_gate_v1"] is True
    assert payload["features"]["web_chat_code_card_language_toolbar_v1"] is True
    assert payload["features"]["responses_model_default_fallback_v1"] is True
    assert "web-chat-plugin-auto-use-intent-gate-v1" in payload["server"]["feature_revision"]
    assert "web-chat-code-card-language-toolbar-v1" in payload["chrome_bridge"]["build_revision"]
    assert "responses-model-default-fallback-v1" in payload["server"]["feature_revision"]


def test_v324_worker_bundle_markers_and_preflight_share_the_release_contract():
    manifest = json.loads((ROOT / "chrome_extension" / "manifest.json").read_text(encoding="utf-8"))
    marker = (ROOT / "chrome_extension" / "content_bundle_marker_v48.js").read_text(encoding="utf-8")
    marker_v71 = (ROOT / "chrome_extension" / "content_bundle_marker_v71.js").read_text(encoding="utf-8")
    contract = (ROOT / "chrome_extension" / "content_runtime_contract_v48.js").read_text(encoding="utf-8")
    contract_v71 = (ROOT / "chrome_extension" / "content_runtime_contract_v71.js").read_text(encoding="utf-8")
    preflight = (ROOT / "chrome_extension" / "background_runtime_preflight_v48.js").read_text(encoding="utf-8")
    assert manifest["version"] == SERVER_RUNTIME_VERSION == CHROME_BRIDGE_BUNDLE_VERSION == "0.22.473"
    assert 'bundle: "0.22.473"' in marker
    assert 'bundle: "0.22.473"' in marker_v71
    assert 'REQUIRED_BUNDLE = "0.22.473"' in contract
    assert 'REQUIRED_BUNDLE = "0.22.473"' in contract_v71
    assert 'REQUIRED_BUNDLE = "0.22.473"' in preflight
    assert "webchat-github-planner-write-policy-v1" in RUNTIME_FEATURE_REVISION
    assert "webchat-github-planner-immediate-abort-retry-v1" in RUNTIME_FEATURE_REVISION
    assert "webchat-github-write-chain-stop-v1" in RUNTIME_FEATURE_REVISION
    assert "webchat-github-oauth-refresh-outcome-fence-v1" in RUNTIME_FEATURE_REVISION
    assert "webchat-github-pre-submit-confirmation-v1" in RUNTIME_FEATURE_REVISION
    assert "webchat-github-write-route-idempotency-v1" in RUNTIME_FEATURE_REVISION
    assert "github-actions-artifact-content-v1" in RUNTIME_FEATURE_REVISION
    assert "github-write-explicit-target-repo-v1" in RUNTIME_FEATURE_REVISION
    assert "github-direct-write-mode2-only-v1" in RUNTIME_FEATURE_REVISION
    assert "worker-draft-ownership-v44-unconfirmed-startup-recovery-v1" in RUNTIME_FEATURE_REVISION
    assert "bound-tab-managed-classification-v1" in RUNTIME_FEATURE_REVISION


def test_v144_model_evidence_runtime_owners_are_in_manifest():
    manifest = json.loads((ROOT / "chrome_extension" / "manifest.json").read_text(encoding="utf-8"))
    main_scripts = manifest["content_scripts"][0]["js"]
    isolated_scripts = manifest["content_scripts"][1]["js"]
    assert main_scripts.index("network_stream_main_v55.js") < main_scripts.index("model_evidence_main_v144.js")
    assert "content_model_evidence_v144.js" in isolated_scripts


def test_v145_worker_model_library_runtime_owners_are_registered():
    manifest = json.loads((ROOT / "chrome_extension" / "manifest.json").read_text(encoding="utf-8"))
    isolated_scripts = manifest["content_scripts"][1]["js"]
    entry = (ROOT / "chrome_extension" / "background_entry.js").read_text(encoding="utf-8")
    assert "content_model_library_v145.js" in isolated_scripts
    assert entry.index('"conversation_route_recovery_v136.js"') < entry.index('"background_model_library_v145.js"')
    assert (ROOT / "app" / "worker_model_library_v145_patch.py").exists()
    server_entry = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    assert "install_worker_model_library_v145_patch(app)" in server_entry
    assert server_entry.index("install_model_observability_v144_patch(app)") < server_entry.index(
        "install_worker_model_library_v145_patch(app)"
    )
    # A package containing the validator is not enough: production must
    # actually activate the Worker catalog and reset it on reconnect.


def test_worker_native_app_tool_isolation_v49_is_required_before_dispatch():
    manifest = json.loads((ROOT / "chrome_extension" / "manifest.json").read_text(encoding="utf-8"))
    scripts = manifest["content_scripts"][1]["js"]
    contract = (ROOT / "chrome_extension" / "content_runtime_contract_v71.js").read_text(encoding="utf-8")
    preflight = (ROOT / "chrome_extension" / "background_runtime_preflight_v48.js").read_text(encoding="utf-8")
    bootstrap = (ROOT / "chrome_extension" / "content_bootstrap.js").read_text(encoding="utf-8")
    background = (ROOT / "chrome_extension" / "background_entry.js").read_text(encoding="utf-8")
    payload = version_contract_payload(FastAPI(version=SERVER_RUNTIME_VERSION))
    assert "content_tool_isolation_v49.js" in scripts
    assert "tool_isolation_v49:" in contract
    assert "native_tool_stream_v63: Number(nativeTool?.revision || 0) >= 64" in contract
    assert "result?.modules?.tool_isolation_v49" in preflight
    assert "worker_tool_isolation_preflight_failed" in preflight
    assert "safe_to_dispatch === true" in preflight
    assert "content_tool_isolation_v49.js" in bootstrap
    assert "background_tool_isolation_v49.js" in background
    assert payload["features"]["external_account_tool_isolation_fail_closed_v49"] is True
    assert "tool-isolation-v49-runtime-preflight-v49" in payload["server"]["feature_revision"]


def test_native_content_compatibility_hotfix_features_are_advertised():
    payload = version_contract_payload(FastAPI(version=SERVER_RUNTIME_VERSION))
    assert payload["features"]["native_interactive_control_label_budget_v1"] is True
    assert payload["features"]["native_partial_image_slot_projection_v1"] is True
    assert "native-control-label-budget-v1" in payload["server"]["feature_revision"]
    assert "native-control-budget-v1" in payload["chrome_bridge"]["build_revision"]


def test_v0_22_470_request_recovery_and_request_history_features_are_advertised():
    from app.runtime_contract import RUNTIME_FEATURE_REVISION
    assert SERVER_RUNTIME_VERSION == RELEASE_VERSION == "0.22.473"
    assert "webchat-github-mutation-outcome-fence-v1" in RUNTIME_FEATURE_REVISION
    assert "github-commit-object-readback-v1" in RUNTIME_FEATURE_REVISION
    assert "mode1-citation-source-popover-interaction-v1" in RUNTIME_FEATURE_REVISION
    assert "python-package-074-contract-v1" in RUNTIME_FEATURE_REVISION
    assert "github-pr-merge-head-sha-guard-v1" in RUNTIME_FEATURE_REVISION
    assert "request-aborted-sse-native-id-v291" in RUNTIME_FEATURE_REVISION
    assert "image-intent-clause-boundary-v1" in RUNTIME_FEATURE_REVISION
    assert "admin-request-history-no-operation-column-v99" in RUNTIME_FEATURE_REVISION
    payload = version_contract_payload(FastAPI(version=SERVER_RUNTIME_VERSION))
    assert payload["features"]["aborted_sse_native_identity_recovery_v291"] is True
    assert payload["features"]["image_intent_clause_boundary_v1"] is True
    assert payload["features"]["request_history_no_operation_column_v99"] is True
    worker = (ROOT / "chrome_extension" / "content_request_v6.js").read_text(encoding="utf-8")
    failure_start = worker.index('error: "ChatGPT network stream ended without a verified assistant completion"')
    failure_end = worker.index("        return;", failure_start)
    failure = worker[failure_start:failure_end]
    for field in (
        "network_terminal_evidence_source",
        "network_terminal_stream_matches_response",
        "native_message_identity_bound",
        "native_message_identity_reason",
        "native_final_capture_committed",
        "native_chunk_complete",
        "native_transport_ack_error",
        "network_unverified_elapsed_ms",
        "native_identity_abort_base_gates_satisfied",
        "native_identity_abort_candidate_seen",
        "native_identity_abort_candidate_stable_ms",
        "native_identity_abort_final_capture_attempted",
    ):
        assert f"{field}:" in failure


def test_realtime_protocol_contract_matches_live_bridge():
    assert LIVE_PROTOCOL_VERSION == "chat2api-live-v1"


def test_v148_release_contract_keeps_broker_terminal_authority():
    from pathlib import Path
    from app.runtime_contract import RELEASE_VERSION, CHROME_BRIDGE_BUNDLE_VERSION
    assert RELEASE_VERSION == "0.22.473"
    assert CHROME_BRIDGE_BUNDLE_VERSION == RELEASE_VERSION
    root = Path(__file__).resolve().parents[1]
    watchdog = (root / "app/request_stall_patch.py").read_text(encoding="utf-8")
    reaper = (root / "app/request_recovery_patch.py").read_text(encoding="utf-8")
    assert 'accepted = await broker.publish(' in watchdog
    assert 'await broker.release(state.request_id)' in watchdog
    assert 'await broker.release(str(state.request_id))' in reaper
    assert 'await broker.release(str(request_id))' in reaper


def test_v147_key_quota_replaces_per_key_concurrency_contract():
    payload = version_contract_payload(FastAPI(version=SERVER_RUNTIME_VERSION))
    assert payload["features"]["api_key_token_quota"] is True
    assert payload["features"]["api_key_concurrency_controls"] is False
    assert payload["features"]["server_side_same_api_fifo_v58"] is False
    assert payload["features"]["same_api_parallel_requests"] is True


def test_runtime_contract_payload_names_each_version_surface():
    runtime = FastAPI(version=SERVER_RUNTIME_VERSION)
    payload = version_contract_payload(runtime)
    assert payload["object"] == "chat2api.version"
    assert payload["server"]["package_version"] == PACKAGE_VERSION
    assert payload["server"]["runtime_version"] == SERVER_RUNTIME_VERSION
    assert payload["features"]["worker_model_sync_daily_v1"] is True
    assert payload["features"]["worker_foreground_capacity_socket_hello_v1"] is True
    assert "worker-foreground-capacity-socket-hello-v1" in payload["server"]["feature_revision"]
    assert "worker-foreground-capacity-socket-hello-v1" in payload["chrome_bridge"]["build_revision"]
    assert payload["features"]["free_default_model_mapping_v1"] is True
    assert payload["features"]["web_chat_voice_context_setup_turn_v1"] is True
    assert payload["features"]["web_chat_voice_system_instructions_v1"] is False
    assert payload["server"]["runtime_aligned"] is True
    payload = version_contract_payload(FastAPI(version=SERVER_RUNTIME_VERSION))
    assert payload["features"]["web_chat_github_planner_native_snapshot_recovery_v1"] is True
    assert payload["features"]["web_chat_github_planner_aborterror_only_v1"] is True
    assert payload["features"]["web_chat_github_planner_argument_allowlist_v1"] is True
    assert payload["features"]["web_chat_github_planner_native_identity_bound_v1"] is True
    assert payload["features"]["web_chat_github_planner_auto_resume_v1"] is True
    assert payload["features"]["web_chat_github_planner_retry_after_abort_v1"] is True
    assert payload["features"]["web_chat_github_planner_terminal_request_rotation_v1"] is True
    assert payload["features"]["web_chat_github_planner_completed_result_reuse_v1"] is True
    assert payload["features"]["web_chat_github_planner_native_split_text_recovery_v1"] is True
    assert payload["features"]["web_chat_github_planner_roleless_fallback_64k_v1"] is True
    assert payload["features"]["web_chat_github_planner_json_whitespace_preserved_v1"] is True
    assert payload["features"]["web_chat_github_planner_json_budget_64k_v1"] is True
    assert payload["features"]["web_chat_github_planner_oversize_fail_closed_v1"] is True
    assert payload["features"]["web_chat_conversation_delta_debounce_safe_v1"] is True
    assert payload["features"]["web_chat_github_mode1_truthful_no_write_delivery_v1"] is True
    assert payload["features"]["web_chat_native_dom_utf16_text_count_v1"] is True
    assert payload["features"]["web_chat_conversation_delta_inflight_coalescing_v1"] is True
    assert payload["features"]["web_chat_bracketed_transcript_boundary_v1"] is True
    assert payload["features"]["web_chat_github_partial_write_evidence_only_v1"] is True
    assert payload["features"]["web_chat_github_mode1_transcript_echo_recovery_v1"] is True
    assert payload["features"]["web_chat_github_named_branch_authorization_v1"] is True
    assert payload["features"]["web_chat_viewport_safe_composer_v1"] is True
    assert payload["features"]["web_chat_composer_tools_menu_portal_v1"] is True
    assert "webchat-composer-tools-menu-portal-v1" in payload["server"]["feature_revision"]
    assert payload["server"]["entrypoint"] == PRODUCTION_ENTRYPOINT
    assert payload["chrome_bridge"]["version"] == CHROME_BRIDGE_VERSION
    assert payload["chrome_bridge"]["bundle_version"] == CHROME_BRIDGE_BUNDLE_VERSION
    assert payload["chrome_bridge"]["persistent_window_pool_runtime_ready_revision"] == 146
    assert payload["features"]["persistent_window_runtime_preflight_v146"] is True
    assert payload["features"]["runtime_ready_standby_semantics_v146"] is True
    assert payload["features"]["worker_free_account_generation_capacity_v1"] is True
    assert payload["features"]["worker_upgrade_warmup_fifo_v1"] is True
    assert payload["features"]["worker_generation_queue_deadline_v1"] is True
    assert payload["features"]["worker_proxy_live_probe_v1"] is True
    assert payload["features"]["worker_physical_window_generation_capacity_separation_v1"] is True
    assert "worker-free-account-generation-capacity-v1" in payload["server"]["feature_revision"]
    assert "worker-upgrade-warmup-fifo-v1" in payload["server"]["feature_revision"]
    assert "worker-proxy-live-probe-v1" in payload["chrome_bridge"]["build_revision"]
    assert payload["protocols"]["realtime_voice"] == LIVE_PROTOCOL_VERSION


def test_runtime_contract_installs_once_and_after_latest_patch():
    runtime = FastAPI(version=SERVER_RUNTIME_VERSION)
    install_runtime_contract(runtime)
    install_runtime_contract(runtime)
    assert sum(1 for route in runtime.routes if getattr(route, "path", "") == "/version") == 1
    assert sum(1 for route in runtime.routes if getattr(route, "path", "") == ADMIN_VERSION_ASSET) == 1
    assert sum(1 for route in runtime.routes if getattr(route, "path", "") == ADMIN_EXTENSION_COLUMNS_ASSET) == 1

    entry = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    assert "install_runtime_contract(app)" in entry
    assert entry.index("install_v21_4_model_contract_patch(app)") < entry.index("install_v21_5_patch(app)")
    assert entry.index("install_v21_5_patch(app)") < entry.index("install_runtime_contract(app)")


def test_runtime_contract_is_final_admin_version_owner():
    runtime = FastAPI(version="0.21.4")

    @runtime.get("/admin")
    async def admin_page():
        return HTMLResponse('<html><body><div class="brand"><small>Server Console · v0.21.4</small></div><div id="status">v0.20.0</div><script src="/assets/historical.js"></script></body></html>')

    @runtime.get("/developers")
    async def developers_page():
        return HTMLResponse('<html><body><div class="brand"><small>Server Console · v0.21.4</small></div></body></html>')

    @runtime.get("/api/admin/overview")
    async def overview():
        return {"version": "0.21.4", "online_extensions": 2}

    @runtime.get("/api/admin/extensions")
    async def extensions():
        return {"clients": [{"client_id": "ext_a", "version": CHROME_BRIDGE_VERSION}]}

    install_runtime_contract(runtime)
    assert runtime.version == SERVER_RUNTIME_VERSION

    client = TestClient(runtime)
    html = client.get("/admin").text
    assert f'<script src="{ADMIN_VERSION_ASSET}"></script>' in html
    assert f'<script src="{ADMIN_EXTENSION_COLUMNS_ASSET}?v=0.22.473"></script>' in html
    assert html.index('/assets/historical.js') < html.index(ADMIN_VERSION_ASSET) < html.index(ADMIN_EXTENSION_COLUMNS_ASSET)

    developers_html = client.get("/developers").text
    assert ADMIN_VERSION_ASSET in developers_html
    assert ADMIN_EXTENSION_COLUMNS_ASSET not in developers_html

    script = client.get(ADMIN_VERSION_ASSET).text
    assert f'const VERSION = "{SERVER_RUNTIME_VERSION}"' in script
    assert "__chat2apiRuntimeVersionOwner" in script
    assert 'document.querySelector(".brand small")' in script
    assert 'document.getElementById("status")' in script
    assert "MutationObserver" in script

    columns_script = client.get(ADMIN_EXTENSION_COLUMNS_ASSET).text
    assert 'const VERSION = "0.22.320-worker-list-v158"' in columns_script
    assert 'const COLUMN_SCHEMA_REVISION = 153' in columns_script
    assert 'const STORAGE_KEY = "chat2api.extensionColumns.v3"' in columns_script
    assert 'const LEGACY_STORAGE_KEY = "chat2api.extensionColumns.v2"' in columns_script
    assert '{key: "bound_api_keys", label: "绑定 API Key 数"}' not in columns_script
    assert '{key: "worker_settings", label: "窗口数量"}' in columns_script
    assert '{key: "device_name", label: "设备名称"}' in columns_script
    assert '{key: "occupancy", label: "请求 / 当前窗口"}' in columns_script
    assert 'button.id = "extensionColumnSettingsButton"' in columns_script
    assert 'document.documentElement.dataset.chat2apiWorkerListSingleRenderer = "1"' in columns_script
    assert 'const REMOVED_KEYS = new Set(["concurrency", "reserve_windows", "bound_api_keys", "occupied_windows", "version", "network"])' in columns_script

    overview_payload = client.get("/api/admin/overview").json()
    assert overview_payload["version"] == SERVER_RUNTIME_VERSION

    extension_payload = client.get("/api/admin/extensions").json()
    assert extension_payload["clients"][0]["version"] == CHROME_BRIDGE_VERSION
    assert "version" not in extension_payload


def test_public_system_health_version_matches_runtime_contract():
    runtime = FastAPI(version="0.21.0")

    @runtime.get("/")
    async def historical_root():
        return {"version": "0.21.0", "admin": "/admin"}

    @runtime.get("/healthz")
    async def historical_health(fail: bool = False):
        if fail:
            return JSONResponse(
                {"status": "unavailable", "version": "upstream-error"},
                status_code=503,
            )
        return {"status": "ok", "online_extensions": 3, "version": "0.21.0"}

    install_runtime_contract(runtime)
    with TestClient(runtime) as client:
        authoritative = client.get("/version").json()["server"]["runtime_version"]
        assert authoritative == SERVER_RUNTIME_VERSION
        assert client.get("/").json() == {
            "version": authoritative, "admin": "/admin",
        }
        healthy = client.get("/healthz")
        assert healthy.json() == {
            "status": "ok", "online_extensions": 3, "version": authoritative,
        }
        assert healthy.headers["cache-control"] == "no-store"
        unhealthy = client.get("/healthz?fail=true")
        assert unhealthy.status_code == 503
        assert unhealthy.json() == {"status": "unavailable", "version": "upstream-error"}


def test_readme_describes_version_contract_and_voice_status():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"Python package：`{PACKAGE_VERSION}`" in readme
    assert "Server runtime / console：`" in readme
    assert "Chrome Bridge：`" in readme
    assert "GET /version" in readme
    assert f"Server runtime / console：`{SERVER_RUNTIME_VERSION}`" in readme
    assert "完整版本规则见 `docs/VERSIONING.md`" in readme
    assert "语音生成、语音对话尚未实现" not in readme

def test_request_terminal_migration_owns_one_loaded_controller():
    manifest = json.loads((ROOT / "chrome_extension/manifest.json").read_text(encoding="utf-8"))
    scripts = manifest["content_scripts"][1]["js"]
    assert scripts.count("content_request_v6.js") == 1
    assert "content_request_stall_guard_v34.js" not in scripts
    assert "content_request_interruption_bridge_v72.js" not in scripts
    assert "content_response_stream_recovery_v69.js" not in scripts
    assert "content_guard.js" not in scripts
    bootstrap = (ROOT / "chrome_extension/content_bootstrap.js").read_text(encoding="utf-8")
    assert '"content_request_stall_guard_v34.js"' not in bootstrap
    assert '"content_guard.js"' not in bootstrap
    assert "content_rate_limit_guard_v52.js" in scripts
    quota = (ROOT / "chrome_extension/content_conversation_quota_failover_v95.js").read_text(encoding="utf-8")
    detector = (ROOT / "chrome_extension/content_rate_limit_guard_v52.js").read_text(encoding="utf-8")
    assert "base.listener = listener" not in quota
    assert 'type: "chat.error"' not in detector
    request = (ROOT / "chrome_extension/content_request_v6.js").read_text(encoding="utf-8")
    assert "resolveBlockingInterruption({force:true,phase:\"before-request\"})" in request
    assert 'type: "chat.completed"' in request
    assert 'source: "chat2api-model-authority-v144"' in request
    assert "request_id: active.requestId" in request
    assert "authority: null" in request
    assert "terminal: true" in request
    assert "reconcileStrictTerminal" not in request


def test_v245_short_reply_is_owned_by_single_request_controller():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] /
              "chrome_extension/content_request_v6.js").read_text(encoding="utf-8")
    assert 'reason:"fresh-roleless-short-answer-v245"' in source
    assert 'rendered.rolelessHeaderVerified ? 3 : 8' in source
    assert 'abortedReplyStableSince(abortedRenderedCandidateSince, rendered)' in source
    assert source.count('type: "chat.completed", request_id: active.requestId') >= 1
    assert 'baselineRolelessHeadings' in source

def test_v246_roleless_rich_reply_preserves_one_terminal_controller():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] /
           "chrome_extension/content_request_v6.js").read_text(encoding="utf-8")
    assert '"fresh-roleless-rich-answer-v246"' in src
    assert '"fresh-roleless-compact-div-v248"' in src
    assert "verifiedRolelessRichAbortCandidate(active, current)" in src
    assert "current.latest === current.rolelessHeading.nextElementSibling" in src
    assert "abortedReplyStableSince(abortedRenderedCandidateSince, rendered)" in src
    assert 'response_terminal_source: rendered.rolelessRichVerified' in src

def test_v247_single_worker_terminal_and_file_archive_separation():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    worker = (root / "chrome_extension/content_request_v6.js").read_text(encoding="utf-8")
    backend = (root / "app/main.py").read_text(encoding="utf-8")
    assert "v247-same-request-roleless-rich-DIV-with-fresh-toolbar" in worker
    assert "media_file_ready_since_submit_ms" in worker
    assert "type: \"chat.completed\"" in worker
    # The formal Server entry delegates to a single failure-atomic handoff,
    # which still invokes deferred file staging after successful image rewrite.
    mixed = (root / "app/mixed_media_archive_v280.py").read_text(encoding="utf-8")
    assert "return archive_mixed_reply(" in backend
    assert "rewritten, files = deferred_generated_files.rewrite(" in mixed
    assert "media_archive.rewrite_markdown(" in mixed
    assert "/api/generated-files/pending/{file_id}/{access_token}" in backend

def test_v248_compact_div_uses_original_single_terminal_controller():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] /
              "chrome_extension/content_request_v6.js").read_text(encoding="utf-8")
    assert "fresh-roleless-compact-div-v248" in source
    assert "shortRolelessSourceOverlap(raw, observed)" in source
    assert "verifiedRolelessRichAbortCandidate(active, current)" in source
    assert "abortedReplyStableSince(abortedRenderedCandidateSince, rendered)" in source
    assert 'type: "chat.completed", request_id: active.requestId' in source

def test_v249_native_file_candidate_probe_is_bounded_and_not_a_terminal_owner():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    main = (root / "chrome_extension/native_file_main_v210.js").read_text(encoding="utf-8")
    isolated = (root / "chrome_extension/content_native_file_v210.js").read_text(encoding="utf-8")
    controller = (root / "chrome_extension/content_request_v6.js").read_text(encoding="utf-8")
    assert "candidateExclusionEvidence(scope)" in isolated
    assert "media_native_file_candidate_exclusion_counts:" in controller
    assert "source.slice(0,48)" not in isolated  # no source-text logging
    assert 'const nodes=[...scope.querySelectorAll(' in isolated
    assert ".slice(0,48)" in isolated
    assert 'type: "chat.completed"' not in main
    assert 'type: "chat.completed"' not in isolated

def test_v250_abcd_disconnect_is_presentation_recovery_not_worker_terminal():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] /
              "app/admin_playground_abcd_v197.js").read_text(encoding="utf-8")
    assert "recoverDisconnectedStream(requestId,update)" in source
    assert '"/outcome?full_text=1"' in source
    assert "response_text_truncated===true" in source
    assert "recovered_after_disconnect:out.recovered===true" in source
    assert "if(!stopped||!done||!nativeEof)" in source
    assert "SSE 连接已断开，服务端仍在运行" in source


def test_v251_terminal_recovery_migration_keeps_single_request_controller():
    manifest = json.loads((ROOT / "chrome_extension" / "manifest.json").read_text("utf-8"))
    scripts = manifest["content_scripts"][1]["js"]
    assert scripts.count("content_request_v6.js") == 1
    source = (ROOT / "chrome_extension" / "content_request_v6.js").read_text("utf-8")
    assert "function abortedReplyStableThreshold(rendered)" in source
    assert "shortReplyStabilityPolicy?.requiredStableMs(rendered) ?? 8000" in source
    # Externally visible terminal state must remain owned by request-v6,
    # not the native file observer, model inspector or read-only probes.
    for path in ("content_native_file_v210.js", "native_file_main_v210.js",
                 "content_model_evidence_v144.js", "model_evidence_main_v144.js"):
        observer = (ROOT / "chrome_extension" / path).read_text("utf-8")
        assert 'type: "chat.completed"' not in observer
        assert 'type: "chat.error"' not in observer


def test_v252_native_prompt_uses_one_request_v6_editor_writer():
    source = (ROOT / "chrome_extension" / "content_request_v6.js").read_text("utf-8")
    assert "async function setComposerTextBatched(active, element, text)" in source
    assert "await setComposerTextBatched(active, composer, prompt)" in source
    assert "await setComposerTextBatched(active, editor, active.prompt)" in source
    assert "Native editor batch cancelled or detached" in source
    assert "prompt_batched_native_verified:true" in source
    assert "function abortedReplyStableThreshold(rendered)" in source


def test_roleless_plain_fallback_v252_stays_request_v6_owned():
    source=(ROOT / "chrome_extension" / "content_request_v6.js").read_text("utf-8")
    assert "function verifiedPlainRolelessCaptureFallback(active, rendered, captured)" in source
    assert "coverage.independent_count>3" in source
    assert "coverage.independent_chars>60" in source
    assert "response_terminal_plain_roleless_fallback" in source
    assert "function abortedReplyStableThreshold(rendered)" in source


def test_file_type_evidence_is_observational_under_only_request_v6_terminal_owner():
    content=(ROOT/"chrome_extension"/"content_request_v6.js").read_text("utf-8")
    assert "function fileHandoffTypeInventory(required, captured)" in content
    assert "media_file_handoff_verified_types: fileHandoffInventory.verified" in content
    assert "media_native_file_unresolved_failures: nativeUnresolvedFailedTypes" in content
    assert "function abortedReplyStableThreshold(rendered)" in content


def test_ec46_long_prompt_rebind_is_single_write_owner():
    source = (ROOT / "chrome_extension" / "content_request_v6.js").read_text("utf-8")
    assert "prompt-native-verified-but-unbound" in source
    assert "Long prompt verified but not bound to active ChatGPT composer" in source
    assert "send_revalidation_revision: 254" in source
    assert "send_long_prompt_rewrite_blocked:" in source
    assert "&& active.prompt.length < 8192" in source


def test_compact_reply_serializer_recovery_preserves_single_v6_terminal_owner():
    source = (ROOT / "chrome_extension" / "content_request_v6.js").read_text("utf-8")
    assert "response_recovery_compact_plain_fallback:" in source
    assert "rendered.reason === \"fresh-roleless-compact-div-v248\"" in source
    assert "compact && !shortRolelessSourceOverlap(raw,active.networkObservedText)" in source
    assert "coverage.independent_chars>60" in source
    assert "function abortedReplyStableThreshold(rendered)" in source


def test_v255_native_zip_fallback_selects_only_verified_original_file_types():
    source = (ROOT / "chrome_extension" / "content_native_file_v210.js").read_text("utf-8")
    assert 'session.files.has("chat2api-artifacts.zip")' in source
    assert '["xlsx","pptx","json"].every(ext=>Boolean(byExt[ext]?.data_url))' in source
    assert 'synthesized_zip:session.synthesizedZip===true' in source
    assert 'type: "chat.completed"' not in source


def test_v253_probe_topology_has_server_ingress_contract():
    browser = (ROOT / "chrome_extension" / "content_probe_supervisor_v1.js").read_text("utf-8")
    server = (ROOT / "app" / "worker_probe_store.py").read_text("utf-8")
    for key in (
        "scene_uncovered_between_heading_toolbar_count",
        "scene_uncovered_shared_bounded_ancestor_count",
        "scene_uncovered_outside_candidate_ancestry_count",
    ):
        assert key in browser and key in server


def test_native_dom_evidence_migration_has_one_scoped_owner_without_terminal_authority():
    manifest = json.loads((ROOT / "chrome_extension" / "manifest.json").read_text("utf-8"))
    scripts = manifest["content_scripts"][1]["js"]
    assert scripts.count("content_native_dom_evidence_v1.js") == 1
    assert scripts.index("content_native_content_v1.js") < scripts.index("content_native_dom_evidence_v1.js")
    assert scripts.index("content_native_dom_evidence_v1.js") < scripts.index("content_request_v6.js")
    request=(ROOT / "chrome_extension" / "content_request_v6.js").read_text("utf-8")
    evidence=(ROOT / "chrome_extension" / "content_native_dom_evidence_v1.js").read_text("utf-8")
    source=(ROOT / "chrome_extension" / "content_native_content_v1.js").read_text("utf-8")
    assert '__CHAT2API_NATIVE_DOM_EVIDENCE_V1__?.capture?.(' in request
    assert 'type:"chat.native.dom_evidence"' in evidence
    assert '__CHAT2API_NATIVE_DOM_EVIDENCE_V1__?.replyRoots?.(active)' in source
    for forbidden in ('chat.completed', 'chat.error', 'chat.cancelled', 'request-v6 terminal'):
        assert forbidden not in evidence
    server=(ROOT / "app" / "main.py").read_text("utf-8")
    assert 'message_type == "chat.native.dom_evidence"' in server
    assert "native_dom_evidence.save(request_id,owner,message.get(" in server


def test_native_verified_reply_container_sidecar_is_not_diagnostic_only():
    native=(ROOT/"chrome_extension"/"content_native_content_v1.js").read_text("utf-8")
    evidence=(ROOT/"chrome_extension"/"content_native_dom_evidence_v1.js").read_text("utf-8")
    assert 'replyRegion?.scope === "verified_reply_container"' in native
    assert 'scope:"verified_reply_container"' in evidence
    assert 'replyRegion.roots' in native
    # Still reject partial/unsafe scopes, never serialize the whole page.
    assert 'scopedRoots' in native and 'build(reply, 0)' in native


def test_f7c8_media_handoff_does_not_complete_while_page_is_generating():
    source=(ROOT/"chrome_extension"/"content_request_v6.js").read_text("utf-8")
    assert 'function mediaHandoffTerminalReady(active, generating, pageWorking' in source
    assert 'if (generating || pageWorking) return false;' in source
    assert 'mediaHandoffTerminalReady(active, generating, pageWorking, Date.now(), scopedMediaBoundary)' in source
    assert 'media-handoff-await-page-terminal' in source
    # Keep existing request-v6 as the only authority for completion, rather
    # than permitting Worker probes or image archive callbacks to terminate.
    assert source.count('response_terminal_source: "verified-request-media-dom-v176"') == 1
    assert 'globalThis.__CHAT2API_PROBE_SUPERVISOR_V1__?.capture?.(' in source


def test_062f_media_terminal_requires_source_structure_coverage():
    request=(ROOT/"chrome_extension"/"content_request_v6.js").read_text("utf-8")
    assert 'scene_finish_after_all_blocks === true' in request
    assert 'scene_uncovered_block_count' in request
    assert 'scene_uncovered_block_chars' in request
    # req_97338 had 926 changed blocks but only 3 orphan headings (37 chars).
    # A large answer must not be finalized from an unverified scope merely
    # because the uncovered material is short.
    assert 'scene.changed >= 10 && scene.uncovered > 0' in request
    assert 'media_terminal_scene_uncovered_blocks' in request
    assert 'mediaHandoffTerminalReady(active, generating, pageWorking, Date.now(), scopedMediaBoundary)' in request


def test_v262_windows_diagnostic_is_not_a_request_terminal_owner():
    """New Windows capture must stay on its own authenticated diagnostic path."""
    entry = (ROOT / "chrome_extension" / "background_entry.js").read_text(encoding="utf-8")
    collector = (ROOT / "chrome_extension" / "background_native_page_diagnostic_v1.js").read_text(encoding="utf-8")
    server = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    api = (ROOT / "app" / "native_page_diagnostic_api.py").read_text(encoding="utf-8")
    assert '"background_native_page_diagnostic_v1.js"' in entry
    assert '"native.page.windows.start"' in collector
    assert '"native.page.windows.chunk"' in collector
    assert '"native.page.windows.finished"' in collector
    assert 'const VERSION="windows-dom-1.1.2"' in collector
    assert 'const createWindow=globalThis.chat2apiCreateWindowStaggered' in collector
    assert 'trackComposerReady:true' in collector
    assert 'beforeCreate:async()=>assertComposerOpenAllowed(reason)' in collector
    assert 'chrome.tabs.create({url:"about:blank",active:showTab,windowId})' in collector
    assert 'chrome.windows.create(' not in collector
    assert 'url:"about:blank"' in collector
    assert 'diagnosticTabs.add(tab.id)' in collector
    assert 'await chrome.tabs.update(tab.id,{url:job.conversation_url})' in collector
    assert 'diagnostic_conversation_redirected' in collector
    assert 'generation_active:generationActive' in collector
    assert 'if(seen>=3&&meta.complete&&meta.boundary_verified)break;' in collector
    assert 'if message_type in {"native.page.windows.chunk","native.page.windows.finished","native.page.windows.progress","native.page.windows.tool.updated"}:' in server
    assert '"native.page.windows.tool.update"' in collector
    assert 'chrome.userScripts.execute({' in collector
    assert '"userScripts"' in (ROOT / "chrome_extension" / "manifest.json").read_text(encoding="utf-8")
    assert 'if platform=="windows":' in api
    assert '"visual_verified":False' in api
    assert 'if platform=="windows" and not url:' in api
    request = (ROOT / "chrome_extension" / "content_request_v6.js").read_text(encoding="utf-8")
    assert "native.page.windows" not in request
    assert 'native.page.windows.progress' in server
    assert '"show_tab":show_tab' in api
    assert '"trace_file":"execution_trace.json"' in api
    assert 'nativePageForeground' in (ROOT / "app" / "worker_probe_ui_patch.py").read_text(encoding="utf-8")
    assert 'nativePageShowTimeline' in (ROOT / "app" / "admin_worker_tools_v1.js").read_text(encoding="utf-8")



def test_v286_request_owned_native_multi_toolbar_contract():
    """A verified whole assistant DIV may outvote overlapping toolbar ancestors.

    It must NEVER grant authority to unverified candidates, prior user turns,
    page roots, legacy toolbars, or change the request-v6 terminal owner.
    """
    source = (ROOT / "chrome_extension" / "content_request_v6.js").read_text("utf-8")
    assert "const exactRoleless = roleless?.rolelessRichVerified === true" in source
    assert "Boolean(roleless.finishAction) && scopes.has(candidate)" in source
    assert "const selectedScopes = exactRoleless ? new Set([candidate]) : scopes" in source
    assert 'if (selectedScopes.size !== 1) return gate(' in source
    assert "native_scope_gate_reason:" in source
    assert "native_scope_gate_facts:" in source
    assert 'active.nativeCaptureFailure = "native-reply-scope-unverified"' in source
    assert 'if (event?.type === "chat.completed" && active)' in source


def test_v297_native_virtual_editor_authority_is_read_only_request_scoped():
    """Request-v6 retains terminal authority; MAIN-world editor bridge reads data only."""
    root = ROOT / "chrome_extension"
    manifest = json.loads((root / "manifest.json").read_text("utf-8"))
    background = (root / "background_entry.js").read_text("utf-8")
    bridge = (root / "background_native_editor_state_v297.js").read_text("utf-8")
    observer = (root / "content_native_content_v1.js").read_text("utf-8")
    controller = (root / "content_request_v6.js").read_text("utf-8")
    assert "scripting" in manifest["permissions"]
    assert "background_native_editor_state_v297.js" in background
    assert 'world:"MAIN"' in bridge
    assert 'sender.frameId !== 0' in bridge
    assert "HOSTS.has(url.hostname)" in bridge
    assert 'data-chat2api-native-code-probe-v297' in bridge
    assert 'doc.sliceString(0,size)' in bridge
    assert "state.doc" not in observer
    assert 'VERIFIED_EDITOR_SCOPES.has(region?.scope)' in observer
    assert "active.nativeEditorDocs = new Map()" in observer
    assert 'native_code_editor_state_resolved:' in controller
    assert "chat2api.native.editor.read-v297" in observer
    assert "chat2api.native.editor.read-v297" in bridge
    assert 'chat.native.snapshot' in observer
    assert "native_final_capture_committed:" in controller
    assert "chat.completed" in controller


def test_v299_verified_editor_source_has_one_worker_terminal_owner():
    """Main-world read produces data, request-v6 alone can publish it."""
    root = ROOT / "chrome_extension"
    controller = (root / "content_request_v6.js").read_text("utf-8")
    bridge = (root / "background_native_editor_state_v297.js").read_text("utf-8")
    rich = (root / "content_rich_response_v69.js").read_text("utf-8")
    assert "native_canonical_code_integrated:" in controller
    assert "rich.mergeVerifiedEditorMarkdown(event.text," in controller
    assert "active.nativeMessageIdentityBound === true" in controller
    assert "chat2api.native.editor.read-v297" in bridge
    assert "readCodeMirrorDocument" in bridge
    assert "spliceVerifiedCodeIntoCanonical" in rich
    assert "code-position-unverified" in rich
    assert "chat.completed" not in bridge
    assert "chat.completed" not in rich



def test_v301_request_v6_retains_unique_terminal_owner_for_readonly_code_probe():
    """Runtime contract: editor probe cannot publish completed/error itself."""
    controller = (ROOT / "chrome_extension" / "content_request_v6.js").read_text("utf-8")
    observer = (ROOT / "chrome_extension" / "content_native_content_v1.js").read_text("utf-8")
    reader = (ROOT / "chrome_extension" / "background_native_editor_state_v297.js").read_text("utf-8")
    broker = (ROOT / "app" / "broker.py").read_text("utf-8")
    assert "native_editor_probe_scanned:" in controller
    assert "native_editor_probe_attachments:" in controller
    assert "native_editor_probe_virtualized:" in controller
    assert 'type:"chat2api.native.editor.read-v297"' in observer
    assert 'type:"chat2api.native.ack"' in observer
    assert 'world:"MAIN"' in reader
    assert "MAX_EDITOR_SCAN=4096" in reader
    assert '"native_editor_probe_scanned"' in broker
    assert '"native_editor_probe_virtualized"' in broker
    for optional in (reader, observer):
        assert 'type:"chat.completed"' not in optional
        assert 'type:"chat.error"' not in optional


def test_v302_code_fallback_cannot_create_a_second_terminal_owner():
    controller=(ROOT/"chrome_extension/content_request_v6.js").read_text("utf-8")
    reader=(ROOT/"chrome_extension/background_native_editor_state_v297.js").read_text("utf-8")
    native=(ROOT/"chrome_extension/content_native_content_v1.js").read_text("utf-8")
    rich=(ROOT/"chrome_extension/content_rich_response_v69.js").read_text("utf-8")
    assert 'react-owned-code-v302' in reader
    assert 'react-owned-code-v302' in native
    assert 'react-owned-code-v302' in rich
    assert "native_editor_react_recovered:" in controller
    assert "mergeVerifiedEditorMarkdown" in controller
    assert 'type:"chat.completed"' not in reader
    assert 'type:"chat.cancelled"' not in reader
    assert 'type:"chat.error"' not in reader



def test_server_default_model_routing_skips_picker_and_reasoning_ui():
    root=ROOT/"chrome_extension"
    router=(root/"model_routing_v2.js").read_text(encoding="utf-8")
    handler=router[router.index("handleServerMessage = async function handleDynamicModelRouting"):]
    assert 'model_selection_strategy: "server-default-no-ui"' in handler
    assert "server_default_model" in handler
    assert "preflightRequest(tab.id, message)" in handler
    assert "prepareAttachments(tab.id, message.attachments || [])" in handler
    assert "selectValidatedModel" not in handler
    assert "safeConfirmBeforeRequest" not in handler
    assert "prepareReasoning" not in handler
    assert "chat2api.reasoning.prepare.v7" not in handler



def test_v305_only_request_v6_owns_code_editor_scope_and_media_terminal():
    from pathlib import Path
    root=Path(__file__).resolve().parents[1]
    owner=(root/"chrome_extension/content_request_v6.js").read_text("utf-8")
    observer=(root/"chrome_extension/content_native_dom_evidence_v1.js").read_text("utf-8")
    assert "function hasUntrustedReplyInput(scope)" in owner
    assert "hasUntrustedReplyInput," in owner
    assert "!hasUntrustedReplyInput(scope)" in owner
    assert "hasUntrustedReplyInput(prior)" in owner
    assert "hasUntrustedReplyInput(scope)) continue" in owner
    assert "contract?.hasUntrustedReplyInput" in observer
    assert "scene.uncovered > 0" in owner
    assert "literalCode" in owner
    assert 'type:"chat.completed"' not in observer
    assert 'type:"chat.error"' not in observer



def test_v306_virtual_editor_recovery_is_owned_by_request_v6_without_second_terminal():
    """Bound React evidence is diagnostic; no helper may authorize a second final."""
    from pathlib import Path
    root=Path(__file__).resolve().parents[1]
    owner=(root/"chrome_extension/content_request_v6.js").read_text("utf-8")
    reader=(root/"chrome_extension/background_native_editor_state_v297.js").read_text("utf-8")
    native=(root/"chrome_extension/content_native_content_v1.js").read_text("utf-8")
    broker=(root/"app/broker.py").read_text("utf-8")
    assert 'native_editor_react_hook_nodes:' in owner
    assert 'native_editor_react_array_nodes:' in owner
    assert 'native_editor_react_document_nodes:' in owner
    assert "react_hook_nodes" in reader
    assert "inspectHooks(fiber)" in reader
    assert "react_array_nodes" in reader
    assert "inspectDocLike" in reader
    assert "react_document_nodes" in native
    assert "native_editor_react_document_nodes" in broker
    assert 'type:"chat.completed"' not in reader
    assert 'type:"chat.completed"' not in native
    assert "rich.mergeVerifiedEditorMarkdown(event.text," in owner


def test_v307_no_early_error_while_page_is_still_thinking_and_stale_streams_are_quarantined():
    """A vanished browser clone SSE is not page completion, and not a 3s failure."""
    from pathlib import Path
    import subprocess
    root = Path(__file__).resolve().parents[1]
    owner = (root / "chrome_extension/content_request_v6.js").read_text("utf-8")
    observer = (root / "chrome_extension/content_network_stream_recovery_v55.js").read_text("utf-8")
    assert "function unverifiedNetworkFailureReady(active, now, pageWorking, generating" in owner
    assert "now - ended < 20000" in owner
    # A three-image tool job may emit a short, non-terminal first stream,
    # yet no generated image is visible until minutes later. Preserve
    # request-v6's strict text guard, but don't falsely terminal-error the
    # same image request before its first actual image can appear.
    assert "if (imageCreationRequested && now - ended < 180000)" in owner
    assert "generating, captureMedia, imageCreationRequested)" in owner
    assert "network_unverified_idle_failure_grace_ms:" in owner
    assert "if (generating || pageWorking) return false" in owner
    assert "network_unverified_fail_closed_after_page_idle: true" in owner
    assert "network_unverified_page_working: upstreamStillWorking()" in owner
    assert "networkStreamResponseId === row.streamId" in observer
    assert "active.networkUnverifiedStreamId = row.streamId" in observer
    assert "active.networkStreamEndedWithoutTerminalAt = 0" in observer
    assert "network_stream_stale_relative_to_request:" in observer
    assert 'type: "chat.completed"' not in observer
    assert "chat.error" not in observer
    result = subprocess.run(
        ["node", "tests/network_unverified_page_grace_v307.mjs"],
        cwd=root, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_v309_canonical_editor_merge_uses_verified_same_request_reply_not_nested_paragraph():
    """Native full-code recovery may not lose a sibling editor at final egress."""
    from pathlib import Path
    import subprocess
    root=Path(__file__).resolve().parents[1]
    worker=(root/"chrome_extension/content_request_v6.js").read_text("utf-8")
    assert "function canonicalEditorReplyRoot(active, verifiedNativeSelectionRoot" in worker
    assert "canonicalEditorReplyRoot(active,nativeSelectionRoot)" in worker
    assert 'codeResult.reason="verified-editor-merge-root-unavailable"' in worker
    assert "hasUntrustedReplyInput(root)" in worker
    assert "root.contains(editor)" in worker
    assert "nativeSelectionRoot=rolelessScope.roots[0]" in worker
    assert "rich.mergeVerifiedEditorMarkdown(event.text," in worker
    result=subprocess.run(["node","tests/native_verified_code_merge_scope_v309.mjs"],
                          cwd=root,capture_output=True,text=True,timeout=20)
    assert result.returncode==0,result.stdout+result.stderr



def test_v311_one_request_v6_terminal_owns_preack_codemerge_provenance():
    """Preparing editor bytes is not a second completion or native finality."""
    from pathlib import Path
    root=Path(__file__).resolve().parents[1]
    owner=(root/"chrome_extension/content_request_v6.js").read_text("utf-8")
    native=(root/"chrome_extension/content_native_content_v1.js").read_text("utf-8")
    renderer=(root/"chrome_extension/content_rich_response_v69.js").read_text("utf-8")
    broker=(root/"app/broker.py").read_text("utf-8")
    assert "native.capture(active, true)" in owner
    assert "prepared?.requestId===active.requestId" in owner
    assert "prepared.messageId===currentId" in owner
    assert "prepared.integrated===active.nativeEditorStateCandidateCount" in owner
    assert "rich.spliceVerifiedCodeIntoCanonical(event.text," in owner
    assert "native_editor_prepared_ready:" in owner
    assert "native_editor_prepared_reason:" in owner
    assert "await resolveVirtualEditorDocs(active);" in native
    assert "prepareVerifiedEditorMarkdown(root,docs)" in native
    assert "function prepareVerifiedEditorMarkdown(node, verifiedEditorDocs)" in renderer
    assert 'native_editor_prepared_ready' in broker
    assert 'native_editor_prepared_reason' in broker
    assert 'type:"chat.completed"' not in native
    assert 'type:"chat.error"' not in native
    assert 'type:"chat.completed"' not in renderer



def test_v313_original_chatgpt_abort_lifecycle_is_content_free_observer_only():
    """No second stream terminal or native AbortController ownership."""
    from pathlib import Path
    import subprocess
    root=Path(__file__).resolve().parents[1]
    main=(root/"chrome_extension/network_stream_main_v55.js").read_text("utf8")
    bridge=(root/"chrome_extension/content_network_stream_recovery_v55.js").read_text("utf8")
    assert "native_signal_abort_reason_kind:" in main
    assert "native_signal_abort_visibility:" in main
    assert "native_pagehide_during_stream:" in main
    assert "native_pagehide_before_abort:" in main
    assert "native_visibility_hidden_during_stream:" in main
    assert "removeLifecycle();" in main
    assert "signal?.removeEventListener?.(" in main
    assert "network_stream_native_pagehide_during_stream:" in bridge
    assert "network_stream_native_abort_reason_kind:" in bridge
    assert "network_stream_native_abort_visibility:" in bridge
    assert 'network_terminal_authority: "request-v6"' in bridge
    assert 'type:"chat.completed"' not in main
    assert "controller.abort()" not in main
    result=subprocess.run(["node","tests/network_native_abort_page_lifecycle_v313.mjs"],
                          cwd=root,capture_output=True,text=True,timeout=20)
    assert result.returncode==0,result.stdout+result.stderr


def test_v312_playground_SSE_document_lifecycle_is_evidence_only():
    """An admin pagehide must never cancel the original production API run."""
    from pathlib import Path
    root=Path(__file__).resolve().parents[1]
    html=(root/"app/admin.py").read_text("utf8")
    ui=(root/"app/admin_playground_abcd_v197.js").read_text("utf8")
    server=(root/"app/playground_chat_patch.py").read_text("utf8")
    assert "keepalive:opt.keepalive===true" in html
    assert 'globalThis.addEventListener?.("pagehide",onPageHide)' in ui
    assert 'globalThis.removeEventListener?.("pagehide",onPageHide)' in ui
    assert 'client_pagehide_after_ms:relative(pagehideAt)' in ui
    assert 'client_pagehide_seen:pagehideSeen' in ui
    assert 'failed:phase==="incomplete",phase' in ui
    assert 'void persistClientTruth(lifecycleFacts(),"progress",true)' in ui
    assert '"client_pagehide_seen"' in server
    assert '"client_visibility_hidden_seen"' in server
    assert 'client_pagehide_after_ms' in server
    assert 'prior.get(key) is True' in server
    assert 'reader.cancel()' in ui  # Only existing incomplete-reader cleanup
    assert 'onPageHide=(evt)=>{' in ui
    assert 'reader.cancel()' not in ui[
        ui.index('const onPageHide=(evt)=>{'):
        ui.index('globalThis.addEventListener?.("pagehide",onPageHide)')]


def test_v314_aborted_provisional_terminal_does_not_hold_browser_lease():
    """A 34-char provisional marker is not a valid stream EOF or full answer."""
    from pathlib import Path
    import subprocess
    root=Path(__file__).resolve().parents[1]
    worker=(root/"chrome_extension/content_request_v6.js").read_text("utf8")
    bridge=(root/"chrome_extension/content_network_stream_recovery_v55.js").read_text("utf8")
    assert "function unverifiedNetworkFailureReady(active, now, pageWorking, generating," in worker
    assert "confirmedTransportTerminal(active)" in worker
    assert "networkTerminalTransportErrorAt" in worker
    assert "network_unverified_provisional_terminal_seen" in worker
    assert 'response_integrity_guard: "verified-network-terminal-v314"' in worker
    # Real 20-table req_13338 stalled without native ID/boundary telemetry.
    # The same request-v6 binding decision is now audited during progress
    # without exporting any body/DOM or creating a second terminal.
    assert "captureNativeProgressIfDue(active, current, Date.now());" in worker
    assert "await native.capture(active, true);" in worker
    assert 'diagnostic(active,"native-reply-scope-checkpoint"' in worker
    assert 'native_boundary_message_identity_facts:' in worker
    assert 'native_boundary_gate_facts:' in worker
    assert 'Date.now()-active.nativeBoundaryAuditAt>=30000' in worker
    assert "active.networkStreamEndedWithoutTerminalAt = Date.now();" in bridge
    assert 'type: "chat.completed"' not in bridge
    result=subprocess.run(["node","tests/network_provisional_terminal_quiet_failure_v314.mjs"],
                          cwd=root,capture_output=True,text=True,timeout=20)
    assert result.returncode==0,result.stdout+result.stderr


def test_windows_worker_server_origin_migration_and_socket_generation_guard():
    background = (ROOT / "chrome_extension" / "background.js").read_text(encoding="utf-8")
    popup = (ROOT / "chrome_extension" / "popup.js").read_text(encoding="utf-8")
    popup_html = (ROOT / "chrome_extension" / "popup.html").read_text(encoding="utf-8")
    server = (ROOT / "app" / "main.py").read_text(encoding="utf-8")

    assert 'const DEFAULT_SERVER_URL = "https://api.numbot.cn";' in background
    assert 'const LEGACY_DEFAULT_SERVER_URL = "https://chat2api.mv3.cn";' in background
    assert "isLegacyDefaultServer(settings.serverUrl)" in background
    assert "settings.serverUrl = DEFAULTS.serverUrl" in background
    assert "if (socket !== connection) return;" in background
    assert 'server=${serverHost(settings.serverUrl)}' in background
    assert 'id="serverTarget"' in popup_html
    assert "new URL(settings.serverUrl || DEFAULT_SERVER_URL).host" in popup
    assert "actionMessageUntil" in popup
    assert "不要反复更换授权码来修复地址或连接问题" in popup
    assert "Worker 会自动重连" in popup
    assert "Extension WebSocket authentication rejected client_id=%s reason=%s" in server



def test_linux_worker_public_worker_id_is_advertised_without_changing_internal_controller_keys():
    from app.runtime_contract import RUNTIME_FEATURE_REVISION
    linux_ui = (ROOT / "app" / "admin_linux_device_authority_v124.js").read_text(encoding="utf-8")
    assert "linux-worker-public-ext-id-v1" in RUNTIME_FEATURE_REVISION
    assert "linux-worker-public-ext-id-label-v1" in RUNTIME_FEATURE_REVISION
    assert "worker-content-bundle-v71-version-sync-v295" in RUNTIME_FEATURE_REVISION
    assert "linux-worker-public-ext-id-tooltip-v1" in RUNTIME_FEATURE_REVISION
    assert 'String(worker?.extension_client_id||"").trim()' in linux_ui
    assert 'const id=String(w.worker_id||"");' in linux_ui
    assert 'data-linux-worker-id="${esc(id)}"' in linux_ui



def test_windows_platform_os_normalization_is_advertised():
    from app.runtime_contract import RUNTIME_FEATURE_REVISION, version_contract_payload
    assert "windows-platform-os-win-normalization-v1" in RUNTIME_FEATURE_REVISION
    payload = version_contract_payload(FastAPI(version=SERVER_RUNTIME_VERSION))
    assert payload["features"]["windows_worker_platform_os_normalization_v1"] is True


def test_v0_22_311_release_contract_preserves_live_video_features():
    assert SERVER_RUNTIME_VERSION == RELEASE_VERSION == "0.22.473"
    assert "web-chat-shared-api-key-v1" in RUNTIME_FEATURE_REVISION
    assert "webchat-live-video-track-v1" in RUNTIME_FEATURE_REVISION
    assert "live-video-frame-budget-v1" in RUNTIME_FEATURE_REVISION
    payload = version_contract_payload(FastAPI(version=SERVER_RUNTIME_VERSION))
    assert payload["features"]["web_chat_live_video_track_v1"] is True
    assert payload["features"]["web_chat_live_video_frame_budget_v1"] is True
    assert payload["features"]["web_chat_live_video_av_sync_v1"] is False


def test_runtime_contract_advertises_web_chat_and_user_admin_features():
    payload = version_contract_payload(FastAPI(version=SERVER_RUNTIME_VERSION))
    assert payload["features"]["worker_available_model_catalog_v1"] is True
    assert payload["features"]["web_chat_guest_sessions_v1"] is True
    assert payload["features"]["web_chat_inline_login_v1"] is True
    assert payload["features"]["admin_user_password_reset_v1"] is True


def test_native_planner_capture_preserves_request_scope_and_exact_code_bytes():
    """Planner JSON must not be reconstructed from a mixed-turn Markdown wrapper."""
    import subprocess
    worker = (ROOT / "chrome_extension" / "content_request_v6.js").read_text(encoding="utf-8")
    assert "const exactPlan = scopedNode ? exactNativePlannerText(active, scopedNode)" in worker
    assert "identity.candidate_count === 1" in worker
    assert "identity.node.contains?.(rendered.node)" in worker
    assert "const plainFallback=scopedNode ?" in worker
    result = subprocess.run(["node", "tests/request_prompt_echo_boundary_v212.mjs"],
                            cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_worker_ui_mutation_lease_is_advertised():
    from app.runtime_contract import RUNTIME_FEATURE_REVISION, SERVER_RUNTIME_VERSION, version_contract_payload
    assert "worker-ui-mutation-lease-v1" in RUNTIME_FEATURE_REVISION
    payload = version_contract_payload(FastAPI(version=SERVER_RUNTIME_VERSION))
    assert payload["features"]["worker_ui_mutation_lease_v1"] is True


def test_worker_resource_diagnostic_stop_export_contract_is_advertised():
    payload = version_contract_payload(FastAPI(version=SERVER_RUNTIME_VERSION))
    assert SERVER_RUNTIME_VERSION == RELEASE_VERSION == "0.22.473"
    assert payload["features"]["worker_resource_diagnostic_v1"] is True
    assert payload["features"]["worker_resource_diagnostic_stop_v1"] is True
    assert "worker-resource-diagnostic-stop-export-v1" in payload["server"]["feature_revision"]
    api = (ROOT / "app" / "worker_resource_diagnostic_api.py").read_text(encoding="utf-8")
    controller = (ROOT / "scripts" / "linux_worker_device_controller.py").read_text(encoding="utf-8")
    helper = (ROOT / "scripts" / "linux_worker_device_controller_helper.sh").read_text(encoding="utf-8")
    ui_patch = (ROOT / "app" / "worker_probe_ui_patch.py").read_text(encoding="utf-8")
    ui = (ROOT / "app" / "admin_worker_tools_v1.js").read_text(encoding="utf-8")
    assert "MIN_CONTROLLER_REVISION = 130" in api
    assert '"device_controller_revision": 130' in controller
    assert "resource-diagnostics-cancel" in helper
    assert '@app.post("/api/admin/worker-tools/resource/jobs/{job_id}/cancel")' in api
    assert 'id="resourceToolToggle"' in ui_patch
    assert 'id="resourceToolStop"' not in ui_patch
    assert 'id="resourceToolExport"' in ui_patch
    assert 'if(resourceActiveJob)return resourceToolStopMonitoring(resourceActiveJob);' in ui
    assert 'return resourceToolStart();' in ui
    assert 'encodeURIComponent(item.job_id)+"/cancel",{method:"POST"}' in ui
    assert 'await resourceToolDownload(resourceLatestCompletedJob);' in ui


def test_responsive_composer_blocks_unverified_terminal_until_live_idle():
    """The missing Stop button alone cannot end a still-busy native request."""
    import subprocess

    script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const request = fs.readFileSync(process.argv[1], "utf8");
const section = (start, end) => {
    const a = request.indexOf(start), b = request.indexOf(end, a + 1);
    assert.ok(a >= 0 && b > a, "request-v6 must own the tested terminal gate");
    return request.slice(a, b);
};
let composerBusy = false, nativeWorking = false, legacyStop = false;
const ctx = {
    stopButton: () => legacyStop,
    __CHAT2API_LOGIN_DETECTOR_V27__: {composerGenerationBusy: () => composerBusy},
    __CHAT2API_GENERATION_LIVENESS_V49__: {
        nativeStatus: () => ({kind: nativeWorking ? "working" : "idle"}),
    },
};
vm.runInNewContext(
    section("  const isGenerating =", "  // Request-scoped editor content") +
    section("  function unverifiedNetworkFailureReady(", "  const shortReplyStabilityPolicy") +
    "\nthis.policy = (active, now) => unverifiedNetworkFailureReady(" +
    "active, now, upstreamStillWorking(), isGenerating());", ctx
);
const now = 90000;
const active = {
    networkStreamSeen: true,
    networkStreamEndedWithoutTerminalAt: now - 40000,
    networkObservedAt: now - 40000,
    networkStreamResponseId: "fixture-stream",
    networkUnverifiedStreamId: "fixture-stream",
};
const ready = () => ctx.policy(active, now);
composerBusy = true;
assert.equal(ready(), false, "busy responsive composer without Stop must keep request alive");
composerBusy = false;
assert.equal(ready(), true, "idle composer preserves the normal quiet-network failure");
nativeWorking = true;
assert.equal(ready(), false, "independent native working evidence still protects the request");
nativeWorking = false;
legacyStop = true;
assert.equal(ready(), false, "legacy Stop still protects the request");
legacyStop = false;
assert.equal(ready(), true, "working state is re-read, not latched");
"""
    result = subprocess.run(
        ["node", "-e", script, str(ROOT / "chrome_extension/content_request_v6.js")],
        cwd=ROOT, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr



def test_request_v6_upstream_403_is_request_scoped_and_never_send_unconfirmed():
    worker = (ROOT / "chrome_extension" / "content_request_v6.js").read_text(encoding="utf-8")
    recovery = (ROOT / "chrome_extension" / "content_network_stream_recovery_v55.js").read_text(encoding="utf-8")
    assert "function requestScopedUpstreamHttpFailure(active)" in worker
    assert 'active.composerFailureCode = "upstream_http_403"' in worker
    assert "active.networkUpstreamResponseStatus = status" in recovery
    assert "active.networkUpstreamResponseId = row.streamId" in recovery
    assert "active.networkUpstreamResponseAt = Date.now()" in recovery

# PR branch sync marker: runtime contract tests retain both main and model-routing assertions.


def test_v0_22_470_native_structured_list_abort_recovery_is_advertised():
    from app.runtime_contract import CHROME_BRIDGE_VERSION, RUNTIME_FEATURE_REVISION

    payload = version_contract_payload(FastAPI(version=SERVER_RUNTIME_VERSION))
    assert SERVER_RUNTIME_VERSION == RELEASE_VERSION == CHROME_BRIDGE_VERSION == CHROME_BRIDGE_BUNDLE_VERSION == "0.22.473"
    assert payload["features"]["native_structured_list_abort_recovery_v1"] is True
    assert "release-v022470-native-structured-list-abort-recovery-v1" in RUNTIME_FEATURE_REVISION
    assert "native-structured-list-abort-recovery-v1" in payload["chrome_bridge"]["build_revision"]
