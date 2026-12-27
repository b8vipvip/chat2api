"""Actual admin startup script: transient session read recovery never replays login."""
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js needed for admin startup harness")
def test_admin_session_retry_is_read_only_bounded_and_generation_fenced():
    harness = r"""
const fs=require("fs"),vm=require("vm"),assert=require("assert");
const src=fs.readFileSync(process.argv[1],"utf8");
const start=src.indexOf("// Bind the login dialog before");
const end=src.indexOf("const INITIAL_VIEW=",start);
assert(start>=0&&end>start);
const which=process.argv[2]||"all";
const tick=async()=>{for(let i=0;i<30;i++)await Promise.resolve()};
function setup(){
 const nodes=new Map(),requests=[],timers=[],delivered=[];
 const $=id=>{if(!nodes.has(id))nodes.set(id,{
  textContent:"",value:"",disabled:false,open:false,
  showModal(){this.open=true},close(){this.open=false},focus(){},
 });return nodes.get(id)};
 $("adminSessionUser").value="admin";$("adminSessionPassword").value="fixture";
 $("adminSessionLoginDialog").open=true;
 const window={setTimeout:(cb,ms)=>{const timer={cb,ms,cancelled:false};timers.push(timer);return timer},
  clearTimeout:t=>{t.cancelled=true},addEventListener:()=>{}};
 const ctx=vm.createContext({window,document:{getElementById:$,querySelectorAll:()=>[]},
  sessionStorage:{removeItem:()=>{}},AbortController,performance:{now:()=>0,measure:()=>{}},
  fetch:(path,opt)=>new Promise((resolve,reject)=>requests.push({path,method:opt.method||"GET",signal:opt.signal,resolve,reject})),
 });
 vm.runInContext(src.slice(start,end),ctx);
 window.chat2apiAdminStartup.subscribe(x=>delivered.push(x));
 const answer=(i,status,body={})=>requests[i].resolve({ok:status===200,status,statusText:"fixture",text:async()=>JSON.stringify(body)});
 const retry=()=>{const pending=timers.filter(t=>t.ms===300&&!t.cancelled);assert.equal(pending.length,1);pending[0].cancelled=true;pending[0].cb()};
 const methods=()=>requests.map(x=>x.method+" "+x.path);
 return {$,requests,timers,delivered,answer,retry,methods};
}
const session={authenticated:true,username:"admin",role:"admin"};
const loggedOut={authenticated:false};
const login={ok:true,username:"admin"};
const get="GET /api/admin/auth/session", post="POST /api/admin/auth/login";
(async()=>{
 if(which==="all"||which==="after-login"){
  const x=setup();x.answer(0,200,loggedOut);await tick();
  const p=x.$("adminSessionLogin").onclick();await tick();
  x.answer(1,200,login);await tick();assert.deepEqual(x.methods(),[get,post,get]);
  x.answer(2,502);await tick();
  assert(x.$("adminSessionLogin").disabled);
  x.retry();await tick();assert.deepEqual(x.methods(),[get,post,get,get]);
  x.answer(3,200,session);await p;
  assert.equal(x.delivered.at(-1).session.authenticated,true);
  assert.equal(x.$("adminSessionPassword").value,"");
  assert.equal(x.$("adminSessionLoginDialog").open,false);
 }
 if(which==="all"||which==="startup-fence"){
  const x=setup();x.answer(0,503);await tick();
  const p=x.$("adminSessionLogin").onclick();await tick();
  assert.deepEqual(x.methods(),[get,post]);
  x.retry();await tick();assert.deepEqual(x.methods(),[get,post]);
  x.answer(1,200,login);await tick();x.answer(2,200,session);await p;
  assert.equal(x.delivered.at(-1).session.authenticated,true);
  assert.deepEqual(x.methods(),[get,post,get]);
 }
 if(which==="all"||which==="startup-recovery"){
  const x=setup();x.answer(0,504);await tick();x.retry();await tick();
  assert.deepEqual(x.methods(),[get,get]);x.answer(1,200,session);await tick();
  assert.equal(x.delivered.at(-1).session.authenticated,true);
 }
 if(which==="all"||which==="post-failure"){
  const x=setup();x.answer(0,200,loggedOut);await tick();
  const p=x.$("adminSessionLogin").onclick();await tick();x.answer(1,502);await p;
  assert.deepEqual(x.methods(),[get,post]);
  assert.equal(x.timers.some(t=>t.ms===300),false);
  assert.match(x.$("adminSessionLoginError").textContent,/HTTP 502/);
 }
 if(which==="all"||which==="bounded"){
  const x=setup();x.answer(0,200,loggedOut);await tick();
  const p=x.$("adminSessionLogin").onclick();await tick();x.answer(1,200,login);await tick();
  x.answer(2,503);await tick();x.retry();await tick();x.answer(3,503);await p;
  assert.deepEqual(x.methods(),[get,post,get,get]);
  assert.equal(x.timers.filter(t=>t.ms===300).length,1);
  assert.match(x.$("adminSessionLoginError").textContent,/HTTP 503/);
  assert.equal(x.delivered.at(-1).session,null);
 }
 if(which==="all"||which==="auth-denials"){
  for(const status of [401,403]){
   const x=setup();x.answer(0,200,loggedOut);await tick();
   const p=x.$("adminSessionLogin").onclick();await tick();x.answer(1,200,login);await tick();
   x.answer(2,status);await p;
   assert.deepEqual(x.methods(),[get,post,get]);
   assert.equal(x.timers.some(t=>t.ms===300),false);
   assert.equal(x.delivered.at(-1).session,null);
  }
 }
 if(which==="all"||which==="identity-mismatch"){
  const x=setup();x.answer(0,200,loggedOut);await tick();
  const p=x.$("adminSessionLogin").onclick();await tick();x.answer(1,200,login);await tick();
  x.answer(2,502);await tick();x.retry();await tick();
  x.answer(3,200,{...session,username:"other"});await p;
  assert.equal(x.delivered.at(-1).session,null);
  assert.match(x.$("adminSessionLoginError").textContent,/未确认当前账号/);
 }
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", harness, str(ROOT / "app" / "admin.py")],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
