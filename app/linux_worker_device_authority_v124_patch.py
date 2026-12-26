from __future__ import annotations

import asyncio
import copy
import logging
import re
import secrets
import shlex
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from . import linux_worker_patch as worker_control
from .admin_auth import SESSION_COOKIE
from .linux_worker_installs import code_hash
from .linux_workers import iso, token_hash, utcnow
from .worker_authorization import WorkerAuthorizations
from .runtime_contract import LINUX_WORKER_DEVICE_CONTROLLER_VERSION


PATCH_REVISION = 124
MIN_SLOT = 2
MAX_SLOT = 32
ASSET_PATH = "/assets/chat2api-linux-device-authority-v124.js"
LEGACY_LINUX_ASSET_RE = re.compile(
    r'<script[^>]+src=["\']/assets/chat2api-linux-[^"\']+["\'][^>]*></script>',
    re.I,
)
logger = logging.getLogger(__name__)


def _cleanup_preview_scope_v1(result: dict[str, Any]) -> bool:
    """Only issue confirmation for a disclosed, versioned cleanup policy.

    The byte sum is a partial point-in-time scan, not a total or deletion
    budget; apt may remove additional cache files and journal size is unknown.
    """
    if (result.get("preview") is not True or type(result.get("scope_version")) is not int
            or result["scope_version"] != 1
            or result.get("apt_cache_estimate_complete") is not False
            or "journal_estimated_bytes" not in result or result["journal_estimated_bytes"] is not None
            or type(result.get("journal_retention_days")) is not int or result["journal_retention_days"] != 14):
        return False
    for key in ("estimated_bytes", "apt_cache_estimated_bytes", "temp_estimated_bytes", "temp_files", "limited"):
        if type(result.get(key)) is not int or result[key] < 0:
            return False
    return (result["estimated_bytes"] == result["apt_cache_estimated_bytes"] + result["temp_estimated_bytes"]
            and result["temp_files"] <= 128 and result["limited"] in (0, 1))


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _server_url(app: FastAPI, request: Request) -> str:
    """Resolve the externally reachable control-plane origin for install commands.

    The admin console is commonly HTTPS behind an HTTP reverse proxy. Never let
    that internal hop leak into generated Worker commands: prefer an explicit
    CHAT2API_PUBLIC_URL, then the browser's same-host HTTPS origin/referrer, then
    forwarded headers. For a non-loopback host with no proxy metadata, HTTPS is
    the safe default because the bootstrap installer rejects insecure HTTP.
    """
    settings = getattr(app.state, "settings", None)
    configured = str(getattr(settings, "public_url", "") or "").strip().rstrip("/")
    if configured:
        return configured

    forwarded_host = str(request.headers.get("x-forwarded-host") or "").split(",", 1)[0].strip()
    request_host = str(request.headers.get("host") or "").split(",", 1)[0].strip()
    public_host = forwarded_host or request_host

    def browser_origin(value: str) -> str:
        raw = str(value or "").strip()
        if not raw:
            return ""
        try:
            from urllib.parse import urlsplit
            parsed = urlsplit(raw)
        except Exception:
            return ""
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return ""
        if public_host and parsed.netloc.lower() != public_host.lower():
            return ""
        return f"{parsed.scheme}://{parsed.netloc}"

    origin = browser_origin(str(request.headers.get("origin") or ""))
    if origin:
        return origin.rstrip("/")
    referer = browser_origin(str(request.headers.get("referer") or ""))
    if referer:
        return referer.rstrip("/")

    forwarded_proto = str(request.headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower()
    if forwarded_proto in {"http", "https"} and public_host:
        return f"{forwarded_proto}://{public_host}".rstrip("/")

    host_only = public_host.rsplit(":", 1)[0].strip("[]").lower()
    if public_host and host_only not in {"localhost", "127.0.0.1", "::1"}:
        return f"https://{public_host}".rstrip("/")

    return f"{request.url.scheme}://{public_host or request.url.netloc}".rstrip("/")


def _repair_install_command_origin(command: str, public_url: str) -> str:
    """Rewrite only the control-plane origin in a previously generated command.

    v0.22.80 could persist an http:// origin when TLS terminated at the reverse
    proxy. Preserve enrollment/pairing secrets and every other argument while
    repairing the bootstrap URL and --server value after the server upgrades.
    """
    value = str(command or "").strip()
    if not value:
        return ""
    base = str(public_url or "").strip().rstrip("/")
    if not base:
        return value
    quoted_server = shlex.quote(base)
    quoted_bootstrap = shlex.quote(base + "/bootstrap/linux-worker.sh")
    value = re.sub(
        r"(?<=curl -fsSL )\S+/bootstrap/linux-worker\.sh",
        lambda _match: quoted_bootstrap,
        value,
        count=1,
    )
    value = re.sub(
        r"(--server\s+)\S+",
        lambda match: match.group(1) + quoted_server,
        value,
        count=1,
    )
    return value


def _install_meta(row: dict[str, Any]) -> dict[str, Any]:
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    return dict(meta)


def _is_v124(row: dict[str, Any]) -> bool:
    meta = _install_meta(row)
    try:
        return int(meta.get("device_authority_revision") or 0) == PATCH_REVISION
    except (TypeError, ValueError):
        return False


def _is_device_install(row: dict[str, Any]) -> bool:
    return _is_v124(row) and _install_meta(row).get("install_kind") == "device"


def _is_slot_install(row: dict[str, Any]) -> bool:
    return _is_v124(row) and _install_meta(row).get("install_kind") == "worker_slot"


def _device_id(row: dict[str, Any]) -> str:
    return str(_install_meta(row).get("device_id") or row.get("install_id") or "")


def _persist_install_fields(store: Any, install_id: str, **values: Any) -> dict[str, Any]:
    """Update one production LinuxWorkerInstallStore row without changing its code."""
    with store._lock:
        row = store.data.get("installs", {}).get(install_id)
        if row is None:
            raise KeyError(install_id)
        for key, value in values.items():
            if key == "metadata":
                current = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
                row["metadata"] = {**current, **copy.deepcopy(value or {})}
            else:
                row[key] = copy.deepcopy(value)
        row["updated_at"] = _utc_iso()
        store._save()
        return store.admin_public(dict(row))


def _merge_worker_metadata(store: Any, worker_id: str, metadata: dict[str, Any]) -> dict[str, Any]:
    with store._lock:
        worker = store.data.get("workers", {}).get(worker_id)
        if worker is None:
            raise KeyError(worker_id)
        current = worker.get("metadata") if isinstance(worker.get("metadata"), dict) else {}
        worker["metadata"] = {**current, **copy.deepcopy(metadata)}
        store._save()
        return store.public(worker)


def _delete_install_and_enrollment(app: FastAPI, install_id: str) -> bool:
    installs = app.state.linux_worker_installs
    workers = app.state.linux_workers
    removed = installs.delete(install_id)
    with workers._lock:
        before = len(workers.data.get("enrollments", {}))
        workers.data["enrollments"] = {
            digest: item
            for digest, item in workers.data.get("enrollments", {}).items()
            if str(item.get("install_id") or "") != install_id
        }
        if len(workers.data["enrollments"]) != before:
            workers._save()
    return removed


def _delete_worker(store: Any, worker_id: str) -> bool:
    with store._lock:
        existed = worker_id in store.data.get("workers", {})
        if not existed:
            return False
        store.data["workers"].pop(worker_id, None)
        store.data["enrollments"] = {
            digest: item
            for digest, item in store.data.get("enrollments", {}).items()
            if str(item.get("worker_id") or "") != worker_id
        }
        store._save()
        return True


def _recent(worker: dict[str, Any], seconds: int = 45) -> bool:
    raw = str(worker.get("last_seen_at") or "").strip()
    if not raw:
        return False
    try:
        seen = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - seen).total_seconds() <= seconds
    except ValueError:
        return False


