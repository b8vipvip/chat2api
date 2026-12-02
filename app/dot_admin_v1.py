from __future__ import annotations

import secrets

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .admin_auth import same_origin_admin_request


class DotAdminPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    max_active_tasks: int = Field(default=1, ge=1, le=10)
    max_daily_tasks: int = Field(default=100, ge=1, le=10000)
    max_daily_tool_calls: int = Field(default=100, ge=0, le=100000)
    max_browser_actions_per_task: int = Field(default=30, ge=1, le=1000)
    require_approval_for_compute: bool = False


class DotAdminDeviceRevocation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    reason: str = Field(default="", max_length=500)

class DotAdminDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    approve: bool
    reason: str = Field(default="", max_length=500)


ADMIN_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Dot 管理</title>
<style>
body{font:14px system-ui,sans-serif;margin:24px auto;max-width:1200px;padding:0 18px;color:#222;background:#f7f8fa}
header,section{background:white;border:1px solid #ddd;border-radius:10px;padding:16px;margin:14px 0}
input,button{font:inherit;padding:7px;border:1px solid #bbb;border-radius:6px}button{cursor:pointer}
table{width:100%;border-collapse:collapse;margin-top:12px}td,th{padding:8px;border-bottom:1px solid #eee;text-align:left;vertical-align:top}
small,.muted{color:#666}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px}.metric{padding:12px;background:#f2f4f7;border-radius:8px}
.scroll{overflow:auto}.error{color:#a22}
</style></head><body><header><h1>Dot 服务端管理</h1>
<p>仅显示账户哈希和任务目标摘要，不展示任务结果、长期记忆或浏览器画面。</p>
<label>主管理员 API Key <input id="key" type="password" autocomplete="off" style="width:min(520px,70vw)"></label>
<button id="connect">连接</button> <button id="refresh" disabled>刷新</button> <span id="status" class="muted">未连接</span></header>
<section><h2>运行概览</h2><div id="metrics" class="grid"></div></section>
<section><h2>用户配额与审批策略</h2><div class="scroll"><table><thead><tr><th>账户哈希</th><th>今日工具调用</th><th>并发</th><th>24小时任务</th><th>每日工具调用</th><th>人工浏览器动作</th><th>策略</th><th>保存</th></tr></thead><tbody id="users"></tbody></table></div></section>
<section><h2>任务与审批队列</h2><div class="scroll"><table><thead><tr><th>状态</th><th>账户</th><th>目标摘要</th><th>工具</th><th>创建时间</th><th>审批</th></tr></thead><tbody id="tasks"></tbody></table></div></section>
<section><h2>本地设备请求审批</h2><p>仅显示操作类型、账户哈希与审批状态，不读取截图或文件。</p><div class="scroll"><table><thead><tr><th>账户</th><th>操作</th><th>有效期</th><th>审批</th></tr></thead><tbody id="deviceJobs"></tbody></table></div></section>
<section><h2>已授权本地设备</h2><p>管理员可以单独撤销设备授权；撤销会取消该设备的任务、清除保留证据并记录审计。</p><div class="scroll"><table><thead><tr><th>账户</th><th>设备</th><th>协议</th><th>状态</th><th>最近在线</th><th>有效期</th><th>操作</th></tr></thead><tbody id="devices"></tbody></table></div></section>
<section><h2>操作审计</h2><div class="scroll"><table><thead><tr><th>时间</th><th>账户哈希</th><th>对象类型</th><th>对象 ID</th><th>操作</th><th>详情</th><th>操作者</th></tr></thead><tbody id="audit"></tbody></table></div></section>
<script>
(()=>{const el=id=>document.getElementById(id);let key="";
async function api(path,method="GET",body){const h={"Authorization":"Bearer "+key,"Accept":"application/json"};if(body!==undefined)h["Content-Type"]="application/json";
const r=await fetch(path,{method,headers:h,credentials:"same-origin",cache:"no-store",...(body===undefined?{}:{body:JSON.stringify(body)})});
if(!r.ok)throw Error("请求失败 "+r.status);return r.json();}
const cell=(tr,value)=>{const td=document.createElement("td");td.textContent=String(value??"");tr.append(td);return td;};
function numberInput(value,min,max){const x=document.createElement("input");x.type="number";x.min=min;x.max=max;x.value=value;return x;}
async function refresh(){const [o,u,t,d,v,a]=await Promise.all([api("/api/admin/dot/overview"),api("/api/admin/dot/users"),api("/api/admin/dot/tasks?limit=100"),api("/api/admin/dot/device-jobs"),api("/api/admin/dot/devices"),api("/api/admin/dot/audit?limit=100")]);
el("metrics").replaceChildren();for(const [k,v] of Object.entries({用户:o.users,任务:o.tasks,近24小时:o.tasks_24h,运行中:o.active,待审批:o.pending_approval})){const d=document.createElement("div");d.className="metric";d.textContent=k+"："+v;el("metrics").append(d);}
el("users").replaceChildren();for(const user of u.data){const tr=document.createElement("tr");cell(tr,user.owner_hash);cell(tr,user.tool_calls_today);const fields={};
for(const [k,min,max] of [["max_active_tasks",1,10],["max_daily_tasks",1,10000],["max_daily_tool_calls",0,100000],["max_browser_actions_per_task",1,1000]]){const td=document.createElement("td"),x=numberInput(user[k],min,max);td.append(x);fields[k]=x;tr.append(td);}
const policy=document.createElement("td"),enabled=document.createElement("input"),approval=document.createElement("input");enabled.type=approval.type="checkbox";enabled.checked=user.enabled;approval.checked=user.require_approval_for_compute;policy.append(enabled,document.createTextNode("启用 "),approval,document.createTextNode("计算任务需审批"));tr.append(policy);
const save=document.createElement("button");save.textContent="保存";save.onclick=async()=>{try{const body={enabled:enabled.checked,require_approval_for_compute:approval.checked};for(const [k,x] of Object.entries(fields)){const n=Number(x.value);if(!Number.isInteger(n)||n<Number(x.min)||n>Number(x.max))throw Error("配额数值无效");body[k]=n;}await api("/api/admin/dot/users/"+user.owner_hash+"/policy","PUT",body);el("status").textContent="策略已保存";await refresh();}catch(e){el("status").textContent=e.message;}};cell(tr,"").append(save);el("users").append(tr);}
el("tasks").replaceChildren();for(const task of t.data){const tr=document.createElement("tr");cell(tr,task.status);cell(tr,task.owner_hash);cell(tr,task.goal_preview);cell(tr,task.provider||"无");cell(tr,new Date(task.created*1000).toLocaleString());const td=document.createElement("td");
if(task.status==="pending_approval"){for(const approve of [true,false]){const b=document.createElement("button");b.textContent=approve?"批准":"拒绝";b.onclick=async()=>{try{const reason=approve?"":(prompt("拒绝原因")||"");await api("/api/admin/dot/tasks/"+task.id+"/approval","POST",{owner_hash:task.owner_hash,approve,reason});await refresh();}catch(e){el("status").textContent=e.message;}};td.append(b);}}tr.append(td);el("tasks").append(tr);}
el("deviceJobs").replaceChildren();for(const job of d.data){const tr=document.createElement("tr");cell(tr,job.owner_hash);cell(tr,job.action);cell(tr,new Date(job.expires*1000).toLocaleString());const td=cell(tr,"");for(const approve of [true,false]){const b=document.createElement("button");b.textContent=approve?"批准":"拒绝";b.onclick=async()=>{try{await api("/api/admin/dot/device-jobs/"+job.id+"/approval","POST",{owner_hash:job.owner_hash,approve,reason:""});await refresh();}catch(e){el("status").textContent=e.message;}};td.append(b);}el("deviceJobs").append(tr);}
el("devices").replaceChildren();for(const device of v.data){const tr=document.createElement("tr");cell(tr,device.owner_hash);cell(tr,device.name);cell(tr,device.protocol);cell(tr,device.online?"在线":"离线");cell(tr,device.last_seen?new Date(device.last_seen*1000).toLocaleString():"—");cell(tr,new Date(device.expires*1000).toLocaleString());const td=cell(tr,"");const b=document.createElement("button");b.textContent="撤销授权";b.onclick=async()=>{if(!confirm("确定撤销这台设备的授权？相关任务将停止，保留证据将被清除。"))return;try{await api("/api/admin/dot/devices/"+device.id+"/revoke","POST",{owner_hash:device.owner_hash,reason:"管理员撤销设备授权"});await refresh();el("status").textContent="设备授权已撤销";}catch(e){el("status").textContent=e.message;}};td.append(b);el("devices").append(tr);}
el("audit").replaceChildren();for(const item of a.data){const tr=document.createElement("tr");cell(tr,new Date(item.created*1000).toLocaleString());cell(tr,item.owner_hash);cell(tr,item.entity_type);cell(tr,item.entity_id||"—");cell(tr,item.decision);cell(tr,item.reason);cell(tr,item.reviewer);el("audit").append(tr);}}
el("connect").onclick=async()=>{key=el("key").value;if(!key){el("status").textContent="请输入主管理员 API Key";return;}try{await refresh();el("status").textContent="已连接";el("refresh").disabled=false;}catch(e){key="";el("status").textContent=e.message;}};
el("refresh").onclick=async()=>{try{await refresh();el("status").textContent="已刷新";}catch(e){el("status").textContent=e.message;key="";el("refresh").disabled=true;}};
})();
</script></body></html>"""


def install_dot_admin_v1(app: FastAPI) -> None:
    if getattr(app.state,"dot_admin_v1_installed",False):
        return

    def require_admin(request: Request) -> None:
        authorization=request.headers.get("authorization","")
        supplied=authorization[7:].strip() if authorization.lower().startswith("bearer ") else request.headers.get("x-api-key","").strip()
        expected=getattr(app.state.settings,"api_key","")
        if not supplied or not expected or not secrets.compare_digest(supplied,expected):
            raise HTTPException(status_code=401,detail="Invalid administrator API key")

    def store():
        value=getattr(app.state,"dot_store",None)
        if value is None:
            raise HTTPException(status_code=503,detail="Dot service unavailable")
        return value

    @app.get("/admin/dot",include_in_schema=False)
    async def dot_admin_page():
        return HTMLResponse(ADMIN_HTML,headers={"Cache-Control":"no-store","Content-Security-Policy":"default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"})

    @app.get("/api/admin/dot/overview")
    async def dot_admin_overview(request: Request):
        require_admin(request)
        return JSONResponse(store().admin_overview(),headers={"Cache-Control":"no-store"})

    @app.get("/api/admin/dot/users")
    async def dot_admin_users(request: Request):
        require_admin(request)
        return JSONResponse({"data":store().admin_users()},headers={"Cache-Control":"no-store"})

    @app.get("/api/admin/dot/tasks")
    async def dot_admin_tasks(request: Request,status: str="",limit: int=100):
        require_admin(request)
        if status and status not in {"queued","pending_approval","scheduled","paused","running","manual","completed","failed","interrupted","cancelled"}:
            raise HTTPException(status_code=422,detail="Invalid task status")
        return JSONResponse({"data":store().admin_tasks(status,limit)},headers={"Cache-Control":"no-store"})

    @app.get("/api/admin/dot/audit")
    async def dot_admin_audit(request: Request,limit: int=100):
        require_admin(request)
        return JSONResponse({"data":store().admin_audit(limit)},headers={"Cache-Control":"no-store"})

    @app.put("/api/admin/dot/users/{owner_hash}/policy")
    async def dot_admin_policy(owner_hash: str,body: DotAdminPolicy,request: Request):
        require_admin(request)
        if not same_origin_admin_request(request):
            raise HTTPException(status_code=403,detail="Same-origin request required")
        try:
            result=store().admin_set_policy(owner_hash,body.model_dump())
        except (KeyError,ValueError) as error:
            raise HTTPException(status_code=422,detail="Unknown account or invalid policy") from error
        if not body.enabled or body.require_approval_for_compute:
            runtime=getattr(app.state,"dot_runtime",None)
            if runtime is not None:
                for task in store().manual_stop_candidates(owner_hash):
                    runtime.cancel_manual(task["owner"],task["id"],task["request_id"])
        return JSONResponse(result,headers={"Cache-Control":"no-store"})

    @app.post("/api/admin/dot/tasks/{task_id}/approval")
    async def dot_admin_approval(task_id: str,body: DotAdminDecision,request: Request):
        require_admin(request)
        if not same_origin_admin_request(request):
            raise HTTPException(status_code=403,detail="Same-origin request required")
        try:
            result=store().admin_decide(body.owner_hash,task_id,body.approve,body.reason)
        except KeyError as error:
            raise HTTPException(status_code=404,detail="Unknown account") from error
        except ValueError as error:
            raise HTTPException(status_code=409,detail="Task is no longer awaiting approval") from error
        return JSONResponse(result,headers={"Cache-Control":"no-store"})

    @app.get("/api/admin/dot/device-jobs")
    async def dot_admin_device_jobs(request: Request):
        require_admin(request)
        return JSONResponse({"data":store().admin_device_jobs()},headers={"Cache-Control":"no-store"})

    @app.get("/api/admin/dot/devices")
    async def dot_admin_devices(request: Request):
        require_admin(request)
        return JSONResponse({"data":store().admin_devices()},headers={"Cache-Control":"no-store"})

    @app.post("/api/admin/dot/devices/{device_id}/revoke")
    async def dot_admin_device_revoke(device_id: str,body: DotAdminDeviceRevocation,request: Request):
        require_admin(request)
        if not same_origin_admin_request(request):
            raise HTTPException(status_code=403,detail="Same-origin request required")
        try:
            result=store().admin_revoke_local_device(body.owner_hash,device_id,body.reason)
        except KeyError as error:
            raise HTTPException(status_code=404,detail="Unknown account or device") from error
        except ValueError as error:
            raise HTTPException(status_code=409,detail="Device authorization unavailable") from error
        owner=result.pop("owner")
        runtime=getattr(app.state,"dot_runtime",None)
        if runtime is not None:
            for task in store().device_manual_stop_candidates(owner,device_id):
                runtime.cancel_manual(task["owner"],task["id"],task["request_id"])
        return JSONResponse(result,headers={"Cache-Control":"no-store"})

    @app.post("/api/admin/dot/device-jobs/{job_id}/approval")
    async def dot_admin_device_approval(job_id: str,body: DotAdminDecision,request: Request):
        require_admin(request)
        if not same_origin_admin_request(request):
            raise HTTPException(status_code=403,detail="Same-origin request required")
        try:
            result=store().admin_decide_device_job(body.owner_hash,job_id,body.approve,body.reason)
        except (KeyError,ValueError) as error:
            raise HTTPException(status_code=409,detail="Device request unavailable") from error
        return JSONResponse(result,headers={"Cache-Control":"no-store"})

    app.state.dot_admin_v1_installed=True
