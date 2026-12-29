from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import defaultdict
from typing import Any

from fastapi import FastAPI


PATCH_ID = "worker-upgrade-drain-v2"
logger = logging.getLogger(__name__)
UPGRADE_DRAIN_TIMEOUT_SECONDS = 960.0
UPGRADE_DRAIN_POLL_SECONDS = 0.25
UPGRADE_DRAIN_SETTLE_SECONDS = 0.75
UPGRADE_DRAIN_TTL_SECONDS = 1800.0
UPGRADE_WARMUP_POLL_SECONDS = 1.0
TERMINAL_UPGRADE_STATES = frozenset({"succeeded", "failed", "unsupported"})
_PROGRESS_PATH = re.compile(r"^/api/workers/([^/]+)/upgrade-progress$")


def _host_key(worker_id: str, worker: dict[str, Any]) -> str:
    platform = str(worker.get("platform") or "linux").strip().lower() or "linux"
    identity = str(
        worker.get("device_id")
        or worker.get("extension_device_id")
        or worker.get("hostname")
        or ""
    ).strip()
    return f"{platform}:{identity}" if identity else f"worker:{worker_id}"


def _active_request_ids(broker: Any, client_id: str) -> list[str]:
    """Union the fast client index with Broker's authoritative live request map.

    The client index is a cache and may be briefly empty during reconnect or
    cleanup. An upgrade must never interpret a missing cache entry as proof
    that the shared browser host has drained.
    """
    active_ids: set[str] = set()
    active_by_client = getattr(broker, "client_active_requests", None)
    if isinstance(active_by_client, dict):
        active = active_by_client.get(str(client_id))
        if isinstance(active, dict):
            active_ids.update(str(request_id) for request_id in active if str(request_id))
        elif isinstance(active, (set, list, tuple)):
            active_ids.update(str(request_id) for request_id in active if str(request_id))

    client_requests = getattr(broker, "client_requests", None)
    request_id = client_requests.get(str(client_id)) if isinstance(client_requests, dict) else None
    requests = getattr(broker, "requests", {})
    if request_id and isinstance(requests, dict) and request_id in requests:
        state = requests[request_id]
        if getattr(state, "completed_mono", None) is None:
            active_ids.add(str(request_id))

    if isinstance(requests, dict):
        active_ids.update(
            str(request_id)
            for request_id, state in requests.items()
            if str(getattr(state, "client_id", "") or "") == str(client_id)
            and getattr(state, "completed_mono", None) is None
        )
    return sorted(active_ids)


