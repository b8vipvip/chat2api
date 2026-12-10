(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const state = { user:null, userId:"", keyId:"", references:[], pending:[], tasks:[], activeId:"", busy:false, poll:null, pollInFlight:false, toast:null, githubStatus:null, reviewing:false, activeTask:null, reviewAttemptedForTask:"", shotPreviewKey:"" };
  const statuses = {planning:"AI 规划中",queued:"等待渲染",rendering:"逐帧渲染",encoding:"合成 MP4",validating:"校验中",completed:"已完成",failed:"失败",cancelled:"已取消",stalled:"任务中断"};

  function reqId() {
    const value = window.crypto && window.crypto.randomUUID ? window.crypto.randomUUID().replace(/-/g,"") : Date.now().toString(16)+Math.random().toString(16).slice(2);
    return "req_vid" + value.slice(0,48);
  }
  function headers(extra) {
    const value = Object.assign({"Accept":"application/json"},extra || {});
    if(state.keyId)value["X-Chat2API-User-Key-ID"]=state.keyId;
    if(state.userId)value["X-Chat2API-User-ID"]=state.userId;
    return value;
  }
  async function api(path, options) {
    const opts=options || {};
    const response=await fetch(path,{credentials:"same-origin",cache:"no-store",method:opts.method || "GET",headers:headers(opts.headers),body:opts.body});
    let payload=null;
    if((response.headers.get("content-type") || "").includes("application/json")){try{payload=await response.json();}catch{}}
    if(!response.ok){
      const detail=payload && payload.detail;
      const message=typeof detail==="string"?detail:(detail && detail.message) || (payload && payload.error && payload.error.message) || ("请求失败（HTTP "+response.status+"）");
      const error=new Error(message);error.status=response.status;throw error;
    }
    return payload;
  }
  function toast(message){
    const node=$("videoToast");node.textContent=String(message || "");node.classList.add("visible");
    window.clearTimeout(state.toast);state.toast=window.setTimeout(()=>node.classList.remove("visible"),2600);
  }
  function error(message){$("videoFormError").textContent=String(message || "");}
  function busy(value,label){
    state.busy=Boolean(value);$("videoGenerateButton").disabled=state.busy;$("videoEnhancePromptButton").disabled=state.busy;
    $("videoUploadReferenceButton").disabled=state.busy;
    $("videoGenerateButton").textContent=state.busy?(label || "处理中…"):"✦ 生成视频";
  }
  function applyTheme(theme,persist){
    const allowed=["light","dark","warm","ocean","forest","lavender"];
    const selected=allowed.includes(theme)?theme:"light";
    document.documentElement.dataset.theme=selected;$("videoThemeSelect").value=selected;
    if(persist){try{localStorage.setItem("chat2api.webchat.theme",selected);}catch{}}
  }
  function bind(){
    $("openVideoSidebar").addEventListener("click",()=>document.body.classList.add("sidebar-open"));
    $("closeVideoSidebar").addEventListener("click",()=>document.body.classList.remove("sidebar-open"));
    $("videoThemeSelect").addEventListener("change",e=>applyTheme(e.target.value,true));
    $("videoLogoutButton").addEventListener("click",async()=>{try{await api("/api/user/logout",{method:"POST"});}catch{}window.location.assign("/chat");});
    $("videoPrompt").addEventListener("input",()=>{$("videoPromptCount").textContent=$("videoPrompt").value.length+" / 8000";});
    $("videoUploadReferenceButton").addEventListener("click",()=>$("videoReferenceInput").click());
    $("videoReferenceInput").addEventListener("change",uploadReferences);
    $("videoAddHistoricalReference").addEventListener("click",addHistoricalReference);
    $("videoEnhancePromptButton").addEventListener("click",enhancePrompt);
    $("videoGenerateButton").addEventListener("click",generate);
    $("videoNextStageButton").addEventListener("click",runNextStage);
    $("videoAuditButton").addEventListener("click",runFinalAudit);
    $("videoSyncGitHubButton").addEventListener("click",runGitHubSync);
    $("videoReviewRenderButton").addEventListener("click",()=>maybeReviewRenderedTask(state.activeTask,true));
    $("videoGithubAuthorizeButton").addEventListener("click",()=>window.location.assign("/api/user/plugins/oauth/github/start?access=write"));
    $("videoCancelButton").addEventListener("click",cancelTask);
    $("videoRetryRenderButton").addEventListener("click",retryRender);
    $("videoViewSceneButton").addEventListener("click",()=>{$("videoSceneDetails").hidden=false;$("videoSceneDetails").open=!$("videoSceneDetails").open;});
    $("videoNewProjectButton").addEventListener("click",newProject);
  }
  async function loadAccount(){
    const me=await api("/api/user/me");state.user=me.user || {};state.userId=String(state.user.user_id || "");
    if(!state.userId)throw new Error("账户身份不可用，请重新登录");
    const name=String(state.user.display_name || state.user.email || "用户");
    $("videoAccountName").textContent=name;$("videoAccountEmail").textContent=String(state.user.email || "");
    $("videoAccountAvatar").textContent=Array.from(name)[0] || "U";
    $("videoConnectionState").textContent="账户已连接";$("videoConnectionState").classList.add("ready");
  }
  async function loadSession(){
    const session=await api("/api/user/chat/session");state.keyId=String(session.key_id || "");
    if(!state.keyId)throw new Error("Web Chat 服务身份不可用");
  }
  async function loadModels(){
    const result=await api("/api/user/chat/models");const rows=Array.isArray(result.data)?result.data:[];
    const select=$("videoModelSelect");select.replaceChildren();
    if(!rows.some(row=>row.id==="default")){const option=document.createElement("option");option.value="default";option.textContent="默认模型";select.appendChild(option);}
    rows.forEach(row=>{if(!row || typeof row.id!=="string")return;const option=document.createElement("option");option.value=row.id;option.textContent=row.id==="default"?"默认模型":(row.name || row.id);select.appendChild(option);});
    select.value=rows.some(row=>row.id==="default")?"default":(rows[0] && rows[0].id || "default");
  }
  async function loadGithubStatus(){
    const label=$("videoGithubStatus");
    try{
      const result=await api("/api/user/plugins");
      const rows=Array.isArray(result.data)?result.data:[];
      const github=rows.find(row=>row && row.id==="github") || null;
      state.githubStatus=github;
      if(!github || !github.enabled){
        label.textContent="GitHub 插件尚未启用；请先在插件管理中启用 GitHub。";
      }else if(!github.connected){
        label.textContent="尚未连接 GitHub。点击下方按钮连接并授予 public_repo 写入权限。";
      }else if(github.write_authorization_required){
        label.textContent="当前 GitHub 连接只有读取权限。需要重新授权 public_repo，才能提交公开仓库。";
      }else{
        label.textContent="GitHub 已连接并具备写入授权。提交前仍会验证目标仓库 push 权限。";
      }
    }catch(err){label.textContent=err.message || "无法读取 GitHub 授权状态";}
  }
  async function loadReferences(){
    const result=await api("/api/user/video/references?limit=40");state.references=Array.isArray(result.data)?result.data:[];
    const select=$("videoHistoricalReference");select.replaceChildren();
    const empty=document.createElement("option");empty.value="";empty.textContent=state.references.length?"选择一张历史参考图…":"暂无历史参考图";select.appendChild(empty);
    state.references.forEach(row=>{const option=document.createElement("option");option.value=row.id;option.textContent=row.filename+" · "+new Date(row.created_at).toLocaleString();select.appendChild(option);});
  }
  async function loadTasks(){
    const result=await api("/api/user/video/tasks?limit=30");state.tasks=Array.isArray(result.data)?result.data:[];
    renderTaskList();
    if(!state.activeId){const active=state.tasks.find(row=>["planning","queued","rendering","encoding","validating"].includes(row.status));if(active){state.activeId=active.id;await loadTask(active.id);}}
  }
  async function refreshTasks(){const result=await api("/api/user/video/tasks?limit=30");state.tasks=Array.isArray(result.data)?result.data:[];renderTaskList();}
  function renderTaskList(){
    const root=$("videoProjectList");root.replaceChildren();
    if(!state.tasks.length){const empty=document.createElement("div");empty.className="muted-empty";empty.textContent="还没有视频项目";root.appendChild(empty);return;}
    state.tasks.forEach(task=>{
      const button=document.createElement("button");button.type="button";button.className="conversation-item"+(task.id===state.activeId?" active":"");
      const wrapper=document.createElement("span");wrapper.style.minWidth="0";wrapper.style.flex="1";
      const title=document.createElement("span");title.className="conversation-title";title.textContent=String(task.prompt || "未命名视频").slice(0,42);
      const status=document.createElement("span");status.className="video-project-status";status.textContent=taskStatus(task);
      wrapper.append(title,status);button.appendChild(wrapper);button.addEventListener("click",()=>loadTask(task.id));root.appendChild(button);
    });
  }
  function renderReferences(){
    const root=$("videoReferenceGrid");root.replaceChildren();$("videoReferenceCount").textContent=state.pending.length+" / 4";
    if(!state.pending.length){const empty=document.createElement("div");empty.className="video-reference-empty";empty.textContent="尚未添加参考图片";root.appendChild(empty);return;}
    state.pending.forEach((item,index)=>{
      const card=document.createElement("div");card.className="video-reference-item";
      const image=document.createElement("img");image.alt=item.filename || "参考图片";image.src=item.objectUrl || item.preview_url || "";
      const label=document.createElement("span");label.textContent=item.filename || "参考图片";
      const remove=document.createElement("button");remove.type="button";remove.className="video-reference-remove";remove.textContent="×";remove.setAttribute("aria-label","移除参考图片");
      remove.addEventListener("click",()=>{const old=state.pending.splice(index,1)[0];if(old.objectUrl)URL.revokeObjectURL(old.objectUrl);renderReferences();});
      card.append(image,label,remove);root.appendChild(card);
    });
  }
  async function compress(file){
    if(!file.type.startsWith("image/"))throw new Error("请选择图片文件");
    if(file.size>20*1024*1024)throw new Error("原始图片不能超过 20 MiB");
    const bitmap=await createImageBitmap(file);const scale=Math.min(1,1600/Math.max(bitmap.width,bitmap.height));
    const canvas=document.createElement("canvas");canvas.width=Math.max(1,Math.round(bitmap.width*scale));canvas.height=Math.max(1,Math.round(bitmap.height*scale));
    const ctx=canvas.getContext("2d");if(!ctx)throw new Error("浏览器不支持图片处理");
    ctx.fillStyle="#fff";ctx.fillRect(0,0,canvas.width,canvas.height);ctx.drawImage(bitmap,0,0,canvas.width,canvas.height);bitmap.close();
    const blob=await new Promise(resolve=>canvas.toBlob(resolve,"image/jpeg",0.84));
    if(!blob || blob.size>3*1024*1024)throw new Error("图片压缩失败或文件过大");return blob;
  }
  function blobData(blob){
    return new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(String(reader.result || ""));reader.onerror=()=>reject(new Error("图片读取失败"));reader.readAsDataURL(blob);});
  }
  async function uploadReferences(event){
    const files=Array.from(event.target.files || []);event.target.value="";
    if(state.pending.length+files.length>4){error("最多添加 4 张参考图片");return;}
    $("videoUploadReferenceButton").disabled=true;error("");
    try{
      for(const file of files){
        const blob=await compress(file);const data=await blobData(blob);const comma=data.indexOf(",");
        const filename=(file.name || "reference").replace(/\.[^.]+$/,"").slice(0,120)+".jpg";
        const result=await api("/api/user/video/references",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({filename,mime_type:"image/jpeg",data_base64:data.slice(comma+1),purpose:"vision"})});
        state.pending.push({id:result.id,filename:result.filename,mime_type:result.mime_type,preview_url:result.preview_url,dataUrl:data,objectUrl:URL.createObjectURL(blob)});
      }
      renderReferences();await loadReferences();
    }catch(err){error(err.message || "参考图片上传失败");}
    finally{$("videoUploadReferenceButton").disabled=false;}
  }
  async function referenceData(item){
    if(item.dataUrl)return item.dataUrl;
    const response=await fetch(item.preview_url || ("/api/user/chat/files/"+encodeURIComponent(item.id)+"/download"),{credentials:"same-origin",cache:"no-store",headers:headers()});
    if(!response.ok)throw new Error("历史参考图读取失败");
    const blob=await response.blob();if(!blob.type.startsWith("image/"))throw new Error("历史文件不是图片");
    item.objectUrl=URL.createObjectURL(blob);item.dataUrl=await blobData(blob);return item.dataUrl;
  }
  async function addHistoricalReference(){
    const id=$("videoHistoricalReference").value;if(!id)return;
    if(state.pending.length>=4){error("最多添加 4 张参考图片");return;}
    if(state.pending.some(item=>item.id===id)){toast("这张图片已经添加");return;}
    const row=state.references.find(item=>item.id===id);if(!row)return;
    try{const item=Object.assign({},row,{dataUrl:"",objectUrl:""});await referenceData(item);state.pending.push(item);renderReferences();error("");}
    catch(err){error(err.message);}
  }
  async function ensureLastReference(){
    if(!$("videoReuseLastReference").checked)return;
    if(!state.references.length)await loadReferences();
    if(!state.references.length)throw new Error("当前账户没有可沿用的历史参考图");
    const latest=state.references[0];
    if(state.pending.some(item=>item.id===latest.id))return;
    if(state.pending.length>=4)throw new Error("沿用上次参考图后最多只能保留 4 张参考图片");
    const item=Object.assign({},latest,{dataUrl:"",objectUrl:""});
    await referenceData(item);
    state.pending.unshift(item);
    renderReferences();
  }
  function parameters(){
    return {duration_seconds:Number($("videoDuration").value),aspect_ratio:$("videoAspectRatio").value,resolution:$("videoResolution").value,fps:Number($("videoFps").value),style:$("videoStyle").value,camera_motion:$("videoCameraMotion").value,audio:$("videoAudioEnabled").checked,quality:$("videoQuality").value,seed:Number($("videoSeed").value || 0)};
  }
  async function mode1(messages,model){
    const result=await api("/api/user/chat/completions",{method:"POST",headers:{"Content-Type":"application/json","X-Chat2API-Request-ID":reqId()},body:JSON.stringify({model:model || "default",messages,stream:false})});
    const content=result.choices && result.choices[0] && result.choices[0].message && result.choices[0].message.content;
    if(typeof content==="string")return content;
    if(Array.isArray(content))return content.map(part=>typeof part==="string"?part:(part && part.text || "")).join("\n");
    throw new Error("AI 没有返回有效内容");
  }
  async function enhancePrompt(){
    const prompt=$("videoPrompt").value.trim();if(!prompt){error("请先填写视频提示词");return;}
    busy(true,"正在优化提示词…");error("");
    try{
      const result=await mode1([{role:"system",content:"你是专业视频导演和提示词设计师。把用户描述优化成具体、自然、可执行的视频提示词，补充主体、环境、动作、镜头、光线、材质和情绪，但不改变核心意图。只返回优化后的中文提示词，不要解释。"},
        {role:"user",content:"原始提示词："+prompt+"\n负面提示词："+$("videoNegativePrompt").value.trim()}],$("videoModelSelect").value);
      $("videoPrompt").value=result.trim().slice(0,8000);$("videoPromptCount").textContent=$("videoPrompt").value.length+" / 8000";toast("提示词优化完成");
    }catch(err){error(err.message || "提示词优化失败");}finally{busy(false);}
  }
  async function generate(){
    if(state.busy)return;
    const prompt=$("videoPrompt").value.trim();if(!prompt){error("请先填写视频提示词");$("videoPrompt").focus();return;}
    error("");busy(true,"正在创建视频工程…");
    try{
      await ensureLastReference();
      const p=parameters(),model=$("videoModelSelect").value || "default";
      const ids=state.pending.map(item=>item.id).filter(Boolean).slice(0,4);
      const task=await api("/api/user/video/tasks",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({
        prompt,negative_prompt:$("videoNegativePrompt").value.trim(),model,parameters:p,
        reference_file_ids:ids,reuse_last_reference:$("videoReuseLastReference").checked,
        github_sync_enabled:$("videoGithubSync").checked,
        github_repository:$("videoGithubRepository").value.trim()
      })});
      state.activeId=task.id;renderTask(task);await refreshTasks();
      busy(true,"GPT-6 正在制定开发计划…");
      state.project=await api("/api/user/video/projects/"+encodeURIComponent(task.id)+"/plan",{method:"POST"});
      renderProject(state.project);toast("开发计划已保存。请逐阶段点击「继续下一阶段」");
    }catch(err){
      try{await refreshTasks();if(state.activeId)await loadProject(state.activeId);}catch{}
      error(err.message || "视频工程创建失败");
    }finally{busy(false);}
  }
  async function loadProject(id){
    try{state.project=await api("/api/user/video/projects/"+encodeURIComponent(id));renderProject(state.project);}
    catch(err){if(err.status!==404)throw err;state.project=null;renderProject(null);}
  }
  function renderProject(project){
    $("videoProjectPlan").hidden=!project;if(!project)return;
    const plan=project.plan || {};
    $("videoProjectTitle").textContent=plan.title || "视频开发计划";
    $("videoProjectSummary").textContent=plan.creative_brief || "GPT-6 已创建项目计划。";
    $("videoProjectStageCount").textContent=(project.completed_stages || 0)+" / "+(project.total_stages || 0)+" 阶段完成";
    const list=$("videoProjectStageList");list.replaceChildren();
    (project.stages || []).forEach(stage=>{
      const item=document.createElement("li");item.className="video-project-stage "+stage.status;
      const heading=document.createElement("strong");heading.textContent=stage.stage_id+" · "+stage.title;
      const detail=document.createElement("span");detail.textContent=stage.objective;
      const label=document.createElement("small");label.textContent=({pending:"等待执行",running:"正在执行",completed:"已完成",failed:"失败，可重试"}[stage.status] || stage.status);
      item.append(heading,detail,label);list.appendChild(item);
    });
    const done=project.total_stages>0 && project.completed_stages===project.total_stages;
    const audited=project.status==="audited" || Boolean(project.audit);
    $("videoNextStageButton").hidden=done || audited;
    $("videoNextStageButton").disabled=state.busy || project.status==="planning";
    $("videoNextStageButton").textContent=(project.stages || []).some(x=>x.status==="failed")?"重试当前阶段":"继续下一阶段";
    $("videoAuditButton").hidden=!done || audited;$("videoAuditButton").disabled=state.busy;
    const reviewApproved=Boolean(project.review && project.review.approved===true);
    $("videoProjectNote").textContent=reviewApproved?"GPT-6 视觉审查已通过，最终 MP4 可以交付。":state.reviewing?"渲染完成，GPT-6 正在检查每个镜头的画面…":audited?"最终场景已集成，等待渲染与视觉审查。":done?"所有开发阶段已完成，请单独执行最终审查 / 修复。":"每次操作只会发起一条独立 GPT-6 请求；进度会自动保存。";
    $("videoReviewRenderButton").hidden=!project.audit || reviewApproved || !state.activeTask || state.activeTask.status!=="completed";
    $("videoReviewRenderButton").disabled=state.busy || state.reviewing || project.status==="reviewing";
    const sync=project.github_sync || null;
    const syncEnabled=project.github_sync_enabled===true;
    $("videoSyncGitHubButton").hidden=!syncEnabled || (sync && sync.status==="synced");
    $("videoSyncGitHubButton").disabled=state.busy;
    $("videoSyncGitHubButton").textContent=sync && sync.status==="syncing"?"继续同步 GitHub 工程":"重试 GitHub 同步";
    $("videoGithubProjectStatus").textContent=!syncEnabled?"此项目未启用 GitHub 同步。":!sync?"GitHub 同步尚未执行。":sync.status==="syncing"?"GitHub 工程同步中："+(sync.completed_files || 0)+"/"+(sync.total_files || 0)+" 个文件已回读验证。":sync.status==="synced"?"GitHub 已同步："+(sync.repository || project.github_repository || "")+(sync.last_commit_sha?" · "+sync.last_commit_sha.slice(0,12):""):(sync.status==="uncertain"?"GitHub 写入结果暂不确定，请检查仓库后继续同步。":"GitHub 同步未完成："+(sync.error || "请检查授权和仓库权限。"));
  }
  async function runNextStage(){
    if(state.busy || !state.activeId)return;
    busy(true,"GPT-6 正在开发当前阶段…");error("");
    try{
      state.project=await api("/api/user/video/projects/"+encodeURIComponent(state.activeId)+"/stages/next",{method:"POST"});
      renderProject(state.project);toast("当前阶段已完成，开发结果已保存");await refreshTasks();
    }catch(err){error(err.message || "当前开发阶段失败");try{await loadProject(state.activeId);}catch{}}
    finally{busy(false);if(state.project)renderProject(state.project);}
  }
  async function runFinalAudit(){
    if(state.busy || !state.activeId)return;
    busy(true,"GPT-6 正在进行最终审查与修复…");error("");
    try{
      const result=await api("/api/user/video/projects/"+encodeURIComponent(state.activeId)+"/audit",{method:"POST"});
      state.project=result.project;renderProject(state.project);renderTask(result.task);toast("最终审查通过，开始逐帧渲染与 MP4 编译");startPolling();
    }catch(err){error(err.message || "最终审查失败");try{await loadProject(state.activeId);}catch{}}
    finally{busy(false);if(state.project)renderProject(state.project);}
  }
  async function runGitHubSync(){
    if(state.busy || !state.activeId)return;
    busy(true,"正在同步 GitHub 工程…");error("");
    try{
      state.project=await api("/api/user/video/projects/"+encodeURIComponent(state.activeId)+"/github-sync",{method:"POST"});
      renderProject(state.project);
      const sync=state.project.github_sync || {};
      if(sync.status==="synced")toast("GitHub 工程同步完成");
      else error(sync.error || "GitHub 同步未完成");
    }catch(err){error(err.message || "GitHub 同步失败");}
    finally{busy(false);if(state.project)renderProject(state.project);}
  }
  function taskStatus(task){
    return task.delivery_status==="review_pending"?"等待画面审查":(statuses[task.status] || task.status);
  }
  function renderTask(task){
    state.activeTask=task || null;
    if(!task){
      $("videoOutputTitle").textContent="视频预览";$("videoOutputSubtitle").textContent="生成完成后会在这里播放和下载。";
      $("videoTaskStatus").textContent="等待创作";$("videoTaskStatus").className="video-status-pill idle";
      $("videoProgressBlock").hidden=true;$("videoResultActions").hidden=true;$("videoSceneDetails").hidden=true;
      $("videoPreview").hidden=true;$("videoPreview").removeAttribute("src");$("videoPreviewEmpty").hidden=false;clearShotPreviews();return;
    }
    $("videoOutputTitle").textContent=String((task.scene_spec && task.scene_spec.title) || task.prompt || "视频项目").slice(0,120);
    $("videoOutputSubtitle").textContent=task.stage || statuses[task.status] || "视频任务";
    $("videoTaskStatus").textContent=taskStatus(task);
    const active=["planning","queued","rendering","encoding","validating"].includes(task.status);
    const failed=["failed","cancelled","stalled"].includes(task.status);
    $("videoTaskStatus").className="video-status-pill "+(task.status==="completed" && task.download_url?"success":(failed?"failed":(active || task.delivery_status==="review_pending"?"running":"idle")));
    $("videoProgressBlock").hidden=!(active || failed);
    $("videoProgressStage").textContent=task.stage || statuses[task.status] || "";
    const progress=Math.max(0,Math.min(100,Number(task.progress || 0)));
    $("videoProgressPercent").textContent=progress+"%";$("videoProgressBar").style.width=progress+"%";
    const order=["planning","scene","rendering","encoding","validating"];
    const stage=task.status==="planning"?"planning":task.status==="queued"?"scene":task.status==="rendering"?"rendering":task.status==="encoding"?"encoding":task.status==="validating"?"validating":"";
    const activeIndex=order.indexOf(stage);
    document.querySelectorAll("#videoProgressSteps li").forEach(item=>{const index=order.indexOf(item.dataset.stage);item.classList.toggle("active",index===activeIndex && task.status!=="completed");item.classList.toggle("done",task.status==="completed" || (activeIndex>=0 && index<activeIndex));});
    $("videoCancelButton").hidden=!active;
    $("videoRetryRenderButton").hidden=!(["failed","stalled"].includes(task.status) && task.scene_spec && !task.cancel_requested && task.stage!=="最终画面检查未通过");
    $("videoRetryRenderButton").disabled=state.busy;
    $("videoResultActions").hidden=task.status!=="completed" || !task.download_url;
    $("videoSceneDetails").hidden=!task.scene_spec;
    if(task.scene_spec)$("videoSceneSpec").textContent=JSON.stringify(task.scene_spec,null,2);
    if(task.status==="completed" && task.download_url){
      $("videoDownloadButton").href=task.download_url;
      const previewKey=task.id+":"+(task.output_sha256 || "");
      if($("videoPreview").dataset.taskId!==previewKey){$("videoPreview").src=task.download_url;$("videoPreview").dataset.taskId=previewKey;}
      $("videoPreview").hidden=false;$("videoPreviewEmpty").hidden=true;
    }else{
      $("videoPreview").hidden=true;$("videoPreview").removeAttribute("src");delete $("videoPreview").dataset.taskId;$("videoPreviewEmpty").hidden=false;
      $("videoPreviewEmpty").querySelector("strong").textContent=task.delivery_status==="review_pending"?"MP4 已渲染，等待 GPT 画面审查":task.status==="queued"?"场景方案已保存，等待渲染器":(task.status==="failed"?"视频生成失败":(task.status==="cancelled"?"任务已取消":"正在制作你的视频"));
      $("videoPreviewEmpty").querySelector("span").textContent=task.error || task.stage || "任务会保存在账户中";
    }
    if(task.status==="completed")void loadShotPreviews(task);
    else clearShotPreviews();
  }
  function clearShotPreviews(){
    state.shotPreviewKey="";
    const section=$("videoShotPreviewSection");
    if(section)section.hidden=true;
    const list=$("videoShotPreviewList");
    if(list)list.replaceChildren();
    const rendererInfo=$("videoRendererInfo");
    if(rendererInfo)rendererInfo.textContent="";
  }
  async function loadShotPreviews(task){
    const key=task.id+":"+(task.output_sha256 || "");
    if(state.shotPreviewKey===key)return;
    state.shotPreviewKey=key;
    const section=$("videoShotPreviewSection");
    const list=$("videoShotPreviewList");
    section.hidden=true;list.replaceChildren();
    try{
      const result=await api("/api/user/video/tasks/"+encodeURIComponent(task.id)+"/shots");
      if(state.activeId!==task.id || !state.activeTask || state.activeTask.output_sha256!==task.output_sha256)return;
      const shots=Array.isArray(result.data)?result.data:[];
      const renderer=result.renderer && typeof result.renderer==="object"?result.renderer:{};
      const rendererInfo=$("videoRendererInfo");
      if(rendererInfo){
        if(renderer.device==="gpu"){
          rendererInfo.textContent="GPU 渲染 · "+[renderer.vendor,renderer.renderer].filter(Boolean).join(" · ");
        }else if(renderer.device==="cpu"){
          rendererInfo.textContent="CPU 软件渲染 · "+[renderer.vendor,renderer.renderer].filter(Boolean).join(" · ");
        }else rendererInfo.textContent="渲染设备信息不可用";
      }
      if(!shots.length){state.shotPreviewKey="";return;}
      shots.forEach(shot=>{
        const card=document.createElement("article");card.className="video-shot-preview-card";
        const image=document.createElement("img");image.loading="lazy";image.alt=String(shot.shot_id || "分镜画面");
        image.src=shot.preview_url+"?v="+encodeURIComponent(result.output_sha256 || "");
        const details=document.createElement("div");details.className="video-shot-preview-details";
        const title=document.createElement("strong");title.textContent=String(shot.shot_id || "分镜");
        const meta=document.createElement("span");meta.textContent="第 "+shot.start_frame+"–"+shot.end_frame+" 帧 · "+shot.frame_count+" 帧";
        details.append(title,meta);card.append(image,details);list.appendChild(card);
      });
      section.hidden=false;
    }catch{
      if(state.activeId===task.id){state.shotPreviewKey="";section.hidden=true;}
    }
  }
  async function loadTask(id){
    try{
      const task=await api("/api/user/video/tasks/"+encodeURIComponent(id));
      state.activeId=id;renderTaskList();renderTask(task);await loadProject(id);
      if(["queued","rendering","encoding","validating"].includes(task.status))startPolling();
      else if(task.status==="completed"){
        if(task.delivery_status==="review_pending")startPolling();
        else stopPolling();
        await maybeReviewRenderedTask(task);
      }else stopPolling();
    }catch(err){error(err.message || "无法读取视频任务");}
  }
  async function retryRender(){
    if(!state.activeId || state.busy)return;
    const id=state.activeId;
    busy(true,"正在恢复分镜…");error("");
    try{
      const task=await api("/api/user/video/tasks/"+encodeURIComponent(id)+"/retry-render",{method:"POST"});
      if(state.activeId!==id)return;
      state.reviewAttemptedForTask="";renderTask(task);await loadProject(id);
      if(state.activeId!==id)return;
      startPolling();await refreshTasks();toast("已恢复渲染，优先复用通过校验的分镜");
    }catch(err){error(err.message || "恢复分镜失败");}
    finally{busy(false);if(state.activeTask)renderTask(state.activeTask);}
  }
  async function cancelTask(){
    if(!state.activeId)return;
    try{const task=await api("/api/user/video/tasks/"+encodeURIComponent(state.activeId)+"/cancel",{method:"POST"});renderTask(task);await refreshTasks();toast("已提交取消请求");}
    catch(err){error(err.message || "取消任务失败");}
  }
  async function maybeReviewRenderedTask(task,force){
    if(!task || task.status!=="completed" || !state.project || !state.project.audit)return;
    if(state.project.status==="reviewing")return;
    if(state.project.review && state.project.review.approved===true && task.delivery_status!=="review_pending")return;
    if(state.reviewing)return;
    if(!force && state.reviewAttemptedForTask===task.id)return;
    state.reviewAttemptedForTask=task.id;state.reviewing=true;
    if(state.project)renderProject(state.project);
    try{
      const result=await api("/api/user/video/projects/"+encodeURIComponent(task.id)+"/render-review",{method:"POST"});
      if(state.activeId!==task.id)return;
      state.project=result.project;renderTask(result.task);renderProject(state.project);
      if(result.review_status==="repair_queued"){
        // The repaired render is the same task ID; allow its new completed
        // output to pass through visual review again after re-rendering.
        state.reviewAttemptedForTask="";
        toast("GPT-6 已修复画面问题，正在重新渲染");
        startPolling();
      }else if(result.review_status==="approved"){
        toast("GPT-6 画面检查通过，视频已完成");
        await refreshTasks();
      }else if(result.review_status==="failed"){
        error("画面质量未通过自动检查，请查看审查记录。");
        await refreshTasks();
      }
    }catch(err){
      error(err.message || "GPT 画面检查失败，可点击「重新检查画面」重试");
    }finally{
      state.reviewing=false;
      if(state.project)renderProject(state.project);
    }
  }
  function startPolling(){
    stopPolling();state.poll=window.setInterval(async()=>{
      if(!state.activeId || document.hidden || state.pollInFlight)return;
      const taskId=state.activeId;
      state.pollInFlight=true;
      try{
        const task=await api("/api/user/video/tasks/"+encodeURIComponent(taskId));
        if(state.activeId!==taskId)return;
        renderTask(task);
        if(task.status==="completed" && task.delivery_status==="review_pending"){
          // Rendering is complete, but delivery is not. Keep polling while the
          // server-side reviewer owns the lease or performs a visual repair.
          await loadProject(taskId);
          if(state.activeId!==taskId)return;
          await maybeReviewRenderedTask(task);
        }else if(task.status==="completed"){
          stopPolling();await loadProject(taskId);
          if(state.activeId!==taskId)return;
          await refreshTasks();
        }else if(["failed","cancelled","stalled"].includes(task.status)){
          stopPolling();await refreshTasks();
        }
      }catch{}
      finally{state.pollInFlight=false;}
    },2200);
  }
  function stopPolling(){if(state.poll!==null)window.clearInterval(state.poll);state.poll=null;}
  function newProject(){
    $("videoPrompt").value="";$("videoNegativePrompt").value="";$("videoPromptCount").textContent="0 / 8000";
    state.pending.forEach(item=>{if(item.objectUrl)URL.revokeObjectURL(item.objectUrl);});state.pending=[];state.activeId="";
    $("videoReuseLastReference").checked=false;state.project=null;state.activeTask=null;state.reviewAttemptedForTask="";renderProject(null);renderReferences();renderTask(null);renderTaskList();error("");$("videoPrompt").focus();
  }
  async function initialize(){
    try{applyTheme(localStorage.getItem("chat2api.webchat.theme") || "light",false);}catch{applyTheme("light",false);}
    bind();
    try{await loadAccount();await loadSession();await loadModels();await loadGithubStatus();await loadReferences();await loadTasks();}
    catch(err){if(err.status===401 || err.status===403){window.location.assign("/chat");return;}$("videoConnectionState").textContent="连接失败";$("videoConnectionState").classList.add("error");error(err.message || "生成视频模块初始化失败");}
  }
  document.addEventListener("visibilitychange",()=>{if(!document.hidden && state.activeId)loadTask(state.activeId);});
  window.addEventListener("pagehide",stopPolling);
  initialize();
})();
