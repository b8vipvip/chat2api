(() => {
  const KEY = "__CHAT2API_WINDOW_OPEN_STAGGER_V85__";
  if (globalThis[KEY]) return;

  const REVISION = 85;
  const MIN_INTERVAL_MS = 15 * 1000;
  const COORDINATOR_KEY = "__CHAT2API_COMPOSER_WINDOW_COORDINATOR_V1__";
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
  const state = {
    revision: REVISION,
    min_interval_ms: MIN_INTERVAL_MS,
    last_started_at: 0,
    sequence: 0,
    tail: Promise.resolve(),
    last: null,
  };

  async function acquirePermit(reason, deferIfBusy = false) {
    const coordinator = globalThis[COORDINATOR_KEY];
    if (!coordinator || typeof coordinator.tryAcquireWindowPermit !== "function") {
      throw new Error("Worker-wide composer/window coordinator is unavailable");
    }
    const deadline = Date.now() + 180000;
    while (Date.now() < deadline) {
      const result = await coordinator.tryAcquireWindowPermit(reason);
      if (result?.ok === true && result.token) return result.token;
      if (result?.busy !== true) {
        throw new Error(String(result?.error || "Worker-wide window creation permit unavailable"));
      }
      if (deferIfBusy) {
        const error = new Error("Pool window creation deferred until the active composer mutation or pending page verification settles");
        error.code = "worker_composer_submit_pending";
        error.composer_busy_reason = String(result.reason || "profile_busy");
        throw error;
      }
      await delay(50);
    }
    const error = new Error("Window operation deferred: another tab is writing a prompt or a new page is not verified empty");
    error.code = "worker_composer_profile_busy";
    throw error;
  }

  async function withComposerWindowPermit(reason, task, deferIfBusy = false) {
    const coordinator = globalThis[COORDINATOR_KEY];
    const token = await acquirePermit(reason, deferIfBusy);
    const registerPendingWindow = async (tabId, windowId, detail = reason) =>
      coordinator.registerPendingWindow(token, tabId, windowId, detail);
    try {
      return await task({ registerPendingWindow });
    } finally {
      await coordinator.releaseWindowPermit(token).catch(() => false);
    }
  }

  async function create(options = {}, meta = {}) {
    const run = async () => {
      const now = Date.now();
      const waitMs = Math.max(0, Number(state.last_started_at || 0) + MIN_INTERVAL_MS - now);
      if (waitMs > 0) await delay(waitMs);

      // Acquire after the stagger delay, then hold the permit through the
      // final guard, storage write, Chrome create and pending-tab registration.
      // This closes the TOCTOU gap between beforeCreate and windows.create.
      const reason = String(meta?.reason || "managed-chatgpt-window");
      return withComposerWindowPermit(reason, async ({ registerPendingWindow }) => {
        if (typeof meta.beforeCreate === "function") await meta.beforeCreate();
        const startedAt = Date.now();
        state.last_started_at = startedAt;
        state.sequence += 1;
        state.last = {
          sequence: state.sequence,
          reason,
          waited_ms: waitMs,
          started_at_ms: startedAt,
          min_interval_ms: MIN_INTERVAL_MS,
          composer_coordinator_revision: 1,
        };
        await chrome.storage.local.set({ chat2apiWindowOpenStaggerV85: state.last }).catch(() => {});
        const created = await chrome.windows.create(options);
        if (meta.trackComposerReady === true) {
          let tab = Array.isArray(created?.tabs)
            ? created.tabs.find(item => Number.isInteger(item?.id)) : null;
          if (!tab && Number.isInteger(created?.id)) {
            const tabs = await chrome.tabs.query({ windowId: created.id }).catch(() => []);
            tab = tabs.find(item => Number.isInteger(item?.id)) || null;
          }
          if (!Number.isInteger(tab?.id) || !Number.isInteger(created?.id)
              || !await registerPendingWindow(tab.id, created.id, reason)) {
            if (Number.isInteger(created?.id)) await chrome.windows.remove(created.id).catch(() => {});
            const error = new Error("New Worker window could not be registered for composer-empty verification");
            error.code = "worker_window_composer_verification_untracked";
            throw error;
          }
        }
        return created;
      }, meta.deferIfBusy === true);
    };
    const task = state.tail.then(run, run);
    state.tail = task.then(() => undefined, () => undefined);
    return task;
  }

  globalThis[KEY] = state;
  globalThis.chat2apiWithComposerWindowPermit = withComposerWindowPermit;
  globalThis.chat2apiCreateWindowStaggered = create;
})();
