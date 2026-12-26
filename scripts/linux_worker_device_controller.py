#!/usr/bin/env python3
"""Single per-device Linux controller for all logical Workers.

Only this process owns the outbound control-plane websocket. Worker 2..N are
logical identities multiplexed over the primary socket; they share the device
proxy and pairing authority while keeping an independent Chrome profile/window.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

import websockets

if __package__:
    from . import linux_worker_agent_v44 as legacy
    from . import native_page_tool_control
    from . import linux_worker_resource_tool_control
else:
    import linux_worker_agent_v44 as legacy
    import native_page_tool_control
    import linux_worker_resource_tool_control

try:
    if __package__:
        from .linux_worker_resource_probe import collect_host_resources
    else:
        from linux_worker_resource_probe import collect_host_resources
except Exception:  # Keep older or partially upgraded Worker bundles diagnosable.
    collect_host_resources = None

AGENT_VERSION = "0.3.20"
CONFIG = Path(os.environ.get("CHAT2API_WORKER_CONFIG", "/etc/chat2api-worker/worker.json"))
REGISTRY = Path(os.environ.get("CHAT2API_DEVICE_WORKERS", "/var/lib/chat2api-worker/controller/workers.json"))
CONTROLLER_HELPER = Path(os.environ.get("CHAT2API_DEVICE_CONTROLLER_HELPER", "/usr/local/sbin/chat2api-device-controller"))
REPO_DIR = Path(__file__).resolve().parents[1]
MANIFEST = REPO_DIR / "chrome_extension" / "manifest.json"
HEARTBEAT_SECONDS = 15.0
BINDING_RETRY_SECONDS = 20.0
BINDING_BOUND_POLL_SECONDS = 60.0
MAX_DIAGNOSTIC_CHARS = 450_000
REMOTE_MODULES: dict[int, tuple[Any, Any]] = {}


def _manifest_version() -> str:
    try:
        return str(json.loads(MANIFEST.read_text(encoding="utf-8")).get("version") or "")[:40]
    except Exception:
        return ""


def _server_from_websocket(websocket_url: str) -> str:
    parsed = urlsplit(str(websocket_url or ""))
    scheme = "https" if parsed.scheme == "wss" else "http" if parsed.scheme == "ws" else ""
    if not scheme or not parsed.netloc:
        raise ValueError("Invalid Worker websocket URL")
    return urlunsplit((scheme, parsed.netloc, "", "", "")).rstrip("/")


def _websocket_failure_details(exc: Exception, websocket_url: str) -> dict[str, Any]:
    """Return safe, actionable connection diagnostics without exposing URL secrets."""
    parsed = urlsplit(str(websocket_url or ""))
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    reason = str(getattr(response, "reason_phrase", "") or "")[:120]
    headers = getattr(response, "headers", {}) or {}
    if hasattr(headers, "get"):
        server = str(headers.get("Server") or "")[:80]
        content_type = str(headers.get("Content-Type") or "")[:100]
    else:
        server = ""
        content_type = ""
    return {
        "error_type": type(exc).__name__[:100],
        "http_status": int(status) if isinstance(status, int) else None,
        "http_reason": reason,
        "server": server,
        "content_type": content_type,
        "host": str(parsed.hostname or "")[:255],
        "port": parsed.port,
        "path": str(parsed.path or "")[:160],
    }


def _slot_layout(slot: int) -> dict[str, Any]:
    slot = int(slot)
    if slot < 1 or slot > 32:
        raise ValueError("worker_slot_out_of_range")
    if slot == 1:
        return {
            "slot": 1,
            "display": ":99",
            "cdp": 9222,
            "profile": "/home/chat2api/.config/chat2api-chrome-worker-01",
            "chrome_unit": "chat2api-chrome.service",
            "xvfb_unit": "chat2api-xvfb.service",
        }
    return {
        "slot": slot,
        "display": f":{98 + slot}",
        "cdp": 9221 + slot,
        "profile": f"/home/chat2api/.config/chat2api-chrome-worker-{slot:02d}",
        "chrome_unit": f"chat2api-chrome-slot{slot}.service",
        "xvfb_unit": f"chat2api-xvfb-slot{slot}.service",
    }


def _service_active(unit: str) -> bool:
    return subprocess.run(["systemctl", "is-active", "--quiet", unit], check=False).returncode == 0


def _slot_runtime_ready(slot: int) -> dict[str, Any]:
    """Require the intended Chrome profile and CDP endpoint, not just active units."""
    layout = _slot_layout(slot)
    xvfb_active = _service_active(str(layout["xvfb_unit"]))
    chrome_active = _service_active(str(layout["chrome_unit"]))
    profile = str(layout["profile"])
    try:
        process = subprocess.run(
            ["ps", "-u", "chat2api", "-o", "args="],
            capture_output=True, text=True, timeout=5, check=False,
        )
        profile_process = process.returncode == 0 and ("--user-data-dir=" + profile) in (process.stdout or "")
    except (OSError, subprocess.TimeoutExpired):
        profile_process = False
    cdp_ready = False
    cdp_browser = ""
    try:
        with urlopen(f"http://127.0.0.1:{int(layout['cdp'])}/json/version", timeout=3) as response:
            payload = json.loads(response.read(65536).decode("utf-8", errors="replace"))
            cdp_browser = str(payload.get("Browser") or "")[:120]
            cdp_ready = 200 <= int(getattr(response, "status", 200)) < 300 and bool(cdp_browser)
    except Exception:
        cdp_ready = False
    return {
        "xvfb_active": xvfb_active,
        "chrome_active": chrome_active,
        "profile_process": profile_process,
        "cdp_ready": cdp_ready,
        "cdp_browser": cdp_browser,
        "ready": bool(xvfb_active and chrome_active and profile_process and cdp_ready),
    }


def _removed_slot_artifacts(slot: int) -> list[str]:
    """Prove absence independently of the helper receipt, without starting a service.

    A failed/unknown probe is not evidence of cleanup.  Keep diagnostics as
    bounded reason labels rather than returning command output (process args
    or service details could contain credentials).
    """
    layout = _slot_layout(slot)
    problems: list[str] = []
    profile = str(layout["profile"])
    units = (str(layout["chrome_unit"]), str(layout["xvfb_unit"]))
    for name, path in (
        ("profile", Path(profile)),
        ("chrome_unit", Path("/etc/systemd/system") / units[0]),
        ("xvfb_unit", Path("/etc/systemd/system") / units[1]),
    ):
        try:
            path.lstat()  # unlike exists(), this also detects dangling symlinks
        except FileNotFoundError:
            pass
        except OSError:
            problems.append(name + "_unverified")
        else:
            problems.append(name + "_present")

    for unit in units:
        try:
            result = subprocess.run(
                ["systemctl", "show", "--property=LoadState", "--property=ActiveState", unit],
                capture_output=True, text=True, timeout=5, check=False,
            )
            states = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        except (OSError, subprocess.TimeoutExpired, UnicodeError):
            problems.append("unit_state_unverified")
            continue
        # A still-loaded unit can be rediscovered outside /etc/systemd/system.
        # Only a not-found unit that is inactive/failed is safe to acknowledge.
        if (result.returncode != 0 or result.stderr.strip()
                or not states.get("LoadState") or not states.get("ActiveState")):
            problems.append("unit_state_unverified")
        elif states["LoadState"] != "not-found" or states["ActiveState"] not in {"inactive", "failed"}:
            problems.append("unit_still_present_or_active")

    try:
        process = subprocess.run(
            ["ps", "-ww", "-u", "chat2api", "-o", "args="],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if process.returncode != 0 or process.stderr.strip():
            problems.append("process_state_unverified")
        else:
            profile_arg = "--user-data-dir=" + profile
            display = str(layout["display"])
            for line in process.stdout.splitlines():
                args = line.split()
                if not args:
                    continue
                owns_profile = profile_arg in args or any(
                    left == "--user-data-dir" and right == profile
                    for left, right in zip(args, args[1:])
                )
                owns_display = Path(args[0]).name == "Xvfb" and display in args[1:]
                if owns_profile or owns_display:
                    problems.append("worker_process_present")
                    break
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        problems.append("process_state_unverified")

    try:
        port = subprocess.run(
            ["ss", "-ltnH", f"sport = :{int(layout['cdp'])}"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if port.returncode != 0 or port.stderr.strip():
            problems.append("cdp_port_unverified")
        elif port.stdout.strip():
            problems.append("cdp_listener_present")
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        problems.append("cdp_port_unverified")
    return sorted(set(problems))


def _fresh_slot_artifacts(slot: int) -> list[str]:
    """A missing local identity is not permission to reuse a host profile."""
    layout = _slot_layout(slot)
    problems = _removed_slot_artifacts(slot)
    display = str(layout["display"]).removeprefix(":")
    extra_paths = (
        ("display_socket", Path("/tmp/.X11-unix") / ("X" + display)),
        ("display_lock", Path("/tmp") / (".X" + display + "-lock")),
        ("chrome_unit_wants", Path("/etc/systemd/system/multi-user.target.wants") / str(layout["chrome_unit"])),
        ("xvfb_unit_wants", Path("/etc/systemd/system/multi-user.target.wants") / str(layout["xvfb_unit"])),
    )
    for name, path in extra_paths:
        try:
            path.lstat()
        except FileNotFoundError:
            pass
        except OSError:
            problems.append(name + "_unverified")
        else:
            problems.append(name + "_present")
    return sorted(set(problems))


def _registry_rows() -> list[dict[str, Any]]:
    try:
        raw = REGISTRY.read_text(encoding="utf-8")
    except FileNotFoundError:
        # A missing registry is valid only on first boot. Other I/O failures
        # must not be mistaken for an empty device and later overwritten.
        return []
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("worker_registry_corrupt") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("workers"), list):
        raise ValueError("worker_registry_schema_invalid")

    result: list[dict[str, Any]] = []
    worker_ids: set[str] = set()
    worker_slots: set[int] = set()
    for row in payload["workers"]:
        if not isinstance(row, dict):
            raise ValueError("worker_registry_row_invalid")
        worker_id = row.get("worker_id")
        slot = row.get("worker_slot")
        if (not isinstance(worker_id, str) or not worker_id.startswith("wrk_")
                or type(slot) is not int or not 2 <= slot <= 32):
            raise ValueError("worker_registry_identity_invalid")
        if worker_id in worker_ids or slot in worker_slots:
            raise ValueError("worker_registry_duplicate_identity_or_slot")
        worker_ids.add(worker_id)
        worker_slots.add(slot)
        result.append({
            "worker_id": worker_id,
            "worker_slot": slot,
            "device_name": str(row.get("device_name") or "")[:80],
        })
    return sorted(result, key=lambda item: item["worker_slot"])


def _save_registry(rows: list[dict[str, Any]]) -> None:
    REGISTRY.parent.mkdir(parents=True, exist_ok=True)
    temp = REGISTRY.with_suffix(".tmp")
    temp.write_text(json.dumps({"revision": 127, "workers": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(temp, 0o600)
    temp.replace(REGISTRY)


def _register_child(worker_id: str, slot: int, device_name: str) -> None:
    """Idempotently register one logical Worker without stealing another slot."""
    rows = _registry_rows()
    same_id = next((row for row in rows if row["worker_id"] == worker_id), None)
    slot_owner = next((row for row in rows if int(row["worker_slot"]) == int(slot)), None)
    if same_id:
        if int(same_id["worker_slot"]) != int(slot):
            raise ValueError("worker_identity_slot_conflict")
        # Refresh descriptive metadata only; repeated provisioning is safe.
        same_id["device_name"] = device_name[:80]
        _save_registry(rows)
        return
    if slot_owner:
        raise ValueError("worker_slot_already_owned")
    rows.append({"worker_id": worker_id, "worker_slot": int(slot), "device_name": device_name[:80]})
    _save_registry(rows)


def _reconcile_stale_slot_owner(worker_id: str, slot: int, device_name: str) -> dict[str, Any]:
    """A stopped browser can still hold another account's cookies.

    Report conflicting ownership to the server. Only an explicit, owner-bound
    removal can release another identity's slot, even when the host is idle.
    """
    rows = _registry_rows()
    owner = next((row for row in rows if int(row["worker_slot"]) == int(slot)), None)
    if not owner:
        return {"reclaimed": False, "reason": "slot_owner_missing"}
    if owner["worker_id"] == worker_id:
        return {"reclaimed": True, "already_owned": True, "previous_worker_id": owner["worker_id"]}

    runtime = _slot_runtime_ready(slot)
    runtime_in_use = any(bool(runtime.get(key)) for key in (
        "xvfb_active", "chrome_active", "profile_process", "cdp_ready"
    ))
    return {
        "reclaimed": False,
        "reason": "slot_runtime_active" if runtime_in_use else "slot_owner_confirmation_required",
        "previous_worker_id": owner["worker_id"],
        "runtime": runtime,
    }


def _target(config: dict[str, Any], worker_id: str) -> dict[str, Any] | None:
    primary_id = str(config.get("worker_id") or "")
    if worker_id == primary_id:
        return {"worker_id": primary_id, "worker_slot": 1, "device_name": str(config.get("extension_name") or "")}
    return next((row for row in _registry_rows() if row["worker_id"] == worker_id), None)


def _load_remote_modules(slot: int) -> tuple[Any, Any]:
    cached = REMOTE_MODULES.get(slot)
    if cached:
        return cached
    layout = _slot_layout(slot)
    remote_path = REPO_DIR / "scripts" / "linux_worker_remote_login.py"
    clipboard_path = REPO_DIR / "scripts" / "linux_worker_remote_clipboard_v45.py"
    remote_name = f"chat2api_remote_login_slot_{slot}"
    clipboard_name = f"chat2api_remote_clipboard_slot_{slot}"
    previous = {key: os.environ.get(key) for key in (
        "CHAT2API_LOGIN_DISPLAY", "CHAT2API_LOGIN_CHROME_PROFILE", "CHAT2API_LOGIN_CHROME_DEBUG_URL"
    )}
    os.environ["CHAT2API_LOGIN_DISPLAY"] = str(layout["display"])
    os.environ["CHAT2API_LOGIN_CHROME_PROFILE"] = str(layout["profile"])
    os.environ["CHAT2API_LOGIN_CHROME_DEBUG_URL"] = f"http://127.0.0.1:{layout['cdp']}"
    try:
        spec = importlib.util.spec_from_file_location(remote_name, remote_path)
        if not spec or not spec.loader:
            raise RuntimeError("remote_login_module_unavailable")
        remote = importlib.util.module_from_spec(spec)
        sys.modules[remote_name] = remote
        spec.loader.exec_module(remote)
        canonical = sys.modules.get("linux_worker_remote_login")
        sys.modules["linux_worker_remote_login"] = remote
        try:
            clip_spec = importlib.util.spec_from_file_location(clipboard_name, clipboard_path)
            if not clip_spec or not clip_spec.loader:
                raise RuntimeError("remote_clipboard_module_unavailable")
            clipboard = importlib.util.module_from_spec(clip_spec)
            sys.modules[clipboard_name] = clipboard
            clip_spec.loader.exec_module(clipboard)
        finally:
            if canonical is None:
                sys.modules.pop("linux_worker_remote_login", None)
            else:
                sys.modules["linux_worker_remote_login"] = canonical
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    REMOTE_MODULES[slot] = (remote, clipboard)
    return remote, clipboard


def _generation_health() -> dict[str, Any] | None:
    try:
        value = legacy._generation_health_state()
    except Exception:
        return None
    return dict(value) if isinstance(value, dict) else None


def _health(slot: int) -> dict[str, Any]:
    layout = _slot_layout(slot)
    xray = _service_active("chat2api-xray.service")
    xvfb = _service_active(str(layout["xvfb_unit"]))
    chrome = _service_active(str(layout["chrome_unit"]))
    try:
        proxy_summary = legacy.base._current_proxy_summary() if xray else None
    except Exception:
        proxy_summary = None
    has_proxy = isinstance(proxy_summary, dict)
    status = "degraded" if not (xray and xvfb and chrome) else ("waiting_login" if has_proxy else "waiting_proxy")
    metadata: dict[str, Any] = {"services": {"xray": xray, "xvfb": xvfb, "chrome": chrome}, "device_controller_revision": 130, "worker_slot": slot}
    if slot == 1 and callable(collect_host_resources):
        try:
            metadata["host_resources"] = collect_host_resources()
        except Exception as exc:
            metadata["host_resources"] = {"schema_version": 1, "health": "unknown", "error": type(exc).__name__}
    if proxy_summary:
        metadata["proxy_summary"] = proxy_summary
    generation = _generation_health()
    if generation:
        metadata["generation_backend_health"] = generation
        if generation.get("fresh") is True and generation.get("ready") is False:
            status = "degraded"
    return {
        "hostname": socket.gethostname(),
        "platform": "linux",
        "arch": legacy.base.platform.machine(),
        "os_version": legacy.base.platform.freedesktop_os_release().get("PRETTY_NAME", "Linux"),
        "agent_version": AGENT_VERSION,
        "chrome_bridge_version": _manifest_version(),
        "status": status,
        "proxy_status": "error" if not xray else ("connected" if has_proxy else "waiting"),
        "metadata": metadata,
    }


def _run_helper(action: str, slot: int, *, timeout: int = 90,
                extra_args: tuple[str, ...] = ()) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sudo", "-n", str(CONTROLLER_HELPER), action, str(int(slot)), "", *extra_args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _diagnostics(slot: int) -> dict[str, Any]:
    try:
        result = _run_helper("diagnostics", slot, timeout=30)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "diagnostics_timeout"}
    except OSError:
        return {"ok": False, "error": "diagnostics_helper_launch_failed"}
    if result.returncode != 0:
        return {"ok": False, "error": "diagnostics_helper_failed", "detail": (result.stderr or "")[-240:]}
    logs = str(result.stdout or "")
    if len(logs) > MAX_DIAGNOSTIC_CHARS:
        logs = "[chat2api] diagnostics truncated to newest output\n" + logs[-MAX_DIAGNOSTIC_CHARS:]
    return {"ok": True, "filename": f"chat2api-worker-slot{slot}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}.log", "logs": logs, "truncated": False}


def _execute(config: dict[str, Any], target: dict[str, Any], command: str, arguments: dict[str, Any]) -> dict[str, Any]:
    slot = int(target["worker_slot"])
    primary = slot == 1
    if command in {"resource_tool_version", "resource_tool_update", "resource_diagnostic_collect", "resource_diagnostic_cancel"}:
        server = _server_from_websocket(str(config.get("websocket_url") or ""))
        return linux_worker_resource_tool_control.execute(
            command, arguments, str(target["worker_id"]), slot, server)
    if command in {"native_page_version", "native_page_update",
                   "native_page_start", "native_page_status", "native_page_chunk"}:
        server = _server_from_websocket(str(config.get("websocket_url") or ""))
        return native_page_tool_control.execute(
            command, arguments, str(target["worker_id"]), slot, server)
    if command == "health_check":
        return {"ok": True, "health": _health(slot)}
    if command == "provision_worker":
        if not primary:
            return {"ok": False, "error": "controller_only_command"}
        worker_id = str(arguments.get("worker_id") or "")
        device_name = str(arguments.get("device_name") or "")[:80]
        try:
            child_slot = int(arguments.get("worker_slot") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "invalid_worker_slot"}
        if not worker_id.startswith("wrk_") or not (2 <= child_slot <= 32):
            return {"ok": False, "error": "invalid_worker_identity"}

        def provision_event(stage: str, **fields: Any) -> None:
            # systemd captures controller stdout in the primary Agent journal.
            # These structured markers make a lost command acknowledgement
            # distinguishable from a host-side install/service failure.
            record = {"event": "worker_provision", "stage": stage, "worker_id": worker_id,
                      "worker_slot": child_slot, "at_epoch": time.time(), **fields}
            print("[chat2api-provision] " + json.dumps(record, ensure_ascii=False, sort_keys=True), flush=True)

        started = time.monotonic()
        provision_event("received")
        # Retries after a lost websocket acknowledgement must converge on the
        # existing host registration, never replace a different Worker in slot N.
        rows = _registry_rows()
        registered = next((row for row in rows if row["worker_id"] == worker_id), None)
        slot_owner = next((row for row in rows if int(row["worker_slot"]) == child_slot), None)
        if registered:
            if int(registered["worker_slot"]) != child_slot:
                provision_event("identity_conflict", existing_slot=int(registered["worker_slot"]))
                return {"ok": False, "error": "worker_identity_slot_conflict"}
            runtime = _slot_runtime_ready(child_slot)
            if runtime["ready"]:
                _register_child(worker_id, child_slot, device_name)
                _load_remote_modules(child_slot)
                provision_event("already_registered", elapsed_ms=int((time.monotonic()-started)*1000), runtime=runtime)
                return {"ok": True, "worker_id": worker_id, "worker_slot": child_slot, "already_registered": True, "profile": _slot_layout(child_slot)["profile"]}
            # The registry may have been committed before a previous helper
            # failure or lost acknowledgement. Do not mistake identity presence
            # for successful provisioning; continue through the idempotent helper.
            provision_event("registered_runtime_not_ready", runtime=runtime)
        if slot_owner and slot_owner["worker_id"] != worker_id:
            reconciliation = _reconcile_stale_slot_owner(worker_id, child_slot, device_name)
            if not reconciliation.get("reclaimed"):
                provision_event(
                    "slot_conflict",
                    existing_worker_id=slot_owner["worker_id"],
                    reason=reconciliation.get("reason"),
                    runtime=reconciliation.get("runtime"),
                )
                return {
                    "ok": False,
                    "error": "worker_slot_already_owned",
                    "worker_id": slot_owner["worker_id"],
                    "worker_slot": child_slot,
                    "reason": reconciliation.get("reason"),
                    "runtime": reconciliation.get("runtime"),
                }
        # An unregistered Slot may still hold another login profile after
        # a crash or a damaged registry. Never restart/reuse that Slot on
        # the strength of a new central reservation alone. The new helper
        # repeats the proof under its host lifecycle lock before mutation.
        fresh = registered is None
        if fresh:
            artifacts = _fresh_slot_artifacts(child_slot)
            if artifacts:
                provision_event("unregistered_slot_artifacts", artifacts=artifacts)
                return {"ok": False, "error": "worker_unregistered_slot_artifacts_present",
                        "worker_slot": child_slot, "artifacts": artifacts}
            if any(row["worker_id"] == worker_id or int(row["worker_slot"]) == child_slot
                   for row in _registry_rows()):
                return {"ok": False, "error": "worker_slot_ownership_changed", "worker_slot": child_slot}
        helper_action = "provision-new" if fresh else "provision"
        provision_event("helper_started", timeout_seconds=120, mode="fresh" if fresh else "owned")
        try:
            result = _run_helper(helper_action, child_slot, timeout=120, extra_args=(worker_id,))
        except subprocess.TimeoutExpired:
            # If systemd completed despite the helper timeout, finish the
            # registry commit. Otherwise keep the server-side identity pending.
            layout = _slot_layout(child_slot)
            runtime = _slot_runtime_ready(child_slot)
            if not fresh and runtime["ready"]:
                # Only a durable pre-existing exact local identity can
                # recover a lost helper ACK. A new unregistered runtime may
                # have appeared while the helper was blocked on the lock.
                try:
                    _register_child(worker_id, child_slot, device_name)
                    _load_remote_modules(child_slot)
                except Exception as exc:
                    provision_event("timeout_recovery_registry_failed", error=type(exc).__name__, runtime=runtime)
                    return {"ok": False, "error": "worker_registry_commit_failed_after_timeout"}
                provision_event("recovered_after_timeout", elapsed_ms=int((time.monotonic()-started)*1000), runtime=runtime)
                return {"ok": True, "worker_id": worker_id, "worker_slot": child_slot, "recovered_after_timeout": True, "profile": layout["profile"]}
            provision_event("helper_timeout", elapsed_ms=int((time.monotonic()-started)*1000), runtime=runtime)
            return {"ok": False, "error": "worker_provision_timeout", **runtime}
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "")[-1200:]
            provision_event("helper_failed", exit_code=int(result.returncode),
                            elapsed_ms=int((time.monotonic()-started)*1000), detail=detail)
            return {"ok": False, "error": "worker_provision_failed", "helper_exit_code": int(result.returncode), "detail": detail[-600:]}
        layout = _slot_layout(child_slot)
        try:
            receipt = json.loads((result.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            receipt = None
        if (not isinstance(receipt, dict) or receipt.get("ok") is not True
                or type(receipt.get("slot")) is not int or receipt["slot"] != child_slot
                or receipt.get("profile") != layout["profile"]
                or type(receipt.get("cdp_port")) is not int or receipt["cdp_port"] != layout["cdp"]):
            provision_event("helper_receipt_unverified")
            return {"ok": False, "error": "worker_provision_receipt_unverified", "worker_slot": child_slot}
        provision_event("helper_succeeded", elapsed_ms=int((time.monotonic()-started)*1000),
                        stdout=(result.stdout or "")[-500:])
        try:
            _register_child(worker_id, child_slot, device_name)
            _load_remote_modules(child_slot)
        except Exception as exc:
            provision_event("registry_commit_failed", error=type(exc).__name__,
                            detail=str(exc)[:400], elapsed_ms=int((time.monotonic()-started)*1000))
            return {"ok": False, "error": "worker_registry_commit_failed"}
        provision_event("completed", elapsed_ms=int((time.monotonic()-started)*1000))
        return {"ok": True, "worker_id": worker_id, "worker_slot": child_slot, "profile": _slot_layout(child_slot)["profile"]}
    if command == "remove_worker_slot":
        if not primary:
            return {"ok": False, "error": "worker_removal_via_primary_only"}
        worker_id = str(arguments.get("worker_id") or "")
        try:
            child_slot = int(arguments.get("worker_slot") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "invalid_worker_slot"}
        if not worker_id.startswith("wrk_") or not (2 <= child_slot <= 32):
            return {"ok": False, "error": "invalid_worker_identity"}
        registered = next((row for row in _registry_rows() if row["worker_id"] == worker_id), None)
        if registered and arguments.get("expected_previous_worker_id"):
            # A delayed orphan cleanup must never fall through to normal
            # removal after the replacement Worker has been provisioned.
            return {"ok": False, "error": "orphan_worker_owner_changed", "worker_slot": child_slot}
        if not registered:
            owner = next((row for row in _registry_rows() if int(row["worker_slot"]) == child_slot), None)
            if owner is not None:
                expected_previous = str(arguments.get("expected_previous_worker_id") or "")
                if not expected_previous or expected_previous != str(owner["worker_id"]):
                    return {"ok": False, "error": "worker_slot_owned_by_another_identity",
                            "worker_id": owner["worker_id"], "worker_slot": child_slot}
                # This destructive path is enabled only by an explicit server
                # authorization naming the exact previous identity. The helper
                # still stops and verifies this Slot's own services/profile.
                try:
                    result = _run_helper("remove-worker", child_slot, timeout=120)
                except subprocess.TimeoutExpired:
                    return {"ok": False, "error": "orphan_worker_host_removal_timeout",
                            "previous_worker_id": expected_previous, "worker_slot": child_slot}
                if result.returncode != 0:
                    return {"ok": False, "error": "orphan_worker_host_removal_failed",
                            "previous_worker_id": expected_previous,
                            "detail": (result.stderr or result.stdout or "")[-800:]}
                try:
                    payload = json.loads((result.stdout or "").strip().splitlines()[-1])
                except (ValueError, IndexError):
                    return {"ok": False, "error": "orphan_worker_host_removal_invalid_result",
                            "previous_worker_id": expected_previous}
                if (not isinstance(payload, dict) or payload.get("ok") is not True
                        or type(payload.get("slot")) is not int or payload["slot"] != child_slot):
                    return {"ok": False, "error": "orphan_worker_host_removal_unconfirmed",
                            "previous_worker_id": expected_previous}
                artifacts = _removed_slot_artifacts(child_slot)
                if artifacts:
                    return {"ok": False, "error": "orphan_worker_host_removal_unconfirmed",
                            "previous_worker_id": expected_previous, "artifacts": artifacts}
                rows = [row for row in _registry_rows()
                        if not (row["worker_id"] == expected_previous
                                and int(row["worker_slot"]) == child_slot)]
                _save_registry(rows)
                REMOTE_MODULES.pop(child_slot, None)
                return {**payload, "ok": True, "worker_id": worker_id,
                        "worker_slot": child_slot, "orphan_owner_removed": True,
                        "previous_worker_id": expected_previous, "host_cleanup_verified": True}
            artifacts = _removed_slot_artifacts(child_slot)
            if artifacts:
                return {"ok": False, "error": "worker_registry_missing_host_artifacts_present",
                        "worker_slot": child_slot, "artifacts": artifacts}
            return {"ok": True, "worker_id": worker_id, "worker_slot": child_slot,
                    "already_removed": True, "host_cleanup_verified": True}
        if int(registered["worker_slot"]) != child_slot:
            return {"ok": False, "error": "worker_identity_slot_conflict",
                    "registered_slot": int(registered["worker_slot"])}
        try:
            result = _run_helper("remove-worker", child_slot, timeout=120)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "worker_host_removal_timeout"}
        if result.returncode != 0:
            return {"ok": False, "error": "worker_host_removal_failed",
                    "detail": (result.stderr or result.stdout or "")[-800:]}
        try:
            payload = json.loads((result.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {"ok": False, "error": "worker_host_removal_invalid_result",
                    "detail": (result.stdout or "")[-400:]}
        if (not isinstance(payload, dict) or payload.get("ok") is not True
                or type(payload.get("slot")) is not int or payload["slot"] != child_slot):
            return {"ok": False, "error": "worker_host_removal_unconfirmed"}
        artifacts = _removed_slot_artifacts(child_slot)
        if artifacts:
            return {"ok": False, "error": "worker_host_removal_unconfirmed", "artifacts": artifacts}
        rows = [row for row in _registry_rows()
                if not (row["worker_id"] == worker_id and int(row["worker_slot"]) == child_slot)]
        _save_registry(rows)
        REMOTE_MODULES.pop(child_slot, None)
        return {**payload, "worker_id": worker_id, "worker_slot": child_slot, "host_cleanup_verified": True}
    if command == "uninstall_device":
        if not primary:
            return {"ok": False, "error": "device_uninstall_via_primary_only"}
        server_url = str(arguments.get("server_url") or "").strip().rstrip("/")
        device_id = str(arguments.get("device_id") or "").strip()
        completion_token = str(arguments.get("completion_token") or "").strip()
        parsed_server = urlsplit(server_url)
        if (parsed_server.scheme != "https" or not parsed_server.netloc
                or parsed_server.path not in {"", "/"} or parsed_server.query or parsed_server.fragment
                or parsed_server.username or parsed_server.password):
            return {"ok": False, "error": "device_uninstall_invalid_server_url"}
        if (not device_id or len(device_id) > 128
                or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for ch in device_id)
                or len(completion_token) < 32
                or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for ch in completion_token)):
            return {"ok": False, "error": "device_uninstall_invalid_receipt"}
        try:
            result = _run_helper("uninstall-device", 1, timeout=30,
                                 extra_args=(server_url, device_id, completion_token))
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "device_uninstall_schedule_timeout"}
        if result.returncode != 0:
            return {"ok": False, "error": "device_uninstall_schedule_failed",
                    "detail": (result.stderr or result.stdout or "")[-500:]}
        try:
            payload = json.loads((result.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {"ok": False, "error": "device_uninstall_schedule_invalid_result"}
        return payload if isinstance(payload, dict) and payload.get("ok") is True else {
            "ok": False, "error": "device_uninstall_not_scheduled"
        }
    if command in {"cleanup_device", "preview_device_cleanup"}:
        if not primary:
            return {"ok": False, "error": "device_cleanup_via_primary_only"}
        # Device cleanup is intentionally host-level and does not touch any
        # Worker profile, browser process, proxy config, or running service.
        try:
            if arguments:
                return {"ok": False, "error": "unexpected_cleanup_arguments"}
            if command == "preview_device_cleanup":
                result = _run_helper("preview-cleanup", 1, timeout=25)
            else:
                result = _run_helper("cleanup-device", 1, timeout=180)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "device_cleanup_timeout"}
        if result.returncode != 0:
            return {"ok": False, "error": "device_cleanup_failed",
                    "detail": (result.stderr or result.stdout or "")[-600:]}
        try:
            payload = json.loads((result.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {"ok": False, "error": "device_cleanup_invalid_result",
                    "detail": (result.stdout or "")[-400:]}
        return payload if isinstance(payload, dict) else {"ok": False, "error": "device_cleanup_invalid_result"}
    if command == "test_proxy":
        return legacy.base._proxy_test()
    if command == "apply_proxy_config":
        if not primary:
            return {"ok": False, "error": "shared_proxy_via_primary_only"}
        return legacy.base._apply_proxy(arguments)
    if command == "upgrade_worker":
        if not primary:
            return {"ok": False, "error": "device_upgrade_via_primary_only"}
        return legacy._upgrade_worker()
    if command in {"initialize_worker", "restart_chrome", "restart_xvfb", "reload_extension"}:
        action = "initialize" if command == "initialize_worker" else ("restart-chrome" if command in {"restart_chrome", "reload_extension"} else "restart-xvfb")
        try:
            result = _run_helper(action, slot, timeout=60)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"{action}_timeout"}
        return {"ok": result.returncode == 0, "scheduled": False, "unit": str(_slot_layout(slot)["chrome_unit"]), "error": None if result.returncode == 0 else f"{action}_failed", "detail": (result.stderr or "")[-240:]}
    if command == "restart_xray":
        if not primary:
            return {"ok": False, "error": "shared_proxy_resource"}
        return legacy.base.run_allowed(command, arguments)
    if command == "get_logs":
        return _diagnostics(slot)
    remote, clipboard = _load_remote_modules(slot)
    if command == "open_login_session":
        if arguments.get("proxy_prevalidated") is not True:
            proxy = legacy.base._proxy_test()
            if not proxy.get("ok"):
                return {"ok": False, "error": "proxy_required_for_login", "proxy": proxy}
        return clipboard.open_session()
    if command == "open_remote_session":
        return remote.open_remote_session()
    if command == "close_login_session":
        return clipboard.close_session()
    if command == "login_session_frame":
        return remote.capture_frame()
    if command == "login_session_input":
        return clipboard.send_input(arguments)
    return {"ok": False, "error": "not_implemented"}


def _binding_ticket(config: dict[str, Any], target_worker_id: str) -> dict[str, Any] | None:
    try:
        server = _server_from_websocket(str(config.get("websocket_url") or ""))
        request = Request(
            f"{server}/api/workers/extension-binding-ticket",
            data=b"{}",
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Worker-ID": str(config.get("worker_id") or ""),
                "X-Worker-Token": str(config.get("worker_token") or ""),
                "X-Target-Worker-ID": target_worker_id,
            },
        )
        with urlopen(request, timeout=15) as response:
            payload = json.loads(response.read(131072).decode("utf-8"))
        return payload if isinstance(payload, dict) else None
    except (OSError, ValueError, HTTPError, URLError, json.JSONDecodeError):
        return None


async def _binding_loop(config: dict[str, Any], target: dict[str, Any]) -> None:
    worker_id = str(target["worker_id"])
    slot = int(target["worker_slot"])
    remote, clipboard = _load_remote_modules(slot)
    while True:
        if clipboard.remote.session_active():
            await asyncio.sleep(BINDING_RETRY_SECONDS)
            continue
        payload = await asyncio.to_thread(_binding_ticket, config, worker_id)
        if payload and payload.get("bound") is True:
            await asyncio.sleep(BINDING_BOUND_POLL_SECONDS)
            continue
        if not payload:
            await asyncio.sleep(BINDING_RETRY_SECONDS)
            continue
        ticket = str(payload.get("ticket") or "")
        server_url = str(payload.get("server_url") or "")
        if not ticket or not server_url or not _service_active(str(_slot_layout(slot)["chrome_unit"])):
            await asyncio.sleep(BINDING_RETRY_SECONDS)
            continue
        result = await asyncio.to_thread(remote.inject_worker_binding, ticket, server_url)
        await asyncio.sleep(12.0 if result.get("ok") else BINDING_RETRY_SECONDS)


async def _run_command_thread(config, target, command_name, arguments):
    # Cancelling the asyncio waiter does not stop a running host operation.
    # Keep the operation alive until it finishes so the caller's ownership
    # fence cannot be released while a thread is still using the slot.
    work = asyncio.create_task(asyncio.to_thread(_execute, config, target, command_name, arguments))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        await work
        raise


class _CommandDispatcher:
    """One command ownership fence for the device, not for a websocket."""

    def __init__(self, config, primary_id):
        self.config = config
        self.primary_id = primary_id
        self.lock = asyncio.Lock()
        self.active_diagnostic = None
        self.diagnostic_cancellations: set[asyncio.Task] = set()

    async def _execute_message(self, message, session_closed):
        target_id = str(message.get("target_worker_id") or self.primary_id)
        command_name = str(message.get("command") or "")
        arguments = dict(message.get("arguments") or {})
        job_id = str(arguments.get("job_id") or "")

        # Cancellation must be able to interrupt its own in-flight collect.
        # It may bypass the lock ONLY while that collect owns this exact
        # worker/job, and the collect retains the fence until cancels drain.
        if command_name == "resource_diagnostic_cancel" and (job_id
                and self.active_diagnostic is not None
                and self.active_diagnostic[:2] == (target_id, job_id)
                and not session_closed.is_set()):
            target = _target(self.config, target_id)
            if target and int(target["worker_slot"]) == self.active_diagnostic[2]:
                cancel = asyncio.create_task(_run_command_thread(
                    self.config, target, command_name, arguments))
                self.diagnostic_cancellations.add(cancel)
                return await asyncio.shield(cancel)

        async with self.lock:
            # Old commands queued on a lost websocket have no authority to
            # start on its successor. Re-read slot ownership under the lock.
            if session_closed.is_set():
                return None
            target = _target(self.config, target_id)
            if not target:
                return {"ok": False, "error": "unknown_target_worker"}
            if command_name == "resource_diagnostic_collect" and job_id:
                self.active_diagnostic = (target_id, job_id, int(target["worker_slot"]))
            try:
                return await _run_command_thread(self.config, target, command_name, arguments)
            finally:
                self.active_diagnostic = None
                if self.diagnostic_cancellations:
                    cancellations = tuple(self.diagnostic_cancellations)
                    self.diagnostic_cancellations.clear()
                    await asyncio.gather(*cancellations, return_exceptions=True)

    async def dispatch(self, message, ws, send_lock, session_closed):
        try:
            result = await self._execute_message(message, session_closed)
        except Exception as exc:
            result = {"ok": False, "error": "worker_command_failed",
                      "detail": type(exc).__name__[:80]}
        if result is None or session_closed.is_set():
            return
        try:
            async with send_lock:
                if session_closed.is_set():
                    return
                await ws.send(json.dumps({
                    "type": "command.result",
                    "request_id": message.get("request_id"),
                    "result": result,
                }))
        except Exception:
            pass


async def main() -> None:
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    primary_id = str(config["worker_id"])
    headers = {"X-Worker-ID": primary_id, "X-Worker-Token": str(config["worker_token"])}
    delay = 2
    dispatcher = _CommandDispatcher(config, primary_id)
    command_tasks: set[asyncio.Task] = set()
    while True:
        binding_tasks: dict[str, asyncio.Task] = {}
        session_closed = asyncio.Event()
        try:
            async with websockets.connect(config["websocket_url"], additional_headers=headers, ping_interval=20) as ws:
                delay = 2
                next_heartbeat = 0.0
                send_lock = asyncio.Lock()
                try:
                    while True:
                        targets = [{"worker_id": primary_id, "worker_slot": 1, "device_name": str(config.get("extension_name") or "")}, *_registry_rows()]
                        for target in targets:
                            worker_id = str(target["worker_id"])
                            if worker_id not in binding_tasks or binding_tasks[worker_id].done():
                                binding_tasks[worker_id] = asyncio.create_task(_binding_loop(config, target))
                        for worker_id, task in list(binding_tasks.items()):
                            if worker_id not in {str(item["worker_id"]) for item in targets}:
                                task.cancel()
                                binding_tasks.pop(worker_id, None)

                        now = time.monotonic()
                        if now >= next_heartbeat:
                            async with send_lock:
                                primary_health = _health(1)
                                device_resources = (primary_health.get("metadata") or {}).get("host_resources")
                                await ws.send(json.dumps({"type": "heartbeat", "data": primary_health}))
                                for child in _registry_rows():
                                    child_health = _health(int(child["worker_slot"]))
                                    if isinstance(device_resources, dict):
                                        child_health.setdefault("metadata", {})["host_resources"] = device_resources
                                    await ws.send(json.dumps({"type": "worker.heartbeat", "worker_id": child["worker_id"], "data": child_health}))
                            next_heartbeat = now + HEARTBEAT_SECONDS

                        timeout = max(0.05, next_heartbeat - time.monotonic())
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
                        except asyncio.TimeoutError:
                            continue
                        message = json.loads(raw)
                        if message.get("type") != "command":
                            continue
                        task = asyncio.create_task(dispatcher.dispatch(message, ws, send_lock, session_closed))
                        command_tasks.add(task)
                        task.add_done_callback(command_tasks.discard)
                finally:
                    # Fence queued commands before leaving this connection,
                    # not after the reconnect delay. Running host operations
                    # keep the process-wide lock until their thread returns.
                    session_closed.set()
        except Exception as exc:
            details = _websocket_failure_details(exc, str(config.get("websocket_url") or ""))
            details["retry_delay_seconds"] = delay
            print("[chat2api-device-controller] websocket_connect_failed " +
                  json.dumps(details, ensure_ascii=False, sort_keys=True), flush=True)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)
        finally:
            session_closed.set()
            for task in binding_tasks.values():
                task.cancel()
            for task in binding_tasks.values():
                try:
                    await task
                except asyncio.CancelledError:
                    pass


if __name__ == "__main__":
    asyncio.run(main())
