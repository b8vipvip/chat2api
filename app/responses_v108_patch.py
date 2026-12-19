from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
import uuid
from collections import OrderedDict
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .api_keys import ApiPrincipal
from .responses_multimodal_input_v183 import needs_multimodal, resolve_responses_attachments, unsupported_input_content_types
from .media_handoff import StreamMediaMarkerGate
from .token_usage import usage_for
from .telemetry import DuplicateRequestIdentity
from .model_catalog import model_transport_id


PATCH_REVISION = 108
SUPPORTED_NATIVE_TOOLS = {"web_search", "web_search_preview"}


def _error(
    message: str, *, status_code: int = 400, param: str | None = None,
    code: str | None = None, chat2api: dict[str, Any] | None = None,
) -> JSONResponse:
    if status_code == 400:
        # Older request-history instrumentation stored only "HTTP 400".
        # Record a stable reason category, never a raw prompt or tool schema.
        description = str(message or "").lower()
        if "input must contain text" in description:
            reason = "input-empty-or-unsupported-shape"
        elif "valid json" in description:
            reason = "invalid-json"
        elif "json object" in description:
            reason = "invalid-body-type"
        elif "tools must be an array" in description:
            reason = "invalid-tools-array"
        elif "each tool must be an object" in description:
            reason = "invalid-tool-object"
        elif "tool.type is required" in description:
            reason = "missing-tool-type"
        elif "currently supports native chatgpt" in description:
            reason = "unsupported-tool-type"
        else:
            reason = "other-input-validation"
        logging.getLogger("chat2api.responses_validation").warning(
            "Responses HTTP 400 reason=%s param=%s code=%s",
            reason, str(param or "-")[:40], str(code or "-")[:64],
        )
    payload: dict[str, Any] = {
        "error": {
            "message": message,
            "type": "invalid_request_error" if status_code < 500 else "server_error",
            "param": param,
            "code": code,
        }
    }
    if isinstance(chat2api, dict) and chat2api:
        payload["chat2api"] = chat2api
    return JSONResponse(payload, status_code=status_code)


_WORKER_ERROR_CONTEXT_KEYS = (
    "response_boundary_guard", "response_boundary_echo_unverified",
    "response_boundary_prompt_echo_removed", "response_integrity_guard",
    "network_stream_unverified_end", "network_unverified_provisional_terminal_seen",
    "network_unverified_fail_closed_after_page_idle",
    "network_unverified_image_creation_requested", "network_unverified_wait_policy",
    "network_unverified_idle_failure_grace_ms", "network_unverified_elapsed_ms",
    "network_unverified_page_working", "network_unverified_generation_control",
    "network_unverified_transport_error_seen", "network_terminal_transport_error",
    "network_terminal_stream_matches_response", "native_message_identity_bound",
    "native_message_identity_reason", "native_reply_scope_bound",
    "native_identity_abort_base_gates_satisfied", "native_identity_abort_candidate_seen",
    "native_identity_abort_candidate_stable_ms", "native_identity_abort_final_capture_attempted",
    "native_boundary_candidate_kind", "native_boundary_candidate_chars",
    "native_final_capture_committed", "native_chunk_complete", "native_transport_ack_error",
)


def _worker_error_context(diagnostics: Any) -> dict[str, Any]:
    if not isinstance(diagnostics, dict):
        return {}
    return {key: diagnostics[key] for key in _WORKER_ERROR_CONTEXT_KEYS if key in diagnostics}


def _supplied_token(request: Request) -> str:
    authorization = str(request.headers.get("authorization") or "").strip()
    supplied = str(request.headers.get("x-api-key") or "").strip()
    if authorization.lower().startswith("bearer "):
        supplied = authorization[7:].strip()
    return supplied


async def _authenticate(app: FastAPI, request: Request, *, allow_images_only: bool = False) -> ApiPrincipal:
    supplied = _supplied_token(request)
    if not supplied:
        raise HTTPException(status_code=401, detail="Missing API key")
    config = app.state.settings
    if config.api_key and secrets.compare_digest(supplied, config.api_key):
        return ApiPrincipal(key_id="master", name="CHAT2API_API_KEY", kind="master", scopes=("admin", "chat", "models", "files", "images"))
    principal = await app.state.api_keys.authenticate(supplied)
    if not principal:
        raise HTTPException(status_code=401, detail="Invalid or disabled API key")
    if "chat" not in principal.scopes and "admin" not in principal.scopes:
        if not (allow_images_only and "images" in principal.scopes):
            raise HTTPException(status_code=403, detail="API key does not have chat scope")
    # The caller must separately verify this is *only* an image tool request
    # before an images-only Key may pass to the Images executor.
    return principal


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    chunks: list[str] = []
    for item in content:
        if isinstance(item, str):
            chunks.append(item)
        elif isinstance(item, dict) and str(item.get("type") or "") in {"input_text", "output_text", "text"}:
            chunks.append(str(item.get("text") or ""))
    return "".join(chunks)


