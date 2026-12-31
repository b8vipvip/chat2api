from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from . import __version__ as PACKAGE_VERSION
from .live_voice_patch import LIVE_PROTOCOL_VERSION


# v0.22.101+: one release version is the single source of truth for the
# deployable Server, Worker bundle and Bridge. Protocol/build revisions remain
# separate feature identifiers, but they no longer own independent release
# numbers.
RELEASE_VERSION = "0.22.515"
SERVER_RUNTIME_VERSION = "0.22.515"
PREVIOUS_SERVER_RUNTIME_VERSION = "0.22.93"
PREVIOUS_PREVIOUS_SERVER_RUNTIME_VERSION = "0.22.92"
PREVIOUS_PREVIOUS_PREVIOUS_SERVER_RUNTIME_VERSION = "0.22.91"
PREVIOUS_PREVIOUS_PREVIOUS_PREVIOUS_SERVER_RUNTIME_VERSION = "0.22.90"
LEGACY_SERVER_RUNTIME_VERSION = "0.22.62"
WORKER_INITIALIZE_BASELINE_SERVER_RUNTIME_VERSION = "0.22.24"
CHROME_BRIDGE_VERSION = "0.22.515"
CHROME_BRIDGE_BUNDLE_VERSION = "0.22.515"
LINUX_WORKER_DEVICE_CONTROLLER_VERSION = "0.3.20"
PRODUCTION_ENTRYPOINT = "app.entry:app"
VERSION_CONTRACT_VERSION = 1
RUNTIME_FEATURE_REVISION = "worker-window-count-includes-active-v153-release-v022321-native-css-color-table-v271-native-partial-image-v270-native-svg-chart-v269-native-math-preview-v268-windows-visual-stale-route-guard-v267-windows-collector-github-rest-403-fallback-v266-windows-independent-user-scripts-diagnosis-v265-windows-native-page-diagnostic-v101-ext-display-v262-native-reply-request-scope-v260-capacity-native-v37-bundle-0819-runtime-logs-v1-playground-lifecycle-v1-playground-chat-v3-spare-freshness-v39-response-capture-v41-request-hygiene-v42-persistent-draft-ownership-v43-generation-liveness-v49-worker-initialize-v43-worker-online-upgrade-v44-worker-master-switch-v61-r62-worker-disable-authority-v62-worker-console-freeze-v22-27-server-update-recreate-guard-v22-28-server-update-poll-timeout-v22-29-github-transport-failover-v22-30-worker-transport-v47-device-identity-v47-response-stream-v49-network-response-v55-parser-v62-same-api-concurrency-v25-tool-isolation-v49-runtime-preflight-v49-fail-closed-native-app-picker-v49-worker-sudoers-guard-v22-33-request-lifecycle-v50-route-quarantine-v50-transient-retry-v50-autoreload-self-heal-v50-server-worker-auto-sync-v1-response-semantic-guard-v1-response-semantic-recovery-v51-helper-model-capability-routing-v2-rate-limit-guard-v52-single-response-owner-v53-generation-backend-health-v54-proxy-health-v55-worker-key-capacity-queue-v57-active-rate-limit-terminal-v56-admin-render-owner-v58-routed-dispatch-terminal-v58-worker-live-occupancy-v61-multimodal-upload-v64-worker-presentation-v64-worker-presentation-v65-console-liveness-v65-worker-presentation-v66-column-registry-v67-multimodal-upload-v68-api-key-console-v68-rich-response-v69-content-runtime-v71-multimodal-main-world-v78-active-request-disable-lease-v79-multimodal-upload-settle-v79-submission-liveness-v79-linux-window-response-lifecycle-v81-unicode-attachment-download-v82-live-worker-window-count-v82-runtime-version-observability-v82-physical-window-truth-v83-multimodal-upload-ready-v84-multimodal-safe-submit-v85-affinity-idle-5m-window-stagger-v85-spare-target-semantics-v85-worker-disabled-window-guard-v86-success-route-preservation-v86-runtime-preflight-fast-path-v86-request-prompt-viewer-repair-v86-window-affinity-v87-healthy-spare-lease-v87-stale-route-cleanup-v87-runtime-preflight-budget-v87-window-manager-fifo-v88-window-lifecycle-observer-v88-success-terminal-monotonic-v88-long-prompt-fast-insert-v88-admin-window-manager-v88-admin-navigation-freeze-v89-physical-window-live-truth-v89-admin-navigation-bounded-v90-file-upload-quota-v91-admin-request-stability-v92-admin-request-single-owner-v94-conversation-quota-failover-v95-file-upload-quota-terminal-recycle-v96-request-history-conversation-v97-server-update-direct-start-v97-diagnostic-runtime-truth-v100-health-promo-safe-dismiss-v101-release-v02266-user-console-v104-user-commerce-v104-pricing-v104-payment-v104-release-v02267-payment-channels-v106-payment-settlement-safety-v107-release-v02268-native-responses-v108-emulated-responses-tools-v109-release-v02269-responses-console-docs-v110-responses-playground-v110-release-v02270-responses-tool-stream-v115-worker-terminal-reuse-v26-release-v02271-responses-tool-stream-v116-request-window-observability-v117-worker-sequential-affinity-v27-release-v02272-responses-tool-stream-v118-worker-strict-api-fifo-v28-v29-release-v02273-capacity-scheduler-v58-single-route-window-authority-v30-window-observer-v90-no-speculative-windows-release-v02274-route-close-terminal-v91-release-v02275-same-host-worker-slots-v1-worker-window-limit-v121-remote-unicode-clipboard-v121-release-v02276-linux-device-worker-console-v122-release-v02277-linux-worker-console-v123-physical-window-observer-v90-release-v02278-linux-device-single-authority-v124-extension-autopair-v1-release-v02279-v124-runtime-activation-fix-release-v02280-linux-installer-public-https-v125-release-v02281-linux-worker-isolated-manager-v126-release-v02282-device-controller-shared-config-v127-release-v02283-device-controller-provision-rw-v128-device-diagnostics-v128-release-v02284-persistent-prewarmed-window-pool-v132-canonical-v135-release-v02285-qnbot-request-id-namespace-v136-route-recovery-v136-release-v02286-chatgpt-login-ready-admission-v137-window-manager-filter-v137-release-v02287-admin-worker-layout-v138-window-identity-v138-worker-limit-popover-v138-release-v02288-network-response-parser-v63-citation-regression-guard-v139-release-v02289-qnbot-orphan-owner-recovery-v140-release-v02290-chatgpt-choice-policy-v143-release-v02292-single-window-lifecycle-authority-v137-standby-cardinality-v144-unified-release-version-v1-release-v02294-model-evidence-v144-final-model-authority-v144-release-v02297-worker-runtime-preflight-repair-v145-routable-standby-v145-release-v02298-runtime-ready-standby-v146-release-v022100-unified-worker-manager-v153-auto-login-recovery-v154-release-v022108-qnbot-server-authority-owner-recovery-v141-release-v022124-short-reply-stability-policy-v1-linux-worker-install-identity-resume-v1-release-v02294-windows-worker-server-origin-migration-v295-websocket-socket-epoch-guard-v295-linux-worker-public-ext-id-v1-linux-worker-public-ext-id-label-v1-worker-content-bundle-v71-version-sync-v295-windows-worker-1006-auto-reconnect-guidance-v1-linux-worker-public-ext-id-tooltip-v1-windows-platform-os-win-normalization-v1-release-v02296-worker-upgrade-drain-v1-release-v02298-web-chat-shared-api-key-v1-worker-model-sync-daily-v1-worker-available-model-catalog-v1-web-chat-guest-sessions-v1-web-chat-inline-login-v1-admin-user-password-reset-v1-free-default-mapping-v1-webchat-live-video-track-v1-live-video-frame-budget-v1-web-chat-voice-context-setup-turn-v1-web-chat-live-video-webrtc-track-v1-video-sender-loss-fallback-v1-audio-video-sync-explicitly-unsupported-v1-native-control-label-budget-v1-native-partial-image-slot-projection-v1-request-aborted-sse-native-id-v291-image-intent-clause-boundary-v1-admin-request-history-no-operation-column-v99-webchat-github-planner-native-snapshot-recovery-v1-webchat-viewport-safe-composer-v1-webchat-github-planner-aborterror-only-v1-webchat-github-planner-argument-allowlist-v1-webchat-github-planner-native-identity-bound-v1-responses-http-exception-preservation-v109-worker-busy-retry-after-v1-worker-page-visibility-focus-lease-v1-worker-page-visibility-preflight-evidence-v1-native-editor-long-prompt-180s-v252-webchat-github-pr-patch-auto-fetch-v1-worker-foreground-capacity-socket-hello-v1-webchat-composer-tools-menu-portal-v1-github-pr-merge-head-sha-guard-v1-webchat-github-mutation-outcome-fence-v1-github-commit-object-readback-v1-mode1-citation-source-popover-interaction-v1-python-package-074-contract-v1-webchat-github-mode2-planner-resume-v1-webchat-github-planner-write-policy-v1-webchat-github-planner-immediate-abort-retry-v1-webchat-github-durable-file-payload-v1-github-binary-asset-write-v1-generated-image-assets-v1-webchat-github-write-chain-stop-v1-webchat-github-oauth-refresh-outcome-fence-v1-webchat-github-pre-submit-confirmation-v1-webchat-github-write-route-idempotency-v1-github-actions-artifact-content-v1-github-write-explicit-target-repo-v1-github-direct-write-mode2-only-v1-worker-draft-ownership-v44-unconfirmed-startup-recovery-v1-web-chat-github-write-result-fence-v1-github-artifact-redaction-line-boundary-v1-mode1-final-answer-persist-observability-v1-web-chat-github-native-planner-split-text-v1-web-chat-github-planner-json-budget-64k-v1-native-dom-utf16-text-count-v1-web-chat-bracketed-transcript-boundary-v1-web-chat-conversation-delta-inflight-coalescing-v1-worker-draft-managed-recovery-v55-uses-v44-owner-v1-web-chat-github-mode1-no-write-negative-guard-v1-web-chat-github-transcript-inline-boundary-v1-web-chat-github-planner-raw-size-budget-v1-bound-tab-managed-classification-v1-worker-ui-mutation-lease-v1-worker-resource-diagnostic-stop-export-v1-release-v022343-web-chat-plugin-auto-use-intent-gate-v1-web-chat-code-card-language-toolbar-v1-responses-model-default-fallback-v1-linux-worker-controller-version-0312-no-redundant-upgrade-v1-server-authorized-default-route-v1-window-close-causality-v1-protected-draft-standby-replenishment-v1-worker-profile-composer-window-lock-v1-worker-free-account-generation-capacity-v1-worker-upgrade-warmup-fifo-v1-worker-generation-queue-deadline-v1-worker-proxy-live-probe-v1-worker-physical-window-generation-capacity-separation-v1-web-chat-busy-worker-fifo-v1-webchat-upstream-http-403-classification-v1-release-v022385-release-v022470-native-structured-list-abort-recovery-v1"
ADMIN_VERSION_ASSET = "/assets/chat2api-runtime-version.js"
ADMIN_EXTENSION_COLUMNS_ASSET = "/assets/chat2api-extension-columns.js"
ADMIN_LINUX_WORKERS_ASSET = "/assets/chat2api-linux-workers.js"
ADMIN_LINUX_PROXY_CATALOG_ASSET = "/assets/chat2api-linux-worker-proxy-catalog.js"


