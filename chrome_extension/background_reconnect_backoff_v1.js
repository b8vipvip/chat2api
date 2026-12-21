(() => {
  const KEY = "__CHAT2API_RECONNECT_BACKOFF_V1__";
  if (globalThis[KEY] || typeof connectSocket !== "function" || typeof scheduleReconnect !== "function") return;

  const connect = connectSocket; // includes the v21 single-flight guard
  const state = { timer: null, attempt: 0, scheduled: 0, joined: 0, fired: 0, lastDelayMs: 0 };
  globalThis[KEY] = state;

  function cancel() {
    if (state.timer !== null) clearTimeout(state.timer);
    state.timer = null;
  }

  // Only the owner calls these hooks. A successful upgrade followed by a
  // rapid disconnect is still a failed attempt, even after server.hello.
  state.opened = connection => {
    cancel();
    connection.backoffOpenedAt = performance.now();
  };
  state.closed = connection => {
    if (performance.now() - connection.backoffOpenedAt >= 30000) state.attempt = 0;
  };
  state.reset = () => {
    cancel();
    state.attempt = 0;
  };

  connectSocket = async function connectWithBackoff(options) {
    if (options?.newIdentity) state.reset();
    if (state.timer !== null) {
      state.joined += 1;
      return;
    }
    return connect();
  };

  scheduleReconnect = function scheduleReconnectWithJitterV1() {
    if (socketReady() || socket?.readyState === 0) return;
    if (state.timer !== null) {
      state.joined += 1;
      return;
    }
    state.attempt = Math.min(state.attempt + 1, 5);
    const nominal = Math.min(30000, 1000 * 2 ** state.attempt);
    const low = nominal * 0.8;
    const high = Math.min(30000, nominal * 1.2);
    state.lastDelayMs = Math.round(low + Math.random() * (high - low));
    state.scheduled += 1;
    const timer = setTimeout(() => {
      if (state.timer !== timer) return;
      state.timer = null;
      state.fired += 1;
      if (socketReady()) return;
      connectSocket().catch(() => scheduleReconnect());
    }, state.lastDelayMs);
    state.timer = timer;
  };
})();