def _input_prompt(body: dict[str, Any]) -> str:
    sections: list[str] = []
    instructions = str(body.get("instructions") or "").strip()
    if instructions:
        sections.append(f"Developer instructions:\n{instructions}")
    value = body.get("input", "")
    if isinstance(value, str):
        if value.strip():
            sections.append(value.strip())
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                if item.strip():
                    sections.append(item.strip())
                continue
            if not isinstance(item, dict):
                continue
            kind = str(item.get("type") or "message")
            if kind in {"message", "input_message", "easy_input_message"}:
                text = _content_text(item.get("content"))
                if text.strip():
                    sections.append(f"{str(item.get('role') or 'user')}: {text.strip()}")
            elif kind == "function_call_output":
                output = item.get("output")
                if isinstance(output, (dict, list)):
                    output = json.dumps(output, ensure_ascii=False)
                sections.append(f"Tool output for {str(item.get('call_id') or '')}:\n{str(output or '')}")
            elif kind == "function_call":
                sections.append("Previous function call: " + json.dumps({"call_id": item.get("call_id"), "name": item.get("name"), "arguments": item.get("arguments")}, ensure_ascii=False))
    prompt = "\n\n".join(part for part in sections if part.strip()).strip()
    if not prompt:
        raise ValueError("input must contain text")
    return prompt


def _tool_config(body: dict[str, Any]) -> tuple[list[str], bool]:
    raw = body.get("tools") or []
    if not isinstance(raw, list):
        raise ValueError("tools must be an array")
    native: list[str] = []
    unsupported: list[str] = []
    for tool in raw:
        if not isinstance(tool, dict):
            raise ValueError("each tool must be an object")
        kind = str(tool.get("type") or "").strip()
        if not kind:
            raise ValueError("tool.type is required")
        if kind in SUPPORTED_NATIVE_TOOLS:
            native.append("web_search")
        else:
            unsupported.append(kind)
    if unsupported:
        raise NotImplementedError(
            "Responses v108 currently supports native ChatGPT Web Search only; external tool types are reserved for the emulated tool bridge phase: "
            + ", ".join(sorted(set(unsupported)))
        )
    choice = body.get("tool_choice", "auto")
    force = choice == "required" or (isinstance(choice, dict) and str(choice.get("type") or "") in SUPPORTED_NATIVE_TOOLS)
    return list(dict.fromkeys(native)), force


def _decorate_prompt(prompt: str, native_tools: list[str], force: bool) -> str:
    if "web_search" not in native_tools:
        return prompt
    policy = "You MUST use ChatGPT's native web search tool before answering this request." if force else "ChatGPT native web search is available for this response. Use it when it is necessary to answer accurately."
    return f"{policy}\n\n{prompt}"


def _query(arguments: str) -> str:
    text = str(arguments or "").strip()
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) >= 2 and parts[0].strip().lower() in {"fast", "slow", "search", "image"}:
            return parts[1].strip()
    if text.startswith("search("):
        return text[7:].strip().strip("()").strip('"')
    return text[:4000]


def _sources(metadata: dict[str, Any]) -> list[dict[str, str]]:
    output: list[dict[str, str]] = []
    groups = metadata.get("search_result_groups") if isinstance(metadata, dict) else None
    if not isinstance(groups, list):
        return output
    for group in groups:
        entries = group.get("entries") if isinstance(group, dict) else None
        if not isinstance(entries, list):
            continue
        for item in entries:
            if not isinstance(item, dict) or not item.get("url"):
                continue
            output.append({"type": "url", "url": str(item["url"]), "title": str(item.get("title") or "")})
            if len(output) >= 50:
                return output
    return output


def _usage(prompt: str, text: str) -> dict[str, Any]:
    value = usage_for(prompt, text)
    return {
        "input_tokens": value.prompt_tokens,
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens": value.completion_tokens,
        "output_tokens_details": {"reasoning_tokens": 0},
        "total_tokens": value.total_tokens,
    }


def _web_item(call: dict[str, Any], include_sources: bool) -> dict[str, Any]:
    action: dict[str, Any] = {"type": "search", "query": _query(str(call.get("arguments") or ""))}
    if include_sources and call.get("sources"):
        action["sources"] = call["sources"]
    return {"id": str(call["item_id"]), "type": "web_search_call", "status": str(call.get("status") or "completed"), "action": action}


def _message_item(message_id: str, text: str, status: str = "completed") -> dict[str, Any]:
    return {"id": message_id, "type": "message", "status": status, "role": "assistant", "content": [{"type": "output_text", "text": text, "annotations": [], "logprobs": []}]}


def _store_response(
    app: FastAPI, response_id: str, response: dict[str, Any], owner_key_id: str,
    *, context_prompt: str = "", previous_response_id: str = "",
) -> None:
    """Store a bounded Responses object, owner, and private per-turn context."""
    store: OrderedDict[str, dict[str, Any]] = app.state.responses_v108_store
    owners: dict[str, str] = app.state.responses_v108_owners
    contexts = getattr(app.state, "responses_v108_context", None)
    if not isinstance(contexts, dict):
        contexts = {}
        app.state.responses_v108_context = contexts
    store[response_id] = response
    owners[response_id] = str(owner_key_id or "")
    contexts[response_id] = {
        "prompt": str(context_prompt or ""),
        "previous_response_id": str(previous_response_id or ""),
    }
    while len(store) > 256:
        evicted_id, _ = store.popitem(last=False)
        owners.pop(evicted_id, None)
        contexts.pop(evicted_id, None)


def _stored_turn_input(body: dict[str, Any], fallback_prompt: str) -> str:
    """Keep only this turn's input; Responses instructions are not inherited."""
    try:
        return _input_prompt({"input": body.get("input", "")})
    except ValueError:
        return str(fallback_prompt or "")


