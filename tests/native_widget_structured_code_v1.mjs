import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";
const source=readFileSync("chrome_extension/content_request_v6.js","utf8");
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
  getBoundingClientRect(){if(this.rectError)throw new Error("synthetic rect unavailable");return this.rect||{width:this.zeroBox?0:10,height:this.zeroBox?0:10};}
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

const expected="# Check\n\n| Name | Value |\n| --- | --- |\n| A | 7 |\n\n```python\nprint(1)\n```\n\n> Verified\n\nEND-TEST-17";
function makeFixture(variant="good"){
  const lang="python",body="print(1)";
  const line=new El("div",{class:"cm-line"},[new El("span",{},["print"]),new El("span",{},["(1)"])]);
  const content=new El("div",{class:"cm-content",contenteditable:"true","aria-label":"Edit code",
    role:"textbox","aria-multiline":"true","data-language":lang},[line]);
  const announced=new El("div",{class:"cm-announced","aria-live":"polite"});
  announced.style={display:"none"};
  const scrollport=new El("div",{class:"cm-scroller chatgpt-code-scrollport",tabindex:"-1"},[content]);
  const editor=new El("div",{class:"cm-editor"},[announced,scrollport]);
  const bodyWrapper=new El("div",{class:"native-editor-body","data-editor-search-surface":"",dir:"ltr"},[
    new El("div",{class:"editor-grid","aria-hidden":"false"},[editor])]);
  const inner=new El("div",{"data-code-block":"true","data-language":lang,"data-markdown-copy":"code-block"},[bodyWrapper]);
  const icons={"Enable word wrap":"text-overflow-light-20","Copy code":"square-on-square-light-20",
    "Run code":"play-light-20","Scroll to bottom":"arrow-down-lg-light-20"};
  const button=(label,extra={})=>new El("button",{"aria-label":label,...extra},
    [new El("svg",{"aria-hidden":"true",focusable:"false"},
      [new El("use",{href:"/cdn/assets/startup-v2/optimized/assets/icons-14c5398605fb2ba6.svg#codex-icon-"+icons[label]})])]);
  const wrap=button("Enable word wrap",{"aria-pressed":"false"});
  const copy=button("Copy code"),run=button("Run code");
  const scroll=button("Scroll to bottom",{"aria-hidden":"true",tabindex:"-1"});
  const chrome=new El("div",{"data-code-block-controls":"",role:"presentation"},[wrap,copy,run]);
  const outer=new El("div",{"data-chatgpt-copy-code":body,"data-language":lang},[chrome,inner,scroll]);
  const widget=new El("div",{"data-client-defined-widget":"code_block"},[outer]);
  const table=new El("table",{},[
    new El("tr",{},[new El("th",{},["Name"]),new El("th",{},["Value"])]),
    new El("tr",{},[new El("td",{},["A"]),new El("td",{},["7"])]),
  ]);
  const title=new El("h1",{},["Check"]),quote=new El("blockquote",{},[new El("p",{},["Verified"])]);
  const marker=new El("p",{},["END-TEST-17"]);
  const response=new El("div",{"data-dil-response":""},[title,table,widget,quote,marker]);
  const scope=new El("div",{},[response]);
  if(variant==="multiline-valid") {
    content.append(new El("div",{class:"cm-line"},[new El("span",{},["  second()"])]));
    outer.attrs["data-chatgpt-copy-code"]="print(1)\n  second()";
  }
  if(variant==="foreign-widget-attr")widget.attrs.role="group";
  if(variant==="foreign-outer-attr")outer.attrs["data-dil-message-id"]="other";
  if(variant==="foreign-inner-attr")inner.attrs["data-dil-message-id"]="other";
  if(variant==="content-handler")content.attrs.oninput="untrusted";
  if(variant==="content-unknown")content.attrs["data-unexpected"]="unknown";
  if(variant==="line-handler")line.attrs.onclick="untrusted";
  if(variant==="syntax-handler")line.children[0].attrs.onmouseover="untrusted";
  if(variant==="syntax-unknown")line.children[0].attrs["data-unexpected"]="unknown";
  if(variant==="wrapper-handler")bodyWrapper.attrs.onclick="untrusted";
  if(variant==="wrapper-unknown")bodyWrapper.attrs["data-unexpected"]="unknown";
  if(variant==="wrapper-dir")bodyWrapper.attrs.dir="auto";
  if(variant==="wrapper-aria-hidden")bodyWrapper.attrs["aria-hidden"]="maybe";
  if(variant==="foreign-content-attr")content.attrs["data-dil-message-id"]="other";
  if(variant==="foreign-use-child")run.children[0].children[0].append(new El("span"));
  if(variant==="copy-mismatch")outer.attrs["data-chatgpt-copy-code"]="print(2)";
  if(variant==="lang-mismatch")content.attrs["data-language"]="javascript";
  if(variant==="announce-text")announced.append(new Text("private text"));
  if(variant==="announce-attr")announced.attrs.role="status";
  if(variant==="announce-child")announced.append(new El("span"));
  if(variant==="extra-editor-child")editor.append(new El("div"));
  if(variant==="extra-scroll-child")scrollport.append(new El("div"));
  if(variant==="wrong-scroll-class")scrollport.attrs.class="cm-scroller";
  if(variant==="extra-editor")inner.append(new El("div",{class:"cm-editor"}));
  if(variant==="foreign-editable")outer.append(new El("div",{contenteditable:"true"},["secret"]));
  if(variant==="nested-line")content.append(new El("div",{},[new El("div",{class:"cm-line"},["old"])]));
  if(variant==="hidden-line")line.attrs.hidden="";
  if(variant.startsWith("compact-run") || variant.startsWith("native-header")) {
    run.attrs.class="native-run-control";
    run.attrs["data-state"]="closed";
    run.attrs.type="button";
    run.append(new Text("Run"));
    if(variant==="compact-run-missing-metadata")delete run.attrs["data-state"];
    if(variant==="compact-run-missing-type")delete run.attrs.type;
    if(variant==="compact-run-title")run.attrs.title="Run code";
    if(variant==="compact-run-extra-attr")run.attrs["data-other"]="unknown";
    if(variant==="compact-run-nested") {run.childNodes.pop();run.append(new El("span",{},["Run"]));}
    if(variant==="compact-run-extra-node")run.append(new Text(" "));
    if(variant==="compact-run-mixed-text")run.childNodes[1].nodeValue="Run now";
    if(variant==="compact-run-extra-element")run.append(new El("span",{},[]));
    if(variant==="compact-run-wrong-icon")run.children[0].children[0].attrs.href=copy.children[0].children[0].attrs.href;
    if(variant==="compact-run-wrong-toolbar")chrome.attrs.role="group";
  }
  if(variant.startsWith("native-header")) {
    chrome.attrs["data-code-block-controls"]="true";
    outer.childNodes.splice(outer.childNodes.indexOf(chrome),1);
    const headerIconUse=new El("use",{class:"select-none",fill:"currentColor",
      href:"/cdn/assets/startup-v2/optimized/assets/icons-14c5398605fb2ba6.svg#codex-icon-code-light-20"});
    const headerIcon=new El("svg",{"aria-hidden":"true",class:"X4VkKCza",focusable:"false",
      height:"20",viewBox:"0 0 20 20",width:"20",xmlns:"http://www.w3.org/2000/svg"},[headerIconUse]);
    const headerBadge=new El("div",{class:"min-w-0 truncate flex-1"},["Python"]);
    const toolbarWrapper=new El("div",{class:"ms-auto flex items-center min-w-0 max-w-full"},[chrome]);
    const header=new El("div",{"data-markdown-copy":"exclude",contenteditable:"false",
      class:"flex items-center font-sans text-sm select-none gap-2 KWWActt8 min-h-12 py-1.5 ps-4 pe-1.5 font-medium text-default md:ps-5 sticky z-10 RZfVQhuH"},
      [headerIcon,headerBadge,toolbarWrapper]);
    inner.childNodes.unshift(header);header.parentElement=inner;
    if(variant==="native-header-missing-marker")delete header.attrs["data-markdown-copy"];
    if(variant==="native-header-tag")header.tagName="SPAN";
    if(variant==="native-header-zero-box")header.zeroBox=true;
    if(variant==="native-header-class-order")header.attrs.class=header.attrs.class.split(" ").reverse().join(" ");
    if(variant==="native-header-icon-tag")headerIcon.tagName="DIV";
    if(variant==="native-header-icon-aria")headerIcon.attrs["aria-hidden"]="false";
    if(variant==="native-header-icon-class")headerIcon.attrs.class="different";
    if(variant==="native-header-icon-focus")headerIcon.attrs.focusable="true";
    if(variant==="native-header-icon-dimensions")headerIcon.attrs.width="21";
    if(variant==="native-header-icon-namespace")headerIcon.attrs.xmlns="http://example.invalid";
    if(variant==="native-header-use-presentation")headerIconUse.attrs.fill="other";
    if(variant==="native-header-badge-tag")headerBadge.tagName="SPAN";
    if(variant==="native-header-badge-zero-box")headerBadge.zeroBox=true;
    if(variant==="native-header-badge-class-order")headerBadge.attrs.class="flex-1 truncate min-w-0";
    if(variant==="native-header-badge-class-tokens")headerBadge.attrs.class="different";
    if(variant==="native-header-toolbar-tag")toolbarWrapper.tagName="SPAN";
    if(variant==="native-header-toolbar-zero-box")toolbarWrapper.zeroBox=true;
    if(variant==="native-header-toolbar-attr")toolbarWrapper.attrs.title="unknown";
    if(variant==="native-header-toolbar-class-order")toolbarWrapper.attrs.class=toolbarWrapper.attrs.class.split(" ").reverse().join(" ");
    if(variant==="native-header-toolbar-class-tokens")toolbarWrapper.attrs.class="different";
    if(variant==="native-header-toolbar-placement"){toolbarWrapper.childNodes=[];toolbarWrapper.append(new El("div"));outer.append(chrome);}
    if(variant==="native-header-wrapper-hidden")outer.append(new El("div",{hidden:""}));
    if(variant==="native-header-wrapper-foreign-role")outer.append(new El("div",{role:"group"}));
    if(variant==="native-header-wrapper-tag")outer.append(new El("p",{},["foreign"]));
    if(variant.startsWith("native-header-observe-")) {
      let extra=new El("div",{});
      extra.zeroBox=true;extra.rect={width:0,height:0};
      if(variant==="native-header-observe-zero-width-known") {
        extra=new El("span",{class:"min-w-0 truncate flex-1"});extra.zeroBox=true;extra.rect={width:0,height:10};
      }
      if(variant==="native-header-observe-zero-height-unknown") {
        extra.attrs.class="private synthetic class";extra.rect={width:10,height:0};extra.append(new Text(" "));
      }
      if(variant==="native-header-observe-hidden-text") {
        extra.attrs={hidden:"",class:"private synthetic class"};
        extra.style.display="none";extra.append(new Text("private synthetic body"));
      }
      if(variant==="native-header-observe-collapsed-element") {
        extra.style.visibility="hidden";extra.rect={width:10,height:10};extra.append(new El("span",{},["private child"]));
      }
      if(variant==="native-header-observe-forbidden") {
        extra.attrs={contenteditable:"false",role:"group","data-dil-message-id":"private synthetic id"};
      }
      if(variant==="native-header-observe-contents") {
        extra.style.display="contents";extra.append(new El("span"));
      }
      if(variant==="native-header-observe-over-budget") {
        for(let i=0;i<65;i++)extra.append(new Text(" "));
        for(let i=0;i<33;i++)extra.attrs["data-extra-"+i]="private";
      }
      if(variant==="native-header-observe-unavailable") {extra.rectError=true;extra.styleError=true;}
      outer.append(extra);
    }
    if(variant.startsWith("native-header-hidden-detail-")) {
      const extra=new El("div",{hidden:""});extra.zeroBox=true;
      extra.rect={width:0,height:0};extra.style.display="none";
      if(variant==="native-header-hidden-detail-keyword")extra.attrs.hidden="hidden";
      if(variant==="native-header-hidden-detail-other")extra.attrs.hidden="private value";
      if(variant==="native-header-hidden-detail-aria")extra.attrs={"aria-hidden":"true"};
      if(variant==="native-header-hidden-detail-pair")extra.attrs["aria-hidden"]="true";
      if(variant==="native-header-hidden-detail-style")extra.attrs.style="display: none;";
      if(variant==="native-header-hidden-detail-style-other")extra.attrs.style="private style";
      if(variant==="native-header-hidden-detail-aria-style")extra.attrs={"aria-hidden":"true",style:"display:none"};
      if(variant==="native-header-hidden-detail-triple")extra.attrs={"hidden":"","aria-hidden":"true",style:"display:none;"};
      if(variant==="native-header-hidden-detail-event")extra.attrs.onclick="private event";
      if(variant==="native-header-hidden-detail-identity")extra.attrs.id="private id";
      if(variant==="native-header-hidden-detail-interactive")extra.attrs.tabindex="-1";
      if(variant==="native-header-hidden-detail-unknown")extra.attrs["data-private-unknown"]="private attr";
      if(variant==="native-header-hidden-detail-whitespace")extra.append(new Text(" "));
      if(variant==="native-header-hidden-detail-comment")extra.append({nodeType:8,nodeValue:"",textContent:"",parentElement:null});
      if(variant==="native-header-hidden-detail-empty-class")extra.attrs.class="";
      if(variant==="native-header-hidden-detail-positive-width")extra.rect.width=1;
      if(variant==="native-header-hidden-detail-positive-height")extra.rect.height=1;
      if(variant==="native-header-hidden-detail-display-contents")extra.style.display="contents";
      if(variant==="native-header-hidden-detail-display-block")extra.style.display="block";
      if(variant==="native-header-hidden-detail-wrong-tag")extra.tagName="SPAN";
      if(variant==="native-header-hidden-detail-disconnected")extra.isConnected=false;
      if(variant==="native-header-hidden-detail-multiple" || variant==="native-header-hidden-detail-multiple-unknown") {
        const second=new El("div",{hidden:""});
        second.zeroBox=true;second.rect={width:0,height:0};second.style.display="none";
        if(variant==="native-header-hidden-detail-multiple-unknown")second.attrs.id="private identity";
        widget.append(second);
      }
      if(variant==="native-header-hidden-detail-text")extra.append(new Text("private text"));
      if(variant==="native-header-hidden-detail-element")extra.append(new El("span",{},["private child"]));
      if(variant==="native-header-hidden-detail-forbidden")extra.attrs.role="group";
      if(variant==="native-header-hidden-detail-class")extra.attrs.class="private class";
      if(variant==="native-header-hidden-detail-parent-hidden")widget.attrs.hidden="";
      if(variant==="native-header-hidden-detail-not-direct")outer.append(extra);
      else widget.append(extra);
    }
    if(variant==="native-header-unknown-attr")header.attrs["data-other"]="unknown";
    if(variant==="native-header-editable")header.attrs.contenteditable="true";
    if(variant==="native-header-missing-editable")delete header.attrs.contenteditable;
    if(variant==="native-header-wrong-class")header.attrs.class="other";
    if(variant==="native-header-wrong-parent"){inner.childNodes.shift();outer.append(header);}
    if(variant==="native-header-extra-text")header.append(new Text("foreign"));
    if(variant==="native-header-extra-child")header.append(new El("div"));
    if(variant==="native-header-hidden")header.attrs.hidden="";
    if(variant==="native-header-wrong-icon")headerIconUse.attrs.href=copy.children[0].children[0].attrs.href;
    if(variant==="native-header-external-icon")headerIconUse.attrs.href="https://example.invalid/icons.svg#codex-icon-code-light-20";
    if(variant==="native-header-icon-extra-attr")headerIcon.attrs.onload="unknown";
    if(variant==="native-header-use-extra-attr")headerIconUse.attrs["xlink:href"]="https://example.invalid";
    if(variant==="native-header-icon-extra-child")headerIcon.append(new El("title",{},["unknown"]));
    if(variant==="native-header-use-child")headerIconUse.append(new El("span"));
    if(variant==="native-header-badge-wrong")headerBadge.childNodes[0].nodeValue="JavaScript";
    if(variant==="native-header-badge-nested"){headerBadge.childNodes=[];headerBadge.append(new El("span",{},["Python"]));}
    if(variant==="native-header-badge-extra-text")headerBadge.append(new Text(" "));
    if(variant==="native-header-badge-attr")headerBadge.attrs.title="Python";
    if(variant==="native-header-toolbar-marker")chrome.attrs["data-code-block-controls"]="";
    if(variant==="native-header-toolbar-role")chrome.attrs.role="group";
    if(variant==="native-header-toolbar-extra-node")toolbarWrapper.append(new Text(" "));
    if(variant==="native-header-toolbar-missing") {toolbarWrapper.childNodes=[];outer.append(chrome);}
    if(variant==="native-header-duplicate")inner.append(new El("div",{"data-markdown-copy":"exclude"}));
    if(variant==="native-header-foreign-editable")inner.append(new El("div",{contenteditable:"false"}));
  }
  if(variant==="headerless-hidden-decoration") {
    const leaf=new El("div",{hidden:""});leaf.zeroBox=true;
    leaf.rect={width:0,height:0};leaf.style.display="none";widget.append(leaf);
  }
  if(variant==="old-run-label")run.append(new Text("Run code"));
  if(variant==="other-compact-label")copy.append(new Text("Copy"));
  if(variant==="unknown-control")run.attrs["aria-label"]="Open history";
  if(variant==="unlabelled-control")delete run.attrs["aria-label"];
  if(variant==="wrapper-empty-hidden")outer.append(new El("div",{hidden:""}));
  if(variant==="wrapper-empty-aria-hidden")outer.append(new El("div",{"aria-hidden":"true"}));
  if(variant==="wrapper-empty-opacity") {const empty=new El("div",{});empty.style.opacity="0";outer.append(empty);}
  if(variant==="wrapper-empty-display") {const empty=new El("div",{});empty.style.display="none";outer.append(empty);}
  if(variant==="wrapper-empty-visibility") {const empty=new El("div",{});empty.style.visibility="collapse";outer.append(empty);}
  if(variant==="wrapper-empty-content-visibility") {const empty=new El("div",{});empty.style.contentVisibility="hidden";outer.append(empty);}
  if(variant==="wrapper-empty-disconnected") {const empty=new El("div",{});empty.isConnected=false;outer.append(empty);}
  if(variant==="wrapper-empty-foreign-editor")outer.append(new El("div",{class:"monaco-editor"}));
  if(variant==="extra-body")outer.append(new El("p",{},["foreign body"]));
  if(variant==="extra-text")outer.append(new El("div",{},["foreign text"]));
  if(variant==="outside-widget")response.append(new El("div",{class:"cm-editor"}));
  if(variant==="foreign-icon")run.children[0].children[0].attrs.href="https://example.invalid/icon.svg";
  if(variant==="wrong-marker")inner.attrs["data-markdown-copy"]="other";
  if(variant==="wrong-icon")run.children[0].children[0].attrs.href=copy.children[0].children[0].attrs.href;
  if(variant==="icon-query")run.children[0].children[0].attrs.href+="?other";
  if(variant==="svg-handler")run.children[0].attrs.onload="private";
  if(variant==="wrong-svg-hidden")run.children[0].attrs["aria-hidden"]="false";
  if(variant==="foreign-svg")run.children[0].append(new El("foreignObject",{},["unknown"]));
  if(variant==="foreign-link")outer.append(new El("a",{href:"https://example.invalid"},["secret"]));
  if(variant==="unknown-media")outer.append(new El("img",{src:"secret"}));
  if(variant==="misnested") {response.childNodes.splice(2,1,new El("div",{},[widget]));response.childNodes[2].parentElement=response;}
  if(variant==="bad-hidden")delete scroll.attrs.tabindex;
  if(variant==="duplicate-control")chrome.append(button("Run code"));
  if(variant==="wrong-toolbar-role")chrome.attrs.role="region";
  if(variant==="wrong-toolbar-marker")delete chrome.attrs["data-code-block-controls"];
  if(variant==="foreign-role")inner.append(new El("div",{role:"presentation"}));
  if(variant==="role-mismatch")content.attrs.role="button";
  if(variant==="foreign-span")line.append(new El("span",{contenteditable:"true"},["secret"]));
  if(variant==="line-mismatch")line.append(new Text("\nnew line"));
  if(variant==="badge")inner.append(new El("span",{},["javascript"]));
  if(variant==="valid-badge") { const header=new El("div",{},[new El("span",{},["python"]),chrome]); outer.childNodes[0]=header; header.parentElement=outer; }
  return scope;
}
const start=source.indexOf("  function nativeCompactStructuredMarkdown(");
const end=source.indexOf("  function structuredNativeCaptureMatches(",start);
assert.ok(start>0&&end>start);
const ctx={
  Node:{TEXT_NODE:3,ELEMENT_NODE:1},Element:El,
  normalize:x=>String(x||"").replace(/\s+/g," ").trim(),
  getComputedStyle:node=>{if(node.styleError)throw new Error("synthetic style unavailable");return {visibility:"visible",display:"block",opacity:"1",contentVisibility:"visible",...node.style};},
  visible:node=>node?.getAttribute?.("hidden")===null && !node.zeroBox,
  turnFollows:()=>true,
};
vm.runInNewContext(source.slice(start,end)+"\nthis.proof=nativeCompactStructuredMarkdown;this.covers=structuredNativeSourceCovers;",ctx);
const scope=makeFixture();
const goodReasons=[];
const proof=ctx.proof(scope,scope,reason=>goodReasons.push(reason));
assert.deepEqual(goodReasons,[]);
assert.equal(proof?.markdown,expected);
assert.equal(ctx.covers(proof,expected),true);
assert.equal(ctx.covers(proof,expected.replace("print(1)","print(2)")),false);
assert.equal(ctx.covers(proof,expected.replace("END-TEST-17","")),false);
const compactRun=makeFixture("compact-run"),compactReasons=[];
const compactProof=ctx.proof(compactRun,compactRun,reason=>compactReasons.push(reason));
assert.equal(compactProof?.markdown,expected,"exact observed native Run label/display shape");
assert.deepEqual(compactReasons,[]);
assert.equal(ctx.covers(compactProof,expected),true);
assert.equal(ctx.covers(compactProof,expected.replace("print(1)","print(2)")),false);
const nativeHeader=makeFixture("native-header"),headerReasons=[];
const headerProof=ctx.proof(nativeHeader,nativeHeader,reason=>headerReasons.push(reason));
assert.equal(headerProof?.markdown,expected,"exact observed native code header with local icon, language and toolbar");
assert.deepEqual(headerReasons,[]);
assert.equal(ctx.covers(headerProof,expected),true);
assert.equal(ctx.covers(headerProof,expected.replace("print(1)","print(2)")),false);
const oldRun=makeFixture("old-run-label");
assert.equal(ctx.proof(oldRun,oldRun)?.markdown,expected);
const multiline=makeFixture("multiline-valid"),multilineProof=ctx.proof(multiline,multiline);
assert.equal(multilineProof?.markdown,expected.replace("print(1)","print(1)\n  second()"));
assert.equal(ctx.covers(multilineProof,multilineProof.markdown),true);
assert.equal(ctx.covers(multilineProof,multilineProof.markdown.replace("  second()","second()")),false);
assert.equal(ctx.proof(makeFixture("valid-badge"),makeFixture("good")),"");
const badge=makeFixture("valid-badge");
assert.equal(ctx.proof(badge,badge)?.markdown,expected);
const rejectionReasons={
  "foreign-widget-attr":"widget-geometry",
  "foreign-outer-attr":"widget-editor-identity",
  "foreign-inner-attr":"widget-editor-identity",
  "foreign-content-attr":"widget-editor-identity",
  "content-handler":"widget-editor-identity",
  "content-unknown":"widget-editor-identity",
  "line-handler":"widget-line-content",
  "syntax-handler":"widget-line-content",
  "syntax-unknown":"widget-line-content",
  "wrapper-handler":"widget-wrapper-attributes",
  "wrapper-unknown":"widget-wrapper-attributes",
  "wrapper-dir":"widget-wrapper-attributes",
  "wrapper-aria-hidden":"widget-wrapper-attributes",
  "foreign-use-child":"widget-icon-shape",
  "copy-mismatch":"widget-copy-text",
  "lang-mismatch":"widget-language",
  "announce-text":"widget-editor-shape",
  "announce-attr":"widget-editor-shape",
  "announce-child":"widget-editor-shape",
  "extra-editor-child":"widget-editor-shape",
  "extra-scroll-child":"widget-editor-shape",
  "wrong-scroll-class":"widget-editor-shape",
  "extra-editor":"widget-editor-identity",
  "foreign-editable":"header-absent-wrapper-identity",
  "nested-line":"widget-line-shape",
  "hidden-line":"widget-line-shape",
  "native-header-missing-marker":"header-absent-wrapper-identity",
  "native-header-tag":"header-tag",
  "native-header-zero-box":"header-visibility",
  "native-header-class-order":"header-class-order",
  "native-header-icon-tag":"header-icon-tag",
  "native-header-icon-aria":"header-icon-aria",
  "native-header-icon-class":"header-icon-class",
  "native-header-icon-focus":"header-icon-focus",
  "native-header-icon-dimensions":"header-icon-dimensions",
  "native-header-icon-namespace":"header-icon-namespace",
  "native-header-use-presentation":"header-use-presentation",
  "native-header-badge-tag":"header-badge-tag",
  "native-header-badge-zero-box":"header-badge-visibility",
  "native-header-badge-class-order":"header-badge-class-order",
  "native-header-badge-class-tokens":"header-badge-class-tokens",
  "native-header-toolbar-tag":"header-toolbar-tag",
  "native-header-toolbar-zero-box":"header-toolbar-visibility",
  "native-header-toolbar-attr":"header-toolbar-attributes",
  "native-header-toolbar-class-order":"header-toolbar-class-order",
  "native-header-toolbar-class-tokens":"header-toolbar-class-tokens",
  "native-header-toolbar-placement":"header-toolbar-placement",
  "native-header-wrapper-hidden":"widget-wrapper-node-not-visible",
  "native-header-wrapper-foreign-role":"widget-wrapper-role",
  "native-header-wrapper-tag":"widget-wrapper-tag",
  "wrapper-empty-hidden":"header-absent-wrapper-node-not-visible",
  "wrapper-empty-aria-hidden":"header-absent-wrapper-hidden-or-aria",
  "wrapper-empty-opacity":"header-absent-wrapper-opacity",
  "wrapper-empty-display":"header-absent-wrapper-display",
  "wrapper-empty-visibility":"header-absent-wrapper-visibility",
  "wrapper-empty-content-visibility":"header-absent-wrapper-content-visibility",
  "wrapper-empty-disconnected":"header-absent-wrapper-disconnected",
  "wrapper-empty-foreign-editor":"header-absent-wrapper-editor",
  "native-header-unknown-attr":"header-attributes",
  "native-header-editable":"header-editable",
  "native-header-missing-editable":"header-editable",
  "native-header-wrong-class":"header-class-tokens",
  "native-header-wrong-parent":"header-parent",
  "native-header-extra-text":"header-node-count",
  "native-header-extra-child":"header-element-count",
  "native-header-hidden":"widget-control-visibility",
  "native-header-wrong-icon":"header-use-reference",
  "native-header-external-icon":"header-use-reference",
  "native-header-icon-extra-attr":"header-icon-attributes",
  "native-header-use-extra-attr":"header-use-attributes",
  "native-header-icon-extra-child":"header-icon-shape",
  "native-header-use-child":"header-use-shape",
  "native-header-badge-wrong":"header-badge-language",
  "native-header-badge-nested":"header-badge-text-shape",
  "native-header-badge-extra-text":"header-badge-text-shape",
  "native-header-badge-attr":"header-badge-attributes",
  "native-header-toolbar-marker":"header-toolbar-marker",
  "native-header-toolbar-role":"widget-toolbar",
  "native-header-toolbar-extra-node":"header-toolbar-shape",
  "native-header-toolbar-missing":"header-toolbar-shape",
  "native-header-duplicate":"header-count",
  "native-header-foreign-editable":"widget-wrapper-identity",
  "compact-run-missing-metadata":"widget-control-label",
  "compact-run-missing-type":"widget-control-label",
  "compact-run-title":"widget-control-label",
  "compact-run-extra-attr":"widget-control-label",
  "compact-run-nested":"widget-control-label",
  "compact-run-extra-node":"widget-control-label",
  "compact-run-mixed-text":"widget-control-label",
  "compact-run-extra-element":"widget-control-label",
  "compact-run-wrong-icon":"widget-icon-reference",
  "compact-run-wrong-toolbar":"widget-toolbar",
  "other-compact-label":"widget-control-label",
  "unknown-control":"widget-control-label",
  "unlabelled-control":"widget-control-label",
  "extra-body":"header-absent-wrapper-tag",
  "extra-text":"widget-uncovered-text",
  "outside-widget":"semantic-unsupported",
  "foreign-icon":"widget-icon-reference",
  "wrong-marker":"widget-editor-identity",
  "wrong-icon":"widget-icon-reference",
  "icon-query":"widget-icon-reference",
  "svg-handler":"widget-icon-attributes",
  "wrong-svg-hidden":"widget-icon-shape",
  "foreign-svg":"widget-control-label",
  "foreign-link":"header-absent-wrapper-tag",
  "unknown-media":"header-absent-wrapper-tag",
  "misnested":"widget-owner",
  "bad-hidden":"widget-control-visibility",
  "duplicate-control":"widget-control-label",
  "wrong-toolbar-role":"widget-toolbar",
  "wrong-toolbar-marker":"widget-toolbar",
  "foreign-role":"header-absent-wrapper-role",
  "role-mismatch":"widget-editor-identity",
  "foreign-span":"widget-line-content",
  "line-mismatch":"widget-line-content",
  "badge":"widget-language-badge",
};
for (const [variant,reason] of Object.entries(rejectionReasons)) {
  const bad=makeFixture(variant), observed=[];
  // Result and fail-closed rejection are unchanged; only the fixed gate is
  // emitted. Never include synthetic text or raw attribute values.
  assert.equal(ctx.proof(bad,bad,value=>observed.push(value)),"",variant);
  assert.deepEqual(observed,["structured-coverage-"+reason],variant);
}
// Every shape remains rejected; this secondary observation is fixed
// metadata only. Synthetic class, attr and text values must never leave it.
const observations={
  "native-header-observe-zero-both":{tag:"div",box:"zero-both",display:"block",ancestry:"clear",children:"empty",attrs:"none",class_kind:"absent",owner:"outer"},
  "native-header-observe-zero-width-known":{tag:"span",box:"zero-width",display:"block",ancestry:"clear",children:"empty",attrs:"generic-allowed",class_kind:"known-exact",owner:"outer"},
  "native-header-observe-zero-height-unknown":{tag:"div",box:"zero-height",display:"block",ancestry:"clear",children:"whitespace",attrs:"generic-allowed",class_kind:"unknown",owner:"outer"},
  "native-header-observe-hidden-text":{tag:"div",box:"zero-both",display:"none",ancestry:"hidden-or-aria",children:"text",attrs:"unknown",class_kind:"unknown",owner:"outer"},
  "native-header-observe-collapsed-element":{tag:"div",box:"positive",display:"block",ancestry:"visibility",children:"element",attrs:"none",class_kind:"absent",owner:"outer"},
  "native-header-observe-forbidden":{tag:"div",box:"zero-both",display:"block",ancestry:"clear",children:"empty",attrs:"forbidden",class_kind:"absent",owner:"outer"},
  "native-header-observe-contents":{tag:"div",box:"zero-both",display:"contents",ancestry:"clear",children:"element",attrs:"none",class_kind:"absent",owner:"outer"},
  "native-header-observe-over-budget":{tag:"div",box:"zero-both",display:"block",ancestry:"clear",children:"over-budget",attrs:"over-budget",class_kind:"absent",owner:"outer"},
  "native-header-observe-unavailable":{tag:"div",box:"unavailable",display:"unavailable",ancestry:"unavailable",children:"empty",attrs:"none",class_kind:"absent",owner:"outer"},
};
for(const [variant,expectedShape] of Object.entries(observations)) {
  const bad=makeFixture(variant),observed=[];
  assert.equal(ctx.proof(bad,bad,(reason,shape)=>observed.push([reason,shape])),"",variant);
  assert.deepEqual(JSON.parse(JSON.stringify(observed)),[["structured-coverage-widget-wrapper-node-not-visible",expectedShape]],variant);
  assert.equal(JSON.stringify(observed).includes("private"),false,variant);
}
const unrelated=makeFixture("native-header-foreign-editable"),otherObservations=[];
assert.equal(ctx.proof(unrelated,unrelated,(reason,shape)=>otherObservations.push([reason,shape])),"");
assert.deepEqual(JSON.parse(JSON.stringify(otherObservations)),[["structured-coverage-widget-wrapper-identity",null]]);
const observedHiddenBase={tag:"div",box:"zero-both",display:"none",ancestry:"hidden-or-aria",children:"empty",attrs:"unknown",class_kind:"absent",owner:"widget"};
const exactHidden=makeFixture("native-header-hidden-detail-empty"),exactHiddenReasons=[];
const exactHiddenProof=ctx.proof(exactHidden,exactHidden,(reason,shape)=>exactHiddenReasons.push([reason,shape]));
assert.equal(exactHiddenProof?.markdown,expected,"exact observed unique hidden empty decoration is non-rendering");
assert.deepEqual(exactHiddenReasons,[]);
assert.equal(ctx.covers(exactHiddenProof,expected),true);
assert.equal(ctx.covers(exactHiddenProof,expected.replace("print(1)","print(2)")),false);
assert.equal(ctx.covers(exactHiddenProof,expected.replace("END-TEST-17","")),false);
const knownHiddenDetails={
  "keyword":["self-hidden","hidden-only-keyword"],
  "other":["self-hidden","hidden-only-other"],
  "aria":["self-aria","aria-only-true"],
  "pair":["self-both","hidden-aria-pair"],
  "style":["self-hidden","hidden-style-pair"],
  "style-other":["self-hidden","hidden-style-other"],
  "aria-style":["self-aria","aria-style-pair"],
  "triple":["self-both","hidden-aria-style"],
  "event":["self-hidden","forbidden-event"],
  "identity":["self-hidden","forbidden-identity"],
  "interactive":["self-hidden","forbidden-interactive"],
  "unknown":["self-hidden","other-multiple"],
};
for(const [suffix,[origin,attrs]] of Object.entries(knownHiddenDetails)) {
  const bad=makeFixture("native-header-hidden-detail-"+suffix),observed=[];
  assert.equal(ctx.proof(bad,bad,(reason,shape)=>observed.push([reason,shape])),"",suffix);
  assert.deepEqual(JSON.parse(JSON.stringify(observed)),[["structured-coverage-widget-wrapper-node-not-visible",{
    ...observedHiddenBase,hidden_detail:{hidden_origin:origin,attr_shape:attrs,parent_ancestry:"clear"}
  }]],suffix);
  assert.equal(JSON.stringify(observed).includes("private"),false,suffix);
}
for(const suffix of ["text","element","forbidden","class","not-direct","parent-hidden","whitespace","comment",
  "empty-class","positive-width","positive-height","display-contents","display-block","wrong-tag","disconnected"]) {
  const bad=makeFixture("native-header-hidden-detail-"+suffix),observed=[];
  assert.equal(ctx.proof(bad,bad,(reason,shape)=>observed.push([reason,shape])),"",suffix);
  assert.equal(observed.length,1,suffix);
  assert.equal(Boolean(observed[0][1]?.hidden_detail),false,suffix);
  assert.equal(JSON.stringify(observed).includes("private"),false,suffix);
}
for(const suffix of ["multiple","multiple-unknown"]) {
  const bad=makeFixture("native-header-hidden-detail-"+suffix),observed=[];
  assert.equal(ctx.proof(bad,bad,(reason,shape)=>observed.push([reason,shape])),"",suffix);
  assert.equal(observed.length,1,suffix);
  assert.equal(observed[0][0],"structured-coverage-widget-wrapper-node-not-visible");
}
const missingHeader=makeFixture("headerless-hidden-decoration"),missingHeaderReasons=[];
assert.equal(ctx.proof(missingHeader,missingHeader,(reason,shape)=>missingHeaderReasons.push([reason,shape])),"");
assert.equal(missingHeaderReasons[0][0],"structured-coverage-header-absent-wrapper-node-not-visible");
console.log("native exact CodeMirror widget proof: full same-source Markdown and fail-closed boundaries passed");
