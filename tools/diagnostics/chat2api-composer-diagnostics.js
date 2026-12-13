(async () => {
  'use strict';
  // One-shot diagnostic. Only runs in a new ChatGPT chat, sends one synthetic prompt.
  const KEY = '__chat2apiComposerDiagnosticRunning__';
  if (window[KEY]) { console.warn('诊断已经运行，请勿重复执行。'); return; }
  if (location.hostname !== 'chatgpt.com' || location.pathname !== '/') {
    alert('请先打开 https://chatgpt.com/ 的全新聊天页面，再执行脚本。'); return;
  }
  window[KEY] = true;
  const START = Date.now();
  const TEST = '这是一次输入框兼容性测试。请仅在聊天中逐行输出数字 1 到 80，每行一个数字，不要调用任何工具，不要添加其他内容。';
  const EDITOR = "[contenteditable='true'][role='textbox'][data-composer-markdown],#prompt-textarea,div[contenteditable='true'].ProseMirror,div[contenteditable='true'][data-lexical-editor='true'],textarea[placeholder],[contenteditable='true'][role='textbox']";
  const FOOTER = "[data-composer-footer-responsive]";
  const SEND = "button[data-testid='send-button'],button[data-composer-send='true'],button[data-composer-send-button],button[aria-label='Send prompt'],button[aria-label='Send message'],button[aria-label='发送提示'],button[aria-label='发送消息'],button[aria-label='发送']";
  const STOP = "button[data-testid='stop-button'],button[data-composer-stop='true'],button[data-composer-stop-button],button[aria-label='Stop generating'],button[aria-label='Stop streaming'],button[aria-label='停止生成'],button[aria-label='停止响应'],button[aria-label='停止']";
  const HIDDEN = "[hidden],[inert],[aria-hidden='true'],[role='dialog'],[aria-modal='true']";
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const elapsed = () => Date.now()-START;
  const normalize = s => String(s??'').replace(/[\u200B-\u200D\uFEFF]/g,'').replace(/\s+/g,' ').trim();
  const visible = el => !!(el?.isConnected && !el.closest(HIDDEN) && el.getClientRects().length && getComputedStyle(el).visibility==='visible' && getComputedStyle(el).display!=='none' && Number(getComputedStyle(el).opacity)>0);
  const uniq = arr => [...new Set(arr)];
  const q = (root, sel) => [...(root?.querySelectorAll(sel)||[])];
  const text = el => normalize(el?.matches('textarea,input') ? el.value : el?.innerText || el?.textContent);
  const enabled = el => visible(el) && !el.disabled && el.getAttribute('aria-disabled')!=='true';
  const stages = ['新聊天空闲输入框','输入文字后、尚未发送','ChatGPT 正在生成回复','ChatGPT 回复完成后'];
  const report = {schema:'chat2api-composer-diagnostics/1',captured_at:new Date().toISOString(),synthetic_prompt:true,privacy:'No cookies, tokens, storage, URLs, conversation text, editor text, or raw HTML. Attribute values are allowlisted/redacted.',stages:[],events:[],errors:[],send_clicks:0};
  const entries = [];
  let cancelled = false, downloaded = false, stageIndex = 0;
  const host = document.createElement('div');
  host.setAttribute('data-chat2api-diagnostic-ui','');
  host.style.cssText='position:fixed;bottom:16px;left:16px;z-index:2147483647;';
  const shadow = host.attachShadow({mode:'open'});
  shadow.innerHTML = `<style>:host{all:initial} .panel{width:310px;max-width:calc(100vw - 40px);box-sizing:border-box;padding:14px;background:#18181b;color:#fafafa;border:1px solid #52525b;border-radius:12px;font:13px/1.5 system-ui,sans-serif;box-shadow:0 5px 24px #0005}h3{margin:0 0 8px;font-size:15px} .step{padding:3px 0;color:#a1a1aa}.active{color:#93c5fd}.done{color:#86efac}.fail{color:#fca5a5}#msg{margin:10px 0;overflow-wrap:anywhere}button{background:#3f3f46;color:white;border:1px solid #71717a;border-radius:6px;padding:5px 9px;cursor:pointer;margin-right:6px}button:disabled{opacity:.45;cursor:default}</style><div class="panel"><h3>chat2api · 输入框诊断</h3><div id="steps"></div><div id="msg" role="status" aria-live="polite"></div><button id="cancel">停止采集并导出</button><button id="export" disabled>重新导出</button><button id="close" disabled>关闭</button></div>`;
  document.documentElement.append(host);
  const ui = id => shadow.getElementById(id);
  function progress(message, failed=false) {
    ui('steps').replaceChildren(...stages.map((s,i)=>{
      const d=document.createElement('div');
      const done=report.stages.some(x=>x.index===i+1);
      d.className='step '+(done?'done':i===stageIndex?(failed?'fail':'active'):'');
      d.textContent=(done?'✓ ':i===stageIndex?(failed?'✗ ':'● '):'○ ')+(i+1)+'. '+s+(i===stageIndex&&!done&&!failed?' 信息获取中…':'');return d;
    }));
    ui('msg').textContent=message;
  }
  function event(name, details={}) {report.events.push({at_ms:elapsed(),name,...details});}
  function locate() {
    const candidates=uniq(q(document,EDITOR)).filter(visible);
    const matched=candidates.filter(el=>el.closest(FOOTER));
    const editors=matched.length?matched:candidates;
    if(editors.length!==1) return {editor:null,footer:null,form:null,candidate_count:candidates.length,ambiguous:editors.length>1};
    const editor=editors[0], form=editor.closest('form');
    const footer=editor.closest(FOOTER)||editor.closest("[data-testid='composer'],[data-testid='composer-container'],form[data-type='unified-composer']")||form;
    return {editor,footer,form,candidate_count:candidates.length,ambiguous:false};
  }
  function controls(loc,selector) {return uniq([...q(loc.footer,selector),...q(loc.form,selector)]).filter(visible);}
  function sendControl(loc) {
    const semantic=controls(loc,SEND).filter(enabled);
    if(semantic.length===1)return {button:semantic[0],strategy:'semantic_send'};
    if(semantic.length>1)return {button:null,strategy:'ambiguous_send'};
    // Conservative fallback: only one actual submit button in the confirmed composer form.
    const submit=loc.form?controls(loc,"button[type='submit']").filter(b=>b.form===loc.form&&enabled(b)&&!b.matches(STOP)&&!b.matches("[data-composer-voice-start],[data-dictation-button],[data-composer-navigation-target]")):[];
    return submit.length===1?{button:submit[0],strategy:'unique_form_submit'}:{button:null,strategy:submit.length?'ambiguous_submit':'not_found'};
  }
  function stopControls(loc) {return uniq([...controls(loc,STOP),...q(document,STOP).filter(visible)]);}
  function assistantMetrics() {
    // Count and length only; never persist message content.
    const nodes=q(document,"[data-message-author-role='assistant']");
    const last=nodes.at(-1);
    return {count:nodes.length,length:last?String(last.innerText||last.textContent||'').length:0,busy:!!last?.closest('[aria-busy="true"]')};
  }
  function pageKind(){return location.pathname==='/'?'new_chat':/\/c\//.test(location.pathname)?'conversation':'other';}
  // Keep only structural evidence. Arbitrary attribute values and all text nodes are omitted.
  const enums=/^(true|false|0|1|idle|active|open|closed|loading|ready|disabled|single-line|multi-line|multiline|responsive|home|default|presentation|textbox|button|group|dialog|menu|listbox|submit|reset|auto|ltr|rtl|off|on|polite|assertive|add-context|reasoning|permissions|high|medium|low|instant|extra-high|send|stop|voice|dictation|start|end)$/i;
  const knownLabel=/^(?:询问\s*ChatGPT|Ask\s*(?:ChatGPT|anything)|Message\s*ChatGPT|发送(?:提示|消息)?|停止(?:生成|响应|回答)?|开始语音|开启语音模式|听写|添加文件等内容|选择 ChatGPT 模型|Send(?: prompt| message)?|Stop(?: generating| streaming| response)?|Start voice(?: mode)?|Voice mode|Dictate|Add photos and files|Attach files|Choose ChatGPT model|Select model)$/i;
  const simpleToken=/^[a-z][a-z0-9_-]{0,63}$/i;
  const semanticTestId=/^(?:[a-z0-9_-]*)(?:composer|prompt|send|stop|voice|dictat|attach|input|submit|model|message|chat|editor|toolbar|button|control)(?:[a-z0-9_-]*)$/i;
  const stableClasses=new Set(['ProseMirror','ProseMirror-trailingBreak','placeholder','contents','hidden','flex','grid','relative','absolute','items-center','justify-end','justify-start','min-w-0','min-h-0','shrink-0']);
  function attrs(el) {
    const out={};
    for(const a of el.attributes||[]) {
      const n=a.name,v=a.value;
      if(n==='id') {if(v==='prompt-textarea')out[n]=v;continue;}
      if(n==='class') {const c=v.split(/\s+/).filter(x=>stableClasses.has(x));if(c.length)out[n]=c.join(' ');continue;}
      if(n==='aria-label'||n==='placeholder'||n==='title'||n==='data-placeholder') {out[n]=knownLabel.test(v)?v:'[redacted]';continue;}
      if(n==='data-testid') {out[n]=simpleToken.test(v)&&semanticTestId.test(v)?v:'[redacted]';continue;}
      if(n.startsWith('data-composer-')||/^(data-dictation-button|data-state|data-empty-paragraph|data-placeholder-is-label|data-virtualkeyboard|data-selected-reasoning-effort|data-rich-text-layout|data-lexical-editor|aria-[a-z-]+|contenteditable|role|type|disabled|hidden|inert|tabindex|dir|spellcheck|translate)$/.test(n)){
        out[n]=v===''?'':enums.test(v)?v:'[redacted]';
      }
    }
    return out;
  }
  function shape(el){
    const style=getComputedStyle(el), rect=el.getBoundingClientRect();
    return {tag:el.tagName.toLowerCase(),attributes:attrs(el),visible:visible(el),display:style.display,visibility:style.visibility,rect:{width:Math.round(rect.width),height:Math.round(rect.height)}};
  }
  function tree(root){
    if(!root)return null;
    let count=0, truncated=false;
    const visit=(el,depth)=>{
      if(++count>900||depth>32){truncated=true;return null;}
      if(/^(SCRIPT|STYLE|LINK|META|IFRAME|IMG|VIDEO|AUDIO|CANVAS|SVG|OBJECT|EMBED)$/i.test(el.tagName))return {tag:el.tagName.toLowerCase(),omitted:true};
      return {...shape(el),children:[...el.children].map(c=>visit(c,depth+1)).filter(Boolean)};
    };
    const result=visit(root,0);return {root:result,node_count:Math.min(count,900),truncated};
  }
  function snapshot(index, evidence){
    const loc=locate(), a=assistantMetrics();
    const ancestor=[];for(let n=loc.editor;n&&ancestor.length<24;n=n.parentElement){ancestor.push(shape(n));if(n===loc.form||n===document.body)break;}
    const allControls=uniq([...q(loc.footer,'button,[role="button"]'),...q(loc.form,'button,[role="button"]'),...stopControls(loc)]).slice(0,100);
    const data={index,name:stages[index-1],at_ms:elapsed(),page_kind:pageKind(),evidence,
      editor_candidate_count:loc.candidate_count,ambiguous:loc.ambiguous,editor:loc.editor?{...shape(loc.editor),empty:!text(loc.editor),character_count:text(loc.editor).length,matches_test_prompt:text(loc.editor)===normalize(TEST)}:null,
      footer:loc.footer?shape(loc.footer):null,form:loc.form?shape(loc.form):null,ancestors:ancestor,
      controls:allControls.map(n=>({...shape(n),enabled:enabled(n),semantic_send:n.matches(SEND),semantic_stop:n.matches(STOP),form_submit:n.matches("button[type='submit']")})),
      send_strategy:sendControl(loc).strategy,stop_count:stopControls(loc).length,assistant:a,
      footer_tree:tree(loc.footer),form_tree:loc.form!==loc.footer?tree(loc.form):null};
    entries.push({name:`0${index}-composer-state.json`,content:JSON.stringify(data,null,2)});
    report.stages.push({index,name:data.name,at_ms:data.at_ms,evidence,page_kind:data.page_kind,editor_present:!!data.editor,editor_empty:data.editor?.empty??null,stop_count:data.stop_count,assistant_count:a.count});
    event('stage_captured',{index});
  }
  async function until(fn,timeout,description,interval=100){
    const deadline=Date.now()+timeout;
    while(Date.now()<deadline){if(cancelled)throw Error('cancelled');const result=fn();if(result)return result;await sleep(interval);}
    throw Error(description);
  }
  function insertPrompt(el){
    if(text(el))throw Error('input_not_empty');
    el.focus();
    if(el.matches('textarea,input')){
      const proto=el.matches('textarea')?HTMLTextAreaElement.prototype:HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto,'value').set.call(el,TEST);
      el.dispatchEvent(new InputEvent('input',{bubbles:true,inputType:'insertText',data:TEST}));
    }else{
      const selection=window.getSelection();const range=document.createRange();range.selectNodeContents(el);range.collapse(true);selection.removeAllRanges();selection.addRange(range);
      // Chromium's editing transaction updates ProseMirror; never assign innerHTML.
      if(!document.execCommand('insertText',false,TEST))throw Error('editor_insert_command_failed');
    }
  }
  // Self-contained ZIP (STORE method), no network or libraries.
  const enc=new TextEncoder();
  const crcTable=Uint32Array.from({length:256},(_,i)=>{let c=i;for(let j=0;j<8;j++)c=(c&1)?0xedb88320^(c>>>1):c>>>1;return c>>>0;});
  function crc32(bytes){let c=0xffffffff;for(const b of bytes)c=crcTable[(c^b)&255]^(c>>>8);return (c^0xffffffff)>>>0;}
  function zip(files){
    const parts=[],central=[];let offset=0,centralLen=0;
    for(const file of files){const name=enc.encode(file.name),data=enc.encode(file.content),crc=crc32(data);
      const local=new Uint8Array(30+name.length),l=new DataView(local.buffer);l.setUint32(0,0x04034b50,true);l.setUint16(4,20,true);l.setUint16(6,0x800,true);l.setUint32(14,crc,true);l.setUint32(18,data.length,true);l.setUint32(22,data.length,true);l.setUint16(26,name.length,true);local.set(name,30);
      const cd=new Uint8Array(46+name.length),c=new DataView(cd.buffer);c.setUint32(0,0x02014b50,true);c.setUint16(4,20,true);c.setUint16(6,20,true);c.setUint16(8,0x800,true);c.setUint32(16,crc,true);c.setUint32(20,data.length,true);c.setUint32(24,data.length,true);c.setUint16(28,name.length,true);c.setUint32(42,offset,true);cd.set(name,46);
      parts.push(local,data);central.push(cd);offset+=local.length+data.length;centralLen+=cd.length;
    }
    const end=new Uint8Array(22),e=new DataView(end.buffer);e.setUint32(0,0x06054b50,true);e.setUint16(8,files.length,true);e.setUint16(10,files.length,true);e.setUint32(12,centralLen,true);e.setUint32(16,offset,true);
    return new Blob([...parts,...central,end],{type:'application/zip'});
  }
  const filename='chat2api-composer-diagnostics-'+new Date(START).toISOString().replace(/[:.]/g,'-')+'.zip';
  function exportZip(){
    const blob=zip([{name:'summary.json',content:JSON.stringify(report,null,2)},...entries]);
    const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=filename;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),60000);downloaded=true;
  }
  ui('cancel').onclick=()=>{cancelled=true;ui('cancel').disabled=true;progress('正在停止诊断，保留已采集证据…');};
  ui('export').onclick=exportZip;ui('close').onclick=()=>host.remove();
  try{
    progress('正在识别新聊天空闲输入框…');
    await until(()=>{const l=locate();return l.editor&&l.footer&&!text(l.editor)&&!stopControls(l).length&&assistantMetrics().count===0;},30000,'idle_composer_not_found_or_not_empty');
    await sleep(650);if(cancelled)throw Error('cancelled');
    const idle=locate();if(!idle.editor||text(idle.editor)||stopControls(idle).length||assistantMetrics().count)throw Error('idle_state_changed');
    snapshot(1,'unique_visible_empty_editor');stageIndex=1;
    progress('正在自动输入测试文字（不会采集聊天内容）…');
    insertPrompt(idle.editor);
    await until(()=>{const l=locate();return l.editor&&text(l.editor)===normalize(TEST);},10000,'test_prompt_not_verified');
    // Wait briefly for React to replace idle voice control with send control.
    let send=await until(()=>{const l=locate(),s=sendControl(l);return l.editor&&text(l.editor)===normalize(TEST)&&s.button?s:null;},10000,'send_control_not_uniquely_identified').catch(err=>{if(cancelled)throw err;event('send_control_unresolved');return null;});
    snapshot(2,send?'test_prompt_verified_and_send_control_ready':'test_prompt_verified_send_control_unresolved');
    if(!send)throw Error('send_control_not_uniquely_identified');
    stageIndex=2;progress('正在发送一次测试消息，等待生成状态…');
    if(cancelled)throw Error('cancelled');
    const before=assistantMetrics();const loc=locate();send=sendControl(loc);
    if(location.pathname!=='/'||!loc.editor||text(loc.editor)!==normalize(TEST)||!send.button||stopControls(loc).length||before.count!==0)throw Error('pre_send_state_changed');
    report.send_clicks=1;event('send_clicked',{strategy:send.strategy});send.button.click();
    let previous=before, generationProof=null;
    await until(()=>{
      const l=locate(),a=assistantMetrics();
      if(stopControls(l).length){generationProof='visible_stop_control';return true;}
      if(a.count>before.count&&a.busy){generationProof='assistant_busy';return true;}
      if(a.count>before.count&&a.count===previous.count&&a.length>previous.length){generationProof='assistant_text_length_increasing_without_stop_control';return true;}
      previous=a;return false;
    },180000,'generation_state_not_observed',80);
    snapshot(3,generationProof);stageIndex=3;progress('生成状态已采集，等待回复完成…');
    let stableSince=0,lastKey='';
    await until(()=>{
      const l=locate(),a=assistantMetrics();
      const key=`${a.count}:${a.length}:${pageKind()}`;
      if(!l.editor||!l.footer||stopControls(l).length||a.busy||a.count<=before.count||!a.length||text(l.editor)||pageKind()!=='conversation'){stableSince=0;lastKey=key;return false;}
      if(key!==lastKey||!stableSince){stableSince=Date.now();lastKey=key;return false;}
      return Date.now()-stableSince>=5000;
    },300000,'completion_state_not_verified',250);
    snapshot(4,'conversation_editor_empty_no_stop_assistant_length_stable_5s');
    report.result='complete';stageIndex=4;progress('四项证据采集完成，正在导出 ZIP…');
  }catch(err){
    report.result=cancelled?'cancelled':'partial';report.errors.push({stage:stageIndex+1,code:typeof err?.message==='string'&&/^[a-z0-9_]+$/i.test(err.message)?err.message:'unexpected_error'});
    try{const l=locate();entries.push({name:'failure-context.json',content:JSON.stringify({stage:stageIndex+1,page_kind:pageKind(),candidate_count:l.candidate_count,footer_tree:tree(l.footer),form_tree:tree(l.form),stop_count:stopControls(l).length},null,2)});}catch{}
    progress('未能完成全部状态，已保留部分证据：'+report.errors.at(-1).code,true);
  }finally{
    report.finished_at=new Date().toISOString();report.elapsed_ms=elapsed();
    ui('cancel').disabled=true;ui('export').disabled=false;ui('close').disabled=false;
    try{exportZip();}catch{ui('msg').textContent+=' 自动导出失败，请点击重新导出。';}
    if(downloaded&&report.result==='complete')progress('全部 4 项完成，ZIP 已触发浏览器下载。');
    else if(downloaded)ui('msg').textContent+=' 已触发部分诊断包下载。';
    window[KEY]=false;
    console.info('[chat2api diagnostic]',{result:report.result,stages:report.stages.length,filename});
  }
})();