def version_contract_payload(app: FastAPI) -> dict[str, Any]:
    runtime_version = str(getattr(app, "version", "") or SERVER_RUNTIME_VERSION)
    return {
        "object": "chat2api.version",
        "contract_version": VERSION_CONTRACT_VERSION,
        "server": {
            "package_version": PACKAGE_VERSION,
            "runtime_version": runtime_version,
            "expected_runtime_version": SERVER_RUNTIME_VERSION,
            "entrypoint": PRODUCTION_ENTRYPOINT,
            "runtime_aligned": runtime_version == SERVER_RUNTIME_VERSION,
            "feature_revision": RUNTIME_FEATURE_REVISION,
        },
        "chrome_bridge": {
            "version": CHROME_BRIDGE_VERSION,
            "bundle_version": CHROME_BRIDGE_BUNDLE_VERSION,
            "build_revision": "native-css-color-table-v271-native-partial-image-v270-native-svg-chart-v269-native-math-preview-v268-windows-visual-stale-route-guard-v267-capacity-native-v37-response-capture-v41-request-hygiene-v42-generation-liveness-v49-network-response-v55-parser-v62-tool-isolation-v48-runtime-preflight-v71-native-tool-stream-v63-multimodal-main-world-v78-multimodal-safe-submit-v85-worker-disabled-window-guard-v86-ui-hygiene-v101-responses-tool-stream-v118-capacity-scheduler-v58-single-route-window-authority-v30-window-observer-v90-route-close-terminal-v91-routed-window-limit-v121-release-v0832-physical-startup-window-observer-v90-release-v0833-linux-device-authority-v124-extension-autopair-v1-release-v0834-worker-isolated-ops-v126-release-v0835-persistent-prewarmed-window-pool-v132-canonical-v135-release-v0836-qnbot-route-recovery-v136-request-id-namespace-v136-release-v0837-network-response-parser-v63-citation-regression-guard-v139-release-v0838-qnbot-orphan-owner-recovery-v140-release-v0839-chatgpt-choice-policy-v143-release-v0841-single-window-lifecycle-authority-v137-release-v0842-model-evidence-v144-release-v0843-worker-runtime-preflight-repair-v145-routable-standby-v145-release-v0844-runtime-ready-standby-v146-release-v0846-request-terminal-network-evidence-v57-registry-transport-health-v149-windows-worker-popup-v1-release-v0847-qnbot-server-authority-owner-recovery-v141-release-v0848-web-chat-live-video-track-v1-native-control-budget-v1-native-partial-image-slots-v1-webchat-github-planner-native-snapshot-recovery-v1-webchat-viewport-safe-composer-v1-webchat-github-planner-aborterror-only-v1-webchat-github-planner-argument-allowlist-v1-webchat-github-planner-native-identity-bound-v1-responses-http-exception-preservation-v109-worker-busy-retry-after-v1-worker-page-visibility-focus-lease-v1-worker-page-visibility-preflight-evidence-v1-native-editor-long-prompt-180s-v252-webchat-github-pr-patch-auto-fetch-v1-worker-foreground-capacity-socket-hello-v1-web-chat-plugin-auto-use-intent-gate-v1-web-chat-code-card-language-toolbar-v1-worker-free-account-generation-capacity-v1-worker-upgrade-warmup-fifo-v1-worker-generation-queue-deadline-v1-worker-proxy-live-probe-v1-native-structured-list-abort-recovery-v1",
            "capacity_control_version": 36,
            "capacity_reporter_version": 37,
            "worker_master_switch_version": 61,
            "worker_master_switch_revision": 62,
            "network_response_recovery_version": 55,
            "network_response_parser_revision": 63,
            "multimodal_revision": 85,
            "route_window_authority_revision": 30,
            "window_observer_revision": 90,
            "persistent_window_pool_revision": 132,
            "persistent_window_pool_contract_revision": 135,
            "persistent_window_pool_runtime_ready_revision": 146,
            "route_close_terminal_revision": 91,
            "route_recovery_revision": 141,
        },
        "features": {
            "runtime_logs": True,
            "runtime_log_export": True,
            "native_capacity_control": True,
            "worker_extension_runtime_diagnostics": True,
            "worker_ui_mutation_lease_v1": True,
            "worker_upgrade_drain_v1": True,
            "worker_upgrade_warmup_fifo_v1": True,
            "worker_free_account_generation_capacity_v1": True,
            "worker_generation_queue_deadline_v1": True,
            "worker_proxy_live_probe_v1": True,
            "worker_physical_window_generation_capacity_separation_v1": True,
            "bridge_service_worker_cache_bust": True,
            "persistent_playground_runs": True,
            "playground_chat_window": True,
            "playground_chat_records": True,
            "playground_chat_running_records": True,
            "model_capability_routing_guard": True,
            "model_capability_routing_v2": True,
            "worker_model_sync_daily_v1": True,
            "worker_available_model_catalog_v1": True,
            "web_chat_guest_sessions_v1": True,
            "web_chat_github_planner_native_snapshot_recovery_v1": True,
            "web_chat_github_planner_aborterror_only_v1": True,
            "web_chat_github_planner_argument_allowlist_v1": True,
            "web_chat_github_planner_native_identity_bound_v1": True,
            "web_chat_plugin_auto_use_intent_gate_v1": True,
            "web_chat_code_card_language_toolbar_v1": True,
            "responses_model_default_fallback_v1": True,
            "web_chat_github_planner_auto_resume_v1": True,
            "web_chat_github_planner_retry_after_abort_v1": True,
            "web_chat_github_planner_terminal_request_rotation_v1": True,
            "web_chat_github_planner_completed_result_reuse_v1": True,
            "web_chat_github_planner_native_split_text_recovery_v1": True,
            "web_chat_github_planner_roleless_fallback_64k_v1": True,
            "web_chat_github_planner_json_whitespace_preserved_v1": True,
            "web_chat_github_planner_json_budget_64k_v1": True,
            "web_chat_github_planner_oversize_fail_closed_v1": True,
            "web_chat_conversation_delta_debounce_safe_v1": True,
            "web_chat_github_mode1_truthful_no_write_delivery_v1": True,
            "web_chat_native_dom_utf16_text_count_v1": True,
            "web_chat_conversation_delta_inflight_coalescing_v1": True,
            "web_chat_bracketed_transcript_boundary_v1": True,
            "web_chat_github_partial_write_evidence_only_v1": True,
            "web_chat_github_mode1_transcript_echo_recovery_v1": True,
            "web_chat_github_named_branch_authorization_v1": True,
            "web_chat_viewport_safe_composer_v1": True,
            "web_chat_composer_tools_menu_portal_v1": True,
            "web_chat_inline_login_v1": True,
            "admin_user_password_reset_v1": True,
            "free_default_model_mapping_v1": True,
            "web_chat_voice_context_setup_turn_v1": True,
            "web_chat_voice_system_instructions_v1": False,
            "web_chat_live_video_track_v1": True,
            "web_chat_live_video_frame_budget_v1": True,
            "web_chat_live_video_av_sync_v1": False,
            "native_interactive_control_label_budget_v1": True,
            "native_partial_image_slot_projection_v1": True,
            "chatgpt_login_ready_admission_v137": True,
            "window_manager_login_ready_filter_v137": True,
            "admin_worker_manager_layout_v138": True,
            "window_identity_v138": True,
            "worker_limit_popover_v138": True,
            "chatgpt_choice_policy_v143": True,
            "model_evidence_v144": True,
            "final_model_authority_v144": True,
            "worker_redesigned_chatgpt_model_evidence_v144": True,
            "worker_runtime_preflight_repair_v145": True,
            "routable_standby_semantics_v145": True,
            "persistent_window_runtime_preflight_v146": True,
            "runtime_ready_standby_semantics_v146": True,
            "network_terminal_evidence_v57": True,
            "registry_transport_health_v149": True,
            "windows_worker_manual_pairing_fresh_identity": True,
            "windows_worker_popup_simplified": True,
            "model_evidence_v144": True,
            "final_model_authority_v144": True,
            "worker_redesigned_chatgpt_model_evidence_v144": True,
            "chatgpt_rate_limit_circuit_breaker": True,
            "worker_window_reopen_loop_guard": True,
            "active_rate_limit_terminal_error": True,
            "routed_dispatch_terminal_error": True,
            "unexpected_route_close_terminal_v91": True,
            "admin_single_render_owner": True,
            "worker_key_capacity_fifo_queue": False,
            "capacity_scheduler_v58": True,
            "server_side_same_api_fifo_v58": False,
            "worker_window_concurrency_controls": True,
            "worker_per_extension_window_limit_v121": True,
            "persistent_worker_window_pool_v132": True,
            "persistent_worker_window_pool_canonical_v135": True,
            "qnbot_stale_route_recovery_v136": True,
            "qnbot_orphan_owner_recovery_v140": True,
            "qnbot_server_authority_owner_recovery_v141": True,
            "request_id_namespace_v136": True,
            "api_key_concurrency_controls": False,
            "api_key_token_quota": True,
            "worker_terminal_reuse_v26": True,
            "worker_sequential_affinity_v27": False,
            "worker_single_route_v28": False,
            "worker_strict_api_fifo_v29": False,
            "worker_single_route_authority_v30": True,
            "browser_side_same_api_queue": False,
            "speculative_worker_windows": False,
            "window_observer_v90": True,
            "window_observer_terminal_clear_v90": True,
            "running_request_history": True,
            "playground_cancellation": True,
            "generation_activity_watchdog": True,
            "fresh_spare_rotation": False,
            "terminal_request_recovery": False,
            "failed_route_recycle": False,
            "failed_route_quarantine": False,
            "rendered_response_capture_recovery": True,
            "response_stream_recovery": True,
            "network_response_recovery": True,
            "aborted_sse_native_identity_recovery_v291": True,
            "native_structured_list_abort_recovery_v1": True,
            "image_intent_clause_boundary_v1": True,
            "request_history_no_operation_column_v99": True,
            "network_response_parser_v62": True,
            "network_response_parser_v63": True,
            "native_tool_stream_v63": True,
            "responses_api_v108": True,
            "responses_native_web_search_v108": True,
            "responses_emulated_tools_v109": True,
            "responses_http_exception_preservation_v109": True,
            "responses_worker_busy_retry_after_v1": True,
            "worker_page_visibility_focus_lease_v1": True,
            "worker_page_visibility_preflight_evidence_v1": True,
            "native_editor_long_prompt_180s_v252": True,
            "web_chat_github_pr_patch_auto_fetch_v1": True,
            "responses_function_call_output_v109": True,
            "responses_owner_isolation_v109": True,
            "responses_console_docs_v110": True,
            "responses_playground_v110": True,
            "responses_tool_stream_v115": True,
            "responses_tool_stream_v116": True,
            "responses_tool_stream_v118": True,
            "responses_tool_continuation_v141": True,
            "responses_terminal_integrity_v142": True,
            "single_response_observer": True,
            "assistant_response_semantic_guard": True,
            "assistant_response_semantic_recovery": True,
            "browser_page_progress_probe": True,
            "same_api_parallel_requests": True,
            "request_controller_lifecycle_guard": True,
            "chatgpt_transient_retry": True,
            "worker_runtime_preflight": True,
            "worker_ui_hygiene_health_modal_v101": True,
            "external_account_tool_isolation": True,
            "external_account_tool_isolation_fail_closed_v49": True,
            "managed_request_draft_recovery": True,
            "persistent_request_draft_ownership": True,
            "visible_generation_liveness": True,
            "linux_worker_initialize": True,
            "linux_worker_bridge_runtime_recovery": True,
            "linux_worker_autoreload_self_heal": True,
            "linux_worker_online_upgrade": True,
            "linux_worker_upgrade_live_progress": True,
            "linux_worker_sudoers_guard": True,
            "linux_worker_routing_toggle": True,
            "linux_worker_master_switch": True,
            "linux_worker_disable_authority": True,
            "linux_worker_same_host_slots_v1": False,
            "linux_worker_remote_unicode_clipboard_v121": True,
            "linux_worker_device_console_v122": False,
            "linux_worker_console_v123": False,
            "linux_worker_device_authority_v124": True,
            "linux_worker_extension_autopair_v124": True,
            "linux_worker_public_https_origin_v125": True,
            "windows_worker_platform_os_normalization_v1": True,
            "linux_worker_isolated_management_v126": False,
            "linux_worker_slot_isolated_ops_v126": False,
            "linux_worker_device_controller_agent_v127": True,
            "linux_worker_shared_device_pairing_v127": False,
            "worker_scoped_authorization": True,
            "linux_worker_shared_device_proxy_v127": True,
            "request_device_identity_sibling_v142": True,
            "linux_worker_profile_only_isolation_v127": True,
            "linux_worker_device_controller_provision_rw_v128": True,
            "linux_worker_device_diagnostics_v128": True,
            "worker_resource_diagnostic_v1": True,
            "worker_resource_diagnostic_stop_v1": True,
            "physical_startup_window_observer_v90": True,
            "worker_live_occupancy": True,
            "worker_foreground_capacity_socket_hello_v1": True,
            "worker_live_window_count_v82": True,
            "worker_physical_window_truth_v83": True,
            "worker_physical_window_live_truth_v89": False,
            "worker_device_name_column": True,
            "worker_pairing_rename": True,
            "worker_presentation_console_liveness_v65": True,
            "worker_presentation_console_liveness_v66": True,
            "worker_column_registry_v67": True,
            "multimodal_upload_confirmation_v64": True,
            "multimodal_upload_v68": True,
            "multimodal_main_world_v78": True,
            "active_request_disable_lease_v79": True,
            "multimodal_upload_settle_v79": True,
            "multimodal_upload_ready_v84": True,
            "multimodal_safe_submit_v85": True,
            "conversation_affinity_idle_5m_v85": True,
            "conversation_quota_failover_v95": True,
            "file_upload_quota_terminal_recycle_v96": False,
            "managed_window_open_stagger_v85": True,
            "worker_profile_composer_window_lock_v1": True,
            "reserve_spare_target_semantics_v85": False,
            "worker_disabled_window_guard_v86": True,
            "successful_route_preservation_v86": True,
            "runtime_preflight_fast_path_v86": True,
            "request_prompt_viewer_repair_v86": True,
            "window_affinity_v87": False,
            "healthy_spare_lease_refresh_v87": False,
            "stale_route_window_cleanup_v87": False,
            "runtime_preflight_budget_v87": True,
            "request_prompt_button_v87": True,
            "worker_window_fifo_manager_v88": False,
            "worker_window_lifecycle_observer_v88": False,
            "successful_terminal_monotonic_v88": False,
            "long_prompt_fast_insert_v88": True,
            "admin_window_manager_v88": True,
            "admin_navigation_freeze_v89": True,
            "admin_navigation_bounded_v90": True,
            "admin_request_stability_v92": True,
            "admin_request_single_owner_v94": True,
            "request_history_conversation_viewer_v97": True,
            "admin_window_live_truth_v89": False,
            "request_id_window_correlation_v88": True,
            "request_window_observability_v117": False,
            "submission_liveness_v79": True,
            "runtime_version_observability_v80": True,
            "runtime_version_observability_v82": True,
            "unicode_attachment_download_v82": True,
            "api_key_console_v68": True,
            "rich_response_v69": True,
            "request_response_epoch_v69": True,
            "short_reply_stability_policy_v1": True,
            "worker_content_runtime_epoch_v71": True,
            "linux_worker_console_freeze_guard": True,
            "linux_worker_generation_backend_health": True,
            "linux_worker_proxy_health_facets": True,
            "server_update_recreate_guard": True,
            "server_update_poll_timeout_guard": True,
            "github_transport_failover": True,
            "server_update_worker_auto_sync": True,
            "server_update_direct_start_v97": True,
            "user_console_v104": True,
            "user_account_api_key_isolation_v104": True,
            "user_pricing_billing_v104": True,
            "user_payment_zpay_v104": True,
            "user_payment_channels_v106": True,
            "user_payment_paypal_v106": True,
            "user_payment_usdt_trc20_v106": True,
            "user_payment_settlement_safety_v107": True,
        },
        "protocols": {"realtime_voice": LIVE_PROTOCOL_VERSION},
    }


