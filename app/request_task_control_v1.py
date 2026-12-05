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

    # The admin list cache is intentionally bounded (normally 500 rows), but
    # an active Broker lease may outlive that display window. Merge the latest
    # persisted rows for every active Broker request so high request volume
    # cannot silently exempt an older live request from the 15-minute watchdog.
    candidate_rows = {
        str(row.get("request_id") or ""): row
        for row in telemetry.recent(telemetry.items.maxlen or 500)
        if str(row.get("request_id") or "")
    }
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
        latest = telemetry.get(request_id) or row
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
        if (
            state.delivery_paused
            or state.terminal_event_type is not None
            or state.completed_mono is not None
            or not active_budget_elapsed(row, state)
        ):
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
