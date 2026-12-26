#!/usr/bin/env python3
"""Operator-owned Unix socket service. Never mount a Docker socket in Web Chat.

Run only on a dedicated compute host/runtime with gVisor runsc installed.
Each request starts a fresh networkless sandbox, with fixed image digests and
no host mounts. The optional website fetch is independently bounded and pinned.
"""
from __future__ import annotations

import base64
import contextlib
import http.client
import hashlib
import ipaddress
import json
import os
import posixpath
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
import threading
import uuid
import unicodedata
from pathlib import Path
import hmac

# Package callers must share the same rootfs identities even if the
# scripts directory is first on sys.path. Direct host entry remains a
# sibling import; a file-spec loader with no sibling path may use the package.
if __package__:
    from . import dot_rootfs_checkpoint as rootfs_checkpoint
    from . import dot_rootfs_lifecycle as rootfs_lifecycle
    from . import dot_rootfs_runtime as rootfs_runtime
else:
    try:
        import dot_rootfs_checkpoint as rootfs_checkpoint
        import dot_rootfs_lifecycle as rootfs_lifecycle
        import dot_rootfs_runtime as rootfs_runtime
    except ModuleNotFoundError as exc:
        if exc.name not in {"dot_rootfs_checkpoint", "dot_rootfs_lifecycle", "dot_rootfs_runtime"}:
            raise
        from scripts import dot_rootfs_checkpoint as rootfs_checkpoint
        from scripts import dot_rootfs_lifecycle as rootfs_lifecycle
        from scripts import dot_rootfs_runtime as rootfs_runtime
from urllib.parse import urlsplit

MAX_REQUEST = 16384
MAX_OUTPUT = 12000
MAX_HTML = 256 * 1024
MAX_RESOURCE = 1536 * 1024
MAX_RESOURCE_COUNT = 48
MAX_RESOURCE_TOTAL = 8 * 1024 * 1024
MAX_SESSION_LINE = 2 * 1024 * 1024 + 128 * 1024
MAX_PROFILE_STATE = 512 * 1024
PROFILE_MAGIC = b'DOTP1'
MAX_SESSIONS = 2
SESSION_IDLE = 15 * 60
SESSION_LIFETIME = 4 * 60 * 60


def session_timeout_arg() -> str:
    """Keep the container process deadline aligned with the session reaper."""
    return f"{SESSION_LIFETIME}s"
SESSIONS = {}
DESKTOP_SESSIONS = {}
MAX_DESKTOP_IPC = 48 * 1024 * 1024
MAX_DESKTOP_WORKSPACE = 24 * 1024 * 1024
MAX_DESKTOP_FILES = 2048
MAX_DESKTOP_CHECKPOINTS_PER_OWNER = 8
MAX_DESKTOP_STORAGE = 256 * 1024 * 1024
# Checkpoint files share one quota directory across all desktop owners.
DESKTOP_CHECKPOINT_LOCK = threading.RLock()
DESKTOP_AUTOSAVE_INTERVAL = 60
DESKTOP_AUTOSAVE_LEASE = 90
DESKTOP_MAGIC = b'DOTD1'
DESKTOP_RETIRE_MAGIC = b'DOTX1'
DESKTOP_RETIRE_TTL = 24 * 60 * 60
POISONED = False
DESKTOP_ROOTFS_IMAGE_READY = False
DESKTOP_ROOTFS_RUNTIME_IDENTITY = None
IMAGE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9./:_-]*@sha256:[0-9a-f]{64}$")


class Rejected(ValueError):
    pass


class CheckpointCorrupt(Rejected):
    """A task-scoped encrypted checkpoint failed integrity or schema validation."""


class Cancelled(Exception):
    pass


class WorkspaceRejected(Rejected):
    """The read-only export was explicitly refused without changing the desktop."""


class SessionMissing(Rejected):
    """The runner confirms that this task has no live desktop session."""


def check_client(client):
    if client is not None:
        with selectors.DefaultSelector() as sel:
            sel.register(client,selectors.EVENT_READ)
            if sel.select(0):
                raise Cancelled()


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


def start_session_process(command,name,*,remove_on_setup_failure=True):
    """Start a long-lived sandbox and publish no session until its IPC pipes are ready."""
    process=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL,close_fds=True)
    try:
        os.set_blocking(process.stdin.fileno(),False)
        os.set_blocking(process.stdout.fileno(),False)
    except BaseException:
        try:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
        finally:
            try:
                process.stdin.close()
            finally:
                try:
                    process.stdout.close()
                finally:
                    # Killing the docker CLI alone does not guarantee removal
                    # of the named container if pipe setup failed.
                    if remove_on_setup_failure:
                        ensure_removed(name)
        raise
    return process


def run_sandbox(payload, image, browser=False, client=None):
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
                if client is not None:
                    sel.register(client,selectors.EVENT_READ)
                while True:
                    remaining = deadline-time.monotonic()
                    ready = sel.select(max(0,remaining))
                    if any(key.fileobj is client for key,_ in ready):
                        raise Cancelled()
                    if remaining <= 0 or not ready:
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
            try:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
            finally:
                try:
                    process.stdout.close()
                finally:
                    # Killing docker CLI alone does not stop the container;
                    # removal must still run if wait/pipe cleanup fails.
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


def fetch_resource(url, method, headers, budget, client=None, *, allow_post=False, body=None):
    """Fetch allowlisted HTTPS resources through DNS-pinned TLS."""
    check_client(client)
    if method not in {"GET","HEAD","OPTIONS"} and not (method=="POST" and allow_post):
        raise Rejected("Browser network writes are disabled")
    allow = {s.strip().lower() for s in os.environ.get("DOT_BROWSER_ALLOWED_HOSTS","").split(",") if s.strip()}
    parsed = approved_url(url,allow)
    if budget["count"] >= MAX_RESOURCE_COUNT or budget["bytes"] >= MAX_RESOURCE_TOTAL:
        raise Rejected("Browser resource budget exceeded")
    budget["count"] += 1
    ip = public_addresses(parsed.hostname)[0]
    conn = PinnedHTTPS(parsed.hostname,ip)
    conn.timeout = 6
    safe = {}
    allowed_headers = {"accept","accept-language","cookie","authorization","referer",
                       "origin","user-agent","range","x-requested-with",
                       "access-control-request-method","access-control-request-headers","content-type"}
    for key,value in (headers or {}).items():
        name = str(key).lower()
        value = str(value)
        if name in allowed_headers and len(value)<=4096 and not any(c in value for c in "\r\n"):
            if name == "referer":
                source = urlsplit(value).hostname
                if source and source.lower()!=parsed.hostname.lower():
                    continue
            if name == "origin":
                source = urlsplit(value).hostname
                if source and source.lower() not in allow:
                    continue
            if name == "authorization":
                referer = urlsplit(headers.get("referer","")).hostname
                if referer and referer.lower()!=parsed.hostname.lower():
                    continue
            safe[name] = value
    if method == "POST":
        content_type = (headers or {}).get("content-type","").split(";",1)[0].strip().lower()
        if not allow_post or not isinstance(body,bytes) or len(body)>65536 or content_type not in {"application/x-www-form-urlencoded","multipart/form-data","application/json"}:
            raise Rejected("Browser POST requires a one-time human login grant")
    elif body not in (None,b""):
        raise Rejected("Unexpected browser request body")
    safe["accept-encoding"] = "identity"
    safe["connection"] = "close"
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    try:
        if method == "POST":
            conn.request(method,path,body=body,headers=safe)
        else:
            conn.request(method,path,headers=safe)
        response = conn.getresponse()
        encoding = response.getheader("Content-Encoding","identity").lower()
        if encoding not in {"","identity"}:
            raise Rejected("Compressed upstream responses are not supported")
        length = response.getheader("Content-Length")
        if length and (not length.isdigit() or int(length)>MAX_RESOURCE):
            raise Rejected("Browser resource exceeds size limit")
        result = bytearray()
        deadline = time.monotonic()+8
        if method != "HEAD":
            while len(result)<=MAX_RESOURCE:
                check_client(client)
                if time.monotonic()>=deadline:
                    raise TimeoutError("Browser resource deadline")
                chunk = response.read1(min(16384,MAX_RESOURCE+1-len(result)))
                if not chunk:
                    break
                result.extend(chunk)
        if len(result)>MAX_RESOURCE or budget["bytes"]+len(result)>MAX_RESOURCE_TOTAL:
            raise Rejected("Browser resource byte limit")
        budget["bytes"] += len(result)
        out_headers = {}
        cookies = []
        for name,value in response.getheaders():
            key = name.lower()
            if key == "set-cookie":
                if len(value)<=4096 and len(cookies)<20:
                    cookies.append(value)
            elif key in {"content-type","cache-control","expires","last-modified","etag",
                         "location","content-security-policy","content-security-policy-report-only",
                         "x-content-type-options","referrer-policy","access-control-allow-origin",
                         "access-control-allow-credentials","access-control-allow-headers",
                         "access-control-allow-methods","access-control-expose-headers",
                         "access-control-max-age"} and len(value)<=4096:
                out_headers[key] = value
        return {"status":response.status,"headers":out_headers,"cookies":cookies,
                "body":base64.b64encode(result).decode("ascii")}
    finally:
        conn.close()


def desktop_session_lock(session):
    lock=session.get("io_lock")
    if lock is None:
        lock=threading.Lock()
        session["io_lock"]=lock
    return lock


def cancel_desktop_autosave(session):
    cancel=session.get("autosave_cancel")
    if cancel is not None:
        cancel.set()


def close_session(owner, *, sessions=None, lock_held=False, wait=True,
                  save_rootfs=False, preserve_on_save_failure=False, preserve_container=False):
    sessions = SESSIONS if sessions is None else sessions
    session = sessions.get(owner)
    if session is None:
        return True
    acquired=False
    lock=None
    if sessions is DESKTOP_SESSIONS:
        session["autosave"]=False
        cancel_desktop_autosave(session)
        lock=desktop_session_lock(session)
        if not lock_held:
            acquired=lock.acquire(timeout=2 if wait else 0)
            if not acquired:
                if wait:
                    raise TimeoutError("Desktop autosave did not stop")
                return False
    try:
        remove_container=not preserve_container
        if (sessions is DESKTOP_SESSIONS and save_rootfs
                and os.environ.get("DOT_DESKTOP_PERSISTENCE_ENABLED")=="1"
                and not desktop_task_retired(owner,session["task"])):
            try:
                save_desktop_session_locked(owner,session)
            except Exception:
                if not preserve_on_save_failure:
                    raise
                remove_container=False
        session=sessions.pop(owner,None)
        if session is None:
            return True
        proc = session["process"]
        try:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
        finally:
            try:
                proc.stdin.close()
            finally:
                try:
                    proc.stdout.close()
                finally:
                    if remove_container:
                        ensure_removed(session["name"])
        return remove_container
    finally:
        if acquired:
            lock.release()


def reap_sessions():
    now = time.monotonic()
    for owner,session in list(SESSIONS.items()):
        if (session["process"].poll() is not None or now-session["last"]>SESSION_IDLE
                or now-session["created"]>SESSION_LIFETIME):
            close_session(owner)
    for owner,session in list(DESKTOP_SESSIONS.items()):
        if (session["process"].poll() is not None or now-session["last"]>SESSION_IDLE
                or now-session["created"]>SESSION_LIFETIME):
            close_session(owner,sessions=DESKTOP_SESSIONS,wait=False,
                          save_rootfs=True,preserve_on_save_failure=True)


def profile_config(directory_var="DOT_BROWSER_STATE_DIR", key_var="DOT_BROWSER_STATE_KEY_FILE"):
    state_dir = os.environ.get(directory_var,"")
    key_file = os.environ.get(key_var,"")
    if not state_dir.startswith("/") or not key_file.startswith("/"):
        raise Rejected("Encrypted browser profile storage is not configured")
    directory = Path(state_dir)
    try:
        info = os.lstat(directory)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or directory.is_symlink()):
            raise Rejected("Unsafe browser profile directory permissions")
        fd = os.open(key_file,os.O_RDONLY|os.O_NOFOLLOW)
        try:
            key_info = os.fstat(fd)
            key = os.read(fd,33)
        finally:
            os.close(fd)
        if (not stat.S_ISREG(key_info.st_mode) or key_info.st_uid != os.getuid()
                or key_info.st_mode & 0o077 or key_info.st_size != 32 or len(key) != 32):
            raise Rejected("Unsafe browser profile key permissions")
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        return directory,key,AESGCM
    except (OSError,ImportError) as exc:
        raise Rejected("Encrypted browser profile storage is unavailable") from exc


