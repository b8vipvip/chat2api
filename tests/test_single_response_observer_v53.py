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
    assert 'CHROME_BRIDGE_BUNDLE_VERSION = "0.22.510"' in runtime
    assert '"network_response_recovery": True' in runtime
    assert 'const REQUIRED_BUNDLE = "0.22.510"' in preflight
    assert '"content_network_stream_recovery_v55.js"' in preflight
    assert '"content_request_v6.js"' in preflight
    assert 'const REQUIRED_BUNDLE = "0.22.510"' in contract
    assert 'request_v6' in contract
    assert 'network_stream_recovery_v55' in contract
    assert 'semanticHelper?.timer == null' in contract
    assert 'bundle: "0.22.510"' in marker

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
    # Native DOM text is a distinct unverified representation. It must never
    # be compared with or written over Worker Markdown/delivered text.
    assert "native_partial.startswith(worker_text)" not in journal
    assert "native_partial.startswith(delivered_text)" not in journal
    assert "native_partial.startswith(native_partial_text)" in journal
    assert "native_partial_text = stored_payload[\"native_partial_text\"]" not in journal
    assert "native_partial_text TEXT NOT NULL DEFAULT" in journal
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
        'header.parentElement!==inner',
        'header.getAttribute("contenteditable")!=="false"',
        'header.childNodes.length!==3',
        'toolbarWrapper.childNodes[0]!==toolbar',
        'node!==content && node!==codeHeader',
        'label==="Run code" && aria==="Run code" && title===null',
        'button.childNodes.length===2 && button.children.length===1',
        'button.childNodes[1].nodeType===Node.TEXT_NODE',
        'String(button.childNodes[1].nodeValue||"").trim()==="Run"',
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
        "structured-coverage-widget-control-visibility",
        "structured-coverage-widget-icon-shape",
        "structured-coverage-widget-icon-attributes",
        "structured-coverage-widget-icon-reference",
        "structured-coverage-widget-toolbar",
        "structured-coverage-bounds",
        "structured-coverage-widget-wrapper-structure",
        "structured-coverage-header-count",
        "structured-coverage-header-tag",
        "structured-coverage-header-parent",
        "structured-coverage-header-visibility",
        "structured-coverage-header-editable",
        "structured-coverage-header-class-order",
        "structured-coverage-header-class-tokens",
        "structured-coverage-header-attributes",
        "structured-coverage-header-element-count",
        "structured-coverage-header-node-count",
        "structured-coverage-header-child-order",
        "structured-coverage-header-icon-tag",
        "structured-coverage-header-icon-shape",
        "structured-coverage-header-icon-attributes",
        "structured-coverage-header-icon-aria",
        "structured-coverage-header-icon-class",
        "structured-coverage-header-icon-focus",
        "structured-coverage-header-icon-dimensions",
        "structured-coverage-header-icon-namespace",
        "structured-coverage-header-badge-tag",
        "structured-coverage-header-badge-visibility",
        "structured-coverage-header-badge-attributes",
        "structured-coverage-header-badge-class-order",
        "structured-coverage-header-badge-class-tokens",
        "structured-coverage-header-badge-text-shape",
        "structured-coverage-header-badge-language",
        "structured-coverage-header-toolbar-tag",
        "structured-coverage-header-toolbar-visibility",
        "structured-coverage-header-toolbar-attributes",
        "structured-coverage-header-toolbar-class-order",
        "structured-coverage-header-toolbar-class-tokens",
        "structured-coverage-header-toolbar-shape",
        "structured-coverage-header-toolbar-placement",
        "structured-coverage-header-toolbar-marker",
        "structured-coverage-header-use-shape",
        "structured-coverage-header-use-attributes",
        "structured-coverage-header-use-presentation",
        "structured-coverage-header-use-reference",
        "structured-coverage-widget-wrapper-tag",
        "structured-coverage-widget-wrapper-disconnected",
        "structured-coverage-widget-wrapper-node-not-visible",
        "structured-coverage-widget-wrapper-hidden-or-aria",
        "structured-coverage-widget-wrapper-visibility",
        "structured-coverage-widget-wrapper-display",
        "structured-coverage-widget-wrapper-content-visibility",
        "structured-coverage-widget-wrapper-opacity",
        "structured-coverage-widget-wrapper-style-unavailable",
        "structured-coverage-widget-wrapper-scope",
        "structured-coverage-widget-wrapper-identity",
        "structured-coverage-widget-wrapper-editor",
        "structured-coverage-widget-wrapper-role",
        "structured-coverage-header-absent-wrapper-tag",
        "structured-coverage-header-absent-wrapper-disconnected",
        "structured-coverage-header-absent-wrapper-node-not-visible",
        "structured-coverage-header-absent-wrapper-hidden-or-aria",
        "structured-coverage-header-absent-wrapper-visibility",
        "structured-coverage-header-absent-wrapper-display",
        "structured-coverage-header-absent-wrapper-content-visibility",
        "structured-coverage-header-absent-wrapper-opacity",
        "structured-coverage-header-absent-wrapper-style-unavailable",
        "structured-coverage-header-absent-wrapper-scope",
        "structured-coverage-header-absent-wrapper-identity",
        "structured-coverage-header-absent-wrapper-editor",
        "structured-coverage-header-absent-wrapper-role",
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


