(() => {
  if (globalThis.__CHAT2API_SERVER_UPDATE_UI__) return;
  globalThis.__CHAT2API_SERVER_UPDATE_UI__ = {version: 3};

  const nav = document.querySelector(".nav");
  const content = document.querySelector(".content");
  if (!nav || !content) return;

  const button = document.createElement("button");
  button.dataset.view = "updates";
  button.textContent = "版本更新";
  nav.appendChild(button);

  const view = document.createElement("section");
  view.className = "view";
  view.id = "view-updates";
  view.innerHTML = `
    <div class="grid" style="grid-template-columns:repeat(4,minmax(150px,1fr))">
      <div class="card"><div class="muted">Server Runtime</div><div class="n" id="updRuntime">-</div></div>
      <div class="card"><div class="muted">Chrome Bundle</div><div class="n" id="updBundle">-</div></div>
      <div class="card"><div class="muted">当前提交</div><div class="n" id="updLocalCommit" style="font-size:18px">-</div></div>
      <div class="card"><div class="muted">GitHub main</div><div class="n" id="updRemoteCommit" style="font-size:18px">-</div></div>
    </div>

    <div class="panel" id="updSummaryPanel">
      <div style="display:flex;justify-content:space-between;gap:18px;align-items:flex-start;flex-wrap:wrap">
        <div style="min-width:280px;flex:1">
          <div class="muted">服务端更新状态</div>
          <h2 id="updHeadline" style="margin:6px 0">正在检查…</h2>
          <div id="updSummary" class="muted">正在读取本地部署信息与 GitHub main。</div>
        </div>
        <div class="toolbar" style="margin:0">
          <button class="action" id="updCheck">重新检查 GitHub</button>
          <button class="action" id="updPin">定版</button>
          <button class="action good" id="updStart">检查并智能更新</button>
        </div>
      </div>
      <div style="display:none">
        <label style="display:flex;align-items:center;gap:9px;cursor:pointer">
          <input id="updUseBuildCache" type="checkbox" checked>
          <span><b>使用 Docker 构建缓存（推荐）</b> <span class="muted">复用现有 BuildKit/镜像层和 pip 缓存，通常可显著缩短更新；取消勾选才会执行 --no-cache 全量重建。</span></span>
        </label>
      </div>
      <label style="display:flex;align-items:center;gap:9px;cursor:pointer;margin-top:12px">
        <input id="updUseEngineProgress" type="checkbox">
        <span><b>本次启用 Engine 字节级下载进度</b> <span class="muted">适用于默认本地 Docker Socket 的正式 GHCR 镜像；保持原超时、校验、本地构建回退。未勾选则使用默认路径。</span></span>
      </label>
      <div id="updRemoteMessage" class="codebox" style="margin-top:12px;display:none"></div>
    </div>

    <div class="panel" id="updInstallerPanel" style="margin-top:14px;display:none">
      <h3>首次启用：安装主机更新助手</h3>
      <p class="muted">chat2api 运行在 Docker 容器内。为避免把 Docker Socket 或宿主机 root 权限直接暴露给 Web 容器，自动更新采用 <b>systemd.path + 固定更新脚本</b>。只需要在宿主机执行一次下面的命令；之后即可一直在本页更新。</p>
      <div class="codebox"><code id="updInstallCommand">sudo bash /opt/chat2api/scripts/install_chat2api_server_updater.sh</code></div>
      <div class="toolbar" style="margin-top:10px"><button class="action" id="updCopyInstall">复制安装命令</button></div>
    </div>

    <div class="panel" id="updProgressPanel" style="margin-top:14px;display:none">
      <div style="display:flex;justify-content:space-between;gap:12px;align-items:center">
        <div><h3 style="margin:0">更新进度</h3><div class="muted" id="updProgressMessage">等待任务状态…</div></div>
        <span class="pill" id="updStatusPill">idle</span>
      </div>
      <div style="display:flex;align-items:center;gap:12px;margin:15px 0 8px">
        <div style="height:11px;flex:1;background:#07101e;border:1px solid var(--line);border-radius:999px;overflow:hidden"><div id="updProgressBar" style="height:100%;width:0%;background:var(--accent);transition:width .3s ease"></div></div>
        <strong id="updProgressPercent" style="min-width:48px;text-align:right">0%</strong>
      </div>
      <div class="grid" style="grid-template-columns:repeat(4,minmax(150px,1fr));margin-top:12px">
        <div class="card"><div class="muted">阶段</div><div id="updStage">-</div></div>
        <div class="card"><div class="muted">任务 ID</div><div><code id="updRequestId">-</code></div></div>
        <div class="card"><div class="muted">目标提交</div><div><code id="updTargetCommit">-</code></div></div>
        <div class="card"><div class="muted">回滚</div><div id="updRollback">-</div></div>
      </div>
      <div class="grid" style="grid-template-columns:repeat(4,minmax(150px,1fr));margin-top:10px">
        <div class="card"><div class="muted">CI 校验</div><div id="updCiStatus">未开始</div></div>
        <div class="card"><div class="muted">失败检查</div><div id="updFailedCheck" style="overflow-wrap:anywhere">-</div></div>
        <div class="card" style="grid-column:span 2"><div class="muted">失败原因</div><div id="updErrorDetail" style="overflow-wrap:anywhere;white-space:pre-wrap">无</div></div>
        <div class="card"><div class="muted">回滚结果</div><div id="updRollbackResult">无需回滚</div></div>
      </div>
      <div class="grid" style="grid-template-columns:repeat(3,minmax(150px,1fr));margin-top:10px">
        <div class="card"><div class="muted">本次请求镜像拉取方式</div><div id="updRequestedPullMode">未记录</div></div>
        <div class="card"><div class="muted">已准备镜像来源</div><div id="updPreparedImageSource">未记录</div></div>
        <div class="card"><div class="muted">实际部署镜像来源</div><div id="updDeployedImageSource">未记录</div></div>
      </div>
      <h4>最近执行日志</h4>
      <pre id="updLogs" style="max-height:380px;overflow:auto;white-space:pre-wrap;word-break:break-word;background:#07101e;border:1px solid var(--line);border-radius:10px;padding:12px;font-size:12px;line-height:1.5">暂无日志</pre>
      <div id="updReconnect" class="warnText" style="display:none;margin-top:10px">服务正在重建/重启，控制台暂时无法连接；页面会自动重试。</div>
    </div>

    <div class="panel" id="updPinsPanel" style="margin-top:14px">
      <div style="display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap">
        <div><h3 style="margin:0">定版列表</h3><div class="muted">备份服务器当前运行 Commit 对应的 Git Bundle，并记录完整 SHA 与 SHA-256；恢复时重新校验备份、执行精确 SHA CI、完整镜像构建和健康检查。</div></div>
      </div>
      <div id="updPins" style="display:grid;gap:10px;margin-top:12px"><div class="muted">正在读取定版记录…</div></div>
      <p class="muted" style="margin:12px 0 0">恢复会切换受 Git 管理的代码与版本文件（包括仓库内 docker-compose.yml）；当前 .env、数据库及 data/ 业务数据会保留。本地 docker-compose.yml 覆盖会按更新器的三方合并规则保留。</p>
    </div>

    <div class="panel" style="margin-top:14px">
      <h3>安全边界</h3>
      <ul class="muted">
        <li>网页只能创建固定格式的更新请求，不能提交任意 Shell 命令。</li>
        <li>宿主机更新助手固定更新 <code>/opt/chat2api</code> 的 <code>origin/main</code>，并在更新前检查 tracked 工作区是否干净。</li>
        <li>GPTAuto 按精确 Git SHA 自动分类：允许的运行时代码采用有证据的热修复，依赖或 Worker 变更采用完整镜像构建。</li><li>仅管理员点击后执行部署；热修复前验证 CI、容器源文件与 SHA256，失败按原事务回滚，绝不并行启动第二个更新器。</li>
        <li><code>.env</code> 与 <code>data/</code> 在更新过程中保留，更新状态与日志写入持久化 <code>data/</code>。</li>
        <li>GitHub main 优先通过 Git Smart HTTP 检查，不消耗 GitHub REST API 未认证配额；Git 拉取仍强制 HTTP/1.1 并带重试。</li>
      </ul>
    </div>`;
  content.appendChild(view);

  try { if (typeof titles !== "undefined") titles.updates = "版本更新"; } catch (_) {}

  const $ = id => document.getElementById(id);
  const stageText = {
    queued: "排队等待",
    starting: "初始化",
    preflight: "环境检查",
    backup: "备份配置",
    fetch: "拉取 GitHub main",
    checkout: "切换代码",
    build: "构建 Docker 镜像",
    hotfix: "智能运行时热修复",
    strategy: "选择智能更新策略",
    verify: "更新证据校验",
    deploy: "启动新容器",
    health: "健康检查",
    rollback: "自动回滚",
    completed: "完成",
    pin: "创建定版备份",
    restore: "恢复定版版本",
  };

  let active = false;
  let overviewEpoch = 0;
  let polling = false;
  let lastState = "idle";
  let canPin = false;
  let updateRunning = false;
  let updateStartPending = false;
  let updaterInstalled = false;

  async function callApi(path, opt = {}) {
    if (typeof api === "function") return api(path, opt);
    const response = await fetch(path, {
      method: opt.method || "GET",
      headers: opt.body === undefined ? {} : {"Content-Type": "application/json"},
      body: opt.body === undefined ? undefined : JSON.stringify(opt.body),
      credentials: "same-origin",
      cache: "no-store",
    });
    const text = await response.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch (_) { data = {detail: text}; }
    if (!response.ok) throw new Error(data.detail || `${response.status} ${text}`);
    return data;
  }

  function setText(id, value) {
    const node = $(id);
    if (node) node.textContent = value;
  }

  function renderStatus(data) {
    if (!data) return;
    const state = String(data.status || "idle");
    const running = state === "queued" || state === "running";
    updateRunning = running;
    updaterInstalled = Boolean(data.updater_installed);
    const operation = String(data.operation || "update");
    const imageSources = {"ghcr-verified":"正式 GHCR 不可变镜像（已校验）", "local-build-cache":"本地构建（使用缓存）", "local-build-no-cache":"本地无缓存构建"};
    setText("updRequestedPullMode", !data.request_id || operation !== "update" ? "未记录/不适用" : data.use_engine_progress === true ? "Engine 字节进度（请求）" : data.use_engine_progress === false ? "默认更新路径（请求）" : "未记录");
    setText("updPreparedImageSource", Object.hasOwn(imageSources,data.prepared_image_source) ? imageSources[data.prepared_image_source] : "未记录");
    setText("updDeployedImageSource", Object.hasOwn(imageSources,data.deployed_image_source) ? imageSources[data.deployed_image_source] : "未记录");
    const hasTask = state !== "idle" || data.request_id || (data.logs || []).length;
    $("updProgressPanel").style.display = hasTask ? "" : "none";
    setText("updStatusPill", state);
    $("updStatusPill").className = "pill " + (state === "succeeded" ? "ok" : state === "failed" ? "bad" : running ? "warn" : "");
    const value = Math.max(0, Math.min(Number(data.percent || 0), 100));
    $("updProgressBar").style.width = value + "%";
    $("updProgressBar").style.background = state === "failed" ? "var(--bad)" : state === "succeeded" ? "var(--ok)" : "var(--accent)";
    setText("updProgressPercent", value + "%");
    setText("updProgressMessage", data.message || "等待任务状态…");
    setText("updStage", stageText[data.stage] || data.stage || "-");
    setText("updRequestId", data.request_id || "-");
    setText("updTargetCommit", (data.target_commit || "-").slice(0, 12));
    const rollbackState = String(data.rollback_result || "not_required");
    setText("updRollback",
      rollbackState === "succeeded" || data.rollback_succeeded
        ? `已回滚 ${(data.rollback_commit || "").slice(0, 12)}`
        : rollbackState === "failed" ? "回滚失败"
        : rollbackState === "not_required" ? "未触发" : "回滚进行中");
    const ciLabels = {pending:"等待校验",success:"全部通过",failure:"失败",timeout:"超时",unavailable:"不可用",not_required:"无需校验"};
    setText("updCiStatus", ciLabels[String(data.ci_status || "")] || (data.ci_status || "未开始"));
    setText("updFailedCheck", data.failed_check || "-");
    setText("updErrorDetail", data.error_detail || "无");
    const rollbackLabels = {
      succeeded: `已成功恢复到 ${(data.rollback_commit || "").slice(0, 12)}`,
      failed: "回滚失败，请检查日志并人工确认服务状态",
      not_required: running ? "尚未触发回滚" : state === "succeeded" ? "无需回滚"
        : state === "failed" ? "未触发回滚，请核对实际运行状态" : "未触发回滚",
    };
    setText("updRollbackResult", rollbackLabels[rollbackState] || "状态未知");
    setText("updLogs", Array.isArray(data.logs) && data.logs.length ? data.logs.join("\n") : "暂无日志");
    const log = $("updLogs");
    if (log) log.scrollTop = log.scrollHeight;
    renderStartControls();
    $("updStart").textContent = running ? (operation === "restore" ? "正在恢复定版…" : operation === "pin" ? "正在创建定版…" : operation === "remove-pin" ? "正在移除定版…" : "服务端正在更新…") : "检查并智能更新";
    $("updPin").disabled = running || !canPin;
    $("updPin").textContent = running && operation === "pin" ? "定版中…" : "定版";
    document.querySelectorAll("[data-pin-restore]").forEach(node => { node.disabled = running || node.dataset.available !== "1"; });
    document.querySelectorAll("[data-pin-remove]").forEach(node => {
      node.disabled = running || node.dataset.pending === "1";
    });
    lastState = state;
  }

  function renderStartControls() {
    const locked = updateRunning || updateStartPending;
    $("updStart").disabled = locked || !updaterInstalled;
    $("updUseBuildCache").disabled = locked;
    $("updUseEngineProgress").disabled = locked || !updaterInstalled || !$("updUseBuildCache").checked;
  }

  function renderOverview(data) {
    setText("updRuntime", `v${data.server_runtime_version || "-"}`);
    setText("updBundle", `v${data.chrome_bundle_version || "-"}`);
    setText("updLocalCommit", data.deployed_short_commit || "未记录");
    setText("updRemoteCommit", data.remote?.short_sha || "获取失败");
    canPin = Boolean(data.updater?.installed && /^[a-f0-9]{40}$/.test(data.runtime_code_sha || ""));
    renderPins(data.pinned_releases || []);

    const installed = Boolean(data.updater?.installed);
    $("updInstallerPanel").style.display = installed ? "none" : "";
    setText("updInstallCommand", data.updater?.install_command || "sudo bash /opt/chat2api/scripts/install_chat2api_server_updater.sh");

    const remoteOk = Boolean(data.remote?.ok);
    if (data.runtime_drift && data.deployment?.update_mode !== "checks-only") {
      setText("updHeadline", "注意：运行代码与更新记录存在版本差异");
      const runtime = (data.runtime_code_sha || "").slice(0, 12) || "未确认";
      const deployed = (data.deployed_commit || "").slice(0, 12) || "未记录";
      setText("updSummary", `实际运行 ${runtime}，部署记录 ${deployed}。请核对实际运行版本与更新记录。` +
        (remoteOk ? "" : " GitHub main 检查失败，可稍后重新检查。"));
    } else if (!remoteOk) {
      setText("updHeadline", "GitHub main 检查失败");
      setText("updSummary", data.remote?.error || "暂时无法读取 GitHub main。可以稍后重新检查。");
    } else if (!data.deployed_commit) {
      setText("updHeadline", installed ? "已启用更新助手；尚未记录部署提交" : "需要先安装主机更新助手");
      setText("updSummary", installed
        ? "安装助手后首次刷新通常会写入当前提交；如果仍显示未记录，可重新执行一次安装命令。"
        : "由于服务运行在 Docker 容器里，需要一次性安装宿主机 systemd 更新助手。之后即可网页一键更新。"
      );
    } else if (data.update_available) {
      setText("updHeadline", "发现新的 GitHub main 提交");
      setText("updSummary", `当前 ${(data.deployed_commit || "").slice(0, 12)} → 最新 ${(data.remote.sha || "").slice(0, 12)}。点击后会自动选择热修复或正式构建，并执行健康检查。`);
    } else {
      setText("updHeadline", "当前服务端已经是 GitHub main 最新提交");
      setText("updSummary", `当前提交 ${(data.deployed_commit || "").slice(0, 12)} 与 GitHub main 一致。`);
    }

    const remoteMessage = $("updRemoteMessage");
    if (data.remote?.message) {
      remoteMessage.style.display = "";
      remoteMessage.textContent = data.remote.message;
    } else {
      remoteMessage.style.display = "none";
    }

    renderStatus(data.status || {});
  }

  function formatBytes(value) {
    const bytes = Math.max(0, Number(value || 0));
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
    if (bytes < 1024 * 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(1) + " MB";
    return (bytes / (1024 * 1024 * 1024)).toFixed(2) + " GB";
  }

  function renderPins(pins) {
    const root = $("updPins");
    if (!root) return;
    root.replaceChildren();
    if (!Array.isArray(pins) || !pins.length) {
      const empty = document.createElement("div");
      empty.className = "muted";
      empty.textContent = "尚无定版记录。点击上方「定版」备份当前服务器实际运行的代码版本。";
      root.appendChild(empty);
      return;
    }
    pins.forEach(pin => {
      const card = document.createElement("div");
      card.className = "card";
      card.style.display = "flex";
      card.style.justifyContent = "space-between";
      card.style.alignItems = "center";
      card.style.gap = "14px";
      card.style.flexWrap = "wrap";
      const info = document.createElement("div");
      info.style.minWidth = "240px";
      info.style.flex = "1";
      const title = document.createElement("strong");
      title.textContent = pin.name || (pin.version ? "v" + pin.version : "定版版本");
      const meta = document.createElement("div");
      meta.className = "muted";
      const date = pin.created_at ? new Date(pin.created_at).toLocaleString() : "时间未知";
      const kind = pin.kind === "automatic-rollback" ? "自动保护点" : "手动定版";
      meta.textContent = "v" + (pin.version || "-") + " · SHA " + (pin.short_commit || pin.commit || "-") + " · " + date + " · " + formatBytes(pin.size_bytes) + " · " + kind;
      const state = document.createElement("div");
      state.className = "muted";
      state.textContent = pin.available && pin.verified ? "备份文件存在，恢复时将再次执行完整 SHA-256 校验" : "备份文件缺失或状态异常，已禁止恢复";
      info.append(title, meta, state);
      const restore = document.createElement("button");
      restore.className = "action";
      restore.textContent = "恢复此版本";
      restore.dataset.pinRestore = "1";
      restore.dataset.available = pin.available && pin.verified ? "1" : "0";
      restore.disabled = updateRunning || restore.dataset.available !== "1";
      restore.addEventListener("click", async () => {
        if (updateRunning || restore.dataset.available !== "1") return;
        if (restore.dataset.armed !== "1") {
          restore.dataset.armed = "1";
          restore.textContent = "再次点击确认恢复";
          return;
        }
        restore.disabled = true;
        try {
          await callApi("/api/admin/server-update/restore", {
            method: "POST",
            body: {pin_id: pin.id, confirm: true},
          });
          active = true;
          await loadOverview(false);
          pollStatus();
        } catch (error) {
          restore.dataset.armed = "";
          restore.textContent = "恢复此版本";
          restore.disabled = false;
          alert("提交恢复任务失败：" + (error?.message || error));
        }
      });
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "action";
      remove.textContent = "移除定版";
      remove.dataset.pinRemove = "1";
      remove.disabled = updateRunning;
      const dialog = document.createElement("dialog");
      dialog.setAttribute("aria-label", "确认移除定版");
      dialog.className = "card";
      const warning = document.createElement("p");
      warning.textContent = "永久移除「" + title.textContent + "」？不会影响当前运行版本，但此备份将不能用于恢复。";
      const form = document.createElement("form");
      form.method = "dialog";
      const cancel = document.createElement("button");
      cancel.className = "action";
      cancel.value = "cancel";
      cancel.textContent = "取消";
      cancel.autofocus = true;
      const approve = document.createElement("button");
      approve.className = "action";
      approve.value = "remove";
      approve.textContent = "永久移除";
      form.append(cancel, approve);
      dialog.append(warning, form);
      remove.addEventListener("click", () => {
        if (updateRunning || remove.dataset.pending === "1" || dialog.open) return;
        dialog.returnValue = "";
        dialog.showModal();
      });
      dialog.addEventListener("close", async () => {
        if (dialog.returnValue !== "remove" || updateRunning || remove.dataset.pending === "1") return;
        remove.dataset.pending = "1";
        remove.disabled = true;
        try {
          await callApi("/api/admin/server-update/pins/remove", {
            method: "POST", body: {pin_id: pin.id, confirm: true},
          });
          active = true;
          await loadOverview(false);
          pollStatus();
        } catch (error) {
          alert("移除定版失败：" + (error?.message || error));
        } finally {
          delete remove.dataset.pending;
          remove.disabled = updateRunning;
        }
      });
      card.append(info, restore, remove, dialog);
      root.appendChild(card);
    });
  }

  async function loadOverview(refresh = false) {
    if (!active) return;
    const epoch = ++overviewEpoch;
    try {
      const data = await callApi(`/api/admin/server-update${refresh ? "?refresh=1" : ""}`);
      if (!active || epoch !== overviewEpoch) return;
      renderOverview(data);
    } catch (error) {
      if (!active || epoch !== overviewEpoch) return;
      setText("updHeadline", "版本信息加载失败");
      setText("updSummary", String(error?.message || error));
    }
  }

  async function pollStatus() {
    if (polling) return;
    polling = true;
    while (active) {
      const epoch = overviewEpoch;
      try {
        const data = await callApi("/api/admin/server-update/status");
        if (!active || epoch !== overviewEpoch) continue;
        $("updReconnect").style.display = "none";
        const previousState = lastState;
        renderStatus(data);
        const terminalTransition = ["succeeded", "failed"].includes(String(data.status || "")) && previousState !== data.status;
        if (terminalTransition) await loadOverview(true);
        await new Promise(resolve => setTimeout(resolve, data.status === "queued" || data.status === "running" ? 1000 : 5000));
      } catch (_) {
        if (!active || epoch !== overviewEpoch) continue;
        if (lastState === "queued" || lastState === "running") $("updReconnect").style.display = "";
        await new Promise(resolve => setTimeout(resolve, 1500));
      }
    }
    polling = false;
  }

  $("updCheck").onclick = () => loadOverview(true);
  $("updPin").onclick = async () => {
    if (!canPin || updateRunning) return;
    $("updPin").disabled = true;
    try {
      await callApi("/api/admin/server-update/pin", {method: "POST", body: {}});
      active = true;
      await loadOverview(false);
      pollStatus();
    } catch (error) {
      $("updPin").disabled = false;
      alert("提交定版任务失败：" + (error?.message || error));
    }
  };
  $("updCopyInstall").onclick = async () => {
    const command = $("updInstallCommand").textContent || "";
    try { await navigator.clipboard.writeText(command); setText("updCopyInstall", "已复制"); }
    catch (_) { prompt("复制以下命令", command); }
    setTimeout(() => setText("updCopyInstall", "复制安装命令"), 1200);
  };
  $("updStart").onclick = async () => {
    if (updateStartPending || updateRunning || !updaterInstalled) return;
    updateStartPending = true;
    renderStartControls();
    const useBuildCache = Boolean($("updUseBuildCache")?.checked);
    const useEngineProgress = useBuildCache && Boolean($("updUseEngineProgress")?.checked);
    try {
      await callApi("/api/admin/server-update/start", {method: "POST", body: {
        confirm: true, use_build_cache: useBuildCache, use_engine_progress: useEngineProgress,
      }});
      // A successful submit is acknowledged; keep controls unavailable until
      // the server supplies the current operation state, even if refresh fails.
      updateRunning = true;
      // Opt-in applies to this request only. The task receipt reports the
      // actual requested path and the verified prepared/deployed sources.
      $("updUseEngineProgress").checked = false;
      active = true;
      await loadOverview(false);
      pollStatus();
    } catch (error) {
      alert(`启动更新失败：${error.message}`);
    } finally {
      updateStartPending = false;
      renderStartControls();
    }
  };

  button.addEventListener("click", event => {
    event.preventDefault();
    if (typeof show === "function") show("updates");
    else location.hash = "#updates";
  });

  if (typeof show === "function" && !show.__chat2apiServerUpdateWrapped) {
    const baseShow = show;
    const wrapped = async function(viewName) {
      const result = await baseShow(viewName);
      active = viewName === "updates";
      if (!active) overviewEpoch++;
      if (active) {
        // Show authenticated local task status while the remote commit lookup
        // is still awaited. Both reads retain their existing epoch fences.
        const overview = loadOverview(false);
        pollStatus();
        await overview;
      }
      return result;
    };
    wrapped.__chat2apiServerUpdateWrapped = true;
    show = wrapped;
  }
})();