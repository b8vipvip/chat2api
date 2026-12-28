from __future__ import annotations

import asyncio
import contextvars
import hashlib
import logging
import time
from typing import Any

from fastapi import FastAPI

from .request_task_control_v1 import persist_broker_failure_status


DISPATCH_ACK_TIMEOUT_SECONDS = 45.0
SUBMIT_ACK_TIMEOUT_SECONDS = 120.0
POST_SUBMIT_START_TIMEOUT_SECONDS = 75.0
GENERATION_ACTIVITY_TIMEOUT_SECONDS = 150.0
SNAPSHOT_ACTIVITY_DIGEST_LIMIT = 128
ABSOLUTE_REQUEST_TIMEOUT_GRACE_SECONDS = 15.0
ORPHAN_RELEASE_GRACE_SECONDS = 2.0
PATCH_ID = "request-stall-v38"
logger = logging.getLogger("chat2api.request_lifecycle")

_socket_task_context: contextvars.ContextVar[tuple[str, Any] | None] = contextvars.ContextVar(
    "chat2api_request_stall_socket", default=None
)
_detaching_current_socket: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "chat2api_request_stall_detaching_current", default=False
)


def _is_chat_request(request_id: str) -> bool:
    return str(request_id or "").startswith("req_")


def _terminal_event(event_type: str) -> bool:
    return event_type in {
        "chat.completed", "chat.error", "chat.cancelled",
        "image.completed", "image.error", "image.cancelled",
    }


def _stage(state: Any) -> str:
    if getattr(state, "completed_mono", None):
        return "terminal"
    if getattr(state, "_chat2api_generation_started", False):
        return "generation_started"
    if getattr(state, "_chat2api_submit_ack", False):
        return "submitted_waiting_generation"
    if getattr(state, "_chat2api_extension_dispatch_ack", False):
        return "dispatched_waiting_submission"
    return "waiting_dispatch"


