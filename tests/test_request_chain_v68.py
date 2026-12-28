from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
import subprocess

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient

from app.admin_auth import SESSION_COOKIE
from app.api_key_console_v68_patch import ADMIN_ASSET, PATCH_REVISION, install_api_key_console_v68_patch
from app.api_keys import ApiKeyStore


ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_multimodal_v68_is_loaded_before_legacy_v4_and_owns_same_runtime_key():
    manifest = read("chrome_extension/manifest.json")
    source = read("chrome_extension/content_multimodal_v68.js")
    assert manifest.index('"content_multimodal_v68.js"') < manifest.index('"content_multimodal_v4.js"')
    assert 'const KEY = "__CHAT2API_MULTIMODAL_V4__"' in source
    assert 'const CONTROLLER = "multimodal-v4-r68"' in source
    assert "const REVISION = 68" in source
    assert 'strategy: "file-input"' in source
    assert 'strategy: "composer-paste"' in source
    assert 'strategy: "composer-drop"' in source
    assert "fresh-after-upload-menu" in source
    assert "Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, \"files\")" in source
    assert 'attachment_strategy_fallback_v68: true' in source
    # Production's failure had no chip, preview, input consumption or mutations.
    # A zero-signal direct file-input attempt must therefore fall through to a
    # genuinely distinct composer injection strategy instead of waiting 45s again.
    assert "zeroSignal" in source
    assert "uploadBusy()" in source
    assert "dispatchPaste(file)" in source
    assert "dispatchDrop(file)" in source


def test_routed_dispatch_failure_delegates_lifecycle_to_v30_router_authority():
    source = read("chrome_extension/conversation_dispatch.js")
    assert "async function publishRoutedDispatchFailure" in source
    assert "const router = globalThis.__CHAT2API_CONVERSATION_ROUTING_V1__" in source
    assert 'typeof router?.failRequest === "function"' in source
    assert "await router.failRequest(requestId" in source
    assert "route_retired_by_authority_v30: routeRetired" in source
    assert "routed_dispatch_terminal_v58: true" in source
    assert "const sent = await trySendSocket(event)" in source
    assert "state.requestTabs.delete(requestId)" in source
    # Transport no longer owns route/window mutation.
    assert "route.inflight_request_id = null" not in source
    assert "activeRequests.delete(id)" not in source
    assert "chrome.windows.remove" not in source



def test_request_v6_cancellation_fence_and_ack_have_single_dispatch_authority():
    entry = read("chrome_extension/background_entry.js")
    dispatch = read("chrome_extension/conversation_dispatch.js")
    model = read("chrome_extension/model_routing_v2.js")
    background = read("chrome_extension/background.js")
    content = read("chrome_extension/content_request_v6.js")

    # The actually loaded model wrapper can send a chat request directly;
    # protecting only the legacy background handler is not sufficient.
    assert entry.index('"model_routing_v2.js"') < entry.index('"conversation_dispatch.js"')
    handler = dispatch[dispatch.index("handleServerMessage = async function handleConversationAwareServerMessage"):]
    assert handler.index("waitingChat.cancelRequested = true") < handler.index("return enqueueDispatch(async () =>")
    assert "pendingChat?.cancelRequested && !pendingChat.contentSendAttempted" in handler
    assert "pendingChat.contentSendAttempted = true" in handler
    assert "publishRoutedDispatchFailure(message,cancelled,true)" in handler
    assert 'cancelledBeforeContent ? "chat.cancelled" : terminalTypeFor(message)' in dispatch

    for source in (model, background):
        guard = source.index("message.__chat2api_before_content_send();")
        physical = source.index('type: "chat2api.request"', guard)
        ack = source.index("worker_content_dispatch_ack_v1", physical)
        acceptance = source[physical:ack]
        assert 'response.controller === "request-v6"' in acceptance
        assert "!response.reroute_pending" in acceptance
        assert "response.request_id === message.request_id" in acceptance
        assert "background-tabs-sendMessage-request-v6" in source[ack:ack+300]

    cancel = background[background.index('if (message.type === "chat.cancel")'):
                        background.index("async function pair(")]
    assert '"matched-active-request"' in cancel
    assert '"not-active"' in cancel
    assert '"delivery-failed"' in cancel
    assert 'type: "chat.cancelled"' not in cancel
    assert 'type:"chat.cancelled"' not in cancel
    listener = content[content.index('if (message.type === "chat2api.cancel")'):]
    assert "state.active.requestId === message.requestId" in listener
    assert "matched_request: matched" in listener


