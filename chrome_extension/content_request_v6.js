(() => {
  const KEY = "__CHAT2API_REQUEST_CONTENT_V6__";
  if (globalThis[KEY]) return;

  const v5 = globalThis.__CHAT2API_REQUEST_CONTENT_V5__;
  const priorListener = v5?.listener;
  if (typeof priorListener === "function") {
    try { chrome.runtime.onMessage.removeListener(priorListener); } catch (_) {}
  }

  const rich = globalThis.__CHAT2API_RICH_RESPONSE_V69__ || null;
  const native = globalThis.__CHAT2API_NATIVE_CONTENT_V1__ || null;
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
  // Compatibility revision stays 69; track native-scope feature freshness
  // separately so a retained tab with an old request-v6 listener cannot pass
  // a newly injected bundle marker after an extension update.
  const state = { active: null, listener: null, contract: null, revision: 69,
    nativeScopeGateRevision: 287, nativeMessageIdentityRevision: 291, composerAuthorityRevision: 1 };
  globalThis[KEY] = state;

  const normalize = value => String(value || "")
    .replace(/[\u200B-\u200D\uFEFF]/g, "")
    .replace(/\s+/g, " ")
    .trim()
    .normalize("NFC");

  function rememberNativeConversationUrl(active) {
    if (!active) return "";
    try {
      // Record a conversation permalink as soon as ChatGPT's SPA acquires
      // /c/<id>, not only once at chat.completed. Never retain ?query/#hash.
      const p=globalThis.location;
      const path=String(p?.pathname || "");
      if (p?.protocol === "https:" &&
          ["chatgpt.com","www.chatgpt.com","chat.openai.com"].includes(
            String(p?.hostname || "").toLowerCase()) &&
          /^\/c\/[A-Za-z0-9-]{12,90}\/?$/.test(path)) {
        active.nativeChatgptConversationUrl=String(p.origin)+path;
      }
    } catch (_) {
      // The diagnostic sidecar cannot interrupt request processing.
    }
    return String(active.nativeChatgptConversationUrl || "").slice(0,160);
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
    const authority = globalThis.__CHAT2API_LOGIN_DETECTOR_V27__;
    if (authority?.resolveComposer) return authority.resolveComposer().scope || null;
    return [...document.querySelectorAll("form[data-type='unified-composer'], form")]
      .find(form => visible(form) && form.querySelector("#prompt-textarea,textarea,[contenteditable='true']")) || null;
  }

  const COMPOSER_SELECTORS = [
    "#prompt-textarea",
    "textarea[placeholder]",
    "div[contenteditable='true'][data-lexical-editor='true']",
    "div[contenteditable='true'].ProseMirror",
    "[contenteditable='true']",
  ];

  function findComposer() {
    const authority = globalThis.__CHAT2API_LOGIN_DETECTOR_V27__;
    if (authority?.resolveComposer) {
      const resolution=authority.resolveComposer();
      return resolution.scanRoot ? resolution.editor : null;
    }
    const root = composerRoot() || document;
    for (const selector of COMPOSER_SELECTORS) {
      const found = [...root.querySelectorAll(selector)].find(visible);
      if (found) return found;
    }
    return null;
  }

  function composerCandidates(active = null) {
    const authority = globalThis.__CHAT2API_LOGIN_DETECTOR_V27__;
    if (authority?.resolveComposer) {
      const resolution=authority.resolveComposer();
      return resolution.scanRoot && resolution.editor ? [resolution.editor] : [];
    }
    const result = [];
    const seen = new Set();
    const add = element => {
      if (!element || seen.has(element) || element.isConnected === false || !visible(element)) return;
      seen.add(element);
      result.push(element);
    };
    add(active?.promptComposer || null);
    for (const selector of COMPOSER_SELECTORS) {
      for (const element of document.querySelectorAll(selector)) add(element);
    }
    return result;
  }

  function composerText(element = findComposer()) {
    if (!element) return "";
    if (element instanceof HTMLTextAreaElement || element instanceof HTMLInputElement) return normalize(element.value || "");
    return normalize(element.innerText || element.textContent || "");
  }

  function setComposerText(element, text) {
    if (!element) return;
    element.focus();
    if (element instanceof HTMLTextAreaElement || element instanceof HTMLInputElement) {
      const proto = element instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, "value")?.set?.call(element, text);
      element.dispatchEvent(new Event("input", { bubbles: true }));
      element.dispatchEvent(new Event("change", { bubbles: true }));
      return;
    }
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(element);
    selection.removeAllRanges();
    selection.addRange(range);
    const applied = text
      ? document.execCommand("insertText", false, text)
      : document.execCommand("delete", false);
    // A long prompt may look populated after a DOM-only fallback while
    // the framework still sees an empty draft. Never fake an accepted send.
    if (text.length >= 2048 && !applied) {
      throw new Error("ChatGPT native editor rejected long prompt insertion");
    }
    if (text && !normalize(element.textContent || "")) {
      const p = document.createElement("p");
      p.textContent = text;
      element.replaceChildren(p);
    }
    if (!text && normalize(element.textContent || "")) element.replaceChildren();
    // Chrome's native execCommand("insertText") already dispatches a trusted
    // input/edit transaction to Lexical. Replaying a second synthetic input
    // with 34K characters re-enters editor observers and may cause expensive
    // duplicate reconciliation. Trust the native event on successful long
    // insertions; the existing exact post-write composer check still applies.
    if (text && text.length >= 2048 && applied
        && normalize(element.textContent || "") === normalize(text)) return;
    try {
      element.dispatchEvent(new InputEvent("input", {
        bubbles: true,
        inputType: text ? "insertText" : "deleteContentBackward",
        data: text || null,
      }));
    } catch (_) {
      element.dispatchEvent(new Event("input", { bubbles: true }));
    }
  }

  function labelOf(element) {
    return normalize(`${element?.dataset?.testid || ""} ${element?.getAttribute?.("aria-label") || ""} ${element?.title || ""} ${element?.innerText || element?.textContent || ""}`);
  }

  function sendButton(composer = null) {
    const authority=globalThis.__CHAT2API_LOGIN_DETECTOR_V27__;
    if(authority?.resolveComposer){
      const resolution=authority.resolveComposer();
      if(!resolution.scanRoot || !resolution.editor || (composer && composer!==resolution.editor))return null;
      const root=resolution.scope || resolution.scanRoot;
      const semantic=[...root.querySelectorAll("button[data-testid='send-button'],button[aria-label='Send prompt'],button[aria-label='Send message'],button[aria-label*='发送提示'],button[aria-label*='发送消息']")].filter(visible);
      // The responsive Chinese UI uses an exact Send label and a real submit button.
      // Only accept it within a verified local scope, never a document-wide scan.
      if(resolution.scope){
        for(const button of root.querySelectorAll("button[type=\'submit\'][aria-label=\'发送\']")){
          if(visible(button) && !button.closest?.("[hidden],[inert],[aria-hidden=\'true\'],[role=\'dialog\'],[aria-modal=\'true\']") && !semantic.includes(button))semantic.push(button);
        }
      }
      if(semantic.length)return semantic.length===1?semantic[0]:null;
      // No arbitrary submit button or broad text match in an unscoped page.
      if(!resolution.scope)return null;
      if(String(root.tagName||"").toUpperCase()==="FORM"){
        const submit=[...root.querySelectorAll("button[type='submit']")].filter(visible);
        if(submit.length)return submit.length===1?submit[0]:null;
      }
      const fallback=[...root.querySelectorAll("button")].filter(button=>visible(button)&&/send prompt|send message|发送提示|发送消息|发送$/i.test(labelOf(button)));
      return fallback.length===1?fallback[0]:null;
    }
    const root = composer?.closest?.("form[data-type='unified-composer'], form") || composerRoot() || document;
    for (const selector of [
      "button[data-testid='send-button']",
      "button[aria-label='Send prompt']",
      "button[aria-label*='发送提示']",
      "button[aria-label*='发送消息']",
      "button[type='submit']",
    ]) {
      const button = [...root.querySelectorAll(selector)].find(visible);
      if (button) return button;
    }
    return [...root.querySelectorAll("button")]
      .find(button => visible(button) && /send prompt|send message|发送提示|发送消息|发送$/i.test(labelOf(button))) || null;
  }

  function buttonReady(button) {
    return Boolean(button && visible(button) && !button.disabled && button.getAttribute("aria-disabled") !== "true");
  }

  function assertUiMutationLease(active) {
    if (active?.cancelled) {
      throw new Error("ChatGPT request was cancelled before composer mutation completed");
    }
    const lease = active?.uiMutationLease;
    if (!lease || typeof lease.assertActive !== "function") {
      if (active?.requireUiMutationLease === true) {
        throw new Error("Worker composer UI mutation lease is unavailable");
      }
      return true;
    }
    return lease.assertActive();
  }

  function stopButton() {
    for (const selector of [
      "button[data-testid='stop-button']",
      "button[aria-label='Stop streaming']",
      "button[aria-label='Stop generating']",
      "button[aria-label*='停止生成']",
    ]) {
      const button = [...document.querySelectorAll(selector)].find(item => visible(item) && !item.disabled);
      if (button) return button;
    }
    return null;
  }

  const isGenerating = () => {
    const authority=globalThis.__CHAT2API_LOGIN_DETECTOR_V27__;
    return Boolean(authority?.composerGenerationBusy?.() || stopButton());
  };

  // A redesigned ChatGPT page can continue its reasoning after removing the
  // Stop button. Re-read the live status immediately before DOM-only terminal
  // recovery; old heartbeat metadata is evidence, never current UI truth.
  function upstreamStillWorking() {
    if (isGenerating()) return true;
    try {
      return globalThis.__CHAT2API_GENERATION_LIVENESS_V49__?.nativeStatus?.()?.kind === "working";
    } catch (_) { return false; }
  }

  // Request-scoped editor content is NOT a composer. The previous blanket
  // [contenteditable=true] rejection banned every rich reply containing a
  // CodeMirror .cm-content (2026-11-08 req_97338: 16 tables + 3 images
  // + 2 code cards, but zero verified reply scope for 900 seconds).
  // Never allow a real form/input or a non-editor editable to piggyback on
  // the assistant boundary. This read-only predicate owns the distinction.
  function hasUntrustedReplyInput(scope) {
    if (!scope?.querySelectorAll) return true;
    const controls = scope.querySelectorAll(
      "form,textarea,input,[contenteditable='true'],[contenteditable=''],[contenteditable='plaintext-only']"
    );
    for (const control of controls) {
      if (!control?.matches?.("form,textarea,input,[contenteditable]")) continue;
      if (!control.matches("[contenteditable]")) return true;
      const editor = control.closest?.(".cm-editor,.monaco-editor");
      if (!editor || !scope.contains?.(editor)
          || editor.closest?.("form,nav,aside,footer,[role='dialog'],[data-message-author-role='user']"))
        return true;
    }
    return false;
  }

  // f7c8: four archived web images appeared while ChatGPT was still actively
  // writing code and explanation. A stable image source is proof of media
  // transfer, NEVER proof of completion of the accompanying text response.
  // Keep this check separate from the single request-v6 terminal authority.
  function mediaHandoffTerminalReady(active, generating, pageWorking, now = Date.now(), replyBoundary = null) {
    if (generating || pageWorking) return false;
    // When network evidence has begun but has not reached a verified clean EOF,
    // allow a DOM-complete media reply only after a sustained network quiet
    // period. Never interpret the absence of a finish marker as clean EOF.
    if (active?.networkStreamSeen && !confirmedTransportTerminal(active)) {
      const at = Number(active.networkObservedAt || 0);
      if (!at || now - at < 7500) return false;
    }
    // 890e: the page-wide scan counted 262 user-prompt blocks as uncovered
    // assistant content. Prefer a positively verified current reply and its
    // fresh toolbar; audit all content inside that scope before overriding
    // the page-wide guard. A paragraph alone or stale toolbar cannot do so.
    if (active) active.mediaTerminalReplyScopeVerified = false;
    const scope = replyBoundary?.replyScope;
    const finish = replyBoundary?.finishAction;
    if (scope?.isConnected && finish?.isConnected
        && active?.lastCandidateNode?.isConnected
        && active.baselineCapturedAt > 0
        && active.baselineCapturedAt <= active.submitStartedAt
        && active.networkStreamSeen
        && Number(active.networkObservedAt || 0) >= active.submitStartedAt
        && active.baselineFinishActions?.has(finish) === false
        && scope.contains?.(active.lastCandidateNode)
        && !scope.matches?.("main,[role='main'],#thread,[data-testid='conversation-turns']")
        && !scope.querySelector?.("[data-message-author-role='user'],[data-testid='user-message']")
        && !hasUntrustedReplyInput(scope)
        && !promptStillPresent(active)) {
      const coverage = renderedResponseBoundaryEvidence(active, active.lastCandidateNode, scope);
      const structural = [...(scope.querySelectorAll?.(
        "p,h1,h2,h3,h4,h5,h6,li,pre,table,figure,img,math,.katex-display") || [])];
      const unfinishedTail = scope.contains(finish) && structural.some(node =>
        visible(node) && !node.contains?.(finish)
        && !node.closest?.("button,pre button,[role='toolbar']")
        && (normalize(node.innerText || node.textContent || "").length >= 2
          || String(node.tagName || "").toLowerCase() === "img")
        && turnFollows(finish, node));
      if (!coverage.scan_overflow && structural.length <= 1600 && !unfinishedTail && coverage.nodes?.length
          && coverage.nodes.every(node => turnFollows(node, finish))) {
        active.mediaTerminalReplyScopeVerified = true;
        return true;
      }
      return false;
    }
    // 062f: browser controls looked idle and SSE had been quiet for 68s,
    // but the assistant output still ended mid-sentence. The same-request
    // scene observer found 247 uncovered blocks and NO new finish toolbar
    // after the last block. Silence alone must not promote media to terminal.
    if (active) {
      if (!active.mediaTerminalSceneAt || now - active.mediaTerminalSceneAt >= 1200) {
        active.mediaTerminalSceneAt = now;
        try {
          const facts = globalThis.__CHAT2API_PROBE_SUPERVISOR_V1__?.snapshot?.(active);
          active.mediaTerminalSceneFacts = facts && typeof facts === "object" ? {
            changed: Number(facts.scene_changed_block_count || 0),
            uncovered: Number(facts.scene_uncovered_block_count || 0),
            uncoveredChars: Number(facts.scene_uncovered_block_chars || 0),
            finishedAfterAll: facts.scene_finish_after_all_blocks === true,
            completionEvidencePresent: typeof facts.scene_finish_after_all_blocks === "boolean",
          } : null;
        } catch (_) { active.mediaTerminalSceneFacts = null; }
      }
      const scene = active.mediaTerminalSceneFacts;
      if (scene?.completionEvidencePresent && !scene.finishedAfterAll
          && scene.changed >= 10 && scene.uncovered > 0
          && scene.uncoveredChars > 0) return false;
    }
    return true;
  }


  // A 672KiB image handoff in fd11d1 reached chat.completed with one broken
  // inline/staged media marker. The server correctly rejected it as unsafe,
  // but the Worker should not declare it a verified terminal in the first
  // place. Match the server's v173/v196 markdown marker grammar at the
  // transaction boundary, without decoding or logging any media bytes.
  function mediaTerminalPayloadIntegrity(text) {
    const value = String(text || "");
    // A literal data:image/ inside Python/Markdown code is not a generated
    // picture. Never let a code example manufacture a broken fourth image
    // marker in a multi-image answer. Equally, an actual malformed Markdown
    // image outside a fenced code block must keep failing closed.
    const fenced = [...value.matchAll(
      /^( {0,3})(`{3,}|~{3,})[^\r\n]*\r?\n[\s\S]*?^\1\2[ \t]*$/gm
    )].map(m=>({start:m.index,end:m.index+m[0].length}));
    const literalCode = index => fenced.some(r=>index>=r.start && index<r.end);
    const imageStarts = [...value.matchAll(/data:image\//gi)]
      .filter(m=>!literalCode(m.index)).map(m=>m.index);
    const imageRecognized = [...value.matchAll(
      /!\[[^\]\r\n]{0,200}\]\((data:image\/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+)\)/gi
    )].map(m => m.index + m[0].indexOf("data:image/"))
      .filter(index=>!literalCode(index));
    const fileStarts = [...value.matchAll(/!\[📎 /g)]
      .filter(m=>!literalCode(m.index)).map(m => m.index);
    const fileRecognized = [...value.matchAll(
      /!\[📎 ([^\]\r\n]{1,180})\]\((?:data:[a-z0-9.+-]+\/[a-z0-9.+-]+;base64,[A-Za-z0-9+/=]+|chat2api-staged:[a-f0-9]{32})\)/gi
    )].filter(m=>!literalCode(m.index)).map(m => m.index);
    const imagesComplete = imageStarts.length === imageRecognized.length
      && imageStarts.every((pos,i) => pos === imageRecognized[i]);
    const filesComplete = fileStarts.length === fileRecognized.length
      && fileStarts.every((pos,i) => pos === fileRecognized[i]);
    return {
      ok: imagesComplete && filesComplete,
      reason: !imagesComplete ? "incomplete-image-marker"
        : !filesComplete ? "incomplete-file-marker" : "",
      imageMarkers: imageStarts.length,
      validImageMarkers: imageRecognized.length,
      fileMarkers: fileStarts.length,
      validFileMarkers: fileRecognized.length,
    };
  }

  function conversationTurns() {
    const result = [];
    const seen = new Set();
    for (const selector of [
      "article[data-testid^='conversation-turn']",
      "[data-testid^='conversation-turn']",
      "article[data-message-id]",
    ]) {
      for (const turn of document.querySelectorAll(selector)) {
        if (seen.has(turn)) continue;
        seen.add(turn);
        result.push(turn);
      }
    }
    return result;
  }

  function userTurn(turn) {
    return turn?.getAttribute?.("data-message-author-role") === "user"
      || Boolean(turn?.querySelector?.("[data-message-author-role='user']"));
  }

  function assistantNodes() {
    const result = [];
    const seen = new Set();
    for (const selector of ["[data-message-author-role='assistant']", "article[data-testid^='conversation-turn'] [data-message-author-role='assistant']"]) {
      for (const node of document.querySelectorAll(selector)) {
        if (!seen.has(node) && visible(node)) {
          seen.add(node);
          result.push(node);
        }
      }
    }
    return result;
  }

  function turnOf(node) {
    return node?.closest?.("article[data-testid^='conversation-turn'],[data-testid^='conversation-turn'],article[data-message-id]") || node || null;
  }

  function nodeIdentity(node) {
    const turn = turnOf(node);
    return String(
      turn?.getAttribute?.("data-message-id")
      || turn?.dataset?.messageId
      || turn?.id
      || turn?.getAttribute?.("data-testid")
      || node?.getAttribute?.("data-message-id")
      || ""
    );
  }

  function transientText(value) {
    const text = normalize(value).replace(/[.。…·:：]+$/g, "").trim().toLowerCase();
    return /^(正在)?(思考|分析|推理|生成|处理|搜索|浏览)(中)?$/.test(text)
      || /^(thinking|analyzing|reasoning|generating|working|searching|browsing)( now)?$/.test(text)
      // Native ChatGPT elapsed-time badges are NOT assistant responses.
      // v222 diagnostics surfaced doubled `Worked for 5s` fragments as API
      // output while the true assistant turn was still unidentified.
      || /^worked for (?:\d+(?:\.\d+)?\s*(?:s|sec|secs|seconds?|m|mins?|minutes?)|a (?:few|couple of) seconds?)$/.test(text)
      || /^(worked for (?:\d+(?:\.\d+)?\s*(?:s|sec|secs|seconds?|m|mins?|minutes?)|a (?:few|couple of) seconds?))\1$/.test(text);
  }

  function plainNodeText(node) {
    if (!node) return "";
    const markdown = typeof rich?.extractMarkdown === "function" ? rich.extractMarkdown(node) : "";
    if (markdown && !transientText(markdown)) return markdown;
    for (const selector of ["[data-message-content]", ".markdown", "[class*='markdown']"]) {
      const candidates = [...node.querySelectorAll?.(selector) || []].filter(visible);
      for (let index = candidates.length - 1; index >= 0; index -= 1) {
        const text = normalize(candidates[index].innerText || candidates[index].textContent || "");
        if (text && !transientText(text)) return text;
      }
    }
    const text = normalize(node.innerText || node.textContent || "");
    return transientText(text) ? "" : text;
  }

  // A planner's JSON is machine-readable data, not Markdown. Preserve
  // exact string bytes (including escaped Python indentation) from the
  // independently verified native assistant selection. No tool is invoked
  // here; the server still validates the envelope and all permissions.
  function exactNativePlannerText(active, scope) {
    if (!scope?.isConnected || !String(active?.prompt || "").includes(
        "[chat2api Web Chat plugin-planner system instruction]")) return "";
    const markdown = scope.querySelector?.("[data-markdown-text-style='assistant-message']");
    if (!markdown || !scope.contains?.(markdown)) return "";
    const raw = String(markdown.textContent || "").trim();
    if (!raw || raw.length > 64000) return "";
    try {
      const plan = JSON.parse(raw);
      if (!plan || Object.keys(plan).length !== 1 || !Array.isArray(plan.tool_calls)
          || plan.tool_calls.length > 3 || !plan.tool_calls.every(call =>
            call && typeof call.name === "string" && call.arguments
            && typeof call.arguments === "object" && !Array.isArray(call.arguments)
            && Object.keys(call).length === 2)) return "";
      return raw;
    } catch (_) { return ""; }
  }

  function finalNodeText(node) {
    if (typeof rich?.captureFinalMarkdown === "function") return rich.captureFinalMarkdown(node);
    return Promise.resolve({ text: plainNodeText(node), image_inlined_count: 0, image_inlined_bytes: 0 });
  }

  function pageError() {
    const nodes = [...document.querySelectorAll("[role='alert'],[data-sonner-toast],[data-toast],[class*='toast']")].filter(visible).slice(-10);
    for (const node of nodes) {
      const text = normalize(node.innerText || node.textContent || "");
      if (/(出了点问题|发生错误|something went wrong|network error|无法上传|上传失败|failed to upload|请重试|please retry)/i.test(text)) return text.slice(0, 500);
    }
    return "";
  }

  async function waitFor(predicate, timeout = 10000, interval = 120) {
    const deadline = Date.now() + timeout;
    while (Date.now() < deadline) {
      const value = predicate();
      if (value) return value;
      await delay(interval);
    }
    return null;
  }

  async function ensureComposer(timeout = 25000) {
    const found = await waitFor(findComposer, timeout, 120);
    if (!found) throw new Error("ChatGPT composer did not become ready");
    return found;
  }

  // The redesigned ChatGPT reply boundary can contain the current USER turn
  // followed by the assistant turn. Verify the echoed input against the exact
  // submitted prompt before removing it; never strip a user-authored transcript.
  // Incomplete matching prefixes are quarantined until the reply boundary arrives.
  function assistantOnlyReplyText(active, value) {
    const raw = String(value || "");
    // Some Worker/ChatGPT transcript surfaces use explicit [user]/[assistant]
    // labels instead of localized "You said"/"ChatGPT said" headings. Strip
    // them only when the user segment exactly matches this request's prompt;
    // otherwise preserve user-authored examples and transcripts.
    const bracketedUser = /^\s*\[user\]\s*[:：]?\s*/i.exec(raw);
    if (bracketedUser && active?.promptNormalized) {
      const bracketedRemainder = raw.slice(bracketedUser[0].length);
      const bracketedBoundary = /(?:^|\n)\s*(?:\[assistant\]\s*[:：]?\s*|(?:#{1,6}\s*)?(?:ChatGPT said|ChatGPT\s*说)\s*[:：]\s*)/i
        .exec(bracketedRemainder);
      if (bracketedBoundary) {
        const echoedPrompt = normalize(bracketedRemainder.slice(0, bracketedBoundary.index));
        if (echoedPrompt === active.promptNormalized) {
          const text = bracketedRemainder.slice(
            bracketedBoundary.index + bracketedBoundary[0].length,
          ).trimStart();
          return {text, stripped:true, pending:!text.trim(),
            boundaryEvidence:"matched-bracketed-role-transcript-v1"};
        }
      }
      const partialEcho = normalize(bracketedRemainder);
      if (partialEcho && (active.promptNormalized.startsWith(partialEcho)
          || partialEcho.startsWith(active.promptNormalized))) {
        return {text:"",stripped:false,pending:true,
          boundaryEvidence:"incomplete-bracketed-role-transcript-v1"};
      }
    }
    // A Worker may render the entire serialized API prompt as one transcript,
    // including [User] and multiple [Tool] blocks, without a leading "You said"
    // or [user] heading. Strip it only when the exact normalized prefix matches
    // this request and a fresh assistant boundary follows it.
    const fullPrompt = String(active?.promptNormalized || "");
    if (fullPrompt) {
      const serializedBoundary = /(?:^|\n)\s*(?:\[(?:assistant|chatgpt)\]\s*[:：]?\s*|(?:#{1,6}\s*)?(?:ChatGPT said|ChatGPT\s*说)\s*[:：]\s*)/gi;
      let match;
      while ((match = serializedBoundary.exec(raw))) {
        if (normalize(raw.slice(0, match.index)) !== fullPrompt) continue;
        const text = raw.slice(match.index + match[0].length).trimStart();
        return { text, stripped:true, pending:!text.trim(),
          boundaryEvidence:"exact-full-prompt-tool-transcript-v1" };
      }
      const normalizedRaw = normalize(raw);
      if (normalizedRaw === fullPrompt || normalizedRaw.startsWith(fullPrompt)) {
        return { text:"", stripped:false, pending:true,
          boundaryEvidence:"incomplete-full-prompt-tool-transcript-v1" };
      }
    }
    const heading = /^\s*(#{2,6})\s+(?:You said|你说|你发送)\s*[:：]\s*/i.exec(raw)
      || /^\s*(?:You said|你说|你发送)\s*[:：]\s*/i.exec(raw);
    if (!heading || !active?.promptNormalized) {
      // v239: A roleless ChatGPT page may render only the ASSISTANT section
      // in its Markdown capture, omitting the preceding "You said" heading.
      // Strip browser chrome only when BOTH role headings are freshly created
      // after this request's submit baseline. Never remove an authored quote,
      // a user-supplied transcript, or an old conversation's label.
      const lone = /^\s*#{2,6}\s+(?:ChatGPT said|ChatGPT\s*说)\s*[:：]\s*(?:\r?\n)+/i.exec(raw);
      if (lone && active?.baselineRolelessHeadings && active?.submitStartedAt) {
        const headings = [...document.querySelectorAll(
          "main h4,[role='main'] h4,#thread h4")].filter(visible)
          .filter(node => !active.baselineRolelessHeadings.has(node));
        const headText = node => normalize(node.innerText || node.textContent || "");
        const user = headings.find(node => /^(?:You said|你说|你发送)\s*[:：]$/i.test(headText(node)));
        const assistant = headings.find(node => /^(?:ChatGPT said|ChatGPT\s*说)\s*[:：]$/i.test(headText(node))
          && (!user || turnFollows(user, node)));
        if (user && assistant && assistant.isConnected) {
          const text = raw.slice(lone[0].length).trimStart();
          return {text, stripped:true, pending:!text.trim(),
            boundaryEvidence:"fresh-paired-roleless-heading-v239"};
        }
      }
      return { text: raw, stripped: false, pending: false };
    }
    const isRenderedHeading = /^\s*#{2,6}\s+(?:You said|你说|你发送)\s*[:：]/i.test(raw);
    const remainder = raw.slice(heading[0].length);
    const boundary = /(?:^|\n)\s*(?:#{1,6}\s*)?(?:ChatGPT said|ChatGPT\s*说)\s*[:：]\s*/gi;
    let found;
    while ((found = boundary.exec(remainder))) {
      if (normalize(remainder.slice(0, found.index)) !== active.promptNormalized) continue;
      const body = remainder.slice(found.index + found[0].length).trimStart();
      return { text: body, stripped: true, pending: !body.trim() };
    }
    // v226: A roleless renderer can hide the entire user turn, leaving only
    // two newly rendered accessibility headings followed by the assistant.
    // Such an *empty* user segment cannot be model-authored prompt text.
    // Correlate its specific H4/H4 structure, not arbitrary role phrases
    // inside normal answers or JSON/code fences.
    const matchesFromHeader = [...remainder.matchAll(
      /(?:^|\n)\s*(?:#{1,6}\s*)?(?:ChatGPT said|ChatGPT\s*说)\s*[:：]\s*/gi)];
    if (isRenderedHeading && matchesFromHeader.length === 1) {
      const role = matchesFromHeader[0];
      const echo = normalize(remainder.slice(0, role.index));
      const headingOnly = /^\s*#{2,6}\s+(?:ChatGPT said|ChatGPT\s*说)\s*[:：]/i.test(
        remainder.slice(role.index).trimStart());
      const body = remainder.slice(role.index + role[0].length).trimStart();
      if (headingOnly && !echo) {
        return { text: body, stripped: true, pending: !body.trim(),
          boundaryEvidence: "empty-rendered-user-heading-v226" };
      }
      // The submitted user content may be only a SUBSTRING of final_prompt:
      // a server policy precedes it, while the page can alter whitespace or
      // collapse a long section. Require three separated prompt fingerprints
      // at their corresponding positions; never strip merely because the page
      // contains two role labels.
      if (headingOnly && echo.length >= 120) {
        const prompt = active.promptNormalized;
        const size = Math.min(64, Math.floor(echo.length / 5));
        const first = echo.slice(0, size);
        const middle = echo.slice(Math.floor((echo.length - size) / 2),
          Math.floor((echo.length - size) / 2) + size);
        const last = echo.slice(-size);
        const p1 = prompt.indexOf(first);
        const p2 = prompt.indexOf(middle, Math.max(0, p1 + size));
        const p3 = prompt.indexOf(last, Math.max(0, p2 + size));
        if (p1 >= 0 && p2 > p1 && p3 > p2) {
          return { text: body, stripped: true, pending: !body.trim(),
            boundaryEvidence: "three-ordered-echo-fingerprints-v226" };
        }
      }
    }

    // Multi-turn OpenAI clients (including mv3c) send the previous assistant
    // response back inside the next prompt. The roleless ChatGPT DOM may echo
    // that previous exchange and then append this turn's new assistant body.
    // The v212 equality check cannot pass because rendered Markdown differs
    // from the submitted prompt (links are expanded, icons become IMG nodes).
    // Correlate multiple *plain sentences* from the actual previous assistant
    // text before trusting the LAST role boundary as the current answer.
    const matches = [...remainder.matchAll(/(?:^|\n)\s*(?:#{1,6}\s*)?(?:ChatGPT said|ChatGPT\s*说)\s*[:：]\s*/gi)];
    if (matches.length >= 2 && /\[Assistant\]/.test(active.prompt)
        && /\[User\]/.test(active.prompt)) {
      // The current prompt contains a previously generated assistant answer
      // and the LAST [User] is the current question. Prior ChatGPT said:
      // markers inside the echo are not current-request answers.
      const promptHistory = String(active.prompt);
      const lastUserPosition = promptHistory.lastIndexOf("\n[User]");
      const historicalContext = lastUserPosition >= 0
        ? promptHistory.slice(0, lastUserPosition) : "";
      const previousRole = historicalContext.lastIndexOf("ChatGPT said:");
      const fallbackRole = historicalContext.lastIndexOf("[Assistant]");
      const previousStart = previousRole >= 0
        ? previousRole + "ChatGPT said:".length
        : fallbackRole >= 0 ? fallbackRole + "[Assistant]".length : -1;
      const previous = previousStart >= 0
        ? historicalContext.slice(previousStart) : "";
      const plainSentences = previous.split(/\n+/).map(line => normalize(line))
        .filter(line => line.length >= 42 && line.length <= 400
          && !/https?:\/\/|!\[|\]\(/.test(line))
        .slice(0, 40);
      const beforeLast = normalize(remainder.slice(0, matches[matches.length - 1].index));
      const corroborated = plainSentences.filter(line =>
        beforeLast.includes(line.slice(0, Math.min(42, line.length)))).length;
      const latestUser = lastUserPosition >= 0
        ? promptHistory.slice(lastUserPosition + "\n[User]".length).trim() : "";
      const latestUserLead = normalize(latestUser).slice(0, 48);
      const currentUserVerified = latestUserLead.length >= 12
        && beforeLast.includes(latestUserLead);
      if (corroborated >= 2 && currentUserVerified) {
        const last = matches[matches.length - 1];
        const body = remainder.slice(last.index + last[0].length).trimStart();
        return { text: body, stripped: true, pending: !body.trim(),
          multiTurn: true, corroborated };
      }
    }
    // A partly rendered transcript must never leak earlier turns as an API
    // delta: wait for positive evidence of the current assistant boundary.
    if (/\[Assistant\]/.test(active.prompt) && /\[User\]/.test(active.prompt)
        && matches.length && normalize(remainder).length > 160)
      return { text: "", stripped: false, pending: true };
    const seen = normalize(remainder);
    const expected = active.promptNormalized;
    const echoLead = expected.slice(0, Math.min(80, expected.length));
    if (!seen || expected.startsWith(seen) || seen.startsWith(expected)
        || (echoLead.length >= 12 && seen.includes(echoLead))) {
      return { text: "", stripped: false, pending: true };
    }
    // An unverified H4 "You said" surface is *never* a trustworthy
    // assistant answer. Keep it pending for snapshots; a terminal must fail
    // closed rather than leaking the customer's original prompt.
    if (isRenderedHeading) return { text: "", stripped: false, pending: true };
    return { text: raw, stripped: false, pending: false };
  }

  // v309: the tracked lastCandidateNode can be a nested paragraph within a
  // verified assistant reply. Its sibling CodeMirror cards are then outside
  // cleanClone(lastCandidateNode) even though the read-only MAIN-world probe
  // has already recovered each full editor document. Only request-v6 may
  // choose an already-verified whole reply container for canonical insertion.
  // This does NOT widen the boundary to main or any other assistant/user turn.
  function canonicalEditorReplyRoot(active, verifiedNativeSelectionRoot = null) {
    const candidate=active?.lastCandidateNode;
    const docs=active?.nativeEditorDocs;
    if (!candidate?.isConnected || !(docs instanceof Map) || !docs.size) return null;
    const editors=[...docs.keys()];
    const roots=[
      active.nativeVerifiedReplyScope, verifiedNativeSelectionRoot, candidate,
    ];
    for (const root of roots) {
      if (!root?.isConnected || !root.contains?.(candidate)
          || root.matches?.("main,[role='main'],#thread,[data-testid='conversation-turns']")
          || root.closest?.("form,nav,aside,footer,[role='dialog'],[data-message-author-role='user']")
          || root.querySelector?.("[data-message-author-role='user'],[data-testid='user-message']")
          || hasUntrustedReplyInput(root)
          || !editors.every(editor=>editor?.isConnected && root.contains(editor)))
        continue;
      return root;
    }
    return null;
  }

  // Stable Worker terminal error codes are mirrored by the request-v6
  // ownership contract test and the Broker/Responses diagnostic allowlist.
  async function emit(event) {
    // Sanitize the request-correlated user-turn echo at the single Worker
    // egress, before either SSE delivery or terminal evidence capture.
    const active = state.active?.requestId === event?.request_id ? state.active : null;
    if (event?.type === "chat.completed" && active?.nativeCitationMetadata
        && typeof active.nativeCitationMetadata === "object") {
      const nativeCitationTextMatch = typeof active.nativeCitationText === "string"
        && active.nativeCitationText === String(event.text || "");
      event = {
        ...event,
        metadata: {
          ...(event.metadata && typeof event.metadata === "object" ? event.metadata : {}),
          ...active.nativeCitationMetadata,
        },
        diagnostics: {
          ...(event.diagnostics && typeof event.diagnostics === "object" ? event.diagnostics : {}),
          native_citation_text_match: nativeCitationTextMatch,
        },
      };
    }
    if (active && ["chat.completed", "chat.snapshot"].includes(event?.type)) {
      const result = assistantOnlyReplyText(active, event.text);
      if (result.pending && event.type === "chat.snapshot") return;
      if (result.pending && event.type === "chat.completed") {
        event = {
          type: "chat.error", request_id: active.requestId,
          error_code: "response_boundary_unverified",
          error: "ChatGPT reply boundary was not verified; refusing to return a user-prompt transcript",
          diagnostics: { response_boundary_guard: "request-correlated-prompt-echo-v212",
            response_boundary_echo_unverified: true },
        };
      } else if (result.stripped) {
        event = { ...event, text: result.text,
          diagnostics: { ...(event.diagnostics || {}),
            response_boundary_guard: "request-correlated-prompt-echo-v212",
            response_boundary_prompt_echo_removed: true,
            response_boundary_multiturn_verified: result.multiTurn === true,
            response_boundary_evidence_v226: result.boundaryEvidence || "",
            response_boundary_previous_text_matches: Number(result.corroborated || 0),
            response_boundary_current_user_verified: result.multiTurn === true,
            response_boundary_removed_chars: String(event.text || "").length - result.text.length,
          } };
      }
    }
    if (active && ["chat.completed", "chat.error", "chat.cancelled"].includes(event?.type)) {
      // Snapshot the final request-v6 dispatch stages on the terminal itself.
      // Nonblocking diagnostic messages can still be in flight when the
      // Broker accepts this terminal, after which late diagnostics are rejected.
      // Keep this self-contained: the terminal delivery harness and older
      // isolated observers execute emit without the stage helper closure.
      const dispatchStartedAt = active.dispatchTimingStartedAt;
      const dispatchNow = typeof performance !== "undefined"
        && typeof performance.now === "function" ? performance.now() : NaN;
      const dispatchElapsed = typeof dispatchStartedAt === "number"
        && Number.isFinite(dispatchStartedAt) && dispatchStartedAt >= 0
        && Number.isFinite(dispatchNow) && dispatchNow >= dispatchStartedAt
        ? Math.round((dispatchNow - dispatchStartedAt) * 10) / 10 : null;
      event = { ...event, diagnostics: {
        ...(event.diagnostics || {}),
        request_controller: "request-v6",
        request_v6_dispatch_timing_version: 1,
        request_v6_dispatch_elapsed_ms: dispatchElapsed,
        request_v6_dispatch_stage_evidence_v1: { ...(active.dispatchStageEvidence || {}) },
      } };
    }
    if (event?.type === "chat.completed" && active) {
      // DOM observers are optional. Even if ChatGPT changes structure in
      // the middle of scanning, they must never throw across the sole
      // request-v6 text terminal or cancel its standard OpenAI response.
      let requestScopeBound = false;
      let rolelessBound = false;
      let nativeSelectionBound = false;
      let nativeSelectionRoot = null;
      try {
        requestScopeBound = bindNativeReplyScope(active, "terminal");
        const rolelessScope = requestScopeBound ? null :
          globalThis.__CHAT2API_NATIVE_DOM_EVIDENCE_V1__?.replyRoots?.(active);
        nativeSelectionBound = rolelessScope?.scope === "verified_native_assistant_selection"
          && rolelessScope.roots?.length === 1;
        if (nativeSelectionBound) nativeSelectionRoot=rolelessScope.roots[0];
        rolelessBound = (rolelessScope?.scope === "roleless_reply_siblings"
            || nativeSelectionBound) && rolelessScope.roots?.length > 0;
      } catch (_) {
        requestScopeBound = false;
        rolelessBound = false;
        nativeSelectionBound = false;
        nativeSelectionRoot = null;
        active.nativeVerifiedReplyScope = null;
        active.nativeBindingEvidence = "scope-observer-error";
      }
      active.nativeObserverLoaded = Boolean(native?.capture);
      active.nativeCaptureAttempted = false;
      try {
        if (!native?.capture) {
          active.nativeCaptureFailure = "native-observer-not-loaded";
        } else if (!requestScopeBound && !rolelessBound) {
          active.nativeCaptureFailure = "native-reply-scope-unverified";
        } else {
          active.nativeCaptureAttempted = true;
          await native.capture(active, true);
        }
      } catch (_) {
        // No exception text from the page is ever persisted.
        active.nativeCaptureFailure = "native-capture-exception";
      }
      // The request-v6 controller is the ONLY canonical OpenAI terminal
      // writer. The native observer may supply a verified read-only map of
      // full CodeMirror documents, but NEVER a second chat.completed event.
      // Insert them at two unique neighboring paragraph anchors into the
      // already-authoritative Markdown, preserving all archived media URLs,
      // tables, formulas and links verbatim. If position is uncertain, do
      // not guess or silently append source code at the end.
      if (active.nativeEditorStateCandidateCount > 0) {
        let codeResult={text:String(event.text||""),integrated:0,
          reason:"editor-document-unavailable"};
        let usedPreparedProof=false;
        try {
          const trustedIdentity=active.nativeMessageIdentityBound === true
            || nativeSelectionBound === true;
          if (trustedIdentity && active.nativeEditorDocs?.size ===
              active.nativeEditorStateCandidateCount &&
              typeof rich?.mergeVerifiedEditorMarkdown === "function") {
            const codeRoot=canonicalEditorReplyRoot(active,nativeSelectionRoot);
            if (codeRoot) {
              codeResult=rich.mergeVerifiedEditorMarkdown(event.text,
                codeRoot,active.nativeEditorDocs);
            } else {
              codeResult.reason="verified-editor-merge-root-unavailable";
            }
            // v311: a React card can be replaced during the asynchronous
            // native-snapshot server ACK. Only request-v6 may consume the
            // *previously verified same-message* prepared code position, and
            // only when the live DOM path failed. All original unique
            // two-sided paragraph anchors are still mandatory. Never use a
            // prepared proof from a different API request or Message ID.
            const prepared=active.nativePreparedEditorMerge;
            const currentId=String(active.nativeVerifiedReplyScope?.getAttribute?.(
              "data-chatgpt-selection-message-id")||"");
            if (codeResult.integrated===0 && trustedIdentity
                && active.nativeMessageIdentityBound===true
                && prepared?.requestId===active.requestId
                && prepared?.messageId && prepared.messageId===currentId
                && prepared.integrated===active.nativeEditorStateCandidateCount
                && prepared.codeTexts?.length===prepared.integrated
                && typeof rich?.spliceVerifiedCodeIntoCanonical==="function") {
              const fallback=rich.spliceVerifiedCodeIntoCanonical(event.text,
                prepared.enriched,prepared.codeTexts);
              if (fallback.integrated===prepared.integrated) {
                codeResult=fallback;
                usedPreparedProof=true;
              } else {
                codeResult.reason=String(
                  fallback.reason||"prepared-editor-position-unverified");
              }
            }
          } else if (!trustedIdentity) {
            codeResult.reason="verified-message-id-required";
          }
        } catch (_) {
          codeResult.reason="editor-code-merge-error";
        }
        const good=codeResult.integrated > 0
          && codeResult.integrated === active.nativeEditorStateCandidateCount
          && typeof codeResult.text === "string"
          && codeResult.text.length <= 300000
          && codeResult.text.length >= String(event.text||"").length;
        active.nativeCanonicalCodeIntegrated=good ? codeResult.integrated:0;
        active.nativeCanonicalCodeReason=good
          ? (usedPreparedProof ? "verified-editor-prepared-anchor-insert"
              : "verified-editor-anchor-insert")
          : String(codeResult.reason||active.nativePreparedEditorReason
            ||"editor-merge-unverified").slice(0,60);
        if (good) {
          event={...event,text:codeResult.text};
        }
      }
      // DevTools Runtime.evaluate executes in the page's main world, while
      // our extension state is isolated. Attach a bounded, inert DOM identity
      // marker only to the assistant node already correlated by request-v6.
      // This makes a still-open finished reply diagnosable after active=null.
      try {
        const correlated=active.lastCandidateNode;
        const assistantNode=correlated?.nodeType === 1
          ? (correlated.closest?.('[data-message-author-role="assistant"]')
            || (!correlated.closest?.(
                '[data-message-author-role="user"],[data-testid="user-message"]')
                ? correlated : null))
          : null;
        if (assistantNode?.isConnected &&
            typeof assistantNode.setAttribute === "function" &&
            !assistantNode.matches?.('[data-message-author-role="user"]')) {
          assistantNode.setAttribute('data-chat2api-native-request-id',active.requestId);
        }
      } catch (_) {
        // Diagnosis is an optional observer: never interfere with the sole
        // request-v6 completed/error terminal.
      }
      // Native delivery and image identity are independent of the OpenAI
      // terminal. Include only bounded counters/reasons in the terminal
      // diagnostics so a single-request ZIP can explain missing snapshots.
      // Save only the plain same-origin ChatGPT conversation permalink, not
      // query/fragment/signed resources. A past Worker tab may close 5 s later,
      // but this safe pointer lets the independent tool reopen its history.
      const nativeConversationUrl = rememberNativeConversationUrl(active);
      event.diagnostics = {...(event.diagnostics || {}),
        native_chatgpt_conversation_url:nativeConversationUrl,
        native_observer_loaded:active.nativeObserverLoaded === true,
        native_reply_scope_verified:Boolean(active.nativeVerifiedReplyScope?.isConnected),
        native_roleless_scope_observed:rolelessBound === true && !nativeSelectionBound,
        native_message_id_scope_verified:active.nativeMessageIdentityBound === true || nativeSelectionBound === true,
        native_message_identity_bound:active.nativeMessageIdentityBound === true,
        native_message_identity_reason:String(active.nativeMessageIdentityReason || "unknown").slice(0,40),
        native_message_identity_facts:active.nativeMessageIdentityFacts || null,
        native_message_identity_candidate_count:Math.min(32,Number(active.nativeMessageIdentityCandidateCount || 0)),
        native_reply_scope_binding:String(active.nativeBindingEvidence || "").slice(0,90),
        native_reply_scope_phase:String(active.nativeBindingPhase || "").slice(0,16),
        native_scope_gate_reason:String(active.nativeScopeGateReason || "unknown").slice(0,40),
        native_scope_gate_facts:active.nativeScopeGateFacts || null,
        native_capture_attempted:active.nativeCaptureAttempted === true,
        native_capture_failure:String(active.nativeCaptureFailure || "").slice(0,80),
        native_transport_ack_error:String(active.nativeTransportAckError || "").slice(0,80),
        native_structural_failure:String(active.nativeStructuralFailure || "").slice(0,60),
        native_capture_revision:Number(active.nativeRevision || 0),
        native_structural_max_children:Number(active.nativeStructuralMaxChildren || 0),
        // Previous snapshots can be published while final rich content fails.
        // Only the final capture's ACK proves the final requested revision.
        native_final_capture_committed:active.nativeFinalCaptureCommitted === true,
        native_chunk_complete:active.nativeChunkComplete === true,
        native_identity_candidate_count:Number(active.nativeIdentityCandidateCount || 0),
        native_identity_verified_count:Number(active.nativeIdentityVerifiedCount || 0),
        native_code_editor_state_candidates:Number(active.nativeEditorStateCandidateCount || 0),
        native_code_editor_state_resolved:Number(active.nativeEditorStateResolvedCount || 0),
        native_code_editor_state_failure:String(active.nativeEditorStateFailure || "").slice(0,60),
        native_code_editor_captured:Number(active.nativeCodeEditorCaptured || 0),
        // Content-free, bounded CM6 MAIN-world evidence for failing to
        // locate an EditorView in a virtualized assistant code card.
        native_editor_probe_scanned:Number(active.nativeEditorProbeScanned || 0),
        native_editor_probe_attachments:Number(active.nativeEditorProbeAttachments || 0),
        native_editor_probe_visible_lines:Number(active.nativeEditorProbeVisibleLines || 0),
        native_editor_probe_retries:Number(active.nativeEditorProbeRetries || 0),
        native_editor_probe_virtualized:active.nativeEditorProbeVirtualized === true,
        native_editor_react_fiber_hosts:Number(active.nativeEditorReactFiberHosts || 0),
        native_editor_react_candidate_count:Number(active.nativeEditorReactCandidateCount || 0),
        native_editor_react_anchor_count:Number(active.nativeEditorReactAnchorCount || 0),
        native_editor_react_hook_nodes:Number(active.nativeEditorReactHookNodes || 0),
        native_editor_react_array_nodes:Number(active.nativeEditorReactArrayNodes || 0),
        native_editor_react_document_nodes:Number(active.nativeEditorReactDocumentNodes || 0),
        native_editor_react_recovered:Number(active.nativeEditorReactRecovered || 0),
        native_canonical_code_integrated:Number(active.nativeCanonicalCodeIntegrated || 0),
        native_canonical_code_reason:String(active.nativeCanonicalCodeReason || "not-attempted").slice(0,60),
        native_editor_prepared_ready:Boolean(active.nativePreparedEditorMerge),
        native_editor_prepared_reason:String(active.nativePreparedEditorReason || "").slice(0,60),
        native_svg_charts_captured:Number(active.nativeSvgChartsCaptured || 0),
        native_graphics_unsupported:Number(active.nativeGraphicsUnsupported || 0),
        native_canvas_omitted:Number(active.nativeCanvasOmitted || 0),
      };
    }
    // Persist the same sanitized historical URL for failed/cancelled
    // requests too, when ChatGPT had already allocated a conversation.
    if (["chat.error","chat.cancelled"].includes(event?.type) && active) {
      const nativeConversationUrl = rememberNativeConversationUrl(active);
      if (nativeConversationUrl) event.diagnostics = {
        ...(event.diagnostics || {}),
        native_chatgpt_conversation_url:nativeConversationUrl,
      };
    }
    // This separate, request-only DOM capture cannot change completion
    // authority and is delivered through the same authenticated Worker socket.
    if (["chat.completed","chat.error","chat.cancelled"].includes(event?.type)
        && state.active?.requestId === event.request_id) {
      try {
        await globalThis.__CHAT2API_NATIVE_DOM_EVIDENCE_V1__?.capture?.(
          state.active, "before_terminal");
      } catch (_) {}
    }
    // Flush read-only evidence before a real request terminal event is sent.
    // This never changes the sole terminal decision of request-v6.
    if (["chat.completed", "chat.error", "chat.cancelled"].includes(event?.type)
        && state.active?.requestId === event.request_id) {
      try {
        await globalThis.__CHAT2API_PROBE_SUPERVISOR_V1__?.capture?.(
          state.active, "before_terminal", {
            completed: event.type === "chat.completed",
            deliveredText: event.type === "chat.completed" ? String(event.text || "") : "",
            captured: Number(state.active.mediaCaptureLastInlined || 0)
              + Number(state.active.mediaCaptureLastEmbedded || 0),
          });
      } catch (_) {}
    }
    // A before_terminal probe proves intent, not successful socket delivery.
    // Do not ignore background ok:false: retry only the identical terminal
    // from the one request-v6 owner, without giving probes any terminal power.
    const terminal = ["chat.completed","chat.error","chat.cancelled",
      "image.completed","image.error","image.cancelled"].includes(event?.type);
    const tries = terminal ? 3 : 1;
    for(let attempt=1;attempt<=tries;attempt++) {
      try {
        const outgoing = terminal
          ? {...event,diagnostics:{...(event.diagnostics||{}),
              terminal_worker_send_attempt:attempt,
              terminal_worker_ack_type:"background-websocket-enqueue-v215"}}
          : event;
        const result = await chrome.runtime.sendMessage({type:"chat2api.event",event:outgoing});
        if(result?.ok === true) return;
        if(!terminal) return;
      } catch (_) {
        if(!terminal) return;
      }
      if(attempt<tries) await new Promise(resolve=>setTimeout(resolve,450*attempt));
    }
    if(terminal) throw new Error("Worker terminal event was not queued by background WebSocket");
  }

  async function diagnostic(active, stage, extra = {}) {
    await emit({
      type: "chat.diagnostics",
      request_id: active.requestId,
      diagnostics: {
        request_controller: "request-v6",
        response_epoch_revision: 69,
        submit_stage: stage,
        ...extra,
      },
    });
  }

  function dispatchElapsedMs(active, at = performance.now()) {
    const startedAt = active?.dispatchTimingStartedAt;
    if (typeof startedAt !== "number" || !Number.isFinite(startedAt)
        || startedAt < 0 || !Number.isFinite(at) || at < startedAt) return null;
    return Math.round((at - startedAt) * 10) / 10;
  }

  // The background ACK means only that request-v6 accepted the message. Keep
  // the subsequent browser-side readiness/submit stages visible so a long gap
  // before chat.started can be attributed without creating another dispatcher
  // or terminal authority.
  // Stage probes are evidence-only. Never await the extension/background
  // diagnostic round trip before writing or submitting a user's prompt.
  // Each published stage is a snapshot, so later updates cannot mutate it.
  function reportDispatchStage(active, elapsed) {
    void diagnostic(active, "dispatch-stage", {
      request_v6_dispatch_timing_version: 1,
      request_v6_dispatch_elapsed_ms: elapsed,
      request_v6_dispatch_stage_evidence_v1: { ...(active.dispatchStageEvidence || {}) },
    }).catch(() => {});
  }

  async function runDispatchStage(active, stage, task, composerWaitEvidence) {
    const startedAt = performance.now();
    const startedElapsed = dispatchElapsedMs(active, startedAt);
    const evidence = active.dispatchStageEvidence || (active.dispatchStageEvidence = {});
    if (typeof task !== "function") {
      evidence[stage] = {
        status: "skipped",
        started_elapsed_ms: startedElapsed,
        duration_ms: null,
        completed_elapsed_ms: dispatchElapsedMs(active),
      };
      reportDispatchStage(active, dispatchElapsedMs(active));
      return;
    }

    evidence[stage] = {
      status: "started",
      started_elapsed_ms: startedElapsed,
      duration_ms: null,
      completed_elapsed_ms: null,
    };
    reportDispatchStage(active, startedElapsed);
    try {
      const result = await task();
      const completedAt = performance.now();
      evidence[stage] = {
        status: "completed",
        ...(composerWaitEvidence ? { composer_wait_v1: { ...composerWaitEvidence } } : {}),
        started_elapsed_ms: startedElapsed,
        duration_ms: Math.max(0, Math.round((completedAt - startedAt) * 10) / 10),
        completed_elapsed_ms: dispatchElapsedMs(active, completedAt),
      };
      reportDispatchStage(active, dispatchElapsedMs(active, completedAt));
      return result;
    } catch (error) {
      const failedAt = performance.now();
      evidence[stage] = {
        status: "failed",
        ...(composerWaitEvidence ? { composer_wait_v1: { ...composerWaitEvidence } } : {}),
        started_elapsed_ms: startedElapsed,
        duration_ms: Math.max(0, Math.round((failedAt - startedAt) * 10) / 10),
        completed_elapsed_ms: dispatchElapsedMs(active, failedAt),
        error_type: String(error?.name || "Error").slice(0, 60),
        ...(stage === "submit_and_confirm" ? {
          submit_attempted: Number(active.submitStartedAt || 0) > 0,
        } : {}),
      };
      reportDispatchStage(active, dispatchElapsedMs(active, failedAt));
      throw error;
    }
  }

  function dispatchEnter(element) {
    if (!element) return;
    element.focus();
    for (const type of ["keydown", "keypress", "keyup"]) {
      element.dispatchEvent(new KeyboardEvent(type, {
        key: "Enter", code: "Enter", keyCode: 13, which: 13,
        bubbles: true, cancelable: true,
      }));
    }
  }

  function turnFollows(anchor, candidate) {
    if (!candidate) return false;
    if (!anchor) return true;
    if (anchor === candidate) return false;
    try {
      return Boolean(anchor.compareDocumentPosition(candidate) & Node.DOCUMENT_POSITION_FOLLOWING);
    } catch (_) {
      return false;
    }
  }

  function promptMatchesTurn(turn, active) {
    if (!turn || !active?.promptNormalized) return false;
    const role = turn.querySelector?.("[data-message-author-role='user']") || turn;
    const text = normalize(role?.innerText || role?.textContent || "");
    if (!text) return false;
    return text === active.promptNormalized
      || (active.promptNormalized.length > 6 && text.includes(active.promptNormalized));
  }

  function currentUserTurn(active) {
    const users = conversationTurns().filter(userTurn);
    for (let index = users.length - 1; index >= 0; index -= 1) {
      if (promptMatchesTurn(users[index], active)) return users[index];
    }
    // Only a user turn created after this request's pre-submit baseline can
    // anchor image-only responses when ChatGPT collapses long user prompts.
    const afterBaseline = users.filter(turn => !active.baselineUserTurns?.has(turn));
    return afterBaseline[afterBaseline.length - 1] || null;
  }

  function refreshAssistantBaseline(active) {
    const nodes = assistantNodes();
    const latest = nodes[nodes.length - 1] || null;
    active.baselineCount = nodes.length;
    active.baselineIds = new Set(nodes.map(nodeIdentity).filter(Boolean));
    active.baselineNodes = new Set(nodes);
    active.baselineLatestNode = latest;
    active.baselineLatestTurn = turnOf(latest);
    active.baselineIdentity = nodeIdentity(latest);
    active.baselineLatestText = latest ? plainNodeText(latest) : "";
    // The visible user prompt may be collapsed behind a "Show more" control,
    // so its text cannot always match the full prompt sent to the composer.
    active.baselineUserTurns = new Set(conversationTurns().filter(userTurn));
    active.baselinePageMedia = rich?.snapshotPageMedia?.() || null;
    captureRenderedBaseline(active);
    active.baselineCapturedAt = Date.now();
  }

  const RENDERED_ASSISTANT_SELECTORS = [
    "main [data-message-content]", "main .markdown", "main [class*='markdown']",
    "main [class*='prose']", "main [data-testid*='assistant']",
    "main article", "main section", "main div",
  ].join(",");

  const COMPLETED_RESPONSE_ACTIONS = [
    "main button[data-testid*='copy']",
    "main button[data-testid*='thumb']",
    "main button[aria-label*='Copy']",
    "main button[aria-label*='复制']",
    "main button[aria-label*='Good response']",
    "main button[aria-label*='Bad response']",
    "main button[aria-label*='Regenerate']",
    "main button[aria-label*='重新生成']",
    "main button[aria-label*='Try again']",
  ].join(",");

  function responseFinishActions() {
    return [...document.querySelectorAll(COMPLETED_RESPONSE_ACTIONS)].filter(node =>
      visible(node) && !node.closest?.("nav,aside,header,footer,form,[role='dialog']"));
  }

  function captureRenderedBaseline(active) {
    const candidates = [...document.querySelectorAll(RENDERED_ASSISTANT_SELECTORS)].slice(-220);
    active.baselineRenderedText = new Map(candidates
      .filter(visible)
      .map(node => [node, normalize(node.innerText || node.textContent || "").slice(-5000)]));
    active.baselineFinishActions = new Set(responseFinishActions());
    active.baselineRolelessHeadings = new Set(document.querySelectorAll(
      "main h4,[role='main'] h4,#thread h4"));
    // Snapshot the *original* assistant message identities before dispatch.
    // A post-dispatch assistant ID must be genuinely new, not last-in-history.
    const baselineIdentity=globalThis.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__?.baseline?.(
      document,visible);
    active.baselineNativeMessageIds=baselineIdentity?.ids || new Set();
    active.baselineNativeSelectionNodes=baselineIdentity?.nodes || new Set();
    active.nativeMessageIdentityBound=false;
  }

  // Bind each completion action to the smallest current reply container.
  // A page-wide main scan includes unrelated after-toolbar widgets; conversely
  // a code-cell Copy button cannot prove an entire answer completed.
  function replyScopeForFinishAction(candidate, button) {
    if (!candidate || !button || !turnFollows(candidate, button)) return null;
    const label = String(button.getAttribute?.("aria-label") || "") + " " +
      String(button.getAttribute?.("data-testid") || "");
    if (/copy[\s_-]*code|复制代码/i.test(label) || button.closest?.(
      "pre,code,[data-testid*='code-block'],[class*='code-block'],[class*='codeBlock']")) return null;
    let common = candidate;
    // At most a bounded climb, and never promote a per-answer action to the
    // whole chat main or conversation list. The button and answer must truly
    // share one non-page ancestor, without an identified user message.
    // v260: verified rich DOMs may nest more than 35 levels. The climb is
    // still bounded and must stop before main / any user-turn ancestor.
    for (let depth = 0; common && depth < 64; depth++, common = common.parentElement) {
      if (!common.contains?.(button)) continue;
      if (common.matches?.("main,[role='main'],#thread,[data-testid='conversation-turns']")
          || common.querySelector?.("[data-message-author-role='user'],[data-testid='user-message']"))
        return null;
      return common;
    }
    return null;
  }


  // Request-scoped native reply binding, read-only. The request-v6 controller
  // owns dispatch and terminal; this helper only supplies positive DOM scope
  // evidence to native-content and native DOM diagnostic observers.
  function bindNativeReplyScope(active, phase = "terminal") {
    // Bounded read-only gate telemetry. Never record text, DOM, URLs or prompts.
    const gate = (reason, kind = "", actions = 0, scopes = 0, roleless = false) => {
      if (active && typeof active === "object") {
        const allowed = ["fresh-roleless-rich-answer-v246",
          "fresh-roleless-compact-div-v248", "after-current-user-turn",
          "new-turn-identity", "historical-turn"];
        active.nativeScopeGateReason = reason;
        active.nativeScopeGateFacts = {
          reason, phase: phase === "terminal" ? "terminal" : "progress",
          candidate_kind: allowed.includes(kind) ? kind : "other",
          fresh_action_count: Math.min(32, actions),
          eligible_scope_count: Math.min(32, scopes),
          roleless_reply_verified: Boolean(roleless),
        };
      }
      return false;
    };
    if (!active?.requestId || !active.submitStartedAt ||
        !active.baselineCapturedAt ||
        active.baselineCapturedAt > active.submitStartedAt ||
        typeof active.baselineFinishActions?.has !== "function" ||
        !active.networkStreamSeen ||
        Number(active.networkObservedAt || 0) < active.submitStartedAt ||
        active.cancelled ||
        active.options?.voice === true ||
        active.options?.mode === "voice") return gate("preconditions");
    // Prefer the same actual assistant Message ID that the independent
    // Windows diagnostic recognizes. Current-request ownership is checked
    // against this tab's pre-submit identity + heading baseline and observed
    // post-submit network evidence; Copy/toolbar is no longer a second,
    // conflicting mandatory selector for this *verified* message ID route.
    const messageIdentity=globalThis.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__
      ?.resolveRequest?.(active,active.lastCandidateNode,document,visible);
    active.nativeMessageIdentityReason=String(messageIdentity?.reason || "helper-unavailable");
    active.nativeMessageIdentityFacts=messageIdentity?.facts || null;
    active.nativeMessageIdentityCandidateCount=Math.min(32,
      Number(messageIdentity?.candidate_count || 0));
    active.nativeMessageIdentityBound=false;
    if (messageIdentity?.ok && messageIdentity.node?.isConnected
        && !messageIdentity.node.matches?.("main,[role='main'],#thread,[data-testid='conversation-turns']")) {
      active.lastCandidateNode=messageIdentity.node;
      active.nativeVerifiedReplyScope=messageIdentity.node;
      active.nativeMessageIdentityBound=true;
      active.nativeBindingEvidence="same-request-native-assistant-message-id-v291";
      active.nativeBindingPhase=phase;
      active.nativeScopeGateReason="verified";
      active.nativeScopeGateFacts={
        reason:"verified",phase:phase==="terminal"?"terminal":"progress",
        candidate_kind:"other",fresh_action_count:0,
        eligible_scope_count:1,roleless_reply_verified:false,
      };
      return true;
    }
    const prior = active.nativeVerifiedReplyScope;
    if (prior?.isConnected &&
        !prior.matches?.("main,[role='main'],#thread,[data-testid='conversation-turns']") &&
        !prior.querySelector?.("[data-message-author-role='user'],[data-testid='user-message']") &&
        !hasUntrustedReplyInput(prior) &&
        ![...(prior.querySelectorAll?.("h4,h5,h6") || [])]
          .some(node => /^(?:You said|你说|你发送)\s*[:：]?$/i.test(
            normalize(node.innerText || node.textContent || ""))) &&
        active.lastCandidateNode?.isConnected &&
        prior.contains?.(active.lastCandidateNode)) return true;
    active.nativeVerifiedReplyScope = null;
    active.nativeBindingEvidence = "";
    const current = currentAssistantState(active);
    const candidate = current?.latest;
    if (!current?.isNew || !(candidate instanceof Element) ||
        !candidate.isConnected || !visible(candidate) ||
        candidate.closest?.("[data-message-author-role='user'],[data-testid='user-message'],form,nav,aside,header,footer,[role='dialog']") ||
        !candidate.closest?.("main,[role='main'],#thread"))
      return gate("candidate-not-verifiable", current?.reason);
    const newActions = responseFinishActions().filter(button =>
      !active.baselineFinishActions.has(button) &&
      button.isConnected && turnFollows(candidate, button));
    if (!newActions.length) return gate("no-fresh-toolbar", current?.reason);
    const roleless = ["fresh-roleless-rich-answer-v246","fresh-roleless-compact-div-v248"]
      .includes(current.reason) ? verifiedRolelessRichAbortCandidate(active, current) : null;
    const scopes = new Set();
    for (const button of newActions) {
      // Redesigned pages put the toolbar next to the complete assistant DIV.
      // Their common ancestor also contains the user prompt, so it must never
      // be the capture scope. Reuse the already verified fresh H4/DIV pair.
      const scope = roleless?.finishAction === button ? candidate
        : replyScopeForFinishAction(candidate, button);
      if (!scope || !scope.isConnected || !scope.contains?.(candidate) ||
          scope.matches?.("main,[role='main'],#thread,[data-testid='conversation-turns']") ||
          scope.closest?.("nav,aside,header,footer,form,[role='dialog']") ||
          scope.querySelector?.("[data-message-author-role='user'],[data-testid='user-message']") ||
          hasUntrustedReplyInput(scope)) continue;
      const content = normalize(scope.innerText || scope.textContent || "");
      const submitted = String(active.promptNormalized || "").trim();
      const prefix = submitted.slice(0,100);
      const suffix = submitted.slice(-100);
      const rolelessUserHeading = [...(scope.querySelectorAll?.("h4,h5,h6") || [])]
        .some(node => /^(?:You said|你说|你发送)\s*[:：]?$/i.test(
          normalize(node.innerText || node.textContent || "")));
      if (rolelessUserHeading || content.length < 3 || content.length > 300000 ||
          (submitted.length >= 4 && submitted.length <= 100 && content.includes(submitted)) ||
          (prefix.length >= 12 && content.includes(prefix)) ||
          (suffix.length >= 12 && content.includes(suffix))) continue;
      scopes.add(scope);
    }
    // A positive H4/DIV/fresh-toolbar proof identifies the exact reply DIV.
    // Extra action-specific ancestor scopes are not distinct assistant turns.
    // Never apply this coalescing rule to an unverified generic candidate.
    const exactRoleless = roleless?.rolelessRichVerified === true
      && Boolean(roleless.finishAction) && scopes.has(candidate);
    const selectedScopes = exactRoleless ? new Set([candidate]) : scopes;
    if (selectedScopes.size !== 1) return gate(
      scopes.size ? "ambiguous-reply-scopes" : "no-safe-reply-scope",
      current?.reason, newActions.length, scopes.size, exactRoleless);
    const [scope] = selectedScopes;
    active.nativeScopeGateReason = "verified";
    active.nativeScopeGateFacts = {
      reason: "verified", phase: phase === "terminal" ? "terminal" : "progress",
      candidate_kind: ["fresh-roleless-rich-answer-v246",
        "fresh-roleless-compact-div-v248"].includes(current?.reason)
        ? current.reason : "other",
      fresh_action_count: Math.min(32, newActions.length),
      eligible_scope_count: Math.min(32, scopes.size),
      roleless_reply_verified: exactRoleless,
    };
    active.lastCandidateNode = candidate;
    active.nativeVerifiedReplyScope = scope;
    active.nativeBindingEvidence = "same-request-baseline+network+fresh-reply-toolbar-v260";
    active.nativeBindingPhase = phase;
    return true;
  }

  // A redesigned reply can render one Markdown/code/table component per
  // sibling. A stable code cell is not a stable *answer*. Audit all independently
  // changed structural content before accepting any partial DOM selection.
  function renderedResponseBoundaryEvidence(active, candidate, replyScope = null) {
    const scope = replyScope || candidate?.closest?.("main,[role='main'],#thread");
    const baseline = active?.baselineRenderedText;
    if (!scope || !baseline || !candidate) return {
      independent_count: 0, independent_chars: 0, max_independent_chars: 0,
      candidate_chars: 0, complete_scope: false,
    };
    const promptStart = String(active.promptNormalized || "").slice(0, 100);
    const promptEnd = String(active.promptNormalized || "").slice(-100);
    const selectors = [
      "[data-message-content]", ".markdown", "[class*='markdown']",
      "[class*='prose']", "pre", "table", "article", "section",
      "p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "math", ".katex-display",
    ].join(",");
    // Never silently take only the tail of a long response. The previous
    // slice(-420) discarded opening sections of lengthy rich-text answers.
    const structuralNodes = [...scope.querySelectorAll(selectors)];
    // Large *complete* rich replies may contain thousands of table cells,
    // headings and formula nodes inside the verified candidate. The previous
    // 1600-node limit counted all those descendants before skipping them,
    // wrongly forcing scan_overflow on a 4k-node complete answer. Limit only
    // independent/outside-candidate material, whose ownership still needs
    // validation. Never silently truncate or waive the outside-node guard.
    const outsideCandidate = structuralNodes.filter(node =>
      !candidate.contains(node) && !node.contains(candidate));
    const scanOverflow = outsideCandidate.length > 1600;
    const changed = (scanOverflow ? [] : outsideCandidate)
      .filter(node => {
        if (!visible(node)
            || node.closest?.("nav,aside,header,footer,form,[role='dialog'],[contenteditable='true']"))
          return false;
        const text = normalize(node.innerText || node.textContent || "");
        const tag = String(node.tagName || "").toLowerCase();
        // Short headings, list items, paragraphs and rendered formulas are
        // complete semantic blocks, not incidental fragments. They were
        // previously discarded by the universal 120-character threshold.
        const semanticShort = /^(?:p|h[1-6]|li|math|blockquote)$/.test(tag)
          || Boolean(node.classList?.contains("katex-display"));
        const minimum = semanticShort ? 2 : 120;
        if (text.length < minimum || text.length > 85000 || transientText(text)
            || (promptStart && text.includes(promptStart))
            || (promptEnd && text.includes(promptEnd))
            || node.closest?.("[data-message-author-role='user'],[data-testid='user-message']"))
          return false;
        const old = baseline.get(node);
        return old === undefined || old !== text.slice(-5000);
      });
    // Do not count ancestor and descendant wrappers twice. The previous
    // nested .some(other.contains(node)) did O(N²) DOM containment checks for
    // 1,000+ structured replies and repeated on every recovery poll. Browser
    // DOMs already expose parentElement: walk ancestors against a Set to
    // preserve exactly the same outermost-only selection in O(N * depth).
    function outermost(nodes) {
      const chosen = new Set(nodes);
      return nodes.filter(node => {
        // Older pure Node fixtures have no DOM parentElement property;
        // preserve their original containment semantics in that test path.
        if (!("parentElement" in node))
          return !nodes.some(other => other !== node && other.contains(node));
        for (let parent = node.parentElement; parent; parent = parent.parentElement) {
          if (chosen.has(parent)) return false;
        }
        return true;
      });
    }
    const independent = outermost(changed);
    const sizes = independent.map(node => normalize(node.innerText || node.textContent || "").length);
    const candidateChars = normalize(candidate.innerText || candidate.textContent || "").length;
    const all = outermost([candidate, ...independent]);
    all.sort((left,right) => left === right ? 0
      : left.compareDocumentPosition(right) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1);
    return {
      nodes: scanOverflow ? [] : all,
      scan_overflow: scanOverflow,
      scan_structural_node_count: structuralNodes.length,
      scan_outside_candidate_node_count: outsideCandidate.length,
      independent_count: independent.length,
      independent_chars: sizes.reduce((sum, n) => sum + n, 0),
      max_independent_chars: Math.max(0, ...sizes),
      candidate_chars: candidateChars,
      complete_scope: independent.length === 0,
    };
  }

  // Only request-v6 consumes the evidence below. The SSE observer and DOM
  // selector never emit terminal events or decide status. A fresh answer toolbar
  // in the original routed tab is positive UI completion proof, unlike simply
  // losing a Stop button or pausing between paragraphs.
  function verifiedRenderedAbortCandidate(active, current) {
    if (!active.networkStreamSeen || !active.submitStartedAt
        || !active.networkObservedAt || active.networkObservedAt < active.submitStartedAt
        || !Number(active.networkTerminalTransportErrorAt || 0)
        || !Number(active.networkStreamEndedWithoutTerminalAt || 0)
        || !active.baselineRenderedText || !active.baselineFinishActions
        || !current?.isNew || !current.latest
        || !["verified-rendered-network-overlap-v189",
              "verified-rendered-dom-baseline-v191",
              "after-current-user-turn"].includes(current.reason)
        || String(current.text || "").length < 240
        || internalToolPayload(current.text) || promptStillPresent(active)) return null;
    const fresh = responseFinishActions().filter(button =>
      !active.baselineFinishActions.has(button) && turnFollows(current.latest, button));
    if (!fresh.length) return null;
    const text = String(current.text || "");
    const start = String(active.promptNormalized || "").slice(0, 110);
    const end = String(active.promptNormalized || "").slice(-120);
    if ((start && text.includes(start)) || (end && text.includes(end))) return null;
    let best = null;
    // Several fresh Copy/Regenerate actions can map to the same answer scope.
    // Its structural set is immutable during this synchronous verification,
    // so reuse the coverage for the same scope instead of rescanning it.
    const coverageByScope = new Map();
    // A current reply may have headings, tables and math before its toolbar,
    // while another assistant card or page widget follows it in main. Audit
    // the exact shared reply ancestor instead of assigning all of main to it.
    for (const button of fresh) {
      const scope = replyScopeForFinishAction(current.latest, button);
      if (!scope) continue;
      let coverage = coverageByScope.get(scope);
      if (!coverage) {
        coverage = renderedResponseBoundaryEvidence(active, current.latest, scope);
        coverageByScope.set(scope, coverage);
      }
      if (coverage.scan_overflow || !coverage.nodes?.length
          || !coverage.nodes.every(node => turnFollows(node, button))) continue;
      const chars = coverage.nodes.reduce((total, node) =>
        total + normalize(node.innerText || node.textContent || "").length, 0);
      if (!best || chars > best.chars) best = {button, scope, coverage, chars};
    }
    if (!best) return null;
    return {node: current.latest, text, reason: current.reason,
      finishActionCount: fresh.length, finishAction: best.button,
      replyScope: best.scope, coverage: best.coverage};
  }

  // A verified download button is EVIDENCE, not a terminal. File cards can
  // exist before SSE EOF (or behind an aborted clone), so don't require the
  // aborted-network long-text terminal conditions just to collect bytes. One
  // fresh reply toolbar and its current request-local answer scope are enough
  // to arm a bounded, signature-checked download observer; the full response
  // still needs ALL required verified files before chat.completed.
  function verifiedFileReplyBoundary(active, current) {
    // v247: v246's fully scoped rich roleless answer is a legitimate
    // request-local file container. The old allowlist excluded it, leaving
    // downloadable Office cards invisible for all 900s of request lifetime.
    // Use the exact assistant DIV, NEVER its page-wide main ancestor.
    if (["fresh-roleless-rich-answer-v246","fresh-roleless-compact-div-v248"].includes(current?.reason)) {
      const richReply = verifiedRolelessRichAbortCandidate(active, current);
      if (richReply && current.latest?.isConnected
          && current.latest.closest?.("main,[role='main'],#thread"))
        return {replyScope:current.latest,finishAction:richReply.finishAction,
          boundaryEvidence:"v247-same-request-roleless-rich-DIV-with-fresh-toolbar"};
      return null;
    }
    if (!active?.submitStartedAt || !active.baselineFinishActions
        || !active.networkStreamSeen || !active.networkObservedAt
        || active.networkObservedAt < active.submitStartedAt
        || !current?.isNew || !current.latest || promptStillPresent(active)
        || !["verified-rendered-network-overlap-v189",
              "verified-rendered-dom-baseline-v191",
              "after-current-user-turn", "new-turn-identity",
              "new-node-after-baseline", "no-baseline"].includes(current.reason)) return null;
    const buttons = responseFinishActions().filter(button =>
      !active.baselineFinishActions.has(button)
      && button.isConnected && turnFollows(current.latest, button));
    for (const button of buttons) {
      const scope = replyScopeForFinishAction(current.latest, button);
      if (scope?.isConnected && scope.closest?.("main,[role='main'],#thread"))
        return {replyScope:scope, finishAction:button,
          boundaryEvidence:"same-request-new-reply-toolbar-v242"};
    }
    return null;
  }

  // A short real answer (<240 chars) on redesigned pages has no role-labelled
  // assistant node. The long-form DOM recovery cannot detect it. Correlate a
  // fresh, exact reply text fragment from THIS request's SSE with a fresh
  // same-answer copy toolbar; never promote a mere pause or snapshot to final.
  function verifiedShortAbortCandidate(active) {
    const source = normalize(String(active?.networkObservedText || ""));
    if (!active?.networkStreamSeen || !active?.networkTerminalTransportErrorAt
        || !active?.networkStreamEndedWithoutTerminalAt
        || source.length < 8 || source.length > 180
        || !active?.baselineRenderedText || !active?.baselineFinishActions
        || promptStillPresent(active) || upstreamStillWorking()
        || internalToolPayload(source)) return null;
    const freshActions = responseFinishActions()
      .filter(button => !active.baselineFinishActions.has(button));
    if (!freshActions.length) return null;
    const candidates = [...document.querySelectorAll(
      "main [data-message-content],main .markdown,main [class*='markdown'],main p,main [class*='prose']"
    )].filter(node => visible(node)
      && !node.closest?.("form,[contenteditable='true'],nav,aside,header,footer,[role='dialog']"));
    for (const node of candidates.reverse()) {
      const raw = normalize(node.innerText || node.textContent || "");
      const baseline = active.baselineRenderedText.get(node);
      const text = plainNodeText(node);
      if (raw.length < source.length || raw.length > 220
          || !raw.includes(source.slice(0, Math.min(12, source.length)))
          || normalize(text).length < 8
          || (baseline !== undefined && baseline === raw.slice(-5000))
          || (active.promptNormalized && raw.includes(active.promptNormalized.slice(0, 120)))
          || transientText(raw)) continue;
      for (const button of freshActions) {
        if (!turnFollows(node, button)) continue;
        const scope = replyScopeForFinishAction(node, button);
        if (!scope) continue;
        const evidence = renderedResponseBoundaryEvidence(active, node, scope);
        if (evidence.scan_overflow || evidence.independent_count !== 0) continue;
        return {
          node, text, latest: node, reason: "verified-short-sse-rendered-answer-v207",
          shortTextVerified: true, finishAction: button, finishActionCount: freshActions.length,
          replyScope: scope, coverage: {nodes: [node], candidate_chars: raw.length,
            independent_count: 0, scan_structural_node_count: evidence.scan_structural_node_count},
        };
      }
    }
    return null;
  }

  // One candidate path within request-v6, never an additional terminal owner.
  // New H4 User/Assistant siblings are the only trusted roleless short boundary.
  // SSE clone tails may be truncated or lose a short interior span.
  // This is only a network cross-check AFTER fresh request-local role labels,
  // DOM baseline and a new completion toolbar have established the boundary.
  function shortRolelessSourceOverlap(answer, observed) {
    const text = normalize(String(answer || ""));
    const source = normalize(String(observed || ""));
    if (source.length < 3 || !text) return false;
    if (text.includes(source)) return true;
    const width = source.length >= 12 ? 8 : source.length;
    for (let i=0; i + width<=source.length; i+=1) {
      if (text.includes(source.slice(i,i+width))) return true;
    }
    return false;
  }

  // v245: Short assistant answers live in the same conversation root as the
  // H4 role labels, but the heading and the answer P are often in *different*
  // nested wrappers. Do not require nextElementSibling/same parent. Anchor
  // instead to two NEW ordered role labels, then the first NEW answer
  // paragraph before any later role label. Never scan old prompt paragraphs.
  // This is only a candidate; request-v6 still owns the terminal decision.
  function rolelessShortReplyCandidate(active) {
    if (!active?.networkStreamSeen || !active?.submitStartedAt
        || Number(active.networkObservedAt || 0) < active.submitStartedAt
        || !active.baselineRolelessHeadings || !active.baselineRenderedText
        || !active.baselineFinishActions) return null;
    const source = normalize(String(active.networkObservedText || ""));
    if (source.length < 3 || source.length > 180 || transientText(source)
        || internalToolPayload(source)) return null;
    const headings = [...document.querySelectorAll("main h4,[role='main'] h4,#thread h4")]
      .filter(visible);
    const fresh = headings.filter(node => !active.baselineRolelessHeadings.has(node));
    const headingText = node => normalize(node.innerText || node.textContent || "");
    const isUser = node => /^(?:You said|你说|你发送)\s*[:：]$/i.test(headingText(node));
    const isAssistant = node => /^(?:ChatGPT said|ChatGPT\s*说)\s*[:：]$/i.test(headingText(node));
    for (const heading of [...fresh].reverse()) {
      if (!isAssistant(heading) || !heading.isConnected) continue;
      const root = heading.closest?.("main,[role='main'],#thread");
      if (!root) continue;
      const user = [...fresh].reverse().find(node => isUser(node)
        && node.isConnected && node.closest?.("main,[role='main'],#thread") === root
        && turnFollows(node, heading));
      if (!user) continue;
      const nextRole = fresh.find(node => node !== heading
        && (isUser(node) || isAssistant(node)) && turnFollows(heading, node));
      // The short-answer path handles a SINGLE new response paragraph.
      // Multiple paragraphs/code/tables belong to rich-answer recovery; never
      // complete with a single child while the rest of the answer is omitted.
      const nextHeading = headings.find(node => node !== heading
        && turnFollows(heading, node));
      const paragraphNodes = [...root.querySelectorAll("p")].filter(node =>
        node.isConnected && visible(node) && turnFollows(heading, node)
        && (!nextHeading || turnFollows(node, nextHeading)));
      if (paragraphNodes.length !== 1) continue;
      for (const node of paragraphNodes) {
        if (!node.isConnected || !visible(node)
            || !turnFollows(heading, node)
            || (nextRole && !turnFollows(node, nextRole))
            || node.closest?.("form,[contenteditable='true'],nav,aside,header,footer,[role='dialog']")
            || node.closest?.("[data-message-author-role='user'],[data-testid='user-message']"))
          continue;
        const raw = normalize(node.innerText || node.textContent || "");
        const text = plainNodeText(node).trim();
        const normalized = normalize(text);
        if (raw.length < 3 || raw.length > 220
            || normalized.length < 3 || normalized.length > 220
            || !shortRolelessSourceOverlap(normalized, source)
            || transientText(normalized) || internalToolPayload(normalized)
            || active.baselineRenderedText.get(node) === raw.slice(-5000)
            || (active.promptNormalized && normalized.length > 20
                && normalized.includes(active.promptNormalized.slice(0, 100))))
          continue;
        return {nodes:[node],latest:node,turn:node,identity:"fresh-roleless-heading",
          text,isNew:true,reason:"fresh-roleless-short-answer-v245",
          rolelessHeading:heading,rolelessUserHeading:user,rolelessRoot:root};
      }
    }
    return null;
  }

  function verifiedRolelessShortAbortCandidate(active, current) {
    if (current?.reason !== "fresh-roleless-short-answer-v245"
        || !current.rolelessHeading?.isConnected
        || !current.rolelessUserHeading?.isConnected
        || !current.latest?.isConnected
        || active?.baselineRolelessHeadings?.has(current.rolelessHeading)
        || active?.baselineRolelessHeadings?.has(current.rolelessUserHeading)
        || !turnFollows(current.rolelessUserHeading, current.rolelessHeading)
        || !turnFollows(current.rolelessHeading, current.latest)
        || current.latest.closest?.("main,[role='main'],#thread") !== current.rolelessRoot
        || !active?.baselineFinishActions || promptStillPresent(active)
        || upstreamStillWorking()) return null;
    // The new toolbar must be after THIS reply, in the same routed chat root.
    // A historical button, a code-cell button, or a subsequent turn cannot
    // prove completion. Keep this check separate from candidate discovery.
    const headings = [...document.querySelectorAll("main h4,[role='main'] h4,#thread h4")];
    const nextUser = headings.find(node => !active.baselineRolelessHeadings.has(node)
      && /^(?:You said|你说|你发送)\s*[:：]$/i.test(normalize(node.innerText || node.textContent || ""))
      && turnFollows(current.latest, node));
    const fresh = responseFinishActions().filter(button =>
      !active.baselineFinishActions.has(button)
      && button.isConnected
      && button.closest?.("main,[role='main'],#thread") === current.rolelessRoot
      && turnFollows(current.latest, button)
      && (!nextUser || turnFollows(button, nextUser))
      && !button.closest?.("pre,code,[data-testid*='code-block']"));
    if (!fresh.length) return null;
    return {node:current.latest,text:current.text,reason:current.reason,
      shortTextVerified:true,rolelessHeaderVerified:true,
      replyScope:current.rolelessRoot,finishAction:fresh[0],
      finishActionCount:fresh.length,coverage:{nodes:[current.latest],
        candidate_chars:current.text.length,independent_count:0,scan_structural_node_count:1}};
  }

  // When ChatGPT's page-owned AbortSignal fires immediately after an
  // explicit assistant terminal marker, a clean clone EOF is unavailable even
  // though the same request has a fresh, unique native Assistant Message ID.
  // This narrow fallback requires that shared ID, a single short paragraph
  // overlapping both the explicit terminal text and observed SSE, a quiet page,
  // 4.5s DOM stability, and the server's committed final native snapshot ACK.
  // It never treats an AbortError or a provisional marker alone as completion.
  // A compact structured reply is not a plain short paragraph. Only the
  // exact request-owned native Message ID selection may prove it. Build a
  // deliberately small independent Markdown contract from the live visible
  // semantic blocks, including every table cell, literal fenced code, quote,
  // heading and trailing paragraph; do not strip Markdown punctuation or
  // infer completion from a marker/character count.
  function nativeCompactStructuredMarkdown(scope, candidate, onRejected = null) {
    // Content-free diagnostics only; no rejection branch or proof object
    // changes its return value or acquires any terminal authority.
    const rejectCoverage=(reason, value="", observation=null)=>{
      if (typeof onRejected==="function") onRejected(reason,observation);
      return value;
    };
    const widgetSelector = "[data-client-defined-widget='code_block']";
    const blockSelector = "h1,h2,h3,h4,h5,h6,p,table,pre,blockquote,ul,ol,"+widgetSelector;
    const unsupported = "img,picture,canvas,video,iframe,.cm-editor,.monaco-editor,a[href],dl,hr,em,i,s,del,strike,input,textarea,select,[contenteditable='true'],[role='table']";
    if (!scope?.isConnected || !candidate?.isConnected
        || !(scope.contains(candidate) || candidate.contains(scope))) return rejectCoverage("structured-coverage-scope");
    // Exact native CodeMirror code widget. It is not an arbitrary editable
    // exemption: the same visible code must be proven by every individual
    // direct line and the independently authored exact copy marker.
    const widgets = new Map();
    const editorExceptions = new Set();
    const widgetVisible = (node, onRejected = null) => {
      const rejectVisibility = reason => {
        if (typeof onRejected==="function") onRejected(reason);
        return false;
      };
      if (!node?.isConnected) return rejectVisibility("disconnected");
      if (!visible(node)) return rejectVisibility("node-not-visible");
      try {
        for (let cursor=node; cursor && scope.contains(cursor); cursor=cursor.parentElement) {
          const style=getComputedStyle(cursor);
          if (cursor.matches("[hidden],[aria-hidden='true']")) return rejectVisibility("hidden-or-aria");
          if (style.visibility!=="visible") return rejectVisibility("visibility");
          if (style.display==="none") return rejectVisibility("display");
          if (style.contentVisibility==="hidden") return rejectVisibility("content-visibility");
          if (!Number.isFinite(Number(style.opacity)) || Number(style.opacity)<=0) return rejectVisibility("opacity");
          if (cursor===scope) return true;
        }
      } catch (_) { return rejectVisibility("style-unavailable"); }
      return rejectVisibility("scope");
    };
    const exactOne = (root, selector) => {
      const nodes=[...root.querySelectorAll(selector)];
      return nodes.length===1 ? nodes[0] : null;
    };
    const tag = node => String(node?.tagName||"").toUpperCase();
    const mathProofs = new Map();
    const allowedMathTags = new Set(["MATH","SEMANTICS","ANNOTATION","MROW","MI","MN","MO","MSUP","MSUB",
      "MSUBSUP","MFRAC","MSQRT","MROOT","MUNDER","MOVER","MUNDEROVER","MTABLE","MTR","MTD","MTEXT",
      "MSPACE","MSTYLE","MFENCED","MENCLOSE","MPADDED","MPHANTOM","MMULTISCRIPTS","MPRESCRIPTS","NONE"]);
    const safeKatexMath = wrapper => {
      if (!wrapper?.isConnected || !visible(wrapper) || !wrapper.matches?.(".katex")
          || wrapper.getAttribute("class")!=="katex"
          || wrapper.getAttributeNames().some(name=>name!=="class")
          || wrapper.children.length!==2) return null;
      const [mathml,html]=[...wrapper.children];
      if (tag(mathml)!=="SPAN" || mathml.getAttribute("class")!=="katex-mathml"
          || mathml.getAttributeNames().some(name=>name!=="class")
          || tag(html)!=="SPAN" || html.getAttribute("class")!=="katex-html"
          || html.getAttribute("aria-hidden")!=="true"
          || html.getAttributeNames().some(name=>!["class","aria-hidden"].includes(name))
          || mathml.children.length!==1) return null;
      const math=mathml.children[0];
      if (tag(math)!=="MATH" || math.getAttribute("xmlns")!=="http://www.w3.org/1998/Math/MathML"
          || math.getAttributeNames().some(name=>!["xmlns","display"].includes(name))
          || math.children.length!==1 || math.querySelectorAll("math").length!==0) return null;
      const semantics=math.children[0];
      if (tag(semantics)!=="SEMANTICS" || semantics.getAttributeNames().length!==0
          || semantics.children.length!==2 || tag(semantics.children[0])!=="MROW"
          || tag(semantics.children[1])!=="ANNOTATION") return null;
      const annotation=semantics.children[1];
      if (annotation.getAttribute("encoding")!=="application/x-tex"
          || annotation.getAttributeNames().length!==1 || annotation.children.length!==0) return null;
      const nodes=[math,...math.querySelectorAll("*")];
      if (nodes.length>96 || nodes.some(node=>!allowedMathTags.has(tag(node))
          || [...node.getAttributeNames()].some(name=>/^on/i.test(name)))) return null;
      const tex=String(annotation.textContent||"").trim();
      if (!tex || tex.length>220 || /[\u0000-\u001f\u007f<>]/.test(tex)
          || /\\(?:html|href|url|includegraphics|require|def|newcommand|renewcommand|gdef|global|write|input|include|openout|read|catcode|special|htmlId|htmlClass|htmlStyle|htmlData)\b/i.test(tex)) return null;
      const display=math.getAttribute("display")==="block" || !!wrapper.closest?.(".katex-display");
      return {tex,display,markdown:display ? "\\["+tex+"\\]" : "\\("+tex+"\\)"};
    };
    const katexWrappers=[...scope.querySelectorAll(".katex")];
    const mathNodes=[...scope.querySelectorAll("math")];
    if (katexWrappers.length!==mathNodes.length || katexWrappers.length>8)
      return rejectCoverage("structured-coverage-math-identity");
    for (const wrapper of katexWrappers) {
      const proof=safeKatexMath(wrapper);
      if (!proof) return rejectCoverage("structured-coverage-math-unsafe");
      mathProofs.set(wrapper,proof);
    }
    const namedControls = new Map([
      ["Enable word wrap","text-overflow-light-20"],["Copy code","square-on-square-light-20"],
      ["Run code","play-light-20"],["Scroll to bottom","arrow-down-lg-light-20"],
    ]);
    for (const widget of scope.querySelectorAll(widgetSelector)) {
      if (widgets.size>=4 || tag(widget)!=="DIV" || widget.getAttributeNames().length!==1 || !widgetVisible(widget)
          || !candidate.contains(widget)) return rejectCoverage("structured-coverage-widget-geometry");
      const response=exactOne(scope,"[data-dil-response]");
      if (!response || widget.parentElement!==response || !widgetVisible(response)) return rejectCoverage("structured-coverage-widget-owner");
      const outer=exactOne(widget,"[data-chatgpt-copy-code]");
      const inner=exactOne(widget,"[data-code-block='true']");
      const editor=exactOne(widget,".cm-editor");
      const content=exactOne(widget,".cm-content");
      if ([outer,inner,editor,content].some(node=>tag(node)!=="DIV" || !widgetVisible(node))
          || !outer.contains(inner) || !inner.contains(editor) || !editor.contains(content)
          || outer.getAttributeNames().some(name=>!["class","data-chatgpt-copy-code","data-language"].includes(name))
          || inner.getAttributeNames().some(name=>!["class","data-code-block","data-language","data-markdown-copy","data-search-result-target","data-theme"].includes(name))
          || editor.getAttributeNames().some(name=>name!=="class")
          || content.getAttributeNames().some(name=>!["class","role","aria-label","aria-multiline",
            "autocapitalize","autocorrect","contenteditable","data-language","spellcheck","style","translate","writingsuggestions"].includes(name))
          || content.getAttribute("contenteditable")!=="true"
          || content.getAttribute("aria-label")!=="Edit code"
          || content.getAttribute("role")!=="textbox"
          || content.getAttribute("aria-multiline")!=="true"
          || inner.getAttribute("data-markdown-copy")!=="code-block") return rejectCoverage("structured-coverage-widget-editor-identity");
      const [announced,scrollport]=[...editor.children];
      if (editor.children.length!==2 || tag(announced)!=="DIV"
          || announced.getAttribute("class")!=="cm-announced"
          || announced.getAttribute("aria-live")!=="polite"
          || announced.getAttributeNames().length!==2 || announced.childNodes.length!==0
          || tag(scrollport)!=="DIV" || !widgetVisible(scrollport)
          || scrollport.getAttribute("class")!=="cm-scroller chatgpt-code-scrollport"
          || scrollport.getAttribute("tabindex")!=="-1" || scrollport.getAttributeNames().length!==2
          || scrollport.children.length!==1 || scrollport.children[0]!==content
          || [...scrollport.childNodes].some(node=>node.nodeType===Node.TEXT_NODE && normalize(node.nodeValue))
          || [...editor.childNodes].some(node=>node.nodeType===Node.TEXT_NODE && normalize(node.nodeValue)))
        return rejectCoverage("structured-coverage-widget-editor-shape");
      const language=outer.getAttribute("data-language");
      if (!language || !/^[A-Za-z0-9_+.#-]{1,32}$/.test(language)
          || inner.getAttribute("data-language")!==language
          || content.getAttribute("data-language")!==language) return rejectCoverage("structured-coverage-widget-language");
      const lines=[...content.children];
      const allLines=[...content.querySelectorAll(".cm-line")];
      if (!lines.length || lines.length>64 || lines.length!==allLines.length
          || lines.some((line,i)=>line!==allLines[i] || tag(line)!=="DIV" || !widgetVisible(line))
          || [...content.childNodes].some(node=>node.nodeType===Node.TEXT_NODE && normalize(node.nodeValue)))
        return rejectCoverage("structured-coverage-widget-line-shape");
      let lineNodes=0;
      const values=[];
      for (const line of lines) {
        const units=[];
        const scan=node=>{
          if (++lineNodes>500) return false;
          if (node.nodeType===Node.TEXT_NODE) {
            const value=String(node.nodeValue||"");
            if (/[\r\n\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/.test(value)) return false;
            units.push(value);
            return true;
          }
          if (node.nodeType!==Node.ELEMENT_NODE || (node!==line && tag(node)!=="SPAN")
              || !widgetVisible(node) || node.getAttributeNames().some(name=>name!=="class")) return false;
          return [...node.childNodes].every(scan);
        };
        if (!scan(line)) return rejectCoverage("structured-coverage-widget-line-content");
        values.push(units.join(""));
      }
      const body=values.join("\n");
      if (!body.trim() || body.length>220 || outer.getAttribute("data-chatgpt-copy-code")!==body) return rejectCoverage("structured-coverage-widget-copy-text");
      const ticks="\x60".repeat(Math.max(3,...[...body.matchAll(/\x60+/g)].map(hit=>hit[0].length+1)));
      const markdown=ticks+language+"\n"+body+"\n"+ticks;
      const controls=new Map();
      for (const button of widget.querySelectorAll("button")) {
        if (tag(button)!=="BUTTON" || !outer.contains(button) || editor.contains(button)
            || button.parentElement?.closest("button,[role='button']")) return rejectCoverage("structured-coverage-widget-control-owner");
        const aria=button.getAttribute("aria-label"), title=button.getAttribute("title");
        const label=aria||title;
        if (!namedControls.has(label) || (aria!==null && aria!==label) || (title!==null && title!==label)
            || controls.has(label) || button.getAttribute("form")!==null
            || button.getAttribute("formaction")!==null || button.getAttribute("aria-controls")!==null
            || button.getAttribute("aria-labelledby")!==null || button.getAttribute("aria-describedby")!==null
            || button.getAttribute("aria-haspopup")!==null
            || (button.getAttribute("type")!==null && button.getAttribute("type")!=="button")
            || (button.getAttribute("role")!==null && button.getAttribute("role")!=="button")
            || (button.getAttribute("aria-pressed")!==null
                && (label!=="Enable word wrap" || !/^(true|false)$/.test(button.getAttribute("aria-pressed")))))
          return rejectCoverage("structured-coverage-widget-control-label");
        if (label==="Scroll to bottom") {
          if (button.getAttribute("aria-hidden")!=="true" || button.getAttribute("tabindex")!=="-1") return rejectCoverage("structured-coverage-widget-control-visibility");
        } else if (!widgetVisible(button)) return rejectCoverage("structured-coverage-widget-control-visibility");
        const buttonText=normalize(button.textContent);
        // The native Run code control has an observed compact display
        // spelling: exact accessible label, exact metadata, one decorative
        // SVG followed by a single direct "Run" text node. This is not a
        // generic label alias; the existing icon and toolbar proof below
        // must still pass before we can account for this local chrome.
        const compactRun = label==="Run code" && aria==="Run code" && title===null
          && buttonText==="Run" && button.getAttribute("type")==="button"
          && button.getAttributeNames().length===4
          && button.getAttributeNames().every(name=>["aria-label","class","data-state","type"].includes(name))
          && button.childNodes.length===2 && button.children.length===1
          && button.children[0]===button.childNodes[0] && tag(button.childNodes[0])==="SVG"
          && button.childNodes[1].nodeType===Node.TEXT_NODE
          && String(button.childNodes[1].nodeValue||"").trim()==="Run";
        if (buttonText && buttonText!==label && !compactRun)
          return rejectCoverage("structured-coverage-widget-control-label");
        const nested=[...button.querySelectorAll("*")];
        const svgs=nested.filter(node=>tag(node)==="SVG");
        const uses=nested.filter(node=>tag(node)==="USE");
        if (nested.length>20 || svgs.length!==1 || uses.length!==1
            || uses[0].parentElement!==svgs[0] || svgs[0].children.length!==1
            || uses[0].childNodes.length!==0
            || nested.some(node=>tag(node)==="SPAN" && node.closest("svg,use"))
            || svgs[0].getAttribute("aria-hidden")!=="true"
            || svgs[0].getAttribute("focusable")!=="false"
            || normalize(svgs[0].textContent) || normalize(uses[0].textContent)
            || nested.some(node=>!["SPAN","SVG","USE"].includes(tag(node)))
            || button.getAttributeNames().some(name=>/^on/i.test(name))) return rejectCoverage("structured-coverage-widget-icon-shape");
        const allowedSvgAttrs=new Set(["aria-hidden","class","focusable","height","viewBox","width","xmlns"]);
        const allowedUseAttrs=new Set(["class","fill","href"]);
        if (svgs[0].getAttributeNames().some(name=>!allowedSvgAttrs.has(name))
            || uses[0].getAttributeNames().some(name=>!allowedUseAttrs.has(name))
            || nested.some(node=>tag(node)==="SPAN" && node.getAttributeNames()
              .some(name=>!["class","aria-hidden"].includes(name)))) return rejectCoverage("structured-coverage-widget-icon-attributes");
        const href=uses[0].getAttribute("href");
        // Exact same-origin static sprite spelling and exact label/icon
        // pairing from the observed native widget. Never fetch or render
        // the asset; it accounts only for known presentation chrome.
        const sprite=typeof href==="string" && href.match(/^\/cdn\/assets\/startup-v2\/optimized\/assets\/icons-[a-f0-9]{16,64}\.svg#codex-icon-([a-z0-9-]+)$/);
        if (!sprite || sprite[1]!==namedControls.get(label)) return rejectCoverage("structured-coverage-widget-icon-reference");
        controls.set(label,button);
      }
      if (controls.size!==namedControls.size) return rejectCoverage("structured-coverage-widget-control-label");
      const toolbar=exactOne(widget,"[data-code-block-controls]");
      if (tag(toolbar)!=="DIV" || !widgetVisible(toolbar)
          || !outer.contains(toolbar) || editor.contains(toolbar)
          || toolbar.getAttribute("role")!=="presentation"
          || toolbar.getAttributeNames().some(name=>!["class","data-code-block-controls","role"].includes(name))
          || toolbar.children.length!==3
          || !["Enable word wrap","Copy code","Run code"].every(label=>controls.get(label)?.parentElement===toolbar)
          || toolbar.contains(controls.get("Scroll to bottom"))) return rejectCoverage("structured-coverage-widget-toolbar");
      const controlNodes=new Set(controls.values());
      const badges=new Set();
      // The observed native code card has a distinct non-copyable header
      // inside the exact code-block wrapper. Its badge and static code icon
      // are presentation only; do not exempt generic noneditable/SVG markup.
      let codeHeader=null;
      const headerNodes=new Set();
      const headers=[...widget.querySelectorAll("[data-markdown-copy='exclude']")];
      const rejectHeader = reason=>rejectCoverage("structured-coverage-header-"+reason);
      // Exact class spelling is still required. The fixed reason only
      // distinguishes changed ordering/spacing from changed tokens, never
      // discloses the live class value or accepts a different spelling.
      const classMismatch = (actual, expected)=>{
        const tokens=value=>{
          if (typeof value!=="string" || value.length>512) return null;
          const parts=value.split(/\s+/).filter(Boolean);
          return parts.length<=64 ? parts.sort().join(" ") : null;
        };
        const actualTokens=tokens(actual), expectedTokens=tokens(expected);
        return actualTokens!==null && actualTokens===expectedTokens ? "class-order" : "class-tokens";
      };
      if (headers.length) {
        if (headers.length!==1) return rejectHeader("count");
        const header=headers[0];
        const headerClass="flex items-center font-sans text-sm select-none gap-2 KWWActt8 min-h-12 py-1.5 ps-4 pe-1.5 font-medium text-default md:ps-5 sticky z-10 RZfVQhuH";
        if (tag(header)!=="DIV") return rejectHeader("tag");
        if (header.parentElement!==inner) return rejectHeader("parent");
        if (!widgetVisible(header)) return rejectHeader("visibility");
        if (header.getAttribute("contenteditable")!=="false") return rejectHeader("editable");
        if (header.getAttribute("class")!==headerClass)
          return rejectHeader(classMismatch(header.getAttribute("class"),headerClass));
        if (header.getAttributeNames().length!==3
            || header.getAttributeNames().some(name=>!["data-markdown-copy","contenteditable","class"].includes(name)))
          return rejectHeader("attributes");
        if (header.children.length!==3) return rejectHeader("element-count");
        if (header.childNodes.length!==3) return rejectHeader("node-count");
        const [icon,badge,toolbarWrapper]=[...header.children];
        if (header.childNodes[0]!==icon || header.childNodes[1]!==badge || header.childNodes[2]!==toolbarWrapper)
          return rejectHeader("child-order");
        if (tag(icon)!=="SVG") return rejectHeader("icon-tag");
        if (icon.children.length!==1 || icon.childNodes.length!==1) return rejectHeader("icon-shape");
        if (icon.getAttributeNames().length!==7
            || icon.getAttributeNames().some(name=>!["aria-hidden","class","focusable","height","viewBox","width","xmlns"].includes(name)))
          return rejectHeader("icon-attributes");
        if (icon.getAttribute("aria-hidden")!=="true") return rejectHeader("icon-aria");
        if (icon.getAttribute("class")!=="X4VkKCza") return rejectHeader("icon-class");
        if (icon.getAttribute("focusable")!=="false") return rejectHeader("icon-focus");
        if (icon.getAttribute("height")!=="20" || icon.getAttribute("width")!=="20"
            || icon.getAttribute("viewBox")!=="0 0 20 20") return rejectHeader("icon-dimensions");
        if (icon.getAttribute("xmlns")!=="http://www.w3.org/2000/svg") return rejectHeader("icon-namespace");
        if (tag(badge)!=="DIV") return rejectHeader("badge-tag");
        if (!widgetVisible(badge)) return rejectHeader("badge-visibility");
        if (badge.getAttributeNames().length!==1) return rejectHeader("badge-attributes");
        const badgeClass="min-w-0 truncate flex-1";
        if (badge.getAttribute("class")!==badgeClass)
          return rejectHeader("badge-"+classMismatch(badge.getAttribute("class"),badgeClass));
        if (badge.childNodes.length!==1 || badge.childNodes[0].nodeType!==Node.TEXT_NODE)
          return rejectHeader("badge-text-shape");
        if (String(badge.childNodes[0].nodeValue||"").trim().toLowerCase()!==language.toLowerCase())
          return rejectHeader("badge-language");
        if (tag(toolbarWrapper)!=="DIV") return rejectHeader("toolbar-tag");
        if (!widgetVisible(toolbarWrapper)) return rejectHeader("toolbar-visibility");
        if (toolbarWrapper.getAttributeNames().length!==1) return rejectHeader("toolbar-attributes");
        const toolbarClass="ms-auto flex items-center min-w-0 max-w-full";
        if (toolbarWrapper.getAttribute("class")!==toolbarClass)
          return rejectHeader("toolbar-"+classMismatch(toolbarWrapper.getAttribute("class"),toolbarClass));
        if (toolbarWrapper.childNodes.length!==1 || toolbarWrapper.children.length!==1)
          return rejectHeader("toolbar-shape");
        if (toolbarWrapper.childNodes[0]!==toolbar || toolbar.parentElement!==toolbarWrapper)
          return rejectHeader("toolbar-placement");
        if (toolbar.getAttribute("data-code-block-controls")!=="true")
          return rejectHeader("toolbar-marker");
        const use=icon.children[0];
        if (tag(use)!=="USE" || icon.childNodes[0]!==use || use.childNodes.length!==0)
          return rejectHeader("use-shape");
        if (use.getAttributeNames().length!==3 || use.getAttributeNames().some(name=>!["class","fill","href"].includes(name)))
          return rejectHeader("use-attributes");
        if (use.getAttribute("class")!=="select-none" || use.getAttribute("fill")!=="currentColor")
          return rejectHeader("use-presentation");
        if (!/^\/cdn\/assets\/startup-v2\/optimized\/assets\/icons-[a-f0-9]{16,64}\.svg#codex-icon-code-light-20$/.test(use.getAttribute("href")||""))
          return rejectHeader("use-reference");
        codeHeader=header;
        for (const node of [header,icon,use,badge,toolbarWrapper]) headerNodes.add(node);
        badges.add(badge);
      }
      const specializedNodes=new Set([outer,inner,editor,scrollport,toolbar]);
      const genericWrapperAttrs=new Set(["class","style","data-editor-search-surface","dir","aria-hidden"]);
      // The exact widget is already request-scoped. Observe only finite
      // shape categories for a node already rejected by visible(); never
      // emit DOM names beyond DIV/SPAN, class strings, attrs or text.
      const observeInvisibleWrapper = node => {
        const parent=node.parentElement;
        const observation={
          tag:tag(node)==="DIV" ? "div" : "span",
          box:"unavailable",display:"unavailable",ancestry:"unavailable",
          children:"unavailable",attrs:"unavailable",class_kind:"unavailable",
          owner:parent===widget ? "widget" : parent===outer ? "outer" : parent===inner ? "inner"
            : parent===editor ? "editor" : parent===scrollport ? "scrollport"
            : parent===codeHeader ? "header" : parent===toolbar ? "toolbar"
            : widget.contains(parent) ? "local" : "outside",
        };
        try {
          const rect=node.getBoundingClientRect();
          const w=rect?.width,h=rect?.height;
          observation.box=typeof w!=="number" || typeof h!=="number" || !Number.isFinite(w) || !Number.isFinite(h)
            || w<0 || h<0 ? "invalid" : w===0 && h===0 ? "zero-both" : w===0 ? "zero-width"
            : h===0 ? "zero-height" : "positive";
        } catch (_) {}
        try {
          const display=getComputedStyle(node).display;
          observation.display=["none","contents","block","inline","inline-block","flex","inline-flex","grid","inline-grid"].includes(display)
            ? display : "other";
          // visible() has already rejected the node. Distinguish hidden
          // ancestry from a mere empty geometry without widening scope.
          observation.ancestry="scope";
          let depth=0;
          for (let cursor=node; cursor && scope.contains(cursor) && depth<64; cursor=cursor.parentElement,depth++) {
            const style=getComputedStyle(cursor);
            if (cursor.matches("[hidden],[aria-hidden='true']")) {observation.ancestry="hidden-or-aria";break;}
            if (style.display==="none") {observation.ancestry="display-none";break;}
            if (style.visibility!=="visible") {observation.ancestry="visibility";break;}
            if (style.contentVisibility==="hidden") {observation.ancestry="content-visibility";break;}
            if (!Number.isFinite(Number(style.opacity)) || Number(style.opacity)<=0) {observation.ancestry="opacity";break;}
            if (cursor===scope) {observation.ancestry="clear";break;}
          }
        } catch (_) {
          observation.ancestry="unavailable";
        }
        try {
          const children=node.childNodes;
          if (children.length>64) observation.children="over-budget";
          else {
            const parts=[...children];
            observation.children=parts.length===0 && node.textContent==="" ? "empty"
              : parts.some(child=>child.nodeType===Node.ELEMENT_NODE) ? "element"
              : parts.some(child=>child.nodeType!==Node.TEXT_NODE) ? "other"
              : parts.some(child=>String(child.nodeValue||"").length>4096) ? "over-budget"
              : parts.some(child=>String(child.nodeValue||"").trim()) ? "text" : "whitespace";
          }
        } catch (_) {}
        try {
          const attrs=node.getAttributeNames(), cls=node.getAttribute("class");
          const knownClasses=new Set([
            "cm-announced","cm-editor","cm-scroller chatgpt-code-scrollport",
            "min-w-0 truncate flex-1","ms-auto flex items-center min-w-0 max-w-full",
            "flex items-center font-sans text-sm select-none gap-2 KWWActt8 min-h-12 py-1.5 ps-4 pe-1.5 font-medium text-default md:ps-5 sticky z-10 RZfVQhuH",
          ]);
          observation.class_kind=cls===null ? "absent" : cls==="" ? "empty" : cls.length<=512 && knownClasses.has(cls) ? "known-exact" : "unknown";
          observation.attrs=attrs.length>32 ? "over-budget" : attrs.length===0 ? "none"
            : node.matches("[contenteditable],[role],[data-message-author-role],[data-conversation-role],[data-chatgpt-selection-message-id],[data-dil-message-id],[data-client-defined-widget]")
              ? "forbidden"
            : attrs.some(name=>!genericWrapperAttrs.has(name))
              || (node.getAttribute("data-editor-search-surface")!==null && tag(node)!=="DIV")
              || (node.getAttribute("dir")!==null && node.getAttribute("dir")!=="ltr")
              || (node.getAttribute("aria-hidden")!==null && node.getAttribute("aria-hidden")!=="false")
              ? "unknown" : "generic-allowed";
        } catch (_) {}
        // The only deeper diagnostic is for the exact previously observed
        // direct hidden empty DIV shape. Keep rejecting it; an unknown
        // attribute or hidden ancestor is not proof of inert decoration.
        if (codeHeader && observation.tag==="div" && observation.box==="zero-both"
            && observation.display==="none" && observation.ancestry==="hidden-or-aria"
            && observation.children==="empty" && observation.attrs==="unknown"
            && observation.class_kind==="absent" && observation.owner==="widget") {
          const detail={hidden_origin:"unavailable",attr_shape:"unavailable",parent_ancestry:"unavailable"};
          try {
            const hiddenKind=element=>{
              const hidden=element.getAttribute("hidden")!==null;
              const aria=element.getAttribute("aria-hidden")==="true";
              return hidden && aria ? "both" : hidden ? "hidden" : aria ? "aria" : "";
            };
            const self=hiddenKind(node);
            detail.hidden_origin=self ? "self-"+self : "none";
            if (!self) {
              let depth=0;
              for (let cursor=parent; cursor && scope.contains(cursor) && depth<64; cursor=cursor.parentElement,depth++) {
                const kind=hiddenKind(cursor);
                if (kind) {detail.hidden_origin="ancestor-"+kind;break;}
                if (cursor===scope) break;
              }
            }
          } catch (_) {}
          try {
            detail.parent_ancestry="scope";
            let depth=0;
            for (let cursor=parent; cursor && scope.contains(cursor) && depth<64; cursor=cursor.parentElement,depth++) {
              const style=getComputedStyle(cursor);
              if (cursor.matches("[hidden],[aria-hidden='true']")) {detail.parent_ancestry="hidden-or-aria";break;}
              if (style.display==="none") {detail.parent_ancestry="display-none";break;}
              if (style.visibility!=="visible") {detail.parent_ancestry="visibility";break;}
              if (style.contentVisibility==="hidden") {detail.parent_ancestry="content-visibility";break;}
              if (!Number.isFinite(Number(style.opacity)) || Number(style.opacity)<=0) {detail.parent_ancestry="opacity";break;}
              if (cursor===scope) {detail.parent_ancestry="clear";break;}
            }
          } catch (_) {detail.parent_ancestry="unavailable";}
          try {
            const attrs=node.getAttributeNames();
            const exact=names=>attrs.length===names.length && attrs.every(name=>names.includes(name));
            const hidden=node.getAttribute("hidden"), aria=node.getAttribute("aria-hidden");
            const knownHidden=hidden==="" || hidden==="hidden";
            const knownAria=aria==="true";
            const style=node.getAttribute("style");
            const knownStyle=["display:none","display:none;","display: none","display: none;"].includes(style);
            // Do not export arbitrary attribute names or values. Separate
            // potential behavior/identity indicators from exactly known
            // singleton/pair/triple spellings and all unknown combinations.
            if (attrs.length>32) detail.attr_shape="over-budget";
            else if (attrs.some(name=>/^on/i.test(name))) detail.attr_shape="forbidden-event";
            else if (attrs.some(name=>["id","data-testid","data-message-id","data-message-author-role","data-conversation-role",
              "data-chatgpt-selection-message-id","data-chatgpt-search-message-ids","data-dil-message-id","data-client-defined-widget"].includes(name)))
              detail.attr_shape="forbidden-identity";
            else if (attrs.some(name=>["role","contenteditable","tabindex","href","src","action","form","formaction","for",
              "name","value","autofocus","draggable","aria-label","aria-labelledby","aria-describedby","aria-controls","aria-haspopup"].includes(name)))
              detail.attr_shape="forbidden-interactive";
            else if (exact(["hidden"])) detail.attr_shape=hidden==="" ? "hidden-only-empty" : hidden==="hidden" ? "hidden-only-keyword" : "hidden-only-other";
            else if (exact(["aria-hidden"])) detail.attr_shape=knownAria ? "aria-only-true" : "aria-only-other";
            else if (exact(["hidden","aria-hidden"])) detail.attr_shape=knownHidden && knownAria ? "hidden-aria-pair" : "hidden-aria-other";
            else if (exact(["hidden","style"])) detail.attr_shape=knownHidden && knownStyle ? "hidden-style-pair" : "hidden-style-other";
            else if (exact(["aria-hidden","style"])) detail.attr_shape=knownAria && knownStyle ? "aria-style-pair" : "aria-style-other";
            else if (exact(["hidden","aria-hidden","style"])) detail.attr_shape=knownHidden && knownAria && knownStyle ? "hidden-aria-style" : "hidden-aria-style-other";
            else detail.attr_shape=attrs.length===0 ? "none" : attrs.length===1 ? "other-single" : "other-multiple";
          } catch (_) {}
          observation.hidden_detail=detail;
        }
        return observation;
      };
      const all=[...widget.querySelectorAll("*")];
      if (all.length>700) return rejectCoverage("structured-coverage-bounds");
      // Actual same-request evidence established exactly one direct
      // widget child as a non-rendering empty DIV with only hidden="".
      // Account for that single node only after the complete native code
      // header/widget proof. Never accept arbitrary hidden wrappers, CSS
      // display:contents, children, text, attributes or hidden ancestry.
      let inertHiddenDecoration=null;
      if (codeHeader) {
        try {
          const hiddenChildren=[...widget.children].filter(node=>node.getAttribute("hidden")!==null);
          const hidden=hiddenChildren.length===1 ? hiddenChildren[0] : null;
          if (hidden?.isConnected && tag(hidden)==="DIV" && hidden.parentElement===widget
              && scope.contains(hidden) && candidate.contains(hidden)
              && hidden.getAttribute("hidden")==="" && hidden.getAttributeNames().length===1
              && hidden.getAttributeNames()[0]==="hidden"
              && hidden.childNodes.length===0 && hidden.textContent==="" && widgetVisible(widget)) {
            const rect=hidden.getBoundingClientRect();
            if (rect?.width===0 && rect?.height===0 && getComputedStyle(hidden).display==="none")
              inertHiddenDecoration=hidden;
          }
        } catch (_) {}
      }
      for (const node of all) {
        if (content.contains(node) || node===announced || headerNodes.has(node) || node===inertHiddenDecoration) continue;
        const control=node.closest("button");
        if (control) {
          if (!controlNodes.has(control)) return rejectCoverage("structured-coverage-widget-control-owner");
          continue;
        }
        const rejectWrapper=(reason,observation=null)=>rejectCoverage((codeHeader
          ? "structured-coverage-widget-wrapper-" : "structured-coverage-header-absent-wrapper-")+reason,"",observation);
        if (!["DIV","SPAN"].includes(tag(node))) return rejectWrapper("tag");
        let wrapperVisibility="";
        if (!widgetVisible(node,reason=>{wrapperVisibility=reason;})) return rejectWrapper(wrapperVisibility,
          wrapperVisibility==="node-not-visible" ? observeInvisibleWrapper(node) : null);
        if (node.matches("[contenteditable],[data-message-author-role],[data-conversation-role],[data-chatgpt-selection-message-id],[data-dil-message-id],[data-client-defined-widget]"))
          return rejectWrapper("identity");
        if (node!==editor && node.matches(".cm-editor,.monaco-editor")) return rejectWrapper("editor");
        if (node!==toolbar && node.getAttribute("role")!==null) return rejectWrapper("role");
        if (!specializedNodes.has(node) && (node.getAttributeNames().some(name=>!genericWrapperAttrs.has(name))
            || (node.getAttribute("data-editor-search-surface")!==null && tag(node)!=="DIV")
            || (node.getAttribute("dir")!==null && node.getAttribute("dir")!=="ltr")
            || (node.getAttribute("aria-hidden")!==null && node.getAttribute("aria-hidden")!=="false"))) return rejectCoverage("structured-coverage-widget-wrapper-attributes");
        // A plain language badge is safe only on a separate local header
        // branch with this widget's known controls and no editor/response.
        if (tag(node)==="SPAN" && normalize(node.textContent)) {
          if (normalize(node.textContent).toLowerCase()!==language.toLowerCase()
              || node.children.length || node.parentElement?.contains(editor)
              || ![...controlNodes].some(button=>node.parentElement?.contains(button))
              || badges.size) return rejectCoverage("structured-coverage-widget-language-badge");
          badges.add(node);
        }
      }
      // Reject omitted text even in generic DIV chrome and hidden nodes;
      // permitted text belongs only to exact code lines, one badge or a
      // positively identified local control. No DOM mutation or click.
      const pending=[widget];
      let scanned=0;
      while (pending.length) {
        const node=pending.pop();
        if (++scanned>1500) return rejectCoverage("structured-coverage-bounds");
        if (node.nodeType===Node.TEXT_NODE) {
          if (normalize(node.nodeValue) && !content.contains(node)
              && !controlNodes.has(node.parentElement?.closest("button"))
              && !badges.has(node.parentElement)) return rejectCoverage("structured-coverage-widget-uncovered-text");
        } else if (node.childNodes) pending.push(...node.childNodes);
      }
      if (widget.querySelector("a,form,input,textarea,select,img,picture,iframe,canvas,video,audio,object,embed,script,style,math,.katex,.monaco-editor,[role='dialog'],[role='menu']"))
        return rejectCoverage("structured-coverage-widget-unsupported");
      if ([...widget.querySelectorAll("[contenteditable]")].some(node=>node!==content && node!==codeHeader))
        return rejectCoverage("structured-coverage-widget-unsupported");
      widgets.set(widget,{language,body,markdown});
      editorExceptions.add(editor);
      editorExceptions.add(content);
    }
    if ([...scope.querySelectorAll(unsupported)].some(node=>!editorExceptions.has(node))
        || [...scope.querySelectorAll("strong,b")].some(node => !node.closest("h1,h2,h3,h4,h5,h6")))
      return rejectCoverage("structured-coverage-semantic-unsupported");
    const structural = [...scope.querySelectorAll(blockSelector)].filter(visible)
      .filter(node => !node.parentElement?.closest("pre,table,blockquote,ul,ol,"+widgetSelector));
    const listRoots=[...scope.querySelectorAll("ul,ol")].filter(node=>!node.parentElement?.closest("ul,ol"));
    const listItems=[...scope.querySelectorAll("li")];
    if (listItems.some(item=>!["UL","OL"].includes(tag(item.parentElement))))
      return rejectCoverage("structured-coverage-list-shape");
    if (listRoots.some(root=>!structural.includes(root)))
      return rejectCoverage("structured-coverage-list-scope");
    const listOnly=structural.length===1 && /^(UL|OL)$/.test(tag(structural[0])) && listItems.length>=3;
    const plainText=normalize(scope.innerText||scope.textContent||"");
    const plainTags=[...scope.querySelectorAll("*")].map(tag);
    const compactPlain=(structural.length===0 || (structural.length===1 && tag(structural[0])==="P"))
      && !mathProofs.size && plainText.length>=3 && plainText.length<=180
      && !/[\\r\\n]/.test(plainText)
      && plainText===normalize(scope.textContent||"")
      && plainTags.every(name=>["DIV","SPAN","P","STRONG","B","EM"].includes(name));
    if ((structural.length < 2 && !listOnly && !compactPlain) || structural.length > 24
        || !structural.every(node => candidate.contains(node))
        || (!compactPlain && !structural.some(node => widgets.has(node) || /^(H[1-6]|TABLE|PRE|BLOCKQUOTE|UL|OL)$/.test(node.tagName)))) return rejectCoverage("structured-coverage-block-scope");
    // Text outside a structural block can be an omitted answer component.
    // The only permitted visible exception is local code chrome inside a
    // wrapper that contains exactly one PRE and no other response blocks.
    const codeLanguage = pre => {
      const code = pre.querySelector("code");
      const labels = [code?.getAttribute("data-language"), pre.getAttribute("data-language"),
        code?.className, pre.className].filter(Boolean).join(" ");
      return labels.match(/(?:language-|lang-)([A-Za-z0-9_+.#-]+)/i)?.[1] || "";
    };
    const localCodeChrome = element => {
      const button = element?.closest("button");
      const badge = !button ? element?.closest("span") : null;
      const control = button || badge;
      if (!control || !scope.contains(control)) return false;
      for (let ancestor = control.parentElement; ancestor && ancestor !== scope;
           ancestor = ancestor.parentElement) {
        const owned = structural.filter(block => ancestor.contains(block));
        if (owned.length === 1 && owned[0].tagName === "PRE") {
          if (button) return true;
          const pre = owned[0], language = codeLanguage(pre);
          // A language badge is code chrome only when it matches the
          // independently authored language attribute/class and sits in a
          // distinct pre-code header branch with actual controls. Never
          // discard a generic span just because a PRE is nearby.
          if (!language || normalize(badge.textContent).toLowerCase() !== language.toLowerCase()
              || pre.contains(badge) || !turnFollows(badge,pre)) return false;
          for (let header = badge.parentElement; header && header !== ancestor; header = header.parentElement) {
            if (header.contains(pre)) return false;
            if (header.querySelector("button")) return true;
          }
          return false;
        }
        if (owned.length > 1) return false;
      }
      return false;
    };
    const pending = [scope];
    let scanned = 0;
    while (pending.length) {
      const node = pending.pop();
      if (++scanned > 1200) return rejectCoverage("structured-coverage-bounds");
      if (widgets.has(node)) continue;
      if (node.nodeType === Node.TEXT_NODE) {
        const parent = node.parentElement;
        if (normalize(node.nodeValue) && parent && visible(parent)
            && !structural.some(block => block.contains(node))
            && !localCodeChrome(parent) && !compactPlain) return rejectCoverage("structured-coverage-uncovered-text");
      } else if (node !== scope && node.nodeType === Node.ELEMENT_NODE
          && node.matches("button") && !localCodeChrome(node)) return rejectCoverage("structured-coverage-unowned-control");
      else if (node.childNodes) pending.push(...node.childNodes);
    }
    const richInlineText = node => {
      if (node?.nodeType===Node.TEXT_NODE)
        return String(node.nodeValue||"").replace(/[\u200B-\u200D\uFEFF]/g,"");
      if (node?.nodeType!==Node.ELEMENT_NODE) return "";
      if (node.matches?.(".katex")) return mathProofs.get(node)?.markdown ?? null;
      if (tag(node)==="MATH" || tag(node)==="SVG") return null;
      const parts=[...node.childNodes].map(richInlineText);
      return parts.some(part=>part===null) ? null : parts.join("");
    };
    const clean = node => {
      const value=richInlineText(node);
      return value===null ? null : String(value).replace(/\u00a0/g," ").replace(/[\t\f\v ]+/g," ").trim();
    };
    const chunks = [];
    const anchors = [];
    const codeDocuments = [];
    if (compactPlain && structural.length===0) {
      const value=clean(scope);
      if (value===null || value!==plainText || !value) return rejectCoverage("structured-coverage-plain-text");
      chunks.push(value);
      anchors.push(normalize(value));
    }
    const headingInline = node => {
      if (node.nodeType === Node.TEXT_NODE) return String(node.nodeValue || "")
        .replace(/[\u200B-\u200D\uFEFF]/g, "").replace(/\u00a0/g, " ").replace(/[\t\f\v ]+/g, " ");
      if (node.nodeType===Node.ELEMENT_NODE && node.matches?.(".katex"))
        return mathProofs.get(node)?.markdown ?? null;
      if (node.nodeType===Node.ELEMENT_NODE && /^(MATH|SVG)$/.test(tag(node))) return null;
      if (node.nodeType !== Node.ELEMENT_NODE || !/^(SPAN|STRONG|B|H[1-6])$/.test(node.tagName)) return null;
      const parts = [...node.childNodes].map(headingInline);
      if (parts.some(part => part===null)) return null;
      const text = parts.join("");
      return /^(STRONG|B)$/.test(node.tagName) ? (text.trim() ? "**"+text.trim()+"**" : "") : text;
    };
    const listVisible = node => {
      if (!node?.isConnected || !visible(node) || node.matches("[hidden],[aria-hidden='true']")) return false;
      if (node.getAttributeNames().some(name=>name!=="class")) return false;
      const className=String(node.getAttribute("class")||"");
      if (/\b(?:hidden|sr-only|invisible|opacity-0|pointer-events-none)\b/i.test(className)) return false;
      const rect=node.getBoundingClientRect();
      if (!rect || !Number.isFinite(Number(rect.width)) || !Number.isFinite(Number(rect.height))
          || Number(rect.width)<=0 || Number(rect.height)<=0) return false;
      try {
        const style=getComputedStyle(node);
        return style.display!=="none" && style.visibility==="visible"
          && style.contentVisibility!=="hidden" && Number(style.opacity)>0;
      } catch (_) { return false; }
    };
    const collectListItemSegments = (node,state,segments,parentTag="LI") => {
      if (++state.nodes>400) return false;
      if (node.nodeType===Node.TEXT_NODE) {
        const value=String(node.nodeValue||"");
        if (/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/.test(value)) return false;
        if (normalize(value)) segments.push({kind:"text",value});
        return true;
      }
      if (node.nodeType!==Node.ELEMENT_NODE) return false;
      if (node.matches?.(".katex")) {
        const proof=mathProofs.get(node);
        if (!proof) return false;
        segments.push({kind:"text",value:proof.markdown});
        return true;
      }
      const name=tag(node);
      if (/^(MATH|SVG)$/.test(name)) return false;
      if (/^(UL|OL)$/.test(name)) {
        if (/^(P|SPAN)$/.test(parentTag) || !listVisible(node)) return false;
        segments.push({kind:"list",node});
        return true;
      }
      if (!/^(SPAN|P|DIV)$/.test(name) || !listVisible(node)) return false;
      for (const child of node.childNodes) {
        if (!collectListItemSegments(child,state,segments,name)) return false;
      }
      return true;
    };
    const serializeList = (list,depth=0,state={items:0,nodes:0,chars:0}) => {
      if (++state.nodes>400 || depth>4 || !/^(UL|OL)$/.test(tag(list)) || !listVisible(list)) return null;
      const children=[...list.children];
      if (!children.length || children.length>32
          || [...list.childNodes].some(child=>
            (child.nodeType===Node.ELEMENT_NODE && tag(child)!=="LI")
            || (child.nodeType===Node.TEXT_NODE && normalize(child.nodeValue))))
        return null;
      const lines=[];
      for (let index=0;index<children.length;index++) {
        const item=children[index];
        if (++state.nodes>400 || tag(item)!=="LI" || item.parentElement!==list || !listVisible(item)) return null;
        if (++state.items>32) return null;
        const textParts=[],nestedLists=[],segments=[];
        if ([...item.childNodes].some(child=>!collectListItemSegments(child,state,segments,"LI"))) return null;
        let nestedStarted=false;
        for (const segment of segments) {
          if (segment.kind==="text") {
            if (nestedStarted) return null;
            textParts.push(segment.value);
          } else if (segment.kind==="list") {
            nestedStarted=true;
            nestedLists.push(segment.node);
          } else return null;
        }
        const value=normalize(textParts.join(" "));
        if (!value || value.length>220) return null;
        state.chars+=value.length;
        if (state.chars>1024) return null;
        anchors.push(value);
        const marker=tag(list)==="OL" ? String(index+1)+"." : "-";
        lines.push("   ".repeat(depth)+marker+" "+value);
        for (const nested of nestedLists) {
          if (nested.closest("li")!==item || !item.contains(nested)) return null;
          const nestedMarkdown=serializeList(nested,depth+1,state);
          if (!nestedMarkdown) return null;
          lines.push(nestedMarkdown);
        }
      }
      return lines.join("\n");
    };
    for (const block of structural) {
      const tag = block.tagName;
      if (widgets.has(block)) {
        const code=widgets.get(block);
        codeDocuments.push({language:code.language.toLowerCase(),body:code.body});
        chunks.push(code.markdown);
        anchors.push(normalize(code.body));
      } else if (tag === "PRE") {
        const code = block.querySelector("code");
        if (!code || block.querySelectorAll("code").length !== 1) return rejectCoverage("structured-coverage-legacy-code");
        const body = String(code.textContent || "").replace(/\r\n?/g, "\n");
        if (!body.trim() || body.length > 220) return rejectCoverage("structured-coverage-legacy-code");
        const language = codeLanguage(block);
        codeDocuments.push({language:language.toLowerCase(),body});
        const ticks = "`".repeat(Math.max(3, ...[...body.matchAll(/`+/g)].map(hit => hit[0].length + 1)));
        chunks.push(ticks + language + "\n" + body + "\n" + ticks);
        anchors.push(normalize(body));
      } else if (tag === "UL" || tag === "OL") {
        const markdown=serializeList(block);
        if (!markdown) return rejectCoverage("structured-coverage-list-shape");
        chunks.push(markdown);
      } else if (tag === "TABLE") {
        if (block.querySelector("table,caption,[colspan],[rowspan]")) return rejectCoverage("structured-coverage-table-shape");
        const rows = [...block.querySelectorAll("tr")].map(row => [...row.querySelectorAll(":scope > th, :scope > td")]);
        if (!rows.length || !rows[0].length || rows.length > 12 || rows[0].length > 8
            || rows.some(row => row.length !== rows[0].length)) return rejectCoverage("structured-coverage-table-shape");
        const columns = rows[0].map(() => new Set());
        const values = rows.map(row => row.map((cell, index) => {
          const align = String(cell.style?.textAlign || cell.getAttribute("align") || "").trim().toLowerCase();
          if (["left","center","right"].includes(align)) columns[index].add(align);
          const value = clean(cell);
          if (value===null) return null;
          const flattened=value.replace(/\s*\n\s*/g," ");
          if (flattened) anchors.push(normalize(flattened));
          return flattened.replace(/\|/g,"\\|");
        }));
        if (values.some(row=>row.some(value=>value===null))) return rejectCoverage("structured-coverage-table-math-unsafe");
        const markers = columns.map(column => column.size === 1
          ? ({left:":---",center:":---:",right:"---:"})[[...column][0]] : "---");
        const rowText = row => "| " + row.join(" | ") + " |";
        chunks.push([rowText(values[0]), rowText(markers), ...values.slice(1).map(rowText)].join("\n"));
      } else {
        if (block.querySelector("br,pre,table,blockquote,ul,ol")) return rejectCoverage("structured-coverage-prose-shape");
        const value = clean(block);
        if (value===null) return rejectCoverage("structured-coverage-math-unsafe");
        if (!value || /[\r\n]/.test(value)) return rejectCoverage("structured-coverage-prose-shape");
        anchors.push(normalize(value));
        if (tag === "BLOCKQUOTE") {
          const children = [...block.children];
          if (children.length !== 1 || children[0].tagName !== "P") return rejectCoverage("structured-coverage-prose-shape");
          chunks.push("> " + value);
        } else if (/^H[1-6]$/.test(tag)) {
          const inline = headingInline(block);
          if (!inline?.trim()) return rejectCoverage("structured-coverage-prose-shape");
          chunks.push("#".repeat(Number(tag[1])) + " " + inline.trim());
        }
        else if (tag === "P") chunks.push(value);
        else return rejectCoverage("structured-coverage-prose-shape");
      }
    }
    const markdown = chunks.join("\n\n");
    return markdown.length <= 1024 && anchors.length >= (compactPlain ? 1 : 3) && anchors.every(Boolean)
      ? {markdown, anchors, codeDocuments, hasTable:structural.some(block=>block.tagName==="TABLE"),
        hasLists:structural.some(block=>/^(UL|OL)$/.test(block.tagName))}
      : rejectCoverage("structured-coverage-bounds",null);
  }

  function structuredNativeSourceCovers(expected, source) {
    // Canonicalize only Markdown layout whitespace outside literal code,
    // and optional edge/separator spacing on table lines. Preserve every
    // meaningful character and block boundary; a subsequence of network
    // text is never equivalent to the complete native response.
    function canonical(value) {
      const raw = String(value || "").replace(/\r\n?/g, "\n");
      const fenced = [...raw.matchAll(/^(`{3,})([A-Za-z0-9_+.#-]*)[ \t]*\n([\s\S]*?)\n\1[ \t]*$/gm)];
      if (fenced.length !== expected.codeDocuments.length || fenced.some((match,index) =>
        match[2].toLowerCase() !== expected.codeDocuments[index].language
        || match[3] !== expected.codeDocuments[index].body)) return null;
      let cursor = 0;
      const parts = [];
      const prose = value => {
        const text=String(value||"")
          .replace(/\\\[([\s\S]*?)\\\]/g,(_,tex)=>"\u0000math-block:"+normalize(tex)+"\u0000")
          .replace(/\$\$([\s\S]*?)\$\$/g,(_,tex)=>"\u0000math-block:"+normalize(tex)+"\u0000")
          .replace(/\\\(([\s\S]*?)\\\)/g,(_,tex)=>"\u0000math-inline:"+normalize(tex)+"\u0000")
          .replace(/\$([^$\n]+)\$/g,(_,tex)=>"\u0000math-inline:"+normalize(tex)+"\u0000");
        const lines=text.split("\n");
        const listEntries=expected.hasLists ? lines.map(rawLine => {
          const match=rawLine.match(/^([ \t]*)([-+*]|\d{1,3}[.)])[ \t]+(.+)$/);
          if (!match) return null;
          return {
            indent:match[1].replace(/\t/g,"   ").length,
            marker:/^\d/.test(match[2]) ? "ol:"+String(Number.parseInt(match[2],10)) : "ul",
            body:normalize(match[3]),
          };
        }) : lines.map(()=>null);
        const indentLevels=[...new Set(listEntries.filter(Boolean).map(entry=>entry.indent))].sort((a,b)=>a-b);
        for (let index=0;index<lines.length;index++) {
          const entry=listEntries[index];
          if (entry) {
            parts.push(["list",indentLevels.indexOf(entry.indent),entry.marker,entry.body]);
            continue;
          }
          let line=normalize(lines[index]);
          if (!line) continue;
          // Canonical Markdown table cells retain order, internal escaped
          // pipes and alignment markers; only delimiter spacing and an
          // optional leading/trailing delimiter are normalized.
          if (expected.hasTable && line.includes("|") && !/^[#>]/.test(line)) {
            line=line.replace(/\s*(?<!\\)\|\s*/g,"|")
              .replace(/^\|/,"").replace(/(?<!\\)\|$/,"");
          }
          parts.push(["line",line]);
        }
      };
      for (const match of fenced) {
        prose(raw.slice(cursor,match.index));
        parts.push(["code",match[2].toLowerCase(),match[3]]);
        cursor=match.index+match[0].length;
      }
      prose(raw.slice(cursor));
      return JSON.stringify(parts);
    }
    const desired = canonical(expected.markdown);
    return Boolean(desired && canonical(source)===desired);
  }

  function structuredNativeCaptureMatches(proof, value) {
    return Boolean(proof?.expected?.markdown && typeof value === "string"
      && value === proof.expected.markdown);
  }

  // Give an already verified structured candidate time to satisfy the
  // unchanged stability and native ACK gates. One bounded window per exact
  // stream; a changing/repeated candidate cannot renew an expired window.
  function structuredAbortSettlementWindow(previous, streamId, now, hardDeadline) {
    if (!streamId || !Number.isFinite(now) || !Number.isFinite(hardDeadline)) return previous;
    // A later stream may not borrow or renew this request's one qualified
    // settlement opportunity. Normal clean-stream completion is unaffected.
    if (previous) return previous;
    return {streamId, deadlineAt:Math.min(now + 20000,hardDeadline)};
  }

  function structuredAbortSettlementPending(window, candidate, proof, captured, now) {
    return Boolean(window && candidate?.structured && proof && captured
      && candidate.streamId === window.streamId && now < window.deadlineAt
      && candidate.scope === proof.scope
      && candidate.structured.action === proof.action
      && candidate.structured.responseBodyId === proof.responseBodyId
      && candidate.structured.expected.markdown === proof.expected.markdown
      && captured === proof.expected.markdown);
  }

  function structuredNativeAckMatches(active, proof, ack) {
    return Boolean(proof && ack && ack.scope===proof.scope && ack.action===proof.action
      && ack.responseBodyId===proof.responseBodyId
      && ack.markdown===proof.expected.markdown && ack.requestId===active.requestId
      && ack.streamId===active.networkTerminalStreamId && ack.revision===active.nativeRevision
      && ack.hash===active.nativeLastHash && ack.hash);
  }

  // Diagnostic-only history: keep the deepest observed rejection for this
  // exact request and stream. Later polling can fail an earlier prerequisite
  // after a real structural/final-capture attempt; it must not erase that
  // evidence or supply completion authority.
  function rememberNativeStructuredAbortGate(active, streamId, reason, stage, observation = null) {
    if (!active?.requestId || !streamId
        || streamId !== String(active.networkStreamResponseId || "")) return;
    const sameRequestStream=active.nativeStructuredAbortReasonRequestId===active.requestId
      && active.nativeStructuredAbortReasonStreamId===streamId;
    const previousStage=Number(active.nativeStructuredAbortReasonStage||0);
    if (sameRequestStream && previousStage>stage) return;
    // Coverage proof is evaluated on every polling tick. Once a recognized
    // header or its validated-wrapper path supplies a detailed rejection,
    // a later coarse / marker-absent tick for the *same stream* must not
    // erase the useful deepest observation. Later stronger stages still win.
    const coverageSpecificity = value => {
      if (typeof value!=="string" || value==="structured-coverage-unverified"
          || value==="structured-coverage-widget-wrapper-structure") return 0;
      if (value.startsWith("structured-coverage-header-absent-wrapper-")) return 1;
      if (value.startsWith("structured-coverage-header-")) return 3;
      if (value.startsWith("structured-coverage-widget-wrapper-")) return 4;
      if (["structured-coverage-widget-language-badge","structured-coverage-widget-uncovered-text",
          "structured-coverage-widget-unsupported","structured-coverage-semantic-unsupported",
          "structured-coverage-block-scope","structured-coverage-uncovered-text",
          "structured-coverage-unowned-control","structured-coverage-legacy-code",
          "structured-coverage-table-shape","structured-coverage-list-shape","structured-coverage-list-scope",
          "structured-coverage-prose-shape"].includes(value)) return 5;
      return value.startsWith("structured-coverage-") ? 2 : 0;
    };
    if (sameRequestStream && stage===12 && previousStage===12
        && coverageSpecificity(active.nativeStructuredAbortReason)>coverageSpecificity(reason)) return;
    const observationGate=reason==="structured-coverage-widget-wrapper-node-not-visible"
      || reason==="structured-coverage-header-absent-wrapper-node-not-visible";
    if (sameRequestStream && previousStage===stage && active.nativeStructuredAbortReason===reason
        && observationGate && active.nativeStructuredWrapperObservation
        && (!observation || (active.nativeStructuredWrapperObservation.hidden_detail && !observation.hidden_detail))) return;
    active.nativeStructuredWrapperObservation=observationGate && observation ? observation : null;
    active.nativeStructuredAbortReasonRequestId = active.requestId;
    active.nativeStructuredAbortReasonStreamId = streamId;
    active.nativeStructuredAbortReasonStage = stage;
    active.nativeStructuredAbortReason = reason;
  }

  function verifiedNativeCompactStructuredCandidate(active, current, scope) {
    if (current?.reason !== "fresh-roleless-compact-div-v248"
        || !scope?.isConnected || !current.latest?.isConnected
        || current.latest !== current.rolelessHeading?.nextElementSibling
        || !current.rolelessHeading?.isConnected || !current.rolelessUserHeading?.isConnected
        || typeof active.baselineFinishActions?.has !== "function"
        || active.baselineRolelessHeadings?.has(current.rolelessHeading)
        || active.baselineRolelessHeadings?.has(current.rolelessUserHeading)
        || !turnFollows(current.rolelessUserHeading, current.rolelessHeading)
        || !turnFollows(current.rolelessHeading, current.latest)) {
      rememberNativeStructuredAbortGate(active,String(active.networkTerminalStreamId||""),
        "structured-heading-scope-unverified",11);
      return null;
    }
    let coverageGate="",coverageObservation=null;
    const expected = nativeCompactStructuredMarkdown(scope,current.latest,(reason,observation)=>{
      coverageGate=reason;coverageObservation=observation;
    });
    if (!expected) {
      rememberNativeStructuredAbortGate(active,String(active.networkTerminalStreamId||""),
        coverageGate || "structured-coverage-unverified",12,coverageObservation);
      return null;
    }
    // compareDocumentPosition(FOLLOWING) alone also matches DESCENDANTS.
    // Code copy/toggle controls inside the exact assistant body never prove
    // reply completion. Require a fresh, external, bounded reply-level
    // action after every structural block and before any later turn.
    const headings = [...document.querySelectorAll("main h4,[role='main'] h4,#thread h4")];
    const nextRole = headings.find(node => node !== current.rolelessHeading
      && /^(?:You said|你说|你发送|ChatGPT said|ChatGPT\s*说)\s*[:：]$/i.test(normalize(node.innerText || node.textContent))
      && turnFollows(current.rolelessHeading,node));
    const action = responseFinishActions().find(button => {
      if (active.baselineFinishActions?.has(button) || !button.isConnected
          || scope.contains(button) || current.latest.contains(button)
          || !turnFollows(scope,button) || (nextRole && !turnFollows(button,nextRole))) return false;
      const label = String(button.getAttribute("aria-label") || "").trim();
      const testId = String(button.getAttribute("data-testid") || "");
      if (!/^(?:Copy|Copy response|Good response|Bad response|Regenerate|Try again|复制|复制回答|重新生成)$/i.test(label)
          && !/^(?:copy-turn-action-button|good-response-turn-action-button|bad-response-turn-action-button|regenerate-turn-action-button)$/.test(testId)) return false;
      const owner = replyScopeForFinishAction(scope,button);
      if (!owner || !owner.contains(current.latest)) return false;
      // The observed native reply toolbar can share a narrow turn owner
      // with BOTH exact fresh role headings. The preceding user H4 is not
      // response content. Never permit another user heading or prior body.
      const userHeading=current.rolelessUserHeading;
      const exactPriorUserHeading=Boolean(owner.matches?.("div[data-talvt-turn-state]")
        && userHeading?.isConnected
        && userHeading.tagName==="H4" && visible(userHeading)
        && userHeading.getAttribute("data-conversation-role")==="user"
        && /^(?:You said|你说|你发送)\s*[:：]$/i.test(normalize(userHeading.innerText||userHeading.textContent||""))
        && !active.baselineRolelessHeadings.has(userHeading)
        && userHeading.closest?.("main,[role='main'],#thread")===current.rolelessRoot
        && current.rolelessHeading.closest?.("main,[role='main'],#thread")===current.rolelessRoot
        && owner.contains(userHeading) && !scope.contains(userHeading)
        && !current.latest.contains(userHeading)
        && turnFollows(userHeading,current.rolelessHeading));
      return [...owner.querySelectorAll("h1,h2,h3,h4,h5,h6,p,table,pre,blockquote,[data-client-defined-widget='code_block']")]
        .filter(visible).every(block => scope.contains(block)
          || block === current.rolelessHeading || block.contains(scope)
          || (exactPriorUserHeading && block===userHeading));
    });
    if (!action) {
      rememberNativeStructuredAbortGate(active,String(active.networkTerminalStreamId||""),
        "external-reply-action-unverified",13);
      return null;
    }
    rememberNativeStructuredAbortGate(active,String(active.networkTerminalStreamId||""),
      "verified-structured-candidate",14);
    return {expected, action, scope, node:current.latest};
  }

  // A failed reply can contain useful text even when its clone never proves
  // completion. This is terminal-only provisional text from the live exact
  // assistant Message ID, not a generic native-tree/DOM reconstruction.
  function exactNativeFailureCheckpoint(active,current) {
    const scope = active?.nativeVerifiedReplyScope;
    const streamId = String(active?.networkStreamResponseId || "");
    const reject = reason => {
      if (active) {
        active.nativeProvisionalCheckpointGate = reason;
        active.nativeProvisionalCheckpointGateRequestId = active.requestId;
        active.nativeProvisionalCheckpointGateStreamId = streamId;
      }
      return null;
    };
    const helper = globalThis.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__;
    const identify = () => helper?.resolveRequest?.(active,current?.latest,document,visible);
    if (!active?.requestId || current?.reason !== "fresh-roleless-compact-div-v248"
        || !current.isNew || !current.latest?.isConnected || !scope?.isConnected)
      return reject("checkpoint-scope-unverified");
    let projectionFailure="";
    const projection = !scope.contains?.(current.latest)
      && isPureNativeSelectionWrapper(active,current,scope,reason=>{projectionFailure=reason;});
    if (!scope.contains?.(current.latest) && !projection)
      return reject(current.latest.contains?.(scope)
        ? "checkpoint-wrapper-projection-"+(projectionFailure||"unverified") : "checkpoint-scope-unverified");
    if (active.nativeMessageIdentityBound !== true
        || active.nativeMessageIdentityReason !== "verified-native-message-id")
      return reject("identity-unverified");
    if (!streamId || streamId !== active.networkTerminalStreamId
        || streamId !== active.networkUnverifiedStreamId) return reject("checkpoint-stream-unverified");
    if (!active.submitStartedAt || Number(active.networkObservedAt || 0) < active.submitStartedAt)
      return reject("checkpoint-timing-unverified");
    if (active.networkTerminalTransportErrorReason !== "network-observer-read-AbortError")
      return reject("checkpoint-abort-unverified");
    if (promptStillPresent(active) || active.cancelled) return reject("checkpoint-request-active");
    const responseBodyId=projection?current.latest.getAttribute("data-response-body"):null;
    const identity = identify();
    if (!identity?.ok || identity.candidate_count !== 1 || identity.node !== scope
        || (projection && (identity.heading !== current.rolelessHeading
          || (current.latest.getAttribute("data-response-body")!==null
            && identity.id!==current.latest.getAttribute("data-response-body")))))
      return reject("checkpoint-live-identity-unverified");
    const unsafe = "a,button,input,textarea,select,form,nav,aside,header,footer,[role='dialog'],[role='button'],[contenteditable],img,picture,svg,canvas,video,audio,iframe,math,.katex,.cm-editor,.monaco-editor,[data-message-author-role='user'],[data-testid='user-message'],[data-conversation-role='user']";
    if (scope.closest?.(unsafe) || hasUntrustedReplyInput(scope))
      return reject("unsafe-content");
    const bodies = [...scope.querySelectorAll("[data-markdown-text-style='assistant-message']")];
    if (bodies.length !== 1 || !bodies[0].isConnected || !visible(bodies[0]))
      return reject("incomplete-coverage");
    const body = bodies[0];
    // Native code chrome can accompany the exact live PRE. Ignore only
    // positively labelled, local control text; no action is invoked and no
    // unknown label, link, media, portal or extra semantic block is ignored.
    const ignoredCodeControls = new Set();
    const knownCodeControls = new Set(["Enable word wrap","Run code","Scroll to bottom"]);
    const controlLabels = new Map();
    const controlOwners = new Map();
    const codeVisible = node => {
      if (!node?.isConnected || !visible(node)) return false;
      try {
        for (let cursor=node; cursor && scope.contains(cursor); cursor=cursor.parentElement) {
          const style = getComputedStyle(cursor);
          if (cursor.matches?.("[hidden],[aria-hidden='true']")
              || style.visibility !== "visible" || style.display === "none"
              || style.contentVisibility === "hidden" || Number(style.opacity) === 0) return false;
          if (cursor === scope) return true;
        }
      } catch (_) {}
      return false;
    };
    const unsafeNodes = [...scope.querySelectorAll(unsafe)];
    if (unsafeNodes.length > 24) return reject("unsafe-content");
    for (const control of unsafeNodes) {
      if (control.tagName !== "BUTTON" || !body.contains(control) || !codeVisible(control)
          || control.closest("pre,code,table,blockquote,p,h1,h2,h3,h4,h5,h6")
          || control.parentElement?.closest("button,[role='button']")
          || control.getAttribute("role") && control.getAttribute("role") !== "button")
        return reject("unsafe-content");
      const aria = control.getAttribute("aria-label");
      const title = control.getAttribute("title");
      const label = aria || title;
      if (!knownCodeControls.has(label) || (aria !== null && aria !== label)
          || (title !== null && title !== label)
          || (control.getAttribute("type") !== null && control.getAttribute("type") !== "button")
          || control.getAttribute("form") !== null || control.getAttribute("formaction") !== null
          || control.getAttribute("aria-labelledby") !== null
          || control.getAttribute("aria-describedby") !== null
          || control.getAttribute("aria-controls") !== null
          || control.getAttribute("aria-haspopup") !== null
          || (control.getAttribute("aria-pressed") !== null
              && (label !== "Enable word wrap" || !/^(true|false)$/.test(control.getAttribute("aria-pressed")))))
        return reject("unsafe-content");
      // Exact known plain label or iconless empty button. Anything else,
      // including SVG/media, unverified badge text or hidden nested text,
      // remains rejected rather than guessed from a sanitized snapshot.
      const nested = [...control.querySelectorAll("*")];
      if (nested.length > 12 || nested.some(node=>node.tagName !== "SPAN" || !codeVisible(node))
          || (normalize(control.textContent) && normalize(control.textContent) !== label))
        return reject("unsafe-content");
      let wrapper = null;
      let pre = null;
      for (let cursor=control.parentElement, depth=0;
           cursor && cursor !== body && depth<8; cursor=cursor.parentElement, depth++) {
        if (cursor.tagName !== "DIV" || !codeVisible(cursor)
            || cursor.matches("[role],[contenteditable],[data-message-author-role],[data-conversation-role],[data-chatgpt-selection-message-id],[data-chatgpt-search-message-ids],[data-dil-message-id]")) break;
        const pres = [...cursor.querySelectorAll("pre")];
        if (pres.length > 1) break;
        if (pres.length === 1) { wrapper=cursor; pre=pres[0]; break; }
      }
      if (!wrapper || !pre || !body.contains(wrapper) || pre.contains(control)
          || !codeVisible(pre) || pre.parentElement?.closest("table,blockquote,p,h1,h2,h3,h4,h5,h6"))
        return reject("unsafe-content");
      const codes = [...wrapper.querySelectorAll("code")];
      if (codes.length !== 1 || pre.children.length !== 1 || pre.children[0] !== codes[0]
          || !codeVisible(codes[0])
          || [...pre.childNodes].some(node=>node.nodeType === Node.TEXT_NODE && normalize(node.nodeValue)))
        return reject("unsafe-content");
      const code = codes[0];
      if ([...code.querySelectorAll("*")].some(node=>!codeVisible(node)
          || !/^(SPAN|B|I|EM|STRONG|U|S)$/.test(node.tagName)))
        return reject("unsafe-content");
      const used = controlOwners.get(pre) || new Set();
      if (used.has(label)) return reject("unsafe-content");
      used.add(label);
      controlOwners.set(pre,used);
      ignoredCodeControls.add(control);
      controlLabels.set(control,{wrapper,pre});
    }
    for (const {wrapper,pre} of controlLabels.values()) {
      // The nearest single-PRE wrapper owns only that PRE and known controls.
      // Even if another exact label occurs elsewhere, it cannot be borrowed
      // into this wrapper or hide an uncovered response text/structure.
      const descendants = [...wrapper.querySelectorAll("*")];
      if (descendants.length > 1200) return reject("bounded-text-rejected");
      for (const node of descendants) {
        if (pre.contains(node)) continue;
        const localControl = node.closest("button");
        if (localControl) {
          const owner = controlLabels.get(localControl);
          if (!owner || owner.pre !== pre || !wrapper.contains(localControl))
            return reject("unsafe-content");
          continue;
        }
        if (!/^(DIV|SPAN)$/.test(node.tagName)
            || node.matches("[role],[contenteditable],[data-message-author-role],[data-conversation-role],[data-chatgpt-selection-message-id],[data-chatgpt-search-message-ids],[data-dil-message-id]")
            || !codeVisible(node)) return reject("unsafe-content");
      }
    }

    const selector = "h1,h2,h3,h4,h5,h6,p,table,pre,blockquote";
    const blocks = [...body.querySelectorAll(selector)].filter(visible)
      .filter(node=>!node.parentElement?.closest("pre,table,blockquote"));
    if (!blocks.length || blocks.length > 64) return reject("incomplete-coverage");
    // Reject omitted visible text outside approved semantic blocks. Never
    // fall back to page/selection innerText, HTML, links or control labels.
    let scanned = 0;
    const todo = [body];
    while (todo.length) {
      const node = todo.pop();
      if (++scanned > 2400) return reject("bounded-text-rejected");
      if (node.nodeType === Node.TEXT_NODE) {
        if (normalize(node.nodeValue) && node.parentElement && visible(node.parentElement)) {
          if (ignoredCodeControls.has(node.parentElement.closest("button"))) continue;
          if (!blocks.some(block=>block.contains(node))) return reject("incomplete-coverage");
          const table = node.parentElement.closest("table");
          if (table && !node.parentElement.closest("td,th")) return reject("incomplete-coverage");
        }
      } else if (node.childNodes) todo.push(...node.childNodes);
    }
    const readText = block => {
      const parts = [];
      const visit = node => {
        if (node.nodeType === Node.TEXT_NODE) {
          if (node.parentElement && visible(node.parentElement)) parts.push(String(node.nodeValue || ""));
          return;
        }
        for (const child of node.childNodes || []) visit(child);
      };
      visit(block);
      return parts.join("").replace(/\r\n?/g,"\n").trim();
    };
    const parts = [];
    for (const block of blocks) {
      if (block.tagName === "TABLE") {
        // Inert Markdown-table text preserves the exact visible cell order.
        // A streamed "|" prefix can therefore remain compatible with the
        // journal, but a conflicting prefix still fails closed server-side.
        if (block.querySelector("table,caption,[colspan],[rowspan],[hidden],[aria-hidden='true']"))
          return reject("incomplete-coverage");
        const tableVisible = node => {
          if (!visible(node)) return false;
          try {
            for (let cursor = node; cursor && scope.contains(cursor); cursor = cursor.parentElement) {
              const style = getComputedStyle(cursor);
              if (style.visibility !== "visible" || style.display === "none"
                  || style.contentVisibility === "hidden" || Number(style.opacity) === 0) return false;
              if (cursor === scope) return true;
            }
          } catch (_) {}
          return false;
        };
        if (!tableVisible(block)) return reject("incomplete-coverage");
        const rows = [...block.querySelectorAll("tr")];
        if (!rows.length || rows.length > 32) return reject("bounded-text-rejected");
        if (rows.some(row=>!tableVisible(row))) return reject("incomplete-coverage");
        let width = 0;
        for (const [index,row] of rows.entries()) {
          const cells = [...row.children];
          if (!cells.length || cells.length > 12 || (index && cells.length !== width)
              || cells.some(cell=>!tableVisible(cell) || cell.tagName !== (index === 0 ? "TH" : "TD")))
            return reject("incomplete-coverage");
          width = cells.length;
          const values = [];
          for (const cell of cells) {
            // No hidden text, nested block structure or ambiguous line-break
            // representation in this deliberately narrow simple-table lane.
            const descendants=[...cell.querySelectorAll("*")];
            const paragraph=cell.children.length===1 && cell.children[0].tagName==="P"
              ? cell.children[0] : null;
            const span=paragraph?.children.length===1 && paragraph.children[0].tagName==="SPAN"
              ? paragraph.children[0] : null;
            // Exact observed native streaming table cell: one inert P
            // wrapping one text-only stream span. Never allow generic
            // paragraphs, nested widgets, additional text or identity attrs.
            const onlyChild=(parent,child)=>parent.childNodes.length===1 && parent.childNodes[0]===child;
            const exactAttrs=(node,allowed)=>typeof node?.getAttributeNames==="function"
              && node.getAttributeNames().length===allowed.length
              && node.getAttributeNames().every(name=>allowed.includes(name));
            const inertParagraph=Boolean(paragraph && span && descendants.length===2
              && descendants[0]===paragraph && descendants[1]===span
              && onlyChild(cell,paragraph) && onlyChild(paragraph,span)
              && exactAttrs(paragraph,["class","data-d-component","data-d-text-flow"])
              && paragraph.getAttribute("data-d-component")==="text"
              && paragraph.getAttribute("data-d-text-flow")===""
              && exactAttrs(span,["data-d-stream-run","data-d-text-flow"])
              && span.getAttribute("data-d-stream-run")===""
              && span.getAttribute("data-d-text-flow")==="run"
              && span.childNodes.length===1 && span.childNodes[0].nodeType===Node.TEXT_NODE
              && normalize(span.childNodes[0].nodeValue)
              && cell.textContent===paragraph.textContent && paragraph.textContent===span.textContent
              && [paragraph,span].every(node=>{
                if(!tableVisible(node)) return false;
                try {
                  const opacity=Number(getComputedStyle(node).opacity);
                  return Number.isFinite(opacity) && opacity>0;
                } catch (_) { return false; }
              }));
            if (!inertParagraph && descendants.some(node=>!tableVisible(node)
                 || !/^(SPAN|STRONG|B|EM|I|CODE|S|DEL|U|SMALL|SUB|SUP)$/.test(node.tagName)))
              return reject("incomplete-coverage");
            const value = readText(cell);
            if (/[\r\n\t]/.test(value)) return reject("incomplete-coverage");
            values.push(value.replace(/\\/g,"\\\\").replace(/\|/g,"\\|"));
          }
          parts.push("| " + values.join(" | ") + " |");
          if (index === 0) parts.push("| " + cells.map(()=> "---").join(" | ") + " |");
        }
      } else {
        const value = readText(block);
        if (value) parts.push(value);
      }
    }
    const text = parts.join("\n").trim();
    const normalized = normalize(text);
    const prompt = String(active.promptNormalized || "").trim();
    if (!normalized || text.length > 32000 || /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/.test(text)
        || /(?:https?:\/\/|data:|blob:|javascript:|\bBearer\s+[^\s]+|\b(?:sk|key)[_-][A-Za-z0-9_-]{6,})/i.test(text)
        || (prompt.length >= 4 && prompt.length <= 100 && normalized.includes(prompt))
        || (prompt.length >= 12 && normalized.includes(prompt.slice(0,100)))
        || (prompt.length >= 12 && normalized.includes(prompt.slice(-100)))
        || transientText(normalized) || internalToolPayload(normalized))
      return reject("bounded-text-rejected");
    const recheck = identify();
    if (!recheck?.ok || recheck.candidate_count !== 1 || recheck.node !== scope
        || recheck.id !== identity.id || !scope.isConnected
        || (projection && (recheck.heading !== current.rolelessHeading
          || current.latest.getAttribute("data-response-body")!==responseBodyId
          || (responseBodyId!==null && recheck.id!==responseBodyId)
          || !isPureNativeSelectionWrapper(active,current,scope)))
        || streamId !== String(active.networkStreamResponseId || ""))
      return reject("checkpoint-final-identity-unverified");
    active.nativeProvisionalCheckpointGate = "checkpoint-captured";
    active.nativeProvisionalCheckpointGateRequestId = active.requestId;
    active.nativeProvisionalCheckpointGateStreamId = streamId;
    return {version:1,stream_id:streamId,text};
  }

  // A roleless H4's immediate reply can be a presentation-only DIV around
  // the request-owned selection. Accept only a pure ancestor chain; never
  // capture that wrapper or its siblings as assistant content.
  function isPureNativeSelectionWrapper(active,current,scope,onReject=()=>{}) {
    const candidate=current?.latest, heading=current?.rolelessHeading, user=current?.rolelessUserHeading;
    const fail = reason => { onReject(reason); return false; };
    // The diagnostic identifies the failing predicate only. It cannot make
    // a rejected ancestor eligible or expose DOM attributes/text/IDs.
    const projectionVisible = node => {
      if (!node?.isConnected || !visible(node)) return "not-visible";
      try {
        const style=getComputedStyle(node);
        const opacity=Number(style.opacity);
        return style.visibility==="visible" && style.display!=="none"
          && style.contentVisibility!=="hidden"
          && Number.isFinite(opacity) && opacity>0 ? "" :
          style.visibility!=="visible" ? "visibility" :
          style.display==="none" ? "display" :
          style.contentVisibility==="hidden" ? "content-visibility" : "opacity";
      } catch (_) { return "style-unavailable"; }
    };
    if (current?.reason!=="fresh-roleless-compact-div-v248" || !current?.isNew)
      return fail("candidate-kind");
    if (!candidate?.isConnected || !scope?.isConnected) return fail("disconnected");
    const scopeVisibility=projectionVisible(scope);
    if (scopeVisibility) return fail("scope-"+scopeVisibility);
    if (!candidate.contains?.(scope) || candidate===scope) return fail("containment");
    if (!heading?.isConnected || !user?.isConnected) return fail("heading-disconnected");
    if (heading.nextElementSibling!==candidate) return fail("heading-sibling");
    if (!active?.baselineRolelessHeadings?.has
        || active.baselineRolelessHeadings.has(heading) || active.baselineRolelessHeadings.has(user))
      return fail("heading-baseline");
    if (!visible(heading) || !visible(user)) return fail("heading-visibility");
    if (!turnFollows(user,heading) || !turnFollows(heading,candidate)) return fail("heading-order");
    if (candidate.closest?.("main,[role='main'],#thread")!==current.rolelessRoot
        || scope.closest?.("main,[role='main'],#thread")!==current.rolelessRoot)
      return fail("candidate-scope-root");
    const root=current.rolelessRoot;
    if(!root?.isConnected || user.closest?.("main,[role='main'],#thread")!==root
        || heading.closest?.("main,[role='main'],#thread")!==root) return fail("heading-root");
    let child=scope;
    for (let depth=0;depth<16;depth++) {
      const wrapper=child.parentElement;
      if(!wrapper?.isConnected) return fail("wrapper-disconnected");
      if(wrapper.tagName!=="DIV") return fail("wrapper-tag");
      const wrapperVisibility=projectionVisible(wrapper);
      if(wrapperVisibility) return fail("wrapper-"+wrapperVisibility);
      if(typeof wrapper.getAttributeNames!=="function") return fail("wrapper-attrs-unavailable");
      const forbidden=wrapper.getAttributeNames().filter(name=>!["class","style","lang","dir"].includes(name));
      if(forbidden.length===1 && forbidden[0]==="data-response-body") {
        // This is an observed ownership marker, not a presentation attribute.
        // Accept only the fresh H4's immediate single-child outer container.
        // The original exact live identity checks below independently verify
        // the selected assistant ID before checkpoint or terminal proof.
        const selectionId=scope.getAttribute?.("data-chatgpt-selection-message-id");
        if(wrapper!==candidate || child!==scope || active.nativeVerifiedReplyScope!==scope
            || typeof selectionId!=="string"
            || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(selectionId)
            || wrapper.getAttribute("data-response-body")!==selectionId
            || typeof root.querySelectorAll!=="function"
            || typeof wrapper.querySelectorAll!=="function")
          return fail("response-body-unverified");
        const bodyOwners=[...root.querySelectorAll("[data-response-body]")]
          .filter(node=>node.getAttribute("data-response-body")===selectionId);
        const selectionOwners=[...root.querySelectorAll("[data-chatgpt-selection-message-id]")]
          .filter(node=>node.getAttribute("data-chatgpt-selection-message-id")===selectionId);
        const nestedSelections=[...wrapper.querySelectorAll("[data-chatgpt-selection-message-id]")];
        if(bodyOwners.length!==1 || bodyOwners[0]!==wrapper
            || selectionOwners.length!==1 || selectionOwners[0]!==scope
            || nestedSelections.length!==1 || nestedSelections[0]!==scope
            || wrapper.querySelectorAll("[data-response-body]").length!==0)
          return fail("response-body-unverified");
      } else if(forbidden.length) {
        // Fixed names only: a single testid or role is distinguished from
        // identity-bearing, hidden/ARIA, or unclassified attributes.
        const kind = name => name==="data-testid" ? "testid"
          : name==="role" ? "role"
          : ["data-chatgpt-selection-message-id","data-dil-message-id","data-chatgpt-search-message-ids","data-message-id","data-message-author-role"].includes(name) ? "identity"
          : name==="id" ? "id"
          : name==="hidden" || name.startsWith("aria-") ? "hidden-or-aria" : "other";
        return fail("wrapper-attrs-"+(forbidden.length===1 ? kind(forbidden[0]) : "multiple"));
      }
      if(![...wrapper.childNodes].includes(child)) return fail("wrapper-child-membership");
      if([...wrapper.childNodes].some(node=>node!==child
              && (node.nodeType!==Node.TEXT_NODE || normalize(node.nodeValue)))) {
        const extraElements=[...wrapper.childNodes].filter(node=>node!==child && node.nodeType===Node.ELEMENT_NODE);
        if(extraElements.length>1) return fail("wrapper-extra-multiple");
        const extra=extraElements[0];
        if(extra) {
          // Classify only fixed DOM shapes, not arbitrary tag/attribute values.
          if(extra.matches?.("[data-chatgpt-selection-message-id],[data-dil-message-id],[data-chatgpt-search-message-ids],[data-message-id],[data-message-author-role],[data-conversation-role]"))
            return fail("wrapper-extra-element-identity");
          if(extra.matches?.("a,button,input,textarea,select,form,[role='button'],[contenteditable]"))
            return fail("wrapper-extra-element-control");
          if(extra.matches?.("h1,h2,h3,h4,h5,h6,p,table,pre,code,blockquote,ul,ol,li,img,svg,video,audio,iframe,canvas,math"))
            return fail("wrapper-extra-element-semantic");
          return fail("wrapper-extra-element");
        }
        return fail([...wrapper.childNodes].some(node=>node!==child && node.nodeType===Node.TEXT_NODE && normalize(node.nodeValue))
          ? "wrapper-extra-text" : "wrapper-extra-node");
      }
      if(wrapper===candidate)return true;
      child=wrapper;
    }
    return fail("wrapper-depth");
  }

  function verifiedNativeIdentityAbortedShortCandidate(active,current,generating) {
    const text=normalize(String(current?.text||""));
    const structured = current?.reason === "fresh-roleless-compact-div-v248";
    const terminalText=normalize(String(active?.networkTerminalText||""));
    const observed=normalize(String(active?.networkObservedText||""));
    const streamId=String(active?.networkTerminalStreamId||"");
    const reject = (reason,stage) => {
      if (structured) rememberNativeStructuredAbortGate(active,streamId,reason,stage);
      return null;
    };
    const rolelessProof = structured
      ? verifiedRolelessRichAbortCandidate(active,current) : null;
    // The current ChatGPT web renderer may omit selection Message IDs while
    // still exposing a fresh user/assistant H4 pair, one immediate assistant
    // DIV, and a new reply-level toolbar. That narrow roleless topology is an
    // independent request-local identity lane; the structured serializer and
    // same-stream source coverage below remain mandatory.
    const rolelessIdentity = Boolean(rolelessProof?.rolelessRichVerified
      && rolelessProof.node===current?.latest
      && current?.latest===current?.rolelessHeading?.nextElementSibling
      && current.latest.closest?.("main,[role='main'],#thread")===current.rolelessRoot);
    const scope=active?.nativeVerifiedReplyScope?.isConnected
      ? active.nativeVerifiedReplyScope : rolelessIdentity ? current.latest : null;
    const terminalAt=Number(active?.networkTerminalAt||0);
    const errorAt=Number(active?.networkTerminalTransportErrorAt||0);
    const error=String(active?.networkTerminalTransportErrorReason||"");
    const terminalSource=String(active?.networkTerminalEvidenceSource||"");
    const identityHelper=globalThis.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__;
    const allowedTerminalSources=new Set([
      "sse-protocol-complete","sse-done-marker",
      "assistant-end-turn-patch","sse-eof-confirmed-explicit-marker",
    ]);
    if(generating || upstreamStillWorking() || promptStillPresent(active))
      return reject("structured-request-active",1);
    if((!active?.nativeMessageIdentityBound
        || active.nativeMessageIdentityReason!=="verified-native-message-id")
        && !rolelessIdentity)
      return reject("structured-identity-unverified",2);
    if(!scope?.isConnected
        || (!structured && current?.reason!=="fresh-roleless-short-answer-v245")
        || !current?.isNew || !current.latest?.isConnected || !visible(current.latest))
      return reject("structured-scope-unverified",3);
    let projectionFailure="";
    const projection = structured && !scope.contains?.(current.latest)
      && isPureNativeSelectionWrapper(active,current,scope,reason=>{projectionFailure=reason;});
    if (!(scope===current.latest || scope.contains?.(current.latest) || projection))
      return reject(structured && current.latest.contains?.(scope)
        ? "structured-wrapper-projection-"+(projectionFailure||"unverified") : "structured-scope-unverified",3);
    if(!active.networkStreamSeen || !streamId
        || streamId!==String(active.networkStreamResponseId||"")
        || streamId!==String(active.networkUnverifiedStreamId||""))
      return reject("structured-stream-unverified",4);
    if(!terminalAt || !errorAt || errorAt<terminalAt
        || Number(active.networkTerminalTransportDoneAt||0)>0)
      return reject("structured-terminal-timing-unverified",5);
    if(!allowedTerminalSources.has(terminalSource)
        || error!=="network-observer-read-AbortError"
        || Number(active.networkStreamResponseStatus||0)!==200)
      return reject("structured-transport-unverified",6);
    const sourceTextLimit=structured ? 220 : 180;
    if(text.length<3 || text.length>220
        || terminalText.length<3 || terminalText.length>sourceTextLimit
        || observed.length<3 || observed.length>sourceTextLimit)
      return reject("structured-text-bounds-unverified",7);
    if((!structured && !shortRolelessSourceOverlap(text,terminalText))
        || (!structured && !shortRolelessSourceOverlap(text,observed))
        || transientText(text) || internalToolPayload(text)
        || (active.promptNormalized && text.length>20
          && text.includes(active.promptNormalized.slice(0,100))))
      return reject("structured-text-integrity-unverified",8);
    const identity=rolelessIdentity ? null
      : identityHelper?.resolveRequest?.(active,current.latest,document,visible);
    if (!rolelessIdentity && (!identity?.ok || identity.node!==scope || identity.candidate_count!==1
        || (projection && (identity.heading!==current.rolelessHeading
          || (current.latest.getAttribute("data-response-body")!==null
            && identity.id!==current.latest.getAttribute("data-response-body"))))))
      return reject("structured-live-identity-unverified",9);
    const scopeText=normalize(scope.innerText||scope.textContent||"");
    if(!scopeText || !scopeText.includes(text))
      return reject("structured-scope-text-unverified",10);
    const proof = structured ? verifiedNativeCompactStructuredCandidate(active,current,scope) : null;
    if (structured && (!proof || errorAt <= terminalAt || terminalAt < active.submitStartedAt
        || Number(active.networkObservedAt || 0) < active.submitStartedAt
        || !structuredNativeSourceCovers(proof.expected,active.networkTerminalText)
        || !structuredNativeSourceCovers(proof.expected,active.networkObservedText))) {
      if (proof) rememberNativeStructuredAbortGate(active,streamId,
        "same-stream-structure-unverified",15);
      return null;
    }
    // In-memory proof identity only; never include this marker in diagnostics
    // or transport events. Its exact identity must stay stable through ACK.
    if (proof && projection && current.latest.getAttribute("data-response-body")!==null)
      proof.responseBodyId=identity.id;
    return {node:projection?scope:current.latest,scope,text,terminalText,observed,streamId,
      terminalSource,error,structured:proof,
      reason:proof ? (rolelessIdentity ? "verified-roleless-turn-structured-aborted-sse-v1"
        : "verified-native-message-id-structured-aborted-sse-v291")
        : "verified-native-message-id-aborted-sse-v291"};
  }

  // v246: The redesigned roleless page puts a COMPLETE rich assistant DIV
  // immediately after its freshly-rendered "ChatGPT said:" H4. The old
  // generic candidate can pick a 600-character descendant from a 6K answer,
  // while the DOM-boundary scanner sees unrelated prompt/history blocks.
  // Capture this one whole newly created response DIV, never main/page text.
  function rolelessRichReplyCandidate(active) {
    if (!active?.networkStreamSeen || !active?.submitStartedAt
        || Number(active.networkObservedAt || 0) < active.submitStartedAt
        || !active.baselineRolelessHeadings || !active.baselineRenderedText
        || !active.baselineFinishActions) return null;
    const headings = [...document.querySelectorAll("main h4,[role='main'] h4,#thread h4")]
      .filter(visible);
    const fresh = headings.filter(node => !active.baselineRolelessHeadings.has(node));
    const isUser = node => /^(?:You said|你说|你发送)\s*[:：]$/i.test(normalize(node.innerText || node.textContent || ""));
    const isAssistant = node => /^(?:ChatGPT said|ChatGPT\s*说)\s*[:：]$/i.test(normalize(node.innerText || node.textContent || ""));
    for (const heading of [...fresh].reverse()) {
      if (!isAssistant(heading) || !heading.isConnected) continue;
      const root = heading.closest?.("main,[role='main'],#thread");
      const user = [...fresh].reverse().find(node => isUser(node)
        && node.isConnected && node.closest?.("main,[role='main'],#thread") === root
        && turnFollows(node, heading));
      if (!root || !user) continue;
      const node = heading.nextElementSibling;
      if (!node || !node.isConnected || !visible(node)
          || String(node.tagName || "").toUpperCase() !== "DIV"
          || !turnFollows(heading,node)
          || node.closest?.("form,[contenteditable='true'],nav,aside,header,footer,[role='dialog']")
          || node.querySelector?.("[data-message-author-role='user'],[data-testid='user-message']"))
        continue;
      // Never take just a first response component; the next sibling must
      // be a status heading or toolbar rather than another content component.
      const next = node.nextElementSibling;
      if (next && !/^(H[1-6]|BUTTON)$/i.test(String(next.tagName || ""))
          && !next.querySelector?.("button[data-testid*='copy'],button[aria-label*='Copy']"))
        continue;
      const raw = normalize(node.innerText || node.textContent || "");
      const promptStart = String(active.promptNormalized || "").slice(0, 100);
      const promptEnd = String(active.promptNormalized || "").slice(-100);
      const compact = raw.length < 240;
      const observed = normalize(String(active.networkObservedText || ""));
      if (raw.length < 3 || raw.length > 85000
          || (compact && (raw.length > 220 || !shortRolelessSourceOverlap(raw, observed)))
          || transientText(raw)
          || internalToolPayload(raw)
          || (promptStart && raw.includes(promptStart))
          || (promptEnd && raw.includes(promptEnd))
          || active.baselineRenderedText.get(node) === raw.slice(-5000))
        continue;
      return {nodes:[node],latest:node,turn:node,
        identity:compact?"fresh-roleless-compact-DIV":"fresh-roleless-rich",
        text:raw,isNew:true,
        reason:compact?"fresh-roleless-compact-div-v248":"fresh-roleless-rich-answer-v246",
        rolelessHeading:heading,rolelessUserHeading:user,rolelessRoot:root};
    }
    return null;
  }

  // Rich capture may shorten HTML while converting tables/math to Markdown.
  // Require concrete content anchors near BOTH ends of the same DOM DIV,
  // preventing a stable but truncated first half from becoming completed.
  function rolelessRichCaptureAnchorState(node, markdown) {
    if (!node || !markdown) return "unavailable";
    const literal = normalize(String(markdown));
    const content = literal.replace(/[\x60*_|]/g, "");
    const blocks = [...node.querySelectorAll?.("p,h1,h2,h3,h4,h5,h6,li,pre,td,th") || []]
      .filter(visible).map(block => normalize(block.innerText || block.textContent || ""))
      .filter(text => text.length >= 20 && !transientText(text));
    const raw = normalize(node.innerText || node.textContent || "");
    if (raw.length >= 3 && raw.length <= 220)
      // A complete literal match already covers the whole compact DIV.
      // Stripping Markdown punctuation first corrupts identifiers like END_398.
      return literal === raw || content === raw ? "matched" : "compact-mismatch";
    const start = (blocks[0] || raw).slice(0, 12);
    const end = (blocks[blocks.length - 1] || raw).slice(-12);
    if (start.length < 8 || end.length < 8) return "unusable-anchors";
    const first = content.includes(start);
    const last = content.includes(end);
    if (first && last) return "matched";
    // Distinguish literal evidence from an absent heuristic anchor, without
    // treating either the literal match or the old anchors as coverage proof.
    if (literal.includes(start) && literal.includes(end)) return "normalization-mismatch";
    return first ? "missing-last-anchor" : last ? "missing-first-anchor" : "missing-both-anchors";
  }

  function rolelessRichCaptureComplete(node, markdown) {
    return rolelessRichCaptureAnchorState(node, markdown) === "matched";
  }

  function latestRolelessAnchorStateForFailure(active, current) {
    const evidence = active.rolelessAnchorObservation;
    if (!evidence?.streamId
        || evidence.streamId !== active.networkStreamResponseId
        || evidence.streamId !== active.networkUnverifiedStreamId
        || evidence.node !== current?.latest || !current.latest?.isConnected)
      return null;
    return evidence.state;
  }

  function verifiedRolelessRichAbortCandidate(active, current) {
    if (!["fresh-roleless-rich-answer-v246","fresh-roleless-compact-div-v248"].includes(current?.reason)
        || !current.rolelessHeading?.isConnected
        || !current.rolelessUserHeading?.isConnected
        || !current.latest?.isConnected || !current.rolelessRoot
        || active?.baselineRolelessHeadings?.has(current.rolelessHeading)
        || active?.baselineRolelessHeadings?.has(current.rolelessUserHeading)
        || !turnFollows(current.rolelessUserHeading,current.rolelessHeading)
        || !turnFollows(current.rolelessHeading,current.latest)
        || current.latest !== current.rolelessHeading.nextElementSibling
        || current.latest.closest?.("main,[role='main'],#thread") !== current.rolelessRoot
        || !active?.baselineFinishActions || promptStillPresent(active)
        || upstreamStillWorking()) return null;
    const headings = [...document.querySelectorAll("main h4,[role='main'] h4,#thread h4")];
    const nextUser = headings.find(node => !active.baselineRolelessHeadings.has(node)
      && /^(?:You said|你说|你发送)\s*[:：]$/i.test(normalize(node.innerText || node.textContent || ""))
      && turnFollows(current.latest,node));
    const fresh = responseFinishActions().filter(button =>
      !active.baselineFinishActions.has(button) && button.isConnected
      && button.closest?.("main,[role='main'],#thread") === current.rolelessRoot
      && turnFollows(current.latest,button)
      && (!nextUser || turnFollows(button,nextUser))
      && !button.closest?.("pre,code,[data-testid*='code-block']"));
    if (!fresh.length) return null;
    // Full response container, not 211 unrelated changed blocks in main.
    const compact = current.reason === "fresh-roleless-compact-div-v248";
    if (compact && !shortRolelessSourceOverlap(current.text, active.networkObservedText)) return null;
    return {node:current.latest,text:current.text,reason:current.reason,
      rolelessRichVerified:true,shortTextVerified:compact,
      rolelessHeaderVerified:compact,replyScope:current.rolelessRoot,
      finishAction:fresh[0],finishActionCount:fresh.length,
      coverage:{nodes:[current.latest],candidate_chars:current.text.length,
        independent_count:0,scan_structural_node_count:1}};
  }

  // #554: ChatGPT sometimes renders a plain roleless DIV correctly but the
  // Markdown serializer returns only a partial fragment. Under the SAME
  // request-v6 abort+toolbar+generation guards, recover its plain text only
  // when it is complete, carries no rich/media structure, and a bounded scan
  // proves that there are no substantial un-attributed answer blocks nearby.
  // A be17-style 255 uncovered block page must NEVER satisfy this path.
  function verifiedPlainRolelessCaptureFallback(active, rendered, captured) {
    if(!rendered?.rolelessRichVerified
        || !rendered.node?.isConnected || !rendered.replyScope?.isConnected
        || !active?.baselineRenderedText) return null;
    // #554 v0.22.251 7da9: a 218-character current reply was serialized
    // as 226 chars and could not pass the <=220 compact output gate. Recover
    // the exact browser DIV only for an independently verified compact reply
    // and exact same-request network substring overlap. Never authorize a
    // partial rich/media document or a generic 26-char status message.
    const compact = Boolean(rendered.shortTextVerified
      && rendered.rolelessHeaderVerified
      && rendered.reason === "fresh-roleless-compact-div-v248");
    if (rendered.shortTextVerified && !compact) return null;
    const planner = String(active?.prompt || "").includes(
      "[chat2api Web Chat plugin-planner system instruction]");
    const node=rendered.node;
    const rawSource=String(node.innerText || node.textContent || "");
    const normalizedRaw=normalize(rawSource);
    const normalizedExpected=normalize(rendered.text);
    // Planner JSON may contain source-code indentation inside JSON strings.
    // Runtime contract: web_chat_github_planner_json_whitespace_preserved_v1.
    // Normalize only for the DOM-boundary comparison; return the exact raw
    // planner text so whitespace inside generated code is never rewritten.
    const raw=planner ? rawSource.trim() : normalizedRaw;
    if(raw.length < (compact ? 80 : 240)
        || raw.length > (compact ? 220 : planner ? 64000 : 12000)
        || normalizedRaw !== normalizedExpected
        || (compact && !shortRolelessSourceOverlap(raw,active.networkObservedText))
        || transientText(raw) || internalToolPayload(raw)
        || node.querySelector?.("img,picture,canvas,video,svg,table,pre,code,math,.katex,a[href],iframe,[role='table']"))
      return null;
    // A substantial uncovered block may be another paragraph or a media
    // artifact. That invalidates any claim the plain DIV is the full reply.
    const coverage=renderedResponseBoundaryEvidence(active,node,rendered.replyScope);
    if(coverage.scan_overflow || coverage.independent_count>3
        || coverage.independent_chars>60 || coverage.max_independent_chars>35)
      return null;
    if(!rolelessRichCaptureComplete(node,raw)) return null;
    const output=String(captured || "").trim();
    if(output && rolelessRichCaptureComplete(node,output)) return null;
    return raw;
  }

  // #535: bounded, privacy-safe diagnostics for short, roleless UI replies.
  // This is READ-ONLY. It must never decide a terminal, reschedule a request,
  // or publish text: only request-v6 owns chat.completed/chat.error.
  function shortAbortGateEvidence(active, current) {
    const observed = normalize(String(active?.networkObservedText || ""));
    const headings = [...document.querySelectorAll("main h4,[role='main'] h4,#thread h4")].filter(visible);
    const freshHeadings = active?.baselineRolelessHeadings
      ? headings.filter(node => !active.baselineRolelessHeadings.has(node)) : [];
    const headingText = node => normalize(node.innerText || node.textContent || "");
    const userHeadings = freshHeadings.filter(node => /^(?:You said|你说|你发送)\s*[:：]$/i.test(headingText(node)));
    const assistantHeadings = freshHeadings.filter(node => /^(?:ChatGPT said|ChatGPT\s*说)\s*[:：]$/i.test(headingText(node)));
    const freshActions = active?.baselineFinishActions
      ? responseFinishActions().filter(node => !active.baselineFinishActions.has(node)) : [];
    const candidate = rolelessShortReplyCandidate(active);
    const verified = candidate && verifiedRolelessShortAbortCandidate(active, candidate);
    const shortSse = verifiedShortAbortCandidate(active);
    // Read-only, privacy-safe structural evidence. An h4 pair can be fresh
    // yet live in different DOM wrappers, or the reply may be a nested card.
    // Neither condition by itself authorizes a completion.
    const answerHeading = assistantHeadings.at(-1) || null;
    const promptHeading = userHeadings.at(-1) || null;
    const nextReplyNode = answerHeading?.nextElementSibling || null;
    const nextReplyText = nextReplyNode
      ? normalize(nextReplyNode.innerText || nextReplyNode.textContent || "") : "";
    const replyNodeIsVisible = Boolean(nextReplyNode && visible(nextReplyNode));
    const rolelessStructure = {
      response_recovery_roleless_pair_same_parent: Boolean(answerHeading && promptHeading
        && answerHeading.parentElement === promptHeading.parentElement),
      response_recovery_roleless_answer_sibling_tag: String(nextReplyNode?.tagName || "").slice(0,20),
      response_recovery_roleless_answer_sibling_chars: nextReplyText.length,
      response_recovery_roleless_answer_sibling_visible: replyNodeIsVisible,
      response_recovery_roleless_answer_sibling_source_overlap: Boolean(observed.length >= 4
        && nextReplyText.includes(observed)),
      response_recovery_roleless_fresh_action_after_heading: Boolean(answerHeading
        && typeof turnFollows === "function"
        && freshActions.some(action => turnFollows(answerHeading, action))),
    };
    let reason = "eligible";
    if (!active?.networkStreamSeen) reason = "network-not-observed";
    else if (!active?.submitStartedAt) reason = "submit-epoch-missing";
    else if (Number(active?.networkObservedAt || 0) < Number(active.submitStartedAt))
      reason = "network-evidence-predates-submit";
    else if (!active?.baselineRolelessHeadings) reason = "pre-submit-headings-missing";
    else if (observed.length < 3) reason = "network-text-too-short";
    else if (observed.length > 180) reason = "network-text-exceeds-short-bound";
    else if (transientText(observed) || internalToolPayload(observed)) reason = "not-assistant-prose";
    else if (!assistantHeadings.length) reason = "no-fresh-assistant-heading";
    else if (!userHeadings.length) reason = "no-fresh-user-heading";
    else if (!candidate) reason = "heading-pair-or-answer-node-mismatch";
    else if (!freshActions.length) reason = "no-fresh-completion-toolbar";
    else if (promptStillPresent(active)) reason = "composer-still-contains-prompt";
    else if (upstreamStillWorking()) reason = "browser-still-generating";
    else if (!verified) reason = "completion-toolbar-outside-reply-scope";
    return {
      response_recovery_short_gate_revision: 233,
      response_recovery_short_gate: reason,
      response_recovery_short_sse_observed_chars: observed.length,
      response_recovery_short_sse_eligible: Boolean(shortSse),
      response_recovery_fresh_user_headings: userHeadings.length,
      response_recovery_fresh_assistant_headings: assistantHeadings.length,
      response_recovery_fresh_completion_actions: freshActions.length,
      response_recovery_roleless_candidate: Boolean(candidate),
      response_recovery_roleless_verified: Boolean(verified),
      ...rolelessStructure,
      response_recovery_short_current_reason: String(current?.reason || "none").slice(0, 100),
    };
  }

  // Bounded input topology only. This does not prove any block was
  // serialized or authorize terminal completion.
  function abortedCaptureScopeEvidence(parts, nativeScope, coverageScope) {
    try {
      if (!Array.isArray(parts) || !parts.length || parts.length > 64
          || !coverageScope?.isConnected
          || !parts.every(part => part?.isConnected && coverageScope.contains(part))
          || (nativeScope && (!nativeScope.isConnected
            || (!coverageScope.contains(nativeScope) && !nativeScope.contains(coverageScope))))) return null;
      const parents = parts.map(part => part.parentElement);
      const scopeParent = nativeScope?.parentElement;
      const coverageParent = coverageScope.parentElement;
      const classify = part => !nativeScope || nativeScope.contains(part) ? 0
        : part.contains(nativeScope) ? 1 : 2;
      const geometry = parts.map(classify);
      return () => {
        try {
          if (!coverageScope.isConnected || coverageScope.parentElement !== coverageParent
              || (nativeScope && (!nativeScope.isConnected || nativeScope.parentElement !== scopeParent))
              || !parts.every((part, i) => part.isConnected && part.parentElement === parents[i]
                && coverageScope.contains(part) && classify(part) === geometry[i])) return null;
          return {mode:nativeScope ? "native-scope" : "merged-parts",
            parts:parts.length, outside:geometry.filter(relation => relation === 2).length,
            ancestors:geometry.filter(relation => relation === 1).length};
        } catch (_) { return null; }
      };
    } catch (_) { return null; }
  }

  function readAbortedCaptureScopeObservation(active, observation) {
    try {
      if (!observation || active.cancelled || !observation.requestId
          || observation.requestId !== active.requestId || !observation.streamId
          || observation.streamId !== active.networkStreamResponseId
          || observation.streamId !== active.networkUnverifiedStreamId
          || observation.streamId !== active.networkTerminalStreamId
          || !observation.requestScope?.isConnected
          || active.nativeVerifiedReplyScope !== observation.requestScope) return null;
      return observation.inspect() ?? null;
    } catch (_) { return null; }
  }

  function renderedNetworkCorrelatedTurn(active) {
    // A redesigned ChatGPT page may no longer expose the role/testid attributes.
    // Never guess from raw page position alone: bind a *changed* rendered node
    // to a substantial fragment from this exact request's SSE observation.
    const source = String(active?.networkObservedText || "");
    if (source.length < 120 || internalToolPayload(source) || !active?.networkStreamSeen)
      return null;
    const normalizedSource = normalize(source);
    const matches = [...document.querySelectorAll(RENDERED_ASSISTANT_SELECTORS)].slice(-220);
    const baseline = active.baselineRenderedText || new Map();
    for (let index = matches.length - 1; index >= 0; index -= 1) {
      const node = matches[index];
      if (!visible(node) || node.closest?.("form,[contenteditable='true'],nav,aside,footer"))
        continue;
      const text = normalize(node.innerText || node.textContent || "");
      if (text.length < 100 || text.length > 40000 || baseline.get(node) === text.slice(-5000))
        continue;
      // A source fragment must be present, not merely a generic heading.
      const fragments = source.split(/\r?\n/)
        .map(line => normalize(line.replace(/^#{1,6}\s*/, "")
          .replace(/[*_`|]/g, "").replace(/\[(.*?)\]\([^)]+\)/g, "$1")))
        .filter(line => line.length >= 65);
      if (!fragments.some(line => text.includes(line.slice(0, 65)))) continue;
      if (active.promptNormalized && text.includes(active.promptNormalized.slice(0, 120)))
        continue;
      return {
        nodes: [node], latest: node, turn: node,
        identity: nodeIdentity(node) || "rendered-network-correlated",
        text: plainNodeText(node), isNew: true,
        reason: "verified-rendered-network-overlap-v189",
      };
    }
    return null;
  }

  function renderedCurrentRequestCandidate(active) {
    // The current ChatGPT canvas/document renderer exposes neither assistant
    // roles nor a long assistant SSE fragment. Anchor instead to the *exact
    // pre-submit node snapshot* of this routed tab and the subsequent network
    // response. This is candidate evidence only: request-v6 exclusively owns
    // the stable final decision.
    if (!active?.networkStreamSeen || !active?.submitStartedAt
        || !active?.networkObservedAt || active.networkObservedAt < active.submitStartedAt
        || !active.baselineRenderedText) return null;
    const nodes = [...document.querySelectorAll(RENDERED_ASSISTANT_SELECTORS)].slice(-220);
    const baseline = active.baselineRenderedText;
    const promptStart = active.promptNormalized?.slice(0, 110) || "";
    const promptEnd = active.promptNormalized?.slice(-120) || "";
    const candidates = [];
    for (const node of nodes) {
      if (!visible(node) || node.closest?.("form,[contenteditable='true'],aside,nav,footer,header,[role='dialog']"))
        continue;
      const text = normalize(node.innerText || node.textContent || "");
      // No historical node, prompt echo, transient status, or page wrapper.
      if (text.length < 240 || text.length > 70000
          || baseline.get(node) === text.slice(-5000)
          || (promptStart && text.includes(promptStart))
          || (promptEnd && text.includes(promptEnd))) continue;
      // Content must exist inside the live chat main surface, not an overlay.
      if (!node.closest?.("main,[role='main'],#thread")) continue;
      candidates.push({node, text});
    }
    if (!candidates.length) return null;
    // Prefer the complete response document (tables and paragraphs together).
    // A page-wide parent containing the user's prompt is already excluded.
    candidates.sort((a,b) => b.text.length - a.text.length);
    const chosen = candidates[0];
    return {
      nodes:[chosen.node],latest:chosen.node,turn:chosen.node,
      identity:nodeIdentity(chosen.node) || "changed-content-baseline",
      text:plainNodeText(chosen.node),isNew:true,
      reason:"verified-rendered-dom-baseline-v191",
    };
  }

  function currentAssistantState(active) {
    const nodes = assistantNodes();
    if (!nodes.length) return rolelessShortReplyCandidate(active)
      || rolelessRichReplyCandidate(active)
      || renderedNetworkCorrelatedTurn(active)
      || renderedCurrentRequestCandidate(active)
      || { nodes, latest: null, turn: null, identity: "", text: "", isNew: false, reason: "none" };

    const currentUser = currentUserTurn(active);
    if (currentUser) {
      const afterUser = nodes.filter(node => turnFollows(currentUser, turnOf(node)));
      if (afterUser.length) {
        const latest = afterUser[afterUser.length - 1];
        return {
          nodes,
          latest,
          turn: turnOf(latest),
          identity: nodeIdentity(latest),
          text: plainNodeText(latest),
          isNew: true,
          reason: "after-current-user-turn",
        };
      }
    }

    const latest = nodes[nodes.length - 1];
    const turn = turnOf(latest);
    const identity = nodeIdentity(latest);
    const text = plainNodeText(latest);
    const identityNew = Boolean(identity && !active.baselineIds.has(identity));
    const sameIdentityChanged = Boolean(
      identity && active.baselineIdentity && identity === active.baselineIdentity
      && text && active.baselineLatestText && text !== active.baselineLatestText
      && isGenerating()
    );
    const noIdentityNodeAfterBaseline = Boolean(
      !identity && !active.baselineNodes.has(latest) && turnFollows(active.baselineLatestTurn, turn)
    );
    const noBaseline = !active.baselineLatestNode && Boolean(latest);
    const isNew = noBaseline || identityNew || sameIdentityChanged || noIdentityNodeAfterBaseline;
    // v239 log: a prior, role-labelled assistant turn can remain in the DOM
    // while the NEW answer is rendered without a role. Presence of stale
    // assistantNodes must not mask the already gated roleless/changed-rendered
    // fallback. These are candidates only; request-v6 still requires positive
    // current-request end evidence before issuing chat.completed.
    if (!isNew) {
      const fallback = rolelessShortReplyCandidate(active)
        || rolelessRichReplyCandidate(active)
        || renderedNetworkCorrelatedTurn(active)
        || renderedCurrentRequestCandidate(active);
      if (fallback?.isNew) return {...fallback,
        legacy_assistant_nodes_present: nodes.length,
        candidate_fallback_revision: 242};
    }
    return {
      nodes,
      latest,
      turn,
      identity,
      text: isNew ? text : "",
      isNew,
      reason: noBaseline ? "no-baseline" : identityNew ? "new-turn-identity" : sameIdentityChanged ? "same-turn-generation-change" : noIdentityNodeAfterBaseline ? "new-node-after-baseline" : "historical-turn",
    };
  }

  // #568: One 34K Lexical insertText transaction took 425 seconds on TX03.
  // Avoid a giant single beforeinput transaction. Use bounded native editor
  // transactions on the *same* focused selection, never DOM assignment/paste,
  // and verify the exact final composer before any send is enabled.
  async function setComposerTextBatched(active, element, text) {
    assertUiMutationLease(active);
    if (String(text || "").length < 8192
        || element instanceof HTMLTextAreaElement
        || element instanceof HTMLInputElement) {
      setComposerText(element, text);
      return {method:"single-native", chunks:1, elapsed_ms:0};
    }
    const started=performance.now();
    const chunkSize=2048;
    const insertionBudgetMs=180000;
    const selection=window.getSelection();
    const range=document.createRange();
    element.focus();
    range.selectNodeContents(element);
    selection.removeAllRanges();
    selection.addRange(range);
    let chunks=0;
    for(let offset=0;offset<text.length;) {
      assertUiMutationLease(active);
      if(active?.cancelled || element.isConnected===false)
        throw new Error("Native editor batch cancelled or detached");
      let end=Math.min(text.length,offset+chunkSize);
      // Never divide a UTF-16 surrogate pair between native input events.
      if(end<text.length && end>offset
          && text.charCodeAt(end-1)>=0xD800 && text.charCodeAt(end-1)<=0xDBFF
          && text.charCodeAt(end)>=0xDC00 && text.charCodeAt(end)<=0xDFFF) end-=1;
      const part=text.slice(offset,end);
      if(!part || document.execCommand("insertText",false,part)!==true)
        throw new Error("ChatGPT native editor rejected a long prompt batch");
      chunks+=1;offset=end;
      // Permit Lexical to finish a bounded transaction before the next one.
      // No additional synthetic input: execCommand is the native input owner.
      if(offset<text.length) await delay(0);
      const elapsed=performance.now()-started;
      // Long Codex tool catalogs can exceed 100K characters. The previous
      // 90s ceiling rejected real 115K prompts that completed in ~138s on
      // slower Worker windows, even though the enclosing request lease is 300s.
      // Emit bounded progress so a genuine timeout identifies the exact
      // completed chunk/character offset without exposing prompt contents.
      if(chunks%8===0 || offset===text.length) {
        const progress={
          prompt_batched_native_revision:252,
          prompt_batched_native_method:"bounded-native-insertText",
          prompt_batched_native_chunks:chunks,
          prompt_batched_native_chars:offset,
          prompt_batched_native_total_chars:text.length,
          prompt_batched_native_ms:Math.round(elapsed*10)/10,
          prompt_batched_native_budget_ms:insertionBudgetMs,
          prompt_batched_native_verified:false,
        };
        await diagnostic(active,"prompt-native-batch-progress",progress);
        if(elapsed>insertionBudgetMs) {
          const error=new Error("ChatGPT native editor long prompt exceeded 180-second insertion budget");
          error.diagnostics=progress;
          throw error;
        }
      } else if(elapsed>insertionBudgetMs) {
        const error=new Error("ChatGPT native editor long prompt exceeded 180-second insertion budget");
        error.diagnostics={
          prompt_batched_native_revision:252,
          prompt_batched_native_method:"bounded-native-insertText",
          prompt_batched_native_chunks:chunks,
          prompt_batched_native_chars:offset,
          prompt_batched_native_total_chars:text.length,
          prompt_batched_native_ms:Math.round(elapsed*10)/10,
          prompt_batched_native_budget_ms:insertionBudgetMs,
          prompt_batched_native_verified:false,
        };
        throw error;
      }
    }
    assertUiMutationLease(active);
    if(!promptMatchesText(composerText(element),active))
      throw new Error("ChatGPT native editor batch failed exact prompt verification");
    const elapsed=Math.round((performance.now()-started)*10)/10;
    await diagnostic(active,"prompt-native-batches-ready",{
      prompt_batched_native_revision:252,
      prompt_batched_native_method:"bounded-native-insertText",
      prompt_batched_native_chunks:chunks,
      prompt_batched_native_chars:text.length,
      prompt_batched_native_total_chars:text.length,
      prompt_batched_native_ms:elapsed,
      prompt_batched_native_budget_ms:insertionBudgetMs,
      prompt_batched_native_verified:true,
    });
    return {method:"bounded-native-insertText",chunks,elapsed_ms:elapsed};
  }

  async function writePrompt(active, prompt) {
    let composer = await ensureComposer();
    assertUiMutationLease(active);
    const target = normalize(prompt);
    for (let attempt = 1; attempt <= 3; attempt += 1) {
      assertUiMutationLease(active);
      const native = await setComposerTextBatched(active, composer, prompt);
      assertUiMutationLease(active);
      // The batch writer verified the editor, but Lexical hydration may
      // temporarily expose a different composer. Don't insert 34K twice.
      const longDraft = prompt.length >= 8192;
      const retained = await waitFor(() => {
        for (const current of composerCandidates(active)) {
          const text = composerText(current);
          if (current.isConnected !== false && promptMatchesComposer(current, active))
            return { composer: current, text };
        }
        return null;
      }, longDraft ? 11000 : 3500, 120);
      if (retained) {
        active.promptComposer = retained.composer;
        await diagnostic(active, "prompt-ready", {
          prompt_write_attempts: attempt, composer_chars: retained.text.length,
          prompt_binding_revision: 254,
          prompt_editor_rebound: retained.composer !== composer,
        });
        return retained;
      }
      if (longDraft) {
        await diagnostic(active, "prompt-native-verified-but-unbound", {
          prompt_binding_revision: 254,
          prompt_native_write_attempts: attempt,
          prompt_native_chunks: Number(native?.chunks || 0),
          prompt_expected_chars: target.length,
          prompt_original_editor_connected: composer?.isConnected !== false,
          prompt_original_editor_chars: composerText(composer).length,
          prompt_current_editor_chars: composerText(findComposer()).length,
          prompt_current_editor_matches: promptMatchesComposer(findComposer(), active),
          prompt_reinsert_skipped: true,
        });
        // Never overwrite an already populated draft with another expensive
        // insertion. Explicitly fail closed rather than claim a send.
        throw new Error("Long prompt verified but not bound to active ChatGPT composer");
      }
      composer = await ensureComposer(5000);
      await delay(180);
    }
    throw new Error("Prompt insertion could not be confirmed in the current ChatGPT composer");
  }

  // The ChatGPT rich editor can add a layout separator while hydrating a
  // multiline draft. This is not an arbitrary fuzzy match: every non-space
  // codepoint must remain in precisely the same order, and only 1-2 newly
  // inserted spaces are accepted in a sufficiently long multiline draft.
  // Protect identifiers, links, numbers and ASCII words against changes.
  function editorLayoutWhitespaceEvidence(observed, target, source) {
    if (!/[\r\n]/.test(String(source || "")) || target.length < 100) return null;
    const extra = observed.length - target.length;
    if (extra < 1 || extra > 2) return null;
    if (observed.replace(/\s/g, "") !== target.replace(/\s/g, "")) return null;
    let expected = 0;
    let cursor = 0;
    const locations = [];
    while (cursor < observed.length) {
      if (expected < target.length && observed[cursor] === target[expected]) {
        cursor += 1;
        expected += 1;
        continue;
      }
      if (observed[cursor] !== " ") return null;
      const before = target[expected - 1] || "";
      const after = target[expected] || "";
      // A layout separator may not split a URL, number, English word,
      // account identifier or literal control sequence.
      const identifier = /[A-Za-z0-9_/:.?&=%#@-]/;
      if (identifier.test(before) && identifier.test(after)) return null;
      locations.push(expected);
      cursor += 1;
    }
    return expected === target.length && locations.length === extra ? locations : null;
  }

  // Non-content diagnostics only: never serialize the prompt, nearby text,
  // secret token or any matching substring into runtime logs.
  function promptDriftSummary(text, active) {
    const observed = normalize(text);
    const target = String(active?.promptNormalized || "");
    let offset = 0;
    while (offset < observed.length && offset < target.length && observed[offset] === target[offset]) offset += 1;
    let kind = "content_changed";
    if (observed === target) kind = "exact";
    else if (observed.replace(/\s/g, "") === target.replace(/\s/g, "")) {
      kind = observed.length > target.length ? "whitespace_inserted"
        : observed.length < target.length ? "whitespace_removed" : "whitespace_relocated";
    }
    return {
      send_prompt_drift_kind: kind,
      send_prompt_drift_delta: observed.length - target.length,
      send_prompt_drift_first_offset: offset,
      send_prompt_nonwhitespace_equal: observed.replace(/\s/g, "") === target.replace(/\s/g, ""),
      send_prompt_layout_allowed: Boolean(editorLayoutWhitespaceEvidence(observed, target, active?.prompt)),
    };
  }

  // The ChatGPT rich editor can add layout whitespace after accepting a
  // native insertion. Preserve exact non-whitespace content, rather than
  // comparing only innerText string lengths or accepting an arbitrary edit.
  function promptMatchEvidence(text, active) {
    const target = String(active?.promptNormalized || "");
    const observed = normalize(text);
    if (!observed || !target) return "none";
    if (observed === target) return "exact";
    if (target.length > 6 && observed.includes(target)) return "embedded-exact";
    const stripLayout = value => value.replace(/\s/g, "");
    if (target.length >= 2048 && stripLayout(observed) === stripLayout(target)) {
      return "rich-editor-whitespace";
    }
    // The historical 2048-character threshold excluded ordinary (~800-char)
    // multiline API prompts, causing false send-readiness failures after
    // Lexical inserted a single layout separator. Use explicit bounded proof.
    if (editorLayoutWhitespaceEvidence(observed, target, active?.prompt)) {
      return "rich-editor-layout-whitespace";
    }
    return "none";
  }

  // A rich editor can normalize combining Unicode characters during
  // hydration. NFC is semantically identical and safe to compare; an actual
  // changed/missing character is never silently accepted as a valid draft.
  function promptMatchesText(text, active) {
    return promptMatchEvidence(text, active) !== "none";
  }

  function promptMatchesComposer(element, active) {
    if (!element) return false;
    if (promptMatchesText(composerText(element), active)) return true;
    // innerText and textContent differ when the editor hydrates block nodes.
    if (!(element instanceof HTMLTextAreaElement || element instanceof HTMLInputElement)) {
      return promptMatchesText(normalize(element.textContent || ""), active);
    }
    return false;
  }

  function composerHoldingPrompt(active) {
    return composerCandidates(active).find(element => promptMatchesComposer(element, active)) || null;
  }

  function promptStillPresent(active) {
    return Boolean(composerHoldingPrompt(active));
  }

  function classifySubmissionState(active) {
    if (promptStillPresent(active)) return null;
    const current = currentAssistantState(active);
    const user = currentUserTurn(active);
    if (user) return { reason: "current-user-turn-visible", composerCleared: true, generating: isGenerating(), current };
    if (current.isNew) return { reason: current.reason, composerCleared: true, generating: isGenerating(), current };
    const submitAt = Number(active.submitStartedAt || 0);
    const networkText = String(active.networkObservedText || "");
    const networkAt = Number(active.networkObservedAt || 0);
    const terminalText = String(active.networkTerminalText || "");
    const terminalAt = Number(active.networkTerminalAt || 0);
    // The first send timestamp remains the correlation epoch for the request.
    if (submitAt > 0 && networkText && networkAt >= submitAt) {
      return { reason: "network-response-evidence", composerCleared: true, generating: isGenerating(), current };
    }
    if (submitAt > 0 && terminalText && terminalAt >= submitAt) {
      return { reason: "network-terminal-evidence", composerCleared: true, generating: isGenerating(), current };
    }
    // The network observer bound this successful SSE response to the current
    // request ID. It proves SEND acceptance only, NOT an assistant reply or
    // completion; retain the full normal terminal/timeout checks thereafter.
    if (submitAt > 0 && active.networkStreamSeen
        && Number(active.networkStreamResponseAt || 0) >= submitAt
        && Number(active.networkStreamResponseStatus || 0) >= 200
        && Number(active.networkStreamResponseStatus || 0) < 300
        && String(active.networkStreamResponseId || "")) {
      return { reason: "request-scoped-sse-accepted", composerCleared: true,
        generating: isGenerating(), current };
    }
    // Stop/Generating UI is not submission proof. A stale generation control from
    // another hydration epoch can coexist with this request's draft in a second
    // composer. Only the current user turn, current response, or this request's
    // network response can confirm that the prompt really left the draft state.
    return null;
  }

  function upstreamRateLimitFailure(active) {
    if (!active.rateLimitTerminalError) return null;
    const error = new Error(active.rateLimitTerminalError);
    error.diagnostics = active.rateLimitEvidence || {};
    return error;
  }

  function requestScopedUpstreamHttpFailure(active) {
    const status = Number(active?.networkUpstreamResponseStatus || 0);
    const responseAt = Number(active?.networkUpstreamResponseAt || 0);
    const submitAt = Number(active?.submitStartedAt || 0);
    const streamId = String(active?.networkUpstreamResponseId || "");
    if (status !== 403 || !submitAt || responseAt < submitAt || !streamId) return null;
    active.composerFailureCode = "upstream_http_403";
    active.upstreamHttpFailureEvidence = {
      upstream_http_status: status,
      upstream_http_stream_id: streamId,
      upstream_http_response_delay_ms: Math.max(0, responseAt - submitAt),
      upstream_http_request_scoped: true,
    };
    const error = new Error("ChatGPT upstream rejected this request with HTTP 403");
    error.diagnostics = active.upstreamHttpFailureEvidence;
    return error;
  }

  // Sample only fixed, visible page alert/toast categories. Record the
  // pre-Send category set, not notice text or node identity; an existing
  // category cannot become fresh evidence merely because the DOM rerenders.
  function submitVisibleNoticeKinds() {
    try {
      const kinds = new Set();
      const nodes = [...document.querySelectorAll("[role='alert'],[data-sonner-toast],[data-toast]")]
        .filter(visible).slice(-10);
      for (const node of nodes) {
        // Conversation content and the prompt editor are never page notices.
        if (node.closest?.("[data-message-author-role],article[data-testid^='conversation-turn'],#prompt-textarea,[contenteditable='true']")) continue;
        const raw = String(node.innerText || node.textContent || "");
        if (!raw || raw.length > 320) continue;
        const text = normalize(raw);
        if (/^(?:network error|a network error occurred|网络错误)/i.test(text)) kinds.add("new-network-error-notice");
        else if (/^(?:something went wrong|there was an error generating|出了点问题|发生错误|生成回复时出错)/i.test(text)) kinds.add("new-generic-error-notice");
        else if (/^(?:failed to upload|couldn.?t upload|无法上传|上传失败)/i.test(text)) kinds.add("new-upload-error-notice");
        else if (/^(?:please retry|please try again|try again later|请重试|稍后再试)/i.test(text)) kinds.add("new-retry-notice");
      }
      return kinds;
    } catch (_) {
      return null;
    }
  }

  function prepareSubmitVisibleNoticeObservation(active) {
    active.submitVisibleNoticeBaseline = submitVisibleNoticeKinds();
    active.submitVisibleNotice = "not-sampled";
    active.submitVisibleNoticeLastSampleAt = null;
  }

  function sampleSubmitVisibleNotice(active) {
    if (!active.submitVisibleNoticeBaseline || active.cancelled) return;
    // Preserve the first fresh known category. This is observation only,
    // never proof of rejection, acceptance, or authorization to retry Send.
    if (String(active.submitVisibleNotice).startsWith("new-")) return;
    const now = performance.now();
    if (active.submitVisibleNoticeLastSampleAt !== null
        && now - active.submitVisibleNoticeLastSampleAt < 250) return;
    active.submitVisibleNoticeLastSampleAt = now;
    const current = submitVisibleNoticeKinds();
    if (!current) return;
    active.submitVisibleNotice = [...current].find(kind => !active.submitVisibleNoticeBaseline.has(kind))
      || "no-new-allowlisted-notice";
  }

  function submitVisibleNoticeEvidence(active) {
    return {
      submit_visible_notice_v1: active.submitVisibleNotice || "not-sampled",
      ...(active.submitVisibleNoticeBaseline ? {
        submit_visible_notice_baseline_seen: active.submitVisibleNoticeBaseline.size > 0,
      } : {}),
    };
  }

  async function waitAfterSend(active, reasonPrefix, timeout = 6000) {
    const result = await waitFor(() => {
      sampleSubmitVisibleNotice(active);
      // A request-bound upstream rejection is terminal evidence for this
      // submission attempt; never relabel it as an unconfirmed Send timeout.
      if (requestScopedUpstreamHttpFailure(active)) return { upstreamHttpFailure: true };
      // A visible upstream quota rejection is decisive even when the editor
      // clears and no accepted user turn is ever created. The controller, not
      // the quota observer, owns the single chat.error terminal.
      if (active.rateLimitTerminalError) return { upstreamRateLimited: true };
      const confirmed = classifySubmissionState(active);
      return confirmed ? { ...confirmed, reason: `${reasonPrefix}-${confirmed.reason}` } : null;
    }, timeout, 100);
    if (result?.upstreamHttpFailure) throw requestScopedUpstreamHttpFailure(active);
    if (result?.upstreamRateLimited) throw upstreamRateLimitFailure(active);
    return result;
  }

  async function settleAfterPromptLeftComposer(active, attempts) {
    await diagnostic(active, "post-click-settling", {
      send_attempts: attempts,
      submission_retry_suppressed: true,
      composer_chars: composerText(findComposer()).length,
      generating_observed: isGenerating(),
    });
    // Long native editor transactions can leave the user turn collapsed
    // while request-bound acceptance is still in flight. Wait passively,
    // without retrying Send or accepting a generic generation indicator.
    const lateBudget = active.attachmentCount > 0 || active.prompt?.length >= 8192 ? 45000 : 20000;
    const elapsed = Number.isFinite(active.dispatchTimingStartedAt)
      ? Math.max(0, performance.now() - active.dispatchTimingStartedAt) : 0;
    const remaining = Number(active.options?.timeout_seconds || 300) * 1000 - elapsed;
    if (!active.cancelled && remaining > 0) {
      const confirmed = await waitAfterSend(active, "late", Math.min(lateBudget, remaining));
      if (confirmed) return confirmed;
    }
    active.composerFailureCode = "composer_send_unconfirmed";
    const error = new Error("ChatGPT did not expose this request's accepted user turn or response evidence after clicking Send; duplicate send was suppressed");
    error.diagnostics = submitVisibleNoticeEvidence(active);
    throw error;
  }

  async function rewriteDriftedDraft(active, editor) {
    if (!editor || editor.isConnected === false || !composerCandidates(active).includes(editor)) return false;
    // Inserting over a Lexical selection again can reproduce the same stale
    // native-editor state. Clear through the editor input path first, then type
    // exactly once into the original editor and require fresh DOM verification.
    setComposerText(editor, "");
    const cleared = await waitFor(() => composerText(editor) === "" && editor.isConnected !== false, 1200, 100);
    if (!cleared) return false;
    await setComposerTextBatched(active, editor, active.prompt);
    return Boolean(await waitFor(() => promptMatchesComposer(editor, active), 2400, 100));
  }

  async function recoverPageVisibility(active, trigger) {
    // A page event can occur before the editor is ready, or never arrive.
    // Reserve an independent attempt for the actual pre-click check.
    if (state.active !== active || active.cancelled || active.completed
        || active.visibilityRecoveryInFlight || active.visibilityRecoveryTriggers.has(trigger)
        || (document.visibilityState === "visible" && document.hasFocus?.() === true)) return;
    active.visibilityRecoveryTriggers.add(trigger);
    active.visibilityRecoveryInFlight = true;
    const evidence = {
      visibility_recovery_attempt: active.visibilityRecoveryTriggers.size,
      visibility_recovery_trigger: trigger,
      visibility_recovery_policy: trigger === "page-event" ? "same-foreground-window-only" : "verified-worker-composer-owner",
    };
    void diagnostic(active, "page-visibility-hidden-during-request", {
      ...evidence, page_visibility_state: document.visibilityState, page_has_focus: document.hasFocus?.() === true,
    }).catch(() => {});
    let result;
    try {
      result = await chrome.runtime.sendMessage({
        type:"chat2api.page.visibility.recover", requestId: active.requestId,
        prepareSubmit: !active.submitStartedAt && ["before-submit","submit-recheck"].includes(trigger),
      });
    } catch (_) {
      result = {ok: false, reason: "runtime-message-failed"};
    } finally {
      active.visibilityRecoveryInFlight = false;
    }
    if (state.active === active && !active.cancelled && !active.completed) {
      active.visibilityBlockedByPeer = result?.reason === "another-request-holds-worker-visibility-lease";
      void diagnostic(active, "page-visibility-recovery", {...result, ...evidence}).catch(() => {});
    }
  }

  async function submitAndConfirm(active) {
    const totalStarted = performance.now();
    const requestTimeoutMs = Math.max(15000, Number(active.options.timeout_seconds || 300) * 1000);
    const readinessBudget = Math.max(15000, Math.min(20000, requestTimeoutMs - 5000));
    let attempts = 0;
    let enterFallbackUsed = false;
    let promptRepairAttempts = 0;

    while (attempts < 3 && !active.cancelled) {
      attempts += 1;
      const readyStarted = performance.now();
      let readyElement = null;
      let readyButton = null;
      let readyFingerprint = "";
      let readySamples = 0;
      const probe = () => {
        if (active.cancelled) return null;
        assertUiMutationLease(active);
        const current = composerHoldingPrompt(active) || active.promptComposer || findComposer();
        const button = sendButton(current);
        const pageVisibilityState = String(document.visibilityState || "unknown");
        const pageHasFocus = document.hasFocus?.() === true;
        const needsForeground = pageVisibilityState !== "visible" || !pageHasFocus;
        if (needsForeground && !active.submitStartedAt) void recoverPageVisibility(active, "before-submit");
        if (needsForeground || !current || !promptMatchesComposer(current, active) || !buttonReady(button)) {
          readyElement = null;
          readyButton = null;
          readyFingerprint = "";
          readySamples = 0;
          return null;
        }
        const renderedMatch = promptMatchEvidence(composerText(current), active);
        // Lexical may expose correct draft text only through textContent.
        // Preserve the exact pre-click verification source for diagnostics;
        // click() may synchronously clear the editor.
        const contentMatch = renderedMatch !== "none" ? "none"
          : promptMatchEvidence(normalize(current.textContent || ""), active);
        const promptMatch = renderedMatch !== "none" ? renderedMatch : contentMatch;
        const fingerprint = [
          String(composerText(current).length),promptMatch,
          String(button.disabled===true),String(button.getAttribute?.("aria-disabled")||""),
          pageVisibilityState,String(pageHasFocus),
        ].join("|");
        if (readyElement===current && readyButton===button && readyFingerprint===fingerprint) {
          readySamples += 1;
        } else {
          readyElement=current;
          readyButton=button;
          readyFingerprint=fingerprint;
          readySamples=1;
        }
        // Two identical enabled foreground snapshots prevent a long Lexical
        // draft from racing its final hydration or a transient Send state.
        if (readySamples<2) return null;
        return {
          current,button,promptMatch,
          promptMatchSource:renderedMatch!=="none"?"rendered-composer":"editor-text-content",
          pageVisibilityState,pageHasFocus,readySamples,
        };
      };
      let ready = await waitFor(probe, 2400, 120);

      // writePrompt verified this *same editor* before submission. If its
      // framework silently alters a few characters while hydrating, recover
      // only that original draft, once, before any click or network evidence.
      if (!ready && !active.submitStartedAt && active.visibilityBlockedByPeer)
        void recoverPageVisibility(active, "submit-recheck");
      if (!ready && attempts === 1 && active.prompt.length >= 8192
          && !isGenerating()) {
        // A verified long draft may need another hydration epoch. Passive
        // revalidation is safe; clearing and replaying 17 chunks is not.
        await diagnostic(active, "long-prompt-send-revalidation", {
          send_revalidation_revision: 254,
          send_first_probe_button_found: Boolean(sendButton(active.promptComposer)),
          send_first_probe_button_disabled: Boolean(sendButton(active.promptComposer)?.disabled),
          send_first_probe_draft_matches: promptMatchesComposer(active.promptComposer,active),
          send_original_editor_connected: active.promptComposer?.isConnected !== false,
          send_current_editor_matches: promptMatchesComposer(findComposer(),active),
          send_expected_chars: String(active.promptNormalized || "").length,
        });
        ready = await waitFor(probe, 8500, 150);
      }
      if (!ready && attempts === 1 && !promptRepairAttempts && !isGenerating()
          && active.prompt.length < 8192) {
        const current = active.promptComposer;
        const observed = composerText(current);
        const intended = String(active.promptNormalized || "");
        const delta = Math.abs(observed.length - intended.length);
        const sameEditor = current?.isConnected !== false
          && composerCandidates(active).includes(current);
        if (sameEditor && observed && !promptMatchesComposer(current, active)
            && delta <= Math.max(8, Math.ceil(intended.length * 0.002))) {
          promptRepairAttempts += 1;
          await diagnostic(active, "editor-draft-reconcile", {
            prompt_repair_reason: "verified-draft-hydration-drift",
            prompt_repair_delta_chars: observed.length - intended.length,
            prompt_repair_same_editor: true,
          });
          // A short draft may need one native rewrite after hydration.
          // Re-enter the same atomic exclusion before touching the editor.
          let verified = false;
          if (await active.profileComposerLease?.beginRepair?.()) {
            try {
              assertUiMutationLease(active);
              if (composerText(current) === observed && !isGenerating()) {
                verified = await rewriteDriftedDraft(active, current);
              }
            } finally {
              await active.profileComposerLease.finishWriting();
            }
          }
          await diagnostic(active, "editor-native-rewrite", {
            native_rewrite_verified: verified,
            prompt_repair_same_editor: true,
          });
          if (verified) ready = probe();
        }
      }
      if (!ready) ready = await waitFor(probe, attempts === 1 ? readinessBudget - 2400 : 12000, 120);
      if (!ready) {
        const current = composerHoldingPrompt(active) || findComposer();
        const button = sendButton(current);
        await diagnostic(active, "send-readiness-failed", {
          send_button_found: Boolean(button),
          send_button_disabled: Boolean(button?.disabled),
          send_button_aria_disabled: button?.getAttribute?.("aria-disabled") === "true",
          send_button_test_id: String(button?.dataset?.testid || "").slice(0, 64),
          send_composer_chars: composerText(current).length,
          send_expected_normalized_chars: String(active.promptNormalized || "").length,
          send_prompt_match: promptMatchEvidence(composerText(current), active),
          ...promptDriftSummary(composerText(current), active),
          send_composer_unicode_nfc_matches: normalize(composerText(current)) === active.promptNormalized,
          send_composer_original: current === active.promptComposer,
          send_button_type: String(button?.type || ""),
          send_button_aria_label: String(button?.getAttribute?.("aria-label") || "").slice(0, 72),
          send_page_visibility_state: String(document.visibilityState || "unknown"),
          send_page_has_focus: document.hasFocus?.() === true,
          send_prompt_repair_attempts: promptRepairAttempts,
          send_long_prompt_rewrite_blocked: active.prompt.length >= 8192,
          send_original_editor_connected: active.promptComposer?.isConnected !== false,
          send_current_editor_matches: promptMatchesComposer(findComposer(),active),
          send_generating_observed: isGenerating(),
          prompt_native_editor_required: active.prompt.length >= 2048,
          send_readiness_wait_ms: Math.round((performance.now() - readyStarted) * 10) / 10,
        });
        if (String(document.visibilityState || "unknown") !== "visible" || document.hasFocus?.() !== true) {
          active.composerFailureCode = "composer_foreground_lost";
          throw new Error("Worker ChatGPT page lost foreground before submission; the prompt was kept unsent");
        }
        active.composerFailureCode = "composer_send_not_ready";
        throw new Error("ChatGPT send button did not become ready for the current editor state");
      }

      assertUiMutationLease(active);
      active.promptComposer = ready.current;
      refreshAssistantBaseline(active);
      ready.button.scrollIntoView?.({ block: "nearest", inline: "nearest" });
      prepareSubmitVisibleNoticeObservation(active);
      // The pool's standby proof is not a request-level authorization.
      // Revalidate the exact editor and tool surfaces synchronously at submit.
      const authority=globalThis.__CHAT2API_LOGIN_DETECTOR_V27__;
      const current=authority?.resolveComposer?.();
      const isolation=globalThis.__CHAT2API_TOOL_ISOLATION_V49__?.inspectSurfaces?.();
      if (!current?.scanRoot || current.editor!==ready.current ||
          sendButton(current.editor)!==ready.button ||
          isolation?.safe_to_dispatch!==true || isolation.selected_app_controls!==0 ||
          isolation.unresolved_connection_dialogs!==0) {
        const error=new Error("Worker request pre-submit composer or tool-isolation proof changed; prompt kept unsent");
        error.code="worker_pre_submit_authority_changed";
        throw error;
      }
      active.submitStartedAt = Date.now();
      ready.button.click();
      await diagnostic(active, "clicked", {
        send_prompt_match: ready.promptMatch,
        send_prompt_match_source: ready.promptMatchSource,
        send_attempts: attempts,
        submit_page_visibility_state: ready.pageVisibilityState,
        submit_page_has_focus: ready.pageHasFocus,
        submit_ready_stable_samples: ready.readySamples,
        submit_wait_ms: Math.round((performance.now() - readyStarted) * 10) / 10,
        request_v6_dispatch_submit_click_elapsed_ms:
          Number.isFinite(Number(active.dispatchTimingStartedAt))
            ? Math.max(0, Math.round((performance.now() - Number(active.dispatchTimingStartedAt)) * 10) / 10)
            : null,
        hydration_safe_baseline: true,
        historical_assistant_count: active.baselineCount,
      });

      let confirmed = await waitAfterSend(active, "click", 6000);
      if (!confirmed) {
        // 8112: the first click was followed by a delayed SSE response while
        // the editor rehydrated. Never re-enter pre-send readiness after a
        // potentially accepted submit. A second click may duplicate the send.
        // Wait for current-request evidence, rather than pressing Enter into
        // a possibly superseded editor or treating a missing button as failure.
        confirmed = await settleAfterPromptLeftComposer(active, attempts);
      }
      if (confirmed) {
        active.submissionConfirmed = true;
        await diagnostic(active, "confirmed", {
          send_attempts: attempts,
          submit_total_ms: Math.round((performance.now() - totalStarted) * 10) / 10,
          submission_confirmed: true,
          submission_confirm_reason: confirmed.reason,
          enter_fallback_used: enterFallbackUsed,
          historical_hydration_ignored: true,
          submission_liveness_revision: 80,
          submission_attachment_count: active.attachmentCount,
        });
        // Persist the ownership transition only after this request's own submit
        // confirmation. An empty editor before this point is not proof of send.
        try {
          await globalThis.__CHAT2API_DRAFT_OWNERSHIP_V44__?.markSubmitted?.(active.requestId);
        } catch (_) {}
        return;
      }
      await delay(400);
    }
    throw new Error(`ChatGPT send action was not confirmed after ${attempts} attempts`);
  }

  async function updateCapturedText(active, text, previous) {
    // Quarantine a partial ChatGPT "You said" surface rather than streaming
    // the prompt echo before the real assistant heading has arrived.
    const bounded = assistantOnlyReplyText(active, text);
    if (bounded.pending) return previous;
    text = bounded.text;
    if (!text || transientText(text) || text === previous) return previous;
    active.lastCaptureAt = Date.now();
    active.lastCapturedText = text;
    // Incremental native snapshots require an already-bound current reply,
    // instead of silently promoting a paragraph into a complete rich tree.
    try { bindNativeReplyScope(active, "progress"); }
    catch (_) { active.nativeVerifiedReplyScope = null;
      active.nativeBindingEvidence = "scope-observer-error"; }
    if (active.nativeVerifiedReplyScope?.isConnected)
      void native?.capture?.(active, false);

    if (text.startsWith(previous)) {
      const delta = text.slice(previous.length);
      if (delta) await emit({ type: "chat.delta", request_id: active.requestId, delta });
    } else {
      await emit({ type: "chat.snapshot", request_id: active.requestId, text });
    }
    return text;
  }

  function preferredResponseText(current, candidate) {
    const before = String(current || "");
    const next = String(candidate || "");
    if (!next || next === before) return before;
    if (!before || next.startsWith(before)) return next;
    if (before.startsWith(next)) return before;
    return next.length >= before.length ? next : before;
  }

  async function ensureResponseStarted(active, responseStarted, source) {
    if (responseStarted) return true;
    active.responseStarted = true;
    await emit({
      type: "chat.started",
      request_id: active.requestId,
      diagnostics: {
        response_epoch_revision: 69,
        response_start_source: source,
        request_v6_dispatch_timing_version: 1,
        request_v6_dispatch_to_response_started_ms: dispatchElapsedMs(active),
        request_v6_dispatch_stage_evidence_v1: { ...(active.dispatchStageEvidence || {}) },
      },
    });
    return true;
  }

  function completeResponsesBridgeDocument(text) {
    const raw = String(text || "").trim();
    if (!raw.startsWith("{") || !raw.endsWith("}")) return false;
    try {
      const value = JSON.parse(raw);
      if (!value || Array.isArray(value) || typeof value !== "object"
          || value.bridge !== "chat2api-responses-tool-v159") return false;
      const keys = Object.keys(value).sort().join(",");
      if (value.kind === "final") {
        return keys === "bridge,kind,text" && typeof value.text === "string";
      }
      if (value.kind === "tool_calls") {
        return keys === "bridge,calls,kind" && Array.isArray(value.calls)
          && value.calls.length > 0 && value.calls.every(call =>
            call && typeof call === "object" && !Array.isArray(call));
      }
    } catch (_) {}
    return false;
  }

  function isInternalMediaHandoff(value) {
    // ChatGPT sometimes concatenates two identical handoff objects in a
    // streaming snapshot. They are control markers, not user-visible text.
    const raw = String(value || "").trim();
    return raw.length > 0
      && /^(?:\{\s*"skipped_mainline"\s*:\s*true\s*\}\s*)+$/.test(raw);
  }

  // Raw image-tool invocation parameters are never a user-facing assistant reply.
  // Keep request-v6 as the sole terminal owner while waiting for verified media.
  function isImageToolArguments(value) {
    const raw = String(value || "").trim();
    if (!raw.startsWith("{") || raw.length > 2000) return false;
    try {
      const args = JSON.parse(raw);
      if (!args || Array.isArray(args) || typeof args !== "object") return false;
      const keys = Object.keys(args);
      if (!keys.includes("size") || !keys.includes("n")) return false;
      if (!keys.every(key => ["size", "n", "transparent_background", "quality",
          "background", "output_format", "style"].includes(key))) return false;
      return /^\d{2,5}x\d{2,5}$/.test(String(args.size || ""))
        && Number.isInteger(args.n) && args.n >= 1 && args.n <= 20
        && (args.transparent_background === undefined
          || typeof args.transparent_background === "boolean");
    } catch (_) { return false; }
  }


  function hasTransferableFile(value) {
    return /!\[📎 [^\]\n]{1,180}\]\((?:data:[a-z0-9.+-]+\/[a-z0-9.+-]+;base64,[A-Za-z0-9+/=]+|chat2api-staged:[a-f0-9]{32})\)/i
      .test(String(value || ""));
  }

  function requestedUserText(prompt) {
    const raw = String(prompt || "");
    return (raw.includes("[User]") ? raw.slice(raw.lastIndexOf("[User]") + 6) : raw).slice(0, 4000);
  }

  function explicitCreationIntent(prompt, subjects, stopAtClauseBoundary = false) {
    const action = /(?:生成|创建|导出|制作|交付|绘制|画出|输出|提供下载|create|export|generate|deliver|make|draw|design)/i;
    const negation = /(?:不需要|不用|不要求|不应该|无需|不必|不要|不得|禁止|避免|不再|别|无需重新|仅回顾|只回顾|don't|do not|without|no need)/i;
    for (const raw of requestedUserText(prompt).split(/\r?\n/)) {
      const line = raw.replace(/^\s*(?:[-*]|\d+[.、])\s*/, "").trim();
      if (!line || /^(?:如何|怎么|解释|分析|什么是|请说明如何|how to|explain|why)/i.test(line)) continue;
      const match = action.exec(line);
      if (!match) continue;
      // Negation within the 18 characters immediately before the verb
      // overrides incidental creation words in prohibition/recap prompts.
      const before = line.slice(Math.max(0, match.index - 18), match.index);
      if (negation.test(before) || /(?:解释|如何|怎么|分析|说明做法|explain|how to)/i.test(before)) continue;
      const rest = line.slice(match.index + match[0].length, match.index + match[0].length + 95);
      // File output is a direct object of the creation verb, not a detail
      // mentioned in the next clause (e.g. "生成交接上下文，包含关键文件").
      // This boundary is purpose-specific: image requests retain their existing
      // looser detection, and only the v6 request owner decides captureMedia.
      const subjectScope = stopAtClauseBoundary
        ? rest.split(/(?:包含|包括|涵盖|涉及|列出|列明|重点|such as|including|covering)|[，,。；;]/i, 1)[0]
        : rest;
      if (subjects.test(subjectScope)) return true;
    }
    return false;
  }

  function isFileCreationRequest(prompt) {
    // An explicit output-channel instruction overrides incidental "export a
    // CSV file" verbs inside runnable code examples. A chat-only document is
    // not a request for a separately transferable attachment.
    const userText = requestedUserText(prompt);
    const inlineOnly = /(?:所有|全部)[^\r\n。]{0,140}(?:直接在|直接于)[^\r\n。]{0,40}(?:聊天|对话|本次回复)[^\r\n。]{0,30}(?:呈现|展示|输出)/i.test(userText);
    const noDownloads = /(?:不需要|无需|不要|不用|不必|禁止|请勿)[^\r\n。]{0,80}(?:下载附件|下载文件|可下载附件|可下载文件)/i.test(userText);
    if (inlineOnly && noDownloads) return false;
    return explicitCreationIntent(prompt,
      /(?:\.pdf|\.docx|\.xlsx|\.pptx|\.zip|\.csv|\.py|文件(?!清单|列表|目录|分析|架构|说明|路径|名称|内容|结构|摘要)|附件|downloadable file|spreadsheet)/i,
      true);
  }

  function internalToolPayload(value) {
    const raw = String(value || "").trim();
    if (!raw || raw.length > 12000 || raw.charCodeAt(0) === 96 || raw.startsWith("#")) return false;
    if (isInternalMediaHandoff(raw) || isImageToolArguments(raw) || isLocalImageBuildCommand(raw))
      return true;
    if (/^(?:bash\s+-lc\s+|python3?\s+-c\s+|sh\s+-c\s+)/i.test(raw)
        && !/[\r\n]{2,}/.test(raw)) return true;
    if (raw.startsWith("{") && raw.endsWith("}")) {
      try {
        const parsed = JSON.parse(raw);
        const keys = Object.keys(parsed || {});
        if (keys.length === 1 && keys[0] === "query" && typeof parsed.query === "string")
          return true;
        if (keys.includes("command") && keys.every(key =>
          ["command", "timeout", "cwd", "workdir", "shell"].includes(key))) return true;
      } catch (_) {}
    }
    return false;
  }

  function hasTransferableImage(value) {
    return /!\[[^\]]{0,400}\]\((?:data:image\/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+|https:\/\/[^)]+)\)/i.test(String(value || ""));
  }


  function isImageCreationRequest(prompt) {
    // Image intent must be the direct object of the creation verb. A customer
    // service prompt may mention "生成答案" and later discuss [图片]; that is
    // ordinary text, not an image-generation request or a reason to hold the
    // request open for the three-minute image grace period.
    return explicitCreationIntent(prompt,
      /(?:图片|图像|头像|插画|插图|参考图|图标|image|avatar|icon|illustration|picture)/i,
      true);
  }

  function isLocalImageBuildCommand(value) {
    // Raw PIL shell instructions are a recipe, not downloadable image bytes.
    // Fenced examples and explanatory text are not image generation results.
    const raw = String(value || "").trim();
    return raw.length > 0 && raw.length <= 6000
      && /^(?:bash\s+-lc\s+)?python(?:3)?\s+-\s+<<['"]?PY['"]?/i.test(raw)
      && /\bfrom\s+PIL\s+import\s+Image\b/.test(raw)
      && /\/mnt\/data\/[^\s"'()]+\.(?:png|jpe?g|webp|gif)\b/i.test(raw)
      && /\.(?:save|resize)\s*\(/.test(raw);
  }

  function combinePageMediaText(prose, mediaText) {
    const candidate = String(prose || "").trim();
    const imageMarkdown = String(mediaText || "");
    // The prose is read only from the correlated current assistant turn.
    // Reject internal tool control, duplicate images and browser-only blobs.
    if (!candidate || isInternalMediaHandoff(candidate)
        || isImageToolArguments(candidate) || isLocalImageBuildCommand(candidate))
      return imageMarkdown;
    // A separately rendered generated image can also appear as a preview
    // inside the same assistant turn. Remove only those image Markdown links,
    // not surrounding prose, tables, code files or generated-file handoffs.
    // The verified detached images are appended once after the surviving text.
    const preservedProse = candidate.replace(
      /!\[(?!📎 )[^\]\n]{0,400}\]\((?:blob:|https:\/\/|data:image\/)[^)\s]*\)/gi, "",
    ).trim();
    return [preservedProse, imageMarkdown].filter(Boolean).join("\n\n");
  }

  function confirmedTransportTerminal(active) {
    // request-v6 owns the ONLY outward completion. A provisional SSE end-turn
    // or generic protocol-complete event alone may be followed by thousands
    // of streamed bytes or a clone-reader abort. A clean EOF for that exact
    // stream is the minimum network proof of terminal delivery.
    return Boolean(Number(active.networkTerminalAt || 0) > 0
      && Number(active.networkTerminalTransportDoneAt || 0) >= Number(active.networkTerminalAt || 0)
      && String(active.networkTerminalTransportStreamId || "")
        === String(active.networkTerminalStreamId || "")
      && !Number(active.networkTerminalTransportErrorAt || 0)
      && (!active.networkStreamResponseId
        || active.networkStreamResponseId === active.networkTerminalStreamId));
  }

  async function reconcileResponsesTerminal(active, networkText) {
    const raw = String(networkText || "");
    // A completed short assistant preamble can precede an extensive rendered
    // document in the same response. The 2026-10-24 TX03 case emitted "以下是一"
    // (4 characters) after 131KB of SSE while the actual document was visible.
    // Neither that preamble nor the SSE protocol marker is proof that the
    // rich response has been captured. Preserve a single terminal owner:
    // request-v6 must cross-check the current request's rendered DOM first.
    if (raw.length < 64 && Number(active.networkTerminalBytes || 0) > 32768
        && String(active.options?.response_protocol || "") !== "responses-v108") {
      const deadline = Date.now() + 4200;
      let lastRendered = "", stableAt = 0;
      while (!active.cancelled && Date.now() < deadline) {
        const candidate = currentAssistantState(active);
        if (candidate.isNew && candidate.latest && !isGenerating()
            && ["verified-rendered-network-overlap-v189",
                "verified-rendered-dom-baseline-v191",
                "after-current-user-turn"].includes(candidate.reason)) {
          try {
            const captured = await finalNodeText(candidate.latest);
            const rendered = String(captured?.text || "").trim();
            if (rendered.length >= 240 && rendered.length >= raw.length * 8
                && !internalToolPayload(rendered) && !promptStillPresent(active)) {
              if (rendered !== lastRendered) {
                lastRendered = rendered;
                stableAt = Date.now();
              } else if (Date.now() - stableAt >= 1100) {
                return {
                  text: rendered,
                  source: "verified-short-sse-rich-dom-v192",
                };
              }
            }
          } catch (_) { /* A failed DOM read cannot prove a final answer. */ }
        }
        await delay(180);
      }
      // A large SSE response includes protocol metadata, not just answer text.
      // Many real customer-service answers are intentionally 10-60 characters:
      // the absence of a matching long-form DOM node cannot turn an explicit
      // completed assistant message into an error. Only POSITIVE evidence of a
      // larger same-request DOM answer may override the terminal SSE body.
      // Log this weaker evidence separately for rich-reply diagnostics.
      return { text: raw, source: "network-sse-short-unreconciled-v192" };
    }
    if (String(active.options?.response_protocol || "") !== "responses-v108") {
      // The network can expose the source markup of a ChatGPT rich answer.
      // It is not the same thing as the visible, rendered assistant reply.
      // A matching same-turn DOM capture can replace *source component tags*
      // with semantic Markdown; ordinary prose/code and Responses envelopes
      // still retain the stronger SSE body.
      const componentMarkup = /<\/?(?:box|row|col|grid|text|button|card|icon|svg|flow|carousel|WritingBlock|AppBlock|Chart)\b/i;
      if (componentMarkup.test(raw) && raw.length >= 150) {
        const until = Date.now() + 1800;
        while (!active.cancelled && Date.now() < until) {
          const candidateState = currentAssistantState(active);
          if (candidateState.isNew && candidateState.latest && !isGenerating()) {
            try {
              const captured = await finalNodeText(candidateState.latest);
              const markdown = String(captured?.text || "").trim();
              // This is a same-request turn, and it must share an actual
              // visible text fragment. Length is not proof of identity.
              const overlaps = markdown.split(/\n+/).map(line => normalize(line))
                .filter(line => line.length >= 18)
                .some(line => normalize(raw).includes(line.slice(0, 18)));
              if (overlaps && markdown.length >= 30
                  && !componentMarkup.test(markdown)
                  && !markdown.includes("![📎 ")) {
                return { text: markdown, source: "validated-rendered-same-turn-dom-v196" };
              }
            } catch (_) { /* untrusted or unavailable DOM never defeats SSE */ }
          }
          await delay(180);
        }
      }
      return { text: raw, source: "network-sse-terminal-v57" };
    }
    if (completeResponsesBridgeDocument(raw)) {
      return { text: raw, source: "network-sse-terminal-v57" };
    }
    // The request-v6 controller remains the only terminal authority. Accept
    // a same-turn DOM candidate only when it is a complete bridge document
    // containing the captured network fragment, never by length alone.
    const deadline = Date.now() + 2400;
    while (!active.cancelled && Date.now() < deadline) {
      const candidateState = currentAssistantState(active);
      if (candidateState.isNew && candidateState.latest) {
        try {
          const captured = await finalNodeText(candidateState.latest);
          const candidate = String(captured?.text || "").trim();
          if (candidate.length > raw.length && raw.trim().length >= 32
              && candidate.includes(raw.trim()) && completeResponsesBridgeDocument(candidate)) {
            return { text: candidate, source: "validated-same-turn-dom-v163" };
          }
        } catch (_) {
          // An unavailable DOM capture must never discard the verified SSE fragment.
        }
      }
      await delay(180);
    }
    return { text: raw, source: "network-sse-terminal-v57" };
  }

  // A browser fetch clone may abort while ChatGPT still shows Thinking,
  // or a second same-request stream may follow the ended one. The former
  // v125 guard fired chat.error after just 3 seconds, discarding an answer
  // that had not finished rendering (real req_a99b / req_157d, 2026-11-08).
  // This is ONLY the fail-closed ERROR policy; it never authorizes completed.
  function unverifiedNetworkFailureReady(active, now, pageWorking, generating, captureMedia = false, imageCreationRequested = false) {
    const ended = Number(active?.networkStreamEndedWithoutTerminalAt || 0);
    if (!ended || !active?.networkStreamSeen || captureMedia)
      return false;
    // v314: A parsed assistant end-turn is PROVISIONAL until the SAME
    // response stream ends cleanly. Real req_13338 (20 MB/583 chunks)
    // saw an early 34-char end-turn hint, then the page-owned stream aborted
    // with no verified reply boundary. The old "active.networkTerminalAt"
    // early return blocked the quiet-page failure gate forever: the request
    // stalled for 915s until the browser lease was forcibly reclaimed.
    //
    // A valid confirmed transport terminal still belongs to the normal
    // reconcile path, and a still-open stream with a provisional marker
    // MUST stay alive. Only a PROVEN transport error may let the provisional
    // marker enter the existing quiet-page fail-closed policy.
    if (Number(active.networkTerminalAt || 0) > 0
        && (confirmedTransportTerminal(active)
          || !Number(active.networkTerminalTransportErrorAt || 0)))
      return false;
    const latest = String(active.networkStreamResponseId || "");
    const failed = String(active.networkUnverifiedStreamId || "");
    if (latest && failed && latest !== failed) return false;
    // A 20-second recovery window is reasonable for TEXT, but not for an
    // explicitly requested image generation. The 2026-11-10 B request asked
    // for three independent illustrations; its first 3561-byte network
    // stream ended without an assistant terminal, then request-v6 emitted
    // chat.error ~20s later while no image/tool handoff had arrived.
    //
    // File-generation tasks already have a first-class deferred media
    // capture path even before their actual files appear. Image creation
    // only activates captureMedia AFTER an image/tool handoff is visible,
    // so it previously missed that grace. Keep the SAME original request
    // alive for at most three minutes of quiet after the unverified stream,
    // allowing the page-owned image tool/new same-request stream to arrive.
    // This is NOT proof of generation or a new completion authority;
    // the normal 900s Broker lease and verified-media finality remain.
    // Preserve the 20s text no-terminal gate and the verified 180s
    // image-creation delay as separate explicit policy branches.
    if (!imageCreationRequested && now - ended < 20000) return false;
    if (imageCreationRequested && now - ended < 180000) return false;
    if (generating || pageWorking) return false;
    // Progress observed after stream failure resets the inactivity decision;
    // it may be an in-progress multi-stream or rehydrated answer.
    if (Number(active.networkObservedAt || 0) > 0
        && now - Number(active.networkObservedAt) < 12000) return false;
    // The native page may continue to render a long code/table/graph reply
    // after its cloned SSE transport ends. No Stop button is NOT sufficient
    // proof of idle if the same-request DOM body is still progressing.
    if (Number(active.lastCaptureAt || 0) > 0
        && now - Number(active.lastCaptureAt) < 12000) return false;
    return true;
  }

  const shortReplyStabilityPolicy =
    globalThis.__CHAT2API_SHORT_REPLY_STABILITY_POLICY_V1__ || null;

  function abortedReplyStableThreshold(rendered) {
    return shortReplyStabilityPolicy?.requiredStableMs(rendered) ?? 8000;
  }

  function abortedReplyMonotonicNow() {
    try {
      const now = shortReplyStabilityPolicy?.now?.() ?? globalThis.performance?.now?.();
      if (Number.isFinite(now)) return now;
    } catch (_) {}
    return Date.now();
  }

  function abortedReplyStableSince(startedAt, rendered) {
    if (shortReplyStabilityPolicy) {
      return shortReplyStabilityPolicy.isStable(rendered, startedAt);
    }
    const elapsed = abortedReplyStableElapsedMs(startedAt);
    return elapsed !== null && elapsed >= 8000;
  }

  function abortedReplyStableElapsedMs(startedAt) {
    try {
      const now = abortedReplyMonotonicNow();
      const start = Number(startedAt);
      return Number.isFinite(start) && Number.isFinite(now) && now >= start
        ? now - start : null;
    } catch (_) {
      return null;
    }
  }

  // #560: a failed native click is a transport attempt, not a verdict on
  // final delivery. Another verified handoff can supply the same type.
  function fileHandoffTypeInventory(required, captured) {
    const found=new Set([...String(captured || "").matchAll(
      /!\[📎 [^\]\r\n]{1,180}\.(xlsx|pptx|json|zip|pdf|docx|csv)\]\((?:data:[^\s)]+;base64,|chat2api-staged:[a-f0-9]{32}\))/gi
    )].map(hit => "."+hit[1].toLowerCase()));
    const expected=[...new Set((required || []).map(ext => String(ext || "").toLowerCase()))];
    return {
      verified: expected.filter(ext=>found.has(ext)),
      missing: expected.filter(ext=>!found.has(ext)),
    };
  }

  function captureNativeProgressIfDue(active, current, now) {
    const scope = active.nativeVerifiedReplyScope;
    const candidate = current.latest;
    if (!native?.capture || !active.requestId || !active.submitStartedAt
        || active.cancelled || active.completed || !active.networkStreamSeen
        || active.nativeFinalCaptureStarted || active.nativeTransferInFlight
        || !current.isNew || !candidate?.isConnected || !scope?.isConnected
        || !(scope === candidate || scope.contains(candidate))) return;
    const lastAttempt = active.nativeProgressCaptureAt || active.submitStartedAt;
    if (now - lastAttempt < 15000) return;
    active.nativeProgressCaptureAt = now;
    // Progress is optional. Only the request terminal awaits its own final ACK.
    try {
      native.capture(active, false)?.catch(() => {});
    } catch (_) { /* keep the request monitor running */ }
  }

  async function monitor(active) {
    const timeoutMs = Math.max(5000, Number(active.options.timeout_seconds || 300) * 1000);
    const startedAt = Date.now();
    let responseStarted = false;
    let lastText = "";
    let lastIdentity = "";
    let stableSince = 0;
    let imageCandidate = "";
    let imageCandidateSince = 0;
    let imageCaptureAt = 0;
    let imageHandoffObserved = false;
    let imageBuildArtifactObserved = false;
    let verifiedRenderedCandidate = "";
    let verifiedRenderedCandidateSince = 0;
    let abortedRenderedCandidate = "";
    let abortCaptureScopeObservation = null;
    let abortedRenderedCandidateSince = null;
    let lastAbortedRenderedCaptureAt = 0;
    let nativeIdentityAbortCandidate = "";
    let nativeIdentityAbortCandidateStreamId = "";
    let nativeIdentityAbortStructuredProof=null;
    let nativeIdentityAbortStructuredAck=null;
    let nativeIdentityAbortSettlement=null;
    let nativeIdentityAbortCandidateSince = null;
    let lastNativeIdentityAbortCaptureAt = 0;
    let lastNativeIdentityFinalCaptureAttemptAt = 0;
    const nativeIdentityAbortFinalCaptureRetryMs = 5000;
    const nativeIdentityAbortFinalCaptureTimeoutMs = 8000;
    const imageCreationRequested = isImageCreationRequest(active.prompt);
    const fileCreationRequested = isFileCreationRequest(active.prompt);

    while (!active.cancelled && Date.now() - startedAt < timeoutMs) {
      rememberNativeConversationUrl(active);
      const upstreamLimit = upstreamRateLimitFailure(active);
      if (upstreamLimit) throw upstreamLimit;
      const error = pageError();
      if (error && responseStarted) throw new Error(`ChatGPT response UI error: ${error}`);
      const current = currentAssistantState(active);
      active.lastCandidateNode = current.isNew ? current.latest : null;
      active.lastCandidateTextLength = current.isNew ? current.text.length : 0;
      // v314: 21MB of upstream SSE and 20 rendered tables cannot tell the
      // Broker which exact assistant container owns those bytes. Request A
      // ultimately expired without any native snapshot, yet its final ZIP
      // had no rejection reason for shared Assistant Message ID or safe
      // roleless H4/toolbar scope. Sample the SAME request-v6 binding gate
      // while a fresh candidate remains visible, no more than once/30s.
      // This is a content-free forensic checkpoint, not a substitute for
      // reply ownership or a second terminal/snapshot decision.
      if (current.isNew && current.latest && active.networkStreamSeen
          && !active.nativeVerifiedReplyScope?.isConnected
          && (!active.nativeBoundaryAuditAt
            || Date.now()-active.nativeBoundaryAuditAt>=30000)) {
        active.nativeBoundaryAuditAt=Date.now();
        try {
          const scoped=bindNativeReplyScope(active,"progress");
          await diagnostic(active,"native-reply-scope-checkpoint",{
            native_boundary_audit_revision:314,
            native_boundary_candidate_kind:String(current.reason||"none").slice(0,65),
            native_boundary_candidate_chars:Math.min(300000,Number(current.text?.length||0)),
            native_boundary_scope_bound:scoped===true,
            native_boundary_gate_reason:String(active.nativeScopeGateReason||"unknown").slice(0,80),
            native_boundary_gate_facts:active.nativeScopeGateFacts||null,
            native_boundary_message_identity_reason:String(
              active.nativeMessageIdentityReason||"unknown").slice(0,80),
            native_boundary_message_identity_facts:active.nativeMessageIdentityFacts||null,
            native_boundary_message_candidate_count:Math.min(32,Number(
              active.nativeMessageIdentityCandidateCount||0)),
          });
        } catch (_) { /* evidence must never abort the real Worker request */ }
      }
      captureNativeProgressIfDue(active, current, Date.now());
      const generating = isGenerating();
      const networkText = String(active.networkObservedText || "");
      const networkTerminalText = String(active.networkTerminalText || "");
      const networkTerminalAt = Number(active.networkTerminalAt || 0);
      const imageHandoff = isInternalMediaHandoff(networkText)
        || isInternalMediaHandoff(networkTerminalText);
      const imageToolArguments = imageCreationRequested
        && (isImageToolArguments(networkText) || isImageToolArguments(networkTerminalText));
      // Only request-v6 decides terminal state. A generated-image request
      // that received a raw local PIL command must try same-request media
      // capture before completing; such instructions are not an image.
      const imageBuildArtifact = imageCreationRequested
        && (isLocalImageBuildCommand(networkTerminalText)
          || isLocalImageBuildCommand(networkText));
      const sameTurnRoot = current.isNew && current.latest ? (current.turn || turnOf(current.latest)) : null;
      // New ChatGPT Office cards are often siblings of the text candidate,
      // not children of its .markdown node. Only the request controller may
      // widen capture to a verified fresh reply + finish-toolbar scope.
      // Reuse the existing positively finished same-request reply scope. The
      // native byte observer has no right to widen it or decide completion.
      const fileReplyBoundary = fileCreationRequested && !generating
        && !upstreamStillWorking()
        ? verifiedFileReplyBoundary(active, current) : null;
      const mediaReplyBoundary = fileReplyBoundary || (!generating && !upstreamStillWorking()
        ? verifiedFileReplyBoundary(active, current) : null);
      // v247: distinguish page generation latency from file transfer latency.
      // Report only the first validated same-request completion boundary.
      if (fileReplyBoundary && !active.mediaFileBoundaryVerifiedAt) {
        active.mediaFileBoundaryVerifiedAt = Date.now();
        await diagnostic(active, "file-page-reply-finished", {
          media_file_ready_boundary: String(fileReplyBoundary.boundaryEvidence || "").slice(0, 100),
          media_file_ready_epoch_ms: active.mediaFileBoundaryVerifiedAt,
          media_file_ready_since_submit_ms: Math.max(0,
            active.mediaFileBoundaryVerifiedAt - Number(active.submitStartedAt || active.mediaFileBoundaryVerifiedAt)),
          media_delivery_phase: "native-binary-capture-pending",
        });
      }
      const mediaReplyRoot = mediaReplyBoundary?.replyScope || sameTurnRoot;
      const visibleTurnMedia = Boolean(mediaReplyRoot && rich?.hasCandidateImage?.(mediaReplyRoot));
      const visibleTurnFiles = Boolean(mediaReplyRoot && rich?.hasCandidateFile?.(mediaReplyRoot));
      const visibleTurnPreviews = Boolean(mediaReplyRoot && rich?.hasPreviewFile?.(mediaReplyRoot));
      // Image-only assistant turns can lack a data-message-author-role node.
      // Compare visible chat-main images against the snapshot taken before
      // submitting this exact request; never use arbitrary document images.
      const userAnchor = currentUserTurn(active);
      const freshUserAnchor = userAnchor && !active.baselineUserTurns?.has(userAnchor)
        ? userAnchor : null;
      // Only this request's authenticated media-tool handoff enables
      // intrinsic-size-only image cards; generic page images stay excluded.
      const intrinsicHandoff = Boolean(imageHandoff) || imageBuildArtifact || imageToolArguments;
      const discovered = rich?.locateNewPageMedia?.(
        active.baselinePageMedia, freshUserAnchor, intrinsicHandoff,
      ) || { images: [], candidate_count_document: 0, new_image_candidate_count: 0,
        after_user_count: 0, baseline_image_count: 0, anchor: "none" };
      const pageMediaFound = discovered.images.length > 0;
      const captureMedia = imageHandoff || imageBuildArtifact || imageToolArguments
        || visibleTurnMedia || visibleTurnFiles || visibleTurnPreviews || fileCreationRequested || pageMediaFound;
      const captureOrigin = pageMediaFound && !visibleTurnMedia ? "new-page-media" : "assistant-turn";
      const sourceMedia = pageMediaFound && !visibleTurnMedia ? discovered.images : [];
      const scopedMediaBoundary = mediaReplyBoundary && sourceMedia.every(img =>
        mediaReplyBoundary.replyScope.contains?.(img)) ? mediaReplyBoundary : null;
      const sourceFingerprint = sourceMedia.map(img =>
        String(img.currentSrc || img.getAttribute("src") || "")).join("|");
      if (sourceFingerprint !== active.mediaSourceFingerprint) {
        active.mediaSourceFingerprint = sourceFingerprint;
        active.mediaSourceStableAt = Date.now();
        imageCandidate = "";
        imageCandidateSince = 0;
      }
      const sourceStable = !sourceMedia.length || (
        active.mediaSourceStableAt && Date.now() - active.mediaSourceStableAt >= 1600
      );
      if (imageHandoff || imageToolArguments || visibleTurnMedia || visibleTurnFiles
          || fileCreationRequested || pageMediaFound) imageHandoffObserved = true;
      if (imageBuildArtifact) imageBuildArtifactObserved = true;
      try { globalThis.__CHAT2API_PROBE_SUPERVISOR_V1__?.observe?.(active, {
        handoff: imageHandoff, generating, newCandidates: discovered.new_image_candidate_count,
        captured: Number(active.mediaCaptureLastInlined || 0) + Number(active.mediaCaptureLastEmbedded || 0),
      }); } catch (_) {}
      active.mediaLastScanCandidates = discovered.candidate_count_document;
      active.mediaLastScanNewCandidates = discovered.new_image_candidate_count;
      active.mediaLastTrustedNewSources = Number(discovered.trusted_fresh_sources || 0);
      active.mediaLastBaselineExcluded = Number(discovered.excluded_by_baseline || 0);
      active.mediaLastEligibilityExcluded = Number(discovered.excluded_by_media_gate || 0);
      if ((imageHandoff || imageBuildArtifact || imageToolArguments) && !sameTurnRoot && !pageMediaFound
          && (!active.mediaScanReportedAt || Date.now() - active.mediaScanReportedAt >= 12000)) {
        active.mediaScanReportedAt = Date.now();
        await diagnostic(active, "media-awaiting-image-anchor", {
          media_local_build_command_observed: imageBuildArtifact,
          media_image_creation_requested: imageCreationRequested,
          media_baseline_key_count: Number(active.baselinePageMedia?.keys?.size || 0),
          media_assistant_nodes_found: current.nodes.length,
          media_assistant_current_found: current.isNew,
          media_assistant_reason: current.reason,
          media_baseline_images: discovered.baseline_image_count,
          media_document_candidates: discovered.candidate_count_document,
          media_scoped_image_nodes: discovered.scoped_image_nodes,
          media_trusted_scoped_images: discovered.trusted_scoped_images,
          media_trusted_fresh_sources: discovered.trusted_fresh_sources,
          media_excluded_by_baseline: discovered.excluded_by_baseline,
          media_excluded_by_gate: discovered.excluded_by_media_gate,
          media_intrinsic_candidate_gate: discovered.intrinsic_candidate_gate,
          media_new_candidates: discovered.new_image_candidate_count,
          media_after_user_candidates: discovered.after_user_count,
          media_source_diagnostics_version: 176,
        });
      }
      if (pageMediaFound && !active.mediaPageCandidateDiagnosed) {
        active.mediaPageCandidateDiagnosed = true;
        await diagnostic(active, "media-new-image-card-found", {
          media_capture_origin: captureOrigin,
          media_assistant_reason: current.reason,
          media_new_candidates: discovered.new_image_candidate_count,
          media_after_user_candidates: discovered.after_user_count,
          media_baseline_images: discovered.baseline_image_count,
          media_source_diagnostics_version: 176,
        });
      }
      if (captureMedia && !active.mediaHandoffDiagnosed) {
        active.mediaHandoffDiagnosed = true;
        await diagnostic(active, "media-handoff-detected", {
          media_handoff_marker: imageHandoff,
          media_local_build_command_observed: imageBuildArtifact,
          media_turn_visible_image: visibleTurnMedia,
          media_turn_downloadable_files: visibleTurnFiles,
          media_turn_file_previews: visibleTurnPreviews,
          media_reply_scope_verified: Boolean(fileReplyBoundary),
          media_file_creation_requested: fileCreationRequested,
          media_same_turn_anchor: current.reason,
          media_capture_origin: captureOrigin,
          media_document_candidates: discovered.candidate_count_document,
          media_new_candidates: discovered.new_image_candidate_count,
          media_response_epoch_revision: 176,
        });
      }

      // ChatGPT's image-generation tool can end the main text stream with
      // {"skipped_mainline":true} while the actual image is rendered later.
      // Only request-v6 can complete this request; harvest same-turn media,
      // never send the internal marker as the user-visible answer.
      const pageWorking = captureMedia && upstreamStillWorking();
      if (captureMedia && (mediaReplyRoot || sourceMedia.length) && sourceStable
          && !mediaHandoffTerminalReady(active, generating, pageWorking, Date.now(), scopedMediaBoundary)
          && (!active.mediaHandoffBlockedAt || Date.now() - active.mediaHandoffBlockedAt >= 8000)) {
        active.mediaHandoffBlockedAt = Date.now();
        await diagnostic(active, "media-handoff-await-page-terminal", {
          media_terminal_blocked_by_generating: Boolean(generating),
          media_terminal_blocked_by_page_liveness: Boolean(pageWorking),
          media_terminal_network_clean: confirmedTransportTerminal(active),
          media_terminal_network_last_age_ms: Number(active.networkObservedAt || 0)
            ? Date.now() - Number(active.networkObservedAt) : null,
          media_terminal_source_stable: Boolean(sourceStable),
          media_terminal_scene_uncovered_blocks: Number(active.mediaTerminalSceneFacts?.uncovered || 0),
          media_terminal_scene_uncovered_chars: Number(active.mediaTerminalSceneFacts?.uncoveredChars || 0),
          media_terminal_scene_finish_after_all: active.mediaTerminalSceneFacts?.finishedAfterAll ?? null,
          media_terminal_reply_scope_verified: active.mediaTerminalReplyScopeVerified === true,
          media_terminal_delivery_ready_only: true,
        });
      }
      if (captureMedia && (mediaReplyRoot || sourceMedia.length) && sourceStable
          && mediaHandoffTerminalReady(active, generating, pageWorking, Date.now(), scopedMediaBoundary)
          && Date.now() - imageCaptureAt >= 1000) {
        imageCaptureAt = Date.now();
        // Prefer the validated current assistant turn, but permit a strictly
        // post-baseline new-image card when the page supplies no assistant role.
        const finalMedia = sourceMedia.length
          ? await rich.capturePageImages(sourceMedia, {allowIntrinsic: intrinsicHandoff})
          : await finalNodeText(mediaReplyRoot);
        // On redesigned pages image cards may be siblings of the assistant
        // Markdown. Preserve same-request prose alongside those fresh images.
        const assistantRich = sourceMedia.length && current.isNew && sameTurnRoot
          ? await finalNodeText(sameTurnRoot) : null;
        const assistantProse = String(assistantRich?.text || "").trim();
        // A click-only ChatGPT download button has no usable href. In the
        // verified current reply only, trigger it once and capture the actual
        // browser-produced bytes. Never infer success from a preview or button.
        const native = fileCreationRequested && fileReplyBoundary
          && !upstreamStillWorking()
          && Date.now() - Number(active.networkObservedAt || 0) >= 2500
          ? await globalThis.__CHAT2API_NATIVE_FILE_V210__?.capture?.(
              fileReplyBoundary.replyScope, active.requestId) : null;
        if (native) {
          active.mediaNativeFileFailedTypes = native.failed_types || [];
          active.mediaNativeFileFailureStages = native.failure_stages || {};
          active.mediaNativeFileCapturedTypes = native.captured_types || [];
          active.mediaNativeFileAttemptCounts = native.attempt_counts || {};
        }
        const serialized = combinePageMediaText(assistantProse, finalMedia?.text);
        const captured = [serialized, native?.text || ""].filter(Boolean).join("\n\n");
        active.mediaCaptureAttempts = Number(active.mediaCaptureAttempts || 0) + 1;
        active.mediaCaptureLastChars = captured.length;
        active.mediaCaptureLastInlined = Number(finalMedia?.image_inlined_count || 0);
        active.mediaCaptureLastEmbedded = Number(finalMedia?.image_embedded_count || 0);
        active.mediaCaptureTransferStats = finalMedia?.image_transfer_stats || null;
        active.mediaCaptureOrigin = sourceMedia.length ? captureOrigin : "assistant-turn";
        // Never commit a browser-only blob URL or an inaccessible CDN preview.
        // The rich serializer must actually transport an image to the API.
        const deliveredImages = Number(finalMedia?.image_inlined_count || 0)
          + Number(finalMedia?.image_embedded_count || 0);
        const deliveredFiles = Number(finalMedia?.file_inlined_count || 0)
          + Number(assistantRich?.file_inlined_count || 0)
          + Number(native?.count || 0);
        const requiredFileExts = [...new Set(
          (requestedUserText(active.prompt).match(/(?:\.(?:xlsx|pptx|json|zip|pdf|docx|csv)\b|\b(?:xlsx|pptx|json|zip|pdf|docx|csv)\b)/gi) || [])
            .map(ext => "." + ext.replace(/^\./, "").toLowerCase())
        )];
        const allRequiredFileTypesDelivered = requiredFileExts.every(ext =>
          captured.match(new RegExp("!\\[📎 [^\\]\\n]{1,180}" +
            ext.replace(".", "\\.") + "\\]\\((?:data:[^\\s)]+;base64,|chat2api-staged:[a-f0-9]{32}\\))", "i")));
        const fileHandoffInventory=fileHandoffTypeInventory(requiredFileExts,captured);
        const nativeUnresolvedFailedTypes=(native?.failed_types || []).filter(ext =>
          fileHandoffInventory.missing.includes("."+String(ext).replace(/^\./,"").toLowerCase()));
        const delivered = deliveredImages + deliveredFiles;
        if (delivered > 0 && (hasTransferableImage(captured) || hasTransferableFile(captured))
            && (!fileCreationRequested || (deliveredFiles > 0 && allRequiredFileTypesDelivered))
            && (!imageCreationRequested || deliveredImages > 0)) {
          if (captured !== imageCandidate) {
            imageCandidate = captured;
            imageCandidateSince = Date.now();
          } else if (Date.now() - imageCandidateSince >= 2400) {
            const payloadIntegrity=mediaTerminalPayloadIntegrity(captured);
            if (!payloadIntegrity.ok) {
              // The only terminal authority stays request-v6. Leave this
              // request running while the real page can still repair its
              // pending media, rather than passing an unarchivable "complete".
              if (!active.mediaIntegrityLastReportAt
                  || Date.now()-active.mediaIntegrityLastReportAt>=8000) {
                active.mediaIntegrityLastReportAt=Date.now();
                await diagnostic(active,"media-terminal-payload-incomplete",{
                  media_terminal_integrity:"retry",
                  media_terminal_integrity_reason:payloadIntegrity.reason,
                  media_terminal_image_markers:payloadIntegrity.imageMarkers,
                  media_terminal_valid_image_markers:payloadIntegrity.validImageMarkers,
                  media_terminal_file_markers:payloadIntegrity.fileMarkers,
                  media_terminal_valid_file_markers:payloadIntegrity.validFileMarkers,
                  // No image strings, bearer URLs, Base64 or raw DOM evidence.
                });
              }
              imageCandidate="";
              imageCandidateSince=0;
              continue;
            }
            responseStarted = await ensureResponseStarted(active, responseStarted, "verified-media-dom-v176");
            await emit({
              type: "chat.completed",
              request_id: active.requestId,
              text: captured,
              diagnostics: {
                response_terminal_source: "verified-request-media-dom-v176",
                response_media_turn_scope: sourceMedia.length ? "new-since-submit" : "current-assistant-turn",
                response_media_fallback_anchor: sourceMedia.length ? discovered.anchor : "assistant-turn",
                media_new_candidates: discovered.new_image_candidate_count,
                response_media_embedded_count: Number(finalMedia?.image_embedded_count || 0),
                response_format: "markdown",
                response_image_inlined_count: Number(finalMedia?.image_inlined_count || 0),
                response_image_inlined_bytes: Number(finalMedia?.image_inlined_bytes || 0),
                response_generated_file_count: deliveredFiles,
                response_generated_file_bytes: Number(finalMedia?.file_inlined_bytes || 0)
                  + Number(assistantRich?.file_inlined_bytes || 0)
                  + Number(native?.bytes || 0),
                response_native_file_handoff: Boolean(native?.count),
                response_required_file_types_satisfied: allRequiredFileTypesDelivered,
                // These are FINAL verified transfer results. Prior
                // media-not-transferable probe diagnostics are a retry
                // checkpoint; they must not masquerade as the terminal status.
                media_delivery_phase: "terminal-verified",
                media_file_transfer_error: "",
                media_required_file_types_satisfied: allRequiredFileTypesDelivered,
                media_file_handoff_verified_types: fileHandoffInventory.verified,
                media_file_handoff_missing_types: fileHandoffInventory.missing,
                media_native_file_unresolved_failures: nativeUnresolvedFailedTypes,
                media_native_file_capture_count: Number(native?.count || 0),
                media_native_file_captured_types: native?.captured_types || [],
                media_native_file_failed_types: native?.failed_types || [],
                media_native_file_failure_stages: native?.failure_stages || {},
                media_native_file_attempt_counts: native?.attempt_counts || {},
                media_native_file_synthesized_zip: native?.synthesized_zip === true,
                internal_tool_handoff_filtered: true,
              },
            });
            active.completed = true;
            return;
          }
        } else {
          imageCandidate = "";
          imageCandidateSince = 0;
          if (!active.mediaCaptureLastReportAt || Date.now() - active.mediaCaptureLastReportAt >= 8000) {
            active.mediaCaptureLastReportAt = Date.now();
            await diagnostic(active, "media-not-transferable", {
              media_delivery_phase: "retry-checkpoint",
              media_capture_attempts: active.mediaCaptureAttempts,
              media_capture_candidate_chars: active.mediaCaptureLastChars,
              media_capture_inline_count: active.mediaCaptureLastInlined,
              media_file_transfer_error: native?.error || finalMedia?.file_transfer_error || assistantRich?.file_transfer_error || "",
              media_file_preview_count: Number(finalMedia?.file_preview_count || 0),
              media_binary_wait_since_page_finish_ms: active.mediaFileBoundaryVerifiedAt
                ? Date.now() - active.mediaFileBoundaryVerifiedAt : null,
              media_native_file_button_candidates: Number(native?.button_candidates || 0),
              media_native_file_candidate_exclusion_counts:
                native?.candidate_exclusion_counts || null,
              media_native_file_capture_count: Number(native?.count || 0),
              media_native_file_captured_types: native?.captured_types || [],
              media_native_file_failed_types: native?.failed_types || [],
            media_native_file_failure_stages: native?.failure_stages || {},
              media_native_file_attempt_counts: native?.attempt_counts || {},
              media_native_file_synthesized_zip: native?.synthesized_zip === true,
              media_required_file_types_satisfied: allRequiredFileTypesDelivered,
              media_file_handoff_verified_types: fileHandoffInventory.verified,
              media_file_handoff_missing_types: fileHandoffInventory.missing,
              media_native_file_unresolved_failures: nativeUnresolvedFailedTypes,
              media_reply_scope_verified: Boolean(fileReplyBoundary),
              media_capture_embedded_count: active.mediaCaptureLastEmbedded,
              media_transfer_stats: active.mediaCaptureTransferStats,
              media_turn_scope: current.reason,
              media_capture_origin: active.mediaCaptureOrigin,
              media_document_candidates: discovered.candidate_count_document,
              media_new_candidates: discovered.new_image_candidate_count,
              media_response_epoch_revision: 176,
            });
          }
        }
      }

      if ((current.isNew || generating || networkText || visibleTurnMedia || pageMediaFound) && !responseStarted) {
        responseStarted = await ensureResponseStarted(active, responseStarted, networkText ? "network-evidence-v57" : current.isNew ? "dom-assistant" : "generation-control");
      }
      if (current.isNew && current.text && !captureMedia && !internalToolPayload(current.text)
          && !(imageCreationRequested && isLocalImageBuildCommand(current.text))) {
        const preferred = preferredResponseText(lastText, current.text);
        const previous = lastText;
        lastText = await updateCapturedText(active, preferred, lastText);
        if (lastText !== previous || current.identity !== lastIdentity) {
          stableSince = Date.now();
          lastIdentity = current.identity;
          active.lastCandidateIdentity = current.identity;
          active.lastCandidateReason = current.reason;
        }
      }
      // Media/file generation is committed only after verified archiveable bytes.
      // Raw network snapshots can contain temporary download URLs or tool args.
      if (networkText && !captureMedia && !fileCreationRequested && !imageCreationRequested
          && !internalToolPayload(networkText) && !imageBuildArtifact) {
        const preferred = preferredResponseText(lastText, networkText);
        const previous = lastText;
        lastText = await updateCapturedText(active, preferred, lastText);
        if (lastText !== previous) {
          stableSince = Date.now();
          active.lastCandidateReason = "network-assistant-evidence-v57";
        }
      }

      // A correlated assistant-complete/done event is the strongest response
      // terminal evidence available on redesigned pages. The network module does
      // not complete requests itself; it writes this evidence onto the exact
      // active request and request-v6 remains the one terminal authority.
      // Allow late, authoritative snapshots from the same SSE stream to settle
      // after an early end-turn proof. A short terminal fragment is not
      // automatically a final text payload.
      const evidenceSettledAt = Math.max(networkTerminalAt, Number(active.networkObservedAt || 0));
      if (networkTerminalAt && networkTerminalText && !captureMedia
          && confirmedTransportTerminal(active)
          && !internalToolPayload(networkTerminalText)
          && !(imageCreationRequested && isLocalImageBuildCommand(networkTerminalText))
          && !promptStillPresent(active)
          && Date.now() - evidenceSettledAt >= 1250) {
        responseStarted = await ensureResponseStarted(active, responseStarted, "network-terminal-v57");
        // Only this controller can commit the terminal body. Use the verified
        // SSE final for this request; DOM and intermediary observers provide
        // progress, not competing final answers.
        const reconciled = await reconcileResponsesTerminal(active, networkTerminalText);
        if (active.cancelled) break;
        if (String(active.networkTerminalText || "") !== networkTerminalText) continue;
        if (!reconciled.text) {
          await emit({
            type: "chat.error", request_id: active.requestId,
            error: "ChatGPT signaled completion but the full rich reply could not be verified",
            diagnostics: {
              response_integrity_guard: "incomplete-short-sse-rich-reply-v192",
              response_terminal_network_chars: networkTerminalText.length,
              network_stream_bytes: Number(active.networkTerminalBytes || 0),
              response_terminal_source: reconciled.source,
              response_terminal_dom_reconciled: false,
            },
          });
          return;
        }
        lastText = await updateCapturedText(active, reconciled.text, lastText);
        await emit({
          type: "chat.completed",
          request_id: active.requestId,
          text: reconciled.text,
          diagnostics: {
            response_epoch_revision: 69,
            response_terminal_settle_revision: 82,
            response_terminal_source: reconciled.source,
            response_terminal_dom_reconciled: ["validated-same-turn-dom-v163", "verified-short-sse-rich-dom-v192", "validated-rendered-same-turn-dom-v196"].includes(reconciled.source),
            response_terminal_stable_ms: Date.now() - networkTerminalAt,
            response_epoch_candidate_reason: active.lastCandidateReason || "network-assistant-evidence-v57",
            network_stream_id: String(active.networkTerminalStreamId || ""),
            network_stream_sequence: Number(active.networkTerminalSequence || 0),
            network_stream_chunks: Number(active.networkTerminalChunks || 0),
            network_stream_bytes: Number(active.networkTerminalBytes || 0),
            network_terminal_evidence_source: String(active.networkTerminalEvidenceSource || "stream-eof"),
            network_transport_terminal_confirmed: true,
            network_terminal_transport: "clean-same-stream-eof-v199",
            response_terminal_network_chars: networkTerminalText.length,
            response_terminal_final_chars: reconciled.text.length,
            response_format: "markdown",
            response_image_inlined_count: 0,
            response_image_inlined_bytes: 0,
          },
        });
        active.completed = true;
        return;
      }

      // v196: A stable rendered DOM is NEVER sufficient when a network stream
      // has not proved final assistant completion. TX03 req_d12e2aca
      // incorrectly committed a 1338-char partial report at 39s while SSE was
      // still streaming. This fallback must also have networkTerminalAt.
      // The existing network-terminal branch above remains preferred.
      // The redesigned ChatGPT UI sometimes omits assistant role nodes AND the
      // clone reader loses its terminal frame. A current-request SSE fragment
      // independently correlated with a rendered node that remains stable
      // after generation is a bounded, explicit UI terminal fallback.
      // No tool command, search JSON, prompt echo, or media-producing request
      // can satisfy this proof. request-v6 remains the sole terminal owner.
      if (networkTerminalAt && networkTerminalText && !captureMedia
          && confirmedTransportTerminal(active)
          && !fileCreationRequested && !imageCreationRequested
          && ["verified-rendered-network-overlap-v189","verified-rendered-dom-baseline-v191"].includes(current.reason)
          && current.text.length >= 120 && !internalToolPayload(current.text)
          && !generating && !promptStillPresent(active)
          && active.networkObservedAt && Date.now() - active.networkObservedAt >= 4500) {
        if (current.text !== verifiedRenderedCandidate) {
          verifiedRenderedCandidate = current.text;
          verifiedRenderedCandidateSince = Date.now();
        } else if (Date.now() - verifiedRenderedCandidateSince >= 3500) {
          const result = await finalNodeText(current.latest);
          const finalized = String(result?.text || current.text || "").trim();
          if (finalized.length >= 120 && !internalToolPayload(finalized)
              && !isGenerating() && !promptStillPresent(active)) {
            responseStarted = await ensureResponseStarted(active, responseStarted,
              "verified-rendered-network-overlap-v189");
            await emit({
              type: "chat.completed", request_id: active.requestId, text: finalized,
              diagnostics: {
                response_terminal_source: current.reason === "verified-rendered-dom-baseline-v191"
                  ? "same-request-rendered-dom-baseline-v191" : "same-request-network-rendered-dom-v189",
                response_terminal_dom_reconciled: true,
                response_integrity_evidence: current.reason === "verified-rendered-dom-baseline-v191"
                  ? "network-accepted-changed-main-dom-pre-submit-baseline-stable" : "network-text-65-character-overlap-pre-submit-dom-baseline",
                network_terminal_evidence_source: "rendered-dom-stable-after-network-observation",
                response_terminal_final_chars: finalized.length,
                response_format: "markdown",
              },
            });
            active.completed = true;
            return;
          }
        }
      } else {
        verifiedRenderedCandidate = "";
        verifiedRenderedCandidateSince = 0;
      }

      // v291: A native page abort after an explicit SSE assistant terminal
      // is recoverable only through the same fresh native Message ID. The
      // final DOM must match both SSE text sources, remain quiet/stable, and
      // receive a committed server-side native snapshot before API completion.
      const nativeIdentityAbort = !captureMedia && !fileCreationRequested
          && !imageCreationRequested && !confirmedTransportTerminal(active)
          && typeof native?.capture === "function"
          && active.networkTerminalTransportErrorAt
          && Date.now()-active.networkTerminalTransportErrorAt>=5000
          && active.networkObservedAt && Date.now()-active.networkObservedAt>=12000
        ? verifiedNativeIdentityAbortedShortCandidate(active,current,generating) : null;
      const structuredSettlementExpired = Boolean(nativeIdentityAbort?.structured
        && nativeIdentityAbortSettlement?.streamId === nativeIdentityAbort.streamId
        && Date.now() >= nativeIdentityAbortSettlement.deadlineAt);
      if(nativeIdentityAbort && !structuredSettlementExpired
          && Date.now()-lastNativeIdentityAbortCaptureAt>=750) {
        lastNativeIdentityAbortCaptureAt=Date.now();
        try {
          const captured=await finalNodeText(nativeIdentityAbort.node);
          const capturedText=String(captured?.text||"").trim();
          const normalizedCapture=normalize(capturedText);
          const scope=nativeIdentityAbort.scope;
          const identity=globalThis.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__
            ?.resolveRequest?.(active,nativeIdentityAbort.node,document,visible);
          const structure = nativeIdentityAbort.structured;
          const refreshedStructure = structure
            ? verifiedNativeIdentityAbortedShortCandidate(active,current,generating)?.structured : null;
          const validCapture=(structure
            ? structuredNativeCaptureMatches(structure,capturedText)
              && refreshedStructure?.scope===scope && refreshedStructure?.action===structure.action
              && refreshedStructure?.responseBodyId===structure.responseBodyId
              && refreshedStructure?.expected.markdown===structure.expected.markdown
            : normalizedCapture.length>=3 && normalizedCapture.length<=220
              && normalizedCapture===normalize(nativeIdentityAbort.text)
              && shortRolelessSourceOverlap(normalizedCapture,nativeIdentityAbort.terminalText)
              && shortRolelessSourceOverlap(normalizedCapture,nativeIdentityAbort.observed))
            && scope?.isConnected && scope.contains?.(nativeIdentityAbort.node)
            && identity?.ok && identity.node===scope && identity.candidate_count===1
            && !generating && !upstreamStillWorking() && !promptStillPresent(active);
          if(!validCapture) {
            if (structure) rememberNativeStructuredAbortGate(active,nativeIdentityAbort.streamId,
                "structured-markdown-or-live-proof-mismatch",16);
            nativeIdentityAbortStructuredAck=null;
            nativeIdentityAbortCandidate="";
            nativeIdentityAbortCandidateSince=null;
          } else if(capturedText!==nativeIdentityAbortCandidate
              || (structure && nativeIdentityAbortCandidateStreamId!==nativeIdentityAbort.streamId)
              || (structure && (nativeIdentityAbortStructuredProof?.scope!==scope
                || nativeIdentityAbortStructuredProof?.action!==structure.action
                || nativeIdentityAbortStructuredProof?.responseBodyId!==structure.responseBodyId))) {
            nativeIdentityAbortCandidate=capturedText;
            nativeIdentityAbortCandidateStreamId=nativeIdentityAbort.streamId;
            nativeIdentityAbortStructuredProof=structure;
            nativeIdentityAbortStructuredAck=null;
            nativeIdentityAbortCandidateSince=abortedReplyMonotonicNow();
            if (structure) nativeIdentityAbortSettlement=structuredAbortSettlementWindow(
              nativeIdentityAbortSettlement,nativeIdentityAbort.streamId,Date.now(),startedAt+timeoutMs);
          } else if(abortedReplyStableSince(nativeIdentityAbortCandidateSince,
              {shortTextVerified:!structure})) {
            const bounded=assistantOnlyReplyText(active,capturedText);
            if(bounded.pending) {
              if (structure) rememberNativeStructuredAbortGate(active,nativeIdentityAbort.streamId,
                "structured-boundary-pending",17);
              await diagnostic(active,"native-id-aborted-terminal-await-boundary",{
                response_recovery_revision:291,
                response_recovery_native_identity_bound:true,
                response_recovery_capture_pending:true,
              });
              continue;
            }
            const finalText=String(bounded.text||"").trim();
            if((structure ? !structuredNativeCaptureMatches(structure,finalText)
                : finalText.length<3 || finalText.length>220
                  || !shortRolelessSourceOverlap(finalText,nativeIdentityAbort.terminalText)
                  || !shortRolelessSourceOverlap(finalText,nativeIdentityAbort.observed))
                || internalToolPayload(finalText) || transientText(finalText)) {
              if (structure) rememberNativeStructuredAbortGate(active,nativeIdentityAbort.streamId,
                "structured-boundary-text-unverified",17);
              nativeIdentityAbortCandidate="";
              nativeIdentityAbortCandidateSince=null;
              continue;
            }
            if(!(active.nativeFinalCaptureCommitted===true
                && active.nativeChunkComplete===true
                && !String(active.nativeTransportAckError||"")
                && (!structure || structuredNativeAckMatches(active,structure,nativeIdentityAbortStructuredAck)))) {
              if (structure && active.nativeTransferInFlight?.final) continue;
              const previousRevision=Number(active.nativeRevision||0);
              if(Date.now()-lastNativeIdentityFinalCaptureAttemptAt<nativeIdentityAbortFinalCaptureRetryMs) continue;
              lastNativeIdentityFinalCaptureAttemptAt=Date.now();
              let finalCaptureSettled=false;
              await Promise.race([
                native.capture(active,true).then(()=>{finalCaptureSettled=true;}),
                delay(structure && nativeIdentityAbortSettlement?.streamId === nativeIdentityAbort.streamId
                  ? Math.min(nativeIdentityAbortFinalCaptureTimeoutMs,
                    Math.max(1,nativeIdentityAbortSettlement.deadlineAt-Date.now()))
                  : nativeIdentityAbortFinalCaptureTimeoutMs),
              ]);
              if (structure && finalCaptureSettled && active.nativeFinalCaptureCommitted===true
                  && active.nativeChunkComplete===true && !active.nativeTransportAckError
                  && Number(active.nativeRevision||0)>previousRevision) {
                nativeIdentityAbortStructuredAck={scope,action:structure.action,
                  responseBodyId:structure.responseBodyId,markdown:structure.expected.markdown,requestId:active.requestId,
                  streamId:nativeIdentityAbort.streamId,revision:active.nativeRevision,hash:active.nativeLastHash};
              }
              if(!finalCaptureSettled) {
                if (structure) rememberNativeStructuredAbortGate(active,nativeIdentityAbort.streamId,
                  "structured-final-capture-timeout",18);
                await diagnostic(active,"native-id-aborted-terminal-final-capture-timeout",{
                  response_recovery_revision:291,
                  response_recovery_native_identity_bound:true,
                  response_recovery_final_capture_timed_out:true,
                });
                continue;
              }
            }
            if(active.nativeFinalCaptureCommitted!==true
                || active.nativeChunkComplete!==true
                || String(active.nativeTransportAckError||"")
                || (structure && !structuredNativeAckMatches(active,structure,nativeIdentityAbortStructuredAck))) {
              if (structure) rememberNativeStructuredAbortGate(active,nativeIdentityAbort.streamId,
                "structured-final-ack-unverified",18);
              await diagnostic(active,"native-id-aborted-terminal-await-final-ack",{
                response_recovery_revision:291,
                response_recovery_native_identity_bound:true,
                response_recovery_final_capture_committed:active.nativeFinalCaptureCommitted===true,
                response_recovery_final_chunk_complete:active.nativeChunkComplete===true,
                response_recovery_final_ack_error:Boolean(active.nativeTransportAckError),
              });
              continue;
            }
            const finalCapture=await finalNodeText(nativeIdentityAbort.node);
            const finalCaptureText=String(finalCapture?.text||"").trim();
            const finalIdentity=globalThis.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__
              ?.resolveRequest?.(active,nativeIdentityAbort.node,document,visible);
            const freshStructure = structure
              ? verifiedNativeIdentityAbortedShortCandidate(active,current,generating)?.structured : null;
            if((structure ? !structuredNativeCaptureMatches(structure,finalCaptureText)
                    || !structuredNativeAckMatches(active,structure,nativeIdentityAbortStructuredAck)
                    || freshStructure?.scope!==scope || freshStructure?.action!==structure.action
                    || freshStructure?.responseBodyId!==structure.responseBodyId
                    || freshStructure?.expected.markdown!==structure.expected.markdown
                  : normalize(finalCaptureText)!==normalizedCapture)
                || !scope?.isConnected || !scope.contains?.(nativeIdentityAbort.node)
                || !finalIdentity?.ok || finalIdentity.node!==scope
                || finalIdentity.candidate_count!==1
                || generating || upstreamStillWorking() || promptStillPresent(active)
                || String(active.networkStreamResponseId||"")!==nativeIdentityAbort.streamId
                || String(active.networkTerminalStreamId||"")!==nativeIdentityAbort.streamId
                || String(active.networkUnverifiedStreamId||"")!==nativeIdentityAbort.streamId) {
              if (structure) rememberNativeStructuredAbortGate(active,nativeIdentityAbort.streamId,
                "structured-final-recheck-unverified",19);
              await diagnostic(active,"native-id-aborted-terminal-final-recheck-failed",{
                response_recovery_revision:291,
                response_recovery_native_identity_bound:true,
                response_recovery_final_capture_committed:true,
                response_recovery_final_dom_stable:false,
              });
              continue;
            }
            if (structure && nativeIdentityAbortSettlement?.streamId === nativeIdentityAbort.streamId
                && Date.now() >= nativeIdentityAbortSettlement.deadlineAt) {
              rememberNativeStructuredAbortGate(active,nativeIdentityAbort.streamId,
                "structured-settlement-budget-expired",20);
              continue;
            }
            responseStarted=await ensureResponseStarted(active,responseStarted,
              "verified-aborted-sse-native-message-id-v291");
            await emit({
              type:"chat.completed",request_id:active.requestId,text:finalText,
              diagnostics:{
                response_terminal_source:"verified-aborted-sse-native-message-id-v291",
                response_terminal_dom_reconciled:true,
                response_integrity_evidence:structure
                  ? "explicit-sse-terminal+unique-native-message-id+ordered-structured-markdown+external-reply-action+stable+committed-final-snapshot-ack"
                  : "explicit-sse-terminal+unique-native-message-id+4.5s-stable+committed-final-snapshot-ack",
                response_terminal_structured_native_v1:Boolean(structure),
                response_terminal_final_chars:finalText.length,
                response_terminal_network_chars:nativeIdentityAbort.terminalText.length,
                response_terminal_stable_ms:abortedReplyStableElapsedMs(nativeIdentityAbortCandidateSince),
                network_transport_terminal_confirmed:false,
                network_transport_error:nativeIdentityAbort.error,
                network_terminal_evidence_source:nativeIdentityAbort.terminalSource,
                network_stream_id:nativeIdentityAbort.streamId,
                native_message_identity_bound:true,
                native_final_capture_committed:true,
                native_chunk_complete:true,
                response_format:"markdown",
              },
            });
            active.completed=true;
            return;
          }
        } catch(_) {
          if (nativeIdentityAbort.structured)
            rememberNativeStructuredAbortGate(active,nativeIdentityAbort.streamId,
              "structured-capture-failed",16);
          await diagnostic(active,"native-id-aborted-terminal-capture-failed",{
            response_recovery_revision:291,
            response_recovery_native_identity_bound:true,
            response_recovery_final_capture_error:true,
          });
        }
      } else if(!nativeIdentityAbort || structuredSettlementExpired) {
        if (structuredSettlementExpired)
          rememberNativeStructuredAbortGate(active,nativeIdentityAbort.streamId,
                "structured-settlement-budget-expired",20);
        nativeIdentityAbortStructuredProof=null;
        nativeIdentityAbortStructuredAck=null;
        nativeIdentityAbortCandidate="";
        nativeIdentityAbortCandidateSince=null;
      }

      // Reserve the extra window for the strict structured branch alone;
      // do not let an unrelated fallback commit during this opportunity.
      const structuredSettlementPending = structuredAbortSettlementPending(
        nativeIdentityAbortSettlement,nativeIdentityAbort,nativeIdentityAbortStructuredProof,
        nativeIdentityAbortCandidate,Date.now());

      // v200: Chrome can abort an SSE response clone after ChatGPT has rendered
      // the actual final answer. The observer has no completion authority and
      // the aborted transport is NOT a successful network terminal. Permit only
      // a positively completed same-request DOM answer: changed since the
      // pre-submit baseline, new answer toolbar, quiet network, no Stop button,
      // and an independently stable rich-text capture. The request-v6 controller
      // remains the one and only owner of chat.completed/chat.error.
      if (!structuredSettlementPending && !captureMedia && !fileCreationRequested && !imageCreationRequested
          && !confirmedTransportTerminal(active)
          && active.networkTerminalTransportErrorAt
          && Date.now() - active.networkTerminalTransportErrorAt >= 5000
          && active.networkObservedAt && Date.now() - active.networkObservedAt >= 10000
          && !generating && !upstreamStillWorking()) {
        const rendered = verifiedRolelessRichAbortCandidate(active, current)
          || verifiedRenderedAbortCandidate(active, current)
          || verifiedRolelessShortAbortCandidate(active, current)
          || verifiedShortAbortCandidate(active);
        if (rendered && Date.now() - lastAbortedRenderedCaptureAt >= 750) {
          lastAbortedRenderedCaptureAt = Date.now();
          abortCaptureScopeObservation = null;
          const captureStreamId = active.networkStreamResponseId;
          active.rolelessAnchorObservation = null;
          try {
            // Serialize the entire changed reply surface, not just the largest
            // child. The v200 TX03 case selected only a Python block while
            // preceding tables, narrative, formulas and task list were siblings.
            const parts = rendered.coverage.nodes;
            const wrapper = document.createElement("div");
            wrapper.setAttribute("class", "markdown");
            for (const part of parts) wrapper.appendChild(part.cloneNode(true));
            // Short replies have one tightly scoped network-correlated node.
            // Do not concatenate duplicate page wrappers into the reply.
            // A unique request-owned native assistant selection outranks the
            // generic toolbar ancestor, which can include a collapsed user
            // prompt in redesigned/localized pages. Serialize only that live
            // selection; never widen the capture to the conversation wrapper.
            const identity = globalThis.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__
              ?.resolveRequest?.(active, rendered.node, document, visible);
            const scopedNode = identity?.ok && identity.candidate_count === 1
              && identity.node?.isConnected && identity.node.contains?.(rendered.node)
              ? identity.node : null;
            const exactPlan = scopedNode ? exactNativePlannerText(active, scopedNode) : "";
            const requestId = active.requestId;
            const requestScope = active.nativeVerifiedReplyScope;
            const observeCaptureScope = exactPlan || rendered.shortTextVerified ? null
              : abortedCaptureScopeEvidence(parts, scopedNode, rendered.replyScope);
            const capture = exactPlan ? {text:exactPlan} : scopedNode
              ? await finalNodeText(scopedNode)
              : rendered.shortTextVerified
                ? await finalNodeText(rendered.node)
                : typeof rich?.captureFinalMarkdown === "function"
                  ? await rich.captureFinalMarkdown(wrapper) : {text:""};
            // Redesigned ChatGPT sometimes includes empty role labels in the
            // cloned reply container. Remove ONLY the known leading chrome;
            // never strip an ordinary user-authored heading in the body.
            const plainFallback=scopedNode ? "" : verifiedPlainRolelessCaptureFallback(active,rendered,capture?.text);
            const bounded = assistantOnlyReplyText(active, plainFallback || capture?.text);
            if (bounded.pending) {
              active.abortRecoveryReadOnly = {response_recovery_capture_pending:true};
              continue;
            }
            const finalText = String(bounded.text || "").trim();
            const completePartSet = parts.every(part => part.isConnected
              && visible(part) && !promptStillPresent(active));
            const rolelessAnchorState = rendered.rolelessRichVerified
              ? rolelessRichCaptureAnchorState(rendered.node, finalText) : null;
            if (rolelessAnchorState !== null && captureStreamId
                && captureStreamId === active.networkStreamResponseId) {
              active.rolelessAnchorObservation = {
                streamId: captureStreamId,
                node: rendered.node,
                state: rolelessAnchorState,
              };
            }
            // Fixed-schema read-only facts distinguish a bad serializer
            // from an unsafe candidate boundary. No prompt/body is logged.
            if (observeCaptureScope && completePartSet) {
              const observed = {requestId, streamId:captureStreamId,
                requestScope, inspect:observeCaptureScope};
              if (readAbortedCaptureScopeObservation(active, observed))
                abortCaptureScopeObservation = observed;
            }
            active.abortRecoveryReadOnly = {
              response_recovery_serializer_chars: finalText.length,
              response_recovery_expected_chars: rendered.text.length,
              response_recovery_part_set_complete: completePartSet,
              response_recovery_rich_tail_complete: rendered.rolelessRichVerified
                ? rolelessAnchorState === "matched" : null,
              response_recovery_plain_roleless_fallback: Boolean(plainFallback),
              response_recovery_compact_plain_fallback: Boolean(plainFallback && rendered.shortTextVerified),
              response_recovery_capture_pending: false,
              response_recovery_threshold_ms: abortedReplyStableThreshold(rendered),
            };
            if (completePartSet
                && (rendered.shortTextVerified
                  ? finalText.length >= (rendered.rolelessHeaderVerified ? 3 : 8)
                    && finalText.length <= 220
                    && (rendered.rolelessHeaderVerified
                      ? shortRolelessSourceOverlap(finalText, active.networkObservedText)
                      : normalize(finalText).includes(normalize(String(active.networkObservedText || "")).slice(0, 8)))
                  : finalText.length >= 240)
                && (rendered.rolelessRichVerified
                  ? finalText.length >= rendered.text.length * 0.65
                    && rolelessAnchorState === "matched"
                  : finalText.length >= rendered.text.length * 0.85)
                && !internalToolPayload(finalText)
                && !promptStillPresent(active) && !upstreamStillWorking()) {
              if (finalText !== abortedRenderedCandidate) {
                abortedRenderedCandidate = finalText;
                abortedRenderedCandidateSince = abortedReplyMonotonicNow();
              } else if (abortedReplyStableSince(abortedRenderedCandidateSince, rendered)
                  && Date.now() - Number(active.networkObservedAt || 0) >= 12000
                  && rendered.finishAction?.isConnected
                  && responseFinishActions().includes(rendered.finishAction)
                  && (rendered.rolelessRichVerified
                    ? (current.rolelessHeading?.isConnected
                      && current.rolelessUserHeading?.isConnected
                      && current.latest?.isConnected
                      && current.latest === current.rolelessHeading.nextElementSibling
                      && current.rolelessRoot === rendered.replyScope
                      && turnFollows(current.rolelessUserHeading,current.rolelessHeading)
                      && turnFollows(current.rolelessHeading,current.latest))
                    : rendered.rolelessHeaderVerified
                    ? (current.rolelessHeading?.isConnected
                      && current.rolelessUserHeading?.isConnected
                      && current.latest?.isConnected
                      && current.rolelessRoot === rendered.replyScope
                      && turnFollows(current.rolelessUserHeading, current.rolelessHeading)
                      && turnFollows(current.rolelessHeading, current.latest))
                    : replyScopeForFinishAction(current.latest, rendered.finishAction)
                        === rendered.replyScope)
                  && parts.every(node => turnFollows(node, rendered.finishAction))
                  && !upstreamStillWorking()
                  && (!rendered.shortTextVerified || (
                    normalize(String(active.networkObservedText || "")).length >=
                      (rendered.rolelessHeaderVerified ? 3 : 8)
                    && (rendered.rolelessHeaderVerified
                      ? shortRolelessSourceOverlap(finalText, active.networkObservedText)
                      : normalize(finalText).includes(normalize(String(active.networkObservedText || "")).slice(0, 8)))
                  ))) {
                responseStarted = await ensureResponseStarted(active, responseStarted,
                  "verified-aborted-stream-rendered-dom-v200");
                // Positive request-local reply container evidence from the
                // one terminal owner, offered only to read-only DOM capture.
                // Do not promote an entire roleless main/chat root.
                if (!rendered.rolelessRichVerified && !rendered.rolelessHeaderVerified &&
                    rendered.replyScope?.isConnected) {
                  active.nativeVerifiedReplyScope = rendered.replyScope;
                }
                await emit({
                  type: "chat.completed", request_id: active.requestId, text: finalText,
                  diagnostics: {
                    response_terminal_source: rendered.rolelessRichVerified
                      ? (rendered.shortTextVerified
                        ? "fresh-roleless-compact-div-v248"
                        : "fresh-roleless-rich-answer-v246")
                      : rendered.shortTextVerified
                      ? (rendered.rolelessHeaderVerified
                        ? "fresh-roleless-short-answer-v245"
                        : "verified-short-sse-rendered-answer-v207")
                      : "verified-aborted-stream-rendered-dom-v200",
                    response_terminal_dom_reconciled: true,
                    response_integrity_evidence: rendered.rolelessRichVerified
                      ? (rendered.shortTextVerified
                        ? `fresh-roleless-H4-pair+whole-compact-DIV+SSE-overlap+fresh-toolbar+${abortedReplyStableThreshold(rendered)}ms-stable`
                        : `fresh-roleless-H4-pair+whole-next-DIV+fresh-toolbar+${abortedReplyStableThreshold(rendered)}ms-stable+aborted-sse`)
                      : rendered.shortTextVerified
                      ? `same-request-short-sse+fresh-scope-toolbar+${abortedReplyStableThreshold(rendered)}ms-stable+aborted-sse`
                      : `fresh-rendered-baseline+new-finish-action+${abortedReplyStableThreshold(rendered)}ms-stable+aborted-sse`,
                    response_epoch_candidate_reason: rendered.reason,
                    response_terminal_final_chars: finalText.length,
                    response_terminal_plain_roleless_fallback: Boolean(plainFallback),
                    response_terminal_stable_ms: abortedReplyStableElapsedMs(abortedRenderedCandidateSince),
                    response_terminal_required_stable_ms: abortedReplyStableThreshold(rendered),
                    response_finish_action_count: rendered.finishActionCount,
                    response_integrity_scope: "same-answer-container-before-toolbar-v206",
                    response_terminal_live_working_guard: true,
                    response_integrity_candidate_chars: rendered.coverage.candidate_chars,
                    response_integrity_uncovered_blocks: rendered.coverage.independent_count,
                    response_integrity_merged_blocks: parts.length,
                    response_integrity_full_block_count: rendered.coverage.nodes.length,
                    response_integrity_structural_scan_nodes: rendered.coverage.scan_structural_node_count,
                    response_integrity_scan_overflow: false,
                    response_integrity_merged_final_chars: finalText.length,
                    network_transport_terminal_confirmed: false,
                    network_transport_error: String(active.networkTerminalTransportErrorReason || ""),
                    response_format: "markdown",
                  },
                });
                active.completed = true;
                return;
              }
            } else { abortedRenderedCandidate = ""; abortedRenderedCandidateSince = null; }
          } catch (_) {
            active.abortRecoveryReadOnly = {response_recovery_capture_error:true};
            abortedRenderedCandidate = "";
            abortedRenderedCandidateSince = null;
          }
        } else if (!rendered) { abortedRenderedCandidate = ""; abortedRenderedCandidateSince = null; }
        if (!active.abortRecoveryReportedAt || Date.now() - active.abortRecoveryReportedAt >= 20000) {
          active.abortRecoveryReportedAt = Date.now();
          await diagnostic(active, "aborted-sse-dom-recovery", {
            response_recovery_revision: 200,
            response_recovery_candidate_reason: current.reason,
            ...(active.abortRecoveryReadOnly || {}),
            ...shortAbortGateEvidence(active, current),
            response_recovery_candidate_chars: String(current.text || "").length,
            response_recovery_finish_actions: responseFinishActions()
              .filter(button => !active.baselineFinishActions.has(button)).length,
            response_recovery_mergeable_blocks: current.latest
              ? renderedResponseBoundaryEvidence(active, current.latest).nodes.length : null,
            response_recovery_uncovered_blocks: current.latest
              ? renderedResponseBoundaryEvidence(active, current.latest).independent_count : null,
            response_recovery_uncovered_chars: current.latest
              ? renderedResponseBoundaryEvidence(active, current.latest).independent_chars : null,
            response_recovery_scan_overflow: current.latest
              ? renderedResponseBoundaryEvidence(active, current.latest).scan_overflow : null,
            response_recovery_structural_scan_nodes: current.latest
              ? renderedResponseBoundaryEvidence(active, current.latest).scan_structural_node_count : null,
            response_recovery_finish_after_all_blocks: Boolean(
              verifiedRenderedAbortCandidate(active, current)),
            response_recovery_native_working: upstreamStillWorking(),
            response_recovery_scoped_finish_actions: current.latest
              ? responseFinishActions().filter(button =>
                  !active.baselineFinishActions.has(button)
                  && replyScopeForFinishAction(current.latest, button)).length : 0,
            response_recovery_stable_ms: abortedRenderedCandidateSince !== null
              ? abortedReplyStableElapsedMs(abortedRenderedCandidateSince) : 0,
            response_recovery_network_quiet_ms: Date.now() - active.networkObservedAt,
            network_stream_error: String(active.networkTerminalTransportErrorReason || ""),
          });
        }
      } else {
        abortedRenderedCandidate = "";
        abortedRenderedCandidateSince = null;
      }

      // A DOM pause or a missing Stop button cannot override an observed SSE
      // response that has not reached a verified assistant terminal.
      if (active.networkStreamEndedWithoutTerminalAt && !captureMedia
          && (!networkTerminalAt || (active.networkTerminalTransportErrorAt
              && !confirmedTransportTerminal(active)))
          && (!active.networkUnverifiedWaitReportedAt
            || Date.now() - active.networkUnverifiedWaitReportedAt >= 15000)) {
        active.networkUnverifiedWaitReportedAt = Date.now();
        await diagnostic(active, "unverified-network-await-page-terminal", {
          network_unverified_wait_policy: "same-request-working-ui-image-tool-grace-v344",
          network_unverified_image_creation_requested: imageCreationRequested,
          network_unverified_idle_failure_grace_ms: imageCreationRequested ? 180000 : 20000,
          network_unverified_provisional_terminal_seen: Boolean(networkTerminalAt),
          network_unverified_transport_error_seen:
            Boolean(active.networkTerminalTransportErrorAt),
          network_unverified_elapsed_ms: Math.max(0,
            Date.now() - Number(active.networkStreamEndedWithoutTerminalAt || 0)),
          network_unverified_page_working: upstreamStillWorking(),
          network_unverified_generation_control: Boolean(generating),
          network_unverified_newer_stream: Boolean(active.networkStreamResponseId
            && active.networkUnverifiedStreamId
            && active.networkStreamResponseId !== active.networkUnverifiedStreamId),
          network_unverified_assistant_scope: Boolean(active.nativeVerifiedReplyScope?.isConnected),
        });
      }
      // Previously the quiet-page error gate could fire on the SAME tick a
      // strict structured capture first started its stability timer. Delay
      // failure only while that exact verified capture is in its bounded
      // settlement window; none of the success authority gates is weakened.
      if (!structuredSettlementPending && unverifiedNetworkFailureReady(active, Date.now(), upstreamStillWorking(),
          generating, captureMedia, imageCreationRequested)) {
        let provisionalCheckpoint = null;
        // Optional preview extraction must never delay/change the sole
        // fail-closed terminal if the live DOM has become unavailable.
        try {
          if (!captureMedia && !fileCreationRequested && !imageCreationRequested)
            provisionalCheckpoint = exactNativeFailureCheckpoint(active,current);
        } catch (_) {
          active.nativeProvisionalCheckpointGate = "capture-failed";
          active.nativeProvisionalCheckpointGateRequestId = active.requestId;
          active.nativeProvisionalCheckpointGateStreamId = String(active.networkStreamResponseId || "");
        }
        await emit({
          type: "chat.error", request_id: active.requestId,
          ...(provisionalCheckpoint ? {native_provisional_checkpoint_v1:provisionalCheckpoint} : {}),
          error_code: "network_stream_unverified_terminal",
          error: "ChatGPT network stream ended without a verified assistant completion",
          diagnostics: {
            response_integrity_guard: "verified-network-terminal-v314",
            network_unverified_provisional_terminal_seen:
              Boolean(active.networkTerminalAt),
            network_unverified_transport_error_seen:
              Boolean(active.networkTerminalTransportErrorAt),
            network_stream_unverified_end: true,
            response_recovery_roleless_last_anchor_state_v1: latestRolelessAnchorStateForFailure(active, current),
            response_recovery_capture_scope_v1: readAbortedCaptureScopeObservation(active, abortCaptureScopeObservation),
            network_unverified_fail_closed_after_page_idle: true,
            network_unverified_image_creation_requested: imageCreationRequested,
            network_unverified_idle_failure_grace_ms: imageCreationRequested ? 180000 : 20000,
            network_stream_id: String(active.networkStreamResponseId || ""),
            network_unverified_stream_id: String(active.networkUnverifiedStreamId || ""),
            network_terminal_stream_id: String(active.networkTerminalStreamId || ""),
            network_terminal_evidence_source: String(active.networkTerminalEvidenceSource || ""),
            network_terminal_stream_matches_response: Boolean(active.networkTerminalStreamId
              && active.networkTerminalStreamId === active.networkStreamResponseId
              && active.networkTerminalStreamId === active.networkUnverifiedStreamId),
            network_terminal_transport_error: String(active.networkTerminalTransportErrorReason || "").slice(0, 80),
            network_terminal_transport_error_at: Number(active.networkTerminalTransportErrorAt || 0),
            native_message_identity_bound: active.nativeMessageIdentityBound === true,
            native_message_identity_reason: String(active.nativeMessageIdentityReason || "").slice(0, 40),
            native_reply_scope_bound: Boolean(active.nativeVerifiedReplyScope?.isConnected),
            native_identity_abort_base_gates_satisfied: Boolean(
              !captureMedia && !fileCreationRequested && !imageCreationRequested
              && active.nativeMessageIdentityBound === true
              && active.nativeMessageIdentityReason === "verified-native-message-id"
              && active.networkTerminalTransportErrorReason === "network-observer-read-AbortError"
              && active.networkTerminalStreamId
              && active.networkTerminalStreamId === active.networkStreamResponseId
              && active.networkTerminalStreamId === active.networkUnverifiedStreamId
              && active.nativeVerifiedReplyScope?.isConnected),
            native_identity_abort_candidate_seen: Boolean(nativeIdentityAbortCandidate),
            native_structured_abort_gate: current?.reason === "fresh-roleless-compact-div-v248"
              ? (active.nativeStructuredAbortReasonRequestId === active.requestId
                && active.nativeStructuredAbortReasonStreamId === String(active.networkStreamResponseId || "")
                ? String(active.nativeStructuredAbortReason || "structured-candidate-not-invoked").slice(0,60)
                : "structured-candidate-not-invoked")
              : "",
            native_structured_wrapper_observation_v1: current?.reason === "fresh-roleless-compact-div-v248"
              && active.nativeStructuredAbortReasonRequestId===active.requestId
              && active.nativeStructuredAbortReasonStreamId===String(active.networkStreamResponseId||"")
              && ["structured-coverage-widget-wrapper-node-not-visible","structured-coverage-header-absent-wrapper-node-not-visible"]
                .includes(active.nativeStructuredAbortReason)
              ? active.nativeStructuredWrapperObservation || null : null,
            native_provisional_checkpoint_gate: active.nativeProvisionalCheckpointGateRequestId === active.requestId
              && active.nativeProvisionalCheckpointGateStreamId === String(active.networkStreamResponseId || "")
              ? String(active.nativeProvisionalCheckpointGate || "").slice(0,60) : "",
            native_identity_abort_candidate_stable_ms: nativeIdentityAbortCandidateSince === null
              ? 0 : Math.max(0, abortedReplyMonotonicNow() - nativeIdentityAbortCandidateSince),
            native_identity_abort_final_capture_attempted: Number(lastNativeIdentityFinalCaptureAttemptAt || 0) > 0,
            native_boundary_candidate_kind: String(current?.reason || "").slice(0, 60),
            native_boundary_candidate_chars: String(current?.text || "").length,
            native_final_capture_committed: active.nativeFinalCaptureCommitted === true,
            native_chunk_complete: active.nativeChunkComplete === true,
            native_transport_ack_error: String(active.nativeTransportAckError || "").slice(0, 80),
            network_unverified_elapsed_ms: Math.max(0,
              Date.now() - Number(active.networkStreamEndedWithoutTerminalAt || 0)),
            network_unverified_page_working: upstreamStillWorking(),
            network_unverified_generation_control: Boolean(generating),
          },
        });
        return;
      }
      if (responseStarted && lastText && !generating && !captureMedia && !active.networkStreamSeen
          && stableSince && Date.now() - stableSince >= 1000) {
        let settleStableSince = Date.now();
        let settledText = lastText;
        let settledState = current;
        let settledFinal = { text: lastText, image_inlined_count: 0, image_inlined_bytes: 0 };
        while (!active.cancelled && Date.now() - settleStableSince < 3000) {
          if (isGenerating()) {
            settleStableSince = 0;
            break;
          }
          const candidateState = currentAssistantState(active);
          if (!candidateState.isNew || !candidateState.latest) {
            settleStableSince = 0;
            break;
          }
          const candidateFinal = await finalNodeText(candidateState.latest);
          const candidateText = candidateFinal.text || candidateState.text || settledText;
          if (candidateText && (candidateText !== settledText || candidateState.identity !== settledState.identity)) {
            settledText = candidateText;
            settledState = candidateState;
            settledFinal = candidateFinal;
            lastText = await updateCapturedText(active, candidateText, lastText);
            lastIdentity = candidateState.identity || lastIdentity;
            settleStableSince = Date.now();
          } else {
            settledState = candidateState;
            settledFinal = candidateFinal;
          }
          await delay(180);
        }
        if (settleStableSince && !isGenerating() && Date.now() - settleStableSince >= 3000) {
          const finalText = settledText || lastText;
          await emit({
            type: "chat.completed",
            request_id: active.requestId,
            text: finalText,
            diagnostics: {
              response_epoch_revision: 69,
              response_terminal_settle_revision: 82,
              response_terminal_source: "dom-stable-v6",
              response_terminal_stable_ms: Date.now() - settleStableSince,
              response_epoch_candidate_reason: settledState.reason,
              response_format: "markdown",
              response_image_inlined_count: settledFinal.image_inlined_count || 0,
              response_image_inlined_bytes: settledFinal.image_inlined_bytes || 0,
            },
          });
          active.completed = true;
          return;
        }
        stableSince = Date.now();
      }
      await delay(120);
    }

    if (active.cancelled) await emit({ type: "chat.cancelled", request_id: active.requestId, reason: String(active.cancelReason || "Cancelled by API client") });
    else await emit({ type: "chat.error", request_id: active.requestId, error: fileCreationRequested
      ? "ChatGPT did not deliver all required verified downloadable file bytes before the deadline"
      : imageBuildArtifactObserved
        ? "ChatGPT returned an image-building command, but no verified transferable image was captured"
      : imageCreationRequested && imageHandoffObserved
        ? "ChatGPT generated image media but no transferable image was captured before the request timeout"
      : Number(active.networkTerminalTransportErrorAt || 0) > 0
        ? "ChatGPT network transport ended without a verifiable final answer: "
          + String(active.networkTerminalTransportErrorReason || "stream-incomplete")
        : active.networkTerminalAt && !confirmedTransportTerminal(active)
          ? "ChatGPT emitted a provisional end-turn, but the network stream never ended cleanly"
          : "Timed out waiting for ChatGPT response", diagnostics: {
        response_epoch_revision: 69,
        network_terminal_completion_guard: "clean-same-stream-eof-v199",
        network_terminal_provisional: Boolean(active.networkTerminalAt),
        network_transport_terminal_confirmed: confirmedTransportTerminal(active),
        network_terminal_transport_error: String(active.networkTerminalTransportErrorReason || ""),
        network_terminal_transport_error_at: Number(active.networkTerminalTransportErrorAt || 0),
        media_file_creation_requested: fileCreationRequested,
        media_native_file_failed_types: active.mediaNativeFileFailedTypes || [],
        media_native_file_failure_stages: active.mediaNativeFileFailureStages || {},
        media_native_file_captured_types: active.mediaNativeFileCapturedTypes || [],
        media_native_file_attempt_counts: active.mediaNativeFileAttemptCounts || {},
        media_local_build_command_observed: imageBuildArtifactObserved,
        media_image_creation_requested: imageCreationRequested,
        media_baseline_key_count: Number(active.baselinePageMedia?.keys?.size || 0),
        media_capture_attempts: Number(active.mediaCaptureAttempts || 0),
        media_transfer_stats: active.mediaCaptureTransferStats || null,
        media_last_scan_candidates: Number(active.mediaLastScanCandidates || 0),
        media_last_scan_new_candidates: Number(active.mediaLastScanNewCandidates || 0),
        media_last_trusted_fresh_sources: Number(active.mediaLastTrustedNewSources || 0),
        media_last_baseline_excluded: Number(active.mediaLastBaselineExcluded || 0),
        media_last_eligibility_excluded: Number(active.mediaLastEligibilityExcluded || 0),
        ...(imageHandoffObserved && {
          internal_tool_handoff_without_media: true,
          media_capture_attempts: Number(active.mediaCaptureAttempts || 0),
          media_capture_candidate_chars: Number(active.mediaCaptureLastChars || 0),
          media_capture_inline_count: Number(active.mediaCaptureLastInlined || 0),
          media_capture_embedded_count: Number(active.mediaCaptureLastEmbedded || 0),
          media_transfer_stats: active.mediaCaptureTransferStats,
          media_capture_origin: active.mediaCaptureOrigin || "none",
          media_last_scan_candidates: Number(active.mediaLastScanCandidates || 0),
          media_last_scan_new_candidates: Number(active.mediaLastScanNewCandidates || 0),
        }),
      } });
  }

  async function runRequest(message) {
    // v6 is the only authority for request admission and request terminal
    // delivery in this tab. No outer listener may emit a competing chat.error.
    if (state.active) {
      await emit({type:"chat.error",request_id:String(message.requestId||""),
        error:"This ChatGPT tab is already handling another request",
        diagnostics:{request_controller:"request-v6",reason:"busy"}});
      return;
    }
    const prompt = String(message.prompt || "").trim();
    if (!prompt) {
      await emit({type:"chat.error",request_id:String(message.requestId||""),
        error:"Prompt is empty",diagnostics:{request_controller:"request-v6",reason:"empty-prompt"}});
      return;
    }
    const active = {
      requestId: String(message.requestId || ""),
      prompt,
      promptNormalized: normalize(prompt),
      promptComposer: null,
      submitStartedAt: 0,
      options: message.options || {},
      attachmentCount: Array.isArray(message.attachments) ? message.attachments.length : 0,
      cancelled: false,
      completed: false,
      visibilityRecoveryTriggers: new Set(),
      visibilityRecoveryInFlight: false,
      responseStarted: false,
      baselineCount: 0,
      baselineIdentity: "",
      baselineIds: new Set(),
      baselineNodes: new Set(),
      baselineUserTurns: new Set(),
      baselinePageMedia: null,
      mediaSourceFingerprint: "",
      mediaSourceStableAt: 0,
      baselineLatestNode: null,
      baselineLatestTurn: null,
      baselineLatestText: "",
      lastCaptureAt: 0,
      lastCapturedText: "",
      networkObservedText: "",
      networkObservedAt: 0,
      networkTerminalText: "",
      networkTerminalAt: 0,
      networkTerminalStreamId: "",
      networkTerminalSequence: 0,
      networkTerminalChunks: 0,
      networkTerminalBytes: 0,
      networkTerminalEvidenceSource: "",
      networkTerminalTransportDoneAt: 0,
      networkTerminalTransportStreamId: "",
      networkTerminalTransportErrorAt: 0,
      networkTerminalTransportErrorReason: "",
      baselineFinishActions: null,
      baselineRolelessHeadings: null,
      nativeVerifiedReplyScope: null,
      nativeBindingEvidence: "",
      nativeBindingPhase: "",
      networkStreamSeen: false,
      networkStreamResponseAt: 0,
      networkStreamResponseStatus: 0,
      networkStreamResponseId: "",
      networkUpstreamResponseAt: 0,
      networkUpstreamResponseStatus: 0,
      networkUpstreamResponseId: "",
      networkStreamEndedWithoutTerminalAt: 0,
      networkUnverifiedStreamId: "",
      networkUnverifiedWaitReportedAt: 0,
      dispatchTimingStartedAt: performance.now(),
      dispatchStageEvidence: {},
    };
    state.active = active;
    if (v5) v5.active = active;
    const onVisibilityChange = () => recoverPageVisibility(active, "page-event");
    document.addEventListener("visibilitychange", onVisibilityChange);
    window.addEventListener("blur", onVisibilityChange);
    const probeSupervisor = globalThis.__CHAT2API_PROBE_SUPERVISOR_V1__;
    try { probeSupervisor?.begin?.(active); } catch (_) {}

    try {
      // Diagnostic delivery is intentionally nonblocking; it must never delay
      // request startup or distort the dispatch stages being measured.
      void diagnostic(active, "dispatch-started", {
        request_v6_dispatch_timing_version: 1,
        request_v6_dispatch_elapsed_ms: 0,
        request_v6_dispatch_stage_evidence_v1: {},
      }).catch(() => {});

      const interruption = globalThis.__CHAT2API_INTERRUPTION_GUARD_V72__;
      await runDispatchStage(
        active,
        "resolve_blocking_interruption",
        typeof interruption?.resolveBlockingInterruption === "function"
          ? () => interruption.resolveBlockingInterruption({force:true,phase:"before-request"})
          : null,
      );

      // Upload preparation does not write the prompt. The page stays
      // request-owned and cannot be cleaned by the standby preflight.
      assertUiMutationLease(active);
      await runDispatchStage(active, "prepare_attachments", async () => {
        const attachmentSpecs = Array.isArray(message.attachments) ? message.attachments : [];
        if (!attachmentSpecs.length) return;
        // The server grants this Worker access only to files attached to this
        // exact live request; preserve the same request ID through the bridge.
        const multimodal = globalThis.__CHAT2API_MULTIMODAL_V4__;
        if (typeof multimodal?.attach !== "function") {
          throw new Error("The request-scoped multimodal attachment controller is unavailable");
        }
        const prepared = await multimodal.attach(attachmentSpecs, {
          request_id: active.requestId,
        });
        if (prepared?.attachment_verified !== true
            || Number(prepared.attachments_count) !== attachmentSpecs.length) {
          throw new Error("ChatGPT did not verify every attachment for this request");
        }
        active.attachmentPrepare = {
          attachments_count: Number(prepared.attachments_count),
          attachment_prepare_ms: Number(prepared.attachment_prepare_ms || 0),
          attachment_verification_revision: Number(prepared.attachment_verification_revision || 0),
          attachment_names: Array.isArray(prepared.attachment_names) ? prepared.attachment_names : [],
        };
        void diagnostic(active, "attachments-prepared", active.attachmentPrepare).catch(() => {});
      });

      const draftOwnership = globalThis.__CHAT2API_DRAFT_OWNERSHIP_V44__;
      active.requireUiMutationLease = true;
      // Wait only inside this request's remaining budget, leaving time for
      // verification and submit. Never write after a cancellation in the queue.
      const remainingMs = Number(active.options.timeout_seconds || 300) * 1000 - (dispatchElapsedMs(active) || 0);
      const waitMs = remainingMs - Math.min(15000, remainingMs / 2);
      const composerWaitEvidence = {};
      const uiMutationLease = await runDispatchStage(active, "wait_for_composer", async () => {
        if (!Number.isFinite(waitMs) || waitMs < 250) throw new Error("Request deadline reached before composer acquisition");
        return draftOwnership?.acquireUiMutationLease?.(
          active.requestId, "request-compose-submit", waitMs,
          () => active.cancelled || state.active !== active, composerWaitEvidence,
        );
      }, composerWaitEvidence);
      if (!uiMutationLease) throw new Error("Worker composer UI mutation lease is unavailable");
      active.uiMutationLease = uiMutationLease;
      active.profileComposerLease = uiMutationLease.profileLease || null;
      try {
        assertUiMutationLease(active);
        await runDispatchStage(active, "write_prompt", async () => {
          await writePrompt(active, prompt);
          await active.profileComposerLease.finishWriting();
        });
        await runDispatchStage(active, "submit_and_confirm", () => submitAndConfirm(active));
        // Retained text keeps this tab out of service until verified clean.
        const composerEmptyAfterSubmit = !composerText();
        const stableComposerClean = composerEmptyAfterSubmit
          ? await draftOwnership?.markProfileComposerClean?.() === true
          : false;
        if (!stableComposerClean) {
          await draftOwnership?.markProfileComposerDirty?.(
            active.requestId, composerEmptyAfterSubmit
              ? "submit-confirmed-but-empty-proof-not-stable"
              : "submit-confirmed-but-composer-not-empty",
          );
        }
        void diagnostic(active, "profile-composer-post-submit", {
          profile_composer_empty_after_submit: composerEmptyAfterSubmit,
          profile_composer_lock_revision: 1,
        }).catch(() => {});
      } finally {
        // Failed writes may terminate before verification.
        await active.profileComposerLease?.finishWriting?.();
        // The tab-local lease ends after submit confirmation, but the
        // Worker-wide profile lease remains held until success is known or
        // failure cleanup has completed in the outer catch.
        try { uiMutationLease.release({ deferProfileRelease: true }); } catch (_) {}
        if (active.uiMutationLease === uiMutationLease) active.uiMutationLease = null;
        active.requireUiMutationLease = false;
      }
      try { await active.profileComposerLease?.release?.(); } catch (_) {}
      active.profileComposerLease = null;
      await monitor(active);
    } catch (error) {
      // Clean the exact unsent automation draft before emitting the terminal:
      // the background may recycle this window immediately after the error.
      let draftCleanup = null;
      try {
        draftCleanup = await globalThis.__CHAT2API_DRAFT_OWNERSHIP_V44__?.cleanupFailedRequest?.(active);
      } catch (_) { draftCleanup = { cleared: false, reason: "cleanup-exception" }; }
      // Finish exact cleanup before another writer can take ownership.
      try { await active.profileComposerLease?.release?.(); } catch (_) {}
      active.profileComposerLease = null;
      await emit({
        type: "chat.error",
        request_id: active.requestId,
        error: String(error?.message || error),
        ...(active.composerFailureCode ? {error_code:active.composerFailureCode} :
          typeof error?.code === "string" && /^composer_[a-z_]{1,60}$/.test(error.code)
            ? {error_code:error.code} : {}),
        diagnostics: {
          request_controller: "request-v6",
          response_epoch_revision: 69,
          request_v6_dispatch_timing_version: 1,
          request_v6_dispatch_elapsed_ms: dispatchElapsedMs(active),
          request_v6_dispatch_stage_evidence_v1: { ...(active.dispatchStageEvidence || {}) },
          ...(error?.diagnostics || {}),
          ...(draftCleanup ? {
            failed_request_draft_cleared: draftCleanup.cleared === true,
            failed_request_draft_cleanup_reason: String(draftCleanup.reason || "").slice(0, 80),
            failed_request_draft_cleanup_pending: draftCleanup.cleanup_pending === true,
          } : {}),
        },
      });
    } finally {
      document.removeEventListener("visibilitychange", onVisibilityChange);
      window.removeEventListener("blur", onVisibilityChange);
      if (state.active === active) {
        // Release the page-world model rewrite only when this request-v6
        // lifecycle is terminal. A native /conversation SSE EOF may be an
        // intermediate tool turn and must not revoke a still-active request.
        try {
          globalThis.postMessage({
            source: "chat2api-model-authority-v144",
            request_id: active.requestId,
            authority: null,
            terminal: true,
          }, "*");
        } catch (_) {}
        state.active = null;
      }
      if (v5?.active === active) v5.active = null;
    }
  }

  state.contract = Object.freeze({
    // One shared read-only editor/composer distinction used by the native
    // evidence observer. Neither observer nor helper owns a terminal decision.
    hasUntrustedReplyInput,
    currentAssistantState,
    currentUserTurn,
    refreshAssistantBaseline,
    promptMatchesText,
    promptMatchEvidence,
    promptDriftSummary,
    editorLayoutWhitespaceEvidence,
    turnFollows,
    plainNodeText,
    finalNodeText,
    isGenerating,
    isImageCreationRequest,
    isLocalImageBuildCommand,
    mediaHandoffTerminalReady,
  });

  const listener = (message, sender, sendResponse) => {
    if (message.type === "chat2api.request") {
      const quota = globalThis.__CHAT2API_CONVERSATION_QUOTA_FAILOVER_V95__;
      const blocked = quota?.preDispatchBlockText?.() || "";
      if (blocked) {
        quota.requestFailover(String(message.requestId || ""), blocked,
          "pre-dispatch-disabled-conversation").catch(() => {});
        sendResponse({ ok: true, controller: "request-v6", revision: 69,
          reroute_pending: true, request_id: String(message.requestId || "") });
        return false;
      }
      runRequest(message);
      sendResponse({ ok: true, controller: "request-v6", revision: 69,
        request_id: String(message.requestId || "") });
      return false;
    }
    if (message.type === "chat2api.cancel") {
      const matched = Boolean(state.active && state.active.requestId === message.requestId);
      if (matched) {
        try {
          globalThis.__CHAT2API_DRAFT_OWNERSHIP_V44__?.cancelUiMutationLease?.(message.requestId);
        } catch (_) {}
        state.active.cancelled = true;
      }
      sendResponse({ ok: true, controller: "request-v6", revision: 69, matched_request: matched });
      return false;
    }
    if (typeof priorListener === "function") return priorListener(message, sender, sendResponse);
    return false;
  };

  state.listener = listener;
  // Historical lifecycle/hygiene overlays still discover the request owner
  // through the v5 compatibility surface. Point that surface at v6 before those
  // overlays load so they wrap this listener rather than accidentally restoring
  // the stale count-based v5 response classifier.
  if (v5) v5.listener = listener;
  chrome.runtime.onMessage.addListener(listener);
})();