def install_request_stall_patch(app: FastAPI) -> FastAPI:
    """Bound browser stalls and guarantee stale request capacity is reclaimed.

    The original v34 guard bounded dispatch and prompt submission only. Production
    diagnostics showed that a request could still occupy Broker capacity after the
    browser had returned to a fully idle reserve pool when the post-submit terminal
    event was lost. This guard includes generation-start and generation-activity
    watchdogs, an absolute request lease aligned with the API timeout, forced orphan
    release, and lifecycle diagnostics without logging prompts or credentials.
    """

    broker = app.state.broker
    registry = app.state.registry
    telemetry = getattr(app.state, "telemetry", None)

    if getattr(broker, "_chat2api_request_stall_v38", False):
        return app

    base_create = broker.create
    base_release = broker.release
    base_publish = broker.publish
    base_send = registry.send
    base_attach = registry.attach
    base_detach = registry.detach
    base_summaries = getattr(registry, "summaries", None)

    def _watchdog_task_state(task: Any) -> str:
        if not isinstance(task, asyncio.Task):
            return "missing"
        if task.cancelled():
            return "cancelled"
        if not task.done():
            return "pending"
        # A fixed diagnostic category only, never exception text or task data.
        return "failed" if task.exception() is not None else "done"

    def _active_request_details(client_id: str) -> list[dict[str, Any]]:
        now = time.perf_counter()
        active = getattr(broker, "client_active_requests", {}).get(str(client_id), {})
        request_ids = list(active) if isinstance(active, dict) else []
        result: list[dict[str, Any]] = []
        for request_id in request_ids:
            state = broker.requests.get(str(request_id))
            if state is None:
                continue
            last_event_mono = float(getattr(state, "_chat2api_last_browser_event_mono", state.created_mono) or state.created_mono)
            last_activity_mono = float(
                getattr(state, "_chat2api_last_generation_activity_mono", last_event_mono) or last_event_mono
            )
            hard_deadline = getattr(state, "_chat2api_hard_deadline_mono", None)
            result.append(
                {
                    "request_id": str(state.request_id),
                    "age_seconds": round(max(0.0, now - state.created_mono), 1),
                    "stage": _stage(state),
                    "last_event_type": str(getattr(state, "_chat2api_last_browser_event_type", "") or ""),
                    "last_event_age_seconds": round(max(0.0, now - last_event_mono), 1),
                    "last_generation_activity_type": str(
                        getattr(state, "_chat2api_last_generation_activity_type", "") or ""
                    ),
                    "last_generation_activity_age_seconds": round(max(0.0, now - last_activity_mono), 1),
                    "generation_watchdogs_init_source": state.diagnostics.get("request_stall_watchdogs_init_source"),
                    "generation_watchdog_timer_state": _watchdog_task_state(
                        getattr(state, "_chat2api_generation_activity_watchdog_task", None)
                    ),
                    "generation_watchdog_recheck_state": _watchdog_task_state(
                        getattr(state, "_chat2api_generation_idle_recheck_task", None)
                    ),
                    "generation_watchdog_event_set": bool(
                        isinstance(getattr(state, "_chat2api_generation_started_event", None), asyncio.Event)
                        and state._chat2api_generation_started_event.is_set()
                    ),
                    "timeout_seconds": getattr(state, "_chat2api_request_timeout_seconds", None),
                    "deadline_remaining_seconds": (
                        round(max(0.0, float(hard_deadline) - now), 1)
                        if hard_deadline is not None else None
                    ),
                }
            )
        return result

    broker.active_request_details = _active_request_details

    if callable(base_summaries):
        def summaries_with_request_lifecycle() -> list[dict[str, Any]]:
            rows = base_summaries()
            for row in rows:
                client_id = str(row.get("client_id") or "")
                details = _active_request_details(client_id)
                row["active_request_details"] = details
                row["active_api_calls"] = len(details)
            return rows

        registry.summaries = summaries_with_request_lifecycle

    async def _force_release_after_grace(state: Any, reason: str) -> None:
        try:
            await asyncio.sleep(ORPHAN_RELEASE_GRACE_SECONDS)
            if broker.requests.get(state.request_id) is not state:
                return
            current = asyncio.current_task()
            tasks: list[asyncio.Task] = []
            for name in (
                "_chat2api_dispatch_watchdog_task",
                "_chat2api_submit_watchdog_task",
                "_chat2api_post_submit_watchdog_task",
                "_chat2api_generation_activity_watchdog_task",
                "_chat2api_generation_idle_recheck_task",
                "_chat2api_absolute_watchdog_task",
            ):
                task = getattr(state, name, None)
                if isinstance(task, asyncio.Task) and task is not current and not task.done():
                    task.cancel()
                    tasks.append(task)
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            # Re-enter the installed Broker release authority (v58 capacity,
            # recovery, watchdog cleanup), not the pre-patch base release.
            await broker.release(state.request_id)
            logger.warning(
                "Broker orphan request force-released request_id=%s client=%s reason=%s age_ms=%.1f",
                state.request_id,
                state.client_id,
                reason,
                (time.perf_counter() - state.created_mono) * 1000,
                extra={
                    "request_id": state.request_id,
                    "client_id": state.client_id,
                    "stage": _stage(state),
                    "release_reason": reason,
                },
            )
        except asyncio.CancelledError:
            return

    def _schedule_force_release(state: Any, reason: str) -> None:
        task = getattr(state, "_chat2api_orphan_release_task", None)
        if isinstance(task, asyncio.Task) and not task.done():
            return
        state._chat2api_orphan_release_task = asyncio.create_task(_force_release_after_grace(state, reason))

    async def _best_effort_cancel(state: Any) -> None:
        # The live Registry intentionally rejects follow-ups after the
        # request's terminal or release. Attempt the existing cancellation
        # once while this exact lease is still active; Registry retains the
        # original Worker/socket identity checks. Never send after release.
        existing = getattr(state, "_chat2api_watchdog_cancel_settled", None)
        if isinstance(existing, asyncio.Future):
            # Other watchdog deadlines share the first bounded attempt. Do
            # not let a second publisher close the active gate while that
            # attempt is still waiting on the Registry's socket lock.
            await asyncio.shield(existing)
            return
        settled = asyncio.get_running_loop().create_future()
        state._chat2api_watchdog_cancel_settled = settled

        async def send_if_active() -> bool:
            current = broker.requests.get(state.request_id)
            future = getattr(state, "final_future", None)
            if (current is not state
                    or getattr(state, "terminal_event_type", None) is not None
                    or getattr(state, "completed_mono", None)
                    or (future is not None and future.done())):
                return False
            await base_send(
                state.client_id,
                {"type": "chat.cancel", "request_id": state.request_id},
            )
            return True
        try:
            sent = await asyncio.wait_for(send_if_active(), timeout=5.0)
            state.diagnostics["watchdog_cancel_dispatch_returned"] = sent
            state.diagnostics["watchdog_cancel_dispatch_status"] = "returned" if sent else "inactive"
        except asyncio.TimeoutError:
            state.diagnostics["watchdog_cancel_dispatch_returned"] = False
            state.diagnostics["watchdog_cancel_dispatch_status"] = "timeout"
        except asyncio.CancelledError:
            state.diagnostics["watchdog_cancel_dispatch_returned"] = False
            state.diagnostics["watchdog_cancel_dispatch_status"] = "interrupted"
            raise
        except Exception:
            state.diagnostics["watchdog_cancel_dispatch_returned"] = False
            state.diagnostics["watchdog_cancel_dispatch_status"] = "rejected"
        finally:
            if not settled.done():
                settled.set_result(None)

    async def _fail_and_reclaim(state: Any, *, code: str, message: str, diagnostics: dict[str, Any]) -> None:
        if broker.requests.get(state.request_id) is not state:
            return
        future = getattr(state, "final_future", None)
        if future is not None and future.done():
            return
        # Only RequestBroker.publish may set terminal_event_type/completed_mono.
        state.diagnostics.update({"request_stall_guard": PATCH_ID, code: True, **diagnostics})
        logger.warning(
            "Request lifecycle watchdog fired request_id=%s client=%s code=%s stage=%s age_ms=%.1f",
            state.request_id,
            state.client_id,
            code,
            _stage(state),
            (time.perf_counter() - state.created_mono) * 1000,
            extra={
                "request_id": state.request_id,
                "client_id": state.client_id,
                "watchdog_code": code,
                "stage": _stage(state),
            },
        )
        # Server-generated watchdog errors do not pass through the Worker
        # terminal persistence wrapper. Preserve an existing Mode 1 sidecar
        # using the authoritative request-bound owner before publication wakes
        # the waiter. This is explicitly unverified recovery evidence, not
        # native finality or a new snapshot. Persistence is best effort.
        owner = str(getattr(state, "mode1_owner_key_id", "") or "")
        native_store = getattr(app.state, "native_content", None)
        if getattr(state, "mode1_web_chat", False) is True and owner and native_store is not None:
            try:
                state.diagnostics["native_interrupted_preview_persisted"] = bool(
                    native_store.persist(state.request_id, owner)
                )
            except Exception:
                state.diagnostics["native_interrupted_preview_persisted"] = False
                state.diagnostics["native_snapshot_persist_error"] = "persistence-failed"
                logger.exception("Watchdog native preview persistence failed request_id=%s", state.request_id)
        # Publish through the final installed Broker chain. A concurrent browser
        # completion wins if it committed first; watchdogs never override it.
        # The streaming waiter can enter Broker.release as soon as publication
        # resolves final_future, before this failure task returns from the full
        # publisher. Keep only terminal
        # failure publishers alive through that release; all stale timers are
        # still cancelled and the Broker still owns the terminal transition.
        owner_task = asyncio.current_task()
        failure_owners = getattr(state, "_chat2api_watchdog_failure_owners", None)
        if failure_owners is None:
            failure_owners = set()
            state._chat2api_watchdog_failure_owners = failure_owners
        if owner_task is not None:
            failure_owners.add(owner_task)
        try:
            # The Registry's active-lease and exact dispatch-socket gate is
            # authoritative. Send the ordinary cancel before our terminal
            # publication, NOT after the gate has intentionally closed.
            await _best_effort_cancel(state)
            future = getattr(state, "final_future", None)
            if (broker.requests.get(state.request_id) is not state
                    or (future is not None and future.done())):
                return
            accepted = await broker.publish(
                state.request_id,
                {"type": "chat.error", "request_id": state.request_id, "error": message},
            )
            if not accepted:
                return
            if telemetry is not None and callable(getattr(telemetry, "upsert", None)):
                try:
                    row = telemetry.get(state.request_id) if callable(getattr(telemetry, "get", None)) else None
                    if not row:
                        persisted_reader = getattr(telemetry, "get_many_persisted", None)
                        if callable(persisted_reader):
                            persisted_rows = persisted_reader({state.request_id})
                            row = persisted_rows.get(state.request_id) if isinstance(persisted_rows, dict) else None
                    if not row:
                        archived_reader = getattr(telemetry, "get_archived", None)
                        row = archived_reader(state.request_id) if callable(archived_reader) else None
                    if row and str(row.get("status") or "").lower() == "running":
                        await telemetry.upsert(
                            {
                                "request_id": state.request_id,
                                "status": "stalled",
                                "error": message,
                                "timings": state.timings(),
                                "diagnostics": dict(state.diagnostics),
                            }
                        )
                except Exception:
                    logger.exception(
                        "Watchdog could not persist stalled request request_id=%s client=%s",
                        state.request_id,
                        state.client_id,
                        extra={"request_id": state.request_id, "client_id": state.client_id},
                    )
            _schedule_force_release(state, code)
        finally:
            if owner_task is not None:
                failure_owners.discard(owner_task)

    def _generation_activity_remaining(state: Any) -> float | None:
        if (broker.requests.get(state.request_id) is not state
                or getattr(state, "completed_mono", None)
                or not getattr(state, "_chat2api_generation_started", False)):
            return None
        future = getattr(state, "final_future", None)
        if future is not None and future.done():
            return None
        last_activity = float(
            getattr(
                state,
                "_chat2api_last_generation_activity_mono",
                getattr(state, "_chat2api_generation_started_mono", time.perf_counter()),
            )
        )
        return GENERATION_ACTIVITY_TIMEOUT_SECONDS - (time.perf_counter() - last_activity)

    async def _generation_activity_timeout_if_due(state: Any) -> None:
        remaining = _generation_activity_remaining(state)
        if remaining is None or remaining > 0 or getattr(
            state, "_chat2api_generation_timeout_claimed", False
        ):
            return
        # The periodic timer and the event-driven recheck share one failure
        # authority. A fresh accepted event or concurrent terminal wins before
        # this claim, and publication still owns the actual terminal transition.
        state._chat2api_generation_timeout_claimed = True
        try:
            logger.warning(
                "Generation activity watchdog fired request_id=%s client=%s last_event=%s",
                state.request_id,
                state.client_id,
                str(getattr(state, "_chat2api_last_generation_activity_type", "") or ""),
                extra={"request_id": state.request_id, "client_id": state.client_id},
            )
            await _fail_and_reclaim(
                state,
                code="generation_activity_watchdog_fired",
                diagnostics={
                    "generation_activity_timeout_ms": int(GENERATION_ACTIVITY_TIMEOUT_SECONDS * 1000),
                    "last_generation_activity_type": str(
                        getattr(state, "_chat2api_last_generation_activity_type", "") or ""
                    ),
                },
                message=(
                    "ChatGPT response generation stopped making observable progress for "
                    f"{int(GENERATION_ACTIVITY_TIMEOUT_SECONDS)}s"
                ),
            )
        finally:
            state._chat2api_generation_timeout_claimed = False

    def _schedule_generation_idle_recheck(state: Any) -> None:
        remaining = _generation_activity_remaining(state)
        if remaining is None or remaining > 0 or getattr(
            state, "_chat2api_generation_timeout_claimed", False
        ):
            return
        task = getattr(state, "_chat2api_generation_idle_recheck_task", None)
        if isinstance(task, asyncio.Task) and not task.done():
            return
        # The idle timer may have stopped or be waiting on an obsolete event.
        # A real, accepted non-progress event is an independent opportunity
        # to enforce the SAME deadline. Never extend the lease, never await
        # a re-entrant failure publication inside the browser event handler.
        # Bound repeated failed rechecks to one attempt per second, even
        # when the peer emits hundreds of duplicate snapshots.
        now = time.perf_counter()
        last = getattr(state, "_chat2api_generation_idle_recheck_mono", None)
        if last is not None and now - last < 1.0:
            return
        state._chat2api_generation_idle_recheck_mono = now
        state._chat2api_generation_idle_recheck_task = asyncio.create_task(
            _generation_activity_timeout_if_due(state)
        )

    async def publish_guarded(request_id: str, event: dict[str, Any]) -> bool:
        state = broker.requests.get(str(request_id))
        event_type = str((event or {}).get("type") or "")

        # When ClientRegistry.attach replaces an older WebSocket, the older FastAPI
        # handler still executes its finally block. Ignore only that stale handler's
        # synthetic disconnect; a genuine current-socket disconnect must still fail
        # all active requests immediately.
        if state and event_type in {"chat.error", "chat.cancelled", "image.error", "image.cancelled"}:
            message = str((event or {}).get("error") or (event or {}).get("reason") or "")
            socket_context = _socket_task_context.get()
            if message == "Chrome extension disconnected" and socket_context:
                context_client_id, context_socket = socket_context
                current_socket = registry.sockets.get(context_client_id)
                if (
                    state.client_id == context_client_id
                    and current_socket is not None
                    and current_socket is not context_socket
                    and not _detaching_current_socket.get()
                ):
                    state.diagnostics["stale_extension_disconnect_ignored"] = True
                    state.diagnostics["request_stall_guard"] = PATCH_ID
                    return True

        snapshot_before = None
        if state:
            now = time.perf_counter()
            state._chat2api_last_browser_event_mono = now
            state._chat2api_last_browser_event_type = event_type
            if event_type in {"chat.diagnostics", "image.diagnostics", "chat.started", "image.started",
                              "chat.delta", "chat.snapshot", "chat.completed", "image.completed"} and not getattr(state, "_chat2api_extension_dispatch_ack", False):
                state._chat2api_extension_dispatch_ack = True
                state.diagnostics.setdefault(
                    "extension_dispatch_ack_ms",
                    round((now - state.created_mono) * 1000, 1),
                )
                state.diagnostics["request_stall_guard"] = PATCH_ID
                logger.info(
                    "Browser dispatch acknowledged request_id=%s client=%s event=%s",
                    state.request_id,
                    state.client_id,
                    event_type or "unknown",
                    extra={"request_id": state.request_id, "client_id": state.client_id, "event_type": event_type},
                )

            diagnostics = (event or {}).get("diagnostics")
            # A terminal failure is not evidence of prompt submission.
            # Only generation or explicit browser submit acknowledgement proves
            # the transition; the Broker alone owns terminal success/failure.
            submitted = bool(
                event_type in {"chat.started", "chat.delta", "chat.snapshot", "chat.completed"}
                or (
                    event_type == "chat.diagnostics"
                    and isinstance(diagnostics, dict)
                    and (
                        diagnostics.get("submission_confirmed") is True
                        or str(diagnostics.get("submit_stage") or "") == "confirmed"
                    )
                )
            )
            if submitted and not getattr(state, "_chat2api_submit_ack", False):
                state._chat2api_submit_ack = True
                state._chat2api_submit_ack_mono = now
                state.diagnostics.setdefault(
                    "extension_submit_ack_ms",
                    round((now - state.created_mono) * 1000, 1),
                )
                state.diagnostics["request_stall_guard"] = PATCH_ID
                submit_event = getattr(state, "_chat2api_submit_ack_event", None)
                if isinstance(submit_event, asyncio.Event):
                    submit_event.set()
                logger.info(
                    "ChatGPT submission confirmed request_id=%s client=%s event=%s",
                    state.request_id,
                    state.client_id,
                    event_type or "diagnostics",
                    extra={"request_id": state.request_id, "client_id": state.client_id, "event_type": event_type},
                )

            generation_started = bool(
                event_type in {"chat.started", "chat.delta", "chat.snapshot", "chat.completed"}
                or (
                    isinstance(diagnostics, dict)
                    and diagnostics.get("generating_observed") is True
                )
            )
            if generation_started and not getattr(state, "_chat2api_generation_started", False):
                state._chat2api_generation_started = True
                state._chat2api_generation_started_mono = now
                state._chat2api_last_generation_activity_mono = now
                state._chat2api_last_generation_activity_type = event_type or "chat.diagnostics"
                state.diagnostics.setdefault(
                    "extension_generation_started_ms",
                    round((now - state.created_mono) * 1000, 1),
                )
                logger.info(
                    "ChatGPT generation started request_id=%s client=%s event=%s",
                    state.request_id,
                    state.client_id,
                    event_type or "diagnostics",
                    extra={"request_id": state.request_id, "client_id": state.client_id, "event_type": event_type},
                )
                generation_event = getattr(state, "_chat2api_generation_started_event", None)
                if isinstance(generation_event, asyncio.Event):
                    generation_event.set()

            activity = False
            activity_marker: tuple[str, str] | None = None
            if event_type == "chat.started":
                activity = True
            elif event_type == "chat.delta" and bool(str((event or {}).get("delta") or "")):
                activity = True
            elif event_type == "chat.snapshot":
                snapshot_text = str((event or {}).get("text") or "")
                snapshot_before = str(getattr(state, "text", "") or "")
                if snapshot_text:
                    # A divergent preview can remain different from the
                    # monotonic Broker text forever. Alternating a canonical
                    # and divergent snapshot (or multiple old revisions) is
                    # not renewed progress. Keep only a bounded recent digest
                    # history per request; empty snapshots do not reset it.
                    marker = hashlib.sha256(snapshot_text.encode("utf-8", errors="surrogatepass")).digest()
                    history = getattr(state, "_chat2api_observed_snapshot_digests", None)
                    if history is None:
                        history = {}
                        state._chat2api_observed_snapshot_digests = history
                    seen = marker in history
                    if seen:
                        history.pop(marker)
                    history[marker] = None
                    if len(history) > SNAPSHOT_ACTIVITY_DIGEST_LIMIT:
                        history.pop(next(iter(history)))
                    activity = not seen and snapshot_text != snapshot_before
            elif event_type == "chat.diagnostics" and isinstance(diagnostics, dict):
                for name in (
                    "generation_progress",
                    "generation_sequence",
                    "response_chars",
                    "generated_chars",
                    "delta_count",
                ):
                    if diagnostics.get(name) is not None:
                        activity_marker = (name, str(diagnostics.get(name)))
                        break
                if activity_marker and activity_marker != getattr(state, "_chat2api_generation_activity_marker", None):
                    state._chat2api_generation_activity_marker = activity_marker
                    activity = True
                elif diagnostics.get("generating_observed") is True and not getattr(
                    state, "_chat2api_generation_observed_once", False
                ):
                    state._chat2api_generation_observed_once = True
                    activity = True

            if getattr(state, "_chat2api_generation_started", False) and activity:
                state._chat2api_last_generation_activity_mono = now
                state._chat2api_last_generation_activity_type = event_type or "chat.diagnostics"
                logger.info(
                    "Generation activity request_id=%s client=%s event=%s age_ms=%.1f",
                    state.request_id,
                    state.client_id,
                    event_type or "chat.diagnostics",
                    (now - state.created_mono) * 1000,
                    extra={
                        "request_id": state.request_id,
                        "client_id": state.client_id,
                        "event_type": event_type or "chat.diagnostics",
                    },
                )

            if _terminal_event(event_type):
                logger.info(
                    "Browser terminal event request_id=%s client=%s event=%s age_ms=%.1f",
                    state.request_id,
                    state.client_id,
                    event_type,
                    (now - state.created_mono) * 1000,
                    extra={"request_id": state.request_id, "client_id": state.client_id, "event_type": event_type},
                )

        accepted = await base_publish(request_id, event)
        # Never suppress actual monotonic text growth accepted by the Broker,
        # even if an earlier provisional observation used an identical digest.
        # This is still activity only, not finality or new terminal authority.
        if (accepted and snapshot_before is not None and not activity
                and broker.requests.get(str(request_id)) is state
                and not getattr(state, "completed_mono", None)
                and getattr(state, "_chat2api_generation_started", False)):
            current = str(getattr(state, "text", "") or "")
            if len(current) > len(snapshot_before) and current.startswith(snapshot_before):
                state._chat2api_last_generation_activity_mono = time.perf_counter()
                state._chat2api_last_generation_activity_type = "chat.snapshot"
        if accepted and state is not None and event_type in {
            "chat.started", "chat.delta", "chat.snapshot", "chat.diagnostics"
        }:
            _schedule_generation_idle_recheck(state)
        return accepted

    broker.publish = publish_guarded

    async def _dispatch_watchdog(state: Any) -> None:
        try:
            await asyncio.sleep(DISPATCH_ACK_TIMEOUT_SECONDS)
            if getattr(state, "_chat2api_extension_dispatch_ack", False):
                return
            await _fail_and_reclaim(
                state,
                code="extension_dispatch_watchdog_fired",
                diagnostics={"extension_dispatch_ack_timeout_ms": int(DISPATCH_ACK_TIMEOUT_SECONDS * 1000)},
                message=(
                    "Chrome extension accepted the WebSocket request but did not acknowledge "
                    f"browser dispatch within {int(DISPATCH_ACK_TIMEOUT_SECONDS)}s"
                ),
            )
        except asyncio.CancelledError:
            return

    async def _submit_watchdog(state: Any) -> None:
        try:
            await asyncio.sleep(SUBMIT_ACK_TIMEOUT_SECONDS)
            if getattr(state, "_chat2api_submit_ack", False):
                return
            await _fail_and_reclaim(
                state,
                code="extension_submit_watchdog_fired",
                diagnostics={"extension_submit_ack_timeout_ms": int(SUBMIT_ACK_TIMEOUT_SECONDS * 1000)},
                message=(
                    "Chrome extension routed the request but did not confirm ChatGPT submission "
                    f"within {int(SUBMIT_ACK_TIMEOUT_SECONDS)}s"
                ),
            )
        except asyncio.CancelledError:
            return

    async def _post_submit_watchdog(state: Any) -> None:
        try:
            submit_event = getattr(state, "_chat2api_submit_ack_event", None)
            if not isinstance(submit_event, asyncio.Event):
                return
            await submit_event.wait()
            if getattr(state, "_chat2api_generation_started", False):
                return
            submitted_at = float(getattr(state, "_chat2api_submit_ack_mono", time.perf_counter()))
            remaining = POST_SUBMIT_START_TIMEOUT_SECONDS - (time.perf_counter() - submitted_at)
            if remaining > 0:
                await asyncio.sleep(remaining)
            if getattr(state, "_chat2api_generation_started", False):
                return
            await _fail_and_reclaim(
                state,
                code="post_submit_generation_watchdog_fired",
                diagnostics={
                    "post_submit_generation_start_timeout_ms": int(POST_SUBMIT_START_TIMEOUT_SECONDS * 1000),
                    "last_browser_event_type": str(getattr(state, "_chat2api_last_browser_event_type", "") or ""),
                },
                message=(
                    "ChatGPT accepted the prompt but response generation did not start within "
                    f"{int(POST_SUBMIT_START_TIMEOUT_SECONDS)}s"
                ),
            )
        except asyncio.CancelledError:
            return

    async def _absolute_watchdog(state: Any, timeout_seconds: float) -> None:
        try:
            lease_seconds = max(1.0, float(timeout_seconds)) + ABSOLUTE_REQUEST_TIMEOUT_GRACE_SECONDS
            state._chat2api_hard_deadline_mono = time.perf_counter() + lease_seconds
            await asyncio.sleep(lease_seconds)
            await _fail_and_reclaim(
                state,
                code="absolute_request_lease_watchdog_fired",
                diagnostics={
                    "absolute_request_lease_ms": int(lease_seconds * 1000),
                    "request_timeout_seconds": timeout_seconds,
                    "last_browser_event_type": str(getattr(state, "_chat2api_last_browser_event_type", "") or ""),
                },
                message=(
                    "Request exceeded its browser lease after the API timeout and was reclaimed to prevent stale capacity"
                ),
            )
        except asyncio.CancelledError:
            return

    async def _generation_activity_watchdog(state: Any) -> None:
        try:
            generation_event = getattr(state, "_chat2api_generation_started_event", None)
            if not isinstance(generation_event, asyncio.Event):
                return
            await generation_event.wait()
            while broker.requests.get(state.request_id) is state and not state.completed_mono:
                last_activity = float(
                    getattr(
                        state,
                        "_chat2api_last_generation_activity_mono",
                        getattr(state, "_chat2api_generation_started_mono", time.perf_counter()),
                    )
                )
                remaining = GENERATION_ACTIVITY_TIMEOUT_SECONDS - (time.perf_counter() - last_activity)
                if remaining > 0:
                    await asyncio.sleep(remaining)
                    continue
                await _generation_activity_timeout_if_due(state)
                return
        except asyncio.CancelledError:
            return

    def _ensure_request_watchdogs(state: Any, source: str) -> None:
        if (broker.requests.get(state.request_id) is not state
                or getattr(state, "completed_mono", None)):
            return
        future = getattr(state, "final_future", None)
        if future is not None and future.done():
            return
        # Capacity v58 is the final admission owner and creates RequestState
        # directly, after this patch wrapped the historical broker.create.
        # The registry send chain still reaches the actual dispatched state.
        # Initialize once at that boundary without resetting genuine activity
        # or duplicating timers for the ordinary wrapped-create path.
        for name in (
            "_chat2api_extension_dispatch_ack",
            "_chat2api_submit_ack",
            "_chat2api_generation_started",
        ):
            if not hasattr(state, name):
                setattr(state, name, False)
        if not hasattr(state, "_chat2api_last_browser_event_mono"):
            state._chat2api_last_browser_event_mono = state.created_mono
        if not hasattr(state, "_chat2api_last_browser_event_type"):
            state._chat2api_last_browser_event_type = ""
        for event_name, flag in (
            ("_chat2api_submit_ack_event", "_chat2api_submit_ack"),
            ("_chat2api_generation_started_event", "_chat2api_generation_started"),
        ):
            event = getattr(state, event_name, None)
            if not isinstance(event, asyncio.Event):
                event = asyncio.Event()
                setattr(state, event_name, event)
            if getattr(state, flag, False):
                event.set()
        initialized = False
        for task_name, watchdog in (
            ("_chat2api_dispatch_watchdog_task", _dispatch_watchdog),
            ("_chat2api_submit_watchdog_task", _submit_watchdog),
            ("_chat2api_post_submit_watchdog_task", _post_submit_watchdog),
            ("_chat2api_generation_activity_watchdog_task", _generation_activity_watchdog),
        ):
            if not isinstance(getattr(state, task_name, None), asyncio.Task):
                setattr(state, task_name, asyncio.create_task(watchdog(state)))
                initialized = True
        if initialized:
            state.diagnostics["request_stall_watchdogs_init_source"] = source
        state.diagnostics["request_stall_guard"] = PATCH_ID

    async def send_with_request_lease(client_id: str, payload: dict[str, Any]) -> None:
        value = dict(payload or {})
        if str(value.get("type") or "") == "chat.request":
            request_id = str(value.get("request_id") or "")
            state = broker.requests.get(request_id)
            if state is not None and _is_chat_request(request_id):
                if state.client_id == str(client_id):
                    _ensure_request_watchdogs(state, "dispatch")
                options = value.get("options") if isinstance(value.get("options"), dict) else {}
                try:
                    timeout_seconds = float(options.get("timeout_seconds") or 300)
                except (TypeError, ValueError):
                    timeout_seconds = 300.0
                timeout_seconds = max(1.0, timeout_seconds)
                state._chat2api_request_timeout_seconds = timeout_seconds
                state.diagnostics["request_timeout_seconds"] = timeout_seconds
                task = getattr(state, "_chat2api_absolute_watchdog_task", None)
                if not isinstance(task, asyncio.Task) or task.done():
                    state._chat2api_absolute_watchdog_task = asyncio.create_task(
                        _absolute_watchdog(state, timeout_seconds)
                    )
                logger.info(
                    "Request dispatched to extension request_id=%s client=%s timeout_seconds=%s",
                    state.request_id,
                    state.client_id,
                    timeout_seconds,
                    extra={
                        "request_id": state.request_id,
                        "client_id": state.client_id,
                        "timeout_seconds": timeout_seconds,
                    },
                )
        await base_send(client_id, value)

    registry.send = send_with_request_lease

    async def create_with_watchdogs(request_id: str, client_id: str):
        state = await base_create(request_id, client_id)
        if _is_chat_request(request_id):
            _ensure_request_watchdogs(state, "create")
            logger.info(
                "Request accepted request_id=%s client=%s stage=waiting_dispatch",
                state.request_id,
                state.client_id,
                extra={"request_id": state.request_id, "client_id": state.client_id, "stage": "waiting_dispatch"},
            )
            logger.info(
                "Capacity admitted request_id=%s client=%s used_before=%s used_after=%s limit=%s",
                state.request_id,
                state.client_id,
                state.diagnostics.get("extension_capacity_used_before"),
                state.diagnostics.get("extension_capacity_used_after"),
                state.diagnostics.get("extension_capacity_limit_units"),
                extra={"request_id": state.request_id, "client_id": state.client_id},
            )
        return state

    async def release_with_watchdogs(request_id: str) -> None:
        state = broker.requests.get(str(request_id))
        tasks: list[asyncio.Task] = []
        client_id = str(getattr(state, "client_id", "") or "") if state is not None else ""
        age_ms = (time.perf_counter() - state.created_mono) * 1000 if state is not None else 0.0
        stage = _stage(state) if state is not None else "missing"
        current = asyncio.current_task()
        if state is not None:
            for name in (
                "_chat2api_dispatch_watchdog_task",
                "_chat2api_submit_watchdog_task",
                "_chat2api_post_submit_watchdog_task",
                "_chat2api_generation_activity_watchdog_task",
                "_chat2api_generation_idle_recheck_task",
                "_chat2api_absolute_watchdog_task",
                "_chat2api_orphan_release_task",
            ):
                task = getattr(state, name, None)
                if (stage == "terminal" and getattr(state, "terminal_event_type", None) == "chat.error"
                        and task in getattr(state, "_chat2api_watchdog_failure_owners", ())):
                    # The winning error publication still needs to finish its
                    # existing cleanup. The exact cancel was attempted before
                    # terminal publication; do not create a post-terminal send.
                    continue
                if isinstance(task, asyncio.Task) and task is not current and not task.done():
                    task.cancel()
                    tasks.append(task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if state is not None and stage == "terminal":
            telemetry = getattr(app.state, "telemetry", None)
            if telemetry is not None:
                try:
                    reconciled_status = await persist_broker_failure_status(
                        telemetry, str(request_id), state,
                        source="request_stall_release",
                    )
                    if reconciled_status:
                        logger.warning(
                            "Broker release reconciled missing request status request_id=%s status=%s terminal_event=%s",
                            request_id, reconciled_status, getattr(state, "terminal_event_type", None),
                            extra={
                                "request_id": request_id,
                                "status": reconciled_status,
                                "terminal_event_type": getattr(state, "terminal_event_type", None),
                            },
                        )
                except Exception:
                    logger.exception(
                        "Failed to reconcile request status during Broker release request_id=%s",
                        request_id,
                        extra={"request_id": request_id},
                    )
        await base_release(request_id)
        if state is not None:
            snapshot = broker.capacity_snapshot(client_id) if callable(getattr(broker, "capacity_snapshot", None)) else {}
            logger.info(
                "Broker request released request_id=%s client=%s stage=%s age_ms=%.1f capacity_used=%s",
                request_id,
                client_id,
                stage,
                age_ms,
                snapshot.get("used_units") if isinstance(snapshot, dict) else None,
                extra={
                    "request_id": request_id,
                    "client_id": client_id,
                    "stage": stage,
                    "age_ms": round(age_ms, 1),
                    "capacity_used_after": snapshot.get("used_units") if isinstance(snapshot, dict) else None,
                },
            )

    broker.create = create_with_watchdogs
    broker.release = release_with_watchdogs

    async def attach_with_socket_context(client_id: str, websocket) -> None:
        _socket_task_context.set((str(client_id), websocket))
        await base_attach(client_id, websocket)

    async def detach_current_socket_only(client_id: str, websocket) -> None:
        current_socket = registry.sockets.get(str(client_id))
        # A non-null different socket is definitive evidence that this callback is
        # from a replaced connection. None is allowed through because admin delete
        # and other teardown paths may have already removed the current socket.
        if current_socket is not None and current_socket is not websocket:
            return
        token = _detaching_current_socket.set(True)
        try:
            await base_detach(client_id, websocket)
        finally:
            _detaching_current_socket.reset(token)

    registry.attach = attach_with_socket_context
    registry.detach = detach_current_socket_only
    broker._chat2api_request_stall_v38 = True
    registry._chat2api_request_stall_v38 = True
    return app
