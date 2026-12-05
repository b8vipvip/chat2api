import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";

// Exercise the exact production metadata sanitizer. These three roots are
// already supported by the server-side citation normalizer; the Worker must
// not discard them before the event reaches the API.
const source = readFileSync("chrome_extension/native_tool_stream_main_v63.js", "utf8");
const match = source.match(/function safeToolMetadata\(metadata\) \{[\s\S]*?\n  \}/);
assert.ok(match, "production safeToolMetadata function must remain extractable");
const safeToolMetadata = runInNewContext("(" + match[0] + ")");

const metadata = {
  search_results: [{title: "Search result", url: "https://search.example.org/a"}],
  references: [{title: "Reference", href: "https://docs.example.org/reference"}],
  sources: [{source_name: "Source", safe_url: "https://source.example.org/item"}],
  citations: [{title: "Citation", url: "https://cite.example.org/item"}],
  content_references: [{title: "Content reference", url: "https://content.example.org/item"}],
  search_result_groups: [{entries: [{title: "Grouped result", url: "https://group.example.org/item"}]}],
  annotations: [{type:"url_citation",url_citation:{url:"https://annotation.example.org/item"}}],
  citation_annotations: [{url:"https://citation-annotation.example.org/item"}],
  url_citation: {url:"https://url-citation.example.org/item"},
  web_search_results: [{url:"https://web-search.example.org/item"}],
  source_references: [{url:"https://source-reference.example.org/item"}],
  tool_references: [{url:"https://tool-reference.example.org/item"}],
  unrelated: {url: "https://must-not-forward.example.org/private"},
};
const forwarded = JSON.parse(JSON.stringify(safeToolMetadata(metadata)));

assert.deepEqual(forwarded, {
  search_result_groups: metadata.search_result_groups,
  search_results: metadata.search_results,
  citations: metadata.citations,
  content_references: metadata.content_references,
  references: metadata.references,
  sources: metadata.sources,
  annotations: metadata.annotations,
  citation_annotations: metadata.citation_annotations,
  url_citation: metadata.url_citation,
  web_search_results: metadata.web_search_results,
  source_references: metadata.source_references,
  tool_references: metadata.tool_references,
});
assert.deepEqual(JSON.parse(JSON.stringify(safeToolMetadata(null))), {});
console.log("Native tool metadata forwards every server-supported citation root and excludes unrelated metadata");


// Final assistant messages can carry citation metadata independently of tool events.
const finalMatch = source.match(/function maybeEmitFinal\(message\) \{[\s\S]*?\n  \}/);
assert.ok(finalMatch, "production maybeEmitFinal function must remain extractable");
const finalEvents = [];
const finalState = {final_snapshots:0, final_completions:0};
const finalEmitted = new Map();
const maybeEmitFinal = runInNewContext("(" + finalMatch[0] + ")", {
  state: finalState,
  emitted: finalEmitted,
  contentText: value => typeof value === "string" ? value : (value?.text || ""),
  safeToolMetadata,
  post: value => finalEvents.push(value),
});
maybeEmitFinal({
  id:"assistant-final-1",
  author:{role:"assistant"},
  channel:"final",
  status:"completed",
  content:"The API is documented here.",
  metadata:{annotations:[{
    type:"url_citation",
    start_index:0,
    end_index:26,
    url_citation:{url:"https://docs.example.org/api",title:"API reference",ref_id:"turn0search0"},
  }]},
});
assert.equal(finalEvents.length, 2);
assert.equal(finalEvents[0].phase, "final-snapshot");
assert.equal(finalEvents[1].phase, "final-complete");

assert.equal(finalEvents[1].metadata.annotations[0].url_citation.ref_id, "turn0search0");

// A citation update may be appended after a large search-result payload while
// the final answer text and status are unchanged. Prefix-only signatures used
// to suppress that later source update.
const largeFinalEvents = [];
const largeFinalState = {final_snapshots:0, final_completions:0};
const largeFinalEmitted = new Map();
const maybeEmitLargeFinal = runInNewContext("(" + finalMatch[0] + ")", {
  state: largeFinalState,
  emitted: largeFinalEmitted,
  contentText: value => typeof value === "string" ? value : (value?.text || ""),
  safeToolMetadata,
  post: value => largeFinalEvents.push(value),
});
const largeSearchPayload = "x".repeat(6000);
const largeFinalMessage = url => ({
  id:"assistant-final-large-metadata",
  author:{role:"assistant"},
  channel:"final",
  status:"in_progress",
  content:"The same final answer text.",
  metadata:{
    search_results:[{snippet:largeSearchPayload}],
    citations:[{title:"Source",url}],
  },
});
maybeEmitLargeFinal(largeFinalMessage("https://source-one.example.org/item"));
maybeEmitLargeFinal(largeFinalMessage("https://source-two.example.org/item"));
assert.equal(largeFinalEvents.length, 2,
  "citation metadata changes after 2 KiB must emit a fresh final snapshot");
