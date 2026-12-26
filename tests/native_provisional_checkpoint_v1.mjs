import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";
const source=readFileSync("chrome_extension/content_request_v6.js","utf8");
const identitySource=readFileSync("chrome_extension/content_native_message_identity_v291.js","utf8");
const start=source.indexOf("  function exactNativeFailureCheckpoint(");
const end=source.indexOf("  function verifiedNativeIdentityAbortedShortCandidate(",start);
assert.ok(start>0&&end>start);
class Text {
  constructor(value){this.nodeType=3;this.nodeValue=value;this.parentElement=null;}
  get textContent(){return this.nodeValue;}
}
class El {
  constructor(tag, attrs={}, children=[]){
    this.nodeType=1;this.tagName=tag.toUpperCase();this.attrs=attrs;
    this.childNodes=[];this.parentElement=null;this.isConnected=true;this.style={};
    for(const child of children)this.append(typeof child==="string"?new Text(child):child);
  }
  append(child){this.childNodes.push(child);child.parentElement=this;return child;}
  get children(){return this.childNodes.filter(n=>n.nodeType===1);}
  get className(){return this.attrs.class||"";}
  get textContent(){return this.childNodes.map(n=>n.textContent).join("");}
  get innerText(){return this.childNodes.map(n=>n.textContent).join(" ");}
  get nextElementSibling(){const a=this.parentElement?.children||[];return a[a.indexOf(this)+1]||null;}
  getAttributeNames(){return Object.keys(this.attrs);}
  getAttribute(key){return this.attrs[key]??null;}
  contains(target){for(let n=target;n;n=n.parentElement)if(n===this)return true;return false;}
  matches(selector){
    return selector.split(",").some(raw=>{
      const s=raw.trim();
      const tag=s.match(/^[a-z][\w-]*/i)?.[0];
      if(tag&&tag.toUpperCase()!==this.tagName)return false;
      if(s.startsWith("."))return this.className.split(/\s+/).includes(s.slice(1));
      if(s.startsWith("#"))return this.getAttribute("id")===s.slice(1);
      const attrs=[...s.matchAll(/\[([\w-]+)(?:([*^$~|]?=)['"]?([^'"\]]+)['"]?)?\]/g)];
      if(s==="*")return true;
      if(!tag&&!attrs.length)return false;
      return attrs.every(([,key,op,value])=>{
        const actual=this.getAttribute(key);
        return actual!==null&&(!op||(op==="="&&actual===value)||(op==="*="&&actual.includes(value)));
      });
    });
  }
  closest(selector){for(let n=this;n;n=n.parentElement)if(n.matches(selector))return n;return null;}
  querySelectorAll(s){
    if(s.startsWith(":scope > "))return this.children.filter(n=>n.matches(s.replaceAll(":scope > ","")));
    const out=[];const walk=node=>{for(const child of node.children){if(child.matches(s))out.push(child);walk(child);}};
    walk(this);return out;
  }
  querySelector(s){return this.querySelectorAll(s)[0]||null;}
}


