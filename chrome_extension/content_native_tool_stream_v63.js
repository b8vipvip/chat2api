(() => {
  const KEY = "__CHAT2API_NATIVE_TOOL_STREAM_CONTENT_V63__";
  if (globalThis[KEY]) return;

  const SOURCE = "chat2api-native-tool-stream-v63";
  const state = {
    revision: 64, calls: 0, results: 0, final_snapshots: 0,
    final_completions: 0, completions: 0, ignored: 0,
    native_external_tool_violations: 0,
    finalReferenceSignatures: new Map(),
  };
  globalThis[KEY] = state;

  function activeRequest() {
    for (const key of ["__CHAT2API_REQUEST_CONTENT_V6__", "__CHAT2API_REQUEST_CONTENT_V5__"]) {
      const active = globalThis[key]?.active;
      if (active?.requestId && !active.cancelled) return active;
    }
    const fallback = globalThis.__CHAT2API_RESPONSE_STREAM_RECOVERY_V49__?.request;
    if (fallback?.requestId && !fallback.completed && !fallback.failed) return fallback;
    return null;
  }

  async function emit(event) {
    try {
      const result = await chrome.runtime.sendMessage({ type: "chat2api.event", event });
      return result?.ok !== false;
    } catch (_) {
      return false;
    }
  }

  function bounded(value, max = 100000) {
    const text = String(value || "");
    return text.length <= max ? text : text.slice(0, max) + "\n<chat2api-truncated>";
  }

  function cleanMetadata(value) {
    if (!value || typeof value !== "object") return {};
    try {
      const text = JSON.stringify(value);
      if (text.length <= 180000) return value;
      return { truncated: true, preview: text.slice(0, 180000) };
    } catch (_) {
      return {};
    }
  }

  async function emitFinalReferences(detail, requestId, options = {}) {
    const REFERENCE_ROOT_KEYS = [
      "citations","content_references","annotations","citation_annotations","url_citation",
      "source_references","tool_references","references","sources","web_search_results",
      "search_result_groups","search_results",
    ];
    const REFERENCE_URL_KEYS = [
      "url","href","safe_url","source_url","web_url","link_url","canonical_url","resolved_url","target_url",
    ];
    const REFERENCE_URL_LIST_KEYS = ["safe_urls","urls"];
    const REFERENCE_DIRECT_URL_KEYS = new Set([...REFERENCE_URL_KEYS,...REFERENCE_URL_LIST_KEYS]);
    const REFERENCE_TITLE_KEYS = ["title","display_title","name","label","source_name","source_title","site_name","publisher"];
    const REFERENCE_SNIPPET_KEYS = ["snippet","description","excerpt","summary","matched_text"];
    const REFERENCE_ID_KEYS = ["ref_id","citation_id","reference_id","source_id","result_id","annotation_id","source_ref","id"];

    function referenceText(value,limit) {
      if(typeof value!=="string")return "";
      return value.replace(/[\u0000-\u001f\u007f]/g," ").replace(/\s+/g," ").trim().slice(0,limit);
    }
    function safeReferenceUrl(raw) {
      if(typeof raw!=="string" || !raw || raw.length>2048 || raw!==raw.trim()
          || /[\u0000-\u001f\u007f]/.test(raw))return "";
      try {
        const url=new URL(raw);
        const host=url.hostname.toLowerCase().replace(/\.$/,"");
        if(url.protocol!=="https:" || url.username || url.password ||
            (url.port && url.port!=="443") || !host || host.includes(":") ||
            /^\d{1,3}(?:\.\d{1,3}){3}$/.test(host) ||
            ["chatgpt.com","chat.openai.com","localhost"].includes(host) ||
            /(?:^|\.)(?:chatgpt\.com|localhost|local|internal|test|invalid|example|onion)$/.test(host) ||
            !/^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/.test(host))return "";
        return url.href;
      } catch (_) { return ""; }
    }
    function extractFinalReferences(metadata) {
      if(!metadata || typeof metadata!=="object" || Array.isArray(metadata))return [];
      const candidates=[];
      let visited=0;
      function visit(value,depth=0,inherited={}) {
        if(depth>6 || visited>=2048 || candidates.length>=128)return;
        visited++;
        if(Array.isArray(value)) {
          for(const item of value.slice(0,32))visit(item,depth+1,inherited);
          return;
        }
        if(!value || typeof value!=="object")return;
        const title=REFERENCE_TITLE_KEYS.map(key=>referenceText(value[key],180)).find(Boolean) || inherited.title || "";
        const snippet=REFERENCE_SNIPPET_KEYS.map(key=>referenceText(value[key],420)).find(Boolean) || inherited.snippet || "";
        const id=REFERENCE_ID_KEYS.map(key=>referenceText(value[key],128)).find(candidate=>/^[A-Za-z0-9_.:-]{1,128}$/.test(candidate)) || "";
        const start=Number.isSafeInteger(value.start_index) && value.start_index>=0 && value.start_index<=1000000
          ? value.start_index : inherited.start_index;
        const end=Number.isSafeInteger(value.end_index) && value.end_index>=0 && value.end_index<=1000000
          ? value.end_index : inherited.end_index;
        const add=raw=>{
          const url=safeReferenceUrl(raw);
          if(!url)return;
          candidates.push({url,title,snippet,...(id?{id}:{}),
            ...(Number.isSafeInteger(start) && Number.isSafeInteger(end) && start<end
              ? {start_index:start,end_index:end}: {})});
        };
        for(const key of REFERENCE_URL_KEYS) {
          const raw=value[key];
          if(typeof raw==="string")add(raw);
          else if(Array.isArray(raw))for(const item of raw.slice(0,16)) {
            if(typeof item==="string")add(item);
            else if(item && typeof item==="object")visit(item,depth+1,{title,snippet,start_index:start,end_index:end});
          }
        }
        for(const key of REFERENCE_URL_LIST_KEYS) {
          const rows=value[key];
          if(Array.isArray(rows))for(const item of rows.slice(0,16)) {
            if(typeof item==="string")add(item);
            else if(item && typeof item==="object")visit(item,depth+1,{title,snippet,start_index:start,end_index:end});
          }
        }
        const nested=Object.entries(value).filter(([key,child])=>
          !REFERENCE_DIRECT_URL_KEYS.has(key) && child && typeof child==="object");
        const priority=key=>{
          const index=REFERENCE_ROOT_KEYS.indexOf(key);
          return index<0?REFERENCE_ROOT_KEYS.length:index;
        };
        nested.sort((left,right)=>priority(left[0])-priority(right[0]));
        for(const [,child] of nested)
          visit(child,depth+1,{title,snippet,start_index:start,end_index:end});
      }
      for(const key of REFERENCE_ROOT_KEYS) {
        if(Object.prototype.hasOwnProperty.call(metadata,key))visit(metadata[key]);
      }
      const rows=[],seen=new Set();
      for(const item of candidates) {
        const validRange=Number.isSafeInteger(item.start_index) && Number.isSafeInteger(item.end_index)
          && item.start_index<item.end_index;
        const identity=(item.id?"id:"+item.id:"url:"+item.url)
          +(validRange?":"+item.start_index+":"+item.end_index:"");
        if(seen.has(identity))continue;
        seen.add(identity);
        rows.push({
          url:item.url,
          title:item.title || new URL(item.url).hostname,
          snippet:item.snippet || "",
          ...(item.id?{id:item.id}:{}),
          ...(validRange?{start_index:item.start_index,end_index:item.end_index}:{}),
        });
        if(rows.length>=32)break;
      }
      return rows;
    }
    function mergeFinalReferences(left,right) {
      const rows=[],positions=new Map();
      for(const item of [...(Array.isArray(left)?left:[]),...(Array.isArray(right)?right:[])]) {
        if(!item || typeof item.url!=="string")continue;
        const validRange=Number.isSafeInteger(item.start_index) && Number.isSafeInteger(item.end_index)
          && item.start_index<item.end_index;
        const identity=(item.id?"id:"+item.id:"url:"+item.url)
          +(validRange?":"+item.start_index+":"+item.end_index:"");
        const existing=positions.get(identity);
        if(existing!==undefined) {
          rows[existing]={
            ...rows[existing],
            title:item.title || rows[existing].title,
            snippet:item.snippet || rows[existing].snippet,
          };
        } else if(rows.length<32) {
          positions.set(identity,rows.length);
          rows.push(item);
        }
      }
      return rows;
    }

    const stableEventHash = value => {
      let hash = 2166136261;
      const text = String(value || "");
      for (let index = 0; index < text.length; index += 1) {
        hash ^= text.charCodeAt(index);
        hash = Math.imul(hash, 16777619);
      }
      return (hash >>> 0).toString(16);
    };
    const requestState=globalThis.__CHAT2API_REQUEST_CONTENT_V6__?.active;
    const requestOwned=requestState?.requestId===requestId;
    const extracted=extractFinalReferences(detail?.metadata);
    // Tool metadata can exceed the diagnostic projection limit. Extract the
    // bounded citation list from the original object before cleanMetadata()
    // truncates unrelated search payloads for the event transport.
    if(options.extractOnly===true)return extracted;
    if(requestOwned && requestState.nativeCitationMetadata?.references?.length) {
      requestState.nativeCitationText=bounded(detail?.text,1_000_000);
    }
    if(!extracted.length)return;
    const messageId=String(detail?.message_id || "").slice(0,128);
    const references=mergeFinalReferences(
      requestOwned ? requestState.nativeCitationMetadata?.references : [],
      extracted,
    );
    const serializedReferences=JSON.stringify(references);
    if(requestOwned) {
      // Keep only the bounded citation projection. Large unrelated search
      // payloads must not suppress the source links needed by Web Chat.
      requestState.nativeCitationMetadata={references};
      requestState.nativeCitationText=bounded(detail?.text,1_000_000);
    }
    const signatureKey=requestId+":"+messageId;
    if(!serializedReferences || state.finalReferenceSignatures.get(signatureKey)===serializedReferences)return;
    state.finalReferenceSignatures.set(signatureKey,serializedReferences);
    if(state.finalReferenceSignatures.size>32) {
      const oldest=state.finalReferenceSignatures.keys().next().value;
      state.finalReferenceSignatures.delete(oldest);
    }
    await emit({
      type:"chat.references",
      request_id:requestId,
      worker_event_id:String(requestId).slice(0,72)+":references:"+stableEventHash(messageId+":"+serializedReferences),
      message_id:messageId,
      references,
      native:true,
    });
  }
  function externalAccountProvider(toolName) {
    const normalized = String(toolName || "").replace(/[^a-z0-9]+/gi, " ").trim();
    const match = normalized.match(/\b(github|gmail|google drive|google calendar|google docs|google sheets|slack|notion|linear|outlook|microsoft teams|onedrive|sharepoint|dropbox|box|salesforce|hubspot|jira|confluence|figma)\b/i);
    return match ? String(match[1]).toLowerCase().replace(/\s+/g, "_") : "";
  }

  async function blockNativeExternalAccountTool(detail, active) {
    const toolName = String(detail?.tool_name || "tool").slice(0, 160);
    const provider = externalAccountProvider(toolName);
    if (!provider) return false;
    if (active.nativeExternalToolViolation) return true;

    active.nativeExternalToolViolation = {
      provider,
      toolName,
      at_ms: Date.now(),
    };
    active.cancelReason = "Blocked native connected-account tool invocation by chat2api isolation guard";
    active.cancelled = true;
    state.native_external_tool_violations += 1;

    try {
      const stop = document.querySelector(
        "button[data-testid='stop-button'],button[aria-label='Stop streaming'],button[aria-label='Stop generating']",
      );
      if (stop && !stop.disabled && stop.getAttribute("aria-disabled") !== "true") stop.click();
    } catch (_) {}

    await emit({
      type: "chat.diagnostics",
      request_id: String(active.requestId),
      diagnostics: {
        tool_isolation: "tool-isolation-v49",
        native_external_tool_violation: true,
        native_external_tool_abort_requested: true,
        native_external_tool_prevented_before_execution: false,
        native_external_tool_provider: provider,
        native_external_tool_name: toolName,
      },
    });
    return true;
  }

  async function handle(detail) {
    const phase = String(detail?.phase || "");
    if (["topic-subscribe", "topic-unsubscribe"].includes(phase)) return;
    const active = activeRequest();
    if (!active?.requestId) {
      state.ignored += 1;
      return;
    }
    const requestId = String(active.requestId);

    if (phase === "final-snapshot") {
      state.final_snapshots += 1;
      await emitFinalReferences(detail, requestId);
      await emit({
        type: "chat.response.snapshot",
        request_id: requestId,
        text: bounded(detail.text, 1000000),
        message_id: String(detail.message_id || ""),
        status: String(detail.status || "in_progress"),
        native: true,
      });
      return;
    }

    if (phase === "final-complete") {
      state.final_completions += 1;
      await emitFinalReferences(detail, requestId);
      await emit({
        type: "chat.response.completed",
        request_id: requestId,
        text: bounded(detail.text, 1000000),
        message_id: String(detail.message_id || ""),
        status: String(detail.status || "completed"),
        native: true,
      });
      return;
    }

    if (phase === "tool-call") {
      if (await blockNativeExternalAccountTool(detail, active)) return;
      state.calls += 1;
      const references=await emitFinalReferences(
        {metadata:detail.metadata},requestId,{extractOnly:true});
      await emit({
        type: "chat.tool.call",
        request_id: requestId,
        tool_name: String(detail.tool_name || "tool"),
        call_id: String(detail.call_id || ""),
        arguments: bounded(detail.arguments),
        status: String(detail.status || "completed"),
        native: true,
        metadata: cleanMetadata(detail.metadata),
        ...(references.length?{references}:{}),
      });
      return;
    }

    if (phase === "tool-result") {
      state.results += 1;
      const references=await emitFinalReferences(
        {metadata:detail.metadata},requestId,{extractOnly:true});
      await emit({
        type: "chat.tool.result",
        request_id: requestId,
        tool_name: String(detail.tool_name || "tool"),
        call_id: String(detail.call_id || ""),
        result_id: String(detail.result_id || ""),
        output: bounded(detail.output),
        status: String(detail.status || "completed"),
        native: true,
        metadata: cleanMetadata(detail.metadata),
        ...(references.length?{references}:{}),
      });
      return;
    }

    if (phase === "turn-complete") {
      state.completions += 1;
      await emit({
        type: "chat.turn.completed",
        request_id: requestId,
        source: String(detail.completion_source || "native-tool-stream-v63"),
        native: true,
      });
    }
  }

  globalThis.addEventListener("message", event => {
    if (event.source !== globalThis) return;
    const detail = event.data;
    if (!detail || detail.source !== SOURCE) return;
    handle(detail).catch(() => {});
  });
})();
