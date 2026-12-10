from .config import get_settings
from .runtime_single_process_guard import (
    SingleProcessRuntimeGuard,
    install_single_process_runtime_guard,
)

# Acquire ownership BEFORE importing app.main: its module-level create_app()
# constructs persistent stores. A second process must fail before any store
# constructor can read or mutate the shared data directory.
_runtime_guard = SingleProcessRuntimeGuard(get_settings().data_dir)
_runtime_guard.acquire()
try:
    from .main import app
except BaseException:
    _runtime_guard.release()
    raise

# Reuse the pre-acquired lock for the full ASGI lifespan; acquire() is
# idempotent on this guard and release happens after the existing lifespan.
install_single_process_runtime_guard(app, guard=_runtime_guard)
from .control_plane_integration_v1 import (
    install_control_plane_authority_v1,
    install_control_plane_features_v1,
)
from .web_chat_integration_v1 import install_web_chat_features_v1
from .dot_v1 import install_dot_v1
from .dot_admin_v1 import install_dot_admin_v1
from .quota_reservation_runtime_v1 import install_quota_reservation_runtime_v1
from .voice_patch import install_voice_patch
from .live_voice_patch import install_live_voice_patch
from .v7_patch import install_v7_patch
from .v8_patch import install_v8_patch
from .v9_patch import install_v9_patch
from .v10_patch import install_v10_patch
from .v11_patch import install_v11_patch
from .v12_patch import install_v12_patch
from .v13_patch import install_v13_patch
from .v14_patch import install_v14_patch
from .v15_patch import install_v15_patch
from .v16_patch import install_v16_patch
from .v17_patch import install_v17_patch
from .v17_crypto_patch import install_v17_crypto_patch
from .v17_route_migration_patch import install_v17_route_migration_patch
from .v17_finalize_patch import install_v17_finalize_patch
from .v17_1_patch import install_v17_1_patch
from .v18_patch import install_v18_patch
from .v19_patch import install_v19_patch
from .v20_patch import install_v20_patch
from .v20_1_patch import install_v20_1_patch
from .v20_2_patch import install_v20_2_patch
from .v20_3_patch import install_v20_3_patch
from .v21_patch import install_v21_patch
from .v21_routing_patch import install_v21_routing_patch
from .v21_1_patch import install_v21_1_patch
from .v21_2_patch import install_v21_2_patch
from .v21_3_patch import install_v21_3_patch
from .v21_4_model_contract_patch import install_v21_4_model_contract_patch
from .v21_5_patch import install_v21_5_patch
from .v21_6_patch import install_v21_6_patch
from .v21_13_patch import install_v21_13_patch
from .linux_worker_patch import install_linux_worker_patch
from .linux_worker_login_freshness_patch import install_linux_worker_login_freshness_patch
from .linux_worker_install_patch import install_linux_worker_install_patch
from .linux_worker_xray_patch import install_linux_worker_xray_patch
from .linux_worker_bridge_binding import install_linux_worker_bridge_binding_patch
from .linux_worker_ui_state_patch import install_linux_worker_ui_state_patch
from .linux_worker_proxy_catalog_patch import install_linux_worker_proxy_catalog_patch
from .linux_worker_pairing_patch import install_linux_worker_pairing_patch
from .linux_worker_proxy_name_patch import install_linux_worker_proxy_name_patch
from .linux_worker_table_stability_patch import install_linux_worker_table_stability_patch
from .linux_worker_install_ux_patch import install_linux_worker_install_ux_patch
from .linux_worker_repair_command_patch import install_linux_worker_repair_command_patch
from .linux_worker_diagnostics_patch import install_linux_worker_diagnostics_patch
from .linux_worker_initialize_patch import install_linux_worker_initialize_patch
from .linux_worker_upgrade_patch import install_linux_worker_upgrade_patch
from .worker_upgrade_drain_patch import install_worker_upgrade_drain_patch
from .linux_worker_enable_patch import install_linux_worker_enable_patch
from .linux_worker_console_polling_patch import install_linux_worker_console_polling_patch
from .stream_keepalive_patch import install_stream_keepalive_patch
from .request_stall_patch import install_request_stall_patch
from .request_recovery_patch import install_request_recovery_patch
from .worker_transport_recovery_patch import install_worker_transport_recovery_patch
from .request_device_identity_patch import install_request_device_identity_patch
from .window_manager_v88_patch import install_window_manager_v88_patch
from .playground_lifecycle_patch import install_playground_lifecycle_patch
from .playground_multimodal_defaults_patch import install_playground_multimodal_defaults_patch
from .playground_random_prompt_patch import install_playground_random_prompt_patch
from .playground_chat_patch import install_playground_chat_patch
from .runtime_contract import install_runtime_contract
from .runtime_logs_patch import install_runtime_logs_patch
from .extension_capacity_control_patch import install_extension_capacity_control_patch
from .mini_multimodal_quota_patch import install_mini_multimodal_quota_patch
from .model_capability_routing_patch import install_model_capability_routing_patch
from .account_generation_admission_patch import install_account_generation_admission_patch
from .generation_backend_routing_patch import install_generation_backend_routing_patch
from .server_update_patch import install_server_update_patch
from .server_worker_sync_lifespan_patch import install_server_worker_sync_patch
from .worker_disable_authority_patch import install_worker_disable_authority_patch
from .worker_presentation_v64_patch import install_worker_presentation_v64_patch
from .api_key_console_v68_patch import install_api_key_console_v68_patch
from .rich_response_docs_patch import install_rich_response_docs_patch
from .prompt_config_v72_patch import install_prompt_config_v72_patch
from .attachment_download_v82_patch import install_attachment_download_v82_patch
from .request_history_v94_patch import install_request_history_v94_patch
from .request_window_observability_v117_patch import install_request_window_observability_v117_patch
from .user_console_v104_patch import install_user_console_v104_patch
from .user_console_privacy_v105_patch import install_user_console_privacy_v105_patch
from .payment_channels_v106_patch import install_payment_channels_v106_patch
from .payment_channels_v107_safety_patch import install_payment_channels_v107_safety_patch
from .responses_v108_patch import install_responses_v108_patch
from .responses_model_routing_v108_patch import install_responses_model_routing_v108_patch
from .responses_console_v110_patch import install_responses_console_v110_patch
from .request_id_namespace_v136_patch import install_request_id_namespace_v136_patch
from .worker_limits_clipboard_v121_patch import install_worker_limits_clipboard_v121_patch
from .model_observability_v144_patch import install_model_observability_v144_patch
from .worker_auto_login_v153_patch import install_worker_auto_login_v153_patch
from .worker_model_library_v145_patch import install_worker_model_library_v145_patch
from .worker_text_model_management_v146_patch import install_worker_text_model_management_v146_patch
from .worker_model_tasks_v147_patch import install_manual_worker_text_model_tasks_v147_patch
from .worker_probe_ui_patch import install_worker_probe_ui_v1
from .native_page_diagnostic_api import install_native_page_diagnostics
from .worker_resource_diagnostic_api import install_worker_resource_diagnostics

