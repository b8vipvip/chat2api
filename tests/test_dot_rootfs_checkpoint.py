from __future__ import annotations

import io
import os
from pathlib import Path

import pytest

from scripts import dot_rootfs_checkpoint as rootfs


OWNER = "a" * 64
TASK = "12345678-1234-1234-1234-123456789abc"
OTHER_OWNER = "b" * 64
BASE = "registry.example/chat2api-dot-desktop@sha256:" + "c" * 64
KEY = b"k" * 32


def private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700)
    path.chmod(0o700)
    return path


def decrypt_bytes(blob: bytes, *, owner: str = OWNER, task: str = TASK, base: str = BASE) -> bytes:
    output = io.BytesIO()
    rootfs.decrypt_stream(io.BytesIO(blob), output, KEY, owner, task, base)
    return output.getvalue()


def test_chunked_aead_round_trip_and_no_plaintext_leak():
    payload = (b"rootfs-system-change-" * 1500) + os.urandom(8193)
    encrypted = io.BytesIO()
    header = rootfs.encrypt_stream(
        io.BytesIO(payload), encrypted, KEY, OWNER, TASK, BASE, chunk_size=4096
    )
    blob = encrypted.getvalue()

    assert blob.startswith(rootfs.MAGIC)
    assert payload not in blob
    assert b"rootfs-system-change" not in blob
    assert header["image_tag"] == rootfs.image_tag(OWNER, TASK)
    assert decrypt_bytes(blob) == payload


@pytest.mark.parametrize(
    "owner,task,base",
    [
        (OTHER_OWNER, TASK, BASE),
        (OWNER, "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", BASE),
        (OWNER, TASK, "registry.example/other@sha256:" + "d" * 64),
    ],
)
def test_snapshot_is_bound_to_owner_task_and_base_image(owner, task, base):
    encrypted = io.BytesIO()
    rootfs.encrypt_stream(io.BytesIO(b"private rootfs"), encrypted, KEY, OWNER, TASK, BASE)
    with pytest.raises(rootfs.SnapshotCorrupt):
        decrypt_bytes(encrypted.getvalue(), owner=owner, task=task, base=base)


def test_snapshot_rejects_modified_chunk_and_truncation():
    encrypted = io.BytesIO()
    rootfs.encrypt_stream(io.BytesIO(b"system package state" * 400), encrypted, KEY, OWNER, TASK, BASE)
    blob = bytearray(encrypted.getvalue())
    header_size = int.from_bytes(blob[len(rootfs.MAGIC):len(rootfs.MAGIC) + 4], "big")
    first_ciphertext = len(rootfs.MAGIC) + 4 + header_size + 4
    blob[first_ciphertext + 3] ^= 0x40

    with pytest.raises(rootfs.SnapshotCorrupt, match="authentication"):
        decrypt_bytes(bytes(blob))
    with pytest.raises(rootfs.SnapshotCorrupt):
        decrypt_bytes(encrypted.getvalue()[:-1])


def test_snapshot_write_keeps_two_authenticated_generations_and_clear(tmp_path):
    directory = private_dir(tmp_path / "rootfs")
    target, backup = rootfs.snapshot_paths(directory, OWNER, TASK)
    first = b"first rootfs generation"
    second = b"second rootfs generation"

    rootfs.write_snapshot(directory, io.BytesIO(first), KEY, OWNER, TASK, BASE)
    rootfs.write_snapshot(directory, io.BytesIO(second), KEY, OWNER, TASK, BASE)

    assert rootfs.verify_snapshot(target, KEY, OWNER, TASK, BASE)["task"] == TASK
    assert rootfs.verify_snapshot(backup, KEY, OWNER, TASK, BASE)["task"] == TASK
    assert decrypt_bytes(target.read_bytes()) == second
    assert decrypt_bytes(backup.read_bytes()) == first
    assert rootfs.clear_snapshot(directory, OWNER, TASK) == 2
    assert not target.exists() and not backup.exists()