def load_browser_profile(owner):
    directory,key,AESGCM = profile_config()
    path = directory/(owner+".bin")
    try:
        fd = os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > MAX_PROFILE_STATE+64):
            raise Rejected("Unsafe encrypted browser profile")
        encrypted = os.read(fd,MAX_PROFILE_STATE+65)
    finally:
        os.close(fd)
    if len(encrypted)<33 or encrypted[:5]!=PROFILE_MAGIC:
        raise Rejected("Invalid encrypted browser profile")
    try:
        plain = AESGCM(key).decrypt(encrypted[5:17],encrypted[17:],b"chat2api-dot-browser:"+owner.encode())
        if len(plain)>MAX_PROFILE_STATE:
            raise Rejected("Browser profile exceeds size limit")
        state = json.loads(plain)
        if not isinstance(state,dict) or not isinstance(state.get("cookies",[]),list) or not isinstance(state.get("origins",[]),list):
            raise Rejected("Invalid browser profile state")
        return state
    except Exception as exc:
        raise Rejected("Browser profile authentication failed; clear the profile to recover") from exc


def save_browser_profile(owner,state):
    directory,key,AESGCM = profile_config()
    plain = json.dumps(state,ensure_ascii=False,separators=(",",":")).encode()
    if len(plain)>MAX_PROFILE_STATE:
        raise Rejected("Browser profile exceeds encrypted storage limit")
    nonce = __import__("secrets").token_bytes(12)
    encrypted = PROFILE_MAGIC+nonce+AESGCM(key).encrypt(nonce,plain,b"chat2api-dot-browser:"+owner.encode())
    target = directory/(owner+".bin")
    try:
        old = os.lstat(target)
        if not stat.S_ISREG(old.st_mode) or old.st_uid != os.getuid() or old.st_mode & 0o077:
            raise Rejected("Unsafe browser profile target")
    except FileNotFoundError:
        pass
    temp = directory/("."+owner+"."+uuid.uuid4().hex+".tmp")
    fd = os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    try:
        view = memoryview(encrypted)
        while view:
            view = view[os.write(fd,view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.replace(temp,target)
        dir_fd = os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def clear_browser_profile(owner):
    raw_dir = os.environ.get("DOT_BROWSER_STATE_DIR","")
    if not raw_dir.startswith("/"):
        raise Rejected("Encrypted browser profile storage is not configured")
    directory = Path(raw_dir)
    info = os.lstat(directory)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077 or directory.is_symlink():
        raise Rejected("Unsafe browser profile directory permissions")
    target = directory/(owner+".bin")
    try:
        target_info = os.lstat(target)
        if not stat.S_ISREG(target_info.st_mode) or target_info.st_uid!=os.getuid():
            raise Rejected("Unsafe browser profile target")
        target.unlink()
    except FileNotFoundError:
        pass


def browser_checkpoint(owner, task, allow):
    """Return the last encrypted, task-bound safe GET checkpoint, never a replay."""
    state = load_browser_profile(owner)
    checkpoint = state.get("dot_checkpoint_v1") if isinstance(state, dict) else None
    if not isinstance(checkpoint, dict) or checkpoint.get("task") != task:
        raise Rejected("No recoverable checkpoint for this browser task")
    url = checkpoint.get("url")
    parsed = approved_url(url, allow)
    if parsed.query or parsed.fragment:
        raise Rejected("Browser checkpoint contains a non-recoverable URL")
    profile = dict(state)
    profile.pop("dot_checkpoint_v1", None)
    return url, profile


def add_browser_checkpoint(state, task, url, allow):
    # Only the trusted runner can attach task metadata. The child cannot
    # provide a checkpoint task ID or restore a URL outside the allowlist.
    state = dict(state)
    state.pop("dot_checkpoint_v1", None)
    if url:
        try:
            parsed = approved_url(url, allow)
            if not parsed.query and not parsed.fragment:
                state["dot_checkpoint_v1"] = {"task": task, "url": url}
                if len(json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode()) > MAX_PROFILE_STATE:
                    state.pop("dot_checkpoint_v1", None)
        except (Rejected, ValueError):
            pass
    return state


def session_command(owner, task, tool, args, client=None, *, manual=False):
    if not re.fullmatch(r"[0-9a-f]{64}",owner) or not re.fullmatch(r"[0-9a-f-]{36}",task):
        raise Rejected("Invalid session identity")
    if tool=="delete_task_session":
        if args:
            raise Rejected("Invalid browser task cleanup arguments")
        reap_sessions()
        session=SESSIONS.get(owner)
        if session is not None and session["task"]==task:
            close_session(owner)
        # If profile storage or this user's profile file never existed, no
        # durable recovery pointer can remain. Check before requiring the key:
        # unused tasks must still be deletable after profile setup is removed.
        raw_dir=os.environ.get("DOT_BROWSER_STATE_DIR","")
        if not raw_dir:
            return {"ok":True,"data":[{"text":"Browser task session closed; no persistent profile configured"}]}
        if not raw_dir.startswith("/"):
            raise Rejected("Unsafe encrypted browser profile directory")
        directory=Path(raw_dir)
        try:
            directory_info=os.lstat(directory)
        except FileNotFoundError:
            return {"ok":True,"data":[{"text":"Browser task session closed; no profile directory"}]}
        if (not stat.S_ISDIR(directory_info.st_mode) or directory_info.st_uid!=os.getuid()
                or directory_info.st_mode&0o077):
            raise Rejected("Unsafe encrypted browser profile directory")
        profile_path=directory/(owner+".bin")
        try:
            profile_info=os.lstat(profile_path)
        except FileNotFoundError:
            return {"ok":True,"data":[{"text":"Browser task session closed; no saved profile"}]}
        if (not stat.S_ISREG(profile_info.st_mode) or profile_info.st_uid!=os.getuid()
                or profile_info.st_mode&0o077 or profile_info.st_size>MAX_PROFILE_STATE+64):
            raise Rejected("Unsafe encrypted browser profile")
        # Preserve cookies and origins for the user, but discard the deleted
        # task's safe-GET recovery pointer so it cannot be resumed later.
        state=load_browser_profile(owner)
        if isinstance(state,dict):
            checkpoint=state.get("dot_checkpoint_v1")
            if isinstance(checkpoint,dict) and checkpoint.get("task")==task:
                state.pop("dot_checkpoint_v1",None)
                save_browser_profile(owner,state)
        return {"ok":True,"data":[{"text":"Browser task session closed; user profile preserved"}]}
    if os.environ.get("DOT_BROWSER_SESSION_ENABLED") != "1":
        raise Rejected("Interactive browser disabled")
    reap_sessions()
    if tool == "clear_profile" and not args:
        # Profile reset is not a task-stop operation. Never silently tear down
        # a live browser that may belong to a paused/rescheduled task.
        if owner in SESSIONS:
            raise Rejected("Stop the active browser task before clearing profile")
        clear_browser_profile(owner)
        return {"ok":True,"data":[{"text":"Browser profile cleared"}]}
    session = SESSIONS.get(owner)
    allow = {s.strip().lower() for s in os.environ.get("DOT_BROWSER_ALLOWED_HOSTS","").split(",") if s.strip()}
    restore_profile = None
    restoring = tool == "restore"
    if restoring:
        if not manual or args:
            raise Rejected("Browser recovery requires explicit manual action")
        if session and session["task"] != task:
            raise Rejected("Owner already has another browser task")
        url, restore_profile = browser_checkpoint(owner, task, allow)
        # Reopen only a verified safe GET checkpoint, even if the old browser
        # is still alive. Never replay the unacknowledged action or login POST.
        if session is not None:
            close_session(owner)
            session = None
        tool, args = "navigate", {"url": url}
    if session and session["task"] != task:
        if tool != "navigate" or set(args) != {"url"}:
            raise Rejected("Owner already has another browser task")
        approved_url(args["url"], allow)
        close_session(owner)
        session = None
    if session is not None and not manual:
        session["write_grant_until"] = 0
    if tool == "grant_login" and not args:
        if not manual or session is None or not session.get("current_host"):
            raise Rejected("Login grant requires an active user takeover")
        session["write_grant_host"] = session["current_host"]
        session["write_grant_until"] = time.monotonic()+60
        return {"ok":True,"data":[{"text":"One same-origin POST login submission granted for 60 seconds"}]}
    if tool == "navigate" and set(args)=={"url"}:
        if session is None and len(SESSIONS)+len(DESKTOP_SESSIONS)>=MAX_SESSIONS:
            raise Rejected("Browser capacity reached")
        approved_url(args["url"],allow)
        profile_state = (restore_profile if restoring else load_browser_profile(owner)) if session is None else None
        if isinstance(profile_state, dict):
            profile_state = dict(profile_state)
            profile_state.pop("dot_checkpoint_v1", None)
        if session is not None:
            session["write_grant_until"] = 0
        command = {"action":"navigate","url":args["url"]}
        if session is None:
            command["profile_state"] = profile_state
    elif tool == "click" and set(args)=={"x","y"} and all(type(args[k]) is int for k in ("x","y")) and 0<=args["x"]<800 and 0<=args["y"]<450:
        command = {"action":"click",**args}
    elif tool == "type_text" and set(args)=={"text"} and isinstance(args["text"],str) and 1<=len(args["text"])<=1000:
        command = {"action":"type_text",**args}
    elif tool == "scroll" and set(args)=={"dy"} and type(args["dy"]) is int and -2000<=args["dy"]<=2000:
        command = {"action":"scroll",**args}
    elif tool == "press_key" and set(args)=={"key"} and isinstance(args["key"],str) and args["key"] in {"Tab","Shift+Tab","Enter","Escape","Backspace","Delete","ArrowUp","ArrowDown","ArrowLeft","ArrowRight","Home","End","PageUp","PageDown","Space"}:
        command = {"action":"press_key",**args}
    elif tool == "observe" and not args:
        command = {"action":"observe"}
    elif tool == "frame" and not args:
        command = {"action":"frame"}
    else:
        raise Rejected("Invalid browser action")
    if session is None:
        if tool != "navigate":
            raise Rejected("Browser session missing; navigate first")
        if len(SESSIONS)+len(DESKTOP_SESSIONS)>=MAX_SESSIONS:
            raise Rejected("Browser capacity reached")
        name = "dot-"+uuid.uuid4().hex
        cmd = sandbox_command(name,configured_image("DOT_BROWSER_SESSION_IMAGE"),browser=True)
        idx = cmd.index("30s")
        cmd[idx:] = [session_timeout_arg(),"python3","-I","-B","/opt/dot/session.py"]
        proc = start_session_process(cmd,name)
        session = {"task":task,"name":name,"process":proc,"last":time.monotonic(),"created":time.monotonic()}
        SESSIONS[owner] = session
    proc = session["process"]
    try:
        wire = (json.dumps(command,ensure_ascii=True)+"\n").encode()
        output = bytearray()
        budget = {"count":0,"bytes":0}
        deadline = time.monotonic()+35

        def write_child(data):
            offset = 0
            while offset < len(data):
                check_client(client)
                if proc.poll() is not None or time.monotonic()>=deadline:
                    raise TimeoutError("Browser IPC deadline")
                with selectors.DefaultSelector() as write_sel:
                    write_sel.register(proc.stdin,selectors.EVENT_WRITE)
                    if client is not None:
                        write_sel.register(client,selectors.EVENT_READ)
                    ready = write_sel.select(min(.5,max(0,deadline-time.monotonic())))
                if any(key.fileobj is client for key,_ in ready):
                    raise Cancelled()
                if not ready:
                    continue
                offset += os.write(proc.stdin.fileno(),data[offset:offset+65536])

        write_child(wire)
        while time.monotonic()<deadline:
            check_client(client)
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout,selectors.EVENT_READ)
                if client is not None:
                    sel.register(client,selectors.EVENT_READ)
                ready = sel.select(min(.5,max(0,deadline-time.monotonic())))
            if any(key.fileobj is client for key,_ in ready):
                raise Cancelled()
            if not ready:
                if proc.poll() is not None:
                    raise RuntimeError("Browser exited")
                continue
            chunk = os.read(proc.stdout.fileno(),8192)
            if not chunk:
                raise RuntimeError("Browser exited")
            output.extend(chunk)
            if len(output)>MAX_SESSION_LINE:
                raise RuntimeError("Oversized browser IPC")
            while b"\n" in output:
                line,_,rest = output.partition(b"\n")
                output = bytearray(rest)
                message = json.loads(line)
                if isinstance(message,dict) and message.get("event")=="network_request":
                    try:
                        method = message.get("method","")
                        if method == "POST":
                            host = urlsplit(message.get("url","")).hostname
                            if (not manual or session.get("write_grant_until",0)<=time.monotonic()
                                    or host != session.get("write_grant_host")):
                                raise Rejected("No active same-origin human login grant")
                            body = base64.b64decode(message.get("body",""),validate=True)
                            session["write_grant_until"] = 0
                            response = fetch_resource(message.get("url",""),method,message.get("headers",{}),
                                                      budget,client,allow_post=True,body=body)
                        else:
                            response = fetch_resource(message.get("url",""),method,message.get("headers",{}),budget,client)
                    except Cancelled:
                        raise
                    except Exception:
                        response = {"status":451,"headers":{"content-type":"text/plain"},
                                    "cookies":[],"body":""}
                    reply = {"response_to":message.get("id"),**response}
                    write_child((json.dumps(reply,separators=(",",":"))+"\n").encode())
                    continue
                if not isinstance(message,dict) or message.get("ok") is not True:
                    raise RuntimeError("Browser action failed")
                session["last"] = time.monotonic()
                current_url = message["data"][0].get("url","")
                session["current_host"] = (urlsplit(current_url).hostname or "").lower()
                encoded_profile = message.pop("profile_state",None)
                checkpoint_url = message.pop("restore_url", None)
                if encoded_profile is not None:
                    if not isinstance(encoded_profile,str):
                        raise RuntimeError("Invalid browser profile checkpoint")
                    profile_raw = base64.b64decode(encoded_profile,validate=True)
                    if len(profile_raw)>MAX_PROFILE_STATE:
                        raise Rejected("Browser profile exceeds size limit")
                    profile_state = json.loads(profile_raw)
                    if not isinstance(profile_state,dict):
                        raise Rejected("Invalid browser profile checkpoint")
                    save_browser_profile(owner,add_browser_checkpoint(profile_state,task,checkpoint_url,allow))
                    if restoring:
                        message["data"][0]["restored_checkpoint"] = True
                elif tool != "frame":
                    raise RuntimeError("Browser profile checkpoint missing")
                message["data"][0]["mode"] = "online_allowlisted"
                message["data"][0]["network_requests"] = budget["count"]
                message["data"][0]["network_bytes"] = budget["bytes"]
                return message
        raise TimeoutError("Browser action deadline")
    except BaseException:
        # An uncertain action cannot be resumed or replayed against this page.
        close_session(owner)
        raise


DESKTOP_APPS = {"terminal", "editor", "files", "calculator"}
DESKTOP_KEYS = {"Tab","Shift+Tab","Enter","Escape","Backspace","Delete",
                "ArrowUp","ArrowDown","ArrowLeft","ArrowRight","Home","End","PageUp","PageDown","Space"}


def workspace_component(name):
    # Preserve Linux user filenames without permitting traversal, control
    # characters, surrogate escapes, or ambiguous Windows separators.
    return (isinstance(name, str) and name not in {"", ".", ".."}
            and "/" not in name and "\\" not in name
            and not any(unicodedata.category(ch).startswith("C") for ch in name)
            and len(name.encode("utf-8")) <= 255)


def workspace_path_excluded(name):
    parts=tuple(name.split("/"))
    roots={".config",".cache",".ssh",".gnupg",".profile",".bashrc",".bash_profile",".bash_login",
           ".bash_logout",".zshrc",".zprofile",".zlogin",".bash_history",".python_history",".lesshst"}
    sensitive={(".local","share","keyrings"),(".local","share","kwallet")}
    return bool(parts and (parts[0] in roots or any(parts[:len(path)]==path for path in sensitive)))


def workspace_path(name):
    return (isinstance(name, str) and all(workspace_component(part) for part in name.split("/"))
            and len(name.split("/")) <= 12 and len(name.encode("utf-8")) <= 1024
            and not workspace_path_excluded(name))


def workspace_symlink_target(name,target):
    if (not isinstance(target,str) or not target or target.startswith("/") or "\\" in target
            or len(target.encode("utf-8"))>1024
            or any(unicodedata.category(ch).startswith("C") for ch in target)):
        return None
    parent=name.rsplit("/",1)[0] if "/" in name else ""
    resolved=posixpath.normpath(posixpath.join(parent,target))
    return resolved if workspace_path(resolved) else None


def workspace_files(files):
    """Validate a bounded tree independently of the untrusted child."""
    if not isinstance(files, list) or len(files) > MAX_DESKTOP_FILES:
        raise Rejected("Invalid workspace entries")
    names = {}
    symlinks = {}
    size = 0
    for item in files:
        if not isinstance(item, dict) or set(item) not in (
                {"name","data"},{"name","data","executable"},{"name","directory"},{"name","symlink"}):
            raise Rejected("Invalid workspace entry")
        name = item["name"]
        if not workspace_path(name) or name in names:
            raise Rejected("Invalid or duplicate workspace path")
        if "directory" in item:
            if item["directory"] is not True:
                raise Rejected("Invalid directory entry")
            names[name]=True
            continue
        if "symlink" in item:
            resolved=workspace_symlink_target(name,item["symlink"])
            if resolved is None:
                raise Rejected("Invalid workspace symlink")
            names[name]="symlink"
            symlinks[name]=resolved
            continue
        executable=item.get("executable",False)
        if type(executable) is not bool:
            raise Rejected("Invalid workspace executable flag")
        data=item["data"]
        if not isinstance(data,str) or len(data)>4*((MAX_DESKTOP_WORKSPACE+2)//3):
            raise Rejected("Invalid workspace data")
        try:
            raw=base64.b64decode(data,validate=True)
        except (ValueError,TypeError) as exc:
            raise Rejected("Invalid workspace encoding") from exc
        size+=len(raw)
        if size>MAX_DESKTOP_WORKSPACE:
            raise Rejected("Workspace byte quota exceeded")
        names[name]=False
    for name in names:
        if "/" in name and names.get(name.rsplit("/",1)[0]) is not True:
            raise Rejected("Workspace parent directory missing")
    for name,target in symlinks.items():
        if names.get(target) is not False:
            raise Rejected("Workspace symlink target must be a checkpointed regular file")
    return files


def desktop_state_directory(*,allow_missing=False):
    state_dir=os.environ.get("DOT_DESKTOP_STATE_DIR","")
    if not state_dir:
        if allow_missing:
            return None
        raise Rejected("Desktop workspace persistence is not configured")
    if not state_dir.startswith("/"):
        raise Rejected("Unsafe desktop checkpoint directory")
    directory=Path(state_dir)
    try:
        info=os.lstat(directory)
    except FileNotFoundError:
        if allow_missing:
            return None
        raise Rejected("Desktop checkpoint directory is unavailable")
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
        raise Rejected("Unsafe desktop checkpoint directory permissions")
    return directory


def desktop_retirement_path(directory,owner,task):
    return directory/("retired-"+owner+"-"+task+".bin")


def desktop_task_retired(owner,task):
    """Read the cross-process deletion fence for one immutable task identity."""
    if not re.fullmatch(r"[0-9a-f]{64}",owner) or not re.fullmatch(r"[0-9a-f-]{36}",task):
        raise Rejected("Invalid workspace identity")
    directory=desktop_state_directory(allow_missing=True)
    if directory is None:
        return False
    path=desktop_retirement_path(directory,owner,task)
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise Rejected("Unsafe desktop retirement marker") from exc
    try:
        info=os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
                or info.st_mode&0o077 or info.st_nlink!=1 or info.st_size>256):
            raise Rejected("Unsafe desktop retirement marker")
        payload=os.read(fd,257)
    finally:
        os.close(fd)
    prefix=DESKTOP_RETIRE_MAGIC+b":"+owner.encode()+b":"+task.encode()+b":"
    if not payload.startswith(prefix) or len(payload)>256:
        raise Rejected("Invalid desktop retirement marker")
    timestamp=payload[len(prefix):]
    if not timestamp.isdigit():
        raise Rejected("Invalid desktop retirement marker")
    created=int(timestamp)
    return time.time()-created < DESKTOP_RETIRE_TTL


def write_desktop_retirement_marker(directory,owner,task):
    """Atomically publish a task deletion fence before checkpoint cleanup."""
    path=desktop_retirement_path(directory,owner,task)
    if desktop_task_retired(owner,task):
        return
    payload=(DESKTOP_RETIRE_MAGIC+b":"+owner.encode()+b":"+task.encode()+b":"+
             str(int(time.time())).encode())
    temp=directory/("."+path.name+"."+uuid.uuid4().hex+".tmp")
    try:
        fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
        try:
            info=os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
                    or info.st_mode&0o077 or info.st_nlink!=1):
                raise Rejected("Unsafe desktop retirement marker")
            view=memoryview(payload)
            while view:
                written=os.write(fd,view)
                if written<=0:
                    raise OSError("Unable to write desktop retirement marker")
                view=view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temp,path)
        directory_fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temp.unlink(missing_ok=True)