def test_structured_invisible_wrapper_shape_is_exact_same_stream_error_only():
    from app.broker import _merge_request_v6_dispatch_diagnostics, _worker_terminal_error_provenance

    key = "native_structured_wrapper_observation_v1"
    shape = {"tag": "div", "box": "zero-both", "display": "block", "ancestry": "clear",
             "children": "empty", "attrs": "none", "class_kind": "absent", "owner": "outer"}
    diag = {"native_structured_abort_gate": "structured-coverage-widget-wrapper-node-not-visible",
            "native_boundary_candidate_kind": "fresh-roleless-compact-div-v248",
            "network_stream_id": "same", "network_unverified_stream_id": "same", "network_terminal_stream_id": "same",
            key: shape}
    event = {"type": "chat.error", "error_code": "network_stream_unverified_terminal", "diagnostics": diag}
    assert _worker_terminal_error_provenance(event)[key] == shape
    assert _worker_terminal_error_provenance({**event, "diagnostics": {
        **diag, "native_structured_abort_gate": "structured-coverage-header-absent-wrapper-node-not-visible"}})[key] == shape
    for field in shape:
        for value in ("private synthetic value", {"raw": "private"}, 1, None):
            assert key not in _worker_terminal_error_provenance({**event, "diagnostics": {
                **diag, key: {**shape, field: value}}})
        omitted = {name: value for name, value in shape.items() if name != field}
        assert key not in _worker_terminal_error_provenance({**event, "diagnostics": {**diag, key: omitted}})
    for bad in ({**shape, "text": "private"}, {**shape, "attrs": ["style"]}, None):
        assert key not in _worker_terminal_error_provenance({**event, "diagnostics": {**diag, key: bad}})
    for patch in ({"network_stream_id": "other"}, {"network_unverified_stream_id": "old"},
                  {"network_terminal_stream_id": "old"}, {"native_boundary_candidate_kind": "fresh-roleless-short-answer-v245"},
                  {"native_structured_abort_gate": "structured-coverage-widget-wrapper-role"}):
        assert key not in _worker_terminal_error_provenance({**event, "diagnostics": {**diag, **patch}})
    for patch in ({"type": "chat.completed"}, {"error_code": "unrelated"}):
        assert key not in _worker_terminal_error_provenance({**event, **patch})
    dispatch = {}
    _merge_request_v6_dispatch_diagnostics(dispatch, diag)
    assert key not in dispatch
    request = (EXT / "content_request_v6.js").read_text(encoding="utf-8")
    assert 'wrapperVisibility==="node-not-visible" ? observeInvisibleWrapper(node) : null' in request
    assert 'active.nativeStructuredWrapperObservation=observationGate && observation ? observation : null' in request


