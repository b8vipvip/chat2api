#!/usr/bin/env python3
"""Explicit foreground Dot device pairing and heartbeat; no remote commands."""
import argparse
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


def main():
    parser=argparse.ArgumentParser(description="Authorize a local Dot device for foreground heartbeat only")
    parser.add_argument("--server",required=True)
    parser.add_argument("--name",required=True)
    args=parser.parse_args()
    origin=server_origin(args.server)
    opener=urllib.request.build_opener(NoRedirect(),urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    code=getpass.getpass("One-time pairing code: ").strip()
    if not re.fullmatch(r"[0-9a-f]{64}",code):
        raise SystemExit("Invalid pairing code")
    try:
        paired=post(opener,origin,"/api/dot-local/v1/pair",{"code":code,"name":args.name})
    except (urllib.error.URLError,ValueError):
        raise SystemExit("Pairing failed")
    finally:
        code=""
    device_id=paired.get("id","")
    token=paired.get("token","")
    if not re.fullmatch(r"[0-9a-f]{32}",device_id) or not re.fullmatch(r"[0-9a-f]{64}",token):
        raise SystemExit("Invalid pairing response")
    paired.clear()
    print("Paired. Heartbeat only; Ctrl+C to stop. Revoke from Dot web page.")
    try:
        while True:
            try:
                response=post(opener,origin,"/api/dot-local/v1/devices/"+device_id+"/heartbeat",token=token)
                if response.get("ok") is not True or response.get("expires_in",0)<=0:
                    break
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
