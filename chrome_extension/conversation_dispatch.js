(() => {
  const KEY = "__CHAT2API_CONVERSATION_DISPATCH_V1__";
  if (globalThis[KEY]) return;

  const baseHandleServerMessage = handleServerMessage;
  const baseResolveTargetTab = resolveTargetTab;
  const state = {
    currentTab: null, chain: Promise.resolve(), requestTabs: new Map(),
    pendingChatDispatches: new Map(),
    nativeRequestTabs: new Map(), nativeRequestTabsHydrated: false,
    visibilityFocusLeases: new Map(), visibilityFocusLeasesHydrated: false,
  };
  globalThis[KEY] = state;
  const NATIVE_ROUTE_TTL_MS = 1800000;
  const VISIBILITY_FOCUS_LEASE_STORAGE_KEY = "workerVisibilityFocusLeasesV1";

  async function hydrateVisibilityFocusLeases() {
    if (state.visibilityFocusLeasesHydrated) return;
    state.visibilityFocusLeasesHydrated = true;
    try {
      const stored = await chrome.storage.local.get(VISIBILITY_FOCUS_LEASE_STORAGE_KEY);
      const rows = stored?.[VISIBILITY_FOCUS_LEASE_STORAGE_KEY];
      if (!Array.isArray(rows)) return;
      for (const row of rows) {
        if (!Array.isArray(row) || row.length !== 2) continue;
        const [requestId, lease] = row;
        if (!/^[A-Za-z0-9_-]{8,160}$/.test(String(requestId || ""))
            || !lease || !Number.isInteger(lease.workerWindowId)
            || !Number.isFinite(lease.acquiredAt)) continue;
        state.visibilityFocusLeases.set(String(requestId), {
          workerWindowId: lease.workerWindowId,
          previousWindowId: Number.isInteger(lease.previousWindowId) ? lease.previousWindowId : null,
          acquiredAt: lease.acquiredAt,
        });
      }
    } catch (_) {}
  }

  async function persistVisibilityFocusLeases() {
    try {
      await chrome.storage.local.set({
        [VISIBILITY_FOCUS_LEASE_STORAGE_KEY]: [...state.visibilityFocusLeases.entries()],
      });
    } catch (_) {}
  }

  async function readWorkerPageState(tabId) {
    try {
      const result = await chrome.tabs.sendMessage(tabId, { type: "chat2api.page.visibility" });
      if (typeof result?.visibility_state !== "string") return null;
      return {visibility_state:result.visibility_state,has_focus:result.has_focus===true};
    } catch (_) {
      return null;
    }
  }

  async function restoreVisibilityFocusLease(requestId) {
    await hydrateVisibilityFocusLeases();
    const lease = state.visibilityFocusLeases.get(requestId);
    if (!lease) return false;
    state.visibilityFocusLeases.delete(requestId);
    await persistVisibilityFocusLeases();
    // No previous window means this request did not move foreground focus;
    // release its lease without requiring the windows API at all.
    if (!Number.isInteger(lease.previousWindowId)
        || lease.previousWindowId === lease.workerWindowId) return true;
    const focused = await chrome.windows.getLastFocused({ populate: false }).catch(() => null);
    // Never steal focus back if the user deliberately switched windows while
    // the Worker was generating. Restore only if the leased Worker window is
    // still the foreground window.
    if (focused?.id === lease.workerWindowId) {
      const previous = await chrome.windows.get(lease.previousWindowId).catch(() => null);
      if (previous && previous.state !== "minimized") {
        await chrome.windows.update(previous.id, { focused: true }).catch(() => {});
      }
    }
    return true;
  }

  async function ensureVisibleRoutedTab(tab, requestId, message) {
    let beforeState = await readWorkerPageState(tab.id);
    let before = beforeState?.visibility_state || null;
    if (before === "visible" && beforeState?.has_focus === true) {
      if (requestId) {
        await hydrateVisibilityFocusLeases();
        state.visibilityFocusLeases.set(requestId, {
          workerWindowId:tab.windowId,previousWindowId:null,acquiredAt:Date.now(),
        });
        await persistVisibilityFocusLeases();
      }
      message.__chat2api_worker_page_visibility_before_dispatch = "visible";
      message.__chat2api_worker_page_has_focus_before_dispatch = true;
      message.__chat2api_worker_page_visibility_after_focus = "visible";
      message.__chat2api_worker_page_has_focus_after_focus = true;
      message.__chat2api_worker_visibility_focus_acquired = true;
      message.__chat2api_worker_visibility_restore_pending = false;
      return;
    }
    if (before === "visible" && beforeState?.has_focus !== true) before = "hidden";
    if (before !== "hidden") {
      const window = await chrome.windows.get(tab.windowId).catch(() => null);
      if (window?.state === "minimized" || window?.focused !== true) before = "hidden";
      else {
        const error = new Error("Worker ChatGPT page visibility and focus could not be verified before dispatch");
        error.code = "worker_visibility_unverified";
        error.stage = "route-readiness";
        error.routingDiagnostics = {
          worker_page_visibility_before_dispatch:"unavailable",
          worker_page_has_focus_before_dispatch:false,
          worker_visibility_focus_attempted:false,
        };
        throw error;
      }
    }
    if (!requestId) {
      const error = new Error("Worker visibility focus lease requires an exact request ID");
      error.code = "worker_visibility_request_id_missing";
      error.stage = "route-readiness";
      error.routingDiagnostics = {
        worker_page_visibility_before_dispatch:before,
        worker_visibility_focus_attempted:false,
      };
      throw error;
    }
    const lastFocused = await chrome.windows.getLastFocused({populate:false}).catch(() => null);
    const previousWindowId = Number.isInteger(lastFocused?.id) && lastFocused.id !== tab.windowId
      ? lastFocused.id : null;
    await hydrateVisibilityFocusLeases();
    state.visibilityFocusLeases.set(requestId, {
      workerWindowId:tab.windowId,previousWindowId,acquiredAt:Date.now(),
    });
    await persistVisibilityFocusLeases();
    try {
      // An active tab in a background Chrome window is not enough for ChatGPT's
      // native fetch. Require the exact routed page to be visible and focused.
      await chrome.windows.update(tab.windowId,{state:"normal",focused:true});
      await chrome.tabs.update(tab.id,{active:true});
    } catch (cause) {
      await restoreVisibilityFocusLease(requestId);
      const error = new Error("Worker ChatGPT window could not be brought to the foreground");
      error.code = "worker_visibility_focus_failed";
      error.stage = "route-readiness";
      error.routingDiagnostics = {
        worker_page_visibility_before_dispatch:before,
        worker_page_has_focus_before_dispatch:beforeState?.has_focus===true,
        worker_visibility_focus_attempted:true,
      };
      error.cause = cause;
      throw error;
    }
    let afterState = null;
    const deadline = Date.now()+2500;
    while (Date.now()<deadline) {
      afterState = await readWorkerPageState(tab.id);
      if (afterState?.visibility_state==="visible" && afterState.has_focus===true) {
        message.__chat2api_worker_page_visibility_before_dispatch = before;
        message.__chat2api_worker_page_has_focus_before_dispatch = beforeState?.has_focus===true;
        message.__chat2api_worker_page_visibility_after_focus = afterState.visibility_state;
        message.__chat2api_worker_page_has_focus_after_focus = afterState.has_focus;
        message.__chat2api_worker_visibility_focus_acquired = true;
        message.__chat2api_worker_visibility_restore_pending = Number.isInteger(previousWindowId);
        return;
      }
      await new Promise(resolve=>setTimeout(resolve,100));
    }
    await restoreVisibilityFocusLease(requestId);
    const error = new Error("Worker ChatGPT tab did not become visible and focused after foreground activation; request was not submitted");
    error.code = "worker_tab_visibility_unavailable";
    error.stage = "route-readiness";
    error.routingDiagnostics = {
      worker_page_visibility_before_dispatch:before,
      worker_page_has_focus_before_dispatch:beforeState?.has_focus===true,
      worker_page_visibility_after_focus:afterState?.visibility_state||"unavailable",
      worker_page_has_focus_after_focus:afterState?.has_focus===true,
      worker_visibility_focus_attempted:true,
    };
    throw error;
  }

  // Parallel dispatch can focus B while A owns the composer and B waits
  // for it. Hand focus back only between two live, active Worker tabs.
  async function handOffWorkerFocus(requestId, target, ownsRoute) {
    const ownsComposer = () => {
      const coordinator = globalThis.__CHAT2API_COMPOSER_WINDOW_COORDINATOR_V1__;
      const current = coordinator?.snapshot?.();
      return ownsRoute() && current?.mutation_active === true &&
        current.mutation_tab_id === target.tabId && current.mutation_request_id === requestId &&
        coordinator.mutation?.purpose === "request-compose-submit";
    };
    if (!ownsComposer()) return false;
    const focused = await chrome.windows.getLastFocused({populate:false}).catch(()=>null);
    if (!focused?.focused || focused.state === "minimized" || focused.id === target.windowId) return false;
    const donor = [...state.requestTabs].find(([id,other]) => id !== requestId &&
      other.windowId === focused.id && state.visibilityFocusLeases.get(id)?.workerWindowId === focused.id);
    if (!donor) return false;
    const [id,other] = donor;
    const [from,to,destination] = await Promise.all([
      chrome.tabs.get(other.tabId).catch(()=>null), chrome.tabs.get(target.tabId).catch(()=>null),
      chrome.windows.get(target.windowId).catch(()=>null),
    ]);
    const matches = (tab, route) => tab?.active === true && tab.id === route.tabId &&
      tab.windowId === route.windowId && isChatGptUrl(tab.url || "");
    if (!matches(from,other) || !matches(to,target) || !destination || destination.state === "minimized") return false;
    const current = await chrome.windows.getLastFocused({populate:false}).catch(()=>null);
    if (!current?.focused || current.id !== focused.id || current.state === "minimized" ||
        state.requestTabs.get(id) !== other || state.visibilityFocusLeases.get(id)?.workerWindowId !== focused.id ||
        !ownsComposer()) return false;
    await chrome.windows.update(target.windowId,{focused:true});
    const after = await readWorkerPageState(target.tabId);
    return ownsComposer() && after?.visibility_state === "visible" && after.has_focus === true;
  }

  async function prepareWorkerSubmitVisibility(requestId, senderTabId) {
    const result = await recoverRequestPageVisibility(requestId, senderTabId);
    if (result.reason !== "another-request-holds-worker-visibility-lease") return result;
    const target = state.requestTabs.get(requestId);
    const lease = state.visibilityFocusLeases.get(requestId);
    if (!target || target.tabId !== senderTabId || !lease || lease.workerWindowId !== target.windowId)
      return result;
    const ownsRoute = () => state.requestTabs.get(requestId) === target
      && state.visibilityFocusLeases.get(requestId) === lease;
    return await handOffWorkerFocus(requestId,target,ownsRoute)
      ? {ok:true,reason:"composer-owner-foreground-restored",visibility_state:"visible",has_focus:true}
      : result;
  }

  async function recoverRequestPageVisibility(requestId, senderTabId) {
    await hydrateVisibilityFocusLeases();
    const target = state.requestTabs.get(requestId);
    const lease = state.visibilityFocusLeases.get(requestId);
    if (!target || target.tabId!==senderTabId || !lease || lease.workerWindowId!==target.windowId) {
      return {ok:false,reason:"request-route-or-visibility-lease-not-owned"};
    }
    const ownsRoute = () => state.requestTabs.get(requestId) === target
      && state.visibilityFocusLeases.get(requestId) === lease;
    const competingLease = () => [...state.requestTabs.keys()]
      .some(id => id !== requestId && state.visibilityFocusLeases.has(id));
    if (competingLease()) return {ok:false,reason:"another-request-holds-worker-visibility-lease"};
    const [focused, liveTab] = await Promise.all([
      chrome.windows.getLastFocused({populate:false}).catch(() => null),
      chrome.tabs.get(target.tabId).catch(() => null),
    ]);
    if (!focused || focused.state === "minimized") return {ok:false,reason:"worker-window-minimized-or-unavailable"};
    // getLastFocused still returns a Chrome window when another application
    // owns focus. Never raise a window in that case.
    if (focused.id !== lease.workerWindowId || focused.focused !== true) {
      return {ok:false,reason:"worker-window-no-longer-foreground"};
    }
    if (liveTab?.windowId !== target.windowId || !ownsRoute() || competingLease()) {
      return {ok:false,reason:"request-route-or-visibility-lease-not-owned"};
    }
    await chrome.tabs.update(target.tabId, {active:true});
    // Reselecting an already-active tab can leave a covered page hidden.
    // Recheck focus and ownership immediately before raising its window.
    const currentWindow = await chrome.windows.get(target.windowId).catch(() => null);
    if (currentWindow?.focused !== true || currentWindow.state === "minimized") {
      return {ok:false,reason:"worker-window-no-longer-foreground"};
    }
    if (!ownsRoute() || competingLease()) return {ok:false,reason:"request-no-longer-owns-foreground"};
    await chrome.windows.update(target.windowId, {focused:true});
    const deadline=Date.now()+1500;
    let afterState=null;
    while (Date.now()<deadline) {
      afterState=await readWorkerPageState(target.tabId);
      if (afterState?.visibility_state==="visible" && afterState.has_focus===true) {
        return {ok:true,reason:"worker-tab-reactivated-in-foreground-window",
          visibility_state:afterState.visibility_state,has_focus:afterState.has_focus};
      }
      await new Promise(resolve=>setTimeout(resolve,100));
    }
    return {ok:false,reason:"request-tab-visibility-not-restored",
      visibility_state:afterState?.visibility_state||"unavailable",has_focus:afterState?.has_focus===true};
  }
  const monotonicNow = () => globalThis.performance?.now?.() ?? Date.now();
  const elapsedMs = started => Math.max(0, Math.round((monotonicNow() - started) * 10) / 10);
  const timingValue = value => typeof value === "number" && Number.isFinite(value) && value >= 0
    ? Math.round(value * 10) / 10 : null;
  function recordRouteReallocation(message, started) {
    const previous = timingValue(message.__chat2api_worker_route_reallocation_ms) ?? 0;
    message.__chat2api_worker_route_reallocation_ms = Math.round((previous + elapsedMs(started)) * 10) / 10;
  }

  resolveTargetTab = async function resolveCurrentConversationTarget() {
    if (state.currentTab?.id) {
      const routedId = state.currentTab.id;
      try { return await chrome.tabs.get(routedId); }
      catch (_) {
        // Routed requests must never fall back to an unrelated browser tab.
        // The dispatcher will ask the single router to reallocate pre-ACK.
        throw new Error(`No tab with id: ${routedId}`);
      }
    }
    return baseResolveTargetTab();
  };

  async function withCurrentTab(tab, callback) {
    state.currentTab = tab;
    try { return await callback(); }
    finally { state.currentTab = null; }
  }

  async function resolveRoutedTab(message, { recordReallocation = true } = {}) {
    const resolver = globalThis.resolveTargetTabForRequest;
    const requestId = String(message?.request_id || "");
    // The single conversation router remains the sole allocation owner.
    // Repair a tab that disappears BEFORE content dispatch exactly once;
    // never replay a request that could already have reached the composer.
    let reallocationStarted = null;
    try {
      for (let attempt = 0; attempt < 2; attempt += 1) {
        const tab = typeof resolver === "function"
          ? await resolver(message) : await baseResolveTargetTab();
        if (!tab?.id) throw new Error("Per-key conversation router returned no usable ChatGPT tab");
        const live = await chrome.tabs.get(tab.id).catch(() => null);
        if (live?.id && live.windowId === tab.windowId) {
          await ensureVisibleRoutedTab(live, requestId, message);
          if (requestId) {
            state.requestTabs.set(requestId, { tabId: live.id, windowId: live.windowId });
            if (message?.type === "chat.request") {
              // Restore previous completed routes before the first new dispatch
              // after an MV3 background restart can overwrite local storage.
              await hydrateNativeRequestTabs();
              state.nativeRequestTabs.delete(requestId);
              state.nativeRequestTabs.set(requestId, {
                tabId: live.id, windowId: live.windowId, expiresAt: Date.now() + NATIVE_ROUTE_TTL_MS,
              });
              while (state.nativeRequestTabs.size > 64) {
                state.nativeRequestTabs.delete(state.nativeRequestTabs.keys().next().value);
              }
            }
          }
          await chrome.storage.local.set({
            boundTabId: live.id, autoBind: false, modelsUpdatedAt: 0,
          });
          await persistNativeRequestTabs();
          return live;
        }
        if (attempt === 0 && requestId) {
          reallocationStarted = monotonicNow();
          const router = globalThis.__CHAT2API_CONVERSATION_ROUTING_V1__;
          await router?.failRequest?.(requestId, "tab-closed-before-dispatch-v153");
          continue;
        }
        const error = new Error("Routed ChatGPT tab disappeared before request dispatch");
        error.code = "routed_tab_closed_before_dispatch";
        error.stage = "route-readiness";
        throw error;
      }
      throw new Error("Routed ChatGPT tab was not available");
    } finally {
      if (reallocationStarted !== null && recordReallocation) recordRouteReallocation(message, reallocationStarted);
    }
  }

  function enqueueDispatch(taskFactory) {
    const task = state.chain.then(taskFactory);
    state.chain = task.catch(() => {});
    return task;
  }

  async function hydrateNativeRequestTabs() {
    if (state.nativeRequestTabsHydrated) return;
    state.nativeRequestTabsHydrated = true;
    try {
      const stored = await chrome.storage.local.get("nativeRequestTabsV1");
      const rows = Array.isArray(stored?.nativeRequestTabsV1) ? stored.nativeRequestTabsV1 : [];
      for (const row of rows) {
        if (!Array.isArray(row) || row.length !== 2) continue;
        const [requestId,target] = row;
        if (!/^req_[A-Za-z0-9_-]{8,120}$/.test(String(requestId || ""))
            || !target || !Number.isInteger(target.tabId) || !Number.isInteger(target.windowId)
            || !Number.isFinite(target.expiresAt) || target.expiresAt <= Date.now()) continue;
        state.nativeRequestTabs.set(String(requestId), {
          tabId:target.tabId, windowId:target.windowId, expiresAt:target.expiresAt,
        });
      }
      while (state.nativeRequestTabs.size > 64) {
        state.nativeRequestTabs.delete(state.nativeRequestTabs.keys().next().value);
      }
    } catch (_) {}
  }

  state.renewNativeVideoRoute=async function renewNativeVideoRoute(requestId, senderTab){
    await hydrateNativeRequestTabs();
    const target=state.nativeRequestTabs.get(requestId);
    const now=Date.now();
    if(!target || target.expiresAt<=now || senderTab?.id!==target.tabId ||
        senderTab?.windowId!==target.windowId || !isChatGptUrl(senderTab.url||""))return false;
    if(target.expiresAt-now>=NATIVE_ROUTE_TTL_MS/2)return true;
    const live=await chrome.tabs.get(target.tabId).catch(()=>null);
    if(state.nativeRequestTabs.get(requestId)!==target || target.expiresAt<=Date.now() ||
        live?.id!==target.tabId || live.windowId!==target.windowId || !isChatGptUrl(live.url||""))return false;
    state.nativeRequestTabs.delete(requestId);
    state.nativeRequestTabs.set(requestId,{...target,expiresAt:Date.now()+NATIVE_ROUTE_TTL_MS});
    await persistNativeRequestTabs();
    return true;
  };

  async function persistNativeRequestTabs() {
    try {
      await chrome.storage.local.set({
        nativeRequestTabsV1:[...state.nativeRequestTabs.entries()],
      });
    } catch (_) {}
  }

  function terminalTypeFor(message) {
    if (message?.type === "image.request") return "image.error";
    if (message?.type === "voice.request" || message?.type === "voice.live.start") return "voice.error";
    return "chat.error";
  }

  async function publishRoutedDispatchFailure(message, error, cancelledBeforeContent = false) {
    const requestId = String(message?.request_id || "");
    if (!requestId) throw error;
    const text = String(error?.message || error || "Worker route dispatch failed");
    const retryAfterMs = Math.max(0, Number(error?.retry_after_ms || 0));
    const rateLimited = error?.code === "chatgpt_rate_limited" || /temporarily rate limited|too many requests/i.test(text);

    // Dispatch owns transport only. It never clears route fields or closes a
    // window. Any allocation/preflight failure is handed to the single router
    // authority, which performs exactly one lifecycle transition.
    const router = globalThis.__CHAT2API_CONVERSATION_ROUTING_V1__;
    const routeRetired = typeof router?.failRequest === "function"
      ? await router.failRequest(requestId, `dispatch-failure:${String(error?.code || "unknown")}`).catch(() => false)
      : false;
    await restoreVisibilityFocusLease(requestId);

    const event = {
      type: cancelledBeforeContent ? "chat.cancelled" : terminalTypeFor(message),
      request_id: requestId,
      ...(cancelledBeforeContent ? {reason:text} : {error:text}),
      diagnostics: {
        ...(error?.routingDiagnostics || {}),
        routed_dispatch_terminal_v58: true,
        route_failure_code: String(error?.code || "route_dispatch_failed"),
        route_failure_stage: String(error?.stage || "dispatch"),
        worker_dispatch_queue_wait_ms: timingValue(message.__chat2api_worker_dispatch_queue_wait_ms),
        worker_route_resolve_ms: timingValue(message.__chat2api_worker_route_resolve_ms),
        worker_route_reallocation_ms: timingValue(message.__chat2api_worker_route_reallocation_ms),
        route_retired_by_authority_v30: routeRetired,
        rate_limit_terminal: rateLimited,
        retry_after_ms: retryAfterMs,
      },
    };
    if (retryAfterMs > 0) event.retry_after_ms = retryAfterMs;
    const sent = await trySendSocket(event);
    state.requestTabs.delete(requestId);
    state.nativeRequestTabs.delete(requestId);
    await persistNativeRequestTabs();
    if (!sent) throw error;
    return null;
  }

  globalThis.chat2apiResolveRoutedWorkerTabV24 = function resolveExternalRoutedWorkerTab(message) {
    return enqueueDispatch(() => resolveRoutedTab(message));
  };

  async function routedDispatch(message) {
    const routeStarted = monotonicNow();
    let tab;
    try {
      tab = await resolveRoutedTab(message);
    } finally {
      message.__chat2api_worker_route_resolve_ms = elapsedMs(routeStarted);
    }
    if (message.__chat2api_worker_visibility_focus_acquired) {
      await trySendSocket({
        type: "chat.diagnostics",
        request_id: String(message?.request_id || ""),
        diagnostics: {
          worker_page_visibility_before_dispatch: message.__chat2api_worker_page_visibility_before_dispatch,
          worker_page_visibility_after_focus: message.__chat2api_worker_page_visibility_after_focus,
          worker_page_has_focus_before_dispatch: message.__chat2api_worker_page_has_focus_before_dispatch === true,
          worker_page_has_focus_after_focus: message.__chat2api_worker_page_has_focus_after_focus === true,
          worker_visibility_focus_acquired: true,
          worker_visibility_restore_pending: message.__chat2api_worker_visibility_restore_pending === true,
        },
      }).catch(() => false);
    }
    try {
      return await withCurrentTab(tab, () => baseHandleServerMessage(message));
    } catch (error) {
      if (error?.code !== "routed_tab_disappeared_before_ack") throw error;
      const requestId = String(message?.request_id || "");
      const router = globalThis.__CHAT2API_CONVERSATION_ROUTING_V1__;
      if (!requestId || typeof router?.failRequest !== "function") throw error;
      // An explicit Chrome "No tab" means no content-script ACK and no
      // generation started. Reallocate once through the SAME router only.
      // Include the pre-ACK retry in the route timing instead of reporting
      // only the first allocation attempt. Keep the retry separately visible
      // so a real slow trace can distinguish initial routing from tab recovery.
      const reallocationStarted = monotonicNow();
      let replacement;
      try {
        await router.failRequest(requestId, "lost-tab-before-content-ack-v153");
        // The outer timer covers this entire recovery, including any internal
        // readiness retry. Suppress nested recording to avoid double counting.
        replacement = await resolveRoutedTab(message, { recordReallocation: false });
      } finally {
        recordRouteReallocation(message, reallocationStarted);
        message.__chat2api_worker_route_resolve_ms = elapsedMs(routeStarted);
      }
      await trySendSocket({
        type: "chat.diagnostics",
        request_id: requestId,
        diagnostics: {
          routed_tab_missing_before_ack: true,
          routed_tab_reallocated_once: true,
          routed_tab_id: replacement.id,
          routed_window_id: replacement.windowId,
        },
      }).catch(() => false);
      return withCurrentTab(replacement, () => baseHandleServerMessage(message));
    }
  }

  async function dispatchKnownRequest(message) {
    const requestId = String(message?.request_id || "");
    const target = state.requestTabs.get(requestId);
    const router = globalThis.__CHAT2API_CONVERSATION_ROUTING_V1__;
    let tab = null;
    try {
      if (target?.tabId) tab = await chrome.tabs.get(target.tabId).catch(() => null);
      // Never send an old request's cancel to the latest bound tab. If its
      // original tab is already gone, exact-owner route retirement is enough.
      // This whole operation runs inside the dispatch chain, so a replacement
      // request cannot lease the old route before cancellation settles.
      if (tab?.id) return await withCurrentTab(tab, () => baseHandleServerMessage(message));
      return null;
    } finally {
      let retired = false;
      if (requestId && typeof router?.failRequest === "function") {
        retired = await router.failRequest(requestId, "server-cancel-control-v136").catch(() => false);
      }
      state.requestTabs.delete(requestId);
      await restoreVisibilityFocusLease(requestId);
      state.lastCancelHandoff = {
        request_id: requestId,
        target_tab_id: target?.tabId ?? null,
        target_found: Boolean(tab?.id),
        retired_by_router: Boolean(retired),
        at_ms: Date.now(),
      };
    }
  }

  async function dispatchNativeVideoControl(message) {
    await hydrateNativeRequestTabs();
    const requestId=String(message?.request_id || "");
    const streamId=String(message?.stream_id || "");
    const action=String(message?.action || "");
    const target=state.nativeRequestTabs.get(requestId);
    if(!target || target.expiresAt<=Date.now() || !/^[a-f0-9]{32}$/.test(streamId) ||
        !["start","stop","keyframe"].includes(action))return {ok:false,error:"native-video-route-unavailable"};
    const revision=Number(message?.revision);
    if(action!=="stop" && (!Number.isInteger(revision) || revision<1))return {ok:false,error:"invalid-native-video-revision"};
    if(action==="start" && (!Array.isArray(message.canvases) || !message.canvases.length || message.canvases.length>4 ||
        !["vp8","jpeg"].includes(message.codec) || !Number.isInteger(message.fps) || message.fps<5 || message.fps>30 || (message.codec==="jpeg" && message.fps!==5)))return {ok:false,error:"invalid-native-video-config"};
    if(action==="keyframe" && (!Number.isInteger(message.canvas_index) || message.canvas_index<0 || message.canvas_index>=4))
      return {ok:false,error:"invalid-native-video-channel"};
    try{
      const tab=await chrome.tabs.get(target.tabId);
      if(tab?.id!==target.tabId || tab.windowId!==target.windowId ||
          !isChatGptUrl(tab.url || tab.pendingUrl || ""))return {ok:false,error:"original-Worker-tab-unavailable"};
      const result=await chrome.tabs.sendMessage(tab.id,{
        type:"chat2api.native.video.control",action,request_id:requestId,stream_id:streamId,
        ...(Number.isInteger(revision)?{revision}:{}),
        ...(action==="start"?{codec:message.codec,fps:message.fps,canvases:message.canvases}:{}),
        ...(action==="keyframe"?{canvas_index:message.canvas_index}:{}),
      });
      return result?.ok===true?{ok:true,
        worker_received_at_ms:result.worker_received_at_ms,
        worker_wall_start_ms:result.worker_wall_start_ms,
        worker_monotonic_start_ms:result.worker_monotonic_start_ms,
      }:{ok:false,error:String(result?.error||"native-video-control-rejected").slice(0,120)};
    }catch(_){return {ok:false,error:"original-Worker-tab-unavailable"};}
  }

  async function dispatchNativeInteraction(message) {
    await hydrateNativeRequestTabs();
    const requestId = String(message?.request_id || "");
    const actionId = String(message?.action_id || "");
    const revision = Number(message?.revision);
    const interactionId = String(message?.interaction_id || "");
    let result = {ok:false,error:"native-interaction-route-unavailable"};
    const target = state.nativeRequestTabs.get(requestId);
    if (target && target.expiresAt <= Date.now()) {
      state.nativeRequestTabs.delete(requestId);
      await persistNativeRequestTabs();
    }
    if (
      target && target.expiresAt > Date.now()
      && /^[a-f0-9]{32}$/.test(actionId)
      && Number.isInteger(revision) && revision >= 1
      && (/^nc_[1-9][0-9]{0,6}_[1-9][0-9]{0,3}$/.test(interactionId) ||
          (interactionId==="native_refresh" && ["refresh_canvas","refresh_media","refresh_controls"].includes(message.action) && message.value===null))
    ) {
      try {
        const tab = await chrome.tabs.get(target.tabId);
        if (tab?.id === target.tabId && tab.windowId === target.windowId
            && isChatGptUrl(tab.url || tab.pendingUrl || "")) {
          result = await chrome.tabs.sendMessage(tab.id, {
            type:"chat2api.native.interaction",
            request_id:requestId,
            action_id:actionId,
            revision,
            interaction_id:interactionId,
            action:String(message?.action || ""),
            value:message?.value,
          });
        } else {
          state.nativeRequestTabs.delete(requestId);
          await persistNativeRequestTabs();
          result = {ok:false,error:"original-Worker-tab-no-longer-available"};
        }
      } catch (_) {
        state.nativeRequestTabs.delete(requestId);
        await persistNativeRequestTabs();
        result = {ok:false,error:"original-Worker-tab-no-longer-available"};
      }
    }
    // Only a positive reply from the exact original tab can renew its
    // idle lease. Avoid a storage write for every frame or retry.
    if (result?.ok===true && state.nativeRequestTabs.get(requestId)===target &&
        target.expiresAt>Date.now() && target.expiresAt-Date.now()<NATIVE_ROUTE_TTL_MS/2) {
      state.nativeRequestTabs.delete(requestId);
      state.nativeRequestTabs.set(requestId,{...target,expiresAt:Date.now()+NATIVE_ROUTE_TTL_MS});
      await persistNativeRequestTabs();
    }
    const ackScope={type:"chat.native.interaction.ack",request_id:requestId,
      action_id:actionId,revision,interaction_id:interactionId};
    let mediaChunkCount=0,snapshotChunkCount=0;
    // Snapshot JSON is encoded as ASCII before splitting so surrogate pairs
    // and non-ASCII text cannot be corrupted at chunk boundaries.
    if(result?.ok===true && result.snapshot){
      const serialized=JSON.stringify(result.snapshot).replace(/[^\x00-\x7f]/g,c=>"\\u"+c.charCodeAt(0).toString(16).padStart(4,"0"));
      const chunkSize=128*1024;
      if(serialized.length>8*1024*1024){
        result={ok:false,error:"interaction-snapshot-size-limit"};
      }else if(serialized.length>chunkSize){
        snapshotChunkCount=Math.ceil(serialized.length/chunkSize);
        for(let index=0;index<snapshotChunkCount;index++){
          const sent=await trySendSocket({...ackScope,snapshot_chunk:{
            index,count:snapshotChunkCount,data:serialized.slice(index*chunkSize,(index+1)*chunkSize)}});
          if(!sent)return result;
        }
      }
    }
    if(result?.ok===true && Array.isArray(result.media) && result.media.length){
      const serialized=JSON.stringify(result.media),chunkSize=128*1024;
      if(serialized.length>128*1024){
        if(serialized.length>8*1024*1024+8192) {
          result={ok:false,error:"interaction-media-size-limit"};
        }else{
          mediaChunkCount=Math.ceil(serialized.length/chunkSize);
          for(let index=0;index<mediaChunkCount;index++){
            const sent=await trySendSocket({...ackScope,media_chunk:{
              index,count:mediaChunkCount,data:serialized.slice(index*chunkSize,(index+1)*chunkSize)}});
            // Retry uses the same action ID and the exact cached chunks.
            if(!sent)return result;
          }
        }
      }
    }
    await trySendSocket({
      ...ackScope,
      ok:result?.ok===true,
      error:String(result?.error || "").slice(0,120),
      ...(result?.ok===true && result?.recapture_status ? {
        recapture_status:result.recapture_status,
        ...(snapshotChunkCount ? {snapshot_chunk_count:snapshotChunkCount} :
          result.snapshot ? {snapshot:result.snapshot} : {}),
        ...(mediaChunkCount ? {media_chunk_count:mediaChunkCount} :
          Array.isArray(result.media) && result.media.length ? {media:result.media} : {}),
      } : {}),
    });
    return result;
  }

  handleServerMessage = async function handleConversationAwareServerMessage(message) {
    if (message?.type === "chat.native.video.control") {
      return enqueueDispatch(async()=>{
        const result=await dispatchNativeVideoControl(message);
        await trySendSocket({type:"chat.native.video.control.ack",request_id:String(message.request_id||""),
          stream_id:String(message.stream_id||""),action:String(message.action||""),
          ok:result?.ok===true,error:String(result?.error||"").slice(0,120),
          ...(Number.isFinite(result?.worker_received_at_ms)?{worker_received_at_ms:result.worker_received_at_ms}:{}),
          ...(Number.isFinite(result?.worker_wall_start_ms)?{worker_wall_start_ms:result.worker_wall_start_ms}:{}),
          ...(Number.isFinite(result?.worker_monotonic_start_ms)?{worker_monotonic_start_ms:result.worker_monotonic_start_ms}:{}),
          worker_sent_at_ms:Date.now()});
        return result;
      });
    }
    if (message?.type === "chat.native.interaction") {
      return enqueueDispatch(() => dispatchNativeInteraction(message));
    }
    const isRoutedRequest = ["chat.request", "image.request", "voice.request", "voice.live.start"].includes(message?.type)
      && Boolean(message?.routing?.api_key_id);
    // Queue every cancellation even when its tab mapping vanished. Falling
    // through to the generic handler may cancel an unrelated/newer window.
    const isTargetedControl = ["chat.cancel", "image.cancel", "voice.cancel"].includes(message?.type);
    if (!isRoutedRequest && !isTargetedControl) return baseHandleServerMessage(message);

    // The server can accept cancellation while this Worker is still resolving
    // a route or preparing its content bridge. Register the intent immediately,
    // before waiting on the serial dispatch chain. It is terminal only when
    // this exact dispatch can prove no content send has been attempted.
    const requestId = String(message?.request_id || "");
    const waitingChat = message?.type === "chat.cancel" && requestId
      ? state.pendingChatDispatches.get(requestId) : null;
    if (waitingChat && !waitingChat.contentSendAttempted) {
      waitingChat.cancelRequested = true;
      return;
    }
    const pendingChat = isRoutedRequest && message?.type === "chat.request" && requestId
      ? {cancelRequested:false,contentSendAttempted:false} : null;
    if (pendingChat) state.pendingChatDispatches.set(requestId,pendingChat);
    const checkCancelledBeforeContent = () => {
      if (pendingChat?.cancelRequested && !pendingChat.contentSendAttempted) {
        const error = new Error("Chat request cancelled before content dispatch");
        error.code = "chat_cancelled_before_content_dispatch";
        error.stage = "pre-content-dispatch";
        throw error;
      }
    };
    if (pendingChat) {
      // This function is local-only (not part of the server JSON). The base
      // transport calls it synchronously immediately before tabs.sendMessage.
      message.__chat2api_before_content_send = () => {
        checkCancelledBeforeContent();
        pendingChat.contentSendAttempted = true;
      };
    }

    // This chain serializes only brief route allocation/page hand-off operations.
    // Same-logical-API request admission is exclusively server scheduler v58.
    const dispatchEnqueuedAt = isRoutedRequest ? monotonicNow() : null;
    return enqueueDispatch(async () => {
      if (dispatchEnqueuedAt !== null) {
        message.__chat2api_worker_dispatch_queue_wait_ms = elapsedMs(dispatchEnqueuedAt);
      }
      try {
        checkCancelledBeforeContent();
        return isRoutedRequest ? await routedDispatch(message) : await dispatchKnownRequest(message);
      } catch (error) {
        if (isRoutedRequest) {
          // If route/preflight itself failed after the owner cancelled, no
          // browser command was sent; the same pre-dispatch terminal is safe.
          if (pendingChat?.cancelRequested && !pendingChat.contentSendAttempted) {
            try { checkCancelledBeforeContent(); } catch (cancelled) {
              return await publishRoutedDispatchFailure(message,cancelled,true);
            }
          }
          return await publishRoutedDispatchFailure(message, error);
        }
        throw error;
      } finally {
        if (pendingChat && state.pendingChatDispatches.get(requestId) === pendingChat)
          state.pendingChatDispatches.delete(requestId);
      }
    });
  };

  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (message?.type === "chat2api.page.visibility.recover") {
      const requestId = String(message.requestId || "");
      const senderTabId = Number(sender?.tab?.id);
      const recover = message.prepareSubmit === true ? prepareWorkerSubmitVisibility : recoverRequestPageVisibility;
      recover(requestId,senderTabId)
        .then(sendResponse)
        .catch(error=>sendResponse({ok:false,reason:"visibility-recovery-error",error:String(error?.message||error)}));
      return true;
    }
    if (message?.type !== "chat2api.event") return false;
    const event = message.event || {};
    if (!["chat.completed", "chat.error", "chat.cancelled", "image.completed", "image.error", "image.cancelled", "voice.error", "voice.cancelled"].includes(event.type)) return false;
    const requestId = String(event.request_id || "");
    if (requestId) {
      state.requestTabs.delete(requestId);
      restoreVisibilityFocusLease(requestId).catch(() => {});
    }
    if (requestId && event.type !== "chat.completed") {
      state.nativeRequestTabs.delete(requestId);
      persistNativeRequestTabs();
    } else if (requestId) {
      const target=state.nativeRequestTabs.get(requestId);
      if (target) {
        // The interaction lease starts at completion, not generation start.
        state.nativeRequestTabs.delete(requestId);
        state.nativeRequestTabs.set(requestId,{...target,expiresAt:Date.now()+NATIVE_ROUTE_TTL_MS});
        persistNativeRequestTabs();
      }
    }
    return false;
  });
  chrome.tabs.onRemoved?.addListener?.(tabId => {
    for (const [requestId, target] of state.nativeRequestTabs) {
      if (target?.tabId === tabId) state.nativeRequestTabs.delete(requestId);
    }
    persistNativeRequestTabs();
  });
})();
