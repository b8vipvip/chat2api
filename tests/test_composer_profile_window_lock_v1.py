import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_profile_coordinator_loads_before_every_window_creator():
    entry = text("chrome_extension/background_entry.js")
    coordinator = text("chrome_extension/background_composer_window_coordinator_v1.js")
    stagger = text("chrome_extension/background_window_open_stagger_v85.js")

    assert entry.index('"background_composer_window_coordinator_v1.js"') < entry.index(
        '"background_window_open_stagger_v85.js"'
    ) < entry.index('"conversation_routing.js"')
    for token in (
        "chrome?.storage?.session",
        "acquireMutationLease",
        "tryAcquireWindowPermit",
        "registerPendingWindow",
        "markWindowReady",
        "pendingWindows",
        "dirtyTabs",
        "markComposerDirty",
        "clearDirtyComposer",
        "profile_composer_dirty",
        "another_tab_is_writing_composer",
        "baseline_tab_ids",
        "recoverPersistedWindowPermit",
        "WINDOW_RECOVERY_GRACE_MS",
    ):
        assert token in coordinator
    assert "chat2apiWithComposerWindowPermit" in stagger
    assert "return withComposerWindowPermit(reason" in stagger
    assert "deferIfBusy = false" in stagger
    assert "if (deferIfBusy)" in stagger
    assert "deferIfBusy: true" in text("chrome_extension/conversation_persistent_pool_v132.js")
    assert stagger.index("chrome.storage.local.set({ chat2apiWindowOpenStaggerV85: state.last })") < stagger.index("await meta.beforeCreate()")
    assert stagger.index("await meta.beforeCreate()") < stagger.index("chrome.windows.create(options)")
    assert stagger.index("chrome.windows.create(options)") < stagger.index("registerPendingWindow(tab.id")
    assert "releaseWindowPermit(token)" in stagger


def test_composer_mutation_lease_is_worker_wide_and_survives_failed_request_cleanup():
    ownership = text("chrome_extension/content_draft_ownership_v43.js")
    request = text("chrome_extension/content_request_v6.js")
    coordinator = text("chrome_extension/background_composer_window_coordinator_v1.js")

    assert '"chat2api.composer-profile.acquire"' in ownership
    assert '"chat2api.composer-profile.renew"' in ownership
    assert '"chat2api.composer-profile.release"' in ownership
    assert "lease.profileLease?.renew?.()" in ownership
    assert "profileLease" in ownership
    assert "active.profileComposerLease = uiMutationLease.profileLease" in request
    assert "uiMutationLease.release({ deferProfileRelease: true })" in request
    cleanup = request.index("cleanupFailedRequest?.(active)")
    release = request.index("active.profileComposerLease?.release?.()", cleanup)
    assert cleanup < release
    assert "ref_count" in coordinator
    assert "MUTATION_TTL_MS" in coordinator
    assert "setInterval(() => { void lease.renew(); }, 30000)" in ownership
    assert "chat2api.composer-profile.mark-dirty" in ownership
    assert "chat2api.composer-profile.mark-clean" in ownership
    assert "submission-outcome-unconfirmed" in ownership
    assert "await preserveDirty(" in ownership
    assert "dirty_tabs: [...state.dirtyTabs.values()]" in coordinator
    assert "state.mutation = previous" in coordinator
    assert "state.windowPermit = previous" in coordinator
    assert "state.dirtyTabs.set(id, previous)" in coordinator


