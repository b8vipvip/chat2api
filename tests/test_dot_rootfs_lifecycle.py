from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import dot_rootfs_lifecycle as lifecycle
from scripts import dot_rootfs_checkpoint as checkpoint


OWNER = "a" * 64
TASK = "12345678-1234-1234-1234-123456789abc"
BASE = "registry.example/desktop@sha256:" + "c" * 64
NAME = "dot-" + "d" * 32
TAG = checkpoint.image_tag(OWNER, TASK)
CONTAINER_ID = "1" * 64
RUNTIME = lifecycle.ROOTFS_RUNTIME


def labels():
    return {
        lifecycle.DESKTOP_LABEL: "1",
        lifecycle.OWNER_LABEL: OWNER,
        lifecycle.TASK_LABEL: TASK,
        lifecycle.BASE_LABEL: BASE,
        lifecycle.ROOTFS_LABEL: "1",
        lifecycle.ROOTFS_READY_LABEL: "1",
    }


def container_row():
    return {
        "Name": "/" + NAME,
        "Id": CONTAINER_ID,
        "HostConfig": {"Runtime": RUNTIME},
        "Config": {"Labels": {
            lifecycle.DESKTOP_LABEL: "1",
            lifecycle.OWNER_LABEL: OWNER,
            lifecycle.TASK_LABEL: TASK,
            lifecycle.BASE_LABEL: BASE,
        }},
        "State": {"Running": False},
        "Image": "sha256:" + "e" * 64,
    }


def image_row():
    return {"Id": "sha256:" + "f" * 64, "Config": {"Labels": labels()}}


def test_inspect_desktop_container_is_owner_task_and_base_bound(monkeypatch):
    monkeypatch.setattr(lifecycle, "_docker_json", lambda *args, **kwargs: [container_row()])
    assert lifecycle.inspect_desktop_container(NAME) == {
        "name": NAME, "owner": OWNER, "task": TASK, "base_image": BASE,
        "running": False, "image_id": "sha256:" + "e" * 64,
        "container_id": CONTAINER_ID, "runtime": RUNTIME,
    }


def test_inspect_ignores_generic_ephemeral_container(monkeypatch):
    row = container_row()
    row["Config"]["Labels"] = {"chat2api.dot.ephemeral": "1"}
    monkeypatch.setattr(lifecycle, "_docker_json", lambda *args, **kwargs: [row])
    assert lifecycle.inspect_desktop_container(NAME) is None


