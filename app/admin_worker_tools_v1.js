/* Worker tools P0 admin console. Uses the existing administrator API key. */
(() => {
  "use strict";
  const root = document.getElementById("view-worker-tools");
  if (!root) return;
  const $ = id => document.getElementById(id);
  let catalog = [];
  let chosenPolicy = null;
  let workers = [];

  function status(value, bad = false) {
    const el = $("workerToolsStatus");
    if (el) { el.textContent = value; el.style.color = bad ? "#ef9d9d" : "#9cb5d4"; }
  }

  async function apiRequest(path, options = {}) {
    const token = (typeof key === "function" ? key() : sessionStorage.getItem("chat2api_admin_key")) || "";
    if (!token) throw new Error("请先输入管理员主密钥并连接");
    const response = await fetch(path, {
      method: options.method || "GET", cache: "no-store",
      signal: options.signal,
      headers: {
        Authorization: "Bearer " + token,
        ...(options.body !== undefined ? {"Content-Type": "application/json"} : {}),
      },
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
    });
    if (!response.ok) {
      let message = "HTTP " + response.status;
      try { message = (await response.json()).detail || message; } catch (_) {}
      throw new Error(String(message));
    }
    return response;
  }
  async function json(path, options) { return (await apiRequest(path, options)).json(); }
  const elem = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = String(text);
    if (cls) node.className = cls;
    return node;
  };


  // Resource forensics is an independent on-demand tool. Page load only reads
  // heartbeat metadata and prior runs; collection starts only after a click.
  let resourceWorkers = [];
  let resourceTimer = null;
  let resourceToolReady = false;
  let resourceJobActive = false;
  let resourceActiveJob = null;
  let resourceLatestCompletedJob = null;
  const resourceHealthLabels = {normal:"正常",warning:"压力升高",critical:"严重压力",unknown:"未知"};
  function resourceMessage(value,bad=false){const n=$("resourceToolStatus");if(n){n.textContent=String(value||"");n.style.color=bad?"#ef9d9d":"#9cb5d4";}}
  function resourceProgress(value){const n=$("resourceToolProgress");if(n)n.textContent=String(value||"");}
  function resourceBytes(value){const n=Number(value);if(!Number.isFinite(n)||n<0)return "—";if(n<1024)return Math.round(n)+" B";const u=["KiB","MiB","GiB","TiB"];let x=n/1024,i=0;while(x>=1024&&i<u.length-1){x/=1024;i++;}return x.toFixed(x>=100?0:1)+" "+u[i];}
  function resourceTime(value){const n=Number(value);return Number.isFinite(n)&&n>0?new Date(n*1000).toLocaleString():"—";}
  function resourceWorker(){const id=$("resourceToolWorker")?.value||"";return resourceWorkers.find(x=>x.worker_id===id)||null;}
  function resourceRenderWorker(){
    const w=resourceWorker(),start=$("resourceToolStart"),h=w?.history||[],last=h[h.length-1]||{};
    const cur=w?.host_resources||{},available=last.memory_available_percent??cur.memory_available_percent;
    const swap=last.swap_used_percent??cur.swap_used_percent,psi=last.memory_psi_some_avg10_percent??cur.memory_psi_some_avg10_percent;
    $("resourceMetricMemory").textContent=available==null?"—":Number(available).toFixed(1)+"%";
    $("resourceMetricMemoryTime").textContent=last.sampled_at_epoch?resourceTime(last.sampled_at_epoch):"尚无心跳采样";
    $("resourceMetricSwap").textContent=swap==null?"—":Number(swap).toFixed(1)+"%";
    $("resourceMetricPsi").textContent=psi==null?"—":Number(psi).toFixed(2)+"%";
    $("resourceMetricChrome").textContent=last.chrome_cgroup_memory_current_bytes==null?"—":resourceBytes(last.chrome_cgroup_memory_current_bytes);
    $("resourceMetricOom").textContent="Chrome OOM Kill："+(last.chrome_cgroup_oom_kill==null?"—":last.chrome_cgroup_oom_kill);
    const target=$("resourceToolHistoryRows");target.replaceChildren();
    for(const x of [...h].reverse().slice(0,40)){
      const row=elem("tr");
      row.append(elem("td",resourceTime(x.sampled_at_epoch)),elem("td",resourceHealthLabels[x.health]||x.health||"未知"),
        elem("td",x.memory_available_percent==null?"—":Number(x.memory_available_percent).toFixed(1)+"%"),
        elem("td",x.swap_used_percent==null?"—":Number(x.swap_used_percent).toFixed(1)+"%"),
        elem("td",x.memory_psi_some_avg10_percent==null?"—":Number(x.memory_psi_some_avg10_percent).toFixed(2)+"%"),
        elem("td",x.chrome_cgroup_memory_current_bytes==null?"—":resourceBytes(x.chrome_cgroup_memory_current_bytes)),
        elem("td",x.chrome_cgroup_oom_kill==null?"—":String(x.chrome_cgroup_oom_kill)));
      target.append(row);
    }
    if(!h.length){const row=elem("tr"),cell=elem("td","尚无资源心跳历史；请确认 Worker 控制器已更新并成功上报。");cell.colSpan=7;row.append(cell);target.append(row);}
    if(start)start.disabled=!w||w.online!==true||Number(w.controller_revision||0)<129;
    if(!w)resourceMessage("请选择 Linux Worker。");
    else if(!w.online)resourceMessage("Worker 当前离线；仍可查看历史采样，但不能启动即时取证。",true);
    else resourceMessage("已选择 "+w.name+" · "+w.worker_id+" · Slot "+w.worker_slot+" · "+h.length+" 条历史采样");
  }
  async function resourceToolWorkers(){
    const result=await json("/api/admin/worker-tools/resource/workers"),picker=$("resourceToolWorker");
    resourceWorkers=result.data||[];if(!picker)return;
    const old=picker.value;picker.replaceChildren();const none=elem("option","请选择 Linux Worker");none.value="";picker.append(none);
    for(const w of resourceWorkers){const o=elem("option",w.name+" · "+w.worker_id+" · "+(w.online?"在线":"离线")+" · Slot "+w.worker_slot+" · 控制器 r"+(w.controller_revision||0));o.value=w.worker_id;picker.append(o);}
    if([...picker.options].some(o=>o.value===old))picker.value=old;else if(resourceWorkers.length===1)picker.value=resourceWorkers[0].worker_id;
    resourceRenderWorker();if(picker.value)await resourceToolVersion().catch(e=>resourceMessage(e.message,true));
  }
  async function resourceToolVersion(){
    const w=resourceWorker();if(!w)throw new Error("请先选择 Linux Worker");
    if(Number(w.controller_revision||0)<129){resourceMessage("当前 Worker 控制器为 r"+(w.controller_revision||0)+"，资源取证需要 r129。请先到「Worker 管理」更新该设备，然后刷新本页。此步骤不会改变五窗口配置。",true);$("resourceToolStart").disabled=true;return {online:w.online,controller_compatible:false};}
    const r=await json("/api/admin/worker-tools/resource/workers/"+encodeURIComponent(w.worker_id)+"/version");
    const t=r.tool||{},latest=r.latest||{},same=Boolean(t.sha256&&latest.sha256&&t.sha256===latest.sha256);
    const detail=!r.online?"Worker 离线，无法读取本机工具版本":!t.installed?"诊断工具尚未安装，请点击「更新诊断工具」":same?"诊断工具已是最新版本 "+(t.version||""):"本机版本 "+(t.version||"未知")+"，可更新到 "+(latest.version||"最新版本");
    resourceToolReady=Boolean(r.online&&r.controller_compatible!==false&&t.installed&&same);
    resourceMessage(detail,Boolean(r.online&&t.installed&&!same));
    $("resourceToolStart").disabled=!resourceToolReady||resourceJobActive;return r;
  }
  async function resourceToolUpdate(){
    const w=resourceWorker();if(!w)throw new Error("请先选择 Linux Worker");if(!w.online)throw new Error("Worker 离线，无法更新诊断工具");if(Number(w.controller_revision||0)<129)throw new Error("请先到「Worker 管理」更新该设备的 Worker 控制器至 r129，再更新独立诊断工具。");
    const b=$("resourceToolUpdate");b.disabled=true;b.textContent="更新中…";resourceMessage("正在更新资源取证脚本并验证 SHA-256…");
    try{const r=await json("/api/admin/worker-tools/resource/workers/"+encodeURIComponent(w.worker_id)+"/update",{method:"POST"});
      if(!r.tool?.sha256||r.tool.sha256!==r.latest?.sha256)throw new Error("工具安装摘要校验失败");
      resourceToolReady=true;
      resourceMessage("资源取证工具已更新到 "+r.tool.version+(r.tool.updated===false?"（已是最新）":"，SHA-256 校验通过")+"。不会重启 Chrome 或打断请求。");
      $("resourceToolStart").disabled=resourceJobActive;
    }finally{b.disabled=false;b.textContent="更新诊断工具";}
  }
  function resourceSummary(item){
    const x=item.summary||{},p=[];
    if(x.memory_available_percent!=null)p.push("可用内存 "+Number(x.memory_available_percent).toFixed(1)+"%");
    if(x.swap_used_percent!=null)p.push("Swap "+Number(x.swap_used_percent).toFixed(1)+"%");
    if(x.chrome_pss_total_bytes!=null)p.push("Chrome PSS "+resourceBytes(x.chrome_pss_total_bytes));
    if(x.kernel_previous_boot_matches!=null)p.push("上次启动内核事件 "+x.kernel_previous_boot_matches);
    if(x.server_heartbeat_samples!=null)p.push("心跳 "+x.server_heartbeat_samples+" 条");
    return p.join(" · ")||"完整证据已打包";
  }
  async function resourceToolDownload(item){
    const r=await apiRequest("/api/admin/worker-tools/resource/jobs/"+encodeURIComponent(item.job_id)+"/download"),blob=await r.blob();
    if(!blob.size||blob.size>20*1024*1024)throw new Error("诊断包大小异常");
    const url=URL.createObjectURL(blob),link=elem("a");link.href=url;link.download="chat2api-worker-resource-"+item.job_id.slice(0,8)+".zip";link.click();setTimeout(()=>URL.revokeObjectURL(url),5000);
    resourceMessage("资源取证 ZIP 已下载，请将 ZIP 原样上传到对话中分析。");
  }
  async function resourceToolRecords(){
    const r=await json("/api/admin/worker-tools/resource/jobs?limit=40"),rows=r.data||[],target=$("resourceToolRecordRows");target.replaceChildren();let active=false;
    for(const item of rows){const state=String(item.status||"");active||=state==="running"||state==="cancelling";
      const label=state==="completed"?"已完成":state==="running"?"取证中":state==="cancelling"?"停止中":state==="cancelled"?"已停止":state==="failed"?"失败":state==="interrupted"?"中断":state||"未知";
      const row=elem("tr");row.append(elem("td",resourceTime(item.created_at)),elem("td",item.worker_id||"—"),
        elem("td",label+(state==="running"?" · "+(item.stage||"")+" "+(item.percent||0)+"%":"")),
        elem("td",item.elapsed_ms==null?"—":(Number(item.elapsed_ms)/1000).toFixed(1)+" 秒"),
        elem("td",state==="completed"?resourceSummary(item):item.error||"—"));
      const actions=elem("td");
      if(state==="completed"){
        const b=elem("button","导出诊断包","action");
        b.onclick=()=>resourceToolDownload(item).catch(e=>resourceMessage(e.message,true));
        actions.append(b);
      }else if(state==="running"||state==="cancelling"){
        const stop=elem("button",state==="cancelling"?"重试停止":"停止","action");
        stop.onclick=()=>resourceToolStop(item).catch(e=>resourceMessage(e.message,true));
        actions.append(stop);
      }else actions.append(elem("span",state==="cancelled"?"已停止":"无可下载文件","muted"));
      row.append(actions);target.append(row);
    }
    if(!rows.length){const row=elem("tr"),cell=elem("td","暂无资源取证记录");cell.colSpan=6;row.append(cell);target.append(row);}
    resourceJobActive=active;
    resourceActiveJob=rows.find(item=>["running","cancelling"].includes(String(item.status||"")))||null;
    resourceLatestCompletedJob=rows.find(item=>String(item.status||"")==="completed")||null;
    const startButton=$("resourceToolStart");
    if(startButton){startButton.disabled=active||!resourceToolReady;startButton.textContent=active?"取证中…":"开始资源取证";}
    const stopButton=$("resourceToolStop");
    if(stopButton){stopButton.disabled=!resourceActiveJob;stopButton.textContent=resourceActiveJob?.status==="cancelling"?"重试停止":"停止工具运行";}
    const exportButton=$("resourceToolExport");
    if(exportButton){exportButton.disabled=!resourceLatestCompletedJob;exportButton.textContent=resourceLatestCompletedJob?"导出诊断结果包":"导出诊断结果包（完成后可用）";}
    if(resourceTimer){clearTimeout(resourceTimer);resourceTimer=null;}
    if(active&&root.classList.contains("active")&&!$("resourceToolPanel").classList.contains("hidden"))resourceTimer=setTimeout(()=>resourceToolRecords().catch(e=>resourceMessage(e.message,true)),2200);
  }
  async function resourceToolStop(item=resourceActiveJob){
    if(!item?.job_id)throw new Error("当前没有正在运行的资源取证任务");
    const b=$("resourceToolStop");if(b){b.disabled=true;b.textContent="正在停止…";}
    resourceMessage("正在向目标 Worker 发送停止指令；不会重启 Chrome 或其它 Worker 服务。");
    try{
      const r=await json("/api/admin/worker-tools/resource/jobs/"+encodeURIComponent(item.job_id)+"/cancel",{method:"POST"});
      const state=String(r.job?.status||"");
      resourceMessage(state==="cancelled"?"资源取证已停止。":state==="completed"?"取证已先于停止指令完成，可以导出诊断包。":"已请求停止，正在等待 Worker 确认终止…");
    }finally{
      await resourceToolRecords().catch(e=>resourceMessage(e.message,true));
    }
  }
  async function resourceToolExportLatest(){
    if(!resourceLatestCompletedJob)throw new Error("尚无已完成的诊断包；请先完成一次资源取证");
    await resourceToolDownload(resourceLatestCompletedJob);
  }
  async function resourceToolStart(){
    const w=resourceWorker();if(!w)throw new Error("请先选择 Linux Worker");if(!w.online)throw new Error("Worker 当前离线");if(Number(w.controller_revision||0)<129)throw new Error("Worker 控制器需要先更新到 r129");
    const b=$("resourceToolStart");b.disabled=true;b.textContent="取证中…";
    try{
      const r=await json("/api/admin/worker-tools/resource/jobs",{method:"POST",body:{worker_id:w.worker_id}});
      resourceProgress("任务 "+String(r.job?.job_id||"").slice(0,12)+" 已创建：正在采集主机内存、进程 RSS/PSS/USS、Chrome 分类、cgroup 峰值、CPU/I/O/Memory PSI、CDP 与内核事件…");
      await resourceToolRecords();
    }finally{
      await resourceToolRecords().catch(e=>resourceMessage(e.message,true));
      if(!resourceJobActive)await resourceToolVersion().catch(()=>{});
    }
  }
  function selectWorkerTool(name,refresh=true){
    const panels={resource:$("resourceToolPanel"),"native-page":$("nativePageToolPanel"),probes:$("workerProbeToolsPanel")};
    for(const [key,panel] of Object.entries(panels))if(panel)panel.classList.toggle("hidden",key!==name);
    document.querySelectorAll("[data-worker-tool-select]").forEach(b=>b.setAttribute("aria-pressed",b.dataset.workerToolSelect===name?"true":"false"));
    if(!refresh)return;
    if(name==="resource"){resourceToolWorkers().catch(e=>resourceMessage(e.message,true));resourceToolRecords().catch(e=>resourceMessage(e.message,true));}
    else if(name==="native-page"){nativePageWorkers().catch(e=>nativePageMessage(e.message,true));nativePageRecords().catch(e=>nativePageMessage(e.message,true));}
    else{$("workerProbePolicyDetails")?.setAttribute("open","");$("workerProbeHistoryDetails")?.setAttribute("open","");loadPolicy().catch(e=>status(e.message,true));refreshRuns().catch(e=>status(e.message,true));}
  }

  function renderCatalog() {
    // Catalog and effective policy deliberately share one compact table.
    renderPolicy();
  }

  function renderPolicy() {
    const target = $("workerToolsPolicyRows");
    if (!target) return;
    target.replaceChildren();
    const scope = $("workerToolsScope").value;
    const configured = chosenPolicy?.tools || {};
    for (const tool of catalog) {
      const row = elem("tr");
      row.append(elem("td", tool.name), elem("td", tool.id),
        elem("td", tool.version), elem("td", tool.phase),
        elem("td", tool.available ? "可配置" : "尚未实现"));
      const control = elem("td");
      const select = elem("select");
      select.dataset.probe = tool.id;
      select.disabled = !tool.available;
      const values = scope === "global"
        ? [["", "未配置（默认关闭）"], ["on", "开启"], ["off", "关闭"]]
        : [["", "继承全局"], ["on", "显式开启"], ["off", "显式关闭"]];
      for (const [value, label] of values) {
        const item = elem("option", label); item.value = value; select.append(item);
      }
      const override = configured[tool.id];
      select.value = override?.enabled === true ? "on"
        : override?.enabled === false ? "off" : "";
      control.append(select);
      row.append(control);
      target.append(row);
    }
    $("workerToolsRevision").textContent = "revision " + (chosenPolicy?.revision ?? 0);
  }

  async function loadPolicy() {
    const scope = $("workerToolsScope").value;
    try {
      const result = await json("/api/admin/worker-tools/policies?scope_id=" + encodeURIComponent(scope));
      chosenPolicy = result.policy;
      workers = result.workers || [];
      renderPolicy();
      status("已加载配置 · " + scope);
    } catch (error) { status(error.message, true); }
  }

  async function refreshRuns() {
    const target = $("workerToolsRuns");
    target.replaceChildren();
    try {
      const result = await json("/api/admin/worker-tools/runs?limit=30");
      for (const run of result.data || []) {
        const row = elem("tr");
        row.append(elem("td", run.request_id),
          elem("td", run.capture_status),
          elem("td", run.event_count),
          elem("td", run.last_stage || "-"));
        const actions = elem("td");
        const inspect = elem("button", "查看证据", "action");
        inspect.onclick = () => inspectRequest(run.request_id);
        const download = elem("button", "下载 ZIP", "action");
        download.onclick = () => downloadRequest(run.request_id);
        actions.append(inspect, download); row.append(actions); target.append(row);
      }
      if (!(result.data || []).length)
        target.append(elem("tr", "尚无探针运行记录；开启工具后需要发起新请求"));
    } catch (error) { status(error.message, true); }
  }

  async function inspectRequest(requestId) {
    try {
      const id = requestId || $("workerToolsRequestId").value.trim();
      if (!id) throw new Error("请输入请求 ID");
      const result = await json("/api/admin/requests/" + encodeURIComponent(id) + "/probes");
      $("workerToolsEvidence").textContent = JSON.stringify(result, null, 2);
      status("已读取请求 " + id + " 的探针时间线");
    } catch (error) { status(error.message, true); }
  }

  async function downloadRequest(requestId) {
    try {
      const id = requestId || $("workerToolsRequestId").value.trim();
      if (!id) throw new Error("请输入请求 ID");
      const response = await apiRequest("/api/admin/requests/" +
        encodeURIComponent(id) + "/probes/download");
      const url = URL.createObjectURL(await response.blob());
      const link = elem("a"); link.href = url;
      link.download = "request-probes-" + id + ".zip";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
      status("诊断包已准备下载");
    } catch (error) { status(error.message, true); }
  }

  function enableAbcdEvidencePreset() {
    const selectable = [...document.querySelectorAll("#workerToolsPolicyRows select[data-probe]")]
      .filter(select => !select.disabled);
    if (!chosenPolicy || selectable.length === 0) {
      status("请先读取 Worker 工具策略，再勾选探针", true);
      return;
    }
    // Fill the currently selected policy only. A deliberate Save action is
    // still required so a diagnosis preset cannot silently enable collection.
    for (const select of selectable) select.value = "on";
    const scope = $("workerToolsScope")?.value || "global";
    status("已勾选当前范围 " + scope + " 的 " + selectable.length
      + " 个可用探针。请点击“保存策略”，再运行新的 ABCD 请求。");
  }

  async function save() {
    const scope = $("workerToolsScope").value;
    const tools = {};
    for (const select of document.querySelectorAll("#workerToolsPolicyRows select[data-probe]")) {
      if (select.value === "on" || select.value === "off")
        tools[select.dataset.probe] = {enabled: select.value === "on"};
    }
    try {
      const revision = chosenPolicy?.revision;
      if (!Number.isInteger(revision)) throw new Error("请先读取当前策略");
      await json("/api/admin/worker-tools/policies/" + encodeURIComponent(scope), {
        method: "PUT", body: {expected_revision: revision, tools},
      });
      await loadPolicy();
      status("策略已保存。下次请求由服务端附带有效策略；已在执行的请求不改写");
    } catch (error) { status(error.message, true); }
  }

  async function load() {
    if (!$("workerToolsPolicyRows")) return;
    try {
      const [c, p] = await Promise.all([
        json("/api/admin/worker-tools/catalog"),
        json("/api/admin/worker-tools/policies?scope_id=global"),
      ]);
      catalog = c.tools || [];
      workers = p.workers || [];
      const picker = $("workerToolsScope");
      const old = picker.value || "global";
      picker.replaceChildren();
      const global = elem("option", "全局默认"); global.value = "global"; picker.append(global);
      const unique = new Map();
      for (const worker of workers) {
        if (!unique.has(worker.worker_id)) unique.set(worker.worker_id, worker);
      }
      for (const worker of unique.values()) {
        const raw = String(worker.worker_id || "");
        const ext = [worker.extension_client_id,worker.client_id,
          worker.worker_client_id,raw].map(value => String(value||""))
          .find(value => /^ext_[A-Za-z0-9_-]{5,120}$/.test(value));
        const label = (worker.name || "Worker") +
          " · " + (ext || "ext_ 待绑定") +
          (worker.online ? " · 在线" : " · 离线");
        const option = elem("option", label);
        // Keep the backend policy scope key stable and private.
        option.value = "worker:" + worker.worker_id;
        picker.append(option);
      }
      if ([...picker.options].some(option => option.value === old)) picker.value = old;
      await loadPolicy();
      await refreshRuns();
      await nativePageWorkers();
      await nativePageRecords();
      await resourceToolWorkers();
      await resourceToolRecords();
    } catch (error) { status(error.message, true); }
  }

  $("workerToolsScope").addEventListener("change", loadPolicy);
  $("workerToolsEnableAbcd").addEventListener("click", enableAbcdEvidencePreset);
  $("workerToolsSave").addEventListener("click", save);
  $("workerToolsReload").addEventListener("click", load);
  $("workerToolsRefreshRuns").addEventListener("click", refreshRuns);
  $("workerToolsInspect").addEventListener("click", () => inspectRequest());
  $("workerToolsDownload").addEventListener("click", () => downloadRequest());
  document.querySelectorAll("[data-worker-tool-select]").forEach(b=>b.addEventListener("click",()=>selectWorkerTool(b.dataset.workerToolSelect)));
  $("resourceToolWorker")?.addEventListener("change",()=>{resourceRenderWorker();resourceToolVersion().catch(e=>resourceMessage(e.message,true));});
  $("resourceToolVersion")?.addEventListener("click",()=>resourceToolVersion().catch(e=>resourceMessage(e.message,true)));
  $("resourceToolUpdate")?.addEventListener("click",()=>resourceToolUpdate().catch(e=>resourceMessage(e.message,true)));
  $("resourceToolRefresh")?.addEventListener("click",()=>Promise.all([resourceToolWorkers(),resourceToolRecords()]).catch(e=>resourceMessage(e.message,true)));
  $("resourceToolStart")?.addEventListener("click",()=>resourceToolStart().catch(e=>resourceMessage(e.message,true)));
  $("resourceToolStop")?.addEventListener("click",()=>resourceToolStop().catch(e=>resourceMessage(e.message,true)));
  $("resourceToolExport")?.addEventListener("click",()=>resourceToolExportLatest().catch(e=>resourceMessage(e.message,true)));
  selectWorkerTool("resource",false);
  // Independent, request-bound, versioned Native Page Diagnosis. This tool
  // does not take part in request-v6 completion or per-request probe policies.
  let nativePageTimer = null;
  let nativePageSelectedJobId = "";
  const nativePageStageLabels = Object.freeze({
    queued:"等待调度","windows-dispatching":"向 Windows 扩展下发指令",
    "windows-accepted":"扩展已接收任务",
    "windows-worker_lookup":"核验 Worker 所属窗口",
    "windows-tab_opening":"创建临时标签页",
    "windows-tab_opened":"临时标签页已创建",
    "windows-tab_loading":"历史页面加载中",
    "windows-page_ready":"历史页面已加载",
    "windows-assistant_scanning":"正在定位助手回复",
    "windows-assistant_captured":"DOM 已采集",
    "windows-uploading":"正在回传证据",
    "windows-upload_complete":"证据回传完成",
    "windows-tab_closed":"临时标签页已关闭",
    "windows-failed":"扩展采集失败",
    "complete":"采集完成","failed":"诊断失败",
  });
  function refreshNativePageVisibleMode() {
    const input=$("nativePageForeground");
    const option=$("nativePageWorker")?.selectedOptions?.[0];
    if (!input) return;
    const windows=Boolean(option?.value && option.dataset.platform==="windows");
    input.disabled=!windows;
    if (!windows) input.checked=false;
  }
  function nativePageShowTimeline(record) {
    const target=$("nativePageTimelineList");
    if (!target) return;
    target.replaceChildren();
    $("nativePageTimelineTitle").textContent="执行过程 · " + String(record?.job_id || "").slice(0,12);
    if (!record) {
      target.append(elem("li","尚无诊断任务"));
      return;
    }
    const trace=Array.isArray(record.trace)?record.trace:[];
    if (!trace.length) target.append(elem("li",
      "正在等待 Worker 上报执行阶段（如没有上报，请检查扩展版本和连接）"));
    for (const event of trace) {
      const label=nativePageStageLabels["windows-"+event.stage] || String(event.stage||"未知阶段");
      const ms=Number.isInteger(event.elapsed_ms) ? event.elapsed_ms+"ms" : "—";
      const tab=Number.isInteger(event.tab_id) ? " · 标签页 #"+event.tab_id : "";
      const win=Number.isInteger(event.window_id) ? " · 窗口 #"+event.window_id : "";
      target.append(elem("li",label+" · "+ms+tab+win));
    }
    if (record.status!=="running") target.append(elem("li",
      record.status==="completed" ? "已完成 · ZIP 中包含执行轨迹" :
      "已结束 · "+String(record.error||record.status)));
  }
  function nativePageMessage(message, bad = false) {
    const el = $("nativePageStatus");
    if (!el) return;
    el.textContent = String(message);
    el.style.color = bad ? "#ef9d9d" : "#9cb5d4";
  }
  const nativePageExports = new Map();
  const nativePageExportLimit = 18 * 1024 * 1024;
  const nativePageExportLifetime = 10 * 60 * 1000;
  function nativePageExportButtons() {
    for (const button of root.querySelectorAll("button[data-native-export]")) {
      const entry = nativePageExports.get(button.dataset.nativeExport);
      button.disabled = entry?.state === "loading";
      button.textContent = entry?.state === "loading" ? "下载中…"
        : entry?.state === "ready" ? "再次保存" + button.dataset.exportKind
        : entry?.state === "failed" ? "重试下载" : button.dataset.exportLabel;
    }
  }
  function nativePageReleaseExport(id) {
    const entry = nativePageExports.get(id);
    if (entry?.url) URL.revokeObjectURL(entry.url);
    if (entry?.timer) clearTimeout(entry.timer);
    nativePageExports.delete(id);
  }
  function nativePageRenderExports() {
    const panel = $("nativePageDownloads");
    if (!panel) return;
    panel.replaceChildren();
    const mib = bytes => (bytes / 1048576).toFixed(1) + " MiB";
    for (const entry of nativePageExports.values()) {
      const row = elem("div", undefined, "native-tool-bar");
      row.append(elem("span", entry.filename + " · "));
      if (entry.state === "ready") {
        const link = elem("a", "保存" + entry.kind, "action");
        link.href = entry.url; link.download = entry.filename;
        link.onclick = () => nativePageMessage("已请求浏览器保存文件，请查看浏览器下载列表。");
        entry.link = link;
        row.append(elem("span", mib(entry.loaded) + " · 文件已就绪，保存链接保留 10 分钟。"), link);
      } else if (entry.state === "failed") {
        row.append(elem("span", entry.error));
      } else {
        row.append(elem("span", entry.loaded
          ? "正在接收 " + mib(entry.loaded) + (entry.total ? " / " + mib(entry.total) : "")
          : "正在获取文件…"));
        const cancel = elem("button", "取消", "action");
        cancel.onclick = () => { entry.cancelled = true; entry.controller.abort(); };
        row.append(cancel);
      }
      panel.append(row);
    }
    nativePageExportButtons();
  }
  async function nativePageExport(item, format) {
    const id = item.job_id + ":" + format;
    const existing = nativePageExports.get(id);
    if (existing?.state === "loading") return;
    if (existing?.state === "ready") {
      nativePageRenderExports();
      try { existing.link?.click(); } catch (_) { nativePageMessage("请点击下方保存链接，再查看浏览器下载列表。"); }
      return;
    }
    if (!$("nativePageDownloads")) {
      nativePageMessage("下载界面尚未加载，请刷新页面后重试。", true); return;
    }
    const controller = new AbortController();
    const entry = {state:"loading", loaded:0, total:0, controller,
      kind:format === "zip" ? " ZIP" : "日志",
      filename:(format === "zip" ? "native-page-" +
        (item.target_type === "conversation_url" ? "history-url" : item.request_id) +
        "-" + item.job_id.slice(0,8) + "-v" + item.tool_version + ".zip"
        : "native-page-" + item.job_id.slice(0,8) + "-diagnostic.json").replace(/[\\/\x00-\x1f]/g,"_")};
    nativePageExports.set(id, entry);
    nativePageRenderExports();
    nativePageMessage("正在下载" + entry.kind + "，接收进度显示在下方。");
    const timeout = setTimeout(() => { entry.timedOut = true; controller.abort(); }, 120000);
    let reader;
    try {
      const response = await apiRequest("/api/admin/worker-tools/native-page/jobs/" +
        encodeURIComponent(item.job_id) + (format === "zip" ? "/download" : "/log"),
        {signal:controller.signal});
      const declared = response.headers.get("Content-Length") || "";
      entry.total = format === "zip" && Number(item.size) > 0 ? Number(item.size)
        : !response.headers.get("Content-Encoding") && /^\d+$/.test(declared) ? Number(declared) : 0;
      if (entry.total > nativePageExportLimit) throw new Error("文件超出诊断包大小上限，请重新诊断后重试。");
      let blob;
      if (response.body?.getReader) {
        reader = response.body.getReader();
        const chunks = [];
        let reported = 0;
        while (true) {
          const {done, value} = await reader.read();
          if (done) break;
          entry.loaded += value.byteLength;
          if (entry.loaded > nativePageExportLimit) throw new Error("文件超出诊断包大小上限。");
          chunks.push(value);
          if (entry.loaded - reported >= 262144) { reported = entry.loaded; nativePageRenderExports(); }
        }
        blob = new Blob(chunks, {type:format === "zip" ? "application/zip" : "application/json"});
      } else {
        blob = await response.blob(); entry.loaded = blob.size;
      }
      if (controller.signal.aborted) throw new Error("下载已中断");
      if (!blob.size || blob.size > nativePageExportLimit || entry.total && blob.size !== entry.total)
        throw new Error("文件未接收完整，请点击重试下载。");
      if (format === "zip") {
        const head = new Uint8Array(await blob.slice(0,4).arrayBuffer());
        if (head[0] !== 80 || head[1] !== 75 || !((head[2] === 3 && head[3] === 4) || (head[2] === 5 && head[3] === 6)))
          throw new Error("返回内容不是有效的诊断 ZIP，请重新登录或重试。");
      }
      if (controller.signal.aborted) throw new Error("下载已中断");
      entry.url = URL.createObjectURL(blob); entry.state = "ready";
      // Bound retained files, while allowing a real user click to retry saving
      // without another authenticated fetch or an expired user activation.
      const ready = [...nativePageExports].filter(([,x]) => x.state === "ready");
      while (ready.length > 3) nativePageReleaseExport(ready.shift()[0]);
      entry.timer = setTimeout(() => { nativePageReleaseExport(id); nativePageRenderExports(); }, nativePageExportLifetime);
      nativePageRenderExports();
      try { entry.link.click(); } catch (_) { /* The visible link remains usable. */ }
      nativePageMessage("文件已接收，已请求浏览器保存。没有出现下载时，请点击下方“保存" + entry.kind + "”。");
    } catch (error) {
      entry.state = "failed";
      entry.error = entry.cancelled ? "下载已取消，可点击重试下载。"
        : entry.timedOut ? "下载超时，可点击重试下载。"
        : error.name === "TypeError" || error.name === "AbortError" ? "网络连接中断，可点击重试下载。"
        : String(error.message || "下载失败，请重试。");
      nativePageRenderExports(); nativePageMessage(entry.error, true);
    } finally {
      clearTimeout(timeout); controller.abort();
      if (reader) { try { await reader.cancel(); } catch (_) {} reader.releaseLock(); }
    }
  }
  window.addEventListener("pagehide", () => {
    for (const [id,entry] of nativePageExports) {
      entry.controller.abort(); nativePageReleaseExport(id);
    }
    nativePageRenderExports();
  });
  async function nativePageWorkers() {
    const target = $("nativePageWorker");
    if (!target) return;
    // Public identity uses the canonical ext_ worker ID on both platforms;
    // the server resolves the internal Linux controller for existing jobs.
    const response = await json("/api/admin/worker-tools/native-page/workers");
    const old = target.value;
    target.replaceChildren();
    const none = elem("option", "请选择 Worker（Windows / Linux）");
    none.value = "";
    target.append(none);
    for (const worker of response.data || []) {
      const wid = String(worker.worker_id || "");
      if (!/^ext_[a-zA-Z0-9_-]{5,120}$/.test(wid)) continue;
      const os = worker.platform === "windows" ? "Windows" : "Linux";
      const windows=worker.platform==="windows";
      const supported=worker.diagnostic_supported===true;
      const reported=String(worker.diagnostic_version||"");
      const extension=String(worker.extension_version||"");
      const versionLabel=windows ? (extension ? " · 扩展 "+extension : "")+
        (reported ? " · 诊断 "+reported : " · 诊断能力未上报")+
        (supported ? " · 已就绪" : reported ? " · 需升级扩展" :
          " · 请重连 Worker 刷新能力")+
        (worker.diagnostic_tool_version ? " · 独立工具 "+worker.diagnostic_tool_version : "") : "";
      const label = wid + " · " + os +
        (worker.name && worker.name !== wid ? " · " + worker.name : "") +
        (worker.online ? " · 在线" : " · 离线") + versionLabel;
      const option = elem("option", label);
      option.value = wid;
      option.dataset.platform = worker.platform || "linux";
      option.dataset.diagnosticSupported = supported ? "true" : "false";
      // Do not disable the option: an admin needs to select it to inspect
      // the installed version even when status metadata is not yet synced.
      // The authenticated POST endpoint remains the final capability gate.
      target.append(option);
    }
    if ([...target.options].some(item => item.value === old)) target.value = old;
    refreshNativePageVisibleMode();
  }
  async function nativePageRecords() {
    if (!$("nativePageRecords")) return;
    const data = await json("/api/admin/worker-tools/native-page/jobs?limit=40");
    const rows = data.data || [];
    const target = $("nativePageRecords");
    target.replaceChildren();
    let active = false;
    if (!nativePageSelectedJobId && rows.length) nativePageSelectedJobId=String(rows[0].job_id||"");
    const selected=rows.find(x=>x.job_id===nativePageSelectedJobId);
    nativePageShowTimeline(selected||rows[0]||null);
    for (const item of rows) {
      const row = elem("tr");
      const state = String(item.status || "");
      const progress = Math.min(100, Math.max(0, Number(item.percent || 0)));
      active ||= state === "running";

      // Keep this table compact. Technical stages, raw error strings and
      // diagnostic counters belong in the existing "导出日志" action only.
      const issue = String(item.error || "");
      const stateLabel = state === "completed" ? "已完成"
        : state === "failed" ? "失败"
        : state === "running" ? "运行中" : "未知";
      const resultLabel = state === "completed" ? "证据已生成"
        : state === "running" ? "诊断中"
        : /history_.*(?:hydration|stalled)|history_assistant_boundary_not_found/.test(issue)
          ? "未获取回复"
        : /(?:429|rate_limit)/.test(issue) ? "加载受限"
        : /(?:access_gate|challenge)/.test(issue) ? "访问受限"
        : /(?:navigation|redirect|target_not_visible|tab_missing)/.test(issue)
          ? "页面不可用"
        : state === "failed" ? "诊断未通过" : "待处理";
      const stageLabel=nativePageStageLabels[item.stage] || String(item.stage||"");
      const elapsed=Number.isInteger(item.elapsed_ms) ? " · "+item.elapsed_ms+"ms" : "";
      const tabId=Number.isInteger(item.diagnostic_tab_id) ? " · Tab #"+item.diagnostic_tab_id : "";
      const stateCell = elem("td", stateLabel + " · " + resultLabel +
        (state==="running" ? " · "+stageLabel+elapsed+tabId : ""));
      row.append(elem("td", String(item.job_id || "").slice(0,12)),
        elem("td", item.target_label || item.request_id || "-", "native-id"),
        elem("td", item.worker_id || "-", "native-id"),
        elem("td", item.tool_version || "未报告"), stateCell);
      const pct = elem("td");
      const bar = elem("progress");
      bar.max = 100; bar.value = progress;
      pct.append(bar, document.createTextNode(" " + progress + "%"));
      row.append(pct);
      const cell = elem("td");
      const log = elem("button", "导出日志", "action");
      log.dataset.nativeExport = item.job_id + ":log";
      log.dataset.exportKind = "日志"; log.dataset.exportLabel = "导出日志";
      log.onclick = () => nativePageExport(item, "log");
      cell.append(log);
      const timeline=elem("button","查看轨迹","action");
      timeline.onclick=()=>{nativePageSelectedJobId=String(item.job_id||"");nativePageShowTimeline(item);};
      cell.append(timeline);
      if (state === "completed") {
        const action = elem("button", "导出诊断 ZIP", "action");
        action.dataset.nativeExport = item.job_id + ":zip";
        action.dataset.exportKind = " ZIP"; action.dataset.exportLabel = "导出诊断 ZIP";
        action.onclick = () => nativePageExport(item, "zip");
        cell.append(action);
      }
      row.append(cell); target.append(row);
    }
    if (!rows.length) {
      const empty = elem("tr");
      const cell = elem("td", "暂无诊断记录");
      cell.colSpan = 7; empty.append(cell); target.append(empty);
    }
    nativePageExportButtons();
    if (nativePageTimer) { clearTimeout(nativePageTimer); nativePageTimer = null; }
    if (active && $("view-worker-tools").classList.contains("active") && !$("nativePageToolPanel").classList.contains("hidden")) {
      nativePageTimer = setTimeout(() => nativePageRecords().catch(
        error => nativePageMessage(error.message, true)), 2200);
    }
  }
  const nativePageRequestPattern = /^(?:req|resp|imgreq)_[a-zA-Z0-9_-]{6,100}$/;
  const nativePageUrlPattern = /^https:\/\/(?:chatgpt\.com|www\.chatgpt\.com|chat\.openai\.com)\/c\/[a-zA-Z0-9-]{12,90}\/?$/;
  async function nativePageStart() {
    const target = $("nativePageRequestId")?.value.trim() || "";
    const isRequest = nativePageRequestPattern.test(target);
    const isHistory = nativePageUrlPattern.test(target);
    if (!isRequest && !isHistory)
      throw new Error("请填写完整请求 ID，或 https://chatgpt.com/c/... 历史链接");
    const chosen = $("nativePageWorker")?.value || "";
    let worker_id = chosen;
    if (isRequest) {
      const found = await json("/api/admin/worker-tools/native-page/request-worker/" +
        encodeURIComponent(target));
      const owner = String(found.worker_id || "");
      if (chosen && owner && chosen !== owner)
        throw new Error("该请求属于 " + owner + "，不能指定其他 Worker 采集");
      worker_id = owner || chosen;
      if (!worker_id) throw new Error("请求记录没有可识别的 ext_ Worker");
      if ([...$("nativePageWorker").options].some(x => x.value === worker_id))
        $("nativePageWorker").value = worker_id;
    } else if (!worker_id) {
      throw new Error("通过历史链接诊断时，请选择登录该 ChatGPT 账号的 Windows 或 Linux Worker");
    }
    refreshNativePageVisibleMode();
    const show_tab=$("nativePageForeground")?.checked===true &&
      $("nativePageWorker")?.selectedOptions?.[0]?.dataset?.platform==="windows";
    const response = await json("/api/admin/worker-tools/native-page/jobs", {
      method: "POST", body: {worker_id, target, show_tab},
    });
    nativePageSelectedJobId=String(response.job.job_id||"");
    nativePageMessage("诊断任务 " + response.job.job_id.slice(0,12) +
      (show_tab ? " 已创建：Windows 空闲时打开可见临时标签页，完成后恢复原活动页。" :
       " 已创建：默认后台打开临时标签页；执行阶段显示在下方。"));
    await nativePageRecords();
  }
  async function nativePageToolAction(action) {
    const worker = $("nativePageWorker")?.value || "";
    if (!worker) throw new Error("请先选择目标 Worker");
    const path = "/api/admin/worker-tools/native-page/workers/" +
      encodeURIComponent(worker) + (action === "update" ? "/update" : "/version");
    const platform = $("nativePageWorker")?.selectedOptions?.[0]?.dataset?.platform;
    nativePageMessage(action === "update" ? "正在更新工具，并验证代码 SHA-256…" : "正在检查工具版本…");
    const result = await json(path,action === "update" ? {method:"POST"} : undefined);
    if(platform==="windows") await nativePageWorkers(); // Refresh actual locally acknowledged version.
    const tool = result.tool || {};
    const latest = result.latest || {};
    const local = String(tool.version || "不可用");
    const remote = String(latest.version || "未知");
    const same = Boolean(tool.sha256 && latest.sha256 && tool.sha256 === latest.sha256);
    const updateState = action === "update"
      ? tool.updated === false ? " · 已是最新，无需重复安装" : " · 安装完成并通过 SHA-256 校验"
      : same ? " · 当前已是最新" : latest.version
        ? " · 有独立诊断工具更新可用" : "";
    const latestLabel = "独立发布分支最新";
    nativePageMessage("Worker " + worker + " · 已安装 " + local +
      " · " + latestLabel + " " + remote + " · " +
      (result.latest_error ? "查询失败：" + result.latest_error
        : tool.installed ? "已安装" : "未安装") + updateState,
      Boolean(result.latest_error));
  }
  $("nativePageWorker")?.addEventListener("change",refreshNativePageVisibleMode);
  let nativeWorkerLookup = 0;
  $("nativePageRequestId")?.addEventListener("change", async () => {
    const id = $("nativePageRequestId")?.value.trim() || "";
    if (nativePageUrlPattern.test(id)) {
      nativePageMessage("已识别原生历史链接，请选择登录该账号的 Worker；无需请求 ID。");
      return;
    }
    if (!nativePageRequestPattern.test(id)) return;
    const current = ++nativeWorkerLookup;
    try {
      const found = await json("/api/admin/worker-tools/native-page/request-worker/" +
        encodeURIComponent(id));
      if (current !== nativeWorkerLookup) return;
      if (found.worker_id && [...$("nativePageWorker").options].some(x => x.value === found.worker_id)) {
        $("nativePageWorker").value = found.worker_id;
        refreshNativePageVisibleMode();
        nativePageMessage("已从请求记录定位 Worker：" + found.worker_id +
          (found.conversation_link_saved
            ? "，并找到了已保存的原生会话链接。无需另外填写。"
            : "。未保存会话链接时可直接在同一输入框粘贴 ChatGPT /c/ 链接单独诊断。"));
      }
    } catch (error) { nativePageMessage(error.message, true); }
  });
  $("nativePageStart")?.addEventListener("click", () => nativePageStart().catch(
    error => nativePageMessage(error.message, true)));
  $("nativePageVersion")?.addEventListener("click", () => nativePageToolAction("version").catch(
    error => nativePageMessage(error.message, true)));
  $("nativePageUpdate")?.addEventListener("click", () => nativePageToolAction("update").catch(
    error => nativePageMessage(error.message, true)));
  $("nativePageReload")?.addEventListener("click", () => Promise.all([
    nativePageWorkers(),nativePageRecords()
  ]).catch(error => nativePageMessage(error.message, true)));

  window.loadWorkerTools = load;
  const navigation = document.querySelector('.nav button[data-view="worker-tools"]');
  navigation?.addEventListener("click", () => { load().catch(error => status(error.message, true)); });
  if (root.classList.contains("active") || location.hash === "#worker-tools")
    load().catch(error => status(error.message, true));
})();
