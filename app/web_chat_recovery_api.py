"""W-04: owner-scoped snapshot recovery for disconnected Web Chat turns.

This endpoint observes the existing request-v6/Broker/Telemetry authorities.
It never redispatches a generation and never infers completion from transport EOF.
"""
from __future__ import annotations

from typing import Any

import asyncio
import json
import logging
import re
import time

from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse

from .admin_auth import same_origin_admin_request
from .user_commerce import USER_SESSION_COOKIE


logger = logging.getLogger(__name__)


_REQUEST_ID_RE = re.compile(r"^req_[A-Za-z0-9_-]{8,120}$")
_TERMINAL = {"completed", "error", "cancelled", "stalled"}
_PRIVATE_HEADERS = {"Cache-Control": "private, no-store", "Vary": "Cookie"}


def _http_error(status_code: int, detail: str) -> None:
    raise HTTPException(status_code=status_code, detail=detail, headers=_PRIVATE_HEADERS)


# Match the durable Web Chat provisional/archive and assistant message budget.
# The former 50k forensic projection silently discarded recoverable text at
# the HTTP/SSE boundary even when the journal still held the entire answer.
_RECOVERY_PARTIAL_TEXT_CHARS = 256_000


def _best_partial_text(*values: Any) -> str:
    """Choose the longest bounded unverified candidate without concatenating streams."""
    longest = max(
        (value for value in values if isinstance(value, str) and value),
        key=len, default="",
    )
    return longest[:_RECOVERY_PARTIAL_TEXT_CHARS]


def _terminal_failure_fields(row: dict, snapshot: dict) -> dict:
    """Keep system fallback and owner-bound unverified fragments separate."""
    fallback = (
        str(row.get("web_chat_fallback_text") or "")[:50_000]
        if row.get("web_chat_fallback_available") is True else ""
    )
    partial = _best_partial_text(
        row.get("response_text_provisional"),
        snapshot.get("delivered_text"),
        snapshot.get("worker_partial_text"),
        snapshot.get("native_partial_text"),
    )
    return {
        "partial_text": partial,
        "partial_text_available": bool(partial),
        "partial_text_unverified": bool(partial),
        "fallback_text": fallback,
        "fallback_text_available": bool(fallback),
        # Failed responses recovered through a compacted reset or terminal
        # cursor carry the same archived timing as ordinary delivery and GET.
        # Never infer a duration from the reconnect or journal event time.
        "started_at": row.get("recorded_at"),
        "finished_at": row.get("finished_at"),
    }


def _completed_delivery_text(row: dict, snapshot: dict) -> str:
    """Prefer the exact persisted Web Chat projection over canonical telemetry text."""
    canonical = str(row.get("response_text") or "")
    delivered = snapshot.get("delivered_text")
    if (
        snapshot.get("terminal_status") == "completed"
        and snapshot.get("delivered_text_truncated") is not True
        and isinstance(delivered, str)
        and (delivered or not canonical)
    ):
        return delivered
    return canonical


def _completed_recovery_body(row: dict, snapshot: dict) -> dict:
    """A completed receipt is not itself proof that an answer body is available."""
    available = (
        bool(row.get("response_text_available")) and bool(row.get("response_text"))
    ) or (
        snapshot.get("terminal_status") == "completed"
        and isinstance(snapshot.get("delivered_text"), str)
    )
    # SSE must omit absent text so legacy clients fetch the same-request GET
    # rather than interpreting an empty or unverified body as canonical.
    return {"response_text": _completed_delivery_text(row, snapshot)} if available else {}


