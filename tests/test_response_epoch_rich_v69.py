from pathlib import Path
import json
import subprocess

ROOT = Path(__file__).resolve().parents[1]

def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")

def test_manifest_installs_request_v6_as_epoch_terminal_owner():
    manifest=json.loads(read("chrome_extension/manifest.json")); scripts=manifest["content_scripts"][1]["js"]
    assert scripts.index("content_request_v5.js") < scripts.index("content_rich_response_v69.js") < scripts.index("content_request_v6.js")
    assert scripts.index("content_request_v6.js") < scripts.index("content_chatgpt_choice_policy_v143.js") < scripts.index("content_interruption_guard_v72.js")
    assert "content_response_stream_recovery_v49.js" not in scripts
    assert "content_response_stream_recovery_v69.js" not in scripts
    assert "content_terminal_integrity_v89.js" not in scripts

def test_request_v6_binds_reply_to_current_prompt_turn_not_assistant_count():
    source=read("chrome_extension/content_request_v6.js")
    for token in ('const KEY = "__CHAT2API_REQUEST_CONTENT_V6__"',"function currentUserTurn(active)","function promptMatchesTurn(turn, active)",'reason: "after-current-user-turn"','"historical-turn"',"turnFollows(currentUser, turnOf(node))","active.baselineNodes = new Set(nodes)","v5.active = active","v5.listener = listener",'request_controller: "request-v6"',"response_epoch_revision: 69",'response_format: "markdown"'):
        assert token in source
    assert "nodes.length > active.baselineCount" not in source

def test_choice_policy_defaults_ab_reply_to_reply1_and_stays_in_chat_mode():
    source=read("chrome_extension/content_chatgpt_choice_policy_v143.js")
    for token in ('const KEY = "__CHAT2API_CHATGPT_CHOICE_POLICY_V143__"',"function dualReplyPair(active)",'dual_reply_policy: "reply1"',"dual_reply_feedback_clicked: false",'work_mode_offer_action: "stay-in-chat"',"留在聊天模式","stay in chat mode"):
        assert token in source
    assert "改用工作模式" not in source

def test_rich_serializer_preserves_semantic_answer_content_and_excludes_ui_chrome():
    source=read("chrome_extension/content_rich_response_v69.js")
    for token in ('format: "markdown"','"button"','"[data-testid*=\'copy\']"',"clone.querySelectorAll(ACTION_SELECTOR)","tableMarkdown(table)","listItemText(li, depth, ordered, index)",'if (tag === "pre")','if (tag === "img")',"![${alt.replace","MAX_INLINE_IMAGES = 4","MAX_INLINE_IMAGE_BYTES = 4 * 1024 * 1024","captureFinalMarkdown"):
        assert token in source

def test_manual_playground_waits_for_exact_final_reply_and_safely_renders_markdown():
    source=read("app/admin_playground_chat_v69.js"); patch=read("app/playground_chat_patch.py")
    assert 'PATCH_ID = "playground-chat-v3"' in patch
    assert 'with_name("admin_playground_chat_v69.js")' in patch
    assert "stream:false" in source.replace(" ","")
    assert 'const recovered = await recoverAuthoritativeResult(requestId,' in source
    assert 'server-detached-v292' in source
    assert '/api/admin/playground/chat-dispatch' in source
    assert "function renderMarkdown(markdown)" in source
    assert "innerHTML = assistantText" not in source

def test_v69_javascript_syntax():
    for path in ("chrome_extension/content_rich_response_v69.js","chrome_extension/content_request_v6.js","chrome_extension/content_chatgpt_choice_policy_v143.js","app/admin_playground_chat_v69.js"):
        result=subprocess.run(["node","--check",str(ROOT/path)],capture_output=True,text=True)
        assert result.returncode == 0, f"{path}: {result.stderr}"