install_voice_patch(app)
install_live_voice_patch(app)
install_v7_patch(app)
install_v8_patch(app)
install_v9_patch(app)
install_v10_patch(app)
install_v11_patch(app)
install_v12_patch(app)
install_v13_patch(app)
install_v14_patch(app)
install_v15_patch(app)
install_v16_patch(app)
# C-01 must establish the RBAC policy store before v17 installs the shared
# administrator-session and route-authorization boundary.
install_control_plane_authority_v1(app)
install_v17_patch(app)
install_v17_crypto_patch(app)
install_v17_route_migration_patch(app)
install_v17_finalize_patch(app)
install_v17_1_patch(app)
install_v18_patch(app)
install_v19_patch(app)
install_v20_patch(app)
install_v20_1_patch(app)
install_v20_2_patch(app)
install_v20_3_patch(app)
install_v21_patch(app)
install_v21_routing_patch(app)
install_v21_1_patch(app)
install_v21_2_patch(app)
install_v21_3_patch(app)
install_v21_4_model_contract_patch(app)
install_v21_5_patch(app)
install_v21_6_patch(app)
install_v21_13_patch(app)
install_linux_worker_patch(app)
install_linux_worker_login_freshness_patch(app)
install_linux_worker_install_patch(app)
install_linux_worker_xray_patch(app)
install_linux_worker_bridge_binding_patch(app)
install_linux_worker_ui_state_patch(app)
install_linux_worker_proxy_catalog_patch(app)
install_request_stall_patch(app)
install_request_recovery_patch(app)
# Preserve active browser requests through brief Worker WebSocket reconnects.
# This sits after request-stall/recovery so the synthetic disconnect filter owns
# the final terminal decision while existing timeout/watchdog limits stay intact.
install_worker_transport_recovery_patch(app)
install_playground_lifecycle_patch(app)
# The console promises that an empty attachment chooser generates a default
# sample. Make vision/file tests dispatch real multimodal requests instead of
# being silently skipped when the administrator leaves the chooser empty.
install_playground_multimodal_defaults_patch(app)
# Every dispatched Playground case gets a fresh prompt variant and opaque marker.
# Install after multimodal defaults so generated vision/file samples flow through
# the same randomized chat boundary as administrator-supplied attachments.
install_playground_random_prompt_patch(app)
# Manual Playground chat is deliberately separate from the randomized automatic
# test layer: administrator-authored messages must reach /v1/chat/completions
# verbatim while still exercising the same production routing boundary.
install_playground_chat_patch(app)

