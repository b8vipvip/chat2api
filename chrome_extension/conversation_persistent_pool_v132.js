(() => {
  const KEY = "__CHAT2API_PERSISTENT_WINDOW_POOL_V132__";
  if (globalThis[KEY]) return;

  const ROUTER_KEY = "__CHAT2API_CONVERSATION_ROUTING_V1__";
  const LOGIN_KEY = "__CHAT2API_LOGIN_READINESS_V27__";
  const LOGIN_STATE_KEY = "chatgptLoginState";
  const LOGIN_COMPOSER_KEY = "chatgptLoginComposerReady";
  const STORAGE_KEY = "chat2apiPersistentWindowPoolV132";
  const LEGACY_LIMIT_STORAGE_KEY = "chat2apiRoutedWindowLimitV121";
  const ROUTES_STORAGE_KEY = "chat2apiConversationRoutesV1";
  const DISABLED_KEY = "chat2apiWorkerMasterDisabledV61";
  const INIT_TAB_KEY = "chat2apiInitializationTabIdV32";
  const LOGIN_PROBE_TAB_KEY = "chatgptLoginProbeTabId";
  const LOGIN_PROBE_WINDOW_KEY = "chatgptLoginProbeWindowId";
  const LOGIN_PROBE_ADOPTABLE_KEY = "chatgptLoginProbeAdoptable";
  const ROUTE_ALARM_PREFIX = "chat2api-route-close:";
  const REPAIR_ALARM = "chat2api-persistent-window-pool-v132";
  // The 15-second online watchdog is a trigger only. Physical window lifecycle
  // decisions remain exclusively serialized by reconcileNow().
  const ONLINE_INTEGRITY_INTERVAL_MS = 15 * 1000;
  const DOCUMENT_SETTLE_MS = 4000;
  const STALLED_LOADING_PROBE_MS = 30000;
  const RUNTIME_RETRY_COOLDOWN_MS = 15000;
  const ONLINE_BINDING_KEYS = Object.freeze(["serverUrl", "clientId", "clientToken", "socketState"]);
  const NEW_CHAT_URL = "https://chatgpt.com/";
  const MIN_TARGET = 1;
  const MAX_TARGET = 32;
  const MAX_PHYSICAL_WINDOWS = MAX_TARGET; // configured window count is the complete physical total
  const STANDBY_SEMANTICS_REVISION = 153;
  const TERMINAL_TYPES = new Set([
    "chat.completed", "chat.error", "chat.cancelled",
    "image.completed", "image.error", "image.cancelled",
    "voice.error", "voice.cancelled",
  ]);

  const state = {
    version: 132,
    revision: 132,
    policy: "persistent-prewarmed-window-count-v153",
    target: null,
    source: "unset",
    loaded: false,
    gate: Promise.resolve(),
    reservations: new Map(),
    runtimeReadyTabs: new Map(),
    runtimePageCompleteAt: new Map(),
    runtimeDocumentEpoch: new Map(),
    runtimeLoadingSince: new Map(),
    runtimeRetryAfter: new Map(),
    runtimeDeferredChecks: 0,
    runtimeLastFailure: null,
    runtimeFailureByTab: new Map(),
    runtimeLastPromotionAt: null,
    runtimeChecks: 0,
    runtimeFailures: 0,
    composerOpenDeferrals: 0,
    composerOpenBarrierDiagnostic: null,
    dirtyStandbyTabs: new Set(),
    uncertainDirtyStandbyTabs: new Set(),
    // Every Worker is automated: a non-empty composer is abnormal state,
    // never a user draft. The quarantine/protected sets are diagnostic
    // classifications only; confirmed dirty or uncertain composers both
    // block every new ChatGPT surface until that page is verified empty.
    replenishableDirtyStandbyTabs: new Set(),
    protectedDirtyStandbyTabs: new Set(),
    reconcilePromise: null,
    reconcileTimer: null,
    lastResult: null,
    created: 0,
    reused: 0,
    closed: 0,
    onlineIntegrityTimer: null,
    onlineIntegrityChecks: 0,
    onlineIntegrityEligible: false,
    onlineIntegrityLastCheckAt: 0,
    onlineIntegrityLastReason: "",
  };
  globalThis[KEY] = state;

  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

  function normalizeTarget(value) {
    const parsed = Number(value);
    if (!Number.isFinite(parsed) || parsed < MIN_TARGET || parsed > MAX_TARGET) return null;
    return Math.floor(parsed);
  }

  function isChatGpt(value = "") {
    try {
      return ["chatgpt.com", "www.chatgpt.com", "chat.openai.com"].includes(new URL(value).hostname.toLowerCase());
    } catch (_) { return false; }
  }

  function isAuthSurface(value = "") {
    try {
      const url = new URL(value);
      const host = url.hostname.toLowerCase();
      const path = url.pathname.toLowerCase();
      if (isChatGpt(value) && /(^|\/)(auth|login|signin|sign-in|signup|sign-up)(\/|$)/.test(path)) return true;
      return host.endsWith(".openai.com") && /(auth|login|signin|signup)/.test(`${host}${path}`);
    } catch (_) { return false; }
  }

  function isManagedSurface(value = "") {
    return isChatGpt(value) || isAuthSurface(value);
  }

  function conversationId(value = "") {
    try {
      const url = new URL(value);
      if (!isChatGpt(url.href)) return null;
      const match = url.pathname.match(/\/c\/([^/?#]+)/i);
      return match ? decodeURIComponent(match[1]) : null;
    } catch (_) { return null; }
  }

  function routingKey(message) {
    const value = String(message?.routing?.api_key_id || "").trim();
    if (!value) return null;
    // A standalone request receives a fresh route, never a previous API-key
    // conversation. Continuous Voice sessions retain their separate lease.
    const requestId = String(message?.request_id || "").trim();
    if (requestId && message?.type === "voice.live.start")
      return `${value}::live::${requestId}`;
    return requestId && ["chat.request", "image.request", "voice.request"].includes(message?.type)
      ? `${value}::request::${requestId}` : value;
  }

  function freshRoute(key) {
    return {
      api_key_id: key,
      conversation_id: null,
      conversation_url: null,
      generation: 1,
      turn_count: 0,
      text_chars: 0,
      attachment_count: 0,
      slow_load_strikes: 0,
      last_open_ms: null,
      last_rotation_reason: null,
      tab_id: null,
      window_id: null,
      window_owned: true,
      inflight_request_id: null,
      last_active_at: 0,
      close_after: null,
      persistent_pool_revision: 132,
    };
  }

  async function ensureLoaded() {
    if (state.loaded) return;
    const stored = await chrome.storage.local.get({
      [STORAGE_KEY]: null,
      [LEGACY_LIMIT_STORAGE_KEY]: null,
    }).catch(() => ({}));
    const own = stored?.[STORAGE_KEY];
    const legacy = stored?.[LEGACY_LIMIT_STORAGE_KEY];
    const target = normalizeTarget(own?.target) || normalizeTarget(legacy?.limit);
    state.target = target;
    state.source = String(own?.source || legacy?.source || (target ? "restored" : "unset")).slice(0, 40);
    state.loaded = true;
  }

  async function persistTarget() {
    if (!state.target) {
      await chrome.storage.local.remove(STORAGE_KEY).catch(() => {});
      return;
    }
    await chrome.storage.local.set({
      [STORAGE_KEY]: {
        version: 132,
        target: state.target,
        source: state.source,
        policy: state.policy,
        semantics: "baseline-total-plus-one-ready-if-saturated-v223",
        updated_at: new Date().toISOString(),
      },
    }).catch(() => {});
  }

  function router() {
    const value = globalThis[ROUTER_KEY];
    return value && value.routes && typeof value.routes === "object" ? value : null;
  }

  async function routerReady() {
    for (let attempt = 0; attempt < 80; attempt += 1) {
      const value = router();
      if (value?.loaded === true) return value;
      await sleep(15);
    }
    return router();
  }

  async function persistRoutes(value) {
    if (!value?.routes) return;
    await chrome.storage.local.set({ [ROUTES_STORAGE_KEY]: value.routes }).catch(() => {});
  }

  async function disabled() {
    const stored = await chrome.storage.local.get({ [DISABLED_KEY]: false }).catch(() => ({}));
    return stored?.[DISABLED_KEY] === true;
  }

  async function loginSnapshot() {
    const readiness = globalThis[LOGIN_KEY];
    if (typeof readiness?.snapshot === "function") {
      try {
        const snapshot = await readiness.snapshot();
        if (snapshot && typeof snapshot === "object" && snapshot.state) return snapshot;
      } catch (_) {}
    }
    const stored = await chrome.storage.local.get({
      [LOGIN_STATE_KEY]: "unknown",
      [LOGIN_COMPOSER_KEY]: false,
    }).catch(() => ({}));
    return {
      state: String(stored[LOGIN_STATE_KEY] || "unknown"),
      composer_ready: stored[LOGIN_COMPOSER_KEY] === true,
      window_id: null,
      tab_id: null,
    };
  }

  async function loginStatus() {
    const snapshot = await loginSnapshot();
    const stateValue = String(snapshot?.state || "unknown");
    const composerReady = snapshot?.composer_ready === true;
    return {
      state: stateValue,
      composer_ready: composerReady,
      ready: stateValue === "ready" && composerReady,
      explicit_logout: stateValue === "login_required",
      snapshot,
    };
  }

  async function loginReady() {
    return (await loginStatus()).ready;
  }

  async function physicalWindows() {
    const rows = [];
    const windows = await chrome.windows.getAll({ populate: true });
    if(!Array.isArray(windows) || windows.some(win=>!Number.isInteger(win?.id)||!Array.isArray(win.tabs)))
      throw new Error("Chrome window inventory is incomplete");
    for (const win of windows) {
      if (!Number.isInteger(win?.id)) continue;
      const diagnostic=globalThis.__CHAT2API_NATIVE_PAGE_DIAG_TAB_IDS_V1__;
      const tabs = (Array.isArray(win.tabs) ? win.tabs : []).filter(
        item => !diagnostic?.has?.(item?.id));
      let tab = tabs.find(item => Number.isInteger(item?.id) && isChatGpt(item.url || item.pendingUrl || ""));
      if (!tab) tab = tabs.find(item => Number.isInteger(item?.id) && isManagedSurface(item.url || item.pendingUrl || ""));
      if (!tab?.id) continue;
      const url = tab.url || tab.pendingUrl || "";
      observeLoading(tab);
      rows.push({
        window_id: win.id,
        tab_id: tab.id,
        url,
        status: String(tab.status || ""),
        routable: isChatGpt(url) && !isAuthSurface(url),
        runtime_ready: state.runtimeReadyTabs.get(tab.id) === true,
        focused: win.focused === true,
      });
    }
    return rows;
  }

  function routeEntries(value) {
    return Object.entries(value?.routes || {}).filter(([, route]) => route && typeof route === "object");
  }

  function routeByWindow(value) {
    const result = new Map();
    for (const [key, route] of routeEntries(value)) {
      const windowId = Number(route?.window_id);
      if (!Number.isInteger(windowId)) continue;
      const existing = result.get(windowId);
      if (!existing || Number(route.last_active_at || 0) >= Number(existing.route?.last_active_at || 0)) {
        result.set(windowId, { key, route });
      }
    }
    return result;
  }

  function busyWindowIds(value) {
    const ids = new Set([...state.reservations.values()].filter(Number.isInteger));
    // The router owns failure retirement. Treat a window as occupied until
    // its pending Chrome removal finishes, even after route identity is reset.
    for (const id of value?.retiringWindows || []) {
      if (Number.isInteger(id)) ids.add(id);
    }
    for (const route of Object.values(value?.routes || {})) {
      const windowId = Number(route?.window_id);
      if (route?.inflight_request_id && Number.isInteger(windowId)) ids.add(windowId);
    }
    if (value?.activeRequests instanceof Map) {
      for (const request of value.activeRequests.values()) {
        const windowId = Number(request?.window_id);
        if (Number.isInteger(windowId)) ids.add(windowId);
      }
    }
    return ids;
  }

  function unassignedWindowRows(rows, value) {
    const assigned = routeByWindow(value);
    const busy = busyWindowIds(value);
    // Physical occupancy includes loading/unverified ChatGPT surfaces. Only
    // verified runtime-ready rows count as *available* standby. Both decisions
    // belong to this pool, never to a second tab/window cleanup module.
    return rows.filter(row => !assigned.has(row.window_id) && !busy.has(row.window_id));
  }

  function standbyRows(rows, value) {
    return unassignedWindowRows(rows, value).filter(row => row.routable && row.runtime_ready === true);
  }

  async function clearRouteAlarm(windowId) {
    if (!Number.isInteger(Number(windowId))) return;
    try { await chrome.alarms.clear(`${ROUTE_ALARM_PREFIX}${Number(windowId)}`); } catch (_) {}
  }

  async function captureRouteUrl(route, tabId) {
    if (!route || !Number.isInteger(Number(tabId))) return;
    try {
      const tab = await chrome.tabs.get(Number(tabId));
      const url = tab?.url || tab?.pendingUrl || "";
      const id = conversationId(url);
      if (id) {
        route.conversation_id = id;
        route.conversation_url = url;
      }
    } catch (_) {}
  }

  async function detachRoute(route, reason = "persistent-pool-detach") {
    if (!route) return;
    const windowId = Number(route.window_id);
    const tabId = Number(route.tab_id);
    await captureRouteUrl(route, tabId);
    if (Number.isInteger(windowId)) await clearRouteAlarm(windowId);
    route.window_id = null;
    route.tab_id = null;
    route.window_owned = true;
    route.close_after = null;
    route.persistent_pool_revision = 132;
    route.last_pool_detach_reason = reason;
    route.last_pool_detach_at = Date.now();
  }

  async function readDraftStatus(tabId, requestId = "", recover = false, backgroundSettle = false) {
    let timer;
    try {
      return await Promise.race([
        chrome.tabs.sendMessage(tabId,{type:"chat2api.draft.pool-status",requestId,recover,backgroundSettle}).catch(() => null),
        new Promise(resolve => {timer=setTimeout(() => resolve(null), recover ? 3500 : 1200);}),
      ]);
    } catch (_) {return null;}
    finally {if(timer)clearTimeout(timer);}
  }

  async function readVerifiedStandbyDraft(tabId) {
    // Require four stable empty samples. Keep the settle interval in the
    // extension service worker because hidden page timers may be throttled.
    if (!state.runtimeDocumentEpoch.has(tabId)) state.runtimeDocumentEpoch.set(tabId, {});
    const epoch = state.runtimeDocumentEpoch.get(tabId);
    let latest = await readDraftStatus(tabId,"",true,true);
    if(latest?.ok!==true || latest.revision!==1 || latest.standby_ready!==true
        || latest.composer_present!==true || latest.composer_empty!==true) return latest;
    for (let sample = 1; sample < 4; sample += 1) {
      await sleep(150);
      if (state.runtimeDocumentEpoch.get(tabId) !== epoch) return null;
      latest = await readDraftStatus(tabId);
      if (latest?.ok!==true || latest.revision!==1 || latest.standby_ready!==true
          || latest.composer_present!==true || latest.composer_empty!==true
          || latest.active_request===true || latest.mutation_pending===true) return latest;
    }
    return state.runtimeDocumentEpoch.get(tabId) === epoch ? latest : null;
  }

  async function composerOpenBarrier(value, options = {}) {
    // Reconcile and slot allocation share the pool's serial gate. A reserved
    // slot without a fully established route cannot yet prove submission.
    const allowedRequestId = String(options?.allowUnsubmittedRequestId || "");
    const allowedTabId = Number(options?.allowTabId);
    const report = (reason, requestCount = 0, failedProofs = 0) => {
      state.composerOpenBarrierDiagnostic = {
        reason, reservations: state.reservations.size,
        terminal_settlements: value?.terminalSettlements?.size || 0,
        dirty_standby_tabs: state.dirtyStandbyTabs.size,
        quarantined_dirty_standby_tabs: state.replenishableDirtyStandbyTabs.size,
        protected_dirty_standby_tabs: state.protectedDirtyStandbyTabs.size,
        uncertain_dirty_standby_tabs: state.uncertainDirtyStandbyTabs.size,
        tracked_requests: requestCount, failed_submit_proofs: failedProofs,
        allowed_unsubmitted_request: allowedRequestId || null,
        allowed_request_tab_id: Number.isInteger(allowedTabId) ? allowedTabId : null,
      };
      return reason === "clear";
    };
    // Startup may expose the router singleton before its persisted route
    // inventory has hydrated. Never interpret that empty in-memory snapshot as
    // proof that no request is active; wait for the router's real authority.
    if (!value || value.loaded !== true) value = await routerReady();
    if (!value || value.loaded !== true) return report("router_not_ready");
    if (state.reservations.size || value.terminalSettlements?.size) return report("reservation_or_terminal_pending");
    // Never infer absence from the pool's best-effort filtered inventory.
    // A failed Chrome query must defer, not grant permission to open.
    const windows=await chrome.windows.getAll({populate:true}).catch(()=>null);
    if(!Array.isArray(windows) || windows.some(w=>!Number.isInteger(w?.id)||!Array.isArray(w.tabs)))return report("inventory_unavailable");
    const tabs=new Set(windows.flatMap(w=>w.tabs.map(t=>t.id)));
    for(const id of [...state.dirtyStandbyTabs, ...state.uncertainDirtyStandbyTabs]) {
      if(!tabs.has(id)) {
        state.dirtyStandbyTabs.delete(id);
        state.replenishableDirtyStandbyTabs.delete(id);
        state.protectedDirtyStandbyTabs.delete(id);
        state.uncertainDirtyStandbyTabs.delete(id);
      }
    }
    // A non-empty composer in an automatic Worker is not a user draft. It is
    // abnormal automation residue or cross-tab profile contamination. Rebuild
    // the idle-tab evidence on every window operation instead of trusting only
    // in-memory flags, which are lost on an MV3 service-worker restart.
    if(typeof value.pruneMissingRoutes==="function")await value.pruneMissingRoutes(windows);
    if(state.reservations.size || value.terminalSettlements?.size)return report("reservation_or_terminal_pending");

    const requests = new Map();
    const activeRequestTabs = new Set();
    for (const route of Object.values(value.routes || {})) {
      if (route?.inflight_request_id) {
        requests.set(String(route.inflight_request_id),route.tab_id);
        if (Number.isInteger(route.tab_id)) activeRequestTabs.add(route.tab_id);
      }
    }
    for (const [id, active] of value.activeRequests || []) {
      if (!requests.has(String(id))) requests.set(String(id),active?.tab_id);
      if (Number.isInteger(active?.tab_id)) activeRequestTabs.add(active.tab_id);
    }
    if ([...requests.values()].some(id=>!Number.isInteger(id))) return report("request_tab_unknown", requests.size);

    // Saved-route recovery is the sole exception to the normal rule that an
    // active request must prove its submit completed before another window
    // operation can proceed. It may exclude only the exact request owning the
    // exact tab being reset, and only while that tab is still empty and no UI
    // mutation has started. The held window permit prevents the request from
    // acquiring its composer lease until navigation and readiness proof finish.
    if (allowedRequestId) {
      if (!Number.isInteger(allowedTabId) || requests.get(allowedRequestId) !== allowedTabId) {
        return report("allowed_request_tab_mismatch", requests.size, 1);
      }
      const routeOwnsTab = Object.values(value.routes || {}).some(route =>
        String(route?.inflight_request_id || "") === allowedRequestId &&
        Number(route?.tab_id) === allowedTabId);
      const active = value.activeRequests?.get?.(allowedRequestId);
      if (!routeOwnsTab || Number(active?.tab_id) !== allowedTabId) {
        return report("allowed_request_tab_mismatch", requests.size, 1);
      }
      const current = await readDraftStatus(allowedTabId, allowedRequestId);
      if (current?.ok !== true || current.revision !== 1 ||
          current.composer_present !== true || current.composer_empty !== true ||
          current.mutation_pending !== false || current.submission_confirmed === true ||
          (current.active_request === true && current.active_request_matches !== true)) {
        return report("allowed_request_not_idle", requests.size, 1);
      }
      requests.delete(allowedRequestId);
    }

    const diagnosticTabs = globalThis.__CHAT2API_NATIVE_PAGE_DIAG_TAB_IDS_V1__;
    const idleChatTabs = windows.flatMap(win => (Array.isArray(win.tabs) ? win.tabs : [])
      .filter(tab => Number.isInteger(tab?.id)
        && !diagnosticTabs?.has?.(tab.id)
        && tab.status === "complete"
        && isChatGpt(tab.url || tab.pendingUrl || "")
        && !activeRequestTabs.has(tab.id)));
    const idleProofs = await Promise.all(idleChatTabs.map(async tab => ({
      tab,
      draft: await readVerifiedStandbyDraft(tab.id),
    })));
    for (const {tab,draft} of idleProofs) {
      const id = tab.id;
      const coordinator = globalThis.__CHAT2API_COMPOSER_WINDOW_COORDINATOR_V1__;
      const empty = draft?.ok === true && draft.revision === 1
        && draft.composer_present === true && draft.composer_empty === true
        && draft.standby_ready === true && draft.active_request !== true
        && draft.mutation_pending !== true;
      if (empty) {
        state.dirtyStandbyTabs.delete(id);
        state.uncertainDirtyStandbyTabs.delete(id);
        state.replenishableDirtyStandbyTabs.delete(id);
        state.protectedDirtyStandbyTabs.delete(id);
        await coordinator?.clearDirtyComposer?.(id);
        continue;
      }
      // Any failed/dirty composer proof revokes the cached ready state so
      // request admission cannot race this window-operation safety check.
      state.runtimeDocumentEpoch.set(id, {});
      state.runtimeReadyTabs.delete(id);
      state.runtimeRetryAfter.delete(id);
      if (draft?.ok === true && draft.composer_present === true && draft.composer_empty === false) {
        await coordinator?.markComposerDirty?.(id, "", "pool-window-barrier-composer-not-empty", Number(draft.composer_chars || 0));
        state.dirtyStandbyTabs.add(id);
        state.uncertainDirtyStandbyTabs.delete(id);
        const safeToQuarantine = draft.safe_to_quarantine === true
          && draft.draft_automation_owned === true
          && draft.draft_record_status === "terminal"
          && draft.draft_human_touched !== true
          && draft.mutation_pending !== true
          && draft.active_request !== true;
        if (safeToQuarantine) {
          state.replenishableDirtyStandbyTabs.add(id);
          state.protectedDirtyStandbyTabs.delete(id);
        } else {
          state.protectedDirtyStandbyTabs.add(id);
          state.replenishableDirtyStandbyTabs.delete(id);
        }
      } else {
        await coordinator?.markComposerDirty?.(id, "", "pool-window-barrier-composer-state-unknown", 0);
        state.uncertainDirtyStandbyTabs.add(id);
        state.protectedDirtyStandbyTabs.add(id);
        state.replenishableDirtyStandbyTabs.delete(id);
      }
    }
    const dirtyPresent = [...state.dirtyStandbyTabs].some(id => tabs.has(id));
    const uncertainPresent = [...state.uncertainDirtyStandbyTabs].some(id => tabs.has(id));
    if (dirtyPresent) return report("dirty_composer_present", requests.size);
    if (uncertainPresent) return report("composer_state_unknown", requests.size);
    const checks = await Promise.all([...requests].map(async ([id,tabId])=>{
      const result=await readDraftStatus(tabId,id);
      return result?.ok===true && result.revision===1 && result.safe_to_open===true
        && result.submission_confirmed===true && result.composer_empty===true && result.mutation_pending===false;
    }));
    const failed = checks.filter(ok => !ok).length;
    if (failed) return report("request_submit_proof_missing", requests.size, failed);
    if (state.reservations.size || value.terminalSettlements?.size) return report("reservation_or_terminal_pending", requests.size);
    return report("clear", requests.size);
  }

  function observeLoading(tab) {
    if (!Number.isInteger(tab?.id)) return;
    if (tab.status === "loading") {
      if (!state.runtimeLoadingSince.has(tab.id)) state.runtimeLoadingSince.set(tab.id, Date.now());
    } else state.runtimeLoadingSince.delete(tab.id);
  }

  function stalledLoading(tabId, now = Date.now()) {
    const since = state.runtimeLoadingSince.get(tabId);
    return Number.isFinite(since) && now - since >= STALLED_LOADING_PROBE_MS;
  }

  async function ensureRuntimeCurrent(tabId) {
    return verifyRuntimeAndDraft(tabId, false);
  }

  async function verifyRuntimeAndDraft(tabId, settledLoading) {
    const id = Number(tabId);
    if (!Number.isInteger(id)) throw new Error("Persistent ChatGPT runtime preflight requires a valid tab id");
    state.runtimeChecks += 1;
    if (!state.runtimeDocumentEpoch.has(id)) state.runtimeDocumentEpoch.set(id, {});
    const epoch = state.runtimeDocumentEpoch.get(id);
    const currentEpoch = () => state.runtimeDocumentEpoch.get(id) === epoch;
    const assertCurrentEpoch = () => {
      if (!currentEpoch()) {
        const error = new Error("Window readiness proof belongs to a superseded document");
        error.code = "worker_readiness_epoch_changed";
        throw error;
      }
    };
    try {
      const loadingSince = state.runtimeLoadingSince.get(id);
      if (settledLoading) {
        const proof = globalThis.__CHAT2API_BACKGROUND_RUNTIME_PREFLIGHT_V71__;
        if (typeof proof?.verifySettledLoadingDocument !== "function" ||
            !await proof.verifySettledLoadingDocument(id)) {
          const error = new Error("Chrome loading persists; current settled document not yet verified");
          error.code = "worker_stalled_loading_unverified";
          throw error;
        }
      } else {
        if (typeof ensureContent !== "function" || await ensureContent(id) !== true) {
          const error = new Error("Current Worker runtime proof unavailable");
          error.code = "worker_runtime_preflight_unavailable";
          throw error;
        }
      }
      assertCurrentEpoch();
      const draft=await readVerifiedStandbyDraft(id);
      assertCurrentEpoch();
      if(draft?.ok!==true || draft.revision!==1 || draft.standby_ready!==true) {
        if(draft?.ok===true && draft.composer_present===true && draft.composer_empty===false) {
          state.dirtyStandbyTabs.add(id);
          state.uncertainDirtyStandbyTabs.delete(id);
          const safeToQuarantine = draft.safe_to_quarantine === true
            && draft.draft_automation_owned === true
            && draft.draft_record_status === "terminal"
            && draft.draft_human_touched !== true
            && draft.mutation_pending !== true
            && draft.active_request !== true;
          if (safeToQuarantine) {
            state.replenishableDirtyStandbyTabs.add(id);
            state.protectedDirtyStandbyTabs.delete(id);
          } else {
            state.protectedDirtyStandbyTabs.add(id);
            state.replenishableDirtyStandbyTabs.delete(id);
          }
        } else {
          // A missing or incomplete composer proof is not evidence of an
          // empty profile composer. Keep the page unavailable and block any
          // new ChatGPT surface until a later probe verifies it empty.
          state.uncertainDirtyStandbyTabs.add(id);
          state.protectedDirtyStandbyTabs.add(id);
          state.replenishableDirtyStandbyTabs.delete(id);
        }
        const error=new Error("Persistent ChatGPT composer is not verified empty; standby remains unavailable");
        error.code="worker_standby_draft_unready";
        error.poolDiagnostic = {draft_received: Boolean(draft), draft_ok: draft?.ok === true,
          composer_present: draft?.composer_present === true, composer_empty: draft?.composer_empty === true,
          mutation_pending: draft?.mutation_pending === true, active_request: draft?.active_request === true,
          draft_automation_owned: draft?.draft_automation_owned === true,
          draft_record_status: String(draft?.draft_record_status || "").slice(0, 40),
          draft_human_touched: draft?.draft_human_touched === true,
          safe_to_quarantine: draft?.safe_to_quarantine === true};
        throw error;
      }
      if (settledLoading && state.runtimeLoadingSince.get(id) !== loadingSince)
        throw new Error("ChatGPT document changed during stalled-loading verification");
      state.dirtyStandbyTabs.delete(id);
      state.uncertainDirtyStandbyTabs.delete(id);
      state.replenishableDirtyStandbyTabs.delete(id);
      state.protectedDirtyStandbyTabs.delete(id);
      state.runtimeReadyTabs.set(id, true);
      state.runtimeFailureByTab.delete(id);
      state.runtimeLastPromotionAt = Date.now();
      state.runtimeRetryAfter.delete(id);
      const coordinator = globalThis.__CHAT2API_COMPOSER_WINDOW_COORDINATOR_V1__;
      if (typeof coordinator?.markWindowReady !== "function") {
        throw new Error("Worker-wide composer/window coordinator is unavailable during standby promotion");
      }
      await coordinator.markWindowReady(id);
      return true;
    } catch (error) {
      // A superseded operation may not overwrite the new document’s proof.
      if (!currentEpoch()) throw error;
      state.runtimeReadyTabs.set(id, false);
      state.runtimeFailures += 1;
      const known = ["chatgpt_runtime_preflight_budget","worker_tool_isolation_preflight_failed",
        "worker_standby_draft_unready","worker_stalled_loading_unverified","worker_runtime_preflight_unavailable"];
      const code = known.includes(error?.code) ? error.code : "runtime_unknown_failure";
      const evidence = error?.poolDiagnostic || {};
      const tools = error?.routingDiagnostics?.worker_tool_isolation_preflight_v49 || {};
      const detail = {tab_id:id, code, at_ms:Date.now()};
      for (const field of ["contract_received","marker_ok","modules_ok","draft_received","draft_ok",
        "composer_present","composer_empty","mutation_pending","active_request"]) {
        if (typeof evidence[field] === "boolean") detail[field] = evidence[field];
      }
      if (Array.isArray(evidence.missing_modules)) detail.missing_modules = evidence.missing_modules
        .filter(name => typeof name === "string" && /^[a-z0-9_]{1,80}$/.test(name)).slice(0,32);
      if (code === "worker_tool_isolation_preflight_failed") {
        detail.tool_response_received = tools.received_response === true;
        detail.composer_present = tools.composer_present === true;
        detail.composer_probe = tools.composer_probe || {};
        detail.selected_app_controls = Math.max(0,Number(tools.selected_app_controls)||0);
        detail.unresolved_connection_dialogs = Math.max(0,Number(tools.unresolved_connection_dialogs)||0);
      }
      state.runtimeFailureByTab.set(id, detail);
      throw error;
    }
  }

  async function waitForReady(tabId, timeoutMs = 30000) {
    const deadline = Date.now() + timeoutMs;
    let lastError = null;
    while (Date.now() < deadline) {
      try {
        const tab = await chrome.tabs.get(tabId);
        const url = tab?.url || tab?.pendingUrl || "";
        observeLoading(tab);
        const completedAt = Number(state.runtimePageCompleteAt.get(tabId) || 0);
        const loadingProof = tab.status === "loading" && stalledLoading(tabId) && !tab.pendingUrl;
        if (!isChatGpt(url) || isAuthSurface(url) || (tab.status && tab.status !== "complete" && !loadingProof) ||
            (completedAt && Date.now() - completedAt < DOCUMENT_SETTLE_MS)) {
          await sleep(180);
          continue;
        }
        if (loadingProof) await verifyRuntimeAndDraft(tabId, true);
        else await ensureRuntimeCurrent(tabId);
        return tab;
      } catch (error) { lastError = error; }
      await sleep(220);
    }
    throw lastError || new Error("Timed out waiting for persistent ChatGPT window readiness");
  }

  async function trackLoginProbe(row, adoptable = true) {
    if (!Number.isInteger(row?.window_id) || !Number.isInteger(row?.tab_id)) return;
    await chrome.storage.local.set({
      [LOGIN_PROBE_TAB_KEY]: row.tab_id,
      [LOGIN_PROBE_WINDOW_KEY]: row.window_id,
      [LOGIN_PROBE_ADOPTABLE_KEY]: adoptable === true,
    }).catch(() => {});
  }

  async function createBootstrapSurface(reason = "login-bootstrap", { focused = false, userVisible = false } = {}) {
    const createWindow = globalThis.chat2apiCreateWindowStaggered;
    if (typeof createWindow !== "function") {
      throw new Error("Worker-wide composer/window coordinator is unavailable for login bootstrap");
    }
    const created = await createWindow(
      { url: NEW_CHAT_URL, focused: Boolean(focused), type: "normal" },
      {
        reason: `persistent-window-pool-v132:login-bootstrap:${reason}`,
        trackComposerReady: true,
        beforeCreate: async () => {
          const currentRouter = router();
          if (currentRouter) {
            if (!await composerOpenBarrier(currentRouter)) {
              const error = new Error("Login bootstrap window opening deferred until all existing managed composers are verified empty");
              error.code = "worker_composer_submit_pending";
              throw error;
            }
          } else {
            const existing = await physicalWindows();
            if (existing.length) {
              const error = new Error("Login bootstrap cannot bypass the profile composer/window coordinator while existing ChatGPT windows are present");
              error.code = "worker_composer_submit_pending";
              throw error;
            }
          }
        },
      },
    );
    if (!Number.isInteger(created?.id)) throw new Error("Chrome did not create the ChatGPT login bootstrap window");
    let tab = Array.isArray(created.tabs) ? created.tabs.find(item => Number.isInteger(item?.id)) : null;
    if (!tab) {
      const tabs = await chrome.tabs.query({ windowId: created.id });
      tab = tabs.find(item => Number.isInteger(item?.id)) || null;
    }
    if (!tab?.id) {
      try { await chrome.windows.remove(created.id); } catch (_) {}
      throw new Error("ChatGPT login bootstrap window contains no usable tab");
    }
    const url = tab.url || tab.pendingUrl || NEW_CHAT_URL;
    const row = {
      window_id: created.id,
      tab_id: tab.id,
      url,
      status: String(tab.status || ""),
      routable: isChatGpt(url) && !isAuthSurface(url),
      runtime_ready: false,
      focused: Boolean(focused),
    };
    await trackLoginProbe(row, !userVisible && !focused);
    state.created += 1;
    return row;
  }

  async function ensureLoginSurface({ focused = false, userVisible = false, reason = "login-surface" } = {}) {
    await ensureLoaded();
    const rows = await physicalWindows();
    let row = rows[0] || null;
    const existing = Boolean(row);
    if (!row) {
      row = await createBootstrapSurface(reason, { focused, userVisible });
    } else {
      await trackLoginProbe(row, !userVisible && !focused);
      if (focused || userVisible) {
        try { await chrome.windows.update(row.window_id, { focused: true }); } catch (_) {}
        try { await chrome.tabs.update(row.tab_id, { active: true }); } catch (_) {}
      }
    }
    return { ...row, existing };
  }

  async function createStandby(reason = "persistent-pool-warm") {
    const createWindow = globalThis.chat2apiCreateWindowStaggered;
    if (typeof createWindow !== "function") {
      throw new Error("Worker-wide composer/window coordinator is unavailable for persistent standby creation");
    }
    const created = await createWindow(
      { url: NEW_CHAT_URL, focused: false, type: "normal" },
      { reason: `persistent-window-pool-v132:${reason}`, trackComposerReady: true, deferIfBusy: true, beforeCreate: async () => {
        if (!await composerOpenBarrier(router())) {
          const error = new Error("Worker window opening deferred until all managed composers are empty and request mutation is settled");
          error.code = "worker_composer_submit_pending";
          throw error;
        }
      } },
    );
    if (!Number.isInteger(created?.id)) throw new Error("Chrome did not create a persistent ChatGPT window");
    let tab = Array.isArray(created.tabs) ? created.tabs.find(item => Number.isInteger(item?.id)) : null;
    if (!tab) {
      const tabs = await chrome.tabs.query({ windowId: created.id });
      tab = tabs.find(item => Number.isInteger(item?.id)) || null;
    }
    if (!tab?.id) {
      try { await chrome.windows.remove(created.id); } catch (_) {}
      throw new Error("Persistent ChatGPT window contains no usable tab");
    }
    // Creating a window is not evidence that its page and content scripts are
    // ready. Do not block the pool gate for 30s or delete a slow-loading page.
    // Reconcile will promote this physical slot only after runtime verification.
    state.created += 1;
    if (tab.status === "complete") state.runtimePageCompleteAt.set(tab.id, Date.now());
    return {
      window_id: created.id,
      tab_id: tab.id,
      url: tab.url || tab.pendingUrl || NEW_CHAT_URL,
      routable: true,
      runtime_ready: false,
      status: String(tab.status || "loading"),
    };
  }

  async function closeWindow(windowId) {
    if (!Number.isInteger(Number(windowId))) return false;
    const router = globalThis[ROUTER_KEY];
    // Recheck the *current* owner, not just the snapshot used for selection.
    // A standby can become a routed tab while a prior reconcile awaits Chrome.
    if (busyWindowIds(router).has(Number(windowId)) ||
        routeByWindow(router).has(Number(windowId))) return false;
    try {
      await chrome.windows.remove(Number(windowId));
      state.closed += 1;
      return true;
    } catch (_) { return false; }
  }

  async function protectedWindowIds() {
    const ids = new Set();
    const stored = await chrome.storage.local.get({ [INIT_TAB_KEY]: null }).catch(() => ({}));
    if (Number.isInteger(stored?.[INIT_TAB_KEY])) {
      try {
        const tab = await chrome.tabs.get(stored[INIT_TAB_KEY]);
        if (Number.isInteger(tab?.windowId)) ids.add(tab.windowId);
      } catch (_) {}
    }
    const snapshot = await loginSnapshot();
    if (Number.isInteger(snapshot?.window_id)) ids.add(snapshot.window_id);
    return ids;
  }

  async function validateIdleRuntime(value, rows, reason = "runtime-ready-standby-v152") {
    const preflight = globalThis.__CHAT2API_BACKGROUND_RUNTIME_PREFLIGHT_V71__;
    if (!preflight || typeof ensureContent !== "function") {
      return { rows, checked: 0, failed: 0, closed: 0, deferred: 0, skipped: true, skip_reason: "runtime_preflight_unavailable" };
    }
    const now = Date.now();
    const activePhysicalWindows = busyWindowIds(value);
    // Verify every idle managed ChatGPT page, including route-owned pages.
    // A browser restart clears the in-memory runtime-ready cache, but a stale
    // route tab can still be loading the shared profile draft in the background.
    const pending = rows.filter(row =>
      row.routable && row.runtime_ready !== true && !activePhysicalWindows.has(row.window_id)
    );
    // Chrome's 'loading' state and the first seconds after 'complete' are
    // normal navigation, not runtime corruption. The v71 preflight may reload
    // a tab, so it must never run during this transient page-load interval.
    const candidates = pending.filter(row => (row.status === "complete" ||
      (row.status === "loading" && stalledLoading(row.tab_id, now))) &&
      now - Number(state.runtimePageCompleteAt.get(row.tab_id) || 0) >= DOCUMENT_SETTLE_MS &&
      now >= Number(state.runtimeRetryAfter.get(row.tab_id) || 0));
    const deferred = pending.length - candidates.length;
    state.runtimeDeferredChecks += deferred;
    if (!candidates.length) {
      return { rows, checked: 0, failed: 0, closed: 0, deferred, skipped: false };
    }

    const results = await Promise.all(candidates.map(async row => {
      if (!state.runtimeDocumentEpoch.has(row.tab_id)) state.runtimeDocumentEpoch.set(row.tab_id, {});
      const epoch = state.runtimeDocumentEpoch.get(row.tab_id);
      try {
        if (row.status === "loading") await verifyRuntimeAndDraft(row.tab_id, true);
        else await ensureRuntimeCurrent(row.tab_id);
        return { row, epoch, ok: true };
      } catch (error) {
        return { row, epoch, ok: false, error: String(error?.message || error || "runtime-unavailable") };
      }
    }));

    let failed = 0;
    for (const result of results) {
      const row = result.row;
      if (state.runtimeDocumentEpoch.get(row.tab_id) !== result.epoch) continue;
      if (result.ok) continue;
      failed += 1;
      state.runtimeLastFailure = {tab_id: row.tab_id, window_id: row.window_id,
        reason: String(result.error || "runtime-unavailable").slice(0, 400), at_ms: Date.now()};
      state.runtimeRetryAfter.set(row.tab_id, Date.now() + RUNTIME_RETRY_COOLDOWN_MS);
      // Runtime failure is not a physical-window retirement signal. Preserve
      // the existing page, mark it unready and retry after cooldown; otherwise
      // a slow Windows browser loops through close/create before it can load.
    }
    // Async result rows are evidence only. The current pool record is the
    // single terminal authority, including invalidations during the batch.
    const current = rows.map(row => ({...row, runtime_ready: state.runtimeReadyTabs.get(row.tab_id) === true}));
    return { rows: current, checked: candidates.length, failed, closed: 0,
      deferred, skipped: false, reason };
  }

  function requiredWindowTotal(target, unavailable, occupied, compact = false) {
    const baseline = normalizeTarget(target) || 0;
    if (!baseline) return 0;
    if (compact) return Math.min(1, baseline);
    // N is the complete physical window total, including active and route-leased windows.
    // Count the union of route-owned and reserved physical windows; never add N+1.
    const unavailableCount = Math.max(0, Number(unavailable) || 0);
    const occupiedCount = Math.max(0, Number(occupied) || 0);
    return Math.max(baseline, unavailableCount, occupiedCount);
  }

  function snapshotFrom(rows, value, auth, isDisabled) {
    const target = normalizeTarget(state.target) || 0;
    const ready = auth?.ready === true;
    const explicitLogout = auth?.explicit_logout === true;
    const assigned = routeByWindow(value);
    const busy = busyWindowIds(value);
    const physicalIds = new Set(rows.map(row => row.window_id));
    // Ignore stale reservation/route IDs that no longer identify an open physical window.
    const physicalBusyIds = new Set([...busy].filter(id => physicalIds.has(id)));
    const physicalBusyCount = physicalBusyIds.size;
    // Dirty composer tabs remain physically present but unavailable. Only
    // terminal automation-owned residue may be cleared; other residue blocks the profile.
    const dirtyIds = new Set(rows
      .filter(row => state.dirtyStandbyTabs.has(row.tab_id))
      .map(row => row.window_id));
    const quarantinedIds = new Set(rows
      .filter(row => state.replenishableDirtyStandbyTabs.has(row.tab_id))
      .map(row => row.window_id));
    const protectedDirtyIds = new Set(rows
      .filter(row => state.protectedDirtyStandbyTabs.has(row.tab_id))
      .map(row => row.window_id));
    const routableRows = rows.filter(row => row.routable);
    const unroutableRows = rows.filter(row => !row.routable);
    const runtimeReadyRows = routableRows.filter(row => row.runtime_ready === true);
    const routedRows = routableRows.filter(row => assigned.has(row.window_id));
    // Route-owned idle windows and active reservations are both unavailable to
    // another request; use their physical union rather than counting either alone.
    const unavailableIds = new Set([
      ...routedRows.map(row => row.window_id),
      ...physicalBusyIds,
      ...dirtyIds,
    ]);
    const unavailableCount = unavailableIds.size;
    const standby = standbyRows(rows, value);
    const inUse = routedRows.filter(row => busy.has(row.window_id)).length;
    const leased = routedRows.filter(row => !busy.has(row.window_id)).length;
    const compactStandby = isDisabled || explicitLogout;
    // target is the complete current-window total, including active requests.
    // No N+1 overflow window is created; on release, reconcile back to N.
    const effective = requiredWindowTotal(target, unavailableCount, physicalBusyCount, compactStandby);
    const expectedReady = target && !compactStandby
      ? Math.max(0, effective - unavailableCount) : 0;
    return {
      version: 132,
      revision: 132,
      policy: state.policy,
      target,
      configured_target: target,
      effective_target: effective,
      target_reached: Boolean(target && !compactStandby
        && rows.length >= effective && standby.length >= expectedReady)
        || Boolean(target && compactStandby && rows.length <= effective),
      baseline_total: target,
      required_total: effective,
      required_idle: expectedReady,
      unavailable_physical_total: unavailableCount,
      busy_physical_total: physicalBusyCount,
      quarantined_physical_total: quarantinedIds.size,
      protected_dirty_physical_total: protectedDirtyIds.size,
      quarantined_dirty_standby_tabs: state.replenishableDirtyStandbyTabs.size,
      protected_dirty_standby_tabs: state.protectedDirtyStandbyTabs.size,
      dirty_standby_tabs: state.dirtyStandbyTabs.size,
      total: rows.length,
      routable_total: routableRows.length,
      unroutable_total: unroutableRows.length,
      runtime_ready_total: runtimeReadyRows.length,
      runtime_stale_total: routableRows.filter(row => row.runtime_ready !== true).length,
      runtime_loading_total: rows.filter(row => row.status !== "complete" && row.runtime_ready !== true).length,
      runtime_stalled_loading_total: rows.filter(row => row.status === "loading" && row.runtime_ready !== true && stalledLoading(row.tab_id)).length,
      runtime_deferred_checks: state.runtimeDeferredChecks,
      runtime_last_failure: state.runtimeLastFailure,
      runtime_failure_details: rows.filter(row => row.runtime_ready !== true)
        .map(row => state.runtimeFailureByTab.get(row.tab_id)).filter(Boolean).slice(0,MAX_TARGET),
      runtime_last_promotion_at_ms: state.runtimeLastPromotionAt,
      runtime_retry_pending_total: rows.filter(row => Number(state.runtimeRetryAfter.get(row.tab_id) || 0) > Date.now()).length,
      active: inUse,
      leased,
      idle: standby.length,
      own: rows.length,
      warm: standby.length,
      standby: standby.length,
      // Stable physical identities allow v58 to reserve the *same* ready slot
      // just once, even if the API request has not reached Chrome yet.
      verified_ready_window_ids: standby.map(row => row.window_id),
      routed: routedRows.length,
      idle_routed: leased,
      all_chatgpt_windows: rows.length,
      standby_semantics_revision: STANDBY_SEMANTICS_REVISION,
      standby_excludes_routed_windows: true,
      transient_login_state_preserves_standby_target: true,
      login_bootstrap_single_surface: true,
      login_bootstrap_authority: "persistent-window-pool-v132",
      online_integrity_interval_ms: ONLINE_INTEGRITY_INTERVAL_MS,
      online_integrity_bound_online_only: true,
      online_integrity_single_authority: true,
      online_integrity_checks: state.onlineIntegrityChecks,
      online_integrity_eligible: state.onlineIntegrityEligible,
      online_integrity_last_check_at: state.onlineIntegrityLastCheckAt || null,
      online_integrity_last_reason: state.onlineIntegrityLastReason || "",
      route_idle_lease_ms: 5 * 1000,
      runtime_ready_standby: true,
      runtime_preflight_checks: state.runtimeChecks,
      runtime_preflight_failures: state.runtimeFailures,
      login_state: String(auth?.state || "unknown"),
      login_composer_ready: auth?.composer_ready === true,
      login_ready: ready,
      login_explicit_logout: explicitLogout,
      worker_disabled: isDisabled,
      warming: Boolean(target && ready && !isDisabled
        && (rows.length < effective || standby.length < expectedReady)),
      excess: Math.max(0, rows.length - effective),
      reserved: state.reservations.size,
      source: state.source,
      created_total: state.created,
      reused_total: state.reused,
      closed_total: state.closed,
      persistent_window_pool: true,
      prewarmed_windows: true,
      speculative_windows: false,
      logical_route_authority: "conversation-routing-v30",
      route_window_authority: "conversation-routing-v30+persistent-pool-v132",
      window_decision_authority: "persistent-window-pool-v132",
      observed_at: new Date().toISOString(),
      last_result: state.lastResult,
    };
  }

  async function snapshot() {
    await ensureLoaded();
    const value = await routerReady();
    const [rows, auth, isDisabled] = await Promise.all([
      physicalWindows(),
      loginStatus().catch(() => ({ state: "unknown", composer_ready: false, ready: false, explicit_logout: false })),
      disabled(),
    ]);
    return snapshotFrom(rows, value, auth, isDisabled);
  }

  async function shrinkStandby(value, rows, target, reason) {
    let current = rows.slice();
    const protectedIds = await protectedWindowIds();
    let candidates = standbyRows(current, value)
      .sort((left, right) => Number(protectedIds.has(left.window_id)) - Number(protectedIds.has(right.window_id)));
    let excess = Math.max(0, candidates.length - target);
    let closed = 0;
    for (const row of candidates) {
      if (excess <= 0) break;
      if (protectedIds.has(row.window_id)) continue;
      if (await closeWindow(row.window_id)) {
        current = current.filter(item => item.window_id !== row.window_id);
        state.runtimeReadyTabs.delete(row.tab_id);
        excess -= 1;
        closed += 1;
      }
    }
    return { rows: current, closed, deferred: Math.max(0, excess), reason };
  }

  async function reconcileNow(reason = "scheduled") {
    await ensureLoaded();
    const value = await routerReady();
    const target = normalizeTarget(state.target);
    const isDisabled = await disabled();
    const auth = await loginStatus().catch(() => ({ state: "unknown", composer_ready: false, ready: false, explicit_logout: false }));
    const ready = auth.ready === true;
    let rows = await physicalWindows();

    let runtimeValidation = { checked: 0, failed: 0, closed: 0, skipped: true,
      skip_reason: !target ? "unconfigured" : isDisabled ? "worker_disabled" : "login_not_ready" };
    if (target && ready && !isDisabled) {
      runtimeValidation = await validateIdleRuntime(value, rows, reason);
      rows = runtimeValidation.rows;
    }

    if (!target) {
      state.lastResult = {
        ok: true,
        reason,
        target: null,
        action: "unconfigured",
        login_state: auth.state,
        login_composer_ready: auth.composer_ready,
        login_explicit_logout: auth.explicit_logout,
        runtime_validation: runtimeValidation,
        at: Date.now(),
      };
      return snapshotFrom(rows, value, auth, isDisabled);
    }

    // Only an explicit login_required signal (or the worker master switch) may
    // compact configured standby capacity. Transient checking/unknown/composer
    // detection gaps pause warming but must never destroy already-warm capacity.
    const compactStandby = isDisabled || auth.explicit_logout === true;
    // Count only routes that actually own one of the verified physical
    // windows. Number(null) becomes 0 in legacy route maps, which must NOT
    // count as an occupied window and accidentally shrink a healthy spare.
    const physicalIds = new Set(rows.map(row => row.window_id));
    const physicalBusyIds = new Set([...busyWindowIds(value)].filter(id => physicalIds.has(id)));
    const routedIds = new Set([...routeByWindow(value).keys()].filter(id => physicalIds.has(id)));
    const dirtyIds = new Set(rows
      .filter(row => state.dirtyStandbyTabs.has(row.tab_id))
      .map(row => row.window_id));
    const unavailableIds = new Set([...routedIds, ...physicalBusyIds, ...dirtyIds]);
    const busyCount = physicalBusyIds.size;
    const routedCount = routedIds.size;
    const unavailableCount = unavailableIds.size;
    const requiredTotal = requiredWindowTotal(target, unavailableCount, busyCount, compactStandby);
    // Only unused, unassigned windows may be shrunk. Routes and active work
    // belong to the conversation router; a pool reconciliation never kills them.
    const idleTarget = Math.max(0, requiredTotal - unavailableCount);
    const standbyTarget = compactStandby ? Math.min(1, target) : idleTarget;
    const reduced = await shrinkStandby(value, rows, standbyTarget, reason);
    rows = reduced.rows;

    let opened = 0;
    let lastError = "";
    let bootstrapOpened = false;
    let composerDeferred = false;

    // Break the zero-window login deadlock with exactly one pool-owned ChatGPT
    // surface. A later reconcile may warm the remaining target only after the
    // login detector confirms ready+composer on this bootstrap surface.
    if (!isDisabled && rows.length === 0) {
      try {
        const bootstrap = await ensureLoginSurface({
          focused: false,
          userVisible: false,
          reason: `reconcile:${reason}`,
        });
        rows.push({ ...bootstrap });
        opened += bootstrap.existing ? 0 : 1;
        bootstrapOpened = true;
      } catch (error) {
        lastError = String(error?.message || error);
      }
    }

    if (bootstrapOpened) {
      state.lastResult = {
        ok: true,
        reason,
        target,
        standby_target: standbyTarget,
        required_total: requiredTotal,
        standby_before_or_after_total: standbyRows(rows, value).length,
        total_windows: rows.length,
        routed_windows: routeByWindow(value).size,
        standby_semantics_revision: STANDBY_SEMANTICS_REVISION,
        transient_login_state_preserves_standby_target: true,
        login_state: auth.state,
        login_composer_ready: auth.composer_ready,
        login_ready: ready,
        login_explicit_logout: auth.explicit_logout,
        runtime_validation: runtimeValidation,
        opened,
        closed: reduced.closed,
        deferred: reduced.deferred,
        pending_reason: "login_bootstrap",
        error: "",
        at: Date.now(),
      };
      scheduleReconcile("login-bootstrap-follow-up", 1200);
      return snapshotFrom(rows, value, auth, isDisabled);
    }

    if (ready && !isDisabled && !lastError) {
      while (rows.length < requiredTotal && rows.length < MAX_PHYSICAL_WINDOWS) {
        try {
          if (!await composerOpenBarrier(value)) {
            composerDeferred = true;
            break;
          }
          const row = await createStandby(reason);
          rows.push(row);
          opened += 1;
        } catch (error) {
          if(error?.code==="worker_composer_submit_pending") composerDeferred=true;
          else lastError = String(error?.message || error);
          break;
        }
      }
      if (opened) scheduleReconcile("new-window-loading", DOCUMENT_SETTLE_MS + 250);
      if (composerDeferred) {
        state.composerOpenDeferrals++;
        scheduleReconcile("composer-submit-pending", 1500);
      }
    }

    const currentStandby = standbyRows(rows, value).length;
    const pendingReason = isDisabled
      ? "worker_disabled"
      : (auth.explicit_logout
          ? "login_required"
          : (lastError
              ? "window_open_failed"
              : (!ready
                  ? "login_not_ready"
                  : (composerDeferred ? (state.composerOpenBarrierDiagnostic?.reason || "composer_submit_pending") : reduced.deferred ? "protected_standby" : ""))));
    state.lastResult = {
      ok: !lastError,
      reason,
      target,
      standby_target: standbyTarget,
      required_total: requiredTotal,
      standby_before_or_after_total: currentStandby,
      total_windows: rows.length,
      routed_windows: routeByWindow(value).size,
      standby_semantics_revision: STANDBY_SEMANTICS_REVISION,
      transient_login_state_preserves_standby_target: true,
      login_state: auth.state,
      login_composer_ready: auth.composer_ready,
      login_ready: ready,
      login_explicit_logout: auth.explicit_logout,
      runtime_validation: runtimeValidation,
      opened,
      closed: reduced.closed,
      deferred: reduced.deferred,
      pending_reason: pendingReason,
      composer_open_deferrals: state.composerOpenDeferrals,
      composer_open_barrier: state.composerOpenBarrierDiagnostic,
      dirty_standby_tabs: state.dirtyStandbyTabs.size,
      quarantined_dirty_standby_tabs: state.replenishableDirtyStandbyTabs.size,
      protected_dirty_standby_tabs: state.protectedDirtyStandbyTabs.size,
      error: lastError,
      at: Date.now(),
    };
    return snapshotFrom(rows, value, auth, isDisabled);
  }

  function livePoolDiagnostics(result) {
    const validation = result.last_result?.runtime_validation || {};
    const count = value => Math.max(0, Number(value) || 0);
    const loading = count(result.runtime_loading_total);
    const stalled = count(result.runtime_stalled_loading_total);
    const ready = count(result.runtime_ready_total);
    const retry = count(result.runtime_retry_pending_total);
    let reason = "ready";
    if (result.worker_disabled) reason = "worker_disabled";
    else if (!result.login_ready) reason = "login_not_ready";
    else if (validation.skip_reason === "runtime_preflight_unavailable") reason = validation.skip_reason;
    else if (result.last_result?.pending_reason) reason = result.last_result.pending_reason;
    else if (result.target_reached === true && count(result.quarantined_physical_total)) reason = "ready_with_quarantined_standby";
    else if (result.target_reached === true && count(result.protected_dirty_physical_total)) reason = "ready_with_protected_dirty_standby";
    else if (result.target_reached !== true && count(result.protected_dirty_physical_total)) reason = "protected_dirty_standby";
    else if (result.target_reached !== true) reason = retry ? "runtime_retry_cooldown"
      : stalled ? "stalled_loading" : loading ? "document_loading"
      : count(result.total) < count(result.required_total) ? "warming" : "runtime_unverified";
    return {
      observed_at: result.observed_at,
      target: count(result.target),
      total: count(result.total),
      idle: count(result.standby),
      ready, loading, stalled, retry,
      quarantined_physical_total: count(result.quarantined_physical_total),
      protected_dirty_physical_total: count(result.protected_dirty_physical_total),
      quarantined_dirty_standby_tabs: count(result.quarantined_dirty_standby_tabs),
      protected_dirty_standby_tabs: count(result.protected_dirty_standby_tabs),
      dirty_standby_tabs: count(result.dirty_standby_tabs),
      preflight_checks: count(result.runtime_preflight_checks),
      preflight_failures: count(result.runtime_preflight_failures),
      deferred_checks: count(result.runtime_deferred_checks),
      online_integrity_checks: count(result.online_integrity_checks),
      last_promotion_at_ms: result.runtime_last_promotion_at_ms || null,
      failure_details: Array.isArray(result.runtime_failure_details) ? result.runtime_failure_details.slice(0,MAX_TARGET) : [],
      composer_open_barrier: result.last_result?.composer_open_barrier || null,
      reason,
    };
  }

  async function reconcile(reason = "scheduled") {
    if (state.reconcilePromise) return state.reconcilePromise;
    const task = serial(() => reconcileNow(reason)).then(result => {
      // The v132 physical-window owner publishes *verified* admission evidence.
      // Browser loading surfaces and completed leased routes are not ready.
      // v58 remains the ONLY server FIFO admission owner and consumes this
      // snapshot; this reporter cannot allocate requests or close windows.
      if (typeof trySendSocket === "function" && result?.target) {
        Promise.resolve(trySendSocket({
          type: "extension.status",
          metadata: {
            worker_pool_admission_revision: 224,
            worker_pool_ready_windows: Math.max(0, Number(result.standby || 0)),
            worker_pool_active_windows: Math.max(0, Number(result.active || 0)),
            worker_pool_ready_window_ids: Array.isArray(result.verified_ready_window_ids)
              ? result.verified_ready_window_ids.slice(0, MAX_TARGET) : [],
            worker_pool_baseline_total: Math.max(0, Number(result.target || 0)),
            worker_pool_login_ready: result.login_ready === true && result.worker_disabled !== true,
            worker_pool_capacity_observed_at: String(result.observed_at || ""),
            // Separate fresh telemetry from the last command result. Do not
            // change scheduler admission fields or expose document URLs/drafts.
            reserve_window_live_diagnostics: livePoolDiagnostics(result),
          },
        })).catch(() => {});
      }
      return result;
    }).finally(() => {
      if (state.reconcilePromise === task) state.reconcilePromise = null;
    });
    state.reconcilePromise = task;
    return task;
  }

  function scheduleReconcile(reason = "scheduled", delay = 120) {
    if (state.reconcileTimer) clearTimeout(state.reconcileTimer);
    state.reconcileTimer = setTimeout(() => {
      state.reconcileTimer = null;
      reconcile(reason).catch(() => {});
    }, Math.max(0, Number(delay || 0)));
  }

  async function workerOnlineEligibility() {
    const stored = await chrome.storage.local.get({ serverUrl: "", clientId: "", clientToken: "", socketState: "disconnected" }).catch(() => ({}));
    const bound = Boolean(String(stored?.serverUrl || "").trim() && String(stored?.clientId || "").trim() && String(stored?.clientToken || "").trim());
    const online = String(stored?.socketState || "") === "connected";
    return { bound, online, eligible: bound && online };
  }

  async function onlineIntegrityTick(reason = "online-integrity-15s") {
    const eligibility = await workerOnlineEligibility();
    state.onlineIntegrityChecks += 1;
    state.onlineIntegrityEligible = eligibility.eligible;
    state.onlineIntegrityLastCheckAt = Date.now();
    state.onlineIntegrityLastReason = String(reason || "online-integrity-15s").slice(0, 80);
    if (!eligibility.eligible) return { ok: true, skipped: true, ...eligibility };
    const result = await reconcile(reason);
    return { ok: true, skipped: false, ...eligibility, result };
  }

  function ensureOnlineIntegrityWatchdog() {
    if (state.onlineIntegrityTimer) return;
    state.onlineIntegrityTimer = setInterval(() => {
      onlineIntegrityTick("online-integrity-15s").catch(() => {});
    }, ONLINE_INTEGRITY_INTERVAL_MS);
  }

  async function setTarget(requestedTarget, source = "explicit") {
    const target = normalizeTarget(requestedTarget);
    if (!target) throw new Error("Persistent standby target must be an integer between 1 and 32");
    await ensureLoaded();
    state.target = target;
    state.source = String(source || "explicit").slice(0, 40);
    await persistTarget();
    scheduleReconcile("target-updated", 0);
    const value = await routerReady();
    const [rows, auth, isDisabled] = await Promise.all([
      physicalWindows(),
      loginStatus().catch(() => ({ state: "unknown", composer_ready: false, ready: false, explicit_logout: false })),
      disabled(),
    ]);
    return { ok: true, target, source: state.source, snapshot: snapshotFrom(rows, value, auth, isDisabled) };
  }

  function serial(task) {
    const next = state.gate.catch(() => {}).then(task);
    state.gate = next.catch(() => {});
    return next;
  }

  async function ownsTab(tabId) {
    const id = Number(tabId);
    if (!Number.isInteger(id)) return false;
    await ensureLoaded();
    // The pool itself enumerates the physical ChatGPT windows it can lease.
    // Only tabs in a configured pool count; an ordinary ChatGPT page outside
    // the Worker's window target remains an unowned native assistant surface.
    if (!normalizeTarget(state.target)) return false;
    const rows = await physicalWindows().catch(() => []);
    return rows.some(row => Number(row?.tab_id) === id);
  }

  async function routeLiveTab(route) {
    if (!Number.isInteger(route?.tab_id)) return null;
    try {
      const tab = await chrome.tabs.get(route.tab_id);
      const url = tab?.url || tab?.pendingUrl || "";
      return isChatGpt(url) && !isAuthSurface(url) ? tab : null;
    } catch (_) { return null; }
  }

  async function navigateSlot(row, route) {
    const desired = route?.conversation_url && isChatGpt(route.conversation_url) ? route.conversation_url : NEW_CHAT_URL;
    let tab = await chrome.tabs.get(row.tab_id);
    const current = tab?.url || tab?.pendingUrl || "";
    if (current !== desired) {
      const withPermit = globalThis.chat2apiWithComposerWindowPermit;
      if (typeof withPermit !== "function") throw new Error("Worker-wide composer/window coordinator is unavailable");
      return withPermit("persistent-pool-tab-navigation", async ({ registerPendingWindow }) => {
        if (!await composerOpenBarrier(router())) {
          const error = new Error("Pool navigation deferred until every managed composer is verified empty");
          error.code = "worker_composer_submit_pending";
          throw error;
        }
        tab = await chrome.tabs.update(row.tab_id, { url: desired, active: true });
        if (!await registerPendingWindow(row.tab_id, row.window_id, "persistent-pool-tab-navigation")) {
          throw new Error("Pool navigation could not register its composer-empty verification lease");
        }
        const ready = await waitForReady(row.tab_id);
        await ensureRuntimeCurrent(row.tab_id);
        return await chrome.tabs.get(row.tab_id).catch(() => ready.tab);
      });
    } else if (tab.status === "complete") {
      try { tab = await chrome.tabs.update(row.tab_id, { active: true }); } catch (_) {}
    }
    // Do not re-navigate the same URL while status=loading: that resets the
    // page load and can prevent Windows Chrome from ever reaching 'complete'.
    return waitForReady(row.tab_id);
  }

  async function applyRoutingTarget(message) {
    const target = normalizeTarget(message?.routing?.worker_window_limit);
    if (!target) return;
    const source = String(message?.routing?.worker_window_limit_source || "server").slice(0, 40);
    await ensureLoaded();
    if (state.target === target && state.source === source) return;
    state.target = target;
    state.source = source;
    await persistTarget();
    scheduleReconcile("routing-config", 250);
  }

  async function claimSlotForRequest(message) {
    const key = routingKey(message);
    if (!key) return null;
    await ensureLoaded();
    const target = normalizeTarget(state.target);
    if (!target || await disabled()) return null;
    if (!await loginReady().catch(() => false)) return null;
    const claimedId = Number(message?.routing?.worker_verified_spare_window_claim);
    const hasServerClaim = Number.isSafeInteger(claimedId) && claimedId > 0;

    return serial(async () => {
      const value = await routerReady();
      if (!value) return null;
      const route = value.routes[key] || (value.routes[key] = freshRoute(key));
      let existing = await routeLiveTab(route);
      const activeRouteRequestId = String(route.inflight_request_id || "");
      const incomingRequestId = String(message?.request_id || "");
      if (existing && activeRouteRequestId && activeRouteRequestId !== incomingRequestId) {
        const busy = new Error("Leased ChatGPT window is still owned by another active request");
        busy.code = "worker_request_window_busy";
        busy.retry_after_ms = 1000;
        throw busy;
      }
      if (existing && hasServerClaim && existing.windowId !== claimedId) {
        const conflict = new Error("Request window differs from its server-reserved physical standby");
        conflict.code = "worker_verified_window_claim_conflict";
        conflict.retry_after_ms = 1000;
        throw conflict;
      }
      if (existing && activeRouteRequestId) {
        // Never run a reload-capable runtime preflight on a route that already
        // owns an active request. It may be writing its prompt or generating.
        // The same request may reuse its tab, but only waits for an in-flight
        // navigation to finish; a different request was rejected above.
        if (existing.status && existing.status !== "complete") {
          existing = await waitForReady(existing.id, 12000);
        }
      } else if (existing) {
        const claimEpoch=state.runtimeDocumentEpoch.get(existing.id);
        try {
          const completedAt = Number(state.runtimePageCompleteAt.get(existing.id) || 0);
          if ((existing.status && existing.status !== "complete") ||
              (completedAt && Date.now() - completedAt < DOCUMENT_SETTLE_MS)) {
            existing = await waitForReady(existing.id, 12000);
          }
          else {
            await ensureRuntimeCurrent(existing.id);
            existing = await chrome.tabs.get(existing.id);
          }
        } catch (error) {
          // A leased route remains owned by its API key even when the browser
          // is slow or its runtime preflight temporarily fails. A failed probe
          // cannot close the tab and destroy an in-progress ChatGPT navigation.
          // Claim failure cannot publish a competing readiness terminal.
          // The verifier owns its terminal; a superseded claim is evidence only.
          if(state.runtimeDocumentEpoch.get(existing.id)===claimEpoch && state.runtimeReadyTabs.get(existing.id)!==true)
            state.runtimeRetryAfter.set(existing.id, Date.now() + RUNTIME_RETRY_COOLDOWN_MS);
          const unavailable = new Error("Leased ChatGPT page is still loading or its Worker runtime is not ready");
          unavailable.code = "worker_window_runtime_pending";
          unavailable.retry_after_ms = RUNTIME_RETRY_COOLDOWN_MS;
          unavailable.cause = error;
          throw unavailable;
        }
      }
      if (existing) {
        // Once a standby is assigned to an API key the conversation router owns
        // the physical window. Its five-second idle-close grace must never be cleared
        // by the standby pool. The inner router will clear/re-arm that lease when
        // the same key starts/completes another request.
        route.window_owned = true;
        route.last_active_at = Date.now();
        route.persistent_pool_revision = 132;
        state.reservations.set(key, existing.windowId);
        await persistRoutes(value);
        state.reused += 1;
        return { key, window_id: existing.windowId, tab_id: existing.id, strategy: "reuse-leased-route-v152" };
      }

      route.window_id = null;
      route.tab_id = null;
      route.window_owned = true;
      route.close_after = null;

      let physical = await physicalWindows();
      const runtimeValidation = await validateIdleRuntime(value, physical, "request-admission-v152");
      let rows = runtimeValidation.rows;
      const activePhysicalWindows = busyWindowIds(value);
      const unverifiedIdleWindows = rows.filter(row =>
        row.routable && row.runtime_ready !== true && !activePhysicalWindows.has(row.window_id)
      );
      if (unverifiedIdleWindows.length) {
        const pending = new Error("A managed ChatGPT window is still loading or has not passed the composer-empty proof");
        pending.code = "worker_window_runtime_pending";
        pending.retry_after_ms = 1500;
        throw pending;
      }
      const readySlots = standbyRows(rows, value);
      let slot = hasServerClaim
        ? readySlots.find(row => row.window_id === claimedId) || null
        : readySlots[0] || null;
      let strategy = "claim-standby-v152";
      if (hasServerClaim && !slot) {
        const stale = new Error(`Reserved Chrome window ${claimedId} is no longer verified standby`);
        stale.code = "worker_verified_window_claim_stale";
        stale.retry_after_ms = 1000;
        scheduleReconcile("stale-server-window-claim-v225", 0);
        throw stale;
      }

      if (!slot && unassignedWindowRows(rows, value).length) {
        // An existing loading window occupies the physical slot. Never open
        // another one just because the first has not finished loading.
        const pending = new Error("ChatGPT standby window is still loading");
        pending.code = "worker_window_runtime_pending";
        pending.retry_after_ms = 1500;
        throw pending;
      }
      if (!slot) {
        // Request admission may only claim one of the configured N physical windows.
        // Reconciliation owns creation; admission must never create an N+1 overflow window.
        scheduleReconcile("request-window-not-ready-v153", 0);
        const error = new Error(`No ready window within configured total (target=${target})`);
        error.code = "worker_persistent_window_pool_exhausted";
        error.retry_after_ms = 350;
        throw error;
      }

      const tab = await navigateSlot(slot, route);
      route.window_id = slot.window_id;
      route.tab_id = tab.id;
      route.window_owned = true;
      route.close_after = null;
      route.last_active_at = Date.now();
      route.persistent_pool_revision = 132;
      state.reservations.set(key, slot.window_id);
      await chrome.storage.local.set({ boundTabId: tab.id, autoBind: false, modelsUpdatedAt: 0 }).catch(() => {});
      await persistRoutes(value);
      return { key, window_id: slot.window_id, tab_id: tab.id, strategy };
    });
  }

  const baseResolver = globalThis.resolveTargetTabForRequest;
  if (typeof baseResolver === "function" && !baseResolver.__chat2apiPersistentPoolV132) {
    const wrappedResolver = async message => {
      await applyRoutingTarget(message);
      const assignment = await claimSlotForRequest(message);
      try {
        return await baseResolver(message);
      } finally {
        if (assignment?.key) state.reservations.delete(assignment.key);
        // Reconcile the configured total, counting active and route-owned windows.
        // Never manufacture an extra spare outside the configured window count.
        scheduleReconcile("post-admission-window-count-v153", 250);
      }
    };
    wrappedResolver.__chat2apiPersistentPoolV132 = true;
    globalThis.resolveTargetTabForRequest = wrappedResolver;
  }

  function applyIdleDraftState(id, message) {
    // This Worker has no manual drafts. Confirmed dirty and unknown composer
    // observations both revoke admission and block new profile surfaces.
    if (message.dirty === true || message.dirty === null || message.standby_ready === false) {
      state.runtimeDocumentEpoch.set(id, {});
      state.runtimeReadyTabs.delete(id);
    }
    if (message.dirty === true) {
      state.dirtyStandbyTabs.add(id);
      state.uncertainDirtyStandbyTabs.delete(id);
      state.protectedDirtyStandbyTabs.add(id);
      state.replenishableDirtyStandbyTabs.delete(id);
      state.runtimeRetryAfter.delete(id);
    } else if (message.dirty === false) {
      state.dirtyStandbyTabs.delete(id);
      state.uncertainDirtyStandbyTabs.delete(id);
      state.protectedDirtyStandbyTabs.delete(id);
      state.replenishableDirtyStandbyTabs.delete(id);
      state.runtimeRetryAfter.delete(id);
    } else {
      state.uncertainDirtyStandbyTabs.add(id);
      state.protectedDirtyStandbyTabs.add(id);
      state.replenishableDirtyStandbyTabs.delete(id);
    }
    // An unknown observation cannot erase an already confirmed draft.
  }

  chrome.runtime.onMessage.addListener((message,sender) => {
    if(message?.type==="chat2api.draft.pool-state" && Number.isInteger(sender?.tab?.id)){
      const id=sender.tab.id;
      // A non-pool/manual tab must not poison the Worker pool's readiness.
      ownsTab(id).then(owned=>{
        if(!owned)return;
        applyIdleDraftState(id, message);
        const coordinator = globalThis.__CHAT2API_COMPOSER_WINDOW_COORDINATOR_V1__;
        if (message.dirty === true || message.dirty === null || message.standby_ready === false) {
          coordinator?.markComposerDirty?.(id, "", message.dirty === true
            ? "content-reported-composer-not-empty" : "content-reported-composer-state-unknown",
            Number(message.composer_chars || 0)).catch?.(() => {});
        } else if (message.dirty === false) {
          coordinator?.clearDirtyComposer?.(id).catch?.(() => {});
        }
        scheduleReconcile("composer-state-changed",350);
      }).catch(()=>{});
      return false;
    }
    if (message?.type !== "chat2api.event") return false;
    const type = String(message?.event?.type || "");
    if (TERMINAL_TYPES.has(type)) scheduleReconcile(`terminal:${type}`, 180);
    if (type==="chat.diagnostics" && message.event.diagnostics?.submission_confirmed===true)
      scheduleReconcile("composer-submit-confirmed",350);
    return false;
  });

  chrome.windows.onCreated.addListener(() => scheduleReconcile("window-created", 500));
  chrome.windows.onRemoved.addListener(() => scheduleReconcile("window-removed", 250));
  chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
    const id = Number(tabId);
    if (changeInfo.url || changeInfo.status === "loading") {
      state.runtimeDocumentEpoch.set(id, {});
      state.dirtyStandbyTabs.delete(id);
      state.uncertainDirtyStandbyTabs.delete(id);
      state.replenishableDirtyStandbyTabs.delete(id);
      state.protectedDirtyStandbyTabs.delete(id);
      state.runtimeReadyTabs.delete(id);
      state.runtimePageCompleteAt.delete(id);
      state.runtimeLoadingSince.delete(id);
      if (changeInfo.status === "loading") state.runtimeLoadingSince.set(id, Date.now());
      state.runtimeRetryAfter.delete(id);
      state.runtimeFailureByTab.delete(id);
    }
    if (changeInfo.status === "complete") {
      state.runtimeDocumentEpoch.set(id, {});
      state.runtimeLoadingSince.delete(id);
      state.runtimeReadyTabs.delete(id);
      state.runtimePageCompleteAt.set(id, Date.now());
      state.runtimeRetryAfter.delete(id);
      state.runtimeFailureByTab.delete(id);
      scheduleReconcile("tab-document-settled", DOCUMENT_SETTLE_MS + 100);
    } else if (changeInfo.url) {
      scheduleReconcile("tab-navigation", DOCUMENT_SETTLE_MS + 100);
    }
  });
  chrome.tabs.onRemoved.addListener(tabId => {
    state.runtimeReadyTabs.delete(Number(tabId));
    state.dirtyStandbyTabs.delete(Number(tabId));
    state.uncertainDirtyStandbyTabs.delete(Number(tabId));
    state.replenishableDirtyStandbyTabs.delete(Number(tabId));
    state.protectedDirtyStandbyTabs.delete(Number(tabId));
    state.runtimePageCompleteAt.delete(Number(tabId));
    state.runtimeDocumentEpoch.delete(Number(tabId));
    state.runtimeLoadingSince.delete(Number(tabId));
    state.runtimeFailureByTab.delete(Number(tabId));
    state.runtimeRetryAfter.delete(Number(tabId));
  });

  chrome.storage.onChanged.addListener((changes, areaName) => {
    if (areaName !== "local") return;
    if (changes[DISABLED_KEY] || changes[LOGIN_STATE_KEY] || changes[LOGIN_COMPOSER_KEY] || changes[INIT_TAB_KEY]) {
      scheduleReconcile("state-change", 200);
    }
    if (ONLINE_BINDING_KEYS.some(key => Boolean(changes[key]))) {
      const becameOnline = changes.socketState?.newValue === "connected";
      onlineIntegrityTick(becameOnline ? "worker-online-immediate" : "worker-binding-state-change").catch(() => {});
    }
    const legacy = changes[LEGACY_LIMIT_STORAGE_KEY]?.newValue;
    const legacyTarget = normalizeTarget(legacy?.limit);
    if (legacyTarget && legacyTarget !== state.target) {
      state.target = legacyTarget;
      state.source = String(legacy?.source || "legacy-limit-sync").slice(0, 40);
      persistTarget().then(() => scheduleReconcile("legacy-limit-sync", 0)).catch(() => {});
    }
  });

  chrome.alarms.onAlarm.addListener(alarm => {
    if (alarm?.name === REPAIR_ALARM) reconcile("repair-alarm").catch(() => {});
  });
  chrome.alarms.create(REPAIR_ALARM, { periodInMinutes: 1 }).catch?.(() => {});

  state.setTarget = setTarget;
  state.reconcile = reconcile;
  state.composerOpenBarrier = composerOpenBarrier;
  state.ownsTab = ownsTab;
  state.snapshot = snapshot;
  state.claimSlotForRequest = claimSlotForRequest;
  state.scheduleReconcile = scheduleReconcile;
  state.standbyRows = standbyRows;
  state.loginStatus = loginStatus;
  state.ensureLoginSurface = ensureLoginSurface;
  state.workerOnlineEligibility = workerOnlineEligibility;
  state.onlineIntegrityTick = onlineIntegrityTick;

  ensureOnlineIntegrityWatchdog();
  ensureLoaded().then(() => onlineIntegrityTick("startup-immediate")).catch(() => {});
})();
