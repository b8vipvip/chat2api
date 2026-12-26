import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync("app/admin_window_manager_v88.js", "utf8");
const end = source.lastIndexOf("})();");
assert.ok(end > 0);
function fixture() {
  let active = true;
  let nextTimer = 0;
  const requests = [];
  const status = {className:"", textContent:""};
  const activeBody = {innerHTML:"", querySelectorAll:()=>[]};
  const document = {
    hidden:false, readyState:"loading", addEventListener(){},
    getElementById(id) {
      if (id === "view-window-manager") return {classList:{contains:()=>active}};
      if (id === "wmTruthStatus") return status;
      if (id === "wmActiveBody") return activeBody;
      return null;
    },
  };
  const ctx = vm.createContext({
    document, AbortController, setTimeout:()=>++nextTimer, clearTimeout(){},
    console:{warn(){}}, fetch:(url, options)=>new Promise(resolve=>requests.push({url,options,resolve})),
  });
  vm.runInContext(source.slice(0,end) + "globalThis.fixture = {state, refresh, stopPolling, capture};\n" + source.slice(end),ctx);
  const payload = n => ({
    truth_revision:90,
    truth:{online_workers:1, verified_workers:1, current_windows:n, standby_windows:n},
    active:[{client_id:"worker",window_no:n,window_id:n,device_name:"Synthetic",status:"ready",worker_online:true,live_verified:true}],
    closed:[], workers:[],
  });
  const success = (i,n)=>requests[i].resolve({ok:true,json:async()=>payload(n)});
  return {...ctx.fixture, document, requests, status, activeBody, success, setActive:v=>{active=v;}};
}
const tests = [
  async function failedRefreshMarksCachedProof() {
    const f=fixture();
    const first=f.refresh(true);
    f.success(0,2);
    await first;
    assert.match(f.status.textContent,/实时物理核验/);
    assert.match(f.activeBody.innerHTML,/data-capture/);
    const failure=f.refresh(false);
    f.requests[1].resolve({ok:false,status:503});
    await failure;
    assert.match(f.status.textContent,/刷新失败.*未核验/);
    assert.match(f.activeBody.innerHTML,/Synthetic/);
    assert.doesNotMatch(f.activeBody.innerHTML,/data-capture/);
    await f.capture({client_id:"worker",window_id:2});
    assert.equal(f.requests.length,2,"stale snapshot cannot initiate live capture");
    const recovered=f.refresh(false);
    f.success(2,2);
    await recovered;
    assert.match(f.status.textContent,/实时物理核验/);
    assert.match(f.activeBody.innerHTML,/data-capture/);
  },
  async function leavingViewInvalidatesOldResponseAndDoesNotBlockNew() {
    const f=fixture();
    const old=f.refresh(true);
    f.stopPolling();
    f.setActive(false);
    f.setActive(true);
    const current=f.refresh(true);
    assert.equal(f.requests.length,2,"re-entering must not join aborted old refresh");
    assert.equal(f.requests[0].options.signal.aborted,true);
    f.success(1,7);
    await current;
    // Synthetic completion deliberately ignores abort to model an already
    // queued response/body callback, not a platform cancellation guarantee.
    f.success(0,3);
    await old;
    assert.equal(f.state.truth.current_windows,7);
    assert.match(f.status.textContent,/当前打开窗口 7 个/);
  },
  async function backgroundVisibilitySuppressesObsoleteRefresh() {
    const f=fixture();
    const old=f.refresh(true);
    f.document.hidden=true;
    f.stopPolling();
    assert.equal(await Promise.race([f.refresh(true), new Promise(resolve=>setImmediate(()=>resolve("blocked")))]),null);
    f.document.hidden=false;
    const current=f.refresh(true);
    f.success(1,5);
    await current;
    f.success(0,2);
    await old;
    assert.equal(f.state.truth.current_windows,5);
  },
];
let failed=0;
for (const test of tests) {
  try { await test(); console.log(test.name+": pass"); }
  catch(error) { failed++; console.error(test.name+": "+error.message); }
}
assert.equal(failed,0);
