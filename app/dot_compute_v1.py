"""Opt-in client for the operator-owned, isolated Dot runner.

No Docker socket, shell, host paths, browser credentials or arbitrary runtime
configuration are accepted from users. The runner is separately installed.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat

from fastapi import HTTPException
from fastapi.responses import JSONResponse

MAX_REPLY = 65536
MAX_WORKSPACE_REPLY = 40 * 1024 * 1024
COMPUTE_CANCEL_ACK_TIMEOUT_SECONDS = 20


def compute_binding(provider: str, *, allow_cleanup: bool = False) -> str | None:
    if provider not in {"browser", "code", "browser_session", "desktop_session"}:
        return None
    path = os.environ.get("CHAT2API_DOT_COMPUTE_SOCKET", "")
    revision = os.environ.get("CHAT2API_DOT_COMPUTE_REVISION", "")
    enabled = os.environ.get("CHAT2API_DOT_COMPUTE_PROVIDERS", "").split(",")
    # Task deletion must remain available after a provider is disabled so
    # durable cleanup tombstones can close runner state and erase checkpoints.
    # The caller may bypass only the provider enable-list; socket and revision
    # identity checks remain mandatory.
    cleanup_allowed = allow_cleanup and provider in {"browser_session", "desktop_session"}
    if not path.startswith("/") or not revision or (provider not in enabled and not cleanup_allowed):
        return None
    try:
        if not stat.S_ISSOCK(os.lstat(path).st_mode):
            return None
    except OSError:
        return None
    return "compute-v1:" + revision + ":" + provider


async def execute_compute(user, provider, tool, arguments, *, task_id=None, manual=False, visual=False,
                          timeout_seconds=90, max_reply=MAX_REPLY, raw_result=False):
    cleanup = (provider, tool) in {
        ("browser_session", "delete_task_session"),
        ("desktop_session", "delete_task_state"),
    }
    workspace_read=provider=="desktop_session" and tool in {"list_workspace","download_workspace_file"}
    if (type(max_reply) is not int or not MAX_REPLY <= max_reply <= MAX_WORKSPACE_REPLY
            or type(raw_result) is not bool
            or ((max_reply>MAX_REPLY or raw_result) and not workspace_read)):
        raise HTTPException(500, "Invalid compute response policy")
    if not compute_binding(provider, allow_cleanup=cleanup):
        raise HTTPException(503, "Dot compute runner disabled")
    allowed = {("browser", "open_url"), ("code", "run_python")} | {("browser_session",name) for name in ("navigate","click","type_text","scroll","observe","frame","press_key","clear_profile","grant_login","restore","delete_task_session")}
    allowed |= {("desktop_session",name) for name in ("start","open_app","observe","frame","close","click","type_text","scroll","press_key","save_workspace","restore_workspace","clear_workspace","delete_task_state","save_close","enable_autosave","disable_autosave","renew_autosave","list_workspace","download_workspace_file")}
    if provider == "desktop_session" and not manual:
        if tool in {"save_workspace","restore_workspace","clear_workspace","delete_task_state","save_close","enable_autosave","disable_autosave","renew_autosave"}:
            raise HTTPException(403,"Workspace checkpoint requires manual takeover")
        if tool in {"click","type_text","scroll","press_key"}:
            if not visual or os.environ.get("CHAT2API_DOT_DESKTOP_VISION_ENABLED")!="1":
                raise HTTPException(403,"Desktop input requires manual takeover or explicit visual authorization")
    if tool == "restore" and (provider != "browser_session" or not manual or arguments):
        raise HTTPException(403, "Browser recovery requires manual approval")
    if (provider, tool) not in allowed:
        raise HTTPException(403, "Unsupported compute tool")
    request = {"provider":provider,"tool":tool,"arguments":arguments}
    if provider in {"browser_session","desktop_session"}:
        if not task_id or not user.get("user_id"):
            raise HTTPException(403, "Missing authenticated session owner")
        request.update(owner=hashlib.sha256(str(user["user_id"]).encode()).hexdigest(),task=str(task_id),manual=bool(manual))
    payload = json.dumps(request,ensure_ascii=False).encode() + b"\n"
    if len(payload) > 16384:
        raise HTTPException(422, "Compute request too large")
    writer = None
    cancel_ack = None
    try:
        async with asyncio.timeout(timeout_seconds):
            reader, writer = await asyncio.open_unix_connection(
                os.environ["CHAT2API_DOT_COMPUTE_SOCKET"], limit=max_reply)
            writer.write(payload)
            await writer.drain()
            reply = await reader.readline()
            if not reply or len(reply) >= max_reply or not reply.endswith(b"\n"):
                raise ValueError("Invalid compute response")
            result = json.loads(reply)
            if not isinstance(result, dict) or type(result.get("ok")) is not bool:
                raise ValueError("Invalid compute response")
            if not result["ok"]:
                status = result.get("status")
                if status == 409 and result.get("cancelled") is True:
                    error = HTTPException(409,"Remote compute cancelled")
                    error.cleanup_confirmed = result.get("cleanup_confirmed") is True
                    raise error
                raise HTTPException(status if status in {403,404,422,429,502,503,504} else 502,
                                    "Isolated compute request failed")
            if not isinstance(result.get("data"), list):
                raise ValueError("Missing compute result")
            if raw_result:
                return result
            return JSONResponse({"data":result["data"],**({"frame":result.get("frame","")} if provider in {"browser_session","desktop_session"} else {})})
    except asyncio.CancelledError as exc:
        cancel_ack = writer is None
        if writer is not None:
            try:
                writer.write(b"cancel\n")
                await writer.drain()
                line = await asyncio.wait_for(reader.readline(),timeout=COMPUTE_CANCEL_ACK_TIMEOUT_SECONDS)
                ack = json.loads(line) if line.endswith(b"\n") else {}
                cancel_ack = ack.get("cancelled") is True and ack.get("cleanup_confirmed") is True
            except Exception:
                cancel_ack = False
        try:
            exc.cleanup_confirmed = cancel_ack
        except Exception:
            pass
        raise
    except (OSError, ValueError, asyncio.TimeoutError) as exc:
        if isinstance(exc, asyncio.TimeoutError):
            error = HTTPException(504,"Isolated compute timed out")
            error.cleanup_confirmed = bool(cancel_ack)
            raise error from exc
        raise HTTPException(502, "Isolated compute runner unavailable") from exc
    finally:
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
