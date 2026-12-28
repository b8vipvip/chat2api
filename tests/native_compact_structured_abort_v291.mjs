import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const source=readFileSync("chrome_extension/content_request_v6.js","utf8");
const identitySource=readFileSync("chrome_extension/content_native_message_identity_v291.js","utf8");
const gateStart=source.indexOf("  function verifiedNativeIdentityAbortedShortCandidate(");
const helperStart=source.indexOf("  function nativeCompactStructuredMarkdown(");
const gateEnd=source.indexOf("  // v246:",gateStart);
const boundaryStart=source.indexOf("  function replyScopeForFinishAction(");
const boundaryEnd=source.indexOf("  // Request-scoped native reply binding",boundaryStart);
const rolelessStart=source.indexOf("  function verifiedRolelessRichAbortCandidate(");
const rolelessEnd=source.indexOf("  // #554:",rolelessStart);
assert.ok(gateStart>0 && gateEnd>gateStart && rolelessStart>0 && rolelessEnd>rolelessStart);
const gateSource=source.slice(helperStart<0?gateStart:helperStart,gateEnd);
const boundary=source.slice(boundaryStart,boundaryEnd);
const roleless=source.slice(rolelessStart,rolelessEnd);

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
  getBoundingClientRect(){return this.rect||{width:10,height:10};}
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

function exactModernWidgetWithHiddenDecoration(){
  const body="print(7)",lang="python";
  const line=new El("div",{class:"cm-line"},[new El("span",{},["print"]),new El("span",{},["(7)"])]);
  const content=new El("div",{class:"cm-content",contenteditable:"true","aria-label":"Edit code",
    role:"textbox","aria-multiline":"true","data-language":lang},[line]);
  const announced=new El("div",{class:"cm-announced","aria-live":"polite"});announced.style.display="none";
  const scrollport=new El("div",{class:"cm-scroller chatgpt-code-scrollport",tabindex:"-1"},[content]);
  const editor=new El("div",{class:"cm-editor"},[announced,scrollport]);
  const editorBody=new El("div",{class:"native-editor-body","data-editor-search-surface":"",dir:"ltr"},[
    new El("div",{class:"editor-grid","aria-hidden":"false"},[editor])]);
  const icons={"Enable word wrap":"text-overflow-light-20","Copy code":"square-on-square-light-20",
    "Run code":"play-light-20","Scroll to bottom":"arrow-down-lg-light-20"};
  const button=(label,extra={})=>new El("button",{"aria-label":label,...extra},[
    new El("svg",{"aria-hidden":"true",focusable:"false"},[
      new El("use",{href:"/cdn/assets/startup-v2/optimized/assets/icons-14c5398605fb2ba6.svg#codex-icon-"+icons[label]})])]);
  const wrap=button("Enable word wrap",{"aria-pressed":"false"});
  const copy=button("Copy code"),run=button("Run code",{class:"native-run-control","data-state":"closed",type:"button"});
  run.append(new Text("Run"));
  const scroll=button("Scroll to bottom",{"aria-hidden":"true",tabindex:"-1"});
  const toolbar=new El("div",{"data-code-block-controls":"true",role:"presentation"},[wrap,copy,run]);
  const headerIcon=new El("svg",{"aria-hidden":"true",class:"X4VkKCza",focusable:"false",
    height:"20",viewBox:"0 0 20 20",width:"20",xmlns:"http://www.w3.org/2000/svg"},[
    new El("use",{class:"select-none",fill:"currentColor",
      href:"/cdn/assets/startup-v2/optimized/assets/icons-14c5398605fb2ba6.svg#codex-icon-code-light-20"})]);
  const header=new El("div",{"data-markdown-copy":"exclude",contenteditable:"false",
    class:"flex items-center font-sans text-sm select-none gap-2 KWWActt8 min-h-12 py-1.5 ps-4 pe-1.5 font-medium text-default md:ps-5 sticky z-10 RZfVQhuH"},[
    headerIcon,new El("div",{class:"min-w-0 truncate flex-1"},["Python"]),
    new El("div",{class:"ms-auto flex items-center min-w-0 max-w-full"},[toolbar])]);
  const inner=new El("div",{"data-code-block":"true","data-language":lang,"data-markdown-copy":"code-block"},[header,editorBody]);
  const outer=new El("div",{"data-chatgpt-copy-code":body,"data-language":lang},[inner,scroll]);
  const decoration=new El("div",{hidden:""});decoration.rect={width:0,height:0};decoration.style.display="none";
  const widget=new El("div",{"data-client-defined-widget":"code_block"},[outer,decoration]);
  return {widget,buttons:[wrap,copy,run,scroll]};
}

const markdown="# **Check**\n\n| Name | Value |\n| --- | --- |\n| A | 7 |\n\n```python\nprint(7)\n```\n\n> Verified\n\nEND-TEST-17";
const nestedListMarkdown="1. Ordered parent\n   - nested bullet A\n   - nested bullet B\n   1. nested ordered child\n   2. nested ordered child two\n2. Second parent";
const mathSlash=String.fromCharCode(92);
const markdownWithMath=markdown.replace("| Name | Value |",
  "Inline formula: $a^2+b^2=c^2$\n\nDisplay formula:\n\n"
    +mathSlash+"[\n"+mathSlash+"sum_{i=1}^{n} i = "+mathSlash+"frac{n(n+1)}{2}\n"+mathSlash+"]"
    +"\n\n| Name | Value |");
