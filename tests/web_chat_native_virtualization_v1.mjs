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
assert.equal(canEvict({finality:"verified-final",root:{tag:"div",control:{kind:"tree",group:"tr_1"},children:[
  {tag:"button",interaction_id:"nc_1_2",control:{kind:"treeitem",group:"tr_1"}},
]}}),true,"offscreen ARIA tree replies remain rehydratable under the rich-history memory budget");
assert.equal(canEvict({finality:"verified-final",root:{tag:"div",control:{kind:"grid",group:"gr_1"},children:[
  {tag:"button",interaction_id:"nc_1_3",control:{kind:"gridcell",group:"gr_1"}},
]}}),true,"offscreen ARIA grid replies remain rehydratable under the rich-history memory budget");
assert.equal(canEvict({finality:"verified-final",root:{tag:"div",control:{kind:"treegrid",group:"tgr_1"},children:[
  {tag:"div",control:{kind:"treegridrow",group:"tgr_1",rowindex:1,level:1,expanded:true,expandable:true},
    children:[{tag:"button",interaction_id:"nc_1_4",control:{kind:"treegridcell",group:"tgr_1",rowindex:1,colindex:1}}]},
]}}),true,"offscreen ARIA TreeGrid replies remain rehydratable under the rich-history memory budget");
for(const tag of ["audio","video"]){
  assert.equal(canEvict({finality:"verified-final",root:{tag}}),false,tag+" without a playback checkpoint must stay resident");
}
assert.equal(canEvict({finality:"live-provisional",root:{tag:"div"}}),false);
assert.match(source,/article\.chat2apiNativeEvictable=nativeSnapshotCanEvict\(snapshot,article,message\.requestId\)/);
assert.match(source,/const evictable=nativeSnapshotCanEvict\(snapshot,article,requestId\);/);
assert.match(source,/records\.push\(\{requestId,bytes:nativeSnapshotByteSize\(snapshot\),distance,evictable,article\}\)/);

assert.match(source,/MAX_ACTIVE_NATIVE_SNAPSHOTS = 8/);
assert.match(source,/MAX_ACTIVE_NATIVE_SNAPSHOT_BYTES = 24 \* 1024 \* 1024/);
assert.match(source,/NATIVE_SNAPSHOT_OBSERVER_MARGIN_PX = 1200/);
assert.match(source,/IntersectionObserver/);
assert.match(source,/hydrateNativeSnapshotOnce/);
assert.match(source,/slice\(-8\)/);
assert.match(source,/flushPlaybackWithin/);
assert.match(source,/canvas_surface/,"live Canvas surfaces must not be evicted as static rich content");
assert.match(source,/nativeSnapshotNotFound/,"missing snapshot fetches must be negatively cached");
assert.match(source,/MAX_NATIVE_SNAPSHOT_NOT_FOUND = 256/);
assert.match(source,/markNativeSnapshotNotFound\(requestId\)/);
assert.match(source,/if\(pruneActiveNativeSnapshots\(screen\)\)return renderMessages\(\)/,
  "the memory budget must be enforced after every message reconciliation");

const mediaEvict=vm.runInNewContext(
  source.slice(evictStart,evictEnd)+"\nnativeSnapshotCanEvict;",
  {nativeVideoSessions:new Map()},
);
const pausedPlayer={paused:true,ended:false};
const playingPlayer={paused:false,ended:false};
const articleWith=player=>({querySelectorAll:()=>[player]});
assert.equal(mediaEvict({finality:"verified-final",root:{tag:"div",children:[
  {tag:"audio"},{tag:"video"},{tag:"img"},{tag:"button",interaction_id:"nc_1_1"},
]}},articleWith(pausedPlayer),"media"),true,
  "paused media with checkpointed playback position can be rehydrated");
assert.equal(mediaEvict({finality:"verified-final",root:{tag:"audio"}},articleWith(playingPlayer),"playing"),false,
  "actively playing media must remain mounted");
assert.equal(mediaEvict({finality:"verified-final",root:{tag:"canvas_surface"}},null,"canvas"),true,
  "an inactive Canvas surface can be rehydrated");
assert.equal(mediaEvict({finality:"verified-final",root:{tag:"canvas_raster"}},null,"canvas"),true,
  "an inactive Canvas raster can be rehydrated");
const activeVideoSessions=new Map([["live-canvas",{}]]);
const mediaEvictWithLive=vm.runInNewContext(
  source.slice(evictStart,evictEnd)+"\nnativeSnapshotCanEvict;",
  {nativeVideoSessions:activeVideoSessions},
);
assert.equal(mediaEvictWithLive({finality:"verified-final",root:{tag:"canvas_surface"}},null,"live-canvas"),false,
  "an active Canvas stream must stay mounted");
assert.equal(mediaEvictWithLive({finality:"verified-final",root:{tag:"canvas_raster"}},null,"live-canvas"),false,
  "a Canvas raster backing an active live stream must stay mounted");

// Stress ten thousand archived replies, each carrying a multi-megabyte
// snapshot estimate. The selector must converge without materializing DOM.
const stressRows=Array.from({length:10000},(_,index)=>({
  requestId:"stress-"+index,bytes:2*1024*1024,distance:2000+index,
  evictable:true,
}));
const stressEvictions=Array.from(selectEvictions(stressRows,8,24*1024*1024));
assert.equal(stressEvictions.length,9992);
assert.equal(stressRows.length-stressEvictions.length,8);

