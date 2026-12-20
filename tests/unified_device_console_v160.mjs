import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const src=fs.readFileSync(new URL("../app/admin_unified_workers_v153.js",import.meta.url),"utf8");
const pos=src.indexOf("/* Unified equipment and Worker presentation v160.");
assert.ok(pos>0,"unified equipment console exists");
const runtime={document:{readyState:"loading",addEventListener(){}},globalThis:null};
runtime.globalThis=runtime;
vm.runInNewContext(src.slice(pos),runtime);
const model=runtime.__CHAT2API_UNIFIED_DEVICE_CONSOLE_V160__;
assert.equal(model.version,"v162");

const devices=[{
  device_id:"install_linux",device_name:"TX03",device_pairing_id:"pair_linux",
  workers:[{worker_id:"wrk_one",extension_client_id:"ext_linux_a"},
           {worker_id:"wrk_two",extension_client_id:"ext_linux_b"}]
}];
const payload={pairing_codes:[
  {pairing_id:"pair_linux",name:"TX03 renamed",bound_client_id:"ext_linux_a",enabled:true,prefix:"L001"},
  {pairing_id:"pair_win_a",name:"Windows 1",bound_client_id:"ext_win_a",bound_device_id:"physical_win",enabled:true,prefix:"W001"},
  {pairing_id:"pair_win_b",name:"Windows 2",bound_client_id:"ext_win_b",bound_device_id:"physical_win",enabled:false,prefix:"W002"},
  {pairing_id:"pair_pending_a",name:"New",enabled:true,prefix:"P001"},
  {pairing_id:"pair_pending_b",name:"New",enabled:true,prefix:"P002"},
],clients:[
  {client_id:"ext_linux_a",online:true,metadata:{linux_worker_id:"wrk_one"}},
  {client_id:"ext_linux_b",online:true,metadata:{linux_worker_id:"wrk_two"}},
  {client_id:"ext_win_a",online:true,device_id:"physical_win",metadata:{platform:"windows"}},
  {client_id:"ext_win_b",online:false,device_id:"physical_win",metadata:{platform:"windows"}},
  {client_id:"ext_standalone_linux",online:true,device_id:"standalone",metadata:{platform:"linux"}},
  {client_id:"ext_conflict",online:true,metadata:{linux_bridge_binding_conflict:true,linux_worker_id:"wrk_one"}}
]};
const rows=model.aggregate(devices,payload);
assert.equal(rows.length,6);
assert.equal(model.aggregate([{...devices[0],device_pairing_id:""}],payload).length,6,
  "Exact Bridge Client identity reconciles a Linux device with its pairing code");
const linux=rows.find(x=>x.linux?.device_id==="install_linux");
assert.equal(linux.codes.length,1);
assert.equal(linux.clients.length,2);
const linuxHtml=model.deviceMarkup(linux);
for(const action of ["toggle"]){
  assert.equal((linuxHtml.match(new RegExp('data-pairing-list-action="'+action+'"',"g"))||[]).length,1,
    action+" must be a single equipment-level control");
}
assert.match(linuxHtml,/data-add-worker="linux:install_linux"/);
assert.match(linuxHtml,/data-rename-host="linux:install_linux"/);
assert.doesNotMatch(linuxHtml,/data-pairing-list-action="copy"|>复制<|>复制授权码</);
assert.match(linuxHtml,/>新增 Worker<\/button>/);
assert.match(linuxHtml,/data-device-upgrade="install_linux"/);
assert.match(linuxHtml,/>删除设备<\/button>/);
assert.match(linuxHtml,/data-unified-delete-device="linux:install_linux"/);
assert.doesNotMatch(linuxHtml,/data-pairing-list-action="delete"/);
assert.doesNotMatch(linuxHtml,/data-manage-device=|data-delete-device=|>管理<\/button>|>删除设备码<\/button>/);
assert.doesNotMatch(linuxHtml,/>设备码(?: \d+)?<\/span>|class="v160-code-actions"/);
assert.ok(!linuxHtml.includes(">L001</span>"));
assert.ok(!linuxHtml.includes(">pair_linux</div>"));

const win=rows.find(x=>x.id==="physical_win");
assert.equal(win.codes.length,2,"multiple codes stay associated with one physical device");
assert.equal(win.clients.length,2);
const winHtml=model.deviceMarkup(win);
assert.equal((winHtml.match(/data-v161-device-code-action=/g)||[]).length,2,
  "One visible set of actions must service all credentials of a device");
assert.equal((winHtml.match(/>改名<\/button>/g)||[]).length,1);
assert.doesNotMatch(winHtml,/>复制<|data-v161-device-code-action="copy"/);
assert.match(winHtml,/data-add-worker="physical:physical_win"/);
assert.equal((winHtml.match(/>启用\/停用<\/button>/g)||[]).length,1);
assert.equal((winHtml.match(/>删除设备<\/button>/g)||[]).length,1);
assert.match(winHtml,/data-unified-delete-device="physical:physical_win"/);
assert.equal((winHtml.match(/>更新<\/button>/g)||[]).length,1);
assert.doesNotMatch(winHtml,/>设备码 \d+<\/span>|class="v160-code-groups"|>W001<\/span>|>W002<\/span>/);

