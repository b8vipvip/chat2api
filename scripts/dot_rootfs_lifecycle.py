"""Task-bound Docker commit/save/load lifecycle for encrypted Dot rootfs snapshots."""
from __future__ import annotations

import json
import os
import re
import selectors
import subprocess
import time
from pathlib import Path

# Keep package imports within the package even when a collector or another
# script has put this directory on sys.path ahead of the repository root.
# Direct command-line/script imports still use the sibling top-level module.
if __package__:
    from . import dot_rootfs_checkpoint as checkpoint
else:
    import dot_rootfs_checkpoint as checkpoint


OWNER_RE = re.compile(r"^[0-9a-f]{64}$")
TASK_RE = re.compile(r"^[0-9a-f-]{36}$")
CONTAINER_RE = re.compile(r"^dot-[0-9a-f]{32}$")
CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{64}$")
ROOTFS_RUNTIME = "runsc-dot-rootfs"
IMAGE_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
DESKTOP_LABEL = "chat2api.dot.desktop"
OWNER_LABEL = "chat2api.dot.owner"
TASK_LABEL = "chat2api.dot.task"
BASE_LABEL = "chat2api.dot.base_image"
ROOTFS_LABEL = "chat2api.dot.rootfs"
ROOTFS_READY_LABEL = "chat2api.dot.rootfs-ready"
_ARCHIVE_TIMEOUT_SECONDS = 180


class RootfsLifecycleError(RuntimeError):
    """Docker failed to commit, export, import, or verify a task rootfs."""


class _ArchivePipe:
    """Deadline-bound Linux pipe I/O, without buffered blocking reads/writes."""

    def __init__(self, stream, deadline: float, operation: str):
        self.fd = stream.fileno()
        self.deadline = deadline
        self.operation = operation
        os.set_blocking(self.fd, False)

    def _ready(self, events: int) -> None:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise RootfsLifecycleError("Docker " + self.operation + " archive timed out")
        with selectors.DefaultSelector() as selector:
            selector.register(self.fd, events)
            if not selector.select(remaining):
                raise RootfsLifecycleError("Docker " + self.operation + " archive timed out")

    def read(self, size: int) -> bytes:
        # Fill chunks where possible: short pipe reads must not amplify the
        # encrypted framing overhead or defeat the snapshot's byte budget.
        data = bytearray()
        while len(data) < size:
            self._ready(selectors.EVENT_READ)
            try:
                block = os.read(self.fd, size - len(data))
            except BlockingIOError:
                continue
            if not block:
                break
            data.extend(block)
        return bytes(data)

    def write(self, data) -> int:
        while True:
            self._ready(selectors.EVENT_WRITE)
            try:
                return os.write(self.fd, data)
            except BlockingIOError:
                continue


