import asyncio
from pathlib import Path
from types import SimpleNamespace

from app.api_keys import ApiPrincipal
from app.responses_model_routing_v108_patch import _record_telemetry, _response_payload


ROOT = Path(__file__).resolve().parents[1]


def test_responses_stream_terminal_payload_is_recovered_for_metering() -> None:
    raw = (
        'event: response.created\n'
        'data: {"type":"response.created","response":{"id":"resp_1","status":"in_progress"}}\n\n'
        'event: response.completed\n'
        'data: {"type":"response.completed","response":{"id":"resp_1","status":"completed","output_text":"done","usage":{"input_tokens":11,"output_tokens":3,"total_tokens":14}}}\n\n'
    ).encode()
    response = _response_payload(raw, True)
    assert response is not None
    assert response["id"] == "resp_1"
    assert response["status"] == "completed"
    assert response["output_text"] == "done"


def test_responses_completed_record_uses_canonical_telemetry_shape() -> None:
    class Telemetry:
        def __init__(self) -> None:
            self.rows = []

        async def upsert(self, row):
            self.rows.append(dict(row))
            return row

    telemetry = Telemetry()
    server = SimpleNamespace(state=SimpleNamespace(telemetry=telemetry))
    principal = ApiPrincipal(key_id="key_user", name="user-key", kind="managed", scopes=("chat",))
    response = {
        "id": "resp_1",
        "status": "completed",
        "output_text": "done",
        "usage": {"input_tokens": 11, "output_tokens": 3, "total_tokens": 14},
    }
    asyncio.run(
        _record_telemetry(
            server,
            request_id="resp_req_1",
            principal=principal,
            payload={"model": "gpt-5.6-sol", "stream": False, "tools": [{"type": "web_search"}]},
            prompt="hello",
            response=response,
            http_status=200,
            started_mono=0.0,
        )
    )
    row = telemetry.rows[-1]
    assert row["request_id"] == "resp_req_1"
    assert row["response_id"] == "resp_1"
    assert row["api_key_id"] == "key_user"
    assert row["request_type"] == "responses"
    assert row["requested_model"] == "gpt-5.6-sol"
    assert row["status"] == "completed"
    assert row["usage"]["prompt_tokens"] == 11
    assert row["usage"]["completion_tokens"] == 3
    assert row["usage"]["total_tokens"] == 14
    assert row["diagnostics"]["response_protocol"] == "responses-v108"
    assert row["diagnostics"]["tool_types"] == ["web_search"]


def test_responses_metering_cannot_bypass_user_commerce_charge_wrapper() -> None:
    routing = (ROOT / "app" / "responses_model_routing_v108_patch.py").read_text(encoding="utf-8")
    commerce = (ROOT / "app" / "user_console_v104_patch.py").read_text(encoding="utf-8")
    entry = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    assert '"x-chat2api-request-id"' in routing
    assert "server_app.state.telemetry.upsert" in routing
    assert '"request_type": "responses"' in routing
    assert "billing.record_charge(owner, row, pricing)" in commerce
    assert "telemetry.upsert = metered_upsert" in commerce
    assert entry.index("install_user_console_v104_patch(app)") < entry.index("install_responses_model_routing_v108_patch(app)")


def test_responses_validation_400_keeps_safe_error_reason_in_request_diagnostic() -> None:
    class Telemetry:
        def __init__(self) -> None:
            self.rows = []

        async def upsert(self, row):
            self.rows.append(dict(row))

    telemetry = Telemetry()
    server = SimpleNamespace(state=SimpleNamespace(telemetry=telemetry))
    principal = ApiPrincipal(key_id="key_user", name="user-key", kind="managed", scopes=("chat",))
    response = {
        "error": {
            "type": "invalid_request_error",
            "code": "unsupported_input_kind",
            "param": "input",
            "message": "Unsupported kind (do not echo into diagnostics)",
        }
    }
    asyncio.run(_record_telemetry(
        server, request_id="resp_req_400", principal=principal,
        payload={"model": "gpt-5.6-sol", "stream": False}, prompt="private buyer message",
        response=response, http_status=400, started_mono=0.0,
    ))
    row = telemetry.rows[-1]
    assert row["client_id"] is None
    assert row["diagnostics"]["response_http_status"] == 400
    assert row["diagnostics"]["response_error_code"] == "unsupported_input_kind"
    assert row["diagnostics"]["response_error_param"] == "input"
    assert row["diagnostics"]["response_error_type"] == "invalid_request_error"
    assert row["diagnostics"]["response_object_created"] is False
    assert "private buyer message" not in str(row["diagnostics"])
    assert "do not echo" not in str(row["diagnostics"])


 
