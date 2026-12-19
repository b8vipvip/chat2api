from __future__ import annotations

import asyncio
import copy
import logging
import re
import secrets
import shlex
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from . import linux_worker_patch as worker_control
from .admin_auth import SESSION_COOKIE
from .linux_worker_installs import code_hash
from .linux_workers import iso, token_hash, utcnow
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
        device_id = _device_id(device)
        primary_id = str(device.get("worker_id") or "")
        worker_rows: list[dict[str, Any]] = []
        for source in workers:
            if source.get("revoked_at"):
                continue  # Revoked Workers are not active device slots.
            worker_id = str(source.get("worker_id") or "")
            worker_meta = source.get("metadata") if isinstance(source.get("metadata"), dict) else {}
            is_primary = bool(primary_id and worker_id == primary_id)
            is_controller_child = (
                int(worker_meta.get("device_controller_revision") or 0) == 127
                and str(worker_meta.get("controller_worker_id") or "") == primary_id
                and str(worker_meta.get("device_id_v124") or "") == device_id
            )
            if not is_primary and not is_controller_child:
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
        result.append({
            "device_id": device_id,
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
            "install_created_at": device.get("created_at"),
            "install_updated_at": device.get("updated_at"),
            "workers": worker_rows,
            "worker_count": len(worker_rows),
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
) -> dict[str, Any]:
    """Resolve deletion against authoritative IDs; never group by visible names.

    A device row may represent a Linux installation, physical Bridge device,
    standalone Bridge client or an unused pairing credential. The plan is
    calculated server-side from stored identities, not client-supplied lists.
    """
    kind, sep, identity = str(key).partition(":")
    if not sep or not identity or kind not in {"linux", "physical", "client", "pairing"}:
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
    selected_codes: set[str] = set()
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
    if not (install_id or selected_clients or selected_workers or selected_codes):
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
        "shared_device_pairing": True,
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
        "agent_version": "0.3.9",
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
            int(metadata.get("device_controller_revision") or 0) == 127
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
                if isinstance(item, dict)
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
            f"--pairing-code {shlex.quote(pairing_code)} --device-name {shlex.quote(device_name)}"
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
    worker_control.ALLOWED_COMMANDS = frozenset(set(worker_control.ALLOWED_COMMANDS) | {"provision_worker"})

    @app.get("/api/admin/linux-devices")
    async def list_linux_devices(request: Request) -> dict[str, Any]:
        admin(request)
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

    @app.get("/api/admin/linux-devices/setup-options")
    async def linux_device_setup_options(request: Request) -> dict[str, Any]:
        admin(request)
        return await setup_options()

    @app.post("/api/admin/linux-devices")
    async def create_linux_device(request: Request) -> dict[str, Any]:
        admin(request)
        body = await request.json()
        pairing_id = str(body.get("pairing_id") or "").strip()
        proxy_id = str(body.get("proxy_id") or "").strip()
        async with device_create_lock:
            options = await setup_options()
            pairing = next((item for item in options["pairing_codes"] if item["pairing_id"] == pairing_id), None)
            proxy = next((item for item in options["proxies"] if item["proxy_id"] == proxy_id), None)
            if not pairing or not pairing.get("enabled") or pairing.get("paired"):
                raise HTTPException(409, "请选择启用且未配对的设备码")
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

    @app.post("/api/admin/linux-devices/{device_id}/workers")
    async def add_linux_device_worker(device_id: str, request: Request) -> dict[str, Any]:
        admin(request)
        lock = device_worker_locks.setdefault(device_id, asyncio.Lock())
        async with lock:
            device = next((row for row in _device_rows(app) if row["device_id"] == device_id), None)
            if not device:
                raise HTTPException(404, "Linux 设备不存在")
            primary = next((row for row in device.get("workers", []) if int(row.get("worker_slot") or 0) == 1), None)
            if not primary:
                raise HTTPException(409, "请先完成设备首次安装，再增加 Worker")
            if str(primary.get("agent_version") or "") != LINUX_WORKER_DEVICE_CONTROLLER_VERSION:
                raise HTTPException(409, f"请先点击设备列表中的更新，将该设备升级到总控 Agent {LINUX_WORKER_DEVICE_CONTROLLER_VERSION} 后再增加 Worker")

            # Reuse unfinished logical identities after a lost acknowledgement.
            existing_child = next((
                row for row in workers.list_public()
                if not row.get("revoked_at")
                and str((row.get("metadata") or {}).get("device_id_v124") or "") == device_id
                and str((row.get("metadata") or {}).get("controller_worker_id") or "") == str(primary.get("worker_id") or "")
                and str((row.get("metadata") or {}).get("provision_state") or "") in {"provisioning", "provisioning_unknown"}
            ), None)
            if existing_child:
                child_id = str(existing_child.get("worker_id") or "")
                slot = int((existing_child.get("metadata") or {}).get("worker_slot") or 0)
            else:
                occupied = {int(row.get("worker_slot") or 0) for row in device.get("workers", [])}
                occupied.update(
                    int((row.get("metadata") or {}).get("worker_slot") or 0)
                    for row in workers.list_public()
                    if not row.get("revoked_at")
                    and str((row.get("metadata") or {}).get("device_id_v124") or "") == device_id
                )
                slot = next((value for value in range(MIN_SLOT, MAX_SLOT + 1) if value not in occupied), None)
                if slot is None:
                    raise HTTPException(409, "此设备已达到 32 个 Worker 上限")
                child = _create_controller_child(workers, device=device, primary=primary, slot=slot)
                child_id = str(child.get("worker_id") or "")

            try:
                command = await app.state.send_linux_worker_command(
                    str(primary.get("worker_id") or ""),
                    "provision_worker",
                    {"worker_id": child_id, "worker_slot": slot, "device_name": str(device.get("device_name") or "")},
                    wait=True,
                    timeout=150,
                )
                result = command.get("result") if isinstance(command, dict) else {}
                if not isinstance(result, dict) or result.get("ok") is not True:
                    failure = result if isinstance(result, dict) else {}
                    error = str(failure.get("error") or "unknown_error").replace("\r", " ").replace("\n", " ").strip()[:120]
                    detail = str(failure.get("detail") or "").replace("\r", " ").replace("\n", " ").strip()[:360]
                    helper_exit = failure.get("helper_exit_code")
                    suffix = (f" · exit={helper_exit}" if helper_exit is not None else "") + (f" · {detail}" if detail else "")
                    raise RuntimeError(f"{error}{suffix}")
            except Exception as exc:
                # A timeout/lost acknowledgement is not proof of host failure.
                # Keep the ID so retries reconcile the same profile and slot.
                _merge_worker_metadata(workers, child_id, {
                    "provision_state": "provisioning_unknown",
                    "provision_last_error": str(exc).replace("\r", " ").replace("\n", " ")[:360],
                })
                logger.warning(
                    "Linux Worker provisioning outcome uncertain; retaining identity device_id=%s worker_id=%s slot=%s error=%s",
                    device_id, child_id, slot, type(exc).__name__,
                )
                raise HTTPException(502, "Worker 创建结果暂时无法确认，已保留原 Worker 身份；请稍后重试，系统将继续核对，不会重复创建。")

            _merge_worker_metadata(workers, child_id, {
                "provision_state": "provisioned",
                "provision_last_error": "",
            })
            return {
                "created": True,
                "reused": bool(existing_child),
                "device_id": device_id,
                "worker_id": child_id,
                "worker_slot": slot,
                "shared_pairing": True,
                "shared_proxy": True,
                "profile_only_isolation": True,
                "worker": next((row for row in _device_rows(app) if row["device_id"] == device_id), {}).get("workers", []),
            }

    @app.delete("/api/admin/linux-devices/{device_id}")
    async def delete_linux_device(device_id: str, request: Request) -> dict[str, Any]:
        admin(request)
        lock = device_worker_locks.setdefault(device_id, asyncio.Lock())
        async with lock:
            device = next((row for row in _device_rows(app) if row["device_id"] == device_id), None)
            if not device:
                raise HTTPException(404, "Linux 设备不存在")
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
                return {"deleted": True, **plan}
            finally:
                for lock in reversed(acquired_locks):
                    lock.release()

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