function fixture({tableOnly=false,listOnly=false,listUnsafe=false,listOrphan=false,modernWidget=false,sharedOwner=false,rolelessIdentity=false,plainOnly=false,math=false,mathUnsafe=false,nested=false,wrapperExtra=null,wrapperAttrs={},wrapperStyle={},scopeStyle={},outside=true,early=false,foreign=false,old=false,network=markdown,terminal=markdown,markAt=140,errorAt=150,extra=false,badgeLabel="Python",unrelatedInline=false}={}){
  const id="2115ac8a-f0a0-4d81-a392-a8e02bbc9971";
  const user=new El("h4",{"data-conversation-role":"user"},["You said:"]);
  const heading=new El("h4",{"data-conversation-role":"assistant"},["ChatGPT said:"]);
  const title=new El("h1",{},[new El("span",{},[new El("strong",{},[new El("span",{},["Check"])])])]);
  const table=new El("table",{},[
    new El("tr",{},[new El("th",{},["Name"]),new El("th",{},["Value"])]),
    new El("tr",{},[new El("td",{},["A"]),new El("td",{},["7"])]),
  ]);
  const code=new El("pre",{},[new El("code",{class:"language-python"},["print(7)"])]);
  const innerCopy=new El("button",{"aria-label":"Copy"},["Copy"]);
  const innerOther=new El("button",{"aria-label":"Regenerate"},["Retry"]);
  const outerCopy=new El("button",{"aria-label":"Copy","data-testid":"copy-turn-action-button"});
  const quote=new El("blockquote",{},[new El("p",{},["Verified"])]);
  const tail=new El("p",{},["END-TEST-17"]);
  const listTextItem=text=>new El("li",{},[
    new El("div",{},[new El("div",{},[new El("p",{},[text])])])
  ]);
  const list=new El("ol",{},[
    new El("li",{},[new El("div",{},[new El("div",{},[new El("div",{},[
      new El("p",{},["Ordered parent"]),
      new El("ul",{},[listTextItem("nested bullet A"),listTextItem("nested bullet B")]),
      new El("ol",{},[listTextItem("nested ordered child"),listTextItem("nested ordered child two")]),
    ])])])]),
    listTextItem("Second parent"),
  ]);
  const katex=(tex,display=false,encoding="application/x-tex")=>{
    const math=new El("math",{xmlns:"http://www.w3.org/1998/Math/MathML",...(display?{display:"block"}:{})},[
      new El("semantics",{},[new El("mrow",{},[new El("mi",{},["x"])]),
        new El("annotation",{encoding},[tex])])
    ]);
    return new El("span",{class:"katex"},[
      new El("span",{class:"katex-mathml"},[math]),
      new El("span",{class:"katex-html","aria-hidden":"true"},[new El("svg",{},[])])
    ]);
  };
  const mathBlocks=math ? [
    new El("p",{},["Inline formula: ",katex("a^2+b^2=c^2")]),
    new El("p",{},["Display formula:"]),
    new El("p",{},[new El("span",{class:"katex-display"},[katex("\\sum_{i=1}^{n} i = \\frac{n(n+1)}{2}",true,mathUnsafe?"text/plain":"application/x-tex")])])
  ] : [];
  if(listUnsafe) list.children[0].append(new El("a",{href:"https://example.org/unsafe"},["unsafe link"]));
  if(tableOnly) for(const row of table.children) for(const cell of row.children) {
    const text=cell.textContent;
    cell.childNodes=[];
    cell.append(new El("p",{class:"native-text","data-d-component":"text","data-d-text-flow":""},[
      new El("span",{"data-d-stream-run":"","data-d-text-flow":"run"},[text])
    ]));
  }
  const modern=modernWidget ? exactModernWidgetWithHiddenDecoration() : null;
  const dilChildren=tableOnly ? [table,tail] : plainOnly
    ? [new El("div",{},["OK."])] : listOnly
    ? [list,...(listOrphan?[new El("li",{},["orphan list item"])]:[])]
    : [title,...mathBlocks,table,modern ? modern.widget : new El("div",{},[
        new El("div",{},[new El("span",{},[badgeLabel]),innerCopy]),code,innerOther,
        ...(unrelatedInline?[new El("span",{},["unrelated inline text"])]:[])
      ]),quote,tail];
  const dil=new El("div",{"data-dil-message-id":id,...(modern?{"data-dil-response":""}:{})},dilChildren);
  const scope=new El("div",rolelessIdentity?{}:{"data-chatgpt-selection-message-id":id},
    [new El("div",{"data-markdown-text-style":"assistant-message"},[dil])]);
  scope.style=scopeStyle;
  const selected=nested?new El("div",wrapperAttrs,[scope,...(wrapperExtra?[wrapperExtra]:[])]):scope;
  if(nested)selected.style=wrapperStyle;
  const wrap=new El(rolelessIdentity?"div":"article",
    rolelessIdentity?{}:{"data-chatgpt-search-message-ids":id},
    rolelessIdentity?[heading,selected]:early?[heading,outerCopy,selected]
      :outside?[heading,selected,outerCopy]:[heading,selected]);
  let shared=null;
  if(sharedOwner) {
    // The real turn toolbar is outside the exact assistant selection but
    // shares a narrow turn-state owner with the preceding exact user H4.
    if(outside && !early) wrap.childNodes.splice(wrap.childNodes.indexOf(outerCopy),1);
    delete outerCopy.attrs["data-testid"];
    shared=new El("div",{"data-talvt-turn-state":"complete"},[user,wrap,...(outside&&!early?[outerCopy]:[])]);
  } else if(rolelessIdentity) {
    // Current roleless ChatGPT renderer: fresh user/assistant H4 pair, exact
    // assistant DIV sibling, and external toolbar in one turn-state owner.
    delete outerCopy.attrs["data-testid"];
    shared=new El("div",{"data-talvt-turn-state":"complete"},[user,wrap,...(outside?[outerCopy]:[])]);
  }
  const main=new El("main",{},shared?[shared]:[new El("article",{},[user]),wrap]);
  if (extra) wrap.append(new El("p",{},["uncovered late block"]));
  if (foreign) {
    const id2="aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa";
    main.append(new El("article",{"data-chatgpt-search-message-ids":id2},[
      new El("h4",{"data-conversation-role":"assistant"},["ChatGPT said:"]),
      new El("div",{"data-chatgpt-selection-message-id":id2},[
        new El("div",{"data-markdown-text-style":"assistant-message"},[new El("div",{"data-dil-message-id":id2})])
      ])
    ]));
  }
  const flatten=()=>{const a=[];const walk=n=>{a.push(n);for(const c of n.children)walk(c);};walk(main);return a;};
  const ctx={
    Node:{TEXT_NODE:3,ELEMENT_NODE:1},Element:El,
    document:{querySelectorAll:s=>s.includes("main h4")?main.querySelectorAll("h4"):main.querySelectorAll(s)},
    normalize:x=>String(x||"").replace(/\s+/g," ").trim(),
    getComputedStyle:node=>({visibility:"visible",display:"block",opacity:"1",contentVisibility:"visible",...node.style}),
    visible:node=>node?.getAttribute?.("hidden")===null,upstreamStillWorking:()=>false,promptStillPresent:()=>false,
    transientText:()=>false,internalToolPayload:()=>false,
    turnFollows:(a,b)=>flatten().indexOf(a)<flatten().indexOf(b),
    responseFinishActions:()=>[...(tableOnly?[]:modern?modern.buttons:[innerCopy,innerOther]),...(outside||early?[outerCopy]:[])],
    shortRolelessSourceOverlap:(a,b)=>{
      if(!rolelessIdentity)return a.includes(b);
      const clean=value=>String(value||"")
        .replace(/^\s*\d+[.)]\s+/gm,"")
        .replace(/^\s*[-*+]\s+/gm,"")
        .replace(/\s+/g," ").trim();
      const left=clean(a).replace(/\s+/g,""),right=clean(b).replace(/\s+/g,"");
      if(left.includes(right) || right.includes(left))return true;
      const width=right.length>=12?8:right.length;
      for(let i=0;i+width<=right.length;i+=1)if(left.includes(right.slice(i,i+width)))return true;
      return false;
    },
  };
  vm.runInNewContext(identitySource,ctx);
  vm.runInNewContext(boundary+gateSource+roleless+"\nthis.verify=verifiedNativeIdentityAbortedShortCandidate;"+
    (helperStart>=0?"this.capture=structuredNativeCaptureMatches;this.ack=structuredNativeAckMatches;this.rememberGate=typeof rememberNativeStructuredAbortGate==='function'?rememberNativeStructuredAbortGate:null;"+
      "this.openSettlement=structuredAbortSettlementWindow;this.pendingSettlement=structuredAbortSettlementPending;":"" )+"this.roleless=verifiedRolelessRichAbortCandidate;",ctx);
  const active={requestId:"own-test",submitStartedAt:100,baselineCapturedAt:99,networkStreamSeen:true,
    networkObservedAt:130,networkTerminalText:terminal,networkObservedText:network,
    networkTerminalAt:markAt,networkTerminalTransportErrorAt:errorAt,
    networkTerminalTransportErrorReason:"network-observer-read-AbortError",
    networkTerminalEvidenceSource:"sse-done-marker",networkStreamResponseStatus:200,
    networkTerminalStreamId:"stream",networkStreamResponseId:"stream",networkUnverifiedStreamId:"stream",
    baselineNativeMessageIds:new Set(old?[id]:[]),baselineNativeSelectionNodes:new Set(),
    baselineRolelessHeadings:new Set(),baselineFinishActions:new Set(),
    nativeMessageIdentityBound:!rolelessIdentity,
    nativeMessageIdentityReason:rolelessIdentity?"no-new-assistant-id":"verified-native-message-id",
    nativeVerifiedReplyScope:rolelessIdentity?null:scope,options:{},promptNormalized:"an independent long request prompt"};
  const current={reason:"fresh-roleless-compact-div-v248",latest:selected,isNew:true,text:selected.innerText,
    rolelessHeading:heading,rolelessUserHeading:user,rolelessRoot:main};
  return {ctx,active,current,outerCopy,scope,tail,shared,verify:()=>ctx.verify(active,current,false)};
}

