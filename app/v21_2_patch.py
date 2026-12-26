from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response


PATCH_VERSION = "0.21.2"


async def _response_bytes(response) -> bytes:
    body = getattr(response, "body", None)
    if body is not None:
        return bytes(body)
    chunks: list[bytes] = []
    iterator = getattr(response, "body_iterator", None)
    if iterator is not None:
        async for chunk in iterator:
            chunks.append(chunk.encode() if isinstance(chunk, str) else bytes(chunk))
    return b"".join(chunks)


def _pass_canonical_overview(request: Request, response) -> bool:
    """Repeat the legacy header normalization without re-encoding canonical JSON."""
    if not (
        request.method == "GET"
        and request.url.path == "/api/admin/overview"
        and response.status_code == 200
        and response.headers.get("content-type") == "application/json"
        and response.headers.get("cache-control") == "no-store"
        and response.headers.get("content-length") is not None
        and getattr(request.state, "_v211_canonical_overview", False) is True
    ):
        return False
    # Match the original JSONResponse header construction, including duplicate
    # case-normalized header entries, without changing already serialized bytes.
    # The previous v21.1 layer supplied the exact body length.
    headers = {
        key: value
        for key, value in response.headers.items()
        if key.lower() not in {"content-length", "content-type"}
    }
    headers["Cache-Control"] = "no-store"
    headers["content-length"] = response.headers["content-length"]
    headers["content-type"] = response.headers["content-type"]
    response.raw_headers[:] = [
        (key.lower().encode("latin-1"), value.encode("latin-1"))
        for key, value in headers.items()
    ]
    return True


def install_v21_2_patch(app: FastAPI) -> FastAPI:
    app.version = PATCH_VERSION

    @app.middleware("http")
    async def v21_2_console_freeze_hotfix(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        content_type = response.headers.get("content-type", "")

        if _pass_canonical_overview(request, response):
            return response

        if "application/json" in content_type and (
            path in {"/", "/healthz", "/api/admin/overview", "/api/admin/concurrency"}
            or path.startswith("/api/admin/")
        ):
            raw = await _response_bytes(response)
            try:
                payload: Any = json.loads(raw.decode("utf-8"))
            except Exception:
                return Response(raw, status_code=response.status_code, media_type="application/json")
            # Historical v21.2 owns only compatibility behavior. Runtime
            # identity belongs to runtime_contract and is not rewritten here.
            headers = {
                key: value
                for key, value in response.headers.items()
                if key.lower() not in {"content-length", "content-type"}
            }
            headers["Cache-Control"] = "no-store"
            return JSONResponse(payload, status_code=response.status_code, headers=headers)

        return response

    return app
