from types import SimpleNamespace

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