const exactModern=fixture({modernWidget:true});
const modernProof=exactModern.verify();
assert.ok(modernProof?.structured,"exact modern widget with inert hidden decoration still requires full identity/source/action proof");
assert.equal(modernProof.structured.expected.markdown,markdown);
assert.equal(modernProof.structured.action,exactModern.outerCopy);
assert.equal(exactModern.ctx.capture(modernProof.structured,markdown),true);
assert.equal(exactModern.ctx.capture(modernProof.structured,markdown.replace("print(7)","print(8)")),false);
for(const opts of [
 {old:true},{foreign:true},{outside:false},
 {network:markdown.replace("END-TEST-17","")},
 {terminal:markdown.replace("print(7)","print(8)")},
]) assert.equal(fixture({modernWidget:true,...opts}).verify(),null,JSON.stringify(opts));
const mismatchedModernStream=fixture({modernWidget:true});
mismatchedModernStream.active.networkUnverifiedStreamId="other";
assert.equal(mismatchedModernStream.verify(),null);
const mismatchedModernIdentity=fixture({modernWidget:true});
mismatchedModernIdentity.active.nativeMessageIdentityBound=false;
assert.equal(mismatchedModernIdentity.verify(),null);

const nestedList=fixture({listOnly:true,network:nestedListMarkdown,terminal:nestedListMarkdown});
const nestedListProof=nestedList.verify();
assert.ok(nestedListProof?.structured,"a fully covered nested list can prove an aborted structured response");
assert.equal(nestedListProof.structured.expected.markdown,nestedListMarkdown);
assert.equal(nestedList.ctx.capture(nestedListProof.structured,nestedListMarkdown),true);
// The deployed ChatGPT UI can omit selection Message IDs. A fresh user/assistant
// heading pair, exact sibling reply DIV, external turn toolbar and complete
// same-stream structural coverage provide a separate bounded identity lane.
const rolelessNestedList=fixture({listOnly:true,rolelessIdentity:true,
  network:nestedListMarkdown,terminal:nestedListMarkdown});
