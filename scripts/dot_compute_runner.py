#!/usr/bin/env python3
"""Operator-owned Unix socket service. Never mount a Docker socket in Web Chat.

Run only on a dedicated compute host/runtime with gVisor runsc installed.
Each request starts a fresh networkless sandbox, with fixed image digests and
no host mounts. The optional website fetch is independently bounded and pinned.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import os
import re
import selectors
import socket
import socketserver
import ssl
import sys
import fcntl
import stat
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

MAX_REQUEST = 16384
MAX_OUTPUT = 12000
MAX_HTML = 256 * 1024
POISONED = False
IMAGE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9./:_-]*@sha256:[0-9a-f]{64}$")


class Rejected(ValueError):
    pass


def configured_image(name):
    value = os.environ.get(name, "")
    if not IMAGE.fullmatch(value):
        raise Rejected("A fixed image digest is required")
    return value


def sandbox_command(name, image, browser=False):
    if not IMAGE.fullmatch(image) or not re.fullmatch(r"dot-[0-9a-f]{32}",name):
        raise Rejected("Invalid sandbox configuration")
    return [
        "docker","run","--rm","-i","--name",name,"--label","chat2api.dot.ephemeral=1",
        "--pull=never","--runtime=runsc","--network=none","--read-only","--init",
        "--stop-timeout=2",
        "--cap-drop=ALL","--security-opt=no-new-privileges",
        "--user=65532:65532","--pids-limit=128","--memory=512m","--memory-swap=512m",
        "--cpus=1","--ulimit=nofile=256:256","--ulimit=fsize=1048576:1048576",
        "--tmpfs","/tmp:rw,nosuid,nodev,noexec,size=96m,mode=1777",
        "--env","HOME=/tmp","--entrypoint","timeout",image,
        "--signal=KILL","30s","python3",
        *(["-I","-B","/opt/dot/browser.py"] if browser else ["-I","-B","-u","-"]),
    ]


def ensure_removed(name):
    global POISONED
    try:
        subprocess.run(["docker","rm","-f",name],stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL,timeout=10,check=False)
        remaining = subprocess.check_output(["docker","ps","-aq","--filter","name=^/"+name+"$"],
                                            timeout=10).strip()
        if remaining:
            raise RuntimeError("Container remains")
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        POISONED = True
        raise RuntimeError("Sandbox cleanup could not be verified") from exc


def run_sandbox(payload, image, browser=False):
    name = "dot-" + uuid.uuid4().hex
    cmd = sandbox_command(name,image,browser)
    output = bytearray()
    timed_out = False
    truncated = False
    with tempfile.TemporaryFile() as source:
        source.write(payload)
        source.seek(0)
        process = subprocess.Popen(cmd, stdin=source, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, close_fds=True)
        try:
            deadline = time.monotonic()+35
            with selectors.DefaultSelector() as sel:
                sel.register(process.stdout,selectors.EVENT_READ)
                while True:
                    remaining = deadline-time.monotonic()
                    if remaining <= 0 or not sel.select(remaining):
                        timed_out = True
                        break
                    chunk = os.read(process.stdout.fileno(),4096)
                    if not chunk:
                        break
                    output.extend(chunk[:MAX_OUTPUT-len(output)])
                    if len(output) >= MAX_OUTPUT:
                        truncated = True
                        break
            if not timed_out and not truncated:
                try:
                    process.wait(timeout=max(.1,deadline-time.monotonic()))
                except subprocess.TimeoutExpired:
                    timed_out = True
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            process.stdout.close()
            # Killing docker CLI alone does not stop the container.
            ensure_removed(name)
        return {"output":output.decode("utf-8","replace"),"exit_code":process.returncode,
                "timed_out":timed_out,"truncated":truncated}


def approved_url(raw, allow):
    if not isinstance(raw,str) or not 1 <= len(raw) <= 1800 or any(ord(c)<33 or ord(c)>126 for c in raw):
        raise Rejected("Invalid URL")
    parsed = urlsplit(raw)
    host = parsed.hostname
    if (parsed.scheme != "https" or not host or parsed.username is not None
            or parsed.password is not None or parsed.port not in (None,443)
            or parsed.fragment or host not in allow or not re.fullmatch(r"[a-z0-9.-]+",host)):
        raise Rejected("URL not in operator HTTPS allowlist")
    return parsed


def public_ip(raw):
    ip = ipaddress.ip_address(raw)
    if isinstance(ip,ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_link_local or ip.is_unspecified)


def public_addresses(host):
    rows = socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)
    addresses = sorted({row[4][0] for row in rows})
    if not addresses or any(not public_ip(ip) for ip in addresses):
        raise Rejected("Non-public DNS answer")
    return addresses


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, ip):
        super().__init__(host,443,timeout=8,context=ssl.create_default_context())
        self.ip = ip

    def connect(self):
        sock = socket.create_connection((self.ip,443),timeout=8)
        try:
            self.sock = self._context.wrap_socket(sock,server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def fetch_html(url):
    allow = {s.strip().lower() for s in os.environ.get("DOT_BROWSER_ALLOWED_HOSTS","").split(",") if s.strip()}
    parsed = approved_url(url,allow)
    ip = public_addresses(parsed.hostname)[0]
    conn = PinnedHTTPS(parsed.hostname,ip)
    try:
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        conn.request("GET",path,headers={"Accept":"text/html","Accept-Encoding":"identity",
                                         "User-Agent":"Chat2API-Dot-Snapshot/1","Connection":"close"})
        response = conn.getresponse()
        if response.status != 200 or response.getheader("Content-Encoding","identity").lower() != "identity":
            raise Rejected("Only direct 200 identity responses are supported")
        if response.getheader("Content-Type","").split(";")[0].strip().lower() != "text/html":
            raise Rejected("Only HTML is supported")
        result = bytearray()
        deadline = time.monotonic()+12
        while len(result) <= MAX_HTML:
            if time.monotonic() >= deadline:
                raise TimeoutError("HTML deadline")
            chunk = response.read1(min(16384,MAX_HTML+1-len(result)))
            if not chunk:
                break
            result.extend(chunk)
        if len(result)>MAX_HTML:
            raise Rejected("HTML exceeds snapshot limit")
        return bytes(result)
    finally:
        conn.close()


def handle(value):
    if POISONED:
        return {"ok":False,"status":503}
    if not isinstance(value,dict) or set(value)!={"provider","tool","arguments"}:
        raise Rejected("Invalid request")
    args = value["arguments"]
    if not isinstance(args,dict):
        raise Rejected("Invalid arguments")
    key = (value["provider"],value["tool"])
    if key == ("code","run_python") and set(args)=={"code"}:
        code = args["code"]
        if not isinstance(code,str) or not 1<=len(code.encode())<=4096:
            raise Rejected("Invalid code length")
        row = run_sandbox(code.encode(),configured_image("DOT_CODE_IMAGE"))
    elif key == ("browser","open_url") and set(args)=={"url"}:
        image = configured_image("DOT_BROWSER_IMAGE")
        # Overall deadline covers DNS and slow response headers.
        fetched = subprocess.run([sys.executable,__file__,"--fetch"],
                                 input=json.dumps(args["url"]).encode(),stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL,timeout=25,check=False)
        if fetched.returncode == 2:
            raise Rejected("Website snapshot rejected")
        if fetched.returncode or len(fetched.stdout)>MAX_HTML:
            raise RuntimeError("Website snapshot failed")
        page = fetched.stdout
        row = run_sandbox(page,image,browser=True)
        row["url"] = args["url"]
        row["mode"] = "offline_static_snapshot"
    else:
        raise Rejected("Unsupported tool")
    return {"ok":True,"data":[row]}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(5)
        try:
            raw = self.rfile.readline(MAX_REQUEST+1)
            if len(raw)>MAX_REQUEST or not raw.endswith(b"\n"):
                raise Rejected("Invalid message")
            result = handle(json.loads(raw))
        except (Rejected,ValueError,TypeError):
            result = {"ok":False,"status":422}
        except (TimeoutError,socket.timeout,subprocess.TimeoutExpired):
            result = {"ok":False,"status":504}
        except Exception:
            result = {"ok":False,"status":502}
        try:
            self.wfile.write(json.dumps(result,ensure_ascii=False).encode()+b"\n")
        except OSError:
            pass


def main():
    path = Path(os.environ["DOT_RUNNER_SOCKET"])
    if not path.is_absolute() or path.exists() or path.is_symlink():
        raise RuntimeError("Use an absent absolute socket in a private operator-owned directory")
    parent = path.parent.stat()
    if path.parent.is_symlink() or not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o002:
        raise RuntimeError("Unsafe socket directory")
    # Fail closed if gVisor isn't installed; never fall back to runc.
    runtimes = json.loads(subprocess.check_output(["docker","info","--format","{{json .Runtimes}}"],timeout=15))
    if "runsc" not in runtimes:
        raise RuntimeError("gVisor runsc runtime required")
    os.umask(0o117)
    # One runner per dedicated daemon. Reap labeled abandoned containers.
    fd = os.open(path.parent / ".dot-compute.lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        stale = subprocess.check_output(["docker","ps","-a","--filter",
            "label=chat2api.dot.ephemeral=1","--format","{{.Names}}"],timeout=15).decode().splitlines()
        for name in stale:
            if not re.fullmatch(r"dot-[0-9a-f]{32}",name):
                raise RuntimeError("Unexpected labeled container")
            ensure_removed(name)
        with socketserver.UnixStreamServer(str(path),Handler) as server:
            try:
                os.chmod(path,0o660)
                server.serve_forever()
            finally:
                path.unlink(missing_ok=True)
    finally:
        os.close(fd)


if __name__ == "__main__":
    if sys.argv[1:] == ["--fetch"]:
        try:
            url = json.loads(sys.stdin.buffer.read(MAX_REQUEST+1))
            sys.stdout.buffer.write(fetch_html(url))
        except (Rejected, ValueError):
            raise SystemExit(2)
        except Exception:
            raise SystemExit(1)
    else:
        main()
