(() => {
  const KEY = "__CHAT2API_LINUX_DEVICE_AUTHORITY_V124__";
  if (globalThis[KEY]) return;
  const state = {revision:124, devices:[], extensions:[], pairings:[], proxies:[], health:new Map(), login:{workerId:"",ticket:"",sourceWidth:1920,sourceHeight:1080,timer:0,closing:false,screenshot:null}, selectedProxyWorker:"", selectedDevice:"", standbyTruth:new Map(), verifiedStandby:new Map()};
  state.cleaning=new Set();
  globalThis[KEY] = state;

  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
  const api = async (path, options={}) => {
    const {headers={},body,...rest}=options;
    const response=await fetch(path,{credentials:"same-origin",cache:"no-store",...rest,headers:{"Content-Type":"application/json",...headers},...(body===undefined?{}:{body:typeof body==="string"?body:JSON.stringify(body)})});
    let payload={}; try{payload=await response.json();}catch(_){}
    if(!response.ok) throw new Error(typeof payload.detail==="string"?payload.detail:`HTTP ${response.status}`);
    return payload;
  };
  const beijing = value => { if(!value)return "-"; const d=new Date(value); if(!Number.isFinite(d.getTime()))return "-"; return new Intl.DateTimeFormat("zh-CN",{timeZone:"Asia/Shanghai",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false}).format(d); };
  const bridge = worker => worker?.metadata?.bridge && typeof worker.metadata.bridge==="object" ? worker.metadata.bridge : {};
  const proxySummary = worker => worker?.metadata?.proxy_summary && typeof worker.metadata.proxy_summary==="object" ? worker.metadata.proxy_summary : {};
  const country = code => ({US:"美国",JP:"日本",SG:"新加坡",KR:"韩国",GB:"英国",DE:"德国",FR:"法国",CA:"加拿大",AU:"澳大利亚",HK:"中国香港",TW:"中国台湾",CN:"中国大陆"})[String(code||"").toUpperCase()] || String(code||"").toUpperCase();
  const networkText = worker => { const b=bridge(worker); const s=String(b.network_probe_status||worker?.network_status||"unknown").toLowerCase(); const c=country(b.network_country_code); if(s==="external")return c?`外网（${c}）`:"外网"; if(s==="china-mainland")return "中国大陆网络"; if(s==="offline")return "网络离线"; if(["ready","online","connected","reachable"].includes(s))return "已联网"; return "未检测"; };
  const deviceInstallStatus = device => { const map={pending:["待安装","warn"],installing:["安装中","warn"],enrolling:["注册中","warn"],installed:["安装完成","good"],failed:["安装失败","bad"],disabled:["已停用","bad"]}; return map[String(device?.install_state||"pending").toLowerCase()]||[String(device?.install_state||"未知"),"warn"]; };
  const workerStatus = worker => { if(!worker)return ["待安装","warn"]; if(worker.revoked_at)return ["已吊销","bad"]; if(worker.enabled===false)return ["停用","warn"]; const seen=worker.last_seen_at?new Date(worker.last_seen_at).getTime():0; if(seen&&Date.now()-seen>45000)return ["离线","bad"]; const map={ready:["运行正常","good"],waiting_proxy:["待配置代理","warn"],proxy_checking:["检测代理","warn"],waiting_login:["待登录","warn"],login_checking:["检测登录","warn"],degraded:["运行异常","bad"],offline:["离线","bad"],error:["错误","bad"],enrolling:["注册中","warn"]}; return map[String(worker.status||"").toLowerCase()]||[String(worker.status||"未知"),"warn"]; };
  function chatgpt(worker,extension){
    if(!worker)return "未确认";
    if(worker.revoked_at || worker.enabled===false)return "已禁用";
    const b=bridge(worker), meta=extension?.metadata||{};
    // The bound live Chrome Bridge owns current authentication state.
    // A cached Worker status must not override a newer login_required probe.
    const live=extension?.online===true && extension?.connection_enabled!==false
      && (!meta.linux_worker_id || String(meta.linux_worker_id)===String(worker.worker_id));
    if(live && meta.chatgpt_login_state){
      const state=String(meta.chatgpt_login_state).toLowerCase();
      if(state==="login_required")return "未登录";
      if(state==="checking")return "检测中";
      if(state==="ready")return meta.chatgpt_login_composer_ready===true?"已登录":"输入区未确认";
      return "未确认";
    }
    const state=String(b.login_state||worker.chatgpt_status||"").toLowerCase();
    if(state==="login_required"||state==="not_logged_in")return "未登录";
    if(state==="checking")return "检测中";
    if(state==="ready")return b.composer_ready===true?"已登录":"输入区未确认";
    return "未确认";
  }
  const proxyView = worker => { if(!worker)return {main:"-",sub:"等待设备安装",tone:"warn"}; const p=proxySummary(worker); const name=String(worker?.metadata?.proxy_catalog_name||p.name||p.server||p.protocol||"直连"); const health=state.health.get(String(worker.worker_id||"")); const net=networkText(worker); if(!health)return {main:`${name} · ${net}`,sub:"点击 ⚙ 可切换代理或测试当前代理",tone:"warn"}; const n=health.networkReady?"网络正常":"网络异常"; const g=health.chatReady?"GPT正常":"GPT异常"; const l=health.latencyMs?`${health.latencyMs} ms`:"--"; return {main:`${name} · ${net}`,sub:`${n} · ${g} · 延迟 ${l}`,tone:health.networkReady&&health.chatReady?"good":"bad"}; };
  const primary = device => Array.isArray(device?.workers) ? device.workers.find(w=>Number(w.worker_slot||1)===1)||device.workers[0] : null;
  const workerVersionView = device => {
    const rows=Array.isArray(device?.workers)?device.workers:[];
    if(!rows.length)return {main:"-",sub:"未安装"};
    const agents=[...new Set(rows.map(w=>String(w.agent_version||"").trim()).filter(Boolean))];
    const bundles=[...new Set(rows.map(w=>String(w.chrome_bridge_version||"").trim()).filter(Boolean))];
    const main=agents.length===1?agents[0]:(agents.length?`多版本：${agents.join(" / ")}`:"-");
    const sub=bundles.length===1?`Bridge ${bundles[0]}`:(bundles.length?`Bridge 多版本：${bundles.join(" / ")}`:"版本待上报");
    return {main,sub};
  };

  function buildShell(){
    const nav=document.querySelector(".nav"), content=document.querySelector(".content");
    if(!nav||!content){setTimeout(buildShell,100);return;}
    document.getElementById("view-linux-workers")?.remove();
    [...nav.querySelectorAll("button")].filter(b=>String(b.textContent||"").trim()==="Linux Worker").forEach(b=>b.remove());
    const button=document.createElement("button"); button.dataset.view="linux-workers"; button.textContent="Linux Worker"; nav.appendChild(button);
    const section=document.createElement("section"); section.className="view"; section.id="view-linux-workers"; section.dataset.authority="v124";
    // This panel is a data source for the unified Worker console. Keep the legacy standalone view hidden while the console hydrates, preventing stale duplicate device rows from flashing on refresh.
    section.hidden=true;
    section.innerHTML=`<div class="panel"><h3 style="margin:0 0 12px">设备列表</h3><div class="toolbar"><button class="action good" id="createLinuxDeviceV124">新增设备</button><button class="action" id="proxyManagerV124">代理管理</button><button class="action" id="refreshLinuxDevicesV124">刷新</button><button class="action danger" id="purgeLegacyLinuxV124" style="display:none">清理旧 Linux 数据</button></div><div id="linuxDeviceSummaryV124" class="v124-muted" style="margin:10px 0"></div><div class="scroll"><table id="linuxDeviceTableV124"><thead><tr><th>设备名称</th><th>设备状态</th><th>Worker数量</th><th>Worker版本</th><th>系统</th><th>代理</th><th>最后更新</th><th>操作</th></tr></thead><tbody id="linuxDeviceRowsV124"></tbody></table></div></div><div class="panel" id="linuxWorkerListPanelV155" style="margin-top:14px"><h3 style="margin:0 0 12px">Worker列表</h3><div class="v124-muted" id="linuxWorkerSummaryV155" style="margin-bottom:10px"></div><div class="scroll"><table id="linuxWorkerTableV155"><thead><tr><th>Worker ID</th><th>账户类型</th><th>状态</th><th>请求 / 备用窗口</th><th>并发 / 备用设置</th><th>设备名称</th><th>ChatGPT</th><th>操作</th></tr></thead><tbody id="linuxWorkerRowsV155"></tbody></table></div></div>`;
    content.insertBefore(section,content.lastElementChild);
    const style=document.createElement("style"); style.textContent=`#linuxDeviceTableV124{min-width:1040px;width:100%;border-collapse:separate;border-spacing:0}#linuxDeviceTableV124 th,#linuxDeviceTableV124 td{padding:10px 11px;vertical-align:middle;border-bottom:1px solid rgba(71,85,105,.32)}#linuxDeviceTableV124 th{text-align:left;white-space:nowrap;color:#a9b7ca;font-size:12px}.v124-pill{display:inline-flex;align-items:center;min-height:22px;padding:2px 8px;border:1px solid #334155;border-radius:999px;background:#101a2b;font-size:12px;white-space:nowrap}.v124-pill.good{border-color:#166534;background:rgba(20,83,45,.22)}.v124-pill.warn{border-color:#854d0e;background:rgba(113,63,18,.24)}.v124-pill.bad{border-color:#991b1b;background:rgba(127,29,29,.22)}.v124-muted{color:#94a3b8;font-size:12px;line-height:1.4}.v124-proxy-main{display:flex;align-items:center;gap:5px;white-space:nowrap}.v124-gear{display:inline-grid;place-items:center;width:24px;height:24px;padding:0;border:1px solid #334155;border-radius:6px;background:#17233a;color:#cbd5e1;cursor:pointer}.v124-actions{display:flex;gap:6px;flex-wrap:wrap;min-width:300px}.v124-dialog{width:min(760px,calc(100vw - 28px));max-width:none;border:1px solid #334155;border-radius:12px;background:#0f172a;color:#e5e7eb;padding:0;box-shadow:0 24px 90px rgba(0,0,0,.65)}.v124-dialog select,.v124-dialog input,.v124-dialog textarea{box-sizing:border-box;width:100%;padding:9px 10px;border:1px solid #334155;border-radius:8px;background:#020617;color:#e5e7eb}`; style.textContent += "#linuxDeviceTableV124{min-width:900px!important}#linuxWorkerTableV155{min-width:1050px;width:100%;border-collapse:separate;border-spacing:0}#linuxWorkerTableV155 th,#linuxWorkerTableV155 td{padding:10px 11px;vertical-align:middle;border-bottom:1px solid rgba(71,85,105,.32)}#linuxWorkerTableV155 th{text-align:left;white-space:nowrap;color:#a9b7ca;font-size:12px}#linuxWorkerTableV155 code{overflow-wrap:anywhere}.v124-worker-status{white-space:nowrap}"; document.head.appendChild(style);
    installDialogs(); installEvents(button,section); renamePairingHeader();
    if(location.hash==="#linux-workers")button.click();
  }

  function dialog(id,title,body){const d=document.createElement("dialog");d.id=id;d.className="v124-dialog";d.innerHTML=`<div style="padding:20px"><div style="display:flex;justify-content:space-between;gap:12px;align-items:start"><div><div style="font-size:18px;font-weight:700">${title}</div></div><button class="action" data-close-dialog="${id}">关闭</button></div>${body}</div>`;document.body.appendChild(d);return d;}
  function installDialogs(){
    dialog("linuxDeviceCreateV124","新增 Linux 设备",`<div class="v124-muted" style="margin-top:6px">首次安装只配置一次设备配对码和代理；后续新增 Worker 共享该设备配置，只创建独立 Chrome Profile。</div><label style="display:block;margin-top:15px">配对码 / 设备名称<select id="devicePairingV124" style="margin-top:6px"></select></label><label style="display:block;margin-top:12px">代理<select id="deviceProxyV124" style="margin-top:6px"></select></label><div id="deviceCreateResultV124" class="v124-muted" style="margin-top:10px;min-height:20px"></div><div id="deviceCommandBoxV124" style="display:none;margin-top:10px;padding:10px;border:1px solid #334155;border-radius:8px;background:#020617"><code id="deviceCommandV124" style="word-break:break-all;white-space:normal"></code><div style="margin-top:8px"><button class="action" id="copyDeviceCommandV124">复制命令</button></div></div><div style="display:flex;justify-content:flex-end;margin-top:14px"><button class="action good" id="generateDeviceV124">生成安装命令</button></div>`);
    dialog("linuxProxyManagerV124","代理管理",`<div id="proxyListV124" style="margin-top:14px"></div><div style="margin-top:14px;padding-top:12px;border-top:1px solid #334155"><input id="proxyNameV124" placeholder="代理名称"><textarea id="proxyLinkV124" rows="3" placeholder="vless://、vmess://、trojan:// 或 ss://" style="margin-top:8px"></textarea><button class="action good" id="addProxyV124" style="margin-top:8px">添加代理</button></div>`);
    dialog("linuxWorkerManagerV124","设备 Worker 管理",`<div style="display:flex;justify-content:space-between;gap:12px;align-items:center;margin-top:14px"><div><b id="managerDeviceNameV124">-</b><div class="v124-muted">本窗口中的 Worker 共享设备配对与代理；每个 Worker 仅使用独立 Chrome Profile，初始化、远程和诊断操作已移至下方 Worker 列表。</div></div><div style="display:flex;gap:8px"><button class="action" id="refreshManagerV124">刷新</button><button class="action good" id="openAddWorkerV124">增加 Worker</button></div></div><div id="managerWorkersV124" style="margin-top:12px"></div>`);
    dialog("linuxProxyQuickV124","代理设置",`<select id="quickProxyV124" style="margin-top:14px"></select><div style="display:flex;gap:8px;margin-top:9px"><button class="action good" id="applyQuickProxyV124">应用</button><button class="action" id="testQuickProxyV124">测试</button></div><div id="quickProxyResultV124" class="v124-muted" style="margin-top:8px"></div>`);
    const login=dialog("linuxWorkerLoginDialog","远程实时画面",`<div id="linuxLoginWorkerName" class="v124-muted" style="margin-top:4px"></div><div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin:8px 0"><span id="linuxLoginStatus" class="v124-muted">准备中…</span><div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap"><button class="action" id="linuxLoginScreenshotButton" type="button">截图</button><span id="linuxLoginScreenshotName" class="v124-muted">尚未截图</span><button class="action good" id="linuxLoginScreenshotDownload" type="button" hidden>下载截图</button></div></div><div id="linuxLoginViewport" style="position:relative;background:#000;border:1px solid #334155;border-radius:8px;overflow:hidden;min-height:360px;display:flex;align-items:center;justify-content:center"><img id="linuxLoginFrame" draggable="false" style="display:block;max-width:100%;max-height:calc(100vh - 230px);user-select:none"><textarea id="linuxLoginKeyboardSink" style="position:absolute;left:-10000px;top:0;width:1px;height:1px;opacity:0"></textarea><div id="linuxLoginPlaceholder" style="position:absolute;color:#94a3b8">正在连接 Worker 画面…</div></div>`); login.style.width="min(1320px,calc(100vw - 24px))";
  }

  async function loadOptions(){const o=await api("/api/admin/linux-devices/setup-options");state.pairings=Array.isArray(o.pairing_codes)?o.pairing_codes:[];state.proxies=Array.isArray(o.proxies)?o.proxies:[];}
  function availablePairings(name=""){return state.pairings.filter(p=>p.enabled&&!p.paired&&(!name||String(p.device_name||"")===name));}
  function fillSelect(node,items,valueKey,label){node.innerHTML=items.length?items.map(x=>`<option value="${esc(x[valueKey])}">${esc(label(x))}</option>`).join(""):'<option value="">暂无可选项</option>';}

  function refreshAll(force=false){
    if(refreshInFlight)return refreshInFlight;
    const task=(async()=>{
      try{
        const [devices,legacy,extensions,truth]=await Promise.all([
          api("/api/admin/linux-devices"),
          api("/api/admin/linux-legacy-records"),
          api("/api/admin/extensions").catch(()=>({clients:[]})),
          api("/api/admin/window-manager").catch(error=>{console.warn("Linux Worker physical standby truth unavailable",error);return null;})
        ]);
        state.devices=Array.isArray(devices.data)?devices.data:[];
        state.extensions=Array.isArray(extensions.clients)?extensions.clients:[];
        updateLinuxStandbyTruth(truth);
        renderDevices();renderWorkers();renderManager();
        document.dispatchEvent(new Event("chat2api:linux-devices-loaded"));
        const count=Number(legacy.worker_count||0)+Number(legacy.installation_count||0);
        const purge=document.getElementById("purgeLegacyLinuxV124");
        if(purge){purge.style.display=count?"":"none";purge.textContent=count?`清理旧 Linux 数据（${count}）`:"清理旧 Linux 数据";}
      }catch(error){
        const body=document.getElementById("linuxDeviceRowsV124");
        if(body)body.innerHTML=`<tr><td colspan="8">${esc(error.message)}</td></tr>`;
      }
    })();
    refreshInFlight=task;
    void task.finally(()=>{if(refreshInFlight===task)refreshInFlight=null;});
    return task;
  }
  // The unified console awaits this exact refresh promise instead of clicking
  // the legacy button (whose DOM click returns before its async fetch finishes).
  state.refresh = refreshAll;
  // Real physical truth, keyed by each Linux Worker's bound Chrome Bridge ID.
  // The configured max_windows value must never masquerade as verified windows.
  const LINUX_STANDBY_GRACE_MS = 45000;
  let refreshInFlight = null;
  function updateLinuxStandbyTruth(payload) {
    const now=Date.now(), latest=new Map();
    const valid=payload && Number(payload.truth_revision||0)>=89 && Array.isArray(payload.workers);
    if(valid) {
      for(const worker of payload.workers){
        const id=String(worker?.client_id||"");
        if(!id)continue;
        const status=String(worker.truth_status||"unverified");
        const raw=worker.standby_window_count;
        const fresh=worker.live_verified===true && worker.chatgpt_routing_ready===true
          && worker.online===true && status==="verified"
          && raw!==null && raw!==undefined && Number.isFinite(Number(raw)) && Number(raw)>=0;
        const previous=state.verifiedStandby.get(id);
        if(fresh){
          const snapshotAt=Number(worker.snapshot_updated_at_ms||0), count=Math.max(0,Number(raw));
          const physicalRaw=worker.current_window_count;
          const physical=physicalRaw!==null && physicalRaw!==undefined && physicalRaw!=="" && Number.isFinite(Number(physicalRaw)) && Number(physicalRaw)>=0 ? Number(physicalRaw) : null;
          if(previous && snapshotAt>0 && previous.snapshotAt>snapshotAt){
            if(now-previous.at<=LINUX_STANDBY_GRACE_MS)latest.set(id,{count:previous.count,physical:previous.physical,live:false});
          }else{
            state.verifiedStandby.set(id,{count,physical,at:now,snapshotAt});
            latest.set(id,{count,physical,live:true});
          }
        }else if(worker.online===true && worker.chatgpt_routing_ready===true
          && (status==="refresh-timeout" || status==="unverified")){
          if(previous && now-previous.at<=LINUX_STANDBY_GRACE_MS)latest.set(id,{count:previous.count,physical:previous.physical,live:false});
        }else{
          state.verifiedStandby.delete(id);
        }
      }
    }else if(payload===null){
      for(const [id,previous] of state.verifiedStandby){
        if(now-previous.at<=LINUX_STANDBY_GRACE_MS)latest.set(id,{count:previous.count,physical:previous.physical,live:false});
      }
    }
    for(const [id,previous] of state.verifiedStandby){
      if(now-previous.at>LINUX_STANDBY_GRACE_MS)state.verifiedStandby.delete(id);
    }
    state.standbyTruth=latest;
  }
  function linuxStandbyCell(worker,extension){
    const id=String(worker?.extension_client_id||"");
    const known=state.standbyTruth.get(id);
    const current=workerStatus(worker);
    const enabled=worker?.enabled!==false && !worker?.revoked_at && current[0]!=="离线"
      && extension?.online===true && extension?.connection_enabled!==false
      && (!extension?.metadata?.linux_worker_id || String(extension.metadata.linux_worker_id)===String(worker.worker_id));
    if(!enabled || !known)return '<span data-linux-standby-source="unknown" title="没有可用的实时物理窗口核验">?</span>';
    const count=esc(known.count);
    if(known.live)return `<span data-linux-standby-source="live" title="实时物理核验的未分配可接待窗口" style="color:#22c55e;font-weight:700">${count}</span>`;
    return `<span data-linux-standby-source="cached" title="本次物理核验未成功；显示45秒内的上次核验值，不能视为实时容量" style="color:#f59e0b;font-weight:700">${count}</span><small class="v124-muted" style="color:#f59e0b;white-space:nowrap"> 上次核验</small>`;
  }
  function linuxPhysicalCell(worker,extension){
    const id=String(worker?.extension_client_id||"");
    const known=state.standbyTruth.get(id);
    const enabled=worker?.enabled!==false && !worker?.revoked_at
      && workerStatus(worker)[0]!=="离线" && extension?.online===true
      && extension?.connection_enabled!==false
      && (!extension?.metadata?.linux_worker_id || String(extension.metadata.linux_worker_id)===String(worker.worker_id));
    if(!enabled || !known || known.physical==null)return '<span data-linux-physical-source="unknown">?</span>';
    const count=esc(known.physical);
    const source=known.live?"live":"cached";
    return `<span data-linux-physical-source="${source}" title="当前打开的物理窗口总数；其中空闲可接待 ${esc(known.count)}" style="color:${known.live?"#22c55e":"#f59e0b"};font-weight:700">${count}</span>`+
      (known.live?"":'<small class="v124-muted"> 上次核验</small>');
  }
  let createDeviceBusy=false;

  function renderDevices(){
    const body=document.getElementById("linuxDeviceRowsV124");
    if(!body)return;
    const rows=state.devices.map((d,i)=>{
      const workers=Array.isArray(d.workers)?d.workers:[];
      const main=primary(d);
      const uninstallPending=["scheduling","scheduled","schedule_unknown"].includes(String(d.uninstall_state||""));
      const [baseStatus,baseTone]=workers.length ? deviceInstallStatus({...d,install_state:workers.some(w=>workerStatus(w)[1]==="good")?"installed":d.install_state}) : deviceInstallStatus(d);
      const status=uninstallPending?"卸载等待主机确认":baseStatus,tone=uninstallPending?"warn":baseTone;
      const version=workerVersionView(d);
      const proxy=main?proxyView(main):{main:"待配置",sub:"-",tone:"warn"};
      const system=main?String(main.os_version||main.platform||"Linux"):"-";
      return `<tr data-linux-device-id="${esc(d.device_id)}"><td><b>${esc(d.device_name)}</b><div class="v124-muted">独立 Chrome Profile</div></td><td><span class="v124-pill ${tone}">${esc(status)}</span></td><td>${workers.length}</td><td>${esc(version.main)}<div class="v124-muted">${esc(version.sub)}</div></td><td>${esc(system)}</td><td><div class="v124-proxy-main"><span class="v124-pill ${proxy.tone}">${esc(proxy.main)}</span>${main?`<button class="v124-gear" data-proxy-worker="${esc(main.worker_id)}" title="设备代理设置">⚙</button>`:""}</div></td><td class="v124-muted">${esc(beijing(main?.last_seen_at||d.install_updated_at||d.install_created_at))}</td><td><div class="v124-actions"><button class="action good" data-device-add-worker="${esc(d.device_id)}" ${uninstallPending?"disabled title=设备正在卸载":""}>增加Worker</button><button class="action" data-device-upgrade="${esc(d.device_id)}" ${uninstallPending?"disabled title=设备正在卸载":""}>更新</button><button class="action" data-device-cleanup="${esc(d.device_id)}" ${uninstallPending?"disabled title=设备正在卸载":d.controller_online?"":"disabled title=设备总控离线"}>清理</button></div></td></tr>`;
    });
    body.innerHTML=rows.join("")||'<tr><td colspan="8" class="v124-muted">暂无 Linux 设备。点击新增设备开始。</td></tr>';
    const summary=document.getElementById("linuxDeviceSummaryV124");
    if(summary)summary.textContent=`设备：${state.devices.length} · Linux Worker：${state.devices.reduce((n,d)=>n+(d.workers||[]).length,0)}`;
  }

  // Public UI identity is always the canonical Chrome extension ID.
  // Keep the internal wrk_ controller key only in data attributes/API actions.
  const visibleWorkerId = worker => {
    const id=String(worker?.extension_client_id||"").trim();
    return /^ext_[A-Za-z0-9_-]{5,120}$/.test(id)?id:"ext_ 待绑定";
  };

  function renderWorkers(){
    // Do not destroy an active inline edit during Linux Worker polling.
    if (document.querySelector('[data-v121-inline-editing="1"]')) return;
    const body=document.getElementById("linuxWorkerRowsV155");
    if(!body)return;
    let online=0,count=0;
    const rows=[];
    const clientById=new Map(state.extensions.map(c=>[String(c.client_id||""),c]));
    for(const d of state.devices){
      for(const w of Array.isArray(d.workers)?d.workers:[]){
        count++;
        const [status,tone]=workerStatus(w);
        if(tone==="good")online++;
        const id=String(w.worker_id||"");
        const publicId=visibleWorkerId(w);
        const slot=Number(w.worker_slot||1);
        const linked=clientById.get(String(w.extension_client_id||""))||null;
        const mismatch=linked && (linked.metadata?.linux_bridge_binding_conflict===true ||
          (linked.metadata?.linux_worker_id &&
            String(linked.metadata.linux_worker_id)!==id));
        const ext=mismatch?{}:(linked||{});
        const b=bridge(w);
        const deviceUninstallPending=["scheduling","scheduled","schedule_unknown"].includes(String(d.uninstall_state||""));
        const account=String(ext.account_type||ext.metadata?.account_type||b.account_type||"unknown").toLowerCase();
        const accountLabel=account==="free"?"Free":account==="paid"?"付费":"未知";
        const capacity=ext.capacity||{};
        const usedRaw=capacity.used_units ?? ext.active_api_calls;
        const running=usedRaw!=null && Number.isFinite(Number(usedRaw))?String(Math.max(0,Number(usedRaw))):"-";
        const reserve=linuxPhysicalCell(w,ext); // Verified physical total, not idle capacity.
        const concurrency=Math.max(1,Math.min(32,Number(ext.max_concurrency||capacity.limit_units||1)));
        // Single server-owned maximum concurrency, never a separate window count.
        const limits=ext.client_id?`<div data-v121-worker-limits="${esc(ext.client_id)}" style="display:inline-flex;gap:6px;align-items:center;white-space:nowrap;min-width:78px"><strong data-v121-limit-summary>${concurrency}</strong><button type="button" class="action" data-v121-edit-limits title="编辑最大并发请求数">✎</button></div>`:"-";
                const provisionState=String(w.metadata?.provision_state||"");
        const provisionStage=String(w.metadata?.provision_stage||"");
        const provisionError=String(w.metadata?.provision_last_error||"");
        const provisionLabels={
          provisioning:"等待主控 Agent 执行",
          provisioning_unknown:"执行结果待核对 · 自动重试",
          creating_host_runtime:"正在创建主机运行环境",
          reconciling_orphan_slot:"正在安全清理旧 Worker Slot",
          retrying_host_provision:"旧 Slot 已清理 · 正在重新创建",
          waiting_extension_binding:"主机环境已创建 · 等待 Extension 授权绑定",
          agent_update_required:"主控 Agent 版本需要更新",
          retry_wait:"执行失败 · 等待自动重试",
          deprovisioning:"正在停止服务并清理 Profile",
        };
        const provisionNote=provisionStage==="waiting_extension_binding"&&w.extension_client_id
          ? (w.last_seen_at?"Extension 已绑定 · 心跳已确认":"Extension 已绑定 · 等待首次心跳")
          : provisionLabels[provisionStage] ||
            (provisionState==="provisioning_unknown"?"执行结果待核对 · 自动重试":
             provisionState==="provisioning"?"等待主控 Agent 执行":
             provisionState==="provisioned"&&!w.extension_client_id?"主机已就绪 · 等待 Extension 绑定":"");
        const provisionDetail=provisionError?(" · "+provisionError):"";
        rows.push(`<tr data-linux-worker-id="${esc(id)}"><td><code title="公开扩展身份；内部 Controller ID 仅用于服务端路由">${esc(publicId)}</code><div class="v124-muted">Worker ${slot}</div></td><td>${esc(accountLabel)}</td><td><span class="v124-pill v124-worker-status ${mismatch?"bad":tone}">${esc(mismatch?"Bridge 绑定冲突":status==="运行正常"&&(ext.busy===true||Number(running)>0)?"忙碌":status)}</span>${provisionNote?`<div class="v124-muted" title="${esc(provisionError)}">${esc(provisionNote+provisionDetail)}</div>`:""}</td><td>${esc(running)} / ${reserve}</td><td>${limits}</td><td>${esc(d.device_name)}<div class="v124-muted">Slot ${slot}</div></td><td>${esc(chatgpt(w,ext))}</td><td><div class="v124-actions"><button class="action" data-worker-login-edit="${esc(id)}" ${deviceUninstallPending||w.slot_cleanup?"disabled":""}>登录</button><button class="action" data-worker-action="initialize" data-worker="${esc(id)}" ${deviceUninstallPending||w.slot_cleanup?"disabled":""}>初始化</button><button class="action" data-login-worker="${esc(id)}" data-name="${esc(d.device_name)} · Worker ${slot}" ${deviceUninstallPending||w.slot_cleanup?"disabled":""}>远程</button><button class="action" ${deviceUninstallPending||w.slot_cleanup?"disabled":""} data-diagnostics="${esc(id)}">诊断日志</button><button class="action ${w.enabled===false?"good":"danger"}" data-linux-worker-enable="${esc(id)}" data-enabled="${w.enabled===false?"1":"0"}" ${deviceUninstallPending||w.slot_cleanup?"disabled":""}>${w.enabled===false?"启用":"禁用"}</button><button class="action danger" data-linux-worker-delete="${esc(id)}" data-worker-slot="${slot}" ${deviceUninstallPending?"disabled title=设备正在卸载":""}>${w.slot_cleanup?"重试清理":"删除"}</button></div></td></tr>`);
      }
    }
    body.innerHTML=rows.join("")||'<tr><td colspan="8" class="v124-muted">暂无 Linux Worker。请先在设备列表新增设备。</td></tr>';
    const summary=document.getElementById("linuxWorkerSummaryV155");
    if(summary)summary.textContent=`Linux Worker：${count} · 运行正常：${online} · 其余：${count-online}`;
  }

  function renderManager(){
    const box=document.getElementById("managerWorkersV124"),name=document.getElementById("managerDeviceNameV124");
    if(!box)return;
    const d=state.devices.find(x=>x.device_id===state.selectedDevice);
    if(!d){if(name)name.textContent="未选择设备";box.textContent="请从设备列表选择需要管理的设备。";return;}
    if(name)name.textContent=`${d.device_name} · ${(d.workers||[]).length} Worker`;
    box.innerHTML='<div class="v124-muted">此处仅管理设备内 Worker 数量。初始化、远程、诊断日志等操作请在下方 Worker 列表中按 Worker ID 操作。</div>'+
      (d.workers||[]).map(w=>`<div style="padding:8px 0;border-bottom:1px solid #334155">Worker ${Number(w.worker_slot||1)} · <code title="公开扩展身份；内部 Controller ID 仅用于服务端路由">${esc(visibleWorkerId(w))}</code></div>`).join("");
  }

  function renamePairingHeader(){const body=document.getElementById("pairingBody");const first=body?.closest("table")?.querySelector("thead th:first-child");if(first)first.textContent="设备名称";}
  async function openCreate(){await loadOptions();fillSelect(document.getElementById("devicePairingV124"),availablePairings(),"pairing_id",p=>`${p.device_name} · ${p.prefix}`);fillSelect(document.getElementById("deviceProxyV124"),state.proxies,"proxy_id",p=>p.name||p.proxy_id);document.getElementById("deviceCreateResultV124").textContent="";document.getElementById("deviceCommandBoxV124").style.display="none";document.getElementById("linuxDeviceCreateV124").showModal();}
  async function openProxyManager(){await loadOptions();renderProxyManager();document.getElementById("linuxProxyManagerV124").showModal();}
  function renderProxyManager(){const box=document.getElementById("proxyListV124");box.innerHTML=state.proxies.map(p=>`<div style="display:flex;justify-content:space-between;gap:10px;align-items:center;padding:8px 0;border-bottom:1px solid #334155"><div><b>${esc(p.name)}</b><div class="v124-muted">${esc(p.scheme||"")}</div></div><button class="action danger" data-delete-proxy="${esc(p.proxy_id)}">删除</button></div>`).join("")||'<div class="v124-muted">暂无代理</div>';}

  async function openProxy(workerId){state.selectedProxyWorker=workerId;await loadOptions();fillSelect(document.getElementById("quickProxyV124"),state.proxies,"proxy_id",p=>p.name||p.proxy_id);document.getElementById("quickProxyResultV124").textContent="";document.getElementById("linuxProxyQuickV124").showModal();}
  async function testWorker(workerId){const result=await api(`/api/admin/linux-workers/${encodeURIComponent(workerId)}/proxy/test`,{method:"POST",body:{}});return {networkReady:result.ok===true,chatReady:result.ok===true,latencyMs:Number(result.latency_ms||0),error:String(result.error||"")};}

  function loginHeaders(){return {"X-Chat2API-Login-Ticket":state.login.ticket};}
  function loginStatus(text){const n=document.getElementById("linuxLoginStatus");if(n)n.textContent=text;}
  function loginPoint(event){const image=document.getElementById("linuxLoginFrame"),r=image.getBoundingClientRect();if(!r.width||!r.height)return null;return {x:Math.round((event.clientX-r.left)/r.width*state.login.sourceWidth),y:Math.round((event.clientY-r.top)/r.height*state.login.sourceHeight)};}
  async function captureRemoteScreenshot(){
    const {workerId,ticket}=state.login;
    const button=document.getElementById("linuxLoginScreenshotButton");
    const name=document.getElementById("linuxLoginScreenshotName");
    const download=document.getElementById("linuxLoginScreenshotDownload");
    if(!workerId||!ticket||state.login.closing){loginStatus("远程窗口尚未连接，无法截图");return;}
    if(button){button.disabled=true;button.textContent="截图中…";}
    loginStatus("正在请求 Worker 截取当前桌面…");
    try{
      const result=await api("/api/admin/linux-workers/"+encodeURIComponent(workerId)+"/login-session/screenshot",{method:"POST",headers:loginHeaders()});
      if(result?.ok!==true||!result.filename||!result.download_url)throw new Error("Worker 未返回有效截图文件");
      state.login.screenshot={filename:String(result.filename),downloadUrl:String(result.download_url)};
      if(name)name.textContent=state.login.screenshot.filename;
      if(download){download.hidden=false;download.disabled=false;}
      loginStatus("截图成功 · "+state.login.screenshot.filename);
    }catch(error){
      loginStatus("截图失败 · "+String(error?.message||error));
    }finally{
      if(button){button.disabled=false;button.textContent="重新截图";}
    }
  }
  async function downloadRemoteScreenshot(){
    const shot=state.login.screenshot;
    if(!shot||!state.login.ticket)throw new Error("请先成功截取远程桌面");
    const response=await fetch(shot.downloadUrl,{credentials:"same-origin",cache:"no-store",headers:loginHeaders()});
    if(!response.ok)throw new Error((await response.text()).slice(0,240)||"截图下载失败");
    const blob=await response.blob();
    if(!blob.size)throw new Error("截图文件为空");
    const objectUrl=URL.createObjectURL(blob);
    const anchor=document.createElement("a");
    anchor.href=objectUrl;anchor.download=shot.filename;anchor.style.display="none";
    document.body.appendChild(anchor);anchor.click();anchor.remove();
    setTimeout(()=>URL.revokeObjectURL(objectUrl),1500);
    loginStatus("已触发本地下载 · "+shot.filename);
  }
  async function fetchFrame(){if(!state.login.workerId||!state.login.ticket||state.login.closing||!document.getElementById("linuxWorkerLoginDialog").open)return;try{const r=await api(`/api/admin/linux-workers/${encodeURIComponent(state.login.workerId)}/login-session/frame`,{headers:loginHeaders()});if(r.complete){loginStatus("已登录 · 远程画面继续保持");state.login.timer=setTimeout(fetchFrame,850);return;}state.login.sourceWidth=Number(r.source_width||1920);state.login.sourceHeight=Number(r.source_height||1080);const img=document.getElementById("linuxLoginFrame");img.src=`data:${r.mime||"image/jpeg"};base64,${r.frame}`;document.getElementById("linuxLoginPlaceholder").style.display="none";loginStatus("当前桌面实时画面 · 可点击并输入");state.login.timer=setTimeout(fetchFrame,850);}catch(e){loginStatus(e.message);state.login.timer=setTimeout(fetchFrame,1800);}}
  async function openLogin(workerId,name){if(document.getElementById("linuxWorkerLoginDialog").open)await closeLogin();const r=await api(`/api/admin/linux-workers/${encodeURIComponent(workerId)}/login-session`,{method:"POST",body:{mode:"remote"}});state.login={workerId,ticket:String(r.ticket||""),sourceWidth:Number(r.source_width||1920),sourceHeight:Number(r.source_height||1080),timer:0,closing:false,screenshot:null};document.getElementById("linuxLoginWorkerName").textContent=name||"Worker";document.getElementById("linuxLoginPlaceholder").style.display="block";document.getElementById("linuxLoginScreenshotName").textContent="尚未截图";document.getElementById("linuxLoginScreenshotDownload").hidden=true;document.getElementById("linuxLoginScreenshotButton").disabled=false;document.getElementById("linuxLoginScreenshotButton").textContent="截图";document.getElementById("linuxWorkerLoginDialog").showModal();loginStatus("正在连接当前桌面（不会打开登录页）");fetchFrame();}
  async function closeLogin(){if(state.login.closing)return;state.login.closing=true;if(state.login.timer)clearTimeout(state.login.timer);const {workerId,ticket}=state.login;state.login.ticket="";if(workerId&&ticket){try{await api(`/api/admin/linux-workers/${encodeURIComponent(workerId)}/login-session`,{method:"DELETE",headers:{"X-Chat2API-Login-Ticket":ticket}});}catch(_){}}document.getElementById("linuxLoginFrame").removeAttribute("src");document.getElementById("linuxWorkerLoginDialog").close();state.login={workerId:"",ticket:"",sourceWidth:1920,sourceHeight:1080,timer:0,screenshot:null,closing:false};}

  function installEvents(button,section){
    button.onclick=()=>{document.querySelectorAll(".view").forEach(n=>n.classList.remove("active"));document.querySelectorAll(".nav button").forEach(n=>n.classList.toggle("active",n===button));section.classList.add("active");const title=document.getElementById("pageTitle");if(title)title.textContent="Linux Worker";location.hash="linux-workers";refreshAll(true);};
    document.addEventListener("click",async event=>{const t=event.target?.closest?.("button");if(!t)return;try{
      if(t.id==="linuxLoginScreenshotButton"){await captureRemoteScreenshot();return;}
      if(t.id==="linuxLoginScreenshotDownload"){await downloadRemoteScreenshot();return;}
      if(t.dataset.closeDialog){if(t.dataset.closeDialog==="linuxWorkerLoginDialog"){await closeLogin();return;}document.getElementById(t.dataset.closeDialog)?.close();return;}
      if(t.id==="createLinuxDeviceV124"){await openCreate();return;} if(t.id==="proxyManagerV124"){await openProxyManager();return;} if(t.dataset.manageDevice){state.selectedDevice=String(t.dataset.manageDevice||"");renderManager();document.getElementById("linuxWorkerManagerV124").showModal();return;} if(t.id==="refreshLinuxDevicesV124"||t.id==="refreshManagerV124"){await refreshAll(true);return;}
      if(t.id==="generateDeviceV124"){
        if(createDeviceBusy)return;
        createDeviceBusy=true;
        const original=t.textContent;
        t.disabled=true;
        t.textContent="生成中…";
        try{
          const r=await api("/api/admin/linux-devices",{method:"POST",body:{pairing_id:document.getElementById("devicePairingV124").value,proxy_id:document.getElementById("deviceProxyV124").value}});
          document.getElementById("deviceCommandV124").textContent=r.install_command||"";
          document.getElementById("deviceCommandBoxV124").style.display="block";
          document.getElementById("deviceCreateResultV124").textContent=r.existing?"设备已存在，已复用原安装命令。":`设备「${r.device_name}」已预留。`;
          await refreshAll(true);
        }finally{
          createDeviceBusy=false;
          t.disabled=false;
          t.textContent=original;
        }
        return;
      }
      if(t.id==="copyDeviceCommandV124"){await navigator.clipboard.writeText(document.getElementById("deviceCommandV124").textContent||"");return;} if(t.dataset.copyDevice!==undefined){const d=state.devices[Number(t.dataset.copyDevice)];if(d?.install_command)await navigator.clipboard.writeText(d.install_command);return;} if(t.dataset.copyText){await navigator.clipboard.writeText(t.dataset.copyText);return;}
      if(t.id==="addProxyV124"){await api("/api/admin/linux-worker-proxies",{method:"POST",body:{name:document.getElementById("proxyNameV124").value,share_link:document.getElementById("proxyLinkV124").value}});document.getElementById("proxyNameV124").value="";document.getElementById("proxyLinkV124").value="";await loadOptions();renderProxyManager();return;} if(t.dataset.deleteProxy){if(confirm("确定删除这个代理？")){await api(`/api/admin/linux-worker-proxies/${encodeURIComponent(t.dataset.deleteProxy)}`,{method:"DELETE"});await loadOptions();renderProxyManager();}return;}
      if(t.dataset.proxyWorker){await openProxy(t.dataset.proxyWorker);return;} if(t.id==="applyQuickProxyV124"){const p=state.proxies.find(x=>x.proxy_id===document.getElementById("quickProxyV124").value);if(!p)return;const out=document.getElementById("quickProxyResultV124");out.textContent="正在应用代理…";await api(`/api/admin/linux-workers/${encodeURIComponent(state.selectedProxyWorker)}/proxy`,{method:"POST",body:{share_link:p.share_link}});await api(`/api/admin/linux-workers/${encodeURIComponent(state.selectedProxyWorker)}/proxy-label`,{method:"POST",body:{name:p.name}}).catch(()=>null);out.textContent="代理已应用";state.health.delete(state.selectedProxyWorker);await refreshAll(true);return;} if(t.id==="testQuickProxyV124"){const out=document.getElementById("quickProxyResultV124");out.textContent="测试中…";const h=await testWorker(state.selectedProxyWorker);state.health.set(state.selectedProxyWorker,h);out.textContent=h.networkReady?"当前代理可达":"当前代理不可达";renderDevices();renderWorkers();return;}
      if(t.dataset.workerAction){const id=t.dataset.worker;await api(`/api/admin/linux-workers/${encodeURIComponent(id)}/initialize`,{method:"POST",body:{}});await refreshAll(true);return;}
      if(t.dataset.deviceCleanup){
        const deviceId=String(t.dataset.deviceCleanup||"");
        const device=state.devices.find(x=>String(x.device_id)===deviceId);
        if(!device)throw new Error("Linux 设备不存在，请刷新后重试");
        if(state.cleaning.has(deviceId))return;
        if(["scheduling","scheduled","schedule_unknown"].includes(device.uninstall_state))throw new Error("设备正在卸载，不能执行清理");
        if(!device.controller_online)throw new Error("设备总控 Agent 当前离线，不能执行清理");
        const active=(device.workers||[]).filter(w=>Number(w.worker_slot||1)>1&&w.enabled!==false);
        state.cleaning.add(deviceId);
        t.disabled=true;const original=t.textContent;t.textContent="预检中…";
        try{
          const {preview,confirmation}=await api("/api/admin/linux-devices/"+encodeURIComponent(deviceId)+"/cleanup-preview",{method:"POST",body:{}});
          if(!confirmation||preview?.preview!==true||preview.scope_version!==1||
            !["estimated_bytes","apt_cache_estimated_bytes","temp_estimated_bytes","temp_files","limited"].every(k=>Number.isSafeInteger(preview[k])&&preview[k]>=0)||
            preview.estimated_bytes!==preview.apt_cache_estimated_bytes+preview.temp_estimated_bytes||
            preview.apt_cache_estimate_complete!==false||preview.journal_estimated_bytes!==null||
            preview.journal_retention_days!==14||preview.temp_files>128||![0,1].includes(preview.limited))throw new Error("清理预检失败，请更新设备 Agent");
          const message="设备："+(device.device_name||deviceId)+"，启用中的子 Worker："+active.length+
            "\nAPT 下载缓存已扫描 "+preview.apt_cache_estimated_bytes.toLocaleString()+" 字节；实际 APT 清理可能包含未扫描的缓存。"+
            "\n过期 Worker 下载文件 "+preview.temp_files+" 个，已扫描 "+preview.temp_estimated_bytes.toLocaleString()+" 字节。"+
            (preview.limited?"\n已达到扫描上限。":"")+
            "\n同时清理超过 14 天的归档日志，日志空间未知。以上估算不是总释放空间或删除上限；清理时重新检查文件。保留所有浏览器登录数据、代理和运行中的服务。\n确认以上清理范围？";
          if(!confirm(message))return;
          t.textContent="清理中…";
          const result=await api("/api/admin/linux-devices/"+encodeURIComponent(deviceId)+"/cleanup",{method:"POST",body:{confirmation}});
          const info=result.cleanup||{};
          alert("设备安全清理完成。\n释放空间："+Number(info.freed_bytes||0).toLocaleString()+" bytes\n清理项："+(info.cleaned||[]).join("、")+"\n跳过项："+(info.skipped||[]).join("、"));
          await refreshAll(true);
        }finally{
          state.cleaning.delete(deviceId);
          t.disabled=false;t.textContent=original;
          document.dispatchEvent(new Event("chat2api:linux-devices-loaded"));
        }
        return;
      }
      if(t.dataset.deviceUpgrade){const d=state.devices.find(x=>x.device_id===t.dataset.deviceUpgrade);const worker=primary(d)||(d?.controller_id?{worker_id:d.controller_id}:null);if(!worker)throw new Error("请先安装 Linux 设备");if(!confirm("将更新此设备的总控 Agent，可能暂时中断所有 Worker。继续？"))return;const r=await api(`/api/admin/linux-workers/${encodeURIComponent(worker.worker_id)}/upgrade`,{method:"POST",body:{}});if(r.accepted===false)throw new Error(r.message||"设备更新请求未被接受，请检查 Worker 在线状态");await refreshAll(true);return;}
      if(t.dataset.deviceAddWorker){const id=t.dataset.deviceAddWorker;if(!confirm("在此设备上增加独立 Chrome Profile Worker？"))return;try{const r=await api("/api/admin/linux-devices/"+encodeURIComponent(id)+"/workers",{method:"POST",body:{}});await refreshAll(true);alert(`Worker ${r.worker_slot} 已由设备总控 Agent 创建，无需执行安装命令。`);}catch(error){await refreshAll(true);const device=state.devices.find(x=>String(x.device_id)===String(id));const pending=(device?.workers||[]).find(w=>["provisioning","provisioning_unknown"].includes(String(w.metadata?.provision_state||"")));if(pending){alert("创建结果暂时无法确认。已保留 Worker Slot "+pending.worker_slot+"（"+pending.worker_id+"）。请先导出设备诊断日志；再次点击增加 Worker 会复用此身份，不会重复创建。\n\n"+(error.message||error));return;}throw error;}return;}
      if(t.dataset.linuxWorkerEnable){const id=t.dataset.linuxWorkerEnable,enabled=t.dataset.enabled==="1";if(!enabled&&!confirm("禁用此 Worker 将停止接收新的 API 请求，继续？"))return;await api(`/api/admin/linux-workers/${encodeURIComponent(id)}/enabled`,{method:"PUT",body:{enabled}});await refreshAll(true);return;}
      if(t.dataset.linuxWorkerDelete){
        const id=t.dataset.linuxWorkerDelete,slot=Number(t.dataset.workerSlot||1);
        if(slot===1)throw new Error("主 Worker 是设备总控，不能在 Worker 列表中单独删除。");
        if(!confirm(`确定删除 Worker ${slot}？将暂停新请求，等在途请求结束后清理该 Worker 的专属服务、Chrome Profile 和登录数据。设备离线时自动保存任务，重连后继续。主机确认前不会撤销授权。其他 Worker 和共享代理保持运行。`))return;
        t.disabled=true;
        try{
          const result=await api(`/api/admin/linux-workers/${encodeURIComponent(id)}?resume=1`,{method:"DELETE"});
          if(result.pending)alert(result.detail||"清理任务已保存，等待设备确认");
        }finally{t.disabled=false;await refreshAll(true);}
        return;
      }
      if(t.dataset.loginWorker){await openLogin(t.dataset.loginWorker,t.dataset.name);return;} if(t.dataset.diagnostics){const response=await fetch(`/api/admin/linux-worker/${encodeURIComponent(t.dataset.diagnostics)}/diagnostics/logs`,{credentials:"same-origin",cache:"no-store"});if(!response.ok)throw new Error(await response.text());const blob=await response.blob(),url=URL.createObjectURL(blob),a=document.createElement("a");a.href=url;a.download=`chat2api-worker-${t.dataset.diagnostics}-diagnostics.zip`;a.click();setTimeout(()=>URL.revokeObjectURL(url),1200);return;}
      if(t.dataset.deleteDevice){const id=String(t.dataset.deleteDevice);if(confirm("将从设备总控 Agent 发起完整卸载：停止该设备所有 Worker/Chrome/Xvfb/Xray 服务，删除 Worker Bundle、独立 Profile、授权及设备注册信息。不会卸载系统软件包或删除其他主机数据。设备必须在线。继续？")){const result=await api("/api/admin/unified-devices",{method:"DELETE",body:{device_key:"linux:"+id,confirm:"DELETE_DEVICE"}});if(result.pending&&result.host_uninstall?.scheduled)alert("Linux 主机卸载任务已安排。设备记录和授权暂时保留，直到主机完成清理并回传确认；期间不能新增 Worker。");await refreshAll(true);}return;}
      if(t.id==="purgeLegacyLinuxV124"){if(confirm("这会彻底删除旧 Linux Worker/安装记录，不迁移、不兼容。确认旧主机已经卸载？")){await api("/api/admin/linux-legacy-records",{method:"DELETE",body:{confirm:"PURGE_LEGACY_LINUX"}});await refreshAll(true);}return;}
      if(t.id==="openAddWorkerV124"){const d=state.selectedDevice;if(!d)throw new Error("当前设备不存在，请重新打开管理窗口");t.disabled=true;const original=t.textContent;t.textContent="增加中…";try{const r=await api("/api/admin/linux-devices/"+encodeURIComponent(d)+"/workers",{method:"POST",body:{}});await refreshAll(true);alert(`Worker ${r.worker_slot} 已由设备总控 Agent 创建，无需执行安装命令。`);}catch(error){await refreshAll(true);const device=state.devices.find(x=>String(x.device_id)===String(d));const pending=(device?.workers||[]).find(w=>["provisioning","provisioning_unknown"].includes(String(w.metadata?.provision_state||"")));if(pending){alert("创建结果暂时无法确认。已保留 Worker Slot "+pending.worker_slot+"（"+pending.worker_id+"）。请先导出设备诊断日志；再次操作会复用此身份。\n\n"+(error.message||error));return;}throw error;}finally{t.disabled=false;t.textContent=original;}return;}
    }catch(error){alert(error.message||String(error));}},true);
    const img=document.getElementById("linuxLoginFrame"),sink=document.getElementById("linuxLoginKeyboardSink"),loginDialog=document.getElementById("linuxWorkerLoginDialog");img.addEventListener("click",e=>{sink.focus({preventScroll:true});const p=loginPoint(e);if(p&&state.login.ticket)api(`/api/admin/linux-workers/${encodeURIComponent(state.login.workerId)}/login-session/input`,{method:"POST",headers:loginHeaders(),body:{kind:"mouse",action:"click",button:1,...p}}).catch(()=>{});});sink.addEventListener("keydown",e=>{if(!state.login.ticket)return;const modifiers=[];if(e.ctrlKey)modifiers.push("ctrl");if(e.altKey)modifiers.push("alt");if(e.shiftKey)modifiers.push("shift");if(e.metaKey)modifiers.push("super");const special=new Set(["Enter","Tab","Escape","Backspace","Delete","ArrowLeft","ArrowRight","ArrowUp","ArrowDown","Home","End","PageUp","PageDown"," "]);if(e.key.length!==1&&!special.has(e.key))return;e.preventDefault();api(`/api/admin/linux-workers/${encodeURIComponent(state.login.workerId)}/login-session/input`,{method:"POST",headers:loginHeaders(),body:{kind:"key",key:e.key,modifiers}}).catch(err=>loginStatus(err.message));});loginDialog?.addEventListener("cancel",e=>{e.preventDefault();closeLogin().catch(()=>{});});
    // Unified console owns polling; avoid duplicate requests during page load.
    const baseShow=globalThis.show;if(typeof baseShow==="function"&&!baseShow.__linuxDeviceV124){const wrapped=async(...args)=>{const r=await baseShow(...args);if(String(args[0]||"")==="extensions")setTimeout(renamePairingHeader,0);return r;};wrapped.__linuxDeviceV124=true;globalThis.show=wrapped;}
  }

  if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",buildShell,{once:true});else buildShell();
})();