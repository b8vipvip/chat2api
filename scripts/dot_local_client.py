#!/usr/bin/env python3
"""Foreground Dot pairing and locally approved bounded read-only requests."""
import argparse
import base64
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


def capture_jpeg():
    from PIL import ImageGrab
    image=ImageGrab.grab()
    image.thumbnail((800,450))
    out=io.BytesIO()
    image.convert("RGB").save(out,format="JPEG",quality=65)
    data=out.getvalue()
    if len(data)>120000:
        raise ValueError("Image too large")
    return base64.b64encode(data).decode("ascii")


def execute_local_job(job, check, upload, *, allow_input=False):
    action=job.get("action")
    if action not in ("screenshot","read_text","preview","click_once","navigation_key"):
        return "denied",""
    if action in ("click_once","navigation_key") and (not allow_input or job.get("share_with_model")):
        return "denied",""
    # No remote path, command, coordinates, keystroke text or credential is accepted.
    print("Dot request:",action,". Results are sent to the paired account.")
    if job.get("share_with_model") is True:
        print("The result will also be sent to the Worker model for this Dot task.")
    if action=="preview":
        print("Screen preview: at most 8 images over 12 seconds, visible to the paired account. Ctrl+C stops.")
    if input("Approve this specific request? Type YES: ").strip()!="YES":
        return "denied",""
    try:
        if action in ("click_once","navigation_key"):
            # The local operator chooses the exact target and (if applicable)
            # navigation key. No remote coordinates or sequences are accepted.
            import pyautogui
            pyautogui.FAILSAFE=True
            key=""
            if action=="navigation_key":
                key=input("Choose local navigation key (up/down/left/right/pageup/pagedown/escape): ").strip().lower()
                if key not in ("up","down","left","right","pageup","pagedown","escape"):
                    return "denied",""
            print("Choose the foreground target now. For a click, move the pointer to the exact target. One action in 5 seconds. Move pointer to a screen corner to abort.")
            for seconds in range(5,0,-1):
                print(seconds,flush=True)
                time.sleep(1)
            check()
            if action=="click_once":
                pyautogui.click()
            else:
                pyautogui.press(key)
            return "completed",""
        if action=="screenshot":
            check()
            return "completed",capture_jpeg()
        if action=="preview":
            started=time.monotonic()
            for sequence in range(1,9):
                if time.monotonic()-started>=10:
                    break
                check()
                upload(sequence,capture_jpeg())
                if sequence<8:
                    time.sleep(1)
            # Keep the latest frame visible briefly before terminal erasure.
            time.sleep(1)
            return "completed",""
        path=Path(input("Enter the local text file you explicitly choose to share: ").strip()).expanduser()
        # Local human selects the path; remote request cannot supply it.
        if path.is_symlink() or not path.is_file():
            raise ValueError("Not a regular file")
        check()
        with path.open("rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError("Not a regular file")
            raw=source.read(8193)
        if len(raw)>8192 or b"\x00" in raw:
            raise ValueError("Text too large or binary")
        text=raw.decode("utf-8")
        if input("Share the selected file contents with the paired account? Type YES: ").strip()!="YES":
            return "denied",""
        return "completed",text
    except Exception:
        print("Local action failed; nothing uploaded.")
        return "failed",""


def main():
    parser=argparse.ArgumentParser(description="Authorize a local Dot device; each read-only request needs local approval")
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
                    status,data=execute_local_job(job,check,upload,allow_input=args.allow_input)
                    if time.monotonic()-started<115:
                        # A lost completion acknowledgement never triggers
                        # another capture or a duplicate upload.
                        post(opener,origin,target+"/jobs/"+job_id,
                             {"claim":claim,"status":status,"data":data},token)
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