def _compose_previous_response_prompt(
    app: FastAPI, previous_response_id: str, owner_key_id: str, current_prompt: str,
) -> str:
    """Rebuild Responses API previous_response_id context without crossing API-key owners."""
    previous_id = str(previous_response_id or "").strip()
    if not previous_id:
        return current_prompt
    store = app.state.responses_v108_store
    owners = app.state.responses_v108_owners
    contexts = app.state.responses_v108_context
    turns: list[tuple[str, str]] = []
    seen: set[str] = set()
    cursor = previous_id
    # Bound both traversal and memory. A stored response already contains the
    # full preceding chain via its parent ID, so the newest 20 turns are enough
    # to preserve useful Codex continuation without unbounded prompt growth.
    while cursor and cursor not in seen and len(turns) < 20:
        seen.add(cursor)
        prior = store.get(cursor)
        if not isinstance(prior, dict) or owners.get(cursor) != str(owner_key_id or ""):
            raise LookupError("Previous response not found")
        context = contexts.get(cursor)
        if not isinstance(context, dict):
            raise LookupError("Previous response context is unavailable")
        turns.append((
            str(context.get("prompt") or ""),
            str(prior.get("output_text") or ""),
        ))
        cursor = str(context.get("previous_response_id") or "").strip()
    sections: list[str] = []
    for prior_prompt, prior_output in reversed(turns):
        if prior_prompt:
            sections.append("User: " + prior_prompt)
        if prior_output:
            sections.append("Assistant: " + prior_output)
    if current_prompt:
        sections.append("User: " + current_prompt)
    return "\n\n".join(sections)
def _response(response_id: str, body: dict[str, Any], prompt: str, text: str, output: list[dict[str, Any]], created_at: int, status: str = "completed") -> dict[str, Any]:
    return {
        "id": response_id,
        "object": "response",
        "created_at": created_at,
        "completed_at": int(time.time()) if status == "completed" else None,
        "status": status,
        "error": None,
        "incomplete_details": None,
        "instructions": body.get("instructions"),
        "max_output_tokens": body.get("max_output_tokens"),
        "model": str(body.get("model") or "gpt-5.6-sol"),
        "output": output,
        "parallel_tool_calls": bool(body.get("parallel_tool_calls", True)),
        "previous_response_id": body.get("previous_response_id"),
        "reasoning": body.get("reasoning") or {"effort": None, "summary": None},
        "store": bool(body.get("store", True)),
        "temperature": body.get("temperature"),
        "text": body.get("text") or {"format": {"type": "text"}},
        "tool_choice": body.get("tool_choice", "auto"),
        "tools": body.get("tools") or [],
        "top_p": body.get("top_p"),
        "truncation": body.get("truncation", "disabled"),
        "usage": _usage(prompt, text),
        "metadata": body.get("metadata") or {},
        "output_text": text,
    }


def _sse(event_type: str, sequence: int, **payload: Any) -> str:
    data = {"type": event_type, "sequence_number": sequence, **payload}
    return f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def _archive_response_media(app: FastAPI, request: Request, principal: ApiPrincipal,
                                  request_id: str, raw_text: str) -> tuple[str, list[dict[str, Any]]]:
    """Use the same owned-media store as Chat Completions and Images.

    The original URL stays in the OpenAI output_text; thumbnail URLs are an
    optional chat2api extension. The worker/broker retains terminal authority.
    """
    archive = getattr(app.state, "media_archive", None)
    if archive is None or not raw_text:
        return raw_text, []
    result, media = await asyncio.to_thread(
        archive.rewrite_markdown, raw_text, principal.key_id,
        request_id, str(request.base_url).rstrip("/"),
    )
    if "data:image/" in result:
        raise ValueError("Incomplete image data in Responses output")
    return result, media


def _worker_dispatch_options(
    requested_model: str, effective_model: str, timeout: int, native_tools: list[str],
) -> dict[str, Any]:
    """Carry server-authorized model fallback through the v13 Worker send boundary."""
    options: dict[str, Any] = {
        "auto_switch_text": False,
        "timeout_seconds": timeout,
        "model": "default",
        "server_requested_model": requested_model,
        "server_default_model": effective_model,
        "model_authority": {
            "requested_model": requested_model,
            "routed_model": effective_model,
            "transport_model": model_transport_id(effective_model) or effective_model,
            "source": "server-model-management-default",
        },
        "reasoning_effort": "default",
        "response_protocol": "responses-v108",
        "native_tools": native_tools,
        # Server-owned execution instruction; never accept this marker from
        # an external caller.
        "_chat2api_server_routing_model": "default",
    }
    return options


