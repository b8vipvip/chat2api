from __future__ import annotations

import json
import secrets
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Awaitable, Callable

from fastapi import FastAPI, HTTPException

from . import mini_multimodal_quota_patch as mini_quota
from . import v13_patch


PATCH_ID = "model-capability-routing-v3-dynamic"
# Compatibility constants are kept for older patches/tests. Routing is no longer
# limited to this static set: every text model advertised by a ready Worker is a
# first-class route target.
PAID_TEXT_MODELS = {"gpt-5.6-sol", "gpt-5.5"}
MINI_MODEL = "gpt-5.5-mini"
SPECIAL_MODELS = {"default", "chatgpt-web", "gpt-image", "gpt-live", "gpt-live-mini"}
_MODEL_CONTEXT: ContextVar[dict[str, Any] | None] = ContextVar(
    "chat2api_model_capability_routing_context",
    default=None,
)

@contextmanager
def model_target_context(
    model: str, *, needs_multimodal: bool = False, web_chat_request: bool = False,
    requested_model: str | None = None, server_default_mapping: bool = False,
):
    """Expose the server-owned routed model and request-scoped routing policy."""
    target = {
        "model": str(model or "").strip().lower(),
        "needs_multimodal": bool(needs_multimodal),
        "web_chat_request": bool(web_chat_request),
    }
    if requested_model is not None:
        target["requested_model"] = str(requested_model)
    if server_default_mapping:
        target["server_default_mapping"] = True
    local_token = _MODEL_CONTEXT.set(target)
    historical_token = v13_patch._target_context.set(target)
    try:
        yield target
    finally:
        v13_patch._target_context.reset(historical_token)
        _MODEL_CONTEXT.reset(local_token)



def _account_type(registry: Any, client_id: str) -> str:
    item = registry.clients.get(str(client_id))
    metadata = getattr(item, "metadata", None) if item else None
    value = str((metadata or {}).get("account_type") or "unknown").strip().lower()
    if value in {"plus", "pro"}:
        return value
    if value == "paid":
        # Historical Bridges reported all subscriptions as paid. Treat that as
        # Plus for routing/presentation compatibility until the Bridge can
        # distinguish a Pro account explicitly.
        return "plus"
    return value if value == "free" else "unknown"


def _advertised_models(registry: Any, client_id: str) -> set[str]:
    try:
        values = registry.client_models(client_id)
    except Exception:
        values = []
    result: set[str] = set()
    for value in values or []:
        if isinstance(value, dict):
            raw = value.get("id") or value.get("model") or value.get("family") or ""
        else:
            raw = value
        model_id = str(raw or "").strip().lower()
        if model_id:
            result.add(model_id)
    return result


def _is_dynamic_text_model(model: str) -> bool:
    value = str(model or "").strip().lower()
    return bool(value) and value not in SPECIAL_MODELS


def _compatible(registry: Any, client_id: str, model: str) -> bool:
    checker = getattr(registry, "chatgpt_routing_ready", None)
    if callable(checker):
        try:
            if not bool(checker(client_id)):
                return False
        except Exception:
            return False
    else:
        item = getattr(registry, "clients", {}).get(str(client_id))
        metadata = getattr(item, "metadata", None) if item else None
        from .login_readiness import chatgpt_routing_ready
        if not chatgpt_routing_ready(metadata):
            return False

    model = str(model or "").strip().lower()
    account = _account_type(registry, client_id)
    advertised = _advertised_models(registry, client_id)

    if model == MINI_MODEL:
        if model in advertised:
            return True
        if account == "free":
            return not advertised or "gpt-5.5" in advertised
        return not advertised or "gpt-5.5" in advertised

    if _is_dynamic_text_model(model):
        # The browser's live model picker is the capability authority. A Worker
        # that explicitly advertises a model may serve it even if an older plan
        # detector still says free/paid. This prevents stale account metadata
        # from rejecting a real Plus/Pro capability and makes future models work
        # without a server release.
        if advertised:
            return model in advertised
        # No catalog means an old Bridge. Preserve the historical paid-family
        # fallback only for models we already knew; unknown future models require
        # positive discovery so they cannot be sent blindly.
        if model in PAID_TEXT_MODELS:
            return account != "free"
        return False

    return True


