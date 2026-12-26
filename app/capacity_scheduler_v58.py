from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request

from .admin_auth import SESSION_COOKIE

from .broker import RequestState


PATCH_ID = "server-single-authority-window-count-v59"
CONFIG_FILENAME = "capacity_v57.json"  # keep path; migrate legacy max_concurrency values
DEFAULT_WINDOW_COUNT = 3
DEFAULT_WORKER_CONCURRENCY = DEFAULT_WINDOW_COUNT  # compatibility alias
MIN_LIMIT = 1
MAX_LIMIT = 32
RATE_LIMIT_DEFAULT_SECONDS = 300
RATE_LIMIT_MAX_SECONDS = 3600
RATE_LIMIT_MAX_STRIKES = 8
RATE_LIMIT_PATTERNS = (
    "chatgpt is temporarily rate limited",
    "too many requests",
    "requests too quickly",
    "requests are too frequent",
    "temporarily limited access",
    "请求过于频繁",
    "请稍等几分钟",
)


def _limit(value: Any, default: int = DEFAULT_WORKER_CONCURRENCY) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = int(default)
    return max(MIN_LIMIT, min(MAX_LIMIT, parsed))


def _load_worker_limits(path: Path) -> dict[str, Any]:
    result: dict[str, Any] = {
        "default_window_count": DEFAULT_WINDOW_COUNT,
        "default_worker_concurrency": DEFAULT_WINDOW_COUNT,
        "workers": {},
    }
    if not path.exists():
        return result
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return result
    if not isinstance(raw, dict):
        return result
    default_count = _limit(
        raw.get("default_window_count", raw.get("default_worker_concurrency")),
        DEFAULT_WINDOW_COUNT,
    )
    result["default_window_count"] = default_count
    result["default_worker_concurrency"] = default_count
    workers: dict[str, dict[str, int]] = {}
    for client_id, row in (raw.get("workers") or {}).items():
        if not isinstance(row, dict):
            continue
        workers[str(client_id)] = {
            "window_count": _limit(
                row.get("window_count", row.get("max_concurrency")),
                default_count,
            )
        }
    result["workers"] = workers
    return result


