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


LOCAL_PREVIEW_FPS=10
LOCAL_PREVIEW_DURATION_SECONDS=30*60
LOCAL_PREVIEW_MAX_FRAMES=LOCAL_PREVIEW_FPS*LOCAL_PREVIEW_DURATION_SECONDS
LOCAL_JOB_COMPLETION_GRACE_SECONDS=115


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
        if (not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(current.st_mode)
                or identity(before)!=identity(opened) or identity(opened)!=identity(current)):
            raise ValueError("Selected file changed while opening")
        # Require a real file identity on every platform. O_NOFOLLOW blocks
        # final-component symlinks where available; the inode comparison also
        # catches a regular-file replacement between lstat and open.
        if not before.st_ino or not opened.st_ino or not current.st_ino:
            raise ValueError("Filesystem cannot verify selected file identity")
        if before.st_nlink!=1 or opened.st_nlink!=1 or current.st_nlink!=1:
            raise ValueError("Hard-linked files cannot be shared")
        check()
        with os.fdopen(fd,"rb",closefd=False) as source:
            raw=source.read(8193)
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
    parser.add_argument("--server",required=True)
    parser.add_argument("--name",required=True)
    parser.add_argument("--allow-input",action="store_true",help="Allow individually confirmed local navigation/click requests")
    args=parser.parse_args()
    origin=server_origin(args.server)
    opener=urllib.request.build_opener(NoRedirect(),urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    code=getpass.getpass("One-time pairing code: ").strip()
    if not re.fullmatch(r"[0-9a-f]{64}",code):
        raise SystemExit("Invalid pairing code")
    try:
        paired=post(opener,origin,"/api/dot-local/v1/pair",{"code":code,"name":args.name,"protocol":2})
    except (urllib.error.URLError,ValueError):
        raise SystemExit("Pairing failed")
    finally:
        code=""
    device_id=paired.get("id","")
    token=paired.get("token","")
    if not re.fullmatch(r"[0-9a-f]{32}",device_id) or not re.fullmatch(r"[0-9a-f]{64}",token):
        raise SystemExit("Invalid pairing response")
    paired.clear()
    print("Paired. Each request needs local confirmation. Ctrl+C to stop.")
    try:
        while True:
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
                        post(opener,origin,endpoint+"/check",{"claim":claim},token)
                    def upload(sequence,data):
                        post(opener,origin,endpoint+"/preview",{"claim":claim,"sequence":sequence,"data":data},token)
                    status,data,frame_sha256=execute_local_job(job,check,upload,allow_input=args.allow_input)
                    if time.monotonic()-started<completion_window_seconds(job.get("action")):
                        # A lost completion acknowledgement never triggers
                        # another capture or a duplicate upload.
                        payload={"claim":claim,"status":status,"data":data}
                        if frame_sha256:
                            payload["frame_sha256"]=frame_sha256
                        post(opener,origin,target+"/jobs/"+job_id,payload,token)
                    else:
                        print("Request expired; discarded result.")
            except urllib.error.HTTPError as error:
                if error.code in (401,403,404):
                    print("Authorization revoked or expired.")
                    break
                print("Heartbeat unavailable; retrying.")
            except (urllib.error.URLError,TimeoutError,ValueError):
                print("Heartbeat unavailable; retrying.")
            time.sleep(30)
    except KeyboardInterrupt:
        print("Disconnected.")
    finally:
        token=""


if __name__=="__main__":
    main()
