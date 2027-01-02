import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const source=readFileSync(process.argv[2] || new URL('../app/chat_client_v1.js',import.meta.url),'utf8');
const archived=process.env.CHAT2API_TEST_FALLBACK_ARCHIVE ? JSON.parse(process.env.CHAT2API_TEST_FALLBACK_ARCHIVE) : null;
const errorArchive=process.env.CHAT2API_TEST_EXPLICIT_ERROR_ARCHIVE ? JSON.parse(process.env.CHAT2API_TEST_EXPLICIT_ERROR_ARCHIVE) : null;
const rid=archived?.request_id || errorArchive?.request_id || 'req_0123456789abcdef0123456789abcdef';
const fallback=archived?.fallback_text || 'Chat2API 服务暂时无法完成本次请求。';
const partial=archived?.partial_text || '```python\nprint("代码验收-478")\n```';
const terminal={request_id:rid,terminal:true,status:'stalled',partial_text_unverified:true,partial_text:partial,fallback_text_available:true,fallback_text:fallback};
const exactFrame='data: '+JSON.stringify({choices:[{finish_reason:'stop',delta:{}}],chat2api:{request_id:rid,fallback:{server_generated:true}}});
const extract=(a,b)=>{const start=source.indexOf(a),end=source.indexOf(b,start+1);assert(start>=0&&end>start);return source.slice(start,end);};
const base=extract('  class StreamResponseError','  function recoveryStatusLabel');
const plugin=extract('  function pluginSelectionStorageKey(','  function setPluginSelected(');
const selection=extract('  function selectAvailableTextModel(','  async function loadModels(');
const replies=extract('  function replyVariantGroups(','  function retryUserForMessage(');
const send=extract('  async function sendMessage','  async function loadWebChatSession');
const guard=extract('  function ownsFailedRecoveryPreview(','  function rememberFailedRecoveryPreview(');
function setup(payload,scenario={}) {
 const conversation={id:'conv-a',messages:[]}, notices=[], calls=[], previews=[];
 let saves=0, renders=0;
 const saved=[], rendered=[];
 const node={classList:{add(){},remove(){}},focus(){},setAttribute(){}};
 const state={voiceActive:false,webChatKeyId:'key-a',webChatScopes:['chat','models'],user:{user_id:'user-a'},storageKey:'scope-a',conversations:[conversation],selectedModel:'model',models:[{id:'model',capabilities:['text']}],pendingImages:[],pendingImagesConversationId:'',pendingFiles:[],pendingFilesConversationId:''};
 if(scenario.missingCollection)delete state.conversations;
 const frames=[scenario.initialFrame??`data: ${JSON.stringify({choices:[{delta:{content:fallback}}]})}`, scenario.frame??exactFrame, 'data: [DONE]'];
 const body=new ReadableStream({start(c){c.enqueue(new TextEncoder().encode(frames.join('\r\n\r\n')+'\r\n\r\n'));c.close();}});
 const cx={state,currentConversation:()=>conversation,window:{Chat2APIStreamRecoveryV1:{createRequestId:()=>rid}},apiJson:async()=>({user:{user_id:'user-a'}}),
  fetch:async(url,opts)=>{calls.push({url,method:opts?.method,credentials:opts?.credentials,cache:opts?.cache});if(url.endsWith('/completions'))return {ok:true,body};assert.equal(url,`/api/user/chat/requests/${rid}/recovery`);if(scenario.mutate)scenario.mutate(state,conversation);if(scenario.throwFetch)throw Error('offline');return {ok:scenario.ok!==false,json:async()=>{if(scenario.late)await new Promise(resolve=>setImmediate(resolve));return payload;}};},
  appendDelta:(msg,delta)=>{if(typeof delta==='string')msg.content+=delta;},limitAssistantText:x=>String(x),
  streamNativeContent:()=>Promise.resolve(),makeRecoveryController:()=>null,selectedKeyId:()=> 'key-a',selectedKeyHasScope:()=>true,uploadPendingImages:async()=>{},uploadPendingFiles:async()=>{},renderPendingImages(){},renderPendingFiles(){},setConnection(){},recordClientDiagnostic(){},flushClientDiagnostics:async()=>{},recoverPendingMessage:async()=>{throw Error('should not replay or dispatch')},id:()=>String(conversation.messages.length),toast:m=>notices.push(m),$:()=>node,autoTitle(){},saveHistory(){saves++;saved.push({...conversation.messages.at(-1)})},resizeComposer(){},renderAll(){},renderMessages(){renders++;rendered.push({...conversation.messages.at(-1)})},rememberFailedRecoveryPreview:(_c,msg,p,owner,scope)=>{previews.push({request:msg.requestId,owner,scope,partial:p.partial_text});return scenario.noPreview!==true;},AbortController,TextDecoder,setTimeout,clearTimeout};
 return {conversation,state,calls,previews,notices,cx,run:async()=>{const fn=vm.runInNewContext(base+plugin+selection+replies+guard+send+'\nsendMessage',cx);await fn('question');await new Promise(resolve=>setImmediate(resolve));await new Promise(resolve=>setImmediate(resolve));return {message:conversation.messages.at(-1),saves,renders,saved,rendered};}};
}
const good=setup(terminal);const pass=await good.run();
assert.equal(pass.message.pending,false);assert.equal(pass.message.recoveryStatus,'stalled','server fallback must reconcile canonical archived stall, not display generic error');
assert.equal(pass.message.content,fallback);assert.equal(good.calls.length,2);assert.deepEqual(good.calls[1],{url:`/api/user/chat/requests/${rid}/recovery`,method:'GET',credentials:'same-origin',cache:'no-store'});
assert.deepEqual(good.previews,[{request:rid,owner:'user-a',scope:'scope-a',partial}]);
for(const status of ['error','cancelled']){const item=setup({...terminal,status});const r=await item.run();assert.equal(r.message.recoveryStatus,status);assert.equal(item.previews.length,1);assert.equal(item.calls.length,2);}
for(const [name,change,scenario] of [
 ['wrong request',{request_id:'req_other'},{}],['not terminal',{terminal:false},{}],['completed must not overwrite fallback',{status:'completed',response_text:'unproven'},{}],['unknown status',{status:'else'},{}],['http denial',{}, {ok:false}],['offline',{}, {throwFetch:true}],['owner changed',{}, {mutate:s=>{s.user={user_id:'different'}}}],['scope changed',{}, {mutate:s=>{s.storageKey='scope-b'}}],['message deleted',{}, {mutate:(_s,c)=>{c.messages.pop()}}],['identity changed',{}, {mutate:(_s,c)=>{c.messages.at(-1).requestId='req_new'}}],
]){const item=setup({...terminal,...change},scenario);const r=await item.run();assert.equal(item.calls.length,2,name);assert.equal(item.previews.length,0,name);if(name!=='message deleted'){assert.equal(r.message.pending,false,name);assert.equal(r.message.recoveryStatus,'error',name);assert.equal(r.message.content,fallback,name);}}
for(const [name,frame] of [['wrong request fallback',exactFrame.replace(rid,'req_other')],['no marker',`data: ${JSON.stringify({choices:[{finish_reason:'stop',delta:{}}]})}`]]){const item=setup(terminal,{frame});const r=await item.run();assert.equal(item.calls.length,1,name);assert.equal(item.previews.length,0,name);assert.equal(r.message.pending,false,name);}
const missing=setup(terminal,{missingCollection:true});const missingResult=await missing.run();assert.equal(missing.calls.length,1,'uninitialized collection must not query the archive');assert.equal(missing.previews.length,0);assert.equal(missingResult.message.recoveryStatus,'error');
console.log('fallback exact-owner canonical status and 13 negative paths passed');

