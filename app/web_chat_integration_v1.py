"""Production installer for the safe Web Chat renderer and recovery/file APIs."""
from __future__ import annotations

import asyncio
import copy
import json
import math
import re
import uuid
import time
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import ValidationError

from .admin_auth import same_origin_admin_request
from .models import FileUploadRequest
from .native_content_v1 import native_delivery_fingerprint, validate_native_snapshot
from .native_snapshot_finality_v282 import native_interaction_digest
from .native_dynamic_media_v1 import (
    archive_interaction_images, InteractionMediaChunks, InteractionSnapshotChunks,
    MAX_INTERACTION_MEDIA_JSON,
)
from .native_video_stream_v1 import NativeVideoStreamStore, scale_native_video_channels, estimate_ntp_offset
from .user_commerce import USER_SESSION_COOKIE


def _asset_handler(
    asset_path: Path, media_type: str, cache_control: str = "no-store",
):
    async def serve_asset() -> Response:
        return Response(
            asset_path.read_bytes(),
            media_type=media_type,
            headers={
                "Cache-Control": cache_control,
                "X-Content-Type-Options": "nosniff",
                "Cross-Origin-Resource-Policy": "same-origin",
                "Referrer-Policy": "no-referrer",
            },
        )
    return serve_asset


_KATEX_FONT_RE = re.compile(r"^KaTeX_[A-Za-z0-9_-]+\.(?:woff2|woff|ttf)$")


_REQUEST_ID_RE = re.compile(r"^req_[A-Za-z0-9_-]{8,120}$")
_PRIVATE_HEADERS = {"Cache-Control": "private, no-store", "Vary": "Cookie"}

_NATIVE_MEDIA_ROUTE = re.compile(r"^/api/media/[A-Za-z0-9_-]{6,100}/[A-Za-z0-9_-]{8,150}$")
_NATIVE_GENERATED_ROUTE = re.compile(
    r"^/api/generated-files/(?:pending/pgen_[a-f0-9]{32}/[A-Za-z0-9_-]{16,150}|"
    r"[A-Za-z0-9_-]{6,100}/[A-Za-z0-9_-]{8,150})$"
)





def _native_interrupted_preview_root(root: object) -> dict:
    """Clone a native tree into a media-free, link-free, action-free preview."""
    visited = 0
    def plain_text(node: object, depth: int = 0) -> str:
        if depth > 64 or not isinstance(node, dict):
            return ""
        parts = [str(node.get("text") or "")]
        children = node.get("children")
        if isinstance(children, list):
            parts.extend(plain_text(child, depth + 1) for child in children)
        return "".join(parts)[:20000]

    def clean(node: object, depth: int = 0) -> dict | None:
        nonlocal visited
        if depth > 64 or not isinstance(node, dict):
            return None
        visited += 1
        if visited > 30000:
            raise ValueError("interrupted preview node budget exceeded")
        tag = str(node.get("tag") or "")
        # These nodes can trigger navigation, remote actions, form submission,
        # media fetches or live streams. Preserve a short textual label only.
        if (tag in {"a", "button", "input", "select", "option", "textarea", "form",
                    "iframe", "object", "embed", "img", "video", "audio", "canvas",
                    "canvas_raster", "canvas_surface"}
                or "control" in node or "interaction_id" in node or "href" in node):
            label = plain_text(node) or str(node.get("alt") or node.get("title") or "")
            return {"tag": "span", "text": label[:20000]}
        result = {}
        for key, value in node.items():
            if key in {"interaction_id", "control", "href", "src", "poster", "download",
                       "formaction", "media_index", "source_sha256", "intrinsic_width",
                       "intrinsic_height"}:
                continue
            if key == "children":
                if not isinstance(value, list):
                    continue
                children = [clean(child, depth + 1) for child in value]
                result[key] = [child for child in children if child is not None]
            else:
                result[key] = value
        return result

    safe = clean(root)
    if not isinstance(safe, dict):
        raise ValueError("interrupted preview root unavailable")
    return safe


