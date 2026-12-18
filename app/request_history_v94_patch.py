from __future__ import annotations

import re
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import Response
from fastapi.routing import APIRoute

from . import admin as admin_module
from .response_history_media_v188 import history_safe_response_text
from .playground_request_evidence_v207 import request_test_index, playground_link


PATCH_ID = "admin-request-single-owner-v94"
CONVERSATION_PATCH_ID = "admin-request-conversation-v97"
ASSET_COMPILER_REVISION = "request-history-served-asset-no-operation-column-v99"

# Request History has one browser-side renderer. Historical admin assets are
# compiled once on the server before delivery so they can keep unrelated
# features without retaining any request-table ownership. There is deliberately
# no browser MutationObserver, repair loop, fallback renderer, or competing
# onclick owner for this table.
_BASE_HEADER = (
    '<thead><tr><th>时间</th><th>类型</th><th>状态</th><th>Key</th><th>模型</th>'
    '<th>附件</th><th>首包</th><th>总耗时</th><th>Token</th></tr></thead>'
    '<tbody id="rqBody"></tbody>'
)
_FINAL_HEADER = (
    '<thead><tr><th>时间（北京时间）</th><th>请求ID</th><th>类型</th><th>状态</th><th>Key</th>'
    '<th>模式</th><th>设备标识</th><th>模型</th><th>附件</th><th>首包</th><th>总耗时</th><th>Token</th>'
    '<th>对话</th><th>日志</th></tr></thead><tbody id="rqBody"></tbody>'
)

_BASE_REQUEST_VIEW_OPEN = '<section class="view" id="view-requests"><div class="split">'
_FINAL_REQUEST_VIEW_OPEN = '<section class="view" id="view-requests"><div>'
_BASE_REQUEST_DETAIL_PANEL = (
    '<div class="panel detail"><h3>请求详情</h3>'
    '<div id="rqDetail" class="muted">点击记录查看诊断。</div></div>'
)
_BASE_REQUEST_DETAIL_RE = re.compile(
    r"async function requestDetail\(id\)\{.*?\}\s*window\.requestDetail=requestDetail;"
    r"\s*\$\('rqBody'\)\?\.addEventListener\('click',event=>\{.*?\}\);",
    re.DOTALL,
)

_BASE_LOADER_RE = re.compile(
    r"async function loadRequests\(\)\{.*?\}\s*\$\('rqGo'\)\.onclick=loadRequests;",
    re.DOTALL,
)