def test_generated_media_handoff_keeps_single_request_terminal_authority():
    source = read("chrome_extension/content_request_v6.js")
    rich = read("chrome_extension/content_rich_response_v69.js")
    assert 'function isInternalMediaHandoff(value)' in source
    assert 'function hasTransferableImage(value)' in source
    assert 'captureMedia && (mediaReplyRoot || sourceMedia.length) && sourceStable' in source
    assert 'mediaHandoffTerminalReady(active, generating, pageWorking, Date.now(), scopedMediaBoundary)' in source
    assert 'if (generating || pageWorking) return false;' in source
    assert 'active.baselineUserTurns = new Set' in source
    assert 'response_terminal_source: "verified-request-media-dom-v176"' in source
    assert 'networkTerminalText && !captureMedia' in source
    assert '!promptStillPresent(active)' in source
    assert 'isLocalImageBuildCommand(networkTerminalText)' in source
    assert 'networkText && !captureMedia && !fileCreationRequested && !imageCreationRequested' in source
    # v314: an aborted page-native SSE with a PROVISIONAL end-turn has
    # no clean EOF. Do not suppress quiet-page fail-closed for 915 seconds.
    assert 'active.networkStreamEndedWithoutTerminalAt && !captureMedia' in source
    assert '!networkTerminalAt || (active.networkTerminalTransportErrorAt' in source
    assert 'confirmedTransportTerminal(active)' in source
    assert 'internal_tool_handoff_without_media: true' in source
    assert 'if (mediaOutsideMarkdown) return node;' in rich
    assert 'if (filesOutsideMarkdown) return node;' in rich
    assert 'image_inlined_count: imageStats.inlined' in rich
    assert source.count('type: "chat.completed"') >= 2


def test_worker_probe_is_read_only_extension_observer_not_second_terminal_owner():
    manifest = json.loads(read("chrome_extension/manifest.json"))
    scripts = manifest["content_scripts"][1]["js"]
    assert scripts.index("content_rich_response_v69.js") < scripts.index(
        "content_probe_supervisor_v1.js"
    ) < scripts.index("content_request_v6.js")
    owner = read("chrome_extension/content_request_v6.js")
    probe = read("chrome_extension/content_probe_supervisor_v1.js")
    assert "probeSupervisor?.begin?.(active)" in owner
    assert '__CHAT2API_PROBE_SUPERVISOR_V1__?.observe?.(active' in owner
    assert 'type: "probe.event"' in probe
    assert "chat.completed" not in probe
    assert "chat.error" not in probe
    assert "request_pre_submit" in probe
    assert "unresolved_after_threshold" in probe
    assert owner.count('type: "chat.completed"') >= 2

def test_image_v3_and_chat_v6_flush_probe_before_terminal():
    image = read("chrome_extension/content_image_v3.js")
    chat = read("chrome_extension/content_request_v6.js")
    probe = read("chrome_extension/content_probe_supervisor_v1.js")
    manifest = json.loads(read("chrome_extension/manifest.json"))
    scripts = manifest["content_scripts"][1]["js"]
    assert scripts.index("content_probe_supervisor_v1.js") < scripts.index("content_image_v3.js")
    assert 'options: message.options || {}' in image
    assert '__CHAT2API_PROBE_SUPERVISOR_V1__?.begin?.(active)' in image
    assert '__CHAT2API_PROBE_SUPERVISOR_V1__?.observe?.(active' in image
    assert 'await globalThis.__CHAT2API_PROBE_SUPERVISOR_V1__?.capture?.(' in image
    assert 'await globalThis.__CHAT2API_PROBE_SUPERVISOR_V1__?.capture?.(' in chat
    assert 'event.type === "image.completed"' in image
    assert 'event.type === "chat.completed"' in chat
    assert '"before_terminal"' in probe
    assert "session.terminalReported = true" in probe
    # No new secondary terminal authority or request routing in the observer.
    for action in ("image.completed", "image.error", "chat.completed", "chat.error"):
        assert 'type: "' + action + '"' not in probe


