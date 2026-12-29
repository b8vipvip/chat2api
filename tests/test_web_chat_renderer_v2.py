"""W-03: renderer module security contract and XSS regression."""
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
RENDERER = ROOT / "app" / "chat_renderer_v2.js"


def test_renderer_uses_dom_allowlist_and_fails_closed():
    source = RENDERER.read_text(encoding="utf-8")
    assert "document.createElement" in source
    assert "document.createTextNode" in source
    assert "textContent" in source
    assert "noopener noreferrer" in source
    assert "referrerPolicy" in source
    for forbidden in ("innerHTML", "insertAdjacentHTML", "eval(", "new Function", "javascript:"):
        assert forbidden not in source
    assert "Chat2APISafeRenderer" in source
    assert "renderRichBlocks" in source


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the renderer DOM harness")
def test_xss_allowlist_links_math_and_rich_block_fallback():
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
class Element {
  constructor(tag, value="") {
    this.tag = tag;
    this._value = String(value);
    this.children = [];
    this.style = {};
  }
  set textContent(value) { this._value = String(value); this.children = []; }
  get textContent() { return this._value + this.children.map(x => x.textContent).join(""); }
  appendChild(child) { this.children.push(child); return child; }
  append(...children) { children.forEach(x => this.appendChild(x)); }
  setAttribute(name, value) { this[name] = String(value); }
  addEventListener(name, handler) { (this.handlers ||= {})[name] = handler; }
}
const document = {
  baseURI: "https://chat.example/",
  createElement: tag => new Element(tag),
  createTextNode: text => new Element("#text", text)
};
const katexCalls = [];
const window = {katex: {render(tex, target, options) {
  katexCalls.push({tex, options});
  target.appendChild(new Element("span", "rendered:" + tex));
}}};
const copiedTexts = [];
const navigator = {clipboard: {writeText: async value => {copiedTexts.push(value);}}};
vm.runInNewContext(src, {window, document, navigator, URL});
const renderer = window.Chat2APISafeRenderer;
assert(renderer);
const host = new Element("root");
const ticks = String.fromCharCode(96).repeat(3);
const twoDollar = String.fromCharCode(36,36);
renderer.renderMarkdown(host,
  "# Heading\n" +
  "<svg onload=alert(1)>raw</svg>\n" +
  "[unsafe](javascript:alert(1)) [safe](https://example.org/x)\n" +
  "**bold** *italic* $x^2$ and \\(y^2\\)\n" +
  twoDollar + "\n\\frac{1}{2}\n" + twoDollar + "\n" +
  "\\[\\sqrt{4}\\]\n" +
  "| a | b |\n| --- | --- |\n| 1 | 2 |\n" +
  ticks + "js\n<img src=x onerror=alert(1)>\n" + ticks + "\n");
const all = node => [node, ...node.children.flatMap(all)];
const nodes = all(host);
assert(!nodes.some(x => ["script", "iframe", "svg", "img", "object", "style"].includes(x.tag)));

const literalFences = ["intro", ticks + "markdown", "literal code", ticks, "tail", "", ""].join("\n");
for (const [head, label] of [[ticks+"\x60markdown","markdown"], ["Python\n\n"+ticks+"\x60", "Python"]]) {
  const nestedFenceHost = new Element("root");
  renderer.renderMarkdown(nestedFenceHost, head+"\n"+literalFences+"\n"+ticks+"\x60\n\nafter");
  const [card, next] = nestedFenceHost.children;
  assert.equal(nestedFenceHost.children.length,2);
  assert.equal(card.children[0].children[0].textContent,label);
  assert.equal(card.children[1].textContent,literalFences);
  assert.equal(next.textContent,"after");
}
const fencedAttributeHost = new Element("root");
renderer.renderMarkdown(fencedAttributeHost, ticks+"txt\n"+ticks+"not a closer\nbody\n"+ticks+"\x60  \n\nnext");
assert.equal(fencedAttributeHost.children[0].children[1].textContent,ticks+"not a closer\nbody");
assert.equal(fencedAttributeHost.children[1].textContent,"next");
const pythonCodeHost = new Element("root");
renderer.renderMarkdown(pythonCodeHost,"Python\n\n" + ticks + "code\nx = 1\n" + ticks);
const pythonNodes = all(pythonCodeHost);
const pythonBlock = pythonNodes.find(x => x.className === "code-block");
assert(pythonBlock,"a standalone Python label before a generic fence must become a code block label");
assert.equal(pythonCodeHost.children.length,1,"the language label must not remain as a separate paragraph");
assert.equal(pythonBlock.children[0].children[0].textContent,"Python");
assert.deepEqual(pythonBlock.children[0].children[1].children.map(x => x.textContent),["自动换行","复制代码"]);
assert.equal(pythonBlock.children[1].className,"code-pre");
const richPythonHost = new Element("root");
renderer.renderRichBlocks(richPythonHost,[
  {type:"text",text:"Python"},
  {type:"code",text:"print('hello')"},
]);
assert.equal(richPythonHost.children.length,1,"adjacent rich language and code blocks must be coalesced");
assert.equal(all(richPythonHost).find(x => x.className === "code-language").textContent,"Python");
const javascriptCodeHost = new Element("root");
renderer.renderMarkdown(javascriptCodeHost,ticks + "javascript\nconsole.log('ok')\n" + ticks);
assert.equal(all(javascriptCodeHost).find(x => x.className === "code-language").textContent,"JavaScript");
assert(!nodes.some(x => x.tag === "a" && !x.href.startsWith("https://")));
const markdownListHost = new Element("root");
renderer.renderMarkdown(markdownListHost,
  "- [x] completed task\n" +
  "- [ ] pending task\n" +
  "  - nested bullet\n" +
  "    3. deep ordered item\n" +
  "- sibling item\n\n" +
  "~~deleted text~~");
const markdownListNodes = all(markdownListHost);
const taskCheckboxes = markdownListNodes.filter(x => x.tag === "input" && x.className === "task-checkbox");
assert.equal(taskCheckboxes.length,2);
assert.equal(taskCheckboxes[0].checked,true);
assert.equal(taskCheckboxes[1].checked,false);
assert(taskCheckboxes.every(x => x.disabled === true));
assert(markdownListNodes.some(x => x.tag === "ul" && x.children.some(
  item => item.tag === "li" && item.children.some(child => child.tag === "ul")
)));
assert(markdownListNodes.some(x => x.tag === "ol" && x.start === 3));
assert(markdownListNodes.some(x => x.tag === "del" && x.textContent === "deleted text"));

const continuationHost = new Element("root");
renderer.renderMarkdown(continuationHost,
  "- first item\n" +
  "  same paragraph line\n" +
  "\n" +
  "  second paragraph\n" +
  "  - nested item\n" +
  "    nested continuation\n" +
  "- second item\n" +
  "\n" +
  "outside paragraph");
const continuationNodes = all(continuationHost);
const topList = continuationHost.children[0];
const firstItem = topList.children[0];
assert(firstItem.textContent.includes("first item same paragraph line"));
assert(firstItem.children.some(child => child.tag === "p" && child.textContent === "second paragraph"));
assert(firstItem.children.some(child => child.tag === "ul" &&
  child.children[0].textContent.includes("nested item nested continuation")));
assert.equal(topList.children[1].textContent,"second item");
assert(continuationHost.children.some(child => child.tag === "p" && child.textContent === "outside paragraph"));

const quoteHost = new Element("root");
renderer.renderMarkdown(quoteHost,
  "> outer first\n" +
  "> > nested quote\n" +
  "> > > deeply nested quote\n" +
  "> outer after nested quote");
const outerQuote = quoteHost.children[0];
assert.equal(outerQuote.tag,"blockquote");
assert(outerQuote.children.some(child => child.tag === "p" && child.textContent === "outer first"));
const nestedQuote = outerQuote.children.find(child => child.tag === "blockquote");
assert.ok(nestedQuote);
assert(nestedQuote.children.some(child => child.tag === "p" && child.textContent === "nested quote"));
const deepQuote = nestedQuote.children.find(child => child.tag === "blockquote");
assert.ok(deepQuote);
assert(deepQuote.children.some(child => child.tag === "p" && child.textContent === "deeply nested quote"));
assert(outerQuote.children.some(child => child.tag === "p" && child.textContent === "outer after nested quote"));
assert(nodes.some(x => x.tag === "a" && x.href === "https://example.org/x"));
const imageHost = new Element("root");
renderer.renderMarkdown(imageHost,
  "![Open Vietnamese Lunar New Year Desk Calendar Traditional Tet Illustration Set](https://api.numbot.cn/api/media/med_123456/token_12345678)");