const chooser=model.choiceMarkup(win,"delete");
assert.equal(chooser,"","deletion is a physical-device action, never a per-credential action");
assert.equal(model.choiceMarkup(linux,"delete"),"");
assert.equal(model.choiceMarkup(win,"unknown"),"");
const toggleChooser=model.choiceMarkup(win,"toggle");
assert.match(toggleChooser,/>Worker 1 · 停用<\/button>/);
assert.match(toggleChooser,/>Worker 2 · 启用<\/button>/);
assert.match(toggleChooser,/data-enable="1"/);
assert.match(toggleChooser,/data-enable="0"/);

assert.equal(rows.filter(x=>x.key.startsWith("pairing:")).length,2,
  "Similar names must not merge unpaired credentials");
const pending=rows.find(x=>x.key==="pairing:pair_pending_a");
const pendingHtml=model.deviceMarkup(pending);
assert.ok(!pendingHtml.includes("data-device-add-worker="));
assert.equal((pendingHtml.match(/data-pairing-list-action=/g)||[]).length,2);
assert.match(pendingHtml,/data-unified-delete-device="pairing:pair_pending_a"/);
assert.ok(!pendingHtml.includes(">P001</div>"),"Unpaired code prefix is hidden");
assert.ok(!pendingHtml.includes(">pair_pending_a</div>"),"Unpaired pairing ID is hidden");
assert.ok(rows.find(x=>x.id==="standalone"));
assert.match(model.deviceMarkup(rows.find(x=>x.id==="standalone")),/data-unified-delete-device="physical:standalone"/);
assert.equal(rows.find(x=>x.key==="client:ext_conflict").clients.length,1);
assert.ok(!linux.clients.some(x=>x.client_id==="ext_conflict"));

assert.ok(!src.includes("<th>设备码</th>"),
  "The device-code column must be removed from the visible table");
assert.ok(src.includes("width:max-content;white-space:nowrap"),
  "Equipment actions remain on one horizontal row (table may scroll)");
assert.ok(src.includes("chooser.showModal()"),"multiple credentials expose a chooser");
assert.ok(src.includes('displayedGroups=new Map(groups.map('),"chooser targets latest entity mapping");
assert.ok(!src.includes('cell(row,"status")'),"Do not copy stale hidden Windows Worker status");
assert.ok(!src.includes("t[2].innerHTML"),"Do not copy stale hidden Linux Worker status");
assert.ok(src.includes("/api/admin/unified-devices/delete-preview?key="));
assert.ok(src.includes('confirm:"DELETE_DEVICE"'));
assert.ok(src.includes('method:"DELETE"'));

const fresh=new Date().toISOString();
const liveProof={
  observed_at:fresh,target:1,ready:1,idle:1,total:1,reason:"ready",retry:0
};
assert.match(model.windowsWorkerState({connection_enabled:false,online:true}),/>停用<\/span>/);
assert.match(model.windowsWorkerState({connection_enabled:true,online:true,busy:false}),/>状态待核验<\/span>/);
assert.match(model.windowsWorkerState({
  connection_enabled:true,online:true,busy:false,
  metadata:{reserve_window_live_diagnostics:liveProof}
}),/>运行正常<\/span>/);
assert.match(model.windowsWorkerState({connection_enabled:true,online:true,busy:true}),/>忙碌<\/span>/);
assert.match(model.windowsWorkerState({connection_enabled:true,online:false}),/>离线<\/span>/);
assert.match(model.windowsWorkerState(null),/>未确认<\/span>/);
assert.match(model.linuxWorkerState({enabled:false,status:"ready",last_seen_at:fresh}),/>停用<\/span>/);
assert.match(model.linuxWorkerState({enabled:true,status:"ready",last_seen_at:fresh},{}),/>状态待核验<\/span>/);
assert.match(model.linuxWorkerState(
  {enabled:true,status:"ready",last_seen_at:fresh},
  {online:true,metadata:{reserve_window_live_diagnostics:liveProof}}
),/>运行正常<\/span>/);
assert.match(model.linuxWorkerState({enabled:true,status:"ready",last_seen_at:fresh},{busy:true}),/>忙碌<\/span>/);
assert.match(model.linuxWorkerState({enabled:true,status:"waiting_login",last_seen_at:fresh}),/>待登录<\/span>/);
assert.match(model.linuxWorkerState({enabled:true,status:"ready",last_seen_at:"2025-01-01T00:00:00Z"}),/>离线<\/span>/);
assert.doesNotMatch(model.linuxWorkerState({enabled:false}),/已启用|已禁用/);


const canonical=fs.readFileSync(new URL("../app/admin_extension_columns.js",import.meta.url),"utf8");
const winStatus=canonical.slice(canonical.indexOf("  function statusPill("),
  canonical.indexOf("  function networkLabel("));
