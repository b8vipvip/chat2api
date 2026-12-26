from types import SimpleNamespace

import pytest

from scripts import dot_compute_runner as runner


def test_orphan_cleanup_does_not_snapshot_rootfs_when_feature_is_disabled(monkeypatch):
    name = "dot-" + "a" * 32
    removed = []
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED", "1")
    monkeypatch.setattr(runner, "subprocess", SimpleNamespace(check_output=lambda *args, **kwargs: (name + "\n").encode()))
    monkeypatch.setattr(runner.rootfs_lifecycle, "inspect_desktop_container", lambda _name: {
        "owner": "b" * 64,
        "task": "12345678-1234-1234-1234-123456789abc",
        "base_image": "registry.example/desktop@sha256:" + "c" * 64,
    })
    monkeypatch.setattr(runner, "desktop_task_retired", lambda *_args: False)
    monkeypatch.setattr(runner, "desktop_rootfs_enabled", lambda: False)
    monkeypatch.setattr(runner, "ensure_removed", lambda value: removed.append(value))

    def unexpected_snapshot(*_args, **_kwargs):
        raise AssertionError("rootfs snapshot must remain disabled")

    monkeypatch.setattr(runner.rootfs_lifecycle, "save_container_rootfs", unexpected_snapshot)

    assert runner.cleanup_orphaned_containers() == 1
    assert removed == [name]


OWNER = "a" * 64
TASK = "12345678-1234-1234-1234-123456789abc"
BASE = "registry.example/desktop@sha256:" + "b" * 64
NAME = "dot-" + "c" * 32
IMAGE_ID = "sha256:" + "d" * 64


def _enable_rootfs(monkeypatch):
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED", "1")
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED", "1")
    monkeypatch.setenv("DOT_DESKTOP_ROOTFS_ENABLED", "1")
    monkeypatch.setenv("DOT_DESKTOP_ROOTFS_RUNTIME", "runsc-dot-rootfs")
    monkeypatch.setattr(runner, "DESKTOP_ROOTFS_IMAGE_READY", True)
    monkeypatch.setattr(runner, "require_desktop_rootfs_runtime", lambda: "runsc-dot-rootfs")


def _rootfs_row():
    return {
        "Id": IMAGE_ID,
        "Config": {"Labels": {
            "chat2api.dot.rootfs": "1",
            "chat2api.dot.rootfs-ready": "1",
            "chat2api.dot.owner": OWNER,
            "chat2api.dot.task": TASK,
            "chat2api.dot.base_image": BASE,
        }},
    }


def _assert_desktop_argv(command, image):
    index = command.index(image)
    assert command[index + 1:] == [
        "--signal=KILL", runner.session_timeout_arg(),
        "python3", "-I", "-B", "/opt/dot/desktop.py",
    ]
    options = command[:index]
    expected_runtime = "--runtime=runsc-dot-rootfs" if runner.desktop_rootfs_enabled() else "--runtime=runsc"
    for flag in ("--pull=never", expected_runtime, "--network=none", "--cap-drop=ALL",
                 "--security-opt=no-new-privileges", "--user=65532:65532"):
        assert flag in options
    assert "--privileged" not in options and "--mount" not in options and "-v" not in options
    assert "/home/dot/workspace/.ssh:rw,nosuid,nodev,noexec,size=16m,mode=700,uid=65532,gid=65532" in options
    assert "HISTFILE=/home/dot/shell-history/bash_history" in options
    return options


def test_desktop_rootfs_fresh_and_readonly_options_precede_image(monkeypatch):
    _enable_rootfs(monkeypatch)
    command = runner.desktop_sandbox_command(NAME, BASE, OWNER, TASK, BASE)
    options = _assert_desktop_argv(command, BASE)
    assert "--read-only" not in options and "--rm" not in options
    assert "DOT_DESKTOP_ROOTFS_REQUIRED=1" in options
    assert "chat2api.dot.desktop=1" in options
    assert "chat2api.dot.owner=" + OWNER in options
    assert "chat2api.dot.task=" + TASK in options
    assert "chat2api.dot.base_image=" + BASE in options
    assert not any(value.startswith("/home/dot/workspace:") for value in options)
    monkeypatch.setenv("DOT_DESKTOP_ROOTFS_ENABLED", "0")
    options = _assert_desktop_argv(runner.desktop_sandbox_command(NAME, BASE), BASE)
    assert "--read-only" in options and "--rm" in options
    assert "DOT_DESKTOP_ROOTFS_REQUIRED=0" in options
    assert "/home/dot/workspace:rw,nosuid,nodev,noexec,size=128m,mode=700,uid=65532,gid=65532" in options