# Install the runtime contract after the historical patch stack so /version
# describes the production app rather than the legacy base layer in app.main.
install_runtime_contract(app)

# Capture server runtime logs before the final control-plane patches are installed
# so their diagnostics and exception traces are available from the admin console.
install_runtime_logs_patch(app)

# Live extension capacity controls add admin/Bridge control endpoints without
# owning the runtime version. They are installed after the runtime contract so
# the version surface remains stable while the control plane can evolve.
install_extension_capacity_control_patch(app)

# Keep gpt-5.5-mini vision/file routing enabled for Free accounts until the
# browser reports an actual ChatGPT quota reset time. This is installed after
# the historical routing stack so it decorates the final resolver/catalog.
install_mini_multimodal_quota_patch(app)

# These final Worker patches do not own the runtime version. They are installed
# last so the presentation assets can refine the legacy Worker console without
# changing the established Worker/Bridge transport contracts.
install_linux_worker_pairing_patch(app)
install_linux_worker_proxy_name_patch(app)
install_linux_worker_table_stability_patch(app)
install_linux_worker_install_ux_patch(app)
install_linux_worker_repair_command_patch(app)
install_linux_worker_diagnostics_patch(app)
# Initialization is deliberately installed after diagnostics: its bootstrap
# transformation extends the final helper/sudo rules and its admin button can
# use the stable diagnostics-tagged Worker rows.
install_linux_worker_initialize_patch(app)
# Online upgrade is installed last in the bounded remote-command Worker stack so
# it can extend the fully-patched bootstrap, including the v43 initialization
# helper and sudo rule.
install_linux_worker_upgrade_patch(app)
install_worker_upgrade_drain_patch(app)
# The reversible routing toggle is presentation/routing-only and is deliberately
# installed after pairing. Pairing may keep the physical extension transport
# healthy, while this final boundary decides whether it is eligible for requests.
install_linux_worker_enable_patch(app)
# Route text requests only to Workers that can actually serve the requested
# model. Install after the Worker routing toggle and mini quota policy so the
# final resolver preserves those constraints while rejecting Free->paid family
# mismatches before browser dispatch.
install_model_capability_routing_patch(app)
# Browser-route capacity is not the same as account-wide generation capacity.
# Keep warm tabs available, but serialize confirmed ChatGPT Free generations and
# queue additional API calls at the broker instead of dispatching them in parallel.
install_account_generation_admission_patch(app)
# A healthy ChatGPT landing page does not prove that the generation transports
# are healthy. Install this after model routing and Free-account queueing so both
# idle selection and the busy Free fallback respect fresh Linux Worker backend
# probe failures before dispatching a request.
install_generation_backend_routing_patch(app)
# The Worker console polling guard is the final Worker presentation boundary.
# It serializes list refreshes, suppresses unchanged tbody rewrites, and lets the
# stable renderer consume the base page's shared snapshot instead of polling twice.
install_linux_worker_console_polling_patch(app)
# Request history resolves ext_* transport identities to the administrator's
# human device-code name. Its browser asset is terminology-only; it no longer
# owns or repairs request-history table structure.
install_request_device_identity_patch(app)
# Window Management owns only its own view/polling/capture lifecycle. It does not
# observe or decorate the request-history table.
install_window_manager_v88_patch(app)

# Docker deployments cannot safely update their own host by exposing the Docker
# socket to the web container. The server update patch writes a bounded request
# into the persisted data volume; a one-time host systemd.path helper executes
# the fixed transactional updater outside the container.
install_server_update_patch(app)
# After the host updater has finished its health check, reconcile every Linux
# Worker with the newly deployed server. Worker-impacting GitHub diffs force a
# refresh even when the semantic bundle version did not change; server-only
# updates leave already-current Workers untouched. Offline Workers stay pending
# and continue automatically when they reconnect. The lifespan compatibility
# adapter keeps this safe on Starlette 1.x where app.add_event_handler is gone.
install_server_worker_sync_patch(app)

