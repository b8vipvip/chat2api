from __future__ import annotations

import asyncio
from contextvars import ContextVar
import json
import logging
import os
import re
import stat
import time
from datetime import datetime, timedelta, timezone
from collections import deque
from pathlib import Path
from typing import Any

from .diagnostics import current_trace_id
from .jsonl_tail import iter_recent_jsonl
from .request_archive_index import RequestArchiveIndex
from .private_storage import read_private_bytes
from .runtime_code_identity import runtime_code_sha
from .timezone_utils import beijing_now_iso, to_beijing_iso


logger = logging.getLogger(__name__)


class DuplicateRequestIdentity(RuntimeError):
    """Raised when a new request attempts to claim an existing request ID."""


def utc_now() -> str:
    """Backward-compatible helper name; canonical timestamps are Asia/Shanghai."""
    return beijing_now_iso()


request_execution_mode_context: ContextVar[str | None] = ContextVar(
    "chat2api_request_execution_mode", default=None,
)


def request_execution_mode_value(row: dict[str, Any] | None) -> str:
    """Return only a proven execution mode; legacy unmarked rows stay unknown."""
    if not isinstance(row, dict):
        return "unknown"
    value = str(row.get("execution_mode") or "").strip().lower()
    if value in {"mode1", "mode2"}:
        return value
    if row.get("web_chat_mode") is True or str(row.get("auth_kind") or "").lower() == "web_chat":
        return "mode1"
    # These records are created only by /v1 endpoints, which the API mode
    # guard fixes to Mode 2. Legacy text-chat rows without a route marker stay
    # unknown because both execution modes can produce the same request_type.
    request_type = str(row.get("request_type") or row.get("type") or "").strip().lower()
    if request_type in {"responses", "responses-repair", "image_generation"}:
        return "mode2"
    return "unknown"


def _restart_provisional_prefix(row: dict[str, Any], snapshot: dict[str, Any]) -> str:
    """Recover one bounded partial representation without splicing sources.

    Existing forensic text and Worker/delivery prefixes retain their strict
    prefix-extension rule. Native DOM text is a separate serialization, so it
    may be selected as the longest candidate without matching Markdown bytes.
    All returned candidates remain explicitly unverified.
    """
    result = row.get("response_text_provisional")
    result = result[:256_000] if isinstance(result, str) else ""
    for value in (snapshot.get("delivered_text"), snapshot.get("worker_partial_text")):
        if not isinstance(value, str):
            continue
        candidate = value[:256_000]
        if not result or (len(candidate) > len(result) and candidate.startswith(result)):
            result = candidate
    native_candidate = snapshot.get("native_partial_text")
    if isinstance(native_candidate, str):
        native_candidate = native_candidate[:256_000]
        if len(native_candidate) > len(result):
            result = native_candidate
    return result