function fixture({nested=false,wrapperExtra=null,wrapperAttrs={},wrapperStyle={},scopeStyle={},unsafe=null,old=false,wrongStream=false,wrongScope=false,prompt=null,uncovered=false,tableVariant=null,codeVariant=null}={}){
  const id="2115ac8a-f0a0-4d81-a392-a8e02bbc9971";
  const user=new El("h4",{"data-conversation-role":"user"},["You said:"]);
  const heading=new El("h4",{"data-conversation-role":"assistant"},["ChatGPT said:"]);
  const table=new El("table",{},[
    new El("tr",{},[new El("th",{},["Name"]),new El("th",{},["Value"])]),
    new El("tr",{},[new El("td",{},["A"]),new El("td",{},["7"])]),
    new El("tr",{},[new El("td",{},["B"]),new El("td",{},["8"])]),
  ]);
  if(tableVariant==="ragged")table.children[1].append(new El("td",{},["extra"]));
  if(tableVariant==="span")table.children[1].children[0].attrs.colspan="2";
  if(tableVariant==="hidden-row")table.children[1].attrs.hidden="";
  if(tableVariant==="hidden-cell")table.children[1].children[0].attrs["aria-hidden"]="true";
  if(tableVariant==="invisible-descendant")table.children[1].children[0].append(new El("span",{invisible:"true"},["hidden"]));
  if(tableVariant==="transparent")table.children[1].children[0].attrs.opacity="0";
  if(tableVariant==="collapsed")table.children[1].attrs.visibility="collapse";
  if(tableVariant==="nested")table.children[1].children[0].append(new El("table"));
  if(tableVariant==="multiline")table.children[1].children[0].append(new Text("\nsecond line"));
  if(tableVariant==="escape")table.children[1].children[0].append(new Text("|\\tail"));
  if(tableVariant?.startsWith("native-stream")) {
    for(const row of table.children) for(const cell of row.children) {
      const text=cell.textContent;
      cell.childNodes=[];
      cell.append(new El("p",{class:"native-text","data-d-component":"text","data-d-text-flow":""},[
        new El("span",{"data-d-stream-run":"","data-d-text-flow":"run"},[text])
      ]));
    }
    const cell=table.children[1].children[0], paragraph=cell.children[0], span=paragraph.children[0];
    if(tableVariant==="native-stream-plain-p") {paragraph.childNodes=[];paragraph.append(new Text("A"));}
    if(tableVariant==="native-stream-extra-text") cell.append(new Text("extra"));
    if(tableVariant==="native-stream-extra-whitespace") cell.append(new Text(" "));
    if(tableVariant==="native-stream-extra-span") paragraph.append(new El("span",{},["extra"]));
    if(tableVariant==="native-stream-missing-marker") delete span.attrs["data-d-stream-run"];
    if(tableVariant==="native-stream-wrong-marker") span.attrs["data-d-text-flow"]="other";
    if(tableVariant==="native-stream-foreign-attr") paragraph.attrs["data-message-id"]="foreign";
    if(tableVariant==="native-stream-span-attr") span.attrs["role"]="button";
    if(tableVariant==="native-stream-nested") span.append(new El("span",{},["extra"]));
    if(tableVariant==="native-stream-hidden") paragraph.attrs.hidden="";
    if(tableVariant==="native-stream-transparent") span.style.opacity="0";
    if(tableVariant==="native-stream-collapse") paragraph.style.visibility="collapse";
    if(tableVariant==="native-stream-multiline") span.childNodes[0].nodeValue="A\nother";
    if(tableVariant==="native-stream-empty") span.childNodes[0].nodeValue="";
  }

  const tail=new El("p",{},["END-TABLE-17"]);
  const dil=new El("div",{"data-dil-message-id":id},[table,tail]);
  if(codeVariant) {
    const code=new El("code",{class:"language-python"},["print(7)"]);
    const pre=new El("pre",{},[code]);
    const wrapButton=new El("button",{"aria-label":"Enable word wrap","aria-pressed":"false"},[]);
    const run=new El("button",{"aria-label":"Run code"},["Run code"]);
    const scroll=new El("button",{title:"Scroll to bottom"},[]);
    const bar=new El("div",{},[wrapButton,run]);
    const codeWrap=new El("div",{},[bar,new El("div",{},[pre,scroll])]);
    if(codeVariant==="duplicate-label")scroll.attrs.title="Run code";
    if(codeVariant==="form-associated")run.attrs.form="other-form";
    if(codeVariant==="submit")run.attrs.type="submit";
    if(codeVariant==="role-wrapper")codeWrap.attrs.role="group";
    if(codeVariant==="foreign-wrapper")codeWrap.attrs["data-dil-message-id"]="old";
    if(codeVariant==="unknown")run.attrs["aria-label"]="Delete code";
    if(codeVariant==="text-only")delete run.attrs["aria-label"];
    if(codeVariant==="contradict")run.attrs.title="Open private conversation";
    if(codeVariant==="arbitrary-label")run.append(new El("span",{},["private data"]));
    if(codeVariant==="inside-pre"){bar.childNodes.pop();code.append(run);}
    if(codeVariant==="second-pre")codeWrap.append(new El("pre",{},[new El("code",{},["old"])]));
    if(codeVariant==="outside")dil.append(new El("button",{"aria-label":"Run code"},[]));
    if(codeVariant==="hidden")run.attrs.invisible="true";
    if(codeVariant==="unknown-link")bar.append(new El("a",{href:"https://example.invalid"},["private"]));
    if(codeVariant==="unknown-media")bar.append(new El("img",{src:"secret"}));
    if(codeVariant==="nested-action")run.append(new El("input",{}));
    if(codeVariant==="stray-text")bar.append(new Text("unverified text"));
    if(codeVariant==="table-in-wrapper")codeWrap.append(new El("table",{},[new El("tr",{},[new El("td",{},["wrong scope"])])]));
    if(codeVariant==="external-quote")codeWrap.append(new El("blockquote",{},["wrong scope"]));
    if(codeVariant==="badge")bar.append(new El("span",{},["python"]));
    dil.childNodes.splice(dil.childNodes.indexOf(tail),1);
    dil.append(codeWrap);
    dil.append(new El("blockquote",{},["Exact quote"]));
    dil.append(tail);
  }
  if(unsafe)dil.append(unsafe);
  if(uncovered)dil.append(new El("div",{},["uncovered text"]));
  const scope=new El("div",{"data-chatgpt-selection-message-id":id},
    [new El("div",{"data-markdown-text-style":"assistant-message"},[dil])]);
  scope.style=scopeStyle;
  const selected=nested?new El("div",wrapperAttrs,[scope,...(wrapperExtra?[wrapperExtra]:[])]):scope;
  if(nested)selected.style=wrapperStyle;
  const wrap=new El("article",{"data-chatgpt-search-message-ids":id},[heading,selected]);
  const main=new El("main",{},[new El("article",{},[user]),wrap]);
  const flatten=()=>{const a=[];const walk=n=>{a.push(n);for(const c of n.children)walk(c);};walk(main);return a;};
  const ctx={turnFollows:(a,b)=>flatten().indexOf(a)<flatten().indexOf(b),
    Node:{TEXT_NODE:3,ELEMENT_NODE:1},Element:El,
    document:{querySelectorAll:s=>main.querySelectorAll(s)},
    normalize:x=>String(x||"").replace(/\s+/g," ").trim(),
    getComputedStyle:node=>({visibility:node.getAttribute("visibility")||"visible",display:"block",opacity:node.getAttribute("opacity")||"1",contentVisibility:"visible",...node.style}),
    visible:node=>node?.getAttribute?.("invisible")!=="true" && node?.getAttribute?.("hidden")===null,promptStillPresent:()=>false,hasUntrustedReplyInput:()=>false,
    transientText:()=>false,internalToolPayload:()=>false,
  };
  vm.runInNewContext(identitySource,ctx);
  vm.runInNewContext(source.slice(start,end)+"\nthis.checkpoint=exactNativeFailureCheckpoint;",ctx);
  const active={requestId:"own-test",submitStartedAt:100,baselineCapturedAt:99,networkStreamSeen:true,
    networkObservedAt:130,networkTerminalTransportErrorReason:"network-observer-read-AbortError",
    networkTerminalStreamId:"stream",networkStreamResponseId:"stream",networkUnverifiedStreamId:wrongStream?"old":"stream",
    baselineNativeMessageIds:new Set(old?[id]:[]),baselineNativeSelectionNodes:new Set(),
    baselineRolelessHeadings:new Set(),nativeMessageIdentityBound:true,nativeMessageIdentityReason:"verified-native-message-id",
    nativeVerifiedReplyScope:wrongScope?wrap:scope,options:{},promptNormalized:prompt||"unrelated synthetic request prompt"};
  const current={reason:"fresh-roleless-compact-div-v248",latest:selected,isNew:true,rolelessHeading:heading,rolelessUserHeading:user,rolelessRoot:main};
  return {active,current,ctx,checkpoint:()=>ctx.checkpoint(active,current)};
}
const good=fixture(),result=good.checkpoint();
assert.ok(result);
assert.equal(result.version,1);
assert.equal(result.stream_id,"stream");
assert.equal(result.text,"| Name | Value |\n| --- | --- |\n| A | 7 |\n| B | 8 |\nEND-TABLE-17");
assert.equal(fixture({tableVariant:"escape"}).checkpoint().text,
  "| Name | Value |\n| --- | --- |\n| A\\|\\\\tail | 7 |\n| B | 8 |\nEND-TABLE-17");
