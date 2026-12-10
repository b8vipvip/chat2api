(() => {
  const KEY = "__CHAT2API_BACKGROUND_REQUEST_HYGIENE_V42__";
  if (globalThis[KEY]) return;

  const state = {
    version: 43,
    queries: 0,
    managedQueries: 0,
    persistentPoolQueries: 0,
  };
  globalThis[KEY] = state;

  function routeOwnsTab(tabId) {
    const router = globalThis.__CHAT2API_CONVERSATION_ROUTING_V1__;
    for (const route of Object.values(router?.routes || {})) {
      if (route?.tab_id === tabId && route?.window_owned !== false) return "route";
    }
    return "";
  }

  function warmOwnsTab(tabId) {
    const warm = globalThis.__CHAT2API_CONVERSATION_WARM_POOL_V2__;
    for (const slot of warm?.warmSlots?.values?.() || []) {
      if (slot?.tab_id === tabId) return "warm";
    }
    return "";
  }

  function reserveOwnsTab(tabId) {
    const reserve = globalThis.__CHAT2API_RESERVE_POOL_V29__;
    for (const slot of reserve?.reserveSlots?.values?.() || []) {
      if (slot?.tab_id === tabId) return "reserve";
    }
    return "";
  }

  function dispatchOwnsTab(tabId) {
    const dispatch = globalThis.__CHAT2API_CONVERSATION_DISPATCH_V1__;
    for (const target of dispatch?.requestTabs?.values?.() || []) {
      if (target?.id === tabId || target?.tabId === tabId) return "dispatch";
    }
    return "";
  }

  async function storedWorkerOwnsTab(tabId) {
    const stored = await chrome.storage.local.get({
      boundTabId: null,
      chatgptExternalWarmTabIdV28: null,
    }).catch(() => ({}));
    if (stored.boundTabId === tabId) return "bound";
    if (stored.chatgptExternalWarmTabIdV28 === tabId) return "external-warm";
    return "";
  }

  async function managedTab(tabId, windowId = null) {
    if (!Number.isInteger(tabId)) {
      return { managed: false, source: "no-tab", tab_id: null, window_id: null };
    }
    // A completed route can already have been released while its composer
    // draft is rehydrated in an idle persistent-pool window.
    let source = routeOwnsTab(tabId) || warmOwnsTab(tabId) || reserveOwnsTab(tabId)
      || dispatchOwnsTab(tabId) || await storedWorkerOwnsTab(tabId);
    if (!source) {
      const pool = globalThis.__CHAT2API_PERSISTENT_WINDOW_POOL_V132__;
      if (typeof pool?.ownsTab === "function") {
        const pooled = await pool.ownsTab(tabId).catch(() => false);
        if (pooled) {
          source = "persistent-pool";
          state.persistentPoolQueries += 1;
        }
      }
    }
    return {
      managed: Boolean(source), source: source || "manual-or-unowned",
      tab_id: tabId, window_id: Number.isInteger(windowId) ? windowId : null,
    };
  }

  state.managedTab = managedTab;

  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (message?.type !== "chat2api.automation-tab.query") return false;
    state.queries += 1;
    managedTab(sender?.tab?.id, sender?.tab?.windowId).then(result => {
      if (result.managed) state.managedQueries += 1;
      sendResponse({ ok: true, ...result, version: 43 });
    }).catch(error => sendResponse({
      ok: false, managed: false, source: "query-error",
      tab_id: Number.isInteger(sender?.tab?.id) ? sender.tab.id : null,
      window_id: Number.isInteger(sender?.tab?.windowId) ? sender.tab.windowId : null,
      error: String(error?.message || error), version: 43,
    }));
    return true;
  });
})();
