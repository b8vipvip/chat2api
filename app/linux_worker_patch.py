from __future__ import annotations

import asyncio
import secrets
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response

from .admin_auth import SESSION_COOKIE
from .linux_worker_login_sessions import LOGIN_SESSION_IDLE_SECONDS, LoginSessionStore
from .linux_workers import ALLOWED_COMMANDS, LinuxWorkerStore


PATCH_VERSION = "0.22.8"
PROXY_SCHEMES = frozenset({"vless", "vmess", "trojan", "ss"})
MAX_PROXY_LINK_LENGTH = 16384
LOGIN_TICKET_HEADER = "x-chat2api-login-ticket"
PROXY_LOGIN_REQUIRED = "请先配置并通过 Worker 代理测试，代理验证成功后才能打开 ChatGPT 登录窗口"
PROXY_ERROR_LABELS = {
    "proxy_not_configured": "尚未配置代理节点",
    "xray_not_running": "Xray 服务未运行",
    "proxy_test_command_failed": "Worker 无法执行代理测试",
    "proxy_connectivity_test_failed": "代理无法访问 ChatGPT",
    "proxy_helper_not_authorized": "Worker sudo 权限未授权代理 helper",
    "proxy_helper_privilege_blocked": "Worker systemd 权限策略阻止了代理 helper 提权",
    "proxy_helper_missing": "代理 helper 未安装",
    "proxy_helper_permission_denied": "代理 helper 无执行权限",
    "proxy_helper_launch_failed": "代理 helper 无法启动",
    "proxy_helper_failed": "代理 helper 执行失败",
    "proxy_apply_timeout": "代理应用超时",
    "xray_binary_missing": "Xray 可执行文件不存在",
    "xray_config_test_failed": "Xray 配置校验失败",
    "xray_restart_failed": "Xray 重启失败",
    "xray_restart_failed_rollback_failed": "Xray 重启失败且回滚失败",
    "proxy_listener_not_ready": "本地 SOCKS 监听未就绪",
    "proxy_listener_not_ready_rollback_failed": "本地 SOCKS 未就绪且回滚失败",
    "proxy_connectivity_test_failed_rollback_failed": "代理无法访问 ChatGPT 且回滚失败",
    "proxy_helper_failed": "代理 helper 执行失败",
}


def _proxy_error_text(result: dict[str, Any], fallback: str = "代理操作失败") -> str:
    code = str(result.get("error") or "")[:120]
    label = PROXY_ERROR_LABELS.get(code, code or fallback)
    stage = str(result.get("stage") or "")[:80]
    exit_code = result.get("helper_exit_code")
    parts = [label]
    if stage:
        parts.append(f"阶段 {stage}")
    if isinstance(exit_code, int) and exit_code:
        parts.append(f"exit={exit_code}")
    if result.get("rolled_back"):
        parts.append("已自动回滚")
    return " · ".join(parts)


def _worker_has_configured_proxy(worker: dict[str, Any]) -> bool:
    if str(worker.get("proxy_status") or "").lower() != "connected":
        return False
    metadata = worker.get("metadata") if isinstance(worker.get("metadata"), dict) else {}
    summary = metadata.get("proxy_summary") if isinstance(metadata.get("proxy_summary"), dict) else {}
    return str(summary.get("protocol") or "").lower() in PROXY_SCHEMES


