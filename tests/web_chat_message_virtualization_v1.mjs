import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import vm from "node:vm";

const source=await readFile(new URL("../app/chat_client_v1.js",import.meta.url),"utf8");
const start=source.indexOf("  function calculateMessageVirtualization(");
const end=source.indexOf("\n  function messageCacheKey",start);
assert(start>=0 && end>start,"message virtualization helper must be present");
const helper=source.slice(start,end);
const calculate=vm.runInNewContext(
  "(function(){const MESSAGE_VIRTUALIZE_THRESHOLD=48;const MESSAGE_VIRTUAL_KEEP_RECENT=8;"+
  helper+";return calculateMessageVirtualization;})()",
);
const heights=Array.from({length:100},(_,index)=>80+(index%5)*20);
const allVirtualizable=Array(100).fill(true);
const middle=calculate(heights,allVirtualizable,4200,600,250,false,[]);
assert.equal(middle.virtualized,true);
assert(middle.indices.length<40,"only the viewport and overscan should remain mounted");
assert(middle.indices.includes(42),"the visible middle message must be mounted");
assert(middle.indices.includes(99),"the newest eight messages remain mounted");
assert(!middle.indices.includes(0),"far offscreen static messages must be virtualized");
assert.equal(middle.totalHeight,heights.reduce((sum,height)=>sum+height,0));
assert.equal(middle.prefix.length,101);

const pinned=allVirtualizable.slice();
pinned[12]=false;
const withPinned=calculate(heights,pinned,4200,600,250,false,[3,88]);
assert(withPinned.indices.includes(3),"focused media/details messages stay mounted");
assert(withPinned.indices.includes(12),"non-virtualizable pending messages stay mounted");
assert(withPinned.indices.includes(88),"explicitly pinned messages stay mounted");

const bottom=calculate(heights,allVirtualizable,0,700,300,true,[]);
assert.equal(bottom.indices.at(-1),99);
assert(bottom.indices[0]>50,"bottom anchoring should retain the latest viewport, not the whole transcript");

const short=calculate(heights.slice(0,24),allVirtualizable.slice(0,24),0,700,300,false,[]);
assert.equal(short.virtualized,false);
assert.equal(short.indices.length,24);
console.log("web-chat-message-virtualization-window-passed");