def _model_admission_evidence(registry: Any, client_id: str, model: str) -> dict[str, Any]:
    from .model_catalog import normalize_model_id
    item = getattr(registry, "clients", {}).get(client_id)
    metadata = getattr(item, "metadata", None) or {}
    if not isinstance(metadata, dict):
        metadata = {}
    getter = getattr(registry, "configured_free_default_model", None)
    configured = getter() if callable(getter) else None
    supports = getattr(registry, "supports_model", None)
    health = getattr(registry, "generation_backend_routable", None)
    ready = getattr(registry, "chatgpt_routing_ready", None)
    return {
        "client_id": client_id,
        "account_type": _account_type(registry, client_id),
        "configured_free_default_model": configured,
        "requested_matches_free_default": bool(configured and normalize_model_id(model) == configured),
        "account_plan_confirmed": metadata.get("account_plan_confirmed") is True,
        "account_detection_confidence": metadata.get("account_detection_confidence"),
        "account_model_control_present": metadata.get("account_model_control_present"),
        "model_validation_state": metadata.get("model_validation_state"),
        "model_validation_error": metadata.get("model_validation_error"),
        "catalog_supports_model": bool(supports(client_id, model)) if callable(supports) else None,
        "login_ready": bool(ready(client_id)) if callable(ready) else None,
        "generation_backend_ready": bool(health(client_id)) if callable(health) else None,
        "verified_ready_windows": metadata.get("worker_pool_ready_windows"),
    }


def _description(registry: Any, client_id: str) -> str:
    account = _account_type(registry, client_id)
    models = sorted(_advertised_models(registry, client_id))
    return f"{client_id}[account={account}, models={','.join(models) or 'unknown'}]"


def _idle_compatible(registry: Any, model: str, *, needs_multimodal: bool = False) -> list[str]:
    online = list(registry.online_client_ids())
    if not online:
        raise ConnectionError("No Chrome extension is online. Open Chrome with a paired chat2api extension.")
    compatible = [client_id for client_id in online if _compatible(registry, client_id, model)]
    if needs_multimodal:
        # Free file/vision quota belongs to the account, not to the retired
        # gpt-5.5-mini model name. Apply it to the configured default too.
        available = [client_id for client_id in compatible
                     if _account_type(registry, client_id) != "free"
                     or mini_quota._multimodal_available(registry, client_id)]
        if compatible and not available:
            raise ConnectionError(f"All compatible Free Workers for {model} have file/vision quota cooling down")
        compatible = available
    remaining = getattr(registry, "rate_limit_remaining_seconds", None)
    if callable(remaining) and compatible:
        # A Free Worker can look logged-in and model-compatible while ChatGPT
        # rejects every generation. Exclude it BEFORE selecting a sticky route.
        # Never choose the same cooling Worker merely because its timer expired
        # on the previous failed request.
        cooling = {client_id: max(0.0, float(remaining(client_id))) for client_id in compatible}
        eligible = [client_id for client_id in compatible if cooling[client_id] <= 0]
        if not eligible:
            retry_seconds = max(1, int(min(cooling.values()) + 0.999))
            raise ConnectionError(
                f"All compatible ChatGPT Workers for {model} are rate limited; "
                f"retry after {retry_seconds}s or use a healthy compatible Worker"
            )
        compatible = eligible
    busy_clients = getattr(registry, "busy_clients", set())
    idle = [client_id for client_id in compatible if client_id not in busy_clients]
    if idle:
        return idle
    # The canonical v58 server scheduler queues requests for busy Workers.
    # It must never queue behind a Worker already known to be quota limited.
    return compatible


def _select_mini(registry: Any, *, needs_multimodal: bool) -> str:
    eligible = _idle_compatible(registry, MINI_MODEL)
    if not eligible:
        raise ConnectionError("No compatible Chrome extension is available for gpt-5.5-mini")
    free = [client_id for client_id in eligible if _account_type(registry, client_id) == "free"]
    fallback = [client_id for client_id in eligible if _account_type(registry, client_id) != "free"]
    if not needs_multimodal:
        candidates = free or fallback
        if candidates:
            return secrets.choice(candidates)
        raise ConnectionError("No compatible Chrome extension is available for gpt-5.5-mini")
    free_ready = [client_id for client_id in free if mini_quota._multimodal_available(registry, client_id)]
    if free_ready:
        return secrets.choice(free_ready)
    if fallback:
        return secrets.choice(fallback)
    cooling_free = [client_id for client_id in free if not mini_quota._multimodal_available(registry, client_id)]
    if cooling_free:
        restore_times = sorted(
            value for value in (mini_quota._cooldown_until_ms(registry, client_id) for client_id in cooling_free) if value > 0
        )
        restore = mini_quota._iso_from_ms(restore_times[0]) if restore_times else None
        raise ConnectionError(
            "All available ChatGPT Free gpt-5.5-mini vision/file quotas are cooling down"
            + (f" until {restore}" if restore else "")
        )
    raise ConnectionError("No compatible Chrome extension is available for gpt-5.5-mini multimodal input")


