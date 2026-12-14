from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .telemetry import request_record_created_before


DEFAULT_REQUEST_RUNNING_TIMEOUT_SECONDS = 15 * 60



async def persist_broker_failure_status(
    telemetry: Any,
    request_id: str,
    state: Any,
    *,
    timeout_seconds: int = DEFAULT_REQUEST_RUNNING_TIMEOUT_SECONDS,
    source: str = "broker_terminal_reconciliation",
    row: dict[str, Any] | None = None,
) -> str | None:
    """Persist a failed/cancelled/expired Broker outcome if telemetry is still running.

    This is a fallback for terminal paths where the API stream or outer ASGI
    observer exits before it can write the final request status. Successful
    completion remains owned by the normal response/billing path.
    """
    latest = telemetry.get(str(request_id))
    if not latest:
        persisted_reader = getattr(telemetry, "get_many_persisted", None)
        if callable(persisted_reader):
            persisted_rows = persisted_reader({str(request_id)})
            latest = persisted_rows.get(str(request_id)) if isinstance(persisted_rows, dict) else None
    if not latest:
        archived_reader = getattr(telemetry, "get_archived", None)
        latest = archived_reader(str(request_id)) if callable(archived_reader) else None
    latest = latest or row
    if not isinstance(latest, dict) or str(latest.get("status") or "").lower() != "running":
        return None

    state_diagnostics = getattr(state, "diagnostics", None)
    state_diagnostics = dict(state_diagnostics) if isinstance(state_diagnostics, dict) else {}
    event_type = str(getattr(state, "terminal_event_type", "") or "")
    event_status = {
        "chat.error": "error",
        "image.error": "error",
        "chat.cancelled": "cancelled",
        "image.cancelled": "cancelled",
    }.get(event_type)
    if event_type in {"chat.completed", "image.completed"}:
        return None

    try:
        elapsed = max(0.0, float(state.active_elapsed_seconds()))
    except (AttributeError, TypeError, ValueError, OverflowError):
        try:
            elapsed = max(0.0, __import__("time").monotonic() - float(getattr(state, "created_mono", 0) or 0))
        except (TypeError, ValueError, OverflowError):
            elapsed = 0.0
    try:
        state_timeout = max(
            1.0,
            float(state_diagnostics.get("request_timeout_seconds") or timeout_seconds),
        )
    except (TypeError, ValueError, OverflowError):
        state_timeout = float(max(1, timeout_seconds))

    future = getattr(state, "final_future", None)
    if event_status is None:
        completed = getattr(state, "completed_mono", None) is not None
        future_done = bool(future is not None and future.done())
        if not completed and not future_done:
            return None
        if elapsed >= state_timeout:
            event_status = "timeout"
        elif future is not None and future.cancelled():
            event_status = "cancelled"
        elif future_done:
            try:
                future_error = future.exception()
            except BaseException:
                future_error = True
            event_status = "error" if future_error else "stalled"
        else:
            event_status = "stalled"

    error_by_status = {
        "error": str(
            state_diagnostics.get("worker_terminal_error_message")
            or state_diagnostics.get("worker_error_message")
            or f"Worker request ended with terminal event {event_type or 'error'}"
        ),
        "cancelled": "Worker request was cancelled before completion",
        "timeout": f"Request exceeded its {state_timeout:g}-second active timeout without a persisted terminal event",
        "stalled": "Broker released the request without a verified Worker terminal event",
    }
    text = getattr(state, "text", "")
    text = text if isinstance(text, str) else ""
    latest_diagnostics = latest.get("diagnostics")
    latest_diagnostics = dict(latest_diagnostics) if isinstance(latest_diagnostics, dict) else {}
    latest_diagnostics.update(state_diagnostics)
    latest_diagnostics.update({
        "broker_failure_status_reconciled": True,
        "broker_failure_status_source": source,
        "broker_failure_status": event_status,
        "broker_failure_terminal_event_type": event_type or None,
        "broker_failure_active_elapsed_seconds": round(elapsed, 3),
        "broker_failure_timeout_seconds": round(state_timeout, 3),
    })
    timings_getter = getattr(state, "timings", None)
    try:
        timings = timings_getter() if callable(timings_getter) else {}
    except Exception:
        timings = {}

    saved = await telemetry.upsert({
        "request_id": str(request_id),
        "status": event_status,
        "error": error_by_status.get(event_status, "Worker request failed"),
        "response_text": text,
        "response_text_available": bool(text),
        "completion_chars": len(text),
        "timings": timings if isinstance(timings, dict) else {},
        "diagnostics": latest_diagnostics,
    }, merge_diagnostics=True)
    return event_status if str(saved.get("status") or "").lower() == event_status else None