def test_responses_streaming_http_error_body_is_preserved_for_safe_telemetry() -> None:
    import json
    from app.responses_model_routing_v108_patch import _ResponsesModelContextMiddleware

    class Telemetry:
        def __init__(self) -> None:
            self.rows = []
        async def upsert(self, row):
            self.rows.append(dict(row))

    class ApiKeys:
        async def authenticate(self, token):
            assert token == "test-key"
            return ApiPrincipal(key_id="key_user", name="codex", kind="managed", scopes=("chat",))

    telemetry = Telemetry()
    principal = ApiPrincipal(key_id="key_user", name="codex", kind="managed", scopes=("chat",))
    server = SimpleNamespace(state=SimpleNamespace(
        settings=SimpleNamespace(api_key=""),
        api_keys=ApiKeys(),
        telemetry=telemetry,
    ))

    async def upstream(scope, receive, send):
        body = json.dumps({
            "detail": {
                "code": "model_not_available",
                "model": "gpt-6-luna",
                "message": "No online Worker advertises requested model gpt-6-luna",
            }
        }).encode()
        await send({"type": "http.response.start", "status": 400,
                    "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": body, "more_body": False})

    middleware = _ResponsesModelContextMiddleware(upstream, server)
    payload = json.dumps({"model": "gpt-6-luna", "stream": True, "input": "test"}).encode()
    sent = []
    received = False

    async def receive():
        nonlocal received
        if not received:
            received = True
            return {"type": "http.request", "body": payload, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "method": "POST", "path": "/v1/responses",
        "headers": [(b"authorization", b"Bearer test-key")],
        "query_string": b"", "state": {},
    }
    asyncio.run(middleware(scope, receive, send))
    row = telemetry.rows[-1]
    assert row["diagnostics"]["response_http_status"] == 400
    assert row["diagnostics"]["response_error_code"] == "model_not_available"
    assert row["diagnostics"]["response_error_reason"] == "model_not_available"
    assert row["diagnostics"]["response_error_body_captured"] is True
    assert row["diagnostics"]["response_error_body_bytes"] > 0
    assert row["error"] == "HTTP 400 (model_not_available)"
    assert "No online Worker" not in str(row["diagnostics"])
    assert sent[0]["status"] == 400


def test_responses_empty_error_body_is_not_misreported_as_worker_failure() -> None:
    class Telemetry:
        def __init__(self) -> None:
            self.rows = []

        async def upsert(self, row):
            self.rows.append(dict(row))

    telemetry = Telemetry()
    principal = ApiPrincipal(key_id="key_user", name="user-key", kind="managed", scopes=("chat",))
    asyncio.run(_record_telemetry(
        SimpleNamespace(state=SimpleNamespace(telemetry=telemetry)),
        request_id="resp_req_missing_body", principal=principal,
        payload={"model": "gpt-5.6-sol"}, prompt="foo",
        response=None, http_status=400, started_mono=0.0,
    ))
    row = telemetry.rows[-1]
    assert row["diagnostics"]["response_error_reason"] == "response-body-unavailable"
    assert row["error"] == "HTTP 400 (response-body-unavailable)"


def test_stream_failure_identifies_unsent_worker_draft_without_logging_freeform_errors() -> None:
    rows = []

    async def upsert(row):
        rows.append(row)

    server = SimpleNamespace(state=SimpleNamespace(telemetry=SimpleNamespace(upsert=upsert)))
    principal = ApiPrincipal(key_id="key_test", name="test", kind="managed", scopes=("chat",))
    for message, reason, summary in [
        ("Worker ChatGPT page lost foreground before submission; the prompt was kept unsent",
         "worker_foreground_lost_before_submit", "worker_foreground_lost_before_submit"),
        ("private upstream content", "tool_bridge_error", "response_failed"),
    ]:
        asyncio.run(_record_telemetry(
            server, request_id="req_visibility", principal=principal,
            payload={"stream": True}, prompt="", http_status=200, started_mono=0.0,
            response={"id": "resp_visibility", "status": "failed",
                      "error": {"code": "tool_bridge_error", "message": message}},
        ))
        row = rows[-1]
        assert row["diagnostics"]["response_error_code"] == "tool_bridge_error"
        assert row["diagnostics"]["response_error_reason"] == reason
        assert row["diagnostics"]["response_stream_termination_reason"] == "response_failed"
        assert row["error"] == f"Responses stream ended: {summary}"
        assert message not in str(row)