const rolelessCandidate=rolelessNestedList.ctx.roleless(rolelessNestedList.active,rolelessNestedList.current);
const rolelessFacts=(()=>{
  const {active,current,ctx}=rolelessNestedList;
  return {reason:current.reason,heading:current.rolelessHeading?.isConnected,
    userHeading:current.rolelessUserHeading?.isConnected,latest:current.latest?.isConnected,
    root:!!current.rolelessRoot,userBefore:ctx.turnFollows(current.rolelessUserHeading,current.rolelessHeading),
    assistantBefore:ctx.turnFollows(current.rolelessHeading,current.latest),
    immediateSibling:current.latest===current.rolelessHeading?.nextElementSibling,
    latestRoot:current.latest.closest("main,[role='main'],#thread")===current.rolelessRoot,
    baselineUser:active.baselineRolelessHeadings.has(current.rolelessUserHeading),
    baselineAssistant:active.baselineRolelessHeadings.has(current.rolelessHeading),
    finishActions:ctx.responseFinishActions().length,
    overlap:ctx.shortRolelessSourceOverlap(current.text,active.networkObservedText),
    prompt:ctx.promptStillPresent(active),upstream:ctx.upstreamStillWorking()};
})();
assert.ok(rolelessCandidate?.rolelessRichVerified,
  "roleless current-UI candidate must have fresh headings, immediate reply DIV and new toolbar; facts="
    +JSON.stringify(rolelessFacts));
const rolelessNestedProof=rolelessNestedList.verify();
assert.ok(rolelessNestedProof?.structured,
  "roleless current-UI nested lists require fresh turn-boundary and same-stream structure proof; gate="
    +String(rolelessNestedList.active.nativeStructuredAbortReason||"not-reached"));
assert.equal(rolelessNestedProof.reason,"verified-roleless-turn-structured-aborted-sse-v1");
assert.equal(rolelessNestedProof.structured.expected.markdown,nestedListMarkdown);
assert.equal(rolelessNestedList.ctx.capture(rolelessNestedProof.structured,nestedListMarkdown),true);
const rolelessPlain=fixture({plainOnly:true,rolelessIdentity:true,network:"OK.",terminal:"OK."});
const rolelessPlainProof=rolelessPlain.verify();
assert.ok(rolelessPlainProof?.structured,
  "short plain roleless DIV replies with exact turn ownership and toolbar should recover");
assert.equal(rolelessPlainProof.structured.expected.markdown,"OK.");
assert.equal(rolelessPlain.ctx.capture(rolelessPlainProof.structured,"OK."),true);
const rolelessMath=fixture({math:true,rolelessIdentity:true,network:markdownWithMath,terminal:markdownWithMath});
const rolelessMathCandidate=rolelessMath.ctx.roleless(rolelessMath.active,rolelessMath.current);
assert.ok(rolelessMathCandidate?.rolelessRichVerified,
  "MathML reply must still have fresh roleless turn ownership and source overlap");
const rolelessMathProof=rolelessMath.verify();
assert.ok(rolelessMathProof?.structured,
  "roleless replies with safe KaTeX MathML annotation and matching same-stream TeX should recover; gate="
    +String(rolelessMath.active.nativeStructuredAbortReason||"not-reached"));
assert.equal(rolelessMathProof.structured.expected.markdown.includes("a^2+b^2=c^2"),true);
assert.equal(rolelessMathProof.structured.expected.markdown.includes("sum_{i=1}^{n} i"),true);
assert.equal(rolelessMath.ctx.capture(rolelessMathProof.structured,rolelessMathProof.structured.expected.markdown),true);
assert.equal(fixture({math:true,mathUnsafe:true,rolelessIdentity:true,
  network:markdownWithMath,terminal:markdownWithMath}).verify(),null,
  "MathML without the exact application/x-tex annotation remains fail-closed");
assert.equal(fixture({listOnly:true,rolelessIdentity:true,outside:false,
  network:nestedListMarkdown,terminal:nestedListMarkdown}).verify(),null,
  "roleless identity without an external reply-level toolbar remains fail-closed");
const nestedIndentEquivalent=nestedListMarkdown.replaceAll("   ","  ");
assert.ok(fixture({listOnly:true,network:nestedIndentEquivalent,terminal:nestedIndentEquivalent}).verify()?.structured,
  "equivalent two-space Markdown indentation preserves nested list semantics");
