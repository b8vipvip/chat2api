from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_api_container_mounts_only_read_only_dot_runner_socket():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")

    assert "./data/dot-compute:/run/chat2api-dot:ro" in compose
    assert "/var/run/docker.sock" not in compose
    assert "CHAT2API_DOT_COMPUTE_SOCKET=/run/chat2api-dot/compute.sock" in env_example


def test_dot_runner_template_pins_images_and_keeps_state_keys_operator_owned():
    runner_env = (ROOT / "scripts/dot_compute_runner.env.example").read_text(encoding="utf-8")
    deployment = (ROOT / "docs/DOT_COMPUTE_RUNNER.md").read_text(encoding="utf-8")

    assert runner_env.count("@sha256:REPLACE_WITH_64_HEX_DIGEST") == 4
    assert "DOT_DESKTOP_PERSISTENCE_ENABLED=1" in runner_env
    assert "DOT_DESKTOP_ROOTFS_ENABLED=0" in runner_env
    assert "DOT_DESKTOP_ROOTFS_RUNTIME=" in runner_env
    assert "DOT_DESKTOP_ROOTFS_RUNTIME=runsc-dot-rootfs" in deployment
    assert "--overlay2=none" in deployment
    assert "DOT_DESKTOP_STATE_KEY_FILE=" in runner_env
    assert "DOT_BROWSER_STATE_KEY_FILE=" in runner_env
    assert "runsc" in deployment
    assert "/var/run/docker.sock" in deployment
    assert "read-only" in deployment
    assert "chat2api.dot.rootfs-ready=1" in deployment
    assert "encrypted rootfs" in deployment


def test_gvisor_acceptance_probe_checks_real_runtime_and_all_pinned_images():
    script = (ROOT / "scripts/dot_gvisor_acceptance.sh").read_text(encoding="utf-8")
    assert "docker info --format '{{json .Runtimes}}'" in script
    assert "DOT_CODE_IMAGE" in script
    assert "DOT_BROWSER_IMAGE" in script
    assert "DOT_BROWSER_SESSION_IMAGE" in script
    assert "DOT_DESKTOP_SESSION_IMAGE" in script
    assert 'for image in "$DOT_CODE_IMAGE" "$DOT_BROWSER_IMAGE" "$DOT_BROWSER_SESSION_IMAGE"' in script
    assert 'Checking writable task-scoped rootfs under gVisor' in script
    assert "desktop_probe" in script
    for flag in ("--runtime=runsc", "--network=none", "--read-only",
                 "--cap-drop=ALL", "--security-opt=no-new-privileges",
                 "--user=65532:65532", "--pids-limit=32", "--memory=64m",
                 "--tmpfs /tmp"):
        assert flag in script
    assert "CapEff:" in script
    assert "socket.getaddrinfo" in script
    assert "socket.create_connection" in script
    assert "--volume" not in script and " -v " not in script
    assert "/var/run/docker.sock" not in script