class _ModelRequestContextMiddleware:
    """Own the final model target around the actual API endpoint call."""

    def __init__(self, app: Callable[..., Awaitable[None]]) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive, send) -> None:
        path = scope.get("path")
        if (
            scope.get("type") != "http"
            or scope.get("method") != "POST"
            or path not in {
                "/v1/chat/completions",
                "/v1/images/generations",
                # Mode 1 invokes the same Chat Completions handler directly
                # under the account-session/shared-Key adapter. It must still
                # receive the exact requested-model context so Worker
                # capability routing and user/shared-key entitlements apply.
                "/api/user/chat/completions",
            }
        ):
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                # The request body is incomplete. Do not dispatch it downstream:
                # the endpoint could otherwise parse a partial payload and reserve
                # Worker capacity for a request the caller has already abandoned.
                return
            chunks.append(bytes(message.get("body") or b""))
            if not message.get("more_body", False):
                break
        raw = b"".join(chunks)
        sent_body = False

        async def replay_receive():
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": raw, "more_body": False}
            return await receive()

        target: dict[str, Any] | None = None
        if path == "/v1/images/generations":
            # The Images endpoint currently dispatches the server-owned
            # gpt-image model; never let an optional client body field select
            # a different entitlement target for this route.
            target = {"model": "gpt-image", "needs_multimodal": False}
        else:
            try:
                payload = json.loads(raw.decode("utf-8")) if raw else {}
                if isinstance(payload, dict):
                    raw_model = str(payload.get("model") or "").strip().lower()
                    try:
                        target = dict(v13_patch._target_from_payload(payload))
                    except (ValueError, TypeError, KeyError):
                        target = {}
                    if raw_model:
                        target["model"] = raw_model
                    target["needs_multimodal"] = bool(target.get("needs_multimodal")) or mini_quota._needs_multimodal(payload)
            except (UnicodeDecodeError, ValueError, TypeError):
                target = None
        if target is not None:
            # Web Chat requests are pool-routed independently of the API Key
            # that authenticates the account. Mode 2 plugin calls use a
            # dedicated key but must obey the same no-affinity rule.
            target["web_chat_request"] = bool(
                path == "/api/user/chat/completions"
                or scope.get("chat2api_mode1_web_chat") is True
                or scope.get("chat2api_plugin_execution") is True
            )
        local_token = _MODEL_CONTEXT.set(target)
        historical_token = v13_patch._target_context.set(target)
        try:
            await self.app(scope, replay_receive, send)
        finally:
            v13_patch._target_context.reset(historical_token)
            _MODEL_CONTEXT.reset(local_token)