async def _dispatch(app: FastAPI, request: Request, body: dict[str, Any], principal: ApiPrincipal, prompt: str, native_tools: list[str], *, request_id_override: str | None = None, attachments: list[dict[str, object]] | None = None):
    registry = app.state.registry
    broker = app.state.broker
    # Lightweight registries used by embedded/test apps may not expose the
    # production busy-client set. Keep the dispatch contract consistent.
    if not hasattr(registry, "busy_clients"):
        registry.busy_clients = set()
    requested = str(body.get("client_id") or request.headers.get("x-chat2api-client") or "").strip() or None
    raw_id = str(request_id_override or request.headers.get("x-chat2api-request-id") or "").strip()
    request_id = raw_id if re.fullmatch(r"[A-Za-z0-9_-]{6,120}", raw_id) else "resp_req_" + uuid.uuid4().hex
    internal_repair = bool(request_id_override and request_id.startswith("resp_repair_"))
    requested_model = str(body.get("model") or "gpt-5.6-sol")
    effective_model = requested_model
    registry.set_routing_key(principal.key_id)
    from .model_capability_routing_patch import model_target_context
    from .model_catalog import normalize_concrete_model_id, model_transport_id

    management_snapshot = getattr(app.state, "worker_text_model_management_v146_snapshot", None)
    snapshot = management_snapshot() if callable(management_snapshot) else None
    if snapshot is None:
        # Compatibility for explicitly assembled legacy/test apps without the
        # model-management subsystem. Production entry always installs it.
        configured = normalize_concrete_model_id(requested_model)
        enabled = bool(configured)
    else:
        configured = normalize_concrete_model_id(
            snapshot.get("default_model") or snapshot.get("legacy_minimum_model")
        ) if isinstance(snapshot, dict) else None
        enabled = any(
            isinstance(row, dict) and row.get("id") == configured and row.get("enabled") is True
            and row.get("custom") is not True
            for row in (snapshot.get("data") or [])
        ) if configured else False
    if not configured or not enabled:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "default_model_not_configured",
                "message": "No enabled discovered Worker model is configured as the server default in Model Management.",
            },
        )

    async def resolve_worker():
        return registry.resolve_client(requested)

    try:
        with model_target_context(
            "default",
            needs_multimodal=bool(attachments) or needs_multimodal(body),
            web_chat_request=bool(
                request.scope.get("chat2api_mode1_web_chat") is True
                or request.scope.get("chat2api_plugin_execution") is True
            ),
        ):
            client_id = await resolve_worker()
        effective_model = configured
    except (KeyError, ConnectionError) as error:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "worker_unavailable",
                "message": "No eligible Worker is currently available for this API key; retry shortly.",
            },
            headers={"Retry-After": "2"},
        ) from error
    # Alias mapping is the normal routing contract, not an unavailable-model fallback.
    model_route_mapping = {
        "reason": "server_default_model_mapping",
        "requested_model": requested_model,
        "routing_model": effective_model,
        "worker_picker_selection": "skipped",
        "served_model_verified": False,
    }
    if not internal_repair and app.state.telemetry.get(request_id):
        raise HTTPException(
            status_code=409,
            detail={"code": "request_id_conflict", "message": "request_id already exists"},
        )
    try:
        state = await app.state.chat_request_service.reserve(request_id, client_id)
    except RuntimeError as error:
        reason = str(error)
        if "selected extension is busy with another request" in reason.casefold():
            raise HTTPException(
                status_code=429,
                detail={
                    "code": "worker_busy",
                    "message": "The selected Worker is processing another request; retry shortly.",
                },
                headers={"Retry-After": "2"},
            ) from error
        if "request id is already active" in reason.casefold():
            raise HTTPException(
                status_code=409,
                detail={"code": "request_id_conflict", "message": "request_id already exists"},
            ) from error
        if (
            "worker_capacity_queue_timeout" in reason.casefold()
            or "selected extension went offline while waiting in the canonical api queue" in reason.casefold()
        ):
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "worker_unavailable",
                    "message": "Worker capacity is temporarily unavailable; retry shortly.",
                },
                headers={"Retry-After": "2"},
            ) from error
        raise HTTPException(
            status_code=409,
            detail={"code": "request_admission_conflict", "message": "The request could not be admitted."},
        ) from error
    # Responses is metered by the outer Responses middleware, which writes the
    # authoritative terminal usage row under this same request_id. Reserve
    # before Worker dispatch so the shared TelemetryStore hook can commit or
    # release it from that terminal. Only the trusted internal tool-repair
    # override is non-billable; a caller-supplied request-id prefix is not.
    def release_wallet_admission_hold(reason: str) -> None:
        accounts = getattr(app.state, "user_accounts", None)
        billing = getattr(app.state, "user_billing", None)
        try:
            owner = accounts.owner_for_key(principal.key_id) if accounts is not None else None
            if owner and billing is not None:
                billing.release_reservation(request_id, str(owner), reason=reason)
        except Exception as release_error:
            logging.getLogger(__name__).warning(
                "Responses wallet hold cleanup failed request_id=%s error_type=%s",
                request_id, type(release_error).__name__,
            )

    from .quota_reservation_runtime_v1 import authorize_wallet_dispatch

    quota_reservation = None
    if not internal_repair:
        raw_output_budget = body.get("max_output_tokens")
        try:
            requested_output_budget = (
                0 if isinstance(raw_output_budget, bool)
                else max(0, int(raw_output_budget or 0))
            )
        except (TypeError, ValueError):
            requested_output_budget = 0
        try:
            from .quota_reservation_runtime_v1 import reserve_request_quota
            quota_reservation = await reserve_request_quota(
                app, request_id, principal, prompt,
                max(4096, requested_output_budget),
                model_id=str(body.get("model") or ""),
            )
        except Exception:
            await broker.release(request_id)
            raise
    trace_scope = getattr(request, "scope", None)
    trace = trace_scope.get("chat2api.responses_trace") if isinstance(trace_scope, dict) else None
    if isinstance(trace, dict):
        if not request_id_override:
            trace["worker_request_id"] = request_id
        attempts = trace.setdefault("worker_attempt_ids", [])
        if request_id not in attempts:
            attempts.append(request_id)
        trace["worker_client_id"] = client_id
        trace["routing_model"] = effective_model
        trace["model_route_mapping"] = model_route_mapping
    timeout = max(5, min(int(body.get("timeout") or app.state.settings.request_timeout_seconds), 3600))
    # A bounded tool-bridge correction is an internal browser attempt, not a
    # second billable Responses HTTP request. Initialize its own complete
    # diagnostic row so request history never shows anonymous '-' placeholders.
    # The outer Responses telemetry owner continues to own billing and the
    # caller-visible request terminal state.
    if request_id_override and request_id.startswith("resp_repair_"):
        await app.state.telemetry.upsert({
            "request_id": request_id,
            "parent_request_id": str(body.get("_chat2api_parent_request_id") or ""),
            "client_id": client_id,
            "worker_client_id": client_id,
            "api_key_name": principal.name,
            "auth_kind": principal.kind,
            "requested_model": str(body.get("model") or "gpt-5.6-sol"),
            "request_type": "responses-repair",
            "prompt_mode": "responses-tool-protocol-correction",
            "final_prompt": prompt,
            "final_prompt_chars": len(prompt),
            "prompt_chars": len(prompt),
            "attachments_count": 0,
            "stream": False,
            "status": "running",
            "diagnostics": {"internal_protocol_attempt": True,
                            "parent_request_id": str(body.get("_chat2api_parent_request_id") or "")},
        })
    scoped_attachments = [
        {**item, "request_id": request_id}
        for item in (attachments or [])
    ]
    if not (request_id_override and request_id.startswith("resp_repair_")):
        # Responses owns its Worker request ID too. Persist the exact owner,
        # assigned Worker and attachment set before dispatch so the extension
        # download endpoint can enforce the same request-scoped file grant as
        # Chat Completions and Images.
        try:
            await app.state.telemetry.upsert({
                "request_id": request_id,
                "client_id": client_id,
                "api_key_id": principal.key_id,
                "api_key_name": principal.name,
                "auth_kind": principal.kind,
                "requested_model": str(body.get("model") or "gpt-5.6-sol"),
                "request_type": "responses",
                "attachments_count": len(scoped_attachments),
                "input_file_ids": list(dict.fromkeys(
                    str(item.get("file_id") or "") for item in scoped_attachments
                    if item.get("file_id")
                )),
                "stream": bool(body.get("stream", False)),
                "prompt_mode": "responses",
                "prompt_chars": len(prompt),
                "completion_chars": 0,
                "status": "running",
                "usage": {},
                "timings": state.timings(),
                "diagnostics": {
                    "responses_v108_dispatch": True,
                    "model_route_mapping": model_route_mapping,
                },
                "error": None,
            }, create_only=True)
        except DuplicateRequestIdentity as error:
            if quota_reservation:
                try:
                    app.state.quota_reservations.release(request_id, principal.key_id)
                except Exception:
                    logging.getLogger(__name__).warning(
                        "Responses quota release after duplicate request ID failed request_id=%s",
                        request_id,
                    )
            release_wallet_admission_hold("request_admission_projection_conflict")
            await broker.release(request_id)
            raise HTTPException(
                status_code=409,
                detail={"code": "request_id_conflict", "message": "request_id already exists"},
            ) from error
        except Exception:
            if quota_reservation:
                try:
                    app.state.quota_reservations.release(request_id, principal.key_id)
                except Exception:
                    logging.getLogger(__name__).warning(
                        "Responses quota release after telemetry failure failed request_id=%s",
                        request_id,
                    )
            release_wallet_admission_hold("request_admission_telemetry_persistence_failed")
            await broker.release(request_id)
            raise
    if isinstance(getattr(state, "diagnostics", None), dict):
        state.diagnostics["model_route_mapping"] = model_route_mapping
    registry.busy_clients.add(client_id)
    try:
        # The trusted internal tool-protocol repair is part of the parent
        # Responses request, not a second billable admission. It deliberately
        # has no wallet reservation row, so it must not enter the wallet
        # dispatch-marker gate used by caller-owned requests.
        if not internal_repair:
            await asyncio.to_thread(
                authorize_wallet_dispatch, app, request_id, principal,
            )
        with model_target_context(
            effective_model,
            needs_multimodal=bool(scoped_attachments) or needs_multimodal(body),
            requested_model=requested_model, server_default_mapping=True,
            web_chat_request=bool(
                request.scope.get("chat2api_mode1_web_chat") is True
                or request.scope.get("chat2api_plugin_execution") is True
            ),
        ):
            await app.state.chat_request_service.dispatch(
                client_id,
                request_id=request_id,
                prompt=prompt,
                attachments=scoped_attachments,
                options=_worker_dispatch_options(requested_model, effective_model, timeout, native_tools),
            )
    except Exception as error:
        registry.busy_clients.discard(client_id)
        # A failed socket send is terminal for this dispatch attempt. Mark the
        # in-memory lease terminal before persisting telemetry so a Worker file
        # download cannot rely on the earlier "running" row during cleanup.
        state.completed_mono = time.perf_counter()
        state.terminal_event_type = "dispatch.failed"
        try:
            await app.state.telemetry.upsert({
                "request_id": request_id,
                "status": "error",
                "completion_chars": 0,
                "error": "Worker dispatch failed (" + type(error).__name__ + ")",
                "diagnostics": {"responses_v108_dispatch_error_type": type(error).__name__},
            })
        except Exception as telemetry_error:
            logging.getLogger(__name__).warning(
                "Responses dispatch failure telemetry unavailable request_id=%s error_type=%s",
                request_id, type(telemetry_error).__name__,
            )
            release_wallet_admission_hold("responses_dispatch_telemetry_persistence_failed")
        await broker.release(request_id)
        raise
    return state, request_id, client_id, timeout


