import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync("app/admin_text_model_tasks_v147.js","utf8");
const end=source.lastIndexOf("})();");
assert.ok(end>0);
function fixture(initialActive=false){
  let active=initialActive;
  const requests=[],timeouts=[],intervals=[],windowEvents={},documentEvents={};
  const overview={textContent:"initial"};
  const taskView={classList:{contains:()=>active}};
  const document={
    hidden:false,readyState:"loading",documentElement:{dataset:{adminV17Authenticated:"true"}},
    addEventListener:(name,fn)=>{documentEvents[name]=fn;},
    getElementById(id){
      if(id==="view-text-models")return taskView;
      if(id==="modelTasksV147")return {};
      if(id==="modelOverviewV147")return overview;
      return null;
    },
  };
  const window={chat2apiAdminStartup:true,addEventListener:(name,fn)=>{windowEvents[name]=fn;}};
  const ctx=vm.createContext({
    document,window,AbortController,
    setTimeout:(fn,ms)=>{timeouts.push({fn,ms});return timeouts.length;},
    setInterval:(fn,ms)=>{intervals.push({fn,ms});return intervals.length;},
    api:(path,options)=>new Promise((resolve,reject)=>requests.push({path,options,resolve,reject})),
    alert:message=>{throw Error("unexpected alert: "+message);},
  });
  vm.runInContext(source.slice(0,end)+"globalThis.fixture={start,refresh,act};\n"+source.slice(end),ctx);
  const state=ctx.fixture;
  const tick=()=>intervals.find(item=>item.ms===2500).fn();
  const enter=()=>{active=true;windowEvents.hashchange?.();};
  const leave=()=>{
    documentEvents.click?.({target:{closest:()=>({dataset:{view:"overview"}})}});
    active=false;
    windowEvents.hashchange?.();
  };
  const visibility=hidden=>{document.hidden=hidden;documentEvents.visibilitychange?.();};
  const pair=(index,count)=>{
    requests[index].resolve({data:Array.from({length:count},(_,i)=>({id:"fixture-"+i})),workers:[]});
    requests[index+1].resolve({data:[]});
  };
  state.start();
  timeouts.find(item=>item.ms===30).fn();
  return {...state,requests,overview,tick,enter,leave,visibility,pair};
}
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const tests=[
  async function inactiveStartupAndHiddenPollAreSkipped(){
    const f=fixture(false);
    assert.equal(f.requests.length,0,"initial Overview must not query model-task endpoints");
    f.tick();assert.equal(f.requests.length,0);
    f.enter();
    assert.equal(f.requests.length,2,"entry initiates one immediate pair");
    f.pair(0,2);await flush();
    assert.match(f.overview.textContent,/模型 2 /);
    f.visibility(true);f.tick();
    assert.equal(f.requests.length,2,"hidden active view must not poll");
    f.visibility(false);
    assert.equal(f.requests.length,4,"visible return refreshes immediately");
    f.pair(2,3);await flush();
  },
  async function intervalsJoinAndManualRefreshGetsTrailingSnapshot(){
    const f=fixture(true);
    assert.equal(f.requests.length,2);
    f.tick();f.tick();
    assert.equal(f.requests.length,2,"slow GETs must not stack each interval");
    const explicit=f.refresh(true);
    const duplicate=f.refresh(true);
    assert.equal(f.requests.length,2,"post-mutation refresh queues exactly one trailing pair");
    f.pair(0,1);await flush();
    assert.equal(f.overview.textContent,"initial","pre-mutation snapshot must not repaint");
    assert.equal(f.requests.length,4);
    f.pair(2,5);
    await Promise.all([explicit,duplicate]);
    assert.match(f.overview.textContent,/模型 5 /);
  },
  async function olderResponseCannotOverwritePostMutationState(){
    const f=fixture(true);
    const explicit=f.refresh(true);
    if(f.requests.length===4){
      // Original implementation starts both reads concurrently. Deliver the
      // newer snapshot first and then the old one, proving stale repaint.
      f.pair(2,8);await explicit;
      f.pair(0,1);await flush();
    }else{
      assert.equal(f.requests.length,2);
      f.pair(0,1);await flush();
      assert.equal(f.overview.textContent,"initial");
      f.pair(2,8);await explicit;
    }
    assert.match(f.overview.textContent,/模型 8 /,"older callback cannot regress newer state");
  },
  async function navigatingAwayAbortsOnlyReadsAndOldResultsCannotRepaint(){
    const f=fixture(true);
    const write=f.act("/api/admin/text-model-tasks/sync");
    assert.equal(f.requests[2].options.method,"POST");
    assert.equal(f.requests[2].options.signal,undefined);
    f.leave();
    assert.equal(f.requests[0].options.signal.aborted,true);
    assert.equal(f.requests[1].options.signal.aborted,true);
    f.requests[2].resolve({id:"synthetic"});
    await write;
    assert.equal(f.requests.length,3,"completed write outside view need not start a read");
    f.enter();
    assert.equal(f.requests.length,5);
    f.pair(3,7);await flush();
    // Abort-insensitive synthetic completion models already-queued payloads.
    f.pair(0,1);await flush();
    assert.match(f.overview.textContent,/模型 7 /);
  },
  async function readFailureAbortsSiblingAndAllowsNextPoll(){
    const f=fixture(true);
    f.requests[0].reject(Error("synthetic read failure"));
    await flush();
    assert.equal(f.requests[1].options.signal.aborted,true);
    assert.match(f.overview.textContent,/无法读取模型任务/);
    f.tick();
    assert.equal(f.requests.length,4);
    f.pair(2,4);await flush();
    assert.match(f.overview.textContent,/模型 4 /);
  },
];
let failures=0;
for(const test of tests){
  try{await test();console.log(test.name+": pass");}
  catch(error){failures++;console.error(test.name+": "+error.message);}
}
assert.equal(failures,0);
