import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync("app/admin_window_manager_v88.js", "utf8");
const end = source.lastIndexOf("})();");
assert.ok(end > 0);
function fixture({authorize=true, startupSnapshot=null}={}) {
  let active = true;
  let nextTimer = 0;
  const requests = [];
  const status = {className:"", textContent:""};
  const activeBody = {innerHTML:"", querySelectorAll:()=>[]};
  const closedBody = {innerHTML:"", querySelectorAll:()=>[]};
  const handlers = {};
  const button = {hidden:false,disabled:false,dataset:{view:"window-manager"},classList:{toggle(){}}};
  const view = {id:"view-window-manager",classList:{contains:()=>active,toggle:(_name,value)=>{active=value;}}};
  const dialog = {open:false,close(){this.open=false;},showModal(){this.open=true;}};
  const image = {src:"",removeAttribute(name){if(name==="src")this.src="";}};
  const location = {hash:"#window-manager"};
  const admin = username => ({authenticated:true,role:"super_admin",username});
  const window = {
    addEventListener(name,callback){handlers[name]=callback;},
    ...(startupSnapshot ? {chat2apiAdminSessionSnapshot:()=>startupSnapshot} : {}),
  };
  const document = {
    hidden:false, readyState:"loading", addEventListener(){},
    querySelector(selector) {
      if(selector===".nav") return {querySelector:()=>button};
      if(selector===".content") return {};
      if(selector==='.nav button[data-view="window-manager"]') return button;
      return null;
    },
    querySelectorAll(selector) {return selector===".view" ? [view] : [button];},
    getElementById(id) {
      if (id === "view-window-manager") return view;
      if (id === "wmTruthStatus") return status;
      if (id === "wmActiveBody") return activeBody;
      if (id === "wmClosedBody") return closedBody;
      if (id === "wmScreenshotDialog") return dialog;
      if (id === "wmScreenshotImage") return image;
      return null;
    },
  };
  const ctx = vm.createContext({
    document, window, location, AbortController, setTimeout:()=>++nextTimer, clearTimeout(){},
    console:{warn(){}}, fetch:(url, options)=>new Promise(resolve=>requests.push({url,options,resolve})),
  });
  vm.runInContext(source.slice(0,end) + "globalThis.fixture = {state, refresh, stopPolling, capture, start, viewScreenshot};\n" + source.slice(end),ctx);
  const emitSession = session => handlers["chat2api-admin-session-changed"]?.({detail:session});
  if (authorize) emitSession(admin("fixture-admin"));
  const payload = n => ({
    truth_revision:90,
    truth:{online_workers:1, verified_workers:1, current_windows:n, standby_windows:n},
    active:[{client_id:"worker",window_no:n,window_id:n,device_name:"Synthetic",status:"ready",worker_online:true,live_verified:true}],
    closed:[], workers:[],
  });
  const success = (i,n)=>requests[i].resolve({ok:true,json:async()=>payload(n)});
  return {...ctx.fixture, document, requests, status, activeBody, closedBody, success, button, dialog, image,
    emitSession, admin, setActive:v=>{active=v;}};

}
const tests = [
  async function controlPlaneSessionReplayOnlyReturnsExistingIdentityFields() {
    const control = fs.readFileSync("app/admin_control_plane_admin_v1.js", "utf8");
    const start = control.indexOf("window.chat2apiAdminSessionSnapshot =");
    const end = control.indexOf("window.__CHAT2API_CONTROL_PLANE_ADMIN_V1_READY__",start);
    assert.ok(start >= 0 && end > start,"control-plane replay must exist");
    const original = {authenticated:true,role:"super_admin",username:"fixture",session_token:"private-fixture"};
    const context = {window:{},adminSession:original};
    vm.runInNewContext(control.slice(start,end),context);
    assert.deepEqual(JSON.parse(JSON.stringify(context.window.chat2apiAdminSessionSnapshot())),
      {authenticated:true,role:"super_admin",username:"fixture"});
    context.adminSession = null;
    assert.deepEqual(JSON.parse(JSON.stringify(context.window.chat2apiAdminSessionSnapshot())),
      {authenticated:false,role:"",username:""});
  },
  async function unauthenticatedHashDoesNotPollBeforeSession() {
    const f=fixture({authorize:false});
    f.start();
    assert.equal(f.requests.length,0,"direct hash must not poll before verified root session");
    assert.equal(f.button.disabled,true);
    await f.refresh(true);
    assert.equal(f.requests.length,0);
    f.emitSession({authenticated:true,role:"support",username:"delegated"});
    await f.refresh(true);
    assert.equal(f.requests.length,0,"delegated role must not request root view");
    f.emitSession(f.admin("fixture-root"));
    assert.equal(f.button.disabled,false);
    assert.equal(f.requests.length,1,"confirmed root session resumes desired view");
    f.success(0,2);
    await f.state.refreshPromise;
    assert.match(f.status.textContent,/实时物理核验/);
  },
  async function lateAssetReplaysResolvedSessionAndLogoutClearsSnapshots() {
    const f=fixture({authorize:false,startupSnapshot:{authenticated:true,role:"super_admin",username:"first"}});
    f.start();
    assert.equal(f.requests.length,1);
    f.success(0,2);
    await f.state.refreshPromise;
    f.viewScreenshot({screenshot_data_url:"data:image/png;base64,fixture"});
    assert.equal(f.dialog.open,true);
    const old=f.refresh(true);
    f.emitSession({authenticated:false});
    assert.equal(f.requests[1].options.signal.aborted,true);
    assert.equal(f.state.active.length,0);
    assert.equal(f.dialog.open,false);
    assert.equal(f.image.src,"");
    assert.doesNotMatch(f.activeBody.innerHTML,/Synthetic/);
    assert.match(f.status.textContent,/请登录/);
    f.emitSession(f.admin("second"));
    const current=f.state.refreshPromise;
    f.success(2,7);
    await current;
    f.success(1,3);
    await old;
    assert.equal(f.state.truth.current_windows,7,"old user's late response cannot repaint new session");
  },
  async function serverAuthorizationFailureSuspendsPollingAndClearsCache() {
    const f=fixture({authorize:false});
    f.start();
    f.emitSession(f.admin("root"));
    f.success(0,2);
    await f.state.refreshPromise;
    const denied=f.refresh(false);
    f.requests[1].resolve({ok:false,status:401});
    await denied;
    assert.equal(f.state.active.length,0);
    assert.match(f.status.textContent,/请登录/);
    await f.refresh(true);
    assert.equal(f.requests.length,2,"401 must not keep polling until another session event");
    f.emitSession(f.admin("root"));
    assert.equal(f.requests.length,3);
    f.success(2,4);
    await f.state.refreshPromise;
    assert.match(f.status.textContent,/实时物理核验/);
  },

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