def test_each_managed_page_is_verified_empty_before_its_own_prompt_mutation():
    pool = text("chrome_extension/conversation_persistent_pool_v132.js")
    routing = text("chrome_extension/conversation_routing.js")
    browser_tabs = text("chrome_extension/browser_tabs.js")
    restore = text("chrome_extension/conversation_persistent_route_restore_v132.js")
    ownership = text("chrome_extension/content_draft_ownership_v43.js")

    assert "trackComposerReady: true" in pool
    assert "await coordinator.markWindowReady(id)" in pool
    assert "unverifiedIdleWindows" not in pool
    assert "readySlots.find(row => row.window_id === claimedId)" in pool
    assert "clearIdlePoolResidue" in ownership
    assert "composer() !== editor" in ownership
    assert "composerText(editor) !== expectedText" in ownership
    assert 'writePhase: "finished"' in ownership
    assert 'writePhase: "repair"' in ownership
    assert "Verify every idle managed ChatGPT page, including route-owned pages." in pool
    assert "chat2apiWithComposerWindowPermit" in pool
    assert "composerOpenBarrier(router())" in pool
    assert "if (!value || value.loaded !== true) value = await routerReady();" in pool
    assert 'return report("router_not_ready")' in pool
    assert "markComposerDirty" in pool
    assert "clearDirtyComposer" in pool
    assert "chrome.windows.create.bind(chrome.windows)" not in pool
    assert "trackComposerReady: true" in routing
    assert "verifyNewComposerEmpty(tab.id)" in routing
    assert "assertComposerOpenAllowed(reason)" in routing
    assert 'assertComposerOpenAllowed("routed-window-navigation")' in routing
    assert "chrome.windows.create(options)" not in browser_tabs
    assert "trackComposerReady: true" in browser_tabs
    assert "four composer-empty samples" in browser_tabs
    assert "composerOpenBarrier(router)" in browser_tabs
    assert "beforeCreate: async () =>" in browser_tabs
    assert "chat2apiWithComposerWindowPermit" in restore
    assert "allowUnsubmittedRequestId: requestId" in restore
    assert "allowTabId: tabId" in restore
    assert "registerPendingWindow(tabId, current.windowId, reason)" in restore
    assert "await verifyComposerEmpty(tabId)" in restore
    assert restore.index("registerPendingWindow(tabId, current.windowId, reason)") < restore.index(
        "chrome.tabs.update(tabId, { url: NEW_CHAT_URL, active: true })"
    )
    assert "allowedRequestId" in pool
    assert "readDraftStatus(allowedTabId, allowedRequestId)" in pool
    assert "active_request_matches !== true" in pool
    assert "active_request_matches: exact" in ownership


def test_stagger_is_the_only_direct_chrome_window_creator():
    entry = text("chrome_extension/background_entry.js")
    imported = re.findall(r'"([^"]+\.js)"', entry)
    direct_creators = [
        path for path in imported
        if re.search(r"\bchrome\.windows\.create\s*\(", text(f"chrome_extension/{path}"))
    ]
    assert direct_creators == ["background_window_open_stagger_v85.js"]
    diagnostic = text("chrome_extension/background_native_page_diagnostic_v1.js")
    assert "chat2apiCreateWindowStaggered" in diagnostic
    assert "chat2apiWithComposerWindowPermit" in diagnostic
    assert "registerPendingWindow" in diagnostic
    assert "composerOpenBarrier(router)" in diagnostic
    assert "verifyDiagnosticComposerEmpty(tab.id)" in diagnostic
    assert "stableSamples>=4" in diagnostic
    assert "coordinator.markWindowReady(tabId)" in diagnostic
    assert "chrome.windows.create(" not in diagnostic

