from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator
from urllib.parse import quote

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import ValidationError

from .admin import admin_response
from .admin_auth import same_origin_admin_request
from .api_keys import ApiKeyStore, ApiPrincipal, UNSET
from .broker import RequestBroker, RequestState, VOICE_WORKER_RESUME_GRACE_SECONDS
from .chat_tool_references_v1 import (
    apply_inline_citation_markers, extract_tool_references, normalize_tool_references,
)
from .web_chat_event_journal_v1 import WebChatEventJournal
from .web_chat_terminal_replay_v1 import (
    is_already_finalized_worker_terminal,
    is_replayed_mode1_terminal, replayed_terminal_projection,
)
from .chat_request_service import ChatRequestService
from .web_chat_cancellation_v1 import (
    WebChatAdmissionCancelled, WebChatCancellationSignal,
    await_worker_admission_or_cancel,
)
from .chat_media_deadline_v171 import chat_timeout_window, worker_chat_timeout, long_form_text_requested
from .chat_progress_stream_v196 import status_from_diagnostics, progress_is_real
from .chat_stream_delivery_v194 import StagedStreamText, final_text_chunks, sse_heartbeat_interval
from .stream_detached_terminal_v219 import settle_detached_stream
from .sse_asgi_transport_truth_v284 import SSETransportTruth
from .terminal_archive_singleflight_v277 import archive_once
from .mixed_media_archive_v280 import archive_mixed_reply
from .archive_write_stop_v280 import ArchiveWriteStop
from .config import Settings, get_settings
from .file_store import FileIntegrityError, FileStore
from .media_archive_v173 import MediaArchive
from .api_mode_guard import ApiModeGuardMiddleware
from .generated_files_v196 import GeneratedFileArchive
from .generated_file_staging_v238 import GeneratedFileStaging
from .generated_file_deferred_v247 import DeferredGeneratedFiles, FileStillProcessing, FileTransferFailed
from .rich_content_v196 import manifest as rich_content_manifest
from .native_content_v1 import (NativeContentStore, NativeChunkAssembler, native_delivery_fingerprint,
                                native_layout_summary, native_unique_dimension_candidates,
                                native_image_identity_candidates, native_visible_asset_projection,
                                native_public_v1_tree)
from .native_dom_evidence_v1 import NativeDomEvidenceStore
from .native_capture_audit_v281 import capture_comparison
from .native_snapshot_finality_v282 import native_snapshot_finality, native_terminal_view, native_interaction_digest
from .native_dynamic_media_v1 import interaction_image_projection
from .media_public_origin_v187 import effective_media_base_url, media_base_for_request
from .response_history_media_v188 import history_safe_response_text
from .responses_multimodal_input_v183 import (
    attachment_specs as canonical_attachment_specs,
    validate_document_file,
    validate_image_file,
    verify_raster_image,
)
from .media_handoff import StreamMediaMarkerGate
from .models import (
    ApiKeyCreate,
    ApiKeyUpdate,
    ChatCompletionRequest,
    ClientSummary,
    ExtensionRegistration,
    ExtensionRegistrationResult,
    FileUploadRequest,
    ImageGenerationRequest,
    TestRunCreate,
)
from .prompting import build_prompt
from .registry import ClientRegistry
from .worker_socket_guard import WorkerSocketGuard
from .telemetry import DuplicateRequestIdentity, TelemetryStore, parse_request_since, _restart_provisional_prefix
from .request_task_control_v1 import expire_stale_running_requests
from .runtime_contract import SERVER_RUNTIME_VERSION
from .runtime_code_identity import runtime_code_sha
from .worker_probe_store import WorkerProbeStore
from .test_runs import TestRunStore
from .playground_truth_v170 import (reconcile_playground_runs, reconcile_playground_request_terminal,
                                  compact_playground_outcome, present_playground_run)
from .playground_stream_contract_v293 import playground_stream_attribution
from .playground_request_evidence_v207 import request_test_index, playground_link
from .token_usage import usage_for
from .quota_reservation_runtime_v1 import (
    authorize_wallet_dispatch,
    is_request_id_conflict,
    reserve_image_generation_quota,
    reserve_request_quota,
)

logger = logging.getLogger("chat2api")
APP_VERSION = "0.5.0"


def web_chat_delivery_text(final_text: str, source_text: str, terminal: dict[str, Any]) -> str:
    """Return the exact Web Chat projection while keeping canonical answer bytes untouched."""
    if not isinstance(final_text, str) or final_text != source_text or not isinstance(terminal, dict):
        return final_text if isinstance(final_text, str) else ""
    diagnostics = terminal.get("diagnostics")
    diagnostics = diagnostics if isinstance(diagnostics, dict) else {}
    if (
        diagnostics.get("response_boundary_prompt_echo_removed") is True
        or diagnostics.get("native_citation_text_match") is not True
    ):
        return final_text
    references = normalize_tool_references([
        *extract_tool_references(terminal.get("metadata")),
        *normalize_tool_references(terminal.get("references")),
    ])
    if not references:
        return final_text
    return apply_inline_citation_markers(final_text, references)


async def _telemetry_upsert_best_effort(
    telemetry: Any, row: dict[str, Any], *, request_id: str, projection: str,
) -> None:
    """Persist an optional telemetry projection without owning request success."""
    try:
        await telemetry.upsert(row)
    except Exception:
        logger.exception(
            "Best-effort telemetry projection failed request_id=%s projection=%s",
            request_id, projection,
        )


def _native_snapshot_persist_best_effort(
    native_content: Any, request_id: str, owner: str,
    diagnostics: dict[str, Any],
) -> bool:
    """Persist native content without allowing archive I/O to reverse Broker finality."""
    if not owner:
        return False
    try:
        return bool(native_content.persist(request_id, owner))
    except Exception:
        diagnostics["native_snapshot_persist_error"] = "persistence-failed"
        logger.exception(
            "Native snapshot persistence failed request_id=%s",
            request_id,
        )
        return False


