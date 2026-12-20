(() => {
  const KEY = "__CHAT2API_CONTENT_RUNTIME_CONTRACT_V71__";
  const prior = globalThis[KEY];
  if (prior?.listener) {
    try { chrome.runtime.onMessage.removeListener(prior.listener); } catch (_) {}
  }

  const REQUIRED_BUNDLE = "0.22.392";
  const REQUIRED_REVISION = 71;

  function snapshot() {
    const marker = globalThis.__CHAT2API_CONTENT_BUNDLE_MARKER_V71__ || null;
    const request = globalThis.__CHAT2API_REQUEST_CONTENT_V6__ || null;
    const rich = globalThis.__CHAT2API_RICH_RESPONSE_V69__ || null;
    const modelEvidence = globalThis.__CHAT2API_MODEL_EVIDENCE_V144__ || null;
    const choicePolicy = globalThis.__CHAT2API_CHATGPT_CHOICE_POLICY_V143__ || null;
    const networkRecovery = globalThis.__CHAT2API_NETWORK_STREAM_RECOVERY_V55__ || null;
    const nativeTool = globalThis.__CHAT2API_NATIVE_TOOL_STREAM_CONTENT_V63__ || null;
    const semanticHelper = globalThis.__CHAT2API_RESPONSE_SEMANTIC_RECOVERY_V51__ || null;
    const multimodal = globalThis.__CHAT2API_MULTIMODAL_V4__ || null;
    const terminalPrompt = globalThis.__CHAT2API_REQUEST_TERMINAL_PROMPT_V88__ || null;
    const conversationQuota = globalThis.__CHAT2API_CONVERSATION_QUOTA_FAILOVER_V95__ || null;
    const uiHygiene = globalThis.__CHAT2API_UI_HYGIENE_V31__ || null;
    const modules = {
      request_v6: Number(request?.revision || 0) >= 69,
      // A pre-existing tab can retain its old request-v6 listener because
      // that module is one-shot; a fresh bundle marker does not upgrade it.
      native_scope_gate_v287: Number(request?.nativeScopeGateRevision || 0) >= 287,
      native_message_identity_v291: Number(globalThis.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__?.version || 0) >= 291 && Number(request?.nativeMessageIdentityRevision || 0) >= 291,
      rich_response_v69: Boolean(rich),
      model_evidence_v144: Number(modelEvidence?.version || 0) >= 144,
      model_evidence_main_v144: document.documentElement?.getAttribute?.("data-chat2api-model-evidence-main-v144") === "144",
      chatgpt_choice_policy_v143: Number(choicePolicy?.revision || 0) >= 143,
      multimodal_v78: Number(multimodal?.revision || 0) >= 78,
      multimodal_v84: Number(multimodal?.revision || 0) >= 84 && typeof multimodal?.waitForReady === "function",
      multimodal_v85: Number(multimodal?.revision || 0) >= 85 && typeof multimodal?.waitForSafeSubmit === "function",
      multimodal_main_v78: document.documentElement?.getAttribute?.("data-chat2api-multimodal-main-v78") === "78",
      terminal_prompt_v88: Number(terminalPrompt?.revision || 0) >= 88,
      conversation_quota_failover_v95: Number(conversationQuota?.revision || 0) >= 95 && typeof conversationQuota?.matchesConversationQuota === "function",
      ui_hygiene_v101: Number(uiHygiene?.state?.revision || 0) >= 101,
      request_lifecycle_v50: Number(globalThis.__CHAT2API_REQUEST_LIFECYCLE_V50__?.version || 0) === 50,
      response_capture_v41: Number(globalThis.__CHAT2API_RESPONSE_CAPTURE_V41__?.version || 0) === 41,
      completion_recovery_v6: Boolean(globalThis.__CHAT2API_COMPLETION_RECOVERY_V6__),
      rate_limit_guard_v52: Boolean(globalThis.__CHAT2API_RATE_LIMIT_CONTENT_V52__),
      tool_isolation_v49: Number(globalThis.__CHAT2API_TOOL_ISOLATION_V49__?.version || 0) === 49,
      // Compatibility field now proves the full shared authority chain.
      tool_isolation_composer_guard_v1: globalThis.__CHAT2API_TOOL_ISOLATION_V49__?.composerGuardRevision === 4 &&
        globalThis.__CHAT2API_LOGIN_DETECTOR_V27__?.composerAuthorityRevision === 1 &&
        typeof globalThis.__CHAT2API_LOGIN_DETECTOR_V27__?.resolveComposer === "function" &&
        globalThis.__CHAT2API_REQUEST_CONTENT_V6__?.composerAuthorityRevision === 1 &&
        globalThis.__CHAT2API_DRAFT_OWNERSHIP_V44__?.composerAuthorityRevision === 1,
      draft_pool_guard_v1: typeof globalThis.__CHAT2API_DRAFT_OWNERSHIP_V44__?.poolDraftStatus === "function",
      draft_managed_recovery_v55: Number(globalThis.__CHAT2API_DRAFT_MANAGED_RECOVERY_V55__?.version || 0) === 55,
      // The v55 module identifier is a compatibility family. The current
      // implementation reports version 57 (evidence-only terminal ownership),
      // so requiring exact 55 incorrectly marks every current tab as stale.
      network_stream_recovery_v55: Number(networkRecovery?.version || 0) >= 55,
      network_stream_main_v55: document.documentElement?.getAttribute?.("data-chat2api-network-stream-main-v55") === "55",
      network_stream_parser_v63: document.documentElement?.getAttribute?.("data-chat2api-network-stream-parser") === "63",
      native_tool_stream_v63: Number(nativeTool?.revision || 0) >= 64,
      native_tool_stream_main_v63: document.documentElement?.getAttribute?.("data-chat2api-native-tool-stream") === "63",
      response_semantic_recovery_v51: Number(semanticHelper?.version || 0) === 51 && semanticHelper?.timer == null,
      transient_retry_v50: Number(globalThis.__CHAT2API_TRANSIENT_RETRY_V50__?.version || 0) === 50,
      generation_liveness_v49: Number(globalThis.__CHAT2API_GENERATION_LIVENESS_V49__?.version || 0) === 49,
    };
    const markerCurrent = String(marker?.bundle || "") === REQUIRED_BUNDLE && Number(marker?.revision || 0) >= REQUIRED_REVISION;
    const modulesCurrent = Object.values(modules).every(Boolean);
    return {
      ok: markerCurrent && modulesCurrent,
      version: 71,
      contract_revision: REQUIRED_REVISION,
      required_bundle: REQUIRED_BUNDLE,
      marker: marker ? {...marker} : null,
      marker_ok: markerCurrent,
      modules,
      modules_ok: modulesCurrent,
      request_revision: Number(request?.revision || 0),
      response_revision: Number(request?.revision || 0),
      response_terminal_owner: "request-v6",
      multimodal_revision: Number(multimodal?.revision || 0),
      terminal_prompt_revision: Number(terminalPrompt?.revision || 0),
      conversation_quota_failover_revision: Number(conversationQuota?.revision || 0),
      ui_hygiene_revision: Number(uiHygiene?.state?.revision || 0),
      native_tool_stream_revision: Number(nativeTool?.revision || 0),
      network_response_recovery: Number(networkRecovery?.version || 0) >= 55 ? "conversation-sse-evidence-v57-parser-v63" : null,
      network_response_parser_revision: Number(document.documentElement?.getAttribute?.("data-chat2api-network-stream-parser") || 0),
      semantic_helper_mode: semanticHelper?.mode || null,
      document_url: String(location.href || ""),
      document_ready_state: String(document.readyState || ""),
      checked_at_ms: Date.now(),
    };
  }

  const listener = (message, _sender, sendResponse) => {
    if (message?.type !== "chat2api.runtime.contract.v71") return false;
    sendResponse(snapshot());
    return false;
  };

  const state = { version: 71, required_bundle: REQUIRED_BUNDLE, listener, snapshot };
  globalThis[KEY] = state;
  chrome.runtime.onMessage.addListener(listener);
})();