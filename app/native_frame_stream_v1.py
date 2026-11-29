"""Ephemeral, owner-scoped live Canvas/WebGL frame channel.

Frames are separate from immutable native DOM revisions. Only the latest
bounded JPEG per request surface is retained; atomic replacement lets multiple
API workers serve the same user's SSE and image requests.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from contextlib import contextmanager

from PIL import Image, ImageOps

REQUEST_ID = re.compile(r"(?:req|resp|imgreq)_[A-Za-z0-9_-]{6,100}")
CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{1,120}")
FRAME_ID = re.compile(r"[a-f0-9]{32}")
MAX_FRAME_BYTES = 1024 * 1024
MAX_FRAME_CHARS = 1398104
MAX_WIDTH = 2048
MAX_HEIGHT = 2048
MAX_PIXELS = 8 * 1024 * 1024
MAX_SURFACES = 4
MAX_AGE_SECONDS = 30 * 60
MAX_FRAME_STORE_BYTES = 32 * 1024 * 1024
MAX_FRAME_RECORDS = 128


@contextmanager
def _native_frame_file_lock(root: Path):
    """Serialize frame reads, writes and pruning across API worker processes."""
    lock_path = root / ".frames.lock"
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    acquired = False
    try:
        if os.name == "nt":
            import msvcrt
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"0")
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        acquired = True
        yield
    finally:
        try:
            if acquired:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


class NativeFrameStore:
    """Latest-frame store with owner/client binding and cross-process atomic files."""

    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "native_frames"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.root.chmod(0o700)
        except OSError:
            pass
        self._lock = threading.RLock()
        self._last_prune_at = 0.0

    @staticmethod
    def _valid_request(request_id: str) -> str:
        if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
            raise ValueError("invalid native frame request")
        return request_id

    def _paths(self, request_id: str, surface_id: int) -> tuple[Path, Path]:
        return (self.root / f"{request_id}-{surface_id}.jpg",
                self.root / f"{request_id}-{surface_id}.json")

    @staticmethod
    def _read_meta(path: Path) -> dict[str, Any] | None:
        try:
            value = json.loads(path.read_text("utf-8"))
            return value if isinstance(value, dict) else None
        except (OSError, ValueError, UnicodeError):
            return None

    @staticmethod
    def _normalize_jpeg(raw: bytes, width: int, height: int) -> tuple[bytes, int, int]:
        with Image.open(io.BytesIO(raw)) as probe:
            if probe.format != "JPEG" or probe.size != (width, height) or getattr(probe, "n_frames", 1) != 1:
                raise ValueError("invalid native frame image")
            probe.verify()
        with Image.open(io.BytesIO(raw)) as image:
            image = ImageOps.exif_transpose(image).convert("RGB")
            if image.size != (width, height):
                raise ValueError("native frame dimensions changed")
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=78, optimize=False, progressive=False)
            encoded = output.getvalue()
            if len(encoded) > MAX_FRAME_BYTES:
                for bounds, quality in (((1600, 900), 70), ((1280, 720), 62), ((1024, 576), 54)):
                    scaled = image.copy()
                    scaled.thumbnail(bounds, Image.Resampling.LANCZOS)
                    output = io.BytesIO()
                    scaled.save(output, format="JPEG", quality=quality, optimize=False, progressive=False)
                    encoded = output.getvalue()
                    width, height = scaled.size
                    if len(encoded) <= MAX_FRAME_BYTES:
                        break
            if not encoded or len(encoded) > MAX_FRAME_BYTES:
                raise ValueError("native frame exceeds encoded byte budget")
            return encoded, width, height

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
            if os.name != "nt":
                directory_fd = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass

    def _stored_image_path(self, request_id: str, surface_id: int,
                           meta: dict[str, Any]) -> Path | None:
        filename = meta.get("image_file")
        if filename is None:
            return self.root / f"{request_id}-{surface_id}.jpg"
        if (not isinstance(filename, str) or Path(filename).name != filename
                or not filename.startswith(f"{request_id}-{surface_id}-")
                or not filename.endswith(".jpg")):
            return None
        return self.root / filename

    def publish(self, request_id: str, owner: str, client_id: str, payload: object) -> dict[str, Any]:
        request_id = self._valid_request(request_id)
        if not isinstance(owner, str) or not owner or not isinstance(client_id, str) or not CLIENT_ID.fullmatch(client_id):
            raise ValueError("invalid native frame owner")
        if (not isinstance(payload, dict) or payload.get("type") != "chat.native.frame"
                or payload.get("request_id") != request_id):
            raise ValueError("invalid native frame envelope")
        frame_id = payload.get("frame_id")
        sequence, surface_id, revision = payload.get("sequence"), payload.get("surface_id"), payload.get("revision")
        width, height = payload.get("width"), payload.get("height")
        mime_type, encoded = payload.get("mime_type"), payload.get("data")
        if (not isinstance(frame_id, str) or not FRAME_ID.fullmatch(frame_id)
                or type(sequence) is not int or not 1 <= sequence <= 2**31 - 1
                or type(surface_id) is not int or not 0 <= surface_id < MAX_SURFACES
                or type(revision) is not int or not 1 <= revision <= 1_000_000
                or type(width) is not int or type(height) is not int
                or not 1 <= width <= MAX_WIDTH or not 1 <= height <= MAX_HEIGHT
                or width * height > MAX_PIXELS or mime_type != "image/jpeg"
                or not isinstance(encoded, str) or not 1 <= len(encoded) <= MAX_FRAME_CHARS):
            raise ValueError("native frame metadata exceeds bounds")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError) as error:
            raise ValueError("invalid native frame base64") from error
        if not raw or len(raw) > MAX_FRAME_BYTES:
            raise ValueError("native frame byte budget exceeded")
        normalized, width, height = self._normalize_jpeg(raw, width, height)
        digest = hashlib.sha256(normalized).hexdigest()
        legacy_image_path, meta_path = self._paths(request_id, surface_id)
        now = time.time()
        meta = {
            "request_id": request_id, "owner": owner, "client_id": client_id,
            "frame_id": frame_id, "surface_id": surface_id, "sequence": sequence,
            "revision": revision, "width": width, "height": height,
            "mime_type": "image/jpeg", "sha256": digest,
            "size": len(normalized), "updated_at": now,
        }
        with self._lock, _native_frame_file_lock(self.root):
            previous = self._read_meta(meta_path)
            previous_image_path = (
                self._stored_image_path(request_id, surface_id, previous)
                if isinstance(previous, dict) else legacy_image_path
            )
            if previous:
                if previous.get("owner") != owner or previous.get("client_id") != client_id:
                    raise ValueError("native frame owner changed")
                old_sequence = previous.get("sequence")
                if type(old_sequence) is int and sequence < old_sequence:
                    raise ValueError("stale native frame sequence")
                if type(old_sequence) is int and sequence == old_sequence:
                    if previous.get("frame_id") == frame_id and previous.get("sha256") == digest:
                        return {key: value for key, value in previous.items()
                                if key not in {"owner", "client_id", "sha256", "size", "image_file"}}
                    raise ValueError("conflicting native frame sequence")
            image_path = self.root / f"{request_id}-{surface_id}-{sequence}-{frame_id}.jpg"
            meta["image_file"] = image_path.name
            # The immutable image is committed first; the single metadata
            # replace is the commit point. A crash before it leaves the old
            # pointer and its image intact, while the new blob is an orphan
            # eligible for bounded cleanup.
            self._atomic_write(image_path, normalized)
            self._atomic_write(meta_path, json.dumps(meta, separators=(",", ":")).encode("utf-8"))
            if previous_image_path and previous_image_path != image_path:
                try:
                    previous_image_path.unlink(missing_ok=True)
                except OSError:
                    pass
            if now - self._last_prune_at >= 5.0:
                self._prune_locked(now)
                self._last_prune_at = now
        return {key: value for key, value in meta.items()
                if key not in {"owner", "client_id", "sha256", "size", "image_file"}}

    def _prune_locked(self, now: float) -> None:
        records = []
        total = 0
        for temp_path in self.root.glob("*.tmp"):
            try:
                if now - temp_path.stat().st_mtime > 60:
                    temp_path.unlink(missing_ok=True)
            except OSError:
                pass
        for meta_path in self.root.glob("*.json"):
            meta = self._read_meta(meta_path)
            if not isinstance(meta, dict):
                meta_path.unlink(missing_ok=True)
                meta_path.with_suffix(".jpg").unlink(missing_ok=True)
                continue
            request_id, surface = meta.get("request_id"), meta.get("surface_id")
            if (not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id)
                    or type(surface) is not int or not 0 <= surface < MAX_SURFACES):
                meta_path.unlink(missing_ok=True)
                continue
            image_path = self._stored_image_path(request_id, surface, meta)
            updated, size = meta.get("updated_at"), meta.get("size")
            if image_path is None or type(updated) not in (int, float) or now - updated > MAX_AGE_SECONDS:
                meta_path.unlink(missing_ok=True)
                if image_path is not None:
                    image_path.unlink(missing_ok=True)
                continue
            if type(size) is not int or size < 0:
                try:
                    size = image_path.stat().st_size
                except OSError:
                    size = 0
            records.append((float(updated), size, meta_path, image_path))
            total += size
        records.sort(key=lambda item: item[0])
        while records and (len(records) > MAX_FRAME_RECORDS or total > MAX_FRAME_STORE_BYTES):
            _, size, meta_path, image_path = records.pop(0)
            total -= size
            meta_path.unlink(missing_ok=True)
            image_path.unlink(missing_ok=True)
        # Remove unreferenced blobs left by a crash between image write and
        # metadata-pointer replacement, but allow in-flight writes to finish.
        referenced = set()
        for meta_path in self.root.glob("*.json"):
            meta = self._read_meta(meta_path)
            if isinstance(meta, dict):
                request_id, surface = meta.get("request_id"), meta.get("surface_id")
                if isinstance(request_id, str) and type(surface) is int:
                    path = self._stored_image_path(request_id, surface, meta)
                    if path is not None:
                        referenced.add(path.name)
        for image_path in self.root.glob("*.jpg"):
            if image_path.name in referenced:
                continue
            try:
                if now - image_path.stat().st_mtime > 60:
                    image_path.unlink(missing_ok=True)
            except OSError:
                pass

    def list(self, request_id: str, owner: str) -> list[dict[str, Any]]:
        request_id = self._valid_request(request_id)
        if not owner:
            return []
        result = []
        now = time.time()
        with _native_frame_file_lock(self.root):
            for meta_path in self.root.glob(request_id + "-*.json"):
                meta = self._read_meta(meta_path)
                if not isinstance(meta, dict) or meta.get("owner") != owner or meta.get("request_id") != request_id:
                    continue
                updated, surface = meta.get("updated_at"), meta.get("surface_id")
                if type(updated) not in (int, float) or now - updated > MAX_AGE_SECONDS:
                    continue
                if type(surface) is not int or not 0 <= surface < MAX_SURFACES:
                    continue
                image_path = self._stored_image_path(request_id, surface, meta)
                if image_path is None or not image_path.is_file():
                    continue
                result.append({key: value for key, value in meta.items()
                               if key not in {"owner", "client_id", "sha256", "size", "image_file"}})
        return sorted(result, key=lambda item: item["surface_id"])

    def get(self, request_id: str, owner: str, surface_id: int, sequence: int | None = None) -> tuple[bytes, dict[str, Any]] | None:
        request_id = self._valid_request(request_id)
        if not owner or type(surface_id) is not int or not 0 <= surface_id < MAX_SURFACES:
            return None
        _, meta_path = self._paths(request_id, surface_id)
        with _native_frame_file_lock(self.root):
            meta = self._read_meta(meta_path)
            if not isinstance(meta, dict) or meta.get("owner") != owner or meta.get("request_id") != request_id:
                return None
            if sequence is not None and meta.get("sequence") != sequence:
                return None
            updated = meta.get("updated_at")
            if type(updated) not in (int, float) or time.time() - updated > MAX_AGE_SECONDS:
                return None
            image_path = self._stored_image_path(request_id, surface_id, meta)
            if image_path is None:
                return None
            try:
                data = image_path.read_bytes()
            except OSError:
                return None
            if len(data) != meta.get("size") or hashlib.sha256(data).hexdigest() != meta.get("sha256"):
                return None
            public = {key: value for key, value in meta.items()
                      if key not in {"owner", "client_id", "sha256", "size", "image_file"}}
            return data, public

    def is_recent(self, request_id: str, owner: str, max_idle_seconds: float = 15.0) -> bool:
        return any(time.time() - float(item.get("updated_at") or 0) <= max_idle_seconds
                   for item in self.list(request_id, owner))
