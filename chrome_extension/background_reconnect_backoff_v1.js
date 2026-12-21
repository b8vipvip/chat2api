(() => {
  const KEY = "__CHAT2API_RECONNECT_BACKOFF_V1__";
  if (globalThis[KEY] || typeof connectSocket !== "function" || typeof scheduleReconnect !== "function") return;

  const baseUpdateState = typeof updateState === "function" ? updateState : null;
  const state = { timer: null, attempt: 0, scheduled: 0, joined: 0, fired: 0, lastDelayMs: 0 };
  globalThis[KEY] = state;

  // A healthy replacement socket must cancel any queued retry and reset the
  // backoff. This wrapper composes with the existing stale-socket state guard.
  if (baseUpdateState) {
    updateState = async function updateStateWithReconnectResetV1(nextState, ...args) {
      if (String(nextState || "") === "connected") {
        state.attempt = 0;
        if (state.timer !== null) clearTimeout(state.timer);
        state.timer = null;
      }
      return baseUpdateState(nextState, ...args);
    };
  }

  // Replace the fixed, synchronized retry schedule with one bounded timer per
  // service worker and randomized exponential backoff. Random jitter prevents
  // a fleet of Workers from reconnecting in lockstep after a server restart.
  scheduleReconnect = function scheduleReconnectWithJitterV1() {
    if (typeof socketReady === "function" && socketReady()) return;
    if (state.timer !== null) {
      state.joined += 1;
      return;
    }
    state.attempt += 1;
    const ceiling = Math.min(30000, 1000 * (2 ** Math.min(state.attempt, 5)));
    const delay = Math.max(500, Math.round(ceiling * (0.8 + Math.random() * 0.4)));
    state.lastDelayMs = delay;
    state.scheduled += 1;
    state.timer = setTimeout(() => {
      state.timer = null;
      state.fired += 1;
      if (typeof socketReady === "function" && socketReady()) return;
      Promise.resolve(connectSocket()).catch(error => console.error("chat2api reconnect failed", error));
    }, delay);
  };
})();