// The original SSE [DONE] is delivered after the durable failure. A later
// same-request GET can be the only source of accurate start/end times, even
// when the status and fallback were already visible and preview storage fails.
const start='2027-01-02T10:00:00.000+08:00', finish='2027-01-02T10:00:37.000+08:00';
const timed=archived || {...terminal,status:'error',started_at:start,finished_at:finish};
assert.equal(timed.started_at,start);assert.equal(timed.finished_at,finish);
const delayed=setup(timed,{late:true,noPreview:true});
const result=await delayed.run();
assert.equal(result.message.pending,false);
assert.equal(result.message.recoveryStatus,timed.status);
assert.equal(result.message.content,fallback);
assert.equal(result.message.startedAt,start,'same-owner fallback GET must restore durable start');
assert.equal(result.message.finishedAt,finish,'same-owner fallback GET must restore durable finish');
assert.equal(Date.parse(result.message.finishedAt)-Date.parse(result.message.startedAt),37000);
assert.equal(result.saved.at(-1).startedAt,start,'timing-only reconciliation must persist');
assert.equal(result.saved.at(-1).finishedAt,finish);
assert.equal(result.rendered.at(-1).startedAt,start,'timing-only reconciliation must render');
assert.equal(result.rendered.at(-1).finishedAt,finish);
assert.equal(delayed.calls.length,2);
for(const [name, fields, mutate] of [
 ['invalid timing',{started_at:'bad',finished_at:'bad'},null],
 ['wrong owner',{},s=>{s.user={user_id:'different'}}],
 ['different request',{request_id:'req_different'},null],
 ['newer terminal status',{},(_s,c)=>{c.messages.at(-1).recoveryStatus='cancelled'}],
]){
 const item=setup({...timed,...fields},{late:true,noPreview:true,mutate});
 const r=await item.run();
 assert.notEqual(r.message.startedAt,start,name);
 assert.notEqual(r.message.finishedAt,finish,name);
}
const tool=setup(timed,{late:true,noPreview:true,mutate:(_s,c)=>{
 const m=c.messages.at(-1);m.startedAt='2027-01-02T09:59:50.000+08:00';m.toolEvents=[{callId:'tool-a'}];
}});
const toolResult=await tool.run();
assert.equal(toolResult.message.startedAt,'2027-01-02T09:59:50.000+08:00','preserve plugin/tool start');
assert.equal(toolResult.message.finishedAt,finish);
console.log('fallback durable timing, timing-only persistence/render and guarded controls passed');