async def cancel_owned_chat_request(app, accounts, owner: str, request_id: str, *,
                                    expected_key_id: str | None = None, wait_for_admission: bool = True) -> dict:
    """Internal shared cancellation. Ownership and exact Worker socket remain mandatory."""
    telemetry = getattr(app.state, "telemetry", None)
    broker = getattr(app.state, "broker", None)
    registry = getattr(app.state, "registry", None)
    if telemetry is None or broker is None or registry is None:
        _http_error(503, "request cancellation unavailable")

    row = telemetry.get(request_id)
    if row is None:
        _http_error(404, "request not found")
    key_id = str(row.get("api_key_id") or "")
    if not key_id or (expected_key_id is not None and expected_key_id != key_id) or not accounts.owns_key(owner, key_id):
        _http_error(404, "request not found")

    lock = getattr(app.state, "web_chat_cancel_lock", None)
    if lock is None:
        _http_error(503, "request cancellation unavailable")
    queued_signal = None
    async with lock:
        row = telemetry.get(request_id)
        if row is None:
            _http_error(404, "request not found")
        key_id = str(row.get("api_key_id") or "")
        if not key_id or (expected_key_id is not None and expected_key_id != key_id) or not accounts.owns_key(owner, key_id):
            _http_error(404, "request not found")

        status = str(row.get("status") or "unknown").lower()
        if status in _TERMINAL:
            return {
                "request_id": request_id,
                "status": status,
                "terminal": True,
                "active": False,
                "cancel_requested": False,
                "already_terminal": True,
            }
        if status == "queued":
            signal = getattr(app.state, "web_chat_cancel_events", {}).get(request_id)
            if signal is None:
                _http_error(409, "request is not awaiting cancellable Web Chat admission")
            already_requested = signal.requested.is_set()
            signal.requested.set()
            queued_signal = (signal, already_requested)
        elif status != "running":
            _http_error(409, "request is not currently dispatched to a Worker")
        else:
            state = broker.requests.get(request_id)
            if state is None:
                _http_error(409, "active request state is unavailable")
            if getattr(state, "terminal_event_type", None):
                return {
                    "request_id": request_id,
                    "status": "finalizing",
                    "terminal": False,
                    "active": True,
                    "cancel_requested": False,
                    "already_terminal": True,
                }

            client_id = str(getattr(state, "client_id", "") or "")
            if not client_id:
                _http_error(409, "request Worker assignment is unavailable")
            diagnostics = getattr(state, "diagnostics", None)
            if not isinstance(diagnostics, dict):
                diagnostics = {}
                state.diagnostics = diagnostics
            if diagnostics.get("web_chat_cancel_requested") is True:
                return {
                    "request_id": request_id,
                    "status": "cancellation_requested",
                    "terminal": False,
                    "active": True,
                    "cancel_requested": True,
                    "already_requested": True,
                }

            # This is only a signal to the assigned Worker. The Worker emits
            # the terminal event and RequestBroker remains the sole owner.
            diagnostics["web_chat_cancel_requested"] = True
            try:
                await registry.send(
                    client_id, {"type": "chat.cancel", "request_id": request_id}
                )
            except Exception:
                diagnostics.pop("web_chat_cancel_requested", None)
                _http_error(409, "request cancellation could not be delivered to its Worker")
            return {
                "request_id": request_id,
                "status": "cancellation_requested",
                "terminal": False,
                "active": True,
                "cancel_requested": True,
                "already_requested": False,
            }

    if queued_signal is not None:
        signal, already_requested = queued_signal
        if not wait_for_admission:
            return {"request_id":request_id,"status":"cancellation_requested","terminal":False,"active":True,"cancel_requested":True,"queued":True}
        try:
            await asyncio.wait_for(signal.finalized.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            pass
        latest = telemetry.get(request_id) or {}
        latest_status = str(latest.get("status") or "queued").lower()
        if latest_status in _TERMINAL:
            return {
                "request_id": request_id,
                "status": latest_status,
                "terminal": True,
                "active": False,
                "cancel_requested": False,
                "already_requested": already_requested,
                "queued": True,
            }
        return {
            "request_id": request_id,
            "status": "cancellation_requested",
            "terminal": False,
            "active": True,
            "cancel_requested": True,
            "already_requested": already_requested,
            "queued": True,
        }

def install_web_chat_recovery_api(app: FastAPI) -> FastAPI:
    if getattr(app.state, "web_chat_recovery_api_installed", False):
        return app
    app.state.web_chat_recovery_api_installed = True

    def current_user(request: Request):
        accounts = getattr(request.app.state, "user_accounts", None)
        if accounts is None:
            _http_error(503, "user account service unavailable")
        user = accounts.authenticate(request.cookies.get(USER_SESSION_COOKIE))
        if not user:
            _http_error(401, "user login required")
        return accounts, user

    @app.get("/api/user/chat/requests/{request_id}/recovery")
    async def recover_chat_request(
        request_id: str, request: Request, response: Response,
    ) -> dict:
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Vary"] = "Cookie"
        if not _REQUEST_ID_RE.fullmatch(request_id):
            _http_error(404, "request not found")

        accounts, user = current_user(request)
        telemetry = getattr(request.app.state, "telemetry", None)
        broker = getattr(request.app.state, "broker", None)
        if telemetry is None or broker is None:
            _http_error(503, "request recovery unavailable")

        row = await asyncio.to_thread(telemetry.get_archived, request_id)
        if row is None:
            _http_error(404, "request not found")
        key_id = str(row.get("api_key_id") or "")
        # Deliberately conceal both unknown and non-owned request IDs.
        if not key_id or not accounts.owns_key(str(user["user_id"]), key_id):
            _http_error(404, "request not found")

        status = str(row.get("status") or "unknown").lower()
        state = broker.requests.get(request_id)
        updated_at = row.get("updated_at") or row.get("recorded_at")
        journal = getattr(request.app.state, "web_chat_event_journal", None)
        journal_snapshot = {}
        if journal is not None:
            try:
                journal_snapshot = await journal.snapshot(request_id, key_id)
            except Exception:
                journal_snapshot = {}
        last_event_id = int(journal_snapshot.get("last_event_id") or 0)

        if status == "completed":
            body = _completed_recovery_body(row, journal_snapshot)
            available = "response_text" in body
            return {
                "request_id": request_id,
                "status": "completed",
                "terminal": True,
                "recoverable": False,
                "active": False,
                "response_text": body.get("response_text", ""),
                "response_text_available": available,
                "references": journal_snapshot.get("references") if isinstance(journal_snapshot.get("references"), list) else [],
                "last_event_id": last_event_id,
                "updated_at": updated_at,
                "started_at": row.get("recorded_at"),
                "finished_at": row.get("finished_at"),
            }

        if status in _TERMINAL:
            # Failed/aborted/stalled candidate text is never promoted to a
            # completed reply. A clearly labelled partial copy is available
            # so the user can retain work after a process restart.
            return {
                "request_id": request_id,
                "status": status,
                "terminal": True,
                "recoverable": False,
                "active": False,
                "response_text": "",
                "response_text_available": False,
                **_terminal_failure_fields(row, journal_snapshot),
                "last_event_id": last_event_id,
                "error_code": "request_" + status,
                "updated_at": updated_at,
                "started_at": row.get("recorded_at"),
                "finished_at": row.get("finished_at"),
            }

        if status == "recovering":
            # A prior server process lost its in-memory Broker lease. Keep the
            # same request open briefly for the extension's durable terminal
            # outbox; never POST or dispatch a replacement generation.
            # Worker deltas and already-delivered chunks are durable even when
            # the Telemetry provisional projection was not written before the
            # process exited. Expose them as explicitly unverified partial text
            # so the reconnecting UI does not appear blank during the grace.
            recovery_partial_text = _best_partial_text(
                row.get("response_text_provisional"),
                journal_snapshot.get("delivered_text"),
                journal_snapshot.get("worker_partial_text"),
                journal_snapshot.get("native_partial_text"),
            )
            return {
                "request_id": request_id,
                "status": "recovering",
                "terminal": False,
                "recoverable": True,
                "active": True,
                "phase": "reconnecting",
                "retry_after_ms": 500,
                "last_event_id": last_event_id,
                "response_text": "",
                "response_text_available": False,
                "partial_text": recovery_partial_text,
                "partial_text_available": bool(recovery_partial_text),
                "partial_text_unverified": bool(recovery_partial_text),
                "references": journal_snapshot.get("references") if isinstance(journal_snapshot.get("references"), list) else [],
                "updated_at": updated_at,
            }

        if status == "queued":
            # The request may be waiting for Worker admission before a Broker
            # state exists. Keep polling the same request; never POST it again.
            return {
                "request_id": request_id,
                "status": "queued",
                "terminal": False,
                "recoverable": True,
                "active": True,
                "phase": "admission",
                "response_text": "",
                "response_text_available": False,
                "retry_after_ms": 1000,
                "last_event_id": last_event_id,
                "updated_at": updated_at,
            }

        if status == "running" and state is not None:
            terminal_seen = bool(getattr(state, "terminal_event_type", None))
            # If the replay stream is unavailable, the GET polling fallback
            # must still expose already durable, owner-scoped Mode 1 progress.
            # Never project a journal terminal ahead of authoritative telemetry.
            active_partial = ""
            active_references = []
            if row.get("web_chat_mode") is True and not journal_snapshot.get("terminal_status"):
                active_references = journal_snapshot.get("references")
                if not isinstance(active_references, list):
                    active_references = []
                active_partial = _best_partial_text(
                    row.get("response_text_provisional"),
                    journal_snapshot.get("delivered_text"),
                    journal_snapshot.get("worker_partial_text"),
                    journal_snapshot.get("native_partial_text"),
                )
            return {
                "request_id": request_id,
                "status": "running",
                "terminal": False,
                "recoverable": True,
                "active": True,
                "phase": "finalizing" if terminal_seen else "generating",
                "response_text": "",
                "response_text_available": False,
                **({"partial_text": active_partial, "partial_text_available": True,
                    "partial_text_unverified": True} if active_partial else {}),
                # The bounded owner journal already retains these references,
                # even when the original event has been compacted away.
                **({"references": active_references} if active_references else {}),
                "retry_after_ms": 1000,
                "last_event_id": last_event_id,
                "updated_at": updated_at,
            }

        # A stalled journal terminal may already be durable while the
        # corresponding telemetry projection failed. Retry that exact
        # fail-closed projection here so the browser's polling fallback can
        # finish recovery after a nonterminal recovery.pending SSE frame.
        if status == "running" and state is None and journal_snapshot.get("terminal_status") == "stalled":
            partial_text = _best_partial_text(
                row.get("response_text_provisional"),
                journal_snapshot.get("delivered_text"),
                journal_snapshot.get("worker_partial_text"),
                journal_snapshot.get("native_partial_text"),
            )
            diagnostics = row.get("diagnostics")
            diagnostics = dict(diagnostics) if isinstance(diagnostics, dict) else {}
            diagnostics.update({
                "web_chat_request_recovery": "broker-state-lost-during-replay",
                "web_chat_event_replay_available": bool(last_event_id),
                "web_chat_partial_text_unverified": bool(partial_text),
            })
            try:
                saved = await telemetry.upsert({
                    **row,
                    "status": "stalled",
                    "response_text": partial_text,
                    "response_text_available": False,
                    "error": "The active Web Chat Broker lease is unavailable; no generation was redispatched",
                    "diagnostics": diagnostics,
                }, reconcile_running=True)
                if not saved or saved.get("status") != "stalled":
                    return {
                        "request_id": request_id, "status": "recovering",
                        "terminal": False, "recoverable": True, "active": True,
                        "phase": "rechecking_terminal", "retry_after_ms": 500,
                        "partial_text": partial_text,
                        "partial_text_available": bool(partial_text),
                        "partial_text_unverified": bool(partial_text),
                        "last_event_id": last_event_id, "updated_at": updated_at,
                    }
            except Exception:
                logger.exception(
                    "Unable to reconcile stalled Web Chat recovery request_id=%s",
                    request_id,
                )
                return {
                    "request_id": request_id,
                    "status": "recovering",
                    "terminal": False,
                    "recoverable": True,
                    "active": True,
                    "phase": "persisting_terminal",
                    "retry_after_ms": 500,
                    "partial_text": partial_text,
                    "partial_text_available": bool(partial_text),
                    "partial_text_unverified": bool(partial_text),
                    "last_event_id": last_event_id,
                    "updated_at": updated_at,
                }
            return {
                "request_id": request_id,
                "status": "stalled",
                "terminal": True,
                "recoverable": False,
                "active": False,
                "response_text": "",
                "response_text_available": False,
                "partial_text": partial_text,
                "partial_text_available": bool(partial_text),
                "partial_text_unverified": bool(partial_text),
                "last_event_id": last_event_id,
                "error_code": "request_stalled",
                "updated_at": saved.get("updated_at") or updated_at,
                "started_at": saved.get("recorded_at"),
                "finished_at": saved.get("finished_at"),
            }

        # A running telemetry row with no Broker state and no durable stalled
        # terminal is not safe to replay.
        return {
            "request_id": request_id,
            "status": "unknown",
            "terminal": False,
            "recoverable": False,
            "active": False,
            "error_code": "active_request_state_unavailable",
            "response_text": "",
            "response_text_available": False,
            "updated_at": updated_at,
        }


    @app.get("/api/user/chat/requests/{request_id}/events")
    async def replay_chat_request_events(
        request_id: str,
        request: Request,
        response: Response,
        after: int = Query(default=0, ge=0),
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    ) -> StreamingResponse:
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Vary"] = "Cookie"
        if not _REQUEST_ID_RE.fullmatch(request_id):
            _http_error(404, "request not found")
        accounts, user = current_user(request)
        telemetry = getattr(request.app.state, "telemetry", None)
        broker = getattr(request.app.state, "broker", None)
        journal = getattr(request.app.state, "web_chat_event_journal", None)
        if telemetry is None or broker is None or journal is None:
            _http_error(503, "request replay unavailable")
        row = await asyncio.to_thread(telemetry.get_archived, request_id)
        if row is None:
            _http_error(404, "request not found")
        key_id = str(row.get("api_key_id") or "")
        if not key_id or not accounts.owns_key(str(user["user_id"]), key_id):
            _http_error(404, "request not found")

        async def latest_owned_row() -> dict | None:
            # The bounded recent deque is a display cache, not request
            # authority. On eviction, read the exact durable indexed ID off
            # the event loop; never fall back to the initial running row.
            latest = telemetry.get(request_id)
            if latest is None:
                latest = await asyncio.to_thread(telemetry.get_archived, request_id)
            if (not latest or str(latest.get("api_key_id") or "") != key_id
                    or not accounts.owns_key(str(user["user_id"]), key_id)):
                return None
            return latest

        cursor = int(after)
        if last_event_id is not None and last_event_id.strip():
            try:
                header_cursor = int(last_event_id.strip())
            except ValueError:
                _http_error(400, "invalid Last-Event-ID")
            if header_cursor < 0:
                _http_error(400, "invalid Last-Event-ID")
            cursor = max(cursor, header_cursor)

        # A reconnect cursor is client-supplied state, not an authority. If a
        # stale/corrupt browser sends an ID beyond this request's durable
        # journal head, clamp it to the current head so subsequent events are
        # not silently skipped while the request is still running.
        journal_head = await journal.snapshot(request_id, key_id)
        cursor = min(cursor, max(0, int(journal_head.get("last_event_id") or 0)))
        start_cursor = cursor

        async def replay():
            cursor = start_cursor
            last_heartbeat = time.monotonic()
            tick = 0
            while True:
                tick += 1
                # This stream may remain open for a long-running generation.
                # Revalidate the HttpOnly session and API-key ownership just as
                # the native-content stream does; a logout, revoked session or
                # detached key must stop further private event delivery.
                if tick % 40 == 0:
                    refreshed = accounts.authenticate(
                        request.cookies.get(USER_SESSION_COOKIE)
                    )
                    if (
                        not refreshed
                        or str(refreshed.get("user_id") or "") != str(user["user_id"])
                        or not accounts.owns_key(str(user["user_id"]), key_id)
                    ):
                        return
                page = await journal.events_after(request_id, key_id, cursor, limit=128)
                first_id = page.get("first_event_id")
                last_id = int(page.get("last_event_id") or 0)
                # The lost-lease path writes the journal first. A reconnect
                # during a failed telemetry write must retry reconciliation
                # below instead of leaking the journal's stalled marker via
                # normal replay or a compacted reset with a terminal cursor.
                compacted_gap = first_id is not None and cursor < int(first_id) - 1
                snapshot = await journal.snapshot(request_id, key_id) if compacted_gap else {}
                journal_status = snapshot.get("terminal_status") if compacted_gap else page.get("terminal_status")
                reconcile_pending_stall = False
                if journal_status == "stalled" and broker.requests.get(request_id) is None:
                    latest = await latest_owned_row()
                    if latest is None:
                        return
                    reconcile_pending_stall = (
                        str(latest.get("status") or "").lower() == "running"
                        and broker.requests.get(request_id) is None
                    )
                if not reconcile_pending_stall and compacted_gap:
                    latest_row = await latest_owned_row()
                    if latest_row is None:
                        return
                    status_value = str(snapshot.get("terminal_status") or "")
                    if status_value == "completed":
                        payload = {
                            "status": "completed",
                            "terminal": True,
                            **_completed_recovery_body(latest_row, snapshot),
                            "started_at": latest_row.get("recorded_at"),
                            "finished_at": latest_row.get("finished_at"),
                            "references": snapshot.get("references") if isinstance(snapshot.get("references"), list) else [],
                        }
                    elif status_value in {"stalled", "error", "cancelled"}:
                        # A generic journal delivery error can precede the
                        # durable stalled classification. Project only this
                        # known failure-to-failure transition; never promote
                        # a journal failure into success or rewrite the journal.
                        if (status_value == "error"
                                and str(latest_row.get("status") or "").lower() == "stalled"):
                            status_value = "stalled"
                        payload = {
                            "status": status_value,
                            "terminal": True,
                            **_terminal_failure_fields(latest_row, snapshot),
                        }
                    else:
                        latest_status = str(latest_row.get("status") or "running").lower()
                        # The owner GET already exposes a durable archive checkpoint
                        # during recovery and active Mode 1. Compaction must not
                        # hide that existing (still unverified) evidence.
                        archive_partial = (
                            latest_row.get("response_text_provisional")
                            if latest_status == "recovering" or (
                                latest_status == "running" and latest_row.get("web_chat_mode") is True
                                and not snapshot.get("terminal_status")
                            ) else None
                        )
                        partial_text = _best_partial_text(
                            archive_partial,
                            snapshot.get("delivered_text"),
                            snapshot.get("worker_partial_text"),
                            snapshot.get("native_partial_text"),
                        )
                        payload = {
                            "status": latest_status
                            if latest_status in {"queued", "running", "recovering"}
                            else "reset",
                            "terminal": False,
                        }
                        if partial_text:
                            payload["partial_text"] = partial_text
                            payload["partial_text_unverified"] = True
                        # The reset may be the only surviving copy of references
                        # from compacted events. Carry the existing owner-bound
                        # summary, without promoting the active reply to final.
                        refs = snapshot.get("references")
                        if isinstance(refs, list) and refs:
                            payload["references"] = refs
                    reset_event_id = last_id if payload.get("terminal") is True else int(first_id) - 1
                    yield (
                        f"id: {reset_event_id}\nevent: replay.reset\ndata: "
                        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                        + "\n\n"
                    )
                    if payload.get("terminal") is True:
                        return
                    cursor = int(first_id) - 1

                events = page.get("events") if isinstance(page.get("events"), list) and not reconcile_pending_stall else []
                latest_row = await latest_owned_row()
                if latest_row is None:
                    return
                latest_status = str(latest_row.get("status") or "").lower()
                recovering_after_restart = latest_status == "recovering"
                replay_running = latest_status in {"queued", "running"}
                recovery_partial_sent = False
                legacy_worker_snapshot_sent = False
                for item in events:
                    sequence = int(item.get("id") or 0)
                    if sequence <= cursor:
                        continue
                    cursor = sequence
                    event_type = str(item.get("type") or "")
                    payload = item.get("data") if isinstance(item.get("data"), dict) else {}
                    references_in_partial_snapshot = False
                    if (
                        recovering_after_restart and not recovery_partial_sent
                        and event_type in {"worker.delta", "worker.snapshot", "worker.terminal"}
                    ):
                        # Worker-side events were intentionally not replayed as
                        # user-visible content during normal delivery. After a
                        # process restart, however, the browser has no live
                        # Broker stream. Send one bounded journal snapshot per
                        # page so the user sees provisional progress while the
                        # durable Worker terminal outbox is being reconciled.
                        snapshot = await journal.snapshot(request_id, key_id)
                        partial_text = _best_partial_text(
                            latest_row.get("response_text_provisional"),
                            snapshot.get("delivered_text"),
                            snapshot.get("worker_partial_text"),
                            snapshot.get("native_partial_text"),
                        )
                        if partial_text:
                            partial_payload = {
                                "partial_text": partial_text,
                                "partial_text_unverified": True,
                            }
                            snapshot_references = snapshot.get("references")
                            terminal_references = payload.get("references")
                            if isinstance(snapshot_references, list) and snapshot_references:
                                partial_payload["references"] = snapshot_references
                                if event_type == "worker.terminal":
                                    partial_payload["message_id"] = str(payload.get("message_id") or "")[:128]
                                references_in_partial_snapshot = True
                            elif event_type == "worker.terminal" and isinstance(terminal_references, list) and terminal_references:
                                partial_payload["references"] = terminal_references
                                partial_payload["message_id"] = str(payload.get("message_id") or "")[:128]
                                references_in_partial_snapshot = True
                            yield (
                                f"id: {sequence}\nevent: recovery.partial.snapshot\ndata: "
                                + json.dumps(
                                    partial_payload, ensure_ascii=False, separators=(",", ":"),
                                )
                                + "\n\n"
                            )
                        recovery_partial_sent = True
                    if event_type == "worker.terminal":
                        references = payload.get("references")
                        if isinstance(references, list) and references and not references_in_partial_snapshot:
                            event_type = "chat.references"
                            payload = {
                                "message_id": str(payload.get("message_id") or "")[:128],
                                "references": references,
                            }
                        else:
                            event_type = "cursor"
                            payload = {}
                    elif event_type == "worker.delta":
                        if replay_running and isinstance(payload.get("delta"), str):
                            offset = payload.get("offset")
                            if type(offset) is int and 0 <= offset <= 9_007_199_254_740_991:
                                event_type = "recovery.delta"
                                payload = {
                                    "delta": payload["delta"],
                                    "offset": offset,
                                    "partial_text_unverified": True,
                                }
                            else:
                                # Old journal rows lack an exact UTF-16 offset.
                                # Do not make the browser guess where a suffix
                                # belongs after reload. Project one bounded
                                # owner-scoped Worker snapshot per replay page;
                                # retain the original event cursors.
                                event_type = "cursor"
                                payload = {}
                                if not legacy_worker_snapshot_sent:
                                    legacy_worker_snapshot_sent = True
                                    snapshot = await journal.snapshot(request_id, key_id)
                                    partial_text = _best_partial_text(snapshot.get("worker_partial_text"))
                                    if partial_text:
                                        event_type = "recovery.partial.snapshot"
                                        payload = {
                                            "partial_text": partial_text,
                                            "partial_text_unverified": True,
                                        }
                        else:
                            event_type = "cursor"
                            payload = {}
                    elif event_type == "worker.snapshot":
                        if replay_running and isinstance(payload.get("text"), str):
                            event_type = "recovery.partial.snapshot"
                            payload = {
                                "partial_text": payload["text"],
                                "partial_text_unverified": True,
                            }
                        else:
                            event_type = "cursor"
                            payload = {}
                    elif event_type in {"delivery.error", "delivery.stalled", "delivery.cancelled"}:
                        snapshot = await journal.snapshot(request_id, key_id)
                        latest_row = await latest_owned_row()
                        if latest_row is None:
                            return
                        payload = {
                            **payload,
                            **_terminal_failure_fields(latest_row, snapshot),
                        }
                        # Match the owner recovery snapshot for the exact
                        # generic-error -> archived-stalled classification.
                        # Keep its sequence and all provisional/fallback data.
                        if (event_type == "delivery.error" and payload.get("status") == "error"
                                and str(latest_row.get("status") or "").lower() == "stalled"):
                            event_type = "delivery.stalled"
                            payload["status"] = "stalled"
                    if event_type in {"delivery.completed", "delivery.error", "delivery.cancelled", "delivery.stalled"}:
                        payload = {**payload, "started_at": latest_row.get("recorded_at"),
                                   "finished_at": latest_row.get("finished_at")}
                    yield (
                        f"id: {sequence}\nevent: {event_type}\ndata: "
                        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                        + "\n\n"
                    )
                    if event_type in {
                        "delivery.completed", "delivery.error",
                        "delivery.cancelled", "delivery.stalled",
                    }:
                        return

                latest = await latest_owned_row()
                if latest is None:
                    return
                latest_status = str(latest.get("status") or "unknown").lower()
                if latest_status in _TERMINAL:
                    snapshot = await journal.snapshot(request_id, key_id)
                    if latest_status == "completed" and snapshot.get("terminal_status") != "completed":
                        canonical_body = _completed_recovery_body(latest, snapshot)
                        canonical_text = canonical_body.get("response_text")
                        delivered_text = snapshot.get("delivered_text")
                        if (
                            isinstance(canonical_text, str)
                            and isinstance(delivered_text, str)
                            and delivered_text == canonical_text
                            and snapshot.get("delivered_text_truncated") is not True
                        ):
                            try:
                                # Repair the crash window between durable text
                                # chunks and the terminal cursor. Never publish
                                # a completed journal marker for a partial body.
                                await journal.append_delivery_terminal(
                                    request_id, key_id, len(canonical_text),
                                )
                                snapshot = await journal.snapshot(request_id, key_id)
                            except Exception:
                                logger.exception(
                                    "Unable to repair Web Chat delivery terminal request_id=%s",
                                    request_id,
                                )
                    if latest_status == "completed":
                        payload = {
                            "status": "completed",
                            "terminal": True,
                            **_completed_recovery_body(latest, snapshot),
                            "started_at": latest.get("recorded_at"),
                            "finished_at": latest.get("finished_at"),
                            "references": snapshot.get("references") if isinstance(snapshot.get("references"), list) else [],
                        }
                    else:
                        payload = {
                            "status": latest_status,
                            "terminal": True,
                            **_terminal_failure_fields(latest, snapshot),
                        }
                    yield (
                        f"id: {int(snapshot.get('last_event_id') or cursor)}"
                        "\nevent: recovery.terminal\ndata: "
                        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                        + "\n\n"
                    )
                    return

                state = broker.requests.get(request_id)
                if latest_status == "running" and state is None:
                    snapshot = await journal.snapshot(request_id, key_id)
                    latest = await latest_owned_row()
                    if latest is None:
                        return
                    if (str(latest.get("status") or "").lower() != "running"
                            or broker.requests.get(request_id) is not None):
                        continue
                    partial_text = _best_partial_text(
                        latest.get("response_text_provisional"),
                        snapshot.get("delivered_text"),
                        snapshot.get("worker_partial_text"),
                        snapshot.get("native_partial_text"),
                    )
                    diagnostics = latest.get("diagnostics")
                    diagnostics = dict(diagnostics) if isinstance(diagnostics, dict) else {}
                    diagnostics.update({
                        "web_chat_request_recovery": "broker-state-lost-during-replay",
                        "web_chat_event_replay_available": bool(snapshot.get("last_event_id")),
                        "web_chat_partial_text_unverified": bool(partial_text),
                    })
                    persisted = False
                    try:
                        # Persist the journal terminal first. If telemetry
                        # persistence then fails, the next reconnect retries
                        # the idempotent terminal append and telemetry update.
                        await journal.append_terminal(
                            request_id, key_id, "stalled",
                            "The active Web Chat Broker lease is unavailable",
                        )
                        saved = await telemetry.upsert({
                            **latest,
                            "status": "stalled",
                            "response_text": partial_text,
                            "response_text_available": False,
                            "error": "The active Web Chat Broker lease is unavailable; no generation was redispatched",
                            "diagnostics": diagnostics,
                        }, reconcile_running=True)
                        persisted = bool(saved and saved.get("status") == "stalled")
                    except Exception:
                        logger.exception(
                            "Unable to durably persist stalled Web Chat recovery request_id=%s",
                            request_id,
                        )
                    if not persisted:
                        # Do not emit a terminal event or advance Last-Event-ID
                        # until both durable authorities agree. The client can
                        # reconnect and retry this idempotent projection.
                        payload = {
                            "status": "recovering",
                            "terminal": False,
                            "persistence_pending": True,
                            "partial_text": partial_text,
                            "partial_text_available": bool(partial_text),
                            "partial_text_unverified": bool(partial_text),
                        }
                        yield (
                            "event: recovery.pending\ndata: "
                            + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                            + "\n\n"
                        )
                        return
                    snapshot = await journal.snapshot(request_id, key_id)
                    payload = {
                        "status": "stalled",
                        "terminal": True,
                        "partial_text": partial_text,
                        "partial_text_available": bool(partial_text),
                        "partial_text_unverified": bool(partial_text),
                        "started_at": saved.get("recorded_at"),
                        "finished_at": saved.get("finished_at"),
                    }
                    yield (
                        f"id: {int(snapshot.get('last_event_id') or cursor)}"
                        "\nevent: recovery.stalled\ndata: "
                        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                        + "\n\n"
                    )
                    return

                if await request.is_disconnected():
                    return
                now = time.monotonic()
                if now - last_heartbeat >= 10.0:
                    yield ": chat2api-replay-keepalive\n\n"
                    last_heartbeat = now
                await asyncio.sleep(0.25)

        return StreamingResponse(
            replay(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "private, no-store",
                "Vary": "Cookie",
                "X-Accel-Buffering": "no",
            },
        )


    @app.post("/api/user/chat/requests/{request_id}/cancel")
    async def cancel_chat_request(
        request_id: str, request: Request, response: Response,
    ) -> dict:
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Vary"] = "Cookie"
        if not _REQUEST_ID_RE.fullmatch(request_id):
            _http_error(404, "request not found")

        accounts, user = current_user(request)
        if not same_origin_admin_request(request):
            _http_error(403, "same-origin request required")

        return await cancel_owned_chat_request(request.app,accounts,str(user["user_id"]),request_id)


    return app
