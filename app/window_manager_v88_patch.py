from __future__ import annotations

import asyncio
import secrets
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from .admin_auth import SESSION_COOKIE
from .login_readiness import login_readiness


PATCH_REVISION = 89
LIVE_TRUTH_REVISION = 90
LIVE_TRUTH_MIN_BUNDLE = (0, 8, 27)
LIVE_TRUTH_TIMEOUT_SECONDS = 1.2
ADMIN_ASSET = "/assets/chat2api-window-manager-v88.js"


async def _response_bytes(response: Response) -> bytes:
    body = getattr(response, "body", None)
    if body is not None:
        return bytes(body)
    chunks: list[bytes] = []
    iterator = getattr(response, "body_iterator", None)
    if iterator is not None:
        async for chunk in iterator:
            chunks.append(chunk.encode() if isinstance(chunk, str) else bytes(chunk))
    return b"".join(chunks)


def _version_tuple(value: Any) -> tuple[int, int, int]:
    parts: list[int] = []
    for raw in str(value or "").strip().lstrip("v").split(".")[:3]:
        digits = "".join(ch for ch in raw if ch.isdigit())
        parts.append(int(digits or 0))
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])  # type: ignore[return-value]


def _worker_bundle_version(summary: dict[str, Any]) -> str:
    metadata = summary.get("metadata") if isinstance(summary.get("metadata"), dict) else {}
    return str(metadata.get("extension_version") or summary.get("version") or "")


def _snapshot(summary: dict[str, Any]) -> dict[str, Any]:
    metadata = summary.get("metadata") if isinstance(summary.get("metadata"), dict) else {}
    value = metadata.get("window_manager_v88")
    return value if isinstance(value, dict) else {}