def retire_session_if_needed(owner,session,*,lock_held=False):
    """Stop a local desktop whose task was deleted by another runner process."""
    if DESKTOP_SESSIONS.get(owner) is not session:
        return True
    try:
        retired=desktop_task_retired(owner,session["task"])
    except Exception:
        retired=True
    if DESKTOP_SESSIONS.get(owner) is not session:
        return True
    if not retired:
        return False
    session["autosave"]=False
    session["autosave_status"]="deleted"
    cancel_desktop_autosave(session)
    close_session(owner,sessions=DESKTOP_SESSIONS,lock_held=lock_held,wait=False)
    return True


def desktop_state_config(*,allow_disabled=False):
    if not allow_disabled and os.environ.get("DOT_DESKTOP_PERSISTENCE_ENABLED") != "1":
        raise Rejected("Desktop workspace persistence disabled")
    if allow_disabled and not os.environ.get("DOT_DESKTOP_STATE_DIR"):
        return None
    return profile_config("DOT_DESKTOP_STATE_DIR", "DOT_DESKTOP_STATE_KEY_FILE")


def desktop_rootfs_enabled():
    return (os.environ.get("DOT_DESKTOP_ROOTFS_ENABLED")=="1"
            and os.environ.get("DOT_DESKTOP_PERSISTENCE_ENABLED")=="1")


def require_desktop_rootfs_runtime(*, startup=False):
    """Revalidate the actual dedicated runtime; changing it requires restart."""
    global DESKTOP_ROOTFS_RUNTIME_IDENTITY
    try:
        identity=rootfs_runtime.verify_runtime(check_version=startup)
        if startup:
            DESKTOP_ROOTFS_RUNTIME_IDENTITY=identity
        elif DESKTOP_ROOTFS_RUNTIME_IDENTITY!=identity:
            raise rootfs_runtime.RootfsRuntimeError("Verified rootfs runtime changed; restart required")
    except rootfs_runtime.RootfsRuntimeError as exc:
        raise Rejected("Dedicated runsc rootfs runtime verification failed") from exc
    return rootfs_runtime.ALIAS


def desktop_rootfs_lock_name(owner,task):
    # Validate the exact task identity before deriving its bounded lock stripe.
    rootfs_checkpoint.image_tag(owner,task)
    stripe=hashlib.sha256((owner+":"+task).encode("ascii")).hexdigest()[:2]
    return ".rootfs-lifecycle-"+stripe+".lock"


@contextlib.contextmanager
def desktop_rootfs_transaction(directory,owner,task):
    """Serialize task-image commit/load and deletion across runner processes.

    The checkpoint storage lock covers archive publication only. Docker
    commit/load can create a task tag outside that lock, so retain a separate
    private lifecycle lock until the Docker operation and snapshot cleanup
    have both completed. Task-derived stripes bound lockfile accumulation to
    256 and avoid serializing unrelated Docker operations except collisions.
    Never acquire this lock under the workspace lock.
    """
    lock_name=desktop_rootfs_lock_name(owner,task)
    if directory is None:
        yield
        return
    directory_fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    lock_fd=None
    try:
        info=os.fstat(directory_fd)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077):
            raise Rejected("Unsafe desktop rootfs transaction directory")
        lock_fd=os.open(lock_name,
            os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600,dir_fd=directory_fd)
        info=os.fstat(lock_fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
                or info.st_mode&0o077 or info.st_nlink!=1):
            raise Rejected("Unsafe desktop rootfs transaction lock")
        fcntl.flock(lock_fd,fcntl.LOCK_EX)
        yield
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
        os.close(directory_fd)


def desktop_rootfs_pending_path(directory,owner,task):
    rootfs_checkpoint.image_tag(owner,task)
    return Path(directory)/("rootfs-starting-"+owner+"-"+task+".json")


def desktop_rootfs_pending_start(directory,owner,task):
    if directory is None:
        return None
    path=desktop_rootfs_pending_path(directory,owner,task)
    temp=path.parent/("."+path.name+".tmp")
    if os.path.lexists(temp):
        raise Rejected("Unresolved desktop startup receipt temporary file")
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Rejected("Unsafe desktop startup receipt") from exc
    try:
        info=os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
                or info.st_mode&0o077 or info.st_nlink!=1 or info.st_size>2048):
            raise Rejected("Unsafe desktop startup receipt")
        raw=os.read(fd,2049)
    finally:
        os.close(fd)
    try:
        value=json.loads(raw)
    except (ValueError,UnicodeError) as exc:
        raise Rejected("Invalid desktop startup receipt") from exc
    if (not isinstance(value,dict) or set(value)!={"owner","task","name","base_image"}
            or value["owner"]!=owner or value["task"]!=task
            or not isinstance(value["name"],str) or not re.fullmatch(r"dot-[0-9a-f]{32}",value["name"])
            or not isinstance(value["base_image"],str) or not IMAGE.fullmatch(value["base_image"])):
        raise Rejected("Invalid desktop startup receipt")
    return value