_FINAL_LOADER = r'''function requestHistoryText(value, fallback='-'){
  if(value===null||value===undefined||value==='')return fallback;
  return String(value);
}
function requestHistoryCell(tr,value,className=''){
  const td=document.createElement('td');
  if(className)td.className=className;
  td.textContent=requestHistoryText(value);
  tr.appendChild(td);
  return td;
}
function requestHistoryStatusCell(tr,value,stage='',diagnostics={}){
  const td=document.createElement('td'),span=document.createElement('span');
  const text=requestHistoryText(value);
  span.className='pill '+(text==='completed'?'ok':(['error','timeout','stalled','cancelled'].includes(text)?'bad':(['running','queued','paused','recovering'].includes(text)?'warn':'')));
  const labels={queued:'排队中',running:'运行中',paused:'已暂停',recovering:'恢复中',completed:'已完成',error:'失败',cancelled:'已取消',stalled:'停滞',timeout:'超时'};
  span.textContent=labels[text]||text;
  if(text==='paused')span.title='API 输出交付已暂停；Worker 仍会继续生成并缓存事件';
  if(text==='timeout'&&diagnostics?.admin_request_timeout===true)span.title='请求连续运行超过15分钟，系统已自动取消并标记为超时';
  if(text==='queued')span.title=stage==='waiting-capacity'?'已选中 Worker，正在等待容量释放':'正在选择可用 Worker';
  td.appendChild(span);
  if(text==='completed' && (diagnostics?.api_stream_closed_before_delivery===true
      ||diagnostics?.api_delivery_state==='disconnected')){
    const warning=document.createElement('small');
    warning.textContent=' · HTTP连接断开';warning.className='warn';
    const transport=diagnostics?.api_stream_transport_truth||{};
    const gap=transport?.http_disconnect_last_body_gap_ms ??
      (Number.isFinite(transport?.http_disconnect_ms)&&Number.isFinite(transport?.asgi_last_body_ms)
        ?Math.max(0,transport.http_disconnect_ms-transport.asgi_last_body_ms):null);
    warning.title='Worker 已完成，但原始 HTTP/SSE 未交付最终 DONE。'
      +(gap!==null?'断连距离上次服务器成功发送 '+gap+'ms。':'')
      +' 无法仅根据服务端日志判断是浏览器、代理还是网络主动关闭。';
    td.appendChild(warning);
  }
  tr.appendChild(td);return td;
}
function requestHistoryButton(tr,label,title,handler,enabled=true){
  const td=document.createElement('td');
  if(enabled){
    const button=document.createElement('button');
    button.type='button';button.className='action';button.textContent=label;button.title=title;
    button.addEventListener('click',event=>{event.preventDefault();event.stopPropagation();handler();});
    td.appendChild(button);
  }else td.textContent='-';
  tr.appendChild(td);return td;
}
let requestHistoryCopyMenu=null;
async function requestHistoryCopyFullId(requestId,label='完整请求 ID'){
  let copied=false;
  if(navigator.clipboard?.writeText && window.isSecureContext){
    try{await navigator.clipboard.writeText(requestId);copied=true;}catch(_){}
  }
  if(!copied){
    const input=document.createElement('textarea');
    input.value=requestId;input.readOnly=true;
    input.style.cssText='position:fixed;left:-9999px;top:0;opacity:0';
    document.body.appendChild(input);input.focus();input.select();
    try{copied=Boolean(document.execCommand('copy'));}catch(_){}
    input.remove();
  }
  status(copied?label+' 已复制：'+requestId:'复制失败，请手动复制 '+label,copied?'ok':'bad');
}
function requestHistoryCloseCopyMenu(){
  requestHistoryCopyMenu?.remove();
  requestHistoryCopyMenu=null;
}
function requestHistoryValidNativeUrl(raw){
  const value=String(raw||'').trim();
  return /^https:\/\/(?:chatgpt\.com|www\.chatgpt\.com|chat\.openai\.com)\/c\/[A-Za-z0-9-]{12,90}\/?$/.test(value) ? value : '';
}
async function requestHistoryCopyNativeUrl(requestId,known){
  let url=requestHistoryValidNativeUrl(known);
  if(!url){
    try{
      // List rows may omit diagnostics; fetch the authenticated request detail
      // rather than guessing a historical ChatGPT URL from its request ID.
      const record=await api('/api/admin/requests/'+encodeURIComponent(requestId));
      url=requestHistoryValidNativeUrl(
        record?.diagnostics?.native_chatgpt_conversation_url ||
        record?.native_chatgpt_conversation_url);
    }catch(error){
      status('无法读取原生聊天地址：'+String(error?.message||error),'bad');return;
    }
  }
  if(!url){status('此请求没有保存可验证的原生 ChatGPT /c/ 聊天地址','bad');return;}
  await requestHistoryCopyFullId(url,'原生 ChatGPT 地址');
}
function requestHistoryContextCopy(event,requestId,knownNativeUrl=''){
  if(!requestId)return;
  event.preventDefault();event.stopPropagation();
  requestHistoryCloseCopyMenu();
  const box=document.createElement('div');
  box.style.cssText='position:fixed;z-index:2147483640;display:grid;gap:3px;padding:5px;border:1px solid #557ca6;background:#152741;border-radius:7px;box-shadow:0 5px 20px #0006';
  box.style.left=Math.max(4,Math.min(event.clientX,innerWidth-218))+'px';
  box.style.top=Math.max(4,Math.min(event.clientY,innerHeight-95))+'px';
  const action=(label,fn)=>{
    const button=document.createElement('button');
    button.type='button';button.className='action';button.textContent=label;
    button.style.cssText='text-align:left;white-space:nowrap;cursor:pointer';
    button.addEventListener('click',async e=>{
      e.preventDefault();e.stopPropagation();requestHistoryCloseCopyMenu();
      await fn();
    });
    box.appendChild(button);
  };
  action('复制完整请求 ID',()=>requestHistoryCopyFullId(requestId));
  action('复制原生 ChatGPT 地址',()=>requestHistoryCopyNativeUrl(requestId,knownNativeUrl));
  document.body.appendChild(box);requestHistoryCopyMenu=box;
}
document.addEventListener('click',event=>{
  if(requestHistoryCopyMenu&&!requestHistoryCopyMenu.contains(event.target))requestHistoryCloseCopyMenu();
});
document.addEventListener('keydown',event=>{
  if(event.key==='Escape')requestHistoryCloseCopyMenu();
});
async function requestHistoryDownload(path,fallbackName){
  if(!key())throw new Error('请先连接管理员 CHAT2API_API_KEY');
  const response=await fetch(path,{headers:{Authorization:`Bearer ${key()}`},cache:'no-store'});
  if(!response.ok){
    let message=`HTTP ${response.status}`;
    try{const data=await response.json();message=data.detail||data.error||message;}catch(_){}
    throw new Error(message);
  }
  const blob=await response.blob();
  const disposition=response.headers.get('content-disposition')||'';
  const matched=disposition.match(/filename="?([^";]+)"?/i);
  const url=URL.createObjectURL(blob),anchor=document.createElement('a');
  anchor.href=url;anchor.download=matched?.[1]||fallbackName;document.body.appendChild(anchor);anchor.click();anchor.remove();
  setTimeout(()=>URL.revokeObjectURL(url),3000);
}
let requestHistoryMediaUrls=[];
let requestHistoryMediaSequence=0;
function requestHistoryRevokeMedia(){
  for(const url of requestHistoryMediaUrls)URL.revokeObjectURL(url);
  requestHistoryMediaUrls=[];
}
function requestHistoryEnsureConversationModal(){
  if(document.getElementById('requestConversationModal'))return;
  const wrap=document.createElement('div');
  wrap.id='requestConversationModal';
  wrap.style.cssText='display:none;position:fixed;inset:0;z-index:99999;background:rgba(0,0,0,.58);align-items:center;justify-content:center;padding:24px';
  wrap.innerHTML=`
    <div class="card" style="width:min(1100px,95vw);max-height:90vh;display:flex;flex-direction:column;gap:12px;overflow:hidden">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:12px"><h3 style="margin:0">请求对话</h3><button id="requestConversationClose" class="secondary" type="button">关闭</button></div>
      <div id="requestConversationMeta" class="muted"></div>
      <div style="overflow:auto;display:grid;gap:12px;padding-right:2px">
        <div><div style="font-weight:700;margin-bottom:6px">提示词</div><pre id="requestConversationPrompt" style="margin:0;white-space:pre-wrap;word-break:break-word;max-height:34vh;overflow:auto;padding:12px;border:1px solid var(--line);border-radius:8px;background:var(--panel2)"></pre></div>
        <div><div style="font-weight:700;margin-bottom:6px">生成回复（文字与图片）</div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:0 0 8px">
          <button type="button" class="action" id="requestConversationMarkdownMode">API 交付正文</button>
          <button type="button" class="action" id="requestConversationNativeMode" disabled>原生结构预览</button>
          <span class="muted" id="requestConversationNativeStatus" style="font-size:12px">原生结构快照尚未检查</span>
        </div>
        <div id="requestConversationNative" style="display:none;white-space:normal;overflow:auto;max-height:40vh;padding:12px;border:1px solid var(--line);border-radius:8px;background:var(--panel2)"></div>
        <div id="requestConversationReply" style="white-space:pre-wrap;word-break:break-word;max-height:40vh;overflow:auto;padding:12px;border:1px solid var(--line);border-radius:8px;background:var(--panel2)"></div><div id="requestConversationFileStatus" class="muted" style="margin-top:8px;font-size:12px"></div><div id="requestConversationMedia" style="display:flex;flex-wrap:wrap;gap:12px;margin-top:10px"></div></div>
      </div>
    </div>`;
  document.body.appendChild(wrap);
  document.getElementById('requestConversationClose').onclick=()=>{requestHistoryMediaSequence++;requestHistoryRevokeMedia();wrap.style.display='none';};
  wrap.addEventListener('click',event=>{if(event.target===wrap){requestHistoryMediaSequence++;requestHistoryRevokeMedia();wrap.style.display='none';}});
}
// The canonical OpenAI-compatible reply is Markdown; the authenticated
// native sidecar is a separate optional layout preview, NOT the API body.
// This renderer creates safe DOM nodes only. Never insert upstream HTML.
const requestHistoryNativeTags=new Set(
  'div p span strong em h1 h2 h3 h4 ul ol li blockquote pre code a table caption thead tbody tr td th figure figcaption img hr br svg g path line rect circle ellipse polyline polygon text tspan defs clippath math semantics mrow mi mo mn msub mfrac mtext mover munder munderover msup msubsup msqrt mroot'.split(' ')
);
const requestHistoryNativeMathTags=new Set(
  'math semantics mrow mi mo mn msub mfrac mtext mover munder munderover msup msubsup msqrt mroot'.split(' ')
);
const requestHistoryNativeSvgTags=new Set(
  'svg g path line rect circle ellipse polyline polygon text tspan defs clippath'.split(' ')
);
const requestHistoryNativeSvgAttrs=new Set(
  'viewBox width height preserveAspectRatio x y dx dy x1 x2 y1 y2 cx cy r rx ry d points transform fill stroke stroke-width stroke-linecap stroke-linejoin stroke-dasharray opacity fill-opacity stroke-opacity text-anchor dominant-baseline font-size font-weight id clip-path'.split(' ')
);
const requestHistoryNativeStyles=new Set(
  'display flexDirection flexWrap justifyContent alignItems objectFit textAlign fontWeight whiteSpace wordBreak overflowWrap verticalAlign textDecorationLine borderStyle alignSelf justifySelf gap rowGap columnGap padding marginTop marginBottom marginLeft marginRight width minWidth maxWidth height minHeight maxHeight borderRadius borderWidth letterSpacing fontSize lineHeight color backgroundColor borderColor gridTemplateColumns boxSizing borderCollapse borderSpacing'.split(' ')
);
function requestHistoryOwnedImageUrl(value){
  try{
    const url=new URL(String(value||''),location.href);
    if(url.origin!==location.origin||url.username||url.password||url.search||url.hash)return '';
    if(!/^\/api\/media\/med_[A-Za-z0-9]+\/[A-Za-z0-9_-]+(?:\/(?:thumbnail|original))?$/.test(url.pathname))return '';
    return url.href;
  }catch(_){return '';}
}
function requestHistoryNativeNode(value,assets,budget,depth=0,svgScope=null,parentTag=null){
  if(!value||typeof value!=='object'||depth>64||++budget.count>30000
      ||!requestHistoryNativeTags.has(value.tag)
      ||(value.tag==='caption'&&parentTag!=='table'))throw new Error('原生快照结构无效');
  const isSvg=requestHistoryNativeSvgTags.has(value.tag);
  if(svgScope&&!isSvg)throw new Error('SVG 子节点必须是安全矢量标签');
  if(isSvg&&value.tag!=='svg'&&!svgScope)throw new Error('SVG 图形缺少受限根节点');
  let scope=svgScope;
  if(value.tag==='svg'){
    budget.svgSerial=(budget.svgSerial||0)+1;
    // Every preview SVG gets a locally scoped ID namespace. Clipping paths
    // can refer only to this same chart; no document-global ID collisions.
    scope='chat2api-native-v1-'+Date.now().toString(36)+'-'+budget.svgSerial+'-';
  }
  const node=requestHistoryNativeMathTags.has(value.tag)
    ?document.createElementNS('http://www.w3.org/1998/Math/MathML',value.tag)
    :isSvg
      ?document.createElementNS('http://www.w3.org/2000/svg',
        value.tag==='clippath'?'clipPath':value.tag)
      // Keep link labels inspectable without making snapshot URLs actionable.
      :document.createElement(value.tag==='a'?'span':value.tag);
  // Inert table geometry only: native server already validated the exact
  // integer range. Repeat the guard here for admin preview defense-in-depth.
  if(value.tag==='td'||value.tag==='th'){
    if(Number.isInteger(value.col_span)&&value.col_span>=2&&value.col_span<=256)
      node.colSpan=value.col_span;
    if(Number.isInteger(value.row_span)&&value.row_span>=0&&value.row_span<=256
        &&value.row_span!==1)node.rowSpan=value.row_span;
  }
  if(value.attrs!==undefined){
    if(!isSvg||!value.attrs||typeof value.attrs!=='object'
        ||Object.keys(value.attrs).length>24)throw new Error('SVG 属性不安全');
    for(const [key,raw] of Object.entries(value.attrs)){
      if(!requestHistoryNativeSvgAttrs.has(key)||typeof raw!=='string'
          ||raw.length>16000||/[;{}<>]/.test(raw)
          ||/https?:|javascript:|data:|blob:|@import/i.test(raw))
        throw new Error('SVG 属性不安全');
      const val=key==='id'?scope+raw:
        key==='clip-path'?
          (String(raw).match(/^url\(#([A-Za-z_][A-Za-z0-9_-]{0,80})\)$/)
            ?'url(#'+scope+raw.match(/^url\(#([A-Za-z_][A-Za-z0-9_-]{0,80})\)$/)[1]+')'
            :'')
          :raw;
      if(!val)throw new Error('SVG 属性不安全');
      node.setAttribute(key,val);
    }
  }
  // Images must follow the same validated, bounded style tree as text/cards.
  // The old early return silently discarded original objectFit, borderRadius,
  // width, grid layout and spacing, even for hash-verified image assets.
  const style=value.style||{};
  for(const [key,raw] of Object.entries(style)){
    if(!requestHistoryNativeStyles.has(key)||typeof raw!=='string'
        ||raw.length>120||/url\s*\(|var\s*\(|[;{}<>]/i.test(raw))continue;
    node.style[key]=raw;
  }
  if(value.tag==='img'){
    const index=value.media_index;
    if(!Number.isInteger(index)||index<0||index>=assets.length||index>=40)
      throw new Error('原生图片索引无效');
    const owned=assets[index];
    // An unverified position is an inert placeholder, NEVER a guess based
    // on archive ordinal, dimensions or another image in the request.
    if(!owned){
      const missing=document.createElement('span');
      missing.textContent='原生图片 '+(index+1)+'：字节身份未验证（未插入图片）';
      missing.style.display='block';
      missing.style.padding='8px 10px';
      missing.style.border='1px dashed #9aa8b8';
      missing.style.borderRadius='6px';
      return missing;
    }
    node.src=owned;node.alt='原生回复 SHA256 已匹配归档图片';node.loading='lazy';
    if(!style.maxWidth)node.style.maxWidth='100%';
    if(!style.height)node.style.height='auto';
    return node;
  }
  if(typeof value.text==='string')node.textContent=value.text;
  const children=Array.isArray(value.children)?value.children:[];
  if(children.length>8192)throw new Error('原生快照子节点超限');
  for(const child of children)node.appendChild(requestHistoryNativeNode(child,assets,budget,depth+1,scope,value.tag));
  return node;
}
async function requestHistoryLoadNativePreview(requestId,row,sequence){
  const preview=document.getElementById('requestConversationNative');
  const status=document.getElementById('requestConversationNativeStatus');
  const nativeButton=document.getElementById('requestConversationNativeMode');
  preview.replaceChildren();nativeButton.disabled=true;
  // Screenshot tools must not confuse the previous request's DOM with the
  // newly selected request. Clear all witness markers before async loading.
  preview.removeAttribute('data-chat2api-native-render-request-id');
  preview.removeAttribute('data-chat2api-native-render-finality');
  preview.removeAttribute('data-chat2api-native-media-sha-verified');
  status.textContent='正在确认原生结构快照…';
  try{
    const data=await api('/api/admin/requests/'+encodeURIComponent(requestId)+'/native-content');
    if(sequence!==requestHistoryMediaSequence)return;
    const snapshot=data?.snapshot;
    const summary=data?.layout_summary||{};
    const media=Array.isArray(row?.response_media)?row.response_media.slice(0,40):[];
    const assets=media.map(item=>requestHistoryOwnedImageUrl(item?.owned_url||item?.url));
    const candidate=data?.image_asset_candidates;
    const comparison=data?.capture_comparison||{};
    // A prior good incremental DOM ACK is not a final reply ACK. Keep the
    // stale revision inspectable for admins, but explicitly label it as
    // forensic-only and default back to the canonical Markdown.
    const finality=data?.snapshot_finality;
    const imageCount=Number(summary.images);
    // Zero-image structured replies remain useful even when the request also
    // archived unrelated rasters. Do not inject those unbound media into the
    // reply or mislabel their position as a verified image mapping.
    const noNativeImages=Number.isInteger(imageCount)&&imageCount===0;
    const hashProof=candidate?.status==='verified-sha256'
      ||candidate?.status==='verified-sha256-partial';
    const candidatesWellFormed=hashProof
      && Array.isArray(candidate.indices) && candidate.indices.length===imageCount
      && candidate.indices.every(i=>i===null
        ||Number.isInteger(i)&&i>=0&&i<assets.length)
      && (candidate.status!=='verified-sha256'
        ||candidate.indices.every(i=>i!==null));
    // Only exact SHA256 proof can display a raster. Missing/unproven
    // positions remain visible placeholders in their original DOM order.
    const previewAssets=noNativeImages?[]:(
      candidatesWellFormed
        ?candidate.indices.map(i=>i===null?null:assets[i]||null)
        :Array(imageCount).fill(null));
    const verifiedCount=previewAssets.filter(Boolean).length;
    if(!snapshot?.root||snapshot.version!==1||!Number.isInteger(imageCount)
        ||imageCount<0||imageCount>40||previewAssets.length!==imageCount
        ||(hashProof&&!candidatesWellFormed))
      throw new Error('原生图片验证数据无效，已拒绝不可信映射');
    const tree=requestHistoryNativeNode(snapshot.root,previewAssets,{count:0});
    preview.appendChild(tree);
    // CDP captures may only witness a real verified-final same-request
    // renderer. DOM attributes contain no user text, file bytes or token.
    if(finality==='verified-final' && /^req_(?:[a-f0-9]{32}|[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})$/.test(requestId)) {
      preview.setAttribute('data-chat2api-native-render-request-id',requestId);
      preview.setAttribute('data-chat2api-native-render-finality',finality);
      preview.setAttribute('data-chat2api-native-media-sha-verified',
        !media.length || (candidate?.status==='verified-sha256'
          && verifiedCount===imageCount && imageCount===media.length) ? 'true':'false');
    }
    nativeButton.disabled=false;
    status.textContent=(finality==='rejected-final'
      ?'警告：最终原生捕获失败或快照版本不符。当前为旧增量诊断快照，不能作为最终回复交付；请以标准文字回复为准。'
      :finality==='unverified-final'
        ?'注意：旧版本缺少最终快照确认标记，只能作为未核实的结构参考。'
        :finality==='live-provisional'
          ?'请求仍在执行：当前为非最终增量预览。':'')
      +'已取得原生结构预览（'+summary.nodes+' 节点 / '
      +summary.images+' 图片 / '+summary.grid+' Grid）。'
      +(noNativeImages
        ?(media.length?'原生回复没有已绑定图片；'+media.length+' 张另行归档的媒体不会插入原生布局。':'原生回复没有需映射的图片。')
        :('图片 SHA256 已验证 '+verifiedCount+'/'+imageCount
          +'；未验证图片保留原位置提示，绝不按顺序或尺寸替换。'))
      +(comparison.status==='possible-large-image-capture-gap'
        ?'独立 DOM 探针记录 '+comparison.private_images_displayed_large
          +' 张至少 40×40 的可见图片，正式原生结构仅 '+comparison.native_images
          +' 张，存在 '+comparison.possible_missing_large_images
          +' 张潜在捕获缺口；需结合采集时点与原始字节 SHA256 核实。'
        :comparison.status==='only-small-decorative-private-images'
          ?'独立 DOM 中仅有 '+comparison.private_images_small
            +' 个小于 40×40 的装饰性图片节点，不能据此判定正式原生结构漏图。'
          :comparison.status==='private-capture-incomplete'
            ?'独立 DOM 证据不完整，无法对图片节点差异作可信判定。':'')
      +(Number(data?.visual_gaps?.unsupported_graphics||0)>0
        ?'检测到 '+Number(data.visual_gaps.unsupported_graphics)
          +' 处未支持图形（包括 '+Number(data.visual_gaps.canvas_omitted||0)
          +' 个 Canvas），此预览明确不完整。':'')
      +'结构捕获完成不等于像素级 1:1 验收。';
  }catch(error){
    if(sequence===requestHistoryMediaSequence){
      status.textContent='原生结构预览不可用：'+String(error?.message||error);
      nativeButton.disabled=true;
    }
  }
}
// Archive state belongs to the deferred file queue, not the request terminal.
// A completed response may still contain independently processing downloads.
function requestHistoryGeneratedFileStatusLabel(files){
  if(!files.length)return '本次请求未记录生成文件。';
  const inProgress=files.filter(f=>f?.status==='processing'||f?.status==='pending').length;
  const ready=files.filter(f=>f?.status==='ready').length;
  const failed=files.filter(f=>f?.status==='failed'||f?.status==='unavailable').length;
  const unknown=Math.max(0,files.length-inProgress-ready-failed);
  return '文件实时状态：'+ready+' 已就绪 / '+inProgress+' 处理中 / '
    +failed+' 失败或不可用'+(unknown?' / '+unknown+' 状态未知':'')
    +'。附件链接存在不代表字节已就绪。';
}
async function requestHistoryMonitorGeneratedFiles(requestId,initialFiles,sequence){
  const label=document.getElementById('requestConversationFileStatus');
  const modal=document.getElementById('requestConversationModal');
  let files=initialFiles;
  let errors=0;
  // At most one monitor per open dialog. Closing or opening another request
  // invalidates its sequence; a bounded 4-second poll never owns chat terminal.
  for(let attempt=0;attempt<45;attempt++){
    if(sequence!==requestHistoryMediaSequence||modal?.style.display==='none')return;
    label.textContent=requestHistoryGeneratedFileStatusLabel(files);
    if(!files.some(f=>f?.status==='pending'||f?.status==='processing'))return;
    await new Promise(resolve=>setTimeout(resolve,4000));
    if(sequence!==requestHistoryMediaSequence||modal?.style.display==='none')return;
    try{
      const row=await api('/api/admin/requests/'+encodeURIComponent(requestId));
      if(sequence!==requestHistoryMediaSequence||modal?.style.display==='none')return;
      if(row?.response_generated_files_live_checked!==true)throw new Error('Live status unavailable');
      files=Array.isArray(row.response_generated_files)?row.response_generated_files:[];
      errors=0;
    }catch(_){
      if(++errors>=3){
        label.textContent=requestHistoryGeneratedFileStatusLabel(files)
          +'实时状态连续检查失败；重新打开对话可重试。';
        return;
      }
    }
  }
  if(sequence===requestHistoryMediaSequence&&modal?.style.display!=='none')
    label.textContent=requestHistoryGeneratedFileStatusLabel(files)
      +'已停止自动轮询；重新打开对话可继续查询。';
}
async function requestHistoryShowConversation(requestId){
  requestHistoryEnsureConversationModal();
  const modal=document.getElementById('requestConversationModal');
  const meta=document.getElementById('requestConversationMeta');
  const prompt=document.getElementById('requestConversationPrompt');
  const reply=document.getElementById('requestConversationReply');
  const media=document.getElementById('requestConversationMedia');
  const nativePreview=document.getElementById('requestConversationNative');
  const markdownButton=document.getElementById('requestConversationMarkdownMode');
  const nativeButton=document.getElementById('requestConversationNativeMode');
  markdownButton.onclick=()=>{reply.style.display='block';nativePreview.style.display='none';};
  nativeButton.onclick=()=>{if(nativeButton.disabled)return;reply.style.display='none';nativePreview.style.display='block';};
  nativePreview.replaceChildren();nativePreview.style.display='none';reply.style.display='block';
  nativeButton.disabled=true;
  document.getElementById('requestConversationNativeStatus').textContent='等待结构检查…';

  const sequence=++requestHistoryMediaSequence;
  requestHistoryRevokeMedia();
  media.replaceChildren();
  const shortId=requestId?requestId.slice(-4):'-';
  meta.textContent=`请求 …${shortId} · 正在加载…`;
  prompt.textContent='';reply.textContent='';modal.style.display='flex';
  try{
    const row=await api(`/api/admin/requests/${encodeURIComponent(requestId)}`);
    const promptText=requestHistoryText(row?.final_prompt,'');
    const replyText=requestHistoryText(row?.response_text,'');
    prompt.textContent=promptText||'该请求没有保存提示词。旧请求或关闭“保存最终提示词”的请求不会包含此内容。';
    const actualReply=replyText||'该请求没有保存文字回复。若是图片生成请求，请查看下方生成图片。';
    const rich=globalThis.__CHAT2API_PLAYGROUND_CHAT_V69__;
    if(typeof rich?.renderMarkdown==='function')reply.innerHTML=rich.renderMarkdown(actualReply);
    else reply.textContent=actualReply;
    const refs=Array.isArray(row?.response_media)?row.response_media.slice(0,40):[];
    void requestHistoryLoadNativePreview(requestId,row,sequence);
    const files=Array.isArray(row?.response_generated_files)?row.response_generated_files:[];
    void requestHistoryMonitorGeneratedFiles(requestId,files,sequence);
    meta.textContent=`请求 …${shortId} · 提示词 ${Number(row?.final_prompt_chars??promptText.length)} 字符 · 回复 ${Number(row?.completion_chars??replyText.length)} 字符 · 已归档图片 ${refs.length} 张`;
    const proof=row?.diagnostics||{};
    if(proof.response_terminal_source==='verified-request-media-dom-v176'
        && proof.network_stream_terminal_proof!==true){
      meta.textContent+=' · 尚无可靠网络完整终态证明；completed 不等于原生内容验收通过';
    }
    for(const item of refs){
      if(sequence!==requestHistoryMediaSequence)return;
      const fileId=String(item?.file_id||'');
      let imageUrl=requestHistoryOwnedImageUrl(item?.owned_url||item?.url);
      try{
        if(/^file_[A-Za-z0-9]{8,60}$/.test(fileId)){
          const res=await fetch('/api/admin/requests/'+encodeURIComponent(requestId)
            +'/media/'+encodeURIComponent(fileId),{
              headers:{Authorization:'Bearer '+key()},cache:'no-store'
            });
          if(!res.ok)throw new Error('HTTP '+res.status);
          const blob=await res.blob();
          if(!['image/png','image/jpeg','image/webp','image/gif'].includes(blob.type)
              ||blob.size>20*1024*1024)throw new Error('不支持的图片格式或大小');
          if(sequence!==requestHistoryMediaSequence)return;
          imageUrl=URL.createObjectURL(blob);requestHistoryMediaUrls.push(imageUrl);
        }
        if(!imageUrl)throw new Error('该归档图片没有可用的安全地址');
        const img=document.createElement('img');
        img.src=imageUrl;img.alt='已归档图片';img.loading='lazy';
        img.style.cssText='display:block;max-width:min(100%,260px);max-height:260px;object-fit:contain;border:1px solid var(--line);border-radius:10px';
        const holder=document.createElement('div');holder.appendChild(img);
        media.appendChild(holder);
      }catch(error){
        if(sequence!==requestHistoryMediaSequence)return;
        const warning=document.createElement('span');warning.className='muted';
        warning.textContent='图片归档读取失败：'+String(error?.message||error);
        media.appendChild(warning);
      }
    }
  }catch(error){
    prompt.textContent=`加载失败：${String(error?.message||error)}`;
    reply.textContent='';meta.textContent=`请求 …${shortId}`;
  }
}
window.showRequestConversationV97=requestHistoryShowConversation;
// The UI and API use the SAME unambiguous instant. When the pasted value
// carries no offset, interpret it in the request-history's Beijing timezone,
// NOT in the browser's OS zone (admins often work through remote desktops).
function requestHistoryParseExportSince(value){
  const source=String(value||'').trim();
  const m=/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,3}))?)?\s*(Z|[+-]\d{2}:?\d{2})?$/i.exec(source);
  if(!m)return null;
  const year=Number(m[1]),month=Number(m[2]),day=Number(m[3]);
  const hour=Number(m[4]),minute=Number(m[5]),second=Number(m[6]||0);
  const ms=Number((m[7]||'').padEnd(3,'0')||0);
  if(year<100||month<1||month>12||day<1||day>31||hour>23||minute>59||second>59)return null;
  const wall=new Date(Date.UTC(year,month-1,day,hour,minute,second,ms));
  if(wall.getUTCFullYear()!==year||wall.getUTCMonth()+1!==month||
      wall.getUTCDate()!==day||wall.getUTCHours()!==hour||
      wall.getUTCMinutes()!==minute||wall.getUTCSeconds()!==second)return null;
  const zone=m[8]||'';
  let offsetMinutes=480;
  if(zone.toUpperCase()==='Z')offsetMinutes=0;
  else if(zone){
    const sign=zone[0]==='+'?1:-1;
    const digits=zone.slice(1).replace(':','');
    const hh=Number(digits.slice(0,2)),mm=Number(digits.slice(2,4));
    if(hh>14||mm>59||(hh===14&&mm!==0))return null;
    offsetMinutes=sign*(hh*60+mm);
  }
  const instant=new Date(wall.getTime()-offsetMinutes*60000);
  if(!Number.isFinite(instant.getTime()))return null;
  return {iso:instant.toISOString(),assumedBeijing:!zone};
}
function requestHistoryFilterParams(){
  const query=new URLSearchParams();
  const rawInput=document.getElementById('rqSearch')?.value.trim()||'';
  const state=document.getElementById('rqStatus')?.value||'';
  const source=document.getElementById('rqSource')?.value||'';
  const executionMode=document.getElementById('rqExecutionMode')?.value||'';
  // One input covers request / trace / client / key / error and model.
  // Model-looking strings use the dedicated model predicate; all other
  // strings use server-side q (which also searches actual/served model).
  const explicitModel=rawInput.match(/^model\s*:\s*(.+)$/i);
  const input=explicitModel?explicitModel[1].trim():rawInput.replace(/^(?:request|client|error)\s*:\s*/i,'');
  const isModel=Boolean(explicitModel)||/^(?:gpt|o[1-9]|claude|gemini|deepseek|qwen|kimi|llama|mistral|glm|doubao)(?:[-_.][a-z0-9._-]+)?$/i.test(input);
  if(input)query.set(isModel?'model':'q',input);
  if(state)query.set('status',state);
  if(source)query.set('source',source);
  if(executionMode)query.set('execution_mode',executionMode);
  if(document.getElementById('rqBatchExportCurrentVersion')?.checked)
    query.set('current_version_only','true');
  const raw=document.getElementById('rqBatchExportSince')?.value.trim()||'';
  const instant=raw?requestHistoryParseExportSince(raw):null;
  if(instant)query.set('since',instant.iso);
  return query;
}
function requestHistoryEnsureControls(){
  requestHistoryEnsureConversationModal();
  const section=document.getElementById('view-requests'),toolbar=section?.querySelector('.toolbar');
  if(toolbar&&!document.getElementById('rqSource')){
    const select=document.createElement('select');
    select.id='rqSource';select.setAttribute('aria-label','请求来源');
    for(const [value,label] of [['','全部来源'],['playground','测试场'],['external','外部']]){
      const option=document.createElement('option');option.value=value;
      option.textContent=label;select.appendChild(option);
    }
    const state=document.getElementById('rqStatus');
    state?.insertAdjacentElement('afterend',select);
  }
  if(toolbar&&!document.getElementById('rqExecutionMode')){
    const select=document.createElement('select');
    select.id='rqExecutionMode';
    select.setAttribute('aria-label','运行模式');
    for(const [value,label] of [
      ['','全部模式'],['mode1','Mode 1'],['mode2','Mode 2'],['unknown','未知'],
    ]){
      const option=document.createElement('option');option.value=value;
      option.textContent=label;select.appendChild(option);
    }
    const source=document.getElementById('rqSource');
    if(source)source.insertAdjacentElement('afterend',select);
    else document.getElementById('rqStatus')?.insertAdjacentElement('afterend',select);
  }
  if(toolbar&&!document.getElementById('rqBatchExportLogs')){
    const group=document.createElement('div');
    group.id='rqBatchExportLogs';
    group.style.cssText='display:inline-flex;align-items:center;gap:7px;flex-wrap:wrap';
    const since=document.createElement('input');
    since.id='rqBatchExportSince';
    since.type='text';
    since.placeholder='2026-10-29 10:39:31';
    since.autocomplete='off';
    since.setAttribute('aria-label','请求日志导出起始时间');
    since.title='可粘贴 2026-10-29 10:39:31 或 2026-10-29T11:28:29+08:00；不带时区按北京时间 UTC+08:00';
    since.style.cssText='width:258px;max-width:calc(100vw - 48px);box-sizing:border-box;padding:7px 8px;font-variant-numeric:tabular-nums';
    const versionLabel=document.createElement('label');
    versionLabel.style.cssText='display:inline-flex;align-items:center;gap:5px;cursor:pointer;white-space:nowrap';
    // Keep the input focusable and pasteable. The calendar is an explicit
    // button; clicking text never opens the picker or steals Ctrl+V focus.
    const timeBox=document.createElement('span');
    timeBox.style.cssText='position:relative;display:inline-flex;align-items:center';
    const picker=document.createElement('input');
    picker.type='datetime-local';picker.step='1';
    picker.setAttribute('aria-label','选择起始日期和时间（北京时间）');
    picker.title='选择北京时间；也可直接在左侧输入框粘贴带时区的时间';
    picker.style.cssText='position:absolute;right:2px;bottom:2px;width:28px;height:28px;opacity:0;pointer-events:none';
    const openPicker=()=>{
      const parsed=requestHistoryParseExportSince(since.value);
      if(parsed){
        const beijing=new Date(Date.parse(parsed.iso)+8*3600000);
        picker.value=beijing.toISOString().slice(0,19);
      }
      try{picker.showPicker?.();}catch(_){}
    };
    const calendar=document.createElement('button');
    calendar.type='button';calendar.textContent='📅';
    calendar.title='选择北京时间日期时间；左侧输入框可自由粘贴时间';
    calendar.setAttribute('aria-label','打开起始时间日历');
    calendar.style.cssText='margin-left:4px;padding:6px 8px;cursor:pointer';
    calendar.addEventListener('click',openPicker);
    picker.addEventListener('change',()=>{
      if(picker.value){
        since.value=picker.value.replace('T',' ');
        since.dispatchEvent(new Event('input',{bubbles:true}));
      }
    });
    timeBox.append(since,calendar,picker);
    const versionOnly=document.createElement('input');
    versionOnly.id='rqBatchExportCurrentVersion';
    versionOnly.type='checkbox';
    versionOnly.checked=false;
    versionOnly.style.cssText='width:16px;height:16px;min-width:16px;padding:0;margin:0;cursor:pointer;accent-color:var(--accent)';
    versionOnly.setAttribute('aria-label','自动筛选并仅导出当前版本请求日志');
    versionOnly.addEventListener('change',()=>{void loadRequests();});
    versionOnly.title='按当前容器实际运行代码的 Git SHA 筛选；正式版本号相同但 SHA 不同的请求不混合';
    versionLabel.title=versionOnly.title;
    versionLabel.append(versionOnly,document.createTextNode('当前版本（Git SHA）'));
    // Time and version are independent intersecting predicates. Never disable
    // a provided time merely because the version checkbox is checked.
    const button=document.createElement('button');button.type='button';
    button.className='action';button.textContent='合并打包导出请求日志';
    button.title='只导出列表筛选条件命中的全部留存请求：统一搜索、状态、请求来源、时间及当前版本 Git SHA';
    button.addEventListener('click',async()=>{
      const hasTime=Boolean(since.value.trim());
      const parsed=hasTime?requestHistoryParseExportSince(since.value):null;
      if(hasTime && !parsed){
        status('请输入有效起始时间，例如 2026-10-29 10:39:31 或 2026-10-29T11:28:29+08:00','bad');
        since.focus();return;
      }
      const query=requestHistoryFilterParams();
      if(parsed)query.set('since',parsed.iso);
      button.disabled=true;const oldLabel=button.textContent;button.textContent='正在打包…';
      try{
        // A ZIP must correspond to the last successful table filter. If an
        // input changed since the last filter, reapply it before exporting.
        if(requestHistoryAppliedFilterQuery!==query.toString()){
          const loaded=await loadRequests();
          if(!loaded)throw new Error('当前筛选未成功应用，已停止导出');
        }
        if(requestHistoryAppliedFilterQuery!==query.toString())
          throw new Error('筛选条件在导出时已变化，请重新筛选');
        if(requestHistoryAppliedFilterTotal<1)
          throw new Error('当前筛选结果为空，没有可导出的请求日志');
        status('正在打包筛选命中的请求日志（共 '+requestHistoryAppliedFilterTotal+' 条，本次最多500条）…');
        await requestHistoryDownload(
          '/api/admin/requests/logs/batch?'+requestHistoryAppliedFilterQuery+
          (requestHistorySnapshot?'&archive_snapshot='+encodeURIComponent(requestHistorySnapshot):''),
          'chat2api-request-logs-filtered.zip');
        status('仅包含当前筛选结果的日志 ZIP 已下载','ok');
      }catch(error){status(String(error?.message||error),'bad');}
      finally{button.disabled=false;button.textContent=oldLabel;}
    });
    // Keep one filter button, immediately after the time box.
    const filterButton=document.getElementById('rqGo');
    group.append(versionLabel,timeBox);
    if(filterButton)group.appendChild(filterButton);
    group.appendChild(button);
    toolbar.appendChild(group);
  }
  if(section&&!section.querySelector('[data-request-history-diagnostic-hint]')){
    const hint=document.createElement('div');hint.dataset.requestHistoryDiagnosticHint='1';hint.className='footer';
    hint.textContent='统一搜索自动识别 request / client / error / model；来源可选测试场或外部；运行模式可选 Mode 1 / Mode 2 / 未知。「当前版本」按实际 Git SHA 筛选；搜索、状态、来源、运行模式、起始时间和版本取交集。ZIP 仅打包筛选命中的留存请求（最多500条）；分享前请脱敏。';
    section.appendChild(hint);
  }
}
let requestHistoryLatestLoad=0;
let requestHistoryPage=0;
let requestHistoryPageSize=100;
let requestHistoryPageFilter='';
let requestHistorySnapshot='';
function requestHistoryRenderPager(total){
  const body=$('rqBody');const table=body?.closest('table');if(!table)return;
  let pager=document.getElementById('rqPager');
  if(!pager){pager=document.createElement('div');pager.id='rqPager';pager.style.cssText='display:flex;align-items:center;justify-content:flex-end;gap:10px;flex-wrap:wrap;padding:10px 0';table.parentElement.insertAdjacentElement('afterend',pager);}
  pager.replaceChildren();const pages=Math.max(1,Math.ceil(total/requestHistoryPageSize));
  const label=document.createElement('span');label.className='muted';label.textContent=`共 ${total} 条 · 第 ${requestHistoryPage+1} / ${pages} 页`;
  const button=(text,page,disabled)=>{const el=document.createElement('button');el.type='button';el.className='action';el.textContent=text;el.disabled=disabled;el.onclick=()=>{requestHistoryPage=page;void loadRequests();};return el;};
  const size=document.createElement('select');size.setAttribute('aria-label','每页条数');for(const n of [50,100,200]){const option=document.createElement('option');option.value=String(n);option.textContent=`${n} 条/页`;size.appendChild(option);}size.value=String(requestHistoryPageSize);size.onchange=()=>{requestHistoryPageSize=Number(size.value);requestHistoryPage=0;void loadRequests();};
  pager.append(label,size,button('首页',0,requestHistoryPage===0),button('上一页',requestHistoryPage-1,requestHistoryPage===0),button('下一页',requestHistoryPage+1,requestHistoryPage+1>=pages),button('末页',pages-1,requestHistoryPage+1>=pages));
}
let requestHistoryAppliedFilterQuery=null;
let requestHistoryAppliedFilterTotal=0;
async function loadRequests(){
  if(arguments[0]){requestHistoryPage=0;requestHistorySnapshot='';}
  const sequence=++requestHistoryLatestLoad;
  requestHistoryAppliedFilterQuery=null;
  requestHistoryAppliedFilterTotal=0;
  const body=$('rqBody');
  if(!body)return false;
  requestHistoryEnsureControls();
  // Queue and operator-controlled states are persisted and filterable.
  const statusFilter=$('rqStatus');
  if(statusFilter){
    for(const [value,label] of [['queued','排队中'],['running','运行中'],['paused','已暂停'],['recovering','恢复中'],['completed','已完成'],['error','失败'],['cancelled','已取消'],['stalled','停滞'],['timeout','超时']]){
      if(!Array.from(statusFilter.options).some(option=>option.value===value)){
        const option=document.createElement('option');option.value=value;option.textContent=label;
        statusFilter.appendChild(option);
      }
    }
  }
  const qs=requestHistoryFilterParams();
  const timeText=document.getElementById('rqBatchExportSince')?.value.trim()||'';
  const parsed=timeText?requestHistoryParseExportSince(timeText):null;
  if(timeText&&!parsed){
    status('起始时间无效：请使用 2026-10-29 10:39:31 或带时区的 ISO 格式','bad');
    return false;
  }
  if(parsed)qs.set('since',parsed.iso);
  const filterKey=qs.toString();
  if(requestHistoryPageFilter!==filterKey){requestHistoryPageFilter=filterKey;requestHistoryPage=0;requestHistorySnapshot='';}
  if(requestHistorySnapshot)qs.set('archive_snapshot',requestHistorySnapshot);
  qs.set('limit',String(requestHistoryPageSize));
  qs.set('offset',String(requestHistoryPage*requestHistoryPageSize));
  body.replaceChildren();
  const loading=document.createElement('tr'),loadingCell=document.createElement('td');
  loadingCell.colSpan=14;loadingCell.className='muted';loadingCell.textContent='正在读取请求记录…';
  loading.appendChild(loadingCell);body.appendChild(loading);
  try{
    const d=await api('/api/admin/requests?'+qs);
    // A slow previous fetch cannot overwrite the current filter results.
    if(sequence!==requestHistoryLatestLoad)return false;
    const applied=d?.applied_filters;
    const versionRequested=qs.get('current_version_only')==='true';
    const rows=Array.isArray(d?.data)?d.data:[];
    const selectedSource=qs.get('source')||'';
    if(applied && Object.hasOwn(applied,'source') &&
        String(applied.source||'')!==selectedSource)
      throw new Error('服务端返回了不一致的请求来源条件');
    if(selectedSource && rows.some(row=>row?.request_source!==selectedSource))
      throw new Error('请求来源筛选未实际生效，已阻止错误导出');
    const selectedExecutionMode=qs.get('execution_mode')||'';
    if(applied && Object.hasOwn(applied,'execution_mode') &&
        String(applied.execution_mode||'')!==selectedExecutionMode)
      throw new Error('服务端返回了不一致的运行模式条件');
    if(selectedExecutionMode && rows.some(row=>
        String(row?.execution_mode||'unknown')!==selectedExecutionMode))
      throw new Error('运行模式筛选未实际生效，已阻止错误导出');
    // "applied_filters" is additive metadata: some production wrappers omit
    // the echo even while the underlying telemetry.query really filtered.
    // An absent echo must not turn a correctly filtered table into an error.
    // Explicit contradictory metadata or mismatched returned rows still fail.
    if(applied && Object.hasOwn(applied,'current_version_only') &&
        applied.current_version_only!==versionRequested)
      throw new Error('服务端返回了不一致的当前版本条件');
    if(versionRequested){
      const sha=String(d?.current_version_commit||'');
      if(!/^[a-f0-9]{40}$/i.test(sha))
        throw new Error('服务端未提供可核验的当前版本 Git SHA');
      if(rows.some(row=>String(row?.request_server_commit||'')!==sha))
        throw new Error('服务端返回了非当前版本的记录，已拒绝展示和导出');
    }
    if(parsed && applied?.since){
      const echoed=Date.parse(applied.since);
      if(!Number.isFinite(echoed)||echoed!==Date.parse(parsed.iso))
        throw new Error('服务端返回了不一致的起始时间条件');
    }
    if(parsed && rows.some(row=>{
      const time=Date.parse(row?.recorded_at||'');
      return !Number.isFinite(time) || time<Date.parse(parsed.iso);
    }))throw new Error('服务端返回了早于起始时间的记录，请检查版本或刷新页面');
    const withoutLimit=new URLSearchParams(qs);
    withoutLimit.delete('limit');
    withoutLimit.delete('offset');
    withoutLimit.delete('archive_snapshot');
    requestHistorySnapshot=String(d?.archive_snapshot||'');
    requestHistoryAppliedFilterQuery=withoutLimit.toString();
    requestHistoryAppliedFilterTotal=Number(d?.total)||0;
    const lastPage=Math.max(0,Math.ceil(requestHistoryAppliedFilterTotal/requestHistoryPageSize)-1);
    if(requestHistoryPage>lastPage){requestHistoryPage=lastPage;return await loadRequests();}
    requestHistoryRenderPager(requestHistoryAppliedFilterTotal);
    const fragment=document.createDocumentFragment();
    for(const r of rows){
      const tr=document.createElement('tr');
      const requestId=requestHistoryText(r?.request_id,'');
      const historicalRepair=requestId.startsWith('resp_repair_');
      requestHistoryCell(tr,fmtTime(r?.recorded_at||r?.created_at));
      const shortRequestId=requestId?requestId.slice(-4):'-';
      const idCell=requestHistoryCell(tr,shortRequestId);
      if(r?.is_playground_test===true){
        const marker=document.createElement('span');
        const knownBadges=['测聊','测A','测B','测C','测D','测自'];
        const requestedBadge=String(r?.playground_request_badge||'');
        marker.textContent=knownBadges.includes(requestedBadge)?requestedBadge:'测';
        marker.title='测试场请求 · '+marker.textContent+' · '+requestId;
        marker.style.cssText='display:inline-block;margin-left:4px;padding:1px 4px;border:1px solid currentColor;border-radius:4px;font-size:11px;line-height:1.2';
        idCell.appendChild(marker);
      }
      idCell.title=requestId+(r?.parent_request_id?(' · 来源请求 '+r.parent_request_id):'');
      idCell.style.cursor='context-menu';
      idCell.addEventListener('contextmenu',event=>requestHistoryContextCopy(
        event,requestId,r?.diagnostics?.native_chatgpt_conversation_url));
      // v0.22.154 internal repair rows did not persist type/key/status.
      // Label legacy absence explicitly; do not fabricate an API Key or
      // claim a browser completion meant a protocol-valid success.
      requestHistoryCell(tr,r?.request_type||r?.type||(historicalRepair?'responses-repair':'-'));
      requestHistoryStatusCell(tr,r?.status||(historicalRepair?'历史未记录':'-'),r?.diagnostics?.request_admission_stage||'',r?.diagnostics||{});
      requestHistoryCell(tr,r?.api_key_name||r?.key_name||(historicalRepair?'历史未记录':'-'));
      const executionMode=String(r?.execution_mode||(
        r?.web_chat_mode===true||r?.auth_kind==='web_chat'?'mode1':'unknown'
      )).toLowerCase();
      requestHistoryCell(tr,executionMode==='mode1'?'Mode 1':executionMode==='mode2'?'Mode 2':'未知');
      const clientId=requestHistoryText(r?.worker_client_id||r?.client_id,'');
      requestHistoryCell(tr,r?.device_name||(clientId?`未绑定 · ${clientId}`:'-'));
      requestHistoryCell(tr,r?.requested_model||r?.model);
      const attachmentCount=Number.isFinite(Number(r?.attachments_count))?Number(r.attachments_count):(Array.isArray(r?.attachments)?r.attachments.length:0);
      requestHistoryCell(tr,attachmentCount);
      requestHistoryCell(tr,fmtMs(r?.timings?.first_token_ms??r?.first_token_ms));
      requestHistoryCell(tr,fmtMs(r?.timings?.total_ms??r?.total_ms));
      requestHistoryCell(tr,r?.usage?.total_tokens??r?.total_tokens??r?.token_estimate??0);
      requestHistoryButton(tr,'查看对话','查看本次请求的提示词和生成回复',()=>requestHistoryShowConversation(requestId),Boolean(requestId));
      requestHistoryButton(tr,'下载日志','下载该请求的脱敏诊断日志',async()=>{
        try{status(`正在导出 ${requestId} 的日志…`);await requestHistoryDownload(`/api/admin/requests/${encodeURIComponent(requestId)}/log`,`chat2api-request-${requestId}.json`);status('请求日志已下载','ok');}
        catch(error){status(String(error?.message||error),'bad');}
      },Boolean(requestId));
      fragment.appendChild(tr);
    }
    body.replaceChildren();
    if(rows.length)body.appendChild(fragment);
    else{
      const empty=document.createElement('tr'),cell=document.createElement('td');
      cell.colSpan=14;cell.className='muted';cell.textContent='当前筛选条件下没有请求记录。';
      empty.appendChild(cell);body.appendChild(empty);
    }
    return true;
  }catch(error){
    if(sequence!==requestHistoryLatestLoad)return false;
    requestHistoryAppliedFilterQuery=null;
    requestHistoryAppliedFilterTotal=0;
    body.replaceChildren();
    const failed=document.createElement('tr'),cell=document.createElement('td');
    cell.colSpan=14;cell.className='bad';cell.textContent=`请求记录加载失败：${String(error?.message||error)}`;
    failed.appendChild(cell);body.appendChild(failed);
    return false;
  }
}
requestHistoryEnsureControls();
$('rqGo').onclick=loadRequests;'''