for(const tableVariant of ["ragged","span","hidden-row","hidden-cell","invisible-descendant","transparent","collapsed","nested","multiline"])
  assert.equal(fixture({tableVariant}).checkpoint(),null,tableVariant);
assert.equal(good.active.nativeProvisionalCheckpointGate,"checkpoint-captured");
assert.deepEqual(Object.keys(result).sort(),["stream_id","text","version"]);
assert.equal(good.active.nativeProvisionalCheckpointGateRequestId,"own-test");
assert.equal(good.active.nativeProvisionalCheckpointGateStreamId,"stream");
for (const [opts,reason] of [
  [{old:true},"checkpoint-live-identity-unverified"],
  [{wrongStream:true},"checkpoint-stream-unverified"],
  [{wrongScope:true},"checkpoint-live-identity-unverified"],
]) {
  const f=fixture(opts);
  assert.equal(f.checkpoint(),null);
  assert.equal(f.active.nativeProvisionalCheckpointGate,reason);
}
const newRequest=fixture();
assert.ok(newRequest.checkpoint());
newRequest.active.requestId="new-test";
newRequest.active.networkStreamResponseId="new-stream";
assert.equal(newRequest.checkpoint(),null);
assert.equal(newRequest.active.nativeProvisionalCheckpointGateRequestId,"new-test");
assert.equal(newRequest.active.nativeProvisionalCheckpointGateStreamId,"new-stream");
assert.equal(newRequest.active.nativeProvisionalCheckpointGate,"checkpoint-stream-unverified");
const changedIdentity=fixture();
const helper=changedIdentity.ctx.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__;
let calls=0;
changedIdentity.ctx.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__={
  resolveRequest(...args) {
    const resolved=helper.resolveRequest(...args);
    return ++calls===2?{...resolved,id:"changed"}:resolved;
  },
};
assert.equal(changedIdentity.checkpoint(),null);
assert.equal(changedIdentity.active.nativeProvisionalCheckpointGate,"checkpoint-final-identity-unverified");

