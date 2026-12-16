import json
from pathlib import Path

from app.responses_emulated_tools_v109_patch import (
    BRIDGE_END,
    BRIDGE_START,
    _catalog,
    _completed_response,
    _input_context,
    _interpret,
    needs_emulated_tools,
)


ROOT = Path(__file__).resolve().parents[1]


def envelope(value: dict) -> str:
    return BRIDGE_START + "\n" + json.dumps(value) + "\n" + BRIDGE_END


def test_function_tool_becomes_canonical_function_call() -> None:
    body = {
        "tools": [
            {
                "type": "function",
                "name": "exec_command",
                "description": "Run a command",
                "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}}, "required": ["cmd"]},
            }
        ]
    }
    catalog = _catalog(body)
    text, items = _interpret(
        envelope({"kind": "tool_calls", "calls": [{"name": "exec_command", "arguments": {"cmd": "printf ok"}}]}),
        catalog,
        body,
    )
    assert text == ""
    assert len(items) == 1
    item = items[0]
    assert item["type"] == "function_call"
    assert item["name"] == "exec_command"
    assert item["call_id"].startswith("call_")
    assert json.loads(item["arguments"]) == {"cmd": "printf ok"}


def test_namespace_mcp_tool_preserves_namespace_for_codex_dispatch() -> None:
    body = {
        "tools": [
            {
                "type": "namespace",
                "name": "mcp__fdex_smoke",
                "description": "FDEX smoke MCP",
                "tools": [
                    {
                        "type": "function",
                        "name": "fdex_smoke_echo",
                        "description": "Echo marker",
                        "parameters": {"type": "object", "properties": {"marker": {"type": "string"}}, "required": ["marker"]},
                    }
                ],
            }
        ]
    }
    catalog = _catalog(body)
    _, items = _interpret(
        envelope(
            {
                "kind": "tool_calls",
                "calls": [
                    {
                        "namespace": "mcp__fdex_smoke",
                        "name": "fdex_smoke_echo",
                        "arguments": {"marker": "SMOKE"},
                    }
                ],
            }
        ),
        catalog,
        body,
    )
    assert items[0]["type"] == "function_call"
    assert items[0]["namespace"] == "mcp__fdex_smoke"
    assert items[0]["name"] == "fdex_smoke_echo"


def test_custom_apply_patch_becomes_custom_tool_call() -> None:
    body = {
        "tools": [
            {
                "type": "custom",
                "name": "apply_patch",
                "description": "Apply a patch",
                "format": {"type": "grammar", "syntax": "lark", "definition": "start: /.+/s"},
            }
        ]
    }
    catalog = _catalog(body)
    _, items = _interpret(
        envelope({"kind": "tool_calls", "calls": [{"name": "apply_patch", "input": "*** Begin Patch\n*** End Patch"}]}),
        catalog,
        body,
    )
    assert items[0]["type"] == "custom_tool_call"
    assert items[0]["name"] == "apply_patch"
    assert items[0]["input"].startswith("*** Begin Patch")


def test_tool_search_output_loads_followup_namespace_tools() -> None:
    body = {
        "input": [
            {
                "type": "tool_search_output",
                "call_id": "call_search",
                "status": "completed",
                "execution": "client",
                "tools": [
                    {
                        "type": "namespace",
                        "name": "mcp__calendar",
                        "tools": [{"type": "function", "name": "list_events", "parameters": {"type": "object"}}],
                    }
                ],
            }
        ]
    }
    assert needs_emulated_tools(body) is True
    catalog = _catalog(body)
    assert catalog[0]["namespace"] == "mcp__calendar"
    assert catalog[0]["name"] == "list_events"
    assert "TOOL SEARCH RESULT (call_search)" in _input_context(body)


def test_function_call_output_continuation_is_visible_to_bridge() -> None:
    body = {
        "input": [
            {"type": "function_call", "call_id": "call_1", "name": "exec_command", "arguments": "{\"cmd\":\"cat marker\"}"},
            {"type": "function_call_output", "call_id": "call_1", "output": "MARKER_OK"},
        ]
    }
    context = _input_context(body)
    assert "PRIOR TOOL CALL" in context
    assert "TOOL RESULT (call_1)" in context
    assert "MARKER_OK" in context


def test_emulated_response_bills_bridge_generation_not_empty_visible_text() -> None:
    body = {"model": "gpt-5.6-sol", "tools": [{"type": "function", "name": "exec_command", "parameters": {}}]}
    bridge_text = envelope({"kind": "tool_calls", "calls": [{"name": "exec_command", "arguments": {"cmd": "pwd"}}]})
    _, items = _interpret(bridge_text, _catalog(body), body)
    response = _completed_response("resp_1", body, "bridge prompt", bridge_text, "", items, 1)
    assert response["status"] == "completed"
    assert response["output_text"] == ""
    assert response["usage"]["output_tokens"] > 0
    assert response["metadata"]["chat2api_tool_bridge"] == "emulated-v109"


def test_emulated_middleware_stays_inside_model_and_billing_owner() -> None:
    source = (ROOT / "app" / "responses_model_routing_v108_patch.py").read_text(encoding="utf-8")
    emulated = (ROOT / "app" / "responses_emulated_tools_v109_patch.py").read_text(encoding="utf-8")
    assert source.index("app.add_middleware(ResponsesEmulatedToolsMiddleware") < source.index("app.add_middleware(_ResponsesModelContextMiddleware")
    assert "server_app.state.telemetry.upsert" in source
    assert '"function_call_output"' in emulated
    assert '"mcp_tool_call_output"' in emulated
    assert '"custom_tool_call_output"' in emulated
    assert '"tool_search_output"' in emulated


