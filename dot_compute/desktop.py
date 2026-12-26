"""Standalone networkless X11 desktop child. Only bounded JSON IPC."""
import base64
import io
import hashlib
import json
import os
import posixpath
import re
import stat
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unicodedata

WIDTH, HEIGHT = 800, 450
MAX_WINDOWS = 12
MAX_LINE = 48 * 1024 * 1024
MAX_WORKSPACE = 24 * 1024 * 1024
MAX_FILES = 2048
EXCLUDED_HOME_ROOTS = {".config",".cache",".ssh",".gnupg",".profile",".bashrc",".bash_profile",
                       ".bash_login",".bash_logout",".zshrc",".zprofile",".zlogin",".bash_history",
                       ".python_history",".lesshst"}
EXCLUDED_HOME_PATHS = {(".local","share","keyrings"),(".local","share","kwallet")}
APPS = {"terminal": ["xterm"], "editor": ["mousepad"],
        "files": ["pcmanfm", "--no-desktop"], "calculator": ["xcalc"]}
# GTK appearance settings are data-only INI values; never restore arbitrary
# autostart, window-manager command bindings or shell startup files.
CONFIG_FILES = {"mousepad/mousepadrc", "pcmanfm/default/pcmanfm.conf", "gtk-3.0/settings.ini"}
MAX_CONFIG = 128 * 1024
USER_FOLDERS = {"DESKTOP":"Desktop","DOCUMENTS":"Documents","DOWNLOAD":"Downloads",
                "PICTURES":"Pictures","MUSIC":"Music","VIDEOS":"Videos",
                "TEMPLATES":"Templates","PUBLICSHARE":"Public"}
KEYS = {"Tab":"Tab","Shift+Tab":"shift+Tab","Enter":"Return","Escape":"Escape",
        "Backspace":"BackSpace","Delete":"Delete","ArrowUp":"Up","ArrowDown":"Down",
        "ArrowLeft":"Left","ArrowRight":"Right","Home":"Home","End":"End",
        "PageUp":"Prior","PageDown":"Next","Space":"space"}


def workspace_component(name):
    # Preserve Linux user filenames without permitting traversal, control
    # characters, surrogate escapes, or ambiguous Windows separators.
    return (isinstance(name, str) and name not in {"", ".", ".."}
            and "/" not in name and "\\" not in name
            and not any(unicodedata.category(ch).startswith("C") for ch in name)
            and len(name.encode("utf-8")) <= 255)


def workspace_path_excluded(name):
    parts=tuple(name.split("/"))
    return bool(parts and (parts[0] in EXCLUDED_HOME_ROOTS or any(parts[:len(path)]==path for path in EXCLUDED_HOME_PATHS)))


def workspace_path(name):
    return (isinstance(name, str) and all(workspace_component(part) for part in name.split("/"))
            and len(name.split("/")) <= 12 and len(name.encode("utf-8")) <= 1024
            and not workspace_path_excluded(name))


def workspace_symlink_target(name,target):
    """Resolve a relative symlink to a checkpointed regular file inside HOME."""
    if (not isinstance(target,str) or not target or target.startswith("/") or "\\" in target
            or len(target.encode("utf-8"))>1024
            or any(unicodedata.category(ch).startswith("C") for ch in target)):
        return None
    parent=name.rsplit("/",1)[0] if "/" in name else ""
    resolved=posixpath.normpath(posixpath.join(parent,target))
    return resolved if workspace_path(resolved) else None


def run(argv, *, output=False):
    return subprocess.run(argv, check=True, timeout=4, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE if output else subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).stdout


