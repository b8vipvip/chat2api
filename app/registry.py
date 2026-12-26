from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import WebSocket

from .worker_socket_guard import WorkerSocketGuard
from .timezone_utils import beijing_now_iso, to_beijing_iso
from .login_readiness import chatgpt_routing_ready
from .private_storage import read_private_bytes, write_private_bytes_atomic


def utc_now() -> str:
    """Backward-compatible helper name; canonical timestamps are Asia/Shanghai."""
    return beijing_now_iso()


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _model_id(item: Any) -> str:
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        return str(item.get("id") or "").strip()
    return ""


@dataclass
class PersistedClient:
    client_id: str
    name: str
    browser_name: str
    version: str
    token_hash: str
    created_at: str
    last_seen_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    device_id: str | None = None
    pairing_id: str | None = None
    connection_enabled: bool = True


class ClientRegistry:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.path = data_dir / "clients.json"
        self.clients: dict[str, PersistedClient] = {}
        # Server-owned durable intent, separate from client-writable metadata.
        # Older registry readers ignore this optional top-level JSON field.
        self.pending_worker_registrations: dict[str, dict[str, Any]] = {}
        # Completion of the server-side binding is not proof that Chrome
        # received the credentials. Retain exact committed intent until an
        # actual credential-bearing claim or authenticated socket attach.
        self.unacknowledged_worker_registrations: dict[str, dict[str, Any]] = {}
        self.sockets: dict[str, WebSocket] = {}
        self.socket_locks: dict[str, asyncio.Lock] = {}
        self.busy_clients: set[str] = set()
        # Prevent new dispatches while letting existing streams finish or cancel.
        self.removing_worker_clients: set[str] = set()
        # Server-receipt monotonic time. Worker browser clocks may be skewed;
        # only new correlated extension.status updates refresh this timestamp.
        self.worker_pool_capacity_received_at: dict[str, float] = {}
        self.api_key_routes: dict[str, str] = {}
        # A completed native snapshot may remain interactive for a bounded
        # period. Retain only the original request-to-tab socket authority;
        # reconnects never inherit this route.
        self.native_interaction_routes: dict[str, dict[str, Any]] = {}
        self.routing_key_context: contextvars.ContextVar[str | None] = contextvars.ContextVar(
            "chat2api_api_key_route", default=None
        )
        self.lock = asyncio.Lock()
        self.socket_guards: dict[str, WorkerSocketGuard] = {}
        self._telemetry_timer: asyncio.TimerHandle | None = None

    def defer_telemetry_save(self) -> None:
        # One trailing write for the whole registry. Do not move the deadline
        # on every message or a continuously busy process would never flush.
        if self._telemetry_timer is None:
            loop = asyncio.get_running_loop()
            self._telemetry_timer = loop.call_later(
                5, lambda: loop.create_task(self.flush_telemetry())
            )

    async def flush_telemetry(self) -> None:
        async with self.lock:
            if self._telemetry_timer is None:
                return
            try:
                # Always go through the live, decorated save (including disabled
                # Worker enforcement). Never write an old snapshot over a rotation.
                await self.save()
            except OSError:
                logging.getLogger("chat2api").exception("Worker telemetry flush failed")
                self._telemetry_timer = None
                self.defer_telemetry_save()


    async def load(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        stored = read_private_bytes(self.path)
        if stored is None:
            return
        try:
            payload = json.loads(stored.decode("utf-8"))
            for raw in payload.get("clients", []):
                if not isinstance(raw, dict):
                    continue
                value = dict(raw)
                if value.get("created_at"):
                    value["created_at"] = to_beijing_iso(value["created_at"]) or value["created_at"]
                if value.get("last_seen_at"):
                    value["last_seen_at"] = to_beijing_iso(value["last_seen_at"]) or value["last_seen_at"]
                item = PersistedClient(**value)
                self.clients[item.client_id] = item
            pending = payload.get("pending_worker_registrations")
            if isinstance(pending, dict):
                self.pending_worker_registrations = {key: value for key, value in pending.items()
                    if key in self.clients and isinstance(value, dict)}
            unacknowledged = payload.get("unacknowledged_worker_registrations")
            if isinstance(unacknowledged, dict):
                self.unacknowledged_worker_registrations = {key: value for key, value in unacknowledged.items()
                    if key in self.clients and isinstance(value, dict)}
            routes = payload.get("api_key_routes")
            if isinstance(routes, dict):
                self.api_key_routes = {
                    str(key): str(client_id)
                    for key, client_id in routes.items()
                    if str(key) and str(client_id)
                }
        except (OSError, ValueError, TypeError):
            self.clients = {}
            self.pending_worker_registrations = {}
            self.unacknowledged_worker_registrations = {}
            self.api_key_routes = {}

    async def save(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "clients": [vars(item) for item in self.clients.values()],
            "api_key_routes": dict(self.api_key_routes),
            "pending_worker_registrations": dict(self.pending_worker_registrations),
            "unacknowledged_worker_registrations": dict(self.unacknowledged_worker_registrations),
        }
        serialized = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        write_private_bytes_atomic(self.path, serialized)
        if self._telemetry_timer is not None:
            self._telemetry_timer.cancel()
            self._telemetry_timer = None

    def set_routing_key(self, key_id: str | None) -> None:
        self.routing_key_context.set(str(key_id) if key_id else None)

    def route_for_key(self, key_id: str) -> str | None:
        return self.api_key_routes.get(str(key_id))

    def _remember_route(self, key_id: str | None, client_id: str) -> None:
        if not key_id:
            return
        if self.api_key_routes.get(key_id) == client_id:
            return
        self.api_key_routes[key_id] = client_id
        try:
            asyncio.get_running_loop().create_task(self.save())
        except RuntimeError:
            pass

    async def register(
        self,
        name: str,
        browser_name: str,
        version: str,
        metadata: dict[str, Any],
        *,
        device_id: str | None = None,
        pairing_id: str | None = None,
        worker_registration_intent: dict[str, Any] | None = None,
    ) -> tuple[str, str]:
        async with self.lock:
            client_id = "ext_" + secrets.token_urlsafe(9).replace("-", "").replace("_", "")
            token = secrets.token_urlsafe(32)
            self.clients[client_id] = PersistedClient(
                client_id=client_id,
                name=name,
                browser_name=browser_name,
                version=version,
                token_hash=token_hash(token),
                created_at=utc_now(),
                metadata=dict(metadata),
                device_id=str(device_id or "").strip() or None,
                pairing_id=str(pairing_id or "").strip() or None,
            )
            if worker_registration_intent is not None:
                self.pending_worker_registrations[client_id] = dict(worker_registration_intent)
            try:
                await self.save()
            except Exception:
                self.clients.pop(client_id, None)
                self.pending_worker_registrations.pop(client_id, None)
                raise
            return client_id, token

    async def recover_pending_worker_registration(self, client_id: str, intent: dict[str, Any], validate) -> str:
        """Rotate only a never-connected, exact server-staged Worker identity."""
        async with self.lock:
            item = self.clients.get(client_id)
            if (not item or self.pending_worker_registrations.get(client_id) != intent
                    or client_id in self.unacknowledged_worker_registrations
                    or item.pairing_id != intent.get("pairing_id") or item.device_id != intent.get("extension_device_id")
                    or item.metadata.get("linux_worker_id") != intent.get("worker_id")
                    or not item.connection_enabled or item.last_seen_at is not None
                    or client_id in self.sockets or client_id in self.busy_clients
                    or client_id in self.socket_guards or client_id in self.worker_pool_capacity_received_at
                    or client_id in self.removing_worker_clients or client_id in self.api_key_routes.values()
                    or not validate()):
                raise PermissionError("Pending Worker registration ownership is not verified")
            token = secrets.token_urlsafe(32)
            previous = item.token_hash
            item.token_hash = token_hash(token)
            try:
                await self.save()
            except Exception:
                item.token_hash = previous
                raise
            return token

    async def complete_pending_worker_registration(self, client_id: str, intent: dict[str, Any], validate) -> None:
        """Record committed intent only after all durable ownership stores agree."""
        async with self.lock:
            if (self.pending_worker_registrations.get(client_id) != intent
                    or client_id in self.unacknowledged_worker_registrations or not validate()):
                raise PermissionError("Worker registration commitment is not verified")
            saved = self.pending_worker_registrations.pop(client_id)
            self.unacknowledged_worker_registrations[client_id] = saved
            try:
                await self.save()
            except Exception:
                self.unacknowledged_worker_registrations.pop(client_id, None)
                self.pending_worker_registrations[client_id] = saved
                raise

    async def recover_unacknowledged_worker_registration(self, client_id: str, intent: dict[str, Any], validate) -> str:
        """Reissue credentials only before any external receipt or socket attachment."""
        async with self.lock:
            item = self.clients.get(client_id)
            if (not item or self.unacknowledged_worker_registrations.get(client_id) != intent
                    or client_id in self.pending_worker_registrations
                    or item.pairing_id != intent.get("pairing_id") or item.device_id != intent.get("extension_device_id")
                    or item.metadata.get("linux_worker_id") != intent.get("worker_id")
                    or not item.connection_enabled or client_id in self.sockets
                    or client_id in self.socket_guards or client_id in self.busy_clients
                    or client_id in self.worker_pool_capacity_received_at or client_id in self.removing_worker_clients
                    or client_id in self.api_key_routes.values() or not validate()):
                raise PermissionError("Unacknowledged Worker registration ownership is not verified")
            # last_seen_at is also written by server-internal pairing sync;
            # the durable marker, cleared before external socket attachment,
            # is the independent proof that this identity was never attached.
            token = secrets.token_urlsafe(32)
            previous = item.token_hash
            item.token_hash = token_hash(token)
            try:
                await self.save()
            except Exception:
                item.token_hash = previous
                raise
            return token

    async def acknowledge_worker_registration(self, client_id: str, intent: dict[str, Any], validate) -> None:
        """A credential-bearing external claim proves delivery, not internal sync."""
        async with self.lock:
            saved = self.unacknowledged_worker_registrations.get(client_id)
            if saved is None:
                return
            if saved != intent or not validate():
                raise PermissionError("Worker credential acknowledgement ownership is not verified")
            self.unacknowledged_worker_registrations.pop(client_id)
            try:
                await self.save()
            except Exception:
                self.unacknowledged_worker_registrations[client_id] = saved
                raise

    async def rotate_token(
        self,
        client_id: str,
        *,
        name: str | None = None,
        browser_name: str | None = None,
        version: str | None = None,
        metadata: dict[str, Any] | None = None,
        device_id: str | None = None,
        pairing_id: str | None = None,
    ) -> tuple[str, str]:
        async with self.lock:
            item = self.clients.get(client_id)
            if not item:
                raise KeyError("Unknown client_id")
            token = secrets.token_urlsafe(32)
            self.socket_guards.pop(client_id, None)
            item.token_hash = token_hash(token)
            if name:
                item.name = str(name)[:120]
            if browser_name:
                item.browser_name = str(browser_name)[:80]
            if version:
                item.version = str(version)[:40]
            if metadata:
                item.metadata.update(dict(metadata))
            if device_id:
                item.device_id = str(device_id)
            if pairing_id:
                item.pairing_id = str(pairing_id)
            item.connection_enabled = True
            await self.save()
            return client_id, token

    def worker_admin_enabled(self, client_id: str) -> bool:
        """Single routing/authentication projection of the Worker-list switch."""
        client = self.clients.get(str(client_id))
        if not client or not client.connection_enabled:
            return False
        authority = getattr(self, "worker_master_enabled", None)
        return bool(authority(client_id)) if callable(authority) else True

    async def authenticate(self, client_id: str, token: str) -> bool:
        client = self.clients.get(client_id)
        return bool(
            client
            and self.worker_admin_enabled(client_id)
            and secrets.compare_digest(client.token_hash, token_hash(token))
        )

    async def attach(self, client_id: str, websocket: WebSocket) -> None:
        connection_receipt: tuple[int, int, int] | None = None
        async with self.lock:
            client = self.clients[client_id]
            if not self.worker_admin_enabled(client_id):
                raise PermissionError("Worker is disabled by administrator")
            # The WebSocket ingress authenticates the token (again after
            # accept) and opens its socket guard before calling attach.
            # This is external credential proof, unlike internal touch().
            # An authenticated socket means Chrome received a credential.
            # Persist this fact before installing the socket, so a crash
            # cannot make a previously connected profile look unacknowledged.
            marker = self.unacknowledged_worker_registrations.pop(client_id, None)
            if marker is not None:
                try:
                    await self.save()
                except Exception:
                    self.unacknowledged_worker_registrations[client_id] = marker
                    raise
            old = self.sockets.get(client_id)
            self.sockets[client_id] = websocket
            # Commit diagnostic generation at the same point as socket
            # ownership, not at handshake admission. A failed durable attach
            # must not reset the live predecessor's heartbeat evidence.
            guard = self.socket_guards.get(client_id)
            if guard is not None:
                generation = guard.opened(replacing=old is not None and old is not websocket)
                websocket._chat2api_worker_socket_generation = generation
                connection_receipt = (generation, len(guard.accepted), guard.replacements)
            # New Chrome connection means any former physical window IDs may
            # no longer exist. Require a new v132 verified snapshot.
            self.worker_pool_capacity_received_at.pop(client_id, None)
            self.socket_locks.setdefault(client_id, asyncio.Lock())
            client.last_seen_at = utc_now()
            self.defer_telemetry_save()
        if connection_receipt is not None:
            # Keep log I/O outside the registry lock, with the exact installed
            # generation captured even if another connection replaces it.
            logging.getLogger("chat2api").info(
                "Worker connected client_id=%s generation=%d accepted_60s=%d replacements=%d",
                client_id, *connection_receipt,
            )
        if old and old is not websocket:
            try:
                await asyncio.wait_for(old.close(code=4001, reason="Replaced by a newer connection"), 1)
            except (RuntimeError, OSError, TimeoutError):
                pass

    async def detach(self, client_id: str, websocket: WebSocket) -> None:
        async with self.lock:
            if self.sockets.get(client_id) is websocket:
                self.sockets.pop(client_id, None)
                self.worker_pool_capacity_received_at.pop(client_id, None)

    async def touch(
        self,
        client_id: str,
        metadata: dict[str, Any] | None = None,
        *,
        websocket: WebSocket | None = None,
    ) -> bool:
        # A replaced socket may remain runnable briefly while its close frame
        # propagates. It must not refresh the new socket's heartbeat, capacity,
        # version or device metadata.
        async with self.lock:
            if websocket is not None and self.sockets.get(client_id) is not websocket:
                return False
            client = self.clients.get(client_id)
            if not client:
                return False
            client.last_seen_at = utc_now()
            changed = False
            identity = (client.version, client.device_id, client.metadata.get("linux_worker_id"))
            if metadata:
                if metadata.get("worker_pool_admission_revision") == 224:
                    self.worker_pool_capacity_received_at[client_id] = time.monotonic()
                for key, value in metadata.items():
                    if client.metadata.get(key) != value:
                        client.metadata[key] = value
                        changed = True
                # The persisted version is initially populated at pairing, but a
                # paired extension can be upgraded in-place without rotating its
                # device identity. Accept only a bounded manifest-style version
                # from the already authenticated current Worker socket.
                reported_version = metadata.get("extension_version")
                if isinstance(reported_version, str):
                    reported_version = reported_version.strip()
                    if re.fullmatch(r"\d{1,3}\.\d{1,3}\.\d{1,5}(?:[-+][A-Za-z0-9._-]{1,20})?", reported_version):
                        if client.version != reported_version:
                            client.version = reported_version
                            changed = True
                reported_device = str(metadata.get("device_id") or "").strip()
                if reported_device and client.device_id != reported_device:
                    client.device_id = reported_device
                    changed = True
            if changed:
                if websocket is None or identity != (
                    client.version, client.device_id, client.metadata.get("linux_worker_id")
                ):
                    await self.save()
                else:
                    self.defer_telemetry_save()
            return True

    async def set_connection_enabled(self, client_id: str, enabled: bool) -> PersistedClient:
        async with self.lock:
            item = self.clients.get(client_id)
            if not item:
                raise KeyError("Unknown client_id")
            item.connection_enabled = bool(enabled)
            socket = self.sockets.get(client_id)
            await self.save()
        if not enabled and socket:
            try:
                await socket.close(code=4003, reason="Disconnected by administrator")
            except RuntimeError:
                pass
        return item

    async def delete_client(self, client_id: str) -> PersistedClient:
        """Delete one persisted extension identity and any sticky routes to it."""
        async with self.lock:
            item = self.clients.pop(client_id, None)
            if not item:
                raise KeyError("Unknown client_id")
            self.pending_worker_registrations.pop(client_id, None)
            self.unacknowledged_worker_registrations.pop(client_id, None)
            socket = self.sockets.pop(client_id, None)
            self.socket_locks.pop(client_id, None)
            self.socket_guards.pop(client_id, None)
            self.busy_clients.discard(client_id)
            self.worker_pool_capacity_received_at.pop(client_id, None)
            self.api_key_routes = {
                key_id: routed_client
                for key_id, routed_client in self.api_key_routes.items()
                if routed_client != client_id
            }
            await self.save()
        if socket:
            try:
                await socket.close(code=4004, reason="Extension history deleted by administrator")
            except RuntimeError:
                pass
        return item

    async def send(self, client_id: str, payload: dict[str, Any]) -> None:
        client = self.clients.get(client_id)
        if not self.worker_admin_enabled(client_id):
            raise RuntimeError("Chrome extension connection is disabled")
        request_type = str(payload.get("type") or "") if isinstance(payload, dict) else ""
        initial_request_types = {
            "chat.request", "image.request", "voice.request",
            "voice.live.start", "voice.live.request", "dictation.request",
        }
        request_followup_types = {
            "chat.cancel", "image.cancel", "voice.cancel", "dictation.cancel",
            "voice.live.audio", "voice.live.text", "voice.live.multimodal",
            "voice.live.cancel_response", "voice.live.stop",
        }
        cancellation_types = {
            "chat.cancel", "image.cancel", "voice.cancel", "dictation.cancel",
            "voice.live.cancel_response", "voice.live.stop",
        }
        if request_type in initial_request_types and not self.chatgpt_routing_ready(client_id):
            raise RuntimeError(
                "Chrome extension is online but ChatGPT is not logged in or the composer is not ready"
            )

        request_id = str(payload.get("request_id") or "") if isinstance(payload, dict) else ""
        broker = getattr(self, "request_broker", None)
        if request_type in initial_request_types and broker is not None and not request_id.strip():
            raise RuntimeError("Request ID is required for Worker dispatch")
        dispatch_state = (
            getattr(broker, "requests", {}).get(request_id)
            if broker and request_id and request_type in initial_request_types
            else None
        )
        # Bind the send operation to the exact Broker lease observed before
        # waiting for the socket lock. A missing lease must not become valid
        # later merely because another request reuses the same correlation ID.
        if request_id and broker is not None and request_type in initial_request_types and dispatch_state is None:
            raise RuntimeError("Request lease is no longer active")
        # Start the queue clock before waiting for the per-Worker send lock.
        if dispatch_state is not None and getattr(
            dispatch_state, "dispatch_socket_lock_wait_started_mono", None,
        ) is None:
            dispatch_state.dispatch_socket_lock_wait_started_mono = time.perf_counter()

        lock = self.socket_locks.setdefault(client_id, asyncio.Lock())
        async with lock:
            if dispatch_state is not None and getattr(
                dispatch_state, "dispatch_socket_lock_acquired_mono", None,
            ) is None:
                dispatch_state.dispatch_socket_lock_acquired_mono = time.perf_counter()

            # Re-read the socket while holding its send lock. A reconnect
            # between lookup and send must never redirect an active request's
            # follow-up/cancel message to a different Worker connection.
            websocket = self.sockets.get(client_id)
            if not websocket:
                raise RuntimeError("Chrome extension is offline")

            state = getattr(broker, "requests", {}).get(request_id) if broker and request_id else None
            if request_type in initial_request_types:
                if client_id in self.removing_worker_clients:
                    raise RuntimeError("Worker is draining for removal")
                # A request can be cancelled, timed out or released while it
                # waits behind another send on this Worker socket. Never send
                # an orphaned initial dispatch after its Broker lease vanished.
                if request_id and broker is not None and state is not dispatch_state:
                    raise RuntimeError("Request lease is no longer active")
                if state is not None:
                    if str(getattr(state, "client_id", "") or "") != client_id:
                        raise RuntimeError("Request is not assigned to this Worker")
                    if (
                        getattr(state, "terminal_event_type", None) is not None
                        or getattr(state, "completed_mono", None) is not None
                    ):
                        raise RuntimeError("Request is already terminal")
                    # Bind once to the socket that received the initial
                    # dispatch. R-06 timing must never rebind a request after
                    # reconnect or weaken the exact-socket ownership gate.
                    dispatch_socket = getattr(state, "dispatch_socket", None)
                    if dispatch_socket is None:
                        state.dispatch_socket = websocket
                    elif dispatch_socket is not websocket:
                        raise RuntimeError("Request Worker connection changed")
            elif request_type in {"chat.native.interaction", "chat.native.video.control"}:
                route = self.native_interaction_routes.get(request_id)
                if route is None or float(route.get("expires_mono") or 0) <= time.monotonic():
                    self.native_interaction_routes.pop(request_id, None)
                    raise RuntimeError("Native interaction request route expired")
                if (
                    str(route.get("client_id") or "") != client_id
                    or route.get("websocket") is not websocket
                ):
                    raise RuntimeError("Native interaction is not bound to the original Worker socket")
                websocket = route["websocket"]
            elif request_type in request_followup_types:
                expected_socket = getattr(state, "dispatch_socket", None) if state is not None else None
                terminal_event_type = getattr(state, "terminal_event_type", None) if state is not None else None
                allow_voice_live_terminal_cleanup = (
                    request_type == "voice.live.stop"
                    and terminal_event_type in {"image.error", "image.cancelled"}
                )
                if (
                    state is None
                    or expected_socket is None
                    or str(getattr(state, "client_id", "") or "") != client_id
                    or websocket is not expected_socket
                    or (terminal_event_type is not None and not allow_voice_live_terminal_cleanup)
                    or (
                        getattr(state, "completed_mono", None) is not None
                        and request_type not in cancellation_types
                    )
                ):
                    raise RuntimeError("Request Worker connection changed or is unavailable")
                websocket = expected_socket

            if dispatch_state is not None and getattr(
                dispatch_state, "dispatch_send_started_mono", None,
            ) is None:
                dispatch_state.dispatch_send_started_mono = time.perf_counter()
            try:
                await websocket.send_json(payload)
            except Exception:
                if dispatch_state is not None and getattr(
                    dispatch_state, "dispatch_send_completed_mono", None,
                ) is None:
                    dispatch_state.dispatch_send_completed_mono = time.perf_counter()
                raise
            else:
                if dispatch_state is not None and getattr(
                    dispatch_state, "dispatch_send_completed_mono", None,
                ) is None:
                    dispatch_state.dispatch_send_completed_mono = time.perf_counter()
            if request_type == "chat.request" and request_id:
                self.native_interaction_routes[request_id] = {
                    "client_id": client_id,
                    "websocket": websocket,
                    "expires_mono": time.monotonic() + 1800.0,
                }
                self.native_interaction_routes = {
                    key: route for key, route in self.native_interaction_routes.items()
                    if float(route.get("expires_mono") or 0) > time.monotonic()
                }
                while len(self.native_interaction_routes) > 128:
                    self.native_interaction_routes.pop(next(iter(self.native_interaction_routes)))

    def online_client_ids(self) -> list[str]:
        return sorted(
            client_id for client_id in self.sockets
            if client_id not in self.removing_worker_clients and self.worker_admin_enabled(client_id)
        )

    def chatgpt_routing_ready(self, client_id: str) -> bool:
        client = self.clients.get(str(client_id))
        return bool(client_id not in self.removing_worker_clients and client and chatgpt_routing_ready(client.metadata))

    def resolve_client(self, requested: str | None) -> str:
        key_id = self.routing_key_context.get()
        remaining = getattr(self, "rate_limit_remaining_seconds", None)

        def cooling_seconds(client_id: str) -> float:
            if not callable(remaining):
                return 0.0
            try:
                return max(0.0, float(remaining(client_id)))
            except (TypeError, ValueError):
                return 0.0

        if requested:
            if requested not in self.clients:
                raise KeyError("Unknown client_id")
            client = self.clients[requested]
            if not self.worker_admin_enabled(requested):
                raise ConnectionError("Requested Chrome extension is disabled by administrator")
            if requested not in self.sockets:
                raise ConnectionError("Requested Chrome extension is offline")
            if not self.chatgpt_routing_ready(requested):
                raise ConnectionError(
                    "Requested Chrome extension is online but ChatGPT is not logged in or the composer is not ready"
                )
            seconds = cooling_seconds(requested)
            if seconds > 0:
                raise ConnectionError(
                    f"Requested ChatGPT Worker is rate limited; retry after {int(seconds + 0.999)}s"
                )
            self._remember_route(key_id, requested)
            return requested

        transport_online = self.online_client_ids()
        if not transport_online:
            raise ConnectionError("No Chrome extension is online. Open Chrome with a paired chat2api extension.")
        ready = [client_id for client_id in transport_online if self.chatgpt_routing_ready(client_id)]
        if not ready:
            raise ConnectionError(
                "No ChatGPT-ready Chrome extension is available. Log in to ChatGPT on an enabled Worker first."
            )
        online = [client_id for client_id in ready if cooling_seconds(client_id) <= 0]
        if not online:
            retry_seconds = max(1, int(min(cooling_seconds(client_id) for client_id in ready) + 0.999))
            raise ConnectionError(
                f"All ChatGPT-ready Workers are rate limited; retry after {retry_seconds}s"
            )

        if key_id:
            previous = self.api_key_routes.get(key_id)
            if previous in online:
                return previous

        selected = secrets.choice(online)
        self._remember_route(key_id, selected)
        return selected

    def client_models(self, client_id: str) -> list[dict[str, Any]]:
        client = self.clients.get(client_id)
        if not client:
            return []
        models = client.metadata.get("models")
        if not isinstance(models, list):
            return []
        result: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in models:
            if isinstance(raw, str):
                item = {"id": raw, "label": raw, "capabilities": ["text"]}
            elif isinstance(raw, dict):
                item = dict(raw)
            else:
                continue
            model_id = _model_id(item)
            if not model_id or model_id in seen:
                continue
            seen.add(model_id)
            item["id"] = model_id
            item.setdefault("label", model_id)
            item.setdefault("capabilities", ["text"])
            result.append(item)
        return result

    def supports_model(self, client_id: str, model_id: str) -> bool:
        _ = client_id
        return bool(str(model_id or "").strip())

    def model_catalog(self, online_only: bool = True) -> list[dict[str, Any]]:
        catalog: dict[str, dict[str, Any]] = {
            "default": {
                "id": "default", "object": "model", "created": 0, "owned_by": "chat2api",
                "label": "ChatGPT current selection (zero-touch)",
                "capabilities": ["text", "vision", "file-understanding"], "clients": [],
            },
            "chatgpt-web": {
                "id": "chatgpt-web", "object": "model", "created": 0, "owned_by": "chat2api",
                "label": "Compatibility alias for default",
                "capabilities": ["text", "vision", "file-understanding"], "clients": [],
            },
            "gpt-image": {
                "id": "gpt-image", "object": "model", "created": 0, "owned_by": "chat2api",
                "label": "ChatGPT Images browser route",
                "capabilities": ["image-generation", "image-reference"], "clients": [],
            },
            "gpt-live": {
                "id": "gpt-live", "object": "model", "created": 0, "owned_by": "chat2api",
                "label": "ChatGPT Voice / GPT-Live route",
                "capabilities": ["voice-generation", "voice-conversation", "text"], "clients": [],
            },
            "gpt-live-mini": {
                "id": "gpt-live-mini", "object": "model", "created": 0, "owned_by": "chat2api",
                "label": "ChatGPT Voice / GPT-Live mini route",
                "capabilities": ["voice-generation", "voice-conversation", "text"], "clients": [],
            },
        }
        client_ids = [client_id for client_id in self.online_client_ids() if self.chatgpt_routing_ready(client_id)] if online_only else [
            client_id for client_id, item in self.clients.items() if item.connection_enabled
        ]
        base_ids = ("default", "chatgpt-web", "gpt-image", "gpt-live", "gpt-live-mini")
        for client_id in client_ids:
            for base_id in base_ids:
                if client_id not in catalog[base_id]["clients"]:
                    catalog[base_id]["clients"].append(client_id)
            for model in self.client_models(client_id):
                model_id = str(model["id"])
                entry = catalog.setdefault(
                    model_id,
                    {
                        "id": model_id,
                        "object": "model",
                        "created": 0,
                        "owned_by": "chat2api",
                        "label": model.get("label") or model_id,
                        "capabilities": model.get("capabilities") or ["text"],
                        "family": model.get("family"),
                        "reasoning": model.get("reasoning"),
                        "clients": [],
                    },
                )
                if client_id not in entry["clients"]:
                    entry["clients"].append(client_id)
                if model.get("selected"):
                    entry["selected_on"] = client_id
        order = {"default": 0, "chatgpt-web": 1, "gpt-image": 2, "gpt-live": 3, "gpt-live-mini": 4}
        return sorted(catalog.values(), key=lambda item: (order.get(str(item["id"]), 5), str(item["id"])))

    def summaries(self) -> list[dict[str, Any]]:
        bound_counts: dict[str, int] = {}
        for client_id in self.api_key_routes.values():
            bound_counts[client_id] = bound_counts.get(client_id, 0) + 1
        return [
            {
                "client_id": item.client_id,
                "name": item.name,
                "browser_name": item.browser_name,
                "version": item.version,
                "online": item.client_id in self.sockets and item.connection_enabled,
                "busy": item.client_id in self.busy_clients,
                "connection_enabled": item.connection_enabled,
                "device_id": item.device_id,
                "pairing_id": item.pairing_id,
                "bound_api_keys": bound_counts.get(item.client_id, 0),
                "last_seen_at": to_beijing_iso(item.last_seen_at) if item.last_seen_at else None,
                "created_at": to_beijing_iso(item.created_at) if item.created_at else None,
                "metadata": item.metadata,
                "chatgpt_routing_ready": self.chatgpt_routing_ready(item.client_id),
            }
            for item in self.clients.values()
        ]