for(const opts of [
  {old:true},{wrongStream:true},{wrongScope:true},{uncovered:true},{prompt:"END-TABLE-17"},
  {unsafe:new El("button",{},["Run code"])},
  {unsafe:new El("a",{href:"https://example.invalid/private"},["private link"])},
  {unsafe:new El("div",{role:"dialog"},["portal content"])},
  {unsafe:new El("img",{src:"secret"})},
  {unsafe:new El("p",{},["https://example.invalid/private"])},
  {unsafe:new El("p",{"data-message-author-role":"user"},["private prompt"])},
]) {
  const f=fixture(opts);
  assert.equal(f.checkpoint(),null);
  assert.notEqual(f.active.nativeProvisionalCheckpointGate,"checkpoint-captured");
}
const codeLocal=fixture({codeVariant:"valid"});
assert.equal(codeLocal.checkpoint()?.text,
  "| Name | Value |\n| --- | --- |\n| A | 7 |\n| B | 8 |\nprint(7)\nExact quote\nEND-TABLE-17");
assert.equal(codeLocal.active.nativeProvisionalCheckpointGate,"checkpoint-captured");
for (const codeVariant of ["unknown","text-only","contradict","arbitrary-label","inside-pre",
  "second-pre","outside","hidden","unknown-link","unknown-media","nested-action","stray-text",
  "table-in-wrapper","external-quote","badge","duplicate-label","form-associated","submit",
  "role-wrapper","foreign-wrapper"])
  assert.equal(fixture({codeVariant}).checkpoint(),null,codeVariant);
console.log("Native provisional checkpoint: exact live ID, inert table text and fail-closed scope passed");