async def _publish_worker_event_with_native_snapshot_persistence(
    broker: Any,
    native_content: Any,
    telemetry: Any,
    request_id: str,
    active_state: Any,
    message_type: str,
    message: dict[str, Any],
    **publish_kwargs: Any,
) -> bool:
    """Persist a completed request's native sidecar before Broker wakes its waiter.

    The Worker has already committed the request-owned snapshot before sending
    chat.completed. Persist it before publish_worker_event resolves the request
    future; otherwise the API handler can compute native finality while this
    disk-persistence proof is still pending.
    """
    if (
        message_type == "chat.completed"
        and active_state is not None
        and getattr(active_state, "terminal_event_type", None) is None
        and getattr(active_state, "completed_mono", None) is None
    ):
        row = telemetry.get(request_id) or {}
        owner = str(row.get("api_key_id") or "")
        diagnostics = getattr(active_state, "diagnostics", None)
        if isinstance(diagnostics, dict):
            diagnostics["native_snapshot_persisted"] = _native_snapshot_persist_best_effort(
                native_content, request_id, owner, diagnostics,
            )
    return await broker.publish_worker_event(
        request_id, message, **publish_kwargs,
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or get_settings()
    registry = ClientRegistry(config.data_dir)
    event_journal = WebChatEventJournal(config.data_dir)
    broker = RequestBroker()
    broker.event_journal = event_journal
    chat_request_service = ChatRequestService(registry, broker)
    # The request origin is the actual dispatch socket; disconnection of an
    # old socket must not terminate requests already sent on its replacement.
    registry.request_broker = broker
    telemetry = TelemetryStore(config.data_dir)
    worker_probes = WorkerProbeStore(config.data_dir)
    native_dom_evidence = NativeDomEvidenceStore(config.data_dir)
    native_content = NativeContentStore(config.data_dir)
    native_chunks = NativeChunkAssembler(native_content)
    api_keys = ApiKeyStore(config.data_dir, config.api_key)
    telemetry.usage_accounting = api_keys.account_completed_usage
    file_store = FileStore(config.data_dir)
    media_archive = MediaArchive(config.data_dir, config.api_key)
    generated_files = GeneratedFileArchive(media_archive)
    generated_staging = GeneratedFileStaging(media_archive.root)
    generated_files.staging = generated_staging
    deferred_generated_files = DeferredGeneratedFiles(generated_files)
    test_runs = TestRunStore(config.data_dir)
    replay_finalizing: set[str] = set()

    async def request_timeout_watchdog() -> None:
        while True:
            try:
                expired = await expire_stale_running_requests(telemetry, broker, registry)
                if expired:
                    logger.warning(
                        "Automatically marked %s request(s) timeout after 15 minutes of active running",
                        expired,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Request timeout watchdog failed")
            await asyncio.sleep(30)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        journal_ready = True
        try:
            await event_journal.open()
        except Exception:
            journal_ready = False
            broker.event_journal = None
            app.state.web_chat_event_journal = None
            logger.exception("Mode 1 event journal unavailable; Mode 2 remains available")
        await registry.load()
        await telemetry.load()
        await api_keys.load()
        recovered_queued = await telemetry.recover_queued_after_restart(set(broker.requests))
        if recovered_queued:
            logger.warning(
                "Recovered %s queued request(s) from the previous process as stalled",
                recovered_queued,
            )
        recovered_paused = await telemetry.recover_paused_after_restart(set(broker.requests))
        if recovered_paused:
            logger.warning(
                "Recovered %s paused request(s) from the previous process as stalled because their delivery queues were in memory",
                recovered_paused,
            )
        recovered_running = await telemetry.recover_running_after_restart(
            set(broker.requests), event_journal if journal_ready else None,
        )
        if recovered_running:
            logger.warning(
                "Recovered %s Mode 1 running request(s); waiting up to 120 seconds for durable Worker terminal replay",
                recovered_running,
            )
        wallet_reconciler = getattr(app.state, "wallet_charge_reconciler", None)
        billing_store = getattr(app.state, "user_billing", None)
        if billing_store is not None:
            try:
                unstarted_wallet_holds = await asyncio.to_thread(
                    billing_store.unstarted_admissions
                )
            except Exception as error:
                unstarted_wallet_holds = []
                logger.warning(
                    "Wallet pre-dispatch startup scan deferred error_type=%s",
                    type(error).__name__,
                )
            quota_store = getattr(app.state, "quota_reservations", None)
            for hold in unstarted_wallet_holds:
                request_id = str(hold.get("request_id") or "")
                user_id = str(hold.get("user_id") or "")
                token_row = None
                if quota_store is not None and request_id:
                    try:
                        token_row = await asyncio.to_thread(quota_store.get, request_id)
                    except Exception as error:
                        logger.warning(
                            "Pre-dispatch token reservation lookup deferred request_id=%s error_type=%s",
                            request_id, type(error).__name__,
                        )
                key_id = str((token_row or {}).get("key_id") or "")
                existing = telemetry.get(request_id) if request_id else None
                if existing is None and request_id:
                    persisted_lookup = getattr(telemetry, "get_many_persisted", None)
                    if callable(persisted_lookup):
                        try:
                            existing = (await asyncio.to_thread(
                                persisted_lookup, {request_id},
                            )).get(request_id)
                        except Exception as error:
                            logger.warning(
                                "Pre-dispatch telemetry lookup deferred request_id=%s error_type=%s",
                                request_id, type(error).__name__,
                            )
                existing_key_id = str((existing or {}).get("api_key_id") or "")
                if key_id and existing_key_id and key_id != existing_key_id:
                    logger.error(
                        "Pre-dispatch wallet/token identity conflict request_id=%s",
                        request_id,
                    )
                    continue
                if str((existing or {}).get("status") or "").lower() == "completed":
                    logger.error(
                        "Pre-dispatch wallet marker conflicts with completed telemetry request_id=%s",
                        request_id,
                    )
                    continue
                existing_diagnostics = (
                    existing.get("diagnostics")
                    if isinstance((existing or {}).get("diagnostics"), dict) else {}
                )
                row_payload = {
                    **(existing or {}),
                    "request_id": request_id,
                    "status": "stalled",
                    "error": "Server restarted before Worker dispatch",
                    "diagnostics": {
                        **existing_diagnostics,
                        "request_admission_recovery": "server-restart-before-worker-dispatch",
                        "request_admission_failure_kind": "server_restart",
                    },
                }
                if key_id or existing_key_id:
                    row_payload["api_key_id"] = key_id or existing_key_id
                try:
                    recovered_row = await telemetry.upsert(row_payload)
                except Exception as error:
                    recovered_row = telemetry.get(request_id) if request_id else None
                    recovered_row = recovered_row or existing
                    logger.warning(
                        "Wallet pre-dispatch telemetry recovery failed request_id=%s error_type=%s",
                        request_id, type(error).__name__,
                    )
                # The first persisted completed terminal always wins. Do not
                # release a hold if contradictory completion evidence exists;
                # leave it for normal charge reconciliation instead.
                if str((recovered_row or {}).get("status") or "").lower() == "completed":
                    logger.error(
                        "Pre-dispatch wallet marker conflicts with completed telemetry request_id=%s",
                        request_id,
                    )
                    continue
                if quota_store is not None and key_id:
                    try:
                        await asyncio.to_thread(quota_store.release, request_id, key_id)
                    except Exception as error:
                        logger.warning(
                            "Pre-dispatch token hold release deferred request_id=%s error_type=%s",
                            request_id, type(error).__name__,
                        )
                if user_id and request_id:
                    try:
                        await asyncio.to_thread(
                            billing_store.release_reservation,
                            request_id, user_id,
                            reason="server_restart_before_worker_dispatch",
                        )
                    except Exception as error:
                        logger.warning(
                            "Pre-dispatch wallet hold release deferred request_id=%s error_type=%s",
                            request_id, type(error).__name__,
                        )
        if callable(wallet_reconciler) and billing_store is not None:
            for user_id in billing_store.active_reservation_user_ids():
                try:
                    wallet_reconciler(user_id)
                except Exception as error:
                    # An unresolved hold remains reserved; startup must not
                    # invent a release or prevent unrelated users from serving.
                    logger.warning(
                        "Wallet reservation startup recovery deferred error_type=%s",
                        type(error).__name__,
                    )
        quota_store = getattr(app.state, "quota_reservations", None)
        if quota_store is not None and getattr(app.state, "quota_reservation_runtime_enabled", False):
            # Recover terminal telemetry before expiring old reservations.
            # TelemetryStore persists a terminal row before its accounting
            # callback; a crash in that gap leaves the reservation reserved,
            # not committing, and must not lose a completed charge.
            replayed_reservations = await quota_store.recover_committing(telemetry, api_keys)
            reconciled_reservations = quota_store.reconcile(api_keys)
            expired_reservations = quota_store.expire_reservations()
            if expired_reservations or replayed_reservations or reconciled_reservations:
                logger.info(
                    "Quota reservation startup recovery expired=%s replayed=%s reconciled=%s",
                    expired_reservations, replayed_reservations, reconciled_reservations,
                )
        await file_store.load()
        conversation_files = getattr(app.state, "web_chat_conversations", None)

        async def expire_web_chat_conversations() -> int:
            if conversation_files is None:
                return 0
            total = 0
            while True:
                expired = await asyncio.to_thread(
                    conversation_files.expire_old_conversations, 500,
                )
                total += expired
                if expired < 500:
                    return total

        async def cleanup_web_chat_orphan_files() -> int:
            if conversation_files is None:
                return 0

            def cleanup_under_file_lock() -> int:
                # Use the same lock order as conversation saves and user/API
                # file deletion: FileStore -> conversation-reference database.
                # This prevents a new reference being committed between the
                # reference snapshot and orphan unlink in this process.
                with file_store.lock:
                    with conversation_files.file_reference_snapshot_guard() as referenced:
                        protected = set(referenced)
                        video_store = getattr(app.state, "video_generation_store", None)
                        if video_store is not None:
                            protected.update(video_store.referenced_file_ids())
                        return file_store.delete_expired_web_chat_files(
                            protected,
                            older_than_seconds=90 * 86400,
                            limit=500,
                        )

            return await asyncio.to_thread(cleanup_under_file_lock)

        generated_cleanup_cursor = ""

        async def cleanup_web_chat_generated_files() -> int:
            nonlocal generated_cleanup_cursor
            if conversation_files is None:
                return 0
            # Automatic generated-file deletion is opt-in via the existing
            # conversation retention policy, and never touches Mode 2 keys.
            days = int(conversation_files.retention_policy()["retention_days"])
            accounts = getattr(app.state, "user_accounts", None)
            if days <= 0 or accounts is None:
                return 0
            cutoff = datetime.now(timezone.utc) - timedelta(days=max(90, days))
            owners = {key_id: item.internal_owner_user_id
                      for key_id, item in list(api_keys.keys.items())
                      if item.internal_owner_user_id}

            def scan(after: str):
                removed = 0
                rows = generated_files.aged_candidates(cutoff, after, limit=500)
                for row in rows:
                    user_id = owners.get(row["owner"])
                    if not user_id or not accounts.owns_key(user_id, row["owner"]):
                        continue
                    request = telemetry.get(row["request_id"]) or {}
                    if request and (request.get("api_key_id") != row["owner"]
                                    or str(request.get("status") or "").lower()
                                    not in {"completed", "error", "cancelled", "stalled", "timeout"}):
                        continue
                    with conversation_files.generated_deletion_guard(
                        user_id, row["id"], row["request_id"]
                    ) as allowed:
                        if allowed:
                            try:
                                removed += int(generated_files.delete(
                                    row["id"], owner=row["owner"], cutoff=cutoff))
                            except (PermissionError, ValueError, OSError):
                                logger.warning("Skipped unavailable generated archive object during retention")
                return removed, rows[-1]["id"] if len(rows) == 500 else ""

            removed, generated_cleanup_cursor = await asyncio.to_thread(scan, generated_cleanup_cursor)
            return removed

        try:
            expired_conversations = await expire_web_chat_conversations()
            if expired_conversations:
                logger.info(
                    "Expired %s Web Chat conversation(s) under the configured retention policy",
                    expired_conversations,
                )
            removed_web_chat_files = await cleanup_web_chat_orphan_files()
            if removed_web_chat_files:
                logger.info(
                    "Expired %s unreferenced Web Chat attachment(s)",
                    removed_web_chat_files,
                )
            removed_generated = await cleanup_web_chat_generated_files()
            if removed_generated:
                logger.info("Expired %s unreferenced Web Chat generated file(s)", removed_generated)
        except Exception:
            # Retention is best-effort maintenance. A failed scan must not
            # affect chat startup or delete files with uncertain references.
            logger.exception("Web Chat attachment retention scan failed")

        async def expire_web_chat_orphan_files() -> None:
            while True:
                await asyncio.sleep(24 * 60 * 60)
                try:
                    expired = await expire_web_chat_conversations()
                    if expired:
                        logger.info("Expired %s Web Chat conversation(s)", expired)
                    removed = await cleanup_web_chat_orphan_files()
                    if removed:
                        logger.info("Expired %s unreferenced Web Chat attachment(s)", removed)
                    removed_generated = await cleanup_web_chat_generated_files()
                    if removed_generated:
                        logger.info("Expired %s unreferenced Web Chat generated file(s)", removed_generated)
                except Exception:
                    logger.exception("Web Chat attachment retention scan failed")

        await test_runs.load()
        recovered_runs = await test_runs.recover_interrupted()
        if recovered_runs:
            logger.warning("Recovered %s interrupted playground test run(s) as stalled", len(recovered_runs))
        if config.api_key in {"", "change-me"}:
            logger.warning("CHAT2API_API_KEY is using an unsafe default. Change it before remote exposure.")
        if config.pairing_code in {"", "change-me-pairing"}:
            logger.warning("CHAT2API_PAIRING_CODE is using an unsafe default. Change it before remote exposure.")

        async def expire_lost_web_chat_leases() -> None:
            while True:
                await asyncio.sleep(1.0)
                try:
                    expired = await telemetry.expire_recovering_after_restart(
                        event_journal if journal_ready else None,
                        protected_request_ids=replay_finalizing,
                    )
                    if expired:
                        logger.warning(
                            "Marked %s Mode 1 request(s) stalled after Worker terminal replay grace expired",
                            expired,
                        )
                except Exception:
                    logger.exception("Mode 1 restart recovery watchdog failed")

        recovery_watchdog = asyncio.create_task(expire_lost_web_chat_leases())
        file_retention_task = asyncio.create_task(expire_web_chat_orphan_files())
        request_timeout_task = asyncio.create_task(request_timeout_watchdog())
        plugin_recovery_task = plugin_cancel_task = None
        if getattr(app.state,"web_chat_conversations",None) is not None:
            from .web_chat_plugin_recovery_v1 import run_plugin_recovery_scheduler, run_plugin_cancellation_scheduler
            plugin_recovery_task = asyncio.create_task(run_plugin_recovery_scheduler(app))
            plugin_cancel_task = asyncio.create_task(run_plugin_cancellation_scheduler(app))
        native_video_cleanup_start = getattr(app.state, "start_native_video_cleanup", None)
        if callable(native_video_cleanup_start):
            await native_video_cleanup_start()
        video_review_start = getattr(app.state, "start_video_review_scheduler", None)
        if callable(video_review_start):
            await video_review_start()
        try:
            yield
        finally:
            await registry.flush_telemetry()
            video_review_stop = getattr(app.state, "stop_video_review_scheduler", None)
            if callable(video_review_stop):
                await video_review_stop()
            native_video_cleanup_stop = getattr(app.state, "stop_native_video_cleanup", None)
            if callable(native_video_cleanup_stop):
                await native_video_cleanup_stop()
            recovery_watchdog.cancel()
            file_retention_task.cancel()
            request_timeout_task.cancel()
            for plugin_task in (plugin_recovery_task,plugin_cancel_task):
                if plugin_task is not None:
                    plugin_task.cancel()
                    await asyncio.gather(plugin_task,return_exceptions=True)
            try:
                await recovery_watchdog
            except asyncio.CancelledError:
                pass
            try:
                await file_retention_task
            except asyncio.CancelledError:
                pass
            try:
                await request_timeout_task
            except asyncio.CancelledError:
                pass

    app = FastAPI(
        title="chat2api",
        version=APP_VERSION,
        description="OpenAI-compatible browser bridge for text, files, vision and ChatGPT Images.",
        lifespan=lifespan,
    )
    app.state.settings = config
    app.state.registry = registry
    app.state.broker = broker
    app.state.chat_request_service = chat_request_service
    app.state.web_chat_event_journal = event_journal
    app.state.telemetry = telemetry
    app.state.worker_probes = worker_probes
    app.state.native_dom_evidence = native_dom_evidence
    app.state.native_content = native_content
    app.state.api_keys = api_keys
    app.state.file_store = file_store
    app.state.media_archive = media_archive
    app.state.generated_files = generated_files
    app.state.generated_staging = generated_staging
    app.state.deferred_generated_files = deferred_generated_files
    app.state.test_runs = test_runs
    # Keep detached-stream supervisors alive until their Broker terminal is persisted.
    app.state.detached_sse_tasks = set()
    # Mode 1 cancellation signals cover the queued/admission window before a
    # RequestBroker lease exists. The same lock serializes queued cancellation
    # against the transition to running + the initial Worker dispatch.
    app.state.web_chat_cancel_events = {}
    app.state.web_chat_cancel_lock = asyncio.Lock()

    @app.exception_handler(HTTPException)
    async def mode2_http_exception_handler(request: Request, error: HTTPException):
        if not request.url.path.startswith("/v1/"):
            return await http_exception_handler(request, error)
        detail = error.detail
        if isinstance(detail, dict) and isinstance(detail.get("error"), dict):
            payload = {"error": detail["error"]}
        else:
            values = detail if isinstance(detail, dict) else {}
            if isinstance(detail, dict):
                message = str(values.get("message") or values.get("detail") or "Request failed")
            else:
                message = str(detail or "Request failed")
            status_code = int(error.status_code)
            default_type = (
                "authentication_error" if status_code == 401 else
                "permission_error" if status_code == 403 else
                "not_found_error" if status_code == 404 else
                "conflict_error" if status_code == 409 else
                "rate_limit_error" if status_code == 429 else
                "server_error" if status_code >= 500 else
                "invalid_request_error"
            )
            payload = {"error": {
                "message": message,
                "type": str(values.get("type") or default_type),
                "param": values.get("param"),
                "code": values.get("code"),
            }}
        return JSONResponse(payload, status_code=error.status_code, headers=error.headers)

    @app.exception_handler(RequestValidationError)
    async def mode2_validation_exception_handler(request: Request, error: RequestValidationError):
        if not request.url.path.startswith("/v1/"):
            return await request_validation_exception_handler(request, error)
        errors = error.errors()
        first = errors[0] if errors else {}
        location = first.get("loc") or ()
        param = ".".join(str(part) for part in location if part not in {"body", "query", "path", "header", "cookie"})
        return JSONResponse({
            "error": {
                "message": str(first.get("msg") or "Invalid request"),
                "type": "invalid_request_error",
                "param": param or None,
                "code": str(first.get("type") or "invalid_request_error"),
            }
        }, status_code=422)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.origins,
        allow_credentials=config.origins != ["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # Pure ASGI receive/send observer: records HTTP disconnect and actual
    # body send boundaries, never contents, and never owns Broker terminal.
    app.add_middleware(SSETransportTruth, telemetry=telemetry)
    # Guard the optional API mode extension before request handlers and transport
    # observers. Every /v1 request is pinned to the OpenAI-compatible API path.
    app.add_middleware(ApiModeGuardMiddleware)

    def supplied_token(authorization: str | None, x_api_key: str | None) -> str:
        supplied = (x_api_key or "").strip()
        if authorization and authorization.lower().startswith("bearer "):
            supplied = authorization[7:].strip()
        return supplied

    def master_principal() -> ApiPrincipal:
        return ApiPrincipal(
            key_id="master",
            name="CHAT2API_API_KEY",
            kind="master",
            scopes=("admin", "chat", "models", "files", "images"),
        )

    async def require_api_key(
        authorization: str | None = Header(default=None),
        x_api_key: str | None = Header(default=None),
    ) -> ApiPrincipal:
        supplied = supplied_token(authorization, x_api_key)
        if not supplied:
            raise HTTPException(status_code=401, detail="Missing API key")
        if config.api_key and secrets.compare_digest(supplied, config.api_key):
            return master_principal()
        principal = await api_keys.authenticate(supplied)
        if not principal:
            raise HTTPException(status_code=401, detail="Invalid or disabled API key")
        # A managed key selected in Client Configuration is reserved for the
        # authenticated Web Chat Mode 1 adapter. Do not let the same bearer
        # credential silently fall back to the generic OpenAI-compatible Mode 2
        # ingress. User-owned keys are never selected as the shared key and
        # continue to use the original /v1 Mode 2 contract.
        control_plane = getattr(app.state, "control_plane", None)
        configured_mode1_key_id = (
            control_plane.client_api_key_id() if control_plane is not None else ""
        )
        if configured_mode1_key_id and principal.key_id == configured_mode1_key_id:
            raise HTTPException(
                status_code=403,
                detail=(
                    "This API Key is reserved for Web Chat Mode 1. "
                    "Use the signed-in Web Chat client; user-created API Keys remain Mode 2."
                ),
            )
        return principal

    async def require_admin_key(
        authorization: str | None = Header(default=None),
        x_api_key: str | None = Header(default=None),
    ) -> ApiPrincipal:
        supplied = supplied_token(authorization, x_api_key)
        if not supplied:
            raise HTTPException(status_code=401, detail="Missing administrator API key")
        if config.api_key and secrets.compare_digest(supplied, config.api_key):
            return master_principal()
        if await api_keys.authenticate(supplied):
            raise HTTPException(status_code=403, detail="Managed API keys cannot access administrator endpoints")
        raise HTTPException(status_code=401, detail="Invalid administrator API key")

    @app.get("/api/admin/web-chat-retention", dependencies=[Depends(require_admin_key)])
    async def admin_web_chat_retention() -> dict[str, Any]:
        store = getattr(app.state, "web_chat_conversations", None)
        if store is None:
            raise HTTPException(status_code=503, detail="Web Chat conversation service unavailable")
        return store.retention_policy()

    @app.put("/api/admin/web-chat-retention")
    async def update_admin_web_chat_retention(
        payload: dict[str, Any],
        principal: ApiPrincipal = Depends(require_admin_key),
    ) -> dict[str, Any]:
        store = getattr(app.state, "web_chat_conversations", None)
        if store is None:
            raise HTTPException(status_code=503, detail="Web Chat conversation service unavailable")
        retention_days = payload.get("retention_days")
        if type(retention_days) is not int or not 0 <= retention_days <= 3650:
            raise HTTPException(status_code=422, detail="retention_days must be an integer between 0 and 3650")
        policy = store.set_retention_days(retention_days)
        logger.warning(
            "Web Chat conversation retention policy changed admin_key_id=%s retention_days=%s",
            principal.key_id, retention_days,
        )
        return policy

    def probe_worker_id(client_id: str) -> str:
        client = registry.clients.get(client_id)
        metadata = (client.metadata if client and isinstance(client.metadata, dict) else {})
        return str(metadata.get("linux_worker_id") or metadata.get("worker_id") or client_id)

    def probe_policy(client_id: str) -> dict[str, Any]:
        return worker_probes.effective(probe_worker_id(client_id))

    def require_scope(principal: ApiPrincipal, scope: str) -> None:
        if principal.kind != "master" and scope not in principal.scopes:
            raise HTTPException(status_code=403, detail=f"API key does not have {scope!r} permission")

    @app.get("/api/admin/media-storage", dependencies=[Depends(require_admin_key)])
    async def media_storage_settings() -> dict[str, object]:
        return media_archive.public_config()

    @app.put("/api/admin/media-storage", dependencies=[Depends(require_admin_key)])
    async def configure_media_storage(payload: dict[str, Any]) -> dict[str, object]:
        try:
            return media_archive.configure(payload)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @app.post("/api/admin/media-storage/test", dependencies=[Depends(require_admin_key)])
    async def media_storage_test() -> dict[str, object]:
        try:
            return await asyncio.to_thread(media_archive.test_backend)
        except RuntimeError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.post("/api/admin/media-storage/backfill-thumbnails", dependencies=[Depends(require_admin_key)])
    async def backfill_media_thumbnails(
        limit: int = Query(default=100, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, object]:
        # Explicit bounded maintenance; does not alter originals, owners or
        # bearer links. A large archive can be paginated via next_offset.
        return await asyncio.to_thread(media_archive.repair_thumbnails, limit, offset)

    @app.get("/api/admin/media-storage/files", dependencies=[Depends(require_admin_key)])
    async def media_storage_files(limit: int = Query(default=80, ge=1, le=200)) -> dict[str, object]:
        return {"data": media_archive.list_items(limit)}

    @app.delete("/api/admin/media-storage/files/{media_id}", dependencies=[Depends(require_admin_key)])
    async def delete_archived_media(media_id: str) -> dict[str, bool]:
        try:
            deleted = await asyncio.to_thread(media_archive.delete, media_id)
        except (ValueError, OSError) as error:
            raise HTTPException(status_code=503, detail="Cannot remove media from the storage provider") from error
        if not deleted:
            raise HTTPException(status_code=404, detail="Unknown media")
        return {"deleted": True}

    @app.get("/v1/media/{media_id}")
    async def owned_media_metadata(
        media_id: str, request: Request, principal: ApiPrincipal = Depends(require_api_key),
    ) -> Response:
        # This is a chat2api extension endpoint, not an OpenAI standard resource.
        # Require an image/chat-capable key and resolve the owner before returning
        # bearer-capability asset URLs. Never expose the storage provider key.
        if principal.kind != "master" and not {"chat", "images"}.intersection(principal.scopes):
            raise HTTPException(status_code=403, detail="API key lacks media permission")
        try:
            item = await asyncio.to_thread(
                media_archive.describe, media_id, principal.key_id, admin=principal.kind == "master",
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Unknown media") from None
        origin = media_archive._config().get("public_base_url") or media_base_for_request(request)
        asset = f"{origin}/api/media/{item['id']}/{item.pop('token')}"
        return JSONResponse({**item, "object": "chat2api.media", "url": asset,
                             "thumbnail_url": asset + "/thumbnail"},
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/media/{media_id}/{access_token}")
    @app.get("/api/media/{media_id}/{access_token}/{variant}")
    async def media_download(media_id: str, access_token: str, variant: str = "") -> Response:
        if variant not in {"", "original", "thumbnail"}:
            raise HTTPException(status_code=404, detail="Unknown variant")
        try:
            payload, mime = await asyncio.to_thread(media_archive.load, media_id, access_token, variant == "thumbnail")
        except (KeyError, FileNotFoundError):
            raise HTTPException(status_code=404, detail="Unknown media") from None
        except (ValueError, OSError):
            # Return explicit storage-unavailable instead of HTTP 200 with
            # corrupt original bytes (or a raw internal exception/traceback).
            # This is not a Worker/Broker request terminal transition.
            raise HTTPException(
                status_code=503, detail="Media storage integrity unavailable"
            ) from None
        return Response(payload, media_type=mime, headers={
            "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
            "Content-Disposition": "inline" if mime.startswith("image/") else "attachment",
            "Cache-Control": "private, max-age=86400",
        })


    @app.get("/api/admin/media-storage/generated-files", dependencies=[Depends(require_admin_key)])
    async def generated_file_inventory(limit: int = Query(default=80, ge=1, le=200)) -> dict[str, object]:
        return {"data": generated_files.list_items(limit)}

    @app.delete("/api/admin/media-storage/generated-files/{file_id}", dependencies=[Depends(require_admin_key)])
    async def delete_generated_file(file_id: str) -> dict[str, bool]:
        def delete_with_reference_guard():
            identity = generated_files.deletion_identity(file_id)
            if identity is None:
                return False
            owner_key, request_id = identity
            accounts = getattr(app.state, "user_accounts", None)
            conversations = getattr(app.state, "web_chat_conversations", None)
            user_id = accounts.owner_for_key(owner_key) if accounts is not None else None
            if conversations is not None and user_id:
                with conversations.generated_deletion_guard(user_id, file_id, request_id) as allowed:
                    if not allowed:
                        raise HTTPException(status_code=409, detail="Generated file is referenced by a saved Web Chat conversation")
                    return generated_files.delete(file_id)
            return generated_files.delete(file_id)

        try:
            deleted = await asyncio.to_thread(delete_with_reference_guard)
        except (ValueError, OSError) as error:
            raise HTTPException(status_code=503, detail="Cannot remove generated file from storage") from error
        if not deleted:
            raise HTTPException(status_code=404, detail="Unknown generated file")
        return {"deleted": True}

    @app.get("/v1/generated-files/{file_id}")
    async def generated_file_metadata(
        file_id: str, request: Request, principal: ApiPrincipal = Depends(require_api_key),
    ) -> Response:
        if principal.kind != "master" and "chat" not in principal.scopes:
            raise HTTPException(status_code=403, detail="API key lacks chat permission")
        try:
            record = await asyncio.to_thread(
                generated_files.describe, file_id, principal.key_id,
                admin=principal.kind == "master",
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Unknown generated file") from None
        origin = media_archive._config().get("public_base_url") or media_base_for_request(request)
        url = f"{origin}/api/generated-files/{record['id']}/{record.pop('token')}"
        return JSONResponse({**record, "object": "chat2api.generated_file", "url": url},
                            headers={"Cache-Control": "no-store"})

    inline_generated_media_mimes = frozenset({
        "audio/mpeg", "audio/wav", "audio/mp4", "audio/ogg", "audio/flac",
        "video/mp4", "video/webm",
    })

    def generated_file_response(data: bytes, mime: str, filename: str,
                                request: Request) -> Response:
        from urllib.parse import quote
        if mime not in inline_generated_media_mimes:
            return Response(data, media_type="application/octet-stream", headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "sandbox",
                "Cache-Control": "private, max-age=86400",
                "X-Chat2API-File-MIME": mime,
            })
        total = len(data)
        headers = {
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(filename, safe='')}",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Accept-Ranges": "bytes",
            "Cache-Control": "private, max-age=86400",
            "X-Chat2API-File-MIME": mime,
        }
        range_header = str(request.headers.get("range") or "").strip()
        if len(range_header) > 80:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{total}"})
        if not range_header:
            return Response(data, media_type=mime, headers=headers)
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header, re.IGNORECASE)
        if not match or not any(match.groups()) or total <= 0:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{total}"})
        first, last = match.groups()
        if first:
            start = int(first)
            end = int(last) if last else total - 1
        else:
            suffix = int(last)
            if suffix <= 0:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{total}"})
            start = max(0, total - suffix)
            end = total - 1
        if start >= total or end < start:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{total}"})
        end = min(end, total - 1)
        payload = data[start:end + 1]
        headers["Content-Range"] = f"bytes {start}-{end}/{total}"
        headers["Content-Length"] = str(len(payload))
        return Response(payload, status_code=206, media_type=mime, headers=headers)

    @app.get("/api/generated-files/pending/{file_id}/{access_token}")
    async def download_deferred_generated_file(file_id: str, access_token: str,
                                               request: Request) -> Response:
        try:
            data, mime, filename = await asyncio.to_thread(
                deferred_generated_files.read, file_id, access_token)
        except FileStillProcessing:
            return JSONResponse(
                {"status": "processing", "message": "文件正在转存，请稍后重试"},
                status_code=202,
                headers={"Cache-Control": "no-store", "Retry-After": "3",
                         "X-Chat2API-File-Status": "processing"},
            )
        except FileTransferFailed:
            return JSONResponse(
                {"status": "failed", "message": "文件转存未完成，请重新发起生成"},
                status_code=503,
                headers={"Cache-Control": "no-store",
                         "X-Chat2API-File-Status": "failed"},
            )
        except (KeyError, FileNotFoundError):
            raise HTTPException(status_code=404, detail="Unknown generated file") from None
        except (ValueError, OSError):
            raise HTTPException(status_code=503, detail="Generated file storage integrity unavailable") from None
        response = generated_file_response(data, mime, filename, request)
        response.headers["X-Chat2API-File-Status"] = "ready"
        response.headers["Cache-Control"] = "private, max-age=300"
        return response

    @app.get("/api/generated-files/pending/{file_id}/{access_token}/status")
    async def status_deferred_generated_file(file_id: str, access_token: str) -> Response:
        try:
            value = await asyncio.to_thread(
                deferred_generated_files.status, file_id, access_token)
        except KeyError:
            raise HTTPException(status_code=404, detail="Unknown generated file") from None
        return JSONResponse(value, headers={"Cache-Control": "no-store"})

    @app.get("/api/generated-files/{file_id}/{access_token}")
    async def download_generated_file(file_id: str, access_token: str,
                                      request: Request) -> Response:
        try:
            data, mime, filename = await asyncio.to_thread(generated_files.read, file_id, access_token)
        except (KeyError, FileNotFoundError):
            raise HTTPException(status_code=404, detail="Unknown generated file") from None
        except (ValueError, OSError):
            # A missing/corrupt S3/local object must never be a successful
            # delivery; do not expose backend paths or credentials to clients.
            raise HTTPException(status_code=503, detail="Generated file storage integrity unavailable") from None
        # Documents/code remain forced downloads. Only verified media types
        # are inline-playable by the native Web Chat renderer.
        return generated_file_response(data, mime, filename, request)

    # Native rich content is an independent, authenticated presentation sidecar.
    # Standard /v1/chat/completions and Responses SSE events are never replaced.
    async def native_owner(request_id: str, principal: ApiPrincipal) -> tuple[str, dict]:
        if principal.kind != "master" and "chat" not in principal.scopes:
            raise HTTPException(status_code=403, detail="API key lacks chat permission")
        row = await asyncio.to_thread(telemetry.get_archived, request_id)
        if not row:
            raise HTTPException(status_code=404, detail="Unknown request")
        owner = str(row.get("api_key_id") or "")
        if not owner or (principal.kind != "master" and owner != principal.key_id):
            raise HTTPException(status_code=404, detail="Unknown request")
        return owner, row

    async def native_response_snapshot(request_id: str, owner: str,
                                       *, watch_pending_archive: bool = False,
                                       preserve_native_tree: bool = False) -> dict | None:
        snapshot = native_content.get(request_id, owner)
        if not snapshot:
            return None
        row = await asyncio.to_thread(telemetry.get_archived, request_id) or {}
        if str(row.get("api_key_id") or "") != owner:
            return None
        # Historical req_3a882bb5: rev12 persisted, then final capture failed
        # structural-max-children. Never serve that old revision as final
        # native content. Running requests may still show live increments.
        finality_row = native_terminal_view(row, broker.requests.get(request_id))
        # Only the single authoritative native finality decision may publish.
        # Legacy unverified-final is NOT safe merely because it is not an
        # explicit rejection. Keep in-progress snapshots provisional only;
        # completed requests require a proven final revision and ACK.
        finality_status = native_snapshot_finality(finality_row, snapshot)
        if finality_status not in {"live-provisional", "verified-final"}:
            return None
        # Reuse the *same* archived media records as the canonical Markdown.
        # Never return a ChatGPT blob URL or a model-generated remote URL.
        assets = []
        asset_metadata = []
        for media in (row.get("response_media") or [])[:40]:
            if not isinstance(media, dict):
                continue
            # Standalone image generation may retain an upstream source URL
            # in "url"; the verified, owned MediaArchive URL wins.
            for raw in (media.get("owned_url"), media.get("url")):
                uri = raw if isinstance(raw, str) else ""
                if re.fullmatch(
                    r"https://[^/?#]+(?::[0-9]{1,5})?/api/media/[a-zA-Z0-9_-]{6,100}/[a-zA-Z0-9_-]{8,150}",
                    uri,
                ):
                    assets.append(uri)
                    asset_metadata.append({"width":media.get("width"),
                                           "height":media.get("height"),
                                           "sha256":media.get("sha256")})
                    break
        # Only an exact server-committed successor may replace the original
        # media slot inventory. Keep canonical response_media and Mode 2
        # output immutable; interaction-only URLs are same-origin routes.
        proof = row.get("native_interaction_proof")
        if (preserve_native_tree and isinstance(proof,dict)
                and proof.get("revision")==snapshot.get("revision")
                and proof.get("sha256")==native_interaction_digest(snapshot)
                and "image_manifest" in proof):
            try:
                assets,asset_metadata = await asyncio.to_thread(
                    interaction_image_projection,media_archive,owner,request_id,snapshot,proof["image_manifest"])
            except (ValueError,KeyError,OSError,sqlite3.Error):
                assets,asset_metadata = [],[]
        # Files are derived only from this request's archived final reply.
        # Never forward unverified model-provided or upstream temporary URLs.
        files = []
        pending_archive_pollable = False
        final_text = str(row.get("response_text") or "")
        for item in (row.get("response_generated_files") or [])[:10]:
            if not isinstance(item, dict):
                continue
            url, name = item.get("url"), item.get("filename")
            if (not isinstance(url, str) or not isinstance(name, str)
                or not 1 <= len(name) <= 180 or not 1 <= len(url) <= 500
                or url not in final_text
                or not re.fullmatch(
                    r"https://[^/?#]+(?::[0-9]{1,5})?/api/generated-files/"
                    r"(?:pending/pgen_[a-f0-9]{32}/[a-zA-Z0-9_-]{16,150}"
                    r"|[a-zA-Z0-9_-]{6,100}/[a-zA-Z0-9_-]{8,150})", url
                )):
                continue
            status = str(item.get("status") or "")
            size = item.get("bytes", item.get("size"))
            if (status not in {"processing", "archived", "ready"}
                or type(size) is not int or not 0 <= size <= 24 * 1024 * 1024):
                continue
            # GeneratedFileArchive.archive_reply stores the original bytes in
            # a committed transaction before emitting its permanent file URL
            # with status="archived". The old native sidecar mapped every
            # "archived" record to "processing" forever; unlike the deferred
            # pending-URL workflow, these records are ALREADY downloadable and
            # have no manifest polling path. Normalize only permanent,
            # syntactically validated archive URLs. An inconsistent
            # pending URL marked archived must NOT be treated as ready.
            if status == "archived" and "/pending/" not in url:
                status = "ready"
            # File descriptors are immutable after the OpenAI terminal, but
            # the deferred archive continues running. Resolve the real state
            # from its durable SQLite manifest on each authenticated read.
            if status == "processing" and "/pending/" in url:
                pending_id, pending_token = url.rsplit("/", 2)[-2:]
                try:
                    # SQLite can wait for a concurrent archive writer. Do
                    # not block unrelated API requests or SSE heartbeats on
                    # the event loop while reading the durable file state.
                    pending_state = (await asyncio.to_thread(
                        deferred_generated_files.status, pending_id, pending_token,
                    )).get("status")
                    if pending_state == "ready":
                        status = "ready"
                    elif pending_state == "failed":
                        status = "failed"
                    elif pending_state in {"processing", "pending"}:
                        # Only a successfully checked durable manifest may
                        # extend the non-authoritative sidecar lifecycle.
                        # Missing/locked SQLite must not keep a socket open.
                        pending_archive_pollable = True
                except (KeyError, OSError, sqlite3.Error):
                    # SQLite can raise OperationalError on locked/unavailable
                    # storage. A failed optional sidecar status read must not
                    # turn a completed OpenAI request into an HTTP 500 or
                    # terminate native SSE. Never invent a ready file.
                    pass
            file_descriptor = {
                "filename": name, "url": url, "bytes": size,
                "status": status if status in {"ready", "failed"} else "processing",
            }
            mime_type = item.get("mime_type")
            if isinstance(mime_type, str) and mime_type:
                file_descriptor["mime_type"] = mime_type
            files.append(file_descriptor)
        # Keep every image slot aligned with img.media_index. Full byte proofs
        # are safe for every consumer. The authenticated Web Chat renderer can
        # also show individually byte-proven slots from a partial proof while
        # rendering empty slots as integrity placeholders; legacy v1 clients
        # retain their all-or-nothing projection.
        candidates = native_image_identity_candidates(snapshot, asset_metadata)
        if candidates["status"] == "verified-sha256":
            visible_assets = [assets[index] for index in candidates["indices"]]
        elif preserve_native_tree and candidates["status"] == "verified-sha256-partial":
            visible_assets = native_visible_asset_projection(assets, candidates)
        elif candidates["status"] == "verified-sha256-partial":
            visible_assets = []
        else:
            visible_assets = []
        result = {**snapshot,
                  "root": snapshot["root"] if preserve_native_tree else native_public_v1_tree(snapshot["root"]),
                  "assets": visible_assets, "files": files,
                  "image_asset_candidates": candidates}
        # The Web Chat renderer consumes the full, already validated native
        # tree (including safe SVG attributes and MathML tags). The legacy
        # public v1 endpoint keeps its compatibility projection unchanged.
        if preserve_native_tree:
            result["finality"] = finality_status
        # Internal loop-only flag; do not change strict public native v1
        # schema or expose file transport internals to external clients.
        if watch_pending_archive:
            result["_pending_archive_pollable"] = pending_archive_pollable
        return result

    # The user-session Web Chat adapter reuses this exact read/finality and
    # archived-media authority; it does not create a second native store.
    app.state.native_response_snapshot = native_response_snapshot

    @app.get("/v1/native-content/{request_id}")
    async def read_native_content(
        request_id: str, principal: ApiPrincipal = Depends(require_api_key),
    ) -> Response:
        owner, initial_row = await native_owner(request_id, principal)
        try:
            snapshot = await native_response_snapshot(request_id, owner)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        if snapshot is None:
            raise HTTPException(status_code=404, detail="No native snapshot")
        return JSONResponse(snapshot, headers={
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        })

    @app.get("/v1/native-content/{request_id}/events")
    async def stream_native_content(
        request_id: str, principal: ApiPrincipal = Depends(require_api_key),
    ) -> StreamingResponse:
        owner, initial_row = await native_owner(request_id, principal)

        async def changes() -> AsyncIterator[str]:
            last = None
            # The sidecar may arrive after the client subscribes. No terminal
            # authority or worker lease is owned by this stream.
            for tick in range(3600):
                try:
                    current = await native_response_snapshot(
                        request_id, owner, watch_pending_archive=True)
                    pending_archive_pollable = bool(
                        current and current.pop("_pending_archive_pollable", False))
                    # Archival can finish *after* the last DOM revision. The
                    # newly verified media URLs must be delivered even when the
                    # Worker produced no further layout mutation.
                    signature = native_delivery_fingerprint(current)
                    if signature is not None and signature != last:
                        last = signature
                        yield "event: native.snapshot\n" + "data: " + json.dumps(current, ensure_ascii=False) + "\n\n"
                    row = telemetry.get(request_id) or initial_row
                    status = row.get("status")
                    if status in {"completed", "error", "cancelled", "stalled", "timeout"}:
                        # Broker completion does NOT imply async generated-file
                        # archive is ready. A verified 'processing' manifest
                        # keeps only this presentation SSE alive (max 3min),
                        # allowing same-revision ready/failed updates. A
                        # manifest query failure or non-completed terminal
                        # closes immediately, preserving previous behavior.
                        if not (status == "completed" and pending_archive_pollable
                                and tick < 720):
                            yield "event: native.end\ndata: {}\n\n"
                            return
                except ValueError:
                    return
                if tick % 40 == 0:
                    yield ": native keepalive\n\n"
                await asyncio.sleep(0.25)
        return StreamingResponse(changes(), media_type="text/event-stream", headers={
            "Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no",
            "X-Content-Type-Options": "nosniff",
        })

    @app.get("/api/admin/worker-tools/catalog", dependencies=[Depends(require_admin_key)])
    async def worker_probe_catalog() -> dict[str, Any]:
        return {"tools": worker_probes.catalog(), "schema_version": 1}

    @app.get("/api/admin/worker-tools/policies", dependencies=[Depends(require_admin_key)])
    async def worker_probe_policies(scope_id: str = "global") -> dict[str, Any]:
        try:
            policy = worker_probes.policy(scope_id)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        workers = [
            {"client_id": item.client_id,
             "worker_id": probe_worker_id(item.client_id),
             "name": item.name,
             "online": item.client_id in registry.online_client_ids(),
             "extension_version": (item.metadata or {}).get("extension_version")}
            for item in registry.clients.values()
        ]
        return {"policy": policy,
                "effective_policy": worker_probes.effective(scope_id[7:]) if scope_id.startswith("worker:") else None,
                "workers": workers}

    @app.put("/api/admin/worker-tools/policies/{scope_id}", dependencies=[Depends(require_admin_key)])
    async def worker_probe_update_policy(scope_id: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            revision = body.get("expected_revision")
            if type(revision) is not int:
                raise ValueError("expected_revision must be an integer")
            return await worker_probes.put_policy(scope_id, expected_revision=revision, tools=body.get("tools"))
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/api/admin/worker-tools/runs", dependencies=[Depends(require_admin_key)])
    async def worker_probe_runs(limit: int = 40) -> dict[str, Any]:
        return {"data": worker_probes.runs(limit)}

    @app.get("/api/admin/requests/{request_id}/probes", dependencies=[Depends(require_admin_key)])
    async def request_probe_events(request_id: str) -> dict[str, Any]:
        if not await asyncio.to_thread(telemetry.get_archived, request_id):
            raise HTTPException(status_code=404, detail="Unknown request")
        try:
            return {"summary": worker_probes.summary(request_id),
                    "events": worker_probes.events(request_id)}
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/api/admin/requests/{request_id}/native-content", dependencies=[Depends(require_admin_key)])
    async def admin_native_content_evidence(request_id: str) -> Response:
        # Privileged visual evidence for a specific request. The tree is already
        # schema-validated and bounded; never expose credential-bearing asset
        # URLs in an exported layout diagnostic.
        row = await asyncio.to_thread(telemetry.get_archived, request_id)
        if not row or not row.get("api_key_id"):
            raise HTTPException(status_code=404, detail="Unknown request")
        try:
            snapshot = native_content.get(request_id, str(row["api_key_id"]))
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        if snapshot is None:
            raise HTTPException(status_code=404, detail="No native layout evidence")
        archived = row.get("response_media") or []
        details = [
            {key: media[key] for key in ("id", "mime", "width", "height", "sha256") if key in media}
            for media in archived[:40] if isinstance(media, dict)
        ]
        # Transport ACK can prove a validated snapshot was persisted; it
        # cannot prove visual fidelity when Canvas/iframe was omitted. Expose
        # bounded request-only counts for the privileged preview.
        recorded = row.get("diagnostics") or {}
        if not isinstance(recorded, dict):
            recorded = {}
        # Private preview may inspect a proven stale revision, but its
        # finality must be visible, never silently claimed as 1:1.
        finality_row = native_terminal_view(row, broker.requests.get(request_id))
        finality = native_snapshot_finality(finality_row, snapshot)
        def gap_count(key: str) -> int:
            value = recorded.get(key, 0)
            return max(0, min(30000, value)) if type(value) is int else 0
        layout = native_layout_summary(snapshot, len(details))
        image_candidates = native_image_identity_candidates(snapshot, details)
        # Historical req_20a00da had one 12x12 decorative forensic IMG
        # but zero native IMG nodes: simple 1!=0 counts were a false alarm.
        # Only compare displayed >=40x40 images within a complete, trusted
        # request-owned private DOM capture. No raw DOM/user text is returned.
        forensic = native_dom_evidence.get(request_id, str(row["api_key_id"]))
        comparison = capture_comparison(
            forensic, layout, len(details), image_candidates,
        )
        return JSONResponse(
            {"request_id": request_id, "version": 1, "snapshot": snapshot,
             "layout_summary": layout,
             "media_metadata": details,
             "image_asset_candidates": image_candidates,
             "capture_comparison": comparison,
             "snapshot_finality": finality,
             "visual_gaps": {"unsupported_graphics": gap_count("native_graphics_unsupported"),
                             "canvas_omitted": gap_count("native_canvas_omitted"),
                             "svg_captured": gap_count("native_svg_charts_captured"),
                             "visual_completeness_verified": False}},
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )

    @app.get("/api/admin/requests/{request_id}/native-dom-evidence", dependencies=[Depends(require_admin_key)])
    async def admin_request_native_dom_evidence(request_id: str) -> Response:
        row=await asyncio.to_thread(telemetry.get_archived, request_id)
        if not row:
            raise HTTPException(status_code=404, detail="Unknown request")
        try:
            evidence=native_dom_evidence.get(request_id,str(row.get("api_key_id") or ""))
        except ValueError:
            raise HTTPException(status_code=422, detail="Invalid request ID") from None
        if evidence is None:
            raise HTTPException(status_code=404, detail="Native DOM evidence unavailable")
        return JSONResponse({"request_id":request_id,"native_dom_evidence":evidence},
                            headers={"Cache-Control":"private, no-store",
                                     "X-Content-Type-Options":"nosniff"})

    @app.get("/api/admin/requests/{request_id}/probes/download", dependencies=[Depends(require_admin_key)])
    async def request_probe_download(request_id: str) -> Response:
        row = await asyncio.to_thread(telemetry.get_archived, request_id)
        if not row:
            raise HTTPException(status_code=404, detail="Unknown request")
        try:
            archive = worker_probes.archive(
                request_id, row,
                native_snapshot=native_content.get(request_id, str(row.get("api_key_id") or "")),
                native_dom_evidence=native_dom_evidence.get(request_id, str(row.get("api_key_id") or "")),
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return Response(content=archive, media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="request-probes-{request_id}.zip"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        })

    @app.get("/")
    async def root() -> dict[str, str]:
        return {
            "name": "chat2api",
            "status": "ok",
            "docs": "/docs",
            "developers": "/developers",
            "admin": "/admin",
            "version": APP_VERSION,
        }

    @app.get("/healthz")
    async def health() -> dict[str, object]:
        return {
            "status": "ok",
            "online_extensions": len(registry.online_client_ids()),
            "version": APP_VERSION,
        }

    @app.get("/admin")
    async def admin():
        return admin_response("overview")

    @app.get("/developers")
    async def developers():
        return admin_response("docs")

    def managed_keys_with_stats() -> list[dict[str, Any]]:
        stats = telemetry.key_stats()
        rows: list[dict[str, Any]] = [
            {
                "key_id": "master",
                "name": "CHAT2API_API_KEY",
                "kind": "master",
                "managed": False,
                "prefix": "server .env",
                "enabled": True,
                "configured_enabled": True,
                "expired": False,
                "revoked_at": None,
                "created_at": None,
                "expires_at": None,
                "last_used_at": None,
                "secret_recoverable": False,
                "scopes": ["admin", "chat", "models", "files", "images"],
                **stats.get("master", {}),
            }
        ]
        for item in api_keys.list_public():
            rows.append({**item, "kind": "managed", "managed": True, **stats.get(item["key_id"], {})})
        return rows

    @app.get("/api/admin/overview", dependencies=[Depends(require_admin_key)])
    async def admin_overview(request: Request) -> dict[str, object]:
        # Dashboard navigation does not need private Worker metadata, detailed
        # request diagnostics, API-key statistics or test history. Keep the
        # unqualified public API response byte-compatible for existing clients.
        if request.query_params.get("view") == "dashboard":
            return {
                "version": APP_VERSION,
                "health": {"online_extensions": len(registry.online_client_ids())},
                "clients": [
                    {
                        **{key: row[key] for key in ("client_id", "name", "online", "busy", "version")},
                        "metadata": {"capabilities": row["metadata"].get("capabilities", [])},
                    }
                    for row in registry.summaries()
                ],
                "models": registry.model_catalog(online_only=True),
                "telemetry": telemetry.summary(),
                "recent_requests": [
                    {
                        **{key: row.get(key) for key in (
                            "recorded_at", "request_type", "status", "api_key_name", "requested_model",
                        )},
                        "timings": {
                            key: (row.get("timings") or {}).get(key) for key in ("first_token_ms", "total_ms")
                        },
                        "usage": {"total_tokens": (row.get("usage") or {}).get("total_tokens")},
                    }
                    for row in telemetry.recent(20)
                ],
            }
        return {
            "version": APP_VERSION,
            "health": {"online_extensions": len(registry.online_client_ids())},
            "clients": registry.summaries(),
            "models": registry.model_catalog(online_only=True),
            "api_keys": managed_keys_with_stats(),
            "telemetry": telemetry.summary(),
            "recent_requests": telemetry.recent(20),
            "recent_tests": test_runs.recent(10),
            "capabilities": {
                "text": True,
                "vision": True,
                "file_understanding": True,
                "image_generation": True,
                "voice_generation": False,
                "voice_conversation": False,
                "desktop_agent": False,
            },
        }

    @app.get("/api/admin/keys", dependencies=[Depends(require_admin_key)])
    async def admin_keys() -> dict[str, object]:
        return {"data": managed_keys_with_stats()}

    @app.post("/api/admin/keys", dependencies=[Depends(require_admin_key)])
    async def create_api_key(body: ApiKeyCreate) -> dict[str, object]:
        expires_at = None
        if body.expires_in_days:
            expires_at = (datetime.now(timezone.utc) + timedelta(days=body.expires_in_days)).isoformat()
        item, token = await api_keys.create(body.name, expires_at)
        if body.token_quota is not None:
            item = await api_keys.update(item["key_id"], token_quota=body.token_quota)
        return {"key": {**item, "kind": "managed", "managed": True}, "token": token}

    @app.get("/api/admin/keys/{key_id}/secret", dependencies=[Depends(require_admin_key)])
    async def reveal_api_key(key_id: str) -> dict[str, str]:
        if key_id == "master":
            raise HTTPException(status_code=400, detail="The master key is only available in the server .env")
        try:
            return {"key_id": key_id, "token": api_keys.reveal(key_id)}
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.patch("/api/admin/keys/{key_id}", dependencies=[Depends(require_admin_key)])
    async def update_api_key(key_id: str, body: ApiKeyUpdate) -> dict[str, object]:
        if key_id == "master":
            raise HTTPException(status_code=400, detail="The master key is managed through CHAT2API_API_KEY in .env")
        try:
            item = await api_keys.update(key_id, name=body.name, enabled=body.enabled,
                                         token_quota=body.token_quota if "token_quota" in body.model_fields_set else UNSET)
            return {"key": {**item, "kind": "managed", "managed": True}}
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.delete("/api/admin/keys/{key_id}", dependencies=[Depends(require_admin_key)])
    async def revoke_api_key(key_id: str) -> dict[str, object]:
        if key_id == "master":
            raise HTTPException(status_code=400, detail="The master key cannot be revoked from the web console")
        try:
            item = await api_keys.revoke(key_id)
            return {"key": {**item, "kind": "managed", "managed": True}}
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.get("/api/admin/requests", dependencies=[Depends(require_admin_key)])
    async def admin_requests(
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        archive_snapshot: str | None = Query(default=None, max_length=80),
        status_filter: str | None = Query(default=None, alias="status"),
        model: str | None = Query(default=None),
        key_id: str | None = Query(default=None),
        q: str | None = Query(default=None),
        source: str | None = Query(default=None, pattern="^(playground|external)$"),
        execution_mode: str | None = Query(default=None, pattern="^(mode1|mode2|unknown)$"),
        since: str | None = Query(default=None, max_length=64),
        current_version_only: bool = Query(default=False),
    ) -> dict[str, object]:
        try:
            cutoff = parse_request_since(since)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        active_commit = runtime_code_sha() if current_version_only else ""
        if current_version_only and not active_commit:
            raise HTTPException(
                status_code=409,
                detail="Current running Git commit is unverified; cannot filter by current code revision",
            )
        test_index = await asyncio.to_thread(request_test_index, test_runs,
            limit=test_runs.items.maxlen or 300, archived=True)
        test_ids = set(test_index)
        from .request_archive_index import ArchiveSnapshotExpired
        try:
            result = await asyncio.to_thread(telemetry.query,
                include_archived=True, archive_snapshot=archive_snapshot,
                limit=limit, offset=offset, status=status_filter, model=model,
                key_id=key_id, q=q, since=cutoff, source=source,
                execution_mode=execution_mode,
                playground_request_ids=test_ids,
                current_version_only=current_version_only,
                server_version=SERVER_RUNTIME_VERSION,
                server_commit=active_commit,
            )
        except ArchiveSnapshotExpired as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        # Enrich only the display copies. Do not rewrite persisted requests,
        # shorten real IDs on the server, or infer a scene from prompt text.
        rows = result.get("data") or []

        def available_actions(row: dict[str, Any]) -> list[str]:
            request_type = str(row.get("request_type") or row.get("type") or "").strip().lower()
            if request_type not in {"text", "responses", "multimodal", "responses-repair", "image_generation"}:
                return []
            request_id = str(row.get("request_id") or "")
            state = broker.requests.get(request_id)
            row_status = str(row.get("status") or "").strip().lower()
            terminal_statuses = {"completed", "error", "cancelled", "stalled", "timeout"}
            if state is None or row_status in terminal_statuses:
                return []
            terminal = state.terminal_event_type is not None or state.completed_mono is not None
            if terminal:
                return []
            if state.delivery_paused and row_status == "paused":
                return ["stop", "start"]
            if not state.delivery_paused and row_status == "running":
                return ["stop", "pause"]
            return []

        result["data"] = [
            {
                **row,
                **playground_link(test_index.get(str(row.get("request_id") or ""))),
                "available_actions": available_actions(row),
            }
            for row in rows
        ]
        return {**result, "summary": telemetry.summary(),
                "current_version_commit": active_commit if current_version_only else None,
                # Echo the *applied*, normalized UTC cutoff so the UI can
                # reject stale/unfiltered responses, not silently show old rows.
                "applied_filters": {
                    "since": cutoff.isoformat() if cutoff is not None else None,
                    "current_version_only": current_version_only,
                    "q": q, "status": status_filter, "model": model,
                    "source": source, "execution_mode": execution_mode,
                }}

    @app.post("/api/admin/requests/{request_id}/control", dependencies=[Depends(require_admin_key)])
    async def admin_request_control(request_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action") or "").strip().lower()
        if action not in {"stop", "pause", "start"}:
            raise HTTPException(status_code=422, detail="Unsupported request action")
        row = telemetry.get(request_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Request record not found")
        state = broker.requests.get(request_id)
        if state is None:
            raise HTTPException(status_code=409, detail="This request is no longer active and cannot be controlled")

        async with state.worker_event_lock:
            if broker.requests.get(request_id) is not state:
                raise HTTPException(status_code=409, detail="This request is no longer active and cannot be controlled")
            row = telemetry.get(request_id) or row
            request_type = str(row.get("request_type") or row.get("type") or "").strip().lower()
            if request_type not in {"text", "responses", "multimodal", "responses-repair", "image_generation"}:
                raise HTTPException(status_code=409, detail="This request type does not support administrator controls")
            image_request = request_type == "image_generation"
            cancel_type = "image.cancel" if image_request else "chat.cancel"
            terminal_cancel_type = "image.cancelled" if image_request else "chat.cancelled"
            row_status = str(row.get("status") or "").strip().lower()
            terminal_statuses = {"completed", "error", "cancelled", "stalled", "timeout"}
            terminal = (
                state.terminal_event_type is not None
                or state.completed_mono is not None
                or row_status in terminal_statuses
            )

            if action == "pause":
                if terminal or state.delivery_paused or row_status != "running":
                    raise HTTPException(status_code=409, detail="Only a running request can be paused")
                if not state.pause_delivery():
                    raise HTTPException(status_code=409, detail="Request is already terminal or paused")
                diagnostics = dict(row.get("diagnostics") or {})
                diagnostics.update({
                    "admin_paused": True,
                    "admin_paused_total_seconds": round(state.delivery_paused_total_seconds, 3),
                    "admin_control_action": "pause",
                })
                await telemetry.upsert({
                    "request_id": request_id, "status": "paused",
                    "diagnostics": diagnostics, "error": None,
                })
                return {
                    "success": True, "status": "paused",
                    "message": "请求输出已暂停；Worker 仍会继续生成并缓存事件",
                }

            if action == "start":
                if terminal or row_status != "paused" or not state.delivery_paused:
                    raise HTTPException(status_code=409, detail="Only a paused active request can be resumed")
                state.resume_delivery()
                latest = telemetry.get(request_id) or row
                diagnostics = dict(latest.get("diagnostics") or {})
                diagnostics.update({
                    "admin_paused": False,
                    "admin_paused_total_seconds": round(state.delivery_paused_total_seconds, 3),
                    "admin_control_action": "start",
                })
                saved = await telemetry.upsert({
                    "request_id": request_id, "status": "running",
                    "diagnostics": diagnostics, "error": None,
                })
                return {
                    "success": True, "status": saved.get("status") or "running",
                    "message": "请求输出已恢复，继续交付已缓存事件",
                }

            if terminal or row_status not in {"running", "paused"}:
                raise HTTPException(status_code=409, detail="Only an active request can be stopped")
            if state.delivery_paused:
                state.resume_delivery()
            worker_cancel_sent = False
            worker_cancel_error = ""
            try:
                await registry.send(state.client_id, {
                    "type": cancel_type, "request_id": request_id,
                })
                worker_cancel_sent = True
            except Exception as error:
                worker_cancel_error = type(error).__name__
                state.diagnostics["admin_stop_worker_cancel_error"] = worker_cancel_error

            state.diagnostics["admin_stopped"] = True
            accepted = await broker.publish(request_id, {
                "type": terminal_cancel_type,
                "request_id": request_id,
                "reason": "Stopped by administrator",
            })
            if not accepted and state.terminal_event_type != terminal_cancel_type:
                raise HTTPException(status_code=409, detail="Request became terminal before the stop action was accepted")
            latest = telemetry.get(request_id) or row
            diagnostics = dict(latest.get("diagnostics") or {})
            diagnostics.update({
                "admin_stopped": True,
                "admin_control_action": "stop",
                "admin_stop_worker_cancel_sent": worker_cancel_sent,
            })
            if worker_cancel_error:
                diagnostics["admin_stop_worker_cancel_error"] = worker_cancel_error
            await telemetry.upsert({
                "request_id": request_id, "status": "cancelled",
                "error": "Stopped by administrator", "diagnostics": diagnostics,
            })
            return {
                "success": True, "status": "cancelled",
                "message": "服务端请求已停止，Worker 取消指令已发送" if worker_cancel_sent else "服务端请求已停止，但 Worker 取消指令未确认",
            }

    @app.get("/api/admin/requests/{request_id}", dependencies=[Depends(require_admin_key)])
    async def admin_request_detail(request_id: str) -> dict[str, object]:
        row = await asyncio.to_thread(telemetry.get_archived, request_id)
        if not row:
            raise HTTPException(status_code=404, detail="Request record not found")
        # Terminal records snapshot file processing. A later admin view must
        # query the owner-token-bound status, not assume the old state is live.
        current = dict(row)
        from .telemetry import request_execution_mode_value
        current["execution_mode"] = request_execution_mode_value(current)
        files = row.get("response_generated_files")
        if isinstance(files, list):
            live = []
            for item in files[:10]:
                if not isinstance(item, dict):
                    continue
                updated = dict(item)
                url = str(updated.get("url") or "")
                matched = re.search(
                    r"/api/generated-files/pending/(pgen_[a-f0-9]{32})/([A-Za-z0-9_-]{16,150})$",
                    url,
                )
                if matched:
                    try:
                        actual = await asyncio.to_thread(
                            deferred_generated_files.status, matched.group(1), matched.group(2),
                        )
                        status = actual.get("status")
                        if status in {"ready", "processing", "failed"}:
                            updated["status"] = status
                    except (KeyError, ValueError, OSError, sqlite3.Error):
                        # DeferredGeneratedFiles.status() reads a shared SQLite
                        # manifest while archive workers may hold write locks.
                        # A busy/corrupt manifest is UNKNOWN, not a reason to
                        # return an unrelated HTTP 500 from request history,
                        # nor evidence to mark an unfinished file "ready".
                        updated["status"] = "unavailable"
                live.append(updated)
            current["response_generated_files"] = live
            current["response_generated_files_live_checked"] = True
        return current

    def active_playground_run_ids() -> set[str]:
        manager = getattr(app.state, "playground_run_manager", None)
        tasks = getattr(manager, "tasks", None)
        return set(tasks) if isinstance(tasks, dict) else set()

    @app.get("/api/admin/tests", dependencies=[Depends(require_admin_key)])
    async def admin_tests(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, object]:
        await reconcile_playground_runs(
            test_runs, telemetry, limit=min(200, limit),
            active_run_ids=active_playground_run_ids(),
        )
        return {"data": [present_playground_run(row) for row in test_runs.recent(limit)]}

    @app.get("/api/admin/tests/{run_id}", dependencies=[Depends(require_admin_key)])
    async def admin_test_detail(run_id: str) -> dict[str, object]:
        await reconcile_playground_runs(
            test_runs, telemetry, limit=200,
            active_run_ids=active_playground_run_ids(),
        )
        row = test_runs.get(run_id)
        if not row:
            raise HTTPException(status_code=404, detail="Test report not found")
        return present_playground_run(row)

    @app.get("/api/admin/playground/requests/{request_id}/outcome", dependencies=[Depends(require_admin_key)])
    async def admin_playground_request_outcome(
        request_id: str, full_text: bool = Query(default=False),
    ) -> dict[str, object]:
        row = telemetry.get(request_id)
        if not row:
            raise HTTPException(status_code=404, detail="Request record not found")
        return await compact_playground_outcome(
            row, telemetry, file_store, include_full_text=full_text,
        )

    @app.post("/api/admin/tests", dependencies=[Depends(require_admin_key)])
    async def save_test_report(body: TestRunCreate) -> dict[str, object]:
        row = await test_runs.upsert(body.model_dump())
        return {"report": row}

    @app.post("/api/extensions/register", response_model=ExtensionRegistrationResult)
    async def register_extension(body: ExtensionRegistration, x_pairing_code: str | None = Header(default=None)) -> ExtensionRegistrationResult:
        if not x_pairing_code or not secrets.compare_digest(x_pairing_code, config.pairing_code):
            raise HTTPException(status_code=401, detail="Invalid pairing code")
        client_id, token = await registry.register(body.name, body.browser_name, body.version, body.metadata)
        return ExtensionRegistrationResult(client_id=client_id, token=token)

    @app.get("/api/clients", response_model=list[ClientSummary], dependencies=[Depends(require_admin_key)])
    async def clients() -> list[dict[str, object]]:
        return registry.summaries()

    def standard_file_object(item) -> dict[str, object]:
        try:
            created_at = int(datetime.fromisoformat(str(item.created_at).replace("Z", "+00:00")).timestamp())
        except (TypeError, ValueError, OverflowError):
            created_at = int(time.time())
        return {
            "id": item.file_id,
            "object": "file",
            "bytes": int(item.size),
            "created_at": created_at,
            "filename": item.filename,
            "purpose": item.purpose,
            "status": "processed",
            "status_details": None,
            "mime_type": item.mime_type,
            "created_at_iso": item.created_at,
        }

    @app.post(
        "/v1/files",
        openapi_extra={"requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {"schema": {
                    "type": "object", "required": ["file", "purpose"],
                    "properties": {
                        "file": {"type": "string", "format": "binary"},
                        "purpose": {"type": "string", "enum": ["assistants", "vision", "user_data"]},
                    },
                }},
                "application/json": {"schema": {
                    "type": "object", "required": ["filename", "data_base64"],
                    "properties": {
                        "filename": {"type": "string"},
                        "data_base64": {"type": "string"},
                        "mime_type": {"type": "string"},
                        "purpose": {"type": "string"},
                    },
                }},
            },
        }},
    )
    async def upload_file(request: Request, principal: ApiPrincipal = Depends(require_api_key)) -> dict[str, object]:
        require_scope(principal, "files")
        content_type = str(request.headers.get("content-type") or "").lower()
        if content_type.startswith("multipart/form-data"):
            try:
                form = await request.form()
            except Exception as error:
                raise HTTPException(status_code=400, detail="Invalid multipart file upload") from error
            upload = form.get("file")
            if upload is None or not callable(getattr(upload, "read", None)):
                raise HTTPException(status_code=422, detail="Multipart upload requires a file field")
            purpose = str(form.get("purpose") or "").strip()
            if purpose not in {"assistants", "vision", "user_data"}:
                raise HTTPException(status_code=400, detail="Unsupported file purpose; use assistants, vision, or user_data")
            filename = str(getattr(upload, "filename", "") or "upload.bin")
            mime_type = str(getattr(upload, "content_type", "") or "application/octet-stream")
            try:
                payload = await upload.read(file_store.max_file_bytes + 1)
            finally:
                close = getattr(upload, "close", None)
                if callable(close):
                    await close()
            if not payload:
                raise HTTPException(status_code=400, detail="Uploaded file is empty")
            if len(payload) > file_store.max_file_bytes:
                raise HTTPException(status_code=413, detail="Uploaded file exceeds the configured size limit")
            try:
                body = FileUploadRequest(
                    filename=filename,
                    data_base64=base64.b64encode(payload).decode("ascii"),
                    mime_type=mime_type,
                    purpose=purpose,
                )
            except ValidationError as error:
                # Multipart form metadata must fail like any other /v1 input,
                # not bubble out as an unhandled Pydantic exception / HTTP 500.
                # Do not include arbitrary uploaded filenames in error text.
                raise HTTPException(status_code=422, detail="Invalid multipart file upload metadata") from error
            standard_response = True
        elif content_type.startswith("application/json"):
            try:
                body = FileUploadRequest.model_validate(await request.json())
            except (ValueError, TypeError, ValidationError) as error:
                raise HTTPException(status_code=422, detail="Invalid JSON file upload request") from error
            standard_response = False
        else:
            raise HTTPException(status_code=415, detail="Use multipart/form-data or the Chat2API JSON upload format")
        try:
            upload_source = (
                "web_chat"
                if str(request.headers.get("x-chat2api-source") or "").strip().lower() == "web-chat"
                else "api"
            )
            item = await file_store.create(
                filename=body.filename,
                data_base64=body.data_base64,
                mime_type=body.mime_type,
                owner_key_id=principal.key_id,
                purpose=body.purpose,
                source=upload_source,
            )
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        return standard_file_object(item) if standard_response else item.public()

    @app.get("/v1/files/{file_id}")
    async def file_metadata(file_id: str, principal: ApiPrincipal = Depends(require_api_key)) -> dict[str, object]:
        require_scope(principal, "files")
        item = file_store.get(file_id)
        if not item:
            raise HTTPException(status_code=404, detail="Unknown file_id")
        if principal.kind != "master" and item.owner_key_id != principal.key_id:
            raise HTTPException(status_code=403, detail="File belongs to another API key")
        return standard_file_object(item)

    @app.get(
        "/v1/files/{file_id}/content",
        responses={200: {"content": {"application/octet-stream": {}}}},
    )
    async def file_content(file_id: str, principal: ApiPrincipal = Depends(require_api_key)) -> Response:
        require_scope(principal, "files")
        item = file_store.get(file_id)
        if not item:
            raise HTTPException(status_code=404, detail="Unknown file_id")
        if principal.kind != "master" and item.owner_key_id != principal.key_id:
            raise HTTPException(status_code=403, detail="File belongs to another API key")
        try:
            _, payload = await asyncio.to_thread(file_store.read, file_id)
        except FileNotFoundError as error:
            raise HTTPException(status_code=410, detail="Stored file content is missing") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Unknown file_id") from error
        ascii_filename = re.sub(r"[^A-Za-z0-9._-]", "_", item.filename).strip("._") or "download"
        encoded_filename = quote(item.filename, safe="")
        return Response(payload, media_type="application/octet-stream", headers={
            "Content-Disposition": f"attachment; filename=\"{ascii_filename}\"; filename*=UTF-8''{encoded_filename}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        })

    @app.delete("/v1/files/{file_id}")
    async def delete_file(file_id: str, principal: ApiPrincipal = Depends(require_api_key)) -> dict[str, object]:
        require_scope(principal, "files")
        conversations = getattr(app.state, "web_chat_conversations", None)
        with file_store.lock:
            if conversations is not None:
                with conversations.file_deletion_guard(file_id) as can_delete:
                    if not can_delete:
                        raise HTTPException(
                            status_code=409,
                            detail="File is referenced by a saved Web Chat conversation; delete or update that conversation first",
                        )
                    try:
                        await file_store.delete(file_id, None if principal.kind == "master" else principal.key_id)
                    except KeyError as error:
                        raise HTTPException(status_code=404, detail=str(error)) from error
                    except PermissionError as error:
                        raise HTTPException(status_code=403, detail=str(error)) from error
            else:
                try:
                    await file_store.delete(file_id, None if principal.kind == "master" else principal.key_id)
                except KeyError as error:
                    raise HTTPException(status_code=404, detail=str(error)) from error
                except PermissionError as error:
                    raise HTTPException(status_code=403, detail=str(error)) from error
        return {"id": file_id, "object": "file", "deleted": True}

    @app.get("/api/extensions/files/{file_id}")
    async def extension_file(
        file_id: str, request_id: str = Query(..., min_length=6, max_length=120),
        client_id: str = Query(...), token: str = Query(...),
    ) -> Response:
        if not await registry.authenticate(client_id, token):
            raise HTTPException(status_code=401, detail="Invalid extension token")
        row = telemetry.get(request_id)
        item = file_store.get(file_id)
        active = getattr(broker, "requests", {}).get(request_id)
        allowed_ids = row.get("input_file_ids") if isinstance(row, dict) else None
        dispatch_socket = getattr(active, "dispatch_socket", None)
        sockets = getattr(registry, "sockets", None)
        current_socket = sockets.get(client_id) if isinstance(sockets, dict) else None
        if (
            not isinstance(row, dict)
            or active is None
            or dispatch_socket is None
            or current_socket is not dispatch_socket
            or str(getattr(active, "client_id", "") or "") != client_id
            or getattr(active, "terminal_event_type", None) is not None
            or getattr(active, "completed_mono", None) is not None
            or str(row.get("status") or "") != "running"
            or str(row.get("client_id") or "") != client_id
            or not item
            or (
                str(row.get("api_key_id") or "") != "master"
                and str(row.get("api_key_id") or "") != str(item.owner_key_id or "")
            )
            or not isinstance(allowed_ids, list)
            or file_id not in {str(value) for value in allowed_ids}
        ):
            raise HTTPException(status_code=404, detail="Unknown attachment")
        try:
            item, payload = file_store.read(file_id)
        except FileIntegrityError as error:
            raise HTTPException(status_code=503, detail="Stored file content failed integrity verification") from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except FileNotFoundError as error:
            raise HTTPException(status_code=410, detail=str(error)) from error
        except OSError as error:
            raise HTTPException(status_code=503, detail="Stored file content is temporarily unavailable") from error
        return Response(
            payload,
            media_type=item.mime_type,
            headers={
                "Content-Disposition": f'attachment; filename="{item.filename.replace(chr(34), "")}"',
                "X-Chat2API-Filename": item.filename,
                "Cache-Control": "no-store",
            },
        )

    @app.get("/v1/models")
    async def models(principal: ApiPrincipal = Depends(require_api_key)) -> dict[str, object]:
        require_scope(principal, "models")
        return {"object": "list", "data": registry.model_catalog(online_only=True)}

    def resolve_client_now(requested: str | None, *, avoid_busy: bool = False) -> str:
        try:
            if avoid_busy and not requested:
                try:
                    ready = [
                        client_id for client_id in registry.online_client_ids()
                        if registry.chatgpt_routing_ready(client_id)
                    ]
                    remaining = getattr(registry, "rate_limit_remaining_seconds", None)
                    eligible = []
                    for client_id in ready:
                        try:
                            cooling = max(0.0, float(remaining(client_id))) if callable(remaining) else 0.0
                        except Exception as rate_limit_error:
                            raise ConnectionError("Worker rate-limit state is unavailable") from rate_limit_error
                        if cooling <= 0:
                            eligible.append(client_id)
                    busy = set(getattr(broker, "client_requests", {}).keys())
                    busy.update(getattr(registry, "busy_clients", set()) or set())
                    available = [client_id for client_id in eligible if client_id not in busy]
                    if available:
                        # Web Chat has no sticky Worker route. Prefer any ready
                        # Worker whose Broker lease is free before attempting admission.
                        return secrets.choice(available)
                    if eligible:
                        # Busy is not offline: the canonical Broker scheduler owns
                        # FIFO admission and will wait for the selected Worker's
                        # request slot. Rejecting here bypassed that queue and made
                        # Web Chat report "no available Worker" while every Worker
                        # was healthy but serving another request.
                        return secrets.choice(eligible)
                except ConnectionError:
                    raise
                except Exception as availability_error:
                    raise ConnectionError("Worker availability could not be determined") from availability_error
                # Preserve the Registry's precise offline/readiness/rate-limit
                # reason without resurrecting a stale API-key Worker affinity.
                routing_context = registry.routing_key_context
                token = routing_context.set(None)
                try:
                    return registry.resolve_client(None)
                finally:
                    routing_context.reset(token)
            return registry.resolve_client(requested)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except LookupError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ConnectionError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    async def resolve_client_with_reconnect_grace(
        requested: str | None, *, allow_reconnect_grace: bool = True,
        avoid_busy: bool = False,
    ) -> str:
        # Only automatic text dispatch gets a short retry when all eligible
        # Workers are temporarily reconnecting. Web Chat must stay responsive:
        # it returns an Assistant fallback immediately when the pool is empty.
        deadline = time.monotonic() + (8.0 if allow_reconnect_grace else 0.0)
        while True:
            try:
                return resolve_client_now(requested, avoid_busy=avoid_busy)
            except HTTPException as exc:
                reason = str(exc.detail or "")
                error_code = exc.detail.get("code") if isinstance(exc.detail, dict) else None
                temporary = (
                    exc.status_code == 503 and not requested
                    and (
                        error_code == "worker_free_default_evidence_pending"
                        or "No Chrome extension is online" in reason
                        or "No ChatGPT-ready Chrome extension" in reason
                        or "No compatible Chrome extension is available" in reason
                    )
                )
                if not temporary or time.monotonic() >= deadline:
                    raise
                await asyncio.sleep(0.5)

    def completion_id() -> str:
        return "chatcmpl-" + uuid.uuid4().hex

    def accepted_request_id(supplied: str | None, prefix: str) -> str:
        value = str(supplied or "").strip()
        if not value:
            return prefix + uuid.uuid4().hex
        if not re.fullmatch(re.escape(prefix) + r"[A-Za-z0-9_-]{8,120}", value):
            raise HTTPException(status_code=400, detail=f"Invalid {prefix} request ID")
        if value in broker.requests or telemetry.get(value):
            raise HTTPException(status_code=409, detail=f"Duplicate request_id: {value}")
        return value

    def standard_usage(prompt: str, completion: str) -> tuple[dict[str, int], dict[str, object]]:
        usage = usage_for(prompt, completion)
        return (
            {"prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens, "total_tokens": usage.total_tokens},
            {"estimated": usage.estimated, "estimator": usage.estimator},
        )

    def attachment_specs(
        file_ids: list[str], principal: ApiPrincipal, *, request_id: str | None = None,
    ) -> list[dict[str, object]]:
        rows = canonical_attachment_specs(file_store, file_ids, principal)
        if not request_id:
            return rows
        # The worker download grant is bound to the exact request, API-key owner
        # and assigned Worker. It is not a reusable file-id capability.
        return [{**row, "request_id": request_id} for row in rows]

    async def inline_image_files(body: ChatCompletionRequest, principal: ApiPrincipal) -> list[str]:
        # Apply one request-wide attachment budget across existing image IDs,
        # document IDs and inline data URLs before allocating any new objects.
        existing_file_ids = body.all_file_ids()
        inline_data_count = sum(
            1
            for message in body.messages
            if isinstance(message.content, list)
            for part in message.content
            if isinstance(part, dict) and part.get("type") in {"image_url", "input_image"}
            for raw_image_value in [part.get("image_url")]
            for image_value in [raw_image_value.get("url") if isinstance(raw_image_value, dict) else raw_image_value]
            if isinstance(image_value, str) and image_value.startswith("data:")
        )
        if len(existing_file_ids) + inline_data_count > 4:
            raise HTTPException(status_code=400, detail="At most four image/file inputs are supported per request")
        existing_specs = attachment_specs(existing_file_ids, principal) if existing_file_ids else []
        total_bytes = sum(int(item.get("size") or 0) for item in existing_specs)
        if total_bytes > 20 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="Combined image/file inputs may not exceed 20 MiB")
        seen_file_ids = set(existing_file_ids)
        result: list[str] = []
        sequence = 0
        for message in body.messages:
            if not isinstance(message.content, list):
                continue
            for part in message.content:
                if not isinstance(part, dict) or part.get("type") not in {"image_url", "input_image"}:
                    continue
                value = part.get("image_url")
                if isinstance(value, dict):
                    value = value.get("url")
                if not isinstance(value, str) or not value:
                    continue
                if value.startswith("file_"):
                    try:
                        validate_image_file(file_store, value, principal)
                    except ValueError as error:
                        raise HTTPException(status_code=400, detail=str(error)) from error
                    result.append(value)
                    continue
                if not value.startswith("data:"):
                    raise HTTPException(
                        status_code=400,
                        detail="Remote image URLs are not fetched for security. Use a base64 data URL or upload via POST /v1/files.",
                    )
                if len(seen_file_ids) >= 4:
                    raise HTTPException(status_code=400, detail="At most four image/file inputs are supported per request")
                sequence += 1
                try:
                    image_bytes, image_mime = file_store._decode(value, None)
                    verify_raster_image(image_bytes, image_mime)
                    if len(image_bytes) > 10 * 1024 * 1024:
                        raise ValueError("input_image exceeds the 10 MiB per-image limit")
                    if total_bytes + len(image_bytes) > 20 * 1024 * 1024:
                        raise ValueError("Combined image/file inputs may not exceed 20 MiB")
                    item = await file_store.create(
                        filename=f"inline-image-{sequence}.{image_mime.split('/', 1)[-1]}",
                        data_base64=base64.b64encode(image_bytes).decode("ascii"),
                        mime_type=image_mime,
                        owner_key_id=principal.key_id,
                        purpose="vision",
                    )
                except ValueError as error:
                    raise HTTPException(status_code=400, detail=str(error)) from error
                result.append(item.file_id)
                seen_file_ids.add(item.file_id)
                total_bytes += len(image_bytes)
        return result

    def chat2api_meta(state: RequestState, token_meta: dict[str, object], principal: ApiPrincipal) -> dict[str, object]:
        return {
            "client_id": state.client_id,
            "request_id": state.request_id,
            "api_key": {"key_id": principal.key_id, "name": principal.name, "kind": principal.kind},
            "diagnostics": dict(state.diagnostics),
            "timings": state.timings(),
            "token_usage": token_meta,
        }

    async def archive_verified_terminal(state: RequestState, text: str, key_id: str,
                                       request_id: str, base_url: str):
        # The Worker/Broker alone decides completion. Post-terminal media
        # writes must also have one owner: if SSE/HTTP disconnects during a
        # to_thread archive, the thread keeps running. Detached finalization
        # therefore REUSES exactly the same shielded archive task; otherwise
        # it can write each media asset twice for a single Worker terminal.
        async def run_verified_archive():
            # Cancelling asyncio.to_thread() does not cancel its worker thread.
            # Signal that thread to stop *future* writes and compensate any
            # in-flight image writes at the next safe checkpoint.
            stop = ArchiveWriteStop()
            state.diagnostics["server_finalization_stage"] = "archive-started"
            state.diagnostics["server_finalization_started_at"] = time.time()
            await telemetry.upsert({
                "request_id": request_id,
                "diagnostics": dict(state.diagnostics),
            })
            try:
                result = await asyncio.wait_for(
                    asyncio.to_thread(
                        archive_final_markdown, text, key_id, request_id, base_url, stop
                    ),
                    timeout=180.0,
                )
            except asyncio.TimeoutError as error:
                stop.stop()
                state.diagnostics["server_finalization_cooperative_stop_signaled"] = True
                state.diagnostics["server_finalization_stage"] = "archive-timeout"
                state.diagnostics["server_finalization_elapsed_ms"] = round(
                    (time.time() - state.diagnostics["server_finalization_started_at"]) * 1000
                )
                raise ValueError("Post-terminal media archival exceeded 180 seconds") from error
            except asyncio.CancelledError:
                # Server shutdown / archive-task cancellation is distinct
                # from an HTTP disconnect, which archive_once already shields.
                stop.stop()
                state.diagnostics["server_finalization_cooperative_stop_signaled"] = True
                raise
            except Exception:
                state.diagnostics["server_finalization_stage"] = "archive-error"
                raise
            state.diagnostics["server_finalization_stage"] = "archive-finished"
            state.diagnostics["server_finalization_elapsed_ms"] = round(
                (time.time() - state.diagnostics["server_finalization_started_at"]) * 1000
            )
            return result

        return await archive_once(
            state, request_id=request_id, owner=key_id, final_text=text,
            base_url=base_url, run=run_verified_archive,
        )

    async def record_request(
        state: RequestState,
        requested_model: str,
        prompt: str,
        status_value: str,
        principal: ApiPrincipal,
        *,
        stream: bool,
        prompt_mode: str,
        response_id: str,
        final_text: str = "",
        delivery_text: str | None = None,
        error: str | None = None,
        request_type: str = "text",
        attachments_count: int = 0,
        media_items: list[dict[str, object]] | None = None,
        file_items: list[dict[str, object]] | None = None,
        usage_override: dict[str, object] | None = None,
        prompt_chars_override: int | None = None,
        timings_override: dict[str, object] | None = None,
        verify_replayed_usage_settlement: bool = False,
    ) -> tuple[dict[str, int], dict[str, object]]:
        if usage_override is None:
            usage, token_meta = standard_usage(prompt, final_text)
        else:
            counts: dict[str, int] = {}
            for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = usage_override.get(field)
                if type(value) is not int or value < 0:
                    raise ValueError("Recovered usage contains an invalid token count")
                counts[field] = value
            if counts["total_tokens"] != counts["prompt_tokens"] + counts["completion_tokens"]:
                raise ValueError("Recovered usage token totals do not reconcile")
            usage = counts
            token_meta = {"estimated": bool(usage_override.get("estimated", True))}
            estimator = str(usage_override.get("estimator") or "").strip()[:80]
            if estimator:
                token_meta["estimator"] = estimator
        prompt_chars = len(prompt)
        if prompt_chars_override is not None:
            if type(prompt_chars_override) is not int or prompt_chars_override < 0:
                raise ValueError("Recovered prompt character count is invalid")
            prompt_chars = prompt_chars_override
        timings = dict(timings_override) if isinstance(timings_override, dict) else state.timings()
        state.diagnostics["server_finalization_stage"] = "request-row-finalized"
        # Diagnostics only: bounded structural evidence for A/B/C/D visual
        # comparisons. Do not export DOM HTML, CSS text, URLs or image bytes.
        native = native_content.get(state.request_id, principal.key_id)
        # The old request ZIP reported 960 private DOM nodes / 4 archived
        # images yet *no* native layout summary. Preserve that distinction:
        # a complete independent DOM probe does not imply a published
        # native-rich snapshot, let alone verified raster identity.
        state.diagnostics["native_snapshot_state"] = (
            "published" if native else "missing"
        )
        # Published/persisted can describe an old incremental revision:
        # 3a882b retained revision 12 (333 nodes) although the final capture
        # failed max-children. Do not report that as complete final content.
        state.diagnostics["native_snapshot_terminal_complete"] = bool(
            native
            and state.diagnostics.get("native_snapshot_persisted") is True
            and state.diagnostics.get("native_final_capture_committed") is True
            and state.diagnostics.get("native_chunk_complete") is True
            and not state.diagnostics.get("native_capture_failure")
            and native.get("revision") == state.diagnostics.get("native_capture_revision")
        )
        state.diagnostics["native_chunk_assembly"] = native_chunks.progress(
            state.request_id, principal.key_id
        )
        if native:
            items = [item for item in (media_items or [])[:40]
                     if isinstance(item, dict)]
            summary = native_layout_summary(native, len(items))
            identity = native_image_identity_candidates(native, items)
            # Non-authoritative, size-qualified comparison of independent DOM
            # observation against actual native payload. A later forensic
            # report can still be inspected via the live admin endpoint.
            state.diagnostics["native_capture_comparison"] = capture_comparison(
                native_dom_evidence.get(state.request_id, principal.key_id),
                summary, len(items), identity,
            )
            state.diagnostics["native_layout_summary"] = summary
            state.diagnostics["native_image_identity_status"] = identity["status"]
            state.diagnostics["native_identity_matched_count"] = (
                len(identity.get("indices") or [])
                if identity.get("status") == "verified-sha256"
                else sum(i is not None for i in identity.get("indices") or ())
                    if identity.get("status") == "verified-sha256-partial"
                else 0
            )
            state.diagnostics["native_identity_archived_count"] = len(items)
            state.diagnostics["native_identity_dom_image_count"] = summary["images"]
        is_web_chat_fallback = bool(
            state.mode1_web_chat and state.diagnostics.get("web_chat_fallback_v1") is True
        )
        delivery_journal_ready = False
        if state.mode1_web_chat and state.mode1_owner_key_id:
            try:
                if status_value == "completed":
                    journal_text = final_text if delivery_text is None else delivery_text
                    delivery = await event_journal.append_delivery(
                        state.request_id, state.mode1_owner_key_id, journal_text,
                    )
                    state.delivery_event_ids = [
                        int(value) for value in delivery.get("chunk_event_ids", [])
                    ]
                    delivery_snapshot = await event_journal.snapshot(
                        state.request_id, state.mode1_owner_key_id,
                    )
                    delivery_journal_ready = bool(
                        delivery_snapshot.get("delivered_text") == journal_text
                        and delivery_snapshot.get("delivered_text_truncated") is not True
                        and delivery_snapshot.get("terminal_status") in {"", "completed"}
                    )
                    if not delivery_journal_ready:
                        raise RuntimeError("Durable Web Chat delivery does not match the final projection")
            except Exception as journal_error:
                state.diagnostics["web_chat_event_journal_error"] = type(journal_error).__name__
                logger.exception(
                    "Mode 1 event journal finalization failed request_id=%s",
                    state.request_id,
                )
        # Preserve an authenticated, durable Mode 1 prefix only as provisional
        # evidence. Neither the fallback nor this checkpoint is a final answer.
        failed_partial_checkpoint: dict[str, object] = {}
        if (status_value in {"error", "cancelled", "stalled", "timeout"}
                and state.mode1_web_chat and state.mode1_owner_key_id == principal.key_id):
            try:
                previous = telemetry.get(state.request_id) or {}
                if previous.get("api_key_id") == principal.key_id:
                    snapshot = await event_journal.snapshot(state.request_id, principal.key_id)
                    partial = _restart_provisional_prefix(previous, snapshot)
                    if partial:
                        safe_partial = history_safe_response_text(partial)
                        failed_partial_checkpoint = {
                            "response_text_provisional": safe_partial,
                            "response_text_provisional_chars": len(safe_partial),
                            "response_text_provisional_unverified": True,
                        }
            except Exception as journal_error:
                state.diagnostics["web_chat_failed_partial_checkpoint_error"] = type(journal_error).__name__
                logger.exception("Mode 1 failed partial checkpoint unavailable request_id=%s", state.request_id)
        await telemetry.upsert(
            {
                "request_id": state.request_id,
                "response_id": response_id,
                "client_id": state.client_id,
                "api_key_id": principal.key_id,
                "shared_api_key_id": principal.auth_key_id or None,
                "web_chat_mode": bool(state.mode1_web_chat or principal.kind == "web_chat"),
                "api_key_name": principal.name,
                "auth_kind": principal.kind,
                "requested_model": requested_model,
                "request_type": request_type,
                "attachments_count": attachments_count,
                "stream": stream,
                "prompt_mode": prompt_mode,
                "prompt_chars": prompt_chars,
                "completion_chars": len(final_text),
                "response_media": media_items or [],
                "response_media_count": len(media_items or []),
                "response_generated_files": file_items or [],
                # A system fallback is a transport notice, not a model answer.
                # Keep it separately recoverable without promoting it into the
                # canonical model response field used by completed-answer APIs.
                **({
                    "response_text": "",
                    "response_text_available": False,
                    "web_chat_fallback_text": history_safe_response_text(final_text),
                    "web_chat_fallback_available": True,
                } if is_web_chat_fallback else {}),
                # Persist only the final post-archive owned-media URL, never the
                # browser's several-megabyte raw Base64 transport payload.
                **({"response_text": history_safe_response_text(final_text),
                    "response_text_available": bool(final_text)}
                   if (final_text or status_value == "completed") and not is_web_chat_fallback else {}),
                **({"response_text_provisional": ""} if status_value == "completed"
                   else failed_partial_checkpoint),
                "status": status_value,
                "probe_summary": worker_probes.summary(state.request_id),
                "probe_capture_status": worker_probes.summary(state.request_id)["capture_status"],
                "usage": {**usage, **token_meta},
                "timings": timings,
                "diagnostics": dict(state.diagnostics),
                "error": error,
            }
        )
        if verify_replayed_usage_settlement:
            completed_row = telemetry.get(state.request_id) or {}
            if not await ensure_replayed_usage_settlement(completed_row):
                raise RuntimeError("Recovered API-key usage settlement was not durably verified")
        # The terminal cursor is appended only after the authoritative
        # telemetry terminal has been written and replay usage has been verified.
        # A crash between the two leaves
        # replayable content but cannot falsely turn a running row into success.
        if state.mode1_web_chat and state.mode1_owner_key_id:
            try:
                if status_value == "completed":
                    journal_text = final_text if delivery_text is None else delivery_text
                    terminal_id = None
                    if delivery_journal_ready:
                        terminal_id = await event_journal.append_delivery_terminal(
                            state.request_id, state.mode1_owner_key_id, len(journal_text),
                        )
                        if not terminal_id:
                            terminal_snapshot = await event_journal.snapshot(
                                state.request_id, state.mode1_owner_key_id,
                            )
                            if (
                                terminal_snapshot.get("terminal_status") == "completed"
                                and terminal_snapshot.get("delivered_text") == journal_text
                                and terminal_snapshot.get("delivered_text_truncated") is not True
                            ):
                                terminal_id = int(terminal_snapshot.get("last_event_id") or 0)
                elif status_value in {"error", "cancelled", "stalled", "timeout"}:
                    terminal_id = await event_journal.append_terminal(
                        state.request_id, state.mode1_owner_key_id,
                        status_value, error or "",
                    )
                else:
                    terminal_id = None
                state.delivery_terminal_event_id = int(terminal_id or 0)
                state.last_event_id = max(state.last_event_id, state.delivery_terminal_event_id)
            except Exception as journal_error:
                state.diagnostics["web_chat_event_journal_error"] = type(journal_error).__name__
                logger.exception(
                    "Mode 1 event journal terminal marker failed request_id=%s",
                    state.request_id,
                )
        # A manual Playground run is created before the API dispatch. If its
        # browser disappeared (real req_b734ffd3 stalled after 915s), the
        # browser cannot call the terminal-only chat-records endpoint and
        # the Test History incorrectly remains "running" until a separate
        # admin Tests GET. Project the *persisted* Broker terminal onto the
        # matching existing test record now; no second request terminal.
        try:
            await reconcile_playground_request_terminal(
                test_runs, telemetry, state.request_id,
                active_run_ids=active_playground_run_ids(),
            )
        except Exception:
            logger.exception(
                "Cannot reconcile Playground terminal request_id=%s",
                state.request_id,
            )
        # The Broker has now persisted its authoritative terminal; completed
        # chunks were already archived and all other partial staging bytes
        # are no longer eligible to be attached to a future request.
        await asyncio.to_thread(generated_staging.drop_request, state.request_id)
        return usage, token_meta

    async def ensure_replayed_delivery_terminal(
        request_id: str, owner: str, final_text: str,
    ) -> bool:
        """Repair the durable SSE delivery cursor after telemetry already finalized."""
        snapshot = await event_journal.snapshot(request_id, owner)
        terminal_status = str(snapshot.get("terminal_status") or "")
        delivered = snapshot.get("delivered_text")
        if not isinstance(delivered, str):
            return False
        if terminal_status:
            return bool(
                terminal_status == "completed"
                and snapshot.get("delivered_text_truncated") is not True
                and delivered == final_text
            )
        # append_delivery atomically compares the durable prefix and appends
        # only the missing suffix. It is safe to retry after any process crash.
        await event_journal.append_delivery(request_id, owner, final_text)
        verified_delivery = await event_journal.snapshot(request_id, owner)
        if (
            verified_delivery.get("delivered_text") != final_text
            or verified_delivery.get("delivered_text_truncated") is True
        ):
            return False
        await event_journal.append_delivery_terminal(
            request_id, owner, len(final_text),
        )
        verified = await event_journal.snapshot(request_id, owner)
        return bool(
            verified.get("terminal_status") == "completed"
            and verified.get("delivered_text") == final_text
            and verified.get("delivered_text_truncated") is not True
        )

    async def ensure_replayed_usage_settlement(record: dict[str, Any]) -> bool:
        """Retry and prove idempotent usage settlement before ACKing a replay."""
        if (
            not isinstance(record, dict)
            or record.get("status") != "completed"
            or record.get("web_chat_mode") is not True
        ):
            return False
        request_id = str(record.get("request_id") or "")
        key_id = str(record.get("api_key_id") or "")
        usage = record.get("usage") if isinstance(record.get("usage"), dict) else {}
        counts: dict[str, int] = {}
        for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = usage.get(field)
            if type(value) is not int or value < 0:
                return False
            counts[field] = value
        if counts["total_tokens"] <= 0 or counts["total_tokens"] != (
            counts["prompt_tokens"] + counts["completion_tokens"]
        ):
            return False
        if not request_id or not key_id or key_id == "master":
            return False
        api_key = getattr(api_keys, "keys", {}).get(key_id)
        shared_key_id = str(record.get("shared_api_key_id") or "")
        # New session-backed Web Chat requests must retain the shared service
        # key identity all the way through terminal replay. Only pre-migration
        # Web Chat rows (auth_kind=managed) may use the legacy owner-key ledger.
        if str(record.get("auth_kind") or "") == "web_chat" and not shared_key_id:
            return False
        accounting = getattr(telemetry, "usage_accounting", None)
        if api_key is None or not callable(accounting):
            return False
        # Telemetry is written before its accounting callback. If the callback
        # was interrupted, a duplicate Worker replay must retry that same
        # idempotent request_id charge rather than ACKing a merely completed row.
        await accounting(record)
        # Legacy Web Chat requests used the account-owned API key directly.
        # New Web Chat requests carry shared_api_key_id and charge only that
        # server-managed key. Keep the old path recoverable after an upgrade.
        if not shared_key_id:
            ledger = getattr(api_key, "charged_requests", None)
            if not isinstance(ledger, dict):
                ledger = getattr(api_keys, "charged_requests", None)
            charged = ledger.get(request_id, 0) if isinstance(ledger, dict) else 0
            if type(charged) is not int or charged < counts["total_tokens"]:
                return False
        if shared_key_id:
            shared_key = getattr(api_keys, "keys", {}).get(shared_key_id)
            shared_ledger = getattr(shared_key, "charged_requests", None) if shared_key else None
            if not isinstance(shared_ledger, dict):
                return False
            shared_charged = shared_ledger.get(request_id, 0)
            if type(shared_charged) is not int or shared_charged < counts["total_tokens"]:
                return False

        if getattr(app.state, "quota_reservation_runtime_enabled", False):
            quota_store = getattr(app.state, "quota_reservations", None)
            reservation = quota_store.get(request_id) if quota_store is not None else None
            if reservation:
                if str(reservation.get("key_id") or "") != key_id:
                    return False
                reservation_state = str(reservation.get("state") or "")
                if reservation_state in {"reserved", "committing", "released"}:
                    return False
                if (
                    reservation_state == "settled"
                    and int(reservation.get("actual_tokens") or 0) < counts["total_tokens"]
                ):
                    return False

        # Wallet billing is a second durable ledger, separate from API-key
        # token usage. A telemetry write can succeed while record_charge fails;
        # on the duplicate Worker replay, retry that exact owner's wallet hold
        # before acknowledging completion. Never infer or backfill a charge
        # when no admission-time wallet reservation exists.
        accounts = getattr(app.state, "user_accounts", None)
        billing = getattr(app.state, "user_billing", None)
        owner_for_key = getattr(accounts, "owner_for_key", None)
        if billing is not None and callable(owner_for_key):
            wallet_owner = owner_for_key(key_id)
            if wallet_owner:
                reservation_reader = getattr(billing, "reservation_for_request", None)
                charge_reader = getattr(billing, "charge_for_request", None)
                if not callable(reservation_reader) or not callable(charge_reader):
                    return False
                wallet_reservation = reservation_reader(request_id)
                if wallet_reservation:
                    if str(wallet_reservation.get("user_id") or "") != wallet_owner:
                        return False
                    wallet_state = str(wallet_reservation.get("state") or "")
                    if wallet_state == "reserved":
                        reconcile_wallet = getattr(app.state, "wallet_charge_reconciler", None)
                        if not callable(reconcile_wallet):
                            return False
                        await asyncio.to_thread(reconcile_wallet, wallet_owner)
                        wallet_reservation = reservation_reader(request_id)
                        wallet_state = str((wallet_reservation or {}).get("state") or "")
                    if wallet_state == "settled":
                        wallet_charge = charge_reader(request_id)
                        if (
                            not isinstance(wallet_charge, dict)
                            or str(wallet_charge.get("user_id") or "") != wallet_owner
                            or wallet_charge.get("debited") is not True
                        ):
                            return False
                    elif wallet_state == "released":
                        # These are the only legitimate no-charge admission
                        # markers. A positive hold released before a completed
                        # response is a conflicting terminal and must not ACK.
                        if (
                            type(wallet_reservation.get("reserved_cny_cents")) is not int
                            or wallet_reservation.get("reserved_cny_cents") != 0
                            or wallet_reservation.get("release_reason") not in {
                                "billing_disabled_at_admission", "zero_price_at_admission",
                            }
                        ):
                            return False
                    else:
                        return False
                else:
                    existing_charge = charge_reader(request_id)
                    if existing_charge and str(existing_charge.get("user_id") or "") != wallet_owner:
                        return False

        # A failed first finalization may have retained a provisional copy after
        # the completed row was committed. Clear it only after ledger proof.
        await telemetry.upsert({
            "request_id": request_id,
            "response_text_provisional": "",
        })
        confirmed = telemetry.get(request_id) or {}
        return bool(
            confirmed.get("status") == "completed"
            and confirmed.get("response_text_available") is True
            and confirmed.get("response_text_provisional", "") == ""
        )

    def media_base_for_websocket(websocket: WebSocket) -> str:
        base_url = str(websocket.base_url)
        if base_url.startswith("ws://"):
            base_url = "http://" + base_url[5:]
        elif base_url.startswith("wss://"):
            base_url = "https://" + base_url[6:]
        return effective_media_base_url(
            base_url,
            websocket.headers.get("origin"),
            config.public_url,
        )

    async def finalize_replayed_chat_completion(
        websocket: WebSocket, recovered_row: dict[str, Any],
        message: dict[str, Any], client_id: str,
    ) -> bool:
        """Run the normal archive + usage + delivery finalizer for a durable replay."""
        request_id = str(recovered_row.get("request_id") or message.get("request_id") or "")
        owner = str(recovered_row.get("api_key_id") or "")
        candidate = message.get("text")
        if (
            not request_id or not owner or owner == "master"
            or not isinstance(candidate, str) or not candidate
            or len(candidate) > 8_000_000
            or "<chat2api-truncated>" in candidate
            or str(recovered_row.get("status") or "").lower() != "recovering"
        ):
            return False

        original_usage = recovered_row.get("usage")
        original_usage = original_usage if isinstance(original_usage, dict) else {}
        prompt_tokens = original_usage.get("prompt_tokens")
        if type(prompt_tokens) is not int or prompt_tokens < 0:
            return False
        requested_model = str(recovered_row.get("requested_model") or "").strip()
        response_id = str(recovered_row.get("response_id") or "").strip()
        prompt_chars = recovered_row.get("prompt_chars")
        if (
            not requested_model or not response_id
            or type(prompt_chars) is not int or prompt_chars < 0
        ):
            return False
        timings = recovered_row.get("timings")
        timings = dict(timings) if isinstance(timings, dict) else {}
        raw_scopes = recovered_row.get("scopes")
        scopes = (
            tuple(value for value in raw_scopes if isinstance(value, str))
            if isinstance(raw_scopes, (list, tuple)) else ("chat",)
        )
        if not scopes:
            scopes = ("chat",)

        state = RequestState(request_id=request_id, client_id=client_id)
        state.mode1_web_chat = True
        state.mode1_owner_key_id = owner
        state.terminal_event_type = "chat.completed"
        state.completed_mono = time.perf_counter()
        state.diagnostics = (
            dict(recovered_row.get("diagnostics"))
            if isinstance(recovered_row.get("diagnostics"), dict) else {}
        )
        state.diagnostics.update({
            "web_chat_request_recovery": "worker-terminal-replayed-after-broker-restart",
            "web_chat_terminal_replay_type": "chat.completed",
            "web_chat_terminal_replay_reconciled": "full-finalization",
            "web_chat_terminal_replay_received_at": time.time(),
            "worker_transport_replayed": True,
            "worker_transport_recovery": "transport-outbox-v47",
            "server_finalization_recovered_after_restart": True,
        })
        native_persisted = _native_snapshot_persist_best_effort(
            native_content, request_id, owner, state.diagnostics,
        )
        state.diagnostics["native_snapshot_persisted"] = bool(
            native_persisted or state.diagnostics.get("native_snapshot_persisted") is True
        )

        # A replayed terminal is still Worker-owned completion evidence. Only
        # after the full text has been archived into request-owned storage may
        # the API publish completed status and settle quota/wallet reservations.
        archived_text, media_items, file_items = await archive_verified_terminal(
            state, candidate, owner, request_id, media_base_for_websocket(websocket),
        )
        display_text = web_chat_delivery_text(archived_text, candidate, message)
        # The SSE journal retains at most two million final-text characters.
        # Check after media/file rewriting so large inline Base64 assets can be
        # archived into compact owned URLs before applying the delivery bound.
        if len(archived_text) > 2_000_000:
            raise ValueError("Recovered response exceeds the durable SSE delivery limit")
        completion_usage, token_meta = standard_usage("", archived_text)
        completion_tokens = completion_usage.get("completion_tokens")
        if type(completion_tokens) is not int or completion_tokens < 0:
            raise ValueError("Recovered completion usage estimate is invalid")
        usage_override = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            **token_meta,
        }
        principal = ApiPrincipal(
            key_id=owner,
            name=str(recovered_row.get("api_key_name") or "Web Chat"),
            kind=str(recovered_row.get("auth_kind") or "managed"),
            scopes=scopes,
            auth_key_id=str(recovered_row.get("shared_api_key_id") or ""),
        )
        await record_request(
            state,
            requested_model,
            "",
            "completed",
            principal,
            stream=bool(recovered_row.get("stream", True)),
            prompt_mode=str(recovered_row.get("prompt_mode") or "auto"),
            response_id=response_id,
            final_text=archived_text,
            delivery_text=display_text,
            request_type=str(recovered_row.get("request_type") or "web_chat"),
            attachments_count=(
                recovered_row.get("attachments_count")
                if type(recovered_row.get("attachments_count")) is int
                and recovered_row.get("attachments_count") >= 0 else 0
            ),
            media_items=media_items,
            file_items=file_items,
            usage_override=usage_override,
            prompt_chars_override=prompt_chars,
            timings_override=timings,
            verify_replayed_usage_settlement=True,
        )
        if not await ensure_replayed_delivery_terminal(request_id, owner, display_text):
            raise RuntimeError("Recovered SSE delivery terminal was not durably journaled")
        return True

    async def record_request_queued(
        *, request_id: str, response_id: str, requested_model: str, prompt: str,
        principal: ApiPrincipal, stream: bool, prompt_mode: str,
        request_type: str, attachments_count: int, input_file_ids: list[str],
        web_chat_mode: bool = False,
    ) -> None:
        """Persist request visibility before Worker selection/capacity admission.

        A caller waiting for the Free-account queue must be searchable by its
        original request ID without pretending ChatGPT has started generating.
        Only the existing terminal path may mark a dispatched request complete.
        """
        usage, token_meta = standard_usage(prompt, "")
        await telemetry.upsert({
            "request_id": request_id,
            "response_id": response_id,
            "client_id": None,
            "api_key_id": principal.key_id,
            "shared_api_key_id": principal.auth_key_id or None,
            "web_chat_mode": bool(web_chat_mode or principal.kind == "web_chat"),
            "api_key_name": principal.name,
            "auth_kind": principal.kind,
            "requested_model": requested_model,
            "request_type": request_type,
            "attachments_count": attachments_count,
            "input_file_ids": list(dict.fromkeys(str(value) for value in input_file_ids if value)),
            "stream": stream,
            "prompt_mode": prompt_mode,
            "prompt_chars": len(prompt),
            "completion_chars": 0,
            "status": "queued",
            "usage": {**usage, **token_meta},
            "timings": {},
            "diagnostics": {"request_admission_stage": "selecting-worker"},
            "error": None,
        }, create_only=True)
        logger.info(
            "API request queued before Worker selection request_id=%s model=%s key=%s",
            request_id, requested_model, principal.key_id,
            extra={"request_id": request_id, "admission_stage": "selecting-worker"},
        )

    async def record_request_running(
        state: RequestState,
        requested_model: str,
        prompt: str,
        principal: ApiPrincipal,
        *,
        stream: bool,
        prompt_mode: str,
        response_id: str,
        request_type: str,
        attachments_count: int,
        input_file_ids: list[str],
    ) -> None:
        usage, token_meta = standard_usage(prompt, "")
        await telemetry.upsert(
            {
                "request_id": state.request_id,
                "response_id": response_id,
                "client_id": state.client_id,
                "api_key_id": principal.key_id,
                "shared_api_key_id": principal.auth_key_id or None,
                "api_key_name": principal.name,
                "auth_kind": principal.kind,
                "requested_model": requested_model,
                "request_type": request_type,
                "attachments_count": attachments_count,
                "input_file_ids": list(dict.fromkeys(str(value) for value in input_file_ids if value)),
                "stream": stream,
                "prompt_mode": prompt_mode,
                "prompt_chars": len(prompt),
                "completion_chars": 0,
                "status": "running",
                "web_chat_mode": bool(state.mode1_web_chat or principal.kind == "web_chat"),
                "usage": {**usage, **token_meta},
                "timings": state.timings(),
                "diagnostics": dict(state.diagnostics),
                "error": None,
            }
        )

    def failure_status(state: RequestState, event_type: str = "", message: str = "") -> str:
        diagnostics = state.diagnostics or {}
        if diagnostics.get("admin_request_timeout") is True:
            return "timeout"
        if event_type == "chat.cancelled" or diagnostics.get("playground_cancelled") is True:
            return "cancelled"
        if any(
            diagnostics.get(name) is True
            for name in (
                "extension_dispatch_watchdog_fired",
                "extension_submit_watchdog_fired",
                "post_submit_generation_watchdog_fired",
                "generation_activity_watchdog_fired",
                "absolute_request_lease_watchdog_fired",
            )
        ):
            return "stalled"
        if "cancel" in str(message or "").lower():
            return "cancelled"
        return "error"

    async def record_early_error(
        *, request_id: str, response_id: str, requested_model: str, prompt: str,
        principal: ApiPrincipal, stream: bool, prompt_mode: str, started_mono: float,
        error: str, request_type: str = "text", attachments_count: int = 0,
        status_value: str = "error", final_text: str = "", fallback_kind: str | None = None,
        admission_evidence: dict[str, Any] | None = None,
    ) -> None:
        usage, token_meta = standard_usage(prompt, final_text)
        existing = telemetry.get(request_id) or {}
        diagnostics = dict(existing.get("diagnostics") or {})
        if isinstance(admission_evidence, dict):
            diagnostics["request_admission_error_code"] = admission_evidence.get("code")
            diagnostics["worker_model_admission"] = admission_evidence.get("worker_model_admission", [])
        if status_value == "cancelled":
            diagnostics["request_admission_failure_stage"] = diagnostics.get(
                "request_admission_stage", "selecting-worker",
            )
            diagnostics["request_admission_stage"] = "cancelled-before-worker-dispatch"
            diagnostics["request_admission_failure_kind"] = "web_chat_user_cancelled"
            diagnostics["request_admission_wait_ms"] = round(
                (time.perf_counter() - started_mono) * 1000, 1
            )
        elif diagnostics.get("request_admission_stage"):
            diagnostics["request_admission_failure_stage"] = diagnostics["request_admission_stage"]
            diagnostics["request_admission_stage"] = "failed-before-worker-dispatch"
            diagnostics["request_admission_wait_ms"] = round(
                (time.perf_counter() - started_mono) * 1000, 1
            )
        if fallback_kind:
            diagnostics["web_chat_fallback_v1"] = True
            diagnostics["web_chat_fallback_kind"] = str(fallback_kind)[:60]
            diagnostics["request_admission_stage"] = "fallback-response-delivered"
        await telemetry.upsert(
            {
                "request_id": request_id,
                "response_id": response_id,
                "client_id": existing.get("client_id"),
                "api_key_id": principal.key_id,
                "shared_api_key_id": principal.auth_key_id or None,
                "api_key_name": principal.name,
                "auth_kind": principal.kind,
                "requested_model": requested_model,
                "request_type": request_type,
                "attachments_count": attachments_count,
                "stream": stream,
                "prompt_mode": prompt_mode,
                "prompt_chars": len(prompt),
                "completion_chars": len(final_text),
                **({
                    "web_chat_fallback_text": history_safe_response_text(final_text),
                    "web_chat_fallback_available": True,
                } if fallback_kind and final_text else {}),
                "response_text_provisional": None,
                "status": status_value,
                "usage": {**usage, **token_meta},
                "timings": {"total_ms": round((time.perf_counter() - started_mono) * 1000, 1)},
                "diagnostics": diagnostics,
                "error": error,
            },
            create_only=not bool(existing),
        )
        # Early admission failures (e.g. no connected Chrome Worker) have
        # no RequestState or later Worker finalizer. Reconcile that exact
        # previously registered run here as well, not via an invented
        # background Worker terminal.
        try:
            await reconcile_playground_request_terminal(
                test_runs, telemetry, request_id,
                active_run_ids=active_playground_run_ids(),
            )
        except Exception:
            logger.exception(
                "Cannot reconcile early Playground failure request_id=%s",
                request_id,
            )

    def chunk_payload(
        response_id: str, model: str, delta: dict[str, object], finish_reason: str | None = None,
        usage: dict[str, int] | None = None, meta: dict[str, object] | None = None,
    ) -> dict[str, object]:
        payload: dict[str, object] = {
            "id": response_id,
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
        }
        if usage is not None:
            payload["usage"] = usage
        if meta is not None:
            payload["chat2api"] = meta
        return payload


    def web_chat_fallback_notice(failure_kind: str) -> str:
        messages = {
            "worker_unavailable": (
                "当前没有可用的 Worker，暂时无法连接 ChatGPT。本次消息已保留在对话中，"
                "但没有进入生成队列；Worker 恢复上线后，请重新发送即可，无需切换设备或 API Key。"
            ),
            "worker_dispatch_failed": (
                "本次请求未能成功交给 Worker 处理，暂时没有生成回答。消息已保留，请稍后重试；"
                "无需切换 API Key 或绑定其他设备。"
            ),
            "worker_timeout": (
                "本次请求等待 Worker 响应超时，暂时未能得到完整回答。已保留当前消息，"
                "请稍后重试；无需切换 API Key 或设备。"
            ),
            "worker_failed": (
                "本次请求在 Worker 处理过程中中断，暂时未能得到完整回答。已保留当前消息，"
                "请稍后重试；无需切换 API Key 或设备。"
            ),
            "admission_failed": (
                "服务端暂时无法为本次消息分配处理资源。消息已保留，请稍后重试。"
            ),
            "server_unavailable": (
                "Chat2API 服务暂时无法完成本次请求。当前消息已保留在对话中，请稍后重试。"
            ),
        }
        return messages.get(failure_kind, messages["worker_failed"])


    async def release_web_chat_fallback_holds(
        request_id: str, principal: ApiPrincipal, failure_kind: str,
    ) -> None:
        quota_store = getattr(app.state, "quota_reservations", None)
        if quota_store is not None:
            try:
                await asyncio.to_thread(quota_store.release, request_id, principal.key_id)
            except Exception as release_error:
                logger.warning(
                    "Web Chat fallback token hold release failed request_id=%s error_type=%s",
                    request_id, type(release_error).__name__,
                )
        accounts = getattr(app.state, "user_accounts", None)
        billing = getattr(app.state, "user_billing", None)
        try:
            owner = accounts.owner_for_key(principal.key_id) if accounts is not None else None
            if owner and billing is not None:
                await asyncio.to_thread(
                    billing.release_reservation, request_id, str(owner),
                    reason="web_chat_fallback_" + str(failure_kind)[:40],
                )
        except Exception as release_error:
            logger.warning(
                "Web Chat fallback wallet hold release failed request_id=%s error_type=%s",
                request_id, type(release_error).__name__,
            )


    async def record_web_chat_fallback(
        *,
        request_id: str, response_id: str, requested_model: str, prompt: str,
        principal: ApiPrincipal, stream: bool, prompt_mode: str, started_mono: float,
        error: str, failure_kind: str, request_type: str = "text",
        attachments_count: int = 0, state: RequestState | None = None,
        partial_text: str = "",
    ) -> tuple[str, dict[str, int], dict[str, object]]:
        notice = web_chat_fallback_notice(failure_kind)
        prefix = str(partial_text or "").rstrip()
        final_text = (prefix + "\n\n" if prefix else "") + notice
        if state is not None:
            state.completed_mono = state.completed_mono or time.perf_counter()
            state.diagnostics["web_chat_fallback_v1"] = True
            state.diagnostics["web_chat_fallback_kind"] = str(failure_kind)[:60]
            state.diagnostics["request_admission_stage"] = "fallback-response-delivered"
            usage, token_meta = await record_request(
                state, requested_model, prompt, "error", principal,
                stream=stream, prompt_mode=prompt_mode, response_id=response_id,
                final_text=final_text, error=error, request_type=request_type,
                attachments_count=attachments_count,
            )
            await telemetry.update(state.request_id, {
                "web_chat_fallback_text": history_safe_response_text(final_text),
                "web_chat_fallback_available": True,
            })
            await release_web_chat_fallback_holds(state.request_id, principal, failure_kind)
            meta = chat2api_meta(state, token_meta, principal)
        else:
            await record_early_error(
                request_id=request_id, response_id=response_id,
                requested_model=requested_model, prompt=prompt, principal=principal,
                stream=stream, prompt_mode=prompt_mode, started_mono=started_mono,
                error=error, request_type=request_type, attachments_count=attachments_count,
                status_value="error", final_text=final_text, fallback_kind=failure_kind,
            )
            usage, token_meta = standard_usage(prompt, final_text)
            row = telemetry.get(request_id) or {}
            meta = {
                "request_id": request_id,
                "api_key": {"key_id": principal.key_id, "name": principal.name, "kind": principal.kind},
                "diagnostics": dict(row.get("diagnostics") or {}),
                "timings": dict(row.get("timings") or {}),
                "token_usage": token_meta,
            }
        meta["fallback"] = {"kind": failure_kind, "server_generated": True}
        return notice, usage, meta


    async def web_chat_fallback_response(
        *,
        request_id: str, response_id: str, requested_model: str, prompt: str,
        principal: ApiPrincipal, stream: bool, prompt_mode: str, started_mono: float,
        error: str, failure_kind: str, request_type: str = "text",
        attachments_count: int = 0, state: RequestState | None = None,
        partial_text: str = "",
    ) -> Response:
        notice, usage, meta = await record_web_chat_fallback(
            request_id=request_id, response_id=response_id, requested_model=requested_model,
            prompt=prompt, principal=principal, stream=stream, prompt_mode=prompt_mode,
            started_mono=started_mono, error=error, failure_kind=failure_kind,
            request_type=request_type, attachments_count=attachments_count, state=state,
            partial_text=partial_text,
        )
        if stream:
            async def fallback_stream() -> AsyncIterator[str]:
                yield "data: " + json.dumps(
                    chunk_payload(response_id, requested_model, {"role": "assistant"}),
                    ensure_ascii=False,
                ) + "\n\n"
                for delta in final_text_chunks(notice):
                    yield "data: " + json.dumps(
                        chunk_payload(response_id, requested_model, {"content": delta}),
                        ensure_ascii=False,
                    ) + "\n\n"
                yield "data: " + json.dumps(
                    chunk_payload(response_id, requested_model, {}, "stop", usage, meta),
                    ensure_ascii=False,
                ) + "\n\n"
                yield "data: [DONE]\n\n"
            return StreamingResponse(
                fallback_stream(), media_type="text/event-stream",
                headers={"Cache-Control": "private, no-store", "Vary": "Cookie",
                         "X-Accel-Buffering": "no"},
            )
        return JSONResponse({
            "id": response_id, "object": "chat.completion", "created": int(time.time()),
            "model": requested_model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": notice},
                         "finish_reason": "stop"}],
            "usage": usage, "chat2api": meta,
        }, headers={"Cache-Control": "private, no-store", "Vary": "Cookie"})

    def chat_deadline_remaining(
        state: RequestState, started_at: float, timeout_seconds: int, automatic_media_extension: bool,
        long_text_requested: bool = False, stream: bool = False,
    ) -> float:
        # The broker retains sole terminal authority; the Worker may only
        # supply request-correlated media handoff evidence to adjust its deadline.
        effective = chat_timeout_window(
            timeout_seconds, automatic_extension=automatic_media_extension,
            media_handoff_proven=state.diagnostics.get("media_handoff_marker") is True,
            long_text_requested=long_text_requested,
            stream_progress_proven=stream and progress_is_real(state),
            stream=stream,
        )
        if effective > timeout_seconds:
            if state.diagnostics.get("media_handoff_marker") is True:
                state.diagnostics["media_timeout_extended_seconds"] = effective
                state.diagnostics["media_timeout_extension_authority"] = "server-chat-deadline-v171"
            elif stream and progress_is_real(state):
                state.diagnostics["stream_progress_timeout_extended_seconds"] = effective
                state.diagnostics["stream_progress_timeout_authority"] = "server-chat-deadline-v196"
            elif long_text_requested:
                state.diagnostics["long_text_timeout_extended_seconds"] = effective
                state.diagnostics["long_text_timeout_extension_authority"] = "server-chat-deadline-v171"
        state.diagnostics["server_effective_timeout_seconds"] = effective
        worker_lease = state.diagnostics.get("request_timeout_seconds")
        if worker_lease is not None:
            state.diagnostics["server_worker_lease_aligned"] = (
                abs(float(worker_lease) - float(effective)) < 0.01
            )
            state.diagnostics["server_worker_lease_diff_seconds"] = round(
                float(worker_lease) - float(effective), 3
            )
        state.diagnostics["deadline_policy_authority"] = "server-worker-one-lease-v222"
        return effective - state.active_elapsed_seconds(started_at)


    def archive_final_markdown(text: str, owner: str, request_id: str,
                               base_url: str, stop: ArchiveWriteStop | None = None):
        # Broker retains sole terminal authority. The stop token comes only
        # from the request-owned 180s archive deadline, never from HTTP peer
        # cancellation. All writes check it at safe rollback checkpoints.
        return archive_mixed_reply(
            text, owner, request_id, base_url,
            media_archive=media_archive,
            deferred_generated_files=deferred_generated_files,
            stop=stop,
        )

    async def stream_request(
        request: Request, state: RequestState, response_id: str, model: str, timeout_seconds: int,
        prompt: str, principal: ApiPrincipal, prompt_mode: str, attachments_count: int,
        automatic_media_extension: bool = False, long_text_requested: bool = False,
    ) -> AsyncIterator[str]:
        yield "data: " + json.dumps(chunk_payload(response_id, model, {"role": "assistant"}), ensure_ascii=False) + "\n\n"
        sent_text = ""
        started_at = asyncio.get_running_loop().time()
        next_heartbeat_at = started_at + sse_heartbeat_interval(0.0)
        state.diagnostics["api_stream_keepalive_policy"] = "1s-first-30s-5s-after"
        last_status_key = None
        last_reasoning_text = ""
        recorded = False
        request_type = "multimodal" if attachments_count else "text"
        # The presentation-only gate holds generated image syntax until the
        # broker's single terminal event has finished archival.
        raw_seen = ""
        staged_text = StagedStreamText()
        # Provisional browser snapshots are not authoritative assistant content.
        # They can diverge from the verified final DOM answer (TX03 2026-10-24).
        # Standard OpenAI SSE content is append-only; never emit a speculative
        # prefix that cannot be revoked on the wire.
        media_gate = StreamMediaMarkerGate()

        try:
            while True:
                # SSE comments are invisible to Chat Completions clients.
                # A long Worker generation can have no text chunks for minutes;
                # keep intermediaries/SDK body-timeouts from aborting before
                # the authoritative Worker terminal arrives.
                now = asyncio.get_running_loop().time()
                if now >= next_heartbeat_at:
                    next_heartbeat_at = now + sse_heartbeat_interval(now - started_at)
                    state.diagnostics["api_stream_keepalive_sent"] = (
                        int(state.diagnostics.get("api_stream_keepalive_sent") or 0) + 1
                    )
                    state.diagnostics.setdefault(
                        "api_stream_first_keepalive_ms", round((now - started_at) * 1000)
                    )
                    # Send a real data frame as well as an SSE comment: some
                    # OpenAI clients ignore comments but need visible activity.
                    current_status = status_from_diagnostics(state.diagnostics)
                    if current_status:
                        yield "data: " + json.dumps(
                            chunk_payload(response_id, model, {"chat2api_status": {
                                **current_status, "elapsed_seconds": int(now - started_at),
                                "active": True,
                            }}), ensure_ascii=False,
                        ) + "\n\n"
                    # Before a Worker status exists, a valid empty OpenAI delta
                    # prevents SSE proxies/SDK readers from waiting without a
                    # data frame. No assistant content or terminal is inferred.
                    if not current_status:
                        yield "data: " + json.dumps(
                            chunk_payload(response_id, model, {}), ensure_ascii=False
                        ) + "\n\n"
                    yield ": chat2api-keepalive\n\n"
                if await request.is_disconnected():
                    # The API transport may vanish while ChatGPT continues.
                    # Preserve the active Broker lease; detached supervisor
                    # settles only after request-v6's Worker terminal.
                    state.diagnostics["api_stream_close_cause"] = "http-disconnect-observed"
                    break
                remaining = chat_deadline_remaining(
                    state, started_at, timeout_seconds, automatic_media_extension,
                    long_text_requested, stream=True,
                )
                if remaining <= 0:
                    try:
                        await registry.send(state.client_id, {"type": "chat.cancel", "request_id": state.request_id})
                    except Exception:
                        pass
                    if request.scope.get("chat2api_mode1_web_chat") is True:
                        notice, usage, meta = await record_web_chat_fallback(
                            request_id=state.request_id, response_id=response_id, requested_model=model,
                            prompt=prompt, principal=principal, stream=True, prompt_mode=prompt_mode,
                            started_mono=state.created_mono, error="Timed out waiting for ChatGPT",
                            failure_kind="worker_timeout", request_type=request_type,
                            attachments_count=attachments_count, state=state, partial_text=sent_text,
                        )
                        recorded = True
                        for delta in final_text_chunks(notice):
                            yield "data: " + json.dumps(
                                chunk_payload(response_id, model, {"content": delta}), ensure_ascii=False,
                            ) + "\n\n"
                        yield "data: " + json.dumps(
                            chunk_payload(response_id, model, {}, "stop", usage, meta), ensure_ascii=False,
                        ) + "\n\n"
                        yield "data: [DONE]\n\n"
                        break
                    state.completed_mono = state.completed_mono or time.perf_counter()
                    await record_request(state, model, prompt, "error", principal, stream=True, prompt_mode=prompt_mode,
                                         response_id=response_id, final_text=sent_text, error="Timed out waiting for ChatGPT",
                                         request_type=request_type, attachments_count=attachments_count)
                    recorded = True
                    yield "data: " + json.dumps({"error": {"message": "Timed out waiting for ChatGPT", "type": "timeout_error"}}, ensure_ascii=False) + "\n\n"
                    yield "data: [DONE]\n\n"
                    break
                try:
                    event = await state.next_event(timeout=min(1.0, remaining))
                except asyncio.TimeoutError:
                    continue
                event_type = event.get("type")
                if event_type in {"chat.diagnostics", "chat.started"}:
                    observed = status_from_diagnostics(
                        event.get("diagnostics") if event_type == "chat.diagnostics" else state.diagnostics
                    )
                    if observed:
                        signature = (observed["text"], observed["kind"], observed["source"])
                        if signature != last_status_key:
                            last_status_key = signature
                            delta = {"chat2api_status": {**observed, "active": True}}
                            # Only source-verified reasoning synopsis may enter
                            # the optional reasoning lane; a spinner never does.
                            if observed["text"] != last_reasoning_text:
                                # mv3c/OpenAI clients already render the independent
                                # reasoning lane; the status is not assistant content.
                                # It will be collapsed when final content arrives.
                                delta["reasoning"] = observed["text"]
                                last_reasoning_text = observed["text"]
                            yield "data: " + json.dumps(
                                chunk_payload(response_id, model, delta), ensure_ascii=False
                            ) + "\n\n"
                    continue
                if event_type == "chat.references":
                    if (request.scope.get("chat2api_mode1_web_chat") is True
                            and isinstance(event.get("references"), list)
                            and event["references"]):
                        reference_delta = {"chat2api_references": event["references"]}
                        if isinstance(event.get("event_id"), int):
                            reference_delta["chat2api_event_id"] = event["event_id"]
                        yield "data: " + json.dumps(
                            chunk_payload(response_id, model, reference_delta),
                            ensure_ascii=False,
                        ) + "\n\n"
                    continue
                if event_type in {"chat.tool.call", "chat.tool.result"}:
                    # Tool activity is an auxiliary Mode 1 presentation lane.
                    # Do not leak it into ordinary Mode 2 SDK streams, and do
                    # not mix tool arguments/results into assistant text.
                    if request.scope.get("chat2api_mode1_web_chat") is True:
                        tool_delta = {
                            "phase": "call" if event_type == "chat.tool.call" else "result",
                            "tool_name": event.get("tool_name") or "tool",
                            "call_id": event.get("call_id") or "",
                            "result_id": event.get("result_id") or "",
                            "status": event.get("status") or "completed",
                            "arguments": event.get("arguments") or "",
                            "output": event.get("output") or "",
                            "references": event.get("references") if isinstance(event.get("references"), list) else [],
                        }
                        if isinstance(event.get("event_id"), int):
                            tool_delta["chat2api_event_id"] = event["event_id"]
                        yield "data: " + json.dumps(
                            chunk_payload(response_id, model, {"chat2api_tool": tool_delta}),
                            ensure_ascii=False,
                        ) + "\n\n"
                    continue
                if event_type in {"chat.delta", "chat.snapshot"}:
                    if event_type == "chat.delta":
                        delta = str(event.get("delta") or "")
                        raw_seen += delta
                    else:
                        snapshot = str(event.get("text") or "")
                        delta = snapshot[len(raw_seen):] if snapshot.startswith(raw_seen) else ""
                        if delta:
                            raw_seen = snapshot
                    delta_payload: dict[str, object] = {}
                    if delta:
                        # The visible ChatGPT analysis/preview is optionally
                        # streamed in a separate, non-answer lane. It must not
                        # be appended to final assistant content or persisted
                        # as the canonical answer.
                        preview = staged_text.preview_delta(
                            delta,
                            enabled=state.diagnostics.get("visible_reasoning_status_kind") == "reasoning",
                        )
                        if preview:
                            delta_payload["reasoning"] = preview
                    if state.mode1_web_chat and isinstance(event.get("event_id"), int):
                        # Even when the raw delta is not user-visible, advance
                        # the durable cursor so a reconnect replays only events
                        # the browser did not receive.
                        delta_payload["chat2api_event_id"] = event["event_id"]
                    if delta_payload:
                        yield "data: " + json.dumps(
                            chunk_payload(response_id, model, delta_payload),
                            ensure_ascii=False,
                        ) + "\n\n"
                elif event_type == "chat.completed":
                    raw_final = str(event.get("text") or state.text)
                    try:
                        final_text, archived_media, archived_files = await archive_verified_terminal(
                            state, raw_final, principal.key_id, state.request_id,
                            media_base_for_request(request),
                        )
                    except ValueError as error:
                        await record_request(
                            state, model, prompt, "error", principal, stream=True, prompt_mode=prompt_mode,
                            response_id=response_id, final_text=sent_text, error=str(error),
                            request_type=request_type, attachments_count=attachments_count,
                        )
                        recorded = True
                        yield "data: " + json.dumps({"error": {"type": "media_storage_error", "message": str(error)}}) + "\n\n"
                        yield "data: [DONE]\n\n"
                        break
                    # Compute the exact Web Chat body before persisting its SSE
                    # delivery journal. The journal cursor must describe the same
                    # bytes the live client receives, including inline citations.
                    display_final_text = (
                        web_chat_delivery_text(final_text, raw_final, event)
                        if request.scope.get("chat2api_mode1_web_chat") is True
                        else final_text
                    )
                    # Record the one genuine Worker terminal BEFORE yielding SSE
                    # content: slow or disconnected clients must not leave a
                    # completed browser request stuck in telemetry.running.
                    state.diagnostics["server_stream_terminal_stage"] = "persisting-before-sse"
                    usage, token_meta = await record_request(
                        state, model, prompt, "completed", principal, stream=True, prompt_mode=prompt_mode,
                        response_id=response_id, final_text=final_text, delivery_text=display_final_text,
                        request_type=request_type,
                        attachments_count=attachments_count, media_items=archived_media,
                        file_items=archived_files,
                    )
                    recorded = True
                    state.diagnostics["server_stream_terminal_stage"] = "persisted-before-sse"
                    if (request.scope.get("chat2api_mode1_web_chat") is True
                            and isinstance(event.get("references"), list)
                            and event["references"]):
                        reference_delta = {"chat2api_references": event["references"]}
                        if isinstance(event.get("event_id"), int):
                            reference_delta["chat2api_event_id"] = event["event_id"]
                        yield "data: " + json.dumps(
                            chunk_payload(response_id, model, reference_delta),
                            ensure_ascii=False,
                        ) + "\n\n"
                    # The final same-request Worker terminal is the one owner
                    # of assistant content, regardless of provisional snapshots.
                    # Emit the *whole* authoritative text in bounded SSE chunks
                    # even if the preview is unrelated ("我会..." -> "# ...").
                    # display_final_text was also used for the durable delivery
                    # journal above, so event IDs and replay content stay aligned.
                    final_chunks = list(final_text_chunks(display_final_text))
                    for index, delta in enumerate(final_chunks):
                        sent_text += delta
                        chunk_delta: dict[str, object] = {"content": delta}
                        if (request.scope.get("chat2api_mode1_web_chat") is True
                                and index < len(state.delivery_event_ids)):
                            chunk_delta["chat2api_event_id"] = state.delivery_event_ids[index]
                        yield "data: " + json.dumps(
                            chunk_payload(response_id, model, chunk_delta),
                            ensure_ascii=False,
                        ) + "\n\n"
                    if (
                        state.mode1_web_chat
                        and isinstance(state.delivery_terminal_event_id, int)
                        and state.delivery_terminal_event_id > 0
                    ):
                        # Advance the browser's durable cursor only after all
                        # final content chunks have been sent. This also covers
                        # idempotent replay where append_delivery returns no
                        # new chunk IDs because the exact final projection was
                        # already durable before the reconnect.
                        yield "data: " + json.dumps(
                            chunk_payload(response_id, model, {
                                "chat2api_event_id": state.delivery_terminal_event_id,
                            }),
                            ensure_ascii=False,
                        ) + "\n\n"
                    meta = chat2api_meta(state, token_meta, principal)
                    if native_content.get(state.request_id, principal.key_id) and (
                        native_snapshot_finality(
                            {"status": "completed", "diagnostics": state.diagnostics},
                            native_content.get(state.request_id, principal.key_id),
                        ) == "verified-final"
                    ):
                        meta["native_content"] = {
                            "version": 1,
                            "url": f"/v1/native-content/{state.request_id}",
                            "events_url": f"/v1/native-content/{state.request_id}/events",
                        }
                    if archived_media:
                        meta["media_files"] = archived_media
                    if archived_files:
                        meta["generated_files"] = archived_files
                    if archived_media or archived_files:
                        meta["content_blocks"] = rich_content_manifest(final_text, archived_media, archived_files)
                    terminal_delta: dict[str, object] = {}
                    if (request.scope.get("chat2api_mode1_web_chat") is True
                            and state.delivery_terminal_event_id):
                        terminal_delta["chat2api_event_id"] = state.delivery_terminal_event_id
                    yield "data: " + json.dumps(
                        chunk_payload(response_id, model, terminal_delta, "stop", usage, meta),
                        ensure_ascii=False,
                    ) + "\n\n"
                    yield "data: [DONE]\n\n"
                    break
                elif event_type in {"chat.error", "chat.cancelled"}:
                    message = str(event.get("error") or event.get("reason") or "Browser request failed")
                    if (event_type == "chat.error"
                            and request.scope.get("chat2api_mode1_web_chat") is True):
                        notice, usage, meta = await record_web_chat_fallback(
                            request_id=state.request_id, response_id=response_id, requested_model=model,
                            prompt=prompt, principal=principal, stream=True, prompt_mode=prompt_mode,
                            started_mono=state.created_mono, error=message,
                            failure_kind="worker_failed", request_type=request_type,
                            attachments_count=attachments_count, state=state, partial_text=sent_text,
                        )
                        recorded = True
                        for delta in final_text_chunks(notice):
                            yield "data: " + json.dumps(
                                chunk_payload(response_id, model, {"content": delta}), ensure_ascii=False,
                            ) + "\n\n"
                        yield "data: " + json.dumps(
                            chunk_payload(response_id, model, {}, "stop", usage, meta), ensure_ascii=False,
                        ) + "\n\n"
                        yield "data: [DONE]\n\n"
                        break
                    await record_request(state, model, prompt, failure_status(state, str(event_type), message), principal, stream=True, prompt_mode=prompt_mode,
                                         response_id=response_id, final_text=sent_text, error=message,
                                         request_type=request_type, attachments_count=attachments_count)
                    recorded = True
                    yield "data: " + json.dumps(
                        {"error": {"message": message, "type": "browser_error"},
                         "chat2api": {"request_id": state.request_id, "api_key": principal.as_dict(),
                                      "diagnostics": state.diagnostics, "timings": state.timings()}},
                        ensure_ascii=False,
                    ) + "\n\n"
                    yield "data: [DONE]\n\n"
                    break
        except asyncio.CancelledError:
            # ASGI is cancelling an HTTP delivery task, not a Worker request.
            if not recorded:
                transport = request.scope.get("chat2api_sse_transport_truth")
                peer_disconnect = bool(isinstance(transport, dict)
                                       and transport.get("http_disconnect_seen"))
                state.diagnostics["api_stream_peer_disconnect_seen"] = peer_disconnect
                state.diagnostics["api_stream_close_cause"] = (
                    "http-peer-disconnected" if peer_disconnect else "asgi-stream-task-cancelled"
                )
            raise
        except Exception as stream_error:
            if (request.scope.get("chat2api_mode1_web_chat") is True and not recorded):
                logger.exception(
                    "Web Chat stream failed request_id=%s exception_kind=%s",
                    state.request_id, type(stream_error).__name__,
                )
                notice, usage, meta = await record_web_chat_fallback(
                    request_id=state.request_id, response_id=response_id, requested_model=model,
                    prompt=prompt, principal=principal, stream=True, prompt_mode=prompt_mode,
                    started_mono=state.created_mono, error=type(stream_error).__name__,
                    failure_kind="worker_failed", request_type=request_type,
                    attachments_count=attachments_count, state=state, partial_text=sent_text,
                )
                recorded = True
                for delta in final_text_chunks(notice):
                    yield "data: " + json.dumps(
                        chunk_payload(response_id, model, {"content": delta}), ensure_ascii=False,
                    ) + "\n\n"
                yield "data: " + json.dumps(
                    chunk_payload(response_id, model, {}, "stop", usage, meta), ensure_ascii=False,
                ) + "\n\n"
                yield "data: [DONE]\n\n"
            else:
                raise
        finally:
            if recorded:
                registry.busy_clients.discard(state.client_id)
                await broker.release(state.request_id)
            else:
                # The previous v216-v218 branch independently wrote 'cancelled',
                # sent chat.cancel and released the Broker before request-v6
                # could produce its genuine completion. Do NONE of those here.
                state.diagnostics.setdefault(
                    "api_stream_close_cause", "generator-closed-without-final-delivery"
                )
                state.diagnostics["api_stream_closed_at"] = time.time()
                state.diagnostics["api_stream_closed_before_delivery"] = True
                state.diagnostics["api_stream_closure_worker_terminal"] = (
                    state.terminal_event_type or "not-yet-received"
                )
                state.diagnostics["api_delivery_state"] = "disconnected"
                state.diagnostics["server_finalization_stage"] = (
                    "awaiting-broker-terminal-after-http-disconnect"
                )

                async def persist_broker_terminal(terminal_error: str | None) -> None:
                    terminal = str(state.terminal_event_type or "")
                    is_success = terminal == "chat.completed"
                    error_message = None if is_success else (
                        terminal_error or "Worker terminal: " + (terminal or "missing")
                    )
                    final_status = "completed" if is_success else failure_status(
                        state, terminal, error_message or ""
                    )
                    final_text = state.text if is_success else ""
                    archived_media, archived_files = [], []
                    if is_success:
                        try:
                            final_text, archived_media, archived_files = await archive_verified_terminal(
                                state, final_text, principal.key_id, state.request_id,
                                media_base_for_request(request),
                            )
                        except ValueError as error:
                            final_status = "error"
                            error_message = str(error)
                            state.diagnostics["detached_stream_media_archive_error"] = error_message
                    await record_request(
                        state, model, prompt, final_status, principal,
                        stream=True, prompt_mode=prompt_mode, response_id=response_id,
                        final_text=final_text if final_status == "completed" else "",
                        error=error_message,
                        request_type=request_type, attachments_count=attachments_count,
                        media_items=archived_media,
                        file_items=archived_files if final_status == "completed" else [],
                    )

                async def release_broker_after_terminal() -> None:
                    registry.busy_clients.discard(state.client_id)
                    await broker.release(state.request_id)

                # Wait as long as the actual Worker lease (which may exceed
                # the HTTP client's 300s deadline), plus a small cleanup grace.
                lease_seconds = max(
                    float(timeout_seconds),
                    float(state.diagnostics.get("request_timeout_seconds") or 0),
                )
                task = asyncio.create_task(settle_detached_stream(
                    state=state, broker=broker,
                    finalize=persist_broker_terminal,
                    release=release_broker_after_terminal,
                    wait_seconds=lease_seconds + 45.0,
                ))
                app.state.detached_sse_tasks.add(task)

                def detached_task_finished(done: asyncio.Task) -> None:
                    app.state.detached_sse_tasks.discard(done)
                    if not done.cancelled():
                        done.exception()  # Retrieve and log errors from supervisor.

                task.add_done_callback(detached_task_finished)

    @app.post("/v1/chat/completions")
    async def chat_completions(
        body: ChatCompletionRequest,
        request: Request,
        x_chat2api_client: str | None = Header(default=None),
        x_chat2api_request_id: str | None = Header(default=None),
        principal: ApiPrincipal = Depends(require_api_key),
    ):
        require_scope(principal, "chat")
        prompt = build_prompt(body.messages, body.prompt_mode)
        inline_ids = await inline_image_files(body, principal)
        for message in body.messages:
            for file_id in message.referenced_document_file_ids():
                try:
                    validate_document_file(file_store, file_id, principal)
                except ValueError as error:
                    raise HTTPException(status_code=400, detail=str(error)) from error
        file_ids = list(dict.fromkeys(body.all_file_ids() + inline_ids))
        request_id = accepted_request_id(x_chat2api_request_id, "req_")
        attachments = attachment_specs(file_ids, principal, request_id=request_id)
        if len(attachments) > 4:
            raise HTTPException(status_code=400, detail="At most four image/file inputs are supported per request")
        if sum(int(item.get("size") or 0) for item in attachments) > 20 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="Combined image/file inputs may not exceed 20 MiB")
        if any(
            str(item.get("mime_type") or "").startswith("image/")
            and int(item.get("size") or 0) > 10 * 1024 * 1024
            for item in attachments
        ):
            raise HTTPException(status_code=400, detail="input_image exceeds the 10 MiB per-image limit")
        response_id = completion_id()
        request_started = time.perf_counter()
        requested_client = (
            None if request.scope.get("chat2api_mode1_web_chat") is True
            else body.client_id or x_chat2api_client
        )
        request_type = "multimodal" if attachments else "text"

        # Read-only version identity for browser-origin Playground calls.
        # ABCD may legitimately use real SSE even if its final report never
        # arrives. Never reject a request solely for missing that report.
        origin_evidence = playground_stream_attribution(
            request_id=request_id, stream=body.stream,
            headers=request.headers, test_runs=test_runs,
        )
        requested_output_limits = [
            getattr(body, "max_tokens", None),
            getattr(body, "max_completion_tokens", None),
        ]
        output_budget = max([
            4096,
            *(value for value in requested_output_limits if isinstance(value, int) and not isinstance(value, bool) and value > 0),
        ])
        try:
            quota_reservation = await reserve_request_quota(
                app, request_id, principal, prompt, output_budget,
                model_id=body.model,
            )
        except HTTPException as quota_error:
            if not is_request_id_conflict(quota_error):
                await record_early_error(
                    request_id=request_id, response_id=response_id, requested_model=body.model,
                    prompt=prompt, principal=principal, stream=body.stream, prompt_mode=body.prompt_mode,
                    started_mono=request_started, error=str(quota_error.detail), request_type=request_type,
                    attachments_count=len(attachments),
                )
            raise
        # Persist request visibility only after durable quota/wallet admission.
        # Otherwise an old request ID outside TelemetryStore's 500-row cache
        # could overwrite its history before the persistent reservation journal
        # rejects the duplicate.
        def release_admission_holds(reason: str = "request_admission_projection_conflict") -> None:
            if not quota_reservation:
                return
            quota_store = getattr(app.state, "quota_reservations", None)
            if quota_store is not None:
                try:
                    quota_store.release(request_id, principal.key_id)
                except Exception as release_error:
                    logger.warning(
                        "Duplicate request token hold cleanup failed request_id=%s error_type=%s",
                        request_id, type(release_error).__name__,
                    )
            accounts = getattr(app.state, "user_accounts", None)
            billing = getattr(app.state, "user_billing", None)
            try:
                owner = accounts.owner_for_key(principal.key_id) if accounts is not None else None
                if owner and billing is not None:
                    billing.release_reservation(
                        request_id, str(owner), reason=reason,
                    )
            except Exception as release_error:
                logger.warning(
                    "Duplicate request wallet hold cleanup failed request_id=%s error_type=%s",
                    request_id, type(release_error).__name__,
                )

        web_chat_cancel_signal = None
        if request.scope.get("chat2api_mode1_web_chat") is True:
            cancel_events = app.state.web_chat_cancel_events
            if request_id in cancel_events:
                release_admission_holds()
                raise HTTPException(status_code=409, detail="Request ID is already awaiting admission")
            web_chat_cancel_signal = WebChatCancellationSignal()
            cancel_events[request_id] = web_chat_cancel_signal

        try:
            await record_request_queued(
                request_id=request_id, response_id=response_id, requested_model=body.model,
                prompt=prompt, principal=principal, stream=body.stream,
                prompt_mode=body.prompt_mode, request_type=request_type,
                web_chat_mode=request.scope.get("chat2api_mode1_web_chat") is True,
                attachments_count=len(attachments),
                input_file_ids=[str(item["file_id"]) for item in attachments],
            )
        except DuplicateRequestIdentity as error:
            if web_chat_cancel_signal is not None:
                web_chat_cancel_signal.finalized.set()
                app.state.web_chat_cancel_events.pop(request_id, None)
            release_admission_holds()
            raise HTTPException(
                status_code=409,
                detail={"code": "request_id_conflict", "message": str(error)},
            ) from error
        except Exception:
            if web_chat_cancel_signal is not None:
                web_chat_cancel_signal.finalized.set()
                app.state.web_chat_cancel_events.pop(request_id, None)
            release_admission_holds()
            raise
        if quota_reservation:
            try:
                await telemetry.merge_diagnostics(request_id, {
                    "quota_reservation_v1": {
                        "state": "reserved",
                        "reserved_tokens": int(quota_reservation.get("reserved_tokens") or 0),
                        "estimate_policy": "prompt_tokens_plus_conservative_4096_output_floor_v1",
                    },
                })
            except Exception as quota_diagnostic_error:
                logger.warning(
                    "Quota reservation diagnostic persistence failed request_id=%s error_type=%s",
                    request_id, type(quota_diagnostic_error).__name__,
                )
        if origin_evidence:
            try:
                await telemetry.merge_diagnostics(
                    request_id, {"playground_transport_attribution_v293": origin_evidence},
                )
            except Exception as evidence_error:
                # An observer must not break an admitted production request.
                # Never include prompt, credentials, page DOM, URL or raw
                # browser exception in runtime/request-log diagnostics.
                logger.exception(
                    "Passive Playground transport evidence failed request_id=%s error_type=%s",
                    request_id, type(evidence_error).__name__,
                )
                try:
                    await telemetry.update(request_id, {
                        "diagnostics": {
                            "playground_transport_attribution_error_v294":
                                type(evidence_error).__name__[:60],
                        },
                    })
                except Exception:
                    logger.warning(
                        "Passive Playground evidence failure could not be persisted request_id=%s",
                        request_id,
                    )
        from .model_capability_routing_patch import model_target_context
        from .model_catalog import normalize_concrete_model_id, model_transport_id

        effective_model = body.model
        management_snapshot = getattr(app.state, "worker_text_model_management_v146_snapshot", None)

        async def select_worker(resolve):
            nonlocal effective_model
            snapshot = management_snapshot() if callable(management_snapshot) else None
            if snapshot is None:
                # Compatibility for explicitly assembled legacy/test apps that
                # do not install the model-management subsystem. Production
                # entry always installs it; an installed-but-unconfigured
                # subsystem still fails closed below.
                configured = normalize_concrete_model_id(body.model)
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
            # Every external text model name is an API alias only. Admission is
            # always evaluated against the one administrator-selected default.
            # The Worker receives a server-authored "default" route and never
            # opens the ChatGPT model menu for an individual request.
            effective_model = configured
            with model_target_context(
                "default", needs_multimodal=bool(attachments),
                web_chat_request=bool(
                    request.url.path == "/api/user/chat/completions"
                    or request.scope.get("chat2api_mode1_web_chat") is True
                    or request.scope.get("chat2api_plugin_execution") is True
                ),
            ):
                return await resolve()

        try:
            client_id = await await_worker_admission_or_cancel(
                lambda: select_worker(
                    lambda: resolve_client_with_reconnect_grace(
                        requested_client,
                        allow_reconnect_grace=request.scope.get("chat2api_mode1_web_chat") is not True,
                        avoid_busy=request.scope.get("chat2api_mode1_web_chat") is True,
                    ),
                ),
                web_chat_cancel_signal,
            )
            if web_chat_cancel_signal is not None and web_chat_cancel_signal.requested.is_set():
                raise WebChatAdmissionCancelled()
            await telemetry.update(request_id, {
                "client_id": client_id,
                "diagnostics": {"request_admission_stage": "waiting-capacity"},
            })
            if web_chat_cancel_signal is not None and web_chat_cancel_signal.requested.is_set():
                raise WebChatAdmissionCancelled()
            logger.info(
                "API request awaiting Broker capacity request_id=%s worker=%s",
                request_id, client_id,
                extra={"request_id": request_id, "client_id": client_id,
                       "admission_stage": "waiting-capacity"},
            )
            state = await await_worker_admission_or_cancel(
                lambda: chat_request_service.reserve(request_id, client_id),
                web_chat_cancel_signal,
                discard_result=lambda acquired: broker.release(
                    request_id, expected_state=acquired,
                ),
            )
            state.mode1_web_chat = request.scope.get("chat2api_mode1_web_chat") is True
            state.mode1_owner_key_id = principal.key_id if state.mode1_web_chat else ""
        except WebChatAdmissionCancelled:
            try:
                await record_early_error(
                    request_id=request_id, response_id=response_id, requested_model=body.model,
                    prompt=prompt, principal=principal, stream=body.stream, prompt_mode=body.prompt_mode,
                    started_mono=request_started, error="Web Chat request cancelled before Worker dispatch",
                    request_type=request_type, attachments_count=len(attachments), status_value="cancelled",
                )
            finally:
                release_admission_holds("web_chat_cancelled_before_worker_dispatch")
                if web_chat_cancel_signal is not None:
                    web_chat_cancel_signal.finalized.set()
                    app.state.web_chat_cancel_events.pop(request_id, None)
            raise HTTPException(status_code=409, detail="Request cancelled before Worker dispatch")
        except HTTPException as error:
            cancelled = web_chat_cancel_signal is not None and web_chat_cancel_signal.requested.is_set()
            if (request.scope.get("chat2api_mode1_web_chat") is True
                    and not cancelled and error.status_code == 503):
                fallback = await web_chat_fallback_response(
                    request_id=request_id, response_id=response_id, requested_model=body.model,
                    prompt=prompt, principal=principal, stream=body.stream, prompt_mode=body.prompt_mode,
                    started_mono=request_started, error=str(error.detail),
                    failure_kind="worker_unavailable", request_type=request_type,
                    attachments_count=len(attachments),
                )
                release_admission_holds("web_chat_worker_unavailable")
                if web_chat_cancel_signal is not None:
                    web_chat_cancel_signal.finalized.set()
                    app.state.web_chat_cancel_events.pop(request_id, None)
                return fallback
            await record_early_error(request_id=request_id, response_id=response_id, requested_model=body.model,
                                     prompt=prompt, principal=principal, stream=body.stream, prompt_mode=body.prompt_mode,
                                     started_mono=request_started, error=str(error.detail), request_type=request_type,
                                     attachments_count=len(attachments),
                                     status_value="cancelled" if cancelled else "error",
                                     admission_evidence=error.detail if isinstance(error.detail, dict) else None)
            release_admission_holds("web_chat_cancelled_before_worker_dispatch" if cancelled else "request_admission_failed")
            if web_chat_cancel_signal is not None:
                web_chat_cancel_signal.finalized.set()
                app.state.web_chat_cancel_events.pop(request_id, None)
            raise
        except RuntimeError as error:
            cancelled = web_chat_cancel_signal is not None and web_chat_cancel_signal.requested.is_set()
            message = str(error)
            worker_busy = "selected extension is busy" in message.lower()
            worker_unavailable = (
                "worker_capacity_queue_timeout" in message.lower()
                or "selected extension went offline while waiting in the canonical api queue" in message.lower()
            )
            request_id_conflict = "request id is already active" in message.lower()
            if (
                request.scope.get("chat2api_mode1_web_chat") is True
                and not cancelled and not request_id_conflict
            ):
                fallback = await web_chat_fallback_response(
                    request_id=request_id, response_id=response_id, requested_model=body.model,
                    prompt=prompt, principal=principal, stream=body.stream, prompt_mode=body.prompt_mode,
                    started_mono=request_started, error=message,
                    failure_kind="worker_unavailable" if (worker_busy or worker_unavailable) else "worker_failed",
                    request_type=request_type, attachments_count=len(attachments),
                )
                release_admission_holds("web_chat_worker_busy" if worker_busy else "web_chat_worker_unavailable" if worker_unavailable else "web_chat_admission_failed")
                if web_chat_cancel_signal is not None:
                    web_chat_cancel_signal.finalized.set()
                    app.state.web_chat_cancel_events.pop(request_id, None)
                return fallback
            await record_early_error(request_id=request_id, response_id=response_id, requested_model=body.model,
                                     prompt=prompt, principal=principal, stream=body.stream, prompt_mode=body.prompt_mode,
                                     started_mono=request_started, error=message, request_type=request_type,
                                     attachments_count=len(attachments),
                                     status_value="cancelled" if cancelled else "error")
            release_admission_holds("web_chat_cancelled_before_worker_dispatch" if cancelled else "request_admission_failed")
            if web_chat_cancel_signal is not None:
                web_chat_cancel_signal.finalized.set()
                app.state.web_chat_cancel_events.pop(request_id, None)
            if worker_unavailable:
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "worker_unavailable",
                        "message": "Worker capacity is temporarily unavailable; retry shortly.",
                    },
                    headers={"Retry-After": "2"},
                ) from error
            raise HTTPException(status_code=409, detail=message) from error
        except asyncio.CancelledError:
            if web_chat_cancel_signal is not None and web_chat_cancel_signal.requested.is_set():
                await record_early_error(
                    request_id=request_id, response_id=response_id, requested_model=body.model,
                    prompt=prompt, principal=principal, stream=body.stream, prompt_mode=body.prompt_mode,
                    started_mono=request_started, error="Web Chat request cancelled before Worker dispatch",
                    request_type=request_type, attachments_count=len(attachments), status_value="cancelled",
                )
                release_admission_holds("web_chat_cancelled_before_worker_dispatch")
            else:
                # No Broker allocation or browser dispatch completed. Preserve the
                # admission failure separately from request-v6's Worker terminal.
                await telemetry.update(request_id, {
                    "status": "error",
                    "diagnostics": {
                        "request_admission_stage": "aborted-before-worker-dispatch",
                        "request_admission_wait_ms": round(
                            (time.perf_counter() - request_started) * 1000, 1
                        ),
                    },
                    "error": "API transport ended before Worker admission",
                })
                release_admission_holds("request_transport_ended_before_worker_dispatch")
            if web_chat_cancel_signal is not None:
                web_chat_cancel_signal.finalized.set()
                app.state.web_chat_cancel_events.pop(request_id, None)
            raise
        except Exception as admission_error:
            # A failure after the queued row was persisted but before any
            # Worker was dispatched must not strand Request History in queued.
            # Actual stack stays in redacted Runtime Logs; the per-request
            # export gets a stable, content-free exception class and stage.
            kind = type(admission_error).__name__[:60]
            logger.exception(
                "Unexpected API admission failure request_id=%s exception_kind=%s",
                request_id, kind,
            )
            cancelled = web_chat_cancel_signal is not None and web_chat_cancel_signal.requested.is_set()
            if request.scope.get("chat2api_mode1_web_chat") is True and not cancelled:
                fallback = await web_chat_fallback_response(
                    request_id=request_id, response_id=response_id, requested_model=body.model,
                    prompt=prompt, principal=principal, stream=body.stream, prompt_mode=body.prompt_mode,
                    started_mono=request_started, error="Internal request admission failed (" + kind + ")",
                    failure_kind="admission_failed", request_type=request_type,
                    attachments_count=len(attachments),
                )
                release_admission_holds("request_admission_failed")
                if web_chat_cancel_signal is not None:
                    web_chat_cancel_signal.finalized.set()
                    app.state.web_chat_cancel_events.pop(request_id, None)
                return fallback
            try:
                if cancelled:
                    await record_early_error(
                        request_id=request_id, response_id=response_id, requested_model=body.model,
                        prompt=prompt, principal=principal, stream=body.stream, prompt_mode=body.prompt_mode,
                        started_mono=request_started, error="Web Chat request cancelled before Worker dispatch",
                        request_type=request_type, attachments_count=len(attachments), status_value="cancelled",
                    )
                else:
                    await telemetry.update(request_id, {
                        "status": "error",
                        "error": "Internal request admission failed (" + kind + ")",
                        "diagnostics": {
                            "request_admission_stage": "failed-before-worker-dispatch",
                            "request_admission_failure_kind_v294": kind,
                            "request_admission_wait_ms": round(
                                (time.perf_counter() - request_started) * 1000, 1
                            ),
                        },
                    })
            except Exception:
                logger.exception(
                    "Failed to persist request admission failure request_id=%s",
                    request_id,
                )
            release_admission_holds("web_chat_cancelled_before_worker_dispatch" if cancelled else "request_admission_failed")
            if web_chat_cancel_signal is not None:
                web_chat_cancel_signal.finalized.set()
                app.state.web_chat_cancel_events.pop(request_id, None)
            raise HTTPException(
                status_code=500,
                detail="Internal request admission failure; inspect request_id=" + request_id,
            ) from admission_error

        state.diagnostics["request_admission_stage"] = "dispatched"
        state.diagnostics["model_route_mapping"] = {
            "reason": "server_default_model_mapping",
            "requested_model": body.model,
            "routing_model": effective_model,
            "worker_picker_selection": "skipped",
            "served_model_verified": False,
        }
        logger.info("Server default model mapping request_id=%s requested_model=%s routing_model=%s",
                    request_id, body.model, effective_model)
        state.diagnostics["request_admission_wait_ms"] = round(
            (time.perf_counter() - request_started) * 1000, 1
        )
        registry.busy_clients.add(client_id)
        state.probe_policy = probe_policy(client_id)
        timeout_seconds = body.timeout or config.request_timeout_seconds
        automatic_media_extension = body.timeout is None
        long_text_requested = long_form_text_requested(prompt)
        browser_timeout_seconds = worker_chat_timeout(
            timeout_seconds, automatic_extension=automatic_media_extension, stream=body.stream,
        )
        dispatch_options = {
            "auto_switch_text": False,
            "timeout_seconds": browser_timeout_seconds,
            # The server has already selected the configured logical default.
            # "default" is an execution instruction: keep the ChatGPT page's
            # current model and do not inspect/click its model picker.
            "model": "default",
            "server_requested_model": body.model,
            "server_default_model": effective_model,
            "model_authority": {
                "requested_model": body.model,
                "routed_model": effective_model,
                "transport_model": model_transport_id(effective_model) or effective_model,
                "source": "server-model-management-default",
            },
            "reasoning_effort": "default",
            "probe_policy": state.probe_policy,
            "_chat2api_server_routing_model": "default",
        }

        def worker_dispatch_model_context():
            return model_target_context(
                effective_model, needs_multimodal=bool(attachments),
                requested_model=body.model, server_default_mapping=True,
                web_chat_request=bool(
                    request.url.path == "/api/user/chat/completions"
                    or request.scope.get("chat2api_mode1_web_chat") is True
                    or request.scope.get("chat2api_plugin_execution") is True
                ),
            )

        try:
            if web_chat_cancel_signal is not None:
                async with app.state.web_chat_cancel_lock:
                    if web_chat_cancel_signal.requested.is_set():
                        raise WebChatAdmissionCancelled()
                    guard = request.scope.get("chat2api_plugin_dispatch_allowed")
                    if guard is not None and not await guard():
                        raise WebChatAdmissionCancelled()
                    await record_request_running(
                        state,
                        body.model,
                        prompt,
                        principal,
                        stream=body.stream,
                        prompt_mode=body.prompt_mode,
                        response_id=response_id,
                        request_type=request_type,
                        attachments_count=len(attachments),
                        input_file_ids=[str(item["file_id"]) for item in attachments],
                    )
                    await asyncio.to_thread(
                        authorize_wallet_dispatch, app, request_id, principal,
                    )
                    if guard is not None and not await guard():
                        raise WebChatAdmissionCancelled()
                    with worker_dispatch_model_context():
                        await chat_request_service.dispatch(
                            client_id,
                            request_id=request_id,
                            prompt=prompt,
                            attachments=attachments,
                            options=dispatch_options,
                        )
                    state.diagnostics["request_admission_stage"] = "dispatched"
                    web_chat_cancel_signal.finalized.set()
                    app.state.web_chat_cancel_events.pop(request_id, None)
            else:
                await record_request_running(
                    state,
                    body.model,
                    prompt,
                    principal,
                    stream=body.stream,
                    prompt_mode=body.prompt_mode,
                    response_id=response_id,
                    request_type=request_type,
                    attachments_count=len(attachments),
                    input_file_ids=[str(item["file_id"]) for item in attachments],
                )
                await asyncio.to_thread(
                    authorize_wallet_dispatch, app, request_id, principal,
                )
                # The v13 send decorator reads the request-scoped target. Keep
                # the server-selected model (including page-default fallback)
                # consistent in both context and the dispatch payload.
                with worker_dispatch_model_context():
                    await chat_request_service.dispatch(
                        client_id,
                        request_id=request_id,
                        prompt=prompt,
                        attachments=attachments,
                        options=dispatch_options,
                    )
        except WebChatAdmissionCancelled:
            state.diagnostics["request_admission_stage"] = "cancelled-before-worker-dispatch"
            try:
                await broker.publish(request_id, {
                    "type": "chat.cancelled",
                    "request_id": request_id,
                    "reason": "Web Chat cancelled before Worker dispatch",
                })
                await record_request(
                    state, body.model, prompt, "cancelled", principal,
                    stream=body.stream, prompt_mode=body.prompt_mode,
                    response_id=response_id, error="Web Chat request cancelled before Worker dispatch",
                    request_type=request_type, attachments_count=len(attachments),
                )
            finally:
                registry.busy_clients.discard(client_id)
                release_admission_holds("web_chat_cancelled_before_worker_dispatch")
                await broker.release(request_id, expected_state=state)
                web_chat_cancel_signal.finalized.set()
                app.state.web_chat_cancel_events.pop(request_id, None)
            raise HTTPException(status_code=409, detail="Request cancelled before Worker dispatch")
        except Exception as error:
            if (request.scope.get("chat2api_mode1_web_chat") is True
                    and not (web_chat_cancel_signal is not None and web_chat_cancel_signal.requested.is_set())):
                fallback = await web_chat_fallback_response(
                    request_id=request_id, response_id=response_id, requested_model=body.model,
                    prompt=prompt, principal=principal, stream=body.stream, prompt_mode=body.prompt_mode,
                    started_mono=request_started, error=str(error),
                    failure_kind="worker_dispatch_failed", request_type=request_type,
                    attachments_count=len(attachments), state=state,
                )
                registry.busy_clients.discard(client_id)
                if web_chat_cancel_signal is not None:
                    web_chat_cancel_signal.finalized.set()
                    app.state.web_chat_cancel_events.pop(request_id, None)
                await broker.release(request_id)
                return fallback
            state.completed_mono = time.perf_counter()
            await record_request(state, body.model, prompt, "error", principal, stream=body.stream,
                                 prompt_mode=body.prompt_mode, response_id=response_id, error=str(error),
                                 request_type=request_type, attachments_count=len(attachments))
            registry.busy_clients.discard(client_id)
            if web_chat_cancel_signal is not None:
                web_chat_cancel_signal.finalized.set()
                app.state.web_chat_cancel_events.pop(request_id, None)
            await broker.release(request_id)
            raise HTTPException(status_code=503, detail=str(error)) from error


        if body.stream:
            # Only this request-owned state may be correlated by the ASGI
            # observer. No model text/credentials are copied into the scope.
            request.scope["chat2api_sse_request_id"] = request_id
            request.scope["chat2api_sse_broker_state"] = state
            return StreamingResponse(
                stream_request(request, state, response_id, body.model, timeout_seconds, prompt, principal,
                               body.prompt_mode, len(attachments), automatic_media_extension, long_text_requested),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                         **({"X-Chat2API-Routed-Model": effective_model} if effective_model != body.model else {})},
            )

        detached_nonstream = False
        try:
            # Shield the same broker Future rather than cancelling it at 300s.
            # Only request-v6 emits a terminal; correlated media handoff may
            # extend a default deadline but cannot override an explicit timeout.
            started_at = asyncio.get_running_loop().time()
            while True:
                terminal_type = str(state.terminal_event_type or "")
                if terminal_type in {"chat.error", "chat.cancelled"}:
                    terminal_diagnostics = state.diagnostics if isinstance(state.diagnostics, dict) else {}
                    terminal_message = str(
                        terminal_diagnostics.get("worker_terminal_error_message")
                        or terminal_diagnostics.get("worker_terminal_error_code")
                        or f"Worker terminal: {terminal_type}"
                    )[:500]
                    # A Broker-accepted terminal must not wait for a missed Future wake-up.
                    await state.wait_until_resumed()
                    raise RuntimeError(terminal_message)
                remaining = chat_deadline_remaining(
                    state, started_at, timeout_seconds, automatic_media_extension, long_text_requested,
                )
                if remaining <= 0:
                    raise asyncio.TimeoutError
                try:
                    text = await asyncio.wait_for(
                        asyncio.shield(state.final_future), timeout=min(1.0, remaining),
                    )
                    break
                except asyncio.TimeoutError:
                    continue
                except Exception:
                    await state.wait_until_resumed()
                    raise
            # Non-streaming callers also honor the operator delivery gate if
            # the Worker completed while this request was paused.
            await state.wait_until_resumed()
            # The real image bytes must be on chat2api storage before the API
            # exposes any image URI; the historical data URI is never logged.
            try:
                text, archived_media, archived_files = await archive_verified_terminal(
                    state, text, principal.key_id, request_id,
                    media_base_for_request(request),
                )
            except ValueError as error:
                raise RuntimeError(str(error)) from error
            # The transport returns the assistant's completed text unchanged.
            # Prompt-language formatting requirements are not HTTP transport
            # failures; explicit structured-output contracts belong to the API
            # request schema (and may be validated by an opt-in consumer).
            usage, token_meta = await record_request(
                state, body.model, prompt, "completed", principal, stream=False, prompt_mode=body.prompt_mode,
                response_id=response_id, final_text=text, request_type=request_type,
                attachments_count=len(attachments), media_items=archived_media,
                    file_items=archived_files,
            )
            meta = chat2api_meta(state, token_meta, principal)
            if native_content.get(request_id, principal.key_id) and (
                        native_snapshot_finality(
                            {"status": "completed", "diagnostics": state.diagnostics},
                            native_content.get(request_id, principal.key_id),
                        ) == "verified-final"
                    ):
                meta["native_content"] = {
                    "version": 1,
                    "url": f"/v1/native-content/{request_id}",
                    "events_url": f"/v1/native-content/{request_id}/events",
                }
            if archived_media:
                meta['media_files'] = archived_media
            if archived_files:
                meta['generated_files'] = archived_files
            if archived_media or archived_files:
                meta['content_blocks'] = rich_content_manifest(text, archived_media, archived_files)
        except asyncio.CancelledError:
            # The HTTP task is gone, not the Worker request. Never release the
            # Broker lease here: otherwise the real completion will be dropped
            # and Request History will remain running forever. Reuse exactly
            # the detached SSE supervisor and existing Broker terminal owner.
            state.diagnostics["api_delivery_state"] = "disconnected"
            state.diagnostics["api_nonstream_close_cause"] = "asgi-task-cancelled"
            state.diagnostics["server_finalization_stage"] = (
                "awaiting-broker-terminal-after-http-disconnect"
            )

            async def persist_detached_nonstream(terminal_error: str | None) -> None:
                terminal = str(state.terminal_event_type or "")
                is_success = terminal == "chat.completed"
                status_value = "completed" if is_success else failure_status(
                    state, terminal, terminal_error or ""
                )
                error_message = None if is_success else (
                    terminal_error or "Worker terminal: " + (terminal or "missing")
                )
                final_text, archived_media, archived_files = "", [], []
                if is_success:
                    try:
                        final_text, archived_media, archived_files = await archive_verified_terminal(
                            state, state.text, principal.key_id, request_id,
                            media_base_for_request(request),
                        )
                    except Exception as exc:
                        status_value = "error"
                        error_message = str(exc)[:500]
                        state.diagnostics["detached_nonstream_archive_error"] = error_message
                await record_request(
                    state, body.model, prompt, status_value, principal, stream=False,
                    prompt_mode=body.prompt_mode, response_id=response_id,
                    final_text=final_text if status_value == "completed" else "",
                    error=error_message, request_type=request_type,
                    attachments_count=len(attachments), media_items=archived_media,
                    file_items=archived_files,
                )

            async def release_detached_nonstream() -> None:
                registry.busy_clients.discard(client_id)
                await broker.release(request_id)

            lease_remaining = max(1.0, float(browser_timeout_seconds)
                - (asyncio.get_running_loop().time() - started_at))
            task = asyncio.create_task(settle_detached_stream(
                state=state, broker=broker,
                finalize=persist_detached_nonstream,
                release=release_detached_nonstream,
                wait_seconds=lease_remaining + 45.0,
            ))
            app.state.detached_sse_tasks.add(task)
            def detached_nonstream_finished(done: asyncio.Task) -> None:
                app.state.detached_sse_tasks.discard(done)
                if not done.cancelled():
                    done.exception()
            task.add_done_callback(detached_nonstream_finished)
            detached_nonstream = True
            raise
        except asyncio.TimeoutError as error:
            try:
                await registry.send(client_id, {"type": "chat.cancel", "request_id": request_id})
            except Exception:
                pass
            if request.scope.get("chat2api_mode1_web_chat") is True:
                return await web_chat_fallback_response(
                    request_id=request_id, response_id=response_id, requested_model=body.model,
                    prompt=prompt, principal=principal, stream=False, prompt_mode=body.prompt_mode,
                    started_mono=request_started, error="Timed out waiting for ChatGPT",
                    failure_kind="worker_timeout", request_type=request_type,
                    attachments_count=len(attachments), state=state, partial_text=state.text,
                )
            state.completed_mono = time.perf_counter()
            await record_request(state, body.model, prompt, "error", principal, stream=False,
                                 prompt_mode=body.prompt_mode, response_id=response_id, final_text=state.text,
                                 error="Timed out waiting for ChatGPT", request_type=request_type,
                                 attachments_count=len(attachments))
            raise HTTPException(status_code=504, detail="Timed out waiting for ChatGPT") from error
        except RuntimeError as error:
            message = str(error)
            if request.scope.get("chat2api_plugin_execution") is True:
                try:
                    from .web_chat_plugin_recovery_v1 import _verified_live_mode2_planner_candidate
                    recovered_planner = await _verified_live_mode2_planner_candidate(
                        app, state, request_id, principal.key_id,
                    )
                except Exception as recovery_error:
                    logger.warning(
                        "Mode 2 planner native DOM recovery check failed: request_id=%s error_type=%s",
                        request_id, type(recovery_error).__name__,
                    )
                    recovered_planner = None
                if recovered_planner is not None:
                    state.diagnostics.update({
                        "mode2_planner_native_dom_abort_recovered": True,
                        "mode2_planner_native_dom_recovery_source": "broker-accepted-chat-error+request-owned-native-dom",
                        "mode2_planner_native_dom_recovery_chars": len(recovered_planner),
                        "mode2_planner_original_worker_terminal_event": "chat.error",
                    })
                    try:
                        usage, token_meta = await record_request(
                            state, body.model, prompt, "completed", principal,
                            stream=False, prompt_mode=body.prompt_mode,
                            response_id=response_id, final_text=recovered_planner,
                            request_type=request_type, attachments_count=len(attachments),
                        )
                        meta = chat2api_meta(state, token_meta, principal)
                        logger.warning(
                            "Recovered Mode 2 planner JSON from committed native DOM after Worker AbortError: request_id=%s chars=%s",
                            request_id, len(recovered_planner),
                        )
                        return JSONResponse({
                            "id": response_id, "object": "chat.completion",
                            "created": int(time.time()), "model": body.model,
                            "choices": [{
                                "index": 0,
                                "message": {"role": "assistant", "content": recovered_planner},
                                "finish_reason": "stop",
                            }],
                            "usage": usage, "chat2api": meta,
                        })
                    except Exception as recovery_error:
                        logger.warning(
                            "Mode 2 planner native DOM recovery could not be finalized: request_id=%s error_type=%s",
                            request_id, type(recovery_error).__name__,
                        )
            if request.scope.get("chat2api_mode1_web_chat") is True:
                return await web_chat_fallback_response(
                    request_id=request_id, response_id=response_id, requested_model=body.model,
                    prompt=prompt, principal=principal, stream=False, prompt_mode=body.prompt_mode,
                    started_mono=request_started, error=message,
                    failure_kind="worker_failed", request_type=request_type,
                    attachments_count=len(attachments), state=state, partial_text=state.text,
                )
            state.completed_mono = time.perf_counter()
            await record_request(state, body.model, prompt, failure_status(state, message=message), principal, stream=False,
                                 prompt_mode=body.prompt_mode, response_id=response_id, final_text=state.text,
                                 error=message, request_type=request_type, attachments_count=len(attachments))
            raise HTTPException(status_code=502, detail=message) from error
        except Exception as error:
            message = str(error)[:500]
            existing = telemetry.get(request_id) or {}
            completed_text = locals().get("text")
            if existing.get("status") == "completed" and isinstance(completed_text, str):
                return JSONResponse({
                    "id": response_id, "object": "chat.completion",
                    "created": int(time.time()), "model": body.model,
                    "choices": [{
                        "index": 0,
                        "message": {"role": "assistant", "content": completed_text},
                        "finish_reason": "stop",
                    }],
                    "usage": locals().get("usage") or {},
                })
            if request.scope.get("chat2api_mode1_web_chat") is True:
                logger.exception(
                    "Web Chat non-stream Worker request failed request_id=%s exception_kind=%s",
                    request_id, type(error).__name__,
                )
                return await web_chat_fallback_response(
                    request_id=request_id, response_id=response_id, requested_model=body.model,
                    prompt=prompt, principal=principal, stream=False, prompt_mode=body.prompt_mode,
                    started_mono=request_started, error=type(error).__name__,
                    failure_kind="worker_failed", request_type=request_type,
                    attachments_count=len(attachments), state=state, partial_text=state.text,
                )
            state.completed_mono = time.perf_counter()
            await record_request(
                state, body.model, prompt, failure_status(state, message=message), principal,
                stream=False, prompt_mode=body.prompt_mode, response_id=response_id,
                final_text=state.text, error=message, request_type=request_type,
                attachments_count=len(attachments),
            )
            raise HTTPException(status_code=502, detail=message) from error
        finally:
            if not detached_nonstream:
                registry.busy_clients.discard(client_id)
                await broker.release(request_id)

        return JSONResponse(
            {"id": response_id, "object": "chat.completion", "created": int(time.time()), "model": body.model,
             "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
             "usage": usage, "chat2api": meta},
            headers={"X-Chat2API-Routed-Model": effective_model} if effective_model != body.model else None,
        )

    # The Mode 1 Web Chat adapter is a dedicated user-session + managed-Key
    # ingress. It reuses the exact shared Chat Completions admission/Worker
    # handler above, but does not expose or call the OpenAI-compatible /v1 route.
    app.state.chat_completions_adapter = chat_completions

    # Web Chat uses the HttpOnly account session and a server-managed shared
    # API Key. The per-user key ID header is an ownership namespace only; it is
    # validated against the logged-in account and is never an auth credential.
    @app.post("/api/user/chat/completions")
    async def mode1_user_chat_completions(
        body: ChatCompletionRequest,
        request: Request,
        x_chat2api_request_id: str | None = Header(default=None),
        x_chat2api_user_key_id: str | None = Header(default=None, alias="X-Chat2API-User-Key-ID"),
    ) -> Response:
        if not same_origin_admin_request(request):
            raise HTTPException(
                status_code=403, detail="Same-origin request required",
                headers={"Cache-Control": "private, no-store", "Vary": "Cookie"},
            )
        from .web_chat_identity_v1 import resolve_web_chat_principal, web_chat_model_decision

        user, principal = await resolve_web_chat_principal(request, x_chat2api_user_key_id)
        # Web Chat is a text/vision conversation surface. A stale browser or
        # imported conversation may still submit a special image/Voice route;
        # fail before Worker admission/quota instead of executing the wrong
        # model or hiding the model mismatch in backend routing logs.
        if str(body.model or "").strip().lower() in {
            "gpt-image", "gpt-live", "gpt-live-mini", "chatgpt-web",
        }:
            raise HTTPException(
                status_code=422,
                detail="Web Chat 文本聊天不支持该模型，请刷新页面以重新同步可用文本模型",
                headers={"Cache-Control": "private, no-store", "Vary": "Cookie"},
            )
        decision = web_chat_model_decision(request.app, principal, body.model)
        if decision.get("allowed") is not True:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "model_not_entitled",
                    "message": "当前账户或服务端统一 API Key 不允许使用该模型，请刷新模型目录",
                    "reason": decision.get("reason"),
                    "model": decision.get("model"),
                },
                headers={"Cache-Control": "private, no-store", "Vary": "Cookie"},
            )
        request.scope["chat2api_mode1_web_chat"] = True
        request.scope["chat2api_web_chat_user_id"] = str(user["user_id"])
        adapter = request.app.state.chat_completions_adapter
        from .telemetry import request_execution_mode_context
        mode_token = request_execution_mode_context.set("mode1")
        try:
            response = await adapter(body, request, None, x_chat2api_request_id, principal)
        finally:
            request_execution_mode_context.reset(mode_token)
        if isinstance(response, Response):
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["Vary"] = "Cookie"
        return response

    @app.post("/v1/images/generations")
    async def image_generations(
        body: ImageGenerationRequest,
        request: Request,
        x_chat2api_client: str | None = Header(default=None),
        x_chat2api_request_id: str | None = Header(default=None),
        principal: ApiPrincipal = Depends(require_api_key),
    ) -> dict[str, object]:
        require_scope(principal, "images")
        request_id = accepted_request_id(x_chat2api_request_id, "imgreq_")
        if telemetry.get(request_id):
            raise HTTPException(
                status_code=409,
                detail={"code": "request_id_conflict", "message": "Duplicate request_id"},
            )
        attachments = attachment_specs(
            [item.file_id for item in body.attachments], principal, request_id=request_id,
        )
        response_id = "img_" + uuid.uuid4().hex
        started = time.perf_counter()
        client_id = resolve_client_now(body.client_id or x_chat2api_client)
        if telemetry.get(request_id):
            raise HTTPException(
                status_code=409,
                detail={"code": "request_id_conflict", "message": "request_id already exists"},
            )
        try:
            state = await broker.create(request_id, client_id)
        except RuntimeError as error:
            reason = str(error).casefold()
            if (
                "worker_capacity_queue_timeout" in reason
                or "selected extension went offline while waiting in the canonical api queue" in reason
            ):
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "worker_unavailable",
                        "message": "Worker capacity is temporarily unavailable; retry shortly.",
                    },
                    headers={"Retry-After": "2"},
                ) from error
            raise HTTPException(status_code=409, detail=str(error)) from error

        quota_reservation = None
        try:
            quota_reservation = await reserve_image_generation_quota(
                app, request_id, principal, body.prompt, body.n,
                model_id="gpt-image",
            )
        except HTTPException as quota_error:
            state.completed_mono = time.perf_counter()
            if not is_request_id_conflict(quota_error):
                try:
                    await telemetry.upsert({
                        "request_id": request_id, "response_id": response_id, "client_id": client_id,
                        "api_key_id": principal.key_id, "api_key_name": principal.name, "auth_kind": principal.kind,
                        "requested_model": "gpt-image", "request_type": "image_generation",
                        "attachments_count": len(attachments), "stream": False, "prompt_mode": "image",
                        "prompt_chars": len(body.prompt), "completion_chars": 0, "status": "error",
                        "usage": {}, "timings": state.timings(),
                        "diagnostics": {"quota_reservation_v1": {
                            "state": "rejected", "http_status": quota_error.status_code,
                            "estimate_policy": "prompt_tokens_plus_4096_per_image_admission_floor_v1",
                        }},
                        "error": str(quota_error.detail),
                    }, create_only=True)
                except DuplicateRequestIdentity:
                    # A concurrent request won this identity. Never replace
                    # its history with the losing admission's quota error.
                    pass
                except Exception as telemetry_error:
                    logger.warning(
                        "Image quota rejection could not be persisted request_id=%s error_type=%s",
                        request_id, type(telemetry_error).__name__,
                    )
            try:
                await broker.release(request_id)
            except Exception as release_error:
                logger.warning(
                    "Image quota rejection broker release failed request_id=%s error_type=%s",
                    request_id, type(release_error).__name__,
                )
            raise

        quota_diagnostics = {}
        if quota_reservation:
            quota_diagnostics = {"quota_reservation_v1": {
                "state": "reserved",
                "reserved_tokens": int(quota_reservation.get("reserved_tokens") or 0),
                "estimate_policy": "prompt_tokens_plus_4096_per_image_admission_floor_v1",
                "provider_usage_verified": False,
            }}

        def image_diagnostics() -> dict[str, Any]:
            return {**dict(state.diagnostics), **quota_diagnostics}

        registry.busy_clients.add(client_id)
        state.probe_policy = probe_policy(client_id)
        timeout_seconds = body.timeout or max(config.request_timeout_seconds, 300)
        try:
            await telemetry.upsert(
                {
                    "request_id": request_id, "response_id": response_id, "client_id": client_id,
                    "api_key_id": principal.key_id, "api_key_name": principal.name, "auth_kind": principal.kind,
                    "requested_model": "gpt-image", "request_type": "image_generation",
                    "attachments_count": len(attachments),
                    "input_file_ids": [str(item["file_id"]) for item in attachments],
                    "stream": False, "prompt_mode": "image",
                    "prompt_chars": len(body.prompt), "completion_chars": 0, "status": "running",
                    "usage": {}, "timings": state.timings(), "diagnostics": image_diagnostics(), "error": None,
                },
                create_only=True,
            )
            await asyncio.to_thread(
                authorize_wallet_dispatch, app, request_id, principal,
            )
            await registry.send(
                client_id,
                {
                    "type": "image.request",
                    "request_id": request_id,
                    "prompt": body.prompt,
                    "attachments": attachments,
                    "options": {"model": "gpt-image", "size": body.size, "timeout_seconds": timeout_seconds,
                                "probe_policy": state.probe_policy},
                },
            )
            started_at = asyncio.get_running_loop().time()
            completed: dict[str, Any] | None = None
            while state.active_elapsed_seconds(started_at) < timeout_seconds:
                remaining = timeout_seconds - state.active_elapsed_seconds(started_at)
                try:
                    event = await state.next_event(timeout=min(1.0, remaining))
                except asyncio.TimeoutError:
                    continue
                kind = event.get("type")
                if kind == "image.completed":
                    completed = event
                    break
                if kind in {"image.error", "image.cancelled"}:
                    raise RuntimeError(str(event.get("error") or event.get("reason") or "Image generation failed"))
            if not completed:
                raise asyncio.TimeoutError
            images = completed.get("images") if isinstance(completed.get("images"), list) else []
            if not images:
                raise RuntimeError("ChatGPT Images finished without a captured image")
            output: list[dict[str, object]] = []
            for image in images[:1]:
                if body.response_format == "b64_json":
                    if image.get("b64_json"):
                        output.append({"b64_json": image["b64_json"]})
                    elif image.get("url"):
                        output.append({"url": image["url"]})
                else:
                    if image.get("url"):
                        output.append({"url": image["url"]})
                    elif image.get("b64_json"):
                        mime = image.get("mime_type") or "image/png"
                        output.append({"url": f"data:{mime};base64,{image['b64_json']}"})
            # Store actual generated image bytes separately from the JSONL
            # request history. Never persist a base64 image or guessed /mnt/data
            # path in response_text; a protected admin endpoint serves previews.
            archived_media: list[dict[str, object]] = []
            for image in images[:1]:
                encoded = image.get("b64_json")
                mime = str(image.get("mime_type") or "image/png").lower()
                if not isinstance(encoded, str) or mime not in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
                    continue
                try:
                    media_item = await file_store.create(
                        filename=f"generated-{request_id}.png" if mime == "image/png" else f"generated-{request_id}.{mime.split('/')[-1]}",
                        data_base64=encoded, mime_type=mime,
                        owner_key_id=principal.key_id, purpose="generated-output",
                    )
                    archived_media.append({"file_id": media_item.file_id, "mime_type": mime, "bytes": media_item.size})
                except (ValueError, OSError) as error:
                    logger.warning("Could not archive generated media request=%s reason=%s", request_id, type(error).__name__)
            # Keep the legacy admin FileStore previews while routing client
            # downloads through the newly configurable archive provider.
            owned_media = []
            for image in images[:1]:
                encoded = image.get("b64_json")
                mime = str(image.get("mime_type") or "image/png").lower()
                if not isinstance(encoded, str):
                    if body.response_format != "b64_json":
                        raise RuntimeError("Image result has no bytes for chat2api-owned URL")
                    continue
                try:
                    raster = base64.b64decode(encoded, validate=True)
                    row = await asyncio.to_thread(media_archive.store_image, raster, mime, principal.key_id, request_id)
                except (ValueError, OSError) as error:
                    if body.response_format == "b64_json":
                        # Preserve the explicit OpenAI Base64 response contract,
                        # even if an auxiliary archive does not accept the asset.
                        # URL mode must never fall back to an upstream address.
                        logger.warning("Optional gpt-image archive skipped request=%s: %s", request_id, type(error).__name__)
                        continue
                    raise RuntimeError("Unable to archive generated image") from error
                origin = media_archive._config().get("public_base_url") or media_base_for_request(request)
                owned_url = f"{origin}/api/media/{row['id']}/{row['token']}"
                owned_media.append({"id": row["id"], "url": owned_url,
                                    "thumbnail_url": owned_url + "/thumbnail",
                                    "bytes": row["bytes"], "mime_type": mime,
                                    "backend": row["backend"]})
            if body.response_format == "url":
                output = [{"url": item["url"]} for item in owned_media]
            state.completed_mono = state.completed_mono or time.perf_counter()
            usage, token_meta = standard_usage(body.prompt, "")
            await telemetry.upsert(
                {
                    "response_media": [dict(legacy, **{"owned_url": owned_media[i]["url"],
                        "owned_thumbnail_url": owned_media[i]["thumbnail_url"]})
                        for i, legacy in enumerate(archived_media) if i < len(owned_media)],
                    "response_media_count": len(output),
                    "response_text": "已生成图片（在查看对话中预览）" if archived_media else "图片接口返回结果，但没有可归档的图片字节",
                    "response_text_available": bool(archived_media),
                    "request_id": request_id, "response_id": response_id, "client_id": client_id,
                    "api_key_id": principal.key_id, "api_key_name": principal.name, "auth_kind": principal.kind,
                    "requested_model": "gpt-image", "request_type": "image_generation",
                    "attachments_count": len(attachments), "stream": False, "prompt_mode": "image",
                    "prompt_chars": len(body.prompt), "completion_chars": 0, "status": "completed",
                    "usage": {**usage, **token_meta}, "timings": state.timings(),
                    "diagnostics": image_diagnostics(), "error": None,
                },
            )
            # The standalone Images API already archived verified bytes.
            # Reuse those exact records; do not capture or upload images twice.
            if owned_media:
                try:
                    native_content.publish(request_id, principal.key_id, {
                        "version": 1, "revision": 1,
                        "root": {"tag": "div", "style": {
                            "display": "flex", "flexWrap": "wrap", "gap": "8px",
                        }, "children": [
                            {"tag": "img", "media_index": index}
                            for index in range(min(40, len(owned_media)))
                        ]},
                    })
                    native_content.persist(request_id, principal.key_id)
                except (ValueError, TypeError):
                    pass
            return {
                "created": int(time.time()),
                "model": "gpt-image",
                "data": output,
                "usage": usage,
                "chat2api": {
                    "request_id": request_id,
                    "client_id": client_id,
                    "timings": state.timings(),
                    "diagnostics": image_diagnostics(),
                    "token_usage": token_meta,
                    "media_files": archived_media,
                    "owned_media": owned_media,
                    **({"native_content": {
                        "version": 1,
                        "url": f"/v1/native-content/{request_id}",
                        "events_url": f"/v1/native-content/{request_id}/events",
                    }} if owned_media else {}),
                },
            }
        except DuplicateRequestIdentity as error:
            state.completed_mono = time.perf_counter()
            if quota_reservation:
                try:
                    app.state.quota_reservations.release(request_id, principal.key_id)
                except Exception as release_error:
                    logger.warning(
                        "Image quota release after duplicate request ID failed request_id=%s error_type=%s",
                        request_id, type(release_error).__name__,
                    )
            accounts = getattr(app.state, "user_accounts", None)
            billing = getattr(app.state, "user_billing", None)
            try:
                owner = accounts.owner_for_key(principal.key_id) if accounts is not None else None
                if owner and billing is not None:
                    billing.release_reservation(
                        request_id, str(owner), reason="request_admission_projection_conflict",
                    )
            except Exception as release_error:
                logger.warning(
                    "Image wallet hold cleanup after duplicate request ID failed request_id=%s error_type=%s",
                    request_id, type(release_error).__name__,
                )
            raise HTTPException(
                status_code=409,
                detail={"code": "request_id_conflict", "message": "request_id already exists"},
            ) from error
        except asyncio.TimeoutError as error:
            state.completed_mono = time.perf_counter()
            await telemetry.upsert(
                {"request_id": request_id, "response_id": response_id, "client_id": client_id,
                 "api_key_id": principal.key_id, "api_key_name": principal.name, "auth_kind": principal.kind,
                 "requested_model": "gpt-image", "request_type": "image_generation",
                 "attachments_count": len(attachments), "stream": False, "prompt_mode": "image",
                 "prompt_chars": len(body.prompt), "completion_chars": 0, "status": "error",
                 "usage": {}, "timings": state.timings(), "diagnostics": image_diagnostics(),
                 "error": "Timed out waiting for ChatGPT Images"}
            )
            raise HTTPException(status_code=504, detail="Timed out waiting for ChatGPT Images") from error
        except RuntimeError as error:
            state.completed_mono = state.completed_mono or time.perf_counter()
            await telemetry.upsert(
                {"request_id": request_id, "response_id": response_id, "client_id": client_id,
                 "api_key_id": principal.key_id, "api_key_name": principal.name, "auth_kind": principal.kind,
                 "requested_model": "gpt-image", "request_type": "image_generation",
                 "attachments_count": len(attachments), "stream": False, "prompt_mode": "image",
                 "prompt_chars": len(body.prompt), "completion_chars": 0,
                 "status": failure_status(state, message=str(error)),
                 "usage": {}, "timings": state.timings(), "diagnostics": image_diagnostics(), "error": str(error)}
            )
            raise HTTPException(status_code=502, detail=str(error)) from error
        except Exception as error:
            current = telemetry.get(request_id)
            current_status = str((current or {}).get("status") or "")
            if current_status not in {"completed", "error", "cancelled", "stalled", "failed", "timeout"}:
                state.completed_mono = state.completed_mono or time.perf_counter()
                try:
                    await telemetry.upsert({
                        "request_id": request_id, "response_id": response_id, "client_id": client_id,
                        "api_key_id": principal.key_id, "api_key_name": principal.name, "auth_kind": principal.kind,
                        "requested_model": "gpt-image", "request_type": "image_generation",
                        "attachments_count": len(attachments), "stream": False, "prompt_mode": "image",
                        "prompt_chars": len(body.prompt), "completion_chars": 0, "status": "error",
                        "usage": {}, "timings": state.timings(), "diagnostics": image_diagnostics(),
                        "error": type(error).__name__,
                    })
                except Exception as telemetry_error:
                    logger.warning(
                        "Image request failure telemetry could not be persisted request_id=%s error_type=%s",
                        request_id, type(telemetry_error).__name__,
                    )
            raise
        finally:
            registry.busy_clients.discard(client_id)
            if quota_reservation:
                current = telemetry.get(request_id)
                if str((current or {}).get("status") or "") != "completed":
                    try:
                        app.state.quota_reservations.release(request_id, principal.key_id)
                    except Exception as release_error:
                        logger.warning(
                            "Image quota reservation cleanup deferred request_id=%s error_type=%s",
                            request_id, type(release_error).__name__,
                        )
                    accounts = getattr(app.state, "user_accounts", None)
                    billing = getattr(app.state, "user_billing", None)
                    try:
                        owner = accounts.owner_for_key(principal.key_id) if accounts is not None else None
                        if owner and billing is not None:
                            billing.release_reservation(
                                request_id, str(owner), reason="image_request_not_completed",
                            )
                    except Exception as release_error:
                        logger.warning(
                            "Image wallet reservation cleanup deferred request_id=%s error_type=%s",
                            request_id, type(release_error).__name__,
                        )
            await broker.release(request_id)

    # Both Images and Responses image_generation use this exact Worker/Broker
    # lifecycle. The Responses adapter only translates the result protocol.
    app.state.image_generation_executor = image_generations

    @app.get("/api/admin/requests/{request_id}/media/{file_id}", dependencies=[Depends(require_admin_key)])
    async def admin_request_media(request_id: str, file_id: str) -> Response:
        """Serve an archived image only when it belongs to the requested row."""
        row = await asyncio.to_thread(telemetry.get_archived, request_id)
        media = (row or {}).get("response_media")
        if not isinstance(media, list) or not any(
            isinstance(item, dict) and item.get("file_id") == file_id for item in media
        ):
            raise HTTPException(status_code=404, detail="No archived image for this request")
        item = file_store.get(file_id)
        if not item or str(item.owner_key_id) != str(row.get("api_key_id") or ""):
            raise HTTPException(status_code=404, detail="Archived image is no longer available")
        if item.purpose != "generated-output" or item.mime_type not in {
            "image/png", "image/jpeg", "image/webp", "image/gif"
        }:
            raise HTTPException(status_code=404, detail="Invalid request media")
        try:
            item, payload = file_store.read(file_id)
        except FileIntegrityError as error:
            raise HTTPException(status_code=503, detail="Archived image integrity check failed") from error
        except (KeyError, FileNotFoundError) as error:
            raise HTTPException(status_code=404, detail="Archived image is no longer available") from error
        except OSError as error:
            raise HTTPException(status_code=503, detail="Archived image storage is temporarily unavailable") from error
        return Response(
            content=payload, media_type=item.mime_type,
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )

    @app.websocket("/ws/extensions/{client_id}")
    async def extension_socket(websocket: WebSocket, client_id: str, token: str = Query(default="")) -> None:
        if not await registry.authenticate(client_id, token):
            client = registry.clients.get(client_id)
            if client is None:
                reason = "unknown_client"
            elif not client.connection_enabled:
                reason = "connection_disabled"
            elif not registry.worker_admin_enabled(client_id):
                reason = "worker_disabled"
            else:
                reason = "invalid_token"
            logger.warning(
                "Extension WebSocket authentication rejected client_id=%s reason=%s",
                client_id, reason,
            )
            await websocket.close(code=4401, reason="Invalid extension credentials")
            return
        guard = registry.socket_guards.setdefault(client_id, WorkerSocketGuard())
        if not guard.admit(client_id):
            await websocket.close(code=1013, reason="Worker reconnect rate limited")
            return
        await websocket.accept()
        # Authentication may change while the ASGI handshake is pending.
        if not await registry.authenticate(client_id, token):
            await websocket.close(code=4401, reason="Invalid extension credentials")
            return
        started = time.monotonic()
        close_code = "error"
        socket_runtime_epoch = ""  # bound to this socket, not shared metadata
        try:
            await registry.attach(client_id, websocket)
            if registry.sockets.get(client_id) is not websocket:
                close_code = "replaced"
                return
            # A replacement socket does not inherit a Voice lease automatically.
            # It only opens a short resume window; the page-owned Content Script
            # must subsequently prove the exact still-live request/session pair.
            for voice_state in list(broker.requests.values()):
                if (
                    voice_state.client_id == client_id
                    and voice_state.diagnostics.get("voice_session_id")
                    and voice_state.terminal_event_type is None
                    and voice_state.completed_mono is None
                    and voice_state.dispatch_socket is not None
                    and voice_state.dispatch_socket is not websocket
                ):
                    if voice_state.diagnostics.get("voice_worker_disconnected") is not True:
                        voice_state.diagnostics["voice_worker_disconnected"] = True
                        voice_state.diagnostics["voice_worker_disconnected_at"] = time.time()
                        voice_state.diagnostics["voice_worker_resume_deadline_mono"] = (
                            time.monotonic() + VOICE_WORKER_RESUME_GRACE_SECONDS
                        )
                        voice_state.voice_worker_reconnected.clear()
            # Per-socket generation guard: Worker settings are server-authoritative and
            # are pushed exactly once after this connection advertises control readiness.
            # The browser persistent pool remains the sole physical-window authority.
            window_target_synced = False
            authorization_recovery_started = False
            await websocket.send_json({
                "type": "server.hello",
                "client_id": client_id,
                "version": APP_VERSION,
                "capabilities": ["worker_event_ack_v1"],
            })
            while True:
                message = await websocket.receive_json()
                message_type = message.get("type")
                metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else None
                if message_type == "extension.hello" and metadata:
                    socket_runtime_epoch = str(metadata.get("transport_runtime_epoch") or "")
                if not await registry.touch(client_id, metadata, websocket=websocket):
                    # This connection was replaced while it was still draining.
                    # Ignore every message from the stale socket.
                    close_code = "replaced"
                    break
                if message_type in {"heartbeat", "extension.hello", "extension.status"}:
                    # A controller WebSocket reconnect is the durable recovery
                    # trigger for pending Linux Worker authorizations. Do not
                    # depend on an administrator page polling /api/admin/linux-devices
                    # after a server restart; prepare() coalesces provisioning
                    # and schedules it outside this receive loop.
                    if message_type in {"extension.hello", "extension.status"} and not authorization_recovery_started:
                        authorization = getattr(app.state, "worker_authorizations", None)
                        prepare_authorization = getattr(authorization, "prepare", None)
                        if callable(prepare_authorization):
                            try:
                                await prepare_authorization(probe_worker_id(client_id))
                                authorization_recovery_started = True
                            except Exception:
                                logger.exception("Failed to resume pending Worker authorization on reconnect: %s", client_id)
                    if message_type in {"extension.hello", "extension.status"} and not window_target_synced:
                        window_runtime = getattr(app.state, "worker_window_limits", {})
                        sync_online = window_runtime.get("sync_online") if isinstance(window_runtime, dict) else None
                        if callable(sync_online):
                            try:
                                sync_result = await sync_online(client_id)
                                window_target_synced = bool(sync_result.get("sent"))
                            except Exception:
                                logger.exception("Failed to sync Worker standby target on connect: %s", client_id)
                    if message_type == "heartbeat":
                        guard.heartbeat()
                        await websocket.send_json({"type": "heartbeat.ack", "ts": time.time()})
                    continue
                request_id = str(message.get("request_id") or "")
                if message_type == "voice.session.resume":
                    session_id = str(message.get("session_id") or "")
                    accepted = await broker.resume_voice_worker_request(
                        request_id,
                        client_id=client_id,
                        session_id=session_id,
                        websocket=websocket,
                        current_socket=registry.sockets.get(client_id),
                        current_socket_check=lambda: registry.sockets.get(client_id) is websocket,
                    )
                    await websocket.send_json({
                        "type": "voice.session.resume.ack",
                        "request_id": request_id[:140],
                        "session_id": session_id[:80],
                        "accepted": bool(accepted),
                        "reason": "" if accepted else "voice-session-not-resumable",
                    })
                    continue
                if message_type in {"native.page.windows.chunk","native.page.windows.finished","native.page.windows.progress","native.page.windows.tool.updated"}:
                    # Only the authenticated extension's current WebSocket may
                    # deliver its administrator-triggered, read-only evidence.
                    # Never forward this event into the live request broker.
                    receiver=getattr(app.state,"native_page_windows_ingest",None)
                    if callable(receiver) and registry.sockets.get(client_id) is websocket:
                        await receiver(client_id,message)
                    continue
                if message_type == "chat.native.interaction.ack":
                    # The Worker ACK is correlated to a server-created action
                    # lease and the exact authenticated socket. It is not a
                    # request-v6 terminal or a generic tool event.
                    receiver = getattr(app.state, "native_interaction_ack_receiver", None)
                    if callable(receiver) and registry.sockets.get(client_id) is websocket:
                        await receiver(client_id, websocket, message)
                    continue
                if message_type == "chat.native.video.control.ack":
                    receiver = getattr(app.state, "native_video_control_ack_receiver", None)
                    if callable(receiver) and registry.sockets.get(client_id) is websocket:
                        try:
                            await receiver(client_id, websocket, message)
                        except Exception:
                            logger.exception("Native video control ACK failed client_id=%s", client_id)
                    continue
                if message_type == "chat.native.video.heartbeat":
                    receiver = getattr(app.state, "native_video_heartbeat_receiver", None)
                    if callable(receiver) and registry.sockets.get(client_id) is websocket:
                        try:
                            accepted = await receiver(client_id, websocket, message)
                            heartbeat_id = message.get("heartbeat_id")
                            if (registry.sockets.get(client_id) is websocket and isinstance(heartbeat_id, str)
                                    and re.fullmatch(r"[a-f0-9]{32}", heartbeat_id)):
                                await websocket.send_json({
                                    "type": "chat.native.video.heartbeat.ack",
                                    "request_id": request_id,
                                    "stream_id": str(message.get("stream_id") or "")[:32],
                                    "revision": message.get("revision"),
                                    "heartbeat_id": heartbeat_id,
                                    "accepted": accepted is True,
                                })
                        except Exception:
                            logger.exception("Native video heartbeat failed client_id=%s", client_id)
                    continue
                if message_type == "chat.native.video.chunk":
                    receiver = getattr(app.state, "native_video_chunk_receiver", None)
                    if callable(receiver) and registry.sockets.get(client_id) is websocket:
                        try:
                            ack = await receiver(client_id, websocket, message)
                        except Exception:
                            logger.exception("Native video frame ingestion failed client_id=%s", client_id)
                            ack = {"type":"chat.native.video.ack",
                                   "request_id":request_id,
                                   "stream_id":str(message.get("stream_id") or "")[:32],
                                   "batch_id":str(message.get("batch_id") or "")[:32],
                                   "accepted":False,"reason":"video-ingest-failed"}
                        if registry.sockets.get(client_id) is websocket:
                            await websocket.send_json(ack)
                    continue
                if message_type == "chat.file.chunk":
                    # A successful socket.send is NOT a persisted chunk ACK.
                    # The server replies to the same authenticated socket only
                    # after the bounded stage write/validation completes.
                    accepted, reason = False, "request-or-socket-not-active"
                    state = broker.requests.get(request_id)
                    if (
                        state
                        and state.owns_dispatch_socket(
                            client_id, websocket, registry.sockets.get(client_id)
                        )
                        and state.terminal_event_type is None
                        and state.completed_mono is None
                    ):
                        try:
                            await asyncio.to_thread(
                                generated_staging.ingest,
                                request_id=request_id,
                                upload_id=message.get("upload_id"),
                                owner_key_id=str((telemetry.get(request_id) or {}).get("api_key_id") or ""),
                                filename=message.get("filename"),
                                mime=message.get("mime"),
                                sequence=message.get("sequence"),
                                expected_bytes=message.get("expected_bytes"),
                                expected_sha256=message.get("expected_sha256"),
                                base64_chunk=message.get("base64_chunk"),
                                final=message.get("final"),
                            )
                            state.diagnostics["generated_chunk_upload_seen"] = True
                            accepted, reason = True, ""
                        except (ValueError, OSError) as exc:
                            # Persist only safe fixed-class evidence, never
                            # Base64 bytes or the browser's source URL.
                            reason = type(exc).__name__ + ":" + str(exc)[:90]
                            state.diagnostics["generated_chunk_failure"] = reason
                    await websocket.send_json({
                        "type": "chat.file.chunk.ack",
                        "request_id": request_id,
                        "upload_id": str(message.get("upload_id") or "")[:40],
                        "sequence": message.get("sequence"),
                        "ok": accepted,
                        "error": reason,
                    })
                    continue
                if message_type == "chat.native.dom_evidence" and request_id:
                    # A standalone authenticated read-only event: never alters
                    # request-v6 status, terminal, streaming or routing.
                    active_state=broker.requests.get(request_id)
                    row=telemetry.get(request_id) or {}
                    owner=str(row.get("api_key_id") or "")
                    if (
                        active_state
                        and active_state.owns_dispatch_socket(
                            client_id, websocket, registry.sockets.get(client_id)
                        )
                        and active_state.terminal_event_type is None
                        and active_state.completed_mono is None
                        and owner
                        and message.get("phase") == "before_terminal"
                    ):
                        try:
                            native_dom_evidence.save(request_id,owner,message.get("report"))
                        except (ValueError, TypeError, OSError):
                            logger.info("Worker native DOM evidence rejected request=%s", request_id)
                    continue
                if message_type in {"chat.native.chunk", "chat.native.snapshot"} and request_id:
                    # Sidecar-only transport ACK: a local socket.send never
                    # proves that the server authenticated, validated or
                    # published this revision. No new Broker terminal owner.
                    active_state = broker.requests.get(request_id)
                    row = telemetry.get(request_id) or {}
                    owner = str(row.get("api_key_id") or "")
                    accepted, committed = False, False
                    reason = "request-or-socket-not-active"
                    authorized = (
                        active_state is not None
                        and active_state.owns_dispatch_socket(
                            client_id, websocket, registry.sockets.get(client_id)
                        )
                        and active_state.terminal_event_type is None
                        and active_state.completed_mono is None
                        and bool(owner)
                    )
                    if authorized:
                        try:
                            if message_type == "chat.native.chunk":
                                payload = {key: message.get(key) for key in (
                                    "revision", "index", "count", "byte_length",
                                    "sha256", "data")}
                                committed = native_chunks.ingest(request_id, owner, payload)
                            else:
                                committed = native_chunks.publish_snapshot(
                                    request_id, owner, message.get("snapshot"))
                            accepted = True
                            reason = ""
                            if committed:
                                active_state.diagnostics["native_snapshot_received_revision"] = (
                                    message.get("revision") if message_type == "chat.native.chunk"
                                    else (message.get("snapshot") or {}).get("revision")
                                )
                                active_state.diagnostics["native_snapshot_server_committed"] = True
                        except (ValueError, TypeError) as error:
                            # Do not send exception details or raw DOM/media.
                            reason = "native-validation-rejected"
                            active_state.diagnostics["native_sidecar_rejection"] = type(error).__name__
                            logger.info("Native sidecar rejected request=%s kind=%s reason=%s",
                                        request_id, message_type, type(error).__name__)
                    await websocket.send_json({
                        "type": "chat.native.ack",
                        "kind": "chunk" if message_type == "chat.native.chunk" else "snapshot",
                        "request_id": request_id,
                        "revision": message.get("revision") if message_type == "chat.native.chunk"
                                    else (message.get("snapshot") or {}).get("revision")
                                         if isinstance(message.get("snapshot"), dict) else None,
                        "index": message.get("index") if message_type == "chat.native.chunk" else -1,
                        "ok": accepted,
                        "committed": bool(committed),
                        "error": reason,
                    })
                    continue
                if message_type == "probe.event" and request_id:
                    # Existing authenticated socket and broker are the sole
                    # request-to-Worker authority; probe events never reach the
                    # request terminal queue.
                    state = broker.requests.get(request_id)
                    if (
                        state
                        and state.owns_dispatch_socket(
                            client_id, websocket, registry.sockets.get(client_id)
                        )
                        and state.terminal_event_type is None
                        and state.completed_mono is None
                    ):
                        try:
                            result = await worker_probes.ingest(
                                request_id=request_id, worker_id=probe_worker_id(client_id),
                                client_id=client_id, message=message,
                                effective_policy=getattr(state, "probe_policy", None),
                                tab_id=state.diagnostics.get("tab_id"),
                                window_id=state.diagnostics.get("window_id"))
                            if result.get("accepted"):
                                state.diagnostics["probe_event_count"] = (
                                    int(state.diagnostics.get("probe_event_count") or 0)
                                    + (0 if result.get("deduplicated") else 1)
                                )
                                state.diagnostics["probe_capture_status"] = "ok"
                        except (ValueError, PermissionError) as error:
                            logger.info("Rejected Worker probe evidence request=%s reason=%s",
                                        request_id, type(error).__name__)
                    continue
                if request_id and message_type in {
                    "chat.diagnostics", "chat.started", "chat.delta", "chat.snapshot",
                    "chat.tool.call", "chat.tool.result", "chat.references", "chat.completed",
                    "chat.error", "chat.cancelled", "image.diagnostics", "image.started", "image.progress",
                    "image.completed", "image.error", "image.cancelled",
                }:
                    terminal_message = message_type in {
                        "chat.completed", "chat.error", "chat.cancelled",
                        "image.completed", "image.error", "image.cancelled",
                    }
                    worker_event_ack_id = str(message.get("worker_event_ack_id") or "")
                    voice_event_ack_id = (
                        worker_event_ack_id
                        if message.get("kind") == "voice-live"
                        and message_type in {"image.started", "image.progress", "image.diagnostics"}
                        and re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", worker_event_ack_id)
                        else ""
                    )
                    active_state = broker.requests.get(request_id)
                    recovered_row = telemetry.get(request_id) or {}
                    archived_replay = False
                    replay_diagnostics = message.get("diagnostics")
                    if (active_state is None and not recovered_row and message_type == "chat.completed"
                            and isinstance(replay_diagnostics, dict)
                            and replay_diagnostics.get("worker_transport_replayed") is True
                            and replay_diagnostics.get("worker_transport_recovery") == "transport-outbox-v47"):
                        archived_row = await asyncio.to_thread(telemetry._read_durable_restart_row, request_id)
                        active_state = broker.requests.get(request_id)
                        if (active_state is None and is_replayed_mode1_terminal(archived_row, message, client_id)
                                and archived_row.get("status") == "recovering"):
                            recovered_row = archived_row
                            archived_replay = True
                    if active_state is None and is_replayed_mode1_terminal(
                        recovered_row, message, client_id,
                    ):
                        replay_owner = str(recovered_row.get("api_key_id") or "")
                        if message_type == "chat.completed" and str(recovered_row.get("status") or "").lower() == "recovering":
                            if request_id in replay_finalizing:
                                await websocket.send_json({
                                    "type":"chat.terminal.ack","request_id":request_id,
                                    "terminal_type":message_type,"accepted":False,
                                    "reason":"terminal_finalization_retryable",
                                })
                                continue
                            replay_finalizing.add(request_id)
                            try:
                                if archived_replay:
                                    # Point lookup yielded before the replay fence.
                                    # Do not journal stale evidence if expiry or a
                                    # new Broker owner won in that interval.
                                    async with telemetry.lock:
                                        latest = await asyncio.to_thread(telemetry._read_durable_restart_row, request_id)
                                        stale_replay = latest != recovered_row or request_id in broker.requests
                                    if stale_replay:
                                        await websocket.send_json({
                                            "type": "chat.terminal.ack", "request_id": request_id,
                                            "terminal_type": message_type, "accepted": False,
                                            "reason": "terminal_finalization_retryable",
                                        })
                                        continue
                                # The journal intentionally keeps only a bounded
                                # terminal summary, never the potentially multi-MiB
                                # inline media payload. Archive the full Worker text
                                # before publishing any user-visible completion.
                                await event_journal.append_worker_event(
                                    request_id, replay_owner, message,
                                )
                                finalized = await finalize_replayed_chat_completion(
                                    websocket, recovered_row, message, client_id,
                                )
                            except Exception as recovery_error:
                                logger.exception(
                                    "Replayed Worker completion finalization failed request_id=%s error_type=%s",
                                    request_id, type(recovery_error).__name__,
                                )
                                try:
                                    diagnostics = (
                                        dict(recovered_row.get("diagnostics"))
                                        if isinstance(recovered_row.get("diagnostics"), dict) else {}
                                    )
                                    diagnostics.update({
                                        "web_chat_terminal_replay_reconciled": "retryable-finalization-failure",
                                        "web_chat_terminal_replay_error": type(recovery_error).__name__,
                                        "web_chat_terminal_replay_received_at": time.time(),
                                    })
                                    await telemetry.upsert({
                                        "request_id": request_id,
                                        "response_text_provisional": str(message.get("text") or "")[:50_000],
                                        "diagnostics": diagnostics,
                                    })
                                except Exception:
                                    logger.exception(
                                        "Could not persist provisional replay text request_id=%s",
                                        request_id,
                                    )
                                await websocket.send_json({
                                    "type": "chat.terminal.ack",
                                    "request_id": request_id,
                                    "terminal_type": message_type,
                                    "accepted": False,
                                    "reason": "terminal_finalization_retryable",
                                })
                                continue
                            finally:
                                replay_finalizing.discard(request_id)
                            if finalized:
                                logger.info(
                                    "Fully finalized replayed Worker completion request_id=%s",
                                    request_id,
                                )
                                await websocket.send_json({
                                    "type": "chat.terminal.ack",
                                    "request_id": request_id,
                                    "terminal_type": message_type,
                                    "accepted": True,
                                    "recovered": True,
                                })
                                continue
                            if archived_replay:
                                # An evicted row is eligible only for the fenced
                                # full finalizer, not the older provisional path.
                                await websocket.send_json({
                                    "type": "chat.terminal.ack", "request_id": request_id,
                                    "terminal_type": message_type, "accepted": False,
                                    "reason": "terminal_finalization_retryable",
                                })
                                continue
                        # Late replay after the recovery grace period, or a row
                        # missing the original usage/request identity evidence,
                        # remains provisional. Never fabricate a successful
                        # response or charge without the durable admission data.
                        projection = replayed_terminal_projection(recovered_row, message)
                        recovered_status = str(projection["status"])
                        candidate_text = str(projection.get("response_text") or "")
                        try:
                            if message_type == "chat.completed":
                                await event_journal.append_worker_event(
                                    request_id, replay_owner,
                                    {"type": "chat.snapshot", "text": candidate_text},
                                )
                            await event_journal.append_worker_event(
                                request_id, replay_owner, message,
                            )
                        except Exception:
                            logger.exception(
                                "Cannot journal replayed Worker terminal request_id=%s",
                                request_id,
                            )
                        persisted = False
                        try:
                            await telemetry.upsert({
                                **recovered_row,
                                **projection,
                            })
                            persisted = True
                            try:
                                await event_journal.append_terminal(
                                    request_id, replay_owner, recovered_status,
                                    str(message.get("error") or message.get("reason") or ""),
                                )
                            except Exception:
                                logger.exception(
                                    "Cannot append replayed Worker terminal journal marker request_id=%s",
                                    request_id,
                                )
                            logger.warning(
                                "Reconciled replayed Worker terminal as %s request_id=%s; no generation was redispatched",
                                recovered_status, request_id,
                            )
                        except Exception:
                            logger.exception(
                                "Cannot reconcile replayed Worker terminal request_id=%s",
                                request_id,
                            )
                        if persisted:
                            await websocket.send_json({
                                "type": "chat.terminal.ack",
                                "request_id": request_id,
                                "terminal_type": message_type,
                                "accepted": True,
                                "recovered": True,
                            })
                        continue
                    replay_diagnostics = message.get("diagnostics")
                    replay_diagnostics = replay_diagnostics if isinstance(replay_diagnostics, dict) else {}
                    if (
                        active_state is None
                        and terminal_message
                        and replay_diagnostics.get("worker_transport_replayed") is True
                        and replay_diagnostics.get("worker_transport_recovery") == "transport-outbox-v47"
                    ):
                        if is_already_finalized_worker_terminal(recovered_row, client_id, message_type):
                            delivery_durable = True
                            if (
                                message_type == "chat.completed"
                                and recovered_row.get("web_chat_mode") is True
                                and str(recovered_row.get("status") or "").lower() == "completed"
                            ):
                                try:
                                    delivery_durable = await ensure_replayed_usage_settlement(
                                        recovered_row,
                                    )
                                    if delivery_durable:
                                        snapshot = await event_journal.snapshot(
                                            request_id, str(recovered_row.get("api_key_id") or ""),
                                        )
                                        if snapshot.get("terminal_status") != "completed":
                                            final_text = recovered_row.get("response_text")
                                            delivery_durable = bool(
                                                isinstance(final_text, str)
                                                and recovered_row.get("response_text_available") is True
                                                and await ensure_replayed_delivery_terminal(
                                                    request_id,
                                                    str(recovered_row.get("api_key_id") or ""),
                                                    final_text,
                                                )
                                            )
                                except Exception:
                                    delivery_durable = False
                            if delivery_durable:
                                if (
                                    message_type == "chat.completed"
                                    and recovered_row.get("web_chat_mode") is True
                                ):
                                    diagnostics = (
                                        dict(recovered_row.get("diagnostics"))
                                        if isinstance(recovered_row.get("diagnostics"), dict) else {}
                                    )
                                    diagnostics.update({
                                        "web_chat_terminal_replay_reconciled": "full-finalization",
                                        "web_chat_terminal_replay_recovered_at": time.time(),
                                    })
                                    diagnostics.pop("web_chat_terminal_replay_error", None)
                                    try:
                                        await telemetry.upsert({
                                            "request_id": request_id,
                                            "diagnostics": diagnostics,
                                        })
                                    except Exception:
                                        delivery_durable = False
                                if delivery_durable:
                                    await websocket.send_json({
                                        "type": "chat.terminal.ack",
                                        "request_id": request_id,
                                        "terminal_type": message_type,
                                        "accepted": True,
                                        "already_finalized": True,
                                    })
                                else:
                                    await websocket.send_json({
                                        "type": "chat.terminal.ack",
                                        "request_id": request_id,
                                        "terminal_type": message_type,
                                        "accepted": False,
                                        "reason": "usage_or_delivery_terminal_not_durable",
                                    })
                            else:
                                await websocket.send_json({
                                    "type": "chat.terminal.ack",
                                    "request_id": request_id,
                                    "terminal_type": message_type,
                                    "accepted": False,
                                    "reason": "usage_or_delivery_terminal_not_durable",
                                })
                        else:
                            await websocket.send_json({
                                "type": "chat.terminal.ack",
                                "request_id": request_id,
                                "terminal_type": message_type,
                                "accepted": False,
                                "reason": "request_not_recoverable",
                            })
                        continue
                    if (
                        active_state is None
                        and message_type in {
                            "chat.delta", "chat.snapshot", "chat.references",
                            "chat.tool.call", "chat.tool.result",
                        }
                        and str(message.get("worker_event_id") or "").strip()
                    ):
                        # A server restart destroys the Broker lease but keeps
                        # the owner-scoped Mode 1 journal and telemetry row.
                        # Re-journal replayed nonterminal Worker events for the
                        # same assigned Worker so the client can still recover
                        # token-level progress; Mode 2 or stale requests are
                        # explicitly discarded so they cannot block the
                        # durable terminal outbox behind an orphaned event.
                        recovered_event_row = telemetry.get(request_id) or {}
                        recovered_owner = str(recovered_event_row.get("api_key_id") or "")
                        recovered_worker = str(recovered_event_row.get("client_id") or "")
                        recovered_status = str(recovered_event_row.get("status") or "").lower()
                        recovered_mode1 = (
                            recovered_event_row.get("web_chat_mode") is True
                            and bool(recovered_owner)
                            and recovered_worker == client_id
                            and recovered_status in {"running", "recovering"}
                        )
                        journal_event_id = None
                        journal_error = ""
                        if recovered_mode1:
                            try:
                                journal_event_id = await event_journal.append_worker_event(
                                    request_id, recovered_owner, message,
                                )
                            except Exception as error:
                                journal_error = type(error).__name__
                                logger.exception(
                                    "Cannot journal recovered Worker event request_id=%s type=%s",
                                    request_id, message_type,
                                )
                        await websocket.send_json({
                            "type": "chat.event.ack",
                            "request_id": request_id,
                            "worker_event_id": str(message.get("worker_event_id") or "")[:180],
                            "event_id": int(journal_event_id or 0),
                            "accepted": bool(recovered_mode1 and journal_event_id),
                            "durable": bool(recovered_mode1 and journal_event_id),
                            "discarded": bool(not journal_error and not (recovered_mode1 and journal_event_id)),
                            "reason": (
                                "journal-not-durable" if journal_error
                                else "" if recovered_mode1 and journal_event_id
                                else "request-not-recoverable"
                            ),
                        })
                        continue
                    if not active_state or not active_state.owns_dispatch_socket(
                        client_id, websocket, registry.sockets.get(client_id)
                    ):
                        # A valid extension token is not authority over every
                        # Broker request. Reject cross-Worker, stale and same-ID
                        # reconnect sockets before mutating request diagnostics.
                        logger.warning(
                            "Rejected Worker event without original dispatch socket request=%s client=%s type=%s",
                            request_id, client_id, message_type,
                        )
                        if voice_event_ack_id:
                            await websocket.send_json({
                                "type": "voice.event.ack",
                                "event_id": voice_event_ack_id,
                                "request_id": request_id,
                                "accepted": False,
                                "reason": "request-not-owned-or-active",
                            })
                        continue
                    journal_event_id: int | None = None
                    worker_event_ack_types = {
                        "chat.delta", "chat.snapshot", "chat.references",
                        "chat.tool.call", "chat.tool.result",
                    }
                    accepted = False
                    # Keep the owner-scoped Mode 1 journal write and Broker
                    # publication under the same per-request lease lock used
                    # by Voice resume. An old socket may not persist an event
                    # after the replacement Worker has reclaimed this request.
                    async with active_state.worker_event_lock:
                        current_socket = registry.sockets.get(client_id)
                        if (
                            broker.requests.get(request_id) is active_state
                            and active_state.owns_dispatch_socket(
                                client_id, websocket, current_socket
                            )
                        ):
                            record_terminal_receipt = bool(
                                terminal_message
                                and active_state.terminal_event_type is None
                                and active_state.completed_mono is None
                            )
                            if record_terminal_receipt:
                                active_state.diagnostics["terminal_transport_server_seen"] = True
                                active_state.diagnostics["terminal_transport_server_received_at"] = time.time()
                                active_state.diagnostics["terminal_transport_payload_chars"] = len(str(message.get("text") or ""))
                            # Persist Mode 1 Worker observations before Broker publication.
                            # A Broker/HTTP disconnect must not erase deltas that the
                            # server has already accepted from the assigned Worker.
                            if (
                                active_state.mode1_web_chat
                                and message_type in {
                                    *worker_event_ack_types,
                                    "chat.completed", "chat.error", "chat.cancelled",
                                    "image.completed", "image.error", "image.cancelled",
                                }
                                and (
                                    message_type not in worker_event_ack_types
                                    or (
                                        active_state.terminal_event_type is None
                                        and active_state.completed_mono is None
                                    )
                                )
                            ):
                                try:
                                    if not message.get("worker_event_id"):
                                        if message_type == "chat.tool.call":
                                            call_id = str(message.get("call_id") or message.get("id") or "")
                                            if call_id:
                                                message["worker_event_id"] = f"{str(request_id)[:64]}:tool-call:{call_id[:48]}"
                                        elif message_type == "chat.tool.result":
                                            result_id = str(message.get("result_id") or message.get("call_id") or "")
                                            if result_id:
                                                message["worker_event_id"] = f"{str(request_id)[:64]}:tool-result:{result_id[:48]}"
                                        elif message_type.startswith("image."):
                                            message["worker_event_id"] = f"{str(request_id)[:96]}:{message_type}"
                                    journal_event_id = await event_journal.append_worker_event(
                                        request_id, active_state.mode1_owner_key_id, message,
                                    )
                                    if journal_event_id:
                                        message["event_id"] = int(journal_event_id)
                                        active_state.last_event_id = max(
                                            active_state.last_event_id, int(journal_event_id),
                                        )
                                        if terminal_message:
                                            active_state.diagnostics["web_chat_worker_terminal_journaled_type"] = message_type
                                            active_state.diagnostics["web_chat_worker_terminal_journaled_event_id"] = int(journal_event_id)
                                except Exception as journal_error:
                                    active_state.diagnostics["web_chat_worker_event_journal_error"] = type(journal_error).__name__
                                    logger.exception(
                                        "Mode 1 Worker event journal append failed request_id=%s type=%s",
                                        request_id, message_type,
                                    )
                            # The Broker repeats the socket/assignment check at
                            # its publication boundary; the lock is already held.
                            accepted = await _publish_worker_event_with_native_snapshot_persistence(
                                broker,
                                native_content,
                                telemetry,
                                request_id,
                                active_state,
                                message_type,
                                message,
                                client_id=client_id,
                                websocket=websocket,
                                current_socket=current_socket,
                                lock_held=True,
                                current_socket_check=lambda: registry.sockets.get(client_id) is websocket,
                            )
                    worker_event_id = str(message.get("worker_event_id") or "").strip()
                    if message_type in worker_event_ack_types and worker_event_id:
                        # The Worker keeps each nonterminal event in its
                        # persistent outbox until this correlated ACK arrives.
                        # For Mode 1, ACK only after the owner-scoped journal
                        # commit; for Mode 2, Broker acceptance is sufficient.
                        mode1_durable = (
                            not active_state.mode1_web_chat
                            or bool(journal_event_id)
                        )
                        discarded = bool(
                            not accepted
                            and (
                                active_state.terminal_event_type is not None
                                or active_state.completed_mono is not None
                            )
                        )
                        await websocket.send_json({
                            "type": "chat.event.ack",
                            "request_id": request_id,
                            "worker_event_id": worker_event_id[:180],
                            "event_id": int(journal_event_id or 0),
                            "accepted": bool(accepted and mode1_durable),
                            "durable": bool(active_state.mode1_web_chat and journal_event_id),
                            "discarded": discarded,
                            "reason": (
                                "request-terminal-closed" if discarded
                                else "journal-not-durable" if active_state.mode1_web_chat and not journal_event_id
                                else "" if accepted else "broker-rejected-event"
                            ),
                        })
                    if voice_event_ack_id:
                        await websocket.send_json({
                            "type": "voice.event.ack",
                            "event_id": voice_event_ack_id,
                            "request_id": request_id,
                            "accepted": bool(accepted),
                            "reason": "" if accepted else "broker-rejected-event",
                        })
                    replay_diagnostics = message.get("diagnostics")
                    replay_diagnostics = replay_diagnostics if isinstance(replay_diagnostics, dict) else {}
                    if (
                        terminal_message
                        and replay_diagnostics.get("worker_transport_replayed") is True
                        and replay_diagnostics.get("worker_transport_recovery") == "transport-outbox-v47"
                    ):
                        # A Broker queue acceptance is not enough: the terminal
                        # must also exist in the durable owner-scoped journal.
                        # If a prior attempt closed the Broker state but its
                        # journal write failed, retry the journal append only
                        # for the exact same Worker terminal on the assigned
                        # socket; never reopen or republish the terminal.
                        terminal_journaled = bool(
                            active_state
                            and active_state.mode1_web_chat
                            and active_state.diagnostics.get("web_chat_worker_terminal_journaled_type") == message_type
                            and int(active_state.diagnostics.get("web_chat_worker_terminal_journaled_event_id") or 0) > 0
                        )
                        if (
                            not terminal_journaled
                            and active_state
                            and active_state.mode1_web_chat
                            and active_state.terminal_event_type == message_type
                            and active_state.owns_dispatch_socket(
                                client_id, websocket, registry.sockets.get(client_id)
                            )
                        ):
                            try:
                                retry_event_id = await event_journal.append_worker_event(
                                    request_id, active_state.mode1_owner_key_id, message,
                                )
                                if retry_event_id:
                                    active_state.last_event_id = max(
                                        active_state.last_event_id, int(retry_event_id),
                                    )
                                    active_state.diagnostics["web_chat_worker_terminal_journaled_type"] = message_type
                                    active_state.diagnostics["web_chat_worker_terminal_journaled_event_id"] = int(retry_event_id)
                                    terminal_journaled = True
                            except Exception:
                                logger.exception(
                                    "Worker terminal replay journal retry failed request_id=%s",
                                    request_id,
                                )
                        await websocket.send_json({
                            "type": "chat.terminal.ack",
                            "request_id": request_id,
                            "terminal_type": message_type,
                            "accepted": bool(
                                active_state
                                and active_state.terminal_event_type == message_type
                                and (
                                    (active_state.mode1_web_chat and terminal_journaled)
                                    or not active_state.mode1_web_chat
                                )
                            ),
                            "recovered": False,
                        })
                    if record_terminal_receipt:
                        active_state.diagnostics["terminal_transport_broker_accepted"] = bool(accepted)
                        # Persist acknowledgement as an observation, never as
                        # a competing completed/error terminal. If the API
                        # handler is stuck in archival, the exported log
                        # now reveals the precise boundary it reached.
                        active_state.diagnostics["server_terminal_receipt_stage"] = (
                            "broker-accepted" if accepted else "broker-rejected"
                        )
                        active_state.diagnostics["server_terminal_receipt_type"] = str(message_type)
                        await _telemetry_upsert_best_effort(
                            telemetry,
                            {
                                "request_id": request_id,
                                "diagnostics": dict(active_state.diagnostics),
                            },
                            request_id=request_id,
                            projection="worker-terminal-receipt",
                        )
                    if terminal_message and not accepted:
                        logger.warning(
                            "Worker terminal not accepted request=%s type=%s active=%s",
                            request_id, message_type, bool(active_state),
                        )
        except WebSocketDisconnect as exc:
            close_code = str(exc.code)
        except Exception:
            logger.exception("Extension WebSocket failed: %s", client_id)
        finally:
            generation = getattr(websocket, "_chat2api_worker_socket_generation", None)
            if generation is None:
                logger.info("Worker connection not installed client_id=%s code=%s duration_ms=%d",
                            client_id, close_code, (time.monotonic() - started) * 1000)
            else:
                logger.info("Worker disconnected client_id=%s generation=%d code=%s duration_ms=%d heartbeat_gap_ms=%s",
                            client_id, generation, close_code, (time.monotonic() - started) * 1000,
                            guard.heartbeat_gap_ms if generation == guard.generation else None)
            video_store = getattr(app.state, "native_video_streams", None)
            close_video_socket = getattr(video_store, "close_socket", None)
            if callable(close_video_socket):
                try:
                    close_video_socket(websocket)
                except Exception:
                    logger.exception("Failed to release native video streams for client_id=%s", client_id)
            await registry.detach(client_id, websocket)
            # Capacity can dispatch multiple distinct API keys on one Worker.
            # Only this socket's requests lost transport; never borrow the
            # single-slot legacy client_requests pointer (or affect new work).
            lost_requests = [
                state.request_id for state in list(broker.requests.values())
                if state.client_id == client_id and getattr(state, "dispatch_socket", None) is websocket
            ]
            if lost_requests:
                for lost_request_id in lost_requests:
                    lost_state = broker.requests.get(lost_request_id)
                    if (
                        lost_state is not None
                        and lost_state.diagnostics.get("voice_session_id")
                        and lost_state.terminal_event_type is None
                        and lost_state.completed_mono is None
                    ):
                        # Keep the public Live WebSocket and Broker queue alive
                        # briefly. A new authenticated socket still needs the
                        # page Content Script's request/session proof before
                        # it can reclaim this exact lease.
                        if lost_state.diagnostics.get("voice_worker_disconnected") is not True:
                            lost_state.diagnostics["voice_worker_disconnected"] = True
                            lost_state.diagnostics["voice_worker_disconnected_at"] = time.time()
                            lost_state.diagnostics["voice_worker_resume_deadline_mono"] = (
                                time.monotonic() + VOICE_WORKER_RESUME_GRACE_SECONDS
                            )
                            lost_state.voice_worker_reconnected.clear()
                        logger.warning(
                            "Live Voice Worker transport disconnected; resume grace opened request_id=%s client_id=%s",
                            lost_request_id, client_id,
                        )
                        continue
                    await broker.publish(lost_request_id, {
                        "type": "chat.error", "request_id": lost_request_id,
                        "error": "Chrome extension disconnected",
                        "_closed_socket": websocket,
                        "transport_runtime_epoch": socket_runtime_epoch,
                    })

    return app


app = create_app()
