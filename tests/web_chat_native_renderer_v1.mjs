import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import vm from "node:vm";

const source = await readFile(new URL("../app/chat_native_renderer_v1.js", import.meta.url), "utf8");
const stylesheet = await readFile(new URL("../app/chat_client_v1.css", import.meta.url), "utf8");
class FakeElement {
  constructor(tagName) {
    this.tagName=tagName; this.childNodes=[]; this.style={}; this.attributes={};
    this.parentElement=null; this.className=""; this.disabled=false; this.dataset={};
    this.classList={
      contains:name=>String(this.className||"").split(/\s+/).includes(name),
      add:name=>{if(!this.classList.contains(name))this.className=[this.className,name].filter(Boolean).join(" ");},
      remove:name=>{this.className=String(this.className||"").split(/\s+/).filter(item=>item&&item!==name).join(" ");},
    };
  }
  get textContent() {
    return String(this._textContent || "") + this.childNodes.map(child=>String(child?.textContent || "")).join("");
  }
  set textContent(value) {
    this.childNodes=[];
    this._textContent=String(value);
  }
  appendChild(node) { if(node && typeof node==="object"){node.remove?.();node.parentElement=this;} this.childNodes.push(node); return node; }
  append(...nodes) { for(const node of nodes)this.appendChild(node); }
  remove() { if(this.parentElement){const parent=this.parentElement;parent.childNodes=parent.childNodes.filter(child=>child!==this);this.parentElement=null;} }
  get isConnected() { if(typeof this._isConnected==="boolean")return this._isConnected; for(let node=this;node;node=node.parentElement)if(node===document.body)return true; return false; }
  set isConnected(value) { this._isConnected=Boolean(value); }
  matches(selector) {
    if(selector===":disabled")return this.disabled===true || this.getAttribute("disabled")!==null;
    return selector!==":hover";
  }
  replaceChildren(...nodes) { this.childNodes=[]; this.append(...nodes); }
  setAttribute(name,value) { this.attributes[name]=value; }
  getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attributes,name)?this.attributes[name]:null; }
  getBoundingClientRect() { return this.rect||{left:0,top:0,width:100,height:20}; }
  removeAttribute(name) { delete this.attributes[name]; }
  addEventListener(name,callback) { this.events??={}; this.events[name]=callback; }
  contains(node) { return this===node || this.childNodes.some(child=>child===node || child?.contains?.(node)); }
  querySelectorAll(selector) {
    const selectors=String(selector).split(",").map(item=>item.trim());
    const matches=node=>selectors.some(item=>{
      if(item.startsWith("."))return String(node.className||"").split(/\s+/).includes(item.slice(1));
      const role=item.match(/^\[role=['"]([^'"]+)['"]\]$/);
      if(role)return node.getAttribute?.("role")===role[1];
      return node.tagName?.toLowerCase()===item.toLowerCase();
    });
    const result=[];
    const visit=node=>{for(const child of node.childNodes||[])if(child && typeof child==="object"){
      if(child.tagName && matches(child))result.push(child);
      if(child.childNodes)visit(child);
    }};
    visit(this);
    return result;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0]||null; }
  closest(selector) {
    const matches=node=>{
      if(selector.startsWith("."))return String(node.className||"").split(/\s+/).includes(selector.slice(1));
      const role=selector.match(/^\[role=['"]([^'"]+)['"]\]$/);
      return role ? node.getAttribute?.("role")===role[1] : node.tagName?.toLowerCase()===selector.toLowerCase();
    };
    for(let node=this;node;node=node.parentElement)if(matches(node))return node;
    return null;
  }
  focus(options) { document.activeElement=this; this.focusOptions=options; }
  dispatchEvent(event) { event.target??=document.activeElement||this; return this.events?.[event.type]?.(event); }
  click() { return this.events?.click?.({preventDefault(){},stopPropagation(){}}); }
}
const windowListeners=new Map();
const documentListeners=new Map();
const document = {
  visibilityState:"visible",
  body:new FakeElement("body"),
  addEventListener:(name,callback)=>documentListeners.set(name,callback),
  createElement:(tag)=>new FakeElement(tag),
  createElementNS:(_namespace,tag)=>new FakeElement(tag),
  createTextNode:(text)=>({nodeType:3,textContent:String(text)}),
  activeElement:null,
};
const window = {
  location:{origin:"https://chat.example"},
  innerWidth:1024,
  innerHeight:768,
  addEventListener:(name,callback)=>windowListeners.set(name,callback),
  removeEventListener:(name,callback)=>{if(windowListeners.get(name)===callback)windowListeners.delete(name);},
};
vm.runInNewContext(source, {window, URL, document});
const renderer = window.Chat2APINativeRendererV1;
assert(renderer && renderer.validateSnapshot);
{
  const host = new FakeElement("div");
  const preview = {version:1, revision:1, finality:"live-provisional", assets:[], files:[],
    root:{tag:"div", children:[{tag:"p", text:"Synthetic partial reply"}]}};
  assert.equal(renderer.renderNativeSnapshot(host,preview),true);
  assert.match(host.querySelector(".native-delivery-state").textContent,/最终校验中/);
  assert.equal(renderer.renderNativeSnapshot(host,preview,[],null,{interruptedPreview:true}),true);
  assert.equal(host.querySelectorAll(".native-delivery-state").length,1);
  assert.match(host.querySelector(".native-delivery-state").textContent,/请求中断.*未确认完整/);
  assert.doesNotMatch(host.querySelector(".native-delivery-state").textContent,/最终校验中/);
  assert.match(host.querySelector(".native-rich-root").textContent,/Synthetic partial reply/);
  assert.equal(renderer.renderNativeSnapshot(host,{...preview, finality:"verified-final"},[],null,
    {interruptedPreview:true}),true);
  assert.match(host.querySelector(".native-delivery-state").textContent,/终态快照已校验/);
}


{
  // A server-sanitized interrupted code preview must remain inert after
  // rendering. The real .475 fixture produced local wrap/copy controls despite
  // having no interactive nodes; archived references also synthesized a link.
  const fixture={
    version:1,revision:8,finality:"live-provisional",assets:[],files:[],interrupted_preview:true,
    root:{tag:"div",children:[
      {tag:"span",text:"Python"},
      {tag:"pre",children:[{tag:"code",text:'print("preview")'}]},
    ]},
  };
  const references=[{url:"https://example.org/preview-reference",title:"Unverified reference"}];
  const host=new FakeElement("div");
  assert.equal(renderer.validateSnapshot(fixture),true);
  assert.equal(renderer.renderNativeSnapshot(host,fixture,references,null,{interruptedPreview:true}),true);
  assert.match(host.querySelector(".native-delivery-state").textContent,/请求中断.*未确认完整/);
  assert.match(host.querySelector("code").textContent,/print\("preview"\)/);
  assert.equal(host.querySelectorAll("pre").length,1);
  assert.equal(host.querySelectorAll("button").length,1,"only the local accessible wrap toggle remains");
  assert.equal(host.querySelectorAll(".native-code-wrap-toggle").length,1);
  assert.equal(host.querySelectorAll(".native-code-copy").length,0);
  assert.equal(host.querySelectorAll("a,img,video,audio,canvas,input,form").length,0,
    "the renderer must not synthesize links, copy or remote actions for an interrupted projection");
  assert.equal(host.querySelectorAll(".native-code-language").length,1);
  const liveHost=new FakeElement("div");
  assert.equal(renderer.renderNativeSnapshot(liveHost,fixture,references,null),true);
  assert.equal(liveHost.querySelectorAll(".native-code-wrap-toggle").length,1);
  assert.equal(liveHost.querySelectorAll(".native-code-copy").length,1);
  assert.equal(liveHost.querySelectorAll(".native-source-reference").length,1);
  const finalHost=new FakeElement("div");
  assert.equal(renderer.renderNativeSnapshot(finalHost,{...fixture,finality:"verified-final"},references,null,
    {interruptedPreview:true}),true);
  assert.match(finalHost.querySelector(".native-delivery-state").textContent,/终态快照已校验/);
  assert.equal(finalHost.querySelectorAll(".native-code-copy").length,1);
  for (const stale of [
    {...fixture,assets:["https://chat.example/api/media/media_123456/token_12345678"]},
    {...fixture,files:[{filename:"preview.txt",status:"processing"}]},
    {...fixture,root:{tag:"div",children:[{tag:"a",href:"https://example.org/stale",text:"Old link"}]}},
    {...fixture,root:{tag:"div",children:[{tag:"button",control:{kind:"copy",label:"Copy",text:"old"}}]}},
  ]) {
    assert.equal(renderer.validateSnapshot(stale),true,"control fixture must be valid for the non-interrupted lane");
    assert.equal(renderer.renderNativeSnapshot(new FakeElement("div"),stale,[],null,{interruptedPreview:true}),false,
      "unexpected live envelopes and interactive nodes must fail closed in the interrupted lane");
  }
}

assert.match(source,/createElementNS/);
assert.doesNotMatch(source,/\.innerHTML\s*=/);

const good = {
  version:1, revision:3, finality:"verified-final",
  assets:["https://chat.example/api/media/media_123456/token_12345678"],
  files:[
    {filename:"voice.mp3",url:"https://chat.example/api/generated-files/abcdef/token_12345678",
      bytes:120,mime_type:"audio/mpeg",status:"ready"},
    {filename:"clip.mp4",url:"https://chat.example/api/generated-files/ghijkl/token_abcdefgh",
      bytes:240,mime_type:"video/mp4",status:"ready"}
  ],
  root:{tag:"div",children:[
    {tag:"svg",attrs:{viewBox:"0 0 10 10"},children:[
      {tag:"path",attrs:{d:"M0 0 L10 10",stroke:"#123456"}}
    ]},
    {tag:"math",math_attrs:{display:"block",displaystyle:"true",scriptlevel:"0",mathvariant:"normal",mathsize:"1.25em"},children:[
      {tag:"mrow",children:[
        {tag:"mfrac",math_attrs:{linethickness:"0.08em",bevelled:"false"},
          children:[{tag:"mi",text:"x"},{tag:"mi",text:"y"}]},
        {tag:"mo",math_attrs:{stretchy:"true",largeop:"true",lspace:"0.2em"},text:"="},
        {tag:"mn",text:"1"}
      ]},
      {tag:"mtable",math_attrs:{columnalign:"left center",rowspacing:"0.5em 1em",frame:"solid",equalrows:"true"},
        children:[{tag:"mtr",math_attrs:{rowalign:"center"},children:[
          {tag:"mtd",math_attrs:{columnspan:"2",rowspan:"2",columnalign:"center"},
            children:[{tag:"mrow",children:[{tag:"mi",text:"a"}]}]}
        ]}]},
      {tag:"mfenced",math_attrs:{open:"(",close:")",separators:",;"},
        children:[{tag:"mphantom",children:[{tag:"mn",text:"0"}]}]},
      {tag:"semantics",children:[{tag:"mrow",children:[{tag:"mi",text:"x"}]},
        {tag:"annotation",math_attrs:{encoding:"application/x-tex"},text:"\\frac{x}{y}"}]}
    ]},
    {tag:"a",href:"https://example.org/citation",children:[{tag:"span",text:"citation"}]}
  ]}
};
assert.equal(renderer.validateSnapshot(good),true);
const validZeroRowSpan = structuredClone(good);
validZeroRowSpan.root.children.push({tag:"table",children:[{tag:"tbody",children:[{tag:"tr",children:[{tag:"td",row_span:0,text:"span"}]}]}]});
assert.equal(renderer.validateSnapshot(validZeroRowSpan),true);
const invalidOneRowSpan = structuredClone(good);
invalidOneRowSpan.root.children.push({tag:"table",children:[{tag:"tbody",children:[{tag:"tr",children:[{tag:"td",row_span:1,text:"span"}]}]}]});
assert.equal(renderer.validateSnapshot(invalidOneRowSpan),false);
assert.equal(renderer.safeMediaUrl(good.assets[0]),good.assets[0]);
assert.equal(renderer.safeMediaUrl("https://evil.example/api/media/media_123456/token_12345678"),"");
assert.equal(renderer.safeMediaUrl("https://chat.example/evil.svg"),"");
assert.equal(renderer.safeGeneratedFileUrl("https://chat.example/api/generated-files/abcdef/short"),"");
assert.equal(renderer.safeGeneratedFileUrl("https://chat.example/api/generated-files/abcdef/token_12345678"),"https://chat.example/api/generated-files/abcdef/token_12345678");
assert.equal(renderer.safeExternalLinkUrl("https://example.org/citation"),"https://example.org/citation");
assert.equal(renderer.safeExternalLinkUrl("javascript:alert(1)"),"");
assert.equal(renderer.safeExternalLinkUrl("https://127.0.0.1/admin"),"");
assert.equal(renderer.safeExternalLinkUrl("https://chat.example/internal"),"");
assert.equal(renderer.safeExternalLinkUrl("http://example.org/insecure"),"");

const unsafeLink = structuredClone(good);
unsafeLink.root.children.push({tag:"a",href:"javascript:alert(1)",text:"unsafe"});
assert.equal(renderer.validateSnapshot(unsafeLink),false);
const unsafeHrefOnDiv = structuredClone(good);
unsafeHrefOnDiv.root.href = "https://example.org";
assert.equal(renderer.validateSnapshot(unsafeHrefOnDiv),false);
const unsafeMathAttribute = structuredClone(good);
unsafeMathAttribute.root.children[1].math_attrs = {onclick:"alert(1)"};
assert.equal(renderer.validateSnapshot(unsafeMathAttribute),false);
const negativeMathSize = structuredClone(good);
negativeMathSize.root.children[1].math_attrs = {mathsize:"-1em"};
assert.equal(renderer.validateSnapshot(negativeMathSize),false);
const unsafeMathSize = structuredClone(good);
unsafeMathSize.root.children[1].math_attrs = {mathsize:"1.25em;position:fixed"};
assert.equal(renderer.validateSnapshot(unsafeMathSize),false);
unsafeMathSize.root.children[1].math_attrs = {mathsize:"thinmathspace"};
assert.equal(renderer.validateSnapshot(unsafeMathSize),false);
const unsafeMathValue = structuredClone(good);
unsafeMathValue.root.children[1].children[0].children[0].math_attrs = {
  linethickness:"0.08em;position:fixed"
};
assert.equal(renderer.validateSnapshot(unsafeMathValue),false);
const wrongMathAttributeScope = structuredClone(good);
wrongMathAttributeScope.root.children[1].math_attrs = {stretchy:"true"};
assert.equal(renderer.validateSnapshot(wrongMathAttributeScope),false);

const renderedHost = new FakeElement("host");
assert.equal(renderer.renderNativeSnapshot(renderedHost,good,[
  {id:"turn0search0",url:"https://docs.python.org/3/",title:"Python docs",snippet:"Official documentation"},
  {id:"bad<script>",url:"https://evil.example/source",title:"Unsafe ID"},
  {id:"turn0private",url:"https://127.0.0.1/private",title:"Private URL"},
]),true);
function findTag(node,tag) {
  if (node && node.tagName === tag) return node;
  for (const child of node?.childNodes || []) {
    const found = findTag(child,tag);
    if (found) return found;
  }
  return null;
}
function findClass(node,className) {
  if (node && String(node.className||"").split(/\s+/).includes(className)) return node;
  for (const child of node?.childNodes || []) {
    const found=findClass(child,className);
    if(found)return found;
  }
  return null;
}

const visualFidelitySnapshot={
  version:1,revision:4,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[{
    tag:"div",
    style:{display:"grid",gridTemplateColumns:"250.65625px 250.671875px 250.671875px",gap:"8px"},
    children:[{
      tag:"span",
      style:{color:"#008000",backgroundColor:"#e6f4ea",borderColor:"#b7dfc2",borderWidth:"1px"},
      text:"比较普遍"
    }]
  }]}
};
assert.equal(renderer.validateSnapshot(visualFidelitySnapshot),true);
const visualFidelityHost=new FakeElement("host");
assert.equal(renderer.renderNativeSnapshot(visualFidelityHost,visualFidelitySnapshot),true);
const restoredGrid=findClass(visualFidelityHost,"native-layout-container");
assert.equal(restoredGrid.style.gridTemplateColumns,
  "minmax(0,250.65625fr) minmax(0,250.671875fr) minmax(0,250.671875fr)");
const restoredLabel=findTag(visualFidelityHost,"span");
assert.equal(restoredLabel.style.color,"#008000");
assert.equal(restoredLabel.style.backgroundColor,"#e6f4ea");

assert.equal(restoredLabel.style.borderColor,"#b7dfc2");
assert.ok(findClass(renderedHost,"native-reply-flow"),
  "an unstyled top-level DIV remains a transport envelope");

// A native card can be the top-level reply node or a nested prose-shaped DIV.
// Both forms must retain their real border, background and padding.
const rootCardSnapshot={
  version:1,revision:6,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",style:{
    backgroundColor:"#f8fafc",borderColor:"#d7dee8",borderWidth:"1px",
    borderStyle:"solid",borderRadius:"12px",padding:"16px 18px",
    color:"#202124",colorSource:"authored"
  },children:[{tag:"p",text:"已成功写入 GitHub"}]}
};
assert.equal(renderer.validateSnapshot(rootCardSnapshot),true);
const rootCardHost=new FakeElement("host");
assert.equal(renderer.renderNativeSnapshot(rootCardHost,rootCardSnapshot),true);
const restoredRootCard=findClass(rootCardHost,"native-layout-container");
assert.ok(restoredRootCard,"styled root DIV must be rendered as a native card");
assert.equal(restoredRootCard.classList.contains("native-reply-flow"),false);
assert.equal(restoredRootCard.style.backgroundColor,"#f8fafc");
assert.equal(restoredRootCard.style.borderColor,"#d7dee8");
assert.equal(restoredRootCard.style.borderWidth,"1px");
assert.equal(restoredRootCard.style.borderStyle,"solid");
assert.equal(restoredRootCard.style.borderRadius,"12px");
assert.equal(restoredRootCard.style.padding,"16px 18px");
assert.equal(restoredRootCard.style.color,"#202124");

const positionedCardSnapshot={
  version:1,revision:10,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",style:{
    position:"relative",backgroundColor:"#ffffff",borderColor:"#d7dee8",
    borderWidth:"1px",borderStyle:"solid",padding:"12px"
  },children:[{
    tag:"a",href:"https://example.org/design.png",
    style:{position:"absolute",top:"12px",right:"8px",bottom:"4px",left:"16px"},
    text:"下载设计稿"
  }]}
};
assert.equal(renderer.validateSnapshot(positionedCardSnapshot),true);
const positionedCardHost=new FakeElement("host");
assert.equal(renderer.renderNativeSnapshot(positionedCardHost,positionedCardSnapshot),true);
const positionedCard=findClass(positionedCardHost,"native-layout-container");
const positionedLink=findTag(positionedCardHost,"a");
assert.equal(positionedCard.style.position,"relative");
assert.equal(positionedLink.style.position,"absolute");
assert.equal(positionedLink.style.top,"12px");
assert.equal(positionedLink.style.right,"8px");
assert.equal(positionedLink.style.bottom,"4px");
assert.equal(positionedLink.style.left,"16px");
const unsafePositionedCard=structuredClone(positionedCardSnapshot);
unsafePositionedCard.root.children[0].style.position="fixed";
assert.equal(renderer.validateSnapshot(unsafePositionedCard),false);

const typographyOnlySnapshot={
  version:1,revision:8,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",style:{
    fontSize:"14px",lineHeight:"21px",letterSpacing:"0.2px",
    fontWeight:"600",typographySource:"authored"
  },children:[{tag:"p",text:"原生字体层级和行距"}]}
};
assert.equal(renderer.validateSnapshot(typographyOnlySnapshot),true);
const rootAuthoredTypographyHost=new FakeElement("host");
assert.equal(renderer.renderNativeSnapshot(rootAuthoredTypographyHost,typographyOnlySnapshot),true);
const typographyRoot=findClass(rootAuthoredTypographyHost,"native-layout-container");
assert.ok(typographyRoot,"authored typography on the root must prevent wrapper flattening");
assert.equal(typographyRoot.classList.contains("native-reply-flow"),false);
assert.equal(typographyRoot.style.fontSize,"14px");
assert.equal(typographyRoot.style.lineHeight,"21px");
assert.equal(typographyRoot.style.letterSpacing,"0.2px");
assert.equal(typographyRoot.style.fontWeight,"600");