assert.ok(fixture({nested:true}).checkpoint(),"pure nested wrapper retains exact checkpoint");
for(const opts of [
 {nested:true,wrapperExtra:new El("div",{},["outside text"])},
 {nested:true,wrapperExtra:new El("button",{},["outside button"])},
 {nested:true,wrapperExtra:new El("pre",{},["outside code"])},
 {nested:true,wrapperAttrs:{"data-chatgpt-selection-message-id":"foreign"}},
 {nested:true,wrapperAttrs:{hidden:""}},
 // Computed styles, not attributes: the existing visible() fixture can
 // still see these boxes. The new exact projection must reject them.
 {nested:true,wrapperStyle:{opacity:"0"}},
 {nested:true,wrapperStyle:{visibility:"collapse"}},
 {nested:true,wrapperStyle:{contentVisibility:"hidden"}},
 {nested:true,wrapperStyle:{display:"none"}},
 {nested:true,scopeStyle:{opacity:"0"}},
 {nested:true,scopeStyle:{visibility:"collapse"}},
 {nested:true,wrongStream:true},{nested:true,old:true}
]) assert.equal(fixture(opts).checkpoint(),null);

// Diagnostics-only: the same rejected projection has a fixed reason; no
// attribute values, extra text, or DOM identity can appear in the gate.
for(const [opts,reason] of [
 [{wrapperAttrs:{"data-testid":"private fixture value"}},"wrapper-attrs-testid"],
 [{wrapperAttrs:{role:"private fixture value"}},"wrapper-attrs-role"],
 [{wrapperAttrs:{"data-chatgpt-selection-message-id":"private fixture id"}},"wrapper-attrs-identity"],
 [{wrapperAttrs:{"data-private":"secret"}},"wrapper-attrs-other"],
 [{wrapperAttrs:{"data-private":"secret",role:"group"}},"wrapper-attrs-multiple"],
 [{wrapperExtra:new El("div",{},["private fixture content"])},"wrapper-extra-element"],
 [{wrapperExtra:new El("button",{},["private fixture content"])},"wrapper-extra-element-control"],
 [{wrapperExtra:new El("pre",{},["private fixture content"])},"wrapper-extra-element-semantic"],
 [{wrapperExtra:new El("div",{"data-message-id":"private fixture id"})},"wrapper-extra-element-identity"],
 [{wrapperExtra:new Text("private fixture text")},"wrapper-extra-text"],
 [{wrapperStyle:{opacity:"0"}},"wrapper-opacity"],
 [{wrapperStyle:{visibility:"collapse"}},"wrapper-visibility"],
 [{wrapperStyle:{contentVisibility:"hidden"}},"wrapper-content-visibility"],
 [{scopeStyle:{opacity:"0"}},"scope-opacity"],
]) {
 const f=fixture({nested:true,...opts});
 assert.equal(f.checkpoint(),null);
 assert.equal(f.active.nativeProvisionalCheckpointGate,"checkpoint-wrapper-projection-"+reason);
}

// Two real sibling elements are still rejected and their content-free
// classification fits the same 60-character wire bound as the broker.
const multiExtra=fixture({nested:true});
multiExtra.current.latest.append(new El("div",{}));
multiExtra.current.latest.append(new El("span",{}));
assert.equal(multiExtra.checkpoint(),null);
assert.equal(multiExtra.active.nativeProvisionalCheckpointGate,"checkpoint-wrapper-projection-wrapper-extra-multiple");
assert.equal(multiExtra.active.nativeProvisionalCheckpointGate.slice(0,60),multiExtra.active.nativeProvisionalCheckpointGate);