const imageNodes = all(imageHost).filter(x => x.tag === "img");
assert.equal(imageNodes.length,1);
assert.equal(imageNodes[0].alt,"","image descriptions must not become visible fallback text");
assert.match(imageNodes[0]["aria-label"],/Open Vietnamese Lunar New Year/);
assert(!imageHost.textContent.includes("Open Vietnamese Lunar New Year"));
const googlePlayHost = new Element("root");
renderer.renderMarkdown(googlePlayHost,
  "数据来自 Google Play 产品页面。 ![图片](https://www.google.com/s2/favicons?domain=https://play.google.com&sz=32)Apps on Google Play+2",
  [
    {url:"https://play.google.com/store/apps/details?id=vn.calendar.one",title:"Lịch Vạn Niên 2026",snippet:"Vietnamese lunar calendar app."},
    {url:"https://play.google.com/store/apps/details?id=vn.calendar.two",title:"Lịch Âm Dương 2026",snippet:"Lunar and solar calendar."},
    {url:"https://play.google.com/store/apps/details?id=vn.calendar.three",title:"Lịch Âm Việt",snippet:"Vietnamese calendar."},
  ]);
const googlePlayNodes = all(googlePlayHost);
const googlePlayGroups = googlePlayNodes.filter(x => x.className === "native-source-chip-with-links");
assert.equal(googlePlayGroups.length,1);
const googlePlayLinks = googlePlayNodes.filter(x => x.tag === "a" && x.className === "native-inline-reference");
assert.equal(googlePlayLinks.length,3);
assert.deepEqual(googlePlayLinks.map(x => x.href),[
  "https://play.google.com/store/apps/details?id=vn.calendar.one",
  "https://play.google.com/store/apps/details?id=vn.calendar.two",
  "https://play.google.com/store/apps/details?id=vn.calendar.three",
]);
assert(googlePlayNodes.some(x => x.className === "native-source-chip-trigger"));
assert(googlePlayNodes.some(x => x.tag === "span" && x.textContent === "Vietnamese lunar calendar app."));
assert(nodes.some(x => x.tag === "table"));
assert(nodes.some(x => x.tag === "span" && x.className === "math-inline"));
assert(nodes.some(x => x.tag === "div" && x.className === "math-block"));
assert(katexCalls.some(x => x.tex === "x^2" && x.options.displayMode === false));
assert(katexCalls.some(x => x.tex === "y^2" && x.options.displayMode === false));
assert(katexCalls.some(x => x.tex === "\\frac{1}{2}" && x.options.displayMode === true));
assert(katexCalls.some(x => x.tex === "\\sqrt{4}" && x.options.displayMode === true));
assert(katexCalls.every(x => x.options.trust === false && x.options.throwOnError === false
  && x.options.maxExpand === 1000 && x.options.maxSize === 20));
assert(!nodes.some(x => x.className === "math-fallback"));
const citeOpen = String.fromCharCode(0xE200) + "cite" + String.fromCharCode(0xE202);
const citeSep = String.fromCharCode(0xE202);
const citeClose = String.fromCharCode(0xE201);
const citationHost = new Element("root");
renderer.renderMarkdown(citationHost,
  "Sources " + citeOpen + "turn0search0" + citeSep + "turn0search1" + citeClose,
  [
    {id:"turn0search0",url:"https://docs.python.org/3/",title:"Python docs",snippet:"Official Python language documentation."},
    {id:"turn0search1",url:"https://example.org/second",title:"Second source",snippet:"A second verified reference."},
    {id:"bad<script>",url:"https://evil.example/source",title:"Invalid ID"},
    {id:"turn0http",url:"http://example.org/insecure",title:"Insecure"},
    {id:"turn0private",url:"https://127.0.0.1/private",title:"Private"},
  ]);
const citationNodes = all(citationHost);
const citationLinks = citationNodes.filter(x => x.tag === "a" && x.className === "inline-citation");
assert.deepEqual(citationLinks.map(x => x.href),[
  "https://docs.python.org/3/","https://example.org/second",
]);
assert.deepEqual(citationLinks.map(x => x.textContent),["[1]","[2]"]);
assert.equal(citationLinks[0].title,"Python docs\nOfficial Python language documentation.");
assert.match(citationLinks[0]["data-preview"],/docs\.python\.org[\s\S]*Official Python language documentation/);
assert.match(citationLinks[0]["aria-label"],/Python docs.*Official Python language documentation/);
assert.equal(citationLinks[0].rel,"noopener noreferrer nofollow");
assert.equal(citationLinks[0].referrerPolicy,"no-referrer");
assert(!citationHost.textContent.includes(citeOpen));
const unresolvedHost = new Element("root");
renderer.renderMarkdown(unresolvedHost,"Missing "+citeOpen+"turn-missing"+citeClose,[]);
assert(all(unresolvedHost).some(x => x.className === "citation-unresolved"));
const richCitationHost = new Element("root");
renderer.renderRichBlocks(richCitationHost, [
  {type:"text",text:"Rich answer "+citeOpen+"turn0search0"+citeClose},
  {type:"citation",citation_id:"turn0search1",title:"Second source",url:"https://example.org/second"},
], [
  {id:"turn0search0",url:"https://docs.python.org/3/",title:"Python docs",snippet:"Official Python language documentation."},
  {id:"turn0search1",url:"https://example.org/second",title:"Second source",snippet:"A second verified reference."},
]);
const richCitationLinks = all(richCitationHost).filter(
  x => x.tag === "a" && x.className === "inline-citation",
);
assert.deepEqual(richCitationLinks.map(x => x.href), [
  "https://docs.python.org/3/","https://example.org/second",
]);
assert.deepEqual(richCitationLinks.map(x => x.textContent), ["[1]","[2]"]);
assert(!richCitationHost.textContent.includes("引用链接（未验证）"));
const unclosedMath = new Element("root");
renderer.renderMarkdown(unclosedMath,twoDollar + "\nnot closed");
assert(unclosedMath.textContent.includes(twoDollar));
assert(unclosedMath.textContent.includes("not closed"));
const oversizedMath = new Element("root");
renderer.renderRichBlocks(oversizedMath,[{type:"math",tex:"x".repeat(4097)}]);
assert(all(oversizedMath).some(x => x.tag === "pre" && x.className === "math-fallback"));
assert(oversizedMath.textContent.includes("[公式过长，未完整渲染]"));
assert(host.textContent.includes("<svg onload=alert(1)>raw</svg>"));
assert(host.textContent.includes("<img src=x onerror=alert(1)>"));
const rich = new Element("root");
renderer.renderRichBlocks(rich, [
  {type:"tool", status:"<script>"},
  {type:"citation", title:"not safe", url:"javascript:alert(1)"},
  {type:"citation", title:"credential", url:"https://user:pass@evil.example/"},
  {type:"citation", title:"protocol relative", url:"//evil.example/"},
  {type:"citation", title:"data URL", url:"data:text/html,<script>alert(1)</script>"},
  {type:"citation", title:"safe HTTP", url:"http://example.org/source"},
  {type:"image", file_id:"file_87654321", alt:"chart", url:"https://evil.example/image.png"},
  {type:"image", file_id:"../../etc/passwd"},
  {type:"file", file_id:"file_12345678", filename:"report.pdf"},
  {type:"file", file_id:"../../etc/passwd", filename:"bad.html"},
  {type:"unknown"},
  {type:"math", tex:"\\frac{1}{2}"},
]);
const rnodes = all(rich);
assert(!rnodes.some(x => ["script", "iframe"].includes(x.tag)));
assert(rnodes.some(x => x.tag === "img" && x.src === "/api/user/files/file_87654321/content"));
assert(!rnodes.some(x => x.tag === "img" && x.src === "https://evil.example/image.png"));
assert(!rnodes.some(x => x.tag === "img" && x.src.includes("../")));
assert(rnodes.some(x => x.tag === "a" && x.href === "/api/user/chat/files/file_12345678/download"));
assert(rnodes.some(x => x.tag === "a" && x.href === "http://example.org/source"));
assert(!rnodes.some(x => x.tag === "a" && (
  x.href.startsWith("javascript:") || x.href.startsWith("data:") ||
  x.href.includes("evil.example") || x.href.includes("user:pass") || x.href.includes("../")
)));
assert(rich.textContent.includes("report.pdf"));
assert(rich.textContent.includes("unknown"));
assert(rich.textContent.includes("文件附件：缺少有效文件引用"));
assert(rich.textContent.includes("图片附件：缺少有效文件引用"));
assert(rich.textContent.includes("此内容暂不支持安全预览"));
assert(katexCalls.some(x => x.tex === "\\frac{1}{2}" && x.options.displayMode === true));
const fallbackWindow = {};
vm.runInNewContext(src, {window:fallbackWindow, document, navigator, URL});
const fallback = new Element("root");
fallbackWindow.Chat2APISafeRenderer.renderRichBlocks(fallback,[{type:"math",tex:"x+y"}]);
assert(all(fallback).some(x => x.tag === "pre" && x.className === "math-fallback"));
const empty = new Element("root");
renderer.renderMarkdown(empty, "");
renderer.renderRichBlocks(empty, null);
console.log("renderer-harness-passed");
const alignedTable = new Element("root");
renderer.renderMarkdown(alignedTable,
  "| Name | Branch \\| note | Total |\n| :--- | :---: | ---: |\n| A \\| B | `left\\|right` | 42 |");
