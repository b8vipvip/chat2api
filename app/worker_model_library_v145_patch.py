from __future__ import annotations

import inspect
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.routing import APIRoute, request_response

from . import admin as admin_module
from . import model_capability_routing_patch as model_routing
from .model_catalog import normalize_concrete_model_id
from .model_capability_evidence_v184 import project_capabilities

PATCH_ID = "worker-model-library-v145"
PATCH_REVISION = 145
VALIDATION_REVISION = 145
STATIC_SPECIAL_MODELS: dict[str, dict[str, Any]] = {
    "gpt-image": {
        "id": "gpt-image",
        "object": "model",
        "created": 0,
        "owned_by": "chat2api",
        "label": "ChatGPT Images browser route",
        "capabilities": ["image-generation", "image-reference"],
        "clients": [],
        "source": "special-static",
    },
    "gpt-live": {
        "id": "gpt-live",
        "object": "model",
        "created": 0,
        "owned_by": "chat2api",
        "label": "ChatGPT Voice / GPT-Live route",
        "capabilities": ["voice-generation", "voice-conversation", "text"],
        "clients": [],
        "source": "special-static",
    },
    "gpt-live-mini": {
        "id": "gpt-live-mini",
        "object": "model",
        "created": 0,
        "owned_by": "chat2api",
        "label": "ChatGPT Voice / GPT-Live mini route",
        "capabilities": ["voice-generation", "voice-conversation", "text"],
        "clients": [],
        "source": "special-static",
    },
}



def _configured_default_model(registry: Any) -> str | None:
    """The admin's single persisted minimum-model setting, not a hardcoded Mini."""
    getter = getattr(registry, "legacy_minimum_model", None)
    return normalize_concrete_model_id(getter()) if callable(getter) else None


def _free_default_composer_eligible(registry: Any, client_id: str) -> bool:
    """A ready Free composer with no picker; this is NOT served-model proof."""
    item = getattr(registry, "clients", {}).get(str(client_id))
    metadata = getattr(item, "metadata", None) if item else None
    if not isinstance(metadata, dict):
        return False
    if str(metadata.get("account_type") or "").lower() != "free":
        return False
    if str(metadata.get("account_detection_confidence") or "").lower() not in {"medium", "high"}:
        return False
    if metadata.get("account_plan_confirmed") is not True:
        return False
    if metadata.get("account_model_control_present") is not False:
        return False
    checker = getattr(registry, "chatgpt_routing_ready", None)
    if not callable(checker):
        return False
    try:
        return bool(checker(client_id))
    except Exception:
        return False

def _free_default_route(registry: Any, client_id: str, model: str) -> bool:
    """One authority for Free default capability, catalog and dispatch intent."""
    configured = _configured_default_model(registry)
    return bool(configured and normalize_concrete_model_id(model) == configured
                and _free_default_composer_eligible(registry, client_id))


def _model_id(raw: Any) -> str | None:
    if isinstance(raw, dict):
        raw = raw.get("id") or raw.get("model") or raw.get("family")
    return normalize_concrete_model_id(raw)


def _validated_model_rows(registry: Any, client_id: str) -> list[dict[str, Any]]:
    client = getattr(registry, "clients", {}).get(str(client_id))
    metadata = getattr(client, "metadata", None) if client else None
    metadata = metadata if isinstance(metadata, dict) else {}
    try:
        validation_revision = int(metadata.get("model_validation_revision") or 0)
    except (TypeError, ValueError):
        validation_revision = 0
    if metadata.get("model_validation_state") != "validated" or validation_revision < VALIDATION_REVISION:
        return []
    values = metadata.get("models")
    if not isinstance(values, list):
        return []
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in values:
        if not isinstance(raw, dict) or raw.get("validated") is not True:
            continue
        try:
            revision = int(raw.get("validation_revision") or raw.get("validation_version") or 0)
        except (TypeError, ValueError):
            revision = 0
        if revision < VALIDATION_REVISION:
            continue
        model_id = _model_id(raw)
        if not model_id or model_id in STATIC_SPECIAL_MODELS or model_id in seen:
            continue
        seen.add(model_id)
        item = dict(raw)
        item["id"] = model_id
        item.setdefault("label", model_id)
        item.setdefault("capabilities", ["text"])
        item["source"] = "worker-validated"
        result.append(item)
    return result




