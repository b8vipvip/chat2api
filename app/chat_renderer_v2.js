/* W-03: Strictly DOM-built Markdown and rich-block presentation.
 * This is a view layer. It does not authenticate media, execute tools, or
 * decide Worker completion/native snapshot finality.
 */
(() => {
  "use strict";
  const MAX_TEXT = 120000;
  const MAX_BLOCKS = 100;
  const MAX_MATH_CHARS = 4096;
  const TICK = String.fromCharCode(96);
  const CITE_OPEN = String.fromCharCode(0xE200) + "cite" + String.fromCharCode(0xE202);
  const CITE_SEPARATOR = String.fromCharCode(0xE202);
  const CITE_CLOSE = String.fromCharCode(0xE201);

  function node(tag, css, value) {
    const element = document.createElement(tag);
    if (css) element.className = css;
    if (value !== undefined) element.textContent = String(value);
    return element;
  }

  const sourcePopoverDocuments = new WeakSet();
  let sourcePopoverSequence = 0;

  function closeSourcePopovers(doc) {
    if (!doc || typeof doc.querySelectorAll !== "function") return;
    doc.querySelectorAll('.native-source-chip-links[data-open="true"]').forEach(popover => {
      popover.dataset.open = "false";
      const wrapper = popover.closest(".native-source-chip-with-links");
      const trigger = wrapper?.querySelector(".native-source-chip-trigger");
      trigger?.setAttribute("aria-expanded", "false");
    });
  }

  function positionSourcePopover(trigger, popover, doc) {
    const view = doc.defaultView || window;
    const rect = trigger.getBoundingClientRect();
    const viewportWidth = Math.max(0, Number(view.innerWidth) || 360);
    const viewportHeight = Math.max(0, Number(view.innerHeight) || 480);
    const width = Math.min(360, Math.max(1, viewportWidth - 24));
    const maxHeight = Math.max(1, viewportHeight - 16);
    popover.style.maxWidth = width + "px";
    popover.style.maxHeight = maxHeight + "px";
    popover.style.boxSizing = "border-box";
    popover.style.overflowY = "auto";
    const height = Math.min(Math.max(1, Number(popover.getBoundingClientRect().height) || Number(popover.scrollHeight) || 360),
      maxHeight);
    const maxLeft = Math.max(8, viewportWidth - width - 8);
    const left = Math.min(maxLeft, Math.max(8, rect.left));
    let top = rect.bottom + 8;
    if (top + height > viewportHeight - 8) {
      top = Math.max(8, rect.top - height - 8);
    }
    popover.style.left = Math.round(left) + "px";
    popover.style.top = Math.round(top) + "px";
  }

  function installSourcePopoverDismissal(doc) {
    if (!doc || typeof doc.addEventListener !== "function" || sourcePopoverDocuments.has(doc)) return;
    sourcePopoverDocuments.add(doc);
    doc.addEventListener("pointerdown", event => {
      const target = event.target && event.target.nodeType === 1
        ? event.target : event.target?.parentElement;
      const open = doc.querySelector('.native-source-chip-links[data-open="true"]');
      if (!open) return;
      const wrapper = open.closest(".native-source-chip-with-links");
      if (target?.closest?.(".native-source-chip-with-links") === wrapper) return;
      closeSourcePopovers(doc);
    }, true);
    doc.addEventListener("focusin", event => {
      const open = doc.querySelector('.native-source-chip-links[data-open="true"]');
      if (!open) return;
      const wrapper = open.closest(".native-source-chip-with-links");
      if (event.target?.closest?.(".native-source-chip-with-links") === wrapper) return;
      closeSourcePopovers(doc);
    });
    doc.addEventListener("keydown", event => {
      if (event.key !== "Escape") return;
      const open = doc.querySelector('.native-source-chip-links[data-open="true"]');
      if (!open) return;
      event.preventDefault?.();
      event.stopPropagation?.();
      const wrapper = open.closest(".native-source-chip-with-links");
      closeSourcePopovers(doc);
      wrapper?.querySelector(".native-source-chip-trigger")?.focus({preventScroll:true});
    });
    const view = doc.defaultView;
    view?.addEventListener("resize", () => closeSourcePopovers(doc), {passive:true});
    view?.addEventListener("scroll", event => {
      // Scrolling the source list itself must not dismiss a long citation card.
      const target = event.target;
      if (target?.closest?.('.native-source-chip-links[data-open="true"]')) return;
      closeSourcePopovers(doc);
    }, true);
  }

  function safeUrl(value) {
    const raw = typeof value === "string" ? value.trim() : "";
    if (!raw || raw.length > 2048) return "";
    try {
      const url = new URL(raw, document.baseURI);
      if (url.protocol !== "http:" && url.protocol !== "https:") return "";
      // Protocol-relative and credential-bearing URLs are avoided.
      if (raw.startsWith("//") || url.username || url.password) return "";
      return url.href;
    } catch { return ""; }
  }

  function appendLink(parent, text, raw) {
    const url = safeUrl(raw);
    if (!url) {
      parent.appendChild(document.createTextNode(text));
      return;
    }
    const a = node("a", "", text);
    a.href = url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.referrerPolicy = "no-referrer";
    parent.appendChild(a);
  }

  function appendBareLink(parent, token) {
    // Sentence punctuation belongs to the prose; balanced URL parentheses
    // remain part of the destination. Explicit Markdown links are unchanged.
    let end = token.length;
    let balance = 0;
    for (const char of token) {
      if (char === "(") balance++;
      else if (char === ")") balance--;
    }
    while (end > 0) {
      const char = token[end - 1];
      if (/[.,!?。，“”‘’！？、；]/.test(char)) {
        end--;
      } else if (char === ")" && balance < 0) {
        balance++;
        end--;
      } else {
        break;
      }
    }
    const url = token.slice(0, end);
    if (!url || !safeUrl(url)) {
      parent.appendChild(document.createTextNode(token));
      return;
    }
    appendLink(parent, url, url);
    if (end < token.length) {
      parent.appendChild(document.createTextNode(token.slice(end)));
    }
  }

  function mathFallback(host, tex, displayMode) {
    if (displayMode) {
      const pre = node("pre", "math-fallback");
      pre.appendChild(node("code", "", tex));
      host.appendChild(pre);
    } else {
      host.appendChild(node("code", "math-fallback", tex));
    }
  }

  function renderMath(host, source, displayMode) {
    const raw = String(source || "");
    if (!raw.trim()) return;
    if (raw.length > MAX_MATH_CHARS) {
      const {shown} = boundedPreview(raw, MAX_MATH_CHARS);
      mathFallback(host, shown + "\n[公式过长，未完整渲染]", displayMode);
      return;
    }
    const tex = raw;
    const katex = window.katex;
    if (!katex || typeof katex.render !== "function") {
      mathFallback(host, tex, displayMode);
      return;
    }
    const target = node(displayMode ? "div" : "span",
      displayMode ? "math-block" : "math-inline");
    try {
      katex.render(tex, target, {
        displayMode: Boolean(displayMode),
        output: "htmlAndMathml",
        throwOnError: false,
        trust: false,
        strict: "warn",
        maxExpand: 1000,
        maxSize: 20,
      });
      host.appendChild(target);
    } catch {
      mathFallback(host, tex, displayMode);
    }
  }

  function safeCitationUrl(value) {
    const normalized = safeUrl(value);
    if (!normalized) return "";
    try {
      const url = new URL(normalized);
      const host = url.hostname.toLowerCase().replace(/\.$/, "");
      if (url.protocol !== "https:" || url.username || url.password
          || (url.port && url.port !== "443") || !host || host.includes(":")
          || /^\d{1,3}(?:\.\d{1,3}){3}$/.test(host)
          || ["chatgpt.com","chat.openai.com","localhost"].includes(host)
          || /(?:^|\.)(?:chatgpt\.com|localhost|local|internal|test|invalid|example|onion)$/.test(host)
          || !/^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/.test(host)
          || (window.location && url.origin === window.location.origin)) return "";
      return url.href;
    } catch { return ""; }
  }

  function safeCitationText(value, limit) {
    if (typeof value !== "string") return "";
    return value.replace(/[\u0000-\u001f\u007f]/g, " ")
      .replace(/\s+/g, " ").trim().slice(0, limit);
  }

  function normalizeCitationReferences(value) {
    if (!Array.isArray(value)) return [];
    const result = [];
    const seen = new Set();
    for (const item of value.slice(0, 32)) {
      if (!item || typeof item !== "object") continue;
      const url = safeCitationUrl(item.url);
      if (!url) continue;
      const rawId = String(item.id || "").trim().slice(0, 128);
      const hasId = /^[A-Za-z0-9_.:-]{1,128}$/.test(rawId);
      const identity = hasId ? "id:" + rawId : "url:" + url;
      if (seen.has(identity)) continue;
      seen.add(identity);
      const ids = hasId ? [...new Set([rawId,...(Array.isArray(item.ids)
        ? item.ids.slice(0,32).filter(id=>typeof id==="string" && /^[A-Za-z0-9_.:-]{1,128}$/.test(id))
        : [])])].slice(0,32) : [];
      result.push({
        id: hasId ? rawId : "source-" + (result.length + 1),
        ...(ids.length > 1 ? {ids} : {}),
        url,
        title: safeCitationText(item.title, 180),
        snippet: safeCitationText(item.snippet, 420),
      });
    }
    return result;
  }

  function safeMarkdownImageUrl(value) {
    const normalized = safeUrl(value);
    if (!normalized) return "";
    try {
      const url = new URL(normalized);
      const host = url.hostname.toLowerCase().replace(/\.$/, "");
      if (url.protocol !== "https:" || url.username || url.password
          || (url.port && url.port !== "443") || !host || host.includes(":")
          || /^\d{1,3}(?:\.\d{1,3}){3}$/.test(host)) return "";
      if (url.pathname.startsWith("/api/media/") && !url.pathname.includes("/../")) {
        return url.href;
      }
      if (host === "www.google.com" && url.pathname === "/s2/favicons") {
        const rawDomain = url.searchParams.get("domain") || "";
        let domain;
        try {
          domain = new URL(rawDomain.includes("://") ? rawDomain : "https://" + rawDomain);
        } catch { return ""; }
        if (domain.protocol === "https:" && !domain.username && !domain.password
            && domain.hostname.toLowerCase() === "play.google.com") return url.href;
      }
      return "";
    } catch { return ""; }
  }

  function sourceGroupForLabel(label, references) {
    const compact = safeCitationText(label, 180).toLowerCase().replace(/[\s._-]/g, "");
    const suffix = compact.match(/\+(\d{1,2})$/);
    const base = compact.replace(/\+\d{1,2}$/, "");
    const requested = suffix ? Number(suffix[1]) + 1 : 1;
    let indices = [];
    if (["appsongoogleplay", "googleplay", "googleplaystore", "googleplayapps"].includes(base)) {
      indices = references.map((item, index) => {
        try {
          return new URL(item.url).hostname.toLowerCase() === "play.google.com" ? index : -1;
        } catch { return -1; }
      }).filter(index => index >= 0);
    } else if (/^(?:(\d{1,2}))?(sources?|citations?|references?)$/.test(base)) {
      indices = references.map((_item, index) => index);
    } else {
      indices = references.map((item, index) => {
        let host = "";
        try { host = new URL(item.url).hostname.toLowerCase().replace(/^www\./, ""); } catch {}
        const hostText = host.replace(/[\s._-]/g, "");
        const titleText = safeCitationText(item.title, 180).toLowerCase().replace(/[\s._-]/g, "");
        return (hostText && base.includes(hostText)) || (titleText && base === titleText) ? index : -1;
      }).filter(index => index >= 0);
    }
    const seenUrls = new Set();
    return indices.filter(index => {
      const url = references[index].url;
      if (seenUrls.has(url)) return false;
      seenUrls.add(url);
      return true;
    }).slice(0, Math.min(8, requested));
  }

  function appendSourceGroup(parent, label, references, iconSource) {
    const selected = sourceGroupForLabel(label, references);
    if (!selected.length) return false;
    const doc = parent.ownerDocument || document;
    installSourcePopoverDismissal(doc);
    const wrapper = node("span", "native-source-chip-with-links");
    wrapper.setAttribute("role", "group");
    wrapper.setAttribute("aria-label", safeCitationText(label, 180));
    const iconUrl = safeMarkdownImageUrl(iconSource);
    if (iconUrl) {
      const icon = node("img", "native-source-chip-icon");
      icon.src = iconUrl;
      icon.alt = "";
      icon.loading = "lazy";
      icon.decoding = "async";
      icon.referrerPolicy = "no-referrer";
      wrapper.appendChild(icon);
    }
    wrapper.appendChild(node("span", "native-source-chip-label",
      safeCitationText(label, 180).replace(/\s*\+(\d{1,2})$/, " +$1")));
    const trigger = node("button", "native-source-chip-trigger", "↗");
    trigger.type = "button";
    trigger.setAttribute("aria-haspopup", "dialog");
    trigger.setAttribute("aria-label", "查看 " + selected.length + " 个来源");
    trigger.setAttribute("aria-expanded", "false");
    wrapper.appendChild(trigger);
    const popover = node("span", "native-source-chip-links");
    popover.id = "native-source-popover-" + (++sourcePopoverSequence);
    if (!popover.dataset) popover.dataset = {};
    popover.dataset.open = "false";
    popover.setAttribute("role", "dialog");
    popover.setAttribute("aria-label", "来源列表");
    trigger.setAttribute("aria-controls", popover.id);
    trigger.addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      const wasOpen = popover.dataset.open === "true";
      closeSourcePopovers(doc);
      if (wasOpen) {
        trigger.focus({preventScroll:true});
        return;
      }
      popover.dataset.open = "true";
      trigger.setAttribute("aria-expanded", "true");
      positionSourcePopover(trigger, popover, doc);
      popover.querySelector(".native-inline-reference")?.focus({preventScroll:true});
    });
    selected.forEach(referenceIndex => {
      const reference = references[referenceIndex];
      const link = node("a", "native-inline-reference");
      link.href = reference.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer nofollow";
      link.referrerPolicy = "no-referrer";
      const host = new URL(reference.url).hostname;
      link.setAttribute("aria-label", (reference.title || host) + " · " + host
        + (reference.snippet ? " · " + reference.snippet : ""));
      link.appendChild(node("strong", "", reference.title || host));
      link.appendChild(node("small", "", host));
      if (reference.snippet) link.appendChild(node("span", "", reference.snippet));
      popover.appendChild(link);
    });
    wrapper.appendChild(popover);
    parent.appendChild(wrapper);
    return true;
  }

  function appendMarkdownImage(parent, alt, rawUrl) {
    const src = safeMarkdownImageUrl(rawUrl);
    if (!src) {
      parent.appendChild(node("span", "markdown-image-unavailable", "[图片不可用]"));
      return;
    }
    const image = node("img", "markdown-inline-image");
    image.src = src;
    image.alt = "";
    image.setAttribute("aria-label", safeCitationText(alt, 200) || "图片");
    image.loading = "lazy";
    image.decoding = "async";
    image.referrerPolicy = "no-referrer";
    parent.appendChild(image);
  }

  function appendCitationMarker(parent, token, references) {
    const ids = token.slice(CITE_OPEN.length, -1).split(CITE_SEPARATOR);
    const seen = new Set();
    const matches = [];
    let unresolved = false;
    for (const id of ids) {
      if (!/^[A-Za-z0-9_.:-]{1,128}$/.test(id)) {
        unresolved = true;
        continue;
      }
      if (seen.has(id)) continue;
      seen.add(id);
      const candidates = references.filter(item => item.id === id || item.ids?.includes(id));
      // An alias must identify exactly one validated source. Different
      // references claiming the same ID are ambiguous, never guessed.
      if (candidates.length !== 1) { unresolved = true; continue; }
      if (!matches.includes(candidates[0])) matches.push(candidates[0]);
    }
    if (!matches.length) {
      const unavailable = node("span", "citation-unresolved", "[引用来源不可用]");
      unavailable.title = "无法关联到已验证的搜索来源";
      parent.appendChild(unavailable);
      return;
    }
    matches.forEach((reference, index) => {
      if (index) parent.appendChild(document.createTextNode(" "));
      const number = references.indexOf(reference) + 1;
      const link = node("a", "inline-citation", "[" + number + "]");
      link.href = reference.url;
      const host = new URL(reference.url).hostname;
      const title = reference.title || host;
      const snippet = reference.snippet || "";
      link.title = [title, snippet].filter(Boolean).join("\n");
      link.setAttribute("data-preview", [title, host, snippet].filter(Boolean).join("\n").slice(0, 700));
      link.setAttribute(
        "aria-label",
        ("引用来源 " + number + ": " + title + (snippet ? "。 " + snippet : "")).slice(0, 700),
      );
      link.target = "_blank";
      link.rel = "noopener noreferrer nofollow";
      link.referrerPolicy = "no-referrer";
      parent.appendChild(link);
    });
    if (unresolved) {
      parent.appendChild(document.createTextNode(" "));
      const unavailable = node("span", "citation-unresolved", "[部分引用来源不可用]");
      unavailable.title = "部分引用无法关联到已验证的搜索来源";
      parent.appendChild(unavailable);
    }
  }

  function inline(parent, raw, references = [], depth = 0, incompleteEnd = false) {
    const text = String(raw || "");
    if (depth >= 4) {
      parent.appendChild(document.createTextNode(text));
      return;
    }
    function formatted(tag, content) {
      const element = node(tag);
      inline(element, content, references, depth + 1);
      parent.appendChild(element);
    }
    // Permit a bounded nesting depth for literal URL parentheses; the
    // unchanged URL/media validators still decide whether a link can render.
    const destination = "(?:[^\\s()]|\\((?:[^\\s()]|\\([^\\s()]*\\))*\\))+";
    const pattern = new RegExp(
      "(" + String.raw`\\[\\*_~\x60]` + "|" + "(?<!" + TICK + ")(" + TICK + "{1,32})(?!" + TICK + ")[^\\n]+?(?<!" + TICK + ")\\2(?!" + TICK + ")" +
      "|" + CITE_OPEN + "[^" + CITE_CLOSE + "]{1,512}" + CITE_CLOSE +
      "|\\\\\\([^\\n]+?\\\\\\)" +
      "|\\$(?!\\$)[^$\\n]+\\$(?!\\$)" +
      "|!\\[[^\\]\\n]{0,200}\\]\\(" + destination + "\\)" +
      "|\\[[^\\]\\n]{1,160}\\]\\(" + destination + "\\)" +
      "|(?<!\\*)\\*{3}(?=\\S)[^*\\n]+?(?<=\\S)\\*{3}(?!\\*)" +
      "|(?<![\\p{L}\\p{N}_\\\\])_{3}(?=\\S)[^_\\n]+?(?<=\\S)_{3}(?![\\p{L}\\p{N}_])" +
      "|(?<![\\p{L}\\p{N}_\\\\])_{2}(?=\\S)[^_\\n]+?(?<=\\S)_{2}(?![\\p{L}\\p{N}_])" +
      "|(?<![\\p{L}\\p{N}_\\\\])_(?=\\S)[^_\\n]+?(?<=\\S)_(?![\\p{L}\\p{N}_])" +
      "|~~[^~\\n]+~~|\\*\\*[^*\\n]+\\*\\*|\\*[^*\\n]+\\*" +
      "|https?:\\/\\/[^\\s<>]+)", "gu"
    );
    let last = 0;
    for (const match of text.matchAll(pattern)) {
      if (match.index < last) continue;
      const token = match[0];
      if (match.index > last) {
        parent.appendChild(document.createTextNode(text.slice(last, match.index)));
      }
      if (token.length === 2 && token[0] === "\\" && ("\\*_~" + TICK).includes(token[1])) {
        // Escaped formatting marks are literal text, never a new rich node.
        parent.appendChild(document.createTextNode(token));
      } else if (token.startsWith("![")) {
        const split = token.indexOf("](");
        const alt = token.slice(2, split);
        const rawUrl = token.slice(split + 2, -1);
        const badge = text.slice(match.index + token.length)
          .match(/^\s*(Apps on Google Play(?:\s*\+\d{1,2})?)/i);
        if (badge && appendSourceGroup(parent, badge[1], references, rawUrl)) {
          last = match.index + token.length + badge[0].length;
          continue;
        }
        appendMarkdownImage(parent, alt, rawUrl);
      } else if (match[2]) {
        // Exact matching backtick runs preserve literal inner delimiters.
        // As in Markdown code spans, one symmetric pad space is syntax.
        const width = match[2].length;
        let code = token.slice(width, -width);
        if (code.startsWith(" ") && code.endsWith(" ") && /[^ ]/.test(code)) code = code.slice(1,-1);
        parent.appendChild(node("code", "", code));
      } else if (token.startsWith(CITE_OPEN)) {
        appendCitationMarker(parent, token, references);
      } else if (token.startsWith("\\(")) {
        renderMath(parent, token.slice(2, -2), false);
      } else if (token.startsWith("$")) {
        renderMath(parent, token.slice(1, -1), false);
      } else if (token.startsWith("~~")) {
        formatted("del", token.slice(2, -2));
      } else if (token.startsWith("***") || token.startsWith("___")) {
        const strong = node("strong");
        const em = node("em");
        inline(em, token.slice(3, -3), references, depth + 2);
        strong.appendChild(em);
        parent.appendChild(strong);
      } else if (token.startsWith("**") || token.startsWith("__")) {
        formatted("strong", token.slice(2, -2));
      } else if (token.startsWith("*") || token.startsWith("_")) {
        formatted("em", token.slice(1, -1));
      } else if (token.startsWith("[")) {
        const split = token.indexOf("](");
        appendLink(parent, token.slice(1, split), token.slice(split + 2, -1));
      } else if (incompleteEnd && match.index + token.length === text.length) {
        // A display-limit cut can change a bare URL's destination. Keep the
        // received prefix visible without creating a link to a different URL.
        parent.appendChild(document.createTextNode(token));
      } else {
        appendBareLink(parent, token);
      }
      last = match.index + token.length;
    }
    if (last < text.length) parent.appendChild(document.createTextNode(text.slice(last)));
  }

  function paragraph(host, lines, references = [], incompleteEnd = false) {
    const p = node("p");
    lines.forEach((line, index) => {
      if (index) p.appendChild(node("br"));
      inline(p, line, references, 0, incompleteEnd && index === lines.length - 1);
    });
    host.appendChild(p);
  }

  function tableCells(line) {
    const source = line.trim();
    const cells = [""];
    for (let index = 0; index < source.length; index += 1) {
      const char = source[index];
      if (char === "\\" && (source[index + 1] === "|" || source[index + 1] === "\\")) {
        const next = source[++index];
        cells[cells.length - 1] += next === "|" ? next : char + next;
      } else if (char === "|") {
        cells.push("");
      } else {
        cells[cells.length - 1] += char;
      }
    }
    if (source.startsWith("|")) cells.shift();
    if (source.endsWith("|") && cells[cells.length - 1] === "") cells.pop();
    return cells.map(cell => cell.trim());
  }

  function markdownTableLayout(header, delimiter) {
    if (!delimiter || !header.includes("|") || !/^\s*\|?\s*:?-{3,}/.test(delimiter)) return null;
    const headers = tableCells(header);
    const markers = tableCells(delimiter);
    if (!headers.length || headers.length !== markers.length ||
        markers.some(marker => !/^:?-{3,}:?$/.test(marker))) return null;
    const alignment = markers.map(marker => marker.endsWith(":")
      ? (marker.startsWith(":") ? "center" : "right")
      : (marker.startsWith(":") ? "left" : ""));
    return {headers, alignment};
  }

  // A failed-request Worker checkpoint is not a verified native snapshot.
  // Format only a bounded, unambiguous table of literal text cells. Never
  // invoke the ordinary inline/link/media renderer or infer missing cells.
  function renderInertTablePreview(host, text) {
    if (!host || typeof text !== "string" || text.length > 4096) return false;
    const lines = text.trim().split(/\r?\n/);
    if (lines.length < 3 || lines.length > 34 || lines.some(line => !line.trim())) return false;
    // A trailing escaped pipe is cell text, not an explicit row boundary.
    // In an interrupted preview, leave ambiguous rows as the raw text.
    const closedRow = line => {
      if (!line.endsWith("|")) return false;
      let escapes = 0;
      for (let i = line.length - 2; i >= 0 && line[i] === "\\"; i -= 1) escapes += 1;
      return escapes % 2 === 0;
    };
    const header = lines[0].trim(), delimiter = lines[1].trim();
    if (!closedRow(header) || !closedRow(delimiter) ||
        atxHeading(header) || blockquoteContent(header) !== null ||
        listMarker(header) || codeFence(header)) return false;
    const layout = markdownTableLayout(header, delimiter);
    if (!layout || layout.headers.length < 2 || layout.headers.length > 12) return false;
    const {headers, alignment} = layout;
    const rows = [];
    for (const line of lines.slice(2)) {
      const row = line.trim();
      if (!row.startsWith("|") || !closedRow(row)) return false;
      const cells = tableCells(line);
      if (cells.length !== headers.length) return false;
      rows.push(cells);
    }
    const table = node("table");
    const thead = node("thead"), headerRow = node("tr");
    headers.forEach((value,index) => {
      const th = node("th","",value);
      th.setAttribute("scope","col");
      if (alignment[index]) th.style.textAlign = alignment[index];
      headerRow.appendChild(th);
    });
    thead.appendChild(headerRow);
    table.appendChild(thead);
    const tbody = node("tbody");
    for (const values of rows) {
      const tr = node("tr");
      values.forEach((value,index) => {
        const td = node("td","",value);
        if (alignment[index]) td.style.textAlign = alignment[index];
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    host.appendChild(table);
    return true;
  }

  function normalizeCodeLanguageLabel(value) {
    const raw = String(value || "").trim().toLowerCase().replace(/^language-/, "");
    const aliases = {
      py:"python",python3:"python",js:"javascript",mjs:"javascript",cjs:"javascript",
      ts:"typescript",tsx:"tsx",jsx:"jsx",sh:"shell",bash:"shell",zsh:"shell",
      txt:"plain",text:"plain",plaintext:"plain","plain text":"plain",
      yml:"yaml",htm:"html",xhtml:"html","c++":"cpp",cs:"csharp",
      "c#":"csharp",rs:"rust",rb:"ruby",kt:"kotlin",ps1:"powershell",
      gql:"graphql",proto:"protobuf",patch:"diff",docker:"dockerfile",
    };
    const normalized = aliases[raw] || raw;
    return ["python","javascript","typescript","tsx","jsx","shell","sql","json","yaml",
      "toml","html","xml","css","diff","go","rust","java","csharp","c","cpp","php","ruby",
      "kotlin","swift","powershell","dockerfile","graphql","protobuf","ini","plain"].includes(normalized)
      ? normalized : "";
  }

  function displayCodeLanguage(value) {
    const language = normalizeCodeLanguageLabel(value) || String(value || "").trim().slice(0,40);
    const labels = {
      python:"Python","javascript":"JavaScript",typescript:"TypeScript",tsx:"TSX",jsx:"JSX",
      shell:"Shell",sql:"SQL",json:"JSON",yaml:"YAML",toml:"TOML",html:"HTML",xml:"XML",
      css:"CSS",diff:"Diff",go:"Go",rust:"Rust",java:"Java",csharp:"C#",c:"C",cpp:"C++",
      php:"PHP",ruby:"Ruby",kotlin:"Kotlin",swift:"Swift",powershell:"PowerShell",
      dockerfile:"Dockerfile",graphql:"GraphQL",protobuf:"Protocol Buffers",ini:"INI",plain:"Plain text",
    };
    return labels[language] || language || "code";
  }

  function genericCodeLanguage(value) {
    const raw = String(value || "").trim();
    return !raw || /^(?:code|unknown)$/i.test(raw);
  }

  function codeFence(line) {
    const source = String(line || "").trim();
    const match = source.match(/^(`{3,})([^`]*)$/) || source.match(/^(~{3,})([^~]*)$/);
    return match ? {marker: match[1][0], width: match[1].length, language: match[2].trim()} : null;
  }

  function readFencedCode(lines, index, marker, width, lastLineComplete = true) {
    const code = [];
    while (index < lines.length) {
      const fence = codeFence(lines[index]);
      // A shorter fence, or a delimiter followed by text, is literal code.
      if (fence && fence.marker === marker && fence.width >= width && !fence.language &&
          (index < lines.length - 1 || lastLineComplete)) return {code, next:index + 1, closed:true};
      code.push(lines[index++]);
    }
    return {code, next:index, closed:false};
  }

  function codeLanguageLabelAhead(lines, index) {
    const language = normalizeCodeLanguageLabel(lines[index]);
    if (!language) return null;
    let fenceIndex = index + 1;
    if (fenceIndex < lines.length && !lines[fenceIndex].trim()) fenceIndex += 1;
    const fence = codeFence(lines[fenceIndex]);
    if (!fence || !genericCodeLanguage(fence.language)) return null;
    return {language, fenceIndex, marker:fence.marker, width:fence.width};
  }

  function codeBlock(host, language, lines, truncated = false) {
    const wrapper = node("div", "code-block");
    const toolbar = node("div", "code-toolbar");
    toolbar.appendChild(node("span", "code-language", displayCodeLanguage(language)));
    const actions = node("div", "code-actions");
    const pre = node("pre", "code-pre");
    const value = lines.join("\n");
    pre.appendChild(node("code", "", value));
    const wrap = node("button", "code-wrap-toggle", "自动换行");
    wrap.type = "button";
    wrap.setAttribute("aria-pressed", "false");
    wrap.addEventListener("click", () => {
      const enabled = String(pre.className || "").split(/\s+/).includes("code-wrap");
      pre.className = enabled ? "code-pre" : "code-pre code-wrap";
      wrap.textContent = enabled ? "自动换行" : "取消换行";
      wrap.setAttribute("aria-pressed", String(!enabled));
    });
    const copy = node("button", "code-copy", truncated ? "复制已显示代码" : "复制代码");
    copy.type = "button";
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(value);
        copy.textContent = truncated ? "已复制显示部分" : "已复制";
      } catch {
        copy.textContent = "复制失败";
      }
    });
    actions.append(wrap, copy);
    toolbar.appendChild(actions);
    wrapper.append(toolbar, pre);
    if (truncated) {
      wrapper.appendChild(node("p", "render-truncated", "[代码过长，仅显示和复制部分内容]"));
    }
    host.appendChild(wrapper);
  }

  function boundedPreview(raw, limit = MAX_TEXT) {
    const truncated = raw.length > limit;
    let shown = raw.slice(0, limit);
    // Do not leave half a surrogate pair at the display/copy boundary.
    if (truncated && /[\uD800-\uDBFF]$/.test(shown) &&
        /[\uDC00-\uDFFF]/.test(raw[limit])) shown = shown.slice(0, -1);
    return {shown, truncated};
  }

  function renderBoundedRichCode(host, language, source) {
    const {shown, truncated} = boundedPreview(String(source || ""));
    codeBlock(host, language, shown.split("\n"), truncated);
  }

  function listMarker(line) {
    const match = String(line || "").match(/^([ \t]*)(?:([-*+] )|(\d+[.)] ))(.*)$/);
    if (!match) return null;
    return {
      indent:match[1].replace(/\t/g,"  ").length,
      contentIndent:match[1].replace(/\t/g,"  ").length + (match[2] || match[3]).length,
      ordered:Boolean(match[3]),
      markerStyle:(match[2] || match[3]).trim().slice(-1),
      start:match[3] ? parseInt(match[3],10) : 1,
      text:match[4],
    };
  }

  function appendListItem(item, text, references, incompleteEnd = false) {
    const task = String(text || "").match(/^\[([ xX])\]\s+(.*)$/);
    if (task) {
      const checkbox = node("input","task-checkbox");
      checkbox.type = "checkbox";
      checkbox.checked = task[1].toLowerCase() === "x";
      checkbox.disabled = true;
      checkbox.setAttribute("aria-label",checkbox.checked ? "已完成" : "未完成");
      item.appendChild(checkbox);
      inline(item,task[2],references,0,incompleteEnd);
      return;
    }
    inline(item,text,references,0,incompleteEnd);
  }

  function stripListIndent(line, width) {
    let index = 0, removed = 0;
    while (index < line.length && (line[index] === " " || line[index] === "\t")) {
      const step = line[index] === "\t" ? 2 : 1;
      if (removed + step > width) break;
      removed += step;
      index++;
    }
    return line.slice(index);
  }

  function readListFencedCode(lines, index, fence, contentIndent, fenceIndent, lastLineComplete) {
    const code = [];
    while (index < lines.length) {
      const line = String(lines[index]);
      const indent = (line.match(/^[ \t]*/) || [""])[0].replace(/\t/g, "  ").length;
      // Do not consume the next list item or an outer block.
      if (line.trim() && indent < contentIndent) break;
      const value = stripListIndent(line, fenceIndent);
      const closer = codeFence(value);
      if (closer && closer.marker === fence.marker && closer.width >= fence.width &&
          !closer.language && (index < lines.length - 1 || lastLineComplete)) {
        return {code, next:index + 1, closed:true};
      }
      code.push(value);
      index++;
    }
    return {code, next:index, closed:false};
  }

  function renderList(host, lines, start, references, truncated = false, lastLineComplete = true) {
    const first = listMarker(lines[start]);
    if (!first) return start;
    const list = node(first.ordered ? "ol" : "ul");
    if (first.ordered && first.start !== 1) list.start = first.start;
    let index = start;
    let lastItem = null;
    let lastContentIndent = first.contentIndent;
    let currentParagraph = null;
    let blankBeforeContinuation = false;
    while (index < lines.length) {
      const line = lines[index];
      const marker = listMarker(line);
      if (marker) {
        if (marker.indent < first.indent) break;
        if (marker.indent > first.indent) {
          if (!lastItem) break;
          const next = renderList(lastItem,lines,index,references,truncated,lastLineComplete);
          if (next <= index) break;
          index = next;
          currentParagraph = null;
          blankBeforeContinuation = false;
          continue;
        }
        if (marker.ordered !== first.ordered || marker.markerStyle !== first.markerStyle) break;
        const item = node("li");
        list.appendChild(item);
        lastItem = item;
        lastContentIndent = marker.contentIndent;
        blankBeforeContinuation = false;
        const openingFence = codeFence(marker.text);
        if (openingFence && index === lines.length - 1 && !lastLineComplete) {
          item.appendChild(document.createTextNode(marker.text));
          index++;
          currentParagraph = item;
        } else if (openingFence) {
          // A fence may be the first block of a list item, on the marker line.
          const {code, next, closed} = readListFencedCode(lines,index + 1,openingFence,
            lastContentIndent,lastContentIndent,lastLineComplete);
          codeBlock(item,openingFence.language,code,truncated && next === lines.length && !closed);
          index = next;
          currentParagraph = null;
        } else {
          appendListItem(item,marker.text,references,index === lines.length - 1 && !lastLineComplete);
          currentParagraph = item;
          index++;
        }
        continue;
      }

      if (!line.trim()) {
        let nextIndex = index + 1;
        while (nextIndex < lines.length && !lines[nextIndex].trim()) nextIndex++;
        if (nextIndex >= lines.length || !lastItem) break;
        const nextMarker = listMarker(lines[nextIndex]);
        const nextIndent = (String(lines[nextIndex]).match(/^[ \t]*/) || [""])[0].replace(/\t/g,"  ").length;
        if (nextMarker && nextMarker.indent === first.indent &&
            nextMarker.ordered === first.ordered && nextMarker.markerStyle === first.markerStyle) {
          // Blank lines between compatible siblings do not restart numbering.
          index = nextIndex;
          continue;
        }
        if ((nextMarker && nextMarker.indent > first.indent) ||
            (!nextMarker && nextIndent > first.indent)) {
          blankBeforeContinuation = true;
          index = nextIndex;
          continue;
        }
        break;
      }

      const indent = (String(line).match(/^[ \t]*/) || [""])[0].replace(/\t/g,"  ").length;
      if (!lastItem || indent <= first.indent) break;
      const continuation = line.slice((String(line).match(/^[ \t]*/) || [""])[0].length);
      const fence = indent >= lastContentIndent ? codeFence(continuation) : null;
      if (fence && index === lines.length - 1 && !lastLineComplete) {
        lastItem.appendChild(node("p", "", continuation));
        index++;
        break;
      }
      if (fence) {
        const {code, next, closed} = readListFencedCode(lines,index + 1,fence,lastContentIndent,indent,lastLineComplete);
        codeBlock(lastItem,fence.language,code,truncated && next === lines.length && !closed);
        index = next;
        currentParagraph = null;
        blankBeforeContinuation = false;
        continue;
      }
      if (blankBeforeContinuation || !currentParagraph) {
        currentParagraph = node("p");
        inline(currentParagraph,continuation,references,0,index === lines.length - 1 && !lastLineComplete);
        lastItem.appendChild(currentParagraph);
      } else {
        currentParagraph.appendChild(document.createTextNode(" "));
        inline(currentParagraph,continuation,references,0,index === lines.length - 1 && !lastLineComplete);
      }
      blankBeforeContinuation = false;
      index++;
    }
    host.appendChild(list);
    return index;
  }

  function blockquoteContent(line) {
    const match = String(line).match(/^ {0,3}>[ \t]?(.*)$/);
    return match ? match[1] : null;
  }

  function renderBlockquote(host, lines, start, references, truncated, lastLineComplete, quoteDepth) {
    const quote = node("blockquote");
    let index = start;
    const inner = [];
    while (index < lines.length) {
      const content = blockquoteContent(lines[index]);
      if (content === null) break;
      inner.push(content);
      index++;
    }
    // A quote has its own block structure. Strip one marker only, keeping
    // nested markers, fenced literal text and blank quoted lines intact.
    const endsAtCut = truncated && index === lines.length;
    renderMarkdownLines(quote, inner, references, endsAtCut, !endsAtCut || lastLineComplete, quoteDepth + 1);
    host.appendChild(quote);
    return index;
  }

  function renderMarkdown(host, source, sourceReferences = []) {
    const references = normalizeCitationReferences(sourceReferences);
    const input = String(source || "");
    const {shown, truncated} = boundedPreview(input);
    const lines = shown.replace(/\r\n/g, "\n").split("\n");
    // A cut in the middle of a line cannot prove a closing fence.
    const lastLineComplete = !truncated || /[\r\n]$/.test(shown) ||
      /^[\r\n]/.test(input.slice(shown.length, shown.length + 1));
    renderMarkdownLines(host, lines, references, truncated, lastLineComplete, 0);
    if (truncated) {
      host.appendChild(node("p", "render-truncated", "[内容过长，已截断]"));
    }
  }

  function atxHeading(line) {
    const match = String(line).match(/^ {0,3}(#{1,6})(?:[ \t]+(.*))?$/);
    if (!match) return null;
    const raw = match[2] || "";
    const value = /^#+[ \t]*$/.test(raw) ? "" : raw.replace(/[ \t]+#+[ \t]*$/, "").trim();
    return {level:match[1].length, value};
  }

  function setextLevel(line) {
    const match = String(line).match(/^ {0,3}(=+|-+)[ \t]*$/);
    return match ? (match[1][0] === "=" ? 1 : 2) : 0;
  }

  function thematicBreak(line) {
    return /^\s*(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$/.test(line);
  }

  function renderMarkdownLines(host, lines, references, truncated, lastLineComplete, quoteDepth) {
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }
      const promotedLanguage = codeLanguageLabelAhead(lines, i);
      if (promotedLanguage && promotedLanguage.fenceIndex === lines.length - 1 && !lastLineComplete) {
        // The incomplete opening line does not prove a code block or its
        // language. Preserve every received marker, without an empty toolbar.
        const raw = node("p");
        lines.slice(i).forEach((value, index) => {
          if (index) raw.appendChild(node("br"));
          raw.appendChild(document.createTextNode(value));
        });
        host.appendChild(raw);
        break;
      }
      if (promotedLanguage) {
        const {code, next, closed} = readFencedCode(lines, promotedLanguage.fenceIndex + 1, promotedLanguage.marker, promotedLanguage.width, lastLineComplete);
        i = next;
        codeBlock(host, promotedLanguage.language, code, truncated && !closed);
        continue;
      }
      const fence = codeFence(line);
      if (fence && i === lines.length - 1 && !lastLineComplete) {
        host.appendChild(node("p", "", line));
        break;
      }
      if (fence) {
        const {code, next, closed} = readFencedCode(lines, i + 1, fence.marker, fence.width, lastLineComplete);
        i = next;
        codeBlock(host, fence.language, code, truncated && !closed);
        continue;
      }
      const trimmed = line.trim();
      const displayInline = trimmed.match(/^\$\$([\s\S]+)\$\$$/)
        || trimmed.match(/^\\\[([\s\S]+)\\\]$/);
      if (trimmed === "$$" || trimmed === "\\[" || displayInline) {
        if (displayInline) {
          // A display-limit cut inside this line cannot prove a closing delimiter.
          if (i === lines.length - 1 && !lastLineComplete) {
            host.appendChild(node("p", "", line));
            break;
          }
          renderMath(host, displayInline[1], true);
          i++;
          continue;
        }
        const close = trimmed === "$$" ? "$$" : "\\]";
        let end = i + 1;
        while (end < lines.length && lines[end].trim() !== close) end++;
        if (end >= lines.length) {
          paragraph(host, lines.slice(i), references, !lastLineComplete);
          break;
        }
        if (end === lines.length - 1 && !lastLineComplete) {
          // Preserve the received literal fragment, including delimiter markers,
          // instead of rendering an apparently complete display equation.
          const raw = node("p");
          lines.slice(i, end + 1).forEach((value, index) => {
            if (index) raw.appendChild(node("br"));
            raw.appendChild(document.createTextNode(value));
          });
          host.appendChild(raw);
          break;
        }
        const math = lines.slice(i + 1, end);
        i = end + 1;
        renderMath(host, math.join("\n"), true);
        continue;
      }
      const heading = atxHeading(line);
      if (heading) {
        const h = node("h" + heading.level);
        inline(h, heading.value, references, 0, i === lines.length - 1 && !lastLineComplete);
        host.appendChild(h);
        i++;
        continue;
      }
      if (thematicBreak(line) && (i < lines.length - 1 || lastLineComplete)) {
        host.appendChild(node("hr"));
        i++;
        continue;
      }
      if (quoteDepth < 8 && blockquoteContent(line) !== null) {
        i = renderBlockquote(host,lines,i,references,truncated,lastLineComplete,quoteDepth);
        continue;
      }
      if (listMarker(line)) {
        i = renderList(host,lines,i,references,truncated,lastLineComplete);
        continue;
      }
      // A cutoff inside the delimiter cannot establish a table layout.
      const tableLayout = (i + 1 < lines.length - 1 || lastLineComplete)
        ? markdownTableLayout(line, lines[i + 1]) : null;
      if (tableLayout) {
        const {headers, alignment} = tableLayout;
        i += 2;
        const table = node("table");
        const thead = node("thead");
        const headerRow = node("tr");
        headers.forEach((value, index) => {
          const th = node("th");
          th.setAttribute("scope", "col");
          if (alignment[index]) th.style.textAlign = alignment[index];
          inline(th, value, references);
          headerRow.appendChild(th);
        });
        thead.appendChild(headerRow);
        table.appendChild(thead);
        const tbody = node("tbody");
        let partialRow = null;
        while (i < lines.length && lines[i].trim() && lines[i].includes("|") &&
            !atxHeading(lines[i]) &&
            blockquoteContent(lines[i]) === null &&
            !listMarker(lines[i]) && !codeFence(lines[i]) &&
            !/^\$\$[\s\S]+\$\$/.test(lines[i].trim()) &&
            !/^\\\[[\s\S]+\\\]$/.test(lines[i].trim())) {
          // Do not pad a row cut by the display limit with apparent empty cells.
          // Preserve the received fragment as literal text instead.
          if (i === lines.length - 1 && !lastLineComplete) {
            partialRow = lines[i++];
            break;
          }
          const values = tableCells(lines[i++]);
          const tr = node("tr");
          headers.forEach((_, index) => {
            const cell = node("td");
            if (alignment[index]) cell.style.textAlign = alignment[index];
            inline(cell, values[index] || "", references);
            tr.appendChild(cell);
          });
          tbody.appendChild(tr);
        }
        table.appendChild(tbody);
        host.appendChild(table);
        if (partialRow !== null) host.appendChild(node("p", "", partialRow));
        continue;
      }
      const body = [];
      let underline = 0;
      while (i < lines.length && lines[i].trim()) {
        if (body.length && (i < lines.length - 1 || lastLineComplete) && setextLevel(lines[i])) {
          underline = setextLevel(lines[i++]);
          break;
        }
        if (body.length && (codeFence(lines[i]) ||
            lines[i].trim() === "$$" || lines[i].trim() === "\\[" ||
            /^\$\$[\s\S]+\$\$$/.test(lines[i].trim()) ||
            /^\\\[[\s\S]+\\\]$/.test(lines[i].trim()) ||
            atxHeading(lines[i]) ||
            (quoteDepth < 8 && blockquoteContent(lines[i]) !== null) || listMarker(lines[i]) ||
            (lines[i].includes("|") && i + 1 < lines.length &&
             /^\s*\|?\s*:?-{3,}/.test(lines[i + 1])) ||
            (thematicBreak(lines[i]) && (i < lines.length - 1 || lastLineComplete)))) break;
        body.push(lines[i++]);
      }
      if (body.length && underline) {
        const h = node("h" + underline);
        inline(h, body.map(value => value.trim()).join(" "), references);
        host.appendChild(h);
      } else if (body.length) paragraph(host, body, references, i === lines.length && !lastLineComplete);
      else i++;
    }
  }

  function renderRichBlocks(host, blocks, sourceReferences = []) {
    const references = normalizeCitationReferences(sourceReferences);
    // Only display evidence supplied by an authorized API; this method does
    // not fetch external media, execute tools or claim any request is final.
    if (!Array.isArray(blocks)) return;
    const parts = blocks.slice(0, MAX_BLOCKS);
    for (let index = 0; index < parts.length; index += 1) {
      const part = parts[index];
      if (!part || typeof part !== "object") continue;
      const type = String(part.type || "");
      if (type === "text") {
        // A standalone language line adjacent to an unlabelled rich code block
        // belongs in that block's toolbar, not in the surrounding prose.
        const language = normalizeCodeLanguageLabel(part.text);
        const next = parts[index + 1];
        if (language && next && next.type === "code" && genericCodeLanguage(next.language)) {
          renderBoundedRichCode(host, language, next.text);
          index += 1;
          continue;
        }
        renderMarkdown(host, part.text, sourceReferences);
      } else if (type === "code") {
        renderBoundedRichCode(host, String(part.language || "code"), part.text);
      } else if (type === "math") {
        renderMath(host, String(part.tex || ""), true);
      } else if (type === "citation") {
        const div = node("div", "rich-citation");
        const referenceId = String(
          part.id || part.citation_id || part.reference_id || part.ref_id || "",
        ).trim();
        const candidateUrl = safeCitationUrl(part.url);
        const hasUrl = part.url !== undefined && part.url !== null && part.url !== "";
        // A supplied ID and URL must identify the same verified reference.
        // Do not silently select one of two conflicting sources.
        const candidates = references.filter(item => referenceId
          ? item.id === referenceId || item.ids?.includes(referenceId)
          : Boolean(candidateUrl && item.url === candidateUrl)
        );
        const verified = candidates.length === 1 &&
          (!hasUrl || (candidateUrl && candidates[0].url === candidateUrl)) ? candidates[0] : null;
        if (verified) {
          appendCitationMarker(
            div,
            CITE_OPEN + (referenceId || verified.id) + CITE_CLOSE,
            references,
          );
        } else {
          div.appendChild(node("span", "", "引用链接（未验证）："));
          appendLink(div, String(part.title || part.url || "查看来源").slice(0, 240), part.url);
        }
        host.appendChild(div);
      } else if (type === "file") {
        const fileId = String(part.file_id || "");
        if (/^file_[A-Za-z0-9_-]{8,100}$/.test(fileId)) {
          // The endpoint independently verifies the session and FileStore owner;
          // the renderer never trusts a client-provided path or remote URL.
          const card = node("div", "rich-file-card");
          const link = node("a", "rich-file-download",
            String(part.filename || "下载附件").slice(0, 180));
          link.href = "/api/user/chat/files/" + encodeURIComponent(fileId) + "/download";
          link.rel = "noopener noreferrer";
          link.referrerPolicy = "no-referrer";
          card.appendChild(link);
          host.appendChild(card);
        } else {
          host.appendChild(node("div", "rich-attachment-fallback", "文件附件：缺少有效文件引用"));
        }
      } else if (type === "image") {
        const fileId = String(part.file_id || "");
        if (/^file_[A-Za-z0-9_-]{8,100}$/.test(fileId)) {
          // W-01's endpoint rechecks the session, owner key and raster MIME
          // allowlist. Never accept a remote/data URL from the rich block.
          const image = node("img", "rich-image-preview");
          image.src = "/api/user/files/" + encodeURIComponent(fileId) + "/content";
          image.alt = String(part.alt || "图片附件").slice(0, 200);
          image.loading = "lazy";
          image.decoding = "async";
          image.referrerPolicy = "no-referrer";
          host.appendChild(image);
        } else {
          host.appendChild(node("div", "rich-attachment-fallback", "图片附件：缺少有效文件引用"));
        }
      } else if (type === "tool") {
        const states = new Set(["pending", "running", "completed", "failed"]);
        const state = states.has(part.status) ? part.status : "unknown";
        host.appendChild(node("div", "rich-tool-status", "工具状态：" + state));
      } else {
        host.appendChild(node("div", "rich-unsupported", "此内容暂不支持安全预览"));
      }
    }
    if (blocks.length > MAX_BLOCKS) {
      host.appendChild(node("div", "render-truncated", "[内容块过多，已截断]"));
    }
  }

  Object.defineProperty(window, "Chat2APISafeRenderer", {
    value: Object.freeze({renderMarkdown, renderRichBlocks, renderInertTablePreview}),
    writable: false, configurable: false,
  });
})();