def wm_ready_frame():
    """Read only the EWMH support-window identity and root pixel digest.

    Run in a separately time-bounded process: a stalled X server or native
    Xlib call cannot hold desktop startup open.
    """
    import ctypes as c
    x=c.CDLL("libX11.so.6")
    ulong=c.c_ulong
    display=c.c_void_p
    def bind(name,restype,args):
        f=getattr(x,name);f.restype=restype;f.argtypes=args;return f
    op=bind("XOpenDisplay",display,[c.c_char_p])
    close=bind("XCloseDisplay",c.c_int,[display])
    root_window=bind("XDefaultRootWindow",ulong,[display])
    atom=bind("XInternAtom",ulong,[display,c.c_char_p,c.c_int])
    prop=bind("XGetWindowProperty",c.c_int,[display,ulong,ulong,c.c_long,c.c_long,
        c.c_int,ulong,c.POINTER(ulong),c.POINTER(c.c_int),c.POINTER(ulong),
        c.POINTER(ulong),c.POINTER(c.c_void_p)])
    query=bind("XQueryTree",c.c_int,[display,ulong,c.POINTER(ulong),c.POINTER(ulong),
        c.POINTER(c.c_void_p),c.POINTER(c.c_uint)])
    free=bind("XFree",c.c_int,[c.c_void_p])
    d=op(b":97")
    if not d:
        raise RuntimeError("X server unavailable")
    try:
        root=root_window(d)
        check=atom(d,b"_NET_SUPPORTING_WM_CHECK",1)
        if not check:
            raise RuntimeError("Window manager identity unavailable")
        def support(window):
            kind=ulong();fmt=c.c_int();count=ulong();after=ulong();data=c.c_void_p()
            try:
                rc=prop(d,window,check,0,1,0,33,c.byref(kind),c.byref(fmt),
                        c.byref(count),c.byref(after),c.byref(data))
                if rc or kind.value!=33 or fmt.value!=32 or count.value!=1 or after.value or not data.value:
                    return 0
                return c.cast(data,c.POINTER(ulong))[0]
            finally:
                if data.value:free(data)
        wm=support(root)
        if not wm or wm==root or support(wm)!=wm:
            raise RuntimeError("Window manager identity mismatch")
        # A live direct child of this root must own the matching self property.
        actual_root=ulong();parent=ulong();children=c.c_void_p();count=c.c_uint()
        try:
            if (not query(d,wm,c.byref(actual_root),c.byref(parent),
                          c.byref(children),c.byref(count))
                    or actual_root.value!=root or parent.value!=root):
                raise RuntimeError("Window manager support window unavailable")
        finally:
            if children.value:free(children)
    finally:
        close(d)
    # Do not launch a nested capture subprocess: the bounded probe must own
    # its complete lifetime. The desktop image includes Pillow XCB support.
    from PIL import ImageGrab
    with ImageGrab.grab(xdisplay=":97") as source:
        if source.size!=(WIDTH,HEIGHT):
            raise RuntimeError("Unexpected desktop size")
        with source.convert("RGB") as image:
            return hashlib.sha256(image.tobytes()).hexdigest()