def _device_rows(app: FastAPI) -> list[dict[str, Any]]:
    installs = app.state.linux_worker_installs.list_admin()
    workers = app.state.linux_workers.list_public()
    result: list[dict[str, Any]] = []
    for device in [row for row in installs if _is_device_install(row)]:
        meta = _install_meta(device)
        if str(meta.get("uninstall_state") or "") == "completed":
            continue
        device_id = _device_id(device)
        primary_id = str(device.get("worker_id") or "")
        worker_rows: list[dict[str, Any]] = []
        controller = None
        for source in workers:
            if source.get("revoked_at"):
                continue  # Revoked Workers are not active device slots.
            worker_id = str(source.get("worker_id") or "")
            worker_meta = source.get("metadata") if isinstance(source.get("metadata"), dict) else {}
            is_primary = bool(primary_id and worker_id == primary_id)
            is_controller_child = (
                str(worker_meta.get("device_controller_revision")) in {"127", "130"}
                and str(worker_meta.get("controller_worker_id") or "") == primary_id
                and str(worker_meta.get("device_id_v124") or "") == device_id
            )
            if not is_primary and not is_controller_child:
                continue
            if is_primary:
                controller = source
                if worker_meta.get("controller_only"):
                    continue
            worker = dict(source)
            try:
                slot = int(worker_meta.get("worker_slot") or (1 if is_primary else 0))
            except (TypeError, ValueError):
                slot = 1 if is_primary else 0
            if slot < 1:
                continue
            worker["worker_slot"] = slot
            worker_rows.append(worker)
        worker_rows.sort(key=lambda row: int(row.get("worker_slot") or 1))
        codes = getattr(getattr(app.state, "pairings", None), "items", {})
        assigned = [c.public() for c in codes.values() if c.device_key == "linux:" + device_id]
        occupied = {w["worker_slot"] for w in worker_rows}
        pending = [c for c in assigned if c["worker_slot"] not in occupied]
        result.append({
            "device_id": device_id,
            "controller_id": primary_id,
            "controller_online": bool(controller and _recent(controller)),
            "controller_update_required": bool(controller and controller.get("agent_version") != LINUX_WORKER_DEVICE_CONTROLLER_VERSION),
            "controller_last_seen_at": (controller or {}).get("last_seen_at"),
            "pending_workers": pending,
            "device_name": str(meta.get("device_name") or device.get("name") or "Linux 设备"),
            "device_pairing_id": str(meta.get("pairing_id") or ""),
            "proxy_id": str(meta.get("proxy_id") or ""),
            "proxy_name": str(meta.get("proxy_name") or ""),
            "install_id": str(device.get("install_id") or ""),
            "install_state": str(device.get("state") or "pending"),
            "install_stage": str(device.get("stage") or ""),
            "install_message": str(device.get("message") or ""),
            "install_command": str(device.get("install_command") or ""),
            "install_enabled": bool(device.get("enabled", True)),
            "uninstall_state": str(meta.get("uninstall_state") or ""),
            "install_created_at": device.get("created_at"),
            "install_updated_at": device.get("updated_at"),
            "workers": worker_rows,
            "worker_count": len(worker_rows) + len(pending),
            "authority": "linux-device-v124",
            "device_controller_revision": 127,
        })
    result.sort(key=lambda row: str(row.get("install_created_at") or ""), reverse=True)
    return result