def test_verified_media_handoff_intrinsic_card_still_uses_one_request_owner():
    """TX03 can expose a loaded 1254px blob preview with a sub-96px DOM box."""
    owner = read("chrome_extension/content_request_v6.js")
    rich = read("chrome_extension/content_rich_response_v69.js")
    playground = read("app/admin_playground_chat_v69.js")
    assert "const intrinsicHandoff = Boolean(imageHandoff)" in owner
    assert "active.baselinePageMedia, freshUserAnchor, intrinsicHandoff" in owner
    assert "capturePageImages(sourceMedia, {allowIntrinsic: intrinsicHandoff})" in owner
    assert "allowIntrinsic && img.complete === true" in rich
    assert "Number(img.naturalWidth) >= 256" in rich
    assert "Number(img.naturalHeight) >= 256" in rich
    assert "const keys = new Set(" in rich
    assert "oldKeys.has(candidateMediaKey(img))" in rich
    assert "trustedMediaSource(src)" in rich
    assert "media-new-image-card-found" in owner
    assert "delivered > 0 && (hasTransferableImage(captured) || hasTransferableFile(captured))" in owner
    assert 'response_terminal_source: "verified-request-media-dom-v176"' in owner
    assert "stream:false,timeout:300" not in playground
    assert 'response_format:"b64_json",n:1,timeout:600' in playground
    # No separate terminal controller was created for probe-discovered bitmaps.
    probe = read("chrome_extension/content_probe_supervisor_v1.js")
    assert 'type: "chat.completed"' not in probe
    assert 'type: "chat.error"' not in probe


def test_tx03_image_recipe_is_not_a_successful_image_terminal():
    owner = read("chrome_extension/content_request_v6.js")
    rich = read("chrome_extension/content_rich_response_v69.js")
    assert "function isLocalImageBuildCommand(value)" in owner
    assert "function isImageCreationRequest(prompt)" in owner
    assert "const imageBuildArtifact = imageCreationRequested" in owner
    assert "const intrinsicHandoff = Boolean(imageHandoff) || imageBuildArtifact" in owner
    assert "|| visibleTurnMedia || visibleTurnFiles || visibleTurnPreviews || fileCreationRequested || pageMediaFound" in owner
    assert "media_last_baseline_excluded" in owner
    assert "ChatGPT returned an image-building command, but no verified transferable image was captured" in owner
    assert "media_excluded_by_gate" in owner
    assert "excluded_by_media_gate" in rich
    assert "excluded_by_baseline" in rich
    # A read-only probe must not become another completion/error owner.
    probe = read("chrome_extension/content_probe_supervisor_v1.js")
    assert 'type: "chat.completed"' not in probe
    assert 'type: "chat.error"' not in probe