// Fifty thousand long-lived replies exercise the selector at a history size
// well beyond ordinary sessions without constructing or retaining DOM nodes.
const veryLongRows=Array.from({length:50000},(_,index)=>({
  requestId:"very-long-"+index,bytes:64*1024,distance:2500+index,evictable:true,
}));
const veryLongEvictions=Array.from(selectEvictions(veryLongRows,8,24*1024*1024));
assert.equal(veryLongEvictions.length,49992);
assert.equal(veryLongRows.length-veryLongEvictions.length,8);
assert.equal(veryLongEvictions[0],"very-long-49999",
  "the oldest/farthest static snapshot is evicted first under sustained history pressure");

// Enforce the byte ceiling even when the number of active snapshots is
// already at its count limit. Evict the two farthest 4 MiB snapshots.
const byteBudgetRows=Array.from({length:8},(_,index)=>({
  requestId:"byte-budget-"+index,bytes:4*1024*1024,distance:3000+index,evictable:true,
}));
const byteBudgetEvictions=Array.from(selectEvictions(byteBudgetRows,8,24*1024*1024));
assert.deepEqual(byteBudgetEvictions,["byte-budget-7","byte-budget-6"]);
assert.equal(byteBudgetRows.length-byteBudgetEvictions.length,6);

// One hundred thousand archived rich replies stress the ordering and
// convergence path beyond the existing 50k fixture.
const ultraLongRows=Array.from({length:100000},(_,index)=>({
  requestId:"ultra-long-"+index,bytes:512,distance:2500+index,evictable:true,
}));
const ultraLongEvictions=Array.from(selectEvictions(ultraLongRows,8,24*1024*1024));
assert.equal(ultraLongEvictions.length,99992);
assert.equal(ultraLongEvictions[0],"ultra-long-99999");
assert.equal(ultraLongRows.length-ultraLongEvictions.length,8);
assert.equal(ultraLongEvictions.at(-1),"ultra-long-8");

// Mix ten thousand image/interactive snapshots with live media. Static replies
// are rehydratable; live streams remain mounted even when far offscreen.
const dynamicRows=[
  ...Array.from({length:10000},(_,index)=>({
    requestId:"mixed-"+index,bytes:128*1024,distance:3000+index,evictable:true,
  })),
  ...Array.from({length:4},(_,index)=>({
    requestId:"live-"+index,bytes:2*1024*1024,distance:9000+index,evictable:false,
  })),
];
const mixedEvictions=Array.from(selectEvictions(dynamicRows,8,24*1024*1024));
assert.equal(mixedEvictions.length,9996);
assert(mixedEvictions.every(id=>id.startsWith("mixed-")));
assert.equal(dynamicRows.length-mixedEvictions.length,8,
  "long sessions with many images and interactive replies must converge to both active budgets");
const liveIds=new Set(["live-0","live-1","live-2","live-3"]);
assert(liveIds.size===dynamicRows.filter(row=>!row.evictable).length);

// When more than eight items are genuinely non-evictable (active playback,
// visible controls, or live media), never destroy them merely to satisfy a
// count cap. All 10,000 offscreen static snapshots should still be evicted.
const protectedRows=[
  ...Array.from({length:10000},(_,index)=>({
    requestId:"archive-"+index,bytes:128*1024,distance:4000+index,evictable:true,
  })),
  ...Array.from({length:4},(_,index)=>({
    requestId:"active-media-"+index,bytes:2*1024*1024,distance:12000+index,evictable:false,
  })),
  ...Array.from({length:8},(_,index)=>({
    requestId:"active-interaction-"+index,bytes:512*1024,distance:13000+index,evictable:false,
  })),
];
const protectedEvictions=Array.from(selectEvictions(protectedRows,8,24*1024*1024));
assert.equal(protectedEvictions.length,10000);
assert(protectedEvictions.every(id=>id.startsWith("archive-")));
assert.equal(protectedRows.length-protectedEvictions.length,12,
  "active playback and interaction state must remain recoverable even when the count cap is exceeded");

const notFoundState={nativeSnapshotNotFound:new Set()};
const markMissing=vm.runInNewContext(
  "const MAX_NATIVE_SNAPSHOT_NOT_FOUND=256;"+source.slice(
    source.indexOf("  function markNativeSnapshotNotFound("),
    source.indexOf("\n  function pruneInactiveNativeSnapshots",source.indexOf("  function markNativeSnapshotNotFound("))
  )+"\nmarkNativeSnapshotNotFound;",
  {state:notFoundState},
);
for(let index=0;index<1200;index++)markMissing("missing-"+index);
assert.equal(notFoundState.nativeSnapshotNotFound.size,256);
assert.equal(notFoundState.nativeSnapshotNotFound.has("missing-0"),false);
assert.equal(notFoundState.nativeSnapshotNotFound.has("missing-1199"),true);
const chatClient=readFileSync("app/chat_client_v1.js","utf8");
const chatCss=readFileSync("app/chat_client_v1.css","utf8");
assert.match(chatClient,/const MAX_MESSAGES = 500;/);
assert.match(chatClient,/const MAX_ASSISTANT_MESSAGE_CHARS = 256000;/);
assert.match(chatClient,/message\.content\.length>50000[\s\S]*?long-text-layout-deferred/);
assert.match(chatCss,/\.message\.assistant\.long-text-layout-deferred\{content-visibility:auto;contain-intrinsic-block-size:auto 800px\}/,
  "completed long assistant messages must defer offscreen layout without discarding their DOM");
console.log("web-chat-native-snapshot-virtualization-passed");