def test_request_v6_submit_and_visibility_recovery_are_request_scoped():
    request = read("chrome_extension/content_request_v6.js")
    dispatch = read("chrome_extension/conversation_dispatch.js")
    assert "readySamples<2" in request
    assert 'const pageVisibilityState = String(document.visibilityState || "unknown")' in request
    assert 'pageVisibilityState !== "visible" || !pageHasFocus' in request
    assert "submit_page_visibility_state: ready.pageVisibilityState" in request
    assert 'type:"chat2api.page.visibility.recover"' in request
    assert "async function recoverRequestPageVisibility(requestId, senderTabId)" in dispatch
    assert "another-request-holds-worker-visibility-lease" in dispatch
    assert "worker-window-no-longer-foreground" in dispatch
    assert "worker-window-minimized-or-unavailable" in dispatch



def test_composer_wait_diagnostics_use_request_v6_existing_stage_authority():
    request = read("chrome_extension/content_request_v6.js")
    dispatch = request[request.index("async function runRequest(message)"):]
    acquire = dispatch[dispatch.index("const composerWaitEvidence = {};"):
                       dispatch.index("active.uiMutationLease = uiMutationLease;")]
    assert 'await runDispatchStage(active, "wait_for_composer"' in acquire
    assert 'active.requestId, "request-compose-submit", waitMs' in acquire
    assert "() => active.cancelled || state.active !== active, composerWaitEvidence" in acquire
    assert "}, composerWaitEvidence);" in acquire
    assert 'if (!uiMutationLease) throw new Error' in acquire
    assert dispatch.index("active.uiMutationLease = uiMutationLease;") < dispatch.index(
        'await runDispatchStage(active, "write_prompt"'
    )

    stages = request[request.index("  function reportDispatchStage("):
                     request.index("  function dispatchEnter(element)")]
    assert 'void diagnostic(active, "dispatch-stage"' in stages
    assert "await diagnostic(" not in stages
    assert stages.count("composer_wait_v1: { ...composerWaitEvidence }") == 2


def test_responses_terminal_reconciliation_remains_inside_request_v6_authority():
    request = read("chrome_extension/content_request_v6.js")
    network = read("chrome_extension/content_network_stream_recovery_v55.js")
    assert "async function reconcileResponsesTerminal(active, networkText)" in request
    assert "candidateState.isNew && candidateState.latest" in request
    assert "completeResponsesBridgeDocument(candidate)" in request
    assert 'source: "validated-same-turn-dom-v163"' in request
    assert 'type: "chat.completed"' in request
    assert 'type: "chat.completed"' not in network


def test_request_v6_worker_terminal_error_codes_reach_broker_and_responses_contract():
    request = read("chrome_extension/content_request_v6.js")
    broker = read("app/broker.py")
    responses = read("app/responses_v108_patch.py")
    assert 'error_code: "response_boundary_unverified"' in request
    assert 'error_code: "network_stream_unverified_terminal"' in request
    assert "def _worker_terminal_error_provenance(" in broker
    assert '"network_unverified_fail_closed_after_page_idle"' in broker
    assert '"worker_error_context": _worker_error_context(diagnostics)' in responses
    assert '"network_unverified_fail_closed_after_page_idle"' in responses



def build_api_key_app(tmp_path: Path) -> tuple[FastAPI, ApiKeyStore]:
    app = FastAPI()
    store = ApiKeyStore(tmp_path, "test-data-secret")
    app.state.api_keys = store
    app.state.settings = SimpleNamespace(api_key="master-secret")

    class Sessions:
        def authenticate(self, token):
            return token == "session-ok"

    app.state.admin_sessions = Sessions()

    @app.get("/admin")
    async def admin():
        return HTMLResponse("<html><body>console</body></html>")

    install_api_key_console_v68_patch(app)
    return app, store


