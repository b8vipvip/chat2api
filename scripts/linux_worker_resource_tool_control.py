"""Authenticated, allowlisted Linux Worker resource diagnostic tool control.

This module only downloads a fixed versioned collector from the paired chat2api
server and invokes a fixed root-owned helper action. It never accepts shell,
path, URL, or arbitrary command input from the administrator UI.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

TOOL_ID = "worker-resource-diagnostic"
REPOSITORY = "b8vipvip/chat2api"
SOURCE = "chat2api-main-worker-tool"
TOOL_FILENAME = "linux_worker_resource_diagnostic.py"
INSTALLED = Path("/var/lib/chat2api-worker/controller/worker_resource_diagnostic.py")
HELPER = Path(os.environ.get(
    "CHAT2API_DEVICE_CONTROLLER_HELPER", "/usr/local/sbin/chat2api-device-controller"
))
WORKER_ID = re.compile(r"^wrk_[A-Za-z0-9_-]{6,100}$")
JOB_ID = re.compile(r"^[a-f0-9]{32}$")
VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
SHA_RE = re.compile(r"^[a-f0-9]{64}$")
MAX_TOOL_BYTES = 300_000
MAX_RESULT_BYTES = 450_000


def _origin(value: str):
    parsed = urlsplit(str(value or ""))
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"}
    ):
        raise ValueError("insecure_tool_origin")
    if not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("invalid_tool_origin")
    return parsed.scheme, parsed.hostname.lower(), parsed.port or (443 if parsed.scheme == "https" else 80)


def _fetch(url: str, expected_origin, limit: int) -> tuple[bytes, dict[str, str]]:
    request = Request(url, headers={
        "Accept": "application/json, text/x-python, */*",
        "User-Agent": "chat2api-worker-resource-tool",
    })
    with urlopen(request, timeout=20) as response:
        final = _origin(response.geturl())
        if final != expected_origin:
            raise ValueError("cross_origin_tool_redirect")
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("resource_tool_payload_too_large")
        headers = {key.lower(): value for key, value in response.headers.items()}
    return data, headers


def _installed_version() -> dict:
    if not INSTALLED.is_file():
        return {"installed": False, "version": None, "sha256": None}
    try:
        data = INSTALLED.read_bytes()
        result = subprocess.run(
            [sys.executable, str(INSTALLED), "--version"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5,
            check=False,
        )
        version = (result.stdout or "").strip()
        return {
            "installed": result.returncode == 0 and bool(VERSION_RE.fullmatch(version)),
            "version": version[:30] if result.returncode == 0 else None,
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
        }
    except (OSError, subprocess.SubprocessError):
        return {"installed": False, "version": None, "sha256": None}


def _update(server: str) -> dict:
    expected_origin = _origin(server)
    base = server.rstrip("/")
    manifest_bytes, _ = _fetch(base + "/bootstrap/worker-resource-diagnostic.json", expected_origin, 32_000)
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    version = str(manifest.get("version") or "")
    digest = str(manifest.get("sha256") or "")
    if (
        manifest.get("tool_id") != TOOL_ID
        or manifest.get("source") != SOURCE
        or manifest.get("repository") != REPOSITORY
        or manifest.get("branch") != "main"
        or manifest.get("filename") != TOOL_FILENAME
        or not VERSION_RE.fullmatch(version)
        or not SHA_RE.fullmatch(digest)
        or type(manifest.get("bytes")) is not int
        or not 0 < manifest["bytes"] <= MAX_TOOL_BYTES
    ):
        raise ValueError("invalid_resource_tool_manifest")

    data, headers = _fetch(
        base + "/bootstrap/worker-resource-diagnostic.py?sha256=" + digest,
        expected_origin, MAX_TOOL_BYTES,
    )
    actual = hashlib.sha256(data).hexdigest()
    if len(data) != manifest["bytes"] or actual != digest:
        raise ValueError("resource_tool_sha256_mismatch")
    if headers.get("x-content-sha256") not in (None, digest):
        raise ValueError("resource_tool_header_digest_mismatch")
    version_line = rb'(?m)^VERSION\s*=\s*"' + re.escape(version.encode("ascii")) + rb'"'
    if not re.search(version_line, data):
        raise ValueError("resource_tool_version_mismatch")
    compile(data.decode("utf-8"), TOOL_FILENAME, "exec")

    current = _installed_version()
    if current.get("installed"):
        old = str(current.get("version") or "")
        if VERSION_RE.fullmatch(old):
            if tuple(map(int, version.split("."))) < tuple(map(int, old.split("."))):
                raise ValueError("resource_tool_downgrade_refused")
            if old == version and current.get("sha256") != digest:
                raise ValueError("resource_tool_version_must_increment")
        if current.get("sha256") == digest:
            return {**current, "updated": False, "source": SOURCE}

    INSTALLED.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(INSTALLED.parent, 0o700)
    fd, name = tempfile.mkstemp(prefix=".resource-tool-", dir=INSTALLED.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(name, 0o600)
        os.replace(name, INSTALLED)
    finally:
        try:
            if os.path.exists(name):
                os.unlink(name)
        except OSError:
            pass
    return {**_installed_version(), "updated": True, "source": SOURCE}


def execute(command: str, arguments: dict, worker_id: str, slot: int, server: str) -> dict:
    if not WORKER_ID.fullmatch(str(worker_id or "")):
        return {"ok": False, "error": "worker_id_invalid"}
    if type(slot) is not int or not 1 <= slot <= 32:
        return {"ok": False, "error": "worker_slot_invalid"}

    if command == "resource_tool_version":
        return {"ok": True, **_installed_version()}

    if command == "resource_tool_update":
        try:
            return {"ok": True, **_update(server)}
        except Exception as exc:
            return {"ok": False, "error": "verified_resource_tool_update_failed",
                    "detail": type(exc).__name__ + ":" + str(exc)[:120]}

    if command == "resource_diagnostic_cancel":
        job_id = str(arguments.get("job_id") or "")
        if not JOB_ID.fullmatch(job_id):
            return {"ok": False, "error": "resource_diagnostic_job_id_invalid"}
        try:
            result = subprocess.run(
                ["sudo", "-n", str(HELPER), "resource-diagnostics-cancel", str(slot), job_id],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=12, check=False,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "resource_diagnostic_cancel_timeout"}
        except OSError:
            return {"ok": False, "error": "resource_diagnostic_cancel_helper_unavailable"}
        if result.returncode != 0:
            return {"ok": False, "error": "resource_diagnostic_cancel_failed",
                    "detail": (result.stderr or result.stdout or "")[-240:]}
        try:
            payload = json.loads((result.stdout or "").strip())
        except ValueError:
            return {"ok": False, "error": "resource_diagnostic_cancel_result_invalid"}
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            return {"ok": False, "error": "resource_diagnostic_cancel_result_invalid"}
        return payload

    if command == "resource_diagnostic_collect":
        job_id = str(arguments.get("job_id") or "")
        if not JOB_ID.fullmatch(job_id):
            return {"ok": False, "error": "resource_diagnostic_job_id_invalid"}
        installed = _installed_version()
        if not installed.get("installed"):
            return {"ok": False, "error": "resource_diagnostic_tool_not_installed"}
        try:
            result = subprocess.run(
                ["sudo", "-n", str(HELPER), "resource-diagnostics", str(slot), job_id],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=85, check=False,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "resource_diagnostic_timeout"}
        except OSError:
            return {"ok": False, "error": "resource_diagnostic_helper_unavailable"}
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "")[-320:]
            if "resource_diagnostic_cancelled" in detail:
                return {"ok": False, "error": "resource_diagnostic_cancelled"}
            return {"ok": False, "error": "resource_diagnostic_failed",
                    "detail": detail[:320]}
        raw = (result.stdout or "").strip()
        if not raw or len(raw.encode("utf-8")) > MAX_RESULT_BYTES:
            return {"ok": False, "error": "resource_diagnostic_result_size_invalid"}
        try:
            payload = json.loads(raw)
        except ValueError:
            return {"ok": False, "error": "resource_diagnostic_result_invalid_json"}
        if (
            not isinstance(payload, dict)
            or payload.get("schema") != "chat2api-worker-resource-diagnostic-v1"
            or payload.get("job_id") != job_id
            or payload.get("worker_slot") != slot
            or payload.get("tool_version") != installed.get("version")
        ):
            return {"ok": False, "error": "resource_diagnostic_result_identity_mismatch"}
        return {"ok": True, "tool_version": installed.get("version"),
                "tool_sha256": installed.get("sha256"), "data": payload}

    return {"ok": False, "error": "resource_tool_command_not_allowed"}
