from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_native_compact_structured_abort_proof() -> None:
    result = subprocess.run(
        ["node", str(ROOT / "tests/native_compact_structured_abort_v291.mjs")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Native compact structured abort proof:" in result.stdout


def test_structured_abort_gate_diagnostic_is_exact_stream_bounded_and_terminal_only():
    from app.broker import _merge_request_v6_dispatch_diagnostics, _worker_terminal_error_provenance

    raw = {
        "native_structured_abort_gate": "structured-settlement-budget-expired",
        "native_boundary_candidate_kind": "fresh-roleless-compact-div-v248",
        "network_stream_id": "stream-1",
        "network_unverified_stream_id": "stream-1",
        "network_terminal_stream_id": "stream-1",
    }
    event = {"type": "chat.error", "error_code": "network_stream_unverified_terminal",
             "diagnostics": raw}
    assert _worker_terminal_error_provenance(event)["native_structured_abort_gate"] == raw["native_structured_abort_gate"]
    for reason in ("structured-request-active", "structured-text-bounds-unverified",
                   "structured-live-identity-unverified", "structured-heading-scope-unverified",
                   "structured-wrapper-projection-unverified"):
        result = _worker_terminal_error_provenance(
            {**event, "diagnostics": {**raw, "native_structured_abort_gate": reason}})
        assert result["native_structured_abort_gate"] == reason
    for reason in ("checkpoint-scope-unverified", "checkpoint-live-identity-unverified",
                   "checkpoint-final-identity-unverified", "checkpoint-wrapper-projection-unverified"):
        patched = {**raw, "native_provisional_checkpoint_gate": reason}
        assert _worker_terminal_error_provenance(
            {**event, "diagnostics": patched})["native_provisional_checkpoint_gate"] == reason
        assert "native_provisional_checkpoint_gate" not in _worker_terminal_error_provenance(
            {**event, "diagnostics": {**patched, "network_terminal_stream_id": "old-stream"}})
        assert "native_provisional_checkpoint_gate" not in _worker_terminal_error_provenance(
            {**event, "type": "chat.completed", "diagnostics": patched})
    assert "native_provisional_checkpoint_gate" not in _worker_terminal_error_provenance(
        {**event, "diagnostics": {**raw, "native_provisional_checkpoint_gate": "private-content"}})
    for patch in (
        {"native_structured_abort_gate": "arbitrary-private-content"},
        {"network_terminal_stream_id": "old-stream"},
        {"network_unverified_stream_id": "old-stream"},
        {"native_boundary_candidate_kind": "fresh-roleless-short-answer-v245"},
    ):
        result = _worker_terminal_error_provenance({**event, "diagnostics": {**raw, **patch}})
        assert "native_structured_abort_gate" not in result
    assert "native_structured_abort_gate" not in _worker_terminal_error_provenance(
        {**event, "type": "chat.completed"})
    state = {}
    _merge_request_v6_dispatch_diagnostics(state, raw)
    assert "native_structured_abort_gate" not in state


def test_projection_failure_categories_are_allowlisted_without_dom_payload():
    from app.broker import _worker_terminal_error_provenance

    categories = (
        "candidate-kind",
        "disconnected",
        "containment",
        "heading-disconnected",
        "heading-sibling",
        "heading-baseline",
        "heading-visibility",
        "heading-order",
        "candidate-scope-root",
        "heading-root",
        "wrapper-disconnected",
        "wrapper-tag",
        "wrapper-attrs-unavailable",
        "wrapper-attrs-testid",
        "wrapper-attrs-role",
        "wrapper-attrs-identity",
        "wrapper-attrs-id",
        "wrapper-attrs-hidden-or-aria",
        "wrapper-attrs-other",
        "wrapper-attrs-multiple",
        "wrapper-child-membership",
        "wrapper-extra-element",
        "response-body-unverified",
        "wrapper-extra-multiple",
        "wrapper-extra-element-identity",
        "wrapper-extra-element-control",
        "wrapper-extra-element-semantic",
        "wrapper-extra-text",
        "wrapper-extra-node",
        "wrapper-depth",
        "scope-not-visible",
        "scope-visibility",
        "scope-display",
        "scope-content-visibility",
        "scope-opacity",
        "scope-style-unavailable",
        "wrapper-not-visible",
        "wrapper-visibility",
        "wrapper-display",
        "wrapper-content-visibility",
        "wrapper-opacity",
        "wrapper-style-unavailable",
    )
    raw = {
        "native_boundary_candidate_kind": "fresh-roleless-compact-div-v248",
        "network_stream_id": "s", "network_unverified_stream_id": "s", "network_terminal_stream_id": "s",
    }
    event = {"type": "chat.error", "error_code": "network_stream_unverified_terminal"}
    for prefix, key in (("structured", "native_structured_abort_gate"),
                        ("checkpoint", "native_provisional_checkpoint_gate")):
        for category in categories:
            reason = f"{prefix}-wrapper-projection-{category}"
            # Request-v6 keeps a 60-character fixed diagnostic wire budget.
            # Every allowed reason must survive that exact bound unchanged;
            # otherwise the broker would reject a truncated real failure.
            assert reason[:60] == reason
            patched = {**raw, key: reason[:60]}
            assert _worker_terminal_error_provenance({**event, "diagnostics": patched})[key] == reason
            for stream_key in ("network_terminal_stream_id", "network_unverified_stream_id"):
                assert key not in _worker_terminal_error_provenance(
                    {**event, "diagnostics": {**patched, stream_key: "old"}})
            assert key not in _worker_terminal_error_provenance(
                {**event, "diagnostics": {**patched, key: reason + "-PRIVATE"}})
            assert key not in _worker_terminal_error_provenance(
                {**event, "type": "chat.completed", "diagnostics": patched})
