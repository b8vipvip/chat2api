from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from .admin_auth import SESSION_COOKIE
from .linux_worker_patch import LOGIN_TICKET_HEADER


PATCH_VERSION = "0.22.25"
LOGIN_READY_STATES = frozenset({"ready", "logged_in", "authenticated"})


def _bridge_login_observation(worker: dict[str, Any]) -> dict[str, Any]:
    metadata = worker.get("metadata") if isinstance(worker.get("metadata"), dict) else {}
    bridge = metadata.get("bridge") if isinstance(metadata.get("bridge"), dict) else {}
    try:
        checked_at_ms = max(0, int(bridge.get("login_checked_at_ms") or 0))
    except (TypeError, ValueError):
        checked_at_ms = 0
    return {
        "state": str(bridge.get("login_state") or worker.get("chatgpt_status") or "").strip().lower(),
        "composer_ready": bridge.get("composer_ready") is True,
        "checked_at_ms": checked_at_ms,
    }


def _take_endpoint(app: FastAPI, path: str, method: str) -> Callable[..., Awaitable[dict[str, Any]]]:
    wanted = str(method or "").upper()
    for route in list(app.router.routes):
        methods = set(getattr(route, "methods", set()) or set())
        if getattr(route, "path", None) == path and wanted in methods:
            app.router.routes.remove(route)
            endpoint = getattr(route, "endpoint", None)
            if callable(endpoint):
                return endpoint
            break
    raise RuntimeError(f"Linux Worker route not found: {wanted} {path}")


