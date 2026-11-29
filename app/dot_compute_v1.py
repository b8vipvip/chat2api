"""Opt-in client for the operator-owned, isolated Dot runner.

No Docker socket, shell, host paths, browser credentials or arbitrary runtime
configuration are accepted from users. The runner is separately installed.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat

from fastapi import HTTPException
from fastapi.responses import JSONResponse

MAX_REPLY = 65536


def compute_binding(provider: str) -> str | None:
    if provider not in {"browser", "code"}:
        return None
    path = os.environ.get("CHAT2API_DOT_COMPUTE_SOCKET", "")
    revision = os.environ.get("CHAT2API_DOT_COMPUTE_REVISION", "")
    enabled = os.environ.get("CHAT2API_DOT_COMPUTE_PROVIDERS", "").split(",")
    if not path.startswith("/") or not revision or provider not in enabled:
        return None
    try:
        if not stat.S_ISSOCK(os.lstat(path).st_mode):
            return None
    except OSError:
        return None
    return "compute-v1:" + revision + ":" + provider


async def execute_compute(user, provider, tool, arguments):
    if not compute_binding(provider):
        raise HTTPException(503, "Dot compute runner disabled")
    allowed = {("browser", "open_url"), ("code", "run_python")}
    if (provider, tool) not in allowed:
        raise HTTPException(403, "Unsupported compute tool")
    payload = json.dumps({"provider":provider,"tool":tool,"arguments":arguments},
                         ensure_ascii=False).encode() + b"\n"
    if len(payload) > 16384:
        raise HTTPException(422, "Compute request too large")
    writer = None
    try:
        async with asyncio.timeout(90):
            reader, writer = await asyncio.open_unix_connection(
                os.environ["CHAT2API_DOT_COMPUTE_SOCKET"], limit=MAX_REPLY)
            writer.write(payload)
            await writer.drain()
            reply = await reader.readline()
            if not reply or len(reply) >= MAX_REPLY or not reply.endswith(b"\n"):
                raise ValueError("Invalid compute response")
            result = json.loads(reply)
            if not isinstance(result, dict) or type(result.get("ok")) is not bool:
                raise ValueError("Invalid compute response")
            if not result["ok"]:
                status = result.get("status")
                raise HTTPException(status if status in {403,422,429,502,503,504} else 502,
                                    "Isolated compute request failed")
            if not isinstance(result.get("data"), list):
                raise ValueError("Missing compute result")
            return JSONResponse({"data":result["data"]})
    except (OSError, ValueError, asyncio.TimeoutError) as exc:
        raise HTTPException(502, "Isolated compute runner unavailable") from exc
    finally:
        if writer is not None:
            writer.close()