const inheritedTypographySnapshot={
  version:1,revision:9,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",style:{fontSize:"16px",lineHeight:"24px"},children:[
    {tag:"p",text:"继承的 Worker 字体尺寸"},
    {tag:"p",text:"不应固定到 Web Chat"}
  ]}
};
assert.equal(renderer.validateSnapshot(inheritedTypographySnapshot),true);
const inheritedTypographyHost=new FakeElement("host");
assert.equal(renderer.renderNativeSnapshot(inheritedTypographyHost,inheritedTypographySnapshot),true);
const inheritedRoot=findClass(inheritedTypographyHost,"native-reply-flow");
assert.ok(inheritedRoot,"unmarked computed typography remains a transport envelope");
assert.equal(inheritedRoot.style.fontSize,undefined);
assert.equal(inheritedRoot.style.lineHeight,undefined);

const nestedCardSnapshot={
  version:1,revision:7,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[{
    tag:"div",style:{
      backgroundColor:"#ffffff",borderColor:"#e2e8f0",borderWidth:"1px",
      borderStyle:"solid",borderRadius:"10px",padding:"14px 16px"
    },children:[{tag:"p",text:"项目文件：大鱼吃小鱼.py"}]
  }]}
};
assert.equal(renderer.validateSnapshot(nestedCardSnapshot),true);
const nestedCardHost=new FakeElement("host");
assert.equal(renderer.renderNativeSnapshot(nestedCardHost,nestedCardSnapshot),true);
const nestedCard=findClass(nestedCardHost,"native-layout-container");
assert.ok(nestedCard);
assert.equal(nestedCard.style.backgroundColor,"#ffffff");
assert.equal(nestedCard.style.borderColor,"#e2e8f0");
assert.equal(nestedCard.style.borderRadius,"10px");
assert.equal(nestedCard.style.padding,"14px 16px");

// Match the request-native DOM evidence: three 251px images occupy one
// 768px row with 8px gaps. A rejected fractional track used to collapse the
// restored reply into a narrow, vertically stacked image column.
const imageGridSnapshot={
  version:1,revision:5,finality:"verified-final",
  assets:[
    "https://chat.example/api/media/media_123456/token_12345678",
    "https://chat.example/api/media/media_234567/token_23456789",
    "https://chat.example/api/media/media_345678/token_34567890"
  ],
  files:[],
  root:{tag:"div",children:[{
    tag:"div",
    style:{display:"grid",gridTemplateColumns:"250.65625px 250.671875px 250.671875px",
      gridAutoFlow:"row dense",justifyItems:"stretch",gap:"8px"},
    children:[
      {tag:"div",style:{display:"grid",gridTemplateColumns:"250.65625px"},children:[
        {tag:"img",media_index:0,intrinsic_width:1024,intrinsic_height:1024,
          style:{display:"block",maxWidth:"250.65625px",aspectRatio:"250.65625 / 201",
            objectFit:"cover",objectPosition:"50% 50%",gridRowStart:"1",gridColumnStart:"1",
            flexBasis:"0px",flexGrow:"1",flexShrink:"1"}}
      ]},
      {tag:"div",style:{display:"grid",gridTemplateColumns:"250.671875px"},children:[
        {tag:"img",media_index:1,intrinsic_width:1147,intrinsic_height:860,
          style:{display:"block",maxWidth:"250.671875px",aspectRatio:"250.671875 / 201",
            objectFit:"cover",objectPosition:"50% 50%",gridRowStart:"1",gridColumnStart:"2"}}
      ]},
      {tag:"div",style:{display:"grid",gridTemplateColumns:"250.671875px"},children:[
        {tag:"img",media_index:2,intrinsic_width:1024,intrinsic_height:1024,
          style:{display:"block",maxWidth:"250.671875px",aspectRatio:"250.671875 / 201",
            objectFit:"cover",objectPosition:"50% 50%",gridRowStart:"1",gridColumnStart:"3"}}
      ]}
    ]
  }]}
};
assert.equal(renderer.validateSnapshot(imageGridSnapshot),true);
const imageGridHost=new FakeElement("host");
assert.equal(renderer.renderNativeSnapshot(imageGridHost,imageGridSnapshot),true);
const imageGridContainer=findClass(imageGridHost,"native-layout-container");
assert.equal(imageGridContainer.style.gridTemplateColumns,
  "minmax(0,250.65625fr) minmax(0,250.671875fr) minmax(0,250.671875fr)");
const restoredImages=findAll(imageGridHost,node=>node.tagName==="img");
assert.equal(restoredImages.length,3);
assert.deepEqual(restoredImages.map(node=>node.style.width),[undefined,undefined,undefined],
  "responsive images must not retain Worker viewport pixel widths");
assert.deepEqual(restoredImages.map(node=>node.style.height),[undefined,undefined,undefined],
  "responsive images must not retain Worker viewport pixel heights");
assert.deepEqual(restoredImages.map(node=>node.style.maxWidth),[
  "min(100%, 250.65625px)","min(100%, 250.671875px)","min(100%, 250.671875px)"
],"each image must keep its original slot as a responsive maximum");
assert.deepEqual(restoredImages.map(node=>node.style.aspectRatio),
  ["250.65625 / 201","250.671875 / 201","250.671875 / 201"]);
assert.deepEqual(restoredImages.map(node=>node.style.objectFit),["cover","cover","cover"]);
assert.deepEqual(restoredImages.map(node=>node.style.objectPosition),["50% 50%","50% 50%","50% 50%"]);
assert.deepEqual(restoredImages.map(node=>node.style.gridColumnStart),["1","2","3"]);
assert.equal(restoredImages[0].style.flexBasis,"0px");
assert.equal(restoredImages[0].style.flexGrow,"1");
assert.equal(restoredImages[0].style.flexShrink,"1");
assert.equal(imageGridContainer.style.gridAutoFlow,"row dense");
assert.equal(imageGridContainer.style.justifyItems,"stretch");


// Independent portrait screenshots have a common responsive width, while
// preserving the explicitly authored multi-image grid tested above.
const portraitSnapshot={version:1,revision:5,finality:"verified-final",
  assets:imageGridSnapshot.assets,files:[],root:{tag:"div",children:[
    {tag:"div",style:{width:"700px"},children:[{tag:"img",media_index:0,intrinsic_width:720,intrinsic_height:1280,style:{maxWidth:"700px"}}]},
    {tag:"p",text:"图二"},
    {tag:"div",style:{width:"320px"},children:[{tag:"img",media_index:1,intrinsic_width:360,intrinsic_height:640,style:{maxWidth:"320px"}}]},
  ]}};
const portraitHost=new FakeElement("host");
assert.equal(renderer.renderNativeSnapshot(portraitHost,portraitSnapshot),true);
const portraitImages=findAll(portraitHost,node=>node.tagName==="img");
assert.deepEqual(portraitImages.map(node=>node.style.width),["min(100%, 18rem)","min(100%, 18rem)"]);
assert.equal(portraitImages.every(node=>node.className.includes("native-standalone-image")),true);

// The wrapper alone defines an explicit slot. Use fields that can survive
// snapshot validation, and leave the image generic so it exercises the
// wrapper guard rather than the image's own object-fit guard.
const cropSlotSnapshot={...portraitSnapshot,root:{tag:"div",children:[
  {tag:"div",style:{width:"240px",aspectRatio:"1 / 1"},children:[
    {tag:"img",media_index:0,intrinsic_width:720,intrinsic_height:1280,style:{maxWidth:"240px"}}
  ]}
]}};
const cropSlotHost=new FakeElement("host");
assert.equal(renderer.validateSnapshot(cropSlotSnapshot),true);
assert.equal(renderer.renderNativeSnapshot(cropSlotHost,cropSlotSnapshot),true);
assert.equal(findClass(cropSlotHost,"native-layout-container").style.aspectRatio,"1 / 1");
assert.equal(findTag(cropSlotHost,"img").style.maxWidth,"min(100%, 240px)");
assert.equal(findAll(cropSlotHost,node=>node.className?.includes("native-standalone-image")).length,0);
const unsupportedSlot=structuredClone(cropSlotSnapshot);
unsupportedSlot.root.children[0].style.overflow="hidden";
assert.equal(renderer.validateSnapshot(unsupportedSlot),false,
  "unsupported Worker styles must still be rejected");

// Dynamic Canvas snapshots render a stable PNG fallback with a dedicated
// overlaid video canvas; the video layer must not affect static layout.
const liveCanvasHost=new FakeElement("host");
const liveCanvasSnapshot={version:1,revision:19,finality:"verified-final",assets:[],files:[],
  root:{tag:"canvas_raster",png:"iVBORw0KGgo"+"A".repeat(128),width:1920,height:1080}};
assert.equal(renderer.renderNativeSnapshot(liveCanvasHost,liveCanvasSnapshot),true);
const liveCanvasWrapper=findClass(liveCanvasHost,"native-canvas-frame");
const staticCanvasImage=findTag(liveCanvasHost,"img");
const liveVideoCanvas=findTag(liveCanvasHost,"canvas");
assert.equal(liveCanvasWrapper.className,"native-canvas-frame");
assert.equal(staticCanvasImage.className,"native-canvas-preview");
assert.equal(staticCanvasImage.width,1920);
assert.equal(liveVideoCanvas.className,"native-canvas-video-preview");
assert.equal(liveVideoCanvas.width,1920);
assert.equal(liveVideoCanvas.height,1080);
assert.equal(liveVideoCanvas.hidden,true);
assert.equal(liveVideoCanvas.attributes["data-native-frame-index"],"0");

const liveOnlyHost=new FakeElement("host");
const liveOnlySnapshot={version:1,revision:20,finality:"verified-final",assets:[],files:[],
  root:{tag:"canvas_surface",width:1280,height:720,surface_id:2}};
assert.equal(renderer.renderNativeSnapshot(liveOnlyHost,liveOnlySnapshot),true);
const liveOnlyWrapper=findClass(liveOnlyHost,"native-canvas-live-only");
const liveOnlyPlaceholder=findClass(liveOnlyHost,"native-canvas-live-placeholder");
const liveOnlyVideo=findTag(liveOnlyHost,"canvas");
assert.equal(liveOnlyWrapper.style.aspectRatio,"1280 / 720");
assert.equal(liveOnlyPlaceholder.textContent,"Canvas 实时画面正在等待可用帧");
assert.equal(liveOnlyVideo.className,"native-canvas-video-preview");
assert.equal(liveOnlyVideo.hidden,true);
assert.equal(liveOnlyVideo.attributes["data-native-frame-index"],"2");
const duplicateLiveSurface={...liveOnlySnapshot,root:{tag:"div",children:[
  {tag:"canvas_surface",width:640,height:360,surface_id:1},
  {tag:"canvas_raster",png:"iVBORw0KGgo"+"A".repeat(128),width:640,height:360,surface_id:1},
]}};
assert.equal(renderer.validateSnapshot(duplicateLiveSurface),false);

const renderedMath = findTag(renderedHost,"math");
const renderedFraction = findTag(renderedHost,"mfrac");
const renderedOperator = findTag(renderedHost,"mo");
const renderedTable = findTag(renderedHost,"mtable");
const renderedCell = findTag(renderedHost,"mtd");
const renderedFence = findTag(renderedHost,"mfenced");
const renderedAnnotation = findTag(renderedHost,"annotation");
assert.equal(renderedMath.attributes.display,"block");
assert.equal(renderedMath.attributes.displaystyle,"true");
assert.equal(renderedMath.attributes.scriptlevel,"0");
assert.equal(renderedFraction.attributes.linethickness,"0.08em");
assert.equal(renderedFraction.attributes.bevelled,"false");
assert.equal(renderedOperator.attributes.stretchy,"true");
assert.equal(renderedOperator.attributes.lspace,"0.2em");
assert.equal(renderedTable.attributes.columnalign,"left center");
assert.equal(renderedTable.attributes.rowspacing,"0.5em 1em");
assert.equal(renderedCell.attributes.columnspan,"2");
assert.equal(renderedCell.attributes.rowspan,"2");
assert.equal(renderedFence.attributes.open,"(");
assert.equal(renderedFence.attributes.close,")");
assert.equal(renderedAnnotation.attributes.encoding,"application/x-tex");
const renderedLink = findTag(renderedHost,"a");
assert.ok(renderedLink);
assert.equal(renderedLink.href,"https://example.org/citation");
assert.equal(renderedLink.target,"_blank");
assert.equal(renderedLink.rel,"noopener noreferrer nofollow");
assert.equal(renderedLink.referrerPolicy,"no-referrer");
function findAll(node,predicate,result=[]) {
  if (predicate(node)) result.push(node);
  for (const child of node?.childNodes || []) findAll(child,predicate,result);
  return result;
}
const sourceCards = findAll(renderedHost,node=>node.className==="native-source-reference");
assert.equal(sourceCards.length,1,
  "sources not represented by a native anchor must remain available in the footer");
assert.equal(sourceCards[0].href,"https://docs.python.org/3/");
assert.equal(sourceCards[0].target,"_blank");
assert.equal(sourceCards[0].rel,"noopener noreferrer nofollow");
assert.equal(sourceCards[0].referrerPolicy,"no-referrer");
assert.equal(sourceCards[0].childNodes[0].textContent,"[1] Python docs");
assert.equal(sourceCards[0].childNodes[1].textContent,"Official documentation");

const repeatedFooterHost=new FakeElement("host");
const repeatedFooterSources=[
  {id:"turnSourceA",url:"https://docs.python.org/3/",title:"Python docs",snippet:"First appearance"},
  {id:"turnSourceB",url:"https://docs.python.org:443/3/",title:"Duplicate by URL"},
  {id:"turnSourceC",url:"https://example.org/other",title:"Another source"},
];
assert.equal(renderer.renderNativeSnapshot(repeatedFooterHost,{
  version:1,revision:9,finality:"verified-final",assets:[],files:[],root:{tag:"p",text:"Reply without inline citations"}
},repeatedFooterSources),true);
const repeatedFooterCards=findAll(repeatedFooterHost,node=>node.className==="native-source-reference");
assert.deepEqual(repeatedFooterCards.map(link=>link.href),[
  "https://docs.python.org/3/","https://example.org/other",
],"distinct source IDs with the same canonical URL must not repeat in the footer");
assert.equal(repeatedFooterCards[0].childNodes[0].textContent,"[1] Python docs");
assert.equal(repeatedFooterCards[0].childNodes[1].textContent,"First appearance");
assert.equal(repeatedFooterCards[1].childNodes[0].textContent,"[3] Another source",
  "deduplication must not renumber the verified source positions");

// A ChatGPT source pill may be an inline-flex span rather than an anchor.
// Reattach all grouped public URLs as inline numbered links at that exact spot.
const sourceChipReferences=[
  {url:"https://www.old.narit.or.th/",title:"NARIT",snippet:"Thai calendar source"},
  {url:"https://library.example.org/",title:"National library",snippet:"Calendar research"},
  {url:"https://research.example.org/",title:"Calendar research",snippet:"Regional study"},
  {url:"https://archive.example.org/",title:"Archive",snippet:"Historical calendar"},
];
const sourceChipSnapshot={version:1,revision:14,finality:"verified-final",
  assets:["https://chat.example/api/media/media_123456/token_12345678"],files:[],
  root:{tag:"div",children:[{tag:"p",children:[{
    tag:"span",style:{display:"inline-flex",gap:"4px"},children:[{
      tag:"span",style:{display:"flex",flexDirection:"column"},children:[{
        tag:"div",style:{display:"flex",gap:"4px"},children:[
          {tag:"img",media_index:0,intrinsic_width:12,intrinsic_height:12,
            style:{display:"block",width:"12px",height:"12px"}},
          {tag:"span",style:{display:"flex"},children:[
            {tag:"span",text:"old.narit.or.th"}
          ]},
          {tag:"span",style:{display:"flex"},children:[
            {tag:"span",text:"+3"}
          ]}
        ]
      }]
    }]
  }]}]}};
const sourceChipHost=new FakeElement("host");
// A citation event can arrive after the native snapshot. Re-rendering with
// the request-owned references must restore the links without duplicating
// nested host-only spans from the same grouped source chip.
assert(renderer.renderNativeSnapshot(sourceChipHost,sourceChipSnapshot,[]));
assert.equal(findAll(sourceChipHost,node=>node.className==="native-inline-reference").length,0);
assert(renderer.renderNativeSnapshot(sourceChipHost,sourceChipSnapshot,sourceChipReferences));
const lateReferenceWrapper=findAll(sourceChipHost,node=>node.className==="native-source-chip-with-links")[0];
lateReferenceWrapper.events.pointerenter({pointerType:"mouse"});
const inlineSourceLinks=findAll(document.body,node=>node.className==="native-inline-reference");
assert.equal(inlineSourceLinks.length,4);
assert.deepEqual(inlineSourceLinks.map(node=>node.href),sourceChipReferences.map(item=>item.url));
const sourceChipLinkGroups=findAll(document.body,node=>node.className==="native-source-chip-links");
assert.equal(sourceChipLinkGroups.length,1,
  "nested flex wrappers must not split or duplicate one grouped source chip");
assert.equal(sourceChipLinkGroups[0].childNodes.length,4);
assert.equal(findAll(sourceChipHost,node=>node.className==="native-source-reference").length,0);
assert.equal(findAll(sourceChipHost,node=>node.className==="native-source-chip-links").length,0,
  "citation links must not remain nested inside the reply/article stacking context");
lateReferenceWrapper.events.pointerleave({pointerType:"mouse"});

// Newer source pills may show the publisher/title rather than a hostname.
const titleOnlyHost=new FakeElement("host");
const titleOnlySnapshot={version:1,revision:15,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[{tag:"p",children:[{
    tag:"span",style:{display:"inline-flex"},text:"National library"
  }]}]}};
assert(renderer.renderNativeSnapshot(titleOnlyHost,titleOnlySnapshot,[{
  url:"https://library.example.org/catalog",title:"National library",snippet:"Public catalogue"
}]));
const titleOnlyWrapper=findAll(titleOnlyHost,node=>node.className==="native-source-chip-with-links")[0];
titleOnlyWrapper.events.pointerenter({pointerType:"mouse"});
const titleOnlyLink=findAll(document.body,node=>node.className==="native-inline-reference")[0];
assert.ok(titleOnlyLink,"title-only source pill must still become a clickable citation");
assert.equal(titleOnlyLink.href,"https://library.example.org/catalog");
titleOnlyWrapper.events.pointerleave({pointerType:"mouse"});

// Generic source-count pills must recover the complete grouped reference set.
const genericSourceHost=new FakeElement("host");
const genericSourceSnapshot={version:1,revision:16,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[{tag:"p",children:[{
    tag:"span",style:{display:"inline-flex"},text:"Sources +2"
  }]}]}};
assert(renderer.renderNativeSnapshot(genericSourceHost,genericSourceSnapshot,sourceChipReferences));
const genericSourceWrapper=findAll(genericSourceHost,node=>node.className==="native-source-chip-with-links")[0];
genericSourceWrapper.events.pointerenter({pointerType:"mouse"});
const genericSourceLinks=findAll(document.body,node=>node.className==="native-inline-reference");
assert.equal(genericSourceLinks.length,3);
assert.deepEqual(genericSourceLinks.map(node=>node.href),sourceChipReferences.slice(0,3).map(item=>item.url));
genericSourceWrapper.events.pointerleave({pointerType:"mouse"});

const ambiguousGroupHost=new FakeElement("host");
const ambiguousGroupReferences=sourceChipReferences.slice(0,3).map((ref,index)=>
  index===1 ? {...ref,title:"Sources"} : ref);
assert.equal(renderer.renderNativeSnapshot(ambiguousGroupHost,genericSourceSnapshot,ambiguousGroupReferences),true);
const ambiguousGroupWrapper=findAll(ambiguousGroupHost,node=>node.className==="native-source-chip-with-links")[0];
ambiguousGroupWrapper.events.pointerenter({pointerType:"mouse"});
assert.deepEqual(findAll(document.body,node=>node.className==="native-inline-reference").map(node=>node.href),
  ambiguousGroupReferences.map(item=>item.url),
  "a generic Sources +2 label must not start at an unrelated source whose title is Sources");
ambiguousGroupWrapper.events.pointerleave({pointerType:"mouse"});

const namedSourceHost=new FakeElement("host");
const namedSourceSnapshot=structuredClone(genericSourceSnapshot);
namedSourceSnapshot.root.children[0].children[0].text="Sources";
const repeatedNamedSources=ambiguousGroupReferences.map((ref,index)=>
  index===2 ? {...ref,title:"Sources"} : ref);
assert.equal(renderer.renderNativeSnapshot(namedSourceHost,namedSourceSnapshot,repeatedNamedSources),true);
const namedSourceWrapper=findAll(namedSourceHost,node=>node.className==="native-source-chip-with-links")[0];
namedSourceWrapper.events.pointerenter({pointerType:"mouse"});
assert.deepEqual(findAll(document.body,node=>node.className==="native-inline-reference").map(node=>node.href),
  [repeatedNamedSources[1].url],
  "without a count, Sources must retain the first exact title among repeats");
