(() => {
  const KEY = "__CHAT2API_ADMIN_WINDOW_MANAGER_V88__";
  if (globalThis[KEY]) return;
  const state = {
    revision: 154,
    navigation_revision: 94,
    truth_revision: 90,
    structural_owner: "window-manager-only",
    active: [],
    closed: [],
    workers: [],
    truth: null,
    signature: "",
    timer: null,
    refreshPromise: null,
    refreshController: null,
    refreshEpoch: 0,
    truthFresh: false,
    refreshFailed: false,
    started: false,
  };
  globalThis[KEY] = state;
  let sessionStamp = null;

  const POLL_MS = 2500;
  const FETCH_TIMEOUT_MS = 8000;
  const esc = value => String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");

  function statusLabel(row, closed = false) {
    if (closed || String(row?.status || "") === "closed") return "已关闭";
    const value = String(row?.status || "");
    if (value === "ready") return "可接待";
    if (value === "in_use" || value === "leased") {
      const name = String(row?.api_key_name || row?.route_key || "").trim();
      return `正在接待${name || "API请求"}`;
    }
    if (value === "loading") return "加载中";
    if (value === "runtime_pending") return "运行时待就绪";
    return value || "-";
  }

  const formatTime = value => {
    const ms = Number(value || 0);
    if (!Number.isFinite(ms) || ms <= 0) return "-";
    try {
      return new Intl.DateTimeFormat("zh-CN", {
        year:"numeric", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", second:"2-digit", hour12:false,
      }).format(new Date(ms));
    } catch (_) { return new Date(ms).toLocaleString(); }
  };

  function isActive() {
    return Boolean(document.getElementById("view-window-manager")?.classList.contains("active"));
  }

  function hasWindowAccess() { return sessionStamp !== null; }

  function syncWindowNavigation() {
    const button = document.querySelector('.nav button[data-view="window-manager"]');
    if (button) {
      button.hidden = !hasWindowAccess();
      button.disabled = !hasWindowAccess();
    }
    const refreshButton = document.getElementById("wmRefresh");
    if (refreshButton) refreshButton.disabled = !hasWindowAccess();
  }

  function clearSessionSnapshot() {
    state.active = [];
    state.closed = [];
    state.workers = [];
    state.truth = null;
    state.signature = "";
    state.truthFresh = false;
    state.refreshFailed = false;
    const dialog = document.getElementById("wmScreenshotDialog");
    if (dialog?.open) dialog.close();
    document.getElementById("wmScreenshotImage")?.removeAttribute("src");
    for (const id of ["wmScreenshotTitle", "wmScreenshotMeta"]) {
      const item = document.getElementById(id);
      if (item) item.textContent = "";
    }
    if (state.started) render();
  }

  function acceptSession(session) {
    const stamp = session?.authenticated === true && session.role === "super_admin"
      && typeof session.username === "string" && session.username
      ? session.username : null;
    const changed = stamp !== sessionStamp;
    if (changed) {
      sessionStamp = stamp;
      stopPolling();
      clearSessionSnapshot();
    }
    if (state.started) {
      syncWindowNavigation();
      if (changed && hasWindowAccess() && location.hash === "#window-manager") showWindowManager();
    }
  }

  // Use the same server-authenticated session events as the rest of the admin
  // console; this UI gate never replaces the backend cookie/RBAC checks.
  window.addEventListener("chat2api-admin-session-changed", event => acceptSession(event.detail));

  function stopPolling() {
    if (state.timer !== null) { clearTimeout(state.timer); state.timer = null; }
    // Invalidate callbacks before abort: a queued response/body completion
    // must not repaint the next visit to this view or block its fresh query.
    state.refreshEpoch++;
    const previous = state.refreshController;
    state.refreshController = null;
    state.refreshPromise = null;
    if (previous) { try { previous.abort(); } catch (_) {} }
    if (state.truthFresh) {
      state.truthFresh = false;
      if (isActive()) render();
    }
  }

  function schedulePoll(delay = POLL_MS) {
    if (state.timer !== null) clearTimeout(state.timer);
    state.timer = null;
    if (!hasWindowAccess() || !isActive() || document.hidden) return;
    state.timer = setTimeout(async () => {
      state.timer = null;
      if (!hasWindowAccess() || !isActive() || document.hidden) return;
      const epoch = state.refreshEpoch;
      await refresh(false);
      if (epoch === state.refreshEpoch && isActive() && !document.hidden) schedulePoll(POLL_MS);
    }, Math.max(250, Number(delay || POLL_MS)));
  }

  function installView() {
    const nav = document.querySelector(".nav");
    const content = document.querySelector(".content");
    if (!nav || !content) return false;

    if (!nav.querySelector('[data-view="window-manager"]')) {
      const button = document.createElement("button");
      button.dataset.view = "window-manager";
      button.textContent = "窗口管理";
      button.addEventListener("click", () => showWindowManager());
      const requests = nav.querySelector('[data-view="requests"]');
      if (requests?.nextSibling) nav.insertBefore(button, requests.nextSibling);
      else nav.appendChild(button);
    }

    if (!document.getElementById("view-window-manager")) {
      const section = document.createElement("section");
      section.className = "view";
      section.id = "view-window-manager";
      section.innerHTML = `
        <div class="panel">
          <div style="display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap">
            <div><h2 style="margin:0">窗口管理</h2><div class="muted">窗口数量 N 是该 Worker 需要保持打开的物理窗口总数。实际生成并发上限还受账号策略限制，可能低于 N（例如 Free 账号同时只执行 1 个生成请求）；达到实际并发上限后，新请求进入队列。空闲物理窗口会继续预热，不会额外创建第 N+1 个窗口。</div></div>
            <button class="action" id="wmRefresh">刷新</button>
          </div>
          <div id="wmTruthStatus" class="muted" style="margin-top:10px"></div>
          <div id="wmSchedulerCapacity" style="margin:12px 0"></div>
          <h3>当前窗口</h3>
          <div class="scroll"><table><thead><tr><th>窗口标识</th><th>设备名称</th><th>请求ID</th><th>开启时间</th><th>状态</th><th>截图当前界面</th><th>查看</th></tr></thead><tbody id="wmActiveBody"></tbody></table></div>
          <h3 style="margin-top:22px">已关闭窗口</h3>
          <div class="scroll"><table><thead><tr><th>窗口标识</th><th>设备名称</th><th>请求ID</th><th>开启时间</th><th>状态</th><th>截图当前界面</th><th>查看</th></tr></thead><tbody id="wmClosedBody"></tbody></table></div>
        </div>`;
      content.appendChild(section);
      section.querySelector("#wmRefresh")?.addEventListener("click", () => {
        const epoch = state.refreshEpoch;
        refresh(true).finally(() => { if (epoch === state.refreshEpoch) schedulePoll(POLL_MS); });
      });
    }
    ensureScreenshotDialog();
    return true;
  }

  function ensureScreenshotDialog() {
    if (document.getElementById("wmScreenshotDialog")) return;
    const dialog = document.createElement("dialog");
    dialog.id = "wmScreenshotDialog";
    dialog.innerHTML = `<div class="dialogHead"><b id="wmScreenshotTitle">窗口截图</b><button class="action" data-close>关闭</button></div><div class="dialogBody"><div id="wmScreenshotMeta" class="muted" style="margin-bottom:10px"></div><img id="wmScreenshotImage" alt="Worker window screenshot" style="display:block;max-width:100%;height:auto;margin:auto;border:1px solid var(--line);border-radius:10px"></div>`;
    dialog.querySelector("[data-close]")?.addEventListener("click", () => dialog.close());
    document.body.appendChild(dialog);
  }

  function showWindowManager() {
    if (!hasWindowAccess() || !installView()) return;
    document.querySelectorAll(".view").forEach(view => view.classList.toggle("active", view.id === "view-window-manager"));
    document.querySelectorAll(".nav button").forEach(button => button.classList.toggle("active", button.dataset.view === "window-manager"));
    const title = document.getElementById("pageTitle");
    if (title) title.textContent = "窗口管理";
    if (location.hash !== "#window-manager") location.hash = "window-manager";
    const epoch = state.refreshEpoch;
    refresh(true).finally(() => { if (epoch === state.refreshEpoch) schedulePoll(POLL_MS); });
  }

  function windowIdentity(clientId, windowNo) {
    const workerTail = String(clientId || "").trim().slice(-4) || "????";
    const localNo = Number(windowNo);
    return Number.isFinite(localNo) && localNo > 0 ? `${workerTail}#${localNo}` : "-";
  }

  function rowHtml(row, closed = false) {
    const clientId = String(row.client_id || "");
    const windowId = Number(row.window_id);
    const hasShot = String(row.screenshot_data_url || "").startsWith("data:image/");
    const device = String(row.device_name || row.device_code_id || clientId || "-");
    const req = String(row.request_id || "-");
    const canCapture = hasWindowAccess() && state.truthFresh && !closed && row.worker_online !== false && row.live_verified !== false && clientId && Number.isInteger(windowId);
    const leased = row.status === "leased" || row.status === "in_use";
    const title = [
      `window_id=${windowId}`,
      row.source ? `source=${row.source}` : "",
      row.api_key_name ? `api_key=${row.api_key_name}` : "",
      Number(row.lease_until_ms || 0) > 0 ? `lease_until=${formatTime(row.lease_until_ms)}` : "",
      row.live_verified === true ? "physical_truth=v89" : "",
      row.screenshot_error ? `截图错误=${row.screenshot_error}` : "",
    ].filter(Boolean).join(" · ");
    return `<tr data-client="${esc(clientId)}" data-window="${esc(windowId)}" title="${esc(title)}">
      <td>${esc(windowIdentity(clientId, row.window_no))}</td>
      <td>${esc(device)}</td>
      <td><code>${esc(req)}</code></td>
      <td>${esc(formatTime(row.opened_at_ms))}</td>
      <td><span class="pill ${row.status === "ready" ? "ok" : leased ? "warn" : ""}">${esc(statusLabel(row, closed))}</span></td>
      <td>${canCapture ? '<button class="action" data-capture>截图</button>' : "-"}</td>
      <td>${hasShot ? `<button class="action" data-view-shot>查看${row.screenshot_at_ms ? ` · ${esc(formatTime(row.screenshot_at_ms))}` : ""}</button>` : `<span class="muted">${row.screenshot_error ? esc(row.screenshot_error) : "暂无截图"}</span>`}</td>
    </tr>`;
  }

  function bindRows(root, rows, closed) {
    if (!root) return;
    root.innerHTML = rows.length ? rows.map(row => rowHtml(row, closed)).join("") : '<tr><td colspan="7" class="muted">暂无窗口</td></tr>';
    root.querySelectorAll("tr[data-window]").forEach((tr, index) => {
      const row = rows[index];
      tr.querySelector("[data-capture]")?.addEventListener("click", event => { event.preventDefault(); capture(row, event.currentTarget); });
      tr.querySelector("[data-view-shot]")?.addEventListener("click", event => { event.preventDefault(); viewScreenshot(row); });
    });
  }

  function renderTruthStatus() {
    const box = document.getElementById("wmTruthStatus");
    if (!box) return;
    if (!hasWindowAccess()) {
      box.className = "warnText";
      box.textContent = "请登录有权限的管理员账号后核验窗口状态。";
      return;
    }
    if (!state.truthFresh) {
      box.className = "warnText";
      box.textContent = state.refreshFailed
        ? "窗口刷新失败：当前状态未核验，保留的窗口信息仅为上次快照。"
        : "正在等待当前窗口状态核验，保留的窗口信息仅为上次快照。";
      return;
    }
    const truth = state.truth && typeof state.truth === "object" ? state.truth : {};
    const online = Math.max(0, Number(truth.online_workers || 0));
    const verified = Math.max(0, Number(truth.verified_workers || 0));
    const unverified = Math.max(0, Number(truth.unverified_workers || 0));
    const standby = Math.max(0, Number(truth.standby_windows || 0));
    const leased = Math.max(0, Number(truth.leased_route_windows || 0));
    const inUse = Math.max(0, Number(truth.in_use_windows || 0));
    const currentWindows = Math.max(0, Number(truth.current_windows ?? (standby + leased + inUse)));
    if (Number(state.truth_revision || 0) < 90) {
      box.className = "warnText";
      box.textContent = "当前服务端尚未启用实时物理窗口核验。";
      return;
    }
    if (online <= 0) {
      box.className = "muted";
      box.textContent = "实时物理核验：暂无在线 Worker。历史缓存不会计入当前窗口数。";
      return;
    }
    box.className = unverified > 0 ? "warnText" : "muted";
    const scheduled = Math.max(0, Number(truth.scheduler_used_units || 0));
    const generationLimit = Math.max(0, Number(truth.scheduler_generation_limit_units ?? truth.scheduler_limit_units ?? 0));
    const queued = Math.max(0, Number(truth.scheduler_queued_requests || 0));
    box.textContent = `实时物理核验：${verified}/${online} 个在线 Worker 已核验；当前打开窗口 ${currentWindows} 个（空闲 ${standby}、执行中 ${inUse}、会话租约 ${leased}）；生成并发 ${scheduled}/${generationLimit}，排队 ${queued} 个。${unverified > 0 ? `另有 ${unverified} 个 Worker 未完成核验。` : ""}`;
  }

  function renderCapacityControls() {
    const box = document.getElementById("wmSchedulerCapacity");
    if (!box) return;
    box.replaceChildren();
    const note = document.createElement("div");
    note.className = "muted";
    note.textContent = "窗口数量 N 是保持打开的物理窗口数；实际生成并发上限由账号策略和窗口配置共同决定，可能低于 N（例如 Free 账号同一时间只执行 1 个生成请求）。达到实际并发上限后，新请求排队，空闲窗口仍保持预热。";
    box.appendChild(note);
    for (const worker of state.workers.filter(row => row.online && row.live_verified)) {
      const line = document.createElement("div");
      line.style.marginTop = "8px";
      const total = Number(worker.current_window_count ?? worker.cached_active_count ?? 0);
      const inUse = Number(worker.in_use_window_count || 0);
      const idle = Number(worker.standby_window_count || 0);
      const windowCount = Number(worker.window_count || worker.scheduler_baseline_total || 0);
      const queued = Number(worker.scheduler_queued_requests || 0);
      const used = Number(worker.scheduler_used_units || 0);
      const generationLimit = Number(worker.scheduler_generation_limit_units ?? worker.scheduler_limit_units ?? windowCount);
      line.textContent = `${worker.device_name || worker.client_id} · 物理窗口 ${windowCount} · 当前窗口 ${total} · 执行 ${inUse} · 空闲 ${idle} · 生成并发 ${used}/${generationLimit} · 排队 ${queued}`;
      box.appendChild(line);
    }
  }

  function render() {
    bindRows(document.getElementById("wmActiveBody"), state.active, false);
    bindRows(document.getElementById("wmClosedBody"), state.closed, true);
    renderTruthStatus();
    renderCapacityControls();
  }

  async function refresh(force = false) {
    if (!hasWindowAccess() || !isActive() || document.hidden) return null;
    if (state.refreshPromise) return state.refreshPromise;
    const epoch = state.refreshEpoch;
    const controller = new AbortController();
    const isCurrent = () => hasWindowAccess() && state.refreshEpoch === epoch && isActive() && !document.hidden;
    const markFailure = () => {
      if (!isCurrent()) return;
      // Keep the previous read-only snapshot, but do not present its proof
      // or capture controls as live after a failed refresh.
      const wasFresh = state.truthFresh;
      state.truthFresh = false;
      state.refreshFailed = true;
      if (wasFresh) render();
      else renderTruthStatus();
    };
    if (!state.truthFresh) renderTruthStatus();
    const timeout = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
    state.refreshController = controller;
    const task = (async () => {
      try {
        const response = await fetch("/api/admin/window-manager", {credentials:"same-origin", cache:"no-store", signal:controller.signal});
        if (!response.ok) {
          if (isCurrent() && (response.status === 401 || response.status === 403)) {
            acceptSession(null);
            return null;
          }
          markFailure();
          if (force) console.warn("window manager refresh failed", response.status);
          return null;
        }
        const payload = await response.json();
        if (!isCurrent()) return null;
        if (controller.signal.aborted) { markFailure(); return null; }
        const active = Array.isArray(payload.active) ? payload.active : [];
        const closed = Array.isArray(payload.closed) ? payload.closed : [];
        const workers = Array.isArray(payload.workers) ? payload.workers : [];
        const truth = payload.truth && typeof payload.truth === "object" ? payload.truth : null;
        const truthRevision = Number(payload.truth_revision || 0);
        const signature = JSON.stringify([
          truthRevision, truth,
          workers.map(row => [row.client_id, row.live_verified, row.truth_status, row.current_window_count, row.window_count, row.standby_window_count, row.leased_route_window_count, row.scheduler_limit_units, row.scheduler_generation_limit_units, row.scheduler_used_units, row.scheduler_queued_requests]),
          active.map(row => [row.client_id, row.window_no, row.status, row.request_id, row.route_key, row.api_key_name, row.lease_until_ms, row.screenshot_at_ms]),
          closed.map(row => [row.client_id, row.window_no, row.closed_at_ms, row.screenshot_at_ms]),
        ]);
        state.active = active;
        state.closed = closed;
        state.workers = workers;
        state.truth = truth;
        state.truth_revision = truthRevision;
        const wasFresh = state.truthFresh;
        state.truthFresh = true;
        state.refreshFailed = false;
        if (force || !wasFresh || signature !== state.signature) {
          state.signature = signature;
          render();
        } else renderTruthStatus();
        return payload;
      } catch (error) {
        markFailure();
        if (error?.name !== "AbortError" && force) console.warn("window manager refresh failed", error);
        return null;
      } finally {
        clearTimeout(timeout);
        if (state.refreshController === controller) state.refreshController = null;
      }
    })();
    state.refreshPromise = task;
    try { return await task; } finally { if (state.refreshPromise === task) state.refreshPromise = null; }
  }

  async function capture(row, button) {
    if (!hasWindowAccess() || !state.truthFresh || !row?.client_id || !Number.isInteger(Number(row.window_id))) return;
    const epoch = state.refreshEpoch;
    const isCurrent = () => hasWindowAccess() && epoch === state.refreshEpoch && isActive() && !document.hidden;
    const original = button?.textContent || "截图";
    if (button) { button.disabled = true; button.textContent = "截图中…"; }
    try {
      const response = await fetch(`/api/admin/window-manager/${encodeURIComponent(row.client_id)}/${encodeURIComponent(row.window_id)}/capture`, {method:"POST", credentials:"same-origin", cache:"no-store"});
      if (!response.ok) {
        if (isCurrent() && (response.status === 401 || response.status === 403)) {
          acceptSession(null);
          return;
        }
        let detail = `HTTP ${response.status}`;
        try { detail = (await response.json()).detail || detail; } catch (_) {}
        throw new Error(detail);
      }
      if (!isCurrent()) return;
      const before = Number(row.screenshot_at_ms || 0);
      for (let attempt = 0; attempt < 10; attempt += 1) {
        await new Promise(resolve => setTimeout(resolve, 350));
        if (!isCurrent()) break;
        await refresh(true);
        if (!isCurrent()) break;
        if (!state.truthFresh) continue;
        const updated = state.active.find(item => item.client_id === row.client_id && Number(item.window_id) === Number(row.window_id));
        if (Number(updated?.screenshot_at_ms || 0) > before) { viewScreenshot(updated); break; }
      }
    } catch (error) {
      if (isCurrent()) alert(`截图失败：${String(error?.message || error)}`);
    } finally {
      if (button) { button.disabled = false; button.textContent = original; }
      if (isCurrent()) schedulePoll(POLL_MS);
    }
  }

  function viewScreenshot(row) {
    if (!hasWindowAccess()) return;
    const dialog = document.getElementById("wmScreenshotDialog");
    const image = document.getElementById("wmScreenshotImage");
    const title = document.getElementById("wmScreenshotTitle");
    const meta = document.getElementById("wmScreenshotMeta");
    if (!dialog || !image || !String(row?.screenshot_data_url || "").startsWith("data:image/")) return;
    if (title) title.textContent = `窗口 #${row.window_no || "-"} · ${row.device_name || row.device_code_id || row.client_id || "Worker"}`;
    if (meta) meta.textContent = `窗口 ID：${row.window_id} · 截图时间：${formatTime(row.screenshot_at_ms)} · 状态：${statusLabel(row, false)}`;
    image.src = row.screenshot_data_url;
    dialog.showModal();
  }

  function installNavigationLifecycle() {
    document.addEventListener("click", event => {
      const button = event.target?.closest?.(".nav button[data-view]");
      if (!button) return;
      if (String(button.dataset.view || "") !== "window-manager") stopPolling();
    }, true);
    window.addEventListener("hashchange", () => {
      const view = (location.hash || "").slice(1);
      if (view !== "window-manager") stopPolling();
      else if (isActive()) schedulePoll(0);
    });
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) stopPolling();
      else if (isActive()) schedulePoll(0);
    });
  }

  function start() {
    if (!installView()) { setTimeout(start, 100); return; }
    installNavigationLifecycle();
    // If this deferred asset arrived after the session event, replay the
    // control plane's already-resolved in-memory state (no extra network call).
    const snapshot = window.chat2apiAdminSessionSnapshot?.();
    if (snapshot) acceptSession(snapshot);
    state.started = true;
    syncWindowNavigation();
    if (hasWindowAccess() && (location.hash || "").slice(1) === "window-manager") showWindowManager();
    else if (isActive()) renderTruthStatus();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, {once:true});
  else start();
})();
