(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const base = "/api/user/chat/dot";
  const state = { owner:"", conversations:[], selected:"", tasks:[], settings:{}, profile:{name:"小D",instructions:""}, models:[], panel:"activity", busy:false, timer:null, files:[], fileConfigByTask:{}, filesDirty:true, filesLoading:false, filesError:"" };
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]));
  const when = (v) => v ? new Date(Number(v)*1000).toLocaleString("zh-CN",{hour12:false}) : "";
  const statuses = {queued:"排队中",pending_approval:"等待审批",scheduled:"等待执行",paused:"已暂停",manual:"等待人工接管",running:"执行中",completed:"已完成",failed:"执行失败",interrupted:"已中断",cancelled:"已取消"};
  async function api(path, method="GET", body) {
    const headers={"Accept":"application/json"};
    if(method!=="GET") headers["X-Chat2API-User-ID"]=state.owner;
    if(body!==undefined) headers["Content-Type"]="application/json";
    const response=await fetch(path,{method,headers,credentials:"same-origin",cache:"no-store",...(body===undefined?{}:{body:JSON.stringify(body)})});
    let payload={}; try{payload=await response.json();}catch{}
    if(response.status===401){location.href="/chat";throw new Error("登录状态已失效，请重新登录。");}
    if(!response.ok) throw new Error(payload.detail||payload.error?.message||("请求失败："+response.status));
    return payload;
  }
  function setStatus(text){$("dotStatus").textContent=text;}
  function selectedConversation(){return state.conversations.find(x=>x.id===state.selected)||null;}
  function renderConversationList(){
    const list=$("dotConversationList"); list.replaceChildren();
    if(!state.conversations.length){const empty=document.createElement("div");empty.className="dot-conversation-empty";empty.textContent="还没有对话";list.append(empty);return;}
    for(const item of state.conversations){
      const row=document.createElement("div");row.className="dot-conversation-row";
      const button=document.createElement("button");button.type="button";button.className="dot-conversation-item"+(item.id===state.selected?" is-active":"");
      button.textContent=item.title||item.last_goal||"新对话";button.title=item.title||item.last_goal||"新对话";
      button.addEventListener("click",()=>selectConversation(item.id));
      const rename=document.createElement("button");rename.type="button";rename.className="dot-conversation-more";
      rename.textContent="⋯";rename.title="重命名对话";rename.setAttribute("aria-label","重命名对话："+(item.title||"新对话"));
      rename.addEventListener("click",()=>renameConversation(item).catch(showError));
      row.append(button,rename);list.append(row);
    }
  }
  function markdown(value){
    const blocks=[];
    let source=String(value??"").replace(/\x60{3}([a-z0-9_-]*)\s*\n([\s\S]*?)\x60{3}/gi,(_match,language,code)=>{
      const index=blocks.push('<pre class="dot-code"><code>'+esc(code)+'</code></pre>')-1;
      return "\u0000"+index+"\u0000";
    });
    let html=esc(source)
      .replace(/\x60([^\x60\n]+)\x60/g,"<code>$1</code>")
      .replace(/\*\*(.+?)\*\*/g,"<strong>$1</strong>")
      .replace(/\n/g,"<br>");
    html=html.replace(/\u0000(\d+)\u0000/g,(_match,index)=>blocks[Number(index)]||"");
    return html;
  }
  function statusLabel(task){return statuses[task.status]||task.status||"未知状态";}
  function taskStatusText(task){
    if(task.status==="running")return "小D正在执行任务 · "+(task.phase==="tool"?"调用工具":"分析与规划");
    if(task.status==="pending_approval")return "等待管理员审批后继续执行";
    if(task.status==="queued")return "已保存到服务端任务队列";
    if(task.status==="paused")return "任务已暂停，可以继续执行";
    if(task.status==="scheduled")return "任务已安排，等待调度";
    if(task.status==="manual")return "等待人工接管";
    return statusLabel(task);
  }
  function renderMessages(){
    const root=$("dotMessages");
    const keepBottom=root.scrollHeight-root.scrollTop-root.clientHeight<80;
    root.replaceChildren();
    $("dotWelcome").classList.toggle("hidden",state.tasks.length>0);
    if(!state.tasks.length){root.append($("dotWelcome"));return;}
    for(const task of state.tasks){
      const user=document.createElement("article");user.className="dot-message user";
      const userContent=document.createElement("div");userContent.className="dot-message-content";userContent.textContent=task.goal||"";
      user.append(userContent);root.append(user);
      const assistant=document.createElement("article");assistant.className="dot-message assistant";
      const avatar=document.createElement("div");avatar.className="dot-message-avatar";avatar.textContent="✳";
      const content=document.createElement("div");content.className="dot-message-content";
      const text=document.createElement("div");
      if(task.status==="completed")text.innerHTML=markdown(task.result||"任务已完成。");
      else if(task.status==="failed")text.textContent=task.error||"任务执行失败。";
      else if(task.status==="interrupted")text.textContent=task.error||"任务中断，可以重新安排。";
      else if(task.status==="cancelled")text.textContent="任务已取消。";
      else text.textContent=taskStatusText(task);
      content.append(text);
      const meta=document.createElement("div");meta.className="dot-message-meta";
      const pill=document.createElement("span");pill.className="dot-message-status";
      if(["queued","running","pending_approval","scheduled","manual"].includes(task.status)){const pulse=document.createElement("i");pulse.className="dot-pulse";pill.append(pulse);}
      pill.append(document.createTextNode(statusLabel(task)));meta.append(pill);
      if(task.updated) {const time=document.createElement("span");time.textContent=when(task.updated);meta.append(time);}
      content.append(meta);
      if(["running","queued","paused","scheduled","pending_approval","manual"].includes(task.status)){
        const actions=document.createElement("div");actions.className="dot-task-actions";
        if(task.status==="paused")actions.append(actionButton("继续",()=>controlTask(task.id,"resume")));
        if(task.status==="scheduled"||(task.status==="running"&&(task.provider||task.multi_agent)&&task.phase!=="device_wait"))actions.append(actionButton("暂停",()=>controlTask(task.id,"pause")));
        if(task.status!=="pending_approval")actions.append(actionButton("停止",()=>controlTask(task.id,"stop")));
        content.append(actions);
      }
      assistant.append(avatar,content);root.append(assistant);
    }
    if(keepBottom)root.scrollTop=root.scrollHeight;
  }
  function actionButton(label,fn){const b=document.createElement("button");b.type="button";b.textContent=label;b.addEventListener("click",()=>fn().catch(showError));return b;}
  async function browserControl(task, action, args={}) {
    if(task.provider==="desktop_session"&&["click","type_text","scroll","press_key"].includes(action)){
      const frameUrl=base+"/tasks/"+encodeURIComponent(task.id)+"/frame?v="+encodeURIComponent(task.updated);
      const response=await fetch(frameUrl,{credentials:"same-origin",cache:"no-store"});
      if(!response.ok)throw new Error("无法获取当前桌面画面，请刷新后重试");
      const digest=await crypto.subtle.digest("SHA-256",await response.arrayBuffer());
      args={...args,frame_sha256:Array.from(new Uint8Array(digest),value=>value.toString(16).padStart(2,"0")).join("")};
    }
    const result=await api(base+"/tasks/"+encodeURIComponent(task.id)+"/browser/control","POST",
      {action,arguments:args,expected_updated:task.updated});
    if(task.provider==="desktop_session"&&["save_workspace","save_close","restore_workspace","start","clear_workspace"].includes(action)){
      state.filesDirty=true;
    }
    await refreshCurrent();
    return result;
  }
  function browserActionButton(task,label,action,argsFactory){
    return actionButton(label,async()=>{
      const args=argsFactory?await argsFactory():{};
      if(args===null)return;
      await browserControl(task,action,args);
    });
  }
  function renderBrowserControls(card,task){
    if(!["browser_session","desktop_session"].includes(task.provider))return;
    const desktop=task.provider==="desktop_session";
    const manual=task.status==="paused"&&!task.stop_requested&&(!desktop||!!task.has_frame);
    if(task.status==="manual"){
      const hint=document.createElement("small");
      hint.textContent="正在执行当前人工操作，请等待完成后再继续接管。";
      card.append(hint);
    }
    if(task.has_frame){
      const frame=document.createElement("img");
      frame.className="dot-browser-frame";
      frame.src=base+"/tasks/"+encodeURIComponent(task.id)+"/frame?v="+encodeURIComponent(task.updated)+"&r="+Date.now();
      frame.alt=desktop?"独立云桌面画面":"隔离浏览器画面";
      frame.loading="lazy";
      if(manual){
        frame.title="点击画面可发送一次点击操作";
        frame.addEventListener("click",event=>{
          if(!frame.complete||!frame.naturalWidth)return;
          const rect=frame.getBoundingClientRect();
          const x=Math.max(0,Math.min(799,Math.floor((event.clientX-rect.left)*800/rect.width)));
          const y=Math.max(0,Math.min(449,Math.floor((event.clientY-rect.top)*450/rect.height)));
          browserControl(task,"click",{x,y}).catch(showError);
        });
      }
      card.append(frame);
      if(manual){const hint=document.createElement("small");hint.textContent="任务已暂停/等待接管；点击画面可操作。";card.append(hint);}
    }else{
      const note=document.createElement("p");
      const waiting=["queued","pending_approval","scheduled","running","paused","manual","interrupted"].includes(task.status);
      note.textContent=waiting
        ?"隔离"+(desktop?"云桌面":"浏览器")+"尚未提供画面；启动后会显示在这里。"
        :"当前任务没有可用的实时画面。";
      card.append(note);
    }
    if(!manual){
      if(!desktop&&task.status==="interrupted"&&task.has_frame){
        card.append(browserActionButton(task,"恢复浏览器检查点","restore",async()=>{
          return confirm("重新打开任务最近一次加密保存的安全 HTTPS 页面，不重放此前点击、输入或登录提交。继续？")?{}:null;
        }));
      }
      if(desktop&&["paused","interrupted"].includes(task.status)&&!task.stop_requested){
        card.append(browserActionButton(task,"启动 / 恢复桌面","start",()=>({})));
      }
      return;
    }
    const controls=document.createElement("div");controls.className="dot-browser-controls";
    if(!desktop){
      controls.append(browserActionButton(task,"打开网页","navigate",async()=>{
        const url=prompt("输入管理员策略允许的 HTTPS 地址");
        return url?{url}:null;
      }));
      controls.append(browserActionButton(task,"输入文字","type_text",async()=>{
        const text=prompt("输入到当前焦点");
        return text?{text}:null;
      }));
      controls.append(browserActionButton(task,"按键","press_key",async()=>{
        const key=prompt("输入按键，例如 Tab、Enter、Escape","Tab");
        return key?{key}:null;
      }));
      controls.append(actionButton("允许一次登录提交",async()=>{
        if(!confirm("仅允许当前页面域名的一次 POST 请求，60 秒内有效。仅在信任的网站用于登录。"))return;
        await api(base+"/tasks/"+encodeURIComponent(task.id)+"/browser/login-grant","POST",
          {expected_updated:task.updated,confirm:true});
        await refreshCurrent();
      }));
    }else{
      controls.append(browserActionButton(task,"输入文字","type_text",async()=>{
        const text=prompt("输入到当前焦点");return text?{text}:null;
      }));
      controls.append(browserActionButton(task,"按键","press_key",async()=>{
        const key=prompt("输入按键，例如 Tab、Enter、Escape","Tab");return key?{key}:null;
      }));
      controls.append(browserActionButton(task,"向上滚动","scroll",()=>({dy:-400})));
      controls.append(browserActionButton(task,"向下滚动","scroll",()=>({dy:400})));
      if(["paused","interrupted"].includes(task.status)){
        controls.append(browserActionButton(task,"启动 / 恢复桌面","start",()=>({})));
      }
      if(task.status==="paused"){
        if(state.fileConfigByTask[task.id]===true){
          controls.append(browserActionButton(task,"保存工作区","save_workspace",async()=>{
            return confirm("将当前桌面工作区文件和受控应用配置加密保存到此任务，是否继续？")?{}:null;
          }));
          controls.append(browserActionButton(task,"保存并关闭桌面","save_close",async()=>{
            return confirm("先加密保存当前工作区文件和受控应用配置，再关闭桌面？")?{}:null;
          }));
        }
        controls.append(browserActionButton(task,"打开文本编辑器","open_app",()=>({app:"editor"})));
        controls.append(browserActionButton(task,"打开文件管理器","open_app",()=>({app:"files"})));
        controls.append(browserActionButton(task,"关闭桌面","close",async()=>{
          return confirm("未保存的临时文件可能丢失，确认关闭？")?{}:null;
        }));
      }
    }
    controls.append(browserActionButton(task,"刷新画面","observe",()=>({})));
    card.append(controls);

  }
  function renderActivity(){
    const root=$("dotPanelContent");root.replaceChildren();
    const active=state.tasks.filter(t=>["queued","pending_approval","scheduled","paused","running","manual"].includes(t.status));
    if(state.panel==="files"){
      const desktopTasks=state.tasks.filter(t=>t.provider==="desktop_session");
      if(state.filesLoading){
        const note=document.createElement("div");note.className="dot-panel-note";note.textContent="正在读取已加密保存的工作区文件…";root.append(note);return;
      }
      if(!desktopTasks.length){
        const note=document.createElement("div");note.className="dot-panel-note";note.textContent="当前对话还没有启动独立云桌面任务。";root.append(note);return;
      }
      if(state.filesError){
        const note=document.createElement("div");note.className="dot-panel-note";note.textContent="文件列表暂时不可用："+state.filesError;root.append(note);return;
      }
      if(!desktopTasks.some(task=>state.fileConfigByTask[task.id]===true)){
        const note=document.createElement("div");note.className="dot-panel-note";
        note.textContent="服务端尚未为这些桌面任务启用加密工作区持久化。请检查 Dot Runner 的持久化目录和密钥配置。";
        root.append(note);return;
      }
      if(!state.files.length){
        const note=document.createElement("div");note.className="dot-panel-note";
        note.textContent="还没有已保存的工作区文件。请在活动面板暂停桌面任务后选择“保存工作区”。";
        root.append(note);return;
      }
      for(const file of state.files){
        const card=document.createElement("section");card.className="dot-activity-item";
        const title=document.createElement("strong");title.textContent=file.path;card.append(title);
        const meta=document.createElement("small");
        meta.textContent=(file.type==="file"?"文件":file.type==="directory"?"文件夹":"符号链接")+" · "+(file.size||0).toLocaleString("zh-CN")+" 字节 · "+(file.task_goal||"桌面任务");
        card.append(meta);
        if(file.type==="file"){
          const link=document.createElement("a");link.className="dot-panel-link";
          link.href=base+"/tasks/"+encodeURIComponent(file.task_id)+"/files/download?path="+encodeURIComponent(file.path);
          link.textContent="下载文件";link.setAttribute("download",file.path.split("/").pop());card.append(link);
        }else if(file.type==="symlink"){
          const target=document.createElement("small");target.textContent="指向 "+(file.target||"");card.append(target);
        }
        root.append(card);
      }
      return;
    }
    if(state.panel==="customize"){
      const note=document.createElement("div");note.className="dot-panel-note";
      note.textContent="小D的身份、默认模型、工具权限、长期记忆、主动监测和本地设备统一在服务端账户设置中管理。";
      root.append(note);
      const link=document.createElement("a");link.className="dot-panel-link";link.href="/settings#dot";link.textContent="打开 DOT 配置 →";root.append(link);return;
    }
    if(!state.tasks.length){const empty=document.createElement("div");empty.className="dot-panel-empty";empty.textContent="任务启动后，这里会显示执行阶段、工具步骤和状态变化。";root.append(empty);return;}
    const summary=document.createElement("div");summary.className="dot-panel-note";
    summary.textContent=active.length?active.length+" 个任务仍在执行或等待中。任务进度保存在服务端，离开页面不会取消。":"当前对话中的任务均已进入终态。";
    root.append(summary);
    for(const task of [...state.tasks].reverse()){
      const card=document.createElement("section");card.className="dot-activity-item";
      const title=document.createElement("strong");title.textContent=statusLabel(task)+" · "+(task.phase==="tool"?"工具执行":"任务处理");card.append(title);
      const goal=document.createElement("p");goal.textContent=task.goal||"";card.append(goal);
      if(task.error){const error=document.createElement("p");error.textContent=task.error;card.append(error);}
      renderBrowserControls(card,task);
      const steps=Array.isArray(task.tool_steps)?task.tool_steps:[];
      for(const step of steps.slice(-6)){const line=document.createElement("div");line.className="dot-activity-step";line.textContent=(step.name||step.provider||"步骤")+" · "+(step.status||"已记录");card.append(line);}
      const time=document.createElement("small");time.textContent=when(task.updated);card.append(time);
      root.append(card);
    }
  }
  function render(){
    renderConversationList();renderMessages();renderActivity();
    const active=state.tasks.filter(t=>["queued","pending_approval","scheduled","paused","running","manual"].includes(t.status)).length;
    setStatus(active?active+" 个任务正在执行或等待中":"随时可以开始新任务");
    $("dotName").textContent=state.profile.name||"小D";
  }
  async function renameConversation(item){
    const title=prompt("重命名对话",item.title||"");
    if(title===null||!title.trim()||title.trim()===(item.title||""))return;
    await api(base+"/conversations/"+encodeURIComponent(item.id),"PATCH",{title:title.trim()});
    await loadConversations();
  }
  async function loadConversations(){
    const payload=await api(base+"/conversations");
    const previous=state.selected;
    state.conversations=payload.data||[];
    if(state.selected&&!state.conversations.some(x=>x.id===state.selected))state.selected="";
    if(!state.selected&&state.conversations.length)state.selected=state.conversations[0].id;
    if(previous!==state.selected)state.filesDirty=true;
    renderConversationList();
  }
  async function loadTasks(){
    if(!state.selected){state.tasks=[];state.files=[];state.fileConfigByTask={};state.filesDirty=false;render();return;}
    const payload=await api(base+"/conversations/"+encodeURIComponent(state.selected));
    const nextTasks=payload.data||[];
    const previousDesktop=state.tasks.filter(t=>t.provider==="desktop_session").map(t=>t.id).sort().join(",");
    const nextDesktop=nextTasks.filter(t=>t.provider==="desktop_session").map(t=>t.id).sort().join(",");
    if(previousDesktop!==nextDesktop)state.filesDirty=true;
    state.tasks=nextTasks;render();
    if(state.filesDirty)await loadWorkspaceFiles();
  }
  async function loadWorkspaceFiles(){
    if(state.filesLoading)return;
    const desktopTasks=state.tasks.filter(t=>t.provider==="desktop_session").slice(0,8);
    state.filesLoading=true;state.filesError="";renderActivity();
    try{
      const results=[];
      // The runner decrypts each bounded checkpoint in memory. Read tasks
      // sequentially so opening Files cannot fan out up to eight large blobs.
      for(const task of desktopTasks){
        try{
          const payload=await api(base+"/tasks/"+encodeURIComponent(task.id)+"/files");
          results.push({task,configured:payload.configured===true,files:Array.isArray(payload.data)?payload.data:[]});
        }catch(error){results.push({task,error});}
      }
      state.files=[];state.fileConfigByTask={};
      const errors=[];
      for(const result of results){
        if(result.error){errors.push(result.error.message);continue;}
        state.fileConfigByTask[result.task.id]=result.configured;
        for(const file of result.files)state.files.push({...file,task_id:result.task.id,task_goal:result.task.goal||""});
      }
      state.filesError=errors.length?errors[0]:"";
      state.filesFetchedAt=Date.now();
      state.filesDirty=false;
    }finally{
      state.filesLoading=false;renderActivity();
    }
  }
  async function selectConversation(id){
    state.selected=id;state.filesDirty=true;state.files=[];state.fileConfigByTask={};
    renderConversationList();await loadTasks();
    $("dotMessages").scrollTop=$("dotMessages").scrollHeight;
  }
  async function createConversation(){
    const payload=await api(base+"/conversations","POST",{title:"新对话"});
    const conversation=payload.data;
    await loadConversations();state.selected=conversation.id;state.tasks=[];state.files=[];state.fileConfigByTask={};state.filesDirty=false;render();
    $("dotPrompt").focus();
  }
  async function refresh(){
    if(state.busy)return;state.busy=true;
    try{
      const [snapshot,settings,models]=await Promise.all([
        api(base),api(base+"/settings"),api("/api/user/chat/models")
      ]);
      state.owner=snapshot.user_id;state.settings=settings;state.profile=snapshot.profile||{name:"小D"};
      state.models=models.data||[];
      $("dotUserName").textContent=snapshot.user?.display_name||snapshot.user?.email||"当前账户";
      $("dotUserAvatar").textContent=(snapshot.user?.display_name||snapshot.user?.email||"U").slice(0,1).toUpperCase();
      await loadConversations();
      if(state.selected)await loadTasks();else render();
    }finally{state.busy=false;}
  }
  async function refreshCurrent(){
    if(state.busy||document.hidden)return;
    state.busy=true;
    try{
      if(state.panel==="files"&&Date.now()-(state.filesFetchedAt||0)>15000)state.filesDirty=true;
      await loadConversations();if(state.selected)await loadTasks();
    }catch(error){setStatus("连接暂时中断 · "+error.message);}
    finally{state.busy=false;}
  }
  async function controlTask(taskId,action){
    await api(base+"/tasks/"+encodeURIComponent(taskId)+"/control/"+action,"POST",{});
    await refreshCurrent();
  }
  async function pauseAll(){
    const snapshot=await api(base);
    const ids=(snapshot.tasks||[]).filter(t=>t.status==="scheduled"||(t.status==="running"&&(t.provider||t.multi_agent)&&t.phase!=="device_wait")).map(t=>t.id);
    for(const id of ids)await api(base+"/tasks/"+encodeURIComponent(id)+"/control/pause","POST",{});
    await refreshCurrent();
  }
  async function resumeAll(){
    const snapshot=await api(base);
    const ids=(snapshot.tasks||[]).filter(t=>t.status==="paused").map(t=>t.id);
    for(const id of ids)await api(base+"/tasks/"+encodeURIComponent(id)+"/control/resume","POST",{});
    await refreshCurrent();
  }
  async function openBrowser(){
    const conversation=selectedConversation();
    if(!conversation)await createConversation();
    if(!confirm("将为当前对话启动一个隔离浏览器任务。浏览器访问仍受服务端网络策略限制，登录和外部提交不会自动授权。继续？"))return;
    const model=state.settings.default_model||state.models[0]?.id;
    if(!model)throw new Error("请先在 DOT 配置中选择默认模型。");
    const body={goal:"启动一个隔离浏览器会话并确认画面可用。不要登录账号、提交表单或执行任何外部写入。浏览器准备好后立即暂停自动操作并等待用户人工接管，后续每一步都等待用户明确指令。",model,provider:"browser_session",conversation_id:state.selected,idempotency_key:crypto.randomUUID(),use_memory:false,multi_agent:false,dynamic_agents:false};
    await api(base+"/tasks","POST",body);await refreshCurrent();
  }
  async function sendMessage(event){
    event.preventDefault();const goal=$("dotPrompt").value.trim();if(!goal)return;
    if(!state.selected)await createConversation();
    const model=state.settings.default_model||state.models[0]?.id;
    if(!model){showError(new Error("当前账户没有可用的 Dot 文本模型，请先检查模型权限。"));return;}
    $("dotSend").disabled=true;
    const provider=state.settings.default_provider||"";
    const desktopVision=!!state.settings.desktop_vision&&provider==="desktop_session";
    if(desktopVision&&!confirm("此任务会将独立云桌面截图作为图片输入发送给模型，并允许模型在隔离桌面中操作。不要在该任务中输入不希望模型看到的秘密。是否授权本次任务？")){
      $("dotSend").disabled=false;
      return;
    }
    const body={goal,model,provider,use_memory:!!state.settings.use_memory,multi_agent:!!state.settings.multi_agent,dynamic_agents:!!state.settings.dynamic_agents,desktop_vision:desktopVision,conversation_id:state.selected,idempotency_key:crypto.randomUUID()};
    try{
      await api(base+"/tasks","POST",body);state.filesDirty=true;$("dotPrompt").value="";resizePrompt();await loadConversations();await loadTasks();
      $("dotMessages").scrollTop=$("dotMessages").scrollHeight;
    }catch(error){showError(error);}
    finally{$("dotSend").disabled=!$("dotPrompt").value.trim();}
  }
  function resizePrompt(){const box=$("dotPrompt");box.style.height="auto";box.style.height=Math.min(box.scrollHeight,190)+"px";}
  function showError(error){setStatus(error.message||"操作失败");alert(error.message||"操作失败");}
  function setPanel(name){
    state.panel=name;
    if(name==="files")state.filesDirty=true;
    document.querySelectorAll(".dot-panel-tabs [data-panel]").forEach(b=>b.setAttribute("aria-selected",String(b.dataset.panel===name)));
    renderActivity();
    if(name==="files"&&state.filesDirty)loadWorkspaceFiles().catch(showError);
  }
  $("dotNewConversation").addEventListener("click",()=>createConversation().catch(showError));
  $("dotComposerForm").addEventListener("submit",sendMessage);
  $("dotPrompt").addEventListener("input",()=>{$("dotSend").disabled=!$("dotPrompt").value.trim();resizePrompt();});
  $("dotPrompt").addEventListener("keydown",e=>{if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();$("dotComposerForm").requestSubmit();}});
  $("dotMenuButton").addEventListener("click",()=>{$("dotMenu").classList.toggle("hidden");$("dotMenuButton").setAttribute("aria-expanded",String(!$("dotMenu").classList.contains("hidden")));});
  $("dotMenu").addEventListener("click",e=>{const action=e.target.closest("[data-action]")?.dataset.action;if(!action)return;$("dotMenu").classList.add("hidden");const run=action==="pause"?pauseAll:action==="resume"?resumeAll:openBrowser;run().catch(showError);});
  $("dotActivityToggle").addEventListener("click",()=>{$("dotActivityPanel").classList.toggle("is-open");$("dotActivityToggle").setAttribute("aria-pressed",String($("dotActivityPanel").classList.contains("is-open")));});
  $("dotPanelClose").addEventListener("click",()=>{$("dotActivityPanel").classList.remove("is-open");$("dotActivityToggle").setAttribute("aria-pressed","false");});
  $("dotPanelContent").addEventListener("click",e=>{const tab=e.target.closest("[data-panel]");if(tab)setPanel(tab.dataset.panel);});
  document.querySelectorAll(".dot-panel-tabs [data-panel]").forEach(b=>b.addEventListener("click",()=>setPanel(b.dataset.panel)));
  document.querySelectorAll("[data-prompt]").forEach(b=>b.addEventListener("click",()=>{$("dotPrompt").value=b.dataset.prompt;resizePrompt();$("dotSend").disabled=false;$("dotPrompt").focus();}));
  $("dotComposerSettings").addEventListener("click",()=>location.href="/settings#dot");
  document.addEventListener("click",e=>{if(!e.target.closest("#dotMenu")&&!e.target.closest("#dotMenuButton")){$("dotMenu").classList.add("hidden");$("dotMenuButton").setAttribute("aria-expanded","false");}});
  function startPolling(){if(!state.timer)state.timer=setInterval(refreshCurrent,3000);}
  refresh().then(startPolling).catch(showError);
  document.addEventListener("visibilitychange",()=>{if(!document.hidden)refreshCurrent();});
  window.addEventListener("pageshow",()=>{startPolling();refreshCurrent();});
  window.addEventListener("pagehide",()=>{if(state.timer){clearInterval(state.timer);state.timer=null;}});
})();