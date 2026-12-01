"use strict";
// Pure decision shared by disconnect recovery and the browser regression test.
const DOT_RTC_PREVIEW_MAX_MS=27*60*1000;
function dotRtcRecoveryMode(task,preview,visible,sameAccount,enabled,now){
  if(!visible||!sameAccount||!task||task.id!==preview.taskId
      ||task.provider!=="desktop_session"||task.status!=="paused"||task.stop_requested||!task.has_frame
      ||now-preview.started>=DOT_RTC_PREVIEW_MAX_MS)return "stop";
  return enabled&&!preview.relay&&preview.attempt===0?"rtc":"mjpeg";
}
(() => {
  const byId = id => document.getElementById(id);
  const base = "/api/user/chat/dot";
  let owner = "", busy = false, pending = null, frameTimer = null, liveTaskId = "", rtcPreview = null, rtcEpoch=0, rtcRecovering=false, visibilityEpoch=0, localPreviewActive=false;
  async function stopRtc(){
    const preview=rtcPreview;
    rtcEpoch++;
    rtcPreview=null;
    if(!preview)return;
    clearTimeout(preview.disconnectTimer);
    preview.pc.close();
    preview.video.srcObject=null;
    if(preview.peer_id)await api(base+"/tasks/"+preview.taskId+"/desktop/rtc/"+preview.peer_id,"DELETE").catch(()=>{});
  }
  async function startRtc(task,stunUrl="",relay=false,attempt=0,started=Date.now()){
    if(typeof RTCPeerConnection!=="function")throw new Error("浏览器不支持 WebRTC，请使用 MJPEG");
    if(rtcPreview||liveTaskId)throw new Error("请先关闭当前预览");
    const generation=rtcEpoch;
    let ticket="",iceServers=stunUrl?[{urls:stunUrl}]:[];
    if(relay){
      const grant=await api(base+"/tasks/"+task.id+"/desktop/turn","POST",{expected_updated:task.updated});
      if(generation!==rtcEpoch||document.hidden||rtcPreview||liveTaskId)throw new Error("预览已停止");
      ticket=grant.ticket;
      iceServers=grant.ice_servers;
    }
    const pc=new RTCPeerConnection({iceServers,...(relay?{iceTransportPolicy:"relay"}:{})});
    const video=document.createElement("video");
    video.autoplay=true;video.playsInline=true;video.muted=true;video.width=400;
    const preview={pc,video,taskId:task.id,peer_id:"",relay,attempt,started,account:owner,disconnectTimer:null,connectedOnce:false};
    rtcPreview=preview;
    pc.ontrack=event=>{
      if(rtcPreview!==preview||event.track.kind!=="video")return;
      video.srcObject=new MediaStream([event.track]);
      video.play().catch(()=>{});
    };
    pc.onconnectionstatechange=()=>{
      if(rtcPreview!==preview)return;
      clearTimeout(preview.disconnectTimer);
      if(pc.connectionState==="connected"){preview.connectedOnce=true;return;}
      if(!["disconnected","failed","closed"].includes(pc.connectionState))return;
      if(!preview.connectedOnce){
        if(pc.connectionState==="disconnected")return;
        stopRtc().then(()=>refresh()).catch(()=>{});
        status("WebRTC 连接失败，可改用 MJPEG");
        return;
      }
      preview.disconnectTimer=setTimeout(()=>recoverRtc(preview),pc.connectionState==="disconnected"?5000:0);
    };
    try{
      pc.addTransceiver("video",{direction:"recvonly"});
      await pc.setLocalDescription(await pc.createOffer());
      if(pc.iceGatheringState!=="complete")await new Promise((resolve,reject)=>{
        const timer=setTimeout(()=>{pc.removeEventListener("icegatheringstatechange",changed);reject(new Error("ICE 收集超时，请使用 MJPEG"));},8000);
        function changed(){if(pc.iceGatheringState==="complete"){clearTimeout(timer);pc.removeEventListener("icegatheringstatechange",changed);resolve();}}
        pc.addEventListener("icegatheringstatechange",changed);changed();
      });
      if(rtcPreview!==preview||document.hidden)throw new Error("预览已停止");
      const answer=await api(base+"/tasks/"+task.id+"/desktop/rtc","POST",{sdp:pc.localDescription.sdp,expected_updated:task.updated,...(ticket?{turn_ticket:ticket}:{})});
      preview.peer_id=answer.peer_id;
      if(rtcPreview!==preview){await api(base+"/tasks/"+task.id+"/desktop/rtc/"+answer.peer_id,"DELETE").catch(()=>{});throw new Error("预览已停止");}
      await pc.setRemoteDescription({type:"answer",sdp:answer.sdp});
    }catch(error){if(rtcPreview===preview)await stopRtc();throw error;}
  }
  async function recoverRtc(preview){
    if(rtcPreview!==preview||rtcRecovering||document.hidden)return;
    if(busy){
      preview.disconnectTimer=setTimeout(()=>recoverRtc(preview),1000);
      return;
    }
    busy=true;rtcRecovering=true;
    const visibleEpoch=visibilityEpoch, epoch=rtcEpoch+1;
    try{
      await stopRtc();
      const data=await api(base);
      if(epoch!==rtcEpoch||visibleEpoch!==visibilityEpoch||document.hidden||data.user_id!==preview.account||owner!==preview.account)return;
      const task=data.tasks.find(item=>item.id===preview.taskId);
      const mode=dotRtcRecoveryMode(task,preview,!document.hidden,true,data.desktop_rtc_enabled,Date.now());
      if(mode==="stop"){await refresh();status("预览已结束");return;}
      if(mode==="rtc"){
        try{
          await startRtc(task,data.desktop_rtc_stun_url||"",false,1,preview.started);
          await refresh();
          status("WebRTC 已重新连接");
          return;
        }catch(error){
          // Negotiation may have consumed a lease; re-read current state
          // before trying the existing read-only MJPEG endpoint.
          const current=await api(base);
          if(visibleEpoch!==visibilityEpoch||document.hidden||current.user_id!==preview.account||owner!==preview.account||rtcPreview||liveTaskId)return;
          const latest=current.tasks.find(item=>item.id===preview.taskId);
          if(dotRtcRecoveryMode(latest,{...preview,attempt:1},true,true,false,Date.now())==="stop"){
            await refresh();status("预览已停止");return;
          }
        }
      }
      // Relay credentials cannot be reissued automatically. Fall back to the
      // existing same-origin stream instead of widening ICE authorization.
      if(visibleEpoch===visibilityEpoch&&!document.hidden&&owner===preview.account&&!rtcPreview&&!liveTaskId){
        liveTaskId=preview.taskId;
        await refresh();
        status(liveTaskId?"WebRTC 中断，已切换至 MJPEG":"预览已停止");
      }
    }catch(error){
      status("预览恢复失败，请手动重试");
    }finally{
      rtcRecovering=false;busy=false;
    }
  }
  const status = text => { byId("dotStatus").textContent = text; };
  async function api(path, method = "GET", payload) {
    const headers = { "Accept": "application/json" };
    if (method !== "GET") headers["X-Chat2API-User-ID"] = owner;
    if (payload !== undefined) headers["Content-Type"] = "application/json";
    const res = await fetch(path, { method, headers, credentials: "same-origin",
      cache: "no-store", ...(payload === undefined ? {} : {body: JSON.stringify(payload)}) });
    if (!res.ok) throw new Error("请求失败：" + res.status);
    return res.json();
  }
  const node = (tag, text) => { const n = document.createElement(tag); n.textContent = text; return n; };
  function button(label, action) {
    const n = node("button", label); n.type = "button"; n.className = "attach-button";
    n.addEventListener("click", () => execute(action)); return n;
  }
  async function loadLearnedMemory() {
    const data = await api(base + "/memory/items");
    const list = byId("dotLearnedMemory"); list.replaceChildren();
    for (const item of data.data || []) {
      const row = document.createElement("div"); row.className = "utility-item";
      row.append(node("span", item.content));
      row.append(button("删除", () => execute(() => api(base + "/memory/items/" + item.id,"DELETE"),true)));
      list.append(row);
    }
    if (!(data.data || []).length) list.append(node("p","暂无自动学习的记忆"));
    const history = await api(base + "/memory/history");
    const historyList = byId("dotMemoryHistory"); historyList.replaceChildren();
    for (const item of history.data || []) {
      const row = document.createElement("div"); row.className = "utility-item";
      row.append(node("p", "原记忆："+item.old_content));
      row.append(node("p", "更新为："+item.new_content));
      row.append(node("small", new Date(item.changed_at*1000).toLocaleString()));
      historyList.append(row);
    }
    if (!(history.data || []).length) historyList.append(node("p","暂无冲突更新记录"));
  }

  async function loadProactiveRules() {
    const data = await api(base + "/proactive/rules");
    const list = byId("dotProactiveRules"); list.replaceChildren();
    for (const rule of data.data || []) {
      const row = document.createElement("article"); row.className = "utility-item";
      row.append(node("h3", rule.goal));
      row.append(node("p", (rule.provider || "仅模型分析") + " · " +
        ({3600:"每小时",21600:"每6小时",86400:"每天",604800:"每周"}[rule.interval_seconds] || "周期任务")));
      row.append(node("p", rule.auto_execute ? "自动执行已启用" : "只生成待执行任务"));
      row.append(node("p", rule.enabled ? "监测中 · 下次检查：" + new Date(rule.next_run*1000).toLocaleString() : "已暂停"));
      if (rule.last_error) row.append(node("p", "最近状态：" + rule.last_error));
      row.append(button(rule.enabled ? "暂停监测" : "恢复监测", () =>
        api(base+"/proactive/rules/"+rule.id+"/control","POST",{action:rule.enabled?"pause":"resume"})));
      row.append(button("删除规则", async () => {
        if (confirm("删除此主动监测规则？已创建的任务不会被删除。"))
          await api(base+"/proactive/rules/"+rule.id,"DELETE");
      }));
      list.append(row);
    }
    if (!(data.data || []).length) list.append(node("p","尚未创建主动监测规则"));
  }

  async function loadNotifications() {
    const data = await api(base + "/notifications");
    const list = byId("dotNotifications"); list.replaceChildren();
    const items = data.data || [];
    const unread = items.filter(item => !item.read_at).length;
    byId("dotNotificationCount").textContent = unread ? "（"+unread+" 条未读）" : "（无未读）";
    for (const item of items) {
      const row = document.createElement("article"); row.className = "utility-item";
      row.append(node("h3", item.title));
      row.append(node("p", item.message));
      row.append(node("small", new Date(item.created*1000).toLocaleString()));
      if (!item.read_at) row.append(button("标记已读", () => api(base+"/notifications/"+item.id+"/read","POST")));
      list.append(row);
    }
    if (!items.length) list.append(node("p","暂无后台任务通知"));
  }
  async function refresh(loadProfile = false) {
    const data = await api(base);
    if (owner && owner !== data.user_id) { location.reload(); throw new Error("账户已变化"); }
    owner = data.user_id;
    await loadNotifications();
    await loadProactiveRules();
    const agentDeviceSelect=byId("dotAgentDevice"), previousDevice=agentDeviceSelect.value;
    agentDeviceSelect.replaceChildren(new Option("不使用本地电脑",""));
    const deviceList=byId("dotLocalDevices");
    byId("dotDevicePair").disabled=!data.local_device_enabled;
    deviceList.replaceChildren();
    for(const device of data.local_devices||[]){
      const row=node("article","");
      row.className="utility-item";
      row.append(node("h3",device.name),node("p",device.online?"在线（本地确认后执行）":"离线"));
      if(device.online && data.local_device_enabled){
        if(device.protocol===2)agentDeviceSelect.append(new Option(device.name,device.id));
        const actions=[["screenshot","请求截图"],["read_text","请求本地选择文本文件"]];
        if(device.protocol===2)actions.push(["preview","请求持续画面预览"]);
        else row.append(node("p","旧客户端：升级并重新配对后可使用自主请求、预览和键鼠。"));
        if(device.protocol===2&&data.local_input_enabled)actions.push(["click_once","请求本机选点单击"],["navigation_key","请求本机导航键"]);
        for(const [action,label] of actions){
          row.append(button(label,async()=>{
            if(confirm(action==="preview"?"本机操作者必须在本机确认。客户端最高10帧/秒、最长30分钟、累计上传最多64MiB；服务端只加密保留最新一帧。预览页面断开超过30秒后自动停止，不会把画面发送给模型。":"设备操作者必须在本机确认；截图/文本结果保留24小时。键鼠操作仍需管理员审批及本机逐次确认。"))
              await api(base+"/devices/"+device.id+"/jobs","POST",{action,idempotency_key:crypto.randomUUID()});
          }));
        }
      }
      row.append(button("撤销授权",async()=>{
        if(confirm("撤销该设备的授权？"))await api(base+"/devices/"+device.id,"DELETE");
      }));
      deviceList.append(row);
    }
    if([...agentDeviceSelect.options].some(option=>option.value===previousDevice))agentDeviceSelect.value=previousDevice;
    const deviceInputConsent=byId("dotAgentDeviceInput");
    agentDeviceSelect.dataset.inputEnabled=data.local_input_enabled?"1":"0";
    deviceInputConsent.disabled=!data.local_input_enabled||!agentDeviceSelect.value;
    if(deviceInputConsent.disabled)deviceInputConsent.checked=false;
    if(!(data.local_devices||[]).length)deviceList.append(node("p","暂无已授权设备"));
    const jobList=byId("dotDeviceJobs");
    localPreviewActive=false;
    jobList.replaceChildren();
    const evidenceSelect=byId("dotDeviceEvidence"), previousEvidence=evidenceSelect.value;
    evidenceSelect.replaceChildren(new Option("不使用本地设备结果",""));
    for(const job of data.local_device_jobs||[]){
      const row=node("article","");
      row.className="utility-item";
      row.append(node("p",({screenshot:"截图",read_text:"本地文本",preview:"本机实时画面",click_once:(job.parent_task_id?"模型建议单击":"本机选点单击"),navigation_key:(job.parent_task_id?"模型建议导航键":"本机导航键")}[job.action]||job.action)+" · "+job.status));
      if(job.action==="preview"&&job.status==="claimed"){
        localPreviewActive=true;
        const image=document.createElement("img");image.width=400;image.alt="本机授权实时预览";
        image.dataset.localPreview=job.id;image.src=base+"/device-jobs/"+job.id+"/stream?r="+Date.now();
        image.onerror=()=>{if(!image.isConnected)return;localPreviewActive=false;image.remove();setTimeout(()=>refresh().catch(()=>{}),1000);};
        row.append(image);
      }
      if(job.status==="completed" && job.action==="screenshot"){
        const image=document.createElement("img");
        image.src=base+"/device-jobs/"+job.id+"/image";
        image.alt="本地用户授权截图";
        image.width=400;
        row.append(image);
      }else if(job.status==="completed"&&job.action==="read_text"){
        row.append(node("pre",job.text_result));
      }
      if(job.status==="completed"&&["screenshot","read_text"].includes(job.action)&&!job.result_unavailable && data.local_device_enabled
          && (data.local_devices||[]).some(device=>device.id===job.device_id)){
        evidenceSelect.append(new Option((job.action==="screenshot"?"截图":"文本")+" · "+new Date(job.updated*1000).toLocaleString(),job.id));
      }
      row.append(button("取消或删除结果",()=>api(base+"/device-jobs/"+job.id,"DELETE")));
      jobList.append(row);
    }
    if([...evidenceSelect.options].some(option=>option.value===previousEvidence))evidenceSelect.value=previousEvidence;
    if (loadProfile) {
      byId("dotMemory").value = data.memory || "";
      byId("dotMemoryForm").querySelector("button").disabled = false;
      const memorySettings = await api(base + "/memory/settings");
      byId("dotAutoLearn").checked = memorySettings.auto_learn;
      await loadLearnedMemory();
      byId("dotName").value = data.profile.name;
      byId("dotInstructions").value = data.profile.instructions;
      const models = await api("/api/user/chat/models");
      const select = byId("dotModel");
      select.replaceChildren();
      for (const model of models.data || []) {
        if (!model.id) continue;
        const option = node("option", model.label || model.id);
        option.value = model.id; select.append(option);
      }
      byId("dotProfile").querySelector("button").disabled = false;
      byId("dotGoalForm").querySelector("button").disabled = !select.options.length;
      byId("dotProactiveForm").querySelector("button").disabled = !select.options.length;
    }
    if (frameTimer) { clearInterval(frameTimer); frameTimer = null; }
    const list = byId("dotTasks"); list.replaceChildren();
    for (const task of data.tasks) {
      const card = document.createElement("article"); card.className = "utility-item";
      card.append(node("h3", task.goal), node("p", task.model + " · " + ({
        queued:"待提交", pending_approval:"等待管理员审批", scheduled:"等待调度", paused:"已暂停", manual:"人工操作中", running:"执行中", completed:"已完成", failed:"失败", interrupted:"已中断", cancelled:"已取消"
      }[task.status] || task.status)));
      for (const step of task.tool_steps || []) card.append(node("p", "工具检查点：" + step.name));
      if (task.repeat_seconds) card.append(node("p", task.repeat_seconds === 86400 ? "每日（24小时）" : "每周（7天）"));
      if (task.successor_id) card.append(node("p", "下一轮任务：" + task.successor_id));
      if (task.tool_attempt && task.phase === "tool") card.append(node("p", "当前工具尝试：" + task.tool_attempt + "/3"));
      if (task.provider) card.append(node("p", "自主工具：" + task.provider + " · " + task.phase));
      if(task.local_device_id)card.append(node("p",task.phase==="device_wait"?"等待本地设备审批/确认，完成后自动续跑":"本地设备自主请求"));
      if (task.multi_agent) card.append(node("p",(task.agent_tool_mode?"多 Agent 独立只读取证":"多 Agent 协作")+" · " + task.agent_state));
      if(task.dynamic_agents){
        card.append(node("p","动态分工 · "+task.agent_allocation_state));
        for(const item of task.agent_assignments||[])
          card.append(node("p","Agent "+(item.agent+1)+"（"+(item.provider||"分析")+"）："+item.focus+"；交付："+item.deliverable+((item.depends_on||[]).length?"；依赖："+item.depends_on.map(i=>"Agent "+(i+1)).join("、"):"")));
      }
      if (task.desktop_vision) card.append(node("p","已授权本任务的桌面截图输入及模型操作（独立沙箱）"));
      if (task.origin === "proactive") card.append(node("p","主动监测触发的任务"));
      if (task.pause_requested && task.status === "running") card.append(node("p", task.phase === "tool" ? "正在请求暂停读取" : "将在当前步骤结束后暂停"));
      if (task.stop_requested && task.status === "running") card.append(node("p", "已请求停止，等待 Worker 终态"));
      if (task.status === "scheduled" || task.status === "paused") card.append(node("p", "计划执行：" + new Date(task.run_at * 1000).toLocaleString()));
      if (task.request_id) card.append(node("p", "请求：" + task.request_id));
      const desktop = task.provider === "desktop_session";
      const rtcActive=rtcPreview?.taskId===task.id;
      const manual = (task.provider === "browser_session" || desktop) &&
        (task.status === "paused" || (task.status === "manual" && (liveTaskId === task.id || rtcActive)));
      const preview = manual && (liveTaskId === task.id || rtcActive);
      const action = async (name, args) => {
        if (desktop && ["click","type_text","scroll","press_key"].includes(name)) {
          const frameUrl=base+"/tasks/"+task.id+"/frame?v="+encodeURIComponent(task.updated);
          const response=await fetch(frameUrl,{credentials:"same-origin",cache:"no-store"});
          if(!response.ok)throw new Error("无法获取当前桌面画面，请刷新后重试");
          const bytes=await response.arrayBuffer();
          const digest=await crypto.subtle.digest("SHA-256",bytes);
          const frame_sha256=Array.from(new Uint8Array(digest),value=>value.toString(16).padStart(2,"0")).join("");
          args={...args,frame_sha256};
        }
        return api(base + "/tasks/" + task.id + "/browser/control","POST",{action:name,arguments:args,expected_updated:task.updated});
      };
      if(rtcActive){
        card.append(rtcPreview.video,button("停止 WebRTC 预览",stopRtc));
      }else if (task.has_frame) {
        const frame = document.createElement("img");
        frame.src = preview
          ? base + "/tasks/" + task.id + "/browser/stream?v=" + encodeURIComponent(task.updated) + "&r=" + Date.now()
          : base + "/tasks/" + task.id + "/frame?v=" + encodeURIComponent(task.updated);
        frame.alt = desktop ? "独立云桌面预览" : "浏览器实时预览"; frame.width = 400; frame.loading = "lazy"; frame.dataset.dotFrame = task.id;
        if (preview) frame.onerror = () => {
          if (liveTaskId === task.id) {
            liveTaskId = "";
            status("连续预览已停止，请重新获取任务状态");
            refresh().catch(() => {});
          }
        };
        card.append(frame);
        if (manual && !preview) frame.addEventListener("click", e => {
          if (!frame.complete || !frame.naturalWidth) return;
          const rect = frame.getBoundingClientRect();
          const x = Math.max(0,Math.min(799,Math.floor((e.clientX-rect.left)*800/rect.width)));
          const y = Math.max(0,Math.min(449,Math.floor((e.clientY-rect.top)*450/rect.height)));
          execute(() => action("click",{x,y}));
        });
      }
      if(desktop && manual && task.has_frame && !preview && !rtcPreview && !liveTaskId && data.desktop_rtc_enabled)
        card.append(button("开启 WebRTC 视频预览（只读）",()=>startRtc(task,data.desktop_rtc_stun_url||"")));
      if(desktop && manual && task.has_frame && !preview && !rtcPreview && !liveTaskId && data.desktop_rtc_browser_turn)
        card.append(button("开启 TURN 中继预览（只读）",()=>startRtc(task,"",true)));
      if (manual && task.has_frame && !rtcActive && !rtcPreview) card.append(button(preview ? "停止连续预览" : "开启连续预览（只读）", async () => {
        liveTaskId = preview ? "" : task.id;
        await refresh();
      }));
      if (preview) card.append(node("p","连续预览不授予网站写权限；请先停止预览再操作或授权登录。"));
      if (task.provider === "browser_session" && !preview && !task.stop_requested &&
          ["paused","interrupted"].includes(task.status)) {
        card.append(button("恢复上次浏览器检查点",async () => {
          if (!confirm("重新打开该任务最近一次加密保存的安全 HTTPS 页面，不重放此前点击、输入或登录提交；恢复后任务暂停，请检查画面再继续。")) return;
          await action("restore",{});
        }));
      }
      if (desktop && !preview && !task.stop_requested && ["paused","interrupted"].includes(task.status)) {
        card.append(node("p","独立离线 Linux 沙箱。启动时自动恢复本任务最近一次有效的加密检查点，包括工作区文件、受控应用配置及允许恢复的应用列表；不恢复进程内存或未保存内容。"));
        card.append(button("启动 / 自动恢复桌面", () => action("start",{})));
        card.append(button("清除工作区检查点",async()=>{if(confirm("停止自动检查点并永久删除当前任务的已保存检查点？不会删除正在运行的桌面文件。"))await action("clear_workspace",{});}));
        if(task.status==="paused"){
          for(const [app,label] of [["editor","文本编辑器"],["files","文件管理器"],["terminal","终端"],["calculator","计算器"]])
            card.append(button(label,() => action("open_app",{app})));
          card.append(button("开启自动检查点",async()=>{if(confirm("仅为本次桌面会话授权每60秒加密保存工作区和受控配置；会话关闭或清除检查点后停止。是否开启？"))await action("enable_autosave",{});}));
          card.append(button("停止自动检查点",()=>action("disable_autosave",{})));
          card.append(button("保存工作区",async()=>{if(confirm("保存 workspace 中最多512个文件及目录、合计8MiB；仅替换当前任务检查点。确认保存？"))await action("save_workspace",{});}));
          card.append(button("保存并关闭桌面",async()=>{if(confirm("加密保存当前工作区、受控应用配置及应用列表后关闭；未保存的编辑内容及进程内存不会保留。确认？"))await action("save_close",{});}));
          card.append(button("关闭桌面",async()=>{if(confirm("未保存的临时文件将丢失，确认关闭？"))await action("close",{});}));
        }
      }
      if (manual && !preview) {
        if(!desktop){
        card.append(node("p","人工接管：可手动输入账号密码；输入仅经服务端计算通道转发，不进入 Agent 工具历史。仅在信任的网站使用登录授权。"));
        card.append(button("打开网页",async () => {const url=prompt("管理员允许的 HTTPS 网页"); if(url) await action("navigate",{url});}));
        }
        card.append(button("输入文字",async () => {const text=prompt("输入到当前焦点"); if(text) await action("type_text",{text});}));
        card.append(button("键盘",async () => {const key=prompt("按键（Tab / Enter / Escape / ArrowDown 等）","Tab"); if(key) await action("press_key",{key});}));
        card.append(button("向上滚动",() => action("scroll",{dy:-400})));
        card.append(button("向下滚动",() => action("scroll",{dy:400})));
        card.append(button("刷新画面",() => action("observe",{})));
        if(!desktop)card.append(button("允许当前站点一次登录提交",async () => {
          if (!confirm("仅允许当前页面域名的一次 POST 请求，60秒内有效。请确认你信任该网站，且只用于登录。")) return;
          await api(base + "/tasks/" + task.id + "/browser/login-grant","POST",{expected_updated:task.updated,confirm:true});
        }));
      }
      if (task.result) card.append(node("pre", task.result));
      if (task.error) card.append(node("p", task.error));
      const path = base + "/tasks/" + task.id;
      if (task.status === "queued") {
        card.append(button("后台执行", () => api(path + "/run", "POST")));
        if(!task.local_device_id&&!task.device_evidence_id){
        for (const [label, interval] of [["定时执行",0],["每24小时",86400],["每7天",604800]]) card.append(button(label, async () => {
          const value = prompt("多少分钟后执行？（0–43200）", "60");
          if (value === null) return;
          const minutes = Number(value);
          if (!value.trim() || !Number.isInteger(minutes) || minutes < 0 || minutes > 43200) throw new Error("请输入有效分钟数");
          await api(path + "/run", "POST", {delay_seconds: minutes * 60, repeat_seconds: interval});
        }));
        for (const [label,interval] of [["每日本地时间",86400],["每周本地时间",604800]]) card.append(button(label,async () => {
          const zone = prompt("IANA 时区，例如 Asia/Shanghai",Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC");
          if (zone === null) return;
          const first = new Date(Date.now()+3600000);
          const local = new Date(first.getTime()-first.getTimezoneOffset()*60000).toISOString().slice(0,16);
          const start = prompt("首次执行当地日期和时间（YYYY-MM-DDTHH:MM）",local);
          if (start === null) return;
          await api(path+"/run","POST",{repeat_seconds:interval,timezone:zone.trim(),local_start:start.trim()});
        }));
        }
      }
      if (task.status === "scheduled" && task.phase!=="device_wait") card.append(button("暂停", () => api(path + "/control/pause", "POST")));
      if (task.status === "running" && task.provider && !task.stop_requested) card.append(button(task.pause_requested ? "撤销暂停" : (task.phase === "tool" ? "暂停读取" : "步骤结束后暂停"), () => api(path + "/control/" + (task.pause_requested ? "resume" : "pause"), "POST")));
      if (task.status === "paused") card.append(button("恢复", () => api(path + "/control/resume", "POST")));
      if (["queued","scheduled","paused","running","manual","pending_approval"].includes(task.status) && !task.stop_requested)
        card.append(button("停止", () => api(path + "/control/stop", "POST")));
      if (!["running","scheduled","paused","manual"].includes(task.status)) card.append(button("删除", async () => {
        if (confirm("删除该任务及结果？")) return api(base + "/tasks/" + task.id, "DELETE");
      }));
      list.append(card);
    }
    const liveFrames = data.tasks.filter(task => task.id === liveTaskId && ["browser_session","desktop_session"].includes(task.provider) && task.status === "paused" && task.has_frame);
    if (!liveFrames.length) liveTaskId = "";
    if (!data.tasks.length) list.append(node("p", "暂无任务"));
  }
  async function execute(action, loadProfile = false) {
    if (busy) { status("正在处理浏览器请求，请在当前请求结束后重试"); return; }
    busy = true;
    try {
      const result=await action();
      await refresh(loadProfile);
      status(result?.cleanup_pending ? "任务已删除，云桌面状态正在后台清理" : "已更新");
    } catch (err) { status(err.message); }
    finally { busy = false; }
  }
  byId("dotDevicePair").addEventListener("click",()=>execute(async()=>{
    const grant=await api(base+"/devices/pairing","POST");
    prompt("请仅在你自己的电脑上输入此一次性配对码（5分钟有效）：",grant.code);
  }));
  byId("dotProfile").addEventListener("submit", e => {
    e.preventDefault(); execute(() => api(base + "/profile", "PUT", {name: byId("dotName").value, instructions: byId("dotInstructions").value}));
  });
  byId("dotClearBrowserProfile").addEventListener("click", () => execute(async () => {
    if (!confirm("清除当前账户保存的浏览器 Cookie 和本地存储？此操作不可撤销。")) return;
    await api(base + "/browser/profile","DELETE");
  }));
  byId("dotAutoLearn").addEventListener("change", e => execute(
    () => api(base + "/memory/settings","PUT",{auto_learn:e.target.checked}),true));
  byId("dotMemoryForm").addEventListener("submit", e => {
    e.preventDefault(); execute(() => api(base + "/memory", "PUT", {notes: byId("dotMemory").value}));
  });
  byId("dotGoalForm").addEventListener("submit", e => {
    e.preventDefault(); execute(async () => {
      const goal = byId("dotGoal").value, model = byId("dotModel").value, provider = byId("dotProvider").value, use_memory = byId("dotUseMemory").checked, multi_agent = byId("dotMultiAgent").checked;
      const desktop_vision=byId("dotDesktopVision").checked;
      const dynamic_agents=byId("dotDynamicAgents").checked;
      const device_evidence_id=byId("dotDeviceEvidence").value||null;
      const local_device_id=byId("dotAgentDevice").value;
      const local_device_budget=local_device_id?Number(byId("dotAgentBudget").value):1;
      const local_device_input_enabled=byId("dotAgentDeviceInput").checked;
      if(local_device_input_enabled&&(!local_device_id||local_device_budget<2||byId("dotAgentDevice").dataset.inputEnabled!=="1"))throw new Error("截图绑定输入需要已启用本机输入的设备，并至少授权2次请求");
      if(local_device_id){
        if(device_evidence_id||provider||multi_agent||use_memory||desktop_vision||dynamic_agents)throw new Error("本地自主请求仅支持单模型、无插件、无长期记忆");
        const scope=local_device_input_enabled?"截图、文本以及一次截图绑定的单击或导航键（每次需管理员审批及本机确认）":"截图或本机选择的文本（每次需本机确认）";
        if(!confirm("授权 Dot 为此任务向所选电脑最多申请 "+local_device_budget+" 次"+scope+"？截图和文本将发送给模型。"))return;
      }
      if(device_evidence_id){
        if(provider||multi_agent||use_memory||desktop_vision||dynamic_agents)throw new Error("本地设备结果仅支持单模型、无插件、无长期记忆分析");
        if(!confirm("将选中的本地设备结果发送给 Worker 模型分析？模型输出可能包含该数据，已发送内容无法撤回。"))return;
      }
      if(dynamic_agents && (!multi_agent || !provider || !provider.split(",").every(p=>["github","gmail","slack"].includes(p))))
        throw new Error("动态任务分配需要开启多 Agent 并选择只读插件");
      if(desktop_vision && provider!=="desktop_session")throw new Error("视觉操作只能用于独立云桌面任务");
      if(desktop_vision && !confirm("此任务会把云桌面截图作为图片输入发送给模型，并允许模型在隔离桌面操作。不要在该任务中输入不希望模型看到的秘密。是否授权？"))return;
      if (!pending || pending.goal !== goal || pending.model !== model || pending.provider !== provider || pending.use_memory !== use_memory || pending.multi_agent !== multi_agent || pending.desktop_vision !== desktop_vision || pending.dynamic_agents !== dynamic_agents || pending.device_evidence_id !== device_evidence_id || pending.local_device_id !== local_device_id || pending.local_device_budget !== local_device_budget || pending.local_device_input_enabled !== local_device_input_enabled) pending = {goal, model, provider, use_memory, multi_agent, desktop_vision, dynamic_agents, device_evidence_id, local_device_id, local_device_budget, local_device_input_enabled, idempotency_key: crypto.randomUUID()};
      await api(base + "/tasks", "POST", pending); pending = null; byId("dotGoal").value = ""; byId("dotDeviceEvidence").value=""; byId("dotAgentDevice").value=""; byId("dotAgentDeviceInput").checked=false; await loadLearnedMemory();
    });
  });
  byId("dotAgentDevice").addEventListener("change",()=>{
    const input=byId("dotAgentDeviceInput"),enabled=byId("dotAgentDevice").dataset.inputEnabled==="1"&&!!byId("dotAgentDevice").value;
    input.disabled=!enabled;
    if(!enabled)input.checked=false;
  });
  byId("dotRefresh").addEventListener("click", () => execute(async () => {}));
  byId("dotMarkAllRead").addEventListener("click", () => execute(
    () => api(base+"/notifications/read-all","POST")));
  byId("dotProactiveForm").addEventListener("submit", e => {
    e.preventDefault();
    execute(async () => {
      const model = byId("dotModel").value;
      if (!model) throw new Error("请先选择一个可用模型");
      await api(base+"/proactive/rules","POST",{
        goal:byId("dotProactiveGoal").value,
        model,
        provider:byId("dotProactiveProvider").value,
        interval_seconds:Number(byId("dotProactiveInterval").value),
        auto_execute:byId("dotProactiveAutoExecute").checked,
        use_memory:byId("dotProactiveUseMemory").checked
      });
      byId("dotProactiveGoal").value = "";
    });
  });
  execute(async () => {}, true);
  setInterval(() => { if (!document.hidden && owner && !busy && !liveTaskId && !rtcPreview && !localPreviewActive) execute(async () => {}); }, 4000);
  window.addEventListener("pagehide",()=>{
    localPreviewActive=false;
    for(const image of document.querySelectorAll("img[data-local-preview]")){image.removeAttribute("src");image.remove();}
    const preview=rtcPreview;
    rtcEpoch++;visibilityEpoch++;
    if(!preview)return;
    clearTimeout(preview.disconnectTimer);
    rtcPreview=null;preview.pc.close();
    if(preview.peer_id)fetch(base+"/tasks/"+preview.taskId+"/desktop/rtc/"+preview.peer_id,{
      method:"DELETE",headers:{"X-Chat2API-User-ID":owner},credentials:"same-origin",keepalive:true
    }).catch(()=>{});
  });
  document.addEventListener("visibilitychange", () => {
    if(document.hidden){
      visibilityEpoch++;rtcEpoch++;
      localPreviewActive=false;
      for(const image of document.querySelectorAll("img[data-local-preview]")){image.removeAttribute("src");image.remove();}
    }
    if (document.hidden && (liveTaskId||rtcPreview||rtcRecovering)) {
      liveTaskId = "";
      stopRtc().then(()=>refresh()).catch(()=>{});
    }
  });
})();