class Desktop:
    def __init__(self):
        self.children=[]
        self.apps=[]
        self.app_names={}
        os.environ["DISPLAY"]=":97"
        root=Path("/home/dot")
        root.mkdir(mode=0o700,exist_ok=True)
        if os.environ.get("DOT_DESKTOP_ROOTFS_REQUIRED")=="1":
            probe=root/(".rootfs-write-probe-"+str(os.getpid()))
            fd=os.open(probe,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            os.close(fd)
            probe.unlink()
        self.root=root
        self.home=root/"workspace"
        self.home.mkdir(mode=0o700,exist_ok=True)
        os.environ["HOME"]=str(self.home)
        self.user_folders_ready=False
        self.user_folder_restore_state={"directories":[],"user_dirs_file":False}
        self.config=root/".config"
        self.config.mkdir(mode=0o700,exist_ok=True)
        os.environ["XDG_CONFIG_HOME"]=str(self.config)
        runtime=root/"runtime"
        runtime.mkdir(mode=0o700,exist_ok=True)
        os.environ["XDG_RUNTIME_DIR"]=str(runtime)
        cache=root/"cache"
        cache.mkdir(mode=0o700,exist_ok=True)
        os.environ["XDG_CACHE_HOME"]=str(cache)
        self.workspace=self.home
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
            wm=self.spawn(["openbox","--sm-disable"])
            self.wait_window_manager_ready(wm)
        except BaseException:
            self.close()
            raise

    def wait_window_manager_ready(self,wm):
        # Xvfb readiness alone does not mean Openbox can accept a first
        # application's MapRequest. Require its live support window and
        # unchanged root pixels over multiple observations before exposing IPC.
        deadline=time.monotonic()+5.0
        previous=None
        since=None
        samples=0
        while time.monotonic()<deadline:
            if wm.poll() is not None or self.children[0].poll() is not None:
                raise RuntimeError("Window manager or X server exited")
            remaining=deadline-time.monotonic()
            if remaining<=0:
                break
            try:
                digest=subprocess.check_output(
                    [sys.executable,"-I","-B",__file__,"--wm-ready-frame"],
                    stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                    timeout=min(remaining,1.5))
            except (OSError,subprocess.SubprocessError):
                digest=b""
            now=time.monotonic()
            if now>=deadline:
                break
            if wm.poll() is not None or self.children[0].poll() is not None:
                raise RuntimeError("Window manager or X server exited")
            if re.fullmatch(rb"[0-9a-f]{64}\n",digest):
                if digest!=previous:
                    previous=digest;since=now;samples=1
                else:
                    samples+=1
                    if samples>=3 and now-since>=.5:
                        return
            else:
                previous=None;since=None;samples=0
            time.sleep(min(.2,max(0,deadline-time.monotonic())))
        raise RuntimeError("Window manager not ready")

    def spawn(self,argv,*,cwd=None):
        child=subprocess.Popen(argv,cwd=cwd,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,close_fds=True)
        self.children.append(child)
        return child

    def close(self):
        fd=getattr(self,"workspace_fd",None)
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                # Continue process teardown even if the descriptor was
                # already closed by an earlier rollback path.
                pass
            finally:
                self.workspace_fd=None
        for process in reversed(self.children):
            try:
                if process.poll() is None:
                    try:
                        process.terminate()
                    except ProcessLookupError:
                        # The child can exit between poll() and terminate().
                        pass
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    try:
                        process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        # Continue cleaning the remaining owned children.
                        pass
            except (OSError,subprocess.SubprocessError):
                # One already-exited or unresponsive child must not prevent
                # teardown from attempting every other process.
                continue
        self.children.clear()
        self.apps.clear()
        self.app_names.clear()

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
        entry_kinds={}
        symlink_candidates={}
        entry_count=[0]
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
                    if workspace_path_excluded(prefix+item.name):
                        continue
                    if entry_count[0]+len(names)>=MAX_FILES:
                        raise ValueError("Workspace entry quota exceeded")
                    names.append(item.name)
            entry_count[0]+=len(names)
            for name in sorted(names):
                if depth>12 or not workspace_component(name):
                    raise ValueError("Invalid workspace path")
                path=prefix+name
                if workspace_path_excluded(path):
                    continue
                if not workspace_path(path) or len(entries)>=MAX_FILES:
                    raise ValueError("Workspace entry quota exceeded")
                lstat=os.stat(name,dir_fd=parent,follow_symlinks=False)
                if stat.S_ISLNK(lstat.st_mode):
                    target=os.readlink(name,dir_fd=parent)
                    if signature(os.stat(name,dir_fd=parent,follow_symlinks=False))!=signature(lstat):
                        raise ValueError("Workspace symlink changed during save")
                    resolved=workspace_symlink_target(path,target)
                    if resolved:
                        symlink_candidates[path]=(target,resolved)
                    continue
                fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
                try:
                    info=os.fstat(fd)
                    if signature(info)!=signature(lstat):
                        raise ValueError("Workspace entry changed during save")
                    if stat.S_ISDIR(info.st_mode):
                        entries.append({"name":path,"directory":True})
                        entry_kinds[path]="directory"
                        visit(fd,path+"/",depth+1)
                    elif stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_size<=MAX_WORKSPACE-total_bytes[0]:
                        with os.fdopen(os.dup(fd),"rb") as stream:
                            raw=stream.read(MAX_WORKSPACE-total_bytes[0]+1)
                        if signature(os.fstat(fd))!=signature(info):
                            raise ValueError("Workspace file changed during save")
                        total_bytes[0]+=len(raw)
                        if total_bytes[0]>MAX_WORKSPACE:
                            raise ValueError("Workspace byte quota exceeded")
                        entry={"name":path,"data":base64.b64encode(raw).decode("ascii")}
                        # Preserve only the executable bit needed for user-space
                        # tools under ~/.local/bin; restore all other files private.
                        if info.st_mode & 0o111:
                            entry["executable"]=True
                        entries.append(entry)
                        entry_kinds[path]="file"
                    else:
                        raise ValueError("Unsupported workspace file")
                finally:
                    os.close(fd)
            if signature(os.fstat(parent))!=before:
                raise ValueError("Workspace directory changed during save")
        total_bytes=[0]
        visit(self.workspace_fd,"",1)
        # Only restore relative file links whose targets are included as
        # regular checkpoint files. Directory links, cycles and external links
        # are omitted rather than aborting an otherwise valid checkpoint.
        for path,(target,resolved) in symlink_candidates.items():
            if entry_kinds.get(resolved)=="file":
                entries.append({"name":path,"symlink":target})
        entries.sort(key=lambda item:item["name"])
        return entries

    def import_workspace(self,files):
        # The rootfs image pre-creates credential/cache mount points below
        # HOME. They are deliberately excluded from checkpoints and must not
        # make an otherwise fresh workspace look populated during restore.
        def has_uncheckpointed_entries(directory_fd,prefix=""):
            with os.scandir(directory_fd) as scan:
                for entry in scan:
                    path=(prefix+"/" if prefix else "")+entry.name
                    if workspace_path_excluded(path):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        child=os.open(entry.name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,
                                      dir_fd=directory_fd)
                        try:
                            if has_uncheckpointed_entries(child,path):
                                return True
                        finally:
                            os.close(child)
                    else:
                        return True
            return False
        if has_uncheckpointed_entries(self.workspace_fd):
            raise ValueError("Restore requires an empty workspace")
        if not isinstance(files,list) or len(files)>MAX_FILES:
            raise ValueError("Invalid workspace entries")
        decoded={}
        total=0
        for item in files:
            if not isinstance(item,dict) or set(item) not in (
                    {"name","data"},{"name","data","executable"},{"name","directory"},{"name","symlink"}):
                raise ValueError("Invalid workspace entry")
            name=item["name"]
            if not workspace_path(name) or name in decoded:
                raise ValueError("Invalid workspace path")
            if "directory" in item:
                if item["directory"] is not True:
                    raise ValueError("Invalid workspace directory")
                decoded[name]=None
                continue
            if "symlink" in item:
                target=item["symlink"]
                if workspace_symlink_target(name,target) is None:
                    raise ValueError("Invalid workspace symlink")
                decoded[name]={"symlink":target}
                continue
            executable=item.get("executable",False)
            if type(executable) is not bool:
                raise ValueError("Invalid workspace executable flag")
            data=item["data"]
            if not isinstance(data,str) or len(data)>4*((MAX_WORKSPACE+2)//3):
                raise ValueError("Invalid workspace data")
            raw=base64.b64decode(data,validate=True)
            total+=len(raw)
            if total>MAX_WORKSPACE:
                raise ValueError("Workspace byte quota exceeded")
            decoded[name]=(raw,executable)
        for name in decoded:
            if "/" in name and (name.rsplit("/",1)[0] not in decoded or decoded[name.rsplit("/",1)[0]] is not None):
                raise ValueError("Workspace parent directory missing")
        for name,entry in decoded.items():
            if isinstance(entry,dict) and "symlink" in entry:
                target=workspace_symlink_target(name,entry["symlink"])
                if target is None or not isinstance(decoded.get(target),tuple):
                    raise ValueError("Workspace symlink target must be a checkpointed regular file")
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
            for name,entry in sorted(decoded.items(),key=lambda item:(item[0].count("/"),item[0])):
                parent=parent_fd(name)
                leaf=name.rsplit("/",1)[-1]
                try:
                    if entry is None:
                        os.mkdir(leaf,0o700,dir_fd=parent)
                        created.append((name,True))
                    elif isinstance(entry,dict) and "symlink" in entry:
                        os.symlink(entry["symlink"],leaf,dir_fd=parent)
                        created.append((name,False))
                    else:
                        raw,executable=entry
                        mode=0o700 if executable else 0o600
                        fd=os.open(leaf,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode,dir_fd=parent)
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
        return created

    def rollback_workspace_entries(self,created):
        errors=[]
        for name,is_directory in reversed(list(created or [])):
            parent=None
            try:
                parts=name.split("/")
                parent=os.dup(self.workspace_fd)
                for part in parts[:-1]:
                    next_parent=os.open(
                        part,os.O_RDONLY|os.O_DIRECTORY|getattr(os,"O_NOFOLLOW",0),dir_fd=parent)
                    old_parent=parent
                    parent=next_parent
                    os.close(old_parent)
                if is_directory:
                    os.rmdir(parts[-1],dir_fd=parent)
                else:
                    os.unlink(parts[-1],dir_fd=parent)
            except FileNotFoundError:
                pass
            except OSError as error:
                errors.append((name,error))
            finally:
                if parent is not None:
                    os.close(parent)
        if errors:
            name,error=errors[0]
            raise RuntimeError(f"Could not roll back desktop workspace entry: {name}") from error

    def ensure_user_folders(self):
        if self.user_folders_ready:
            return
        created_directories=[]
        created_user_dirs_file=False
        config_fd=None
        try:
            aliases=[]
            for variable,name in USER_FOLDERS.items():
                try:
                    os.mkdir(name,0o700,dir_fd=self.workspace_fd)
                    created_directories.append(name)
                except FileExistsError:
                    pass
                try:
                    info=os.stat(name,dir_fd=self.workspace_fd,follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
                        aliases.append(f'XDG_{variable}_DIR="$HOME/{name}"')
                    else:
                        aliases.append(f'XDG_{variable}_DIR="$HOME"')
                except FileNotFoundError:
                    aliases.append(f'XDG_{variable}_DIR="$HOME"')
            config_fd=os.open(self.config,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                fd=os.open("user-dirs.dirs",os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,
                           0o600,dir_fd=config_fd)
            except FileExistsError:
                info=os.stat("user-dirs.dirs",dir_fd=config_fd,follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
                    raise ValueError("Unsafe existing XDG user directories configuration")
            else:
                created_user_dirs_file=True
                with os.fdopen(fd,"w",encoding="utf-8") as stream:
                    stream.write("\n".join(aliases)+"\n")
        except BaseException as error:
            try:
                self._rollback_user_folder_creation(created_directories,created_user_dirs_file)
            except BaseException as cleanup_error:
                raise RuntimeError(
                    "Desktop user-folder initialization failed and rollback was incomplete: "
                    + str(cleanup_error)
                ) from error
            raise
        finally:
            if config_fd is not None:
                os.close(config_fd)
        self.user_folder_restore_state={
            "directories":created_directories,
            "user_dirs_file":created_user_dirs_file,
        }
        self.user_folders_ready=True

    def _rollback_user_folder_creation(self,directories,user_dirs_file):
        errors=[]
        if user_dirs_file:
            config_fd=None
            try:
                config_fd=os.open(self.config,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
                try:
                    os.unlink("user-dirs.dirs",dir_fd=config_fd)
                except FileNotFoundError:
                    pass
                except OSError as error:
                    errors.append(error)
            except FileNotFoundError:
                pass
            except OSError as error:
                errors.append(error)
            finally:
                if config_fd is not None:
                    os.close(config_fd)
        for name in reversed(list(directories or [])):
            try:
                os.rmdir(name,dir_fd=self.workspace_fd)
            except FileNotFoundError:
                pass
            except OSError as error:
                errors.append(error)
        if errors:
            raise RuntimeError("Unable to roll back desktop user folders") from errors[0]

    def rollback_user_folders(self):
        state=getattr(self,"user_folder_restore_state",None) or {}
        self._rollback_user_folder_creation(
            state.get("directories",[]),bool(state.get("user_dirs_file",False)))
        self.user_folder_restore_state={"directories":[],"user_dirs_file":False}
        self.user_folders_ready=False

    def open_app(self,app):
        self.apps=[p for p in self.apps if p.poll() is None]
        self.app_names={p.pid:self.app_names[p.pid] for p in self.apps}
        if app not in APPS or len(self.apps)>=6:
            raise ValueError("Desktop app limit or invalid app")
        self.ensure_user_folders()
        argv=list(APPS[app])
        if app=="files":
            argv.append(str(self.workspace))
        child=self.spawn(argv,cwd=str(self.workspace))
        self.apps.append(child)
        self.app_names[child.pid]=app
        time.sleep(.25)

    def capture_window_layout(self):
        """Capture only visible windows owned by allowlisted desktop app processes."""
        result=[]
        for process in self.apps:
            app=self.app_names.get(getattr(process,"pid",None),"")
            if app not in APPS or process.poll() is not None:
                continue
            try:
                raw=run(["xdotool","search","--onlyvisible","--pid",str(process.pid)],output=True)
            except (OSError,subprocess.SubprocessError):
                continue
            window_ids=[item for item in raw.decode("ascii","ignore").split() if item.isdigit()]
            for window_id in window_ids:
                if len(result)>=MAX_WINDOWS:
                    return result
                try:
                    geometry=run(["xdotool","getwindowgeometry","--shell",window_id],output=True).decode("ascii","ignore")
                except (OSError,subprocess.SubprocessError):
                    continue
                fields={}
                for line in geometry.splitlines():
                    key,separator,value=line.partition("=")
                    if separator and key in {"X","Y","WIDTH","HEIGHT"} and value.lstrip("-").isdigit():
                        fields[key]=int(value)
                x,y,width,height=(fields.get(key) for key in ("X","Y","WIDTH","HEIGHT"))
                if None in (x,y,width,height) or x<0 or y<0 or width<80 or height<60 or x>=WIDTH or y>=HEIGHT:
                    continue
                width=min(width,WIDTH-x);height=min(height,HEIGHT-y)
                if width<80 or height<60:
                    continue
                result.append({"app":app,"x":x,"y":y,"width":width,"height":height})
        return result

    def active_application(self):
        if not self.apps:
            return ""
        try:
            window=run(["xdotool","getactivewindow"],output=True).decode("ascii","ignore").strip()
            if not window.isdigit():
                return ""
            pid=run(["xdotool","getwindowpid",window],output=True).decode("ascii","ignore").strip()
            return self.app_names.get(int(pid),"") if pid.isdigit() else ""
        except (OSError,ValueError,subprocess.SubprocessError):
            return ""

    def restore_window_layout(self,windows,active_app=""):
        """Restore bounded geometry for allowlisted app windows; never replay commands."""
        window_ids={}
        for app in dict.fromkeys(item["app"] for item in windows):
            processes=[process for process in self.apps if self.app_names.get(process.pid)==app and process.poll() is None]
            ids=[]
            deadline=time.monotonic()+2.0
            while not ids and time.monotonic()<deadline:
                for process in processes:
                    try:
                        raw=run(["xdotool","search","--onlyvisible","--pid",str(process.pid)],output=True)
                        ids.extend(item for item in raw.decode("ascii","ignore").split() if item.isdigit())
                    except (OSError,subprocess.SubprocessError):
                        continue
                if not ids:
                    time.sleep(.1)
            window_ids[app]=ids[:MAX_WINDOWS]
            saved=[item for item in windows if item["app"]==app]
            for window_id,item in zip(window_ids[app],saved):
                run(["xdotool","windowmove","--sync",window_id,str(item["x"]),str(item["y"])])
                run(["xdotool","windowsize","--sync",window_id,str(item["width"]),str(item["height"])])
        if active_app and window_ids.get(active_app):
            run(["xdotool","windowactivate","--sync",window_ids[active_app][-1]])

    def config_parent(self,root,name,create=False,created_dirs=None):
        # All paths originate in CONFIG_FILES, not user input. Walk dirfds
        # without following links, including on restoration.
        fd=os.dup(root)
        parts=name.split("/")
        try:
            for index,part in enumerate(parts[:-1]):
                if create:
                    try:
                        os.mkdir(part,0o700,dir_fd=fd)
                        if created_dirs is not None:
                            created_dirs.append("/".join(parts[:index+1]))
                    except FileExistsError:
                        pass
                child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                os.close(fd)
                fd=child
            return fd
        except BaseException:
            os.close(fd)
            raise

    def export_environment(self):
        root=os.open(self.config,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        config=[]
        total=0
        try:
            for name in sorted(CONFIG_FILES):
                try:
                    parent=self.config_parent(root,name)
                except FileNotFoundError:
                    continue
                try:
                    try:
                        fd=os.open(name.rsplit("/",1)[-1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
                    except FileNotFoundError:
                        continue
                    try:
                        before=os.fstat(fd)
                        if not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or before.st_size>MAX_CONFIG-total:
                            raise ValueError("Unsupported configuration file")
                        with os.fdopen(os.dup(fd),"rb") as source:
                            raw=source.read(MAX_CONFIG-total+1)
                        after=os.fstat(fd)
                        if len(raw)>MAX_CONFIG-total or (before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns):
                            raise ValueError("Configuration changed during save")
                        total+=len(raw)
                        config.append({"name":name,"data":base64.b64encode(raw).decode("ascii")})
                    finally:
                        os.close(fd)
                finally:
                    os.close(parent)
        finally:
            os.close(root)
        apps=[self.app_names[p.pid] for p in self.apps if p.poll() is None]
        return {"apps":apps,"config":config,"display":{"width":WIDTH,"height":HEIGHT},
                "windows":self.capture_window_layout(),"active_app":self.active_application()}

    def import_environment(self,environment,*,preserve_existing=False):
        if not isinstance(environment,dict):
            raise ValueError("Invalid desktop environment")
        legacy=set(environment)=={"apps","config"}
        extended=set(environment)=={"apps","config","display","windows","active_app"}
        if not (legacy or extended):
            raise ValueError("Invalid desktop environment")
        apps,config=environment["apps"],environment["config"]
        if not isinstance(apps,list):
            raise ValueError("Invalid saved applications")
        display=environment.get("display",{"width":WIDTH,"height":HEIGHT})
        windows=environment.get("windows",[])
        active_app=environment.get("active_app","")
        if (not isinstance(display,dict) or set(display)!={"width","height"}
                or type(display.get("width")) is not int or type(display.get("height")) is not int
                or display!={"width":WIDTH,"height":HEIGHT}):
            raise ValueError("Invalid desktop display profile")
        if not isinstance(windows,list) or len(windows)>MAX_WINDOWS:
            raise ValueError("Invalid desktop window layout")
        for item in windows:
            if (not isinstance(item,dict) or set(item)!={"app","x","y","width","height"}
                    or item.get("app") not in apps
                    or any(type(item.get(key)) is not int for key in ("x","y","width","height"))
                    or item["x"]<0 or item["y"]<0 or item["width"]<80 or item["height"]<60
                    or item["x"]+item["width"]>WIDTH or item["y"]+item["height"]>HEIGHT):
                raise ValueError("Invalid desktop window geometry")
        if not isinstance(active_app,str) or (active_app and active_app not in apps):
            raise ValueError("Invalid active desktop application")
        if not isinstance(apps,list) or len(apps)>6 or any(not isinstance(app,str) or app not in APPS for app in apps):
            raise ValueError("Invalid saved applications")
        if not isinstance(config,list) or len(config)>len(CONFIG_FILES):
            raise ValueError("Invalid saved configuration")
        decoded={}
        total=0
        for item in config:
            if not isinstance(item,dict) or set(item)!={"name","data"}:
                raise ValueError("Invalid configuration")
            name,data=item["name"],item["data"]
            if not isinstance(name,str) or name not in CONFIG_FILES or name in decoded or not isinstance(data,str) or len(data)>4*((MAX_CONFIG+2)//3):
                raise ValueError("Invalid configuration path")
            raw=base64.b64decode(data,validate=True)
            total+=len(raw)
            if total>MAX_CONFIG:
                raise ValueError("Configuration quota exceeded")
            decoded[name]=raw
        if self.apps:
            raise ValueError("Restore requires a new desktop")
        root=os.open(self.config,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        created_files=[]
        created_dirs=[]
        children_before=set(self.children)
        try:
            try:
                for name,raw in decoded.items():
                    parent=self.config_parent(root,name,create=True,created_dirs=created_dirs)
                    try:
                        basename=name.rsplit("/",1)[-1]
                        if preserve_existing:
                            try:
                                existing_fd=os.open(basename,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
                            except FileNotFoundError:
                                existing_fd=None
                            if existing_fd is not None:
                                try:
                                    info=os.fstat(existing_fd)
                                    if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
                                            or info.st_size>MAX_CONFIG):
                                        raise ValueError("Unsafe existing desktop configuration")
                                    # Existing rootfs configuration is authoritative.
                                finally:
                                    os.close(existing_fd)
                                continue
                        fd=os.open(basename,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=parent)
                        created_files.append(name)
                        with os.fdopen(fd,"wb") as stream:
                            stream.write(raw)
                    finally:
                        os.close(parent)
                # Relaunch only fixed allowlisted apps, then restore visible
                # window geometry/focus. No command line, shell history or
                # unsaved process memory is replayed.
                for app in apps:
                    self.open_app(app)
                self.restore_window_layout(windows,active_app)
            except BaseException:
                # Stop only processes created by this restore attempt. The X
                # server/window manager belong to the desktop lifetime.
                for process in reversed(list(self.children)):
                    if process in children_before:
                        continue
                    try:
                        if process.poll() is None:
                            process.terminate()
                            try:
                                process.wait(timeout=1)
                            except subprocess.TimeoutExpired:
                                process.kill()
                                process.wait(timeout=1)
                    except Exception:
                        pass
                    if process in self.apps:
                        self.apps.remove(process)
                    self.app_names.pop(process.pid,None)
                    self.children.remove(process)
                # Remove only files/directories created by this restore. Never
                # overwrite or delete a pre-existing configuration path.
                for name in reversed(created_files):
                    try:
                        parent=self.config_parent(root,name)
                        try:
                            os.unlink(name.rsplit("/",1)[-1],dir_fd=parent)
                        finally:
                            os.close(parent)
                    except OSError:
                        pass
                for name in reversed(created_dirs):
                    try:
                        parent=self.config_parent(root,name)
                        try:
                            os.rmdir(name.rsplit("/",1)[-1],dir_fd=parent)
                        finally:
                            os.close(parent)
                    except OSError:
                        pass
                raise
        finally:
            os.close(root)

    def command(self,request):
        if not isinstance(request,dict) or not isinstance(request.get("action"),str):
            raise ValueError("Invalid desktop request")
        action=request["action"]
        self.last_error_stage=action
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
        environment=None
        if action=="save_workspace" and not args:
            workspace=self.export_workspace()
            environment=self.export_environment()
        elif action=="restore_environment" and set(args)=={"environment"}:
            self.import_environment(args["environment"],preserve_existing=True)
        elif action=="restore_workspace" and set(args) in ({"files"},{"files","environment"}):
            created=[]
            folders_were_ready=bool(getattr(self,"user_folders_ready",False))
            try:
                self.last_error_stage="restore_workspace.import"
                created=self.import_workspace(args["files"])
                self.last_error_stage="restore_workspace.user_folders"
                self.ensure_user_folders()
                if "environment" in args:
                    self.last_error_stage="restore_workspace.environment"
                    self.import_environment(args["environment"],preserve_existing=True)
            except BaseException as restore_error:
                cleanup_errors=[]
                try:
                    self.rollback_workspace_entries(created)
                except BaseException as cleanup_error:
                    cleanup_errors.append(cleanup_error)
                if not folders_were_ready:
                    try:
                        self.rollback_user_folders()
                    except BaseException as cleanup_error:
                        cleanup_errors.append(cleanup_error)
                if cleanup_errors:
                    raise RuntimeError(
                        "Desktop restore failed and rollback was incomplete: "+str(cleanup_errors[0])
                    ) from restore_error
                raise
        elif action in {"start","observe","frame"} and not args:
            if action=="start":
                self.ensure_user_folders()
        elif action=="open_app" and set(args)=={"app"} and args["app"] in APPS:
            self.open_app(args["app"])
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
                "frame":self.screenshot(),**({"workspace":workspace,"environment":environment} if workspace is not None else {})}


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
            except (ValueError,OSError) as error:
                if isinstance(request,dict) and request.get("action")=="save_workspace":
                    result={"ok":False,"status":422,"workspace_rejected":True,
                            "error_type":type(error).__name__,"error_stage":getattr(desktop,"last_error_stage","unknown")}
                else:
                    result={"ok":False,"status":502,"error_type":type(error).__name__,"error_stage":getattr(desktop,"last_error_stage","unknown")}
            except Exception as error:
                # Expose only a bounded exception class over private IPC; never
                # serialize file paths, workspace content, tokens or raw errors.
                result={"ok":False,"status":502,"error_type":type(error).__name__}
            print(json.dumps(result,ensure_ascii=True,separators=(",",":")),flush=True)
    finally:
        desktop.close()


if __name__=="__main__":
    if sys.argv[1:]==["--wm-ready-frame"]:
        print(wm_ready_frame(),flush=True)
    else:
        main()