const nestedMarkerEquivalent=nestedListMarkdown
  .replace("   - nested bullet A","   * nested bullet A")
  .replace("   - nested bullet B","   + nested bullet B")
  .replace("   1. nested ordered child","   1) nested ordered child")
  .replace("   2. nested ordered child two","   2) nested ordered child two");
assert.ok(fixture({listOnly:true,network:nestedMarkerEquivalent,terminal:nestedMarkerEquivalent}).verify()?.structured,
  "equivalent unordered and ordered Markdown markers preserve list semantics");
for(const wrong of [
  nestedListMarkdown.replace("   - nested bullet A","- nested bullet A"),
  nestedListMarkdown.replace("nested bullet A","nested bullet X"),
  nestedListMarkdown.replace("   - nested bullet A\n   - nested bullet B","   - nested bullet B\n   - nested bullet A"),
  nestedListMarkdown.replace("   - nested bullet A","      - nested bullet A"),
  nestedListMarkdown.replace("   - nested bullet A","   1. nested bullet A"),
]) assert.equal(fixture({listOnly:true,network:wrong,terminal:wrong}).verify(),null,
  "mismatched list nesting, order, marker type or text must not prove completion");
assert.equal(fixture({listOnly:true,listUnsafe:true,network:nestedListMarkdown,terminal:nestedListMarkdown}).verify(),null,
  "links inside a compact list are not accepted by the plain-text list proof");
assert.equal(fixture({listOnly:true,listOrphan:true,network:nestedListMarkdown,terminal:nestedListMarkdown}).verify(),null,
  "orphan list items outside a list container are rejected");

const good=fixture();
const proof=good.verify();
assert.ok(proof?.structured,"whole compact structured reply must not use the single-paragraph rejection");
assert.equal(proof.structured.action,good.outerCopy);
assert.equal(proof.structured.expected.markdown,markdown);
assert.equal(good.ctx.capture(proof.structured,markdown),true);
for(const wrong of [markdown.replace("END-TEST-17",""),markdown.replace("print(7)","print(8)"),
  markdown.replace("| A | 7 |",""),markdown.replace("> Verified","Verified")]){
  assert.equal(good.ctx.capture(proof.structured,wrong),false);
}
const ack={scope:good.scope,action:good.outerCopy,markdown,requestId:good.active.requestId,
  streamId:"stream",revision:4,hash:"fixture-hash"};
