import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { TextDecoder, TextEncoder } from "node:util";

const source = fs.readFileSync(new URL("../chrome_extension/network_stream_main_v55.js", import.meta.url), "utf8");
const encoder = new TextEncoder();
const tick = () => new Promise(resolve => setTimeout(resolve, 0));

async function testCase({ protocolEnd = false, assistantEndTurn = false, readerFailure = false, httpStatus = 200, fetchInput, fetchInit, onNativeFetch } = {}) {
  const messages = [];
  const parts = [
    'data: "v1"\n\n',
    'data: {"p":"","o":"add","v":{"message":{"author":{"role":"assistant"},"content":{"parts":["Hello"]},"status":"in_progress"}}}\n\n',
    ...(assistantEndTurn ? [
      'data: {"p":"/message/status","o":"replace","v":"finished_successfully"}\n\n',
      'data: {"p":"/message/end_turn","o":"add","v":true}\n\n'
    ] : []),
    ...(protocolEnd ? ['data: {"type":"message_stream_complete"}\n\n'] : [])
  ].map(x => encoder.encode(x));
  let cursor = 0;
  const reader = {
    async read() {
      if (cursor < parts.length) return { done: false, value: parts[cursor++] };
      if (readerFailure) throw new Error("simulated-clone-reader-failure");
      return { done: true };
    },
    releaseLock() {}
  };
  const response = {
    ok: httpStatus >= 200 && httpStatus < 300, status: httpStatus, body: {},
    headers: { get: () => "text/event-stream" },
    clone: () => ({ body: { getReader: () => reader } })
  };
  const ctx = {
    TextDecoder, structuredClone, URL, Date, Math, setTimeout,
    location: { href: "https://chatgpt.com/" },
    document: { documentElement: { setAttribute() {} } },
    postMessage: data => messages.push(data),
    fetch: async (input, init) => {
      onNativeFetch?.(input, init);
      return response;
    }
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(source, ctx);
  const original = await ctx.fetch(fetchInput ?? "https://chatgpt.com/backend-api/f/conversation",
    fetchInput ? fetchInit : { method: "POST" });
  assert.equal(original, response, "the observer must return the same native response");
  for (let i = 0; i < 20; i++) await tick();
  return messages;
}

for (const options of [
  { protocolEnd: true, readerFailure: true },
  { assistantEndTurn: true, readerFailure: true },
  { protocolEnd: true, readerFailure: false }
]) {
  const frames = await testCase(options);
  const terminals = frames.filter(frame => frame.phase === "assistant-complete");
  assert.equal(terminals.length, 1, "completion must be emitted once even if clone fails after terminal");
  assert.equal(terminals[0].text, "Hello");
  assert.equal(terminals[0].completion_hint, true);
  assert.notEqual(terminals[0].terminal_evidence_source, "stream-eof");
}
const broken = await testCase({ readerFailure: true });
assert.equal(broken.filter(frame => frame.phase === "assistant-complete").length, 0,
  "truncated streams without successful terminal evidence must not be treated as complete");
const errorFrame = broken.find(frame => frame.phase === "error");
assert.ok(errorFrame, "a failed clone reader must emit bounded error evidence");
assert.equal(errorFrame.error_name, "Error");
assert.equal(errorFrame.failure_stage, "read");
assert.equal(errorFrame.error, "network-observer-read-Error");
assert.ok(!JSON.stringify(broken).includes("simulated-clone-reader-failure"),
  "native page exception strings may contain private response or user data");
const noMarkerEof = await testCase();
assert.equal(noMarkerEof.filter(frame => frame.phase === "assistant-complete").length, 0,
  "SSE transport EOF without a model terminal signal is not successful");
assert.ok(noMarkerEof.some(frame => frame.phase === "done" && frame.completion_hint === false));
console.log("Early SSE proof survives clone reader error; a truncated stream is not completed");

const rejected = await testCase({ httpStatus: 403 });
const rejectedResponse = rejected.find(frame => frame.phase === "response");
assert.equal(rejectedResponse?.status, 403);
assert.equal(rejectedResponse?.ok, false);
assert.equal(rejectedResponse?.event_stream, false,
  "an upstream 403 must be observed as a rejection, never as successful SSE acceptance");
console.log("Request-bound upstream HTTP rejection status remains observable");

for (const mode of ["inherited", "undefined", "cleared", "replaced"]) {
  const inherited = new AbortController();
  const replacement = new AbortController();
  const input = new Request("https://chatgpt.com/backend-api/f/conversation", {
    method: "POST",
    signal: inherited.signal,
  });
  const init = mode === "inherited" ? undefined : {
    signal: mode === "cleared" ? null : mode === "replaced" ? replacement.signal : undefined,
  };
  const frames = await testCase({
    protocolEnd: true, readerFailure: true, fetchInput: input, fetchInit: init,
    onNativeFetch(inputArg, initArg) {
      assert.equal(inputArg, input);
      assert.equal(initArg, init);
      inherited.abort();
    },
  });
  const error = frames.find(f => f.phase === "error");
  const inheritedSignalWasUsed = mode === "inherited" || mode === "undefined";
  assert.equal(error?.native_signal_abort_observed, inheritedSignalWasUsed, mode);
  assert.equal(error?.clone_reader_failure_kind, inheritedSignalWasUsed
    ? "page-fetch-signal-aborted" : "clone-reader-without-native-abort", mode);
  assert.equal(frames.some(f => f.phase === "done"), false,
    "neither a marker nor AbortSignal classification is transport EOF");
}

let reads = 0;
const accessThrowsAfterNativeFetch = { get signal() {
  if (++reads > 1) throw new Error("diagnostic-only getter failure");
  return null;
}};
const postFetchGetterError = await testCase({
  fetchInput: new Request("https://chatgpt.com/backend-api/f/conversation", { method: "POST" }),
  fetchInit: accessThrowsAfterNativeFetch, readerFailure: true,
  onNativeFetch(_input, init) { assert.equal(init.signal, null); },
});
assert.ok(postFetchGetterError.some(f => f.phase === "error"),
  "post-Fetch diagnostic property errors must not reject the native response");
console.log("Fetch AbortSignal evidence respects inheritance and explicit overrides");