def test_snapshot_budget_failure_preserves_last_committed_generation(tmp_path):
    directory = private_dir(tmp_path / "rootfs")
    target, _ = rootfs.snapshot_paths(directory, OWNER, TASK)
    rootfs.write_snapshot(directory, io.BytesIO(b"committed"), KEY, OWNER, TASK, BASE)

    with pytest.raises(rootfs.SnapshotError, match="byte budget"):
        rootfs.write_snapshot(
            directory, io.BytesIO(b"too large"), KEY, OWNER, TASK, BASE, max_bytes=4
        )

    assert decrypt_bytes(target.read_bytes()) == b"committed"


def test_snapshot_write_and_delete_reject_symlink_targets(tmp_path):
    directory = private_dir(tmp_path / "rootfs")
    target, _ = rootfs.snapshot_paths(directory, OWNER, TASK)
    sentinel = tmp_path / "outside"
    sentinel.write_bytes(b"must remain untouched")
    target.symlink_to(sentinel)

    with pytest.raises(OSError):
        rootfs.write_snapshot(directory, io.BytesIO(b"replacement"), KEY, OWNER, TASK, BASE)
    with pytest.raises(rootfs.SnapshotError, match="Unsafe rootfs snapshot"):
        rootfs.clear_snapshot(directory, OWNER, TASK)
    assert sentinel.read_bytes() == b"must remain untouched"
    assert target.is_symlink()


def test_snapshot_clear_removes_only_exact_private_temp_names(tmp_path):
    directory = private_dir(tmp_path / "rootfs")
    target, _ = rootfs.snapshot_paths(directory, OWNER, TASK)
    rootfs.write_snapshot(directory, io.BytesIO(b"current"), KEY, OWNER, TASK, BASE)
    temp = directory / ("." + target.name + "." + "f" * 32 + ".tmp")
    temp.write_bytes(b"stale private temp")
    temp.chmod(0o600)
    unrelated = directory / "unrelated.tmp"
    unrelated.write_bytes(b"keep")
    unrelated.chmod(0o600)

    assert rootfs.clear_snapshot(directory, OWNER, TASK) == 2
    assert not target.exists() and not temp.exists()
    assert unrelated.read_bytes() == b"keep"


def test_restore_verifies_entire_archive_before_output_and_falls_back(tmp_path):
    directory = private_dir(tmp_path / "rootfs")
    target, backup = rootfs.snapshot_paths(directory, OWNER, TASK)
    rootfs.write_snapshot(directory, io.BytesIO(b"old complete archive"), KEY, OWNER, TASK, BASE)
    rootfs.write_snapshot(directory, io.BytesIO(b"new archive"), KEY, OWNER, TASK, BASE)
    damaged = bytearray(target.read_bytes())
    damaged[-1] ^= 1
    target.write_bytes(damaged)
    output = io.BytesIO()
    result = rootfs.restore_snapshot(directory, output, KEY, OWNER, TASK, BASE)
    assert result["recovered_from_backup"] is True
    assert output.getvalue() == b"old complete archive"
    backup.write_bytes(b"corrupt previous generation")
    output = io.BytesIO()
    with pytest.raises(rootfs.SnapshotCorrupt, match="No authenticated"):
        rootfs.restore_snapshot(directory, output, KEY, OWNER, TASK, BASE)
    assert output.getvalue() == b""


def test_failed_archive_producer_does_not_publish(tmp_path):
    directory = private_dir(tmp_path / "rootfs")
    target, backup = rootfs.snapshot_paths(directory, OWNER, TASK)
    rootfs.write_snapshot(directory, io.BytesIO(b"old"), KEY, OWNER, TASK, BASE)
    def failed():
        raise RuntimeError("docker save failed")
    with pytest.raises(RuntimeError, match="docker save failed"):
        rootfs.write_snapshot(directory, io.BytesIO(b"incomplete archive"), KEY,
                              OWNER, TASK, BASE, before_publish=failed)
    assert decrypt_bytes(target.read_bytes()) == b"old"
    assert not backup.exists()
    assert not list(directory.glob("*.tmp"))


