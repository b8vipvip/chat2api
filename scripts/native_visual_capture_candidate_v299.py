"""Capture the ACTUAL authenticated admin native-preview DOM as request-bound PNG strips.

Requires an already-open Chrome tab showing the request in native preview
mode. Never navigates, authenticates, executes page-provided code, opens another
request or collects screenshots of other page regions.
Usage:
 python scripts/native_visual_capture_candidate_v299.py --request-id req_... --output native.zip --cdp-port 9222
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import math
import re
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile, ZIP_DEFLATED
from PIL import Image
try:
    from scripts.native_page_diagnostic_v1 import CDP, json_get, ws_endpoint
except ModuleNotFoundError:
    # Direct invocation: python scripts/native_visual_capture_candidate_v299.py
    from native_page_diagnostic_v1 import CDP, json_get, ws_endpoint

ALLOWED_HOSTS = frozenset({"chat2api.mv3.cn"})
REQUEST = re.compile(r"^req_(?:[a-f0-9]{32}|[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})$")
PROBE = r"""(function(requestId,surface,scrollMode=false){
  "use strict";
  const node=surface==="web-chat"
    ? [...document.querySelectorAll("#messages .message.assistant .message-body[data-chat2api-native-render-request-id]")].find(el=>el.getAttribute("data-chat2api-native-render-request-id")===requestId)
    : document.getElementById("requestConversationNative");
  if(!node || node.getAttribute("data-chat2api-native-render-request-id")!==requestId)
    return {ok:false,reason:"not-verified-current-request"};
  if(node.getAttribute("data-chat2api-native-render-finality")!=="verified-final")
    return {ok:false,reason:"native-final-unverified"};
  if(surface!=="web-chat" && node.getAttribute("data-chat2api-native-media-sha-verified")!=="true")
    return {ok:false,reason:"media-byte-identity-unverified"};
  const content=surface==="web-chat" ? node.querySelector(".native-rich-root") : node;
  if(!content) return {ok:false,reason:"native-content-not-rendered"};
  // The Web Chat path cannot assert image byte identity merely from a URL.
  // Require separate verified media evidence before enabling visual claims.
  if(surface==="web-chat" && node.querySelector("img,video,audio,.native-generated-file"))
    return {ok:false,reason:"web-chat-media-proof-unavailable"};
  const r=content.getBoundingClientRect(), style=getComputedStyle(content);
  if(style.display==="none"||style.visibility==="hidden"||
     r.width<200||r.height<80||r.width>3000||r.height>38400)
    return {ok:false,reason:"native-preview-not-visible-or-too-large"};
  // A scroll-clipped container would silently omit offscreen table/code rows.
  // Never call such a screenshot "full native reply".
  if([content,...content.querySelectorAll("*")].some(el=>
      el.clientWidth>0 && el.clientHeight>0 &&
      ((["auto","scroll","hidden","clip"].includes(getComputedStyle(el).overflowX) && el.scrollWidth>el.clientWidth+2) ||
       (["auto","scroll","hidden","clip"].includes(getComputedStyle(el).overflowY) && el.scrollHeight>el.clientHeight+2))))
    return {ok:false,reason:"native-preview-scroll-clipped"};
  // captureBeyondViewport cannot expose an inner scroll pane. Fail
  // closed until scroll-and-stitch is implemented.
  for(let ancestor=content.parentElement;ancestor && ancestor!==document.body && ancestor!==document.documentElement;ancestor=ancestor.parentElement){
    const a=ancestor.getBoundingClientRect(), s=getComputedStyle(ancestor);
    if((["auto","scroll","hidden","clip"].includes(s.overflowX) &&
        (r.left<a.left-2 || r.right>a.right+2)) ||
       ((!scrollMode || ancestor.id!=="chatScreen") && ["auto","scroll","hidden","clip"].includes(s.overflowY) &&
        (r.top<a.top-2 || r.bottom>a.bottom+2)))
      return {ok:false,reason:"native-preview-ancestor-clipped"};
  }
  if(surface==="web-chat" && !scrollMode){
    if(r.left<0 || r.top<0 || r.right>innerWidth || r.bottom>innerHeight)
      return {ok:false,reason:"web-chat-reply-not-fully-in-viewport"};
    for(const fx of [0.02,0.5,0.98]) for(const fy of [0.02,0.5,0.98]){
      const top=document.elementFromPoint(r.left+r.width*fx,r.top+r.height*fy);
      if(!top || !content.contains(top))
        return {ok:false,reason:"web-chat-reply-obscured"};
    }
  }
  const x=window.scrollX + r.left, y=window.scrollY + r.top;
  const images=[...node.querySelectorAll("img")];
  if(images.some(img=>!img.complete || img.naturalWidth<=0))
    return {ok:false,reason:"native-images-not-loaded"};
  return {ok:true,rect:{x,y,w:r.width,h:r.height},
    images:images.length,tables:node.querySelectorAll("table").length,
    code_blocks:content.querySelectorAll("pre code").length,
    revision:node.getAttribute("data-chat2api-native-render-revision")||""};
})"""


# Scroll only the authenticated chat's own message pane, never the
# original reply DOM or its style. Each strip must be fully visible and
# request/revision-bound. Restore the user's original scroll position.
SCROLL_PROBE = r"""(async function(requestId,offset,restore){
  const nodes=[...document.querySelectorAll("#messages .message.assistant .message-body[data-chat2api-native-render-request-id]")]
    .filter(el=>el.getAttribute("data-chat2api-native-render-request-id")===requestId);
  if(nodes.length!==1) return {ok:false,reason:"ambiguous-native-reply"};
  const node=nodes[0], content=node.querySelector(".native-rich-root"), pane=document.getElementById("chatScreen");
  if(!content || !pane || !pane.contains(content) ||
     node.getAttribute("data-chat2api-native-render-finality")!=="verified-final")
    return {ok:false,reason:"native-scroll-scope-unverified"};
  if(restore!==null){
    pane.scrollTo({top:restore,behavior:"instant"});
    return {ok:true};
  }
  const before=content.getBoundingClientRect(), bounds=pane.getBoundingClientRect();
  const composer=document.querySelector(".composer-area");
  const top=Math.max(0,Math.ceil(bounds.top))+4;
  const bottom=Math.min(innerHeight,Math.floor(bounds.bottom),
    composer ? Math.floor(composer.getBoundingClientRect().top) : innerHeight)-4;
  if(bottom-top<32) return {ok:false,reason:"native-scroll-viewport-too-small"};
  if(offset!==null){
    pane.scrollTo({top:pane.scrollTop+Math.round(before.top)+offset-top,behavior:"instant"});
    await new Promise(resolve=>setTimeout(resolve,80));
  }
  const r=content.getBoundingClientRect();
  const x=Math.round(r.left), y=Math.round(r.top), width=Math.round(r.width), height=Math.round(r.height);
  const report={ok:true,revision:node.getAttribute("data-chat2api-native-render-revision")||"",
    width,height,scrollTop:pane.scrollTop};
  if(offset===null) return report;
  const start=y+offset, end=Math.min(y+height,bottom,start+1600);
  if(x<0 || x+width>innerWidth || start<top || end<=start)
    return {ok:false,reason:"native-scroll-strip-not-visible"};
  for(const fx of [0.01,0.25,0.5,0.75,0.99])
    for(const fy of [0.01,0.25,0.5,0.75,0.99]){
      const hit=document.elementFromPoint(x+width*fx,start+(end-start)*fy);
      if(!hit || !content.contains(hit)) return {ok:false,reason:"native-scroll-strip-obscured"};
    }
  return {...report,offset,clip:{x:window.scrollX+x,y:window.scrollY+start,
    width,height:end-start,scale:1}};
})"""


async def _scroll_probe(cdp, request_id, offset=None, restore=None):
    raw=await cdp.call("Runtime.evaluate",{
        "expression":SCROLL_PROBE+"("+json.dumps(request_id)+","+json.dumps(offset)+","+json.dumps(restore)+")",
        "returnByValue":True,"silent":True,"awaitPromise":True,
    })
    value=(raw.get("result") or {}).get("value")
    if not isinstance(value,dict) or not value.get("ok"):
        raise ValueError(str((value or {}).get("reason","native-scroll-probe-failed"))[:100])
    return value


async def _capture_web_chat_strips(cdp, request_id, report, archive):
    initial=await _scroll_probe(cdp,request_id)
    width,height=initial["width"],initial["height"]
    if (initial["revision"]!=report["revision"] or abs(width-report["rect"]["w"])>1
            or abs(height-report["rect"]["h"])>1):
        raise ValueError("native-scroll-initial-geometry-changed")
    offset=0
    count=0
    total_bytes=0
    try:
        while offset<height:
            if count>=96:
                raise ValueError("native-scroll-strip-limit")
            strip=await _scroll_probe(cdp,request_id,offset)
            if any(strip[key]!=initial[key] for key in ("revision","width","height")):
                raise ValueError("native-scroll-revision-or-geometry-changed")
            clip=strip["clip"]
            payload=await cdp.call("Page.captureScreenshot",{
                "format":"png","fromSurface":True,"captureBeyondViewport":False,"clip":clip,
            })
            data=base64.b64decode(payload.get("data") or "")
            total_bytes+=len(data)
            if total_bytes>40*1024*1024:
                raise ValueError("native-scroll-byte-limit")
            with Image.open(io.BytesIO(data)) as screenshot:
                screenshot.load()
                if screenshot.size!=(width,clip["height"]):
                    raise ValueError("native-scroll-pixel-geometry-mismatch")
            after=await _scroll_probe(cdp,request_id,offset)
            if strip!=after:
                raise ValueError("native-scroll-strip-changed")
            archive.writestr(f"screenshots/native_{count:02d}.png",data)
            offset+=clip["height"]
            count+=1
    finally:
        await _scroll_probe(cdp,request_id,restore=initial["scrollTop"])
    if offset!=height:
        raise ValueError("native-scroll-incomplete")
    return count,{"width":width,"height":height}


async def capture(request_id: str, path: Path, port: int, *, surface: str = "admin",
                  origin: str | None = None) -> dict:
    import websockets
    if not REQUEST.fullmatch(request_id):
        raise ValueError("invalid-request-id")
    if not (1024 <= port <= 65535):
        raise ValueError("unsafe-cdp-port")
    if surface not in {"admin", "web-chat"}:
        raise ValueError("invalid-capture-surface")
    expected = urlsplit(origin or "")
    if surface == "web-chat" and (expected.scheme != "https" or not expected.hostname
            or expected.username or expected.password or expected.path not in ("", "/")
            or expected.query or expected.fragment):
        raise ValueError("explicit-https-web-chat-origin-required")
    targets = json_get(port, "/json/list")
    found = None
    report = None
    for item in targets[:40]:
        if item.get("type") != "page":
            continue
        url=urlsplit(str(item.get("url") or ""))
        matched = (url.scheme == expected.scheme and url.netloc == expected.netloc
                   and url.path.rstrip("/") == "/chat") if surface == "web-chat" else url.hostname in ALLOWED_HOSTS
        if (url.scheme!="https" or not matched
                or url.username or url.password or not item.get("webSocketDebuggerUrl")):
            continue
        socket=ws_endpoint(item["webSocketDebuggerUrl"],port)
        async with websockets.connect(socket,open_timeout=5,max_size=24*1024*1024) as connection:
            cdp=CDP(connection)
            await cdp.call("Runtime.enable")
            raw=await cdp.call("Runtime.evaluate",{
                "expression":PROBE+"("+json.dumps(request_id)+","+json.dumps(surface)+","+json.dumps(surface=="web-chat")+")",
                "returnByValue":True,"silent":True,
            })
            value=(raw.get("result") or {}).get("value")
            if not isinstance(value,dict) or not value.get("ok"):
                continue
            found=item
            report=value
            break
    if not found or not report:
        raise ValueError("verified-native-preview-not-found")
    rect=report["rect"]
    clips=math.ceil(rect["h"]/1600)
    if not 1 <= clips <= 24:
        raise ValueError("native-preview-oversize")
    screenshot_count=0
    async with websockets.connect(
        ws_endpoint(found["webSocketDebuggerUrl"],port),
        open_timeout=5,max_size=24*1024*1024
    ) as connection:
        cdp=CDP(connection)
        await cdp.call("Page.enable")
        # Recheck the live request after reconnecting and after every strip.
        async def check_binding():
            raw = await cdp.call("Runtime.evaluate",{
                "expression":PROBE+"("+json.dumps(request_id)+","+json.dumps(surface)+","+json.dumps(surface=="web-chat")+")",
                "returnByValue":True,"silent":True,
            })
            value = (raw.get("result") or {}).get("value")
            if not isinstance(value,dict) or not value.get("ok") or value != report:
                raise ValueError("native-capture-changed-during-screenshot")
        await check_binding()
        with ZipFile(path,"w",ZIP_DEFLATED,compresslevel=6) as archive:
            if surface=="web-chat":
                screenshot_count,capture_rect=await _capture_web_chat_strips(cdp,request_id,report,archive)
                clips=screenshot_count
            else:
                capture_rect={"width":rect["w"],"height":rect["h"]}
            for index in range(clips if surface=="admin" else 0):
                y=rect["y"]+index*1600
                clip={"x":rect["x"],"y":y,"width":rect["w"],
                      "height":min(1600,rect["y"]+rect["h"]-y),"scale":1}
                payload=await cdp.call("Page.captureScreenshot",{
                    "format":"png","fromSurface":True,
                    "captureBeyondViewport":True,"clip":clip,
                })
                data=base64.b64decode(payload.get("data") or "")
                with Image.open(io.BytesIO(data)) as screenshot:
                    screenshot.verify()
                await check_binding()
                archive.writestr(f"screenshots/native_{index:02d}.png",data)
                screenshot_count+=1
            archive.writestr("manifest.json",json.dumps({
                "request_id":request_id,"source":"native-public-renderer",
                "request_binding":"owner-message-id-verified",
                "capture_surface":surface,
                "native_revision":report["revision"],
                "native_finality":"verified-final",
                "media_sha256_status":"verified-sha256",
                "media_assets":report["images"],
                "capture_rect":capture_rect,
                "capture_method":"scroll-strips" if surface=="web-chat" else "document-strips",
                "native_tables":report["tables"],
                "native_code_blocks":report["code_blocks"],
                "screenshot_count":screenshot_count,
                "full_reply_screenshot":screenshot_count==clips,
                "truncated":False,
            },ensure_ascii=False))
    if path.stat().st_size > 40*1024*1024:
        path.unlink(missing_ok=True)
        raise ValueError("native-screenshot-zip-too-large")
    return {"request_id":request_id,"screenshots":screenshot_count,
            "size":path.stat().st_size,"status":"captured-not-compared"}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request-id",required=True)
    parser.add_argument("--output",required=True,type=Path)
    parser.add_argument("--cdp-port",type=int,default=9222)
    parser.add_argument("--surface",choices=["admin","web-chat"],default="admin")
    parser.add_argument("--origin",help="Exact HTTPS Web Chat origin when --surface web-chat")
    args=parser.parse_args()
    print(json.dumps(asyncio.run(capture(args.request_id,args.output,args.cdp_port,
                                      surface=args.surface,origin=args.origin))))


if __name__=="__main__":
    main()
