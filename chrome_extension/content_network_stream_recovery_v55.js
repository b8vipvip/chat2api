(() => {
  const KEY = "__CHAT2API_NETWORK_STREAM_RECOVERY_V55__";
  if (globalThis[KEY]) return;

  const SOURCE = "chat2api-network-stream-v55";
  const REQUEST_KEY = "__CHAT2API_REQUEST_CONTENT_V5__";
  const REQUEST_V6_KEY = "__CHAT2API_REQUEST_CONTENT_V6__";
  const streams = new Map();
  const state = {
    version: 57,
    owner: "network-stream-evidence-v57",
    streams,
    snapshots: 0,
    diagnostics: 0,
    terminal_hints: 0,
  };
  globalThis[KEY] = state;

  function activeRequest() {
    // v6 alone owns the current response. The legacy v5 active may carry
    // the same requestId yet point to a different object after an overlap.
    const v6 = globalThis[REQUEST_V6_KEY];
    return v6 ? (v6.active || null) : (globalThis[REQUEST_KEY]?.active || null);
  }

  function requestIdentity() {
    const active = activeRequest();
    if (active?.requestId && !active.cancelled) return String(active.requestId);
    return "";
  }

  async function emit(event) {
    try {
      const result = await chrome.runtime.sendMessage({ type: "chat2api.event", event });
      return result?.ok !== false;
    } catch (_) {
      return false;
    }
  }

  function binding(streamId, create = false) {
    const key = String(streamId || "");
    if (!key) return null;
    let row = streams.get(key) || null;
    if (!row && create) {
      const requestId = requestIdentity();
      if (!requestId) return null;
      row = { requestId, streamId: key, lastText: "", lastTextSequence: 0, responseSeen: false, eventStream: false, status: null, chunks: 0, bytes: 0 };
      streams.set(key, row);
    }
    return row;
  }

  function compatibleAdvance(current, candidate) {
    const before = String(current || "");
    const next = String(candidate || "");
    if (!next || next === before) return false;
    if (!before) return true;
    return next.startsWith(before) || before.startsWith(next) ? next.length > before.length : false;
  }

  function recordEvidence(row, text, { authoritative = false, sequence = 0 } = {}) {
    const value = String(text || "");
    if (!value) return false;
    const nextSequence = Number(sequence || 0);
    if (nextSequence && nextSequence <= Number(row.lastTextSequence || 0)
        && value !== row.lastText) return false;
    // The JSON Patch assembler can replace already rendered content, including
    // shortening it. The old prefix-only filter permanently lost such edits.
    // Accept a rewrite ONLY from a newer authoritative snapshot of this exact
    // stream, never from stale/metadata/unrelated assistant candidates.
    const replacement = authoritative && nextSequence > Number(row.lastTextSequence || 0);
    if (row.lastText && !compatibleAdvance(row.lastText, value) && !replacement) return false;
    if (value === row.lastText) return false;
    row.lastText = value;
    row.lastTextSequence = Math.max(Number(row.lastTextSequence || 0), nextSequence);
    const active = activeRequest();
    if (String(active?.requestId || "") === row.requestId
        && (!active.networkStreamResponseId
          || active.networkStreamResponseId === row.streamId)) {
      active.networkObservedText = value;
      active.networkObservedAt = Date.now();
    }
    return true;
  }

  function recordTerminalEvidence(row, detail) {
    const active = activeRequest();
    if (String(active?.requestId || "") !== row.requestId || active?.cancelled
        || (active.networkStreamResponseId
          && active.networkStreamResponseId !== row.streamId)) return;
    const text = String(row.lastText || detail?.text || "");
    if (!text) return;
    active.networkTerminalText = text;
    active.networkTerminalAt = Date.now();
    active.networkTerminalEvidenceSource = String(detail?.terminal_evidence_source || "stream-eof").slice(0, 80);
    active.networkTerminalStreamId = row.streamId;
    active.networkTerminalSequence = Number(detail?.sequence || 0);
    active.networkTerminalChunks = Number(detail?.chunks ?? row.chunks ?? 0);
    active.networkTerminalBytes = Number(detail?.bytes ?? row.bytes ?? 0);
  }

  function recordTransportOutcome(row, phase, detail) {
    // The main-world network observer supplies facts, never finalizes a request.
    // An assistant-end-turn / protocol-complete hint is provisional: ChatGPT
    // may still stream tools, patches, or subsequent rich output. Only a clean
    // EOF of the same stream with the verified assistant terminal can promote
    // this hint into an actionable completion proof for request-v6.
    const active = activeRequest();
    if (String(active?.requestId || "") !== row.requestId || active.cancelled
        || (active.networkStreamResponseId
          && active.networkStreamResponseId !== row.streamId)) return;
    // A late error on an older parallel/tool stream cannot erase a newer,
    // already verified clean EOF for this same request.
    if (phase === "error" && Number(active.networkTerminalTransportDoneAt || 0) > 0
        && String(active.networkTerminalTransportStreamId || "") !== row.streamId) return;
    if (phase === "done" && row.terminalSeen && detail.completion_hint === true) {
      active.networkStreamEndedWithoutTerminalAt = 0;
      active.networkTerminalTransportDoneAt = Date.now();
      active.networkTerminalTransportStreamId = row.streamId;
      active.networkTerminalTransportErrorAt = 0;
      active.networkTerminalTransportErrorReason = "";
    } else {
      active.networkTerminalTransportErrorAt = Date.now();
      active.networkTerminalTransportErrorReason =
        String(detail.error || (phase === "done" ? "missing-verified-assistant-terminal" : "stream-reader-failed")).slice(0, 240);
    }
  }

  function sanitizeParserFirstContentPatch(value) {
    if (!value || typeof value !== "object" ||
        !["append","add","replace","remove","other"].includes(value.op) ||
        !["message-first-part","content-part","content-text","output-text","message-content"].includes(value.path_kind) ||
        !["assistant","user","system","tool","developer","unknown"].includes(value.root_role) ||
        !Number.isInteger(value.snapshot_chars_before) || value.snapshot_chars_before < 0 || value.snapshot_chars_before > 32000 ||
        !Number.isInteger(value.fallback_chars_before) || value.fallback_chars_before < 0 || value.fallback_chars_before > 32000 ||
        typeof value.direct_seed_present !== "boolean" || typeof value.explicit_message_id_match !== "boolean" ||
        (value.explicit_message_id_match && !value.direct_seed_present)) return null;
    const safe={op:value.op,path_kind:value.path_kind,snapshot_chars_before:value.snapshot_chars_before,
      fallback_chars_before:value.fallback_chars_before,direct_seed_present:value.direct_seed_present,
      explicit_message_id_match:value.explicit_message_id_match,root_role:value.root_role};
    const root=value.direct_root_candidate_v1;
    if (root && typeof root === "object" &&
        ["message","v-message","value-message","message-self","nested-or-other"].includes(root.kind) &&
        typeof root.id_present === "boolean" && typeof root.eligible === "boolean" &&
        typeof root.rebound === "boolean" && (!root.eligible || root.id_present) &&
        (!root.rebound || root.eligible)) {
      safe.direct_root_candidate_v1={kind:root.kind,id_present:root.id_present,
        eligible:root.eligible,rebound:root.rebound};
      if (["none","ambiguous-envelope","patch-present","multiple-direct","message-identity",
          "message-status","message-terminal","message-channel","message-recipient","message-parts","message-body",
          "outer-counter","outer-shape","inner-shape","outer-identity","inner-identity"].includes(root.blocked_by) &&
          typeof root.counter_present === "boolean" && (root.blocked_by==="none")===root.eligible) {
        safe.direct_root_candidate_v1.blocked_by=root.blocked_by;
        safe.direct_root_candidate_v1.counter_present=root.counter_present;
      }
    }
    return safe;
  }

  async function diagnostics(row, detail) {
    const active = activeRequest();
    const currentStream = active?.requestId === row.requestId
      && active.networkStreamResponseId === row.streamId;
    const phase = String(detail.phase || "");
    const parserState = detail.parser_post_marker_state;
    const firstContentPatch = currentStream && phase === "terminal-hint"
      ? sanitizeParserFirstContentPatch(detail.parser_first_content_patch_v1) : null;
    state.diagnostics += 1;
    await emit({
      type: "chat.diagnostics",
      request_id: row.requestId,
      diagnostics: {
        network_stream_observer: "conversation-fetch-v55",
        network_response_recovery: "evidence-only-v57",
        network_stream_phase: String(detail.phase || ""),
        network_stream_id: row.streamId,
        network_stream_stale_relative_to_request: Boolean(active?.networkStreamResponseId
          && active.networkStreamResponseId !== row.streamId),
        network_stream_sequence: Number(detail.sequence || 0),
        network_stream_chunks: Number(detail.chunks ?? row.chunks ?? 0),
        network_stream_bytes: Number(detail.bytes ?? row.bytes ?? 0),
        network_stream_http_status: row.status,
        network_stream_event_stream: row.eventStream,
        network_recovered_assistant_chars: String(row.lastText || "").length,
        network_terminal_authority: "request-v6",
        network_evidence_active_owner: globalThis[REQUEST_V6_KEY] ? "request-v6" : "legacy-v5",
        network_legacy_active_conflict: Boolean(globalThis[REQUEST_V6_KEY]?.active && globalThis[REQUEST_KEY]?.active && globalThis[REQUEST_V6_KEY].active !== globalThis[REQUEST_KEY].active),
        network_stream_error: String(detail.phase || "") === "error" ? String(detail.error || "stream-reader-failed").slice(0, 240) : null,
        network_stream_failure_stage: String(detail.failure_stage || "").slice(0, 32),
        network_stream_error_name: String(detail.error_name || "").slice(0, 50),
        network_stream_abort_signal: detail.signal_aborted === true,
        network_stream_native_signal_initially_aborted: detail.native_signal_initially_aborted === true,
        network_stream_native_signal_abort_observed: detail.native_signal_abort_observed === true,
        network_stream_native_signal_abort_after_ms:
          Number.isFinite(detail.native_signal_abort_after_ms)
            ? Number(detail.native_signal_abort_after_ms) : null,
        // Content-free page-lifecycle attribution from MAIN world. These
        // cannot change v6's sole completion/error decision; they only show
        // whether the actual page navigation/hidden state coincided with its
        // ORIGINAL Fetch AbortSignal, not whether a clone was cancelled.
        network_stream_native_pagehide_during_stream:
          detail.native_pagehide_during_stream === true,
        network_stream_native_pagehide_before_abort:
          detail.native_pagehide_before_abort === true,
        network_stream_native_pagehide_persisted:
          detail.native_pagehide_persisted === true,
        network_stream_native_visibility_hidden_during_stream:
          detail.native_visibility_hidden_during_stream === true,
        network_stream_native_visibility_at_start:
          ["visible","hidden","prerender","unknown"]
            .includes(detail.native_visibility_at_stream_start)
            ? detail.native_visibility_at_stream_start : "unknown",
        network_stream_native_visibility_hidden_at_abort:
          detail.native_visibility_hidden_at_abort === true,
        network_stream_native_abort_visibility:
          ["visible","hidden","prerender","unknown","unobserved"]
            .includes(detail.native_signal_abort_visibility)
            ? detail.native_signal_abort_visibility : "unknown",
        network_stream_native_abort_reason_kind:
          ["AbortError","TimeoutError","NetworkError","NotAllowedError",
            "other","unknown","not-aborted"]
            .includes(detail.native_signal_abort_reason_kind)
            ? detail.native_signal_abort_reason_kind : "unknown",
        network_stream_terminal_marker_abort_order:
          ["no-native-abort","no-marker-observed","marker-observed-after-abort",
            "marker-observed-before-abort"].includes(detail.terminal_marker_abort_order)
            ? detail.terminal_marker_abort_order : null,
        ...(currentStream && phase === "error" && detail.completion_hint === true &&
          detail.terminal_marker_abort_order === "marker-observed-before-abort" &&
          ["lt-50ms","50-249ms","250-999ms","1-4s","5s-or-more"]
            .includes(detail.marker_to_native_abort_bucket_v1) ? {
          network_stream_marker_to_native_abort_bucket_v1: detail.marker_to_native_abort_bucket_v1,
        } : {}),
        // Stale responses must not set or clear the current stream's hint.
        ...(currentStream && /^(?:response|error)$/.test(phase) ? {
          network_stream_parser_post_marker_state: phase === "error" &&
            ["no-marker","snapshot","buffered-data","snapshot-and-buffered-data",
              "no-snapshot-or-buffered-data"].includes(parserState) ? parserState : null,
        } : {}),
        network_stream_clone_last_chunk_age_ms:
          Number.isFinite(detail.clone_last_chunk_age_ms)
            ? Number(detail.clone_last_chunk_age_ms) : null,
        network_stream_reader_failure_kind:
          String(detail.clone_reader_failure_kind || "").slice(0, 60),
        network_stream_response_body_used: detail.response_body_used === true,
        network_stream_response_body_locked: detail.response_body_locked === true,
        network_stream_parser_assistant_role_seen: detail.assistant_role_seen === true,
        // An upstream end_turn / [DONE] marker is provisional until THIS stream
        // has ended cleanly. An aborted clone can carry a marker without
        // transport EOF, as seen in real 600s/900s timeout diagnostics.
        // Diagnostic only: exact bounded parser provenance at this stream's
        // terminal marker. This is not a new terminal/identity authority.
        ...(currentStream && phase === "terminal-hint" &&
          ["assistant-message","json-patch","assistant-content-patch","assistant-delta","assistant-identity-delta"]
            .includes(detail.parser_snapshot_source) ? {
          network_stream_marker_parser_snapshot_source_v1: detail.parser_snapshot_source,
        } : {}),
        ...(firstContentPatch ? {
          network_stream_first_content_patch_v1: firstContentPatch,
        } : {}),
        network_stream_terminal_marker_seen: detail.completion_hint === true,
        network_stream_terminal_proof: Boolean(
          active?.networkTerminalTransportDoneAt &&
          active.networkTerminalTransportStreamId === row.streamId &&
          !active.networkTerminalTransportErrorAt
        ),
        generation_progress: `${row.streamId}:${Number(detail.sequence || 0)}:${Number(detail.bytes ?? row.bytes ?? 0)}`,
        generating_observed: !/^(?:done|error)(?:$|-)/.test(String(detail.phase || "")),
      },
    });
  }

  async function snapshot(row, detail) {
    const text = String(detail.text || "");
    if (!text) return;
    const accepted = recordEvidence(row, text, {
      authoritative: String(detail.parser_source || "") === "json-patch",
      sequence: Number(detail.sequence || 0),
    });
    if (!accepted) return;
    if (row.terminalSeen) {
      // A verified end-turn can precede a final rich-text replacement.
      // Keep the stream bound through EOF so later revisions update this
      // request's terminal payload instead of becoming orphan snapshots.
      recordTerminalEvidence(row, {
        sequence: Number(detail.sequence || 0),
        terminal_evidence_source: row.terminalEvidenceSource || "assistant-end-turn-patch",
      });
    }
    // v227: Network is an evidence observer ONLY. Previously this emitted a
    // chat.snapshot directly to Broker; request-v6 then emitted the same
    // assistant bytes again as chat.delta, duplicating many short answers.
    // recordEvidence already refreshed active.networkObservedText. Only the
    // request-v6 controller may emit user-visible text or a terminal event.
    state.snapshots += 1;
  }

  async function terminalHint(row, detail) {
    const text = String(detail.text || row.lastText || "");
    if (text) {
      // The terminal frame is verified by the upstream parser; it is newer
      // than snapshots previously observed for this same stream.
      recordEvidence(row, text, {
        authoritative: detail.completion_hint === true,
        sequence: Number(detail.sequence || 0),
      });
    }
    row.terminalSeen = true;
    row.terminalEvidenceSource = String(detail.terminal_evidence_source || "assistant-end-turn-patch");
    recordTerminalEvidence(row, detail);
    state.terminal_hints += 1;
    await diagnostics(row, { ...detail, phase: "terminal-hint" });
    // Do not delete the stream yet: authoritative body patches may follow an
    // early end-turn proof. Only a final done/error frame detaches the stream.
    // The network observer never emits chat.completed; request-v6 owns it.
  }

  async function onNetwork(detail) {
    const phase = String(detail?.phase || "");
    const row = binding(detail?.stream_id, phase === "response");
    if (!row) return;
    if (phase === "response") {
      const active = activeRequest();
      const activeRequestMatch = active?.requestId === row.requestId;
      const status = Number(detail.status || 0);
      if (activeRequestMatch && detail.event_stream === true && status >= 200 && status < 300) {
        active.networkStreamSeen = true;
        // A successful request-owned SSE response proves acceptance, not completion.
        const previous = String(active.networkStreamResponseId || "");
        if (previous && previous !== row.streamId) {
          // DOM recovery compares request-local network text before declaring
          // a complete reply. Do not carry text from the replaced stream into
          // the empty window before this stream has delivered its first bytes.
          active.networkObservedText = "";
          active.networkObservedAt = 0;
          active.networkStreamEndedWithoutTerminalAt = 0;
          active.networkUnverifiedStreamId = "";
          active.networkTerminalTransportErrorAt = 0;
          active.networkTerminalTransportErrorReason = "";
          active.networkTerminalTransportDoneAt = 0;
          active.networkTerminalTransportStreamId = "";
          active.networkTerminalAt = 0;
          active.networkTerminalText = "";
          active.networkTerminalStreamId = "";
        }
        active.networkStreamResponseAt = Date.now();
        active.networkStreamResponseStatus = status;
        active.networkStreamResponseId = row.streamId;
      } else if (activeRequestMatch && status >= 400 && status < 500) {
        // Keep request-scoped upstream rejection separate from successful SSE
        // acceptance. Do not copy response bodies, which may contain private data.
        active.networkUpstreamResponseAt = Date.now();
        active.networkUpstreamResponseStatus = status;
        active.networkUpstreamResponseId = row.streamId;
      }
      row.responseSeen = true;
      row.status = Number(detail.status || 0) || null;
      row.eventStream = detail.event_stream === true;
      await diagnostics(row, detail);
      return;
    }
    if (phase === "chunk") {
      row.chunks = Number(detail.chunks || row.chunks || 0);
      row.bytes = Number(detail.bytes || row.bytes || 0);
      if (row.chunks === 1 || row.chunks % 4 === 0) await diagnostics(row, detail);
      return;
    }
    if (phase === "assistant-snapshot") {
      await snapshot(row, detail);
      return;
    }
    if (phase === "assistant-complete") {
      if (detail.completion_hint === true) await terminalHint(row, detail);
      else await diagnostics(row, { ...detail, phase: "unverified-terminal-ignored" });
      return;
    }
    if (phase === "done") {
      row.chunks = Number(detail.chunks || row.chunks || 0);
      row.bytes = Number(detail.bytes || row.bytes || 0);
      // v228: Accept a verified protocol completion in the EOF frame *before*
      // deciding transport outcome. Previously the order wrote a permanent
      // "missing-verified-assistant-terminal" error, then supplied the proof.
      // Never create terminal evidence from mere EOF: completion_hint is
      // emitted only after the main-world parser observed explicit proof.
      const eofProof = !row.terminalSeen && Boolean(row.lastText)
        && detail.completion_hint === true;
      if (eofProof) await terminalHint(row, {
        ...detail, text: row.lastText, terminal_evidence_source: "sse-eof-confirmed-explicit-marker",
      });
      recordTransportOutcome(row, phase, detail);
      if (row.terminalSeen) {
        await diagnostics(row, { ...detail,
          phase: eofProof ? "done-with-verified-eof-proof" : "done-after-terminal" });
      } else {
        const active = activeRequest();
        if (active?.requestId === row.requestId
            && (!active.networkStreamResponseId
              || active.networkStreamResponseId === row.streamId)) {
          active.networkStreamEndedWithoutTerminalAt = Date.now();
          active.networkUnverifiedStreamId = row.streamId;
        }
        await diagnostics(row, { ...detail, phase: "done-without-assistant-terminal" });
      }
      streams.delete(row.streamId);
      return;
    }
    if (phase === "error") {
      recordTransportOutcome(row, phase, detail);
      const active = activeRequest();
      // A stale clone reader may abort after a newer stream finished. Keep
      // the old error in diagnostics but do not re-mark this request unverified.
      const newerVerified = Number(active?.networkTerminalTransportDoneAt || 0) > 0
        && String(active?.networkTerminalTransportStreamId || "") !== row.streamId;
      if (active?.requestId === row.requestId && !newerVerified
          && (!active.networkStreamResponseId
            || active.networkStreamResponseId === row.streamId)) {
        active.networkStreamEndedWithoutTerminalAt = Date.now();
        active.networkUnverifiedStreamId = row.streamId;
      }
      await diagnostics(row, detail);
      streams.delete(row.streamId);
    }
  }

  globalThis.addEventListener("message", event => {
    if (event.source !== globalThis) return;
    const detail = event.data;
    if (!detail || detail.source !== SOURCE) return;
    onNetwork(detail).catch(() => {});
  });
})();
