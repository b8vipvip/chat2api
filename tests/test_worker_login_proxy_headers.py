from __future__ import annotations

import asyncio
from pathlib import Path

from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware


def _scope(scheme: str, peer: str) -> dict:
    return {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "scheme": scheme,
        "server": ("chat2api", 8765),
        "client": (peer, 43120),
        "path": "/ws/extensions/test",
        "raw_path": b"/ws/extensions/test",
        "query_string": b"",
        "headers": [(b"x-forwarded-proto", b"https")],
        "subprotocols": [],
        "extensions": {},
    }


def test_docker_nginx_gateway_forwarded_https_becomes_wss() -> None:
    captured: list[dict] = []

    async def app(scope, receive, send) -> None:
        captured.append(dict(scope))

    middleware = ProxyHeadersMiddleware(
        app,
        trusted_hosts="127.0.0.1,::1,172.19.0.1",
    )
    scope = _scope("ws", "172.19.0.1")
    asyncio.run(middleware(scope, None, None))
    assert captured[0]["scheme"] == "wss"


def test_untrusted_container_cannot_spoof_forwarded_https() -> None:
    captured: list[dict] = []

    async def app(scope, receive, send) -> None:
        captured.append(dict(scope))

    middleware = ProxyHeadersMiddleware(
        app,
        trusted_hosts="127.0.0.1,::1,172.19.0.1",
    )
    scope = _scope("ws", "172.19.0.2")
    asyncio.run(middleware(scope, None, None))
    assert captured[0]["scheme"] == "ws"


def test_production_dockerfile_trusts_only_configured_proxy_addresses() -> None:
    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    assert "--proxy-headers" in dockerfile
    assert "--forwarded-allow-ips=${CHAT2API_FORWARDED_ALLOW_IPS:-127.0.0.1,::1,172.19.0.1}" in dockerfile
    assert "--forwarded-allow-ips=*" not in dockerfile
