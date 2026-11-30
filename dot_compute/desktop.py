"""Standalone networkless X11 desktop child. Only bounded JSON IPC."""
import base64
import io
import hashlib
import json
import os
import re
import stat
from pathlib import Path
import subprocess
import sys
import tempfile
import time

WIDTH, HEIGHT = 800, 450
MAX_LINE = 4 * 1024 * 1024
MAX_WORKSPACE = 2 * 1024 * 1024
MAX_FILES = 128
WORKSPACE_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._ -]{0,79}')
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
        self.workspace=home/"workspace"
        self.workspace.mkdir(mode=0o700,exist_ok=True)
        self.workspace_fd=os.open(self.workspace,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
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
        fd=getattr(self,"workspace_fd",None)
        if fd is not None:
            os.close(fd)
            self.workspace_fd=None
        for process in reversed(self.children):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=1)

    def capture_surface(self):
        from PIL import Image, ImageGrab
        # Prefer XCB's in-memory X11 capture; avoid a new scrot process and
        # PNG encode/decode on every frame. Keep a bounded fallback.
        if not getattr(self,"xcb_capture_unavailable",False):
            try:
                return ImageGrab.grab(xdisplay=":97")
            except (OSError,RuntimeError,NotImplementedError):
                self.xcb_capture_unavailable=True
        with tempfile.TemporaryDirectory(prefix="dot-frame-",dir="/tmp") as directory:
            path=Path(directory)/"frame.png"
            run(["scrot","-z",str(path)])
            with Image.open(path) as source:
                source.load()
                return source.copy()

    def screenshot(self):
        with self.capture_surface() as source:
            if source.size!=(WIDTH,HEIGHT):
                raise RuntimeError("Unexpected desktop size")
            with source.convert("RGB") as image:
                fingerprint=hashlib.sha256(image.tobytes()).digest()
                cached=getattr(self,"frame_cache",None)
                if cached and cached[0]==fingerprint:
                    return cached[1]
                for quality,optimize in ((45,False),(45,True),(30,True),(18,True),(10,True)):
                    out=io.BytesIO()
                    image.save(out,format="JPEG",quality=quality,optimize=optimize)
                    if len(out.getvalue())<=24000:
                        encoded=base64.b64encode(out.getvalue()).decode("ascii")
                        self.frame_cache=(fingerprint,encoded)
                        return encoded
        raise RuntimeError("Desktop frame exceeds budget")

    def export_workspace(self):
        entries=[]
        def signature(info):
            return (info.st_dev,info.st_ino,info.st_mode,info.st_nlink,info.st_size,
                    info.st_mtime_ns,info.st_ctime_ns)
        def visit(parent,prefix,depth):
            before=signature(os.fstat(parent))
            # scandir yields entries incrementally; refuse an oversized tree
            # before building an unbounded directory listing.
            with os.scandir(parent) as scan:
                names=[]
                for item in scan:
                    if len(entries)+len(names)>=MAX_FILES:
                        raise ValueError("Workspace entry quota exceeded")
                    names.append(item.name)
            for name in sorted(names):
                if depth>5 or not WORKSPACE_NAME.fullmatch(name):
                    raise ValueError("Invalid workspace path")
                path=prefix+name
                if len(path)>320 or len(entries)>=MAX_FILES:
                    raise ValueError("Workspace entry quota exceeded")
                fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
                try:
                    info=os.fstat(fd)
                    if stat.S_ISDIR(info.st_mode):
                        entries.append({"name":path,"directory":True})
                        visit(fd,path+"/",depth+1)
                    elif stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_size<=MAX_WORKSPACE-total_bytes[0]:
                        with os.fdopen(os.dup(fd),"rb") as stream:
                            raw=stream.read(MAX_WORKSPACE-total_bytes[0]+1)
                        if signature(os.fstat(fd))!=signature(info):
                            raise ValueError("Workspace file changed during save")
                        total_bytes[0]+=len(raw)
                        if total_bytes[0]>MAX_WORKSPACE:
                            raise ValueError("Workspace byte quota exceeded")
                        entries.append({"name":path,"data":base64.b64encode(raw).decode("ascii")})
                    else:
                        raise ValueError("Unsupported workspace file")
                finally:
                    os.close(fd)
            if signature(os.fstat(parent))!=before:
                raise ValueError("Workspace directory changed during save")
        total_bytes=[0]
        visit(self.workspace_fd,"",1)
        return entries

    def import_workspace(self,files):
        with os.scandir(self.workspace_fd) as scan:
            if next(scan,None) is not None:
                raise ValueError("Restore requires an empty workspace")
        if not isinstance(files,list) or len(files)>MAX_FILES:
            raise ValueError("Invalid workspace entries")
        decoded={}
        total=0
        for item in files:
            if not isinstance(item,dict) or set(item) not in ({"name","data"},{"name","directory"}):
                raise ValueError("Invalid workspace entry")
            name=item["name"]
            if not isinstance(name,str) or len(name)>320:
                raise ValueError("Invalid workspace path")
            parts=name.split("/")
            if len(parts)>5 or any(not WORKSPACE_NAME.fullmatch(part) for part in parts) or name in decoded:
                raise ValueError("Invalid workspace path")
            if "directory" in item:
                if item["directory"] is not True:
                    raise ValueError("Invalid workspace directory")
                decoded[name]=None
                continue
            data=item["data"]
            if not isinstance(data,str) or len(data)>4*((MAX_WORKSPACE+2)//3):
                raise ValueError("Invalid workspace data")
            raw=base64.b64decode(data,validate=True)
            total+=len(raw)
            if total>MAX_WORKSPACE:
                raise ValueError("Workspace byte quota exceeded")
            decoded[name]=raw
        for name in decoded:
            if "/" in name and (name.rsplit("/",1)[0] not in decoded or decoded[name.rsplit("/",1)[0]] is not None):
                raise ValueError("Workspace parent directory missing")
        def parent_fd(path):
            fd=os.dup(self.workspace_fd)
            try:
                for part in path.split("/")[:-1]:
                    child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                    os.close(fd)
                    fd=child
                return fd
            except BaseException:
                os.close(fd)
                raise
        created=[]
        try:
            for name,raw in sorted(decoded.items(),key=lambda item:(item[0].count("/"),item[0])):
                parent=parent_fd(name)
                leaf=name.rsplit("/",1)[-1]
                try:
                    if raw is None:
                        os.mkdir(leaf,0o700,dir_fd=parent)
                        created.append((name,True))
                    else:
                        fd=os.open(leaf,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=parent)
                        created.append((name,False))
                        with os.fdopen(fd,"wb") as stream:
                            stream.write(raw)
                finally:
                    os.close(parent)
        except BaseException:
            for name,is_directory in reversed(created):
                try:
                    parent=parent_fd(name)
                    try:
                        leaf=name.rsplit("/",1)[-1]
                        if is_directory:
                            os.rmdir(leaf,dir_fd=parent)
                        else:
                            os.unlink(leaf,dir_fd=parent)
                    finally:
                        os.close(parent)
                except OSError:
                    pass
            raise

    def command(self,request):
        if not isinstance(request,dict) or not isinstance(request.get("action"),str):
            raise ValueError("Invalid desktop request")
        action=request["action"]
        args={k:v for k,v in request.items() if k!="action"}
        expected=args.pop("expected_frame",None)
        if expected is not None:
            if (action not in {"click","type_text","scroll","press_key"} or not isinstance(expected,str)
                    or not re.fullmatch(r"[0-9a-f]{64}",expected)):
                raise ValueError("Invalid observed frame")
            current=self.screenshot()
            digest=hashlib.sha256(base64.b64decode(current,validate=True)).hexdigest()
            if digest!=expected:
                return {"ok":True,"data":[{"text":"Desktop changed; input not applied. Re-plan using the new screenshot.",
                                           "action_applied":False,"mode":"isolated_offline_desktop"}],"frame":current}
        workspace=None
        if action=="save_workspace" and not args:
            workspace=self.export_workspace()
        elif action=="restore_workspace" and set(args)=={"files"}:
            self.import_workspace(args["files"])
        elif action in {"start","observe","frame"} and not args:
            pass
        elif action=="open_app" and set(args)=={"app"} and args["app"] in APPS:
            self.apps=[p for p in self.apps if p.poll() is None]
            if len(self.apps)>=6:
                raise ValueError("Desktop app limit")
            argv=list(APPS[args["app"]])
            if args["app"]=="files":
                argv.append(str(self.workspace))
            self.apps.append(self.spawn(argv))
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
                                    "width":WIDTH,"height":HEIGHT,"mode":"isolated_offline_desktop",
                                    **({"action_applied":True} if expected is not None else {})}],
                "frame":self.screenshot(),**({"workspace":workspace} if workspace is not None else {})}


def main():
    desktop=Desktop()
    try:
        while True:
            raw=sys.stdin.buffer.readline(MAX_LINE+1)
            if not raw or len(raw)>MAX_LINE or not raw.endswith(b"\n"):
                break
            request=None
            try:
                request=json.loads(raw)
                result=desktop.command(request)
            except (ValueError,OSError):
                if isinstance(request,dict) and request.get("action")=="save_workspace":
                    result={"ok":False,"status":422,"workspace_rejected":True}
                else:
                    result={"ok":False,"status":502}
            except Exception:
                result={"ok":False,"status":502}
            print(json.dumps(result,ensure_ascii=True,separators=(",",":")),flush=True)
    finally:
        desktop.close()


if __name__=="__main__":
    main()
