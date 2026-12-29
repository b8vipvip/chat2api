from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from urllib.parse import urlsplit

from .chat_tool_references_v1 import extract_tool_references, normalize_tool_references
from dataclasses import dataclass, field
from typing import Any


VOICE_WORKER_RESUME_GRACE_SECONDS = 45


@dataclass
class RequestState:
    request_id: str
    client_id: str
    # Exact WebSocket that received the initial dispatch. A reconnect for the
    # same client_id does not inherit an already-running request.
    dispatch_socket: Any | None = field(default=None, repr=False, compare=False)
    queue: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    final_future: asyncio.Future[str] | None = None
    text: str = ""
    created_mono: float = field(default_factory=time.perf_counter)
    # Server-side dispatch clocks only. A successful registry.send is not
    # proof that the Worker acknowledged or started the browser request.
    dispatch_socket_lock_wait_started_mono: float | None = None
    dispatch_socket_lock_acquired_mono: float | None = None
    dispatch_send_started_mono: float | None = None
    dispatch_send_completed_mono: float | None = None
    # Server timestamp of the authenticated Worker's request-v6 content ACK.
    # This is dispatch evidence only; it does not own request finality.
    worker_content_ack_mono: float | None = None
    # chat.started/image.started mark when response generation is first
    # observed. They are NOT browser/page startup events. Keep the old
    # browser_started_mono field as a compatibility alias for existing callers.
    response_started_mono: float | None = None
    browser_started_mono: float | None = None
    first_token_mono: float | None = None
    completed_mono: float | None = None
    terminal_event_type: str | None = None
    diagnostics: dict[str, Any] = field(default_factory=dict)
    # Mode 1 may expose bounded public citation cards in its Web Chat UI.
    mode1_web_chat: bool = False
    mode1_owner_key_id: str = ""
    references: list[dict[str, Any]] = field(default_factory=list)
    last_event_id: int = 0
    delivery_event_ids: list[int] = field(default_factory=list)
    delivery_terminal_event_id: int = 0
    # Stable Worker event IDs prevent a lost server ACK from applying the same
    # delta twice in Mode 2, where no persistent Web Chat journal is attached.
    worker_event_ids: set[str] = field(default_factory=set, repr=False)
    # Gate live input while a same-device reconnect proves its page-owned call.
    voice_worker_reconnected: asyncio.Event = field(default_factory=asyncio.Event, repr=False, compare=False)
    # Serialize Worker event publication with Voice lease rebinding so an old
    # socket cannot finish an in-flight publish after the replacement is accepted.
    worker_event_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)
    # Admin pause gates API event delivery without pretending to pause the
    # upstream ChatGPT generation. Events are retained in the Broker queue and
    # delivered in order when the operator resumes the request.
    delivery_paused: bool = False
    delivery_pause_started_mono: float | None = None
    delivery_paused_total_seconds: float = 0.0
    delivery_resumed: asyncio.Event = field(default_factory=asyncio.Event, repr=False, compare=False)
    pending_delivery_event: dict[str, Any] | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.delivery_resumed.set()

    def pause_delivery(self) -> bool:
        if self.delivery_paused or self.terminal_event_type is not None or self.completed_mono is not None:
            return False
        self.delivery_paused = True
        self.delivery_pause_started_mono = time.monotonic()
        self.delivery_resumed.clear()
        return True

    def resume_delivery(self) -> bool:
        if not self.delivery_paused:
            return False
        started = self.delivery_pause_started_mono
        if started is not None:
            self.delivery_paused_total_seconds += max(0.0, time.monotonic() - started)
        self.delivery_pause_started_mono = None
        self.delivery_paused = False
        self.diagnostics["admin_paused_total_seconds"] = round(self.delivery_paused_total_seconds, 3)
        self.delivery_resumed.set()
        return True

    def active_elapsed_seconds(self, started_mono: float) -> float:
        now = time.monotonic()
        paused = self.delivery_paused_total_seconds
        if self.delivery_paused and self.delivery_pause_started_mono is not None:
            paused += max(0.0, now - self.delivery_pause_started_mono)
        return max(0.0, now - float(started_mono) - paused)

    async def wait_until_resumed(self) -> None:
        while self.delivery_paused:
            await self.delivery_resumed.wait()

    async def next_event(self, timeout: float | None = None) -> dict[str, Any]:
        async def read_next() -> dict[str, Any]:
            while True:
                if self.delivery_paused:
                    await self.delivery_resumed.wait()
                    continue
                if self.pending_delivery_event is not None:
                    event = self.pending_delivery_event
                    self.pending_delivery_event = None
                    return event
                event = await self.queue.get()
                # Pause may race with queue.get(). Preserve the event locally
                # and wait for resume rather than leaking it downstream.
                if self.delivery_paused:
                    self.pending_delivery_event = event
                    continue
                return event

        if timeout is None:
            return await read_next()
        return await asyncio.wait_for(read_next(), timeout=max(0.001, float(timeout)))

    def owns_dispatch_socket(self, client_id: str, websocket: Any, current_socket: Any) -> bool:
        """Require the assigned Worker and exact original/current socket."""
        return bool(
            client_id
            and websocket is not None
            and self.client_id == str(client_id)
            and self.dispatch_socket is websocket
            and current_socket is websocket
        )

    def timings(self) -> dict[str, float | None]:
        end = self.completed_mono or time.monotonic()
        response_started = self.response_started_mono
        if response_started is None:
            response_started = self.browser_started_mono
        response_started_ms = (
            round((response_started - self.created_mono) * 1000, 1)
            if response_started is not None else None
        )
        return {
            "response_started_ms": response_started_ms,
            "browser_started_ms": response_started_ms,
            # Stage durations are for diagnostics, never Broker finality.
            # Missing/overlapping clocks return unknown, not a made-up zero.
            "request_admission_wait_ms": self.diagnostics.get("request_admission_wait_ms"),
            "server_dispatch_socket_lock_wait_ms": (
                round((self.dispatch_socket_lock_acquired_mono - self.dispatch_socket_lock_wait_started_mono) * 1000, 1)
                if self.dispatch_socket_lock_wait_started_mono is not None
                and self.dispatch_socket_lock_acquired_mono is not None
                and self.dispatch_socket_lock_acquired_mono >= self.dispatch_socket_lock_wait_started_mono else None
            ),
            "server_send_start_after_broker_ms": (
                round((self.dispatch_send_started_mono - self.created_mono) * 1000, 1)
                if self.dispatch_send_started_mono is not None
                and self.dispatch_send_started_mono >= self.created_mono else None
            ),
            "server_dispatch_send_ms": (
                round((self.dispatch_send_completed_mono - self.dispatch_send_started_mono) * 1000, 1)
                if self.dispatch_send_started_mono is not None
                and self.dispatch_send_completed_mono is not None
                and self.dispatch_send_completed_mono >= self.dispatch_send_started_mono else None
            ),
            "server_send_start_to_worker_content_ack_ms": (
                round((self.worker_content_ack_mono - self.dispatch_send_started_mono) * 1000, 1)
                if self.worker_content_ack_mono is not None
                and self.dispatch_send_started_mono is not None
                and self.worker_content_ack_mono >= self.dispatch_send_started_mono else None
            ),
            "server_send_to_worker_content_ack_ms": (
                round((self.worker_content_ack_mono - self.dispatch_send_completed_mono) * 1000, 1)
                if self.worker_content_ack_mono is not None
                and self.dispatch_send_completed_mono is not None
                and self.worker_content_ack_mono >= self.dispatch_send_completed_mono else None
            ),
            "worker_content_ack_to_response_started_ms": (
                round((response_started - self.worker_content_ack_mono) * 1000, 1)
                if response_started is not None
                and self.worker_content_ack_mono is not None
                and response_started >= self.worker_content_ack_mono else None
            ),
            # Deprecated compatibility alias: this is response start, not
            # Chrome/browser process startup.
            "worker_content_ack_to_browser_started_ms": (
                round((response_started - self.worker_content_ack_mono) * 1000, 1)
                if response_started is not None
                and self.worker_content_ack_mono is not None
                and response_started >= self.worker_content_ack_mono else None
            ),
            "server_send_to_response_started_ms": (
                round((response_started - self.dispatch_send_completed_mono) * 1000, 1)
                if response_started is not None
                and self.dispatch_send_completed_mono is not None
                and response_started >= self.dispatch_send_completed_mono else None
            ),
            "server_send_to_browser_started_ms": (
                round((response_started - self.dispatch_send_completed_mono) * 1000, 1)
                if response_started is not None
                and self.dispatch_send_completed_mono is not None
                and response_started >= self.dispatch_send_completed_mono else None
            ),
            "first_token_ms": round((self.first_token_mono - self.created_mono) * 1000, 1) if self.first_token_mono else None,
            "generation_ms": round((end - self.first_token_mono) * 1000, 1) if self.first_token_mono else None,
            "total_ms": round((end - self.created_mono) * 1000, 1),
            "model_selection_ms": self.diagnostics.get("model_selection_ms"),
            "state_detect_ms": self.diagnostics.get("state_detect_ms"),
            "tab_ready_ms": self.diagnostics.get("tab_ready_ms"),
            "routing_ms": self.diagnostics.get("routing_ms"),
            "attachment_prepare_ms": self.diagnostics.get("attachment_prepare_ms"),
        }


