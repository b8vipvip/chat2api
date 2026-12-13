(() => {
  const KEY = "__CHAT2API_TOOL_ISOLATION_V49__";
  if (globalThis[KEY]) return;

  const state = {
    version: 49,
    scans: 0,
    blocked: 0,
    removed_app_chips: 0,
    preflight_checks: 0,
    safe_to_dispatch: null,
    selected_app_controls: 0,
    unresolved_connection_dialogs: 0,
    last_action: "",
    last_context: "",
    last_preflight_at_ms: 0,
  };
  const handled = new WeakSet();
  let scanTimer = 0;

  const normalize = value => String(value || "")
    .replace(/[\u200B-\u200D\uFEFF]/g, "")
    .replace(/\s+/g, " ")
    .trim();

  const visible = node => {
    if (!(node instanceof Element)) return false;
    const rect = node.getBoundingClientRect();
    const style = getComputedStyle(node);
    return rect.width > 0 && rect.height > 0
      && style.display !== "none" && style.visibility !== "hidden"
      && Number(style.opacity || 1) > 0;
  };

  const labelOf = node => normalize(
    String(node?.getAttribute?.("aria-label") || "") + " "
    + String(node?.getAttribute?.("title") || "") + " "
    + String(node?.innerText || node?.textContent || "")
  );
  const attributesOf = node => normalize(
    String(node?.getAttribute?.("data-testid") || "") + " "
    + String(node?.getAttribute?.("class") || "") + " "
    + String(node?.getAttribute?.("data-state") || "")
  );

  const positiveAction = /^(connect|reconnect|enable|authorize|allow|install|use|continue|连接|重新连接|启用|授权|允许|安装|使用|继续)(?:\s|$)/i;
  const negativeAction = /^(not now|maybe later|later|cancel|close|dismiss|skip|no thanks|don't connect|暂不|以后再说|取消|关闭|跳过|不用了|不连接|拒绝)$/i;
  const removeAction = /^(remove|clear|disconnect|移除|清除|断开)(?:\s|$)/i;
  const integrationContext = /(plugin|plugins|connector|connectors|connected app|connected apps|integration|integrations|app connection|\bapps?\b|connection has expired|reconnect .* connection|use this connection|插件|连接器|已连接应用|应用连接|应用|集成|连接已过期|重新连接|使用该连接)/i;
  const providerLabel = /\b(github|gmail|google drive|google calendar|google docs|google sheets|slack|notion|linear|outlook|microsoft teams|onedrive|sharepoint|dropbox|box|salesforce|hubspot|jira|confluence|figma)\b/i;
  const authDanger = /(captcha|verify you are human|security check|two[- ]?factor|2fa|authenticator|passkey|password|payment|billing|subscription|identity verification|人机验证|安全验证|两步验证|双重验证|密码|付款|账单|订阅|身份验证)/i;

  function activeRequestId() {
    return String(
      globalThis.__CHAT2API_REQUEST_CONTENT_V6__?.active?.requestId
      || globalThis.__CHAT2API_REQUEST_CONTENT_V5__?.active?.requestId
      || ""
    );
  }

  async function report(category, action, context) {
    const requestId = activeRequestId();
    const diagnostics = {
      tool_isolation: "tool-isolation-v49",
      external_account_tools_policy: "deny",
      native_github_tool_policy: "deny",
      native_account_authorization_state: "not-inspected-by-worker-ui",
      tool_surface_blocked: true,
      tool_surface_category: category,
      tool_surface_action: action,
      tool_surface_context: normalize(context).slice(0, 240),
    };
    try {
      if (requestId) {
        await chrome.runtime.sendMessage({
          type: "chat2api.event",
          event: { type: "chat.diagnostics", request_id: requestId, diagnostics },
        });
      }
    } catch (_) {}
  }

  function candidateRoots() {
    const result = [];
    const seen = new Set();
    for (const selector of ["[role='dialog']", "[aria-modal='true']", "[data-state='open'][role='dialog']"]) {
      for (const node of document.querySelectorAll(selector)) {
        if (!visible(node) || seen.has(node)) continue;
        seen.add(node);
        result.push(node);
      }
    }
    return result;
  }

  function actionButtons(root) {
    return [...root.querySelectorAll("button,[role='button']")]
      .filter(visible)
      .map(node => ({ node, label: labelOf(node) }))
      .filter(item => item.label && item.label.length <= 140);
  }

  function classify(root) {
    const context = labelOf(root).slice(0, 2200);
    const hasIntegrationContext = integrationContext.test(context);
    const hasProvider = providerLabel.test(context);
    const protectedAuth = authDanger.test(context);
    if (!context || (!hasIntegrationContext && !hasProvider)) return null;
    const buttons = actionButtons(root);
    const positive = buttons.find(item => positiveAction.test(item.label));
    const negative = buttons.find(item => negativeAction.test(item.label));
    if (!positive && !hasProvider && !protectedAuth) return null;
    return { context, buttons, positive, negative, protectedAuth, category: "external-account-tool" };
  }

  function integrationRootForAction(node) {
    if (!(node instanceof Element)) return null;
    for (const root of [node.closest("[role='dialog']"), node.closest("[aria-modal='true']")]) {
      if (!root) continue;
      const match = classify(root);
      if (match?.positive?.node === node) return { root, match };
    }
    return null;
  }

  function preventPositiveAction(event) {
    const target = event.target instanceof Element
      ? event.target.closest("button,[role='button']") : null;
    if (!target || !positiveAction.test(labelOf(target))) return;
    const found = integrationRootForAction(target);
    if (!found) return;
    event.preventDefault();
    event.stopPropagation();
    event.stopImmediatePropagation?.();
    state.blocked += 1;
    state.last_action = "prevented:" + labelOf(target);
    state.last_context = String(found.match?.context || "").slice(0, 240);
    report("external-account-tool", state.last_action, state.last_context).catch(() => {});
  }

  function dismissRoot(root, match) {
    if (!match?.negative || match.protectedAuth || handled.has(root)) return false;
    handled.add(root);
    try {
      match.negative.node.click();
      state.blocked += 1;
      state.last_action = match.negative.label;
      state.last_context = match.context.slice(0, 240);
      report(match.category, match.negative.label, match.context).catch(() => {});
      return true;
    } catch (_) {
      return false;
    }
  }

  function composerRoot(probe = {}) {
    Object.assign(probe, {candidate_matches:0,visible_editor_matches:0,dialog_editor_matches:0,
      layoutless_scope_matches:0,control_matches:0,strategy:"not_found"});
    // A visible editor is necessary, but arbitrary search/login forms must
    // never qualify. Prefer an explicit composer container, then require
    // independent chat composer evidence for generic editor structures.
    const selectors = [
      "#prompt-textarea",
      "form[data-type='unified-composer'] textarea",
      "form[data-type='unified-composer'] [contenteditable='true']",
      "textarea[placeholder]",
      "div[contenteditable='true'][data-lexical-editor='true']",
      "div[contenteditable='true'].ProseMirror",
      "[contenteditable='true'][role='textbox']",
    ];
    // Match the request-v6 semantic send controls as well as the idle
    // composer's voice/attachment controls (send may be absent when empty).
    const controls = [
      "button[data-testid='send-button']", "button[data-testid='stop-button']",
      "[data-testid='composer-plus-btn']", "[data-testid='voice-mode-button']",
      "button[aria-label='Send prompt']", "button[aria-label='Send message']",
      "button[aria-label*='发送提示']", "button[aria-label*='发送消息']",
      "button[aria-label='Start voice mode']", "button[aria-label='Start voice']",
      "button[aria-label='Voice mode']", "button[aria-label='Add photos and files']",
      "button[aria-label='Attach files']", "button[aria-label='开启语音模式']",
    ].join(",");
    // The old 0.22.344 fallback accepted any form, even one without an editor.
    // Never restore that behavior. Scan all controls in the verified container.
    const hasChatControls = root => [...root.querySelectorAll(controls)].some(visible);
    // A verified visible editor can live inside a display:contents form or
    // wrapper. That scope has no layout box, but still owns all its controls.
    // Do not treat a hidden/inert scope, or body/document, as a composer.
    const eligibleScope = (root, editor) => {
      if (!root || root === document.body || root === document.documentElement ||
          !root.contains?.(editor) ||
          root.closest?.("[hidden],[inert],[aria-hidden='true']")) return false;
      if (visible(root)) return true;
      const style = getComputedStyle(root);
      if (style.display === "contents" && style.visibility !== "hidden" &&
          style.visibility !== "collapse" && Number(style.opacity || 1) > 0) {
        probe.layoutless_scope_matches++;
        return true;
      }
      return false;
    };
    const resolved = (root, strategy) => { probe.strategy = strategy; return root; };
    for (const selector of selectors) {
      for (const editor of document.querySelectorAll(selector)) {
        probe.candidate_matches++;
        if (!visible(editor)) continue;
        probe.visible_editor_matches++;
        if (editor.closest?.("[role='dialog'],[aria-modal='true']")) { probe.dialog_editor_matches++; continue; }
        if (editor.closest?.("[hidden],[inert],[aria-hidden='true']")) continue;
        const explicit = editor.closest?.("form[data-type='unified-composer'],[data-testid='composer'],[data-testid='composer-container']");
        if (eligibleScope(explicit, editor)) return resolved(explicit, "explicit_scope");
        const form = editor.closest?.("form");
        if (editor.id === "prompt-textarea" && eligibleScope(form, editor)) return resolved(form, "canonical_form");
        // Non-form composers and alternate editor IDs: locate the nearest
        // bounded container that includes genuine composer controls. Prefer
        // a form enclosing those controls, so selected chips are not missed.
        let root = editor.parentElement;
        for (let depth = 0; root && depth < 6; depth++, root = root.parentElement) {
          if (root === document.body || root === document.documentElement) break;
          if (hasChatControls(root)) {
            probe.control_matches++;
            if (!eligibleScope(root, editor)) continue;
            if (eligibleScope(form, editor) && form.contains?.(root)) return resolved(form, "control_form");
            return resolved(root, "control_scope");
          }
        }
      }
    }
    return null;
  }

  function isSelectedAppControl(node) {
    if (!visible(node)) return false;
    const label = labelOf(node);
    const attrs = attributesOf(node);
    const testId = String(node?.getAttribute?.("data-testid") || "");
    const className = String(node?.getAttribute?.("class") || "");
    const selected = /^(true|selected|checked)$/i.test(String(node?.getAttribute?.("aria-pressed") || ""))
      || /^(true|selected|checked)$/i.test(String(node?.getAttribute?.("aria-checked") || ""))
      || /^(selected|checked|active)$/i.test(String(node?.getAttribute?.("data-state") || ""));
    // "app" is a substring of "wrapper" and many ordinary layout class
    // names. A wrapper's innerText can also contain the policy prefix or
    // user prompt mentioning GitHub. Neither is evidence of a selected app.
    const tagged = /(?:^|[^a-z0-9])(?:apps?|plugins?|connectors?|integrations?)(?:$|[^a-z0-9])/i.test(testId + " " + className);
    const chipLike = /(?:^|[^a-z0-9])(?:chip|pill|selected)(?:$|[^a-z0-9])/i.test(attrs);
    const button = String(node?.tagName || "").toUpperCase() === "BUTTON"
      || node?.getAttribute?.("role") === "button";
    const editor = node?.id === "prompt-textarea" || node?.getAttribute?.("contenteditable") === "true";
    if (editor) return false;
    const named = providerLabel.test(label);
    const contextual = integrationContext.test(label);
    // Keep explicit integration chips, selection states and provider buttons
    // fail-closed. Only noninteractive generic layout wrappers are excluded.
    return (tagged && (selected || chipLike || (button && (named || contextual))))
      || (selected && (named || contextual || tagged))
      || (named && (chipLike || button));
  }

  function selectedAppControls(composer) {
    if (!composer) return [];
    const nodes = composer.querySelectorAll(
      "button,[role='button'],[data-testid],[aria-pressed='true'],[aria-checked='true'],[data-state='selected'],[data-state='checked']"
    );
    return [...new Set(nodes)].filter(isSelectedAppControl);
  }

  function clearComposerIntegrationChips() {
    const composer = composerRoot();
    if (!composer) return 0;
    let cleared = 0;
    for (const button of composer.querySelectorAll("button,[role='button']")) {
      if (!visible(button)) continue;
      const label = labelOf(button);
      if (!removeAction.test(label) || !/(plugin|connector|app|integration|github|gmail|google drive|slack|notion|插件|连接器|应用|集成)/i.test(label)) continue;
      try {
        button.click();
        cleared += 1;
      } catch (_) {}
    }
    state.removed_app_chips += cleared;
    return cleared;
  }

  function inspectSurfaces() {
    const composerProbe = {};
    const composer = composerRoot(composerProbe);
    if (!composer) {
      try {
        const login = globalThis.__CHAT2API_LOGIN_DETECTOR_V27__?.detect?.();
        composerProbe.login_composer_ready = login?.composer_ready === true;
        composerProbe.login_detector_available = Boolean(login);
      } catch (_) { composerProbe.login_detector_available = false; }
    }
    const selected = selectedAppControls(composer);
    let unresolvedDialogs = 0;
    for (const root of candidateRoots()) {
      const match = classify(root);
      if (match) unresolvedDialogs += 1;
    }
    return {
      composer_present: Boolean(composer),
      composer_probe: composerProbe,
      selected_app_controls: selected.length,
      unresolved_connection_dialogs: unresolvedDialogs,
      safe_to_dispatch: Boolean(composer) && selected.length === 0 && unresolvedDialogs === 0,
    };
  }

  function scan() {
    state.scans += 1;
    clearComposerIntegrationChips();
    let blocked = 0;
    for (const root of candidateRoots()) {
      const match = classify(root);
      if (match && dismissRoot(root, match)) blocked += 1;
    }
    return blocked;
  }

  function schedule(delay = 50) {
    clearTimeout(scanTimer);
    scanTimer = setTimeout(scan, Math.max(0, Number(delay || 0)));
  }

  function preflight(sendResponse) {
    const beforeRemoved = state.removed_app_chips;
    const blocked = scan();
    const finish = () => {
      const surfaces = inspectSurfaces();
      state.preflight_checks += 1;
      state.safe_to_dispatch = surfaces.safe_to_dispatch;
      state.selected_app_controls = surfaces.selected_app_controls;
      state.unresolved_connection_dialogs = surfaces.unresolved_connection_dialogs;
      state.last_preflight_at_ms = Date.now();
      if (!surfaces.safe_to_dispatch) {
        report("unresolved-native-app-surface", "fail-closed", JSON.stringify(surfaces)).catch(() => {});
      }
      sendResponse({
        ok: true,
        version: 49,
        external_account_tools_policy: "deny",
        native_github_tool_policy: "deny",
        native_account_authorization_state: "not-inspected-by-worker-ui",
        page_visibility_state: String(document.visibilityState || "unknown"),
        page_has_focus: document.hasFocus() === true,
        blocked,
        removed_app_chips: state.removed_app_chips,
        ...surfaces,
      });
    };
    // Clean pages need no delayed timer. Chrome heavily throttles timers in
    // background windows; a synchronous negative scan avoids a false timeout.
    // If a control was actually dismissed, keep the existing settle/recheck.
    if (!blocked && state.removed_app_chips === beforeRemoved) finish();
    else setTimeout(finish, 80);
  }

  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (message?.type === "chat2api.tool-isolation.preflight") {
      preflight(sendResponse);
      return true;
    }
    if (message?.type === "chat2api.tool-isolation.status") {
      sendResponse({ ok: true, ...state });
      return true;
    }
    if (message?.type === "chat2api.page.visibility") {
      sendResponse({
        ok: true,
        visibility_state: String(document.visibilityState || "unknown"),
        has_focus: document.hasFocus() === true,
      });
      return true;
    }
    return false;
  });

  document.addEventListener("pointerdown", preventPositiveAction, true);
  document.addEventListener("click", preventPositiveAction, true);
  const observer = new MutationObserver(() => schedule(30));
  observer.observe(document.documentElement, {
    childList: true, subtree: true, attributes: true,
    attributeFilter: ["role", "aria-modal", "data-state", "class", "style", "aria-pressed", "aria-checked"],
  });
  setInterval(scan, 1000);
  scan();

  globalThis[KEY] = Object.freeze({ version: 49, composerGuardRevision: 3, state, scan, inspectSurfaces });
})();