def test_api_key_settings_endpoint_edits_name_and_scopes(tmp_path: Path):
    app, store = build_api_key_app(tmp_path)
    created, _token = asyncio.run(store.create("Old name"))
    key_id = created["key_id"]
    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE, "session-ok")
        response = client.patch(
            f"/api/admin/keys/{key_id}/settings",
            json={"name": "  新令牌名称  ", "scopes": ["chat", "files"]},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["revision"] == PATCH_REVISION == 68
        assert payload["data"]["name"] == "新令牌名称"
        assert payload["data"]["scopes"] == ["chat", "files"]
        assert store.keys[key_id].scopes == ["chat", "files"]

        empty = client.patch(f"/api/admin/keys/{key_id}/settings", json={"scopes": []})
        assert empty.status_code == 422


def test_api_key_editor_asset_is_injected_and_uses_chinese_permissions(tmp_path: Path):
    app, _store = build_api_key_app(tmp_path)
    with TestClient(app) as client:
        html = client.get("/admin").text
        assert f'<script src="{ADMIN_ASSET}"></script>' in html
        script = client.get(ADMIN_ASSET).text

    for label in ("管理员", "对话", "模型列表", "文件", "图片生成", "音频/语音"):
        assert label in script
    assert 'data-api-key-edit="${action}"' in script
    assert 'iconButton("name", row.key_id, "修改令牌名称")' in script
    assert 'iconButton("scopes", row.key_id, "编辑权限")' in script
    assert "修改令牌名称" in script
    assert "编辑权限" in script
    assert 'usable ? "可用" : row?.quota_exhausted ? "额度耗尽" : "停用"' in script
    assert 'iconButton("quota", row.key_id, "设置 Token 额度")' in script
    assert "至少保留一个权限" in script
    assert "MutationObserver" not in script
    assert "setInterval(" not in script


def test_v68_javascript_syntax():
    for path in (
        "chrome_extension/content_multimodal_v68.js",
        "chrome_extension/conversation_dispatch.js",
        "app/admin_api_key_editor_v68.js",
    ):
        result = subprocess.run(["node", "--check", str(ROOT / path)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


def test_entry_installs_api_key_console_after_worker_presentation():
    entry = read("app/entry.py")
    assert "install_api_key_console_v68_patch(app)" in entry
    assert entry.index("install_worker_presentation_v64_patch(app)") < entry.index("install_api_key_console_v68_patch(app)")



def test_v638_media_terminal_integrity_does_not_create_a_second_terminal_owner():
    source = read("chrome_extension/content_request_v6.js")
    manifest = read("chrome_extension/manifest.json")
    assert 'function mediaTerminalPayloadIntegrity(text)' in source
    assert "mediaTerminalPayloadIntegrity(captured)" in source
    assert source.index("mediaTerminalPayloadIntegrity(captured)") < source.index(
        'responseStarted = await ensureResponseStarted(active, responseStarted, "verified-media-dom-v176")'
    )
    assert 'media_terminal_integrity:"retry"' in source
    assert 'imageCandidate=""' in source
    assert 'await emit({\n              type: "chat.completed"' in source
    assert source.count('response_terminal_source: "verified-request-media-dom-v176"') == 1
    assert manifest.index('"content_native_content_v1.js"') < manifest.index('"content_request_v6.js"')
    assert "native_capture_failure:String(active.nativeCaptureFailure || \"\")" in source


def test_v639_native_sidecar_requires_committed_server_ack_without_terminal_authority():
    background = read("chrome_extension/background.js")
    observer = read("chrome_extension/content_native_content_v1.js")
    backend = read("app/main.py")
    controller = read("chrome_extension/content_request_v6.js")
    assert "chat2api.native.ack" in background
    assert "chat.native.ack" in background
    assert "chat.native.ack" in backend
    assert 'message_type in {"chat.native.chunk", "chat.native.snapshot"}' in backend
    assert 'type:"chat2api.native.ack"' in observer
    assert "reply?.committed === true" in observer
    # Every chunk must be accepted; only the final ACK can prove commit.
    assert "if (reply?.ok !== true) return reply;" in observer
    assert "reply?.committed === true" in observer
    assert "active.nativeTransferInFlight !== transfer" in observer
    assert "native_snapshot_server_committed" in backend
    assert "native_transport_ack_error" in controller
    assert 'response_terminal_source: "verified-request-media-dom-v176"' in controller
    # This observer can neither emit a terminal nor manufacture media URLs.
    assert 'type:"chat.completed"' not in observer
    # Both data URI prefixes are exclusively used with locally encoded
    # canvas pixels. JPEG is the bounded independent fallback, not a
    # DOM-provided image URL or a terminal-authority source.
    assert observer.count('"data:image/') == 2
    assert 'output.toDataURL("image/png")' in observer
    assert 'uri.startsWith("data:image/png;base64,")' in observer
    assert 'state.output.toDataURL("image/jpeg",quality)' in observer
    assert 'uri.startsWith("data:image/jpeg;base64,")' in observer
    assert 'data=uri.slice(23)' in observer
    assert 'data.length>699052' in observer
    assert 'return {tag:"canvas_raster",png,width:output.width,height:output.height,surface_id:surfaceId}' in observer

def test_v639_never_returns_ordinal_or_dimension_guessed_image_assets():
    backend = read("app/main.py")
    # SHA-verified mapping legitimately uses the same list comprehension;
    # only *unverified* dimensions/ordinals must be excluded.
    assert 'if candidates["status"] == "verified-sha256":' in backend
    mapping = backend.split('if candidates["status"] == "verified-sha256":', 1)[1].split(
        'result = {**snapshot', 1)[0]
    assert 'visible_assets = [assets[index] for index in candidates["indices"]]' in mapping
    assert 'elif ordinal:' not in mapping
    assert 'elif candidates["status"] == "unique-dimensions-unverified":' not in mapping
    assert mapping.count('visible_assets = []') == 2


def test_v640_native_observer_does_not_replace_request_v6_terminal_owner():
    source = read("chrome_extension/content_request_v6.js")
    broker = read("app/broker.py")
    background = read("chrome_extension/background.js")
    assert 'active.nativeCaptureAttempted = true;' in source
    assert '"native-observer-not-loaded"' in source
    assert 'native_observer_loaded:active.nativeObserverLoaded === true' in source
    assert 'native_capture_failure:String(active.nativeCaptureFailure || "")' in source
    assert '"native_capture_attempted"' in broker
    assert '"native_transport_ack_error"' in broker
    assert 'event?.snapshot?.revision : event?.revision' in background
    assert source.count('response_terminal_source: "verified-request-media-dom-v176"') == 1
    # Native observer status is a sidecar diagnostic, never a competing terminal.
    observer = read("chrome_extension/content_native_content_v1.js")
    assert 'type:"chat.completed"' not in observer



def test_v641_native_final_sidecar_has_revision_truth_not_second_terminal_owner():
    controller = read("chrome_extension/content_request_v6.js")
    observer = read("chrome_extension/content_native_content_v1.js")
    backend = read("app/main.py")
    broker = read("app/broker.py")
    assert "native_final_capture_committed:active.nativeFinalCaptureCommitted === true" in controller
    assert "active.nativeFinalCaptureCommitted = false;" in observer
    # Finality is recorded only inside the server-committed ACK branch.
    assert "if (reply?.ok === true && reply?.committed === true)" in observer
    assert "active.nativeFinalCaptureCommitted = final;" in observer
    assert observer.index("if (reply?.ok === true && reply?.committed === true)") < observer.index("active.nativeFinalCaptureCommitted = final;")
    assert 'state.diagnostics["native_snapshot_terminal_complete"] = bool(' in backend
    assert 'native.get("revision") == state.diagnostics.get("native_capture_revision")' in backend
    assert '"native_final_capture_committed"' in broker
    assert '"native_structural_max_children"' in broker
    assert 'type:"chat.completed"' not in observer
    assert controller.count('response_terminal_source: "verified-request-media-dom-v176"') == 1



def test_v642_native_page_locator_is_bounded_metadata_and_not_second_terminal():
    source = read("chrome_extension/content_request_v6.js")
    broker = read("app/broker.py")
    tool = read("scripts/native_page_diagnostic_v1.py")
    controller = read("scripts/linux_worker_device_controller.py")
    assert "native_chatgpt_conversation_url:nativeConversationUrl" in source
    assert 'p?.protocol === "https:"' in source
    assert 'String(p.origin)+path' in source
    assert '"native_chatgpt_conversation_url"' in broker
    assert 'native_page_tool_control.execute(' in controller
    assert 'Page.captureScreenshot' in tool
    assert 'Page.navigate' not in tool
    assert "chat.completed" not in tool
    assert "chat.error" not in tool
    assert source.count('response_terminal_source: "verified-request-media-dom-v176"') == 1
    # The original request-v6 emit() still solely owns business completion.
    assert 'if (event?.type === "chat.completed" && active)' in source


def test_v643_native_history_tool_never_changes_business_terminal_and_has_strict_origin():
    request = read("chrome_extension/content_request_v6.js")
    script = read("scripts/native_page_diagnostic_v1.py")
    server = read("app/native_page_diagnostic_api.py")
    policy = read("app/worker_probe_ui_patch.py")
    history = read("app/request_history_v94_patch.py")
    assert "data-chat2api-native-request-id" in request
    assert "native_chatgpt_conversation_url" in request
    assert "Page.navigate" not in script
    assert "chrome_history_candidates" in script
    assert "reference_matches" in script
    assert "history_candidate_count" in script
    assert "native_page_start" in server
    assert "app.state.telemetry.get(request_id)" in server
    assert "workerProbePolicyDetails" in policy
    assert "workerToolsPolicyRows" in policy
    assert "requestHistoryContextCopy(" in history
    assert "event,requestId,r?.diagnostics?.native_chatgpt_conversation_url" in history
    assert "chat.completed" not in script
    assert request.count('response_terminal_source: "verified-request-media-dom-v176"') == 1



def test_v644_diagnosis_one_input_and_native_history_context_copy_contract():
    ui=read("app/worker_probe_ui_patch.py")
    javascript=read("app/admin_worker_tools_v1.js")
    history=read("app/request_history_v94_patch.py")
    server=read("app/native_page_diagnostic_api.py")
    collector=read("scripts/native_page_diagnostic_v1.py")
    worker=read("chrome_extension/content_request_v6.js")
    assert 'id="nativePageRequestId"' in ui
    assert 'id="nativePageConversationUrl"' not in ui
    assert 'nativePageUrlPattern.test(target)' in javascript
    assert 'body: {worker_id, target, show_tab}' in javascript
    assert 'target_type' in server and 'url-only-unbound' in server
    assert '"req_diag_"+job_id' in server
    assert '"url-only-unbound" if args.request_id.startswith("req_diag_")' in collector
    assert '复制原生 ChatGPT 地址' in history
    assert 'requestHistoryCopyNativeUrl(requestId,knownNativeUrl)' in history
    assert 'native_chatgpt_conversation_url' in history
    assert 'rememberNativeConversationUrl(active);' in worker
    assert worker.count('response_terminal_source: "verified-request-media-dom-v176"')==1


def test_v260_native_scope_binding_keeps_single_terminal_owner_and_rejects_partial_dom():
    source = read("chrome_extension/content_request_v6.js")
    assert "function bindNativeReplyScope(active, phase" in source
    assert 'bindNativeReplyScope(active, "terminal")' in source
    assert 'bindNativeReplyScope(active, "progress")' in source
    assert "active.baselineCapturedAt > active.submitStartedAt" in source
    assert "active.networkObservedAt || 0" in source
    assert "active.baselineFinishActions.has" in source
    assert "if (selectedScopes.size !== 1) return gate(" in source
    assert "roleless?.rolelessRichVerified === true" in source
    assert 'active.options?.mode === "voice"' in source
    assert 'native-reply-scope-unverified' in source
    assert "if (!requestScopeBound && !rolelessBound)" in source
    assert "native_reply_scope_verified" in source
    assert "active.nativeVerifiedReplyScope?.isConnected" in source
    assert 'type: "chat.completed"' in source
    assert "request-v6" in source



def test_v286_native_multi_toolbar_node_regression():
    """Execute the full mocked DOM positive/negative gates, not just source strings."""
    result = subprocess.run(
        ["node", "tests/request_scoped_native_reply_binding_v260.mjs"],
        cwd=ROOT, capture_output=True, text=True, check=False, timeout=25,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "v260 request-bound native ownership" in result.stdout


def test_v289_large_rich_boundary_scans_only_independent_nodes():
    """4.8k owned answer children must not overflow; unowned overflow rejects."""
    result = subprocess.run(
        ["node", "tests/rich_boundary_outside_candidate_v289.mjs"],
        cwd=ROOT, capture_output=True, text=True, check=False, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "rich DOM 4800-node contained vs unowned overflow" in result.stdout


def test_native_shared_message_identity_v291_win_and_request_regression():
    """Actual shared JS + request-v6 binder with synthetic Windows 8-image/3-table fixtures."""
    result = subprocess.run(
        ["node", "tests/native_shared_message_identity_v291.mjs"],
        cwd=ROOT, capture_output=True, text=True, check=False, timeout=40,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "v291 shared Windows/request native identity" in result.stdout



def test_r05_short_reply_stability_provenance_uses_single_request_v6_policy():
    """Contract guard: no second terminal clock or stale fixed 8s label."""
    request = read("chrome_extension/content_request_v6.js")
    assert "function abortedReplyStableThreshold(rendered)" in request
    assert "shortReplyStabilityPolicy?.requiredStableMs(rendered) ?? 8000" in request
    assert request.count("${abortedReplyStableThreshold(rendered)}ms-stable") == 4
    assert "+8s-stable" not in request
    assert "response_terminal_required_stable_ms: abortedReplyStableThreshold(rendered)" in request
    assert "response_terminal_stable_ms: abortedReplyStableElapsedMs(abortedRenderedCandidateSince)" in request


def test_final_citation_metadata_is_attached_by_the_single_request_v6_terminal_owner():
    request = read("chrome_extension/content_request_v6.js")
    native_stream = read("chrome_extension/content_native_tool_stream_v63.js")
    assert "const requestOwned=requestState?.requestId===requestId" in native_stream
    assert "requestState.nativeCitationMetadata={references}" in native_stream
    assert "requestState.nativeCitationText=bounded(detail?.text,1_000_000)" in native_stream
    assert 'event?.type === "chat.completed" && active?.nativeCitationMetadata' in request
    assert "metadata: {" in request
    assert "...active.nativeCitationMetadata" in request
    assert "nativeCitationTextMatch" in request
    assert "native_citation_text_match: nativeCitationTextMatch" in request


def test_v291_native_identity_aborted_sse_recovery_has_explicit_terminal_and_final_ack():
    request = read("chrome_extension/content_request_v6.js")
    assert "function verifiedNativeIdentityAbortedShortCandidate(active,current,generating)" in request
    assert 'active.nativeMessageIdentityReason!=="verified-native-message-id"' in request
    assert 'error!=="network-observer-read-AbortError"' in request
    assert '"sse-protocol-complete","sse-done-marker"' in request
    assert "streamId!==String(active.networkStreamResponseId||\"\")" in request
    assert "streamId!==String(active.networkUnverifiedStreamId||\"\")" in request
    assert "shortRolelessSourceOverlap(text,terminalText)" in request
    assert "shortRolelessSourceOverlap(text,observed)" in request
    assert "abortedReplyStableSince(nativeIdentityAbortCandidateSince" in request
    assert "await Promise.race([" in request
    assert "const nativeIdentityAbortFinalCaptureRetryMs = 5000;" in request
    assert "const nativeIdentityAbortFinalCaptureTimeoutMs = 8000;" in request
    # The ordinary short-reply timeout remains 8s; only an exact structured
    # stream may shorten it to its remaining non-renewable settlement budget.
    assert "delay(structure && nativeIdentityAbortSettlement?.streamId === nativeIdentityAbort.streamId" in request
    assert "Math.min(nativeIdentityAbortFinalCaptureTimeoutMs," in request
    assert "Math.max(1,nativeIdentityAbortSettlement.deadlineAt-Date.now())" in request
    assert ": nativeIdentityAbortFinalCaptureTimeoutMs)" in request
    assert "active.nativeFinalCaptureCommitted!==true" in request
    assert "active.nativeChunkComplete!==true" in request
    assert "verified-aborted-sse-native-message-id-v291" in request
    assert "response_integrity_evidence:structure" in request
    assert '"explicit-sse-terminal+unique-native-message-id+4.5s-stable+committed-final-snapshot-ack"' in request
    assert '"explicit-sse-terminal+unique-native-message-id+ordered-structured-markdown+external-reply-action+stable+committed-final-snapshot-ack"' in request
    assert request.index("verified-aborted-sse-native-message-id-v291") < request.index(
        "unverifiedNetworkFailureReady(active, Date.now()"
    )
    assert "return explicitCreationIntent(prompt," in request
    image_intent = request.split("function isImageCreationRequest(prompt)", 1)[1].split(
        "function isLocalImageBuildCommand", 1
    )[0]
    assert image_intent.rstrip().endswith("true);\n  }")


def test_roleless_current_ui_structured_abort_uses_turn_boundary_and_same_stream_proof():
    request = read("chrome_extension/content_request_v6.js")
    regression = read("tests/native_compact_structured_abort_v291.mjs")
    assert "const rolelessProof = structured" in request
    assert "verifiedRolelessRichAbortCandidate(active,current)" in request
    assert "rolelessProof?.rolelessRichVerified" in request
    assert "&& !rolelessIdentity" in request
    assert "const sourceTextLimit=structured ? 220 : 180" in request
    assert "verified-roleless-turn-structured-aborted-sse-v1" in request
    assert "structuredNativeSourceCovers(proof.expected,active.networkTerminalText)" in request
    assert "structuredNativeSourceCovers(proof.expected,active.networkObservedText)" in request
    assert "safeKatexMath" in request
    assert 'annotation.getAttribute("encoding")!=="application/x-tex"' in request
    assert "structured-coverage-math-unsafe" in request
    assert "math-inline:" in request and "math-block:" in request
    assert "math:true" in regression
    assert "const compactPlain=" in request
    assert "structured-coverage-plain-text" in request
    assert "plainOnly:true" in regression
    assert "rolelessIdentity:true" in regression
    assert "without an external reply-level toolbar remains fail-closed" in regression


def test_nonstream_worker_error_persists_terminal_with_original_prompt_mode():
    """8112: Broker released chat.error, but a NameError left history running."""
    import ast
    tree = ast.parse(read("app/main.py"))
    handlers = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.ExceptHandler)
        and isinstance(node.type, ast.Name) and node.type.id == "RuntimeError"
        and any(isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
                and child.func.id == "record_request" for child in ast.walk(node))
    ]
    matching = []
    for handler in handlers:
        for node in handler.body:
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Await):
                call = node.value.value
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "record_request":
                    if any(k.arg == "stream" and isinstance(k.value, ast.Constant)
                           and k.value.value is False for k in call.keywords):
                        matching.append(call)
    assert len(matching) == 1
    mode = next(k.value for k in matching[0].keywords if k.arg == "prompt_mode")
    assert isinstance(mode, ast.Attribute) and mode.attr == "prompt_mode"
    assert isinstance(mode.value, ast.Name) and mode.value.id == "body"


def test_aborted_capture_scope_is_bound_to_current_request_and_all_stream_ids():
    source = read("chrome_extension/content_request_v6.js")
    start = source.index("function readAbortedCaptureScopeObservation(")
    end = source.index("\n  }", start) + 4
    script = source[start:end] + """
const assert = require("node:assert/strict");
const scope = {isConnected:true};
const active = {requestId:"req", networkStreamResponseId:"s", networkUnverifiedStreamId:"s",
                networkTerminalStreamId:"s", nativeVerifiedReplyScope:scope};
let reads = 0;
const observed = {requestId:"req", streamId:"s", requestScope:scope,
                  inspect() { reads++; return {parts:1}; }};
const readScope = changes => readAbortedCaptureScopeObservation({...active,...changes}, observed);
assert.deepEqual(readScope({}), {parts:1});
for (const key of ["requestId","networkStreamResponseId","networkUnverifiedStreamId","networkTerminalStreamId"])
  assert.equal(readScope({[key]:"other"}), null);
assert.equal(readScope({cancelled:true}), null);
assert.equal(readScope({nativeVerifiedReplyScope:{isConnected:true}}), null);
scope.isConnected = false;
assert.equal(readScope({}), null);
assert.equal(reads, 1);
"""
    subprocess.run(["node", "-e", script], check=True, timeout=10)


def test_roleless_terminal_owns_exact_literal_capture_and_rejects_partial_text():
    subprocess.run(["node", "tests/roleless_rich_terminal_v246.mjs"],
                   cwd=ROOT, check=True, timeout=30)


def test_structured_native_abort_remains_inside_existing_v291_terminal_owner():
    request = read("chrome_extension/content_request_v6.js")
    proof = request[request.index("  function nativeCompactStructuredMarkdown("):
                    request.index("  function verifiedNativeIdentityAbortedShortCandidate(")]
    assert 'type:"chat.completed"' not in proof
    assert 'type: "chat.completed"' not in proof
    assert "scope.contains(button)" in proof
    assert "current.latest.contains(button)" in proof
    assert "canonical(source)===desired" in proof

    owner = request[request.index("const nativeIdentityAbort ="):
                    request.index("} else if(!nativeIdentityAbort || structuredSettlementExpired)")]
    assert "if(nativeIdentityAbort && !structuredSettlementExpired" in owner
    assert "nativeIdentityAbortSettlement.deadlineAt-Date.now()" in owner
    assert "if (structure && nativeIdentityAbortSettlement?.streamId === nativeIdentityAbort.streamId" in owner
    assert "Date.now() >= nativeIdentityAbortSettlement.deadlineAt" in owner
    expired = request[request.index("} else if(!nativeIdentityAbort || structuredSettlementExpired)"):
                      request.index("// v200:")]
    assert '"structured-settlement-budget-expired"' in expired
    assert 'nativeIdentityAbortCandidate=""' in expired
    assert "nativeIdentityAbortCandidateSince=null" in expired
    assert owner.count('type:"chat.completed"') == 1
    assert request.count('response_terminal_source:"verified-aborted-sse-native-message-id-v291"') == 1
    terminal = owner.index('type:"chat.completed"')
    final_recheck = owner.index("const finalCapture=await finalNodeText(")
    assert owner.index("native.capture(active,true)") < final_recheck < terminal
    assert owner.index("Number(active.nativeRevision||0)>previousRevision") < final_recheck
    recheck = owner[final_recheck:terminal]
    for guard in (
        "structuredNativeCaptureMatches(structure,finalCaptureText)",
        "structuredNativeAckMatches(active,structure,nativeIdentityAbortStructuredAck)",
        "freshStructure?.scope!==scope",
        "freshStructure?.action!==structure.action",
        "freshStructure?.responseBodyId!==structure.responseBodyId",
        "finalIdentity.candidate_count!==1",
        "active.networkTerminalStreamId",
        "active.networkUnverifiedStreamId",
    ):
        assert guard in recheck
    assert "continue;" in recheck


def test_native_scope_projection_never_captures_outer_wrapper_or_bypasses_terminal_contract():
    request = read("chrome_extension/content_request_v6.js")
    start = request.index("  function isPureNativeSelectionWrapper(")
    end = request.index("  function verifiedNativeIdentityAbortedShortCandidate(", start)
    geometry = request[start:end]
    for guard in (
        "heading.nextElementSibling!==candidate", "wrapper.tagName!==\"DIV\"",
        "wrapper.getAttributeNames()", "wrapper.childNodes",
        "projectionVisible(wrapper)", "Number.isFinite(opacity) && opacity>0",
        "active.baselineRolelessHeadings.has(heading)",
        "scope.closest", "candidate.closest", "depth<16",
        'forbidden.length===1 && forbidden[0]==="data-response-body"',
        "wrapper!==candidate || child!==scope", "active.nativeVerifiedReplyScope!==scope",
        'wrapper.getAttribute("data-response-body")!==selectionId',
        "bodyOwners.length!==1", "selectionOwners.length!==1", "nestedSelections.length!==1",
    ):
        assert guard in geometry
    proof = request[end:request.index("  // v246:", end)]
    assert "identity.heading!==current.rolelessHeading" in proof
    assert 'identity.id!==current.latest.getAttribute("data-response-body")' in proof
    assert "node:projection?scope:current.latest" in proof
    assert "structuredNativeSourceCovers(proof.expected,active.networkTerminalText)" in proof
    assert "structuredNativeSourceCovers(proof.expected,active.networkObservedText)" in proof
    checkpoint = request[request.index("  function exactNativeFailureCheckpoint("):start]
    assert "recheck.heading !== current.rolelessHeading" in checkpoint
    assert "&& isPureNativeSelectionWrapper(active,current,scope,reason=>" in checkpoint
    assert '"checkpoint-wrapper-projection-"+(projectionFailure||"unverified")' in checkpoint
    assert '"structured-wrapper-projection-"+(projectionFailure||"unverified")' in proof
    assert 'type:"chat.completed"' not in geometry + proof + checkpoint
    # Source-driven Node fixtures execute exact ownership behavior, including
    # nested projection with modern wrappers, stale/new streams and final ACK.
    for suite in ("native_compact_structured_abort_v291.mjs", "native_provisional_checkpoint_v1.mjs"):
        subprocess.run(["node", "tests/" + suite], cwd=ROOT, check=True, timeout=30)



def test_native_turn_toolbar_and_stream_table_keep_exact_proof_boundaries():
    source = read("chrome_extension/content_request_v6.js")
    assert 'owner.matches?.("div[data-talvt-turn-state]")' in source
    assert "exactPriorUserHeading && block===userHeading" in source
    assert 'userHeading.getAttribute("data-conversation-role")==="user"' in source
    assert "turnFollows(userHeading,current.rolelessHeading)" in source
    assert 'exactAttrs(paragraph,["class","data-d-component","data-d-text-flow"])' in source
    assert 'exactAttrs(span,["data-d-stream-run","data-d-text-flow"])' in source
    assert "cell.textContent===paragraph.textContent && paragraph.textContent===span.textContent" in source
    for suite in ("native_compact_structured_abort_v291.mjs", "native_provisional_checkpoint_v1.mjs"):
        subprocess.run(["node", "tests/" + suite], cwd=ROOT, check=True, timeout=30)


def test_unconfirmed_send_notice_is_evidence_only_and_preserves_submit_authority():
    source = read("chrome_extension/content_request_v6.js")
    submit = source[source.index("  async function submitAndConfirm("):
                    source.index("  async function updateCapturedText(")]
    baseline = submit.index("prepareSubmitVisibleNoticeObservation(active);")
    authority = submit.index("const authority=globalThis.__CHAT2API_LOGIN_DETECTOR_V27__")
    click = submit.index("ready.button.click();")
    assert baseline < authority < click
    assert submit.count("ready.button.click();") == 1
    wait = source[source.index("  async function waitAfterSend("):
                  source.index("  async function rewriteDriftedDraft(")]
    assert "sampleSubmitVisibleNotice(active);" in wait
    assert "error.diagnostics = submitVisibleNoticeEvidence(active);" in wait
    assert "duplicate send was suppressed" in wait
    for suite in ("submit_visible_notice_v1.mjs", "submit_click_match_v189.mjs"):
        subprocess.run(["node", "tests/" + suite], cwd=ROOT, check=True, timeout=30)


def test_v643_native_structured_abort_nested_lists_remain_same_stream_verified():
    request = read("chrome_extension/content_request_v6.js")
    regression = read("tests/native_compact_structured_abort_v291.mjs")
    workflow = read(".github/workflows/ci.yml")

    # Lists are admitted only through bounded native-DOM traversal and
    # same-stream semantic comparison; they do not become a second terminal owner.
    assert "const collectListItemSegments = " in request
    assert "const serializeList = " in request
    assert 'hasLists:structural.some(block=>/^(UL|OL)$/.test(block.tagName))' in request
    assert 'parts.push(["list",indentLevels.indexOf(entry.indent),entry.marker,entry.body])' in request
    assert "structured-coverage-list-shape" in request
    assert "structuredNativeSourceCovers" in request
    assert "networkTerminalText" in request
    assert "networkObservedText" in request
    assert "structuredNativeAckMatches" in request
    assert "networkTerminalTransportDoneAt" in request

    # The VM regression covers nested ordered/unordered lists and rejects
    # source/DOM mismatch, unsafe links, and orphan list items.
    assert "nestedListMarkdown" in regression
    assert "listUnsafe" in regression
    assert "listOrphan" in regression
    assert "native_compact_structured_abort_v291.mjs" in workflow
