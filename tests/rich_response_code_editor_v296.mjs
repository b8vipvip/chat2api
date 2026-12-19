import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";

const code=readFileSync("chrome_extension/content_rich_response_v69.js","utf8");
class Element {
  constructor(tagName,children=[],codeLines=null) {
    this.tagName=tagName;
    this.childNodes=children;
    this.codeLines=codeLines;
    for(const child of children)if(child instanceof Element)child.parentElement=this;
  }
  matches(selector){
    return selector===".cm-editor,.monaco-editor" && this.codeLines!==null;
  }
  getBoundingClientRect(){return {width:600,height:180};}
  getAttribute(){return null;}
  get children(){return this.childNodes.filter(n=>n instanceof Element);}
  get textContent(){
    return this.childNodes.map(node=>node instanceof Element?
      node.textContent:String(node.nodeValue||"")).join("");
  }
  querySelectorAll(selector){
    if(this.codeLines!==null && selector===".cm-content .cm-line")
      return this.codeLines.map(text=>({textContent:text}));
    return [];
  }
  querySelector(selector){
    if(selector==="code")return this.childNodes.find(x=>x instanceof Element&&x.tagName==="CODE")||null;
    return null;
  }
  cloneNode(deep){
    return new Element(this.tagName,deep?this.childNodes.map(child=>
      child instanceof Element?child.cloneNode(true):{...child}):[],
      this.codeLines===null?null:[...this.codeLines]);
  }
}
const ctx={Element,Node:{TEXT_NODE:3},
  getComputedStyle:()=>({display:"block",visibility:"visible"}),
};
runInNewContext(code,ctx);
const rich=ctx.__CHAT2API_RICH_RESPONSE_V69__;
const editor=new Element("DIV",[],["import math","","def check(value):","    return math.isfinite(value)"]);
const root=new Element("DIV",[editor]);
const md=rich.extractMarkdown(root);
assert.ok(md.startsWith("```\nimport math\n\ndef check(value):"),md);
assert.ok(md.includes("    return math.isfinite(value)"));
assert.ok(md.endsWith("```"),md);
const ticks=new Element("PRE",[new Element("CODE",[{nodeType:3,nodeValue:"hello ``` quoted"}])]);
const raw=rich.extractMarkdown(ticks);
assert.ok(raw.startsWith("````\n") && raw.endsWith("````"),raw);
console.log("CodeMirror exported as fenced block; embedded fences escaped");
const body = ['    x = """first  ', '', '', 'last"""', '    print(x)'].join("\n");
const fence = "```\n" + body + "\n```";
const txt = nodeValue => ({nodeType:3,nodeValue});
const rawPre = () => new Element("PRE",[new Element("CODE",[txt(body)])]);
const paragraph = new Element("P",[new Element("CODE",[txt(body)])]);
const quoted = new Element("BLOCKQUOTE",[new Element("BLOCKQUOTE",[rawPre()])]);
assert.equal(rich.extractMarkdown(rawPre()),fence);
assert.equal(rich.extractMarkdown(new Element("DIV",[],body.split("\n"))),fence);
assert.equal(rich.extractMarkdown(paragraph),fence);
assert.equal(rich.extractMarkdown(quoted),fence.split("\n").map(line=>"> > "+line).join("\n"));
const capture = await rich.captureFinalMarkdown(new Element("DIV",[
  new Element("P",[txt("Before  ")]), rawPre(), new Element("P",[txt("After")]),
]));
assert.equal(capture.text,"Before\n\n"+fence+"\n\nAfter");
const plainLookalike = new Element("DIV",[new Element("P",[txt(fence)])]);
assert.notEqual(rich.extractMarkdown(plainLookalike),fence,"prose is not recognized code");
const duplicate = new Element("DIV",[rawPre(),rawPre()]);
assert.equal(rich.extractMarkdown(duplicate),[fence,fence].join("\n\n")
  .replace(/[ \t]+\n/g,"\n").replace(/\n{3,}/g,"\n\n"),"ambiguous matches keep old behavior");

// Visible source can end with blank lines. The final line break before a
// Markdown close fence is framing; it cannot stand in for source line breaks.
const bodyWithTrailingLines=body+"\n\n";
const fencedWithTrailingLines="```\n"+bodyWithTrailingLines+"\n```";
const trailingPre=()=>new Element("PRE",[new Element("CODE",[txt(bodyWithTrailingLines)])]);
const trailingEditor=()=>new Element("DIV",[],bodyWithTrailingLines.split("\n"));
const trailingStandalone=()=>new Element("P",[new Element("CODE",[txt(bodyWithTrailingLines)])]);
for(const make of [trailingPre,trailingEditor,trailingStandalone]){
  assert.equal(rich.extractMarkdown(make()),fencedWithTrailingLines,make.name);
  const final=await rich.captureFinalMarkdown(new Element("DIV",[make(),new Element("P",[txt("TAIL")])]));
  assert.equal(final.text,fencedWithTrailingLines+"\n\nTAIL",make.name);
}
assert.equal(rich.extractMarkdown(new Element("P",[new Element("CODE",[txt("x\n")])])),
  "`x`","a single-line inline CODE keeps its existing presentation");