def sync_desktop_rootfs_directory(directory):
    fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_desktop_rootfs_pending_start(directory,owner,task,name,base_image):
    if desktop_rootfs_pending_start(directory,owner,task) is not None:
        raise Rejected("Previous desktop creation outcome is unresolved")
    if not re.fullmatch(r"dot-[0-9a-f]{32}",name) or not IMAGE.fullmatch(base_image):
        raise Rejected("Invalid desktop startup identity")
    path=desktop_rootfs_pending_path(directory,owner,task)
    value={"owner":owner,"task":task,"name":name,"base_image":base_image}
    temp=path.parent/("."+path.name+".tmp")
    created=False
    try:
        fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        created=True
        try:
            info=os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
                    or info.st_mode&0o077 or info.st_nlink!=1):
                raise Rejected("Unsafe desktop startup receipt")
            with os.fdopen(fd,"wb",closefd=False) as stream:
                stream.write(json.dumps(value,separators=(",",":")).encode("ascii"))
                stream.flush()
                os.fsync(stream.fileno())
        finally:
            os.close(fd)
        os.replace(temp,path)
        sync_desktop_rootfs_directory(directory)
        return value
    finally:
        if created:
            temp.unlink(missing_ok=True)


def clear_desktop_rootfs_pending_start(directory,owner,task,expected):
    if desktop_rootfs_pending_start(directory,owner,task)!=expected:
        raise Rejected("Desktop startup receipt changed")
    desktop_rootfs_pending_path(directory,owner,task).unlink()
    sync_desktop_rootfs_directory(directory)


def clear_removed_desktop_startup_receipt(directory,owner,task,removed):
    pending=desktop_rootfs_pending_start(directory,owner,task)
    if pending is None:
        return
    if not any(row["name"]==pending["name"] and row["base_image"]==pending["base_image"]
               for row in removed):
        # A vanished Docker CLI is not a receipt for a completed create.
        # Across restart, preserve this durable ambiguity instead of
        # acknowledging deletion while an outstanding create may materialize.
        raise Rejected("Desktop creation outcome unresolved; deletion cannot be confirmed")
    clear_desktop_rootfs_pending_start(directory,owner,task,pending)


def save_verified_desktop_rootfs(name,directory,key,owner,task,base_image):
    # Never attempt to commit an older default-overlay container: its
    # application changes are not represented by Docker's writable layer.
    with desktop_rootfs_transaction(directory,owner,task):
        if desktop_task_retired(owner,task):
            raise SessionMissing("Desktop task was deleted")
        if desktop_rootfs_pending_start(directory,owner,task) is not None:
            raise Rejected("Previous desktop creation outcome is unresolved")
        require_desktop_rootfs_runtime()
        container_id=rootfs_runtime.require_container_runtime(name,owner,task,base_image)
        return rootfs_lifecycle.save_container_rootfs(
            name,directory,key,owner,task,base_image,
            expected_container_id=container_id,expected_runtime=rootfs_runtime.ALIAS)


def desktop_rootfs_config():
    directory,key,_=desktop_state_config()
    derived=hmac.new(key,b"chat2api-dot-rootfs-snapshot-v1",hashlib.sha256).digest()
    return directory,derived


def desktop_rootfs_clear_snapshot(owner,task):
    directory=desktop_state_directory(allow_missing=True)
    if directory is None:
        return 0
    return rootfs_checkpoint.clear_snapshot(directory,owner,task)


def desktop_rootfs_remove_image(owner,task):
    # Only a confirmed absent tag is an idempotent success. Docker outages,
    # permission failures and ownership mismatches must remain visible so the
    # retired-task cleanup can be retried instead of silently leaking state.
    return rootfs_lifecycle.remove_owned_image(owner,task)


def desktop_rootfs_delete_state(owner,task,*,retired=False):
    directory=desktop_state_directory(allow_missing=True)
    with desktop_rootfs_transaction(directory,owner,task):
        # A failed archive removal must report failure, but an explicitly
        # retired task still needs its exact container and image cleanup.
        errors=[]
        removed=[]
        try:
            desktop_rootfs_clear_snapshot(owner,task)
        except Exception as exc:
            if not retired:
                raise
            errors.append(exc)
        if retired:
            try:
                removed=rootfs_lifecycle.remove_owned_task_containers(owner,task)
                if ((directory is None and desktop_rootfs_enabled()) or
                        (directory is not None and not desktop_task_retired(owner,task))):
                    raise Rejected("Desktop retirement fence is unavailable")
                clear_removed_desktop_startup_receipt(directory,owner,task,removed)
            except Exception as exc:
                errors.append(exc)
        try:
            desktop_rootfs_remove_image(owner,task)
        except Exception as exc:
            errors.append(exc)
        if errors:
            raise errors[0]
        return removed


def desktop_rootfs_snapshot(owner,session):
    if not desktop_rootfs_enabled():
        return None
    directory,key=desktop_rootfs_config()
    try:
        return save_verified_desktop_rootfs(
            session["name"],directory,key,owner,session["task"],session["image"])
    except Exception as exc:
        raise WorkspaceRejected("Encrypted rootfs snapshot could not be committed") from exc


def recover_orphaned_desktop_container(owner,task,base_image):
    if not desktop_rootfs_enabled():
        return False
    matches=[]
    for name in rootfs_lifecycle.list_desktop_containers():
        info=rootfs_lifecycle.inspect_desktop_container(name)
        if info and info["owner"]==owner and info["task"]==task:
            matches.append((name,info))
    if len(matches)>1:
        raise Rejected("Multiple orphaned desktop containers exist for this task")
    if not matches:
        return False
    name,info=matches[0]
    if info["base_image"]!=base_image:
        raise Rejected("Orphaned desktop container uses a different base image")
    if desktop_task_retired(owner,task):
        desktop_rootfs_delete_state(owner,task,retired=True)
        raise SessionMissing("Desktop task was deleted")
    directory,key=desktop_rootfs_config()
    try:
        save_verified_desktop_rootfs(name,directory,key,owner,task,base_image)
    except Exception as exc:
        raise Rejected("Orphaned desktop rootfs could not be recovered; container was preserved") from exc
    ensure_removed(name)
    return True


def desktop_rootfs_restore_image(owner,task,base_image):
    if not desktop_rootfs_enabled():
        return None
    if not DESKTOP_ROOTFS_IMAGE_READY:
        raise Rejected("DOT_DESKTOP_ROOTFS_ENABLED requires a rootfs-ready desktop image")
    require_desktop_rootfs_runtime()
    directory,key=desktop_rootfs_config()
    with desktop_rootfs_transaction(directory,owner,task):
        if desktop_task_retired(owner,task):
            raise SessionMissing("Desktop task was deleted")
        if desktop_rootfs_pending_start(directory,owner,task) is not None:
            raise Rejected("Previous desktop creation outcome is unresolved")
    recover_orphaned_desktop_container(owner,task,base_image)
    try:
        with desktop_rootfs_transaction(directory,owner,task):
            if desktop_task_retired(owner,task):
                raise SessionMissing("Desktop task was deleted")
            if desktop_rootfs_pending_start(directory,owner,task) is not None:
                raise Rejected("Previous desktop creation outcome is unresolved")
            return rootfs_lifecycle.restore_image(directory,key,owner,task,base_image)
    except SessionMissing:
        raise
    except Exception as exc:
        raise Rejected("Rootfs snapshot authentication or restore failed; refusing base-image fallback") from exc


def save_desktop_session_locked(owner,session):
    if os.environ.get("DOT_DESKTOP_PERSISTENCE_ENABLED")!="1":
        return None
    result=desktop_exchange(session["process"],{"action":"save_workspace"},None)
    files=workspace_files(result.get("workspace"))
    environment=result.get("environment")
    saved=desktop_checkpoint(owner,session["task"],files=files,environment=environment,
                             image_digest=session.get("image",""))
    if desktop_rootfs_enabled():
        desktop_rootfs_snapshot(owner,session)
    return saved


DESKTOP_CONFIG_FILES = {"mousepad/mousepadrc", "pcmanfm/default/pcmanfm.conf", "gtk-3.0/settings.ini"}
MAX_DESKTOP_CONFIG = 128 * 1024
DESKTOP_WIDTH, DESKTOP_HEIGHT = 800, 450
MAX_DESKTOP_WINDOWS = 12
DESKTOP_CHECKPOINT_TEMP_TTL = 60 * 60
DESKTOP_CHECKPOINT_TEMP_NAME = re.compile(
    r"^(?:\.[0-9a-f]{64}\.[0-9a-f]{32}|"
    r"\.retired-[0-9a-f]{64}-[0-9a-f-]{36}\.bin\.[0-9a-f]{32})\.tmp$"
)


def cleanup_desktop_checkpoint_temps(directory_fd):
    """Reap only stale, private, runner-owned atomic-write leftovers."""
    directory_info=os.fstat(directory_fd)
    if (not stat.S_ISDIR(directory_info.st_mode) or directory_info.st_uid!=os.getuid()
            or directory_info.st_mode&0o077):
        raise Rejected("Unsafe desktop checkpoint directory permissions")
    cutoff=time.time()-DESKTOP_CHECKPOINT_TEMP_TTL
    removed=0
    for name in os.listdir(directory_fd):
        if not DESKTOP_CHECKPOINT_TEMP_NAME.fullmatch(name):
            continue
        try:
            info=os.stat(name,dir_fd=directory_fd,follow_symlinks=False)
        except FileNotFoundError:
            continue
        # Never follow symlinks, remove hard-linked files, or touch files that
        # do not match the runner's private temporary-file contract.
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
                or info.st_mode&0o077 or info.st_nlink!=1
                or info.st_size>MAX_DESKTOP_IPC or info.st_mtime>cutoff):
            continue
        try:
            os.unlink(name,dir_fd=directory_fd)
        except FileNotFoundError:
            continue
        removed+=1
    if removed:
        os.fsync(directory_fd)
    return removed