# Final authority boundary: no pairing/token/background sync path may revive a
# Worker after an administrator disables it from either Worker management view.
install_worker_disable_authority_patch(app)
# Final presentation layer: resolve the pairing-code name onto Worker rows, expose
# live occupancy as its own configurable column, and allow pairing-code renames.
# It intentionally wraps the already-authoritative summaries without changing
# routing/connection state.
install_worker_presentation_v64_patch(app)
# API Key presentation/editing is a separate bounded final console layer. It adds
# Chinese permission labels plus name/scope editing without introducing a poll or
# MutationObserver over the admin page.
install_api_key_console_v68_patch(app)
# Console developer documentation is the final presentation-only layer. It
# explains how the v69 rich ChatGPT Markdown response travels through the normal
# OpenAI-compatible response fields without changing request routing or runtime.
install_rich_response_docs_patch(app)

# v82 is the final file-transfer boundary before prompt decoration. It replaces
# the historical extension download route so Unicode filenames cannot crash
# Starlette header encoding while leaving prompt construction untouched.
install_attachment_download_v82_patch(app)
# Prompt configuration owns prompt construction, auditing, and its own UI only.
# Its browser assets no longer wrap loadRequests or mutate #rqBody.
install_prompt_config_v72_patch(app)
# Final admin request-history normalization happens once on the server after all
# historical HTML patches. The browser receives one canonical loadRequests owner;
# feature modules may provide actions (for example the prompt modal) but never
# own request-table structure or rendering.
install_request_history_v94_patch(app)
# Window identity is a separate additive projection over the canonical request
# renderer. Install it only after v94 owns the final table and row contract.
install_request_window_observability_v117_patch(app)
# User commerce is deliberately request-history-passive. Install its isolated
# routes and administrator pricing/payment surfaces, then add provider-separated
# payment channels and enforce the user-facing privacy boundary before reasserting
# the legacy final-owner sentinel.
install_user_console_v104_patch(app)
install_payment_channels_v106_patch(app)
install_payment_channels_v107_safety_patch(app)
install_user_console_privacy_v105_patch(app)
# Responses v108 inherits the same paid/free model routing context as legacy Chat
# Completions, then owns the new Responses route and native WebSocket tool/final
# lifecycle without changing /v1/chat/completions behavior.
install_responses_model_routing_v108_patch(app)
install_responses_v108_patch(app)
# v110 exposes the new Responses contract in both developer consoles and lets the
# user Playground choose Responses or the backward-compatible Chat Completions
# protocol. It is presentation/test-only and does not replace either public API.
install_responses_console_v110_patch(app)
# Final public API ingress boundary: keep internal broker request IDs protocol-native
# and attach a trace ID without buffering streaming Responses/Chat output.
install_request_id_namespace_v136_patch(app)
# Canonical Worker settings authority. This must be installed explicitly after
# the historical presentation stack so the Worker list has exactly one owner
# for the compact concurrency/standby editor and its cache-busted asset.
install_worker_limits_clipboard_v121_patch(app)
# v144 is the final model authority/observability boundary. It remains after all
# historical routing patches; the trailing request-history call is the idempotent
# final-owner sentinel required by the existing request-history contract tests.
install_worker_auto_login_v153_patch(app)
install_model_observability_v144_patch(app)
# v145 was present in the repository but never installed in the production
# entrypoint: plus Workers consequently exposed models=[] to the scheduler.
# Install after historical model/Worker patches so only page-validated choices
# are advertised and so reconnects invalidate stale catalogs.
install_worker_model_library_v145_patch(app)
install_worker_text_model_management_v146_patch(app)
install_manual_worker_text_model_tasks_v147_patch(app)
# Legacy API clients must resolve their old 5.5-mini ID against the live
# Worker catalog AFTER v145 installs its strict verified-model authority.
from .legacy_mini_default_alias_v163_patch import install_legacy_mini_default_alias
install_legacy_mini_default_alias(app)
# P0 Worker tools mount only their own UI after canonical normalization.
# Preserve the existing final request-history owner as the final call.
install_worker_probe_ui_v1(app)
# Standalone diagnosis has its own audit trail, not the request terminal.
install_native_page_diagnostics(app)
# Resource forensics are a separate on-demand tool and never invoke page probes.
install_worker_resource_diagnostics(app)
# One production composition owner wires the independent C-track services only
# after user accounts, Worker/model routing and the legacy admin auth stack exist.
install_control_plane_features_v1(app)
install_quota_reservation_runtime_v1(app)
install_web_chat_features_v1(app)
# Dot's background task runtime depends on authenticated Web Chat accounts and
# the final plugin/compute bindings, so install it only after Web Chat wiring.
install_dot_v1(app)
install_dot_admin_v1(app)
# The transport-only SSE guard is the final ASGI middleware installation, after
# every patch that can register a BaseHTTPMiddleware wrapper. The trailing
# idempotent request-history call only reasserts its table ownership.
install_stream_keepalive_patch(app)
install_request_history_v94_patch(app)
