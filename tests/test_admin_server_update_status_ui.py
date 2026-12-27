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
