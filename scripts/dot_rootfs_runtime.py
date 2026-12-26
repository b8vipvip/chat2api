"""Dedicated runsc rootfs runtime admission.

Ordinary sandboxes continue using the default runsc runtime. Only explicitly
configured desktop rootfs sessions use the verified same-binary alias with
gVisor's extra rootfs overlay disabled, so Docker's own task-local writable
layer receives changes. No daemon configuration is changed here.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import subprocess


ALIAS = "runsc-dot-rootfs"
ENV = "DOT_DESKTOP_ROOTFS_RUNTIME"
_DEFAULT_ARGS = ([], ["--overlay2=root:self"])
_ALIAS_ARGS = ["--overlay2=none"]


class RootfsRuntimeError(RuntimeError):
    pass


@dataclass(frozen=True)
class RuntimeIdentity:
    path: str
    device: int
    inode: int
    size: int
    modified_ns: int
    changed_ns: int


def configured_alias():
    if os.environ.get(ENV) != ALIAS:
        raise RootfsRuntimeError(f"{ENV} must explicitly be {ALIAS}")
    return ALIAS


def validate_runtime_config(runtimes):
    """Validate the actual Engine API .Runtimes mapping, not a config file."""
    if not isinstance(runtimes, dict):
        raise RootfsRuntimeError("Docker runtime inventory is invalid")
    default = runtimes.get("runsc")
    rootfs = runtimes.get(ALIAS)
    if not isinstance(default, dict) or not isinstance(rootfs, dict):
        raise RootfsRuntimeError("Dedicated runsc rootfs runtime is required")
    for runtime in (default, rootfs):
        if runtime.get("runtimeType") or runtime.get("options"):
            raise RootfsRuntimeError("Expected direct runsc executable runtime")
    # An omitted runtimeArgs means Docker's default empty argument list.
    # Do not silently accept null, a string, an extra switch or an altered
    # default overlay policy.
    default_args = default.get("runtimeArgs", [])
    alias_args = rootfs.get("runtimeArgs")
    if type(default_args) is not list or default_args not in _DEFAULT_ARGS:
        raise RootfsRuntimeError("Ordinary runsc must keep its default overlay policy")
    if type(alias_args) is not list or alias_args != _ALIAS_ARGS:
        raise RootfsRuntimeError("Dedicated rootfs runtime must use only --overlay2=none")
    path = default.get("path")
    alias_path = rootfs.get("path")
    if (not isinstance(path, str) or not path.startswith("/") or "\x00" in path
            or Path(path).name != "runsc" or alias_path != path):
        raise RootfsRuntimeError("Both runtimes must use the same absolute runsc executable path")
    return path


def verify_executable(path, *, check_version=False):
    """Require a canonical root-owned executable in root-owned safe directories."""
    target = Path(path)
    try:
        if str(target.resolve(strict=True)) != path:
            raise RootfsRuntimeError("runsc executable path must be canonical (no symlinks)")
        for parent in target.parents:
            meta = parent.stat()
            if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o022:
                raise RootfsRuntimeError("runsc executable parent directory is not trusted")
        meta = target.stat()
        if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o022
                or not meta.st_mode & 0o111):
            raise RootfsRuntimeError("runsc executable is not a trusted root-owned file")
        identity = RuntimeIdentity(path, meta.st_dev, meta.st_ino, meta.st_size,
                                   meta.st_mtime_ns, meta.st_ctime_ns)
        if check_version:
            output = subprocess.check_output([path, "--version"], stderr=subprocess.DEVNULL, timeout=5)
            first = output.splitlines()[0] if output else b""
            if not re.fullmatch(rb"runsc version [A-Za-z0-9._+-]{1,128}", first):
                raise RootfsRuntimeError("Expected runsc version evidence")
        return identity
    except (OSError, subprocess.SubprocessError) as exc:
        raise RootfsRuntimeError("runsc executable could not be verified") from exc


def _docker_json(*args):
    try:
        output = subprocess.check_output(["docker", *args], stderr=subprocess.DEVNULL, timeout=15)
        return json.loads(output)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise RootfsRuntimeError("Docker runtime identity could not be verified") from exc


def verify_runtime(*, check_version=False):
    configured_alias()
    runtimes = _docker_json("info", "--format", "{{json .Runtimes}}")
    return verify_executable(validate_runtime_config(runtimes), check_version=check_version)


def require_container_runtime(name, owner, task, base_image):
    """Confirm the actual task container uses the dedicated runtime before commit."""
    if not isinstance(name, str) or not re.fullmatch(r"dot-[0-9a-f]{32}", name):
        raise RootfsRuntimeError("Unexpected rootfs container name")
    if (not isinstance(owner, str) or not re.fullmatch(r"[0-9a-f]{64}", owner)
            or not isinstance(task, str) or not re.fullmatch(r"[0-9a-f-]{36}", task)
            or not isinstance(base_image, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./:_-]*@sha256:[0-9a-f]{64}", base_image)):
        raise RootfsRuntimeError("Invalid rootfs task identity")
    rows = _docker_json("inspect", "--type", "container", name)
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise RootfsRuntimeError("Rootfs container runtime identity is ambiguous")
    row = rows[0]
    identity = row.get("Id")
    host = row.get("HostConfig")
    config = row.get("Config")
    labels = config.get("Labels") if isinstance(config, dict) else None
    expected = {
        "chat2api.dot.desktop": "1",
        "chat2api.dot.owner": owner,
        "chat2api.dot.task": task,
        "chat2api.dot.base_image": base_image,
    }
    if (row.get("Name") != "/" + name or not isinstance(identity, str)
            or not re.fullmatch(r"[0-9a-f]{64}", identity)
            or not isinstance(host, dict) or host.get("Runtime") != ALIAS
            or not isinstance(labels, dict) or any(labels.get(k) != v for k,v in expected.items())):
        raise RootfsRuntimeError("Refusing rootfs commit: task container runtime or identity mismatch")
    return identity


if __name__ == "__main__":
    # Operator/acceptance read-only preflight; never registers a runtime.
    verify_runtime(check_version=True)
    print(ALIAS)
