from __future__ import annotations

from app.responses_emulated_tools_v109_patch import _prompt_tool_catalog


def test_codex_exec_description_is_compacted_without_mutating_tool_catalog() -> None:
    schema = {"type": "object", "properties": {"code": {"type": "string"}}}
    original_description = "ALL_TOOLS nested registry " + ("tool schema details " * 4000)
    catalog = [
        {
            "type": "custom",
            "namespace": "functions",
            "name": "exec",
            "description": original_description,
            "parameters": schema,
        },
        {
            "type": "function",
            "namespace": "collaboration",
            "name": "send_message",
            "description": "Send a message to another agent.",
            "parameters": {"type": "object"},
        },
    ]

    prompt_catalog = _prompt_tool_catalog(catalog)

    assert len(prompt_catalog[0]["description"]) < 1000
    assert "ALL_TOOLS" in prompt_catalog[0]["description"]
    assert "await tools.<normalized_name>(args)" in prompt_catalog[0]["description"]
    assert prompt_catalog[0]["parameters"] == schema
    assert prompt_catalog[1] == catalog[1]
    assert catalog[0]["description"] == original_description
    assert catalog[0]["parameters"] == schema


def test_short_custom_exec_description_is_preserved() -> None:
    description = "Run JavaScript in a fresh V8 isolate."
    catalog = [{
        "type": "custom",
        "namespace": "functions",
        "name": "exec",
        "description": description,
        "parameters": {},
    }]

    assert _prompt_tool_catalog(catalog)[0]["description"] == description