def test_tool_argument_json_cannot_be_final_and_rich_markup_stays_grouped():
    """TX03 video/reference-image request must not complete with image tool args."""
    owner = read("chrome_extension/content_request_v6.js")
    rich = read("chrome_extension/content_rich_response_v69.js")
    assert "function combinePageMediaText(prose, mediaText)" in owner
    assert "const serialized = combinePageMediaText(assistantProse, finalMedia?.text);" in owner
    assert 'const captured = [serialized, native?.text || ""].filter(Boolean).join("\\n\\n");' in owner
    assert "function isImageToolArguments(value)" in owner
    assert "const imageToolArguments = imageCreationRequested" in owner
    assert "|| imageToolArguments;" in owner
    assert "&& !internalToolPayload(networkTerminalText)" in owner
    assert "&& !internalToolPayload(networkText)" in owner
    assert "function explicitCreationIntent(prompt, subjects, stopAtClauseBoundary = false)" in owner and "参考图" in owner
    assert "const subjectScope = stopAtClauseBoundary" in owner
    assert "const captureMedia = imageHandoff" in owner
    assert "不需要|不用|不要求|不应该" in owner
    assert "function renderedCurrentRequestCandidate(active)" in owner
    assert "async function reconcileResponsesTerminal(active, networkText)" in owner
    assert "network-sse-short-unreconciled-v192" in owner
    assert "verified-short-sse-rich-dom-v192" in owner
    assert 'response_terminal_dom_reconciled: ["validated-same-turn-dom-v163"' in owner
    assert "renderedCurrentRequestCandidate(active)" in owner
    assert "same-request-rendered-dom-baseline-v191" in owner
    assert "baseline.get(node) === text.slice(-5000)" in owner
    assert 'const FILE_ANCHORS = "a[href],button[data-download-url]' in rich
    assert "recognizedFile(button)" in rich
    assert "let inline = \"\";" in rich
    # Keep one inline run without dropping the code spans recognized by the
    # capture serializer. Passing the collector does not make prose literal.
    assert "inline += inlineMarkdown(child, literal);" in rich
    assert "const markdown = blockMarkdown(node, 0, spans)" in rich
    assert "text: normalizeCapturedMarkdown(clone)" in rich
    assert ".map(cell => inlineChildren(cell)" in rich
    # Exercise the real JS serializer and parser helpers (not only static tokens).
    result = subprocess.run(
        ["node", "--test", "tests/rich_multimodal_handoff_v195.mjs",
         "tests/rich_response_code_editor_v296.mjs"],
        cwd=ROOT, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_generated_file_handoff_uses_existing_single_terminal_owner():
    owner = read("chrome_extension/content_request_v6.js")
    rich = read("chrome_extension/content_rich_response_v69.js")
    main = read("app/main.py")
    assert "function hasTransferableFile(value)" in owner
    assert "function isFileCreationRequest(prompt)" in owner
    assert "rich?.hasCandidateFile?.(mediaReplyRoot)" in owner
    assert "const serialized = combinePageMediaText(assistantProse, finalMedia?.text);" in owner
    assert 'const captured = [serialized, native?.text || ""].filter(Boolean).join("\\n\\n");' in owner
    assert "hasTransferableFile(captured)" in owner
    assert "file_inlined_count: fileStats.count" in rich
    assert "generated_files = GeneratedFileArchive(media_archive)" in main
    assert "state, raw_final, principal.key_id, state.request_id" in main
    assert "state, text, principal.key_id, request_id" in main
    assert "type: \"chat.completed\"" not in rich
    relay = read("chrome_extension/background_media_fetch_v175.js")
    assert 'type !== "chat2api.file.fetch-v188"' in relay
    assert 'credentials: "omit", redirect: "error"' in relay
    assert 'MAX_FILE_RELAY_BYTES = 4 * 1024 * 1024' in relay
    assert 'type: "chat2api.file.fetch-v188"' in rich
    assert 'const preservedProse = candidate.replace(' in owner
    assert 'return [preservedProse, imageMarkdown].filter(Boolean).join' in owner
    result = subprocess.run(
        ["node", "tests/generated_file_handoff_v196.mjs"],
        cwd=ROOT, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_tx03_short_rich_editor_drift_uses_existing_v6_single_send_terminal_owner():
    """v0.22.175 request failures must not add another click or terminal arbiter."""
    source = read("chrome_extension/content_request_v6.js")
    assert "function editorLayoutWhitespaceEvidence(observed, target, source)" in source
    assert "promptMatchEvidence(composerText(current), active)" in source
    assert 'return "rich-editor-layout-whitespace"' in source
    assert "send_prompt_nonwhitespace_equal" in source
    assert "send_prompt_layout_allowed" in source
    assert 'send_prompt_match: ready.promptMatch' in source
    assert 'send_prompt_match_source: ready.promptMatchSource' in source
    assert 'const promptMatch = renderedMatch !== "none" ? renderedMatch : contentMatch' in source
    assert 'promptMatchSource:renderedMatch!=="none"?"rendered-composer":"editor-text-content"' in source
    # The existing v6 request still owns the sole native rewrite, click and
    # chat.error completion. Telemetry and media origin remain read-only.
    assert source.count("ready.button.click()") == 1
    assert source.count("promptRepairAttempts += 1") == 1
    assert 'await rewriteDriftedDraft(active, current)' in source
    assert 'function classifySubmissionState(active)' in source
    assert 'async function submitAndConfirm(active)' in source
    assert 'async function runRequest(message)' in source
    assert 'type: "chat.error"' in source
    assert 'v5.listener = listener' in source
    result = subprocess.run(
        ["node", "tests/composer_readiness_reconcile_v126.mjs"],
        cwd=ROOT, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_inline_document_does_not_create_second_terminal_or_media_owner():
    owner = read("chrome_extension/content_request_v6.js")
    server = read("app/main.py")
    assert "if (inlineOnly && noDownloads) return false;" in owner
    assert "return explicitCreationIntent(prompt," in owner
    assert 'const fileCreationRequested = isFileCreationRequest(active.prompt);' in owner
    assert 'networkTerminalText && !captureMedia' in owner
    assert 'type: "chat.completed"' in owner
    assert "long_text_requested=long_text_requested" in server
    assert "server_effective_timeout_seconds" in server


def test_r06_browser_dispatch_stages_are_diagnostic_only_and_precede_response_start():
    owner = read("chrome_extension/content_request_v6.js")

    assert "async function runDispatchStage(active, stage, task, composerWaitEvidence)" in owner
    assert 'await runDispatchStage(active, "write_prompt", async () => {' in owner
    assert "await writePrompt(active, prompt);" in owner
    assert 'await runDispatchStage(active, "submit_and_confirm", () => submitAndConfirm(active));' in owner
    assert "request_v6_dispatch_stage_evidence_v1" in owner
    assert "request_v6_dispatch_to_response_started_ms" in owner
    assert "request_v6_dispatch_submit_click_elapsed_ms" in owner

    # The extra stage markers are evidence only: they do not add a send path,
    # change response classification, or acquire a terminal transition.
    submit = owner[owner.index("async function submitAndConfirm(active)"):]
    assert submit.count("ready.button.click()") == 1
    assert "async function runRequest(message)" in owner
    assert 'type: "chat.started"' in owner
    assert 'type: "chat.completed"' in owner
    assert 'type: "chat.error"' in owner

def test_r06_diagnostic_delivery_cannot_become_a_pre_send_latency_gate():
    owner = read("chrome_extension/content_request_v6.js")
    helper = owner[
        owner.index("function reportDispatchStage(active, elapsed)"):
        owner.index("function dispatchEnter(element)")
    ]
    assert 'void diagnostic(active, "dispatch-stage"' in helper
    assert 'await diagnostic(active, "dispatch-stage"' not in helper
    assert 'reportDispatchStage(active, startedElapsed)' in helper
    assert 'reportDispatchStage(active, dispatchElapsedMs(active, completedAt))' in helper


def test_roleless_anchor_observation_is_error_only_and_cannot_authorize_completion():
    owner = read("chrome_extension/content_request_v6.js")
    key = "response_recovery_roleless_last_anchor_state_v1"
    assert owner.count(key) == 1
    # Only a previously verified structured capture can postpone this
    # error; the roleless anchor remains an observation, never success proof.
    guard = owner.index("if (!structuredSettlementPending && unverifiedNetworkFailureReady(active, Date.now(), upstreamStillWorking(),")
    event_end = owner.index("        return;\n      }", guard)
    event = owner[guard:event_end]
    assert 'type: "chat.error"' in event
    assert 'error_code: "network_stream_unverified_terminal"' in event
    assert key + ": latestRolelessAnchorStateForFailure(active, current)" in event
    assert 'type: "chat.completed"' not in event
    lookup_start = owner.index("  function latestRolelessAnchorStateForFailure(")
    lookup_end = owner.index("  function verifiedRolelessRichAbortCandidate(", lookup_start)
    lookup = owner[lookup_start:lookup_end]
    assert "evidence.streamId !== active.networkStreamResponseId" in lookup
    assert "evidence.streamId !== active.networkUnverifiedStreamId" in lookup
    assert "evidence.node !== current?.latest" in lookup
    assert "!current.latest?.isConnected" in lookup
    assert '&& rolelessAnchorState === "matched"' in owner


def test_structured_abort_stability_window_preserves_request_v6_final_authority():
    source = read("chrome_extension/content_request_v6.js")
    assert "structuredAbortSettlementWindow" in source
    assert "deadlineAt:Math.min(now + 20000,hardDeadline)" in source
    assert "if (previous) return previous" in source
    assert "!structuredSettlementPending && unverifiedNetworkFailureReady" in source
    # The failure delay cannot grant completion: the same strict capture and
    # fresh native revision/identity/action/stream ACK remain mandatory.
    start = source.index("const nativeIdentityAbort = ")
    end = source.index("// v200:", start)
    recovery = source[start:end]
    assert "structuredNativeCaptureMatches(structure,finalCaptureText)" in recovery
    assert "structuredNativeAckMatches(active,structure,nativeIdentityAbortStructuredAck)" in recovery
    assert "finalIdentity.node!==scope" in recovery
    assert "freshStructure?.action!==structure.action" in recovery
    assert "nativeFinalCaptureCommitted!==true" in recovery
    assert 'type:"chat.completed",request_id:active.requestId,text:finalText' in recovery