def _selectable_observed_model_rows(registry: Any, client_id: str) -> list[dict[str, Any]]:
    """Live ChatGPT picker options, explicitly separate from verified models."""
    client = getattr(registry, "clients", {}).get(str(client_id))
    metadata = getattr(client, "metadata", None) if client else None
    if not isinstance(metadata, dict):
        return []
    try:
        revision = int(metadata.get("model_validation_revision") or 0)
    except (TypeError, ValueError):
        return []
    if revision < VALIDATION_REVISION or metadata.get("model_validation_state") not in {"discovered", "validated"}:
        return []
    observed = metadata.get("model_observed_choices")
    if not isinstance(observed, list):
        return []
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(observed):
        if not isinstance(raw, dict) or raw.get("selectable") is not True:
            continue
        model_id = _model_id(raw)
        if not model_id or model_id in STATIC_SPECIAL_MODELS or model_id in seen:
            continue
        seen.add(model_id)
        result.append({
            "id": model_id,
            "label": str(raw.get("label") or model_id)[:160],
            "source": "chatgpt-picker-observed",
            "validated": False,
            "selectable": True,
            "capabilities": ["text"],
            "picker_order": index,
            "observed_at": raw.get("observed_at"),
        })
    return result


def _selectable_observed_model_ids(registry: Any, client_id: str) -> set[str]:
    """Routing candidates, never a validated served-model catalog.

    Browser-side model switching must still verify the concrete selection.
    Pending/reconnected Workers must not reuse old observations.
    """
    return {str(row["id"]) for row in _selectable_observed_model_rows(registry, client_id)}


def _mark_pending(registry: Any, client_id: str, trigger: str) -> None:
    client = getattr(registry, "clients", {}).get(str(client_id))
    if not client:
        return
    metadata = getattr(client, "metadata", None)
    if not isinstance(metadata, dict):
        metadata = {}
        client.metadata = metadata
    metadata["models"] = []
    metadata["current_model"] = None
    metadata["model_validation_state"] = "pending"
    metadata["model_validation_trigger"] = trigger
    metadata["model_validation_revision"] = VALIDATION_REVISION
    metadata["model_validation_error"] = None


def _patch_console_terms() -> None:
    html = admin_module.ADMIN_HTML
    html = html.replace("模型广场", "模型库").replace("模型目录", "模型库")
    admin_module.ADMIN_HTML = html


def _replace_route_endpoint(route: APIRoute, endpoint: Callable[..., Any]) -> None:
    route.endpoint = endpoint
    route.dependant.call = endpoint
    route.app = request_response(route.get_route_handler())