def _web_chat_native_snapshot_same_origin(snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    """Rewrite archived media URLs to validated relative routes for split-origin Web Chat."""
    if not isinstance(snapshot, dict):
        return snapshot

    def route_path(value: Any, pattern: re.Pattern[str]) -> Any:
        if not isinstance(value, str) or not value or len(value) > 2048:
            return value
        try:
            parsed = urlsplit(value)
            if (parsed.scheme not in {"", "http", "https"} or parsed.username
                    or parsed.password or parsed.query or parsed.fragment
                    or (parsed.netloc and not parsed.scheme)):
                return value
            return parsed.path if pattern.fullmatch(parsed.path) else value
        except ValueError:
            return value

    result = dict(snapshot)
    assets = snapshot.get("assets")
    if isinstance(assets, list):
        result["assets"] = [route_path(item, _NATIVE_MEDIA_ROUTE) for item in assets]
    generated = snapshot.get("files")
    if isinstance(generated, list):
        result["files"] = [
            ({**item, "url": route_path(item.get("url"), _NATIVE_GENERATED_ROUTE)}
             if isinstance(item, dict) and "url" in item else item)
            for item in generated
        ]
    return result


_NATIVE_TERMINAL = {"completed", "error", "cancelled", "stalled"}


def install_web_chat_features_v1(app: Any) -> Any:
    if getattr(app.state, "web_chat_features_v1_installed", False):
        return app

    required = ("user_accounts", "file_store", "telemetry", "broker", "registry")
    missing = [name for name in required if getattr(app.state, name, None) is None]
    if missing:
        raise RuntimeError("Web Chat integration requires app state: " + ", ".join(missing))

    from .web_chat_recovery_api import install_web_chat_recovery_api
    from .web_chat_file_download_api import install_web_chat_file_download_api
    from .web_chat_conversations_v1 import install_web_chat_conversations_v1
    from .web_chat_client_diagnostics_v1 import install_web_chat_client_diagnostics_v1
    install_web_chat_recovery_api(app)
    install_web_chat_file_download_api(app)
    install_web_chat_conversations_v1(app)
    install_web_chat_client_diagnostics_v1(app)
    from .dot_v1 import install_dot_v1
    install_dot_v1(app)

    if not callable(getattr(app.state, "native_response_snapshot", None)):
        raise RuntimeError("Web Chat native delivery requires the production native snapshot authority")
    video_streams = NativeVideoStreamStore()
    app.state.native_video_streams = video_streams
    async def native_video_cleanup_loop():
        while True:
            await asyncio.sleep(5)
            video_streams.cleanup()
            registry = getattr(app.state, "registry", None)
            if registry is None:
                continue
            for client_id, request_id, stream_id in video_streams.take_retired_streams():
                try:
                    await registry.send(client_id, {
                        "type": "chat.native.video.control", "action": "stop",
                        "request_id": request_id, "stream_id": stream_id,
                    })
                except Exception:
                    # The original Worker may already be disconnected or its
                    # request route retired; the local expiry is still final.
                    pass

    async def start_native_video_cleanup():
        task = getattr(app.state, "native_video_cleanup_task", None)
        if task is None or task.done():
            app.state.native_video_cleanup_task = asyncio.create_task(native_video_cleanup_loop())

    async def stop_native_video_cleanup():
        task = getattr(app.state, "native_video_cleanup_task", None)
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            app.state.native_video_cleanup_task = None

    # The application owns a custom lifespan, so expose explicit lifecycle
    # callbacks for app.main instead of relying only on router startup hooks.
    app.state.start_native_video_cleanup = start_native_video_cleanup
    app.state.stop_native_video_cleanup = stop_native_video_cleanup
    # Keep router hooks as a compatibility fallback for apps without the
    # production lifespan owner.
    # The stream store is bounded and also cleans lazily on create/poll.
    router = getattr(app, "router", None)
    startup_handlers = getattr(router, "on_startup", None)
    shutdown_handlers = getattr(router, "on_shutdown", None)
    if isinstance(startup_handlers, list):
        startup_handlers.append(start_native_video_cleanup)
    if isinstance(shutdown_handlers, list):
        shutdown_handlers.append(stop_native_video_cleanup)
    pending_native_video_controls: dict[tuple[str, str, str, str], dict[str, Any]] = {}

    def current_user(request: Request):
        accounts = getattr(request.app.state, "user_accounts", None)
        if accounts is None:
            raise HTTPException(status_code=503, detail="user account service unavailable",
                                headers=_PRIVATE_HEADERS)
        user = accounts.authenticate(request.cookies.get(USER_SESSION_COOKIE))
        if not user:
            raise HTTPException(status_code=401, detail="user login required",
                                headers=_PRIVATE_HEADERS)
        expected = request.headers.get("X-Chat2API-User-ID")
        if expected is not None and expected != str(user["user_id"]):
            raise HTTPException(status_code=409, detail="Web Chat account changed; reload the page",
                                headers=_PRIVATE_HEADERS)
        return accounts, user

    async def resolve_chat_identity(request: Request, *, require_same_origin: bool = False):
        if require_same_origin and not same_origin_admin_request(request):
            raise HTTPException(status_code=403, detail="Same-origin request required",
                                headers=_PRIVATE_HEADERS)
        from .web_chat_identity_v1 import resolve_web_chat_principal
        requested_key_id = request.headers.get("x-chat2api-user-key-id")
        return await resolve_web_chat_principal(request, requested_key_id)

    # The code-first MP4 generator is a separate, owner-bound workspace. It
    # reuses this session identity and never changes the native Canvas video relay.
    from .video_generation_v1 import install_video_generation_v1
    install_video_generation_v1(app, resolve_chat_identity, same_origin_admin_request)

    @app.get("/api/user/chat/session")
    async def user_chat_session(request: Request) -> Response:
        user, principal = await resolve_chat_identity(request)
        return JSONResponse({
            "key_id": principal.key_id,
            "scopes": list(principal.scopes),
        }, headers=_PRIVATE_HEADERS)

    @app.get("/api/user/chat/models")
    async def user_chat_models(request: Request) -> Response:
        _, principal = await resolve_chat_identity(request)
        from .web_chat_identity_v1 import web_chat_model_decision
        if "models" not in principal.scopes:
            raise HTTPException(status_code=403, detail="Web Chat shared API Key lacks models permission",
                                headers=_PRIVATE_HEADERS)
        registry = getattr(request.app.state, "registry", None)
        if registry is None:
            raise HTTPException(status_code=503, detail="model catalog unavailable",
                                headers=_PRIVATE_HEADERS)
        # In production the live Worker library is the authority for concrete
        # picker choices. Historical sync tasks may contain stale/offline
        # models or omit a newly discovered picker after a failed sync.
        management_snapshot = getattr(request.app.state, "worker_text_model_management_v146_snapshot", None)
        management_state = management_snapshot() if callable(management_snapshot) else {}
        if not isinstance(management_state, dict):
            management_state = {}
        live_rows = management_state.get("data")
        disabled_models = set(management_state.get("disabled") or []) if isinstance(management_state, dict) else set()
        excluded = {"gpt-image", "gpt-live", "gpt-live-mini", "chatgpt-web", "auto"}
        catalog = {
            str(row.get("id") or ""): dict(row)
            for row in registry.model_catalog(online_only=True)
            if isinstance(row, dict)
        }
        models: list[dict[str, Any]] = []
        seen: set[str] = set()

        def add_model(model_id: str, row: dict[str, Any]) -> None:
            if not model_id or model_id in excluded or model_id in disabled_models or model_id in seen:
                return
            if web_chat_model_decision(request.app, principal, model_id).get("allowed") is not True:
                return
            seen.add(model_id)
            models.append({**row, "id": model_id})

        def add_default(mapping: str) -> None:
            if mapping in disabled_models:
                return
            add_model("default", {
                "label": mapping or "默认模型",
                "mapped_model_id": mapping or None,
                "capabilities": ["text"],
                "selectable": True,
                "source": "worker-available-default",
                "validated": False,
            })

        if isinstance(live_rows, list):
            default_mapping = str(management_state.get("legacy_minimum_model") or "").strip()
            if any(isinstance(row, dict) and row.get("id") == "default"
                   and row.get("enabled") is not False and row.get("routable_by")
                   for row in live_rows):
                add_default(default_mapping)
            for model_id, row in catalog.items():
                if model_id == "default" or not row.get("clients"):
                    continue
                if row.get("selectable") is False and row.get("validated") is not True:
                    # The mapped Free model is a compatibility route, not a
                    # concrete picker selection. It is represented by default.
                    continue
                if "text" not in (row.get("capabilities") or []):
                    continue
                add_model(model_id, row)
            # A newly enabled Worker may have a ready composer before its
            # concrete picker report is refreshed (notably Windows/Plus).
            # The logical page-default route does not need picker validation.
            # Never infer concrete-model support or bypass key entitlements.
            if not models:
                from .model_capability_routing_patch import _compatible
                if any(_compatible(registry, client_id, "default")
                       for client_id in registry.online_client_ids()):
                    add_default(default_mapping)
        else:
            # Older/focused composition roots without a live management
            # projection retain their historical catalog contract.
            model_task_snapshot = getattr(request.app.state, "worker_model_tasks_v147_snapshot", None)
            if callable(model_task_snapshot):
                try:
                    available_payload = await model_task_snapshot()
                except Exception as error:
                    raise HTTPException(status_code=503, detail="available model catalogue unavailable",
                                        headers=_PRIVATE_HEADERS) from error
                mapping = str(available_payload.get("available_models_default_mapping") or "").strip()
                for available in available_payload.get("available_models") or []:
                    if not isinstance(available, dict):
                        continue
                    model_id = str(available.get("id") or "").strip()
                    if model_id == "default":
                        add_default(mapping)
                    else:
                        row = catalog.get(model_id, {
                            "object": "model", "created": 0,
                            "owned_by": "chat2api", "capabilities": ["text"],
                        })
                        add_model(model_id, {**row, "label": model_id, "selectable": True})
            else:
                minimum = getattr(registry, "legacy_minimum_model", None)
                mapping = str(minimum() or "").strip() if callable(minimum) else ""
                for model_id, row in catalog.items():
                    if model_id == "default":
                        add_default(mapping)
                    else:
                        add_model(model_id, row)
        # The picker must not depend on a live Worker socket. Keep a
        # policy-checked logical/default route available while every Worker is
        # offline so Web Chat can submit the turn and receive a server fallback
        # instead of disabling its composer during catalog bootstrap.
        # Socket-connected is not the same as ChatGPT-routable: a Worker can
        # be online but still have no ready browser/session/model route. The
        # live catalog already carries the stronger evidence (clients on a
        # concrete text model), so fall back whenever that evidence is absent.
        has_live_concrete_catalog = any(
            str(model_id or "").strip() not in ({"default"} | excluded)
            and bool(row.get("clients"))
            and "text" in (row.get("capabilities") or [])
            for model_id, row in catalog.items()
        )
        if not models and not has_live_concrete_catalog:
            # Do not repopulate the picker from offline Workers' cached model
            # metadata. A stale concrete selection can fail with model_not_available
            # instead of taking the Web Chat default route and showing the fallback.
            default_mapping = str(management_state.get("legacy_minimum_model") or "").strip()
            if not default_mapping:
                minimum = getattr(registry, "legacy_minimum_model", None)
                default_mapping = str(minimum() or "").strip() if callable(minimum) else ""
            add_default(default_mapping)
            for row in models:
                if row.get("id") == "default":
                    row["source"] = "worker-unavailable-default"
                    row["worker_available"] = False

        return JSONResponse({
            "object": "list",
            "data": models,
        }, headers=_PRIVATE_HEADERS)

    @app.post("/api/user/chat/files")
    async def user_chat_upload_file(request: Request) -> Response:
        _, principal = await resolve_chat_identity(request, require_same_origin=True)
        if "files" not in principal.scopes:
            raise HTTPException(status_code=403, detail="Web Chat shared API Key lacks files permission",
                                headers=_PRIVATE_HEADERS)
        try:
            body = FileUploadRequest.model_validate(await request.json())
        except (ValueError, TypeError, ValidationError) as error:
            raise HTTPException(status_code=422, detail="Invalid Web Chat file upload request",
                                headers=_PRIVATE_HEADERS) from error
        if body.purpose not in {"assistants", "vision"}:
            raise HTTPException(status_code=400, detail="Unsupported Web Chat file purpose",
                                headers=_PRIVATE_HEADERS)
        try:
            item = await request.app.state.file_store.create(
                filename=body.filename,
                data_base64=body.data_base64,
                mime_type=body.mime_type,
                owner_key_id=principal.key_id,
                purpose=body.purpose,
                source="web_chat",
            )
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error),
                                headers=_PRIVATE_HEADERS) from error
        except (OSError, RuntimeError) as error:
            raise HTTPException(status_code=503, detail="Web Chat file storage is unavailable",
                                headers=_PRIVATE_HEADERS) from error
        return JSONResponse({
            "id": item.file_id,
            "object": "file",
            "bytes": int(item.size),
            "filename": item.filename,
            "purpose": item.purpose,
            "status": "processed",
            "mime_type": item.mime_type,
        }, headers={
            **_PRIVATE_HEADERS,
            "X-Content-Type-Options": "nosniff",
        })

    async def owned_request(request_id: str, request: Request):
        if not _REQUEST_ID_RE.fullmatch(request_id):
            raise HTTPException(status_code=404, detail="request not found",
                                headers=_PRIVATE_HEADERS)
        accounts, user = current_user(request)
        telemetry = getattr(request.app.state, "telemetry", None)
        if telemetry is None:
            raise HTTPException(status_code=503, detail="request telemetry unavailable",
                                headers=_PRIVATE_HEADERS)
        row = await asyncio.to_thread(telemetry.get_archived, request_id)
        key_id = str((row or {}).get("api_key_id") or "")
        if not row or not key_id or not accounts.owns_key(str(user["user_id"]), key_id):
            raise HTTPException(status_code=404, detail="request not found",
                                headers=_PRIVATE_HEADERS)
        return accounts, user, key_id

    async def user_native_snapshot(request_id: str, request: Request, *,
                                   watch_pending_archive: bool = False):
        _, _, owner = await owned_request(request_id, request)
        loader = request.app.state.native_response_snapshot
        snapshot = await loader(
            request_id, owner,
            watch_pending_archive=watch_pending_archive,
            preserve_native_tree=True,
        )
        return _web_chat_native_snapshot_same_origin(snapshot)

    def native_video_channels(snapshot: dict[str, Any]) -> list[dict[str, int]]:
        stack = [snapshot.get("root")]
        sources: list[tuple[int, int, int]] = []
        used_indices: set[int] = set()
        next_index = 0
        while stack and len(sources) < 4:
            node = stack.pop()
            if not isinstance(node, dict):
                continue
            if node.get("tag") in {"canvas_raster", "canvas_surface"}:
                explicit_index = node.get("surface_id")
                if type(explicit_index) is int:
                    index = explicit_index
                else:
                    while next_index in used_indices:
                        next_index += 1
                    index = next_index
                if index not in used_indices:
                    used_indices.add(index)
                    next_index = max(next_index, index + 1)
                    width, height = node.get("width"), node.get("height")
                    if type(width) is int and type(height) is int and width > 1 and height > 1:
                        sources.append((index, width, height))
            children = node.get("children")
            if isinstance(children, list):
                stack.extend(reversed(children))
        return scale_native_video_channels(sources)

    @app.post("/api/user/chat/requests/{request_id}/native-content/video/start")
    async def user_chat_native_video_start(request_id: str, request: Request) -> Response:
        server_received_at_ms = time.time_ns() // 1_000_000
        if not same_origin_admin_request(request):
            raise HTTPException(status_code=403, detail="Same-origin request required", headers=_PRIVATE_HEADERS)
        _, _, owner = await owned_request(request_id, request)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="invalid video start body", headers=_PRIVATE_HEADERS)
        if (not isinstance(body, dict) or set(body) not in ({"revision", "client_sent_at_ms"}, {"revision", "client_sent_at_ms", "codec"})
                or body.get("codec", "vp8") not in ("vp8", "jpeg")
                or type(body["revision"]) is not int
                or type(body["client_sent_at_ms"]) not in (int, float)
                or not 0 <= body["client_sent_at_ms"] < 10**14):
            raise HTTPException(status_code=422, detail="invalid video start envelope", headers=_PRIVATE_HEADERS)
        row = app.state.telemetry.get(request_id) or {}
        if row.get("status") != "completed":
            raise HTTPException(status_code=409, detail="native video requires a completed request", headers=_PRIVATE_HEADERS)
        snapshot = await user_native_snapshot(request_id, request)
        if (not snapshot or snapshot.get("finality") != "verified-final"
                or snapshot.get("revision") != body["revision"]):
            raise HTTPException(status_code=409, detail="verified native snapshot changed", headers=_PRIVATE_HEADERS)
        canvases = native_video_channels(snapshot)
        codec = body.get("codec", "vp8")
        if codec == "jpeg":
            # Cap individual and aggregate JPEG pixel budgets before Worker allocation.
            total = sum(item["width"] * item["height"] for item in canvases)
            factor = min(1.0, (2 * 1024 * 1024 / max(1, total)) ** 0.5)
            canvases = [{"index": item["index"],
                         "width": max(2, int(item["width"] * min(factor, 1280 / item["width"], 720 / item["height"])) // 2 * 2),
                         "height": max(2, int(item["height"] * min(factor, 1280 / item["width"], 720 / item["height"])) // 2 * 2)}
                        for item in canvases]
        if not canvases:
            raise HTTPException(status_code=404, detail="native Canvas frames unavailable", headers=_PRIVATE_HEADERS)
        client_id = str(row.get("client_id") or "")
        registry = app.state.registry
        route = registry.native_interaction_routes.get(request_id)
        socket = registry.sockets.get(client_id)
        if (not client_id or not route or route.get("client_id") != client_id
                or route.get("websocket") is not socket or socket is None
                or float(route.get("expires_mono") or 0) <= asyncio.get_running_loop().time()):
            raise HTTPException(status_code=503, detail="original Worker video route unavailable", headers=_PRIVATE_HEADERS)
        try:
            opened = video_streams.create(
                request_id=request_id, owner_key_id=owner, client_id=client_id,
                websocket=socket, revision=body["revision"], canvases=canvases, codec=codec,
            )
        except ValueError as error:
            raise HTTPException(status_code=429, detail=str(error), headers=_PRIVATE_HEADERS) from None
        control_key = (client_id, request_id, opened["stream_id"], "start")
        control_future = asyncio.get_running_loop().create_future()
        server_control_sent_at_ms = time.time_ns() // 1_000_000
        pending_native_video_controls[control_key] = {
            "future": control_future, "server_sent_at_ms": server_control_sent_at_ms,
        }

        async def abort_video_start() -> None:
            stop_key = (client_id, request_id, opened["stream_id"], "stop")
            stop_future = asyncio.get_running_loop().create_future()
            pending_native_video_controls[stop_key] = {
                "future": stop_future, "server_sent_at_ms": time.time_ns() // 1_000_000,
            }
            notified = False
            try:
                await registry.send(client_id, {
                    "type": "chat.native.video.control", "action": "stop",
                    "request_id": request_id, "stream_id": opened["stream_id"],
                })
                stop_ack = await asyncio.wait_for(stop_future, timeout=2.0)
                notified = stop_ack.get("ok") is True
            except Exception:
                pass
            finally:
                pending_native_video_controls.pop(stop_key, None)
            video_streams.close(
                stream_id=opened["stream_id"], owner_key_id=owner,
                request_id=request_id, notify_worker=not notified,
            )

        try:
            await registry.send(client_id, {
                "type": "chat.native.video.control", "action": "start",
                "request_id": request_id, "stream_id": opened["stream_id"],
                "revision": opened["revision"], "codec": opened["codec"],
                "fps": opened["fps"], "canvases": opened["canvases"],
            })
            control_ack = await asyncio.wait_for(control_future, timeout=3.0)
            if control_ack.get("ok") is not True:
                raise RuntimeError(str(control_ack.get("error") or "Worker rejected native video start"))
        except asyncio.CancelledError:
            asyncio.create_task(abort_video_start())
            raise
        except Exception as error:
            await abort_video_start()
            raise HTTPException(status_code=503, detail=str(error)[:120] or "Worker native video start timed out", headers=_PRIVATE_HEADERS) from None
        finally:
            pending_native_video_controls.pop(control_key, None)
        server_sent_at_ms = time.time_ns() // 1_000_000
        return JSONResponse({**opened,
            "server_received_at_ms": server_received_at_ms,
            "server_sent_at_ms": server_sent_at_ms,
            "client_sent_at_ms": body["client_sent_at_ms"],
            "worker_clock": control_ack.get("worker_clock"),
        }, headers={**_PRIVATE_HEADERS, "X-Content-Type-Options": "nosniff"})

    @app.get("/api/user/chat/requests/{request_id}/native-content/video/next")
    async def user_chat_native_video_next(
        request_id: str, request: Request, stream_id: str, canvas_index: int,
        after: int = -1, limit: int = 8,
    ) -> Response:
        _, _, owner = await owned_request(request_id, request)
        result = video_streams.poll(
            stream_id=stream_id, owner_key_id=owner, request_id=request_id,
            canvas_index=canvas_index, after=after, limit=limit,
        )
        if result is None:
            raise HTTPException(status_code=404, detail="native video stream unavailable", headers=_PRIVATE_HEADERS)
        return JSONResponse(result, headers={**_PRIVATE_HEADERS, "X-Content-Type-Options": "nosniff"})

    @app.post("/api/user/chat/requests/{request_id}/native-content/video/keyframe")
    async def user_chat_native_video_keyframe(request_id: str, request: Request) -> Response:
        if not same_origin_admin_request(request):
            raise HTTPException(status_code=403, detail="Same-origin request required", headers=_PRIVATE_HEADERS)
        _, _, owner = await owned_request(request_id, request)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="invalid keyframe body", headers=_PRIVATE_HEADERS)
        if (not isinstance(body, dict) or set(body) != {"stream_id", "canvas_index"}
                or not isinstance(body["stream_id"], str) or not re.fullmatch(r"[a-f0-9]{32}", body["stream_id"])
                or type(body["canvas_index"]) is not int or not 0 <= body["canvas_index"] < 4):
            raise HTTPException(status_code=422, detail="invalid keyframe envelope", headers=_PRIVATE_HEADERS)
        revision = video_streams.require_keyframe(
            stream_id=body["stream_id"], owner_key_id=owner, request_id=request_id,
            canvas_index=body["canvas_index"],
        )
        if revision is None:
            raise HTTPException(status_code=404, detail="native video stream unavailable", headers=_PRIVATE_HEADERS)
        row = app.state.telemetry.get(request_id) or {}
        try:
            await app.state.registry.send(str(row.get("client_id") or ""), {
                "type": "chat.native.video.control", "action": "keyframe",
                "request_id": request_id, "stream_id": body["stream_id"],
                "revision": revision,
                "canvas_index": body["canvas_index"],
            })
        except Exception:
            raise HTTPException(status_code=503, detail="Worker keyframe control unavailable", headers=_PRIVATE_HEADERS) from None
        return JSONResponse({"ok": True}, headers=_PRIVATE_HEADERS)

    @app.post("/api/user/chat/requests/{request_id}/native-content/video/stop")
    async def user_chat_native_video_stop(request_id: str, request: Request) -> Response:
        if not same_origin_admin_request(request):
            raise HTTPException(status_code=403, detail="Same-origin request required", headers=_PRIVATE_HEADERS)
        _, _, owner = await owned_request(request_id, request)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="invalid video stop body", headers=_PRIVATE_HEADERS)
        if (not isinstance(body, dict) or set(body) != {"stream_id"}
                or not isinstance(body["stream_id"], str) or not re.fullmatch(r"[a-f0-9]{32}", body["stream_id"])):
            raise HTTPException(status_code=422, detail="invalid video stop envelope", headers=_PRIVATE_HEADERS)
        row = app.state.telemetry.get(request_id) or {}
        client_id = str(row.get("client_id") or "")
        control_key = (client_id, request_id, body["stream_id"], "stop")
        control_future = asyncio.get_running_loop().create_future()
        pending_native_video_controls[control_key] = {
            "future": control_future, "server_sent_at_ms": time.time_ns() // 1_000_000,
        }
        worker_stopped = False
        try:
            await app.state.registry.send(client_id, {
                "type": "chat.native.video.control", "action": "stop",
                "request_id": request_id, "stream_id": body["stream_id"],
            })
            stop_ack = await asyncio.wait_for(control_future, timeout=2.0)
            worker_stopped = stop_ack.get("ok") is True
        except asyncio.CancelledError:
            video_streams.close(
                stream_id=body["stream_id"], owner_key_id=owner,
                request_id=request_id, notify_worker=True,
            )
            raise
        except Exception:
            worker_stopped = False
        finally:
            pending_native_video_controls.pop(control_key, None)
        video_streams.close(
            stream_id=body["stream_id"], owner_key_id=owner, request_id=request_id,
            notify_worker=not worker_stopped,
        )
        return JSONResponse({"ok": True, "worker_stopped": worker_stopped}, headers=_PRIVATE_HEADERS)

    def native_video_route_active(request_id, client_id, websocket, *, renew=False):
        registry = app.state.registry
        route = registry.native_interaction_routes.get(request_id)
        now = time.monotonic()
        if (not route or route.get("client_id") != client_id or route.get("websocket") is not websocket
                or registry.sockets.get(client_id) is not websocket
                or float(route.get("expires_mono") or 0) <= now):
            return False
        if renew and float(route["expires_mono"]) - now < 900:
            # Renew only the original, unexpired route after verified stream
            # activity. Never resurrect expired or replaced socket bindings.
            route["expires_mono"] = now + 1800
            registry.native_interaction_routes.pop(request_id, None)
            registry.native_interaction_routes[request_id] = route
        return True

    async def receive_native_video_chunk(client_id: str, websocket: Any, message: dict[str, Any]) -> dict[str, Any]:
        request_id = str(message.get("request_id") or "") if isinstance(message, dict) else ""
        row = app.state.telemetry.get(request_id) if request_id else None
        if (not row or row.get("status") != "completed"
                or str(row.get("client_id") or "") != client_id
                or not native_video_route_active(request_id, client_id, websocket)):
            result = {"accepted": False, "reason": "request-or-socket-not-active"}
        else:
            result = video_streams.ingest(
                client_id=client_id, websocket=websocket,
                owner_key_id=str(row.get("api_key_id") or ""), message=message,
            )
        if result.get("accepted") is True:
            native_video_route_active(request_id, client_id, websocket, renew=True)
        if result.get("reason") in {"stream-owner-or-socket-mismatch", "request-or-socket-not-active"}:
            try:
                await app.state.registry.send(client_id, {
                    "type": "chat.native.video.control", "action": "stop",
                    "request_id": request_id, "stream_id": str(message.get("stream_id") or ""),
                })
            except Exception:
                pass
        return {
            "type": "chat.native.video.ack",
            "request_id": request_id,
            "stream_id": str(message.get("stream_id") or "")[:32],
            "batch_id": str(message.get("batch_id") or "")[:32],
            **result,
        }

    app.state.native_video_chunk_receiver = receive_native_video_chunk

    async def receive_native_video_heartbeat(client_id: str, websocket: Any, message: dict[str, Any]) -> bool:
        if not isinstance(message, dict) or message.get("type") != "chat.native.video.heartbeat":
            return False
        request_id = str(message.get("request_id") or "")
        stream_id = str(message.get("stream_id") or "")
        revision = message.get("revision")
        row = app.state.telemetry.get(request_id) if request_id else None
        if (not row or row.get("status") != "completed"
                or str(row.get("client_id") or "") != client_id
                or not native_video_route_active(request_id, client_id, websocket)
                or type(revision) is not int or not re.fullmatch(r"[a-f0-9]{32}", stream_id)):
            return False
        touched = video_streams.touch(
            client_id=client_id, websocket=websocket,
            owner_key_id=str(row.get("api_key_id") or ""),
            request_id=request_id, stream_id=stream_id, revision=revision,
        )
        if touched:
            native_video_route_active(request_id, client_id, websocket, renew=True)
        if not touched:
            # The relay may have expired while the extension socket remained
            # connected. Stop the orphaned Worker encoder instead of letting a
            # static Canvas keep resources alive without an active server lease.
            try:
                await app.state.registry.send(client_id, {
                    "type": "chat.native.video.control", "action": "stop",
                    "request_id": request_id, "stream_id": stream_id,
                })
            except Exception:
                pass
        return touched

    app.state.native_video_heartbeat_receiver = receive_native_video_heartbeat

    async def receive_native_video_control_ack(client_id: str, websocket: Any, message: dict[str, Any]) -> bool:
        action = str(message.get("action") or "") if isinstance(message, dict) else ""
        if (not isinstance(message, dict) or message.get("type") != "chat.native.video.control.ack"
                or action not in {"start", "stop"} or type(message.get("ok")) is not bool):
            return False
        request_id = str(message.get("request_id") or "")
        stream_id = str(message.get("stream_id") or "")
        key = (client_id, request_id, stream_id, action)
        pending = pending_native_video_controls.get(key)
        future = pending.get("future") if pending else None
        if (not future or future.done() or app.state.registry.sockets.get(client_id) is not websocket
                or not re.fullmatch(r"[a-f0-9]{32}", stream_id)):
            return False
        worker_clock = None
        if action == "start":
            server_received_at_ms = time.time_ns() // 1_000_000
            worker_clock = estimate_ntp_offset(
                pending.get("server_sent_at_ms"), message.get("worker_received_at_ms"),
                message.get("worker_sent_at_ms"), server_received_at_ms,
            )
            if worker_clock and type(message.get("worker_wall_start_ms")) in (int, float):
                worker_clock = {**worker_clock,
                    "worker_wall_start_ms": float(message["worker_wall_start_ms"]),
                    "worker_monotonic_start_ms": float(message.get("worker_monotonic_start_ms") or 0),
                    "server_received_at_ms": server_received_at_ms,
                }
            else:
                worker_clock = None
        future.set_result({"ok": message["ok"], "error": str(message.get("error") or "")[:120],
                           "worker_clock": worker_clock})
        return True

    app.state.native_video_control_ack_receiver = receive_native_video_control_ack


    @app.get("/api/user/chat/requests/{request_id}/native-content")
    async def user_chat_native_content(request_id: str, request: Request) -> Response:
        snapshot = await user_native_snapshot(request_id, request)
        if snapshot is None:
            raise HTTPException(status_code=404, detail="native content unavailable",
                                headers=_PRIVATE_HEADERS)
        snapshot.pop("_pending_archive_pollable", None)
        return JSONResponse(snapshot, headers={
            **_PRIVATE_HEADERS, "X-Content-Type-Options": "nosniff",
        })

    @app.get("/api/user/chat/requests/{request_id}/native-content/recovery-preview")
    async def user_chat_native_recovery_preview(request_id: str, request: Request) -> Response:
        """Return only an owner-scoped, unverified, media-free interrupted DOM preview."""
        _, _, owner = await owned_request(request_id, request)
        telemetry = request.app.state.telemetry
        row = await asyncio.to_thread(telemetry.get_archived, request_id)
        broker = getattr(request.app.state, "broker", None)
        active_requests = getattr(broker, "requests", None)
        stalled = (
            isinstance(row, dict)
            and row.get("status") == "stalled"
            and row.get("web_chat_mode") is True
            and isinstance(row.get("finished_at"), str)
            and bool(row["finished_at"].strip())
            and isinstance(active_requests, dict)
            and request_id not in active_requests
        )
        if (not isinstance(row, dict) or str(row.get("api_key_id") or "") != owner
                or (row.get("status") != "error" and not stalled)):
            raise HTTPException(status_code=404, detail="interrupted preview unavailable",
                                headers=_PRIVATE_HEADERS)
        store = getattr(request.app.state, "native_content", None)
        if store is None:
            raise HTTPException(status_code=404, detail="interrupted preview unavailable",
                                headers=_PRIVATE_HEADERS)
        snapshot = await asyncio.to_thread(store.get, request_id, owner)
        if not isinstance(snapshot, dict):
            raise HTTPException(status_code=404, detail="interrupted preview unavailable",
                                headers=_PRIVATE_HEADERS)
        try:
            safe = validate_native_snapshot({
                "version": snapshot.get("version"),
                "revision": snapshot.get("revision"),
                "root": _native_interrupted_preview_root(snapshot.get("root")),
            })
        except (TypeError, ValueError):
            raise HTTPException(status_code=404, detail="interrupted preview unavailable",
                                headers=_PRIVATE_HEADERS)
        # Do not include archived assets, generated files, interaction proofs,
        # or finality claims. The browser treats this as a read-only preview.
        return JSONResponse({
            **safe, "finality": "live-provisional",
            "assets": [], "files": [], "interrupted_preview": True,
        }, headers={**_PRIVATE_HEADERS, "X-Content-Type-Options": "nosniff"})

    pending_native_interactions: dict[str, dict[str, Any]] = {}
    native_interaction_locks: dict[str, asyncio.Lock] = {}
    native_canvas_refresh_at: dict[str, float] = {}

    async def receive_native_interaction_ack(client_id: str, websocket: Any, message: dict[str, Any]) -> None:
        action_id = str(message.get("action_id") or "")
        pending = pending_native_interactions.get(action_id)
        if (not pending or pending.get("client_id") != client_id
                or pending.get("websocket") is not websocket):
            return
        if (
            pending.get("request_id") != str(message.get("request_id") or "")
            or pending.get("revision") != message.get("revision")
            or pending.get("interaction_id") != str(message.get("interaction_id") or "")
        ):
            return
        future = pending.get("future")
        if not isinstance(future,asyncio.Future) or future.done():
            return
        if "media_chunk" in message or "snapshot_chunk" in message:
            try:
                if "media_chunk" in message and "snapshot_chunk" in message:
                    raise ValueError("mixed chunk types")
                is_snapshot="snapshot_chunk" in message
                field="snapshot_chunk" if is_snapshot else "media_chunk"
                key="snapshot_chunks" if is_snapshot else "media_chunks"
                chunks=pending.setdefault(key,InteractionSnapshotChunks() if is_snapshot else InteractionMediaChunks())
                occupied=sum(getattr(item.get(name),"size",0)
                             for item in pending_native_interactions.values()
                             for name in ("media_chunks","snapshot_chunks"))
                chunks.add(message[field],24*1024*1024-occupied)
            except ValueError:
                future.set_result({"ok":False,"error":"invalid-interaction-transfer-chunk"})
            return
        snapshot=message.get("snapshot")
        if "snapshot_chunk_count" in message:
            try:
                if "snapshot" in message:
                    raise ValueError("mixed snapshot transport")
                snapshot=pending["snapshot_chunks"].finish(message["snapshot_chunk_count"])
            except (ValueError,KeyError,TypeError):
                future.set_result({"ok":False,"error":"incomplete-interaction-snapshot-transfer"})
                return
        elif len(json.dumps(snapshot,ensure_ascii=False).encode("utf-8"))>768*1024:
            future.set_result({"ok":False,"error":"inline-interaction-snapshot-too-large"})
            return
        media=message.get("media",[])
        if "media_chunk_count" in message:
            try:
                if "media" in message:
                    raise ValueError("mixed media transport")
                media=pending["media_chunks"].finish(message["media_chunk_count"])
            except (ValueError,KeyError,TypeError):
                future.set_result({"ok":False,"error":"incomplete-interaction-media-transfer"})
                return
        elif len(json.dumps(media,ensure_ascii=False).encode("utf-8"))>768*1024:
            future.set_result({"ok":False,"error":"inline-interaction-media-too-large"})
            return
        if isinstance(future, asyncio.Future) and not future.done():
            future.set_result({
                "ok": message.get("ok") is True,
                "revision": message.get("revision"),
                "error": str(message.get("error") or "")[:120],
                "recapture_status": message.get("recapture_status"),
                "snapshot": snapshot,
                "media": media,
            })

    app.state.native_interaction_ack_receiver = receive_native_interaction_ack

    def find_native_interaction(root: object, interaction_id: str) -> dict[str, Any] | None:
        stack = [root]
        visited = 0
        while stack and visited < 30000:
            node = stack.pop()
            if not isinstance(node, dict):
                continue
            visited += 1
            if node.get("interaction_id") == interaction_id:
                return node
            children = node.get("children")
            if isinstance(children, list):
                stack.extend(reversed(children))
        return None

    def validate_native_interaction(node: dict[str, Any], action: str, value: object) -> None:
        tag = node.get("tag")
        control = node.get("control") if isinstance(node.get("control"), dict) else {}
        if control.get("disabled") is True:
            raise HTTPException(status_code=409, detail="native control is disabled", headers=_PRIVATE_HEADERS)
        kind = control.get("kind")
        if tag == "details" and kind == "disclosure" and action == "set_open" and type(value) is bool:
            return
        if tag == "input" and kind == "checkbox" and action == "set_checked" and type(value) is bool:
            return
        if tag == "input" and kind == "radio" and action == "set_checked" and value is True:
            return
        if tag == "input" and kind == "range" and action == "set_value":
            if type(value) not in (int, float) or not math.isfinite(value):
                raise HTTPException(status_code=422, detail="invalid range value", headers=_PRIVATE_HEADERS)
            minimum, maximum, step = (control.get(key) for key in ("min", "max", "step"))
            if (
                any(type(item) not in (int, float) or not math.isfinite(item)
                    for item in (minimum, maximum, step))
                or minimum >= maximum or step <= 0
            ):
                raise HTTPException(status_code=422, detail="native range metadata is invalid", headers=_PRIVATE_HEADERS)
            units = (value - minimum) / step
            if (value < minimum or value > maximum
                    or not math.isfinite(units) or abs(units - round(units)) > 1e-6):
                raise HTTPException(status_code=422, detail="range value outside allowed steps", headers=_PRIVATE_HEADERS)
            return
        if tag == "select" and kind == "select" and action == "set_value" and isinstance(value, str):
            options = node.get("children") if isinstance(node.get("children"), list) else []
            if any(
                isinstance(option, dict)
                and isinstance(option.get("control"), dict)
                and option["control"].get("kind") == "option"
                and option["control"].get("value") == value
                and option["control"].get("disabled") is not True
                for option in options
            ):
                return
            raise HTTPException(status_code=422, detail="select option is not allowed", headers=_PRIVATE_HEADERS)
        if tag == "button" and kind == "tab" and action == "set_selected" and value is True:
            group = control.get("group")
            if isinstance(group, str) and re.fullmatch(r"tg_[1-9][0-9]{0,3}", group):
                return
            raise HTTPException(status_code=422, detail="native tab group is invalid", headers=_PRIVATE_HEADERS)
        if tag == "button" and kind == "toggle" and action == "set_pressed" and type(value) is bool:
            return
        if tag == "button" and kind == "action" and action == "activate" and value is None:
            return
        raise HTTPException(status_code=422, detail="native control action is not allowed", headers=_PRIVATE_HEADERS)

    def apply_native_interaction(snapshot: dict[str, Any], interaction_id: str, action: str, value: object) -> None:
        node = find_native_interaction(snapshot.get("root"), interaction_id)
        if node is None:
            raise ValueError("native interaction target disappeared")
        control = node.get("control") if isinstance(node.get("control"), dict) else {}
        if node.get("tag") == "details":
            control["open"] = value
        elif node.get("tag") == "input" and control.get("kind") == "checkbox":
            control["checked"] = value
        elif node.get("tag") == "input" and control.get("kind") == "radio":
            group = control.get("group")
            if isinstance(group, str) and group:
                stack = [snapshot.get("root")]
                while stack:
                    current = stack.pop()
                    if not isinstance(current, dict):
                        continue
                    other = current.get("control")
                    if (current.get("tag") == "input" and isinstance(other, dict)
                            and other.get("kind") == "radio" and other.get("group") == group):
                        other["checked"] = current is node
                    children = current.get("children")
                    if isinstance(children, list):
                        stack.extend(children)
            else:
                control["checked"] = True
        elif node.get("tag") == "input" and control.get("kind") == "range":
            control["value"] = value
        elif node.get("tag") == "select":
            control["selected"] = value
            for option in node.get("children") or []:
                option_control = option.get("control") if isinstance(option, dict) else None
                if isinstance(option_control, dict) and option_control.get("kind") == "option":
                    option_control["selected"] = option_control.get("value") == value
        elif node.get("tag") == "button" and control.get("kind") == "tab":
            group = control.get("group")
            stack = [snapshot.get("root")]
            while stack:
                current = stack.pop()
                if not isinstance(current, dict):
                    continue
                other = current.get("control")
                if (current.get("tag") == "button" and isinstance(other, dict)
                        and other.get("kind") == "tab" and other.get("group") == group):
                    other["selected"] = current is node
                children = current.get("children")
                if isinstance(children, list):
                    stack.extend(children)
        elif node.get("tag") == "button" and control.get("kind") == "toggle":
            control["pressed"] = value

    @app.post("/api/user/chat/requests/{request_id}/native-content/interactions")
    async def user_chat_native_content_interaction(request_id: str, request: Request) -> Response:
        if not same_origin_admin_request(request):
            raise HTTPException(status_code=403, detail="Same-origin request required", headers=_PRIVATE_HEADERS)
        accounts, user, owner = await owned_request(request_id, request)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="invalid interaction body", headers=_PRIVATE_HEADERS)
        if not isinstance(body, dict) or set(body) != {"revision", "interaction_id", "action", "value"}:
            raise HTTPException(status_code=422, detail="invalid interaction schema", headers=_PRIVATE_HEADERS)
        revision = body.get("revision")
        interaction_id = body.get("interaction_id")
        action = body.get("action")
        value = body.get("value")
        canvas_refresh = interaction_id == "native_refresh" and action in ("refresh_canvas","refresh_media","refresh_controls") and value is None
        if (
            type(revision) is not int or not 1 <= revision < 1000000
            or not isinstance(interaction_id, str)
            or (not canvas_refresh and not re.fullmatch(r"nc_[1-9][0-9]{0,6}_[1-9][0-9]{0,3}", interaction_id))
            or not isinstance(action, str) or (not canvas_refresh and action not in {"set_open", "set_checked", "set_value", "set_selected", "set_pressed", "activate"})
        ):
            raise HTTPException(status_code=422, detail="invalid interaction envelope", headers=_PRIVATE_HEADERS)

        if request_id not in native_interaction_locks and len(native_interaction_locks) >= 128:
            for stale_request_id, stale_lock in list(native_interaction_locks.items()):
                if not stale_lock.locked():
                    native_interaction_locks.pop(stale_request_id, None)
                    if len(native_interaction_locks) < 128:
                        break
        if request_id not in native_interaction_locks and len(native_interaction_locks) >= 128:
            raise HTTPException(status_code=429, detail="native interaction lock capacity reached",
                                headers=_PRIVATE_HEADERS)
        lock = native_interaction_locks.setdefault(request_id, asyncio.Lock())
        async with lock:
            row = app.state.telemetry.get(request_id) or {}
            if str(row.get("status") or "").lower() != "completed":
                raise HTTPException(status_code=409, detail="native controls are available after completion", headers=_PRIVATE_HEADERS)
            snapshot = await user_native_snapshot(request_id, request)
            if not snapshot or snapshot.get("finality") != "verified-final":
                raise HTTPException(status_code=409, detail="verified native snapshot is not ready", headers=_PRIVATE_HEADERS)
            if snapshot.get("revision") != revision:
                raise HTTPException(status_code=409, detail="native snapshot revision changed; refresh and retry", headers=_PRIVATE_HEADERS)
            def canvas_count(root,tag="canvas_raster"):
                stack, count = [root], 0
                while stack:
                    node = stack.pop()
                    if not isinstance(node,dict):
                        continue
                    count += int(node.get("tag") == tag)
                    stack.extend(node.get("children") or [])
                return count
            target = find_native_interaction(snapshot.get("root"), interaction_id)
            if canvas_refresh:
                def has_control(root):
                    nodes=[root]
                    while nodes:
                        node=nodes.pop()
                        if not isinstance(node,dict):
                            continue
                        if node.get("interaction_id"):
                            return True
                        nodes.extend(node.get("children") or [])
                    return False
                if action=="refresh_controls":
                    if not has_control(snapshot.get("root")):
                        raise HTTPException(status_code=404, detail="native interactive control not found", headers=_PRIVATE_HEADERS)
                elif not canvas_count(snapshot.get("root")) and not (
                    action=="refresh_media" and canvas_count(snapshot.get("root"),"img")):
                    raise HTTPException(status_code=404, detail="native dynamic media not found", headers=_PRIVATE_HEADERS)
                now = asyncio.get_running_loop().time()
                refresh_key = request_id + ":" + action
                refresh_interval = 1.0 if action == "refresh_canvas" else 15.0
                if now - native_canvas_refresh_at.get(refresh_key, -1000) < refresh_interval:
                    raise HTTPException(status_code=429, detail="native media refresh rate limit", headers=_PRIVATE_HEADERS)
                native_canvas_refresh_at[refresh_key] = now
                if len(native_canvas_refresh_at)>128:
                    native_canvas_refresh_at.pop(next(iter(native_canvas_refresh_at)))
            else:
                if target is None:
                    raise HTTPException(status_code=404, detail="native control not found", headers=_PRIVATE_HEADERS)
                validate_native_interaction(target, action, value)
            store = getattr(request.app.state, "native_content", None)
            stored_before = store.get(request_id, owner) if store is not None else None
            stored_target = (
                find_native_interaction(stored_before.get("root"), interaction_id)
                if isinstance(stored_before, dict) else None
            )
            if (
                not isinstance(stored_before, dict)
                or stored_before.get("revision") != revision
                or (not canvas_refresh and (
                    not isinstance(stored_target, dict)
                    or stored_target.get("tag") != target.get("tag")
                    or stored_target.get("control") != target.get("control")
                ))
            ):
                raise HTTPException(status_code=409, detail="native snapshot changed; refresh and retry",
                                    headers=_PRIVATE_HEADERS)

            client_id = str(row.get("client_id") or "")
            if not client_id:
                raise HTTPException(status_code=503, detail="original Worker route unavailable", headers=_PRIVATE_HEADERS)
            if len(pending_native_interactions) >= 128:
                raise HTTPException(status_code=429, detail="too many pending native interactions", headers=_PRIVATE_HEADERS)
            action_id = uuid.uuid4().hex
            future = asyncio.get_running_loop().create_future()
            pending_native_interactions[action_id] = {
                "client_id": client_id,
                "websocket": app.state.registry.sockets.get(client_id),
                "request_id": request_id,
                "revision": revision,
                "interaction_id": interaction_id,
                "future": future,
            }
            try:
                action_message = {
                    "type": "chat.native.interaction",
                    "request_id": request_id,
                    "action_id": action_id,
                    "revision": revision,
                    "interaction_id": interaction_id,
                    "action": action,
                    "value": value,
                }
                try:
                    await request.app.state.registry.send(client_id, action_message)
                except (RuntimeError, KeyError) as error:
                    raise HTTPException(status_code=503, detail="original Worker is unavailable", headers=_PRIVATE_HEADERS) from error
                try:
                    acknowledgement = await asyncio.wait_for(future, timeout=10.0)
                except asyncio.TimeoutError:
                    # The Worker may have applied the action while its first
                    # ACK was lost. Re-send the same server-generated action
                    # ID; the content script deduplicates it and returns the
                    # original result without applying it twice.
                    retry_future = asyncio.get_running_loop().create_future()
                    pending_native_interactions[action_id]["future"] = retry_future
                    try:
                        await request.app.state.registry.send(client_id, action_message)
                    except (RuntimeError, KeyError) as error:
                        raise HTTPException(status_code=503, detail="original Worker route was lost during retry",
                                            headers=_PRIVATE_HEADERS) from error
                    try:
                        acknowledgement = await asyncio.wait_for(retry_future, timeout=5.0)
                    except asyncio.TimeoutError as error:
                        raise HTTPException(status_code=504, detail="Worker native control acknowledgement timed out",
                                            headers=_PRIVATE_HEADERS) from error
            finally:
                pending_native_interactions.pop(action_id, None)

            if not acknowledgement.get("ok"):
                raise HTTPException(status_code=409, detail=acknowledgement.get("error") or "Worker rejected native control action",
                                    headers=_PRIVATE_HEADERS)

            stored = store.get(request_id, owner) if store is not None else None
            if not isinstance(stored, dict) or stored.get("revision") != revision:
                raise HTTPException(status_code=409, detail="native snapshot changed during interaction; reload the conversation",
                                    headers=_PRIVATE_HEADERS)
            recaptured = acknowledgement.get("recapture_status") == "verified"
            image_manifest = None
            if canvas_refresh and acknowledgement.get("recapture_status") == "unchanged":
                return JSONResponse({"ok":True,"revision":revision,"persisted":True,"unchanged":True},
                                    headers=_PRIVATE_HEADERS)
            if canvas_refresh and not recaptured:
                raise HTTPException(status_code=409, detail="fresh canvas pixels unavailable", headers=_PRIVATE_HEADERS)
            if recaptured:
                try:
                    raw = acknowledgement.get("snapshot")
                    media = acknowledgement.get("media",[])
                    if (len(json.dumps(raw,ensure_ascii=False).encode("utf-8"))>6*1024*1024
                            or len(json.dumps(media,ensure_ascii=False).encode("utf-8"))>MAX_INTERACTION_MEDIA_JSON):
                        raise ValueError("interaction snapshot is too large")
                    updated = validate_native_snapshot(raw)
                    if updated["revision"] != revision + 1:
                        raise ValueError("interaction snapshot revision mismatch")
                    if canvas_refresh and canvas_count(updated["root"]) != canvas_count(stored["root"]):
                        raise ValueError("canvas refresh lost a verified raster")
                    # Validate every current image slot against exact archived
                    # originals, and archive newly observed bytes first. Never
                    # remap by ordinal, dimensions or an upstream source URL.
                    def has_images(root):
                        stack=[root]
                        while stack:
                            node=stack.pop()
                            if node.get("tag")=="img":
                                return True
                            stack.extend(node.get("children") or [])
                        return False
                    if media or has_images(stored["root"]) or has_images(updated["root"]):
                        image_manifest = await asyncio.to_thread(
                            archive_interaction_images,request.app.state.media_archive,
                            owner,request_id,updated,media)
                except (ValueError, TypeError, KeyError, OSError, AttributeError):
                    raise HTTPException(status_code=409, detail="Worker action applied but recaptured DOM could not be validated",
                                        headers=_PRIVATE_HEADERS) from None
            else:
                updated = copy.deepcopy(stored)
                apply_native_interaction(updated, interaction_id, action, value)
                updated["revision"] = revision + 1
            if not store.publish(request_id, owner, updated):
                raise HTTPException(status_code=409, detail="native interaction state could not be committed",
                                    headers=_PRIVATE_HEADERS)
            persisted = bool(store.persist(request_id, owner))
            if persisted:
                try:
                    # Retain the original terminal evidence rather than rewriting
                    # Worker completion diagnostics with an interactive revision.
                    previous = row.get("native_interaction_proof")
                    base = revision
                    if (isinstance(previous, dict)
                            and previous.get("revision") == revision
                            and previous.get("sha256") == native_interaction_digest(stored)
                            and type(previous.get("base_revision")) is int
                            and 1 <= previous["base_revision"] < revision):
                        base = previous["base_revision"]
                        if not recaptured and isinstance(previous.get("image_manifest"),list):
                            image_manifest = previous["image_manifest"]
                    await request.app.state.telemetry.update(request_id, {
                        "native_interaction_proof": {
                            "base_revision": base, "revision": revision + 1,
                            "sha256": native_interaction_digest(updated),
                            "recaptured": recaptured,
                            **({"image_manifest":image_manifest} if image_manifest is not None else {}),
                        }
                    })
                except (KeyError, ValueError, OSError):
                    persisted = False
            return JSONResponse({
                "ok": True,
                "revision": revision + 1,
                "persisted": persisted,
                **({"recaptured": recaptured} if acknowledgement.get("recapture_status") else {}),
                **({"warning": "interaction applied but durable snapshot persistence is pending"} if not persisted else
                   {"warning": "interaction applied; full DOM recapture unavailable"}
                   if acknowledgement.get("recapture_status") == "unavailable" else {}),
            }, headers={**_PRIVATE_HEADERS, "X-Content-Type-Options": "nosniff"})

    @app.get("/api/user/chat/requests/{request_id}/native-content/events")
    async def user_chat_native_content_events(request_id: str, request: Request) -> StreamingResponse:
        accounts, user, owner = await owned_request(request_id, request)
        telemetry = request.app.state.telemetry
        initial_row = await asyncio.to_thread(telemetry.get_archived, request_id) or {}
        loader = request.app.state.native_response_snapshot

        async def changes():
            last = None
            for tick in range(3600):
                try:
                    if tick and tick % 40 == 0:
                        refreshed = accounts.authenticate(request.cookies.get(USER_SESSION_COOKIE))
                        if not refreshed or str(refreshed.get("user_id") or "") != str(user["user_id"]):
                            return
                        if not accounts.owns_key(str(user["user_id"]), owner):
                            return
                    current = await loader(
                        request_id, owner, watch_pending_archive=True,
                        preserve_native_tree=True,
                    )
                    current = _web_chat_native_snapshot_same_origin(current)
                    pending_archive_pollable = bool(
                        current and current.pop("_pending_archive_pollable", False))
                    signature = (
                        native_delivery_fingerprint(current),
                        current.get("finality") if current else None,
                    )
                    if current and signature[0] is not None and signature != last:
                        last = signature
                        yield "event: native.snapshot\n" + "data: " + json.dumps(
                            current, ensure_ascii=False, separators=(",", ":")
                        ) + "\n\n"
                    row = telemetry.get(request_id) or initial_row
                    status = str(row.get("status") or "").lower()
                    if status in _NATIVE_TERMINAL:
                        if not (status == "completed" and pending_archive_pollable and tick < 720):
                            terminal = {}
                            if status == "error" and last and last[1] == "live-provisional":
                                # This signal only preserves an already delivered preview
                                # in this session; never serve a failed snapshot as final.
                                refreshed = accounts.authenticate(request.cookies.get(USER_SESSION_COOKIE))
                                if (str(row.get("api_key_id") or "") != owner
                                        or not refreshed
                                        or str(refreshed.get("user_id") or "") != str(user["user_id"])
                                        or not accounts.owns_key(str(user["user_id"]), owner)):
                                    return
                                terminal["interrupted_preview"] = True
                            yield "event: native.end\ndata: " + json.dumps(
                                terminal, separators=(",", ":"),
                            ) + "\n\n"
                            return
                except (ValueError, OSError):
                    return
                if tick % 40 == 0:
                    yield ": native keepalive\n\n"
                await asyncio.sleep(0.25)

        return StreamingResponse(changes(), media_type="text/event-stream", headers={
            **_PRIVATE_HEADERS,
            "X-Accel-Buffering": "no",
            "X-Content-Type-Options": "nosniff",
        })

    assets = {
        "/assets/chat2api-chat-renderer-v2.js": ("chat_renderer_v2.js", "application/javascript"),
        "/assets/chat2api-chat-native-renderer-v1.js": ("chat_native_renderer_v1.js", "application/javascript"),
        "/assets/chat2api-chat-stream-recovery-v1.js": ("chat_stream_recovery_v1.js", "application/javascript"),
        "/assets/chat2api-chat-voice-client-v1.js": ("chat_voice_client_v1.js", "application/javascript"),
        "/assets/katex/0.19.1/katex.min.js": (
            "vendor/katex/katex.min.js", "application/javascript",
            "public, max-age=31536000, immutable",
        ),
        "/assets/katex/0.19.1/katex.min.css": (
            "vendor/katex/katex.min.css", "text/css",
            "public, max-age=31536000, immutable",
        ),
    }
    for route_path, spec in assets.items():
        filename, media_type = spec[:2]
        cache_control = spec[2] if len(spec) > 2 else "no-store"
        asset_path = Path(__file__).parent / filename
        if not asset_path.is_file():
            if route_path.startswith("/assets/katex/"):
                # Source checkouts may omit generated vendor files; rendering
                # fails closed to the text fallback. Production Docker images
                # always package the pinned local distribution.
                continue
            raise RuntimeError("Required Web Chat asset is missing: " + filename)
        app.add_api_route(
            route_path, _asset_handler(asset_path, media_type, cache_control),
            methods=["GET"], include_in_schema=False,
        )

    @app.get("/assets/katex/0.19.1/fonts/{font_name}", include_in_schema=False)
    async def serve_katex_font(font_name: str) -> Response:
        if not _KATEX_FONT_RE.fullmatch(font_name):
            raise HTTPException(status_code=404, detail="font not found")
        asset_path = Path(__file__).parent / "vendor" / "katex" / "fonts" / font_name
        if not asset_path.is_file():
            raise HTTPException(status_code=404, detail="font not found")
        suffix = asset_path.suffix.lower()
        media_type = {
            ".woff2": "font/woff2",
            ".woff": "font/woff",
            ".ttf": "font/ttf",
        }[suffix]
        return Response(
            asset_path.read_bytes(),
            media_type=media_type,
            headers={
                "Cache-Control": "public, max-age=31536000, immutable",
                "X-Content-Type-Options": "nosniff",
                "Cross-Origin-Resource-Policy": "same-origin",
                "Referrer-Policy": "no-referrer",
            },
        )

    @app.middleware("http")
    async def web_chat_private_cache_boundary(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path.startswith(("/api/user/video/", "/api/user/chat/dot", "/chat/dot", "/api/user/chat/completions", "/api/user/chat/conversations", "/api/user/chat/requests/", "/api/user/chat/files/", "/api/user/chat/generated-files/", "/api/user/chat/library", "/api/user/files/")):
            response.headers["Cache-Control"] = "private, no-store"
            vary_values = [value.strip() for value in response.headers.get("Vary", "").split(",") if value.strip()]
            if not any(value.lower() == "cookie" for value in vary_values):
                vary_values.append("Cookie")
            response.headers["Vary"] = ", ".join(vary_values)
        return response
    app.state.web_chat_features_v1_installed = True
    app.state.web_chat_integration_version = 1
    return app
