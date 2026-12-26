from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "chrome_extension"


def test_v51_is_non_owning_helper_for_request_v6():
    v51 = (EXT / "content_response_semantic_recovery_v51.js").read_text(encoding="utf-8")
    assert 'mode: "semantic-helper-only"' in v51
    assert 'owner: "request-v6"' in v51
    assert 'timer: null' in v51
    assert 'clearInterval' not in v51
    assert 'setInterval' not in v51


def test_worker_manifest_has_one_response_terminal_owner():
    manifest = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    scripts = manifest["content_scripts"][1]["js"]
    assert "content_request_v6.js" in scripts
    assert "content_network_stream_recovery_v55.js" in scripts
    assert "content_response_semantic_recovery_v51.js" in scripts
    assert "content_response_stream_recovery_v49.js" not in scripts
    assert "content_response_stream_recovery_v69.js" not in scripts
    assert "content_terminal_integrity_v89.js" not in scripts
    assert scripts.index("content_request_v6.js") < scripts.index("content_network_stream_recovery_v55.js") < scripts.index("content_response_semantic_recovery_v51.js")


def test_runtime_contract_exposes_request_v6_plus_network_evidence():
    runtime = (ROOT / "app" / "runtime_contract.py").read_text(encoding="utf-8")
    preflight = (EXT / "background_runtime_preflight_v48.js").read_text(encoding="utf-8")
    contract = (EXT / "content_runtime_contract_v48.js").read_text(encoding="utf-8")
    marker = (EXT / "content_bundle_marker_v48.js").read_text(encoding="utf-8")
    assert 'CHROME_BRIDGE_BUNDLE_VERSION = "0.22.423"' in runtime
    assert '"network_response_recovery": True' in runtime
    assert 'const REQUIRED_BUNDLE = "0.22.423"' in preflight
    assert '"content_network_stream_recovery_v55.js"' in preflight
    assert '"content_request_v6.js"' in preflight
    assert 'const REQUIRED_BUNDLE = "0.22.423"' in contract
    assert 'request_v6' in contract
    assert 'network_stream_recovery_v55' in contract
    assert 'semanticHelper?.timer == null' in contract
    assert 'bundle: "0.22.423"' in marker

def test_native_rich_sidecar_does_not_replace_request_v6_terminal():
    manifest = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    scripts = manifest["content_scripts"][1]["js"]
    assert scripts.index("content_rich_response_v69.js") < scripts.index("content_native_content_v1.js")
    assert scripts.index("content_native_content_v1.js") < scripts.index("content_request_v6.js")
    worker = (EXT / "content_request_v6.js").read_text(encoding="utf-8")
    sidecar = (EXT / "content_native_content_v1.js").read_text(encoding="utf-8")
    assert 'native?.capture?.(active, false)' in worker
    assert 'await native.capture(active, true)' in worker
    assert '"native-observer-not-loaded"' in worker
    # Diagnostics extend the existing request-v6 owner without becoming
    # another finish signal or page-wide fallback.
    assert "active.nativeMessageIdentityFacts=messageIdentity?.facts || null" in worker
    assert "native_message_identity_facts:active.nativeMessageIdentityFacts || null" in worker
    assert "native_capture_attempted:active.nativeCaptureAttempted === true" in worker
    assert 'type:"chat.native.snapshot"' in sidecar
    assert 'type:"chat.completed"' not in sidecar
    assert 'type:"chat.error"' not in sidecar


def test_native_svg_is_a_non_owning_visual_sidecar_and_roleless_scope_is_distinct():
    """Extending request-scoped vectors must not create another API terminal."""
    native = (EXT / "content_native_content_v1.js").read_text(encoding="utf-8")
    evidence = (EXT / "content_native_dom_evidence_v1.js").read_text(encoding="utf-8")
    request = (EXT / "content_request_v6.js").read_text(encoding="utf-8")
    assert 'const svgNS="http://www.w3.org/2000/svg"' in native
    assert 'nativeSvgChartsCaptured' in native
    assert 'nativeGraphicsUnsupported' in native
    assert 'canvas' in native
    # SVG/Canvas siblings may be rendered inside OPEN Shadow DOM. The
    # old querySelectorAll-only graphicNodes scan missed these nodes.
    assert 'composedFind(cursor,node=>' in evidence
    assert 'tag!=="svg" && tag!=="canvas"' in evidence
    assert 'native_roleless_scope_observed:rolelessBound === true && !nativeSelectionBound' in request
    assert 'native_message_id_scope_verified:active.nativeMessageIdentityBound === true || nativeSelectionBound === true' in request
    assert 'nativeMessageIdentityRevision: 291' in request
    assert 'verified_native_assistant_selection' in evidence and 'verified_native_assistant_selection' in native
    shared = (EXT / "content_native_message_identity_v291.js").read_text(encoding="utf-8")
    assert 'active.baselineRolelessHeadings.has(item.heading)' in shared
    assert '__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__' in evidence
    assert 'native_svg_charts_captured:Number(active.nativeSvgChartsCaptured || 0)' in request
    assert 'native_canvas_omitted:Number(active.nativeCanvasOmitted || 0)' in request
    assert 'type:"chat.native.snapshot"' in native
    assert 'type:"chat.completed"' not in native
    assert 'type:"chat.error"' not in native