const table = alignedTable.children[0];
assert.equal(table.tag, "table");
const header = table.children[0].children[0].children;
const row = table.children[1].children[0].children;
assert.deepEqual(header.map(cell => cell.textContent), ["Name", "Branch | note", "Total"]);
assert.deepEqual(row.map(cell => cell.textContent), ["A | B", "left|right", "42"]);
assert.deepEqual(header.map(cell => cell.style.textAlign), ["left", "center", "right"]);
assert.deepEqual(row.map(cell => cell.style.textAlign), ["left", "center", "right"]);
assert(header.every(cell => cell.scope === "col"));

const noOuterPipes = new Element("root");
renderer.renderMarkdown(noOuterPipes, "Name | Note\n--- | ---\nA | tail\\|");
const trailingCell = noOuterPipes.children[0].children[1].children[0].children[1];
assert.equal(trailingCell.textContent, "tail|");
assert.equal(trailingCell.style.textAlign, undefined);


const headingHost = new Element("root");
renderer.renderMarkdown(headingHost, "intro\n##### Fifth heading\nbody\n###### Sixth heading\n####### literal");
assert.deepEqual(headingHost.children.map(x => [x.tag, x.textContent]), [
  ["p", "intro"], ["h5", "Fifth heading"], ["p", "body"], ["h6", "Sixth heading"], ["p", "####### literal"],
]);
const blockBoundary = new Element("root");
renderer.renderMarkdown(blockBoundary, "| Name | Value |\n| --- | --- |\n| A | 1 |\n##### Heading | with pipe\nbody");
assert.deepEqual(blockBoundary.children.map(x=>x.tag), ["table","h5","p"]);
assert.equal(blockBoundary.children[0].children[1].children.length,1);
assert.equal(blockBoundary.children[1].textContent,"Heading | with pipe");


const codeLimit = 120000;
for (const [parts, expectedLength] of [
  [[{type:"code", language:"python", text:"x".repeat(codeLimit)+"tail"}], codeLimit],
  [[{type:"text",text:"Python"},{type:"code",text:"x".repeat(codeLimit-1)+"😀tail"}],codeLimit-1],
]) {
  const clipped = new Element("root");
  renderer.renderRichBlocks(clipped,parts);
  assert.equal(clipped.children.length,1);
  const card = clipped.children[0];
  assert.equal(card.children[1].textContent.length,expectedLength);
  assert.equal(card.children[0].children[1].children[1].textContent,"复制已显示代码");
  assert.equal(card.children[2].className,"render-truncated");
  assert(card.children[2].textContent.includes("仅显示和复制部分"));
  assert(!card.children[1].textContent.includes("仅显示"));
  assert(!/[\uD800-\uDBFF]$/.test(card.children[1].textContent));
  card.children[0].children[1].children[1].handlers.click();
  assert.equal(copiedTexts.at(-1),card.children[1].textContent);
}
const exactCode = new Element("root");
renderer.renderRichBlocks(exactCode,[{type:"code",language:"python",text:"x".repeat(codeLimit)}]);
assert.equal(exactCode.children[0].children.length,2);
assert.equal(exactCode.children[0].children[1].textContent.length,codeLimit);
assert.equal(exactCode.children[0].children[0].children[1].children[1].textContent,"复制代码");


const markdownClipped = new Element("root");
renderer.renderMarkdown(markdownClipped,ticks+"python\n"+"x".repeat(codeLimit-10-1)+"😀tail\n"+ticks);
const mdCode = markdownClipped.children[0];
assert.equal(mdCode.children[0].children[1].children[1].textContent,"复制已显示代码");
assert(mdCode.children.some(x=>x.className==="render-truncated"));
assert(!/[\uD800-\uDBFF]$/.test(mdCode.children[1].textContent));
mdCode.children[0].children[1].children[1].handlers.click();
assert.equal(copiedTexts.at(-1),mdCode.children[1].textContent);
const markdownClosed = new Element("root");
renderer.renderMarkdown(markdownClosed,ticks+"python\nx\n"+ticks+"\n\n"+"z".repeat(codeLimit));
assert.equal(markdownClosed.children[0].children[0].children[1].children[1].textContent,"复制代码");
assert.equal(markdownClosed.children[0].children.length,2);
const promotedPrefix = "Python\n\n"+ticks+"\n";
const promotedCut = new Element("root");
renderer.renderMarkdown(promotedCut,promotedPrefix+"y".repeat(codeLimit-promotedPrefix.length-1)+"😀tail\n"+ticks);
assert.equal(promotedCut.children[0].children[0].children[1].children[1].textContent,"复制已显示代码");
assert(!/[\uD800-\uDBFF]$/.test(promotedCut.children[0].children[1].textContent));
const partialFence = new Element("root");
const fencePrefix = ticks+"python\n";
renderer.renderMarkdown(partialFence,fencePrefix+"x".repeat(codeLimit-fencePrefix.length-1-ticks.length)+"\n"+ticks+"tail\n"+ticks);
assert.equal(partialFence.children[0].children[0].children[1].children[1].textContent,"复制已显示代码");
assert(partialFence.children[0].children[1].textContent.endsWith(ticks));
const trailingFormula = new Element("root");
renderer.renderMarkdown(trailingFormula,twoDollar+"x^2"+twoDollar+" must not disappear\nnext line");
assert(trailingFormula.textContent.includes("must not disappear"));
assert(trailingFormula.textContent.includes("next line"));


const tablePrefix = "| Name | Value |\n| --- | --- |\n| A | 1 |\n";
for (const [suffix, tag, expected] of [
  ["> quote | remaining\n> second line", "blockquote", "quote | remainingsecond line"],
  ["- choice | remaining\n- second item", "ul", "choice | remainingsecond item"],
  ["1. choice | remaining\n2. second item", "ol", "choice | remainingsecond item"],
  [twoDollar+"a|b"+twoDollar, "div", "rendered:a|b"],
  ["\\[a|b\\]", "div", "rendered:a|b"],
  [ticks+"text|label\ncode | line\n"+ticks, "div", "code | line"]
]) {
  const mixed = new Element("root");
  renderer.renderMarkdown(mixed,tablePrefix+suffix);
  assert.deepEqual(mixed.children.map(x=>x.tag),["table",tag]);
  assert.equal(mixed.children[0].children[1].children.length,1);
  assert(mixed.children[1].textContent.includes(expected));
}
const tableControl = new Element("root");
renderer.renderMarkdown(tableControl,tablePrefix+"| - literal | > literal |\nB | C");
assert.deepEqual(tableControl.children.map(x=>x.tag),["table"]);
assert.equal(tableControl.children[0].children[1].children.length,3);


const nestedInline = new Element("root");
renderer.renderMarkdown(nestedInline,
  "**Use "+ticks.slice(0,1)+"foo"+ticks.slice(0,1)+"**\n"+
  "*Read [guide](https://example.org/guide)*\n"+
  "~~**old text**~~\n"+
  "**$x^2$ and text**");
