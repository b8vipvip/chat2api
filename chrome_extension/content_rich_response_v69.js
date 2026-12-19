(() => {
  const KEY = "__CHAT2API_RICH_RESPONSE_V69__";
  if (globalThis[KEY]) return;

  const VERSION = 69;
  const MAX_INLINE_IMAGE_BYTES = 4 * 1024 * 1024;
  const MAX_INLINE_IMAGE_TOTAL_BYTES = 6 * 1024 * 1024;
  const MAX_INLINE_IMAGES = 4;
  const RASTER_IMAGE = /^image\/(?:png|jpeg|webp|gif)$/i;
  const RASTER_DATA_URI = /^data:image\/(?:png|jpeg|webp|gif);base64,[a-z0-9+/=]+$/i;
  const ACTION_SELECTOR = [
    "button",
    "nav",
    "footer",
    "[aria-hidden='true']",
    "[data-testid*='copy']",
    "[data-testid*='feedback']",
    "[data-testid*='action']",
    "[data-testid*='thumb']",
  ].join(",");

  const visible = node => {
    if (!(node instanceof Element)) return false;
    try {
      const rect = node.getBoundingClientRect();
      const style = getComputedStyle(node);
      return rect.width > 0 && rect.height > 0 && style.display !== "none" && style.visibility !== "hidden";
    } catch (_) {
      return false;
    }
  };

  const normalizeInline = value => String(value || "")
    .replace(/[\u200B-\u200D\uFEFF]/g, "")
    .replace(/\u00a0/g, " ")
    .replace(/[\t\f\v ]+/g, " ");

  const normalizeOutput = value => String(value || "")
    .replace(/\r\n?/g, "\n")
    .replace(/[ \t]+\n/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();

  function candidateImage(img, allowIntrinsic = false) {
    if (!(img instanceof Element)) return false;
    const src = String(img.currentSrc || img.getAttribute("src") || "").trim();
    if (!/^(blob:|data:image\/|https:\/\/)/i.test(src)) return false;
    // The visible, >=96px image remains the preferred evidence.
    if (visible(img)) {
      const box = img.getBoundingClientRect();
      if (box.width >= 96 && box.height >= 96) return true;
    }
    // Some ChatGPT image cards render a large loaded bitmap through a
    // small/hidden <img> backing a separate preview. This fallback is ONLY
    // enabled by the request controller after a correlated media handoff.
    // It cannot make avatars, sidebar images or prior images eligible.
    return Boolean(allowIntrinsic && img.complete === true
      && Number(img.naturalWidth) >= 256 && Number(img.naturalHeight) >= 256
      && img.closest?.("main,[role='main'],#thread,[data-testid^='conversation-turn']"));
  }

  function hasCandidateImage(node) {
    return Boolean(node instanceof Element
      && [...node.querySelectorAll("img")].some(img => candidateImage(img)));
  }

  // The redesigned ChatGPT image generator can render a finished preview
  // outside [data-message-author-role='assistant']. Restrict discovery to the
  // active chat's main content, never the sidebar, modals, uploads or menus.
  const CHAT_MEDIA_SELECTOR = [
    "main img", "[role='main'] img", "#thread img",
    "[data-testid^='conversation-turn'] img",
  ].join(",");

  function candidateSource(img) {
    return String(img?.currentSrc || img?.getAttribute?.("src") || "").trim();
  }

  function trustedMediaSource(src) {
    const source = String(src || "").trim();
    if (RASTER_DATA_URI.test(source)) return true;
    if (source.startsWith("blob:")) {
      try {
        const origin = new URL(source.slice(5)).hostname.toLowerCase();
        return ["chatgpt.com", "www.chatgpt.com", "chat.openai.com"].includes(origin);
      } catch (_) { return false; }
    }
    try {
      const url = new URL(source);
      const host = url.hostname.toLowerCase();
      return url.protocol === "https:" && !url.username && !url.password
        && (["chatgpt.com", "www.chatgpt.com", "chat.openai.com"].includes(host)
          || [".oaiusercontent.com", ".oaistatic.com", ".openai.com", ".chatgpt.com"]
            .some(suffix => host.endsWith(suffix)));
    } catch (_) { return false; }
  }

  function candidateMediaKey(img) {
    const src = candidateSource(img);
    // Do not include signed media URLs in telemetry.
    return trustedMediaSource(src) ? src : "";
  }

  function pageMediaCandidates(allowIntrinsic = false) {
    return [...document.querySelectorAll(CHAT_MEDIA_SELECTOR)]
      .filter(img => {
        if (!candidateImage(img, allowIntrinsic)) return false;
        if (img.closest("aside,nav,header,footer,form,[role='dialog'],[role='menu'],[data-message-author-role='user']")) return false;
        const turn = img.closest("article[data-testid^='conversation-turn'],[data-testid^='conversation-turn'],article[data-message-id]");
        if (turn && (turn.getAttribute("data-message-author-role") === "user"
            || turn.querySelector("[data-message-author-role='user']"))) return false;
        return Boolean(candidateMediaKey(img));
      });
  }

  function snapshotPageMedia() {
    const images = pageMediaCandidates(true);
    // Snapshot all trusted main-page media URLs, even if their image has not
    // loaded yet. An old image loading after send must not become "new".
    const keys = new Set([...document.querySelectorAll(CHAT_MEDIA_SELECTOR)]
      .map(candidateMediaKey).filter(Boolean));
    return { keys, nodes: new Set(images), count: images.length };
  }

  function locateNewPageMedia(baseline, userAnchor = null, allowIntrinsic = false) {
    const images = pageMediaCandidates(allowIntrinsic);
    const oldKeys = baseline?.keys || new Set();
    const fresh = images.filter(img => !oldKeys.has(candidateMediaKey(img)));
    // Evidence-only census: describe why the controller could not correlate
    // a bitmap without collecting its URL, pixels, HTML, or prompt.
    const scoped = [...document.querySelectorAll(CHAT_MEDIA_SELECTOR)];
    const trustedScoped = scoped.filter(img => Boolean(candidateMediaKey(img)));
    const freshTrusted = trustedScoped.filter(img => !oldKeys.has(candidateMediaKey(img)));
    const afterUser = userAnchor instanceof Element
      ? fresh.filter(img => {
          if (!userAnchor.isConnected || !img.isConnected || userAnchor === img) return false;
          return Boolean(userAnchor.compareDocumentPosition(img) & Node.DOCUMENT_POSITION_FOLLOWING);
        })
      : [];
    // An accepted new image URL is the fallback evidence when ChatGPT does
    // not expose an assistant role/turn node. It must be new since pre-send,
    // inside the same tab's main conversation, and not a user upload.
    const selected = userAnchor instanceof Element ? afterUser : fresh;
    return {
      images: selected.slice(-MAX_INLINE_IMAGES),
      candidate_count_document: images.length,
      new_image_candidate_count: fresh.length,
      after_user_count: afterUser.length,
      anchor: afterUser.length ? "after-current-user" : fresh.length ? "fresh-page-media" : "none",
      baseline_image_count: Number(baseline?.count || 0),
      baseline_key_count: oldKeys.size,
      scoped_image_nodes: scoped.length,
      trusted_scoped_images: trustedScoped.length,
      trusted_fresh_sources: freshTrusted.length,
      excluded_by_media_gate: Math.max(0, freshTrusted.length - fresh.length),
      excluded_by_baseline: Math.max(0, trustedScoped.length - freshTrusted.length),
      intrinsic_candidate_gate: Boolean(allowIntrinsic),
    };
  }

  async function capturePageImages(images, { allowIntrinsic = false } = {}) {
    if (!Array.isArray(images) || !images.length) return {
      text: "", image_inlined_count: 0, image_embedded_count: 0,
      image_inlined_bytes: 0,
    };
    const wrapper = document.createElement("div");
    for (const image of images.slice(-MAX_INLINE_IMAGES)) {
      if (!candidateImage(image, allowIntrinsic)) continue;
      const src = candidateSource(image);
      if (!src) continue;
      const copy = image.cloneNode(false);
      copy.setAttribute("src", src);
      copy.removeAttribute("srcset");
      wrapper.appendChild(copy);
    }
    return captureFinalMarkdown(wrapper);
  }

  function contentRoot(node) {
    if (!node) return null;
    const candidates = [];
    const seen = new Set();
    const add = candidate => {
      if (!(candidate instanceof Element) || seen.has(candidate) || !visible(candidate)) return;
      seen.add(candidate);
      candidates.push(candidate);
    };
    if (node instanceof Element && node.matches?.("[data-message-content],.markdown,[class*='markdown'],[class*='prose']")) add(node);
    if (node.querySelectorAll) {
      for (const selector of ["[data-message-content]", ".markdown", "[class*='markdown']", "[class*='prose']"]) {
        for (const candidate of node.querySelectorAll(selector)) add(candidate);
      }
    }
    if (!candidates.length) return node instanceof Element ? node : null;
    candidates.sort((left, right) => {
      const leftText = String(left.innerText || left.textContent || "").length;
      const rightText = String(right.innerText || right.textContent || "").length;
      return rightText - leftText;
    });
    const selected = candidates[0];
    // Generated images may be rendered as siblings of the Markdown node.
    // Keep the same assistant turn, not a global page image or old response.
    if (node instanceof Element && node !== selected) {
      const mediaOutsideMarkdown = [...node.querySelectorAll("img")].some(img =>
        candidateImage(img) && !selected.contains(img));
      const filesOutsideMarkdown = [...node.querySelectorAll(FILE_ANCHORS)].some(anchor =>
        recognizedFile(anchor) && !selected.contains(anchor));
      if (mediaOutsideMarkdown) return node;
      if (filesOutsideMarkdown) return node;
      // Preview-only Office/Code cards can be siblings of the Markdown
      // content on redesigned ChatGPT. Keep the verified reply scope intact
      // for discovery; they still must not be serialized as downloaded files.
      if (hasPreviewFile(node) && !hasPreviewFile(selected)) return node;
      // The model may put a CodeMirror card *beside* the Markdown root.
      // Do not silently discard it by selecting only the largest text node.
      if ([...node.querySelectorAll(".cm-editor,.monaco-editor")].some(
        editor=>!selected.contains(editor))) return node;
    }
    return selected;
  }

  function cleanClone(node, editorContext = null) {
    const root = contentRoot(node);
    if (!root) return null;
    let clone = null;
    try { clone = root.cloneNode(true); } catch (_) { return null; }
    if (editorContext) {
      // Only request-v6 may provide the already verified per-request
      // CodeMirror state map. Match the original editor DOM nodes 1:1 to
      // cloned nodes BEFORE action-chrome cleanup changes the clone.
      const findEditors = base => [
        ...(base.matches?.(".cm-editor") ? [base] : []),
        ...([...base.querySelectorAll?.(".cm-editor") || []]),
      ];
      const originals=findEditors(root), copies=findEditors(clone);
      const docs=editorContext.docs;
      editorContext.found=originals.length;
      editorContext.integrated=0;
      editorContext.reason="";
      if (!originals.length || originals.length!==copies.length ||
          !(docs instanceof Map) || originals.length>8) {
        editorContext.reason="editor-scope-coverage-mismatch";
        return null;
      }
      const replacements=[];
      for (let i=0; i<originals.length; i++) {
        const proof=docs.get(originals[i]);
        if (!["codemirror-state-v297","react-owned-code-v302"].includes(proof?.source) ||
            typeof proof.text!=="string" || !proof.text.trim() ||
            proof.text.length>150000) {
          editorContext.reason="editor-source-not-verified";
          return null;
        }
        const pre=document.createElement("pre");
        const code=document.createElement("code");
        const inferred=/(?:^|\n)[ \t]*(?:async\s+def|def)\s+[A-Za-z_]\w*\([^\n]*\)\s*:/.test(proof.text)
          && /(?:^|\n)[ \t]*(?:import|from)\s+[A-Za-z_]/.test(proof.text);
        const language=languageOf(originals[i]) || (inferred?"python":"");
        if (language) code.setAttribute("class","language-"+language);
        code.textContent=proof.text;
        pre.appendChild(code);
        replacements.push({from:copies[i],to:pre});
      }
      for (const item of replacements) {
        if (item.from===clone) clone=item.to;
        else item.from.replaceWith(item.to);
      }
      editorContext.integrated=replacements.length;
    }
    if (!clone?.querySelectorAll) return clone;
    // Browsers commonly expose <picture>/<img> as a srcset/currentSrc without
    // an ordinary src. Copy the resolved image source into the cloned turn
    // before removing preview action wrappers.
    const realImages = [...root.querySelectorAll("img")];
    const cloneImages = [...clone.querySelectorAll("img")];
    realImages.forEach((img, index) => {
      const resolved = String(img.currentSrc || "").trim();
      if (cloneImages[index] && candidateImage(img)
          && /^(blob:|data:image\/|https:\/\/)/i.test(resolved)) {
        cloneImages[index].setAttribute("src", resolved);
      }
    });
    // Generated pictures can live *inside* a clickable preview button. Remove
    // the button's action chrome without discarding the actual user-requested
    // image. Only preserve images that were visibly large in this same turn.
    const visibleMediaSources = new Set([...root.querySelectorAll("img")]
      .filter(img => candidateImage(img))
      .map(img => String(img.currentSrc || img.getAttribute("src") || "").trim()));
    for (const button of [...clone.querySelectorAll("button")]) {
      const downloadable = recognizedFile(button);
      if (downloadable) {
        const link = document.createElement("a");
        link.setAttribute("href", downloadable.url);
        link.setAttribute("download", downloadable.filename);
        link.textContent = downloadable.filename;
        button.replaceWith(link);
        continue;
      }
      const pictureNodes = [...button.querySelectorAll("img")]
        .filter(img => visibleMediaSources.has(String(img.getAttribute("src") || "").trim()));
      const fileNodes = [...button.querySelectorAll(FILE_ANCHORS)]
        .filter(anchor => recognizedFile(anchor));
      if (pictureNodes.length || fileNodes.length)
        button.replaceWith(...pictureNodes.map(img => img.cloneNode(true)),
          ...fileNodes.map(anchor => anchor.cloneNode(true)));
      else button.remove();
    }
    for (const item of [...clone.querySelectorAll(ACTION_SELECTOR)]) {
      if (!clone.contains(item)) continue;
      const pictures = [...item.querySelectorAll("img")].filter(img =>
        visibleMediaSources.has(String(img.getAttribute("src") || "").trim()));
      const files = [...item.querySelectorAll(FILE_ANCHORS)]
        .filter(anchor => recognizedFile(anchor));
      if (pictures.length || files.length)
        item.replaceWith(...pictures.map(img => img.cloneNode(true)),
          ...files.map(anchor => anchor.cloneNode(true)));
      else item.remove();
    }
    for (const svg of clone.querySelectorAll("svg")) {
      const label = normalizeInline(svg.getAttribute("aria-label") || svg.querySelector("title")?.textContent || "").trim();
      if (label && svg.parentNode) svg.replaceWith(document.createTextNode(label));
      else svg.remove();
    }
    return clone;
  }

  const safeUrl = value => {
    const text = String(value || "").trim();
    if (/^(https?:|mailto:|data:image\/|blob:)/i.test(text)) return text;
    return "";
  };

  function languageOf(pre) {
    const code = pre?.querySelector?.("code") || pre;
    const values = [
      code?.getAttribute?.("data-language"),
      pre?.getAttribute?.("data-language"),
      code?.className,
      pre?.className,
    ].filter(Boolean).join(" ");
    const match = values.match(/(?:language-|lang-)([A-Za-z0-9_+.#-]+)/i);
    return match ? match[1] : "";
  }


  const FILE_MAX_BYTES = 6 * 1024 * 1024;
  const FILE_MAX_TOTAL = 12 * 1024 * 1024;
  const FILE_MAX_COUNT = 4;
  const FILE_MIME_BY_EXT = Object.freeze({
    pdf: "application/pdf", docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    zip: "application/zip", csv: "text/csv", txt: "text/plain", md: "text/markdown",
    json: "application/json", py: "text/x-python", js: "text/javascript",
    ts: "text/plain", html: "text/html",
  });
  // Recent ChatGPT file cards use ordinary same-origin links with a nearby
  // filename. Never require the legacy a[download] attribute just to detect
  // a candidate. Actual bytes are still validated server-side before delivery.
  // New cards can render download actions as buttons carrying a signed
  // URL in a data attribute, rather than a literal <a>. This still requires
  // a concrete allowlisted URL and verified bytes; click-only buttons remain
  // observational and cannot become fabricated attachments.
  const FILE_ANCHORS = "a[href],button[data-download-url],button[data-file-url],button[data-href],button[data-url],[role='button'][data-download-url]";
  const fileCache = new Map();
  // A ChatGPT Office/Code preview often links back to /c/<conversation>.
  // That page is HTML, never a downloadable XLSX/PPTX/JSON/ZIP.
  function conversationPreviewUrl(uri) {
    return /(?:^|\.)chatgpt\.com$/i.test(uri.hostname)
      && /^\/c\/[a-f0-9-]{20,}$/i.test(uri.pathname);
  }

  function previewFileControls(root) {
    if (!root?.querySelectorAll) return [];
    return [...root.querySelectorAll(
      "a,button,[role='button'],[tabindex='0'],[data-testid*='artifact']"
    )].slice(-160).filter(element => {
      const label = String(element.getAttribute?.("aria-label")
        || element.getAttribute?.("title") || element.textContent || "")
        .trim().slice(0, 240);
      return /\.(?:xlsx|pptx|json|zip)(?:\b|[\s）)]|$)/i.test(label)
        && /(?:open preview of|打开预览|预览文件|excel|powerpoint|code)/i.test(label);
    });
  }

  function hasPreviewFile(root) { return previewFileControls(root).length > 0; }

  function recognizedFile(anchor) {
    if (!(anchor instanceof Element)) return null;
    // A file preview may have an ordinary href to an HTML viewer while its
    // actual binary download is in an explicit download data attribute.
    const card = anchor.closest?.("li,[role='row'],[data-testid*='file'],[data-testid*='attachment']");
    const linkedDownload = card?.querySelector?.(
      "[data-download-url],[data-file-url],a[download]"
    );
    const rawUrl = String(anchor.getAttribute?.("data-download-url")
      || anchor.getAttribute?.("data-file-url")
      || anchor.getAttribute?.("data-href")
      || linkedDownload?.getAttribute?.("data-download-url")
      || linkedDownload?.getAttribute?.("data-file-url")
      || linkedDownload?.getAttribute?.("href")
      || anchor.getAttribute?.("href")
      || anchor.getAttribute?.("data-url") || "").trim();
    let uri;
    try { uri = new URL(rawUrl, location.href); } catch (_) { return null; }
    const absolute = uri.href;
    if (conversationPreviewUrl(uri)) return null;
    if (!trustedMediaSource(absolute)) return null;
    const filenameInCard = String(card?.innerText || card?.textContent || "")
      .match(/(?:^|[\s\n])([^\s\n<>:"\\/|?*]{1,135}\.(?:pdf|docx|xlsx|pptx|zip|csv|txt|md|json|py|js|ts|html))(?:\s|$)/i)?.[1] || "";
    const label = String(anchor.getAttribute("download")
      || anchor.getAttribute("data-filename")
      || anchor.getAttribute("aria-label")?.replace(/^(?:Download|下载)\s*/i, "")
      || filenameInCard
      || uri.pathname.split("/").pop() || "").split(/[?#]/)[0];
    const filename = label.replace(/[\/\\()[\]\r\n]/g, "_").trim().slice(0, 140);
    const ext = /\.([a-z0-9]{1,8})$/i.exec(filename)?.[1]?.toLowerCase();
    if (!ext || !FILE_MIME_BY_EXT[ext]) return null;
    return { url: absolute, filename, mime: FILE_MIME_BY_EXT[ext] };
  }

  function validGeneratedFileBytes(filename, bytes) {
    if (!(bytes instanceof Uint8Array) || bytes.length < 4) return false;
    const ext = String(filename || "").split(".").pop().toLowerCase();
    if (["xlsx", "pptx", "docx", "zip"].includes(ext))
      return bytes[0] === 80 && bytes[1] === 75 && bytes[2] === 3 && bytes[3] === 4;
    if (ext === "pdf") return bytes.length >= 5
      && bytes[0] === 37 && bytes[1] === 80 && bytes[2] === 68
      && bytes[3] === 70 && bytes[4] === 45;
    if (["json", "md", "csv", "txt", "py", "js", "ts", "html"].includes(ext)) {
      if (bytes.slice(0, Math.min(4096, bytes.length)).includes(0)) return false;
      if (ext === "json") {
        try { JSON.parse(new TextDecoder().decode(bytes)); }
        catch (_) { return false; }
      }
    }
    return true;
  }

  function hasCandidateFile(root) {
    return Boolean(root?.querySelectorAll &&
      [...root.querySelectorAll(FILE_ANCHORS)].some(anchor => recognizedFile(anchor)));
  }

  async function inlineGeneratedFiles(clone) {
    let count = 0, total = 0;
    const anchors = [...(clone?.querySelectorAll?.(FILE_ANCHORS) || [])]
      .filter(anchor => Boolean(recognizedFile(anchor)));
    for (const anchor of anchors) {
      const item = recognizedFile(anchor);
      if (!item) continue;
      if (count >= FILE_MAX_COUNT) return { count, error: "file-count-limit" };
      let encoded = fileCache.get(item.url);
      if (!encoded) {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 12000);
        try {
          const uri = new URL(item.url);
          const response = await fetch(item.url, {
            method: "GET", redirect: "error", signal: controller.signal,
            credentials: uri.origin === location.origin ? "include" : "omit",
          });
          if (!response.ok) return { count, error: "file-download-unavailable" };
          if (Number(response.headers.get("content-length") || 0) > FILE_MAX_BYTES)
            return { count, error: "file-size-limit" };
          // Read under a hard cap even for chunked or dishonest responses.
          const reader = response.body?.getReader();
          if (!reader) return { count, error: "file-stream-unavailable" };
          const parts = [];
          let size = 0;
          try {
            while (true) {
              const { value, done } = await reader.read();
              if (done) break;
              size += value.byteLength;
              if (size > FILE_MAX_BYTES || total + size > FILE_MAX_TOTAL)
                return { count, error: "file-size-limit" };
              parts.push(value);
            }
          } finally { try { await reader.cancel(); } catch (_) {} }
          if (size <= 0) return { count, error: "file-empty" };
          const bytes = new Uint8Array(size);
          let offset = 0;
          for (const part of parts) { bytes.set(part, offset); offset += part.byteLength; }
          // Never relabel a 200-OK HTML preview as a generated XLSX/ZIP.
          // Let a trusted background download relay retry only if eligible.
          if (!validGeneratedFileBytes(item.filename, bytes))
            throw new Error("file-signature-mismatch");
          let binary = "";
          for (let index = 0; index < bytes.length; index += 16384)
            binary += String.fromCharCode(...bytes.subarray(index, index + 16384));
          encoded = { data: "data:" + item.mime + ";base64," + btoa(binary), bytes: size };
          if (fileCache.size >= FILE_MAX_COUNT) fileCache.clear();
          fileCache.set(item.url, encoded);
        } catch (_) {
          // A signed OpenAI CDN URL can be valid but unreadable to a content
          // script because of CORS. The background relay is restricted to
          // allowlisted HTTPS hosts, omit-credentials, and a smaller hard cap.
          let relay = null;
          try {
            if (new URL(item.url).origin !== location.origin) {
              relay = await chrome.runtime.sendMessage({
                type: "chat2api.file.fetch-v188", url: item.url, filename: item.filename,
              });
            }
          } catch (_) { /* Fail closed when the extension transport is absent. */ }
          const data = String(relay?.data_url || "");
          const bytes = Number(relay?.bytes || 0);
          if (!relay?.ok || !data.startsWith("data:" + item.mime + ";base64,")
              || !Number.isInteger(bytes) || bytes <= 0 || bytes > FILE_MAX_BYTES
              || total + bytes > FILE_MAX_TOTAL) {
            return { count, error: String(relay?.error || "file-download-unavailable-or-invalid-signature") };
          }
          let decoded;
          try {
            const payload = data.split(",", 2)[1];
            const binary = atob(payload);
            decoded = Uint8Array.from(binary, c => c.charCodeAt(0));
          } catch (_) { return { count, error: "file-relay-invalid-base64" }; }
          if (decoded.length !== bytes || !validGeneratedFileBytes(item.filename, decoded))
            return { count, error: "file-signature-mismatch" };
          encoded = { data, bytes };
          if (fileCache.size >= FILE_MAX_COUNT) fileCache.clear();
          fileCache.set(item.url, encoded);
        } finally { clearTimeout(timer); }
      }
      if (total + encoded.bytes > FILE_MAX_TOTAL)
        return { count, error: "file-total-limit" };
      total += encoded.bytes;
      anchor.setAttribute("href", encoded.data);
      anchor.setAttribute("data-chat2api-generated-file", "1");
      anchor.setAttribute("data-chat2api-filename", item.filename);
      count += 1;
    }
    return { count, bytes: total, error: "" };
  }

  function inlineMarkdown(node, literal = null) {
    if (!node) return "";
    if (node.nodeType === Node.TEXT_NODE) return normalizeInline(node.nodeValue || "");
    if (!(node instanceof Element)) return "";
    const tag = node.tagName.toLowerCase();
    if (tag === "br") return "\n";
    if (tag === "img") {
      const alt = normalizeInline(node.getAttribute("alt") || node.getAttribute("aria-label") || "图片").trim() || "图片";
      const src = safeUrl(node.getAttribute("src") || "");
      return src ? `![${alt.replace(/[\[\]]/g, "")}](${src})` : `[图片：${alt}]`;
    }
    if (tag === "a") {
      if (node.getAttribute("data-chat2api-generated-file") === "1") {
        const filename = String(node.getAttribute("data-chat2api-filename") || "").replace(/[\[\]\r\n]/g, "_");
        const url = String(node.getAttribute("href") || "");
        return filename && url.startsWith("data:") ? `![📎 ${filename}](${url})` : "";
      }
      const label = inlineChildren(node).trim() || normalizeInline(node.getAttribute("aria-label") || "链接").trim() || "链接";
      const href = safeUrl(node.getAttribute("href") || "");
      return href ? `[${label}](${href})` : label;
    }
    // ChatGPT can render multiline code without <pre>; do not flatten it into inline backticks.
    if (tag === "code" && node.parentElement?.tagName?.toLowerCase() !== "pre") {
      const raw = String(node.textContent || "").replace(/\r\n?/g, "\n");
      const text = raw.trim();
      if (!text) return "";
      if (text.includes("\n")) {
        // The newline before the closing fence is framing; preserve any
        // source newlines in addition to it, just like other literal spaces.
        const body = raw;
        const language = languageOf(node) || languageOf(node.parentElement);
        const ticks = "`".repeat(Math.max(3, ...[...body.matchAll(/`+/g)].map(hit => hit[0].length + 1)));
        const fenced = ticks + language + "\n" + body + "\n" + ticks;
        literal?.push(fenced);
        return "\n\n" + fenced + "\n\n";
      }
      const fence = text.includes("`") ? "``" : "`";
      return fence + text + fence;
    }
    // Recover original LaTeX annotation when MathML or KaTeX is rendered.
    if (tag === "math" || node.classList?.contains("katex")
        || node.classList?.contains("katex-display")) {
      const annotation = node.querySelector?.('annotation[encoding="application/x-tex"]');
      const tex = String(annotation?.textContent
        || node.getAttribute?.("data-tex") || node.getAttribute?.("data-latex") || "").trim();
      if (tex) {
        const display = node.classList?.contains("katex-display")
          || node.getAttribute?.("display") === "block";
        return display ? "\n\n\\[" + tex + "\\]\n\n" : "\\(" + tex + "\\)";
      }
    }
    if (["strong", "b"].includes(tag)) {
      const text = inlineChildren(node).trim();
      return text ? `**${text}**` : "";
    }
    if (["em", "i"].includes(tag)) {
      const text = inlineChildren(node).trim();
      return text ? `*${text}*` : "";
    }
    if (["s", "del", "strike"].includes(tag)) {
      const text = inlineChildren(node).trim();
      return text ? `~~${text}~~` : "";
    }
    return inlineChildren(node);
  }

  function inlineChildren(node, literal = null) {
    return [...(node?.childNodes || [])].map(child => inlineMarkdown(child, literal)).join("");
  }

  function listItemText(li, depth, ordered, index) {
    const direct = [...li.childNodes]
      .filter(child => !(child instanceof Element && ["ul", "ol"].includes(child.tagName.toLowerCase())))
      .map(child => inlineMarkdown(child))
      .join("")
      .replace(/\s*\n\s*/g, " ")
      .trim();
    const prefix = ordered ? `${index + 1}. ` : "- ";
    const indent = "  ".repeat(depth);
    const lines = [`${indent}${prefix}${direct}`.trimEnd()];
    for (const nested of [...li.children].filter(child => ["UL", "OL"].includes(child.tagName))) {
      const nestedText = blockMarkdown(nested, depth + 1);
      if (nestedText) lines.push(nestedText);
    }
    return lines.join("\n");
  }

  function tableMarkdown(table) {
    const cells = [...table.querySelectorAll("tr")].map(
      row => [...row.querySelectorAll(":scope > th, :scope > td")]);
    const rows = cells.map(row => row.map(cell => inlineChildren(cell).replace(/\|/g, "\\|").replace(/\s*\n\s*/g, " ").trim()));
    if (!rows.length || !rows[0].length) return "";
    const width = Math.max(...rows.map(row => row.length));
    const padded = rows.map(row => [...row, ...Array(Math.max(0, width - row.length)).fill("")]);
    // Markdown supports one alignment per column. Preserve an unambiguous
    // authored alignment on the cloned cells; do not guess for mixed values.
    const columnAlignment = Array.from({length:width}, () => new Set());
    for (const row of cells) row.forEach((cell, index) => {
      const style = String(cell.style?.textAlign || "")
        || String(cell.getAttribute?.("style") || "").match(/(?:^|;)\s*text-align\s*:\s*([a-z]+)\s*(?:!important\s*)?(?:;|$)/i)?.[1];
      const value = String(style || cell.getAttribute?.("align") || "").trim().toLowerCase();
      if (["left","center","right"].includes(value)) columnAlignment[index].add(value);
    });
    const markers = columnAlignment.map(values => values.size !== 1 ? "---" :
      ({left:":---", center:":---:", right:"---:"})[[...values][0]]);
    const output = [`| ${padded[0].join(" | ")} |`, `| ${markers.join(" | ")} |`];
    for (const row of padded.slice(1)) output.push(`| ${row.join(" | ")} |`);
    const markdown = output.join("\n");
    const captions = [...(table.children || [])].filter(child => child.tagName === "CAPTION");
    if (captions.length !== 1) return markdown;
    const caption = inlineChildren(captions[0]).replace(/\s*\n\s*/g, " ").trim();
    if (!caption) return markdown;
    const side = String(captions[0].style?.captionSide || "")
      || String(captions[0].getAttribute?.("style") || "").match(/(?:^|;)\s*caption-side\s*:\s*(top|bottom)\s*(?:!important\s*)?(?:;|$)/i)?.[1];
    return String(side || "").toLowerCase() === "bottom"
      ? markdown + "\n\n" + caption : caption + "\n\n" + markdown;
  }

  function blockMarkdown(node, depth = 0, literal = null) {
    if (!node) return "";
    if (node.nodeType === Node.TEXT_NODE) return normalizeInline(node.nodeValue || "").trim();
    if (!(node instanceof Element)) return "";
    const tag = node.tagName.toLowerCase();
    // Modern code cards can render in CodeMirror instead of <pre>. A
    // generic inline text flatten loses newlines/indentation and fails the
    // ABCD Python code fence even though the model produced real code.
    if (tag === "div" && node.matches?.(".cm-editor,.monaco-editor")) {
      const cm = [...node.querySelectorAll(".cm-content .cm-line")];
      const monaco = cm.length ? [] : [...node.querySelectorAll(".view-lines .view-line")];
      const lines = cm.length ? cm : monaco;
      const total = Number(node.querySelector?.("[aria-rowcount]")?.getAttribute?.("aria-rowcount") || 0);
      const cmVirtual = cm.length > 0 && !!node.querySelector?.(".cm-gap");
      const viewport = node.querySelector?.(".monaco-scrollable-element");
      const viewportComplete = Boolean(viewport &&
        Number.isFinite(viewport.scrollHeight) && Number.isFinite(viewport.clientHeight) &&
        viewport.scrollHeight <= viewport.clientHeight + 2);
      const monacoVirtual = monaco.length > 0 &&
        !((total > 0 && total <= monaco.length) || viewportComplete);
      if (!lines.length || cmVirtual || monacoVirtual) return "";
      const text = lines.map(line => String(line.textContent || "")).join("\n").replace(/\r\n?/g,"\n");
      if (!text.trim() || text.length > 150000) return "";
      const ticks = "`".repeat(Math.max(3, ...[...text.matchAll(/`+/g)].map(hit=>hit[0].length+1)));
      const fenced = ticks + languageOf(node) + "\n" + text + "\n" + ticks;
      literal?.push(fenced);
      return fenced;
    }
    if (tag === "pre") {
      const text = String(node.querySelector("code")?.textContent || node.textContent || "").replace(/\r\n?/g, "\n");
      const language = languageOf(node);
      const ticks = "`".repeat(Math.max(3, ...[...text.matchAll(/`+/g)].map(hit=>hit[0].length+1)));
      const fenced = ticks + language + "\n" + text + "\n" + ticks;
      literal?.push(fenced);
      return fenced;
    }
    if (["ul", "ol"].includes(tag)) {
      const ordered = tag === "ol";
      return [...node.children].filter(child => child.tagName === "LI")
        .map((li, index) => listItemText(li, depth, ordered, index))
        .filter(Boolean)
        .join("\n");
    }
    if (tag === "table") return tableMarkdown(node);
    if (/^h[1-6]$/.test(tag)) {
      const level = Number(tag.slice(1));
      const text = inlineChildren(node).replace(/\s*\n\s*/g, " ").trim();
      return text ? `${"#".repeat(level)} ${text}` : "";
    }
    if (tag === "blockquote") {
      const innerLiterals = literal ? [] : null;
      const text = blockChildren(node, depth, innerLiterals).trim();
      const quote = value => value.split("\n").map(line => `> ${line}`).join("\n");
      if (innerLiterals) for (const value of innerLiterals) literal.push(quote(value));
      return text ? quote(text) : "";
    }
    if (tag === "hr") return "---";
    if (["p", "div", "section", "article", "main"].includes(tag)) {
      const hasBlockChildren = [...node.children].some(child => /^(P|DIV|SECTION|ARTICLE|PRE|UL|OL|TABLE|BLOCKQUOTE|H[1-6]|HR)$/.test(child.tagName));
      if (hasBlockChildren) return blockChildren(node, depth, literal);
      const before = literal?.length;
      const content = inlineChildren(node, literal);
      return (literal?.length !== before ? content : content.replace(/[ \t]+\n/g, "\n")).trim();
    }
    if (tag === "li") return listItemText(node, depth, false, 0);
    return inlineMarkdown(node, literal).trim();
  }

  function blockChildren(node, depth = 0, literal = null) {
    const chunks = [];
    let inline = "";
    const flushInline = () => {
      if (inline.trim()) chunks.push(inline.trim());
      inline = "";
    };
    for (const child of node.childNodes || []) {
      if (child instanceof Element
          && /^(PRE|UL|OL|TABLE|BLOCKQUOTE|H[1-6]|HR|P|DIV|SECTION|ARTICLE)$/i.test(child.tagName)) {
        flushInline();
        const block = blockMarkdown(child, depth, literal);
        if (block) chunks.push(block);
      } else {
        // Text, emphasis, links and images belong to one inline run.
        // Separating each node with a blank line corrupts rich paragraphs.
        inline += inlineMarkdown(child, literal);
      }
    }
    flushInline();
    return chunks.join("\n\n");
  }

  // Whitespace normalization is useful for prose, but it can change the
  // value of literal code (for example a Python multiline string). Only
  // protect exact fenced blocks produced by recognized native code nodes.
  // A duplicate or ambiguous textual match keeps the legacy output.
  function normalizeCapturedMarkdown(node) {
    const spans = [];
    const markdown = blockMarkdown(node, 0, spans).replace(/\r\n?/g, "\n");
    if (!spans.length || spans.length > 64 || markdown.length > 1500000) return normalizeOutput(markdown);
    const cleanProse = value => value.replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n");
    let cursor = 0;
    let result = "";
    for (const span of spans) {
      const start = markdown.indexOf(span, cursor);
      if (start < 0 || (start > 0 && markdown[start - 1] !== "\n")
          || markdown.indexOf(span) !== start || markdown.indexOf(span, start + 1) !== -1)
        return normalizeOutput(markdown);
      const end = start + span.length;
      if (end < markdown.length && markdown[end] !== "\n") return normalizeOutput(markdown);
      result += cleanProse(markdown.slice(cursor, start)) + span;
      cursor = end;
    }
    return (result + cleanProse(markdown.slice(cursor))).trim();
  }

  function extractMarkdown(node) {
    const clone = cleanClone(node);
    if (!clone) return "";
    return normalizeCapturedMarkdown(clone);
  }

  // Surgical same-request insertions preserve every existing image URL,
  // archived file link, formula and table in the canonical OpenAI text.
  // Any ambiguous anchor returns the original untouched; an observer cannot
  // invent a second terminal or reconstruct missing media by ordinal order.
  function spliceVerifiedCodeIntoCanonical(original, enriched, codeTexts) {
    const source=String(original || "");
    if (!source || !enriched || !Array.isArray(codeTexts) || !codeTexts.length ||
        codeTexts.length>8) return {text:source,integrated:0,reason:"code-input-unavailable"};
    const blocks=[...enriched.matchAll(/(?:^|\n)(`{3,}|~{3,})[^\n]*\n([\s\S]*?)\n\1(?=\n|$)/g)];
    const uniqueMatch = (fragment, direction, text) => {
      const parts=fragment.split(/\n\n+/).map(s=>s.trim())
        .filter(s=>s.length>=24 && !s.startsWith("`"));
      const paragraph=direction==="before" ? parts[parts.length-1] : parts[0];
      if (!paragraph) return -1;
      const options=[paragraph, direction==="before" ? paragraph.slice(-100) : paragraph.slice(0,100),
        direction==="before" ? paragraph.slice(-56) : paragraph.slice(0,56)];
      for (const part of options) {
        if (part.length<24) continue;
        const at=text.indexOf(part);
        if (at>=0 && at===text.lastIndexOf(part))
          return direction==="before" ? at+part.length : at;
      }
      return -1;
    };
    const editorSource = doc => String(doc || "").replace(/\r\n?/g, "\n");
    const withoutTerminalNewlines = body => body.replace(/\n+$/g, "");
    // Keep the existing ambiguity rule even when two editor cards differ
    // only by their terminal source newlines.
    if (new Set(codeTexts.map(doc=>withoutTerminalNewlines(editorSource(doc)))).size
        !==codeTexts.length)
      return {text:source,integrated:0,reason:"duplicate-editor-text-ambiguous"};
    let result=source, inserted=0;
    for (const doc of codeTexts) {
      const body=editorSource(doc), textKey=withoutTerminalNewlines(body);
      if (!textKey || body.length>150000)
        return {text:source,integrated:0,reason:"invalid-verified-code"};
      const matchesTextKey=match=>withoutTerminalNewlines(String(match[2]))===textKey;
      if (result.includes(textKey)) {
        // A raw substring is not proof of a positioned Markdown code block.
        // Count potential occurrences conservatively, but certify only exact
        // source bytes (the fence separator is not part of the captured body).
        const existing=[...result.matchAll(/(?:^|\n)(`{3,}|~{3,})[^\n]*\n([\s\S]*?)\n\1(?=\n|$)/g)]
          .filter(matchesTextKey);
        if (existing.length===1) {
          if (existing[0][2]!==body)
            return {text:source,integrated:0,reason:"existing-code-fence-trailing-newlines-mismatch"};
          inserted++;continue;
        }
        return {text:source,integrated:0,
          reason:existing.length ? "existing-code-fence-ambiguous"
            : "editor-code-plain-text-ambiguous"};
      }
      const matches=blocks.filter(matchesTextKey);
      if (matches.length!==1) return {text:source,integrated:0,reason:"code-fence-not-unique"};
      if (matches[0][2]!==body)
        return {text:source,integrated:0,reason:"code-fence-trailing-newlines-mismatch"};
      const match=matches[0], start=match.index+(match[0].startsWith("\n")?1:0);
      const prefix=enriched.slice(0,start), suffix=enriched.slice(match.index+match[0].length);
      const before=uniqueMatch(prefix,"before",result);
      const after=uniqueMatch(suffix,"after",result);
      // Both independent, unique anchors must enclose a short gap in the
      // canonical reply (often the "Python" code-card label).
      if (before<0 || after<before || after-before>1200)
        return {text:source,integrated:0,reason:"code-position-unverified"};
      const segment=match[0].replace(/^\n/,"").trim();
      result=result.slice(0,after)+segment+"\n\n"+result.slice(after);
      inserted++;
    }
    return {text:result,integrated:inserted,reason:"verified-editor-anchor-insert"};
  }

  // v311: freeze a proven code-card position immediately when the
  // same-request MAIN-world editor read succeeds. Native capture must then
  // ACK a sometimes multi-megabyte snapshot asynchronously; React may
  // rehydrate/detach the original .cm-editor before request-v6's terminal
  // callback runs. Keeping a bounded, private textual *prepared splice*
  // avoids depending on that now-stale DOM node. No content leaves the
  // extension except through the existing request-v6 final response.
  function prepareVerifiedEditorMarkdown(node, verifiedEditorDocs) {
    if (!(verifiedEditorDocs instanceof Map) || verifiedEditorDocs.size===0
        || verifiedEditorDocs.size>8)
      return {ok:false,reason:"no-verified-editor-state"};
    const evidence={docs:verifiedEditorDocs,found:0,integrated:0,reason:""};
    const clone=cleanClone(node,evidence);
    if (!clone || evidence.found!==verifiedEditorDocs.size ||
        evidence.integrated!==verifiedEditorDocs.size)
      return {ok:false,reason:evidence.reason||"editor-reply-scope-incomplete"};
    // Do not globally normalize newlines: Python programs legitimately
    // contain multiple blank lines. Nor serialize DOM HTML/URLs as proofs.
    const enriched=blockMarkdown(clone);
    const codeTexts=[...verifiedEditorDocs.values()].map(x=>x.text);
    if (!enriched || enriched.length>300000
        || codeTexts.some(text=>typeof text!=="string" || !text.trim()
          || text.length>150000)
        || codeTexts.length!==evidence.integrated)
      return {ok:false,reason:"editor-prepared-size-or-coverage"};
    return {ok:true,enriched,codeTexts,integrated:evidence.integrated};
  }

  function mergeVerifiedEditorMarkdown(original, node, verifiedEditorDocs) {
    const ready=prepareVerifiedEditorMarkdown(node,verifiedEditorDocs);
    if (!ready.ok) return {text:String(original||""),integrated:0,
      reason:ready.reason||"editor-reply-scope-incomplete"};
    return spliceVerifiedCodeIntoCanonical(original,ready.enriched,
      ready.codeTexts);
  }

  function blobToDataUrl(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(reader.error || new Error("Unable to read image"));
      reader.readAsDataURL(blob);
    });
  }

  async function inlineBlobImages(clone) {
    if (!clone?.querySelectorAll) return { inlined: 0, bytes: 0 };
    let inlined = 0;
    let total = 0;
    const stats = { candidate_count: 0, direct_attempts: 0, direct_succeeded: 0,
      direct_failed: 0, relay_attempts: 0, relay_succeeded: 0,
      rejected_source: 0, rejected_size: 0, rejected_mime: 0,
      relay_last_error: "" };
    for (const img of [...clone.querySelectorAll("img")].slice(0, MAX_INLINE_IMAGES)) {
      const src = String(img.getAttribute("src") || "").trim();
      // Same-origin authenticated images and CORS-readable CDN images must
      // travel with the API response; a transient browser URL is not durable.
      stats.candidate_count += 1;
      if (!trustedMediaSource(src) || (!src.startsWith("blob:") && !/^https:\/\//i.test(src))) {
        stats.rejected_source += 1;
        continue;
      }
      stats.direct_attempts += 1;
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 4500);
      try {
        const mediaUrl = src.startsWith("blob:") ? null : new URL(src);
        const sameOrigin = mediaUrl?.origin === location.origin;
        const response = await fetch(src, {
          credentials: sameOrigin ? "include" : "omit",
          signal: controller.signal,
        });
        if (!response.ok) throw new Error("media-fetch-unavailable");
        const declaredSize = Number(response.headers.get("content-length") || 0);
        if (declaredSize > MAX_INLINE_IMAGE_BYTES || declaredSize + total > MAX_INLINE_IMAGE_TOTAL_BYTES) {
          stats.rejected_size += 1;
          continue;
        }
        const type = String(response.headers.get("content-type") || "").toLowerCase();
        if (type && !RASTER_IMAGE.test(type.split(";")[0].trim())) {
          stats.rejected_mime += 1;
          continue;
        }
        const blob = await response.blob();
        if (!RASTER_IMAGE.test(blob.type)) {
          stats.rejected_mime += 1;
          continue;
        }
        if (!blob.size || blob.size > MAX_INLINE_IMAGE_BYTES || total + blob.size > MAX_INLINE_IMAGE_TOTAL_BYTES) {
          stats.rejected_size += 1;
          continue;
        }
        const dataUrl = await blobToDataUrl(blob);
        if (!dataUrl.startsWith("data:image/")) continue;
        img.setAttribute("src", dataUrl);
        total += blob.size;
        inlined += 1;
        stats.direct_succeeded += 1;
      } catch (_) {
        stats.direct_failed += 1;
        // Content scripts cannot always fetch signed CDN images due to page
        // CORS. The read-only background relay only accepts approved OpenAI
        // media hosts and never receives arbitrary page URLs.
        if (/^https:\/\//i.test(src)) {
          stats.relay_attempts += 1;
          try {
            const result = await chrome.runtime.sendMessage({
              type: "chat2api.media.fetch-v175", url: src,
            });
            const data = String(result?.data_url || "");
            const bytes = Number(result?.bytes || 0);
            if (result?.ok && RASTER_DATA_URI.test(data)
                && bytes > 0 && bytes <= MAX_INLINE_IMAGE_BYTES
                && total + bytes <= MAX_INLINE_IMAGE_TOTAL_BYTES) {
              img.setAttribute("src", data);
              total += bytes;
              inlined += 1;
              stats.relay_succeeded += 1;
            } else {
              const reason = String(result?.error || "invalid-image-payload");
              stats.relay_last_error = [
                "untrusted-image-source", "unusable-image-response",
                "image-size-or-format", "image-download-unavailable",
                "invalid-image-payload",
              ].includes(reason) ? reason : "invalid-image-payload";
            }
          } catch (_) { stats.relay_last_error = "transport-error"; }
        }
      } finally {
        clearTimeout(timer);
      }
    }
    return { inlined, bytes: total, stats };
  }

  async function captureFinalMarkdown(node, options = null) {
    const editorContext = options?.verifiedEditorDocs instanceof Map
      ? {docs:options.verifiedEditorDocs,found:0,integrated:0,reason:""} : null;
    const clone = cleanClone(node, editorContext);
    if (!clone) return {
      text:"", image_inlined_count:0, image_inlined_bytes:0,
      verified_code_document_count:0,
      code_integration_error:editorContext?.reason || "clone-unavailable",
    };
    let embedded = 0;
    for (const image of [...clone.querySelectorAll("img")]) {
      const src = String(image.getAttribute("src") || "");
      if (!src.startsWith("data:")) continue;
      const base64 = src.slice(src.indexOf(",") + 1);
      const bounded = RASTER_DATA_URI.test(src)
        && base64.length > 0
        && base64.length % 4 === 0
        && base64.length <= 4 * Math.ceil(MAX_INLINE_IMAGE_BYTES / 3);
      if (bounded) embedded += 1;
      else image.removeAttribute("src");
    }
    const previewCount = previewFileControls(node).length;
    const fileStats = await inlineGeneratedFiles(clone);
    const imageStats = await inlineBlobImages(clone);
    return {
      text: normalizeCapturedMarkdown(clone),
      verified_code_document_count:editorContext?.integrated || 0,
      code_integration_error:editorContext?.reason || "",
      image_inlined_count: imageStats.inlined,
      image_embedded_count: embedded,
      image_inlined_bytes: imageStats.bytes,
      image_transfer_stats: imageStats.stats,
      file_inlined_count: fileStats.count,
      file_inlined_bytes: fileStats.bytes || 0,
      file_preview_count: previewCount,
      file_transfer_error: fileStats.error
        || (previewCount && fileStats.count === 0 ? "preview-only-no-binary-link" : ""),
    };
  }

  globalThis[KEY] = Object.freeze({
    version: VERSION,
    format: "markdown",
    contentRoot,
    hasCandidateImage,
    hasCandidateFile,
    hasPreviewFile,
    snapshotPageMedia,
    locateNewPageMedia,
    capturePageImages,
    extractMarkdown,
    mergeVerifiedEditorMarkdown,
    prepareVerifiedEditorMarkdown,
    spliceVerifiedCodeIntoCanonical,
    captureFinalMarkdown,
  });
})();
