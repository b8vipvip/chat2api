(() => {
  const KEY = "__CHAT2API_WINDOW_OBSERVER_V90__";
  if (globalThis[KEY]) return;

  const ROUTER_KEY = "__CHAT2API_CONVERSATION_ROUTING_V1__";
  const POOL_KEY = "__CHAT2API_PERSISTENT_WINDOW_POOL_V132__";
  const STORAGE_KEY = "chat2apiWindowObserverV90";
  const CLOSED_LIMIT = 80;
  const REPORT_DELAY_MS = 80;
  const pendingInventories = new Set();
  let inventorySequence = 0;
  let lastAppliedInventory = 0;

  const state = {
    revision: 90,
    policy: "observe-only-single-route-authority-v90",
    nextWindowNo: 1,
    active: new Map(),
    untracked: new Map(),
    closed: [],
    events: [],
    eventSeq: 1,
    assignments: new Map(),
    loaded: false,
    reportTimer: null,
    reportInFlight: null,
    lastSignature: "",
    inventoryVerifiedAtMs: 0,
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
      last_terminal_request_id: record?.last_terminal_request_id || null,
      last_rotation_reason: record?.last_rotation_reason || null,
      close_after_ms: Number(record?.close_after_ms || 0),
    };
  }

  async function load() {
    if (state.loaded) return;
    state.loaded = true;
    const stored = await chrome.storage.local.get({ [STORAGE_KEY]: null }).catch(() => ({}));
    const value = stored?.[STORAGE_KEY];
    state.nextWindowNo = Math.max(1, Number(value?.next_window_no || 1));
    state.closed = Array.isArray(value?.closed) ? value.closed.slice(0, CLOSED_LIMIT) : [];
    state.active = new Map((Array.isArray(value?.active) ? value.active : [])
      .filter(row => Number.isInteger(Number(row?.window_id)))
      .map(row => [Number(row.window_id), {...row, window_id:Number(row.window_id)}]));
    state.untracked = new Map((Array.isArray(value?.untracked) ? value.untracked : [])
      .filter(row => Number.isInteger(row?.window_id) && !state.active.has(row.window_id))
      .map(row => [row.window_id, row]));
    state.events = Array.isArray(value?.events) ? value.events.slice(0, 120) : [];
    state.eventSeq = Math.max(1, ...state.events.map(row => Number(row?.sequence || 0) + 1));
  }

  async function persist() {
    await load();
    await chrome.storage.local.set({
      [STORAGE_KEY]: {
        revision: 90,
        next_window_no: state.nextWindowNo,
        active: [...state.active.values()].map(serializable),
        untracked: [...state.untracked.values()].map(serializable),
        closed: state.closed.slice(0, CLOSED_LIMIT).map(serializable),
        events: state.events.slice(0, 120),
        updated_at_ms: Date.now(),
      },
    }).catch(() => {});
  }

  function recordEvent(type, record, reason = null) {
    if (!record || !Number.isInteger(Number(record.window_id))) return;
    const event = {
      sequence: state.eventSeq++,
      at_ms: Date.now(),
      type: String(type || "state").slice(0, 32),
      window_no: Number(record.window_no || 0),
      window_id: Number(record.window_id),
      tab_id: Number.isInteger(record.tab_id) ? record.tab_id : null,
      request_id: record.request_id || record.last_terminal_request_id || requestIdFromRouteKey(record.route_key) || null,
      route_key: record.route_key || null,
      status: String(record.status || "").slice(0, 32),
      source: String(record.source || "").slice(0, 80),
      close_after_ms: Number(record.close_after_ms || 0),
      close_reason: reason || record.close_reason || null,
    };
    state.events = [event, ...state.events].slice(0, 120);
  }

  function requestIdFromRouteKey(value) {
    const key = String(value || "");
    const marker = "::request::";
    const at = key.lastIndexOf(marker);
    return at >= 0 ? key.slice(at + marker.length).slice(0, 160) || null : null;
  }

  function recordFor(windowId, tabId, source = {}, observed = false) {
    if (!Number.isInteger(windowId)) return null;
    const untracked = state.untracked.get(windowId);
    let record = state.active.get(windowId) || untracked || null;
    if (untracked && observed) {
      state.untracked.delete(windowId);
      state.active.set(windowId, untracked);
    }
    // Residual request events are not evidence that a removed Chrome window
    // reopened. Only a subsequent inventory may reintroduce that ID.
    if (!observed && !record && state.closed.some(row => row.window_id === windowId)) return null;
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
        last_terminal_request_id: source.last_terminal_request_id || null,
        last_rotation_reason: source.last_rotation_reason || null,
        close_after_ms: Number(source.close_after_ms || 0),
        close_reason: source.close_reason || null,
      };
      state.active.set(windowId, record);
      recordEvent("created", record);
    }
    if (Number.isInteger(tabId)) record.tab_id = tabId;
    if (source.source) record.source = source.source;
    record.status = source.status || record.status;
    if (Object.prototype.hasOwnProperty.call(source, "request_id")) record.request_id = source.request_id;
    if (Object.prototype.hasOwnProperty.call(source, "route_key")) record.route_key = source.route_key;
    if (Object.prototype.hasOwnProperty.call(source, "lease_until_ms")) record.lease_until_ms = Number(source.lease_until_ms || 0);
    if (Object.prototype.hasOwnProperty.call(source, "last_terminal_request_id")) record.last_terminal_request_id = source.last_terminal_request_id || null;
    if (Object.prototype.hasOwnProperty.call(source, "last_rotation_reason")) record.last_rotation_reason = source.last_rotation_reason || null;
    if (Object.prototype.hasOwnProperty.call(source, "close_after_ms")) record.close_after_ms = Number(source.close_after_ms || 0);
    if (Object.prototype.hasOwnProperty.call(source, "close_reason")) record.close_reason = source.close_reason || null;
    record.last_seen_at_ms = Date.now();
    return record;
  }

  function markClosed(windowId, reason = "chrome-window-removed") {
    const record = state.active.get(Number(windowId)) || state.untracked.get(Number(windowId));
    if (!record) return;
    state.active.delete(Number(windowId));
    state.untracked.delete(Number(windowId));
    const closedAt = Date.now();
    const requestId = record.request_id || record.last_terminal_request_id || requestIdFromRouteKey(record.route_key);
    const leaseUntil = Number(record.lease_until_ms || 0);
    const expectedTerminalRetirement = Boolean(requestId && leaseUntil > 0 && leaseUntil <= closedAt + 1000);
    const closeReason = record.close_reason || (
      record.status === "in_use" && requestId
        ? "unexpected-window-removal-during-active-request"
        : expectedTerminalRetirement
          ? "request-scoped-window-retired-after-terminal"
          : requestId
            ? "request-scoped-window-removed-before-lease-expiry"
            : String(reason || "chrome-window-removed")
    );
    const closedRecord = {
      ...record,
      request_id: requestId,
      last_terminal_request_id: record.last_terminal_request_id || requestId,
    };
    recordEvent("removed", closedRecord, closeReason);
    state.closed = [{
      ...serializable(closedRecord),
      status: "closed",
      request_id: requestId || null,
      closed_at_ms: closedAt,
      closed_at: iso(closedAt),
      close_reason: closeReason,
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
    // assignment are standby capacity. A completed route remains route-owned during
    // its five-second idle-close grace and therefore never appears as "可接待" standby.
    const sampledAt = Date.now();
    const sequence = ++inventorySequence;
    const removedSinceRequest = new Set();
    pendingInventories.add(removedSinceRequest);
    let physical;
    try {
      physical = await chrome.windows.getAll({ populate: true }).catch(() => null);
    } finally {
      pendingInventories.delete(removedSinceRequest);
    }
    // An unavailable or incomplete listing is not evidence of window removal.
    // Keep the last known observations until we have a complete inventory again.
    if (sequence < lastAppliedInventory || !Array.isArray(physical)
        || physical.some(win => !Number.isInteger(win?.id) || !Array.isArray(win.tabs))) {
      return [...state.active.values()].map(serializable);
    }
    lastAppliedInventory = sequence;
    const seen = new Set();
    for (const win of physical) {
      const windowId = win.id;
      // A Chrome removal event is newer than any result already in flight.
      if (removedSinceRequest.has(windowId)) continue;
      seen.add(windowId);
      const diagnostic=globalThis.__CHAT2API_NATIVE_PAGE_DIAG_TAB_IDS_V1__;
      const tab = (win.tabs || []).find(item => Number.isInteger(item?.id)
        && !diagnostic?.has?.(item.id) && isChatGpt(item.url || item.pendingUrl || ""));
      if (!tab) {
        // The Chrome window still exists; it is only outside the tracked set.
        // Do not publish it as available or infer a physical removal.
        const record = state.active.get(windowId);
        if (record) {
          state.active.delete(windowId);
          state.untracked.set(windowId, record);
        }
        continue;
      }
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
        last_terminal_request_id: route?.last_terminal_request_id || requestIdFromRouteKey(routed?.key),
        last_rotation_reason: route?.last_rotation_reason || null,
        close_after_ms: leaseUntil,
        close_reason: route?.close_reason || (route?.last_rotation_reason ? "route-terminal:" + String(route.last_rotation_reason).slice(0, 120) : null),
        lease_until_ms: routed ? leaseUntil : 0,
        status: routed ? (inflight ? "in_use" : "leased")
          : standbyStatus,
        opened_at_ms: Number(route?.window_opened_at_ms || route?.last_active_at || state.active.get(windowId)?.opened_at_ms || Date.now()),
      }, true);
    }

    for (const windowId of [...state.active.keys(), ...state.untracked.keys()]) {
      if (!seen.has(windowId)) {
        const record = state.active.get(windowId) || state.untracked.get(windowId);
        const reason = record?.close_reason || (
          record?.status === "in_use" && record?.request_id
            ? "window-missing-after-service-worker-restart-during-active-request"
            : Number(record?.close_after_ms || 0) > 0 && Number(record.close_after_ms) <= Date.now()
              ? "idle-route-close-after-service-worker-restart"
              : "window-missing-after-service-worker-restart"
        );
        markClosed(windowId, reason);
      }
    }
    // Persisted observations are historical until this runtime checks Chrome.
    state.inventoryVerifiedAtMs = sampledAt;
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
      events: state.events.slice(0, 120),
      inventory_verified_at_ms: state.inventoryVerifiedAtMs,
      updated_at_ms: Date.now(),
    };
  }

  async function report(force = false) {
    if (state.reportInFlight) return state.reportInFlight;
    state.reportInFlight = (async () => {
      await liveRoutes();
      const value = snapshot();
      const signature = JSON.stringify({
        active: value.active.map(row => [
          row.window_no, row.window_id, row.tab_id, row.status, row.request_id,
          row.route_key, row.lease_until_ms, row.source, row.close_reason,
          row.last_terminal_request_id,
        ]),
        events: value.events.slice(0, 20).map(row => [
          row.sequence, row.type, row.window_id, row.request_id, row.close_reason,
        ]),
      });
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

  async function reportFresh() {
    // A report already in flight may have sampled before the pool's runtime
    // promotion. Wait for it to finish; do not coalesce this request into
    // that older inventory. The forced report also renews freshness when
    // the ready identities did not change (e.g. after reconnect).
    if (state.reportInFlight) await state.reportInFlight.catch(() => {});
    return report(true);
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
  state.reportFresh = reportFresh;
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
    const routes = Object.entries(globalThis[ROUTER_KEY]?.routes || {});
    const assignment = state.assignments.get(requestId);
    // Prefer the live owner. A cached assignment is only evidence for the
    // same route/window/tab, never for a route already serving another request.
    const match = routes.find(([, route]) => route?.inflight_request_id === requestId)
      || routes.find(([key, route]) => route && !route.inflight_request_id && (
        assignment ? assignment.route_key === key && assignment.window_id === route.window_id
          && assignment.tab_id === route.tab_id : requestIdFromRouteKey(key) === requestId
      ));
    if (match) {
      const [key, route] = match;
      const terminal = terminalSuccess || terminalFailure;
      const failureCode = String(event?.diagnostics?.route_failure_code
        || event?.diagnostics?.error_code || event?.error_code || "terminal-error").slice(0, 100);
      const terminalReason = terminalFailure
        ? "request-terminal-failure:" + failureCode
        : terminalSuccess ? "request-completed-idle-close"
          : event.type === "chat.cancelled" ? "request-cancelled-idle-close" : null;
      const record = recordFor(route.window_id, route.tab_id, {
        source: "route-observer-v152",
        route_key: key,
        request_id: terminal ? null : requestId,
        last_terminal_request_id: terminal ? requestId : null,
        last_rotation_reason: terminal ? failureCode : null,
        close_reason: terminal ? terminalReason : null,
        close_after_ms: terminalSuccess ? Date.now() + 5 * 1000 : Number(route?.close_after || 0),
        lease_until_ms: terminalSuccess ? Date.now() + 5 * 1000 : Number(route?.close_after || 0),
        status: terminalSuccess ? "leased" : terminalFailure ? "leased" : "in_use",
      });
      if (record) {
        recordEvent("terminal", record, terminalReason);
        state.assignments.set(requestId, { window_id: record.window_id, tab_id: record.tab_id, route_key: key });
      }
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
    for (const pending of pendingInventories) pending.add(Number(windowId));
    const record = state.active.get(Number(windowId));
    const reason = record?.close_reason || (
      record?.status === "in_use" && record?.request_id
        ? "unexpected-window-removal-during-active-request"
        : "chrome-window-removed"
    );
    markClosed(Number(windowId), reason);
    persist().catch(() => {});
    scheduleReport(0, true);
  });
  chrome.windows.onCreated.addListener(() => scheduleReport(120, true));
  chrome.tabs.onUpdated.addListener((_tabId, changeInfo) => {
    if (changeInfo.url || changeInfo.status === "complete") scheduleReport(120, true);
  });

  load().then(() => report(true)).catch(() => {});
})();
