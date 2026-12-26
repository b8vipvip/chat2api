"""Opt-in Engine byte evidence is local, bounded and never replaces image proof."""
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import chat2api_image_manifest as images

DIGEST = "sha256:" + "a" * 64
REFERENCE = "ghcr.io/b8vipvip/chat2api@" + DIGEST
SHA = "b" * 40
LAYER = "7f3063dd572f"
ANNOUNCE = {"status": "Pulling fs layer", "id": LAYER}


def record(value):
    return json.dumps(value).encode() + b"\n"


def progress(current, total=1000, layer=LAYER):
    return {"status": "Downloading", "id": layer,
            "progressDetail": {"current": current, "total": total}}


def terminal():
    return record({"status": "Digest: " + DIGEST})


def test_only_announced_strictly_advancing_layer_bytes_renew_idle():
    tracker = images.EnginePullProgress(DIGEST)
    assert not tracker.consume(record(progress(10)))  # unannounced
    assert not tracker.consume(record(ANNOUNCE))
    assert tracker.consume(record(progress(10)))
    for bogus in (progress(10), progress(9), progress(11, 2000), progress(-1),
                  progress(True), progress(1001), progress(20, True),
                  progress(20, 1000, "invalid"), progress(20, 1000, "f" * 12),
                  {**progress(20), "status": "Waiting"}):
        assert not tracker.consume(record(bogus))
    assert tracker.consume(record(progress(50)))
    assert tracker.consume(record({"status": "Download complete", "id": LAYER}))
    assert not tracker.consume(record(progress(51)))  # stale completed layer
    assert not tracker.consume(record({"status": "Download complete", "id": LAYER}))
    assert tracker.consume(record({"status": "Pull complete", "id": LAYER}))
    assert not tracker.consume(terminal())
    tracker.finish()


@pytest.mark.parametrize("raw", [
    b'{"errorDetail":{"message":"private query token"}}\n',
    b'{"error":"pull failed"}\n',
    b'{"status":"Downloading","status":"Pull complete"}\n',
    b'{"status":NaN}\n',
    b'not-json\n',
    b'[]\n',
    b'{"status":"Digest: sha256:bad"}\n',
])
def test_engine_protocol_errors_fail_closed(raw):
    tracker = images.EnginePullProgress(DIGEST)
    with pytest.raises(ValueError):
        tracker.consume(raw)


def clear_context(monkeypatch):
    for key in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH", "DOCKER_TLS", "DOCKER_API_VERSION"):
        monkeypatch.delenv(key, raising=False)


def test_engine_command_only_targets_local_default_socket_and_public_digest(monkeypatch):
    clear_context(monkeypatch)
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[1:] == ["context", "show"]:
            return SimpleNamespace(stdout="default\n")
        if args[1:3] == ["context", "inspect"]:
            return SimpleNamespace(stdout="unix:///var/run/docker.sock\n")
        return SimpleNamespace(stdout="1.53\n")

    args = images.engine_pull_command(REFERENCE, run=run)
    assert args[:4] == ["curl", "--disable", "--unix-socket", "/var/run/docker.sock"]
    assert "--location" not in args
    assert "X-Registry-Auth: e30=" in args  # anonymous {}
    parsed = urlsplit(args[-1])
    assert parsed.scheme == "http" and parsed.netloc == "localhost"
    assert parsed.path == "/v1.53/images/create"
    assert parse_qs(parsed.query) == {"fromImage": [REFERENCE], "platform": ["linux/amd64"]}
    assert len(calls) == 3
    for invalid in ("ghcr.io/b8vipvip/chat2api:latest", "ghcr.io/other/private@" + DIGEST):
        with pytest.raises(ValueError):
            images.engine_pull_command(invalid, run=run)
    monkeypatch.setenv("DOCKER_HOST", "tcp://remote.invalid:2376")
    with pytest.raises(ValueError):
        images.engine_pull_command(REFERENCE, run=run)


@pytest.mark.parametrize("context,host", [("remote", "unix:///var/run/docker.sock"),
                                           ("default", "tcp://remote.invalid:2375"),
                                           ("default", "unix:///tmp/other.sock")])
def test_nonlocal_context_is_rejected(monkeypatch, context, host):
    clear_context(monkeypatch)
    def run(args, **kwargs):
        return SimpleNamespace(stdout=context if args[2] == "show" else host)
    with pytest.raises(ValueError):
        images.engine_pull_command(REFERENCE, run=run)