def install_linux_worker_login_freshness_patch(app: FastAPI) -> FastAPI:
    """Keep remote login open until this session observes a real login transition.

    The base Worker route historically closed a remote session whenever the
    persisted Worker row said ChatGPT was ready. That status can be stale, and
    it also makes it impossible to inspect an already-authenticated browser.
    This narrow patch keeps the existing proxy/open-session control plane but
    replaces completion detection with fresh Bridge telemetry scoped to the
    current remote-login ticket.
    """
    if getattr(app.state, "linux_worker_login_freshness_installed", False):
        return app
    if not getattr(app.state, "linux_worker_control_plane_installed", False):
        raise RuntimeError("Linux Worker control plane must be installed first")

    login_sessions = app.state.worker_login_sessions
    store = app.state.linux_workers
    send_worker_command = app.state.send_linux_worker_command
    open_path = "/api/admin/linux-workers/{worker_id}/login-session"
    frame_path = "/api/admin/linux-workers/{worker_id}/login-session/frame"
    original_open = _take_endpoint(app, open_path, "POST")
    _take_endpoint(app, frame_path, "GET")

    def admin(request: Request) -> None:
        sessions = getattr(app.state, "admin_sessions", None)
        if not sessions or not sessions.authenticate(request.cookies.get(SESSION_COOKIE)):
            raise HTTPException(401, "Administrator session required")

    def worker_exists(worker_id: str) -> dict[str, Any]:
        worker = store.data["workers"].get(worker_id)
        if not worker:
            raise HTTPException(404, "Worker not found")
        if worker.get("revoked_at"):
            raise HTTPException(409, "Worker is revoked")
        return worker

    def require_login_session(worker_id: str, request: Request):
        ticket = str(request.headers.get(LOGIN_TICKET_HEADER) or "")
        if not ticket:
            raise HTTPException(403, "Remote login session ticket required")
        try:
            session = login_sessions.require(worker_id, ticket)
        except KeyError as exc:
            raise HTTPException(403, "Remote login session expired or invalid") from exc
        return ticket, session

    @app.post(open_path)
    async def open_worker_login_session_fresh(worker_id: str, request: Request) -> dict[str, Any]:
        # Capture the Bridge timestamp before the Worker navigates the browser to
        # the login URL. Telemetry produced by that navigation is therefore fresh
        # for this remote-control session instead of inheriting a persisted ready.
        worker = worker_exists(worker_id)
        baseline = _bridge_login_observation(worker)["checked_at_ms"]
        payload = await original_open(worker_id, request)
        ticket = str(payload.get("ticket") or "")
        if ticket:
            try:
                session = login_sessions.require(worker_id, ticket, touch=False)
                session.baseline_login_checked_at_ms = baseline
                session.last_login_checked_at_ms = baseline
                session.saw_login_required = False
            except KeyError:
                pass
        return payload

    if not hasattr(app.state, "linux_worker_remote_screenshots"):
        app.state.linux_worker_remote_screenshots = {}
    if not hasattr(app.state, "linux_worker_remote_screenshots_lock"):
        app.state.linux_worker_remote_screenshots_lock = threading.RLock()
    screenshot_rows = app.state.linux_worker_remote_screenshots
    screenshot_lock = app.state.linux_worker_remote_screenshots_lock

    def prune_screenshots() -> None:
        now = time.monotonic()
        with screenshot_lock:
            for key, row in list(screenshot_rows.items()):
                if float(row.get("expires_at") or 0) <= now:
                    screenshot_rows.pop(key, None)
            while len(screenshot_rows) > 64:
                oldest = min(screenshot_rows, key=lambda key: float(screenshot_rows[key].get("created_at") or 0))
                screenshot_rows.pop(oldest, None)

    @app.get(frame_path)
    async def worker_login_frame_fresh(worker_id: str, request: Request) -> dict[str, Any]:
        admin(request)
        ticket, session = require_login_session(worker_id, request)
        worker = worker_exists(worker_id)
        observation = _bridge_login_observation(worker)
        if session.mode != "remote" and session.observe_login(
            checked_at_ms=observation["checked_at_ms"],
            state=observation["state"],
            composer_ready=observation["composer_ready"],
        ):
            login_sessions.revoke(worker_id, ticket)
            await send_worker_command(worker_id, "close_login_session", {}, wait=False)
            return {
                "ok": True,
                "complete": True,
                "chatgpt_status": observation["state"],
                "login_checked_at_ms": observation["checked_at_ms"],
            }

        command = await send_worker_command(worker_id, "login_session_frame", {}, wait=True, timeout=15)
        result = command["result"]
        if not result.get("ok"):
            raise HTTPException(422, f"Remote frame failed: {str(result.get('error') or 'frame_failed')[:120]}")
        frame = str(result.get("frame") or "")
        if not frame or len(frame) > 2_100_000:
            raise HTTPException(502, "Worker returned an invalid remote frame")
        return {
            "ok": True,
            "complete": False,
            "mime": str(result.get("mime") or "image/jpeg")[:32],
            "frame": frame,
            "source_width": int(result.get("source_width") or 1920),
            "source_height": int(result.get("source_height") or 1080),
            "frame_width": int(result.get("frame_width") or 1280),
            "frame_height": int(result.get("frame_height") or 720),
            "login_state": observation["state"],
            "login_checked_at_ms": observation["checked_at_ms"],
        }

    @app.post(open_path + "/screenshot")
    async def capture_worker_remote_screenshot(worker_id: str, request: Request) -> dict[str, Any]:
        admin(request)
        ticket, session = require_login_session(worker_id, request)
        if session.mode != "remote":
            raise HTTPException(409, "Screenshot capture requires an active remote desktop session")
        worker_exists(worker_id)
        command = await send_worker_command(worker_id, "login_session_frame", {}, wait=True, timeout=15)
        result = command.get("result") if isinstance(command, dict) else None
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise HTTPException(422, "Worker screenshot capture failed")
        encoded = str(result.get("frame") or "")
        if not encoded or len(encoded) > 6_000_000:
            raise HTTPException(502, "Worker returned an invalid screenshot payload")
        try:
            image_bytes = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise HTTPException(502, "Worker returned an invalid screenshot encoding") from exc
        if not image_bytes or len(image_bytes) > 4 * 1024 * 1024 or not image_bytes.startswith(b"\xff\xd8\xff"):
            raise HTTPException(502, "Worker screenshot is not a valid JPEG image")
        mime = str(result.get("mime") or "image/jpeg").lower()
        if mime != "image/jpeg":
            raise HTTPException(502, "Worker screenshot MIME type is not supported")
        safe_worker = re.sub(r"[^A-Za-z0-9_-]", "", worker_id)[:32] or "worker"
        captured_at = datetime.now(timezone.utc)
        filename = "chat2api-worker-" + safe_worker + "-" + captured_at.strftime("%Y%m%d-%H%M%S-%f") + ".jpg"
        screenshot_id = "shot_" + secrets.token_urlsafe(18)
        ticket_digest = hashlib.sha256(ticket.encode("utf-8")).hexdigest()
        prune_screenshots()
        with screenshot_lock:
            owned = sorted(
                ((key, row) for key, row in screenshot_rows.items() if row.get("worker_id") == worker_id),
                key=lambda item: float(item[1].get("created_at") or 0),
            )
            while len(owned) >= 4:
                old_key, _old_row = owned.pop(0)
                screenshot_rows.pop(old_key, None)
            screenshot_rows[screenshot_id] = {
                "worker_id": worker_id,
                "ticket_digest": ticket_digest,
                "filename": filename,
                "mime": mime,
                "data": image_bytes,
                "created_at": time.monotonic(),
                "expires_at": time.monotonic() + 15 * 60,
            }
        return {
            "ok": True,
            "screenshot_id": screenshot_id,
            "filename": filename,
            "mime": mime,
            "size_bytes": len(image_bytes),
            "captured_at": captured_at.isoformat().replace("+00:00", "Z"),
            "download_url": "/api/admin/linux-workers/" + worker_id + "/login-session/screenshot/" + screenshot_id,
        }

    @app.get(open_path + "/screenshot/{screenshot_id}")
    async def download_worker_remote_screenshot(
        worker_id: str, screenshot_id: str, request: Request
    ) -> Response:
        admin(request)
        ticket, session = require_login_session(worker_id, request)
        if session.mode != "remote" or not re.fullmatch(r"shot_[A-Za-z0-9_-]{16,64}", screenshot_id):
            raise HTTPException(404, "Screenshot not found")
        worker_exists(worker_id)
        prune_screenshots()
        ticket_digest = hashlib.sha256(ticket.encode("utf-8")).hexdigest()
        with screenshot_lock:
            row = screenshot_rows.get(screenshot_id)
            if (
                not isinstance(row, dict)
                or row.get("worker_id") != worker_id
                or not hmac.compare_digest(str(row.get("ticket_digest") or ""), ticket_digest)
            ):
                raise HTTPException(404, "Screenshot not found")
            image_bytes = row["data"]
            filename = row["filename"]
            mime = row["mime"]
        return Response(
            content=image_bytes,
            media_type=mime,
            headers={
                "Content-Disposition": 'attachment; filename="' + filename + '"',
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    app.state.linux_worker_login_freshness_installed = True
    return app
