(() => {
  const KEY = "__CHAT2API_WINDOW_OBSERVER_V90__";
  if (globalThis[KEY]) return;

  const ROUTER_KEY = "__CHAT2API_CONVERSATION_ROUTING_V1__";
  const POOL_KEY = "__CHAT2API_PERSISTENT_WINDOW_POOL_V132__";
  const STORAGE_KEY = "chat2apiWindowObserverV90";
  const CLOSED_LIMIT = 80;
  const REPORT_DELAY_MS = 80;

  const state = {
    revision: 90,
    policy: "observe-only-single-route-authority-v90",
    nextWindowNo: 1,
    active: new Map(),
    closed: [],
    assignments: new Map(),
    loaded: false,
    reportTimer: null,
    reportInFlight: null,
    lastSignature: "",
  };
  globalThis[KEY] = state;
  globalThis.chat2apiWindowObserverV90 = state;
  globalThis.__CHAT2API_WINDOW_MANAGER_V88__ = state;
  globalThis.chat2apiWindowManagerV88 = state;

  function iso(ms) {
    if (!Number.isFinite(Number(ms)) || Number(ms) <= 0) return null;
    try { return new Date(Number(ms)).toISOString(); } catch (_) { return null; }
  }

  function isChatGpt(value = "") {
    try {
      return ["chatgpt.com", "www.chatgpt.com", "chat.openai.com"].includes(new URL(value).hostname);
    } catch (_) { return false; }
  }

  function poolState() {
    const value = globalThis[POOL_KEY];
    return value && Number(value.version || 0) >= 132 ? value : null;
  }

  function authorityMetadata() {
    const pool = poolState();
    return {
      decision_authority: false,
      logical_route_authority: "conversation-routing-v30",
      window_decision_authority: pool ? "persistent-window-pool-v132" : "conversation-routing-v30",
      persistent_window_pool: Boolean(pool),
      persistent_window_pool_revision: pool ? 132 : null,
      persistent_window_target: pool ? (Number(pool.target || 0) || null) : null,
      standby_semantics_revision: pool ? 152 : null,
      standby_excludes_routed_windows: Boolean(pool),
      prewarmed_windows: Boolean(pool),
      speculative_windows: false,
    };
  }

  function serializable(record) {
    return {
      window_no: Number(record?.window_no || 0),
      window_id: Number(record?.window_id),
      tab_id: Number.isInteger(record?.tab_id) ? record.tab_id : null,
      opened_at_ms: Number(record?.opened_at_ms || 0),
      opened_at: record?.opened_at || iso(record?.opened_at_ms),
      status: String(record?.status || "ready"),
      request_id: record?.request_id || null,
      route_key: record?.route_key || null,
      lease_until_ms: Number(record?.lease_until_ms || 0),
      source: record?.source || "standby-observer-v152",
      ready_at_ms: Number(record?.ready_at_ms || 0),
      last_seen_at_ms: Number(record?.last_seen_at_ms || 0),
      closed_at_ms: Number(record?.closed_at_ms || 0),
      closed_at: record?.closed_at || null,
      screenshot_data_url: record?.screenshot_data_url || null,
      screenshot_at_ms: Number(record?.screenshot_at_ms || 0),
      screenshot_at: record?.screenshot_at || null,
      screenshot_error: record?.screenshot_error || null,
      close_reason: record?.close_reason || null,
    };
  }

  async function load() {
    if (state.loaded) return;
    state.loaded = true;
    const stored = await chrome.storage.local.get({ [STORAGE_KEY]: null }).catch(() => ({}));
    const value = stored?.[STORAGE_KEY];
    state.nextWindowNo = Math.max(1, Number(value?.next_window_no || 1));
    state.closed = Array.isArray(value?.closed) ? value.closed.slice(0, CLOSED_LIMIT) : [];
  }

  async function persist() {
    await load();
    await chrome.storage.local.set({
      [STORAGE_KEY]: {
        revision: 90,
        next_window_no: state.nextWindowNo,
        active: [...state.active.values()].map(serializable),
        closed: state.closed.slice(0, CLOSED_LIMIT).map(serializable),
        updated_at_ms: Date.now(),
      },
    }).catch(() => {});
  }

  function recordFor(windowId, tabId, source = {}) {
    if (!Number.isInteger(windowId)) return null;
    let record = state.active.get(windowId) || null;
    if (!record) {
      const opened = Number(source.opened_at_ms || Date.now());
      record = {
        window_no: state.nextWindowNo++,
        window_id: windowId,
        tab_id: Number.isInteger(tabId) ? tabId : null,
        opened_at_ms: opened,
        opened_at: iso(opened),
        status: source.status || "ready",
        request_id: source.request_id || null,
        route_key: source.route_key || null,
        lease_until_ms: Number(source.lease_until_ms || 0),
        source: source.source || "standby-observer-v152",
        ready_at_ms: Number(source.ready_at_ms || 0),
        last_seen_at_ms: Date.now(),
        screenshot_data_url: null,
        screenshot_at_ms: 0,
        screenshot_at: null,
        screenshot_error: null,
      };
      state.active.set(windowId, record);
    }
    if (Number.isInteger(tabId)) record.tab_id = tabId;
    if (source.source) record.source = source.source;
    record.status = source.status || record.status;
    if (Object.prototype.hasOwnProperty.call(source, "request_id")) record.request_id = source.request_id;
    if (Object.prototype.hasOwnProperty.call(source, "route_key")) record.route_key = source.route_key;
    if (Object.prototype.hasOwnProperty.call(source, "lease_until_ms")) record.lease_until_ms = Number(source.lease_until_ms || 0);
    record.last_seen_at_ms = Date.now();
    return record;
  }

  function markClosed(windowId, reason = "chrome-window-removed") {
    const record = state.active.get(Number(windowId));
    if (!record) return;
    state.active.delete(Number(windowId));
    const closedAt = Date.now();
    state.closed = [{
      ...serializable(record),
      status: "closed",
      closed_at_ms: closedAt,
      closed_at: iso(closedAt),
      close_reason: reason,
    }, ...state.closed.filter(row => Number(row.window_id) !== Number(windowId))].slice(0, CLOSED_LIMIT);
  }

  async function liveRoutes() {
    await load();
    const routes = globalThis[ROUTER_KEY]?.routes || {};
    const routeByWindow = new Map();
    for (const [key, route] of Object.entries(routes)) {
      if (Number.isInteger(route?.window_id)) routeByWindow.set(route.window_id, {key, route});
    }

    // Every physical ChatGPT window is observed, but only windows with no route
    // assignment are standby capacity. A completed route stays leased to its API
    // key for five minutes and therefore never appears as "可接待" standby.
    const physical = await chrome.windows.getAll({ populate: true }).catch(() => []);
    const seen = new Set();
    for (const win of physical) {
      const windowId = Number(win?.id);
      if (!Number.isInteger(windowId)) continue;
      const diagnostic=globalThis.__CHAT2API_NATIVE_PAGE_DIAG_TAB_IDS_V1__;
      const tab = (win.tabs || []).find(item => Number.isInteger(item?.id)
        && !diagnostic?.has?.(item.id) && isChatGpt(item.url || item.pendingUrl || ""));
      if (!tab) continue;
      seen.add(windowId);
      const routed = routeByWindow.get(windowId);
      const route = routed?.route || null;
      const inflight = String(route?.inflight_request_id || "");
      const leaseUntil = Number(route?.close_after || 0);
      // A Chrome window merely existing is not proof it is usable.
      // Reuse v132's preflight result instead of declaring every unassigned
      // loading/new page "可接待" before its content script is ready.
      const pool = poolState();
      const verifiedReady = !tab.pendingUrl && pool?.runtimeReadyTabs?.get(tab.id) === true;
      const standbyStatus = verifiedReady ? "ready" : tab.status === "complete" ? "runtime_pending" : "loading";
      recordFor(windowId, tab.id, {
        source: routed ? "route-observer-v152" : "standby-observer-v152",
        route_key: routed?.key || null,
        request_id: inflight || null,
        lease_until_ms: routed ? leaseUntil : 0,
        status: routed ? (inflight ? "in_use" : "leased")
          : standbyStatus,
        opened_at_ms: Number(route?.window_opened_at_ms || route?.last_active_at || state.active.get(windowId)?.opened_at_ms || Date.now()),
      });
    }

    for (const windowId of [...state.active.keys()]) {
      if (!seen.has(windowId)) markClosed(windowId, "window-not-live-or-not-chatgpt");
    }
    await persist();
    return [...state.active.values()].map(serializable);
  }

  function snapshot() {
    const active = [...state.active.values()].map(serializable).sort((a, b) => a.window_no - b.window_no);
    return {
      revision: 90,
      policy: state.policy,
      ...authorityMetadata(),
      fifo_claims: 0,
      new_window_fallbacks: 0,
      standby_count: active.filter(row => row.source === "standby-observer-v152" && row.status === "ready" && !row.route_key).length,
      leased_count: active.filter(row => row.status === "leased").length,
      in_use_count: active.filter(row => row.status === "in_use").length,
      active,
      closed: state.closed.slice(0, CLOSED_LIMIT).map(serializable),
      updated_at_ms: Date.now(),
    };
  }

  async function report(force = false) {
    if (state.reportInFlight) return state.reportInFlight;
    state.reportInFlight = (async () => {
      await liveRoutes();
      const value = snapshot();
      const signature = JSON.stringify(value.active.map(row => [
        row.window_no, row.window_id, row.tab_id, row.status, row.request_id,
        row.route_key, row.lease_until_ms, row.source,
      ]));
      if (!force && signature === state.lastSignature) return value;
      state.lastSignature = signature;
      if (typeof trySendSocket === "function") {
        await trySendSocket({
          type: "extension.status",
          metadata: {
            window_manager_v88: value,
            window_manager_v90: value,
            window_manager_revision: 90,
            window_selection_policy: state.policy,
            logical_route_authority: value.logical_route_authority,
            window_decision_authority: value.window_decision_authority,
            persistent_window_pool: value.persistent_window_pool,
            persistent_window_pool_revision: value.persistent_window_pool_revision,
            persistent_window_target: value.persistent_window_target,
            standby_window_count: value.standby_count,
            leased_route_window_count: value.leased_count,
            prewarmed_windows: value.prewarmed_windows,
            speculative_windows: false,
          },
        }).catch(() => false);
      }
      return value;
    })().finally(() => { state.reportInFlight = null; });
    return state.reportInFlight;
  }

  function scheduleReport(delay = REPORT_DELAY_MS, force = false) {
    clearTimeout(state.reportTimer);
    state.reportTimer = setTimeout(() => {
      state.reportTimer = null;
      report(force).catch(() => {});
    }, Math.max(0, delay));
  }

  async function capture(windowId) {
    await liveRoutes();
    const record = state.active.get(Number(windowId));
    if (!record) throw new Error("Unknown active Worker route window");
    try {
      const dataUrl = await chrome.tabs.captureVisibleTab(Number(windowId), { format: "jpeg", quality: 55 });
      record.screenshot_data_url = String(dataUrl || "");
      record.screenshot_at_ms = Date.now();
      record.screenshot_at = iso(record.screenshot_at_ms);
      record.screenshot_error = null;
      await persist();
      scheduleReport(0, true);
      return { ok: true, window_id: Number(windowId), screenshot_at_ms: record.screenshot_at_ms };
    } catch (error) {
      record.screenshot_error = String(error?.message || error);
      await persist();
      throw error;
    }
  }

  state.reconcile = liveRoutes;
  state.snapshot = snapshot;
  state.report = report;
  state.capture = capture;

  const baseHandleServerMessage = globalThis.handleServerMessage;
  if (typeof baseHandleServerMessage === "function") {
    globalThis.handleServerMessage = async function handleWindowObserverControl(message) {
      if (message?.type === "window.manager.refresh") {
        await report(true);
        return undefined;
      }
      if (message?.type !== "window.manager.capture") return baseHandleServerMessage(message);
      try {
        const data = await capture(Number(message.window_id));
        await trySendSocket?.({ type: "window.manager.result", control_id: String(message.control_id || ""), ok: true, data });
      } catch (error) {
        await trySendSocket?.({ type: "window.manager.result", control_id: String(message.control_id || ""), ok: false, error: String(error?.message || error) });
      }
      return undefined;
    };
  }

  chrome.runtime.onMessage.addListener(message => {
    if (message?.type !== "chat2api.event") return false;
    const event = message.event || {};
    const requestId = String(event.request_id || "");
    if (!requestId) return false;
    const terminalSuccess = ["chat.completed", "image.completed"].includes(event.type);
    const terminalFailure = ["chat.error", "chat.cancelled", "image.error", "image.cancelled"].includes(event.type);
    const routes = globalThis[ROUTER_KEY]?.routes || {};
    for (const [key, route] of Object.entries(routes)) {
      if (route?.inflight_request_id !== requestId && !state.assignments.has(requestId)) continue;
      const terminal = terminalSuccess || terminalFailure;
      const record = recordFor(route.window_id, route.tab_id, {
        source: "route-observer-v152",
        route_key: key,
        request_id: terminal ? null : requestId,
        lease_until_ms: terminalSuccess ? Date.now() + 5 * 60 * 1000 : Number(route?.close_after || 0),
        status: terminalSuccess ? "leased" : terminalFailure ? "leased" : "in_use",
      });
      if (record) state.assignments.set(requestId, { window_id: record.window_id, tab_id: record.tab_id, route_key: key });
      break;
    }
    if (terminalSuccess || terminalFailure) {
      setTimeout(() => state.assignments.delete(requestId), 5000);
      setTimeout(() => scheduleReport(0, true), 420);
    } else {
      scheduleReport(0);
    }
    return false;
  });

  chrome.windows.onRemoved.addListener(windowId => {
    markClosed(Number(windowId));
    persist().catch(() => {});
    scheduleReport(0, true);
  });
  chrome.windows.onCreated.addListener(() => scheduleReport(120, true));
  chrome.tabs.onUpdated.addListener((_tabId, changeInfo) => {
    if (changeInfo.url || changeInfo.status === "complete") scheduleReport(120, true);
  });

  load().then(() => report(true)).catch(() => {});
})();