// The owned server persists a media_storage_error as error before emitting
// an explicit SSE error envelope (no fallback stop marker). That failure
// still has same-owner recoverable provisional Worker text in the journal.
const explicit={initialFrame:'data: '+JSON.stringify({choices:[{delta:{role:'assistant'}}]}),
 frame:'data: '+JSON.stringify({error:{type:'media_storage_error',message:'fixture archive failure'}}),late:true};
const failedArchive=errorArchive || {...terminal,status:'error',started_at:start,finished_at:finish,
 response_text_available:false,fallback_text_available:false,fallback_text:''};
assert.equal(failedArchive.terminal,true);
assert.equal(failedArchive.status,'error');
assert.equal(failedArchive.response_text_available,false);
assert.equal(failedArchive.fallback_text_available,false);
const failed=setup(failedArchive,explicit);
const failure=await failed.run();
assert.equal(failed.calls.length,2,'explicit SSE error must query the same submitted request once');
assert.deepEqual(failed.calls.map(c=>c.method),['POST','GET']);
assert.equal(failed.calls[1].url,`/api/user/chat/requests/${rid}/recovery`);
assert.equal(failed.calls[1].credentials,'same-origin');
assert.equal(failed.calls[1].cache,'no-store');
assert.equal(failure.message.pending,false);
assert.equal(failure.message.recoveryStatus,'error');
assert.equal(failure.message.content,'本次请求暂时未能完成。你的消息已保留，请稍后重试；无需切换 API Key 或 Worker。');
assert.equal(failure.message.startedAt,failedArchive.started_at);
assert.equal(failure.message.finishedAt,failedArchive.finished_at);
assert.deepEqual(failed.previews,[{request:rid,owner:'user-a',scope:'scope-a',partial:failedArchive.partial_text}]);
assert.equal(failure.saved.at(-1).content,failure.message.content);
assert.ok(!failure.message.content.includes(failedArchive.partial_text),'unverified Worker text is stored independently, never appended to the system notice');
for(const [name,change,scenario] of [
 ['wrong request',{request_id:'req_other'},{}],
 ['nonterminal',{terminal:false},{}],
 ['completed is not a failed record',{status:'completed',response_text:'not this failure'},{}],
 ['owner changed',{}, {mutate:s=>s.user={user_id:'different'}}],
 ['scope changed',{}, {mutate:s=>s.storageKey='scope-b'}],
 ['changed message',{}, {mutate:(_s,c)=>c.messages.at(-1).requestId='req_new'}],
 ['http denial',{}, {ok:false}],
 ['network error',{}, {throwFetch:true}],
]){
 const item=setup({...failedArchive,...change},{...explicit,...scenario});
 const r=await item.run();assert.equal(item.calls.length,2,name);
 assert.equal(item.previews.length,0,name);
 assert.equal(r.message.recoveryStatus,'error',name);
 assert.equal(r.message.content,failure.message.content,name);
 assert.notEqual(r.message.startedAt,failedArchive.started_at,name);
}
console.log('explicit SSE error exact owner archive and 8 negative controls passed');