def desktop_environment(value):
    if not isinstance(value,dict):
        raise Rejected("Invalid desktop environment")
    legacy=set(value)=={"apps","config"}
    extended=set(value)=={"apps","config","display","windows","active_app"}
    if not (legacy or extended):
        raise Rejected("Invalid desktop environment")
    apps,config=value["apps"],value["config"]
    if not isinstance(apps,list):
        raise Rejected("Invalid desktop applications")
    display=value.get("display",{"width":DESKTOP_WIDTH,"height":DESKTOP_HEIGHT})
    windows=value.get("windows",[])
    active_app=value.get("active_app","")
    if (not isinstance(display,dict) or set(display)!={"width","height"}
            or type(display.get("width")) is not int or type(display.get("height")) is not int
            or display!={"width":DESKTOP_WIDTH,"height":DESKTOP_HEIGHT}):
        raise Rejected("Invalid desktop display profile")
    if not isinstance(windows,list) or len(windows)>MAX_DESKTOP_WINDOWS:
        raise Rejected("Invalid desktop window layout")
    if not isinstance(active_app,str) or (active_app and active_app not in apps):
        raise Rejected("Invalid active desktop application")
    for item in windows:
        if (not isinstance(item,dict) or set(item)!={"app","x","y","width","height"}
                or item.get("app") not in apps
                or any(type(item.get(key)) is not int for key in ("x","y","width","height"))
                or item["x"]<0 or item["y"]<0 or item["width"]<80 or item["height"]<60
                or item["x"]+item["width"]>DESKTOP_WIDTH
                or item["y"]+item["height"]>DESKTOP_HEIGHT):
            raise Rejected("Invalid desktop window geometry")
    if (not isinstance(apps,list) or len(apps)>6 or
            any(not isinstance(app,str) or app not in DESKTOP_APPS for app in apps)):
        raise Rejected("Invalid desktop applications")
    if not isinstance(config,list) or len(config)>len(DESKTOP_CONFIG_FILES):
        raise Rejected("Invalid desktop configuration")
    seen=set()
    total=0
    for item in config:
        if not isinstance(item,dict) or set(item)!={"name","data"}:
            raise Rejected("Invalid desktop configuration entry")
        name,data=item["name"],item["data"]
        if (not isinstance(name,str) or name not in DESKTOP_CONFIG_FILES or name in seen
                or not isinstance(data,str) or len(data)>4*((MAX_DESKTOP_CONFIG+2)//3)):
            raise Rejected("Invalid desktop configuration path or data")
        try:
            total+=len(base64.b64decode(data,validate=True))
        except (ValueError,TypeError) as exc:
            raise Rejected("Invalid desktop configuration encoding") from exc
        if total>MAX_DESKTOP_CONFIG:
            raise Rejected("Desktop configuration exceeds budget")
        seen.add(name)
    if legacy:
        return {"apps":list(apps),"config":list(config)}
    return {"apps":list(apps),"config":list(config),"display":dict(display),
            "windows":[dict(item) for item in windows],"active_app":active_app}


def _desktop_checkpoint_unlocked(owner, task, *, files=None, clear=False, retire=False, environment=None, image_digest=None,
                       include_environment=False, allow_missing=False):
    """Encrypted per-task snapshot with a last-known-good recovery generation."""
    if not re.fullmatch(r"[0-9a-f]{64}", owner) or not re.fullmatch(r"[0-9a-f-]{36}", task):
        raise Rejected("Invalid workspace identity")
    if retire and not clear:
        raise Rejected("Task retirement requires checkpoint cleanup")
    if not clear and desktop_task_retired(owner,task):
        raise Rejected("Desktop task has been deleted")
    target_name="desktop-"+owner+"-"+task+".bin"
    backup_name=target_name+".prev"
    legacy_name="desktop-"+owner+".bin"

    def remove_owned_checkpoint(path):
        try:
            info=path.lstat()
        except FileNotFoundError:
            return False
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
                or info.st_mode&0o077 or info.st_size>MAX_DESKTOP_IPC or info.st_nlink!=1):
            raise Rejected("Unsafe desktop checkpoint")
        path.unlink()
        return True

    def sync_directory(directory):
        fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    if clear:
        directory=desktop_state_directory(allow_missing=allow_missing)
        if directory is None:
            return []
        if retire:
            # Publish this before any fallible decrypt/unlink work. Other
            # runner processes must reject a late autosave for this task.
            write_desktop_retirement_marker(directory,owner,task)
        target=directory/target_name
        backup=directory/backup_name
        legacy=directory/legacy_name
        try:
            configured=profile_config("DOT_DESKTOP_STATE_DIR","DOT_DESKTOP_STATE_KEY_FILE")
        except Rejected:
            configured=None
        if configured is None:
            removed=remove_owned_checkpoint(target)
            removed=remove_owned_checkpoint(backup) or removed
            # The legacy owner-wide file may belong to another task. Without
            # the encryption key its task binding cannot be verified, so keep
            # the durable cleanup tombstone until the key becomes available.
            if legacy.exists() or legacy.is_symlink():
                raise Rejected("Legacy desktop checkpoint requires its encryption key for safe cleanup")
            if removed:
                sync_directory(directory)
            return []
        directory,key,AESGCM=configured
    else:
        configured=desktop_state_config()
        if configured is None:
            raise Rejected("Desktop workspace persistence is not configured")
        directory,key,AESGCM=configured

    target=directory/target_name
    backup=directory/backup_name
    legacy=directory/legacy_name
    aad=b"chat2api-dot-desktop-v2:"+owner.encode()+b":"+task.encode()
    legacy_aad=b"chat2api-dot-desktop:"+owner.encode()

    def read_checkpoint(path,binding):
        try:
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise Rejected("Unsafe desktop checkpoint") from exc
        try:
            info=os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
                    or info.st_mode&0o077 or info.st_size>MAX_DESKTOP_IPC or info.st_nlink!=1):
                raise Rejected("Unsafe desktop checkpoint")
            signature=(info.st_dev,info.st_ino,info.st_mode,info.st_nlink,info.st_size,
                       info.st_mtime_ns,info.st_ctime_ns)
            with os.fdopen(os.dup(fd),"rb") as source:
                encrypted=source.read(MAX_DESKTOP_IPC+1)
            after=os.fstat(fd)
            if signature!=(after.st_dev,after.st_ino,after.st_mode,after.st_nlink,after.st_size,
                           after.st_mtime_ns,after.st_ctime_ns):
                raise Rejected("Desktop checkpoint changed during read")
        finally:
            os.close(fd)
        if len(encrypted)<33 or len(encrypted)>MAX_DESKTOP_IPC or encrypted[:5]!=DESKTOP_MAGIC:
            raise CheckpointCorrupt("Invalid desktop checkpoint")
        try:
            state=json.loads(AESGCM(key).decrypt(encrypted[5:17],encrypted[17:],binding))
            if not isinstance(state,dict) or set(state) not in (
                    {"task","files"},{"task","files","environment"},{"task","files","environment","image"}):
                raise ValueError("Invalid workspace checkpoint")
            workspace_files(state["files"])
            state["environment"]=desktop_environment(state.get("environment",{"apps":[],"config":[]}))
            state["image"]=state.get("image","")
            if state["image"] and not IMAGE.fullmatch(state["image"]):
                raise ValueError("Invalid desktop image identity")
            return state
        except Exception as exc:
            raise CheckpointCorrupt("Desktop checkpoint authentication failed") from exc

    def read_task_checkpoint(path):
        state=read_checkpoint(path,aad)
        if state is not None and state["task"]!=task:
            raise CheckpointCorrupt("Desktop checkpoint task mismatch")
        return state

    def read_checkpoint_bytes(path):
        try:
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise Rejected("Unsafe desktop checkpoint") from exc
        try:
            before=os.fstat(fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid!=os.getuid()
                    or before.st_mode&0o077 or before.st_size>MAX_DESKTOP_IPC or before.st_nlink!=1):
                raise Rejected("Unsafe desktop checkpoint")
            signature=(before.st_dev,before.st_ino,before.st_mode,before.st_nlink,before.st_size,
                       before.st_mtime_ns,before.st_ctime_ns)
            with os.fdopen(os.dup(fd),"rb") as source:
                raw=source.read(MAX_DESKTOP_IPC+1)
            after=os.fstat(fd)
            if (signature!=(after.st_dev,after.st_ino,after.st_mode,after.st_nlink,after.st_size,
                            after.st_mtime_ns,after.st_ctime_ns)
                    or len(raw)!=before.st_size or len(raw)>MAX_DESKTOP_IPC):
                raise Rejected("Desktop checkpoint changed during copy")
            return raw
        finally:
            os.close(fd)

    def atomic_write(path,payload):
        temp=directory/("."+owner+"."+uuid.uuid4().hex+".tmp")
        try:
            fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            try:
                view=memoryview(payload)
                while view:
                    written=os.write(fd,view)
                    if written<=0:
                        raise OSError("Short desktop checkpoint write")
                    view=view[written:]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temp,path)
            sync_directory(directory)
        finally:
            temp.unlink(missing_ok=True)

    old=None
    backup_state=None
    corrupt_target=False
    corrupt_backup=False
    try:
        old=read_task_checkpoint(target)
    except CheckpointCorrupt:
        corrupt_target=True
    try:
        backup_state=read_task_checkpoint(backup)
    except CheckpointCorrupt:
        corrupt_backup=True

    if clear:
        removed=False
        if corrupt_target:
            removed=remove_owned_checkpoint(target) or removed
        if corrupt_backup:
            removed=remove_owned_checkpoint(backup) or removed
        # A legacy owner-wide record is read only to prove that it belongs to
        # this task before deletion; never unlink it based on filename alone.
        try:
            previous=read_checkpoint(legacy,legacy_aad) if old is None or clear else None
        except CheckpointCorrupt:
            # Legacy owner-wide state cannot be safely attributed or removed
            # after corruption. It must not block cleanup of task-scoped files.
            previous=None
        legacy_matches=previous is not None and previous["task"]==task
        if old is None and backup_state is None and not legacy_matches:
            if allow_missing or corrupt_target or corrupt_backup:
                if removed:
                    sync_directory(directory)
                return []
            raise Rejected("No workspace checkpoint for this task")
        if legacy_matches:
            legacy.unlink()
            removed=True
        if old is not None:
            removed=remove_owned_checkpoint(target) or removed
        if backup_state is not None:
            removed=remove_owned_checkpoint(backup) or removed
        if removed:
            sync_directory(directory)
        return []

    if files is None:
        state=old
        recovered_from_backup=False
        if state is None and backup_state is not None:
            state=backup_state
            recovered_from_backup=True
        if state is None:
            previous=read_checkpoint(legacy,legacy_aad) if old is None else None
            legacy_matches=previous is not None and previous["task"]==task
            if legacy_matches:
                state=previous
        if state is None:
            if corrupt_target or corrupt_backup:
                raise CheckpointCorrupt("Desktop checkpoint authentication failed; no valid recovery generation")
            if allow_missing:
                return None
            raise Rejected("No workspace checkpoint for this task")
        if recovered_from_backup:
            state=dict(state)
            state["_recovered_from_backup"]=True
            state["_recovery_head_repaired"]=False
            # Heal a corrupt head from the already-authenticated previous
            # generation. Re-read bytes through the no-follow file handle and
            # authenticate them again before replacing anything; a path swap
            # between the initial backup read and repair must not be trusted.
            try:
                backup_raw=read_checkpoint_bytes(backup)
                if backup_raw is not None and len(backup_raw)>=33 and backup_raw[:5]==DESKTOP_MAGIC:
                    nonce=backup_raw[5:17]
                    recovered=json.loads(AESGCM(key).decrypt(nonce,backup_raw[17:],aad))
                    if isinstance(recovered,dict):
                        recovered_files=workspace_files(recovered.get("files"))
                        recovered_environment=desktop_environment(
                            recovered.get("environment",{"apps":[],"config":[]})
                        )
                        recovered_image=recovered.get("image","")
                        if (recovered.get("task")==task
                                and recovered_files==state["files"]
                                and recovered_environment==state["environment"]
                                and recovered_image==state["image"]
                                and (not recovered_image or IMAGE.fullmatch(recovered_image))):
                            atomic_write(target,backup_raw)
                            state["_recovery_head_repaired"]=True
            except Exception:
                # The in-memory backup generation was authenticated above and
                # remains usable for this restore even if best-effort repair
                # cannot safely complete (including a raced, invalid-tag copy).
                pass
        return state if include_environment else state["files"]

    # Saving a new generation first preserves the current authenticated
    # generation as .prev. If the current file is damaged, keep the existing
    # authenticated backup instead of copying corrupt bytes over it.
    previous=None
    if old is None and backup_state is None:
        try:
            previous=read_checkpoint(legacy,legacy_aad)
        except CheckpointCorrupt:
            # A new explicit task save may proceed without trusting or deleting
            # an unrelated owner-wide legacy blob whose task binding is lost.
            previous=None
    legacy_matches=previous is not None and previous["task"]==task
    backup_payload=read_checkpoint_bytes(target) if old is not None else None

    files=workspace_files(files)
    environment=desktop_environment(environment if environment is not None else {"apps":[],"config":[]})
    image_digest=image_digest or ""
    if image_digest and not IMAGE.fullmatch(image_digest):
        raise Rejected("Invalid desktop image digest")
    plain=json.dumps({"task":task,"files":files,"environment":environment,"image":image_digest},
                     separators=(",",":")).encode()
    nonce=os.urandom(12)
    encrypted=DESKTOP_MAGIC+nonce+AESGCM(key).encrypt(nonce,plain,aad)
    if len(encrypted)>MAX_DESKTOP_IPC:
        raise Rejected("Desktop checkpoint exceeds storage budget")

    records=[]
    checkpoint_paths=list(directory.glob("desktop-*.bin"))
    checkpoint_paths.extend(directory.glob("desktop-*.bin.prev"))
    for entry in {path.name:path for path in checkpoint_paths}.values():
        info=entry.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
                or info.st_mode&0o077 or info.st_nlink!=1):
            raise Rejected("Unsafe desktop checkpoint storage")
        records.append((entry,info.st_size))
    replacing={target}
    if backup_payload is not None or corrupt_backup:
        replacing.add(backup)
    if legacy_matches:
        replacing.add(legacy)
    retained=[(entry,size) for entry,size in records if entry not in replacing]
    retained_tasks={entry.name[:-5] if entry.name.endswith(".prev") else entry.name
                    for entry,_ in retained}
    extra_size=len(encrypted)+(len(backup_payload) if backup_payload is not None else 0)
    owner_prefix="desktop-"+owner+"-"
    owned_tasks=set()
    for entry,_ in records:
        if entry.name==legacy_name:
            owned_tasks.add(legacy_name)
        elif entry.name.startswith(owner_prefix):
            normalized=entry.name[:-5] if entry.name.endswith(".prev") else entry.name
            if normalized.endswith(".bin"):
                owned_tasks.add(normalized)
    task_has_checkpoint=(old is not None or backup_state is not None or corrupt_target or corrupt_backup)
    if (sum(size for _,size in retained)+extra_size>MAX_DESKTOP_STORAGE
            or (not task_has_checkpoint and not legacy_matches and len(retained_tasks)>=256)
            or (not task_has_checkpoint and not legacy_matches and len(owned_tasks)>=MAX_DESKTOP_CHECKPOINTS_PER_OWNER)):
        raise Rejected("Desktop checkpoint storage capacity reached")

    if backup_payload is not None:
        atomic_write(backup,backup_payload)
    elif corrupt_backup:
        remove_owned_checkpoint(backup)
    atomic_write(target,encrypted)
    if legacy_matches:
        legacy.unlink()
        sync_directory(directory)
    return files


