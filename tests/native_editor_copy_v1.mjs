import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";

const source=readFileSync("chrome_extension/content_native_content_v1.js","utf8");
const code="print(1)";
const longCode='message_one = "alpha example"\nmessage_two = "beta example"\nmessage_three = "gamma example"\nprint(message_one)';
const SVG="http://www.w3.org/2000/svg";
class Text {
  constructor(value){this.nodeType=3;this.nodeValue=value;this.parentElement=null;}
  get textContent(){return this.nodeValue;}
}
class Element {
  constructor(tag,children=[],attrs={},namespace="http://www.w3.org/1999/xhtml"){
    this.tagName=tag.toUpperCase();this.nodeType=1;this.childNodes=[];
    this.attributes=attrs;this.namespaceURI=namespace;this.isConnected=true;
    this.style={getPropertyValue(name){return String(this[name]||"");}};
    for(const child of children)this.append(typeof child==="string"?new Text(child):child);
  }
  append(child){this.childNodes.push(child);child.parentElement=this;return child;}
  get children(){return this.childNodes.filter(child=>child instanceof Element);}
  get textContent(){return this.childNodes.map(child=>child.textContent).join("");}
  get innerText(){return this.textContent;}
  getAttributeNames(){return Object.keys(this.attributes);}
  getAttribute(name){return Object.prototype.hasOwnProperty.call(this.attributes,name)?this.attributes[name]:null;}
  setAttribute(name,value){this.attributes[name]=String(value);}
  removeAttribute(name){delete this.attributes[name];}
  getRootNode(){return this.parentElement?.getRootNode()||this;}
  getBoundingClientRect(){return {width:100,height:100};}
  contains(node){return this===node||this.children.some(child=>child.contains(node)||child.childNodes.includes(node));}
  matches(selector){
    return selector.split(",").some(raw=>{
      const s=raw.trim();
      if(s.includes(" ")) {
        // Keep the known descendant selector in this synthetic DOM; quoted
        // spaces in attribute values are handled in the compound parser.
        if(s===".cm-content .cm-line")return this.matches(".cm-line")&&Boolean(this.parentElement?.closest(".cm-content"));
      }
      if(s==="*")return true;
      const tag=s.match(/^[a-z][\w-]*/i)?.[0];
      if(tag&&tag.toUpperCase()!==this.tagName)return false;
      const classes=[...s.replace(/\[[^\]]+\]/g,"").matchAll(/\.([\w-]+)/g)];
      if(classes.some(([,c])=>!(this.getAttribute("class")||"").split(/\s+/).includes(c)))return false;
      const attrs=[...s.matchAll(/\[([\w-]+)(?:([*^$~|]?=)['"]?([^'"\]]*)['"]?)?\]/g)];
      if(!tag&&!classes.length&&!attrs.length)return false;
      return attrs.every(([,name,op,value])=>{
        const actual=this.getAttribute(name);
        return actual!==null&&(!op||(op==="="&&actual===value)||(op==="*="&&actual.includes(value))||(op==="^="&&actual.startsWith(value)));
      });
    });
  }
  closest(selector){for(let node=this;node;node=node.parentElement)if(node.matches(selector))return node;return null;}
  querySelectorAll(selector){
    const result=[];
    const walk=node=>{for(const child of node.children){if(child.matches(selector))result.push(child);walk(child);}};
    walk(this);return result;
  }
  querySelector(selector){return this.querySelectorAll(selector)[0]||null;}
}
function fixture(mode="good") {
  const text=mode==="react"?longCode:code;
  const lines=text.split("\n").map(line=>new Element("div",[line],{class:"cm-line"}));
  const content=new Element("div",lines,{class:"cm-content",contenteditable:"true",role:"textbox","aria-label":"Edit code","data-language":"python"});
  const editor=new Element("div",[content],{class:"cm-editor"});
  const sprite="/cdn/assets/startup-v2/optimized/assets/icons-"+"a".repeat(32)+".svg#codex-icon-square-on-square-light-20";
  const use=new Element("use",[],{href:sprite,fill:"currentColor"},SVG);
  const icon=new Element("svg",[use],{"aria-hidden":"true",focusable:"false"},SVG);
  const copy=new Element("button",[icon],{"aria-label":"Copy code",class:"native-icon","data-state":"closed",type:"button"});
  const wrap=new Element("button",[],{"aria-label":"Enable word wrap","aria-pressed":"false"});
  const run=new Element("button",[],{"aria-label":"Run code"});
  const scroll=new Element("button",[],{"aria-label":"Scroll to bottom","aria-hidden":"true",tabindex:"-1"});
  const toolbar=new Element("div",[wrap,copy,run],{"data-code-block-controls":"",role:"presentation",class:"toolbar"});
  const inner=new Element("div",[toolbar,editor,scroll],{"data-code-block":"true","data-language":"python","data-markdown-copy":"","data-search-result-target":"","data-theme":"dark"});
  const outer=new Element("div",[inner],{"data-chatgpt-copy-code":text,"data-language":"python"});
  const widget=new Element("div",[outer],{"data-client-defined-widget":"code_block"});
  const root=new Element("div",[widget],{"data-chatgpt-selection-message-id":"11111111-1111-1111-1111-111111111111"});
  if(mode==="wrong-marker")outer.attributes["data-chatgpt-copy-code"]="print(2)";
  if(mode==="wrong-source")outer.attributes["data-chatgpt-copy-code"]=code;
  if(mode==="multiple-markers")widget.append(new Element("div",[],{"data-chatgpt-copy-code":code}));
  if(mode==="multiple-blocks")widget.append(new Element("div",[],{"data-code-block":"true"}));
  if(mode==="multiple-editors")inner.append(new Element("div",[new Element("div",[new Element("div",[code],{class:"cm-line"})],{class:"cm-content"})],{class:"cm-editor"}));
  if(mode==="nested-widget")widget.append(new Element("div",[],{"data-client-defined-widget":"other"}));
  if(mode==="ancestor-widget"){
    root.childNodes=[];
    root.append(new Element("div",[widget],{"data-client-defined-widget":"other"}));
  }
  if(mode==="non-direct-marker"){
    widget.childNodes=[];
    widget.append(new Element("div",[outer]));
  }
  if(mode==="virtualized")editor.append(new Element("div",[],{class:"cm-gap"}));
  if(mode==="wrong-label")copy.attributes["aria-label"]="Copy";
  if(mode==="unsupported-icon")copy.append(new Element("span",["unexpected"]));
  if(mode==="duplicate-copy")toolbar.append(new Element("button",[],{"aria-label":"Copy code"}));
  if(mode==="duplicate-outside")outer.append(new Element("button",[],{"aria-label":"Copy code"}));
  if(mode==="foreign-button")outer.append(new Element("button",[],{"aria-label":"Other"}));
  if(mode==="foreign-role-button")outer.append(new Element("div",[],{role:"button","aria-label":"Copy code"}));
  if(mode==="unknown-button-attr")copy.attributes.onclick="bad";
  if(mode==="unknown-data-attr")copy.attributes["data-private"]="bad";
  if(mode==="wrong-type")copy.attributes.type="submit";
  if(mode==="unexpected-title")copy.attributes.title="Copy code";
  if(mode==="wrong-toolbar-role")toolbar.attributes.role="group";
  if(mode==="missing-toolbar-marker")delete toolbar.attributes["data-code-block-controls"];
  if(mode==="wrong-toolbar-owner"){
    toolbar.childNodes=toolbar.childNodes.filter(node=>node!==copy);
    outer.append(copy);
  }
  if(mode==="unknown-svg-attr")icon.attributes.onclick="bad";
  if(mode==="unknown-use-attr")use.attributes["xlink:href"]=sprite;
  if(mode==="external-href")use.attributes.href="https://example.invalid/icon.svg#codex-icon-square-on-square-light-20";
  if(mode==="malformed-href")use.attributes.href=sprite.replace("icons-","icons-../");
  if(mode==="wrong-icon")use.attributes.href=sprite.replace("square-on-square","play");
  if(mode==="missing-href")delete use.attributes.href;
  if(mode==="unsafe-fill")use.attributes.fill="url(https://example.invalid/icon.svg)";
  if(mode==="focusable-icon")icon.attributes.focusable="true";
  if(mode==="incorrect-icon-hidden")icon.attributes["aria-hidden"]="false";
  if(mode==="malformed-width")icon.attributes.width="url(https://example.invalid/)";
  if(mode==="malformed-viewbox")icon.attributes.viewBox="0 0 -20 20";

  if(mode==="wrong-language")content.attributes["data-language"]="javascript";
  if(mode==="hidden")copy.style.opacity="0";
  if(mode==="foreign-pre"||mode==="unresolved")root.append(new Element("pre",["foreign source"]));
  if(mode==="legacy"){
    root.childNodes=[];
    root.append(new Element("button",[],{"aria-label":"Copy code"}));
    root.append(new Element("pre",[code]));
  }
  return {root,editor,copy};
}
function flatten(root){
  const stack=[root],nodes=[];
  while(stack.length){const n=stack.pop();nodes.push(n);stack.push(...(n.children||[]));}
  return nodes;
}
async function capture(mode) {
  const dom=fixture(mode),sent=[];
  const ctx={Element,Node:{TEXT_NODE:3},Date,setTimeout,clearTimeout,TextEncoder,URL,
    crypto:{randomUUID:()=>"a".repeat(32)},
    getComputedStyle:element=>({display:"block",visibility:"visible",opacity:"1",...element.style}),
    __CHAT2API_NATIVE_DOM_EVIDENCE_V1__:{replyRoots:()=>({
      scope:mode==="wrong-scope"?"roleless_reply_siblings":"verified_native_assistant_selection",roots:[dom.root]
    })},
    chrome:{runtime:{sendMessage:async m=>{
      sent.push(m);
      if(m.type==="chat2api.native.editor.read-v297"){
        assert.match(m.request_id,/^req_[a-f0-9]{32}$/);assert.match(m.probe,/^[a-f0-9]{32}$/);
        if(mode==="unresolved"||mode==="foreign-pre")return {ok:false,reason:"editor-view-not-found"};
        const text=mode==="wrong-source"?"print(2)":mode==="react"?longCode:code;
        return {ok:true,source:mode==="react"?"react-owned-code-v302":"codemirror-state-v297",text,length:text.length};
      }
      return {ok:true,committed:true};
    }}}
  };
  runInNewContext(source,ctx);
  const active={requestId:"req_"+"b".repeat(32),submitStartedAt:Date.now(),lastCandidateNode:dom.root,
    nativeMessageIdentityBound:mode!=="unbound",nativeVerifiedReplyScope:dom.root};
  await ctx.__CHAT2API_NATIVE_CONTENT_V1__.capture(active,true);
  const event=sent.find(m=>m.event?.type==="chat.native.snapshot")?.event;
  const nodes=event?flatten(event.snapshot.root):[];
  return {active, nodes, copies:nodes.filter(node=>node.control?.kind==="copy")};
}
const good=await capture("good");
assert.equal(good.active.nativeEditorStateCandidateCount,1);
assert.equal(good.active.nativeEditorStateResolvedCount,1);
assert.equal(good.active.nativeFinalCaptureCommitted,true);
assert.ok(good.nodes.some(n=>n.tag==="pre")&&good.nodes.some(n=>n.text===code));
assert.equal(good.copies.length,1,"full request-owned editor state must supply same-widget inert Copy");
assert.deepEqual(JSON.parse(JSON.stringify(good.copies[0].control)),{kind:"copy",label:"Copy code",text:code});
assert.equal(good.copies[0].interaction_id,undefined,"never click the upstream button");
const react=await capture("react");
assert.equal(react.active.nativeEditorStateResolvedCount,1);
assert.equal(react.active.nativeEditorReactRecovered,1);
assert.equal(react.active.nativeFinalCaptureCommitted,true);
assert.ok(react.nodes.some(n=>n.text===longCode));
assert.equal(react.copies.length,1);
assert.equal(react.copies[0].control.text,longCode);
for(const mode of ["wrong-marker","wrong-source","multiple-markers","multiple-blocks","multiple-editors","nested-widget","ancestor-widget","non-direct-marker",
  "virtualized","wrong-label","unsupported-icon","wrong-language","hidden","foreign-pre","unresolved","wrong-scope","unbound",
  "duplicate-copy","duplicate-outside","foreign-button","foreign-role-button","unknown-button-attr","unknown-data-attr","wrong-type","unexpected-title",
  "wrong-toolbar-role","missing-toolbar-marker","wrong-toolbar-owner","unknown-svg-attr","unknown-use-attr","external-href","malformed-href",
  "wrong-icon","missing-href","unsafe-fill","focusable-icon","incorrect-icon-hidden","malformed-width","malformed-viewbox"]){
  const result=await capture(mode);
  assert.equal(result.copies.length,0,mode+" must not borrow or fabricate Copy");
}
const legacy=await capture("legacy");
assert.equal(legacy.copies.length,1,"legacy real PRE Copy unchanged");
assert.equal(legacy.copies[0].control.text,code);
console.log("Exact native capture: trusted same-widget Copy, unrelated PRE/ambiguous/unresolved rejection, legacy PRE parity");
