/* Mode 1 native-content renderer. */
(() => {
  "use strict";
  let sourceChipPopoverSequence = 0;
  let sourceChipPopoverDismissalBound = false;
  const activeSourceChipPopovers = new Map();
  const sourceChipPopoverPortals = new Map();
  const nativeDialogPortals = new Map();
  const nativeRenderGenerations = new WeakMap();
  let hideActiveReferencePreview = null;

  function isCurrentNativeRender(context) {
    return nativeRenderGenerations.get(context.host)===context.generation &&
      (!context.hostWasConnected || context.host.isConnected!==false) &&
      (!context.dialogScope || (context.dialogScope.open &&
        ownsNativeDialogPortal(context.dialogScope.element.parentElement)));
  }

  function ownsNativeDialogPortal(overlay,entry=nativeDialogPortals.get(overlay)) {
    return Boolean(entry && overlay?.isConnected!==false && entry.host?.isConnected!==false &&
      entry.host?.contains?.(entry.placeholder));
  }

  function requestNativeDialogClose(overlay) {
    const entry=nativeDialogPortals.get(overlay);
    const trigger=entry?.trigger;
    // The local ACK can mark the disclosure closed before the new snapshot
    // removes this overlay. A second dismissal must not toggle it back open.
    if(!entry?.open || !ownsNativeDialogPortal(overlay,entry) ||
      !trigger || !entry.host?.contains?.(trigger) || trigger.disabled ||
      trigger.getAttribute?.("aria-busy")==="true" ||
      trigger.getAttribute?.("aria-expanded")!=="true")return;
    trigger.click?.();
    trigger.focus?.();
  }

  function clearNativeDialogPortalsForHost(host) {
    const previouslyOpenSourceIds=new Set();
    for(const [overlay,entry] of [...nativeDialogPortals]) {
      if(entry?.host!==host)continue;
      if(entry.open && entry.sourceId && ownsNativeDialogPortal(overlay,entry))previouslyOpenSourceIds.add(entry.sourceId);
      overlay.remove?.();
      nativeDialogPortals.delete(overlay);
    }
    stopNativeDialogPortalObserverIfIdle();
    return previouslyOpenSourceIds;
  }

  function pruneNativeDialogPortals() {
    for(const [overlay,entry] of [...nativeDialogPortals]) {
      if(!ownsNativeDialogPortal(overlay,entry)) {
        overlay?.remove?.();
        nativeDialogPortals.delete(overlay);
      }
    }
    stopNativeDialogPortalObserverIfIdle();
  }
  let nativeDialogPortalObserver=null;
  function stopNativeDialogPortalObserverIfIdle() {
    if(nativeDialogPortals.size || !nativeDialogPortalObserver)return;
    nativeDialogPortalObserver.disconnect();
    nativeDialogPortalObserver=null;
  }
  function ensureNativeDialogPortalObserver() {
    if(nativeDialogPortalObserver || typeof MutationObserver!=="function" || !document.body)return;
    nativeDialogPortalObserver=new MutationObserver(()=>pruneNativeDialogPortals());
    nativeDialogPortalObserver.observe(document.body,{childList:true,subtree:true});
  }
  function nativeDialogFocusableElements(root) {
    const focusable=[];
    // Preserve DOM order so initial focus and Tab wrap follow nested actions.
    const pending=Array.from(root?.childNodes || []).reverse();
    while(pending.length) {
      const node=pending.pop();
      if(!node || typeof node!=="object")continue;
      const tag=String(node.tagName||"").toLowerCase();
      const hidden=node.hidden===true || node.getAttribute?.("aria-hidden")==="true" ||
        Boolean(node.closest?.("[hidden],[inert],[aria-hidden='true']"));
      const inert=node.inert===true || node.getAttribute?.("inert")!==null && node.getAttribute?.("inert")!==undefined;
      const disabled=node.disabled===true || node.matches?.(":disabled")===true ||
        node.getAttribute?.("aria-disabled")==="true";
      const href=node.getAttribute?.("href");
      const tabIndex=node.getAttribute?.("tabindex");
      const nativeFocusable=["button","input","select","textarea"].includes(tag) ||
        tag==="a" && href!==null;
      const numericTabIndex=tabIndex===null || tabIndex===undefined ? null : Number(tabIndex);
      const negativeTabIndex=numericTabIndex!==null && Number.isFinite(numericTabIndex) && numericTabIndex<0;
      const tabFocusable=numericTabIndex!==null && Number.isFinite(numericTabIndex) && numericTabIndex>=0;
      let styleHidden=false;
      try {
        const style=typeof getComputedStyle==="function" ? getComputedStyle(node) : node.style;
        styleHidden=style?.display==="none" || style?.visibility==="hidden" || style?.visibility==="collapse";
      } catch(_) {}
      if(!hidden && !inert && !styleHidden && !disabled && !negativeTabIndex &&
          node.isConnected!==false && (nativeFocusable || tabFocusable))
        focusable.push(node);
      if(hidden || inert || styleHidden || disabled)continue;
      pending.push(...Array.from(node.childNodes || []).filter(child=>child && typeof child==="object").reverse());
    }
    return focusable;
  }

  function nativeDialogFocusKey(node) {
    const label=String(node?.getAttribute?.("aria-label") || node?.textContent || "").trim();
    if(!label)return null;
    return JSON.stringify([node.tagName,node.type || "",node.getAttribute?.("role") || "",
      node.getAttribute?.("href") || "",label]);
  }

  function captureNativeDialogFocus(host) {
    const previousFocusBySource=new Map();
    const focused=document.activeElement;
    for(const [overlay,entry] of nativeDialogPortals) {
      if(entry?.host!==host || !entry.open || !entry.sourceId || !ownsNativeDialogPortal(overlay,entry))continue;
      const hadFocus=Boolean(overlay.contains?.(focused));
      const key=hadFocus?nativeDialogFocusKey(focused):null;
      const matching=key?nativeDialogFocusableElements(overlay).filter(node=>nativeDialogFocusKey(node)===key):[];
      previousFocusBySource.set(entry.sourceId,{hadFocus,key:matching.length===1 && matching[0]===focused?key:null});
    }
    return previousFocusBySource;
  }

  function ensureSourceChipPopoverDismissal() {
    if (sourceChipPopoverDismissalBound || typeof document.addEventListener !== "function") return;
    sourceChipPopoverDismissalBound = true;
    document.addEventListener("pointerdown", event => {
      const target = event?.target || null;
      if (!target) return;
      pruneSourceChipPopovers();
      for (const [wrapper, entry] of [...activeSourceChipPopovers]) {
        if (wrapper.contains(target) || entry?.portal?.contains?.(target)) continue;
        entry?.close?.();
      }
    }, true);
  }
  let sourceChipPortalObserver=null;
  function ensureSourceChipPortalObserver() {
    if(sourceChipPortalObserver || typeof MutationObserver!=="function" || !document.body)return;
    sourceChipPortalObserver=new MutationObserver(()=>pruneSourceChipPopovers());
    sourceChipPortalObserver.observe(document.body,{childList:true,subtree:true});
  }
  function pruneSourceChipPopovers() {
    for (const [wrapper, portal] of [...sourceChipPopoverPortals]) {
      if (wrapper.isConnected === false || portal.isConnected === false) {
        activeSourceChipPopovers.get(wrapper)?.close?.();
        portal?.remove?.();
        activeSourceChipPopovers.delete(wrapper);
        sourceChipPopoverPortals.delete(wrapper);
      }
    }
    if(!sourceChipPopoverPortals.size && sourceChipPortalObserver){
      sourceChipPortalObserver.disconnect();
      sourceChipPortalObserver=null;
    }
  }
  const HTML_TAGS = new Set(["div","p","span","strong","em","del","s","h1","h2","h3","h4","h5","h6","ul","ol","li","blockquote","pre","code","table","caption","thead","tbody","tr","td","th","figure","figcaption","img","hr","br","a","details","summary","input","select","option","button","label","fieldset","legend"]);
  const MATH_TAGS = new Set(["math","semantics","mrow","mi","mo","mn","msub","mfrac","mtext","annotation","mover","munder","munderover","msup","msubsup","msqrt","mroot","mspace","mstyle","mtable","mtr","mtd","mmultiscripts","mphantom","menclose","mpadded","merror","ms","mfenced","mprescripts","none","mstack","mlongdiv","msgroup","msrow","mscarries","mscarry","msline"]);
  const MATH_GLOBAL_ATTRS = new Set(["mathvariant","mathsize","mathcolor","mathbackground","displaystyle","scriptlevel","dir"]);
  const MATH_ATTRS_BY_TAG = {
    math:["display"],
    mo:["stretchy","fence","separator","symmetric","largeop","movablelimits","accent","form","lspace","rspace","minsize","maxsize"],
    mfrac:["linethickness","numalign","denomalign","bevelled"],
    msub:["subscriptshift"],msup:["superscriptshift"],msubsup:["subscriptshift","superscriptshift"],
    munder:["accentunder"],mover:["accent"],munderover:["accent","accentunder"],
    mspace:["width","height","depth"],mfenced:["open","close","separators"],menclose:["notation"],
    mtable:["align","rowalign","columnalign","rowspacing","columnspacing","frame","framespacing","equalrows","equalcolumns","side","minlabelspacing","columnwidth"],
    mtr:["rowalign","columnalign","groupalign"],mtd:["rowalign","columnalign","groupalign","rowspan","columnspan"],
    mpadded:["width","height","depth","lspace","voffset"],annotation:["encoding"]
  };
  const MATH_BOOLEAN_ATTRS = new Set(["displaystyle","stretchy","fence","separator","symmetric","largeop","movablelimits","accent","accentunder","bevelled","equalrows","equalcolumns"]);
  const MATH_ENUMS = {
    mathvariant:["normal","bold","italic","bold-italic","double-struck","bold-fraktur","script","bold-script","fraktur","sans-serif","bold-sans-serif","sans-serif-italic","sans-serif-bold-italic","monospace","initial","tailed","looped","stretched"],
    mathsize:["small","normal","big"],display:["block","inline"],dir:["ltr","rtl"],
    form:["prefix","infix","postfix"],numalign:["left","center","right"],denomalign:["left","center","right"],
    align:["top","bottom","center","baseline","axis","left","right"],
    frame:["none","solid","dashed"],side:["left","right"],
    encoding:["application/x-tex","application/mathml-presentation+xml","application/mathml-content+xml","text/plain"]
  };
  const MATH_LENGTH_ATTRS = new Set(["mathsize","width","height","depth","lspace","rspace","minsize","maxsize","linethickness","subscriptshift","superscriptshift","minlabelspacing","voffset"]);
  const MATH_LENGTH = /^(?:[+-]?(?:\d{1,4}(?:\.\d{1,3})?|\.\d{1,3})(?:em|ex|px|pt|pc|in|cm|mm|%)|0)$/;
  const MATH_SPACE_NAMES = new Set(["veryverythinmathspace","verythinmathspace","thinmathspace","mediummathspace","thickmathspace","verythickmathspace","veryverythickmathspace"]);
  const MATH_ALIGN_VALUES = {
    rowalign:new Set(["top","bottom","center","baseline","axis"]),
    columnalign:new Set(["left","center","right"]),
    groupalign:new Set(["left","center","right","decimalpoint"])
  };
  const MATH_NOTATION = new Set(["longdiv","actuarial","radical","box","roundedbox","circle","left","right","top","bottom","updiagonalstrike","downdiagonalstrike","verticalstrike","horizontalstrike","madruwb"]);
  const MATH_MULTI_LENGTH_ATTRS = new Set(["rowspacing","columnspacing","framespacing","columnwidth"]);
  const SVG_TAGS = new Set(["svg","g","path","line","rect","circle","ellipse","polyline","polygon","text","tspan","title","desc","defs","clippath"]);
  const SAFE_TAGS = new Set([...HTML_TAGS,...MATH_TAGS,...SVG_TAGS]);
  const SVG_ATTRS = new Set(["viewBox","width","height","preserveAspectRatio","x","y","dx","dy","x1","x2","y1","y2","cx","cy","r","rx","ry","d","points","transform","fill","stroke","stroke-width","stroke-linecap","stroke-linejoin","stroke-dasharray","opacity","fill-opacity","stroke-opacity","text-anchor","dominant-baseline","font-size","font-weight","id","clip-path"]);
  const SAFE_STYLES = {
    position:["relative","absolute"],
    display:["block","inline","inline-block","flex","inline-flex","grid","block math","inline math"],
    flexDirection:["row","row-reverse","column","column-reverse"],flexWrap:["wrap","nowrap"],
    justifyContent:["start","center","end","space-between","space-around"],
    alignItems:["start","center","end","stretch","baseline"],objectFit:["contain","cover","fill","none"],
    textAlign:["left","center","right","justify","start","end"],fontWeight:["400","500","600","700"],
    whiteSpace:["normal","nowrap","pre","pre-wrap","pre-line","break-spaces"],
    wordBreak:["normal","break-all","keep-all","break-word"],overflowWrap:["normal","break-word","anywhere"],
    verticalAlign:["baseline","middle","top","bottom","sub","super"],
    textDecorationLine:["none","underline","line-through","overline"],borderStyle:["none","solid","dashed","dotted","double"],
    boxSizing:["border-box","content-box"],borderCollapse:["collapse","separate"],
    alignSelf:["auto","start","center","end","stretch","baseline"],justifySelf:["auto","start","center","end","stretch"],
    alignContent:["normal","start","end","center","stretch","space-between","space-around","space-evenly","baseline"],
    justifyItems:["normal","start","end","center","stretch","baseline","left","right","self-start","self-end"],
    gridAutoFlow:["row","column","dense","row dense","column dense"],
    flexBasis:["auto","content","min-content","max-content"],
    marginLeft:["auto"],marginRight:["auto"],
    colorSource:["authored"],typographySource:["authored"]
  };
  const LENGTH_STYLES = new Set(["gap","rowGap","columnGap","padding","marginTop","marginBottom","marginLeft","marginRight","width","minWidth","maxWidth","height","minHeight","maxHeight","borderRadius","borderWidth","letterSpacing","fontSize","lineHeight","flexBasis"]);
  const INSET_STYLES = new Set(["top","right","bottom","left"]);
  const COLOR_STYLES = new Set(["color","backgroundColor","borderColor"]);
  const LENGTH = /^(?:0|(?:\d{1,4}(?:\.\d{1,6})?)(?:px|rem|%))$/;
  const INSET_LENGTH = /^-?(?:0|(?:\d{1,4}(?:\.\d{1,6})?)(?:px|rem|%))$/;
  const PADDING = /^(?:0|\d{1,4}(?:\.\d{1,6})?(?:px|rem|%))(?:\s+(?:0|\d{1,4}(?:\.\d{1,6})?(?:px|rem|%))){0,3}$/;
  const BORDER_SPACING = /^(?:0|\d{1,4}(?:\.\d{1,6})?(?:px|rem|%))(?:\s+(?:0|\d{1,4}(?:\.\d{1,6})?(?:px|rem|%)))?$/;
  const GRID_COLUMNS = /^(?:\d{1,4}(?:\.\d{1,6})?(?:px|%)|minmax\(\d{1,4}(?:\.\d{1,6})?px,\s*1fr\)|1fr)(?:\s+(?:\d{1,4}(?:\.\d{1,6})?(?:px|%)|minmax\(\d{1,4}(?:\.\d{1,6})?px,\s*1fr\)|1fr)){0,5}$/;
  const ASPECT_RATIO = /^(?:auto(?:\s+\d{1,5}(?:\.\d{1,6})?(?:\s*\/\s*\d{1,5}(?:\.\d{1,6})?)?)?|\d{1,5}(?:\.\d{1,6})?(?:\s*\/\s*\d{1,5}(?:\.\d{1,6})?)?)$/;
  const OBJECT_POSITION = /^(?:(?:left|center|right|top|bottom)|(?:0|\d{1,4}(?:\.\d{1,6})?(?:px|%)))(?:\s+(?:(?:left|center|right|top|bottom)|(?:0|\d{1,4}(?:\.\d{1,6})?(?:px|%)))){0,3}$/i;
  const GRID_LINE = /^(?:auto|span\s+\d{1,4}|\d{1,4})$/;
  const FLEX_FACTOR = /^(?:0|[1-9]\d{0,2}(?:\.\d{1,4})?)$/;
  const ORDER = /^-?\d{1,4}$/;
  const HEX_COLOR = /^#[0-9a-fA-F]{3,8}$/;
  const RGB_COLOR = /^rgba?\([0-9.,\s%]+\)$/;
  const MODERN_COLOR = /^(?:(?:oklab|oklch)\(\s*[-+]?\d*\.?\d+\s+[-+]?\d*\.?\d+\s+[-+]?\d*\.?\d+(?:\s*\/\s*\d*\.?\d+)?\s*\)|color\(srgb\s+\d*\.?\d+\s+\d*\.?\d+\s+\d*\.?\d+(?:\s*\/\s*\d*\.?\d+)?\s*\))$/i;
  const SVG_COLOR = /^(?:none|currentColor|transparent|black|white|red|blue|green|gray|grey|#[\da-f]{3,8}|rgba?\([\d.,\s%]+\))$/i;
  const SVG_NUMBER = /^[-+]?(?:\d{1,6}(?:\.\d{1,5})?|\.\d{1,5})(?:px|%)?$/;
  const SVG_GEOMETRY = /^[MmLlHhVvCcSsQqTtAaZzEe0-9+.,\-\s]+$/;
  const SVG_NUMBERS = /^[0-9eE+.,\-\s]+$/;
  const SVG_TRANSFORM = /^(?:(?:translate|scale|rotate|matrix|skewX|skewY)\([-+0-9.,\s]+\)\s*){1,8}$/;
  const SVG_ID = /^[A-Za-z_][A-Za-z0-9_-]{0,80}$/;
  const SVG_CLIP = /^url\(#([A-Za-z_][A-Za-z0-9_-]{0,80})\)$/;
  const SVG_RATIO = /^(?:none|x(?:Min|Mid|Max)Y(?:Min|Mid|Max))(?:\s+(?:meet|slice))?$/;
  const MEDIA_PATH = /^\/api\/media\/[A-Za-z0-9_-]{6,100}\/[A-Za-z0-9_-]{8,150}$/;
  const GENERATED_PATH = /^\/api\/generated-files\/(?:pending\/pgen_[a-f0-9]{32}\/[A-Za-z0-9_-]{16,150}|[A-Za-z0-9_-]{6,100}\/[A-Za-z0-9_-]{8,150})$/;
  const AUDIO_MIMES = new Set(["audio/mpeg","audio/wav","audio/mp4","audio/ogg","audio/flac"]);
  const VIDEO_MIMES = new Set(["video/mp4","video/webm"]);
  const SVG_NS = "http://www.w3.org/2000/svg", MATH_NS = "http://www.w3.org/1998/Math/MathML";
  const MAX_NODES = 30000, MAX_TEXT = 300000;

  function safeRouteUrl(value, pattern) {
    if (typeof value !== "string" || !value || value.length > 2048) return "";
    try {
      const url = new URL(value,window.location.origin);
      if (url.username || url.password || !pattern.test(url.pathname)) return "";
      // Archived media and generated files are served by this Chat2API origin.
      // An HTTPS URL on another host is still untrusted and must never be loaded.
      if (url.origin !== window.location.origin) return "";
      if (url.search || url.hash) return "";
      return url.href;
    } catch (_) { return ""; }
  }
  function safeMediaUrl(value) { return safeRouteUrl(value,MEDIA_PATH); }
  function safeGeneratedFileUrl(value) { return safeRouteUrl(value,GENERATED_PATH); }
  function safeExternalLinkUrl(value) {
    if (typeof value !== "string" || !value || value.length > 2048 || value !== value.trim() ||
        /[\u0000-\u001f\u007f]/.test(value)) return "";
    try {
      const url = new URL(value);
      const host = url.hostname.toLowerCase().replace(/\.$/, "");
      if (url.protocol !== "https:" || url.origin === window.location.origin ||
          url.username || url.password || (url.port && url.port !== "443") ||
          !host || host.includes(":") ||
          /^\d{1,3}(?:\.\d{1,3}){3}$/.test(host)) return "";
      if (["chatgpt.com","chat.openai.com","localhost"].includes(host) ||
          /(?:^|\.)(?:chatgpt\.com|localhost|local|internal|test|invalid|example|onion)$/.test(host)) return "";
      if (!/^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/.test(host)) return "";
      return url.href;
    } catch (_) { return ""; }
  }
  function cleanSourceText(value, limit) {
    if (typeof value !== "string") return "";
    return value.replace(/[\u0000-\u001f\u007f]/g," ").replace(/\s+/g," ").trim().slice(0,limit);
  }
  function normalizeSourceReferences(value) {
    if (!Array.isArray(value)) return [];
    const seen = new Set(), rows = [];
    for (const item of value.slice(0,32)) {
      if (!item || typeof item !== "object" || Array.isArray(item)) continue;
      const url = safeExternalLinkUrl(item.url);
      if (!url) continue;
      const rawId = cleanSourceText(item.id,128);
      const id = /^[A-Za-z0-9_.:-]{1,128}$/.test(rawId) ? rawId : "";
      const identity = id ? "id:" + id : "url:" + url;
      if (seen.has(identity)) continue;
      seen.add(identity);
      const host = new URL(url).hostname;
      rows.push({
        url, id,
        title: cleanSourceText(item.title,180) || host,
        snippet: cleanSourceText(item.snippet,420),
      });
      if (rows.length >= 32) break;
    }
    return rows;
  }

  function snapshotPlainText(value,limit=240) {
    if(!value || typeof value!=="object" || limit<=0)return "";
    let text=typeof value.text==="string"?value.text:"";
    for(const child of value.children||[]) {
      if(text.length>=limit)break;
      text+=snapshotPlainText(child,limit-text.length);
    }
    return text.slice(0,limit);
  }

  function sourceChipInfo(value,references) {
    if(!value || !Array.isArray(references) || !references.length)return null;
    const actionButton=value.tag==="button" && value.control?.kind==="action";
    const inlineChip=["span","div"].includes(value.tag) &&
      ["inline-flex","flex"].includes(value.style?.display);
    if(!actionButton && !inlineChip)return null;
    const raw=actionButton?value.control.label:snapshotPlainText(value);
    const text=String(raw||"").replace(/\s+/g,"").toLowerCase();
    if(!text || text.length>220)return null;
    const googlePlay=text.match(/^(?:appsongoogleplay|googleplay|googleplaystore|googleplayapps)(?:\+(\d{1,2}))?$/);
    if(googlePlay) {
      const indices=references.map((reference,index)=>
        new URL(reference.url).hostname.toLowerCase()==="play.google.com" ? index : -1
      ).filter(index=>index>=0);
      const count=googlePlay[1] ? Number(googlePlay[1])+1 : 1;
      const seenUrls=new Set();
      const selected=indices.filter(index=>{
        const url=references[index].url;
        if(seenUrls.has(url))return false;
        seenUrls.add(url);return true;
      }).slice(0,Math.min(32,count));
      return selected.length ? {index:selected[0],count:selected.length,indices:selected} : null;
    }
    const matchCount=candidate=>{
      if(!candidate || !text.startsWith(candidate))return 0;
      const suffix=text.slice(candidate.length);
      if(!suffix)return 1;
      const extra=suffix.match(/^\+(\d{1,2})$/);
      return extra?Math.min(32,Number(extra[1])+1):0;
    };
    let aliasMatch=null,titleMatch=null;
    for(let index=0;index<references.length;index++) {
      const host=new URL(references[index].url).hostname.toLowerCase();
      const exactCount=matchCount(host);
      if(exactCount)return {index,count:exactCount};
      // ChatGPT's visible source pill often omits the conventional "www.".
      // Treat aliases and titles as fallbacks, not as stronger than a host
      // whose full spelling matches the pill anywhere in the source list.
      if(!aliasMatch){
        const alias=host.startsWith("www.")?host.slice(4):"www."+host;
        const aliasCount=matchCount(alias);
        if(aliasCount)aliasMatch={index,count:aliasCount};
      }
      if(!titleMatch){
        const title=cleanSourceText(references[index].title,180).replace(/\s+/g,"").toLowerCase();
        const titleCount=title.length>=5 || text===title?matchCount(title):0;
        if(titleCount)titleMatch={index,count:titleCount};
      }
    }
    if(aliasMatch)return aliasMatch;
    // Some ChatGPT versions render a generic "Sources", "3 sources" or
    // "Sources +2" pill without exposing any hostname in its visible text.
    const generic=text.match(/^(?:(\d{1,2}))?(sources?|citations?|references?)(?:\+(\d{1,2}))?$/);
    if(generic) {
      // Count syntax is explicit group evidence. With an uncounted label,
      // still honor the first exact title match, even if it says "Sources".
      if(titleMatch && generic[1]===undefined && generic[3]===undefined)return titleMatch;
      const leading=Number(generic[1]||0),extra=Number(generic[3]||0);
      const plural=/(?:sources|citations|references)$/.test(generic[2]);
      const count=extra?extra+1:leading|| (plural?references.length:1);
      return {index:0,count:Math.min(references.length,count)};
    }
    if(titleMatch)return titleMatch;
    if(actionButton && /\b(?:sources?|citations?|references?)\b/i.test(String(raw||"")))
      return {index:0,count:references.length};
    return null;
  }

  function appendSourceChipLinks(element,info,context) {
    const references=Array.isArray(info.indices)
      ? info.indices.map(index=>context.references[index]).filter(Boolean)
      : (context.references||[]).slice(info.index);
    const seenUrls=new Set();
    const fresh=references.filter(reference=>{
      if(seenUrls.has(reference.url))return false;
      seenUrls.add(reference.url);return true;
    }).slice(0,info.count);
    if(!fresh.length)return element;
    const wrapper=document.createElement("span");
    wrapper.className="native-source-chip-with-links";
    wrapper.style.display="inline-flex";
    wrapper.style.alignItems="center";
    wrapper.style.gap="4px";
    wrapper.appendChild(element);
    const trigger=document.createElement("button");
    trigger.className="native-source-chip-trigger";
    trigger.type="button";
    trigger.textContent="↗";
    trigger.setAttribute("aria-haspopup","true");
    trigger.setAttribute("aria-label","查看 "+fresh.length+" 个来源");
    trigger.setAttribute("aria-expanded","false");
    wrapper.appendChild(trigger);
    const links=document.createElement("span");
    links.className="native-source-chip-links";
    links.id="native-source-chip-links-"+(++sourceChipPopoverSequence);
    links.setAttribute("data-open","false");
    trigger.setAttribute("aria-controls",links.id);
    links.setAttribute("role","group");
    links.setAttribute("aria-label","来源列表");
    for(const reference of fresh) {
      const index=context.references.findIndex(item=>item.url===reference.url);
      if(index<0)continue;
      const host=new URL(reference.url).hostname;
      const link=document.createElement("a");
      link.className="native-inline-reference";
      link.href=reference.url;
      link.target="_blank";
      link.rel="noopener noreferrer nofollow";
      link.referrerPolicy="no-referrer";
      link.setAttribute("title",[reference.title,host,reference.snippet].filter(Boolean).join("\n"));
      link.setAttribute("aria-label","["+(index+1)+"] "+reference.title+" · "+host
        +(reference.snippet ? " · "+reference.snippet : ""));
      const title=document.createElement("strong");
      title.textContent=reference.title || host;
      link.appendChild(title);
      const hostLabel=document.createElement("small");
      hostLabel.textContent=host;
      link.appendChild(hostLabel);
      if(reference.snippet) {
        const snippet=document.createElement("span");
        snippet.textContent=reference.snippet;
        link.appendChild(snippet);
      }
      links.appendChild(link);
      context.inlineReferenceUrls?.add(reference.url);
    }
    const portalHost=document.body || document.documentElement || wrapper;
    let positioningBound=false;
    let clickPinned=false;
    let suppressFocusReopen=false;
    let nativeLinked=false;
    const resetNativePopover=()=>{
      nativeLinked=false;
      if(links.getAttribute("popover")==="manual"){
        try { if(links.matches(":popover-open"))links.hidePopover(); } catch (_) {}
        links.removeAttribute("popover");
      }
    };
    const showLinkedPopover=()=>{
      const openModal=[...nativeDialogPortals].some(([overlay,entry])=>entry.modal && entry.open && overlay.isConnected);
      if(context.dialogScope || openModal || typeof links.showPopover!=="function" || typeof links.hidePopover!=="function")return;
      if(nativeLinked)return;
      links.setAttribute("popover","manual");
      links.style.margin="0";
      // Older engines may open a popover while ignoring the source option.
      let acceptedSource=false;
      try {
        links.showPopover({get source(){acceptedSource=true;return trigger;}});
        nativeLinked=acceptedSource && links.matches(":popover-open");
      } catch (_) {}
      if(!nativeLinked)resetNativePopover();
    };
    const placePopover=()=>{
      const rect=wrapper.getBoundingClientRect?.();
      const viewportWidth=Number(window.innerWidth);
      const viewportHeight=Number(window.innerHeight);
      if(!rect || !Number.isFinite(viewportWidth) || viewportWidth<=0 ||
          !Number.isFinite(viewportHeight) || viewportHeight<=0)return;
      const right=Number.isFinite(Number(rect.right))?Number(rect.right):Number(rect.left)+Number(rect.width||0);
      const bottom=Number.isFinite(Number(rect.bottom))?Number(rect.bottom):Number(rect.top)+Number(rect.height||0);
      // Do not pin a citation preview to the screen edge once its owner
      // has scrolled entirely out of view.
      if(bottom<=0 || Number(rect.top)>=viewportHeight || right<=0 || Number(rect.left)>=viewportWidth){
        closePopover();
        return;
      }
      const width=Math.max(0,Math.min(360,viewportWidth-24));
      const preferredLeft=Number(rect.left)+width>viewportWidth-12?right-width:Number(rect.left);
      const left=Math.max(12,Math.min(preferredLeft,Math.max(12,viewportWidth-width-12)));
      links.style.width=width+"px";
      links.style.left=left+"px";
      links.style.right="auto";
      links.style.bottom="auto";
      const above=Math.max(0,Number(rect.top)-8);
      const below=Math.max(0,viewportHeight-bottom-8);
      // Inline placement must preserve the CSS mobile cap (300px or
      // half the viewport); use the same height when choosing a side.
      const narrowViewport=window.matchMedia?.("(max-width: 640px)")?.matches ?? (viewportWidth<=640);
      const heightCap=narrowViewport?Math.min(300,viewportHeight/2):360;
      const renderedHeight=Number(links.getBoundingClientRect?.().height)||0;
      // The last position may have clipped this panel. Use its scrollable
      // content height as well so a new layout picks the side with more room.
      const contentHeight=Number(links.scrollHeight)||0;
      const borderHeight=Math.max(0,(Number(links.offsetHeight)||0)-(Number(links.clientHeight)||0));
      const measuredHeight=Math.min(heightCap,Math.max(renderedHeight,contentHeight+borderHeight)) ||
        Math.min(heightCap,Math.max(96,fresh.length*80+16));
      const placeBelow=below>=measuredHeight || (above<measuredHeight && below>=above);
      const available=placeBelow?below:above;
      const maxHeight=Math.max(0,Math.min(heightCap,viewportHeight-16,available));
      links.style.maxHeight=maxHeight+"px";
      const height=Math.min(measuredHeight,maxHeight);
      const preferredTop=placeBelow?bottom:Number(rect.top)-height;
      const top=Math.max(8,Math.min(preferredTop,Math.max(8,viewportHeight-height-8)));
      links.style.top=top+"px";
    };
    const bindPositioning=()=>{
      if(positioningBound)return;
      window.addEventListener?.("scroll",placePopover,true);
      window.addEventListener?.("resize",placePopover);
      positioningBound=true;
    };
    const unbindPositioning=()=>{
      if(!positioningBound)return;
      window.removeEventListener?.("scroll",placePopover,true);
      window.removeEventListener?.("resize",placePopover);
      positioningBound=false;
    };
    const closePopover=()=>{
      clickPinned=false;
      setExpanded(false);
    };
    const setExpanded=expanded=>{
      const open=expanded===true && links.childNodes.length>0;
      trigger.setAttribute("aria-expanded",open?"true":"false");
      if(open) {
        wrapper.classList.remove("native-source-chip-dismissed");
        sourceChipPopoverPortals.set(wrapper,links);
        if(links.parentElement!==portalHost)portalHost.appendChild(links);
        links.setAttribute("data-open","true");
        showLinkedPopover();
        ensureSourceChipPopoverDismissal();
        ensureSourceChipPortalObserver();
        activeSourceChipPopovers.set(wrapper,{close:closePopover,portal:links});
        bindPositioning();
        placePopover();
      } else {
        links.setAttribute("data-open","false");
        resetNativePopover();
        activeSourceChipPopovers.delete(wrapper);
        unbindPositioning();
      }
    };
    const insidePopover=node=>Boolean(node && (wrapper.contains(node)||links.contains(node)));
    const dismissOnEscape=event=>{
      if(event.key!=="Escape" || !activeSourceChipPopovers.has(wrapper))return;
      event.preventDefault();
      event.stopPropagation();
      const restoreFocus=insidePopover(document.activeElement);
      wrapper.classList.add("native-source-chip-dismissed");
      closePopover();
      if(restoreFocus) {
        suppressFocusReopen=true;
        trigger.focus?.({preventScroll:true});
        suppressFocusReopen=false;
      }
    };
    trigger.addEventListener("click",event=>{
      event.preventDefault();
      event.stopPropagation();
      if(clickPinned) {
        clickPinned=false;
        wrapper.classList.add("native-source-chip-dismissed");
        setExpanded(false);
      } else {
        // Keyboard and assistive activation do not emit the outside pointerdown.
        for(const [other,entry] of activeSourceChipPopovers) {
          if(other!==wrapper)entry.close();
        }
        clickPinned=true;
        wrapper.classList.remove("native-source-chip-dismissed");
        setExpanded(true);
      }
    });
    // Touch can synthesize compatibility mouse events on the citation label;
    // only a real mouse hover previews it, while taps use the explicit button.
    wrapper.addEventListener("pointerenter",event=>{
      if(event.pointerType==="mouse" && !wrapper.classList.contains("native-source-chip-dismissed"))setExpanded(true);
    });
    wrapper.addEventListener("pointerleave",event=>{
      if(event.pointerType!=="mouse" || clickPinned || links.contains(event.relatedTarget))return;
      wrapper.classList.remove("native-source-chip-dismissed");
      if(!links.contains(document.activeElement))setExpanded(false);
    });
    links.addEventListener("pointerleave",event=>{
      if(event.pointerType!=="mouse" || clickPinned || wrapper.contains(event.relatedTarget))return;
      if(!insidePopover(document.activeElement))setExpanded(false);
    });
    wrapper.addEventListener("focusin",()=>{
      if(suppressFocusReopen)return;
      wrapper.classList.remove("native-source-chip-dismissed");
      setExpanded(true);
    });
    wrapper.addEventListener("focusout",event=>{
      if(!clickPinned && !insidePopover(event?.relatedTarget) &&
          !wrapper.matches?.(":hover") && !links.matches?.(":hover"))setExpanded(false);
    });
    links.addEventListener("focusout",event=>{
      if(!clickPinned && !insidePopover(event?.relatedTarget) &&
          !wrapper.matches?.(":hover") && !links.matches?.(":hover"))setExpanded(false);
    });
    const handleCitationKeydown=event=>{
      if(event.key==="Escape"){dismissOnEscape(event);return;}
      if(event.key!=="Tab" || event.defaultPrevented || !activeSourceChipPopovers.has(wrapper))return;
      const first=links.querySelector("a");
      if(!first)return;
      // The portal is appended to body, so its links are not next to the
      // trigger in DOM tab order. Bridge only that edge; do not trap focus.
      if(event.target===trigger && !event.shiftKey){
        event.preventDefault();
        first.focus({preventScroll:true});
      } else if(event.target===first && event.shiftKey){
        event.preventDefault();
        trigger.focus({preventScroll:true});
      }
    };
    wrapper.addEventListener("keydown",handleCitationKeydown);
    links.addEventListener("keydown",handleCitationKeydown);
    return wrapper;
  }
  function decorateReference(link,reference,index) {
    const host=new URL(reference.url).hostname;
    const preview=[reference.title,host,reference.snippet].filter(Boolean).join("\n");
    link.setAttribute("title",preview);
    link.setAttribute("data-preview",preview);
    link.setAttribute("aria-label", "["+(index+1)+"] "+reference.title+" · "+host);
    // Use an inert, text-only overlay. No third-party favicon fetch,
    // external HTML, hover navigation, or embedded website is permitted.
    if(!document.body || !link.getBoundingClientRect) return;
    let overlay=null,observer=null;
    const hide=()=>{
      observer?.disconnect();
      observer=null;
      if(overlay) overlay.remove();
      overlay=null;
      link.removeAttribute("aria-describedby");
      if(hideActiveReferencePreview===hide)hideActiveReferencePreview=null;
    };
    const show=()=>{
      if(overlay && !overlay.isConnected) hide();
      if(overlay || !link.isConnected) return;
      hideActiveReferencePreview?.();
      overlay=document.createElement("div");
      overlay.className="native-reference-overlay";
      overlay.id="native-source-preview-"+(++renderSequence);
      overlay.setAttribute("role","tooltip");
      for(const [tag,content] of [["small",host],["strong",reference.title],["span",reference.snippet]]){
        if(!content) continue;
        const field=document.createElement(tag);
        field.textContent=content;
        overlay.appendChild(field);
      }
      document.body.appendChild(overlay);
      const rect=link.getBoundingClientRect(), box=overlay.getBoundingClientRect();
      overlay.style.left=Math.max(8,Math.min(rect.left,window.innerWidth-box.width-8))+"px";
      overlay.style.top=Math.max(8,rect.top-box.height-8>=8?rect.top-box.height-8:
        Math.min(rect.bottom+8,window.innerHeight-box.height-8))+"px";
      link.setAttribute("aria-describedby",overlay.id);
      hideActiveReferencePreview=hide;
      if(typeof MutationObserver==="function"){
        observer=new MutationObserver(()=>{
          if(!link.isConnected || !overlay?.isConnected)hide();
        });
        observer.observe(document.body,{childList:true,subtree:true});
      }
    };
    link.addEventListener("mouseenter",show);
    link.addEventListener("mouseleave",hide);
    link.addEventListener("focus",show);
    link.addEventListener("blur",hide);
    link.addEventListener("click",hide);
    link.addEventListener("keydown",event=>{if(event.key==="Escape")hide();});
  }

  // Only use a unique, bounded TeX annotation on a captured MathML tree.
  // The original snapshot remains authoritative; unsupported TeX falls back
  // to the original native MathML rather than a misleading error formula.
  function renderAnnotatedMath(value) {
    if(typeof window.katex?.render!=="function") return null;
    const annotations=[],stack=[value],display=value.math_attrs?.display==="block";
    while(stack.length){
      const node=stack.pop();
      for(const [key,item] of Object.entries(node.math_attrs || {})){
        // KaTeX is a deterministic cross-browser path only when it cannot
        // discard an explicit MathML presentation override. Keep default
        // root metadata, but preserve the native MathML tree for styled
        // fractions/operators/tables, directional math or nested mstyle.
        const rootDefaults={
          display:display?"block":"inline",
          displaystyle:display?"true":"false",
          scriptlevel:"0",
          mathvariant:"normal",
          mathsize:"normal",
          dir:"ltr",
        };
        const allowedRoot=node===value && Object.prototype.hasOwnProperty.call(rootDefaults,key)
          && rootDefaults[key]===item;
        const allowedAnnotation=node.tag==="annotation" && key==="encoding" && item==="application/x-tex";
        if(!allowedRoot && !allowedAnnotation) return null;
      }
      if(node.tag==="annotation" && node.math_attrs?.encoding==="application/x-tex"){
        if(typeof node.text!=="string" || (node.children || []).length) return null;
        annotations.push(node.text);
      }
      stack.push(...(node.children || []));
    }
    if(annotations.length!==1 || !annotations[0].trim() || annotations[0].length>8192) return null;
    const target=document.createElement(display?"div":"span");
    target.className=display?"native-math-scroll native-katex":"native-katex";
    if(display) target.setAttribute("tabindex","0");
    try {
      window.katex.render(annotations[0],target,{
        displayMode:display,output:"htmlAndMathml",trust:false,throwOnError:true,
        strict:"error",maxExpand:1000,maxSize:20,
      });
      return target;
    } catch (_) { return null; }
  }

  // A bounded language-aware lexer. It never parses code as HTML and always
  // preserves the exact source text for selection and copy operations.
  const CODE_LANGUAGE_ALIASES = Object.freeze({
    js:"javascript",mjs:"javascript",cjs:"javascript",node:"javascript",nodejs:"javascript",
    ts:"typescript",mts:"typescript",cts:"typescript",typescriptreact:"tsx",javascriptreact:"jsx",
    py:"python",python3:"python",sh:"shell",bash:"shell",zsh:"shell",fish:"shell",
    yml:"yaml",htm:"html",xhtml:"html",svg:"xml",scss:"css",less:"css",
    c:"c",h:"cpp",cc:"cpp",cxx:"cpp",hpp:"cpp",cs:"csharp",
    "c#":"csharp","c++":"cpp",golang:"go",rs:"rust",rb:"ruby",kt:"kotlin",
    ps1:"powershell",psm1:"powershell",patch:"diff",docker:"dockerfile",
    gql:"graphql",proto:"protobuf",properties:"ini",cfg:"ini",conf:"ini",
    txt:"plain",text:"plain",plaintext:"plain",none:"plain",plain:"plain",
  });
  function normalizeCodeLanguage(hint) {
    const raw=String(hint||"").trim().toLowerCase().replace(/^language-/,"").split(/[\s,{]/,1)[0];
    if(!raw || raw==="code" || raw==="unknown")return "";
    return CODE_LANGUAGE_ALIASES[raw] || (
      ["javascript","typescript","tsx","jsx","python","shell","sql","json","yaml","toml",
       "html","xml","css","diff","go","rust","java","csharp","c","cpp","php","ruby",
       "kotlin","swift","powershell","dockerfile","graphql","protobuf","ini","plain"].includes(raw) ? raw : ""
    );
  }
  function codeLanguage(text,hint) {
    const hinted=normalizeCodeLanguage(hint);
    if(hinted)return hinted;
    const source=String(text||"").slice(0,30000);
    if(!source.trim())return "plain";
    if(/^\s*(?:diff --git\b|index [\da-f]{7,}\.\.[\da-f]{7,}|@@\s+-\d)/mi.test(source) &&
       /^(?:\+(?!\+\+)|-(?!--))/m.test(source))return "diff";
    if(/^\s*[{\[]/.test(source)){
      try { const parsed=JSON.parse(source); if(parsed && typeof parsed==="object")return "json"; } catch (_) {}
    }
    if(/^\s*#![^\n]*\bpython(?:3)?\b/m.test(source) ||
       /^\s*(?:async\s+)?def\s+\w+\s*\([^)]*\)\s*:\s*$/m.test(source) ||
       /^\s*from\s+[\w.]+\s+import\s+/m.test(source))return "python";
    if(/^\s*#![^\n]*(?:\/bash|\/sh|env\s+(?:bash|sh))\b/m.test(source) ||
       /^\s*set\s+-[euo]+\b/m.test(source) || /\b(?:then\s+fi|do\s+done)\b/.test(source) ||
       /^\s*(?:export\s+[A-Z_]\w*=|echo\s+["'$])/m.test(source))return "shell";
    if(/^\s*(?:SELECT\s+[\s\S]+?\s+FROM\s+|CREATE\s+TABLE\s+|INSERT\s+INTO\s+|UPDATE\s+\w+\s+SET\s+)/i.test(source))return "sql";
    if(/^\s*<\?php\b/i.test(source) || /\$\w+\s*=\s*[^=]/.test(source) && /\b(?:echo|function)\b/.test(source))return "php";
    if(/^\s*FROM\s+\S+/im.test(source) &&
       /^\s*(?:RUN|COPY|ADD|WORKDIR|CMD|ENTRYPOINT|ENV|EXPOSE|USER|ARG)\b/im.test(source))return "dockerfile";
    if(/^\s*syntax\s*=\s*"proto[23]"\s*;/m.test(source) &&
       /^\s*message\s+\w+\s*\{/m.test(source))return "protobuf";
    if(/^\s*(?:query|mutation|subscription|fragment)\s+\w+/m.test(source) &&
       /\{\s*\w+/m.test(source))return "graphql";
    // A typed declaration is stronger evidence than a shared schema keyword.
    if(/^\s*(?:const|let|var)\s+\w+\s*:\s*(?:string|number|boolean|[A-Z]\w*(?:<[^>]+>)?|\w+\[\])\s*=/m.test(source))return "typescript";
    if(/^\s*(?:type|interface|union|enum|input|scalar|schema|directive)\s+\w+/m.test(source) &&
       /\{\s*\w+/m.test(source) && !/^\s*(?:type|interface)\s+\w+\s*=/m.test(source))return "graphql";
    if(/^\s*package\s+main\s*$/m.test(source) && /^\s*func\s+(?:main|\w+)\s*\(/m.test(source))return "go";
    if(/^\s*(?:use\s+std::|pub\s+)?fn\s+(?:main|\w+)\s*\(/m.test(source) ||
       /\blet\s+mut\s+\w+/.test(source) || /\bimpl\s+\w+/.test(source))return "rust";
    if(/^\s*#include\s*[<"]/m.test(source) || /\bstd::(?:cout|cin|string|vector)\b/.test(source))return "cpp";
    if(/\busing\s+System\s*;/.test(source) || /\bConsole\.WriteLine\s*\(/.test(source) ||
       /^\s*namespace\s+[\w.]+\s*[{;]/m.test(source))return "csharp";
    if(/^\s*public\s+(?:abstract\s+|final\s+)?class\s+\w+/m.test(source) ||
       /\bpublic\s+static\s+void\s+main\s*\(/.test(source) || /^\s*package\s+[\w.]+;/m.test(source))return "java";
    if(/^\s*(?:export\s+)?(?:interface|type|enum|namespace)\s+\w+/m.test(source) ||
       /\b(?:implements|keyof|satisfies|readonly)\b/.test(source))return "typescript";
    if(/^\s*(?:export\s+)?(?:const|let|var)\s+[\w$]+\s*=/m.test(source) ||
       /^\s*(?:async\s+)?function\s+[\w$]+\s*\(/m.test(source) ||
       /^\s*import\s+.+\s+from\s+["']/m.test(source) ||
       /\bconsole\.(?:log|warn|error)\s*\(/.test(source) || /=>/.test(source))return "javascript";
    if(/^\s*(?:fun\s+main|val\s+\w+\s*=|var\s+\w+\s*:)/m.test(source) ||
       /^\s*import\s+kotlin\./m.test(source))return "kotlin";
    if(/^\s*import\s+Foundation\b/m.test(source) || /^\s*func\s+\w+\s*\([^)]*\)\s*(?:->|{)/m.test(source))return "swift";
    if(/^\s*def\s+\w+\s*(?:\([^)]*\))?\s*$/m.test(source) && /^\s*end\s*$/m.test(source) ||
       /^\s*(?:puts|require)\s+["']/m.test(source))return "ruby";
    if(/^\s*(?:Write-Host|Get-[A-Z]\w*|Set-[A-Z]\w*|param\s*\()/mi.test(source) ||
       /^\s*\$env:[A-Za-z_]\w*\s*=/mi.test(source))return "powershell";
    if(/<!doctype\s+html|<html\b|<svg\b|<\/?[A-Za-z][\w:-]*(?:\s|\/?>)/i.test(source))return "html";
    if(/(?:^|\n)\s*[@.#]?[A-Za-z][\w.#\s>:+-]*\s*\{[^}]*:[^}]*;?[^}]*\}/s.test(source))return "css";
    const yamlKeys=(source.match(/(?:^|\n)\s*(?:-\s*)?[A-Za-z_][\w.-]*\s*:\s*(?:\S|$)/g)||[]).length;
    if(yamlKeys>=2 || /^\s*---\s*$/m.test(source))return "yaml";
    if(/^\s*\[[\w.-]+\]\s*$/m.test(source) && /^\s*[\w.-]+\s*=/m.test(source))return "toml";
    return "plain";
  }

  const CODE_NUMBER_SOURCE="\\b(?:0[xX][\\da-fA-F]+|0[bB][01]+|\\d+(?:\\.\\d+)?(?:[eE][+-]?\\d+)?)(?:n)?\\b";
  const CODE_STRING_SOURCE="\"(?:\\\\.|[^\"\\\\\\n])*\"|'(?:\\\\.|[^'\\\\\\n])*'|\\x60(?:\\\\.|[^\\x60\\\\\\n])*\\x60";
  function codePattern(commentSource,keywordSource,stringSource=CODE_STRING_SOURCE,flags="g") {
    return {pattern:new RegExp("(" + commentSource + ")|(" + stringSource + ")|(" +
      CODE_NUMBER_SOURCE + ")|\\b(" + keywordSource + ")\\b",flags),
      types:["comment","string","number","keyword"]};
  }
  const CODE_HIGHLIGHTERS = {
    json:{pattern:/("(?:\\.|[^"\\])*"(?=\s*:))|("(?:\\.|[^"\\])*")|(-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|(true|false|null)\b/gi,
      types:["key","string","number","keyword"]},
    python:codePattern("#[^\\n]*",
      "def|class|import|from|as|return|yield|if|elif|else|for|while|in|is|not|and|or|with|try|except|finally|raise|pass|lambda|async|await|True|False|None|match|case|global|nonlocal|assert|del",
      "\"\"\"[\\s\\S]*?\"\"\"|'''[\\s\\S]*?'''|\"(?:\\\\.|[^\"\\\\\\n])*\"|'(?:\\\\.|[^'\\\\\\n])*'"),
    "javascript":codePattern("\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/",
      "const|let|var|function|return|if|else|for|while|class|import|export|from|async|await|try|catch|finally|throw|true|false|null|undefined|new|typeof|instanceof|of|in|do|switch|case|break|continue|default|delete|void|extends|super|this|constructor|static|public|private|protected|get|set"),
    typescript:codePattern("\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/",
      "const|let|var|function|return|if|else|for|while|class|import|export|from|async|await|try|catch|finally|throw|true|false|null|undefined|new|typeof|instanceof|of|in|do|switch|case|break|continue|default|delete|void|extends|super|this|constructor|static|public|private|protected|get|set|interface|type|enum|implements|readonly|keyof|unknown|never|any|string|number|boolean|as|satisfies|declare|namespace|abstract"),
    jsx:codePattern("\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/",
      "const|let|var|function|return|if|else|for|while|class|import|export|from|async|await|try|catch|finally|throw|true|false|null|undefined|new|typeof|of|in|switch|case|default|extends|this"),
    tsx:codePattern("\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/",
      "const|let|var|function|return|if|else|for|while|class|import|export|from|async|await|try|catch|finally|throw|true|false|null|undefined|new|typeof|of|in|switch|case|default|extends|this|interface|type|enum|implements|readonly|keyof|unknown|never|any|string|number|boolean|as|satisfies|declare|namespace"),
    shell:codePattern("#[^\\n]*",
      "if|then|fi|for|do|done|case|esac|while|function|export|local|echo|return|exit|elif|else|readonly|shift|source|trap|set|unset|select|in"),
    sql:codePattern("--[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/",
      "select|from|where|join|inner|outer|left|right|group|by|order|having|limit|offset|insert|into|values|update|set|delete|create|table|alter|drop|and|or|not|as|null|distinct|union|on|case|when|then|end|with|recursive|returning|primary|key|foreign|references|index|view|constraint|exists|between|like|is|in",
      "'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\""),
    go:codePattern("\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/",
      "package|import|func|return|if|else|for|range|switch|case|default|break|continue|go|defer|select|chan|var|const|type|struct|interface|map|make|new|nil|true|false|iota|fallthrough"),
    rust:codePattern("\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/",
      "as|async|await|break|const|continue|crate|dyn|else|enum|extern|false|fn|for|if|impl|in|let|loop|match|mod|move|mut|pub|ref|return|self|Self|static|struct|super|trait|true|type|unsafe|use|where|while|Some|None|Ok|Err"),
    java:codePattern("\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/",
      "abstract|assert|boolean|break|byte|case|catch|char|class|const|continue|default|do|double|else|enum|extends|final|finally|float|for|if|implements|import|instanceof|int|interface|long|native|new|null|package|private|protected|public|return|short|static|strictfp|super|switch|synchronized|this|throw|throws|transient|try|void|volatile|while|true|false"),
    csharp:codePattern("\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/",
      "abstract|as|base|bool|break|byte|case|catch|char|checked|class|const|continue|decimal|default|delegate|do|double|else|enum|event|explicit|extern|false|finally|fixed|float|for|foreach|goto|if|implicit|in|int|interface|internal|is|lock|long|namespace|new|null|object|operator|out|override|params|private|protected|public|readonly|ref|return|sbyte|sealed|short|sizeof|stackalloc|static|string|struct|switch|this|throw|true|try|typeof|uint|ulong|unchecked|unsafe|ushort|using|virtual|void|volatile|while"),
    c:codePattern("\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/",
      "auto|break|case|char|const|continue|default|do|double|else|enum|extern|float|for|goto|if|inline|int|long|register|restrict|return|short|signed|sizeof|static|struct|switch|typedef|union|unsigned|void|volatile|while|_Alignas|_Alignof|_Atomic|_Bool|_Complex|_Generic|_Imaginary|_Noreturn|_Static_assert|_Thread_local|include"),
    cpp:codePattern("\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/",
      "alignas|alignof|asm|auto|bool|break|case|catch|char|class|const|constexpr|continue|decltype|default|delete|do|double|else|enum|explicit|extern|false|float|for|friend|goto|if|inline|int|long|mutable|namespace|new|noexcept|nullptr|operator|private|protected|public|register|return|short|signed|sizeof|static|struct|switch|template|this|throw|true|try|typedef|typename|union|unsigned|using|virtual|void|volatile|while|include|std"),
    kotlin:codePattern("\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/",
      "as|break|class|continue|do|else|false|for|fun|if|in|interface|is|null|object|package|return|super|this|throw|true|try|typealias|typeof|val|var|when|while|by|catch|constructor|finally|import|init|where|suspend|inline|data|sealed|open|override|private|protected|public"),
    swift:codePattern("\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/",
      "associatedtype|class|deinit|enum|extension|fileprivate|func|import|init|inout|internal|let|open|operator|private|protocol|public|static|struct|subscript|typealias|var|break|case|continue|default|defer|do|else|fallthrough|for|guard|if|in|repeat|return|switch|where|while|as|catch|false|is|nil|rethrows|super|self|Self|throw|throws|true|try"),
    php:codePattern("\\/\\/[^\\n]*|#[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/",
      "abstract|and|array|as|break|callable|case|catch|class|clone|const|continue|declare|default|do|else|elseif|empty|endfor|endforeach|endif|endswitch|endwhile|enum|eval|exit|extends|final|finally|fn|for|foreach|function|global|if|implements|include|instanceof|insteadof|interface|isset|list|match|namespace|new|or|print|private|protected|public|readonly|require|return|static|switch|throw|trait|try|unset|use|var|while|xor|yield|true|false|null"),
    ruby:codePattern("#[^\\n]*",
      "alias|and|begin|break|case|class|def|defined|do|else|elsif|end|ensure|false|for|if|in|module|next|nil|not|or|redo|rescue|retry|return|self|super|then|true|undef|unless|until|when|while|yield|require"),
    powershell:codePattern("#[^\\n]*",
      "begin|break|catch|class|continue|data|define|do|dynamicparam|else|elseif|end|enum|exit|filter|finally|for|foreach|from|function|if|in|inlinescript|parallel|param|process|return|sequence|switch|throw|trap|try|until|using|var|while|workflow"),
    dockerfile:codePattern("#[^\n]*",
      "add|arg|cmd|copy|entrypoint|env|expose|from|healthcheck|label|maintainer|onbuild|run|shell|stopsignal|user|volume|workdir",
      CODE_STRING_SOURCE,"gi"),
    graphql:codePattern("#[^\n]*",
      "query|mutation|subscription|fragment|on|scalar|type|interface|union|enum|input|extend|schema|directive|implements|repeatable|true|false|null"),
    protobuf:codePattern("//[^\\n]*|/\\*[\\s\\S]*?\\*/",
      "syntax|edition|package|import|public|weak|option|message|enum|service|rpc|returns|stream|oneof|map|repeated|optional|required|reserved|extensions|extend|to|max|group"),
    ini:{pattern:/(^[ \t]*[;#][^\n]*)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|(\b\d+(?:\.\d+)?\b)|(\b(?:true|false|yes|no|on|off|null)\b)|(^\s*\[[^\]\n]+\])|(^\s*[A-Za-z_][\w.-]*(?=\s*=))/gim,
      types:["comment","string","number","keyword","key","key"]},
    toml:{pattern:/(^[ \t]*#[^\n]*)|("""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|(\b(?:0[xX][\da-fA-F]+|0[bB][01]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(?:n)?\b)|(\b(?:true|false)\b)|(^\s*\[[^\]\n]+\]\s*$)|(^\s*(?:[A-Za-z0-9_-]+|"(?:\\.|[^"\\])*")(?=\s*=))/gim,
      types:["comment","string","number","keyword","key","key"]},
    yaml:{pattern:/(#[^\n]*)|("(?:\\.|[^"\\])*"|'(?:''|[^'])*')|(\b-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|\b(true|false|null|yes|no|on|off)\b|(^\s*(?:-\s*)?[A-Za-z_][\w.-]*(?=\s*:))/gim,
      types:["comment","string","number","keyword","key"]},
    html:{pattern:/(<!--[\s\S]*?-->)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|(&(?:#\d+|#x[\da-f]+|[a-z][\w]+);)|(<\/?[A-Za-z][\w:-]*)|(\b\d+\b)|([A-Za-z_:][\w:.-]*(?=\s*=))/gi,
      types:["comment","string","entity","tag","number","attribute"]},
    xml:{pattern:/(<!--[\s\S]*?-->)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|(&(?:#\d+|#x[\da-f]+|[a-z][\w]+);)|(<\/?[A-Za-z][\w:-]*)|(\b\d+\b)|([A-Za-z_:][\w:.-]*(?=\s*=))/gi,
      types:["comment","string","entity","tag","number","attribute"]},
    css:{pattern:/(\/\*[\s\S]*?\*\/)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|(-?\b\d+(?:\.\d+)?(?:px|rem|em|vh|vw|vmin|vmax|%|s|ms)?\b)|(@[a-z-]+|[a-z-]+(?=\s*:))/gi,
      types:["comment","string","number","property"]},
    diff:{pattern:/(^@@[^\n]*@@?.*$)|(^\+(?!\+\+)[^\n]*)|(^-(?!--)[^\n]*)/gm,
      types:["diff-hunk","added","removed"]},
  };

  function highlightCodeElement(element,text,hint) {
    if(!element || typeof text!=="string" || text.length>30000)return false;
    const language=codeLanguage(text,hint);
    element.setAttribute("data-code-language",language);
    const entry=CODE_HIGHLIGHTERS[language];
    if(!entry)return false;
    entry.pattern.lastIndex=0;
    let offset=0,count=0,match;
    const parts=[];
    while((match=entry.pattern.exec(text))){
      if(++count>2000)return false;
      if(match.index>offset)parts.push(document.createTextNode(text.slice(offset,match.index)));
      const groupIndex=entry.types.findIndex((_,index)=>Boolean(match[index+1]));
      if(groupIndex<0){parts.push(document.createTextNode(match[0]));offset=entry.pattern.lastIndex;continue;}
      const token=document.createElement("span");
      token.className="native-code-"+entry.types[groupIndex];
      token.appendChild(document.createTextNode(match[0]));
      parts.push(token);
      offset=entry.pattern.lastIndex;
    }
    if(!count)return false;
    if(offset<text.length)parts.push(document.createTextNode(text.slice(offset)));
    for(const part of parts)element.appendChild(part);
    return true;
  }

  // Only highlight a canonical, plain-text code child. Rich nested code
  // markup is retained as captured rather than flattened or reinterpreted.
  function highlightPlainCode(element,value,hint="") {
    const children=value.children || [];
    const simple=typeof value.text==="string" && children.length===0;
    const single=typeof value.text!=="string" && children.length===1 &&
      children[0].tag==="span" && typeof children[0].text==="string" &&
      !(children[0].children || []).length && !children[0].style;
    if(!simple && !single)return false;
    const text=simple?value.text:children[0].text;
    const detected=codeLanguage(text,"");
    return highlightCodeElement(element,text,detected && detected!=="plain" ? detected : hint);
  }

  function detectCodeLanguage(text,hint) {
    return codeLanguage(text,hint);
  }

  function validSvgAttribute(key,value) {
    if (!SVG_ATTRS.has(key) || typeof value !== "string" || !value || value !== value.trim() ||
        value.length > (key === "d" ? 16000 : key === "points" ? 4096 : 240)) return false;
    if (key === "d") return SVG_GEOMETRY.test(value);
    if (["points","stroke-dasharray","viewBox"].includes(key)) return SVG_NUMBERS.test(value);
    if (key === "transform") return SVG_TRANSFORM.test(value);
    if (key === "fill" || key === "stroke") return SVG_COLOR.test(value) || MODERN_COLOR.test(value);
    if (key === "id") return SVG_ID.test(value);
    if (key === "clip-path") return SVG_CLIP.test(value);
    if (key === "preserveAspectRatio") return SVG_RATIO.test(value);
    if (key === "stroke-linecap") return ["butt","round","square"].includes(value);
    if (key === "stroke-linejoin") return ["miter","round","bevel"].includes(value);
    if (key === "text-anchor") return ["start","middle","end"].includes(value);
    if (key === "dominant-baseline") return ["auto","middle","central","hanging","alphabetic","text-after-edge"].includes(value);
    if (key === "font-weight") return ["normal","bold","400","500","600","700"].includes(value);
    return SVG_NUMBER.test(value);
  }
  function validStyle(key,value,tag) {
    if (typeof value !== "string" || !value || value.length > 240 ||
        /[;{}<>]|url\s*\(|expression\s*\(|var\s*\(/i.test(value)) return false;
    if (SAFE_STYLES[key] && SAFE_STYLES[key].includes(value)) return true;
    // Horizontal margins and flex-basis accept both allowlisted keywords
    // and the bounded lengths used by the Worker and server validators.
    if (LENGTH_STYLES.has(key) && LENGTH.test(value) && value.length <= 16) return true;
    if (INSET_STYLES.has(key) && INSET_LENGTH.test(value) && value.length <= 16) return true;
    if (SAFE_STYLES[key]) return false;
    if (key === "padding") return value.length <= 64 && PADDING.test(value);
    if (key === "captionSide" && tag === "caption") return ["top","bottom"].includes(value);
    if (key === "borderSpacing" && tag === "table") return value.length <= 36 && BORDER_SPACING.test(value);
    if (key === "gridTemplateColumns") return value.length <= 120 && GRID_COLUMNS.test(value);
    if (key === "aspectRatio") return value.length <= 64 && ASPECT_RATIO.test(value);
    if (key === "objectPosition") return value.length <= 96 && OBJECT_POSITION.test(value);
    if (["gridRowStart","gridRowEnd","gridColumnStart","gridColumnEnd"].includes(key)) return GRID_LINE.test(value);
    if (["flexGrow","flexShrink"].includes(key)) return FLEX_FACTOR.test(value);
    if (key === "order") return ORDER.test(value);
    if (COLOR_STYLES.has(key) && value.length <= 96) return HEX_COLOR.test(value) || RGB_COLOR.test(value) || MODERN_COLOR.test(value);
    return false;
  }
  function applyMathPresentationStyle(element,key,value) {
    if(!element?.style) return;
    if(key==="mathsize") {
      const named={small:"0.8em",normal:"1em",big:"1.2em"};
      element.style.fontSize=named[value] || (MATH_LENGTH.test(value)?value:"");
    } else if(key==="mathcolor") {
      element.style.color=value;
    } else if(key==="mathbackground") {
      element.style.backgroundColor=value;
    } else if(key==="dir") {
      element.style.direction=value;
    }
  }
  function validMathAttribute(tag,key,value) {
    const local = MATH_ATTRS_BY_TAG[tag] || [];
    if (!MATH_GLOBAL_ATTRS.has(key) && !local.includes(key)) return false;
    if (typeof value !== "string" || value !== value.trim() || value.length > 160 ||
        /[\u0000-\u001f\u007f]/.test(value)) return false;
    if (MATH_BOOLEAN_ATTRS.has(key)) return value === "true" || value === "false";
    if (key==="mathsize") return MATH_ENUMS.mathsize.includes(value) || (!value.startsWith("-") && MATH_LENGTH.test(value));
    if (MATH_ENUMS[key]) return MATH_ENUMS[key].includes(value);
    if (key === "scriptlevel") return /^[+-]?\d{1,2}$/.test(value) && Number(value) >= -10 && Number(value) <= 10;
    if (key === "mathcolor" || key === "mathbackground") {
      return /^(?:#[0-9a-f]{3,8}|rgba?\([0-9.,\s%]+\)|black|white|red|green|blue|gray|grey|transparent|currentColor)$/i.test(value)
        || MODERN_COLOR.test(value);
    }
    if (MATH_LENGTH_ATTRS.has(key)) {
      return MATH_SPACE_NAMES.has(value) || ["thin","medium","thick","infinity","auto","fit"].includes(value) || MATH_LENGTH.test(value);
    }
    if (MATH_MULTI_LENGTH_ATTRS.has(key)) {
      const tokens = value.split(/\s+/);
      return tokens.length >= 1 && tokens.length <= 16 && tokens.every(token =>
        ["auto","fit"].includes(token) || MATH_SPACE_NAMES.has(token) || MATH_LENGTH.test(token));
    }
    if (["rowalign","columnalign","groupalign"].includes(key)) {
      const tokens = value.split(/\s+/), allowed = MATH_ALIGN_VALUES[key];
      return tokens.length <= 16 && tokens.every(token => allowed.has(token));
    }
    if (key === "notation") {
      const tokens = value.split(/\s+/);
      return tokens.length >= 1 && tokens.length <= 8 && tokens.every(token => MATH_NOTATION.has(token));
    }
    if (key === "rowspan" || key === "columnspan") return /^\d{1,3}$/.test(value) && Number(value) >= 1 && Number(value) <= 256;
    if (key === "open" || key === "close" || key === "separators") return /^[^<>\u0000-\u001f\u007f]{0,16}$/.test(value);
    return false;
  }
  function safeControlText(value,limit,allowNewlines=false) {
    if (typeof value !== "string" || value.length > limit) return false;
    return ![...value].some(char => {
      const code=char.charCodeAt(0);
      return (code < 32 && !(allowNewlines && [9,10,13].includes(code))) || code===127;
    });
  }
  function validControl(tag,control) {
    if (!control || typeof control!=="object" || Array.isArray(control) ||
        typeof control.kind!=="string") return false;
    const keys=Object.keys(control).sort().join(",");
    const exact=(expected)=>keys===[...expected].sort().join(",");
    if (tag==="details") return exact(["kind","open"]) &&
      control.kind==="disclosure" && typeof control.open==="boolean";
    if (tag==="input") {
      if (!safeControlText(control.label,160) || !control.label.trim() ||
          typeof control.disabled!=="boolean") return false;
      if (control.kind==="checkbox") return exact(["kind","label","disabled","checked"]) &&
        typeof control.checked==="boolean";
      if (control.kind==="radio") return exact(["kind","label","disabled","checked","group"]) &&
        typeof control.checked==="boolean" && typeof control.group==="string" &&
        /^(?:[A-Za-z0-9_-]{1,64}|aria:[1-9][0-9]{0,3})$/.test(control.group);
      if (control.kind==="range") return exact(["kind","label","disabled","min","max","step","value"]) &&
        [control.min,control.max,control.step,control.value].every(Number.isFinite) &&
        [control.min,control.max,control.step,control.value].every(value=>Math.abs(value)<=1000000) &&
        control.min<control.max && control.step>0 &&
        control.value>=control.min && control.value<=control.max;
      if (control.kind==="text") return exact(["kind","label","disabled","input_type","value","max_length","dialog_source_id"]) &&
        ["text","search","email","url","tel"].includes(control.input_type) &&
        Number.isInteger(control.max_length) && control.max_length>=1 && control.max_length<=512 &&
        safeControlText(control.value,control.max_length) &&
        typeof control.dialog_source_id==="string" && /^[A-Za-z0-9_:-]{1,128}$/.test(control.dialog_source_id);
      return false;
    }
    if (tag==="select") return exact(["kind","label","disabled","selected"]) &&
      control.kind==="select" && safeControlText(control.label,160) &&
      control.label.trim().length>0 && safeControlText(control.selected,128) &&
      typeof control.disabled==="boolean";
    if (tag==="option") return exact(["kind","value","disabled","selected"]) &&
      control.kind==="option" && safeControlText(control.value,128) &&
      typeof control.disabled==="boolean" && typeof control.selected==="boolean";
    if (tag==="div") {
      if(control.kind==="dialog") return exact(["kind","label","modal","open","source_id","trigger_interaction_id"]) &&
        safeControlText(control.label,160) && control.label.trim().length>0 &&
        typeof control.modal==="boolean" && typeof control.open==="boolean" &&
        typeof control.source_id==="string" && /^[A-Za-z0-9_:-]{1,128}$/.test(control.source_id) &&
        typeof control.trigger_interaction_id==="string" &&
        /^nc_[1-9][0-9]{0,6}_[1-9][0-9]{0,3}$/.test(control.trigger_interaction_id);
      if(control.kind==="tablist") return exact(["kind","group"]) &&
        typeof control.group==="string" && /^tg_[1-9][0-9]{0,3}$/.test(control.group);
      if(control.kind==="tree") return exact(["kind","label","disabled","group","multiselectable"]) &&
        safeControlText(control.label,160) && control.label.trim().length>0 &&
        typeof control.disabled==="boolean" && typeof control.multiselectable==="boolean" &&
        typeof control.group==="string" && /^tr_[1-9][0-9]{0,3}$/.test(control.group);
      if(control.kind==="grid") return exact(["kind","label","disabled","group","multiselectable","rowcount","colcount"]) &&
        safeControlText(control.label,160) && control.label.trim().length>0 &&
        typeof control.disabled==="boolean" && typeof control.multiselectable==="boolean" &&
        Number.isInteger(control.rowcount) && control.rowcount>=1 && control.rowcount<=4096 &&
        Number.isInteger(control.colcount) && control.colcount>=1 && control.colcount<=256 &&
        typeof control.group==="string" && /^gr_[1-9][0-9]{0,3}$/.test(control.group);
      if(control.kind==="treegrid") return exact(["kind","label","disabled","group","multiselectable","rowcount","colcount"]) &&
        safeControlText(control.label,160) && control.label.trim().length>0 &&
        typeof control.disabled==="boolean" && typeof control.multiselectable==="boolean" &&
        Number.isInteger(control.rowcount) && control.rowcount>=1 && control.rowcount<=4096 &&
        Number.isInteger(control.colcount) && control.colcount>=1 && control.colcount<=256 &&
        typeof control.group==="string" && /^tgr_[1-9][0-9]{0,3}$/.test(control.group);
      if(control.kind==="treegridrow") return exact(["kind","group","rowindex","level","expanded","expandable","selected","disabled","colcount"]) &&
        typeof control.group==="string" && /^tgr_[1-9][0-9]{0,3}$/.test(control.group) &&
        Number.isInteger(control.rowindex) && control.rowindex>=1 && control.rowindex<=4096 &&
        Number.isInteger(control.level) && control.level>=1 && control.level<=64 &&
        typeof control.expanded==="boolean" && typeof control.expandable==="boolean" &&
        (!control.expanded || control.expandable) && typeof control.selected==="boolean" &&
        typeof control.disabled==="boolean" && Number.isInteger(control.colcount) &&
        control.colcount>=1 && control.colcount<=256;
      const base=["kind","label","disabled","group"];
      const multi=exact(base) ? false : exact([...base,"multiselectable"]) && typeof control.multiselectable==="boolean"
        ? control.multiselectable : null;
      return multi!==null && control.kind==="listbox" &&
        safeControlText(control.label,160) && control.label.trim().length>0 &&
        typeof control.disabled==="boolean" && typeof control.group==="string" &&
        /^lb_[1-9][0-9]{0,3}$/.test(control.group);
    }
    if (tag==="button") {
      if (control.kind==="copy") return exact(["kind","label","text"]) &&
        safeControlText(control.label,80) && control.label.trim().length>0 &&
        safeControlText(control.text,150000,true) && control.text.length>0;
      if (control.kind==="tab") return exact(["kind","label","disabled","selected","group"]) &&
        safeControlText(control.label,160) && control.label.trim().length>0 &&
        typeof control.disabled==="boolean" && typeof control.selected==="boolean" &&
        typeof control.group==="string" && /^tg_[1-9][0-9]{0,3}$/.test(control.group);
      if (control.kind==="toggle") {
        const allowed=["kind","label","disabled","pressed"];
        if(control.role!==undefined)allowed.push("role");
        if(control.popup_kind!==undefined)allowed.push("popup_kind");
        return exact(allowed) && safeControlText(control.label,160) && control.label.trim().length>0 &&
          typeof control.disabled==="boolean" && typeof control.pressed==="boolean" &&
          (control.role===undefined || ["checkbox","switch","disclosure"].includes(control.role)) &&
          (control.popup_kind===undefined ||
            control.popup_kind==="dialog" && control.role==="disclosure");
      }
      if(control.kind==="listbox_option") {
        const base=["kind","label","disabled","selected","group"];
        const multi=exact(base) ? false : exact([...base,"multiselectable"]) && typeof control.multiselectable==="boolean"
          ? control.multiselectable : null;
        return multi!==null && safeControlText(control.label,160) && control.label.trim().length>0 &&
          typeof control.disabled==="boolean" && typeof control.selected==="boolean" &&
          typeof control.group==="string" && /^lb_[1-9][0-9]{0,3}$/.test(control.group);
      }
      if(control.kind==="treeitem") return exact(["kind","label","disabled","selected","expanded","expandable",
        "group","multiselectable","level","posinset","setsize"]) &&
        safeControlText(control.label,160) && control.label.trim().length>0 &&
        typeof control.disabled==="boolean" && typeof control.selected==="boolean" &&
        typeof control.expanded==="boolean" && typeof control.expandable==="boolean" &&
        (!control.expanded || control.expandable) && typeof control.multiselectable==="boolean" &&
        Number.isInteger(control.level) && control.level>=1 && control.level<=64 &&
        Number.isInteger(control.posinset) && control.posinset>=1 && control.posinset<=128 &&
        Number.isInteger(control.setsize) && control.setsize>=1 && control.setsize<=128 &&
        control.posinset<=control.setsize && typeof control.group==="string" && /^tr_[1-9][0-9]{0,3}$/.test(control.group);
      if(control.kind==="gridcell") return exact(["kind","label","disabled","selected","group","multiselectable","role","rowindex","colindex"]) &&
        safeControlText(control.label,160) && control.label.trim().length>0 &&
        typeof control.disabled==="boolean" && typeof control.selected==="boolean" &&
        typeof control.multiselectable==="boolean" && ["gridcell","rowheader","columnheader"].includes(control.role) &&
        Number.isInteger(control.rowindex) && control.rowindex>=1 && control.rowindex<=4096 &&
        Number.isInteger(control.colindex) && control.colindex>=1 && control.colindex<=256 &&
        typeof control.group==="string" && /^gr_[1-9][0-9]{0,3}$/.test(control.group);
      if(control.kind==="treegridcell") return exact(["kind","label","disabled","selected","group","multiselectable","role","rowindex","colindex"]) &&
        safeControlText(control.label,160) && control.label.trim().length>0 &&
        typeof control.disabled==="boolean" && typeof control.selected==="boolean" &&
        typeof control.multiselectable==="boolean" && ["gridcell","rowheader","columnheader"].includes(control.role) &&
        Number.isInteger(control.rowindex) && control.rowindex>=1 && control.rowindex<=4096 &&
        Number.isInteger(control.colindex) && control.colindex>=1 && control.colindex<=256 &&
        typeof control.group==="string" && /^tgr_[1-9][0-9]{0,3}$/.test(control.group);
      return control.kind==="action" && exact(["kind","label","disabled"]) &&
        safeControlText(control.label,160) && control.label.trim().length>0 &&
        typeof control.disabled==="boolean";
    }
    return false;
  }
  let renderSequence=0;
  function validateNode(value,depth,parentTag,counts,parentTabGroup=null,parentListboxGroup=null,parentListboxDisabled=false,parentListboxMultiselectable=false,parentDialogSourceId=null) {
    if (!value || typeof value !== "object" || Array.isArray(value) || depth > 64 || counts.nodes >= MAX_NODES) return false;
    counts.nodes += 1;
    const tag = value.tag;
    if (tag === "canvas_surface") {
      counts.rasters = (counts.rasters || 0) + 1;
      if(!Number.isInteger(value.width) || !Number.isInteger(value.height) ||
          value.width<2 || value.height<2 || value.width>4096 || value.height>4096 ||
          !Number.isInteger(value.surface_id) || value.surface_id<0 || value.surface_id>=4 ||
          !(counts.surfaceIds instanceof Set) || counts.surfaceIds.has(value.surface_id)) return false;
      counts.surfaceIds.add(value.surface_id);
      counts.rasterPixels=(counts.rasterPixels || 0)+value.width*value.height;
      return counts.rasterPixels<=12*1024*1024 && counts.rasters<=4 &&
        !MATH_TAGS.has(parentTag) && !SVG_TAGS.has(parentTag) &&
        !["select","option","input","button","img"].includes(parentTag) &&
        Object.keys(value).length===4;
    }
    if (tag === "canvas_raster") {
      counts.rasters = (counts.rasters || 0) + 1;
      if(!Number.isInteger(value.width) || !Number.isInteger(value.height) ||
        value.width<1 || value.height<1 || value.width>4096 || value.height>4096 ||
        (value.surface_id!==undefined && (!Number.isInteger(value.surface_id) || value.surface_id<0 || value.surface_id>=4 ||
          !(counts.surfaceIds instanceof Set) || counts.surfaceIds.has(value.surface_id)))) return false;
      if(value.surface_id!==undefined)counts.surfaceIds.add(value.surface_id);
      counts.rasterPixels=(counts.rasterPixels || 0)+value.width*value.height;
      const expected=value.surface_id===undefined?4:5;
      return counts.rasterPixels<=12*1024*1024 && counts.rasters <= 4 && !MATH_TAGS.has(parentTag) && !SVG_TAGS.has(parentTag) &&
        !["select","option","input","button","img"].includes(parentTag) &&
        Object.keys(value).length === expected &&
        typeof value.png === "string" && value.png.length <= 933336 &&
        value.png.startsWith("iVBORw0KGgo") && /^[A-Za-z0-9+/]+={0,2}$/.test(value.png);
    }
    if (typeof tag !== "string" || !SAFE_TAGS.has(tag)) return false;
    if (SVG_TAGS.has(parentTag) && !SVG_TAGS.has(tag)) return false;
    if (SVG_TAGS.has(tag) && !SVG_TAGS.has(parentTag) && tag !== "svg") return false;
    const allowed = new Set(["tag","text","children","style","media_index","intrinsic_width","intrinsic_height","source_sha256","attrs","math_attrs","col_span","row_span","href","control","interaction_id"]);
    if (Object.keys(value).some(key => !allowed.has(key))) return false;
    const controlRequired=["details","input","select","option","button"].includes(tag);
    if (controlRequired && value.control === undefined) return false;
    if (value.control !== undefined && !validControl(tag,value.control)) return false;
    if (value.control !== undefined && !controlRequired
        && !(tag==="div" && ["dialog","tablist","listbox","tree","grid","treegrid","treegridrow"].includes(value.control.kind))) return false;
    if (value.interaction_id !== undefined) {
      if (!(counts.interactionIds instanceof Set) || counts.interactionIds.has(value.interaction_id)) return false;
      counts.interactionIds.add(value.interaction_id);
      if (!["details","input","select","button"].includes(tag)
          || typeof value.interaction_id !== "string"
          || !/^nc_[1-9][0-9]{0,6}_[1-9][0-9]{0,3}$/.test(value.interaction_id)) return false;
      if (tag==="details" && value.control?.kind!=="disclosure") return false;
      if (tag==="input" && !["checkbox","radio","range","text"].includes(value.control?.kind)) return false;
      if (tag==="input" && value.control?.kind==="text" && value.interaction_id===undefined) return false;
      if (tag==="select" && value.control?.kind!=="select") return false;
      if (tag==="button" && !["tab","toggle","action","listbox_option","treeitem","gridcell","treegridcell"].includes(value.control?.kind)) return false;
    }
    let childTabGroup=parentTabGroup;
    let childListboxGroup=parentListboxGroup;
    let childListboxDisabled=parentListboxDisabled;
    let childListboxMultiselectable=parentListboxMultiselectable;
    let childDialogSourceId=parentDialogSourceId;
    if (value.control !== undefined) {
      // Copy text is the same adjacent code block already counted in the tree.
      counts.chars += (value.control.label || "").length;
      if(tag==="input" && value.control.kind==="text"){
        if(parentDialogSourceId!==value.control.dialog_source_id)return false;
        counts.chars += value.control.value.length;
      }
      if (counts.chars > MAX_TEXT) return false;
      if(tag==="input" && value.control.kind==="radio" && value.control.group.startsWith("aria:") && value.control.checked){
        if(counts.selectedAriaRadios.has(value.control.group))return false;
        counts.selectedAriaRadios.add(value.control.group);
      }
      if(tag==="button" && value.control.kind==="toggle" && value.control.popup_kind==="dialog"){
        if(value.interaction_id===undefined || counts.dialogTriggerIds.has(value.interaction_id))return false;
        counts.dialogTriggerIds.add(value.interaction_id);
      } else if(tag==="div" && value.control.kind==="dialog"){
        const triggerId=value.control.trigger_interaction_id;
        if(counts.dialogTriggerRefs.has(triggerId))return false;
        counts.dialogTriggerRefs.add(triggerId);
        childDialogSourceId=value.control.source_id;
      }
      if (tag==="div" && value.control.kind==="tablist") {
        const group=value.control.group;
        if (counts.tablistGroups.has(group)) return false;
        counts.tablistGroups.add(group);
        childTabGroup=group;
      } else if(tag==="div" && value.control.kind==="listbox"){
        const group=value.control.group;
        if(counts.listboxGroups.has(group))return false;
        counts.listboxGroups.add(group);
        childListboxGroup=group;
        childListboxDisabled=value.control.disabled;
        childListboxMultiselectable=value.control.multiselectable===true;
        counts.listboxMultiselectable.set(group,childListboxMultiselectable);
      } else if(tag==="div" && value.control.kind==="tree"){
        const group=value.control.group;
        if(counts.treeGroups.has(group))return false;
        counts.treeGroups.add(group);
        counts.treeMultiselectable.set(group,value.control.multiselectable===true);
      } else if(tag==="button" && value.control.kind==="treeitem"){
        const group=value.control.group;
        if(value.interaction_id===undefined)return false;
        counts.treeItemGroups.add(group);
        counts.treeItemCounts.set(group,(counts.treeItemCounts.get(group)||0)+1);
      } else if(tag==="div" && value.control.kind==="grid"){
        const group=value.control.group;
        if(counts.gridGroups.has(group))return false;
        counts.gridGroups.add(group);
        counts.gridMultiselectable.set(group,value.control.multiselectable===true);
      } else if(tag==="div" && value.control.kind==="treegrid"){
        const group=value.control.group;
        if(counts.treegridGroups.has(group))return false;
        counts.treegridGroups.add(group);
        counts.treegridMultiselectable.set(group,value.control.multiselectable===true);
      } else if(tag==="div" && value.control.kind==="treegridrow"){
        const group=value.control.group;
        counts.treegridRowGroups.add(group);
        counts.treegridRowCounts.set(group,(counts.treegridRowCounts.get(group)||0)+1);
        const position=group+":"+value.control.rowindex;
        if(counts.treegridRowPositions.has(position))return false;
        counts.treegridRowPositions.add(position);
      } else if(tag==="button" && value.control.kind==="treegridcell"){
        const group=value.control.group;
        if(value.interaction_id===undefined)return false;
        counts.treegridCellGroups.add(group);
        counts.treegridCellCounts.set(group,(counts.treegridCellCounts.get(group)||0)+1);
        const position=group+":"+value.control.rowindex+":"+value.control.colindex;
        if(counts.treegridPositions.has(position))return false;
        counts.treegridPositions.add(position);
      } else if(tag==="button" && value.control.kind==="gridcell"){
        const group=value.control.group;
        if(value.interaction_id===undefined)return false;
        counts.gridCellGroups.add(group);
        counts.gridCellCounts.set(group,(counts.gridCellCounts.get(group)||0)+1);
        const position=group+":"+value.control.rowindex+":"+value.control.colindex;
        if(counts.gridPositions.has(position))return false;
        counts.gridPositions.add(position);
      } else if(tag==="button" && value.control.kind==="listbox_option"){
        const group=value.control.group;
        if(parentListboxGroup!==group || value.interaction_id===undefined ||
            (value.control.multiselectable===true)!==parentListboxMultiselectable ||
            parentListboxDisabled && !value.control.disabled)return false;
        counts.listboxOptionGroups.add(group);
        if(value.control.selected){
          const selected=(counts.listboxSelected.get(group)||0)+1;
          if(!parentListboxMultiselectable && selected>1)return false;
          counts.listboxSelected.set(group,selected);
        }
      } else if (tag==="button" && value.control.kind==="tab") {
        const group=value.control.group;
        if (parentTabGroup!==group) return false;
        counts.tabControlGroups.add(group);
        const selected=(counts.tabSelected.get(group)||0)+(value.control.selected?1:0);
        if (selected>1) return false;
        counts.tabSelected.set(group,selected);
      }
    }
    if ((["details","select"].includes(tag) || tag==="div" && ["dialog","listbox","tree","grid","treegrid","treegridrow"].includes(value.control?.kind))
        && !Array.isArray(value.children)) return false;
    if (["input","select","button"].includes(tag) && value.text !== undefined) return false;
    if (["input","option","button"].includes(tag) && value.children !== undefined) return false;
    if (tag==="option" && (typeof value.text!=="string" || !value.text.trim())) return false;
    if (tag==="summary" && parentTag!=="details") return false;
    if (tag==="caption" && parentTag!=="table") return false;
    if (tag==="option" && parentTag!=="select") return false;
    if (value.href !== undefined && (tag !== "a" || !safeExternalLinkUrl(value.href))) return false;
    if (Object.prototype.hasOwnProperty.call(value,"attrs")) {
      if (!SVG_TAGS.has(tag) || !value.attrs || typeof value.attrs !== "object" || Array.isArray(value.attrs) || Object.keys(value.attrs).length > 24) return false;
      if (Object.entries(value.attrs).some(([key,item]) => !validSvgAttribute(key,item))) return false;
    }
    if (Object.prototype.hasOwnProperty.call(value,"math_attrs")) {
      if (!MATH_TAGS.has(tag) || !value.math_attrs || typeof value.math_attrs !== "object" ||
          Array.isArray(value.math_attrs) || Object.keys(value.math_attrs).length > 24) return false;
      if (Object.entries(value.math_attrs).some(([key,item]) => !validMathAttribute(tag,key,item))) return false;
    }
    if (tag === "img") {
      if (!Number.isInteger(value.media_index) || value.media_index < 0 || value.media_index >= 40) return false;
      const hasWidth = Object.prototype.hasOwnProperty.call(value,"intrinsic_width"), hasHeight = Object.prototype.hasOwnProperty.call(value,"intrinsic_height");
      if (hasWidth !== hasHeight) return false;
      if (hasWidth && (!Number.isInteger(value.intrinsic_width) || !Number.isInteger(value.intrinsic_height) ||
          value.intrinsic_width < 1 || value.intrinsic_width > 16384 || value.intrinsic_height < 1 || value.intrinsic_height > 16384)) return false;
      if (value.source_sha256 !== undefined && !/^[a-f0-9]{64}$/.test(value.source_sha256)) return false;
      if (value.text !== undefined || value.children !== undefined) return false;
    } else if (["media_index","intrinsic_width","intrinsic_height","source_sha256"].some(key => Object.prototype.hasOwnProperty.call(value,key))) return false;
    if (value.text !== undefined) {
      if (typeof value.text !== "string" || tag === "img" || (SVG_TAGS.has(tag) && !["text","tspan","title","desc"].includes(tag))) return false;
      counts.chars += value.text.length;
      if (counts.chars > MAX_TEXT) return false;
    }
    if (value.style !== undefined) {
      if (!value.style || typeof value.style !== "object" || Array.isArray(value.style) || Object.keys(value.style).length > 32) return false;
      if (Object.entries(value.style).some(([key,item]) => !validStyle(key,item,tag))) return false;
    }
    if (value.col_span !== undefined && (!["td","th"].includes(tag) || !Number.isInteger(value.col_span) || value.col_span < 2 || value.col_span > 256)) return false;
    if (value.row_span !== undefined && (!["td","th"].includes(tag) || !Number.isInteger(value.row_span) || (value.row_span !== 0 && value.row_span < 2) || value.row_span > 256)) return false;
    if (value.children !== undefined) {
      if (["img","hr","br","input","option","button"].includes(tag) || !Array.isArray(value.children) || value.children.length > 8192) return false;
      if (tag==="select" && (!value.children.length || value.children.length>64 || value.children.some(child=>child?.tag!=="option"))) return false;
      if(tag==="div" && value.control?.kind==="listbox" &&
          (!value.children.length || value.children.length>64 ||
            value.children.some(child=>child?.tag!=="button" || child?.control?.kind!=="listbox_option")))return false;
      if(tag==="div" && value.control?.kind==="tree" &&
          (!value.children.length || value.children.length>128 ||
            value.children.some(child=>child?.tag!=="button" || child?.control?.kind!=="treeitem")))return false;
      if(tag==="div" && value.control?.kind==="grid" &&
          (!value.children.length || value.children.length>128 ||
            value.children.some(child=>child?.tag!=="button" || child?.control?.kind!=="gridcell")))return false;
      if(tag==="div" && value.control?.kind==="treegrid" &&
          (!value.children.length || value.children.length>128 ||
            value.children.some(child=>child?.tag!=="div" || child?.control?.kind!=="treegridrow")))return false;
      if(tag==="div" && value.control?.kind==="treegridrow" &&
          (!value.children.length || value.children.length>256 ||
            value.children.some(child=>child?.tag!=="button" || child?.control?.kind!=="treegridcell")))return false;
      if (tag==="table" && value.children.filter(child=>child?.tag==="caption").length>1) return false;
      if (tag==="details" && (value.children.filter(child=>child?.tag==="summary").length>1 || (value.children.some(child=>child?.tag==="summary") && value.children[0]?.tag!=="summary"))) return false;
      for (const child of value.children) if (!validateNode(child,depth+1,tag,counts,childTabGroup,childListboxGroup,childListboxDisabled,childListboxMultiselectable,childDialogSourceId)) return false;
      if(tag==="div" && value.control?.kind==="tree"){
        const group=value.control.group;
        let selected=0;
        for(const child of value.children){
          const item=child?.control;
          if(child?.tag!=="button" || item?.kind!=="treeitem" || item.group!==group ||
              item.multiselectable!==value.control.multiselectable ||
              (value.control.disabled && !item.disabled))return false;
          if(item.selected)selected++;
        }
        counts.treeChildCounts.set(group,value.children.length);
        counts.treeSelected.set(group,selected);
        if(!value.control.multiselectable && selected>1)return false;
      }
      if(tag==="div" && value.control?.kind==="grid"){
        const group=value.control.group;
        let selected=0;
        for(const child of value.children){
          const cell=child?.control;
          if(child?.tag!=="button" || cell?.kind!=="gridcell" || cell.group!==group ||
              cell.multiselectable!==value.control.multiselectable || cell.rowindex>value.control.rowcount ||
              cell.colindex>value.control.colcount || (value.control.disabled && !cell.disabled))return false;
          if(cell.selected)selected++;
        }
        counts.gridChildCounts.set(group,value.children.length);
        if(!value.control.multiselectable && selected>1)return false;
      }
      if(tag==="div" && value.control?.kind==="treegridrow"){
        const row=value.control,group=row.group;
        let selected=0;
        for(const child of value.children){
          const cell=child?.control;
          if(child?.tag!=="button" || cell?.kind!=="treegridcell" || cell.group!==group ||
              cell.rowindex!==row.rowindex || cell.colindex>row.colcount ||
              cell.multiselectable!==counts.treegridMultiselectable.get(group) ||
              (row.disabled && !cell.disabled))return false;
          if(cell.selected)selected++;
        }
        counts.treegridRootCellCounts.set(group,(counts.treegridRootCellCounts.get(group)||0)+value.children.length);
        if(!counts.treegridMultiselectable.get(group) && selected>1)return false;
      }
      if(tag==="div" && value.control?.kind==="treegrid"){
        const grid=value.control,group=grid.group;
        let selected=0;
        for(const child of value.children){
          const row=child?.control;
          if(child?.tag!=="div" || row?.kind!=="treegridrow" || row.group!==group ||
              row.rowindex>grid.rowcount || row.colcount!==grid.colcount ||
              (grid.disabled && !row.disabled))return false;
          if(row.selected)selected++;
        }
        counts.treegridRootRowCounts.set(group,value.children.length);
        if(!grid.multiselectable && selected>1)return false;
      }
      if (tag==="select") {
        const selected=value.children.filter(child=>child.control?.selected===true);
        if (selected.length!==1 || selected[0].control.value!==value.control.selected) return false;
      }
    }
    return true;
  }
  function validateSnapshot(snapshot) {
    if (!snapshot || typeof snapshot !== "object" || Array.isArray(snapshot) || snapshot.version !== 1 ||
        !Number.isInteger(snapshot.revision) || snapshot.revision < 1 || snapshot.revision > 1000000 ||
        !["live-provisional","verified-final"].includes(snapshot.finality) ||
        !Array.isArray(snapshot.assets) || snapshot.assets.length > 40 ||
        !snapshot.assets.every(item => typeof item === "string" && item.length <= 2048) ||
        !Array.isArray(snapshot.files) || snapshot.files.length > 10) return false;
    const counts={
      nodes:0,chars:0,interactionIds:new Set(),surfaceIds:new Set(),
      dialogTriggerIds:new Set(),dialogTriggerRefs:new Set(),
      tablistGroups:new Set(),tabControlGroups:new Set(),tabSelected:new Map(),selectedAriaRadios:new Set(),
      listboxGroups:new Set(),listboxOptionGroups:new Set(),listboxSelected:new Map(),listboxMultiselectable:new Map(),
      treeGroups:new Set(),treeItemGroups:new Set(),treeItemCounts:new Map(),treeChildCounts:new Map(),
      treeSelected:new Map(),treeMultiselectable:new Map(),
      gridGroups:new Set(),gridCellGroups:new Set(),gridCellCounts:new Map(),gridChildCounts:new Map(),
      gridPositions:new Set(),gridMultiselectable:new Map(),
      treegridGroups:new Set(),treegridRowGroups:new Set(),treegridCellGroups:new Set(),
      treegridRowCounts:new Map(),treegridCellCounts:new Map(),treegridRootRowCounts:new Map(),
      treegridRootCellCounts:new Map(),treegridPositions:new Set(),treegridRowPositions:new Set(),
      treegridMultiselectable:new Map(),
    };
    if (!validateNode(snapshot.root,0,"",counts)) return false;
    return counts.tablistGroups.size===counts.tabControlGroups.size
      && [...counts.tablistGroups].every(group=>counts.tabControlGroups.has(group)
        && counts.tabSelected.get(group)===1)
      && counts.listboxGroups.size===counts.listboxOptionGroups.size
      && [...counts.listboxGroups].every(group=>counts.listboxOptionGroups.has(group)
        && (counts.listboxMultiselectable.get(group) || (counts.listboxSelected.get(group)||0)<=1))
      && counts.treeGroups.size===counts.treeItemGroups.size
      && [...counts.treeGroups].every(group=>counts.treeItemGroups.has(group)
        && counts.treeChildCounts.get(group)===counts.treeItemCounts.get(group))
      && counts.gridGroups.size===counts.gridCellGroups.size
      && [...counts.gridGroups].every(group=>counts.gridCellGroups.has(group)
        && counts.gridChildCounts.get(group)===counts.gridCellCounts.get(group))
      && counts.treegridGroups.size===counts.treegridRowGroups.size
      && counts.treegridGroups.size===counts.treegridCellGroups.size
      && [...counts.treegridGroups].every(group=>counts.treegridRowGroups.has(group)
        && counts.treegridCellGroups.has(group)
        && counts.treegridRootRowCounts.get(group)===counts.treegridRowCounts.get(group)
        && counts.treegridRootCellCounts.get(group)===counts.treegridCellCounts.get(group))
      && counts.dialogTriggerIds.size===counts.dialogTriggerRefs.size
      && [...counts.dialogTriggerRefs].every(id=>counts.dialogTriggerIds.has(id));
  }
  function bindNativeInteraction(element,value,context,eventName,action,readValue,restoreValue,onAccepted=null) {
    const interactionId = String(value?.interaction_id || "");
    if (!interactionId || typeof context?.onInteraction !== "function") return false;
    let accepted = readValue();
    let pending = false;
    element.addEventListener(eventName, async () => {
      if (!isCurrentNativeRender(context)) return;
      if (pending) {
        try { restoreValue(accepted); } catch {}
        return;
      }
      const next = readValue();
      if (Object.is(next,accepted)) return;
      const previous = accepted;
      pending = true;
      element.setAttribute("aria-busy","true");
      try {
        const result = await context.onInteraction({
          interaction_id:interactionId,
          revision:context.revision,
          action,
          value:next,
        });
        if (!isCurrentNativeRender(context)) return;
        if (result?.ok !== true) throw new Error("native interaction was not acknowledged");
        accepted = next;
        if (typeof onAccepted==="function") onAccepted(next);
        element.removeAttribute?.("aria-invalid");
        if (result?.persisted === false) {
          element.setAttribute("title","操作已同步到 Worker，但服务器尚未确认持久化");
        } else {
          element.removeAttribute?.("title");
        }
      } catch (_) {
        if (!isCurrentNativeRender(context)) return;
        try { restoreValue(previous); } catch {}
        element.setAttribute("aria-invalid","true");
        element.setAttribute("title","同步失败，请重试");
      } finally {
        pending = false;
        if (isCurrentNativeRender(context)) element.removeAttribute?.("aria-busy");
      }
    });
    return true;
  }

  function bindRadioInteraction(element,value,context) {
    const group=element.name;
    if(!context.radioMembers.has(group))context.radioMembers.set(group,new Set());
    const members=context.radioMembers.get(group);
    members.add(element);
    const interactionId=String(value?.interaction_id || "");
    if(!interactionId || typeof context.onInteraction!=="function")return false;
    const reconcile=()=>{
      const accepted=context.radioSelection.get(group);
      for(const member of members)member.checked=member===accepted;
    };
    element.addEventListener("change",async()=>{
      if (!isCurrentNativeRender(context)) return;
      // The browser unchecks siblings before firing change. Restore the last
      // acknowledged selection while a request is pending, even on siblings.
      if(context.pendingRadioGroups.has(group) || !element.checked
          || context.radioSelection.get(group)===element){
        reconcile();
        return;
      }
      context.pendingRadioGroups.add(group);
      element.setAttribute("aria-busy","true");
      reconcile();
      try{
        const result=await context.onInteraction({
          interaction_id:interactionId,revision:context.revision,
          action:"set_checked",value:true,
        });
        if (!isCurrentNativeRender(context)) return;
        if(result?.ok!==true)throw new Error("native radio action was not acknowledged");
        context.radioSelection.set(group,element);
        element.removeAttribute?.("aria-invalid");
        if(result.persisted===false)
          element.setAttribute("title","操作已同步到 Worker，但服务器尚未确认持久化");
        else element.removeAttribute?.("title");
      }catch(_){
        if (!isCurrentNativeRender(context)) return;
        element.setAttribute("aria-invalid","true");
        element.setAttribute("title","同步失败，请重试");
      }finally{
        if (isCurrentNativeRender(context)) reconcile();
        context.pendingRadioGroups.delete(group);
        if (isCurrentNativeRender(context)) element.removeAttribute?.("aria-busy");
      }
    });
    return true;
  }

  function bindTabInteraction(element,value,context) {
    const interactionId=String(value?.interaction_id || "");
    const control=value?.control || {};
    const group=String(control.group || "");
    if (control.selected && group) context.tabSelection.set(group,element);
    if (!interactionId || typeof context?.onInteraction!=="function") return false;
    element.addEventListener("click",async()=>{
      if (!isCurrentNativeRender(context)) return;
      // All siblings share one upstream selected tab and snapshot revision.
      // Do not dispatch a second selection until the first ACK settles.
      if (context.pendingTabGroups.has(group) || element.getAttribute("aria-selected")==="true") return;
      context.pendingTabGroups.add(group);
      element.setAttribute("aria-busy","true");
      try {
        const result=await context.onInteraction({
          interaction_id:interactionId,
          revision:context.revision,
          action:"set_selected",
          value:true,
        });
        if (!isCurrentNativeRender(context)) return;
        if (result?.ok!==true) throw new Error("native tab action was not acknowledged");
        const previous=context.tabSelection.get(group);
        if (previous && previous!==element) {
          previous.setAttribute("aria-selected","false");
          previous.tabIndex=-1;
        }
        element.setAttribute("aria-selected","true");
        element.tabIndex=0;
        context.tabSelection.set(group,element);
        element.removeAttribute?.("aria-invalid");
        if (result?.persisted===false) {
          element.setAttribute("title","标签已同步到 Worker，但服务器尚未确认持久化");
        } else {
          element.removeAttribute?.("title");
        }
      } catch (_) {
        if (!isCurrentNativeRender(context)) return;
        element.setAttribute("aria-invalid","true");
        element.setAttribute("title","标签切换同步失败，请重试");
      } finally {
        context.pendingTabGroups.delete(group);
        if (isCurrentNativeRender(context)) element.removeAttribute?.("aria-busy");
      }
    });
    return true;
  }

  function bindListboxOptionInteraction(element,value,context) {
    const interactionId=String(value?.interaction_id || "");
    const control=value?.control || {};
    const group=String(control.group || "");
    const multiselectable=control.multiselectable===true;
    if(control.selected && group && !multiselectable)context.listboxSelection.set(group,element);
    if(!interactionId || typeof context?.onInteraction!=="function")return false;
    element.addEventListener("click",async()=>{
      if (!isCurrentNativeRender(context)) return;
      const current=element.getAttribute("aria-selected")==="true";
      if(context.pendingListboxGroups.has(group) || element.disabled || (!multiselectable && current))return;
      const next=multiselectable?!current:true;
      context.pendingListboxGroups.add(group);
      element.setAttribute("aria-busy","true");
      try{
        const result=await context.onInteraction({
          interaction_id:interactionId,revision:context.revision,
          action:"set_selected",value:next,
        });
        if (!isCurrentNativeRender(context)) return;
        if(result?.ok!==true)throw new Error("native listbox option was not acknowledged");
        if(multiselectable){
          element.setAttribute("aria-selected",String(next));
          element.tabIndex=0;
        }else{
          const previous=context.listboxSelection.get(group);
          if(previous && previous!==element){
            previous.setAttribute("aria-selected","false");
            previous.tabIndex=-1;
          }
          element.setAttribute("aria-selected","true");
          element.tabIndex=0;
          context.listboxSelection.set(group,element);
        }
        element.removeAttribute?.("aria-invalid");
        if(result.persisted===false)
          element.setAttribute("title","选项已同步到 Worker，但服务器尚未确认持久化");
        else element.removeAttribute("title");
      }catch(_){
        if (!isCurrentNativeRender(context)) return;
        element.setAttribute("aria-invalid","true");
        element.setAttribute("title","选项同步失败，请重试");
      }finally{
        context.pendingListboxGroups.delete(group);
        if (isCurrentNativeRender(context)) element.removeAttribute?.("aria-busy");
      }
    });
    return true;
  }

  function bindNativeTreeKeyboardNavigation(root){
    if(root.__nativeTreeKeyboardBound)return;
    root.__nativeTreeKeyboardBound=true;
    root.addEventListener("keydown",event=>{
      if(root.getAttribute("aria-disabled")==="true")return;
      const items=Array.from(root.querySelectorAll(".native-tree-item")).filter(item=>!item.disabled);
      if(!items.length)return;
      const current=event.target?.closest?.(".native-tree-item")||null;
      const index=current?items.indexOf(current):-1;
      let target=null,activate=false;
      if(event.key==="ArrowDown")target=items[index<0?0:Math.min(items.length-1,index+1)];
      else if(event.key==="ArrowUp")target=items[index<0?items.length-1:Math.max(0,index-1)];
      else if(event.key==="Home")target=items[0];
      else if(event.key==="End")target=items[items.length-1];
      else if(event.key==="ArrowRight"){
        if(!current)target=items[0];
        else if(current.getAttribute("aria-expanded")==="false")activate=true;
        else {
          const level=Number(current.getAttribute("aria-level")||1);
          target=items.slice(index+1).find(item=>Number(item.getAttribute("aria-level")||1)>level)||null;
        }
      } else if(event.key==="ArrowLeft"){
        if(!current)return;
        if(current.getAttribute("aria-expanded")==="true")activate=true;
        else {
          const level=Number(current.getAttribute("aria-level")||1);
          target=items.slice(0,index).reverse().find(item=>Number(item.getAttribute("aria-level")||1)<level)||null;
        }
      } else if(event.key==="Enter"||event.key===" "){
        if(current)activate=true;else target=items[0];
      } else return;
      if(!target&&!activate)return;
      event.preventDefault?.();
      if(activate&&current){current.click();return;}
      root.tabIndex=-1;
      for(const item of items)item.tabIndex=item===target?0:-1;
      target?.focus?.();
    });
  }

  function bindNativeGridKeyboardNavigation(root){
    if(root.__nativeGridKeyboardBound)return;
    root.__nativeGridKeyboardBound=true;
    root.addEventListener("keydown",event=>{
      if(root.getAttribute("aria-disabled")==="true")return;
      const cells=Array.from(root.querySelectorAll(".native-grid-cell")).filter(cell=>!cell.disabled);
      if(!cells.length)return;
      const current=event.target?.closest?.(".native-grid-cell")||null;
      const rowOf=cell=>Number(cell.getAttribute("aria-rowindex")||0);
      const colOf=cell=>Number(cell.getAttribute("aria-colindex")||0);
      const ordered=[...cells].sort((a,b)=>rowOf(a)-rowOf(b)||colOf(a)-colOf(b));
      const index=current?ordered.indexOf(current):-1;
      let target=null,activate=false;
      const row=index>=0?rowOf(current):0;
      const col=index>=0?colOf(current):0;
      const rowCells=targetRow=>ordered.filter(cell=>rowOf(cell)===targetRow);
      const nearest=(list,targetCol)=>list.sort((a,b)=>Math.abs(colOf(a)-targetCol)-Math.abs(colOf(b)-targetCol)||colOf(a)-colOf(b))[0]||null;
      if(event.key==="ArrowRight")target=index<0?ordered[0]:rowCells(row).filter(cell=>colOf(cell)>col).sort((a,b)=>colOf(a)-colOf(b))[0]||null;
      else if(event.key==="ArrowLeft")target=index<0?ordered[ordered.length-1]:rowCells(row).filter(cell=>colOf(cell)<col).sort((a,b)=>colOf(b)-colOf(a))[0]||null;
      else if(event.key==="ArrowDown"){
        if(index<0)target=ordered[0];
        else {const nextRow=ordered.map(rowOf).filter(value=>value>row).sort((a,b)=>a-b)[0];target=nextRow?nearest(rowCells(nextRow),col):null;}
      } else if(event.key==="ArrowUp"){
        if(index<0)target=ordered[ordered.length-1];
        else {const previousRows=ordered.map(rowOf).filter(value=>value<row).sort((a,b)=>b-a);target=previousRows.length?nearest(rowCells(previousRows[0]),col):null;}
      } else if(event.key==="Home")target=event.ctrlKey||event.metaKey?ordered[0]:(index<0?ordered[0]:rowCells(row)[0]||null);
      else if(event.key==="End")target=event.ctrlKey||event.metaKey?ordered[ordered.length-1]:(index<0?ordered[ordered.length-1]:rowCells(row).slice(-1)[0]||null);
      else if(event.key==="Enter"||event.key===" "){if(current)activate=true;else target=ordered[0];}
      else return;
      if(!target&&!activate)return;
      event.preventDefault?.();
      if(activate&&current){current.click();return;}
      root.tabIndex=-1;
      for(const cell of ordered)cell.tabIndex=cell===target?0:-1;
      target?.focus?.();
    });
  }
  function bindNativeTreeGridKeyboardNavigation(root){
    if(root.__nativeTreeGridKeyboardBound)return;
    root.__nativeTreeGridKeyboardBound=true;
    root.addEventListener("keydown",event=>{
      if(root.getAttribute("aria-disabled")==="true")return;
      const rows=Array.from(root.querySelectorAll(".native-treegrid-row"));
      const cells=rows.flatMap(row=>Array.from(row.querySelectorAll(".native-treegrid-cell")).map(cell=>({row,cell})))
        .filter(item=>!item.cell.disabled);
      if(!cells.length)return;
      const current=event.target?.closest?.(".native-treegrid-cell")||null;
      const currentIndex=cells.findIndex(item=>item.cell===current);
      const row=current?.closest?.(".native-treegrid-row")||null;
      const rowIndex=rows.indexOf(row);
      const levelOf=item=>Number(item.row.getAttribute("aria-level")||1);
      const colOf=item=>Number(item.cell.getAttribute("aria-colindex")||1);
      let target=null,activate=false;
      const rowCells=targetRow=>cells.filter(item=>item.row===targetRow);
      const nearestCell=(targetRow,targetCol)=>rowCells(targetRow).sort((a,b)=>
        Math.abs(colOf(a)-targetCol)-Math.abs(colOf(b)-targetCol)||colOf(a)-colOf(b))[0]||null;
      if(event.key==="ArrowDown"){
        if(currentIndex<0)target=cells[0];
        else {const nextRow=rows[rowIndex+1]||null;target=nextRow?nearestCell(nextRow,colOf(cells[currentIndex])):null;}
      } else if(event.key==="ArrowUp"){
        if(currentIndex<0)target=cells[cells.length-1];
        else {const previousRow=rows[rowIndex-1]||null;target=previousRow?nearestCell(previousRow,colOf(cells[currentIndex])):null;}
      }
      else if(event.key==="ArrowRight"){
        if(!row)target=cells[0];
        else if(row.getAttribute("aria-expanded")==="false")activate=true;
        else {
          const nextRow=rows.slice(rowIndex+1).find(item=>Number(item.getAttribute("aria-level")||1)>levelOf({row}));
          if(nextRow)target=cells.find(item=>item.row===nextRow && colOf(item)>=(currentIndex>=0?colOf(cells[currentIndex]):1))||cells.find(item=>item.row===nextRow)||null;
        }
      } else if(event.key==="ArrowLeft"){
        if(!row)return;
        if(row.getAttribute("aria-expanded")==="true")activate=true;
        else {
          const parentRow=rows.slice(0,rowIndex).reverse().find(item=>Number(item.getAttribute("aria-level")||1)<Number(row.getAttribute("aria-level")||1));
          if(parentRow)target=cells.find(item=>item.row===parentRow && colOf(item)>=(currentIndex>=0?colOf(cells[currentIndex]):1))||cells.find(item=>item.row===parentRow)||null;
        }
      } else if(event.key==="Home")target=event.ctrlKey||event.metaKey?cells[0]:(row?cells.find(item=>item.row===row):cells[0]);
      else if(event.key==="End")target=event.ctrlKey||event.metaKey?cells[cells.length-1]:(row?cells.filter(item=>item.row===row).slice(-1)[0]:cells[cells.length-1]);
      else if(event.key==="Enter"||event.key===" "){if(current)activate=true;else target=cells[0];}
      else return;
      if(!target&&!activate)return;
      event.preventDefault?.();
      if(activate&&current){current.click();return;}
      root.tabIndex=-1;
      for(const item of cells)item.cell.tabIndex=item===target?0:-1;
      target?.cell.focus?.();
    });
  }

  function bindNativeActionInteraction(element,value,context) {
    const interactionId=String(value?.interaction_id || "");
    if(!interactionId || typeof context?.onInteraction!=="function") return false;
    let pending=false;
    element.addEventListener("click",async event=>{
      if (!isCurrentNativeRender(context)) return;
      event.preventDefault?.();
      if(pending) return;
      pending=true;
      element.setAttribute("aria-busy","true");
      try {
        const result=await context.onInteraction({
          interaction_id:interactionId,revision:context.revision,action:"activate",value:null,
        });
        if (!isCurrentNativeRender(context)) return;
        if(result?.ok!==true) throw new Error("native action was not acknowledged");
        element.removeAttribute?.("aria-invalid");
        if(result?.persisted===false) element.setAttribute("title","操作已同步到 Worker，但服务器尚未确认持久化");
        else element.removeAttribute?.("title");
      } catch (_) {
        if (!isCurrentNativeRender(context)) return;
        element.setAttribute("aria-invalid","true");
        element.setAttribute("title","操作同步失败，请重试");
      } finally {
        pending=false;
        if (isCurrentNativeRender(context)) element.removeAttribute?.("aria-busy");
      }
    });
    return true;
  }

  function bindToggleInteraction(element,value,context) {
    const interactionId=String(value?.interaction_id || "");
    const control=value?.control || {};
    if (!interactionId || typeof context?.onInteraction!=="function") return false;
    let accepted=control.pressed===true;
    let pending=false;
    element.addEventListener("click",async()=>{
      if (!isCurrentNativeRender(context)) return;
      if (pending) return;
      const next=!accepted;
      pending=true;
      element.setAttribute("aria-busy","true");
      try {
        const result=await context.onInteraction({
          interaction_id:interactionId,
          revision:context.revision,
          action:"set_pressed",
          value:next,
        });
        if (!isCurrentNativeRender(context)) return;
        if (result?.ok!==true) throw new Error("native toggle action was not acknowledged");
        accepted=next;
        if(control.role==="checkbox" || control.role==="switch")
          element.setAttribute("aria-checked",String(next));
        else if(control.role==="disclosure")element.setAttribute("aria-expanded",String(next));
        else element.setAttribute("aria-pressed",String(next));
        element.removeAttribute?.("aria-invalid");
        if (result?.persisted===false) {
          element.setAttribute("title","切换已同步到 Worker，但服务器尚未确认持久化");
        } else {
          element.removeAttribute?.("title");
        }
      } catch (_) {
        if (!isCurrentNativeRender(context)) return;
        element.setAttribute("aria-invalid","true");
        element.setAttribute("title","切换同步失败，请重试");
      } finally {
        pending=false;
        if (isCurrentNativeRender(context)) element.removeAttribute?.("aria-busy");
      }
    });
    return true;
  }

  // A snapshot contains computed Worker styles, including inherited colors and
  // viewport-specific dimensions. They are evidence, not the client's theme.
  // Keep SVG drawing colors and explicit MathML attributes; project HTML
  // surfaces onto the local theme so archived and streaming replies adapt
  // immediately when the user switches themes.
  const TEXT_FLOW_TAGS = new Set(["p","h1","h2","h3","h4","h5","h6","ul","ol","li","blockquote","pre"]);
  const FLOW_DIMENSIONS = new Set(["width","minWidth","maxWidth","height","minHeight","maxHeight","marginLeft","marginRight"]);
  const TABLE_TAGS = new Set(["table","thead","tbody","tr","th","td"]);
  const TABLE_GEOMETRY = new Set([...FLOW_DIMENSIONS,"whiteSpace","padding","marginTop","marginBottom","borderWidth","borderStyle","borderRadius","borderSpacing","borderCollapse","boxSizing","display"]);
  const SHELL_GEOMETRY = new Set([...FLOW_DIMENSIONS,"display","padding","marginTop","marginBottom","gap","rowGap","columnGap","gridTemplateColumns","flexDirection","flexWrap","alignItems","justifyContent","alignSelf","justifySelf","borderStyle","borderWidth","borderRadius","boxSizing","whiteSpace"]);
  // A captured editor often wraps one pre in multiple painted flex boxes
  // with a language chip and a viewport scroll action. Our own code card
  // owns that presentation. Keep mixed prose, widgets and media intact.
  function codeLayout(node,children,plainWrapper) {
    if(node.tag==="pre")return children.some(part=>part.interactive)?null:{pre:node};
    if(node.tag==="button" && node.control?.kind==="action" && node.interaction_id &&
       /^(?:run code|运行代码)$/i.test(String(node.control.label || "").trim()))
      return {toolbar:true,run:node};
    if(node.tag==="button" && (node.control?.kind==="copy" ||
       (node.control?.kind==="action" &&
        /^(?:scroll to (?:the )?(?:bottom|top)|滚动到(?:底部|顶部)|回到顶部|enable word wrap|disable word wrap|自动换行|取消换行)$/i.test(String(node.control.label || "").trim()))))
      return {toolbar:true};
    if(!plainWrapper && !(node.tag==="p" && !node.control && !node.interaction_id))return null;
    let label=(node.text || "").trim(), pre=null, toolbar=false, run=null;
    for(const child of children) {
      if(child.empty)continue;
      const part=child.code;
      if(!part || (part.pre && pre) || (part.label && (pre || label)))return null;
      if(part.run && (run || pre))return null;
      run ||= part.run;
      pre ||= part.pre;
      label ||= part.label;
      toolbar ||= part.toolbar;
    }
    if(label && (label.length>32 ||
      (/\s/.test(label) && !/^plain\s+text$/i.test(label)) ||
      !normalizeCodeLanguage(label)))return null;
    if(!plainWrapper && (pre || toolbar))return null;
    return {pre,label,toolbar,run};
  }
  // Inspect once per snapshot. A full-bleed Worker table shell may be a
  // flex column with a wide inner div and empty decoration siblings.
  // Only collapse wrappers that contain tables and no other semantic
  // content; never flatten a real grid, chart, tab, or interactive card.
  function classifyLayout(root) {
    const layouts=new WeakMap();
    function visit(node) {
      const children=(node.children || []).map(visit);
      const text=typeof node.text==="string" && node.text.trim()!=="";
      const plainWrapper=["div","span"].includes(node.tag) && !node.control && !node.interaction_id;
      const empty=plainWrapper && !text && children.every(item=>item.empty);
      const tables=node.tag==="table" ? 1 : children.reduce((sum,item)=>sum+item.tables,0);
      const tableShell=plainWrapper && !text && tables===1 &&
        children.every(item=>item.empty || item.tableOnly);
      const tableOnly=node.tag==="table" || tableShell;
      const column=node.style?.display==="flex" && node.style?.flexDirection==="column";
      const normalWrapper=plainWrapper && node.tag==="div" &&
        (!["flex","grid","inline-flex","inline-grid"].includes(node.style?.display) || column);
      const prose=tableOnly || (normalWrapper && children.every(item=>item.prose)) ||
        (["span","strong","em","del","s","a","br","hr","code",...TEXT_FLOW_TAGS].includes(node.tag) &&
          !node.control && children.every(item=>item.prose));
      const images=node.tag==='img'?1:children.reduce((sum,item)=>sum+item.images,0);
      const imageOnly=node.tag==='img'||(plainWrapper&&!text&&images===1&&children.every(item=>item.empty||item.imageOnly));
      const imagePresentation=imageOnly && (hasExplicitImageSlot(node) || children.some(item=>item.imagePresentation));
      const interactive=Boolean(node.interaction_id || node.control || children.some(part=>part.interactive));
      const code=codeLayout(node,children,plainWrapper);
      const info={empty,tables,tableOnly,tableShell,prose,images,imageOnly,imagePresentation,code,interactive};
      layouts.set(node,info);
      return info;
    }
    visit(root);
    return layouts;
  }
  // Polling and rendering must agree for archived snapshots as well as new ones.
  function codeCardFilter(root) {
    const layouts=classifyLayout(root);
    return node=>{
      const card=layouts.get(node)?.code;
      return Boolean(card?.pre && !card.run);
    };
  }
  // Computed grid tracks are Worker-viewport pixels, not responsive CSS.
  // Preserve the column count and relative proportions at client width.
  function responsiveGridColumns(value) {
    const tracks=value.match(/minmax\([^)]*\)|[^\s]+/g) || [];
    return tracks.map(track => {
      const fixed=track.match(/^(\d+(?:\.\d+)?)(px|%)$/);
      return fixed ? "minmax(0,"+Math.max(0.01,Number(fixed[1]))+"fr)" : "minmax(0,1fr)";
    }).join(" ");
  }
  function responsivePadding(value) {
    const parts=value.split(/\s+/);
    const [top,right=top,bottom=top,left=right]=parts;
    // Full-bleed Worker wrappers may have hundreds of pixels of inset.
    // Limit horizontal insets without changing ordinary card padding.
    return [top,"min("+right+", 5%)",bottom,"min("+left+", 5%)"]
      .map(item=>item.replace(/min\(0, 5%\)/g,"0")).join(" ");
  }
  function hasExplicitImageSlot(value) {
    const style=value?.style || {};
    const aligned=style.marginLeft==="auto" || style.marginRight==="auto" ||
      ["center","end","flex-end"].includes(style.alignSelf) ||
      ["center","end","flex-end"].includes(style.justifySelf);
    if(value.tag==="img")return Boolean(aligned || style.display==="inline-block" ||
      (style.aspectRatio && style.aspectRatio!=="auto") ||
      (style.objectFit && !["contain","fill"].includes(style.objectFit)));
    return Boolean(aligned || (style.aspectRatio && style.aspectRatio!=="auto") ||
      ["hidden","clip"].includes(style.overflow) ||
      ["grid","inline-grid","inline-flex"].includes(style.display) ||
      (style.display==="flex" && (["center","end","flex-end"].includes(style.alignItems) ||
        ["center","end","flex-end"].includes(style.justifyContent))));
  }
  function nativeNodeHasPresentation(value) {
    const style=value?.style && typeof value.style==="object" ? value.style : {};
    const borderWidth=Number.parseFloat(String(style.borderWidth || "0"));
    const hasBackground=Boolean(style.backgroundColor);
    const hasBorder=Number.isFinite(borderWidth) && borderWidth>0 && Boolean(style.borderColor);
    const hasPadding=typeof style.padding==="string"
      && style.padding.split(/\s+/).some(part=>Number.parseFloat(part)>0);
    // Root wrappers are flattened only when they carry no visible surface,
    // meaningful inset, authored foreground color, or authored typography.
    return hasBackground || hasBorder || hasPadding
      || style.colorSource==="authored" || style.typographySource==="authored";
  }

  function isWorkerViewportEnvelope(value,depth) {
    if(depth!==0 || value?.tag!=="div" || value.control || value.interaction_id) return false;
    const style=value.style && typeof value.style==="object" ? value.style : {};
    if(style.colorSource==="authored" || style.typographySource==="authored") return false;
    const children=Array.isArray(value.children) ? value.children : [];
    if(children.length<2) return false;
    const number=key=>Number.parseFloat(String(style[key] || "0")) || 0;
    const wide=number("width")>=900 || number("maxWidth")>=1100;
    const offset=number("marginLeft")>=100 || number("marginRight")>=100;
    const oversizedPadding=String(style.padding || "").split(/\s+/).some(part=>(Number.parseFloat(part)||0)>=48);
    const rowShell=style.display==="flex" && style.flexDirection==="row";
    return (wide && (offset || oversizedPadding || rowShell || number("height")>=50)) ||
      (rowShell && oversizedPadding) || (offset && children.length>=2);
  }

  function applyCapturedStyle(element,value,depth,context) {
    const tag=value.tag;
    const layout=context.layouts.get(value);
    const shell=layout?.tableShell;
    const hasPresentation=nativeNodeHasPresentation(value);
    // Large measured Worker viewport wrappers are not authored answer cards:
    // discard their fixed geometry and shell decoration, retaining inner cards.
    const envelope=depth===0 && tag==="div" && !value.control && !value.interaction_id
      && (!hasPresentation || isWorkerViewportEnvelope(value,depth));
    const standaloneImageShell=layout?.imageOnly && tag!=='img' && !context.inMediaGrid && !context.inImageSlot && !layout.imagePresentation && !hasPresentation;
    const layoutContainer=tag==="div" && !shell && !envelope;
    const flow=TEXT_FLOW_TAGS.has(tag) || (tag==="div" && (depth===0 || layout?.prose));
    // Inline-block citation/text fragments also inherit measured Worker
    // widths. Treat plain text spans as flow, regardless of their display.
    const inlineText=["span","strong","em","del","s","a"].includes(tag) && layout?.prose;
    if (envelope) element.className="native-reply-flow";
    else if (shell) element.className="native-table-shell";
    else if (layoutContainer) element.className=layout?.prose ? "native-prose-flow native-layout-container" : "native-layout-container";
    if(standaloneImageShell) element.className=(element.className+' native-standalone-image-shell').trim();
    for (const [key,item] of Object.entries(value.style || {})) {
      if (!validStyle(key,item,tag)) continue;
      if (key==="colorSource" || key==="typographySource" || envelope) continue;
      // Worker capture omits inherited text colors and transparent fills.
      // Preserve all remaining validated authored foreground, surface and border colors.
      if (shell && SHELL_GEOMETRY.has(key)) continue;
      // Preserve the source image's rendered size as a responsive ceiling.
      // The Worker pixel width is never replayed as a fixed width: min() lets
      // the image shrink with its grid cell/message column without growing
      // beyond the original slot in a wider client viewport.
      if (tag==="img" && key==="maxWidth") {
        element.style.maxWidth="min(100%, "+item+")";
        continue;
      }
      if (tag==="img" && ["width","minWidth","height","minHeight","maxHeight"].includes(key)) continue;
      // Card contents must grow with wrapping and fonts. Retain the card's
      // real border and layout, never its frozen Worker viewport height.
      if (layoutContainer && ["height","minHeight","maxHeight","minWidth","maxWidth","marginLeft","marginRight","boxSizing"].includes(key)) continue;
      if (layoutContainer && key==="gridTemplateColumns") {
        element.style[key]=responsiveGridColumns(item);
        continue;
      }
      if (layoutContainer && key==="padding" && !layout?.prose) {
        element.style[key]=responsivePadding(item);
        continue;
      }
      const authoredColor=value.style?.colorSource==="authored";
      const authoredTypography=value.style?.typographySource==="authored";
      if ((flow || inlineText) && key==="color" && item===context.replyPalette?.color && !authoredColor) continue;
      if ((tag==="td" || tag==="th") && key==="color" && !authoredColor &&
          (item===context.replyPalette?.color || ["#000","#000000","black","rgb(0,0,0)","rgba(0,0,0,1)"].includes(
            typeof item==="string" ? item.trim().toLowerCase().replace(/\s+/g,"") : ""))) continue;
      if ((flow || inlineText) && FLOW_DIMENSIONS.has(key)) continue;
      if ((flow || inlineText) && tag!=="pre" && key==="whiteSpace" && item==="nowrap") continue;
      // Inherited Worker viewport pixels are omitted at capture time. Preserve
      // explicit or component-authored typography so native text hierarchy,
      // compact labels and card typography survive the round trip.
      if (layout?.prose && ["fontSize","lineHeight","letterSpacing"].includes(key) && !authoredTypography) continue;
      if (layout?.prose && ["p","ul","ol","li","h1","h2","h3","h4","blockquote","pre"].includes(tag) &&
          ["marginTop","marginBottom"].includes(key)) continue;
      if (tag==="pre" && ["whiteSpace","wordBreak","overflowWrap","padding","boxSizing"].includes(key)) continue;
      if (tag==="div" && layout?.prose && key==="padding" && !hasPresentation) continue;
      if (tag==="div" && layout?.prose && ["boxSizing","alignSelf","justifySelf","whiteSpace"].includes(key)) continue;
      // A prose-shaped DIV can still be a real native card. Preserve its
      // inset when the captured node carries its own presentation.
      if (TABLE_TAGS.has(tag) && TABLE_GEOMETRY.has(key)) continue;
      element.style[key]=item;
    }
  }

  function nativeElementText(node) {
    if(!node || typeof node!=="object")return "";
    if(node.nodeType===3)return String(node.textContent || "");
    // Explicit BR nodes are visual line breaks but have no textContent.
    // Preserve them in the local code copy without normalizing literal
    // whitespace, adding block-element separators, or copying toolbar text.
    if(String(node.tagName || "").toLowerCase()==="br")return "\n";
    return Array.from(node.childNodes || []).map(nativeElementText).join("");
  }
  function nativeSnapshotText(value) {
    if (!value || typeof value !== "object") return "";
    // Match preformatted rendered text for language inference as well.
    if(value.tag==="br")return "\n";
    return (typeof value.text === "string" ? value.text : "") +
      (value.children || []).map(nativeSnapshotText).join("");
  }
  function nativePreCount(value) {
    if (!value || typeof value !== "object") return 0;
    return (value.tag === "pre" ? 1 : 0) +
      (value.children || []).reduce((total,child)=>total+nativePreCount(child),0);
  }
  function nativeTextOutsidePre(value,inPre=false) {
    if (!value || typeof value !== "object") return "";
    const inside = inPre || value.tag === "pre";
    const own = !inside && typeof value.text === "string" ? value.text : "";
    return own + (value.children || []).map(child=>nativeTextOutsidePre(child,inside)).join("");
  }
  function nativeLanguageLabel(value) {
    if (!value || !["p","div","span"].includes(value.tag) || value.control || value.interaction_id) return "";
    const text = nativeSnapshotText(value).trim();
    if (!text || text.length > 32) return "";
    return normalizeCodeLanguage(text);
  }
  function preferredNativeCodeLanguage(primary,inherited) {
    const first=normalizeCodeLanguage(primary || "");
    const fallback=normalizeCodeLanguage(inherited || "");
    // ChatGPT sometimes nests a generic "Plain text" toolbar chip inside a
    // code block that already has a more specific outer language label.
    // The specific label wins; otherwise the inner chip creates a duplicate
    // "Python" + "Plain text" toolbar and can downgrade syntax highlighting.
    if(first==="plain" && fallback && fallback!=="plain")return inherited;
    return primary || inherited || "";
  }
  function cHintMatchesAmbiguousInclude(source,hint,detected) {
    // #include alone is ambiguous between C and C++. Retain a captured C
    // label only without independent C++ syntax evidence.
    return hint==="c" && detected==="cpp" && /^\s*#include\s*[<"]/m.test(source) &&
      !/\b(?:std\s*::|namespace\s+\w+|class\s+\w+|template\s*<|nullptr|constexpr|noexcept|decltype\s*\()/m.test(source);
  }
  function nativeCodeLanguageForNode(value,hint="") {
    const pending=[value];
    while(pending.length){
      const current=pending.pop();
      if(!current || typeof current!=="object")continue;
      if(current.tag==="pre"){
        const source=nativeSnapshotText(current),detected=codeLanguage(source,"");
        return cHintMatchesAmbiguousInclude(source,hint,detected)?hint:detected;
      }
      pending.push(...(current.children || []));
    }
    return "";
  }
  function displayNativeCodeLanguage(value) {
    const language=normalizeCodeLanguage(value) || String(value || "").trim();
    const labels={
      python:"Python","javascript":"JavaScript",typescript:"TypeScript",tsx:"TSX",jsx:"JSX",
      shell:"Shell",sql:"SQL",json:"JSON",yaml:"YAML",toml:"TOML",html:"HTML",xml:"XML",
      css:"CSS",diff:"Diff",go:"Go",rust:"Rust",java:"Java",csharp:"C#",c:"C",cpp:"C++",
      php:"PHP",ruby:"Ruby",kotlin:"Kotlin",swift:"Swift",powershell:"PowerShell",
      dockerfile:"Dockerfile",graphql:"GraphQL",protobuf:"Protocol Buffers",ini:"INI",plain:"Plain text",
    };
    return labels[language] || language || "code";
  }
  function nativeCodeBlockElement(pre,language,source,run,interruptedPreview=false) {
    const wrapper=document.createElement("div");
    wrapper.className="native-code-block";
    const toolbar=document.createElement("div");
    toolbar.className="native-code-toolbar";
    const label=document.createElement("span");
    label.className="native-code-language";
    label.textContent=displayNativeCodeLanguage(language);
    const actions=document.createElement("div");
    actions.className="native-code-actions";
    const wrap=document.createElement("button");
    wrap.type="button";
    wrap.className="native-code-wrap-toggle";
    wrap.textContent="自动换行";
    wrap.setAttribute("aria-pressed","false");
    wrap.addEventListener("click",()=>{
      const enabled=String(pre.className || "").split(/\s+/).includes("native-code-wrap");
      pre.className=enabled?"native-code-pre":"native-code-pre native-code-wrap";
      wrap.textContent=enabled?"自动换行":"取消换行";
      wrap.setAttribute("aria-pressed",String(!enabled));
    });
    // The wrap toggle is local reading presentation, including for an
    // interrupted preview. An unverified preview must not synthesize copy,
    // Run, or separate citation actions.
    if(run && !interruptedPreview)actions.append(run);
    actions.append(wrap);
    if(!interruptedPreview){
      const copy=document.createElement("button");
      copy.type="button";
      copy.className="native-code-copy";
      copy.textContent="复制代码";
      copy.addEventListener("click",async()=>{
        try{
          if(typeof navigator==="undefined" || !navigator.clipboard?.writeText)throw new Error("clipboard unavailable");
          await navigator.clipboard.writeText(source);
          copy.textContent="已复制";
        }catch(_){copy.textContent="复制失败";}
      });
      actions.append(copy);
    }
    toolbar.append(label,actions);
    wrapper.append(toolbar,pre);
    return wrapper;
  }

  function createNode(value,snapshot,depth,context) {
    if (depth > 64) throw new Error("native tree depth exceeded");
    const tag = value.tag;
    const card=context.layouts.get(value)?.code;
    if(card?.pre && card.pre!==value){
      return createNode(card.pre,snapshot,depth+1,{...context,
        codeRunAction:card.run,
        codeLanguageHint:preferredNativeCodeLanguage(card.label,context.codeLanguageHint)});
    }
    // A source pill contains nested flex wrappers. The first matching
    // ancestor owns the whole chip; descendants must not attach a second,
    // partial set of links before the grouped "+N" label is processed.
    const sourceChip=context.sourceChipOwned ? null : sourceChipInfo(value,context.references);
    if(tag==="math"){
      const annotated=renderAnnotatedMath(value);
      if(annotated) return annotated;
    }
    let element;
    if (tag === "canvas_surface") {
      const index=Number.isInteger(value.surface_id)?value.surface_id:
        (Number.isInteger(context.canvasIndex)?context.canvasIndex:0);
      context.canvasIndex=Math.max(Number.isInteger(context.canvasIndex)?context.canvasIndex:0,index+1);
      const wrapper=document.createElement("div");
      wrapper.className="native-canvas-frame native-canvas-live-only";
      wrapper.style.aspectRatio=String(value.width)+" / "+String(value.height);
      const placeholder=document.createElement("div");
      placeholder.className="native-canvas-live-placeholder";
      placeholder.textContent="Canvas 实时画面正在等待可用帧";
      placeholder.setAttribute("role","img");
      placeholder.setAttribute("aria-label","ChatGPT 原生 Canvas 实时画面");
      const video=document.createElement("canvas");
      video.className="native-canvas-video-preview";
      video.setAttribute("data-native-frame-index",String(index));
      video.width=value.width;video.height=value.height;video.hidden=true;
      video.setAttribute("aria-label","ChatGPT 原生 Canvas 实时画面");
      wrapper.append(placeholder,video);
      return wrapper;
    }
    if (tag === "canvas_raster") {
      const index=Number.isInteger(value.surface_id)?value.surface_id:
        (Number.isInteger(context.canvasIndex)?context.canvasIndex:0);
      context.canvasIndex=Math.max(Number.isInteger(context.canvasIndex)?context.canvasIndex:0,index+1);
      const wrapper=document.createElement("div");
      wrapper.className="native-canvas-frame";
      const image=document.createElement("img");
      image.className="native-canvas-preview";
      image.src="data:image/png;base64,"+value.png;
      image.alt="ChatGPT 原生 Canvas 静态快照";
      image.width=value.width;image.height=value.height;
      image.style.maxWidth="100%";image.style.height="auto";
      image.loading="lazy";image.decoding="async";
      const video=document.createElement("canvas");
      video.className="native-canvas-video-preview";
      video.setAttribute("data-native-frame-index",String(index));
      video.width=value.width;video.height=value.height;video.hidden=true;
      video.setAttribute("aria-label","ChatGPT 原生 Canvas 实时画面");
      wrapper.append(image,video);
      return wrapper;
    }
    if (SVG_TAGS.has(tag)) element = document.createElementNS(SVG_NS,tag === "clippath" ? "clipPath" : tag);
    else if (tag==="button" && value.control?.kind==="copy") {
      element=document.createElement("button");
      element.type="button";
      element.className="native-copy-control";
      element.textContent=value.control.label;
      applyCapturedStyle(element,value,depth,context);
      element.addEventListener?.("click",()=>{
        const clipboard=globalThis.navigator?.clipboard;
        if (!clipboard?.writeText) {
          element.textContent="无法访问剪贴板";
          return;
        }
        Promise.resolve(clipboard.writeText(value.control.text)).then(()=>{
          element.textContent="已复制";
          element.setAttribute("aria-label","已复制");
        }).catch(()=>{
          element.textContent="复制失败";
        });
      });
      return element;
    } else if(tag==="button" && value.control?.kind==="treeitem"){
      element=document.createElement("button");
      element.type="button";
      element.className="native-tree-item";
      const interactionAvailable=typeof context?.onInteraction==="function";
      const disabled=value.control.disabled || !interactionAvailable;
      element.disabled=disabled;
      element.textContent=value.control.label;
      element.setAttribute("role","treeitem");
      element.setAttribute("aria-label",value.control.label);
      element.setAttribute("aria-selected",String(value.control.selected));
      element.setAttribute("aria-disabled",String(disabled));
      element.setAttribute("aria-level",String(value.control.level));
      element.setAttribute("aria-posinset",String(value.control.posinset));
      element.setAttribute("aria-setsize",String(value.control.setsize));
      if(value.control.expandable)element.setAttribute("aria-expanded",String(value.control.expanded));
      element.tabIndex=disabled?-1:(value.control.selected?0:-1);
      applyCapturedStyle(element,value,depth,context);
      element.style.appearance="none";
      element.style.fontFamily=value.style?.fontFamily||"inherit";
      element.style.fontSize=value.style?.fontSize||"inherit";
      element.style.fontWeight=value.style?.fontWeight||"inherit";
      element.style.color=value.style?.color||"inherit";
      const treeBackground=value.style?.backgroundColor;
      element.style.backgroundColor=treeBackground && !["transparent","rgba(0, 0, 0, 0)","rgba(0,0,0,0)"].includes(String(treeBackground).toLowerCase())
        ? treeBackground : (value.control.selected?"rgba(127,127,127,0.16)":"transparent");
      element.style.border=value.style?.border||"0";
      element.style.borderRadius=value.style?.borderRadius||"6px";
      element.style.paddingBlock=value.style?.paddingBlock||"6px";
      element.style.paddingInlineEnd=value.style?.paddingInlineEnd||"8px";
      element.style.minHeight="32px";element.style.cursor=disabled?"default":"pointer";
      element.style.boxSizing="border-box";
      element.style.display="block";element.style.width="100%";element.style.textAlign="start";
      element.style.paddingInlineStart=String(Math.max(0,value.control.level-1)*16)+"px";
      bindNativeActionInteraction(element,value,context);
      return element;
    } else if(tag==="button" && value.control?.kind==="treegridcell"){
      element=document.createElement("button");
      element.type="button";
      element.className="native-treegrid-cell";
      const interactionAvailable=typeof context?.onInteraction==="function";
      const disabled=value.control.disabled || !interactionAvailable;
      element.disabled=disabled;
      element.textContent=value.control.label;
      element.setAttribute("role",value.control.role);
      element.setAttribute("aria-label",value.control.label);
      element.setAttribute("aria-disabled",String(disabled));
      element.setAttribute("aria-selected",String(value.control.selected));
      element.setAttribute("aria-rowindex",String(value.control.rowindex));
      element.setAttribute("aria-colindex",String(value.control.colindex));
      element.tabIndex=disabled?-1:(value.control.selected?0:-1);
      applyCapturedStyle(element,value,depth,context);
      element.style.appearance="none";
      element.style.fontFamily=value.style?.fontFamily||"inherit";
      element.style.fontSize=value.style?.fontSize||"inherit";
      element.style.fontWeight=value.style?.fontWeight||"inherit";
      element.style.color=value.style?.color||"inherit";
      element.style.backgroundColor=value.style?.backgroundColor||"transparent";
      element.style.border=value.style?.border||"1px solid rgba(127,127,127,0.28)";
      element.style.borderRadius=value.style?.borderRadius||"6px";
      element.style.padding=value.style?.padding||"6px 8px";
      element.style.minHeight="32px";element.style.cursor=disabled?"default":"pointer";
      element.style.boxSizing="border-box";
      element.style.width="100%";element.style.minWidth="0";element.style.textAlign="start";
      bindNativeActionInteraction(element,value,context);
      return element;
    } else if(tag==="button" && value.control?.kind==="gridcell"){
      element=document.createElement("button");
      element.type="button";
      element.className="native-grid-cell";
      const interactionAvailable=typeof context?.onInteraction==="function";
      const disabled=value.control.disabled || !interactionAvailable;
      element.disabled=disabled;
      element.textContent=value.control.label;
      element.setAttribute("role",value.control.role);
      element.setAttribute("aria-label",value.control.label);
      element.setAttribute("aria-rowindex",String(value.control.rowindex));
      element.setAttribute("aria-colindex",String(value.control.colindex));
      element.setAttribute("aria-selected",String(value.control.selected));
      element.setAttribute("aria-disabled",String(disabled));
      element.tabIndex=disabled?-1:(value.control.selected?0:-1);
      applyCapturedStyle(element,value,depth,context);
      element.style.appearance="none";
      element.style.fontFamily=value.style?.fontFamily||"inherit";
      element.style.fontSize=value.style?.fontSize||"inherit";
      element.style.fontWeight=value.style?.fontWeight||"inherit";
      element.style.color=value.style?.color||"inherit";
      const gridBackground=value.style?.backgroundColor;
      element.style.backgroundColor=gridBackground && !["transparent","rgba(0, 0, 0, 0)","rgba(0,0,0,0)"].includes(String(gridBackground).toLowerCase())
        ? gridBackground : (value.control.selected?"rgba(127,127,127,0.16)":"transparent");
      element.style.border=value.style?.border||"1px solid rgba(127,127,127,0.28)";
      element.style.borderRadius=value.style?.borderRadius||"6px";
      element.style.padding=value.style?.padding||"6px 8px";
      element.style.minHeight="32px";element.style.cursor=disabled?"default":"pointer";
      element.style.gridRowStart=String(value.control.rowindex);
      element.style.gridColumnStart=String(value.control.colindex);
      element.style.width="100%";element.style.minWidth="0";element.style.textAlign="start";
      element.style.boxSizing="border-box";
      bindNativeActionInteraction(element,value,context);
      return element;
    } else if(tag==="button" && value.control?.kind==="listbox_option"){
      element=document.createElement("button");
      element.type="button";
      element.className="native-listbox-option";
      const interactionAvailable=typeof context?.onInteraction==="function";
      const disabled=value.control.disabled || !interactionAvailable;
      element.disabled=disabled;
      element.textContent=value.control.label;
      element.setAttribute("role","option");
      element.setAttribute("aria-label",value.control.label);
      element.setAttribute("aria-selected",String(value.control.selected));
      element.setAttribute("aria-disabled",String(disabled));
      element.tabIndex=disabled?-1:(value.control.multiselectable || value.control.selected?0:-1);
      applyCapturedStyle(element,value,depth,context);
      bindListboxOptionInteraction(element,value,context);
      return element;
    } else if (tag==="button" && value.control?.kind==="tab") {
      element=document.createElement("button");
      element.type="button";
      element.className="native-tab-control";
      element.disabled=value.control.disabled;
      element.textContent=value.control.label;
      element.setAttribute("role","tab");
      element.setAttribute("aria-label",value.control.label);
      element.setAttribute("aria-selected",String(value.control.selected));
      element.setAttribute("aria-disabled",String(value.control.disabled));
      element.tabIndex=value.control.selected?0:-1;
      applyCapturedStyle(element,value,depth,context);
      bindTabInteraction(element,value,context);
      return element;
    } else if (tag==="button" && value.control?.kind==="action") {
      element=document.createElement("button");
      element.type="button";
      element.className="native-action-control";
      element.disabled=value.control.disabled;
      element.textContent=value.control.label;
      element.setAttribute("aria-label",value.control.label);
      element.setAttribute("aria-disabled",String(value.control.disabled));
      applyCapturedStyle(element,value,depth,context);
      bindNativeActionInteraction(element,value,context);
      return sourceChip?appendSourceChipLinks(element,sourceChip,context):element;
    } else if (tag==="button" && value.control?.kind==="toggle") {
      element=document.createElement("button");
      element.type="button";
      element.className="native-toggle-control";
      element.disabled=value.control.disabled;
      element.textContent=value.control.label;
      element.setAttribute("aria-label",value.control.label);
      if(value.control.role==="checkbox" || value.control.role==="switch") {
        element.setAttribute("role",value.control.role);
        element.setAttribute("aria-checked",String(value.control.pressed));
      } else if(value.control.role==="disclosure"){
        element.setAttribute("aria-expanded",String(value.control.pressed));
      } else {
        element.setAttribute("aria-pressed",String(value.control.pressed));
      }
      element.setAttribute("aria-disabled",String(value.control.disabled));
      if(value.control.popup_kind==="dialog"){
        element.setAttribute("aria-haspopup","dialog");
        context.dialogTriggers?.set(value.interaction_id,element);
      }
      applyCapturedStyle(element,value,depth,context);
      bindToggleInteraction(element,value,context);
      return element;
    } else if (tag==="input") {
      element=document.createElement("input");
      element.type=value.control.kind==="text"?value.control.input_type:value.control.kind;
      element.disabled=value.control.disabled;
      element.setAttribute("aria-label",value.control.label);
      if (value.control.kind==="range") {
        element.min=String(value.control.min);
        element.max=String(value.control.max);
        element.step=String(value.control.step);
        element.value=String(value.control.value);
      } else if(value.control.kind==="text") {
        element.value=value.control.value;
        element.maxLength=value.control.max_length;
      } else {
        element.checked=value.control.checked;
        if (value.control.kind==="radio") {
          const groupKey=String(value.control.group || "");
          if (groupKey) {
            if (!context.radioGroups.has(groupKey))
              context.radioGroups.set(groupKey,context.prefix+"-"+groupKey);
            element.name=context.radioGroups.get(groupKey);
          } else {
            context.radioIndex=(context.radioIndex || 0)+1;
            element.name=context.prefix+"-radio-"+context.radioIndex;
          }
          if (element.checked) context.radioSelection.set(element.name,element);
        }
      }
      // Input controls return early, so apply their validated captured styles
      // here rather than silently dropping width/layout information.
      applyCapturedStyle(element,value,depth,context);
      if (value.control.kind==="range") {
        bindNativeInteraction(element,value,context,"change","set_value",
          ()=>Number(element.value),previous=>{element.value=String(previous);});
      } else if(value.control.kind==="text") {
        bindNativeInteraction(element,value,context,"change","set_value",
          ()=>String(element.value),previous=>{element.value=String(previous);});
      } else if (value.control.kind==="radio") {
        bindRadioInteraction(element,value,context);
      } else {
        bindNativeInteraction(element,value,context,"change","set_checked",
          ()=>Boolean(element.checked),previous=>{element.checked=Boolean(previous);});
      }
      return element;
    } else if (tag==="select") {
      element=document.createElement("select");
      element.disabled=value.control.disabled;
      element.setAttribute("aria-label",value.control.label);
    } else if (tag==="option") {
      element=document.createElement("option");
      element.value=value.control.value;
      element.disabled=value.control.disabled;
      element.selected=value.control.selected;
    }
    else if (MATH_TAGS.has(tag)) {
      element = document.createElementNS(MATH_NS,tag);
      if(tag==="math") element.setAttribute("class","native-mathml");
    }
    else if (tag === "a") {
      const href = safeExternalLinkUrl(value.href);
      element = document.createElement(href ? "a" : "span");
      if (href) {
        element.href = href;
        element.target = "_blank";
        element.rel = "noopener noreferrer nofollow";
        element.referrerPolicy = "no-referrer";
        const referenceIndex=context.references.findIndex(reference=>reference.url===href);
        if(referenceIndex>=0){
          element.className="native-inline-reference";
          decorateReference(element,context.references[referenceIndex],referenceIndex);
          context.inlineReferenceUrls?.add(href);
        }
      }
    } else element = document.createElement(tag);
    applyCapturedStyle(element,value,depth,context);
    if (value.attrs) Object.entries(value.attrs).forEach(([key,item]) => { if (validSvgAttribute(key,item)) element.setAttribute(key,item); });
    if (value.math_attrs) Object.entries(value.math_attrs).forEach(([key,item]) => {
      if(validMathAttribute(tag,key,item)) {
        element.setAttribute(key,item);
        applyMathPresentationStyle(element,key,item);
      }
    });
    if (value.control?.kind==="dialog") {
      const dialog=value.control;
      element.className="native-dialog-portal";
      element.setAttribute("role","dialog");
      element.setAttribute("aria-label",dialog.label);
      element.setAttribute("aria-modal",String(dialog.modal));
      element.setAttribute("data-native-dialog-open",String(dialog.open));
      const dialogId=context.prefix+"-dialog-"+dialog.trigger_interaction_id;
      element.setAttribute("id",dialogId);
      const trigger=context.dialogTriggers?.get(dialog.trigger_interaction_id);
      if(trigger)trigger.setAttribute("aria-controls",dialogId);
      element.hidden=!dialog.open;
      element.tabIndex=-1;
      element.style.boxSizing="border-box";
      element.style.width="min(720px, calc(100vw - 32px))";
      element.style.maxWidth="100%";
      element.style.maxHeight="min(70vh, 720px)";
      element.style.overflow="auto";
      element.style.margin="0";
      element.style.padding=value.style?.padding || "12px";
      element.style.border=value.style?.border || "1px solid rgba(127,127,127,0.28)";
      element.style.borderRadius=value.style?.borderRadius || "12px";
      element.style.boxShadow="0 20px 60px rgba(0,0,0,0.24)";
      if(!value.style?.backgroundColor)element.style.backgroundColor="rgba(127,127,127,0.98)";
      if(dialog.open){
        element.addEventListener("keydown",event=>{
          if(element.isConnected===false || !ownsNativeDialogPortal(element.parentElement))return;
          if(event.key==="Escape"){
            event.preventDefault?.();
            event.stopPropagation?.();
            requestNativeDialogClose(element.parentElement);
            return;
          }
          if(event.key!=="Tab" || !dialog.modal)return;
          const focusable=nativeDialogFocusableElements(element);
          if(!focusable.length){
            event.preventDefault?.();
            element.focus?.();
            return;
          }
          const first=focusable[0],last=focusable[focusable.length-1];
          const active=document.activeElement;
          if(event.shiftKey && (active===first || active===element)){
            event.preventDefault?.();last.focus?.();
          } else if(!event.shiftKey && (active===last || active===element)){
            event.preventDefault?.();first.focus?.();
          }
        });
      }
    }
    if (value.control?.kind==="disclosure") element.open=value.control.open;
    if (value.control?.kind==="tablist") element.setAttribute("role","tablist");
    if(value.control?.kind==="tree"){
      element.className="native-tree";
      element.setAttribute("role","tree");
      element.setAttribute("aria-label",value.control.label);
      element.setAttribute("aria-multiselectable",String(value.control.multiselectable===true));
      const disabled=value.control.disabled || typeof context?.onInteraction!=="function";
      element.setAttribute("aria-disabled",String(disabled));
      element.tabIndex=disabled?-1:(value.children.some(child=>child?.control?.selected && !child.control.disabled)?-1:0);
      element.style.display="flex";element.style.flexDirection="column";element.style.gap="2px";
      bindNativeTreeKeyboardNavigation(element);
    }
    if(value.control?.kind==="treegrid"){
      element.className="native-treegrid";
      element.setAttribute("role","treegrid");
      element.setAttribute("aria-label",value.control.label);
      element.setAttribute("aria-multiselectable",String(value.control.multiselectable===true));
      element.setAttribute("aria-rowcount",String(value.control.rowcount));
      element.setAttribute("aria-colcount",String(value.control.colcount));
      const disabled=value.control.disabled || typeof context?.onInteraction!=="function";
      element.setAttribute("aria-disabled",String(disabled));
      element.tabIndex=disabled?-1:(value.children.some(row=>row?.control?.selected && !row.control.disabled)?-1:0);
      element.style.display="flex";element.style.flexDirection="column";element.style.gap="2px";
      bindNativeTreeGridKeyboardNavigation(element);
    }
    if(value.control?.kind==="treegridrow"){
      element.className="native-treegrid-row";
      element.setAttribute("role","row");
      element.setAttribute("aria-rowindex",String(value.control.rowindex));
      element.setAttribute("aria-level",String(value.control.level));
      element.setAttribute("aria-selected",String(value.control.selected));
      element.setAttribute("aria-disabled",String(value.control.disabled));
      if(value.control.expandable)element.setAttribute("aria-expanded",String(value.control.expanded));
      element.style.display="grid";
      element.style.gridTemplateColumns="repeat("+value.control.colcount+", minmax(0,1fr))";
      element.style.gap="4px 8px";
    }
    if(value.control?.kind==="grid"){
      element.className="native-grid";
      element.setAttribute("role","grid");
      element.setAttribute("aria-label",value.control.label);
      element.setAttribute("aria-multiselectable",String(value.control.multiselectable===true));
      element.setAttribute("aria-rowcount",String(value.control.rowcount));
      element.setAttribute("aria-colcount",String(value.control.colcount));
      const disabled=value.control.disabled || typeof context?.onInteraction!=="function";
      element.setAttribute("aria-disabled",String(disabled));
      element.tabIndex=disabled?-1:(value.children.some(child=>child?.control?.selected && !child.control.disabled)?-1:0);
      element.style.display="grid";
      element.style.gridTemplateColumns="repeat("+value.control.colcount+", minmax(0,1fr))";
      element.style.gridAutoRows="minmax(min-content, auto)";
      element.style.gap="4px 8px";
      bindNativeGridKeyboardNavigation(element);
    }
    if(value.control?.kind==="listbox"){
      element.className="native-listbox";
      element.setAttribute("role","listbox");
      element.setAttribute("aria-label",value.control.label);
      element.setAttribute("aria-multiselectable",String(value.control.multiselectable===true));
      const disabled=value.control.disabled || typeof context?.onInteraction!=="function";
      element.setAttribute("aria-disabled",String(disabled));
      element.tabIndex=disabled?-1:0;
    }
    if (value.col_span !== undefined) element.colSpan = value.col_span;
    if (value.row_span !== undefined) element.rowSpan = value.row_span;
    if (tag === "img") {
      const src = safeMediaUrl(snapshot.assets[value.media_index]);
      if (!src) {
        const fallback = document.createElement("span");
        fallback.className = "native-image-unverified";
        fallback.textContent = "图片未通过内容完整性校验";
        return fallback;
      }
      element.src = src; element.alt = "ChatGPT 原生图片"; element.loading = "lazy";
      element.decoding = "async"; element.referrerPolicy = "no-referrer";
      if (value.intrinsic_width && value.intrinsic_height) { element.width = value.intrinsic_width; element.height = value.intrinsic_height; }
      // Generic sizing is for plain screenshots, not a captured crop or
      // explicitly aligned image. Keep the original responsive slot in those cases.
      const hasImagePresentation=hasExplicitImageSlot(value);
      if(!context.inMediaGrid && !context.inImageSlot && !hasImagePresentation){
        const resize=(w,h)=>{if(w<40||h<40)return;element.className=(element.className+' native-standalone-image').trim();element.style.width=h>w?'min(100%, 18rem)':'min(100%, 32rem)';};
        if(value.intrinsic_width&&value.intrinsic_height)resize(value.intrinsic_width,value.intrinsic_height);
        else element.addEventListener?.('load',()=>resize(element.naturalWidth,element.naturalHeight),{once:true});
      }
    }
    const highlighted=tag==="code" && context.inPre && highlightPlainCode(element,value,context.codeLanguageHint || "");
    if(!highlighted){
      if (typeof value.text === "string") element.appendChild(document.createTextNode(value.text));
      const imageLayout=context.layouts.get(value);
      const multiImageLayout=imageLayout?.images>1 && (['grid','inline-grid'].includes(value.style?.display)||(['flex','inline-flex'].includes(value.style?.display)&&value.style?.flexDirection!=='column'));
      const mediaContext=multiImageLayout ? {...context,inMediaGrid:true} : context;
      const imageContext=imageLayout?.imageOnly && imageLayout.imagePresentation
        ? {...mediaContext,inImageSlot:true} : mediaContext;
      const ownedChildContext=sourceChip ? {...imageContext,sourceChipOwned:true} : imageContext;
      const dialogChildContext=value.control?.kind==="dialog"
        ? {...ownedChildContext,dialogScope:{element,open:value.control.open}} : ownedChildContext;
      const childContext=tag==="pre" ? {...dialogChildContext,inPre:true} : dialogChildContext;
      const children=value.children || [];
      for(let childIndex=0;childIndex<children.length;childIndex++){
        let child=children[childIndex];
        if(context.layouts.get(value)?.tableShell && context.layouts.get(child)?.empty)continue;
        let nextContext=childContext;
        const rawLanguageHint=context.layouts.get(child)?.code?.label && nativeLanguageLabel(child);
        const languageHint=rawLanguageHint
          ? preferredNativeCodeLanguage(rawLanguageHint,context.codeLanguageHint) : "";
        const next=children[childIndex+1];
        const outsideText=next ? nativeTextOutsidePre(next).trim() : "";
        const outsideHint=outsideText && outsideText.length<=32
          ? normalizeCodeLanguage(outsideText) : "";
        const nestedLabelOnly=Boolean(outsideHint &&
          (outsideHint==="plain" || outsideHint===normalizeCodeLanguage(languageHint)));
        if(languageHint && next && nativePreCount(next)===1 &&
           (!outsideText || nestedLabelOnly)){
          const detected=nativeCodeLanguageForNode(next,languageHint);
          if(!detected || detected==="plain" || detected===languageHint){
            child=next;
            childIndex+=1;
            nextContext={...childContext,codeLanguageHint:languageHint};
          }
        }
        element.appendChild(createNode(child,snapshot,depth+1,nextContext));
      }
    }
    if(value.control?.kind==="treegrid" && typeof element.querySelectorAll==="function"){
      const rows=Array.from(element.querySelectorAll(".native-treegrid-row"));
      const cells=rows.flatMap(row=>Array.from(row.querySelectorAll(".native-treegrid-cell")));
      const selectedCell=cells.find(cell=>cell.getAttribute("aria-selected")==="true")||null;
      const selectedRow=rows.find(row=>row.getAttribute("aria-selected")==="true")||null;
      const active=selectedCell || selectedRow?.querySelector?.(".native-treegrid-cell") || cells[0] || null;
      for(const cell of cells)cell.tabIndex=cell===active?0:-1;
      const disabled=value.control.disabled || typeof context?.onInteraction!=="function";
      element.tabIndex=disabled||active?-1:0;
    }
    if (tag==="select") {
      element.value=value.control.selected;
      bindNativeInteraction(element,value,context,"change","set_value",
        ()=>String(element.value),previous=>{element.value=String(previous);});
    } else if (tag==="details") {
      bindNativeInteraction(element,value,context,"toggle","set_open",
        ()=>Boolean(element.open),previous=>{element.open=Boolean(previous);});
    }
    if(value.control?.kind==="tree" || value.control?.kind==="grid"){
      const selector=value.control.kind==="tree"?".native-tree-item":".native-grid-cell";
      const controls=typeof element.querySelectorAll==="function"
        ? Array.from(element.querySelectorAll(selector)).filter(control=>!control.disabled) : [];
      const active=controls.find(control=>control.getAttribute("aria-selected")==="true")||null;
      for(const control of controls)control.tabIndex=control===active?0:-1;
      const disabled=value.control.disabled || typeof context?.onInteraction!=="function";
      if(typeof element.querySelectorAll==="function")element.tabIndex=disabled||active?-1:0;
    }
    if (tag==="pre") {
      element.className="native-code-pre";
      element.setAttribute("tabindex","0");
    }
    if(sourceChip && tag!=="button")element=appendSourceChipLinks(element,sourceChip,context);
    if(tag==="math" && value.math_attrs?.display==="block"){
      const wrapper=document.createElement("div");
      wrapper.className="native-math-scroll";
      wrapper.setAttribute("tabindex","0");
      wrapper.appendChild(element);
      return wrapper;
    }
    if (tag==="table") {
      const wrapper=document.createElement("div");
      wrapper.className="native-table-scroll";
      wrapper.setAttribute("tabindex","0");
      wrapper.appendChild(element);
      return wrapper;
    }
    if(tag==="pre"){
      const code=element.querySelector?.("code") || null;
      const source=nativeElementText(code || element);
      const detected=codeLanguage(source,"");
      const hinted=normalizeCodeLanguage(context.codeLanguageHint || "");
      const stored=normalizeCodeLanguage(code?.getAttribute?.("data-code-language") || "");
      const language=cHintMatchesAmbiguousInclude(source,hinted,detected)?hinted:
        (detected && detected!=="plain" ? detected : (hinted || stored || detected || "plain"));
      if(code && language)code.setAttribute("data-code-language",language);
      const run=context.codeRunAction
        ? createNode(context.codeRunAction,snapshot,depth+1,{...context,codeRunAction:null})
        : null;
      return nativeCodeBlockElement(element,language,source,run,context.interruptedPreview);
    }
    if(value.control?.kind==="dialog") {
      const portalHost=document.body || document.documentElement;
      if(!portalHost)return element;
      const dialog=value.control;
      const trigger=context.dialogTriggers?.get(dialog.trigger_interaction_id);
      const overlay=document.createElement("div");
      overlay.className="native-dialog-portal-overlay";
      overlay.setAttribute("role","presentation");
      overlay.setAttribute("data-open",String(dialog.open));
      overlay.hidden=!dialog.open;
      overlay.style.position="fixed";
      overlay.style.zIndex="2147483000";
      overlay.style.boxSizing="border-box";
      if(dialog.modal){
        overlay.style.inset="0";
        overlay.style.display=dialog.open?"flex":"none";
        overlay.style.alignItems="center";
        overlay.style.justifyContent="center";
        overlay.style.padding="16px";
        overlay.style.backgroundColor="rgba(0,0,0,0.28)";
      } else {
        overlay.style.top="16px";
        overlay.style.right="16px";
        overlay.style.display=dialog.open?"block":"none";
        overlay.style.pointerEvents="none";
        element.style.pointerEvents="auto";
      }
      const placeholder=document.createElement("span");
      placeholder.className="native-dialog-portal-placeholder";
      placeholder.hidden=true;
      placeholder.setAttribute("aria-hidden","true");
      overlay.appendChild(element);
      portalHost.appendChild(overlay);
      nativeDialogPortals.set(overlay,{
        host:context.host,placeholder,trigger,triggerId:dialog.trigger_interaction_id,
        sourceId:dialog.source_id,open:dialog.open,modal:dialog.modal,
      });
      if(dialog.open && dialog.modal){
        // A native popover's top layer would otherwise draw above this overlay.
        for(const entry of [...activeSourceChipPopovers.values()]){
          if(entry.portal.getAttribute("popover")==="manual")entry.close();
        }
      }
      ensureNativeDialogPortalObserver();
      if(dialog.open){
        const previous=context.previousFocusBySource?.get(dialog.source_id);
        // A newly opened dialog takes focus, but refreshing the same dialog
        // must not steal focus the user moved elsewhere.
        if(!previous || previous.hadFocus){
          const focusable=nativeDialogFocusableElements(element);
          const matching=previous?.key?focusable.filter(node=>nativeDialogFocusKey(node)===previous.key):[];
          (matching.length===1?matching[0]:(focusable[0] || element)).focus?.({preventScroll:true});
        }
      } else if(context.previouslyOpenDialogSourceIds?.has(dialog.source_id)) {
        context.focusAfterRender=trigger;
      }
      if(dialog.modal)overlay.addEventListener("click",event=>{
        if(event.target===overlay)requestNativeDialogClose(overlay);
      });
      return placeholder;
    }
    return element;
  }
  function hasLocalOnlyControls(root,onInteraction=null) {
    const pending=[root];
    while(pending.length) {
      const node=pending.pop();
      if (!node || typeof node!=="object") continue;
      if (["input","select","details"].includes(node.tag)
          && (!node.interaction_id || typeof onInteraction!=="function")) return true;
      if (node.tag==="button" && ["tab","toggle","action","treeitem","gridcell"].includes(node.control?.kind)
          && (!node.interaction_id || typeof onInteraction!=="function")) return true;
      pending.push(...(node.children || []));
    }
    return false;
  }
  const activePlaybackBindings=new Set();
  let playbackLifecycleBound=false;
  function flushActivePlayback() {
    for(const binding of [...activePlaybackBindings]){
      if(!binding.player?.isConnected){activePlaybackBindings.delete(binding);continue;}
      binding.write(true);
    }
  }
  function flushPlaybackWithin(root) {
    if(!root)return;
    for(const binding of [...activePlaybackBindings]){
      const player=binding.player;
      if(!player?.isConnected){activePlaybackBindings.delete(binding);continue;}
      if(root!==player && (typeof root.contains!=="function" || !root.contains(player)))continue;
      binding.write(true);
      activePlaybackBindings.delete(binding);
    }
  }
  function ensurePlaybackLifecycleFlush() {
    if(playbackLifecycleBound)return;
    playbackLifecycleBound=true;
    if(typeof window.addEventListener==="function")
      window.addEventListener("pagehide",flushActivePlayback,{capture:true});
    if(typeof document.addEventListener==="function")
      document.addEventListener("visibilitychange",()=>{
        if(document.visibilityState==="hidden")flushActivePlayback();
      },{capture:true});
  }
  function bindPlayback(player,url,options) {
    if(typeof options?.onPlayback!=="function") return;
    const match=new URL(url).pathname.match(/^\/api\/generated-files\/(?:pending\/)?([A-Za-z0-9_-]{6,100})\/[A-Za-z0-9_-]+$/);
    if(!match) return;
    const fileId=match[1];
    const saved=Array.isArray(options.playback)?options.playback.find(row=>row.fileId===fileId):null;
    let lastPosition=-1,lastWrite=0,lastForced=false,restoring=false;
    player.addEventListener("loadedmetadata",()=>{
      const duration=Number(player.duration);
      if(!saved || !Number.isFinite(duration) || duration<=0 || !Number.isSafeInteger(saved.positionMs)) return;
      const position=Math.max(0,Math.min(saved.positionMs/1000,duration));
      if(position>0 && Math.abs(player.currentTime-position)>0.1){
        restoring=true;
        try {player.currentTime=position;} catch (_) {restoring=false;}
      }
      lastPosition=Math.round(position*1000);
    });
    const write=force=>{
      if(restoring || !player.isConnected) return;
      const seconds=Number(player.currentTime),duration=Number(player.duration);
      if(!Number.isFinite(seconds) || !Number.isFinite(duration) || seconds<0 || seconds>duration+1) return;
      const positionMs=Math.min(604800000,Math.round(seconds*1000));
      if(positionMs===lastPosition){
        // A periodic checkpoint may still be in the delayed conversation
        // sync queue. Promote it once on pause/hide with its ORIGINAL time.
        if(force && lastWrite && !lastForced){
          lastForced=true;
          options.onPlayback(fileId,positionMs,true,lastWrite);
        }
        return;
      }
      if(!force && Date.now()-lastWrite<5000)return;
      lastPosition=positionMs;
      lastWrite=Math.max(Date.now(),lastWrite+1);
      lastForced=force===true;
      options.onPlayback(fileId,positionMs,lastForced,lastWrite);
    };
    const binding={player,write};
    activePlaybackBindings.add(binding);
    ensurePlaybackLifecycleFlush();
    player.addEventListener("timeupdate",()=>write(false));
    player.addEventListener("seeked",()=>{if(restoring){restoring=false;return;}write(true);});
    player.addEventListener("pause",()=>write(true));
    player.addEventListener("ended",()=>write(true));
    player.addEventListener("play",()=>{restoring=false;});
  }
  function inertInterruptedSnapshot(snapshot) {
    // The server recovery projection strips active nodes and envelopes.
    // Do not re-activate a stale/unexpected live snapshot in this lane.
    if (snapshot.finality !== "live-provisional" || snapshot.assets.length || snapshot.files.length) return false;
    const pending=[snapshot.root];
    const blockedTags=new Set(["a","button","input","select","option","textarea","form","iframe","object","embed",
      "img","video","audio","canvas","canvas_raster","canvas_surface"]);
    const blockedFields=["control","interaction_id","href","src","poster","download","formaction",
      "media_index","source_sha256","intrinsic_width","intrinsic_height"];
    while (pending.length) {
      const node=pending.pop();
      if (!node || typeof node !== "object" || blockedTags.has(node.tag) ||
          blockedFields.some(key=>Object.prototype.hasOwnProperty.call(node,key))) return false;
      if (Array.isArray(node.children)) pending.push(...node.children);
    }
    return true;
  }
  function renderNativeSnapshot(host,snapshot,sourceReferences=[],onInteraction=null,options=null) {
    if (!host || !validateSnapshot(snapshot)) return false;
    const interruptedPreview=options?.interruptedPreview === true && snapshot.finality !== "verified-final";
    if (interruptedPreview && !inertInterruptedSnapshot(snapshot)) return false;
    const generation={};
    nativeRenderGenerations.set(host,generation);
    const previousFocusBySource=captureNativeDialogFocus(host);
    const previouslyOpenDialogSourceIds=clearNativeDialogPortalsForHost(host);
    pruneSourceChipPopovers();
    pruneNativeDialogPortals();
    try {
      const state = document.createElement("div");
      state.className = "native-delivery-state";
      const deliveryStatus = snapshot.finality === "verified-final"
        ? "ChatGPT 原生内容 · 终态快照已校验"
        : options?.interruptedPreview === true
          ? "请求中断 · 下方是未确认完整的回复预览"
          : "ChatGPT 原生内容 · 实时更新，最终校验中";
      state.textContent = deliveryStatus +
        (hasLocalOnlyControls(snapshot.root,onInteraction) ? " · 部分控件仅在本地预览" : "");
      const references = interruptedPreview ? [] : normalizeSourceReferences(sourceReferences);
      const inlineReferenceUrls=new Set();
      const root = document.createElement("div"); root.className = "native-rich-root";
      const renderContext={references,inlineReferenceUrls,interruptedPreview,layouts:classifyLayout(snapshot.root),
        replyPalette:snapshot.root.tag==="div" && !snapshot.root.control && !snapshot.root.interaction_id ? snapshot.root.style : null,
        radioGroups:new Map(),radioSelection:new Map(),radioMembers:new Map(),pendingRadioGroups:new Set(),
        radioIndex:0,tabSelection:new Map(),pendingTabGroups:new Set(),listboxSelection:new Map(),
        pendingListboxGroups:new Set(),dialogTriggers:new Map(),host,previouslyOpenDialogSourceIds,previousFocusBySource,
        generation,hostWasConnected:host.isConnected===true,
        prefix:"native-"+(++renderSequence),onInteraction,revision:snapshot.revision};
      root.appendChild(createNode(snapshot.root,snapshot,0,renderContext));
      const files = document.createElement("div"); files.className = "native-generated-files";
      for (const item of snapshot.files) {
        if (!item || typeof item !== "object" || typeof item.filename !== "string") continue;
        const url = item.status === "ready" ? safeGeneratedFileUrl(item.url) : "";
        const card = document.createElement("div"); card.className = "native-generated-file";
        const mime = typeof item.mime_type === "string" ? item.mime_type.toLowerCase() : "";
        if (url && AUDIO_MIMES.has(mime)) {
          const label = document.createElement("span");
          label.textContent = item.filename.slice(0,180);
          const player = document.createElement("audio");
          player.controls = true; player.preload = "metadata";
          player.src = url; player.referrerPolicy = "no-referrer";
          bindPlayback(player,url,options);
          card.appendChild(label); card.appendChild(player);
        } else if (url && VIDEO_MIMES.has(mime)) {
          const label = document.createElement("span");
          label.textContent = item.filename.slice(0,180);
          const player = document.createElement("video");
          player.controls = true; player.preload = "metadata"; player.playsInline = true;
          player.src = url; player.referrerPolicy = "no-referrer";
          bindPlayback(player,url,options);
          card.appendChild(label); card.appendChild(player);
        } else if (url) {
          const link = document.createElement("a"); link.href = url; link.rel = "noopener noreferrer";
          link.referrerPolicy = "no-referrer"; link.textContent = item.filename.slice(0,180); card.appendChild(link);
        } else {
          const label = document.createElement("span");
          label.textContent = item.filename.slice(0,180) + " · " + (item.status === "processing" ? "文件归档中" : "文件不可用");
          card.appendChild(label);
        }
        files.appendChild(card);
      }
      host.replaceChildren(state,root);
      renderContext.focusAfterRender?.focus?.();
      if (files.childNodes.length) host.appendChild(files);
      const shownReferenceUrls=new Set(inlineReferenceUrls);
      const remainingReferences=[];
      for(const [index,reference] of references.entries()) {
        if(shownReferenceUrls.has(reference.url))continue;
        shownReferenceUrls.add(reference.url);
        remainingReferences.push({index,reference});
      }
      if (remainingReferences.length) {
        const section = document.createElement("section");
        section.className = "native-source-references";
        const heading = document.createElement("div");
        heading.className = "native-source-references-title";
        heading.textContent = "引用来源";
        section.appendChild(heading);
        remainingReferences.forEach(({index,reference}) => {
          const link = document.createElement("a");
          link.className = "native-source-reference";
          link.href = reference.url;
          link.target = "_blank";
          link.rel = "noopener noreferrer nofollow";
          link.referrerPolicy = "no-referrer";
          decorateReference(link,reference,index);
          const title = document.createElement("strong");
          title.textContent = "[" + (index + 1) + "] " + reference.title;
          link.appendChild(title);
          if (reference.snippet) {
            const snippet = document.createElement("span");
            snippet.textContent = reference.snippet;
            link.appendChild(snippet);
          }
          section.appendChild(link);
        });
        host.appendChild(section);
      }
      return true;
    } catch (_) { nativeRenderGenerations.delete(host); clearNativeDialogPortalsForHost(host); return false; }
  }
  window.Chat2APINativeRendererV1 = Object.freeze({validateSnapshot,renderNativeSnapshot,codeCardFilter,safeMediaUrl,safeGeneratedFileUrl,safeExternalLinkUrl,highlightCodeElement,normalizeCodeLanguage,detectCodeLanguage,flushPlaybackWithin});
})();