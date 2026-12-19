import asyncio
import json
from types import SimpleNamespace

from fastapi import HTTPException
import asyncio
from types import SimpleNamespace

from starlette.requests import Request

from app.responses_v108_patch import _dispatch
from fastapi.responses import JSONResponse

import app.responses_emulated_tools_v109_patch as bridge


def run_asgi(body: dict, handle_error: HTTPException | None = None) -> tuple[list[dict], int]:
    sent: list[dict] = []
    fallback_calls = 0
    request_messages = [
        {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False},
        {"type": "http.disconnect"},
    ]

    async def receive():
        if request_messages:
            return request_messages.pop(0)
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    async def fallback(scope, receive, send):
        nonlocal fallback_calls
        fallback_calls += 1
        response = JSONResponse({"fallback": True})
        await response(scope, receive, send)

    async def fake_handle(app, request, parsed):
        if handle_error is not None:
            raise handle_error
        return JSONResponse({"bridge": True, "tool_type": parsed["tools"][0]["type"]})

    original = bridge._handle
    bridge._handle = fake_handle
    try:
        middleware = bridge.ResponsesEmulatedToolsMiddleware(fallback, SimpleNamespace())
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/v1/responses",
            "headers": [(b"content-type", b"application/json")],
            "query_string": b"",
            "server": ("test", 80),
            "client": ("test", 1),
            "scheme": "http",
            "http_version": "1.1",
        }
        asyncio.run(middleware(scope, receive, send))
    finally:
        bridge._handle = original
    return sent, fallback_calls


def response_json(sent: list[dict]) -> dict:
    raw = b"".join(bytes(message.get("body") or b"") for message in sent if message.get("type") == "http.response.body")
    return json.loads(raw.decode())


def test_function_tool_request_is_intercepted_by_emulated_bridge() -> None:
    sent, fallback_calls = run_asgi(
        {"model": "gpt-5.6-sol", "tools": [{"type": "function", "name": "exec_command", "parameters": {}}]}
    )
    assert fallback_calls == 0
    assert response_json(sent) == {"bridge": True, "tool_type": "function"}


def test_native_web_search_request_stays_on_v108_path() -> None:
    sent, fallback_calls = run_asgi(
        {"model": "gpt-5.6-sol", "tools": [{"type": "web_search"}]}
    )
    assert fallback_calls == 1
    assert response_json(sent) == {"fallback": True}


def test_emulated_middleware_preserves_quota_http_exception_and_headers() -> None:
    sent, fallback_calls = run_asgi(
        {"model": "gpt-5.6-sol", "tools": [{"type": "function", "name": "exec_command"}]},
        HTTPException(
            status_code=429,
            detail="API key token quota is exhausted",
            headers={"Retry-After": "60"},
        ),
    )
    assert fallback_calls == 0
    assert sent[0]["status"] == 429
    assert response_json(sent) == {
        "error": {
            "message": "API key token quota is exhausted",
            "type": "invalid_request_error",
            "param": None,
            "code": None,
        }
    }
    headers = {name.decode().lower(): value.decode() for name, value in sent[0]["headers"]}
    assert headers["retry-after"] == "60"


def test_emulated_middleware_preserves_structured_request_conflict() -> None:
    sent, fallback_calls = run_asgi(
        {"model": "gpt-5.6-sol", "tools": [{"type": "function", "name": "exec_command"}]},
        HTTPException(
            status_code=409,
            detail={"code": "request_id_conflict", "message": "request_id already exists"},
        ),
    )
    assert fallback_calls == 0
    assert sent[0]["status"] == 409
    assert response_json(sent) == {
        "error": {
            "message": "request_id already exists",
            "type": "invalid_request_error",
            "param": None,
            "code": "request_id_conflict",
        }
    }