def test_active_image_and_voice_prompt_writers_share_the_profile_window_lock():
    image = text("chrome_extension/content_image_v3.js")
    voice = text("chrome_extension/content_voice_v2.js")
    voice_preflight = text("chrome_extension/content_voice_fix_v4.js")
    coordinator = text("chrome_extension/background_composer_window_coordinator_v1.js")
    image_router = text("chrome_extension/image_routing_v3.js")
    voice_router = text("chrome_extension/audio_routing_v4.js")

    assert '"chat2api.image.request.v3"' in image_router
    assert '"chat2api.voice.request.v2"' in voice_router
    assert '"image-compose-submit"' in image
    assert "acquireUiMutationLease" in image
    assert "mutationLease.assertActive()" in image
    assert "waitForComposerEmpty(20000)" in image
    assert "markProfileComposerDirty" in image
    assert "markProfileComposerClean" in image
    assert '"voice-compose-submit"' in voice
    assert "acquireUiMutationLease" in voice
    assert "mutationLease.assertActive()" in voice
    assert "VOICE_COMPOSER_NOT_EMPTY_AFTER_SUBMIT" in voice
    assert "markProfileComposerDirty" in voice
    assert "markProfileComposerClean" in voice
    assert '"draft-cleanup:voice-preflight"' in voice_preflight
    assert "acquireUiMutationLease" in voice_preflight
    assert "markProfileComposerClean" in voice_preflight
    assert "state.pendingWindows.has(tabId)" in coordinator
    assert "state.dirtyTabs.has(tabId)" in coordinator
    assert "if (state.mutation || state.windowPermit)" in coordinator
    assert "window_creation_blocked_by_composer: Boolean(state.mutation)" in coordinator
    assert "!lease.write_finished && !isCleanup(lease.purpose)" in coordinator
    assert "write_finished only means no more text chunks" in coordinator
    assert "finishWriting" in image and "finishWriting" in voice
    request = text("chrome_extension/content_request_v6.js")
    assert request.index('runDispatchStage(active, "prepare_attachments"') < request.index("acquireUiMutationLease?.(")
    write = request.index("await writePrompt(active, prompt)")
    assert write < request.index("finishWriting()", write) < request.index('runDispatchStage(active, "submit_and_confirm"')
    assert request.index("beginRepair?.()") < request.index("await rewriteDriftedDraft(active, current)")


def test_idle_prompt_cleanup_in_chromium_editors():
    """Exercise native deletion, input events and the real preflight listener."""
    from playwright.sync_api import sync_playwright

    bootstrap = """
      const chrome = {
        runtime: {
          onMessage: {addListener() {}, removeListener() {}},
          async sendMessage(message) {
            if (message.type === "chat2api.draft.can-clear-idle") return {ok: window.approved};
            if (message.type === "chat2api.composer-profile.acquire") window.acquires++;
            return {ok: false};
          },
        },
        storage: {local: {get: async () => ({})}, onChanged: {addListener() {}}},
      };
      window.__CHAT2API_REQUEST_CONTENT_V5__ = {active:null, listener() {}};
      window.acquires = window.sends = window.edits = 0;
      window.approved = false;
      document.querySelector("#prompt-textarea").addEventListener("input", () => window.edits++);
      document.querySelector("button").addEventListener("click", () => window.sends++);
      window.verifyIdle = () => new Promise(resolve => {
        window.__CHAT2API_DRAFT_MANAGED_RECOVERY_V55__.listener(
          {type:"chat2api.draft.pool-status", recover:true, backgroundSettle:true}, {}, resolve);
      });
    """
    scripts = "\n".join(text("chrome_extension/" + name) for name in (
        "content_login_v27.js", "content_request_hygiene_v42.js",
        "content_draft_ownership_v43.js", "content_draft_managed_recovery_v55.js",
    ))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            for markup in (
                '<textarea id="prompt-textarea">partial prompt</textarea>',
                '<div contenteditable="true" data-lexical-editor="true" id="prompt-textarea">'
                '<p>partial prompt</p></div>',
            ):
                page = browser.new_page()
                page.set_content(
                    '<form data-type="unified-composer">' + markup +
                    '<button type="button" data-testid="send-button">Send</button></form>'
                    '<textarea id="unrelated">keep me</textarea>'
                )
                page.add_script_tag(content="(() => {\n" + bootstrap + scripts + "\n})();")
                assert page.evaluate("verifyIdle()")["composer_empty"] is False
                page.evaluate("window.approved=true; window.__CHAT2API_REQUEST_CONTENT_V5__.active={requestId:'live'}")
                assert page.evaluate("verifyIdle()")["active_request"] is True
                assert page.evaluate("edits") == 0
                page.evaluate("window.__CHAT2API_REQUEST_CONTENT_V5__.active=null")
                status = page.evaluate("verifyIdle()")
                assert status["draft_cleanup_reason"] == "idle-pool-residue-cleared"
                assert status["standby_ready"] is True
                assert page.evaluate("edits") > 0
                assert page.evaluate("[sends,acquires]") == [0, 0]
                assert page.locator("#unrelated").input_value() == "keep me"
                page.close()
        finally:
            browser.close()
