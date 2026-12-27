/* Non-Voice native rich reply observer. No script/raw HTML/CSS or media URLs leave the tab.
 * Only public HTTPS citation hrefs are retained as inert, user-clicked links.
 * Only the same request-v6 assistant candidate is eligible. This observer may
 * fail without changing chat.completed, delta, cancellation or window lifetime.
 */
(() => {
  "use strict";
  const KEY = "__CHAT2API_NATIVE_CONTENT_V1__";
  if (globalThis[KEY]) return;
  const nativeControlTargetsByRequest = new Map();
  const nativeControlLatestRevision = new Map();
  const nativeControlAppliedActions = new Map();
  const MAX_INTERACTION_ORIGINAL=4*1024*1024, MAX_INTERACTION_ORIGINALS=6*1024*1024;
  function trimInteractionMediaCache(actionId){
    // The duplicate action ACK needs the exact original payload until the
    // server commits. Bound the sum of retained large media across actions.
    let total=0;
    for(const [key,entry] of [...nativeControlAppliedActions].reverse()){
      // Canvas PNGs live in the snapshot, not response.media. Include both
      // payloads in the bounded duplicate-ACK cache, using UTF-8 byte size.
      const size=(entry.response?.media || []).reduce((n,item)=>n+(item.base64?.length || 0),0)+
        (entry.response?.snapshot ? new TextEncoder().encode(JSON.stringify(entry.response.snapshot)).length : 0);
      if(total+size>16*1024*1024 && key!==actionId) nativeControlAppliedActions.delete(key);
      else total+=size;
    }
  }
  const nativeControlCaptureContexts = new Map();
  const tags = new Set("div p span strong em del s h1 h2 h3 h4 h5 h6 ul ol li blockquote pre code table caption thead tbody tr td th figure figcaption img hr br a details summary input select option button label fieldset legend".split(" "));
  // Do not serialize MathML as HTML div/span descendants; its parent structure
  // and unit labels require the MathML namespace through the server and UI.
  const mathTags = new Set("math semantics mrow mi mo mn msub mfrac mtext annotation mover munder munderover msup msubsup msqrt mroot mspace mstyle mtable mtr mtd mmultiscripts mphantom menclose mpadded merror ms mfenced mprescripts none mstack mlongdiv msgroup msrow mscarries mscarry msline".split(" "));
  const mathTokens = new Set("mi mo mn mtext annotation".split(" "));
  const mathNamespace = "http://www.w3.org/1998/Math/MathML";
  // SVG is vector data, not raw HTML. Only inert geometry/axis labels and
  // internal clip references can leave the trusted assistant reply scope.
  const svgNS="http://www.w3.org/2000/svg";
  // Chrome 156+ emits these CSS Color 4 forms on ChatGPT cards/charts.
  // Accept ONLY bounded numeric oklab/oklch and color(srgb), never CSS
  // variables, relative colors, nested functions or external url() values.
  const modernColor=/^(?:(?:oklab|oklch)\(\s*[-+]?\d*\.?\d+\s+[-+]?\d*\.?\d+\s+[-+]?\d*\.?\d+(?:\s*\/\s*\d*\.?\d+)?\s*\)|color\(srgb\s+\d*\.?\d+\s+\d*\.?\d+\s+\d*\.?\d+(?:\s*\/\s*\d*\.?\d+)?\s*\))$/i;

  const svgTags=new Set("svg g path line rect circle ellipse polyline polygon text tspan title desc defs clippath".split(" "));
  const svgAttrs=new Set("viewBox width height preserveAspectRatio x y dx dy x1 x2 y1 y2 cx cy r rx ry d points transform fill stroke stroke-width stroke-linecap stroke-linejoin stroke-dasharray opacity fill-opacity stroke-opacity text-anchor dominant-baseline font-size font-weight id clip-path".split(" "));
  const svgNumber=/^[-+]?(?:\d{1,6}(?:\.\d{1,5})?|\.\d{1,5})(?:px|%)?$/;
  const svgGeometry=/^[MmLlHhVvCcSsQqTtAaZzEe0-9+.,\-\s]+$/;
  const svgNumbers=/^[0-9eE+.,\-\s]+$/;
  const svgColor=/^(?:none|currentColor|transparent|black|white|red|blue|green|gray|grey|#[\da-f]{3,8}|rgba?\([\d.,\s%]+\))$/i;
  const svgTransform=/^(?:(?:translate|scale|rotate|matrix|skewX|skewY)\([-+0-9.,\s]+\)\s*){1,8}$/;
  const svgTokenId=/^[A-Za-z_][A-Za-z0-9_-]{0,80}$/;
  const svgClip=/^url\(#([A-Za-z_][A-Za-z0-9_-]{0,80})\)$/;
  // Recharts may style ticks/lines with safe CSS instead of SVG attributes.
  // Capture only bounded, visual-only computed values from the same node.
  const svgComputedKeys=new Set(["fill","stroke","stroke-width","font-size",
    "font-weight","opacity","text-anchor"]);
  function svgSafeAttributes(element,computedStyle){
    const result={};
    const computed=computedStyle||getComputedStyle(element);
    for(const key of svgAttrs){
      let raw=element.getAttribute?.(key);
      if((raw===null||raw===undefined||raw==="")&&svgComputedKeys.has(key)){
        raw=computed.getPropertyValue?.(key)||computed[key]||"";
      }
      const v=safeSvgAttr(key,raw);
      if(v)result[key]=v;
    }
    return result;
  }
  function safeExternalLinkUrl(raw) {
    if (typeof raw !== "string" || !raw || raw.length > 2048 || raw !== raw.trim()
        || /[\u0000-\u001f\u007f]/.test(raw)) return "";
    try {
      const url = new URL(raw);
      const host = url.hostname.toLowerCase().replace(/\.$/, "");
      if (url.protocol !== "https:" || url.username || url.password ||
          (url.port && url.port !== "443") || !host || host.includes(":") ||
          /^\d{1,3}(?:\.\d{1,3}){3}$/.test(host)) return "";
      if (["chatgpt.com","chat.openai.com","localhost"].includes(host) ||
          /(?:^|\.)(?:chatgpt\.com|localhost|local|internal|test|invalid|example|onion)$/.test(host)) return "";
      if (!/^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/.test(host)) return "";
      return url.href;
    } catch (_) { return ""; }
  }

  function safeSvgAttr(key,raw){
    if(!svgAttrs.has(key)||typeof raw!=="string")return "";
    const v=raw.trim();
    if(!v||v.length>(key==="d"?16000:key==="points"?4096:240))return "";
    if(key==="d")return svgGeometry.test(v)?v:"";
    if(["points","stroke-dasharray","viewBox"].includes(key))return svgNumbers.test(v)?v:"";
    if(key==="transform")return svgTransform.test(v)?v:"";
    if(["fill","stroke"].includes(key))return (svgColor.test(v)||modernColor.test(v))?v:"";
    if(key==="id")return svgTokenId.test(v)?v:"";
    if(key==="clip-path")return svgClip.test(v)?v:"";
    if(key==="preserveAspectRatio")return /^(?:none|x(?:Min|Mid|Max)Y(?:Min|Mid|Max))(?:\s+(?:meet|slice))?$/.test(v)?v:"";
    if(key==="stroke-linecap")return ["butt","round","square"].includes(v)?v:"";
    if(key==="stroke-linejoin")return ["miter","round","bevel"].includes(v)?v:"";
    if(key==="text-anchor")return ["start","middle","end"].includes(v)?v:"";
    if(key==="dominant-baseline")return ["auto","middle","central","hanging","alphabetic","text-after-edge"].includes(v)?v:"";
    if(key==="font-weight")return ["normal","bold","400","500","600","700"].includes(v)?v:"";
    return svgNumber.test(v)?v:"";
  }
  const banned = "button,script,style,nav,header,footer,aside,textarea,iframe,canvas,[contenteditable='true']";
  const styleKeys = {
    position: ["relative","absolute"],
    display: ["block","inline","inline-block","flex","inline-flex","grid","block math","inline math"],
    flexDirection: ["row","row-reverse","column","column-reverse"],
    flexWrap: ["wrap","nowrap"],
    justifyContent: ["start","center","end","space-between","space-around"],
    alignItems: ["start","center","end","stretch","baseline"],
    objectFit: ["contain","cover","fill","none"],
    textAlign: ["left","center","right","justify","start","end"],
    fontWeight: ["400","500","600","700"],
    whiteSpace: ["normal","nowrap","pre","pre-wrap","pre-line","break-spaces"],
    wordBreak: ["normal","break-all","keep-all","break-word"],
    overflowWrap: ["normal","break-word","anywhere"],
    verticalAlign: ["baseline","middle","top","bottom","sub","super"],
    textDecorationLine: ["none","underline","line-through","overline"],
    borderStyle: ["none","solid","dashed","dotted","double"],
    boxSizing: ["border-box","content-box"],
    borderCollapse: ["collapse","separate"],
    alignSelf: ["auto","start","center","end","stretch","baseline"],
    justifySelf: ["auto","start","center","end","stretch"],
    alignContent: ["normal","start","end","center","stretch","space-between","space-around","space-evenly","baseline"],
    justifyItems: ["normal","start","end","center","stretch","baseline","left","right","self-start","self-end"],
    gridAutoFlow: ["row","column","dense","row dense","column dense"],
    flexBasis: ["auto","content","min-content","max-content"],
  };
  const allowedLength = new Set(["gap","rowGap","columnGap","padding","flexBasis","marginTop","marginBottom",
    "marginLeft","marginRight","width","minWidth","maxWidth","height","minHeight",
    "maxHeight","borderRadius","borderWidth","letterSpacing","fontSize","lineHeight"]);
  const length = /^(?:0|\d{1,4}(?:\.\d{1,6})?(?:px|rem|%))$/;
  const insetStyleKeys = new Set(["top","right","bottom","left"]);
  const insetLength = /^-?(?:0|\d{1,4}(?:\.\d{1,6})?(?:px|rem|%))$/;
  let activePositionedStyles = null;
  let activeRelativePositionParents = null;
  // Actual table cells in the 2026-11-05 Windows/Linux evidence use
  // e.g. padding:8px 8px 8px 0px. Keep at most four safe length tokens.
  const paddingShorthand = /^(?:0|\d{1,4}(?:\.\d{1,6})?(?:px|rem|%))(?:\s+(?:0|\d{1,4}(?:\.\d{1,6})?(?:px|rem|%))){0,3}$/;
  // Table border spacing is a bounded one/two-value CSS length, never CSS text.
  const borderSpacing = /^(?:0|\d{1,4}(?:\.\d{1,6})?(?:px|rem|%))(?:\s+(?:0|\d{1,4}(?:\.\d{1,6})?(?:px|rem|%)))?$/;
  const color = /^(?:#[0-9a-f]{3,8}|rgba?\([0-9.,\s]+\))$/i;
  const grid = /^(?:\d{1,4}(?:\.\d{1,6})?(?:px|%)|minmax\(\d{1,4}(?:\.\d{1,6})?px,\s*1fr\)|1fr)(?:\s+(?:\d{1,4}(?:\.\d{1,6})?(?:px|%)|minmax\(\d{1,4}(?:\.\d{1,6})?px,\s*1fr\)|1fr)){0,5}$/;
  const aspectRatio = /^(?:auto(?:\s+\d{1,5}(?:\.\d{1,6})?(?:\s*\/\s*\d{1,5}(?:\.\d{1,6})?)?)?|\d{1,5}(?:\.\d{1,6})?(?:\s*\/\s*\d{1,5}(?:\.\d{1,6})?)?)$/;
  const objectPosition = /^(?:(?:left|center|right|top|bottom)|(?:0|\d{1,4}(?:\.\d{1,6})?(?:px|%)))(?:\s+(?:(?:left|center|right|top|bottom)|(?:0|\d{1,4}(?:\.\d{1,6})?(?:px|%)))){0,3}$/i;
  const gridLine = /^(?:auto|span\s+\d{1,4}|\d{1,4})$/;
  const flexFactor = /^(?:0|[1-9]\d{0,2}(?:\.\d{1,4})?)$/;
  const order = /^-?\d{1,4}$/;
  // Server validates at most 32 style keys per element. Chromium may emit
  // more, so prioritize actual visual styling before optional dimensions.
  const cssList = [...new Set([
    "display","position","top","right","bottom","left",
    "gridTemplateColumns","flexDirection","flexWrap","gridAutoFlow",
    "justifyContent","alignItems","alignContent","justifyItems","objectFit","objectPosition","aspectRatio","textAlign","captionSide",
    "gridRowStart","gridRowEnd","gridColumnStart","gridColumnEnd","flexGrow","flexShrink","flexBasis","order",
    "color","backgroundColor","borderColor","fontWeight",
    "fontSize","lineHeight","whiteSpace","wordBreak","overflowWrap",
    "gap","rowGap","columnGap","padding",
    "boxSizing","borderCollapse","borderSpacing",
    "marginTop","marginBottom",
    "marginLeft","marginRight","width","minWidth","maxWidth",
    "height","minHeight","maxHeight","borderRadius","borderWidth",
    ...Object.keys(styleKeys),...allowedLength,
  ])];
  function transparentColor(value) {
    const normalized=String(value || "").trim().toLowerCase();
    if(normalized==="transparent")return true;
    const rgba=normalized.match(/^rgba\(\s*[^,]+,\s*[^,]+,\s*[^,]+,\s*([0-9.]+)\s*\)$/);
    if(rgba && Number(rgba[1])<=0)return true;
    const alpha=normalized.match(/\/\s*([0-9.]+)\s*\)$/);
    return Boolean(alpha && Number(alpha[1])<=0);
  }
  function visibleBorder(css) {
    return ["Top","Right","Bottom","Left"].some(side=>{
      const width=Number.parseFloat(String(css["border"+side+"Width"] ?? css.borderWidth ?? "0"));
      const style=String(css["border"+side+"Style"] ?? css.borderStyle ?? "solid");
      return Number.isFinite(width) && width>0 && style!=="none";
    });
  }
  function safeStyle(element) {
    const css = getComputedStyle(element), obj = {};
    const parentStyle=element.parentElement ? getComputedStyle(element.parentElement) : null;
    const parentColor=String(parentStyle?.color || "").trim();
    // A computed color that differs from its parent is a deliberate CSS
    // foreground, even when ChatGPT authored it through a class rather than
    // an inline style. Do not replay merely inherited theme colors.
    const inlineColor=String(element.style?.getPropertyValue?.("color") || element.style?.color || "").trim();
    const computedColor=String(css.color || "").trim();
    const hasAuthoredColor=Boolean(inlineColor) || element.hasAttribute?.("color")===true
      || Boolean(parentColor && computedColor && computedColor!==parentColor);
    const inlineTypography=(key,property)=>String(
      element.style?.getPropertyValue?.(property) || element.style?.[key] || ""
    ).trim();
    // Font pixels inherited from the Worker viewport are not portable. Keep
    // typography only when it is explicitly set or differs from its parent.
    const hasAuthoredTypography=[
      ["fontSize","font-size"],["lineHeight","line-height"],["letterSpacing","letter-spacing"]
    ].some(([key,property])=>{
      const value=String(css[key] || "").trim();
      const parentValue=String(parentStyle?.[key] || "").trim();
      return Boolean(inlineTypography(key,property))
        || Boolean(parentValue && value && value!==parentValue);
    });
    const markerSlots=Number(hasAuthoredColor)+Number(hasAuthoredTypography);
    const hasBorder=visibleBorder(css);
    const positionedStyle=activePositionedStyles?.get(element) || null;
    for (const key of cssList) {
      // Reserve bounded slots for the authored color/typography provenance.
      if (Object.keys(obj).length >= (32-markerSlots)) break;
      let value = String(css[key] || "").trim();
      if(key==="position") {
        if(positionedStyle) value="absolute";
        else if(activeRelativePositionParents?.has(element) || value==="relative") value="relative";
        else continue;
      }
      if(insetStyleKeys.has(key)) {
        const captured=positionedStyle?.[key]
          || (css.position==="relative" && insetLength.test(value) ? value : "");
        if(!captured)continue;
        value=captured;
      }
      if(["fontSize","lineHeight","letterSpacing"].includes(key) && !hasAuthoredTypography)continue;
      if(key==="color" && parentColor && value===parentColor && !hasAuthoredColor)continue;
      if(key==="backgroundColor" && transparentColor(value))continue;
      if(key==="borderColor" && !hasBorder)continue;
      if (styleKeys[key]?.includes(value) ||
          allowedLength.has(key) && value.length <= 16 && length.test(value) ||
          insetStyleKeys.has(key) && value.length <= 16 && insetLength.test(value) ||
          key === "padding" && value.length <= 64 && paddingShorthand.test(value) ||
          key === "captionSide" && element.tagName?.toLowerCase()==="caption" && element.parentElement?.tagName?.toLowerCase()==="table"
            && ["top","bottom"].includes(value) ||
          key === "borderSpacing" && element.tagName?.toLowerCase()==="table"
            && value.length <= 36 && borderSpacing.test(value) ||
          ["color","backgroundColor","borderColor"].includes(key) && value.length <= 96 && (color.test(value)||modernColor.test(value)) ||
          key === "gridTemplateColumns" && value.length <= 120 && grid.test(value) ||
          key === "aspectRatio" && value.length <= 64 && aspectRatio.test(value) ||
          key === "objectPosition" && value.length <= 96 && objectPosition.test(value) ||
          ["gridRowStart","gridRowEnd","gridColumnStart","gridColumnEnd"].includes(key) && gridLine.test(value) ||
          ["flexGrow","flexShrink"].includes(key) && flexFactor.test(value) ||
          key === "order" && order.test(value)) {
        obj[key] = value;
        if(key==="color" && hasAuthoredColor)obj.colorSource="authored";
      }
    }
    if(hasAuthoredTypography)obj.typographySource="authored";
    if(element.tagName?.toLowerCase()==="img") {
      // Keep the source's rendered image slot as a responsive upper bound.
      // Dropping it entirely lets standalone images grow to their intrinsic
      // asset size; replaying it as width would freeze Worker viewport pixels.
      let rect=null;
      try{rect=element.getBoundingClientRect?.();}catch(_){}
      const width=Number(rect?.width),height=Number(rect?.height);
      const validBox=Number.isFinite(width)&&Number.isFinite(height)&&
        width>=1&&height>=1&&width<=16384&&height<=16384;
      for(const key of ["width","minWidth","maxWidth","height","minHeight","maxHeight"])
        delete obj[key];
      if(validBox) {
        obj.maxWidth=String(Number(width.toFixed(6)))+"px";
        obj.aspectRatio=String(Number(width.toFixed(6)))+" / "+String(Number(height.toFixed(6)));
        // A centered block image may use auto margins; computed pixel margins
        // are viewport-specific, so restore the alignment semantically.
        let parentRect=null;
        try{parentRect=element.parentElement?.getBoundingClientRect?.();}catch(_){}
        const parentWidth=Number(parentRect?.width);
        const leftGap=Number(rect?.left)-Number(parentRect?.left);
        const rightGap=Number(parentRect?.right)-Number(rect?.right);
        if(Number.isFinite(parentWidth)&&parentWidth>width+2&&leftGap>1&&rightGap>1&&Math.abs(leftGap-rightGap)<=2) {
          obj.marginLeft="auto";
          obj.marginRight="auto";
        }
      }
    }
    return obj;
  }
  // MathML presentation attributes carry layout semantics that cannot be
  // reconstructed from text nodes alone (fraction rules, stretchy operators,
  // script sizing, matrix alignment and spacing). Capture only a narrow,
  // tag-aware allowlist; never forward arbitrary DOM attributes.
  const mathGlobalAttrs = new Set([
    "mathvariant","mathsize","mathcolor","mathbackground","displaystyle","scriptlevel","dir",
  ]);
  const mathAttrsByTag = {
    math:["display"],
    mo:["stretchy","fence","separator","symmetric","largeop","movablelimits","accent","form","lspace","rspace","minsize","maxsize"],
    mfrac:["linethickness","numalign","denomalign","bevelled"],
    msub:["subscriptshift"],msup:["superscriptshift"],msubsup:["subscriptshift","superscriptshift"],
    munder:["accentunder"],mover:["accent"],munderover:["accent","accentunder"],
    mspace:["width","height","depth"],
    mfenced:["open","close","separators"],
    menclose:["notation"],
    mtable:["align","rowalign","columnalign","rowspacing","columnspacing","frame","framespacing","equalrows","equalcolumns","side","minlabelspacing","columnwidth"],
    mtr:["rowalign","columnalign","groupalign"],
    mtd:["rowalign","columnalign","groupalign","rowspan","columnspan"],
    mpadded:["width","height","depth","lspace","voffset"],
    annotation:["encoding"],
  };
  const mathBooleanAttrs = new Set([
    "displaystyle","stretchy","fence","separator","symmetric","largeop",
    "movablelimits","accent","accentunder","bevelled","equalrows","equalcolumns",
  ]);
  const mathEnums = {
    mathvariant:["normal","bold","italic","bold-italic","double-struck","bold-fraktur",
      "script","bold-script","fraktur","sans-serif","bold-sans-serif",
      "sans-serif-italic","sans-serif-bold-italic","monospace","initial","tailed","looped","stretched"],
    mathsize:["small","normal","big"],
    display:["block","inline"],
    dir:["ltr","rtl"],
    form:["prefix","infix","postfix"],
    numalign:["left","center","right"],denomalign:["left","center","right"],
    align:["top","bottom","center","baseline","axis","left","right"],
    frame:["none","solid","dashed"],side:["left","right"],
    encoding:["application/x-tex","application/mathml-presentation+xml",
      "application/mathml-content+xml","text/plain"],
  };
  const mathLengthAttrs = new Set([
    "mathsize","width","height","depth","lspace","rspace","minsize","maxsize",
    "linethickness","subscriptshift","superscriptshift","minlabelspacing","voffset",
  ]);
  const mathLength = /^(?:[+-]?(?:\d{1,4}(?:\.\d{1,3})?|\.\d{1,3})(?:em|ex|px|pt|pc|in|cm|mm|%)|0)$/;
  const mathSpaceNames = new Set([
    "veryverythinmathspace","verythinmathspace","thinmathspace","mediummathspace",
    "thickmathspace","verythickmathspace","veryverythickmathspace",
  ]);
  const mathColor = /^(?:#[0-9a-f]{3,8}|rgba?\([0-9.,\s%]+\)|black|white|red|green|blue|gray|grey|transparent|currentColor)$/i;
  const mathAlignValues = {
    rowalign:new Set(["top","bottom","center","baseline","axis"]),
    columnalign:new Set(["left","center","right"]),
    groupalign:new Set(["left","center","right","decimalpoint"]),
  };
  const mathNotation = new Set(["longdiv","actuarial","radical","box","roundedbox","circle",
    "left","right","top","bottom","updiagonalstrike","downdiagonalstrike",
    "verticalstrike","horizontalstrike","madruwb"]);
  function safeMathAttr(tag,key,raw) {
    const local = mathAttrsByTag[tag] || [];
    if (!mathGlobalAttrs.has(key) && !local.includes(key)) return null;
    if (typeof raw !== "string" || raw !== raw.trim() || raw.length > 160 ||
        /[\u0000-\u001f\u007f]/.test(raw)) return null;
    if (mathBooleanAttrs.has(key)) return ["true","false"].includes(raw) ? raw : null;
    if (key === "mathsize") return mathEnums.mathsize.includes(raw) || (!raw.startsWith("-") && mathLength.test(raw)) ? raw : null;
    if (mathEnums[key]) return mathEnums[key].includes(raw) ? raw : null;
    if (key === "scriptlevel") {
      if (!/^[+-]?\d{1,2}$/.test(raw)) return null;
      const number = Number(raw);
      return Number.isInteger(number) && number >= -10 && number <= 10 ? raw : null;
    }
    if (key === "mathcolor" || key === "mathbackground") return mathColor.test(raw) || modernColor.test(raw) ? raw : null;
    if (mathLengthAttrs.has(key)) {
      if (mathSpaceNames.has(raw) || ["thin","medium","thick","infinity","auto","fit"].includes(raw)) return raw;
      if (key === "mathsize" && ["small","normal","big"].includes(raw)) return raw;
      return mathLength.test(raw) ? raw : null;
    }
    if (["rowspacing","columnspacing","framespacing","columnwidth"].includes(key)) {
      const tokens = raw.split(/\s+/);
      if (tokens.length < 1 || tokens.length > 16) return null;
      return tokens.every(token => token === "auto" || token === "fit" ||
        mathSpaceNames.has(token) || mathLength.test(token)) ? raw : null;
    }
    if (["rowalign","columnalign","groupalign"].includes(key)) {
      const tokens = raw.split(/\s+/), allowed = mathAlignValues[key];
      return tokens.length <= 16 && tokens.every(token => allowed.has(token)) ? raw : null;
    }
    if (key === "notation") {
      const tokens = raw.split(/\s+/);
      return tokens.length >= 1 && tokens.length <= 8 && tokens.every(token => mathNotation.has(token)) ? raw : null;
    }
    if (key === "rowspan" || key === "columnspan") {
      if (!/^\d{1,3}$/.test(raw)) return null;
      const number = Number(raw);
      return number >= 1 && number <= 256 ? raw : null;
    }
    if (key === "open" || key === "close" || key === "separators") {
      return /^[^<>\u0000-\u001f\u007f]{0,16}$/.test(raw) ? raw : null;
    }
    return null;
  }
  function safeMathAttributes(element) {
    const tag = String(element.tagName || "").toLowerCase();
    const result = {};
    const keys = [...mathGlobalAttrs,...(mathAttrsByTag[tag] || [])];
    for (const key of keys) {
      const raw = element.getAttribute?.(key);
      if (raw === null || raw === undefined) continue;
      const value = safeMathAttr(tag,key,raw);
      if (value !== null) result[key] = value;
    }
    return result;
  }

  // Width is bounded by the 30k-node and 6 MiB budgets too. A 160-child
  // fanout rejected the final 3a882b reply while a stale 333-node snapshot
  // remained published. Preserve DOM order/layout without synthetic wrappers.
  const MAX_NATIVE_CHILDREN = 8192;
  const MAX_NATIVE_DEPTH = 64;
  // Use the browser's composed-visible subtree, not only childNodes:
  // a chart/image can be entirely inside an OPEN Shadow DOM. A <slot>
  // renders assigned light-DOM nodes in place; never collect those twice.
  // Closed shadows and iframe contents remain unsupported/opaque.
  function composedChildren(element) {
    if (!(element instanceof Element)) return [...(element?.childNodes || [])];
    if (element.tagName?.toLowerCase()==="slot") {
      try {
        const assigned=element.assignedNodes?.({flatten:true});
        if (assigned?.length) return [...assigned];
      } catch (_) {}
    }
    const shadow=element.shadowRoot;
    return shadow?.mode==="open"
      ? [...(shadow.childNodes || [])] : [...(element.childNodes || [])];
  }
  function composedFind(root, accept, limit=40) {
    const found=[], seen=new Set(), stack=[{node:root,depth:0}];
    let visited=0;
    while(stack.length && found.length<limit && visited<30000){
      const {node,depth}=stack.pop();
      if(!(node instanceof Element)||seen.has(node))continue;
      seen.add(node);visited++;
      if(node!==root && node.matches?.(
          "nav,aside,header,footer,form,[role='menu'],[role='dialog'],[contenteditable='true'],[data-message-author-role='user']"))continue;
      if(accept(node))found.push(node);
      if(depth>=MAX_NATIVE_DEPTH)continue;
      const children=composedChildren(node);
      for(let index=children.length-1;index>=0;index--)
        stack.push({node:children[index],depth:depth+1});
    }
    return found;
  }
  function nativeDisclosurePanel(element) {
    const id=element.getAttribute?.("aria-controls");
    const role=String(element.getAttribute?.("role") || "").toLowerCase();
    const tag=element.tagName?.toLowerCase();
    const popup=element.getAttribute?.("aria-haspopup");
    if (!(tag==="button" && (!role || role==="button" || role==="combobox")
          || ["div","span"].includes(tag) && ["button","combobox"].includes(role))
        || (popup!==null && popup!==undefined && popup!=="false" && popup!=="listbox")
        || !["true","false"].includes(element.getAttribute?.("aria-expanded"))
        || typeof id!=="string" || !/^[A-Za-z0-9_:-]{1,128}$/.test(id))return null;
    const panel=element.getRootNode?.().getElementById?.(id);
    const panelRole=String(panel?.getAttribute?.("role") || "").toLowerCase();
    const implicitListbox=role==="combobox" && (popup===null || popup===undefined);
    if (!(panel instanceof Element) || panel===element || !panel.isConnected ||
        panel.getAttribute?.("id")!==id || panel.contains?.(element) ||
        panel.closest?.("form,nav,aside,header,footer,[role='menu'],[role='dialog'],[data-message-author-role='user'],[contenteditable='true']") ||
        ["menu","dialog","tree","grid"].includes(panelRole) ||
        (popup==="listbox" && panelRole!=="listbox") ||
        (panelRole==="listbox" && popup!=="listbox" && !implicitListbox) ||
        (role==="combobox" && panelRole!=="listbox"))return null;
    return panel;
  }

  function nativeDialogPortalSafe(element,panel,roots) {
    const id=element?.getAttribute?.("aria-controls");
    const rootNode=element?.getRootNode?.();
    const doc=element?.ownerDocument || (rootNode?.nodeType===9 ? rootNode : null);
    if (element?.getAttribute?.("aria-haspopup")!=="dialog" ||
        typeof id!=="string" || !/^[A-Za-z0-9_:-]{1,128}$/.test(id) ||
        !doc || rootNode!==doc || panel?.getRootNode?.()!==doc ||
        doc.getElementById?.(id)!==panel || !doc.body?.contains?.(panel) ||
        !roots?.some(root=>root?.isConnected && (root===element || root.contains?.(element))) ||
        roots.some(root=>root?.isConnected && (root===panel || root.contains?.(panel))) ||
        panel.closest?.("form,nav,aside,header,footer,[role='menu'],[data-message-author-role='user'],[contenteditable='true']"))
      return false;
    const ancestorDialog=panel.parentElement?.closest?.("dialog,[role='dialog'],[role='alertdialog']");
    if (ancestorDialog && ancestorDialog!==panel) return false;
    const idNodes=doc.querySelectorAll?.("[id]");
    if (idNodes && idNodes.length) {
      let matches=0;
      for (const node of idNodes) if (node.getAttribute?.("id")===id) matches++;
      if (matches!==1) return false;
    }
    return true;
  }

  function nativeDialogPortalOwnerForPanel(panel,roots) {
    const id=panel?.getAttribute?.("id");
    if (typeof id!=="string" || !id) return null;
    const owners=[];
    for (const root of roots || []) {
      if (!root?.isConnected) continue;
      owners.push(...composedFind(root,node=>
        node.getAttribute?.("aria-haspopup")==="dialog" &&
        node.getAttribute?.("aria-controls")===id,4));
      if (owners.length>1) return null;
    }
    return owners.length===1 ? owners[0] : null;
  }

  function nativeDialogPanelScopeIsCurrent(panel,roots) {
    const baseRoots=(roots || []).filter(root=>root && root!==panel);
    if (baseRoots.some(root=>root.isConnected && root.contains?.(panel))) return true;
    const owner=nativeDialogPortalOwnerForPanel(panel,baseRoots);
    return Boolean(owner && owner.getAttribute?.("aria-expanded")==="true" &&
      nativeDialogPortalSafe(owner,panel,baseRoots) && nativeDialogIsOpen(panel));
  }

  function nativeMenuDialogPopup(element, roots, allowExternalDialogPortal=false) {
    const popup=element.getAttribute?.("aria-haspopup");
    const id=element.getAttribute?.("aria-controls");
    if (!["menu","dialog"].includes(popup) ||
        typeof id!=="string" || !/^[A-Za-z0-9_:-]{1,128}$/.test(id)) return null;
    const panel=element.getRootNode?.().getElementById?.(id);
    const inRoots=roots?.some(root=>root?.isConnected && (root===panel || root.contains?.(panel)));
    const externalDialog=popup==="dialog" && allowExternalDialogPortal &&
      nativeDialogPortalSafe(element,panel,roots);
    if (!(panel instanceof Element) || panel===element || !panel.isConnected ||
        panel.getAttribute?.("id")!==id || panel.contains?.(element) ||
        (!inRoots && !externalDialog) ||
        panel.closest?.("form,nav,aside,header,footer,[data-message-author-role='user'],[contenteditable='true']"))
      return null;
    const tag=String(panel.tagName||"").toLowerCase();
    const role=String(panel.getAttribute?.("role")||"").toLowerCase();
    if (popup==="menu") {
      if (role!=="menu" || panel.closest?.("dialog,[role='dialog'],[role='alertdialog']")) return null;
      const disabled=panel.getAttribute?.("aria-disabled");
      if (disabled!==null && !["true","false"].includes(disabled)) return null;
    } else {
      if (!(tag==="dialog" || role==="dialog" || role==="alertdialog") ||
          (role && !["dialog","alertdialog"].includes(role)) ||
          panel.closest?.("[role='menu']")) return null;
      const modal=panel.getAttribute?.("aria-modal");
      if (modal!==null && !["true","false"].includes(modal)) return null;
    }
    return panel;
  }

  function nativeDialogIsOpen(dialog) {
    if (!(dialog instanceof Element) || !dialog.isConnected) return false;
    const tag=String(dialog.tagName || "").toLowerCase();
    const role=String(dialog.getAttribute?.("role") || "").toLowerCase();
    if (tag!=="dialog" && role!=="dialog" && role!=="alertdialog") return false;
    if (tag==="dialog" && dialog.open!==true) return false;
    if (dialog.getAttribute?.("aria-hidden")==="true") return false;
    const modal=dialog.getAttribute?.("aria-modal");
    if (modal!==null && modal!=="true" && modal!=="false") return false;
    const style=getComputedStyle(dialog),rect=dialog.getBoundingClientRect?.();
    return Boolean(rect && rect.width>0 && rect.height>0 &&
      style.display!=="none" && style.visibility!=="hidden");
  }

  function nativeElementVisible(element) {
    if (!(element instanceof Element) || !element.isConnected ||
        element.getAttribute?.("aria-hidden")==="true") return false;
    const style=getComputedStyle(element),rect=element.getBoundingClientRect?.();
    return Boolean(rect && rect.width>0 && rect.height>0 &&
      style.display!=="none" && style.visibility!=="hidden");
  }

  function controlLabel(element) {
    const labelled=[...(element.labels || [])]
      .map(label=>String(label.innerText || label.textContent || "").replace(/\s+/g," ").trim())
      .filter(Boolean).join(" ");
    const raw=element.getAttribute?.("aria-label") || element.getAttribute?.("title")
      || labelled || element.closest?.("label")?.textContent || "";
    return String(raw).replace(/\s+/g," ").trim().slice(0,160);
  }
  function plainText(node) {
    if (!node) return "";
    if (typeof node.innerText==="string" && node.innerText) return node.innerText;
    if (typeof node.textContent==="string" && node.textContent) return node.textContent;
    return [...(node.childNodes || [])].map(child=>child.nodeType===Node.TEXT_NODE
      ? String(child.nodeValue || "") : plainText(child)).join("");
  }
  // A modern native code widget has no live PRE. Do not borrow another
  // card's PRE or trust its copy attribute alone. Only the full editor
  // document already resolved by the request-owned reader can supply the
  // inert local Copy control; this does not read or click page controls.
  function verifiedModernEditorCopy(button,active,region,widget) {
    const scope=active?.nativeVerifiedReplyScope;
    if (active?.nativeMessageIdentityBound!==true || !scope?.isConnected
        || region?.scope!=="verified_native_assistant_selection"
        || region.roots?.length!==1 || region.roots[0]!==scope
        || !/^[A-Za-z0-9-]{12,100}$/.test(scope.getAttribute?.("data-chatgpt-selection-message-id")||"")
        || !widget?.isConnected || !scope.contains?.(widget)
        || widget.closest?.("[data-chatgpt-selection-message-id]")!==scope
        || widget.closest?.("[data-client-defined-widget]")!==widget
        || widget.parentElement?.closest?.("[data-client-defined-widget]")
        || widget.getAttribute("data-client-defined-widget")!=="code_block"
        || widget.querySelectorAll("[data-client-defined-widget]").length
        || !widget.contains(button) || button.closest?.("[data-client-defined-widget]")!==widget
        || button.tagName?.toLowerCase()!=="button" || button.getAttribute("aria-label")!=="Copy code"
        || button.getAttribute("type")!=="button"
        || typeof button.getAttributeNames!=="function"
        || button.getAttributeNames().length!==4
        || button.getAttributeNames().some(name=>!["aria-label","class","data-state","type"].includes(name))
        || button.getAttribute("form")!==null || button.getAttribute("formaction")!==null
        || button.getAttribute("aria-haspopup")!==null || button.getAttribute("aria-controls")!==null
        || button.closest?.("form,nav,aside,header,footer,[role='dialog'],[role='menu'],[data-message-author-role='user']"))
      return "";
    // Require the observed static icon-only affordance, not a link, nested
    // interactive control or arbitrary visible content. Its icon is not
    // serialized; the local renderer uses the existing inert Copy control.
    const onlyElementChild=(parent,child)=>parent?.childNodes?.length===1 && parent.childNodes[0]===child;
    const icon=button.children?.length===1 ? button.children[0] : null;
    const use=icon?.children?.length===1 ? icon.children[0] : null;
    if (icon?.tagName?.toLowerCase()!=="svg" || use?.tagName?.toLowerCase()!=="use"
        || icon.namespaceURI!=="http://www.w3.org/2000/svg" || use.namespaceURI!=="http://www.w3.org/2000/svg"
        || !onlyElementChild(button,icon) || !onlyElementChild(icon,use) || use.childNodes?.length
        || icon.getAttribute("aria-hidden")!=="true" || icon.getAttribute("focusable")!=="false"
        || typeof icon.getAttributeNames!=="function" || typeof use.getAttributeNames!=="function"
        || icon.getAttributeNames().some(name=>!["aria-hidden","class","focusable","height","viewBox","width","xmlns"].includes(name))
        || use.getAttributeNames().some(name=>!["class","fill","href"].includes(name))
        || (icon.getAttribute("xmlns")!==null && icon.getAttribute("xmlns")!=="http://www.w3.org/2000/svg")
        || (use.getAttribute("fill")!==null && !/^(?:currentColor|none|inherit|black|white|#(?:[0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8}))$/i.test(use.getAttribute("fill"))))
      return "";
    for(const name of ["width","height"]) {
      const value=icon.getAttribute(name);
      if(value!==null && (!/^(?:\d{1,4})(?:\.\d{1,4})?(?:px|em)?$/.test(value)
          || !Number.isFinite(parseFloat(value)) || parseFloat(value)<=0 || parseFloat(value)>1000)) return "";
    }
    const viewBox=icon.getAttribute("viewBox");
    if(viewBox!==null) {
      if(!/^-?\d+(?:\.\d+)?(?:\s+-?\d+(?:\.\d+)?){3}$/.test(viewBox) || viewBox.length>64) return "";
      const values=viewBox.split(/\s+/).map(Number);
      if(values.some(value=>!Number.isFinite(value)||Math.abs(value)>1000) || values[2]<=0 || values[3]<=0) return "";
    }
    // Same exact relative startup sprite format as the existing structured
    // proof. Match the real static fragment; never resolve or fetch a URL.
    const href=use.getAttribute("href");
    if (typeof href!=="string"
        || !/^\/cdn\/assets\/startup-v2\/optimized\/assets\/icons-[a-f0-9]{16,64}\.svg#codex-icon-square-on-square-light-20$/.test(href))
      return "";
    const markers=[...widget.querySelectorAll("[data-chatgpt-copy-code]")];
    const blocks=[...widget.querySelectorAll("[data-code-block]")];
    const editors=[...widget.querySelectorAll(".cm-editor,.monaco-editor")];
    if (markers.length!==1 || blocks.length!==1 || editors.length!==1
        || widget.querySelectorAll("pre").length) return "";
    const marker=markers[0],block=blocks[0],editor=editors[0];
    if (marker.tagName?.toLowerCase()!=="div" || block.tagName?.toLowerCase()!=="div"
        || block.getAttribute("data-code-block")!=="true"
        || marker.parentElement!==widget || block.parentElement!==marker
        || !marker.contains(button)
        || !block.contains(editor) || !editor.matches?.(".cm-editor")) return "";
    const toolbars=[...widget.querySelectorAll("[data-code-block-controls]")];
    const toolbar=toolbars[0];
    if(toolbars.length!==1 || toolbar.tagName?.toLowerCase()!=="div"
        || toolbar.getAttribute("role")!=="presentation"
        || typeof toolbar.getAttributeNames!=="function"
        || toolbar.getAttributeNames().some(name=>!["class","data-code-block-controls","role"].includes(name))
        || !marker.contains(toolbar) || editor.contains(toolbar)
        || button.parentElement!==toolbar || toolbar.children.length!==3
        || [...toolbar.childNodes].some(node=>node.nodeType===Node.TEXT_NODE && String(node.nodeValue||"").trim()))
      return "";
    const controls=new Map();
    const expectedControls=new Set(["Enable word wrap","Copy code","Run code","Scroll to bottom"]);
    for(const control of widget.querySelectorAll("button,[role='button']")) {
      const aria=control.getAttribute("aria-label"),title=control.getAttribute("title"),label=aria||title;
      if(control.tagName?.toLowerCase()!=="button" || !expectedControls.has(label)
          || (aria!==null && aria!==label) || (title!==null && title!==label)
          || controls.has(label) || !marker.contains(control) || editor.contains(control)
          || control.parentElement?.closest("button,[role='button']")
          || control.closest?.("[data-client-defined-widget]")!==widget)
        return "";
      controls.set(label,control);
    }
    if(controls.size!==expectedControls.size || controls.get("Copy code")!==button
        || !["Enable word wrap","Copy code","Run code"].every(label=>controls.get(label)?.parentElement===toolbar)
        || toolbar.contains(controls.get("Scroll to bottom"))
        || controls.get("Scroll to bottom").getAttribute("aria-hidden")!=="true"
        || controls.get("Scroll to bottom").getAttribute("tabindex")!=="-1")
      return "";
    const language=marker.getAttribute("data-language");
    const content=editor.querySelectorAll(".cm-content");
    if (typeof language!=="string" || !/^[A-Za-z0-9_+.#-]{1,40}$/.test(language)
        || block.getAttribute("data-language")!==language || content.length!==1
        || content[0].getAttribute("data-language")!==language
        || content[0].getAttribute("role")!=="textbox"
        || content[0].getAttribute("contenteditable")!=="true"
        || content[0].getAttribute("aria-label")!=="Edit code") return "";
    // The resolved reader's full document is valid even if the editor is
    // viewport-virtualized; however this new control is only evidenced for
    // the nonvirtualized observed widget. Don't add unsupported copies.
    if (editor.querySelector?.(".cm-gap")) return "";
    const strictlyVisible=node=>{
      for(let current=node;current;current=current.parentElement) {
        if(!nativeElementVisible(current) || current.matches?.("[hidden],[aria-hidden='true']"))return false;
        const style=getComputedStyle(current),opacity=Number(style.opacity);
        if(style.visibility!=="visible" || style.display==="none" || style.contentVisibility==="hidden"
            || !Number.isFinite(opacity) || opacity<=0)return false;
        if(current===scope)return true;
      }
      return false;
    };
    if (![button,editor,content[0],marker,block,widget,toolbar].every(strictlyVisible)) return "";
    const docs=active.nativeEditorDocs;
    if (!docs || docs.size!==active.nativeEditorStateCandidateCount
        || active.nativeEditorStateResolvedCount!==active.nativeEditorStateCandidateCount
        || typeof docs.get!=="function") return "";
    const trusted=docs.get(editor);
    if (!["codemirror-state-v297","react-owned-code-v302"].includes(trusted?.source)
        || typeof trusted.text!=="string" || !trusted.text.trim() || trusted.text.length>150000
        || marker.getAttribute("data-chatgpt-copy-code")!==trusted.text) return "";
    return trusted.text;
  }
  function copyCodeForButton(button,active,region) {
    const widget=button.closest?.("[data-client-defined-widget='code_block']");
    if(widget) return verifiedModernEditorCopy(button,active,region,widget);
    let scope=button.parentElement;
    for(let depth=0;scope && depth<4;depth++,scope=scope.parentElement) {
      const blocks=composedFind(scope,node=>node.tagName?.toLowerCase()==="pre",3);
      if(blocks.length>1) return "";
      if(blocks.length===1) {
        const code=composedFind(blocks[0],node=>node.tagName?.toLowerCase()==="code",2)[0] || blocks[0];
        const text=String(code.textContent ?? code.innerText ?? "");
        if(text && text.length<=150000) return text;
        return "";
      }
    }
    return "";
  }
  function safeOptionText(value,limit=128) {
    return typeof value==="string" && value.length<=limit &&
      !/[\u0000-\u001f\u007f]/.test(value);
  }
  function snapshot(active) {
    if (active) { active.nativeStructuralFailure = ""; active.nativeStructuralMaxChildren = 0; active.nativeSvgChartsCaptured = 0; active.nativeGraphicsUnsupported = 0; active.nativeCanvasOmitted = 0; active.nativeCodeEditorCaptured = 0; }
    if (!active?.submitStartedAt || typeof Element === "undefined") return null;
    const candidate = active.lastCandidateNode;
    if (!(candidate instanceof Element) || !candidate.isConnected) {
      active.nativeStructuralFailure = "reply-candidate-unavailable";
      return null;
    }
    const reply = candidate.closest?.("[data-message-author-role='assistant'],[data-testid^='conversation-turn']")
      || candidate;
    if (reply.matches?.("[data-message-author-role='user']") || reply.closest?.("nav,aside")) return null;
    let nodes = 0, chars = 0, images = 0, canvasRasters = 0, canvasPixels = 0;
    const canvasElements = [];
    // Sample only the already-proven reply subtree. Never request a context
    // from the original canvas (which could mutate WebGL/2D state).
    const captureCanvas = element => {
      if (!scopedRoots?.length || canvasRasters >= 4 || typeof document === "undefined" ||
          element.closest?.("form,nav,aside,header,footer,[data-message-author-role='user']")) return null;
      const rect = element.getBoundingClientRect?.();
      const width = Number(element.width), height = Number(element.height);
      if (!rect || rect.width < 40 || rect.height < 40 || !Number.isInteger(width) ||
          !Number.isInteger(height) || width < 1 || height < 1 || width > 16384 || height > 16384) return null;
      const style = getComputedStyle(element);
      if (style.display==="none" || style.visibility==="hidden" || style.opacity==="0") return null;
      const remaining=12*1024*1024-canvasPixels;
      if(remaining<1)return null;
      const maxScale=Math.min(1,4096/width,4096/height,Math.sqrt(remaining/(width*height)));
      const surfaceWidth=Math.max(1,Math.floor(width*maxScale));
      const surfaceHeight=Math.max(1,Math.floor(height*maxScale));
      if(surfaceWidth*surfaceHeight>remaining)return null;
      try {
        const output = document.createElement("canvas");
        let sourcePixelsVerified=false;
        // Never inspect or mutate the source WebGL/2D context. A successful
        // readback from this detached 2D copy proves the source is origin-clean.
        // If it is clean but between paints, retain a live-only surface so
        // WebCodecs can sample the next normal browser paint.
        for(const factor of [1,0.75,0.5,0.375,0.25,0.1875]){
          output.width = Math.max(1,Math.floor(surfaceWidth*factor));
          output.height = Math.max(1,Math.floor(surfaceHeight*factor));
          if(output.width*output.height>remaining)continue;
          const ctx = output.getContext("2d",{willReadFrequently:true});
          if (!ctx) return null;
          ctx.drawImage(element,0,0,output.width,output.height);
          let pixels;
          try{pixels=ctx.getImageData(0,0,output.width,output.height).data;}
          catch(_){return null;} // tainted/inaccessible buffers fail closed
          sourcePixelsVerified=true;
          let visible = false, varied = false;
          for (let i=0;i<pixels.length;i+=4) {
            if (pixels[i+3]) visible=true;
            if (pixels[i]!==pixels[0] || pixels[i+1]!==pixels[1] ||
                pixels[i+2]!==pixels[2] || pixels[i+3]!==pixels[3]) varied=true;
            if (visible && varied) break;
          }
          if (!visible || !varied) break;
          let uri="";
          try{uri=output.toDataURL("image/png");}catch(_){return null;}
          const png = uri.startsWith("data:image/png;base64,") ? uri.slice(22) : "";
          if (!png || !/^[A-Za-z0-9+/]+={0,2}$/.test(png)) return null;
          if(png.length>933336)continue;
          const surfaceId=canvasElements.length;
          canvasElements.push(element);
          canvasRasters++;
          canvasPixels+=output.width*output.height;
          return {tag:"canvas_raster",png,width:output.width,height:output.height,surface_id:surfaceId};
        }
        if(sourcePixelsVerified && surfaceWidth>=2 && surfaceHeight>=2){
          const surfaceId=canvasElements.length;
          canvasElements.push(element);
          canvasRasters++;
          canvasPixels+=surfaceWidth*surfaceHeight;
          return {tag:"canvas_surface",width:surfaceWidth,height:surfaceHeight,surface_id:surfaceId};
        }
        return null;
      } catch (_) { return null; } // tainted canvas, inaccessible or lost context
    };
    let truncated = false;
    const revision = Math.max(active.nativeRevision || 0, active.nativeSentRevision || 0) + 1;
    const controlTargets = new Map();
    let controlIndex = 0;
    const tabGroupIds = new Map();
    let tabGroupIndex = 0;
    const tabGroupId = tabList => {
      if (!tabList || tabGroupIndex >= 9999) return "";
      if (!tabGroupIds.has(tabList)) tabGroupIds.set(tabList,"tg_"+(++tabGroupIndex));
      return tabGroupIds.get(tabList);
    };
    const listboxGroupIds = new Map();
    let listboxGroupIndex = 0;
    const listboxGroupId = listbox => {
      if (!listbox || listboxGroupIndex >= 9999) return "";
      if (!listboxGroupIds.has(listbox)) listboxGroupIds.set(listbox,"lb_"+(++listboxGroupIndex));
      return listboxGroupIds.get(listbox);
    };
    const treeGroupIds = new Map();
    let treeGroupIndex = 0;
    const treeGroupId = tree => {
      if (!tree || treeGroupIndex >= 9999) return "";
      if (!treeGroupIds.has(tree)) treeGroupIds.set(tree,"tr_"+(++treeGroupIndex));
      return treeGroupIds.get(tree);
    };
    const gridGroupIds = new Map();
    let gridGroupIndex = 0;
    const gridGroupId = grid => {
      if (!grid || gridGroupIndex >= 9999) return "";
      if (!gridGroupIds.has(grid)) gridGroupIds.set(grid,"gr_"+(++gridGroupIndex));
      return gridGroupIds.get(grid);
    };
    const treegridGroupIds = new Map();
    let treegridGroupIndex = 0;
    const treegridGroupId = treegrid => {
      if (!treegrid || treegridGroupIndex >= 9999) return "";
      if (!treegridGroupIds.has(treegrid)) treegridGroupIds.set(treegrid,"tgr_"+(++treegridGroupIndex));
      return treegridGroupIds.get(treegrid);
    };
    const ariaRadioGroups=new Map();
    const selectedAriaRadios=new Set();
    const ariaRadioGroupId=group=>{
      if(!group || ariaRadioGroups.size>=9999)return "";
      if(!ariaRadioGroups.has(group))ariaRadioGroups.set(group,"aria:"+(ariaRadioGroups.size+1));
      return ariaRadioGroups.get(group);
    };
    const bindControl = (element, kind, group=null, roots=null, multiselectable=false, identity=null) => {
      if (revision > 999999 || controlIndex >= 9999) return null;
      const id = "nc_" + revision + "_" + (++controlIndex);
      controlTargets.set(id, {element, kind, group, roots, multiselectable, identity});
      return id;
    };
    // 17b4 exceeded the previous 3,200-node budget while the rich reply
    // was still growing; the hard byte/depth/text budgets remain unchanged.
    const textBudget = 300000;
    const ignore = element => element.matches?.(banned) || !!element.closest?.("nav,aside,footer");
    const build = (element, depth, inMath = false, inSvg = false, inCode = false) => {
      if (depth > MAX_NATIVE_DEPTH || nodes >= 30000) {
        active.nativeStructuralFailure = depth > MAX_NATIVE_DEPTH ? "max-depth" : "max-nodes";
        truncated = true;
        return null;
      }
      if (element.nodeType === Node.TEXT_NODE) {
        const raw = String(element.nodeValue || "");
        // Windows v1.0.4 verified that code blocks may carry whitespace-only
        // newline/indent text nodes. Never discard them inside <pre>/<code>.
        if (!raw.trim() && !inCode) return null;
        if (chars + raw.length > textBudget) {
          active.nativeStructuralFailure = "max-text";
          truncated = true;
          return null;
        }
        chars += raw.length; nodes += 1;
        // Standalone text under a MathML container cannot be wrapped in an
        // HTML span: the service rejects foreign HTML inside MathML.
        return {tag:inMath ? "mtext" : inSvg ? "tspan" : "span",text:raw};
      }
      if (!(element instanceof Element)) return null;
      const tag = element.tagName.toLowerCase();
      // Generated-image cards AND charts can be rendered inside inert-looking
      // <button> wrappers. Never copy control labels, action attributes, or
      // handlers. Preserve the actual IMG and TOP-LEVEL SVG roots in DOM order.
      // An earlier predicate matched every SVG descendant (path/g/rect), thus
      // duplicating graphics and exhausting the 40-candidate cap before a
      // later image. Apply visibility before the bounded match limit.
      const semanticRole=String(element.getAttribute?.("role") || "").toLowerCase();
      const ariaDisabledRaw=element.getAttribute?.("aria-disabled");
      if(ariaDisabledRaw!==null && !["true","false"].includes(ariaDisabledRaw))return null;
      const popupKind=element.getAttribute?.("aria-haspopup");
      if ((popupKind==="menu" || popupKind==="dialog") &&
          element.getAttribute?.("aria-expanded")!==null &&
          !(popupKind==="menu" && semanticRole==="menuitem" && element.closest?.("[role='menu']"))) {
        const roots=scopedRoots?.length?scopedRoots:[reply];
        const expanded=element.getAttribute?.("aria-expanded");
        const panel=nativeMenuDialogPopup(element,roots,Boolean(baseScopedRoots?.length));
        const externalDialog=Boolean(panel && popupKind==="dialog" &&
          !roots.some(root=>root===panel || root.contains?.(panel)));
        if (externalDialog && !portalDialogOwners.has(panel)) return null;
        const label=controlLabel(element) || plainText(element).replace(/\s+/g," ").trim();
        const computed=getComputedStyle(element),rect=element.getBoundingClientRect?.();
        if (tag!=="button" || element.getAttribute?.("type")!=="button" ||
            (semanticRole && semanticRole!=="button") ||
            !["true","false"].includes(expanded) || !panel ||
            !label || label.length>160 || element.form ||
            element.closest?.("form,nav,aside,header,footer,[role='menu'],[role='dialog'],[role='alertdialog'],[contenteditable='true'],[data-message-author-role='user']") ||
            element.parentElement?.closest?.("a[href],button,[role='button'],[role='link']") ||
            !roots.some(root=>root?.isConnected && (root===element || root.contains?.(element))) ||
            !rect || rect.width<=0 || rect.height<=0 ||
            computed.display==="none" || computed.visibility==="hidden" ||
            (popupKind==="dialog" && expanded==="true" && !nativeDialogIsOpen(panel)) ||
            (popupKind==="menu" && expanded==="true" &&
              (getComputedStyle(panel).display==="none" || getComputedStyle(panel).visibility==="hidden" ||
                panel.getAttribute?.("aria-hidden")==="true"))) return null;
        if(chars+label.length>textBudget){
          active.nativeStructuralFailure="interactive-popup-trigger-label-budget";
          truncated=true;
          return null;
        }
        chars+=label.length;
        nodes+=1;
        const disabled=Boolean(element.disabled || element.matches?.(":disabled") ||
          element.getAttribute?.("aria-disabled")==="true" ||
          panel.getAttribute?.("aria-disabled")==="true");
        const targetRoots=roots.some(root=>root===panel || root.contains?.(panel))
          ? [...roots] : [...roots,panel];
        const interactionId=bindControl(element,"popup-trigger",panel,targetRoots,false,
          {popupKind,popupId:panel.getAttribute("id")});
        if(!interactionId)return null;
        const control={kind:"toggle",label,disabled,pressed:expanded==="true",role:"disclosure"};
        if(externalDialog)control.popup_kind="dialog";
        return {tag:"button",interaction_id:interactionId,style:safeStyle(element),control};
      }
      if(element.getAttribute?.("aria-expanded")!==null && element.getAttribute?.("aria-expanded")!==undefined &&
          (tag==="button" && (!semanticRole || ["button","combobox"].includes(semanticRole)) ||
           ["div","span"].includes(tag) && ["button","combobox"].includes(semanticRole))){
        const panel=nativeDisclosurePanel(element);
        const roots=scopedRoots?.length?scopedRoots:[reply];
        const label=controlLabel(element) || plainText(element).replace(/\s+/g," ").trim();
        const computed=getComputedStyle(element);
        if(!panel || !roots.some(root=>root===panel || root.contains?.(panel)) ||
            !roots.some(root=>root===element || root.contains?.(element)) ||
            !label || label.length>160 || element.form ||
            element.closest?.("form,nav,aside,footer,header,[role='menu'],[role='dialog'],[contenteditable='true']") ||
            element.parentElement?.closest?.("a[href],button,[role='button'],[role='link']") ||
            computed.display==="none" || computed.visibility==="hidden")return null;
        if(chars+label.length>textBudget){
          active.nativeStructuralFailure="interactive-disclosure-label-budget";truncated=true;return null;
        }
        chars+=label.length;nodes++;
        const interactionId=bindControl(element,"aria-disclosure",panel,[...roots]);
        if(!interactionId)return null;
        return {tag:"button",interaction_id:interactionId,style:safeStyle(element),
          control:{kind:"toggle",role:"disclosure",label,
            disabled:Boolean(element.disabled || element.matches?.(":disabled") || element.getAttribute?.("aria-disabled")==="true"),
            pressed:element.getAttribute("aria-expanded")==="true"}};
      }
      if(semanticRole==="menuitem" && popupKind==="menu"){
        const menu=element.closest?.("[role='menu']");
        const menuDisabledRaw=menu?.getAttribute?.("aria-disabled");
        const expanded=element.getAttribute?.("aria-expanded");
        const controls=element.getAttribute?.("aria-controls");
        const label=controlLabel(element) || plainText(element).replace(/\s+/g," ").trim();
        const roots=scopedRoots?.length?scopedRoots:[reply];
        const panel=nativeMenuDialogPopup(element,roots);
        const panelDisabledRaw=panel?.getAttribute?.("aria-disabled");
        const computed=getComputedStyle(element);
        if(!["button","div","span"].includes(tag) || !menu || !panel || panel===menu ||
            !["true","false"].includes(expanded) || typeof controls!=="string" ||
            panel.getAttribute?.("id")!==controls || panel.contains?.(element) ||
            (menuDisabledRaw!==null && !["true","false"].includes(menuDisabledRaw)) ||
            (panelDisabledRaw!==null && !["true","false"].includes(panelDisabledRaw)) ||
            !label || label.length>160 || element.form ||
            element.closest?.("form,nav,aside,footer,header,[role='dialog'],[role='alertdialog'],[contenteditable='true'],[data-message-author-role='user']") ||
            menu.closest?.("form,nav,aside,footer,header,[role='dialog'],[role='alertdialog'],[contenteditable='true'],[data-message-author-role='user']") ||
            element.parentElement?.closest?.("a[href],button,[role='button'],[role='link']") ||
            !roots.some(root=>root===menu || root.contains?.(menu)) ||
            !roots.some(root=>root===panel || root.contains?.(panel)) ||
            !roots.some(root=>root===element || root.contains?.(element)) ||
            !nativeElementVisible(menu) ||
            (expanded==="true" && !nativeElementVisible(panel)) ||
            computed.display==="none" || computed.visibility==="hidden")return null;
        if(chars+label.length>textBudget){
          active.nativeStructuralFailure="interactive-menu-submenu-label-budget";
          truncated=true;
          return null;
        }
        chars+=label.length;
        nodes+=1;
        const disabled=Boolean(element.disabled || element.matches?.(":disabled") ||
          element.getAttribute?.("aria-disabled")==="true" || menuDisabledRaw==="true" ||
          panelDisabledRaw==="true");
        const interactionId=bindControl(element,"menu-submenu",panel,[...roots],false,
          {popupKind:"menu",popupId:controls,parentMenu:menu});
        if(!interactionId)return null;
        return {tag:"button",interaction_id:interactionId,style:safeStyle(element),
          control:{kind:"toggle",label,disabled,pressed:expanded==="true",role:"disclosure"}};
      }
      if(semanticRole==="menuitem"){
        const menu=element.closest?.("[role='menu']");
        const menuDisabledRaw=menu?.getAttribute?.("aria-disabled");
        const popup=element.getAttribute?.("aria-haspopup");
        const expanded=element.getAttribute?.("aria-expanded");
        const controls=element.getAttribute?.("aria-controls");
        const label=controlLabel(element) || plainText(element).replace(/\s+/g," ").trim();
        const computed=getComputedStyle(element);
        const roots=scopedRoots?.length?scopedRoots:[reply];
        if(!["button","div","span"].includes(tag) || !menu || menu===element ||
            (menuDisabledRaw!==null && !["true","false"].includes(menuDisabledRaw)) ||
            (popup!==null && popup!=="false") || controls!==null ||
            expanded!==null || !label || label.length>160 || element.form ||
            element.closest?.("form,nav,aside,footer,header,[role='dialog'],[contenteditable='true'],[data-message-author-role='user']") ||
            menu.closest?.("form,nav,aside,footer,header,[role='dialog'],[contenteditable='true'],[data-message-author-role='user']") ||
            element.parentElement?.closest?.("a[href],button,[role='button'],[role='link']") ||
            !roots.some(root=>root===menu || root.contains?.(menu)) ||
            !roots.some(root=>root===element || root.contains?.(element)) ||
            computed.display==="none" || computed.visibility==="hidden" ||
            !nativeElementVisible(menu))return null;
        if(chars+label.length>textBudget){
          active.nativeStructuralFailure="interactive-menuitem-label-budget";
          truncated=true;
          return null;
        }
        chars+=label.length;
        nodes+=1;
        const disabled=Boolean(element.disabled || element.matches?.(":disabled") ||
          element.getAttribute?.("aria-disabled")==="true" || menuDisabledRaw==="true");
        const interactionId=bindControl(element,"menu-action",menu,[...roots]);
        if(!interactionId)return null;
        return {tag:"button",interaction_id:interactionId,style:safeStyle(element),
          control:{kind:"action",label,disabled}};
      }
      if(semanticRole==="radio"){
        const group=element.closest?.("[role='radiogroup']");
        const groupDisabledRaw=group?.getAttribute?.("aria-disabled");
        const checked=element.getAttribute?.("aria-checked");
        const label=controlLabel(element) || plainText(element).replace(/\s+/g," ").trim();
        const computed=getComputedStyle(element);
        if(!["button","div","span"].includes(tag) || !group || group===element ||
            (groupDisabledRaw!==null && !["true","false"].includes(groupDisabledRaw)) ||
            !["true","false"].includes(checked) || !label || label.length>160 ||
            element.form || element.closest?.("form,nav,aside,footer,header,[role='menu'],[role='dialog'],[contenteditable='true']") ||
            element.parentElement?.closest?.("a[href],button,[role='button'],[role='link']") ||
            computed.display==="none" || computed.visibility==="hidden")return null;
        const groupId=ariaRadioGroupId(group);
        if(!groupId)return null;
        if(checked==="true"){
          if(selectedAriaRadios.has(groupId)){
            active.nativeStructuralFailure="interactive-radio-multiple-selection";
            truncated=true;return null;
          }
          selectedAriaRadios.add(groupId);
        }
        if(chars+label.length>textBudget){
          active.nativeStructuralFailure="interactive-radio-label-budget";
          truncated=true;return null;
        }
        chars+=label.length;nodes++;
        const disabled=Boolean(element.disabled || element.matches?.(":disabled") ||
            element.getAttribute?.("aria-disabled")==="true" || group.getAttribute?.("aria-disabled")==="true");
        const interactionId=bindControl(element,"aria-radio",group);
        if(!interactionId)return null;
        return {tag:"input",interaction_id:interactionId,style:safeStyle(element),
          control:{kind:"radio",label,disabled,checked:checked==="true",group:groupId}};
      }
      if (semanticRole === "tab") {
        const tabList=element.closest?.("[role='tablist']");
        const tabListDisabledRaw=tabList?.getAttribute?.("aria-disabled");
        const selectedRaw=element.getAttribute?.("aria-selected");
        const label=controlLabel(element) || plainText(element).replace(/\s+/g," ").trim();
        if (!tabList || tabList===element || !label || label.length>160
            || (tabListDisabledRaw!==null && !["true","false"].includes(tabListDisabledRaw))
            || !["true","false"].includes(selectedRaw)
            || element.form
            || element.closest?.("nav,aside,footer,header,form,[role='menu'],[role='dialog'],[contenteditable='true'],[data-message-author-role='user']")
            || element.parentElement?.closest?.("a[href],button,[role='button'],[role='link']")) return null;
        const group=tabGroupId(tabList);
        if (!group) return null;
        if(chars+label.length>textBudget) {
          active.nativeStructuralFailure="interactive-tab-label-budget";
          truncated=true;
          return null;
        }
        chars+=label.length;
        nodes+=1;
        const disabled=Boolean(element.disabled || element.matches?.(":disabled")
          || element.getAttribute?.("aria-disabled")==="true" || tabList.getAttribute?.("aria-disabled")==="true");
        const interactionId=bindControl(element,"tab",tabList);
        if(!interactionId)return null;
        return {
          tag:"button",
          interaction_id:interactionId,
          style:safeStyle(element),
          control:{kind:"tab",label,disabled,selected:selectedRaw==="true",group},
        };
      }
      if (["div","span"].includes(tag) && semanticRole==="button" &&
          element.getAttribute?.("aria-pressed")!==null) {
        const pressedRaw=element.getAttribute?.("aria-pressed");
        const label=controlLabel(element) || plainText(element).replace(/\\s+/g," ").trim();
        const computed=getComputedStyle(element),rect=element.getBoundingClientRect?.();
        if (!["true","false"].includes(pressedRaw) || !label || label.length>160 ||
            element.form || element.getAttribute?.("aria-haspopup")!==null && element.getAttribute?.("aria-haspopup")!=="false" ||
            element.getAttribute?.("aria-controls")!==null || element.getAttribute?.("aria-expanded")!==null ||
            element.closest?.("form,nav,aside,footer,header,[role='menu'],[role='dialog'],[role='alertdialog'],[contenteditable='true'],[data-message-author-role='user']") ||
            element.parentElement?.closest?.("a[href],button,[role='button'],[role='link']") ||
            !rect || rect.width<=0 || rect.height<=0 ||
            computed.display==="none" || computed.visibility==="hidden") return null;
        if(chars+label.length>textBudget){
          active.nativeStructuralFailure="interactive-custom-toggle-label-budget";
          truncated=true;
          return null;
        }
        chars+=label.length;
        nodes+=1;
        const disabled=Boolean(element.disabled || element.matches?.(":disabled") ||
          element.getAttribute?.("aria-disabled")==="true");
        const interactionId=bindControl(element,"toggle");
        if(!interactionId)return null;
        return {tag:"button",interaction_id:interactionId,style:safeStyle(element),
          control:{kind:"toggle",label,disabled,pressed:pressedRaw==="true"}};
      }
      if (["div","span"].includes(tag) && semanticRole==="button") {
        const dialog=element.closest?.("dialog,[role='dialog'],[role='alertdialog']");
        const roots=scopedRoots?.length?scopedRoots:[reply];
        const dialogSafe=Boolean(dialog && nativeDialogIsOpen(dialog) &&
          roots.some(root=>root===dialog || root.contains?.(dialog)) &&
          !dialog.closest?.("form,nav,aside,header,footer,[data-message-author-role='user'],[contenteditable='true']"));
        const label=controlLabel(element) || plainText(element).replace(/\\s+/g," ").trim();
        const computed=getComputedStyle(element),rect=element.getBoundingClientRect?.();
        if(element.form || !label || label.length>160 ||
            (element.getAttribute?.("aria-haspopup")!==null && element.getAttribute?.("aria-haspopup")!=="false") ||
            element.getAttribute?.("aria-controls")!==null ||
            element.getAttribute?.("aria-expanded")!==null ||
            element.closest?.("form,nav,aside,footer,header,[role='menu'],[data-message-author-role='user'],[contenteditable='true']") ||
            (!dialogSafe && element.closest?.("[role='dialog'],[role='alertdialog']")) ||
            element.parentElement?.closest?.("a[href],button,[role='button'],[role='link']") ||
            !rect || rect.width<=0 || rect.height<=0 ||
            computed.display==="none" || computed.visibility==="hidden" ||
            !nativeElementVisible(element) ||
            !roots.some(root=>root===element || root.contains?.(element))) return null;
        if(chars+label.length>textBudget){
          active.nativeStructuralFailure="interactive-custom-action-label-budget";
          truncated=true;
          return null;
        }
        chars+=label.length;
        nodes+=1;
        const disabled=Boolean(element.disabled || element.matches?.(":disabled") ||
          element.getAttribute?.("aria-disabled")==="true");
        const interactionId=bindControl(element,dialogSafe?"dialog-action":"action",
          dialogSafe?dialog:null,dialogSafe?[...roots]:null);
        if(!interactionId)return null;
        return {tag:"button",interaction_id:interactionId,style:safeStyle(element),
          control:{kind:"action",label,disabled}};
      }
      if (tag === "button") {
        const dialog=element.closest?.("dialog,[role='dialog'],[role='alertdialog']");
        const roots=scopedRoots?.length?scopedRoots:[reply];
        const dialogSafe=Boolean(dialog && nativeDialogIsOpen(dialog) &&
          roots.some(root=>root===dialog || root.contains?.(dialog)) &&
          !dialog.closest?.("form,nav,aside,header,footer,[data-message-author-role='user'],[contenteditable='true']"));
        if (element.closest?.("nav,aside,footer,header,form,[role='menu']") ||
            (dialog && !dialogSafe) ||
            element.parentElement?.closest?.("a[href],button,[role='button'],[role='link']"))
          return null;
        if (["checkbox","switch"].includes(semanticRole)) {
          const checkedRaw=element.getAttribute?.("aria-checked");
          const label=controlLabel(element) || plainText(element).replace(/\s+/g," ").trim();
          if (!["true","false"].includes(checkedRaw) || !label || label.length>160 || element.form)
            return null;
          if(chars+label.length>textBudget) {
            active.nativeStructuralFailure="interactive-aria-toggle-label-budget";
            truncated=true;
            return null;
          }
          chars+=label.length;
          nodes+=1;
          const disabled=Boolean(element.disabled || element.matches?.(":disabled")
            || element.getAttribute?.("aria-disabled")==="true");
          const interactionId=bindControl(element,"aria-toggle");
          if(!interactionId)return null;
          return {tag:"button",interaction_id:interactionId,style:safeStyle(element),
            control:{kind:"toggle",label,disabled,pressed:checkedRaw==="true",role:semanticRole}};
        }
        const pressedRaw=element.getAttribute?.("aria-pressed");
        if (pressedRaw!==null && !["true","false"].includes(pressedRaw)) return null;
        if (pressedRaw==="true" || pressedRaw==="false") {
          const label=controlLabel(element) || plainText(element).replace(/\s+/g," ").trim();
          const computed=getComputedStyle(element);
          if (!label || label.length>160 || element.form || computed.display==="none" || computed.visibility==="hidden")
            return null;
          if(chars+label.length>textBudget) {
            active.nativeStructuralFailure="interactive-toggle-label-budget";
            truncated=true;
            return null;
          }
          chars+=label.length;
          nodes+=1;
          const disabled=Boolean(element.disabled || element.matches?.(":disabled")
            || element.getAttribute?.("aria-disabled")==="true");
          const interactionId=bindControl(element,"toggle");
          if(!interactionId)return null;
          return {
            tag:"button",
            interaction_id:interactionId,
            style:safeStyle(element),
            control:{kind:"toggle",label,disabled,pressed:pressedRaw==="true"},
          };
        }
        const label=controlLabel(element) || plainText(element).replace(/\s+/g," ").trim();
        if (/^(?:copy(?: code)?|复制(?:代码)?)$/i.test(label)) {
          const text=copyCodeForButton(element,active,replyRegion);
          if(text) {
            // The server counts the visible control label, not the duplicate
            // clipboard payload (the source code node owns the text budget).
            if(chars+label.length>textBudget) {
              active.nativeStructuralFailure="interactive-copy-label-budget";
              truncated=true;
              return null;
            }
            chars+=label.length;
            nodes+=1;
            return {tag:"button",control:{kind:"copy",
              label:/复制/.test(label)?"复制代码":"Copy code",text}};
          }
          // A copy affordance without a verified code payload is not a
          // generic action button; do not forward it to the Worker.
          return null;
        }
        const graphical = composedFind(element,node=>{
          const type=node.tagName?.toLowerCase();
          const raster=(type==="img" || type==="canvas") && !node.closest?.("svg");
          const vector=type==="svg" && node.namespaceURI===svgNS
            && !node.parentElement?.closest?.("svg");
          if (!raster && !vector) return false;
          const box=node.getBoundingClientRect?.();
          if (!box || box.width<(vector?120:40) || box.height<(vector?80:40)
              || node.closest?.("nav,aside,footer,[data-message-author-role='user']"))
            return false;
          const style=getComputedStyle(node);
          return style.display!=="none" && style.visibility!=="hidden";
        },41);
        if (graphical.length>40) {
          active.nativeStructuralFailure="button-graphic-cap";
          truncated=true;
          return null;
        }
        // Keep accounting for omitted canvases even when their wrapper
        // is not a recognized graphical button (hidden/tiny/unsafe).
        const canvases=composedFind(element,node=>
          node.tagName?.toLowerCase()==="canvas",41);
        if (canvases.length>40) {
          active.nativeStructuralFailure="button-canvas-cap";
          truncated=true;
          return null;
        }
        for (const canvas of canvases) {
          if (!graphical.includes(canvas)) {
            active.nativeCanvasOmitted++;
            active.nativeGraphicsUnsupported++;
          }
        }
        const popup=element.getAttribute?.("aria-haspopup");
        // Only explicit non-submit native buttons are exposed as generic
        // actions. Popup/menu triggers and controls with external targets
        // remain inert; graphic wrappers continue through the raster path.
        const nativeButtonAction=tag==="button" &&
          element.getAttribute?.("type")==="button" &&
          (!semanticRole || semanticRole==="button") &&
          (popup===null || popup==="false") &&
          !element.getAttribute?.("aria-controls");
        const customButtonAction=["div","span"].includes(tag) && semanticRole==="button";
        if (!graphical.length && (nativeButtonAction || customButtonAction) &&
            label && label.length<=160 && !element.form) {
          const actionStyle=getComputedStyle(element);
          const actionBox=element.getBoundingClientRect?.();
          if (!actionBox || actionBox.width<=0 || actionBox.height<=0 ||
              actionStyle.display==="none" || actionStyle.visibility==="hidden") return null;
          if(chars+label.length>textBudget) {
            active.nativeStructuralFailure="interactive-action-label-budget";
            truncated=true;
            return null;
          }
          chars+=label.length;
          nodes+=1;
          const disabled=Boolean(element.disabled || element.matches?.(":disabled")
            || element.getAttribute?.("aria-disabled")==="true");
          const interactionId=bindControl(
            element,dialogSafe?"dialog-action":"action",
            dialogSafe?dialog:null,dialogSafe?[...roots]:null,
          );
          if(!interactionId)return null;
          return {tag:"button",interaction_id:interactionId,style:safeStyle(element),
            control:{kind:"action",label,disabled}};
        }
        if (!graphical.length) return null;
        const children=[];
        for(const media of graphical){
          const mapped=build(media,depth+1);
          if(mapped)children.push(mapped);
          if(truncated)break;
        }
        if(!children.length || truncated)return null;
        nodes+=1;
        return {tag:"figure",children};
      }
      if(tag==="iframe"){
        // Never cross the browser's same-origin boundary or copy an embedded
        // document into the parent reply. Keep a visible, safe fallback card
        // so users can identify and explicitly open the embedded resource.
        const frameRect=element.getBoundingClientRect?.();
        const frameStyle=getComputedStyle(element);
        if(!frameRect || frameRect.width<=0 || frameRect.height<=0 ||
            frameStyle.display==="none" || frameStyle.visibility==="hidden" ||
            element.closest?.("form,nav,aside,header,footer,[data-message-author-role='user']"))return null;
        const title=Array.from(String(element.getAttribute?.("title")||"").trim())
          .filter(character=>{const code=character.codePointAt(0);return code>=32&&code!==127;})
          .slice(0,160).join("") || "嵌入式内容";
        let frameUrl="",frameHost="";
        const rawSrc=String(element.getAttribute?.("src")||"").trim();
        if(rawSrc){
          try{
            const base=element.ownerDocument?.baseURI || "";
            const parsed=base?new URL(rawSrc,base):new URL(rawSrc);
            if(parsed.protocol==="https:" && parsed.hostname && !parsed.username && !parsed.password){
              frameHost=parsed.hostname.toLowerCase().slice(0,180);
              // Query strings and fragments may contain short-lived access
              // tokens. Do not persist or expose them in a native snapshot.
              if(!parsed.search && !parsed.hash && parsed.href.length<=2048)frameUrl=parsed.href;
            }
          }catch(_){}
        }
        const note=frameUrl
          ? "嵌入文档保持隔离；此处不复制其内部 DOM。"+(frameHost?" 来源："+frameHost:"")
          : "嵌入文档保持隔离；没有可安全公开的 HTTPS 打开地址。";
        const openLabel="在新标签页打开嵌入内容";
        const textCost=title.length+note.length+(frameUrl?openLabel.length:0);
        if(chars+textCost>textBudget){
          active.nativeStructuralFailure="iframe-fallback-text-budget";
          truncated=true;
          return null;
        }
        chars+=textCost;
        nodes+=frameUrl?4:3;
        active.nativeGraphicsUnsupported++;
        const children=[
          {tag:"p",text:title},
          {tag:"p",text:note},
        ];
        if(frameUrl)children.push({tag:"a",href:frameUrl,text:openLabel});
        return {tag:"div",style:safeStyle(element),children};
      }
      if(tag==="canvas"){
        const raster=captureCanvas(element);
        if (raster) { nodes++; return raster; }
        active.nativeCanvasOmitted++;
        active.nativeGraphicsUnsupported++;
        return null;
      }
      if (ignore(element)) return null;
      const formAncestor=tag==="form"?element:element.closest?.("form");
      if(formAncestor){
        const dialog=element.closest?.("dialog,[role='dialog'],[role='alertdialog']");
        const owner=dialog?portalDialogOwners.get(dialog):null;
        const roots=scopedRoots?.length?scopedRoots:[reply];
        const supportedTextInput=tag==="input" &&
          ["text","search","email","url","tel"].includes(
            String(element.type || element.getAttribute?.("type") || "text").toLowerCase());
        if(!dialog || !owner?.open || !nativeDialogIsOpen(dialog) ||
            !nativeDialogPanelScopeIsCurrent(dialog,roots) ||
            (tag!=="form" && ["button","input","select","details"].includes(tag) && !supportedTextInput))
          return null;
      }
      const controlStyle=getComputedStyle(element);
      if(controlStyle.display==="none" || controlStyle.visibility==="hidden") return null;
      if(semanticRole==="treegrid"){
        const multi=element.getAttribute?.("aria-multiselectable");
        const disabledRaw=element.getAttribute?.("aria-disabled");
        const label=controlLabel(element);
        if(!["div","table"].includes(tag) || (multi!==null && !["true","false"].includes(multi)) ||
            (disabledRaw!==null && !["true","false"].includes(disabledRaw)) ||
            !label || label.length>160 || element.form ||
            element.closest?.("form,nav,aside,footer,header,[role='menu'],[role='dialog'],[contenteditable='true']"))return null;
        const group=treegridGroupId(element);
        if(!group)return null;
        const rows=composedFind(element,node=>node.getAttribute?.("role")==="row" &&
          node.closest?.("[role='treegrid']")===element,129);
        if(!rows.length || rows.length>128){
          active.nativeStructuralFailure="interactive-treegrid-row-cap";truncated=true;return null;
        }
        const rowNodes=[],multiselectable=multi==="true",groupDisabled=disabledRaw==="true";
        const positions=new Set();
        let maxRow=0,maxCol=0,labelChars=label.length,selectedRows=0;
        for(const rowElement of rows){
          const rowTag=rowElement.tagName?.toLowerCase();
          const rowRaw=rowElement.getAttribute?.("aria-rowindex");
          const rowindex=rowRaw===null ? rows.indexOf(rowElement)+1 : Number(rowRaw);
          const levelRaw=rowElement.getAttribute?.("aria-level");
          let level=levelRaw===null ? 1 : Number(levelRaw);
          if(levelRaw===null){
            for(let ancestor=rowElement.parentElement;ancestor && ancestor!==element;ancestor=ancestor.parentElement)
              if(ancestor.getAttribute?.("role")==="row")level++;
          }
          const expandedRaw=rowElement.getAttribute?.("aria-expanded");
          const selectedRaw=rowElement.getAttribute?.("aria-selected");
          const rowDisabledRaw=rowElement.getAttribute?.("aria-disabled");
          const rowStyle=getComputedStyle(rowElement),rowRect=rowElement.getBoundingClientRect?.();
          const position=String(rowindex);
          const cells=composedFind(rowElement,node=>["gridcell","rowheader","columnheader"].includes(node.getAttribute?.("role")) &&
            node.closest?.("[role='row']")===rowElement && node.closest?.("[role='treegrid']")===element,257);
          if(!["div","tr","span"].includes(rowTag) ||
              !Number.isInteger(rowindex) || rowindex<1 || rowindex>4096 || positions.has(position) ||
              !Number.isInteger(level) || level<1 || level>64 ||
              (expandedRaw!==null && !["true","false"].includes(expandedRaw)) ||
              (selectedRaw!==null && !["true","false"].includes(selectedRaw)) ||
              (rowDisabledRaw!==null && !["true","false"].includes(rowDisabledRaw)) ||
              !rowRect || rowRect.width<=0 || rowRect.height<=0 ||
              rowStyle.display==="none" || rowStyle.visibility==="hidden" ||
              !cells.length || cells.length>256)return null;
          positions.add(position);maxRow=Math.max(maxRow,rowindex);
          const expanded=expandedRaw==="true",expandable=expandedRaw!==null;
          const selected=selectedRaw==="true";
          if(selected && !multiselectable && ++selectedRows>1){
            active.nativeStructuralFailure="interactive-treegrid-multiple-selection";truncated=true;return null;
          }
          const rowDisabled=groupDisabled || rowDisabledRaw==="true";
          const rowChildren=[],colPositions=new Set();
          for(const [cellIndex,cell] of cells.entries()){
            const cellTag=cell.tagName?.toLowerCase();
            const role=cell.getAttribute?.("role");
            const cellRowRaw=cell.getAttribute?.("aria-rowindex");
            const cellRow=cellRowRaw===null ? rowindex : Number(cellRowRaw);
            const colRaw=cell.getAttribute?.("aria-colindex");
            const colindex=colRaw===null ? cellIndex+1 : Number(colRaw);
            const cellSelectedRaw=cell.getAttribute?.("aria-selected");
            const cellDisabledRaw=cell.getAttribute?.("aria-disabled");
            const cellLabel=controlLabel(cell) || plainText(cell).replace(/\s+/g," ").trim();
            const cellStyle=getComputedStyle(cell),cellRect=cell.getBoundingClientRect?.();
            const nested=composedFind(cell,node=>node!==cell && node.matches?.(
              "button,input,select,textarea,a[href],[role='button'],[role='link']"),1);
            if(!["div","span","button","td","th"].includes(cellTag) ||
                !["gridcell","rowheader","columnheader"].includes(role) ||
                cell.closest?.("[role='row']")!==rowElement || cell.closest?.("[role='treegrid']")!==element ||
                cellRow!==rowindex || !Number.isInteger(colindex) || colindex<1 || colindex>256 ||
                colPositions.has(colindex) || !cellLabel || cellLabel.length>160 ||
                (cellSelectedRaw!==null && !["true","false"].includes(cellSelectedRaw)) ||
                (cellDisabledRaw!==null && !["true","false"].includes(cellDisabledRaw)) ||
                cell.form || nested.length || cell.parentElement?.closest?.("a[href],button,[role='button'],[role='link']") ||
                cell.closest?.("form,nav,aside,footer,header,[role='menu'],[role='dialog'],[contenteditable='true']") ||
                !cellRect || cellRect.width<=0 || cellRect.height<=0 ||
                cellStyle.display==="none" || cellStyle.visibility==="hidden")return null;
            colPositions.add(colindex);maxCol=Math.max(maxCol,colindex);
            if(chars+labelChars+cellLabel.length>textBudget){
              active.nativeStructuralFailure="interactive-treegrid-label-budget";truncated=true;return null;
            }
            labelChars+=cellLabel.length;
            const disabled=rowDisabled || cellDisabledRaw==="true" || Boolean(cell.disabled || cell.matches?.(":disabled"));
            const identity={rowindex,colindex,role,rowElement,level,expanded,expandable,
              rowSelected:selected,rowDisabled};
            const interactionId=bindControl(cell,"aria-treegridcell",element,null,multiselectable,identity);
            if(!interactionId)return null;
            rowChildren.push({tag:"button",interaction_id:interactionId,style:safeStyle(cell),
              control:{kind:"treegridcell",label:cellLabel,disabled,selected:cellSelectedRaw==="true",
                group,multiselectable,role,rowindex,colindex}});
          }
          rowNodes.push({tag:"div",style:safeStyle(rowElement),
            control:{kind:"treegridrow",group,rowindex,level,expanded,expandable,selected,
              disabled:rowDisabled,colcount:Math.max(1,colPositions.size)},children:rowChildren});
        }
        const rowCountRaw=element.getAttribute?.("aria-rowcount");
        const colCountRaw=element.getAttribute?.("aria-colcount");
        const rowcount=rowCountRaw===null || Number(rowCountRaw)===-1 ? maxRow : Number(rowCountRaw);
        const colcount=colCountRaw===null || Number(colCountRaw)===-1 ? maxCol : Number(colCountRaw);
        if(!Number.isInteger(rowcount) || rowcount<maxRow || rowcount>4096 ||
            !Number.isInteger(colcount) || colcount<maxCol || colcount>256)return null;
        for(const row of rowNodes)row.control.colcount=colcount;
        chars+=labelChars;nodes+=rowNodes.length+rowNodes.reduce((sum,row)=>sum+row.children.length,0)+1;
        return {tag:"div",style:safeStyle(element),
          control:{kind:"treegrid",label,disabled:groupDisabled,group,multiselectable,rowcount,colcount},
          children:rowNodes};
      }
      if(semanticRole==="grid"){
        const multi=element.getAttribute?.("aria-multiselectable");
        const disabledRaw=element.getAttribute?.("aria-disabled");
        const label=controlLabel(element);
        if(tag!=="div" || (multi!==null && !["true","false"].includes(multi)) ||
            (disabledRaw!==null && !["true","false"].includes(disabledRaw)) ||
            !label || label.length>160 || element.form ||
            element.closest?.("form,nav,aside,footer,header,[role='menu'],[role='dialog'],[contenteditable='true']"))return null;
        const group=gridGroupId(element);
        if(!group)return null;
        const cellRoles=new Set(["gridcell","rowheader","columnheader"]);
        const cells=composedFind(element,node=>cellRoles.has(node.getAttribute?.("role")) &&
          node.closest?.("[role='grid']")===element,129);
        if(!cells.length || cells.length>128){
          active.nativeStructuralFailure="interactive-grid-cell-cap";truncated=true;return null;
        }
        const rows=composedFind(element,node=>node.getAttribute?.("role")==="row" &&
          node.closest?.("[role='grid']")===element,129);
        const children=[],multiselectable=multi==="true",groupDisabled=disabledRaw==="true";
        const positions=new Set();
        let maxRow=0,maxCol=0,labelChars=label.length,selectedCount=0;
        for(const cell of cells){
          const cellTag=cell.tagName?.toLowerCase();
          const role=cell.getAttribute?.("role");
          const rowElement=cell.closest?.("[role='row']");
          const rowRaw=cell.getAttribute?.("aria-rowindex") ?? rowElement?.getAttribute?.("aria-rowindex") ?? null;
          const colRaw=cell.getAttribute?.("aria-colindex");
          const rowCells=rowElement ? composedFind(rowElement,node=>cellRoles.has(node.getAttribute?.("role")) &&
            node.closest?.("[role='row']")===rowElement && node.closest?.("[role='grid']")===element,129) : [];
          const rowindex=rowRaw===null ? (rowElement ? rows.indexOf(rowElement)+1 : 0) : Number(rowRaw);
          const colindex=colRaw===null ? rowCells.indexOf(cell)+1 : Number(colRaw);
          const selectedRaw=cell.getAttribute?.("aria-selected");
          const cellDisabledRaw=cell.getAttribute?.("aria-disabled");
          const cellLabel=controlLabel(cell) || plainText(cell).replace(/\\s+/g," ").trim();
          const cellStyle=getComputedStyle(cell),cellRect=cell.getBoundingClientRect?.();
          const position=rowindex+":"+colindex;
          const nested=composedFind(cell,node=>node!==cell && node.matches?.(
            "button,input,select,textarea,a[href],[role='button'],[role='link']"),1);
          if(!["div","span","button","td","th"].includes(cellTag) ||
              !cellRoles.has(role) || cell.closest?.("[role='grid']")!==element ||
              !cellLabel || cellLabel.length>160 || !Number.isInteger(rowindex) || rowindex<1 || rowindex>4096 ||
              !Number.isInteger(colindex) || colindex<1 || colindex>256 || positions.has(position) ||
              (selectedRaw!==null && !["true","false"].includes(selectedRaw)) ||
              (cellDisabledRaw!==null && !["true","false"].includes(cellDisabledRaw)) ||
              cell.form || nested.length || cell.parentElement?.closest?.("a[href],button,[role='button'],[role='link']") ||
              cell.closest?.("form,nav,aside,footer,header,[role='menu'],[role='dialog'],[contenteditable='true']") ||
              !cellRect || cellRect.width<=0 || cellRect.height<=0 ||
              cellStyle.display==="none" || cellStyle.visibility==="hidden")return null;
          positions.add(position);maxRow=Math.max(maxRow,rowindex);maxCol=Math.max(maxCol,colindex);
          if(chars+labelChars+cellLabel.length>textBudget){
            active.nativeStructuralFailure="interactive-grid-label-budget";truncated=true;return null;
          }
          labelChars+=cellLabel.length;
          const selected=selectedRaw==="true";
          if(selected && !multiselectable && ++selectedCount>1){
            active.nativeStructuralFailure="interactive-grid-multiple-selection";truncated=true;return null;
          }
          const disabled=groupDisabled || cellDisabledRaw==="true" || Boolean(cell.disabled || cell.matches?.(":disabled"));
          const identity={rowindex,colindex,role,rowElement};
          const interactionId=bindControl(cell,"aria-gridcell",element,null,multiselectable,identity);
          if(!interactionId)return null;
          children.push({tag:"button",interaction_id:interactionId,style:safeStyle(cell),
            control:{kind:"gridcell",label:cellLabel,disabled,selected,group,multiselectable,role,rowindex,colindex}});
        }
        const rowCountRaw=element.getAttribute?.("aria-rowcount");
        const colCountRaw=element.getAttribute?.("aria-colcount");
        const rowcount=rowCountRaw===null || Number(rowCountRaw)===-1 ? maxRow : Number(rowCountRaw);
        const colcount=colCountRaw===null || Number(colCountRaw)===-1 ? maxCol : Number(colCountRaw);
        if(!Number.isInteger(rowcount) || rowcount<maxRow || rowcount>4096 ||
            !Number.isInteger(colcount) || colcount<maxCol || colcount>256)return null;
        chars+=labelChars;nodes+=children.length+1;
        return {tag:"div",style:safeStyle(element),
          control:{kind:"grid",label,disabled:groupDisabled,group,multiselectable,rowcount,colcount},children};
      }
      if(semanticRole==="tree"){
        const multi=element.getAttribute?.("aria-multiselectable");
        const disabledRaw=element.getAttribute?.("aria-disabled");
        const label=controlLabel(element);
        if(!["div","ul","ol"].includes(tag) || (multi!==null && !["true","false"].includes(multi)) ||
            (disabledRaw!==null && !["true","false"].includes(disabledRaw)) ||
            !label || label.length>160 || element.form ||
            element.closest?.("form,nav,aside,footer,header,[role='menu'],[role='dialog'],[contenteditable='true']"))return null;
        const group=treeGroupId(element);
        if(!group)return null;
        const items=composedFind(element,node=>node.getAttribute?.("role")==="treeitem" &&
          node.closest?.("[role='tree']")===element,129);
        if(!items.length || items.length>128){
          active.nativeStructuralFailure="interactive-tree-item-cap";truncated=true;return null;
        }
        const children=[],multiselectable=multi==="true",groupDisabled=disabledRaw==="true";
        let selectedCount=0,labelChars=label.length;
        for(const [index,item] of items.entries()){
          const itemTag=item.tagName?.toLowerCase();
          const selectedRaw=item.getAttribute?.("aria-selected");
          const expandedRaw=item.getAttribute?.("aria-expanded");
          const itemDisabledRaw=item.getAttribute?.("aria-disabled");
          const levelRaw=item.getAttribute?.("aria-level");
          const posRaw=item.getAttribute?.("aria-posinset");
          const sizeRaw=item.getAttribute?.("aria-setsize");
          const itemLabel=controlLabel(item) || plainText(item).replace(/\\s+/g," ").trim();
          const itemStyle=getComputedStyle(item),itemRect=item.getBoundingClientRect?.();
          const parent=item.parentElement || element;
          const siblings=composedFind(parent,node=>node.getAttribute?.("role")==="treeitem" &&
            node.parentElement===parent && node.closest?.("[role='tree']")===element,129);
          let level=levelRaw===null ? 1 : Number(levelRaw);
          if(levelRaw===null){for(let ancestor=item.parentElement;ancestor && ancestor!==element;ancestor=ancestor.parentElement)
            if(ancestor.getAttribute?.("role")==="treeitem")level++;}
          const pos=posRaw===null ? siblings.indexOf(item)+1 : Number(posRaw);
          const setsize=sizeRaw===null || Number(sizeRaw)===-1 ? Math.max(1,siblings.length) : Number(sizeRaw);
          if(!["button","div","span","li"].includes(itemTag) ||
              item.closest?.("[role='tree']")!==element ||
              !itemLabel || itemLabel.length>160 ||
              (selectedRaw!==null && !["true","false"].includes(selectedRaw)) ||
              (expandedRaw!==null && !["true","false"].includes(expandedRaw)) ||
              (itemDisabledRaw!==null && !["true","false"].includes(itemDisabledRaw)) ||
              !Number.isInteger(level) || level<1 || level>64 ||
              !Number.isInteger(pos) || pos<1 || !Number.isInteger(setsize) || setsize<1 || setsize>128 || pos>setsize ||
              item.form || item.parentElement?.closest?.("a[href],button,[role='button'],[role='link']") ||
              item.closest?.("form,nav,aside,footer,header,[role='menu'],[role='dialog'],[contenteditable='true']") ||
              !itemRect || itemRect.width<=0 || itemRect.height<=0 ||
              itemStyle.display==="none" || itemStyle.visibility==="hidden")return null;
          const selected=selectedRaw==="true",expandable=expandedRaw!==null,expanded=expandedRaw==="true";
          if(selected && !multiselectable && ++selectedCount>1){
            active.nativeStructuralFailure="interactive-tree-multiple-selection";truncated=true;return null;
          }
          if(chars+labelChars+itemLabel.length>textBudget){
            active.nativeStructuralFailure="interactive-tree-label-budget";truncated=true;return null;
          }
          labelChars+=itemLabel.length;
          const disabled=groupDisabled || itemDisabledRaw==="true" || Boolean(item.disabled || item.matches?.(":disabled"));
          const identity={level,posinset:pos,setsize,expandable};
          const interactionId=bindControl(item,"aria-treeitem",element,null,multiselectable,identity);
          if(!interactionId)return null;
          children.push({tag:"button",interaction_id:interactionId,style:safeStyle(item),
            control:{kind:"treeitem",label:itemLabel,disabled,selected,expanded,expandable,group,
              multiselectable,level,posinset:pos,setsize}});
        }
        chars+=labelChars;nodes+=children.length+1;
        return {tag:"div",style:safeStyle(element),
          control:{kind:"tree",label,disabled:groupDisabled,group,multiselectable},children};
      }
      if(semanticRole==="listbox"){
        const multi=element.getAttribute?.("aria-multiselectable");
        const disabledRaw=element.getAttribute?.("aria-disabled");
        const label=controlLabel(element);
        if(!["div","ul","ol"].includes(tag) || (multi!==null && !["true","false"].includes(multi)) ||
            (disabledRaw!==null && !["true","false"].includes(disabledRaw)) ||
            !label || label.length>160 || element.form ||
            element.closest?.("form,nav,aside,footer,header,[role='menu'],[role='dialog'],[contenteditable='true']"))
          return null;
        const group=listboxGroupId(element);
        if(!group)return null;
        const options=composedFind(element,node=>node.getAttribute?.("role")==="option" &&
          node.closest?.("[role='listbox']")===element,65);
        if(!options.length || options.length>64){
          active.nativeStructuralFailure="interactive-listbox-option-cap";
          truncated=true;
          return null;
        }
        const children=[];
        const groupDisabled=disabledRaw==="true";
        const multiselectable=multi==="true";
        let selectedCount=0,labelChars=label.length;
        for(const option of options){
          const optionTag=option.tagName?.toLowerCase();
          const selectedRaw=option.getAttribute?.("aria-selected");
          const optionDisabledRaw=option.getAttribute?.("aria-disabled");
          const optionLabel=controlLabel(option) || plainText(option).replace(/\s+/g," ").trim();
          const optionStyle=getComputedStyle(option);
          const optionRect=option.getBoundingClientRect?.();
          if(!["button","div","span","li"].includes(optionTag) ||
              option.closest?.("[role='listbox']")!==element ||
              option.parentElement?.closest?.("[role='option']") ||
              !optionLabel || optionLabel.length>160 ||
              (selectedRaw!==null && !["true","false"].includes(selectedRaw)) ||
              (optionDisabledRaw!==null && !["true","false"].includes(optionDisabledRaw)) ||
              option.form ||
              option.closest?.("form,nav,aside,footer,header,[role='menu'],[role='dialog'],[contenteditable='true']") ||
              option.parentElement?.closest?.("a[href],button,[role='button'],[role='link']") ||
              !optionRect || optionRect.width<=0 || optionRect.height<=0 ||
              optionStyle.display==="none" || optionStyle.visibility==="hidden")
            return null;
          const selected=selectedRaw==="true";
          if(selected && !multiselectable && ++selectedCount>1){
            active.nativeStructuralFailure="interactive-listbox-multiple-selection";
            truncated=true;
            return null;
          }
          if(chars+labelChars+optionLabel.length>textBudget){
            active.nativeStructuralFailure="interactive-listbox-label-budget";
            truncated=true;
            return null;
          }
          labelChars+=optionLabel.length;
          const disabled=groupDisabled || optionDisabledRaw==="true" ||
            Boolean(option.disabled || option.matches?.(":disabled"));
          const interactionId=bindControl(option,"aria-option",element,null,multiselectable);
          if(!interactionId)return null;
          children.push({tag:"button",interaction_id:interactionId,style:safeStyle(option),
            control:{kind:"listbox_option",label:optionLabel,disabled,selected,group,multiselectable}});
        }
        chars+=labelChars;
        nodes+=children.length+1;
        return {tag:"div",style:safeStyle(element),
          control:{kind:"listbox",label,disabled:groupDisabled,group,multiselectable},children};
      }
      if (["div","span"].includes(tag) && ["checkbox","switch"].includes(semanticRole)) {
        const checkedRaw=element.getAttribute?.("aria-checked");
        const label=controlLabel(element) || plainText(element).replace(/\s+/g," ").trim();
        if (!["true","false"].includes(checkedRaw) || !label || label.length>160 ||
            element.closest?.("nav,aside,footer,header,[role='menu'],[role='dialog']")
            || element.parentElement?.closest?.("a[href],button,[role='button'],[role='link']")) return null;
        if(chars+label.length>textBudget) {
          active.nativeStructuralFailure="interactive-aria-toggle-label-budget";
          truncated=true;
          return null;
        }
        chars+=label.length;
        nodes+=1;
        const disabled=Boolean(element.disabled || element.matches?.(":disabled")
          || element.getAttribute?.("aria-disabled")==="true");
        const interactionId=bindControl(element,"aria-toggle");
        if(!interactionId)return null;
        return {tag:"button",interaction_id:interactionId,style:safeStyle(element),
          control:{kind:"toggle",label,disabled,pressed:checkedRaw==="true",role:semanticRole}};
      }
      if (["div","span"].includes(tag) && semanticRole==="button") {
        const pressedRaw=element.getAttribute?.("aria-pressed");
        const disabledRaw=element.getAttribute?.("aria-disabled");
        const label=controlLabel(element) || plainText(element).replace(/\s+/g," ").trim();
        if(!label || label.length>160 ||
            element.closest?.("nav,aside,footer,header,[role='menu'],[role='dialog']")
            || element.parentElement?.closest?.("a[href],button,[role='button'],[role='link']") ||
            (pressedRaw!==null && !["true","false"].includes(pressedRaw)) ||
            (disabledRaw!==null && !["true","false"].includes(disabledRaw))) return null;
        if(chars+label.length>textBudget) {
          active.nativeStructuralFailure=pressedRaw===null
            ? "interactive-action-label-budget" : "interactive-toggle-label-budget";
          truncated=true;
          return null;
        }
        chars+=label.length;
        nodes+=1;
        const disabled=Boolean(element.disabled || element.matches?.(":disabled") || disabledRaw==="true");
        const interactionId=bindControl(element,pressedRaw===null?"action":"toggle");
        if(!interactionId)return null;
        return {tag:"button",interaction_id:interactionId,style:safeStyle(element),
          control:pressedRaw===null
            ? {kind:"action",label,disabled}
            : {kind:"toggle",label,disabled,pressed:pressedRaw==="true"}};
      }
      if(tag==="input") {
        const kind=String(element.type || element.getAttribute?.("type") || "text").toLowerCase();
        const label=controlLabel(element);
        if(!label) return null;
        if(chars+label.length>textBudget) {
          active.nativeStructuralFailure="interactive-input-label-budget";
          truncated=true;
          return null;
        }
        chars+=label.length;
        const disabled=Boolean(element.disabled || element.matches?.(":disabled"));
        if(["text","search","email","url","tel"].includes(kind)){
          const dialog=element.closest?.("dialog,[role='dialog'],[role='alertdialog']");
          const owner=dialog?portalDialogOwners.get(dialog):null;
          const roots=scopedRoots?.length?scopedRoots:[reply];
          const dialogSourceId=dialog?.getAttribute?.("id");
          const autocomplete=String(element.getAttribute?.("autocomplete") || "").toLowerCase();
          const declaredMaxLength=Number(element.maxLength);
          const maxLength=Number.isInteger(declaredMaxLength) && declaredMaxLength>0
            ? Math.min(512,declaredMaxLength) : 512;
          const value=String(element.value ?? "");
          if(!dialog || !owner?.open || !nativeDialogIsOpen(dialog) ||
              !nativeDialogPanelScopeIsCurrent(dialog,roots) ||
              typeof dialogSourceId!=="string" || !/^[A-Za-z0-9_:-]{1,128}$/.test(dialogSourceId) ||
              element.readOnly || element.getAttribute?.("readonly")!==null ||
              /password|one-time-code|cc-|credit-card|token|secret/.test(autocomplete) ||
              !safeOptionText(value,maxLength)) return null;
          if(chars+value.length>textBudget){
            active.nativeStructuralFailure="interactive-input-value-budget";
            truncated=true;
            return null;
          }
          chars+=value.length;
          nodes+=1;
          const interactionId=bindControl(element,"dialog-text",dialog,roots,false,{
            inputType:kind,maxLength,dialogSourceId,form:element.form || null,
          });
          if(!interactionId)return null;
          return {tag:"input",interaction_id:interactionId,style:safeStyle(element),control:{
            kind:"text",label,disabled,input_type:kind,value,max_length:maxLength,
            dialog_source_id:dialogSourceId,
          }};
        }
        let control=null;
        if(kind==="checkbox") control={kind,label,disabled,checked:Boolean(element.checked)};
        else if(kind==="radio") {
          const group=String(element.name || element.getAttribute?.("name") || "");
          if(!/^[A-Za-z0-9_-]{1,64}$/.test(group)) return null;
          control={kind,label,disabled,checked:Boolean(element.checked),group};
        } else if(kind==="range") {
          const number=(property,attribute,fallback)=>{
            const raw=element[property] ?? element.getAttribute?.(attribute);
            return raw===null || raw===undefined || raw==="" ? fallback : Number(raw);
          };
          const min=number("min","min",0),max=number("max","max",100),
            step=number("step","step",1),value=Number(element.value);
          if(![min,max,step,value].every(Number.isFinite) ||
             Math.abs(min)>1000000 || Math.abs(max)>1000000 ||
             Math.abs(step)>1000000 || Math.abs(value)>1000000 ||
             min>=max || step<=0 || value<min || value>max) return null;
          control={kind,label,disabled,min,max,step,value};
        } else return null;
        nodes+=1;
        const interactionId = bindControl(element,kind);
        return {tag:"input",...(interactionId?{interaction_id:interactionId}:{}),style:safeStyle(element),control};
      }
      if(tag==="select") {
        const selectLabel=controlLabel(element);
        if(element.multiple || !selectLabel) return null;
        const options=[...(element.options || [])];
        if(!options.length || options.length>64) return null;
        const children=[];
        for(const option of options) {
          const value=String(option.value ?? option.getAttribute?.("value") ?? "");
          const label=String(option.label || plainText(option)).replace(/\s+/g," ").trim();
          if(!safeOptionText(value) || !safeOptionText(label) || !label) return null;
          chars+=label.length;
          children.push({tag:"option",text:label,control:{
            kind:"option",value,disabled:Boolean(option.disabled || option.matches?.(":disabled")),selected:Boolean(option.selected),
          }});
        }
        const selected=String(element.value ?? "");
        if(!safeOptionText(selected) || !options.some(option=>String(option.value ?? "")===selected)) return null;
        if(chars+selectLabel.length>textBudget) {
          active.nativeStructuralFailure="interactive-select-text-budget";
          truncated=true;
          return null;
        }
        chars+=selectLabel.length;
        nodes+=children.length+1;
        const interactionId = bindControl(element,"select");
        return {tag:"select",...(interactionId?{interaction_id:interactionId}:{}),style:safeStyle(element),control:{
          kind:"select",label:selectLabel,disabled:Boolean(element.disabled || element.matches?.(":disabled")),selected,
        },children};
      }
      if(tag==="option") return null;
      const rect = element.getBoundingClientRect?.();
      const computed = getComputedStyle(element);
      if (computed.display === "none" || computed.visibility === "hidden") return null;
      const svgElement=element.namespaceURI===svgNS;
      if(svgElement&&!svgTags.has(tag)||inSvg&&!svgElement){
        active.nativeGraphicsUnsupported++;
        return null;
      }
      if(svgElement&&tag==="svg"&&!inSvg){
        if(!rect||rect.width<120||rect.height<80)return null;
        active.nativeSvgChartsCaptured++;
      }
      const mathElement = element.namespaceURI === mathNamespace;
      const legacyMathDiv = mathElement && tag === "div";
      const mathTextOnly = mathElement && [...element.childNodes]
        .every(n => n.nodeType === Node.TEXT_NODE);
      // Earlier frozen fixtures used MathML-namespaced div as a fallback for
      // unsupported MathML. Map only these inert nodes, never arbitrary HTML.
      const mapped = svgElement && svgTags.has(tag) ? tag : mathElement && mathTags.has(tag) ? tag
        : legacyMathDiv ? (mathTextOnly ? "mtext" : "mrow")
        : mathElement ? (mathTextOnly ? "mtext" : "mrow")
        : inMath ? "mtext"
        : tags.has(tag) && (tag!=="caption" || element.parentElement?.tagName?.toLowerCase()==="table") ? tag : "div";
      // ChatGPT may render a generated code block through an editor view,
      // with its visible lines under contenteditable=true. The ordinary
      // sanitizer deliberately excludes editable inputs, which silently
      // dropped the entire Python block in req_5692be71 while keeping the
      // "Python" card title. Only read explicitly recognized editor *display*
      // lines INSIDE the already verified assistant reply scope. Never
      // include a generic form/input/editor or copy executable markup.
      const codeEditor = tag === "div" && !!element.matches?.(".cm-editor,.monaco-editor");
      if (codeEditor) {
        if (element.closest?.(
          "form,nav,aside,footer,[role='dialog'],[role='menu'],[data-message-author-role='user']"
        )) return null;
        const cmLines = [...(element.querySelectorAll?.(".cm-content .cm-line") || [])];
        const monacoLines = cmLines.length ? [] :
          [...(element.querySelectorAll?.(".view-lines .view-line") || [])];
        const lines = cmLines.length ? cmLines : monacoLines;
        // Monaco is commonly viewport-virtualized. Do not claim a full
        // 1:1 snapshot from only currently visible scrolled lines.
        const declaredTotal = Number(
          element.querySelector?.("[aria-rowcount]")?.getAttribute?.("aria-rowcount") || 0
        );
        // Both Monaco and CodeMirror 6 can render only viewport lines.
        // A CodeMirror cm-gap is explicit evidence of offscreen omissions.
        const cmVirtual = cmLines.length > 0 &&
          Boolean(element.querySelector?.(".cm-gap"));
        // Monaco without a reliable total-line count is not proven complete.
        // Only accept it when every declared line is present, or when the
        // scrollable source region fits in the visible viewport.
        const monacoViewport = element.querySelector?.(".monaco-scrollable-element");
        const fitsViewport = Boolean(monacoViewport &&
          Number.isFinite(monacoViewport.scrollHeight) &&
          Number.isFinite(monacoViewport.clientHeight) &&
          monacoViewport.scrollHeight <= monacoViewport.clientHeight + 2);
        const monacoVirtual = monacoLines.length > 0 &&
          !((declaredTotal > 0 && declaredTotal <= monacoLines.length) ||
            fitsViewport);
        const trustedState = active.nativeEditorDocs?.get(element);
        if ((!trustedState || !["codemirror-state-v297","react-owned-code-v302"].includes(trustedState.source)) &&
            (!lines.length || lines.length > 10000 || cmVirtual || monacoVirtual)) {
          active.nativeStructuralFailure = cmVirtual || monacoVirtual
            ? "code-editor-virtualized" : "code-editor-content-unavailable";
          truncated = true;
          return null;
        }
        const text = ["codemirror-state-v297","react-owned-code-v302"].includes(trustedState?.source)
          ? trustedState.text : lines.map(line=>String(line.textContent || "")).join("\n");
        if (typeof text !== "string" || !text.trim() || text.length > 150000 ||
            chars + text.length > textBudget) {
          active.nativeStructuralFailure = "code-editor-text-budget";
          truncated = true;
          return null;
        }
        chars += text.length;nodes += 3;
        active.nativeCodeEditorCaptured = Number(active.nativeCodeEditorCaptured || 0) + 1;
        // Preserve line breaks and spaces in an inert <pre><code> subtree.
        // The server separately validates this same safe tag allowlist.
        return {tag:"pre",style:safeStyle(element),children:[{
          tag:"code",children:[{tag:"span",text}],
        }]};
      }
      if (tag === "img") {
        if (!rect || rect.width < 40 || rect.height < 40) return null;
        if (images >= 40) {
          active.nativeStructuralFailure = "max-images";
          truncated = true;
          return null;
        }
        nodes += 1;
        const result={tag:"img",media_index:images++,style:safeStyle(element)};
        const sourceHash = active.nativeImageDigests?.get(element);
        if (/^[a-f0-9]{64}$/.test(sourceHash || "")) result.source_sha256 = sourceHash;
        // Numeric intrinsic dimensions only. No DOM src, URL, pixel bytes or
        // signed tokens enter this optional matching hint.
        const nw=Number(element.naturalWidth),nh=Number(element.naturalHeight);
        if(Number.isInteger(nw)&&Number.isInteger(nh)
          && nw>0&&nw<=16384&&nh>0&&nh<=16384){
          result.intrinsic_width=nw;result.intrinsic_height=nh;
        }
        return result;
      }
      if(svgElement && (tag==="title" || tag==="desc")) {
        const raw=plainText(element);
        if(!raw) return null;
        if(chars+raw.length>textBudget) {
          active.nativeStructuralFailure="max-text";
          truncated=true;
          return null;
        }
        chars+=raw.length;nodes+=1;
        return {tag:mapped,text:raw};
      }
      if ((mathTokens.has(mapped) || (svgElement && (tag==="text"||tag==="tspan"))) && [...element.childNodes]
          .every(n => n.nodeType === Node.TEXT_NODE)) {
        const raw = String(element.textContent || Array.from(element.childNodes, n => n.nodeValue || "").join(""));
        if (chars + raw.length > textBudget) {
          active.nativeStructuralFailure = "max-text";
          truncated = true;
          return null;
        }
        chars += raw.length; nodes += 1;
        const out = {tag:mapped,style:safeStyle(element)};
        if(mathElement){
          const mathAttrs=safeMathAttributes(element);
          if(Object.keys(mathAttrs).length)out.math_attrs=mathAttrs;
        }
        if(svgElement){
          const attributes=svgSafeAttributes(element,computed);
          if(Object.keys(attributes).length)out.attrs=attributes;
        }
        if (raw) out.text = raw;
        return out;
      }
      const attributes=svgElement?svgSafeAttributes(element,computed):{};
      const children = [];
      const sourceChildren=composedChildren(element);
      active.nativeStructuralMaxChildren = Math.max(
        Number(active.nativeStructuralMaxChildren || 0), sourceChildren.length);
      for (const child of sourceChildren) {
        if (nodes >= 30000 || children.length >= MAX_NATIVE_CHILDREN) {
          active.nativeStructuralFailure = nodes >= 30000 ? "max-nodes" : "max-children";
          truncated = true;
          break;
        }
        const value = build(child, depth + 1, inMath || mathElement, inSvg || svgElement, inCode || tag==="pre" || tag==="code");
        if (value) children.push(value);
      }
      const href = mapped === "a"
        ? safeExternalLinkUrl(element.href || element.getAttribute?.("href") || "")
        : "";
      // A small decorative icon can be omitted by the SVG capture rules,
      // leaving no children. Retain the link's own accessible name as inert
      // text in the tree, but never infer a URL or fetch one.
      let iconLinkLabel = "";
      if (href && !children.length && nativeElementVisible(element)) {
        const ariaLabel = element.getAttribute?.("aria-label");
        // Native icon links can use title as their fallback accessible name.
        // Never follow an IDREF outside this anchor, or use a tooltip in
        // place of an explicitly supplied or referenced accessible name.
        const label = ariaLabel?.trim() ? ariaLabel
          : !element.getAttribute?.("aria-labelledby")?.trim() ? element.getAttribute?.("title") : "";
        if (safeOptionText(label,160)) iconLinkLabel = label.trim();
        if (chars + iconLinkLabel.length > textBudget) {
          active.nativeStructuralFailure = "link-label-budget";
          truncated = true;
          return null;
        }
      }
      // Empty table cells are structural: deleting them shifts all subsequent
      // columns. These are present in real ChatGPT rich tables, not blank UI.
      if (!children.length && !iconLinkLabel && !["hr","br","td","th"].includes(mapped) &&
          !(svgElement && ["path","line","rect","circle","ellipse","polyline","polygon"].includes(mapped))) return null;
      nodes += 1;
      const result = {tag:mapped,style:safeStyle(element)};
      if (semanticRole === "tablist" && tabGroupIds.has(element)) {
        result.control={kind:"tablist",group:tabGroupIds.get(element)};
      }
      if(mapped==="details") {
        result.control={kind:"disclosure",open:Boolean(element.open)};
        const interactionId = bindControl(element,"disclosure");
        if (interactionId) result.interaction_id=interactionId;
      }
      if(mathElement){
        const mathAttrs=safeMathAttributes(element);
        if(Object.keys(mathAttrs).length)result.math_attrs=mathAttrs;
      }
      if (href) result.href = href;
      if (iconLinkLabel) {
        result.text = iconLinkLabel;
        chars += iconLinkLabel.length;
      }
      if (mapped==="td" || mapped==="th") {
        // Preserve browser-normalized table spans, not arbitrary DOM attrs.
        // Only bounds that the server and safe renderer also understand.
        const col=Number(element.colSpan),row=Number(element.rowSpan);
        if (Number.isInteger(col)&&col>1&&col<=256)result.col_span=col;
        if (Number.isInteger(row)&&row>=0&&row<=256&&row!==1)result.row_span=row;
      }
      if(svgElement && Object.keys(attributes).length)result.attrs=attributes;
      if (children.length) result.children = children;
      return result;
    };
    // v1 evidence bridge: the ordinary candidate is often a nested paragraph
    // in the newly rendered rich ChatGPT card. Reuse only a verified fresh
    // assistant-heading sibling scope, never a whole main/history container.
    const boundaryResolver = globalThis.__CHAT2API_NATIVE_DOM_EVIDENCE_V1__?.replyRoots;
    const replyRegion = typeof boundaryResolver === "function"
      ? boundaryResolver(active) : null;
    // In the real extension the boundary resolver is installed in the same
    // manifest as this observer. If it returns null (e.g. the candidate is
    // outside <main>) the OLD fallback serialized candidate.closest(turn)
    // and could publish a partial/unrelated assistant card as a verified final
    // native reply. Null, unknown scopes and empty roots MUST fail closed.
    // An absent legacy test harness may still use its former local fallback;
    // production's present resolver must prove scope before publication.
    if (typeof boundaryResolver === "function"
        && (!replyRegion || ![
          "roleless_reply_siblings",
          "verified_reply_container",
          "verified_native_assistant_selection",
        ].includes(replyRegion.scope))) {
      active.nativeStructuralFailure = replyRegion?.scope === "candidate_only"
        ? "reply-scope-unverified" : "reply-boundary-unavailable";
      return null;
    }
    let scopedRoots = (replyRegion?.scope === "roleless_reply_siblings"
      || (replyRegion?.scope === "verified_reply_container"
          || replyRegion?.scope === "verified_native_assistant_selection"))
      ? replyRegion.roots : null;
    if (typeof boundaryResolver === "function"
        && (!Array.isArray(scopedRoots) || !scopedRoots.length
            || scopedRoots.some(node=>!(node instanceof Element) || !node.isConnected))) {
      active.nativeStructuralFailure = "reply-scope-roots-invalid";
      return null;
    }
    const baseScopedRoots=scopedRoots?.length ? [...scopedRoots] : null;
    const portalDialogOwners=new Map();
    const duplicatePortalPanels=new Set();
    if (baseScopedRoots?.length) {
      for (const scopeNode of baseScopedRoots) {
        const triggers=composedFind(scopeNode,node=>
          node.tagName?.toLowerCase()==="button" &&
          node.getAttribute?.("aria-haspopup")==="dialog" &&
          ["true","false"].includes(node.getAttribute?.("aria-expanded")),33);
        for (const trigger of triggers) {
          const panel=nativeMenuDialogPopup(trigger,baseScopedRoots,true);
          if (!panel || baseScopedRoots.some(root=>root===panel || root.contains?.(panel))) continue;
          const open=trigger.getAttribute?.("aria-expanded")==="true";
          if (open!==nativeDialogIsOpen(panel) || duplicatePortalPanels.has(panel)) continue;
          if (portalDialogOwners.has(panel)) {
            portalDialogOwners.delete(panel);
            duplicatePortalPanels.add(panel);
            continue;
          }
          if (portalDialogOwners.size<4) portalDialogOwners.set(panel,{trigger,open});
        }
      }
    }
    let root = null;
    const openPortalOwnersForContext=new Map();
    const previousPositionedStyles=activePositionedStyles;
    const previousRelativePositionParents=activeRelativePositionParents;
    const positionScopeRoots=[...(scopedRoots?.length?scopedRoots:[reply]),...portalDialogOwners.keys()];
    const positionedStyles=new WeakMap();
    const relativePositionParents=new WeakSet();
    for(const scopeNode of positionScopeRoots) {
      const positionedNodes=composedFind(scopeNode,node=>{
        try{return getComputedStyle(node).position==="absolute";}catch(_){return false;}
      },128);
      for(const node of positionedNodes) {
        const offsetParent=node.offsetParent;
        const parentInScope=offsetParent instanceof Element
          && (offsetParent===scopeNode || scopeNode.contains?.(offsetParent));
        const captureParent=parentInScope ? offsetParent : scopeNode;
        let rect=null,parentRect=null;
        try {rect=node.getBoundingClientRect?.();parentRect=captureParent.getBoundingClientRect?.();} catch(_){}
        const left=Number(rect?.left),top=Number(rect?.top);
        const parentLeft=Number(parentRect?.left),parentTop=Number(parentRect?.top);
        if(![left,top,parentLeft,parentTop].every(Number.isFinite))continue;
        const css=getComputedStyle(node);
        const useComputed=parentInScope && offsetParent===captureParent;
        const inset=(primary,secondary,delta)=>{
          if(useComputed) {
            for(const key of [primary,secondary]) {
              const raw=String(css[key]||"").trim();
              if(raw!=="auto" && insetLength.test(raw))return {[key]:raw};
            }
          }
          if(!Number.isFinite(delta) || Math.abs(delta)>4096)return {};
          return {[primary]:String(Number(delta.toFixed(3)))+"px"};
        };
        const safe={
          ...inset("left","right",left-parentLeft),
          ...inset("top","bottom",top-parentTop),
        };
        if(!safe.left&&!safe.right || !safe.top&&!safe.bottom)continue;
        positionedStyles.set(node,safe);
        let parentPosition="static";
        try{parentPosition=String(getComputedStyle(captureParent).position||"static");}catch(_){}
        if(parentPosition==="static")relativePositionParents.add(captureParent);
      }
    }
    activePositionedStyles=positionedStyles;
    activeRelativePositionParents=relativePositionParents;
    try {
    if (scopedRoots?.length) {
      const children = [];
      const baseRoots=[...scopedRoots];
      for (const scopeNode of baseRoots) {
        const mapped = build(scopeNode, 1);
        if (mapped) children.push(mapped);
        if (truncated) break;
      }
      if (!truncated) for (const [panel,owner] of portalDialogOwners) {
        const triggerTarget=[...controlTargets.entries()].find(([,target])=>
          target.kind==="popup-trigger" && target.element===owner.trigger && target.group===panel);
        if (!triggerTarget) continue;
        let dialogChildren=[];
        if (owner.open) {
          const previousRoots=scopedRoots;
          scopedRoots=[...baseRoots,panel];
          for (const child of composedChildren(panel)) {
            const mapped=build(child,2);
            if (mapped) dialogChildren.push(mapped);
            if (truncated) break;
          }
          scopedRoots=previousRoots;
          if (truncated) break;
          if (!dialogChildren.length) {
            active.nativeStructuralFailure="interactive-dialog-portal-empty";
            return null;
          }
          openPortalOwnersForContext.set(panel,owner.trigger);
        }
        let label=controlLabel(panel);
        if (!label || label.length>160) label="对话框";
        if (chars+label.length>textBudget) {
          active.nativeStructuralFailure="interactive-dialog-portal-label-budget";
          truncated=true;
          break;
        }
        chars+=label.length;
        nodes+=1;
        children.push({tag:"div",style:safeStyle(panel),children:dialogChildren,
          control:{kind:"dialog",label,modal:panel.getAttribute?.("aria-modal")==="true",
            open:owner.open,source_id:panel.getAttribute?.("id"),trigger_interaction_id:triggerTarget[0]}});
      }
      if (children.length && !truncated) {
        nodes += 1;
        root = {tag:"div",children};
      }
    } else {
      root = build(reply, 0);
    }
    } finally {
      activePositionedStyles=previousPositionedStyles;
      activeRelativePositionParents=previousRelativePositionParents;
    }
    // A partially serialized tree would silently replace the complete
    // canonical Markdown in MV3C. Reject it rather than publish a lie.
    // The standard OpenAI response continues unaffected.
    if (!root || truncated) {
      if (!active.nativeStructuralFailure)
        active.nativeStructuralFailure = "no-safe-complete-reply-root";
      return null;
    }
    const revisions = nativeControlTargetsByRequest.get(active.requestId) || new Map();
    revisions.set(revision, controlTargets);
    while (revisions.size > 8) revisions.delete(revisions.keys().next().value);
    nativeControlTargetsByRequest.set(active.requestId, revisions);
    nativeControlLatestRevision.set(active.requestId, revision);
    if (scopedRoots?.length && (controlTargets.size || canvasRasters) && !active.nativeGraphicsUnsupported) {
      nativeControlCaptureContexts.set(active.requestId,{active,revision,roots:[...scopedRoots],openPortalOwners:openPortalOwnersForContext,root,canvasRasters,imageCount:images,canvasElements:[...canvasElements],controlCount:controlTargets.size});
    } else nativeControlCaptureContexts.delete(active.requestId);
    while (nativeControlTargetsByRequest.size > 24) {
      const oldest = nativeControlTargetsByRequest.keys().next().value;
      nativeControlTargetsByRequest.delete(oldest);
      nativeControlLatestRevision.delete(oldest);
      nativeControlCaptureContexts.delete(oldest);
    }
    return {version:1, revision, root};
  }

  const MAX_RAW_BYTES = 6 * 1024 * 1024;
  const CHUNK_BYTES = 64 * 1024;
  // Every chunk must receive the server's own ACK, not just a local socket
  // enqueue. The final ACK must also confirm a committed, validated tree.
  async function deliverChunks(active, tree, bytes, transfer) {
    if (!globalThis.crypto?.subtle || !globalThis.btoa) return null;
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    const sha256 = [...digest].map(x=>x.toString(16).padStart(2,"0")).join("");
    const count = Math.ceil(bytes.length / CHUNK_BYTES);
    if (count < 1 || count > 96) return null;
    let reply;
    for (let index = 0; index < count; index++) {
      if (active.nativeTransferInFlight !== transfer) return null;
      const slice = bytes.subarray(index * CHUNK_BYTES,(index + 1) * CHUNK_BYTES);
      const data = btoa(String.fromCharCode(...slice));
      reply = await chrome.runtime.sendMessage({type:"chat2api.native.ack",event:{
        type:"chat.native.chunk",request_id:active.requestId,revision:tree.revision,
        index,count,byte_length:bytes.length,sha256,data,
      }});
      if (reply?.ok !== true) return reply;
    }
    return reply;
  }

  const IDENTITY_MIMES = new Set(["image/jpeg","image/png","image/webp","image/gif"]);
  // The media archive accepts originals up to 20 MiB. A 4 MiB hash cap
  // silently left otherwise-archived originals without byte identity proof.
  const MAX_IDENTITY_BYTES = 20 * 1024 * 1024;
  const HASH_HEX = /^[a-f0-9]{64}$/;
  async function hashVisibleRaster(img, signal = undefined) {
    const url=String(img.currentSrc || img.getAttribute?.("src") || "");
    if (!url) return "";
    try {
      if (/^https:\/\//i.test(url)) {
        // Existing background allowlist enforces sender/tab and trusted
        // OpenAI/CDN hosts. It never returns image bytes to this observer.
        const result=await chrome.runtime.sendMessage({
          type:"chat2api.media.hash-v2",url,
        });
        return result?.ok && HASH_HEX.test(result.sha256) ? result.sha256 : "";
      }
      if (!/^(blob:|data:image\/)/i.test(url) || !globalThis.crypto?.subtle) return "";
      // Do not fetch an oversized inline base64 URL even if the response
      // omits Content-Length. Images beyond the archive limit cannot match.
      if (/^data:image\//i.test(url) && url.length > 4*Math.ceil(MAX_IDENTITY_BYTES/3)+128)
        return "";
      // Blob/data are resolved only in this already-authorized ChatGPT tab.
      // No original URL, pixel byte buffer or token is sent to telemetry.
      const response=await fetch(url,{credentials:"omit",redirect:"error",...(signal?{signal}:{})});
      const size=Number(response.headers.get("content-length") || 0);
      if (!response.ok || size > MAX_IDENTITY_BYTES) return "";
      const blob=await response.blob();
      if (!IDENTITY_MIMES.has(blob.type.toLowerCase())
          || !blob.size || blob.size>MAX_IDENTITY_BYTES) return "";
      const digest=new Uint8Array(await crypto.subtle.digest(
        "SHA-256",await blob.arrayBuffer()));
      return [...digest].map(x=>x.toString(16).padStart(2,"0")).join("");
    } catch (_) { return ""; }
  }
  async function resolveImageIdentities(active) {
    const candidate=active.lastCandidateNode;
    const scoped=globalThis.__CHAT2API_NATIVE_DOM_EVIDENCE_V1__?.replyRoots?.(active);
    const roots=(scoped?.scope==="roleless_reply_siblings"
       || (scoped?.scope==="verified_reply_container" || scoped?.scope==="verified_native_assistant_selection")) && scoped.roots?.length
      ? scoped.roots : [candidate];
    const images=[];
    // Only count images which the safe native serializer could actually
    // publish: composedFind's match LIMIT must apply AFTER eligibility.
    // Before v342, 40 tiny/hidden icons exhausted traversal before a later
    // true generated image could even be considered for SHA256 matching.
    const eligible=node=>{
      if (!(node instanceof Element) || node.tagName?.toLowerCase()!=="img")
        return false;
      if (node.closest?.(
        "form,nav,aside,footer,header,[role='dialog'],[role='menu'],[data-message-author-role='user']"
      )) return false;
      const box=node.getBoundingClientRect?.();
      if (!box || box.width<40 || box.height<40) return false;
      const style=getComputedStyle(node);
      return style.display!=="none" && style.visibility!=="hidden";
    };
    for (const root of roots) {
      if (!(root instanceof Element) || !root.isConnected) continue;
      const candidates=composedFind(root,eligible,41);
      for (const img of candidates) {
        if (images.includes(img)) continue;
        if (images.length>=40) break;
        images.push(img);
      }
      if (images.length>=40) break;
    }
    const digests=new Map();
    // One slow/never-resolving image hash used to stall ALL later four-wide
    // batches until the 3.5s finality deadline. This starved real original
    // slots later in a long reply. Run 8 bounded concurrent workers; when
    // one image finishes, it immediately proceeds to the next slot.
    // Never accept results after the deadline or published snapshot.
    // Abort only auxiliary blob/data fetches, NEVER the ChatGPT page fetch.
    const deadline=Date.now()+3500;
    const controller=typeof AbortController==="function"
      ?new AbortController():null;
    let accepting=true,next=0,timer=null;
    const work=async()=>{
      while(accepting && Date.now()<deadline){
        const index=next++;
        if(index>=images.length)return;
        const img=images[index];
        try{
          const digest=await hashVisibleRaster(img,controller?.signal);
          if(accepting && Date.now()<=deadline && HASH_HEX.test(digest))
            digests.set(img,digest);
        }catch(_){/* Only verified original bytes may be mapped. */}
      }
    };
    if(images.length){
      try{
        const workers=Array.from({length:Math.min(8,images.length)},()=>work());
        const completed=await Promise.race([
          Promise.allSettled(workers).then(()=>true),
          new Promise(resolve=>{
            timer=setTimeout(()=>resolve(false),Math.max(1,deadline-Date.now()));
          }),
        ]);
        accepting=false;
        if(!completed)controller?.abort();
      }finally{
        accepting=false;
        if(timer!==null)clearTimeout(timer);
      }
    }
    active.nativeImageDigests=digests;
    active.nativeIdentityVerifiedCount=digests.size;
    active.nativeIdentityCandidateCount=images.length;
  }

  const EDITOR_PROBE_ATTR = "data-chat2api-native-code-probe-v297";
  const VERIFIED_EDITOR_SCOPES = new Set([
    "verified_reply_container", "verified_native_assistant_selection",
    "roleless_reply_siblings",
  ]);
  async function resolveVirtualEditorDocs(active) {
    // Only a request-owned verified assistant root may reveal its editor
    // content. This runs in ISOLATED; it cannot read the page JS's cmView.
    // Chrome's SW retrieves the complete CodeMirror state in MAIN world,
    // tied to this exact sender tab and a short-lived random DOM marker.
    active.nativeEditorDocs = new Map();
    active.nativeEditorStateCandidateCount = 0;
    active.nativeEditorStateResolvedCount = 0;
    active.nativeEditorStateFailure = "";
    active.nativeEditorProbeScanned=0;
    active.nativeEditorProbeAttachments=0;
    active.nativeEditorProbeVisibleLines=0;
    active.nativeEditorProbeVirtualized=false;
    active.nativeEditorProbeRetries=0;
    active.nativeEditorReactFiberHosts=0;
    active.nativeEditorReactCandidateCount=0;
    active.nativeEditorReactAnchorCount=0;
    active.nativeEditorReactHookNodes=0;
    active.nativeEditorReactArrayNodes=0;
    active.nativeEditorReactDocumentNodes=0;
    active.nativeEditorReactRecovered=0;
    const region = globalThis.__CHAT2API_NATIVE_DOM_EVIDENCE_V1__?.replyRoots?.(active);
    if (!VERIFIED_EDITOR_SCOPES.has(region?.scope) ||
        !Array.isArray(region?.roots)) return;
    const seen = new Set(), editors = [];
    for (const root of region.roots) {
      if (!(root instanceof Element) || !root.isConnected) continue;
      const found = [
        ...(root.matches?.(".cm-editor") ? [root] : []),
        ...(root.querySelectorAll?.(".cm-editor") || []),
      ];
      for (const editor of found) {
        if (!editor.isConnected || seen.has(editor) || editor.closest?.(
          "form,nav,aside,footer,[role='dialog'],[role='menu'],[data-message-author-role='user']"
        )) continue;
        seen.add(editor);
        editors.push(editor);
      }
    }
    active.nativeEditorStateCandidateCount = editors.length;
    if (editors.length > 8) {
      active.nativeEditorStateFailure = "code-editor-count-over-budget";
      return;
    }
    if (!globalThis.crypto?.randomUUID) {
      active.nativeEditorStateFailure = "editor-random-probe-unavailable";
      return;
    }
    // Work in bounded batches rather than 8 sequential 2.5-second waits.
    // A rich reply with several CodeMirror cards must not add 20 seconds
    // to a completed request's final publication path.
    for (let start=0; start<editors.length; start+=4) {
      await Promise.allSettled(editors.slice(start,start+4).map(async editor=>{

      const probe = crypto.randomUUID().replace(/-/g, "").toLowerCase();
      if (!/^[a-f0-9]{32}$/.test(probe) ||
          typeof editor.setAttribute !== "function") return;
      editor.setAttribute(EDITOR_PROBE_ATTR,probe);
      let timer;
      try {
        let reply=null;
        // The final ChatGPT code card may hydrate just after the terminal
        // observer first sees .cm-editor. Retry ONLY a missing attached
        // EditorView, at bounded delays, without scrolling, clicks or
        // repairing the model's reply from virtualized DOM lines.
        for (let attempt=0;attempt<3;attempt++) {
          if (!editor.isConnected || editor.getAttribute?.(EDITOR_PROBE_ATTR)!==probe) {
            reply={ok:false,reason:"editor-owner-scope-disconnected"};
            break;
          }
          let readTimer;
          try {
            reply=await Promise.race([
              chrome.runtime.sendMessage({
                type:"chat2api.native.editor.read-v297",
                request_id:active.requestId,probe,
              }),
              new Promise(resolve=>{readTimer=setTimeout(
                ()=>resolve({ok:false,reason:"editor-main-world-timeout"}),2500);
              }),
            ]);
          } finally {
            if (readTimer) clearTimeout(readTimer);
          }
          const bounded=(key,max)=>Number.isInteger(reply?.[key])
            && reply[key]>=0 && reply[key]<=max ? reply[key]:0;
          active.nativeEditorProbeScanned=Math.max(active.nativeEditorProbeScanned,
            bounded("scan_count",4096));
          active.nativeEditorProbeAttachments=Math.max(active.nativeEditorProbeAttachments,
            bounded("attachment_count",4096));
          active.nativeEditorProbeVisibleLines=Math.max(active.nativeEditorProbeVisibleLines,
            bounded("dom_lines",4096));
          active.nativeEditorProbeVirtualized ||= reply?.virtual_gap===true;
          active.nativeEditorReactFiberHosts=Math.max(active.nativeEditorReactFiberHosts,
            bounded("react_fiber_hosts",32));
          active.nativeEditorReactCandidateCount=Math.max(active.nativeEditorReactCandidateCount,
            bounded("react_candidate_count",32));
          active.nativeEditorReactAnchorCount=Math.max(active.nativeEditorReactAnchorCount,
            bounded("react_anchor_count",8));
          active.nativeEditorReactHookNodes=Math.max(active.nativeEditorReactHookNodes,
            bounded("react_hook_nodes",32));
          active.nativeEditorReactArrayNodes=Math.max(active.nativeEditorReactArrayNodes,
            bounded("react_array_nodes",32));
          active.nativeEditorReactDocumentNodes=Math.max(active.nativeEditorReactDocumentNodes,
            bounded("react_document_nodes",32));
          if (reply?.ok || reply?.reason!=="editor-view-not-found" || attempt===2)
            break;
          active.nativeEditorProbeRetries++;
          await new Promise(resolve=>setTimeout(resolve,attempt===0?160:360));
        }
        if (reply?.ok === true &&
            ["codemirror-state-v297","react-owned-code-v302"].includes(reply.source) &&
            typeof reply.text === "string" && reply.text.trim() &&
            reply.length === reply.text.length && reply.text.length <= 150000 &&
            active.requestId && editor.isConnected) {
          active.nativeEditorDocs.set(editor,{
            source:reply.source,text:reply.text,
          });
          active.nativeEditorStateResolvedCount++;
          if (reply.source==="react-owned-code-v302")
            active.nativeEditorReactRecovered++;
        } else {
          active.nativeEditorStateFailure = String(
            reply?.reason || "editor-full-state-unavailable"
          ).slice(0,60);
        }
      } catch (_) {
        active.nativeEditorStateFailure = "editor-state-transport-error";
      } finally {
        if (timer) clearTimeout(timer);
        if (editor.getAttribute?.(EDITOR_PROBE_ATTR) === probe)
          editor.removeAttribute?.(EDITOR_PROBE_ATTR);
      }
      }));
    }
  }

  async function capture(active, final = false) {
    if (!active?.requestId || !active.submitStartedAt) return;
    const now = Date.now();
    // A final capture can supersede an unacknowledged progress revision.
    // Only its own transfer may publish capture state or send more chunks.
    if (active.nativeTransferInFlight?.final) {
      if (final) await active.nativeTransferInFlight.done;
      return;
    }
    if (!final && (active.nativeFinalCaptureStarted || active.nativeTransferInFlight
        || now - Number(active.nativeLastAt || 0) < (active.nativeHeavySnapshot ? 6500 : 900))) return;
    const transfer = {final};
    active.nativeTransferInFlight = transfer;
    active.nativeLastAt = now;
    transfer.done = captureRevision(active, transfer);
    await transfer.done;
  }

  async function captureRevision(active, transfer) {
    const {final} = transfer;
    active.nativeFinalCaptureCommitted = false;
    if (final) {
      active.nativeFinalCaptureStarted = true;
      active.nativeChunkComplete = false;
      active.nativeTransportAckError = "";
      // Never reuse a prepared proof from an earlier incremental revision
      // or a different request / previous assistant selection.
      active.nativePreparedEditorMerge = null;
      active.nativePreparedEditorReason = "";
    }
    try {
      if (final) {
        await resolveImageIdentities(active);
        await resolveVirtualEditorDocs(active);
        // The read-only full CodeMirror document and its original DOM card
        // have already been verified together NOW. Stage only their bounded
        // exact Markdown positioning evidence while the DOM is still live:
        // sending the native snapshot/ACK below is asynchronous, and page
        // hydration can detach the card before request-v6's terminal merge.
        const docs=active.nativeEditorDocs;
        if (active.nativeMessageIdentityBound === true
            && docs instanceof Map && docs.size>0
            && docs.size===active.nativeEditorStateCandidateCount) {
          const region=globalThis.__CHAT2API_NATIVE_DOM_EVIDENCE_V1__
            ?.replyRoots?.(active);
          const root=region?.scope==="verified_native_assistant_selection"
            && region.roots?.length===1 ? region.roots[0] : null;
          const rich=globalThis.__CHAT2API_RICH_RESPONSE_V69__;
          const messageId=String(root?.getAttribute?.(
            "data-chatgpt-selection-message-id")||"");
          if (root?.isConnected && root===active.nativeVerifiedReplyScope
              && /^[A-Za-z0-9-]{12,100}$/.test(messageId)
              && [...docs.keys()].every(editor=>editor?.isConnected
                && root.contains?.(editor))
              && typeof rich?.prepareVerifiedEditorMarkdown==="function") {
            const prepared=rich.prepareVerifiedEditorMarkdown(root,docs);
            if (prepared?.ok && prepared.integrated===docs.size) {
              active.nativePreparedEditorMerge={
                requestId:active.requestId,
                messageId,
                messageScope:root,
                codeTexts:prepared.codeTexts,
                enriched:prepared.enriched,
                integrated:prepared.integrated,
              };
              active.nativePreparedEditorReason="prepared-verified-message-id";
            } else {
              active.nativePreparedEditorReason=String(
                prepared?.reason||"editor-preparation-unavailable").slice(0,60);
            }
          } else {
            active.nativePreparedEditorReason="prepared-reply-owner-unavailable";
          }
        }
      }
      let tree = snapshot(active);
      // Transiently cleared WebGL buffers may be readable on a later frame.
      // Do not alter the upstream context or accept a blank raster as proof.
      if (final && active.nativeCanvasOmitted && typeof requestAnimationFrame === "function") {
        for (let attempt=0;attempt<2 && active.nativeCanvasOmitted;attempt++) {
          if (active.nativeTransferInFlight !== transfer) return;
          await new Promise(resolve=>{
            let done=false;
            const finish=()=>{if(!done){done=true;resolve();}};
            requestAnimationFrame(finish);
            setTimeout(finish,100);
          });
          tree = snapshot(active);
        }
      }
      if (!tree) {
        active.nativeCaptureFailure = "structural-" +
          String(active.nativeStructuralFailure || "unavailable").slice(0,60);
        return;
      }
      const hash = JSON.stringify(tree.root);
      if (!final && hash === active.nativeLastHash) return;
      const json = JSON.stringify(tree);
      const bytes = new TextEncoder().encode(json);
      if (bytes.byteLength > MAX_RAW_BYTES) {
        active.nativeCaptureFailure = "native-chunk-total-byte-cap";
        return;
      }
      active.nativeHeavySnapshot = bytes.byteLength > 640000;
      active.nativeChunkComplete = false;
      active.nativeTransportAckError = "";
      // Reserve the wire revision before the first asynchronous send. A lost
      // ACK must not let a later, different tree reuse that revision.
      active.nativeSentRevision = tree.revision;
      const chunked = bytes.byteLength > 900000;
      const reply = chunked
        ? await deliverChunks(active, tree, bytes, transfer)
        : await chrome.runtime.sendMessage({type:"chat2api.native.ack",event:{
          type:"chat.native.snapshot",request_id:active.requestId,snapshot:tree,
        }});
      if (active.nativeTransferInFlight !== transfer) return;
      if (reply?.ok === true && reply?.committed === true) {
        active.nativeChunkComplete = true;
        active.nativeFinalCaptureCommitted = final;
        active.nativeLastHash = hash;
        active.nativeRevision = tree.revision;
        active.nativeCaptureFailure = "";
      } else {
        const fallback = chunked ? "native-chunk-not-committed" : "native-snapshot-not-committed";
        active.nativeTransportAckError = String(reply?.error || fallback).slice(0,80);
        active.nativeCaptureFailure = "native-transport-incomplete";
      }
    } catch (_) {
      if (active.nativeTransferInFlight === transfer)
        active.nativeCaptureFailure = "native-transport-failed";
    } finally {
      if (active.nativeTransferInFlight === transfer) active.nativeTransferInFlight = null;
    }
  }

  function nativeTreeItemLevel(element,group) {
    const raw=element.getAttribute?.("aria-level");
    if(raw!==null)return Number(raw);
    let level=1;
    for(let ancestor=element.parentElement;ancestor && ancestor!==group;ancestor=ancestor.parentElement)
      if(ancestor.getAttribute?.("role")==="treeitem")level++;
    return level;
  }

  function nativeTreeItemIdentityIsCurrent(element,target) {
    const group=target?.group,identity=target?.identity;
    if(!group?.isConnected || !identity || group.getAttribute?.("role")!=="tree" ||
        element.closest?.("[role='tree']")!==group || !nativeElementVisible(element))return false;
    const parent=element.parentElement || group;
    const siblings=composedFind(parent,node=>node.getAttribute?.("role")==="treeitem" &&
      node.parentElement===parent && node.closest?.("[role='tree']")===group,129);
    const orderedItems=composedFind(group,node=>node.getAttribute?.("role")==="treeitem" &&
      node.closest?.("[role='tree']")===group,257);
    const level=nativeTreeItemLevel(element,group);
    let parentLevel=level;
    for(let index=orderedItems.indexOf(element)-1;index>=0 && parentLevel>1;index--){
      const ancestor=orderedItems[index];
      const ancestorLevel=nativeTreeItemLevel(ancestor,group);
      if(Number.isFinite(ancestorLevel) && ancestorLevel<parentLevel){
        const expanded=ancestor.getAttribute?.("aria-expanded");
        const disabled=ancestor.getAttribute?.("aria-disabled");
        if(expanded!=="true" || (disabled!==null && disabled!=="false"))return false;
        parentLevel=ancestorLevel;
      }
    }
    const posRaw=element.getAttribute?.("aria-posinset");
    const sizeRaw=element.getAttribute?.("aria-setsize");
    const pos=posRaw===null ? siblings.indexOf(element)+1 : Number(posRaw);
    const setsize=sizeRaw===null || Number(sizeRaw)===-1 ? Math.max(1,siblings.length) : Number(sizeRaw);
    return siblings.includes(element) && Number.isInteger(level) && level===identity.level &&
      Number.isInteger(pos) && pos===identity.posinset && Number.isInteger(setsize) && setsize===identity.setsize;
  }
  function nativeGridCellIdentityIsCurrent(element,target) {
    const group=target?.group,identity=target?.identity;
    if(!group?.isConnected || !identity || group.getAttribute?.("role")!=="grid" ||
        element.closest?.("[role='grid']")!==group || !nativeElementVisible(element))return false;
    const rowElement=element.closest?.("[role='row']");
    if(identity.rowElement && rowElement!==identity.rowElement)return false;
    const rowRaw=element.getAttribute?.("aria-rowindex") ?? rowElement?.getAttribute?.("aria-rowindex") ?? null;
    const colRaw=element.getAttribute?.("aria-colindex");
    const rows=rowRaw===null && rowElement ? composedFind(group,node=>node.getAttribute?.("role")==="row" &&
      node.closest?.("[role='grid']")===group,129) : [];
    const rowindex=rowRaw===null ? (rowElement ? rows.indexOf(rowElement)+1 : 0) : Number(rowRaw);
    const cellRoles=new Set(["gridcell","rowheader","columnheader"]);
    const rowCells=rowElement ? composedFind(rowElement,node=>cellRoles.has(node.getAttribute?.("role")) &&
      node.closest?.("[role='row']")===rowElement && node.closest?.("[role='grid']")===group,257) : [];
    const colindex=colRaw===null ? rowCells.indexOf(element)+1 : Number(colRaw);
    return rowindex===identity.rowindex && colindex===identity.colindex &&
      element.getAttribute?.("role")===identity.role;
  }
  function nativeTreeGridRowLevel(row,group) {
    const raw=row.getAttribute?.("aria-level");
    if(raw!==null)return Number(raw);
    let level=1;
    for(let ancestor=row.parentElement;ancestor && ancestor!==group;ancestor=ancestor.parentElement)
      if(ancestor.getAttribute?.("role")==="row")level++;
    return level;
  }

  function nativeTreeGridCellIdentityIsCurrent(element,target) {
    const group=target?.group,identity=target?.identity;
    if(!group?.isConnected || !identity || group.getAttribute?.("role")!=="treegrid" ||
        element.closest?.("[role='treegrid']")!==group || !nativeElementVisible(element))return false;
    const rowElement=element.closest?.("[role='row']");
    if(!rowElement || rowElement!==identity.rowElement || rowElement.closest?.("[role='treegrid']")!==group)return false;
    const rows=composedFind(group,node=>node.getAttribute?.("role")==="row" &&
      node.closest?.("[role='treegrid']")===group,129);
    const rowIndexFor=row=>{
      const raw=row.getAttribute?.("aria-rowindex");
      return raw===null?rows.indexOf(row)+1:Number(raw);
    };
    const orderedRows=rows.slice().sort((left,right)=>rowIndexFor(left)-rowIndexFor(right));
    const rowindex=rowIndexFor(rowElement);
    const level=nativeTreeGridRowLevel(rowElement,group);
    // ARIA TreeGrids often flatten rows in the DOM and express ancestry only
    // through aria-level. Walk preceding logical rows as well as supporting
    // genuinely nested DOM rows, revoking descendants of collapsed parents.
    let parentLevel=level;
    for(let index=orderedRows.indexOf(rowElement)-1;index>=0 && parentLevel>1;index--){
      const ancestor=orderedRows[index];
      const ancestorLevel=nativeTreeGridRowLevel(ancestor,group);
      if(Number.isFinite(ancestorLevel) && ancestorLevel<parentLevel){
        const expanded=ancestor.getAttribute?.("aria-expanded");
        const disabled=ancestor.getAttribute?.("aria-disabled");
        if(expanded!=="true" || (disabled!==null && disabled!=="false"))return false;
        parentLevel=ancestorLevel;
      }
    }
    const expandedRaw=rowElement.getAttribute?.("aria-expanded");
    const colRaw=element.getAttribute?.("aria-colindex");
    const cells=composedFind(rowElement,node=>["gridcell","rowheader","columnheader"].includes(node.getAttribute?.("role")) &&
      node.closest?.("[role='row']")===rowElement && node.closest?.("[role='treegrid']")===group,257);
    const colindex=colRaw===null?cells.indexOf(element)+1:Number(colRaw);
    return cells.includes(element) && rowindex===identity.rowindex && colindex===identity.colindex &&
      element.getAttribute?.("role")===identity.role && level===identity.level &&
      (expandedRaw!==null)===identity.expandable && (expandedRaw==="true")===identity.expanded &&
      (rowElement.getAttribute?.("aria-selected")==="true")===identity.rowSelected &&
      (rowElement.getAttribute?.("aria-disabled")==="true")===identity.rowDisabled;
  }
  function applyNativeInteraction(message) {
    const requestId = String(message?.request_id || "");
    const revision = Number(message?.revision);
    const interactionId = String(message?.interaction_id || "");
    if (!/^req_[A-Za-z0-9_-]{8,120}$/.test(requestId)
        || !Number.isInteger(revision) || revision < 1
        || !/^nc_[1-9][0-9]{0,6}_[1-9][0-9]{0,3}$/.test(interactionId)
        || !/^[a-f0-9]{32}$/.test(String(message?.action_id || ""))) {
      return {ok:false,error:"invalid-interaction-envelope"};
    }
    const actionId = String(message?.action_id || "");
    const action = String(message?.action || "");
    const value = message?.value;
    const previousAction = nativeControlAppliedActions.get(actionId);
    if (previousAction) {
      if (previousAction.requestId === requestId
          && previousAction.revision === revision
          && previousAction.interactionId === interactionId
          && previousAction.action === action
          && Object.is(previousAction.value,value)) {
        return {...previousAction.response,duplicate:true};
      }
      return {ok:false,error:"native-interaction-action-id-reused"};
    }
    const revisions = nativeControlTargetsByRequest.get(requestId);
    if (nativeControlLatestRevision.get(requestId) !== revision) {
      return {ok:false,error:"native-interaction-revision-already-consumed"};
    }
    const targets = revisions?.get(revision);
    const target = targets?.get(interactionId);
    const element = target?.element;
    if (!element || !element.isConnected) return {ok:false,error:"native-control-no-longer-connected"};
    if (element.disabled || element.matches?.(":disabled") || element.getAttribute?.("aria-disabled")==="true")
      return {ok:false,error:"native-control-disabled"};
    const liveAriaDisabled=element.getAttribute?.("aria-disabled");
    if(liveAriaDisabled!==null && !["true","false"].includes(liveAriaDisabled))
      return {ok:false,error:"native-control-disabled-state-invalid"};
    // The original node may have been repurposed by the live page since
    // capture. A stale checkbox must never click a newly assigned submit
    // button, or mutate a control that moved into an account/form surface.
    const tag=element.tagName?.toLowerCase();
    const liveType=String(element.type || element.getAttribute?.("type") || "").toLowerCase();
    const menuAction=target.kind==="menu-action";
    const menuSubmenuTrigger=target.kind==="menu-submenu";
    const dialogAction=target.kind==="dialog-action";
    const popupTrigger=target.kind==="popup-trigger";
    const dialogText=target.kind==="dialog-text";
    const dialogTextMaxLength=Number.isInteger(Number(element.maxLength)) && Number(element.maxLength)>0
      ? Math.min(512,Number(element.maxLength)) : 512;
    if ((menuAction || menuSubmenuTrigger || dialogAction || popupTrigger) && !nativeElementVisible(element))
      return {ok:false,error:"native-control-hidden"};
    const unsafeScope=popupTrigger
      ? element.closest?.("form,nav,aside,header,footer,[role='menu'],[role='dialog'],[role='alertdialog'],[data-message-author-role='user'],[contenteditable='true']")
      : menuAction
        ? element.closest?.("form,nav,aside,header,footer,[role='dialog'],[data-message-author-role='user'],[contenteditable='true']")
        : dialogAction
          ? element.closest?.("form,nav,aside,header,footer,[role='menu'],[data-message-author-role='user'],[contenteditable='true']")
          : menuSubmenuTrigger
            ? element.closest?.("form,nav,aside,header,footer,[role='dialog'],[role='alertdialog'],[data-message-author-role='user'],[contenteditable='true']")
            : dialogText
              ? element.closest?.("nav,aside,header,footer,[role='menu'],[data-message-author-role='user'],[contenteditable='true']")
              : element.closest?.("form,nav,aside,header,footer,[role='menu'],[role='dialog'],[data-message-author-role='user'],[contenteditable='true']");
    if ((element.form && !dialogText) || unsafeScope ||
        (dialogText && (
          tag!=="input" || !["text","search","email","url","tel"].includes(liveType) ||
          element.closest?.("dialog,[role='dialog'],[role='alertdialog']")!==target.group ||
          target.group?.getAttribute?.("id")!==target.identity?.dialogSourceId ||
          !nativeDialogIsOpen(target.group) ||
          !nativeDialogPanelScopeIsCurrent(target.group,target.roots) ||
          !nativeElementVisible(element) ||
          !target.roots?.some(root=>root.isConnected && (root===target.group || root.contains?.(target.group))) ||
          !target.roots?.some(root=>root.isConnected && (root===element || root.contains?.(element))) ||
          (element.form || null)!==(target.identity?.form || null) ||
          element.readOnly || element.getAttribute?.("readonly")!==null ||
          /password|one-time-code|cc-|credit-card|token|secret/.test(
            String(element.getAttribute?.("autocomplete") || "").toLowerCase()) ||
          dialogTextMaxLength!==target.identity?.maxLength
        )) ||
        (dialogAction && (element.closest?.("dialog,[role='dialog'],[role='alertdialog']")!==target.group ||
          !nativeDialogIsOpen(target.group) ||
          !target.roots?.some(root=>root.isConnected && (root===target.group || root.contains?.(target.group))) ||
          !target.roots?.some(root=>root.isConnected && (root===element || root.contains?.(element))))) ||
        (menuAction && (element.closest?.("[role='menu']")!==target.group ||
          !target.group?.isConnected || target.group.getAttribute?.("role")!=="menu" ||
          !nativeElementVisible(target.group) ||
          !target.roots?.some(root=>root.isConnected && (root===target.group || root.contains?.(target.group))) ||
          !target.roots?.some(root=>root.isConnected && (root===element || root.contains?.(element))))) ||
        (menuSubmenuTrigger && (
          !["button","div","span"].includes(tag) || element.getAttribute?.("role")!=="menuitem" ||
          element.closest?.("[role='menu']")!==target.identity?.parentMenu ||
          !target.identity?.parentMenu?.isConnected || target.identity.parentMenu.getAttribute?.("role")!=="menu" ||
          !nativeElementVisible(target.identity.parentMenu) ||
          ![null,"false"].includes(target.identity.parentMenu.getAttribute?.("aria-disabled")) ||
          !target.group?.isConnected || target.group===target.identity.parentMenu ||
          target.group.getAttribute?.("id")!==target.identity.popupId ||
          target.group.getAttribute?.("role")!=="menu" ||
          ![null,"false"].includes(target.group.getAttribute?.("aria-disabled")) ||
          element.getAttribute?.("aria-haspopup")!=="menu" ||
          element.getAttribute?.("aria-controls")!==target.identity.popupId ||
          !["true","false"].includes(element.getAttribute?.("aria-expanded")) ||
          (element.getAttribute?.("aria-expanded")==="true" && !nativeElementVisible(target.group)) ||
          !target.roots?.some(root=>root.isConnected && (root===target.identity.parentMenu || root.contains?.(target.identity.parentMenu))) ||
          !target.roots?.some(root=>root.isConnected && (root===target.group || root.contains?.(target.group))) ||
          !target.roots?.some(root=>root.isConnected && (root===element || root.contains?.(element)))
        )) ||
        element.parentElement?.closest?.("a[href],button,[role='button'],[role='link']"))
      return {ok:false,error:"native-control-no-longer-in-safe-scope"};
    if ((["checkbox","radio","range"].includes(target.kind) && (tag!=="input" || liveType!==target.kind)) ||
        (dialogText && (tag!=="input" || liveType!==target.identity?.inputType))
        || (target.kind==="aria-radio" && (!["button","div","span"].includes(tag)
            || element.getAttribute?.("role")!=="radio" || element.closest?.("[role='radiogroup']")!==target.group
            || !target.group?.isConnected
            || ![null,"false"].includes(target.group.getAttribute?.("aria-disabled"))
            || !["true","false"].includes(element.getAttribute?.("aria-checked"))))
        || (target.kind==="select" && (tag!=="select" || element.multiple))
        || (target.kind==="aria-disclosure" && (nativeDisclosurePanel(element)!==target.group ||
            !target.roots?.some(root=>root.isConnected && (root===target.group || root.contains?.(target.group))) ||
            !target.roots?.some(root=>root.isConnected && (root===element || root.contains?.(element)))))
        || (target.kind==="disclosure" && tag!=="details")
        || (popupTrigger && (
            tag!=="button" || liveType!=="button" || element.getAttribute?.("type")!=="button" ||
            !["menu","dialog"].includes(target.identity?.popupKind) ||
            element.getAttribute?.("aria-haspopup")!==target.identity.popupKind ||
            element.getAttribute?.("aria-controls")!==target.identity.popupId ||
            !["true","false"].includes(element.getAttribute?.("aria-expanded")) ||
            !target.group?.isConnected || target.group.getAttribute?.("id")!==target.identity.popupId ||
            ![null,"false"].includes(target.group.getAttribute?.("aria-disabled")) ||
            !target.roots?.some(root=>root.isConnected && (root===target.group || root.contains?.(target.group))) ||
            !target.roots?.some(root=>root.isConnected && (root===element || root.contains?.(element))) ||
            nativeMenuDialogPopup(element,target.roots?.filter(root=>root!==target.group),true)!==target.group ||
            (target.identity.popupKind==="menu" &&
              (target.group.getAttribute?.("role")!=="menu" ||
                (target.group.getAttribute?.("aria-disabled")!==null &&
                  !["true","false"].includes(target.group.getAttribute?.("aria-disabled"))) ||
                (element.getAttribute?.("aria-expanded")==="true" &&
                  (getComputedStyle(target.group).display==="none" ||
                    getComputedStyle(target.group).visibility==="hidden" ||
                    target.group.getAttribute?.("aria-hidden")==="true")))) ||
            (target.identity.popupKind==="dialog" &&
              (!(target.group.tagName?.toLowerCase()==="dialog" ||
                 ["dialog","alertdialog"].includes(target.group.getAttribute?.("role"))) ||
                (target.group.getAttribute?.("role")!==null &&
                 !["dialog","alertdialog"].includes(target.group.getAttribute?.("role"))))) ||
            (target.identity.popupKind==="dialog" &&
              target.group.getAttribute?.("aria-modal")!==null &&
              !["true","false"].includes(target.group.getAttribute?.("aria-modal"))) ||
            (target.identity.popupKind==="dialog" &&
              element.getAttribute?.("aria-expanded")==="true" && !nativeDialogIsOpen(target.group)) ||
            element.closest?.("form,nav,aside,header,footer,[role='menu'],[role='dialog'],[role='alertdialog'],[contenteditable='true'],[data-message-author-role='user']")
          ))
        || (target.kind==="action" && !(
            (tag==="button" && liveType==="button" && element.getAttribute?.("type")==="button"
              && (!element.getAttribute?.("aria-haspopup") || element.getAttribute?.("aria-haspopup")==="false")
              && !element.getAttribute?.("aria-controls")
              && (!element.getAttribute?.("role") || element.getAttribute?.("role")==="button"))
            || (["div","span"].includes(tag) && element.getAttribute?.("role")==="button")))
        || (target.kind==="dialog-action" && (
            !((tag==="button" && liveType==="button" && element.getAttribute?.("type")==="button" &&
                (element.getAttribute?.("role")===null || element.getAttribute?.("role")==="button")) ||
              (["div","span"].includes(tag) && element.getAttribute?.("role")==="button")) ||
            element.closest?.("dialog,[role='dialog'],[role='alertdialog']")!==target.group ||
            ![null,"false"].includes(element.getAttribute?.("aria-haspopup")) ||
            element.getAttribute?.("aria-controls")!==null ||
            element.getAttribute?.("aria-expanded")!==null ||
            !nativeDialogIsOpen(target.group) ||
            !nativeDialogPanelScopeIsCurrent(target.group,target.roots) ||
            !target.roots?.some(root=>root.isConnected && (root===target.group || root.contains?.(target.group))) ||
            !target.roots?.some(root=>root.isConnected && (root===element || root.contains?.(element)))))
        || (target.kind==="menu-action" && (!["button","div","span"].includes(tag) ||
            element.getAttribute?.("role")!=="menuitem" ||
            element.closest?.("[role='menu']")!==target.group ||
            !target.group?.isConnected || target.group.getAttribute?.("role")!=="menu" ||
            ![null,"false"].includes(target.group.getAttribute?.("aria-disabled")) ||
            ![null,"false"].includes(element.getAttribute?.("aria-disabled")) ||
            (element.getAttribute?.("aria-haspopup")!==null && element.getAttribute?.("aria-haspopup")!=="false") ||
            element.getAttribute?.("aria-controls")!==null || element.getAttribute?.("aria-expanded")!==null ||
            !target.roots?.some(root=>root.isConnected && (root===target.group || root.contains?.(target.group))) ||
            !target.roots?.some(root=>root.isConnected && (root===element || root.contains?.(element)))))
        || (target.kind==="aria-toggle" && !(["button","div","span"].includes(tag) && ["checkbox","switch"].includes(element.getAttribute?.("role"))))
        || (target.kind==="aria-gridcell" && (!["button","div","span","td","th"].includes(tag) ||
            !["gridcell","rowheader","columnheader"].includes(element.getAttribute?.("role")) ||
            !nativeGridCellIdentityIsCurrent(element,target) ||
            ![null,"false"].includes(target.group?.getAttribute?.("aria-disabled")) ||
            (target.multiselectable ? target.group?.getAttribute?.("aria-multiselectable")!=="true" :
              ![null,"false"].includes(target.group?.getAttribute?.("aria-multiselectable"))) ||
            ![null,"false"].includes(element.getAttribute?.("aria-disabled")) ||
            ![null,"true","false"].includes(element.getAttribute?.("aria-selected"))))        || (target.kind==="aria-treegridcell" && (![ "button","div","span","td","th" ].includes(tag) ||
            !["gridcell","rowheader","columnheader"].includes(element.getAttribute?.("role")) ||
            !nativeTreeGridCellIdentityIsCurrent(element,target) ||
            ![null,"false"].includes(target.group?.getAttribute?.("aria-disabled")) ||
            (target.multiselectable ? target.group?.getAttribute?.("aria-multiselectable")!=="true" :
              ![null,"false"].includes(target.group?.getAttribute?.("aria-multiselectable")) ) ||
            ![null,"false"].includes(element.getAttribute?.("aria-disabled")) ||
            ![null,"true","false"].includes(element.getAttribute?.("aria-selected"))))
        || (target.kind==="aria-treeitem" && (!["button","div","span","li"].includes(tag) ||
            element.getAttribute?.("role")!=="treeitem" || !nativeTreeItemIdentityIsCurrent(element,target) ||
            ![null,"false"].includes(target.group?.getAttribute?.("aria-disabled")) ||
            (target.multiselectable ? target.group?.getAttribute?.("aria-multiselectable")!=="true" :
              ![null,"false"].includes(target.group?.getAttribute?.("aria-multiselectable"))) ||
            ![null,"false"].includes(element.getAttribute?.("aria-disabled")) ||
            ![null,"true","false"].includes(element.getAttribute?.("aria-selected")) ||
            ![null,"true","false"].includes(element.getAttribute?.("aria-expanded")) ||
            (element.getAttribute?.("aria-expanded")!==null)!==Boolean(target.identity?.expandable)))
        || (target.kind==="aria-option" && (!["button","div","span","li"].includes(tag) ||
            element.getAttribute?.("role")!=="option" ||
            element.closest?.("[role='listbox']")!==target.group ||
            !target.group?.isConnected ||
            ![null,"false"].includes(target.group.getAttribute?.("aria-disabled")) ||
            (target.multiselectable
              ? target.group.getAttribute?.("aria-multiselectable")!=="true"
              : ![null,"false"].includes(target.group.getAttribute?.("aria-multiselectable"))) ||
            ![null,"false"].includes(element.getAttribute?.("aria-disabled")) ||
            ![null,"true","false"].includes(element.getAttribute?.("aria-selected")))))
      return {ok:false,error:"native-control-kind-changed"};
    try {
      if (dialogText && action==="set_value" && typeof value==="string") {
        const maxLength=target.identity?.maxLength;
        if(!Number.isInteger(maxLength) || maxLength<1 || maxLength>512 ||
            dialogTextMaxLength!==maxLength || !safeOptionText(value,maxLength))
          return {ok:false,error:"native-dialog-text-value-out-of-bounds"};
        const setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,"value")?.set;
        if(setter)setter.call(element,value);
        else element.value=value;
        element.dispatchEvent(new Event("input",{bubbles:true,composed:true}));
        element.dispatchEvent(new Event("change",{bubbles:true,composed:true}));
      } else if (target.kind === "disclosure" && action === "set_open" && typeof value === "boolean") {
        element.open = value;
      } else if (target.kind === "checkbox" && action === "set_checked" && typeof value === "boolean") {
        if (Boolean(element.checked) !== value) element.click();
      } else if (target.kind === "radio" && action === "set_checked" && value === true) {
        if (!element.checked) element.click();
      } else if (target.kind === "aria-radio" && action === "set_checked" && value === true) {
        // Only the upstream component may change selection; do not forge
        // aria-checked or activate another radio on its behalf.
        if(element.getAttribute("aria-checked")!=="true")element.click();
      } else if (target.kind === "aria-option" && action === "set_selected" && typeof value === "boolean") {
        if(element.closest?.("[role='listbox']")!==target.group ||
            !target.group?.isConnected ||
            ![null,"false"].includes(target.group.getAttribute?.("aria-disabled")) ||
            (target.multiselectable
              ? target.group.getAttribute?.("aria-multiselectable")!=="true"
              : ![null,"false"].includes(target.group.getAttribute?.("aria-multiselectable"))) ||
            ![null,"false"].includes(element.getAttribute?.("aria-disabled")) ||
            ![null,"true","false"].includes(element.getAttribute?.("aria-selected")) ||
            (!target.multiselectable && value!==true))
          return {ok:false,error:"native-listbox-option-no-longer-valid"};
        if((element.getAttribute("aria-selected")==="true")!==value)element.click();
      } else if (target.kind === "range" && action === "set_value"
          && typeof value === "number" && Number.isFinite(value)) {
        const min = Number(element.min || 0), max = Number(element.max || 100);
        const step = Number(element.step || 1);
        const units = (value - min) / step;
        if (!Number.isFinite(min) || !Number.isFinite(max) || !Number.isFinite(step)
            || min >= max || step <= 0 || value < min || value > max
            || Math.abs(units - Math.round(units)) > 1e-6) {
          return {ok:false,error:"native-range-value-out-of-bounds"};
        }
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
        if (setter) setter.call(element, String(value));
        else element.value = String(value);
        element.dispatchEvent(new Event("input",{bubbles:true,composed:true}));
        element.dispatchEvent(new Event("change",{bubbles:true,composed:true}));
      } else if (target.kind === "select" && action === "set_value" && typeof value === "string") {
        const option = [...(element.options || [])].find(item =>
          String(item.value) === value && !item.disabled && !item.closest?.("optgroup[disabled]"));
        if (!option) return {ok:false,error:"native-select-option-not-allowed"};
        const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
        if (setter) setter.call(element, value);
        else element.value = value;
        element.dispatchEvent(new Event("input",{bubbles:true,composed:true}));
        element.dispatchEvent(new Event("change",{bubbles:true,composed:true}));
      } else if (target.kind === "tab" && action === "set_selected" && value === true) {
        if (element.getAttribute?.("role") !== "tab"
            || (element.tagName?.toLowerCase() === "button" && element.form)
            || element.closest?.("[role='tablist']") !== target.group
            || !target.group?.isConnected
            || ![null,"false"].includes(target.group.getAttribute?.("aria-disabled"))
            || element.getAttribute?.("aria-disabled") === "true"
            || !["true","false"].includes(element.getAttribute?.("aria-selected"))) {
          return {ok:false,error:"native-tab-no-longer-valid"};
        }
        if (element.getAttribute("aria-selected") !== "true") element.click();
      } else if (target.kind === "toggle" && action === "set_pressed" && typeof value === "boolean") {
        const current=element.getAttribute?.("aria-pressed");
        if (!(element.tagName?.toLowerCase() === "button" ||
              ["div","span"].includes(element.tagName?.toLowerCase()) &&
              element.getAttribute?.("role") === "button")
            || element.form
            || !["true","false"].includes(current)
            || ![null,"true","false"].includes(element.getAttribute?.("aria-disabled"))) {
          return {ok:false,error:"native-toggle-no-longer-valid"};
        }
        if ((current==="true") !== value) element.click();
      } else if ((target.kind === "popup-trigger" || target.kind === "menu-submenu") &&
          action === "set_pressed" && typeof value === "boolean") {
        if((element.getAttribute("aria-expanded")==="true")!==value)element.click();
      } else if (target.kind === "aria-disclosure" && action === "set_pressed" && typeof value === "boolean") {
        if((element.getAttribute("aria-expanded")==="true")!==value)element.click();
      } else if (target.kind === "aria-toggle" && action === "set_pressed" && typeof value === "boolean") {
        const role=element.getAttribute?.("role");
        const current=element.getAttribute?.("aria-checked");
        if (!["checkbox","switch"].includes(role) || !["true","false"].includes(current)) {
          return {ok:false,error:"native-aria-toggle-no-longer-valid"};
        }
        // A semantic ARIA checkbox/switch is activated by its click handler.
        // Never forge aria-checked or synthesize extra events: the subsequent
        // DOM recapture must reflect the component's actual state.
        if ((current==="true") !== value) element.click();
      } else if ((target.kind === "aria-gridcell" || target.kind === "aria-treegridcell") && action === "activate" && value === null) {
        element.click();
      } else if (target.kind === "aria-treeitem" && action === "activate" && value === null) {
        element.click();
      } else if ((target.kind === "action" || target.kind === "menu-action" || target.kind === "dialog-action") &&
          action === "activate" && value === null) {
        if (target.kind==="dialog-action") {
          const validNativeButton=tag==="button" && liveType==="button" &&
            element.getAttribute?.("type")==="button" &&
            (element.getAttribute?.("role")===null || element.getAttribute?.("role")==="button");
          const validCustomButton=["div","span"].includes(tag) &&
            element.getAttribute?.("role")==="button";
          if ((!validNativeButton && !validCustomButton) ||
              element.closest?.("dialog,[role='dialog'],[role='alertdialog']")!==target.group ||
              ![null,"false"].includes(element.getAttribute?.("aria-haspopup")) ||
              element.getAttribute?.("aria-controls")!==null ||
              element.getAttribute?.("aria-expanded")!==null ||
              !nativeDialogIsOpen(target.group) ||
              !target.roots?.some(root=>root.isConnected && (root===target.group || root.contains?.(target.group))) ||
              !target.roots?.some(root=>root.isConnected && (root===element || root.contains?.(element)))) {
            return {ok:false,error:"native-dialog-action-no-longer-valid"};
          }
        } else if (target.kind==="menu-action") {
          if (element.getAttribute?.("role")!=="menuitem" ||
              element.closest?.("[role='menu']")!==target.group || !target.group?.isConnected ||
              ![null,"false"].includes(target.group.getAttribute?.("aria-disabled")) ||
              !target.roots?.some(root=>root.isConnected && (root===target.group || root.contains?.(target.group)))) {
            return {ok:false,error:"native-menu-item-no-longer-valid"};
          }
        } else if (!(tag==="button" || (["div","span"].includes(tag) && element.getAttribute?.("role")==="button"))) {
          return {ok:false,error:"native-action-button-no-longer-valid"};
        }
        element.click();
      } else {
        return {ok:false,error:"native-control-action-not-allowed"};
      }
      // The server publishes revision+1 after this exact action is ACKed.
      // Keep the same live DOM target map available for the next serialized action.
      revisions.set(revision + 1, targets);
      nativeControlLatestRevision.set(requestId, revision + 1);
      while (revisions.size > 8) revisions.delete(revisions.keys().next().value);
      const response = {ok:true,revision:revision + 1};
      nativeControlAppliedActions.set(actionId,{
        requestId,revision,interactionId,action,value,response,
      });
      while (nativeControlAppliedActions.size > 64) {
        nativeControlAppliedActions.delete(nativeControlAppliedActions.keys().next().value);
      }
      return response;
    } catch (_) {
      return {ok:false,error:"native-control-action-failed"};
    }
  }

  // Read only the actual visible raster originals in the same verified
  // reply. New bytes are bounded independently of canvas pixel previews.
  async function interactionImageEvidence(active,context) {
    const eligible=node=>{
      if (!(node instanceof Element) || node.tagName?.toLowerCase()!=="img" ||
          node.closest?.("form,nav,aside,footer,header,[role='dialog'],[role='menu'],[data-message-author-role='user']")) return false;
      const box=node.getBoundingClientRect?.(),style=getComputedStyle(node);
      return box && box.width>=40 && box.height>=40 && style.display!=="none" && style.visibility!=="hidden";
    };
    const images=[];
    for(const root of context.roots){
      for(const image of composedFind(root,eligible,5)){
        if(!images.includes(image))images.push(image);
        if(images.length>4)return null;
      }
    }
    const digests=new Map(),media=[];
    if(!images.length){active.nativeImageDigests=digests;return media;}
    const prior=new Set(),stack=[context.root];
    while(stack.length){
      const node=stack.pop();
      if(node?.tag==="img" && HASH_HEX.test(node.source_sha256||""))prior.add(node.source_sha256);
      if(Array.isArray(node?.children))stack.push(...node.children);
    }
    const controller=typeof AbortController==="function"?new AbortController():null;
    let timer, accepting=true,total=0;
    const work=Promise.all(images.map(async image=>{
      try{
        const source=String(image.currentSrc || image.getAttribute?.("src") || "");
        if(!source)return false;
        let result;
        if(/^https:\/\//i.test(source)){
          result=await chrome.runtime.sendMessage({type:"chat2api.media.interaction-v1",url:source});
        }else if(/^(blob:|data:image\/)/i.test(source) && globalThis.crypto?.subtle){
          if(/^data:image\//i.test(source) && source.length>4*Math.ceil(MAX_IDENTITY_BYTES/3)+128)return false;
          const response=await fetch(source,{credentials:"omit",redirect:"error",...(controller?{signal:controller.signal}:{})});
          if(!response.ok || Number(response.headers.get("content-length")||0)>MAX_IDENTITY_BYTES)return false;
          const blob=await response.blob();
          const mime=blob.type.toLowerCase();
          if(!IDENTITY_MIMES.has(mime) || !blob.size || blob.size>MAX_IDENTITY_BYTES)return false;
          const bytes=new Uint8Array(await blob.arrayBuffer());
          const hash=new Uint8Array(await crypto.subtle.digest("SHA-256",bytes));
          result={ok:true,sha256:[...hash].map(x=>x.toString(16).padStart(2,"0")).join(""),bytes:bytes.length};
          if(bytes.length<=MAX_INTERACTION_ORIGINAL && globalThis.btoa){
            const parts=[];
            for(let i=0;i<bytes.length;i+=16384)parts.push(String.fromCharCode(...bytes.subarray(i,i+16384)));
            result.mime=mime;result.base64=btoa(parts.join(""));
          }
        }
        if(!accepting || !result?.ok || !HASH_HEX.test(result.sha256) || !image.isConnected ||
            source!==String(image.currentSrc || image.getAttribute?.("src") || ""))return false;
        digests.set(image,result.sha256);
        if(!prior.has(result.sha256) && typeof result.base64==="string" && IDENTITY_MIMES.has(result.mime) &&
            Number.isInteger(result.bytes) && result.bytes<=MAX_INTERACTION_ORIGINAL &&
            total+result.bytes<=MAX_INTERACTION_ORIGINALS && !media.some(m=>m.sha256===result.sha256)){
          total+=result.bytes;
          media.push({sha256:result.sha256,mime:result.mime,base64:result.base64});
        }
        return true;
      }catch(_){return false;}
    }));
    try{
      const results=await Promise.race([work,new Promise(resolve=>{timer=setTimeout(()=>resolve(null),6500);})]);
      accepting=false;
      if(!results || results.some(ok=>!ok) || digests.size!==images.length)return null;
      active.nativeImageDigests=digests;
      return media;
    }finally{
      accepting=false;
      if(timer!==undefined)clearTimeout(timer);
      controller?.abort();
    }
  }

  async function recaptureAfterInteraction(message, response, context) {
    const requestId = String(message.request_id);
    const revision = Number(message.revision);
    // Allow the upstream UI to settle, then re-prove the exact original
    // assistant boundary. Never use a newly selected/latest reply.
    await new Promise(resolve=>setTimeout(resolve,180));
    if (nativeControlLatestRevision.get(requestId)!==revision+1 ||
        nativeControlCaptureContexts.get(requestId)!==context) return;
    const region = globalThis.__CHAT2API_NATIVE_DOM_EVIDENCE_V1__?.replyRoots?.(context.active);
    if (!Array.isArray(region?.roots) || region.roots.length!==context.roots.length ||
        region.roots.some((root,index)=>root!==context.roots[index] || !root.isConnected)) return;
    const revisions = nativeControlTargetsByRequest.get(requestId);
    const fallbackTargets = revisions?.get(revision+1);
    const replay = {...context.active,nativeRevision:revision,nativeSentRevision:revision};
    let tree,media=null;
    try {
      media=message.action==="refresh_media"
        ? await interactionImageEvidence(replay,context) : [];
      const latest=globalThis.__CHAT2API_NATIVE_DOM_EVIDENCE_V1__?.replyRoots?.(context.active);
      if(media!==null && Array.isArray(latest?.roots) && latest.roots.length===context.roots.length &&
          latest.roots.every((root,index)=>root===context.roots[index] && root.isConnected) &&
          nativeControlLatestRevision.get(requestId)===revision+1 &&
          nativeControlCaptureContexts.get(requestId)===context) tree=snapshot(replay);
    } catch (_) {}
    if (!tree || tree.revision!==revision+1 || media===null ||
        replay.nativeGraphicsUnsupported ||
        new TextEncoder().encode(JSON.stringify(tree)).length>6*1024*1024) {
      if (fallbackTargets) revisions?.set(revision+1,fallbackTargets);
      nativeControlLatestRevision.set(requestId,revision+1);
      nativeControlCaptureContexts.set(requestId,{...context,revision:revision+1});
      return;
    }
    response.snapshot=tree;
    if(media.length)response.media=media;
    response.recapture_status="verified";
    trimInteractionMediaCache(String(message.action_id));
  }

  async function refreshCanvasSnapshot(message) {
    const requestId=String(message.request_id || ""), revision=Number(message.revision);
    const actionId=String(message.action_id || "");
    if (!/^req_[A-Za-z0-9_-]{8,120}$/.test(requestId) ||
        !Number.isInteger(revision) || revision<1 || revision>=1000000 ||
        !/^[a-f0-9]{32}$/.test(actionId) ||
        message.interaction_id!=="native_refresh" || !["refresh_canvas","refresh_media","refresh_controls"].includes(message.action) || message.value!==null)
      return {ok:false,error:"invalid-native-refresh"};
    const previous=nativeControlAppliedActions.get(actionId);
    if (previous) return previous.requestId===requestId && previous.revision===revision &&
      previous.action===message.action ? {...previous.response,duplicate:true} :
      {ok:false,error:"native-interaction-action-id-reused"};
    const context=nativeControlCaptureContexts.get(requestId);
    const hasRequestedScope=message.action==="refresh_controls"?context?.controlCount:
      message.action==="refresh_media"?(context?.canvasRasters || context?.imageCount):context?.canvasRasters;
    if (!hasRequestedScope || context.revision!==revision ||
        nativeControlLatestRevision.get(requestId)!==revision)
      return {ok:false,error:"canvas-refresh-context-unavailable"};
    const sameRoots=()=>{
      const region=globalThis.__CHAT2API_NATIVE_DOM_EVIDENCE_V1__?.replyRoots?.(context.active);
      return Array.isArray(region?.roots) && region.roots.length===context.roots.length &&
        region.roots.every((root,index)=>root===context.roots[index] && root.isConnected);
    };
    if (!sameRoots()) return {ok:false,error:"native-interaction-reply-scope-changed"};
    const oldTargets=nativeControlTargetsByRequest.get(requestId);
    const before=new Map(oldTargets || []);
    const replay={...context.active,nativeRevision:revision,nativeSentRevision:revision};
    const restore=()=>{
      nativeControlTargetsByRequest.set(requestId,before);
      nativeControlLatestRevision.set(requestId,revision);
      nativeControlCaptureContexts.set(requestId,context);
    };
    let tree=null,media=null;
    for(let attempt=0;attempt<3;attempt++){
      if (!sameRoots()) return {ok:false,error:"native-interaction-reply-scope-changed"};
      try {
        media=await interactionImageEvidence(replay,context);
        if(!sameRoots() || nativeControlLatestRevision.get(requestId)!==revision ||
            nativeControlCaptureContexts.get(requestId)!==context)
          return {ok:false,error:"native-refresh-superseded"};
        tree=media!==null?snapshot(replay):null;
      } catch (_) {}
      if (tree && !replay.nativeGraphicsUnsupported) break;
      restore();
      // A failed original-image fetch can already take 6.5 seconds. Do not
      // restart that I/O three times and occupy the Worker dispatch queue.
      if (media===null) return {ok:false,error:"native-refresh-media-unavailable"};
      await new Promise(resolve=>setTimeout(resolve,40));
      if (nativeControlLatestRevision.get(requestId)!==revision ||
          nativeControlCaptureContexts.get(requestId)!==context)
        return {ok:false,error:"native-refresh-superseded"};
    }
    const next=nativeControlCaptureContexts.get(requestId);
    const hasLiveCanvasSurface=node=>Boolean(node && typeof node==="object" &&
      (node.tag==="canvas_surface" || (Array.isArray(node.children) && node.children.some(hasLiveCanvasSurface))));
    if (!tree || tree.revision!==revision+1 || replay.nativeGraphicsUnsupported ||
        (message.action==="refresh_canvas" && hasLiveCanvasSurface(tree.root)) ||
        (!next && !(message.action==="refresh_controls" && context.canvasRasters===0)) ||
        (next?.canvasRasters || 0)!==context.canvasRasters || media===null ||
        new TextEncoder().encode(JSON.stringify(tree)).length>6*1024*1024) {
      restore();
      return {ok:false,error:"canvas-refresh-pixels-unavailable"};
    }
    // Interaction IDs are revision-local, so ignore only their revision
    // prefix when deciding whether an unchanged frame needs a new commit.
    const stable=root=>JSON.stringify(root,(key,value)=>
      key==="interaction_id" && typeof value==="string" ? value.replace(/^nc_\d+_/,"nc_") : value);
    let response;
    if(stable(tree.root)===stable(context.root)){
      restore();
      response={ok:true,revision,recapture_status:"unchanged"};
    }else response={ok:true,revision:revision+1,recapture_status:"verified",snapshot:tree,
      ...(media.length?{media}:{})};
    nativeControlAppliedActions.set(actionId,{requestId,revision,action:message.action,response});
    trimInteractionMediaCache(actionId);
    while(nativeControlAppliedActions.size>64)
      nativeControlAppliedActions.delete(nativeControlAppliedActions.keys().next().value);
    return response;
  }

  // Continuous dynamic Canvas delivery uses WebCodecs (VP8) rather than
  // repeated PNG screenshots. Encoders run only on the original verified
  // reply canvases and send bounded, acknowledged batches to the Worker socket.
  const nativeVideoStreams = new Map();
  const nativeVideoStartingStreams = new Map();
  const nativeVideoCancelledStarts = new Set();
  const MAX_NATIVE_VIDEO_STREAMS = 2;
  const MAX_NATIVE_VIDEO_CHANNELS = 4;
  function nativeVideoRootsValid(context,requestId,revision,canvas){
    const region=globalThis.__CHAT2API_NATIVE_DOM_EVIDENCE_V1__?.replyRoots?.(context.active);
    return nativeControlCaptureContexts.get(requestId)===context &&
      nativeControlLatestRevision.get(requestId)===revision && canvas?.isConnected &&
      Array.isArray(region?.roots) && region.roots.length===context.roots.length &&
      region.roots.every((root,index)=>root===context.roots[index] && root.isConnected) &&
      context.roots.some(root=>root===canvas || root.contains?.(canvas));
  }
  function nativeVideoFrameSampleHash(state){
    try{
      state.probeContext.drawImage(state.output,0,0,96,54);
      const pixels=state.probeContext.getImageData(0,0,96,54).data;
      let hash=2166136261;
      for(let i=0;i<pixels.length;i++)hash=Math.imul(hash^pixels[i],16777619);
      return hash>>>0;
    }catch(_){return null;}
  }
  function nativeVideoBase64(bytes){
    let binary="";
    for(let offset=0;offset<bytes.length;offset+=0x8000)
      binary+=String.fromCharCode(...bytes.subarray(offset,offset+0x8000));
    return btoa(binary);
  }
  function takeNativeVideoBatch(state){
    const frames=[];
    let encodedBytes=0;
    while(state.pending.length && frames.length<6){
      const next=state.pending[0];
      if(!next || typeof next.data!=="string" || next.data.length>699052){
        state.pending.length=0;state.waitingKeyframe=true;state.forceKeyframe=true;
        return frames;
      }
      if(frames.length && encodedBytes+next.data.length>1400*1024)break;
      frames.push(state.pending.shift());
      encodedBytes+=next.data.length;
    }
    return frames;
  }
  async function flushNativeVideoBatch(state){
    if(state.flushInFlight || !state.pending.length || state.stopping && state.stopped)return;
    if(state.waitingKeyframe){
      const key=state.pending.findIndex(frame=>frame.keyframe);
      if(key<0){state.pending.length=0;return;}
      state.pending.splice(0,key);
      state.waitingKeyframe=false;
    }
    const frames=takeNativeVideoBatch(state);
    if(!frames.length)return;
    if(!frames[0].keyframe && state.lastAckSequence<0){
      state.waitingKeyframe=true;state.forceKeyframe=true;return;
    }
    state.flushInFlight=true;
    try{
      const result=await chrome.runtime.sendMessage({type:"chat2api.native.video.batch",event:{
        type:"chat.native.video.chunk",request_id:state.requestId,stream_id:state.streamId,
        revision:state.revision,codec:state.codec||"vp8",canvas_index:state.index,width:state.width,
        height:state.height,batch_id:crypto.randomUUID().replace(/-/g,""),frames,
      }});
      if(result?.ok===true){
        state.lastAckSequence=Number.isInteger(result.last_sequence)?result.last_sequence:frames[frames.length-1].sequence;
        state.successBatches++;
        const now=performance.now();
        if(now-state.lastAdaptAt>=5000 && state.currentFps<state.fps){state.currentFps=Math.min(state.fps,state.currentFps+2);state.lastAdaptAt=now;}
      }else{
        const terminalErrors=new Set(["stream-owner-or-socket-mismatch","request-or-socket-not-active",
          "invalid-video-envelope","invalid-video-batch","invalid-video-frame","invalid-video-frame-metadata",
          "invalid-video-frame-base64","video-frame-size-limit","video-batch-size-limit","video-channel-mismatch"]);
        if(terminalErrors.has(result?.error)){state.failed=true;void stopNativeVideoStream(state.streamId);return;}
        state.currentFps=Math.max(5,state.currentFps-5);state.lastAdaptAt=performance.now();
        state.waitingKeyframe=true;state.forceKeyframe=true;state.pending.length=0;
      }
    }catch(_){
      state.currentFps=Math.max(5,state.currentFps-5);state.lastAdaptAt=performance.now();
      state.waitingKeyframe=true;state.forceKeyframe=true;state.pending.length=0;
    }finally{state.flushInFlight=false;}
  }
  function scheduleNativeVideoFlush(state){
    if(state.flushTimer!==null || state.stopped || state.stopping)return;
    state.flushTimer=setTimeout(async()=>{
      state.flushTimer=null;
      await flushNativeVideoBatch(state);
      if(!state.stopped && !state.stopping)scheduleNativeVideoFlush(state);
    },100);
  }
  function encodeNativeVideoSourceFrame(state,sourceFrame,now){
    if(state.stopped || state.failed || state.contextLost)return;
    if(state.codec==="jpeg"){
      if(now-state.lastCapture<1000/state.currentFps)return;
      state.lastCapture=now;
      state.outputContext.clearRect(0,0,state.width,state.height);
      state.outputContext.drawImage(sourceFrame,0,0,state.width,state.height);
      let data="";
      for(const quality of [0.72,0.50,0.30]){
        const uri=state.output.toDataURL("image/jpeg",quality);
        if(!uri.startsWith("data:image/jpeg;base64,"))return;
        data=uri.slice(23);
        if(data.length<=699052)break;
      }
      if(!data || data.length>699052 || (!state.forceKeyframe && data===state.lastJpeg))return;
      state.lastJpeg=data;state.forceKeyframe=false;state.waitingKeyframe=false;
      const timestamp=Math.max(state.lastTimestamp+1,Math.round((now-state.startedAt)*1000));
      state.lastTimestamp=timestamp;
      state.pending=[{sequence:state.sequence++,timestamp_us:timestamp,keyframe:true,data}];
      return;
    }
    if(state.pendingBitrate && state.encoder.encodeQueueSize===0){
      try{
        state.encoderConfig={...state.encoderConfig,bitrate:state.pendingBitrate,framerate:state.currentFps};
        state.encoder.configure(state.encoderConfig);
        state.bitrate=state.pendingBitrate;state.pendingBitrate=0;
        state.forceKeyframe=true;state.waitingKeyframe=true;
      }catch(_){state.failed=true;void stopNativeVideoStream(state.streamId);return;}
    }
    const interval=1000/state.currentFps;
    if(now-state.lastCapture<interval)return;
    state.lastCapture=now;
    if(state.encoder.encodeQueueSize>=3){
      state.currentFps=Math.max(5,state.currentFps-5);
      state.lastAdaptAt=now;state.forceKeyframe=true;
      return;
    }
    state.outputContext.clearRect(0,0,state.width,state.height);
    state.outputContext.drawImage(sourceFrame,0,0,state.width,state.height);
    const sampleHash=nativeVideoFrameSampleHash(state);
    const duplicate=sampleHash!==null && sampleHash===state.lastSampleHash;
    if(sampleHash!==null)state.lastSampleHash=sampleHash;
    if(duplicate && !state.forceKeyframe && now-state.lastKeyframeAt<1000)return;
    let timestamp=Math.round((now-state.startedAt)*1000);
    const sourceTimestamp=Number(sourceFrame?.timestamp);
    if(Number.isSafeInteger(sourceTimestamp) && sourceTimestamp>=0){
      if(!Number.isSafeInteger(state.captureTimestampOrigin) || sourceTimestamp<state.captureTimestampOrigin){
        state.captureTimestampOrigin=sourceTimestamp;
        state.captureMonotonicOrigin=now;
      }
      const sourceDelta=sourceTimestamp-state.captureTimestampOrigin;
      if(sourceDelta>=0 && Number.isFinite(state.captureMonotonicOrigin))
        timestamp=Math.round((state.captureMonotonicOrigin-state.startedAt)*1000)+sourceDelta;
    }
    timestamp=Math.max(state.lastTimestamp+1,timestamp);
    const keyFrame=state.forceKeyframe || state.sequence===0 || now-state.lastKeyframeAt>=1000;
    let frame=null;
    try{
      frame=new VideoFrame(state.output,{timestamp,duration:Math.round(1000000/state.currentFps)});
      state.encoder.encode(frame,{keyFrame});
    }catch(_){
      state.failed=true;state.waitingKeyframe=true;state.pending.length=0;
      void stopNativeVideoStream(state.streamId);
      return;
    }finally{
      try{frame?.close();}catch(_){}
    }
    state.lastTimestamp=timestamp;
    if(keyFrame){state.lastKeyframeAt=now;state.forceKeyframe=false;}
  }

  function bindNativeVideoContextListeners(state){
    const source=state?.source;
    if(typeof source?.addEventListener!=="function")return false;
    state.webglContextLostHandler=event=>{
      // Prevent the default WebGL loss action so the browser is allowed
      // to restore this context when the page recreates its resources.
      try{event?.preventDefault?.();}catch(_){}
      state.contextLost=true;
      state.pending.length=0;
      state.waitingKeyframe=true;
      state.forceKeyframe=true;
      state.lastSampleHash=null;
    };
    state.webglContextRestoredHandler=()=>{
      state.contextLost=false;
      state.lastCapture=0;
      state.lastSampleHash=null;
      state.waitingKeyframe=true;
      state.forceKeyframe=true;
      state.lastKeyframeAt=-Infinity;
    };
    source.addEventListener("webglcontextlost",state.webglContextLostHandler,false);
    source.addEventListener("webglcontextrestored",state.webglContextRestoredHandler,false);
    return true;
  }

  function removeNativeVideoContextListeners(state){
    if(!state?.source)return;
    try{
      if(state.webglContextLostHandler)
        state.source.removeEventListener("webglcontextlost",state.webglContextLostHandler,false);
    }catch(_){}
    try{
      if(state.webglContextRestoredHandler)
        state.source.removeEventListener("webglcontextrestored",state.webglContextRestoredHandler,false);
    }catch(_){}
    state.webglContextLostHandler=null;
    state.webglContextRestoredHandler=null;
  }

  async function consumeNativeVideoTrack(state,stream){
    while(!state.stopped && !stream.stopped){
      let result;
      try{result=await state.frameReader.read();}
      catch(_){
        if(!state.stopped && !stream.stopped){state.failed=true;void stopNativeVideoStream(stream.streamId);}
        break;
      }
      if(result.done){
        if(!state.stopped && !stream.stopped)void stopNativeVideoStream(stream.streamId);
        break;
      }
      const sourceFrame=result.value;
      try{
        // The original ChatGPT Worker tab is normally backgrounded while the
        // user views Web Chat. Visibility alone must not terminate its stream.
        if(!nativeVideoRootsValid(state.context,state.requestId,state.revision,state.source)){
          void stopNativeVideoStream(stream.streamId);
          break;
        }
        encodeNativeVideoSourceFrame(state,sourceFrame,performance.now());
      }catch(_){
        state.forceKeyframe=true;state.waitingKeyframe=true;
      }finally{
        try{sourceFrame?.close?.();}catch(_){}
      }
    }
  }

  function nativeVideoFrameSource(state,now){
    if(!state?.video)return state?.source || null;
    if(state.video.readyState>=2)return state.video;
    const started=Number(state.videoStartedAt);
    const playFailed=state.videoPlayFailed===true;
    if(!playFailed && Number.isFinite(started) && now-started<1500)return null;
    const video=state.video;
    state.video=null;
    state.videoStartedAt=null;
    state.videoPlayFailed=false;
    try{video.pause?.();}catch(_){}
    try{video.srcObject=null;}catch(_){}
    for(const track of state.captureStream?.getTracks?.()||[]){
      try{track.stop();}catch(_){}
    }
    state.captureStream=null;
    state.captureTrack=null;
    return state.source || null;
  }

  async function startNativeVideoStream(message,workerReceivedAtMs){
    const requestId=String(message.request_id||""),streamId=String(message.stream_id||"");
    const revision=Number(message.revision),fps=Number(message.fps);
    if(!/^req_[A-Za-z0-9_-]{8,120}$/.test(requestId) || !/^[a-f0-9]{32}$/.test(streamId) ||
        !Number.isInteger(revision) || revision<1 || !Number.isInteger(fps) || fps<5 || fps>30 || !["vp8","jpeg"].includes(message.codec) || (message.codec==="jpeg" && fps!==5) ||
        !Array.isArray(message.canvases) || !message.canvases.length || message.canvases.length>4 ||
        (message.codec==="vp8" && (typeof VideoEncoder!=="function" || typeof VideoFrame!=="function")) )
      return {ok:false,error:"webcodecs-video-encoder-unavailable"};
    const context=nativeControlCaptureContexts.get(requestId);
    if(!context || context.revision!==revision || nativeControlLatestRevision.get(requestId)!==revision ||
        !Array.isArray(context.canvasElements))return {ok:false,error:"native-video-capture-context-unavailable"};
    if(nativeVideoStreams.has(streamId))await stopNativeVideoStream(streamId);
    if(nativeVideoStartingStreams.has(streamId))
      return {ok:false,error:"native-video-start-in-progress"};
    const reservedChannels=[...nativeVideoStreams.values()].reduce((sum,item)=>sum+item.channels.length,0)+
      [...nativeVideoStartingStreams.values()].reduce((sum,item)=>sum+item.channelCount,0);
    if(nativeVideoStreams.size+nativeVideoStartingStreams.size>=MAX_NATIVE_VIDEO_STREAMS ||
        reservedChannels+message.canvases.length>MAX_NATIVE_VIDEO_CHANNELS)
      return {ok:false,error:"native-video-stream-capacity"};
    nativeVideoStartingStreams.set(streamId,{
      workerReceivedAtMs:Number.isFinite(workerReceivedAtMs)?workerReceivedAtMs:Date.now(),
      channelCount:message.canvases.length,
    });
    const startedAt=performance.now();
    const startedWallAt=Number.isFinite(performance.timeOrigin)?performance.timeOrigin+startedAt:Date.now();
    const stream={streamId,requestId,revision,context,channels:[],stopped:false,
      startedAt,startedWallAt,workerReceivedAtMs,heartbeatTimer:null};
    let totalPixels=0;
    try{
      for(const target of message.canvases){
        const index=target?.index,width=target?.width,height=target?.height;
        const source=context.canvasElements[index];
        if(!Number.isInteger(index) || index<0 || index>=context.canvasElements.length ||
            !Number.isInteger(width) || !Number.isInteger(height) || width<2 || height<2 ||
            width>4096 || height>2160 || width*height>12*1024*1024 ||
            !nativeVideoRootsValid(context,requestId,revision,source))
          throw new Error("native-video-canvas-scope-invalid");
        totalPixels+=width*height;
        if(totalPixels>12*1024*1024)throw new Error("native-video-pixel-budget-exceeded");
        const config={codec:"vp8",width,height,bitrate:Math.min(8000000,Math.max(300000,width*height*1.2)),
          framerate:fps,latencyMode:"realtime"};
        const jpeg=message.codec==="jpeg";
        if(jpeg && (width>1280 || height>720 || totalPixels>2*1024*1024))throw new Error("jpeg-pixel-budget-exceeded");
        const support=jpeg?{config}:await VideoEncoder.isConfigSupported(config);
        if(!support?.supported && !jpeg)throw new Error("vp8-encoder-config-unsupported");
        const output=document.createElement("canvas");
        output.width=width;output.height=height;
        const state={streamId,requestId,revision,context,index,width,height,source,output,outputContext:null,codec:message.codec,lastJpeg:null,video:null,
          fps,currentFps:fps,successBatches:0,lastAdaptAt:performance.now(),
          encoder:null,pending:[],sequence:0,lastAckSequence:-1,lastTimestamp:-1,
          encoderConfig:support.config||config,bitrate:(support.config||config).bitrate,
          pendingBitrate:0,oversizedFrames:0,
          probe:null,probeContext:null,lastSampleHash:null,
          lastCapture:0,lastKeyframeAt:-Infinity,startedAt:stream.startedAt,
          captureTimestampOrigin:null,captureMonotonicOrigin:null,
          forceKeyframe:true,waitingKeyframe:true,flushInFlight:false,flushTimer:null,
          captureStream:null,captureTrack:null,frameReader:null,frameReadTask:null,
          contextLost:false,webglContextLostHandler:null,webglContextRestoredHandler:null,
          videoStartedAt:null,videoPlayFailed:false,
          raf:0,stopping:false,stopped:false};
        stream.channels.push(state);
        bindNativeVideoContextListeners(state);
        state.outputContext=output.getContext("2d",{alpha:false,desynchronized:true});
        if(!state.outputContext)throw new Error("native-video-frame-surface-unavailable");
        const probe=document.createElement("canvas");
        state.probe=probe;probe.width=96;probe.height=54;
        state.probeContext=probe.getContext("2d",{alpha:false,willReadFrequently:true});
        if(!state.probeContext)throw new Error("native-video-probe-surface-unavailable");
        if(!jpeg){state.encoder=new VideoEncoder({
          output(chunk){
            if(state.stopped)return;
            if(chunk.byteLength>512*1024){
              state.oversizedFrames++;state.waitingKeyframe=true;state.forceKeyframe=true;
              state.pending.length=0;
              state.currentFps=Math.max(5,state.currentFps-5);state.lastAdaptAt=performance.now();
              const nextBitrate=Math.max(200000,Math.floor((state.pendingBitrate||state.bitrate)*0.75));
              if(nextBitrate>=state.bitrate){state.failed=true;void stopNativeVideoStream(streamId);return;}
              state.pendingBitrate=nextBitrate;
              return;
            }
            const bytes=new Uint8Array(chunk.byteLength);chunk.copyTo(bytes);
            const keyframe=chunk.type==="key";
            if(state.waitingKeyframe && !keyframe)return;
            if(keyframe)state.waitingKeyframe=false;
            state.pending.push({sequence:state.sequence++,timestamp_us:chunk.timestamp,
              keyframe,data:nativeVideoBase64(bytes)});
            if(state.pending.length>12){
              const lastKey=state.pending.map(frame=>frame.keyframe).lastIndexOf(true);
              if(lastKey>=0)state.pending.splice(0,lastKey);
              else state.pending.length=0;
              state.waitingKeyframe=true;state.forceKeyframe=true;
            }
            if(state.pending.length>=6)void flushNativeVideoBatch(state);
          },
          error(){
            state.failed=true;state.waitingKeyframe=true;state.forceKeyframe=true;
            state.pending.length=0;
            void stopNativeVideoStream(streamId);
          },
        });
        state.encoder.configure(state.encoderConfig);}
        if(typeof source.captureStream==="function" && (jpeg || typeof MediaStreamTrackProcessor==="function")){
          let capture=null;
          try{
            capture=source.captureStream(fps);
            const track=capture?.getVideoTracks?.()[0];
            if(track){
              state.captureStream=capture;
              state.captureTrack=track;
              if(typeof MediaStreamTrackProcessor==="function"){
                const processor=new MediaStreamTrackProcessor({track});
                state.frameReader=processor.readable.getReader();
              }else if(jpeg){
                const video=document.createElement("video");
                state.video=video;state.videoStartedAt=performance.now();
                video.muted=true;video.playsInline=true;video.srcObject=capture;
                // Do not block the start ACK waiting for the first painted frame.
                // If autoplay is rejected or no frame arrives, the rAF path
                // falls back to the verified source Canvas and releases this track.
                video.play().catch(()=>{state.videoPlayFailed=true;});
              }
            }else{
              for(const item of capture?.getTracks?.()||[])try{item.stop();}catch(_){}
            }
          }catch(error){
            for(const item of capture?.getTracks?.()||[])try{item.stop();}catch(_){}
            if(error?.name==="SecurityError" || jpeg)throw error;
            // Browsers without the track processor use the bounded rAF fallback.
          }
        }
      }
    }catch(error){
      nativeVideoStartingStreams.delete(streamId);
      nativeVideoCancelledStarts.delete(streamId);
      for(const channel of stream.channels){
        removeNativeVideoContextListeners(channel);
        try{await channel.frameReader?.cancel();}catch(_){}
        for(const track of channel.captureStream?.getTracks?.()||[])try{track.stop();}catch(_){}
        try{if(channel.video){channel.video.pause();channel.video.srcObject=null;}}catch(_){}
        try{channel.encoder?.close();}catch(_){}
        for(const surface of [channel.output,channel.probe]){
          try{if(surface){surface.width=0;surface.height=0;}}catch(_){}
        }
        channel.pending.length=0;
      }
      return {ok:false,error:String(error?.message||error).slice(0,120)};
    }
    if(nativeVideoCancelledStarts.delete(streamId) || !nativeVideoStartingStreams.has(streamId)){
      nativeVideoStartingStreams.delete(streamId);
      for(const channel of stream.channels){
        removeNativeVideoContextListeners(channel);
        try{await channel.frameReader?.cancel();}catch(_){}
        for(const track of channel.captureStream?.getTracks?.()||[])try{track.stop();}catch(_){}
        try{if(channel.video){channel.video.pause();channel.video.srcObject=null;}}catch(_){}
        try{channel.encoder?.close();}catch(_){}
        for(const surface of [channel.output,channel.probe]){
          try{if(surface){surface.width=0;surface.height=0;}}catch(_){}
        }
        channel.pending.length=0;
      }
      return {ok:false,error:"native-video-start-cancelled"};
    }
    nativeVideoStartingStreams.delete(streamId);
    nativeVideoStreams.set(streamId,stream);
    stream.heartbeatTimer=setInterval(()=>{
      if(stream.stopped)return;
      try{
        const pending=chrome.runtime.sendMessage({type:"chat2api.native.video.heartbeat",event:{
          type:"chat.native.video.heartbeat",request_id:requestId,stream_id:streamId,revision,
          heartbeat_id:crypto.randomUUID().replace(/-/g,""),
        }});
        pending?.then?.(result=>{
          if(result?.rejected===true && !stream.stopped)void stopNativeVideoStream(streamId);
        }).catch(()=>{});
      }catch(_){}
    },5000);
    for(const state of stream.channels){
      const tick=now=>{
        if(state.stopped || stream.stopped)return;
        // Do not stop just because the Worker tab is backgrounded; Chrome may
        // throttle fallback rAF, while the captureStream track can keep flowing.
        if(!nativeVideoRootsValid(context,requestId,revision,state.source)){
          void stopNativeVideoStream(streamId);return;
        }
        try{const frameSource=nativeVideoFrameSource(state,now);
           if(frameSource)encodeNativeVideoSourceFrame(state,frameSource,now);}
        catch(_){state.forceKeyframe=true;state.waitingKeyframe=true;}
        state.raf=requestAnimationFrame(tick);
      };
      if(state.frameReader)state.frameReadTask=consumeNativeVideoTrack(state,stream);
      else state.raf=requestAnimationFrame(tick);
      scheduleNativeVideoFlush(state);
    }
    return {ok:true,stream_id:streamId,codec:message.codec,fps,channels:stream.channels.length,
      worker_received_at_ms:stream.workerReceivedAtMs,worker_wall_start_ms:stream.startedWallAt,
      worker_monotonic_start_ms:stream.startedAt};
  }
  async function stopNativeVideoStream(streamId){
    const stream=nativeVideoStreams.get(streamId);
    if(!stream){
      if(nativeVideoStartingStreams.has(streamId))nativeVideoCancelledStarts.add(streamId);
      return {ok:true};
    }
    nativeVideoStreams.delete(streamId);stream.stopped=true;
    if(stream.heartbeatTimer!==null){clearInterval(stream.heartbeatTimer);stream.heartbeatTimer=null;}
    for(const state of stream.channels){
      state.stopping=true;
      removeNativeVideoContextListeners(state);
      if(state.raf)cancelAnimationFrame(state.raf);
      if(state.flushTimer!==null){clearTimeout(state.flushTimer);state.flushTimer=null;}
      try{await state.frameReader?.cancel();}catch(_){}
      for(const track of state.captureStream?.getTracks?.()||[])try{track.stop();}catch(_){}
      try{if(state.video){state.video.pause();state.video.srcObject=null;}}catch(_){}
      if(state.frameReadTask){
        try{await Promise.race([state.frameReadTask,new Promise(resolve=>setTimeout(resolve,250))]);}catch(_){}
      }
      if(!state.failed && state.encoder){
        try{await Promise.race([state.encoder.flush(),new Promise(resolve=>setTimeout(resolve,700))]);}catch(_){}
        await flushNativeVideoBatch(state);
      }
      state.stopped=true;
      try{state.encoder?.close();}catch(_){}
      state.lastJpeg=null;
      state.output.width=0;state.output.height=0;
      state.probe.width=0;state.probe.height=0;
      state.pending.length=0;
    }
    return {ok:true};
  }
  function controlNativeVideoStream(message,workerReceivedAtMs){
    const streamId=String(message.stream_id||"");
    if(message.action==="keyframe"){
      const stream=nativeVideoStreams.get(streamId);
      const state=stream?.channels.find(channel=>channel.index===message.canvas_index);
      if(!state)return {ok:false,error:"native-video-channel-unavailable"};
      state.waitingKeyframe=true;state.forceKeyframe=true;state.pending.length=0;
      return {ok:true};
    }
    if(message.action==="stop")return stopNativeVideoStream(streamId);
    if(message.action==="start")return startNativeVideoStream(message,workerReceivedAtMs);
    return {ok:false,error:"unknown-native-video-action"};
  }
  async function stopNativeVideoStreamsBefore(cutoffWallMs){
    const cutoff=Number(cutoffWallMs);
    if(!Number.isFinite(cutoff) || cutoff<0)return {ok:false,stopped:0};
    const activeIds=[...nativeVideoStreams.values()]
      .filter(stream=>Number(stream.workerReceivedAtMs ?? stream.startedWallAt)<=cutoff)
      .map(stream=>stream.streamId);
    const startingIds=[...nativeVideoStartingStreams.entries()]
      .filter(([,row])=>Number(row.workerReceivedAtMs)<=cutoff)
      .map(([id])=>id);
    const ids=[...new Set([...activeIds,...startingIds])];
    await Promise.all(ids.map(id=>stopNativeVideoStream(id)));
    return {ok:true,stopped:ids.length};
  }
  if(typeof window!=="undefined")window.addEventListener("pagehide",()=>{
    for(const streamId of new Set([...nativeVideoStreams.keys(),...nativeVideoStartingStreams.keys()]))
      void stopNativeVideoStream(streamId);
  });

  chrome.runtime.onMessage?.addListener?.((message, _sender, sendResponse) => {
    if(message?.type==="chat2api.native.video.stop-before"){
      Promise.resolve(stopNativeVideoStreamsBefore(message.cutoff_wall_ms)).then(sendResponse,()=>sendResponse({ok:false}));
      return true;
    }
    if(message?.type==="chat2api.native.video.stop-all"){
      Promise.all([...new Set([...nativeVideoStreams.keys(),...nativeVideoStartingStreams.keys()])]
        .map(id=>stopNativeVideoStream(id))).then(()=>sendResponse({ok:true}));
      return true;
    }
    if(message?.type==="chat2api.native.video.control"){
      const workerReceivedAtMs=Date.now();
      Promise.resolve(controlNativeVideoStream(message,workerReceivedAtMs)).then(sendResponse,()=>sendResponse({ok:false,error:"native-video-control-failed"}));
      return true;
    }
    if (message?.type !== "chat2api.native.interaction") return false;
    if (["refresh_canvas","refresh_media","refresh_controls"].includes(message.action)) {
      void refreshCanvasSnapshot(message).then(sendResponse,()=>sendResponse({ok:false,error:"canvas-refresh-failed"}));
      return true;
    }
    const requestId=String(message.request_id || "");
    const context=nativeControlCaptureContexts.get(requestId);
    if (context?.revision===Number(message.revision)) {
      const current=globalThis.__CHAT2API_NATIVE_DOM_EVIDENCE_V1__?.replyRoots?.(context.active);
      const binding=nativeControlTargetsByRequest.get(requestId)?.get(context.revision)
        ?.get(String(message.interaction_id || ""));
      const target=binding?.element;
      if (!Array.isArray(current?.roots) || current.roots.length!==context.roots.length ||
          current.roots.some((root,index)=>root!==context.roots[index] || !root.isConnected) ||
          !target) {
        sendResponse({ok:false,error:"native-interaction-reply-scope-changed"});
        return false;
      }
      // A portal is not a reply root. Permit only captured dialog controls,
      // while the original trigger still uniquely owns that exact open panel.
      const panel=["dialog-action","dialog-text"].includes(binding.kind) ? binding.group : null;
      const owner=panel && context.openPortalOwners?.get(panel);
      const inCapturedPortal=Boolean(owner && panel.contains?.(target) &&
        nativeDialogPortalOwnerForPanel(panel,current.roots)===owner &&
        owner.getAttribute?.("aria-expanded")==="true" &&
        nativeDialogPortalSafe(owner,panel,current.roots) && nativeDialogIsOpen(panel));
      if (!context.roots.some(root=>root===target || root.contains?.(target)) && !inCapturedPortal) {
        sendResponse({ok:false,error:"native-interaction-reply-scope-changed"});
        return false;
      }
    }
    const response=applyNativeInteraction(message);
    if (response.ok && !response.duplicate && context?.revision===Number(message.revision)) {
      response.recapture_status="unavailable";
      void recaptureAfterInteraction(message,response,context)
        .catch(()=>{}).finally(()=>sendResponse(response));
      return true;
    }
    sendResponse(response);
    return false;
  });

  globalThis[KEY] = Object.freeze({capture,snapshot});
})();