def manifest():
    result = {}
    for service, suffix, digest in (("chat2api", "", DIGEST),
                                    ("video-renderer", "-video-renderer", "sha256:" + "c" * 64)):
        ref = f"ghcr.io/b8vipvip/chat2api{suffix}@{digest}"
        result[service] = {"reference": ref, "digest": digest}
    return {"repository": "b8vipvip/chat2api", "source_commit": SHA,
            "release": "v1.0.0", "platform": "linux/amd64", "images": result}


def test_opt_in_engine_failure_never_retries_cli_or_inspects_partial_pull(monkeypatch):
    monkeypatch.setenv("CHAT2API_UPDATE_ENGINE_PROGRESS", "1")
    clear_context(monkeypatch)
    calls = []
    data = manifest()
    renderer = data["images"]["video-renderer"]["reference"]
    renderer_digest = data["images"]["video-renderer"]["digest"]
    def run(args, **kw):
        calls.append(args)
        if args[1:3] == ["image", "inspect"]:
            raise subprocess.CalledProcessError(1, args)
        if args[1:] == ["context", "show"]:
            return SimpleNamespace(stdout="default")
        if args[1:3] == ["context", "inspect"]:
            return SimpleNamespace(stdout="unix:///var/run/docker.sock")
        return SimpleNamespace(stdout="1.53")

    def pull(args, **kw):
        calls.append(args)
        assert args[0] == "curl" and kw == {"engine_digest": renderer_digest}
        assert parse_qs(urlsplit(args[-1]).query)["fromImage"] == [renderer]
        raise subprocess.TimeoutExpired(args, 240)

    with pytest.raises(subprocess.TimeoutExpired):
        images.pull_verified_images(data, SHA, "v1.0.0", run=run, pull=pull)
    assert [args for args in calls if args[:3] == ["docker", "image", "inspect"]] == [
        ["docker", "image", "inspect", renderer],
    ]
    assert sum(args[0] == "curl" for args in calls) == 1
    assert not any(args[:2] == ["docker", "pull"] for args in calls)


def test_opt_in_engine_success_still_requires_full_image_identity_inspect(monkeypatch):
    monkeypatch.setenv("CHAT2API_UPDATE_ENGINE_PROGRESS", "1")
    clear_context(monkeypatch)
    pulled = set()
    calls = []

    def run(args, **kw):
        calls.append(args)
        if args[1:3] == ["image", "inspect"]:
            if args[-1] not in pulled:
                raise subprocess.CalledProcessError(1, args)
            item = {"Os": "linux", "Architecture": "amd64", "RepoDigests": [args[-1]],
                    "Id": "sha256:" + "d" * 64, "Config": {"Labels": {
                        "org.opencontainers.image.revision": SHA,
                        "org.opencontainers.image.source": "https://github.com/b8vipvip/chat2api"}}}
            return SimpleNamespace(stdout=json.dumps([item]))
        if args[1:] == ["context", "show"]:
            return SimpleNamespace(stdout="default")
        if args[1:3] == ["context", "inspect"]:
            return SimpleNamespace(stdout="unix:///var/run/docker.sock")
        return SimpleNamespace(stdout="1.53")

    def pull(args, **kw):
        ref = parse_qs(urlsplit(args[-1]).query)["fromImage"][0]
        assert kw["engine_digest"] == ref.rsplit("@", 1)[1]
        pulled.add(ref)

    result = images.pull_verified_images(manifest(), SHA, "v1.0.0", run=run, pull=pull)
    assert set(result) == {"chat2api", "video-renderer"}
    assert len([args for args in calls if args[1:3] == ["image", "inspect"]]) == 4