async def expire_stale_running_requests(
    telemetry: Any,
    broker: Any,
    registry: Any,
    *,
    timeout_seconds: int = DEFAULT_REQUEST_RUNNING_TIMEOUT_SECONDS,
    now: datetime | None = None,
) -> int:
    """Terminalize requests that have exceeded their active-running budget.

    Paused API delivery time is excluded. Active Broker requests are serialized
    with Worker event publication and administrator pause/resume/stop actions,
    so a timeout cannot race a pause into cancelling a request that was paused
    first. A late Worker terminal cannot reopen a timed-out row.
    """
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    timeout = max(1, int(timeout_seconds))
    expired = 0

    # The admin list cache is intentionally bounded (normally 500 rows), but
    # an active Broker lease may outlive that display window. Merge the latest
    # persisted rows for every active Broker request so high request volume
    # cannot silently exempt an older live request from the 15-minute watchdog.
    candidate_rows = {
        str(row.get("request_id") or ""): row
        for row in telemetry.recent(telemetry.items.maxlen or 500)
        if str(row.get("request_id") or "")
    }
    def persisted_running_rows() -> dict[str, dict[str, Any]]:
        query = getattr(telemetry, "query", None)
        if not callable(query):
            return {}
        rows_by_id: dict[str, dict[str, Any]] = {}
        offset = 0
        snapshot = None
        page_size = 500
        while True:
            kwargs = {
                "limit": page_size,
                "offset": offset,
                "status": "running",
                "include_archived": True,
            }
            if snapshot is not None:
                kwargs["archive_snapshot"] = snapshot
            try:
                page = query(**kwargs)
            except (TypeError, OSError, RuntimeError):
                break
            if not isinstance(page, dict):
                break
            page_rows = page.get("data") if isinstance(page.get("data"), list) else []
            for candidate in page_rows:
                if not isinstance(candidate, dict):
                    continue
                candidate_id = str(candidate.get("request_id") or "")
                if candidate_id:
                    rows_by_id[candidate_id] = candidate
            try:
                total = max(0, int(page.get("total") or len(page_rows)))
            except (TypeError, ValueError, OverflowError):
                total = len(page_rows)
            snapshot = page.get("archive_snapshot", snapshot)
            if not page_rows or offset + len(page_rows) >= total:
                break
            offset += len(page_rows)
        return rows_by_id

    candidate_rows.update(persisted_running_rows())
    active_request_ids = {
        str(request_id) for request_id in getattr(broker, "requests", {})
        if str(request_id)
    }
    if active_request_ids:
        persisted_reader = getattr(telemetry, "get_many_persisted", None)
        if callable(persisted_reader):
            persisted_rows = persisted_reader(active_request_ids)
            if isinstance(persisted_rows, dict):
                candidate_rows.update(persisted_rows)

    def active_budget_elapsed(row: dict[str, Any], state: Any = None) -> bool:
        diagnostics = row.get("diagnostics")
        diagnostics = dict(diagnostics) if isinstance(diagnostics, dict) else {}
        try:
            paused_seconds = max(0.0, float(diagnostics.get("admin_paused_total_seconds") or 0))
        except (TypeError, ValueError, OverflowError):
            paused_seconds = 0.0
        if state is not None:
            try:
                paused_seconds = max(
                    paused_seconds,
                    max(0.0, float(state.delivery_paused_total_seconds or 0)),
                )
            except (TypeError, ValueError, OverflowError):
                pass
        cutoff = current - timedelta(seconds=timeout + paused_seconds)
        return request_record_created_before(row, cutoff)

    async def persist_timeout(
        row: dict[str, Any],
        request_id: str,
        state: Any = None,
        *,
        cancel_sent: bool = False,
        cancel_error: str = "",
    ) -> bool:
        latest = telemetry.get(request_id)
        if not latest:
            archived_reader = getattr(telemetry, "get_archived", None)
            latest = archived_reader(request_id) if callable(archived_reader) else None
        latest = latest or row
        if str(latest.get("status") or "").lower() != "running":
            return False
        latest_diagnostics = latest.get("diagnostics")
        latest_diagnostics = dict(latest_diagnostics) if isinstance(latest_diagnostics, dict) else {}
        if state is not None:
            latest_diagnostics.update(state.diagnostics)
        latest_diagnostics.update({
            "admin_request_timeout": True,
            "admin_request_timeout_seconds": timeout,
            "admin_request_timeout_at": current.isoformat(),
            "admin_request_timeout_worker_cancel_sent": cancel_sent,
        })
        if cancel_error:
            latest_diagnostics["admin_request_timeout_worker_cancel_error"] = cancel_error
        saved = await telemetry.upsert({
            "request_id": request_id,
            "status": "timeout",
            "error": f"Request exceeded the {timeout}-second running limit",
            "diagnostics": latest_diagnostics,
        })
        return str(saved.get("status") or "").lower() == "timeout"

    async def expire_active_row(row: dict[str, Any], request_id: str, state: Any) -> bool:
        if broker.requests.get(request_id) is not state:
            return False
        # Broker terminal state is authoritative even if the API stream/ASGI
        # observer failed to persist the corresponding telemetry status.
        if state.terminal_event_type is not None:
            return bool(await persist_broker_failure_status(
                telemetry, request_id, state, timeout_seconds=timeout,
                source="request_task_control_watchdog", row=row,
            ))
        future = getattr(state, "final_future", None)
        if state.completed_mono is not None or (future is not None and future.done()):
            if state.delivery_paused:
                return False
            return bool(await persist_broker_failure_status(
                telemetry, request_id, state, timeout_seconds=timeout,
                source="request_task_control_watchdog", row=row,
            ))
        if state.delivery_paused or not active_budget_elapsed(row, state):
            return False

        request_type = str(row.get("request_type") or row.get("type") or "").strip().lower()
        image_request = request_type == "image_generation"
        cancel_type = "image.cancel" if image_request else "chat.cancel"
        terminal_type = "image.error" if image_request else "chat.error"
        cancel_sent = False
        cancel_error = ""
        state.diagnostics["admin_request_timeout"] = True
        state.diagnostics["admin_request_timeout_seconds"] = timeout
        state.diagnostics["admin_request_timeout_at"] = current.isoformat()
        try:
            await registry.send(
                state.client_id,
                {"type": cancel_type, "request_id": request_id},
            )
            cancel_sent = True
        except Exception as error:
            cancel_error = type(error).__name__
            state.diagnostics["admin_request_timeout_worker_cancel_error"] = cancel_error

        accepted = await broker.publish(
            request_id,
            {
                "type": terminal_type,
                "request_id": request_id,
                "error": f"Request exceeded the {timeout}-second running limit",
                "diagnostics": {
                    "admin_request_timeout": True,
                    "admin_request_timeout_seconds": timeout,
                },
            },
        )
        if not accepted:
            # A real Worker terminal won the race. Keep timeout provenance only
            # when the Worker acknowledged the cancellation we just sent.
            worker_acknowledged_cancel = (
                cancel_sent
                and state.terminal_event_type in {"chat.cancelled", "image.cancelled"}
            )
            if not worker_acknowledged_cancel:
                for key in (
                    "admin_request_timeout",
                    "admin_request_timeout_seconds",
                    "admin_request_timeout_at",
                    "admin_request_timeout_worker_cancel_error",
                ):
                    state.diagnostics.pop(key, None)
                return False
        return await persist_timeout(
            row, request_id, state,
            cancel_sent=cancel_sent, cancel_error=cancel_error,
        )

    async def expire_orphan_row(row: dict[str, Any], request_id: str) -> bool:
        if not active_budget_elapsed(row):
            return False
        return await persist_timeout(row, request_id)

    for row in candidate_rows.values():
        if str(row.get("status") or "").lower() != "running":
            continue
        request_id = str(row.get("request_id") or "")
        if not request_id:
            continue
        state = broker.requests.get(request_id)
        if state is None:
            if await expire_orphan_row(row, request_id):
                expired += 1
            continue

        # The same per-request lock guards Worker terminal publication and
        # admin pause/resume/stop. Whichever operation acquires it first wins;
        # the timeout rechecks the live state and active-time budget under lock.
        async with state.worker_event_lock:
            if broker.requests.get(request_id) is not state:
                continue
            if await expire_active_row(row, request_id, state):
                expired += 1

    return expired