good.active.nativeRevision=4;
good.active.nativeLastHash="fixture-hash";
assert.equal(good.ctx.ack(good.active,proof.structured,ack),true);
for(const stale of [{...ack,requestId:"other"},{...ack,streamId:"other"},{...ack,revision:3},
  {...ack,scope:{}},{...ack,action:{}},{...ack,hash:"old"}]){
  assert.equal(good.ctx.ack(good.active,proof.structured,stale),false);
}
for(const options of [
  {outside:false},{early:true},{foreign:true},{old:true},{extra:true},
  {errorAt:139,markAt:140},{terminal:markdown.replace("print(7)","print(8)")},
  {network:"END-TEST-17"},{terminal:markdown.replace("END-TEST-17","")},
  {badgeLabel:"JavaScript"},{unrelatedInline:true},
  {terminal:"Foreign preface\n\n"+markdown},{terminal:markdown+"\nOther answer"},
  {network:markdown.replace("> Verified", "Unmatched paragraph\n\n> Verified")},
  {terminal:markdown.replace("print(7)","print(7)\n---")},
]){
  const f=fixture(options);
  assert.equal(f.verify(),null,JSON.stringify(options));
}
const layoutEquivalent=fixture({terminal:markdown.replaceAll(" | ","|"), network:markdown.replaceAll("\n\n","\n")});
assert.ok(layoutEquivalent.verify()?.structured, "table delimiter and blank-line layout alone do not alter meaning");
const staleAction=fixture();
staleAction.active.baselineFinishActions.add(staleAction.outerCopy);
assert.equal(staleAction.verify(),null);
const uncovered=fixture({unrelatedInline:true});
assert.equal(uncovered.verify(),null);
assert.equal(uncovered.active.nativeStructuredAbortReason,"structured-coverage-uncovered-text");
const sourceMismatch=fixture({terminal:markdown.replace("print(7)","print(8)")});
assert.equal(sourceMismatch.verify(),null);
assert.equal(sourceMismatch.active.nativeStructuredAbortReason,"same-stream-structure-unverified");
const noToolbar=fixture({outside:false});
assert.equal(noToolbar.verify(),null);
assert.equal(noToolbar.active.nativeStructuredAbortReason,"external-reply-action-unverified");
// Real candidate execution, not merely a mock diagnostic setter. A later
// generating tick must not erase the actionable prior same-stream reason.
const coverageRetained=fixture({outside:false});
coverageRetained.ctx.rememberGate(coverageRetained.active,"stream","structured-coverage-header-class-tokens",12);
coverageRetained.ctx.rememberGate(coverageRetained.active,"stream","structured-coverage-header-absent-wrapper-identity",12);
coverageRetained.ctx.rememberGate(coverageRetained.active,"stream","structured-coverage-widget-wrapper-structure",12);
assert.equal(coverageRetained.active.nativeStructuredAbortReason,"structured-coverage-header-class-tokens");
coverageRetained.ctx.rememberGate(coverageRetained.active,"stream","structured-coverage-widget-wrapper-role",12);
assert.equal(coverageRetained.active.nativeStructuredAbortReason,"structured-coverage-widget-wrapper-role");
coverageRetained.ctx.rememberGate(coverageRetained.active,"stream","structured-coverage-semantic-unsupported",12);
assert.equal(coverageRetained.active.nativeStructuredAbortReason,"structured-coverage-semantic-unsupported");
coverageRetained.ctx.rememberGate(coverageRetained.active,"stream","same-stream-structure-unverified",15);
assert.equal(coverageRetained.active.nativeStructuredAbortReason,"same-stream-structure-unverified");
coverageRetained.active.networkStreamResponseId="new-stream";
coverageRetained.ctx.rememberGate(coverageRetained.active,"new-stream","structured-coverage-header-absent-wrapper-identity",12);
assert.equal(coverageRetained.active.nativeStructuredAbortReason,"structured-coverage-header-absent-wrapper-identity");
const shapeRetained=fixture({outside:false});
const shape={tag:"div",box:"zero-both",display:"block",ancestry:"clear",children:"empty",attrs:"none",class_kind:"absent",owner:"outer"};
shapeRetained.ctx.rememberGate(shapeRetained.active,"stream","structured-coverage-widget-wrapper-node-not-visible",12,shape);
const hiddenShape={tag:"div",box:"zero-both",display:"none",ancestry:"hidden-or-aria",children:"empty",attrs:"unknown",class_kind:"absent",owner:"widget",hidden_detail:{hidden_origin:"self-hidden",attr_shape:"hidden-only-empty",parent_ancestry:"clear"}};
shapeRetained.ctx.rememberGate(shapeRetained.active,"stream","structured-coverage-widget-wrapper-node-not-visible",12,hiddenShape);
shapeRetained.ctx.rememberGate(shapeRetained.active,"stream","structured-coverage-widget-wrapper-node-not-visible",12,shape);
assert.equal(shapeRetained.active.nativeStructuredWrapperObservation,hiddenShape);
shapeRetained.ctx.rememberGate(shapeRetained.active,"stream","structured-coverage-widget-wrapper-node-not-visible",12);
shapeRetained.ctx.rememberGate(shapeRetained.active,"stream","structured-coverage-header-absent-wrapper-identity",12);
assert.equal(shapeRetained.active.nativeStructuredWrapperObservation,hiddenShape);
shapeRetained.ctx.rememberGate(shapeRetained.active,"other-stream","same-stream-structure-unverified",15);
assert.equal(shapeRetained.active.nativeStructuredWrapperObservation,hiddenShape);
shapeRetained.ctx.rememberGate(shapeRetained.active,"stream","same-stream-structure-unverified",15);
assert.equal(shapeRetained.active.nativeStructuredWrapperObservation,null);
shapeRetained.active.networkStreamResponseId="new-stream";
shapeRetained.ctx.rememberGate(shapeRetained.active,"new-stream","structured-coverage-widget-wrapper-node-not-visible",12);
assert.equal(shapeRetained.active.nativeStructuredWrapperObservation,null);
const retained=fixture({outside:false});
assert.equal(retained.verify(),null);
assert.equal(retained.active.nativeStructuredAbortReason,"external-reply-action-unverified");
assert.equal(retained.ctx.verify(retained.active,retained.current,true),null);
assert.equal(retained.active.nativeStructuredAbortReason,"external-reply-action-unverified");
retained.ctx.rememberGate(retained.active,"stream","structured-final-ack-unverified",18);
assert.equal(retained.ctx.verify(retained.active,retained.current,true),null);
assert.equal(retained.active.nativeStructuredAbortReason,"structured-final-ack-unverified");
retained.active.networkStreamResponseId="new-stream";
retained.ctx.rememberGate(retained.active,"stream","structured-settlement-budget-expired",20);
assert.equal(retained.active.nativeStructuredAbortReason,"structured-final-ack-unverified");
retained.active.networkTerminalStreamId="new-stream";
retained.active.networkUnverifiedStreamId="new-stream";
assert.equal(retained.ctx.verify(retained.active,retained.current,true),null);
assert.equal(retained.active.nativeStructuredAbortReasonStreamId,"new-stream");
assert.equal(retained.active.nativeStructuredAbortReason,"structured-request-active");
retained.active.requestId="new-request";
retained.ctx.rememberGate(retained.active,"new-stream","structured-text-bounds-unverified",7);
assert.equal(retained.active.nativeStructuredAbortReasonRequestId,"new-request");
assert.equal(retained.active.nativeStructuredAbortReason,"structured-text-bounds-unverified");
for (const [changes,reason] of [
  [{nativeMessageIdentityBound:false},"structured-identity-unverified"],
  [{networkObservedText:"a"},"structured-text-bounds-unverified"],
  [{networkTerminalAt:0},"structured-terminal-timing-unverified"],
  [{networkStreamResponseStatus:403},"structured-transport-unverified"],
  [{networkUnverifiedStreamId:"other"},"structured-stream-unverified"],
]) {
  const f=fixture();
  Object.assign(f.active,changes);
  assert.equal(f.verify(),null);
  assert.equal(f.active.nativeStructuredAbortReason,reason);
}
const baseRetained=fixture();
baseRetained.active.networkObservedText="a";
assert.equal(baseRetained.verify(),null);
assert.equal(baseRetained.ctx.verify(baseRetained.active,baseRetained.current,true),null);
assert.equal(baseRetained.active.nativeStructuredAbortReason,"structured-text-bounds-unverified");
const unseen=fixture({old:true});
assert.equal(unseen.verify(),null);
assert.equal(unseen.active.nativeStructuredAbortReason,"structured-live-identity-unverified");
// Deterministic reproduction: the old 20s-ended/12s-quiet error gate
// becomes ready on the very tick a strict candidate first gets a capture.
// A full, verified candidate needs stability + final ACK, not immediate error.
const failureStart=source.indexOf("  function unverifiedNetworkFailureReady(");
const failureEnd=source.indexOf("  function abortedReplyStableThreshold(",failureStart);
const failContext={confirmedTransportTerminal:()=>false};
vm.runInNewContext(source.slice(failureStart,failureEnd)+"\nthis.ready=unverifiedNetworkFailureReady;",failContext);
const now=100000;
const idle={...good.active,networkStreamEndedWithoutTerminalAt:now-20000,
  networkObservedAt:now-12000,lastCaptureAt:now-12000};
