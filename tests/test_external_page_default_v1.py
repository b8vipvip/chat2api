from fastapi import HTTPException

from app.external_page_default_v1 import select_external_text_worker
from app.model_capability_routing_patch import _MODEL_CONTEXT, model_target_context


def _snapshot(*, mapped="gpt-5.6-sol", disabled=None):
    rows = [
        {"id": "default", "enabled": True},
        {"id": "gpt-5.6-sol", "enabled": True},
    ]
    return {"data": rows, "legacy_minimum_model": mapped, "disabled": disabled or []}


def _unavailable(model):
    return HTTPException(
        status_code=400,
        detail={
            "code": "model_not_available",
            "model": model,
            "worker_model_admission": [
                {"worker_id": "wrk-1", "catalog_supports_model": False},
            ],
        },
    )


def test_internal_web_chat_can_fallback_to_configured_model_management_default():
    seen = []

    async def select():
        model = _MODEL_CONTEXT.get()
        seen.append(model["model"] if isinstance(model, dict) else model)
        if seen[-1] == "gpt-6-luna":
            raise _unavailable("gpt-6-luna")
        return "ext-worker"

    async def run():
        with model_target_context("gpt-6-luna"):
            return await select_external_text_worker(
                select,
                path="/v1/responses",
                model="gpt-6-luna",
                pinned=False,
                internal=True,
                allow_internal_fallback=True,
                snapshot=_snapshot,
                needs_multimodal=False,
            )

    selected, effective_model = __import__("asyncio").run(run())
    assert selected == "ext-worker"
    assert effective_model == "gpt-5.6-sol"
    assert seen == ["gpt-6-luna", "gpt-5.6-sol"]


def test_internal_request_does_not_fallback_without_explicit_web_chat_allowance():
    async def select():
        raise _unavailable("gpt-6-luna")

    async def run():
        with model_target_context("gpt-6-luna"):
            return await select_external_text_worker(
                select, path="/v1/responses", model="gpt-6-luna",
                pinned=False, internal=True, snapshot=_snapshot,
                needs_multimodal=False,
            )

    import asyncio
    try:
        asyncio.run(run())
    except HTTPException as error:
        assert error.detail["code"] == "model_not_available"
    else:
        raise AssertionError("internal fallback must remain opt-in")


def test_pinned_worker_and_disabled_fallback_do_not_silently_reroute():
    async def select():
        raise _unavailable("gpt-6-luna")

    async def run():
        with model_target_context("gpt-6-luna"):
            return await select_external_text_worker(
                select, path="/v1/responses", model="gpt-6-luna",
                pinned=True, internal=False, snapshot=_snapshot(disabled=["gpt-5.6-sol"]),
                needs_multimodal=False,
            )

    import asyncio
    try:
        asyncio.run(run())
    except HTTPException as error:
        assert error.detail["code"] == "model_not_available"
    else:
        raise AssertionError("pinned/disabled fallback must not reroute")

def test_server_selected_default_fallback_is_the_model_sent_to_the_browser_worker():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    main = (root / "app" / "main.py").read_text(encoding="utf-8")
    sender = (root / "app" / "v13_patch.py").read_text(encoding="utf-8")
    assert 'dispatch_options["_chat2api_server_routing_model"] = effective_model' in main
    assert '"model": effective_model' in main
    assert 'routing_model = _server_routing_model(target, options)' in sender
    assert 'options["model"] = routing_model' in sender
    assert 'free_route(client_id, routing_model)' in sender

