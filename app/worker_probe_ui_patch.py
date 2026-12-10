"""Install Worker tools navigation after the canonical request-history owner.

No second request-table renderer or request lifecycle interceptors are installed.
"""
from __future__ import annotations

import re
from pathlib import Path

from fastapi import FastAPI

from . import admin as admin_module

PANEL = r'''
<section class="view" id="view-worker-tools">
<style>
#view-worker-tools .native-tool-bar {display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:8px 0}
#view-worker-tools .native-tool-bar input,#view-worker-tools .native-tool-bar select {min-width:0}
#nativePageWorker {width:360px;max-width:100%}
#nativePageRequestId {width:320px;max-width:100%;font-family:monospace}
#nativePageConversationUrl {flex:1 1 360px}
#view-worker-tools .native-tool-details {margin-top:10px}
#view-worker-tools .native-tool-details > summary {cursor:pointer;font-weight:600;padding:8px 0}
#view-worker-tools .native-tool-table {max-height:420px;overflow:auto}
#view-worker-tools .native-tool-table td {vertical-align:middle}
#view-worker-tools .native-id {font-family:monospace;font-size:12px}
#nativePageRecords progress {width:110px;max-width:100%}
#nativePageStatus {margin:6px 0}
#nativePageForeground {width:auto;min-width:0;margin-right:4px}
#nativePageTimeline {margin:8px 0;border:1px solid rgba(125,145,165,.22);border-radius:8px;padding:8px 12px}
#nativePageTimeline ol {margin:6px 0 0 20px;max-height:220px;overflow:auto;font-family:monospace;font-size:12px}
#nativePageTimeline li {padding:2px 0}
#view-worker-tools .worker-tool-grid {display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin:12px 0}
#view-worker-tools .worker-tool-card {display:grid;gap:6px;text-align:left;white-space:normal;min-width:0;padding:14px;border:1px solid var(--line);border-radius:12px;background:#0c1526;color:var(--text);cursor:pointer}
#view-worker-tools .worker-tool-card[aria-pressed="true"] {border-color:#5e9cff;background:#142847;box-shadow:inset 0 0 0 1px #5e9cff}
#view-worker-tools .worker-tool-card strong {font-size:14px}
#view-worker-tools .worker-tool-card small {color:var(--muted);line-height:1.5}
#resourceToolMetrics {display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:12px 0}
#resourceToolSystemEvents {border:1px solid var(--line);border-radius:10px;padding:10px;margin:10px 0;line-height:1.6}
#resourceToolMetrics .card {min-width:0}
#resourceToolMetrics .n {font-size:22px;overflow-wrap:anywhere}
#resourceToolHistory,#resourceToolRecords {max-height:360px;overflow:auto}
#resourceToolHistory table,#resourceToolRecords table {min-width:720px}
#resourceToolStatus {margin:8px 0}
#resourceToolProgress {border:1px solid var(--line);border-radius:10px;padding:10px;margin:10px 0}
@media(max-width:900px){#view-worker-tools .worker-tool-grid{grid-template-columns:1fr}#resourceToolMetrics{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>
<div class="panel" id="workerToolCatalog">
  <h2 style="margin:0 0 4px">Worker 诊断与运维工具</h2>
  <p class="muted">按需选择一个工具并单独执行。工具之间相互隔离；开始某项诊断不会自动运行其它工具，也不会抢占 Worker 请求窗口。</p>
  <div class="worker-tool-grid" role="group" aria-label="选择 Worker 工具">
    <button type="button" class="worker-tool-card" data-worker-tool-select="resource" aria-pressed="true">
      <strong>资源占用取证</strong><small>Linux 设备级 · CPU / 内存 / Swap / PSI / 磁盘 / 全部 slot cgroup / 内核 OOM 与系统事件</small><span class="pill ok">本次使用</span>
    </button>
    <button type="button" class="worker-tool-card" data-worker-tool-select="native-page" aria-pressed="false">
      <strong>原生页面诊断</strong><small>Windows / Linux · 指定请求或 ChatGPT 历史链接，单独采集页面 DOM 与渲染证据</small><span class="pill">按需执行</span>
    </button>
    <button type="button" class="worker-tool-card" data-worker-tool-select="probes" aria-pressed="false">
      <strong>请求过程探针</strong><small>按 Worker 策略采集新请求的网络、DOM、媒体交付等证据，不会在此页面自动启动</small><span class="pill">策略控制</span>
    </button>
  </div>
</div>
<div class="panel" id="resourceToolPanel" style="margin-top:10px">
  <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
    <h2 style="margin:0">资源占用取证 <span class="muted" style="font-size:12px;font-weight:normal">Linux 设备级系统监控</span></h2>
    <span class="pill">整机只读监控 · 不操作浏览器</span>
  </div>
  <p class="muted">监控整台 Linux 设备，而不是某个 Worker 浏览器或 Chrome 标签页：CPU、内存、Swap、CPU/Memory/I/O PSI、根分区、vmstat 系统事件，以及所有 chat2api Chrome/Xvfb slot 和系统服务 cgroup。Chrome / CDP 只作为进程归因辅助信息。</p>
  <div class="native-tool-bar">
    <label for="resourceToolWorker">目标设备</label>
    <select id="resourceToolWorker"><option value="">选择 Linux 设备</option></select>
    <button class="action" id="resourceToolVersion">检查版本</button>
    <button class="action" id="resourceToolUpdate">更新诊断工具</button>
    <button class="action" id="resourceToolRefresh">刷新</button>
    <button class="action good" id="resourceToolToggle" disabled>启动</button>
    <button class="action" id="resourceToolExport" disabled>导出诊断结果包（监控结束后可用）</button>
  </div>
  <p id="resourceToolStatus" class="muted" role="status">请选择 Linux 设备。首次使用先在「Worker 管理」更新设备控制器至 r130，再点击「更新诊断工具」。启动后持续采集设备系统资源；再次点击同一个按钮停止监控并整理系统事件。不会停止 Chrome、Worker 或其它设备服务。</p>
  <div id="resourceToolMetrics">
    <div class="card"><div class="muted">设备 CPU 使用率</div><div class="n" id="resourceMetricCpu">—</div><div class="muted">全主机 /proc/stat</div></div>
    <div class="card"><div class="muted">可用内存</div><div class="n" id="resourceMetricMemory">—</div><div class="muted" id="resourceMetricMemoryTime">尚无设备心跳</div></div>
    <div class="card"><div class="muted">Swap 使用率</div><div class="n" id="resourceMetricSwap">—</div><div class="muted">设备级</div></div>
    <div class="card"><div class="muted">Memory PSI some</div><div class="n" id="resourceMetricPsi">—</div><div class="muted">avg10</div></div>
    <div class="card"><div class="muted">I/O PSI some</div><div class="n" id="resourceMetricIoPsi">—</div><div class="muted">avg10</div></div>
    <div class="card"><div class="muted">根分区使用率</div><div class="n" id="resourceMetricDisk">—</div><div class="muted">设备级磁盘</div></div>
    <div class="card"><div class="muted">内核 OOM Kill 计数</div><div class="n" id="resourceMetricOom">—</div><div class="muted">/proc/vmstat</div></div>
    <div class="card"><div class="muted">Chrome cgroup 内存（辅助）</div><div class="n" id="resourceMetricChrome">—</div><div class="muted">仅进程归因</div></div>
  </div>
  <div id="resourceToolSystemEvents">系统事件：监控启动后比较 vmstat 与所有 chat2api cgroup 的累计计数；停止时补充读取内核 OOM、阻塞任务、磁盘 I/O 与 systemd-oomd 日志。</div>
  <div class="panel" style="margin-top:10px">
    <h3 style="margin:0 0 6px">最近 30 分钟设备级资源采样</h3>
    <p class="muted">每约 15 秒一条，最多保留 120 条历史心跳。监控会话会单独保存本次完整采样序列；不是浏览器页面监控。</p>
    <div id="resourceToolHistory" class="scroll"><table><thead><tr><th>采样时间</th><th>健康</th><th>CPU</th><th>可用内存</th><th>Swap</th><th>Memory PSI</th><th>I/O PSI</th><th>根分区</th><th>OOM Kill</th></tr></thead><tbody id="resourceToolHistoryRows"><tr><td colspan="9">尚无设备资源心跳</td></tr></tbody></table></div>
  </div>
  <div id="resourceToolProgress" aria-live="polite">设备资源监控尚未启动。</div>
  <div class="panel" style="margin-top:10px">
    <h3 style="margin:0 0 6px">设备资源监控会话</h3>
    <div id="resourceToolRecords" class="scroll"><table><thead><tr><th>开始时间</th><th>设备</th><th>状态</th><th>时长</th><th>系统级摘要</th><th>操作</th></tr></thead><tbody id="resourceToolRecordRows"><tr><td colspan="6">暂无监控记录</td></tr></tbody></table></div>
  </div>
  <p class="muted">隐私边界：不采集浏览器标题、会话 ID、Cookie、环境变量、原始进程命令行或网络请求正文；只读读取设备 /proc、/sys/fs/cgroup 与系统日志。Chrome / CDP 不决定监控范围。</p>
</div>
<div class="panel hidden" id="nativePageToolPanel">
  <h2 style="margin:0 0 4px">原生页面诊断 <span class="muted" style="font-size:12px;font-weight:normal">独立 Worker 工具</span></h2>
  <div class="native-tool-bar">
    <label for="nativePageWorker">Worker</label>
    <select id="nativePageWorker"><option value="">选择 Worker</option></select>
    <label for="nativePageRequestId">请求 ID / 历史链接</label>
    <input id="nativePageRequestId" style="flex:1 1 390px;min-width:240px" placeholder="粘贴完整 req_... 或 https://chatgpt.com/c/...">
    <button class="action good" id="nativePageStart">开始诊断</button>
  </div>
  <div class="native-tool-bar">
    <label title="仅 Windows：使用 Worker 已拥有的 Chrome 窗口显示临时历史标签页。若 Worker 正在处理请求，会拒绝抢占。">
      <input id="nativePageForeground" type="checkbox" disabled>
      显示诊断标签页（Windows 可视化模式）
    </label>
    <span class="muted">默认后台执行；勾选后会切换 Worker Chrome 的活动标签页，完成后关闭临时页并尽力恢复原标签页；忙碌时拒绝。</span>
  </div>
  <div class="native-tool-bar">
    <div class="native-tool-release-actions" style="display:flex;align-items:center;gap:8px;flex-wrap:nowrap">
      <button class="action" id="nativePageUpdate">更新诊断工具</button>
      <button class="action" id="nativePageVersion">检查版本</button>
    </div>
    <button class="action" id="nativePageReload">刷新记录</button>
    <span class="muted">Linux / Windows 诊断采集器分别独立更新。Windows 首次使用需在 Chrome 扩展详情启用「允许用户脚本」，然后点击「更新诊断工具」；以后修改采集脚本无需重新部署主服务。</span>
  </div>
  <p id="nativePageStatus" class="muted" role="status">输入完整请求 ID 或原生 ChatGPT /c/ 历史链接后即可执行；不发起新生成请求。</p>
  <div id="nativePageTimeline" aria-live="polite">
    <strong id="nativePageTimelineTitle">实时执行过程</strong>
    <ol id="nativePageTimelineList"><li>选择 Windows Worker 开始诊断后显示阶段、标签页 ID 和耗时。</li></ol>
  </div>
  <div id="nativePageDownloads" aria-live="polite" aria-label="诊断文件下载进度与保存链接"></div>
  <div class="scroll native-tool-table"><table><thead><tr>
    <th>诊断任务</th><th>请求 ID / 历史链接</th><th>Worker ID</th><th>工具版本</th><th>状态/结果</th><th>进度</th><th>操作</th>
  </tr></thead><tbody id="nativePageRecords"></tbody></table></div>
</div>
<div class="panel hidden" id="workerProbeToolsPanel" style="margin-top:10px">
  <details class="native-tool-details" id="workerProbePolicyDetails">
    <summary>基础探针工具与 Worker 有效配置（点击展开）</summary>
    <div class="native-tool-bar">
      <label for="workerToolsScope">策略范围</label>
      <select id="workerToolsScope"><option value="global">全局默认</option></select>
      <button class="action" id="workerToolsReload">刷新配置</button>
      <button class="action" id="workerToolsEnableAbcd">勾选 ABCD 探针</button>
      <button class="action good" id="workerToolsSave">保存策略</button>
      <span class="muted" id="workerToolsRevision"></span>
    </div>
    <p id="workerToolsStatus" class="muted">工具默认关闭；策略仅影响新请求。单 Worker 可继承全局配置或显式开启/关闭。</p>
    <div class="scroll native-tool-table"><table><thead><tr>
      <th>工具</th><th>工具 ID</th><th>版本</th><th>阶段</th><th>可用状态</th><th>配置</th>
    </tr></thead><tbody id="workerToolsPolicyRows"></tbody></table></div>
  </details>
  <details class="native-tool-details" id="workerProbeHistoryDetails">
    <summary>原有请求探针证据和运行记录（点击展开）</summary>
    <div class="native-tool-bar">
      <input id="workerToolsRequestId" placeholder="完整请求 ID，如 req_...">
      <button class="action" id="workerToolsInspect">查看探针证据</button>
      <button class="action" id="workerToolsDownload">下载证据 ZIP</button>
      <button class="action" id="workerToolsRefreshRuns">刷新记录</button>
    </div>
    <pre id="workerToolsEvidence" class="codebox" style="max-height:180px;overflow:auto">选择请求查看原有探针证据。</pre>
    <div class="scroll native-tool-table"><table><thead><tr>
      <th>请求 ID</th><th>采集状态</th><th>事件数</th><th>最后阶段</th><th>操作</th>
    </tr></thead><tbody id="workerToolsRuns"></tbody></table></div>
  </details>
</div>
</section>
'''