assert.equal(largeFinalEvents[1].metadata.citations[0].url,
  "https://source-two.example.org/item");



// The isolated content bridge stores the final metadata on the active
// request before forwarding the auxiliary references event. request-v6 can
// then attach the same metadata to its sole canonical chat.completed event.
const contentSource = readFileSync("chrome_extension/content_native_tool_stream_v63.js", "utf8");
const bridgeMatch = contentSource.match(/async function emitFinalReferences\(detail, requestId(?:, options = \{\})?\) \{[\s\S]*?\n  \}/);
assert.ok(bridgeMatch, "production final-reference bridge must remain extractable");
const bridgeEvents = [];
const activeRequestState = {requestId:"req-citation-1"};
const bridgeState = {finalReferenceSignatures:new Map()};
const emitFinalReferences = runInNewContext("(" + bridgeMatch[0] + ")", {
  URL,
  state: bridgeState,
  __CHAT2API_REQUEST_CONTENT_V6__:{active:activeRequestState},
  cleanMetadata: value => value,
  bounded: value => String(value || "").slice(0, 1_000_000),
  emit: async value => { bridgeEvents.push(value); return true; },
});
await emitFinalReferences({
  message_id:"assistant-final-1",
  text:"The API is documented here.",
  metadata:{annotations:[{
    type:"url_citation",
    url_citation:{url:"https://docs.example.org/api",title:"API reference",ref_id:"turn0search0"},
  }]},
}, "req-citation-1");
assert.equal(activeRequestState.nativeCitationMetadata.references.length, 1);
assert.equal(activeRequestState.nativeCitationMetadata.references[0].url, "https://docs.example.org/api");
assert.equal(activeRequestState.nativeCitationMetadata.references[0].id, "turn0search0");
assert.equal(activeRequestState.nativeCitationText, "The API is documented here.");
assert.equal(bridgeEvents.length, 1);
assert.equal(bridgeEvents[0].type, "chat.references");
assert.equal(bridgeEvents[0].request_id, "req-citation-1");
assert.equal(bridgeEvents[0].references[0].url, "https://docs.example.org/api");

const requestSource = readFileSync("chrome_extension/content_request_v6.js", "utf8");
assert.match(
  requestSource,
  /event\?\.type === "chat\.completed" && active\?\.nativeCitationMetadata/,
  "request-v6 canonical terminal must merge the captured citation metadata",
);


// The isolated content bridge must preserve the same 32-reference bound as
// the server and final Web Chat renderer, rather than silently truncating at 8.
activeRequestState.nativeCitationMetadata={references:[]};
const manyNativeCitations=Array.from({length:40},(_,index)=>({
  ref_id:"turnSource"+index,
  title:"Source "+index,
  url:"https://source-"+String(index).padStart(2,"0")+".example.org/reference/"+index,
}));
await emitFinalReferences({
  message_id:"assistant-final-many",
  text:"The answer cites many sources.",
  metadata:{citations:manyNativeCitations},
},"req-citation-1");
assert.equal(activeRequestState.nativeCitationMetadata.references.length,32);
assert.equal(activeRequestState.nativeCitationMetadata.references[0].id,"turnSource0");
assert.equal(activeRequestState.nativeCitationMetadata.references[31].id,"turnSource31");
assert.equal(bridgeEvents[bridgeEvents.length-1].references.length,32);

// Deep unrelated search payloads must not consume the traversal budget before
// a direct references root that appears later in the metadata object.
const deepSearchPayload=()=>({
  noise:Array.from({length:32},()=>Array.from({length:32},()=>({value:"unrelated"}))),
});
const lateRootReferences=await emitFinalReferences({
  metadata:{
    search_results:[deepSearchPayload(),deepSearchPayload()],
    references:[{
      name:"Late citation root",
      href:"https://docs.example.org/late-root",
      ref_id:"turnLateRoot",
    }],
    web_search_results:[{
      source_title:"Web search citation",
      link_url:"https://search.example.org/web-result",
      source_ref:"turnWebResult",
    }],
  },
},"req-citation-1",{extractOnly:true});
assert.equal(lateRootReferences.length,2);
assert.equal(lateRootReferences[0].id,"turnLateRoot");
assert.equal(lateRootReferences[0].url,"https://docs.example.org/late-root");
assert.equal(lateRootReferences[1].id,"turnWebResult");
assert.equal(lateRootReferences[1].url,"https://search.example.org/web-result");
