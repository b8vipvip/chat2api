import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const source = readFileSync("app/admin_unified_workers_v153.js","utf8");
const start = source.indexOf("  function workerState(textValue,tone){");
const end = source.indexOf("  function workerVersion(client, worker){",start);
assert.ok(start >= 0 && end > start);
const context = {esc: String, text: x => String(x ?? "").trim(), Date, Number, globalThis:{}};
vm.runInNewContext(source.slice(start,end) +
  "\nglobalThis.probe = {windowsWorkerState,linuxWorkerState};", context);
const {windowsWorkerState:win,linuxWorkerState:linux} = context.globalThis.probe;
const ext = {online:true,connection_enabled:true,capacity:{used_units:0}};
const staleAgent = {enabled:true,status:"offline",last_seen_at:"2020-01-01T00:00:00Z"};
assert.match(linux(staleAgent,ext),/状态待核验/,"online dispatch bridge is not a pool admission proof");
assert.match(linux({...staleAgent,enabled:false},ext),/停用/,"server Worker switch owns disable status");
assert.match(linux({...staleAgent,revoked_at:"2026-01-01"},ext),/已吊销/);
assert.match(linux(staleAgent,{...ext,online:false}),/离线/);
assert.match(win(ext),/状态待核验/);
assert.match(win({...ext,online:false}),/离线/);
assert.match(win({...ext,connection_enabled:false}),/停用/);
assert.match(source,/if\(!extensionsLoaded\|\|!linuxLoaded\)/);
assert.match(source,/正在同步 Worker 状态/);
assert.match(source,/extensionsLoaded=true;render\(\)/);
assert.match(source,/linuxLoaded=true;render\(\)/);
console.log("Worker status hydration and canonical transport authority checks passed");

const diag={observed_at:new Date().toISOString(),target:5,total:5,ready:0,idle:0,retry:5,reason:"runtime_retry_cooldown"};
const zeroCapacity={...ext,metadata:{reserve_window_live_diagnostics:diag}};
assert.match(linux(staleAgent,zeroCapacity),/运行时异常/);
assert.match(win(zeroCapacity),/运行时异常/);
assert.match(win({...zeroCapacity,busy:true}),/忙碌/);
assert.match(win({...zeroCapacity,metadata:{reserve_window_live_diagnostics:{...diag,ready:5,idle:5,retry:0,reason:"ready"}}}),/运行正常/);
assert.match(win({...zeroCapacity,metadata:{reserve_window_live_diagnostics:{...diag,retry:0,reason:"warming"}}}),/运行时待就绪/);

const old=new Date(Date.now()-61000).toISOString();
const withProof=proof=>({...ext,metadata:{reserve_window_live_diagnostics:proof}});
assert.match(win(withProof({...diag,observed_at:old})),/运行时异常（待复核）/);
assert.match(win(withProof({...diag,observed_at:old,idle:5,ready:5,retry:0,reason:"ready"})),/状态待核验/);
assert.match(win(withProof({...diag,idle:6,ready:5})),/状态待核验/);
assert.match(linux({...staleAgent,status:"ready",last_seen_at:new Date().toISOString()},null),/状态待核验/);
assert.doesNotMatch(win(withProof({...diag,observed_at:new Date(Date.now()+10000).toISOString()})),/运行正常/);