def desktop_checkpoint(owner, task, *, files=None, clear=False, retire=False, environment=None, image_digest=None,
                       include_environment=False, allow_missing=False):
    """Serialize checkpoint storage transactions across threads and processes.

    Session locks are per owner, while every task shares one quota directory.
    The RLock coordinates autosave threads in this runner; the private flock
    file coordinates overlapping runner processes during rolling restarts or
    multi-worker deployment against the same persistent volume.
    """
    if retire and not clear:
        raise Rejected("Task retirement requires checkpoint cleanup")
    with DESKTOP_CHECKPOINT_LOCK:
        if not clear and os.environ.get("DOT_DESKTOP_PERSISTENCE_ENABLED") != "1":
            return _desktop_checkpoint_unlocked(
                owner, task, files=files, clear=clear, retire=retire, environment=environment,
                image_digest=image_digest, include_environment=include_environment,
                allow_missing=allow_missing)
        directory=desktop_state_directory(allow_missing=clear and allow_missing)
        if directory is None:
            return _desktop_checkpoint_unlocked(
                owner, task, files=files, clear=clear, retire=retire, environment=environment,
                image_digest=image_digest, include_environment=include_environment,
                allow_missing=allow_missing)
        directory_fd=None
        lock_fd=None
        try:
            directory_fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            directory_info=os.fstat(directory_fd)
            if (not stat.S_ISDIR(directory_info.st_mode) or
                    directory_info.st_uid!=os.getuid() or directory_info.st_mode&0o077):
                raise Rejected("Unsafe desktop checkpoint directory permissions")
            lock_fd=os.open(
                ".desktop-checkpoints.lock",
                os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,
                0o600,dir_fd=directory_fd,
            )
            lock_info=os.fstat(lock_fd)
            if (not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid!=os.getuid()
                    or lock_info.st_mode&0o077 or lock_info.st_nlink!=1):
                raise Rejected("Unsafe desktop checkpoint transaction lock")
            fcntl.flock(lock_fd,fcntl.LOCK_EX)
            cleanup_desktop_checkpoint_temps(directory_fd)
            return _desktop_checkpoint_unlocked(
                owner, task, files=files, clear=clear, retire=retire, environment=environment,
                image_digest=image_digest, include_environment=include_environment,
                allow_missing=allow_missing)
        finally:
            if lock_fd is not None:
                try:
                    fcntl.flock(lock_fd,fcntl.LOCK_UN)
                finally:
                    os.close(lock_fd)
            if directory_fd is not None:
                os.close(directory_fd)


def desktop_arguments(tool, args, manual=False):
    if not isinstance(args,dict):
        raise Rejected("Invalid desktop arguments")
    if tool in {"list_workspace"} and not args:
        return
    if tool=="download_workspace_file" and set(args)=={"path"} and workspace_path(args["path"]):
        return
    if tool in {"start","observe","frame","close"} and not args:
        return
    if tool == "open_app" and set(args)=={"app"} and isinstance(args["app"],str) and args["app"] in DESKTOP_APPS:
        return
    if manual and tool in {"save_workspace","restore_workspace","clear_workspace","delete_task_state","save_close","enable_autosave","disable_autosave","renew_autosave"} and not args:
        return
    if not manual and tool in {"click","type_text","scroll","press_key"}:
        expected=args.get("frame_sha256")
        if (os.environ.get("DOT_DESKTOP_AGENT_INPUT_ENABLED")!="1"
                or not isinstance(expected,str) or not re.fullmatch(r"[0-9a-f]{64}",expected)):
            raise Rejected("Desktop visual authorization or observed frame missing")
        args={k:v for k,v in args.items() if k!="frame_sha256"}
        manual=True  # reuse the exact input bounds after visual admission
    if manual:
        if tool == "click" and set(args)=={"x","y"} and all(type(args[k]) is int for k in ("x","y")) and 0<=args["x"]<800 and 0<=args["y"]<450:
            return
        if tool == "type_text" and set(args)=={"text"} and isinstance(args["text"],str) and 1<=len(args["text"].encode())<=4096 and "\x00" not in args["text"]:
            return
        if tool == "scroll" and set(args)=={"dy"} and type(args["dy"]) is int and -2000<=args["dy"]<=2000:
            return
        if tool == "press_key" and set(args)=={"key"} and isinstance(args["key"],str) and args["key"] in DESKTOP_KEYS:
            return
    raise Rejected("Invalid or unauthorized desktop action")


def desktop_workspace_refusal(command, result):
    """Recognize only bounded, read-only save refusals across child versions.

    The diagnostic child adds two fixed-shape fields to the legacy 422
    response. Neither field is exposed to users or treated as a reason to
    recycle a live desktop. Malformed frames and other failures remain
    generic IPC failures and are handled by the existing close policy.
    """
    if command!={"action":"save_workspace"} or not isinstance(result,dict):
        return False
    required={"ok","status","workspace_rejected"}
    fields=set(result)
    if fields not in (required,required|{"error_type","error_stage"}):
        return False
    if (result["ok"] is not False or type(result["status"]) is not int
            or result["status"]!=422 or result["workspace_rejected"] is not True):
        return False
    if fields!=required:
        error_type=result["error_type"]
        if (not isinstance(error_type,str)
                or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}",error_type)
                or result["error_stage"]!="save_workspace"):
            return False
    return True


def desktop_exchange(process, command, client, cancel_event=None):
    wire=(json.dumps(command,ensure_ascii=True)+"\n").encode()
    if len(wire)>MAX_DESKTOP_IPC:
        raise Rejected("Desktop IPC request exceeds budget")
    deadline=time.monotonic()+20
    offset=0
    output=bytearray()
    # Cancellation can safely abandon an undispatched autosave. After the
    # first byte, the child owns this request: drain exactly one response
    # under the original deadline before releasing the shared IPC lock.
    # Returning early would leave partial JSON or an unclaimed reply for
    # the next foreground operation.
    while offset<len(wire):
        if offset==0 and cancel_event is not None and cancel_event.is_set():
            raise Cancelled()
        check_client(client)
        if process.poll() is not None or time.monotonic()>=deadline:
            raise TimeoutError("Desktop IPC write deadline")
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdin,selectors.EVENT_WRITE)
            if client is not None:
                selector.register(client,selectors.EVENT_READ)
            ready=selector.select(.25)
        if offset==0 and cancel_event is not None and cancel_event.is_set():
            raise Cancelled()
        if any(key.fileobj is client for key,_ in ready):
            raise Cancelled()
        if ready:
            offset+=os.write(process.stdin.fileno(),wire[offset:])
    while time.monotonic()<deadline:
        check_client(client)
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout,selectors.EVENT_READ)
            if client is not None:
                selector.register(client,selectors.EVENT_READ)
            ready=selector.select(.25)
        if any(key.fileobj is client for key,_ in ready):
            raise Cancelled()
        if not ready:
            if process.poll() is not None:
                raise RuntimeError("Desktop exited")
            continue
        data=os.read(process.stdout.fileno(),8192)
        if not data:
            raise RuntimeError("Desktop exited")
        output.extend(data)
        if len(output)>MAX_DESKTOP_IPC:
            raise Rejected("Desktop response exceeds budget")
        if b"\n" in output:
            line,_,remainder=output.partition(b"\n")
            if remainder:
                raise Rejected("Invalid desktop response framing")
            result=json.loads(line)
            if desktop_workspace_refusal(command,result):
                if cancel_event is not None and cancel_event.is_set():
                    raise Cancelled()
                raise WorkspaceRejected("Workspace rejected by desktop")
            if (not isinstance(result,dict) or result.get("ok") is not True
                    or not isinstance(result.get("data"),list) or len(result["data"])!=1
                    or not isinstance(result["data"][0],dict)
                    or not isinstance(result.get("frame"),str)):
                raise RuntimeError("Desktop operation failed")
            frame=base64.b64decode(result["frame"],validate=True)
            if not frame.startswith(b"\xff\xd8") or len(frame)>30000:
                raise Rejected("Invalid desktop frame")
            if cancel_event is not None and cancel_event.is_set():
                raise Cancelled()
            return result
    raise TimeoutError("Desktop IPC deadline")


def desktop_sandbox_command(name,image,owner=None,task=None,base_image=None,restored_image=None):
    # Generic sandbox_command continues to validate only digest-pinned registry
    # images. A restored image is a separate, task-bound internal receipt.
    command=sandbox_command(name,image)
    command[command.index("--ulimit=fsize=1048576:1048576")]="--ulimit=fsize=25165824:25165824"
    rootfs_enabled=desktop_rootfs_enabled()
    docker_options=[]
    run_image=image
    if rootfs_enabled and not DESKTOP_ROOTFS_IMAGE_READY:
        raise Rejected("DOT_DESKTOP_ROOTFS_ENABLED requires a rootfs-ready desktop image")
    if restored_image is not None:
        if not rootfs_enabled or not DESKTOP_ROOTFS_IMAGE_READY or base_image!=image:
            raise Rejected("Restored rootfs image requires the exact enabled desktop base image")
        try:
            run_image=rootfs_lifecycle.verify_restored_image_id(restored_image,owner,task,base_image)
        except (rootfs_lifecycle.RootfsLifecycleError, ValueError) as exc:
            raise Rejected("Restored rootfs image failed task-bound verification") from exc
    if DESKTOP_ROOTFS_IMAGE_READY:
        # tmpfs obscures the image directory ownership. Keep private mode 0700
        # but explicitly assign it to the existing unprivileged desktop user.
        private_owner=",uid=65532,gid=65532"
        mounts=[
            "/home/dot/runtime:rw,nosuid,nodev,noexec,size=16m,mode=700",
            "/home/dot/cache:rw,nosuid,nodev,noexec,size=64m,mode=700",
            "/home/dot/.config:rw,nosuid,nodev,noexec,size=32m,mode=700",
            "/home/dot/workspace/.ssh:rw,nosuid,nodev,noexec,size=16m,mode=700",
            "/home/dot/workspace/.gnupg:rw,nosuid,nodev,noexec,size=16m,mode=700",
            "/home/dot/workspace/.local/share/keyrings:rw,nosuid,nodev,noexec,size=16m,mode=700",
            "/home/dot/workspace/.local/share/kwallet:rw,nosuid,nodev,noexec,size=16m,mode=700",
            "/home/dot/workspace/.cache:rw,nosuid,nodev,noexec,size=64m,mode=700",
            "/home/dot/shell-history:rw,nosuid,nodev,noexec,size=8m,mode=700",
        ]
        for mount in mounts:
            docker_options.extend(["--tmpfs",mount+private_owner])
        docker_options.extend([
            "--env","HISTFILE=/home/dot/shell-history/bash_history",
            "--env","PYTHON_HISTORY=/home/dot/shell-history/python_history",
            "--env","LESSHISTFILE=/home/dot/shell-history/lesshst",
        ])
        if rootfs_enabled:
            if (not isinstance(owner,str) or not re.fullmatch(r"[0-9a-f]{64}",owner)
                    or not isinstance(task,str) or not re.fullmatch(r"[0-9a-f-]{36}",task)
                    or not isinstance(base_image,str) or base_image!=image):
                raise Rejected("Rootfs-enabled desktop requires exact owner/task/base-image labels")
            try:
                runtime=rootfs_runtime.configured_alias()
            except rootfs_runtime.RootfsRuntimeError as exc:
                raise Rejected("Dedicated runsc rootfs runtime must be explicitly configured") from exc
            command[command.index("--runtime=runsc")]="--runtime="+runtime
            command.remove("--rm")
            command.remove("--read-only")
            command[command.index("--ulimit=fsize=25165824:25165824")]="--ulimit=fsize=1073741824:1073741824"
            docker_options.extend([
                "--env","DOT_DESKTOP_ROOTFS_REQUIRED=1",
                "--label","chat2api.dot.desktop=1",
                "--label","chat2api.dot.owner="+owner,
                "--label","chat2api.dot.task="+task,
                "--label","chat2api.dot.base_image="+base_image,
            ])
        else:
            docker_options.extend([
                "--tmpfs","/home/dot/workspace:rw,nosuid,nodev,noexec,size=128m,mode=700"+private_owner,
                "--env","DOT_DESKTOP_ROOTFS_REQUIRED=0",
            ])
    # Docker run options must precede its image operand. Everything after the
    # image belongs to timeout/the desktop process, never Docker. Build that
    # final argv here rather than trimming a generic sandbox command later.
    image_index=command.index("--entrypoint")+2
    command[image_index:]=[
        *docker_options,run_image,"--signal=KILL",session_timeout_arg(),
        "python3","-I","-B","/opt/dot/desktop.py",
    ]
    return command