namedSourceWrapper.events.pointerleave({pointerType:"mouse"});



const exactSourceHost=new FakeElement("host");
const exactSourceSnapshot=structuredClone(titleOnlySnapshot);
exactSourceSnapshot.root.children[0].children[0].text="notlibrary.example.org";
assert(renderer.renderNativeSnapshot(exactSourceHost,exactSourceSnapshot,[
  {url:"https://library.example.org/catalog",title:"National library"},
  {url:"https://notlibrary.example.org/catalog",title:"Other library"},
]));
const exactSourceWrapper=findAll(exactSourceHost,node=>node.className==="native-source-chip-with-links")[0];
assert.ok(exactSourceWrapper);
exactSourceWrapper.events.pointerenter({pointerType:"mouse"});
assert.equal(findAll(document.body,node=>node.className==="native-inline-reference")[0].href,
  "https://notlibrary.example.org/catalog","a hostname suffix must not match an unrelated source");
exactSourceWrapper.events.pointerleave({pointerType:"mouse"});

// A source title or www alias must not take the place of an exact hostname.
const rankedSourceHost=new FakeElement("host");
const rankedSourceSnapshot=structuredClone(exactSourceSnapshot);
rankedSourceSnapshot.root.children[0].children[0].text="library.example.org";
const rankedSourceReferences=[
  {url:"https://unrelated.example.org/record",title:"library.example.org"},
  {url:"https://www.library.example.org/catalog",title:"www Library"},
  {url:"https://library.example.org/catalog",title:"Library"},
];
for(const references of [rankedSourceReferences,rankedSourceReferences.slice(1)]){
  assert.equal(renderer.renderNativeSnapshot(rankedSourceHost,rankedSourceSnapshot,references),true);
  const rankedWrapper=findAll(rankedSourceHost,node=>node.className==="native-source-chip-with-links")[0];
  rankedWrapper.events.pointerenter({pointerType:"mouse"});
  assert.equal(findAll(document.body,node=>node.className==="native-inline-reference")[0].href,
    "https://library.example.org/catalog","exact hostname must outrank title and www alias matches");
  rankedWrapper.events.pointerleave({pointerType:"mouse"});
}


const uniqueSourceHost=new FakeElement("host");
assert(renderer.renderNativeSnapshot(uniqueSourceHost,genericSourceSnapshot,[
  {...sourceChipReferences[0],id:"turnDuplicateA"},
  {...sourceChipReferences[0],id:"turnDuplicateB"},
  sourceChipReferences[1],sourceChipReferences[2],
]));
const uniqueSourceWrapper=findAll(uniqueSourceHost,node=>node.className==="native-source-chip-with-links")[0];
uniqueSourceWrapper.events.pointerenter({pointerType:"mouse"});
assert.deepEqual(findAll(document.body,node=>node.className==="native-inline-reference").map(node=>node.href),
  sourceChipReferences.slice(0,3).map(item=>item.url),"duplicate URLs must not consume source group slots");
uniqueSourceWrapper.events.pointerleave({pointerType:"mouse"});

const googlePlaySourceHost=new FakeElement("host");
const googlePlaySourceSnapshot={version:1,revision:17,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[{tag:"p",children:[{
    tag:"span",style:{display:"inline-flex"},text:"Apps on Google Play+2"
  }]}]}};
const googlePlaySourceReferences=[
  {url:"https://play.google.com/store/apps/details?id=vn.calendar.one",title:"Lịch Vạn Niên 2026",snippet:"Vietnamese lunar calendar app."},
  {url:"https://play.google.com/store/apps/details?id=vn.calendar.two",title:"Lịch Âm Dương 2026",snippet:"Lunar and solar calendar."},
  {url:"https://play.google.com/store/apps/details?id=vn.calendar.three",title:"Lịch Âm Việt",snippet:"Vietnamese calendar."},
  {url:"https://docs.python.org/3/",title:"Python docs",snippet:"Not part of the Google Play source group."},
];
document.body.appendChild(googlePlaySourceHost);
assert(renderer.renderNativeSnapshot(googlePlaySourceHost,googlePlaySourceSnapshot,googlePlaySourceReferences));
const sourceChipWrapper=findAll(googlePlaySourceHost,node=>node.className==="native-source-chip-with-links")[0];
const sourceChipTrigger=findAll(googlePlaySourceHost,node=>node.className==="native-source-chip-trigger")[0];
assert.ok(sourceChipWrapper && sourceChipTrigger);
// A touch tap on the label may emit legacy compatibility mouse events.
// Only the explicit trigger should toggle the popover on a touch device.
sourceChipWrapper.events.pointerenter?.({pointerType:"touch"});
sourceChipWrapper.events.mouseenter?.({sourceCapabilities:{firesTouchEvents:true}});
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"false",
  "touch compatibility events must not open a citation hover preview");
sourceChipTrigger.click();
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"true","tap on the trigger still opens");
sourceChipTrigger.click();
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"false","second tap closes");
sourceChipWrapper.events.pointerleave({pointerType:"mouse"});
sourceChipWrapper.events.pointerenter({pointerType:"mouse"});
const googlePlaySourceLinks=findAll(document.body,node=>node.className==="native-inline-reference");
assert.equal(googlePlaySourceLinks.length,3);
assert.deepEqual(googlePlaySourceLinks.map(node=>node.href),googlePlaySourceReferences.slice(0,3).map(item=>item.url));
const googlePlayPopover=findAll(document.body,node=>node.className==="native-source-chip-links")[0];
assert.ok(googlePlayPopover);
assert.equal(googlePlayPopover.childNodes.length,3);
assert.ok(findAll(googlePlaySourceHost,node=>node.className==="native-source-chip-trigger").length===1);
assert.ok(googlePlaySourceLinks[0].childNodes.some(node=>node.textContent==="Vietnamese lunar calendar app."));
sourceChipWrapper.events.pointerleave({pointerType:"mouse"});
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"false");
const sourceChipLinks=googlePlayPopover;
assert.ok(sourceChipLinks);
sourceChipWrapper.rect={left:10,top:8,width:100,height:20};
sourceChipTrigger.click();
assert.equal(sourceChipLinks.style.top,"28px",
  "citation cards near the top of the viewport must open below the source chip");
assert.equal(sourceChipLinks.getAttribute("data-open"),"true");
assert.equal(sourceChipLinks.parentElement,document.body,
  "citation popovers must be portaled outside the reply/article stacking context");
sourceChipTrigger.click();
sourceChipLinks.rect={left:0,top:0,width:360,height:300};
sourceChipWrapper.rect={left:900,top:700,width:100,height:20};
sourceChipTrigger.click();
assert.equal(sourceChipLinks.style.top,"400px",
  "citation cards near the bottom of the viewport must open above the source chip");
assert.equal(sourceChipLinks.style.bottom,"auto");
assert.equal(sourceChipLinks.style.left,"640px");
sourceChipTrigger.click();
window.innerHeight=240;
sourceChipLinks.rect={left:0,top:0,width:360,height:300};
sourceChipWrapper.rect={left:10,top:110,width:100,height:20};
sourceChipTrigger.click();
assert.equal(sourceChipLinks.style.top,"130px",
  "when neither side fits, the larger available side must be selected");
assert.equal(sourceChipLinks.style.bottom,"auto");
assert.equal(sourceChipLinks.style.maxHeight,"102px");
sourceChipTrigger.click();
// A clipped panel's old rectangle is not its intrinsic height. After scroll,
// prefer the side that exposes more of the source list, even if the short
// old rectangle would fit on the opposite side.
window.innerHeight=300;
sourceChipLinks.scrollHeight=280;
sourceChipLinks.getBoundingClientRect=()=>({height:60});
sourceChipWrapper.rect={left:10,top:140,width:100,height:20};
sourceChipTrigger.click();
sourceChipWrapper.rect={left:10,top:200,width:100,height:20};
windowListeners.get("scroll")();
assert.equal(sourceChipLinks.style.top,"8px","citation placement must use unclipped content height");
assert.equal(sourceChipLinks.style.maxHeight,"192px");
sourceChipWrapper.rect={left:10,top:-25,width:100,height:20};
windowListeners.get("scroll")();
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"false",
  "a popover must close when its anchor leaves the viewport entirely");
assert.equal(sourceChipLinks.getAttribute("data-open"),"false");
sourceChipWrapper.rect={left:10,top:10,width:100,height:20};
sourceChipTrigger.click();
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"true","visible anchor can reopen after scrolling back");
sourceChipTrigger.click();
delete sourceChipLinks.getBoundingClientRect;
delete sourceChipLinks.scrollHeight;
window.innerWidth=320;
window.innerHeight=480;
sourceChipWrapper.rect={left:10,top:8,width:100,height:20};
sourceChipLinks.scrollHeight=600;
sourceChipTrigger.click();
assert.equal(sourceChipLinks.style.maxHeight,"240px",
  "native positioning must preserve the mobile viewport half-height cap");
assert.equal(sourceChipLinks.style.top,"28px");
window.innerHeight=800;
windowListeners.get("resize")();
assert.equal(sourceChipLinks.style.maxHeight,"300px","tall mobile viewports keep the 300px cap");
sourceChipTrigger.click();
delete sourceChipLinks.scrollHeight;
window.innerWidth=1024;
window.innerHeight=768;
assert.match(stylesheet, /\.native-source-chip-links\s*\{display:none;position:fixed;/);
assert.match(stylesheet, /\.native-source-chip-links\[data-open="true"\]\s*\{display:grid\}/);
assert.match(stylesheet,/\.native-source-reference\{[^}]*min-width:0;max-width:100%;box-sizing:border-box;overflow-wrap:anywhere;/);
assert.match(stylesheet,/\.native-source-chip-label\{[^}]*min-width:0;overflow-wrap:anywhere\}/);
assert.match(stylesheet,/\.native-source-chip-links \.native-inline-reference>\*,\.native-source-reference>\*\{min-width:0;max-width:100%;white-space:normal;overflow-wrap:anywhere\}/);
assert.doesNotMatch(stylesheet,/native-source-chip-with-links:not\(\.native-source-chip-dismissed\):(hover|focus-within)/,
  "popover visibility must follow aria-expanded so outside-click dismissal wins over focus CSS");
assert.match(stylesheet,/\.native-reference-overlay\{position:fixed;/,
  "inline citation previews must retain their positioned, themed overlay card");
sourceChipTrigger.click();
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"true",
  "the first click must open grouped citation cards on touch/click");
sourceChipTrigger.click();
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"false",
  "the second click must close an unpinned citation card");
sourceChipWrapper.events.pointerleave({pointerType:"mouse"});
sourceChipWrapper.events.pointerenter({pointerType:"mouse"});
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"true",
  "hover should reveal a citation card without requiring a click");
sourceChipTrigger.click();
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"true",
  "the first click while hovered must pin the card instead of closing it");
sourceChipWrapper.events.pointerleave({pointerType:"mouse"});
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"true",
  "a pinned citation card must remain open after the pointer leaves");
sourceChipTrigger.click();
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"false",
  "clicking a pinned citation card must close it");
sourceChipTrigger.click();
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"true",
  "a citation card must reopen after being closed");
assert.equal(documentListeners.has("pointerdown"),true,
  "outside-click dismissal must be installed once for all citation popovers");
documentListeners.get("pointerdown")({target:googlePlaySourceHost});
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"false",
  "clicking outside a citation popover must close it");
assert.equal(sourceChipLinks.parentElement,document.body,
  "closing a citation popover keeps its hidden portal attached while the reply is mounted");
assert.equal(sourceChipLinks.getAttribute("data-open"),"false");
let escapePrevented=0,escapeStopped=0;
const citationEscape={key:"Escape",preventDefault(){escapePrevented++;},stopPropagation(){escapeStopped++;}};
sourceChipWrapper.events.keydown(citationEscape);
assert.equal(escapePrevented,0,"an already closed citation must leave Escape to other controls");
assert.equal(escapeStopped,0);
sourceChipTrigger.focus();
sourceChipWrapper.events.focusin();
const firstCitation=sourceChipLinks.childNodes[0];
let tabPrevented=0;
const stepCitation=(listener,target,shiftKey)=>{
  listener({key:"Tab",target,shiftKey,preventDefault(){tabPrevented++;}});
};
stepCitation(sourceChipWrapper.events.keydown,sourceChipTrigger,false);
assert.equal(document.activeElement,firstCitation,"Tab must enter the open body-ported citation from its trigger");
assert.equal(firstCitation.focusOptions?.preventScroll,true);
stepCitation(sourceChipLinks.events.keydown,firstCitation,true);
assert.equal(document.activeElement,sourceChipTrigger,"Shift+Tab must return to the logical owner");
stepCitation(sourceChipWrapper.events.keydown,sourceChipTrigger,false);
stepCitation(sourceChipLinks.events.keydown,sourceChipLinks.childNodes.at(-1),false);
assert.equal(tabPrevented,3,"forward Tab from the last link must not trap keyboard focus");
sourceChipLinks.events.keydown(citationEscape);
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"false","Escape closes the active citation");
assert.equal(escapePrevented,1);
assert.equal(escapeStopped,1,"the active citation must consume only its own dismissal");
assert.equal(document.activeElement,sourceChipTrigger);
assert.equal(sourceChipTrigger.focusOptions?.preventScroll,true,"citation focus restoration must not scroll the page");
sourceChipTrigger.click();
assert.equal(sourceChipTrigger.getAttribute("aria-expanded"),"true",
  "a citation card must be reopenable after Escape");
sourceChipWrapper.remove();
assert(renderer.renderNativeSnapshot(googlePlaySourceHost,{
  version:1,revision:15,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",text:"replacement reply"}
},[]));
assert.equal(sourceChipLinks.parentElement,null,
  "removing the owning reply must remove its hidden body-level portal on the next render");

const renderedAudio = findTag(renderedHost,"audio");
const renderedVideo = findTag(renderedHost,"video");
assert.ok(renderedAudio);
assert.ok(renderedVideo);
assert.equal(renderedAudio.controls,true);
assert.equal(renderedAudio.preload,"metadata");
assert.equal(renderedAudio.src,"https://chat.example/api/generated-files/abcdef/token_12345678");
assert.equal(renderedAudio.autoplay,undefined);
assert.equal(renderedVideo.controls,true);
assert.equal(renderedVideo.playsInline,true);
assert.equal(renderedVideo.preload,"metadata");
assert.equal(renderedVideo.src,"https://chat.example/api/generated-files/ghijkl/token_abcdefgh");
assert.equal(renderedVideo.autoplay,undefined);

const unsafeTag = structuredClone(good);
unsafeTag.root.children[0].tag = "script";
assert.equal(renderer.validateSnapshot(unsafeTag),false);
const unsafeAttribute = structuredClone(good);
unsafeAttribute.root.children[0].attrs = {onload:"alert(1)"};
assert.equal(renderer.validateSnapshot(unsafeAttribute),false);
const unsafeStyle = structuredClone(good);
unsafeStyle.root.style = {backgroundImage:"url(https://evil.example/x)"};
assert.equal(renderer.validateSnapshot(unsafeStyle),false);
const unsafeDepth = {version:1,revision:1,finality:"verified-final",assets:[],files:[],root:{tag:"div"}};
let current = unsafeDepth.root;
for(let i=0;i<66;i++){current.children=[{tag:"div"}];current=current.children[0];}
assert.equal(renderer.validateSnapshot(unsafeDepth),false);
console.log("native-renderer-validation-passed");


const interactive = {
  version:1,revision:4,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[
    {tag:"details",control:{kind:"disclosure",open:true},children:[
      {tag:"summary",text:"展开步骤"},
      {tag:"p",text:"安全的本地折叠内容"},
    ]},
    {tag:"input",style:{width:"240px"},control:{kind:"checkbox",label:"包含税费",disabled:false,checked:true}},
    {tag:"input",control:{kind:"radio",label:"按月统计",disabled:false,checked:true,group:"period"}},
    {tag:"input",control:{kind:"range",label:"透明度",disabled:false,min:0,max:100,step:5,value:45}},
    {tag:"select",control:{kind:"select",label:"图表类型",disabled:false,selected:"bar"},children:[
      {tag:"option",text:"柱状图",control:{kind:"option",value:"bar",disabled:false,selected:true}},
      {tag:"option",text:"折线图",control:{kind:"option",value:"line",disabled:false,selected:false}},
    ]},
    {tag:"button",control:{kind:"copy",label:"Copy code",text:"print('hello')\n"}},
  ]},
};
assert.equal(renderer.validateSnapshot(interactive),true);
const interactiveHost=new FakeElement("host");
let copied="";
const interactiveWindow = {location:{origin:"https://chat.example"}};
const interactiveRendererSource = source;
const interactiveContext = {
  window:interactiveWindow,URL,document,
  navigator:{clipboard:{writeText:async value=>{copied=value;}}},
};
vm.runInNewContext(interactiveRendererSource,interactiveContext);
const interactiveRenderer=interactiveWindow.Chat2APINativeRendererV1;

// Code-card toolbar actions and the preformatted body must collapse into one
// native code card rather than rendering an outer shell plus a second inner card.
const codeCardSnapshot = {
  version:1,revision:41,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[
    {tag:"span",text:"SQL"},
    {tag:"button",interaction_id:"nc_41_1",control:{kind:"action",label:"自动换行",disabled:false}},
    {tag:"button",control:{kind:"copy",label:"复制代码",text:"SELECT 1;"}},
    {tag:"pre",children:[{tag:"code",text:"SELECT 1;"}]},
  ]},
};
assert.equal(interactiveRenderer.validateSnapshot(codeCardSnapshot),true);
const codeCardHost=new FakeElement("host");
assert.equal(interactiveRenderer.renderNativeSnapshot(codeCardHost,codeCardSnapshot,[],async()=>({ok:true})),true);
assert.equal(findAll(codeCardHost,node=>String(node.className||"").split(/\s+/).includes("native-code-block")).length,1);
assert.equal(findAll(codeCardHost,node=>node.tagName==="pre").length,1);
// A runnable native editor has a real action alongside the local toolbar.
const runnable=structuredClone(codeCardSnapshot);
runnable.root.children.splice(2,0,{tag:"button",interaction_id:"nc_41_2",
  control:{kind:"action",label:"Run code",disabled:false}});
const runnableHost=new FakeElement("host");
assert(interactiveRenderer.renderNativeSnapshot(runnableHost,runnable,[],async()=>({ok:true})));
assert.equal(findAll(runnableHost,n=>n.tagName==="button").length,3);
assert.equal(findAll(runnableHost,n=>n.tagName==="button" && n.textContent==="Run code").length,1);
assert.equal(interactiveRenderer.codeCardFilter(runnable.root)(runnable.root),false);
assert.equal(interactiveRenderer.codeCardFilter(codeCardSnapshot.root)(codeCardSnapshot.root),true);
// Preserve native form semantics: clicking option text inside a label must
// activate its nested radio input, and fieldset/legend keep the quiz card boundary.
const quizCard = {
  version:1,revision:40,finality:"verified-final",assets:[],files:[],
  root:{tag:"fieldset",style:{borderColor:"#d7dee8",borderWidth:"1px",borderStyle:"solid",borderRadius:"10px",padding:"12px"},
    children:[
      {tag:"legend",text:"问题：选择正确答案"},
      {tag:"label",children:[
        {tag:"input",interaction_id:"nc_40_1",control:{kind:"radio",label:"选项 A",disabled:false,checked:false,group:"quiz"}},
        {tag:"span",text:"A. 第一项"},
      ]},
      {tag:"label",children:[
        {tag:"input",interaction_id:"nc_40_2",control:{kind:"radio",label:"选项 B",disabled:false,checked:true,group:"quiz"}},
        {tag:"span",text:"B. 第二项"},
      ]},
      {tag:"button",control:{kind:"action",label:"提交答案",disabled:true},interaction_id:"nc_40_3"},
    ]},
};
assert.equal(renderer.validateSnapshot(quizCard),true);
const quizHost=new FakeElement("host");
assert.equal(interactiveRenderer.renderNativeSnapshot(quizHost,quizCard,[],async()=>({ok:true})),true);
assert.equal(findTag(quizHost,"fieldset").tagName,"fieldset");
assert.equal(findTag(quizHost,"legend").textContent,"问题：选择正确答案");
assert.equal(findAll(quizHost,node=>node.tagName==="label").length,2);
assert.equal(findAll(quizHost,node=>node.tagName==="input"&&node.type==="radio").length,2);
assert.equal(findTag(quizHost,"button").disabled,true);


