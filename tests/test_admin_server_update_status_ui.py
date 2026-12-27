"""Admin update status presentation must not contradict actual deployment evidence."""
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "app" / "admin_server_update.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js needed for admin UI harness")
def test_update_status_rendering_preserves_version_drift_and_rollback_truth():
    harness = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
const start = src.indexOf("  function renderStatus(data)");
const end = src.indexOf("  function formatBytes(value)",start);
assert(start>=0 && end>start);
const nodes = new Map();
const $ = id => {
  if (!nodes.has(id)) nodes.set(id,{style:{},textContent:"",dataset:{}});
  return nodes.get(id);
};
const ctx = vm.createContext({
  $, setText:(id,value)=>{$(id).textContent=value;}, stageText:{},
  canPin:false, updateRunning:false, lastState:"idle",
  document:{querySelectorAll:()=>[]}, renderPins:()=>{},
});
vm.runInContext(src.slice(start,end),ctx);
const a = "a".repeat(40), b = "b".repeat(40);
const base = {
  server_runtime_version:"fixture", chrome_bundle_version:"fixture",
  deployed_short_commit:a.slice(0,12), deployed_commit:a, runtime_code_sha:b,
  updater:{installed:true}, remote:{ok:true,sha:a,short_sha:a.slice(0,12)},
  status:{status:"succeeded",rollback_result:"not_required",updater_installed:true},
  deployment:{update_mode:"full-build"}, runtime_drift:true, update_available:false,
};
for (const remote of [base.remote,{ok:false,error:"unavailable"}]) {
  ctx.renderOverview({...base,remote});
  assert($("updHeadline").textContent.includes("版本差异"));
  const summary=$("updSummary").textContent;
  assert(summary.includes(a.slice(0,12)) && summary.includes(b.slice(0,12)));
  if (!remote.ok) assert(summary.includes("GitHub main 检查失败"));
}
ctx.renderOverview({...base,deployment:{update_mode:"checks-only"}});
assert($("updHeadline").textContent.includes("最新提交"));
ctx.renderOverview({...base,runtime_drift:false,runtime_code_sha:a});
assert($("updHeadline").textContent.includes("最新提交"));
for (const [state,expected] of [
  ["succeeded","无需回滚"],
  ["running","尚未触发回滚"],
  ["failed","未触发回滚，请核对实际运行状态"],
]) {
  ctx.renderStatus({status:state,operation:"update",rollback_result:"not_required",updater_installed:true});
  assert.equal($("updRollbackResult").textContent,expected);
}
ctx.renderStatus({status:"failed",rollback_result:"succeeded",rollback_commit:a});
assert($("updRollbackResult").textContent.includes(a.slice(0,12)));
ctx.renderStatus({status:"failed",rollback_result:"failed"});
assert($("updRollbackResult").textContent.includes("回滚失败"));
"""
    result = subprocess.run(
        ["node", "-e", harness, str(UI)], capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js needed for admin UI harness")
def test_update_overview_does_not_apply_obsolete_read_results():
    harness = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
const start = src.indexOf("  async function loadOverview(refresh = false)");
const end = src.indexOf("  async function pollStatus()",start);
assert(start>=0 && end>start);
const requests = [], rendered = [], texts = [];
const ctx = vm.createContext({
  active:true, overviewEpoch:0,
  callApi:path=>new Promise((resolve,reject)=>requests.push({path,resolve,reject})),
  renderOverview:data=>rendered.push(data.label),
  setText:(id,value)=>texts.push([id,value]),
});
vm.runInContext(src.slice(start,end),ctx);
const scenario = process.argv[2] || "all";
(async ()=>{
  if (scenario === "all" || scenario === "stale-success") {
    const old = ctx.loadOverview(false);
    const recent = ctx.loadOverview(true);
    assert.deepEqual(requests.map(r=>r.path),["/api/admin/server-update","/api/admin/server-update?refresh=1"]);
    requests[1].resolve({label:"new"});
    await recent;
    requests[0].resolve({label:"old"});
    await old;
    assert.deepEqual(rendered.splice(0),["new"]);
    requests.splice(0);
  }
  if (scenario === "all" || scenario === "stale-error") {
    const old = ctx.loadOverview(false);
    const recent = ctx.loadOverview(true);
    requests[1].resolve({label:"newer"});
    await recent;
    requests[0].reject(new Error("obsolete error"));
    await old;
    assert.deepEqual(rendered.splice(0),["newer"]);
    assert.deepEqual(texts.splice(0),[]);
    requests.splice(0);
  }
  if (scenario === "all" || scenario === "hidden") {
    const pending = ctx.loadOverview(false);
    ctx.active=false;
    requests[0].resolve({label:"hidden"});
    await pending;
    assert.deepEqual(rendered.splice(0),[]);
    requests.splice(0);
    ctx.active=true;
  }
  if (scenario === "all") {
    const latest = ctx.loadOverview(false);
    requests[0].reject(new Error("current error"));
    await latest;
    assert.deepEqual(texts,[["updHeadline","版本信息加载失败"],["updSummary","current error"]]);
  }
})().catch(error=>{ console.error(error);process.exitCode=1; });
"""
    result = subprocess.run(
        ["node", "-e", harness, str(UI)], capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js needed for admin UI harness")
def test_status_poll_rejects_obsolete_page_and_overview_results():
    harness = r"""

const fs=require("fs"), vm=require("vm"), assert=require("assert");
const src=fs.readFileSync(process.argv[1],"utf8");
const start=src.indexOf("  async function pollStatus()");
const end=src.indexOf('  $("updCheck").onclick',start);
assert(start>=0 && end>start);
const tick=async()=>{for(let i=0;i<12;i++)await Promise.resolve()};
function setup(){
  const pending=[],rendered=[],overviews=[],delays=[],style={display:"none"};
  const ctx=vm.createContext({
    active:true,overviewEpoch:1,polling:false,lastState:"running",
    $:()=>({style}),
    callApi:path=>new Promise((resolve,reject)=>pending.push({path,resolve,reject})),
    renderStatus:data=>{rendered.push(data.label);ctx.lastState=data.status;},
    loadOverview:async refresh=>{overviews.push(refresh);},
    setTimeout:(resolve,ms)=>delays.push({resolve,ms}),
  });
  vm.runInContext(src.slice(start,end),ctx);
  return {ctx,pending,rendered,overviews,delays,style};
}
const which=process.argv[2]||"all";
(async()=>{
  for(const scenario of ["hidden-success","reentry","hidden-error","refresh","fresh-error"]){
    if(which!=="all" && which!==scenario)continue;
    const x=setup(),p=x.ctx.pollStatus();
    await tick();
    assert.deepEqual(x.pending.map(r=>r.path),["/api/admin/server-update/status"]);
    // A duplicate invocation while an actual read is outstanding must remain a no-op.
    await x.ctx.pollStatus();
    assert.equal(x.pending.length,1);
    if(scenario==="hidden-success"||scenario==="hidden-error"||scenario==="reentry"){
      x.ctx.active=false;
      x.ctx.overviewEpoch++;
    }
    if(scenario==="reentry"){x.ctx.active=true;x.ctx.overviewEpoch++;}
    if(scenario==="refresh")x.ctx.overviewEpoch++;
    if(scenario.endsWith("error"))x.pending[0].reject(Error("failure"));
    else x.pending[0].resolve({label:"old",status:"running"});
    await tick();
    assert.deepEqual(x.rendered,[]);
    if(scenario==="fresh-error"){
      assert.equal(x.style.display,"");
      assert.deepEqual(x.delays.map(d=>d.ms),[1500]);
    }else{
      assert.equal(x.style.display,"none");
      assert.deepEqual(x.delays,[]);
    }
    if(scenario==="reentry"||scenario==="refresh"){
      assert.equal(x.pending.length,2);
      x.pending[1].resolve({label:"fresh",status:"succeeded"});
      await tick();
      assert.deepEqual(x.rendered,["fresh"]);
      assert.deepEqual(x.overviews,[true]);
      assert.deepEqual(x.delays.map(d=>d.ms),[5000]);
    }else assert.equal(x.pending.length,1);
    x.ctx.active=false;
    x.delays.forEach(d=>d.resolve());
    await p;
    assert.equal(x.ctx.polling,false);
  }
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    result = subprocess.run(
        ["node", "-e", harness, str(UI)], capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
