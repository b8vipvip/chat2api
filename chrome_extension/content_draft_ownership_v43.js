(() => {
  const KEY = "__CHAT2API_DRAFT_OWNERSHIP_V44__";
  if (globalThis[KEY]) return;
  const previousOwnership = globalThis.__CHAT2API_DRAFT_OWNERSHIP_V43__;
  if (previousOwnership && typeof previousOwnership === "object") {
    // Prevent the previous overlay's pending monitor/startup tasks from clearing
    // drafts after v44 takes ownership, and remove its message listener.
    previousOwnership.dispatchingRequestId = "__superseded-by-draft-ownership-v44__";
    try { chrome.runtime.onMessage.removeListener(previousOwnership.listener); } catch (_) {}
  }

  const hygiene = globalThis.__CHAT2API_REQUEST_HYGIENE_V42__;
  const priorListener = hygiene?.listener;
  const v5 = globalThis.__CHAT2API_REQUEST_CONTENT_V5__;
  const legacyListener = v5?.listener;
  if (typeof priorListener !== "function" || typeof legacyListener !== "function") return;
  try { chrome.runtime.onMessage.removeListener(priorListener); } catch (_) {}

  const STORAGE_PREFIX = "chat2apiDraftOwnershipV43:";
  const RECORD_TTL_MS = 6 * 60 * 60 * 1000;
  const POLL_MS = 125;
  const STARTUP_RECOVERY_MS = 90 * 1000;
  const state = {
    version: 44, composerAuthorityRevision: 1, listener: null, recovered: 0, cleanedOnFailure: 0,
    retainedAfterUnconfirmedSubmit: 0, dispatchingRequestId: "",
    humanComposerInteractionAt: 0,
    tabId: null, windowId: null, managed: false, managedSource: "", poolMember: false,
    identityCheckedAt: 0, terminalRecoveryScheduled: false, lastIdleDraftState: null,
    uiMutationLease: null,
  };
  globalThis[KEY] = state;

  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
  const normalize = value => String(value || "")
    .replace(/[\u200B-\u200D\uFEFF]/g, "")
    .replace(/\s+/g, " ")
    .trim();

  const UI_MUTATION_LEASE_STALE_MS = 30000;
  const UI_MUTATION_LEASE_WAIT_MS = 20000;

  function mutationWaitBudget(purpose, timeoutMs) {
    // Another writer may still be within its 180s native insertion budget.
    // Startup recovery, voice and cleanup keep their shorter deadlines.
    const cap = purpose === "request-compose-submit" ? 210000 : 60000;
    return Math.max(250, Math.min(cap, Number(timeoutMs) || UI_MUTATION_LEASE_WAIT_MS));
  }

  // Time only the existing awaits. This fixed vocabulary never records owners,
  // purposes, credentials, or text, and the per-request counters are bounded.
  async function measureComposerWait(evidence, key, task) {
    if (!evidence) return task();
    const started = performance.now();
    try {
      return await task();
    } finally {
      const elapsed = Math.max(0, Math.round(performance.now() - started));
      evidence[key] = Math.min(300000, (evidence[key] || 0) + elapsed);
    }
  }

  async function acquireProfileMutationLease(requestId, purpose, timeoutMs, cancelled, evidence) {
    const id = String(requestId || "").trim();
    const startedAt = Date.now();
    const maxWait = mutationWaitBudget(purpose, timeoutMs);
    let reason = "unknown";
    while (Date.now() - startedAt < maxWait) {
      if (cancelled?.()) throw new Error("Composer wait cancelled");
      let response;
      try {
        response = await measureComposerWait(evidence, "coordinator_rpc_ms", () => chrome.runtime.sendMessage({
          type: "chat2api.composer-profile.acquire",
          requestId: id,
          purpose: String(purpose || "unknown").slice(0, 80),
        }));
      } catch (_) {
        throw new Error("Worker-wide composer/window coordinator is unavailable");
      }
      if (response?.ok === true && response.token) {
        let released = false;
        let lost = false;
        let renewing = null;
        let finished = null;
        let heartbeat = null;
        const token = String(response.token);
        const lease = {
          token,
          get lost() { return lost; },
          renew() {
            if (released || lost) return Promise.resolve(false);
            if (renewing) return renewing;
            renewing = chrome.runtime.sendMessage({
              type: "chat2api.composer-profile.renew",
              requestId: id,
              token,
            }).then(result => {
              if (result?.ok !== true) lost = true;
              return result?.ok === true;
            }).catch(() => {
              lost = true;
              return false;
            }).finally(() => { renewing = null; });
            return renewing;
          },
          finishWriting() {
            if (released || lost) return Promise.resolve(false);
            // The coordinator authenticates the tab, request and token. This
            // transition is independent of heartbeats arriving out of order.
            if (!finished) finished = chrome.runtime.sendMessage({
              type: "chat2api.composer-profile.renew", requestId: id, token, writePhase: "finished",
            }).then(result => result?.ok === true).catch(() => false);
            return finished;
          },
          async beginRepair() {
            if (released || lost || !await finished) return false;
            const result = await chrome.runtime.sendMessage({
              type: "chat2api.composer-profile.renew", requestId: id, token, writePhase: "repair",
            }).catch(() => null);
            if (result?.ok !== true) return false;
            finished = null;
            return true;
          },
          release() {
            if (released) return Promise.resolve(false);
            released = true;
            if (heartbeat !== null) clearInterval(heartbeat);
            heartbeat = null;
            return chrome.runtime.sendMessage({
              type: "chat2api.composer-profile.release",
              requestId: id,
              token,
            }).then(result => result?.ok === true).catch(() => false);
          },
        };
        // Very large native editor writes can legitimately
        // exceed a single lease TTL. Renew independently of UI callbacks so
        // hidden tabs cannot silently lose the lock during a write.
        heartbeat = setInterval(() => { void lease.renew(); }, 30000);
        return lease;
      }
      if (response?.busy !== true) {
        throw new Error(String(response?.error || "Worker-wide composer mutation lease could not be acquired"));
      }
      reason = response.reason;
      // Only contention with a live writer justifies the additional grace.
      if (reason !== "another_tab_is_writing_composer" && Date.now() - startedAt >= 60000) break;
      const phase = response.blocking_phase;
      const waitKey = reason !== "another_tab_is_writing_composer" ? "profile_gate_observed_ms"
        : phase === "writing" ? "writer_observed_ms"
          : phase === "awaiting_submit" ? "awaiting_submit_observed_ms"
            : phase === "cleanup" ? "cleanup_observed_ms" : "unspecified_owner_observed_ms";
      await measureComposerWait(evidence, waitKey, () => delay(Date.now() - startedAt < 2000 ? 50 : 250));
    }
    const error = new Error("Worker-wide composer mutation is busy: another tab is writing a prompt or a new window is not verified empty");
    error.code = ({
      another_tab_is_writing_composer: "composer_writer_timeout",
      new_window_not_verified: "composer_not_verified",
      profile_composer_dirty: "composer_dirty",
      window_creation_in_progress: "composer_window_creation_timeout",
      window_creation_recovery_pending: "composer_window_recovery_timeout",
    })[reason] || "composer_wait_timeout";
    throw error;
  }

  async function markProfileComposerDirty(requestId, reason = "composer-not-empty") {
    const current = composerText();
    if (!current) return false;
    try {
      const result = await chrome.runtime.sendMessage({
        type: "chat2api.composer-profile.mark-dirty",
        tabId: state.tabId,
        requestId: String(requestId || ""),
        reason: String(reason || "composer-not-empty").slice(0, 100),
        chars: current.length,
      });
      return result?.ok === true;
    } catch (_) { return false; }
  }

  async function markProfileComposerClean() {
    // A single empty DOM frame can precede ChatGPT draft restoration. Require
    // four stable empty observations before removing the tab marker.
    for (let sample = 0; sample < 4; sample += 1) {
      if (composerText()) return false;
      await delay(75);
    }
    if (composerText()) return false;
    try {
      const result = await chrome.runtime.sendMessage({
        type: "chat2api.composer-profile.mark-clean",
        tabId: state.tabId,
      });
      return result?.ok === true;
    } catch (_) { return false; }
  }

  function uiMutationLeaseHandle(lease, purpose) {
    let released = false;
    return {
      requestId: lease.requestId,
      purpose: String(purpose || lease.purpose || "unknown").slice(0, 80),
      profileLease: lease.profileLease,
      assertActive() {
        if (released || state.uiMutationLease !== lease) {
          throw new Error("ChatGPT UI mutation lease is no longer held");
        }
        if (lease.cancelRequested) {
          throw new Error("ChatGPT UI mutation lease was cancelled");
        }
        if (lease.profileLease?.lost) {
          throw new Error("Worker-wide composer mutation lease was lost");
        }
        const activeId = String(v5?.active?.requestId || "");
        if (activeId && activeId !== lease.requestId) {
          throw new Error("ChatGPT composer is owned by another active request");
        }
        lease.updatedAt = Date.now();
        lease.profileLease?.renew?.().catch(() => {});
        return true;
      },
      release({ deferProfileRelease = false } = {}) {
        if (released) return false;
        released = true;
        if (state.uiMutationLease === lease) state.uiMutationLease = null;
        if (!deferProfileRelease) lease.profileLease?.release?.().catch(() => {});
        return true;
      },
    };
  }

  async function acquireUiMutationLease(requestId, purpose = "unknown", timeoutMs = UI_MUTATION_LEASE_WAIT_MS, cancelled, evidence) {
    const id = String(requestId || "").trim();
    if (!id) throw new Error("ChatGPT UI mutation lease requires a request ID");
    const startedAt = Date.now();
    const maxWait = mutationWaitBudget(purpose, timeoutMs);
    while (Date.now() - startedAt < maxWait) {
      while (state.uiMutationLease) {
        if (cancelled?.()) throw new Error("Composer wait cancelled");
        const held = state.uiMutationLease;
        const activeId = String(v5?.active?.requestId || "");
        const age = Date.now() - Number(held.updatedAt || held.acquiredAt || 0);
        if ((!activeId || activeId !== held.requestId) && age > UI_MUTATION_LEASE_STALE_MS) {
          if (state.uiMutationLease === held) state.uiMutationLease = null;
          held.profileLease?.release?.().catch(() => {});
          continue;
        }
        if (Date.now() - startedAt >= maxWait) {
          throw new Error("ChatGPT composer is busy with another UI mutation");
        }
        await measureComposerWait(evidence, "same_tab_lease_ms", () => delay(25));
      }
      const remaining = Math.max(250, maxWait - (Date.now() - startedAt));
      const profileLease = await acquireProfileMutationLease(id, purpose, remaining, cancelled, evidence);
      if (cancelled?.() || Date.now() - startedAt >= maxWait) {
        await profileLease.release();
        throw new Error("Composer wait cancelled or expired");
      }
      if (state.uiMutationLease) {
        await profileLease.release();
        continue;
      }
      const lease = {
        requestId: id,
        purpose: String(purpose || "unknown").slice(0, 80),
        acquiredAt: Date.now(),
        updatedAt: Date.now(),
        cancelRequested: false,
        profileLease,
      };
      state.uiMutationLease = lease;
      return uiMutationLeaseHandle(lease, purpose);
    }
    throw new Error("ChatGPT composer is busy with another UI mutation");
  }

  function cancelUiMutationLease(requestId) {
    const lease = state.uiMutationLease;
    if (!lease || lease.requestId !== String(requestId || "")) return false;
    lease.cancelRequested = true;
    lease.updatedAt = Date.now();
    return true;
  }

  function visible(element) {
    if (!element) return false;
    try {
      const rect = element.getBoundingClientRect();
      const style = getComputedStyle(element);
      return rect.width > 0 && rect.height > 0 && style.display !== "none" && style.visibility !== "hidden";
    } catch (_) {
      return false;
    }
  }

  function composerRoot() {
    const authority=globalThis.__CHAT2API_LOGIN_DETECTOR_V27__;
    if(authority?.resolveComposer)return authority.resolveComposer().scope || null;
    return [...document.querySelectorAll("form[data-type='unified-composer'], form")]
      .find(form => visible(form) && form.querySelector?.("#prompt-textarea,textarea,[contenteditable='true']")) || document;
  }

  function composer() {
    const authority=globalThis.__CHAT2API_LOGIN_DETECTOR_V27__;
    if(authority?.resolveComposer){
      const resolution=authority.resolveComposer();
      return resolution.scanRoot ? resolution.editor : null;
    }
    const root = composerRoot();
    for (const selector of [
      "#prompt-textarea",
      "textarea[placeholder]",
      "div[contenteditable='true'][data-lexical-editor='true']",
      "div[contenteditable='true'].ProseMirror",
      "[contenteditable='true']",
    ]) {
      const node = [...root.querySelectorAll(selector)].find(visible);
      if (node) return node;
    }
    return null;
  }

  function composerText(node = composer()) {
    if (!node) return "";
    return normalize("value" in node ? node.value : (node.innerText || node.textContent || ""));
  }

  function setComposerText(node, text) {
    if (!node) return false;
    node.focus();
    if (node instanceof HTMLTextAreaElement || node instanceof HTMLInputElement) {
      const proto = node instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, "value")?.set?.call(node, text);
      node.dispatchEvent(new Event("input", { bubbles: true }));
      node.dispatchEvent(new Event("change", { bubbles: true }));
      return true;
    }
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(node);
    selection.removeAllRanges();
    selection.addRange(range);
    if (text) document.execCommand("insertText", false, text);
    else document.execCommand("delete", false);
    if (!text && normalize(node.textContent || "")) node.replaceChildren();
    try {
      node.dispatchEvent(new InputEvent("input", {
        bubbles: true,
        inputType: text ? "insertText" : "deleteContentBackward",
        data: text || null,
      }));
    } catch (_) {
      node.dispatchEvent(new Event("input", { bubbles: true }));
    }
    return true;
  }

  function generating() {
    const authority=globalThis.__CHAT2API_LOGIN_DETECTOR_V27__;
    if(authority?.composerGenerationBusy?.())return true;
    for (const selector of [
      "button[data-testid='stop-button']",
      "button[aria-label='Stop streaming']",
      "button[aria-label='Stop generating']",
      "button[aria-label*='停止回答']",
      "button[aria-label*='停止生成']",
    ]) {
      if ([...document.querySelectorAll(selector)].some(node => visible(node) && !node.disabled)) return true;
    }
    return false;
  }

  function removeAutomationAttachmentChips() {
    let removed = 0;
    for (const button of composerRoot()?.querySelectorAll("button") || []) {
      if (!visible(button)) continue;
      const label = normalize(`${button.getAttribute?.("aria-label") || ""} ${button.title || ""}`);
      if (!/(remove|delete|clear).{0,30}(file|attachment|image)|删除.{0,10}(文件|附件|图片)|移除.{0,10}(文件|附件|图片)/i.test(label)) continue;
      try { button.click(); removed += 1; } catch (_) {}
    }
    return removed;
  }

  async function fingerprint(text) {
    const normalized = normalize(text);
    if (!normalized) return "";
    try {
      const bytes = new TextEncoder().encode(normalized);
      const digest = await crypto.subtle.digest("SHA-256", bytes);
      return [...new Uint8Array(digest)].map(value => value.toString(16).padStart(2, "0")).join("");
    } catch (_) {
      let hash = 2166136261;
      for (let index = 0; index < normalized.length; index += 1) {
        hash ^= normalized.charCodeAt(index);
        hash = Math.imul(hash, 16777619);
      }
      return `fnv1a-${(hash >>> 0).toString(16).padStart(8, "0")}-${normalized.length}`;
    }
  }

  const storageKey = requestId => `${STORAGE_PREFIX}${String(requestId || "")}`;

  async function managedOwnership(force = false) {
    if (!force && state.identityCheckedAt && Date.now() - state.identityCheckedAt < 1000) {
      return {ok:true,managed:state.managed,source:state.managedSource,
        tab_id:state.tabId,window_id:state.windowId,persistent_pool_member:state.poolMember};
    }
    try {
      const response = await chrome.runtime.sendMessage({ type: "chat2api.automation-tab.query" });
      if (response?.ok) {
        state.tabId = Number.isInteger(response.tab_id) ? response.tab_id : null;
        state.windowId = Number.isInteger(response.window_id) ? response.window_id : null;
        state.managed = response.managed === true;
        state.managedSource = String(response.source || "");
        state.poolMember = response.persistent_pool_member === true;
        state.identityCheckedAt = Date.now();
        return response;
      }
      state.managed = false;
      state.poolMember = false;
      state.managedSource = String(response?.source || "query-failed");
      state.identityCheckedAt = Date.now();
      return response || {managed:false,source:"query-failed"};
    } catch (_) {
      state.managed = false;
      state.poolMember = false;
      state.managedSource = "query-failed";
      state.identityCheckedAt = Date.now();
      return {managed:false,source:"query-failed"};
    }
  }

  async function saveRecord(requestId, prompt, status = "prepared") {
    // Receiving chat2api.request is itself authoritative automation ownership.
    // The background tab classification is diagnostic only; do not make safety
    // depend on volatile warm/route maps surviving a browser/service-worker restart.
    const ownership = await managedOwnership();
    const normalized = normalize(prompt);
    const digest = await fingerprint(normalized);
    if (!normalized || !digest) return null;
    const now = Date.now();
    const record = {
      version: 43,
      request_id: String(requestId || ""),
      fingerprint: digest,
      chars: normalized.length,
      status,
      created_at: now,
      updated_at: now,
      automation_owned: true,
      automation_source: String(ownership.source || (ownership.managed ? "managed" : "request-dispatch")),
      origin_tab_id: Number.isInteger(ownership.tab_id) ? ownership.tab_id : state.tabId,
      origin_window_id: Number.isInteger(ownership.window_id) ? ownership.window_id : state.windowId,
      page_origin: location.origin,
      page_path: location.pathname,
    };
    await chrome.storage.local.set({ [storageKey(requestId)]: record });
    return record;
  }

  async function updateRecord(requestId, status) {
    const key = storageKey(requestId);
    const stored = await chrome.storage.local.get(key).catch(() => ({}));
    const record = stored?.[key];
    if (!record) return null;
    const nextStatus = String(status || record.status || "");
    if (record.status === "human_touched" && nextStatus !== "human_touched") return record;
    if (record.status === "terminal" && !["terminal","human_touched"].includes(nextStatus)) return record;
    if (record.status === "submitted" && ["prepared","draft_written","submission_attempted_unconfirmed"].includes(nextStatus)) return record;
    const next = { ...record, status: nextStatus, updated_at: Date.now() };
    await chrome.storage.local.set({ [key]: next }).catch(() => {});
    return next;
  }

  function submissionConfirmed(active) {
    return Boolean(active && (
      active.submissionConfirmed === true ||
      active.responseStarted === true ||
      active.dispatchStageEvidence?.submit_and_confirm?.status === "completed"
    ));
  }

  function shouldRemoveRecord(active, activeMatches, current, target, recordStatus = "") {
    const currentText = normalize(current);
    const targetText = normalize(target);
    if (activeMatches || ["submitted","terminal"].includes(String(recordStatus || ""))) return false;
    // Empty is not proof of a durable clear: ChatGPT may rehydrate its draft.
    return Boolean(currentText && currentText !== targetText);
  }

  function recoverableRecordStatus(status) {
    return ["prepared", "draft_written", "submitted", "submission_attempted_unconfirmed", "terminal"].includes(String(status || ""));
  }

  async function getRecord(requestId) {
    const key = storageKey(requestId);
    const stored = await chrome.storage.local.get(key).catch(() => ({}));
    const record = stored?.[key];
    return record && String(record.request_id || "") === String(requestId || "") ? record : null;
  }

  async function markSubmitted(requestId) {
    const record = await getRecord(requestId);
    if (!record) return false;
    await updateRecord(requestId, "submitted");
    return true;
  }

  async function removeRecord(requestId) {
    await chrome.storage.local.remove(storageKey(requestId)).catch(() => {});
  }

  async function matchingRecord(text) {
    const normalized = normalize(text);
    if (!normalized) return null;
    await managedOwnership(true);
    const digest = await fingerprint(normalized);
    const all = await chrome.storage.local.get(null).catch(() => ({}));
    const now = Date.now();
    const expired = [];
    let match = null;
    let humanTouched = false;
    for (const [key, value] of Object.entries(all || {})) {
      if (!key.startsWith(STORAGE_PREFIX) || !value || typeof value !== "object") continue;
      const updatedAt = Number(value.updated_at || value.created_at || 0);
      if (!updatedAt || now - updatedAt > RECORD_TTL_MS) {
        expired.push(key);
        continue;
      }
      if (!value.automation_owned) continue;
      if (Number(value.chars || 0) !== normalized.length || String(value.fingerprint || "") !== digest) continue;
      if (value.status === "human_touched") {
        humanTouched = true;
        continue;
      }
      if (!recoverableRecordStatus(value.status)) continue;
      const sameTab = Number.isInteger(state.tabId)
        && Number(value.origin_tab_id) === state.tabId;
      // Cross-window cleanup is allowed only for an exact terminal fingerprint
      // on a tab the persistent Worker pool can prove it owns.
      const terminalPoolRecovery = state.managed === true
        && (state.managedSource === "persistent-pool" || state.poolMember === true)
        && value.status === "terminal";
      if (!sameTab && !terminalPoolRecovery) continue;
      if (!match || updatedAt > Number(match.updated_at || match.created_at || 0)) {
        match = { ...value, storage_key: key };
      }
    }
    if (expired.length) chrome.storage.local.remove(expired).catch(() => {});
    if (humanTouched) return null;
    return match;
  }

  function resetLegacyMarkers() {
    const v4 = globalThis.__CHAT2API_REQUEST_CONTENT_V4__;
    if (!v4) return;
    v4.lastPrompt = "";
    v4.lastAttachmentNames = [];
  }

  function canClearOwnedDraft(record, reason) {
    if (!record || state.dispatchingRequestId) return false;
    if (Date.now() - Number(state.humanComposerInteractionAt || 0) < 2500) return false;
    if (String(record.status || "") === "human_touched") return false;
    const sameTab = Number.isInteger(state.tabId)
      && Number(record.origin_tab_id) === state.tabId;
    if (!sameTab && !(state.managed === true
        && (state.managedSource === "persistent-pool" || state.poolMember === true)
        && record.status === "terminal")) return false;
    if (String(record.status || "") === "submission_attempted_unconfirmed"
        && !["startup-restored-owned-draft", "preflight-owned-draft"].includes(reason)) {
      return false;
    }
    const active = v5?.active;
    if (!active) return true;
    return reason === "request-failed-before-submit"
      && String(active.requestId || "") === String(record.request_id || "")
      && !submissionConfirmed(active)
      && !(Number(active.submitStartedAt || 0) > 0);
  }

  async function clearIfStillOwned(expectedText, record, reason) {
    if (!record) return { cleared: false, reason: "no-record" };
    let lease = null;
    try {
      lease = await acquireUiMutationLease(record.request_id, `draft-cleanup:${reason}`);
    } catch (_) {
      return { cleared: false, reason: "ui-mutation-lease-busy" };
    }
    const leaseIsActive = () => {
      try { lease.assertActive(); return true; }
      catch (_) { return false; }
    };
    try {
      if (!leaseIsActive()) return { cleared: false, reason: "ui-mutation-lease-lost" };
      if (!canClearOwnedDraft(record, reason)) return { cleared: false, reason: "active-request" };
      if (generating()) return { cleared: false, reason: "generation-active" };
      const current = composerText();
      if (normalize(current) !== normalize(expectedText)) return { cleared: false, reason: "text-changed" };
      const verified = await matchingRecord(current);
      if (!verified || verified.request_id !== record.request_id) return { cleared: false, reason: "ownership-mismatch" };
      // The ownership lookup awaited storage: recheck the lease, live editor,
      // and active request before touching the composer.
      if (!leaseIsActive()) return { cleared: false, reason: "ui-mutation-lease-lost" };
      if (!canClearOwnedDraft(record, reason) || generating()
          || composerText() !== normalize(expectedText)) {
        return { cleared: false, reason: "ownership-changed" };
      }
      const removedAttachments = removeAutomationAttachmentChips();
      if (!leaseIsActive()) return { cleared: false, reason: "ui-mutation-lease-lost" };
      setComposerText(composer(), "");
      let emptySamples = 0;
      for (let attempt = 0; attempt < 24; attempt += 1) {
        if (!leaseIsActive()) return { cleared: false, reason: "ui-mutation-lease-lost" };
        if (!canClearOwnedDraft(record, reason) || generating()) {
          return { cleared: false, reason: "active-request" };
        }
        const observed = composerText();
        if (observed && observed !== normalize(expectedText)) {
          return { cleared: false, reason: "text-changed" };
        }
        if (!observed && composer()) {
          if (++emptySamples >= 8) break;
        } else {
          emptySamples = 0;
          if (observed && (attempt === 5 || attempt === 12 || attempt === 19)) {
            if (!leaseIsActive()) return { cleared: false, reason: "ui-mutation-lease-lost" };
            setComposerText(composer(), "");
          }
        }
        await delay(75);
      }
      if (emptySamples < 8 || composerText()) return { cleared: false, reason: "clear-not-confirmed" };
      // Keep the terminal fingerprint until TTL so other pool tabs can clear
      // exact duplicate composer restorations independently.
      await updateRecord(record.request_id, "terminal");
      resetLegacyMarkers();
      state.recovered += 1;
      // The empty composer is the only proof that may clear a persisted
      // per-tab dirty marker. Keep the local mutation lease until this
      // acknowledgement has been sent.
      await markProfileComposerClean();
      return { cleared: true, reason, removedAttachments, requestId: record.request_id };
    } finally {
      lease.release();
    }
  }
  function noteHumanComposerInteraction(event) {
    if (!event?.isTrusted) return;
    const node = composer();
    const target = event.target;
    if (!node || !(target === node || node.contains?.(target))) return;
    const now = Date.now();
    const persistOwnership = now - Number(state.humanComposerInteractionAt || 0) >= 2500;
    state.humanComposerInteractionAt = now;
    const current = composerText(node);
    if (current) {
      // Force a fresh pool-state notification after a trusted human interaction.
      // The pool treats this as protected until the next verified preflight.
      state.lastIdleDraftState = null;
      if (!persistOwnership) {
        publishIdleDraftState();
        return;
      }
      matchingRecord(current).then(record => {
        if (record) return updateRecord(record.request_id, "human_touched");
        return null;
      }).catch(() => {}).finally(() => publishIdleDraftState());
    }
  }

  for (const type of ["beforeinput", "keydown", "paste", "drop", "compositionstart", "pointerdown"]) {
    document.addEventListener(type, noteHumanComposerInteraction, true);
  }

  async function emitDiagnostic(requestId, diagnostics) {
    if (!requestId) return;
    try {
      await chrome.runtime.sendMessage({
        type: "chat2api.event",
        event: { type: "chat.diagnostics", request_id: requestId, diagnostics },
      });
    } catch (_) {}
  }

  async function recoverOwnedPreflight(message) {
    const current = composerText();
    if (!current) return null;
    const record = await matchingRecord(current);
    if (!record) return null;
    const result = await clearIfStillOwned(current, record, "preflight-owned-draft");
    if (!result.cleared) throw new Error(`Persistent chat2api draft could not be recovered (${result.reason})`);
    await emitDiagnostic(message?.requestId, {
      request_controller_overlay: "draft-ownership-v44",
      persistent_draft_ownership: true,
      stale_draft_recovered: true,
      stale_draft_chars: current.length,
      stale_attachments_removed: Number(result.removedAttachments || 0),
      recovery_reason: result.reason,
    });
    return {
      stale_draft_recovered: true,
      stale_draft_chars: current.length,
      stale_attachments_removed: Number(result.removedAttachments || 0),
      persistent_draft_ownership: true,
    };
  }

  async function monitorRequest(requestId, prompt, record) {
    if (!record) return;
    const target = normalize(prompt);
    const deadline = Date.now() + Math.max(120000, Number(v5?.active?.options?.timeout_seconds || 300) * 1000 + 30000);
    let sawWritten = false;
    let writtenAt = 0;
    let profileComposerState = "unknown";
    while (Date.now() < deadline) {
      const active = v5?.active;
      const activeMatches = Boolean(active && String(active.requestId || "") === String(requestId));
      const current = composerText();
      if (activeMatches && submissionConfirmed(active)) {
        if (current && profileComposerState !== "dirty") {
          await markProfileComposerDirty(requestId, "confirmed-submit-prompt-restored");
          profileComposerState = "dirty";
        } else if (!current && profileComposerState !== "clean") {
          await markProfileComposerClean();
          profileComposerState = "clean";
        }
      }
      if (!sawWritten && current === target) {
        sawWritten = true;
        writtenAt = Date.now();
        await updateRecord(requestId, "draft_written");
      }

      if (sawWritten && current !== target && Date.now() - writtenAt >= 100) {
        const saved = activeMatches ? null : await getRecord(requestId);
        const status = saved?.status || (submissionConfirmed(active) ? "submitted" : "");
        if (shouldRemoveRecord(active, activeMatches, current, target, status)) {
          if (submissionConfirmed(active)) await markSubmitted(requestId);
          await removeRecord(requestId);
          return;
        }
      }

      if (sawWritten && !activeMatches) {
        const saved = await getRecord(requestId);
        if (saved?.status === "submission_attempted_unconfirmed") {
          if (current && current !== target) await removeRecord(requestId);
          else state.retainedAfterUnconfirmedSubmit += 1;
          return;
        }
        if (saved?.status === "terminal") {
          if (current === target) {
            const verified = await matchingRecord(current);
            const result = await clearIfStillOwned(current, verified, "request-ended-after-confirmed-submit");
            if (result.cleared) {
              state.cleanedOnFailure += 1;
              await emitDiagnostic(requestId, {
                request_controller_overlay: "draft-ownership-v44",
                persistent_draft_ownership: true,
                terminal_draft_recovered: true,
                stale_draft_chars: target.length,
              });
            }
          }
          return;
        }
        if (saved?.status === "submitted") {
          if (current === target) {
            const verified = await matchingRecord(current);
            const result = await clearIfStillOwned(current, verified, "request-ended-after-confirmed-submit");
            if (result.cleared) {
              state.cleanedOnFailure += 1;
              await emitDiagnostic(requestId, {
                request_controller_overlay: "draft-ownership-v44",
                persistent_draft_ownership: true,
                stale_draft_recovered: true,
                stale_draft_chars: target.length,
                cleanup_after_confirmed_submit: true,
              });
              return;
            }
          }
          // The prompt may be empty or rehydrated later. The terminal storage
          // event and composer observer own future recovery; do not keep a
          // long-lived polling loop for every completed request.
          state.retainedAfterUnconfirmedSubmit += 1;
          return;
        }
        if (current === target) {
          const verified = await matchingRecord(current);
          const result = await clearIfStillOwned(current, verified, "request-ended-before-submit");
          if (result.cleared) {
            state.cleanedOnFailure += 1;
            await emitDiagnostic(requestId, {
              request_controller_overlay: "draft-ownership-v44",
              persistent_draft_ownership: true,
              stale_draft_recovered: true,
              stale_draft_chars: target.length,
              cleanup_after_request_end: true,
            });
          }
        } else if (current) {
          await removeRecord(requestId);
        } else {
          state.retainedAfterUnconfirmedSubmit += 1;
          await updateRecord(requestId, "draft_written");
          await emitDiagnostic(requestId, {
            request_controller_overlay: "draft-ownership-v44",
            persistent_draft_ownership: true,
            stale_draft_retained_for_recovery: true,
            stale_draft_chars: target.length,
            cleanup_pending: true,
            cleanup_reason: "composer-cleared-before-submit-confirmation",
          });
        }
        return;
      }
      await delay(POLL_MS);
    }

    const current = composerText();
    const saved = await getRecord(requestId);
    if (saved?.status === "submission_attempted_unconfirmed") {
      if (current && current !== target) await removeRecord(requestId);
      return;
    }
    if (saved?.status === "terminal") {
      if (current === target) {
        const verified = await matchingRecord(current);
        await clearIfStillOwned(current, verified, "request-ended-after-confirmed-submit");
      }
      return;
    }
    if (saved?.status === "submitted") {
      if (current === target) {
        const verified = await matchingRecord(current);
        await clearIfStillOwned(current, verified, "request-ended-after-confirmed-submit");
      }
      return;
    }
    if (current === target) {
      const verified = await matchingRecord(current);
      const result = await clearIfStillOwned(current, verified, "request-monitor-timeout-before-submit");
      if (result.cleared) state.cleanedOnFailure += 1;
    } else if (current && current !== target
        && !["submitted","terminal"].includes(String(saved?.status || ""))) {
      await removeRecord(requestId);
    }
  }

  async function cleanupFailedRequest(active) {
    const requestId = String(active?.requestId || "");
    const preserveDirty = async reason => {
      if (composerText()) await markProfileComposerDirty(requestId, reason);
    };
    if (!requestId || submissionConfirmed(active)) {
      if (composerText()) await preserveDirty("terminal-with-nonempty-composer");
      return { cleared: false, reason: "submitted" };
    }
    const record = await getRecord(requestId);
    if (!record) {
      await preserveDirty("failed-request-ownership-record-missing");
      return { cleared: false, reason: "no-record" };
    }
    if (Number(active.submitStartedAt || 0) > 0) {
      // A click may have reached ChatGPT even when its response confirmation
      // was missed. Retain the fingerprint and mark the profile dirty; no
      // new request may reuse this tab until the composer is recovered.
      await updateRecord(requestId, "submission_attempted_unconfirmed");
      await preserveDirty("submission-outcome-unconfirmed");
      return { cleared: false, reason: "submission-outcome-unconfirmed" };
    }
    if (!recoverableRecordStatus(record.status)) {
      await preserveDirty("failed-request-record-not-recoverable");
      return { cleared: false, reason: "no-record" };
    }
    const target = normalize(active.prompt);
    if (!target || !canClearOwnedDraft(record, "request-failed-before-submit")) {
      await preserveDirty("failed-request-not-safe-to-clear");
      return { cleared: false, reason: "active-request" };
    }
    const current = composerText();
    if (current !== target) {
      // A rehydrated or mismatched draft must never be silently released.
      // Keep a per-tab dirty marker until a later exact recovery proves empty.
      await preserveDirty("failed-request-draft-mismatch");
      return { cleared: false, reason: "draft-not-current", cleanup_pending: true };
    }
    const result = await clearIfStillOwned(target, record, "request-failed-before-submit");
    if (result.cleared) {
      state.cleanedOnFailure += 1;
      await markProfileComposerClean();
    } else {
      await preserveDirty(String(result.reason || "failed-request-cleanup-unconfirmed"));
    }
    return result;
  }

  async function startupRecovery() {
    const deadline = Date.now() + STARTUP_RECOVERY_MS;
    while (Date.now() < deadline) {
      if (!v5?.active && !state.dispatchingRequestId && !generating()) {
        const current = composerText();
        if (current) {
          const record = await matchingRecord(current);
          if (record && !v5?.active && !state.dispatchingRequestId) {
            const result = await clearIfStillOwned(current, record, "startup-restored-owned-draft");
            if (result.cleared) {
              state.cleanedOnFailure += 1;
              await emitDiagnostic(record.request_id, {
                request_controller_overlay: "draft-ownership-v44",
                persistent_draft_ownership: true,
                terminal_draft_recovered: true,
                stale_draft_chars: current.length,
                recovery_reason: "startup-restored-owned-draft",
              });
            }
          }
        }
      }
      await delay(500);
    }
  }

  // Report requests even outside the write phase, including non-text
  // controllers. Standby cleanup must never edit a page doing other work.
  function poolDraftStatus(requestId = "") {
    const active = v5?.active || globalThis.__CHAT2API_IMAGE_CONTROLLER_V3__?.active
      || globalThis.__CHAT2API_VOICE_CONTENT_V2__?.active
      || globalThis.__CHAT2API_VOICE_LIVE_CONTENT_V2__?.active;
    const editor = composer();
    const empty = Boolean(editor) && !composerText(editor);
    const mutation = Boolean(state.dispatchingRequestId || state.uiMutationLease);
    const exact = Boolean(active && String(active.requestId || "") === String(requestId));
    const confirmed = exact && active.submissionConfirmed === true;
    return {
      ok: true, revision: 1, composer_present: Boolean(editor),
      composer_empty: empty, mutation_pending: mutation,
      active_request: Boolean(active), active_request_matches: exact,
      submission_confirmed: confirmed,
      safe_to_open: Boolean(requestId) && exact && confirmed && empty && !mutation,
      standby_ready: !active && !mutation && empty && !generating(),
    };
  }

  async function clearIdlePoolResidue(editor, expectedText) {
    if (!editor || !expectedText || generating()) return null;
    // Only the background pool knows the sender's current physical ownership,
    // reservations and routes. No composer text crosses the message boundary.
    let approval;
    try {
      approval = await chrome.runtime.sendMessage({ type: "chat2api.draft.can-clear-idle" });
    } catch (_) { return null; }
    if (approval?.ok !== true) return null;
    // No await between the final local checks and deletion. Do not take a
    // profile write lease, press Send, or touch another editor/attachments.
    const current = poolDraftStatus();
    if (current.active_request || current.mutation_pending || generating()
        || editor.isConnected === false || composer() !== editor
        || composerText(editor) !== expectedText) {
      return { cleared: false, reason: "idle-composer-changed" };
    }
    setComposerText(editor, "");
    const cleared = composer() === editor && !composerText(editor);
    if (cleared) {
      resetLegacyMarkers();
      state.recovered += 1;
    }
    return { cleared, reason: cleared ? "idle-pool-residue-cleared" : "idle-pool-clear-unconfirmed" };
  }

  async function standbyDraftPreflight(backgroundSettle = false) {
    let status = poolDraftStatus();
    if (status.active_request || status.mutation_pending || !status.composer_present) {
      return {
        ...status, draft_automation_owned:false, draft_record_status:"",
        draft_human_touched:false, safe_to_quarantine:false,
      };
    }
    const current = composerText();
    let record = null;
    let cleanup = null;
    if (current) {
      if (backgroundSettle) cleanup = await clearIdlePoolResidue(composer(), current);
      if (!cleanup) {
        // Outside an idle pool slot retain fingerprint-based recovery.
        record = await matchingRecord(current);
        if (record) cleanup = await clearIfStillOwned(current, record, "preflight-owned-draft");
      }
    }
    status = poolDraftStatus();
    if (status.standby_ready && !backgroundSettle) {
      // A single empty DOM frame is not proof that ChatGPT has finished
      // restoring a draft. Sample again before advertising the idle window.
      await delay(300);
      status = poolDraftStatus();
    }
    const stillDirty = status.composer_present === true && status.composer_empty === false;
    const recentHumanTouch = Date.now() - Number(state.humanComposerInteractionAt || 0) < 2500;
    const automationOwned = record?.automation_owned === true;
    const humanTouched = Boolean(stillDirty && (!automationOwned || recentHumanTouch));
    // An unsuccessful cleanup excludes this tab until a later clean proof.
    const safeToQuarantine = Boolean(
      stillDirty && automationOwned && record?.status === "terminal"
      && !humanTouched && !status.active_request && !status.mutation_pending
    );
    return {
      ...status,
      draft_automation_owned: Boolean(automationOwned),
      draft_record_status: String(record?.status || "").slice(0, 40),
      draft_human_touched: humanTouched,
      safe_to_quarantine: safeToQuarantine,
      draft_cleanup_reason: String(cleanup?.reason || "").slice(0, 80),
    };
  }

  function publishIdleDraftState() {
    const status = poolDraftStatus();
    if (status.active_request || status.mutation_pending) return;
    // Missing composer proof is unknown, not evidence that the shared composer is empty.
    const dirty = status.composer_present ? !status.composer_empty : null;
    const standbyReady = status.standby_ready === true;
    const key = `${dirty}:${standbyReady}`;
    if (key === state.lastIdleDraftState) return;
    state.lastIdleDraftState = key;
    Promise.resolve(chrome.runtime.sendMessage({
      type:"chat2api.draft.pool-state",dirty,standby_ready:standbyReady,
    })).catch(() => {
      if (state.lastIdleDraftState === key) state.lastIdleDraftState = null;
    });
  }

  function scheduleTerminalRecovery() {
    if (state.terminalRecoveryScheduled) return;
    state.terminalRecoveryScheduled = true;
    setTimeout(async () => {
      try {
        if (v5?.active || state.dispatchingRequestId || generating()) return;
        const current = composerText();
        if (!current) return;
        const record = await matchingRecord(current);
        if (!record || !["submitted","terminal"].includes(record.status)) return;
        const result = await clearIfStillOwned(current, record, "startup-restored-owned-draft");
        if (result.cleared) {
          state.cleanedOnFailure += 1;
          await emitDiagnostic(record.request_id, {
            request_controller_overlay: "draft-ownership-v44",
            persistent_draft_ownership: true,
            terminal_draft_recovered: true,
            stale_draft_chars: current.length,
            recovery_reason: "terminal-storage-or-composer-change",
          });
        }
      } finally {
        state.terminalRecoveryScheduled = false;
        publishIdleDraftState();
      }
    }, 120);
  }

  try {
    chrome.storage.onChanged.addListener((changes, areaName) => {
      if (areaName !== "local") return;
      if (Object.entries(changes || {}).some(([key, change]) =>
        key.startsWith(STORAGE_PREFIX) && ["submitted","terminal"].includes(change?.newValue?.status))) {
        scheduleTerminalRecovery();
      }
    });
  } catch (_) {}

  try {
    if (typeof MutationObserver === "function" && document.documentElement) {
      const observer = new MutationObserver(() => {
        if (!v5?.active && !state.dispatchingRequestId) {
          if (composerText()) scheduleTerminalRecovery();
          else publishIdleDraftState();
        }
      });
      observer.observe(document.documentElement, {subtree:true,childList:true,characterData:true});
      state.terminalRecoveryObserver = observer;
    }
  } catch (_) {}

  function callListener(listener, message, sender, sendResponse) {
    try {
      const returned = listener(message, sender, sendResponse);
      if (returned !== true && returned !== false && returned !== undefined) return Boolean(returned);
      return returned;
    } catch (error) {
      sendResponse({ ok: false, error: String(error?.message || error), controller: "draft-ownership-v44" });
      return false;
    }
  }

  const listener = (message, sender, sendResponse) => {
    if (message?.type === "chat2api.draft.pool-status") {
      if (message.recover === true && !message.requestId) {
        standbyDraftPreflight(message.backgroundSettle === true).then(sendResponse).catch(() => sendResponse({ok:false,revision:1}));
        return true;
      }
      sendResponse(poolDraftStatus(String(message.requestId || "")));
      return false;
    }
    if (message?.type === "chat2api.request.preflight") {
      (async () => {
        const current = composerText();
        if (!current) {
          callListener(priorListener, message, sender, sendResponse);
          return;
        }
        const recovered = await recoverOwnedPreflight(message);
        if (recovered) {
          sendResponse({ ok: true, data: recovered, controller: "draft-ownership-v44" });
          return;
        }
        // Non-owned text is unverified composer residue. Bypass v42's broad
        // managed-tab cleanup and retain the older conservative v5/v4 preflight.
        callListener(legacyListener, message, sender, sendResponse);
      })().catch(error => sendResponse({ ok: false, error: String(error?.message || error), controller: "draft-ownership-v44" }));
      return true;
    }

    if (message?.type === "chat2api.request") {
      const requestId = String(message.requestId || "");
      if (state.dispatchingRequestId) {
        sendResponse({ ok: false, error: "Another request is being prepared", controller: "draft-ownership-v44" });
        return false;
      }
      state.dispatchingRequestId = requestId;
      (async () => {
        try {
          const prompt = String(message.prompt || "").trim();
          const record = requestId && prompt ? await saveRecord(requestId, prompt, "prepared") : null;
          const wrappedResponse = response => sendResponse(response);
          callListener(priorListener, message, sender, wrappedResponse);
          monitorRequest(requestId, prompt, record).catch(() => {});
        } finally {
          if (state.dispatchingRequestId === requestId) state.dispatchingRequestId = "";
        }
      })().catch(error => sendResponse({ ok: false, error: String(error?.message || error), controller: "draft-ownership-v44" }));
      return true;
    }

    return callListener(priorListener, message, sender, sendResponse);
  };

  state.listener = listener;
  state.acquireUiMutationLease = acquireUiMutationLease;
  state.cancelUiMutationLease = cancelUiMutationLease;
  state.markProfileComposerDirty = markProfileComposerDirty;
  state.markProfileComposerClean = markProfileComposerClean;
  state.fingerprint = fingerprint;
  state.matchingRecord = matchingRecord;
  state.poolDraftStatus = poolDraftStatus;
  state.markSubmitted = markSubmitted;
  state.cleanupFailedRequest = cleanupFailedRequest;
  state.canClearOwnedDraft = canClearOwnedDraft;
  state.submissionConfirmed = submissionConfirmed;
  state.shouldRemoveRecord = shouldRemoveRecord;
  state.recoverableRecordStatus = recoverableRecordStatus;
  chrome.runtime.onMessage.addListener(listener);
  startupRecovery().catch(() => {});
})();