// Observed native geometry: fresh assistant H4 -> DIV[class,data-response-body]
// -> one exact live selection. The ownership marker is not a generic allowlist.
const nativeBodyId="2115ac8a-f0a0-4d81-a392-a8e02bbc9971";
const bodyFixture=changes=>fixture({nested:true,wrapperAttrs:{class:"native-reply","data-response-body":nativeBodyId},...changes});
const nativeBody=bodyFixture();
const nativeBodyProof=nativeBody.checkpoint();
assert.ok(nativeBodyProof,"exact same-ID direct native response-body wrapper");
assert.equal(nativeBodyProof.text,result.text);
for(const value of ["","other","aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa",nativeBodyId+" "+nativeBodyId,nativeBodyId.toUpperCase()]) {
 const f=bodyFixture({wrapperAttrs:{"data-response-body":value}});
 assert.equal(f.checkpoint(),null);
 assert.equal(f.active.nativeProvisionalCheckpointGate,"checkpoint-wrapper-projection-response-body-unverified");
}
for(const attr of ["data-private","data-testid","role","hidden","data-chatgpt-selection-message-id"]) {
 const f=bodyFixture({wrapperAttrs:{"data-response-body":nativeBodyId,[attr]:"foreign"}});
 assert.equal(f.checkpoint(),null);
}
for(const mode of ["inner-marker","outer-nondirect","duplicate-marker","duplicate-selection","nested-marker","foreign-scope","extra-element","extra-text"]) {
 const f=bodyFixture();
 const candidate=f.current.latest, scope=f.active.nativeVerifiedReplyScope;
 if(mode==="inner-marker") {
   delete candidate.attrs["data-response-body"];
   candidate.childNodes=[];
   candidate.append(new El("div",{"data-response-body":nativeBodyId},[scope]));
 } else if(mode==="outer-nondirect") {
   candidate.childNodes=[];
   candidate.append(new El("div",{},[scope]));
 } else if(mode==="duplicate-marker") {
   f.current.rolelessRoot.append(new El("div",{"data-response-body":nativeBodyId}));
 } else if(mode==="duplicate-selection") {
   f.current.rolelessRoot.append(new El("div",{"data-chatgpt-selection-message-id":nativeBodyId}));
 } else if(mode==="nested-marker") {
   scope.append(new El("div",{"data-response-body":"other"}));
 } else if(mode==="foreign-scope"){
   scope.attrs["data-chatgpt-selection-message-id"]="aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa";
 } else if(mode==="extra-element") candidate.append(new El("button",{},["outside"]));
 else if(mode==="extra-text") candidate.append(new Text("outside"));
 assert.equal(f.checkpoint(),null,mode);
}
const bodyStale=bodyFixture();
bodyStale.active.baselineNativeMessageIds.add(nativeBodyId);
assert.equal(bodyStale.checkpoint(),null);
const bodyWrongStream=bodyFixture();
bodyWrongStream.active.networkUnverifiedStreamId="other";
assert.equal(bodyWrongStream.checkpoint(),null);
const bodyWrongIdentity=bodyFixture();
const bodyIdentityHelper=bodyWrongIdentity.ctx.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__;
bodyWrongIdentity.ctx.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__={
 resolveRequest(...args) { return {...bodyIdentityHelper.resolveRequest(...args),id:"aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"}; }
};
assert.equal(bodyWrongIdentity.checkpoint(),null,"independent live resolver ID still required");

const unrelatedOldBody=bodyFixture();
unrelatedOldBody.current.rolelessRoot.append(new El("div",{"data-response-body":"aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"}));
assert.ok(unrelatedOldBody.checkpoint(),"only active identity must be unique, not total response bodies");

const mutatedBody=bodyFixture();
const mutatedBodyHelper=mutatedBody.ctx.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__;
let mutatedBodyCalls=0;
mutatedBody.ctx.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__={resolveRequest(...args){
  const identity=mutatedBodyHelper.resolveRequest(...args);
  if(++mutatedBodyCalls===2) mutatedBody.current.latest.attrs["data-response-body"]="aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa";
  return identity;
}};
assert.equal(mutatedBody.checkpoint(),null,"marker mutation after capture must fail final identity recheck");

const nativeStreamTable=fixture({tableVariant:"native-stream"});
assert.equal(nativeStreamTable.checkpoint()?.text,result.text,"exact observed streamed P/SPAN cell retains ordered table text");
for(const variant of ["plain-p","extra-text","extra-whitespace","extra-span","missing-marker","wrong-marker","foreign-attr","span-attr","nested","hidden","transparent","collapse","multiline","empty"]) {
 assert.equal(fixture({tableVariant:"native-stream-"+variant}).checkpoint(),null,variant);
}