def _replace_once(pattern: str, replacement: str, source: str, label: str) -> str:
    compiled = re.compile(pattern, re.DOTALL)
    result, count = compiled.subn(lambda _match: replacement, source, count=1)
    if count != 1:
        raise RuntimeError(f"{PATCH_ID}: expected exactly one {label}, found {count}")
    return result


def compile_legacy_admin_asset(filename: str, source: str) -> str:
    """Compile a historical asset into a request-history-passive asset."""

    if filename == "admin_v7.js":
        result = _replace_once(
            r"\n  function simplifyRequestPage\(\) \{.*?\n  if \(\$\(\"rqGo\"\)\) \$\(\"rqGo\"\)\.onclick = loadRequests;\n",
            "\n  // Request History ownership retired by the canonical source compiler.\n",
            source,
            "v7 request-history override",
        )
        result = result.replace('if (view === "requests") simplifyRequestPage();', "")
        if "simplifyRequestPage" in result or "loadRequestsV7" in result:
            raise RuntimeError(f"{PATCH_ID}: unable to retire all v7 request-history ownership")
        return result
    if filename == "admin_v8.js":
        if "loadRequestsV8" not in source and "rqBody" not in source and "data-chat2api-log" not in source:
            return source
        return _replace_once(
            r"\n  function ensureDiagnosticControls\(\) \{.*?\n  if \(\$\(\"rqGo\"\)\) \$\(\"rqGo\"\)\.onclick = loadRequests;\n",
            "\n  // Diagnostics endpoints remain; Request History UI is rendered canonically.\n",
            source,
            "v8 request-history override",
        )
    if filename == "admin_v10.js":
        result = source.replace('"recentBody", "keysBody", "rqBody", "testHistory"', '"recentBody", "keysBody", "testHistory"')
        result = result.replace('"#recentBody,#rqBody,#testHistory"', '"#recentBody,#testHistory"')
        if result == source or "rqBody" in result:
            raise RuntimeError(f"{PATCH_ID}: unable to retire v10 request-time decorator")
        return result
    raise ValueError(f"unsupported legacy admin asset: {filename}")


