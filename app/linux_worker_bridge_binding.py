from __future__ import annotations

import asyncio
import hashlib
import secrets
import threading
import time
from datetime import datetime, timezone
from dataclasses import dataclass
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Request


PATCH_VERSION = "0.22.3"
BINDING_TICKET_TTL_SECONDS = 180
MAX_BINDING_BODY_TEXT = 240


@dataclass
class BindingTicket:
    worker_id: str
    digest: str
    expires_at: float


class WorkerBridgeBindingTicketStore:
    """Memory-only, worker-bound, one-time extension binding tickets."""

    def __init__(self, *, now: Callable[[], float] = time.monotonic, ttl_seconds: int = BINDING_TICKET_TTL_SECONDS) -> None:
        self._now = now
        self._ttl_seconds = max(30, int(ttl_seconds))
        self._lock = threading.RLock()
        self._tickets: dict[str, BindingTicket] = {}
        self._worker_ticket: dict[str, str] = {}

    @staticmethod
    def _digest(raw: str) -> str:
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _purge(self) -> None:
        now = self._now()
        for digest, item in list(self._tickets.items()):
            if item.expires_at > now:
                continue
            self._tickets.pop(digest, None)
            if self._worker_ticket.get(item.worker_id) == digest:
                self._worker_ticket.pop(item.worker_id, None)

    def issue(self, worker_id: str) -> str:
        worker_id = str(worker_id)
        raw = "wbind_" + secrets.token_urlsafe(32)
        digest = self._digest(raw)
        with self._lock:
            self._purge()
            previous = self._worker_ticket.pop(worker_id, None)
            if previous:
                self._tickets.pop(previous, None)
            self._tickets[digest] = BindingTicket(worker_id=worker_id, digest=digest, expires_at=self._now() + self._ttl_seconds)
            self._worker_ticket[worker_id] = digest
        return raw

    def require(self, raw: str) -> BindingTicket:
        digest = self._digest(str(raw or ""))
        with self._lock:
            self._purge()
            item = self._tickets.get(digest)
            if not item:
                raise KeyError("Invalid or expired worker binding ticket")
            return item

    def consume(self, raw: str) -> BindingTicket:
        digest = self._digest(str(raw or ""))
        with self._lock:
            self._purge()
            item = self._tickets.pop(digest, None)
            if not item:
                raise KeyError("Invalid or expired worker binding ticket")
            if self._worker_ticket.get(item.worker_id) == digest:
                self._worker_ticket.pop(item.worker_id, None)
            return item


def _safe_text(value: Any, limit: int = MAX_BINDING_BODY_TEXT) -> str:
    return str(value or "").strip()[:limit]