def desktop_autosave_enabled():
    return (os.environ.get("DOT_DESKTOP_SESSION_ENABLED")=="1"
            and os.environ.get("DOT_DESKTOP_PERSISTENCE_ENABLED")=="1"
            and os.environ.get("DOT_DESKTOP_AUTOSAVE_ENABLED")=="1")


def desktop_autosave_worker(owner,session,cancel_event):
    lock=desktop_session_lock(session)
    if not lock.acquire(timeout=1):
        if session.get("autosave_cancel") is cancel_event:
            session["autosave_cancel"]=None
        if session.get("autosave") and not cancel_event.is_set():
            session["autosave_status"]="deferred"
        return
    try:
        # Scheduled workers may start after their task was deleted and the
        # owner received a replacement desktop. Never resolve retirement
        # through the owner key while holding a stale session lock.
        if DESKTOP_SESSIONS.get(owner) is not session:
            return
        if retire_session_if_needed(owner,session,lock_held=True):
            return
        if cancel_event.is_set() or not session.get("autosave"):
            return
        now=time.monotonic()
        if not desktop_autosave_enabled() or now>=session.get("autosave_until",0):
            session["autosave"]=False
            session["autosave_status"]="expired"
            return
        if (session["process"].poll() is not None or now-session["last"]>=SESSION_IDLE
                or now-session["created"]>=SESSION_LIFETIME):
            return
        try:
            desktop_state_config()
        except (Rejected,ValueError,OSError):
            if not cancel_event.is_set():
                session["autosave"]=False
                session["autosave_status"]="storage_unavailable"
            return
        try:
            result=desktop_exchange(session["process"],{"action":"save_workspace"},None,cancel_event)
        except WorkspaceRejected:
            if session.get("autosave") and not cancel_event.is_set():
                session["autosave_status"]="rejected"
            return
        except Cancelled:
            if session.get("autosave"):
                session["autosave_status"]="deferred"
            return
        except Exception:
            # A broken or timed-out IPC stream must not be reused, even
            # when the autosave was revoked. Revocation never authorizes a
            # new export; retain an owned rootfs container for later recovery.
            if DESKTOP_SESSIONS.get(owner) is session:
                revoked=cancel_event.is_set()
                close_session(owner,sessions=DESKTOP_SESSIONS,lock_held=True,
                              save_rootfs=not revoked,preserve_on_save_failure=True,
                              preserve_container=revoked and bool(session.get("rootfs")))
            return
        if retire_session_if_needed(owner,session,lock_held=True):
            return
        if cancel_event.is_set() or DESKTOP_SESSIONS.get(owner) is not session:
            return
        now=time.monotonic()
        if (not session.get("autosave") or not desktop_autosave_enabled()
                or now>=session.get("autosave_until",0)):
            session["autosave"]=False
            session["autosave_status"]="expired"
            return
        try:
            desktop_checkpoint(owner,session["task"],files=workspace_files(result.get("workspace")),
                               environment=result.get("environment"),image_digest=session.get("image",""))
            if desktop_rootfs_enabled():
                desktop_rootfs_snapshot(owner,session)
            session["autosave_status"]="saved"
        except (Rejected,ValueError,OSError):
            if retire_session_if_needed(owner,session,lock_held=True):
                return
            if session.get("autosave") and not cancel_event.is_set():
                session["autosave_status"]="rejected"
    finally:
        lock.release()
        if session.get("autosave_cancel") is cancel_event:
            session["autosave_cancel"]=None


def desktop_autosave_tick():
    """Schedule bounded autosave work off the IPC server loop.

    Each desktop has one lock shared by manual IPC, autosave and checkpoint
    writes. Revocation sets the cancellation event before waiting for that
    lock, so a long export cannot block the runner's request loop.
    """
    now=time.monotonic()
    for owner,session in list(DESKTOP_SESSIONS.items()):
        if retire_session_if_needed(owner,session):
            continue
        if not session.get("autosave"):
            continue
        if not desktop_autosave_enabled() or now>=session.get("autosave_until",0):
            session["autosave"]=False
            session["autosave_status"]="expired"
            cancel_desktop_autosave(session)
            continue
        if now-session.get("autosave_at",0)<DESKTOP_AUTOSAVE_INTERVAL:
            continue
        if (session["process"].poll() is not None or now-session["last"]>=SESSION_IDLE
                or now-session["created"]>=SESSION_LIFETIME):
            continue
        thread=session.get("autosave_thread")
        if thread is not None and thread.is_alive():
            continue
        session["autosave_at"]=now
        cancel_event=threading.Event()
        thread=threading.Thread(target=desktop_autosave_worker,
            args=(owner,session,cancel_event),daemon=True)
        session["autosave_cancel"]=cancel_event
        session["autosave_thread"]=thread
        try:
            thread.start()
        except RuntimeError:
            session["autosave_cancel"]=None
            session["autosave_status"]="unavailable"
        # One background export at a time; never block this server-loop turn.
        return


def cleanup_unconfirmed_desktop_start(directory,owner,task,pending,session):
    """Attempt only the exact pending startup; keep ambiguity if no ID exists."""
    try:
        if session is not None and DESKTOP_SESSIONS.get(owner) is session:
            # No autosave or rootfs commit on unconfirmed startup; avoid
            # name-based removal before the immutable ID is authenticated.
            close_session(owner,sessions=DESKTOP_SESSIONS,preserve_container=True)
    finally:
        removed=[]
        for identity in rootfs_lifecycle.list_owned_task_container_ids(owner,task):
            info=rootfs_lifecycle.inspect_owned_task_container_id(identity,owner,task)
            if info["name"]==pending["name"] and info["base_image"]==pending["base_image"]:
                removed.append(rootfs_lifecycle.remove_owned_task_container_id(
                    identity,owner,task,expected_name=pending["name"],expected_base=pending["base_image"]))
        clear_removed_desktop_startup_receipt(directory,owner,task,removed)


def desktop_command(owner,task,tool,args,client=None,*,manual=False):
    if not isinstance(owner,str) or not isinstance(task,str) or not re.fullmatch(r"[0-9a-f]{64}",owner) or not re.fullmatch(r"[0-9a-f-]{36}",task):
        raise Rejected("Invalid desktop identity")
    if os.environ.get("DOT_DESKTOP_SESSION_ENABLED")!="1" and tool not in {
            "clear_workspace","delete_task_state","list_workspace","download_workspace_file"}:
        raise Rejected("Desktop session disabled")
    input_action=tool in {"click","type_text","scroll","press_key"}
    expected_frame=None
    if manual and input_action:
        expected_frame=args.get("frame_sha256")
        if not isinstance(expected_frame,str) or not re.fullmatch(r"[0-9a-f]{64}",expected_frame):
            raise Rejected("A fresh desktop frame is required for input")
        args={key:value for key,value in args.items() if key!="frame_sha256"}
    desktop_arguments(tool,args,manual)
    if tool in {"list_workspace","download_workspace_file"}:
        configured=(os.environ.get("DOT_DESKTOP_PERSISTENCE_ENABLED")=="1"
                    and bool(os.environ.get("DOT_DESKTOP_STATE_DIR"))
                    and bool(os.environ.get("DOT_DESKTOP_STATE_KEY_FILE")))
        if not configured:
            if tool=="download_workspace_file":
                raise Rejected("Desktop workspace persistence is not configured")
            return {"ok":True,"data":[{"configured":False,"files":[],
                "text":"Desktop workspace persistence is not configured"}]}
        checkpoint=desktop_checkpoint(owner,task,include_environment=True,allow_missing=True)
        if checkpoint is None:
            if tool=="download_workspace_file":
                raise Rejected("Workspace file not found")
            return {"ok":True,"data":[{"configured":True,"files":[]}]}
        entries=checkpoint.get("files",[])
        if tool=="list_workspace":
            metadata=[]
            for entry in entries:
                if "data" in entry:
                    raw=base64.b64decode(entry["data"],validate=True)
                    metadata.append({"path":entry["name"],"type":"file","size":len(raw),
                                     "executable":bool(entry.get("executable",False))})
                elif "directory" in entry:
                    metadata.append({"path":entry["name"],"type":"directory","size":0})
                elif "symlink" in entry:
                    metadata.append({"path":entry["name"],"type":"symlink","size":0,
                                     "target":entry["symlink"]})
            return {"ok":True,"data":[{"configured":True,"files":metadata}]}
        target=args["path"]
        entry=next((item for item in entries if item.get("name")==target and "data" in item),None)
        if entry is None:
            raise Rejected("Workspace file not found")
        raw=base64.b64decode(entry["data"],validate=True)
        if len(raw)>MAX_DESKTOP_WORKSPACE:
            raise Rejected("Workspace file exceeds download budget")
        return {"ok":True,"data":[{"name":target,"size":len(raw),"data":entry["data"]}]}
    reap_sessions()
    session=DESKTOP_SESSIONS.get(owner)
    if session is not None and session["task"]!=task:
        raise Rejected("Owner already has another desktop task")
    if tool!="delete_task_state":
        if session is not None and retire_session_if_needed(owner,session):
            raise SessionMissing("Desktop task was deleted")
        if desktop_task_retired(owner,task):
            raise SessionMissing("Desktop task was deleted")
    if tool in {"clear_workspace","delete_task_state"}:
        # Do not silently recreate an explicitly deleted checkpoint. Cancel
        # and drain any in-flight autosave before removing the committed file.
        try:
            if session is not None:
                session["autosave"]=False
                session["autosave_status"]="disabled"
                cancel_desktop_autosave(session)
                with desktop_session_lock(session):
                    desktop_checkpoint(owner,task,clear=True,retire=(tool=="delete_task_state"),allow_missing=True)
            else:
                desktop_checkpoint(owner,task,clear=True,retire=(tool=="delete_task_state"),allow_missing=True)
        finally:
            try:
                # Close the exact local IPC first, then remove any matching
                # orphan IDs before deleting the image those containers use.
                if tool=="delete_task_state" and DESKTOP_SESSIONS.get(owner) is session:
                    if (session is not None and session.get("rootfs")
                            and os.environ.get("DOT_DESKTOP_PERSISTENCE_ENABLED")=="1"):
                        # Rootfs container cleanup below uses immutable task IDs,
                        # never the local session name as a deletion target.
                        close_session(owner,sessions=DESKTOP_SESSIONS,preserve_container=True)
                    else:
                        close_session(owner,sessions=DESKTOP_SESSIONS)
            finally:
                if os.environ.get("DOT_DESKTOP_PERSISTENCE_ENABLED")=="1":
                    desktop_rootfs_delete_state(owner,task,retired=(tool=="delete_task_state"))
        label="Desktop task state deleted" if tool=="delete_task_state" else "Workspace checkpoint cleared"
        return {"ok":True,"data":[{"text":label,"mode":"isolated_offline_desktop"}],"frame":""}
    if tool in {"enable_autosave","disable_autosave","renew_autosave"}:
        if session is None:
            raise SessionMissing("Desktop session missing; start first")
        if tool=="enable_autosave":
            cancel_desktop_autosave(session)
            with desktop_session_lock(session):
                if not desktop_autosave_enabled():
                    raise Rejected("Desktop autosave disabled by administrator")
                desktop_state_config()
                session["autosave"]=True
                session["autosave_at"]=time.monotonic()-DESKTOP_AUTOSAVE_INTERVAL
                session["autosave_until"]=time.monotonic()+DESKTOP_AUTOSAVE_LEASE
                session["autosave_status"]="scheduled"
        elif tool=="renew_autosave":
            now=time.monotonic()
            if not desktop_autosave_enabled() or not session.get("autosave") or now>=session.get("autosave_until",0):
                session["autosave"]=False
                session["autosave_status"]="expired"
                cancel_desktop_autosave(session)
                with desktop_session_lock(session):
                    pass
                raise Rejected("Desktop autosave authorization expired")
            session["autosave_until"]=now+DESKTOP_AUTOSAVE_LEASE
            session.setdefault("autosave_status","scheduled")
        else:
            session["autosave"]=False
            session["autosave_status"]="disabled"
            cancel_desktop_autosave(session)
            # A successful revoke ACK means no background checkpoint writer
            # still owns this task's I/O lock.
            with desktop_session_lock(session):
                pass
        return {"ok":True,"data":[{"text":"Desktop autosave "+session["autosave_status"],
            "autosave_enabled":session["autosave"],"mode":"isolated_offline_desktop"}],"frame":""}
    restored = None
    rootfs_image = None
    image_digest=session.get("image","") if session is not None else configured_image("DOT_DESKTOP_SESSION_IMAGE")
    if tool=="restore_workspace":
        if session is not None:
            raise Rejected("Close the existing desktop before restoring")
        rootfs_image=desktop_rootfs_restore_image(owner,task,image_digest)
        try:
            restored=desktop_checkpoint(owner,task,include_environment=True,allow_missing=bool(rootfs_image))
        except CheckpointCorrupt:
            if not rootfs_image:
                raise
            restored=None
    elif tool=="start" and session is None and os.environ.get("DOT_DESKTOP_PERSISTENCE_ENABLED")=="1":
        rootfs_image=desktop_rootfs_restore_image(owner,task,image_digest)
        try:
            restored=desktop_checkpoint(owner,task,include_environment=True,allow_missing=True)
        except CheckpointCorrupt:
            if not rootfs_image:
                raise
            restored=None
    if restored is not None and restored.get("image") and restored["image"]!=image_digest:
        if rootfs_image:
            restored=None
        else:
            raise Rejected("Desktop image digest changed; checkpoint runtime cannot be restored safely")
    if tool in {"save_workspace","save_close"}:
        desktop_state_config()
    if tool=="close":
        close_session(owner,sessions=DESKTOP_SESSIONS,save_rootfs=True)
        return {"ok":True,"data":[{"text":"Desktop closed","mode":"isolated_offline_desktop"}],"frame":""}
    creating=session is None
    if creating:
        if tool not in {"start","restore_workspace"}:
            raise SessionMissing("Desktop session missing; start first")
        if len(SESSIONS)+len(DESKTOP_SESSIONS)>=MAX_SESSIONS:
            raise Rejected("Desktop capacity reached")
    rootfs_creation=creating and desktop_rootfs_enabled()
    directory=desktop_rootfs_config()[0] if rootfs_creation else None
    creation_guard=(desktop_rootfs_transaction(directory,owner,task)
                    if rootfs_creation else contextlib.nullcontext())
    pending=None
    try:
        with creation_guard:
            try:
                if creating:
                    name="dot-"+uuid.uuid4().hex
                    if rootfs_creation:
                        if desktop_task_retired(owner,task):
                            raise SessionMissing("Desktop task was deleted")
                        require_desktop_rootfs_runtime()
                    cmd=desktop_sandbox_command(name,image_digest,owner,task,image_digest,rootfs_image)
                    if rootfs_creation:
                        pending=write_desktop_rootfs_pending_start(
                            directory,owner,task,name,image_digest)
                    proc=(start_session_process(cmd,name,remove_on_setup_failure=False)
                          if rootfs_creation else start_session_process(cmd,name))
                    session={"task":task,"name":name,"process":proc,"created":time.monotonic(),"last":time.monotonic(),
                             "image":image_digest,"rootfs":rootfs_creation,"io_lock":threading.Lock(),
                             "autosave_thread":None,"autosave_cancel":None}
                    DESKTOP_SESSIONS[owner]=session
                # A foreground operation preempts autosave. The shared lock keeps the
                # child IPC stream and encrypted checkpoint transaction single-writer.
                cancel_desktop_autosave(session)
                with desktop_session_lock(session):
                    if DESKTOP_SESSIONS.get(owner) is not session:
                        raise SessionMissing("Desktop session ended during IPC recovery; start first")
                    if pending is not None:
                        # Do not close by name before positive creation proof.
                        if desktop_task_retired(owner,task):
                            raise SessionMissing("Desktop task was deleted")
                    elif retire_session_if_needed(owner,session,lock_held=True):
                        raise SessionMissing("Desktop task was deleted")
                    if rootfs_image and restored is not None:
                        command_action="restore_environment"
                    elif rootfs_image:
                        command_action="start" if tool=="restore_workspace" else tool
                    else:
                        command_action=("restore_workspace" if restored is not None else
                                        "save_workspace" if tool=="save_close" else tool)
                    command = {"action":command_action,**args}
                    if input_action:
                        if not manual:
                            # The child compares a fresh screenshot immediately before input.
                            command["expected_frame"] = command.pop("frame_sha256")
                        else:
                            command["expected_frame"] = expected_frame
                    if restored is not None:
                        if rootfs_image:
                            command["environment"]=restored["environment"]
                        else:
                            command["files"] = restored["files"]
                            if restored["environment"]!={"apps":[],"config":[]}:
                                command["environment"]=restored["environment"]
                    result=desktop_exchange(session["process"],command,client)
                    if pending is not None:
                        # A validated first IPC plus positive live immutable container
                        # identity resolves the pending create under the same stripe.
                        rootfs_runtime.require_container_runtime(session["name"],owner,task,image_digest)
                        clear_desktop_rootfs_pending_start(directory,owner,task,pending)
                        pending=None
                    if retire_session_if_needed(owner,session,lock_held=True):
                        raise SessionMissing("Desktop task was deleted")
                    if rootfs_image:
                        result["data"][0]["rootfs_restored"]=True
                        result["data"][0]["text"]="Desktop started and the authenticated full rootfs snapshot was restored"
                    if restored is not None:
                        result["data"][0]["workspace_restored"]=True
                        if restored.get("_recovered_from_backup"):
                            result["data"][0]["checkpoint_recovered_from_backup"]=True
                            if not rootfs_image:
                                result["data"][0]["text"]="Desktop started and recovered the previous committed workspace checkpoint"
                        elif not rootfs_image:
                            result["data"][0]["text"]="Desktop started and the last committed workspace checkpoint was restored"
                    files = result.pop("workspace",None)
                    environment=result.pop("environment",None)
                    if tool in {"save_workspace","save_close"}:
                        try:
                            saved=desktop_checkpoint(owner,task,files=workspace_files(files),environment=environment,
                                                     image_digest=session.get("image",""))
                            if desktop_rootfs_enabled():
                                desktop_rootfs_snapshot(owner,session)
                        except (Rejected,ValueError,OSError) as exc:
                            # Saving is read-only in the child. Preserve the open desktop
                            # and existing committed checkpoint on admission/storage failure.
                            raise WorkspaceRejected("Workspace checkpoint rejected") from exc
                        result["data"][0]={"text":"Desktop checkpoint saved","file_count":len(saved),
                                           "app_count":len(environment["apps"]) if environment is not None else 0,
                                           "mode":"isolated_offline_desktop"}
                        if tool=="save_close":
                            # Only destroy the live session after encrypted atomic commit.
                            close_session(owner,sessions=DESKTOP_SESSIONS,lock_held=True)
                            return {"ok":True,"data":[{**result["data"][0],"text":"Desktop checkpoint saved and desktop closed","closed":True}],"frame":""}
                    elif files is not None or environment is not None:
                        raise Rejected("Unexpected workspace payload")
                    session["last"]=time.monotonic()
                    if tool=="observe":
                        result["data"][0]["autosave_enabled"]=bool(session.get("autosave"))
                        result["data"][0]["autosave_status"]=session.get("autosave_status","disabled")
                    return result
            except BaseException:
                if pending is not None:
                    # Resolve known creation failures before releasing the
                    # lifecycle stripe. Unknown outcomes retain the receipt
                    # and cannot be falsely acknowledged by deletion.
                    try:
                        cleanup_unconfirmed_desktop_start(directory,owner,task,pending,session)
                    except Exception as exc:
                        raise Rejected("Desktop startup failed; exact cleanup is unconfirmed") from exc
                raise
    except WorkspaceRejected:
        if session is not None:
            session["last"]=time.monotonic()
        raise
    except BaseException:
        if session is not None and DESKTOP_SESSIONS.get(owner) is session:
            close_session(owner,sessions=DESKTOP_SESSIONS,save_rootfs=True,
                          preserve_on_save_failure=True)
        raise