def test_restore_does_not_fallback_after_destination_failure(tmp_path):
    directory = private_dir(tmp_path / "rootfs")
    rootfs.write_snapshot(directory, io.BytesIO(b"old"), KEY, OWNER, TASK, BASE)
    rootfs.write_snapshot(directory, io.BytesIO(b"new"), KEY, OWNER, TASK, BASE)
    class BrokenDestination:
        calls = 0
        def write(self, data):
            self.calls += 1
            raise OSError("import pipe failed")
    destination = BrokenDestination()
    with pytest.raises(OSError, match="import pipe failed"):
        rootfs.restore_snapshot(directory, destination, KEY, OWNER, TASK, BASE)
    assert destination.calls == 1


def test_unsafe_lock_rejects_storage_transaction(tmp_path):
    directory = private_dir(tmp_path / "rootfs")
    sentinel = tmp_path / "outside"
    sentinel.write_bytes(b"unchanged")
    (directory / ".rootfs-checkpoints.lock").symlink_to(sentinel)
    with pytest.raises(OSError):
        rootfs.write_snapshot(directory, io.BytesIO(b"archive"), KEY, OWNER, TASK, BASE)
    assert sentinel.read_bytes() == b"unchanged"


def test_restore_does_not_emit_unverified_bytes_if_snapshot_changes_between_passes(tmp_path, monkeypatch):
    directory = private_dir(tmp_path / "rootfs")
    target, _ = rootfs.snapshot_paths(directory, OWNER, TASK)
    rootfs.write_snapshot(directory, io.BytesIO(b"authenticated rootfs payload"), KEY, OWNER, TASK, BASE)
    original_memfd_create = os.memfd_create

    def mutate_before_second_authenticated_pass(name, flags=0):
        # This hook runs after the first full authentication and stable-stat
        # check, immediately before the second pass writes into private staging.
        with target.open("r+b") as stream:
            stream.seek(-1, os.SEEK_END)
            byte = stream.read(1)
            stream.seek(-1, os.SEEK_END)
            stream.write(bytes([byte[0] ^ 1]))
            stream.flush()
            os.fsync(stream.fileno())
        return original_memfd_create(name, flags)

    monkeypatch.setattr(rootfs.os, "memfd_create", mutate_before_second_authenticated_pass)
    output = io.BytesIO()
    with pytest.raises(rootfs.SnapshotCorrupt):
        rootfs.restore_snapshot(directory, output, KEY, OWNER, TASK, BASE)
    assert output.getvalue() == b""


def test_restore_when_python_omits_linux_seal_constants(tmp_path, monkeypatch):
    for field in ("F_SEAL_SEAL", "F_SEAL_SHRINK", "F_SEAL_GROW", "F_SEAL_WRITE",
                  "F_ADD_SEALS", "F_GET_SEALS"):
        monkeypatch.delattr(rootfs.fcntl, field, raising=False)
    monkeypatch.delattr(os, "MFD_ALLOW_SEALING", raising=False)
    monkeypatch.delattr(os, "MFD_CLOEXEC", raising=False)
    directory = private_dir(tmp_path / "rootfs")
    rootfs.write_snapshot(directory, io.BytesIO(b"archive"), KEY, OWNER, TASK, BASE)
    output = io.BytesIO()
    rootfs.restore_snapshot(directory, output, KEY, OWNER, TASK, BASE)
    assert output.getvalue() == b"archive"


@pytest.mark.parametrize("failure", ["denied", "incomplete"])
def test_kernel_seal_failure_never_releases_bytes(tmp_path, monkeypatch, failure):
    directory = private_dir(tmp_path / "rootfs")
    rootfs.write_snapshot(directory, io.BytesIO(b"old"), KEY, OWNER, TASK, BASE)
    rootfs.write_snapshot(directory, io.BytesIO(b"current"), KEY, OWNER, TASK, BASE)
    output = io.BytesIO()
    real = rootfs.fcntl.fcntl

    def check(fd, command, *args):
        if command == 1033 and failure == "denied":
            raise PermissionError("sealing denied")
        if command == 1034 and failure == "incomplete":
            return 7  # F_SEAL_WRITE was not confirmed.
        return real(fd, command, *args)

    monkeypatch.setattr(rootfs.fcntl, "fcntl", check)
    with pytest.raises(rootfs.SnapshotError, match="seal"):
        rootfs.restore_snapshot(directory, output, KEY, OWNER, TASK, BASE)
    assert output.getvalue() == b""