def install_linux_worker_bridge_binding_patch(app: FastAPI) -> FastAPI:
    if getattr(app.state, "linux_worker_bridge_binding_installed", False):
        return app

    workers = app.state.linux_workers
    registry = app.state.registry
    tickets = WorkerBridgeBindingTicketStore()
    app.state.worker_bridge_binding_tickets = tickets
    app.state.linux_worker_bridge_binding_installed = True
    claim_locks: dict[str, asyncio.Lock] = {}

    # Match LinuxWorkerStore.record_extension_status inputs, excluding only
    # sampling times. Status edges sync immediately, steady telemetry at 10s.
    bridge_fields = (
        "device_id", "extension_version", "chatgpt_login_state", "chatgpt_login_composer_ready",
        "pairing_id", "linux_worker_pairing_id", "chatgpt_login_confidence", "chatgpt_login_strategy",
        "network_probe_status", "network_country_code", "network_probe_error", "account_type",
        "reserve_window_total", "reserve_window_active", "reserve_window_target", "reserve_window_idle_close_seconds",
    )
    last_sync: dict[str, tuple[float, tuple]] = {}

    async def sync_client(client_id: str, *, telemetry: bool = False) -> None:
        item = registry.clients.get(client_id)
        now = time.monotonic()
        signature = ()
        if item:
            signature = (item.version, item.device_id, item.connection_enabled, client_id in registry.sockets,
                         *(item.metadata.get(key) for key in bridge_fields))
            previous = last_sync.get(client_id)
            if telemetry and previous and now - previous[0] < 10 and previous[1] == signature:
                return
        worker = workers.worker_for_extension(client_id)
        if not worker:
            return
        if not item:
            workers.clear_extension_binding(worker["worker_id"], expected_client_id=client_id)
            return
        metadata = dict(item.metadata or {})
        try:
            workers.record_extension_status(
                worker["worker_id"],
                {
                    "client_id": client_id,
                    "device_id": item.device_id or metadata.get("device_id") or "",
                    "version": metadata.get("extension_version") or item.version,
                    "online": client_id in registry.sockets and item.connection_enabled,
                    "connection_enabled": item.connection_enabled,
                    "metadata": metadata,
                },
            )
            last_sync[client_id] = (now, signature)
        except (KeyError, TypeError, ValueError):
            return

    async def ensure_binding_metadata(client_id: str, worker_id: str, device_id: str) -> None:
        await registry.touch(
            client_id,
            {
                "linux_worker_id": worker_id,
                "linux_worker_binding_version": 30,
                "linux_worker_binding_source": "worker-ticket-v30",
                "device_id": device_id,
                "extension_id": client_id,
                "worker_id": worker_id,
                "platform": "linux",
                "status": "connected",
                "last_seen": datetime.now(timezone.utc).isoformat(),
            },
        )

    async def clear_registry_binding_metadata(client_id: str) -> None:
        if client_id not in registry.clients:
            return
        await registry.touch(
            client_id,
            {
                "linux_worker_id": "",
                "linux_worker_binding_version": 0,
                "linux_worker_binding_source": "replaced-offline-worker-binding-v30",
            },
        )

    def client_online(client_id: str) -> bool:
        item = registry.clients.get(client_id)
        return bool(item and item.connection_enabled and client_id in registry.sockets)

    # Keep Worker state synchronized with the authoritative extension registry.
    if not getattr(registry, "_chat2api_linux_worker_binding_v30", False):
        base_touch = registry.touch
        base_attach = registry.attach
        base_detach = registry.detach
        base_set_connection_enabled = registry.set_connection_enabled
        base_delete_client = registry.delete_client

        async def touch_with_worker_sync(
            client_id: str,
            metadata: dict[str, Any] | None = None,
            *,
            websocket: Any | None = None,
        ) -> bool:
            # Preserve the registry's current-socket guard through every
            # installed touch decorator. A stale socket must not refresh
            # worker metadata or trigger a worker-binding synchronization.
            accepted = await base_touch(client_id, metadata, websocket=websocket)
            if not accepted:
                return False
            if websocket is not None and registry.sockets.get(client_id) is not websocket:
                return False
            await sync_client(client_id, telemetry=websocket is not None)
            return True

        async def attach_with_worker_sync(client_id: str, websocket) -> None:
            await base_attach(client_id, websocket)
            if registry.sockets.get(client_id) is websocket:
                await sync_client(client_id, telemetry=True)

        async def detach_with_worker_sync(client_id: str, websocket) -> None:
            await base_detach(client_id, websocket)
            if client_id not in registry.sockets:
                await sync_client(client_id)

        async def set_connection_enabled_with_worker_sync(client_id: str, enabled: bool):
            item = await base_set_connection_enabled(client_id, enabled)
            await sync_client(client_id)
            return item

        async def delete_client_with_worker_cleanup(client_id: str):
            item = await base_delete_client(client_id)
            last_sync.pop(client_id, None)
            workers.clear_extension_binding_by_client(client_id)
            return item

        registry.touch = touch_with_worker_sync
        registry.attach = attach_with_worker_sync
        registry.detach = detach_with_worker_sync
        registry.set_connection_enabled = set_connection_enabled_with_worker_sync
        registry.delete_client = delete_client_with_worker_cleanup
        registry._chat2api_linux_worker_binding_v30 = True

    async def authorization(worker):
        if worker.get("slot_cleanup"):
            raise HTTPException(409, "Worker 正在清理，暂停绑定")
        meta = worker.get("metadata") or {}
        if meta.get("provision_state") == "deprovisioning":
            raise HTTPException(409, "Worker 正在清理，暂停绑定")
        if worker.get("enabled") is False or meta.get("controller_only"):
            raise HTTPException(409, "Worker is disabled or has not been created")
        if not meta.get("worker_scoped"):
            return None
        await app.state.pairings.ensure_loaded()
        code = app.state.pairings.get((meta.get("worker_pairing") or {}).get("pairing_id"))
        if (not code or not code.enabled or code.worker_slot != meta.get("worker_slot")
                or code.device_key != "linux:" + str(meta.get("device_id_v124"))):
            raise HTTPException(409, "Worker authorization is unavailable")
        return code

    @app.post("/api/workers/extension-binding-ticket")
    async def issue_extension_binding_ticket(request: Request) -> dict[str, Any]:
        auth_worker_id = _safe_text(request.headers.get("x-worker-id"), 120)
        worker_token = str(request.headers.get("x-worker-token") or "")
        if not auth_worker_id or not worker_token or not workers.authenticate(auth_worker_id, worker_token):
            raise HTTPException(401, "Invalid Worker credentials")
        auth = getattr(app.state, "worker_authorizations", None)
        if auth and (workers.data["workers"][auth_worker_id].get("metadata") or {}).get("controller_only"):
            await auth.prepare(auth_worker_id)
        worker_id = _safe_text(request.headers.get("x-target-worker-id"), 120) or auth_worker_id
        worker = workers.data["workers"].get(worker_id)
        if not worker or worker.get("revoked_at"):
            raise HTTPException(409, "Worker is unavailable")
        if worker_id != auth_worker_id:
            metadata = worker.get("metadata") if isinstance(worker.get("metadata"), dict) else {}
            if str(metadata.get("controller_worker_id") or "") != auth_worker_id:
                raise HTTPException(403, "Target Worker does not belong to this device controller")

        await authorization(worker)
        current_client_id = _safe_text(worker.get("extension_client_id"), 160)
        if current_client_id:
            if current_client_id in registry.clients:
                await ensure_binding_metadata(
                    current_client_id,
                    worker_id,
                    _safe_text(worker.get("extension_device_id") or registry.clients[current_client_id].device_id, 200),
                )
                await sync_client(current_client_id)
                if client_online(current_client_id):
                    return {"bound": True, "online": True, "worker_id": worker_id, "client_id": current_client_id, "version": PATCH_VERSION}
            else:
                workers.clear_extension_binding(worker_id, expected_client_id=current_client_id)
                current_client_id = ""

        # A durable binding with an offline client intentionally receives a fresh
        # proof. The same profile can reuse its existing credentials; if storage
        # was lost, the Worker may replace only this offline identity.
        ticket = tickets.issue(worker_id)
        server_url = app.state.settings.resolved_public_url(str(request.base_url)).rstrip("/")
        return {
            "bound": False,
            "worker_id": worker_id,
            "current_client_id": current_client_id or None,
            "ticket": ticket,
            "expires_in_seconds": BINDING_TICKET_TTL_SECONDS,
            "retry_after_seconds": 60,
            "server_url": server_url,
            "version": PATCH_VERSION,
        }

    @app.post("/api/extensions/worker-bind")
    async def claim_worker_extension_binding(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(400, "Invalid worker binding JSON") from exc
        if not isinstance(body, dict):
            raise HTTPException(400, "Invalid worker binding JSON")

        raw_ticket = str(body.get("ticket") or "")
        device_id = _safe_text(body.get("device_id"), 200)
        if len(device_id) < 8:
            raise HTTPException(400, "Extension device_id is required")
        client_id = _safe_text(body.get("client_id"), 180)
        client_token = str(body.get("client_token") or "")
        if bool(client_id) != bool(client_token):
            raise HTTPException(400, "client_id and client_token must be supplied together")

        # Consume before any async identity mutation so two concurrent claims can
        # never both pass the same proof.
        try:
            binding = tickets.consume(raw_ticket)
        except KeyError as exc:
            raise HTTPException(401, "Invalid or expired worker binding ticket") from exc

        worker = workers.data["workers"].get(binding.worker_id)
        if not worker or worker.get("revoked_at"):
            raise HTTPException(409, "Worker is unavailable")

        # Serialize consumed-ticket claims against scoped device lifecycle
        # operations. A second ticket may be issued while a first claim is
        # still awaiting durable registry/pairing writes.
        auth = getattr(app.state, "worker_authorizations", None)
        meta = worker.get("metadata") or {}
        device_key = str(meta.get("device_id_v124") or "")
        locks = getattr(auth, "locks", None)
        lock = (locks.setdefault(device_key, asyncio.Lock())
                if meta.get("worker_scoped") and device_key and isinstance(locks, dict)
                else claim_locks.setdefault(binding.worker_id, asyncio.Lock()))
        async with lock:
            return await claim_locked(binding, body, device_id, client_id, client_token)

    async def claim_locked(binding, body, device_id, client_id, client_token):
        # Distinguish external proof from a token generated later by this
        # server during exact pending/unacknowledged recovery.
        presented_credentials = bool(client_id and client_token)
        worker = workers.data["workers"].get(binding.worker_id)
        if not worker or worker.get("revoked_at"):
            raise HTTPException(409, "Worker is unavailable")
        code = await authorization(worker)
        metadata = dict(body.get("metadata") or {}) if isinstance(body.get("metadata"), dict) else {}
        safe_metadata = {
            "runtime_id": _safe_text(metadata.get("runtime_id"), 160),
            "device_id": device_id,
            "extension_version": _safe_text(body.get("version") or metadata.get("extension_version"), 40),
            "linux_worker_id": binding.worker_id,
            "linux_worker_binding_version": 30,
            "linux_worker_binding_source": "worker-ticket-v30",
        }
        safe_metadata = {key: value for key, value in safe_metadata.items() if value not in {"", None}}
        intent = None
        token: str | None = None
        if code:
            intent = {"worker_id": binding.worker_id, "pairing_id": code.pairing_id,
                      "device_key": code.device_key, "worker_slot": code.worker_slot,
                      "extension_device_id": device_id}

            def related_clients() -> set[str]:
                # Also count a conflicting row with only one of the exact
                # ownership identifiers, rather than silently creating a
                # duplicate Bridge for an ambiguous Worker or authorization.
                return {cid for cid, item in registry.clients.items()
                        if (item.metadata.get("linux_worker_id") == binding.worker_id
                            or item.pairing_id == code.pairing_id
                            or (registry.pending_worker_registrations.get(cid) or {}).get("worker_id") == binding.worker_id
                            or (registry.pending_worker_registrations.get(cid) or {}).get("pairing_id") == code.pairing_id
                            or (registry.unacknowledged_worker_registrations.get(cid) or {}).get("worker_id") == binding.worker_id
                            or (registry.unacknowledged_worker_registrations.get(cid) or {}).get("pairing_id") == code.pairing_id)}

            def scope_matches(cid: str, *, committed: bool = False) -> bool:
                current = workers.data["workers"].get(binding.worker_id)
                current_meta = (current or {}).get("metadata") or {}
                live_code = app.state.pairings.get(code.pairing_id)
                item = registry.clients.get(cid)
                return bool(current is worker and not current.get("revoked_at") and not current.get("slot_cleanup")
                            and current.get("enabled") is not False and current_meta.get("worker_scoped")
                            and current_meta.get("provision_state") != "deprovisioning"
                            and live_code is code and code.enabled
                            and code.device_key == intent["device_key"] == "linux:" + str(current_meta.get("device_id_v124"))
                            and code.worker_slot == intent["worker_slot"] == current_meta.get("worker_slot")
                            and (current_meta.get("worker_pairing") or {}).get("pairing_id") == code.pairing_id
                            and current.get("extension_client_id") in ("", None, cid)
                            and current.get("extension_device_id") in ("", None, device_id)
                            and code.bound_client_id in ("", None, cid)
                            and code.bound_device_id in ("", None, device_id)
                            and item and item.device_id == device_id and item.pairing_id == code.pairing_id
                            and item.metadata.get("linux_worker_id") == binding.worker_id
                            and item.metadata.get("linux_worker_binding_source") == "worker-ticket-v30"
                            and related_clients() == {cid}
                            and not any(cid in {str(other.get("extension_client_id") or ""),
                                        str(((other.get("metadata") or {}).get("bridge") or {}).get("client_id") or ""),
                                        str(((other.get("metadata") or {}).get("bridge") or {}).get("extension_id") or "")}
                                        for wid, other in workers.data["workers"].items() if wid != binding.worker_id)
                            and not any(other.bound_client_id == cid for other in app.state.pairings.items.values()
                                        if other.pairing_id != code.pairing_id)
                            and (not committed or (current.get("extension_client_id") == cid
                                and current.get("extension_device_id") == device_id
                                and code.bound_client_id == cid and code.bound_device_id == device_id
                                and (current_meta.get("worker_pairing") or {}).get("status") == "bound")))

            related = related_clients()
            if len(related) > 1:
                raise HTTPException(409, "Worker has ambiguous extension registration ownership")
            if related:
                prior_id = next(iter(related))
                marker = registry.pending_worker_registrations.get(prior_id)
                unacknowledged = registry.unacknowledged_worker_registrations.get(prior_id)
                known_owner = prior_id in (worker.get("extension_client_id"), code.bound_client_id)
                if unacknowledged is not None:
                    if (marker is not None or unacknowledged != intent or not known_owner
                            or not scope_matches(prior_id, committed=True)
                            or (client_id and client_id != prior_id)):
                        raise HTTPException(409, "Unacknowledged Worker registration ownership is not verified")
                    if not client_id:
                        try:
                            token = await registry.recover_unacknowledged_worker_registration(
                                prior_id, intent, lambda: scope_matches(prior_id, committed=True))
                        except PermissionError as exc:
                            raise HTTPException(409, str(exc)) from exc
                        client_id, client_token = prior_id, token
                elif marker is not None:
                    prior = registry.clients[prior_id]
                    if (marker != intent or not scope_matches(prior_id) or (client_id and client_id != prior_id)
                            or (not known_owner and (prior.last_seen_at is not None or prior_id in registry.sockets
                                or prior_id in registry.busy_clients or prior_id in registry.removing_worker_clients))):
                        raise HTTPException(409, "Pending Worker registration ownership is not verified")
                    if not client_id:
                        # A crash after registry.register and before binding the
                        # Worker can leave one never-connected pending row. Reuse
                        # this ID only with its exact server-owned durable intent;
                        # an unmarked historical row is never claimed or deleted.
                        try:
                            token = await registry.recover_pending_worker_registration(
                                prior_id, intent, lambda: scope_matches(prior_id))
                        except PermissionError as exc:
                            raise HTTPException(409, str(exc)) from exc
                        client_id, client_token = prior_id, token
                elif not known_owner:
                    raise HTTPException(409, "Worker extension registration requires ownership verification")

        if (code and code.bound_client_id and code.bound_client_id not in registry.clients
                and client_id in ("", code.bound_client_id)
                and worker.get("extension_client_id") in ("", None, code.bound_client_id)):
            # A one-use ticket for this exact slot can recover a missing registry
            # row. Never bypass authentication for any existing client.
            async with app.state.pairings.lock:
                code.bound_client_id = code.bound_device_id = None
                await app.state.pairings.save()
            client_id = ""

        if client_id:
            if not await registry.authenticate(client_id, client_token):
                raise HTTPException(401, "Invalid extension credentials")
            item = registry.clients.get(client_id)
            if code and item and item.pairing_id and item.pairing_id != code.pairing_id:
                raise HTTPException(409, "Extension belongs to another Worker authorization")
            if item and item.device_id and str(item.device_id) != device_id:
                raise HTTPException(409, "Extension credentials belong to another device_id")
            previous_worker = _safe_text((item.metadata or {}).get("linux_worker_id"), 120) if item else ""
            if previous_worker and previous_worker != binding.worker_id:
                previous = workers.data["workers"].get(previous_worker)
                if previous and not previous.get("revoked_at"):
                    raise HTTPException(409, "Extension is already bound to another active Linux Worker")

        current_client_id = _safe_text(worker.get("extension_client_id"), 180)
        if code and code.bound_client_id and code.bound_client_id not in (current_client_id, client_id):
            raise HTTPException(409, "Worker authorization is already bound")
        if current_client_id and current_client_id != client_id:
            if client_online(current_client_id):
                raise HTTPException(409, "Linux Worker already has an online bound extension")
            if code and code.bound_client_id == current_client_id:
                # Only an authenticated, single-use ticket for this exact slot
                # may replace the offline Bridge after profile storage loss.
                async with app.state.pairings.lock:
                    code.bound_client_id = code.bound_device_id = None
                    await app.state.pairings.save()
                if current_client_id in registry.clients:
                    await registry.delete_client(current_client_id)
            workers.clear_extension_binding(binding.worker_id, expected_client_id=current_client_id)
            await clear_registry_binding_metadata(current_client_id)

        created = False
        if not client_id:
            client_id, token = await registry.register(
                _safe_text(body.get("name"), 120) or f"Linux Worker {worker.get('name') or binding.worker_id}",
                _safe_text(body.get("browser_name"), 80) or "Chrome",
                _safe_text(body.get("version"), 40) or "unknown",
                safe_metadata,
                device_id=device_id,
                pairing_id=code.pairing_id if code else None,
                **({"worker_registration_intent": intent} if intent else {}),
            )
            created = True

        try:
            workers.bind_extension(binding.worker_id, client_id, device_id)
        except ValueError as exc:
            if created and not intent:
                await registry.delete_client(client_id)
            raise HTTPException(409, str(exc)) from exc

        await ensure_binding_metadata(client_id, binding.worker_id, device_id)
        await sync_client(client_id)
        if code:
            state = await app.state.reconcile_worker_authorization(binding.worker_id)
            if state.get("status") != "bound":
                if created and not intent:
                    await registry.delete_client(client_id)
                raise HTTPException(409, "Worker authorization could not be bound")
            if client_id in registry.pending_worker_registrations:
                try:
                    await registry.complete_pending_worker_registration(
                        client_id, intent, lambda: scope_matches(client_id, committed=True))
                except PermissionError as exc:
                    raise HTTPException(409, str(exc)) from exc
            if presented_credentials and client_id in registry.unacknowledged_worker_registrations:
                try:
                    await registry.acknowledge_worker_registration(
                        client_id, intent, lambda: scope_matches(client_id, committed=True))
                except PermissionError as exc:
                    raise HTTPException(409, str(exc)) from exc

        result: dict[str, Any] = {
            "bound": True,
            "worker_id": binding.worker_id,
            "client_id": client_id,
            "reused": not created,
            "version": PATCH_VERSION,
        }
        if token:
            result["token"] = token
        return result

    return app