def bounded_fetch(url,client=None):
    proc = subprocess.Popen([sys.executable,__file__,"--fetch"],stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    payload = json.dumps(url).encode()
    deadline = time.monotonic()+25
    try:
        while True:
            check_client(client)
            remaining = deadline-time.monotonic()
            if remaining<=0:
                raise TimeoutError("Fetch deadline")
            try:
                out,_ = proc.communicate(input=payload,timeout=min(.2,remaining))
                break
            except subprocess.TimeoutExpired:
                payload = None
        if proc.returncode == 2:
            raise Rejected("Website snapshot rejected")
        if proc.returncode or len(out)>MAX_HTML:
            raise RuntimeError("Website snapshot failed")
        return out
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=5)


def handle(value,client=None):
    if POISONED:
        return {"ok":False,"status":503}
    if not isinstance(value,dict):
        raise Rejected("Invalid request")
    fields = {"provider","tool","arguments"}
    if value.get("provider") in {"browser_session","desktop_session"}:
        expected = fields|{"owner","task"}
        if set(value) not in (expected,expected|{"manual"}) or not isinstance(value["arguments"],dict):
            raise Rejected("Invalid session request")
        manual = value.get("manual",False)
        if type(manual) is not bool:
            raise Rejected("Invalid manual flag")
        dispatch = desktop_command if value["provider"] == "desktop_session" else session_command
        return dispatch(value["owner"],value["task"],value["tool"],value["arguments"],client,manual=manual)
    if set(value)!=fields:
        raise Rejected("Invalid request")
    args = value["arguments"]
    if not isinstance(args,dict):
        raise Rejected("Invalid arguments")
    key = (value["provider"],value["tool"])
    if key == ("code","run_python") and set(args)=={"code"}:
        code = args["code"]
        if not isinstance(code,str) or not 1<=len(code.encode())<=4096:
            raise Rejected("Invalid code length")
        row = run_sandbox(code.encode(),configured_image("DOT_CODE_IMAGE"),client=client)
    elif key == ("browser","open_url") and set(args)=={"url"}:
        image = configured_image("DOT_BROWSER_IMAGE")
        page = bounded_fetch(args["url"],client)
        row = run_sandbox(page,image,browser=True,client=client)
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
            result = handle(json.loads(raw),self.connection)
        except Cancelled:
            result = {"ok":False,"status":409,"cancelled":True,"cleanup_confirmed":not POISONED}
        except SessionMissing:
            result = {"ok":False,"status":404}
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


class RunnerServer(socketserver.UnixStreamServer):
    def service_actions(self):
        reap_sessions()
        if not POISONED:
            desktop_autosave_tick()


def cleanup_orphaned_containers():
    """Recover task-bound desktop rootfs before removing orphaned containers."""
    stale=subprocess.check_output(["docker","ps","-a","--filter",
        "label=chat2api.dot.ephemeral=1","--format","{{.Names}}"],timeout=15).decode().splitlines()
    removed=0
    retired_removed=set()
    for name in stale:
        if name in retired_removed:
            continue
        if not re.fullmatch(r"dot-[0-9a-f]{32}",name):
            raise RuntimeError("Unexpected labeled container")
        info=rootfs_lifecycle.inspect_desktop_container(name)
        if info is not None and os.environ.get("DOT_DESKTOP_PERSISTENCE_ENABLED")=="1":
            if desktop_task_retired(info["owner"],info["task"]):
                rows=desktop_rootfs_delete_state(info["owner"],info["task"],retired=True)
                retired_removed.update(row["name"] for row in rows)
                removed+=len(rows)
                continue
            # Workspace persistence and full-rootfs persistence are separate
            # opt-in features. Do not create encrypted system snapshots when
            # only the workspace checkpoint feature is enabled.
            if desktop_rootfs_enabled():
                directory,key=desktop_rootfs_config()
                save_verified_desktop_rootfs(
                    name,directory,key,info["owner"],info["task"],info["base_image"])
        ensure_removed(name)
        removed+=1
    return removed


def main():
    if os.environ.get("DOT_BROWSER_SESSION_ENABLED") == "1":
        profile_config()
    global DESKTOP_ROOTFS_IMAGE_READY, DESKTOP_ROOTFS_RUNTIME_IDENTITY
    DESKTOP_ROOTFS_RUNTIME_IDENTITY=None
    if os.environ.get("DOT_DESKTOP_ROOTFS_ENABLED")=="1" and (
            os.environ.get("DOT_DESKTOP_SESSION_ENABLED")!="1"
            or os.environ.get("DOT_DESKTOP_PERSISTENCE_ENABLED")!="1"):
        raise RuntimeError("Rootfs persistence requires desktop session and persistence opt-in")
    if os.environ.get("DOT_DESKTOP_SESSION_ENABLED") == "1":
        desktop_image=configured_image("DOT_DESKTOP_SESSION_IMAGE")
        DESKTOP_ROOTFS_IMAGE_READY=rootfs_lifecycle.image_supports_rootfs(desktop_image)
        if os.environ.get("DOT_DESKTOP_PERSISTENCE_ENABLED") == "1":
            desktop_state_config()
        if desktop_rootfs_enabled():
            if not DESKTOP_ROOTFS_IMAGE_READY:
                raise RuntimeError("DOT_DESKTOP_ROOTFS_ENABLED requires a rootfs-ready desktop image")
            desktop_rootfs_config()
            require_desktop_rootfs_runtime(startup=True)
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
        cleanup_orphaned_containers()
        with RunnerServer(str(path),Handler) as server:
            try:
                os.chmod(path,0o660)
                server.serve_forever()
            finally:
                for owner in list(SESSIONS):
                    close_session(owner)
                for owner in list(DESKTOP_SESSIONS):
                    close_session(owner,sessions=DESKTOP_SESSIONS,wait=False,
                                  save_rootfs=True,preserve_on_save_failure=True)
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