def _new_call(event: dict[str, Any]) -> dict[str, Any]:
    return {
        "native_id": str(event.get("call_id") or uuid.uuid4().hex),
        "item_id": "ws_" + uuid.uuid4().hex,
        "arguments": str(event.get("arguments") or ""),
        "status": "in_progress",
        "sources": [],
    }


async def _collect(state: Any, timeout: int, include_sources: bool) -> tuple[str, list[dict[str, Any]]]:
    started_at = asyncio.get_running_loop().time()
    text = ""
    calls: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    while True:
        remaining = timeout - state.active_elapsed_seconds(started_at)
        if remaining <= 0:
            raise asyncio.TimeoutError
        try:
            event = await state.next_event(timeout=min(1.0, remaining))
        except asyncio.TimeoutError:
            continue
        kind = str(event.get("type") or "")
        if kind == "chat.tool.call" and str(event.get("tool_name") or "") == "web.run":
            call = _new_call(event)
            calls.append(call)
            by_id[call["native_id"]] = call
        elif kind == "chat.tool.result" and str(event.get("tool_name") or "") == "web.run":
            call = by_id.get(str(event.get("call_id") or "")) or (calls[-1] if calls else None)
            if call:
                found = _sources(event.get("metadata") if isinstance(event.get("metadata"), dict) else {})
                if found:
                    call["sources"] = found
                call["status"] = "completed"
        elif kind == "chat.response.snapshot":
            text = str(event.get("text") or text)
        elif kind == "chat.response.completed":
            text = str(event.get("text") or text)
            if text:
                break
        elif kind == "chat.completed":
            text = str(event.get("text") or text)
            if text:
                break
        elif kind in {"chat.error", "chat.cancelled"}:
            raise RuntimeError(str(event.get("error") or event.get("reason") or "Browser request failed"))
    for call in calls:
        call["status"] = "completed"
    return text, [_web_item(call, include_sources) for call in calls]


