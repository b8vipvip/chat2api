(() => {
  "use strict";
  const KEY="__CHAT2API_TEXT_MODEL_TASK_UI_V147__";
  if(globalThis[KEY])return;
  globalThis[KEY]={revision:147};
  const el=id=>document.getElementById(id);
  const esc=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const get=async (path,options={})=>api(path,options);
  let busy=false;
  let pendingRead=null, readEpoch=0;
  function build(){
    const view=el("view-text-models");
    if(!view)return;
    if(el("modelTasksV147"))return;
    view.innerHTML=`
      <div class="panel" id="modelTasksV147">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px">
          <div><h2>模型与多模态能力管理</h2><div class="muted">手动或每日定时同步所有在线 Worker；页面模型可选不代表图片能力已实机验证。图像生成只在浏览器传输声明中展示，不能当作模型/配额成功证据。</div></div>
          <div class="toolbar"><button class="action good" id="modelDiscoverAllV147">同步模型</button>
          <button class="action" id="modelReloadV147">刷新状态</button></div>
        </div>
        <div class="toolbar" style="flex-wrap:wrap;gap:8px;margin:12px 0">
          <label>服务端默认模型（所有外部模型名统一映射） <select id="modelDefaultMappingV147"><option value="">请选择已发现模型</option></select></label>
          <button class="action" id="modelSaveMappingV147">保存默认模型</button>
          <label>自定义模型 ID <input id="modelCustomIdV147" maxlength="128" placeholder="例如：my-custom-model"></label>
          <label>显示名称 <input id="modelCustomLabelV147" maxlength="140" placeholder="可选"></label>
          <button class="action" id="modelAddCustomV147">添加自定义模型</button>
          <label><input type="checkbox" id="modelScheduleEnabledV147"> 每日定时同步</label>
          <label>时间 <input type="time" id="modelScheduleTimeV147" value="03:00"></label>
          <label>UTC 偏移（分钟） <input type="number" id="modelScheduleOffsetV147" min="-720" max="840" value="480" step="15"></label>
          <button class="action" id="modelSaveScheduleV147">保存定时</button>
          <span class="muted" id="modelScheduleStatusV147"></span>
        </div>
        <div class="muted" id="modelOverviewV147">正在读取模型信息…</div>
        <div class="scroll"><table><thead><tr><th>模型</th><th>状态</th><th>模型来源</th><th>多模态能力证据</th><th>可尝试调用 Worker</th><th>管理</th></tr></thead>
          <tbody id="modelTableV147"></tbody></table></div>
      </div>
      <div class="panel" id="modelAvailableModelsPanelV147" style="margin-top:14px">
        <h3>可用模型</h3>
        <div class="muted" id="modelAvailableModelsStatusV147">等待同步模型任务结果…</div>
        <div class="scroll"><table><thead><tr><th>模型</th><th>Worker 来源</th><th>Worker 数</th><th>说明</th></tr></thead>
          <tbody id="modelAvailableModelsTableV147"><tr><td colspan="4">尚未同步可用模型。</td></tr></tbody></table></div>
      </div>
      <div class="panel" style="margin-top:14px">
        <h3>当前模型任务进度</h3><div class="muted">展示手动和定时同步任务；Worker 错误、步骤日志按任务保留并可导出。</div>
        <div class="scroll"><table><thead><tr><th>任务 ID / 目标</th><th>Worker</th><th>进度</th><th>结果 / 错误</th><th>日志</th></tr></thead>
        <tbody id="modelTaskProgressV147"></tbody></table></div>
      </div>
      <div class="panel" style="margin-top:14px">
        <h3>任务记录</h3><div class="muted">每条代表一轮同步模型或验证模型任务；支持导出该轮全部 Worker 的任务执行日志。</div>
        <div class="scroll"><table><thead><tr><th>任务时间 (UTC)</th><th>任务类型</th><th>目标模型</th><th>Worker 结果</th><th>操作</th></tr></thead>
        <tbody id="modelTaskHistoryV147"></tbody></table></div>
      </div>
    `;
    el("modelDiscoverAllV147").onclick=async()=>act("/api/admin/text-model-tasks/sync");
    el("modelSaveMappingV147").onclick=async()=>{
      try{
        await api("/api/admin/text-model-minimum",{method:"PATCH",body:{model_id:el("modelDefaultMappingV147").value.trim()||null}});
        el("modelDefaultMappingV147").dataset.loaded="";
        await refresh(true);
      }catch(error){alert("保存默认模型映射失败："+String(error.message||error))}
    };
    el("modelAddCustomV147").onclick=async()=>{
      const model=el("modelCustomIdV147").value.trim();
      const label=el("modelCustomLabelV147").value.trim();
      if(!model){alert("请输入自定义模型 ID");return}
      try{
        await api("/api/admin/text-models/custom",{method:"POST",body:{model_id:model,label:label||null}});
        el("modelCustomIdV147").value="";
        el("modelCustomLabelV147").value="";
        await refresh(true);
      }catch(error){alert("添加自定义模型失败："+String(error.message||error))}
    };
    el("modelSaveScheduleV147").onclick=async()=>{
      try{
        const offset=el("modelScheduleOffsetV147");
        if(!offset.value.trim()||!offset.checkValidity())throw new Error("请输入有效 UTC 偏移分钟数");
        await api("/api/admin/text-model-sync-schedule",{method:"PATCH",body:{
          enabled:el("modelScheduleEnabledV147").checked,
          time:el("modelScheduleTimeV147").value,
          utc_offset_minutes:Number(offset.value)
        }});
        el("modelScheduleEnabledV147").dataset.loaded="";
        await refresh(true);
      }catch(error){alert("保存同步定时失败："+String(error.message||error))}
    };
    el("modelReloadV147").onclick=()=>refresh(true);
    view.addEventListener("click",async event=>{
      const b=event.target.closest("button[data-model-default],button[data-model-verify],button[data-model-toggle],button[data-model-delete-custom],button[data-task-log]");
      if(!b)return;
      if(b.dataset.taskLog){
        await logs(b.dataset.taskLog,b.dataset.logWorker||"");return;
      }
      if(b.dataset.modelDefault){
        b.disabled=true;
        try{
          await api("/api/admin/text-model-minimum",{method:"PATCH",body:{model_id:b.dataset.modelDefault}});
          el("modelDefaultMappingV147").dataset.loaded="";
          await refresh(true);
        }catch(error){alert("设置默认模型失败："+String(error.message||error))}
        finally{b.disabled=false}
        return;
      }
      if(b.dataset.modelDeleteCustom){
        b.disabled=true;
        try{
          await api("/api/admin/text-models/custom/"+encodeURIComponent(b.dataset.modelDeleteCustom),{method:"DELETE"});
          await refresh(true);
        }catch(error){alert("删除自定义模型失败："+String(error.message||error))}
        finally{b.disabled=false}
        return;
      }
      if(b.dataset.modelVerify){
        await act("/api/admin/text-models/"+encodeURIComponent(b.dataset.modelVerify)+"/validate");
        return;
      }
      if(b.dataset.modelToggle){
        b.disabled=true;
        try{
          await api("/api/admin/text-models/"+encodeURIComponent(b.dataset.modelToggle),{
            method:"PATCH",body:{enabled:b.dataset.modelEnable==="true"},
          });
          await refresh(true);
        }catch(error){alert("模型更新失败："+String(error.message||error))}
        finally{b.disabled=false}
      }
    });
  }
  async function logs(task,worker){
    try{
      const url="/api/admin/text-model-tasks/"+encodeURIComponent(task)+"/logs"+
        (worker?"?worker="+encodeURIComponent(worker):"");
      const h=typeof headers==="function"?headers(key()):{};
      const response=await fetch(url,{headers:h,cache:"no-store"});
      if(!response.ok)throw new Error(response.status+" "+await response.text());
      const blob=await response.blob();
      const temp=URL.createObjectURL(blob),link=document.createElement("a");
      link.href=temp;link.download=task+(worker?"-"+worker:"")+"-worker-model.log";
      document.body.appendChild(link);link.click();link.remove();
      setTimeout(()=>URL.revokeObjectURL(temp),3000);
    }catch(error){alert("导出 Worker 任务日志失败："+String(error.message||error))}
  }
  async function act(path){
    if(busy)return;
    busy=true;
    const button=el("modelDiscoverAllV147");
    if(button)button.disabled=true;
    try{
      const task=await api(path,{method:"POST"});
      if(el("modelOverviewV147"))el("modelOverviewV147").textContent=
        "任务已下发 "+task.id+"；页面将显示每个 Worker 的返回进度";
      await refresh(true);
    }catch(error){alert("任务下发失败："+String(error.message||error))}
    finally{busy=false;if(button)button.disabled=false}
  }
  const button=(title,attr,value,other="")=>`<button class="action" ${attr}="${esc(value)}" ${other}>${esc(title)}</button>`;
  function render(models,tasks){
    const workers=models.workers||[];
    const workerById=new Map(workers.map(w=>[w.client_id,w]));
    const live=new Set(workers.filter(w=>w.online&&w.routing_ready).map(w=>w.client_id));
    const rows=models.data||[];
    const defaultModel=models.default_model||models.legacy_minimum_model||"";
    const evidenceByModel=tasks.capability_evidence||{};
    const mapping=el("modelDefaultMappingV147");
    if(mapping){
      const current=mapping.value;
      const choices=rows.filter(row=>row.enabled&&row.custom!==true&&row.id!=="default")
        .sort((a,b)=>a.id.localeCompare(b.id));
      const markup='<option value="">请选择已发现模型</option>'+choices.map(row=>
        '<option value="'+esc(row.id)+'">'+esc(row.id)+'</option>').join("");
      if(mapping.dataset.signature!==markup){
        mapping.innerHTML=markup;
        mapping.dataset.signature=markup;
      }
      const selected=current&&choices.some(row=>row.id===current)?current:defaultModel;
      mapping.value=choices.some(row=>row.id===selected)?selected:"";
    }
    const schedule=tasks.schedule||{};
    const enabled=el("modelScheduleEnabledV147");
    if(enabled&&!enabled.dataset.loaded){
      enabled.checked=schedule.enabled===true;
      el("modelScheduleTimeV147").value=schedule.time||"03:00";
      el("modelScheduleOffsetV147").value=schedule.utc_offset_minutes??480;
      enabled.dataset.loaded="1";
    }
    if(el("modelScheduleStatusV147"))el("modelScheduleStatusV147").textContent=
      "上次定时执行："+(schedule.last_scheduled_day||"尚未执行");
    const operation=(details,name)=>{
      const e=details?.operations?.[name]||{};
      if(e.state==="picker_validated")return "选择已验证";
      if(e.state==="model_reported")return "模型已上报";
      if(e.state==="transport_advertised")return "仅浏览器声明";
      return "未验证";
    };
    const modelBox=el("modelTableV147");
    if(modelBox)modelBox.innerHTML=rows.map(row=>{
      const sources=(row.observed_by||[]).map(id=>{
        const w=workerById.get(id);
        const verified=(row.verified_by||[]).includes(id);
        const selectable=row.source_details?.[id]?.selectable!==false;
        return `<div title="${esc(id)} · ${esc(w?.updated_at||"")}"><code>${esc(id)}</code>
          <small class="muted"> · ${esc(w?.name||"")} · ${row.id==="default"?"免费账户 · 页面默认":verified?"已验证":selectable?"已同步":"页面选项不可操作"}</small></div>`;
      }).join("")||"—";
      const callable=row.id==="default"?(row.routable_by||[]):row.enabled?(row.observed_by||[]).filter(id=>live.has(id) && row.source_details?.[id]?.selectable!==false):[];
      const label=row.id==="default"?"页面默认 · 型号未知":!row.enabled?"已停用":row.verified_by?.length?"存在已验证来源":"已同步 · 未验证";
      const isDefault=row.id===defaultModel;
      const evidence=evidenceByModel[row.id];
      const capabilities=evidence
        ? `<div>文本：${esc(operation(evidence,"text_input"))}</div>
           <div>图片理解：${esc(operation(evidence,"image_input"))}</div>
           <div>图片生成：${esc(operation(evidence,"image_generation"))}</div>
           <div class="muted" title="仅说明 Extension 当前声明可执行图片任务，并不证明选中模型或账户配额已完成图片生成">图片编辑：${esc(operation(evidence,"image_edit"))}</div>`
        : '<span class="muted">未取得能力证据</span>';
      if(row.id==="default")return `<tr><td>默认逻辑路由<div class="muted">映射：${esc(defaultModel||"未配置")}</div></td><td>${label}</td><td>${sources}</td><td>Worker 保持页面当前模型，不执行菜单切换</td><td>${callable.length} 个</td><td>使用上方默认模型配置</td></tr>`;
      const customActions=row.custom===true?button("删除自定义模型","data-model-delete-custom",row.id):button("验证","data-model-verify",row.id);
      return `<tr><td><code>${esc(row.id)}</code>${row.custom===true?' <span class="muted">（自定义）</span>':''}${isDefault?' <span class="muted" style="font-weight:700">（默认）</span>':''}</td><td>${label}</td>
        <td>${sources}</td><td>${capabilities}</td><td title="${esc(callable.join(", "))}">${callable.length} 个</td>
        <td><div class="rowactions" style="display:flex;gap:6px">
          ${customActions}
          ${isDefault?'<span class="muted" style="align-self:center">当前默认</span>':row.enabled?button("设为默认","data-model-default",row.id):''}
          ${button(row.enabled?"停用":"启用","data-model-toggle",row.id,
            'data-model-enable="'+(!row.enabled)+'"')}</div></td></tr>`;
    }).join("")||'<tr><td colspan="6">暂无来自 Worker 的模型同步记录。点击「同步模型」执行任务。</td></tr>';
    const availableRows = Array.isArray(tasks.available_models) ? tasks.available_models : [];
    const availableTask = tasks.available_models_task || null;
    const availableStatus = el("modelAvailableModelsStatusV147");
    if (availableStatus) {
      const stateLabel = {
        completed: "最近一次同步已完成",
        partial: "最近一次同步部分 Worker 成功",
        running: "最近一次同步仍在执行",
        failed: "最近一次同步未取得成功结果",
        not_started: "尚未执行同步",
      }[availableTask?.state || "not_started"];
      availableStatus.textContent = stateLabel
        + (availableTask ? " · 任务 " + availableTask.id + " · " + availableTask.completed_workers + "/" + availableTask.total_workers + " 个 Worker 完成" : "")
        + " · 服务端默认模型：" + (tasks.available_models_default_mapping || defaultModel || "未配置");
    }
    const availableBox = el("modelAvailableModelsTableV147");
    if (availableBox) availableBox.innerHTML = availableRows.map(row => {
      const workerNames = (row.workers || []).map(worker =>
        esc(worker.name || worker.client_id) + " <small class=\"muted\">(" + (worker.online ? "在线" : "最近同步") + ")</small>"
      ).join("<br>") || "—";
      const description = row.is_default_only
        ? "Free 账号页面默认选项；实际模型名称不可见，按上方默认模型映射路由"
        : "来自 Worker 最近一次同步返回的模型菜单";
      return "<tr><td><code>" + esc(row.id) + "</code><div class=\"muted\">" + esc(row.label) + "</div></td>"
        + "<td>" + workerNames + "</td><td>" + Number(row.worker_count || 0) + "</td>"
        + "<td>" + esc(description) + "</td></tr>";
    }).join("") || '<tr><td colspan="4">最近一次同步没有返回可用模型。点击「同步模型」重新获取。</td></tr>';
    const hist=tasks.data||[];
    const current=hist[0]||null;
    const prog=el("modelTaskProgressV147");
    if(prog)prog.innerHTML=current?Object.entries(current.workers||{}).map(([id,w])=>{
      const info=workerById.get(id);
      return `<tr><td><code>${esc(current.id)}</code><div>${esc(current.kind)} · ${esc(current.model||"全部模型")}</div></td>
        <td><code>${esc(id)}</code><div class="muted">${esc(info?.name||"")}</div></td>
        <td>${esc(w.state)} · ${Number(w.progress||0)}%<div><progress max="100" value="${Number(w.progress||0)}"></progress></div></td>
        <td>${esc((w.models||[]).join(", ")||"—")}<div style="color:var(--bad)">${esc(w.error||"")}</div></td>
        <td>${button("导出此 Worker 日志","data-task-log",current.id,'data-log-worker="'+esc(id)+'"')}</td></tr>`;
    }).join(""):'<tr><td colspan="5">尚未发起任何同步或验证任务。</td></tr>';
    const history=el("modelTaskHistoryV147");
    if(history)history.innerHTML=hist.map(task=>{
      const states=Object.values(task.workers||{}).map(w=>w.state);
      const result=states.length?states.join(" / "):"无目标";
      return `<tr><td>${esc(task.created_at)}</td>
        <td>${task.kind==="validate"?"验证模型":"同步模型"} · ${task.trigger==="scheduled"?"定时":"手动"}</td><td>${esc(task.model||"全部在线 Worker")}</td>
        <td>${esc(result)}</td><td>${button("导出本轮日志","data-task-log",task.id)}</td></tr>`;
    }).join("")||'<tr><td colspan="5">暂无模型任务记录。</td></tr>';
    const overview=el("modelOverviewV147");
    if(overview)overview.textContent=`模型 ${rows.length} · 在线 Worker ${workers.filter(x=>x.online).length} · 已登录就绪 ${live.size} · 同步/验证任务 ${hist.length}`;
  }
  function canReadTasks(){
    return Boolean(el("view-text-models")?.classList.contains("active")
      && el("modelTasksV147") && !document.hidden
      && (!window.chat2apiAdminStartup || document.documentElement.dataset.adminV17Authenticated==="true"));
  }
  function cancelTaskRead(){
    const previous=pendingRead;
    readEpoch++;
    pendingRead=null;
    if(previous)previous.controller.abort();
  }
  async function refresh(showError=false){
    if(!canReadTasks())return;
    if(pendingRead){
      const previous=pendingRead;
      if(!showError)return previous.promise;
      // Explicit refresh after a mutation must not be satisfied by a read
      // started before that mutation. Join one trailing read instead.
      previous.superseded=true;
      if(!previous.followup)previous.followup=previous.promise.then(()=>{
        if(previous.epoch===readEpoch&&canReadTasks())return refresh(true);
      });
      return previous.followup;
    }
    const request={epoch:readEpoch,controller:new AbortController(),superseded:false,followup:null,promise:null};
    pendingRead=request;
    const current=()=>pendingRead===request&&request.epoch===readEpoch&&canReadTasks()&&!request.superseded;
    request.promise=(async()=>{
      try{
        const options={signal:request.controller.signal};
        const [models,tasks]=await Promise.all([get("/api/admin/text-models",options),get("/api/admin/text-model-tasks",options)]);
        if(current())render(models,tasks);
      }catch(error){
        if(current()&&showError&&el("modelOverviewV147"))el("modelOverviewV147").textContent=
          "无法读取模型任务："+String(error.message||error);
        // If one GET failed, retire its sibling too; do not accumulate
        // unfinished reads under a subsequent interval.
        request.controller.abort();
      }finally{
        if(pendingRead===request)pendingRead=null;
      }
    })();
    return request.promise;
  }
  function syncTaskReadLifecycle(){
    if(!canReadTasks()){cancelTaskRead();return;}
    void refresh(!pendingRead);
  }
  function start(){
    const attempt=()=>{
      build();
      if(el("modelTasksV147"))syncTaskReadLifecycle();
      else setTimeout(attempt,120);
    };
    setTimeout(attempt,30);
    setInterval(()=>{
      if(canReadTasks())void refresh(false);
      else if(pendingRead)cancelTaskRead();
    },2500);
    // Invalidate before the normal nav click changes the hash; a response
    // already queued from the prior visit cannot repaint a rapid re-entry.
    document.addEventListener("click",event=>{
      const button=event.target?.closest?.(".nav button[data-view]");
      if(button&&button.dataset.view!=="text-models")cancelTaskRead();
    },true);
    window.addEventListener("hashchange",syncTaskReadLifecycle);
    document.addEventListener("visibilitychange",syncTaskReadLifecycle);
    window.addEventListener("chat2api-admin-session-changed",event=>{
      if(!event.detail?.authenticated)cancelTaskRead();
      else syncTaskReadLifecycle();
    });
  }
  if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",start);
  else start();
})();