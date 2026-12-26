from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from .api_keys import load_or_create_data_secret
from .timezone_utils import beijing_now_iso, to_beijing_iso
from .private_storage import (open_private_regular_file, private_file_lock, read_private_bytes,
                              write_private_bytes_atomic)

# Refuse new closed-request writes at the budget rather than silently forget
# old history. A compact request+pairing digest record is ~136 bytes.
CLOSED_LINUX_REQUEST_HISTORY_MAX_BYTES = 16 * 1024 * 1024


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _cipher(secret: str) -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
    return Fernet(key)


@dataclass
class PairingCode:
    pairing_id: str
    name: str
    code_hash: str
    prefix: str
    created_at: str
    code_ciphertext: str | None = None
    enabled: bool = True
    bound_client_id: str | None = None
    bound_device_id: str | None = None
    last_paired_at: str | None = None
    source: str = "console"
    # Server-owned logical device. bound_device_id is the Chrome profile ID.
    device_key: str = ""
    worker_slot: int = 0
    request_id: str = ""

    def public(self) -> dict[str, Any]:
        return {
            "pairing_id": self.pairing_id,
            "name": self.name,
            "prefix": self.prefix,
            "created_at": to_beijing_iso(self.created_at) or self.created_at,
            "enabled": self.enabled,
            "bound_client_id": self.bound_client_id,
            "bound_device_id": self.bound_device_id,
            "last_paired_at": to_beijing_iso(self.last_paired_at) if self.last_paired_at else None,
            "source": self.source,
            "device_key": self.device_key,
            "worker_slot": self.worker_slot,
            "secret_recoverable": bool(self.code_ciphertext),
        }


class ClosedWorkerReservation(ValueError):
    """The exact device-scoped add request already ended with deletion."""