assert.match(winStatus,/>停用<\/span>/);
assert.match(winStatus,/>运行正常<\/span>/);
assert.match(winStatus,/>忙碌<\/span>/);
assert.match(winStatus,/>离线<\/span>/);
assert.doesNotMatch(winStatus,/已启用|已禁用/);

const legacyLinux=fs.readFileSync(new URL("../app/admin_linux_device_authority_v124.js",import.meta.url),"utf8");
const linuxStatus=legacyLinux.slice(legacyLinux.indexOf("  const workerStatus ="),
  legacyLinux.indexOf("  function chatgpt("));
assert.match(linuxStatus,/\["停用","warn"\]/);
assert.match(linuxStatus,/\["运行正常","good"\]/);
assert.doesNotMatch(linuxStatus,/已启用|已禁用/);
const legacyActions=legacyLinux.slice(legacyLinux.indexOf("  function renderDevices(){"),
  legacyLinux.indexOf("  function renderWorkers(){"));
assert.doesNotMatch(legacyActions,/data-delete-device=|data-manage-device=/);

console.log("device action row, multi-credential safety, and cross-platform Worker status contracts passed");

const waiting={device_id:"test_linux",device_name:"新机",install_state:"pending",install_command:"private installed value",workers:[]};
const [windows,host]=model.aggregate([waiting],{windows_devices:[{device_key:"windows:w1",device_name:"新机"}],
  pairing_codes:[{pairing_id:"first",device_key:"windows:w1",worker_slot:1},
                 {pairing_id:"second",device_key:"windows:w1",worker_slot:2,bound_client_id:"c1",bound_device_id:"other"}],
  clients:[{client_id:"c1",device_id:"other"}]});
assert.equal(windows.codes.length,2);
assert.equal(windows.clients.length,1);
assert.match(model.deviceMarkup(host),/未安装<.*data-copy-install="linux:test_linux">复制命令<.*<\/td><td>Linux/);
assert.doesNotMatch(model.deviceMarkup(host),/private installed value/);
assert.match(model.deviceMarkup(windows),/Windows<\/td><td>2<\/td>/);
assert.match(model.waitingWorker(windows,windows.codes[0]),/data-copy-authorization="first">复制授权码/);
assert.doesNotMatch(model.deviceMarkup(windows),/复制/);
assert.equal(model.choiceMarkup(windows,"copy"),"");

const [linked]=model.aggregate([{...waiting,controller_id:"wrk_enrolled"}],{});
assert.doesNotMatch(model.deviceMarkup(linked),/复制命令|待安装|未安装/);
assert.match(model.deviceMarkup(linked),/离线/);
assert.match(model.linuxWorkerState({metadata:{worker_scoped:true,provision_state:"provisioning_unknown"}}),/等待 Agent 重试/);
assert.match(model.linuxWorkerState({metadata:{worker_scoped:true,provision_state:"provisioned"}}),/等待 Agent 绑定/);

const installed={...linux,linux:{...linux.linux,controller_id:"wrk_control",controller_online:true}};
assert.match(model.deviceMarkup(installed),/data-device-cleanup="install_linux">清理</);
assert.match(model.deviceMarkup({...installed,linux:{...installed.linux,controller_online:false}}),
  /data-device-cleanup="install_linux" disabled/);
assert.doesNotMatch(winHtml,/data-device-cleanup/);
runtime.__CHAT2API_LINUX_DEVICE_AUTHORITY_V124__={cleaning:new Set(["install_linux"])};
assert.match(model.deviceMarkup(installed),/data-device-cleanup="install_linux" disabled>清理中…/);
runtime.__CHAT2API_LINUX_DEVICE_AUTHORITY_V124__.cleaning.clear();
for(const state of ["scheduled","scheduling","schedule_unknown"]){
  const html=model.deviceMarkup({...installed,linux:{...installed.linux,uninstall_state:state}});
  assert.match(html,/卸载/);
  assert.doesNotMatch(html,/data-device-cleanup|data-device-upgrade|data-add-worker|data-proxy-worker/);
  assert.equal(html.includes("重试卸载"),state==="schedule_unknown");
}
for(const [stage,label] of Object.entries({
  reconciling_orphan_slot:"清理旧 Worker 槽位",retrying_host_provision:"正在重新创建",
  waiting_extension_binding:"等待扩展自动授权",agent_update_required:"请先更新设备 Agent"
})){
  assert.ok(model.linuxWorkerState({metadata:{worker_scoped:true,provision_stage:stage}}).includes(label));
}
const retry=model.linuxWorkerState({metadata:{worker_scoped:true,provision_stage:"retry_wait",provision_last_error:"slot_conflict <test>"}});
assert.match(retry,/slot_conflict &lt;test&gt;/);
assert.match(model.linuxWorkerState({metadata:{provision_state:"deprovisioning"}},{online:true}),/等待主机确认/);