def test_structured_hidden_wrapper_detail_is_only_exact_observed_shape():
    from app.broker import _merge_request_v6_dispatch_diagnostics, _worker_terminal_error_provenance

    key = "native_structured_wrapper_observation_v1"
    shape = {"tag": "div", "box": "zero-both", "display": "none", "ancestry": "hidden-or-aria",
             "children": "empty", "attrs": "unknown", "class_kind": "absent", "owner": "widget"}
    detail = {"hidden_origin": "self-hidden", "attr_shape": "hidden-only-empty", "parent_ancestry": "clear"}
    diag = {"native_structured_abort_gate": "structured-coverage-widget-wrapper-node-not-visible",
            "native_boundary_candidate_kind": "fresh-roleless-compact-div-v248",
            "network_stream_id": "same", "network_unverified_stream_id": "same", "network_terminal_stream_id": "same",
            key: {**shape, "hidden_detail": detail}}
    event = {"type": "chat.error", "error_code": "network_stream_unverified_terminal", "diagnostics": diag}
    assert _worker_terminal_error_provenance(event)[key] == {**shape, "hidden_detail": detail}
    # Original eight-field producer remains supported during rolling upgrade.
    assert _worker_terminal_error_provenance({**event, "diagnostics": {**diag, key: shape}})[key] == shape
    for field, value in (("tag", "span"), ("box", "positive"), ("display", "contents"),
                         ("ancestry", "clear"), ("children", "text"), ("attrs", "forbidden"),
                         ("class_kind", "unknown"), ("owner", "outer")):
        bad = {**shape, field: value, "hidden_detail": detail}
        assert key not in _worker_terminal_error_provenance({**event, "diagnostics": {**diag, key: bad}})
    for field in detail:
        for value in ("private raw value", {"raw": "private"}, 1, None):
            bad = {**shape, "hidden_detail": {**detail, field: value}}
            assert key not in _worker_terminal_error_provenance({**event, "diagnostics": {**diag, key: bad}})
        omitted = {name: value for name, value in detail.items() if name != field}
        assert key not in _worker_terminal_error_provenance({**event, "diagnostics": {
            **diag, key: {**shape, "hidden_detail": omitted}}})
    for bad in ({**detail, "raw": "private"}, None, ["self-hidden", "hidden-only-empty", "clear"]):
        assert key not in _worker_terminal_error_provenance({**event, "diagnostics": {
            **diag, key: {**shape, "hidden_detail": bad}}})
    for patch in ({"network_stream_id": "other"}, {"network_unverified_stream_id": "old"},
                  {"network_terminal_stream_id": "old"}, {"native_boundary_candidate_kind": "fresh-roleless-short-answer-v245"},
                  {"native_structured_abort_gate": "structured-coverage-header-absent-wrapper-node-not-visible"}):
        assert key not in _worker_terminal_error_provenance({**event, "diagnostics": {**diag, **patch}})
    for patch in ({"type": "chat.completed"}, {"error_code": "unrelated"}):
        assert key not in _worker_terminal_error_provenance({**event, **patch})
    dispatch = {}
    _merge_request_v6_dispatch_diagnostics(dispatch, diag)
    assert key not in dispatch


def test_native_inert_hidden_widget_decoration_has_exact_local_proof():
    request = (EXT / "content_request_v6.js").read_text(encoding="utf-8")
    start = request.index("      let inertHiddenDecoration=null;")
    end = request.index("        const control=node.closest(\"button\")", start)
    helper = request[start:end]
    for guard in (
        "if (codeHeader)", "hiddenChildren.length===1", 'tag(hidden)==="DIV"',
        "hidden.parentElement===widget", "scope.contains(hidden) && candidate.contains(hidden)",
        'hidden.getAttribute("hidden")===""', "hidden.getAttributeNames().length===1",
        'hidden.getAttributeNames()[0]==="hidden"', 'hidden.childNodes.length===0 && hidden.textContent===""',
        "widgetVisible(widget)", "rect?.width===0 && rect?.height===0",
        'getComputedStyle(hidden).display==="none"', "node===inertHiddenDecoration",
    ):
        assert guard in helper
