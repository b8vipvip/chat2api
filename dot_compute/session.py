"""Persistent offline Chromium session inside mandatory outer runsc isolation."""
import base64
import json
import sys
from playwright.sync_api import sync_playwright

MAX_LINE = 400000


def command(page, request):
    action = request["action"]
    if action == "navigate":
        raw = base64.b64decode(request["html"], validate=True)
        if len(raw) > 256*1024:
            raise ValueError("HTML too large")
        # Inline JS can run, but the browser has no network and all HTTP
        # requests are aborted. Block nested frames, objects, and form submissions.
        page.goto("about:blank",wait_until="commit")
        csp = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data:; form-action \'none\'; frame-src \'none\'; object-src \'none\'">'
        page.set_content(csp + raw.decode("utf-8","replace"),wait_until="domcontentloaded",timeout=8000)
    elif action == "click":
        page.mouse.click(request["x"],request["y"])
    elif action == "type_text":
        page.keyboard.insert_text(request["text"])
    elif action == "scroll":
        page.mouse.wheel(0,request["dy"])
    elif action != "observe":
        raise ValueError("Unknown action")
    page.wait_for_timeout(150)
    text = page.locator("body").inner_text(timeout=3000)[:8000] if page.locator("body").count() else ""
    # Use real viewport coordinates, not guesses from a text-only model.
    elements = page.locator("a,button,input,textarea,select,[role=button],[contenteditable=true]").evaluate_all("""nodes => nodes.slice(0,100).map(node => {
        const r = node.getBoundingClientRect();
        const x = Math.round(r.left + r.width/2), y = Math.round(r.top + r.height/2);
        return {tag:node.tagName, label:(node.getAttribute('aria-label') || node.getAttribute('placeholder') ||
                node.innerText || '').slice(0,80), x, y, visible:r.width>0 && r.height>0 &&
                x>=0 && y>=0 && x<800 && y<450};
    }).filter(row => row.visible).slice(0,16)""")
    shot = page.screenshot(type="jpeg",quality=35,timeout=4000)
    return {"text":text[:2400],"elements":elements,"width":800,"height":450,
            "frame":base64.b64encode(shot).decode() if len(shot)<=24000 else ""}


def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path="/usr/bin/chromium",headless=True,
            args=["--no-sandbox","--disable-dev-shm-usage","--disable-background-networking",
                  "--disable-extensions","--disable-gpu"])
        context = browser.new_context(viewport={"width":800,"height":450},
                                      accept_downloads=False,service_workers="block")
        context.route("**/*",lambda route: route.abort())
        page = context.new_page()
        page.on("popup",lambda popup:popup.close())
        page.on("dialog",lambda dialog:dialog.dismiss())
        while True:
            line = sys.stdin.buffer.readline(MAX_LINE+1)
            if not line or len(line)>MAX_LINE or not line.endswith(b"\n"):
                break
            try:
                result = command(page,json.loads(line))
                response = {"ok":True,"data":[{"text":result["text"],
                    "width":result["width"],"height":result["height"],"elements":result["elements"],
                    "mode":"offline_interactive"}],"frame":result["frame"]}
            except Exception:
                response = {"ok":False,"status":502}
            print(json.dumps(response,ensure_ascii=False),flush=True)
        browser.close()


if __name__ == "__main__":
    main()