def test_responses_dispatch_returns_retryable_worker_busy_instead_of_opaque_conflict():
    class Registry:
        def set_routing_key(self, _key):
            return None

        def resolve_client(self, _requested):
            return "extension-busy"

    class Broker:
        def __init__(self):
            self.released = []

        async def release(self, request_id):
            self.released.append(request_id)

    class Telemetry:
        def get(self, _request_id):
            return None

    class Service:
        async def reserve(self, _request_id, _client_id):
            raise RuntimeError("The selected extension is busy with another request")

    broker = Broker()
    app = SimpleNamespace(state=SimpleNamespace(
        registry=Registry(),
        broker=broker,
        telemetry=Telemetry(),
        chat_request_service=Service(),
        settings=SimpleNamespace(request_timeout_seconds=300),
    ))
    request = Request({
        "type": "http",
        "method": "POST",
        "path": "/v1/responses",
        "headers": [(b"x-chat2api-request-id", b"req_busy_test_01")],
        "query_string": b"",
        "server": ("localhost", 80),
        "scheme": "http",
    })
    principal = SimpleNamespace(key_id="managed-key", kind="managed", name="codex")

    try:
        asyncio.run(_dispatch(
            app, request,
            {"model": "gpt-5.6-sol", "stream": True},
            principal, "codex prompt", [],
        ))
    except HTTPException as error:
        assert error.status_code == 429
        assert error.detail == {
            "code": "worker_busy",
            "message": "The selected Worker is processing another request; retry shortly.",
        }
        assert error.headers["Retry-After"] == "2"
    else:
        raise AssertionError("a busy Worker must not be admitted")

    assert broker.released == []


def test_responses_dispatch_returns_retryable_worker_unavailable_error():
    class Registry:
        def set_routing_key(self, _key):
            return None

        def resolve_client(self, _requested):
            raise ConnectionError("internal registry detail must not leak")

    app = SimpleNamespace(state=SimpleNamespace(
        registry=Registry(),
        broker=SimpleNamespace(),
        telemetry=SimpleNamespace(get=lambda _request_id: None),
    ))
    request = Request({
        "type": "http",
        "method": "POST",
        "path": "/v1/responses",
        "headers": [(b"x-chat2api-request-id", b"req_worker_unavailable_01")],
        "query_string": b"",
        "server": ("localhost", 80),
        "scheme": "http",
    })
    principal = SimpleNamespace(key_id="managed-key", kind="managed", name="codex")

    try:
        asyncio.run(_dispatch(
            app, request,
            {"model": "gpt-5.6-sol", "stream": True},
            principal, "codex prompt", [],
        ))
    except HTTPException as error:
        assert error.status_code == 503
        assert error.detail == {
            "code": "worker_unavailable",
            "message": "No eligible Worker is currently available for this API key; retry shortly.",
        }
        assert error.headers["Retry-After"] == "2"
    else:
        raise AssertionError("a missing Worker must not be admitted")