def test_native_provisional_checkpoint_has_no_completion_authority():
    owner = (EXT / "content_request_v6.js").read_text(encoding="utf-8")
    journal = (ROOT / "app" / "web_chat_event_journal_v1.py").read_text(encoding="utf-8")
    start = owner.index("  function exactNativeFailureCheckpoint(")
    end = owner.index("  function verifiedNativeIdentityAbortedShortCandidate(", start)
    helper = owner[start:end]
    assert "identity.node !== scope" in helper
    assert "scope.querySelectorAll(unsafe)" in helper
    assert "ignoredCodeControls.has(node.parentElement.closest" in helper
    assert "owner.pre !== pre" in helper
    assert "control.tagName !== \"BUTTON\"" in helper
    assert ".click(" not in helper and ".dispatchEvent(" not in helper
    assert "nativeProvisionalCheckpointGate" in helper
    assert "return {version:1,stream_id:streamId,text}" in helper
    assert "type:" not in helper
    assert "innerHTML" not in helper and "outerHTML" not in helper
    terminal = owner[owner.index("const provisionalCheckpoint") if "const provisionalCheckpoint" in owner else owner.index("let provisionalCheckpoint = null;"):]
    terminal = terminal[:terminal.index("        return;")]
    assert 'type: "chat.error"' in terminal
    assert 'error_code: "network_stream_unverified_terminal"' in terminal
    assert "native_provisional_checkpoint_v1" in terminal
    assert 'type: "chat.completed"' not in terminal
    assert "native_partial.startswith(worker_text)" in journal
    assert "native_partial.startswith(delivered_text)" in journal
    assert 'stored_payload.pop("native_partial_text", None)' in journal


def test_native_exact_codemirror_widget_has_no_independent_terminal_authority():
    import subprocess

    request = (EXT / "content_request_v6.js").read_text(encoding="utf-8")
    helper = request[request.index("  function nativeCompactStructuredMarkdown("):
                     request.index("  function structuredNativeSourceCovers(")]
    for guard in (
        'outer.getAttribute("data-chatgpt-copy-code")!==body',
        'inner.getAttribute("data-markdown-copy")!=="code-block"',
        'lines.length!==allLines.length',
        'widget.parentElement!==response',
        'content.getAttributeNames().some',
        'node.getAttributeNames().some(name=>name!=="class")',
        'genericWrapperAttrs.has(name)',
        'announced.childNodes.length!==0',
        'toolbar.getAttribute("role")!=="presentation"',
        'editorExceptions.add(editor)',
        'editorExceptions.add(content)',
        'sprite[1]!==namedControls.get(label)',
        'widgets.has(node)',
    ):
        assert guard in helper
    for forbidden in ('.click(', '.dispatchEvent(', 'innerHTML', 'fetch(', 'type:"chat.completed"'):
        assert forbidden not in helper
    subprocess.run(["node", str(ROOT / "tests/native_widget_structured_code_v1.mjs")],
                   cwd=ROOT, check=True, timeout=30)


