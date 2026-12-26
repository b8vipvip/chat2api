"""Dedicated runsc rootfs admission must fail closed without touching Docker data."""
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import dot_compute_runner as runner
from scripts import dot_rootfs_runtime as runtime


PATH = "/opt/gvisor/runsc"
OWNER = "a" * 64
TASK = "12345678-1234-1234-1234-123456789abc"
BASE = "registry.example/desktop@sha256:" + "b" * 64
NAME = "dot-" + "c" * 32
ID = "d" * 64


def config():
    return {
        "runsc": {"path": PATH},
        runtime.ALIAS: {"path": PATH, "runtimeArgs": ["--overlay2=none"]},
    }


def row():
    return {
        "Name": "/" + NAME, "Id": ID,
        "HostConfig": {"Runtime": runtime.ALIAS},
        "Config": {"Labels": {
            "chat2api.dot.desktop": "1", "chat2api.dot.owner": OWNER,
            "chat2api.dot.task": TASK, "chat2api.dot.base_image": BASE,
        }},
    }


def test_actual_engine_api_config_shapes():
    assert runtime.validate_runtime_config(config()) == PATH
    data = config()
    data["runsc"]["runtimeArgs"] = []
    assert runtime.validate_runtime_config(data) == PATH
    data["runsc"]["runtimeArgs"] = ["--overlay2=root:self"]
    assert runtime.validate_runtime_config(data) == PATH


@pytest.mark.parametrize("change", [
    lambda d: d.pop(runtime.ALIAS),
    lambda d: d.pop("runsc"),
    lambda d: d[runtime.ALIAS].update(runtimeArgs=["--overlay2=none", "--network=host"]),
    lambda d: d[runtime.ALIAS].update(runtimeArgs=[]),
    lambda d: d[runtime.ALIAS].update(runtimeArgs="--overlay2=none"),
    lambda d: d[runtime.ALIAS].update(path="/other/runsc"),
    lambda d: d["runsc"].update(runtimeArgs=["--overlay2=none"]),
    lambda d: d["runsc"].update(runtimeArgs=None),
    lambda d: d["runsc"].update(runtimeType="io.containerd.runc.v2"),
    lambda d: (d["runsc"].update(path="runsc"), d[runtime.ALIAS].update(path="runsc")),
    lambda d: (d["runsc"].update(path="/usr/bin/runc"), d[runtime.ALIAS].update(path="/usr/bin/runc")),
])
def test_runtime_unverifiable_or_weakened_config_rejected(change):
    data = config()
    change(data)
    with pytest.raises(runtime.RootfsRuntimeError):
        runtime.validate_runtime_config(data)


def test_runtime_verification_requires_explicit_opt_in_and_uses_live_engine(monkeypatch):
    calls = []
    monkeypatch.delenv(runtime.ENV, raising=False)
    monkeypatch.setattr(runtime, "_docker_json", lambda *a: calls.append(a) or config())
    monkeypatch.setattr(runtime, "verify_executable", lambda p, **kw: (p, kw))
    with pytest.raises(runtime.RootfsRuntimeError, match="explicitly"):
        runtime.verify_runtime()
    assert calls == []
    monkeypatch.setenv(runtime.ENV, runtime.ALIAS)
    assert runtime.verify_runtime(check_version=True) == (PATH, {"check_version": True})
    assert calls == [("info", "--format", "{{json .Runtimes}}")]


def test_live_container_inspection_binds_runtime_owner_task_and_exact_id(monkeypatch):
    calls = []
    monkeypatch.setattr(runtime, "_docker_json", lambda *a: calls.append(a) or [row()])
    assert runtime.require_container_runtime(NAME, OWNER, TASK, BASE) == ID
    assert calls == [("inspect", "--type", "container", NAME)]


@pytest.mark.parametrize("change", [
    lambda r: r["HostConfig"].update(Runtime="runsc"),
    lambda r: r["HostConfig"].update(Runtime="runc"),
    lambda r: r.update(Id="malformed"),
    lambda r: r.update(Name="/different"),
    lambda r: r["Config"]["Labels"].update({"chat2api.dot.owner": "f"*64}),
    lambda r: r["Config"]["Labels"].update({"chat2api.dot.task": "other"}),
    lambda r: r["Config"]["Labels"].update({"chat2api.dot.base_image": BASE[:-1] + "e"}),
])
def test_live_container_mismatch_rejected(monkeypatch, change):
    data = row()
    change(data)
    monkeypatch.setattr(runtime, "_docker_json", lambda *_: [data])
    with pytest.raises(runtime.RootfsRuntimeError, match="runtime or identity mismatch"):
        runtime.require_container_runtime(NAME, OWNER, TASK, BASE)


def test_runner_rejects_runtime_replacement_after_startup(monkeypatch):
    monkeypatch.setattr(runner, "DESKTOP_ROOTFS_RUNTIME_IDENTITY", None)
    old = runtime.RuntimeIdentity(PATH, 1, 2, 3, 4, 5)
    new = runtime.RuntimeIdentity(PATH, 1, 9, 3, 4, 5)
    identities = iter((old, old, new))
    monkeypatch.setattr(runtime, "verify_runtime", lambda **_: next(identities))
    assert runner.require_desktop_rootfs_runtime(startup=True) == runtime.ALIAS
    assert runner.require_desktop_rootfs_runtime() == runtime.ALIAS
    with pytest.raises(runner.Rejected):
        runner.require_desktop_rootfs_runtime()


