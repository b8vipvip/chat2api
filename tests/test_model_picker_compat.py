import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "chrome_extension"


def test_manifest_loads_canonical_model_and_multimodal_controllers() -> None:
    manifest = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))
    assert "downloads" in manifest["permissions"]
    scripts = [name for block in manifest["content_scripts"] for name in block["js"]]
    assert "voice_main.js" in scripts
    assert "voice_main_v2.js" not in scripts
    assert "content_request_v2.js" in scripts
    assert "content_request_v3.js" in scripts
    assert "content_request_v4.js" in scripts
    assert "content_request_v5.js" in scripts
    assert "content_model_v5.js" in scripts
    assert "content_model_v7.js" in scripts
    assert "content_model_library_v145.js" in scripts
    assert "content_model_transition_v15.js" in scripts
    assert "content_reasoning_v7.js" in scripts
    assert "content_model_v6.js" not in scripts
    assert "content_multimodal.js" in scripts
    assert "content_multimodal_v4.js" in scripts
    assert "content_guard.js" not in scripts
    assert "content_request_v6.js" in scripts
    assert "content_image.js" in scripts
    assert "content_image_v3.js" in scripts
    assert "content_voice.js" in scripts
    assert "content_voice_v2.js" in scripts
    assert "content_voice_fix_v3.js" in scripts
    assert "content_voice_fix_v4.js" in scripts
    assert "content_runtime_log.js" in scripts
    assert not any("dictation" in name for name in scripts)


def test_request_router_preflights_then_uses_server_default_without_ui() -> None:
    source = (EXTENSION / "model_routing_v2.js").read_text(encoding="utf-8")
    assert "chat2api.request.preflight" in source
    assert "content_request_v5.js" in source
    assert "server-default-no-ui" in source
    assert "authority.safeSelect(tabId, model)" not in source
    assert "chat2api.reasoning.prepare.v7" not in source
    assert "safeConfirmBeforeRequest" not in source
    assert "selectValidatedModel" not in source
    assert "resolveRequestedModel" not in source
    assert 'model: "chatgpt-web"' in source
    assert 'type: "chat.diagnostics"' in source
    assert "chat2api.attach.prepare.v4" in source
    assert "free-account-default-mini-no-ui-selection" not in source
    assert "TEXT_MODELS" not in source
    handler = source[source.index("handleServerMessage = async function handleDynamicModelRouting"):]
    preflight_at = handler.index("preflightRequest(tab.id, message)")
    attachments_at = handler.index("prepareAttachments(tab.id, message.attachments || [])")
    assert preflight_at < attachments_at
    assert "selectValidatedModel" not in handler
    assert "prepareReasoning" not in handler


def test_model_validation_selects_and_verifies_live_picker_choices() -> None:
    validator = (EXTENSION / "content_model_library_v145.js").read_text(encoding="utf-8")
    state = (EXTENSION / "content_model_v7.js").read_text(encoding="utf-8")
    transition = (EXTENSION / "content_model_transition_v15.js").read_text(encoding="utf-8")
    assert "selectAndVerify" in validator
    assert "observed_models: observed" in validator
    assert "const selectedInMenu" in validator
    assert "modelChoices" in validator
    assert "canonicalModelId" in validator
    assert "validation_method: \"chatgpt-picker-current-selected-state\"" in validator
    assert 'message?.type === "chat2api.model.select.v145"' in validator
    assert "combined composer pill" in state
    assert 'text.endsWith(` ${needle}`)' in state
    assert "family-transition-inference-v15" in transition


def test_request_controller_waits_for_send_and_v3_recovers_stale_drafts() -> None:
    v2 = (EXTENSION / "content_request_v2.js").read_text(encoding="utf-8")
    v3 = (EXTENSION / "content_request_v3.js").read_text(encoding="utf-8")
    v4 = (EXTENSION / "content_request_v4.js").read_text(encoding="utf-8")
    v5 = (EXTENSION / "content_request_v5.js").read_text(encoding="utf-8")
    assert "waitForSendReady" in v2
    assert "buttonReady" in v2
    assert "ready-timeout" in v2
    assert "submission_confirmed" in v2
    assert "send_attempts" in v2
    assert "ChatGPT send action was not confirmed" in v2
    assert v2.index("await submitAndConfirm(active, composer)") < v2.index("await monitor(active)")
    assert "chat2api.request.preflight" in v3
    assert "cleanupPreviousAutomationDraft" in v3
    assert "removeAttachmentsByName" in v3
    assert "manual or unknown draft" in v3
    assert "enter-fallback" in v3
    assert "dispatchEnter" in v3
    assert "submittedEvidence" in v4
    assert "confirmed-before-click" in v4
    assert "historical_hydration_ignored: true" in v5
    assert 'request_controller: "request-v5"' in v5