def _monotonic_text(current: str, candidate: str) -> tuple[str, str]:
    """Advance one accumulated assistant text only through prefix-compatible growth."""
    before = str(current or "")
    next_text = str(candidate or "")
    if not next_text or next_text == before:
        return before, "unchanged"
    if not before:
        return next_text, "initial"
    if next_text.startswith(before) and len(next_text) > len(before):
        return next_text, "prefix-extension"
    if before.startswith(next_text):
        return before, "stale-prefix"
    return before, "divergent-ignored"


def _terminal_text(accumulated: str, terminal: str) -> tuple[str, str]:
    """Only the controller's terminal event owns the final assistant body.

    Interim snapshots from DOM/SSE observers are progress evidence, not a second
    authority capable of overruling a shorter or rewritten completed response.
    """
    final = str(terminal or "")
    if final:
        return final, "terminal"
    return str(accumulated or ""), "accumulated"


_TERMINAL_PROVENANCE_NUMBERS = {
    "response_terminal_network_chars", "response_terminal_final_chars",
    "response_terminal_stable_ms", "network_stream_chunks", "network_stream_bytes",
    "network_stream_sequence", "terminal_integrity_initial_chars",
    "terminal_integrity_final_chars",
    "terminal_worker_send_attempt",
    # Explicitly bounded request-only native observer diagnostics. These
    # were sent by v638/v639 but discarded by the terminal allowlist, hiding
    # invalid-native-envelope and structural capture failures in request ZIPs.
    "native_capture_revision", "native_structural_max_children", "native_identity_candidate_count",
    "native_message_identity_candidate_count",
    "native_identity_verified_count",
    # Exact request-owned CodeMirror recovery evidence was emitted by v297
    # but dropped here; missing ZIP fields caused false stale-Worker diagnoses.
    "native_code_editor_state_candidates",
    "native_code_editor_state_resolved",
    "native_code_editor_captured",
    "native_editor_probe_scanned", "native_editor_probe_attachments",
    "native_editor_probe_visible_lines", "native_editor_probe_retries",
    "native_editor_react_fiber_hosts", "native_editor_react_candidate_count",
    "native_editor_react_anchor_count", "native_editor_react_recovered",
    "native_editor_react_hook_nodes", "native_editor_react_array_nodes",
    "native_editor_react_document_nodes",
    "native_canonical_code_integrated",
}
_TERMINAL_PROVENANCE_STRINGS = {
    "response_terminal_source", "network_terminal_evidence_source",
    "terminal_integrity_source",
    "terminal_worker_ack_type",
    "native_capture_failure", "native_transport_ack_error",
    "native_structural_failure",
    "native_reply_scope_binding", "native_reply_scope_phase",
    "native_message_identity_reason",
    "native_chatgpt_conversation_url",
    "native_code_editor_state_failure",
    "native_canonical_code_reason",
    "native_editor_prepared_reason",
}