async def _response_bytes(response: Response) -> bytes:
    body = getattr(response, "body", None)
    if body is not None:
        return bytes(body)
    chunks: list[bytes] = []
    iterator = getattr(response, "body_iterator", None)
    if iterator is not None:
        async for chunk in iterator:
            chunks.append(chunk.encode() if isinstance(chunk, str) else bytes(chunk))
    return b"".join(chunks)


def _admin_version_script() -> str:
    version = json.dumps(SERVER_RUNTIME_VERSION)
    return f'''(() => {{
  const VERSION = {version};
  const LABEL = `v${{VERSION}}`;
  const BRAND = `Server Console · ${{LABEL}}`;
  const VERSION_ONLY = /^v\\d+\\.\\d+\\.\\d+(?:[-+][0-9A-Za-z.-]+)?$/;

  function patchBrand() {{
    const node = document.querySelector(".brand small");
    if (node && node.textContent !== BRAND) node.textContent = BRAND;
  }}

  function patchStatusVersion() {{
    const node = document.getElementById("status");
    if (!node) return;
    const value = String(node.textContent || "").trim();
    if (VERSION_ONLY.test(value) && value !== LABEL) node.textContent = LABEL;
  }}

  function patchVersion() {{
    document.documentElement.dataset.chat2apiRuntimeVersion = VERSION;
    patchBrand();
    patchStatusVersion();
  }}

  const baseShow = typeof globalThis.show === "function" ? globalThis.show : null;
  if (baseShow && !baseShow.__chat2apiRuntimeVersionOwner) {{
    const wrappedShow = async (...args) => {{
      const result = await baseShow(...args);
      patchVersion();
      return result;
    }};
    wrappedShow.__chat2apiRuntimeVersionOwner = true;
    globalThis.show = wrappedShow;
  }}

  const observeVersionNode = node => {{
    if (!node || typeof MutationObserver !== "function") return;
    new MutationObserver(() => patchVersion()).observe(node, {{ childList: true, characterData: true, subtree: true }});
  }}

  patchVersion();
  observeVersionNode(document.querySelector(".brand small"));
  observeVersionNode(document.getElementById("status"));
  setTimeout(patchVersion, 150);
  setTimeout(patchVersion, 650);
}})();\
'''


