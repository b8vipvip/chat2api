import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

class FakeElement {
  constructor(tagName, ownerDocument) {
    this.tagName = String(tagName).toUpperCase();
    this.ownerDocument = ownerDocument;
    this.nodeType = 1;
    this.children = [];
    this.parentElement = null;
    this.className = "";
    this.attributes = {};
    this.dataset = {};
    this.style = {};
    this.listeners = {};
    this.textContent = "";
    this.id = "";
    this.scrollHeight = 180;
  }
  appendChild(child) {
    this.children.push(child);
    if (child && child.nodeType === 1) child.parentElement = this;
    return child;
  }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  addEventListener(type, callback) {
    (this.listeners[type] ||= []).push(callback);
  }
  dispatch(type, event = {}) {
    for (const callback of this.listeners[type] || []) callback(event);
  }
  matches(selector) {
    const match = /^\.([A-Za-z0-9_-]+)(?:\[data-open=["']([^"']+)["']\])?$/.exec(selector);
    if (!match) return false;
    if (!this.className.split(/\s+/).includes(match[1])) return false;
    return match[2] === undefined || this.dataset.open === match[2];
  }
  closest(selector) {
    let current = this;
    while (current) {
      if (current.matches?.(selector)) return current;
      current = current.parentElement;
    }
    return null;
  }
  querySelectorAll(selector) {
    return this.ownerDocument.elements.filter(element => {
      if (!element.matches(selector)) return false;
      let parent = element.parentElement;
      while (parent && parent !== this) parent = parent.parentElement;
      return parent === this;
    });
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  getBoundingClientRect() { return {left:100, right:120, top:100, bottom:120, width:20, height:20}; }
  focus(options) { this.focused = true; this.focusOptions = options; }
}
class FakeText {
  constructor(text) { this.nodeType = 3; this.textContent = String(text); this.parentElement = null; }
}
const viewListeners = {};
const view = {
  innerWidth: 1024,
  innerHeight: 768,
  location: {origin:"https://chat.example"},
  addEventListener(type, callback) { (viewListeners[type] ||= []).push(callback); },
};
const documentListeners = {};
const doc = {
  baseURI: "https://chat.example/",
  defaultView: view,
  elements: [],
  createElement(tag) {
    const element = new FakeElement(tag, this);
    this.elements.push(element);
    return element;
  },
  createTextNode(text) { return new FakeText(text); },
  addEventListener(type, callback) { (documentListeners[type] ||= []).push(callback); },
  querySelectorAll(selector) { return this.elements.filter(element => element.matches(selector)); },
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; },
  dispatch(type, event) { for (const callback of documentListeners[type] || []) callback(event); },
};
globalThis.window = view;
globalThis.document = doc;
vm.runInThisContext(readFileSync("app/chat_renderer_v2.js", "utf8"), {
  filename: "app/chat_renderer_v2.js",
});
const host = doc.createElement("div");
const references = [{
  id: "turn0search0",
  url: "https://play.google.com/store/apps/details?id=com.example",
  title: "Example app",
  snippet: "Verified source description",
}];
view.Chat2APISafeRenderer.renderMarkdown(
  host,
  "![Google Play](https://www.google.com/s2/favicons?domain=play.google.com) Apps on Google Play",
  references,
);
const trigger = doc.querySelector(".native-source-chip-trigger");
const popover = doc.querySelector(".native-source-chip-links");
const link = doc.querySelector(".native-inline-reference");
assert.ok(trigger, "source chip trigger must render");
assert.ok(popover, "source link popover must render");
assert.ok(link, "verified source link must render");
assert.equal(trigger.getAttribute("aria-expanded"), "false");
assert.equal(trigger.getAttribute("aria-controls"), popover.id);
assert.equal(popover.dataset.open, "false");

trigger.dispatch("click", {
  preventDefault() {},
  stopPropagation() {},
});
assert.equal(popover.dataset.open, "true", "click opens source popover");
assert.equal(trigger.getAttribute("aria-expanded"), "true");
assert.equal(popover.style.left, "100px");
assert.equal(popover.style.top, "128px");
assert.equal(link.focused, true, "opening moves keyboard focus to the first verified source");
assert.equal(link.focusOptions?.preventScroll, true);

doc.dispatch("pointerdown", {target:link});
assert.equal(popover.dataset.open, "true", "interacting with a source link keeps popover open");

let escapePrevented = false;
let escapeStopped = false;
doc.dispatch("keydown", {key:"Escape", preventDefault() { escapePrevented = true; }, stopPropagation() { escapeStopped = true; }});
assert.equal(escapePrevented, true);
assert.equal(escapeStopped, true);
assert.equal(popover.dataset.open, "false", "Escape closes source popover");
assert.equal(trigger.getAttribute("aria-expanded"), "false");
assert.equal(trigger.focused, true, "Escape returns focus to trigger");
assert.equal(trigger.focusOptions?.preventScroll, true);