def install_worker_probe_ui_v1(app: FastAPI) -> FastAPI:
    if getattr(app.state, "worker_probe_ui_v1_installed", False):
        return app
    html = admin_module.ADMIN_HTML
    if 'id="view-worker-tools"' in html:
        app.state.worker_probe_ui_v1_installed = True
        return app
    if "</div></aside>" not in html or "</div></main>" not in html:
        raise RuntimeError("Worker probe UI: main console mount points not found")
    html = html.replace("</div></aside>",
        '<button data-view="worker-tools">Worker 工具</button></div></aside>', 1)
    html = html.replace("</div></main>", PANEL + "</div></main>", 1)
    # Keep the canonical request conversation as the only conversation owner;
    # append a bounded probe count asynchronously without a second table loader.
    probe_anchor = "    const refs=Array.isArray(row?.response_media)?row.response_media.slice(0,4):[];"
    if probe_anchor in html:
        html = html.replace(probe_anchor, probe_anchor + """
    fetch('/api/admin/requests/' + encodeURIComponent(requestId) + '/probes', {
      headers: {Authorization: 'Bearer ' + key()}, cache: 'no-store',
    }).then(response => response.ok ? response.json() : null)
      .then(report => {
        if(report && requestHistoryMediaSequence === sequence){
          const count = Number(report.summary?.event_count || 0);
          meta.textContent += ' · 日志内含探针证据 ' + count + ' 条';

        }
      }).catch(() => {});
""", 1)

    html, n = re.subn(r"const titles=\{([^;]+)\};", 
                      lambda match: "const titles={" + match.group(1) + ",'worker-tools':'Worker 工具'};",
                      html, count=1)
    if n != 1:
        raise RuntimeError("Worker probe UI: console navigation title owner missing")
    ui_path = Path(__file__).with_name("admin_worker_tools_v1.js")
    client = ui_path.read_text(encoding="utf-8")
    if "</script>" in client.lower():
        raise RuntimeError("Unsafe inline script terminator")
    html = html.replace("</body>", "<script>\n" + client + "\n</script>\n</body>", 1)
    admin_module.ADMIN_HTML = html
    app.state.worker_probe_ui_v1_installed = True
    return app