const ni = all(nestedInline);
assert(ni.some(x=>x.tag==="strong" && x.children.some(y=>y.tag==="code" && y.textContent==="foo")));
assert(ni.some(x=>x.tag==="em" && x.children.some(y=>y.tag==="a" && y.href==="https://example.org/guide")));
assert(ni.some(x=>x.tag==="del" && x.children.some(y=>y.tag==="strong" && y.textContent==="old text")));
assert(ni.some(x=>x.tag==="strong" && x.children.some(y=>y.className==="math-inline")));
const nestedUnsafe = new Element("root");
renderer.renderMarkdown(nestedUnsafe,"**[unsafe](javascript:alert(1)) <svg>literal</svg>**");
assert(!all(nestedUnsafe).some(x=>x.tag==="a" || x.tag==="svg"));
assert(nestedUnsafe.textContent.includes("<svg>literal</svg>"));
const literalCode = new Element("root");
renderer.renderMarkdown(literalCode,ticks.slice(0,1)+"**literal**"+ticks.slice(0,1));
assert.equal(all(literalCode).find(x=>x.tag==="code").textContent,"**literal**");
assert(!all(literalCode).some(x=>x.tag==="strong"));


for (const [source, link, literal] of [
  ["See https://example.org/docs.", "https://example.org/docs", "See https://example.org/docs."],
  ["参考 https://example.org/docs。", "https://example.org/docs", "参考 https://example.org/docs。"],
  ["(https://example.org/docs_(v2)).", "https://example.org/docs_(v2)", "(https://example.org/docs_(v2))."],
  ["https://example.org/search?q=one,two", "https://example.org/search?q=one,two", "https://example.org/search?q=one,two"],
  ["https://example.org/docs_(v2)", "https://example.org/docs_(v2)", "https://example.org/docs_(v2)"],
  ["[explicit](https://example.org/docs.)", "https://example.org/docs.", "explicit"]
]) {
  const h = new Element("root");
  renderer.renderMarkdown(h,source);
  const links = all(h).filter(x=>x.tag==="a");
  assert.equal(links.length,1);
  assert.equal(links[0].href,link);
  assert.equal(h.textContent,literal);
}


const strictRef = [
  {id:"first",url:"https://example.org/first",title:"First source"},
  {id:"second",url:"https://example.org/second",title:"Second source"},
];
for (const part of [
  {type:"citation",citation_id:"first",url:"https://example.org/second"},
  {type:"citation",citation_id:"second",url:"https://example.org/first"},
  {type:"citation",citation_id:"unknown",url:"https://example.org/first"},
  {type:"citation",citation_id:"first",url:"https://example.org/not-verified"},
  {type:"citation",citation_id:"first",url:"not a verified URL"},
]) {
  const h = new Element("root");
  renderer.renderRichBlocks(h,[part],strictRef);
  assert(!all(h).some(x=>x.className==="inline-citation"));
  assert(h.textContent.includes("引用链接（未验证）"));
}
for (const part of [
  {type:"citation",citation_id:"first"},
  {type:"citation",url:"https://example.org/first"},
  {type:"citation",citation_id:"first",url:"https://example.org/first"},
]) {
  const h = new Element("root");
  renderer.renderRichBlocks(h,[part],strictRef);
  const links = all(h).filter(x=>x.className==="inline-citation");
  assert.equal(links.length,1);
  assert.equal(links[0].href,"https://example.org/first");
  assert(!h.textContent.includes("引用链接（未验证）"));
}


const partialRefs = [
  {id:"one",url:"https://example.org/one",title:"One"},
  {id:"two",url:"https://example.org/two",title:"Two"},
];
for (const [ids, expected, unavailable] of [
  [["one","missing","two"],["[1]","[2]"],"[部分引用来源不可用]"],
  [["one","invalid id"],["[1]"],"[部分引用来源不可用]"],
  [["one","one","two"],["[1]","[2]"],""],
  [["one","two"],["[1]","[2]"],""],
  [["missing"],[],"[引用来源不可用]"],
]) {
  const h = new Element("root");
  renderer.renderMarkdown(h,citeOpen+ids.join(citeSep)+citeClose,partialRefs);
  assert.deepEqual(all(h).filter(x=>x.className==="inline-citation").map(x=>x.textContent),expected);
  const notices = all(h).filter(x=>x.className==="citation-unresolved");
  assert.deepEqual(notices.map(x=>x.textContent),unavailable?[unavailable]:[]);
}

const invalidTable = new Element("root");
renderer.renderMarkdown(invalidTable, "Title | Label\n--- | words\n1 | 2");
assert(!invalidTable.children.some(child => child.tag === "table"));