def _wait_archive(process, deadline: float, operation: str) -> int:
    try:
        return process.wait(timeout=max(0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired as exc:
        raise RootfsLifecycleError("Docker " + operation + " archive timed out") from exc


def _identity(owner: str, task: str, base_image: str) -> None:
    if not isinstance(owner, str) or not OWNER_RE.fullmatch(owner):
        raise RootfsLifecycleError("Invalid rootfs owner identity")
    if not isinstance(task, str) or not TASK_RE.fullmatch(task):
        raise RootfsLifecycleError("Invalid rootfs task identity")
    if not isinstance(base_image, str):
        raise RootfsLifecycleError("Invalid rootfs base image")
    checkpoint.snapshot_paths(Path("/tmp"), owner, task)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./:_-]*@sha256:[0-9a-f]{64}", base_image):
        raise RootfsLifecycleError("Rootfs base image must be pinned by digest")


def _run_text(argv: list[str], *, timeout: int = 30) -> str:
    try:
        result = subprocess.run(
            argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RootfsLifecycleError("Docker command could not complete") from exc
    if result.returncode != 0:
        raise RootfsLifecycleError("Docker command failed: " + argv[1])
    return result.stdout.decode("utf-8", "replace")


def _docker_json(argv: list[str], *, timeout: int = 30):
    try:
        result = subprocess.run(
            argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RootfsLifecycleError("Docker inspection could not complete") from exc
    if result.returncode != 0:
        raise RootfsLifecycleError("Docker inspection failed")
    try:
        return json.loads(result.stdout)
    except (TypeError, ValueError) as exc:
        raise RootfsLifecycleError("Docker inspection returned invalid JSON") from exc


def inspect_desktop_container(name: str):
    if not isinstance(name, str) or not CONTAINER_RE.fullmatch(name):
        raise RootfsLifecycleError("Unexpected desktop container name")
    rows = _docker_json(["docker", "inspect", "--type", "container", name])
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise RootfsLifecycleError("Desktop container identity is ambiguous")
    row = rows[0]
    if str(row.get("Name", "")).lstrip("/") != name:
        raise RootfsLifecycleError("Desktop container name changed during inspection")
    config = row.get("Config") if isinstance(row.get("Config"), dict) else {}
    labels = config.get("Labels") if isinstance(config.get("Labels"), dict) else {}
    if labels.get(DESKTOP_LABEL) != "1":
        return None
    owner, task, base_image = labels.get(OWNER_LABEL), labels.get(TASK_LABEL), labels.get(BASE_LABEL)
    _identity(owner, task, base_image)
    container_id = row.get("Id")
    host = row.get("HostConfig")
    runtime = host.get("Runtime") if isinstance(host, dict) else None
    if (not isinstance(container_id, str) or not CONTAINER_ID_RE.fullmatch(container_id)
            or not isinstance(runtime, str) or not runtime):
        raise RootfsLifecycleError("Desktop container ID/runtime is unverifiable")
    return {
        "name": name,
        "container_id": container_id,
        "runtime": runtime,
        "owner": owner,
        "task": task,
        "base_image": base_image,
        "running": bool((row.get("State") or {}).get("Running")),
        "image_id": row.get("Image", ""),
    }


def _inspect_image(image_ref: str):
    rows = _docker_json(["docker", "image", "inspect", image_ref])
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise RootfsLifecycleError("Rootfs image identity is ambiguous")
    return rows[0]


def _inspect_image_for_cleanup(image_ref: str):
    """Return None only for an explicit missing-tag response; propagate Docker failures."""
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", image_ref],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RootfsLifecycleError("Docker image inspection could not complete") from exc
    if result.returncode != 0:
        detail = result.stderr or result.stdout or b""
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", "replace")
        if re.search(r"no such image", str(detail), re.IGNORECASE):
            return None
        raise RootfsLifecycleError("Docker image inspection failed")
    try:
        rows = json.loads(result.stdout)
    except (TypeError, ValueError) as exc:
        raise RootfsLifecycleError("Docker image inspection returned invalid JSON") from exc
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise RootfsLifecycleError("Rootfs image identity is ambiguous")
    return rows[0]


def image_supports_rootfs(image_ref: str) -> bool:
    try:
        row = _inspect_image(image_ref)
    except RootfsLifecycleError:
        return False
    config = row.get("Config") if isinstance(row.get("Config"), dict) else {}
    labels = config.get("Labels") if isinstance(config.get("Labels"), dict) else {}
    return labels.get(ROOTFS_READY_LABEL) == "1"


def _verify_image(image_ref: str, owner: str, task: str, base_image: str):
    row = _inspect_image(image_ref)
    config = row.get("Config") if isinstance(row.get("Config"), dict) else {}
    labels = config.get("Labels") if isinstance(config.get("Labels"), dict) else {}
    expected = {
        ROOTFS_LABEL: "1",
        ROOTFS_READY_LABEL: "1",
        OWNER_LABEL: owner,
        TASK_LABEL: task,
        BASE_LABEL: base_image,
    }
    if any(labels.get(key) != value for key, value in expected.items()):
        raise RootfsLifecycleError("Loaded rootfs image failed owner/task/base-image verification")
    image_id = row.get("Id")
    if not isinstance(image_id, str) or not IMAGE_ID_RE.fullmatch(image_id):
        raise RootfsLifecycleError("Loaded rootfs image has an invalid image ID")
    return row


def verify_restored_image_id(image_id: str, owner: str, task: str, base_image: str) -> str:
    """Reverify the exact immutable restored image ID before container launch."""
    _identity(owner, task, base_image)
    if not isinstance(image_id, str) or not IMAGE_ID_RE.fullmatch(image_id):
        raise RootfsLifecycleError("Restored rootfs image must have an immutable image ID")
    row = _verify_image(image_id, owner, task, base_image)
    if row["Id"] != image_id:
        raise RootfsLifecycleError("Restored rootfs image ID changed during verification")
    return image_id


def snapshot_exists(directory: str | os.PathLike, owner: str, task: str) -> bool:
    target, backup = checkpoint.snapshot_paths(Path(directory), owner, task)
    return os.path.lexists(target) or os.path.lexists(backup)


def list_desktop_containers() -> list[str]:
    output = _run_text([
        "docker", "ps", "-a", "--filter", "label=" + DESKTOP_LABEL + "=1",
        "--format", "{{.Names}}",
    ], timeout=30)
    names = [line.strip() for line in output.splitlines() if line.strip()]
    if any(not CONTAINER_RE.fullmatch(name) for name in names):
        raise RootfsLifecycleError("Unexpected labeled desktop container name")
    return names


def list_owned_task_container_ids(owner: str, task: str) -> list[str]:
    """Only exact Dot task labels; immutable full IDs, never a name glob."""
    checkpoint.image_tag(owner, task)  # exact owner/task validation
    output = _run_text([
        "docker", "ps", "-a", "--no-trunc",
        "--filter", "label=" + DESKTOP_LABEL + "=1",
        "--filter", "label=chat2api.dot.ephemeral=1",
        "--filter", "label=" + OWNER_LABEL + "=" + owner,
        "--filter", "label=" + TASK_LABEL + "=" + task,
        "--format", "{{.ID}}",
    ], timeout=30)
    identities = [line.strip() for line in output.splitlines() if line.strip()]
    if (any(not CONTAINER_ID_RE.fullmatch(value) for value in identities)
            or len(identities) != len(set(identities))):
        raise RootfsLifecycleError("Unexpected exact-task container IDs")
    return identities


def inspect_owned_task_container_id(identity: str, owner: str, task: str):
    checkpoint.image_tag(owner, task)
    if not isinstance(identity, str) or not CONTAINER_ID_RE.fullmatch(identity):
        raise RootfsLifecycleError("Invalid exact task container ID")
    rows = _docker_json(["docker", "inspect", "--type", "container", identity])
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise RootfsLifecycleError("Task container identity is ambiguous")
    row = rows[0]
    name = row.get("Name")
    config = row.get("Config")
    labels = config.get("Labels") if isinstance(config, dict) else None
    host = row.get("HostConfig")
    runtime = host.get("Runtime") if isinstance(host, dict) else None
    base = labels.get(BASE_LABEL) if isinstance(labels, dict) else None
    if (row.get("Id") != identity or not isinstance(name, str)
            or not name.startswith("/") or not CONTAINER_RE.fullmatch(name[1:])
            or not isinstance(labels, dict) or labels.get(DESKTOP_LABEL) != "1"
            or labels.get("chat2api.dot.ephemeral") != "1"
            or labels.get(OWNER_LABEL) != owner or labels.get(TASK_LABEL) != task
            or runtime not in {"runsc", ROOTFS_RUNTIME}):
        raise RootfsLifecycleError("Refusing removal of unverifiable task container")
    _identity(owner, task, base)
    return {"name": name[1:], "container_id": identity, "runtime": runtime,
            "owner": owner, "task": task, "base_image": base}


def remove_owned_task_container_id(identity: str, owner: str, task: str,
                                   *, expected_name=None, expected_base=None):
    # Reinspect immediately before deletion, never re-resolve a mutable name.
    info = inspect_owned_task_container_id(identity, owner, task)
    if ((expected_name is not None and info["name"] != expected_name)
            or (expected_base is not None and info["base_image"] != expected_base)):
        raise RootfsLifecycleError("Exact startup container identity changed")
    subprocess.run(["docker", "rm", "-f", identity], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=30, check=False)
    remaining = _run_text([
        "docker", "ps", "-a", "--no-trunc", "--filter", "id=" + identity,
        "--format", "{{.ID}}",
    ], timeout=30).strip()
    if remaining:
        raise RootfsLifecycleError("Exact task container removal could not be verified")
    return info


def remove_owned_task_containers(owner: str, task: str):
    """Remove only authenticated exact task containers, and verify final absence."""
    removed = []
    for identity in list_owned_task_container_ids(owner, task):
        removed.append(remove_owned_task_container_id(identity, owner, task))
    if list_owned_task_container_ids(owner, task):
        raise RootfsLifecycleError("Task desktop containers remain")
    return removed


def save_container_rootfs(
    container_name: str,
    directory: str | os.PathLike,
    key: bytes,
    owner: str,
    task: str,
    base_image: str,
    *,
    expected_container_id: str | None = None,
    expected_runtime: str | None = None,
):
    _identity(owner, task, base_image)
    if (expected_container_id is None) != (expected_runtime is None):
        raise RootfsLifecycleError("Exact container ID and runtime must be provided together")
    if expected_container_id is not None and (
            not isinstance(expected_container_id, str)
            or not CONTAINER_ID_RE.fullmatch(expected_container_id)
            or expected_runtime != ROOTFS_RUNTIME):
        raise RootfsLifecycleError("Invalid expected task container runtime identity")
    info = inspect_desktop_container(container_name)
    if info is None:
        raise RootfsLifecycleError("Container is not an authenticated Dot desktop")
    if info["owner"] != owner or info["task"] != task or info["base_image"] != base_image:
        raise RootfsLifecycleError("Desktop container owner/task/base-image mismatch")
    container_id = info.get("container_id")
    runtime = info.get("runtime")
    if not isinstance(container_id, str) or not CONTAINER_ID_RE.fullmatch(container_id):
        raise RootfsLifecycleError("Desktop container ID is unverifiable")
    if (expected_container_id is not None
            and (container_id != expected_container_id or runtime != expected_runtime)):
        raise RootfsLifecycleError("Desktop container ID/runtime changed before commit")
    # Production runner always passes its independently verified exact ID and
    # alias. A direct generic lifecycle diagnostic may test old runtime modes,
    # but never commit a dedicated-runtime container without the expected ID.
    if runtime == ROOTFS_RUNTIME and expected_container_id is None:
        raise RootfsLifecycleError("Dedicated rootfs commit requires exact verified ID")
    if runtime not in {"runsc", ROOTFS_RUNTIME}:
        raise RootfsLifecycleError("Desktop container is not a recognized gVisor runtime")
    tag = checkpoint.image_tag(owner, task)
    commit_args = [
        "docker", "commit", "--pause=true",
        "--change", "LABEL " + ROOTFS_LABEL + "=1",
        "--change", "LABEL " + ROOTFS_READY_LABEL + "=1",
        "--change", "LABEL " + OWNER_LABEL + "=" + owner,
        "--change", "LABEL " + TASK_LABEL + "=" + task,
        "--change", "LABEL " + BASE_LABEL + "=" + base_image,
        container_id, tag,
    ]
    committed_id = _run_text(commit_args, timeout=180).strip()
    if not IMAGE_ID_RE.fullmatch(committed_id):
        raise RootfsLifecycleError("Docker commit did not return a valid image ID")
    image = _verify_image(tag, owner, task, base_image)
    if image.get("Id") != committed_id:
        raise RootfsLifecycleError("Docker commit image changed before export")

    process = None
    try:
        deadline = time.monotonic() + _ARCHIVE_TIMEOUT_SECONDS
        process = subprocess.Popen(
            ["docker", "save", tag],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        if process.stdout is None:
            raise RootfsLifecycleError("Docker save did not expose an archive stream")

        def producer_complete():
            code = _wait_archive(process, deadline, "save")
            if code != 0:
                raise RootfsLifecycleError("Docker save archive failed")

        header = checkpoint.write_snapshot(
            Path(directory), _ArchivePipe(process.stdout, deadline, "save"),
            key, owner, task, base_image,
            before_publish=producer_complete,
        )
        if header.get("image_tag") != tag:
            raise RootfsLifecycleError("Rootfs snapshot image tag changed")
        return header
    except BaseException:
        if process is not None and process.poll() is None:
            process.kill()
            try:
                process.wait(timeout=5)
            except Exception:
                pass
        raise
    finally:
        if process is not None and process.stdout is not None:
            process.stdout.close()


def restore_image(
    directory: str | os.PathLike,
    key: bytes,
    owner: str,
    task: str,
    base_image: str,
):
    _identity(owner, task, base_image)
    if not snapshot_exists(directory, owner, task):
        return None
    tag = checkpoint.image_tag(owner, task)
    process = None
    try:
        deadline = time.monotonic() + _ARCHIVE_TIMEOUT_SECONDS
        process = subprocess.Popen(
            ["docker", "load"],
            stdin=subprocess.PIPE,
            # Output is not acceptance evidence; a pipe can fill while
            # docker is still consuming the archive, deadlocking both sides.
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        if process.stdin is None:
            raise RootfsLifecycleError("Docker load did not expose an archive input pipe")
        header = checkpoint.restore_snapshot(
            Path(directory), _ArchivePipe(process.stdin, deadline, "load"),
            key, owner, task, base_image,
        )
        process.stdin.close()
        code = _wait_archive(process, deadline, "load")
        if code != 0:
            raise RootfsLifecycleError("Docker load rejected the authenticated archive")
        if header.get("image_tag") != tag:
            raise RootfsLifecycleError("Restored rootfs image tag changed")
        # Resolve the authenticated archive's task tag only once. Launch the
        # verified immutable image ID, never a mutable Docker tag.
        return _verify_image(tag, owner, task, base_image)["Id"]
    except BaseException:
        if process is not None and process.poll() is None:
            process.kill()
            try:
                process.wait(timeout=5)
            except Exception:
                pass
        raise
    finally:
        if process is not None:
            for stream in (process.stdin, process.stdout):
                if stream is not None and not stream.closed:
                    stream.close()


def remove_owned_image(owner: str, task: str) -> bool:
    if not isinstance(owner, str) or not OWNER_RE.fullmatch(owner):
        raise RootfsLifecycleError("Invalid rootfs owner identity")
    if not isinstance(task, str) or not TASK_RE.fullmatch(task):
        raise RootfsLifecycleError("Invalid rootfs task identity")
    tag = checkpoint.image_tag(owner, task)
    row = _inspect_image_for_cleanup(tag)
    if row is None:
        return False
    config = row.get("Config") if isinstance(row.get("Config"), dict) else {}
    labels = config.get("Labels") if isinstance(config.get("Labels"), dict) else {}
    if labels.get(ROOTFS_LABEL) != "1" or labels.get(OWNER_LABEL) != owner or labels.get(TASK_LABEL) != task:
        raise RootfsLifecycleError("Refusing to remove an image not owned by this task")
    result = subprocess.run(
        ["docker", "image", "rm", tag],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=30, check=False,
    )
    if result.returncode != 0:
        raise RootfsLifecycleError("Task rootfs image could not be removed")
    return True