def test_v141_tool_continuation_without_repeated_tools_recovers_catalog():
    from types import SimpleNamespace
    import app.responses_emulated_tools_v109_patch as mod
    app = SimpleNamespace(state=SimpleNamespace())
    first = {"tools": [{"type": "function", "name": "lookup_order", "description": "lookup an order", "parameters": {"type": "object", "properties": {"id": {"type": "string"}}}}]}
    catalog = mod._catalog(first, app)
    mod._store(app, {"id": "resp_parent", "output": [], "store": False}, catalog)
    continuation = {"previous_response_id": "resp_parent", "input": [{"type": "function_call_output", "call_id": "call_1", "output": "order found"}]}
    assert mod.needs_emulated_tools(continuation, app) is True
    recovered = mod._catalog(continuation, app)
    assert recovered and recovered[0]["name"] == "lookup_order"
    prompt, prompt_catalog = mod._bridge_prompt(app, continuation)
    assert prompt_catalog[0]["name"] == "lookup_order"
    assert "order found" in prompt
    assert "lookup_order" in prompt



def test_emulated_tool_middleware_normalizes_starlette_http_exceptions(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from fastapi import HTTPException as FastAPIHTTPException
    from starlette.exceptions import HTTPException as StarletteHTTPException

    from app import responses_emulated_tools_v109_patch as bridge

    raw = json.dumps({
        "model": "gpt-5.6-sol",
        "input": [{"role": "user", "content": "inspect the repository"}],
        "tools": [{
            "type": "namespace",
            "name": "functions",
            "tools": [{"type": "function", "name": "exec_command", "parameters": {"type": "object"}}],
        }],
    }).encode("utf-8")

    async def inner_app(scope, receive, send):
        raise AssertionError("emulated namespace requests must not bypass the bridge middleware")

    for exception_type in (FastAPIHTTPException, StarletteHTTPException):
        async def fail_handle(*_args, **_kwargs):
            raise exception_type(
                status_code=503,
                detail={"code": "worker_unavailable", "message": "No eligible Worker is available"},
                headers={"Retry-After": "2"},
            )

        monkeypatch.setattr(bridge, "_handle", fail_handle)
        middleware = bridge.ResponsesEmulatedToolsMiddleware(
            inner_app, SimpleNamespace(state=SimpleNamespace())
        )
        sent = []
        received = False

        async def receive():
            nonlocal received
            if not received:
                received = True
                return {"type": "http.request", "body": raw, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": "/v1/responses",
            "raw_path": b"/v1/responses",
            "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
            "server": ("example.test", 443),
            "client": ("127.0.0.1", 12345),
        }
        asyncio.run(middleware(scope, receive, send))
        start = next(message for message in sent if message["type"] == "http.response.start")
        body = b"".join(
            message.get("body", b"")
            for message in sent if message["type"] == "http.response.body"
        )
        payload = json.loads(body.decode("utf-8"))
        assert start["status"] == 503
        assert dict(start.get("headers", [])).get(b"retry-after") == b"2"
        assert payload["error"]["code"] == "worker_unavailable"
        assert payload["error"]["type"] == "server_error"



def test_default_namespace_catalog_does_not_force_tool_bridge_for_plain_explanation():
    body = {
        "tool_choice": "auto",
        "tools": [
            {"type": "namespace", "name": "functions", "tools": [
                {"type": "function", "name": "exec", "description": "Execute code", "parameters": {"type": "object"}},
            ]},
            {"type": "namespace", "name": "collaboration", "tools": [
                {"type": "function", "name": "wait_agent", "description": "Wait for an agent", "parameters": {"type": "object"}},
            ]},
        ],
        "input": [{"role": "user", "content": [{"type": "input_text", "text": "Explain CSS Grid with a simple example."}]}],
    }
    assert needs_emulated_tools(body) is False


def test_explicit_repository_action_still_uses_emulated_tool_bridge():
    body = {
        "tool_choice": "auto",
        "tools": [
            {"type": "namespace", "name": "functions", "tools": [
                {"type": "function", "name": "exec", "description": "Execute code", "parameters": {"type": "object"}},
            ]},
        ],
        "input": [{"role": "user", "content": [{"type": "input_text", "text": "Use GitHub to inspect the repository and fix open issues."}]}],
    }
    assert needs_emulated_tools(body) is True


def test_required_emulated_tool_choice_still_uses_bridge_without_prompt_keyword():
    body = {
        "tool_choice": "required",
        "tools": [{"type": "namespace", "name": "functions", "tools": [
            {"type": "function", "name": "exec", "parameters": {"type": "object"}},
        ]}],
        "input": [{"role": "user", "content": [{"type": "input_text", "text": "Continue."}]}],
    }
    assert needs_emulated_tools(body) is True


def test_duplicate_namespace_declarations_merge_children_without_duplicates():
    body = {
        "tools": [
            {"type": "namespace", "name": "functions", "tools": [
                {"type": "function", "name": "exec", "parameters": {"type": "object"}},
            ]},
            {"type": "namespace", "name": "functions", "tools": [
                {"type": "function", "name": "exec", "parameters": {"type": "object"}},
                {"type": "function", "name": "read_file", "parameters": {"type": "object"}},
            ]},
        ],
    }
    catalog = _catalog(body)
    assert [(item["namespace"], item["name"]) for item in catalog] == [
        ("functions", "exec"), ("functions", "read_file"),
    ]

