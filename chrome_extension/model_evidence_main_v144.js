(() => {
  const KEY = "__CHAT2API_MODEL_EVIDENCE_MAIN_V144__";
  if (globalThis[KEY]) {
    globalThis[KEY].publishReadyMarker?.();
    return;
  }

  const SOURCE = "chat2api-model-evidence-v144";
  const AUTHORITY_SOURCE = "chat2api-model-authority-v144";
  const MAX_DEPTH = 14;
  const MAX_BUFFER = 16 * 1024 * 1024;
  const aliases = Object.freeze({
    "gpt-5.6-sol-wm": "gpt-5.6-sol",
    "gpt-5.6-terra-wm": "gpt-5.6-terra",
    "gpt-5.6-luna-wm": "gpt-5.6-luna",
    "gpt-5.5-wm": "gpt-5.5",
    "gpt-5-5-instant": "gpt-5.5",
    "gpt-5-5-thinking": "gpt-5.5",
    "gpt-5-6-thinking": "gpt-5.6-sol",
    "gpt-5-6": "gpt-5.6-sol",
    "gpt-6-astra-wm": "gpt-6-astra",
    "gpt-6-sol-wm": "gpt-6-sol",
    "gpt-6-luna-wm": "gpt-6-luna",
  });
  const servedKeys = new Set(["used_model", "used_model_slug", "resolved_model", "resolved_model_slug", "served_model", "served_model_slug"]);
  const defaultKeys = new Set(["default_model", "default_model_slug"]);
  const reasoningKeys = new Set(["reasoning_effort", "reasoningeffort", "reasoning_level", "reasoninglevel", "thinking_level", "thinkinglevel", "thinking_effort"]);
  const skippedKeys = new Set(["content", "parts", "text", "prompt", "input", "output_text", "arguments"]);
  const state = { version: 144, authority: null, sequence: 0, requests: 0, rewrites: 0, evidence: 0 };
  globalThis[KEY] = state;


  const nativeFetch = globalThis.fetch?.bind(globalThis);
  if (typeof nativeFetch !== "function") return;

  function canonicalKey(value) { return String(value || "").trim().toLowerCase().replace(/[-.]/g, "_"); }
  function normalizeModel(value) {
    const model = String(value || "").trim().toLowerCase();
    if (!/^[a-z0-9._:-]{1,128}$/.test(model)) return null;
    // "auto"/"default" denote page routing, not an actual upstream model.
    // The isolated bridge already rejects these non-concrete model IDs.
    if (model === "auto" || model === "default" || model === "chatgpt-web") return null;
    if (model === "gpt-6-astra" || /^gpt-6-astra[.:_-]/.test(model)) return "gpt-6-astra";
    if (model === "gpt-6-sol" || /^gpt-6-sol[.:_-]/.test(model)) return "gpt-6-sol";
    return aliases[model] || model;
  }
  function normalizeReasoning(value) {
    const level = String(value || "").trim().toLowerCase().replace(/_/g, "-");
    if (["extra high", "extra-high", "xhigh"].includes(level)) return "extra-high";
    if (level === "extended") return "high";
    return ["low", "medium", "high"].includes(level) ? level : null;
  }
  function post(detail) {
    try { globalThis.postMessage({ source: SOURCE, revision: 144, sequence: ++state.sequence, ...detail }, "*"); } catch (_) {}
  }
  function conversationRequest(input, init) {
    try {
      const method = String(init?.method || input?.method || "GET").toUpperCase();
      const rawUrl = typeof input === "string" ? input : input?.url || "";
      const url = new URL(rawUrl, location.href);
      return method === "POST" && ["chatgpt.com", "www.chatgpt.com", "chat.openai.com"].includes(url.hostname)
        && ["/backend-api/conversation", "/backend-api/f/conversation"].includes(url.pathname);
    } catch (_) { return false; }
  }
  function select(candidates) {
    if (!candidates.length) return { value: null, conflict: false, field: null };
    const score = Math.max(...candidates.map(row => row.score));
    const best = candidates.filter(row => row.score === score);
    const values = [...new Set(best.map(row => row.value))];
    if (values.length !== 1) return { value: null, conflict: true, field: null };
    const row = best[best.length - 1];
    return { value: row.value, conflict: false, field: row.field };
  }
  function inspectObjects(values) {
    const models = [], defaults = [], reasoning = [];
    function walk(value, path = [], depth = 0) {
      if (depth > MAX_DEPTH || value == null || typeof value !== "object") return;
      if (Array.isArray(value)) { value.forEach((child, index) => walk(child, [...path, String(index)], depth + 1)); return; }
      for (const [rawKey, child] of Object.entries(value)) {
        const key = canonicalKey(rawKey), field = [...path, rawKey].join(".");
        if (servedKeys.has(key) && typeof child === "string") {
          const model = normalizeModel(child); if (model) models.push({ value: model, score: 150, field });
        } else if (defaultKeys.has(key) && typeof child === "string") {
          const model = normalizeModel(child); if (model) defaults.push({ value: model, score: 110, field });
        }
        if (reasoningKeys.has(key) && typeof child === "string") {
          const level = normalizeReasoning(child); if (level) reasoning.push({ value: level, score: 115, field });
        }
        if (!skippedKeys.has(key)) walk(child, [...path, rawKey], depth + 1);
      }
    }
    values.forEach(value => walk(value));
    const served = select(models), fallback = select(defaults), think = select(reasoning);
    return {
      served_model: served.value,
      default_model: fallback.value,
      reasoning: think.value,
      // Profile defaults have no authority to confirm or reject a served model.
      model_conflict: served.conflict,
      default_model_conflict: fallback.conflict,
      reasoning_conflict: think.conflict,
      model_field: served.field,
      default_model_field: fallback.field,
      reasoning_field: think.field,
      evidence_source: "network_response_metadata",
    };
  }
  function parseEvent(raw) {
    const data = raw.split(/\r?\n/).filter(line => line.startsWith("data:"))
      .map(line => line.slice(5).trimStart()).join("\n").trim();
    if (!data || data === "[DONE]") return null;
    try { const value = JSON.parse(data); return value && typeof value === "object" ? value : null; } catch (_) { return null; }
  }
  function requestModel(payload) { return payload && typeof payload === "object" ? normalizeModel(payload.model) : null; }
  function rawModel(payload) {
    const value = String(payload?.model || "").trim().toLowerCase();
    return /^[a-z0-9._:-]{1,128}$/.test(value) ? value : null;
  }

  async function bodyText(input, init) {
    // fetch(Request, {body: Blob/Uint8Array/...}) uses the INIT body, not
    // Request.body. The former observer read the old Request body, then
    // recorded a rewritten model even though fetch's init.body overrode it.
    // Never fall back to stale Request bytes when an explicit body is present.
    const hasOverride=init && Object.prototype.hasOwnProperty.call(init,"body")
      && init.body !== undefined;
    if (hasOverride) {
      const body=init.body;
      if (typeof body === "string") return body.length <= MAX_BUFFER ? body : "";
      try {
        if (typeof Blob !== "undefined" && body instanceof Blob) {
          return body.size <= MAX_BUFFER ? await body.text() : "";
        }
        if (typeof ArrayBuffer !== "undefined" && body instanceof ArrayBuffer) {
          return body.byteLength <= MAX_BUFFER ? new TextDecoder().decode(body) : "";
        }
        if (typeof ArrayBuffer !== "undefined" && ArrayBuffer.isView(body)) {
          return body.byteLength <= MAX_BUFFER
            ? new TextDecoder().decode(new Uint8Array(body.buffer,body.byteOffset,body.byteLength)) : "";
        }
      } catch (_) {}
      // Streams, FormData, null and unknown BodyInit types must remain
      // unverified; consuming them or claiming a different wire model is unsafe.
      return "";
    }
    try {
      if (input instanceof Request) {
        const copy=input.clone();
        const contentLength=Number(copy.headers?.get?.("content-length") || 0);
        if (contentLength > MAX_BUFFER) return "";
        const raw=await copy.text();
        return raw.length <= MAX_BUFFER ? raw : "";
      }
    } catch (_) {}
    return "";
  }
  async function applyAuthority(input, init, authority, streamId) {
    const raw = await bodyText(input, init);
    let payload = null;
    try { payload = raw ? JSON.parse(raw) : null; } catch (_) {}
    const before = requestModel(payload);
    const originalWire = rawModel(payload);
    if (authority?.default_page_route === true) {
      // Free default has no concrete picker. Keep ChatGPT's native network
      // model untouched; the logical API alias is NOT a served-model claim.
      post({phase:"request",stream_id:streamId,request_model:before,
        request_wire_model:rawModel(payload),
        original_request_model:before,authority,request_rewritten:false,
        authority_violation:false});
      return {input,init,requestModel:before,
        requestWireModel:rawModel(payload),authorityViolation:false,rewritten:false};
    }
    const target = normalizeModel(authority?.routed_model);
    const transport = String(authority?.transport_model || "").trim() || target;
    // A concrete model selected in the real ChatGPT picker may already
    // produce the exact matching native wire slug. Do not overwrite it with
    // a historical *-wm alias just because its spelling differs.
    // If the page actually sends another model, the server-owned transport
    // still rewrites it. The response resolved_model_slug remains the only
    // served-model proof, irrespective of either request-side decision.
    const nativeWireMatches = Boolean(target && originalWire && before === target);
    const chosenWire = nativeWireMatches ? originalWire : transport;
    let rewritten = false;
    let nextInput = input, nextInit = init;
    if (payload && typeof payload === "object" && !Array.isArray(payload) && target) {
      const beforeTransport = String(payload.model || "");
      if (normalizeModel(beforeTransport) !== target || beforeTransport !== chosenWire) {
        payload.model = chosenWire;
        const nextBody = JSON.stringify(payload);
        if (init && Object.prototype.hasOwnProperty.call(init,"body")
            && init.body != null) {
          // The init BodyInit always takes priority over input Request.body.
          // Put the rewrite into init itself, including Blob/typed-array
          // overrides, so fetch cannot silently send the original model.
          // Replacing Blob/bytes with a JS string otherwise silently changes
          // Fetch's inferred Content-Type to text/plain;charset=UTF-8.
          // Preserve effective Request/RequestInit headers, and synthesize a
          // JSON type only where the original binary BodyInit supplied none.
          // This is a ChatGPT /conversation JSON endpoint, not arbitrary
          // upload rewriting. Never drop Authorization or other headers.
          try {
            const headers = new Headers(init.headers !== undefined ? init.headers
              : input instanceof Request ? input.headers : undefined);
            if (!headers.has("content-type")) {
              const originalType = typeof Blob !== "undefined"
                && init.body instanceof Blob ? init.body.type : "";
              headers.set("content-type", originalType || "application/json");
            }
            nextInit = { ...init, headers, body: nextBody };
            rewritten = true;
          } catch (_) {
            // Invalid inherited headers must not cause a false-success
            // request_wire_model diagnostic; leave the original fetch intact.
          }
        } else if (input instanceof Request) {
          try {
            nextInput = new Request(input, { body: nextBody });
            nextInit = init;
            rewritten = true;
          } catch (_) {}
        }
      }
    }
    // Only describe the bytes actually handed to fetch(). A failed Request
    // reconstruction must not claim that the wire model was rewritten.
    const actualWire = rewritten ? rawModel(payload) : originalWire;
    const after = normalizeModel(actualWire);
    const violation = Boolean(target && after && after !== target);
    const pageNativeWireRespected = Boolean(nativeWireMatches && !rewritten &&
      originalWire === actualWire);
    if (rewritten) state.rewrites += 1;
    post({ phase: "request", stream_id: streamId,
      request_model: after, request_wire_model: actualWire,
      original_request_model: before, original_wire_model: originalWire,
      page_native_wire_respected: pageNativeWireRespected,
      authority, request_rewritten: rewritten,
      authority_violation: violation });
    return { input: nextInput, init: nextInit, requestModel: after,
      requestWireModel: actualWire, authorityViolation: violation, rewritten };
  }

  function observeResponse(response, streamId, requestInfo) {
    let clone;
    try { clone = response.clone(); }
    catch (_) {
      // The page's native fetch still owns this response. Tell the isolated
      // bridge that this stream cannot be observed so it can release the
      // request-scoped model authority rather than leave it active forever.
      post({ phase: "unavailable", stream_id: streamId });
      return;
    }
    const responseOk = clone.ok === true
      && Number(clone.status) >= 200 && Number(clone.status) < 300;
    const headerModel = responseOk
      ? ["x-openai-model", "openai-model", "x-gpt-model", "x-model"]
          .map(name => normalizeModel(clone.headers?.get?.(name))).find(Boolean) || null
      : null;
    post({ phase: "response", stream_id: streamId, status: Number(clone.status || 0), ok: Boolean(clone.ok),
      request_model: requestInfo.requestModel, request_wire_model: requestInfo.requestWireModel,
      request_rewritten: requestInfo.rewritten, authority_violation: requestInfo.authorityViolation, header_model: headerModel });
    const reader = clone.body?.getReader?.();
    if (!reader) {
      // Header-only / non-streaming responses have no clone reader to emit
      // native EOF. Complete the evidence lifecycle explicitly.
      post({ phase: "done", stream_id: streamId, bytes: 0, observation_limit_hit: false });
      return;
    }
    const decoder = new TextDecoder("utf-8");
    let buffer = "", bytes = 0, lastFingerprint = "";
    // SSE replies can contain thousands of events. Rewalking the full
    // `objects` history after EACH event caused O(N²) parsing and retained
    // all prior payload objects in the page's main world. Track only the
    // strongest bounded model/default/reasoning facts seen so far.
    const evidenceState=inspectObjects([]);
    function mergeNext(object) {
      const next=inspectObjects([object]);
      for (const [valueKey,fieldKey,conflictKey] of [
        ["served_model","model_field","model_conflict"],
        ["default_model","default_model_field","default_model_conflict"],
        ["reasoning","reasoning_field","reasoning_conflict"],
      ]) {
        if (evidenceState[conflictKey] || next[conflictKey]
            || (evidenceState[valueKey] && next[valueKey]
                && evidenceState[valueKey] !== next[valueKey])) {
          evidenceState[valueKey]=null;
          evidenceState[fieldKey]=null;
          evidenceState[conflictKey]=true;
        } else if (next[valueKey]) {
          evidenceState[valueKey]=next[valueKey];
          evidenceState[fieldKey]=next[fieldKey];
        }
      }
    }
    const emitEvidence = terminal => {
      const evidence = {...evidenceState};
      // A resolved-model-looking field in an HTTP error body is not proof
      // that the upstream served that model. Keep the request/response status
      // explicit and suppress all served-model claims for non-2xx responses.
      if (!responseOk) {
        evidence.served_model = null;
        evidence.model_field = null;
        evidence.model_conflict = false;
      }
      if (headerModel) {
        if (evidence.served_model && evidence.served_model !== headerModel) {
          evidence.served_model = null; evidence.model_conflict = true; evidence.model_field = null;
        } else if (!evidence.model_conflict) {
          evidence.served_model = headerModel; evidence.model_field = "response-header";
        }
      }
      const fingerprint = JSON.stringify(evidence);
      if (!terminal && fingerprint === lastFingerprint) return;
      lastFingerprint = fingerprint;
      state.evidence += 1;
      post({ phase: "evidence", stream_id: streamId, terminal: Boolean(terminal),
        response_ok: responseOk, response_status: Number(clone.status || 0),
        request_model: requestInfo.requestModel, request_wire_model: requestInfo.requestWireModel,
        request_rewritten: requestInfo.rewritten, authority_violation: requestInfo.authorityViolation, ...evidence });
    };
    (async () => {
      let nativeEof = false;
      let evidenceLimit = false;
      try {
        while (true) {
          const { value, done } = await reader.read();
          if (done) { nativeEof = true; break; }
          bytes += value?.byteLength || 0;
          if (bytes > MAX_BUFFER) {
            evidenceLimit = true;
            break;
          }
          buffer += decoder.decode(value, { stream: true });
          const blocks = buffer.split(/\r?\n\r?\n/); buffer = blocks.pop() || "";
          for (const block of blocks) {
            const parsed = parseEvent(block);
            if (parsed) { mergeNext(parsed); emitEvidence(false); }
          }
        }
        if (nativeEof) {
          buffer += decoder.decode();
          if (buffer.trim()) {
            const parsed = parseEvent(buffer);
            if (parsed) mergeNext(parsed);
          }
        }
        // A 16-MB observation limit is NOT an upstream EOF and cannot be
        // published as another completed/verified stream terminal.
        emitEvidence(nativeEof);
        post({ phase: nativeEof ? "done" : "limit", stream_id: streamId,
          bytes, observation_limit_hit: evidenceLimit });
      } catch (error) {
        // Preserve model facts already observed, without treating a failed
        // clone reader as the ChatGPT application's completion.
        emitEvidence(false);
        post({ phase: "error", stream_id: streamId, bytes,
          error: String(error?.message || error) });
      } finally {
        if (!nativeEof) {
          // v333: response.clone() tees the REAL ChatGPT SSE. Leaving this
          // bounded evidence branch unread after 16MB makes the tee buffer
          // the rest of a long reply indefinitely, raising memory and
          // backpressure. Cancel ONLY this clone's branch, NEVER the page's
          // original response or its AbortSignal.
          //
          // Do NOT await the tee branch's cancel Promise: per Streams spec
          // it may stay pending until the *other* (native page) branch ends.
          try {
            const cancellation = reader.cancel();
            cancellation?.catch?.(() => {});
          } catch (_) { /* evidence is best-effort */ }
        }
        try { reader.releaseLock(); } catch (_) {}
      }
    })();
  }

  globalThis.addEventListener("message", event => {
    if (event.source !== globalThis) return;
    const detail = event.data;
    if (!detail || detail.source !== AUTHORITY_SOURCE) return;
    if (detail.authority && typeof detail.authority === "object") {
      state.authority = { ...detail.authority, request_id: detail.request_id || null };
      return;
    }
    if (detail.terminal === true) {
      // A delayed terminal from an older request must not clear the authority
      // installed by a newer request in the same ChatGPT page.
      const activeRequestId = String(state.authority?.request_id || "");
      if (activeRequestId && activeRequestId === String(detail.request_id || "")) {
        state.authority = null;
      }
      return;
    }
    // A newly admitted request without a concrete model authority explicitly
    // clears any previous rewrite rule.
    state.authority = null;
  });

  globalThis.fetch = async function chat2apiModelEvidenceFetch(input, init) {
    if (!conversationRequest(input, init)) return nativeFetch(input, init);
    state.requests += 1;
    const streamId = `model-${Date.now().toString(36)}-${state.requests.toString(36)}`;
    const authority = state.authority;
    const requestInfo = await applyAuthority(input, init, authority, streamId);
    let response;
    try { response = await nativeFetch(requestInfo.input, requestInfo.init); }
    catch (error) { post({ phase: "error", stream_id: streamId, request_model: requestInfo.requestModel, error: String(error?.message || error) }); throw error; }
    observeResponse(response, streamId, requestInfo);
    return response;
  };
  // document_start can precede the document element. Publish only after
  // installation, and republish on hot injection without installing hooks twice.
  function publishReadyMarker() {
    const root = document.documentElement;
    if (!root) return false;
    try {
    root.setAttribute("data-chat2api-model-evidence-main-v144", "144");
      return true;
    } catch (_) { return false; }
  }
  state.publishReadyMarker = publishReadyMarker;
  if (!publishReadyMarker()) document.addEventListener?.("DOMContentLoaded", publishReadyMarker, {once: true});
})();
