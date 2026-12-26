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

  async function validatedLibrary() {
    const settings = await chrome.storage.local.get({
      models: [], modelObservedChoices: [], currentModel: null,
      modelValidationState: "pending", modelValidationRevision: 0,
    });
    const rows = [];
    const seen = new Set();
    // Preserve an observed, unverified model for explicit administrator
    // synchronization. Request execution never turns discovery into proof.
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

  async function sendWithScript(tabId, message, files) {
    try {
      const response = await chrome.tabs.sendMessage(tabId, message);
      if (response) return response;
    } catch (_) {}
    await chrome.scripting.executeScript({ target: { tabId }, files });
    await sleep(140);
    return chrome.tabs.sendMessage(tabId, message);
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
      // Status publication is read-only. Model picker discovery is available
      // only through the administrator's explicit model synchronization task.
      return authority.publishStatus(false);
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
    const requestedModel = String(
      message.options?.server_requested_model || message.options?.requested_model ||
      message.model || message.options?.model || "default"
    ).trim().slice(0, 128) || "default";
    try {
      const tab = await resolveTargetTab();
      const tabReadyMs = Date.now() - routingStarted;
      await ensureContent(tab.id);

      // The server has already mapped every external model alias to its
      // configured default. Worker execution deliberately performs no model
      // picker or reasoning-control inspection or mutation.
      const preflightDiagnostics = await preflightRequest(tab.id, message);
      const attachmentDiagnostics = await prepareAttachments(tab.id, message.attachments || []);
      const diagnostics = {
        ...preflightDiagnostics,
        ...attachmentDiagnostics,
        model_library_revision: LIBRARY_REVISION,
        model_library_authority: "server-default-no-ui",
        model_selection_strategy: "server-default-no-ui",
        logical_requested_model: requestedModel,
        server_default_model: String(message.options?.server_default_model || "").slice(0, 128) || null,
        model_default_no_ui: true,
        logical_requested_reasoning: null,
        effective_model: null,
        effective_reasoning: null,
        reasoning_default_unverified: true,
        model_selection_validated: false,
        model_selection_proof_stage: "server-default-no-picker",
        model_selection_confirmation_method: null,
        model_selection_current: null,
        tab_ready_ms: tabReadyMs,
        routing_ms: Date.now() - routingStarted,
        tab_id: tab.id,
      };
      await trySendSocket({ type: "chat.diagnostics", request_id: message.request_id, diagnostics });
      const dispatchOptions = { ...(message.options || {}) };
      delete dispatchOptions.reasoning_level;
      delete dispatchOptions.reasoning_effort;
      delete dispatchOptions.reasoning;
      // Preserve the server's per-request wire-model authority across the
      // content-script boundary; the logical API alias is not a wire model.
      if (message.options?.model_authority && typeof message.options.model_authority === "object" &&
          !Array.isArray(message.options.model_authority)) {
        dispatchOptions.model_authority = {...message.options.model_authority};
      }
      // The routed dispatcher records owner cancellation even while this
      // preflight is awaiting Chrome. Fence the actual content command here;
      // model routing owns the live chat path and bypasses background.js.
      if (typeof message.__chat2api_before_content_send === "function")
        message.__chat2api_before_content_send();
      const contentSendStarted = Date.now();
      const response = await chrome.tabs.sendMessage(tab.id, {
        type: "chat2api.request",
        requestId: message.request_id,
        prompt: message.prompt,
        attachments: message.attachments || [],
        options: {
          ...dispatchOptions,
          model: "chatgpt-web",
          requested_model: requestedModel,
          effective_model: null,
          requested_reasoning: null,
          effective_reasoning: null,
          model_prepared: false,
          server_default_model: String(message.options?.server_default_model || "").slice(0, 128) || null,
          model_selection_strategy: "server-default-no-ui",
          chat2api_diagnostics: diagnostics,
        },
      });
      if (!response?.ok) throw new Error(response?.error || "ChatGPT tab rejected the request");
      if (response.controller === "request-v6" && !response.reroute_pending &&
          (response.request_id === undefined || response.request_id === message.request_id)) {
        await trySendSocket({type:"chat.diagnostics",request_id:message.request_id,
          diagnostics:{
            worker_content_dispatch_ack_v1:true,
            worker_content_dispatch_ack_source:"background-tabs-sendMessage-request-v6",
            worker_tabs_send_message_ms:Math.max(0,Date.now()-contentSendStarted),
            worker_tab_handler_to_content_ack_ms:Math.max(0,Date.now()-routingStarted),
          }});
      }
    } catch (error) {
      if (error?.code === "chat_cancelled_before_content_dispatch") throw error;
      const text = String(error?.message || error);
      const diagnostics = {
        error_code: String(error?.code || "chat_routing_failed"),
        error_message: text,
        error_stage: error?.stage || "worker-server-default-routing",
        model_selection_strategy: "server-default-no-ui",
        logical_requested_model: requestedModel,
        effective_model: null,
        effective_reasoning: null,
        server_default_model: String(message.options?.server_default_model || "").slice(0, 128) || null,
        model_library_revision: LIBRARY_REVISION,
        routing_ms: Date.now() - routingStarted,
      };
      await chrome.storage.local.set({
        lastRequestedModel: requestedModel,
        lastRequestedReasoning: null,
        lastEffectiveModel: null,
        lastEffectiveReasoning: null,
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