def _compiled_asset_asgi(source: str):
    """Return the actual ASGI endpoint used by APIRoute after construction.

    FastAPI builds APIRoute.app when a route is created. Updating only
    route.endpoint/dependant.call later changes introspection but does not change
    the already-built ASGI callable. v0.22.65 did exactly that, so browsers still
    received admin_v7.js with its old nine-column loadRequests renderer. Replacing
    route.app makes the served asset and the declared endpoint the same owner.
    """

    async def asgi(scope, receive, send) -> None:
        response = Response(source, media_type="application/javascript", headers={"Cache-Control": "no-store"})
        await response(scope, receive, send)

    return asgi


def _compile_legacy_assets(app: FastAPI) -> None:
    specs = {
        "/assets/chat2api-v7.js": "admin_v7.js",
        "/assets/chat2api-v8.js": "admin_v8.js",
        "/assets/chat2api-v10.js": "admin_v10.js",
    }
    compiled = {
        route_path: compile_legacy_admin_asset(filename, Path(__file__).with_name(filename).read_text(encoding="utf-8"))
        for route_path, filename in specs.items()
    }

    found: set[str] = set()
    for route in app.routes:
        if not isinstance(route, APIRoute) or route.path not in compiled or "GET" not in route.methods:
            continue
        route_path = route.path
        source = compiled[route_path]

        async def compiled_asset(_source: str = source) -> Response:
            return Response(_source, media_type="application/javascript", headers={"Cache-Control": "no-store"})

        compiled_asset.__chat2api_request_history_compiled_v94__ = True
        route.dependant.call = compiled_asset
        route.endpoint = compiled_asset
        # This is the decisive v98 fix. APIRoute.app is the callable Starlette
        # actually dispatches; replacing only endpoint/dependant.call is not
        # sufficient after route construction.
        route.app = _compiled_asset_asgi(source)
        found.add(route_path)

    missing = set(specs) - found
    if missing:
        raise RuntimeError(f"{PATCH_ID}: legacy admin asset routes missing: {sorted(missing)}")
    app.state.request_history_compiled_assets = compiled
    app.state.request_history_asset_compiler_revision = ASSET_COMPILER_REVISION


