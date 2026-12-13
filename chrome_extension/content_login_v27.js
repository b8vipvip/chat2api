(() => {
  const KEY = "__CHAT2API_LOGIN_DETECTOR_V27__";
  if (globalThis[KEY]) return;

  const normalize = value => String(value || "")
    .replace(/[\u200B-\u200D\uFEFF]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  const AUTH_CONTROL_RE = /^(log\s*in|sign\s*in|sign\s*up|登录|登入|注册|註冊)$/i;

  function visible(node) {
    if (!(node instanceof Element)) return false;
    const rect = node.getBoundingClientRect();
    const style = getComputedStyle(node);
    return rect.width > 0 && rect.height > 0 && style.display !== "none" && style.visibility !== "hidden" && Number(style.opacity || 1) > 0;
  }

  // Single DOM authority for login, request, draft and isolation. A candidate
  // editor is not itself evidence that its account-tool surfaces are clean.
  const COMPOSER_SELECTORS = [
    "#prompt-textarea",
    "form[data-type='unified-composer'] textarea",
    "form[data-type='unified-composer'] [contenteditable='true']",
    "textarea[placeholder]",
    "div[contenteditable='true'][data-lexical-editor='true']",
    "div[contenteditable='true'].ProseMirror",
    "[contenteditable='true'][role='textbox']",
  ];
  const CHAT_CONTROLS = [
    "button[data-testid='send-button']", "button[data-testid='stop-button']",
    "[data-testid='composer-plus-btn']", "[data-testid='voice-mode-button']",
    "button[aria-label='Send prompt']", "button[aria-label='Send message']",
    "button[aria-label*='发送提示']", "button[aria-label*='发送消息']",
    "button[aria-label='Start voice mode']", "button[aria-label='Start voice']",
    "button[aria-label='Voice mode']", "button[aria-label='Add photos and files']",
    "button[aria-label='Attach files']", "button[aria-label='开启语音模式']",
  ].join(",");
  const EXPLICIT_SCOPE = "form[data-type='unified-composer'],[data-testid='composer'],[data-testid='composer-container']";
  // Observed ChatGPT responsive home composer: the footer contains both
  // the markdown editor and the separate leading/trailing control groups.
  // Do not use the localized labels, generated classes, or the DOM depth.
  const RESPONSIVE_FOOTER = "[data-composer-footer-responsive]";
  const RESPONSIVE_EDITOR = "[contenteditable='true'][role='textbox'][data-composer-markdown]";
  const RESPONSIVE_INPUT = "[data-composer-input]";
  const RESPONSIVE_CONTROLS = [
    "button[data-composer-navigation-target='add-context']",
    "button[data-composer-voice-start='true']",
  ].join(",");
  const HIDDEN_SCOPE = "[hidden],[inert],[aria-hidden='true']";
  const DIALOG_SCOPE = "[role='dialog'],[aria-modal='true']";

  function resolveComposer({diagnostics=false}={}) {
    const probe = {candidate_matches:0,visible_editor_matches:0,dialog_editor_matches:0,
      layoutless_scope_matches:0,control_matches:0,unique_editor_count:0,
      canonical_editor_matches:0,form_ancestor_matches:0,explicit_scope_matches:0,
      hidden_ancestor_matches:0,form_eligible_matches:0,form_control_matches:0,
      responsive_footer_matches:0,responsive_structure_matches:0,
      editor_kinds:[],ancestor_shapes:[],strategy:"not_found"};
    const seen = new Set(), candidates = [];
    const hasControls = root => [...root.querySelectorAll(CHAT_CONTROLS)].some(visible);
    const eligible = (root, editor) => {
      if (!root || root===document.body || root===document.documentElement ||
          !root.contains?.(editor) || root.closest?.(HIDDEN_SCOPE)) return false;
      if (visible(root)) return true;
      const style=getComputedStyle(root);
      if(style.display==="contents" && style.visibility!=="hidden" &&
         style.visibility!=="collapse" && Number(style.opacity||1)>0){
        probe.layoutless_scope_matches++;
        return true;
      }
      return false;
    };
    // Fixed vocabulary only: no page text, class names, IDs, URLs or attributes.
    const shape = editor => {
      const path=[];
      for(let node=editor,depth=0;node && depth<16;node=node.parentElement,depth++){
        const raw=String(node.tagName||"").toLowerCase();
        const tag=["div","form","textarea","main","section","article","span","body","html","p","button"].includes(raw)?raw:"other";
        const flags=(node.matches?.(EXPLICIT_SCOPE)?1:0)+(node.matches?.(HIDDEN_SCOPE)?2:0)+
          (getComputedStyle(node).display==="contents"?4:0)+(visible(node)?8:0)+(hasControls(node)?16:0);
        path.push(tag+":"+flags);
        if(node===document.body || node===document.documentElement)break;
      }
      return path.join("/");
    };
    for (const selector of COMPOSER_SELECTORS) {
      for (const editor of document.querySelectorAll(selector)) {
        probe.candidate_matches++;
        if (!visible(editor)) continue;
        probe.visible_editor_matches++;
        if (seen.has(editor)) continue;
        seen.add(editor);
        if (diagnostics && probe.ancestor_shapes.length<3)probe.ancestor_shapes.push(shape(editor));
        if (editor.closest?.(DIALOG_SCOPE)) { probe.dialog_editor_matches++; continue; }
        if (editor.closest?.(HIDDEN_SCOPE)) { probe.hidden_ancestor_matches++; continue; }
        const canonical=editor.id==="prompt-textarea";
        const explicit=editor.closest?.(EXPLICIT_SCOPE);
        const form=editor.closest?.("form");
        if(canonical)probe.canonical_editor_matches++;
        if(form)probe.form_ancestor_matches++;
        const formEligible=eligible(form,editor);
        const formHasControls=Boolean(formEligible && hasControls(form));
        if(formEligible)probe.form_eligible_matches++;
        if(formHasControls)probe.form_control_matches++;
        if(diagnostics && probe.editor_kinds.length<3){
          const tag=String(editor.tagName||"").toLowerCase();
          probe.editor_kinds.push(tag==="textarea"?"textarea":editor.matches?.("[data-lexical-editor='true']")?"lexical":
            editor.matches?.(".ProseMirror")?"prosemirror":editor.matches?.("[contenteditable='true'][role='textbox']")?"editable_textbox":"other");
        }
        if(explicit)probe.explicit_scope_matches++;
        const footer=editor.closest?.(RESPONSIVE_FOOTER);
        if(footer)probe.responsive_footer_matches++;
        const input=editor.closest?.(RESPONSIVE_INPUT);
        const responsiveEditors=footer?[...footer.querySelectorAll(RESPONSIVE_EDITOR)].filter(node=>visible(node)&&!node.closest?.(HIDDEN_SCOPE)&&!node.closest?.(DIALOG_SCOPE)):[];
        const responsive=Boolean(editor.matches?.(RESPONSIVE_EDITOR) &&
          form && footer && form.contains?.(footer) && eligible(footer,editor) &&
          input && footer.contains?.(input) && input.contains?.(editor) &&
          responsiveEditors.length===1 && responsiveEditors[0]===editor &&
          [...footer.querySelectorAll(RESPONSIVE_CONTROLS)].some(node=>visible(node)&&!node.closest?.(HIDDEN_SCOPE)&&!node.closest?.(DIALOG_SCOPE)));
        if(responsive)probe.responsive_structure_matches++;
        let scope=null,strategy="not_found",rank=0;
        if(eligible(explicit,editor)){scope=explicit;strategy="explicit_scope";rank=3;}
        else if(canonical && formEligible){scope=form;strategy="canonical_form";rank=3;}
        else if(responsive){scope=formEligible?form:footer;strategy="responsive_composer";rank=3;}
        // Chat controls can be siblings of a deeply nested editor, outside
        // the bounded ancestor walk. Require the same positive control proof
        // within its actual visible form; an arbitrary form alone is unsafe.
        else if(formHasControls){scope=form;strategy="control_form";rank=2;probe.control_matches++;}
        else{
          let root=editor.parentElement;
          for(let depth=0;root && depth<6;depth++,root=root.parentElement){
            if(root===document.body || root===document.documentElement)break;
            if(!hasControls(root))continue;
            probe.control_matches++;
            if(!eligible(root,editor))continue;
            scope=eligible(form,editor)&&form.contains?.(root)?form:root;
            strategy=scope===form?"control_form":"control_scope";rank=2;break;
          }
        }
        // Preserve the old canonical editor identity without accepting an
        // arbitrary form. No local mutation scope is invented: the isolation
        // caller must inspect the entire document, read-only, in this case.
        if(canonical && !scope){strategy="canonical_document_scan";rank=1;}
        candidates.push({editor,scope,strategy,rank,canonical});
      }
    }
    probe.unique_editor_count=candidates.length;
    const ranked=candidates.filter(item=>item.rank>0).sort((a,b)=>Number(b.canonical)-Number(a.canonical)||b.rank-a.rank);
    const best=ranked[0];
    const ambiguous=best && ranked.some(item=>item!==best && item.canonical===best.canonical && item.rank===best.rank);
    if(ambiguous){probe.strategy="ambiguous_editor";return {editor:null,scope:null,scanRoot:null,probe};}
    if(best){
      probe.strategy=best.strategy;
      return {editor:best.editor,scope:best.scope,scanRoot:best.scope||(best.canonical?document:null),probe};
    }
    // A passive visible-editor signal can support login diagnostics but
    // cannot grant mutation or dispatch authority without an isolation scope.
    return {editor:candidates.length===1?candidates[0].editor:null,scope:null,scanRoot:null,probe};
  }

  // Read-only busy evidence from the verified Composer scope. The real
  // responsive page replaces a disabled, busy Stop control with a disabled,
  // busy voice-start control before restoring the idle voice button.
  // Neither observation is submission proof or a response terminal.
  function composerGenerationBusy() {
    const resolution=resolveComposer();
    if(!resolution.editor || !resolution.scope)return false;
    const footer=resolution.editor.closest?.(RESPONSIVE_FOOTER);
    const root=footer && resolution.scope.contains?.(footer) ? footer : resolution.scope;
    const selectors=[
      "button[data-testid='stop-button']","button[aria-label='Stop streaming']",
      "button[aria-label='Stop generating']","button[aria-label='停止']",
      "button[aria-label='停止生成']","button[aria-label='停止回答']",
      "button[data-composer-voice-start='true'][aria-busy='true']",
    ].join(",");
    return [...root.querySelectorAll(selectors)].some(node=>{
      if(!visible(node) || node.closest?.(HIDDEN_SCOPE) || node.closest?.(DIALOG_SCOPE))return false;
      // Disabled stop still indicates pending work; it must not be clicked.
      if(node.matches?.("[data-composer-voice-start='true']"))
        return node.getAttribute("aria-busy")==="true" &&
          (node.disabled===true || node.getAttribute("aria-disabled")==="true");
      return true;
    });
  }

  function composer() {
    return resolveComposer().editor;
  }

  function authPathEvidence() {
    const path = String(location.pathname || "").toLowerCase();
    if (/(^|\/)(auth|login|signin|sign-in|signup|sign-up)(\/|$)/.test(path)) {
      return { kind: "path", value: path.slice(0, 160) };
    }
    return null;
  }

  function authUiEvidence() {
    const candidates = document.querySelectorAll("a,button,[role='button']");
    for (const node of candidates) {
      if (!visible(node)) continue;
      const values = [
        normalize(node.getAttribute("aria-label") || ""),
        normalize(node.innerText || node.textContent || ""),
      ];
      for (const text of values) {
        if (!text || text.length > 120) continue;
        if (AUTH_CONTROL_RE.test(text)) {
          return { kind: "auth-control", value: text.slice(0, 80) };
        }
      }
    }
    return null;
  }

  function detect() {
    // Logged-out ChatGPT can expose a guest composer. Explicit authentication
    // UI/path evidence therefore has priority over composer presence.
    const authEvidence = authPathEvidence() || authUiEvidence();
    if (authEvidence) {
      return {
        state: "login_required",
        confidence: authEvidence.kind === "path" ? "high" : "medium",
        strategy: authEvidence.kind === "path" ? "auth-path" : "visible-auth-control",
        detector: "login-v27",
        composer_ready: false,
        auth_evidence: authEvidence,
        document_ready: document.readyState !== "loading",
        url: location.href,
        checked_at_ms: Date.now(),
      };
    }

    const readyComposer = composer();
    if (readyComposer) {
      return {
        state: "ready",
        confidence: "high",
        strategy: "visible-composer",
        detector: "login-v27",
        composer_ready: true,
        auth_evidence: null,
        document_ready: document.readyState !== "loading",
        url: location.href,
        checked_at_ms: Date.now(),
      };
    }

    if (document.readyState === "loading") {
      return {
        state: "checking",
        confidence: "low",
        strategy: "document-loading",
        detector: "login-v27",
        composer_ready: false,
        auth_evidence: null,
        document_ready: false,
        url: location.href,
        checked_at_ms: Date.now(),
      };
    }

    return {
      state: "unknown",
      confidence: "low",
      strategy: "no-passive-login-evidence",
      detector: "login-v27",
      composer_ready: false,
      auth_evidence: null,
      document_ready: true,
      url: location.href,
      checked_at_ms: Date.now(),
    };
  }

  globalThis[KEY] = Object.freeze({ detect, resolveComposer, composerGenerationBusy, composerAuthorityRevision: 1 });

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message?.type !== "chat2api.login.detect.v27") return false;
    try {
      sendResponse({ ok: true, data: detect() });
    } catch (error) {
      sendResponse({ ok: false, error: String(error?.message || error) });
    }
    return true;
  });
})();
