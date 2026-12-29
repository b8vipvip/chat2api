(() => {
  const KEY = "__CHAT2API_NETWORK_STREAM_MAIN_V55__";
  if (globalThis[KEY]) {
    globalThis[KEY].publishReadyMarker?.();
    return;
  }

  const SOURCE = "chat2api-network-stream-v55";
  const CHANNEL = "conversation-fetch-v55";
  const PARSER_REVISION = 63;
  const decoderFactory = () => new TextDecoder("utf-8");
  const state = {
    version: 55,
    parser_revision: PARSER_REVISION,
    streams: 0,
    snapshots: 0,
    completions: 0,
    parse_errors: 0,
  };
  globalThis[KEY] = state;


  const nativeFetch = globalThis.fetch?.bind(globalThis);
  if (typeof nativeFetch !== "function") return;

  function post(detail) {
    try {
      globalThis.postMessage({ source: SOURCE, parser_revision: PARSER_REVISION, ...detail }, "*");
    } catch (_) {}
  }

  function conversationRequest(input, init) {
    try {
      const method = String(init?.method || input?.method || "GET").toUpperCase();
      const rawUrl = typeof input === "string" ? input : (input?.url || "");
      const url = new URL(rawUrl, location.href);
      return method === "POST"
        && ["chatgpt.com", "www.chatgpt.com", "chat.openai.com"].includes(url.hostname)
        && url.pathname === "/backend-api/f/conversation";
    } catch (_) {
      return false;
    }
  }

  function contentType(response) {
    try { return String(response.headers?.get?.("content-type") || "").toLowerCase(); }
    catch (_) { return ""; }
  }

  function primitiveText(value) {
    if (typeof value === "string") return value;
    if (!value || typeof value !== "object") return "";
    if (typeof value.text === "string") return value.text;
    if (typeof value.value === "string") return value.value;
    if (typeof value.result === "string") return value.result;
    if (typeof value.delta === "string") return value.delta;
    if (typeof value.content === "string") return value.content;
    return "";
  }

  function textFromContent(content, depth = 0) {
    if (depth > 8 || content == null) return "";
    if (typeof content === "string") return content;
    if (Array.isArray(content)) return content.map(value => textFromContent(value, depth + 1)).join("");
    if (typeof content !== "object") return "";

    const direct = primitiveText(content);
    if (direct) return direct;

    for (const key of ["parts", "content", "items", "blocks", "segments"]) {
      const value = content[key];
      if (Array.isArray(value)) {
        const text = value.map(item => textFromContent(item, depth + 1)).join("");
        if (text) return text;
      } else if (value && typeof value === "object") {
        const text = textFromContent(value, depth + 1);
        if (text) return text;
      }
    }
    return "";
  }

  function messageRole(message) {
    if (!message || typeof message !== "object") return "";
    return String(
      message.author?.role
      || message.author_role
      || message.role
      || message.message?.author?.role
      || message.message?.role
      || ""
    ).toLowerCase();
  }

  function assistantText(message) {
    if (!message || typeof message !== "object") return "";
    const role = messageRole(message);
    if (role !== "assistant") return "";
    return textFromContent(message.content)
      || textFromContent(message.message?.content)
      || primitiveText(message)
      || primitiveText(message.message);
  }

  function containsAssistantRole(node, depth = 0) {
    if (depth > 12 || node == null) return false;
    if (Array.isArray(node)) return node.some(value => containsAssistantRole(value, depth + 1));
    if (typeof node !== "object") return false;
    if (messageRole(node) === "assistant") return true;
    return Object.values(node).some(value => containsAssistantRole(value, depth + 1));
  }

  function collectAssistantTexts(node, output = [], depth = 0) {
    if (depth > 14 || node == null) return output;
    if (Array.isArray(node)) {
      for (const value of node) collectAssistantTexts(value, output, depth + 1);
      return output;
    }
    if (typeof node !== "object") return output;
    const direct = assistantText(node);
    // Once this node is an authoritative assistant message, its nested metadata
    // (citations, sources, reference cards, etc.) must never compete as a second
    // assistant answer. The parent content is the response body we own.
    if (direct) {
      output.push(direct);
      return output;
    }
    for (const value of Object.values(node)) collectAssistantTexts(value, output, depth + 1);
    return output;
  }

  function pointerParts(pointer) {
    if (pointer == null || pointer === "") return [];
    if (typeof pointer !== "string" || !pointer.startsWith("/")) return null;
    return pointer.slice(1).split("/").map(part => part.replace(/~1/g, "/").replace(/~0/g, "~"));
  }

  function assignPatch(rootBox, patch) {
    const pointer = patch?.p !== undefined ? patch.p : patch?.path;
    const parts = pointerParts(pointer);
    if (!parts) return false;
    const op = String(patch?.o || patch?.op || "replace").toLowerCase();
    const value = patch?.v !== undefined ? patch.v : patch?.value;
    if (!parts.length) {
      if (op === "append" && typeof rootBox.value === "string") {
        rootBox.value += String(value ?? "");
      } else if (op === "append" && Array.isArray(rootBox.value)) {
        rootBox.value.push(value);
      } else if (op === "remove") {
        rootBox.value = null;
      } else {
        rootBox.value = value;
      }
      return true;
    }
    if (!rootBox.value || typeof rootBox.value !== "object") rootBox.value = {};
    let cursor = rootBox.value;
    for (let index = 0; index < parts.length - 1; index += 1) {
      const key = parts[index];
      const nextKey = parts[index + 1];
      if (cursor[key] == null || typeof cursor[key] !== "object") {
        cursor[key] = /^\d+$/.test(nextKey) ? [] : {};
      }
      cursor = cursor[key];
    }
    const key = parts[parts.length - 1];
    if (op === "append") {
      if (typeof cursor[key] === "string") cursor[key] += String(value ?? "");
      else if (Array.isArray(cursor[key])) cursor[key].push(value);
      else if (cursor[key] == null) cursor[key] = value;
      else if (typeof value === "string") cursor[key] = String(cursor[key] ?? "") + value;
      else return false;
    } else if (op === "remove") {
      if (Array.isArray(cursor) && /^\d+$/.test(key)) cursor.splice(Number(key), 1);
      else delete cursor[key];
    } else if (Array.isArray(cursor) && key === "-") {
      cursor.push(value);
    } else {
      cursor[key] = value;
    }
    return true;
  }

  function patchCandidates(node, output = [], depth = 0) {
    if (depth > 10 || node == null) return output;
    if (Array.isArray(node)) {
      for (const value of node) patchCandidates(value, output, depth + 1);
      return output;
    }
    if (typeof node !== "object") return output;
    const pointer = node.p !== undefined ? node.p : node.path;
    if (
      typeof pointer === "string"
      && (Object.prototype.hasOwnProperty.call(node, "v") || Object.prototype.hasOwnProperty.call(node, "value"))
      && (node.o || node.op)
    ) output.push(node);
    for (const value of Object.values(node)) patchCandidates(value, output, depth + 1);
    return output;
  }

  function eventType(node) {
    if (!node || typeof node !== "object") return "";
    return String(node.type || node.event || node.kind || node.status || "").toLowerCase();
  }

  function completionHint(node, depth = 0) {
    if (depth > 12 || node == null) return false;
    if (Array.isArray(node)) return node.some(value => completionHint(value, depth + 1));
    if (typeof node !== "object") return false;
    const type = eventType(node);
    if (
      type === "finished_successfully"
      || type === "completed"
      || type === "message_end"
      || type === "message_stream_complete"
      || type === "message_stream_completed"
      || type === "assistant_message_end"
      || type === "assistant_message_complete"
      || type === "response.completed"
      || type === "conversation.item.done"
      || type === "done"
    ) return true;
    if (node.finished_successfully === true || node.is_completion === true || node.end_turn === true) return true;
    return Object.values(node).some(value => completionHint(value, depth + 1));
  }

  function assistantDeltaText(payload, assistantRoleSeen) {
    if (!assistantRoleSeen || !payload || typeof payload !== "object") return "";
    const type = eventType(payload);
    const recognized = [
      "text_delta",
      "message_delta",
      "assistant_delta",
      "assistant_message_delta",
      "content_delta",
      "response.output_text.delta",
      "conversation.item.delta",
    ].includes(type);
    if (!recognized) return "";
    return primitiveText(payload.delta)
      || primitiveText(payload.text)
      || primitiveText(payload.content)
      || primitiveText(payload.value)
      || primitiveText(payload);
  }

  function patchTouchesAssistantContent(patch) {
    const pointer = String(patch?.p !== undefined ? patch.p : patch?.path || "").toLowerCase();
    return pointer.includes("/message/content/")
      || pointer.includes("/content/parts/")
      || pointer.endsWith("/content/text")
      || pointer.endsWith("/output_text");
  }

  function streamParser(streamId, onTerminalObserved) {
    let buffer = "";
    let sequence = 0;
    let latestText = "";
    let patchRoot = { value: null };
    let sawDone = false;
    let assistantRoleSeen = false;
    let fallbackText = "";
    let directDeltaSeed = null;
    let firstContentPatchShape = null;
    let directRootEvidence = null;
    let latestParserSource = "";
    const exactMessageId = value => typeof value === "string"
      && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value);
    let terminalPosted = false;
    let terminalSequence = 0;
    let authoritativePatchSeen = false;

    // A verified SSE completion must not wait for response.clone() EOF.
    // Chrome can reject the clone reader after delivering the final SSE frame.
    // request-v6 remains the only owner of the outward terminal response.
    function publishExplicitTerminal(source) {
      if (terminalPosted || !assistantRoleSeen || !latestText) return;
      terminalPosted = true;
      onTerminalObserved?.();
      state.completions += 1;
      terminalSequence = ++sequence;
      post({
        channel: CHANNEL,
        phase: "assistant-complete",
        stream_id: streamId,
        sequence: terminalSequence,
        text: latestText,
        chars: latestText.length,
        completion_hint: true,
        terminal_evidence_source: source,
        parser_snapshot_source: latestParserSource,
        ...(firstContentPatchShape ? {parser_first_content_patch_v1:firstContentPatchShape} : {}),
      });
    }

    function assistantMessageFinished(root) {
      const message = root?.message || root?.value?.message || root;
      return messageRole(message) === "assistant"
        && String(message.status || "").toLowerCase() === "finished_successfully"
        && message.end_turn === true;
    }

    function explicitStreamEnd(payload) {
      const type = eventType(payload);
      return [
        "message_stream_complete", "message_stream_completed",
        "assistant_message_complete", "response.completed",
        "conversation.item.done", "done",
      ].includes(type);
    }

    function snapshotAdvances(current, candidate, source) {
      if (!candidate || candidate === current) return false;
      // The reconstructed JSON Patch message is the canonical assistant
      // body. A genuine upstream replace may shorten even a prefix-compatible
      // previous value; rejecting it retained corrupted bridge fragments.
      if (source === "json-patch") return true;
      if (!current) return true;
      // Streaming text is monotonic in the normal path. A later direct/message
      // candidate may be a citation/source card, and must not shrink a longer
      // answer already recovered from the same response. JSON patch state is
      // authoritative and may legitimately replace text with a shorter edit.
      if (candidate.startsWith(current)) return true;
      if (candidate.length >= current.length) return true;
      return source === "json-patch" && !current.startsWith(candidate);
    }

    function emitSnapshot(text, source) {
      const normalized = String(text || "");
      // Once a correlated assistant JSON Patch has been reconstructed,
      // fallback text/deltas and nested message cards are observational only.
      // None may overwrite the authoritative message body.
      if (authoritativePatchSeen && source !== "json-patch") return;
      if (!snapshotAdvances(latestText, normalized, source)) return;
      latestText = normalized;
      latestParserSource = source;
      if (source === "json-patch") authoritativePatchSeen = true;
      state.snapshots += 1;
      post({
        channel: CHANNEL,
        phase: "assistant-snapshot",
        stream_id: streamId,
        sequence: ++sequence,
        text: normalized,
        chars: normalized.length,
        parser_source: source,
      });
    }

    function updateFallbackFromPatch(patch) {
      if (!assistantRoleSeen || !patchTouchesAssistantContent(patch)) return;
      const op = String(patch?.o || patch?.op || "replace").toLowerCase();
      const value = patch?.v !== undefined ? patch.v : patch?.value;
      const text = textFromContent(value) || primitiveText(value);
      if (!text) return;
      if (op === "append") fallbackText += text;
      else fallbackText = text;
      // Wait until every operation in this payload updates patchRoot; an
      // individual patch fragment is not a complete assistant snapshot.
    }

    function inspectDirectAssistantEnvelope(payload, direct, patches) {
      const top = payload?.message;
      const wrapped = payload?.v?.message;
      const valueMessage = payload?.value?.message;
      const candidate = top || wrapped || valueMessage || (messageRole(payload) === "assistant" ? payload : null);
      const kind = top ? "message" : wrapped ? "v-message" : valueMessage ? "value-message"
        : candidate === payload ? "message-self" : "nested-or-other";
      const envelope = top && !wrapped && !valueMessage ? payload
        : wrapped && !top && !valueMessage ? payload.v : null;
      const message = envelope?.message;
      const allowedOuter = new Set(["message","v","type","event","kind","status","message_id","conversation_id","error","c"]);
      const allowedInner = new Set(["message","type","event","kind","status","message_id","conversation_id","error"]);
      const sameExplicitId = (container) => !Object.prototype.hasOwnProperty.call(container,"message_id")
        || (exactMessageId(container.message_id) && container.message_id === message.id);
      const counterPresent = Boolean(payload && Object.prototype.hasOwnProperty.call(payload,"c"));
      // A bounded outer transport counter is permitted only on the explicit
      // v-message envelope. It neither supplies identity nor changes proof.
      // Record only the first failed eligibility category; never its value.
      let blockedBy="none";
      if (!envelope) blockedBy="ambiguous-envelope";
      else if (patches.length !== 0) blockedBy="patch-present";
      else if (direct.length !== 1) blockedBy="multiple-direct";
      else if (message?.author?.role !== "assistant" || !exactMessageId(message.id)) blockedBy="message-identity";
      else if (message.status !== "in_progress") blockedBy="message-status";
      else if (message.end_turn === true) blockedBy="message-terminal";
      else if (message.channel != null && message.channel !== "final") blockedBy="message-channel";
      else if (message.recipient != null && message.recipient !== "all") blockedBy="message-recipient";
      else if (!Array.isArray(message.content?.parts) || message.content.parts.length !== 1 ||
               typeof message.content.parts[0] !== "string") blockedBy="message-parts";
      else if (message.content.parts[0] !== direct[0]) blockedBy="message-body";
      else if (counterPresent && (kind !== "v-message" || !Number.isSafeInteger(payload.c) ||
               payload.c < 0 || payload.c > 2147483647)) blockedBy="outer-counter";
      else if (!Object.keys(payload).every(key=>allowedOuter.has(key))) blockedBy="outer-shape";
      else if (!Object.keys(envelope).every(key=>allowedInner.has(key))) blockedBy="inner-shape";
      else if (!sameExplicitId(payload)) blockedBy="outer-identity";
      else if (!sameExplicitId(envelope)) blockedBy="inner-identity";
      const eligible=blockedBy==="none";
      return {envelope:eligible ? envelope : null,
        evidence:{kind,id_present:messageRole(candidate)==="assistant" && exactMessageId(candidate?.id),
          eligible,rebound:false,blocked_by:blockedBy,counter_present:counterPresent}};
    }

    function inspectPayload(payload) {
      if (containsAssistantRole(payload)) assistantRoleSeen = true;

      const direct = collectAssistantTexts(payload, []);
      const patches = patchCandidates(payload, []);
      if (direct.length) {
        assistantRoleSeen = true;
        if (patchRoot.value == null) {
          try { patchRoot.value = structuredClone(payload); }
          catch (_) { patchRoot.value = payload; }
        }
        const before = latestText;
        emitSnapshot(direct[direct.length - 1], "assistant-message");
        // Production first-part append evidence showed a still-system root
        // after a direct assistant prefix. Rebase only on a complete, exact
        // assistant identity envelope replacing that non-authoritative system
        // document. Do not splice an unidentified patch or clear an already
        // authoritative assistant JSON Patch. EOF/terminal gates are untouched.
        if (!authoritativePatchSeen && !firstContentPatchShape &&
            messageRole(patchRoot.value?.message || patchRoot.value) === "system") {
          const candidate = inspectDirectAssistantEnvelope(payload,direct,patches);
          if (!directRootEvidence) directRootEvidence = candidate.evidence;
          if (candidate.envelope && latestText === direct[0]) {
            try {
              patchRoot.value = structuredClone(candidate.envelope);
              directRootEvidence = {...candidate.evidence,rebound:true};
            } catch (_) {} // Leave the previous root unchanged on failure.
          }
        }
        // A direct assistant body followed by addressed text deltas is one
        // stream, not a new empty answer. Seed only an exact assistant
        // message identity; anonymous or unrelated deltas retain the
        // existing conservative fallback. A JSON Patch still owns rewrites.
        const message = payload?.message;
        const sameBody = direct.length === 1 && message?.author?.role === "assistant"
          && exactMessageId(message.id) && assistantText(message) === direct[0]
          && latestText === direct[0];
        if (!authoritativePatchSeen && sameBody
            && ((!before && !fallbackText) || directDeltaSeed?.id === message.id)) {
          directDeltaSeed = {id: message.id, text: latestText};
        } else {
          directDeltaSeed = null;
        }
      }

      let patched = false;
      for (const patch of patches) {
        if (containsAssistantRole(patch?.v) || containsAssistantRole(patch?.value)) assistantRoleSeen = true;
        // Content-free first-operation evidence explains fallback prefix loss
        // without exposing the raw pointer, body, message ID or event data.
        // It is never consulted by snapshot or terminal decisions.
        if (!firstContentPatchShape && assistantRoleSeen && patchTouchesAssistantContent(patch)) {
          const pointer = String(patch?.p !== undefined ? patch.p : patch?.path || "").toLowerCase();
          const op = String(patch?.o || patch?.op || "replace").toLowerCase();
          const role = messageRole(patchRoot.value?.message || patchRoot.value);
          firstContentPatchShape = {
            op: ["append","add","replace","remove"].includes(op) ? op : "other",
            path_kind: pointer === "/message/content/parts/0" ? "message-first-part"
              : pointer.includes("/content/parts/") ? "content-part"
              : pointer.endsWith("/content/text") ? "content-text"
              : pointer.endsWith("/output_text") ? "output-text" : "message-content",
            snapshot_chars_before: Math.min(32000,latestText.length),
            fallback_chars_before: Math.min(32000,fallbackText.length),
            direct_seed_present: Boolean(directDeltaSeed),
            explicit_message_id_match: Boolean(directDeltaSeed && exactMessageId(payload?.message_id)
              && payload.message_id === directDeltaSeed.id),
            root_role: ["assistant","user","system","tool","developer"].includes(role) ? role : "unknown",
            ...(directRootEvidence ? {direct_root_candidate_v1:directRootEvidence} : {}),
          };
        }
        patched = assignPatch(patchRoot, patch) || patched;
        updateFallbackFromPatch(patch);
      }
      if (patched) {
        directDeltaSeed = null;
        if (containsAssistantRole(patchRoot.value)) assistantRoleSeen = true;
        const recovered = collectAssistantTexts(patchRoot.value, []);
        if (recovered.length) emitSnapshot(recovered[recovered.length - 1], "json-patch");
        else if (fallbackText && !authoritativePatchSeen) emitSnapshot(fallbackText, "assistant-content-patch");
      }

      const delta = assistantDeltaText(payload, assistantRoleSeen);
      if (delta) {
        if (!authoritativePatchSeen && directDeltaSeed && !direct.length
            && exactMessageId(payload.message_id) && payload.message_id === directDeltaSeed.id) {
          directDeltaSeed.text += delta;
          emitSnapshot(directDeltaSeed.text, "assistant-identity-delta");
        } else {
          directDeltaSeed = null;
          fallbackText += delta;
          emitSnapshot(fallbackText, "assistant-delta");
        }
      }

      if (completionHint(payload)) sawDone = true;
      if (explicitStreamEnd(payload)) publishExplicitTerminal("sse-protocol-complete");
      else if (patched && assistantMessageFinished(patchRoot.value)) {
        publishExplicitTerminal("assistant-end-turn-patch");
      }
    }

    function processEvent(raw) {
      const lines = raw.split(/\r?\n/);
      const dataLines = lines
        .filter(line => line.startsWith("data:"))
        .map(line => line.slice(5).replace(/^ /, ""));
      if (!dataLines.length) return;
      const data = dataLines.join("\n").trim();
      if (!data) return;
      if (data === "[DONE]") {
        sawDone = true;
        publishExplicitTerminal("sse-done-marker");
        return;
      }
      try {
        const payload = JSON.parse(data);
        // The protocol begins with a JSON string such as "v1". It is a version
        // marker, not a parse error and not assistant content.
        if (typeof payload === "string") return;
        inspectPayload(payload);
      } catch (_) {
        state.parse_errors += 1;
      }
    }

    return {
      push(text) {
        buffer += text;
        const blocks = buffer.split(/\r?\n\r?\n/);
        buffer = blocks.pop() || "";
        for (const block of blocks) processEvent(block);
      },
      peek() {
        // Read-only diagnostics. A parser snapshot never owns HTTP completion.
        // The remainder may be any SSE data, not necessarily the assistant's
        // tail. Never decode it as a full event or include its contents.
        const bufferedData = /(?:^|\n)data:/.test(buffer);
        const newerSnapshot = sequence > terminalSequence;
        const postMarkerState = !terminalPosted ? "no-marker"
          : newerSnapshot && bufferedData ? "snapshot-and-buffered-data"
          : newerSnapshot ? "snapshot"
          : bufferedData ? "buffered-data" : "no-snapshot-or-buffered-data";
        return { assistant_chars: latestText.length, assistant_role_seen: assistantRoleSeen,
          completion_hint: terminalPosted, sequence, postMarkerState };
      },
      finish() {
        if (buffer.trim()) processEvent(buffer);
        if (!latestText && fallbackText) emitSnapshot(fallbackText, "assistant-fallback");
        // EOF alone is transport termination, not proof of a finished answer.
        // The only assistant-complete frames are published when an explicit
        // DONE/protocol-complete/end_turn proof was observed before EOF.
        // A generic nested "completed" status is not necessarily the final assistant turn.
        // Only an explicitly published terminal may authorize request completion.
        return { latestText, sawDone: terminalPosted, sequence, assistantRoleSeen };
      },
    };
  }

  async function observeConversation(response, streamId, signal = null) {
    const type = contentType(response);
    const eventStream = response.ok && type.includes("text/event-stream");
    post({
      channel: CHANNEL, phase: "response", stream_id: streamId,
      status: Number(response.status || 0), ok: Boolean(response.ok),
      event_stream: eventStream, content_type: type.slice(0, 120),
    });
    if (!eventStream || !response.body) return;

    // Do not expose prompt text, URL, cookies, headers or stack traces.
    // An aborted clone is evidence-reader failure, NOT a model terminal.
    function fail(stage, error, extra = {}) {
      const exceptionName=String(error?.name || "Error");
      const safeName=["AbortError","TimeoutError","TypeError","NetworkError",
        "SyntaxError","RangeError","Error"].includes(exceptionName)
        ?exceptionName:"OtherError";
      // Main-world browser exception messages may include page/user content.
      // The byte/phase evidence is enough to identify the broken clone;
      // keep only a bounded classification, never its raw error.message.
      post({
        channel: CHANNEL, phase: "error", stream_id: streamId,
        failure_stage: stage,
        error_name: safeName,
        error: "network-observer-" + stage + "-" + safeName,
        signal_aborted: signal?.aborted === true,
        response_body_used: response?.bodyUsed === true,
        response_body_locked: response?.body?.locked === true,
        native_signal_initially_aborted: signalInitiallyAborted,
        native_signal_abort_observed: Boolean(nativeSignalAbortAt || signal?.aborted),
        native_signal_abort_after_ms: nativeSignalAbortAt
          ? Math.max(0, nativeSignalAbortAt - observerStartedAt) : null,
        // B req_b738: an ORIGINAL ChatGPT page fetch signal aborted at
        // 2015ms, but no evidence linked that event to page navigation.
        // These are strictly read-only enum/boolean lifecycle observations,
        // never proof of the party that triggered AbortController.abort().
        native_signal_abort_reason_kind: abortReasonKind,
        native_signal_abort_visibility: abortVisibility,
        // A Worker may start observing a page that is *already* hidden.
        // The old v313 flag counted only later visibilitychange events and
        // falsely reported "not hidden during stream" alongside
        // native_signal_abort_visibility=hidden (Nov 10 A/B/C logs).
        native_visibility_at_stream_start: initialVisibility,
        native_visibility_hidden_at_abort: abortVisibility === "hidden",
        native_pagehide_during_stream: Boolean(
          pagehideAt && pagehideAt >= observerStartedAt),
        native_pagehide_before_abort: Boolean(
          pagehideAt && nativeSignalAbortAt && pagehideAt <= nativeSignalAbortAt),
        native_pagehide_persisted: pagehidePersisted,
        native_visibility_hidden_during_stream: Boolean(
          visibilityHiddenAt && visibilityHiddenAt >= observerStartedAt),
        // Order of observation, not proof of why the page signal aborted.
        terminal_marker_abort_order: !(nativeSignalAbortAt || signal?.aborted)
          ? "no-native-abort" : markerSawAbortedSignal === null
            ? "no-marker-observed" : markerSawAbortedSignal
              ? "marker-observed-after-abort" : "marker-observed-before-abort",
        marker_to_native_abort_bucket_v1: markerToNativeAbortBucket(),
        clone_last_chunk_age_ms: lastChunkAt ? Date.now() - lastChunkAt : null,
        clone_reader_failure_kind: signal?.aborted || nativeSignalAbortAt
          ? "page-fetch-signal-aborted" : "clone-reader-without-native-abort",
        ...extra,
      });
    }
    // Distinguish a page-owned AbortController cancelling the original
    // ChatGPT fetch from a clone-only reader failure. The native page signal
    // is never replaced or overridden. We record timing and booleans only:
    // AbortSignal.reason may contain user/private data and must not be sent.
    const observerStartedAt = Date.now();
    const signalInitiallyAborted = signal?.aborted === true;
    let nativeSignalAbortAt = signalInitiallyAborted ? observerStartedAt : 0;
    let markerSawAbortedSignal = null;
    let markerMonotonic = null, abortMonotonic = null;
    const monotonicNow=()=>{
      const now=globalThis.performance?.now?.();
      return Number.isFinite(now) ? now : null;
    };
    // This is a content-free interval between two observations, never
    // transport finality or identification of the caller that aborted.
    const markerToNativeAbortBucket=()=>{
      if (markerSawAbortedSignal !== false || markerMonotonic === null ||
          abortMonotonic === null || abortMonotonic < markerMonotonic) return null;
      const gap=abortMonotonic-markerMonotonic;
      return gap<50 ? "lt-50ms" : gap<250 ? "50-249ms" : gap<1000 ? "250-999ms"
        : gap<5000 ? "1-4s" : "5s-or-more";
    };
    let pagehideAt=0, pagehidePersisted=false, visibilityHiddenAt=0;
    // Never send AbortSignal.reason itself: it can include arbitrary page
    // contents. Only allow well-known exception kinds, with an explicit
    // "other" bucket and no arbitrary strings or URLs.
    const abortReason=()=>{
      try {
        if (!signal?.aborted) return "not-aborted";
        const name=String(signal.reason?.name || "");
        return ["AbortError","TimeoutError","NetworkError","NotAllowedError"]
          .includes(name) ? name : "other";
      } catch (_) { return "unknown"; }
    };
    const pageVisibility=()=>{
      try {
        const state=String(document.visibilityState || "");
        return ["visible","hidden","prerender"].includes(state) ? state : "unknown";
      } catch (_) { return "unknown"; }
    };
    const initialVisibility = pageVisibility();
    if (initialVisibility === "hidden") visibilityHiddenAt = observerStartedAt;
    let abortVisibility=signalInitiallyAborted ? initialVisibility : "unobserved";
    let abortReasonKind=signalInitiallyAborted ? abortReason() : "not-aborted";
    const onNativeAbort=()=>{
      nativeSignalAbortAt ||= Date.now();
      abortMonotonic ??= monotonicNow();
      abortVisibility=pageVisibility();
      abortReasonKind=abortReason();
    };
    const onPagehide=evt=>{
      pagehideAt ||= Date.now();
      pagehidePersisted=evt?.persisted===true;
    };
    const onVisibilitychange=()=>{
      if(pageVisibility()==="hidden")visibilityHiddenAt ||= Date.now();
    };
    const removeLifecycle=()=>{
      try { signal?.removeEventListener?.("abort",onNativeAbort); } catch (_) {}
      try { globalThis.removeEventListener?.("pagehide",onPagehide); } catch (_) {}
      try { document.removeEventListener?.("visibilitychange",onVisibilitychange); } catch (_) {}
    };
    try { signal?.addEventListener?.("abort", onNativeAbort, {once:true}); } catch (_) {}
    try { globalThis.addEventListener?.("pagehide",onPagehide); } catch (_) {}
    try { document.addEventListener?.("visibilitychange",onVisibilitychange); } catch (_) {}
    let lastChunkAt = 0;
    let clone;
    try {
      clone = response.clone();
    } catch (error) {
      fail("clone", error);
      removeLifecycle();
      return;
    }
    let reader;
    try {
      reader = clone?.body?.getReader?.() || null;
      if (!reader) throw new Error("cloned-response-reader-unavailable");
    } catch (error) {
      fail("get-reader", error);
      removeLifecycle();
      return;
    }
    const decoder = decoderFactory();
    const parser = streamParser(streamId, () => {
      markerSawAbortedSignal = Boolean(nativeSignalAbortAt || signal?.aborted);
      markerMonotonic = monotonicNow();
    });
    let chunks = 0;
    let bytes = 0;
    let stage = "read";
    let nativeEof = false;
    try {
      while (true) {
        stage = "read";
        const result = await reader.read();
        if (result.done) { nativeEof = true; break; }
        const value = result.value;
        const byteLength = Number(value?.byteLength || value?.length || 0);
        chunks += 1;
        bytes += byteLength;
        lastChunkAt = Date.now();
        stage = "parse";
        parser.push(decoder.decode(value, { stream: true }));
        post({ channel: CHANNEL, phase: "chunk", stream_id: streamId,
          sequence: chunks, chunks, bytes });
      }
      stage = "eof-parse";
      parser.push(decoder.decode());
      const parsed = parser.finish();
      post({
        channel: CHANNEL, phase: "done", stream_id: streamId,
        sequence: Math.max(chunks, parsed.sequence || 0) + 1,
        chunks, bytes,
        assistant_chars: String(parsed.latestText || "").length,
        completion_hint: Boolean(parsed.sawDone),
        assistant_role_seen: Boolean(parsed.assistantRoleSeen),
      });
    } catch (error) {
      // A late clone abort can arrive after a genuine assistant end-turn.
      // Report both facts; never forge success from bytes or the abort itself.
      const evidence = parser.peek();
      fail(stage, error, {
        chunks, bytes, assistant_chars: evidence.assistant_chars,
        assistant_role_seen: evidence.assistant_role_seen,
        completion_hint: evidence.completion_hint,
        parser_post_marker_state: evidence.postMarkerState,
      });
    } finally {
      if (!nativeEof) {
        // A parser/observer failure is not necessarily the page's original
        // Fetch EOF. Abandoning a ReadableStream.tee() clone without cancel
        // can buffer an unbounded amount while the native ChatGPT branch
        // keeps streaming. Cancel ONLY the observer's branch.
        // Tee cancellation can remain pending until the native branch
        // ends; never await it or abort the original request.
        try {
          const cleanup = reader.cancel?.();
          cleanup?.catch?.(() => {});
        } catch (_) {}
      }
      try { reader.releaseLock(); } catch (_) {}
      removeLifecycle();
    }
  }

  globalThis.fetch = async function chat2apiConversationFetchV55(input, init) {
    const watched = conversationRequest(input, init);
    const response = await nativeFetch(input, init);
    if (!watched) return response;
    const streamId = `${Date.now().toString(36)}-${++state.streams}`;
    let signal = null;
    try {
      // Fetch inherits Request.signal only when RequestInit.signal is absent
      // or undefined. Explicit null deliberately clears the inherited signal.
      // A diagnostic property access must not reject the native response.
      const override = init?.signal;
      signal = override === undefined ? (input?.signal ?? null) : override;
    } catch (_) {}
    observeConversation(response, streamId, signal).catch(error => {
      // Last-resort observer failure is diagnostic-only and cannot cancel
      // the underlying ChatGPT fetch or complete the API request.
      // Page-controlled exception messages may contain response/DOM data.
      const rawName = String(error?.name || "Error");
      const errorName = /^(?:AbortError|TypeError|NetworkError|TimeoutError|Error)$/.test(rawName)
        ? rawName : "Error";
      post({channel: CHANNEL, phase: "error", stream_id: streamId,
        failure_stage: "observer", error_name: errorName,
        error: "network-observer-observer-" + errorName,
        signal_aborted: signal?.aborted === true});
    });
    return response;
  };
  // document_start can precede the document element. Publish only after
  // installation, and republish on hot injection without installing hooks twice.
  function publishReadyMarker() {
    const root = document.documentElement;
    if (!root) return false;
    try {
    root.setAttribute("data-chat2api-network-stream-main-v55", "55");
    root.setAttribute("data-chat2api-network-stream-parser", String(PARSER_REVISION));
      return true;
    } catch (_) { return false; }
  }
  state.publishReadyMarker = publishReadyMarker;
  if (!publishReadyMarker()) document.addEventListener?.("DOMContentLoaded", publishReadyMarker, {once: true});
})();