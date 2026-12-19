from __future__ import annotations

from contextvars import ContextVar
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app import v13_patch
from app.model_capability_routing_patch import PATCH_ID, install_model_capability_routing_patch


class Registry:
    def __init__(self, rows: dict[str, tuple[str, list[Any]]]) -> None:
        self.clients = {client_id: SimpleNamespace(metadata={"account_type": account, "chatgpt_login_state": "ready", "chatgpt_login_composer_ready": True}, connection_enabled=True) for client_id, (account, _models) in rows.items()}
        self.models = {client_id: list(models) for client_id, (_account, models) in rows.items()}
        self.sockets = {client_id: object() for client_id in rows}
        self.busy_clients: set[str] = set()
        self.api_key_routes: dict[str, str] = {}
        self.routing_key_context: ContextVar[str | None] = ContextVar("test-routing-key", default="key_test")
        self.remembered: list[tuple[str | None, str]] = []

    def online_client_ids(self) -> list[str]: return list(self.sockets)
    def client_models(self, client_id: str) -> list[Any]: return list(self.models.get(client_id, []))
    def chatgpt_routing_ready(self, client_id: str) -> bool: return True
    def _remember_route(self, key_id: str | None, client_id: str) -> None:
        self.remembered.append((key_id, client_id))
        if key_id: self.api_key_routes[key_id] = client_id
    def resolve_client(self, requested: str | None) -> str:
        if requested:
            if requested not in self.sockets: raise ConnectionError("offline")
            return requested
        key_id = self.routing_key_context.get()
        previous = self.api_key_routes.get(key_id) if key_id else None
        if previous in self.sockets:
            return previous
        target = v13_patch._target_context.get() or {}
        if str(target.get("model") or "") == "gpt-5.5-mini":
            for client_id in self.online_client_ids():
                if self.clients[client_id].metadata.get("account_type") == "free": return client_id
        return self.online_client_ids()[0]


def _app(rows: dict[str, tuple[str, list[Any]]]) -> tuple[FastAPI, Registry]:
    app = FastAPI(); registry = Registry(rows); app.state.registry = registry
    @app.post("/v1/chat/completions")
    @app.post("/api/user/chat/completions")
    async def route(request: Request):
        try:
            payload = await request.json()
            requested = payload.get("client_id") if isinstance(payload, dict) else None
            requested = requested or request.query_params.get("client_id")
            return {"client_id": registry.resolve_client(requested)}
        except (LookupError, ConnectionError) as error:
            return JSONResponse({"error": str(error)}, status_code=503)
    install_model_capability_routing_patch(app)
    return app, registry


def test_paid_model_never_reuses_free_sticky_route() -> None:
    app, registry = _app({"ext_free": ("free", ["gpt-5.5-mini"]), "ext_paid": ("paid", ["gpt-5.6-sol", "gpt-5.5"])})
    registry.api_key_routes["key_test"] = "ext_free"
    with TestClient(app) as client: response = client.post("/v1/chat/completions", json={"model": "gpt-5.6-sol", "messages": [{"role": "user", "content": "hi"}]})
    assert response.status_code == 200 and response.json()["client_id"] == "ext_paid" and registry.api_key_routes["key_test"] == "ext_paid"


def test_paid_model_fails_fast_when_only_free_worker_is_online() -> None:
    app, _ = _app({"ext_free": ("free", ["gpt-5.5-mini"])})
    with TestClient(app) as client: response = client.post("/v1/chat/completions", json={"model": "gpt-5.6-sol", "messages": [{"role": "user", "content": "hi"}]})
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "model_not_available"
    assert response.json()["detail"]["model"] == "gpt-5.6-sol"
    assert "No online Worker advertises requested model gpt-5.6-sol" in response.json()["detail"]["message"]
    assert "ext_free[account=free, models=gpt-5.5-mini]" in response.json()["detail"]["message"]


def test_paid_worker_must_advertise_requested_family_when_catalog_is_present() -> None:
    app, _ = _app({"ext_paid": ("paid", ["gpt-5.5"])})
    with TestClient(app) as client: response = client.post("/v1/chat/completions", json={"model": "gpt-5.6-sol", "messages": [{"role": "user", "content": "hi"}]})
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "model_not_available"
    assert "models=gpt-5.5" in response.json()["detail"]["message"]


def test_explicit_free_worker_is_rejected_for_unadvertised_model() -> None:
    app, _ = _app({"ext_free": ("free", ["gpt-5.5-mini"])})
    with TestClient(app) as client: response = client.post("/v1/chat/completions?client_id=ext_free", json={"model": "gpt-5.6-sol", "messages": [{"role": "user", "content": "hi"}]})
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "worker_model_incompatible"
    assert "not compatible with gpt-5.6-sol" in response.json()["detail"]["message"]


def test_mini_keeps_existing_free_preference_and_context_reaches_base_resolver() -> None:
    app, registry = _app({"ext_paid": ("paid", ["gpt-5.6-sol", "gpt-5.5"]), "ext_free": ("free", ["gpt-5.5-mini"])})
    registry.api_key_routes["key_test"] = "ext_paid"
    with TestClient(app) as client: response = client.post("/v1/chat/completions", json={"model": "gpt-5.5-mini", "messages": [{"role": "user", "content": "hi"}]})
    assert response.status_code == 200 and response.json()["client_id"] == "ext_free" and registry.api_key_routes["key_test"] == "ext_paid"
    assert app.state.model_capability_routing_patch_id == PATCH_ID