assert.equal(interactiveRenderer.renderNativeSnapshot(interactiveHost,interactive),true);
assert.match(interactiveHost.childNodes[0].textContent,/本地预览/);
const renderedDetails=findTag(interactiveHost,"details");
assert.equal(renderedDetails.open,true);
const renderedInputs=findAll(interactiveHost,node=>node.tagName==="input");
assert.equal(renderedInputs.length,3);
assert.equal(renderedInputs[0].type,"checkbox");
assert.equal(renderedInputs[0].checked,true);
assert.equal(renderedInputs[0].attributes["aria-label"],"包含税费");
assert.equal(renderedInputs[1].type,"radio");
assert.equal(renderedInputs[1].checked,true);
assert.ok(renderedInputs[1].name.startsWith("native-"));
assert.equal(renderedInputs[2].type,"range");
assert.equal(renderedInputs[2].value,"45");
assert.equal(renderedInputs[2].min,"0");
assert.equal(renderedInputs[2].max,"100");
assert.equal(renderedInputs[2].step,"5");
const renderedSelect=findTag(interactiveHost,"select");
assert.equal(renderedSelect.value,"bar");
assert.equal(renderedSelect.childNodes.length,2);
const copyControl=findTag(interactiveHost,"button");
assert.equal(copyControl.type,"button");
assert.equal(copyControl.textContent,"Copy code");
copyControl.events.click();
await new Promise(resolve=>setImmediate(resolve));
assert.equal(copied,"print('hello')\n");
assert.equal(copyControl.textContent,"已复制");

const unsafeControl=structuredClone(interactive);
unsafeControl.root.children.push({tag:"button",control:{kind:"run",label:"运行",text:"code"}});
assert.equal(renderer.validateSnapshot(unsafeControl),false);
const malformedSelect=structuredClone(interactive);
malformedSelect.root.children[4].control.selected="missing";
assert.equal(renderer.validateSnapshot(malformedSelect),false);
console.log("native-renderer-interactive-controls-passed");


const disclosureWithoutSummary = {
  version:1,revision:6,finality:"verified-final",assets:[],files:[],
  root:{tag:"details",control:{kind:"disclosure",open:false},children:[
    {tag:"p",text:"Legacy disclosure content remains renderable"},
  ]},
};
assert.equal(interactiveRenderer.validateSnapshot(disclosureWithoutSummary),true);
const emptyDisclosure = {
  version:1,revision:7,finality:"verified-final",assets:[],files:[],
  root:{tag:"details",control:{kind:"disclosure",open:false},children:[]},
};
assert.equal(interactiveRenderer.validateSnapshot(emptyDisclosure),true);
const tooManyOptions=structuredClone(interactive);
tooManyOptions.root.children[4].children=Array.from({length:65},(_,index)=>({
  tag:"option",text:`Option ${index}`,control:{
    kind:"option",value:`v${index}`,disabled:false,selected:index===0,
  },
}));
tooManyOptions.root.children[4].control.selected="v0";
assert.equal(interactiveRenderer.validateSnapshot(tooManyOptions),false);
const duplicateSummary=structuredClone(interactive);
duplicateSummary.root.children[0].children.splice(1,0,{tag:"summary",text:"第二个摘要"});
assert.equal(interactiveRenderer.validateSnapshot(duplicateSummary),false);
assert.equal(renderedInputs[0].style.width,"240px","captured input styles must survive rendering");

const chartSnapshot={
  version:1,revision:5,finality:"verified-final",assets:[],files:[],
  root:{tag:"svg",attrs:{viewBox:"0 0 640 320"},children:[
    {tag:"title",text:"季度收入趋势"},
    {tag:"desc",text:"按季度展示收入变化"},
    {tag:"path",attrs:{d:"M0 0 L640 320",stroke:"#123456"}},
  ]},
};
assert.equal(interactiveRenderer.validateSnapshot(chartSnapshot),true);
const chartHost=new FakeElement("host");
assert.equal(interactiveRenderer.renderNativeSnapshot(chartHost,chartSnapshot),true);
assert.equal(findTag(chartHost,"title").childNodes[0].textContent,"季度收入趋势");
assert.equal(findTag(chartHost,"desc").childNodes[0].textContent,"按季度展示收入变化");
console.log("native-renderer-svg-chart-tooltip-passed");

const actionable=structuredClone(interactive);
actionable.revision=8;
actionable.root.children[0].interaction_id="nc_8_1";
actionable.root.children[1].interaction_id="nc_8_2";
actionable.root.children[2].interaction_id="nc_8_3";
actionable.root.children[3].interaction_id="nc_8_4";
actionable.root.children[4].interaction_id="nc_8_5";
assert.equal(interactiveRenderer.validateSnapshot(actionable),true);
const actionHost=new FakeElement("host");
const interactionCalls=[];
const actionHandler=async payload=>{
  interactionCalls.push(payload);
  return {ok:true,revision:payload.revision+1};
};
assert.equal(interactiveRenderer.renderNativeSnapshot(actionHost,actionable,[],actionHandler),true);
assert.doesNotMatch(actionHost.childNodes[0].textContent,/本地预览/);
const actionInputs=findAll(actionHost,node=>node.tagName==="input");
actionInputs[0].checked=false;
await actionInputs[0].events.change();
actionInputs[2].value="50";
await actionInputs[2].events.change();
const actionSelect=findTag(actionHost,"select");
actionSelect.value="line";
await actionSelect.events.change();
const actionDetails=findTag(actionHost,"details");
actionDetails.open=false;
await actionDetails.events.toggle();
assert.deepEqual(interactionCalls.map(call=>[call.interaction_id,call.action,call.value]),[
  ["nc_8_2","set_checked",false],
  ["nc_8_4","set_value",50],
  ["nc_8_5","set_value","line"],
  ["nc_8_1","set_open",false],
]);
const badInteractionId=structuredClone(actionable);
badInteractionId.root.children[1].interaction_id="nc_bad";
assert.equal(interactiveRenderer.validateSnapshot(badInteractionId),false);
const interactionIdOnUnsupportedNode=structuredClone(actionable);
interactionIdOnUnsupportedNode.root.children[5].interaction_id="nc_8_6";
assert.equal(interactiveRenderer.validateSnapshot(interactionIdOnUnsupportedNode),false);
const duplicateInteractionId=structuredClone(actionable);
duplicateInteractionId.root.children[2].interaction_id="nc_8_2";
assert.equal(interactiveRenderer.validateSnapshot(duplicateInteractionId),false);
console.log("native-renderer-upstream-interaction-callback-passed");

const tabSnapshot={
  version:1,revision:9,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[
    {tag:"div",control:{kind:"tablist",group:"tg_1"},children:[
      {tag:"button",interaction_id:"nc_9_1",
        control:{kind:"tab",label:"Overview",disabled:false,selected:true,group:"tg_1"}},
      {tag:"button",interaction_id:"nc_9_2",
        control:{kind:"tab",label:"Details",disabled:false,selected:false,group:"tg_1"}},
    ]},
  ]},
};
assert.equal(interactiveRenderer.validateSnapshot(tabSnapshot),true);
const noSelectedTab=JSON.parse(JSON.stringify(tabSnapshot));
noSelectedTab.root.children[0].children.forEach(tab=>{tab.control.selected=false;});
assert.equal(interactiveRenderer.validateSnapshot(noSelectedTab),false);
const multipleSelectedTabs=JSON.parse(JSON.stringify(tabSnapshot));
multipleSelectedTabs.root.children[0].children[1].control.selected=true;
assert.equal(interactiveRenderer.validateSnapshot(multipleSelectedTabs),false);
const tabHost=new FakeElement("host");
const tabCalls=[];
assert.equal(interactiveRenderer.renderNativeSnapshot(tabHost,tabSnapshot,[],async payload=>{
  tabCalls.push(payload);
  return {ok:true,revision:payload.revision+1,persisted:true};
}),true);
assert.doesNotMatch(tabHost.childNodes[0].textContent,/本地预览/);
const tabList=findAll(tabHost,node=>node.tagName==="div"&&node.attributes.role==="tablist")[0];
const renderedTabs=findAll(tabHost,node=>node.tagName==="button"&&node.attributes.role==="tab");
assert.equal(tabList.attributes.role,"tablist");
assert.equal(renderedTabs.length,2);
assert.equal(renderedTabs[0].attributes["aria-selected"],"true");
assert.equal(renderedTabs[1].attributes["aria-selected"],"false");
await renderedTabs[1].click();
assert.deepEqual(tabCalls.map(call=>[call.interaction_id,call.action,call.value,call.revision]),[
  ["nc_9_2","set_selected",true,9],
]);
assert.equal(renderedTabs[0].attributes["aria-selected"],"false");
assert.equal(renderedTabs[0].tabIndex,-1);
assert.equal(renderedTabs[1].attributes["aria-selected"],"true");
assert.equal(renderedTabs[1].tabIndex,0);
const localTabsHost=new FakeElement("host");
assert.equal(interactiveRenderer.renderNativeSnapshot(localTabsHost,tabSnapshot),true);
assert.match(localTabsHost.childNodes[0].textContent,/本地预览/);
const malformedTabGroup=structuredClone(tabSnapshot);
malformedTabGroup.root.children[0].control.group="unsafe";
assert.equal(interactiveRenderer.validateSnapshot(malformedTabGroup),false);
const arbitraryButton=structuredClone(tabSnapshot);
arbitraryButton.root.children[0].children[1].control.kind="run";
assert.equal(interactiveRenderer.validateSnapshot(arbitraryButton),false);
console.log("native-renderer-semantic-tab-actions-passed");

const listboxSnapshot={
  version:1,revision:11,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[
    {tag:"div",control:{kind:"listbox",label:"Payment method",disabled:false,group:"lb_1"},children:[
      {tag:"button",interaction_id:"nc_11_1",
        control:{kind:"listbox_option",label:"Credit card",disabled:false,selected:true,group:"lb_1"}},
      {tag:"button",interaction_id:"nc_11_2",
        control:{kind:"listbox_option",label:"Digital wallet",disabled:false,selected:false,group:"lb_1"}},
    ]},
  ]},
};
assert.equal(interactiveRenderer.validateSnapshot(listboxSnapshot),true);
const multipleListboxSelection=structuredClone(listboxSnapshot);
multipleListboxSelection.root.children[0].children[1].control.selected=true;
assert.equal(interactiveRenderer.validateSnapshot(multipleListboxSelection),false);
const mismatchedListboxOption=structuredClone(listboxSnapshot);
mismatchedListboxOption.root.children[0].children[1].control.group="lb_2";
assert.equal(interactiveRenderer.validateSnapshot(mismatchedListboxOption),false);
const enabledOptionInDisabledListbox=structuredClone(listboxSnapshot);
enabledOptionInDisabledListbox.root.children[0].control.disabled=true;
assert.equal(interactiveRenderer.validateSnapshot(enabledOptionInDisabledListbox),false);
const listboxHost=new FakeElement("host");
const listboxCalls=[];
assert.equal(interactiveRenderer.renderNativeSnapshot(listboxHost,listboxSnapshot,[],async payload=>{
  listboxCalls.push(payload);
  return {ok:true,revision:payload.revision+1,persisted:true};
}),true);
const renderedListbox=findAll(listboxHost,node=>node.tagName==="div"&&node.attributes.role==="listbox")[0];
const renderedOptions=findAll(listboxHost,node=>node.tagName==="button"&&node.attributes.role==="option");
assert.equal(renderedListbox.attributes["aria-label"],"Payment method");
assert.equal(renderedOptions.length,2);
assert.equal(renderedOptions[0].attributes["aria-selected"],"true");
assert.equal(renderedOptions[1].attributes["aria-selected"],"false");
await renderedOptions[1].click();
assert.deepEqual(listboxCalls.map(call=>[call.interaction_id,call.action,call.value,call.revision]),[
  ["nc_11_2","set_selected",true,11],
]);
assert.equal(renderedOptions[0].attributes["aria-selected"],"false");
assert.equal(renderedOptions[0].tabIndex,-1);
assert.equal(renderedOptions[1].attributes["aria-selected"],"true");
assert.equal(renderedOptions[1].tabIndex,0);
const localListboxHost=new FakeElement("host");
assert.equal(interactiveRenderer.renderNativeSnapshot(localListboxHost,listboxSnapshot),true);
assert.match(localListboxHost.childNodes[0].textContent,/终态快照已校验/);
const localOptions=findAll(localListboxHost,node=>node.tagName==="button"&&node.attributes.role==="option");
assert.equal(localOptions[1].disabled,true);
assert.equal(localOptions[1].attributes["aria-disabled"],"true");
await localOptions[1].click();
assert.equal(localOptions[0].attributes["aria-selected"],"true");
assert.equal(localOptions[1].attributes["aria-selected"],"false");
console.log("native-renderer-aria-listbox-actions-passed");

const multiListboxSnapshot={
  version:1,revision:14,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[
    {tag:"div",control:{kind:"listbox",label:"Filters",disabled:false,group:"lb_14",multiselectable:true},children:[
      {tag:"button",interaction_id:"nc_14_1",
        control:{kind:"listbox_option",label:"Open",disabled:false,selected:true,group:"lb_14",multiselectable:true}},
      {tag:"button",interaction_id:"nc_14_2",
        control:{kind:"listbox_option",label:"Assigned",disabled:false,selected:true,group:"lb_14",multiselectable:true}},
      {tag:"button",interaction_id:"nc_14_3",
        control:{kind:"listbox_option",label:"Closed",disabled:false,selected:false,group:"lb_14",multiselectable:true}},
    ]},
  ]},
};
assert.equal(interactiveRenderer.validateSnapshot(multiListboxSnapshot),true,
  "multiple selected options are valid only in a declared multi-select listbox");
const mismatchedMultiOption=structuredClone(multiListboxSnapshot);
mismatchedMultiOption.root.children[0].children[2].control.multiselectable=false;
assert.equal(interactiveRenderer.validateSnapshot(mismatchedMultiOption),false);
const multiListboxHost=new FakeElement("host");
const multiListboxCalls=[];
assert.equal(interactiveRenderer.renderNativeSnapshot(multiListboxHost,multiListboxSnapshot,[],async payload=>{
  multiListboxCalls.push(payload);
  return {ok:true,revision:payload.revision+1,persisted:true};
}),true);
const renderedMultiListbox=findAll(multiListboxHost,node=>node.tagName==="div"&&node.attributes.role==="listbox")[0];
const renderedMultiOptions=findAll(multiListboxHost,node=>node.tagName==="button"&&node.attributes.role==="option");
assert.equal(renderedMultiListbox.attributes["aria-multiselectable"],"true");
assert.equal(renderedMultiOptions.length,3);
assert.deepEqual(renderedMultiOptions.map(node=>node.attributes["aria-selected"]),["true","true","false"]);
await renderedMultiOptions[0].click();
assert.deepEqual(multiListboxCalls.map(call=>[call.interaction_id,call.action,call.value,call.revision]),[
  ["nc_14_1","set_selected",false,14],
]);
assert.deepEqual(renderedMultiOptions.map(node=>node.attributes["aria-selected"]),["false","true","false"]);

// Acknowledgement refreshes the immutable snapshot and advances its revision;
// the next action uses the new request-scoped control IDs and revision.
const refreshedMultiListbox=structuredClone(multiListboxSnapshot);
refreshedMultiListbox.revision=15;
refreshedMultiListbox.root.children[0].children.forEach((item,index)=>{
  item.interaction_id="nc_15_"+(index+1);
});
refreshedMultiListbox.root.children[0].children[0].control.selected=false;
const refreshedHost=new FakeElement("host");
const refreshedCalls=[];
assert.equal(interactiveRenderer.renderNativeSnapshot(refreshedHost,refreshedMultiListbox,[],async payload=>{
  refreshedCalls.push(payload);
  return {ok:true,revision:payload.revision+1,persisted:true};
}),true);
const refreshedOptions=findAll(refreshedHost,node=>node.tagName==="button"&&node.attributes.role==="option");
await refreshedOptions[2].click();
assert.deepEqual(refreshedCalls.map(call=>[call.interaction_id,call.action,call.value,call.revision]),[
  ["nc_15_3","set_selected",true,15],
]);
assert.deepEqual(refreshedOptions.map(node=>node.attributes["aria-selected"]),["false","true","true"]);
console.log("native-renderer-aria-multiselect-listbox-passed");

const toggleSnapshot={
  version:1,revision:10,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[
    {tag:"button",interaction_id:"nc_10_1",
      control:{kind:"toggle",label:"Revenue series",disabled:false,pressed:false}},
  ]},
};
assert.equal(interactiveRenderer.validateSnapshot(toggleSnapshot),true);
const toggleHost=new FakeElement("host");
const toggleCalls=[];
assert.equal(interactiveRenderer.renderNativeSnapshot(toggleHost,toggleSnapshot,[],async payload=>{
  toggleCalls.push(payload);
  return {ok:true,revision:payload.revision+1,persisted:true};
}),true);
assert.doesNotMatch(toggleHost.childNodes[0].textContent,/本地预览/);
const renderedToggle=findTag(toggleHost,"button");
assert.equal(renderedToggle.attributes["aria-pressed"],"false");
assert.equal(renderedToggle.attributes["aria-label"],"Revenue series");
await renderedToggle.click();
assert.deepEqual(toggleCalls.map(call=>[call.interaction_id,call.action,call.value,call.revision]),[
  ["nc_10_1","set_pressed",true,10],
]);
assert.equal(renderedToggle.attributes["aria-pressed"],"true");
const localToggleHost=new FakeElement("host");
assert.equal(interactiveRenderer.renderNativeSnapshot(localToggleHost,toggleSnapshot),true);
assert.match(localToggleHost.childNodes[0].textContent,/本地预览/);
const malformedToggle=structuredClone(toggleSnapshot);
malformedToggle.root.children[0].control.pressed="false";
assert.equal(interactiveRenderer.validateSnapshot(malformedToggle),false);

console.log("native-renderer-semantic-toggle-actions-passed");




const concurrentTabs=structuredClone(tabSnapshot);
concurrentTabs.root.children[0].children.push({
  tag:"button",interaction_id:"nc_9_3",
  control:{kind:"tab",label:"History",disabled:false,selected:false,group:"tg_1"},
});
const concurrentHost=new FakeElement("host");
const concurrentCalls=[];
let acknowledge;
assert.equal(interactiveRenderer.renderNativeSnapshot(concurrentHost,concurrentTabs,[],payload=>{
  concurrentCalls.push(payload);
  return new Promise(resolve=>{acknowledge=resolve;});
}),true);
const siblings=findAll(concurrentHost,node=>node.tagName==="button"&&node.attributes.role==="tab");
const firstSelection=siblings[1].click();
await siblings[2].click();
assert.equal(concurrentCalls.length,1,"same tab group must not dispatch concurrent actions");
acknowledge({ok:true,persisted:true});
await firstSelection;
assert.equal(siblings[1].attributes["aria-selected"],"true");
assert.equal(siblings[2].attributes["aria-selected"],"false");

 
// A light Worker snapshot must be readable in either Web Chat theme without
// discarding the saved snapshot, graphic colors, or control sizing.
const themeSnapshot = {
  version:1, revision:9, finality:"verified-final", assets:[], files:[],
  root:{tag:"div",style:{color:"rgb(13, 13, 13)",backgroundColor:"#ffffff",width:"1100px",marginLeft:"360px"},children:[
    {tag:"p",text:"主题回归",style:{color:"#111111",width:"1000px",height:"40px"}},
    {tag:"div",style:{display:"block",width:"980px",marginLeft:"350px"},children:[
      {tag:"table",style:{width:"950px",borderColor:"#000000"},children:[
        {tag:"tbody",children:[{tag:"tr",children:[{tag:"td",text:"表格内容",style:{color:"#000000",width:"480px",whiteSpace:"nowrap"}}]}]}
      ]}
    ]},
    {tag:"svg",attrs:{viewBox:"0 0 10 10"},children:[{tag:"path",attrs:{d:"M0 0 L10 10",stroke:"#123456"}}]},
    {tag:"button",style:{color:"#111111",backgroundColor:"#ffffff"},control:{kind:"copy",label:"复制",text:"test"}},
    {tag:"p",text:"Same as reply default",style:{color:"rgb(13, 13, 13)"}},
    {tag:"p",text:"Explicit same as reply default",style:{color:"rgb(13, 13, 13)",colorSource:"authored"}}
  ]}
};
for (const side of ["marginLeft","marginRight"]) {
  const withMargin=value=>({ ...themeSnapshot,root:{tag:"div",children:[
    {tag:"p",text:"Margin validation",style:{[side]:value}}
  ]}});
  for (const value of ["auto","360px","16.25%","0"]) {
    assert.equal(renderer.validateSnapshot(withMargin(value)),true,side + ": " + value);
  }
  for (const value of ["normal","-1px","10000px","100em","calc(50% - 10px)"]) {
    assert.equal(renderer.validateSnapshot(withMargin(value)),false,side + ": " + value);
  }
}
const themeHost=new FakeElement("div");
const beforeThemeRender=JSON.stringify(themeSnapshot);
assert(renderer.renderNativeSnapshot(themeHost,themeSnapshot));
const themedRoot=themeHost.childNodes[1].childNodes[0];
assert.equal(themedRoot.style.color,undefined);
assert.equal(themedRoot.style.backgroundColor,undefined);
assert.equal(themedRoot.style.width,undefined);
assert.equal(themedRoot.style.marginLeft,undefined);
assert.equal(themedRoot.childNodes[0].style.height,undefined);
assert.equal(themedRoot.childNodes[0].style.color,"#111111",
  "authored text foreground colors must survive native rendering");