def test_runner_passes_verified_exact_id_to_lifecycle(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(runner, "require_desktop_rootfs_runtime", lambda: runtime.ALIAS)
    monkeypatch.setattr(runtime, "require_container_runtime", lambda *a: ID)
    monkeypatch.setattr(runner.rootfs_lifecycle, "save_container_rootfs",
                        lambda *a, **kw: calls.append((a,kw)) or "saved")
    assert runner.save_verified_desktop_rootfs(NAME, tmp_path, b"k"*32, OWNER, TASK, BASE) == "saved"
    assert calls == [((NAME, tmp_path, b"k"*32, OWNER, TASK, BASE),
                      {"expected_container_id": ID, "expected_runtime": runtime.ALIAS})]


def test_orphan_runtime_mismatch_never_commits_or_removes_evidence(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED", "1")
    monkeypatch.setenv("DOT_DESKTOP_ROOTFS_ENABLED", "1")
    monkeypatch.setenv(runtime.ENV, runtime.ALIAS)
    monkeypatch.setattr(runner, "subprocess", SimpleNamespace(
        check_output=lambda *a, **kw: (NAME + "\n").encode()))
    monkeypatch.setattr(runner.rootfs_lifecycle, "inspect_desktop_container", lambda *_: {
        "owner": OWNER, "task": TASK, "base_image": BASE,
        "container_id": ID, "runtime": "runsc",
    })
    monkeypatch.setattr(runner, "desktop_task_retired", lambda *_: False)
    monkeypatch.setattr(runner, "desktop_rootfs_config", lambda: (tmp_path, b"k"*32))
    monkeypatch.setattr(runner, "require_desktop_rootfs_runtime", lambda: runtime.ALIAS)
    def refuse(*_):
        raise runtime.RootfsRuntimeError("old runtime mismatch")
    monkeypatch.setattr(runtime, "require_container_runtime", refuse)
    monkeypatch.setattr(runner.rootfs_lifecycle, "save_container_rootfs", lambda *a, **k: calls.append("save"))
    monkeypatch.setattr(runner, "ensure_removed", lambda *_: calls.append("remove"))
    with pytest.raises(runtime.RootfsRuntimeError, match="old runtime"):
        runner.cleanup_orphaned_containers()
    assert calls == []


def test_rootfs_builder_requires_explicit_alias_but_ordinary_runtime_unchanged(monkeypatch):
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED", "1")
    monkeypatch.setenv("DOT_DESKTOP_ROOTFS_ENABLED", "1")
    monkeypatch.setattr(runner, "DESKTOP_ROOTFS_IMAGE_READY", True)
    monkeypatch.delenv(runtime.ENV, raising=False)
    with pytest.raises(runner.Rejected, match="explicitly configured"):
        runner.desktop_sandbox_command(NAME, BASE, OWNER, TASK, BASE)
    monkeypatch.setenv(runtime.ENV, runtime.ALIAS)
    command = runner.desktop_sandbox_command(NAME, BASE, OWNER, TASK, BASE)
    assert "--runtime=" + runtime.ALIAS in command
    assert "--runtime=runsc" not in command
    assert "--network=none" in command and "--cap-drop=ALL" in command
    assert "--runtime=runsc" in runner.sandbox_command(NAME, BASE)


def test_executable_identity_requires_root_owned_canonical_binary(monkeypatch):
    monkeypatch.setattr(Path, "resolve", lambda self, **_: self)
    def fake_stat(self):
        mode = stat.S_IFREG | 0o755 if str(self) == PATH else stat.S_IFDIR | 0o755
        return SimpleNamespace(st_mode=mode, st_uid=0, st_dev=1, st_ino=2,
                               st_size=3, st_mtime_ns=4, st_ctime_ns=5)
    monkeypatch.setattr(Path, "stat", fake_stat)
    monkeypatch.setattr(runtime.subprocess, "check_output",
                        lambda *a, **k: b"runsc version release-20261226.0\n")
    assert runtime.verify_executable(PATH, check_version=True) == runtime.RuntimeIdentity(PATH,1,2,3,4,5)
    monkeypatch.setattr(Path, "resolve", lambda self, **_: Path("/other/runsc"))
    with pytest.raises(runtime.RootfsRuntimeError, match="canonical"):
        runtime.verify_executable(PATH)


def test_runner_module_identity_even_with_scripts_path_first():
    # Match real mixed CI collection: a Worker/updater test may prepend
    # scripts before importing the package runner. A fresh interpreter
    # makes both package and direct entry families deterministic.
    root = Path(__file__).resolve().parents[1]
    code = """
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "scripts"))
from scripts import dot_compute_runner, dot_rootfs_runtime, dot_rootfs_lifecycle, dot_rootfs_checkpoint
assert dot_compute_runner.rootfs_runtime is dot_rootfs_runtime
assert dot_compute_runner.rootfs_lifecycle is dot_rootfs_lifecycle
assert dot_compute_runner.rootfs_checkpoint is dot_rootfs_checkpoint
assert dot_rootfs_lifecycle.checkpoint is dot_rootfs_checkpoint
import dot_compute_runner as direct_runner
import dot_rootfs_runtime as direct_runtime
import dot_rootfs_lifecycle as direct_lifecycle
import dot_rootfs_checkpoint as direct_checkpoint
assert direct_runner.rootfs_runtime is direct_runtime
assert direct_runner.rootfs_lifecycle is direct_lifecycle
assert direct_runner.rootfs_checkpoint is direct_checkpoint
assert direct_lifecycle.checkpoint is direct_checkpoint
"""
    result = subprocess.run([sys.executable, "-B", "-c", code], cwd=root,
                            capture_output=True, text=True, timeout=15, check=False)
    assert result.returncode == 0, result.stderr
