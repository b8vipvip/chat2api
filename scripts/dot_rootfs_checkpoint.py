"""Task-bound encrypted full-rootfs snapshot stream primitives for Dot.

The runner owns Docker lifecycle and supplies docker save/load streams. This
module never invokes Docker and never writes plaintext archives to disk.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import struct
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Callable

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"DOTR1"
FORMAT_VERSION = 1
CHUNK_SIZE = 1024 * 1024
MAX_HEADER_BYTES = 8192
MAX_FOOTER_BYTES = 4096
MAX_ROOTFS_BYTES = 1024 * 1024 * 1024
IMAGE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9./:_-]*@sha256:[0-9a-f]{64}$")
OWNER_RE = re.compile(r"^[0-9a-f]{64}$")
TASK_RE = re.compile(r"^[0-9a-f-]{36}$")


class SnapshotError(ValueError):
    """A rootfs snapshot could not be safely written or restored."""


class SnapshotCorrupt(SnapshotError):
    """A rootfs snapshot failed format, integrity, or identity validation."""


def image_tag(owner: str, task: str) -> str:
    _identity(owner, task)
    return "chat2api-dot-rootfs:" + hashlib.sha256(
        (owner + ":" + task).encode("ascii")
    ).hexdigest()


def _identity(owner: str, task: str) -> None:
    if not isinstance(owner, str) or not OWNER_RE.fullmatch(owner):
        raise SnapshotError("Invalid rootfs snapshot owner")
    if not isinstance(task, str) or not TASK_RE.fullmatch(task):
        raise SnapshotError("Invalid rootfs snapshot task")


def _key(key: bytes) -> None:
    if not isinstance(key, bytes) or len(key) != 32:
        raise SnapshotError("Rootfs snapshot key must be 32 bytes")


def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _write_all(stream: BinaryIO, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if written is None or written <= 0:
            raise OSError("Short rootfs snapshot write")
        view = view[written:]


def _read_exact(stream: BinaryIO, length: int) -> bytes:
    if length < 0:
        raise SnapshotCorrupt("Invalid rootfs snapshot length")
    chunks = bytearray()
    while len(chunks) < length:
        part = stream.read(length - len(chunks))
        if not part:
            raise SnapshotCorrupt("Truncated rootfs snapshot")
        chunks.extend(part)
    return bytes(chunks)


def _aad(header: bytes, index: int) -> bytes:
    return MAGIC + header + b"\\x00chunk:" + index.to_bytes(4, "big")


def _nonce(prefix: bytes, index: int) -> bytes:
    if len(prefix) != 8 or not 0 <= index < 2**32:
        raise SnapshotError("Rootfs snapshot nonce limit exceeded")
    return prefix + index.to_bytes(4, "big")


def _validate_header(header: object, owner: str, task: str, base_image: str) -> tuple[bytes, str, int]:
    if not isinstance(header, dict) or set(header) != {
        "version", "owner", "task", "base_image", "image_tag",
        "nonce_prefix", "chunk_size", "created_at",
    }:
        raise SnapshotCorrupt("Invalid rootfs snapshot header")
    if (header.get("version") != FORMAT_VERSION or header.get("owner") != owner
            or header.get("task") != task or header.get("base_image") != base_image
            or not IMAGE_RE.fullmatch(str(header.get("base_image", "")))
            or header.get("image_tag") != image_tag(owner, task)):
        raise SnapshotCorrupt("Rootfs snapshot identity or base image mismatch")
    prefix_text = header.get("nonce_prefix")
    chunk_size = header.get("chunk_size")
    created_at = header.get("created_at")
    if (not isinstance(prefix_text, str) or not re.fullmatch(r"[0-9a-f]{16}", prefix_text)
            or type(chunk_size) is not int or not 4096 <= chunk_size <= CHUNK_SIZE
            or type(created_at) is not int or created_at <= 0):
        raise SnapshotCorrupt("Invalid rootfs snapshot parameters")
    return bytes.fromhex(prefix_text), header["image_tag"], chunk_size


def encrypt_stream(
    source: BinaryIO,
    destination: BinaryIO,
    key: bytes,
    owner: str,
    task: str,
    base_image: str,
    *,
    chunk_size: int = CHUNK_SIZE,
    max_bytes: int = MAX_ROOTFS_BYTES,
    created_at: int | None = None,
) -> dict:
    """Encrypt a docker-save stream with independent authenticated chunks."""
    _identity(owner, task)
    _key(key)
    if not isinstance(base_image, str) or not IMAGE_RE.fullmatch(base_image):
        raise SnapshotError("A digest-pinned base image is required")
    if type(chunk_size) is not int or not 4096 <= chunk_size <= CHUNK_SIZE:
        raise SnapshotError("Invalid rootfs snapshot chunk size")
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_ROOTFS_BYTES:
        raise SnapshotError("Invalid rootfs snapshot byte budget")
    prefix = secrets.token_bytes(8)
    header = {
        "version": FORMAT_VERSION,
        "owner": owner,
        "task": task,
        "base_image": base_image,
        "image_tag": image_tag(owner, task),
        "nonce_prefix": prefix.hex(),
        "chunk_size": chunk_size,
        "created_at": int(time.time()) if created_at is None else int(created_at),
    }
    if header["created_at"] <= 0:
        raise SnapshotError("Invalid rootfs snapshot timestamp")
    encoded_header = _canonical(header)
    if len(encoded_header) > MAX_HEADER_BYTES:
        raise SnapshotError("Rootfs snapshot header exceeds limit")
    _write_all(destination, MAGIC + struct.pack(">I", len(encoded_header)) + encoded_header)

    cipher = AESGCM(key)
    digest = hashlib.sha256()
    total = 0
    count = 0
    while True:
        chunk = source.read(chunk_size)
        if not chunk:
            break
        if not isinstance(chunk, bytes):
            raise SnapshotError("Rootfs snapshot source must be binary")
        total += len(chunk)
        if total > max_bytes:
            raise SnapshotError("Rootfs snapshot exceeds byte budget")
        digest.update(chunk)
        encrypted = cipher.encrypt(_nonce(prefix, count), chunk, _aad(encoded_header, count))
        _write_all(destination, struct.pack(">I", len(encrypted)))
        _write_all(destination, encrypted)
        count += 1
        if count >= 2**32:
            raise SnapshotError("Rootfs snapshot has too many chunks")

    footer = _canonical({"chunks": count, "bytes": total, "sha256": digest.hexdigest()})
    footer_aad = MAGIC + encoded_header + b"\\x00footer"
    encrypted_footer = cipher.encrypt(_nonce(prefix, count), footer, footer_aad)
    _write_all(destination, struct.pack(">I", 0))
    _write_all(destination, struct.pack(">I", len(encrypted_footer)))
    _write_all(destination, encrypted_footer)
    return header


def decrypt_stream(
    source: BinaryIO,
    destination: BinaryIO,
    key: bytes,
    owner: str,
    task: str,
    base_image: str,
    *,
    max_bytes: int = MAX_ROOTFS_BYTES,
) -> dict:
    """Authenticate and decrypt a snapshot stream; callers must discard output on error."""
    _identity(owner, task)
    _key(key)
    if not isinstance(base_image, str) or not IMAGE_RE.fullmatch(base_image):
        raise SnapshotError("A digest-pinned base image is required")
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_ROOTFS_BYTES:
        raise SnapshotError("Invalid rootfs snapshot byte budget")
    if _read_exact(source, len(MAGIC)) != MAGIC:
        raise SnapshotCorrupt("Unknown rootfs snapshot format")
    header_size = struct.unpack(">I", _read_exact(source, 4))[0]
    if not 1 <= header_size <= MAX_HEADER_BYTES:
        raise SnapshotCorrupt("Invalid rootfs snapshot header length")
    encoded_header = _read_exact(source, header_size)
    try:
        header = json.loads(encoded_header.decode("ascii"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SnapshotCorrupt("Invalid rootfs snapshot header JSON") from exc
    if not isinstance(header, dict) or _canonical(header) != encoded_header:
        raise SnapshotCorrupt("Non-canonical rootfs snapshot header")
    prefix, _, chunk_size = _validate_header(header, owner, task, base_image)

    cipher = AESGCM(key)
    digest = hashlib.sha256()
    total = 0
    count = 0
    while True:
        record_size = struct.unpack(">I", _read_exact(source, 4))[0]
        if record_size == 0:
            break
        if not 16 <= record_size <= chunk_size + 16:
            raise SnapshotCorrupt("Invalid rootfs snapshot chunk length")
        encrypted = _read_exact(source, record_size)
        try:
            plain = cipher.decrypt(_nonce(prefix, count), encrypted, _aad(encoded_header, count))
        except InvalidTag as exc:
            raise SnapshotCorrupt("Rootfs snapshot chunk authentication failed") from exc
        if not plain or len(plain) > chunk_size:
            raise SnapshotCorrupt("Invalid rootfs snapshot plaintext chunk")
        total += len(plain)
        if total > max_bytes:
            raise SnapshotCorrupt("Rootfs snapshot exceeds restore budget")
        digest.update(plain)
        _write_all(destination, plain)
        count += 1
        if count >= 2**32:
            raise SnapshotCorrupt("Rootfs snapshot has too many chunks")

    footer_size = struct.unpack(">I", _read_exact(source, 4))[0]
    if not 16 <= footer_size <= MAX_FOOTER_BYTES:
        raise SnapshotCorrupt("Invalid rootfs snapshot footer length")
    encrypted_footer = _read_exact(source, footer_size)
    try:
        footer = json.loads(cipher.decrypt(
            _nonce(prefix, count), encrypted_footer, MAGIC + encoded_header + b"\\x00footer"
        ).decode("ascii"))
    except (InvalidTag, UnicodeDecodeError, ValueError) as exc:
        raise SnapshotCorrupt("Rootfs snapshot footer authentication failed") from exc
    if (not isinstance(footer, dict) or set(footer) != {"chunks", "bytes", "sha256"}
            or footer.get("chunks") != count or footer.get("bytes") != total
            or footer.get("sha256") != digest.hexdigest()):
        raise SnapshotCorrupt("Rootfs snapshot footer does not match its payload")
    if source.read(1):
        raise SnapshotCorrupt("Unexpected trailing rootfs snapshot data")
    return header


def snapshot_paths(directory: str | Path, owner: str, task: str) -> tuple[Path, Path]:
    _identity(owner, task)
    root = Path(directory)
    if not root.is_absolute():
        raise SnapshotError("Rootfs snapshot directory must be absolute")
    name = f"rootfs-{owner}-{task}.bin"
    return root / name, root / (name + ".prev")


def _private_directory(directory: Path) -> None:
    try:
        info = os.lstat(directory)
    except OSError as exc:
        raise SnapshotError("Rootfs snapshot directory is unavailable") from exc
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077):
        raise SnapshotError("Unsafe rootfs snapshot directory")


def _open_private_file(path: Path, *, write: bool = False, max_size: int = MAX_ROOTFS_BYTES + 1024 * 1024) -> int:
    flags = os.O_NOFOLLOW | os.O_NONBLOCK
    flags |= (os.O_WRONLY | os.O_CREAT | os.O_EXCL) if write else os.O_RDONLY
    fd = os.open(path, flags, 0o600)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_nlink != 1
            or (not write and info.st_size > max_size)):
        os.close(fd)
        raise SnapshotError("Unsafe rootfs snapshot file")
    return fd


class _NullWriter:
    def write(self, data: bytes) -> int:
        return len(data)


def verify_snapshot(path: str | Path, key: bytes, owner: str, task: str, base_image: str) -> dict:
    path = Path(path)
    fd = _open_private_file(path)
    try:
        with os.fdopen(fd, "rb", closefd=False) as source:
            return decrypt_stream(source, _NullWriter(), key, owner, task, base_image)
    finally:
        os.close(fd)


@contextmanager
def _storage_lock(directory: Path):
    """Serialize cooperating writers, restores and deletes across runner processes."""
    _private_directory(directory)
    fd = os.open(directory / ".rootfs-checkpoints.lock",
                 os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise SnapshotError("Unsafe rootfs transaction lock")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _seal_restore_staging(fd: int) -> None:
    """Require a read-only, fixed-size archive before Docker can see any bytes."""
    if sys.platform != "linux":
        raise SnapshotError("Linux file sealing is required for rootfs restoration")
    # Some standalone CPython builds expose memfd_create but omit the seal
    # constants. Linux UAPI (linux/fcntl.h) defines these values independently
    # of the Python build. Always require the kernel to confirm every seal.
    seals = (getattr(fcntl, "F_SEAL_SEAL", 0x01) | getattr(fcntl, "F_SEAL_SHRINK", 0x02)
             | getattr(fcntl, "F_SEAL_GROW", 0x04) | getattr(fcntl, "F_SEAL_WRITE", 0x08))
    try:
        fcntl.fcntl(fd, getattr(fcntl, "F_ADD_SEALS", 1033), seals)
        applied = fcntl.fcntl(fd, getattr(fcntl, "F_GET_SEALS", 1034))
    except OSError as exc:
        raise SnapshotError("Cannot seal rootfs restore staging") from exc
    if (applied & seals) != seals:
        raise SnapshotError("Incomplete rootfs restore seals")


def restore_snapshot(
    directory: str | Path, destination: BinaryIO, key: bytes,
    owner: str, task: str, base_image: str,
    *, max_bytes: int = MAX_ROOTFS_BYTES,
) -> dict:
    """Verify the whole archive before emitting bytes; fall back to an intact prior generation.

    The caller must still discard a failed import and verify the loaded image identity
    before allowing execution. Never fall back after output has started.
    """
    target, backup = snapshot_paths(directory, owner, task)
    with _storage_lock(target.parent):
        for path in (target, backup):
            try:
                fd = _open_private_file(path)
            except FileNotFoundError:
                continue
            try:
                with os.fdopen(fd, "rb", closefd=False) as source:
                    before = os.fstat(fd)
                    try:
                        header = decrypt_stream(source, _NullWriter(), key, owner, task,
                                                base_image, max_bytes=max_bytes)
                    except SnapshotCorrupt:
                        continue
                    after = os.fstat(fd)
                    if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                            after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                        raise SnapshotError("Rootfs snapshot changed during verification")
                    # Decrypt the second pass into an anonymous memory-backed file.
                    # Only after a second complete authentication and stable-source check
                    # do we emit bytes to the Docker import pipe.
                    memfd_create = getattr(os, "memfd_create", None)
                    if memfd_create is None or sys.platform != "linux":
                        raise SnapshotError("Anonymous memory-backed restore staging is required")
                    staging_fd = memfd_create(
                        "dot-rootfs-restore",
                        getattr(os, "MFD_CLOEXEC", 0x01) | getattr(os, "MFD_ALLOW_SEALING", 0x02),
                    )
                    try:
                        with os.fdopen(staging_fd, "wb", closefd=False) as staging:
                            source.seek(0)
                            decrypt_stream(source, staging, key, owner, task, base_image,
                                           max_bytes=max_bytes)
                            staging.flush()
                        final = os.fstat(fd)
                        if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                                final.st_size, final.st_mtime_ns, final.st_ctime_ns):
                            raise SnapshotError("Rootfs snapshot changed during restoration")
                        _seal_restore_staging(staging_fd)
                        os.lseek(staging_fd, 0, os.SEEK_SET)
                        while True:
                            block = os.read(staging_fd, 1024 * 1024)
                            if not block:
                                break
                            _write_all(destination, block)
                    finally:
                        os.close(staging_fd)
                    return {**header, "recovered_from_backup": path == backup}
            finally:
                os.close(fd)
        raise SnapshotCorrupt("No authenticated rootfs snapshot generation")


def write_snapshot(
    directory: str | Path, source: BinaryIO, key: bytes, owner: str, task: str,
    base_image: str, *, max_bytes: int = MAX_ROOTFS_BYTES,
    before_publish: Callable[[], None] | None = None,
) -> dict:
    target, _ = snapshot_paths(directory, owner, task)
    with _storage_lock(target.parent):
        return _write_snapshot_unlocked(directory, source, key, owner, task, base_image,
                                        max_bytes=max_bytes, before_publish=before_publish)


def _write_snapshot_unlocked(
    directory: str | Path,
    source: BinaryIO,
    key: bytes,
    owner: str,
    task: str,
    base_image: str,
    *,
    max_bytes: int = MAX_ROOTFS_BYTES,
    before_publish: Callable[[], None] | None = None,
) -> dict:
    """Atomically publish a verified snapshot while retaining one valid prior generation."""
    target, backup = snapshot_paths(directory, owner, task)
    _private_directory(target.parent)
    temp = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    fd = _open_private_file(temp, write=True, max_size=max_bytes + MAX_HEADER_BYTES + 1024 * 1024)
    try:
        with os.fdopen(fd, "wb", closefd=False) as destination:
            header = encrypt_stream(source, destination, key, owner, task, base_image, max_bytes=max_bytes)
            destination.flush()
            os.fsync(destination.fileno())
        verify_snapshot(temp, key, owner, task, base_image)
        # A producer may return partial bytes and exit unsuccessfully. Do not rotate
        # a committed generation until the caller has checked producer completion.
        if before_publish is not None:
            before_publish()

        backup_info = None
        if backup.exists() or backup.is_symlink():
            backup_info = os.lstat(backup)
            if (not stat.S_ISREG(backup_info.st_mode) or backup_info.st_uid != os.getuid()
                    or backup_info.st_mode & 0o077 or backup_info.st_nlink != 1
                    or backup_info.st_size > MAX_ROOTFS_BYTES + 1024 * 1024):
                raise SnapshotError("Unsafe previous rootfs snapshot")
            try:
                verify_snapshot(backup, key, owner, task, base_image)
            except SnapshotCorrupt:
                # Do not destroy any generation before a successful publication.
                pass

        if target.exists() or target.is_symlink():
            try:
                verify_snapshot(target, key, owner, task, base_image)
            except SnapshotCorrupt:
                # Keep a valid previous generation; replace only the corrupt head.
                pass
            else:
                # Replace in one atomic operation; do not unlink the backup first.
                os.replace(target, backup)
        os.replace(temp, target)
        dir_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        return header
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def clear_snapshot(directory: str | Path, owner: str, task: str) -> int:
    target, _ = snapshot_paths(directory, owner, task)
    with _storage_lock(target.parent):
        return _clear_snapshot_unlocked(directory, owner, task)


def _clear_snapshot_unlocked(directory: str | Path, owner: str, task: str) -> int:
    """Delete only this task's private snapshot generations and exact temp names."""
    target, backup = snapshot_paths(directory, owner, task)
    _private_directory(target.parent)
    temp_prefix = "." + target.name + "."
    candidates = []
    for path in (target, backup):
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1
                or info.st_size > MAX_ROOTFS_BYTES + 1024 * 1024):
            raise SnapshotError("Unsafe rootfs snapshot file")
        candidates.append(path)
    for name in os.listdir(target.parent):
        if (not name.startswith(temp_prefix) or not name.endswith(".tmp")
                or not re.fullmatch(r"[0-9a-f]{32}", name[len(temp_prefix):-4])):
            continue
        path = target.parent / name
        info = os.lstat(path)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1
                or info.st_size > MAX_ROOTFS_BYTES + 1024 * 1024):
            raise SnapshotError("Unsafe rootfs snapshot temporary file")
        candidates.append(path)
    for path in candidates:
        os.unlink(path)
    if candidates:
        dir_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    return len(candidates)