class FakeEngine:
    """Actual local abstract Unix socket and HTTP chunk framing; never Docker."""
    def __init__(self, frames, *, complete=True):
        self.frames = frames
        self.complete = complete
        self.name = "chat2api-fake-engine-" + uuid.uuid4().hex
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.settimeout(3)
        self.listener.bind("\0" + self.name)
        self.listener.listen(1)
        self.request = b""
        self.disconnected = False
        self.thread = threading.Thread(target=self.serve, daemon=True)

    def serve(self):
        try:
            conn, _ = self.listener.accept()
            with conn:
                while b"\r\n\r\n" not in self.request:
                    chunk = conn.recv(4096)
                    if not chunk:
                        return
                    self.request += chunk
                conn.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n")
                for delay, payload in self.frames:
                    time.sleep(delay)
                    conn.sendall(f"{len(payload):x}\r\n".encode() + payload + b"\r\n")
                if self.complete:
                    conn.sendall(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            self.disconnected = True
        finally:
            self.listener.close()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.thread.join(timeout=4)
        assert not self.thread.is_alive()
        assert self.request.startswith(b"POST /v1.53/images/create?")

    @property
    def command(self):
        # Abstract Unix socket only used by this fake server; production
        # selection requires the fixed filesystem socket and default context.
        return ["curl", "--disable", "--abstract-unix-socket", self.name,
                "--noproxy", "*", "--silent", "--show-error", "--fail",
                "--no-buffer", "--request", "POST", "--data", "",
                "http://localhost/v1.53/images/create?fromImage=test"]


needs_socket = pytest.mark.skipif(sys.platform != "linux" or not shutil.which("curl"),
                                   reason="Linux abstract Unix socket and curl")


@needs_socket
def test_http_chunked_fragmented_lines_extend_idle_on_real_bytes():
    announcement = record(ANNOUNCE)
    frames = [(0, announcement[:5]), (0.02, announcement[5:])]
    for value in (10, 20, 30, 40):
        row = record(progress(value))
        frames.extend([(0.12, row[:9]), (0.01, row[9:])])
    frames.append((0.03, terminal()))
    with FakeEngine(frames) as server:
        images.pull_with_progress(server.command, idle_timeout=0.35, max_timeout=2,
                                  engine_digest=DIGEST)


@needs_socket
def test_http_stalled_duplicate_or_reverse_bytes_timeout_and_close_connection():
    frames = [(0, record(ANNOUNCE)), (0.02, record(progress(10)))]
    frames.extend((0.04, record(progress(10 if i % 2 else 9))) for i in range(100))
    with FakeEngine(frames) as server:
        with pytest.raises(subprocess.TimeoutExpired) as exc:
            images.pull_with_progress(server.command, idle_timeout=0.3, max_timeout=2,
                                      engine_digest=DIGEST)
        assert exc.value.timeout == 0.3
    assert server.disconnected


@needs_socket
def test_http_continuing_bytes_cannot_extend_absolute_deadline():
    frames = [(0, record(ANNOUNCE))]
    frames.extend((0.04, record(progress(i + 1))) for i in range(100))
    with FakeEngine(frames) as server:
        with pytest.raises(subprocess.TimeoutExpired) as exc:
            images.pull_with_progress(server.command, idle_timeout=0.3, max_timeout=0.65,
                                      engine_digest=DIGEST)
        assert exc.value.timeout == 0.65
    assert server.disconnected


@needs_socket
@pytest.mark.parametrize("frames,complete", [
    ([], True),
    ([(0, terminal()[:-1])], True),  # partial NDJSON line
    ([(0, record({"errorDetail": {"message": "should not be logged"}})), (0, terminal())], True),
    ([(0, record(ANNOUNCE)), (0, record(progress(10)))], False),  # interrupted HTTP framing
])
def test_http_empty_error_partial_and_disconnected_stream_fail(frames, complete):
    with FakeEngine(frames, complete=complete) as server:
        with pytest.raises((ValueError, subprocess.SubprocessError)):
            images.pull_with_progress(server.command, idle_timeout=1, max_timeout=3,
                                      engine_digest=DIGEST)


def emitter(frames):
    source = "import os,sys,time\nfor delay, data in " + repr(frames) + ":\n time.sleep(delay)\n os.write(1,data)"
    return [sys.executable, "-u", "-c", source]


def test_subprocess_fragmented_engine_records_renew_idle_without_changing_cap():
    row = record(ANNOUNCE)
    frames = [(0, row[:6]), (0.02, row[6:])]
    for current in (10, 20, 30):
        frames.append((0.15, record(progress(current))))
    frames.append((0.02, terminal()))
    images.pull_with_progress(emitter(frames), idle_timeout=0.3, max_timeout=2,
                              engine_digest=DIGEST)


@pytest.mark.parametrize("advancing", [False, True])
def test_subprocess_engine_idle_and_absolute_deadlines(advancing):
    frames = [(0, record(ANNOUNCE))]
    frames.extend((0.04, record(progress(i + 1 if advancing else 10))) for i in range(100))
    with pytest.raises(subprocess.TimeoutExpired) as exc:
        images.pull_with_progress(emitter(frames), idle_timeout=0.3, max_timeout=0.7,
                                  engine_digest=DIGEST)
    assert exc.value.timeout == (0.7 if advancing else 0.3)


@pytest.mark.parametrize("frames", [[], [(0, terminal()[:-1])],
                                     [(0, record({"errorDetail": {"message": "secret"}}))]])
def test_subprocess_engine_empty_partial_or_error_is_not_success(frames):
    with pytest.raises(ValueError):
        images.pull_with_progress(emitter(frames), idle_timeout=1, max_timeout=2,
                                  engine_digest=DIGEST)