def test_image_router_reuses_bound_tab_confirms_v2_and_does_not_focus_window() -> None:
    routing = (EXTENSION / "image_routing_v3.js").read_text(encoding="utf-8")
    controller = (EXTENSION / "content_image_v3.js").read_text(encoding="utf-8")
    assert 'message.type !== "image.request"' in routing
    assert "same-chat" in routing or "same_tab" in routing or "same-tab" in routing
    assert "chrome.windows.update" not in routing
    assert "content_image_v3.js" in routing
    assert "__CHAT2API_IMAGE_CONTROLLER_V3__" in controller
    assert "submitAndConfirm" in controller
    assert "baseline" in controller.lower()


def test_browser_fallback_creates_one_inactive_window_tab() -> None:
    source = (EXTENSION / "browser_tabs.js").read_text(encoding="utf-8")
    assert "chat2apiCreateWindowStaggered" in source
    assert "chrome.windows.create" not in source
    assert 'focused: false' in source
    assert 'automationWindowStrategy: "single-tab-window"' in source
    assert "trackComposerReady: true" in source
    assert "composerOpenBarrier(router)" in source
    assert "beforeCreate: async () =>" in source
    assert "four composer-empty samples" in source
    assert "chrome.tabs.create" not in source


def test_v7_state_detector_is_passive_and_tracks_only_canonical_models() -> None:
    source = (EXTENSION / "content_model_v7.js").read_text(encoding="utf-8")
    assert 'const FAMILIES = ["gpt-5.6-sol", "gpt-5.5"]' in source
    assert "sessionStorage" in source
    assert "passiveFamily" in source
    assert "passiveReasoning" in source
    assert "family_trusted" in source
    assert "reasoning_trusted" in source
    assert "zero_op" in source
    assert "chat2api.models.discover.v7" in source
    assert ".click()" not in source


def test_v7_reasoning_executes_one_click_and_read_only_verification() -> None:
    source = (EXTENSION / "content_reasoning_v7.js").read_text(encoding="utf-8")
    assert 'openByShortcut' in source
    assert 'ctrlKey: true, shiftKey: true' in source
    assert "setNativeRange" in source
    assert "pill-enter-no-click" in source
    assert "choice-enter" in source
    assert "reasoningRow" in source
    assert "reasoning-row-enter" in source
    assert "chooseNoClick" in source
    assert "chooseClickFallback" in source
    assert "MAX_SLIDER_STEPS = 32" in source
    assert "slider-keyboard-adaptive" in source
    assert "const result = await chooseClickFallback(requested);" in source
    assert "await inspectAppliedReasoning(requested)" in source
    assert "chooseNoClick(requested)" not in source


def test_v5_picker_remains_scoped_fallback_for_model_family_changes() -> None:
    source = (EXTENSION / "content_model_v5.js").read_text(encoding="utf-8")
    assert "form[data-type='unified-composer']" in source
    assert "composerPill" in source
    assert "waitForComposerReady" in source
    assert "READY_TIMEOUT_MS = 30000" in source
    assert "chooseFamily" in source


def test_api_default_text_model_is_canonical_and_dynamic_router_has_no_static_allowlist() -> None:
    source = (ROOT / "app" / "models.py").read_text(encoding="utf-8")
    assert 'model: str = "gpt-5.6-sol"' in source
    assert 'reasoning_effort: str | None' in source
    router = (EXTENSION / "model_routing_v2.js").read_text(encoding="utf-8")
    assert '"server-default-no-ui"' in router
    assert "Unsupported text model" not in router
    assert "selectValidatedModel" not in router
    assert "safeConfirmBeforeRequest" not in router
    # Discovery/status can read cached administrator-synchronized choices.
    # The request execution handler must not consult them or preselect a model.
    handler = router[router.index("handleServerMessage = async function handleDynamicModelRouting"):]
    assert "validatedLibrary" in router
    assert "validatedLibrary" not in handler
    assert "model_authority" in handler
    assert 'model_selection_strategy: "server-default-no-ui"' in handler
    assert "model_selection_validated: false" in handler