def _normalize_record_time(row: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(row)
    for key in ("recorded_at", "updated_at", "finished_at"):
        if normalized.get(key):
            normalized[key] = to_beijing_iso(normalized[key]) or normalized[key]
    return normalized



def parse_request_since(raw: str | None) -> datetime | None:
    """One strict timestamp contract for history list and ZIP export.

    A missing value means no time filter. Zoned timestamps honor their own
    offsets; naive values mean Beijing time, matching the admin UI.
    """
    source = str(raw or "").strip()
    if not source:
        return None
    if not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}"
        r"(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:?\d{2})?",
        source, flags=re.IGNORECASE,
    ):
        raise ValueError("Invalid since timestamp format")
    try:
        parsed = datetime.fromisoformat(source.replace("Z", "+00:00").replace("z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone(timedelta(hours=8)))
        offset = parsed.utcoffset()
        if offset is None or abs(offset.total_seconds()) > 14 * 3600:
            raise ValueError("Invalid timezone offset")
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError("Invalid since timestamp or timezone") from exc


def current_deployment_start(data_dir: Path, expected_sha: str) -> datetime | None:
    """Limit current-version results to the successful deployment instance.

    The same SHA may be deployed again. The completion time of the currently
    active successful deployment is an additional inclusive lower bound.
    """
    try:
        stored = read_private_bytes(data_dir / "admin-update-status.json")
        if stored is None:
            return None
        state = json.loads(stored.decode("utf-8"))
        if state.get("status") not in ("succeeded", "success") or state.get("deployed_commit") != expected_sha:
            return None
        completed = datetime.fromisoformat(str(state["completed_at"]).replace("Z", "+00:00"))
        return completed.astimezone(timezone.utc) if completed.tzinfo else None
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None


def request_record_created_before(row: dict[str, Any], ceiling: datetime) -> bool:
    try:
        recorded = datetime.fromisoformat(str(row.get("recorded_at") or "").replace("Z", "+00:00"))
        if recorded.tzinfo is None:
            recorded = recorded.replace(tzinfo=timezone(timedelta(hours=8)))
        return recorded.astimezone(timezone.utc) <= ceiling
    except (ValueError, OverflowError, TypeError):
        return False


def request_record_created_after(row: dict[str, Any], cutoff: datetime) -> bool:
    try:
        recorded = datetime.fromisoformat(str(row.get("recorded_at") or "").replace("Z", "+00:00"))
        if recorded.tzinfo is None:
            recorded = recorded.replace(tzinfo=timezone(timedelta(hours=8)))
        return recorded.astimezone(timezone.utc) >= cutoff
    except (ValueError, OverflowError, TypeError):
        return False


def _archive_filter_summary(row: dict[str, Any]) -> dict[str, Any]:
    result = {key: row.get(key) for key in (
        'request_id', 'recorded_at', 'request_server_commit', 'status', 'requested_model',
        'api_key_id', 'api_key_name', 'trace_id', 'client_id', 'error',
    ) if key in row}
    result['execution_mode'] = request_execution_mode_value(row)
    diagnostics = row.get('diagnostics')
    result['diagnostics'] = {'actual_model': diagnostics.get('actual_model')} if isinstance(diagnostics, dict) else {}
    return _normalize_record_time(result)


class TelemetryStore:
    def __init__(self, data_dir: Path, max_items: int = 500) -> None:
        self.path = data_dir / "request_history.jsonl"
        self.items: deque[dict[str, Any]] = deque(maxlen=max_items)
        self.archive_index = RequestArchiveIndex(self.path, self._open_history_file, _archive_filter_summary)
        self.lock = asyncio.Lock()
        self._restart_expiry_after = None
        self._recovery_warning_next_mono = 0.0
        self._recovery_warning_suppressed = 0
        self.usage_accounting = None  # Installed by create_app; one owner of quota deduction.

    def _open_history_file(self, *, append: bool = False, create: bool = False) -> int:
        """Open private telemetry without following links or accepting shared files."""
        if self.path.is_symlink():
            raise RuntimeError("Telemetry history cannot be a symbolic link")
        flags = (os.O_WRONLY | os.O_APPEND) if append else os.O_RDONLY
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        if create:
            flags |= os.O_CREAT
        fd = os.open(self.path, flags, 0o600)
        try:
            metadata = os.fstat(fd)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise RuntimeError("Telemetry history must be a private regular file")
            if os.name != "nt" and hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            return fd
        except Exception:
            os.close(fd)
            raise

    def _remember(self, record: dict[str, Any]) -> None:
        request_id = str(record.get("request_id") or "")
        if request_id:
            retained = [item for item in self.items if str(item.get("request_id") or "") != request_id]
            self.items = deque(retained, maxlen=self.items.maxlen)
        self.items.append(record)

    async def load(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = self._open_history_file()
        except FileNotFoundError:
            return
        try:
            latest: dict[tuple[str, str], dict[str, Any]] = {}
            order: list[tuple[str, str]] = []
            # Keep the validated descriptor open for the entire bounded-tail
            # read. Reopening by path after validation would reintroduce a
            # symlink/rename race between the check and the actual read.
            with os.fdopen(fd, "rb") as handle:
                for line_number, item in enumerate(iter_recent_jsonl(handle)):
                    request_id = str(item.get("request_id") or "")
                    record_key = ("request", request_id) if request_id else ("legacy-line", str(line_number))
                    if record_key in latest:
                        continue
                    latest[record_key] = _normalize_record_time(item)
                    order.append(record_key)
                    if len(order) >= (self.items.maxlen or 500):
                        break
            for record_key in reversed(order):
                self._remember(latest[record_key])
        except (OSError, ValueError, TypeError):
            self.items.clear()

    async def _durable_control_recovery_rows(self, status: str):
        after = -1
        while True:
            try:
                rows = await asyncio.to_thread(self.archive_index.startup_control_page, status, after)
            except Exception as error:
                self._warn_restart_recovery_failure("archive-control-index", error)
                return
            if not rows:
                return
            for after, row in rows:
                yield _normalize_record_time(row)

    async def recover_queued_after_restart(
        self, active_request_ids: set[str] | None = None,
    ) -> int:
        """Terminalize queued requests left behind by a previous server process.

        A queued row is written before Worker selection and before Broker
        allocation. It therefore proves that no Worker dispatch occurred.
        After restart the old admission queue no longer exists, so releasing
        those admission holds is safe. Running rows are deliberately untouched:
        they may have consumed provider usage before the process stopped.
        """
        active = {str(value) for value in (active_request_ids or set()) if value}
        recovered = 0
        async for row in self._durable_control_recovery_rows("queued"):
            request_id = str(row.get("request_id") or "")
            if (
                not request_id
                or request_id in active
                or str(row.get("status") or "").lower() != "queued"
            ):
                continue
            diagnostics = row.get("diagnostics")
            diagnostics = dict(diagnostics) if isinstance(diagnostics, dict) else {}
            diagnostics["request_admission_recovery"] = "server-restart-before-worker-dispatch"
            diagnostics["request_admission_failure_kind"] = "server_restart"
            try:
                saved = await self.upsert({
                    **row,
                    "status": "stalled",
                    "error": "Server restarted before Worker dispatch",
                    "diagnostics": diagnostics,
                }, expected_restart_row=row)
                if saved.get("status") == "stalled":
                    recovered += 1
            except Exception:
                # Keep the row visible for explicit reconciliation; do not
                # fail startup because one telemetry callback could not run.
                continue
        return recovered

    async def recover_paused_after_restart(
        self, active_request_ids: set[str] | None = None,
    ) -> int:
        """Fail closed for paused streams whose in-memory Broker was lost.

        The request's queued delivery events are process-local, so a paused
        stream cannot be resumed safely after a server restart. Preserve the
        record and explain why it was terminalized instead of leaving a
        permanently paused row with no controllable lease.
        """
        active = {str(value) for value in (active_request_ids or set()) if value}
        recovered = 0
        async for row in self._durable_control_recovery_rows("paused"):
            request_id = str(row.get("request_id") or "")
            if (
                not request_id
                or request_id in active
                or str(row.get("status") or "").lower() != "paused"
            ):
                continue
            diagnostics = row.get("diagnostics")
            diagnostics = dict(diagnostics) if isinstance(diagnostics, dict) else {}
            diagnostics.update({
                "admin_paused": False,
                "admin_pause_recovery": "server-restart-lost-in-memory-delivery-queue",
            })
            try:
                saved = await self.upsert({
                    **row,
                    "status": "stalled",
                    "error": "Server restarted while request output was paused; the in-memory delivery queue cannot be resumed",
                    "diagnostics": diagnostics,
                }, expected_restart_row=row)
                if saved.get("status") == "stalled":
                    recovered += 1
            except Exception:
                continue
        return recovered

    def _read_durable_restart_row(self, request_id: str) -> dict[str, Any] | None:
        row = self.archive_index.get_many({request_id}).get(request_id)
        return _normalize_record_time(row) if row is not None else None

    async def _durable_running_recovery_rows(self):
        after = -1
        while True:
            try:
                rows = await asyncio.to_thread(self.archive_index.recovery_page, "running", after)
            except Exception as error:
                self._warn_restart_recovery_failure("archive-index", error)
                return
            if not rows:
                return
            for after, row in rows:
                yield _normalize_record_time(row)

    async def recover_running_after_restart(
        self,
        active_request_ids: set[str] | None = None,
        event_journal: Any | None = None,
    ) -> int:
        """Enter a bounded reconnect grace for Mode 1 requests without a Broker lease.

        A process restart destroys the in-memory Broker queue and its original
        Worker WebSocket. The extension's terminal outbox may replay a verified
        terminal observation on its replacement socket; if it does not arrive
        before the deadline, the watchdog marks the request stalled.
        """
        active = {str(value) for value in (active_request_ids or set()) if value}
        recovered = 0
        async for row in self._durable_running_recovery_rows():
            request_id = str(row.get("request_id") or "")
            if (
                not request_id
                or request_id in active
                or row.get("web_chat_mode") is not True
                or str(row.get("status") or "").lower() != "running"
            ):
                continue
            key_id = str(row.get("api_key_id") or "")
            snapshot: dict[str, Any] = {}
            if event_journal is not None and key_id:
                try:
                    snapshot = await event_journal.snapshot(request_id, key_id)
                except Exception:
                    snapshot = {}
            partial = _restart_provisional_prefix(row, snapshot)
            diagnostics = row.get("diagnostics")
            diagnostics = dict(diagnostics) if isinstance(diagnostics, dict) else {}
            diagnostics.update({
                "web_chat_request_recovery": "awaiting-worker-terminal-replay",
                "web_chat_event_replay_available": bool(snapshot.get("last_event_id")),
                "web_chat_last_event_id": int(snapshot.get("last_event_id") or 0),
                "web_chat_partial_text_unverified": bool(partial),
                "web_chat_recovery_deadline_at": time.time() + 120.0,
            })
            try:
                saved = await self.upsert({
                    **row,
                    "status": "recovering",
                    "response_text": "",
                    "response_text_available": False,
                    "response_text_provisional": partial,
                    "response_text_provisional_chars": len(partial),
                    "response_text_provisional_unverified": bool(partial),
                    "error": "Server restarted; waiting briefly for the Worker's durable terminal outbox",
                    "diagnostics": diagnostics,
                }, expected_restart_row=row)
                if saved.get("status") == "recovering":
                    recovered += 1
            except Exception:
                # Keep startup available; an unreconciled row remains visible
                # for later inspection and must never be treated as active.
                continue
        return recovered

    def _warn_restart_recovery_failure(self, request_id: str, error: Exception) -> None:
        # Retry every watchdog tick, but do not let a persistent disk/wrapper
        # problem fill Runtime Logs once per request per second. One sample
        # per store/30s, with an aggregate count of suppressed failures.
        now = time.monotonic()
        if now < self._recovery_warning_next_mono:
            self._recovery_warning_suppressed += 1
            return
        suppressed = self._recovery_warning_suppressed
        self._recovery_warning_suppressed = 0
        self._recovery_warning_next_mono = now + 30.0
        logger.warning(
            "Mode 1 restart recovery finalization failed request_id=%s error_type=%s suppressed=%d",
            request_id, type(error).__name__, suppressed,
        )

    async def expire_recovering_after_restart(
        self,
        event_journal: Any | None = None,
        *,
        now: float | None = None,
        protected_request_ids: set[str] | None = None,
    ) -> int:
        """Fail closed after grace, excluding in-flight verified replay finalizers."""
        current = float(now if now is not None else time.time())
        expired = 0
        batch = await asyncio.to_thread(
            self.archive_index.due_recovery_page, current, self._restart_expiry_after,
        )
        self._restart_expiry_after = batch[-1][0] if len(batch) == 64 else None
        for _, row in batch:
            request_id = str(row.get("request_id") or "")
            diagnostics = row.get("diagnostics")
            diagnostics = diagnostics if isinstance(diagnostics, dict) else {}
            deadline = diagnostics.get("web_chat_recovery_deadline_at")
            if (
                (protected_request_ids is not None and request_id in protected_request_ids)
                or not request_id
                or row.get("web_chat_mode") is not True
                or str(row.get("status") or "").lower() != "recovering"
                or not isinstance(deadline, (int, float))
                or float(deadline) > current
            ):
                continue
            key_id = str(row.get("api_key_id") or "")
            snapshot: dict[str, Any] = {}
            if event_journal is not None and key_id:
                try:
                    snapshot = await event_journal.snapshot(request_id, key_id)
                except Exception:
                    snapshot = {}
            try:
                # snapshot() awaited disk I/O; a replay may have begun or
                # committed in the meantime. Never publish a stale terminal.
                if protected_request_ids is not None and request_id in protected_request_ids:
                    continue
                latest=await asyncio.to_thread(self._read_durable_restart_row, request_id)
                if not latest or latest.get("status")!="recovering":
                    continue
                # Re-read the persisted prefix and deadline after the journal
                # await. A newer compatible checkpoint or recovery lease may
                # already exist; never expire that newer recovery prematurely.
                latest_diagnostics = latest.get("diagnostics")
                next_diagnostics = dict(latest_diagnostics) if isinstance(latest_diagnostics, dict) else {}
                latest_deadline = next_diagnostics.get("web_chat_recovery_deadline_at")
                if (
                    not isinstance(latest_deadline, (int, float))
                    or float(latest_deadline) > current
                    or str(latest.get("api_key_id") or "") != key_id
                ):
                    continue
                partial = _restart_provisional_prefix(latest, snapshot)
                next_diagnostics.update({
                    "web_chat_request_recovery": "broker-state-lost-after-restart-grace-expired",
                    "web_chat_last_event_id": int(snapshot.get("last_event_id") or 0),
                    "web_chat_partial_text_unverified": bool(partial),
                })
                saved = await self.upsert({
                    **latest,
                    "status": "stalled",
                    "response_text": partial,
                    "response_text_available": False,
                    "error": "Worker did not replay a terminal event before the Broker restart recovery deadline",
                    "diagnostics": next_diagnostics,
                }, protected_request_ids=protected_request_ids,
                    expected_restart_row=latest, expected_recovering=(key_id, latest_deadline))
                if saved.get("status")!="stalled":
                    continue
                if event_journal is not None and key_id:
                    await event_journal.append_terminal(
                        request_id, key_id, "stalled",
                        "Worker terminal replay grace expired after server restart",
                    )
                expired += 1
            except Exception as error:
                # Do not falsely report a stalled terminal when persistence
                # was rejected. Keep recovery retryable and surface a bounded
                # diagnostic instead of silently hiding every failed tick.
                self._warn_restart_recovery_failure(request_id, error)
                continue
        return expired

    async def append(self, item: dict[str, Any]) -> None:
        await self.upsert(item)

    async def upsert(
        self, item: dict[str, Any], *,
        merge_diagnostics: bool = False,
        reconcile_running: bool = False,
        create_only: bool = False,
        protected_request_ids: set[str] | None = None,
        expected_recovering: tuple[str, int | float] | None = None,
        expected_restart_row: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        record = dict(item)
        trace_id = current_trace_id.get()
        if trace_id:
            record.setdefault("trace_id", trace_id)
        async with self.lock:
            request_id = str(record.get("request_id") or "")
            if create_only and not request_id:
                raise ValueError("create-only telemetry requires a request_id")
            existing = self.get(request_id) if request_id else None
            # A passive transport observation must not pull an evicted request
            # back into the live cache. Identity checks for authoritative writes
            # still consult the archive. Broker failure reconciliation is an
            # authoritative write, but it must never create or reopen a row.
            if expected_restart_row is not None:
                existing = await asyncio.to_thread(self._read_durable_restart_row, request_id)
                if existing != expected_restart_row:
                    return {}
            elif request_id and existing is None and (not merge_diagnostics or reconcile_running):
                existing = await asyncio.to_thread(self.get_archived, request_id)
            if reconcile_running and str((existing or {}).get("status") or "").lower() != "running":
                return {}
            if expected_recovering is not None:
                # The last read in the watchdog preceded this write lock.
                # Require the same owner, recovery status and deadline again
                # so a renewed grace or concurrent replay cannot be replaced.
                expected_owner, expected_deadline = expected_recovering
                current_diagnostics = (existing or {}).get("diagnostics")
                current_deadline = current_diagnostics.get("web_chat_recovery_deadline_at") if isinstance(current_diagnostics, dict) else None
                if (not existing or existing.get("status") != "recovering"
                        or existing.get("web_chat_mode") is not True
                        or str(existing.get("api_key_id") or "") != expected_owner
                        or type(current_deadline) not in (int, float)
                        or current_deadline != expected_deadline):
                    # Like reconcile_running, an empty result means this
                    # particular guarded write did not own a transition.
                    return {}
            # Mode is captured at the authenticated ingress boundary, not
            # inferred from a model name, API-key label, or request type.
            # Existing request identity owns an immutable mode across terminal,
            # detached-finalizer and Worker-replay writes.
            existing_mode = request_execution_mode_value(existing)
            if existing_mode in {"mode1", "mode2"}:
                record["execution_mode"] = existing_mode
            else:
                web_chat_evidence = (
                    record.get("web_chat_mode") is True
                    or (existing or {}).get("web_chat_mode") is True
                    or str(record.get("auth_kind") or (existing or {}).get("auth_kind") or "").lower() == "web_chat"
                )
                current_mode = request_execution_mode_context.get()
                if web_chat_evidence:
                    record["execution_mode"] = "mode1"
                elif current_mode in {"mode1", "mode2"}:
                    record["execution_mode"] = current_mode
                elif record.get("execution_mode") not in {"mode1", "mode2"}:
                    record.pop("execution_mode", None)
            # Check the live finalizer fence inside the write lock as well.
            if protected_request_ids is not None and request_id in protected_request_ids:
                return dict(existing or {})
            if existing:
                existing_response_id = str(existing.get("response_id") or "")
                incoming_response_id = str(record.get("response_id") or "")
                if (
                    existing_response_id and incoming_response_id
                    and existing_response_id != incoming_response_id
                ):
                    # A request ID is immutable once admitted. Without this
                    # guard, a second POST could overwrite the queued/running
                    # row of the first request before Broker/quota admission
                    # rejects the duplicate dispatch.
                    raise DuplicateRequestIdentity(
                        "request_id is already bound to another response"
                    )
            if create_only and existing:
                raise DuplicateRequestIdentity("request_id already exists")
            if merge_diagnostics:
                # Read AND merge inside the same lock protecting the append.
                # A passive SSE observer must never overwrite a more recent
                # Worker terminal, native capture or media/file diagnosis.
                if not existing:
                    raise KeyError(f"Unknown request: {request_id}")
                delta = record.get("diagnostics")
                if not isinstance(delta, dict):
                    raise ValueError("Diagnostic patch must be an object")
                previous = existing.get("diagnostics")
                record["diagnostics"] = {
                    **(previous if isinstance(previous, dict) else {}),
                    **delta,
                }
            elif existing and isinstance(record.get("diagnostics"), dict):
                # Transport observation is owned by the ASGI observer, not by
                # late Worker snapshots. A detached terminal/finalizer may
                # asynchronously upsert an older whole diagnostics dict after
                # the observer's atomic patch and erase the delivered/closed
                # framing proof. Preserve ONLY the three previously verified
                # transport fields, leaving other Worker fields unchanged.
                previous = existing.get("diagnostics")
                if (isinstance(previous, dict)
                        and isinstance(previous.get("api_stream_transport_truth"), dict)):
                    incoming = dict(record["diagnostics"])
                    for key in (
                        "api_stream_transport_truth",
                        "api_stream_peer_disconnect_seen",
                        "api_delivery_state",
                    ):
                        if key in previous:
                            incoming[key] = previous[key]
                    record["diagnostics"] = incoming
            # Request-v6's first terminal is authoritative. An asynchronous
            # observer or late write from an earlier running snapshot may not
            # reopen the completed/error request or replace its final body.
            if existing and str(existing.get("status") or "") in {
                "completed", "error", "cancelled", "stalled", "timeout",
            } and record.get("status") is not None and (
                str(record["status"]) != str(existing["status"])
            ):
                return dict(existing)
            # Stamp at creation, not when a later status update is written.
            # Historical unversioned requests must remain unversioned.
            if existing:
                record.pop("request_server_version", None)
                record.pop("request_server_commit", None)
                record.pop("recorded_at", None)
                if existing.get("finished_at"):
                    record.pop("finished_at", None)
            else:
                from .runtime_contract import SERVER_RUNTIME_VERSION
                record["request_server_version"] = SERVER_RUNTIME_VERSION
                # Never trust an upstream-supplied revision. Stamp the actual
                # running code at request creation and keep it immutable.
                commit = runtime_code_sha()
                if commit:
                    record["request_server_commit"] = commit
                else:
                    record.pop("request_server_commit", None)
            record = {**(existing or {}), **record}
            # A Worker can stream an unverified page/Markdown preview into
            # request history before it has a trustworthy chat.completed.
            # A failed/stalled/cancelled terminal MUST NOT expose this as the
            # final "generated reply". Real req_b734ffd3 had completion_chars=0
            # and status=stalled but retained a 7.4k-character response_text
            # (including partial UI fragments) via the prior shallow merge.
            #
            # Retain a bounded forensic copy, clearly distinguished from
            # final delivery, for admin diagnostics. Never re-label a partial
            # candidate as a completed OpenAI response, and never affect the
            # authoritative Broker terminal status.
            if record.get("status") in {"error", "cancelled", "stalled", "timeout"}:
                candidate = record.get("response_text")
                incoming_diagnostics = record.get("diagnostics")
                replayed_terminal = (
                    isinstance(incoming_diagnostics, dict)
                    and incoming_diagnostics.get("web_chat_request_recovery")
                    == "worker-terminal-replayed-after-broker-restart"
                )
                previous_candidate = (
                    existing.get("response_text_provisional")
                    if isinstance(existing, dict) else None
                )
                recovery_kind = str(
                    incoming_diagnostics.get("web_chat_request_recovery") or ""
                ) if isinstance(incoming_diagnostics, dict) else ""
                # A replay of the owner-bound journal may extend an existing
                # provisional prefix after a lost Broker lease. Do not replace
                # a conflicting forensic candidate, including a late retry.
                recovered_prefix_extension = (
                    recovery_kind in {
                        "broker-state-lost-during-replay",
                        "broker-state-lost-after-restart-grace-expired",
                    }
                    and record.get("status") == "stalled"
                    and request_execution_mode_value(record) == "mode1"
                    and isinstance(previous_candidate, str)
                    and isinstance(candidate, str)
                    and len(candidate) > len(previous_candidate)
                    and candidate.startswith(previous_candidate)
                )
                if isinstance(candidate, str) and candidate and (
                    not isinstance(previous_candidate, str)
                    or not previous_candidate
                    or replayed_terminal
                    or recovered_prefix_extension
                ):
                    # Preserve the first forensic candidate against late,
                    # conflicting partial snapshots. An owner-bound durable
                    # Worker terminal replay may replace an older preview;
                    # ordinary recovery may only extend its known prefix.
                    forensic_limit = (
                        256_000
                        if recovery_kind in {
                            "worker-terminal-replayed-after-broker-restart",
                            "broker-state-lost-after-restart-grace-expired",
                            "broker-state-lost-during-replay",
                        }
                        else 50_000
                    )
                    record["response_text_provisional"] = candidate[:forensic_limit]
                    record["response_text_provisional_chars"] = len(candidate)
                    record["response_text_provisional_unverified"] = True
                record["response_text"] = ""
                record["response_text_available"] = False
                record["completion_chars"] = 0
            record.setdefault("recorded_at", utc_now())
            record["updated_at"] = utc_now()
            if str(record.get("status") or "") in {"completed", "error", "cancelled", "stalled", "timeout"}:
                record.setdefault("finished_at", utc_now())
            record = _normalize_record_time(record)
            self._remember(record)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = self._open_history_file(append=True, create=True)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        if self.usage_accounting is not None:
            await self.usage_accounting(record)
        return dict(record)

    async def update(self, request_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        if not await asyncio.to_thread(self.get_archived, request_id):
            raise KeyError(f"Unknown request: {request_id}")
        return await self.upsert({"request_id": request_id, **changes})

    async def merge_diagnostics(
        self, request_id: str, patch: dict[str, Any],
    ) -> dict[str, Any]:
        """Merge only supplied evidence keys, atomically with other telemetry.

        Diagnostic snapshots must not be read outside the store lock and
        rewritten later by a passive observer. A missing/evicted request
        cannot be resurrected by late HTTP transport observation.
        """
        if not isinstance(request_id, str) or not request_id:
            raise KeyError("Unknown request")
        if not isinstance(patch, dict):
            raise ValueError("Diagnostic patch must be an object")
        return await self.upsert(
            {"request_id": request_id, "diagnostics": patch},
            merge_diagnostics=True,
        )

    def recent(self, limit: int = 100) -> list[dict[str, Any]]:
        size = max(1, min(int(limit), self.items.maxlen or 500))
        return list(self.items)[-size:][::-1]

    def get(self, request_id: str) -> dict[str, Any] | None:
        for row in reversed(self.items):
            if str(row.get("request_id") or "") == request_id:
                return dict(row)
        return None

    def get_many_persisted(self, request_ids: set[str]) -> dict[str, dict[str, Any]]:
        """Return the newest persisted rows for exact IDs using the bounded JSONL tail.

        Recovery may need a committing request older than the in-memory 500-row
        window. This read-only path scans one bounded tail once for all IDs.
        """
        targets = {str(value) for value in request_ids if str(value)}
        if not targets:
            return {}
        found: dict[str, dict[str, Any]] = {}
        try:
            for row in iter_recent_jsonl(self.path):
                request_id = str(row.get("request_id") or "")
                if request_id in targets and request_id not in found:
                    found[request_id] = _normalize_record_time(row)
                    if len(found) == len(targets):
                        break
        except OSError:
            # A failed disk read is not proof of completion. In-memory rows
            # remain a best-effort fallback; unresolved reservations stay held.
            pass
        for request_id in targets - set(found):
            cached = self.get(request_id)
            if cached is not None:
                found[request_id] = cached
        return found

    def get_many_archived(self, request_ids: set[str]) -> dict[str, dict[str, Any]]:
        targets = {str(rid) for rid in request_ids if rid}
        found = {}
        for rid in targets:
            cached = self.get(rid)
            if cached is not None:
                found[rid] = cached
        if targets - set(found):
            found.update({rid: _normalize_record_time(row) for rid, row in
                          self.archive_index.get_many(targets - set(found)).items()})
        return found

    def get_archived(self, request_id: str) -> dict[str, Any] | None:
        cached = self.get(request_id)
        return cached if cached is not None else self.get_many_archived({request_id}).get(request_id)

    def query(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        status: str | None = None,
        model: str | None = None,
        key_id: str | None = None,
        q: str | None = None,
        since: datetime | None = None,
        current_version_only: bool = False,
        server_version: str | None = None,
        server_commit: str | None = None,
        source: str | None = None,
        execution_mode: str | None = None,
        playground_request_ids: set[str] | None = None,
        include_archived: bool = False,
        include_raw: bool = False,
        archive_snapshot: str | None = None,
    ) -> dict[str, Any]:
        # Query consumers are allowed to decorate/redact list rows. Return copies
        # so list-only redaction (final_prompt/response_text) can never mutate the
        # authoritative in-memory detail record used by /api/admin/requests/{id}.
        rows = (dict(row) for row in reversed(self.items))
        query_ends_at = datetime.now(timezone.utc)
        deployment_start = current_deployment_start(self.path.parent, server_commit or '') if current_version_only else None
        status_value = (status or "").strip().lower()
        model_value = (model or "").strip().lower()
        key_value = (key_id or "").strip()
        search = (q or "").strip().lower()
        source_value = (source or "").strip().lower()
        execution_mode_value_filter = (execution_mode or "").strip().lower()
        if source_value not in {"", "playground", "external"}:
            raise ValueError("Unsupported request source")
        if execution_mode_value_filter not in {"", "mode1", "mode2", "unknown"}:
            raise ValueError("Unsupported request execution mode")
        if source_value and playground_request_ids is None:
            raise ValueError("Request source needs verified Playground run IDs")
        known_tests = set(playground_request_ids or ())

        def matches(row: dict[str, Any]) -> bool:
            if execution_mode_value_filter and request_execution_mode_value(row) != execution_mode_value_filter:
                return False
            if source_value:
                test_request = str(row.get("request_id") or "") in known_tests
                if (source_value == "playground") != test_request:
                    return False
            if current_version_only and (
                not server_commit
                or str(row.get("request_server_commit") or "") != server_commit
            ):
                return False
            if deployment_start is not None and not request_record_created_after(row, deployment_start):
                return False
            if since is not None and not request_record_created_after(row, since):
                return False
            # Legacy undated records remain visible without a time predicate.
            # When a time/version window is selected, a missing creation time
            # cannot be proven to fall inside the requested interval.
            if row.get('recorded_at'):
                if not request_record_created_before(row, query_ends_at):
                    return False
            elif since is not None or current_version_only:
                return False
            if status_value and str(row.get("status") or "").lower() != status_value:
                return False
            requested_model = str(row.get("requested_model") or "")
            actual_model = str((row.get("diagnostics") or {}).get("actual_model") or "")
            if model_value and model_value not in requested_model.lower() and model_value not in actual_model.lower():
                return False
            if key_value and str(row.get("api_key_id") or "") != key_value:
                return False
            if search:
                haystack = " ".join(
                    str(value or "")
                    for value in (
                        row.get("request_id"),
                        request_execution_mode_value(row),
                        row.get("trace_id"),
                        row.get("client_id"),
                        row.get("requested_model"),
                        actual_model,
                        row.get("api_key_id"),
                        row.get("api_key_name"),
                        row.get("error"),
                    )
                ).lower()
                if search not in haystack:
                    return False
            return True

        safe_limit = max(1, min(int(limit), 500 if include_archived else (self.items.maxlen or 500)))
        safe_offset = max(0, int(offset))
        snapshot = None
        if include_archived:
            filtered, total, snapshot = self.archive_index.query(
                matches, safe_limit, safe_offset, archive_snapshot)
            filtered = [_normalize_record_time(row) for row in filtered]
            # A store without a persisted file can still expose in-memory test
            # fixtures; a real persisted snapshot never mixes cache versions.
        if not include_archived or snapshot is None:
            filtered = []
            total = 0
            for row in rows:
                if not matches(row):
                    continue
                if safe_offset <= total < safe_offset + safe_limit:
                    filtered.append(row)
                total += 1
        # The list endpoint is a searchable summary, not a forensic-response
        # download. Keep raw provisional text only in authenticated per-ID
        # details and request-log ZIPs, never in list rows.
        for row in filtered:
            row["execution_mode"] = request_execution_mode_value(row)
            if not include_raw:
                row.pop("response_text_provisional", None)
        if playground_request_ids is not None:
            for row in filtered:
                row["request_source"] = (
                    "playground" if str(row.get("request_id") or "") in known_tests
                    else "external"
                )
        return {
            "data": filtered,
            "total": total,
            "limit": safe_limit,
            "offset": safe_offset,
            **({"archive_snapshot": snapshot} if include_archived else {}),
        }

    def key_stats(self) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for row in self.items:
            key_id = str(row.get("api_key_id") or "")
            if not key_id:
                continue
            stats = result.setdefault(
                key_id,
                {
                    "request_count": 0,
                    "completed_requests": 0,
                    "error_requests": 0,
                    "estimated_tokens": 0,
                    "last_request_at": None,
                },
            )
            stats["request_count"] += 1
            if row.get("status") == "completed":
                stats["completed_requests"] += 1
            elif row.get("status") in {"error", "cancelled", "stalled", "timeout"}:
                stats["error_requests"] += 1
            stats["estimated_tokens"] += int((row.get("usage") or {}).get("total_tokens") or 0)
            stats["last_request_at"] = row.get("recorded_at") or stats["last_request_at"]
        return result

    def summary(self) -> dict[str, Any]:
        rows = list(self.items)
        completed = [row for row in rows if row.get("status") == "completed"]
        errors = [row for row in rows if row.get("status") in {"error", "cancelled", "stalled", "timeout"}]
        running = [row for row in rows if row.get("status") == "running"]
        terminal_count = len(completed) + len(errors)
        prompt_tokens = sum(int((row.get("usage") or {}).get("prompt_tokens") or 0) for row in rows)
        completion_tokens = sum(int((row.get("usage") or {}).get("completion_tokens") or 0) for row in rows)
        total_ms_values = [
            float((row.get("timings") or {}).get("total_ms"))
            for row in completed
            if (row.get("timings") or {}).get("total_ms") is not None
        ]
        first_token_values = [
            float((row.get("timings") or {}).get("first_token_ms"))
            for row in completed
            if (row.get("timings") or {}).get("first_token_ms") is not None
        ]
        return {
            "retained_requests": len(rows),
            "completed_requests": len(completed),
            "error_requests": len(errors),
            "running_requests": len(running),
            "success_rate": round((len(completed) / terminal_count * 100), 2) if terminal_count else 100.0,
            "estimated_prompt_tokens": prompt_tokens,
            "estimated_completion_tokens": completion_tokens,
            "estimated_total_tokens": prompt_tokens + completion_tokens,
            "avg_total_ms": round(sum(total_ms_values) / len(total_ms_values), 1) if total_ms_values else None,
            "avg_first_token_ms": round(sum(first_token_values) / len(first_token_values), 1) if first_token_values else None,
            "token_estimator": "chat2api-heuristic-v1",
            "token_usage_is_estimated": True,
            "timestamp_timezone": "Asia/Shanghai",
        }