def test_save_container_commits_then_streams_authenticated_docker_archive(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(lifecycle, "inspect_desktop_container", lambda name: {
        "name": name, "owner": OWNER, "task": TASK, "base_image": BASE,
        "running": True, "image_id": "sha256:" + "e" * 64,
        "container_id": CONTAINER_ID, "runtime": RUNTIME,
    })
    monkeypatch.setattr(lifecycle, "_run_text", lambda argv, **kwargs: (seen.update(commit=argv) or "sha256:" + "f" * 64))
    monkeypatch.setattr(lifecycle, "_verify_image", lambda *args: image_row())

    class FakeProcess:
        def __init__(self):
            self.stdout = io.BytesIO(b"docker-save-archive")
            self.returncode = None
        def wait(self, timeout=None):
            self.returncode = 0
            return 0
        def poll(self):
            return self.returncode
        def kill(self):
            self.returncode = -9

    process = FakeProcess()
    monkeypatch.setattr(lifecycle.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(lifecycle, "_ArchivePipe", lambda stream, *_: stream)

    def write_snapshot(directory, source, key, owner, task, base_image, before_publish=None):
        seen["archive"] = source.read()
        seen["identity"] = (owner, task, base_image)
        if before_publish:
            before_publish()
        return {"image_tag": TAG}
    monkeypatch.setattr(checkpoint, "write_snapshot", write_snapshot)

    result = lifecycle.save_container_rootfs(NAME, tmp_path, b"k" * 32, OWNER, TASK, BASE,
                                             expected_container_id=CONTAINER_ID, expected_runtime=RUNTIME)
    assert seen["commit"][-2:] == [CONTAINER_ID, TAG]
    assert NAME not in seen["commit"]
    assert result["image_tag"] == TAG
    assert seen["archive"] == b"docker-save-archive"
    assert seen["identity"] == (OWNER, TASK, BASE)


def test_save_refuses_container_from_another_task(tmp_path, monkeypatch):
    monkeypatch.setattr(lifecycle, "inspect_desktop_container", lambda name: {
        "name": name, "owner": "b" * 64, "task": TASK, "base_image": BASE,
        "running": False, "image_id": "",
    })
    with pytest.raises(lifecycle.RootfsLifecycleError, match="mismatch"):
        lifecycle.save_container_rootfs(NAME, tmp_path, b"k" * 32, OWNER, TASK, BASE)


def test_restore_loads_only_after_authenticated_snapshot_stream(tmp_path, monkeypatch):
    target, _ = checkpoint.snapshot_paths(tmp_path, OWNER, TASK)
    target.write_bytes(b"encrypted")
    target.chmod(0o600)
    seen = {}

    class FakeProcess:
        def __init__(self):
            class CapturingInput(io.BytesIO):
                def close(inner_self):
                    seen["archive"] = inner_self.getvalue()
                    super().close()
            self.stdin = CapturingInput()
            self.stdout = io.BytesIO(b"Loaded image")
            self.returncode = None
        def wait(self, timeout=None):
            self.returncode = 0
            return 0
        def poll(self):
            return self.returncode
        def kill(self):
            self.returncode = -9

    process = FakeProcess()
    monkeypatch.setattr(lifecycle.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(lifecycle, "_ArchivePipe", lambda stream, *_: stream)
    def restore_snapshot(directory, destination, key, owner, task, base):
        destination.write(b"verified archive")
        return {"image_tag": TAG}
    monkeypatch.setattr(checkpoint, "restore_snapshot", restore_snapshot)
    monkeypatch.setattr(lifecycle, "_verify_image", lambda *args: image_row())

    assert lifecycle.restore_image(tmp_path, b"k" * 32, OWNER, TASK, BASE) == image_row()["Id"]
    assert seen["archive"] == b"verified archive"


def test_restore_does_not_load_when_snapshot_authentication_fails(tmp_path, monkeypatch):
    target, _ = checkpoint.snapshot_paths(tmp_path, OWNER, TASK)
    target.write_bytes(b"encrypted")
    target.chmod(0o600)
    calls = []

    class FakeProcess:
        def __init__(self):
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO()
            self.returncode = None
        def wait(self, timeout=None):
            self.returncode = -9
            return -9
        def poll(self):
            return self.returncode
        def kill(self):
            self.returncode = -9

    process = FakeProcess()
    monkeypatch.setattr(lifecycle.subprocess, "Popen", lambda *args, **kwargs: (calls.append(args[0]) or process))
    monkeypatch.setattr(lifecycle, "_ArchivePipe", lambda stream, *_: stream)
    def fail(*args, **kwargs):
        raise checkpoint.SnapshotCorrupt("authentication failed")
    monkeypatch.setattr(checkpoint, "restore_snapshot", fail)

    with pytest.raises(checkpoint.SnapshotCorrupt):
        lifecycle.restore_image(tmp_path, b"k" * 32, OWNER, TASK, BASE)
    assert calls == [["docker", "load"]]
    assert process.returncode == -9


def test_snapshot_presence_uses_lexists_to_reject_symlinked_files(tmp_path):
    target, _ = checkpoint.snapshot_paths(tmp_path, OWNER, TASK)
    target.symlink_to(tmp_path / "missing")
    assert lifecycle.snapshot_exists(tmp_path, OWNER, TASK) is True


def test_image_support_requires_explicit_rootfs_ready_label(monkeypatch):
    monkeypatch.setattr(lifecycle, "_inspect_image", lambda ref: image_row())
    assert lifecycle.image_supports_rootfs(BASE) is True
    row = image_row()
    row["Config"]["Labels"].pop(lifecycle.ROOTFS_READY_LABEL)
    monkeypatch.setattr(lifecycle, "_inspect_image", lambda ref: row)
    assert lifecycle.image_supports_rootfs(BASE) is False


def test_remove_owned_image_returns_false_only_for_confirmed_missing_tag(monkeypatch):
    tag = TAG
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        return type("Result", (), {
            "returncode": 1,
            "stdout": b"",
            "stderr": f"Error response from daemon: No such image: {tag}".encode(),
        })()
    monkeypatch.setattr(lifecycle.subprocess, "run", run)
    assert lifecycle.remove_owned_image(OWNER, TASK) is False
    assert calls == [["docker", "image", "inspect", tag]]


def test_remove_owned_image_propagates_docker_daemon_inspection_failure(monkeypatch):
    def run(argv, **kwargs):
        return type("Result", (), {
            "returncode": 1, "stdout": b"",
            "stderr": b"Cannot connect to the Docker daemon",
        })()
    monkeypatch.setattr(lifecycle.subprocess, "run", run)
    with pytest.raises(lifecycle.RootfsLifecycleError, match="inspection failed"):
        lifecycle.remove_owned_image(OWNER, TASK)


def test_remove_owned_image_refuses_wrong_owner_labels(monkeypatch):
    wrong = image_row()
    wrong["Config"]["Labels"][lifecycle.OWNER_LABEL] = "b" * 64
    def run(argv, **kwargs):
        import json
        return type("Result", (), {
            "returncode": 0, "stdout": json.dumps([wrong]).encode(), "stderr": b"",
        })()
    monkeypatch.setattr(lifecycle.subprocess, "run", run)
    with pytest.raises(lifecycle.RootfsLifecycleError, match="not owned"):
        lifecycle.remove_owned_image(OWNER, TASK)


def test_remove_owned_image_propagates_image_remove_failure(monkeypatch):
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        if argv[1:3] == ["image", "inspect"]:
            import json
            return type("Result", (), {
                "returncode": 0, "stdout": json.dumps([image_row()]).encode(), "stderr": b"",
            })()
        return type("Result", (), {"returncode": 1, "stdout": b"", "stderr": b"denied"})()
    monkeypatch.setattr(lifecycle.subprocess, "run", run)
    with pytest.raises(lifecycle.RootfsLifecycleError, match="could not be removed"):
        lifecycle.remove_owned_image(OWNER, TASK)
    assert len(calls) == 2


def test_save_timeout_bounds_archive_read_and_preserves_last_snapshot(tmp_path, monkeypatch):
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    key = b"k" * 32
    checkpoint.write_snapshot(directory, io.BytesIO(b"previous archive"), key, OWNER, TASK, BASE)
    target, backup = checkpoint.snapshot_paths(directory, OWNER, TASK)
    before = target.read_bytes()
    monkeypatch.setattr(lifecycle, "inspect_desktop_container", lambda name: {
        "name": name, "owner": OWNER, "task": TASK, "base_image": BASE,
        "container_id": CONTAINER_ID, "runtime": RUNTIME,
    })
    monkeypatch.setattr(lifecycle, "_run_text", lambda argv, **kwargs: "sha256:" + "f" * 64)
    monkeypatch.setattr(lifecycle, "_verify_image", lambda *args: image_row())
    monkeypatch.setattr(lifecycle, "_ARCHIVE_TIMEOUT_SECONDS", 0.2, raising=False)
    popen = subprocess.Popen
    processes = []
    def spawn(argv, **kwargs):
        assert argv == ["docker", "save", TAG]
        # A finite stall makes the pre-fix regression fail without hanging CI.
        process = popen([sys.executable, "-c", "import sys,time; time.sleep(1); sys.stdout.buffer.write(b'late archive')"], **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(lifecycle.subprocess, "Popen", spawn)
    with pytest.raises(lifecycle.RootfsLifecycleError, match="save archive timed out"):
        lifecycle.save_container_rootfs(NAME, directory, key, OWNER, TASK, BASE,
                                        expected_container_id=CONTAINER_ID, expected_runtime=RUNTIME)
    assert target.read_bytes() == before
    assert not backup.exists()
    assert processes[0].poll() is not None


def test_restore_timeout_bounds_archive_write_and_reaps_process(tmp_path, monkeypatch):
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    key = b"k" * 32
    checkpoint.write_snapshot(directory, io.BytesIO(b"x" * (1024 * 1024)), key, OWNER, TASK, BASE)
    target, _ = checkpoint.snapshot_paths(directory, OWNER, TASK)
    before = target.read_bytes()
    monkeypatch.setattr(lifecycle, "_ARCHIVE_TIMEOUT_SECONDS", 0.2, raising=False)
    popen = subprocess.Popen
    processes = []
    def spawn(argv, **kwargs):
        assert argv == ["docker", "load"]
        process = popen([sys.executable, "-c", "import sys,time; time.sleep(1); sys.stdin.buffer.read()"], **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(lifecycle.subprocess, "Popen", spawn)
    verified = []
    monkeypatch.setattr(lifecycle, "_verify_image", lambda *args: verified.append(args) or image_row())
    with pytest.raises(lifecycle.RootfsLifecycleError, match="load archive timed out"):
        lifecycle.restore_image(directory, key, OWNER, TASK, BASE)
    assert not verified
    assert target.read_bytes() == before
    assert processes[0].poll() is not None


def test_load_discards_noisy_stdout_without_deadlocking_archive_input(tmp_path, monkeypatch):
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    key = b"k" * 32
    checkpoint.write_snapshot(directory, io.BytesIO(b"x" * (1024 * 1024)), key, OWNER, TASK, BASE)
    monkeypatch.setattr(lifecycle, "_ARCHIVE_TIMEOUT_SECONDS", 5, raising=False)
    popen = subprocess.Popen
    def spawn(argv, **kwargs):
        # The alarm bounds the old implementation's reciprocal pipe deadlock.
        code = (
            "import signal,sys; signal.alarm(2); "
            "sys.stdout.buffer.write(b'o' * (1024 * 1024)); sys.stdout.buffer.flush(); "
            "assert sys.stdin.buffer.read() == b'x' * (1024 * 1024)"
        )
        return popen([sys.executable, "-c", code], **kwargs)
    monkeypatch.setattr(lifecycle.subprocess, "Popen", spawn)
    monkeypatch.setattr(lifecycle, "_verify_image", lambda *args: image_row())
    assert lifecycle.restore_image(directory, key, OWNER, TASK, BASE) == image_row()["Id"]



def test_checkpoint_module_identity_with_scripts_path_first():
    root = Path(__file__).resolve().parents[1]
    # Use a fresh interpreter so prior test collection cannot mask duplicate
    # imports through already-populated sys.modules entries.
    code = """
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "scripts"))
from scripts import dot_rootfs_checkpoint, dot_rootfs_lifecycle
assert dot_rootfs_lifecycle.checkpoint is dot_rootfs_checkpoint
import dot_rootfs_checkpoint as direct_checkpoint
import dot_rootfs_lifecycle as direct_lifecycle
assert direct_lifecycle.checkpoint is direct_checkpoint
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", code], cwd=root,
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("actual_id,actual_runtime,expected_id,expected_runtime", [
    ("2" * 64, RUNTIME, CONTAINER_ID, RUNTIME),
    (CONTAINER_ID, "runsc", CONTAINER_ID, RUNTIME),
    (CONTAINER_ID, RUNTIME, None, None),
    (CONTAINER_ID, RUNTIME, CONTAINER_ID, None),
])
def test_save_refuses_changed_or_unverified_dedicated_runtime_before_commit(
        monkeypatch, tmp_path, actual_id, actual_runtime, expected_id, expected_runtime):
    monkeypatch.setattr(lifecycle, "inspect_desktop_container", lambda _name: {
        "owner": OWNER, "task": TASK, "base_image": BASE,
        "container_id": actual_id, "runtime": actual_runtime,
    })
    calls = []
    monkeypatch.setattr(lifecycle, "_run_text", lambda *a, **k: calls.append(a))
    with pytest.raises(lifecycle.RootfsLifecycleError):
        lifecycle.save_container_rootfs(NAME, tmp_path, b"k" * 32, OWNER, TASK, BASE,
                                        expected_container_id=expected_id, expected_runtime=expected_runtime)
    assert not calls


def test_verify_restored_image_id_rejects_changed_id_and_wrong_identity(monkeypatch):
    image_id = image_row()["Id"]
    inspected = []

    def inspect(ref):
        inspected.append(ref)
        return image_row()

    monkeypatch.setattr(lifecycle, "_inspect_image", inspect)
    assert lifecycle.verify_restored_image_id(image_id, OWNER, TASK, BASE) == image_id
    assert inspected == [image_id]
    with pytest.raises(lifecycle.RootfsLifecycleError, match="immutable"):
        lifecycle.verify_restored_image_id(TAG, OWNER, TASK, BASE)
    with pytest.raises(lifecycle.RootfsLifecycleError, match="ID changed"):
        lifecycle.verify_restored_image_id("sha256:" + "e" * 64, OWNER, TASK, BASE)
    for owner, task, base in (
        ("b" * 64, TASK, BASE),
        (OWNER, "b" * 36, BASE),
        (OWNER, TASK, "registry.example/desktop@sha256:" + "d" * 64),
    ):
        with pytest.raises(lifecycle.RootfsLifecycleError, match="owner/task/base-image"):
            lifecycle.verify_restored_image_id(image_id, owner, task, base)
    def missing(ref):
        raise lifecycle.RootfsLifecycleError("Docker inspection failed")
    monkeypatch.setattr(lifecycle, "_inspect_image", missing)
    with pytest.raises(lifecycle.RootfsLifecycleError, match="inspection failed"):
        lifecycle.verify_restored_image_id(image_id, OWNER, TASK, BASE)


def test_restore_backup_returns_verified_immutable_image_id(tmp_path, monkeypatch):
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    key = b"k" * 32
    checkpoint.write_snapshot(directory, io.BytesIO(b"previous archive"), key, OWNER, TASK, BASE)
    checkpoint.write_snapshot(directory, io.BytesIO(b"new archive"), key, OWNER, TASK, BASE)
    target, _ = checkpoint.snapshot_paths(directory, OWNER, TASK)
    target.write_bytes(b"corrupt latest generation")
    received = []
    popen = subprocess.Popen

    def spawn(argv, **kwargs):
        assert argv == ["docker", "load"]
        # Actual child checks the authenticated fallback bytes; this is not Docker.
        code = "import sys; assert sys.stdin.buffer.read() == b'previous archive'"
        process = popen([sys.executable, "-c", code], **kwargs)
        received.append(process)
        return process

    monkeypatch.setattr(lifecycle.subprocess, "Popen", spawn)
    inspected = []
    def inspect(ref):
        inspected.append(ref)
        return image_row()
    monkeypatch.setattr(lifecycle, "_inspect_image", inspect)
    assert lifecycle.restore_image(directory, key, OWNER, TASK, BASE) == image_row()["Id"]
    assert inspected == [TAG]
    assert received[0].poll() == 0
