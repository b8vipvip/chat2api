#!/usr/bin/env python3
"""Foreground Dot pairing and locally approved bounded requests."""
import argparse
import base64
import hashlib
import io
from pathlib import Path
import stat
import os
import getpass
import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import re
import sys
import uuid
import platform


LOCAL_PREVIEW_FPS=10
LOCAL_PREVIEW_DURATION_SECONDS=30*60
LOCAL_PREVIEW_MAX_FRAMES=LOCAL_PREVIEW_FPS*LOCAL_PREVIEW_DURATION_SECONDS
LOCAL_JOB_COMPLETION_GRACE_SECONDS=115
LOCAL_DEVICE_POLL_INTERVAL_SECONDS=5
LOCAL_DEVICE_MAX_BACKOFF_SECONDS=60


def local_device_poll_delay(previous,failed):
    if not failed:
        return LOCAL_DEVICE_POLL_INTERVAL_SECONDS
    return min(LOCAL_DEVICE_MAX_BACKOFF_SECONDS,
               max(LOCAL_DEVICE_POLL_INTERVAL_SECONDS,int(previous)*2))


def completion_window_seconds(action):
    # Preview uploads renew the server-side claim for every accepted frame;
    # unlike one-shot requests, a valid preview may run for the full 30 minutes.
    return (LOCAL_PREVIEW_DURATION_SECONDS+LOCAL_JOB_COMPLETION_GRACE_SECONDS
            if action=="preview" else LOCAL_JOB_COMPLETION_GRACE_SECONDS)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def server_origin(value):
    parts=urllib.parse.urlsplit(value)
    if (parts.scheme!="https" or not parts.hostname or parts.username or parts.password
            or parts.path not in ("","/") or parts.query or parts.fragment):
        raise ValueError("Use an HTTPS server origin without credentials or path")
    return value.rstrip("/")


def post(opener, origin, path, payload=None, token=None):
    headers={"Accept":"application/json","Content-Type":"application/json"}
    if token:
        headers["Authorization"]="Bearer "+token
    body=json.dumps(payload if payload is not None else {}).encode()
    request=urllib.request.Request(origin+path,data=body,headers=headers,method="POST")
    with opener.open(request,timeout=15) as reply:
        raw=reply.read(8193)
        if len(raw)>8192:
            raise ValueError("Oversized response")
        return json.loads(raw)


def check_device_claim(opener, origin, endpoint, claim, token):
    receipt=post(opener,origin,endpoint+"/check",{"claim":claim},token)
    if not isinstance(receipt,dict) or receipt.get("ok") is not True:
        raise ValueError("Device claim check did not acknowledge authorization")


def default_config_path():
    if os.name=="nt":
        base=Path(os.environ.get("APPDATA") or (Path.home()/"AppData"/"Roaming"))
        return base/"Chat2API"/"Dot"/"local-device.bin"
    return Path.home()/".config"/"chat2api"/"dot-local-device.json"