def _save_worker_limits(path: Path, config: dict[str, Any]) -> None:
    """Persist one Worker window-count setting, migrating old concurrency names.

    The configured count is the complete physical total, including windows
    currently executing requests. Legacy max_concurrency aliases are written
    during migration so an older rollback image can still read the setting.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    default_count = int(config.get("default_window_count", config.get("default_worker_concurrency", DEFAULT_WINDOW_COUNT)))
    payload = {
        "version": 59,
        "scheduler_authority": PATCH_ID,
        "default_window_count": default_count,
        "default_worker_concurrency": default_count,
        "default_reserve_windows": 0,
        "workers": {
            str(client_id): {
                "window_count": int(row.get("window_count", row.get("max_concurrency", default_count))),
                "max_concurrency": int(row.get("window_count", row.get("max_concurrency", default_count))),
                "reserve_windows": 0,
            }
            for client_id, row in sorted(config["workers"].items())
        },
        "keys": {},
    }
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def install_capacity_scheduler_v58(app: FastAPI) -> FastAPI:
    """Install the one server-side request-admission authority.

    The invariant is deliberately simple:

    * API keys have no per-key concurrency limit;
    * the configured Worker max concurrency is a hard request-admission ceiling;
    * requests wait in a single Worker FIFO without a second key admission;
    * Chrome receives only already-admitted requests and therefore does not own
      a second FIFO or speculative per-key worker allocator.
    """
    if getattr(app.state, "capacity_scheduler_v58_installed", False):
        return app

    broker = app.state.broker
    registry = app.state.registry
    settings = app.state.settings
    config_path = Path(settings.data_dir) / CONFIG_FILENAME
    config = _load_worker_limits(config_path)

    broker.client_active_requests = getattr(broker, "client_active_requests", {})
    condition = getattr(broker, "_chat2api_v21_condition", None)
    if condition is None:
        condition = asyncio.Condition()
        broker._chat2api_v21_condition = condition

    worker_queues: dict[str, deque[str]] = defaultdict(deque)
    # A single v58 FIFO owns these admission reservations. IDs correspond
    # to verified v132 standby windows, not new physical-window ownership.
    pool_window_claims: dict[str, dict[str, int | None]] = defaultdict(dict)
    # A claimed physical ID cannot be offered again immediately upon HTTP
    # release: the last ready-window snapshot may predate Chrome's claim.
    # Wait until a verified status actually sees that ID leave standby.
    retired_window_claims: dict[str, set[int]] = defaultdict(set)
    cooldown_until: dict[str, float] = {}
    rate_limit_strikes: dict[str, int] = {}

    base_release = broker.release
    base_publish = broker.publish
    base_send = registry.send
    base_summaries = registry.summaries
    # The final Worker FIFO is installed after account-generation admission.
    # Preserve that earlier account policy instead of silently replacing a
    # Free account's one-generation safety limit with its warm-window count.
    base_account_generation_limit_for = getattr(broker, "account_generation_limit_for", None)
    base_account_capacity_snapshot = getattr(broker, "capacity_snapshot", None)

    def account_generation_snapshot(client_id: str) -> dict[str, Any]:
        if callable(base_account_capacity_snapshot):
            try:
                value = base_account_capacity_snapshot(str(client_id))
                if isinstance(value, dict):
                    return value
            except Exception:
                pass
        return {}


    def worker_window_count(client_id: str) -> int:
        row = config["workers"].get(str(client_id)) or {}
        return _limit(
            row.get("window_count", row.get("max_concurrency")),
            config["default_window_count"],
        )

    # Compatibility alias used by existing diagnostics and Worker control payloads.
    def worker_baseline_total(client_id: str) -> int:
        return worker_window_count(client_id)

    def verified_window_capacity(client_id: str) -> dict[str, Any]:
        """Observe verified standby IDs for a physical lease; never grant extra capacity."""
        client_id = str(client_id)
        metadata = getattr(registry.clients.get(client_id), "metadata", None) or {}
        received = getattr(registry, "worker_pool_capacity_received_at", {}).get(client_id)
        age = max(0.0, time.monotonic() - float(received)) if received is not None else None
        fresh = (
            metadata.get("worker_pool_admission_revision") == 224
            and age is not None and age <= 45.0
        )
        if not fresh:
            return {"fresh": False, "age_seconds": round(age, 2) if age is not None else None}
        try:
            active = max(0, min(MAX_LIMIT, int(metadata.get("worker_pool_active_windows") or 0)))
            raw_ids = metadata.get("worker_pool_ready_window_ids")
            if not isinstance(raw_ids, list):
                raise ValueError("Missing verified standby identities")
            verified_ids = list(dict.fromkeys(
                identifier for item in raw_ids[:MAX_LIMIT]
                if (identifier := int(item)) > 0
            ))
        except (TypeError, ValueError):
            return {"fresh": False, "age_seconds": round(age, 2)}
        # Cross-check the pool's capacity IDs against the independent live
        # Chrome-window observer. A fresh Worker heartbeat can still carry an
        # old pool ID after a request-scoped window has already been removed.
        manager = metadata.get("window_manager_v90")
        manager_ready_ids: set[int] | None = None
        manager_filtered_ids: list[int] = []
        manager_reported_ready = None
        if isinstance(manager, dict) and int(manager.get("revision") or 0) >= 90 and isinstance(manager.get("active"), list):
            manager_ready_ids = set()
            for row in manager["active"][:MAX_LIMIT]:
                if not isinstance(row, dict) or str(row.get("status") or "").lower() != "ready":
                    continue
                if row.get("route_key") or row.get("request_id"):
                    continue
                try:
                    identifier = int(row.get("window_id") or 0)
                except (TypeError, ValueError):
                    continue
                if identifier > 0:
                    manager_ready_ids.add(identifier)
            manager_reported_ready = len(manager_ready_ids)
            manager_filtered_ids = [identifier for identifier in verified_ids if identifier not in manager_ready_ids]
            verified_ids = [identifier for identifier in verified_ids if identifier in manager_ready_ids]
        claims = pool_window_claims.get(client_id, {})
        held_ids = {item for item in claims.values() if item is not None}
        retired = retired_window_claims[client_id]
        retired.intersection_update(verified_ids)
        # Once the ID disappeared from a verified ready snapshot, its old
        # reservation epoch is over. A later reappearance can be reallocated.
        unheld = [
            item for item in verified_ids
            if item not in held_ids and item not in retired
        ]
        # Some calls were admitted during an older Worker version/telemetry
        # outage; only their count beyond reported physical active windows
        # consumes extra ready capacity.
        unknown_claims = sum(value is None for value in claims.values())
        anonymous_pending = max(0, unknown_claims - active)
        spare = max(0, len(unheld) - anonymous_pending)
        if metadata.get("worker_pool_login_ready") is not True:
            spare = 0
        return {
            "fresh": True,
            "age_seconds": round(age, 2),
            "verified_ready_windows": len(verified_ids),
            "window_manager_crosscheck": manager_ready_ids is not None,
            "window_manager_reported_ready_windows": manager_reported_ready,
            "window_manager_filtered_window_ids": manager_filtered_ids,
            "observed_active_windows": active,
            "reserved_window_ids": sorted(held_ids),
            "retired_window_claims": sorted(retired),
            "anonymous_pending_claims": anonymous_pending,
            "available_window_ids": unheld[:spare],
            "unclaimed_ready_windows": spare,
        }

    def worker_limit(client_id: str) -> int:
        # Physical warm-window capacity and account generation capacity are
        # separate. A Free ChatGPT account may keep N warm windows but must only
        # dispatch one generation at a time; paid/unknown accounts retain the
        # configured physical limit.
        configured = worker_window_count(client_id)
        account = account_generation_snapshot(client_id)
        if str(account.get("account_type") or "").lower() != "free":
            return configured
        raw_limit = account.get("limit_units")
        if raw_limit is None and callable(base_account_generation_limit_for):
            try:
                raw_limit = base_account_generation_limit_for(str(client_id))
            except Exception:
                raw_limit = None
        try:
            account_limit = max(1, int(raw_limit))
        except (TypeError, ValueError):
            account_limit = 1
        return min(configured, account_limit)

    def logical_key() -> str:
        return str(registry.routing_key_context.get() or "master")

    def used_units(client_id: str) -> int:
        active = broker.client_active_requests.get(str(client_id), {})
        return len(active) if isinstance(active, dict) else 0

    def queue_depth(client_id: str) -> int:
        return len(worker_queues.get(str(client_id), ()))

    def rate_limit_remaining(client_id: str) -> float:
        return max(0.0, float(cooldown_until.get(str(client_id), 0.0)) - time.time())

    def worker_upgrade_maintenance_active(client_id: str) -> bool:
        client = registry.clients.get(str(client_id))
        if client is None:
            return False
        metadata = getattr(client, "metadata", None)
        metadata = dict(metadata) if isinstance(metadata, dict) else {}
        marker = metadata.get("worker_maintenance")
        if not isinstance(marker, dict) or marker.get("active") is not True:
            return False
        try:
            expires_at = float(marker.get("expires_at_epoch") or 0)
        except (TypeError, ValueError):
            expires_at = 0
        if expires_at and expires_at <= time.time():
            return False
        # Host drain protects a shared restart. Once the upgrade is terminal,
        # each extension can resume on its own fresh, unclaimed physical slot.
        # Never clear the host marker here: offline siblings still need it.
        if (marker.get("phase") == "warmup" and marker.get("reason") == "worker-upgrade"
                and client_id in registry.online_client_ids()):
            try:
                terminal = float(marker["upgrade_terminal_at_monotonic"])
                received = float(registry.worker_pool_capacity_received_at[client_id])
            except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
                return True
            if 0 < terminal <= received <= time.monotonic():
                evidence = verified_window_capacity(client_id)
                if evidence.get("fresh") and evidence.get("available_window_ids"):
                    return False
        return True

    def worker_queue_wait_limit_seconds(client_id: str) -> float:
        override = getattr(app.state, "worker_capacity_queue_wait_seconds", None)
        raw = override
        if raw is None:
            raw = account_generation_snapshot(client_id).get("account_generation_queue_wait_seconds")
        try:
            value = float(raw) if raw is not None else 600.0
        except (TypeError, ValueError):
            value = 600.0
        return max(0.1, min(1800.0, value))

    def first_eligible(client_id: str) -> str | None:
        queue = worker_queues.get(str(client_id))
        return queue[0] if queue else None

    def capacity_snapshot(client_id: str) -> dict[str, Any]:
        configured = worker_window_count(client_id)
        account = account_generation_snapshot(client_id)
        account_type = str(account.get("account_type") or "unknown").lower()
        generation_limit = worker_limit(client_id)
        used = used_units(client_id)
        remaining = rate_limit_remaining(client_id)
        evidence = verified_window_capacity(client_id)
        generation_limit_source = (
            "account-free-safety"
            if account_type == "free" and generation_limit < configured
            else "configured-window-count-v59"
        )
        return {
            "verified_pool_capacity": evidence,
            # Keep the legacy limit_units field physical: other window-pool
            # consumers use it to describe the warm browser pool. Admission
            # uses generation_limit_units, which may be lower for Free accounts.
            "limit_units": configured,
            "generation_limit_units": generation_limit,
            "generation_available_units": max(0, generation_limit - used),
            "configured_limit_units": configured,
            "window_count": configured,
            "configured_window_count": configured,
            "baseline_total_window_target": configured,
            "dynamic_window_buffer": 0,
            "standby_admission_permits": 0,
            "verified_ready_required_when_fresh": True,
            "used_units": used,
            "available_units": max(0, configured - used),
            "active_requests": used,
            "request_weights": dict(broker.client_active_requests.get(str(client_id), {}) or {}),
            "queued_requests": queue_depth(client_id),
            "limit_source": "configured-window-count-v59",
            "generation_limit_source": generation_limit_source,
            "worker_explicit_limit": str(client_id) in config["workers"],
            "account_type": account_type,
            "account_generation_limit": generation_limit,
            "account_generation_queue": bool(account.get("account_generation_queue", True)),
            "account_generation_queue_wait_seconds": account.get("account_generation_queue_wait_seconds"),
            "reserve_window_target": 0,
            "current_window_count_includes_active": True,
            "speculative_window_pool": False,
            "scheduler_authority": PATCH_ID,
            "rate_limit_cooldown_active": remaining > 0,
            "rate_limit_cooldown_remaining_seconds": round(remaining, 1),
            "rate_limit_circuit_strikes": int(rate_limit_strikes.get(str(client_id), 0)),
        }

    async def create(request_id: str, client_id: str):
        request_id = str(request_id)
        client_id = str(client_id)
        key_id = logical_key()
        started = time.perf_counter()
        loop = asyncio.get_running_loop()
        queue_wait_limit = worker_queue_wait_limit_seconds(client_id)
        queue_deadline = loop.time() + queue_wait_limit
        worker_queue = worker_queues[client_id]
        worker_queue.append(request_id)
        maintenance_wait_total = 0.0
        maintenance_wait_started: float | None = None

        try:
            async with condition:
                while True:
                    now = loop.time()
                    if worker_upgrade_maintenance_active(client_id):
                        if maintenance_wait_started is None:
                            maintenance_wait_started = now
                        # Keep the same FIFO item queued through both the
                        # restart outage and post-restart browser warmup. During
                        # warmup the Worker may be selectable, but it must not
                        # consume a request slot until at least one window is
                        # verified ready.
                        try:
                            await asyncio.wait_for(condition.wait(), timeout=1.0)
                        except asyncio.TimeoutError:
                            pass
                        continue
                    if client_id not in registry.online_client_ids():
                        raise RuntimeError(
                            "selected extension went offline while waiting in the canonical API queue"
                        )
                    if maintenance_wait_started is not None:
                        maintenance_duration = max(0.0, now - maintenance_wait_started)
                        maintenance_wait_total += maintenance_duration
                        queue_deadline += maintenance_duration
                        maintenance_wait_started = None
                    queue_remaining = queue_deadline - now
                    if queue_remaining <= 0:
                        raise RuntimeError(
                            "worker_capacity_queue_timeout "
                            f"(configured={worker_limit(client_id)}, waited={round(queue_wait_limit, 1)}s)"
                        )
                    remaining = rate_limit_remaining(client_id)
                    # A fresh v224 pool report with ZERO unclaimed ready
                    # physical windows must never be routed immediately. Such
                    # requests generated 9 avoidable 'standby still loading'
                    # 502s in the v239 evidence. Wait on this SAME FIFO until
                    # Chrome reports an actual ready window; no second queue.
                    pool = verified_window_capacity(client_id)
                    pool_has_ready = (
                        not pool.get("fresh")
                        or int(pool.get("unclaimed_ready_windows") or 0) > 0
                    )
                    worker_ready = (
                        used_units(client_id) < worker_limit(client_id)
                        and first_eligible(client_id) == request_id
                        and pool_has_ready
                    )
                    if worker_ready and remaining <= 0:
                        break
                    if remaining > 0:
                        try:
                            await asyncio.wait_for(condition.wait(), timeout=max(0.1, min(remaining, queue_remaining, 30.0)))
                        except asyncio.TimeoutError:
                            pass
                    else:
                        # Broker releases, configuration changes or newly
                        # verified idle window evidence may unblock FIFO, but
                        # physical standby never increases the configured N.
                        try:
                            await asyncio.wait_for(condition.wait(), timeout=max(0.1, min(queue_remaining, 1.0)))
                        except asyncio.TimeoutError:
                            pass

                if request_id in broker.requests:
                    raise RuntimeError(f"Duplicate request_id: {request_id}")
                try:
                    worker_queue.remove(request_id)
                except ValueError:
                    pass

                loop = asyncio.get_running_loop()
                state = RequestState(request_id=request_id, client_id=client_id, final_future=loop.create_future())
                before = used_units(client_id)
                evidence_at_admission = verified_window_capacity(client_id)
                available_ids = evidence_at_admission.get("available_window_ids") or []
                selected_window_id = available_ids[0] if available_ids else None
                pool_window_claims[client_id][request_id] = selected_window_id
                broker.requests[request_id] = state
                broker.client_active_requests.setdefault(client_id, {})[request_id] = 1
                broker.client_requests.setdefault(client_id, request_id)
                state.diagnostics.update({
                    "scheduler_authority": PATCH_ID,
                    "server_api_fifo_revision": 58,
                    "capacity_queue_mode": "server-worker-fifo-v147",
                    "capacity_queue_scheduler": "oldest-request-worker-capacity-v147",
                    "account_generation_account_type": str(account_generation_snapshot(client_id).get("account_type") or "unknown").lower(),
                    "account_generation_limit": worker_limit(client_id),
                    "account_generation_configured_limit": worker_baseline_total(client_id),
                    "worker_maintenance_waited": maintenance_wait_total > 0,
                    "worker_maintenance_wait_ms": round(maintenance_wait_total * 1000, 1),
                    "worker_queue_wait_limit_seconds": round(queue_wait_limit, 1),
                    "worker_queue_wait_ms": round(max(0.0, (time.perf_counter() - started - maintenance_wait_total) * 1000), 1),
                    "extension_capacity_limit_units": worker_limit(client_id),
                    "worker_verified_pool_capacity_at_admission": evidence_at_admission,
                    "worker_verified_spare_window_claim": selected_window_id,
                    "extension_capacity_configured_units": worker_baseline_total(client_id),
                    "window_baseline_total": worker_baseline_total(client_id),
                    "extension_capacity_weight": 1,
                    "extension_capacity_used_before": before,
                    "extension_capacity_used_after": before + 1,
                    "extension_capacity_wait_ms": round((time.perf_counter() - started) * 1000, 1),
                    "api_key_capacity_id": key_id,
                    "api_key_capacity_limit": None,
                    "same_api_parallel_requests": True,
                    "browser_side_api_fifo": False,
                    "reserve_window_target": 0,
                    "speculative_window_pool": False,
                })
                condition.notify_all()
        except BaseException:
            try:
                worker_queue.remove(request_id)
            except ValueError:
                pass
            async with condition:
                condition.notify_all()
            raise

        tracked = getattr(broker, "_chat2api_v19_tracked_states", None)
        if isinstance(tracked, dict):
            try:
                from .v19_patch import _http_request_marker
                marker = _http_request_marker.get()
                if marker:
                    tracked[marker] = state
            except Exception:
                pass
        return state

    async def release(request_id: str, *, expected_state: RequestState | None = None) -> None:
        # Exact-state release is used only when admission was cancelled before
        # any dispatch. Do not retire its still-unclaimed physical window.
        if expected_state is None:
            await base_release(request_id)
        elif not await base_release(request_id, expected_state=expected_state):
            return
        for client_id, held in pool_window_claims.items():
            retired_id = held.pop(str(request_id), None)
            if retired_id is not None and expected_state is None:
                retired_window_claims[client_id].add(retired_id)
        async with condition:
            condition.notify_all()

    def rate_limit_seconds(message: str) -> int:
        match = re.search(r"paused for\s+(\d+)s", message, re.IGNORECASE)
        if match:
            return max(1, min(1800, int(match.group(1))))
        return RATE_LIMIT_DEFAULT_SECONDS

    async def publish(request_id: str, event: dict[str, Any]) -> bool:
        event_type = str(event.get("type") or "")
        state = broker.requests.get(str(request_id))
        if state and event_type in {"chat.error", "chat.cancelled"}:
            message = str(event.get("error") or event.get("reason") or "")
            lowered = message.lower()
            if any(token in lowered for token in RATE_LIMIT_PATTERNS):
                # A terminal can be observed more than once. Count only the
                # first quota rejection of this request, never repeated events.
                if not state.diagnostics.get("rate_limit_circuit_recorded"):
                    client_id = str(state.client_id)
                    strikes = min(RATE_LIMIT_MAX_STRIKES, rate_limit_strikes.get(client_id, 0) + 1)
                    rate_limit_strikes[client_id] = strikes
                    pause = min(
                        RATE_LIMIT_MAX_SECONDS,
                        max(RATE_LIMIT_DEFAULT_SECONDS, rate_limit_seconds(message)) * (2 ** (strikes - 1)),
                    )
                    until = max(float(cooldown_until.get(client_id, 0.0)), time.time() + pause)
                    cooldown_until[client_id] = until
                    state.diagnostics.update({
                        "rate_limit_circuit_recorded": True,
                        "rate_limit_circuit_strikes": strikes,
                        "rate_limit_circuit_pause_seconds": pause,
                        "rate_limit_circuit_until_epoch": round(until, 3),
                    })
                    async with condition:
                        condition.notify_all()
        elif state and event_type == "chat.completed":
            # Only a real successful model completion proves this Worker is
            # usable again. Time expiry is a probe opportunity, not proof.
            client_id = str(state.client_id)
            rate_limit_strikes.pop(client_id, None)
            cooldown_until.pop(client_id, None)
        return await base_publish(request_id, event)

    async def send(client_id: str, message: dict[str, Any]) -> None:
        if isinstance(message, dict) and str(message.get("type") or "") in {
            "chat.request", "image.request", "voice.request", "voice.live.start", "voice.live.request",
        }:
            message = dict(message)
            routing = dict(message.get("routing") or {})
            key_id = str(routing.get("logical_api_key_id") or routing.get("api_key_id") or logical_key())
            routing.update({
                "logical_api_key_id": key_id,
                "api_key_id": key_id,
                "scheduler_authority": PATCH_ID,
                "server_api_fifo_revision": 58,
                "worker_index": 1,
                "worker_limit": worker_limit(client_id),
                "window_count": worker_window_count(client_id),
                "max_concurrency": worker_window_count(client_id),
                "worker_page_focus_required": False,
                "worker_focus_serialization_required": False,
                "window_baseline_total": worker_baseline_total(client_id),
                # A v132-verified physical standby is reserved exactly once at
                # admission. Carry its identity through to the actual Chrome
                # claimant; a diagnostic-only reservation is not sufficient.
                "worker_verified_spare_window_claim": pool_window_claims.get(
                    str(client_id), {}
                ).get(str(message.get("request_id") or "")),
                "request_scoped_window": str(message.get("type") or "") in {"chat.request", "image.request", "voice.request"},
                "reserve_window_target": 0,
                "strict_api_fifo": False,
                "browser_side_api_fifo": False,
            })
            message["routing"] = routing
        await base_send(client_id, message)

    def summaries() -> list[dict[str, Any]]:
        rows = base_summaries()
        for row in rows:
            client_id = str(row.get("client_id") or "")
            snapshot = capacity_snapshot(client_id)
            row["busy"] = snapshot["used_units"] >= snapshot["generation_limit_units"]
            row["capacity"] = snapshot
            row["window_count"] = snapshot["window_count"]
            row["configured_window_count"] = snapshot["configured_window_count"]
            # Compatibility aliases for older admin clients and persisted diagnostics.
            row["max_concurrency"] = snapshot["window_count"]
            row["configured_max_concurrency"] = snapshot["window_count"]
            row["concurrency_limit_source"] = snapshot["limit_source"]
            row["account_generation_limit"] = snapshot["generation_limit_units"]
            row["account_generation_configured_limit"] = snapshot["configured_limit_units"]
            row["worker_window_settings"] = {
                "window_count": snapshot["window_count"],
                "max_concurrency": snapshot["window_count"],
                "reserve_windows": 0,
                "baseline_total_window_target": snapshot["window_count"],
            }
        return rows

    @app.get("/api/admin/capacity-v57")
    async def capacity_admin_state() -> dict[str, Any]:
        return {
            "version": 59,
            "scheduler_authority": PATCH_ID,
            "defaults": {
                "window_count": int(config["default_window_count"]),
                "worker_max_concurrency": int(config["default_window_count"]),
                "reserve_windows": 0,
            },
            "workers": {
                str(client_id): {
                    "window_count": worker_window_count(client_id),
                    "max_concurrency": worker_limit(client_id),
                    "reserve_windows": 0,
                    "active": used_units(client_id),
                    "queued": queue_depth(client_id),
                    "rate_limit_cooldown": capacity_snapshot(client_id)["rate_limit_cooldown_active"],
                    "rate_limit_remaining_seconds": capacity_snapshot(client_id)["rate_limit_cooldown_remaining_seconds"],
                }
                for client_id in registry.clients
            },
            "speculative_window_pool": False,
        }

    @app.put("/api/admin/extensions/{client_id}/capacity-v57")
    async def update_worker_capacity(client_id: str, body: dict[str, Any], request: Request) -> dict[str, Any]:
        # The administrative capacity mutation must not be callable via an
        # unauthenticated public endpoint. Keep the window manager and Worker
        # scheduler on the same administrator session boundary.
        sessions = getattr(app.state, "admin_sessions", None)
        if sessions is None or not sessions.authenticate(request.cookies.get(SESSION_COOKIE)):
            raise HTTPException(status_code=401, detail="Administrator login required")
        client_id = str(client_id or "").strip()
        if client_id not in registry.clients:
            raise HTTPException(status_code=404, detail="Unknown client_id")
        requested = body.get("window_count", body.get("max_concurrency"))
        if type(requested) is not int or not MIN_LIMIT <= requested <= MAX_LIMIT:
            raise HTTPException(status_code=422, detail="window_count must be an integer between 1 and 32")
        maximum = requested
        previous = config["workers"].get(client_id)
        config["workers"][client_id] = {"window_count": maximum}
        try:
            _save_worker_limits(config_path, config)
        except OSError:
            if previous is None:
                config["workers"].pop(client_id, None)
            else:
                config["workers"][client_id] = previous
            raise
        async with condition:
            condition.notify_all()
        # One authority: N request permits and N total physical windows, including active ones.
        # No N+1 overflow or non-admissible spare window is maintained.
        window_runtime = getattr(app.state, "worker_window_limits", {})
        sync = window_runtime.get("sync_online") if isinstance(window_runtime, dict) else None
        target_sync = {"sent": False, "pending": True, "reason": "window_sync_unavailable"}
        if callable(sync):
            try:
                target_sync = await sync(client_id)
            except Exception:
                target_sync = {"sent": False, "pending": True, "reason": "window_sync_failed"}
        return {
            "ok": True,
            "client_id": client_id,
            "window_count": maximum,
            "max_concurrency": maximum,
            "reserve_windows": 0,
            "window_baseline_total": maximum,
            "window_target_sync": target_sync,
            "scheduler_authority": PATCH_ID,
        }

    registry.rate_limit_remaining_seconds = rate_limit_remaining
    broker.client_used_units = used_units
    broker.can_accept = lambda client_id, weight=1: used_units(client_id) + max(1, int(weight or 1)) <= worker_limit(client_id)
    broker.capacity_snapshot = capacity_snapshot
    broker.create = create
    broker.release = release
    broker.publish = publish
    broker.account_generation_limit_for = worker_limit
    broker.account_generation_configured_limit_for = worker_baseline_total
    broker._chat2api_capacity_scheduler_v58 = True
    registry.send = send
    registry.summaries = summaries
    registry._chat2api_capacity_scheduler_v58 = True

    # Explicitly mark older admission owners as retired. Their functions are not
    # installed after this point and no browser-side same-key queue is required.
    app.state.capacity_queue_v57_installed = False
    app.state.capacity_scheduler_v58_installed = True
    app.state.capacity_scheduler_v58_id = PATCH_ID
    app.state.capacity_scheduler_v58_runtime = {
        "worker_queues": worker_queues,
        "cooldown_until": cooldown_until,
        "rate_limit_strikes": rate_limit_strikes,
    }
    return app