assert.equal(themedRoot.childNodes[4].style.color,undefined,
  "prose repeating the root capture color must inherit the client theme");
assert.equal(themedRoot.childNodes[5].style.color,"rgb(13, 13, 13)",
  "explicitly authored text color must survive even when it matches the root palette");
const tableContainer=themedRoot.childNodes[1];
assert.equal(tableContainer.style.marginLeft,undefined);
assert.equal(tableContainer.childNodes[0].className,"native-table-scroll");
assert.equal(tableContainer.childNodes[0].getAttribute("tabindex"),"0",
  "native scrollable tables must be reachable from the keyboard");
assert.equal(findTag(themeHost,"table").style.width,undefined);
assert.equal(findTag(themeHost,"td").style.whiteSpace,undefined);
assert.equal(findTag(themeHost,"td").style.color,undefined,
  "default black table text must inherit the local theme instead of becoming invisible in dark mode");
assert.equal(findTag(themeHost,"path").attributes.stroke,"#123456");
assert.equal(findTag(themeHost,"button").style.backgroundColor,"#ffffff",
  "explicit native control backgrounds must be preserved");
assert.equal(JSON.stringify(themeSnapshot),beforeThemeRender,"rendering must not mutate archive evidence");



const captionSnapshot={version:1,revision:11,finality:"verified-final",assets:[],files:[],root:{tag:"div",children:[
  {tag:"table",children:[
    {tag:"caption",text:"Quarterly totals",style:{captionSide:"bottom",textAlign:"left"}},
    {tag:"tbody",children:[{tag:"tr",children:[{tag:"td",text:"42",style:{textAlign:"right"}}]}]},
  ]},
]}};
const captionHost=new FakeElement("div");
assert.equal(renderer.renderNativeSnapshot(captionHost,captionSnapshot),true);
const captionTable=findTag(captionHost,"table");
assert.equal(captionTable.parentElement.className,"native-table-scroll");
assert.equal(captionTable.childNodes[0].tagName,"caption");
assert.equal(captionTable.childNodes[0].textContent,"Quarterly totals");
assert.equal(captionTable.childNodes[0].style.captionSide,"bottom");
assert.equal(findTag(captionHost,"td").style.textAlign,"right");
for(const mutate of [
  snap=>snap.root.children.push({tag:"caption",text:"outside"}),
  snap=>snap.root.children[0].children.push({tag:"caption",text:"second"}),
  snap=>{snap.root.children[0].style={captionSide:"bottom"};},
  snap=>{snap.root.children[0].children[0].style.captionSide="unexpected";},
]) {
  const invalidCaption=JSON.parse(JSON.stringify(captionSnapshot));
  mutate(invalidCaption);
  assert.equal(renderer.renderNativeSnapshot(new FakeElement("div"),invalidCaption),false);
}

// Regression: a 768px reply contained a 1558px Worker full-bleed flex
// wrapper and an empty decoration sibling. The table itself was 768px.
// Replay must retain semantic rows, not the original viewport geometry.
const wideTable={tag:"table",style:{width:"768px",height:"295px",borderWidth:"3px",borderStyle:"solid"},children:[
  {tag:"tbody",children:Array.from({length:8},(_,i)=>({tag:"tr",style:{height:"37px",borderWidth:"3px",borderStyle:"solid"},children:[
    {tag:i===0?"th":"td",text:"Stage "+i,style:{width:"220px",borderWidth:"3px",borderStyle:"solid"}},
    {tag:i===0?"th":"td",text:"Content "+i,style:{width:"548px",height:"37px",borderWidth:"3px",borderStyle:"solid"}}
  ]}))}
]};
const wideSnapshot={version:1,revision:10,finality:"verified-final",assets:[],files:[],root:{tag:"div",style:{width:"768px",height:"669px",display:"flex",flexDirection:"column"},children:[
  {tag:"p",text:"Before"},
  {tag:"div",style:{display:"flex",flexDirection:"column",width:"1558px",height:"295px",padding:"0 395px"},children:[
    {tag:"div",style:{display:"block",width:"1558px",padding:"0 395px"},children:[wideTable]},
    {tag:"div",style:{width:"1558px",height:"295px"}}
  ]},
  {tag:"p",text:"After"},
  {tag:"div",style:{display:"grid",gridTemplateColumns:"120px 120px",width:"240px"},children:[
    {tag:"span",text:"Actual grid A"},{tag:"span",text:"Actual grid B"}
  ]}
]}};
const wideHost=new FakeElement("div");
assert(renderer.renderNativeSnapshot(wideHost,wideSnapshot));
const wideRoot=wideHost.childNodes[1].childNodes[0];
const outerShell=wideRoot.childNodes[1];
assert.equal(outerShell.className,"native-table-shell");
assert.equal(outerShell.style.width,undefined);
assert.equal(outerShell.style.padding,undefined);
assert.equal(outerShell.style.display,undefined);
assert.equal(outerShell.childNodes.length,1,"empty decoration must not retain a second wide box");
assert.equal(outerShell.childNodes[0].className,"native-table-shell");
assert.equal(outerShell.childNodes[0].style.width,undefined);
assert.equal(findTag(wideHost,"table").style.borderWidth,undefined);
assert.equal(findTag(wideHost,"td").style.height,undefined);
assert.equal(findTag(wideHost,"tr").style.borderStyle,undefined);
assert.equal(findTag(wideHost,"tbody").childNodes.length,8);
assert.equal(wideRoot.childNodes[3].style.gridTemplateColumns,"minmax(0,120fr) minmax(0,120fr)");
assert.equal(wideRoot.childNodes[3].style.width,"240px");
assert.match(wideHost.childNodes[0].textContent,/终态快照已校验/);
assert.doesNotMatch(wideHost.childNodes[0].textContent,/视觉.*已验证/);

const typographySnapshot={version:1,revision:11,finality:"verified-final",assets:[],files:[],root:{tag:"div",children:[
  {tag:"p",style:{fontSize:"22px",lineHeight:"40px",marginBottom:"50px"},children:[
    {tag:"strong",text:"Bold",style:{fontWeight:"700",fontSize:"22px"}}]},
  {tag:"pre",style:{width:"1400px",height:"80px",whiteSpace:"pre-wrap"},children:[{tag:"code",text:"const value = 1;"}]}
]}};
const typographyHost=new FakeElement("div");
assert(renderer.renderNativeSnapshot(typographyHost,typographySnapshot));
assert.equal(findTag(typographyHost,"p").style.fontSize,undefined);
assert.equal(findTag(typographyHost,"p").style.marginBottom,undefined);
assert.equal(findTag(typographyHost,"strong").style.fontWeight,"700");
assert.equal(findTag(typographyHost,"pre").className,"native-code-pre");
assert.equal(findTag(typographyHost,"pre").style.width,undefined);
assert.equal(findTag(typographyHost,"pre").style.whiteSpace,undefined);

const components={version:1,revision:12,finality:"verified-final",assets:[],files:[],root:{tag:"div",children:[
  {tag:"a",href:"https://docs.python.org/3/",text:"Python"},
  {tag:"math",math_attrs:{display:"block"},children:[{tag:"mi",text:"x"}]},
  {tag:"pre",children:[{tag:"code",children:[{tag:"span",text:"const x = 42; // comment\nreturn x;"}]}]}
]}};
const componentHost=new FakeElement("div");
assert(renderer.renderNativeSnapshot(componentHost,components,[{url:"https://docs.python.org/3/",title:"Python",snippet:"Docs"}]));
const nativeCitation=findTag(componentHost,"a");
assert.equal(nativeCitation.className,"native-inline-reference");
assert.match(nativeCitation.attributes.title,/docs.python.org/);
const componentSourceCards=findAll(componentHost,node=>node.className==="native-source-reference");
assert.equal(componentSourceCards.length,0,
  "an already-rendered native anchor must not be duplicated in the source footer");
assert.equal(findAll(componentHost,n=>n.className==="native-math-scroll").length,1);
const highlightedCode=findTag(componentHost,"code");
assert(findAll(highlightedCode,n=>n.className==="native-code-keyword").length>=1);
function exactText(node){return node.nodeType===3?node.textContent:String(node._textContent||"")+(node.childNodes||[]).map(exactText).join("");}
assert.equal(exactText(highlightedCode),"const x = 42; // comment\nreturn x;");


const languageHost=new FakeElement("div");
const languageSnapshot={version:1,revision:13,finality:"verified-final",assets:[],files:[],root:{tag:"div",children:[
  {tag:"pre",children:[{tag:"code",text:"def ratio(a, b):\n    return a // b # floor"}]},
  {tag:"pre",children:[{tag:"code",text:"SELECT id FROM users WHERE active = 1; -- filter"}]},
  {tag:"pre",children:[{tag:"code",text:'{"count":42,"ok":true}'}]},
  {tag:"pre",children:[{tag:"code",text:"ordinary plain text"}]}
]}};
assert(renderer.renderNativeSnapshot(languageHost,languageSnapshot));
const languageCodes=findAll(languageHost,n=>n.tagName==="code");
assert.deepEqual(languageCodes.map(n=>n.attributes["data-code-language"]),["python","sql","json","plain"]);
assert.equal(exactText(languageCodes[0]),"def ratio(a, b):\n    return a // b # floor");
assert.equal(findAll(languageCodes[0],n=>n.className==="native-code-comment").map(exactText).join(""),"# floor");
assert.equal(exactText(languageCodes[2]),'{"count":42,"ok":true}');

const labeledCodeHost=new FakeElement("div");
const labeledCodeSnapshot={version:1,revision:21,finality:"verified-final",assets:[],files:[],root:{tag:"div",children:[
  {tag:"p",text:"Python"},
  {tag:"div",style:{display:"flex",flexDirection:"column"},children:[
    {tag:"pre",children:[{tag:"code",text:"x = 1"}]}
  ]},
  {tag:"p",text:"After code"},
]}};
assert(renderer.renderNativeSnapshot(labeledCodeHost,labeledCodeSnapshot));
assert.deepEqual(findAll(labeledCodeHost,node=>node.tagName==="p").map(exactText),["After code"],
  "a standalone language label must move inside the adjacent code card");
const nativeCodeCard=findAll(labeledCodeHost,node=>node.className==="native-code-block")[0];
assert(nativeCodeCard,"native preformatted content must render inside a bounded code card");
const nativeCodeToolbar=findAll(nativeCodeCard,node=>node.className==="native-code-toolbar")[0];
assert.equal(findAll(nativeCodeToolbar,node=>node.className==="native-code-language")[0].textContent,"Python");
const nativeCodeActions=findAll(nativeCodeToolbar,node=>node.className==="native-code-actions")[0];
assert.deepEqual(nativeCodeActions.childNodes.map(node=>node.textContent),["自动换行","复制代码"]);
assert.equal(findTag(nativeCodeCard,"pre").className,"native-code-pre");
assert.match(stylesheet,/native-code-toolbar\{display:flex;flex-direction:row/);
assert.match(stylesheet,/native-code-actions\{display:flex;flex:0 1 auto;flex-direction:row;flex-wrap:wrap;max-width:100%/);
assert.match(stylesheet,/native-code-pre\.native-code-wrap/);


// A generic nested "Plain text" chip must not duplicate or override the
// specific language label already captured immediately before its wrapper.
{
  const duplicateLabelHost=new FakeElement("div");
  const duplicateLabelSnapshot={version:1,revision:23,finality:"verified-final",assets:[],files:[],root:{tag:"div",children:[
    {tag:"p",text:"Python"},
    {tag:"div",style:{display:"flex",flexDirection:"column"},children:[
      {tag:"div",style:{display:"flex",flexDirection:"column"},children:[
        {tag:"p",text:"Plain text"},
        {tag:"pre",children:[{tag:"code",text:"x = 1"}]}
      ]}
    ]},
    {tag:"p",text:"After code"}
  ]}};
  assert(renderer.renderNativeSnapshot(duplicateLabelHost,duplicateLabelSnapshot));
  assert.deepEqual(findAll(duplicateLabelHost,node=>node.tagName==="p").map(exactText),["After code"]);
  const cards=findAll(duplicateLabelHost,node=>node.className==="native-code-block");
  assert.equal(cards.length,1);
  const toolbars=findAll(duplicateLabelHost,node=>node.className==="native-code-toolbar");
  assert.equal(toolbars.length,1);
  assert.equal(findAll(toolbars[0],node=>node.className==="native-code-language")[0].textContent,"Python");
  assert.equal(findAll(duplicateLabelHost,node=>node.textContent==="Plain text").length,0);
  assert.equal(findAll(duplicateLabelHost,node=>node.className==="native-code-language").length,1);
}

const extendedLanguageHost=new FakeElement("div");
const extendedLanguageSnapshot={version:1,revision:20,finality:"verified-final",assets:[],files:[],root:{tag:"div",children:[
  {tag:"pre",children:[{tag:"code",text:"interface User { id: number }\nconst user: User = { id: 1 };"}]},
  {tag:"pre",children:[{tag:"code",text:"package main\nfunc main() { fmt.Println(\"hello\") }"}]},
  {tag:"pre",children:[{tag:"code",text:"fn main() {\n let mut value = 1;\n}"}]},
  {tag:"pre",children:[{tag:"code",text:"<main class=\"app\">hello</main>"}]},
  {tag:"pre",children:[{tag:"code",text:"body { color: red; margin: 0; }"}]},
  {tag:"pre",children:[{tag:"code",text:"services:\n  web:\n    image: nginx\n    enabled: true"}]},
  {tag:"pre",children:[{tag:"code",text:"@@ -1,2 +1,2 @@\n-old\n+new"}]}
]}};
assert(renderer.renderNativeSnapshot(extendedLanguageHost,extendedLanguageSnapshot));
const extendedCodes=findAll(extendedLanguageHost,node=>node.tagName==="code");
assert.deepEqual(extendedCodes.map(node=>node.attributes["data-code-language"]),
  ["typescript","go","rust","html","css","yaml","diff"]);
assert.deepEqual(extendedCodes.map(exactText),[
  "interface User { id: number }\nconst user: User = { id: 1 };",
  "package main\nfunc main() { fmt.Println(\"hello\") }",
  "fn main() {\n let mut value = 1;\n}",
  "<main class=\"app\">hello</main>",
  "body { color: red; margin: 0; }",
  "services:\n  web:\n    image: nginx\n    enabled: true",
  "@@ -1,2 +1,2 @@\n-old\n+new"
]);
assert(findAll(extendedCodes[0],node=>node.className==="native-code-keyword").length>=1);
assert(findAll(extendedCodes[3],node=>node.className==="native-code-tag").length>=1);
assert(findAll(extendedCodes[5],node=>node.className==="native-code-key").length>=1);
assert(findAll(extendedCodes[6],node=>node.className==="native-code-added").length>=1);
assert(findAll(extendedCodes[6],node=>node.className==="native-code-removed").length>=1);

const explicitlyTypedCode=new FakeElement("code");
const explicitlyTypedSource="const answer: number = 42;";
assert.equal(renderer.highlightCodeElement(explicitlyTypedCode,explicitlyTypedSource,"ts"),true);
assert.equal(explicitlyTypedCode.attributes["data-code-language"],"typescript");
assert.equal(exactText(explicitlyTypedCode),explicitlyTypedSource);
const cppAliasCode=new FakeElement("code");
const cppAliasSource="int main() {\n  return 0;\n}";
assert.equal(renderer.highlightCodeElement(cppAliasCode,cppAliasSource,"c++"),true);
assert.equal(cppAliasCode.attributes["data-code-language"],"cpp");
assert.ok(findAll(cppAliasCode,node=>node.className==="native-code-keyword").length>=1);
assert.equal(exactText(cppAliasCode),cppAliasSource);

const dockerfileCode=new FakeElement("code");
assert.equal(renderer.highlightCodeElement(dockerfileCode,"FROM python:3.12\nRUN pip install fastapi","dockerfile"),true);
assert.equal(dockerfileCode.attributes["data-code-language"],"dockerfile");
assert.ok(findAll(dockerfileCode,node=>node.className==="native-code-keyword").length>=2);

const iniCode=new FakeElement("code");
assert.equal(renderer.highlightCodeElement(iniCode,"[server]\nport = 8080\nenabled = true","ini"),true);
assert.equal(iniCode.attributes["data-code-language"],"ini");
assert.ok(findAll(iniCode,node=>node.className==="native-code-key").length>=2);

const graphqlCode=new FakeElement("code");
assert.equal(renderer.highlightCodeElement(graphqlCode,"query GetUser { user(id: 1) { id name } }","gql"),true);
assert.equal(graphqlCode.attributes["data-code-language"],"graphql");
assert.ok(findAll(graphqlCode,node=>node.className==="native-code-keyword").length>=1);
const graphqlSchemaCode=new FakeElement("code");
const graphqlSchemaSource="type Query {\n  user: User\n}\ntype User { id: ID! }";
assert.equal(renderer.highlightCodeElement(graphqlSchemaCode,graphqlSchemaSource),true);
assert.equal(graphqlSchemaCode.attributes["data-code-language"],"graphql");
assert.equal(exactText(graphqlSchemaCode),graphqlSchemaSource);

const protobufCode=new FakeElement("code");
const protobufSource='syntax = "proto3"; // schema\n/* first\nsecond */\nmessage User { string name = 1; }';
assert.equal(renderer.highlightCodeElement(protobufCode,protobufSource,"proto"),true);
assert.equal(protobufCode.attributes["data-code-language"],"protobuf");
assert.ok(findAll(protobufCode,node=>node.className==="native-code-keyword").length>=2);
assert.deepEqual(findAll(protobufCode,node=>node.className==="native-code-comment").map(exactText),["// schema","/* first\nsecond */"]);
assert.equal(exactText(protobufCode),protobufSource);

const tomlCode=new FakeElement("code");
const tomlSource='# config\n[database]\nserver = "db.example"\nport = 0x1F\nbanner = """first line\nsecond line"""\nenabled = true';
assert.equal(renderer.highlightCodeElement(tomlCode,tomlSource,"toml"),true);
assert.equal(tomlCode.attributes["data-code-language"],"toml");
assert.deepEqual(findAll(tomlCode,node=>node.className==="native-code-string").map(exactText),
  ['"db.example"','"""first line\nsecond line"""']);
assert.ok(findAll(tomlCode,node=>node.className==="native-code-number").some(node=>exactText(node)==="0x1F"));
assert.equal(exactText(tomlCode),tomlSource);

const forcedPlainCode=new FakeElement("code");
assert.equal(renderer.highlightCodeElement(forcedPlainCode,"const answer = 42;","text"),false);
assert.equal(forcedPlainCode.attributes["data-code-language"],"plain");
assert.equal(forcedPlainCode.childNodes.length,0);
const oversizedCode=new FakeElement("code");
assert.equal(renderer.highlightCodeElement(oversizedCode,"x".repeat(30001),"typescript"),false);
assert.equal(oversizedCode.childNodes.length,0);
const markdownClientSource=await readFile(new URL("../app/chat_client_v1.js",import.meta.url),"utf8");
assert.match(markdownClientSource,/highlightCodeElement\(code,\s*codeText,\s*language\)/,
  "Markdown fenced code must use the same bounded language-aware highlighter");

let mathCalls=[];
window.katex={render(tex,node,options){mathCalls.push({tex,options});node.textContent="rendered";}};
const annotated={version:1,revision:14,finality:"verified-final",assets:[],files:[],root:{tag:"div",children:[
  {tag:"math",math_attrs:{display:"block",displaystyle:"true",scriptlevel:"0",mathvariant:"normal"},children:[{tag:"semantics",children:[
    {tag:"mi",text:"x"},{tag:"annotation",math_attrs:{encoding:"application/x-tex"},text:"x"}
  ]}]}
]}};
const mathHost=new FakeElement("div");
assert(renderer.renderNativeSnapshot(mathHost,annotated));
assert.equal(mathCalls.length,1);
assert.equal(mathCalls[0].tex,"x");
assert.equal(mathCalls[0].options.trust,false);
assert.equal(mathCalls[0].options.throwOnError,true);
const callsBeforeStyledMath=mathCalls.length;
const styledMath={version:1,revision:16,finality:"verified-final",assets:[],files:[],root:{
  tag:"div",children:[{tag:"math",math_attrs:{display:"block",displaystyle:"true",scriptlevel:"0",mathvariant:"normal"},
    children:[{tag:"mfrac",math_attrs:{linethickness:"0.08em",bevelled:"false"},
      children:[{tag:"mi",text:"x"},{tag:"mi",text:"y"}]},
      {tag:"annotation",math_attrs:{encoding:"application/x-tex"},text:"\\frac{x}{y}"}]}]
}};
const styledMathHost=new FakeElement("div");
assert(renderer.renderNativeSnapshot(styledMathHost,styledMath));
assert.equal(mathCalls.length,callsBeforeStyledMath,
  "KaTeX must not discard non-default fraction presentation attributes");
assert.equal(findTag(styledMathHost,"mfrac").attributes.linethickness,"0.08em");
assert.equal(findTag(styledMathHost,"math").attributes.class,"native-mathml");
const sizedMath={version:1,revision:17,finality:"verified-final",assets:[],files:[],root:{
  tag:"math",math_attrs:{display:"block",mathsize:"1.25em",mathcolor:"#123456",mathbackground:"#fafafa",dir:"rtl"},
  children:[{tag:"semantics",children:[{tag:"mi",text:"x"},
    {tag:"annotation",math_attrs:{encoding:"application/x-tex"},text:"x"}]}]
}};
const sizedMathHost=new FakeElement("div");
assert(renderer.renderNativeSnapshot(sizedMathHost,sizedMath));
assert.equal(mathCalls.length,callsBeforeStyledMath,
  "explicit MathML mathsize must not be discarded by KaTeX");
assert.equal(findTag(sizedMathHost,"math").attributes.mathsize,"1.25em");
assert.equal(findTag(sizedMathHost,"math").style.fontSize,"1.25em");
assert.equal(findTag(sizedMathHost,"math").style.color,"#123456");
assert.equal(findTag(sizedMathHost,"math").style.backgroundColor,"#fafafa");
assert.equal(findTag(sizedMathHost,"math").style.direction,"rtl");
const boldMath={version:1,revision:17,finality:"verified-final",assets:[],files:[],root:{
  tag:"math",math_attrs:{display:"block",mathvariant:"bold"},
  children:[{tag:"semantics",children:[{tag:"mi",text:"x"},
    {tag:"annotation",math_attrs:{encoding:"application/x-tex"},text:"x"}]}]
}};
const boldMathHost=new FakeElement("div");
assert(renderer.renderNativeSnapshot(boldMathHost,boldMath));
assert.equal(mathCalls.length,callsBeforeStyledMath,
  "non-default root MathML typography must remain native");
assert.equal(findTag(boldMathHost,"math").attributes.mathvariant,"bold");
assert.equal(findTag(boldMathHost,"math").attributes.class,"native-mathml");
window.katex={render(){throw Error("invalid TeX");}};
assert(renderer.renderNativeSnapshot(mathHost,annotated));
assert.equal(findTag(mathHost,"math").attributes.display,"block");
delete window.katex;


const stressParagraphs=Array.from({length:5000},(_,index)=>({
  tag:"p",text:("native-block-"+String(index).padStart(4,"0")+" ").padEnd(50,"x")
}));
const stressExpected=stressParagraphs.map(node=>node.text).join("");
const stressSnapshot={version:1,revision:17,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:stressParagraphs}};
const stressHost=new FakeElement("div");
assert(renderer.renderNativeSnapshot(stressHost,stressSnapshot));
assert.equal(findAll(stressHost,node=>node.tagName==="p").length,5000);
assert.equal(exactText(stressHost.childNodes[1]),stressExpected);
const tooManySiblings={version:1,revision:18,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:Array.from({length:8193},()=>({tag:"p",text:"x"}))}};
assert.equal(renderer.validateSnapshot(tooManySiblings),false);

