/* v210: narrowly armed, same-tab ChatGPT native download byte observer.
 * No request/terminal authority. Never sends bytes to the Worker transport:
 * the isolated content script verifies signed formats before ordinary handoff.
 */
(() => {
  "use strict";
  const KEY = "__CHAT2API_NATIVE_FILE_MAIN_V210__";
  if (globalThis[KEY]) return;
  const KIND = "chat2api.native-file.v210";
  const MAX_BYTES = 12 * 1024 * 1024;
  // The page can prepare an Office Blob before the user clicks Download.
  // Retain at most eight recent, bounded Blobs in THIS physical tab. Their
  // bytes are exposed only after the separately verified request-scoped click
  // and exact filename/signature checks; no background harvesting occurs.
  const BLOB_TTL_MS = 10 * 60 * 1000;
  let armed = null;
  const blobs = new Map();
  function pruneBlobs() {
    const now = Date.now();
    for (const [url, item] of blobs) {
      if (now - item.createdAt > BLOB_TTL_MS) blobs.delete(url);
    }
    while (blobs.size > 8) blobs.delete(blobs.keys().next().value);
  }
  const nativeCreate = URL.createObjectURL;
  URL.createObjectURL = function(object) {
    const url = Reflect.apply(nativeCreate, this, arguments);
    if (object instanceof Blob && object.size > 0 && object.size <= MAX_BYTES) {
      blobs.set(String(url), {blob: object, createdAt: Date.now()});
      pruneBlobs();
      // Some ChatGPT Office download buttons call createObjectURL(Blob) and
      // the browser's save operation directly; no <a download> ever appears.
      // Observe only a Blob CREATED AFTER an exact verified reply button.
      // ChatGPT may save a generated workbook with a generic octet-stream MIME;
      // that is acceptable ONLY after proving the OOXML workbook structure.
      // Never accept MIME-less blobs or a generic ZIP relabeled as XLSX.
      const session = armed;
      const mime = String(object.type || "").toLowerCase().split(";",1)[0].trim();
      const expected = session ? mimeForName(session.filename) : "";
      const typed = Boolean(expected && mime === expected);
      const octetWorkbook = Boolean(session && mime === "application/octet-stream"
        && /\.xlsx$/i.test(session.filename));
      // JSON exports commonly create a text/plain;charset=utf-8 Blob and
      // invoke the browser save path without an anchor. Only a newly created
      // Blob after this verified .json click is eligible; parse the actual
      // bytes below. Do not relax the ordinary fetch/inline JSON observer.
      const genericJson = Boolean(session && /\.json$/i.test(session.filename)
        && ["text/plain","application/octet-stream"].includes(mime));
      if (session && !session.used && !session.inFlight
          && Date.now() < session.until && (typed || octetWorkbook || genericJson)) {
        session.inFlight = true;
        stage(session, "same-tab-typed-blob-created");
        void object.arrayBuffer().then(raw => {
          if (session !== armed || session.used || Date.now() >= session.until) return;
          const bytes = new Uint8Array(raw);
          if (!validBytes(bytes, session.filename)
              || (octetWorkbook && !hasWorkbookZipEntries(bytes))) {
            stage(session, octetWorkbook ? "new-blob-workbook-structure-invalid"
              : "new-blob-signature-invalid"); return;
          }
          if (octetWorkbook) stage(session, "same-tab-workbook-octet-verified");
          session.used = true;
          window.postMessage({kind: KIND, direction: "captured",
            nonce: session.nonce, filename: session.filename,
            bytes: bytes.length, base64: encoded(bytes)}, location.origin);
        }).catch(() => { stage(session, "new-blob-read-failed"); })
          .finally(() => { session.inFlight = false; });
      }
    }
    return url;
  };
  const nativeRevoke = URL.revokeObjectURL;
  URL.revokeObjectURL = function(url) {
    const result = Reflect.apply(nativeRevoke, this, arguments);
    // Blob URLs may be revoked immediately after download. Keep only our
    // bounded, short-lived reference for a verified same-reply retry.
    pruneBlobs();
    return result;
  };
  // Diagnostics only: fixed stage codes, no URLs, response bytes or page text.
  // Page-side observation never decides a request terminal.
  function stage(session, code) {
    if (session && session === armed && !session.used)
      window.postMessage({kind: KIND, direction: "probe", nonce: session.nonce,
        stage: code}, location.origin);
  }
  const encoded = bytes => {
    let result = "";
    for (let at = 0; at < bytes.length; at += 16384)
      result += String.fromCharCode(...bytes.subarray(at, at + 16384));
    return btoa(result);
  };
  const validName = text => /^[^\/\\\r\n]{1,140}\.(?:xlsx|pptx|docx|zip|json|pdf|csv|txt|md|py|js|ts|html|png|jpg|jpeg|webp|gif|mp3|wav|m4a|ogg|opus|flac|mp4|webm)$/i.test(text);
  const mimeForName = filename => ({
    xlsx:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    pptx:"application/vnd.openxmlformats-officedocument.presentationml.presentation",
    docx:"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    zip:"application/zip",
    png:"image/png",jpg:"image/jpeg",jpeg:"image/jpeg",webp:"image/webp",gif:"image/gif",
    pdf:"application/pdf",
    json:"application/json",
    py:"text/x-python",js:"text/javascript",
    ts:"application/typescript",html:"text/html",
    mp3:"audio/mpeg",wav:"audio/wav",m4a:"audio/mp4",ogg:"audio/ogg",
    opus:"audio/ogg",flac:"audio/flac",mp4:"video/mp4",webm:"video/webm",
  })[String(filename || "").split(".").pop().toLowerCase()] || "";
  // OOXML filenames are uncompressed in ZIP local headers. Use a bounded
  // structural check for ambiguous application/octet-stream after the click.
  // A generic PK signature alone would accept an arbitrary ZIP as a workbook.
  function hasWorkbookZipEntries(bytes) {
    const names = new Set();
    if (!bytes || bytes.length < 30 || bytes[0] !== 80 || bytes[1] !== 75) return false;
    for (let at = 0; at + 30 < bytes.length; at++) {
      if (bytes[at] !== 80 || bytes[at+1] !== 75
          || bytes[at+2] !== 3 || bytes[at+3] !== 4) continue;
      const nameLength = bytes[at+26] | (bytes[at+27] << 8);
      if (!nameLength || nameLength > 300 || at + 30 + nameLength > bytes.length) continue;
      const name = new TextDecoder("utf-8").decode(bytes.subarray(at+30,at+30+nameLength));
      if (name === "[Content_Types].xml" || name === "xl/workbook.xml") names.add(name);
      if (names.size === 2) return true;
    }
    return false;
  }
  // Never consume a one-shot verified file arm with an HTML preview or a
  // failed download: the real browser file may arrive on a later click.
  const validBytes = (bytes, filename) => {
    if (!bytes || bytes.length < 4 || bytes.length > MAX_BYTES) return false;
    const ext = String(filename || "").split(".").pop().toLowerCase();
    if (ext === "png") return bytes.length >= 8
      && [137,80,78,71,13,10,26,10].every((value,index)=>bytes[index]===value);
    if (ext === "jpg" || ext === "jpeg") return bytes.length >= 4
      && bytes[0]===255 && bytes[1]===216 && bytes[2]===255;
    if (ext === "webp") return bytes.length >= 12
      && String.fromCharCode(...bytes.slice(0,4)) === "RIFF"
      && String.fromCharCode(...bytes.slice(8,12)) === "WEBP";
    if (ext === "gif") {
      const signature=String.fromCharCode(...bytes.slice(0,6));
      return bytes.length >= 6 && (signature==="GIF87a" || signature==="GIF89a");
    }
    if (["xlsx","pptx","zip","docx"].includes(ext))
      return bytes[0] === 0x50 && bytes[1] === 0x4b && bytes[2] === 3 && bytes[3] === 4;
    if (ext === "json") {
      try { JSON.parse(new TextDecoder().decode(bytes)); return true; }
      catch (_) { return false; }
    }
    if (ext === "pdf") return bytes[0] === 37 && bytes[1] === 80 && bytes[2] === 68 && bytes[3] === 70;
    if (ext === "mp3") return (bytes[0] === 73 && bytes[1] === 68 && bytes[2] === 51)
      || (bytes[0] === 255 && (bytes[1] & 224) === 224);
    if (ext === "wav") return bytes.length >= 12
      && String.fromCharCode(...bytes.slice(0,4)) === "RIFF"
      && String.fromCharCode(...bytes.slice(8,12)) === "WAVE";
    if (ext === "m4a" || ext === "mp4") return bytes.length >= 12
      && String.fromCharCode(...bytes.slice(4,8)) === "ftyp";
    if (ext === "ogg") return String.fromCharCode(...bytes.slice(0,4)) === "OggS";
    if (ext === "opus") {
      const segments = bytes[26] || 0, packetOffset = 27 + segments;
      return String.fromCharCode(...bytes.slice(0,4)) === "OggS"
        && segments >= 1 && segments <= 64 && bytes.length >= packetOffset + 19
        && bytes[27] >= 19
        && String.fromCharCode(...bytes.slice(packetOffset,packetOffset+8)) === "OpusHead";
    }
    if (ext === "flac") return String.fromCharCode(...bytes.slice(0,4)) === "fLaC";
    if (ext === "webm") return bytes[0] === 0x1a && bytes[1] === 0x45
      && bytes[2] === 0xdf && bytes[3] === 0xa3;
    return !bytes.slice(0, Math.min(256,bytes.length)).includes(0);
  };
  const allowedSource = raw => {
    try {
      const url = new URL(raw, location.href);
      if (url.protocol === "blob:" && url.origin === location.origin) return true;
      return url.protocol === "https:" && !url.username && !url.password
        && (url.hostname === location.hostname
          || /\.(?:oaiusercontent\.com|oaistatic\.com|openai\.com|chatgpt\.com)$/i.test(url.hostname));
    } catch (_) { return false; }
  };
  async function observed(anchor) {
    const session = armed;
    if (!session || session.used || Date.now() >= session.until) return;
    const name = String(anchor?.download || session.filename || "").trim();
    const raw = String(anchor?.href || "");
    if (!validName(name)) { stage(session, "download-filename-invalid"); return; }
    // A page click can synchronously trigger unrelated attachment anchors.
    // They share this physical tab but NOT the requested file identity.
    // Do not consume the one-shot arm before the requested filename arrives.
    // Same-type aliases are only accepted in the fetch path when attachment
    // disposition, MIME, age and file signature independently corroborate it.
    if (name !== session.filename) {
      stage(session, "download-filename-mismatch");
      return;
    }
    if (!allowedSource(raw)) { stage(session, "download-url-not-trusted"); return; }
    pruneBlobs();
    const blob = blobs.get(raw)?.blob;
    // A finished reply may trigger a file link without an HTML download
    // attribute. Permit only a file-shaped, allowlisted URL while specifically
    // armed by one verified reply button; ordinary preview/navigation links
    // must never be read as binary file handoffs.
    const path = new URL(raw, location.href).pathname.toLowerCase();
    const fileEndpoint = /\.(?:xlsx|pptx|docx|zip|json|pdf|csv|txt|md|py|js|ts|html|png|jpg|jpeg|webp|gif|mp3|wav|m4a|ogg|opus|flac|mp4|webm)$/.test(path)
      || /\/(?:download|files?\/download)(?:\/|$)/.test(path);
    if (!blob && !anchor?.hasAttribute?.("download") && !fileEndpoint) {
      stage(session, "download-action-is-preview"); return;
    }
    stage(session, blob ? "same-tab-blob-found" : "trusted-download-fetch");
    if (session.inFlight) return;
    session.inFlight = true;
    try {
      let bytes;
      if (blob) {
        bytes = new Uint8Array(await blob.arrayBuffer());
      } else {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 6000);
        try {
          const url = new URL(raw);
          if (url.hostname === "chatgpt.com" && /^\/c\//.test(url.pathname)) return;
          const response = await fetch(raw, {
            method: "GET", redirect: "error", signal: controller.signal,
            credentials: url.origin === location.origin ? "include" : "omit",
          });
          if (!response.ok || Number(response.headers.get("content-length") || 0) > MAX_BYTES) return;
          const body = await response.blob();
          if (!body.size || body.size > MAX_BYTES) return;
          bytes = new Uint8Array(await body.arrayBuffer());
        } finally { clearTimeout(timer); }
      }
      if (!validBytes(bytes,name)) { stage(session, "download-signature-invalid"); return; }
      session.used = true;
      window.postMessage({
        kind: KIND, direction: "captured", nonce: session.nonce,
        filename: name, bytes: bytes.length, base64: encoded(bytes),
      }, location.origin);
    } catch (_) {
      stage(session, "download-read-failed");
      // Do not consume this one-shot arm on a failed preview.
    }
    finally { session.inFlight = false; }
  }
  // Some ChatGPT download controls use fetch() and a browser-owned save
  // operation rather than <a download>. Inspect only an armed, allowlisted
  // file response; never intercept normal conversation SSE or mutate it.
  const beforeFileFetch = globalThis.fetch;
  globalThis.fetch = function(...args) {
    const result = Reflect.apply(beforeFileFetch, this, args);
    const session = armed;
    if (session && !session.used && Date.now() < session.until) {
      void Promise.resolve(result).then(async response => {
        if (session !== armed || session.used || session.inFlight || !response?.ok) return;
        const raw = String(response.url || "");
        if (!allowedSource(raw)) return;
        const disposition = String(response.headers?.get?.("content-disposition") || "");
        const type = String(response.headers?.get?.("content-type") || "").toLowerCase();
        const ext = session.filename.split(".").pop().toLowerCase();
        const expectedMime = mimeForName(session.filename);
        const mimeMatches = (ext === "zip" && /application\/(?:zip|x-zip-compressed)/.test(type))
          || (ext === "xlsx" && type.includes("spreadsheetml.sheet"))
          || (ext === "pptx" && type.includes("presentationml.presentation"))
          || (ext === "json" && type.includes("application/json") && /attachment/i.test(disposition))
          || (["png","jpg","jpeg","webp","gif","mp3","wav","m4a","ogg","opus","flac","mp4","webm"].includes(ext)
              && type.split(";")[0].trim() === expectedMime && /attachment/i.test(disposition));
        const rawName = /filename\*\s*=\s*utf-8''([^;]+)/i.exec(disposition)?.[1]
          || /filename\s*=\s*"?([^";]+)"?/i.exec(disposition)?.[1] || "";
        let dispositionName = rawName.trim();
        try { dispositionName = decodeURIComponent(dispositionName); } catch (_) {}
        const exactName = dispositionName.toLowerCase() === session.filename.toLowerCase();
        const pathName = new URL(raw).pathname.toLowerCase().endsWith("/" + session.filename.toLowerCase());
        // ChatGPT can label a verified XLSX button with a friendly name,
        // but the download response uses a different generated filename.
        // Accept a SAME-TYPE alias only for a real attachment whose full MIME
        // agrees with the requested extension and whose bytes later pass the
        // strict file signature. Never accept another extension, inline JSON,
        // preview, old/unarmed fetch or untrusted source as an alias.
        const alias = Boolean(dispositionName && !exactName
          && validName(dispositionName)
          && dispositionName.split(".").pop().toLowerCase() === ext
          && /attachment/i.test(disposition) && mimeMatches
          && Date.now() - Number(session.armedAt || 0) <= 6000);
        if (dispositionName && !exactName && !alias) {
          stage(session, "fetch-filename-mismatch"); return;
        }
        if (alias) stage(session, "fetch-verified-same-type-alias");
        if (!exactName && !pathName && !mimeMatches) return;
        if (Number(response.headers.get("content-length") || 0) > MAX_BYTES) return;
        session.inFlight = true;
        try {
          // A clone's arrayBuffer() is unbounded if Content-Length is absent.
          // Read incrementally and enforce the SAME 6 MiB limit as Blob paths.
          const reader = response.clone().body?.getReader();
          if (!reader) return;
          const parts = [];
          let size = 0, nativeEof = false;
          try {
            for (;;) {
              const {done, value} = await reader.read();
              if (done) { nativeEof = true; break; }
              size += value.byteLength;
              if (size > MAX_BYTES) {
                stage(session, "fetch-size-exceeded");
                return;
              }
              parts.push(value);
            }
          } finally {
            // A Fetch Response.clone() reader is a tee of the page's
            // REAL download. If cancellation waits for the other native
            // branch to finish, waiting for cancellation can pin this observer
            // forever and prevent valid files from being emitted/retried.
            // Never cancel a reader after clean EOF. For overflow/read
            // failure cancel ONLY our clone, without awaiting the promise.
            if (!nativeEof) {
              try {
                const cancellation=reader.cancel?.();
                cancellation?.catch?.(()=>{});
              } catch (_) {}
            }
            try { reader.releaseLock?.(); } catch (_) {}
          }
          const bytes = new Uint8Array(size);
          let offset = 0;
          for (const part of parts) { bytes.set(part, offset); offset += part.byteLength; }
          if (session !== armed || session.used) return;
          if (!validBytes(bytes, session.filename)) {
            stage(session, "fetch-signature-invalid"); return;
          }
          session.used = true;
          window.postMessage({kind:KIND,direction:"captured",nonce:session.nonce,
            filename:session.filename,bytes:bytes.length,base64:encoded(bytes)},
            location.origin);
        } catch (_) { stage(session, "fetch-clone-read-failed"); /* read-only */ }
        finally { session.inFlight = false; }
      }).catch(() => {});
    }
    return result;
  };
    const nativeClick = HTMLAnchorElement.prototype.click;
  HTMLAnchorElement.prototype.click = function() {
    void observed(this);
    return Reflect.apply(nativeClick, this, arguments);
  };
  document.addEventListener("click", event => {
    const target = event.target;
    const anchor = target?.closest?.("a");
    if (anchor) void observed(anchor);
  }, true);
  window.addEventListener("message", event => {
    if (event.source !== window || event.origin !== location.origin) return;
    const data = event.data;
    if (data?.kind !== KIND || data.direction !== "arm"
        || typeof data.nonce !== "string" || !/^[a-z0-9-]{16,80}$/i.test(data.nonce)
        || !validName(String(data.filename || ""))) return;
    armed = {nonce:data.nonce, filename:data.filename, used:false,
      armedAt:Date.now(), until:Date.now()+8500};
    // Do not clear pre-created same-tab Blobs when a verified click is armed.
    pruneBlobs();
    window.postMessage({kind:KIND, direction:"armed", nonce:data.nonce}, location.origin);
  });
  globalThis[KEY] = Object.freeze({version:210});
})();
