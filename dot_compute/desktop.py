"""Standalone networkless X11 desktop child. Only bounded JSON IPC."""
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time

WIDTH, HEIGHT = 800, 450
MAX_LINE = 16384
APPS = {"terminal": ["xterm"], "editor": ["mousepad"],
        "files": ["pcmanfm", "--no-desktop"], "calculator": ["xcalc"]}
KEYS = {"Tab":"Tab","Shift+Tab":"shift+Tab","Enter":"Return","Escape":"Escape",
        "Backspace":"BackSpace","Delete":"Delete","ArrowUp":"Up","ArrowDown":"Down",
        "ArrowLeft":"Left","ArrowRight":"Right","Home":"Home","End":"End",
        "PageUp":"Prior","PageDown":"Next","Space":"space"}


def run(argv, *, output=False):
    return subprocess.run(argv, check=True, timeout=4, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE if output else subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).stdout


class Desktop:
    def __init__(self):
        self.children=[]
        self.apps=[]
        os.environ["DISPLAY"]=":97"
        home=Path("/tmp/dot-desktop-home")
        home.mkdir(mode=0o700,exist_ok=True)
        os.environ["HOME"]=str(home)
        os.environ["XDG_RUNTIME_DIR"]=str(home)
        try:
            self.spawn(["Xvfb",":97","-screen","0","800x450x24","-nolisten","tcp","-ac"])
            deadline=time.monotonic()+8
            while time.monotonic()<deadline:
                try:
                    run(["xdotool","getdisplaygeometry"],output=True)
                    break
                except (OSError,subprocess.SubprocessError):
                    if self.children[0].poll() is not None:
                        raise RuntimeError("X server exited")
                    time.sleep(.1)
            else:
                raise RuntimeError("X server not ready")
            self.spawn(["openbox","--sm-disable"])
        except BaseException:
            self.close()
            raise

    def spawn(self,argv):
        child=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,close_fds=True)
        self.children.append(child)
        return child

    def close(self):
        for process in reversed(self.children):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=1)

    def screenshot(self):
        from PIL import Image
        path=Path("/tmp/dot-desktop-frame.png")
        try:
            path.unlink(missing_ok=True)
            run(["scrot","-z",str(path)])
            with Image.open(path) as source:
                if source.size!=(WIDTH,HEIGHT):
                    raise RuntimeError("Unexpected desktop size")
                image=source.convert("RGB")
                for quality in (45,30,18,10):
                    out=io.BytesIO()
                    image.save(out,format="JPEG",quality=quality,optimize=True)
                    if len(out.getvalue())<=24000:
                        return base64.b64encode(out.getvalue()).decode("ascii")
            raise RuntimeError("Desktop frame exceeds budget")
        finally:
            path.unlink(missing_ok=True)

    def command(self,request):
        if not isinstance(request,dict) or not isinstance(request.get("action"),str):
            raise ValueError("Invalid desktop request")
        action=request["action"]
        args={k:v for k,v in request.items() if k!="action"}
        if action in {"start","observe","frame"} and not args:
            pass
        elif action=="open_app" and set(args)=={"app"} and args["app"] in APPS:
            self.apps=[p for p in self.apps if p.poll() is None]
            if len(self.apps)>=6:
                raise ValueError("Desktop app limit")
            self.apps.append(self.spawn(APPS[args["app"]]))
            time.sleep(.25)
        elif action=="click" and set(args)=={"x","y"} and all(type(args[k]) is int for k in ("x","y")) and 0<=args["x"]<WIDTH and 0<=args["y"]<HEIGHT:
            run(["xdotool","mousemove",str(args["x"]),str(args["y"]),"click","1"])
        elif action=="type_text" and set(args)=={"text"} and isinstance(args["text"],str) and 1<=len(args["text"].encode())<=4096 and "\x00" not in args["text"]:
            run(["xdotool","type","--clearmodifiers","--delay","0","--",args["text"]])
        elif action=="press_key" and set(args)=={"key"} and args["key"] in KEYS:
            run(["xdotool","key","--clearmodifiers",KEYS[args["key"]]])
        elif action=="scroll" and set(args)=={"dy"} and type(args["dy"]) is int and -2000<=args["dy"]<=2000:
            if args["dy"]:
                run(["xdotool","click","--repeat",str(min(20,max(1,abs(args["dy"])//100))),"5" if args["dy"]>0 else "4"])
        else:
            raise ValueError("Invalid desktop action")
        title=""
        if action!="frame":
            try:
                title=run(["xdotool","getactivewindow","getwindowname"],output=True).decode("utf-8","replace")[:160]
            except (OSError,subprocess.SubprocessError):
                pass
        return {"ok":True,"data":[{"text":"Offline Linux desktop","active_window":title,
                                    "width":WIDTH,"height":HEIGHT,"mode":"isolated_offline_desktop"}],
                "frame":self.screenshot()}


def main():
    desktop=Desktop()
    try:
        while True:
            raw=sys.stdin.buffer.readline(MAX_LINE+1)
            if not raw or len(raw)>MAX_LINE or not raw.endswith(b"\n"):
                break
            try:
                result=desktop.command(json.loads(raw))
            except Exception:
                result={"ok":False,"status":502}
            print(json.dumps(result,ensure_ascii=True,separators=(",",":")),flush=True)
    finally:
        desktop.close()


if __name__=="__main__":
    main()
