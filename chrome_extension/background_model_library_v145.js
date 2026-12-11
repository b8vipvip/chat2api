(() => {
  const KEY = "__CHAT2API_BACKGROUND_MODEL_LIBRARY_V145__";
  if (globalThis[KEY]) return;

  const REVISION = 145;
  const CHATGPT_URLS = ["https://chatgpt.com/*", "https://www.chatgpt.com/*", "https://chat.openai.com/*"];
  const runtimeNonce = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random()}`;
  const state = { timer: null, running: null, discoveryRunning: null, lastDiscoveryAt: 0, lastTrigger: "startup", runtimeNonce };
  globalThis[KEY] = state;

  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

  function isChatGptUrl(value = "") {
    try { return ["chatgpt.com", "www.chatgpt.com", "chat.openai.com"].includes(new URL(value).hostname); }
    catch (_) { return false; }
  }

  async function targetTab() {
    const settings = await chrome.storage.local.get({ boundTabId: null });
    if (Number.isInteger(settings.boundTabId)) {
      try {
        const tab = await chrome.tabs.get(settings.boundTabId);
        if (tab?.id && isChatGptUrl(tab.url || tab.pendingUrl || "")) return tab;
      } catch (_) {}
    }
    const tabs = await chrome.tabs.query({ url: CHATGPT_URLS });
    const candidates = tabs.filter(tab => Number.isInteger(tab.id) && isChatGptUrl(tab.url || tab.pendingUrl || ""));
    if (!candidates.length) throw new Error("No ChatGPT tab is available for Worker model validation");
    return candidates[0];
  }

  async function settingsSnapshot() {
    return chrome.storage.local.get({
      clientId: "",
      boundTabId: null,
      socketState: "disconnected",
      socketUpdatedAt: "",
      models: [],
      currentModel: null,
      currentReasoning: null,
      modelValidationState: "pending",
      modelValidationRevision: 0,
      modelValidationTrigger: "",
      modelValidationError: "",
      modelValidationRuntimeNonce: "",
      modelValidationBoundTabId: null,
      modelValidationSocketUpdatedAt: "",
      modelValidationClientId: "",
      modelValidationCandidateCount: 0,
      modelValidationValidatedCount: 0,
      modelValidationUpdatedAt: "",
      modelObservedChoices: [],
    });
  }

  function validationFresh(settings) {
    return Boolean(
      settings.modelValidationState === "validated" &&
      Number(settings.modelValidationRevision || 0) >= REVISION &&
      settings.modelValidationRuntimeNonce === runtimeNonce &&
      // Linux/Windows Worker automation often has no manually bound tab.
      // The validator selects a real ChatGPT tab and saves its ID.  Comparing
      // that ID to null invalidated every otherwise successful discovery.
      (settings.boundTabId == null ||
        settings.modelValidationBoundTabId === settings.boundTabId) &&
      Number.isInteger(settings.modelValidationBoundTabId) &&
      String(settings.modelValidationSocketUpdatedAt || "") === String(settings.socketUpdatedAt || "") &&
      String(settings.modelValidationClientId || "") === String(settings.clientId || "") &&
      Array.isArray(settings.models) &&
      settings.models.length > 0 &&
      settings.models.every(item => item && item.validated === true && Number(item.validation_revision || 0) >= REVISION)
    );
  }

  async function markPending(trigger) {
    await chrome.storage.local.set({
      models: [],
      currentModel: null,
      modelsUpdatedAt: 0,
      modelValidationState: "pending",
      modelValidationRevision: REVISION,
      modelValidationTrigger: trigger,
      modelValidationError: "",
      modelValidationRuntimeNonce: runtimeNonce,
      modelValidationBoundTabId: null,
      modelValidationSocketUpdatedAt: "",
      modelValidationClientId: "",
      modelValidationCandidateCount: 0,
      modelValidationValidatedCount: 0,
      modelValidationUpdatedAt: new Date().toISOString(),
      modelObservedChoices: [],
    });
  }

  async function ensureValidator(tabId, options = {}) {
    const message = { type: "chat2api.models.validate.v145", automatic: options.automatic === true, allow_idle_focus: options.allowIdleFocus === true };
    try {
      const response = await chrome.tabs.sendMessage(tabId, message);
      if (response) return response;
    } catch (_) {}
    await chrome.scripting.executeScript({ target: { tabId }, files: ["content_model_library_v145.js"] });
    await delay(120);
    try { return await chrome.tabs.sendMessage(tabId, message); }
    catch (error) {
      // ChatGPT may reload its content scripts while the picker is inspected.
      // Re-query the current tab and retry once after the new document settles.
      await delay(900);
      const live = await chrome.tabs.get(tabId);
      if (!live?.id || !isChatGptUrl(live.url || live.pendingUrl || "")) throw error;
      await chrome.scripting.executeScript({ target: { tabId }, files: ["content_model_library_v145.js"] }).catch(() => {});
      return chrome.tabs.sendMessage(tabId, message);
    }
  }

  async function publishStatus(forceValidation = false) {
    if (forceValidation) {
      await validateNow("forced-status").catch(() => {});
    }
    const settings = await settingsSnapshot();
    const tabs = await chatTabs();
    let bound = null;
    if (Number.isInteger(settings.boundTabId)) bound = tabs.find(tab => tab.id === settings.boundTabId) || null;
    const fresh = validationFresh(settings);
    const models = fresh ? settings.models : [];
    const currentModel = fresh ? settings.currentModel : null;
    const capabilities = [
      "text", "vision", "file-understanding", "image-generation", "model-selection",
      "reasoning-selection", "worker-model-validation-v145", "foreground-page-focus", "diagnostics", "estimated-token-usage",
      "extension-runtime-log",
    ];
    return trySendSocket({
      type: "extension.status",
      metadata: {
        extension_version: chrome.runtime.getManifest().version,
        worker_page_focus_required: false,
        tab_count: tabs.length,
        bound_tab_id: bound?.id || null,
        bound_url: bound?.url || "",
        bound_title: bound?.title || "",
        models,
        current_model: currentModel,
        current_reasoning: fresh ? (settings.currentReasoning || null) : null,
        model_validation_state: fresh ? "validated" : String(settings.modelValidationState || "pending"),
        model_validation_revision: REVISION,
        model_validation_trigger: settings.modelValidationTrigger || state.lastTrigger,
        model_validation_error: settings.modelValidationError || null,
        model_validation_candidate_count: Number(settings.modelValidationCandidateCount || 0),
        model_validation_validated_count: fresh ? models.length : 0,
        model_validation_updated_at: settings.modelValidationUpdatedAt || null,
        model_observed_choices: Array.isArray(settings.modelObservedChoices) ? settings.modelObservedChoices : [],
        model_library_fresh: fresh,
        capabilities,
        ...(typeof nativeCapacityControlMetadata === "function" ? nativeCapacityControlMetadata() : {}),
      },
    });
  }

  async function validateNow(trigger = "manual") {
    if (state.running) return state.running;
    if (state.discoveryRunning) return {ok:false,deferred:true,error:"Model synchronization already running"};
    state.lastTrigger = trigger;
    state.running = (async () => {
      await markPending(trigger);
      await chrome.storage.local.set({
        modelValidationState: "validating",
        modelValidationStartedAt: new Date().toISOString(),
      });
      await publishStatus(false).catch(() => {});
      try {
        const tab = await targetTab();
        const response = await ensureValidator(tab.id);
        if (!response?.ok) {
          const error = new Error(response?.error || "Worker model validation failed");
          error.code = response?.code || "model_validation_failed";
          throw error;
        }
        const data = response.data || {};
        const models = (Array.isArray(data.models) ? data.models : []).filter(item =>
          item && typeof item === "object" && item.validated === true && Number(item.validation_revision || 0) >= REVISION,
        );
        const observed = (Array.isArray(data.observed_models) ? data.observed_models : [])
          .filter(item => item && typeof item.id === "string")
          .map((item, index) => ({ id: item.id, label: String(item.label || item.id), source: "chatgpt-model-picker", validated: false, selectable: item.enabled === true, picker_order: index, observed_at: item.observed_at || null }));
        await chrome.storage.local.set({ modelObservedChoices: observed });
        if (!models.length) throw new Error(observed.length
          ? "ChatGPT picker choices observed, but no concrete model is selected and verified"
          : "Worker model validation found no usable normal models");
        const snapshot = await settingsSnapshot();
        await chrome.storage.local.set({
          models,
          modelObservedChoices: observed,
          currentModel: data.current_model || null,
          modelsUpdatedAt: Date.now(),
          modelValidationState: "validated",
          modelValidationRevision: REVISION,
          modelValidationTrigger: trigger,
          modelValidationError: "",
          modelValidationCandidateCount: Number(data.candidate_count || models.length),
          modelValidationValidatedCount: models.length,
          modelValidationRuntimeNonce: runtimeNonce,
          modelValidationBoundTabId: tab.id,
          modelValidationSocketUpdatedAt: snapshot.socketUpdatedAt || "",
          modelValidationClientId: snapshot.clientId || "",
          modelValidationUpdatedAt: data.validated_at || new Date().toISOString(),
        });
        await publishStatus(false);
        return { ok: true, models, current_model: data.current_model || null };
      } catch (error) {
        const message = String(error?.message || error);
        const busy = String(error?.code || "") === "model_validation_busy" || /validation (?:deferred|interrupted).*active/i.test(message);
        await chrome.storage.local.set({
          models: [],
          currentModel: null,
          modelsUpdatedAt: Date.now(),
          modelValidationState: busy ? "pending" : "failed",
          modelValidationRevision: REVISION,
          modelValidationTrigger: trigger,
          modelValidationError: message,
          modelValidationValidatedCount: 0,
          modelValidationRuntimeNonce: runtimeNonce,
          modelValidationUpdatedAt: new Date().toISOString(),
        });
        await publishStatus(false).catch(() => {});
        if (busy) {
          // Manual tasks never retry without a new administrator action.
          return { ok: false, deferred: true, error: message };
        }
        // Reattempt after page navigation or a transient Chrome message-port
        // closure instead of leaving the Worker catalog failed indefinitely.
        // Manual tasks never retry without a new administrator action.
        throw error;
      }
    })().finally(() => { state.running = null; });
    return state.running;
  }

  async function syncObservedChoices(trigger = "automatic-picker-sync", force = false) {
    if (state.discoveryRunning) return state.discoveryRunning;
    if (state.running) return { ok: false, deferred: true };
    const before = await settingsSnapshot();
    // Recheck after yielding to storage; another status callback may have started.
    if (state.discoveryRunning) return state.discoveryRunning;
    if (state.running) return {ok:false,deferred:true};
    const observedBefore = Array.isArray(before.modelObservedChoices) ? before.modelObservedChoices : [];
    const updatedAt = Date.parse(before.modelValidationUpdatedAt || "");
    const sameConnection =
      before.modelValidationRuntimeNonce === runtimeNonce &&
      String(before.modelValidationClientId || "") === String(before.clientId || "") &&
      String(before.modelValidationSocketUpdatedAt || "") === String(before.socketUpdatedAt || "") &&
      (before.boundTabId == null || before.boundTabId === before.modelValidationBoundTabId);
    if (
      !force && (observedBefore.length || before.modelValidationState === "default-only") &&
      sameConnection &&
      ["discovered", "validated", "default-only"].includes(String(before.modelValidationState || "")) &&
      Number.isFinite(updatedAt) &&
      Date.now() - updatedAt < 4 * 60 * 1000
    ) return { ok: true, skipped: true };
    if (!force && state.lastDiscoveryAt && Date.now() - state.lastDiscoveryAt < 60 * 1000) {
      return { ok: true, skipped: true };
    }
    state.lastDiscoveryAt = Date.now();
    state.discoveryRunning = (async () => {
      try {
        const tab = await targetTab();
        const response = await ensureValidator(tab.id, { automatic: true, allowIdleFocus: force });
        const noPicker = !response?.ok && (
          response?.code === "model_menu_no_concrete_choices" ||
          String(response?.error || "") === "ChatGPT model picker was not found"
        );
        let accountEvidence = "";
        if (noPicker) {
          const profile = await globalThis.chat2apiDetectAccountProfileV20?.(true, tab);
          accountEvidence = `Account plan evidence: type=${String(profile?.account_type || "unknown")}; confidence=${String(profile?.confidence || "low")}; plan_confirmed=${profile?.plan_confirmed === true}; strategy=${String(profile?.strategy || "unknown")}; model_control_present=${String(profile?.model_control_present)}; composer_ready=${profile?.composer_ready === true}`;
          if (profile?.account_type === "free" && profile.plan_confirmed === true &&
              ["medium", "high"].includes(profile.confidence) &&
              profile.model_control_present === false && profile.composer_ready === true &&
              profile.tab_id === tab.id) {
            const latest = await settingsSnapshot();
            await chrome.storage.local.set({
              modelObservedChoices: [], models: [], currentModel: null, currentReasoning: null,
              modelsUpdatedAt: 0, modelValidationState: "default-only",
              modelValidationRevision: REVISION, modelValidationTrigger: trigger,
              modelValidationError: "", modelValidationCandidateCount: 0,
              modelValidationValidatedCount: 0, modelValidationRuntimeNonce: runtimeNonce,
              modelValidationBoundTabId: tab.id,
              modelValidationSocketUpdatedAt: latest.socketUpdatedAt || "",
              modelValidationClientId: latest.clientId || "",
              modelValidationUpdatedAt: new Date().toISOString(),
            });
            await publishStatus(false);
            return {ok: true, default_only: true, observed_models: []};
          }
        }
        if (!response?.ok) {
          if (String(response?.code || "") === "model_validation_busy") {
            state.lastDiscoveryAt = 0;
            return { ok: false, deferred: true };
          }
          throw new Error([response?.error || "ChatGPT model picker inspection failed", accountEvidence].filter(Boolean).join("; "));
        }
        const data = response.data || {};
        const observed = (Array.isArray(data.observed_models) ? data.observed_models : [])
          .filter(item => item && typeof item.id === "string" && item.enabled === true)
          .map((item, index) => ({
            id: String(item.id).trim().slice(0, 128),
            label: String(item.label || item.id).slice(0, 160),
            source: "chatgpt-picker-observed",
            validated: false,
            selectable: true,
            picker_order: index,
            observed_at: data.validated_at || new Date().toISOString(),
          }))
          .filter(item => /^[a-z0-9._:-]{1,128}$/i.test(item.id));
        if (!observed.length) {
          state.lastDiscoveryAt = 0;
          throw new Error("No selectable concrete model choices");
        }
        const latest = await settingsSnapshot();
        const observedIds = new Set(observed.map(item => item.id));
        const stillValidated = (Array.isArray(latest.models) ? latest.models : [])
          .filter(item => item && item.validated === true &&
            Number(item.validation_revision || 0) >= REVISION && observedIds.has(String(item.id || "")));
        const preserveValidated = validationFresh(latest) && stillValidated.length > 0;
        await chrome.storage.local.set({
          modelObservedChoices: observed,
          models: preserveValidated ? stillValidated : [],
          currentModel: preserveValidated && observedIds.has(String(latest.currentModel || ""))
            ? latest.currentModel : null,
          currentReasoning: preserveValidated ? latest.currentReasoning || null : null,
          modelsUpdatedAt: preserveValidated ? Number(latest.modelsUpdatedAt || Date.now()) : 0,
          modelValidationState: preserveValidated ? "validated" : "discovered",
          modelValidationRevision: REVISION,
          modelValidationTrigger: trigger,
          modelValidationError: "",
          modelValidationCandidateCount: observed.length,
          modelValidationValidatedCount: preserveValidated ? stillValidated.length : 0,
          modelValidationRuntimeNonce: runtimeNonce,
          modelValidationBoundTabId: tab.id,
          modelValidationSocketUpdatedAt: latest.socketUpdatedAt || "",
          modelValidationClientId: latest.clientId || "",
          modelValidationUpdatedAt: data.validated_at || new Date().toISOString(),
        });
        await publishStatus(false).catch(() => {});
        return { ok: true, observed_models: observed };
      } catch (error) {
        const busy = String(error?.code || "") === "model_validation_busy";
        if (busy) state.lastDiscoveryAt = 0;
        // Automatic discovery failures must be visible too. Keep valid
        // catalog evidence, but publish the reason an empty catalog remains
        // pending and retry sooner than the normal one-minute scan throttle.
        const latest=await settingsSnapshot();
        if (!busy && (force || !validationFresh(latest) && !latest.modelObservedChoices?.length && latest.modelValidationState!=="default-only")) {
          await chrome.storage.local.set({
            modelValidationState: "failed", modelValidationRevision: REVISION,
            modelValidationError: String(error?.message || error).slice(0,600),
            modelValidationTrigger: trigger, modelValidationUpdatedAt: new Date().toISOString(),
          });
          await publishStatus(false).catch(()=>{});
          if(!force)state.lastDiscoveryAt=Date.now()-45000;
        }
        return { ok: false, deferred: busy, error: String(error?.message || error) };
      }
    })().finally(() => { state.discoveryRunning = null; });
    return state.discoveryRunning;
  }

  function scheduleObservedSync(trigger, delayMs = 1400) {
    setTimeout(() => {
      syncObservedChoices(trigger).catch(error =>
        console.warn("chat2api automatic ChatGPT model catalog sync", error));
    }, Math.max(0, delayMs));
  }

  function schedule(trigger, delayMs = 700) {
    state.lastTrigger = trigger;
    clearTimeout(state.timer);
    state.timer = setTimeout(() => {
      validateNow(trigger).catch(error => console.warn("chat2api Worker model validation", error));
    }, Math.max(0, delayMs));
  }

  // Final compatibility boundary: legacy callers may ask to "discover" models,
  // but discovery now means a fresh Worker validation, never a static fallback.
  discoverModels = async function discoverValidatedModelsV145(_tab, force = false) {
    // Explicit discovery tasks use model.task.v147; status reads are side-effect free.
    const settings = await settingsSnapshot();
    return {
      models: validationFresh(settings) ? settings.models : [],
      current_model: validationFresh(settings) ? settings.currentModel : null,
      validation_state: settings.modelValidationState,
      validation_revision: REVISION,
    };
  };
  sendExtensionStatus = async function sendValidatedExtensionStatusV145(forceModelDiscovery = false) {
    const result = await publishStatus(false);
    void syncObservedChoices(forceModelDiscovery ? "forced-worker-status" : "worker-status");
    return result;
  };

  state.validateNow = validateNow;
  state.publishStatus = publishStatus;
  state.syncObservedChoices = syncObservedChoices;
  state.validationFresh = validationFresh;

  // Read-only picker discovery keeps the visible Web Chat catalog aligned with
  // the connected ChatGPT account. It never selects or switches a model.
  const publishAndSync = trigger => {
    publishStatus(false).catch(() => {});
    scheduleObservedSync(trigger);
  };

  const MODEL_CATALOG_REFRESH_ALARM = "chat2api-model-catalog-refresh-v145";
  try {
    chrome.alarms?.create?.(MODEL_CATALOG_REFRESH_ALARM, { periodInMinutes: 5 });
  } catch (_) {}
  chrome.alarms?.onAlarm?.addListener?.(alarm => {
    if (alarm?.name === MODEL_CATALOG_REFRESH_ALARM) {
      scheduleObservedSync("periodic-chatgpt-picker-refresh", 0);
    }
  });
  chrome.runtime.onStartup?.addListener?.(() => publishAndSync("worker-startup"));
  chrome.runtime.onInstalled?.addListener?.(() => publishAndSync("worker-installed"));
  chrome.tabs.onUpdated?.addListener?.((tabId, changeInfo, tab) => {
    if (changeInfo?.status === "complete" && isChatGptUrl(tab?.url || tab?.pendingUrl || "")) {
      scheduleObservedSync("chatgpt-tab-ready");
    }
  });
  chrome.tabs.onActivated?.addListener?.(async ({ tabId }) => {
    try {
      const tab = await chrome.tabs.get(tabId);
      if (isChatGptUrl(tab?.url || tab?.pendingUrl || "")) scheduleObservedSync("chatgpt-tab-activated");
    } catch (_) {}
  });

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message?.type !== "chat2api.models.validate.background.v145") return false;
    validateNow(message.trigger || "manual")
      .then(data => sendResponse({ ok: data?.ok !== false, data }))
      .catch(error => sendResponse({ ok: false, error: String(error?.message || error) }));
    return true;
  });

  // Server-authorized model.task.v147 remains the only path that can explicitly
  // verify a requested model by selecting it. Automatic sync only reads the picker.
  const previousServerMessage = typeof handleServerMessage === "function" ? handleServerMessage : async () => {};
  let activeTask = null;
  handleServerMessage = async function modelTaskCommandV147(message) {
    if (message?.type !== "model.task.v147") return previousServerMessage(message);
    const taskId = String(message.task_id || "");
    if (!/^mtask_[0-9a-f]{32}$/.test(taskId)) return;
    if (activeTask) {
      await trySendSocket({type:"extension.status",metadata:{model_task_report_v147:{
        task_id:taskId,state:"failed",progress:100,error:"Worker model task is already running",
        logs:["Rejected concurrent model task"],models:[],
      }}});
      return;
    }
    activeTask = taskId;
    const logs = [];
    const kind = message.action === "validate" ? "validate" : "sync";
    const log = detail => {
      const line = new Date().toISOString()+" "+String(detail).slice(0,300);
      logs.push(line);
      if(logs.length > 65) logs.shift();
    };
    const report = async (stateName, progress, error = "", models = []) => {
      await trySendSocket({type:"extension.status",metadata:{model_task_report_v147:{
        task_id:taskId,action:kind,state:stateName,progress,error:String(error).slice(0,600),
        models,logs:[...logs],
      }}});
    };
    try {
      log("Worker accepted server-authorized task "+kind);
      await report("running", 10);
      if (kind === "sync") {
        await report("running", 30);
        let result;
        const deadline = Date.now() + 100000;
        do {
          result = await syncObservedChoices("admin-model-sync", true);
          if (!result?.deferred) break;
          log("ChatGPT busy; waiting for safe model synchronization");
          await delay(3000);
        } while (Date.now() < deadline);
        if (!result?.ok || result.skipped) throw new Error(result?.error || "Model synchronization could not obtain fresh picker evidence");
        const ids = (result.observed_models || []).map(row=>row.id);
        log(result.default_only ? "Free account: default model (actual model name unavailable)" : "Synced selectable picker choices: "+ids.join(", "));
        await report("completed",100,"",result.default_only ? ["default"] : ids);
      } else {
        if (state.discoveryRunning) await state.discoveryRunning;
        const tab = await targetTab();
        log("Resolved ChatGPT tab "+tab.id);
        await report("running", 30);
        const requested = String(message.model||"").trim().toLowerCase();
        if(!/^[a-z0-9._:-]{1,128}$/.test(requested))throw new Error("Invalid model identifier");
        log("Requested explicit model validation: "+requested);
        const authority = globalThis.__CHAT2API_MODEL_SWITCH_V149__;
        if (!authority?.safeSelect) throw new Error("Model switch authority v149 was not initialized");
        const response = await authority.safeSelect(tab.id, requested);
        if(!response?.ok || response?.data?.validated!==true) {
          log("Picker selection failure code="+String(response?.code||"unknown")+
              " stage="+String(response?.stage||"unknown"));
          for(const choice of (response?.evidence||[]).slice(0,12))
            log("Picker before id="+choice.id+" enabled="+choice.enabled+" selected="+choice.selected+
              " notice="+Boolean(choice.sunset_notice));
          for(const choice of (response?.after||[]).slice(0,12))
            log("Picker after id="+choice.id+" enabled="+choice.enabled+" selected="+choice.selected);
          throw new Error(response?.error||"Worker could not confirm requested model in ChatGPT picker");
        }
        const settings=await settingsSnapshot();
        const observed=Array.isArray(settings.modelObservedChoices)?settings.modelObservedChoices:[];
        const old=Array.isArray(settings.models)?settings.models:[];
        const verified=[
          ...old.filter(row=>row?.validated===true&&Number(row.validation_revision||0)>=REVISION&&row.id!==requested),
          {id:requested,label:observed.find(row=>row.id===requested)?.label||requested,selected:true,
           validated:true,validation_revision:REVISION,validated_at:new Date().toISOString(),
           validation_method:"admin-explicit-picker-selection-v147",capabilities:["text"]},
        ];
        await chrome.storage.local.set({
          models:verified,currentModel:requested,modelValidationState:"validated",
          modelValidationRevision:REVISION,modelValidationError:"",
          modelValidationTrigger:"admin-manual-verify",
          modelValidationCandidateCount:observed.length,modelValidationValidatedCount:verified.length,
          modelValidationRuntimeNonce:runtimeNonce,modelValidationBoundTabId:tab.id,
          modelValidationSocketUpdatedAt:settings.socketUpdatedAt||"",
          modelValidationClientId:settings.clientId||"",
          modelValidationUpdatedAt:new Date().toISOString(),
        });
        log("Explicit model picker selection confirmed: "+requested+" by "+String(response.data?.validation_method||"picker-dom")+
          " attempts="+String(response.data?.inspection_attempts||0)+" initial="+String(response.data?.original_model||"unknown"));
        await publishStatus(false);
        await report("completed",100,"",[requested]);
      }
    } catch (error) {
      const failure = String(error?.message||error);
      log("FAILED: "+failure);
      if (kind === "validate") await chrome.storage.local.set({
        modelValidationError:failure, modelValidationTrigger:"admin-manual-"+kind,
      });
      await publishStatus(false).catch(()=>{});
      await report("failed",100,failure);
    } finally {
      activeTask = null;
    }
  };
  publishStatus(false).catch(error=>console.warn("Worker model status",error));
})();