def _inventory_verified_at(summary: dict[str, Any]) -> int:
    snapshot = _snapshot(summary)
    if "inventory_verified_at_ms" in snapshot:
        value = snapshot["inventory_verified_at_ms"]
        return value if type(value) is int and value > 0 else 0
    # Workers built before the inventory watermark still use report freshness.
    try:
        return int(snapshot.get("updated_at_ms") or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def install_window_manager_v88_patch(app: FastAPI) -> FastAPI:
    """Expose live Worker browser-window truth to administrators.

    Physical truth is refreshed before display. v0.22.102 additionally treats
    an unassigned ready window as standby capacity, while a route-owned window
    remains leased to its API key for five minutes after successful completion.
    """
    if getattr(app.state, "window_manager_v88_installed", False):
        return app
    app.state.window_manager_v88_installed = True

    registry = app.state.registry
    broker = getattr(app.state, "broker", None)
    sessions = app.state.admin_sessions
    api_keys = getattr(app.state, "api_keys", None)
    refresh_lock = asyncio.Lock()
    refresh_task: asyncio.Task[tuple[set[str], set[str]]] | None = None

    def require_admin(request: Request) -> None:
        if not sessions.authenticate(request.cookies.get(SESSION_COOKIE)):
            raise HTTPException(status_code=401, detail="Administrator login required")

    def api_key_name(key_id: Any) -> str | None:
        key = str(key_id or "").strip()
        if not key:
            return None
        if key == "master":
            return "CHAT2API_API_KEY"
        row = None
        if api_keys is not None and hasattr(api_keys, "get_public"):
            try:
                row = api_keys.get_public(key)
            except Exception:
                row = None
        name = str(row.get("name") or "").strip() if isinstance(row, dict) else ""
        return name or key

    async def refresh_live_truth() -> tuple[set[str], set[str]]:
        summaries = registry.summaries()
        before: dict[str, int] = {}
        attempted: set[str] = set()

        for summary in summaries:
            client_id = str(summary.get("client_id") or "")
            if not client_id or not bool(summary.get("online")):
                continue
            if _version_tuple(_worker_bundle_version(summary)) < LIVE_TRUTH_MIN_BUNDLE:
                continue
            before[client_id] = _inventory_verified_at(summary)
            control_id = "window_refresh_" + secrets.token_urlsafe(8).replace("-", "").replace("_", "")
            try:
                await registry.send(client_id, {
                    "type": "window.manager.refresh",
                    "control_id": control_id,
                    "reason": "admin-window-manager-live-truth-v89",
                    "revision": LIVE_TRUTH_REVISION,
                })
                attempted.add(client_id)
            except RuntimeError:
                continue

        if not attempted:
            return set(), attempted

        verified: set[str] = set()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + LIVE_TRUTH_TIMEOUT_SECONDS
        while loop.time() < deadline:
            current = {str(row.get("client_id") or ""): row for row in registry.summaries()}
            for client_id in attempted - verified:
                row = current.get(client_id)
                if not row or not bool(row.get("online")):
                    continue
                if _inventory_verified_at(row) > before.get(client_id, 0):
                    verified.add(client_id)
            if verified == attempted:
                break
            await asyncio.sleep(0.04)
        return verified, attempted

    async def shared_live_truth() -> tuple[set[str], set[str]]:
        """Join overlapping admin probes instead of sending duplicate Chrome commands.

        Each independent completed refresh still needs a newer snapshot. An
        in-flight refresh can be shared only while that same proof is pending.
        """
        nonlocal refresh_task
        async with refresh_lock:
            if refresh_task is None or refresh_task.done():
                refresh_task = asyncio.create_task(refresh_live_truth())
            current = refresh_task
        try:
            return await asyncio.shield(current)
        finally:
            if current.done():
                async with refresh_lock:
                    if refresh_task is current:
                        refresh_task = None

    def window_rows(verified: set[str], attempted: set[str]) -> dict[str, Any]:
        active: list[dict[str, Any]] = []
        closed: list[dict[str, Any]] = []
        workers: list[dict[str, Any]] = []
        for summary in registry.summaries():
            row = dict(summary)
            metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            snapshot = _snapshot(row)
            client_id = str(row.get("client_id") or "")
            device_name = str(row.get("device_name") or metadata.get("device_name") or row.get("name") or "").strip() or None
            device_code_id = str(row.get("device_code_id") or row.get("pairing_id") or metadata.get("pairing_id") or "").strip() or None
            bundle_version = _worker_bundle_version(row)
            online = bool(row.get("online"))
            login = login_readiness(metadata)
            login_ready = bool(login.get("ready"))
            refresh_capable = _version_tuple(bundle_version) >= LIVE_TRUTH_MIN_BUNDLE
            live_verified = client_id in verified
            cached_active = [item for item in (snapshot.get("active") or []) if isinstance(item, dict)]
            standby_count = sum(
                1 for item in cached_active
                if str(item.get("status") or "") == "ready"
                and not str(item.get("route_key") or "").strip()
                and "standby" in str(item.get("source") or "")
            )
            leased_count = sum(1 for item in cached_active if str(item.get("status") or "") == "leased")
            in_use_count = sum(1 for item in cached_active if str(item.get("status") or "") == "in_use")
            # Read-only snapshot from the SINGLE v58 Broker admission owner.
            # Physical Chrome-ready windows and scheduling permits are distinct.
            scheduler = broker.capacity_snapshot(client_id) if callable(
                getattr(broker, "capacity_snapshot", None)
            ) else {}
            scheduler_limit = int(scheduler.get("limit_units") or 0)
            scheduler_generation_limit = int(
                scheduler.get("generation_limit_units")
                if scheduler.get("generation_limit_units") is not None else scheduler_limit
            )
            scheduler_used = int(scheduler.get("used_units") or 0)
            scheduler_available = max(0, int(scheduler.get("available_units") or 0))
            scheduler_generation_available = max(
                0,
                int(
                    scheduler.get("generation_available_units")
                    if scheduler.get("generation_available_units") is not None else scheduler_available
                ),
            )
            scheduler_queued = int(scheduler.get("queued_requests") or 0)

            if live_verified and not login_ready:
                truth_status = "login-required" if login.get("state") == "login_required" else "login-not-ready"
            elif live_verified:
                truth_status = "verified"
            elif not online:
                truth_status = "offline"
            elif not refresh_capable:
                truth_status = "upgrade-required"
            elif client_id in attempted:
                truth_status = "refresh-timeout"
            else:
                truth_status = "unverified"

            workers.append({
                "client_id": client_id,
                "device_name": device_name,
                "device_code_id": device_code_id,
                "online": online,
                "bundle_version": bundle_version,
                "window_manager_revision": metadata.get("window_manager_revision"),
                "window_selection_policy": metadata.get("window_selection_policy"),
                "snapshot_updated_at_ms": snapshot.get("updated_at_ms"),
                "cached_active_count": len(cached_active),
                # Current window count includes ready, in-use, and route-leased physical windows.
                "current_window_count": len(cached_active) if live_verified and login_ready else None,
                "window_count": int(scheduler.get("window_count") or scheduler.get("baseline_total_window_target") or scheduler_limit),
                "standby_window_count": standby_count if live_verified and login_ready else None,
                "leased_route_window_count": leased_count if live_verified and login_ready else None,
                "in_use_window_count": in_use_count if live_verified and login_ready else None,
                "live_verified": live_verified,
                "chatgpt_login_state": login.get("state"),
                "chatgpt_login_composer_ready": bool(login.get("composer_ready")),
                "chatgpt_routing_ready": login_ready,
                "reception_ready": bool(online and live_verified and login_ready),
                "scheduler_limit_units": scheduler_limit,
                "scheduler_generation_limit_units": scheduler_generation_limit,
                "scheduler_baseline_total": int(scheduler.get("window_count") or scheduler.get("baseline_total_window_target") or scheduler_limit),
                "scheduler_used_units": scheduler_used,
                "scheduler_available_units": scheduler_available,
                "scheduler_generation_available_units": scheduler_generation_available,
                "scheduler_queued_requests": scheduler_queued,
                "scheduler_limit_source": scheduler.get("limit_source"),
                "scheduler_generation_limit_source": scheduler.get("generation_limit_source"),
                "scheduler_explicit_limit": bool(scheduler.get("worker_explicit_limit")),
                "scheduler_cooldown_seconds": scheduler.get("rate_limit_cooldown_remaining_seconds", 0),
                "truth_status": truth_status,
                "truth_revision": LIVE_TRUTH_REVISION,
            })

            if live_verified and login_ready:
                # Window pool v132 is the sole authority for physical ready
                # windows. A ready slot may not simultaneously be labelled
                # unavailable by a separate server concurrency projection.
                for raw in cached_active:
                    item = dict(raw)
                    item.update({
                        "client_id": client_id,
                        "device_name": device_name,
                        "device_code_id": device_code_id,
                        "worker_online": online,
                        "live_verified": True,
                        "api_key_name": api_key_name(item.get("route_key")),
                    })
                    active.append(item)

            for raw in snapshot.get("closed") or []:
                if not isinstance(raw, dict):
                    continue
                item = dict(raw)
                item.update({
                    "client_id": client_id,
                    "device_name": device_name,
                    "device_code_id": device_code_id,
                    "worker_online": online,
                    "api_key_name": api_key_name(item.get("route_key")),
                })
                closed.append(item)

        active.sort(key=lambda item: (int(item.get("window_no") or 10**9), int(item.get("opened_at_ms") or 10**18)))
        closed.sort(key=lambda item: int(item.get("closed_at_ms") or 0), reverse=True)
        unverified = [row for row in workers if row.get("online") and not row.get("live_verified")]
        login_blocked = [row for row in workers if row.get("online") and row.get("chatgpt_routing_ready") is not True]
        reception_ready = [row for row in workers if row.get("reception_ready") is True]
        return {
            "revision": PATCH_REVISION,
            "truth_revision": LIVE_TRUTH_REVISION,
            "standby_semantics_revision": 152,
            "policy": "current-window-count-includes-active-v153",
            "active": active,
            "closed": closed,
            "workers": workers,
            "truth": {
                "scheduler_used_units": sum(int(w.get("scheduler_used_units") or 0) for w in workers if w.get("online") and (
                    int(w.get("scheduler_used_units") or 0) > 0
                    or int(w.get("scheduler_queued_requests") or 0) > 0
                )),
                "scheduler_limit_units": sum(int(w.get("scheduler_limit_units") or 0) for w in workers if w.get("online") and (
                    int(w.get("scheduler_used_units") or 0) > 0
                    or int(w.get("scheduler_queued_requests") or 0) > 0
                )),
                "scheduler_generation_limit_units": sum(int(w.get("scheduler_generation_limit_units") or 0) for w in workers if w.get("online") and (
                    int(w.get("scheduler_used_units") or 0) > 0
                    or int(w.get("scheduler_queued_requests") or 0) > 0
                )),
                "scheduler_queued_requests": sum(int(w.get("scheduler_queued_requests") or 0) for w in workers if w.get("online") and (
                    int(w.get("scheduler_used_units") or 0) > 0
                    or int(w.get("scheduler_queued_requests") or 0) > 0
                )),
                "scheduler_available_units": sum(int(w.get("scheduler_available_units") or 0) for w in workers if w.get("online") and (
                    int(w.get("scheduler_used_units") or 0) > 0
                    or int(w.get("scheduler_queued_requests") or 0) > 0
                )),
                "scheduler_generation_available_units": sum(int(w.get("scheduler_generation_available_units") or 0) for w in workers if w.get("online") and (
                    int(w.get("scheduler_used_units") or 0) > 0
                    or int(w.get("scheduler_queued_requests") or 0) > 0
                )),
                "verified_workers": sum(1 for row in workers if row.get("live_verified")),
                "current_windows": sum(int(row.get("current_window_count") or 0) for row in workers),
                "online_workers": sum(1 for row in workers if row.get("online")),
                "unverified_workers": len(unverified),
                "reception_ready_workers": len(reception_ready),
                "login_blocked_workers": len(login_blocked),
                "login_blocked_active_rows_suppressed": sum(int(row.get("cached_active_count") or 0) for row in login_blocked),
                "cached_active_rows_suppressed": sum(int(row.get("cached_active_count") or 0) for row in unverified),
                "standby_windows": sum(int(row.get("standby_window_count") or 0) for row in workers),
                "leased_route_windows": sum(int(row.get("leased_route_window_count") or 0) for row in workers),
                "in_use_windows": sum(int(row.get("in_use_window_count") or 0) for row in workers),
            },
        }

    @app.get("/api/admin/window-manager")
    async def admin_window_manager(request: Request) -> dict[str, Any]:
        require_admin(request)
        verified, attempted = await shared_live_truth()
        return window_rows(verified, attempted)

    @app.post("/api/admin/window-manager/{client_id}/{window_id}/capture")
    async def admin_capture_window(client_id: str, window_id: int, request: Request) -> dict[str, Any]:
        require_admin(request)
        if client_id not in registry.clients:
            raise HTTPException(status_code=404, detail="Unknown Worker")
        if client_id not in registry.sockets:
            raise HTTPException(status_code=409, detail="Worker is offline")
        control_id = "window_" + secrets.token_urlsafe(9).replace("-", "").replace("_", "")
        try:
            await registry.send(client_id, {
                "type": "window.manager.capture",
                "control_id": control_id,
                "window_id": int(window_id),
            })
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {
            "accepted": True,
            "control_id": control_id,
            "client_id": client_id,
            "window_id": int(window_id),
            "revision": PATCH_REVISION,
        }

    @app.get(ADMIN_ASSET, include_in_schema=False)
    async def window_manager_asset() -> Response:
        path = Path(__file__).with_name("admin_window_manager_v88.js")
        return Response(
            path.read_text(encoding="utf-8"),
            media_type="application/javascript",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    @app.middleware("http")
    async def inject_window_manager(request: Request, call_next):
        response = await call_next(request)
        if request.url.path != "/admin" or "text/html" not in response.headers.get("content-type", ""):
            return response
        raw = await _response_bytes(response)
        text = raw.decode("utf-8", errors="replace")
        marker = f'<script src="{ADMIN_ASSET}"></script>'
        if marker not in text:
            text = text.replace("</body>", marker + "</body>")
        headers = {
            key: value
            for key, value in response.headers.items()
            if key.lower() not in {"content-length", "content-type"}
        }
        headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        return Response(text, status_code=response.status_code, media_type="text/html", headers=headers)

    return app