assert.equal(failContext.ready(idle,now,false,false),true,"ordinary fail-closed threshold is already reached");
assert.equal(good.ctx.pendingSettlement(null,proof,proof.structured,markdown,now),false);
const settlement=good.ctx.openSettlement(null,proof.streamId,now,now+60000);
assert.equal(settlement.deadlineAt,now+20000);
for(const offset of [0,7999,8000,19999]) {
  assert.equal(good.ctx.pendingSettlement(settlement,proof,proof.structured,markdown,now+offset),true);
}
assert.equal(good.ctx.pendingSettlement(settlement,proof,proof.structured,markdown,now+20000),false);
assert.equal(good.ctx.openSettlement(settlement,proof.streamId,now+19000,now+60000),settlement);
assert.equal(good.ctx.openSettlement(settlement,"different-stream",now+19000,now+60000),settlement);
assert.equal(good.ctx.pendingSettlement(settlement,{...proof,streamId:"different-stream"},proof.structured,markdown,now+1000),false);
assert.equal(good.ctx.pendingSettlement(settlement,null,proof.structured,markdown,now),false);
assert.equal(good.ctx.pendingSettlement(settlement,proof,proof.structured,markdown.replace("print(7)","print(8)"),now),false);
assert.equal(good.ctx.pendingSettlement(settlement,proof,{...proof.structured,action:{}},markdown,now),false);
const nearHardDeadline=good.ctx.openSettlement(null,proof.streamId,now,now+1000);
assert.equal(nearHardDeadline.deadlineAt,now+1000);
assert.equal(good.ctx.pendingSettlement(nearHardDeadline,proof,proof.structured,markdown,now+1000),false);
assert.ok(source.includes("!structuredSettlementPending && unverifiedNetworkFailureReady"));
console.log("Native compact structured abort proof: ordered full scope, actual identity, external actions, stale ACK and bounded stability guards passed");

const nestedProjectionFixture=fixture({nested:true}), nestedProof=nestedProjectionFixture.verify();
assert.ok(nestedProof?.structured,"pure nested wrapper retains exact structured proof");
assert.equal(nestedProof.node,nestedProjectionFixture.scope);
assert.equal(nestedProof.structured.expected.markdown,markdown);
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
 {nested:true,foreign:true},{nested:true,old:true},{nested:true,outside:false},
 {nested:true,terminal:markdown.replace("print(7)","print(8)")}
]) assert.equal(fixture(opts).verify(),null);
nestedProjectionFixture.active.networkUnverifiedStreamId="old";
assert.equal(nestedProjectionFixture.verify(),null,"different stream must reject the same wrapper");
nestedProjectionFixture.active.networkUnverifiedStreamId="stream";
nestedProjectionFixture.active.baselineRolelessHeadings.add(nestedProjectionFixture.current.rolelessHeading);
assert.equal(nestedProjectionFixture.verify(),null,"old heading must reject the same wrapper");
nestedProjectionFixture.active.baselineRolelessHeadings.clear();
nestedProjectionFixture.scope.parentElement.childNodes=[];
assert.equal(nestedProjectionFixture.verify(),null,"scope removed from wrapper invalidates proof");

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
 assert.equal(f.verify(),null);
 assert.equal(f.active.nativeStructuredAbortReason,"structured-wrapper-projection-"+reason);
}

// Two real sibling elements are still rejected and their content-free
// classification fits the same 60-character wire bound as the broker.
const multiExtra=fixture({nested:true});
multiExtra.current.latest.append(new El("div",{}));
multiExtra.current.latest.append(new El("span",{}));
assert.equal(multiExtra.verify(),null);
assert.equal(multiExtra.active.nativeStructuredAbortReason,"structured-wrapper-projection-wrapper-extra-multiple");
assert.equal(multiExtra.active.nativeStructuredAbortReason.slice(0,60),multiExtra.active.nativeStructuredAbortReason);