async def _stream(app: FastAPI, request: Request, state: Any, *, principal: ApiPrincipal, response_id: str, body: dict[str, Any], prompt: str, request_id: str, client_id: str, timeout: int, created_at: int, include_sources: bool) -> AsyncIterator[str]:
    seq = 1
    message_id = "msg_" + uuid.uuid4().hex
    calls: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    text = ""
    sent = ""
    raw_seen = ""
    media_gate = StreamMediaMarkerGate()
    message_added = False
    started_at = asyncio.get_running_loop().time()
    created = _response(response_id, body, prompt, "", [], created_at, status="in_progress")
    created["usage"] = None
    yield _sse("response.created", seq, response=created)
    try:
        while True:
            if await request.is_disconnected():
                try:
                    await app.state.registry.send(client_id, {"type": "chat.cancel", "request_id": request_id})
                except Exception:
                    pass
                return
            remaining = timeout - state.active_elapsed_seconds(started_at)
            if remaining <= 0:
                raise asyncio.TimeoutError
            try:
                event = await state.next_event(timeout=min(1.0, remaining))
            except asyncio.TimeoutError:
                if state.delivery_paused:
                    yield ": chat2api-keepalive\n\n"
                continue
            kind = str(event.get("type") or "")
            if kind == "chat.tool.call" and str(event.get("tool_name") or "") == "web.run":
                call = _new_call(event)
                call["output_index"] = len(calls)
                calls.append(call)
                by_id[call["native_id"]] = call
                seq += 1
                yield _sse("response.output_item.added", seq, output_index=call["output_index"], item=_web_item(call, include_sources))
                continue
            if kind == "chat.tool.result" and str(event.get("tool_name") or "") == "web.run":
                call = by_id.get(str(event.get("call_id") or "")) or (calls[-1] if calls else None)
                if call and call.get("status") != "completed":
                    found = _sources(event.get("metadata") if isinstance(event.get("metadata"), dict) else {})
                    if found:
                        call["sources"] = found
                    call["status"] = "completed"
                    seq += 1
                    yield _sse("response.output_item.done", seq, output_index=call["output_index"], item=_web_item(call, include_sources))
                continue
            if kind == "chat.response.snapshot":
                snapshot = str(event.get("text") or "")
                if not snapshot:
                    continue
                text = snapshot
                if not message_added:
                    message_added = True
                    seq += 1
                    yield _sse("response.output_item.added", seq, output_index=len(calls), item=_message_item(message_id, "", "in_progress"))
                    seq += 1
                    yield _sse("response.content_part.added", seq, item_id=message_id, output_index=len(calls), content_index=0, part={"type": "output_text", "text": "", "annotations": [], "logprobs": []})
                if snapshot.startswith(raw_seen):
                    raw_delta = snapshot[len(raw_seen):]
                    raw_seen = snapshot
                    delta = media_gate.push(raw_delta)
                    if delta:
                        sent += delta
                        seq += 1
                        yield _sse("response.output_text.delta", seq, item_id=message_id, output_index=len(calls), content_index=0, delta=delta, logprobs=[])
                else:
                    # An edited/non-prefix snapshot cannot safely replace
                    # chunks already sent through an append-only SSE protocol.
                    media_gate.holding = True
                continue
            if kind == "chat.response.completed":
                text = str(event.get("text") or text)
                if text:
                    break
            elif kind == "chat.completed":
                text = str(event.get("text") or text)
                if text:
                    break
            elif kind in {"chat.error", "chat.cancelled"}:
                raise RuntimeError(str(event.get("error") or event.get("reason") or "Browser request failed"))

        text, archived_media = await _archive_response_media(app, request, principal, request_id, text)
        if not text.startswith(sent):
            raise ValueError("Responses stream content changed after already-emitted text")
        for call in calls:
            if call.get("status") != "completed":
                call["status"] = "completed"
                seq += 1
                yield _sse("response.output_item.done", seq, output_index=call["output_index"], item=_web_item(call, include_sources))
        if not message_added:
            message_added = True
            seq += 1
            yield _sse("response.output_item.added", seq, output_index=len(calls), item=_message_item(message_id, "", "in_progress"))
            seq += 1
            yield _sse("response.content_part.added", seq, item_id=message_id, output_index=len(calls), content_index=0, part={"type": "output_text", "text": "", "annotations": [], "logprobs": []})
        if text.startswith(sent) and text[len(sent):]:
            seq += 1
            yield _sse("response.output_text.delta", seq, item_id=message_id, output_index=len(calls), content_index=0, delta=text[len(sent):], logprobs=[])
        seq += 1
        yield _sse("response.output_text.done", seq, item_id=message_id, output_index=len(calls), content_index=0, text=text, logprobs=[])
        seq += 1
        yield _sse("response.content_part.done", seq, item_id=message_id, output_index=len(calls), content_index=0, part={"type": "output_text", "text": text, "annotations": [], "logprobs": []})
        seq += 1
        yield _sse("response.output_item.done", seq, output_index=len(calls), item=_message_item(message_id, text))
        output = [_web_item(call, include_sources) for call in calls] + [_message_item(message_id, text)]
        completed = _response(response_id, body, prompt, text, output, created_at)
        if archived_media:
            completed["chat2api"] = {"media_files": archived_media}
        if bool(body.get("store", True)):
            _store_response(
                app, response_id, completed, principal.key_id,
                context_prompt=_stored_turn_input(body, prompt),
                previous_response_id=str(body.get("previous_response_id") or ""),
            )
        seq += 1
        yield _sse("response.completed", seq, response=completed)
    except asyncio.TimeoutError:
        seq += 1
        failed = _response(response_id, body, prompt, "", [], created_at, status="failed")
        failed["error"] = {"code": "timeout", "message": "Timed out waiting for ChatGPT"}
        yield _sse("response.failed", seq, response=failed)
    except Exception as error:
        seq += 1
        failed = _response(response_id, body, prompt, "", [], created_at, status="failed")
        failed["error"] = {"code": "browser_error", "message": str(error)}
        yield _sse("response.failed", seq, response=failed)
    finally:
        app.state.registry.busy_clients.discard(client_id)
        await app.state.broker.release(request_id)