const playbackHost=new FakeElement("div");
const playbackSnapshot={version:1,revision:15,finality:"verified-final",assets:[],root:{tag:"p",text:"video"},
  files:[{status:"ready",filename:"sample.mp4",mime_type:"video/mp4",url:"https://chat.example/api/generated-files/abcdef/token_12345678"}]};
const savedProgress=[];
const forcedProgress=[];
const checkpointTimes=[];
assert(renderer.renderNativeSnapshot(playbackHost,playbackSnapshot,[],null,{
  playback:[{fileId:"abcdef",positionMs:42000,updatedAt:1}],
  onPlayback:(id,position,force,at)=>{savedProgress.push([id,position]);forcedProgress.push(force);checkpointTimes.push(at);},
}));
const player=findTag(playbackHost,"video");
player.isConnected=true;
player.currentTime=0;
player.duration=120;
player.events.loadedmetadata();
assert.equal(player.currentTime,42);
assert.equal(player.autoplay,undefined);
player.events.seeked();
assert.equal(savedProgress.length,0);
player.currentTime=12;
player.events.timeupdate();
assert.deepEqual(savedProgress.at(-1),["abcdef",12000]);
assert.equal(forcedProgress.at(-1),false);
const periodicTime=checkpointTimes.at(-1);
player.events.pause();
assert.equal(forcedProgress.at(-1),true);
assert.equal(checkpointTimes.at(-1),periodicTime,"pause must preserve the time of an already captured checkpoint");
const afterPromotion=savedProgress.length;
player.events.pause();
assert.equal(savedProgress.length,afterPromotion);
savedProgress.length=0;

player.currentTime=15;
player.events.seeked();
assert.deepEqual(savedProgress,[["abcdef",15000]]);
assert.equal(forcedProgress.at(-1),true,"seek checkpoints must be forced for immediate remote persistence");
player.currentTime=25;
windowListeners.get("pagehide")();
assert.deepEqual(savedProgress.at(-1),["abcdef",25000]);
assert.equal(forcedProgress.at(-1),true,"pagehide must forward a forced checkpoint");
player.currentTime=35;
document.visibilityState="hidden";
documentListeners.get("visibilitychange")();
assert.deepEqual(savedProgress.at(-1),["abcdef",35000]);
assert.equal(forcedProgress.at(-1),true,"hidden-tab checkpoint must be forced");
player.currentTime=40;
assert.equal(typeof renderer.flushPlaybackWithin,"function");
renderer.flushPlaybackWithin(playbackHost);
assert.deepEqual(savedProgress.at(-1),["abcdef",40000]);
assert.equal(forcedProgress.at(-1),true,"article removal must flush a forced checkpoint before detaching media");

/* A captured reply wrapper must not be a fixed-sized card or scroll box.
   Inner structured cards retain their borders and responsive columns. */
const flowHost=new FakeElement("div");
const flowSnapshot={version:1,revision:16,finality:"verified-final",assets:[],files:[],root:{
  tag:"div",style:{display:"flex",flexDirection:"row",width:"1400px",height:"60px",maxHeight:"80px",padding:"100px",borderStyle:"solid",borderWidth:"2px",borderRadius:"12px"},children:[
    {tag:"p",text:"Before"},
    {tag:"div",style:{display:"grid",width:"768px",height:"120px",minHeight:"120px",gridTemplateColumns:"384px 384px",borderStyle:"solid",borderWidth:"1px",borderRadius:"12px",padding:"16px"},children:[
      {tag:"div",style:{height:"30px",width:"384px"},children:[{tag:"p",text:"Long first cell"}]},
      {tag:"div",style:{height:"30px",width:"384px"},children:[{tag:"p",text:"Long second cell"}]},
    ]},
    {tag:"p",text:"After"},
  ],
}};
assert(renderer.renderNativeSnapshot(flowHost,flowSnapshot));
const flowRoot=flowHost.childNodes[1].childNodes[0];
assert.equal(flowRoot.className,"native-reply-flow");
assert.deepEqual(Object.keys(flowRoot.style),[]);
const innerCard=flowRoot.childNodes[1];
assert.equal(innerCard.style.borderStyle,"solid");
assert.equal(innerCard.style.borderWidth,"1px");
assert.equal(innerCard.style.height,undefined);
assert.equal(innerCard.style.minHeight,undefined);
assert.equal(innerCard.style.gridTemplateColumns,"minmax(0,384fr) minmax(0,384fr)");
assert.equal(innerCard.childNodes[0].style.height,undefined);
assert.equal(innerCard.childNodes[1].style.height,undefined);

const shortFlowHost=new FakeElement("div");
const shortFlowSnapshot={version:1,revision:17,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[{tag:"p",style:{whiteSpace:"nowrap"},children:[
    {tag:"span",style:{display:"inline-block",width:"1558px",minWidth:"1558px",height:"24px",whiteSpace:"nowrap"},text:"Short reply"}
  ]}]}};
assert(renderer.renderNativeSnapshot(shortFlowHost,shortFlowSnapshot));
assert.equal(findTag(shortFlowHost,"p").style.whiteSpace,undefined);
assert.equal(findTag(shortFlowHost,"span").style.width,undefined);
assert.equal(findTag(shortFlowHost,"span").style.minWidth,undefined);
assert.equal(findTag(shortFlowHost,"span").style.whiteSpace,undefined);

// Renderer accepts a 4K-wide canvas raster while retaining a bounded aggregate pixel budget.
const hdCanvas={version:1,revision:18,finality:"verified-final",assets:[],files:[],
  root:{tag:"canvas_raster",png:"iVBORw0KGgo"+"A".repeat(128),width:4096,height:2048}};
assert.equal(renderer.validateSnapshot(hdCanvas),true);
const excessiveCanvas={...hdCanvas,root:{tag:"div",children:[hdCanvas.root,hdCanvas.root]}};
assert.equal(renderer.validateSnapshot(excessiveCanvas),false);


const customControlsHost=new FakeElement("div");
const customControlsSnapshot={version:1,revision:19,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[
    {tag:"button",interaction_id:"nc_19_1",
      control:{kind:"action",label:"Next month",disabled:false}},
    {tag:"button",interaction_id:"nc_19_2",
      control:{kind:"toggle",label:"Show details",disabled:false,pressed:false,role:"checkbox"}}
  ]}};
const customCalls=[];
assert(renderer.renderNativeSnapshot(customControlsHost,customControlsSnapshot,[],async action=>{
  customCalls.push(action);
  return {ok:true,persisted:true};
}));
const customButtons=findAll(customControlsHost,node=>node.tagName==="button");
assert.equal(customButtons.length,2);
assert.equal(customButtons[0].className,"native-action-control");
await customButtons[0].events.click({preventDefault(){}});
assert.deepEqual(JSON.parse(JSON.stringify(customCalls[0])),{
  interaction_id:"nc_19_1",revision:19,action:"activate",value:null
});
assert.equal(customButtons[1].attributes.role,"checkbox");
assert.equal(customButtons[1].attributes["aria-checked"],"false");
assert.equal(customButtons[1].attributes["aria-pressed"],undefined);
await customButtons[1].events.click();
assert.deepEqual(JSON.parse(JSON.stringify(customCalls[1])),{
  interaction_id:"nc_19_2",revision:19,action:"set_pressed",value:true
});
assert.equal(customButtons[1].attributes["aria-checked"],"true");

{
  const snapshot=structuredClone(toggleSnapshot);
  snapshot.root.children[0].control.role="disclosure";
  const host=new FakeElement("host");
  const calls=[];
  assert.equal(interactiveRenderer.validateSnapshot(snapshot),true);
  assert.equal(interactiveRenderer.renderNativeSnapshot(host,snapshot,[],async payload=>{
    calls.push(payload);return {ok:true,persisted:true};
  }),true);
  const control=findTag(host,"button");
  assert.equal(control.attributes["aria-expanded"],"false");
  assert.equal(control.attributes["aria-pressed"],undefined);
  await control.events.click();
  assert.equal(control.attributes["aria-expanded"],"true");
  assert.equal(calls[0].action,"set_pressed");
}


// Group-level authoritative selection: no stale sibling requests or rollback
// to a member's original (rather than latest acknowledged) checked state.
{
  const snapshot={version:1,revision:20,finality:"verified-final",assets:[],files:[],
    root:{tag:"div",children:[0,1,2].map(index=>({
      tag:"input",interaction_id:"nc_20_"+(index+1),
      control:{kind:"radio",label:"Choice "+index,disabled:false,checked:index===0,group:"aria:1"}
    }))}};
  const host=new FakeElement("host"), calls=[];
  let acknowledge;
  assert.equal(renderer.renderNativeSnapshot(host,snapshot,[],payload=>{
    calls.push(payload);
    return new Promise(resolve=>{acknowledge=resolve;});
  }),true);
  const inputs=findAll(host,node=>node.tagName==="input");
  const choose=index=>{
    inputs.forEach((input,i)=>{input.checked=i===index;});
    return inputs[index].events.change();
  };
  const state=()=>inputs.map(input=>input.checked);
  const first=choose(1);
  assert.deepEqual(state(),[true,false,false]);
  await choose(2);
  assert.equal(calls.length,1);
  assert.deepEqual(state(),[true,false,false]);
  acknowledge({ok:true,persisted:true});
  await first;
  assert.deepEqual(state(),[false,true,false]);
  const rejected=choose(0);
  assert.equal(calls.length,2,"previously selected member must be selectable again");
  acknowledge({ok:false});
  await rejected;
  assert.deepEqual(state(),[false,true,false]);
  const accepted=choose(0);
  acknowledge({ok:true});
  await accepted;
  assert.deepEqual(state(),[true,false,false]);
  assert.equal(calls.length,3);
  assert.ok(calls.every(call=>call.action==="set_checked"&&call.value===true));
}


const treeSnapshot={
  version:1,revision:21,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[
    {tag:"div",control:{kind:"tree",label:"Files",disabled:false,group:"tr_21",multiselectable:false},children:[
      {tag:"button",interaction_id:"nc_21_1",control:{kind:"treeitem",label:"src",disabled:false,
        selected:true,expanded:true,expandable:true,group:"tr_21",multiselectable:false,level:1,posinset:1,setsize:2}},
      {tag:"button",interaction_id:"nc_21_2",control:{kind:"treeitem",label:"index.ts",disabled:false,
        selected:false,expanded:false,expandable:false,group:"tr_21",multiselectable:false,level:2,posinset:1,setsize:1}},
      {tag:"button",interaction_id:"nc_21_3",control:{kind:"treeitem",label:"README.md",disabled:false,
        selected:false,expanded:false,expandable:false,group:"tr_21",multiselectable:false,level:1,posinset:2,setsize:2}},
    ]},
  ]},
};
assert.equal(interactiveRenderer.validateSnapshot(treeSnapshot),true);
const multiSelectedTree=structuredClone(treeSnapshot);
multiSelectedTree.root.children[0].children[1].control.selected=true;
assert.equal(interactiveRenderer.validateSnapshot(multiSelectedTree),false);
const mismatchedTreeItem=structuredClone(treeSnapshot);
mismatchedTreeItem.root.children[0].children[1].control.group="tr_22";
assert.equal(interactiveRenderer.validateSnapshot(mismatchedTreeItem),false);
const orphanTreeItem=structuredClone(treeSnapshot);
orphanTreeItem.root.children.push(structuredClone(treeSnapshot.root.children[0].children[0]));
orphanTreeItem.root.children[1].interaction_id="nc_21_4";
assert.equal(interactiveRenderer.validateSnapshot(orphanTreeItem),false);
const enabledItemInDisabledTree=structuredClone(treeSnapshot);
enabledItemInDisabledTree.root.children[0].control.disabled=true;
assert.equal(interactiveRenderer.validateSnapshot(enabledItemInDisabledTree),false);
const treeHost=new FakeElement("host");
const treeCalls=[];
assert.equal(interactiveRenderer.renderNativeSnapshot(treeHost,treeSnapshot,[],async payload=>{
  treeCalls.push(payload);return {ok:true,revision:payload.revision+1,persisted:true};
}),true);
const renderedTree=findAll(treeHost,node=>node.tagName==="div"&&node.attributes.role==="tree")[0];
const renderedTreeItems=findAll(treeHost,node=>node.tagName==="button"&&node.attributes.role==="treeitem");
assert.equal(renderedTree.attributes["aria-label"],"Files");
assert.equal(renderedTree.attributes["aria-multiselectable"],"false");
assert.equal(renderedTreeItems.length,3);
assert.equal(renderedTreeItems[1].attributes["aria-level"],"2");
assert.equal(renderedTreeItems[0].attributes["aria-expanded"],"true");
assert.equal(renderedTreeItems[1].attributes["aria-expanded"],undefined);
await renderedTreeItems[1].click();
assert.deepEqual(treeCalls.map(call=>[call.interaction_id,call.action,call.value,call.revision]),[
  ["nc_21_2","activate",null,21],
]);
const localTreeHost=new FakeElement("host");
assert.equal(interactiveRenderer.renderNativeSnapshot(localTreeHost,treeSnapshot),true);
const localTreeItems=findAll(localTreeHost,node=>node.tagName==="button"&&node.attributes.role==="treeitem");
assert.equal(localTreeItems[0].disabled,true);
await localTreeItems[0].click();
assert.equal(treeCalls.length,1,"local preview must not dispatch tree interactions");
console.log("native-renderer-aria-tree-actions-passed");


const gridSnapshot={
  version:1,revision:41,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[
    {tag:"div",control:{kind:"grid",label:"Tasks",disabled:false,group:"gr_41",
      multiselectable:false,rowcount:2,colcount:2},children:[
      {tag:"button",interaction_id:"nc_41_1",control:{kind:"gridcell",label:"Open",disabled:false,
        selected:true,group:"gr_41",multiselectable:false,role:"gridcell",rowindex:1,colindex:1}},
      {tag:"button",interaction_id:"nc_41_2",control:{kind:"gridcell",label:"Assigned",disabled:false,
        selected:false,group:"gr_41",multiselectable:false,role:"gridcell",rowindex:1,colindex:2}},
      {tag:"button",interaction_id:"nc_41_3",control:{kind:"gridcell",label:"Closed",disabled:false,
        selected:false,group:"gr_41",multiselectable:false,role:"gridcell",rowindex:2,colindex:1}},
    ]},
  ]},
};
assert.equal(interactiveRenderer.validateSnapshot(gridSnapshot),true);
const multiSelectedGrid=structuredClone(gridSnapshot);
multiSelectedGrid.root.children[0].children[1].control.selected=true;
assert.equal(interactiveRenderer.validateSnapshot(multiSelectedGrid),false);
const duplicateGridPosition=structuredClone(gridSnapshot);
duplicateGridPosition.root.children[0].children[1].control.colindex=1;
assert.equal(interactiveRenderer.validateSnapshot(duplicateGridPosition),false);
const mismatchedGridCell=structuredClone(gridSnapshot);
mismatchedGridCell.root.children[0].children[1].control.group="gr_42";
assert.equal(interactiveRenderer.validateSnapshot(mismatchedGridCell),false);
const enabledCellInDisabledGrid=structuredClone(gridSnapshot);
enabledCellInDisabledGrid.root.children[0].control.disabled=true;
assert.equal(interactiveRenderer.validateSnapshot(enabledCellInDisabledGrid),false);
const gridHost=new FakeElement("host");
const gridCalls=[];
assert.equal(interactiveRenderer.renderNativeSnapshot(gridHost,gridSnapshot,[],async payload=>{
  gridCalls.push(payload);return {ok:true,revision:payload.revision+1,persisted:true};
}),true);
const renderedGrid=findAll(gridHost,node=>node.tagName==="div"&&node.attributes.role==="grid")[0];
const renderedCells=findAll(gridHost,node=>node.tagName==="button"&&node.attributes.role==="gridcell");
assert.equal(renderedGrid.attributes["aria-label"],"Tasks");
assert.equal(renderedGrid.attributes["aria-rowcount"],"2");
assert.equal(renderedGrid.attributes["aria-colcount"],"2");
assert.equal(renderedGrid.style.gridTemplateColumns,"repeat(2, minmax(0,1fr))");
assert.equal(renderedCells.length,3);
assert.equal(renderedCells[2].style.gridRowStart,"2");
assert.equal(renderedCells[1].style.gridColumnStart,"2");
await renderedCells[1].click();
assert.deepEqual(gridCalls.map(call=>[call.interaction_id,call.action,call.value,call.revision]),[
  ["nc_41_2","activate",null,41],
]);
const localGridHost=new FakeElement("host");
assert.equal(interactiveRenderer.renderNativeSnapshot(localGridHost,gridSnapshot),true);
const localGridCells=findAll(localGridHost,node=>node.tagName==="button"&&node.attributes.role==="gridcell");
assert.equal(localGridCells[0].disabled,true);
await localGridCells[0].click();
assert.equal(gridCalls.length,1,"local preview must not dispatch grid interactions");
console.log("native-renderer-aria-grid-actions-passed");



