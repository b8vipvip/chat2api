"""Chromium in a networkless gVisor container; all HTTPS GET/HEAD is brokered."""
import base64
import json
import sys
import time
from email.utils import parsedate_to_datetime
from http.cookies import SimpleCookie
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright

MAX_LINE = 2 * 1024 * 1024 + 128 * 1024
REQUEST_HEADERS = {"accept","accept-language","cookie","authorization","referer","origin","user-agent","range","x-requested-with","content-type"}


def command(page, request):
    action = request["action"]
    if action == "frame":
        shot = page.screenshot(type="jpeg",quality=35,timeout=4000)
        current = urlsplit(page.url)
        safe_url = current.scheme + "://" + current.netloc + current.path if current.scheme and current.netloc else "about:blank"
        return {"text":"","elements":[],"width":800,"height":450,"url":safe_url,
                "frame":base64.b64encode(shot).decode() if len(shot)<=24000 else ""}
    if action == "navigate":
        page.goto(request["url"],wait_until="domcontentloaded",timeout=18000)
    elif action == "click":
        page.mouse.click(request["x"],request["y"])
    elif action == "type_text":
        page.keyboard.insert_text(request["text"])
    elif action == "press_key":
        page.keyboard.press(request["key"])
    elif action == "scroll":
        page.mouse.wheel(0,request["dy"])
    elif action != "observe":
        raise ValueError("Unknown action")
    page.wait_for_timeout(350)
    try:
        text = page.locator("body").inner_text(timeout=3000)[:8000] if page.locator("body").count() else ""
    except Exception:
        text = ""
    elements = page.locator("a,button,input,textarea,select,[role=button],[contenteditable=true]").evaluate_all("""nodes => nodes.slice(0,100).map(node => {
        const r = node.getBoundingClientRect();
        const x = Math.round(r.left + r.width/2), y = Math.round(r.top + r.height/2);
        return {tag:node.tagName, label:(node.getAttribute('aria-label') || node.getAttribute('placeholder') ||
                node.innerText || '').slice(0,80), x, y, visible:r.width>0 && r.height>0 &&
                x>=0 && y>=0 && x<800 && y<450};
    }).filter(row => row.visible).slice(0,16)""")
    shot = page.screenshot(type="jpeg",quality=35,timeout=4000)
    current = urlsplit(page.url)
    safe_url = current.scheme + "://" + current.netloc + current.path if current.scheme and current.netloc else "about:blank"
    return {"text":text[:2400],"elements":elements,"width":800,"height":450,
            "url":safe_url,"frame":base64.b64encode(shot).decode() if len(shot)<=24000 else ""}


def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path="/usr/bin/chromium",headless=True,
            args=["--no-sandbox","--disable-dev-shm-usage","--disable-background-networking",
                  "--disable-extensions","--disable-gpu"])
        first_line = sys.stdin.buffer.readline(MAX_LINE+1)
        if not first_line or len(first_line)>MAX_LINE or not first_line.endswith(b"\n"):
            browser.close()
            return
        first_request = json.loads(first_line)
        profile_state = first_request.pop("profile_state",None)
        context = browser.new_context(viewport={"width":800,"height":450},
                                      accept_downloads=False,service_workers="block",
                                      storage_state=profile_state)
        sequence = {"value":0}

        def bridge(route):
            request = route.request
            if request.method not in {"GET","HEAD","OPTIONS","POST"} or not request.url.startswith("https://"):
                route.abort()
                return
            sequence["value"] += 1
            headers = {}
            for key,value in request.headers.items():
                if key.lower() in REQUEST_HEADERS and len(value)<=4096:
                    headers[key.lower()] = value
            post_data = request.post_data_buffer if request.method=="POST" else None
            if post_data is not None and len(post_data)>65536:
                route.abort()
                return
            event = {"event":"network_request","id":sequence["value"],"url":request.url,
                     "method":request.method,"headers":headers,
                     "body":base64.b64encode(post_data or b"").decode("ascii") if request.method=="POST" else ""}
            sys.stdout.write(json.dumps(event,separators=(",",":"))+"\n")
            sys.stdout.flush()
            line = sys.stdin.buffer.readline(MAX_LINE+1)
            if not line or len(line)>MAX_LINE or not line.endswith(b"\n"):
                route.abort()
                return
            try:
                response = json.loads(line)
                if response.get("response_to") != sequence["value"]:
                    route.abort()
                    return
                for raw_cookie in response.get("cookies",[])[:20]:
                    cookie = SimpleCookie()
                    cookie.load(raw_cookie)
                    for morsel in cookie.values():
                        host = (urlsplit(request.url).hostname or "").lower()
                        domain = morsel["domain"].lstrip(".").lower()
                        if domain and domain != host and not host.endswith("."+domain):
                            continue
                        item = {"name":morsel.key,"value":morsel.value,
                                "path":morsel["path"] or "/",
                                "secure":bool(morsel["secure"]),
                                "httpOnly":bool(morsel["httponly"])}
                        if domain:
                            item["domain"] = domain
                        else:
                            item["url"] = "https://"+host+"/"
                        same = morsel["samesite"].capitalize()
                        if same in {"Strict","Lax","None"}:
                            item["sameSite"] = same
                        if morsel["max-age"]:
                            try:
                                item["expires"] = time.time()+int(morsel["max-age"])
                            except ValueError:
                                pass
                        elif morsel["expires"]:
                            try:
                                item["expires"] = parsedate_to_datetime(morsel["expires"]).timestamp()
                            except Exception:
                                pass
                        try:
                            context.add_cookies([item])
                        except Exception:
                            continue
                body = base64.b64decode(response.get("body",""),validate=True)
                route.fulfill(status=int(response["status"]),headers=response.get("headers",{}),body=body)
            except Exception:
                route.abort()

        # Container has --network=none; this route is the only network path.
        context.route("**/*",bridge)
        page = context.new_page()
        page.on("popup",lambda popup:popup.close())
        page.on("dialog",lambda dialog:dialog.dismiss())
        def respond(request):
            try:
                result = command(page,request)
                if request.get("action") == "frame":
                    response = {"ok":True,"data":[{"text":"","width":result["width"],
                        "height":result["height"],"elements":[],"url":result["url"],
                        "mode":"online_allowlisted"}],"frame":result["frame"]}
                else:
                    try:
                        state = context.storage_state(indexed_db=True)
                    except TypeError:
                        state = context.storage_state()
                    raw_state = json.dumps(state,ensure_ascii=False,separators=(",",":")).encode()
                    if len(raw_state)>512*1024:
                        raise ValueError("Browser profile state too large")
                    current = urlsplit(page.url)
                    restore_url = page.url if (current.scheme == "https" and not current.query and not current.fragment
                        and current.username is None and current.password is None) else ""
                    response = {"ok":True,"restore_url":restore_url,"data":[{"text":result["text"],
                        "width":result["width"],"height":result["height"],"elements":result["elements"],
                        "url":result["url"],"mode":"online_allowlisted"}],"frame":result["frame"],
                        "profile_state":base64.b64encode(raw_state).decode("ascii")}
            except Exception:
                response = {"ok":False,"status":502}
            print(json.dumps(response,ensure_ascii=True),flush=True)

        respond(first_request)
        while True:
            line = sys.stdin.buffer.readline(MAX_LINE+1)
            if not line or len(line)>MAX_LINE or not line.endswith(b"\n"):
                break
            respond(json.loads(line))
        browser.close()


if __name__ == "__main__":
    main()