def _unified_device_delete_plan(
    key: str,
    devices: list[dict[str, Any]],
    clients: list[dict[str, Any]],
    pairings: list[dict[str, Any]],
    worker_rows: list[dict[str, Any]],
    windows_devices: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Resolve deletion against authoritative IDs; never group by visible names.

    A device row may represent a Linux installation, physical Bridge device,
    standalone Bridge client or an unused pairing credential. The plan is
    calculated server-side from stored identities, not client-supplied lists.
    """
    kind, sep, identity = str(key).partition(":")
    if not sep or not identity or kind not in {"linux", "windows", "physical", "client", "pairing"}:
        raise ValueError("Invalid device identity")
    devices_by_id = {str(d.get("device_id") or ""): d for d in devices}
    clients_by_id = {str(c.get("client_id") or ""): c for c in clients}
    codes_by_id = {str(p.get("pairing_id") or ""): p for p in pairings}
    workers_by_id = {str(w.get("worker_id") or ""): w for w in worker_rows}
    claims: dict[str, set[str]] = {}
    worker_owners: dict[str, set[str]] = {}
    for dev in devices:
        owner = str(dev.get("device_id") or "")
        for worker in dev.get("workers") or []:
            wid = str(worker.get("worker_id") or "")
            cid = str(worker.get("extension_client_id") or "")
            if wid:
                worker_owners.setdefault(wid, set()).add(owner)
            if cid:
                claims.setdefault(cid, set()).add(owner)

    selected_clients: set[str] = set()
    selected_workers: set[str] = set()
    managed = key in (windows_devices or {})
    selected_codes = {pid for pid, code in codes_by_id.items() if code.get("device_key") == key}
    if managed:
        selected_clients.update(str(codes_by_id[pid]["bound_client_id"]) for pid in selected_codes
                                if codes_by_id[pid].get("bound_client_id") in clients_by_id)
    install_id = ""
    if kind == "linux":
        device = devices_by_id.get(identity)
        if not device:
            raise KeyError("Linux device not found")
        install_id = str(device.get("install_id") or "")
        for worker in device.get("workers") or []:
            wid = str(worker.get("worker_id") or "")
            cid = str(worker.get("extension_client_id") or "")
            if wid:
                selected_workers.add(wid)
            if cid and cid in clients_by_id:
                selected_clients.add(cid)
        # Retired/revoked controllers are not in the live device rows; include
        # their stored identities in the deletion plan so a deleted Linux
        # device cannot leave orphan credentials or stale Worker records.
        primary_id = str(device.get("_primary_worker_id") or "")
        if primary_id and primary_id in workers_by_id:
            selected_workers.add(primary_id)
        for wid, row in workers_by_id.items():
            meta = row.get("metadata") or {}
            if str(meta.get("device_id_v124") or "") == identity and (
                not primary_id or str(meta.get("controller_worker_id") or "") == primary_id
            ):
                selected_workers.add(wid)
        for cid, client in clients_by_id.items():
            if str((client.get("metadata") or {}).get("linux_worker_id") or "") in selected_workers:
                selected_clients.add(cid)
        pairing_id = str(device.get("device_pairing_id") or "")
        if pairing_id and pairing_id in codes_by_id:
            selected_codes.add(pairing_id)
        # Include a registered Bridge whose explicitly reported Worker ID
        # belongs to this device, even if its extension_client_id has rotated.
        for cid, client in clients_by_id.items():
            meta = client.get("metadata") or {}
            if str(meta.get("linux_worker_id") or "") in selected_workers:
                selected_clients.add(cid)
    elif kind == "windows" and not managed:
        raise KeyError("Windows device not found")
    elif managed:
        pass
    elif kind == "physical":
        selected_clients = {
            cid for cid, c in clients_by_id.items()
            if str(c.get("device_id") or (c.get("metadata") or {}).get("device_id") or "") == identity
        }
        selected_codes = {
            pid for pid, p in codes_by_id.items()
            if str(p.get("bound_device_id") or "") == identity
        }
        if not selected_clients and not selected_codes:
            raise KeyError("Physical device not found")
    elif kind == "client":
        if identity not in clients_by_id:
            raise KeyError("Client device not found")
        selected_clients.add(identity)
    elif kind == "pairing":
        if identity not in codes_by_id:
            raise KeyError("Unpaired device not found")
        selected_codes.add(identity)
        client_id = str(codes_by_id[identity].get("bound_client_id") or "")
        if client_id in clients_by_id:
            # A bound code represents its registered device. If it also has
            # other codes, delete all those belonging to this exact client.
            selected_clients.add(client_id)

    # A physical/client row must not partially delete an installed Linux
    # device. Use its actual Linux device row so every controller is retired.
    if kind != "linux":
        for cid in selected_clients:
            if claims.get(cid) or str((clients_by_id[cid].get("metadata") or {}).get("linux_worker_id") or "") in worker_owners:
                raise ValueError("Device belongs to a Linux installation; delete the Linux device row instead")

    # An orphan Linux Worker may still own a standalone Bridge client.
    # Retire it only when its exact extension ID matches and no install owns it.
    if kind != "linux":
        for cid in selected_clients:
            client = clients_by_id[cid]
            wid = str((client.get("metadata") or {}).get("linux_worker_id") or "")
            worker = workers_by_id.get(wid)
            if worker and str(worker.get("extension_client_id") or "") == cid and not worker_owners.get(wid):
                selected_workers.add(wid)

    for cid in selected_clients:
        client = clients_by_id[cid]
        pid = str(client.get("pairing_id") or "")
        if pid in codes_by_id:
            selected_codes.add(pid)
        for pair_id, pair in codes_by_id.items():
            if str(pair.get("bound_client_id") or "") == cid:
                selected_codes.add(pair_id)
    for pid in selected_codes:
        if codes_by_id[pid].get("device_key") not in (None, "", key):
            raise ValueError("Authorization belongs to another device")
        bound = str(codes_by_id[pid].get("bound_client_id") or "")
        if bound and bound in clients_by_id and bound not in selected_clients:
            raise ValueError("Pairing credential belongs to another device")
    if kind == "linux":
        for cid in selected_clients:
            owners = claims.get(cid, set())
            if owners - {identity}:
                raise ValueError("Bridge client is claimed by multiple Linux devices")
            wid = str((clients_by_id[cid].get("metadata") or {}).get("linux_worker_id") or "")
            if wid and worker_owners.get(wid, set()) - {identity}:
                raise ValueError("Bridge worker identity conflicts with another device")
    if not (managed or install_id or selected_clients or selected_workers or selected_codes):
        raise KeyError("Device has no deletable records")
    return {
        "device_key": key,
        "install_id": install_id,
        "client_ids": sorted(selected_clients),
        "worker_ids": sorted(selected_workers),
        "pairing_ids": sorted(selected_codes),
    }



def _device_lock_ids_for_delete(
    plan: dict[str, Any],
    devices: list[dict[str, Any]],
    worker_rows: list[dict[str, Any]],
) -> list[str]:
    """Resolve every Linux device whose provisioning can mutate a delete plan."""
    selected_workers = {str(value) for value in plan.get("worker_ids", []) if value}
    install_id = str(plan.get("install_id") or "")
    device_ids: set[str] = set()
    for device in devices:
        device_id = str(device.get("device_id") or "")
        if not device_id:
            continue
        device_install_id = str(device.get("install_id") or "")
        device_workers = {
            str(row.get("worker_id") or "")
            for row in device.get("workers") or []
            if isinstance(row, dict)
        }
        if (install_id and device_install_id == install_id) or (selected_workers & device_workers):
            device_ids.add(device_id)
    for worker in worker_rows:
        worker_id = str(worker.get("worker_id") or "")
        if worker_id not in selected_workers:
            continue
        metadata = worker.get("metadata") if isinstance(worker.get("metadata"), dict) else {}
        device_id = str(metadata.get("device_id_v124") or "")
        if device_id:
            device_ids.add(device_id)
    kind, separator, identity = str(plan.get("device_key") or "").partition(":")
    if separator and kind == "linux" and identity:
        device_ids.add(identity)
    return sorted(device_ids)

def _provision_failure(result: dict[str, Any], error: Exception) -> str:
    """Keep the Agent's failure class and helper exit status, never raw stderr."""
    name = str(result.get("error") or "")
    if not re.fullmatch(r"[a-z][a-z_0-9]{0,79}", name):
        name = type(error).__name__
    helper_exit_code = result.get("helper_exit_code")
    if type(helper_exit_code) is int:
        return f"{name} · exit={helper_exit_code}"
    return name


def _create_controller_child(
    store: Any, *, device: dict[str, Any], primary: dict[str, Any], slot: int,
    worker_id: str | None = None,
) -> dict[str, Any]:
    worker_id = str(worker_id or ("wrk_" + secrets.token_hex(12)))
    now = iso(utcnow())
    primary_meta = primary.get("metadata") if isinstance(primary.get("metadata"), dict) else {}
    proxy_summary = primary_meta.get("proxy_summary") if isinstance(primary_meta.get("proxy_summary"), dict) else {}
    metadata = {
        "device_authority_revision": PATCH_REVISION,
        "device_controller_revision": 127,
        "device_id_v124": str(device.get("device_id") or ""),
        "device_name": str(device.get("device_name") or "Linux 设备"),
        "device_pairing_id": str(device.get("device_pairing_id") or ""),
        "worker_slot": slot,
        "provision_state": "provisioning",
        "controller_worker_id": str(primary.get("worker_id") or ""),
        "shared_device_pairing": False,
        "shared_device_proxy": True,
        "profile_only_isolation": True,
        "proxy_catalog_id": str(device.get("proxy_id") or ""),
        "proxy_catalog_name": str(device.get("proxy_name") or ""),
    }
    if proxy_summary:
        metadata["proxy_summary"] = copy.deepcopy(proxy_summary)
    worker = {
        "worker_id": worker_id,
        "name": f"{device.get('device_name') or 'Linux 设备'} · Worker {slot}",
        "token_hash": token_hash("controller-only-" + secrets.token_urlsafe(32)),
        "revoked_at": None,
        "created_at": now,
        "last_seen_at": None,
        "status": "enrolling",
        "network_status": "unknown",
        "proxy_status": str(primary.get("proxy_status") or "waiting"),
        "chatgpt_status": "waiting_login",
        "extension_client_id": "",
        "extension_device_id": "",
        "metadata": metadata,
        "device_id": str(primary.get("device_id") or ""),
        "hostname": str(primary.get("hostname") or ""),
        "platform": "linux",
        "arch": str(primary.get("arch") or ""),
        "os_version": str(primary.get("os_version") or ""),
        "agent_version": primary.get("agent_version") or "",
        "chrome_bridge_version": "",
    }
    with store._lock:
        store.data.setdefault("workers", {})[worker_id] = worker
        store._save()
    return store.public(worker)

def _legacy_snapshot(app: FastAPI) -> dict[str, Any]:
    installs = app.state.linux_worker_installs.list_admin()
    workers = app.state.linux_workers.list_public()
    device_installs = [row for row in installs if _is_device_install(row)]
    current_primary_ids = {str(row.get("worker_id") or "") for row in device_installs if row.get("worker_id")}
    current_device_ids = {_device_id(row) for row in device_installs}
    current_worker_ids = set(current_primary_ids)
    for row in workers:
        worker_id = str(row.get("worker_id") or "")
        metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        if (
            str(metadata.get("device_controller_revision")) in {"127", "130"}
            and str(metadata.get("controller_worker_id") or "") in current_primary_ids
            and str(metadata.get("device_id_v124") or "") in current_device_ids
        ):
            current_worker_ids.add(worker_id)
    legacy_workers = [row for row in workers if str(row.get("worker_id") or "") not in current_worker_ids]
    # Any non-device install row, including the retired v126 worker_slot rows, is
    # explicit legacy data. v127 never reads such a row to make device decisions.
    legacy_installs = [row for row in installs if not _is_device_install(row)]
    return {
        "workers": [
            {
                "worker_id": str(row.get("worker_id") or ""),
                "name": str(row.get("name") or row.get("device_id") or "Linux Worker"),
                "last_seen_at": row.get("last_seen_at"),
                "revoked": bool(row.get("revoked_at")),
                "online": _recent(row),
                "pairing_id": str(
                    ((row.get("metadata") or {}).get("worker_pairing") or {}).get("pairing_id")
                    or (row.get("metadata") or {}).get("device_pairing_id")
                    or ""
                ),
                "extension_client_id": str(row.get("extension_client_id") or ""),
            }
            for row in legacy_workers
        ],
        "installations": [
            {"install_id": str(row.get("install_id") or ""), "name": str(row.get("name") or "Linux Worker")}
            for row in legacy_installs
        ],
    }


async def _release_pairing(app: FastAPI, worker: dict[str, Any]) -> None:
    pairing_id = str(worker.get("pairing_id") or "")
    if not pairing_id:
        return
    pairings = app.state.pairings
    await pairings.ensure_loaded()
    async with pairings.lock:
        item = pairings.items.get(pairing_id)
        if item:
            client_id = str(worker.get("extension_client_id") or "")
            if not client_id or not item.bound_client_id or item.bound_client_id == client_id:
                item.bound_client_id = None
                item.bound_device_id = None
                await pairings.save()


def install_linux_worker_device_authority_v124_patch(app: FastAPI) -> FastAPI:
    if getattr(app.state, "linux_worker_device_authority_v124_installed", False):
        return app
    app.state.linux_worker_device_authority_v124_installed = True

    script = (Path(__file__).with_name("admin_linux_device_authority_v124.js")).read_text(encoding="utf-8")
    workers = app.state.linux_workers
    installs = app.state.linux_worker_installs
    base_enroll = workers.enroll

    def admin(request: Request) -> None:
        sessions = getattr(app.state, "admin_sessions", None)
        if not sessions or not sessions.authenticate(request.cookies.get(SESSION_COOKIE)):
            raise HTTPException(401, "Administrator session required")

    async def setup_options() -> dict[str, Any]:
        await app.state.pairings.ensure_loaded()
        pairings = app.state.pairings.list_public()
        proxies = app.state.linux_worker_proxy_catalog.list()
        return {
            "pairing_codes": [
                {
                    "pairing_id": str(item.get("pairing_id") or ""),
                    "device_name": str(item.get("name") or "未命名设备"),
                    "prefix": str(item.get("prefix") or ""),
                    "enabled": bool(item.get("enabled", True)),
                    "paired": bool(item.get("bound_client_id")),
                }
                for item in pairings
                if isinstance(item, dict) and not item.get("device_key")
            ],
            "proxies": proxies,
        }

    def create_install(
        request: Request,
        *,
        pairing: dict[str, Any],
        pairing_code: str,
        proxy: dict[str, Any],
    ) -> dict[str, Any]:
        device_name = str(pairing.get("device_name") or "Linux 设备").strip()[:80] or "Linux 设备"
        install = installs.create(device_name)
        device_id = str(install.get("install_id") or "")
        metadata = {
            "device_authority_revision": PATCH_REVISION,
            "device_controller_revision": 127,
            "device_id": device_id,
            "worker_scoped": not pairing_code,
            "device_name": device_name,
            "pairing_id": str(pairing.get("pairing_id") or ""),
            "pairing_prefix": str(pairing.get("prefix") or ""),
            "proxy_id": str(proxy.get("proxy_id") or ""),
            "proxy_name": str(proxy.get("name") or ""),
            "proxy_share_link": str(proxy.get("share_link") or ""),
            "worker_slot": 1,
            "install_kind": "device",
            "parent_device_id": "",
        }
        server = _server_url(app, request)
        code = str(install.get("code") or "")
        command = (
            f"curl -fsSL {shlex.quote(server + '/bootstrap/linux-worker.sh')} | "
            f"sudo bash -s -- --server {shlex.quote(server)} --enroll-code {shlex.quote(code)} "
            + (f"--pairing-code {shlex.quote(pairing_code)} " if pairing_code else "")
            + f"--device-name {shlex.quote(device_name)}"
        )
        _persist_install_fields(installs, str(install["install_id"]), metadata=metadata, install_command=command)
        digest = code_hash(code.strip().upper())
        with workers._lock:
            workers.data.setdefault("enrollments", {})[digest] = {
                "code_hash": digest,
                "name": device_name,
                "created_at": install.get("created_at") or _utc_iso(),
                "expires_at": "9999-12-31T23:59:59Z",
                "used_at": None,
                "install_id": str(install.get("install_id") or ""),
                "metadata": copy.deepcopy(metadata),
            }
            workers._save()
        row = installs.get(str(install["install_id"])) or {}
        return {"install": row, "install_command": command, "device_id": device_id, **metadata}

    def enroll_with_device_authority(code: str, facts: dict[str, Any]) -> dict[str, str]:
        digest = code_hash(str(code).strip().upper())
        with workers._lock:
            pending = copy.deepcopy(workers.data.get("enrollments", {}).get(digest) or {})
        enroll_meta = pending.get("metadata") if isinstance(pending.get("metadata"), dict) else {}
        result = base_enroll(code, facts)
        worker_id = str(result.get("worker_id") or "")
        if int(enroll_meta.get("device_authority_revision") or 0) != PATCH_REVISION:
            return result

        slot = 1
        pairing_id = str(enroll_meta.get("pairing_id") or "")
        pairing_name = str(enroll_meta.get("device_name") or "Linux 设备")
        safe_meta = {
            "device_authority_revision": PATCH_REVISION,
            "device_controller_revision": 127,
            "device_id_v124": str(enroll_meta.get("device_id") or ""),
            "controller_only": bool(enroll_meta.get("worker_scoped")),
            "device_name": pairing_name,
            "device_pairing_id": pairing_id,
            "device_pairing_prefix": str(enroll_meta.get("pairing_prefix") or ""),
            "worker_slot": slot,
            "proxy_catalog_id": str(enroll_meta.get("proxy_id") or ""),
            "proxy_catalog_name": str(enroll_meta.get("proxy_name") or ""),
            "worker_pairing": {
                "pairing_id": pairing_id,
                "name": pairing_name,
                "prefix": str(enroll_meta.get("pairing_prefix") or ""),
                "status": "pending",
                "bound_client_id": None,
                "bound_at": None,
                "last_error": "",
            },
        }
        with workers._lock:
            live = workers.data.get("workers", {}).get(worker_id)
            if live:
                current = live.get("metadata") if isinstance(live.get("metadata"), dict) else {}
                live["metadata"] = {**current, **safe_meta}
                live["worker_pairing_state"] = "pending"
                workers._save()
        install_id = str(pending.get("install_id") or "")
        if install_id:
            try:
                installs.link_worker(code, worker_id)
            except ValueError:
                logger.exception("v124 could not link install to Worker install_id=%s worker_id=%s", install_id, worker_id)

        share_link = str(enroll_meta.get("proxy_share_link") or "").strip()
        proxy_name = str(enroll_meta.get("proxy_name") or "").strip()
        if share_link:
            async def apply_proxy_when_connected() -> None:
                for _ in range(45):
                    await asyncio.sleep(2.0)
                    try:
                        command = await app.state.send_linux_worker_command(
                            worker_id,
                            "apply_proxy_config",
                            {"share_link": share_link},
                            wait=True,
                            timeout=90,
                        )
                    except HTTPException as exc:
                        if exc.status_code == 409:
                            continue
                        logger.warning("v124 proxy apply failed worker_id=%s status=%s", worker_id, exc.status_code)
                        return
                    except Exception:
                        logger.exception("v124 proxy apply failed worker_id=%s", worker_id)
                        return
                    result_payload = command.get("result") if isinstance(command.get("result"), dict) else {}
                    if result_payload.get("ok"):
                        summary = result_payload.get("proxy") if isinstance(result_payload.get("proxy"), dict) else {}
                        try:
                            workers.record_proxy_success(worker_id, summary)
                            _merge_worker_metadata(workers, worker_id, {"proxy_catalog_name": proxy_name})
                        except Exception:
                            logger.exception("v124 proxy metadata update failed worker_id=%s", worker_id)
                        return
                    logger.warning("v124 proxy apply returned failure worker_id=%s error=%s", worker_id, result_payload.get("error"))
                    return
                logger.warning("v124 proxy apply timed out waiting for Worker websocket worker_id=%s", worker_id)

            try:
                asyncio.get_running_loop().create_task(apply_proxy_when_connected())
            except RuntimeError:
                pass
        return result

    workers.enroll = enroll_with_device_authority
    worker_control.ALLOWED_COMMANDS = frozenset(set(worker_control.ALLOWED_COMMANDS) | {"provision_worker", "cleanup_device", "preview_device_cleanup", "remove_worker_slot", "uninstall_device"})

    @app.get("/api/admin/linux-devices")
    async def list_linux_devices(request: Request) -> dict[str, Any]:
        admin(request)
        await app.state.pairings.ensure_loaded()
        for entry in installs.list_admin():
            if _is_device_install(entry) and entry.get("worker_id"):
                await auth.prepare(entry["worker_id"])
        rows = _device_rows(app)
        public_url = _server_url(app, request)
        for device in rows:
            install_id = str(device.get("install_id") or "")
            command = str(device.get("install_command") or "")
            repaired = _repair_install_command_origin(command, public_url)
            if install_id and repaired and repaired != command:
                _persist_install_fields(installs, install_id, install_command=repaired)
                device["install_command"] = repaired
        return {"data": rows, "authority": "linux-device-v124", "revision": PATCH_REVISION}

    device_create_lock = asyncio.Lock()
    # Serialize slot allocation and provisioning per physical device.
    device_worker_locks: dict[str, asyncio.Lock] = {}
    auth = WorkerAuthorizations(app, device_worker_locks, LINUX_WORKER_DEVICE_CONTROLLER_VERSION)
    app.state.worker_authorizations = auth

    async def device_body(request: Request) -> dict:
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "无效的请求") from exc
        if not isinstance(body, dict):
            raise HTTPException(400, "无效的请求")
        return body

    def device_name(body: dict) -> str:
        name = body.get("device_name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or not name.isprintable():
            raise HTTPException(422, "请输入 1 到 80 个字符的设备名称")
        return name.strip()

    @app.post("/api/admin/unified-devices")
    async def create_device(request: Request) -> dict:
        admin(request)
        body = await device_body(request)
        name = device_name(body)
        system = str(body.get("system", "")).lower()
        async with device_create_lock:
            if system == "windows":
                return await auth.create_windows(name)
            if system != "linux":
                raise HTTPException(422, "请选择 Linux 或 Windows")
            result = create_install(request, pairing={"device_name": name}, pairing_code="", proxy={})
            return {"device_key": "linux:" + result["device_id"], "system": "Linux",
                    "device_id": result["device_id"], "device_name": name,
                    "install_command": result["install_command"]}

    @app.patch("/api/admin/unified-devices")
    async def rename_device(request: Request) -> dict:
        admin(request)
        body = await device_body(request)
        name = device_name(body)
        key = str(body.get("device_key", ""))
        linux = key.startswith("linux:")
        device_id = key[6:] if linux else key
        async with device_worker_locks.setdefault(device_id, asyncio.Lock()):
            await app.state.pairings.ensure_loaded()
            if linux:
                install = installs.get(device_id)
                if not install or not _is_device_install(install):
                    raise HTTPException(404, "设备不存在")
                if (install.get("metadata") or {}).get("uninstall_state") in {"scheduling", "scheduled", "schedule_unknown", "completed"}:
                    raise HTTPException(409, "设备正在卸载，不能修改设备信息")
                _persist_install_fields(installs, device_id, name=name, metadata={"device_name": name})
                with workers._lock:
                    for enrollment in workers.data["enrollments"].values():
                        if enrollment.get("install_id") == device_id:
                            enrollment["name"] = name
                            enrollment["metadata"]["device_name"] = name
                    for slot, worker in auth.by_slot(device_id).items():
                        worker["name"] = name if slot == 1 else f"{name} · Worker {slot}"
                        worker["metadata"]["device_name"] = name
                        if worker["metadata"].get("worker_pairing"):
                            worker["metadata"]["worker_pairing"]["name"] = name
                    workers._save()
            else:
                await auth.windows_name(key)
            async with auth.codes.lock:
                if not linux:
                    auth.codes.windows_devices[key] = name
                for code in auth.assignments(key).values():
                    code.name = name
                await auth.codes.save()
        return {"device_name": name}

    @app.post("/api/admin/unified-devices/workers")
    async def add_device_worker(request: Request) -> dict:
        admin(request)
        body = await device_body(request)
        key = str(body.get("device_key", ""))
        lock_id = key[6:] if key.startswith("linux:") else key
        async with device_worker_locks.setdefault(lock_id, asyncio.Lock()):
            return await auth.reserve(key, str(body.get("request_id") or "")[:100])

    @app.get("/api/admin/linux-devices/setup-options")
    async def linux_device_setup_options(request: Request) -> dict[str, Any]:
        admin(request)
        return await setup_options()

    @app.post("/api/admin/linux-devices")
    async def create_linux_device(request: Request) -> dict[str, Any]:
        admin(request)
        body = await device_body(request)
        if "device_name" in body and "pairing_id" not in body:
            async with device_create_lock:
                return create_install(request, pairing={"device_name": device_name(body)}, pairing_code="", proxy={})
        pairing_id = str(body.get("pairing_id") or "").strip()
        proxy_id = str(body.get("proxy_id") or "").strip()
        async with device_create_lock:
            options = await setup_options()
            pairing = next((item for item in options["pairing_codes"] if item["pairing_id"] == pairing_id), None)
            proxy = next((item for item in options["proxies"] if item["proxy_id"] == proxy_id), None)
            if not pairing or not pairing.get("enabled") or pairing.get("paired"):
                raise HTTPException(409, "请选择启用且未绑定的授权码")
            if not proxy:
                raise HTTPException(404, "代理不存在，请先在代理管理中添加")
            existing = next(
                (row for row in _device_rows(app) if str(row.get("device_pairing_id") or "") == pairing_id),
                None,
            )
            if existing:
                # Browser double-clicks and retried HTTP requests must be idempotent:
                # return the already-reserved install instead of allocating a second
                # device id / enrollment code.
                return {
                    "existing": True,
                    "device_id": str(existing.get("device_id") or ""),
                    "device_name": str(existing.get("device_name") or "Linux 设备"),
                    "install": existing,
                    "install_command": str(existing.get("install_command") or ""),
                    "pairing_id": pairing_id,
                    "proxy_id": str(existing.get("proxy_id") or proxy_id),
                }
            pairing_code, _ = await app.state.pairings.reveal_or_rotate(pairing_id)
            return create_install(request, pairing=pairing, pairing_code=pairing_code, proxy=proxy)

    # Single-use confirmations are deliberately lost on restart.
    cleanup_previews: dict[str, tuple[str, str, float, Any]] = {}

    @app.post("/api/admin/linux-devices/{device_id}/cleanup-preview")
    async def preview_linux_device_cleanup(device_id: str, request: Request) -> dict[str, Any]:
        return await run_device_cleanup(device_id, request, preview=True)

    @app.post("/api/admin/linux-devices/{device_id}/cleanup")
    async def cleanup_linux_device(device_id: str, request: Request) -> dict[str, Any]:
        return await run_device_cleanup(device_id, request, preview=False)

    async def run_device_cleanup(device_id: str, request: Request, *, preview: bool) -> dict[str, Any]:
        admin(request)
        body = await device_body(request)
        if set(body) - (set() if preview else {"confirmation"}):
            raise HTTPException(400, "设备清理不接受自定义命令或路径")
        lock = device_worker_locks.setdefault(device_id, asyncio.Lock())
        if lock.locked():
            raise HTTPException(409, "设备正在执行其他操作，请稍后重试")
        async with lock:
            device = next((row for row in _device_rows(app) if row["device_id"] == device_id), None)
            if not device:
                raise HTTPException(404, "Linux 设备不存在")
            if device.get("uninstall_state") in {"scheduling", "scheduled", "schedule_unknown", "completed"}:
                raise HTTPException(409, "设备正在卸载，不能执行清理")
            controller_id = str(device.get("controller_id") or "")
            controller = next((row for row in workers.list_public()
                               if str(row.get("worker_id") or "") == controller_id), None)
            controller_meta = (controller or {}).get("metadata") or {}
            if (not controller_id or not controller or controller.get("revoked_at") or not _recent(controller)
                    or not app.state.worker_sockets.get(controller_id)
                    or str(controller_meta.get("device_id_v124") or "") != device_id
                    or str(controller_meta.get("worker_slot") or 1) != "1"
                    or controller_meta.get("controller_worker_id")):
                raise HTTPException(409, "Linux 设备总控 Agent 当前离线，不能执行清理")
            controller_socket = app.state.worker_sockets.get(controller_id)
            if not preview:
                issued = cleanup_previews.get(device_id)
                supplied = body.get("confirmation")
                if (not issued or issued[0] != controller_id or time.monotonic() >= issued[2]
                        or issued[3] is not controller_socket
                        or not isinstance(supplied, str) or not supplied.isascii()
                        or not secrets.compare_digest(issued[1], supplied)):
                    raise HTTPException(409, "请重新预检并确认清理范围")
            cleanup_previews.pop(device_id, None)
            try:
                response = await app.state.send_linux_worker_command(
                    controller_id, "preview_device_cleanup" if preview else "cleanup_device", {},
                    wait=True, timeout=30 if preview else 190,
                )
            except HTTPException:
                raise
            except Exception as exc:
                logger.exception("Linux device cleanup command failed device_id=%s", device_id)
                raise HTTPException(502, "设备清理命令执行失败，请导出诊断日志后重试") from exc
            result = response.get("result") if isinstance(response, dict) else None
            if not isinstance(result, dict) or result.get("ok") is not True:
                detail = str((result or {}).get("error") or "device_cleanup_unconfirmed") if isinstance(result, dict) else "device_cleanup_unconfirmed"
                raise HTTPException(502, "设备清理未通过验证：" + detail[:160])
            if preview:
                if not _cleanup_preview_scope_v1(result) or app.state.worker_sockets.get(controller_id) is not controller_socket:
                    raise HTTPException(502, "清理预检未通过，请先更新设备 Agent")
                confirmation = secrets.token_urlsafe(24)
                cleanup_previews[device_id] = (controller_id, confirmation, time.monotonic() + 120, controller_socket)
                return {"ok": True, "device_id": device_id, "preview": result, "confirmation": confirmation}
            if (result.get("preview") or type(result.get("scope_version")) is not int
                    or result["scope_version"] != 1
                    or type(result.get("freed_bytes")) is not int or result["freed_bytes"] < 0):
                raise HTTPException(502, "设备清理缺少空间核对结果")
            logger.info("Linux device cleanup verified device_id=%s freed_bytes=%s", device_id,
                        result["freed_bytes"])
            return {"ok": True, "device_id": device_id, "cleanup": result}

    @app.post("/api/admin/linux-devices/{device_id}/workers")
    async def add_linux_device_worker(device_id: str, request: Request) -> dict[str, Any]:
        admin(request)
        body = await device_body(request) if await request.body() else {}
        async with device_worker_locks.setdefault(device_id, asyncio.Lock()):
            return await auth.reserve("linux:" + device_id, str(body.get("request_id") or "")[:100])

    @app.delete("/api/admin/linux-devices/{device_id}")
    async def delete_linux_device(device_id: str, request: Request) -> dict[str, Any]:
        admin(request)
        lock = device_worker_locks.setdefault(device_id, asyncio.Lock())
        async with lock:
            device = next((row for row in _device_rows(app) if row["device_id"] == device_id), None)
            if not device:
                raise HTTPException(404, "Linux 设备不存在")
            await auth.codes.ensure_loaded()
            if auth.assignments("linux:" + device_id) or device.get("controller_id"):
                raise HTTPException(409, "请使用设备列表中的删除设备操作，确保同时清理授权和连接")
            online = [row for row in device.get("workers", []) if _recent(row)]
            if online:
                raise HTTPException(409, "设备仍有在线 Worker，请先在目标 Linux 主机卸载后再彻底删除")
            worker_ids = [str(row.get("worker_id") or "") for row in device.get("workers", []) if row.get("worker_id")]
            install_ids = [str(device.get("install_id") or "")]
            for worker_id in worker_ids:
                _delete_worker(workers, worker_id)
            for install_id in install_ids:
                if install_id:
                    _delete_install_and_enrollment(app, install_id)
            return {"deleted": True, "device_id": device_id, "workers_deleted": worker_ids, "installations_deleted": install_ids}

    # Unified device actions are not pairing-code operations. All visible
    # equipment rows (including orphan and never-paired records) support one
    # complete server-authoritative deletion flow.
    unified_delete_lock = asyncio.Lock()

    async def unified_delete_plan(device_key: str) -> dict[str, Any]:
        await app.state.pairings.ensure_loaded()
        live_devices = _device_rows(app)
        installs_by_id = {
            str(row.get("install_id") or ""): row
            for row in app.state.linux_worker_installs.list_admin()
        }
        for dev in live_devices:
            dev["_primary_worker_id"] = str(
                installs_by_id.get(str(dev.get("install_id") or ""), {}).get("worker_id") or ""
            )
        return _unified_device_delete_plan(
            device_key,
            live_devices,
            [dict(vars(row)) for row in app.state.registry.clients.values()],
            app.state.pairings.list_public(),
            app.state.linux_workers.list_public(),
            app.state.pairings.windows_devices,
        )

    @app.get("/api/admin/unified-devices/delete-preview")
    async def preview_unified_device_delete(request: Request, key: str) -> dict[str, Any]:
        admin(request)
        try:
            plan = await unified_delete_plan(key)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True, "device_key": key, "clients": len(plan["client_ids"]),
                "workers": len(plan["worker_ids"]), "pairing_codes": len(plan["pairing_ids"]),
                "linux_installations": int(bool(plan["install_id"]))}

    @app.delete("/api/admin/unified-devices")
    async def delete_unified_device(request: Request) -> dict[str, Any]:
        admin(request)
        body = await request.json()
        if not isinstance(body, dict) or body.get("confirm") != "DELETE_DEVICE":
            raise HTTPException(400, "Explicit device deletion confirmation required")
        key = str(body.get("device_key") or "")
        async with unified_delete_lock:
            try:
                initial_plan = await unified_delete_plan(key)
            except KeyError as exc:
                raise HTTPException(404, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc

            # Provisioning and deletion must share the same per-device lock.
            # Resolve all affected Linux devices, acquire in sorted order, then
            # recompute the authoritative plan after any in-flight provisioner.
            lock_ids = _device_lock_ids_for_delete(
                initial_plan, _device_rows(app), workers.list_public(),
            )
            if not key.startswith("linux:"):
                lock_ids.append(key)
            acquired_locks: list[asyncio.Lock] = []
            try:
                for lock_id in lock_ids:
                    lock = device_worker_locks.setdefault(lock_id, asyncio.Lock())
                    await lock.acquire()
                    acquired_locks.append(lock)
                try:
                    plan = await unified_delete_plan(key)
                except KeyError as exc:
                    raise HTTPException(404, str(exc)) from exc
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc

                # A Linux device deletion must first arrange host-side teardown
                # while its primary Agent is still connected. The Agent schedules
                # delayed removal so it can acknowledge before its own service stops.
                host_uninstall_result = None
                kind, _, linux_device_id = key.partition(":")
                if kind == "linux":
                    linux_device = next((row for row in _device_rows(app)
                                         if str(row.get("device_id") or "") == linux_device_id), None)
                    controller_id = str((linux_device or {}).get("controller_id") or "")
                    controller_row = next((row for row in workers.list_public()
                                           if str(row.get("worker_id") or "") == controller_id), None)
                    controller_meta = (controller_row or {}).get("metadata") or {}
                    try:
                        controller_slot = int(controller_meta.get("worker_slot") or 1)
                    except (TypeError, ValueError):
                        controller_slot = 0
                    if (not controller_id or not controller_row
                            or str(controller_meta.get("device_id_v124") or "") != linux_device_id
                            or controller_slot != 1
                            or not _recent(controller_row)
                            or not app.state.worker_sockets.get(controller_id)):
                        raise HTTPException(409, "设备总控 Agent 未在线或身份不匹配；为避免只删除中心端记录，暂不删除设备。请恢复 Agent 连接后重试")
                    install_record = installs.get(linux_device_id)
                    if not install_record or not _is_device_install(install_record):
                        raise HTTPException(409, "Linux 设备安装记录不存在，拒绝删除")
                    install_meta = _install_meta(install_record)
                    uninstall_state = str(install_meta.get("uninstall_state") or "")
                    if uninstall_state in {"scheduling", "scheduled"}:
                        raise HTTPException(409, "设备卸载已在进行中，请等待 Linux 主机回报完成")
                    completion_token = secrets.token_urlsafe(32)
                    accepted_token_hashes = [str(value) for value in (install_meta.get("uninstall_token_hashes") or []) if value]
                    accepted_token_hashes.append(token_hash(completion_token))
                    _persist_install_fields(
                        installs, linux_device_id,
                        metadata={"uninstall_state": "scheduling",
                                  "uninstall_token_hashes": accepted_token_hashes,
                                  "uninstall_started_at": _utc_iso()},
                    )
                    try:
                        uninstall_reply = await app.state.send_linux_worker_command(
                            controller_id, "uninstall_device",
                            {"device_id": linux_device_id, "server_url": _server_url(app, request),
                             "completion_token": completion_token},
                            wait=True, timeout=30,
                        )
                    except HTTPException:
                        _persist_install_fields(installs, linux_device_id,
                                                metadata={"uninstall_state": "schedule_unknown"})
                        raise
                    except Exception as exc:
                        _persist_install_fields(installs, linux_device_id,
                                                metadata={"uninstall_state": "schedule_unknown"})
                        logger.exception("Linux device host uninstall scheduling failed device_id=%s", linux_device_id)
                        raise HTTPException(502, "Linux 主机卸载任务未能安排，中心端记录保持不变") from exc
                    uninstall_result = (uninstall_reply or {}).get("result") if isinstance(uninstall_reply, dict) else None
                    if not isinstance(uninstall_result, dict) or uninstall_result.get("ok") is not True or uninstall_result.get("scheduled") is not True:
                        _persist_install_fields(installs, linux_device_id,
                                                metadata={"uninstall_state": "schedule_unknown"})
                        raise HTTPException(502, "Linux 主机未确认安排完整卸载，中心端记录保持不变")
                    latest_install = installs.get(linux_device_id)
                    latest_uninstall_state = str(_install_meta(latest_install).get("uninstall_state") or "") if latest_install else ""
                    if latest_uninstall_state == "completed":
                        return {"deleted": True, "already_completed": True, "device_key": key,
                                "message": "Linux 主机已完成卸载并回传确认", **plan}
                    _persist_install_fields(installs, linux_device_id,
                                            metadata={"uninstall_state": "scheduled"})
                    host_uninstall_result = {
                        "scheduled": True,
                        "delay_seconds": int(uninstall_result.get("delay_seconds") or 15),
                        "scope": str(uninstall_result.get("scope") or "chat2api_worker_installation_only"),
                    }
                    return {"deleted": False, "pending": True, "device_key": key,
                            "host_uninstall": host_uninstall_result,
                            "message": "Linux 主机卸载已安排，等待主机完成回执后再删除服务端记录", **plan}

                # Close live sockets and revoke remote/login sessions before
                # deleting persistent Worker identities and enrollments.
                for worker_id in plan["worker_ids"]:
                    sessions = getattr(app.state, "worker_login_sessions", None)
                    if sessions:
                        sessions.revoke(worker_id)
                    socket = app.state.worker_sockets.pop(worker_id, None)
                    if socket:
                        try:
                            await socket.close(code=4003, reason="Device deleted by administrator")
                        except Exception:
                            logger.exception("worker socket close during device deletion: %s", worker_id)
                    _delete_worker(workers, worker_id)
                if plan["install_id"]:
                    _delete_install_and_enrollment(app, plan["install_id"])
                for client_id in plan["client_ids"]:
                    try:
                        await app.state.registry.delete_client(client_id)
                    except KeyError:
                        pass
                for pairing_id in plan["pairing_ids"]:
                    try:
                        await app.state.pairings.delete(pairing_id)
                    except KeyError:
                        pass
                async with auth.codes.lock:
                    if auth.codes.windows_devices.pop(key, None) is not None:
                        await auth.codes.save()
                return {"deleted": True, "host_uninstall": host_uninstall_result, **plan}
            finally:
                for lock in reversed(acquired_locks):
                    lock.release()

    @app.post("/api/workers/device-uninstall/complete")
    async def complete_linux_device_uninstall(request: Request) -> dict[str, Any]:
        body = await request.json()
        device_id = str((body or {}).get("device_id") or "") if isinstance(body, dict) else ""
        completion_token = str((body or {}).get("completion_token") or "") if isinstance(body, dict) else ""
        if not device_id or len(device_id) > 128 or len(completion_token) < 32:
            raise HTTPException(400, "Invalid Linux device uninstall receipt")
        key = "linux:" + device_id
        async with unified_delete_lock:
            async with device_worker_locks.setdefault(device_id, asyncio.Lock()):
                install_record = installs.get(device_id)
                if not install_record or not _is_device_install(install_record):
                    raise HTTPException(404, "Linux device uninstall record not found")
                metadata = _install_meta(install_record)
                expected_hashes = [str(value) for value in (metadata.get("uninstall_token_hashes") or []) if value]
                actual_hash = token_hash(completion_token)
                if not any(secrets.compare_digest(expected_hash, actual_hash) for expected_hash in expected_hashes):
                    raise HTTPException(403, "Invalid Linux device uninstall receipt")
                if metadata.get("uninstall_state") == "completed":
                    return {"deleted": True, "already_completed": True, "device_id": device_id}
                if metadata.get("uninstall_state") not in {"scheduling", "scheduled", "schedule_unknown"}:
                    raise HTTPException(409, "Linux device uninstall was not scheduled")
                plan = await unified_delete_plan(key)
                if str(plan.get("install_id") or "") != device_id:
                    raise HTTPException(409, "Linux device uninstall plan changed; refusing finalization")

                for worker_id in plan["worker_ids"]:
                    sessions = getattr(app.state, "worker_login_sessions", None)
                    if sessions:
                        sessions.revoke(worker_id)
                    socket = app.state.worker_sockets.pop(worker_id, None)
                    if socket:
                        try:
                            await socket.close(code=4003, reason="Linux device uninstall completed")
                        except Exception:
                            logger.exception("worker socket close after Linux device uninstall: %s", worker_id)
                    _delete_worker(workers, worker_id)

                with workers._lock:
                    workers.data["enrollments"] = {
                        digest: item for digest, item in workers.data.get("enrollments", {}).items()
                        if str(item.get("install_id") or "") != device_id
                    }
                    workers._save()
                for client_id in plan["client_ids"]:
                    try:
                        await app.state.registry.delete_client(client_id)
                    except KeyError:
                        pass
                for pairing_id in plan["pairing_ids"]:
                    try:
                        await app.state.pairings.delete(pairing_id)
                    except KeyError:
                        pass
                async with auth.codes.lock:
                    if auth.codes.windows_devices.pop(key, None) is not None:
                        await auth.codes.save()
                _persist_install_fields(
                    installs, device_id, state="deleted", enabled=False, install_command="", code_hash="",
                    metadata={"uninstall_state": "completed", "uninstall_completed_at": _utc_iso()},
                )
                return {"deleted": True, "already_completed": False, "device_id": device_id,
                        "workers_deleted": plan["worker_ids"], "clients_deleted": plan["client_ids"],
                        "pairings_deleted": plan["pairing_ids"]}

    @app.get("/api/admin/linux-legacy-records")
    async def list_legacy_linux_records(request: Request) -> dict[str, Any]:
        admin(request)
        snapshot = _legacy_snapshot(app)
        return {**snapshot, "worker_count": len(snapshot["workers"]), "installation_count": len(snapshot["installations"])}

    @app.delete("/api/admin/linux-legacy-records")
    async def purge_legacy_linux_records(request: Request) -> dict[str, Any]:
        admin(request)
        body = await request.json()
        if str(body.get("confirm") or "") != "PURGE_LEGACY_LINUX":
            raise HTTPException(400, "需要明确确认清理旧 Linux 数据")
        snapshot = _legacy_snapshot(app)
        online = [row for row in snapshot["workers"] if row.get("online")]
        if online:
            raise HTTPException(409, "仍有旧 Linux Worker 在线，先在目标主机卸载后再清理")
        for worker in snapshot["workers"]:
            await _release_pairing(app, worker)
        worker_ids = [str(row.get("worker_id") or "") for row in snapshot["workers"] if row.get("worker_id")]
        install_ids = [str(row.get("install_id") or "") for row in snapshot["installations"] if row.get("install_id")]
        for worker_id in worker_ids:
            _delete_worker(workers, worker_id)
        for install_id in install_ids:
            _delete_install_and_enrollment(app, install_id)
        return {"deleted": True, "workers_deleted": worker_ids, "installations_deleted": install_ids}

    @app.get(ASSET_PATH, include_in_schema=False)
    async def linux_device_authority_asset() -> Response:
        return Response(script, media_type="application/javascript", headers={"Cache-Control": "no-store"})

    @app.middleware("http")
    async def linux_device_authority_console(request: Request, call_next):
        response = await call_next(request)
        if request.url.path != "/admin" or response.status_code != 200:
            return response
        content_type = str(response.headers.get("content-type") or "")
        if "text/html" not in content_type:
            return response
        body = b""
        async for chunk in response.body_iterator:
            body += chunk
        html = body.decode("utf-8", errors="replace")
        # Historical Linux console scripts are removed instead of hidden so they
        # cannot poll, render, relay actions, or make device decisions.
        html = LEGACY_LINUX_ASSET_RE.sub("", html)
        marker = f'<script src="{ASSET_PATH}?v=0.22.250"></script>'
        if marker not in html:
            html = html.replace("</body>", marker + "</body>") if "</body>" in html else html + marker
        headers = {key: value for key, value in response.headers.items() if key.lower() not in {"content-length", "content-type"}}
        headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        return Response(html, status_code=response.status_code, headers=headers, media_type="text/html")

    logger.info("Linux device authority v124 installed as sole Linux console owner")
    return app