def install_runtime_contract(app: FastAPI) -> FastAPI:
    if getattr(app.state, "runtime_contract_installed", False):
        return app
    app.version = SERVER_RUNTIME_VERSION
    app.state.runtime_contract_installed = True

    @app.get("/version", tags=["system"])
    async def version_contract() -> dict[str, Any]:
        return version_contract_payload(app)

    @app.get(ADMIN_VERSION_ASSET, include_in_schema=False)
    async def admin_runtime_version_js() -> Response:
        return Response(_admin_version_script(), media_type="application/javascript", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

    @app.get(ADMIN_EXTENSION_COLUMNS_ASSET, include_in_schema=False)
    async def admin_extension_columns_js() -> Response:
        path = Path(__file__).with_name("admin_extension_columns.js")
        return Response(path.read_text(encoding="utf-8"), media_type="application/javascript", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

    @app.get(ADMIN_LINUX_WORKERS_ASSET, include_in_schema=False)
    async def admin_linux_workers_js() -> Response:
        return Response(Path(__file__).with_name("admin_linux_workers.js").read_text(encoding="utf-8"), media_type="application/javascript", headers={"Cache-Control": "no-store"})

    @app.get(ADMIN_LINUX_PROXY_CATALOG_ASSET, include_in_schema=False)
    async def admin_linux_worker_proxy_catalog_js() -> Response:
        return Response(Path(__file__).with_name("admin_linux_worker_proxy_catalog.js").read_text(encoding="utf-8"), media_type="application/javascript", headers={"Cache-Control": "no-store"})

    @app.middleware("http")
    async def runtime_contract_response(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        content_type = response.headers.get("content-type", "")
        if path in {"/admin", "/developers"} and "text/html" in content_type:
            raw = await _response_bytes(response)
            text = raw.decode("utf-8", errors="replace")
            version_marker = f'<script src="{ADMIN_VERSION_ASSET}"></script>'
            if version_marker not in text:
                text = text.replace("</body>", version_marker + "</body>")
            if path == "/admin":
                for asset in (ADMIN_LINUX_WORKERS_ASSET, ADMIN_LINUX_PROXY_CATALOG_ASSET, ADMIN_EXTENSION_COLUMNS_ASSET):
                    source = asset + (f"?v={CHROME_BRIDGE_BUNDLE_VERSION}" if asset == ADMIN_EXTENSION_COLUMNS_ASSET else "")
                    marker = f'<script src="{source}"></script>'
                    if marker not in text:
                        text = text.replace("</body>", marker + "</body>")
            headers = {key: value for key, value in response.headers.items() if key.lower() not in {"content-length", "content-type"}}
            headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            return Response(text, status_code=response.status_code, media_type="text/html", headers=headers)

        # Historical health/root patches still return legacy APP_VERSION
        # fields. Apply the same authoritative release version at successful
        # public system endpoints without changing their health/status data.
        public_system_version = (
            path in {"/", "/healthz"} and 200 <= response.status_code < 300
        )
        if (path.startswith("/api/admin/") or public_system_version) and "application/json" in content_type:
            raw = await _response_bytes(response)
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                return Response(raw, status_code=response.status_code, media_type="application/json")
            if isinstance(payload, dict):
                if path == "/api/admin/overview" or "version" in payload:
                    payload["version"] = SERVER_RUNTIME_VERSION
                if "server_version" in payload or path.endswith("/log"):
                    payload["server_version"] = SERVER_RUNTIME_VERSION
            headers = {key: value for key, value in response.headers.items() if key.lower() not in {"content-length", "content-type"}}
            headers["Cache-Control"] = "no-store"
            return JSONResponse(payload, status_code=response.status_code, headers=headers)
        return response

    return app