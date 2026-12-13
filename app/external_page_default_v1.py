"""External text API model-mismatch compatibility policy.

Selection is retried only before reservation/dispatch and through the existing
authenticated resolver. This module does not authorize requests, relax
entitlements, change quotas or submit a second generation.
"""
from __future__ import annotations

from fastapi import HTTPException

from .model_catalog import normalize_concrete_model_id
from .model_capability_routing_patch import model_target_context

TEXT_ENDPOINTS = {"/v1/chat/completions", "/v1/completions", "/v1/responses"}


def may_use_page_default(error, *, path, model, pinned, internal, snapshot):
    if pinned or internal or path not in TEXT_ENDPOINTS:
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
    if not isinstance(rows, list) or not any(
        isinstance(row, dict) and row.get("id") == "default" and row.get("enabled") is True
        for row in rows
    ):
        return False
    # Known compatible but temporarily unhealthy Workers are not a mismatch.
    evidence = detail.get("worker_model_admission")
    if not isinstance(evidence, list) or not evidence:
        return False
    return all(isinstance(row, dict) and row.get("catalog_supports_model") is False
               for row in evidence)


async def select_external_text_worker(select, *, path, model, pinned, internal,
                                      snapshot, needs_multimodal):
    try:
        return await select(), model
    except HTTPException as error:
        if not callable(snapshot):
            raise
        if not may_use_page_default(error, path=path, model=model, pinned=pinned,
                                    internal=internal, snapshot=snapshot()):
            raise
        # The original selection has already passed its entitlement checks.
        # Run the exact same admission pipeline for default; the default
        # mapping's entitlement, quota and Worker checks remain authoritative.
        with model_target_context("default", needs_multimodal=needs_multimodal):
            selected = await select()
        return selected, "default"