def _dpapi_transform(data, protect):
    if os.name!="nt":
        raise RuntimeError("Windows DPAPI is unavailable")
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_=[("cbData",wintypes.DWORD),("pbData",ctypes.POINTER(ctypes.c_byte))]

    buffer=ctypes.create_string_buffer(data,len(data))
    source=DATA_BLOB(len(data),ctypes.cast(buffer,ctypes.POINTER(ctypes.c_byte)))
    output=DATA_BLOB()
    crypt32=ctypes.WinDLL("crypt32",use_last_error=True)
    kernel32=ctypes.WinDLL("kernel32",use_last_error=True)
    flags=0x1  # CRYPTPROTECT_UI_FORBIDDEN
    description=None
    kernel32.LocalFree.argtypes=[wintypes.HLOCAL]
    kernel32.LocalFree.restype=wintypes.HLOCAL
    if protect:
        crypt32.CryptProtectData.argtypes=[
            ctypes.POINTER(DATA_BLOB),wintypes.LPCWSTR,ctypes.POINTER(DATA_BLOB),
            wintypes.LPVOID,wintypes.LPVOID,wintypes.DWORD,ctypes.POINTER(DATA_BLOB)]
        crypt32.CryptProtectData.restype=wintypes.BOOL
        ok=crypt32.CryptProtectData(ctypes.byref(source),"Chat2API Dot local device",
                                    None,None,None,flags,ctypes.byref(output))
    else:
        description=wintypes.LPWSTR()
        crypt32.CryptUnprotectData.argtypes=[
            ctypes.POINTER(DATA_BLOB),ctypes.POINTER(wintypes.LPWSTR),ctypes.POINTER(DATA_BLOB),
            wintypes.LPVOID,wintypes.LPVOID,wintypes.DWORD,ctypes.POINTER(DATA_BLOB)]
        crypt32.CryptUnprotectData.restype=wintypes.BOOL
        ok=crypt32.CryptUnprotectData(ctypes.byref(source),ctypes.byref(description),
                                      None,None,None,flags,ctypes.byref(output))
    if not ok:
        if description:
            kernel32.LocalFree(description)
        raise OSError(ctypes.get_last_error(),"Windows could not protect the local device token")
    try:
        return ctypes.string_at(output.pbData,output.cbData)
    finally:
        if output.pbData:
            kernel32.LocalFree(output.pbData)
        if description:
            kernel32.LocalFree(description)


def _device_config_path(value):
    path=Path(value).expanduser()
    if not path.is_absolute():
        path=Path(os.path.abspath(path))
    if path.name in {"",".",".."}:
        raise ValueError("Invalid local device config path")
    return path


def _open_device_config_parent(path,*,create):
    """Open the credential directory without traversing a POSIX symlink."""
    parent=path.parent
    if os.name=="nt":
        if create:
            parent.mkdir(parents=True,exist_ok=True)
        for candidate in reversed((parent,*parent.parents)):
            info=candidate.lstat()
            is_junction=getattr(candidate,"is_junction",None)
            if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                    or (callable(is_junction) and is_junction())):
                raise ValueError("Local device config directory cannot be a link")
        return None
    flags=os.O_RDONLY|os.O_DIRECTORY|getattr(os,"O_NOFOLLOW",0)
    fd=os.open(path.anchor or "/",flags)
    try:
        for component in parent.parts[1:]:
            if create:
                try:
                    os.mkdir(component,0o700,dir_fd=fd)
                except FileExistsError:
                    pass
            child=os.open(component,flags,dir_fd=fd)
            os.close(fd)
            fd=child
        info=os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid():
            raise ValueError("Unsafe local device config directory owner")
        if create:
            os.fchmod(fd,0o700)
        elif info.st_mode&0o077:
            raise ValueError("Unsafe local device config directory permissions")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _device_config_stat(path,parent_fd):
    if parent_fd is not None:
        return os.stat(path.name,dir_fd=parent_fd,follow_symlinks=False)
    return path.lstat()


def _device_config_unlink_temp(path,parent_fd,temp_name):
    if parent_fd is not None:
        try:
            os.unlink(temp_name,dir_fd=parent_fd)
        except FileNotFoundError:
            pass
    else:
        (path.parent/temp_name).unlink(missing_ok=True)


