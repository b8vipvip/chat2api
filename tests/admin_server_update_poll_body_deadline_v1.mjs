import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const source=readFileSync(process.argv[2]||new URL('../app/admin_server_update_fetch_guard.js',import.meta.url),'utf8');
const path='/api/admin/server-update/status';
const tick=async()=>{for(let i=0;i<12;i++)await Promise.resolve();};
function setup(status=200,hasApi=true){
 const timers=new Map(),calls=[],baseCalls=[],banner={style:{display:'none'},textContent:''};let index=0, reloads=0;
 const nativeFetch=async(input,options)=>{
  let resolve,reject;const body=new Promise((a,b)=>{resolve=a;reject=b;});let readCount=0;
  const response={ok:status>=200&&status<300,status,headers:new Headers({'Content-Type':'application/json'}),text:()=>body,clone:()=>({arrayBuffer:async()=>{readCount++;const value=await body;return new TextEncoder().encode(value).buffer;}})};
  const entry={input,options,response,resolve,reject,get reads(){return readCount;}};calls.push(entry);
  options?.signal?.addEventListener('abort',()=>reject(new DOMException('aborted','AbortError')),{once:true});return response;
 };
 const win={fetch:nativeFetch,location:{href:'https://example.test/admin',origin:'https://example.test',reload(){reloads++;}},setTimeout:(fn,ms)=>{const id=++index;timers.set(id,{fn,ms});return id;},clearTimeout:id=>timers.delete(id)};
 if(hasApi)win.api=async(path,opt)=>{baseCalls.push({path,opt});return {base:true};};
 vm.runInNewContext(source,{window:win,document:{getElementById:()=>banner},URL,AbortController});
 return {win,timers,calls,baseCalls,banner,get reloads(){return reloads;}};
}
const x=setup();let returned=false;const pending=x.win.fetch(path).then(r=>{returned=true;return r;});await tick();
assert.equal(x.calls.length,1);assert.equal(returned,false,'status guard must not settle after headers while body is unfinished');assert.equal(x.timers.size,1,'original 3s deadline must remain active until the response body completes');
assert.equal(x.calls[0].reads,1);assert.equal([...x.timers.values()][0].ms,3000);x.calls[0].resolve('{"status":"running"}');const res=await pending;
assert.equal(res,x.calls[0].response,'preserve the exact original Response and its readable body');assert.equal(await res.text(),'{"status":"running"}');assert.equal(x.timers.size,0);
const stall=setup();const pendingStall=stall.win.api(path);const rejected=assert.rejects(pendingStall,{name:'AbortError'});await tick();assert.equal(stall.timers.size,1);const [id,timer]=[...stall.timers.entries()][0];timer.fn();await rejected;assert.equal(stall.calls[0].options.signal.aborted,true);assert.equal(stall.timers.size,0);
const retry=setup();const p1=retry.win.api(path);const e1=assert.rejects(p1,{name:'AbortError'});await tick();[...retry.timers.values()][0].fn();await e1;
const p2=retry.win.api(path);await tick();retry.calls[1].resolve('{"status":"succeeded"}');assert.equal((await p2).status,'succeeded');assert.equal(retry.calls.length,2);assert.equal(retry.timers.size,0);
const auth=setup(401);const denied=auth.win.api(path);const denyCheck=assert.rejects(denied,e=>e.status===401);await tick();auth.calls[0].resolve('{"detail":"expired"}');await denyCheck;assert.equal(auth.banner.style.display,'');assert.equal(auth.timers.size,1);assert.equal([...auth.timers.values()][0].ms,350);[...auth.timers.values()][0].fn();assert.equal(auth.reloads,1);
const other=setup();assert.equal((await other.win.api('/api/admin/server-update/start',{method:'POST',body:{}})).base,true);assert.equal((await other.win.api(path,{method:'POST',body:{}})).base,true);assert.equal(other.calls.length,0);assert.equal(other.timers.size,0);
const direct=setup();const externalSignal=new AbortController();const preserve=await direct.win.fetch(path,{signal:externalSignal.signal});assert.equal(preserve,direct.calls[0].response);assert.equal(direct.calls[0].options.signal,externalSignal.signal);assert.equal(direct.timers.size,0);direct.calls[0].resolve('{}');
const post=setup();const directPost=await post.win.fetch(path,{method:'POST'});assert.equal(directPost,post.calls[0].response);assert.equal(post.timers.size,0);post.calls[0].resolve('{}');
// Use a real platform Response/ReadableStream (not the mock clone above)
// to exercise the body tee, abort propagation and original metadata/bytes.
function realStream(){
  let streamController,seenSignal;const timers=new Map();let seq=0;
  const win={location:{href:'https://example.test/admin',origin:'https://example.test'},
    fetch:async(_input,options)=>{seenSignal=options.signal;const body=new ReadableStream({start(c){streamController=c;}});seenSignal.addEventListener('abort',()=>streamController.error(new DOMException('aborted','AbortError')),{once:true});return new Response(body,{status:200,headers:{'Content-Type':'application/json','Cache-Control':'private, no-store'}});},
    setTimeout:(fn,ms)=>{const id=++seq;timers.set(id,{fn,ms});return id;},clearTimeout:id=>timers.delete(id)};
  vm.runInNewContext(source,{window:win,document:{getElementById:()=>null},URL,AbortController});
  return {win,timers,get controller(){return streamController;},get signal(){return seenSignal;}};
}
const streamOK=realStream();const streamResult=streamOK.win.fetch(path);await tick();assert.equal(streamOK.timers.size,1);streamOK.controller.enqueue(new TextEncoder().encode('{"status":'));streamOK.controller.enqueue(new TextEncoder().encode('"running"}'));streamOK.controller.close();const original=await streamResult;assert.equal(original.status,200);assert.equal(original.headers.get('Cache-Control'),'private, no-store');assert.equal((await original.json()).status,'running');assert.equal(streamOK.timers.size,0);
const streamStalled=realStream();const waiting=streamStalled.win.fetch(path);const waitingError=assert.rejects(waiting,{name:'AbortError'});await tick();streamStalled.controller.enqueue(new TextEncoder().encode('{"status":'));assert.equal(streamStalled.timers.size,1);[...streamStalled.timers.values()][0].fn();await waitingError;assert.equal(streamStalled.signal.aborted,true);assert.equal(streamStalled.timers.size,0);
console.log('status body deadline: direct, api stall/recovery, auth, untouched caller-signal/mutation, and real ReadableStream cases passed');
