"""External text API model-mismatch compatibility policy.

Selection is retried only before reservation/dispatch and through the existing
authenticated resolver. A configured server-side fallback model is preferred
over the browser's implicit page default; all normal entitlement, quota and
Worker capability checks still run for the fallback selection.
"""
from __future__ import annotations

import asyncio
import time

from fastapi import HTTPException

from .model_catalog import normalize_concrete_model_id
from .model_capability_routing_patch import model_target_context

TEXT_ENDPOINTS = {"/v1/chat/completions", "/v1/completions", "/v1/responses"}


def _fallback_model(snapshot: dict) -> str:
    mapped = normalize_concrete_model_id(snapshot.get("legacy_minimum_model"))
    if not mapped:
        return "default"
    rows = snapshot.get("data")
    if not isinstance(rows, list):
        return "default"
    if not any(
        isinstance(row, dict) and row.get("id") == mapped and row.get("enabled") is True
        for row in rows
    ):
        return "default"
    return mapped


def may_use_page_default(
    error, *, path, model, pinned, internal, allow_internal_fallback=False, snapshot,
):
    if pinned or (internal and not allow_internal_fallback) or path not in TEXT_ENDPOINTS:
        return False
    if not isinstance(error, HTTPException) or error.status_code != 400:
        return False
    detail = error.detail
    if not isinstance(detail, dict) or detail.get("code") != "model_not_available":
        return False
    concrete = normalize_concrete_model_id(model)
    if not concrete or concrete in {"gpt-image", "gpt-live", "gpt-live-mini"}:
        return False
    if normalize_concrete_model_id(detail.get("model")) != concrete:
        return False
    if not isinstance(snapshot, dict):
        return False
    disabled = set(snapshot.get("disabled") or [])
    mapped = normalize_concrete_model_id(snapshot.get("legacy_minimum_model"))
    if concrete in disabled or "default" in disabled or (mapped and mapped in disabled):
        return False
    rows = snapshot.get("data")
    if not isinstance(rows, list):
        return False
    if not any(
        isinstance(row, dict) and row.get("id") == "default" and row.get("enabled") is True
        for row in rows
    ):
        return False
    if mapped and not any(
        isinstance(row, dict) and row.get("id") == mapped and row.get("enabled") is True
        for row in rows
    ):
        return False
    # Known compatible but temporarily unhealthy Workers are not a mismatch.
    evidence = detail.get("worker_model_admission")
    if not isinstance(evidence, list) or not evidence:
        return False
    return all(
        isinstance(row, dict) and row.get("catalog_supports_model") is False
        for row in evidence
    )


async def select_external_text_worker(
    select, *, path, model, pinned, internal, snapshot, needs_multimodal,
    allow_internal_fallback=False,
):
    # Chat/Completions already apply reconnect grace in main.py. Responses
    # calls the registry directly. Re-run the *original* selection, including
    # fallback authorization, only while there is no reservation or dispatch.
    grace = path == "/v1/responses" and not pinned and not internal
    deadline = time.monotonic() + 8.0
    while True:
        try:
            return await _select_once(
                select, path=path, model=model, pinned=pinned, internal=internal,
                snapshot=snapshot, needs_multimodal=needs_multimodal,
                allow_internal_fallback=allow_internal_fallback,
            )
        except (ConnectionError, HTTPException) as error:
            if not grace or not _reconnecting(error):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            await asyncio.sleep(min(0.5, remaining))


def _reconnecting(error):
    if isinstance(error, HTTPException):
        return (error.status_code == 503 and isinstance(error.detail, dict)
                and error.detail.get("code") == "worker_free_default_evidence_pending")
    return str(error).startswith((
        "No Chrome extension is online", "No ChatGPT-ready Chrome extension",
        "No compatible Chrome extension is available",
    ))


async def _select_once(
    select, *, path, model, pinned, internal, snapshot, needs_multimodal, allow_internal_fallback,
):
    try:
        return await select(), model
    except HTTPException as error:
        snapshot_data = snapshot() if callable(snapshot) else snapshot
        if not may_use_page_default(
            error,
            path=path,
            model=model,
            pinned=pinned,
            internal=internal,
            allow_internal_fallback=allow_internal_fallback,
            snapshot=snapshot_data,
        ):
            raise
        fallback_model = _fallback_model(snapshot_data)
        # The original selection has already passed its entitlement checks.
        # Run the exact same admission pipeline for the configured default;
        # its entitlement, quota and Worker capability checks remain authoritative.
        with model_target_context(fallback_model, needs_multimodal=needs_multimodal):
            selected = await select()
        return selected, fallback_model