def install_responses_v108_patch(app: FastAPI) -> FastAPI:
    if getattr(app.state, "responses_v108_installed", False):
        return app

    # v13 registered one legacy POST /v1/responses handler earlier in the
    # production installer chain. Starlette uses first-match routing, so v108
    # must replace that exact owner. Never delete an unknown or ambiguous route:
    # that would hide a future installer conflict instead of failing closed.
    legacy_post_routes = [
        route for route in app.router.routes
        if getattr(route, "path", None) == "/v1/responses"
        and "POST" in (getattr(route, "methods", None) or set())
    ]
    if len(legacy_post_routes) > 1:
        raise RuntimeError("Multiple POST /v1/responses owners exist before v108 installation")
    if legacy_post_routes:
        legacy_route = legacy_post_routes[0]
        legacy_endpoint = getattr(legacy_route, "endpoint", None)
        legacy_methods = set(getattr(legacy_route, "methods", None) or set())
        if (
            getattr(legacy_endpoint, "__module__", None) != "app.v13_patch"
            or getattr(legacy_endpoint, "__name__", None) != "responses"
            or legacy_methods != {"POST"}
        ):
            raise RuntimeError(
                "Refusing to replace an unexpected POST /v1/responses route owner"
            )
    existing_retrieve_routes = [
        route for route in app.router.routes
        if getattr(route, "path", None) == "/v1/responses/{response_id}"
        and "GET" in (getattr(route, "methods", None) or set())
    ]
    if existing_retrieve_routes:
        raise RuntimeError(
            "GET /v1/responses/{response_id} already has an owner before v108 installation"
        )

    if legacy_post_routes:
        app.router.routes.remove(legacy_post_routes[0])

    app.openapi_schema = None
    app.state.responses_v108_store = OrderedDict()
    app.state.responses_v108_owners = {}
    app.state.responses_v108_context = {}
    app.state.responses_v108_installed = True

    @app.post("/v1/responses")
    async def create_response(request: Request):
        # An Images-only key can use the Responses hosted image tool, but not
        # arbitrary Responses text/tool traffic. Authenticate before parsing so
        # malformed bodies never bypass the normal 401 boundary.
        principal = await _authenticate(app, request, allow_images_only=True)
        try:
            body = await request.json()
        except Exception:
            return _error("Request body must be valid JSON")
        if not isinstance(body, dict):
            return _error("Request body must be a JSON object")
        unsupported_parts = unsupported_input_content_types(body)
        if unsupported_parts:
            return _error(
                "Unsupported input content type(s): " + ", ".join(unsupported_parts),
                param="input",
                code="unsupported_input_content_type",
            )
        from .responses_image_tool_v182 import is_image_generation_request
        if principal.kind != "master" and "admin" not in principal.scopes and "chat" not in principal.scopes:
            if not ("images" in principal.scopes and is_image_generation_request(body)):
                raise HTTPException(status_code=403, detail="API key does not have chat scope")
        try:
            try:
                prompt = _input_prompt(body)
            except ValueError:
                if not needs_multimodal(body):
                    raise
                # Image-only or file-only messages are valid OpenAI input.
                prompt = "请分析用户提供的图片或文件。"
            # A hosted image_generation tool is an explicit image artifact
            # request. Reuse the existing Images request owner and only adapt
            # the completed result into standard Responses output items.
            from .responses_image_tool_v182 import handle_image_tool
            if is_image_generation_request(body):
                return await handle_image_tool(app, request, body, principal, prompt)
            native_tools, force = _tool_config(body)
            attachments = await resolve_responses_attachments(
                body, request, app.state.file_store, app.state.media_archive, principal,
            )
        except HTTPException:
            raise
        except ValueError as error:
            return _error(str(error), param="input")
        except NotImplementedError as error:
            return _error(str(error), param="tools", code="responses_external_tools_pending")
        previous_response_id = str(body.get("previous_response_id") or "").strip()
        if previous_response_id:
            try:
                prompt = _compose_previous_response_prompt(
                    app, previous_response_id, principal.key_id, prompt,
                )
            except LookupError:
                return _error(
                    "Previous response not found",
                    status_code=404,
                    code="previous_response_not_found",
                )
        prompt = _decorate_prompt(prompt, native_tools, force)
        response_id = "resp_" + uuid.uuid4().hex
        created_at = int(time.time())
        include = body.get("include") if isinstance(body.get("include"), list) else []
        include_sources = "web_search_call.action.sources" in include
        try:
            state, request_id, client_id, timeout = await _dispatch(app, request, body, principal, prompt, native_tools, attachments=attachments)
        except HTTPException:
            raise
        except Exception as error:
            return _error(str(error), status_code=503, code="browser_dispatch_failed")
        if bool(body.get("stream", False)):
            return StreamingResponse(
                _stream(app, request, state, principal=principal, response_id=response_id, body=body, prompt=prompt, request_id=request_id, client_id=client_id, timeout=timeout, created_at=created_at, include_sources=include_sources),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        try:
            text, web_items = await _collect(state, timeout, include_sources)
            text, archived_media = await _archive_response_media(app, request, principal, request_id, text)
            output = web_items + [_message_item("msg_" + uuid.uuid4().hex, text)]
            response = _response(response_id, body, prompt, text, output, created_at)
            if archived_media:
                response["chat2api"] = {"media_files": archived_media}
            if bool(body.get("store", True)):
                _store_response(
                    app, response_id, response, principal.key_id,
                    context_prompt=_stored_turn_input(body, prompt),
                    previous_response_id=str(body.get("previous_response_id") or ""),
                )
            return JSONResponse(response)
        except asyncio.TimeoutError:
            try:
                await app.state.registry.send(client_id, {"type": "chat.cancel", "request_id": request_id})
            except Exception:
                pass
            return _error("Timed out waiting for ChatGPT", status_code=504, code="timeout")
        except (RuntimeError, ValueError) as error:
            # Preserve request correlation and the bounded Worker terminal
            # diagnostics in the non-stream Responses error body. Standard
            # OpenAI clients may ignore this extension; operators can use it
            # to distinguish a page error from a dispatch-stage failure.
            diagnostics = getattr(state, "diagnostics", {}) or {}
            chat2api_error = {
                "request_id": request_id,
                "worker_terminal_event": str(getattr(state, "terminal_event_type", "") or ""),
                "worker_error_code": diagnostics.get("worker_terminal_error_code"),
                "worker_error_message": diagnostics.get("worker_terminal_error_message"),
                "worker_error_context": _worker_error_context(diagnostics),
                "worker_dispatch_failure_stage": diagnostics.get("worker_dispatch_failure_stage"),
                "timings": state.timings(),
            }
            return _error(
                str(error), status_code=502, code="browser_or_media_error",
                chat2api=chat2api_error,
            )
        finally:
            app.state.registry.busy_clients.discard(client_id)
            await app.state.broker.release(request_id)

    @app.get("/v1/responses/{response_id}")
    async def retrieve_response(response_id: str, request: Request):
        # Images-only keys may retrieve their own stored image_generation
        # response, but not arbitrary text/tool Responses objects.
        principal = await _authenticate(app, request, allow_images_only=True)
        response_key = str(response_id)
        value = app.state.responses_v108_store.get(response_key)
        owner_key_id = app.state.responses_v108_owners.get(response_key)
        if (
            not value
            or not owner_key_id
            or (principal.kind != "master" and owner_key_id != principal.key_id)
        ):
            # Do not reveal whether a response exists under another API key.
            return _error("Response not found", status_code=404, code="response_not_found")
        if principal.kind != "master" and not {"chat", "admin"}.intersection(principal.scopes):
            output = value.get("output")
            image_result = (
                isinstance(output, list)
                and bool(output)
                and all(
                    isinstance(item, dict) and item.get("type") == "image_generation_call"
                    for item in output
                )
                and not str(value.get("output_text") or "").strip()
            )
            if "images" not in principal.scopes or not image_result:
                raise HTTPException(status_code=403, detail="API key does not have chat scope")
        return JSONResponse(value)

    return app