def save_device_config(path, config):
    path=_device_config_path(path)
    server=server_origin(str(config.get("server") or ""))
    device_id=str(config.get("id") or "")
    token=str(config.get("token") or "")
    name=str(config.get("name") or "")
    if (not re.fullmatch(r"[0-9a-f]{32}",device_id)
            or not re.fullmatch(r"[0-9a-f]{64}",token)
            or not 1<=len(name)<=80 or any(ord(ch)<32 or ord(ch)==127 for ch in name)):
        raise ValueError("Invalid local device config")
    payload=json.dumps({"version":1,"server":server,"id":device_id,
                        "token":token,"name":name,"protocol":2},
                       ensure_ascii=True,separators=(",",":")).encode("utf-8")
    if os.name=="nt":
        stored=b"CHAT2API-DOT-LOCAL-1\ndpapi\n"+base64.b64encode(_dpapi_transform(payload,True))
    else:
        stored=b"CHAT2API-DOT-LOCAL-1\nplain\n"+payload
    parent_fd=_open_device_config_parent(path,create=True)
    temp_name=path.name+"."+uuid.uuid4().hex+".tmp"
    try:
        try:
            existing=_device_config_stat(path,parent_fd)
        except FileNotFoundError:
            existing=None
        if existing is not None and (not stat.S_ISREG(existing.st_mode) or existing.st_nlink!=1):
            raise ValueError("Refusing to replace an unsafe local device config")
        flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,"O_NOFOLLOW",0)
        if os.name=="nt":
            fd=os.open(path.parent/temp_name,flags,0o600)
        else:
            fd=os.open(temp_name,flags,0o600,dir_fd=parent_fd)
        with os.fdopen(fd,"wb") as target:
            target.write(stored)
            target.flush()
            os.fsync(target.fileno())
        if os.name=="nt":
            os.replace(path.parent/temp_name,path)
        else:
            os.replace(temp_name,path.name,src_dir_fd=parent_fd,dst_dir_fd=parent_fd)
            os.fsync(parent_fd)
    finally:
        _device_config_unlink_temp(path,parent_fd,temp_name)
        if parent_fd is not None:
            os.close(parent_fd)


def load_device_config(path):
    path=_device_config_path(path)
    parent_fd=_open_device_config_parent(path,create=False)
    fd=None
    try:
        before=_device_config_stat(path,parent_fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or before.st_size>8192
                or (os.name!="nt" and before.st_mode&0o077)):
            raise ValueError("Unsafe local device config permissions")
        flags=os.O_RDONLY|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0)
        fd=os.open(path.name if parent_fd is not None else os.fspath(path),flags,
                   **({"dir_fd":parent_fd} if parent_fd is not None else {}))
        opened=os.fstat(fd)
        current=_device_config_stat(path,parent_fd)
        identity=lambda row:(row.st_dev,row.st_ino)
        signature=lambda row:(row.st_size,row.st_mtime_ns,row.st_ctime_ns)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink!=1
                or not stat.S_ISREG(current.st_mode) or current.st_nlink!=1
                or before.st_size!=opened.st_size or opened.st_size!=current.st_size
                or (os.name!="nt" and (
                    identity(before)!=identity(opened) or identity(opened)!=identity(current)
                    or signature(before)!=signature(opened) or signature(opened)!=signature(current)
                ))
                or (os.name=="nt" and before.st_ino and opened.st_ino and current.st_ino
                    and not (before.st_ino==opened.st_ino==current.st_ino))
                or (os.name!="nt" and opened.st_mode&0o077)):
            raise ValueError("Unsafe local device config changed while opening")
        with os.fdopen(os.dup(fd),"rb") as source:
            raw=source.read(8193)
        after=os.fstat(fd)
        if len(raw)!=opened.st_size or len(raw)>8192 or signature(opened)!=signature(after):
            raise ValueError("Local device config changed while reading")
    finally:
        if fd is not None:
            os.close(fd)
        if parent_fd is not None:
            os.close(parent_fd)
    parts=raw.split(b"\n",2)
    if len(parts)!=3 or parts[0]!=b"CHAT2API-DOT-LOCAL-1":
        raise ValueError("Unsupported local device config format")
    if parts[1]==b"dpapi" and os.name=="nt":
        payload=_dpapi_transform(base64.b64decode(parts[2],validate=True),False)
    elif parts[1]==b"plain" and os.name!="nt":
        payload=parts[2]
    else:
        raise ValueError("Local device config protection does not match this operating system")
    value=json.loads(payload.decode("utf-8"))
    if not isinstance(value,dict) or value.get("version")!=1 or value.get("protocol")!=2:
        raise ValueError("Unsupported local device config")
    value["server"]=server_origin(str(value.get("server") or ""))
    if (not re.fullmatch(r"[0-9a-f]{32}",str(value.get("id") or ""))
            or not re.fullmatch(r"[0-9a-f]{64}",str(value.get("token") or ""))
            or not isinstance(value.get("name"),str) or not 1<=len(value["name"])<=80):
        raise ValueError("Invalid saved local device authorization")
    return value


