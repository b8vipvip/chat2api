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