def test_structured_coverage_gate_is_fixed_same_stream_error_diagnostic_only():
    from app.broker import _merge_request_v6_dispatch_diagnostics, _worker_terminal_error_provenance

    reasons = (
        "structured-coverage-scope",
        "structured-coverage-widget-geometry",
        "structured-coverage-widget-owner",
        "structured-coverage-widget-editor-identity",
        "structured-coverage-widget-editor-shape",
        "structured-coverage-widget-language",
        "structured-coverage-widget-line-shape",
        "structured-coverage-widget-line-content",
        "structured-coverage-widget-copy-text",
        "structured-coverage-widget-control-owner",
        "structured-coverage-widget-control-label",
        "structured-coverage-control-no-label",
        "structured-coverage-control-unknown-label",
        "structured-coverage-control-missing-multiple",
        "structured-coverage-control-missing-wrap",
        "structured-coverage-control-missing-copy",
        "structured-coverage-control-missing-run",
        "structured-coverage-control-missing-scroll",
        "structured-coverage-control-wrap-label-conflict",
        "structured-coverage-control-wrap-duplicate",
        "structured-coverage-control-wrap-form-association",
        "structured-coverage-control-wrap-aria-controls",
        "structured-coverage-control-wrap-aria-labelledby",
        "structured-coverage-control-wrap-aria-describedby",
        "structured-coverage-control-wrap-aria-haspopup",
        "structured-coverage-control-wrap-type",
        "structured-coverage-control-wrap-role",
        "structured-coverage-control-wrap-pressed",
        "structured-coverage-control-wrap-text-mismatch",
        "structured-coverage-control-copy-label-conflict",
        "structured-coverage-control-copy-duplicate",
        "structured-coverage-control-copy-form-association",
        "structured-coverage-control-copy-aria-controls",
        "structured-coverage-control-copy-aria-labelledby",
        "structured-coverage-control-copy-aria-describedby",
        "structured-coverage-control-copy-aria-haspopup",
        "structured-coverage-control-copy-type",
        "structured-coverage-control-copy-role",
        "structured-coverage-control-copy-pressed",
        "structured-coverage-control-copy-text-mismatch",
        "structured-coverage-control-run-label-conflict",
        "structured-coverage-control-run-duplicate",
        "structured-coverage-control-run-form-association",
        "structured-coverage-control-run-aria-controls",
        "structured-coverage-control-run-aria-labelledby",
        "structured-coverage-control-run-aria-describedby",
        "structured-coverage-control-run-aria-haspopup",
        "structured-coverage-control-run-type",
        "structured-coverage-control-run-role",
        "structured-coverage-control-run-pressed",
        "structured-coverage-control-run-text-mismatch",
        "structured-coverage-control-scroll-label-conflict",
        "structured-coverage-control-scroll-duplicate",
        "structured-coverage-control-scroll-form-association",
        "structured-coverage-control-scroll-aria-controls",
        "structured-coverage-control-scroll-aria-labelledby",
        "structured-coverage-control-scroll-aria-describedby",
        "structured-coverage-control-scroll-aria-haspopup",
        "structured-coverage-control-scroll-type",
        "structured-coverage-control-scroll-role",
        "structured-coverage-control-scroll-pressed",
        "structured-coverage-control-scroll-text-mismatch",
        "structured-coverage-widget-control-visibility",
        "structured-coverage-widget-icon-shape",
        "structured-coverage-widget-icon-attributes",
        "structured-coverage-widget-icon-reference",
        "structured-coverage-widget-toolbar",
        "structured-coverage-bounds",
        "structured-coverage-widget-wrapper-structure",
        "structured-coverage-widget-wrapper-attributes",
        "structured-coverage-widget-language-badge",
        "structured-coverage-widget-uncovered-text",
        "structured-coverage-widget-unsupported",
        "structured-coverage-semantic-unsupported",
        "structured-coverage-block-scope",
        "structured-coverage-uncovered-text",
        "structured-coverage-unowned-control",
        "structured-coverage-legacy-code",
        "structured-coverage-table-shape",
        "structured-coverage-prose-shape",
    )
    for gate in reasons:
        assert len(gate) <= 60
        diagnostics = {
            "native_structured_abort_gate": gate,
            "native_boundary_candidate_kind": "fresh-roleless-compact-div-v248",
            "network_stream_id": "same",
            "network_unverified_stream_id": "same",
            "network_terminal_stream_id": "same",
        }
        event = {"type": "chat.error", "error_code": "network_stream_unverified_terminal",
                 "diagnostics": diagnostics}
        assert _worker_terminal_error_provenance(event)["native_structured_abort_gate"] == gate
        for patch in (
            {"network_stream_id": "other"}, {"network_terminal_stream_id": "old"},
            {"network_unverified_stream_id": ""}, {"native_boundary_candidate_kind": "fresh-roleless-short-answer-v245"},
            {"native_structured_abort_gate": "structured-coverage-private-user-text"},
            {"native_structured_abort_gate": {"secret": "private"}},
        ):
            bad = {**event, "diagnostics": {**diagnostics, **patch}}
            assert "native_structured_abort_gate" not in _worker_terminal_error_provenance(bad)
        for patch in ({"type": "chat.completed"}, {"error_code": "unrelated"}):
            assert "native_structured_abort_gate" not in _worker_terminal_error_provenance({**event, **patch})
        dispatch = {}
        _merge_request_v6_dispatch_diagnostics(dispatch, diagnostics)
        assert "native_structured_abort_gate" not in dispatch
