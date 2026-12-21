importScripts(
  "background.js",
  "background_media_fetch_v175.js",
  "background_device_v17.js",
  "background_time_v14.js",
  "background_platform_v26.js",
  "background_network_v26.js",
  "content_bootstrap.js",
  "background_login_v27.js",
  "background_login_recovery_v153.js",
  "background_login_autofill_v154.js",
  "background_worker_binding_v30.js",
  "background_site_permissions_v31.js",
  "background_hardening.js",
  "background_socket_singleflight_v21.js",
  "browser_tabs.js",
  "background_composer_window_coordinator_v1.js",
  "background_window_open_stagger_v85.js",
  "background_worker_disabled_window_guard_v86.js",
  "background_rate_limit_guard_v52.js",
  "background_model_switch_v149.js",
  "model_routing_v2.js",
  "background_page_smoke_v22.js",
  "background_multimodal_quota_v36.js",
  "background_account_v20.js",
  "model_prefetch_fast_v21.js",
  "image_routing.js",
  "voice_routing.js",
  "audio_routing_v2.js",
  "image_routing_v3.js",
  "audio_routing_v3.js",
  "audio_routing_v4.js",
  "background_logging.js",
  "model_affinity_v23.js",
  "model_contract_v25.js",

  // Terminal reporting only. Register its tab/window removal listeners before
  // the router listeners so it can snapshot an active request before the route
  // lifecycle clears state for the removed browser object.
  "background_route_close_terminal_v91.js",

  // Persistent-pool request/window ownership boundary:
  // conversation_routing.js still owns logical conversation history and terminal
  // route state. v121 remains a compatibility admission cap. v132 is the physical
  // Worker window authority: it keeps the configured total number of ChatGPT
  // windows prewarmed, leases those persistent slots to routes, reassigns only
  // idle slots, and replaces a poisoned/closed slot without exceeding the target.
  // The restore guard validates a reassigned saved /c/<id> before the request is
  // submitted. v133 adds a request-admission reconciliation barrier so pool repair
  // cannot transiently create N+1 windows, and compacts explicit logged-out state
  // to one interactive/login surface without touching in-flight windows.
  "conversation_routing.js",
  "background_window_limit_v121.js",
  "conversation_persistent_pool_v132.js",
  "conversation_persistent_route_restore_v132.js",
  "conversation_persistent_pool_guard_v133.js",
  "conversation_dispatch.js",

  "background_tool_isolation_v49.js",
  "background_runtime_preflight_v48.js",
  "background_request_hygiene_v42.js",
  "background_transport_recovery_v47.js",
  "audio_routing_live.js",
  "background_capacity_control_v35.js",
  "background_capacity_control_v36.js",
  "background_capacity_capability_v37.js",
  "background_worker_master_switch_v61.js",

  // Observation/capture only. It has no route/window mutation authority.
  "background_window_observer_v90.js",
  // Correct the historical v90 authority label while keeping v90 as the physical
  // truth source. The persistent pool, not the observer, owns window lifecycle.
  "background_window_authority_v133.js",
  // Server physical verification compatibility bridge. v90 stays the only
  // physical truth owner; this module only forces a fresh report on demand.
  "background_window_refresh_v129.js",
  // Recover persisted per-API route ownership after a server timeout/cancel.
  "conversation_route_recovery_v136.js",
  // Final model-library authority. A service-worker restart/connect/bind/enable
  // clears stale text-model capability and republishes only freshly validated
  // ChatGPT model-picker entries.
  "background_model_library_v145.js",
  // Isolated read-only history diagnosis for Windows Chrome extensions.
  "background_native_page_diagnostic_v1.js",
  "background_native_editor_state_v297.js",

  // Final transport wrapper: it must load after every module that wraps
  // handleServerMessage/trySendSocket so ACKs and durable replay cannot be
  // bypassed by a later-loaded capacity, Voice or model-library handler.
  "background_worker_event_outbox_v1.js",
  // Fleet-safe retry scheduling must wrap all earlier transport reconnect paths.
  "background_reconnect_backoff_v1.js",
);

globalThis.__CHAT2API_WINDOW_OBSERVER_V90__?.report?.(true).catch?.(() => {});