def test_responses_dispatch_maps_every_external_model_to_the_configured_default(monkeypatch):
    from app import model_capability_routing_patch as model_routing
    from app import quota_reservation_runtime_v1 as quota_runtime
    from app.model_capability_routing_patch import model_target_context

    seen_models = []
    dispatched = {}
    telemetry_rows = []

    class Registry:
        def set_routing_key(self, _key):
            return None

        def resolve_client(self, _requested):
            target = model_routing._MODEL_CONTEXT.get()
            model = target["model"] if isinstance(target, dict) else None
            seen_models.append(model)
            if model == "default":
                return "default-worker"
            raise AssertionError("external alias reached Worker admission: " + str(model))

    class Telemetry:
        def get(self, _request_id):
            return None

        async def upsert(self, row, create_only=False):
            telemetry_rows.append(dict(row))

    class RequestState:
        def __init__(self):
            self.diagnostics = {}

        def timings(self):
            return {}

    class Service:
        async def reserve(self, _request_id, _client_id):
            return RequestState()

        async def dispatch(self, client_id, **kwargs):
            dispatched["client_id"] = client_id
            dispatched.update(kwargs)

    class Broker:
        async def release(self, _request_id):
            return None

    app = SimpleNamespace(state=SimpleNamespace(
        registry=Registry(),
        broker=Broker(),
        telemetry=Telemetry(),
        chat_request_service=Service(),
        settings=SimpleNamespace(request_timeout_seconds=300),
        worker_text_model_management_v146_snapshot=lambda: {
            "data": [{"id": "gpt-6-luna", "enabled": True, "custom": False}],
            "disabled": [],
            "default_model": "gpt-6-luna",
            "legacy_minimum_model": "gpt-6-luna",
        },
    ))
    async def no_quota(*_args, **_kwargs):
        return None
    monkeypatch.setattr(quota_runtime, "reserve_request_quota", no_quota)
    monkeypatch.setattr(quota_runtime, "authorize_wallet_dispatch", lambda *_args, **_kwargs: None)

    request = Request({
        "type": "http",
        "method": "POST",
        "path": "/v1/responses",
        "headers": [(b"x-chat2api-request-id", b"resp_model_default_01")],
        "query_string": b"",
        "server": ("localhost", 80),
        "scheme": "http",
    })
    principal = SimpleNamespace(key_id="managed-key", kind="managed", name="codex")

    with model_target_context("gpt-5.6-sol"):
        state, request_id, client_id, _timeout = asyncio.run(_dispatch(
            app, request, {"model": "gpt-5.6-sol", "stream": False},
            principal, "explain JavaScript", [],
        ))

    assert seen_models == ["default"]
    assert (request_id, client_id) == ("resp_model_default_01", "default-worker")
    assert dispatched["options"]["model"] == "default"
    assert dispatched["options"]["server_requested_model"] == "gpt-5.6-sol"
    assert dispatched["options"]["server_default_model"] == "gpt-6-luna"
    assert dispatched["options"]["model_authority"]["routed_model"] == "gpt-6-luna"
    assert dispatched["options"]["model_authority"]["transport_model"] == "gpt-6-luna-wm"
    assert telemetry_rows[0]["requested_model"] == "gpt-5.6-sol"
    assert "model_route_fallback" not in telemetry_rows[0]["diagnostics"]
    assert "model_route_fallback" not in state.diagnostics
    expected_mapping = {
        "reason": "server_default_model_mapping",
        "requested_model": "gpt-5.6-sol",
        "routing_model": "gpt-6-luna",
        "worker_picker_selection": "skipped",
        "served_model_verified": False,
    }
    assert telemetry_rows[0]["diagnostics"]["model_route_mapping"] == expected_mapping
    assert state.diagnostics["model_route_mapping"] == expected_mapping


def test_responses_dispatch_does_not_fallback_for_a_pinned_worker():
    from app import model_capability_routing_patch as model_routing
    from app.model_capability_routing_patch import model_target_context

    seen_models = []

    class Registry:
        def set_routing_key(self, _key):
            return None

        def resolve_client(self, requested):
            target = model_routing._MODEL_CONTEXT.get()
            seen_models.append(target["model"] if isinstance(target, dict) else None)
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "model_not_available",
                    "model": "gpt-6-luna",
                    "worker_model_admission": [{"catalog_supports_model": False}],
                },
            )

    app = SimpleNamespace(state=SimpleNamespace(
        registry=Registry(),
        broker=SimpleNamespace(),
        telemetry=SimpleNamespace(get=lambda _request_id: None),
        worker_text_model_management_v146_snapshot=lambda: {
            "data": [{"id": "gpt-6-luna", "enabled": True, "custom": False}],
            "disabled": [],
            "default_model": "gpt-6-luna",
            "legacy_minimum_model": "gpt-6-luna",
        },
    ))
    request = Request({
        "type": "http",
        "method": "POST",
        "path": "/v1/responses",
        "headers": [(b"x-chat2api-request-id", b"resp_model_pinned_01")],
        "query_string": b"",
        "server": ("localhost", 80),
        "scheme": "http",
    })
    principal = SimpleNamespace(key_id="managed-key", kind="managed", name="codex")

    with model_target_context("gpt-6-luna"):
        try:
            asyncio.run(_dispatch(
                app, request,
                {"model": "gpt-6-luna", "client_id": "pinned-worker", "stream": False},
                principal, "explain JavaScript", [],
            ))
        except HTTPException as error:
            assert error.status_code == 400
            assert error.detail["code"] == "model_not_available"
        else:
            raise AssertionError("a pinned Worker request must not be silently rerouted")

    assert seen_models == ["default"]
