(() => {
  const KEY = "__CHAT2API_COMPOSER_WINDOW_COORDINATOR_V1__";
  if (globalThis[KEY]) return;

  const STORAGE_KEY = "chat2apiComposerWindowCoordinatorV1";
  const MUTATION_TTL_MS = 5 * 60 * 1000;
  const WINDOW_PERMIT_TTL_MS = 60 * 1000;
  const WINDOW_RECOVERY_GRACE_MS = 30 * 1000;
  const REQUEST_ID = /^[a-z][a-z0-9_-]{1,32}_[A-Za-z0-9_-]{8,120}$/i;
  const HOSTS = new Set(["chatgpt.com", "www.chatgpt.com", "chat.openai.com"]);
  const state = {
    version: 1,
    hydrated: false,
    storageAvailable: false,
    hydration: null,
    mutation: null,
    windowPermit: null,
    pendingWindows: new Map(),
    // Dirty composers are persistent profile-wide blockers, including route
    // tabs whose request has already become terminal or whose submit result
    // is ambiguous. Only exact same-tab cleanup may mutate them.
    dirtyTabs: new Map(),
    gate: Promise.resolve(),
    acquire_busy: 0,
    window_open_busy: 0,
    last_transition_at: 0,
  };
  globalThis[KEY] = state;

  function serial(task) {
    const next = state.gate.catch(() => {}).then(task);
    state.gate = next.catch(() => {});
    return next;
  }

  function validTab(sender) {
    const tabId = Number(sender?.tab?.id);
    if (!Number.isInteger(tabId)) return false;
    try {
      const url = new URL(sender.tab.url || sender.tab.pendingUrl || "");
      return url.protocol === "https:" && HOSTS.has(url.hostname);
    } catch (_) { return false; }
  }

  async function hydrate() {
    if (state.hydrated) return state.storageAvailable;
    if (state.hydration) return state.hydration;
    state.hydration = (async () => {
      const session = chrome?.storage?.session;
      if (!session || typeof session.get !== "function" || typeof session.set !== "function") {
        state.storageAvailable = false;
        return false;
      }
      try {
        const stored = await session.get(STORAGE_KEY);
        const saved = stored?.[STORAGE_KEY] || {};
        const now = Date.now();
        const mutation = saved.mutation;
        if (mutation && REQUEST_ID.test(String(mutation.request_id || ""))
            && Number.isInteger(mutation.tab_id) && /^[a-f0-9-]{16,80}$/i.test(String(mutation.token || ""))
            && Number(mutation.expires_at) > now) {
          state.mutation = {
            token: String(mutation.token),
            request_id: String(mutation.request_id),
            tab_id: Number(mutation.tab_id),
            purpose: String(mutation.purpose || "unknown").slice(0, 80),
            acquired_at: Number(mutation.acquired_at) || now,
            updated_at: Number(mutation.updated_at) || now,
            expires_at: Number(mutation.expires_at),
            ref_count: Math.max(1, Math.min(16, Number(mutation.ref_count) || 1)),
          };
        }
        const rows = Array.isArray(saved.pending_windows) ? saved.pending_windows : [];
        for (const row of rows.slice(0, 32)) {
          if (!Number.isInteger(row?.tab_id) || !Number.isInteger(row?.window_id)) continue;
          state.pendingWindows.set(Number(row.tab_id), {
            tab_id: Number(row.tab_id),
            window_id: Number(row.window_id),
            reason: String(row.reason || "managed-window").slice(0, 100),
            created_at: Number(row.created_at) || now,
          });
        }
        const dirtyRows = Array.isArray(saved.dirty_tabs) ? saved.dirty_tabs : [];
        for (const row of dirtyRows.slice(0, 32)) {
          if (!Number.isInteger(row?.tab_id)) continue;
          state.dirtyTabs.set(Number(row.tab_id), {
            tab_id: Number(row.tab_id),
            request_id: String(row.request_id || "").slice(0, 128),
            reason: String(row.reason || "composer-not-empty").slice(0, 100),
            chars: Math.max(0, Math.min(1000000, Number(row.chars) || 0)),
            marked_at: Number(row.marked_at) || now,
          });
        }
        const permit = saved.window_permit;
        const hasCreationBaseline = Array.isArray(permit?.baseline_tab_ids);
        if (permit && /^[a-f0-9-]{16,80}$/i.test(String(permit.token || ""))
            && (hasCreationBaseline || Number(permit.expires_at) > now)) {
          state.windowPermit = {
            token: String(permit.token),
            reason: String(permit.reason || "managed-window").slice(0, 100),
            acquired_at: Number(permit.acquired_at) || now,
            expires_at: Number(permit.expires_at) || now + WINDOW_PERMIT_TTL_MS,
            baseline_tab_ids: hasCreationBaseline
              ? permit.baseline_tab_ids.filter(Number.isInteger).slice(0, 512)
              : [],
            recovery_pending: hasCreationBaseline,
          };
        }
        state.storageAvailable = true;
        state.hydrated = true;
        await pruneMissingPendingWindows();
        return true;
      } catch (_) {
        state.storageAvailable = false;
        return false;
      }
    })();
    const result = await state.hydration;
    state.hydration = null;
    return result;
  }

  async function persist() {
    const session = chrome?.storage?.session;
    if (!session || typeof session.set !== "function") return false;
    try {
      await session.set({
        [STORAGE_KEY]: {
          mutation: state.mutation ? { ...state.mutation } : null,
          window_permit: state.windowPermit ? {
            token: state.windowPermit.token,
            reason: state.windowPermit.reason,
            acquired_at: state.windowPermit.acquired_at,
            expires_at: state.windowPermit.expires_at,
            baseline_tab_ids: Array.isArray(state.windowPermit.baseline_tab_ids)
              ? state.windowPermit.baseline_tab_ids.slice(0, 512) : [],
          } : null,
          pending_windows: [...state.pendingWindows.values()].map(row => ({ ...row })),
          dirty_tabs: [...state.dirtyTabs.values()].map(row => ({ ...row })),
          saved_at: Date.now(),
        },
      });
      return true;
    } catch (_) {
      return false;
    }
  }

  function expireLeases(now = Date.now()) {
    if (state.mutation && Number(state.mutation.expires_at) <= now) state.mutation = null;
    if (state.windowPermit && !state.windowPermit.recovery_pending
        && Number(state.windowPermit.expires_at) <= now) state.windowPermit = null;
  }

  async function pruneMissingPendingWindows() {
    let changed = false;
    for (const [tabId] of [...state.pendingWindows]) {
      let tab = null;
      try {
        tab = await chrome.tabs.get(tabId);
      } catch (error) {
        // Only a definitive "no such tab" response proves that the pending
        // page disappeared. Transient Chrome API failures must fail closed.
        if (!/no tab with id/i.test(String(error?.message || error))) continue;
      }
      if (!tab) {
        state.pendingWindows.delete(tabId);
        state.dirtyTabs.delete(tabId);
        changed = true;
      }
    }
    for (const [tabId] of [...state.dirtyTabs]) {
      if (state.pendingWindows.has(tabId)) continue;
      let tab = null;
      try {
        tab = await chrome.tabs.get(tabId);
      } catch (error) {
        if (!/no tab with id/i.test(String(error?.message || error))) continue;
      }
      if (!tab) {
        state.dirtyTabs.delete(tabId);
        changed = true;
      }
    }
    if (changed) await persist();
  }

  async function recoverPersistedWindowPermit() {
    const permit = state.windowPermit;
    if (!permit?.recovery_pending) return true;
    let windows;
    try {
      windows = await chrome.windows.getAll({ populate: true });
    } catch (_) { return false; }
    if (!Array.isArray(windows) || windows.some(win =>
      !Number.isInteger(win?.id) || !Array.isArray(win.tabs))) return false;

    const baseline = new Set(Array.isArray(permit.baseline_tab_ids) ? permit.baseline_tab_ids : []);
    const discovered = [];
    for (const win of windows) {
      for (const tab of win.tabs) {
        if (!Number.isInteger(tab?.id) || baseline.has(tab.id)) continue;
        try {
          const url = new URL(tab.url || tab.pendingUrl || "");
          if (url.protocol === "https:" && HOSTS.has(url.hostname)) {
            discovered.push({ tab_id: tab.id, window_id: win.id });
          }
        } catch (_) {}
      }
    }

    if (discovered.length) {
      for (const row of discovered.slice(0, 32)) {
        state.pendingWindows.set(row.tab_id, {
          tab_id: row.tab_id,
          window_id: row.window_id,
          reason: "recovered-window-create-after-service-worker-restart",
          created_at: Number(permit.acquired_at) || Date.now(),
        });
      }
      state.windowPermit = null;
      if (!await persist()) {
        state.windowPermit = permit;
        return false;
      }
      state.last_transition_at = Date.now();
      return true;
    }

    if (Date.now() - Number(permit.acquired_at || 0) < WINDOW_RECOVERY_GRACE_MS) return false;
    state.windowPermit = null;
    if (!await persist()) {
      state.windowPermit = permit;
      return false;
    }
    state.last_transition_at = Date.now();
    return true;
  }

  async function acquireMutationLease(requestId, purpose, sender) {
    const id = String(requestId || "").trim();
    const tabId = Number(sender?.tab?.id);
    if (!REQUEST_ID.test(id) || !Number.isInteger(tabId) || !validTab(sender)) {
      return { ok: false, error: "invalid_composer_mutation_owner" };
    }
    if (!await hydrate()) return { ok: false, error: "composer_window_coordinator_unavailable" };
    return serial(async () => {
      if (!await recoverPersistedWindowPermit()) {
        state.acquire_busy += 1;
        return { ok: false, busy: true, reason: "window_creation_recovery_pending" };
      }
      expireLeases();
      const purposeText = String(purpose || "unknown");
      const cleanupPurpose = /^draft-cleanup:/.test(purposeText)
        || purposeText === "preflight-owned-draft"
        || purposeText === "startup-restored-owned-draft";
      const mayRecoverDirtyTab = cleanupPurpose && state.dirtyTabs.has(tabId);
      const mayVerifyPendingTab = cleanupPurpose
        && state.pendingWindows.size === 1 && state.pendingWindows.has(tabId);
      // Window creation holds the permit while its pre-create barrier probes
      // existing pages. Permit only exact draft cleanup during that probe;
      // ordinary request writes remain blocked until the permit is released.
      const mayRunCleanupDuringWindowCheck = cleanupPurpose && Boolean(state.windowPermit);
      if ((state.windowPermit && !mayRunCleanupDuringWindowCheck)
          || (state.pendingWindows.size && !mayVerifyPendingTab && !mayRunCleanupDuringWindowCheck)
          || (state.dirtyTabs.size && !mayRecoverDirtyTab && !mayRunCleanupDuringWindowCheck)) {
        state.acquire_busy += 1;
        return {
          ok: false, busy: true,
          reason: state.windowPermit && !mayRunCleanupDuringWindowCheck ? "window_creation_in_progress"
            : state.dirtyTabs.size && !mayRecoverDirtyTab && !mayRunCleanupDuringWindowCheck ? "profile_composer_dirty"
              : "new_window_not_verified",
        };
      }
      if (state.mutation) {
        if (state.mutation.request_id === id && state.mutation.tab_id === tabId) {
          state.mutation.ref_count = Math.min(16, state.mutation.ref_count + 1);
          state.mutation.updated_at = Date.now();
          state.mutation.expires_at = Date.now() + MUTATION_TTL_MS;
          if (!await persist()) return { ok: false, error: "composer_window_lease_persist_failed" };
          return { ok: true, token: state.mutation.token, reentrant: true, expires_at: state.mutation.expires_at };
        }
        state.acquire_busy += 1;
        return { ok: false, busy: true, reason: "another_tab_is_writing_composer" };
      }
      const now = Date.now();
      state.mutation = {
        token: crypto.randomUUID(),
        request_id: id,
        tab_id: tabId,
        purpose: String(purpose || "unknown").slice(0, 80),
        acquired_at: now,
        updated_at: now,
        expires_at: now + MUTATION_TTL_MS,
        ref_count: 1,
      };
      if (!await persist()) {
        state.mutation = null;
        return { ok: false, error: "composer_window_lease_persist_failed" };
      }
      state.last_transition_at = now;
      return { ok: true, token: state.mutation.token, reentrant: false, expires_at: state.mutation.expires_at };
    });
  }

  async function renewMutationLease(requestId, token, sender) {
    const id = String(requestId || "");
    const tabId = Number(sender?.tab?.id);
    if (!await hydrate()) return { ok: false, error: "composer_window_coordinator_unavailable" };
    return serial(async () => {
      expireLeases();
      const lease = state.mutation;
      if (!lease || lease.request_id !== id || lease.tab_id !== tabId || lease.token !== String(token || "")) {
        return { ok: false, lost: true, error: "composer_mutation_lease_lost" };
      }
      lease.updated_at = Date.now();
      lease.expires_at = lease.updated_at + MUTATION_TTL_MS;
      if (!await persist()) return { ok: false, lost: true, error: "composer_window_lease_persist_failed" };
      return { ok: true, expires_at: lease.expires_at };
    });
  }

  async function releaseMutationLease(requestId, token, sender) {
    const id = String(requestId || "");
    const tabId = Number(sender?.tab?.id);
    if (!await hydrate()) return { ok: false, error: "composer_window_coordinator_unavailable" };
    return serial(async () => {
      const lease = state.mutation;
      if (!lease || lease.request_id !== id || lease.tab_id !== tabId || lease.token !== String(token || "")) {
        return { ok: false, released: false, reason: "lease_not_owned" };
      }
      const previous = { ...lease };
      lease.ref_count = Math.max(0, Number(lease.ref_count || 1) - 1);
      if (lease.ref_count === 0) state.mutation = null;
      state.last_transition_at = Date.now();
      if (!await persist()) {
        // A failed persistence must never release the in-memory exclusion
        // while storage still contains the previous live lease.
        state.mutation = previous;
        return { ok: false, error: "composer_window_lease_persist_failed" };
      }
      return { ok: true, released: !state.mutation, ref_count: state.mutation?.ref_count || 0 };
    });
  }

  async function tryAcquireWindowPermit(reason = "managed-window") {
    if (!await hydrate()) return { ok: false, busy: false, error: "composer_window_coordinator_unavailable" };
    return serial(async () => {
      if (!await recoverPersistedWindowPermit()) {
        state.window_open_busy += 1;
        return { ok: false, busy: true, reason: "window_creation_recovery_pending" };
      }
      expireLeases();
      if (state.mutation || state.windowPermit || state.pendingWindows.size || state.dirtyTabs.size) {
        state.window_open_busy += 1;
        return {
          ok: false, busy: true,
          reason: state.mutation ? "composer_mutation_in_progress"
            : state.windowPermit ? "another_window_creation_in_progress"
              : state.dirtyTabs.size ? "profile_composer_dirty"
                : "new_window_not_verified",
        };
      }
      const inventory = await chrome.windows.getAll({ populate: true }).catch(() => null);
      if (!Array.isArray(inventory) || inventory.some(win =>
        !Number.isInteger(win?.id) || !Array.isArray(win.tabs))) {
        return { ok: false, busy: false, error: "window_inventory_unavailable" };
      }
      const baselineTabIds = inventory.flatMap(win => win.tabs)
        .map(tab => Number(tab?.id)).filter(Number.isInteger).slice(0, 512);
      const now = Date.now();
      state.windowPermit = {
        token: crypto.randomUUID(),
        reason: String(reason || "managed-window").slice(0, 100),
        acquired_at: now,
        expires_at: now + WINDOW_PERMIT_TTL_MS,
        baseline_tab_ids: baselineTabIds,
        recovery_pending: false,
      };
      if (!await persist()) {
        state.windowPermit = null;
        return { ok: false, busy: false, error: "composer_window_permit_persist_failed" };
      }
      state.last_transition_at = now;
      return { ok: true, token: state.windowPermit.token };
    });
  }

  async function registerPendingWindow(token, tabId, windowId, reason = "managed-window") {
    const id = Number(tabId), win = Number(windowId);
    if (!Number.isInteger(id) || !Number.isInteger(win)) return false;
    if (!await hydrate()) return false;
    return serial(async () => {
      if (!state.windowPermit || state.windowPermit.token !== String(token || "")) return false;
      state.pendingWindows.set(id, {
        tab_id: id, window_id: win,
        reason: String(reason || "managed-window").slice(0, 100),
        created_at: Date.now(),
      });
      if (!await persist()) {
        // Keep the in-memory pending row. The caller will remove the new
        // window; if removal or persistence also fails, the permit's saved
        // baseline lets the next service-worker instance rediscover it.
        return false;
      }
      return true;
    });
  }

  async function releaseWindowPermit(token) {
    if (!await hydrate()) return false;
    return serial(async () => {
      if (!state.windowPermit || state.windowPermit.token !== String(token || "")) return false;
      const previous = state.windowPermit;
      state.windowPermit = null;
      state.last_transition_at = Date.now();
      if (await persist()) return true;
      state.windowPermit = previous;
      return false;
    });
  }

  async function markWindowReady(tabId) {
    const id = Number(tabId);
    if (!Number.isInteger(id) || !await hydrate()) return false;
    return serial(async () => {
      if (state.mutation?.tab_id === id) return false;
      const previousPending = state.pendingWindows.get(id);
      const previousDirty = state.dirtyTabs.get(id);
      const removedPending = state.pendingWindows.delete(id);
      const removedDirty = state.dirtyTabs.delete(id);
      if (removedPending || removedDirty) {
        state.last_transition_at = Date.now();
        if (!await persist()) {
          if (previousPending) state.pendingWindows.set(id, previousPending);
          if (previousDirty) state.dirtyTabs.set(id, previousDirty);
          return false;
        }
      }
      return removedPending || removedDirty;
    });
  }

  async function markComposerDirty(tabId, requestId = "", reason = "composer-not-empty", chars = 0) {
    const id = Number(tabId);
    if (!Number.isInteger(id) || !await hydrate()) return false;
    return serial(async () => {
      const existing = state.dirtyTabs.get(id);
      state.dirtyTabs.set(id, {
        tab_id: id,
        request_id: String(requestId || existing?.request_id || "").slice(0, 128),
        reason: String(reason || "composer-not-empty").slice(0, 100),
        chars: Math.max(0, Math.min(1000000, Number(chars) || 0)),
        marked_at: existing?.marked_at || Date.now(),
      });
      state.last_transition_at = Date.now();
      return persist();
    });
  }

  async function clearDirtyComposer(tabId, allowOwnedMutation = false) {
    const id = Number(tabId);
    if (!Number.isInteger(id) || !await hydrate()) return false;
    return serial(async () => {
      if (!allowOwnedMutation && state.mutation?.tab_id === id) return false;
      const previous = state.dirtyTabs.get(id);
      const removed = state.dirtyTabs.delete(id);
      if (removed) {
        state.last_transition_at = Date.now();
        if (!await persist()) {
          state.dirtyTabs.set(id, previous);
          return false;
        }
      }
      return removed;
    });
  }

  async function markWindowRemoved(tabId) {
    const id = Number(tabId);
    if (!Number.isInteger(id) || !await hydrate()) return false;
    return serial(async () => {
      const previousPending = state.pendingWindows.get(id);
      const previousDirty = state.dirtyTabs.get(id);
      const previousMutation = state.mutation ? { ...state.mutation } : null;
      const removed = state.pendingWindows.delete(id);
      const removedDirty = state.dirtyTabs.delete(id);
      if (state.mutation?.tab_id === id) {
        state.mutation.expires_at = Date.now() + 60 * 1000;
        state.mutation.updated_at = Date.now();
      }
      if (removed || removedDirty || state.mutation?.tab_id === id) {
        if (!await persist()) {
          if (previousPending) state.pendingWindows.set(id, previousPending);
          if (previousDirty) state.dirtyTabs.set(id, previousDirty);
          state.mutation = previousMutation;
          return false;
        }
      }
      return removed || removedDirty;
    });
  }

  function snapshot() {
    expireLeases();
    return {
      version: 1,
      mutation_active: Boolean(state.mutation),
      mutation_request_id: state.mutation?.request_id || "",
      mutation_tab_id: state.mutation?.tab_id || null,
      mutation_expires_at: state.mutation?.expires_at || null,
      window_creation_active: Boolean(state.windowPermit),
      pending_window_verification: state.pendingWindows.size,
      pending_window_tab_ids: [...state.pendingWindows.keys()].slice(0, 32),
      dirty_composer_tabs: state.dirtyTabs.size,
      dirty_composer_tab_ids: [...state.dirtyTabs.keys()].slice(0, 32),
      acquire_busy: state.acquire_busy,
      window_open_busy: state.window_open_busy,
      storage_available: state.storageAvailable,
    };
  }

  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    const type = String(message?.type || "");
    if (![
      "chat2api.composer-profile.acquire",
      "chat2api.composer-profile.renew",
      "chat2api.composer-profile.release",
      "chat2api.composer-profile.mark-dirty",
      "chat2api.composer-profile.mark-clean",
    ].includes(type)) return false;
    if (!validTab(sender)) {
      sendResponse({ ok: false, error: "invalid_composer_profile_sender" });
      return false;
    }
    const senderTabId = Number(sender.tab.id);
    if (type === "chat2api.composer-profile.mark-dirty"
        && Number(message.tabId) !== senderTabId) {
      sendResponse({ ok: false, error: "composer_dirty_tab_mismatch" });
      return false;
    }
    if (type === "chat2api.composer-profile.mark-clean"
        && Number(message.tabId) !== senderTabId) {
      sendResponse({ ok: false, error: "composer_clean_tab_mismatch" });
      return false;
    }
    const task = type === "chat2api.composer-profile.acquire"
      ? acquireMutationLease(message.requestId, message.purpose, sender)
      : type === "chat2api.composer-profile.renew"
        ? renewMutationLease(message.requestId, message.token, sender)
        : type === "chat2api.composer-profile.release"
          ? releaseMutationLease(message.requestId, message.token, sender)
          : type === "chat2api.composer-profile.mark-dirty"
            ? markComposerDirty(senderTabId, message.requestId, message.reason, message.chars)
            : clearDirtyComposer(senderTabId, true);
    Promise.resolve(task).then(sendResponse).catch(error => sendResponse({
      ok: false, error: String(error?.message || error).slice(0, 180),
    }));
    return true;
  });

  chrome.tabs.onRemoved.addListener(tabId => { markWindowRemoved(tabId).catch(() => {}); });
  chrome.windows.onRemoved.addListener(windowId => {
    for (const [tabId, row] of state.pendingWindows) {
      if (row.window_id === Number(windowId)) markWindowRemoved(tabId).catch(() => {});
    }
  });
  chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
    if (!changeInfo.url || !state.mutation || state.mutation.tab_id !== Number(tabId)) return;
    serial(async () => {
      if (!state.mutation || state.mutation.tab_id !== Number(tabId)) return;
      state.mutation.expires_at = Date.now() + 60 * 1000;
      state.mutation.updated_at = Date.now();
      await persist();
    }).catch(() => {});
  });

  state.acquireMutationLease = acquireMutationLease;
  state.renewMutationLease = renewMutationLease;
  state.releaseMutationLease = releaseMutationLease;
  state.tryAcquireWindowPermit = tryAcquireWindowPermit;
  state.registerPendingWindow = registerPendingWindow;
  state.releaseWindowPermit = releaseWindowPermit;
  state.markWindowReady = markWindowReady;
  state.markComposerDirty = markComposerDirty;
  state.clearDirtyComposer = clearDirtyComposer;
  state.markWindowRemoved = markWindowRemoved;
  state.snapshot = snapshot;
  hydrate().catch(() => {});
})();
