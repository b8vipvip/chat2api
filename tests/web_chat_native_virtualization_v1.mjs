import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import vm from "node:vm";

const source=await readFile(new URL("../app/chat_client_v1.js",import.meta.url),"utf8");
const start=source.indexOf("  function selectNativeSnapshotEvictions(");
const end=source.indexOf("\n  function ensureNativeSnapshotObserver",start);
assert(start>=0 && end>start,"native snapshot eviction selector must exist");
const functionSource=[
  "const NATIVE_SNAPSHOT_EVICTION_MARGIN_PX=1800;",
  source.slice(start,end),
  "selectNativeSnapshotEvictions;",
].join("\n");
const selectEvictions=vm.runInNewContext(functionSource,{});

const rows=[
  {requestId:"visible",bytes:10,distance:0},
  {requestId:"far-near",bytes:5,distance:1000},
  {requestId:"far-a",bytes:12,distance:4000},
  {requestId:"far-b",bytes:8,distance:3000},
];
assert.deepEqual(
  Array.from(selectEvictions(rows,2,20)),
  ["far-a","far-b"],
  "evict the farthest eligible static snapshots until both count and byte budgets are met"
);
assert.deepEqual(
  Array.from(selectEvictions([{requestId:"visible",bytes:40,distance:0}],1,20)),
  [],
  "never evict the visible rich reply to satisfy a memory budget"
);
assert.deepEqual(
  Array.from(selectEvictions([{requestId:"near",bytes:40,distance:1700}],1,20)),
  [],
  "do not evict within the observer prefetch margin"
);
assert.deepEqual(
  Array.from(selectEvictions([{requestId:"small-a",bytes:5,distance:4000},{requestId:"small-b",bytes:5,distance:3000}],8,20)),
  [],
  "keep snapshots when both active limits are already satisfied"
);

assert.deepEqual(
  Array.from(selectEvictions([
    {requestId:"near-interactive",bytes:4,distance:0,evictable:false},
    {requestId:"far-media",bytes:8,distance:5000,evictable:false},
    {requestId:"far-interactive",bytes:10,distance:4500,evictable:true},
    {requestId:"far-static",bytes:6,distance:3000,evictable:true},
  ],2,20)),
  ["far-interactive","far-static"],
  "count and byte budgets include non-evictable snapshots while offscreen interactive snapshots remain evictable"
);

const evictStart=source.indexOf("  function nativeSnapshotCanEvict(");
const evictEnd=source.indexOf("\n  // Measure serialized snapshot payloads",evictStart);
assert(evictStart>=0 && evictEnd>evictStart,"snapshot rehydration eviction policy must exist");
const canEvict=vm.runInNewContext(source.slice(evictStart,evictEnd)+"\nnativeSnapshotCanEvict;",{});
assert.equal(canEvict({finality:"verified-final",root:{tag:"div",children:[
  {tag:"button",interaction_id:"nc_1_1",control:{kind:"action"}},
  {tag:"img",media_index:0},
]}}),true,"offscreen interactive and static-image replies can be rehydrated");
for(const tag of ["audio","video","canvas_surface"]){
  assert.equal(canEvict({finality:"verified-final",root:{tag}}),false,tag+" must stay resident");
}
assert.equal(canEvict({finality:"live-provisional",root:{tag:"div"}}),false);
assert.match(source,/article\.chat2apiNativeEvictable=nativeSnapshotCanEvict\(snapshot\)/);
assert.match(source,/evictable:article\.chat2apiNativeEvictable===true/);

assert.match(source,/MAX_ACTIVE_NATIVE_SNAPSHOTS = 8/);
assert.match(source,/MAX_ACTIVE_NATIVE_SNAPSHOT_BYTES = 24 \* 1024 \* 1024/);
assert.match(source,/NATIVE_SNAPSHOT_OBSERVER_MARGIN_PX = 1200/);
assert.match(source,/IntersectionObserver/);
assert.match(source,/hydrateNativeSnapshotOnce/);
assert.match(source,/slice\(-8\)/);
assert.match(source,/flushPlaybackWithin/);
assert.match(source,/canvas_surface/,"live Canvas surfaces must not be evicted as static rich content");
assert.match(source,/nativeSnapshotNotFound/,"missing snapshot fetches must be negatively cached");
console.log("web-chat-native-snapshot-virtualization-passed");