def install_worker_upgrade_drain_patch(app: FastAPI) -> FastAPI:
    """Drain every in-flight request on a Linux host before restarting its shared Worker runtime."""
    if getattr(app.state, "worker_upgrade_drain_patch_installed", False):
        return app

    store = app.state.linux_workers
    registry = app.state.registry
    broker = app.state.broker
    base_send = app.state.send_linux_worker_command
    base_routing_ready = registry.chatgpt_routing_ready
    base_online_client_ids = registry.online_client_ids
    host_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
    warmup_tasks: dict[str, asyncio.Task] = {}

    async def persist_registry() -> bool:
        save = getattr(registry, "save", None)
        if not callable(save):
            return True
        try:
            await save()
            return True
        except Exception:
            return False

    def host_workers(worker_id: str) -> list[tuple[str, dict[str, Any]]]:
        with store._lock:
            rows = [
                (str(candidate_id), dict(candidate))
                for candidate_id, candidate in store.data.get("workers", {}).items()
                if isinstance(candidate, dict) and not candidate.get("revoked_at")
            ]
        target = next((row for row in rows if row[0] == str(worker_id)), None)
        if target is None:
            return []
        key = _host_key(target[0], target[1])
        if key == f"worker:{worker_id}":
            return [target]
        return [row for row in rows if _host_key(row[0], row[1]) == key]

    def host_client_ids(worker_id: str) -> list[str]:
        result: set[str] = set()
        for _, worker in host_workers(worker_id):
            direct = str(worker.get("extension_client_id") or "").strip()
            if direct:
                result.add(direct)
            metadata = worker.get("metadata") if isinstance(worker.get("metadata"), dict) else {}
            bridge = metadata.get("bridge") if isinstance(metadata.get("bridge"), dict) else {}
            bridged = str(bridge.get("extension_id") or bridge.get("client_id") or "").strip()
            if bridged:
                result.add(bridged)
        return sorted(result)

    def maintenance_active(client_id: str) -> bool:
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
            metadata.pop("worker_maintenance", None)
            client.metadata = metadata
            return False
        return True

    def set_maintenance(client_id: str, marker: dict[str, Any]) -> None:
        client = registry.clients.get(str(client_id))
        if client is None:
            return
        metadata = getattr(client, "metadata", None)
        next_metadata = dict(metadata) if isinstance(metadata, dict) else {}
        next_metadata["worker_maintenance"] = dict(marker)
        client.metadata = next_metadata

    def clear_client_maintenance(client_id: str) -> None:
        client = registry.clients.get(str(client_id))
        if client is None:
            return
        metadata = getattr(client, "metadata", None)
        next_metadata = dict(metadata) if isinstance(metadata, dict) else {}
        if "worker_maintenance" in next_metadata:
            next_metadata.pop("worker_maintenance", None)
            client.metadata = next_metadata

    async def clear_worker_upgrade_drain(worker_id: str) -> None:
        worker_id = str(worker_id)
        task = warmup_tasks.get(worker_id)
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
        warmup_tasks.pop(worker_id, None)
        changed = False
        for client_id in host_client_ids(worker_id):
            client = registry.clients.get(str(client_id))
            if client is None:
                continue
            metadata = getattr(client, "metadata", None)
            next_metadata = dict(metadata) if isinstance(metadata, dict) else {}
            if "worker_maintenance" in next_metadata:
                next_metadata.pop("worker_maintenance", None)
                client.metadata = next_metadata
                changed = True
        if changed:
            await persist_registry()

    def worker_pool_has_ready_window(client_id: str) -> bool:
        client_id = str(client_id)
        if client_id not in base_online_client_ids():
            return False
        client = registry.clients.get(client_id)
        if client is None:
            return False
        metadata = getattr(client, "metadata", None)
        metadata = dict(metadata) if isinstance(metadata, dict) else {}
        if metadata.get("worker_pool_login_ready") is False:
            return False
        try:
            revision = int(metadata.get("worker_pool_admission_revision") or 0)
        except (TypeError, ValueError):
            revision = 0
        # Older Workers do not publish verified pool-capacity evidence. Match
        # the scheduler's compatibility behavior for those clients.
        if revision < 224:
            return True
        if metadata.get("worker_pool_login_ready") is not True:
            return False
        ready_ids = metadata.get("worker_pool_ready_window_ids")
        if not isinstance(ready_ids, (list, tuple, set)) or not ready_ids:
            return False
        received_at_map = getattr(registry, "worker_pool_capacity_received_at", {})
        received_at = received_at_map.get(client_id) if isinstance(received_at_map, dict) else None
        try:
            received_mono = float(received_at)
            age = time.monotonic() - received_mono
        except (TypeError, ValueError):
            return False
        marker = metadata.get("worker_maintenance")
        if isinstance(marker, dict) and str(marker.get("phase") or "").strip().lower() == "warmup":
            try:
                terminal_mono = float(marker.get("upgrade_terminal_at_monotonic") or 0)
            except (TypeError, ValueError):
                terminal_mono = 0
            if terminal_mono and received_mono < terminal_mono:
                return False
        freshness = max(
            5.0,
            float(getattr(app.state, "worker_pool_capacity_fresh_seconds", 45.0)),
        )
        return 0 <= age <= freshness

    async def wait_for_worker_pool_ready(worker_id: str, *, timeout_seconds: float | None = None) -> bool:
        worker_id = str(worker_id)
        client_ids = host_client_ids(worker_id)
        timeout = (
            float(timeout_seconds)
            if timeout_seconds is not None
            else float(getattr(app.state, "worker_upgrade_warmup_timeout_seconds", UPGRADE_DRAIN_TTL_SECONDS))
        )
        poll = max(
            0.05,
            float(getattr(app.state, "worker_upgrade_warmup_poll_seconds", UPGRADE_WARMUP_POLL_SECONDS)),
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.1, timeout)
        while client_ids and loop.time() < deadline:
            if all(worker_pool_has_ready_window(client_id) for client_id in client_ids):
                await clear_worker_upgrade_drain(worker_id)
                logger.info("Worker upgrade warmup ready worker_id=%s client_ids=%s", worker_id, client_ids)
                return True
            await asyncio.sleep(poll)
        logger.warning(
            "Worker upgrade warmup timed out worker_id=%s client_ids=%s timeout_seconds=%.1f",
            worker_id, client_ids, timeout,
        )
        # Leave the marker in place. Its bounded TTL releases the FIFO hold if
        # the Worker never reports a ready browser window.
        return False

    async def begin_worker_upgrade_warmup(worker_id: str) -> asyncio.Task | None:
        worker_id = str(worker_id)
        client_ids = host_client_ids(worker_id)
        changed = False
        terminal_at = int(time.time())
        for client_id in client_ids:
            client = registry.clients.get(str(client_id))
            if client is None:
                continue
            metadata = getattr(client, "metadata", None)
            next_metadata = dict(metadata) if isinstance(metadata, dict) else {}
            marker = next_metadata.get("worker_maintenance")
            if not isinstance(marker, dict) or marker.get("active") is not True:
                continue
            next_marker = dict(marker)
            if str(next_marker.get("phase") or "").strip().lower() != "warmup":
                next_marker.update({
                    "active": True,
                    "phase": "warmup",
                    "upgrade_terminal_at_epoch": terminal_at,
                    "upgrade_terminal_at_monotonic": time.monotonic(),
                    "expires_at_epoch": int(time.time() + UPGRADE_DRAIN_TTL_SECONDS),
                })
            next_metadata["worker_maintenance"] = next_marker
            client.metadata = next_metadata
            changed = True
        if changed:
            await persist_registry()
        if not changed:
            return None
        existing = warmup_tasks.get(worker_id)
        if existing is not None and not existing.done():
            return existing
        task = asyncio.create_task(wait_for_worker_pool_ready(worker_id))
        warmup_tasks[worker_id] = task
        return task

    # Keep the Worker selectable during planned maintenance. The final Broker
    # FIFO sees the maintenance marker and holds new requests before dispatch;
    # filtering the Worker here would turn those requests into immediate 503s.
    registry.chatgpt_routing_ready = base_routing_ready
    registry.online_client_ids = base_online_client_ids

    async def begin_worker_upgrade_drain(
        worker_id: str,
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        records = host_workers(str(worker_id))
        if not records:
            return {"ok": False, "error": "worker_not_found"}
        client_ids = host_client_ids(str(worker_id))
        if not client_ids:
            return {"ok": False, "error": "worker_extension_not_bound"}

        timeout = (
            float(timeout_seconds)
            if timeout_seconds is not None
            else float(getattr(app.state, "worker_upgrade_drain_timeout_seconds", UPGRADE_DRAIN_TIMEOUT_SECONDS))
        )
        settle = max(
            0.0,
            float(getattr(app.state, "worker_upgrade_drain_settle_seconds", UPGRADE_DRAIN_SETTLE_SECONDS)),
        )
        key = _host_key(records[0][0], records[0][1])

        async with host_locks[key]:
            if any(maintenance_active(client_id) for client_id in client_ids):
                return {"ok": False, "error": "worker_upgrade_already_draining"}

            marker = {
                "active": True,
                "reason": "worker-upgrade",
                "phase": "draining",
                "owner_worker_id": str(worker_id),
                "started_at_epoch": int(time.time()),
                "expires_at_epoch": int(time.time() + UPGRADE_DRAIN_TTL_SECONDS),
                "patch": PATCH_ID,
            }
            for client_id in client_ids:
                set_maintenance(client_id, marker)
            if not await persist_registry():
                for client_id in client_ids:
                    clear_client_maintenance(client_id)
                return {"ok": False, "error": "worker_maintenance_persist_failed"}

            loop = asyncio.get_running_loop()
            deadline = loop.time() + max(0.1, timeout)
            idle_since: float | None = None
            try:
                while True:
                    active = [
                        (client_id, request_id)
                        for client_id in client_ids
                        for request_id in _active_request_ids(broker, client_id)
                    ]
                    now = loop.time()
                    if not active:
                        if idle_since is None:
                            idle_since = now
                        elif now - idle_since >= settle:
                            return {
                                "ok": True,
                                "worker_ids": [item[0] for item in records],
                                "client_ids": client_ids,
                                "drained_request_count": 0,
                            }
                    else:
                        idle_since = None

                    remaining = deadline - now
                    if remaining <= 0:
                        await clear_worker_upgrade_drain(str(worker_id))
                        return {
                            "ok": False,
                            "error": "worker_active_requests_drain_timeout",
                            "active_request_count": len(active),
                            "active_request_ids": [request_id for _, request_id in active[:20]],
                        }
                    await asyncio.sleep(min(UPGRADE_DRAIN_POLL_SECONDS, remaining))
            except asyncio.CancelledError:
                await clear_worker_upgrade_drain(str(worker_id))
                raise

    app.state.begin_worker_upgrade_drain = begin_worker_upgrade_drain
    app.state.clear_worker_upgrade_drain = clear_worker_upgrade_drain

    async def send_with_worker_upgrade_drain(
        worker_id: str,
        command: str,
        arguments: dict[str, Any],
        *,
        wait: bool,
        timeout: float = 75.0,
    ):
        if str(command) != "upgrade_worker":
            return await base_send(worker_id, command, arguments, wait=wait, timeout=timeout)

        with store._lock:
            worker = store.data.get("workers", {}).get(str(worker_id))
            worker = dict(worker) if isinstance(worker, dict) else None
        if not worker or str(worker.get("platform") or "linux").strip().lower() != "linux":
            return await base_send(worker_id, command, arguments, wait=wait, timeout=timeout)

        client_ids = host_client_ids(str(worker_id))
        if any(maintenance_active(client_id) for client_id in client_ids):
            return {
                "accepted": True,
                "worker_upgrade_drain_deduplicated": True,
                "result": {
                    "ok": True,
                    "scheduled": True,
                    "already_scheduled": True,
                    "unit": "existing",
                },
            }

        drain = await begin_worker_upgrade_drain(str(worker_id))
        if str(drain.get("error") or "") == "worker_upgrade_already_draining":
            return {
                "accepted": True,
                "worker_upgrade_drain_deduplicated": True,
                "result": {
                    "ok": True,
                    "scheduled": True,
                    "already_scheduled": True,
                    "unit": "existing",
                },
            }
        if not drain.get("ok"):
            error = str(drain.get("error") or "worker_upgrade_drain_failed")
            detail = (
                f"仍有 {int(drain.get('active_request_count') or 0)} 个 API 请求未完成"
                if error == "worker_active_requests_drain_timeout"
                else error
            )
            return {
                "accepted": False,
                "result": {
                    "ok": False,
                    "error": error,
                    "detail": detail,
                    "retryable": error in {"worker_active_requests_drain_timeout", "worker_upgrade_already_draining"},
                    "active_request_count": int(drain.get("active_request_count") or 0),
                    "active_request_ids": list(drain.get("active_request_ids") or [])[:20],
                },
            }

        try:
            result = await base_send(worker_id, command, arguments, wait=wait, timeout=timeout)
        except BaseException:
            await clear_worker_upgrade_drain(str(worker_id))
            raise

        payload = result.get("result") if isinstance(result, dict) else None
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            await clear_worker_upgrade_drain(str(worker_id))
        return result

    app.state.send_linux_worker_command = send_with_worker_upgrade_drain

    @app.middleware("http")
    async def clear_worker_upgrade_drain_after_terminal_progress(request, call_next):
        match = _PROGRESS_PATH.fullmatch(request.url.path) if request.method == "POST" else None
        response = await call_next(request)
        if match and response.status_code < 400:
            worker_id = match.group(1)
            with store._lock:
                worker = store.data.get("workers", {}).get(worker_id)
                metadata = worker.get("metadata") if isinstance(worker, dict) else {}
                upgrade = metadata.get("worker_upgrade") if isinstance(metadata, dict) else {}
                state = str(upgrade.get("state") or "") if isinstance(upgrade, dict) else ""
            if state in TERMINAL_UPGRADE_STATES:
                await begin_worker_upgrade_warmup(worker_id)
        return response

    app.state.begin_worker_upgrade_warmup = begin_worker_upgrade_warmup
    app.state.wait_for_worker_pool_ready = wait_for_worker_pool_ready
    app.state.worker_pool_has_ready_window = worker_pool_has_ready_window
    app.state.worker_upgrade_drain_patch_installed = True
    return app