def _terminal_provenance(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("diagnostics")
    if not isinstance(raw, dict):
        return {}
    result: dict[str, Any] = {}
    for key in _TERMINAL_PROVENANCE_NUMBERS:
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if (key.startswith("native_code_editor_")
                    or key == "native_canonical_code_integrated") and (
                type(value) is not int or not 0 <= value <= 8
            ):
                continue
            if key.startswith("native_editor_react_") and (
                type(value) is not int or not 0 <= value <= 32
            ):
                continue
            if key.startswith("native_editor_probe_") and (
                type(value) is not int
                or not 0 <= value <= (16 if key == "native_editor_probe_retries" else 4096)
            ):
                continue
            if key == "native_message_identity_candidate_count" and (
                type(value) is not int or not 0 <= value <= 32
            ):
                continue
            result[key] = value
    for key in _TERMINAL_PROVENANCE_STRINGS:
        value = raw.get(key)
        if isinstance(value, str):
            if key == "native_message_identity_reason" and value not in {
                "helper-unavailable", "preconditions", "no-new-assistant-id",
                "ambiguous-new-assistant-ids", "candidate-id-mismatch",
                "verified-native-message-id", "unknown",
            }:
                continue
            if key == "native_chatgpt_conversation_url":
                try:
                    p=urlsplit(value)
                    if (p.scheme != "https" or p.hostname not in
                        {"chatgpt.com", "www.chatgpt.com", "chat.openai.com"} or
                        p.port not in (None,443) or p.username or p.password or
                        p.query or p.fragment or not re.fullmatch(
                            r"/c/[A-Za-z0-9-]{12,90}/?",p.path)):
                        continue
                    result[key]="https://"+p.hostname+p.path
                except ValueError:continue
            else:
                result[key] = value[:100]
    for key in ("response_terminal_dom_reconciled", "terminal_integrity_upgraded",
                "native_chunk_complete", "native_final_capture_committed", "native_observer_loaded",
                "native_capture_attempted", "native_reply_scope_verified",
                "native_message_identity_bound", "native_message_id_scope_verified",
                "native_editor_probe_virtualized",
                "native_editor_prepared_ready"):
        if isinstance(raw.get(key), bool):
            result[key] = raw[key]
    # Request-v6 emits these *on every completed native request* but its
    # diagnostics were silently stripped by this terminal allowlist. Preserve
    # only finite gate enums and bounded counters; never forward arbitrary
    # Worker/page text, element markup, signed URLs or raw DOM as telemetry.
    allowed_reasons = {
        "verified", "unknown", "preconditions", "candidate-not-verifiable",
        "no-fresh-toolbar", "ambiguous-reply-scopes", "no-safe-reply-scope",
    }
    gate_reason = raw.get("native_scope_gate_reason")
    if isinstance(gate_reason, str) and gate_reason in allowed_reasons:
        result["native_scope_gate_reason"] = gate_reason
    gate_facts = raw.get("native_scope_gate_facts")
    if isinstance(gate_facts, dict):
        safe_facts: dict[str, Any] = {}
        fact_reason = gate_facts.get("reason")
        if isinstance(fact_reason, str) and fact_reason in allowed_reasons:
            safe_facts["reason"] = fact_reason
        phase = gate_facts.get("phase")
        if phase in ("terminal", "progress"):
            safe_facts["phase"] = phase
        kind = gate_facts.get("candidate_kind")
        if kind in {
            "fresh-roleless-rich-answer-v246", "fresh-roleless-compact-div-v248",
            "after-current-user-turn", "new-turn-identity", "historical-turn", "other",
        }:
            safe_facts["candidate_kind"] = kind
        for key in ("fresh_action_count", "eligible_scope_count"):
            number = gate_facts.get(key)
            if type(number) is int and 0 <= number <= 32:
                safe_facts[key] = number
        if isinstance(gate_facts.get("roleless_reply_verified"), bool):
            safe_facts["roleless_reply_verified"] = gate_facts["roleless_reply_verified"]
        if safe_facts:
            result["native_scope_gate_facts"] = safe_facts
    # Native identity rejection counters: allowlisted, bounded, purely
    # structural. Never accept page text, Message IDs, URLs or raw HTML.
    identity_facts = raw.get("native_message_identity_facts")
    if isinstance(identity_facts, dict):
        safe_identity: dict[str, int] = {}
        for key in (
            "selection_nodes", "historical_nodes", "fresh_nodes",
            "invalid_id_nodes", "hidden_fresh", "bad_wrapper",
            "missing_assistant_heading", "missing_markdown",
            "user_contaminated", "dil_mismatch", "outside_main",
            "eligible_fresh", "historical_heading",
            "rich_controls_inside", "scan_truncated",
        ):
            value = identity_facts.get(key)
            if type(value) is int and 0 <= value <= 32:
                safe_identity[key] = value
        if safe_identity:
            result["native_message_identity_facts"] = safe_identity

    # Successful chat terminals need the same bounded request-v6 timing
    # evidence as failure terminals. Otherwise the terminal allowlist silently
    # drops the final stage snapshot after the Broker closes the request.
    for key in (
        "request_v6_dispatch_elapsed_ms",
        "request_v6_dispatch_submit_click_elapsed_ms",
        "request_v6_dispatch_to_response_started_ms",
    ):
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                numeric = float(value)
            except (OverflowError, ValueError):
                continue
            if math.isfinite(numeric) and 0 <= numeric <= 900000:
                result[key] = round(numeric, 1)
    if type(raw.get("request_v6_dispatch_timing_version")) is int and raw.get("request_v6_dispatch_timing_version") == 1:
        result["request_v6_dispatch_timing_version"] = 1
    evidence = raw.get("request_v6_dispatch_stage_evidence_v1")
    if isinstance(evidence, dict):
        safe_evidence: dict[str, dict[str, Any]] = {}
        for stage_name in _REQUEST_V6_DISPATCH_STAGES:
            safe_entry = _safe_request_v6_dispatch_stage_entry(evidence.get(stage_name), stage_name)
            if safe_entry is not None:
                safe_evidence[stage_name] = safe_entry
        if safe_evidence:
            result["request_v6_dispatch_stage_evidence_v1"] = safe_evidence
    return result


_WORKER_DISPATCH_FAILURE_TIMINGS = (
    "worker_dispatch_queue_wait_ms",
    "worker_route_resolve_ms",
    "worker_route_reallocation_ms",
    "worker_target_tab_lookup_ms",
    "worker_ensure_content_ms",
    "worker_tabs_send_message_ms",
    "worker_tab_handler_to_content_ack_ms",
    "worker_tab_handler_to_failure_ms",
    "request_v6_dispatch_elapsed_ms",
    "request_v6_dispatch_submit_click_elapsed_ms",
    "request_v6_dispatch_to_response_started_ms",
    "retry_after_ms",
)
_WORKER_DISPATCH_FAILURE_STAGES = frozenset({
    "target-tab-lookup", "ensure-content", "content-script-message",
})
_REQUEST_V6_DISPATCH_STAGES = (
    "resolve_blocking_interruption", "prepare_attachments", "wait_for_composer", "write_prompt", "submit_and_confirm",
)


def _safe_request_v6_dispatch_stage_entry(value: Any, stage: str) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    status = value.get("status")
    if not isinstance(status, str) or status not in {"started", "completed", "failed", "skipped"}:
        return None
    result: dict[str, Any] = {"status": status}
    for key in ("started_elapsed_ms", "duration_ms", "completed_elapsed_ms"):
        number = value.get(key)
        if isinstance(number, (int, float)) and not isinstance(number, bool):
            try:
                numeric = float(number)
            except (OverflowError, ValueError):
                continue
            if math.isfinite(numeric) and 0 <= numeric <= 900000:
                result[key] = round(numeric, 1)
    error_type = value.get("error_type")
    if isinstance(error_type, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]{0,59}", error_type):
        result["error_type"] = error_type
    if stage == "wait_for_composer" and status in {"completed", "failed"}:
        wait = value.get("composer_wait_v1")
        if isinstance(wait, dict):
            safe_wait = {}
            for key in (
                "same_tab_lease_ms", "coordinator_rpc_ms", "profile_gate_observed_ms",
                "writer_observed_ms", "awaiting_submit_observed_ms",
                "cleanup_observed_ms", "unspecified_owner_observed_ms",
            ):
                duration = wait.get(key)
                if type(duration) is int and 0 <= duration <= 300000:
                    safe_wait[key] = duration
            if safe_wait:
                result["composer_wait_v1"] = safe_wait
    return result


def _safe_first_content_patch_shape(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    enums = {
        "op": ("append", "add", "replace", "remove", "other"),
        "path_kind": ("message-first-part", "content-part", "content-text", "output-text", "message-content"),
        "root_role": ("assistant", "user", "system", "tool", "developer", "unknown"),
    }
    safe: dict[str, Any] = {}
    for key, allowed in enums.items():
        item = value.get(key)
        if not isinstance(item, str) or item not in allowed:
            return None
        safe[key] = item
    for key in ("snapshot_chars_before", "fallback_chars_before"):
        item = value.get(key)
        if type(item) is not int or not 0 <= item <= 32000:
            return None
        safe[key] = item
    for key in ("direct_seed_present", "explicit_message_id_match"):
        item = value.get(key)
        if type(item) is not bool:
            return None
        safe[key] = item
    if safe["explicit_message_id_match"] and not safe["direct_seed_present"]:
        return None
    # The optional rebase observation is a fixed enum and three booleans.
    # Older Workers have no such field; unknown fields cannot enter archives.
    root = value.get("direct_root_candidate_v1")
    if isinstance(root, dict):
        kind = root.get("kind")
        if (isinstance(kind, str) and kind in {"message","v-message","value-message","message-self","nested-or-other"}
                and all(type(root.get(k)) is bool for k in ("id_present","eligible","rebound"))
                and (not root["eligible"] or root["id_present"])
                and (not root["rebound"] or root["eligible"])):
            observation = {k:root[k] for k in ("kind","id_present","eligible","rebound")}
            blocker = root.get("blocked_by")
            if (isinstance(blocker, str) and blocker in {
                "none","ambiguous-envelope","patch-present","multiple-direct","message-identity",
                "message-status","message-terminal","message-channel","message-recipient","message-parts","message-body",
                "outer-counter","outer-shape","inner-shape","outer-identity","inner-identity",
            } and type(root.get("counter_present")) is bool and (blocker == "none") == root["eligible"]):
                observation.update(blocked_by=blocker,counter_present=root["counter_present"])
            safe["direct_root_candidate_v1"] = observation
    return safe


def _merge_network_stream_abort_evidence(target: dict[str, Any], update: dict[str, Any]) -> None:
    """Keep the latest accepted stream and its abort observations together."""
    key = "network_stream_abort_evidence_v1"
    marker_key = "network_stream_parser_post_marker_state"
    update.pop(key, None)  # Only the Broker creates this record.
    # No flat field: an older stream must not change the accepted interval.
    gap = update.pop("network_stream_marker_to_native_abort_bucket_v1", None)
    # The isolated bridge already bounds this observation; repeat validation
    # at the archive boundary and accept only the current stream's marker.
    shape_key = "network_stream_first_content_patch_v1"
    shape = update.pop(shape_key, None)
    stream_id = update.get("network_stream_id")
    evidence = target.get(key)
    current_id = evidence.get("stream_id") if isinstance(evidence, dict) else None
    current = (
        isinstance(stream_id, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", stream_id) is not None
        and update.get("network_stream_stale_relative_to_request") is False
        and update.get("network_stream_event_stream") is True
    )
    phase = update.get("network_stream_phase")
    status = update.get("network_stream_http_status")
    if current and phase == "response" and type(status) is int and 200 <= status < 300:
        if current_id != stream_id:
            target[key] = {"stream_id": stream_id, "phase": "response"}
            target.pop(shape_key, None)
    elif (current and current_id == stream_id and phase == "terminal-hint"
          and update.get("network_stream_terminal_marker_seen") is True and shape_key not in target):
        safe_shape = _safe_first_content_patch_shape(shape)
        if safe_shape is not None:
            target[shape_key] = safe_shape
    elif current and phase == "error" and current_id == stream_id:
        order = update.get("network_stream_terminal_marker_abort_order")
        marker_seen = update.get("network_stream_terminal_marker_seen")
        target[key] = {
            "stream_id": stream_id,
            "phase": "error",
            "post_marker_state": update.get(marker_key),  # None for older Workers.
            "marker_abort_order": order if isinstance(order, str) and order in {
                "no-native-abort", "no-marker-observed", "marker-observed-after-abort",
                "marker-observed-before-abort",
            } else None,
            "marker_seen": marker_seen if type(marker_seen) is bool else None,
        }
        if (marker_seen is True and order == "marker-observed-before-abort"
                and isinstance(gap, str) and gap in {
                    "lt-50ms", "50-249ms", "250-999ms", "1-4s", "5s-or-more",
                }):
            target[key]["marker_to_native_abort_bucket_v1"] = gap
    # Keep the legacy flat field aligned with the flat stream ID.
    evidence = target.get(key)
    if "network_stream_id" in update and (
        isinstance(evidence, dict) or update.get("network_stream_stale_relative_to_request") is True
    ):
        update[marker_key] = (
            evidence.get("post_marker_state")
            if isinstance(evidence, dict) and current and evidence.get("stream_id") == stream_id else None
        )


def _merge_request_v6_dispatch_diagnostics(
    target: dict[str, Any], incoming: dict[str, Any],
) -> None:
    """Merge asynchronous stage snapshots without allowing stale snapshots to regress them."""
    evidence_key = "request_v6_dispatch_stage_evidence_v1"
    elapsed_key = "request_v6_dispatch_elapsed_ms"
    incoming_evidence = incoming.get(evidence_key)
    incoming_elapsed = incoming.get(elapsed_key)
    update = dict(incoming)
    update.pop(evidence_key, None)
    update.pop(elapsed_key, None)
    # Native snapshot receipt, disk persistence and terminal aggregate are
    # server observations. Delayed Worker progress must not replace them.
    for key in (
        "native_snapshot_received_revision",
        "native_snapshot_server_committed",
        "native_snapshot_persisted",
        "native_snapshot_terminal_complete",
    ):
        update.pop(key, None)
    # Only the scoped terminal-error path can publish this observation.
    update.pop("response_recovery_roleless_last_anchor_state_v1", None)
    update.pop("response_recovery_capture_scope_v1", None)
    update.pop("native_structured_abort_gate", None)
    update.pop("native_structured_wrapper_observation_v1", None)
    update.pop("native_provisional_checkpoint_gate", None)
    marker_key = "network_stream_parser_post_marker_state"
    if marker_key in update:
        # The archive accepts bounded state only, never raw Worker buffer data.
        marker_state = update[marker_key]
        if not isinstance(marker_state, str) or marker_state not in {
            "no-marker", "snapshot", "buffered-data", "snapshot-and-buffered-data",
            "no-snapshot-or-buffered-data",
        }:
            update[marker_key] = None
    _merge_network_stream_abort_evidence(target, update)
    target.update(update)

    if isinstance(incoming_evidence, dict):
        current_evidence = target.get(evidence_key)
        merged: dict[str, dict[str, Any]] = {}
        if isinstance(current_evidence, dict):
            for stage_name in _REQUEST_V6_DISPATCH_STAGES:
                safe = _safe_request_v6_dispatch_stage_entry(current_evidence.get(stage_name), stage_name)
                if safe is not None:
                    merged[stage_name] = safe
        for stage_name in _REQUEST_V6_DISPATCH_STAGES:
            next_entry = _safe_request_v6_dispatch_stage_entry(incoming_evidence.get(stage_name), stage_name)
            if next_entry is None:
                continue
            previous = merged.get(stage_name)
            previous_status = previous.get("status") if previous else None
            next_status = next_entry["status"]
            terminal_statuses = {"completed", "failed", "skipped"}
            if previous_status in terminal_statuses:
                # Each request-v6 stage runs once. Once it reaches a terminal
                # state, a later snapshot may refine timing for that SAME
                # terminal state, but must never flip completed/failed/skipped
                # merely because its timestamp is larger or equal.
                if next_status != previous_status:
                    continue
                previous_elapsed = previous.get("completed_elapsed_ms")
                next_elapsed = next_entry.get("completed_elapsed_ms")
                if previous_elapsed is not None and next_elapsed is None:
                    continue
                if (isinstance(previous_elapsed, (int, float))
                        and isinstance(next_elapsed, (int, float))
                        and next_elapsed <= previous_elapsed):
                    continue
                if previous_elapsed is None and next_elapsed is None:
                    continue
            merged[stage_name] = next_entry
        if merged:
            target[evidence_key] = merged

    if isinstance(incoming_elapsed, (int, float)) and not isinstance(incoming_elapsed, bool):
        try:
            numeric_elapsed = float(incoming_elapsed)
        except (OverflowError, ValueError):
            numeric_elapsed = -1
        if math.isfinite(numeric_elapsed) and 0 <= numeric_elapsed <= 900000:
            previous_elapsed = target.get(elapsed_key)
            if isinstance(previous_elapsed, (int, float)) and not isinstance(previous_elapsed, bool):
                try:
                    previous_numeric = float(previous_elapsed)
                except (OverflowError, ValueError):
                    previous_numeric = -1
                if math.isfinite(previous_numeric) and 0 <= previous_numeric <= 900000:
                    numeric_elapsed = max(numeric_elapsed, previous_numeric)
            target[elapsed_key] = round(numeric_elapsed, 1)


def _safe_aborted_capture_scope_observation(raw: dict[str, Any]) -> dict[str, Any] | None:
    # Only classified topology; neither raw DOM nor a completion verdict.
    stream_id = raw.get("network_stream_id")
    if (not isinstance(stream_id, str) or not stream_id
            or stream_id != raw.get("network_unverified_stream_id")
            or stream_id != raw.get("network_terminal_stream_id")):
        return None
    scope = raw.get("response_recovery_capture_scope_v1")
    if not isinstance(scope, dict) or scope.keys() != {"mode", "parts", "outside", "ancestors"}:
        return None
    mode = scope["mode"]
    parts, outside, ancestors = (scope[k] for k in ("parts", "outside", "ancestors"))
    if (mode not in ("native-scope", "merged-parts")
            or any(type(n) is not int for n in (parts, outside, ancestors))
            or not (1 <= parts <= 64 and 0 <= outside <= parts and 0 <= ancestors <= parts)
            or outside + ancestors > parts
            or (mode == "merged-parts" and (outside or ancestors))):
        return None
    return {"mode": mode, "parts": parts, "outside": outside, "ancestors": ancestors}


def _safe_structured_wrapper_observation(raw: dict[str, Any]) -> dict[str, Any] | None:
    # Shape only, never actual DOM attributes, classes, IDs, text or geometry.
    gate = raw.get("native_structured_abort_gate")
    stream = raw.get("network_stream_id")
    if (not isinstance(gate, str) or gate not in {"structured-coverage-widget-wrapper-node-not-visible",
                     "structured-coverage-header-absent-wrapper-node-not-visible"}
            or raw.get("native_boundary_candidate_kind") != "fresh-roleless-compact-div-v248"
            or not isinstance(stream, str) or not stream
            or stream != raw.get("network_unverified_stream_id")
            or stream != raw.get("network_terminal_stream_id")):
        return None
    fields = {
        "tag": {"div", "span"},
        "box": {"unavailable", "invalid", "zero-both", "zero-width", "zero-height", "positive"},
        "display": {"unavailable", "other", "none", "contents", "block", "inline", "inline-block",
                    "flex", "inline-flex", "grid", "inline-grid"},
        "ancestry": {"unavailable", "scope", "hidden-or-aria", "display-none", "visibility",
                     "content-visibility", "opacity", "clear"},
        "children": {"unavailable", "empty", "element", "other", "text", "whitespace", "over-budget"},
        "attrs": {"unavailable", "none", "forbidden", "unknown", "generic-allowed", "over-budget"},
        "class_kind": {"unavailable", "absent", "empty", "known-exact", "unknown"},
        "owner": {"widget", "outer", "inner", "editor", "scrollport", "header", "toolbar", "local", "outside"},
    }
    observed = raw.get("native_structured_wrapper_observation_v1")
    if not isinstance(observed, dict) or set(observed) not in (set(fields), set(fields) | {"hidden_detail"}):
        return None
    if any(not isinstance(observed[key], str) or observed[key] not in choices
           for key, choices in fields.items()):
        return None
    result: dict[str, Any] = {key: observed[key] for key in fields}
    # Rolling older Workers still provide the original eight fields. Only
    # the exact observed hidden empty direct DIV may refine that tuple.
    if "hidden_detail" in observed:
        expected = {"tag": "div", "box": "zero-both", "display": "none", "ancestry": "hidden-or-aria",
                    "children": "empty", "attrs": "unknown", "class_kind": "absent", "owner": "widget"}
        if gate != "structured-coverage-widget-wrapper-node-not-visible" or result != expected:
            return None
        detail_fields = {
            "hidden_origin": {"unavailable", "none", "self-hidden", "self-aria", "self-both",
                              "ancestor-hidden", "ancestor-aria", "ancestor-both"},
            "parent_ancestry": fields["ancestry"],
            "attr_shape": {"unavailable", "over-budget", "forbidden-event", "forbidden-identity",
                           "forbidden-interactive", "hidden-only-empty", "hidden-only-keyword",
                           "hidden-only-other", "aria-only-true", "aria-only-other",
                           "hidden-aria-pair", "hidden-aria-other", "hidden-style-pair",
                           "hidden-style-other", "aria-style-pair", "aria-style-other",
                           "hidden-aria-style", "hidden-aria-style-other", "none", "other-single", "other-multiple"},
        }
        detail = observed["hidden_detail"]
        if not isinstance(detail, dict) or detail.keys() != detail_fields.keys():
            return None
        if any(not isinstance(detail[key], str) or detail[key] not in choices
               for key, choices in detail_fields.items()):
            return None
        result["hidden_detail"] = {key: detail[key] for key in detail_fields}
    return result


def _worker_terminal_error_provenance(event: dict[str, Any]) -> dict[str, Any]:
    """Persist a bounded, redacted Worker error for request diagnostics."""
    result: dict[str, Any] = {}
    raw_code = event.get("error_code") or event.get("code")
    if isinstance(raw_code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", raw_code):
        result["worker_terminal_error_code"] = raw_code
    raw_diagnostics = event.get("diagnostics")
    if isinstance(raw_diagnostics, dict):
        boolean_keys = (
            "response_boundary_echo_unverified",
            "response_boundary_prompt_echo_removed",
            "network_unverified_provisional_terminal_seen",
            "network_unverified_transport_error_seen",
            "network_stream_unverified_end",
            "network_unverified_fail_closed_after_page_idle",
            "network_unverified_image_creation_requested",
            "network_terminal_stream_matches_response",
            "native_message_identity_bound",
            "native_reply_scope_bound",
            "native_identity_abort_base_gates_satisfied",
            "native_identity_abort_candidate_seen",
            "native_identity_abort_final_capture_attempted",
            "native_final_capture_committed",
            "native_chunk_complete",
            "network_unverified_page_working",
            "network_unverified_generation_control",
            "upstream_http_request_scoped",
        )
        for key in boolean_keys:
            if isinstance(raw_diagnostics.get(key), bool):
                result[key] = raw_diagnostics[key]
        numeric_keys = (
            "network_unverified_idle_failure_grace_ms",
            "network_unverified_elapsed_ms",
            "upstream_http_status",
            "upstream_http_response_delay_ms",
            "native_identity_abort_candidate_stable_ms",
            "native_boundary_candidate_chars",
        )
        for key in numeric_keys:
            value = raw_diagnostics.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                try:
                    numeric = float(value)
                except (OverflowError, ValueError):
                    continue
                if math.isfinite(numeric) and 0 <= numeric <= 900000:
                    result[key] = round(numeric, 1)
        # A visible post-Send page notice is evidence, not proof that the
        # upstream rejected the request or that retrying Send is safe.
        if event.get("type") == "chat.error" and raw_code == "composer_send_unconfirmed":
            notice = raw_diagnostics.get("submit_visible_notice_v1")
            if isinstance(notice, str) and notice in {
                "not-sampled", "no-new-allowlisted-notice", "new-network-error-notice",
                "new-generic-error-notice", "new-upload-error-notice", "new-retry-notice",
            }:
                result["submit_visible_notice_v1"] = notice
                baseline = raw_diagnostics.get("submit_visible_notice_baseline_seen")
                if isinstance(baseline, bool):
                    result["submit_visible_notice_baseline_seen"] = baseline
        # Keep the producer's fixed completion-marker classification in failure
        # logs. This is diagnostic only: it cannot confirm transport EOF or
        # authorize a completed reply after AbortError.
        if event.get("type") == "chat.error" and raw_code == "network_stream_unverified_terminal":
            key = "response_recovery_roleless_last_anchor_state_v1"
            state = raw_diagnostics.get(key)
            latest_stream = raw_diagnostics.get("network_stream_id")
            if (isinstance(state, str) and state in {
                "unavailable", "matched", "normalization-mismatch", "compact-mismatch",
                "unusable-anchors", "missing-first-anchor", "missing-last-anchor", "missing-both-anchors",
            } and isinstance(latest_stream, str) and latest_stream
                    and latest_stream == raw_diagnostics.get("network_unverified_stream_id")):
                result[key] = state
            scope = _safe_aborted_capture_scope_observation(raw_diagnostics)
            if scope is not None:
                result["response_recovery_capture_scope_v1"] = scope
            # A fixed, content-free classifier from the exact failed stream.
            # It explains the rejected structured candidate; never use it
            # to infer terminal success or accept arbitrary Worker strings.
            gate = raw_diagnostics.get("native_structured_abort_gate")
            if (isinstance(gate, str) and gate in {
                "base-gates-unverified", "structured-coverage-unverified",
                "structured-coverage-scope",
                "structured-coverage-widget-geometry",
                "structured-coverage-widget-owner",
                "structured-coverage-widget-editor-identity",
                "structured-coverage-widget-editor-shape",
                "structured-coverage-widget-language",
                "structured-coverage-widget-line-shape",
                "structured-coverage-widget-line-content",
                "structured-coverage-widget-copy-text",
                "structured-coverage-widget-control-owner",
                "structured-coverage-widget-control-label",
                "structured-coverage-widget-control-visibility",
                "structured-coverage-widget-icon-shape",
                "structured-coverage-widget-icon-attributes",
                "structured-coverage-widget-icon-reference",
                "structured-coverage-widget-toolbar",
                "structured-coverage-bounds",
                "structured-coverage-widget-wrapper-structure",
                "structured-coverage-header-count",
                "structured-coverage-header-tag",
                "structured-coverage-header-parent",
                "structured-coverage-header-visibility",
                "structured-coverage-header-editable",
                "structured-coverage-header-class-order",
                "structured-coverage-header-class-tokens",
                "structured-coverage-header-attributes",
                "structured-coverage-header-element-count",
                "structured-coverage-header-node-count",
                "structured-coverage-header-child-order",
                "structured-coverage-header-icon-tag",
                "structured-coverage-header-icon-shape",
                "structured-coverage-header-icon-attributes",
                "structured-coverage-header-icon-aria",
                "structured-coverage-header-icon-class",
                "structured-coverage-header-icon-focus",
                "structured-coverage-header-icon-dimensions",
                "structured-coverage-header-icon-namespace",
                "structured-coverage-header-badge-tag",
                "structured-coverage-header-badge-visibility",
                "structured-coverage-header-badge-attributes",
                "structured-coverage-header-badge-class-order",
                "structured-coverage-header-badge-class-tokens",
                "structured-coverage-header-badge-text-shape",
                "structured-coverage-header-badge-language",
                "structured-coverage-header-toolbar-tag",
                "structured-coverage-header-toolbar-visibility",
                "structured-coverage-header-toolbar-attributes",
                "structured-coverage-header-toolbar-class-order",
                "structured-coverage-header-toolbar-class-tokens",
                "structured-coverage-header-toolbar-shape",
                "structured-coverage-header-toolbar-placement",
                "structured-coverage-header-toolbar-marker",
                "structured-coverage-header-use-shape",
                "structured-coverage-header-use-attributes",
                "structured-coverage-header-use-presentation",
                "structured-coverage-header-use-reference",
                "structured-coverage-widget-wrapper-tag",
                "structured-coverage-widget-wrapper-disconnected",
                "structured-coverage-widget-wrapper-node-not-visible",
                "structured-coverage-widget-wrapper-hidden-or-aria",
                "structured-coverage-widget-wrapper-visibility",
                "structured-coverage-widget-wrapper-display",
                "structured-coverage-widget-wrapper-content-visibility",
                "structured-coverage-widget-wrapper-opacity",
                "structured-coverage-widget-wrapper-style-unavailable",
                "structured-coverage-widget-wrapper-scope",
                "structured-coverage-widget-wrapper-identity",
                "structured-coverage-widget-wrapper-editor",
                "structured-coverage-widget-wrapper-role",
                "structured-coverage-header-absent-wrapper-tag",
                "structured-coverage-header-absent-wrapper-disconnected",
                "structured-coverage-header-absent-wrapper-node-not-visible",
                "structured-coverage-header-absent-wrapper-hidden-or-aria",
                "structured-coverage-header-absent-wrapper-visibility",
                "structured-coverage-header-absent-wrapper-display",
                "structured-coverage-header-absent-wrapper-content-visibility",
                "structured-coverage-header-absent-wrapper-opacity",
                "structured-coverage-header-absent-wrapper-style-unavailable",
                "structured-coverage-header-absent-wrapper-scope",
                "structured-coverage-header-absent-wrapper-identity",
                "structured-coverage-header-absent-wrapper-editor",
                "structured-coverage-header-absent-wrapper-role",
                "structured-coverage-widget-wrapper-attributes",
                "structured-coverage-widget-language-badge",
                "structured-coverage-widget-uncovered-text",
                "structured-coverage-widget-unsupported",
                "structured-coverage-semantic-unsupported",
                "structured-coverage-block-scope",
                "structured-coverage-uncovered-text",
                "structured-coverage-unowned-control",
                "structured-coverage-legacy-code",
                "structured-coverage-table-shape",
                "structured-coverage-prose-shape",
                "structured-request-active", "structured-identity-unverified",
                "structured-scope-unverified", "structured-wrapper-projection-unverified",
                "structured-wrapper-projection-response-body-unverified",
                "structured-wrapper-projection-candidate-kind",
                "structured-wrapper-projection-disconnected",
                "structured-wrapper-projection-containment",
                "structured-wrapper-projection-heading-disconnected",
                "structured-wrapper-projection-heading-sibling",
                "structured-wrapper-projection-heading-baseline",
                "structured-wrapper-projection-heading-visibility",
                "structured-wrapper-projection-heading-order",
                "structured-wrapper-projection-candidate-scope-root",
                "structured-wrapper-projection-heading-root",
                "structured-wrapper-projection-wrapper-disconnected",
                "structured-wrapper-projection-wrapper-tag",
                "structured-wrapper-projection-wrapper-attrs-unavailable",
                "structured-wrapper-projection-wrapper-attrs-testid",
                "structured-wrapper-projection-wrapper-attrs-role",
                "structured-wrapper-projection-wrapper-attrs-identity",
                "structured-wrapper-projection-wrapper-attrs-id",
                "structured-wrapper-projection-wrapper-attrs-hidden-or-aria",
                "structured-wrapper-projection-wrapper-attrs-other",
                "structured-wrapper-projection-wrapper-attrs-multiple",
                "structured-wrapper-projection-wrapper-child-membership",
                "structured-wrapper-projection-wrapper-extra-element",
                "structured-wrapper-projection-wrapper-extra-multiple",
                "structured-wrapper-projection-wrapper-extra-element-identity",
                "structured-wrapper-projection-wrapper-extra-element-control",
                "structured-wrapper-projection-wrapper-extra-element-semantic",
                "structured-wrapper-projection-wrapper-extra-text",
                "structured-wrapper-projection-wrapper-extra-node",
                "structured-wrapper-projection-wrapper-depth",
                "structured-wrapper-projection-scope-not-visible",
                "structured-wrapper-projection-scope-visibility",
                "structured-wrapper-projection-scope-display",
                "structured-wrapper-projection-scope-content-visibility",
                "structured-wrapper-projection-scope-opacity",
                "structured-wrapper-projection-scope-style-unavailable",
                "structured-wrapper-projection-wrapper-not-visible",
                "structured-wrapper-projection-wrapper-visibility",
                "structured-wrapper-projection-wrapper-display",
                "structured-wrapper-projection-wrapper-content-visibility",
                "structured-wrapper-projection-wrapper-opacity",
                "structured-wrapper-projection-wrapper-style-unavailable", "structured-stream-unverified",
                "structured-terminal-timing-unverified", "structured-transport-unverified",
                "structured-text-bounds-unverified", "structured-text-integrity-unverified",
                "structured-live-identity-unverified", "structured-scope-text-unverified",
                "structured-heading-scope-unverified",
                "external-reply-action-unverified", "verified-structured-candidate",
                "same-stream-structure-unverified", "structured-markdown-or-live-proof-mismatch",
                "structured-final-ack-unverified", "structured-settlement-budget-expired",
                "structured-boundary-pending", "structured-boundary-text-unverified",
                "structured-final-capture-timeout", "structured-final-recheck-unverified",
                "structured-capture-failed",
                "structured-candidate-not-invoked",
            } and raw_diagnostics.get("native_boundary_candidate_kind") == "fresh-roleless-compact-div-v248"
                    and isinstance(latest_stream, str) and latest_stream
                    and latest_stream == raw_diagnostics.get("network_unverified_stream_id")
                    and latest_stream == raw_diagnostics.get("network_terminal_stream_id")):
                result["native_structured_abort_gate"] = gate
                wrapper_observation = _safe_structured_wrapper_observation(raw_diagnostics)
                if wrapper_observation is not None:
                    result["native_structured_wrapper_observation_v1"] = wrapper_observation
        checkpoint_gate = raw_diagnostics.get("native_provisional_checkpoint_gate")
        stream_id = raw_diagnostics.get("network_stream_id")
        if (event.get("type") == "chat.error" and raw_code == "network_stream_unverified_terminal"
                and isinstance(checkpoint_gate, str) and checkpoint_gate in {
                    "identity-unverified", "unsafe-content", "incomplete-coverage",
                    "checkpoint-scope-unverified", "checkpoint-wrapper-projection-unverified",
                "checkpoint-wrapper-projection-response-body-unverified",
                "checkpoint-wrapper-projection-candidate-kind",
                "checkpoint-wrapper-projection-disconnected",
                "checkpoint-wrapper-projection-containment",
                "checkpoint-wrapper-projection-heading-disconnected",
                "checkpoint-wrapper-projection-heading-sibling",
                "checkpoint-wrapper-projection-heading-baseline",
                "checkpoint-wrapper-projection-heading-visibility",
                "checkpoint-wrapper-projection-heading-order",
                "checkpoint-wrapper-projection-candidate-scope-root",
                "checkpoint-wrapper-projection-heading-root",
                "checkpoint-wrapper-projection-wrapper-disconnected",
                "checkpoint-wrapper-projection-wrapper-tag",
                "checkpoint-wrapper-projection-wrapper-attrs-unavailable",
                "checkpoint-wrapper-projection-wrapper-attrs-testid",
                "checkpoint-wrapper-projection-wrapper-attrs-role",
                "checkpoint-wrapper-projection-wrapper-attrs-identity",
                "checkpoint-wrapper-projection-wrapper-attrs-id",
                "checkpoint-wrapper-projection-wrapper-attrs-hidden-or-aria",
                "checkpoint-wrapper-projection-wrapper-attrs-other",
                "checkpoint-wrapper-projection-wrapper-attrs-multiple",
                "checkpoint-wrapper-projection-wrapper-child-membership",
                "checkpoint-wrapper-projection-wrapper-extra-element",
                "checkpoint-wrapper-projection-wrapper-extra-multiple",
                "checkpoint-wrapper-projection-wrapper-extra-element-identity",
                "checkpoint-wrapper-projection-wrapper-extra-element-control",
                "checkpoint-wrapper-projection-wrapper-extra-element-semantic",
                "checkpoint-wrapper-projection-wrapper-extra-text",
                "checkpoint-wrapper-projection-wrapper-extra-node",
                "checkpoint-wrapper-projection-wrapper-depth",
                "checkpoint-wrapper-projection-scope-not-visible",
                "checkpoint-wrapper-projection-scope-visibility",
                "checkpoint-wrapper-projection-scope-display",
                "checkpoint-wrapper-projection-scope-content-visibility",
                "checkpoint-wrapper-projection-scope-opacity",
                "checkpoint-wrapper-projection-scope-style-unavailable",
                "checkpoint-wrapper-projection-wrapper-not-visible",
                "checkpoint-wrapper-projection-wrapper-visibility",
                "checkpoint-wrapper-projection-wrapper-display",
                "checkpoint-wrapper-projection-wrapper-content-visibility",
                "checkpoint-wrapper-projection-wrapper-opacity",
                "checkpoint-wrapper-projection-wrapper-style-unavailable", "checkpoint-stream-unverified",
                    "checkpoint-timing-unverified", "checkpoint-abort-unverified",
                    "checkpoint-request-active", "checkpoint-live-identity-unverified",
                    "checkpoint-final-identity-unverified",
                    "bounded-text-rejected", "checkpoint-captured", "capture-failed",
                } and isinstance(stream_id, str) and stream_id
                and stream_id == raw_diagnostics.get("network_unverified_stream_id")
                and stream_id == raw_diagnostics.get("network_terminal_stream_id")):
            result["native_provisional_checkpoint_gate"] = checkpoint_gate
        marker_source = raw_diagnostics.get("network_terminal_evidence_source")
        if isinstance(marker_source, str) and marker_source in {
            "sse-protocol-complete", "sse-done-marker",
            "assistant-end-turn-patch", "sse-eof-confirmed-explicit-marker",
        }:
            result["network_terminal_evidence_source"] = marker_source
        string_keys = (
            "response_integrity_guard",
            "response_boundary_guard",
            "upstream_http_stream_id",
            "network_terminal_transport_error",
            "native_message_identity_reason",
            "native_boundary_candidate_kind",
            "native_transport_ack_error",
            "network_unverified_wait_policy",
        )
        for key in string_keys:
            value = raw_diagnostics.get(key)
            if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", value):
                result[key] = value
    raw_message = event.get("error") or event.get("reason")
    if isinstance(raw_message, str):
        message = re.sub(r"[\x00-\x1f\x7f]+", " ", raw_message)
        message = re.sub(r"(?i)\bBearer\s+[^\s,;]+", "Bearer [redacted]", message)
        message = re.sub(r"(?i)\b(?:sk|key)[_-][A-Za-z0-9_-]{6,}\b", "[redacted]", message)
        message = re.sub(
            r"(?i)\b(access_token|refresh_token)\s*[:=]\s*[^\s,;]+",
            r"\1=[redacted]", message,
        )
        message = re.sub(r"\s+", " ", message).strip()[:320]
        if message:
            result["worker_terminal_error_message"] = message
    return result


def _worker_dispatch_failure_provenance(event: dict[str, Any]) -> dict[str, Any]:
    """Keep bounded dispatch diagnostics from terminal errors, never raw page data."""
    raw = event.get("diagnostics")
    if not isinstance(raw, dict):
        return {}
    result: dict[str, Any] = {}
    for key in _WORKER_DISPATCH_FAILURE_TIMINGS:
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                numeric = float(value)
            except (OverflowError, ValueError):
                continue
            if math.isfinite(numeric) and 0 <= numeric <= 900000:
                result[key] = round(numeric, 1)
    stage = raw.get("worker_dispatch_failure_stage")
    if isinstance(stage, str) and stage in _WORKER_DISPATCH_FAILURE_STAGES:
        result["worker_dispatch_failure_stage"] = stage
    # Routed Worker allocation failures use the same terminal event but a
    # separate route-stage vocabulary from background.js tab handoff errors.
    for key in ("route_failure_stage", "route_failure_code"):
        value = raw.get(key)
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,60}", value):
            result[key] = value
    for key in ("routed_dispatch_terminal_v58", "route_retired_by_authority_v30", "rate_limit_terminal"):
        if isinstance(raw.get(key), bool):
            result[key] = raw[key]
    if raw.get("request_controller") == "request-v6":
        result["request_controller"] = "request-v6"
    if type(raw.get("request_v6_dispatch_timing_version")) is int and raw.get("request_v6_dispatch_timing_version") == 1:
        result["request_v6_dispatch_timing_version"] = 1

    evidence = raw.get("request_v6_dispatch_stage_evidence_v1")
    if isinstance(evidence, dict):
        safe_evidence: dict[str, dict[str, Any]] = {}
        for stage_name in _REQUEST_V6_DISPATCH_STAGES:
            safe_entry = _safe_request_v6_dispatch_stage_entry(evidence.get(stage_name), stage_name)
            if safe_entry is not None:
                safe_evidence[stage_name] = safe_entry
        if safe_evidence:
            result["request_v6_dispatch_stage_evidence_v1"] = safe_evidence
    return result


class RequestBroker:
    def __init__(self) -> None:
        self.requests: dict[str, RequestState] = {}
        self.client_requests: dict[str, str] = {}
        self.lock = asyncio.Lock()
        self.event_journal: Any | None = None

    async def create(self, request_id: str, client_id: str) -> RequestState:
        async with self.lock:
            # Request identity is global across Workers. Never replace an
            # existing lease when a caller replays the same ID on another
            # client; that would orphan the original Worker/client mapping.
            if request_id in self.requests:
                raise RuntimeError("The request ID is already active")
            if client_id in self.client_requests:
                raise RuntimeError("The selected extension is busy with another request")
            loop = asyncio.get_running_loop()
            state = RequestState(request_id=request_id, client_id=client_id, final_future=loop.create_future())
            self.requests[request_id] = state
            self.client_requests[client_id] = request_id
            return state

    async def release(self, request_id: str, *, expected_state: RequestState | None = None) -> bool:
        async with self.lock:
            if expected_state is not None and self.requests.get(request_id) is not expected_state:
                return False
            state = self.requests.pop(request_id, None)
            if state is not None:
                # Never strand a stream consumer behind an operator pause when
                # its Broker lease is being reclaimed.
                state.resume_delivery()
                state.delivery_resumed.set()
            if state and state.final_future and state.final_future.done() and not state.final_future.cancelled():
                try:
                    state.final_future.exception()
                except asyncio.CancelledError:
                    pass
            if not state:
                return False

            active_by_client = getattr(self, "client_active_requests", None)
            if isinstance(active_by_client, dict):
                active = active_by_client.get(state.client_id)
                if isinstance(active, dict):
                    active.pop(request_id, None)
                    if not active:
                        active_by_client.pop(state.client_id, None)

            if self.client_requests.get(state.client_id) == request_id:
                replacement = None
                if isinstance(active_by_client, dict):
                    active = active_by_client.get(state.client_id)
                    if isinstance(active, dict):
                        replacement = next(iter(active), None)
                if replacement:
                    self.client_requests[state.client_id] = replacement
                else:
                    self.client_requests.pop(state.client_id, None)
            return True


    async def resume_voice_worker_request(
        self,
        request_id: str,
        *,
        client_id: str,
        session_id: str,
        websocket: Any,
        current_socket: Any,
        now: float | None = None,
        current_socket_check: Any = None,
    ) -> bool:
        """Rebind one live Voice lease after the same authenticated device reconnects.

        A request ID/session ID alone is never authority. The caller must be the
        currently authenticated socket for the original client, and the live
        session must be inside the short disconnect grace period. The per-request
        event lock makes the socket swap atomic with Worker event publication.
        """
        if websocket is None or current_socket is not websocket:
            return False
        if current_socket_check is not None:
            try:
                if not callable(current_socket_check) or current_socket_check() is not True:
                    return False
            except Exception:
                return False
        request_key = str(request_id or "")
        async with self.lock:
            state = self.requests.get(request_key)
        if state is None:
            return False
        async with state.worker_event_lock:
            if self.requests.get(request_key) is not state:
                return False
            if current_socket_check is not None:
                try:
                    if not callable(current_socket_check) or current_socket_check() is not True:
                        return False
                except Exception:
                    return False
            try:
                current_time = time.monotonic() if now is None else float(now)
            except (TypeError, ValueError):
                return False
            if not math.isfinite(current_time):
                return False
            if (
                state.client_id != str(client_id or "")
                or state.terminal_event_type is not None
                or state.completed_mono is not None
                or state.diagnostics.get("voice_session_id") != str(session_id or "")
            ):
                return False
            # The background may finish its page probe just after a brand-new
            # call was dispatched on this already-current socket. That is not
            # a rebind, but the exact live lease is already owned here.
            if state.dispatch_socket is websocket and current_socket is websocket:
                return state.diagnostics.get("voice_worker_disconnected") is not True
            if (
                state.diagnostics.get("voice_worker_disconnected") is not True
                or state.dispatch_socket is None
                or state.dispatch_socket is websocket
                or state.diagnostics.get("voice_worker_resume_deadline_mono") is None
            ):
                return False
            try:
                deadline = float(state.diagnostics["voice_worker_resume_deadline_mono"])
            except (TypeError, ValueError):
                return False
            if not math.isfinite(deadline) or current_time >= deadline:
                return False
            state.dispatch_socket = websocket
            state.diagnostics["voice_worker_disconnected"] = False
            state.diagnostics["voice_worker_resumed_at_mono"] = current_time
            state.diagnostics["voice_worker_resume_count"] = (
                int(state.diagnostics.get("voice_worker_resume_count") or 0) + 1
            )
            state.diagnostics.pop("voice_worker_resume_deadline_mono", None)
            state.voice_worker_reconnected.set()
            return True

    async def publish_worker_event(
        self,
        request_id: str,
        event: dict[str, Any],
        *,
        client_id: str,
        websocket: Any,
        current_socket: Any,
        lock_held: bool = False,
        current_socket_check: Any = None,
    ) -> bool:
        """Publish only from the current socket that owns the request lease.

        The per-request lock is shared with Voice resume. Callers that must
        journal an event before publication may hold the same lock across both
        operations and set lock_held=True to avoid reacquiring it.
        """
        if websocket is None or current_socket is not websocket:
            return False
        if current_socket_check is not None:
            try:
                if not callable(current_socket_check) or current_socket_check() is not True:
                    return False
            except Exception:
                return False
        state = self.requests.get(request_id)
        if state is None:
            return False

        async def publish_locked() -> bool:
            if self.requests.get(request_id) is not state:
                return False
            if current_socket_check is not None:
                try:
                    if not callable(current_socket_check) or current_socket_check() is not True:
                        return False
                except Exception:
                    return False
            if not state.owns_dispatch_socket(client_id, websocket, current_socket):
                return False
            source_event_id = str(event.get("worker_event_id") or "").strip()[:180]
            if source_event_id and source_event_id in state.worker_event_ids:
                return True
            accepted = await self.publish(request_id, event)
            if accepted and source_event_id:
                state.worker_event_ids.add(source_event_id)
                if len(state.worker_event_ids) > 8192:
                    state.worker_event_ids.pop()
            return accepted

        if lock_held:
            return await publish_locked()
        async with state.worker_event_lock:
            return await publish_locked()

    async def publish(self, request_id: str, event: dict[str, Any]) -> bool:
        state = self.requests.get(request_id)
        if not state:
            return False
        event_type = event.get("type")
        if state.terminal_event_type is not None or state.completed_mono is not None:
            # Ignore EVERY event after a Worker terminal or a server-owned
            # terminal cutoff (for example, an API timeout). A late Worker
            # completion must not overturn an already finalized API response.
            return False
        now = time.monotonic()
        if event_type in {"chat.diagnostics", "image.diagnostics"}:
            diagnostics = event.get("diagnostics")
            if isinstance(diagnostics, dict):
                _merge_request_v6_dispatch_diagnostics(state.diagnostics, diagnostics)
                if (event_type == "chat.diagnostics"
                        and diagnostics.get("worker_content_dispatch_ack_v1") is True
                        and diagnostics.get("worker_content_dispatch_ack_source")
                        == "background-tabs-sendMessage-request-v6"):
                    state.worker_content_ack_mono = state.worker_content_ack_mono or now
                    state.diagnostics["worker_content_dispatch_ack_received"] = True
        elif event_type in {"chat.started", "image.started"}:
            state.response_started_mono = state.response_started_mono or now
            state.browser_started_mono = state.browser_started_mono or state.response_started_mono
            diagnostics = event.get("diagnostics")
            if isinstance(diagnostics, dict):
                _merge_request_v6_dispatch_diagnostics(state.diagnostics, diagnostics)
        elif event_type == "chat.delta":
            state.first_token_mono = state.first_token_mono or now
            delta = str(event.get("delta") or "")
            state.text += delta
        elif event_type == "chat.snapshot":
            state.first_token_mono = state.first_token_mono or now
            state.text, snapshot_source = _monotonic_text(state.text, str(event.get("text") or ""))
            state.diagnostics["snapshot_text_source"] = snapshot_source
            state.diagnostics["snapshot_text_chars"] = len(state.text)
        elif event_type in {"chat.tool.call", "chat.tool.result"}:
            # Tool activity is presentation progress only. Normalize it before
            # queueing so page-originated metadata cannot inflate or poison the
            # request stream, and never let it mutate answer text or finality.
            tool_name = re.sub(r"[^A-Za-z0-9_.:-]", "_",
                               str(event.get("tool_name") or "tool").strip())[:80] or "tool"
            call_id = re.sub(r"[^A-Za-z0-9_.:-]", "",
                             str(event.get("call_id") or event.get("id") or event.get("tool_call_id") or ""))[:128]
            result_id = re.sub(r"[^A-Za-z0-9_.:-]", "",
                               str(event.get("result_id") or ""))[:128]
            raw_status = str(event.get("status") or "").lower()
            status = {
                "in_progress": "running", "pending": "running", "running": "running",
                "streaming": "running", "finished_successfully": "completed",
                "completed": "completed", "failed": "failed", "error": "failed",
                "cancelled": "cancelled",
            }.get(raw_status, "running" if event_type == "chat.tool.call" else "completed")
            field_name = "arguments" if event_type == "chat.tool.call" else "output"
            content = event.get(field_name)
            normalized = {
                "type": event_type, "tool_name": tool_name, "call_id": call_id,
                "status": status, field_name: content[:8000] if isinstance(content, str) else "",
            }
            if result_id:
                normalized["result_id"] = result_id
            # Citation metadata is attached only to the Web Chat presentation
            # lane. Ordinary Mode 2 SDK streams must not receive UI-only sources.
            if state.mode1_web_chat:
                references = normalize_tool_references([
                    *extract_tool_references(event.get("metadata")),
                    *normalize_tool_references(event.get("references")),
                ])
                if references:
                    normalized["references"] = references
                    state.references = normalize_tool_references([
                        *state.references, *references,
                    ])
            event_cursor = event.get("event_id")
            if isinstance(event_cursor, int) and event_cursor > 0:
                normalized["event_id"] = event_cursor
            event = normalized
        elif event_type == "chat.references":
            # Final-message citation metadata is an auxiliary Mode 1 lane.
            # It may enrich a reply but can never change answer text or finality.
            if not state.mode1_web_chat:
                return True
            references = normalize_tool_references([
                *extract_tool_references(event.get("metadata")),
                *normalize_tool_references(event.get("references")),
            ])
            if not references:
                return True
            state.references = normalize_tool_references([
                *state.references, *references,
            ])
            reference_event_id = event.get("event_id")
            event = {
                "type": "chat.references",
                "message_id": str(event.get("message_id") or "")[:128],
                "references": references,
            }
            if isinstance(reference_event_id, int) and reference_event_id > 0:
                event["event_id"] = reference_event_id
        elif event_type == "chat.completed":
            if state.mode1_web_chat:
                terminal_references = normalize_tool_references([
                    *extract_tool_references(event.get("metadata")),
                    *normalize_tool_references(event.get("references")),
                ])
                if terminal_references:
                    state.references = normalize_tool_references([
                        *state.references, *terminal_references,
                    ])
                if state.references:
                    event = {**event, "references": state.references}
            state.terminal_event_type = str(event_type)
            state.completed_mono = now
            state.diagnostics.update(_terminal_provenance(event))
            final, source = _terminal_text(state.text, str(event.get("text") or ""))
            state.text = final
            state.diagnostics["terminal_text_authority"] = "request-controller"
            state.diagnostics["terminal_text_source"] = source
            state.diagnostics["terminal_text_chars"] = len(final)
            if state.final_future and not state.final_future.done():
                state.final_future.set_result(final)
        elif event_type == "image.completed":
            state.terminal_event_type = str(event_type)
            state.completed_mono = now
        elif event_type in {"chat.error", "chat.cancelled", "image.error", "image.cancelled"}:
            # Worker dispatch failures carry the only evidence of which
            # pre-browser stage stalled. Preserve a strict, bounded allowlist
            # before this terminal event closes the request.
            state.diagnostics.update(_worker_dispatch_failure_provenance(event))
            error_provenance = _worker_terminal_error_provenance(event)
            capture_scope_key = "response_recovery_capture_scope_v1"
            capture_scope = error_provenance.pop(capture_scope_key, None)
            abort_evidence = state.diagnostics.get("network_stream_abort_evidence_v1")
            raw_diagnostics = event.get("diagnostics")
            if (state.mode1_web_chat and capture_scope is not None
                    and isinstance(abort_evidence, dict) and abort_evidence.get("phase") == "error"
                    and isinstance(raw_diagnostics, dict)
                    and abort_evidence.get("stream_id") == raw_diagnostics.get("network_stream_id")):
                # Server diagnostic only: state.diagnostics is rendered into
                # some API responses and recovery projections.
                logging.getLogger(__name__).info(
                    "Mode 1 aborted capture scope request_id=%s mode=%s parts=%d outside=%d ancestors=%d",
                    request_id, capture_scope["mode"], capture_scope["parts"],
                    capture_scope["outside"], capture_scope["ancestors"],
                )
            state.diagnostics.update(error_provenance)
            if event_type == "chat.error":
                # The archived list can be pinned to a pre-terminal snapshot.
                # Leave bounded, content-free evidence in runtime logs too.
                stages = state.diagnostics.get("request_v6_dispatch_stage_evidence_v1")
                stages = stages if isinstance(stages, dict) else {}
                failed_stage = next((name for name in _REQUEST_V6_DISPATCH_STAGES
                                     if isinstance(stages.get(name), dict)
                                     and stages[name].get("status") == "failed"), None)
                failure_code = error_provenance.get("worker_terminal_error_code")
                if failure_code not in {
                    "composer_writer_timeout", "composer_not_verified", "composer_dirty",
                    "composer_window_creation_timeout", "composer_window_recovery_timeout",
                    "composer_wait_timeout", "composer_foreground_lost", "composer_send_not_ready",
                    "composer_send_unconfirmed", "upstream_http_403",
                    "response_boundary_unverified", "network_stream_unverified_terminal",
                }:
                    failure_code = "unknown"
                logging.getLogger(__name__).warning(
                    "Worker chat.error request_id=%s stage=%s code=%s",
                    request_id, failed_stage or "unknown",
                    failure_code,
                )
                if failure_code == "composer_send_unconfirmed" and "submit_visible_notice_v1" in error_provenance:
                    logging.getLogger(__name__).info(
                        "Worker submit notice observation request_id=%s classification=%s baseline_seen=%s",
                        request_id, error_provenance["submit_visible_notice_v1"],
                        error_provenance.get("submit_visible_notice_baseline_seen"),
                    )
            state.diagnostics["worker_terminal_event_type"] = str(event_type)
            state.terminal_event_type = str(event_type)
            state.completed_mono = now
            message = str(
                state.diagnostics.get("worker_terminal_error_message") or "Request failed"
            )
            # Do not let raw Worker error strings leak into the API queue or
            # durable Mode 1 event journal after diagnostics have been redacted.
            safe_event_diagnostics = {
                key: value for key, value in error_provenance.items()
                if key not in {
                    "worker_terminal_error_code", "worker_terminal_error_message",
                }
            }
            event = {**event, "error": message, "diagnostics": safe_event_diagnostics}
            if "reason" in event:
                event["reason"] = message
            safe_error_code = error_provenance.get("worker_terminal_error_code")
            event.pop("code", None)
            if safe_error_code:
                event["error_code"] = safe_error_code
            else:
                event.pop("error_code", None)
            if state.final_future and not state.final_future.done():
                state.final_future.set_exception(RuntimeError(message))
        if state.mode1_web_chat and state.mode1_owner_key_id and self.event_journal is not None:
            try:
                event_id = await self.event_journal.append_worker_event(
                    request_id, state.mode1_owner_key_id, event,
                )
                if event_id:
                    event = {**event, "event_id": event_id}
                    state.last_event_id = max(state.last_event_id, int(event_id))
                    if event_type in {"chat.completed", "chat.error", "chat.cancelled", "image.completed", "image.error", "image.cancelled"}:
                        state.diagnostics["web_chat_worker_terminal_journaled_type"] = str(event_type)
                        state.diagnostics["web_chat_worker_terminal_journaled_event_id"] = int(event_id)
            except Exception as error:
                # Keep the live Worker/Broker terminal authoritative. A failed
                # sidecar journal is surfaced for recovery diagnostics rather
                # than dropping a valid Worker event or changing Mode 2.
                state.diagnostics["web_chat_event_journal_error"] = type(error).__name__
        await state.queue.put(event)
        return True
