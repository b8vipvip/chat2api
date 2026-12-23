(() => {
  const KEY = "__CHAT2API_BACKGROUND_RUNTIME_PREFLIGHT_V71__";
  if (globalThis[KEY]) return;

  // Worker bundle 0.22.408 keeps the mature bounded v71 preflight lifecycle.
  // request-v6 is the sole response terminal owner; network v55 supplies evidence only.
  const REQUIRED_BUNDLE = "0.22.408";
  const REQUIRED_REVISION = 71;
  const CONTRACT_TIMEOUT_MS = 700;
  const HOT_HEAL_BUDGET_MS = 2400;
  const RELOAD_BUDGET_MS = 3500;
  const FINAL_HEAL_BUDGET_MS = 1800;
  const MAIN_FILES = ["network_stream_main_v55.js", "model_evidence_main_v144.js", "multimodal_main_v78.js"];
  const NATIVE_MAIN_FILES = ["native_tool_stream_main_v63.js", "native_file_main_v210.js"];
  const CURRENT_MAIN_FILES = [MAIN_FILES[0], MAIN_FILES[1], ...NATIVE_MAIN_FILES, MAIN_FILES[2]];
  const OVERLAY_FILES = [
    "content_login_v27.js",
    "content_model_evidence_v144.js", "content_ui_hygiene_v31.js", "content_rate_limit_guard_v52.js", "content_tool_isolation_v49.js",
    "content_multimodal_v78.js", "content_multimodal_settle_v84.js", "content_multimodal_settle_v85.js",
    "content_request_lifecycle_v50.js", "content_conversation_quota_failover_v95.js", "content_request_hygiene_v42.js",
    "content_rich_response_v69.js", "content_native_message_identity_v291.js", "content_native_file_v210.js", "content_request_v6.js",
    "content_draft_ownership_v43.js", "content_draft_managed_recovery_v55.js",
    "content_network_stream_recovery_v55.js", "content_native_tool_stream_v63.js", "content_request_terminal_prompt_v88.js",
    "content_response_semantic_recovery_v51.js", "content_transient_retry_v50.js", "content_generation_liveness_v49.js",
    "content_bundle_marker_v71.js", "content_runtime_contract_v48.js", "content_runtime_contract_v71.js",
  ];
  const inflight = new Map();
  const state = {
    version: 71, revision: 111, required_bundle: REQUIRED_BUNDLE, required_revision: REQUIRED_REVISION,
    response_terminal_owner: "request-v6", native_tool_stream_revision: 63, multimodal_revision: 85,
    terminal_prompt_revision: 88, conversation_quota_failover_revision: 95, ui_hygiene_revision: 101,
    checks: 0, fast_path_hits: 0, contract_timeouts: 0, preflight_budget_exhausted: 0,
    tool_isolation_failures: 0,
    hot_heals: 0, reloads: 0, reload_timeouts: 0, failures: 0, last: null,
  };
  globalThis[KEY] = state;
  const baseEnsureContent = ensureContent;
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

  async function injectOverlays(tabId) {
    await chrome.scripting.executeScript({target: {tabId}, files: CURRENT_MAIN_FILES, world: "MAIN"});
    await chrome.scripting.executeScript({target: {tabId}, files: OVERLAY_FILES});
  }
  async function settleWithin(promise, timeoutMs, fallback = null) {
    let timer = null;
    try {
      return await Promise.race([
        Promise.resolve(promise).catch(() => fallback),
        new Promise(resolve => { timer = setTimeout(() => resolve(fallback), Math.max(50, Number(timeoutMs || 0))); }),
      ]);
    } finally { if (timer) clearTimeout(timer); }
  }
  async function sendMessageBounded(tabId, message, timeoutMs = CONTRACT_TIMEOUT_MS) {
    let timedOut = false;
    const timeout = sleep(timeoutMs).then(() => { timedOut = true; return null; });
    const request = chrome.tabs.sendMessage(tabId, message).catch(() => null);
    const result = await Promise.race([request, timeout]);
    if (timedOut) state.contract_timeouts += 1;
    return result && typeof result === "object" ? result : null;
  }
  async function contract(tabId, timeoutMs = CONTRACT_TIMEOUT_MS) {
    return sendMessageBounded(tabId, {type: "chat2api.runtime.contract.v71"}, timeoutMs);
  }
  function current(result) {
    return Boolean(result?.ok && String(result?.marker?.bundle || "") === REQUIRED_BUNDLE &&
      Number(result?.marker?.revision || 0) >= REQUIRED_REVISION && result?.modules?.request_v6 &&
      result?.modules?.native_scope_gate_v287 && result?.modules?.native_message_identity_v291 &&
      result?.modules?.rich_response_v69 && result?.modules?.model_evidence_v144 && result?.modules?.model_evidence_main_v144 &&
      result?.modules?.network_stream_recovery_v55 &&
      result?.modules?.native_tool_stream_v63 && result?.modules?.native_tool_stream_main_v63 &&
      result?.modules?.tool_isolation_v49 && result?.modules?.tool_isolation_composer_guard_v1 &&
      result?.modules?.draft_pool_guard_v1 && result?.modules?.multimodal_v78 && result?.modules?.multimodal_v84 && result?.modules?.multimodal_v85 &&
      result?.modules?.multimodal_main_v78 && result?.modules?.terminal_prompt_v88 &&
      result?.modules?.conversation_quota_failover_v95 && result?.modules?.ui_hygiene_v101);
  }
  async function waitForContract(tabId, timeoutMs = HOT_HEAL_BUDGET_MS, delayMs = 100) {
    const deadline = Date.now() + Math.max(200, Number(timeoutMs || 0));
    let last = null;
    while (Date.now() < deadline) {
      const remaining = Math.max(100, deadline - Date.now());
      last = await contract(tabId, Math.min(CONTRACT_TIMEOUT_MS, remaining));
      if (current(last)) return last;
      if (Date.now() < deadline) await sleep(Math.min(delayMs, Math.max(20, deadline - Date.now())));
    }
    return last;
  }
  async function heal(tabId, budgetMs = HOT_HEAL_BUDGET_MS) {
    const started = Date.now();
    await settleWithin(baseEnsureContent(tabId), Math.min(700, Math.max(150, budgetMs)), null);
    const injectBudget = Math.min(900, Math.max(150, budgetMs - (Date.now() - started)));
    await settleWithin(injectOverlays(tabId), injectBudget, null);
    return waitForContract(tabId, Math.max(200, budgetMs - (Date.now() - started)), 80);
  }
  async function waitForReloadOrContract(tabId, timeoutMs = RELOAD_BUDGET_MS) {
    const started = Date.now(); let last = null; let complete = false;
    // A just-issued reload may still expose the outgoing document as "complete".
    // Never return early on that state; keep polling the v71 contract until the
    // replacement document actually reports the required runtime epoch.
    while (Date.now() - started < timeoutMs) {
      const remaining = Math.max(100, timeoutMs - (Date.now() - started));
      last = await contract(tabId, Math.min(CONTRACT_TIMEOUT_MS, remaining));
      if (current(last)) return {ready: true, complete: true, result: last};
      let tab = null;
      try { tab = await chrome.tabs.get(tabId); } catch (_) { return {ready: false, complete: false, result: last}; }
      complete = tab?.status === "complete" && /^https:\/\/(?:www\.)?(?:chatgpt\.com|chat\.openai\.com)\//i.test(String(tab.url || ""));
      await sleep(80);
    }
    return {ready: false, complete, result: last};
  }
  function missingModules(result) {
    const modules = result?.modules && typeof result.modules === "object" ? result.modules : {};
    return Object.entries(modules).filter(([, ok]) => !ok).map(([name]) => name);
  }
  async function recordLast(last) {
    state.last = last;
    await chrome.storage.local.set({chat2apiRuntimePreflightV71: state.last}).catch(() => {});
  }
  async function toolIsolationPreflight(tabId) {
    // A newly focused/rehydrating page may need more than one event loop
    // turn to remove a connector chip or return the isolated-world reply.
    // Retry a read/cleanup preflight, never the request itself.
    let result = null;
    let attempts = 0;
    const isSafe = result => Boolean(
      result?.ok === true
      && Number(result?.version || 0) === 49
      && result?.external_account_tools_policy === "deny"
      && result?.native_github_tool_policy === "deny"
      && result?.safe_to_dispatch === true
      && Number(result?.selected_app_controls || 0) === 0
      && Number(result?.unresolved_connection_dialogs || 0) === 0
    );
    for (let attempt = 0; attempt < 3; attempt++) {
      attempts++;
      result = await sendMessageBounded(tabId, {type: "chat2api.tool-isolation.preflight"}, 1500);
      if (isSafe(result)) break;
      if (attempt < 2) await sleep(120);
    }
    if (!isSafe(result)) {
      state.tool_isolation_failures += 1;
      const probe = result?.composer_probe || {};
      const composerProbe = {};
      for (const field of ["candidate_matches","visible_editor_matches","dialog_editor_matches","layoutless_scope_matches","control_matches","unique_editor_count","canonical_editor_matches","form_ancestor_matches","explicit_scope_matches","hidden_ancestor_matches"]) {
        if (Number.isFinite(probe[field])) composerProbe[field] = Math.max(0, Math.min(10000, Math.floor(probe[field])));
      }
      for (const field of ["login_composer_ready","login_detector_available"]) {
        if (typeof probe[field] === "boolean") composerProbe[field] = probe[field];
      }
      if (Array.isArray(probe.ancestor_shapes)) composerProbe.ancestor_shapes = probe.ancestor_shapes
        .filter(value=>typeof value==="string" && value.length<=160 &&
          /^(?:(?:div|form|textarea|main|section|article|span|body|html|p|button|other):(?:[0-9]|[12][0-9]|3[01]))(?:\/(?:div|form|textarea|main|section|article|span|body|html|p|button|other):(?:[0-9]|[12][0-9]|3[01])){0,7}$/.test(value)).slice(0,3);
      if (["not_found","explicit_scope","canonical_form","control_form","control_scope","canonical_document_scan","ambiguous_editor","authority_unavailable"].includes(probe.strategy))
        composerProbe.strategy = probe.strategy;
      const details = {
        composer_probe: composerProbe,
        received_response: Boolean(result),
        preflight_attempts: attempts,
        composer_present: result?.composer_present === true,
        response_version: Number(result?.version || 0),
        response_ok: result?.ok === true,
        external_account_tools_policy: String(result?.external_account_tools_policy || ""),
        native_github_tool_policy: String(result?.native_github_tool_policy || ""),
        native_account_authorization_state: String(result?.native_account_authorization_state || "unknown"),
        page_visibility_state: String(result?.page_visibility_state || "unavailable"),
        page_has_focus: result?.page_has_focus === true,
        safe_to_dispatch: result?.safe_to_dispatch === true,
        selected_app_controls: Number(result?.selected_app_controls || 0),
        unresolved_connection_dialogs: Number(result?.unresolved_connection_dialogs || 0),
      };
      await recordLast({
        tab_id: tabId,
        ok: false,
        mode: "native-app-tool-isolation-blocked-v49",
        tool_preflight: details,
        at_ms: Date.now(),
      });
      const error = new Error(
        "Worker native connected-app isolation could not be verified; ChatGPT request was blocked before submission",
      );
      error.code = "worker_tool_isolation_preflight_failed";
      error.stage = "worker-tool-isolation-preflight";
      error.routingDiagnostics = {worker_tool_isolation_preflight_v49: details};
      throw error;
    }
    return result;
  }
  async function preflight(tabId) {
    state.checks += 1; const started = Date.now(); let result = await contract(tabId);
    if (current(result)) {
      state.fast_path_hits += 1;
      const toolPreflight = await toolIsolationPreflight(tabId);
      await recordLast({tab_id: tabId, ok: true, mode: "current-fast-path-v87", response_terminal_owner: "request-v6",
        reloaded: false, hot_healed: false, marker: result.marker, modules: result.modules,
        contract_revision: result.contract_revision, native_tool_stream_revision: result.native_tool_stream_revision,
        multimodal_revision: result.multimodal_revision, terminal_prompt_revision: 88, conversation_quota_failover_revision: 95,
        ui_hygiene_revision: result.ui_hygiene_revision, tool_preflight: toolPreflight, elapsed_ms: Date.now()-started, at_ms: Date.now()});
      return true;
    }
    result = await heal(tabId); let reloaded = false; const hotHealed = current(result);
    if (hotHealed) state.hot_heals += 1;
    if (!hotHealed) {
      state.reloads += 1; reloaded = true;
      try { await chrome.tabs.reload(tabId, {bypassCache: true}); } catch (_) {}
      const reloadState = await waitForReloadOrContract(tabId, RELOAD_BUDGET_MS); result = reloadState.result;
      if (!reloadState.ready) {
        if (!reloadState.complete) state.reload_timeouts += 1;
        result = await heal(tabId, FINAL_HEAL_BUDGET_MS);
      }
    }
    if (!current(result)) {
      state.failures += 1; state.preflight_budget_exhausted += 1;
      const missing = missingModules(result);
      await recordLast({tab_id: tabId, ok: false, mode: "repair-budget-exhausted-v145", response_terminal_owner: "request-v6",
        reloaded, hot_healed: hotHealed, result, missing_modules: missing, elapsed_ms: Date.now()-started,
        budget_ms: CONTRACT_TIMEOUT_MS + HOT_HEAL_BUDGET_MS + RELOAD_BUDGET_MS + FINAL_HEAL_BUDGET_MS, at_ms: Date.now()});
      const marker = result?.marker ? `${String(result.marker.bundle || "?")}/${Number(result.marker.revision || 0)}` : "missing";
      const error = new Error(`ChatGPT tab Worker runtime is stale or incomplete after the bounded preflight budget; required bundle ${REQUIRED_BUNDLE} content revision ${REQUIRED_REVISION} native-tool-stream revision 63 multimodal revision 85 terminal/prompt revision 88 conversation-quota-failover revision 95 UI-hygiene revision 101 model-evidence revision 144; response terminal owner request-v6; observed marker ${marker}; missing modules ${missing.join(",") || "unknown"}`);
      error.code = "chatgpt_runtime_preflight_budget";
      error.poolDiagnostic = {
        contract_received: Boolean(result),
        marker_ok: result?.marker_ok === true,
        modules_ok: result?.modules_ok === true,
        missing_modules: missing.filter(name => /^[a-z0-9_]{1,80}$/.test(name)).slice(0, 32),
      };
      throw error;
    }
    const toolPreflight = await toolIsolationPreflight(tabId);
    await recordLast({tab_id: tabId, ok: true, mode: reloaded ? "reload-repair-v87" : "hot-repair-v87",
      response_terminal_owner: "request-v6", reloaded, hot_healed: hotHealed, marker: result.marker, modules: result.modules,
      contract_revision: result.contract_revision, native_tool_stream_revision: result.native_tool_stream_revision,
      multimodal_revision: result.multimodal_revision, terminal_prompt_revision: 88, conversation_quota_failover_revision: 95,
      ui_hygiene_revision: result.ui_hygiene_revision, tool_preflight: toolPreflight, elapsed_ms: Date.now()-started, at_ms: Date.now()});
    return true;
  }
  // A Chrome tab can retain status=loading after the document has settled.
  // This path verifies an already-current document only; never inject or reload.
  state.verifySettledLoadingDocument = async function(tabId) {
    const id = Number(tabId);
    if (!Number.isInteger(id) || inflight.has(id)) return false;
    const task = (async () => {
      const before = await settleWithin(chrome.tabs.get(id), CONTRACT_TIMEOUT_MS);
      if (!before?.url || before.pendingUrl) return false;
      const matches = result => current(result) &&
        result.document_ready_state === "complete" &&
        result.document_url === before.url;
      if (!matches(await contract(id))) return false;
      await toolIsolationPreflight(id);
      if (!matches(await contract(id))) return false;
      const after = await settleWithin(chrome.tabs.get(id), CONTRACT_TIMEOUT_MS);
      return Boolean(after && !after.pendingUrl && after.url === before.url);
    })();
    // Do not share a false result with the normal ensureContent authority.
    return task;
  };
  ensureContent = async function ensureCurrentWorkerRuntimeV71(tabId) {
    const id = Number(tabId);
    if (!Number.isInteger(id)) throw new Error("A valid ChatGPT tab id is required for Worker runtime preflight");
    if (inflight.has(id)) return inflight.get(id);
    const task = preflight(id).finally(() => inflight.delete(id)); inflight.set(id, task); return task;
  };
})();