// Observed native geometry: fresh assistant H4 -> DIV[class,data-response-body]
// -> one exact live selection. The ownership marker is not a generic allowlist.
const nativeBodyId="2115ac8a-f0a0-4d81-a392-a8e02bbc9971";
const bodyFixture=changes=>fixture({nested:true,wrapperAttrs:{class:"native-reply","data-response-body":nativeBodyId},...changes});
const nativeBody=bodyFixture();
const nativeBodyProof=nativeBody.verify();
assert.ok(nativeBodyProof,"exact same-ID direct native response-body wrapper");
assert.equal(nativeBodyProof.node,nativeBody.scope);
assert.equal(nativeBodyProof.structured.expected.markdown,markdown);
for(const value of ["","other","aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa",nativeBodyId+" "+nativeBodyId,nativeBodyId.toUpperCase()]) {
 const f=bodyFixture({wrapperAttrs:{"data-response-body":value}});
 assert.equal(f.verify(),null);
 assert.equal(f.active.nativeStructuredAbortReason,"structured-wrapper-projection-response-body-unverified");
}
for(const attr of ["data-private","data-testid","role","hidden","data-chatgpt-selection-message-id"]) {
 const f=bodyFixture({wrapperAttrs:{"data-response-body":nativeBodyId,[attr]:"foreign"}});
 assert.equal(f.verify(),null);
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
 assert.equal(f.verify(),null,mode);
}
const bodyStale=bodyFixture();
bodyStale.active.baselineNativeMessageIds.add(nativeBodyId);
assert.equal(bodyStale.verify(),null);
const bodyWrongStream=bodyFixture();
bodyWrongStream.active.networkUnverifiedStreamId="other";
assert.equal(bodyWrongStream.verify(),null);
const bodyWrongIdentity=bodyFixture();
const bodyIdentityHelper=bodyWrongIdentity.ctx.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__;
bodyWrongIdentity.ctx.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__={
 resolveRequest(...args) { return {...bodyIdentityHelper.resolveRequest(...args),id:"aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"}; }
};
assert.equal(bodyWrongIdentity.verify(),null,"independent live resolver ID still required");

const unrelatedOldBody=bodyFixture();
unrelatedOldBody.current.rolelessRoot.append(new El("div",{"data-response-body":"aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"}));
assert.ok(unrelatedOldBody.verify(),"only active identity must be unique, not total response bodies");

assert.equal(nativeBodyProof.structured.responseBodyId,nativeBodyId);
const bodyAck={scope:nativeBody.scope,action:nativeBody.outerCopy,
  markdown,requestId:nativeBody.active.requestId,streamId:"stream",revision:4,hash:"fixture-hash",responseBodyId:nativeBodyId};
nativeBody.active.nativeRevision=4;
nativeBody.active.nativeLastHash="fixture-hash";
assert.equal(nativeBody.ctx.ack(nativeBody.active,nativeBodyProof.structured,bodyAck),true);
assert.equal(nativeBody.ctx.ack(nativeBody.active,nativeBodyProof.structured,{...bodyAck,responseBodyId:"other"}),false);
assert.equal(nativeBody.ctx.ack(nativeBody.active,nativeBodyProof.structured,{...bodyAck,responseBodyId:undefined}),false);
const bodySettlement=nativeBody.ctx.openSettlement(null,nativeBodyProof.streamId,now,now+60000);
assert.equal(nativeBody.ctx.pendingSettlement(bodySettlement,nativeBodyProof,nativeBodyProof.structured,markdown,now+1000),true);
assert.equal(nativeBody.ctx.pendingSettlement(bodySettlement,{...nativeBodyProof,structured:{...nativeBodyProof.structured,responseBodyId:"other"}},nativeBodyProof.structured,markdown,now+1000),false);

// Exact observed toolbar geometry: allow only the exact preceding H4;
// any other structural heading or content in the shared owner is rejected.
const nativeShared=fixture({sharedOwner:true,nested:true,wrapperAttrs:{"data-response-body":nativeBodyId}});
const nativeSharedProof=nativeShared.verify();
assert.ok(nativeSharedProof?.structured,"same turn owner may contain only exact prior user H4 and reply");
assert.equal(nativeSharedProof.node,nativeShared.scope);
assert.equal(nativeSharedProof.structured.action,nativeShared.outerCopy);
for(const extra of [
 new El("h4",{"data-conversation-role":"user"},["You said:"]),
 new El("h4",{"data-conversation-role":"assistant"},["ChatGPT said:"]),
 new El("p",{},["previous unrelated body"]),
 new El("h2",{},["unverified heading"]),
 new El("div",{"data-client-defined-widget":"code_block"},["foreign widget"])
]) {
 const f=fixture({sharedOwner:true});
 f.shared.append(extra);
 assert.equal(f.verify(),null);
}
for(const mode of ["stale","foreign-role","foreign-label","wrong-owner","hidden","no-toolbar"]) {
 const f=fixture({sharedOwner:true,outside:mode!=="no-toolbar"});
 const user=f.current.rolelessUserHeading;
 if(mode==="stale") f.active.baselineRolelessHeadings.add(user);
 if(mode==="foreign-role") user.attrs["data-conversation-role"]="assistant";
 if(mode==="foreign-label") user.childNodes[0].nodeValue="Not a user role";
 if(mode==="wrong-owner") delete f.shared.attrs["data-talvt-turn-state"];
 if(mode==="hidden") {
   // A hidden heading cannot provide positive ownership; retain an extra
   // visible structural block to ensure it cannot be borrowed.
   user.attrs.hidden="";
   f.shared.append(new El("h4",{"data-conversation-role":"user"},["You said:"]));
 }
 assert.equal(f.verify(),null,mode);
}

const streamedOnlyMarkdown="| Name | Value |\n| --- | --- |\n| A | 7 |\n\nEND-TEST-17";
const nativeTableOnly=fixture({tableOnly:true,sharedOwner:true,nested:true,
  wrapperAttrs:{"data-response-body":nativeBodyId},network:streamedOnlyMarkdown,terminal:streamedOnlyMarkdown});
const nativeTableOnlyProof=nativeTableOnly.verify();
assert.ok(nativeTableOnlyProof?.structured,"actual table-only stream and exact shared reply toolbar");
assert.equal(nativeTableOnlyProof.structured.expected.markdown,streamedOnlyMarkdown);
assert.equal(nativeTableOnlyProof.structured.action,nativeTableOnly.outerCopy);
