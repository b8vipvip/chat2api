(() => {
  const baseHandleServerMessage = handleServerMessage;
  const LIBRARY_REVISION = 145; // model catalog schema
  const SPECIAL_MODELS = new Set(["gpt-image", "gpt-live", "gpt-live-mini"]);

  function canonicalModel(value) {
    const raw = String(value || "").trim().toLowerCase().replace(/\s+/g, "-");
    if (!raw || ["default", "chatgpt-web"].includes(raw)) return "";
    if (!/^[a-z0-9._:-]{1,128}$/.test(raw)) throw new Error(`Invalid model id: ${value}`);
    return raw;
  }

  function reasoningLevel(options = {}) {
    const direct = String(options.reasoning_level || "").trim().toLowerCase().replace(/_/g, "-");
    if (["default", "auto", "page-default"].includes(direct)) return "";
    if (["instant", "low", "medium", "high", "extra-high", "xhigh"].includes(direct)) {
      return direct === "xhigh" ? "extra-high" : direct === "low" ? "instant" : direct;
    }
    const effort = String(options.reasoning_effort || "").trim().toLowerCase().replace(/_/g, "-");
    if (["default", "auto", "page-default"].includes(effort)) return "";
    if (["low", "minimal", "none", "fast", "instant"].includes(effort)) return "instant";
    if (effort === "medium") return "medium";
    if (["high", "extended"].includes(effort)) return "high";
    if (["xhigh", "extra-high", "extra high"].includes(effort)) return "extra-high";
    return "";
  }

  async function validatedLibrary() {
    const settings = await chrome.storage.local.get({
      models: [], modelObservedChoices: [], currentModel: null,
      modelValidationState: "pending", modelValidationRevision: 0,
    });
    const rows = [];
    const seen = new Set();
    // The administrator may call an observed, unverified model. The
    // per-request ChatGPT picker selection still fails explicitly if it
    // cannot select the requested concrete model; it never fakes proof.
    for (const raw of Array.isArray(settings.modelObservedChoices) ? settings.modelObservedChoices : []) {
      const id = canonicalModel(raw?.id);
      if (!id || SPECIAL_MODELS.has(id) || seen.has(id) || raw.selectable === false) continue;
      seen.add(id);
      rows.push({...raw,id,validated:false,source:"worker-picker-observed-unverified"});
    }
    if (settings.modelValidationState === "validated" &&
        Number(settings.modelValidationRevision || 0) >= LIBRARY_REVISION) {
      for (const raw of Array.isArray(settings.models) ? settings.models : []) {
        if (!raw || raw.validated !== true || Number(raw.validation_revision || 0) < LIBRARY_REVISION) continue;
        const id = canonicalModel(raw.id || raw.model || raw.family);
        if (!id || SPECIAL_MODELS.has(id)) continue;
        const previous = rows.findIndex(row=>row.id===id);
        if (previous>=0) rows.splice(previous,1);
        seen.add(id);
        rows.push({...raw,id});
      }
    }
    return {settings,rows};
  }

  async function freeDefaultComposerEligible(tab) {
    // Check the exact assigned page, not another window's cached account.
    const detector=globalThis.chat2apiDetectAccountProfileV20;
    if(typeof detector!=="function")return false;
    const profile=await detector(true,tab);
    return profile?.tab_id===tab.id && profile.account_type==="free" &&
      profile.plan_confirmed===true && profile.composer_ready===true &&
      profile.model_control_present===false &&
      ["medium", "high"].includes(String(profile?.confidence || "").toLowerCase());
  }

  async function resolveRequestedModel(value, serverFreeDefaultRoute = false) {
    const requested = canonicalModel(value);
    // The server model-library authority owns Free default eligibility and
    // supplies its decision on this request. Browser evidence checks that the
    // page is truly a Free no-picker composer; it never picks a model by ID.
    if (serverFreeDefaultRoute) {
      if (!requested) {
        throw new Error("Server Free-default route lacks live Free no-picker evidence");
      }
      return requested;
    }
    // No model is requested: do not read catalog evidence or choose a
    // concrete model by guessing the current/first catalog row.
    if (!requested) return "default";
    const { rows } = await validatedLibrary();
    if (!rows.length) throw new Error("Worker has no manually discovered text models");
    if (!rows.some(item => item.id === requested)) {
      throw new Error(`Requested model was not discovered on this Worker: ${requested}`);
    }
    return requested;
  }

  async function sendWithScript(tabId, message, files) {
    try {
      const response = await chrome.tabs.sendMessage(tabId, message);
      if (response) return response;
    } catch (_) {}
    await chrome.scripting.executeScript({ target: { tabId }, files });
    await sleep(140);
    return chrome.tabs.sendMessage(tabId, message);
  }

  async function selectValidatedModel(tabId, model) {
    await ensureContent(tabId);
    const authority = globalThis.__CHAT2API_MODEL_SWITCH_V149__;
    if (!authority?.safeSelect) throw new Error("Model switch authority v149 was not initialized");
    const response = await authority.safeSelect(tabId, model);
    if (!response?.ok || response?.data?.validated !== true) {
      const failure = new Error(response?.error || `Worker failed to select and verify model: ${model}`);
      failure.code = String(response?.code || "model_selection_unconfirmed");
      failure.stage = String(response?.stage || "worker-model-picker-selection");
      failure.model_evidence = response?.evidence || [];
      failure.model_after = response?.after || [];
      throw failure;
    }
    return response.data || {};
  }

  const UNRECOGNIZED_REASONING_CONTROL = new Set([
    "reasoning_control_not_found", "reasoning_menu_open_failed", "reasoning_state_untrusted",
  ]);

  async function prepareReasoning(tabId, reasoning) {
    if (!reasoning) return { ok: true, skipped: true, fallback_to_page_default: true,
      reason: "not-requested", effective_reasoning: null };
    // A requested level must never be silently served as another level.
    // Extra-high needs its own page control and proof before it can be admitted.
    if (reasoning === "extra-high") {
      const failure = new Error("ChatGPT extra-high reasoning is not supported by this Worker controller");
      failure.code = "reasoning_level_unsupported";
      failure.stage = "worker-reasoning-control";
      throw failure;
    }
    const response = await sendWithScript(
      tabId,
      { type: "chat2api.reasoning.prepare.v7", reasoning_level: reasoning },
      ["content_reasoning_v7.js"],
    );
    if (!response?.ok) {
      const code = String(response?.code || "reasoning_selection_failed");
      const verification = response?.diagnostics?.verification || null;
      if (UNRECOGNIZED_REASONING_CONTROL.has(code) ||
          UNRECOGNIZED_REASONING_CONTROL.has(String(verification?.code || ""))) {
        // The page, not the old DOM selector, owns its default effort. Do not
        // claim the explicitly requested effort was applied or verified.
        return { ok: true, skipped: true, fallback_to_page_default: true,
          reason: "reasoning-control-unrecognized", requested_reasoning: reasoning,
          effective_reasoning: null, error_code: code, verification };
      }
      const failure = new Error(response?.error || "Unable to select requested reasoning level: " + reasoning);
      failure.code = String(response?.code || "reasoning_selection_failed");
      failure.stage = "worker-reasoning-control";
      failure.verification = response?.diagnostics?.verification || null;
      throw failure;
    }
    return response.data || {};
  }

  async function preflightRequest(tabId, message) {
    const response = await sendWithScript(
      tabId,
      { type: "chat2api.request.preflight", requestId: message.request_id, prompt: message.prompt || "" },
      ["content_request_v2.js", "content_multimodal.js", "content_request_v3.js", "content_multimodal_v4.js", "content_request_v4.js", "content_request_v5.js", "content_runtime_log.js"],
    );
    if (!response?.ok) throw new Error(response?.error || "ChatGPT composer preflight failed");
    return response.data || {};
  }

  async function prepareAttachments(tabId, attachments) {
    if (!Array.isArray(attachments) || !attachments.length) return {};
    const response = await sendWithScript(
      tabId,
      { type: "chat2api.attach.prepare.v4", attachments },
      ["content_multimodal.js", "content_multimodal_v4.js", "content_runtime_log.js"],
    );
    if (!response?.ok) throw new Error(response?.error || "Unable to attach files to ChatGPT");
    return response.data || {};
  }

  async function persistPrepared(model, reasoning, diagnostics) {
    await chrome.storage.local.set({
      currentModel: model,
      currentReasoning: reasoning || null,
      lastRequestedModel: model,
      lastRequestedReasoning: reasoning || null,
      lastEffectiveModel: diagnostics?.effective_model ?? null,
      lastEffectiveReasoning: reasoning || null,
      lastModelSelectionError: "",
      lastModelDiagnostics: diagnostics || {},
      modelRouterVersion: "v145-dynamic-library",
    });
    if (typeof sendExtensionStatus === "function") await sendExtensionStatus(false).catch(() => {});
  }

  discoverModels = async function discoverValidatedModels(_tab, force = false) {
    const authority = globalThis.__CHAT2API_BACKGROUND_MODEL_LIBRARY_V145__;
    // No discovery or validation is allowed as a side effect of routing/refresh.
    const { settings, rows } = await validatedLibrary();
    return {
      models: rows,
      current_model: rows.some(item => item.id === settings.currentModel) ? settings.currentModel : null,
      current_reasoning: settings.currentReasoning || null,
      validation_state: settings.modelValidationState,
      validation_revision: Number(settings.modelValidationRevision || 0),
      selection_strategy: "worker-validated-library-v145",
    };
  };

  sendExtensionStatus = async function sendDynamicModelStatus(forceModelDiscovery = false) {
    const authority = globalThis.__CHAT2API_BACKGROUND_MODEL_LIBRARY_V145__;
    if (typeof authority?.publishStatus === "function") {
      const result = await authority.publishStatus(false);
      if (typeof authority?.syncObservedChoices === "function") {
        void authority.syncObservedChoices(forceModelDiscovery ? "forced-model-router-status" : "model-router-status");
      }
      return result;
    }
    const settings = await config();
    const tabs = await chatTabs();
    let bound = null;
    if (Number.isInteger(settings.boundTabId)) bound = tabs.find(tab => tab.id === settings.boundTabId) || null;
    const { rows } = await validatedLibrary();
    return trySendSocket({
      type: "extension.status",
      metadata: {
        extension_version: chrome.runtime.getManifest().version,
        tab_count: tabs.length,
        bound_tab_id: bound?.id || null,
        bound_url: bound?.url || "",
        bound_title: bound?.title || "",
        models: rows,
        current_model: rows.some(item => item.id === settings.currentModel) ? settings.currentModel : null,
        model_validation_state: settings.modelValidationState || "pending",
        model_validation_revision: Number(settings.modelValidationRevision || 0),
        capabilities: ["text", "vision", "file-understanding", "image-generation", "model-selection", "reasoning-selection", "diagnostics"],
      },
    });
  };

  handleServerMessage = async function handleDynamicModelRouting(message) {
    if (message?.type !== "chat.request") return baseHandleServerMessage(message);
    const routingStarted = Date.now();
    let requestedModel = null;
    let requestedReasoning = reasoningLevel(message.options || {});
    try {
      const defaultModelRequested = !canonicalModel(message.options?.model || message.model || "default");
      const freeDefaultCompat = !defaultModelRequested && message.options?.free_default_route === true;
      requestedModel = defaultModelRequested ? "default" :
        await resolveRequestedModel(message.options?.model || message.model || "", freeDefaultCompat);
      const tab = await resolveTargetTab();
      const tabReadyMs = Date.now() - routingStarted;
      await ensureContent(tab.id);
      if(freeDefaultCompat && !await freeDefaultComposerEligible(tab)) {
        const error=new Error("Server Free-default route lacks live Free no-picker evidence on the assigned tab");
        error.code="worker_free_default_evidence_unready";
        error.stage="worker-free-default-account-verification";
        throw error;
      }
      const preflightDiagnostics = await preflightRequest(tab.id, message);
      // A Free composer may have no model picker. Do not request an impossible
      // picker selection, and do not record the default as a verified served model.
      const selected = (defaultModelRequested || freeDefaultCompat) ? { current_model: null } :
        await selectValidatedModel(tab.id, requestedModel);
      const reasoningDiagnostics = await prepareReasoning(tab.id, requestedReasoning);
      const effectiveReasoning = reasoningDiagnostics.fallback_to_page_default ? null : requestedReasoning;
      const attachmentDiagnostics = await prepareAttachments(tab.id, message.attachments || []);
      let preSendModelProof=null;
      if (!defaultModelRequested && !freeDefaultCompat) {
        const authority=globalThis.__CHAT2API_MODEL_SWITCH_V149__;
        if (typeof authority?.safeConfirmBeforeRequest!=="function") {
          const error=new Error("Live model pre-send inspector is unavailable");
          error.code="model_pre_send_inspector_unavailable";
          error.stage="verify-model-before-request";
          throw error;
        }
        const inspected=await authority.safeConfirmBeforeRequest(tab.id,requestedModel);
        if (!inspected?.ok || inspected?.data?.confirmed!==true) {
          const error=new Error(inspected?.error ||
            "ChatGPT model changed or became unverified before request submission");
          error.code=String(inspected?.code||"model_pre_send_selection_changed");
          error.stage=String(inspected?.stage||"verify-model-before-request");
          error.model_after=inspected?.after || [];
          throw error;
        }
        preSendModelProof=inspected.data;
      }
      const diagnostics = {
        ...preflightDiagnostics,
        ...attachmentDiagnostics,
        model_library_revision: LIBRARY_REVISION,
        model_library_authority: defaultModelRequested ? "page-default-no-ui" :
          freeDefaultCompat ? "free-default-compatibility-unverified" : "worker-validated",
        logical_requested_model: requestedModel,
        model_default_no_ui: defaultModelRequested,
        logical_requested_reasoning: requestedReasoning || null,
        effective_model: (defaultModelRequested || freeDefaultCompat) ? null : requestedModel,
        effective_reasoning: effectiveReasoning || null,
        reasoning_default_unverified: Boolean(reasoningDiagnostics.fallback_to_page_default),
        model_selection_validated: !defaultModelRequested && !freeDefaultCompat &&
          preSendModelProof?.confirmed===true,
        model_selection_proof_stage:preSendModelProof
          ? "after-reasoning-and-attachments-before-submit" : "default-route-unverified",
        model_selection_confirmation_method:preSendModelProof?.validation_method || null,
        model_selection_current: (defaultModelRequested || freeDefaultCompat) ? null :
          (selected.current_model || selected.model || requestedModel),
        reasoning_selection: reasoningDiagnostics,
        tab_ready_ms: tabReadyMs,
        routing_ms: Date.now() - routingStarted,
        tab_id: tab.id,
      };
      // A no-selection call must not replace trusted current-model catalog state.
      if (!defaultModelRequested) await persistPrepared(requestedModel, effectiveReasoning, diagnostics);
      await trySendSocket({ type: "chat.diagnostics", request_id: message.request_id, diagnostics });
      const dispatchOptions = { ...(message.options || {}) };
      if (reasoningDiagnostics.fallback_to_page_default) {
        delete dispatchOptions.reasoning_level;
        delete dispatchOptions.reasoning_effort;
        delete dispatchOptions.reasoning;
      }
      const response = await chrome.tabs.sendMessage(tab.id, {
        type: "chat2api.request",
        requestId: message.request_id,
        prompt: message.prompt,
        attachments: message.attachments || [],
        options: {
          ...dispatchOptions,
          // The browser UI has already been switched and verified above. Keep
          // legacy content handlers from running their old static model picker;
          // v144 MAIN-world authority still rewrites the outgoing request to the
          // server-authoritative transport model.
          model: "chatgpt-web",
          requested_model: requestedModel,
          effective_model: (defaultModelRequested || freeDefaultCompat) ? null : requestedModel,
          requested_reasoning: effectiveReasoning || null,
          effective_reasoning: effectiveReasoning || null,
          model_prepared: !defaultModelRequested && !freeDefaultCompat,
          model_selection_strategy: defaultModelRequested ? "page-default-no-ui" :
            freeDefaultCompat ? "free-default-compatibility-unverified" : "worker-model-library-v145",
          chat2api_diagnostics: diagnostics,
        },
      });
      if (!response?.ok) throw new Error(response?.error || "ChatGPT tab rejected the request");
    } catch (error) {
      const text = String(error?.message || error);
      const diagnostics = {
        ...(error?.routingDiagnostics || {}),
        error_code: String(error?.code || "chat_routing_failed"),
        error_message: text,
        error_stage: error?.stage || "worker-model-library-routing",
        reasoning_verification: error?.verification || null,
        model_selection_evidence: Array.isArray(error?.model_evidence) ? error.model_evidence.slice(0,15) : [],
        model_selection_after: Array.isArray(error?.model_after) ? error.model_after.slice(0,15) : [],
        logical_requested_model: requestedModel,
        logical_requested_reasoning: requestedReasoning || null,
        effective_model: requestedModel === "default" ? null : requestedModel,
        effective_reasoning: requestedReasoning || null,
        model_library_revision: LIBRARY_REVISION,
        routing_ms: Date.now() - routingStarted,
      };
      await chrome.storage.local.set({
        lastRequestedModel: requestedModel,
        lastRequestedReasoning: requestedReasoning || null,
        lastEffectiveModel: requestedModel,
        lastEffectiveReasoning: requestedReasoning || null,
        lastModelSelectionError: text,
        lastModelDiagnostics: diagnostics,
      });
      await trySendSocket({ type: "chat.diagnostics", request_id: message.request_id, diagnostics });
      const failure = error instanceof Error ? error : new Error(text);
      failure.code = diagnostics.error_code;
      failure.stage = diagnostics.error_stage;
      failure.routingDiagnostics = diagnostics;
      throw failure;
    }
  };
})();