def _pricing_by_model(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for raw in payload.get("data") or []:
        if not isinstance(raw, dict):
            continue
        model_id = normalize_concrete_model_id(raw.get("model_id") or raw.get("id"))
        if model_id:
            result[model_id] = dict(raw)
    return result


def _public_user_library(registry: Any, pricing_payload: dict[str, Any]) -> list[dict[str, Any]]:
    prices = _pricing_by_model(pricing_payload)
    rows: list[dict[str, Any]] = []
    for model in registry.model_catalog(online_only=True):
        if not isinstance(model, dict):
            continue
        model_id = str(model.get("id") or "").strip().lower()
        if not model_id:
            continue
        price = prices.get(model_id, {})
        capabilities = list(model.get("capabilities") or [])
        special = model_id in STATIC_SPECIAL_MODELS
        rows.append({
            "model_id": model_id,
            "name": str(price.get("name") or model.get("label") or model_id),
            "enabled": True,
            "input_usd_per_million": float(price.get("input_usd_per_million") or 0),
            "cached_input_usd_per_million": float(price.get("cached_input_usd_per_million") or 0),
            "output_usd_per_million": float(price.get("output_usd_per_million") or 0),
            "price_configured": bool(price),
            "source": str(model.get("source") or ("special-static" if special else "worker-validated")),
            "capabilities": capabilities,
            "capability_evidence": {
                "revision": (model.get("capability_evidence") or {}).get("revision"),
                "model_validation_state": (model.get("capability_evidence") or {}).get("model_validation_state"),
                "legacy_transport_alias": bool((model.get("capability_evidence") or {}).get("legacy_transport_alias")),
                "operations": {
                    name: {"state": details.get("state"),
                           "worker_count": len(details.get("workers") or []),
                           "model_specific_verified": details.get("model_specific_verified")}
                    for name, details in ((model.get("capability_evidence") or {}).get("operations") or {}).items()
                },
            },
            "available_workers": len(model.get("clients") or []),
            "validated": bool(model.get("validated")) if not special else None,
            "validated_at": model.get("validated_at"),
            "playground_eligible": bool(not special and model.get("validated") is True and "text" in capabilities),
            "selectable": bool(special or model.get("validated") is True or model.get("selectable") is True),
        })
    return rows


def _patch_user_console_routes(app: FastAPI, registry: Any) -> None:
    for route in list(app.routes):
        if not isinstance(route, APIRoute):
            continue
        methods = set(route.methods or set())
        if route.path == "/api/user/models" and "GET" in methods:
            base_endpoint = route.endpoint

            async def user_models_from_worker_library(request: Request, _base=base_endpoint):
                payload = _base(request)
                if inspect.isawaitable(payload):
                    payload = await payload
                if not isinstance(payload, dict):
                    return payload
                result = dict(payload)
                result["data"] = _public_user_library(registry, payload)
                result["library_authority"] = PATCH_ID
                result["library_revision"] = PATCH_REVISION
                result["normal_model_source"] = "worker-discovery-and-validation"
                return result

            _replace_route_endpoint(route, user_models_from_worker_library)

        if route.path == "/assets/chat2api-user-console-v104.js" and "GET" in methods:
            base_endpoint = route.endpoint

            async def user_console_js_model_library(_base=base_endpoint):
                response = _base()
                if inspect.isawaitable(response):
                    response = await response
                if not isinstance(response, Response):
                    return response
                text = bytes(getattr(response, "body", b"") or b"").decode("utf-8", errors="replace")
                text = text.replace("模型广场", "模型库")
                text = text.replace("可用模型与当前价格", "Worker 验证可用模型与当前价格")
                old = '$("playModel").innerHTML = state.models.length ? state.models.map((row) =>'
                new = 'const playModels = state.models.filter((row) => row.playground_eligible !== false);\n    $("playModel").innerHTML = playModels.length ? playModels.map((row) =>'
                text = text.replace(old, new)
                text = text.replace("每 1M Token · 管理员可调整", "每 1M Token · 模型可用性由 Worker 验证")
                headers = {
                    key: value
                    for key, value in response.headers.items()
                    if key.lower() not in {"content-length", "content-type"}
                }
                headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
                return Response(text, status_code=response.status_code, media_type="application/javascript", headers=headers)

            _replace_route_endpoint(route, user_console_js_model_library)


def install_worker_model_library_v145_patch(app: FastAPI) -> FastAPI:
    if getattr(app.state, "worker_model_library_v145_installed", False):
        return app

    registry = app.state.registry
    base_attach = registry.attach
    base_register = registry.register
    base_set_connection_enabled = registry.set_connection_enabled

    async def attach_with_validation_reset(client_id: str, websocket: Any) -> None:
        _mark_pending(registry, client_id, "connect")
        await base_attach(client_id, websocket)

    async def register_with_validation_reset(*args: Any, **kwargs: Any):
        client_id, token = await base_register(*args, **kwargs)
        _mark_pending(registry, client_id, "bind")
        await registry.save()
        return client_id, token

    async def set_connection_enabled_with_validation_reset(client_id: str, enabled: bool):
        if enabled:
            _mark_pending(registry, client_id, "enable")
        item = await base_set_connection_enabled(client_id, enabled)
        if enabled:
            await registry.save()
        return item

    def client_models_validated(client_id: str) -> list[dict[str, Any]]:
        return _validated_model_rows(registry, client_id)

    def supports_model_strict(client_id: str, model_id: str) -> bool:
        # The explicit page-default route requires no model selection. Worker
        # readiness and transport health are checked by the scheduler.
        if str(model_id).strip().lower() == "default":
            return True
        model = normalize_concrete_model_id(model_id)
        if not model:
            return False
        if model in STATIC_SPECIAL_MODELS:
            return True
        if _free_default_route(registry, client_id, model):
            return True
        return (
            any(str(item.get("id") or "") == model for item in _validated_model_rows(registry, client_id))
            or model in _selectable_observed_model_ids(registry, client_id)
        )

    def model_library(online_only: bool = True) -> list[dict[str, Any]]:
        catalog = {key: {**value, "clients": []} for key, value in STATIC_SPECIAL_MODELS.items()}
        if online_only:
            client_ids = [client_id for client_id in registry.online_client_ids() if registry.chatgpt_routing_ready(client_id)]
        else:
            client_ids = [client_id for client_id, item in registry.clients.items() if getattr(item, "connection_enabled", False)]
        default_model = _configured_default_model(registry)
        validated_by_worker = {
            client_id: {str(row["id"]): row for row in _validated_model_rows(registry, client_id)}
            for client_id in client_ids
        }
        observed_by_worker = {
            client_id: _selectable_observed_model_rows(registry, client_id)
            for client_id in client_ids
        }
        for client_id in client_ids:
            for special_id in STATIC_SPECIAL_MODELS:
                special = catalog[special_id]
                if client_id not in special["clients"]:
                    special["clients"].append(client_id)
            if default_model and _free_default_route(registry, client_id, default_model):
                entry = catalog.setdefault(default_model, {
                    "id": default_model,
                    "object": "model",
                    "created": 0,
                    "owned_by": "chat2api",
                    "label": default_model + " · Free 页面默认（未经响应验证）",
                    "capabilities": ["text"],
                    "clients": [],
                    "compatibility_clients": [],
                    "source": "free-default-compatibility-unverified",
                    "validated": False,
                    "selectable": False,
                })
                if client_id not in entry["clients"]:
                    entry["clients"].append(client_id)
                entry.setdefault("compatibility_clients", []).append(client_id)
            for model in observed_by_worker[client_id]:
                model_id = str(model["id"])
                entry = catalog.setdefault(model_id, {
                    "id": model_id,
                    "object": "model",
                    "created": 0,
                    "owned_by": "chatgpt",
                    "label": model.get("label") or model_id,
                    "capabilities": ["text"],
                    "clients": [],
                    "observed_clients": [],
                    "source": "chatgpt-picker-observed",
                    "validated": False,
                    "selectable": True,
                    "picker_order": int(model.get("picker_order") or 0),
                })
                if client_id not in entry["clients"]:
                    entry["clients"].append(client_id)
                entry.setdefault("observed_clients", [])
                if client_id not in entry["observed_clients"]:
                    entry["observed_clients"].append(client_id)
                entry["selectable"] = True
                order = int(model.get("picker_order") or 0)
                current_order = entry.get("picker_order")
                if current_order is None or order < int(current_order):
                    entry["picker_order"] = order
                if entry.get("validated") is not True:
                    entry.update(
                        label=model.get("label") or model_id,
                        source="chatgpt-picker-observed",
                        validated=False,
                        capabilities=["text"],
                    )
            for model in validated_by_worker[client_id].values():
                model_id = str(model["id"])
                entry = catalog.setdefault(
                    model_id,
                    {
                        "id": model_id,
                        "object": "model",
                        "created": 0,
                        "owned_by": "chat2api",
                        "label": model.get("label") or model_id,
                        "capabilities": model.get("capabilities") or ["text"],
                        "family": model.get("family") or model_id,
                        "reasoning": model.get("reasoning"),
                        "reasoning_efforts": model.get("reasoning_efforts") or [],
                        "clients": [],
                        "source": "worker-validated",
                        "validated": True,
                    },
                )
                if entry.get("source") == "free-default-compatibility-unverified" or entry.get("validated") is not True:
                    entry.update(source="worker-validated", validated=True,
                                 selectable=True, label=model.get("label") or model_id)
                if client_id not in entry["clients"]:
                    entry["clients"].append(client_id)
                # The visible model's capability list is the union of distinct
                # validated Worker reports, not the first Worker's assumptions.
                # Per-operation Worker evidence below prevents the union from
                # being interpreted as capability support on every Worker.
                entry["capabilities"] = sorted(set(entry.get("capabilities") or []) | set(model.get("capabilities") or ["text"]))
                if model.get("validated_at"):
                    entry["validated_at"] = model.get("validated_at")
                if model.get("selected"):
                    entry["selected_on"] = client_id
        for entry in catalog.values():
            entry["capability_evidence"] = project_capabilities(
                registry, entry, validated_by_worker,
                special_model=str(entry["id"]) in STATIC_SPECIAL_MODELS,
            )
        special_order = {"gpt-image": 0, "gpt-live": 1, "gpt-live-mini": 2}
        def picker_sort_key(item: dict[str, Any]) -> tuple[int, int, str]:
            model_id = str(item.get("id") or "")
            if model_id in special_order:
                return (2, special_order[model_id], model_id)
            order = item.get("picker_order")
            if isinstance(order, int):
                return (0, order, model_id)
            return (1, 10_000, model_id)
        return sorted(catalog.values(), key=picker_sort_key)

    def is_library_text_model(model: str) -> bool:
        value = str(model or "").strip().lower()
        return bool(value) and value not in STATIC_SPECIAL_MODELS

    def compatible_strict(registry_obj: Any, client_id: str, model: str) -> bool:
        checker = getattr(registry_obj, "chatgpt_routing_ready", None)
        if callable(checker):
            try:
                if not bool(checker(client_id)):
                    return False
            except Exception:
                return False
        # Generation transport is a physical health gate, not a competing
        # model capability authority. Keep it when replacing the old resolver.
        health = getattr(registry_obj, "generation_backend_routable", None)
        if callable(health) and not health(client_id):
            return False
        value = str(model or "").strip().lower()
        if value in STATIC_SPECIAL_MODELS:
            return True
        # The management overlay may disable a concrete model after this
        # library is installed. Consult its current public authority, not
        # the captured pre-management function.
        supports = getattr(registry_obj, "supports_model", None)
        return bool(supports(client_id, value)) if callable(supports) else supports_model_strict(client_id, value)

    registry.attach = attach_with_validation_reset
    registry.register = register_with_validation_reset
    registry.set_connection_enabled = set_connection_enabled_with_validation_reset
    registry.client_models = client_models_validated
    registry.supports_model = supports_model_strict
    registry.is_free_default_route = lambda client_id, model: _free_default_route(registry, client_id, model)
    registry.configured_free_default_model = lambda: _configured_default_model(registry)
    registry.model_catalog = model_library
    model_routing._is_dynamic_text_model = is_library_text_model
    model_routing._compatible = compatible_strict
    _patch_console_terms()
    _patch_user_console_routes(app, registry)

    app.state.worker_model_library_v145_installed = True
    app.state.worker_model_library_revision = PATCH_REVISION
    app.state.worker_model_library_authority = PATCH_ID
    return app


__all__ = [
    "PATCH_ID",
    "PATCH_REVISION",
    "VALIDATION_REVISION",
    "STATIC_SPECIAL_MODELS",
    "_configured_default_model",
    "_free_default_composer_eligible",
    "_free_default_route",
    "_validated_model_rows",
    "_mark_pending",
    "install_worker_model_library_v145_patch",
]