def test_unknown_linux_worker_with_structured_gpt55_catalog_routes_mini_vision() -> None:
    app, registry = _app({"ext_linux": ("unknown", [])})
    registry.models["ext_linux"] = [{"id": "gpt-5.5", "label": "GPT-5.5", "capabilities": ["text", "vision", "file-understanding"], "selected": True}]
    with TestClient(app) as client:
        response = client.post("/v1/chat/completions", json={"model": "gpt-5.5-mini", "messages": [{"role": "user", "content": [{"type": "text", "text": "describe"}, {"type": "image_url", "image_url": {"url": "https://example.test/image.png"}}]}]})
    assert response.status_code == 200 and response.json()["client_id"] == "ext_linux"



def test_web_chat_default_ignores_explicit_worker_and_api_key_affinity(monkeypatch) -> None:
    app, registry = _app({
        "ext_windows": ("paid", ["gpt-5.6-sol"]),
        "ext_linux": ("paid", ["gpt-5.6-sol"]),
    })
    registry.api_key_routes["key_test"] = "ext_linux"
    # Idle workers form an unbiased pool, so either healthy worker may win.
    # Control only the final random choice and assert the entire eligible pool,
    # rather than treating a legitimate random selection as a routing bug.
    selections: list[tuple[str, ...]] = []

    def choose(values):
        candidates = tuple(values)
        selections.append(candidates)
        return candidates[0]

    monkeypatch.setattr("app.model_capability_routing_patch.secrets.choice", choose)
    with TestClient(app) as client:
        response = client.post("/api/user/chat/completions", json={
            "model": "default", "client_id": "ext_linux",
            "messages": [{"role": "user", "content": "hello"}],
        })
    assert response.status_code == 200, response.text
    assert response.json()["client_id"] == "ext_windows"
    assert selections == [("ext_windows", "ext_linux")]
    assert registry.api_key_routes["key_test"] == "ext_linux"
    assert registry.remembered == []


def test_web_chat_concrete_model_ignores_api_key_worker_affinity(monkeypatch) -> None:
    app, registry = _app({
        "ext_windows": ("paid", ["gpt-5.6-sol"]),
        "ext_linux": ("paid", ["gpt-5.6-sol"]),
    })
    registry.api_key_routes["key_test"] = "ext_linux"
    monkeypatch.setattr("app.model_capability_routing_patch.secrets.choice", lambda values: values[0])
    with TestClient(app) as client:
        response = client.post("/api/user/chat/completions", json={
            "model": "gpt-5.6-sol", "client_id": "ext_linux",
            "messages": [{"role": "user", "content": "hello"}],
        })
    assert response.status_code == 200, response.text
    assert response.json()["client_id"] == "ext_windows"
    assert registry.api_key_routes["key_test"] == "ext_linux"



def test_web_chat_mode2_plugin_execution_ignores_api_key_worker_affinity(monkeypatch) -> None:
    app, registry = _app({
        "ext_windows": ("paid", ["gpt-5.6-sol"]),
        "ext_linux": ("paid", ["gpt-5.6-sol"]),
    })
    registry.api_key_routes["key_test"] = "ext_linux"
    monkeypatch.setattr("app.model_capability_routing_patch.secrets.choice", lambda values: values[0])

    @app.middleware("http")
    async def mark_plugin_execution(request, call_next):
        request.scope["chat2api_plugin_execution"] = True
        return await call_next(request)

    with TestClient(app) as client:
        response = client.post("/v1/chat/completions", json={
            "model": "gpt-5.6-sol", "client_id": "ext_linux",
            "messages": [{"role": "user", "content": "plan GitHub tool call"}],
        })
    assert response.status_code == 200, response.text
    assert response.json()["client_id"] == "ext_windows"
    assert registry.api_key_routes["key_test"] == "ext_linux"


def test_web_chat_ignores_stale_affinity_when_previously_selected_worker_goes_offline() -> None:
    app, registry = _app({
        "ext_windows": ("paid", ["gpt-5.6-sol"]),
        "ext_linux": ("paid", ["gpt-5.6-sol"]),
    })
    registry.api_key_routes["key_test"] = "ext_linux"
    registry.sockets.pop("ext_linux")

    with TestClient(app) as client:
        response = client.post("/api/user/chat/completions", json={
            "model": "default", "client_id": "ext_linux",
            "messages": [{"role": "user", "content": "hello"}],
        })
    assert response.status_code == 200, response.text
    assert response.json()["client_id"] == "ext_windows"
    assert registry.api_key_routes["key_test"] == "ext_linux"


def test_model_context_middleware_does_not_dispatch_after_incomplete_body_disconnect() -> None:
    import asyncio
    from app.model_capability_routing_patch import _ModelRequestContextMiddleware

    called = False

    async def downstream(scope, receive, send):
        nonlocal called
        called = True

    messages = iter([
        {"type": "http.request", "body": b'{"model":"gpt-5.6-sol"', "more_body": True},
        {"type": "http.disconnect"},
    ])

    async def receive():
        return next(messages)

    async def send(_message):
        raise AssertionError("downstream must not be called")

    middleware = _ModelRequestContextMiddleware(downstream)
    asyncio.run(middleware(
        {"type": "http", "method": "POST", "path": "/v1/chat/completions", "headers": []},
        receive,
        send,
    ))
    assert called is False
