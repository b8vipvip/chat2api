from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .telemetry import request_record_created_before


DEFAULT_REQUEST_RUNNING_TIMEOUT_SECONDS = 15 * 60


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

    # The admin list cache is intentionally bounded (normally 500 rows).
    # Query durable running rows as well as the display cache: a Broker request
    # may already have been released, and its row may already have been evicted.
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
            if callable(archived_reader):
                latest = archived_reader(request_id)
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

    async def persist_terminal_row(row: dict[str, Any], request_id: str, state: Any) -> bool:
        latest = telemetry.get(request_id)
        if not latest:
            archived_reader = getattr(telemetry, "get_archived", None)
            if callable(archived_reader):
                latest = archived_reader(request_id)
        latest = latest or row
        if str(latest.get("status") or "").lower() != "running":
            return False

        event_type = str(getattr(state, "terminal_event_type", "") or "").strip().lower()
        diagnostics = latest.get("diagnostics")
        diagnostics = dict(diagnostics) if isinstance(diagnostics, dict) else {}
        state_diagnostics = getattr(state, "diagnostics", {})
        if isinstance(state_diagnostics, dict):
            diagnostics.update(state_diagnostics)
        diagnostics.update({
            "request_terminal_persistence_recovered": True,
            "request_terminal_persistence_recovery_source": "broker_state",
            "request_terminal_persistence_recovered_at": current.isoformat(),
            "request_terminal_event_type": event_type,
        })

        error = None
        response_text = None
        completion_chars = None
        if event_type in {"chat.error", "image.error"}:
            status = "error"
            error = str(
                diagnostics.get("worker_terminal_error_message")
                or diagnostics.get("worker_error_message")
                or "Worker returned a terminal error before request history was finalized"
            )
        elif event_type in {"chat.cancelled", "image.cancelled"}:
            status = "cancelled"
            error = "Worker cancelled the request before request history was finalized"
        elif event_type == "chat.completed":
            execution_mode = str(latest.get("execution_mode") or latest.get("mode") or "").strip().lower()
            is_mode1 = execution_mode in {"mode 1", "mode1"} or bool(
                diagnostics.get("mode1_web_chat") or diagnostics.get("web_chat_mode1")
            )
            response_text = str(getattr(state, "text", "") or "")
            completion_chars = len(response_text)
            if is_mode1:
                status = "stalled"
                error = (
                    "Worker completed generation, but Web Chat terminal history finalization "
                    "was not persisted; the answer may not have been saved to the conversation."
                )
            else:
                status = "completed"
        elif event_type == "image.completed":
            try:
                media_count = int(latest.get("response_media_count") or 0)
            except (TypeError, ValueError, OverflowError):
                media_count = 0
            if media_count > 0:
                status = "completed"
            else:
                status = "stalled"
                error = (
                    "Worker completed image generation, but the server did not persist "
                    "the final media result."
                )
        else:
            status = "stalled"
            error = (
                "Broker recorded a terminal request state without a matching persisted "
                "request-history finalization."
            )

        payload = {
            "request_id": request_id,
            "status": status,
            "error": error,
            "diagnostics": diagnostics,
            "timings": state.timings(),
        }
        if response_text is not None and status == "completed":
            payload["response_text"] = response_text
            payload["completion_chars"] = completion_chars
        saved = await telemetry.upsert(payload)
        return str(saved.get("status") or "").lower() != "running"

    async def expire_active_row(row: dict[str, Any], request_id: str, state: Any) -> bool:
        if broker.requests.get(request_id) is not state:
            return False
        if state.delivery_paused:
            return False
        if state.terminal_event_type is not None or state.completed_mono is not None:
            return await persist_terminal_row(row, request_id, state)
        if not active_budget_elapsed(row, state):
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
