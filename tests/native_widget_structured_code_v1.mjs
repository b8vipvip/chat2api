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
  if(variant==="conflicting-label")run.attrs.title="private title";
  if(variant==="form-association")run.attrs.form="private form";
  if(variant==="formaction")run.attrs.formaction="private action";
  if(variant==="aria-controls")run.attrs["aria-controls"]="private id";
  if(variant==="aria-labelledby")run.attrs["aria-labelledby"]="private id";
  if(variant==="aria-describedby")run.attrs["aria-describedby"]="private id";
  if(variant==="aria-haspopup")run.attrs["aria-haspopup"]="true";
  if(variant==="bad-type")run.attrs.type="submit";
  if(variant==="bad-role")run.attrs.role="menuitem";
  if(variant==="bad-pressed")run.attrs["aria-pressed"]="false";
  if(variant==="bad-wrap-pressed")wrap.attrs["aria-pressed"]="mixed";
  if(variant==="run-text")run.append(new Text("Run"));
  if(variant==="copy-text")copy.append(new Text("private text"));
  if(variant==="missing-copy")chrome.childNodes.splice(chrome.childNodes.indexOf(copy),1);
  if(variant==="missing-multiple")chrome.childNodes.splice(1,2);
  if(variant==="unknown-control")run.attrs["aria-label"]="Open history";
  if(variant==="unlabelled-control")delete run.attrs["aria-label"];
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
  getComputedStyle:node=>({visibility:"visible",display:"block",opacity:"1",contentVisibility:"visible",...node.style}),
  visible:node=>node?.getAttribute?.("hidden")===null,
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
  "foreign-editable":"widget-wrapper-structure",
  "nested-line":"widget-line-shape",
  "hidden-line":"widget-line-shape",
  "unknown-control":"control-unknown-label",
  "unlabelled-control":"control-no-label",
  "conflicting-label":"control-run-label-conflict",
  "form-association":"control-run-form-association",
  "formaction":"control-run-form-association",
  "aria-controls":"control-run-aria-controls",
  "aria-labelledby":"control-run-aria-labelledby",
  "aria-describedby":"control-run-aria-describedby",
  "aria-haspopup":"control-run-aria-haspopup",
  "bad-type":"control-run-type",
  "bad-role":"control-run-role",
  "bad-pressed":"control-run-pressed",
  "bad-wrap-pressed":"control-wrap-pressed",
  "run-text":"control-run-text-mismatch",
  "copy-text":"control-copy-text-mismatch",
  "missing-copy":"control-missing-copy",
  "missing-multiple":"control-missing-multiple",
  "extra-body":"widget-wrapper-structure",
  "extra-text":"widget-uncovered-text",
  "outside-widget":"semantic-unsupported",
  "foreign-icon":"widget-icon-reference",
  "wrong-marker":"widget-editor-identity",
  "wrong-icon":"widget-icon-reference",
  "icon-query":"widget-icon-reference",
  "svg-handler":"widget-icon-attributes",
  "wrong-svg-hidden":"widget-icon-shape",
  "foreign-svg":"control-run-text-mismatch",
  "foreign-link":"widget-wrapper-structure",
  "unknown-media":"widget-wrapper-structure",
  "misnested":"widget-owner",
  "bad-hidden":"widget-control-visibility",
  "duplicate-control":"control-run-duplicate",
  "wrong-toolbar-role":"widget-toolbar",
  "wrong-toolbar-marker":"widget-toolbar",
  "foreign-role":"widget-wrapper-structure",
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
console.log("native exact CodeMirror widget proof: full same-source Markdown and fail-closed boundaries passed");