def _install_conversation_capture(app: FastAPI) -> None:
    if getattr(app.state, "request_history_conversation_capture_installed", False):
        return

    telemetry = app.state.telemetry
    broker = app.state.broker

    base_publish = broker.publish

    async def publish_with_conversation_capture(request_id: str, event: dict) -> bool:
        published = await base_publish(request_id, event)
        if not published:
            return published
        event_type = str(event.get("type") or "")
        if event_type in {"chat.completed", "chat.error", "chat.cancelled"}:
            state = broker.requests.get(request_id)
            # The browser terminal can carry a full generated PNG data URI.
            # Only the API archival path may persist its final owned URL.
            response_text = history_safe_response_text(
                str(event.get("text") or (state.text if state is not None else ""))
            )
            record = {
                "request_id": request_id,
                "response_text": response_text,
                "response_text_available": bool(response_text),
            }
            # Responses HTTP middleware owns the public protocol outcome;
            # capture only correlated browser timings here. The request-v6
            # terminal handler is the sole owner of first-token timing, so
            # no UI placeholder or estimated "首包" is necessary.
            if request_id.startswith(("resp_req_", "resp_repair_")) and state is not None:
                record["client_id"] = state.client_id
                record["worker_client_id"] = state.client_id
                record["timings"] = state.timings()
            await telemetry.upsert(record)
        return published

    broker.publish = publish_with_conversation_capture

    base_query = telemetry.query

    def query_without_full_response(*args, **kwargs):
        result = base_query(*args, **kwargs)
        if kwargs.get("include_raw") is True:
            return result
        rows = result.get("data") if isinstance(result, dict) else None
        if isinstance(rows, list):
            tests_by_request = request_test_index(getattr(app.state, "test_runs", None))
            for row in rows:
                if not isinstance(row, dict):
                    continue
                row.update(playground_link(tests_by_request.get(str(row.get("request_id") or ""))))
                row["response_text_available"] = bool(row.get("response_text"))
                row["final_prompt_available"] = bool(row.get("final_prompt"))
                # List rows need only the availability flags; complete prompt
                # and response are loaded via authenticated request-detail API.
                # Long FDEX catalogs can be ~50 KB per row and otherwise slow
                # down the admin request list for no useful column content.
                row.pop("response_text", None)
                row.pop("final_prompt", None)
        return result

    telemetry.query = query_without_full_response
    app.state.request_history_conversation_capture_installed = True
    app.state.request_history_conversation_patch = CONVERSATION_PATCH_ID


