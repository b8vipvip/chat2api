"""Default means do not select or verify a ChatGPT model or reasoning intensity.

Public OpenAI-style endpoint parsing and Worker page behavior share this contract.
"""
from pathlib import Path
import subprocess

from app.models import PlaygroundRunRequest
from app.v13_patch import _normalize_model, _normalize_reasoning, _target_from_payload


ROOT = Path(__file__).resolve().parents[1]


def test_default_model_and_effort_are_supported_for_chat_and_responses():
    assert _normalize_model("default") == "default"
    # Only the explicit API model ID "default" opts out of selection.
    import pytest
    with pytest.raises(ValueError):
        _normalize_model("chatgpt-web")
    for value in ("default", "auto", "page-default", None, ""):
        assert _normalize_reasoning(value) == (None, None)
    target = _target_from_payload({"model": "default", "reasoning_effort": "default"})
    assert target == {"model": "default", "reasoning_level": None, "reasoning_effort": None}
    assert _target_from_payload({"model": "gpt-6", "reasoning": {"effort": "default"}})["reasoning_level"] is None
    assert _target_from_payload({"model": "default", "reasoning_effort": "high"})["reasoning_level"] == "high"
    assert _target_from_payload({"model": "gpt-6", "reasoning_effort": "low"})["reasoning_level"] == "instant"


def test_automated_playground_default_is_first_class():
    body = PlaygroundRunRequest(test_type="text", model="default", api_key_id="managed")
    assert body.reasoning_effort == "default"
    explicit = PlaygroundRunRequest(test_type="text", model="gpt-6", reasoning_effort="default", api_key_id="managed")
    assert explicit.model == "gpt-6"
    assert explicit.reasoning_effort == "default"


def test_all_model_pickers_offer_default_and_preserve_selection():
    checks = {
        "app/admin.py": ['<option value="default">默认（页面当前模型）</option>'],
        "app/admin_text_model_management_v146.js": ['id:"default"', 'previous) ? previous : "default"'],
        "app/admin_playground_chat_v69.js": ['<option value="default" selected>默认（页面当前模型）</option>'],
        "app/admin_playground_lifecycle.js": ['level === "default" ? null : level'],
        "app/admin_v13.js": ['<option value="default" selected>默认（不检查/不切换）</option>'],
    }
    for path, phrases in checks.items():
        source = (ROOT / path).read_text()
        for phrase in phrases:
            assert phrase in source, (path, phrase)
        if path.endswith(".js"):
            result = subprocess.run(["node", "--check", str(ROOT / path)], capture_output=True, text=True)
            assert result.returncode == 0, result.stderr


def test_worker_default_scenario_executes_without_picker_probe():
    result = subprocess.run(["node", "tests/worker_default_no_ui_v196.mjs"],cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_external_model_mismatch_reuses_default_admission_only_before_dispatch():
    import asyncio
    from fastapi import HTTPException
    from app.external_page_default_v1 import select_external_text_worker
    from app.model_capability_routing_patch import _MODEL_CONTEXT, model_target_context
    from app.v13_patch import _target_context

    model = "gpt-7-unmatched"
    snapshot = lambda: {"disabled": [], "data": [{"id": "default", "enabled": True}]}
    seen = []
    async def select():
        current = _MODEL_CONTEXT.get()["model"]
        seen.append(current)
        assert _target_context.get()["model"] == current
        if current != "default":
            raise HTTPException(400, {"code": "model_not_available", "model": model,
                                      "worker_model_admission": [{"catalog_supports_model": False}]})
        return "ext_ready"

    with model_target_context(model):
        result = asyncio.run(select_external_text_worker(
            select, path="/v1/chat/completions", model=model, pinned=False, internal=False,
            snapshot=snapshot, needs_multimodal=False,
        ))
        assert result == ("ext_ready", "default")
        assert _MODEL_CONTEXT.get()["model"] == model
    assert seen == [model, "default"]


def test_external_default_policy_preserves_denials_and_transient_errors():
    from fastapi import HTTPException
    from app.external_page_default_v1 import may_use_page_default

    model = "gpt-7-unmatched"
    detail = {"code": "model_not_available", "model": model,
              "worker_model_admission": [{"catalog_supports_model": False}]}
    args = {"path": "/v1/responses", "model": model, "pinned": False, "internal": False,
            "snapshot": {"disabled": [], "data": [{"id": "default", "enabled": True}]}}
    error = HTTPException(400, detail)
    assert may_use_page_default(error, **args)
    for overrides in ({"pinned": True}, {"internal": True}, {"path": "/v1/images/generations"},
                      {"snapshot": {"disabled": [model], "data": args["snapshot"]["data"]}},
                      {"snapshot": {"disabled": ["gpt-7"], "legacy_minimum_model": "gpt-7",
                                    "data": args["snapshot"]["data"]}},
                      {"snapshot": {"disabled": [], "data": []}}):
        assert not may_use_page_default(error, **{**args, **overrides})
    for code, status in (("model_not_entitled", 403), ("worker_offline", 503),
                         ("worker_rate_limited", 503), ("worker_model_incompatible", 400)):
        assert not may_use_page_default(HTTPException(status, {**detail, "code": code}), **args)
    assert not may_use_page_default(HTTPException(400, {**detail,
        "worker_model_admission": [{"catalog_supports_model": True}]}), **args)