def forget_device_config(path):
    path=_device_config_path(path)
    try:
        parent_fd=_open_device_config_parent(path,create=False)
    except FileNotFoundError:
        return False
    try:
        try:
            info=_device_config_stat(path,parent_fd)
        except FileNotFoundError:
            return False
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
            raise ValueError("Refusing to remove an unsafe local device config")
        if parent_fd is not None:
            os.unlink(path.name,dir_fd=parent_fd)
            os.fsync(parent_fd)
        else:
            path.unlink()
        return True
    finally:
        if parent_fd is not None:
            os.close(parent_fd)


def capture_frame():
    from PIL import Image, ImageGrab
    source=ImageGrab.grab().convert("RGB")
    screen_size=source.size
    scale=min(800/source.width,450/source.height)
    width=max(1,round(source.width*scale))
    height=max(1,round(source.height*scale))
    resized=source.resize((width,height),Image.Resampling.LANCZOS)
    canvas=Image.new("RGB",(800,450),(0,0,0))
    canvas.paste(resized,((800-width)//2,(450-height)//2))
    pixel_sha256=hashlib.sha256(canvas.tobytes()).hexdigest()
    out=io.BytesIO()
    canvas.save(out,format="JPEG",quality=65)
    data=out.getvalue()
    if len(data)>120000:
        raise ValueError("Image too large")
    return base64.b64encode(data).decode("ascii"),pixel_sha256,screen_size


def capture_jpeg():
    return capture_frame()[0]


def map_frame_coordinates(x,y,screen_size):
    screen_width,screen_height=screen_size
    scale=min(800/screen_width,450/screen_height)
    width=max(1,round(screen_width*scale))
    height=max(1,round(screen_height*scale))
    left=(800-width)//2
    top=(450-height)//2
    if not left<=x<left+width or not top<=y<top+height:
        raise ValueError("Target is outside the visible screen area")
    return (round((x-left)*screen_width/width),round((y-top)*screen_height/height))


def read_selected_text(path, check, confirm):
    """Read one explicitly selected regular file without following a raced symlink."""
    selected=Path(path).expanduser()
    check()
    before=selected.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("Not a regular file")
    flags=os.O_RDONLY|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0)
    fd=os.open(os.fspath(selected),flags)
    try:
        opened=os.fstat(fd)
        current=selected.lstat()
        identity=lambda row:(row.st_dev,row.st_ino)
        signature=lambda row:(row.st_size,row.st_mtime_ns,row.st_ctime_ns)
        if (not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(current.st_mode)
                or identity(before)!=identity(opened) or identity(opened)!=identity(current)):
            raise ValueError("Selected file changed while opening")
        if not before.st_ino or not opened.st_ino or not current.st_ino:
            raise ValueError("Filesystem cannot verify selected file identity")
        if before.st_nlink!=1 or opened.st_nlink!=1 or current.st_nlink!=1:
            raise ValueError("Hard-linked files cannot be shared")
        # Windows lstat/fstat timestamp representations can differ even
        # for the same stable file handle. Identity is checked across the
        # path/open boundary; same-handle metadata is compared after reading.
        if os.name!="nt" and signature(before)!=signature(opened):
            raise ValueError("Selected file changed while opening")
        check()
        with os.fdopen(os.dup(fd),"rb") as source:
            raw=source.read(8193)
        after=os.fstat(fd)
        current_after=selected.lstat()
        if (signature(opened)!=signature(after) or identity(after)!=identity(current_after)
                or (os.name!="nt" and signature(after)!=signature(current_after))):
            raise ValueError("Selected file changed while reading")
    finally:
        os.close(fd)
    if len(raw)>8192 or b"\x00" in raw:
        raise ValueError("Text too large or binary")
    text=raw.decode("utf-8")
    if not confirm():
        return "denied","",""
    return "completed",text,""

def execute_local_job(job, check, upload, *, allow_input=False):
    action=job.get("action")
    if action not in ("screenshot","read_text","preview","click_once","navigation_key"):
        return "denied","",""
    arguments=job.get("arguments") or {}
    agent_input=bool(job.get("share_with_model"))
    if action in ("click_once","navigation_key"):
        if not allow_input or (agent_input and not arguments) or (not agent_input and arguments):
            return "denied","",""
    elif arguments:
        return "denied","",""
    print("Dot request:",action,". Results are sent to the paired account.")
    if agent_input:
        print("The result will also be sent to the Worker model for this Dot task.")
    if action=="preview":
        print("Screen preview: up to 10 FPS for at most 30 minutes or 64 MiB uploaded; visible to the paired account. Ctrl+C stops.")
    if input("Approve this specific request? Type YES: ").strip()!="YES":
        return "denied","",""
    try:
        if action in ("click_once","navigation_key"):
            import pyautogui
            pyautogui.FAILSAFE=True
            if agent_input:
                check()
                current_data,current_hash,screen_size=capture_frame()
                expected=arguments.get("frame_sha256")
                if not isinstance(expected,str) or current_hash!=expected:
                    print("The local screen changed since the model saw it; no input was sent.")
                    return "denied","",""
                if tuple(pyautogui.size())!=tuple(screen_size):
                    print("Screen geometry changed; no input was sent.")
                    return "denied","",""
                if action=="click_once":
                    if set(arguments)!={"x","y","frame_sha256"}:
                        return "denied","",""
                    x,y=arguments["x"],arguments["y"]
                    px,py=map_frame_coordinates(x,y,screen_size)
                    print(f"Model proposes one click at screenshot coordinate ({x},{y}), mapped to local ({px},{py}).")
                else:
                    if set(arguments)!={"key","frame_sha256"}:
                        return "denied","",""
                    key=arguments["key"]
                    keymap={"tab":"tab","enter":"enter","escape":"esc","backspace":"backspace",
                            "delete":"delete","up":"up","down":"down","left":"left","right":"right",
                            "home":"home","end":"end","pageup":"pageup","pagedown":"pagedown","space":"space"}
                    if key not in keymap:
                        return "denied","",""
                    key=keymap[key]
                    print("Model proposes one navigation key:",key)
                print("Inspect the actual local screen. The target must still match the screenshot shown to the model.")
                if input("Approve this exact one-step input? Type YES: ").strip()!="YES":
                    return "denied","",""
                for seconds in range(3,0,-1):
                    print(seconds,flush=True)
                    time.sleep(1)
                check()
                _,second_hash,second_size=capture_frame()
                if second_hash!=expected or tuple(second_size)!=tuple(screen_size) or tuple(pyautogui.size())!=tuple(screen_size):
                    print("The local screen changed before execution; no input was sent.")
                    return "denied","",""
                if action=="click_once":
                    pyautogui.moveTo(px,py,duration=0.1)
                    # Moving can open a hover menu, change the target or outlive
                    # authorization. Revalidate the same claim and frame after
                    # this side effect, before sending the irreversible click.
                    try:
                        check()
                        _,moved_hash,moved_size=capture_frame()
                        if (moved_hash!=expected or tuple(moved_size)!=tuple(screen_size)
                                or tuple(pyautogui.size())!=tuple(screen_size)
                                or tuple(pyautogui.position())!=(px,py)):
                            print("Pointer moved, but the local screen or target changed; click was not sent.")
                            return "denied","",""
                    except Exception:
                        print("Pointer moved, but authorization or screen verification failed; click was not sent.")
                        return "failed","",""
                    pyautogui.click()
                else:
                    pyautogui.press(key)
                # Agent-owned input returns a new, pixel-hashed screenshot so
                # the next bounded action is planned from the post-action UI.
                if agent_input:
                    check()
                    time.sleep(0.15)
                    post_data,post_hash,post_size=capture_frame()
                    if tuple(post_size)!=tuple(screen_size) or not post_hash:
                        raise ValueError("Post-action screen geometry changed")
                    check()
                    return "completed",post_data,post_hash
                return "completed","",""
            # Non-Agent manual requests retain local target/key selection.
            key=""
            if action=="navigation_key":
                key=input("Choose local navigation key (up/down/left/right/pageup/pagedown/escape): ").strip().lower()
                if key not in ("up","down","left","right","pageup","pagedown","escape"):
                    return "denied","",""
            print("Choose the foreground target now. One action in 5 seconds. Move pointer to a screen corner to abort.")
            for seconds in range(5,0,-1):
                print(seconds,flush=True)
                time.sleep(1)
            check()
            if action=="click_once":
                pyautogui.click()
            else:
                pyautogui.press(key)
            return "completed","",""
        if action=="screenshot":
            check()
            data,pixel_sha256,_=capture_frame()
            return "completed",data,pixel_sha256
        if action=="preview":
            started=time.monotonic()
            sent_frames=0
            try:
                for sequence in range(1,LOCAL_PREVIEW_MAX_FRAMES+1):
                    if time.monotonic()-started>=LOCAL_PREVIEW_DURATION_SECONDS:
                        break
                    check()
                    upload(sequence,capture_jpeg())
                    sent_frames=sequence
                    next_frame_at=started+sequence/LOCAL_PREVIEW_FPS
                    delay=next_frame_at-time.monotonic()
                    if delay>0:
                        time.sleep(delay)
            except KeyboardInterrupt:
                print("Preview stopped by local user.")
                return ("completed" if sent_frames else "failed"),"",""
            return "completed","",""
        path=input("Enter the local text file you explicitly choose to share: ").strip()
        return read_selected_text(
            path,check,
            lambda: input("Share the selected file contents with the paired account? Type YES: ").strip()=="YES",
        )
    except Exception:
        if action in ("click_once","navigation_key"):
            print("Local input outcome is uncertain; inspect the screen before retrying.")
        elif action=="preview":
            print("Preview stopped; previously accepted frames may remain until server lease cleanup.")
        else:
            print("Local request failed; no successful result was returned.")
        return "failed","",""


def main():
    parser=argparse.ArgumentParser(description="Authorize a local Dot device; each request needs local confirmation")
    parser.add_argument("--server",help="HTTPS Chat2API server origin; optional after the first pairing")
    parser.add_argument("--name",help="Device display name; defaults to the computer name on first pairing")
    parser.add_argument("--config",help="Path to the protected local device credential file")
    parser.add_argument("--allow-input",action="store_true",help="Allow individually confirmed local navigation/click requests")
    parser.add_argument("--re-pair",action="store_true",help="Create a new pairing and replace the saved local credential")
    parser.add_argument("--forget",action="store_true",help="Remove the local credential only; revoke the device in Dot settings separately")
    args=parser.parse_args()
    config_path=Path(args.config).expanduser() if args.config else default_config_path()
    if args.forget:
        removed=forget_device_config(config_path)
        print("Local credential removed." if removed else "No local credential was present.")
        print("This does not revoke the server-side device; revoke it in Dot settings.")
        return
    saved=None
    if not args.re_pair:
        try:
            saved=load_device_config(config_path)
        except FileNotFoundError:
            saved=None
        except (OSError,ValueError) as error:
            raise SystemExit("Saved local device credential is unavailable; use --forget then pair again: "+str(error))
    if saved:
        origin=server_origin(args.server or saved["server"])
        if origin!=saved["server"]:
            raise SystemExit("The saved pairing belongs to another server; use --re-pair to replace it.")
        if args.name and args.name!=saved["name"]:
            raise SystemExit("The saved pairing uses another device name; omit --name or use --re-pair.")
        device_id=saved["id"]
        token=saved["token"]
        print("Using the saved protected pairing for",saved["name"]+".")
    else:
        if not args.server:
            parser.error("--server is required for the first pairing")
        origin=server_origin(args.server)
        name=(args.name or platform.node() or "Local device").strip()
        if not 1<=len(name)<=80 or any(ord(ch)<32 or ord(ch)==127 for ch in name):
            parser.error("--name must contain 1 to 80 printable characters")
        opener=urllib.request.build_opener(NoRedirect(),urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        code=getpass.getpass("One-time pairing code: ").strip()
        if not re.fullmatch(r"[0-9a-f]{64}",code):
            raise SystemExit("Invalid pairing code")
        try:
            paired=post(opener,origin,"/api/dot-local/v1/pair",{"code":code,"name":name,"protocol":2})
        except (urllib.error.URLError,ValueError):
            raise SystemExit("Pairing failed")
        finally:
            code=""
        device_id=paired.get("id","")
        token=paired.get("token","")
        if not re.fullmatch(r"[0-9a-f]{32}",device_id) or not re.fullmatch(r"[0-9a-f]{64}",token):
            raise SystemExit("Invalid pairing response")
        try:
            save_device_config(config_path,{"server":origin,"name":name,"id":device_id,"token":token})
            print("Pairing saved in the OS-protected local credential store.")
        except (OSError,ValueError,RuntimeError) as error:
            print("WARNING: pairing succeeded but the local credential could not be saved: "+str(error),file=sys.stderr)
            print("The token exists only in memory for this run. Revoke this device in Dot settings before re-pairing.",file=sys.stderr)
        paired.clear()
    opener=urllib.request.build_opener(NoRedirect(),urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    print("Connected. Each request needs local confirmation. Ctrl+C to stop.")
    poll_delay=LOCAL_DEVICE_POLL_INTERVAL_SECONDS
    try:
        while True:
            failed=False
            try:
                response=post(opener,origin,"/api/dot-local/v1/devices/"+device_id+"/heartbeat",token=token)
                if response.get("ok") is not True or response.get("expires_in",0)<=0:
                    break
                target="/api/dot-local/v1/devices/"+device_id
                job=post(opener,origin,target+"/claim",token=token).get("job")
                if isinstance(job,dict):
                    job_id=job.get("id","")
                    claim=job.get("claim","")
                    if not re.fullmatch(r"[0-9a-f-]{36}",job_id) or not re.fullmatch(r"[0-9a-f]{64}",claim):
                        raise ValueError("Invalid job")
                    started=time.monotonic()
                    endpoint=target+"/jobs/"+job_id
                    def check():
                        check_device_claim(opener,origin,endpoint,claim,token)
                    def upload(sequence,data):
                        post(opener,origin,endpoint+"/preview",{"claim":claim,"sequence":sequence,"data":data},token)
                    status,data,frame_sha256=execute_local_job(job,check,upload,allow_input=args.allow_input)
                    if time.monotonic()-started<completion_window_seconds(job.get("action")):
                        payload={"claim":claim,"status":status,"data":data}
                        if frame_sha256:
                            payload["frame_sha256"]=frame_sha256
                        post(opener,origin,target+"/jobs/"+job_id,payload,token)
                    else:
                        print("Request expired; discarded result.")
            except urllib.error.HTTPError as error:
                if error.code in (401,403,404):
                    print("Authorization revoked, expired or disabled. Check Dot settings; use --forget before re-pairing.")
                    break
                print("Heartbeat unavailable; retrying.")
                failed=True
            except (urllib.error.URLError,TimeoutError,ValueError):
                print("Heartbeat unavailable; retrying.")
                failed=True
            poll_delay=local_device_poll_delay(poll_delay,failed)
            time.sleep(poll_delay)
    except KeyboardInterrupt:
        print("Disconnected.")
    finally:
        token=""


if __name__=="__main__":
    main()