def _normalize_admin_html(html: str) -> str:
    if html.count(_BASE_HEADER) != 1:
        raise RuntimeError(
            f"{PATCH_ID}: expected exactly one base request-history header, found {html.count(_BASE_HEADER)}"
        )
    if html.count(_BASE_REQUEST_VIEW_OPEN) != 1:
        raise RuntimeError(
            f"{PATCH_ID}: expected exactly one split request-history layout, found {html.count(_BASE_REQUEST_VIEW_OPEN)}"
        )
    if html.count(_BASE_REQUEST_DETAIL_PANEL) != 1:
        raise RuntimeError(
            f"{PATCH_ID}: expected exactly one legacy request-detail panel, found {html.count(_BASE_REQUEST_DETAIL_PANEL)}"
        )

    # The model field is merged into the existing smart request/error/client
    # input; do not leave an orphaned hidden predicate on the admin page.
    base_model = '<input id="rqModel" placeholder="模型">'
    if html.count(base_model) != 1:
        raise RuntimeError(f"{PATCH_ID}: expected one legacy model filter")
    html = html.replace(base_model, "", 1)
    base_search = '<input id="rqSearch" placeholder="request / error / client">'
    if html.count(base_search) != 1:
        raise RuntimeError(f"{PATCH_ID}: expected one unified search input")
    html = html.replace(base_search,
        '<input id="rqSearch" placeholder="request / error / client / model" title="自动识别请求ID、客户端、错误、模型；可输入 model:gpt-6">', 1)
    html = html.replace(_BASE_HEADER, _FINAL_HEADER, 1)
    html = html.replace(_BASE_REQUEST_VIEW_OPEN, _FINAL_REQUEST_VIEW_OPEN, 1)
    html = html.replace(_BASE_REQUEST_DETAIL_PANEL, "", 1)

    html, replacements = _BASE_LOADER_RE.subn(lambda _match: _FINAL_LOADER, html, count=1)
    if replacements != 1:
        raise RuntimeError(f"{PATCH_ID}: expected exactly one base loadRequests owner, found {replacements}")

    html, detail_replacements = _BASE_REQUEST_DETAIL_RE.subn("", html, count=1)
    if detail_replacements != 1:
        raise RuntimeError(
            f"{PATCH_ID}: expected exactly one legacy requestDetail owner, found {detail_replacements}"
        )

    if html.count("async function loadRequests()") != 1:
        raise RuntimeError(f"{PATCH_ID}: final admin HTML must contain exactly one loadRequests owner")
    if 'id="rqDetail"' in html or "requestDetail(" in html or "window.requestDetail" in html:
        raise RuntimeError(f"{PATCH_ID}: legacy request-detail UI/owner survived canonical normalization")
    return html


def install_request_history_v94_patch(app: FastAPI) -> FastAPI:
    if getattr(app.state, "request_history_v94_installed", False):
        return app
    _compile_legacy_assets(app)
    _install_conversation_capture(app)
    admin_module.ADMIN_HTML = _normalize_admin_html(admin_module.ADMIN_HTML)
    app.state.request_history_v94_installed = True
    app.state.request_history_owner = PATCH_ID
    return app
