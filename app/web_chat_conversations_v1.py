"""Durable, owner-scoped persistence for the Mode 1 Web Chat conversation list."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import secrets
import json
import re
import sqlite3
import stat
import threading
import time
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from .admin_auth import same_origin_admin_request
from .private_storage import secure_private_sqlite_files
from .user_commerce import USER_SESSION_COOKIE
from .chat_tool_references_v1 import normalize_tool_references
from .web_chat_reply_variants import reply_variant_groups

_PRIVATE_HEADERS = {"Cache-Control": "private, no-store", "Vary": "Cookie"}
_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_REQUEST_ID_RE = re.compile(r"^req_[A-Za-z0-9_-]{8,120}$")
_TOOL_EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_TOOL_EVENT_STATUSES = frozenset({"running", "completed", "failed", "cancelled", "unknown"})
_MAX_TOOL_EVENTS_PER_MESSAGE = 36
_MAX_TOOL_EVENT_TEXT = 1200
_FILE_ID_RE = re.compile(r"^file_[A-Za-z0-9]{8,64}$")
_GENERATED_FILE_ID_RE = re.compile(r"^gen_[A-Za-z0-9]{8,64}$")
_ALLOWED_DOCUMENT_MIME_TYPES = frozenset({
    "application/pdf",
    "text/plain",
    "text/markdown",
    "text/csv",
    "application/json",
    "application/rtf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
})
_MAX_CONVERSATIONS_RETURNED = 100
_MAX_MESSAGES = 500
_MAX_USER_MESSAGE_CHARS = 8000
_MAX_ASSISTANT_MESSAGE_CHARS = 256000
_ASSISTANT_TRUNCATION_NOTICE = "\n\n[回答超过 Web Chat 的 256,000 字符上限，后续内容未保存]"
_MAX_MESSAGE_PARTS = 8
_MAX_ATTACHMENTS_PER_MESSAGE = 4
_MAX_DOCUMENT_BYTES = 20 * 1024 * 1024
_MAX_CONVERSATION_BYTES = 16 * 1024 * 1024
_MAX_IMPORT_BYTES = 5 * 1024 * 1024
_MAX_SEARCH_QUERY_CHARS = 120
_MAX_SEARCH_RESULTS = 100
_CONVERSATION_EXPORT_FORMAT = "chat2api.web-chat-conversation"
_MAX_RETENTION_DAYS = 3650
_CONVERSATION_SHARE_ID = "conversation_snapshot_v1"
_MAX_PINNED_CONVERSATIONS = 100


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


async def _read_bounded_request_body(request: Request, max_bytes: int) -> bytes:
    try:
        declared_length = int(request.headers.get("content-length") or "0")
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid Content-Length", headers=_PRIVATE_HEADERS)
    if declared_length > max_bytes:
        raise HTTPException(status_code=413, detail="conversation import is too large", headers=_PRIVATE_HEADERS)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > max_bytes:
            raise HTTPException(status_code=413, detail="conversation import is too large", headers=_PRIVATE_HEADERS)
        body.extend(chunk)
    return bytes(body)


def _bounded_string(value: Any, field: str, limit: int, *, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"{field} is invalid")
    return value


def _normalize_progress_text(value: Any, field: str, limit: int) -> str:
    text = _bounded_string(value, field, limit, default="")
    return "".join(" " if ord(char) < 32 or ord(char) == 127 else char for char in text).strip()


def _limit_assistant_text(value: Any) -> str:
    text = str(value or "")
    if len(text) <= _MAX_ASSISTANT_MESSAGE_CHARS:
        return text
    return text[:_MAX_ASSISTANT_MESSAGE_CHARS - len(_ASSISTANT_TRUNCATION_NOTICE)] + _ASSISTANT_TRUNCATION_NOTICE


def _normalize_content(value: Any, role: str) -> tuple[str | list[dict[str, Any]], bool]:
    if isinstance(value, str):
        limit = _MAX_ASSISTANT_MESSAGE_CHARS if role == "assistant" else _MAX_USER_MESSAGE_CHARS
        if len(value) > limit:
            raise ValueError("message content is too large")
        return value, False
    if role != "user" or not isinstance(value, list) or len(value) > _MAX_MESSAGE_PARTS:
        raise ValueError("message content is invalid")
    parts: list[dict[str, Any]] = []
    attachments = 0
    for part in value:
        if not isinstance(part, dict):
            raise ValueError("message content part is invalid")
        kind = part.get("type")
        if kind == "text":
            text = part.get("text")
            if not isinstance(text, str) or len(text) > _MAX_USER_MESSAGE_CHARS:
                raise ValueError("message text part is invalid")
            parts.append({"type": "text", "text": text})
        elif kind == "image_url":
            image = part.get("image_url")
            url = image if isinstance(image, str) else (
                image.get("url") if isinstance(image, dict) else None
            )
            if not isinstance(url, str) or not _FILE_ID_RE.fullmatch(url):
                raise ValueError("image attachment reference is invalid")
            attachments += 1
            parts.append({"type": "image_url", "image_url": {"url": url}})
        elif kind == "file":
            file_id = part.get("file_id")
            mime_type = str(part.get("mime_type") or "").lower()
            filename = part.get("filename", "document")
            size = part.get("size", 0)
            if not isinstance(file_id, str) or not _FILE_ID_RE.fullmatch(file_id):
                raise ValueError("document attachment reference is invalid")
            if mime_type not in _ALLOWED_DOCUMENT_MIME_TYPES:
                raise ValueError("document attachment type is invalid")
            if not isinstance(filename, str) or len(filename) > 180:
                raise ValueError("document filename is invalid")
            filename = "".join("_" if ord(char) < 32 or char in "/\\:" else char for char in filename)
            if type(size) is not int or size < 0 or size > _MAX_DOCUMENT_BYTES:
                raise ValueError("document attachment size is invalid")
            attachments += 1
            parts.append({
                "type": "file", "file_id": file_id, "filename": filename,
                "mime_type": mime_type, "size": size,
            })
        else:
            raise ValueError("message content part type is unsupported")
    if attachments > _MAX_ATTACHMENTS_PER_MESSAGE or not parts:
        raise ValueError("message attachment count is invalid")
    return parts, attachments > 0


def _normalize_tool_events(value: Any, role: str, limit: int = 6) -> list[dict[str, Any]]:
    if type(limit) is not int or limit not in {6, 36}:
        raise ValueError("message tool activity limit is invalid")
    if value is None:
        return []
    if role != "assistant" or not isinstance(value, list) or len(value) > min(limit, _MAX_TOOL_EVENTS_PER_MESSAGE):
        raise ValueError("message tool activity is invalid")
    rows: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("message tool activity item is invalid")
        tool_name = _bounded_string(item.get("toolName", "tool"), "tool name", 80, default="tool")
        call_id = _bounded_string(item.get("callId", ""), "tool call ID", 128)
        result_id = _bounded_string(item.get("resultId", ""), "tool result ID", 128)
        status = _bounded_string(item.get("status", "unknown"), "tool status", 20, default="unknown")
        arguments = _bounded_string(item.get("arguments", ""), "tool arguments", _MAX_TOOL_EVENT_TEXT)
        output = _bounded_string(item.get("output", ""), "tool output", _MAX_TOOL_EVENT_TEXT)
        if (not tool_name or not (call_id or result_id)
            or (call_id and not _TOOL_EVENT_ID_RE.fullmatch(call_id))
            or (result_id and not _TOOL_EVENT_ID_RE.fullmatch(result_id))
            or status not in _TOOL_EVENT_STATUSES):
            raise ValueError("message tool activity fields are invalid")
        normalized = {
            "toolName": tool_name, "callId": call_id, "resultId": result_id,
            "status": status, "arguments": arguments, "output": output,
        }
        preview_limit = 24000 if any(
            name in tool_name for name in ("list_user_repositories", "analyze_user_repositories")
        ) else 6000
        preview = _bounded_string(item.get("resultPreview", ""), "tool result preview", preview_limit)
        if preview:
            normalized["resultPreview"] = preview
        references = normalize_tool_references(item.get("references"))
        if references:
            normalized["references"] = references
        rows.append(normalized)
    return rows


_GITHUB_FILE_CONTENT_TOOLS = frozenset({"github.create_file", "github.update_file"})
_MAX_PLUGIN_FILE_CONTENT_BYTES = 512 * 1024


def _plugin_arguments_key(tool: str, arguments: Any) -> str:
    """Validate bounded metadata and file payload separately, preserving exact journal identity."""
    if (not isinstance(tool, str) or not re.fullmatch(r"(?:github|gmail)\.[a-z_]{1,64}", tool)
            or not isinstance(arguments, dict) or len(arguments) > 12):
        raise ValueError("invalid plugin arguments")
    metadata = dict(arguments)
    if tool in _GITHUB_FILE_CONTENT_TOOLS:
        has_content = "content" in metadata
        has_file_id = "file_id" in metadata
        if has_content == has_file_id:
            raise ValueError("GitHub file writes require exactly one of content or file_id")
        if has_file_id and (
            not isinstance(metadata.get("file_id"), str)
            or not re.fullmatch(r"(?:file_[A-Za-z0-9_-]{8,100}|gen_[A-Za-z0-9]{8,64})", metadata["file_id"])
        ):
            raise ValueError("invalid plugin file reference")
        if has_content:
            content = metadata.pop("content")
            if (not isinstance(content, str) or "\x00" in content
                    or len(content.encode("utf-8")) > _MAX_PLUGIN_FILE_CONTENT_BYTES):
                raise ValueError("invalid plugin file content")
    if any(not isinstance(key, str) or not re.fullmatch(r"[a-z_]{1,64}", key)
           or type(arg) not in {str, int, bool}
           or (isinstance(arg, str) and len(arg) > 2048)
           for key, arg in metadata.items()):
        raise ValueError("invalid plugin argument metadata")
    if len(json.dumps(metadata, ensure_ascii=False).encode("utf-8")) > 8192:
        raise ValueError("plugin argument metadata exceeds durable limit")
    # The UTF-8 payload bound above also bounds worst-case JSON escaping.
    # Keep the original bytes in the SQLite plan and result identity; do not truncate code.
    return json.dumps(arguments, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _normalize_plugin_checkpoint(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("invalid plugin checkpoint")
    tool_event_limit = value.get("tool_event_limit", 6)
    if type(tool_event_limit) is not int or tool_event_limit not in {6, 36}:
        raise ValueError("invalid plugin checkpoint tool event limit")
    max_rounds, max_calls = (36, 36) if tool_event_limit == 36 else (3, 9)
    rounds, calls = value.get("rounds"), value.get("tool_calls")
    if (type(rounds) is not int or not 0 <= rounds <= max_rounds
            or type(calls) is not int or not 0 <= calls <= max_calls
            or (rounds == 0 and calls != 0)):
        raise ValueError("invalid plugin checkpoint counters")
    events = _normalize_tool_events(value.get("tool_events"), "assistant", tool_event_limit)
    if len(events) > calls or any(event["status"] not in {"completed", "failed"} for event in events):
        raise ValueError("invalid plugin checkpoint events")
    normalized = {"rounds": rounds, "tool_calls": calls, "tool_events": events}
    thinking_summary = _normalize_progress_text(value.get("thinking_summary", ""), "plugin thinking summary", 500)
    raw_steps = value.get("thinking_steps", [])
    if not isinstance(raw_steps, list) or len(raw_steps) > 24:
        raise ValueError("invalid plugin thinking steps")
    thinking_steps = [_normalize_progress_text(step, "plugin thinking step", 220) for step in raw_steps]
    thinking_steps = [step for step in thinking_steps if step]
    progress_revision = value.get("progress_revision", 0)
    if type(progress_revision) is not int or not 0 <= progress_revision <= 1_000_000_000:
        raise ValueError("invalid plugin progress revision")
    if progress_revision:
        normalized["progress_revision"] = progress_revision
    if thinking_summary:
        normalized["thinking_summary"] = thinking_summary
    elif thinking_steps:
        normalized["thinking_summary"] = thinking_steps[-1]
    if thinking_steps:
        normalized["thinking_steps"] = thinking_steps
    if tool_event_limit == 36:
        normalized["tool_event_limit"] = 36
    plan = value.get("plan")
    if plan is not None:
        if not isinstance(plan, dict) or set(plan) != {"request_id", "model", "calls", "start_tool_calls"}:
            raise ValueError("invalid plugin planning checkpoint")
        request_id, model, planned = plan["request_id"], plan["model"], plan["calls"]
        start = plan["start_tool_calls"]
        if (not isinstance(request_id, str) or not _REQUEST_ID_RE.fullmatch(request_id)
                or not isinstance(model, str) or not 1 <= len(model) <= 120
                or type(start) is not int or not 0 <= start <= calls
                or not isinstance(planned, list) or len(planned) > 3
                or start + len(planned) > max_calls):
            raise ValueError("invalid plugin plan")
        normalized_calls = []
        for call in planned:
            if not isinstance(call, dict) or set(call) != {"name", "arguments"}:
                raise ValueError("invalid planned call")
            name, args = call["name"], call["arguments"]
            _plugin_arguments_key(name, args)
            normalized_calls.append({"name": name, "arguments": args})
        normalized["plan"] = {"request_id": request_id, "model": model,
                              "start_tool_calls": start, "calls": normalized_calls}
    if value.get("auto_resume") is True and plan is not None:
        normalized["auto_resume"] = True
        bindings = value.get("resume_connections", {})
        if not isinstance(bindings, dict) or len(bindings) > 2:
            raise ValueError("invalid resume connections")
        for provider, fingerprint in bindings.items():
            if provider not in {"github", "gmail"} or not isinstance(fingerprint, str) or not re.fullmatch("[a-f0-9]{64}", fingerprint):
                raise ValueError("invalid resume connection")
        normalized["resume_connections"] = bindings
    return normalized


def normalize_conversation(
    conversation_id: str,
    raw: Any,
    *,
    accounts: Any,
    telemetry: Any,
    user_id: str,
    file_store: Any = None,
) -> dict[str, Any]:
    if not _CONVERSATION_ID_RE.fullmatch(conversation_id) or not isinstance(raw, dict):
        raise ValueError("conversation is invalid")
    supplied_id = raw.get("id")
    if supplied_id != conversation_id:
        raise ValueError("conversation ID does not match its route")
    title = _bounded_string(raw.get("title", "新对话"), "conversation title", 80, default="新对话")
    model = _bounded_string(raw.get("model", ""), "conversation model", 120)
    api_key_id = _bounded_string(raw.get("apiKeyId", ""), "conversation API Key ID", 128)
    if api_key_id and not accounts.owns_key(user_id, api_key_id):
        raise LookupError("conversation API Key does not belong to this user")
    messages_raw = raw.get("messages", [])
    if not isinstance(messages_raw, list) or len(messages_raw) > _MAX_MESSAGES:
        raise ValueError("conversation message count is invalid")
    messages: list[dict[str, Any]] = []
    seen_message_ids: set[str] = set()
    has_attachments = False
    # One indexed lookup for all request IDs avoids N disk scans on history
    # saves and keeps native-only historical messages owner-verified.
    archive_lookup = getattr(telemetry, "get_many_archived", None)
    archived_rows = archive_lookup({
        message["requestId"] for message in messages_raw
        if isinstance(message, dict) and isinstance(message.get("requestId"), str)
        and _REQUEST_ID_RE.fullmatch(message["requestId"])
    }) if callable(archive_lookup) else None
    for message in messages_raw:
        if not isinstance(message, dict):
            raise ValueError("conversation message is invalid")
        message_id = message.get("id")
        role = message.get("role")
        if not isinstance(message_id, str) or not _MESSAGE_ID_RE.fullmatch(message_id):
            raise ValueError("conversation message ID is invalid")
        if message_id in seen_message_ids:
            raise ValueError("conversation message ID is duplicated")
        seen_message_ids.add(message_id)
        if role not in {"user", "assistant"}:
            raise ValueError("conversation message role is invalid")
        pending = message.get("pending", False)
        if type(pending) is not bool:
            raise ValueError("conversation message pending flag is invalid")
        content, has_message_attachments = _normalize_content(message.get("content", ""), role)
        if has_message_attachments:
            if file_store is None or not isinstance(content, list):
                raise LookupError("conversation attachment service is unavailable")
            for part in content:
                if part.get("type") == "image_url":
                    image = part.get("image_url")
                    file_id = str(image.get("url") or "") if isinstance(image, dict) else ""
                    item = file_store.get(file_id)
                    if (
                        item is None or item.purpose != "vision"
                        or item.mime_type not in {"image/png", "image/jpeg", "image/webp", "image/gif"}
                        or not accounts.owns_key(user_id, str(item.owner_key_id or ""))
                    ):
                        raise LookupError("image attachment does not belong to this user")
                elif part.get("type") == "file":
                    item = file_store.get(str(part.get("file_id") or ""))
                    if (
                        item is None or item.purpose != "assistants"
                        or item.mime_type not in _ALLOWED_DOCUMENT_MIME_TYPES
                        or not accounts.owns_key(user_id, str(item.owner_key_id or ""))
                    ):
                        raise LookupError("document attachment does not belong to this user")
                    # Stored metadata is authoritative; never persist a
                    # browser-provided filename, MIME type or byte count.
                    part["filename"] = str(item.filename or "document")[:180]
                    part["mime_type"] = str(item.mime_type or "").lower()
                    part["size"] = int(item.size)
        tool_event_limit = message.get("toolEventLimit", 6) if role == "assistant" else 6
        if type(tool_event_limit) is not int or tool_event_limit not in {6, 36}:
            raise ValueError("message tool activity limit is invalid")
        tool_events = _normalize_tool_events(message.get("toolEvents"), role, tool_event_limit)
        message_references = normalize_tool_references(
            [
                *(message.get("references") if isinstance(message.get("references"), list) else []),
                *(
                    reference
                    for event in tool_events
                    for reference in event.get("references", [])
                ),
            ] if role == "assistant" else []
        )
        if role == "assistant" and isinstance(content, list):
            raise ValueError("assistant message content must be text")
        has_attachments = has_attachments or has_message_attachments
        created_at = _bounded_string(message.get("createdAt", ""), "message createdAt", 80, default="")
        request_id = _bounded_string(message.get("requestId", ""), "message requestId", 140, default="")
        telemetry_row = None
        if request_id:
            if not _REQUEST_ID_RE.fullmatch(request_id):
                raise ValueError("message request ID is invalid")
            telemetry_row = (archived_rows.get(request_id) if archived_rows is not None
                             else telemetry.get(request_id) if telemetry is not None else None)
            if telemetry_row:
                owner_key_id = str(telemetry_row.get("api_key_id") or "")
                if not owner_key_id or not accounts.owns_key(user_id, owner_key_id):
                    raise LookupError("message request does not belong to this user")
        recovery_status = _bounded_string(message.get("recoveryStatus", ""), "message recovery status", 40)
        thinking_summary = _normalize_progress_text(message.get("thinkingSummary", ""), "message thinking summary", 500)
        raw_thinking_steps = message.get("thinkingSteps", [])
        if not isinstance(raw_thinking_steps, list) or len(raw_thinking_steps) > 24:
            raise ValueError("message thinking steps are invalid")
        thinking_steps = [
            _normalize_progress_text(step, "message thinking step", 220)
            for step in raw_thinking_steps
        ]
        thinking_steps = [step for step in thinking_steps if step]
        # A terminal reply may consist entirely of archived native media,
        # citations or a cancellation/error status. Keep request-bound turns
        # only if server telemetry already passed the ownership check above.
        native_only = role == "assistant" and bool(request_id) and bool(telemetry_row)
        has_body = bool(content) and (role != "assistant" or bool(content.strip()))
        if not has_body and not (
            role == "assistant" and (pending or native_only or tool_events or message_references
                                     or thinking_summary or thinking_steps)
        ):
            # A terminal assistant placeholder can outlive a request whose
            # telemetry was never committed (for example, a rejected dispatch).
            # Drop only that empty assistant row instead of rejecting the whole
            # conversation; user-authored messages remain durable.
            if role == "assistant":
                continue
            raise ValueError("conversation message content is empty")
        last_event_id = message.get("lastEventId", 0)
        if type(last_event_id) is not int or last_event_id < 0 or last_event_id > 9_007_199_254_740_991:
            raise ValueError("conversation message last event ID is invalid")
        normalized_message = {
            "id": message_id,
            "role": role,
            "content": content,
            "createdAt": created_at or _now(),
            "requestId": request_id,
            "pending": pending,
            "recoveryStatus": recovery_status,
            "lastEventId": last_event_id,
        }
        # Presentation provenance only: a pending reply with an already
        # owner-checked request may carry its unverified-text marker across
        # devices. It never establishes completion or authorizes anything.
        if native_only and pending and isinstance(content, str) and content and message.get("provisionalRecoveryText") is True:
            normalized_message["provisionalRecoveryText"] = True
        if role == "assistant" and isinstance(message.get("retryOf"), str) and _MESSAGE_ID_RE.fullmatch(message["retryOf"]):
            normalized_message["retryOf"] = message["retryOf"]
        if role == "user":
            selection = message.get("selectedReplyId")
            selection_at = message.get("replySelectionUpdatedAt")
            if (isinstance(selection, str) and _MESSAGE_ID_RE.fullmatch(selection)
                    and type(selection_at) is int and 0 < selection_at <= int(time.time()*1000)+300000):
                normalized_message["selectedReplyId"] = selection
                normalized_message["replySelectionUpdatedAt"] = selection_at
        if role == 'assistant' and not pending:
            finished_at = _bounded_string(message.get('finishedAt', ''), 'message finishedAt', 80, default='')
            started_at = _bounded_string(message.get('startedAt', ''), 'message startedAt', 80, default='')
            if telemetry_row and telemetry_row.get('finished_at'):
                finished_at = str(telemetry_row['finished_at'])
                # Plugin final requests represent only the last phase, not the
                # full tool turn. Preserve the assistant's original start.
                if not request_id.startswith('req_plugin_') and not tool_events:
                    started_at = str(telemetry_row.get('recorded_at') or started_at)
            if finished_at:
                normalized_message['finishedAt'] = finished_at
            if started_at:
                normalized_message['startedAt'] = started_at
        if role == "assistant" and not pending:
            feedback = message.get("feedback")
            feedback_at = message.get("feedbackUpdatedAt")
            if feedback in ("up", "down", "") and type(feedback_at) is int and 0 < feedback_at <= int(time.time()*1000)+300000:
                normalized_message["feedback"] = feedback
                normalized_message["feedbackUpdatedAt"] = feedback_at
        if thinking_summary:
            normalized_message["thinkingSummary"] = thinking_summary
        if thinking_steps:
            normalized_message["thinkingSteps"] = thinking_steps[-24:]
        # Playback is small owner-scoped metadata, not an archive URL or
        # authorization token. It never grants access to a generated file.
        if role == "assistant" and request_id and telemetry_row:
            playback = {}
            rows = message.get("mediaPlayback")
            for item in rows[:20] if isinstance(rows, list) else []:
                if not isinstance(item, dict):
                    continue
                file_id, position, updated = item.get("fileId"), item.get("positionMs"), item.get("updatedAt")
                if (not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{6,100}", file_id)
                        or type(position) is not int or not 0 <= position <= 604800000
                        or type(updated) is not int or not 1 <= updated <= int(time.time()*1000)+300000):
                    continue
                old = playback.get(file_id)
                if old is None or (updated, position) > (old["updatedAt"], old["positionMs"]):
                    playback[file_id] = {"fileId": file_id, "positionMs": position, "updatedAt": updated}
            if playback:
                normalized_message["mediaPlayback"] = sorted(
                    playback.values(), key=lambda item: (-item["updatedAt"], item["fileId"]))[:10]
        if tool_events:
            normalized_message["toolEvents"] = tool_events
        if role == "assistant" and tool_event_limit == 36:
            normalized_message["toolEventLimit"] = 36
        if message_references:
            normalized_message["references"] = message_references
        messages.append(normalized_message)
    # An old client can trim the first user message from its bounded history.
    # Discard only dangling variant metadata, never the actual answer records.
    user = None
    for message in messages:
        if message["role"] == "user":
            user = message
        elif message.get("retryOf") and (user is None or message["retryOf"] != user["id"]):
            message.pop("retryOf", None)
    groups = reply_variant_groups(messages)
    for message in messages:
        if message.get("retryOf") and message["id"] not in groups:
            message.pop("retryOf", None)
        if message.get("selectedReplyId"):
            group = groups.get(message["selectedReplyId"])
            if not group or group[0]["id"] != message["id"]:
                message.pop("selectedReplyId", None)
                message.pop("replySelectionUpdatedAt", None)
    if not messages:
        raise ValueError("conversation has no persistable messages")
    if has_attachments and not api_key_id:
        raise ValueError("conversations with attachments must retain their owning API Key")
    created_at = _bounded_string(raw.get("createdAt", ""), "conversation createdAt", 80, default="") or _now()
    updated_at = _bounded_string(raw.get("updatedAt", ""), "conversation updatedAt", 80, default="") or created_at
    normalized = {
        "id": conversation_id,
        "title": title,
        "model": model,
        "apiKeyId": api_key_id,
        "createdAt": created_at,
        "updatedAt": updated_at,
        "messages": messages,
    }
    if len(json.dumps(normalized, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > _MAX_CONVERSATION_BYTES:
        raise ValueError("conversation is too large")
    return normalized


class WebChatConversationStoreV1:
    """SQLite-backed conversation rows with per-user ownership and optimistic revisions."""

    def _secure_sqlite_files(self, *, create_database: bool = False) -> None:
        # Reuse the shared validator so SQLite's transient rollback-journal
        # unlink race is handled consistently with the host updater and other
        # private stores. Persistent links/special files still fail closed.
        secure_private_sqlite_files(self.path, create_database=create_database)

    def __init__(self, data_dir: Path) -> None:
        self.path = Path(data_dir) / "web_chat_conversations_v1.sqlite3"
        self.lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._secure_sqlite_files(create_database=True)
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            self._secure_sqlite_files()
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version > 4:
                raise RuntimeError("Web Chat conversation database version is newer than this application")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS web_chat_conversations (
                    user_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    revision INTEGER NOT NULL CHECK (revision >= 1),
                    updated_at TEXT NOT NULL,
                    deleted INTEGER NOT NULL DEFAULT 0 CHECK (deleted IN (0, 1)),
                    payload TEXT NOT NULL,
                    PRIMARY KEY (user_id, conversation_id)
                )
            """)
            connection.execute("""
                CREATE INDEX IF NOT EXISTS idx_web_chat_conversations_owner_updated
                ON web_chat_conversations(user_id, updated_at DESC)
            """)
            connection.execute("""
                CREATE INDEX IF NOT EXISTS idx_web_chat_conversation_catalog
                ON web_chat_conversations(user_id, deleted, updated_at DESC, conversation_id ASC)
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS web_chat_message_shares (
                    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL, message_id TEXT NOT NULL,
                    body TEXT NOT NULL, created_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL
                )
            """)
            connection.execute("""
                CREATE INDEX IF NOT EXISTS idx_web_chat_message_shares_owner
                ON web_chat_message_shares(user_id, conversation_id, message_id)
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS web_chat_file_references (
                    user_id TEXT NOT NULL,
                    file_id TEXT NOT NULL,
                    ref_count INTEGER NOT NULL CHECK (ref_count > 0),
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, file_id)
                )
            """)
            if version < 2:
                # Backfill references from pre-v2 conversation rows before
                # enabling deletion guards. Without this migration, existing
                # saved attachments could be deleted as if they were orphans.
                connection.execute("BEGIN IMMEDIATE")
                try:
                    counts: dict[tuple[str, str], int] = {}
                    rows = connection.execute(
                        "SELECT user_id, updated_at, deleted, payload FROM web_chat_conversations"
                    ).fetchall()
                    for stored in rows:
                        if bool(stored["deleted"]):
                            continue
                        try:
                            payload = json.loads(str(stored["payload"]))
                        except (TypeError, ValueError, json.JSONDecodeError) as error:
                            raise RuntimeError(
                                "Stored Web Chat conversation cannot be migrated for attachment references"
                            ) from error
                        if not isinstance(payload, dict):
                            raise RuntimeError(
                                "Stored Web Chat conversation has an invalid attachment migration shape"
                            )
                        conversation_refs: set[str] = set()
                        messages = payload.get("messages", [])
                        if isinstance(messages, list):
                            for message in messages:
                                content = message.get("content") if isinstance(message, dict) else None
                                if not isinstance(content, list):
                                    continue
                                for part in content:
                                    if not isinstance(part, dict):
                                        continue
                                    if part.get("type") == "file":
                                        file_id = part.get("file_id")
                                    elif part.get("type") == "image_url":
                                        image = part.get("image_url")
                                        file_id = image.get("url") if isinstance(image, dict) else None
                                    else:
                                        file_id = None
                                    if isinstance(file_id, str) and _FILE_ID_RE.fullmatch(file_id):
                                        conversation_refs.add(file_id)
                        user_id = str(stored["user_id"] or "")
                        for file_id in conversation_refs:
                            key = (user_id, file_id)
                            counts[key] = counts.get(key, 0) + 1
                    for (user_id, file_id), count in counts.items():
                        connection.execute(
                            """
                            INSERT OR REPLACE INTO web_chat_file_references
                                (user_id, file_id, ref_count, updated_at)
                            VALUES (?, ?, ?, ?)
                            """,
                            (user_id, file_id, count, _now()),
                        )
                    connection.execute("PRAGMA user_version=2")
                    connection.commit()
                except Exception:
                    connection.rollback()
                    raise
            connection.execute("""
                CREATE TABLE IF NOT EXISTS web_chat_policy (
                    policy_id INTEGER PRIMARY KEY CHECK (policy_id = 1),
                    retention_days INTEGER NOT NULL DEFAULT 0
                        CHECK (retention_days BETWEEN 0 AND 3650),
                    updated_at TEXT NOT NULL
                )
            """)
            connection.execute(
                "INSERT OR IGNORE INTO web_chat_policy(policy_id, retention_days, updated_at) "
                "VALUES (1, 0, ?)",
                (_now(),),
            )
            # Additive schema: triggers participate in the same transaction
            # as conversation writes, including retention and other processes.
            connection.execute("""
                CREATE TABLE IF NOT EXISTS web_chat_change_generations (
                    user_id TEXT PRIMARY KEY, generation INTEGER NOT NULL
                )
            """)
            for operation, owner in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
                connection.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS web_chat_change_{operation.lower()}
                    AFTER {operation} ON web_chat_conversations
                    BEGIN
                        INSERT INTO web_chat_change_generations(user_id, generation)
                        VALUES ({owner}.user_id, 1)
                        ON CONFLICT(user_id) DO UPDATE SET generation=generation+1;
                    END
                """)

            connection.execute("""
                CREATE TABLE IF NOT EXISTS web_chat_plugin_tasks (
                    user_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
                    message_id TEXT NOT NULL, holder TEXT NOT NULL,
                    state TEXT NOT NULL, expires_at REAL NOT NULL,
                    PRIMARY KEY(user_id, conversation_id, message_id)
                )
            """)

            connection.execute("""
                CREATE TABLE IF NOT EXISTS web_chat_plugin_takeovers (
                    user_id TEXT NOT NULL, conversation_id TEXT NOT NULL, message_id TEXT NOT NULL,
                    attempts INTEGER NOT NULL, PRIMARY KEY(user_id,conversation_id,message_id)
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS web_chat_plugin_used_holders (
                    user_id TEXT NOT NULL, conversation_id TEXT NOT NULL, message_id TEXT NOT NULL,
                    holder TEXT NOT NULL, PRIMARY KEY(user_id,conversation_id,message_id,holder)
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS web_chat_plugin_checkpoints (
                    user_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
                    message_id TEXT NOT NULL, sequence INTEGER NOT NULL,
                    payload TEXT NOT NULL, updated_at REAL NOT NULL,
                    PRIMARY KEY(user_id, conversation_id, message_id)
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS web_chat_plugin_results (
                    user_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
                    message_id TEXT NOT NULL, round INTEGER NOT NULL,
                    tool TEXT NOT NULL, arguments TEXT NOT NULL,
                    holder TEXT NOT NULL, state TEXT NOT NULL,
                    payload TEXT NOT NULL, updated_at REAL NOT NULL,
                    PRIMARY KEY(user_id,conversation_id,message_id,round,tool,arguments)
                )
            """)
            for operation, owner, condition in (
                ("UPDATE", "NEW", "WHEN NEW.deleted=1"),
                ("DELETE", "OLD", ""),
            ):
                connection.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS web_chat_plugin_result_{operation.lower()}
                    AFTER {operation} ON web_chat_conversations {condition}
                    BEGIN
                        DELETE FROM web_chat_plugin_results
                        WHERE user_id={owner}.user_id AND conversation_id={owner}.conversation_id;
                    END
                """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS web_chat_plugin_finals (
                    user_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
                    message_id TEXT NOT NULL, request_id TEXT NOT NULL,
                    PRIMARY KEY(user_id,conversation_id,message_id)
                )
            """)
            for operation, owner, condition in (
                ("UPDATE", "NEW", "WHEN NEW.deleted=1"),
                ("DELETE", "OLD", ""),
            ):
                connection.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS web_chat_plugin_final_{operation.lower()}
                    AFTER {operation} ON web_chat_conversations {condition}
                    BEGIN
                        DELETE FROM web_chat_plugin_finals
                        WHERE user_id={owner}.user_id AND conversation_id={owner}.conversation_id;
                    END
                """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS web_chat_plugin_planner_requests (
                    user_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
                    message_id TEXT NOT NULL, round INTEGER NOT NULL, request_id TEXT NOT NULL,
                    PRIMARY KEY(user_id,conversation_id,message_id,round)
                )
            """)
            for operation, owner, condition in (
                ("UPDATE", "NEW", "WHEN NEW.deleted=1"),
                ("DELETE", "OLD", ""),
            ):
                connection.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS web_chat_plugin_planner_request_{operation.lower()}
                    AFTER {operation} ON web_chat_conversations {condition}
                    BEGIN
                        DELETE FROM web_chat_plugin_planner_requests
                        WHERE user_id={owner}.user_id AND conversation_id={owner}.conversation_id;
                    END
                """)
            # Cancellation intent survives process restart and conversation
            # deletion. Only server-reserved request IDs enter this journal.
            connection.execute("""
                CREATE TABLE IF NOT EXISTS web_chat_plugin_cancellations (
                    user_id TEXT NOT NULL, request_id TEXT NOT NULL,
                    owner_key_id TEXT NOT NULL, created_at REAL NOT NULL,
                    next_attempt_at REAL NOT NULL,
                    PRIMARY KEY(user_id,request_id)
                )
            """)
            connection.execute("CREATE INDEX IF NOT EXISTS web_chat_plugin_cancel_due ON web_chat_plugin_cancellations(next_attempt_at)")
            # Conversation deletion/retention and evidence removal are atomic.
            for operation, owner, condition in (
                ("UPDATE", "NEW", "WHEN NEW.deleted=1"),
                ("DELETE", "OLD", ""),
            ):
                connection.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS web_chat_plugin_checkpoint_{operation.lower()}
                    AFTER {operation} ON web_chat_conversations {condition}
                    BEGIN
                        DELETE FROM web_chat_plugin_checkpoints
                        WHERE user_id={owner}.user_id AND conversation_id={owner}.conversation_id;
                    END
                """)

            for operation, owner, condition in (
                ("UPDATE", "NEW", "WHEN NEW.deleted=1"),
                ("DELETE", "OLD", ""),
            ):
                connection.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS web_chat_plugin_takeover_{operation.lower()}
                    AFTER {operation} ON web_chat_conversations {condition}
                    BEGIN
                        DELETE FROM web_chat_plugin_takeovers
                        WHERE user_id={owner}.user_id AND conversation_id={owner}.conversation_id;
                    END
                """)

            for operation, owner, condition in (
                ("UPDATE", "NEW", "WHEN NEW.deleted=1"),
                ("DELETE", "OLD", ""),
            ):
                connection.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS web_chat_plugin_holder_{operation.lower()}
                    AFTER {operation} ON web_chat_conversations {condition}
                    BEGIN
                        DELETE FROM web_chat_plugin_used_holders
                        WHERE user_id={owner}.user_id AND conversation_id={owner}.conversation_id;
                    END
                """)

            # Separate request and explicit-link references from upload IDs:
            # generated archives may finish after the conversation is saved.
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS web_chat_generated_references (
                        user_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
                        reference TEXT NOT NULL,
                        PRIMARY KEY(user_id, conversation_id, reference)
                    )
                """)
                connection.execute("""
                    CREATE INDEX IF NOT EXISTS idx_web_chat_generated_reference
                    ON web_chat_generated_references(user_id,reference)
                """)
                # Read the version inside the write transaction: concurrent
                # constructors must never rebuild over a committed save.
                if int(connection.execute("PRAGMA user_version").fetchone()[0]) < 4:
                    connection.execute("DELETE FROM web_chat_generated_references")
                    for row in connection.execute(
                        "SELECT user_id,conversation_id,payload FROM web_chat_conversations WHERE deleted=0"
                    ):
                        self._replace_generated_references(connection, row["user_id"],
                            row["conversation_id"], json.loads(row["payload"]))
                    connection.execute("PRAGMA user_version=4")
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    @staticmethod
    def _replace_generated_references(connection, user_id, conversation_id, conversation):
        refs = set()
        for message in (conversation or {}).get("messages", []):
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            request_id = message.get("requestId")
            if isinstance(request_id, str) and _REQUEST_ID_RE.fullmatch(request_id):
                refs.add(request_id)
            content = message.get("content")
            if isinstance(content, str):
                refs.update(re.findall(
                    r"/api/(?:user/chat/)?generated-files/(gen_[A-Za-z0-9]{8,64})(?=/)", content))
        connection.execute(
            "DELETE FROM web_chat_generated_references WHERE user_id=? AND conversation_id=?",
            (user_id, conversation_id))
        connection.executemany(
            "INSERT INTO web_chat_generated_references VALUES (?,?,?)",
            [(user_id, conversation_id, ref) for ref in sorted(refs)])

    def generated_reference_count(self, user_id: str, file_id: str, request_id: str) -> int:
        with self.lock, closing(self._connect()) as connection:
            return int(connection.execute(
                "SELECT COUNT(DISTINCT conversation_id) FROM web_chat_generated_references "
                "WHERE user_id=? AND reference IN (?,?)",
                (user_id, file_id, request_id)).fetchone()[0])

    @contextmanager
    def generated_deletion_guard(self, user_id: str, file_id: str, request_id: str):
        with self.lock, closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT 1 FROM web_chat_generated_references WHERE user_id=? "
                    "AND reference IN (?,?) LIMIT 1", (user_id, file_id, request_id)).fetchone()
                yield row is None
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def plugin_result(self, user_id: str, conversation_id: str, message_id: str,
                      holder: str, round_number: int, tool: str, arguments: dict,
                      result: dict | None = None, *, non_idempotent: bool = False) -> dict:
        """Lease-fenced journal of actual server provider responses, not client previews."""
        key = (user_id, conversation_id, message_id)
        args = _plugin_arguments_key(tool, arguments)
        if type(round_number) is not int or not 1 <= round_number <= 36:
            raise ValueError("invalid plugin result key")
        call = (*key, round_number, tool, args)
        with self.lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            # SQLite may block on another writer; check expiry only after
            # acquiring the authoritative write transaction.
            now = time.time()
            task = conn.execute(
                "SELECT holder,state,expires_at FROM web_chat_plugin_tasks WHERE user_id=? AND conversation_id=? AND message_id=?",
                key).fetchone()
            conversation = conn.execute(
                "SELECT deleted FROM web_chat_conversations WHERE user_id=? AND conversation_id=?", key[:2]).fetchone()
            checkpoint = conn.execute(
                "SELECT payload FROM web_chat_plugin_checkpoints WHERE user_id=? AND conversation_id=? AND message_id=?", key).fetchone()
            if (not task or task["holder"] != holder or task["state"] != "running"
                    or task["expires_at"] <= now or (conversation and conversation["deleted"])
                    or not checkpoint):
                return {"state": "denied"}
            progress = json.loads(checkpoint["payload"])
            extended = progress.get("tool_event_limit") == 36
            if round_number > (36 if extended else 3):
                return {"state": "denied"}
            result_limit = 36 if extended else 6
            plan = progress.get("plan") or {}
            if progress.get("rounds") != round_number or not any(
                item["name"] == tool and json.dumps(item["arguments"], sort_keys=True,
                    ensure_ascii=False, separators=(",", ":")) == args for item in plan.get("calls", [])
            ):
                return {"state": "denied"}
            prior = conn.execute(
                "SELECT holder,state,payload FROM web_chat_plugin_results WHERE user_id=? AND conversation_id=? AND message_id=? AND round=? AND tool=? AND arguments=?", call).fetchone()
            if prior and prior["state"] in {"completed", "uncertain"}:
                return {"state": prior["state"], "result": json.loads(prior["payload"])}
            if result is None:
                if prior and prior["holder"] == holder:
                    return {"state": "running"}
                if prior and prior["state"] == "running" and non_idempotent:
                    # The previous lease may have reached GitHub before the
                    # process died, even if its response was never journaled.
                    # A mutation must never be replayed from this ambiguous state.
                    uncertain_result = {
                        "status": 409,
                        "write_outcome": "unknown",
                        "body": {
                            "detail": (
                                "GitHub 写入请求可能已经执行，但上一次服务进程未能保存回读结果。"
                                "为避免重复提交，系统不会再次执行这项写入。"
                                "请先重新读取目标文件、分支或 PR 状态，确认实际结果后再决定是否重试。"
                            ),
                        },
                    }
                    payload = json.dumps(uncertain_result, ensure_ascii=False, separators=(",", ":"))
                    conn.execute(
                        "UPDATE web_chat_plugin_results SET holder=?,state='uncertain',payload=?,updated_at=? "
                        "WHERE user_id=? AND conversation_id=? AND message_id=? AND round=? AND tool=? AND arguments=?",
                        (holder, payload, now, *call),
                    )
                    conn.commit()
                    return {"state": "uncertain", "result": uncertain_result}
                if not prior and conn.execute(
                    "SELECT COUNT(*) FROM web_chat_plugin_results WHERE user_id=? AND conversation_id=? AND message_id=?", key
                ).fetchone()[0] >= result_limit:
                    return {"state": "denied"}
                conn.execute("""
                    INSERT INTO web_chat_plugin_results VALUES (?,?,?,?,?,?,?,'running','',?)
                    ON CONFLICT(user_id,conversation_id,message_id,round,tool,arguments)
                    DO UPDATE SET holder=excluded.holder,state='running',payload='',updated_at=excluded.updated_at
                """, (*call, holder, now))
                conn.commit()
                return {"state": "claimed"}
            if not prior or prior["holder"] != holder or prior["state"] != "running":
                return {"state": "denied"}
            payload = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            if len(payload.encode("utf-8")) > 524288:
                raise ValueError("plugin provider result exceeds durable limit")
            conn.execute("""
                UPDATE web_chat_plugin_results SET state='completed',payload=?,updated_at=?
                WHERE user_id=? AND conversation_id=? AND message_id=? AND round=? AND tool=? AND arguments=?
            """, (payload, now, *call))
            conn.commit()
            return {"state": "completed", "result": result}

    def release_plugin_result(self, user_id: str, conversation_id: str, message_id: str,
                              holder: str, round_number: int, tool: str,
                              arguments: dict) -> dict:
        """Release a transient failed read-only tool attempt so the same lease can retry it."""
        key = (user_id, conversation_id, message_id)
        args = _plugin_arguments_key(tool, arguments)
        if type(round_number) is not int or not 1 <= round_number <= 36:
            raise ValueError("invalid plugin result key")
        call = (*key, round_number, tool, args)
        with self.lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            task = conn.execute(
                "SELECT holder,state,expires_at FROM web_chat_plugin_tasks WHERE user_id=? AND conversation_id=? AND message_id=?",
                key).fetchone()
            conversation = conn.execute(
                "SELECT deleted FROM web_chat_conversations WHERE user_id=? AND conversation_id=?", key[:2]).fetchone()
            checkpoint = conn.execute(
                "SELECT payload FROM web_chat_plugin_checkpoints WHERE user_id=? AND conversation_id=? AND message_id=?",
                key).fetchone()
            if (not task or task["holder"] != holder or task["state"] != "running"
                    or task["expires_at"] <= now or (conversation and conversation["deleted"])
                    or not checkpoint):
                conn.rollback()
                return {"released": False}
            progress = json.loads(checkpoint["payload"])
            extended = progress.get("tool_event_limit") == 36
            if round_number > (36 if extended else 3):
                conn.rollback()
                return {"released": False}
            plan = progress.get("plan") or {}
            if progress.get("rounds") != round_number or not any(
                item["name"] == tool and json.dumps(item["arguments"], sort_keys=True,
                    ensure_ascii=False, separators=(",", ":")) == args for item in plan.get("calls", [])
            ):
                conn.rollback()
                return {"released": False}
            prior = conn.execute(
                "SELECT holder,state FROM web_chat_plugin_results WHERE user_id=? AND conversation_id=? AND message_id=? AND round=? AND tool=? AND arguments=?",
                call).fetchone()
            if not prior or prior["holder"] != holder or prior["state"] != "running":
                conn.rollback()
                return {"released": False}
            conn.execute(
                "DELETE FROM web_chat_plugin_results WHERE user_id=? AND conversation_id=? AND message_id=? AND round=? AND tool=? AND arguments=?",
                call,
            )
            conn.commit()
            return {"released": True}

    def expired_plugin_candidates(self, limit: int = 8) -> list[tuple[str, str, str]]:
        with self.lock, closing(self._connect()) as conn:
            rows = conn.execute("""
                SELECT t.user_id,t.conversation_id,t.message_id
                FROM web_chat_plugin_tasks t
                JOIN web_chat_plugin_checkpoints p USING(user_id,conversation_id,message_id)
                JOIN web_chat_conversations c USING(user_id,conversation_id)
                LEFT JOIN web_chat_plugin_takeovers a USING(user_id,conversation_id,message_id)
                WHERE t.state IN ('running','interrupted') AND t.expires_at>0
                  AND t.expires_at<=? AND c.deleted=0
                  AND COALESCE(a.attempts,0)<3
                  AND json_extract(p.payload,'$.auto_resume')=1
                  AND EXISTS (SELECT 1 FROM json_each(c.payload,'$.messages') m
                      WHERE json_extract(m.value,'$.id')=t.message_id
                      AND json_extract(m.value,'$.role')='assistant'
                      AND json_extract(m.value,'$.pending')=1
                      AND json_extract(m.value,'$.recoveryStatus')='tool_planning')
                ORDER BY t.expires_at LIMIT ?
            """, (time.time(), max(1, min(32, limit)))).fetchall()
            return [tuple(row) for row in rows]

    @staticmethod
    def _plugin_server_pending(conn, key, holder):
        task = conn.execute(
            "SELECT holder,state,expires_at FROM web_chat_plugin_tasks WHERE user_id=? AND conversation_id=? AND message_id=?", key
        ).fetchone()
        if (not holder.startswith("srv_") or not task or task["holder"] != holder
                or task["state"] != "running" or task["expires_at"] <= time.time()):
            return None
        row = conn.execute(
            "SELECT revision,deleted,payload FROM web_chat_conversations WHERE user_id=? AND conversation_id=?",
            key[:2]).fetchone()
        if not row or row["deleted"]:
            return None
        payload = json.loads(row["payload"])
        message = next((m for m in payload.get("messages", []) if m.get("id")==key[2]
                        and m.get("role")=="assistant" and m.get("pending") is True
                        and m.get("recoveryStatus")=="tool_planning"), None)
        return (row, payload, message) if message is not None else None

    def reserve_plugin_planner(self, user_id: str, cid: str, mid: str, holder: str,
                               round_number: int, *,
                               retry_failed_request_id: str = "") -> dict | None:
        if type(round_number) is not int or not 1 <= round_number <= 36:
            raise ValueError("invalid recovery planning round")
        key = (user_id,cid,mid)
        with self.lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not self._plugin_server_pending(conn,key,holder):
                return None
            saved_checkpoint = conn.execute(
                "SELECT payload FROM web_chat_plugin_checkpoints WHERE user_id=? AND conversation_id=? AND message_id=?",
                key,
            ).fetchone()
            if not saved_checkpoint:
                return None
            progress = json.loads(saved_checkpoint["payload"])
            max_rounds = 36 if progress.get("tool_event_limit") == 36 else 3
            if round_number > max_rounds:
                return None
            row = conn.execute(
                "SELECT request_id FROM web_chat_plugin_planner_requests WHERE user_id=? AND conversation_id=? AND message_id=? AND round=?",
                (*key,round_number)).fetchone()
            if row:
                previous_id = str(row["request_id"])
                if retry_failed_request_id and previous_id == retry_failed_request_id:
                    # The caller may rotate only a terminal, owner-verified Mode 2
                    # planner request. The compare-and-swap prevents concurrent
                    # recovery workers from creating multiple replacement IDs.
                    rid = "req_plugin_plan_" + hashlib.sha256(
                        json.dumps((*key,round_number,previous_id)).encode()
                    ).hexdigest()[:40]
                    updated = conn.execute(
                        "UPDATE web_chat_plugin_planner_requests SET request_id=? "
                        "WHERE user_id=? AND conversation_id=? AND message_id=? AND round=? AND request_id=?",
                        (rid,*key,round_number,previous_id),
                    )
                    if updated.rowcount == 1:
                        conn.commit()
                        return {"request_id":rid,"new":True,"retry_of":previous_id}
                return {"request_id":previous_id,"new":False}
            rid = "req_plugin_plan_" + hashlib.sha256(json.dumps((*key,round_number)).encode()).hexdigest()[:40]
            conn.execute("INSERT INTO web_chat_plugin_planner_requests VALUES (?,?,?,?,?)",(*key,round_number,rid))
            conn.commit()
            return {"request_id":rid,"new":True}

    def reserve_plugin_final(self, user_id: str, cid: str, mid: str, holder: str) -> dict | None:
        key = (user_id, cid, mid)
        with self.lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not self._plugin_server_pending(conn, key, holder):
                return None
            row = conn.execute(
                "SELECT request_id FROM web_chat_plugin_finals WHERE user_id=? AND conversation_id=? AND message_id=?", key
            ).fetchone()
            if row:
                return {"request_id": row["request_id"], "new": False}
            rid = "req_plugin_final_" + hashlib.sha256(json.dumps(key).encode()).hexdigest()[:40]
            conn.execute("INSERT INTO web_chat_plugin_finals VALUES (?,?,?,?)", (*key, rid))
            conn.commit()
            return {"request_id": rid, "new": True}

    def finish_plugin_recovery(self, user_id: str, cid: str, mid: str, holder: str,
                               text: str, request_id: str = "", *, success: bool = False,
                               events: list | None = None) -> bool:
        key = (user_id,cid,mid)
        with self.lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            pending = self._plugin_server_pending(conn,key,holder)
            if not pending:
                return False
            row,payload,message = pending
            message.update(content=_limit_assistant_text(text), requestId=request_id,
                           pending=False,recoveryStatus="completed" if success else "error",lastEventId=0,finishedAt=_now())
            message.pop("provisionalRecoveryText", None)
            checkpoint_row = conn.execute(
                "SELECT payload FROM web_chat_plugin_checkpoints WHERE user_id=? AND conversation_id=? AND message_id=?",
                key,
            ).fetchone()
            if checkpoint_row:
                try:
                    saved_progress = json.loads(checkpoint_row["payload"])
                    if saved_progress.get("thinking_summary"):
                        message["thinkingSummary"] = saved_progress["thinking_summary"]
                    if saved_progress.get("thinking_steps"):
                        message["thinkingSteps"] = saved_progress["thinking_steps"][-24:]
                except (TypeError, ValueError, json.JSONDecodeError):
                    pass
            if events is not None:
                checkpoint_limit = 6
                if checkpoint_row:
                    try:
                        checkpoint_limit = json.loads(checkpoint_row["payload"]).get("tool_event_limit", 6)
                    except Exception:
                        checkpoint_limit = 6
                tool_event_limit = 36 if (
                    message.get("toolEventLimit") == 36
                    or checkpoint_limit == 36
                    or (isinstance(events, list) and len(events) > 6)
                ) else 6
                if tool_event_limit == 36:
                    message["toolEventLimit"] = 36
                message["toolEvents"] = _normalize_tool_events(events,"assistant",tool_event_limit)
                message["references"] = normalize_tool_references([
                    ref for event in message["toolEvents"] for ref in event.get("references",[])
                ])
            payload["updatedAt"] = _now()
            conn.execute("UPDATE web_chat_conversations SET revision=?,updated_at=?,payload=? WHERE user_id=? AND conversation_id=?",
                         (row["revision"]+1,payload["updatedAt"],json.dumps(payload,ensure_ascii=False,separators=(",",":")),*key[:2]))
            self._replace_generated_references(conn,user_id,cid,payload)
            conn.execute("UPDATE web_chat_plugin_tasks SET state=?,expires_at=0 WHERE user_id=? AND conversation_id=? AND message_id=?",
                         ("completed" if success else "interrupted",*key))
            conn.commit()
            return True

    def plugin_model_dispatch_allowed(self, key, holder, request_id):
        with self.lock, closing(self._connect()) as conn:
            if not self._plugin_server_pending(conn,key,holder):
                return False
            return bool(conn.execute("""
                SELECT request_id FROM web_chat_plugin_planner_requests
                WHERE user_id=? AND conversation_id=? AND message_id=? AND request_id=?
                UNION ALL
                SELECT request_id FROM web_chat_plugin_finals
                WHERE user_id=? AND conversation_id=? AND message_id=? AND request_id=?
            """,(*key,request_id,*key,request_id)).fetchone())

    def plugin_execution_allowed(self,key,holder):
        with self.lock, closing(self._connect()) as conn:
            return self._plugin_server_pending(conn,key,holder) is not None

    def due_plugin_cancellations(self, limit=32):
        now=time.time()
        with self.lock, closing(self._connect()) as conn:
            return [dict(row) for row in conn.execute("""
                SELECT user_id,request_id,owner_key_id,created_at
                FROM web_chat_plugin_cancellations WHERE next_attempt_at<=?
                ORDER BY next_attempt_at LIMIT ?
            """,(now,max(1,min(128,limit)))).fetchall()]

    def settle_plugin_cancellation(self,user_id,request_id,*,terminal=False):
        with self.lock, closing(self._connect()) as conn:
            if terminal:
                conn.execute("DELETE FROM web_chat_plugin_cancellations WHERE user_id=? AND request_id=?",
                             (user_id,request_id))
            else:
                conn.execute("UPDATE web_chat_plugin_cancellations SET next_attempt_at=? WHERE user_id=? AND request_id=?",
                             (time.time()+5,user_id,request_id))
            conn.commit()

    def cancel_server_plugin_turn(self, user_id: str, cid: str, mid: str) -> dict:
        key = (user_id,cid,mid)
        with self.lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            task = conn.execute("SELECT holder,state,expires_at FROM web_chat_plugin_tasks "
                                "WHERE user_id=? AND conversation_id=? AND message_id=?",key).fetchone()
            row = conn.execute("SELECT revision,deleted,payload FROM web_chat_conversations "
                               "WHERE user_id=? AND conversation_id=?",key[:2]).fetchone()
            if not row or row["deleted"] or not task or not task["holder"].startswith("srv_"):
                return {"state":"missing","granted":False}
            payload = json.loads(row["payload"])
            message = next((m for m in payload.get("messages",[]) if m.get("id")==mid
                            and m.get("role")=="assistant"),None)
            if not message or not message.get("pending") or message.get("recoveryStatus")!="tool_planning":
                return {"state":task["state"],"granted":False,"server_finalized":True}
            checkpoint = conn.execute("SELECT payload FROM web_chat_plugin_checkpoints "
                                      "WHERE user_id=? AND conversation_id=? AND message_id=?",key).fetchone()
            if checkpoint:
                checkpoint_payload = json.loads(checkpoint["payload"])
                tool_event_limit = checkpoint_payload.get("tool_event_limit", message.get("toolEventLimit", 6))
                if tool_event_limit == 36:
                    message["toolEventLimit"] = 36
                events = _normalize_tool_events(
                    checkpoint_payload.get("tool_events",[]), "assistant", tool_event_limit,
                )
                if events:
                    message["toolEvents"] = events
            owner_key_id=payload.get("apiKeyId")
            if isinstance(owner_key_id,str) and owner_key_id:
                now=time.time()
                conn.execute("""
                    INSERT OR IGNORE INTO web_chat_plugin_cancellations
                    SELECT user_id,request_id,?,?,? FROM web_chat_plugin_planner_requests
                    WHERE user_id=? AND conversation_id=? AND message_id=?
                    UNION
                    SELECT user_id,request_id,?,?,? FROM web_chat_plugin_finals
                    WHERE user_id=? AND conversation_id=? AND message_id=?
                """,(owner_key_id,now,now,*key,owner_key_id,now,now,*key))
            message.update(content="已停止插件任务；正在核对已派发请求的停止状态。",pending=False,
                           recoveryStatus="cancelled",requestId="",lastEventId=0)
            message.pop("provisionalRecoveryText", None)
            payload["updatedAt"] = _now()
            conn.execute("UPDATE web_chat_conversations SET revision=?,updated_at=?,payload=? "
                         "WHERE user_id=? AND conversation_id=?",
                         (row["revision"]+1,payload["updatedAt"],json.dumps(payload,ensure_ascii=False,separators=(",",":")),*key[:2]))
            self._replace_generated_references(conn,user_id,cid,payload)
            conn.execute("UPDATE web_chat_plugin_tasks SET state='interrupted',expires_at=0 "
                         "WHERE user_id=? AND conversation_id=? AND message_id=?",key)
            conn.commit()
            return {"state":"interrupted","granted":True,"server_finalized":True}

    def plugin_task(self, user_id: str, conversation_id: str, message_id: str,
                    operation: str, holder: str = "",
                    checkpoint: dict[str, Any] | None = None,
                    tool_event_limit: int = 6,
                    retry_after_seconds: int = 5) -> dict[str, Any]:
        if type(tool_event_limit) is not int or tool_event_limit not in {6, 36}:
            return {"state":"invalid","granted":False}
        if type(retry_after_seconds) is not int or not 1 <= retry_after_seconds <= 300:
            return {"state":"invalid","granted":False}
        if operation == "checkpoint":
            checkpoint = _normalize_plugin_checkpoint(checkpoint)
        # Lease authority is persisted in SQLite, never in browser localStorage.
        # An expired holder cannot renew or complete its old task.
        with self.lock, closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            now = time.time()
            key = (user_id, conversation_id, message_id)

            def persist_tool_event_limit():
                saved_checkpoint = connection.execute(
                    "SELECT payload FROM web_chat_plugin_checkpoints WHERE user_id=? AND conversation_id=? AND message_id=?",
                    key,
                ).fetchone()
                if not saved_checkpoint:
                    return None
                payload = json.loads(saved_checkpoint["payload"])
                current_limit = payload.get("tool_event_limit", 6)
                if current_limit == 36 or tool_event_limit == 36:
                    if current_limit != 36:
                        payload["tool_event_limit"] = 36
                        connection.execute(
                            "UPDATE web_chat_plugin_checkpoints SET payload=?,updated_at=? "
                            "WHERE user_id=? AND conversation_id=? AND message_id=?",
                            (json.dumps(payload,ensure_ascii=False,separators=(",",":")),now,*key),
                        )
                return payload

            deleted = connection.execute(
                "SELECT deleted FROM web_chat_conversations WHERE user_id=? AND conversation_id=?",
                key[:2],
            ).fetchone()
            if deleted and deleted["deleted"]:
                connection.rollback()
                return {"state": "deleted", "granted": False}
            row = connection.execute(
                "SELECT holder, state, expires_at FROM web_chat_plugin_tasks "
                "WHERE user_id=? AND conversation_id=? AND message_id=?", key,
            ).fetchone()
            state = str(row["state"]) if row else "missing"
            if state == "running" and float(row["expires_at"]) <= now:
                state = "interrupted"
                connection.execute(
                    "UPDATE web_chat_plugin_tasks SET state='interrupted' "
                    "WHERE user_id=? AND conversation_id=? AND message_id=?", key,
                )
            granted = False
            resumed_checkpoint = None
            retry_exhausted = False
            if (operation == "takeover" and row and state == "interrupted"
                    and float(row["expires_at"]) > 0 and holder != row["holder"]
                    and (not row["holder"].startswith("srv_") or holder.startswith("srv_"))):
                # Only an expired lease is recoverable. An explicit stop or
                # interrupted release zeroes expires_at and is never resumed.
                stored = connection.execute(
                    "SELECT payload FROM web_chat_conversations WHERE user_id=? AND conversation_id=? AND deleted=0",
                    key[:2]).fetchone()
                saved = connection.execute(
                    "SELECT payload FROM web_chat_plugin_checkpoints WHERE user_id=? AND conversation_id=? AND message_id=?",
                    key).fetchone()
                pending = stored and any(
                    isinstance(message, dict) and message.get("id") == message_id
                    and message.get("role") == "assistant" and message.get("pending") is True
                    and message.get("recoveryStatus") == "tool_planning"
                    for message in json.loads(stored["payload"]).get("messages", []))
                active = connection.execute(
                    "SELECT COUNT(*) FROM web_chat_plugin_tasks WHERE user_id=? AND state='running' AND expires_at>?",
                    (user_id, now)).fetchone()[0]
                attempts = connection.execute(
                    "SELECT attempts FROM web_chat_plugin_takeovers WHERE user_id=? AND conversation_id=? AND message_id=?",
                    key).fetchone()
                used = connection.execute(
                    "SELECT 1 FROM web_chat_plugin_used_holders WHERE user_id=? AND conversation_id=? AND message_id=? AND holder=?",
                    (*key, holder)).fetchone()
                if saved and pending and not used and active < 20 and (not attempts or int(attempts["attempts"]) < 3):
                    resumed_checkpoint = persist_tool_event_limit() or json.loads(saved["payload"])
                    # Persist both generations so even an older holder cannot
                    # return after a second expiry and revive stale operations.
                    connection.executemany(
                        "INSERT OR IGNORE INTO web_chat_plugin_used_holders VALUES (?,?,?,?)",
                        [(*key, row["holder"]), (*key, holder)])
                    connection.execute("""
                        INSERT INTO web_chat_plugin_takeovers VALUES (?,?,?,1)
                        ON CONFLICT(user_id,conversation_id,message_id) DO UPDATE SET attempts=attempts+1
                    """, key)
                    connection.execute(
                        "UPDATE web_chat_plugin_tasks SET holder=?,state='running',expires_at=? "
                        "WHERE user_id=? AND conversation_id=? AND message_id=?",
                        (holder, now + 180, *key))
                    state, granted = "running", True
            elif operation == "interrupted" and row and state == "interrupted" and holder and row["holder"] == holder:
                # A delayed explicit stop before a takeover still wins over
                # expiration; a superseded holder can never stop its successor.
                connection.execute(
                    "UPDATE web_chat_plugin_tasks SET expires_at=0 WHERE user_id=? AND conversation_id=? AND message_id=?",
                    key)
                granted = True
            elif operation == "claim" and not row:
                # Bound orphan evidence from failed conversation uploads.
                # Live conversations retain evidence until deleted.
                connection.execute("""
                    DELETE FROM web_chat_plugin_checkpoints
                    WHERE user_id=? AND updated_at<? AND NOT EXISTS (
                        SELECT 1 FROM web_chat_conversations c
                        WHERE c.user_id=web_chat_plugin_checkpoints.user_id
                          AND c.conversation_id=web_chat_plugin_checkpoints.conversation_id
                    )
                """, (user_id, now - 86400))
                connection.execute("""
                    DELETE FROM web_chat_plugin_results
                    WHERE user_id=? AND updated_at<? AND NOT EXISTS (
                        SELECT 1 FROM web_chat_conversations c
                        WHERE c.user_id=web_chat_plugin_results.user_id
                          AND c.conversation_id=web_chat_plugin_results.conversation_id
                    )
                """, (user_id, now - 86400))
                active = connection.execute(
                    "SELECT COUNT(*) FROM web_chat_plugin_tasks WHERE user_id=? "
                    "AND state='running' AND expires_at>?", (user_id, now),
                ).fetchone()[0]
                if active < 20:
                    connection.execute(
                        "INSERT INTO web_chat_plugin_tasks VALUES (?,?,?,?,'running',?)",
                        (*key, holder, now + 180),
                    )
                    persist_tool_event_limit()
                    state, granted = "running", True
            elif row and state == "running" and holder and row["holder"] == holder:
                if operation in {"claim", "renew"}:
                    connection.execute(
                        "UPDATE web_chat_plugin_tasks SET expires_at=? "
                        "WHERE user_id=? AND conversation_id=? AND message_id=?", (now + 180, *key),
                    )
                    persist_tool_event_limit()
                    granted = True
                elif operation == "checkpoint":
                    sequence = checkpoint["rounds"] * 10 + checkpoint["tool_calls"]
                    payload = json.dumps(checkpoint, ensure_ascii=False, separators=(",", ":"))
                    if len(payload.encode("utf-8")) > 1048576:
                        raise ValueError("plugin checkpoint is too large")
                    # Older HTTP retries cannot roll back durable progress.
                    prior = connection.execute(
                        "SELECT sequence, payload FROM web_chat_plugin_checkpoints "
                        "WHERE user_id=? AND conversation_id=? AND message_id=?", key,
                    ).fetchone()
                    if prior:
                        prior_payload = json.loads(prior["payload"])
                        if (
                            checkpoint["tool_calls"] < prior_payload["tool_calls"]
                            or checkpoint["rounds"] < prior_payload["rounds"]
                            or checkpoint.get("tool_event_limit", 6) < prior_payload.get("tool_event_limit", 6)
                        ):
                            return {"state":state,"granted":False}
                        if prior_payload.get("auto_resume") and (
                            not checkpoint.get("auto_resume") or
                            checkpoint.get("resume_connections",{}) != prior_payload.get("resume_connections",{})
                        ):
                            return {"state":state,"granted":False}
                    prior_payload = json.loads(prior["payload"]) if prior else None
                    same_sequence_event_enrichment = bool(
                        prior_payload
                        and sequence == int(prior["sequence"])
                        and checkpoint["rounds"] == prior_payload.get("rounds")
                        and checkpoint["tool_calls"] == prior_payload.get("tool_calls")
                        and checkpoint.get("plan") == prior_payload.get("plan")
                        and checkpoint.get("auto_resume") == prior_payload.get("auto_resume")
                        and checkpoint.get("resume_connections",{}) == prior_payload.get("resume_connections",{})
                        and checkpoint["tool_events"][:len(prior_payload.get("tool_events",[]))]
                            == prior_payload.get("tool_events",[])
                        and len(checkpoint["tool_events"]) > len(prior_payload.get("tool_events",[]))
                    )
                    prior_steps = prior_payload.get("thinking_steps", []) if prior_payload else []
                    next_steps = checkpoint.get("thinking_steps", [])
                    same_sequence_progress_enrichment = bool(
                        prior_payload
                        and sequence == int(prior["sequence"])
                        and checkpoint["rounds"] == prior_payload.get("rounds")
                        and checkpoint["tool_calls"] == prior_payload.get("tool_calls")
                        and checkpoint.get("plan") == prior_payload.get("plan")
                        and checkpoint.get("auto_resume") == prior_payload.get("auto_resume")
                        and checkpoint.get("resume_connections",{}) == prior_payload.get("resume_connections",{})
                        and checkpoint.get("tool_events",[]) == prior_payload.get("tool_events",[])
                        and isinstance(prior_steps,list) and isinstance(next_steps,list)
                        and checkpoint.get("progress_revision",0) > prior_payload.get("progress_revision",0)
                        and (next_steps != prior_steps
                             or checkpoint.get("thinking_summary") != prior_payload.get("thinking_summary"))
                    )
                    if not prior or sequence > int(prior["sequence"]) or same_sequence_event_enrichment or same_sequence_progress_enrichment:
                        connection.execute("""
                            INSERT INTO web_chat_plugin_checkpoints
                            VALUES (?,?,?,?,?,?)
                            ON CONFLICT(user_id, conversation_id, message_id)
                            DO UPDATE SET sequence=excluded.sequence,payload=excluded.payload,
                                updated_at=excluded.updated_at
                        """, (*key, sequence, payload, now))
                        granted = True
                    elif sequence == int(prior["sequence"]) and payload == prior["payload"]:
                        granted = True
                    if granted:
                        pending = self._plugin_server_pending(connection, key, holder)
                        if pending:
                            conversation_row, conversation_payload, message = pending
                            progress_changed = False
                            summary = checkpoint.get("thinking_summary", "")
                            steps = checkpoint.get("thinking_steps", [])
                            if summary and message.get("thinkingSummary") != summary:
                                message["thinkingSummary"] = summary
                                progress_changed = True
                            if steps and message.get("thinkingSteps") != steps:
                                message["thinkingSteps"] = steps
                                progress_changed = True
                            if progress_changed:
                                updated_at = _now()
                                conversation_payload["updatedAt"] = updated_at
                                connection.execute(
                                    "UPDATE web_chat_conversations SET revision=?,updated_at=?,payload=? "
                                    "WHERE user_id=? AND conversation_id=?",
                                    (conversation_row["revision"] + 1, updated_at,
                                     json.dumps(conversation_payload, ensure_ascii=False, separators=(",", ":")),
                                     *key[:2]),
                                )
                elif operation == "retry":
                    pending = self._plugin_server_pending(connection,key,holder)
                    saved = connection.execute(
                        "SELECT payload FROM web_chat_plugin_checkpoints "
                        "WHERE user_id=? AND conversation_id=? AND message_id=?", key,
                    ).fetchone()
                    if pending and saved and json.loads(saved["payload"]).get("auto_resume") is True:
                        attempts = connection.execute(
                            "SELECT attempts FROM web_chat_plugin_takeovers "
                            "WHERE user_id=? AND conversation_id=? AND message_id=?", key,
                        ).fetchone()
                        if attempts and int(attempts["attempts"]) >= 3:
                            # Keep the lease live so the caller can persist one
                            # terminal failure instead of leaving a pending turn
                            # that can never be recovered.
                            retry_exhausted = True
                            granted = True
                        else:
                            state, granted = "interrupted", True
                            connection.execute(
                                "UPDATE web_chat_plugin_tasks SET state='interrupted',expires_at=? "
                                "WHERE user_id=? AND conversation_id=? AND message_id=?",
                                (now + retry_after_seconds,*key),
                            )
                elif operation in {"completed", "interrupted"}:
                    state, granted = operation, True
                    connection.execute(
                        "UPDATE web_chat_plugin_tasks SET state=?,expires_at=0 "
                        "WHERE user_id=? AND conversation_id=? AND message_id=?", (state, *key),
                    )
            result = {"state": state, "granted": granted}
            if operation == "retry":
                result["retry_exhausted"] = retry_exhausted
                if granted and not retry_exhausted:
                    result["retry_at"] = now + retry_after_seconds
            if resumed_checkpoint is not None:
                result["checkpoint"] = resumed_checkpoint
                journal = connection.execute("""
                    SELECT round,tool,arguments,payload FROM web_chat_plugin_results
                    WHERE user_id=? AND conversation_id=? AND message_id=? AND state='completed'
                    ORDER BY round,updated_at
                """, key).fetchall()
                if journal:
                    result["tool_results"] = [{"round": row["round"], "tool": row["tool"],
                        "arguments": json.loads(row["arguments"]), "result": json.loads(row["payload"])}
                        for row in journal]
            if operation == "status":
                saved = connection.execute(
                    "SELECT payload FROM web_chat_plugin_checkpoints "
                    "WHERE user_id=? AND conversation_id=? AND message_id=?", key,
                ).fetchone()
                checkpoint_payload = json.loads(saved["payload"]) if saved else None
                attempts = connection.execute(
                    "SELECT attempts FROM web_chat_plugin_takeovers WHERE user_id=? AND conversation_id=? AND message_id=?", key
                ).fetchone()
                if row and row["holder"].startswith("srv_"):
                    result["server_finalized"] = state in {"completed","interrupted"} and not row["expires_at"]
                result["recoverable"] = bool(
                    row and state == "interrupted" and row["expires_at"] > 0
                    and checkpoint_payload and checkpoint_payload.get("auto_resume") is True
                    and (not attempts or attempts["attempts"] < 3)
                )
                if checkpoint_payload:
                    events = checkpoint_payload.get("tool_events", [])
                    result["progress"] = {
                        "rounds": checkpoint_payload.get("rounds", 0),
                        "tool_calls": checkpoint_payload.get("tool_calls", 0),
                        "tool_event_count": len(events) if isinstance(events, list) else 0,
                        "last_tool_name": str(events[-1].get("toolName") or "")[:100]
                            if isinstance(events, list) and events and isinstance(events[-1], dict) else "",
                        "last_tool_status": str(events[-1].get("status") or "")[:24]
                            if isinstance(events, list) and events and isinstance(events[-1], dict) else "",
                    }
                    summary = str(checkpoint_payload.get("thinking_summary") or "")[:500]
                    steps = checkpoint_payload.get("thinking_steps", [])
                    if summary:
                        result["progress"]["thinking_summary"] = summary
                    if isinstance(steps, list) and steps:
                        result["progress"]["thinking_steps"] = steps[-24:]
                    # The full checkpoint contains previews and arguments. Return
                    # it only after the server lease has ended, when the browser
                    # needs to reconcile durable evidence into conversation history.
                    if state != "running":
                        result["checkpoint"] = checkpoint_payload
            connection.commit()
            return result

    def change_generation(self, user_id: str) -> int:
        with self.lock, closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT generation FROM web_chat_change_generations WHERE user_id=?", (user_id,)
            ).fetchone()
            return int(row["generation"]) if row else 0

    def _connect(self) -> sqlite3.Connection:
        self._secure_sqlite_files(create_database=True)
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout=10000")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA synchronous=FULL")
            self._secure_sqlite_files()
        except Exception:
            connection.close()
            raise
        return connection

    @staticmethod
    def _decode(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        try:
            payload = json.loads(str(row["payload"]))
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            raise RuntimeError("Stored Web Chat conversation is unreadable") from error
        if not isinstance(payload, dict):
            raise RuntimeError("Stored Web Chat conversation has an invalid shape")
        return {
            **payload,
            "revision": int(row["revision"]),
            "deleted": bool(row["deleted"]),
        }

    def list_for_user(self, user_id: str) -> list[dict[str, Any]]:
        with self.lock, closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT revision, deleted, payload
                FROM web_chat_conversations
                WHERE user_id=?
                  AND (deleted=1 OR COALESCE(json_array_length(json_extract(payload,'$.messages')),0)>0)
                ORDER BY deleted ASC, updated_at DESC, conversation_id ASC
                LIMIT ?
                """,
                (user_id, _MAX_CONVERSATIONS_RETURNED),
            ).fetchall()
            return [self._decode(row) for row in rows if row is not None]

    def create_message_share(self, user_id: str, conversation_id: str, message_id: str) -> dict[str, Any]:
        """Public, explicitly created, revocable seven-day text-only snapshot."""
        if not _CONVERSATION_ID_RE.fullmatch(conversation_id) or not _MESSAGE_ID_RE.fullmatch(message_id):
            raise LookupError("message not found")
        now = int(time.time())
        with self.lock, closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            stored = connection.execute(
                "SELECT revision,deleted,payload FROM web_chat_conversations "
                "WHERE user_id=? AND conversation_id=? AND deleted=0",
                (user_id, conversation_id)).fetchone()
            row = self._decode(stored)
            if message_id == _CONVERSATION_SHARE_ID:
                if not row:
                    raise LookupError("conversation not found")
                parts = []
                for item in row.get("messages", []):
                    if item.get("pending") or item.get("role") not in ("user", "assistant"):
                        continue
                    content = item.get("content")
                    if isinstance(content, list):
                        content = "\n".join(part.get("text", "") for part in content
                                            if isinstance(part, dict) and part.get("type") == "text"
                                            and isinstance(part.get("text"), str))
                    if isinstance(content, str) and content.strip():
                        parts.append(("用户：\n" if item["role"] == "user" else "助手：\n") + content)
                shared_text = "\n\n".join(parts)
                if len(shared_text) > _MAX_ASSISTANT_MESSAGE_CHARS:
                    raise ValueError("conversation too long to share; share individual replies instead")
                message = {"content": shared_text}
            else:
                message = next((item for item in (row or {}).get("messages", [])
                            if item.get("id")==message_id and item.get("role")=="assistant"
                            and not item.get("pending")), None)
            if not message or not isinstance(message.get("content"), str):
                raise LookupError("message not found")
            # Share only the text. Never publish owner-token-bearing archive
            # URLs, native snapshots, attachments, or private conversation IDs.
            body = re.sub(
                r"(?:https?://[^/\s<>'\"]+)?/api/(?:media|generated-files|files|user/chat/(?:media|generated-files|files))"
                r"(?:/[^\s<>'\"\]\)}]*)?",
                "[私有附件未共享]", message["content"], flags=re.IGNORECASE)
            body = re.sub(r"(?:sandbox:|blob:)[^\s<>'\"\]\)}]+", "[私有附件未共享]", body)
            if not body.strip():
                raise ValueError("no shareable text")
            connection.execute("DELETE FROM web_chat_message_shares WHERE expires_at<=?", (now,))
            count = connection.execute(
                "SELECT COUNT(*) FROM web_chat_message_shares WHERE user_id=?",
                (user_id,)).fetchone()[0]
            if count >= 1000:
                raise ValueError("share limit reached; revoke old links")
            token = secrets.token_urlsafe(32)
            digest = hashlib.sha256(token.encode("ascii")).hexdigest()
            expires = now+7*86400
            connection.execute("INSERT INTO web_chat_message_shares VALUES (?,?,?,?,?,?,?)",
                               (digest,user_id,conversation_id,message_id,body,now,expires))
            connection.commit()
        return {"share_url": "/chat/share/"+token, "expires_at": expires}

    def revoke_message_shares(self, user_id: str, conversation_id: str, message_id: str) -> int:
        if not _CONVERSATION_ID_RE.fullmatch(conversation_id) or not _MESSAGE_ID_RE.fullmatch(message_id):
            raise LookupError("message not found")
        with self.lock, closing(self._connect()) as connection:
            changed = connection.execute(
                "DELETE FROM web_chat_message_shares WHERE user_id=? AND conversation_id=? AND message_id=?",
                (user_id,conversation_id,message_id)).rowcount
            connection.commit()
            return changed

    def read_message_share(self, token: str) -> str | None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            return None
        digest = hashlib.sha256(token.encode("ascii")).hexdigest()
        with self.lock, closing(self._connect()) as connection:
            row = connection.execute(
                """SELECT s.body FROM web_chat_message_shares s
                   JOIN web_chat_conversations c ON c.user_id=s.user_id
                      AND c.conversation_id=s.conversation_id AND c.deleted=0
                   WHERE s.token_hash=? AND s.expires_at>?""",
                (digest,int(time.time()))).fetchone()
            return str(row["body"]) if row else None

    def catalog_for_user(self, user_id: str, limit: int = 30, cursor: str = "") -> dict[str, Any]:
        """Metadata-only keyset pagination; never serialize message bodies."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("invalid catalog limit")
        args: list[Any] = [user_id]
        boundary = ""
        if cursor:
            try:
                if len(cursor) > 512:
                    raise ValueError("cursor too long")
                updated, cid = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
                if (not isinstance(updated, str) or len(updated) > 80
                        or not isinstance(cid, str) or not _CONVERSATION_ID_RE.fullmatch(cid)):
                    raise ValueError("invalid cursor")
                datetime.fromisoformat(updated.replace("Z", "+00:00"))
            except (ValueError, TypeError, UnicodeError):
                raise ValueError("invalid catalog cursor") from None
            boundary = " AND (updated_at < ? OR (updated_at = ? AND conversation_id > ?))"
            args.extend([updated, updated, cid])
        args.append(limit + 1)
        with self.lock, closing(self._connect()) as connection:
            rows = connection.execute(
                """SELECT conversation_id, revision, updated_at,
                          json_extract(payload,'$.title') AS title,
                          json_extract(payload,'$.createdAt') AS created_at,
                          json_extract(payload,'$.organization') AS organization
                   FROM web_chat_conversations WHERE user_id=? AND deleted=0
                     AND COALESCE(json_array_length(json_extract(payload,'$.messages')),0)>0"""
                + boundary + " ORDER BY updated_at DESC, conversation_id ASC LIMIT ?", args
            ).fetchall()
            pinned = connection.execute(
                """SELECT conversation_id,revision,updated_at,json_extract(payload,'$.title') AS title,
                          json_extract(payload,'$.createdAt') AS created_at,
                          json_extract(payload,'$.organization') AS organization
                   FROM web_chat_conversations WHERE user_id=? AND deleted=0
                     AND json_extract(payload,'$.organization.pinned')=1
                     AND COALESCE(json_extract(payload,'$.organization.archived'),0)=0
                   ORDER BY updated_at DESC, conversation_id ASC LIMIT ?""",
                (user_id, _MAX_PINNED_CONVERSATIONS)).fetchall()
        def metadata(row):
            item = {"id": row["conversation_id"], "revision": int(row["revision"]),
                    "title": str(row["title"] or "新对话"), "createdAt": row["created_at"],
                    "updatedAt": row["updated_at"]}
            if row["organization"]:
                item["organization"] = json.loads(row["organization"])
            return item
        data = [metadata(row) for row in rows[:limit]]
        next_cursor = None
        if len(rows) > limit:
            last = rows[limit-1]
            next_cursor = base64.urlsafe_b64encode(json.dumps(
                [last["updated_at"], last["conversation_id"]], separators=(",", ":")
            ).encode("utf-8")).decode("ascii")
        result = {"data": data, "next_cursor": next_cursor}
        if pinned:
            result["pinned"] = [metadata(row) for row in pinned]
        return result

    def delta_for_user(self, user_id: str, known: dict[str, int]) -> list[dict[str, Any]]:
        """Return changed recent rows and changes to any client-known ID.

        A single SQLite read transaction keeps the recent window and explicit
        tombstones consistent, including deleted rows outside that window.
        """
        with self.lock, closing(self._connect()) as connection:
            connection.execute("BEGIN")
            candidates = connection.execute(
                """SELECT conversation_id, revision, deleted, payload
                   FROM web_chat_conversations WHERE user_id=? AND deleted=0
                     AND COALESCE(json_array_length(json_extract(payload,'$.messages')),0)>0
                   ORDER BY updated_at DESC, conversation_id ASC LIMIT 15""",
                (user_id,),
            ).fetchall()
            if known:
                placeholders = ",".join("?" for _ in known)
                candidates += connection.execute(
                    f"""SELECT conversation_id, revision, deleted, payload
                        FROM web_chat_conversations WHERE user_id=?
                          AND conversation_id IN ({placeholders})
                           AND (deleted=1 OR COALESCE(json_array_length(json_extract(payload,'$.messages')),0)>0)""",
                    (user_id, *known),
                ).fetchall()
            unique = {row["conversation_id"]: row for row in candidates}
            return [self._decode(row) for cid, row in unique.items()
                    if known.get(cid) != int(row["revision"]) or bool(row["deleted"])]

    def retention_policy(self) -> dict[str, Any]:
        with self.lock, closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT retention_days, updated_at FROM web_chat_policy WHERE policy_id=1"
            ).fetchone()
            return {
                "retention_days": int(row["retention_days"]) if row else 0,
                "updated_at": str(row["updated_at"]) if row else _now(),
                "tombstones_retained": True,
            }

    def set_retention_days(self, retention_days: int) -> dict[str, Any]:
        if type(retention_days) is not int or not 0 <= retention_days <= _MAX_RETENTION_DAYS:
            raise ValueError("retention_days must be an integer between 0 and 3650")
        now = _now()
        with self.lock, closing(self._connect()) as connection:
            connection.execute(
                """INSERT INTO web_chat_policy(policy_id, retention_days, updated_at)
                   VALUES (1, ?, ?)
                   ON CONFLICT(policy_id) DO UPDATE SET
                       retention_days=excluded.retention_days,
                       updated_at=excluded.updated_at""",
                (retention_days, now),
            )
        return self.retention_policy()

    def expire_old_conversations(self, limit: int = 500) -> int:
        if type(limit) is not int or not 1 <= limit <= 5000:
            raise ValueError("retention batch limit is invalid")
        expired = 0
        with self.lock, closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            policy_row = connection.execute(
                "SELECT retention_days FROM web_chat_policy WHERE policy_id=1"
            ).fetchone()
            days = int(policy_row["retention_days"]) if policy_row else 0
            if days == 0:
                connection.commit()
                return 0
            cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat().replace("+00:00", "Z")
            rows = connection.execute(
                """SELECT user_id, conversation_id, revision, deleted, payload
                   FROM web_chat_conversations
                   WHERE deleted=0 AND updated_at<?
                     AND COALESCE(json_extract(payload,'$.organization.locked'),0)=0
                   ORDER BY updated_at ASC, user_id ASC, conversation_id ASC
                   LIMIT ?""",
                (cutoff, limit),
            ).fetchall()
            for stored in rows:
                current = self._decode(stored)
                if current is None or current.get("deleted"):
                    continue
                user_id = str(stored["user_id"] or "")
                conversation_id = str(stored["conversation_id"] or "")
                now = _now()
                self._adjust_file_references(
                    connection, user_id, self._file_ids(current), set(), now,
                )
                tombstone = {
                    "id": conversation_id,
                    "title": "",
                    "model": "",
                    "apiKeyId": "",
                    "createdAt": str(current.get("createdAt") or now),
                    "updatedAt": now,
                    "messages": [],
                }
                changed = connection.execute(
                    """UPDATE web_chat_conversations
                       SET revision=revision+1, updated_at=?, deleted=1, payload=?
                       WHERE user_id=? AND conversation_id=? AND revision=? AND deleted=0""",
                    (
                        now,
                        json.dumps(tombstone, ensure_ascii=False, separators=(",", ":")),
                        user_id,
                        conversation_id,
                        int(stored["revision"]),
                    ),
                ).rowcount
                if changed == 1:
                    self._replace_generated_references(connection, user_id, conversation_id, None)
                expired += int(changed == 1)
            connection.commit()
        return expired

    def get_for_user(self, user_id: str, conversation_id: str) -> dict[str, Any] | None:
        with self.lock, closing(self._connect()) as connection:
            row = connection.execute(
                """SELECT revision, deleted, payload
                   FROM web_chat_conversations
                   WHERE user_id=? AND conversation_id=?""",
                (user_id, conversation_id),
            ).fetchone()
            decoded = self._decode(row)
            if decoded is None or decoded.get("deleted") or not decoded.get("messages"):
                return None
            return decoded

    def search_for_user(
        self, user_id: str, query: str, limit: int = 50,
    ) -> list[dict[str, Any]]:
        normalized = query.strip()
        if not normalized or len(normalized) > _MAX_SEARCH_QUERY_CHARS:
            raise ValueError("search query is invalid")
        if type(limit) is not int or not 1 <= limit <= _MAX_SEARCH_RESULTS:
            raise ValueError("search result limit is invalid")
        # instr() treats %, _ and backslashes literally; unlike LIKE it cannot
        # turn user input into an unbounded wildcard scan pattern.
        with self.lock, closing(self._connect()) as connection:
            rows = connection.execute(
                """SELECT revision, deleted, payload
                   FROM web_chat_conversations
                   WHERE user_id=? AND deleted=0
                     AND COALESCE(json_array_length(json_extract(payload,'$.messages')),0)>0
                      AND instr(lower(payload), lower(?)) > 0
                   ORDER BY updated_at DESC, conversation_id ASC
                   LIMIT ?""",
                (user_id, normalized, limit),
            ).fetchall()
            return [self._decode(row) for row in rows if row is not None]

    @staticmethod
    def _file_ids(conversation: dict[str, Any] | None) -> set[str]:
        found: set[str] = set()
        for message in (conversation or {}).get("messages", []):
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "file":
                    file_id = part.get("file_id")
                elif part.get("type") == "image_url":
                    image = part.get("image_url")
                    file_id = image.get("url") if isinstance(image, dict) else None
                else:
                    file_id = None
                if isinstance(file_id, str) and _FILE_ID_RE.fullmatch(file_id):
                    found.add(file_id)
        return found

    @staticmethod
    def _adjust_file_references(
        connection: sqlite3.Connection, user_id: str,
        old_ids: set[str], new_ids: set[str], updated_at: str,
    ) -> None:
        for file_id in old_ids - new_ids:
            row = connection.execute(
                "SELECT ref_count FROM web_chat_file_references WHERE user_id=? AND file_id=?",
                (user_id, file_id),
            ).fetchone()
            if row is None or int(row["ref_count"]) <= 1:
                connection.execute(
                    "DELETE FROM web_chat_file_references WHERE user_id=? AND file_id=?",
                    (user_id, file_id),
                )
            else:
                connection.execute(
                    "UPDATE web_chat_file_references SET ref_count=ref_count-1, updated_at=? WHERE user_id=? AND file_id=?",
                    (updated_at, user_id, file_id),
                )
        for file_id in new_ids - old_ids:
            connection.execute(
                """
                INSERT INTO web_chat_file_references(user_id, file_id, ref_count, updated_at)
                VALUES (?, ?, 1, ?)
                ON CONFLICT(user_id, file_id) DO UPDATE SET
                    ref_count=web_chat_file_references.ref_count+1,
                    updated_at=excluded.updated_at
                """,
                (user_id, file_id, updated_at),
            )

    def file_reference_count(self, file_id: str, user_id: str | None = None) -> int:
        with self.lock, closing(self._connect()) as connection:
            if user_id is None:
                row = connection.execute(
                    "SELECT COALESCE(SUM(ref_count), 0) AS count FROM web_chat_file_references WHERE file_id=?",
                    (file_id,),
                ).fetchone()
            else:
                row = connection.execute(
                    "SELECT ref_count AS count FROM web_chat_file_references WHERE user_id=? AND file_id=?",
                    (user_id, file_id),
                ).fetchone()
            return int(row["count"] or 0) if row else 0

    def list_file_references_for_user(self, user_id: str, after: str, limit: int) -> list[dict[str, Any]]:
        if not 1 <= limit <= 100 or (after and not _FILE_ID_RE.fullmatch(after)):
            raise ValueError("invalid library page")
        with self.lock, closing(self._connect()) as connection:
            rows = connection.execute(
                """SELECT file_id, ref_count FROM web_chat_file_references
                   WHERE user_id=? AND ref_count>0 AND file_id>?
                   ORDER BY file_id ASC LIMIT ?""",
                (user_id, after, limit + 1),
            ).fetchall()
            return [dict(row) for row in rows]

    def referenced_file_ids(self) -> set[str]:
        with self.lock, closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT file_id FROM web_chat_file_references WHERE ref_count > 0"
            ).fetchall()
            return {str(row["file_id"]) for row in rows}

    @contextmanager
    def file_reference_snapshot_guard(self):
        """Hold the reference DB write lock while an orphan scan deletes files."""
        with self.lock, closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                rows = connection.execute(
                    "SELECT file_id FROM web_chat_file_references WHERE ref_count > 0"
                ).fetchall()
                yield {str(row["file_id"]) for row in rows}
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    @contextmanager
    def file_deletion_guard(self, file_id: str):
        """Serialize a file unlink against conversation reference transactions."""
        with self.lock, closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT COALESCE(SUM(ref_count), 0) AS count "
                    "FROM web_chat_file_references WHERE file_id=?",
                    (file_id,),
                ).fetchone()
                yield not bool(row and int(row["count"] or 0) > 0)
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def update_organization(self, user_id: str, conversation_id: str, patch: dict) -> dict:
        if not _CONVERSATION_ID_RE.fullmatch(conversation_id):
            raise LookupError("conversation not found")
        if not isinstance(patch, dict) or not patch or set(patch) - {"pinned", "locked", "archived", "project"}:
            raise ValueError("invalid conversation organization")
        for key, value in patch.items():
            if key == "project":
                if not isinstance(value, str) or len(value) > 80 or any(ord(ch) < 32 for ch in value):
                    raise ValueError("invalid project name")
            elif type(value) is not bool:
                raise ValueError("invalid conversation flag")
        with self.lock, closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            stored = connection.execute(
                "SELECT revision,deleted,payload FROM web_chat_conversations WHERE user_id=? AND conversation_id=? AND deleted=0",
                (user_id, conversation_id)).fetchone()
            current = self._decode(stored)
            if not current or not current.get("messages"):
                raise LookupError("conversation not found")
            revision = current.pop("revision")
            current.pop("deleted", None)
            organization = dict(current.get("organization") or {})
            if patch.get("pinned") is True and not organization.get("pinned"):
                count = connection.execute(
                    "SELECT COUNT(*) FROM web_chat_conversations WHERE user_id=? AND deleted=0 AND json_extract(payload,'$.organization.pinned')=1",
                    (user_id,)).fetchone()[0]
                if count >= _MAX_PINNED_CONVERSATIONS:
                    raise ValueError("pinned conversation limit reached")
            organization.update(patch)
            current["organization"] = organization
            connection.execute(
                "UPDATE web_chat_conversations SET revision=revision+1,payload=? WHERE user_id=? AND conversation_id=?",
                (json.dumps(current, ensure_ascii=False, separators=(",", ":")), user_id, conversation_id))
            connection.commit()
            return {"organization": organization, "revision": revision + 1}

    def upsert(
        self, user_id: str, conversation: dict[str, Any], expected_revision: int,
        file_store: Any = None,
        plugin_start: tuple[str, dict[str, str]] | None = None,
    ) -> tuple[bool, dict[str, Any] | None]:
        conversation_id = str(conversation["id"])
        # Direct store callers follow the same ordering as HTTP routes and
        # cleanup, including when a file_store is explicitly supplied.
        with (file_store.lock if file_store is not None else nullcontext()), self.lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT revision, deleted, payload
                FROM web_chat_conversations WHERE user_id=? AND conversation_id=?
                """,
                (user_id, conversation_id),
            ).fetchone()
            current = self._decode(row)
            current_revision = int(current["revision"]) if current else 0
            if current and current["deleted"]:
                connection.execute("ROLLBACK")
                return False, current
            if current_revision != expected_revision:
                connection.execute("ROLLBACK")
                return False, current
            # A queued/running server turn owns its input prefix. Ordinary
            # browser PUTs cannot mutate or erase it while execution is active.
            if current:
                protected = connection.execute("""
                    SELECT message_id,state,expires_at FROM web_chat_plugin_tasks
                    WHERE user_id=? AND conversation_id=? AND substr(holder,1,4)='srv_'
                """, (user_id,conversation_id)).fetchall()
                before = current.get("messages",[])
                after = conversation.get("messages",[])
                for task in protected:
                    index = next((i for i,m in enumerate(before) if m.get("id")==task["message_id"]),None)
                    if index is None:
                        continue
                    old = before[index]
                    if old.get("pending") and old.get("recoveryStatus")=="tool_planning" and task["expires_at"]>0:
                        if (before[:index+1]!=after[:index+1] or len(after)!=len(before)
                                or current.get("model")!=conversation.get("model")
                                or current.get("apiKeyId")!=conversation.get("apiKeyId")):
                            connection.rollback()
                            return False,current
                    elif not old.get("pending"):
                        incoming = next((m for m in after if m.get("id")==task["message_id"]),None)
                        if incoming and incoming.get("pending"):
                            connection.rollback()
                            return False,current
            initial_checkpoint = None
            if plugin_start is not None:
                mid,bindings = plugin_start
                messages = conversation.get("messages",[])
                if (not bindings or len(messages)<2 or messages[-1].get("id")!=mid
                        or messages[-1].get("role")!="assistant" or messages[-1].get("pending") is not True
                        or messages[-1].get("recoveryStatus")!="tool_planning"
                        or messages[-1].get("content") or messages[-1].get("requestId")
                        or messages[-1].get("toolEvents") or messages[-2].get("role")!="user"
                        or any(m.get("pending") for m in messages[:-1])):
                    raise ValueError("invalid server plugin turn")
                existing_task = connection.execute(
                    "SELECT 1 FROM web_chat_plugin_tasks WHERE user_id=? AND conversation_id=? AND message_id=?",
                    (user_id,conversation_id,mid)).fetchone()
                if existing_task:
                    connection.rollback()
                    return False,current
                active = connection.execute("""
                    SELECT COUNT(*) FROM web_chat_plugin_tasks
                    WHERE user_id=? AND expires_at>0 AND state IN ('running','interrupted')
                """,(user_id,)).fetchone()[0]
                if active>=20:
                    raise ValueError("too many pending plugin tasks")
                # The server, not a stale browser build, owns write-task capacity.
                if "github" in bindings:
                    from .web_chat_plugin_recovery_v1 import _github_write_requested
                    if _github_write_requested(messages[-2].get("content")):
                        messages[-1]["toolEventLimit"] = 36
                initial_checkpoint = {
                    "rounds":0,"tool_calls":0,"tool_events":[],
                    "tool_event_limit": conversation["messages"][-1].get("toolEventLimit", 6),
                    "auto_resume":True,"resume_connections":bindings,
                    "plan":{"request_id":"req_plugin_start_"+hashlib.sha256(
                        json.dumps([user_id,conversation_id,mid]).encode()).hexdigest()[:40],
                        "model":conversation["model"],"start_tool_calls":0,"calls":[]}}
            # Re-check file existence after acquiring SQLite's write lock.
            # A different server process may have deleted a file after the
            # route's initial metadata validation but before this transaction.
            new_file_ids = self._file_ids(conversation)
            if new_file_ids:
                if file_store is None:
                    connection.execute("ROLLBACK")
                    raise LookupError("conversation attachment service is unavailable")
                for file_id in new_file_ids:
                    item = file_store.get(file_id)
                    if item is None:
                        connection.execute("ROLLBACK")
                        raise LookupError("conversation attachment no longer exists")
                    try:
                        metadata = (file_store.root / item.path).lstat()
                    except OSError as error:
                        connection.execute("ROLLBACK")
                        raise LookupError("conversation attachment content is unavailable") from error
                    if (
                        not stat.S_ISREG(metadata.st_mode)
                        or metadata.st_nlink != 1
                        or metadata.st_size != item.size
                    ):
                        connection.execute("ROLLBACK")
                        raise LookupError("conversation attachment content is unavailable")
            revision = current_revision + 1
            saved = dict(conversation)
            # Organization is server-owned; stale clients cannot reset flags.
            saved.pop("organization", None)
            if current and current.get("organization"):
                saved["organization"] = current["organization"]
            if current:
                saved["createdAt"] = str(current.get("createdAt") or saved["createdAt"])
            # Client sync is not a new conversation activity. Preserve the
            # actual activity timestamp instead of promoting every replayed row.
            def activity(row):
                return (row.get('title'), [
                    (message.get('id'), message.get('role'), message.get('content'),
                     message.get('pending'))
                    for message in row.get('messages', [])
                ])
            if current and activity(saved)==activity(current):
                saved['updatedAt'] = current['updatedAt']
            else:
                saved['updatedAt'] = _now()
            serialized = json.dumps(saved, ensure_ascii=False, separators=(",", ":"))
            # The current-revision CAS and all ownership, attachment and
            # protected-turn checks already succeeded. No actual persisted
            # payload change means no new revision or conversation delta.
            # Never apply this to plugin_start (a separate server mutation),
            # a stale expected revision, or a tombstone.
            if current and plugin_start is None:
                current_payload = {k:v for k,v in current.items() if k not in {"revision","deleted"}}
                if (saved == current_payload
                        and json.dumps(saved, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                        == json.dumps(current_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))):
                    connection.execute("COMMIT")
                    return True, current
            self._adjust_file_references(
                connection, user_id,
                self._file_ids(current if current and not current.get("deleted") else None),
                self._file_ids(saved),
                saved["updatedAt"],
            )
            connection.execute(
                """
                INSERT INTO web_chat_conversations
                    (user_id, conversation_id, revision, updated_at, deleted, payload)
                VALUES (?, ?, ?, ?, 0, ?)
                ON CONFLICT(user_id, conversation_id) DO UPDATE SET
                    revision=excluded.revision,
                    updated_at=excluded.updated_at,
                    deleted=0,
                    payload=excluded.payload
                """,
                (user_id, conversation_id, revision, saved["updatedAt"], serialized),
            )
            self._replace_generated_references(connection, user_id, conversation_id, saved)
            if initial_checkpoint is not None:
                now = max(0.001,time.time())
                key = (user_id,conversation_id,plugin_start[0])
                connection.execute("INSERT INTO web_chat_plugin_tasks VALUES (?,?,?,'srv_queue','interrupted',?)",
                                   (*key,now))
                connection.execute("INSERT INTO web_chat_plugin_checkpoints VALUES (?,?,?,0,?,?)",
                                   (*key,json.dumps(initial_checkpoint,ensure_ascii=False,separators=(",",":")),now))
            connection.execute("COMMIT")
            return True, {**saved, "revision": revision, "deleted": False}

    def update_media_playback(
        self, user_id: str, conversation_id: str, message_id: str, request_id: str,
        file_id: str, position_ms: int, updated_at: int,
    ) -> tuple[bool, dict[str, Any] | None]:
        if (not _CONVERSATION_ID_RE.fullmatch(conversation_id)
                or not _MESSAGE_ID_RE.fullmatch(message_id)
                or not _REQUEST_ID_RE.fullmatch(request_id)
                or not re.fullmatch(r"[A-Za-z0-9_-]{6,100}", file_id)
                or type(position_ms) is not int or not 0 <= position_ms <= 604800000
                or type(updated_at) is not int or not 1 <= updated_at <= int(time.time()*1000)+300000):
            raise ValueError("invalid media playback checkpoint")
        with self.lock, closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT revision, deleted, payload
                FROM web_chat_conversations WHERE user_id=? AND conversation_id=?
                """,
                (user_id, conversation_id),
            ).fetchone()
            current = self._decode(row)
            if not current or current["deleted"]:
                connection.execute("ROLLBACK")
                return False, current
            message = next((item for item in current.get("messages", [])
                            if item.get("id") == message_id and item.get("role") == "assistant"
                            and item.get("requestId") == request_id), None)
            if message is None:
                connection.execute("ROLLBACK")
                return False, current
            playback: dict[str, dict[str, int | str]] = {}
            for item in message.get("mediaPlayback", []) if isinstance(message.get("mediaPlayback"), list) else []:
                if (not isinstance(item, dict)
                        or not isinstance(item.get("fileId"), str)
                        or not re.fullmatch(r"[A-Za-z0-9_-]{6,100}", item["fileId"])
                        or type(item.get("positionMs")) is not int
                        or not 0 <= item["positionMs"] <= 604800000
                        or type(item.get("updatedAt")) is not int or item["updatedAt"] < 1):
                    continue
                playback[item["fileId"]] = {
                    "fileId": item["fileId"],
                    "positionMs": item["positionMs"],
                    "updatedAt": item["updatedAt"],
                }
            previous = playback.get(file_id)
            if previous is not None and (updated_at, position_ms) <= (int(previous["updatedAt"]), int(previous["positionMs"])):
                connection.execute("ROLLBACK")
                return True, current
            playback[file_id] = {
                "fileId": file_id,
                "positionMs": position_ms,
                "updatedAt": updated_at,
            }
            message["mediaPlayback"] = sorted(
                playback.values(), key=lambda item: (-int(item["updatedAt"]), str(item["fileId"]))
            )[:10]
            saved = {key: value for key, value in current.items() if key not in {"revision", "deleted"}}
            # Playback checkpoint changes revision, not recent-chat order.
            saved["updatedAt"] = current["updatedAt"]
            revision = int(current["revision"]) + 1
            serialized = json.dumps(saved, ensure_ascii=False, separators=(",", ":"))
            connection.execute(
                """
                UPDATE web_chat_conversations
                SET revision=?, updated_at=?, payload=?
                WHERE user_id=? AND conversation_id=? AND deleted=0
                """,
                (revision, saved["updatedAt"], serialized, user_id, conversation_id),
            )
            connection.execute("COMMIT")
            return True, {**saved, "revision": revision, "deleted": False}

    def delete(
        self, user_id: str, conversation_id: str, expected_revision: int,
    ) -> tuple[bool, dict[str, Any] | None]:
        with self.lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT revision, deleted, payload
                FROM web_chat_conversations WHERE user_id=? AND conversation_id=?
                """,
                (user_id, conversation_id),
            ).fetchone()
            current = self._decode(row)
            current_revision = int(current["revision"]) if current else 0
            if current and current["deleted"]:
                connection.execute("ROLLBACK")
                return True, current
            if current_revision != expected_revision or (current and (current.get("organization") or {}).get("locked")):
                connection.execute("ROLLBACK")
                return False, current
            revision = current_revision + 1
            now = _now()
            self._adjust_file_references(
                connection, user_id,
                self._file_ids(current if current and not current.get("deleted") else None),
                set(), now,
            )
            if current:
                payload = {
                    "id": conversation_id,
                    "title": "",
                    "model": "",
                    "apiKeyId": "",
                    "createdAt": str(current.get("createdAt") or now),
                    "updatedAt": now,
                    "messages": [],
                }
            else:
                payload = {
                    "id": conversation_id,
                    "title": "",
                    "model": "",
                    "apiKeyId": "",
                    "createdAt": now,
                    "updatedAt": now,
                    "messages": [],
                }
            connection.execute(
                """
                INSERT INTO web_chat_conversations
                    (user_id, conversation_id, revision, updated_at, deleted, payload)
                VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(user_id, conversation_id) DO UPDATE SET
                    revision=excluded.revision,
                    updated_at=excluded.updated_at,
                    deleted=1,
                    payload=excluded.payload
                """,
                (user_id, conversation_id, revision, now, json.dumps(payload, ensure_ascii=False, separators=(",", ":"))),
            )
            self._replace_generated_references(connection, user_id, conversation_id, None)
            connection.execute("COMMIT")
            return True, {**payload, "revision": revision, "deleted": True}


def install_web_chat_conversations_v1(app: FastAPI) -> None:
    if getattr(app.state, "web_chat_conversations_v1_installed", False):
        return
    store = WebChatConversationStoreV1(Path(app.state.settings.data_dir))
    app.state.web_chat_conversations = store

    def current_user(request: Request) -> tuple[Any, dict[str, Any]]:
        accounts = getattr(request.app.state, "user_accounts", None)
        user = accounts.authenticate(request.cookies.get(USER_SESSION_COOKIE)) if accounts else None
        if not user:
            raise HTTPException(status_code=401, detail="user login required", headers=_PRIVATE_HEADERS)
        # The browser supplies its expected account, never an authentication
        # credential. A stale tab can otherwise write its old local text into
        # a newly logged-in account using the replacement same-origin cookie.
        expected_owner = request.headers.get("X-Chat2API-User-ID")
        if expected_owner is not None and expected_owner != str(user["user_id"]):
            raise HTTPException(status_code=409, detail="Web Chat account changed; reload the page", headers=_PRIVATE_HEADERS)
        return accounts, user

    @app.get("/api/user/chat/conversations")
    async def list_user_chat_conversations(request: Request):
        _, user = current_user(request)
        rows = store.list_for_user(str(user["user_id"]))
        return JSONResponse({"data": rows}, headers=_PRIVATE_HEADERS)

    @app.get("/api/user/chat/conversations/catalog")
    async def user_chat_conversation_catalog(request: Request):
        _, user = current_user(request)
        try:
            limit = int(request.query_params.get("limit") or "30")
            cursor = str(request.query_params.get("cursor") or "")
            result = await asyncio.to_thread(store.catalog_for_user, str(user["user_id"]), limit, cursor)
        except (ValueError, TypeError):
            raise HTTPException(status_code=422, detail="invalid conversation catalog page", headers=_PRIVATE_HEADERS)
        return JSONResponse(result, headers=_PRIVATE_HEADERS)

    @app.post("/api/user/chat/conversations/plugin-task")
    async def user_chat_plugin_task(request: Request):
        _, user = current_user(request)
        if user.get("is_guest") or not same_origin_admin_request(request):
            raise HTTPException(status_code=403, detail="authenticated same-origin request required", headers=_PRIVATE_HEADERS)
        try:
            body = json.loads(await _read_bounded_request_body(request, 524288))
            cid, mid = body["conversation_id"], body["message_id"]
            operation, holder = body["operation"], body.get("holder", "")
            if (not _CONVERSATION_ID_RE.fullmatch(cid) or not _MESSAGE_ID_RE.fullmatch(mid)
                    or operation not in {"claim", "renew", "completed", "interrupted", "status", "checkpoint", "takeover", "cancel"}
                    or (operation not in {"status","cancel"} and (not _MESSAGE_ID_RE.fullmatch(holder) or holder.startswith("srv_")))):
                raise ValueError("invalid task")
            raw_checkpoint = body.get("checkpoint")
            tool_event_limit = body.get(
                "tool_event_limit",
                raw_checkpoint.get("tool_event_limit", 6) if isinstance(raw_checkpoint, dict) else 6,
            )
            if type(tool_event_limit) is not int or tool_event_limit not in {6, 36}:
                raise ValueError("invalid tool event limit")
            if operation == "checkpoint" and isinstance(raw_checkpoint, dict):
                raw_checkpoint = dict(raw_checkpoint)
                raw_checkpoint.pop("resume_connections", None)
                if raw_checkpoint.get("auto_resume") is True:
                    from .plugin_connections_v1 import plugin_connection_binding
                    oauth = getattr(request.app.state,"plugin_oauth_store",None)
                    bindings = {}
                    # Bind every currently selected/connected provider for subsequent rounds.
                    for provider in ("github","gmail"):
                        binding = plugin_connection_binding(oauth,str(user["user_id"]),provider)
                        if binding:
                            bindings[provider] = binding
                    # Only the explicitly selected providers can be used by the
                    # detached planner, even if other OAuth connections exist.
                    selected = raw_checkpoint.get("selected_providers")
                    if not isinstance(selected,list) or any(p not in {"github","gmail"} for p in selected):
                        selected = []
                    raw_checkpoint["resume_connections"] = {p:v for p,v in bindings.items() if p in selected}
            checkpoint = _normalize_plugin_checkpoint(raw_checkpoint) if operation == "checkpoint" else None
            if checkpoint is not None and len(json.dumps(checkpoint, ensure_ascii=False).encode("utf-8")) > 393216:
                raise ValueError("plugin checkpoint is too large")
        except (ValueError, KeyError, TypeError, AttributeError, UnicodeDecodeError):
            raise HTTPException(status_code=422, detail="invalid plugin task", headers=_PRIVATE_HEADERS)
        if operation == "cancel":
            if request.headers.get("X-Chat2API-User-ID")!=str(user["user_id"]):
                raise HTTPException(status_code=409,detail="account changed",headers=_PRIVATE_HEADERS)
            result = await asyncio.to_thread(store.cancel_server_plugin_turn,str(user["user_id"]),cid,mid)
        else:
            result = await asyncio.to_thread(
                store.plugin_task, str(user["user_id"]), cid, mid, operation, holder, checkpoint, tool_event_limit,
            )
        # Full result rows are consumed only by the internal executor, not by
        # browser takeover responses (which may follow an OAuth account switch).
        result.pop("tool_results",None)
        return JSONResponse(result, headers=_PRIVATE_HEADERS)

    @app.get("/api/user/chat/conversations/changes")
    async def stream_user_chat_changes(request: Request):
        accounts, user = current_user(request)
        owner = str(user["user_id"])
        if request.headers.get("sec-fetch-site") not in {None, "", "same-origin", "none"}:
            raise HTTPException(status_code=403, detail="same-origin stream required", headers=_PRIVATE_HEADERS)
        cookie = request.cookies.get(USER_SESSION_COOKIE)

        async def events():
            previous = None
            # No text or identifiers are streamed. Initial invalidation
            # covers missed notifications. EventSource reconnects on EOF.
            for tick in range(30):
                if await request.is_disconnected():
                    return
                current = accounts.authenticate(cookie)
                if not current or str(current["user_id"]) != owner:
                    return
                generation = await asyncio.to_thread(store.change_generation, owner)
                if generation != previous:
                    previous = generation
                    yield "event: changed\ndata: {}\n\n"
                elif tick % 10 == 0:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(1)

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={**_PRIVATE_HEADERS, "X-Accel-Buffering": "no"})

    @app.post("/api/user/chat/conversations/delta")
    async def delta_user_chat_conversations(request: Request):
        _, user = current_user(request)
        if not same_origin_admin_request(request):
            raise HTTPException(status_code=403, detail="same-origin request required", headers=_PRIVATE_HEADERS)
        raw = await _read_bounded_request_body(request, 16384)
        try:
            payload = json.loads(raw)
            known = payload.get("known") if isinstance(payload, dict) else None
            if (not isinstance(known, dict) or len(known) > 50
                    or any(not _CONVERSATION_ID_RE.fullmatch(cid)
                           or type(revision) is not int or not 0 <= revision <= 2**53 - 1
                           for cid, revision in known.items())):
                raise ValueError("invalid revision manifest")
        except (ValueError, TypeError, UnicodeDecodeError):
            raise HTTPException(status_code=422, detail="invalid revision manifest", headers=_PRIVATE_HEADERS)
        return JSONResponse({"data": store.delta_for_user(str(user["user_id"]), known)},
                            headers=_PRIVATE_HEADERS)

    @app.get("/api/user/chat/library")
    async def list_user_chat_library(request: Request):
        accounts, user = current_user(request)
        user_id = str(user["user_id"])
        try:
            limit = int(request.query_params.get("limit") or "50")
            after = str(request.query_params.get("after") or "")
            scope = str(request.query_params.get("scope") or "referenced")
            if scope not in {"referenced", "unreferenced", "generated"} or not 1 <= limit <= 100:
                raise ValueError("invalid library page")
            cursor_pattern = _GENERATED_FILE_ID_RE if scope == "generated" else _FILE_ID_RE
            if after and not cursor_pattern.fullmatch(after):
                raise ValueError("invalid library cursor")
            refs = store.list_file_references_for_user(user_id, after, limit) if scope == "referenced" else []
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="invalid library page", headers=_PRIVATE_HEADERS)
        if scope == "generated":
            archive = getattr(request.app.state, "generated_files", None)
            if archive is None:
                raise HTTPException(status_code=503, detail="generated file archive unavailable", headers=_PRIVATE_HEADERS)
            rows = await asyncio.to_thread(archive.list_owned, accounts.key_ids(user_id), after, limit)
            data = []
            cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
            for row in rows[:limit]:
                count = store.generated_reference_count(user_id, row["id"], row["request_id"])
                data.append({"id": row["id"], "filename": row["filename"], "mime_type": row["mime"],
                             "bytes": row["size"], "created_at": row["created_at"], "source": "generated",
                             "reference_count": count,
                             "deletable": not user.get("is_guest") and count == 0
                             and archive.old_enough(row["created_at"], cutoff)})
            return JSONResponse({
                "data": data,
                "next_cursor": rows[limit-1]["id"] if len(rows) > limit else None,
            }, headers=_PRIVATE_HEADERS)
        file_store = getattr(request.app.state, "file_store", None)
        if file_store is None:
            raise HTTPException(status_code=503, detail="file service unavailable", headers=_PRIVATE_HEADERS)
        if scope == "unreferenced":
            # Do not expose newly uploaded drafts to cleanup actions. Only
            # older, browser-originated attachments are eligible for listing.
            cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
            # All production save/delete/retention paths take FileStore
            # before the reference DB. The library must use the same order.
            with file_store.lock, store.file_reference_snapshot_guard() as referenced:
                candidates = []
                for item in sorted(file_store.items.values(), key=lambda row: row.file_id):
                    if (item.file_id <= after or item.file_id in referenced or item.source != "web_chat"
                            or item.pending_delete or not accounts.owns_key(user_id, str(item.owner_key_id))):
                        continue
                    try:
                        created = datetime.fromisoformat(item.created_at.replace("Z", "+00:00"))
                        if created.tzinfo is None or created > cutoff:
                            continue
                    except (ValueError, TypeError, OverflowError):
                        continue
                    candidates.append(item)
                    if len(candidates) > limit:
                        break
                return JSONResponse({
                    "data": [{**item.public(), "reference_count": 0} for item in candidates[:limit]],
                    "next_cursor": candidates[limit-1].file_id if len(candidates) > limit else None,
                }, headers=_PRIVATE_HEADERS)
        data = []
        for ref in refs[:limit]:
            item = file_store.get(ref["file_id"])
            if (item is None or item.pending_delete
                    or not accounts.owns_key(user_id, str(item.owner_key_id))):
                continue
            data.append({**item.public(), "reference_count": int(ref["ref_count"])})
        # Advance by the index cursor, even when a missing or unauthorized
        # storage row was omitted. The next page must never repeat a gap.
        return JSONResponse({
            "data": data,
            "next_cursor": refs[limit - 1]["file_id"] if len(refs) > limit else None,
        }, headers=_PRIVATE_HEADERS)

    @app.get("/api/user/chat/conversations/search")
    async def search_user_chat_conversations(request: Request):
        _, user = current_user(request)
        query = str(request.query_params.get("q") or "")
        try:
            limit = int(request.query_params.get("limit") or "50")
            rows = store.search_for_user(str(user["user_id"]), query, limit)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="search query or limit is invalid", headers=_PRIVATE_HEADERS)
        return JSONResponse({"data": rows}, headers=_PRIVATE_HEADERS)

    @app.post("/api/user/chat/conversations/{conversation_id}/messages/{message_id}/share")
    async def create_user_chat_message_share(conversation_id: str, message_id: str, request: Request):
        _, user = current_user(request)
        if user.get("is_guest") or not same_origin_admin_request(request):
            raise HTTPException(status_code=403, detail="authenticated same-origin request required", headers=_PRIVATE_HEADERS)
        try:
            body = json.loads(await _read_bounded_request_body(request, 1024))
        except (ValueError, TypeError, UnicodeDecodeError):
            body = {}
        if not isinstance(body, dict) or body.get("confirm") is not True:
            raise HTTPException(status_code=422, detail="explicit public sharing confirmation required", headers=_PRIVATE_HEADERS)
        try:
            result = await asyncio.to_thread(store.create_message_share, str(user["user_id"]), conversation_id, message_id)
        except LookupError:
            raise HTTPException(status_code=404, detail="message not found or not yet synchronized", headers=_PRIVATE_HEADERS)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error), headers=_PRIVATE_HEADERS)
        return JSONResponse(result, status_code=201, headers=_PRIVATE_HEADERS)

    @app.delete("/api/user/chat/conversations/{conversation_id}/messages/{message_id}/share")
    async def revoke_user_chat_message_shares(conversation_id: str, message_id: str, request: Request):
        _, user = current_user(request)
        if not same_origin_admin_request(request):
            raise HTTPException(status_code=403, detail="same-origin request required", headers=_PRIVATE_HEADERS)
        try:
            count = await asyncio.to_thread(store.revoke_message_shares, str(user["user_id"]), conversation_id, message_id)
        except LookupError:
            raise HTTPException(status_code=404, detail="message not found", headers=_PRIVATE_HEADERS)
        return JSONResponse({"revoked":count}, headers=_PRIVATE_HEADERS)

    @app.get("/chat/share/{token}", include_in_schema=False)
    async def public_chat_message_share(token: str):
        body = await asyncio.to_thread(store.read_message_share, token)
        headers = {**_PRIVATE_HEADERS, "X-Robots-Tag":"noindex, nofollow",
                   "Referrer-Policy":"no-referrer",
                   "Content-Security-Policy":"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"}
        if body is None:
            return HTMLResponse("<!doctype html><meta charset=utf-8><title>分享已失效</title><p>分享链接不存在、已撤销或已过期。</p>",
                                status_code=404, headers=headers)
        return HTMLResponse("<!doctype html><html lang=zh-CN><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            "<title>共享聊天</title><style>body{margin:40px auto;padding:0 20px;max-width:760px;font:16px/1.65 system-ui}"
            "pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}</style>"
            "<h1>共享聊天</h1><p>仅共享文字快照，私有附件不包含在内。</p><pre>"
            + html.escape(body) + "</pre></html>", headers=headers)

    @app.patch("/api/user/chat/conversations/{conversation_id}/organization")
    async def update_user_chat_organization(conversation_id: str, request: Request):
        _, user = current_user(request)
        if not same_origin_admin_request(request):
            raise HTTPException(status_code=403, detail="same-origin request required", headers=_PRIVATE_HEADERS)
        try:
            patch = json.loads(await _read_bounded_request_body(request, 2048))
            result = await asyncio.to_thread(store.update_organization, str(user["user_id"]), conversation_id, patch)
        except LookupError:
            raise HTTPException(status_code=404, detail="conversation not found", headers=_PRIVATE_HEADERS)
        except (ValueError, TypeError, UnicodeDecodeError) as error:
            raise HTTPException(status_code=422, detail=str(error), headers=_PRIVATE_HEADERS)
        return JSONResponse(result, headers=_PRIVATE_HEADERS)

    @app.get("/api/user/chat/conversations/{conversation_id}")
    async def user_chat_conversation_detail(conversation_id: str, request: Request):
        accounts, user = current_user(request)
        if not _CONVERSATION_ID_RE.fullmatch(conversation_id):
            raise HTTPException(status_code=404, detail="conversation not found", headers=_PRIVATE_HEADERS)
        row = await asyncio.to_thread(store.get_for_user, str(user["user_id"]), conversation_id)
        if row is None:
            raise HTTPException(status_code=404, detail="conversation not found", headers=_PRIVATE_HEADERS)
        # Backfill trustworthy legacy timing on read without promoting the
        # conversation or mutating its optimistic revision.
        missing = [message for message in row.get("messages", [])
                   if message.get("role") == "assistant" and not message.get("pending")
                   and message.get("requestId") and not message.get("finishedAt")]
        telemetry = getattr(request.app.state, "telemetry", None)
        if missing and telemetry is not None:
            records = await asyncio.to_thread(telemetry.get_many_archived,
                {message["requestId"] for message in missing})
            for message in missing:
                record = records.get(message["requestId"]) or {}
                owner_key = str(record.get("api_key_id") or "")
                if not owner_key or not accounts.owns_key(str(user["user_id"]), owner_key):
                    continue
                if record.get("finished_at"):
                    message["finishedAt"] = record["finished_at"]
                    if not message["requestId"].startswith("req_plugin_") and not message.get("toolEvents"):
                        message["startedAt"] = record.get("recorded_at") or message.get("createdAt")
        return JSONResponse({"conversation": row}, headers=_PRIVATE_HEADERS)

    @app.get("/api/user/chat/conversations/{conversation_id}/export")
    async def export_user_chat_conversation(conversation_id: str, request: Request):
        _, user = current_user(request)
        if not _CONVERSATION_ID_RE.fullmatch(conversation_id):
            raise HTTPException(status_code=404, detail="conversation not found", headers=_PRIVATE_HEADERS)
        row = store.get_for_user(str(user["user_id"]), conversation_id)
        if row is None:
            raise HTTPException(status_code=404, detail="conversation not found", headers=_PRIVATE_HEADERS)
        exported = dict(row)
        exported.pop("revision", None)
        exported.pop("deleted", None)
        return JSONResponse(
            {
                "format": _CONVERSATION_EXPORT_FORMAT,
                "version": 1,
                "exportedAt": _now(),
                "conversation": exported,
            },
            headers={
                **_PRIVATE_HEADERS,
                "Content-Disposition": f'attachment; filename="chat2api-conversation-{conversation_id}.json"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.post("/api/user/chat/conversations/import")
    async def import_user_chat_conversation(request: Request):
        accounts, user = current_user(request)
        if not same_origin_admin_request(request):
            raise HTTPException(status_code=403, detail="same-origin request required", headers=_PRIVATE_HEADERS)
        max_import_bytes = _MAX_IMPORT_BYTES + 8192
        raw_body = await _read_bounded_request_body(request, max_import_bytes)
        try:
            body = json.loads(raw_body)
        except (TypeError, ValueError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="invalid JSON body", headers=_PRIVATE_HEADERS)
        if (
            not isinstance(body, dict)
            or body.get("format") != _CONVERSATION_EXPORT_FORMAT
            or type(body.get("version")) is not int
            or body.get("version") != 1
            or not isinstance(body.get("conversation"), dict)
        ):
            raise HTTPException(status_code=422, detail="conversation export format is unsupported", headers=_PRIVATE_HEADERS)
        conversation_id = str(body["conversation"].get("id") or "")
        file_store = getattr(request.app.state, "file_store", None)
        if file_store is None:
            raise HTTPException(status_code=503, detail="file service unavailable", headers=_PRIVATE_HEADERS)
        with file_store.lock:
            try:
                conversation = normalize_conversation(
                    conversation_id, body["conversation"],
                    accounts=accounts, telemetry=request.app.state.telemetry,
                    user_id=str(user["user_id"]), file_store=file_store,
                )
                saved, row = store.upsert(
                    str(user["user_id"]), conversation, 0, file_store,
                )
            except LookupError:
                raise HTTPException(status_code=404, detail="conversation resource not found", headers=_PRIVATE_HEADERS)
            except ValueError as error:
                raise HTTPException(status_code=422, detail=str(error), headers=_PRIVATE_HEADERS)
        if not saved:
            return JSONResponse(
                {"detail": "conversation ID already exists", "conversation": row},
                status_code=409, headers=_PRIVATE_HEADERS,
            )
        return JSONResponse({"conversation": row}, status_code=201, headers=_PRIVATE_HEADERS)

    @app.put("/api/user/chat/conversations/{conversation_id}")
    async def save_user_chat_conversation(conversation_id: str, request: Request):
        accounts, user = current_user(request)
        if not same_origin_admin_request(request):
            raise HTTPException(status_code=403, detail="same-origin request required", headers=_PRIVATE_HEADERS)
        raw_body = await _read_bounded_request_body(
            request, _MAX_CONVERSATION_BYTES + 8192,
        )
        try:
            body = json.loads(raw_body)
        except (TypeError, ValueError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="invalid JSON body", headers=_PRIVATE_HEADERS)
        if not isinstance(body, dict):
            raise HTTPException(status_code=422, detail="conversation payload must be an object", headers=_PRIVATE_HEADERS)
        expected_revision = body.get("expected_revision")
        if type(expected_revision) is not int or expected_revision < 0:
            raise HTTPException(status_code=422, detail="expected_revision is invalid", headers=_PRIVATE_HEADERS)
        file_store = getattr(request.app.state, "file_store", None)
        if file_store is None:
            raise HTTPException(status_code=503, detail="file service unavailable", headers=_PRIVATE_HEADERS)
        plugin_start = None
        if "plugin_start" in body:
            from .plugin_connections_v1 import plugin_connection_binding
            from .web_chat_identity_v1 import resolve_web_chat_principal, web_chat_model_decision
            spec = body["plugin_start"]
            raw = body.get("conversation")
            if (user.get("is_guest") or request.headers.get("X-Chat2API-User-ID")!=str(user["user_id"])):
                raise HTTPException(status_code=403,detail="registered account required",headers=_PRIVATE_HEADERS)
            if (not isinstance(spec,dict) or set(spec)!={"message_id","providers"}
                    or not isinstance(spec.get("message_id"),str) or not _MESSAGE_ID_RE.fullmatch(spec["message_id"])
                    or not isinstance(spec.get("providers"),list) or not 1<=len(spec["providers"])<=2
                    or any(p not in ("github","gmail") for p in spec["providers"]) or not isinstance(raw,dict)
                    or not isinstance(raw.get("model"),str) or not isinstance(raw.get("apiKeyId"),str)):
                raise HTTPException(status_code=422,detail="invalid plugin start",headers=_PRIVATE_HEADERS)
            if not callable(getattr(request.app.state,"execute_plugin_provider_tool",None)):
                raise HTTPException(status_code=503,detail="plugin executor unavailable",headers=_PRIVATE_HEADERS)
            _,principal = await resolve_web_chat_principal(request,raw["apiKeyId"])
            model = raw["model"]
            if model.lower() in {"gpt-image","gpt-live","gpt-live-mini","chatgpt-web"} or not web_chat_model_decision(request.app,principal,model).get("allowed"):
                raise HTTPException(status_code=403,detail="plugin model not allowed",headers=_PRIVATE_HEADERS)
            oauth = getattr(request.app.state,"plugin_oauth_store",None)
            bindings = {p:plugin_connection_binding(oauth,str(user["user_id"]),p) for p in spec["providers"]}
            if not all(bindings.values()):
                raise HTTPException(status_code=409,detail="plugin connection unavailable",headers=_PRIVATE_HEADERS)
            plugin_start = (spec["message_id"],bindings)
        # Serialize attachment validation/reference increments with user/API
        # file deletion in this process. The SQLite conversation transaction
        # then commits the new reference counts atomically with the revision.
        with file_store.lock:
            try:
                conversation = normalize_conversation(
                    conversation_id, body.get("conversation"),
                    accounts=accounts, telemetry=request.app.state.telemetry,
                    user_id=str(user["user_id"]),
                    file_store=file_store,
                )
            except LookupError:
                raise HTTPException(status_code=404, detail="conversation resource not found", headers=_PRIVATE_HEADERS)
            except ValueError as error:
                raise HTTPException(status_code=422, detail=str(error), headers=_PRIVATE_HEADERS)
            try:
                saved, row = store.upsert(
                    str(user["user_id"]), conversation, expected_revision, file_store, plugin_start,
                )
            except ValueError as error:
                raise HTTPException(status_code=422,detail=str(error),headers=_PRIVATE_HEADERS)
            except LookupError:
                raise HTTPException(status_code=404, detail="conversation attachment no longer exists", headers=_PRIVATE_HEADERS)
        if not saved:
            return JSONResponse(
                {"detail": "conversation revision conflict", "conversation": row},
                status_code=409, headers=_PRIVATE_HEADERS,
            )
        return JSONResponse({"conversation": row, **({"plugin_queued":True} if plugin_start else {})}, headers=_PRIVATE_HEADERS)

    @app.post("/api/user/chat/conversations/{conversation_id}/media-playback")
    async def update_user_chat_media_playback(conversation_id: str, request: Request):
        accounts, user = current_user(request)
        if not same_origin_admin_request(request):
            raise HTTPException(status_code=403, detail="same-origin request required", headers=_PRIVATE_HEADERS)
        if not _CONVERSATION_ID_RE.fullmatch(conversation_id):
            raise HTTPException(status_code=404, detail="conversation not found", headers=_PRIVATE_HEADERS)
        try:
            body = json.loads(await _read_bounded_request_body(request, 4096))
            if (not isinstance(body, dict)
                    or set(body) != {"message_id", "request_id", "file_id", "position_ms", "updated_at"}):
                raise ValueError("invalid playback checkpoint")
            message_id = body["message_id"]
            request_id = body["request_id"]
            file_id = body["file_id"]
            position_ms = body["position_ms"]
            updated_at = body["updated_at"]
            if (not isinstance(message_id, str) or not _MESSAGE_ID_RE.fullmatch(message_id)
                    or not isinstance(request_id, str) or not _REQUEST_ID_RE.fullmatch(request_id)
                    or not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{6,100}", file_id)
                    or type(position_ms) is not int or not 0 <= position_ms <= 604800000
                    or type(updated_at) is not int or not 1 <= updated_at <= int(time.time()*1000)+300000):
                raise ValueError("invalid playback checkpoint")
        except (ValueError, TypeError, KeyError, UnicodeDecodeError, json.JSONDecodeError):
            raise HTTPException(status_code=422, detail="invalid playback checkpoint", headers=_PRIVATE_HEADERS)
        telemetry = getattr(request.app.state, "telemetry", None)
        telemetry_row = await asyncio.to_thread(telemetry.get_archived, request_id) if telemetry is not None else None
        key_id = str((telemetry_row or {}).get("api_key_id") or "")
        if not telemetry_row or not key_id or not accounts.owns_key(str(user["user_id"]), key_id):
            raise HTTPException(status_code=404, detail="request not found", headers=_PRIVATE_HEADERS)
        try:
            saved, row = await asyncio.to_thread(
                store.update_media_playback,
                str(user["user_id"]), conversation_id, message_id, request_id,
                file_id, position_ms, updated_at,
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error), headers=_PRIVATE_HEADERS)
        if not saved or row is None:
            raise HTTPException(status_code=404, detail="conversation media not found", headers=_PRIVATE_HEADERS)
        message = next(item for item in row["messages"] if item.get("id") == message_id)
        return JSONResponse({
            "revision": int(row["revision"]),
            "mediaPlayback": message.get("mediaPlayback", []),
        }, headers=_PRIVATE_HEADERS)

    @app.delete("/api/user/chat/conversations/{conversation_id}")
    async def delete_user_chat_conversation(conversation_id: str, request: Request):
        _, user = current_user(request)
        if not same_origin_admin_request(request):
            raise HTTPException(status_code=403, detail="same-origin request required", headers=_PRIVATE_HEADERS)
        raw_revision = request.query_params.get("expected_revision")
        try:
            expected_revision = int(raw_revision) if raw_revision is not None else -1
        except (TypeError, ValueError):
            expected_revision = -1
        if expected_revision < 0:
            raise HTTPException(status_code=422, detail="expected_revision is invalid", headers=_PRIVATE_HEADERS)
        if not _CONVERSATION_ID_RE.fullmatch(conversation_id):
            raise HTTPException(status_code=404, detail="conversation not found", headers=_PRIVATE_HEADERS)
        deleted, row = store.delete(str(user["user_id"]), conversation_id, expected_revision)
        if not deleted:
            return JSONResponse(
                {"detail": "conversation revision conflict", "conversation": row},
                status_code=409, headers=_PRIVATE_HEADERS,
            )
        return JSONResponse({"conversation": row}, headers=_PRIVATE_HEADERS)

    app.state.web_chat_conversations_v1_installed = True