def install_model_capability_routing_patch(app: FastAPI) -> FastAPI:
    if getattr(app.state, "model_capability_routing_patch_installed", False):
        return app
    registry = app.state.registry
    base_resolve_client = registry.resolve_client

    def resolve_unpinned_default() -> str:
        """Resolve a page-default Worker without API-Key affinity."""
        routing_context = getattr(registry, "routing_key_context", None)
        resolver = getattr(registry, "resolve_client", None)
        try:
            token = routing_context.set(None) if callable(getattr(routing_context, "set", None)) else None
        except Exception:
            token = None
        try:
            # Preserve late-bound resolver instrumentation and test adapters,
            # while avoiding recursion through our own wrapper.
            if callable(resolver) and resolver is not resolve_client_with_model_capability:
                return resolver(None)
            return base_resolve_client(None)
        finally:
            if token is not None:
                routing_context.reset(token)

    def resolve_client_with_model_capability(requested: str | None) -> str:
        target = _MODEL_CONTEXT.get() or v13_patch._target_context.get() or {}
        model = str(target.get("model") or "").strip().lower()
        web_chat_request = target.get("web_chat_request") is True
        # Ignore both explicit client_id hints and historical per-key routing
        # for Web Chat. A user API Key grants model access, not device affinity.
        if web_chat_request:
            requested = None
        if not _is_dynamic_text_model(model):
            if not web_chat_request:
                return base_resolve_client(requested)
            # Web Chat has no device affinity. Prefer a physically idle,
            # ChatGPT-ready Worker instead of letting the random default
            # resolver select a Worker already leased by another request.
            broker = getattr(app.state, "broker", None)
            broker_leases = getattr(broker, "client_requests", {})
            busy = set(getattr(registry, "busy_clients", set()) or set())
            if isinstance(broker_leases, dict):
                busy.update(str(client_id) for client_id in broker_leases)
            online = list(registry.online_client_ids())
            ready = [
                client_id for client_id in online
                if client_id not in busy and registry.chatgpt_routing_ready(client_id)
            ]
            remaining = getattr(registry, "rate_limit_remaining_seconds", None)
            if callable(remaining):
                ready = [
                    client_id for client_id in ready
                    if max(0.0, float(remaining(client_id) or 0)) <= 0
                ]
            if ready:
                return secrets.choice(ready)
            return resolve_unpinned_default()
        if requested:
            selected = base_resolve_client(requested)
            if not _compatible(registry, selected, model):
                raise HTTPException(
                    status_code=400,
                    detail={
                        "code": "worker_model_incompatible",
                        "model": model,
                        "message": f"Requested Worker is not compatible with {model}: {_description(registry, selected)}",
                    },
                )
            if model == MINI_MODEL and bool(target.get("needs_multimodal")):
                if _account_type(registry, selected) == "free" and not mini_quota._multimodal_available(registry, selected):
                    until_ms = mini_quota._cooldown_until_ms(registry, selected)
                    raise LookupError(
                        "Requested ChatGPT Free extension has gpt-5.5-mini vision/file quota cooling down"
                        + (f" until {mini_quota._iso_from_ms(until_ms)}" if until_ms else "")
                    )
            return selected
        if model == MINI_MODEL:
            return _select_mini(registry, needs_multimodal=bool(target.get("needs_multimodal")))
        try:
            eligible = _idle_compatible(registry, model, needs_multimodal=bool(target.get("needs_multimodal")))
        except ConnectionError as error:
            # No compatible model is a stable client-side mismatch; do not let
            # SDKs retry the same unsupported model as a transient 503.
            if str(error).startswith("No online Worker advertises requested model "):
                raise HTTPException(
                    status_code=400,
                    detail={"code": "model_not_available", "model": model, "message": str(error)},
                ) from error
            raise
        if not eligible:
            if model == "default":
                raise ConnectionError("No ChatGPT-ready Chrome extension is available for the current page model.")
            online_idle = list(registry.online_client_ids())
            evidence = [_model_admission_evidence(registry, client_id, model) for client_id in online_idle[:20]]
            # Model compatibility and generation connectivity are separate
            # gates: a supported model on an unhealthy transport is retryable,
            # not a permanent unsupported-model HTTP 400.
            if any(row["catalog_supports_model"] and row["generation_backend_ready"] is False for row in evidence):
                raise HTTPException(status_code=503, detail={
                    "code": "worker_generation_backend_unavailable", "model": model,
                    "message": "A compatible Worker exists, but its generation backend is temporarily unhealthy.",
                    "worker_model_admission": evidence,
                })
            # The configured Free alias has no concrete picker. Pending
            # account evidence after reconnect is transient; a different or
            # disabled concrete model still receives the normal HTTP 400.
            if any(row["requested_matches_free_default"]
                   and row["account_type"] in {"free", "unknown"}
                   and row["account_model_control_present"] is not True
                   and (not row["account_plan_confirmed"]
                        or row["account_detection_confidence"] not in {"medium", "high"}
                        or row["account_model_control_present"] is None
                        or row["login_ready"] is False)
                   for row in evidence):
                raise HTTPException(status_code=503, detail={
                    "code": "worker_free_default_evidence_pending", "model": model,
                    "message": "Configured Free default model is awaiting current account/composer evidence.",
                    "worker_model_admission": evidence,
                })
            available = "; ".join(_description(registry, client_id) for client_id in online_idle)
            message = (
                f"No online Worker advertises requested model {model}. Available: {available or 'none'}. "
                "Refresh/login the Worker so its live ChatGPT model catalog is reported."
            )
            raise HTTPException(
                status_code=400,
                detail={"code": "model_not_available", "model": model, "message": message,
                        "worker_model_admission": evidence},
            )
        key_id = None if web_chat_request else registry.routing_key_context.get()
        if key_id:
            previous = registry.api_key_routes.get(key_id)
            if previous in eligible:
                return previous
        selected = secrets.choice(eligible)
        if not web_chat_request:
            registry._remember_route(key_id, selected)
        return selected

    registry.resolve_client = resolve_client_with_model_capability
    app.add_middleware(_ModelRequestContextMiddleware)
    app.state.model_capability_routing_patch_installed = True
    app.state.model_capability_routing_patch_id = PATCH_ID
    return app