const treeGridSnapshot={
  version:1,revision:51,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[
    {tag:"div",control:{kind:"treegrid",label:"Project tasks",disabled:false,group:"tgr_51",
      multiselectable:false,rowcount:2,colcount:2},children:[
      {tag:"div",control:{kind:"treegridrow",group:"tgr_51",rowindex:1,level:1,
        expanded:true,expandable:true,selected:true,disabled:false,colcount:2},children:[
        {tag:"button",interaction_id:"nc_51_1",control:{kind:"treegridcell",label:"src",disabled:false,
          selected:true,group:"tgr_51",multiselectable:false,role:"rowheader",rowindex:1,colindex:1}},
        {tag:"button",interaction_id:"nc_51_2",control:{kind:"treegridcell",label:"Open",disabled:false,
          selected:false,group:"tgr_51",multiselectable:false,role:"gridcell",rowindex:1,colindex:2}},
      ]},
      {tag:"div",control:{kind:"treegridrow",group:"tgr_51",rowindex:2,level:2,
        expanded:false,expandable:false,selected:false,disabled:false,colcount:2},children:[
        {tag:"button",interaction_id:"nc_51_3",control:{kind:"treegridcell",label:"index.ts",disabled:false,
          selected:false,group:"tgr_51",multiselectable:false,role:"rowheader",rowindex:2,colindex:1}},
        {tag:"button",interaction_id:"nc_51_4",control:{kind:"treegridcell",label:"Assigned",disabled:false,
          selected:false,group:"tgr_51",multiselectable:false,role:"gridcell",rowindex:2,colindex:2}},
      ]},
    ]},
  ]},
};
assert.equal(interactiveRenderer.validateSnapshot(treeGridSnapshot),true);
const duplicateTreeGridRow=structuredClone(treeGridSnapshot);
duplicateTreeGridRow.root.children[0].children[1].control.rowindex=1;
duplicateTreeGridRow.root.children[0].children[1].children.forEach(cell=>cell.control.rowindex=1);
assert.equal(interactiveRenderer.validateSnapshot(duplicateTreeGridRow),false);
const mismatchedTreeGridCell=structuredClone(treeGridSnapshot);
mismatchedTreeGridCell.root.children[0].children[1].children[0].control.rowindex=1;
assert.equal(interactiveRenderer.validateSnapshot(mismatchedTreeGridCell),false);
const orphanTreeGridCell=structuredClone(treeGridSnapshot);
orphanTreeGridCell.root.children[0].children.push(structuredClone(treeGridSnapshot.root.children[0].children[0].children[0]));
orphanTreeGridCell.root.children[0].children[2].interaction_id="nc_51_5";
assert.equal(interactiveRenderer.validateSnapshot(orphanTreeGridCell),false);
const treeGridHost=new FakeElement("host");
const treeGridCalls=[];
assert.equal(interactiveRenderer.renderNativeSnapshot(treeGridHost,treeGridSnapshot,[],async payload=>{
  treeGridCalls.push(payload);return {ok:true,revision:payload.revision+1,persisted:true};
}),true);
const renderedTreeGrid=findAll(treeGridHost,node=>node.tagName==="div"&&node.attributes.role==="treegrid")[0];
const renderedTreeGridRows=findAll(treeGridHost,node=>node.tagName==="div"&&node.attributes.role==="row");
const renderedTreeGridCells=findAll(treeGridHost,node=>node.tagName==="button"&&node.attributes.role==="gridcell"||node.tagName==="button"&&node.attributes.role==="rowheader");
assert.equal(renderedTreeGrid.attributes["aria-rowcount"],"2");
assert.equal(renderedTreeGridRows.length,2);
assert.equal(renderedTreeGridRows[1].attributes["aria-level"],"2");
assert.equal(renderedTreeGridRows[0].attributes["aria-expanded"],"true");
assert.equal(renderedTreeGridCells.length,4);
assert.equal(renderedTreeGridCells[0].tabIndex,0);
renderedTreeGrid.focus();
const key=(name)=>renderedTreeGrid.dispatchEvent({type:"keydown",key:name,preventDefault(){}});
key("ArrowDown");
assert.equal(document.activeElement,renderedTreeGridCells[0]);
key("ArrowRight");
assert.equal(document.activeElement,renderedTreeGridCells[2]);
key("ArrowLeft");
assert.equal(document.activeElement,renderedTreeGridCells[0]);
key("Enter");
await Promise.resolve();await Promise.resolve();
assert.deepEqual(treeGridCalls.map(call=>[call.interaction_id,call.action,call.value,call.revision]),[
  ["nc_51_1","activate",null,51],
]);
const localTreeGridHost=new FakeElement("host");
assert.equal(interactiveRenderer.renderNativeSnapshot(localTreeGridHost,treeGridSnapshot),true);
const localTreeGridCells=findAll(localTreeGridHost,node=>node.tagName==="button"&&
  ["gridcell","rowheader","columnheader"].includes(node.attributes.role));
assert.equal(localTreeGridCells.length,4);
assert.equal(localTreeGridCells[0].disabled,true);
await localTreeGridCells[0].click();
assert.equal(treeGridCalls.length,1,"local preview must not dispatch TreeGrid interactions");
console.log("native-renderer-aria-treegrid-actions-passed");



const externalDialogSnapshot={
  version:1,revision:61,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[
    {tag:"button",interaction_id:"nc_61_1",control:{
      kind:"toggle",label:"More actions",disabled:false,pressed:true,
      role:"disclosure",popup_kind:"dialog",
    }},
    {tag:"div",control:{
      kind:"dialog",label:"Export options",modal:true,open:true,
      source_id:"portal-export-dialog",trigger_interaction_id:"nc_61_1",
    },children:[
      {tag:"button",interaction_id:"nc_61_2",control:{
        kind:"action",label:"Confirm export",disabled:false,
      }},
      {tag:"button",interaction_id:"nc_61_3",control:{
        kind:"action",label:"Cancel export",disabled:false,
      }},
    ]},
  ]},
};
assert.equal(interactiveRenderer.validateSnapshot(externalDialogSnapshot),true);
const orphanDialogSnapshot=structuredClone(externalDialogSnapshot);
orphanDialogSnapshot.root.children[1].control.trigger_interaction_id="nc_61_9";
assert.equal(interactiveRenderer.validateSnapshot(orphanDialogSnapshot),false);
const duplicateDialogSnapshot=structuredClone(externalDialogSnapshot);
duplicateDialogSnapshot.root.children.push(structuredClone(duplicateDialogSnapshot.root.children[1]));
assert.equal(interactiveRenderer.validateSnapshot(duplicateDialogSnapshot),false);
const externalDialogHost=new FakeElement("host");
document.body.appendChild(externalDialogHost);
const externalDialogCalls=[];
assert.equal(interactiveRenderer.renderNativeSnapshot(externalDialogHost,externalDialogSnapshot,[],async payload=>{
  externalDialogCalls.push(payload);return {ok:true,revision:payload.revision+1,persisted:true};
}),true);
const renderedDialogTrigger=findAll(externalDialogHost,node=>node.className==="native-toggle-control")[0];
const renderedPortalDialog=findAll(document.body,node=>node.className==="native-dialog-portal")[0];
const renderedDialogOverlay=findAll(document.body,node=>node.className==="native-dialog-portal-overlay")[0];
assert.ok(renderedDialogTrigger && renderedPortalDialog && renderedDialogOverlay);
assert.equal(renderedPortalDialog.parentElement,renderedDialogOverlay);
assert.equal(renderedDialogOverlay.parentElement,document.body);
assert.equal(renderedDialogTrigger.getAttribute("aria-haspopup"),"dialog");
assert.equal(renderedDialogTrigger.getAttribute("aria-controls"),renderedPortalDialog.getAttribute("id"));
assert.equal(renderedPortalDialog.getAttribute("role"),"dialog");
assert.equal(renderedPortalDialog.getAttribute("aria-label"),"Export options");
assert.equal(renderedPortalDialog.getAttribute("aria-modal"),"true");
const renderedDialogActions=findAll(document.body,node=>node.className==="native-action-control");
assert.equal(renderedDialogActions.length,2);
assert.equal(document.activeElement,renderedDialogActions[0],
  "opening a modal dialog moves focus to its first available action");
document.activeElement=renderedDialogActions[1];
let forwardTabPrevented=false;
await renderedPortalDialog.dispatchEvent({
  type:"keydown",key:"Tab",shiftKey:false,
  preventDefault(){forwardTabPrevented=true;},stopPropagation(){},
});
assert.equal(forwardTabPrevented,true);
assert.equal(document.activeElement,renderedDialogActions[0],
  "Tab is trapped at the end of the modal dialog");
document.activeElement=renderedDialogActions[0];
let reverseTabPrevented=false;
await renderedPortalDialog.dispatchEvent({
  type:"keydown",key:"Tab",shiftKey:true,
  preventDefault(){reverseTabPrevented=true;},stopPropagation(){},
});
assert.equal(reverseTabPrevented,true);
assert.equal(document.activeElement,renderedDialogActions[1],
  "Shift+Tab is trapped at the start of the modal dialog");
renderedDialogTrigger.setAttribute("aria-busy","true");
await renderedDialogOverlay.dispatchEvent({type:"click",target:renderedDialogOverlay});
assert.equal(externalDialogCalls.length,0,"busy dialog trigger ignores backdrop dismissal");
renderedDialogTrigger.removeAttribute("aria-busy");
await renderedPortalDialog.dispatchEvent({
  type:"keydown",key:"Escape",preventDefault(){},stopPropagation(){},
});
await Promise.resolve();await Promise.resolve();
assert.deepEqual(externalDialogCalls.map(call=>[
  call.interaction_id,call.action,call.value,call.revision,
]),[["nc_61_1","set_pressed",false,61]]);
assert.equal(document.activeElement,renderedDialogTrigger,
  "Escape closes through the verified trigger and restores focus");
assert.equal(renderedDialogTrigger.getAttribute("aria-expanded"),"false");
assert.equal(renderedDialogOverlay.hidden,false,"snapshot refresh may still be pending");
await renderedDialogOverlay.dispatchEvent({type:"click",target:renderedDialogOverlay});
await renderedPortalDialog.dispatchEvent({type:"keydown",key:"Escape",preventDefault(){},stopPropagation(){}});
assert.equal(externalDialogCalls.length,1,
  "dismissal must not toggle a just-closed dialog open again before snapshot replacement");
const closedExternalDialog={...structuredClone(externalDialogSnapshot),revision:62,
  root:{tag:"div",children:[
    {...structuredClone(externalDialogSnapshot.root.children[0]),interaction_id:"nc_62_1",
      control:{...structuredClone(externalDialogSnapshot.root.children[0].control),pressed:false}},
    {tag:"div",control:{...structuredClone(externalDialogSnapshot.root.children[1].control),
      open:false,trigger_interaction_id:"nc_62_1"},children:[]},
  ]},
};
assert.equal(interactiveRenderer.validateSnapshot(closedExternalDialog),true);
const previousDialogOverlay=renderedDialogOverlay;
assert.equal(interactiveRenderer.renderNativeSnapshot(externalDialogHost,closedExternalDialog),true);
const closedPortalDialog=findClass(document.body,"native-dialog-portal");
const closedDialogOverlay=findClass(document.body,"native-dialog-portal-overlay");
assert.equal(previousDialogOverlay.parentElement,null,
  "a body-level dialog portal must be removed when its owner snapshot is replaced");
assert.equal(closedPortalDialog.hidden,true);
assert.equal(closedDialogOverlay.hidden,true);
const closedDialogTrigger=findAll(externalDialogHost,node=>node.className==="native-toggle-control")[0];
assert.equal(document.activeElement,closedDialogTrigger,
  "closing a portal dialog restores focus to the new snapshot's trigger");
let staleEscapePrevented=false;
await renderedPortalDialog.dispatchEvent({
  type:"keydown",key:"Escape",preventDefault(){staleEscapePrevented=true;},stopPropagation(){},
});
await renderedDialogOverlay.dispatchEvent({type:"click",target:renderedDialogOverlay});
await Promise.resolve();await Promise.resolve();
assert.equal(staleEscapePrevented,false,"replaced dialog no longer handles Escape");
assert.equal(externalDialogCalls.length,1,"detached portal cannot dispatch stale interactions");
assert.equal(document.activeElement,closedDialogTrigger,"detached portal cannot steal focus");
externalDialogHost.remove();
console.log("native-renderer-external-dialog-portal-passed");

// An old render may still have an in-flight Worker acknowledgment when a
// replacement (even of the same revision) is installed.
const generationHost=new FakeElement("host");
document.body.appendChild(generationHost);
const generationCalls=[];
let finishOldToggle;
assert.equal(interactiveRenderer.renderNativeSnapshot(generationHost,externalDialogSnapshot,[],payload=>{
  generationCalls.push(payload);
  return new Promise(resolve=>{finishOldToggle=resolve;});
}),true);
const generationOldTrigger=findAll(generationHost,node=>node.className==="native-toggle-control")[0];
const pendingOldToggle=generationOldTrigger.click();
assert.equal(generationCalls.length,1);
assert.equal(generationOldTrigger.getAttribute("aria-busy"),"true");
assert.equal(interactiveRenderer.renderNativeSnapshot(generationHost,externalDialogSnapshot,[],async payload=>{
  generationCalls.push(payload);return {ok:true,persisted:true};
}),true);
const generationNewTrigger=findAll(generationHost,node=>node.className==="native-toggle-control")[0];
assert.notEqual(generationOldTrigger,generationNewTrigger);
finishOldToggle({ok:true,persisted:false});
await pendingOldToggle;
assert.equal(generationOldTrigger.getAttribute("aria-expanded"),"true","late acknowledgment must not mutate obsolete toggle");
assert.equal(generationOldTrigger.getAttribute("title"),null);
assert.equal(generationNewTrigger.getAttribute("aria-expanded"),"true");
await generationOldTrigger.click();
assert.equal(generationCalls.length,1,"stale trigger cannot dispatch after replacement");
await generationNewTrigger.click();
assert.equal(generationCalls.length,2,"replacement trigger can dispatch normally");
generationHost.remove();
await generationNewTrigger.click();
assert.equal(generationCalls.length,2,"detached host cannot dispatch through retained trigger");
console.log("native-renderer-dialog-generation-isolation-passed");



// Source chips with more than eight citations must retain the full bounded set.
const manySourceReferences=Array.from({length:12},(_,index)=>({
  id:"turnMany"+index,
  url:"https://source-"+String(index).padStart(2,"0")+".example.org/reference/"+index,
  title:"Source "+(index+1),
  snippet:"Description for source "+(index+1),
}));
const manySourceSnapshot={
  version:1,revision:71,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[
    {tag:"button",interaction_id:"nc_71_1",control:{
      kind:"action",label:"Sources+11",disabled:false,
    }},
  ]},
};
const manySourceHost=new FakeElement("host");
assert.equal(interactiveRenderer.validateSnapshot(manySourceSnapshot),true);
assert.equal(interactiveRenderer.renderNativeSnapshot(manySourceHost,manySourceSnapshot,manySourceReferences),true);
assert.equal(closedDialogOverlay.parentElement,null,
  "detaching the owner host prunes its remaining hidden dialog portal");
const manySourceWrapper=findAll(manySourceHost,node=>node.className==="native-source-chip-with-links")[0];
const manySourceTrigger=findAll(manySourceHost,node=>node.className==="native-source-chip-trigger")[0];
assert.ok(manySourceWrapper && manySourceTrigger);
manySourceTrigger.click();
const manySourceLinks=findAll(document.body,node=>
  node.className==="native-inline-reference" && String(node.href||"").includes("source-"));
assert.equal(manySourceLinks.length,12,
  "a Sources+11 pill must expose all twelve source cards instead of truncating at eight");
manySourceTrigger.click();


// Bounded text-entry fields are rendered only inside their matching verified dialog portal.
const dialogTextSnapshot={
  version:1,revision:63,finality:"verified-final",assets:[],files:[],
  root:{tag:"div",children:[
    {tag:"button",interaction_id:"nc_63_1",control:{
      kind:"toggle",label:"Open search",disabled:false,pressed:true,
      role:"disclosure",popup_kind:"dialog",
    }},
    {tag:"div",control:{
      kind:"dialog",label:"Search",modal:true,open:true,
      source_id:"portal-search-dialog",trigger_interaction_id:"nc_63_1",
    },children:[
      {tag:"div",children:[
        {tag:"input",interaction_id:"nc_63_2",control:{
          kind:"text",label:"Search terms",disabled:false,input_type:"text",
          value:"seed",max_length:64,dialog_source_id:"portal-search-dialog",
        }},
      ]},
    ]},
  ]},
};
assert.equal(interactiveRenderer.validateSnapshot(dialogTextSnapshot),true);
const wrongDialogText=structuredClone(dialogTextSnapshot);
wrongDialogText.root.children[1].children[0].children[0].control.dialog_source_id="other-dialog";
assert.equal(interactiveRenderer.validateSnapshot(wrongDialogText),false);
const unscopedDialogText=structuredClone(dialogTextSnapshot);
const unscopedDialogNode=unscopedDialogText.root.children[1];
const unscopedInput=structuredClone(unscopedDialogNode.children[0].children[0]);
unscopedDialogNode.children=[];
unscopedDialogText.root.children.push(unscopedInput);
assert.equal(interactiveRenderer.validateSnapshot(unscopedDialogText),false);
const unsafeDialogText=structuredClone(dialogTextSnapshot);
unsafeDialogText.root.children[1].children[0].children[0].control.input_type="password";
assert.equal(interactiveRenderer.validateSnapshot(unsafeDialogText),false);
const dialogTextHost=new FakeElement("host");
document.body.appendChild(dialogTextHost);
const dialogTextCalls=[];
assert.equal(interactiveRenderer.renderNativeSnapshot(dialogTextHost,dialogTextSnapshot,[],async payload=>{
  dialogTextCalls.push(payload);return {ok:true,revision:payload.revision+1,persisted:true};
}),true);
const renderedDialogText=findAll(document.body,node=>node.tagName==="input" &&
  node.getAttribute("aria-label")==="Search terms")[0];
assert.ok(renderedDialogText);
assert.equal(renderedDialogText.type,"text");
assert.equal(renderedDialogText.value,"seed");
assert.equal(renderedDialogText.maxLength,64);
renderedDialogText.value="new search";
await renderedDialogText.events.change();
assert.deepEqual(dialogTextCalls.map(call=>[
  call.interaction_id,call.action,call.value,call.revision,
]),[["nc_63_2","set_value","new search",63]]);
dialogTextHost.remove();
console.log("native-renderer-bounded-dialog-text-input-passed");

// Grouped dialog controls use the same per-render ACK fence as toggles.
{
  const radios={version:1,revision:21,finality:"verified-final",assets:[],files:[],
    root:{tag:"div",children:[0,1,2].map(index=>({
      tag:"input",interaction_id:"nc_21_"+(index+1),
      control:{kind:"radio",label:"Choice "+index,disabled:false,checked:index===0,group:"aria:1"}
    }))}};
  for(const [snapshot,selector,invoke,selected] of [
    [radios,node=>node.tagName==="input",node=>{node.checked=true;return node.events.change();},node=>node.checked],
    [concurrentTabs,node=>node.attributes.role==="tab",node=>node.click(),node=>node.getAttribute("aria-selected")==="true"],
    [multiListboxSnapshot,node=>node.attributes.role==="option",node=>node.click(),node=>node.getAttribute("aria-selected")==="true"],
  ]){
    const host=new FakeElement("host");
    document.body.appendChild(host);
    const previousCalls=[];
    let settle;
    assert.equal(interactiveRenderer.renderNativeSnapshot(host,snapshot,[],payload=>{
      previousCalls.push(payload);
      if(previousCalls.length===1)return new Promise(resolve=>{settle=resolve;});
      return {ok:true,persisted:false};
    }),true);
    const previous=findAll(host,selector);
    const pending=invoke(previous[2]);
    assert.equal(previousCalls.length,1);
    assert.equal(previous[2].getAttribute("aria-busy"),"true");
    let currentCalls=0;
    assert.equal(interactiveRenderer.renderNativeSnapshot(host,snapshot,[],async()=>{
      currentCalls++;return {ok:true,persisted:true};
    }),true);
    const current=findAll(host,selector);
    settle(snapshot===concurrentTabs?{ok:false}:{ok:true,persisted:false});
    await pending;
    assert.equal(selected(previous[2]),false,"stale ACK must not update the old selection");
    assert.equal(previous[2].getAttribute("title"),null,"stale ACK must not surface a status");
    assert.equal(previous[2].getAttribute("aria-invalid"),null,"stale rejection must not mark an old control invalid");
    assert.equal(selected(current[2]),false);
    await invoke(previous[2]);
    assert.equal(previousCalls.length,1,"replaced grouped control must not dispatch");
    await invoke(current[2]);
    assert.equal(currentCalls,1,"current grouped control still dispatches");
    assert.equal(selected(current[2]),true);
    host.remove();
    await invoke(current[1]);
    assert.equal(currentCalls,1,"detached grouped control must not dispatch");
  }
}

