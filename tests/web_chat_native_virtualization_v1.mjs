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
