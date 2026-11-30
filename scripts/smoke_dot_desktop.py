"""Image packaging smoke, separate from production gVisor acceptance.

Run on a dedicated Docker host with a locally built trusted image.
CI uses runc explicitly ONLY to test packaging; production runner is runsc-only.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import selectors
import subprocess
import time
import uuid


def exchange(process, command):
    wire=(json.dumps(command,separators=(",",":"))+"\n").encode()
    deadline=time.monotonic()+30
    output=bytearray()
    offset=0
    while offset<len(wire):
        with selectors.DefaultSelector() as sel:
            sel.register(process.stdin,selectors.EVENT_WRITE)
            if not sel.select(max(0,deadline-time.monotonic())):
                raise TimeoutError("desktop smoke write timeout")
        offset+=os.write(process.stdin.fileno(),wire[offset:])
    while time.monotonic()<deadline:
        with selectors.DefaultSelector() as sel:
            sel.register(process.stdout,selectors.EVENT_READ)
            if not sel.select(max(0,deadline-time.monotonic())):
                raise TimeoutError("desktop smoke read timeout")
        data=os.read(process.stdout.fileno(),8192)
        if not data:
            raise RuntimeError("desktop exited during smoke")
        output.extend(data)
        if len(output)>16*1024*1024:
            raise RuntimeError("desktop smoke response exceeded budget")
        if b"\n" in output:
            line,_,extra=output.partition(b"\n")
            if extra:
                raise RuntimeError("unexpected IPC data")
            reply=json.loads(line)
            if reply.get("ok") is not True:
                raise RuntimeError("desktop smoke operation failed: "+str(command["action"]))
            frame=base64.b64decode(reply["frame"],validate=True)
            assert frame.startswith(b"\xff\xd8") and frame.endswith(b"\xff\xd9")
            assert len(frame)<=24000
            return reply
    raise TimeoutError("desktop smoke read deadline")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--image",required=True)
    parser.add_argument("--runtime",choices=("runc","runsc"),default="runsc")
    args=parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./:_@-]{0,240}",args.image):
        raise SystemExit("invalid trusted image reference")
    name="dot-smoke-"+uuid.uuid4().hex
    cmd=["docker","run","--rm","-i","--name",name,"--pull=never",
         "--runtime="+args.runtime,"--network=none","--read-only","--init",
         "--cap-drop=ALL","--security-opt=no-new-privileges","--user=65532:65532",
         "--pids-limit=128","--memory=512m","--memory-swap=512m","--cpus=1",
         "--ulimit=nofile=256:256","--ulimit=fsize=8388608:8388608",
         "--tmpfs","/tmp:rw,nosuid,nodev,noexec,size=96m,mode=1777","--env","HOME=/tmp",
         "--entrypoint","python3",args.image,"-I","-B","/opt/dot/desktop.py"]
    process=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE)
    try:
        os.set_blocking(process.stdin.fileno(),False)
        os.set_blocking(process.stdout.fileno(),False)
        files=[{"name":"project","directory":True},{"name":"project/.配置",
                "data":base64.b64encode(b"x"*(3*1024*1024)).decode("ascii")}]
        environment={"apps":["editor"],"config":[]}
        started=exchange(process,{"action":"restore_workspace","files":files,"environment":environment})
        assert started["data"][0]["width"]==800 and started["data"][0]["height"]==450
        saved=exchange(process,{"action":"save_workspace"})
        expected=files+[{"name":name,"directory":True} for name in
            ("Desktop","Documents","Downloads","Pictures","Music","Videos","Templates","Public")]
        assert sorted(saved["workspace"],key=lambda item:item["name"])==sorted(expected,key=lambda item:item["name"])
        assert "editor" in saved["environment"]["apps"]
        exchange(process,{"action":"frame"})
        print("Dot desktop image, X11 and workspace IPC smoke passed ("+args.runtime+")")
    finally:
        if process.stdin:
            process.stdin.close()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        subprocess.run(["docker","rm","-f",name],stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL,timeout=15,check=False)


if __name__=="__main__":
    main()