// Portal lifetime follows the rendered placeholder, not just the message host.
{
  let observer;
  const portalWindow={location:{origin:"https://chat.example"}};
  class PortalObserver {
    constructor(callback){this.callback=callback;this.observing=false;observer=this;}
    observe(){this.observing=true;}
    disconnect(){this.observing=false;}
  }
  vm.runInNewContext(source,{window:portalWindow,URL,document,MutationObserver:PortalObserver});
  const portalRenderer=portalWindow.Chat2APINativeRendererV1;
  const owner=new FakeElement("host"),survivor=new FakeElement("host");
  document.body.append(owner,survivor);
  let calls=0;
  const reportAction=async()=>{calls++;return {ok:true};};
  assert.equal(portalRenderer.renderNativeSnapshot(owner,externalDialogSnapshot,[],reportAction),true);
  assert.equal(portalRenderer.renderNativeSnapshot(survivor,externalDialogSnapshot,[],reportAction),true);
  const liveOverlays=findAll(document.body,node=>node.className==="native-dialog-portal-overlay");
  const oldOverlay=liveOverlays.at(-2), survivorOverlay=liveOverlays.at(-1);
  const oldDialog=oldOverlay.childNodes[0];
  const marker=findClass(owner,"native-dialog-portal-placeholder");
  marker.remove();
  assert.equal(owner.isConnected,true);
  let staleEscapePrevented=false;
  await oldDialog.dispatchEvent({type:"keydown",key:"Escape",preventDefault(){staleEscapePrevented=true;}});
  await oldOverlay.dispatchEvent({type:"click",target:oldOverlay});
  assert.equal(calls,0,"ownerless overlay must not dispatch a close even before pruning");
  assert.equal(staleEscapePrevented,false);
  const staleAction=findClass(oldDialog,"native-action-control");
  await staleAction.click();
  assert.equal(calls,0,"ownerless dialog children must not dispatch before portal pruning");
  const liveAction=findClass(survivorOverlay,"native-action-control");
  await liveAction.click();
  assert.equal(calls,1,"still-owned dialog children must continue dispatching");
  observer.callback();
  assert.equal(oldOverlay.isConnected,false,"host reuse must remove its orphaned body portal");
  assert.equal(survivorOverlay.isConnected,true,"other portal must remain untouched");
  assert.equal(observer.observing,true);
  survivor.remove();
  observer.callback();
  assert.equal(survivorOverlay.isConnected,false);
  assert.equal(observer.observing,false,"last portal removal must stop the body observer");
  assert.equal(portalRenderer.renderNativeSnapshot(owner,externalDialogSnapshot,[],reportAction),true);
  assert.equal(observer.observing,true,"subsequent rendering re-arms native portal cleanup");
  // Synchronous refresh can precede MutationObserver delivery.
  findClass(owner,"native-dialog-portal-placeholder").remove();
  const outside=new FakeElement("button");
  document.body.appendChild(outside);
  outside.focus();
  const closed=structuredClone(externalDialogSnapshot);
  closed.root.children[0].control.pressed=false;
  closed.root.children[1].control.open=false;
  assert.equal(portalRenderer.renderNativeSnapshot(owner,closed,[],reportAction),true);
  assert.equal(document.activeElement===outside,true,
    "ownerless open dialog must not restore trigger focus on a closed refresh");
  outside.remove();
  owner.remove();
  observer.callback();
}

// Mouse hover can supersede a focused citation without an intervening blur.
{
  let observer;
  const tooltipWindow={location:{origin:"https://chat.example"},innerWidth:1024,innerHeight:768};
  class TooltipObserver {
    constructor(callback){this.callback=callback;observer=this;}
    observe(){this.observing=true;}
    disconnect(){this.observing=false;}
  }
  const tooltipDocument={...document,querySelector:selector=>document.body.querySelector(selector)};
  vm.runInNewContext(source,{window:tooltipWindow,URL,document:tooltipDocument,MutationObserver:TooltipObserver});
  const tooltipRenderer=tooltipWindow.Chat2APINativeRendererV1;
  const host=new FakeElement("host");
  document.body.appendChild(host);
  const snapshot={version:1,revision:22,finality:"verified-final",assets:[],files:[],root:{tag:"p",text:"Two citations"}};
  assert.equal(tooltipRenderer.renderNativeSnapshot(host,snapshot,[
    {url:"https://docs.python.org/3/",title:"Python"},
    {url:"https://example.org/reference",title:"Reference"},
  ]),true);
  const [first,second]=findAll(host,node=>node.className==="native-source-reference");
  await first.dispatchEvent({type:"focus",target:first});
  const oldTooltip=findClass(document.body,"native-reference-overlay");
  assert.ok(oldTooltip?.isConnected);
  assert.equal(first.getAttribute("aria-describedby"),oldTooltip.id);
  await second.dispatchEvent({type:"mouseenter",target:second});
  const newTooltip=findClass(document.body,"native-reference-overlay");
  assert.notEqual(newTooltip,oldTooltip);
  assert.equal(first.getAttribute("aria-describedby"),null,"superseded link must not point at a removed tooltip");
  assert.equal(second.getAttribute("aria-describedby"),newTooltip.id);
  host.remove();
  observer.callback();
  assert.equal(newTooltip.isConnected,false,"removing the tooltip owner must remove its body portal");
  assert.equal(second.getAttribute("aria-describedby"),null);
  assert.equal(observer.observing,false,"tooltip observer must detach when no tooltip remains");
}

// The empty-conversation path removes an old message without another render.
{
  let notifyRemoval=()=>{};
  let observing=false;
  const positioners=new Set();
  const chipWindow={location:{origin:"https://chat.example"},innerWidth:1024,innerHeight:768,
    addEventListener(name,fn){if(name==="resize")positioners.add(fn);},
    removeEventListener(name,fn){if(name==="resize")positioners.delete(fn);}};
  class ChipObserver {
    constructor(callback){notifyRemoval=callback;}
    observe(){observing=true;}
    disconnect(){observing=false;}
  }
  vm.runInNewContext(source,{window:chipWindow,URL,document,MutationObserver:ChipObserver});
  const chipRenderer=chipWindow.Chat2APINativeRendererV1;
  const openHost=new FakeElement("host"),closedHost=new FakeElement("host");
  document.body.append(openHost,closedHost);
  for(const host of [openHost,closedHost]){
    assert.equal(chipRenderer.renderNativeSnapshot(host,genericSourceSnapshot,sourceChipReferences),true);
    findClass(host,"native-source-chip-trigger").click();
  }
  const [openPortal,closedPortal]=findAll(document.body,node=>node.className==="native-source-chip-links").slice(-2);
  // Keyboard/assistive activation sends click without an outside pointerdown.
  const firstTrigger=findClass(openHost,"native-source-chip-trigger");
  const secondTrigger=findClass(closedHost,"native-source-chip-trigger");
  assert.equal(firstTrigger.getAttribute("aria-expanded"),"false",
    "activating another citation without pointerdown must close the old one");
  assert.equal(secondTrigger.getAttribute("aria-expanded"),"true");
  assert.equal(positioners.size,1,"only the new citation may keep a resize listener");
  secondTrigger.click();
  firstTrigger.click();
  assert.equal(closedPortal.isConnected,true,"closing preserves the owned hidden portal");
  assert.equal(positioners.size,1);
  openHost.remove();
  notifyRemoval();
  assert.equal(openPortal.isConnected,false,"removing the message must dispose its open citation portal without another render");
  assert.equal(closedPortal.isConnected,true,"other mounted citation portal must remain owned");
  assert.equal(positioners.size,0,"orphaned popup must release positioning listeners");
  closedHost.remove();
  notifyRemoval();
  assert.equal(closedPortal.isConnected,false,"the hidden portal must also follow its owner");
  assert.equal(observing,false,"when no portals remain the observer must disconnect");
}

// An open dialog snapshot refresh must not send a keyboard user back to its
// first action when the currently focused control still exists in that dialog.
{
  const focusHost=new FakeElement("host");
  document.body.appendChild(focusHost);
  const activated=async()=>({ok:true});
  assert.equal(interactiveRenderer.renderNativeSnapshot(focusHost,externalDialogSnapshot,[],activated),true);
  const oldOverlay=findAll(document.body,node=>node.className==="native-dialog-portal-overlay").at(-1);
  const oldControls=findAll(oldOverlay,node=>node.className==="native-action-control");
  oldControls[1].focus();
  assert.equal(interactiveRenderer.renderNativeSnapshot(focusHost,externalDialogSnapshot,[],activated),true);
  const currentOverlay=findAll(document.body,node=>node.className==="native-dialog-portal-overlay").at(-1);
  const currentControls=findAll(currentOverlay,node=>node.className==="native-action-control");
  assert.equal(oldOverlay.isConnected,false);
  assert.equal(document.activeElement,currentControls[1],"open snapshot refresh must preserve the focused action");
  assert.equal(document.activeElement.focusOptions?.preventScroll,true);
  const reduced=structuredClone(externalDialogSnapshot);
  reduced.root.children[1].children.pop();
  assert.equal(interactiveRenderer.renderNativeSnapshot(focusHost,reduced,[],activated),true);
  const reducedOverlay=findAll(document.body,node=>node.className==="native-dialog-portal-overlay").at(-1);
  assert.equal(document.activeElement,findAll(reducedOverlay,node=>node.className==="native-action-control")[0],
    "missing focused action should use the new dialog's first available control");
  const outsideAction=new FakeElement("button");
  document.body.appendChild(outsideAction);
  outsideAction.focus();
  assert.equal(interactiveRenderer.renderNativeSnapshot(focusHost,externalDialogSnapshot,[],activated),true);
  assert.equal(document.activeElement,outsideAction,"same dialog refresh must not steal focus from outside");
  const newDialog=structuredClone(externalDialogSnapshot);
  newDialog.root.children[1].control.source_id="another-export-dialog";
  assert.equal(interactiveRenderer.renderNativeSnapshot(focusHost,newDialog,[],activated),true);
  const newOverlay=findAll(document.body,node=>node.className==="native-dialog-portal-overlay").at(-1);
  assert.equal(document.activeElement,findAll(newOverlay,node=>node.className==="native-action-control")[0],
    "a fresh dialog still focuses its first control");
  outsideAction.remove();
  focusHost.remove();
}

// Painted editor wrappers and viewport buttons belong to the source page.
// Replaying their fills behind a card paints its 12px/16px outer margins.
{
  const shell=(...children)=>({tag:"div",style:{display:"flex",backgroundColor:"#eeeeee",padding:"12px"},children});
  const scroll={tag:"button",interaction_id:"nc_1_1",control:{kind:"action",label:"Scroll to bottom",disabled:false}};
  const pre={tag:"pre",children:[{tag:"code",text:".demo { display: grid; }"}]};
  const editor=shell(shell(shell(),shell({tag:"span",text:"CSS"}),shell(scroll)),shell(shell(shell(pre))));
  const host=new FakeElement("div");
  const root={tag:"div",children:[{tag:"p",text:"Before"},editor,{tag:"p",text:"After"}]};
  assert(renderer.renderNativeSnapshot(host,{version:1,revision:1,finality:"verified-final",assets:[],files:[],root}));
  assert.equal(findAll(host,n=>n.style?.backgroundColor==="#eeeeee").length,0);
  assert.equal(findAll(host,n=>n.className==="native-code-block").length,1);
  assert.equal(findAll(host,n=>n.className==="native-code-language")[0].textContent,"CSS");
  assert.equal(exactText(findTag(host,"pre")),".demo { display: grid; }");
  assert.equal(findAll(host,n=>n.textContent==="Scroll to bottom").length>0,false);
  assert.equal(renderer.codeCardFilter(root)(editor),true);
  const widget=shell({tag:"p",text:"CSS examples"},pre,
    {...scroll,control:{...scroll.control,label:"Run"}});
  assert.equal(renderer.codeCardFilter(widget)(widget),false);
  const mixed=new FakeElement("div");
  assert(renderer.renderNativeSnapshot(mixed,{version:1,revision:1,finality:"verified-final",
    assets:[],files:[],root:widget}));
  assert.ok(exactText(mixed).includes("CSS examples") && findAll(mixed,n=>n.textContent==="Run").length===1);
}

// Nested native actions participate in the dialog's ordinary DOM tab order.
{
  const nested=structuredClone(externalDialogSnapshot);
  const controls=nested.root.children[1].children;
  nested.root.children[1].children=[{tag:"div",children:[controls[0]]},controls[1]];
  const host=new FakeElement("host");
  document.body.appendChild(host);
  assert.equal(interactiveRenderer.renderNativeSnapshot(host,nested,[],async()=>({ok:true})),true);
  const overlay=findAll(document.body,node=>node.className==="native-dialog-portal-overlay").at(-1);
  const dialog=overlay.childNodes[0];
  const actions=findAll(dialog,node=>node.className==="native-action-control");
  assert.equal(document.activeElement===actions[0],true,"focus must start at nested first action in DOM order");
  actions[1].focus();
  await dialog.dispatchEvent({type:"keydown",key:"Tab",shiftKey:false,preventDefault(){},stopPropagation(){}});
  assert.equal(document.activeElement===actions[0],true,"Tab from DOM-last must wrap to nested first action");
  await dialog.dispatchEvent({type:"keydown",key:"Tab",shiftKey:true,preventDefault(){},stopPropagation(){}});
  assert.equal(document.activeElement===actions[1],true,"Shift+Tab from DOM-first must wrap to DOM-last");
  host.remove();
}

{
  const part=process.env.CT2_NATIVE_C_CASE || "all";
  const snapshot=children=>({version:1,revision:97,finality:"verified-final",assets:[],files:[],root:{tag:"div",children}});
  const cSource="#include <stdio.h>\nint main(void) { return 0; }";
  const cppSource="#include <iostream>\nint main() { std::cout << 1; }";
  const pre=text=>({tag:"pre",children:[{tag:"code",text}]});
  const labels=host=>findAll(host,n=>n.className==="native-code-language").map(exactText);
  if(part==="all"||part==="normalize"){
    assert.equal(renderer.normalizeCodeLanguage("C"),"c");
    assert.equal(renderer.normalizeCodeLanguage("language-c"),"c");
    assert.equal(renderer.normalizeCodeLanguage("C++"),"cpp");
    assert.equal(renderer.detectCodeLanguage(cSource,"C"),"c");
    assert.equal(renderer.detectCodeLanguage(cppSource,"C++"),"cpp");
  }
  if(part==="all"||part==="adjacent"){
    const host=new FakeElement("div");
    assert(renderer.renderNativeSnapshot(host,snapshot([
      {tag:"p",text:"C"},
      {tag:"div",style:{display:"flex",flexDirection:"column"},children:[pre(cSource)]},
      {tag:"p",text:"After code"}
    ])));
    assert.deepEqual(labels(host),["C"]);
    assert.deepEqual(findAll(host,n=>n.tagName==="p").map(exactText),["After code"]);
    const code=findTag(host,"code");
    assert.equal(code.attributes["data-code-language"],"c");
    assert.equal(exactText(code),cSource);
    assert(findAll(code,n=>n.className==="native-code-keyword").some(n=>exactText(n)==="int"));
  }
  if(part==="all"||part==="card"){
    const host=new FakeElement("div");
    const shell=(...children)=>({tag:"div",style:{display:"flex",backgroundColor:"#eeeeee",padding:"12px"},children});
    const editor=shell(shell({tag:"span",text:"C"}),shell(pre(cSource)));
    assert(renderer.renderNativeSnapshot(host,snapshot([{tag:"p",text:"Before"},editor,{tag:"p",text:"After"}])));
    assert.deepEqual(labels(host),["C"]);
    assert.equal(exactText(findTag(host,"pre")),cSource);
    assert.equal(findTag(host,"code").attributes["data-code-language"],"c");
  }
  if(part==="all"||part==="conflict"){
    const host=new FakeElement("div");
    assert(renderer.renderNativeSnapshot(host,snapshot([
      {tag:"p",text:"C"},
      {tag:"div",style:{display:"flex",flexDirection:"column"},children:[pre(cppSource)]},
      {tag:"p",text:"After code"}
    ])));
    assert.deepEqual(labels(host),["C++"]);
    assert.deepEqual(findAll(host,n=>n.tagName==="p").map(exactText),["C","After code"],
      "a conflicting C label is not silently swallowed into strong C++ source");
    assert.equal(exactText(findTag(host,"pre")),cppSource);
  }
}

{
  const host=new FakeElement("div");
  const root={tag:"div",children:[
    {tag:"h5",style:{width:"800px",minWidth:"800px"},text:"Level five"},
    {tag:"h6",children:[{tag:"strong",text:"Level six"}]},
  ]};
  const payload={version:1,revision:98,finality:"verified-final",assets:[],files:[],root};
  assert(renderer.validateSnapshot(payload));
  assert(renderer.renderNativeSnapshot(host,payload));
  const h5=findTag(host,"h5"),h6=findTag(host,"h6");
  assert.equal(exactText(h5),"Level five");
  assert.equal(exactText(h6),"Level six");
  assert.equal(h5.style.width,undefined);
  assert.equal(h5.style.minWidth,undefined);
  assert.equal(findTag(h6,"strong").textContent,"Level six");
  assert.match(stylesheet,/\.native-rich-root h5,\.native-rich-root h6\{font-size:1em\}/);
  const invalid=structuredClone(payload);
  invalid.root.children[0].children=[{tag:"script",text:"unsupported"}];
  assert.equal(renderer.validateSnapshot(invalid),false);
}

{
  const host=new FakeElement("div");
  const root={tag:"div",children:[{tag:"p",children:[
    {tag:"span",text:"Before "},{tag:"del",text:"old",style:{width:"800px",minWidth:"800px",textDecorationLine:"line-through"}},
    {tag:"span",text:" and "},{tag:"s",children:[{tag:"strong",text:"obsolete"}]},
    {tag:"span",text:" after."},
  ]}]};
  const payload={version:1,revision:99,finality:"verified-final",assets:[],files:[],root};
  assert(renderer.validateSnapshot(payload));
  assert(renderer.renderNativeSnapshot(host,payload));
  let p=findTag(host,"p"),del=findTag(p,"del"),strike=findTag(p,"s");
  assert.equal(exactText(p),"Before old and obsolete after.");
  assert.equal(exactText(del),"old");assert.equal(exactText(strike),"obsolete");
  assert.equal(del.style.width,undefined);assert.equal(del.style.minWidth,undefined);
  assert.equal(findTag(strike,"strong").textContent,"obsolete");
  const invalid=structuredClone(payload);
  invalid.root.children[0].children[1].children=[{tag:"script",text:"unsupported"}];
  assert.equal(renderer.validateSnapshot(invalid),false);
}

// A validated mixed reply can contain explicit HTML line breaks inside code.
// Copy must match the rendered code, not concatenate lines, and must not copy
// surrounding prose/table text. Interrupted projections remain action-free.
{
  const body={tag:"code",children:[
    {tag:"span",text:"def greet():"},{tag:"br"},
    {tag:"span",text:"    return '你好'"},{tag:"br"},{tag:"br"},
    {tag:"span",text:"greet()\n"},
  ]};
  const expected="def greet():\n    return '你好'\n\ngreet()\n";
  const mixed={version:1,revision:100,finality:"verified-final",assets:[],files:[],root:{tag:"div",children:[
    {tag:"p",text:"Before"}, {tag:"pre",children:[body]},
    {tag:"table",children:[{tag:"tbody",children:[{tag:"tr",children:[{tag:"td",text:"Table cell"}]}]}]},
    {tag:"p",text:"After"},
  ]}};
  const host=new FakeElement("host");
  assert(interactiveRenderer.validateSnapshot(mixed));
  assert(interactiveRenderer.renderNativeSnapshot(host,mixed));
  assert.equal(host.querySelectorAll("pre").length,1);
  assert.equal(host.querySelectorAll("br").length,3);
  assert.equal(host.querySelectorAll("table").length,1);
  assert.equal(host.querySelectorAll(".native-code-copy").length,1);
  copied="sentinel";
  await host.querySelector(".native-code-copy").click();
  assert.equal(copied,expected,"copy must preserve every explicit code line break and literal newline");
  const interrupted={...mixed,finality:"live-provisional",interrupted_preview:true};
  const preview=new FakeElement("host");
  assert(interactiveRenderer.renderNativeSnapshot(preview,interrupted,[],null,{interruptedPreview:true}));
  assert.equal(preview.querySelectorAll("br").length,3);
  assert.equal(preview.querySelectorAll("table").length,1);
  assert.equal(preview.querySelectorAll(".native-code-copy").length,0);
  assert.match(preview.textContent,/未确认完整/);
}