class PairingStore:
    """Persistent per-Worker authorizations and Windows device inventory.

    Pairing authentication still compares SHA-256 digests. Starting with v0.18,
    the raw pairing code is additionally encrypted with the server-local data key
    so an authenticated administrator can copy it from the console later. Older
    hash-only records are safely rotated to a new code on first copy request.
    """

    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / "pairing_codes.json"
        self.items: dict[str, PairingCode] = {}
        self.windows_devices: dict[str, str] = {}
        # Permanent, fixed-length digests only. Expiring a digest would
        # turn a late retry of a deleted Worker into a fresh reservation.
        self.closed_linux_worker_requests: set[str] = set()
        self._closed_request_markers: dict[str, str | None] = {}
        self.closed_request_history_path = data_dir / "closed_linux_worker_requests.json"
        self.closed_request_history_lock = data_dir / ".closed_linux_worker_requests.lock"
        self.registration_lock = asyncio.Lock()
        self.lock = asyncio.Lock()
        self.cipher = _cipher(load_or_create_data_secret(data_dir))
        self.loaded = False

    async def load(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stored = read_private_bytes(self.path)
        self._closed_request_markers = self._read_closed_request_markers()
        if stored is None:
            self.loaded = True
            return
        try:
            payload = json.loads(stored.decode("utf-8"))
            loaded: dict[str, PairingCode] = {}
            for raw in payload.get("pairing_codes", []):
                if not isinstance(raw, dict):
                    continue
                item = PairingCode(**raw)
                owner = payload.get("worker_assignments", {}).get(item.pairing_id, {})
                item.device_key = owner.get("device_key", "")
                item.worker_slot = owner.get("worker_slot", 0)
                item.request_id = owner.get("request_id", "")
                loaded[item.pairing_id] = item
            closed = payload.get("closed_linux_worker_requests", [])
            if (not isinstance(closed, list) or any(
                not isinstance(digest, str) or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)
                for digest in closed
            )):
                raise RuntimeError("Invalid closed Linux Worker request history; refusing to discard it")
            self.windows_devices = dict(payload.get("windows_devices", {}))
            self.closed_linux_worker_requests = set(closed)
            self.items = loaded
            if closed:
                # Migrate the atomic one-file closed history, if present, to
                # unconditional markers that survive an older writer's save.
                self._persist_closed_request_markers({digest: None for digest in closed})
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            # A corrupt existing store is not an empty store. In particular
            # losing deletion history would permit a stale add request again.
            raise RuntimeError("Pairing authorization history unreadable; refusing replacement") from exc
        self.loaded = True

    async def ensure_loaded(self) -> None:
        if not self.loaded:
            await self.load()

    async def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Keep the previous PairingCode schema readable on rollback.
        codes, assignments = [], {}
        for item in self.items.values():
            fields = asdict(item)
            owner = {k: fields.pop(k) for k in ("device_key", "worker_slot", "request_id")}
            if item.device_key:
                assignments[item.pairing_id] = owner
            codes.append(fields)
        payload = {"pairing_codes": codes, "windows_devices": self.windows_devices,
                   "worker_assignments": assignments,
                   "closed_linux_worker_requests": sorted(self.closed_linux_worker_requests)}
        serialized = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        write_private_bytes_atomic(self.path, serialized)

    @staticmethod
    def _linux_request_digest(device_key: str, request_id: str) -> str:
        if not device_key.startswith("linux:") or not request_id:
            return ""
        # JSON encoding disambiguates device/request boundaries, and no raw
        # request ID or pairing secret survives the deleted authorization.
        return _hash(json.dumps([device_key, request_id], ensure_ascii=False, separators=(",", ":")))

    @staticmethod
    def _valid_digest(value: Any) -> bool:
        return (isinstance(value, str) and len(value) == 64
                and all(char in "0123456789abcdef" for char in value))

    @staticmethod
    def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise RuntimeError("Duplicate key in closed Linux Worker request history")
            result[key] = value
        return result

    def _read_closed_request_markers(self) -> dict[str, str | None]:
        try:
            fd = open_private_regular_file(self.closed_request_history_path, os.O_RDONLY)
        except FileNotFoundError:
            return {}
        with os.fdopen(fd, "rb") as handle:
            if os.fstat(handle.fileno()).st_size > CLOSED_LINUX_REQUEST_HISTORY_MAX_BYTES:
                raise RuntimeError("Closed Linux Worker request history exceeds safe read budget")
            raw = handle.read(CLOSED_LINUX_REQUEST_HISTORY_MAX_BYTES + 1)
        if len(raw) > CLOSED_LINUX_REQUEST_HISTORY_MAX_BYTES:
            raise RuntimeError("Closed Linux Worker request history exceeds safe read budget")
        try:
            payload = json.loads(raw.decode("utf-8"), object_pairs_hook=self._unique_json_object)
        except (UnicodeError, ValueError) as exc:
            raise RuntimeError("Closed Linux Worker request history unreadable") from exc
        if (not isinstance(payload, dict) or set(payload) != {"version", "requests"}
                or type(payload.get("version")) is not int or payload["version"] != 1
                or not isinstance(payload.get("requests"), dict)
                or any(not self._valid_digest(key) or (value is not None and not self._valid_digest(value))
                       for key, value in payload["requests"].items())):
            raise RuntimeError("Invalid closed Linux Worker request history")
        return payload["requests"]

    def _persist_closed_request_markers(self, additions: dict[str, str | None]) -> None:
        # Semantic append-only ledger, atomically rewritten under a private
        # independent lock; older PairingStore writers never touch this path.
        with private_file_lock(self.closed_request_history_lock):
            saved = self._read_closed_request_markers()
            merged = dict(saved)
            for digest, pairing_digest in additions.items():
                if not self._valid_digest(digest) or (
                    pairing_digest is not None and not self._valid_digest(pairing_digest)
                ):
                    raise RuntimeError("Invalid closed Linux Worker request marker")
                if digest not in merged or pairing_digest is None:
                    merged[digest] = pairing_digest
            if merged != saved:
                data = json.dumps({"version": 1, "requests": merged}, sort_keys=True,
                                  separators=(",", ":")).encode("ascii")
                if len(data) > CLOSED_LINUX_REQUEST_HISTORY_MAX_BYTES:
                    raise RuntimeError("Closed Linux Worker request history exceeds safe write budget")
                write_private_bytes_atomic(self.closed_request_history_path, data)
            # Persist directory entry before deleting the original pairing.
            # POSIX rename atomicity alone is not a durable write-ahead marker.
            if os.name != "nt":
                directory_fd = os.open(self.closed_request_history_path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            self._closed_request_markers = merged

    def linux_worker_request_closed(self, device_key: str, request_id: str) -> bool:
        digest = self._linux_request_digest(device_key, request_id)
        if not digest:
            return False
        if digest in self.closed_linux_worker_requests:
            return True
        if digest not in self._closed_request_markers:
            return False
        original = self._closed_request_markers[digest]
        if original is None:
            return True
        # A write-ahead marker may have committed just before deletion failed.
        # Only that exact surviving original row is still a legitimate replay;
        # a recreated or ambiguous pairing cannot resurrect the request.
        active = [item for item in self.items.values()
                  if self._linux_request_digest(item.device_key, item.request_id) == digest]
        return not (len(active) == 1 and _hash(active[0].pairing_id) == original)

    def _encrypt(self, raw: str) -> str:
        return self.cipher.encrypt(raw.encode("utf-8")).decode("ascii")

    async def create(self, name: str = "Chrome 扩展", *, device_key: str = "",
                     worker_slot: int = 0, request_id: str = "") -> tuple[dict[str, Any], str]:
        await self.ensure_loaded()
        raw = "pair-" + secrets.token_urlsafe(18)
        item = PairingCode(
            pairing_id="pair_" + secrets.token_urlsafe(8).replace("-", "").replace("_", ""),
            name=(str(name or "Chrome 扩展").strip() or "Chrome 扩展")[:120],
            code_hash=_hash(raw),
            prefix=raw[:12],
            created_at=beijing_now_iso(),
            code_ciphertext=self._encrypt(raw),
            device_key=device_key, worker_slot=worker_slot, request_id=request_id,
            source="worker" if device_key else "console",
        )
        async with self.lock:
            # Check again under the same lock as delete/save, so a racing
            # close cannot be followed by a fresh record with the old ID.
            if self._linux_request_digest(device_key, request_id):
                self._closed_request_markers = self._read_closed_request_markers()
                if self.linux_worker_request_closed(device_key, request_id):
                    raise ClosedWorkerReservation()
                if any(existing.device_key == device_key and existing.request_id == request_id
                       for existing in self.items.values()):
                    raise ValueError("Linux Worker request already has an active reservation")
            self.items[item.pairing_id] = item
            try:
                await self.save()
            except Exception:
                self.items.pop(item.pairing_id, None)
                raise
        return item.public(), raw

    async def seed_legacy(self, code: str) -> None:
        await self.ensure_loaded()
        clean = str(code or "").strip()
        if not clean or clean == "change-me-pairing":
            return
        digest = _hash(clean)
        for item in self.items.values():
            if item.code_hash and secrets.compare_digest(item.code_hash, digest):
                if not item.code_ciphertext:
                    async with self.lock:
                        item.code_ciphertext = self._encrypt(clean)
                        await self.save()
                return
        item = PairingCode(
            pairing_id="pair_legacy_" + secrets.token_hex(4),
            name="旧版 .env 配对码",
            code_hash=digest,
            prefix=clean[:12],
            created_at=beijing_now_iso(),
            code_ciphertext=self._encrypt(clean),
            source="legacy-env",
        )
        async with self.lock:
            self.items[item.pairing_id] = item
            await self.save()

    def authorize(self, raw_code: str, device_id: str) -> PairingCode | None:
        digest = _hash(str(raw_code or ""))
        clean_device = str(device_id or "").strip()
        if not clean_device:
            return None
        for item in self.items.values():
            if not item.enabled or not item.code_hash:
                continue
            if not secrets.compare_digest(item.code_hash, digest):
                continue
            if item.device_key.startswith("linux:"):
                raise PermissionError("Linux Worker authorization requires its device Agent")
            if item.bound_device_id and item.bound_device_id != clean_device:
                raise PermissionError("Pairing code is already bound to another extension device")
            return item
        return None

    async def bind(self, pairing_id: str, client_id: str, device_id: str) -> PairingCode:
        await self.ensure_loaded()
        async with self.lock:
            item = self.items[pairing_id]
            if not item.enabled:
                raise PermissionError("Worker authorization is disabled")
            if item.device_key and item.bound_client_id and item.bound_client_id != client_id:
                raise PermissionError("Worker authorization is already in use")
            if item.bound_device_id and item.bound_device_id != device_id:
                raise PermissionError("Pairing code is already bound to another extension device")
            item.bound_client_id = client_id
            item.bound_device_id = device_id
            item.last_paired_at = beijing_now_iso()
            await self.save()
            return item

    async def set_enabled(self, pairing_id: str, enabled: bool) -> dict[str, Any]:
        await self.ensure_loaded()
        async with self.lock:
            item = self.items.get(pairing_id)
            if not item:
                raise KeyError("Unknown pairing code")
            item.enabled = bool(enabled)
            await self.save()
            return item.public()

    async def reveal_or_rotate(self, pairing_id: str) -> tuple[str, bool]:
        """Return the pairing secret, rotating legacy hash-only records if needed."""
        await self.ensure_loaded()
        async with self.lock:
            item = self.items.get(pairing_id)
            if not item:
                raise KeyError("Unknown pairing code")
            if item.code_ciphertext:
                try:
                    raw = self.cipher.decrypt(item.code_ciphertext.encode("ascii")).decode("utf-8")
                    if secrets.compare_digest(_hash(raw), item.code_hash):
                        return raw, False
                except (InvalidToken, ValueError, UnicodeDecodeError):
                    pass
            raw = "pair-" + secrets.token_urlsafe(18)
            item.code_hash = _hash(raw)
            item.prefix = raw[:12]
            item.code_ciphertext = self._encrypt(raw)
            await self.save()
            return raw, True

    async def delete(self, pairing_id: str) -> dict[str, Any]:
        await self.ensure_loaded()
        async with self.lock:
            item = self.items.get(pairing_id)
            if not item:
                raise KeyError("Unknown pairing code")
            digest = self._linux_request_digest(item.device_key, item.request_id)
            if digest:
                # Marker first: if the subsequent pairing save fails, the
                # exact original row remains active and the marker does not
                # close it. If deletion commits, even an older writer cannot
                # erase this independent durable proof.
                self._persist_closed_request_markers({digest: _hash(item.pairing_id)})
            self.items.pop(pairing_id)
            new_digest = bool(digest and digest not in self.closed_linux_worker_requests)
            if new_digest:
                self.closed_linux_worker_requests.add(digest)
            try:
                # The removed pairing and its closed request marker share
                # one atomic store update; no intermediate reusable ID.
                await self.save()
            except Exception:
                self.items[pairing_id] = item
                if new_digest:
                    self.closed_linux_worker_requests.discard(digest)
                raise
            return item.public()

    def list_public(self) -> list[dict[str, Any]]:
        return sorted((item.public() for item in self.items.values()), key=lambda x: x["created_at"], reverse=True)

    def get(self, pairing_id: str) -> PairingCode | None:
        return self.items.get(pairing_id)