trigger.dispatch("click", {preventDefault() {}, stopPropagation() {}});
assert.equal(popover.dataset.open, "true");
const outside = doc.createElement("div");
doc.dispatch("pointerdown", {target:outside});
assert.equal(popover.dataset.open, "false", "outside pointer closes source popover");

trigger.dispatch("click", {preventDefault() {}, stopPropagation() {}});
assert.equal(popover.dataset.open, "true");
for (const callback of viewListeners.scroll || []) callback({target:popover});
assert.equal(popover.dataset.open, "true", "scrolling source list keeps dialog open");
for (const callback of viewListeners.scroll || []) callback({target:outside});
assert.equal(popover.dataset.open, "false", "external scrolling dismisses dialog");
assert.equal(trigger.getAttribute("aria-expanded"), "false");

view.innerWidth = 320;
view.innerHeight = 240;
trigger.getBoundingClientRect = () => ({left:290, right:310, top:200, bottom:220, width:20, height:20});
popover.getBoundingClientRect = () => ({height:224});
trigger.dispatch("click", {preventDefault() {}, stopPropagation() {}});
assert.equal(popover.dataset.open, "true");
assert.equal(popover.style.maxWidth, "296px");
assert.equal(popover.style.maxHeight, "224px");
assert.equal(popover.style.boxSizing, "border-box");
assert.equal(popover.style.overflowY, "auto");
assert.equal(popover.style.left, "16px");
assert.equal(popover.style.top, "8px");

if (popover.dataset.open !== "true") trigger.dispatch("click", {preventDefault() {}, stopPropagation() {}});
doc.dispatch("focusin", {target:link});
assert.equal(popover.dataset.open, "true", "focus inside source list preserves dialog");
doc.dispatch("focusin", {target:trigger});
assert.equal(popover.dataset.open, "true", "focus on owning trigger preserves dialog");
doc.dispatch("focusin", {target:outside});
assert.equal(popover.dataset.open, "false", "focus outside source group dismisses dialog");
assert.equal(trigger.getAttribute("aria-expanded"), "false");
trigger.dispatch("click", {preventDefault() {}, stopPropagation() {}});
assert.equal(popover.dataset.open, "true", "dialog can reopen after focus dismissal");
const secondHost = doc.createElement("div");
view.Chat2APISafeRenderer.renderMarkdown(secondHost,
  "![Google Play](https://www.google.com/s2/favicons?domain=play.google.com) Apps on Google Play",
  references);
const secondTrigger = secondHost.querySelector(".native-source-chip-trigger");
const secondPopover = secondHost.querySelector(".native-source-chip-links");
assert.ok(secondTrigger && secondPopover);
assert.notEqual(secondPopover.id, popover.id);
doc.dispatch("pointerdown", {target:secondTrigger});
assert.equal(popover.dataset.open, "false", "pointer on another group dismisses old dialog");
assert.equal(trigger.getAttribute("aria-expanded"), "false");
secondTrigger.dispatch("click", {preventDefault() {}, stopPropagation() {}});
assert.equal(secondPopover.dataset.open, "true");
assert.equal(popover.dataset.open, "false");
assert.equal(secondTrigger.getAttribute("aria-expanded"), "true");
doc.dispatch("pointerdown", {target:secondTrigger});
assert.equal(secondPopover.dataset.open, "true", "own trigger preserves dialog until click");
secondTrigger.focused = false;
secondTrigger.dispatch("click", {preventDefault() {}, stopPropagation() {}});
assert.equal(secondPopover.dataset.open, "false", "own trigger toggles dialog closed");
assert.equal(secondTrigger.focused, true, "toggle close restores owning trigger focus");
assert.equal(secondTrigger.focusOptions?.preventScroll, true);
assert.equal(secondTrigger.getAttribute("aria-expanded"), "false");
const dedupHost = doc.createElement("div");
view.Chat2APISafeRenderer.renderMarkdown(dedupHost,
  "![Google Play](https://www.google.com/s2/favicons?domain=play.google.com) Apps on Google Play +2",
  [references[0], {...references[0], id:"turn0search1"},
   {...references[0], id:"turn0search2", url:"https://play.google.com/store/apps/details?id=com.other"}]);
const dedupPopover = dedupHost.querySelector(".native-source-chip-links");
assert.ok(dedupPopover);
const dedupLinks = dedupPopover.querySelectorAll(".native-inline-reference");
assert.equal(dedupLinks.length, 2, "duplicate URLs do not consume source group slots");
assert.notEqual(dedupLinks[0].href, dedupLinks[1].href);
console.log("native-citation-popover-interaction-passed");