def install_linux_worker_patch(app: FastAPI) -> FastAPI:
    if getattr(app.state, "linux_worker_control_plane_installed", False):
        return app
    store = LinuxWorkerStore(app.state.settings.data_dir)
    login_sessions = LoginSessionStore()
    app.state.linux_workers = store
    app.state.worker_sockets = {}
    app.state.worker_command_waiters = {}
    app.state.worker_login_sessions = login_sessions
    app.state.linux_worker_control_plane_installed = True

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

    def require_login_ticket(worker_id: str, request: Request, *, touch: bool = True) -> str:
        ticket = str(request.headers.get(LOGIN_TICKET_HEADER) or "")
        if not ticket:
            raise HTTPException(403, "Remote login session ticket required")
        try:
            login_sessions.require(worker_id, ticket, touch=touch)
        except KeyError as exc:
            raise HTTPException(403, "Remote login session expired or invalid") from exc
        return ticket

    async def send_worker_command(
        worker_id: str,
        command: str,
        arguments: dict[str, Any],
        *,
        wait: bool,
        timeout: float = 75.0,
    ) -> dict[str, Any]:
        if command not in ALLOWED_COMMANDS:
            raise HTTPException(400, "Command is not in the worker allowlist")
        worker = worker_exists(worker_id)
        metadata = worker.get("metadata") if isinstance(worker.get("metadata"), dict) else {}
        controller_id = str(metadata.get("controller_worker_id") or worker_id)
        socket = app.state.worker_sockets.get(controller_id)
        if not socket:
            raise HTTPException(409, "Worker device controller is offline")
        request_id = "cmd_" + uuid.uuid4().hex
        payload = {"type": "command", "request_id": request_id, "command": command, "arguments": arguments, "target_worker_id": worker_id}
        if not wait:
            await socket.send_json(payload)
            return {"accepted": True, "request_id": request_id}

        future = asyncio.get_running_loop().create_future()
        app.state.worker_command_waiters[request_id] = (controller_id, future)
        try:
            await socket.send_json(payload)
            try:
                result = await asyncio.wait_for(future, timeout=timeout)
            except asyncio.TimeoutError as exc:
                raise HTTPException(504, "Worker command timed out") from exc
            if not isinstance(result, dict):
                raise HTTPException(502, "Worker returned an invalid command result")
            return {"accepted": True, "request_id": request_id, "result": result}
        finally:
            app.state.worker_command_waiters.pop(request_id, None)

    # Later, narrowly-scoped patches (for example the diagnostics download
    # endpoint) reuse the authenticated command transport instead of duplicating
    # websocket correlation and timeout handling.
    app.state.send_linux_worker_command = send_worker_command

    @app.post("/api/admin/linux-workers/enrollments")
    async def create_enrollment(request: Request) -> dict[str, Any]:
        admin(request)
        body = await request.json()
        enrollment = store.create_enrollment(body.get("name", "Linux Worker"), int(body.get("ttl_minutes", 30)))
        server = app.state.settings.resolved_public_url(str(request.base_url))
        enrollment["install_command"] = f"curl -fsSL {server}/bootstrap/linux-worker.sh | sudo bash -s -- --server {server} --enroll-code {enrollment['code']}"
        return enrollment

    @app.get("/api/admin/linux-workers")
    async def list_workers(request: Request) -> dict[str, Any]:
        admin(request)
        return {"data": store.list_public(), "version": PATCH_VERSION}

    @app.delete("/api/admin/linux-workers/{worker_id}")
    async def revoke_worker(worker_id: str, request: Request) -> dict[str, bool]:
        admin(request)
        worker = store.data.get("workers", {}).get(worker_id)
        if not worker:
            raise HTTPException(404, "Worker not found")
        meta = worker.get("metadata") or {}
        if (meta.get("worker_scoped") or meta.get("controller_only")) and not meta.get("controller_worker_id"):
            raise HTTPException(409, "请从设备列表删除总控 Agent")

        if meta.get("worker_scoped"):
            device_id = str(meta.get("device_id_v124") or "")
            authorizations = getattr(app.state, "worker_authorizations", None)
            locks = getattr(authorizations, "locks", None)
            if not device_id or not isinstance(locks, dict):
                raise HTTPException(503, "设备 Worker 并发锁尚未就绪，拒绝删除")
            async with locks.setdefault(device_id, asyncio.Lock()):
                # Re-read under the same device lock used by reservation/provisioning.
                worker = store.data.get("workers", {}).get(worker_id)
                if not worker:
                    raise HTTPException(404, "Worker not found")
                meta = worker.get("metadata") or {}
                controller_id = str(meta.get("controller_worker_id") or "")
                current_device_id = str(meta.get("device_id_v124") or "")
                install = authorizations.installs.get(device_id) if authorizations else None
                uninstall_state = (install or {}).get("metadata", {}).get("uninstall_state")
                if uninstall_state in {"scheduling", "scheduled", "schedule_unknown", "completed"}:
                    raise HTTPException(409, "设备正在卸载，暂时不能单独删除 Worker")
                try:
                    slot = int(meta.get("worker_slot") or 0)
                except (TypeError, ValueError):
                    raise HTTPException(409, "Worker Slot 身份信息无效，拒绝删除")
                if current_device_id != device_id or not controller_id or not (2 <= slot <= 32):
                    raise HTTPException(409, "Worker 缺少有效设备总控或 Slot 关联，拒绝仅删除中心端记录")
                controller = store.data.get("workers", {}).get(controller_id)
                controller_meta = (controller or {}).get("metadata") or {}
                if (not controller or str(controller_meta.get("device_id_v124") or "") != device_id
                        or not app.state.worker_sockets.get(controller_id)):
                    raise HTTPException(409, "同一设备的总控 Agent 离线，暂不能安全卸载主机端 Worker；请恢复连接后重试")
                from .linux_worker_device_authority_v124_patch import _merge_worker_metadata

                previous_provision_state = str(meta.get("provision_state") or "provisioned")
                previous_provision_stage = str(meta.get("provision_stage") or "")
                # Block the heartbeat-driven provisioning loop before sending
                # teardown. A provision task may already be outside prepare()'s
                # device lock while waiting for its Agent acknowledgement.
                _merge_worker_metadata(store, worker_id, {
                    "provision_state": "deprovisioning",
                    "provision_stage": "deprovisioning",
                    "provision_stage_updated_at": time.time(),
                })
                pending_task = getattr(authorizations, "tasks", {}).get(controller_id)
                if pending_task and pending_task is not asyncio.current_task():
                    pending_task.cancel()
                    try:
                        await pending_task
                    except asyncio.CancelledError:
                        pass
                    except Exception:
                        logger.exception("Worker provision task failed while being cancelled worker_id=%s", worker_id)
                try:
                    reply = await send_worker_command(
                        controller_id, "remove_worker_slot",
                        {"worker_id": worker_id, "worker_slot": slot},
                        wait=True, timeout=150,
                    )
                except HTTPException as exc:
                    # A timeout is ambiguous: the host may already have removed
                    # the profile but its ACK was lost. Keep deprovisioning so
                    # the heartbeat loop cannot recreate the deleted Slot.
                    if exc.status_code != 504:
                        _merge_worker_metadata(store, worker_id, {
                            "provision_state": previous_provision_state,
                            "provision_stage": previous_provision_stage,
                            "provision_stage_updated_at": time.time(),
                        })
                    raise
                except Exception as exc:
                    _merge_worker_metadata(store, worker_id, {
                        "provision_state": previous_provision_state,
                        "provision_stage": previous_provision_stage,
                        "provision_stage_updated_at": time.time(),
                    })
                    logger.exception("Linux Worker host deprovision failed worker_id=%s", worker_id)
                    raise HTTPException(502, "Linux 主机端 Worker 卸载失败，中心端授权未撤销") from exc
                result = reply.get("result") if isinstance(reply, dict) else None
                if not isinstance(result, dict):
                    # The controller may have completed teardown but returned
                    # an unparseable acknowledgement. Fail closed and leave the
                    # child out of the provisioning queue for an idempotent retry.
                    raise HTTPException(502, "Linux 主机端 Worker 清理结果无法确认；授权保持不变，请重试删除")
                if result.get("ok") is not True and result.get("error") == "worker_slot_owned_by_another_identity":
                    previous_id = str(result.get("worker_id") or "")
                    previous_worker = store.data.get("workers", {}).get(previous_id)
                    previous_meta = (previous_worker or {}).get("metadata") or {}
                    orphan_allowed = not previous_worker
                    if previous_worker:
                        try:
                            previous_slot = int(previous_meta.get("worker_slot") or 0)
                        except (TypeError, ValueError):
                            previous_slot = 0
                        orphan_allowed = bool(
                            previous_worker.get("revoked_at")
                            and str(previous_meta.get("device_id_v124") or "") == device_id
                            and str(previous_meta.get("controller_worker_id") or "") == controller_id
                            and previous_slot == slot
                            and not app.state.worker_sockets.get(previous_id)
                        )
                    clients = getattr(app.state.registry, "clients", {})
                    if any(
                        isinstance(getattr(client, "metadata", None), dict)
                        and str(client.metadata.get("linux_worker_id") or "") == previous_id
                        for client in clients.values()
                    ):
                        orphan_allowed = False
                    if previous_id.startswith("wrk_") and orphan_allowed:
                        try:
                            cleanup_reply = await send_worker_command(
                                controller_id, "remove_worker_slot",
                                {"worker_id": worker_id, "worker_slot": slot,
                                 "expected_previous_worker_id": previous_id},
                                wait=True, timeout=150,
                            )
                        except HTTPException:
                            raise
                        except Exception as exc:
                            logger.exception("Linux orphan Worker Slot cleanup failed worker_id=%s previous_worker_id=%s",
                                             worker_id, previous_id)
                            raise HTTPException(502, "旧 Worker 主机环境清理失败，中心端授权保持不变；请导出设备诊断日志后重试") from exc
                        cleanup_result = cleanup_reply.get("result") if isinstance(cleanup_reply, dict) else None
                        if (not isinstance(cleanup_result, dict)
                                or cleanup_result.get("ok") is not True
                                or cleanup_result.get("orphan_owner_removed") is not True
                                or cleanup_result.get("previous_worker_id") != previous_id
                                or cleanup_result.get("worker_id") != worker_id
                                or cleanup_result.get("worker_slot") != slot):
                            detail = str((cleanup_result or {}).get("error") or "orphan_cleanup_unconfirmed") if isinstance(cleanup_result, dict) else "orphan_cleanup_unconfirmed"
                            raise HTTPException(502, "旧 Worker 主机环境未能确认清理：" + detail[:160] + "；中心端授权保持不变")
                        result = cleanup_result
                    else:
                        _merge_worker_metadata(store, worker_id, {
                            "provision_state": previous_provision_state,
                            "provision_stage": previous_provision_stage,
                            "provision_stage_updated_at": time.time(),
                        })
                        raise HTTPException(
                            409,
                            "Slot " + str(slot) + " 仍由另一有效 Worker 身份占用（" + previous_id +
                            "）；服务端无法证明其已失效，因此拒绝停止该 Chrome Profile。请先核对设备身份和诊断日志。",
                        )
                if result.get("ok") is not True:
                    _merge_worker_metadata(store, worker_id, {
                        "provision_state": previous_provision_state,
                        "provision_stage": previous_provision_stage,
                        "provision_stage_updated_at": time.time(),
                    })
                    detail = str(result.get("error") or "host_removal_unconfirmed")
                    raise HTTPException(502, "Linux 主机端 Worker 未完成卸载，中心端授权保持不变：" + detail[:180])

                # Only revoke credentials after the host confirms that the exact
                # Slot services, profile, and local registry identity are gone.
                login_sessions.revoke(worker_id)
                # This is a delete operation, not a soft revoke: remove the
                # exact Worker row and any enrollment index only after the host
                # confirms its Slot/Profile teardown.
                with store._lock:
                    store.data.get("workers", {}).pop(worker_id, None)
                    store.data["enrollments"] = {
                        digest: enrollment
                        for digest, enrollment in store.data.get("enrollments", {}).items()
                        if str(enrollment.get("worker_id") or "") != worker_id
                    }
                    store._save()
                codes = app.state.pairings
                await codes.ensure_loaded()
                item = codes.get((meta.get("worker_pairing") or {}).get("pairing_id"))
                if item and item.device_key == "linux:" + device_id:
                    await codes.delete(item.pairing_id)
                    if item.bound_client_id in app.state.registry.clients:
                        await app.state.registry.delete_client(item.bound_client_id)
                socket = app.state.worker_sockets.pop(worker_id, None)
                if socket:
                    await socket.close(code=4003, reason="Worker deleted")
                return {"deleted": True, "host_removed": True}

        login_sessions.revoke(worker_id)
        store.revoke(worker_id)
        socket = app.state.worker_sockets.pop(worker_id, None)
        if socket:
            await socket.close(code=4003, reason="Worker revoked")
        return {"revoked": True}

    @app.post("/api/admin/linux-workers/{worker_id}/commands")
    async def worker_command(worker_id: str, request: Request) -> dict[str, Any]:
        admin(request)
        body = await request.json()
        command = str(body.get("command") or "")
        arguments = body.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise HTTPException(400, "Command arguments must be an object")
        return await send_worker_command(
            worker_id,
            command,
            dict(arguments),
            wait=bool(body.get("wait")),
            timeout=min(max(float(body.get("timeout_seconds") or 75), 1), 120),
        )

    @app.post("/api/admin/linux-workers/{worker_id}/proxy")
    async def apply_worker_proxy(worker_id: str, request: Request) -> dict[str, Any]:
        admin(request)
        body = await request.json()
        share_link = str(body.get("share_link") or "").strip()
        if not share_link or len(share_link) > MAX_PROXY_LINK_LENGTH or "\n" in share_link or "\r" in share_link:
            raise HTTPException(400, "Proxy share link is empty, too long, or not a single line")
        scheme = share_link.split(":", 1)[0].lower()
        if scheme not in PROXY_SCHEMES:
            raise HTTPException(400, "Supported proxy links: VLESS, VMess, Trojan, Shadowsocks")
        command = await send_worker_command(
            worker_id,
            "apply_proxy_config",
            {"share_link": share_link},
            wait=True,
            timeout=90,
        )
        result = command["result"]
        if not result.get("ok"):
            raise HTTPException(422, f"代理应用失败：{_proxy_error_text(result)}")
        summary = result.get("proxy") if isinstance(result.get("proxy"), dict) else {}
        worker = store.record_proxy_success(worker_id, summary)
        return {
            "applied": True,
            "proxy": worker.get("metadata", {}).get("proxy_summary", {}),
            "test": result.get("test") if isinstance(result.get("test"), dict) else {},
        }

    @app.post("/api/admin/linux-workers/{worker_id}/proxy/test")
    async def test_worker_proxy(worker_id: str, request: Request) -> dict[str, Any]:
        admin(request)
        command = await send_worker_command(worker_id, "test_proxy", {}, wait=True, timeout=35)
        result = command["result"]
        return {
            "ok": bool(result.get("ok")),
            "http_status": str(result.get("http_status") or "")[:8],
            "error": None if result.get("ok") else _proxy_error_text(result, "代理测试失败"),
        }

    @app.post("/api/admin/linux-workers/{worker_id}/login-session")
    async def open_worker_login_session(worker_id: str, request: Request) -> dict[str, Any]:
        admin(request)
        worker = worker_exists(worker_id)
        # Remote viewing must neither navigate Chrome to /auth/login nor
        # require a proxy test; the existing Xvfb screen is the target.
        try:
            body = await request.json()
        except ValueError:
            body = {}
        mode = str(body.get("mode") or "login") if isinstance(body, dict) else "login"
        if mode not in {"login", "remote"}:
            raise HTTPException(400, "Unsupported remote session mode")
        if mode == "remote":
            command = await send_worker_command(worker_id, "open_remote_session", {}, wait=True, timeout=15)
            result = command["result"]
            if not result.get("ok"):
                raise HTTPException(422, f"Remote screen could not start: {str(result.get('error') or 'open_failed')[:120]}")
            ticket = login_sessions.issue(worker_id)
            login_sessions.require(worker_id, ticket, touch=False).mode = "remote"
            return {
                "opened": True, "mode": "remote", "ticket": ticket,
                "idle_timeout_seconds": LOGIN_SESSION_IDLE_SECONDS,
                "source_width": int(result.get("source_width") or 1920),
                "source_height": int(result.get("source_height") or 1080),
            }
        if not _worker_has_configured_proxy(worker):
            raise HTTPException(409, PROXY_LOGIN_REQUIRED)

        proxy_command = await send_worker_command(worker_id, "test_proxy", {}, wait=True, timeout=35)
        proxy_result = proxy_command["result"]
        if not proxy_result.get("ok"):
            raise HTTPException(422, f"{PROXY_LOGIN_REQUIRED}：{_proxy_error_text(proxy_result, '代理测试失败')}")

        command = await send_worker_command(
            worker_id,
            "open_login_session",
            {"proxy_prevalidated": True},
            wait=True,
            timeout=15,
        )
        result = command["result"]
        if not result.get("ok"):
            proxy_detail = result.get("proxy") if isinstance(result.get("proxy"), dict) else {}
            if str(result.get("error") or "") == "proxy_required_for_login":
                raise HTTPException(422, f"{PROXY_LOGIN_REQUIRED}：{_proxy_error_text(proxy_detail, '代理测试失败')}")
            raise HTTPException(422, f"Remote login could not start: {str(result.get('error') or 'open_failed')[:120]}")
        ticket = login_sessions.issue(worker_id)
        return {
            "opened": True,
            "ticket": ticket,
            "proxy_verified": True,
            "proxy_http_status": str(proxy_result.get("http_status") or "")[:8],
            "idle_timeout_seconds": LOGIN_SESSION_IDLE_SECONDS,
            "source_width": int(result.get("source_width") or 1920),
            "source_height": int(result.get("source_height") or 1080),
        }

    @app.get("/api/admin/linux-workers/{worker_id}/login-session/frame")
    async def worker_login_frame(worker_id: str, request: Request) -> dict[str, Any]:
        admin(request)
        ticket = require_login_ticket(worker_id, request)
        worker = worker_exists(worker_id)
        if str(worker.get("chatgpt_status") or "").lower() in {"ready", "logged_in", "authenticated"}:
            login_sessions.revoke(worker_id, ticket)
            await send_worker_command(worker_id, "close_login_session", {}, wait=False)
            return {"ok": True, "complete": True, "chatgpt_status": worker.get("chatgpt_status")}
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
        }

    @app.post("/api/admin/linux-workers/{worker_id}/login-session/input")
    async def worker_login_input(worker_id: str, request: Request) -> dict[str, Any]:
        admin(request)
        require_login_ticket(worker_id, request)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "Remote input payload must be an object")
        kind = str(body.get("kind") or "")
        if kind not in {"mouse", "key"}:
            raise HTTPException(400, "Unsupported remote input kind")
        if kind == "key":
            body = {
                "kind": "key",
                "key": str(body.get("key") or "")[:32],
                "modifiers": [str(item)[:16] for item in list(body.get("modifiers") or [])[:4]],
            }
        else:
            body = {
                "kind": "mouse",
                "action": str(body.get("action") or "click")[:32],
                "x": body.get("x"),
                "y": body.get("y"),
                "button": body.get("button"),
                "delta": body.get("delta"),
            }
        command = await send_worker_command(worker_id, "login_session_input", body, wait=True, timeout=8)
        result = command["result"]
        if not result.get("ok"):
            raise HTTPException(422, f"Remote input failed: {str(result.get('error') or 'input_failed')[:120]}")
        return {"ok": True}

    @app.delete("/api/admin/linux-workers/{worker_id}/login-session")
    async def close_worker_login_session(worker_id: str, request: Request) -> dict[str, bool]:
        admin(request)
        ticket = require_login_ticket(worker_id, request, touch=False)
        login_sessions.revoke(worker_id, ticket)
        try:
            await send_worker_command(worker_id, "close_login_session", {}, wait=False)
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
        return {"closed": True}

    @app.post("/api/workers/enroll")
    async def enroll_worker(request: Request) -> dict[str, str]:
        body = await request.json()
        try:
            credentials = store.enroll(body.get("enroll_code", ""), body)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        base = app.state.settings.resolved_public_url(str(request.base_url))
        ws = ("wss://" if base.startswith("https://") else "ws://") + base.split("://", 1)[-1]
        return {**credentials, "websocket_url": ws.rstrip("/") + "/api/workers/connect"}

    @app.websocket("/api/workers/connect")
    async def worker_connect(websocket: WebSocket) -> None:
        worker_id = websocket.headers.get("x-worker-id", "")
        token = websocket.headers.get("x-worker-token", "")
        if not store.authenticate(worker_id, token):
            await websocket.close(code=4401)
            return
        await websocket.accept()
        app.state.worker_sockets[worker_id] = websocket
        authorizations = getattr(app.state, "worker_authorizations", None)
        if authorizations:
            authorizations.schedule(worker_id)
        try:
            while True:
                message = await websocket.receive_json()
                message_type = message.get("type")
                if message_type == "heartbeat":
                    await websocket.send_json({"type": "heartbeat.ack", "worker": store.heartbeat(worker_id, message.get("data") or {})})
                    if authorizations and worker_id in authorizations.retry_at:
                        authorizations.schedule(worker_id)
                elif message_type == "worker.heartbeat":
                    child_id = str(message.get("worker_id") or "")
                    child = store.data.get("workers", {}).get(child_id)
                    child_meta = child.get("metadata") if isinstance(child, dict) and isinstance(child.get("metadata"), dict) else {}
                    if child and not child.get("revoked_at") and str(child_meta.get("controller_worker_id") or "") == worker_id:
                        store.heartbeat(child_id, message.get("data") or {})
                elif message_type == "command.result":
                    request_id = str(message.get("request_id") or "")
                    waiter = app.state.worker_command_waiters.get(request_id)
                    if waiter and waiter[0] == worker_id and not waiter[1].done():
                        waiter[1].set_result(message.get("result") or {})
        except WebSocketDisconnect:
            pass
        finally:
            if app.state.worker_sockets.get(worker_id) is websocket:
                app.state.worker_sockets.pop(worker_id, None)
            login_sessions.revoke(worker_id)
            for request_id, waiter in list(app.state.worker_command_waiters.items()):
                if waiter[0] == worker_id and not waiter[1].done():
                    waiter[1].set_result({"ok": False, "error": "worker_disconnected"})

    @app.get("/bootstrap/linux-worker.sh", include_in_schema=False)
    async def bootstrap_script() -> Response:
        return Response(Path(__file__).parents[1].joinpath("scripts/bootstrap_linux_worker.sh").read_text(), media_type="text/x-shellscript", headers={"Cache-Control": "public, max-age=300"})

    return app