"""
    result = subprocess.run(
        ["node", "-e", harness, str(RENDERER)],
        check=False, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "renderer-harness-passed" in result.stdout

@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the renderer DOM harness")
def test_balanced_inline_code_delimiters_and_c_language_label():
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
class Element {
  constructor(tag, value="") {
    this.tag = tag;
    this._value = String(value);
    this.children = [];
    this.style = {};
  }
  set textContent(value) { this._value = String(value); this.children = []; }
  get textContent() { return this._value + this.children.map(x => x.textContent).join(""); }
  appendChild(child) { this.children.push(child); return child; }
  append(...children) { children.forEach(x => this.appendChild(x)); }
  setAttribute(name, value) { this[name] = String(value); }
  addEventListener(name, handler) { (this.handlers ||= {})[name] = handler; }
}
const document = {
  baseURI: "https://chat.example/",
  createElement: tag => new Element(tag),
  createTextNode: text => new Element("#text", text)
};
const katexCalls = [];
const window = {katex: {render(tex, target, options) {
  katexCalls.push({tex, options});
  target.appendChild(new Element("span", "rendered:" + tex));
}}};
const copiedTexts = [];
const navigator = {clipboard: {writeText: async value => {copiedTexts.push(value);}}};
vm.runInNewContext(src, {window, document, navigator, URL});
const renderer = window.Chat2APISafeRenderer;
assert(renderer);

const all = n=>[n,...n.children.flatMap(all)];
const tick=String.fromCharCode(96),pair=tick.repeat(2),fence=tick.repeat(3);
const which=process.argv[2]||"all";
if(which==="all"||which==="multi"){
 const host=new Element("root");renderer.renderMarkdown(host,"Use "+pair+" "+tick+"name"+tick+" "+pair+" now.");
 assert.deepEqual(all(host).filter(x=>x.tag==="code").map(x=>x.textContent),[tick+"name"+tick]);
 assert.equal(host.textContent,"Use "+tick+"name"+tick+" now.");
}
if(which==="all"||which==="nested"){
 const host=new Element("root");renderer.renderMarkdown(host,"**"+pair+"literal "+tick+" delimiter"+pair+"**");
 const strong=all(host).find(x=>x.tag==="strong");
 assert(strong);assert.equal(strong.children.find(x=>x.tag==="code").textContent,"literal "+tick+" delimiter");
}
if(which==="all"||which==="literal"){
 const host=new Element("root");renderer.renderMarkdown(host,pair+" https://example.org/ "+tick+" <svg>literal</svg> "+pair);
 assert.equal(all(host).find(x=>x.tag==="code").textContent,"https://example.org/ "+tick+" <svg>literal</svg>");
 assert(!all(host).some(x=>x.tag==="a"||x.tag==="svg"));
}
if(which==="all"||which==="c-label"){
 const host=new Element("root");renderer.renderMarkdown(host,fence+"c\nint main(void) { return 0; }\n"+fence);
 assert.equal(all(host).find(x=>x.className==="code-language").textContent,"C");
 const rich=new Element("root");renderer.renderRichBlocks(rich,[{type:"text",text:"C"},{type:"code",text:"int x;"}]);
 assert.equal(rich.children.length,1);
 assert.equal(all(rich).find(x=>x.className==="code-language").textContent,"C");
 const cpp=new Element("root");renderer.renderMarkdown(cpp,fence+"c++\nint x;\n"+fence);
 assert.equal(all(cpp).find(x=>x.className==="code-language").textContent,"C++");
}
if(which==="all"){
 const ordinary=new Element("root");renderer.renderMarkdown(ordinary,"plain "+tick+"**literal**"+tick);
 assert.equal(all(ordinary).find(x=>x.tag==="code").textContent,"**literal**");
 assert(!all(ordinary).some(x=>x.tag==="strong"));
 const padding=new Element("root");renderer.renderMarkdown(padding,tick+"  "+tick);
 assert.equal(all(padding).find(x=>x.tag==="code").textContent,"  ");
 const mismatch=new Element("root");renderer.renderMarkdown(mismatch,"start "+pair+"missing "+tick+"x"+tick);
 assert.equal(all(mismatch).find(x=>x.tag==="code").textContent,"x");
 assert(mismatch.textContent.includes(pair+"missing "));
}
"""
    result = subprocess.run(["node","-e",harness,str(RENDERER)], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the renderer DOM harness")
def test_tilde_code_fences_preserve_literal_mixed_markers_and_truncation():
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
class Element {
  constructor(tag, value="") {
    this.tag = tag;
    this._value = String(value);
    this.children = [];
    this.style = {};
  }
  set textContent(value) { this._value = String(value); this.children = []; }
  get textContent() { return this._value + this.children.map(x => x.textContent).join(""); }
  appendChild(child) { this.children.push(child); return child; }
  append(...children) { children.forEach(x => this.appendChild(x)); }
  setAttribute(name, value) { this[name] = String(value); }
  addEventListener(name, handler) { (this.handlers ||= {})[name] = handler; }
}
const document = {
  baseURI: "https://chat.example/",
  createElement: tag => new Element(tag),
  createTextNode: text => new Element("#text", text)
};
const katexCalls = [];
const window = {katex: {render(tex, target, options) {
  katexCalls.push({tex, options});
  target.appendChild(new Element("span", "rendered:" + tex));
}}};
const copiedTexts = [];
const navigator = {clipboard: {writeText: async value => {copiedTexts.push(value);}}};
vm.runInNewContext(src, {window, document, navigator, URL});
const renderer = window.Chat2APISafeRenderer;
assert(renderer);

const all=n=>[n,...n.children.flatMap(all)];
const tick=String.fromCharCode(96).repeat(3),tilde="~~~";
const which=process.argv[2]||"all";
if(which==="all"||which==="literal"){
 const host=new Element("root");
 renderer.renderMarkdown(host,tilde+"js\nhttps://example.org/ <svg>literal</svg>\n"+tilde+"\n\nnext");
 const block=host.children[0];
 assert.equal(block.className,"code-block");
 assert.equal(block.children[0].children[0].textContent,"JavaScript");
 assert.equal(block.children[1].textContent,"https://example.org/ <svg>literal</svg>");
 assert.equal(host.children[1].textContent,"next");
 assert(!all(host).some(x=>x.tag==="a"||x.tag==="svg"));
}
if(which==="all"||which==="matching"){
 const host=new Element("root");
 renderer.renderMarkdown(host,"Python\n\n"+tilde+"~\n"+tick+"\n"+tilde+"\nvalue\n"+tilde+"~~\n\nnext");
 assert.equal(host.children.length,2);
 const block=host.children[0];
 assert.equal(block.children[0].children[0].textContent,"Python");
 assert.equal(block.children[1].textContent,tick+"\n"+tilde+"\nvalue");
 assert.equal(host.children[1].textContent,"next");
}
if(which==="all"||which==="backtick-mixed"){
 const host=new Element("root");
 renderer.renderMarkdown(host,tick+"text\n"+tilde+"\nvalue\n"+tick+"\n\nnext");
 assert.equal(host.children[0].children[1].textContent,tilde+"\nvalue");
 assert.equal(host.children[1].textContent,"next");
}
if(which==="all"||which==="truncated"){
 const host=new Element("root");
 renderer.renderMarkdown(host,tilde+"text\n"+"x".repeat(120000)+"\n"+tilde);
 assert(all(host).some(x=>x.className==="code-copy"&&x.textContent==="复制已显示代码"));
 assert(all(host).some(x=>x.className==="render-truncated"));
}
"""
    result = subprocess.run(["node","-e",harness,str(RENDERER)], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the renderer DOM harness")
def test_combined_and_underscore_emphasis_preserves_literal_text():
    harness = r"""

const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
class Element {
  constructor(tag, value="") {
    this.tag = tag;
    this._value = String(value);
    this.children = [];
    this.style = {};
  }
  set textContent(value) { this._value = String(value); this.children = []; }
  get textContent() { return this._value + this.children.map(x => x.textContent).join(""); }
  appendChild(child) { this.children.push(child); return child; }
  append(...children) { children.forEach(x => this.appendChild(x)); }
  setAttribute(name, value) { this[name] = String(value); }
  addEventListener(name, handler) { (this.handlers ||= {})[name] = handler; }
}
const document = {
  baseURI: "https://chat.example/",
  createElement: tag => new Element(tag),
  createTextNode: text => new Element("#text", text)
};
const katexCalls = [];
const window = {katex: {render(tex, target, options) {
  katexCalls.push({tex, options});
  target.appendChild(new Element("span", "rendered:" + tex));
}}};
const copiedTexts = [];
const navigator = {clipboard: {writeText: async value => {copiedTexts.push(value);}}};
vm.runInNewContext(src, {window, document, navigator, URL});
const renderer = window.Chat2APISafeRenderer;
assert(renderer);

const all = node => [node, ...node.children.flatMap(all)];
const input=process.argv[2] || "all";
function run(text){const h=new Element("root");renderer.renderMarkdown(h,text);return h;}
function combined(text,value){const h=run(text);const strong=all(h).find(x=>x.tag==="strong");assert(strong);assert.equal(strong.children[0].tag,"em");assert.equal(strong.textContent,value);}
if(input==="all"||input==="stars"){combined("***combined***","combined");combined("outside***combined***tail","combined");}
if(input==="all"||input==="underscore"){const h=run("__strong__ and _emphasis_");assert.equal(all(h).find(x=>x.tag==="strong").textContent,"strong");assert.equal(all(h).find(x=>x.tag==="em").textContent,"emphasis");combined("___combined___","combined");}
if(input==="all"||input==="literal"){for(const text of ["snake_case a__b__c","中文_内部_文本","\\_escaped_","_ leading_","_trailing _"]){const h=run(text);assert.equal(h.textContent,text);assert(!all(h).some(n=>n.tag==="em"||n.tag==="strong"))}const h=run(String.fromCharCode(96)+"__literal__"+String.fromCharCode(96));assert.equal(all(h).find(n=>n.tag==="code").textContent,"__literal__");}
if(input==="all"||input==="html"){const h=run("***<svg>literal</svg>***");assert(!all(h).some(n=>n.tag==="svg"));assert.equal(all(h).find(n=>n.tag==="em").textContent,"<svg>literal</svg>");}

"""
    result = subprocess.run(["node", "-e", harness, str(RENDERER)], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the renderer DOM harness")
def test_quoted_blocks_preserve_native_structure_and_truncation():
    harness = r"""

const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
class Element {
  constructor(tag, value="") {
    this.tag = tag;
    this._value = String(value);
    this.children = [];
    this.style = {};
  }
  set textContent(value) { this._value = String(value); this.children = []; }
  get textContent() { return this._value + this.children.map(x => x.textContent).join(""); }
  appendChild(child) { this.children.push(child); return child; }
  append(...children) { children.forEach(x => this.appendChild(x)); }
  setAttribute(name, value) { this[name] = String(value); }
  addEventListener(name, handler) { (this.handlers ||= {})[name] = handler; }
}
const document = {
  baseURI: "https://chat.example/",
  createElement: tag => new Element(tag),
  createTextNode: text => new Element("#text", text)
};
const katexCalls = [];
const window = {katex: {render(tex, target, options) {
  katexCalls.push({tex, options});
  target.appendChild(new Element("span", "rendered:" + tex));
}}};
const copiedTexts = [];
const navigator = {clipboard: {writeText: async value => {copiedTexts.push(value);}}};
vm.runInNewContext(src, {window, document, navigator, URL});
const renderer = window.Chat2APISafeRenderer;
assert(renderer);

const all=n=>[n,...n.children.flatMap(all)];
const tick=String.fromCharCode(96).repeat(3),which=process.argv[2]||"all";
function run(value){const h=new Element("root");renderer.renderMarkdown(h,value);return h;}
if(which==="all"||which==="code"){
 const h=run("> "+tick+"text\n> > literal\n> https://example.org/ <svg>safe</svg>\n> "+tick+"\n\noutside");
 const q=h.children[0];assert.equal(q.tag,"blockquote");
 const block=all(q).find(x=>x.className==="code-block");assert(block);
 assert.equal(block.children[1].textContent,"> literal\nhttps://example.org/ <svg>safe</svg>");
 assert(!all(q).some(x=>["a","svg"].includes(x.tag)));
 assert.equal(h.children[1].textContent,"outside");
}
if(which==="all"||which==="blocks"){
 const h=run("> # Heading\n>\n> first\n>\n> second\n>\n> | A | B |\n> | --- | --- |\n> | 1 | 2 |\n\nafter");
 const q=h.children[0];assert.equal(q.tag,"blockquote");
 assert.equal(q.children[0].tag,"h1");
 assert.deepEqual(q.children.filter(x=>x.tag==="p").map(x=>x.textContent),["first","second"]);
 assert.equal(all(q).filter(x=>x.tag==="td").map(x=>x.textContent).join(","),"1,2");
 assert.equal(h.children[1].textContent,"after");
}
if(which==="all"||which==="depth"){
 const h=run(">".repeat(12)+" literal");
 assert.equal(all(h).filter(x=>x.tag==="blockquote").length,8);
 assert.equal(h.textContent,">>>> literal");
}
if(which==="all"||which==="cut"){
 const open="> "+tick+"text\n> ",close="\n> "+tick;
 const h=run(open+"x".repeat(120000-open.length-close.length)+close+"not closing");
 assert(all(h).some(x=>x.className==="code-copy"&&x.textContent==="复制已显示代码"));
 assert.equal(h.children.filter(x=>x.className==="render-truncated").length,1);
 const closed=run("> "+tick+"txt\n> value\n> "+tick+"\n\n"+"x".repeat(120000));
 assert(all(closed).some(x=>x.className==="code-copy"&&x.textContent==="复制代码"));
}

"""
    result = subprocess.run(["node", "-e", harness, str(RENDERER)], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the renderer DOM harness")
def test_list_fenced_code_preserves_indent_and_outer_boundaries():
    harness = r"""

const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
class Element {
  constructor(tag, value="") {
    this.tag = tag;
    this._value = String(value);
    this.children = [];
    this.style = {};
  }
  set textContent(value) { this._value = String(value); this.children = []; }
  get textContent() { return this._value + this.children.map(x => x.textContent).join(""); }
  appendChild(child) { this.children.push(child); return child; }
  append(...children) { children.forEach(x => this.appendChild(x)); }
  setAttribute(name, value) { this[name] = String(value); }
  addEventListener(name, handler) { (this.handlers ||= {})[name] = handler; }
}
const document = {
  baseURI: "https://chat.example/",
  createElement: tag => new Element(tag),
  createTextNode: text => new Element("#text", text)
};
const katexCalls = [];
const window = {katex: {render(tex, target, options) {
  katexCalls.push({tex, options});
  target.appendChild(new Element("span", "rendered:" + tex));
}}};
const copiedTexts = [];
const navigator = {clipboard: {writeText: async value => {copiedTexts.push(value);}}};
vm.runInNewContext(src, {window, document, navigator, URL});
const renderer = window.Chat2APISafeRenderer;
assert(renderer);

const all=n=>[n,...n.children.flatMap(all)];
const tick=String.fromCharCode(96).repeat(3),tilde="~~~",which=process.argv[2]||"all";
function run(value){const h=new Element("root");renderer.renderMarkdown(h,value);return h;}
if(which==="all"||which==="literal"){
 const h=run("- item\n  "+tick+"js\n  - literal\n    indent\n  https://example.org/ <svg>safe</svg>\n  "+tick+"\n- next\n\noutside");
 const list=h.children[0];assert.equal(list.tag,"ul");assert.equal(list.children.length,2);
 const block=all(list.children[0]).find(x=>x.className==="code-block");assert(block);
 assert.equal(block.children[1].textContent,"- literal\n  indent\nhttps://example.org/ <svg>safe</svg>");
 assert(!all(block).some(x=>["a","svg"].includes(x.tag)));
 assert.equal(list.children[1].textContent,"next");
 assert.equal(h.children[1].textContent,"outside");
}
if(which==="all"||which==="ordered"){
 const h=run("12. first\n    "+tilde+"text\n    "+tick+"\n    abc\n\n    "+tilde+"~\n13. second");
 const list=h.children[0],block=all(list.children[0]).find(x=>x.className==="code-block");assert(block);
 assert.equal(list.tag,"ol");assert.equal(list.start,12);assert.equal(list.children.length,2);
 assert.equal(block.children[1].textContent,tick+"\nabc\n");
 assert.equal(list.children[1].textContent,"second");
}
if(which==="all"||which==="boundary"){
 const h=run("- first\n  "+tick+"txt\n  code\n- second");
 const list=h.children[0],block=all(list.children[0]).find(x=>x.className==="code-block");assert(block);
 assert.equal(block.children[1].textContent,"code");assert.equal(list.children[1].textContent,"second");
 const h2=run("- first\n "+tick+"\n plain continuation\n- next");
 assert(!all(h2).some(x=>x.className==="code-block"));assert.equal(h2.children[0].children.length,2);
}
if(which==="all"||which==="list-zero"){
 const h=run("0. first\n1. second\n\noutside");
 assert.equal(h.children[0].tag,"ol");assert.equal(h.children[0].start,0);
 assert.equal(h.children[0].children.length,2);assert.equal(h.children[1].textContent,"outside");
}
if(which==="all"||which==="list-paren"){
 const h=run("3) first\n4) second\n\noutside");
 assert.equal(h.children[0].tag,"ol");assert.equal(h.children[0].start,3);
 assert.equal(h.children[0].children.length,2);assert.equal(h.children[1].textContent,"outside");
 const h2=run("2) "+tick+"text\n   literal\n   "+tick+"\n3) sibling");
 assert.equal(all(h2).find(n=>n.className==="code-block").children[1].textContent,"literal");
 assert.equal(h2.children[0].children[1].textContent,"sibling");
}
if(which==="all"||which==="list-loose"){
 const h=run("4. first\n\n1. second\n\n   separate paragraph\n\n1. third\n\noutside");
 assert.equal(h.children.length,2);assert.equal(h.children[0].tag,"ol");assert.equal(h.children[0].start,4);
 assert.equal(h.children[0].children.length,3);
 assert.equal(h.children[0].children[1].children.find(n=>n.tag==="p").textContent,"separate paragraph");
 assert.equal(h.children[1].textContent,"outside");
 const h2=run("- first\n\n- second\n\noutside");
 assert.equal(h2.children[0].children.length,2);assert.equal(h2.children[1].textContent,"outside");
}
if(which==="all"||which==="list-marker-boundary"){
 const h=run("1. first\n2) separate\n\n- bullet\n+ another");
 assert.deepEqual(h.children.map(n=>n.tag),["ol","ol","ul","ul"]);
 assert.deepEqual(h.children.map(n=>n.children.length),[1,1,1,1]);
}
if(which==="all"||which==="marker-fence"){
 const h=run("- "+tick+"js\n  let x = 1;\n    let y = 2;\n  - literal bullet\n  "+tick+"\n- next\n\noutside");
 const list=h.children[0],block=all(list.children[0]).find(x=>x.className==="code-block");
 assert(block,"the marker-line opener must produce a code card");
 assert.equal(block.children[0].children[0].textContent,"JavaScript");
 assert.equal(block.children[1].textContent,"let x = 1;\n  let y = 2;\n- literal bullet");
 assert.equal(list.children.length,2);assert.equal(list.children[1].textContent,"next");
 assert.equal(h.children[1].textContent,"outside");
}
if(which==="all"||which==="marker-fence-nested"){
 const h=run("- parent\n  12. "+tilde+"text\n      "+tick+"\n      text\n      "+tilde+"~\n  13. next\n- outer");
 const list=h.children[0],nested=all(list.children[0]).find(x=>x.tag==="ol");
 assert(nested);assert.equal(nested.start,12);
 const block=all(nested.children[0]).find(x=>x.className==="code-block");assert(block);
 assert.equal(block.children[1].textContent,tick+"\ntext");
 assert.equal(nested.children[1].textContent,"next");assert.equal(list.children[1].textContent,"outer");
}
if(which==="all"||which==="marker-fence-boundary"){
 const h=run("- "+tick+"txt\n  content\n- next");
 const list=h.children[0],block=all(list.children[0]).find(x=>x.className==="code-block");assert(block);
 assert.equal(block.children[1].textContent,"content");assert.equal(list.children[1].textContent,"next");
 const normal=run("- prefix "+tick+"txt\n- next");
 assert(!all(normal).some(x=>x.className==="code-block"));
 const partial=run("- "+tick+"txt\n  "+"x".repeat(120000));
 assert(all(partial).some(x=>x.className==="code-copy"&&x.textContent==="复制已显示代码"));
}
if(which==="all"||which==="cut"){
 const open="- first\n  "+tick+"txt\n  ",close="\n  "+tick;
 const h=run(open+"x".repeat(120000-open.length-close.length)+close+"not closing");
 assert(all(h).some(x=>x.className==="code-copy"&&x.textContent==="复制已显示代码"));
 const closed=run("- first\n  "+tick+"txt\n  value\n  "+tick+"\n\n"+"x".repeat(120000));
 assert(all(closed).some(x=>x.className==="code-copy"&&x.textContent==="复制代码"));
}

"""
    result = subprocess.run(["node", "-e", harness, str(RENDERER)], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the renderer DOM harness")
def test_explicit_markdown_link_balanced_parentheses_preserves_destination():
    harness = r"""

const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
class Element {
  constructor(tag, value="") {
    this.tag = tag;
    this._value = String(value);
    this.children = [];
    this.style = {};
  }
  set textContent(value) { this._value = String(value); this.children = []; }
  get textContent() { return this._value + this.children.map(x => x.textContent).join(""); }
  appendChild(child) { this.children.push(child); return child; }
  append(...children) { children.forEach(x => this.appendChild(x)); }
  setAttribute(name, value) { this[name] = String(value); }
  addEventListener(name, handler) { (this.handlers ||= {})[name] = handler; }
}
const document = {
  baseURI: "https://chat.example/",
  createElement: tag => new Element(tag),
  createTextNode: text => new Element("#text", text)
};
const katexCalls = [];
const window = {katex: {render(tex, target, options) {
  katexCalls.push({tex, options});
  target.appendChild(new Element("span", "rendered:" + tex));
}}};
const copiedTexts = [];
const navigator = {clipboard: {writeText: async value => {copiedTexts.push(value);}}};
vm.runInNewContext(src, {window, document, navigator, URL});
const renderer = window.Chat2APISafeRenderer;
assert(renderer);

const all=n=>[n,...n.children.flatMap(all)],which=process.argv[2]||"all";
function run(value){const h=new Element("root");renderer.renderMarkdown(h,value);return h;}
function link(text,expected,label,allText){const h=run(text);const links=all(h).filter(x=>x.tag==="a");assert.equal(links.length,1);assert.equal(links[0].href,expected);assert.equal(links[0].textContent,label);assert.equal(h.textContent,allText);assert.equal(links[0].rel,"noopener noreferrer");}
if(which==="all"||which==="balanced"){
 link("[article](https://example.org/topic_(science)) after","https://example.org/topic_(science)","article","article after");
 link("[A](https://example.org/a(b(c)d)e?q=(x))!","https://example.org/a(b(c)d)e?q=(x)","A","A!");
}
if(which==="all"||which==="multiple"){
 const h=run("[one](https://example.org/a(b)) and [two](https://example.org/b(c))");
 assert.deepEqual(all(h).filter(x=>x.tag==="a").map(x=>x.href),["https://example.org/a(b)","https://example.org/b(c)"]);
 assert.equal(h.textContent,"one and two");
}
if(which==="all"||which==="unchanged"){
 link("[normal](https://example.org/path)","https://example.org/path","normal","normal");
 link("https://example.org/a(b).","https://example.org/a(b)","https://example.org/a(b)","https://example.org/a(b).");
 const h=run("[not web](mailto:person@example.test) [private](https://user@example.test/a(b))");
 assert(!all(h).some(x=>x.tag==="a"));assert.equal(h.textContent,"not web private");
 const image=run("![outside](https://example.org/a(b).png)");
 assert(!all(image).some(x=>x.tag==="img"));
}

if(which==="all"||which==="long"){
 const h=run("[long](https://example.org/"+"x".repeat(120000));
 assert(!all(h).some(x=>x.tag==="a"));
 assert(all(h).some(x=>x.className==="render-truncated"));
}

"""
    result = subprocess.run(["node", "-e", harness, str(RENDERER)], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the renderer DOM harness")
def test_markdown_headings_and_thematic_breaks_preserve_block_boundaries():
    harness = r"""

const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
class Element {
  constructor(tag, value="") {
    this.tag = tag;
    this._value = String(value);
    this.children = [];
    this.style = {};
  }
  set textContent(value) { this._value = String(value); this.children = []; }
  get textContent() { return this._value + this.children.map(x => x.textContent).join(""); }
  appendChild(child) { this.children.push(child); return child; }
  append(...children) { children.forEach(x => this.appendChild(x)); }
  setAttribute(name, value) { this[name] = String(value); }
  addEventListener(name, handler) { (this.handlers ||= {})[name] = handler; }
}
const document = {
  baseURI: "https://chat.example/",
  createElement: tag => new Element(tag),
  createTextNode: text => new Element("#text", text)
};
const katexCalls = [];
const window = {katex: {render(tex, target, options) {
  katexCalls.push({tex, options});
  target.appendChild(new Element("span", "rendered:" + tex));
}}};
const copiedTexts = [];
const navigator = {clipboard: {writeText: async value => {copiedTexts.push(value);}}};
vm.runInNewContext(src, {window, document, navigator, URL});
const renderer = window.Chat2APISafeRenderer;
assert(renderer);

const all=n=>[n,...n.children.flatMap(all)],which=process.argv[2]||"all",tick=String.fromCharCode(96).repeat(3);
function run(value){const h=new Element("root");renderer.renderMarkdown(h,value);return h;}
if(which==="all"||which==="setext"){
 const h=run("Title\n=====\n\nSecond line\n-----\n\nTwo\nlines\n===\n\nnormal");
 assert.deepEqual(h.children.map(n=>[n.tag,n.textContent]),[["h1","Title"],["h2","Second line"],["h1","Two lines"],["p","normal"]]);
}
if(which==="all"||which==="atx"){
 const h=run("  ## Title ##\n### Keep # inside ###\n# ###\n\n#nospace");
 assert.deepEqual(h.children.map(n=>[n.tag,n.textContent]),[["h2","Title"],["h3","Keep # inside"],["h1",""],["p","#nospace"]]);
}
if(which==="all"||which==="rules"){
 const h=run("before\n\n* * *\n\n- - -\n\n_ _ _\n\nafter");
 assert.deepEqual(h.children.map(n=>n.tag),["p","hr","hr","hr","p"]);
 const list=run("- list item\n\n---");assert.deepEqual(list.children.map(n=>n.tag),["ul","hr"]);
}
if(which==="all"||which==="literal"){
 const h=run(tick+"text\nTitle\n===\n* * *\n"+tick+"\n\n| A | B |\n| --- | --- |\n| 1 | 2 |");
 assert.equal(h.children[0].children[1].textContent,"Title\n===\n* * *");
 assert.equal(h.children[1].tag,"table");
 const q=run("> Quoted\n> ---");assert.equal(q.children[0].children[0].tag,"h2");
}
if(which==="all"||which==="cut"){
 const head="x".repeat(120000-4)+"\n---";
 const h=run(head+"more");
 assert(!all(h).some(x=>x.tag==="h2"||x.tag==="hr"));
 assert(all(h).some(x=>x.className==="render-truncated"));
}

"""
    result = subprocess.run(["node", "-e", harness, str(RENDERER)], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the renderer DOM harness")
def test_indented_blockquotes_preserve_paragraph_nested_and_table_boundaries():
    harness = r"""

const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const src = fs.readFileSync(process.argv[1], "utf8");
class Element {
  constructor(tag, value="") {
    this.tag = tag;
    this._value = String(value);
    this.children = [];
    this.style = {};
  }
  set textContent(value) { this._value = String(value); this.children = []; }
  get textContent() { return this._value + this.children.map(x => x.textContent).join(""); }
  appendChild(child) { this.children.push(child); return child; }
  append(...children) { children.forEach(x => this.appendChild(x)); }
  setAttribute(name, value) { this[name] = String(value); }
  addEventListener(name, handler) { (this.handlers ||= {})[name] = handler; }
}
const document = {
  baseURI: "https://chat.example/",
  createElement: tag => new Element(tag),
  createTextNode: text => new Element("#text", text)
};
const katexCalls = [];
const window = {katex: {render(tex, target, options) {
  katexCalls.push({tex, options});
  target.appendChild(new Element("span", "rendered:" + tex));
}}};
const copiedTexts = [];
const navigator = {clipboard: {writeText: async value => {copiedTexts.push(value);}}};
vm.runInNewContext(src, {window, document, navigator, URL});
const renderer = window.Chat2APISafeRenderer;
assert(renderer);

const all=n=>[n,...n.children.flatMap(all)],which=process.argv[2]||"all",tick=String.fromCharCode(96).repeat(3);
function run(value){const h=new Element("root");renderer.renderMarkdown(h,value);return h;}

if(which==="all"||which==="indent"){
 const h=run("before\n  > quoted\n   > second\n\noutside");
 assert.deepEqual(h.children.map(n=>n.tag),["p","blockquote","p"]);
 assert.deepEqual(h.children[1].children[0].children.map(n=>[n.tag,n.textContent]),[["#text","quoted"],["br",""],["#text","second"]]);
 const q=run(" > one\n >   > nested\n > last");
 assert.deepEqual(q.children[0].children.map(n=>n.tag),["p","blockquote","p"]);
 assert.equal(q.children[0].children[1].textContent,"nested");
}
if(which==="all"||which==="table"){
 const h=run("| A | B |\n| --- | --- |\n| 1 | 2 |\n  > after | quote");
 assert.deepEqual(h.children.map(n=>n.tag),["table","blockquote"]);
 assert.equal(all(h.children[0]).filter(n=>n.tag==="tr").length,2);
 assert.equal(h.children[1].textContent,"after | quote");
}
if(which==="all"||which==="literal"){
 const h=run(tick+"text\n  > preserve\n"+tick+"\n\n    > four");
 assert.equal(h.children[0].children[1].textContent,"  > preserve");
 assert(!all(h).some(n=>n.tag==="blockquote"));
 const empty=run("  > first\n  >\n   > second");
 assert.deepEqual(empty.children[0].children.map(n=>n.tag),["p","p"]);
 const deep=run("> ".repeat(9)+"depth");
 assert.equal(all(deep).filter(n=>n.tag==="blockquote").length,8);
}
"""
    result = subprocess.run(["node", "-e", harness, str(RENDERER)], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the renderer DOM harness")
def test_interrupted_worker_table_preview_is_inert_and_preserves_original_checkpoint():
    harness = r"""
const fs=require("fs"), vm=require("vm"), assert=require("assert/strict");
class Element {
  constructor(tag){this.tag=tag;this._value="";this.children=[];this.style={};}
  set textContent(value){this._value=String(value);this.children=[];}
  get textContent(){return this._value+this.children.map(x=>x.textContent).join("");}
  appendChild(child){this.children.push(child);return child;}
  append(...children){children.forEach(x=>this.appendChild(x));}
  setAttribute(name,value){this[name]=String(value);}
  addEventListener(name,handler){(this.handlers ||= {})[name]=handler;}
}
const document={createElement:tag=>new Element(tag),createTextNode:text=>{const t=new Element("#text");t.textContent=text;return t;}};
const window={};
vm.runInNewContext(fs.readFileSync(process.argv[1],"utf8"),{window,document,URL,navigator:{}});
const client=fs.readFileSync(process.argv[2],"utf8");
const start=client.indexOf("  function renderFailedRecoveryPreview("),end=client.indexOf("  function consumeNativeSseFrame(",start);
assert(start>=0&&end>start);
const state={user:{user_id:"owner"},storageKey:"owner-scope"};
const conversation={id:"one",messages:[]};
const assistant={role:"assistant",requestId:"req-own",pending:false,recoveryStatus:"error"};
conversation.messages.push(assistant);
let checkpoint="名称 | 数量 |\n|---| ---|\n| 测试梨 | 7 |\n| 测试桃 | 8 |";
let ownerMatches=true;
const render=vm.runInNewContext(client.slice(start,end)+"\nrenderFailedRecoveryPreview",{
 state,document,window,
 ownsFailedRecoveryPreview:(c,a,owner,scope,id)=>ownerMatches&&c===conversation&&a===assistant&&owner==="owner"&&scope==="owner-scope"&&id==="req-own",
 interruptedTextCache:(op)=>op==="read-worker"?checkpoint:"",
});
const all=n=>[n,...n.children.flatMap(all)];
let area=render(conversation,assistant);
assert(area.textContent.includes("未确认完整"));
assert.equal(all(area).filter(n=>n.tag==="table").length,1,"format the independently recovered pipe-table checkpoint without claiming native finality");
assert.deepEqual(all(area).filter(n=>n.tag==="th"||n.tag==="td").map(n=>n.textContent),["名称","数量","测试梨","7","测试桃","8"]);
assert(all(area).some(n=>n.textContent===checkpoint),"keep the exact unverified source visible");
checkpoint="名称 | 内容 |\n|---|---|\n| 测试 | <img src=x> [链接](https://example.invalid) |";
area=render(conversation,assistant);
assert.equal(all(area).filter(n=>n.tag==="table").length,1);
assert(all(area).some(n=>n.tag==="td"&&n.textContent.includes("<img src=x>")));
assert(!all(area).some(n=>["img","a","button","iframe","script"].includes(n.tag)||n.handlers||n.src||n.href),"no link, media, action, or HTML interpretation in interrupted text formatting");
for(const invalid of ["名称 | 数量 |\n|---|---|\n| 测试梨 |",
  "intro\n名称 | 数量 |\n|---|---|\n| a | b |",
  "名称 | 数量 |\n|---|---|\n| a | b | trailing",
  "名称 | 数量 |\n|---|---|\n| a | b |\n\nend",
  "名称 | 数量 |\n|---|---|\n"+("| a | b |\n".repeat(33)),
  "名称 | 数量 |\n|---|---|\n| a | "+"x".repeat(5000)+" |"]){
 checkpoint=invalid;area=render(conversation,assistant);
 assert.equal(all(area).filter(n=>n.tag==="table").length,0,"ambiguous, incomplete or oversized source stays plain text");
 assert(all(area).some(n=>n.textContent===invalid));
}
assistant.recoveryStatus="completed";assert.equal(render(conversation,assistant),null);
assistant.recoveryStatus="error";assistant.pending=true;assert.equal(render(conversation,assistant),null);
assistant.pending=false;ownerMatches=false;assert.equal(render(conversation,assistant),null);
"""
    result = subprocess.run(["node", "-e", harness, str(RENDERER), str(ROOT / "app" / "chat_client_v1.js")], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr

@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is needed for the renderer DOM harness")
def test_inline_escaped_formatting_remains_literal():
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
class Element {
  constructor(tag, text="") { this.tag = tag; this.value = text; this.children = []; this.style = {}; }
  appendChild(child) { this.children.push(child); return child; }
  setAttribute(name, value) { this[name] = value; }
  addEventListener() {}
  get textContent() { return this.value + this.children.map(x => x.textContent).join(""); }
  set textContent(value) { this.value = value; this.children = []; }
}
const document = {baseURI: "https://chat.example/",createElement: tag => new Element(tag),createTextNode: text => new Element("#text",text)};
const window = {};
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), {window,document,URL});
const renderer=window.Chat2APISafeRenderer;
const all=n=>[n,...n.children.flatMap(all)];
const slash=String.fromCharCode(92), tick=String.fromCharCode(96);
for(const marker of ["*", "_", "~", tick]) {
  const root=new Element("root");
  const delimiter=marker==="~" ? marker.repeat(2) : marker;
  const escaped=[...delimiter].map(c=>slash+c).join("");
  renderer.renderMarkdown(root, "prefix "+escaped+"literal"+escaped+" suffix");
  assert.equal(root.textContent, "prefix "+escaped+"literal"+escaped+" suffix");
  assert(!all(root).some(n=>["em","strong","del","code","a","img"].includes(n.tag)));
}
const backslashHost = new Element("root");
renderer.renderMarkdown(backslashHost,"path C:"+slash+"tmp; "+slash+slash+" **bold**");
assert.equal(backslashHost.textContent,"path C:"+slash+"tmp; "+slash+slash+" bold");
assert(all(backslashHost).some(n=>n.tag==="strong"&&n.textContent==="bold"));
const codeHost=new Element("root");
renderer.renderMarkdown(codeHost,tick+slash+"*literal"+slash+"*"+tick);
assert.equal(all(codeHost).find(n=>n.tag==="code").textContent,slash+"*literal"+slash+"*");
const escapedCode=new Element("root");
renderer.renderRichBlocks(escapedCode,[{type:"text",text:"a "+slash+tick+"literal"+slash+tick}]);
assert.equal(escapedCode.textContent,"a "+slash+tick+"literal"+slash+tick);
assert(!all(escapedCode).some(n=>n.tag==="code"));
"""
    result = subprocess.run(["node", "-e", harness, str(RENDERER)], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