def test_desktop_start_uses_verified_immutable_restored_image_and_final_argv(monkeypatch, tmp_path):
    _enable_rootfs(monkeypatch)
    monkeypatch.setattr(runner, "reap_sessions", lambda: None)
    monkeypatch.setattr(runner, "DESKTOP_SESSIONS", {})
    monkeypatch.setattr(runner, "SESSIONS", {})
    monkeypatch.setattr(runner, "desktop_task_retired", lambda *_: False)
    monkeypatch.setattr(runner, "configured_image", lambda *_: BASE)
    monkeypatch.setattr(runner, "recover_orphaned_desktop_container", lambda *_: False)
    tmp_path.chmod(0o700)
    monkeypatch.setattr(runner, "desktop_rootfs_config", lambda: (tmp_path, b"k" * 32))
    monkeypatch.setattr(runner, "desktop_checkpoint", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(runner.rootfs_lifecycle, "restore_image", lambda *_: IMAGE_ID)
    inspected = []
    def inspect(ref):
        inspected.append(ref)
        return _rootfs_row()
    monkeypatch.setattr(runner.rootfs_lifecycle, "_inspect_image", inspect)
    commands = []
    process = object()
    monkeypatch.setattr(runner, "start_session_process", lambda command, name, **kwargs: commands.append(command) or process)
    monkeypatch.setattr(runner.rootfs_runtime, "require_container_runtime", lambda *_: "d" * 64)
    monkeypatch.setattr(runner, "desktop_exchange", lambda *_: {"ok": True, "data": [{}], "frame": ""})
    result = runner.desktop_command(OWNER, TASK, "start", {}, manual=True)
    assert inspected == [IMAGE_ID]  # no mutable tag is inspected or run at launch
    assert len(commands) == 1
    options = _assert_desktop_argv(commands[0], IMAGE_ID)
    assert "chat2api.dot.owner=" + OWNER in options
    assert "chat2api.dot.task=" + TASK in options
    assert "chat2api.dot.base_image=" + BASE in options
    assert BASE not in commands[0]  # base digest remains a label, not the runtime operand
    assert result["data"][0]["rootfs_restored"] is True
    assert runner.DESKTOP_SESSIONS[OWNER]["image"] == BASE


def test_desktop_rejects_unverified_local_images_tags_and_changed_identity(monkeypatch):
    _enable_rootfs(monkeypatch)
    tag = runner.rootfs_checkpoint.image_tag(OWNER, TASK)
    for ref in (IMAGE_ID, tag, "python:latest"):
        with pytest.raises(runner.Rejected):
            runner.sandbox_command(NAME, ref)
        with pytest.raises(runner.Rejected):
            runner.desktop_sandbox_command(NAME, ref, OWNER, TASK, BASE)
    with pytest.raises(runner.Rejected, match="exact enabled desktop base"):
        runner.desktop_sandbox_command(NAME, BASE, OWNER, TASK, BASE + "x", IMAGE_ID)
    monkeypatch.setattr(runner.rootfs_lifecycle, "_inspect_image", lambda _ref: _rootfs_row())
    for ref in (tag, "sha256:" + "e" * 64):
        with pytest.raises(runner.Rejected, match="task-bound verification"):
            runner.desktop_sandbox_command(NAME, BASE, OWNER, TASK, BASE, ref)
    for label, value in (
        ("chat2api.dot.owner", "b" * 64),
        ("chat2api.dot.task", "b" * 36),
        ("chat2api.dot.base_image", "registry.example/other@sha256:" + "b" * 64),
        ("chat2api.dot.rootfs-ready", "0"),
    ):
        row = _rootfs_row()
        row["Config"]["Labels"][label] = value
        monkeypatch.setattr(runner.rootfs_lifecycle, "_inspect_image", lambda _ref, row=row: row)
        with pytest.raises(runner.Rejected, match="task-bound verification"):
            runner.desktop_sandbox_command(NAME, BASE, OWNER, TASK, BASE, IMAGE_ID)
    def missing(_ref):
        raise runner.rootfs_lifecycle.RootfsLifecycleError("missing image")
    monkeypatch.setattr(runner.rootfs_lifecycle, "_inspect_image", missing)
    with pytest.raises(runner.Rejected, match="task-bound verification"):
        runner.desktop_sandbox_command(NAME, BASE, OWNER, TASK, BASE, IMAGE_ID)
    monkeypatch.setenv("DOT_DESKTOP_ROOTFS_ENABLED", "0")
    with pytest.raises(runner.Rejected, match="exact enabled desktop base"):
        runner.desktop_sandbox_command(NAME, BASE, OWNER, TASK, BASE, IMAGE_ID)


def test_private_desktop_tmpfs_owner_matches_unprivileged_user(monkeypatch):
    _enable_rootfs(monkeypatch)
    for rootfs in ("1","0"):
        monkeypatch.setenv("DOT_DESKTOP_ROOTFS_ENABLED",rootfs)
        args=runner.desktop_sandbox_command(NAME,BASE,OWNER,TASK,BASE)
        index=args.index(BASE)
        options=args[:index]
        private=[options[i+1] for i,value in enumerate(options[:-1])
                 if value=="--tmpfs" and options[i+1].startswith("/home/dot/")]
        assert len(private)==(9 if rootfs=="1" else 10)
        for mount in private:
            assert mount.endswith(",mode=700,uid=65532,gid=65532")
            assert all(flag in mount for flag in ("rw","nosuid","nodev","noexec"))
        assert "--user=65532:65532" in options and "--cap-drop=ALL" in options
        assert "--network=none" in options and "--privileged" not in options
        assert "/tmp:rw,nosuid,nodev,noexec,size=96m,mode=1777" in options
