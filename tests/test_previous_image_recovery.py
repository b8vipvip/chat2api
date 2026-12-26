from __future__ import annotations

from pathlib import Path
import json
import os
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import chat2api_previous_image as recovery


COMMIT = "e733ba8015fd6c25019fa3496f2acebd1331230a"
VERSION = "0.22.408"
CONTAINER_ID = "0123456789abcdef"
IMAGE_ID = "sha256:" + "c" * 64
NEW_BACKUP_ID = "sha256:" + "d" * 64
BACKUP_REF = recovery.BACKUP_REFERENCES["chat2api"]
OLD_COMMIT = "f" * 40


def proof(args, sha=COMMIT, source="baked"):
    return subprocess.CompletedProcess(args, 0, json.dumps({"sha": sha, "source": source}), "")

API_DOCKERFILE = r"""
FROM python:3.11-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_CACHE_DIR=/root/.cache/pip
ARG CHAT2API_RELEASE_VERSION=unknown
ARG CHAT2API_BUILD_COMMIT=unknown
LABEL org.opencontainers.image.source="https://github.com/b8vipvip/chat2api" \
      org.opencontainers.image.revision="${CHAT2API_BUILD_COMMIT}" \
      org.opencontainers.image.version="${CHAT2API_RELEASE_VERSION}"
CMD ["sh","-c","exec uvicorn app.entry:app --host ${CHAT2API_HOST:-0.0.0.0} --port ${CHAT2API_PORT:-8765} --timeout-graceful-shutdown 35"]
EXPOSE 8765
"""

RENDERER_DOCKERFILE = r"""
ARG VIDEO_RENDERER_BASE_IMAGE=public.ecr.aws/docker/library/ubuntu:24.04
FROM ${VIDEO_RENDERER_BASE_IMAGE}
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    TMPDIR=/tmp \
    VIDEO_JOBS_DIR=/var/lib/chat2api/video-generation
WORKDIR /opt/chat2api-video-renderer
VOLUME ["/var/lib/chat2api/video-generation"]
ENTRYPOINT ["python3", "/opt/chat2api-video-renderer/worker.py"]
"""


def test_api_dockerfile_runtime_metadata_is_parsed_and_build_args_are_expanded():
    config = recovery.parse_dockerfile_config(
        API_DOCKERFILE,
        build_args={
            "CHAT2API_BUILD_COMMIT": COMMIT,
            "CHAT2API_RELEASE_VERSION": VERSION,
        },
    )
    assert config["WorkingDir"] == "/app"
    assert "PYTHONUNBUFFERED=1" in config["Env"]
    assert config["Cmd"][0:2] == ["sh", "-c"]
    assert config["ExposedPorts"] == {"8765": {}}
    assert config["Labels"]["org.opencontainers.image.revision"] == COMMIT
    assert config["Labels"]["org.opencontainers.image.version"] == VERSION


def test_renderer_dockerfile_runtime_metadata_is_parsed():
    config = recovery.parse_dockerfile_config(
        RENDERER_DOCKERFILE,
        build_args={
            "CHAT2API_BUILD_COMMIT": COMMIT,
            "CHAT2API_RELEASE_VERSION": VERSION,
        },
    )
    assert config["WorkingDir"] == "/opt/chat2api-video-renderer"
    assert config["Entrypoint"] == ["python3", "/opt/chat2api-video-renderer/worker.py"]
    assert config["Volumes"] == {"/var/lib/chat2api/video-generation": {}}
    assert "HOME=/tmp" in config["Env"]


def test_docker_import_changes_preserve_runtime_metadata():
    config = recovery.parse_dockerfile_config(
        API_DOCKERFILE,
        build_args={
            "CHAT2API_BUILD_COMMIT": COMMIT,
            "CHAT2API_RELEASE_VERSION": VERSION,
        },
    )
    changes = recovery.docker_import_changes(config)
    assert "WORKDIR /app" in changes
    assert any(x.startswith("ENV PYTHONUNBUFFERED=") for x in changes)
    assert any(x.startswith("CMD [") for x in changes)
    assert "EXPOSE 8765" in changes
    assert any(x.startswith("LABEL org.opencontainers.image.revision=") for x in changes)


def test_existing_exact_image_is_reused_and_tagged_without_export(tmp_path):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[:3] == ["docker", "inspect", "--format"]:
            return subprocess.CompletedProcess(args, 0, IMAGE_ID + " true", "")
        if args[:2] == ["docker", "exec"] or args[:2] == ["docker", "run"]:
            return proof(args)
        if args[0:3] == ["docker", "image", "inspect"] and args[-1] in (IMAGE_ID, BACKUP_REF):
            return subprocess.CompletedProcess(args, 0, IMAGE_ID + "\n", "")
        if args[0:2] == ["docker", "tag"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(args)

    result = recovery.ensure_image_available(
        IMAGE_ID,
        service="chat2api",
        release_version=VERSION,
        from_commit=COMMIT,
        container_id=CONTAINER_ID,
        backup_ref=BACKUP_REF,
        repo_dir=tmp_path,
        data_dir=tmp_path,
        run=run,
    )
    assert result == {"backup_image_id": IMAGE_ID, "source": "local"}
    assert not any(args[0:2] == ["docker", "export"] for args in calls)


def test_missing_image_is_reconstructed_from_running_container_rootfs(tmp_path):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[0:3] == ["docker", "image", "inspect"] and args[-1] == IMAGE_ID:
            return subprocess.CompletedProcess(args, 1, "", "No such image")
        if args[0:3] == ["git", "-C", str(tmp_path)]:
            assert args[-1] == f"{COMMIT}:Dockerfile"
            return subprocess.CompletedProcess(args, 0, API_DOCKERFILE, "")
        if args[0:3] == ["docker", "inspect", "--format"]:
            return subprocess.CompletedProcess(args, 0, IMAGE_ID + " true", "")
        if args[0:2] == ["docker", "exec"]:
            return proof(args)
        if args[0:2] == ["docker", "export"]:
            Path(args[3]).write_bytes(b"exported-rootfs")
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0:2] == ["docker", "import"]:
            assert "WORKDIR /app" in args
            assert any(item.startswith("CMD [") for item in args)
            assert args[-1].startswith("chat2api-rollback-api:reconstructed-")
            return subprocess.CompletedProcess(args, 0, NEW_BACKUP_ID, "")
        if args[0:3] == ["docker", "image", "inspect"] and args[-1].startswith("chat2api-rollback-api:reconstructed-"):
            return subprocess.CompletedProcess(args, 0, NEW_BACKUP_ID + "\n", "")
        if args[0:2] == ["docker", "run"]:
            if args[args.index("--entrypoint") + 1] == "python":
                assert NEW_BACKUP_ID in args
                return proof(args)
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0:2] == ["docker", "tag"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0:3] == ["docker", "image", "inspect"] and args[-1] == BACKUP_REF:
            return subprocess.CompletedProcess(args, 0, NEW_BACKUP_ID + "\n", "")
        if args[0:3] == ["docker", "image", "rm"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(args)

    result = recovery.ensure_image_available(
        IMAGE_ID,
        service="chat2api",
        release_version=VERSION,
        from_commit=COMMIT,
        container_id=CONTAINER_ID,
        backup_ref=BACKUP_REF,
        repo_dir=tmp_path,
        data_dir=tmp_path,
        run=run,
    )
    assert result == {"backup_image_id": NEW_BACKUP_ID, "source": "container-export"}
    assert any(args[0:2] == ["docker", "export"] for args in calls)
    assert any(args[0:2] == ["docker", "import"] for args in calls)
    assert any(args[0:2] == ["docker", "run"] for args in calls)
    assert not list(tmp_path.glob(".chat2api-rollback-*.tar"))



def test_missing_renderer_image_is_reconstructed_with_renderer_dockerfile_and_volume(tmp_path):
    renderer_image_id = "sha256:" + "e" * 64
    backup_ref = recovery.BACKUP_REFERENCES["video-renderer"]
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[0:3] == ["docker", "image", "inspect"] and args[-1] == renderer_image_id:
            return subprocess.CompletedProcess(args, 1, "", "No such image")
        if args[0:3] == ["git", "-C", str(tmp_path)]:
            assert args[-1] == f"{COMMIT}:Dockerfile.video-renderer"
            return subprocess.CompletedProcess(args, 0, RENDERER_DOCKERFILE, "")
        if args[0:3] == ["docker", "inspect", "--format"]:
            return subprocess.CompletedProcess(args, 0, renderer_image_id + " true", "")
        if args[0:2] == ["docker", "export"]:
            Path(args[3]).write_bytes(b"renderer-rootfs")
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0:2] == ["docker", "import"]:
            assert 'VOLUME ["/var/lib/chat2api/video-generation"]' in args
            assert any(item.startswith("ENTRYPOINT [") for item in args)
            return subprocess.CompletedProcess(args, 0, NEW_BACKUP_ID, "")
        if args[0:3] == ["docker", "image", "inspect"] and args[-1].startswith("chat2api-rollback-renderer:reconstructed-"):
            return subprocess.CompletedProcess(args, 0, NEW_BACKUP_ID + "\n", "")
        if args[0:2] == ["docker", "run"]:
            assert "--network" in args and "none" in args
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0:2] == ["docker", "tag"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0:3] == ["docker", "image", "inspect"] and args[-1] == backup_ref:
            return subprocess.CompletedProcess(args, 0, NEW_BACKUP_ID + "\n", "")
        if args[0:3] == ["docker", "image", "rm"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(args)

    result = recovery.ensure_image_available(
        renderer_image_id,
        service="video-renderer",
        release_version=VERSION,
        from_commit=COMMIT,
        container_id=CONTAINER_ID,
        backup_ref=backup_ref,
        repo_dir=tmp_path,
        data_dir=tmp_path,
        run=run,
    )
    assert result == {"backup_image_id": NEW_BACKUP_ID, "source": "container-export"}
    assert any(args[0:2] == ["docker", "export"] for args in calls)
    assert any(args[0:2] == ["docker", "import"] for args in calls)

def test_container_identity_change_aborts_before_export_or_import(tmp_path):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[0:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(args, 1, "", "No such image")
        if args[0:3] == ["git", "-C", str(tmp_path)]:
            return subprocess.CompletedProcess(args, 0, API_DOCKERFILE, "")
        if args[0:3] == ["docker", "inspect", "--format"]:
            return subprocess.CompletedProcess(args, 0, "sha256:" + "f" * 64 + " true", "")
        raise AssertionError(args)

    with pytest.raises(recovery.ImageRecoveryError, match="identity changed"):
        recovery.ensure_image_available(
            IMAGE_ID,
            service="chat2api",
            release_version=VERSION,
            from_commit=COMMIT,
            container_id=CONTAINER_ID,
            backup_ref=BACKUP_REF,
            repo_dir=tmp_path,
            data_dir=tmp_path,
            run=run,
        )
    assert not any(args[0:2] in (["docker", "export"], ["docker", "import"]) for args in calls)


def test_rootfs_export_timeout_aborts_before_image_import(tmp_path):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[0:3] == ["docker", "image", "inspect"] and args[-1] == IMAGE_ID:
            return subprocess.CompletedProcess(args, 1, "", "No such image")
        if args[0:3] == ["git", "-C", str(tmp_path)]:
            return subprocess.CompletedProcess(args, 0, API_DOCKERFILE, "")
        if args[0:3] == ["docker", "inspect", "--format"]:
            return subprocess.CompletedProcess(args, 0, IMAGE_ID + " true", "")
        if args[0:2] == ["docker", "exec"]:
            return proof(args)
        if args[0:2] == ["docker", "export"]:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        raise AssertionError(args)

    with pytest.raises(recovery.ImageRecoveryError):
        recovery.ensure_image_available(
            IMAGE_ID,
            service="chat2api",
            release_version=VERSION,
            from_commit=COMMIT,
            container_id=CONTAINER_ID,
            backup_ref=BACKUP_REF,
            repo_dir=tmp_path,
            data_dir=tmp_path,
            run=run,
        )
    assert not any(args[0:2] == ["docker", "import"] for args in calls)


def test_unknown_backup_reference_is_rejected_before_docker_calls(tmp_path):
    with pytest.raises(recovery.ImageRecoveryError, match="backup reference"):
        recovery.ensure_image_available(
            IMAGE_ID,
            service="chat2api",
            release_version=VERSION,
            from_commit=COMMIT,
            container_id=CONTAINER_ID,
            backup_ref="attacker:latest",
            repo_dir=tmp_path,
            data_dir=tmp_path,
            run=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not run")),
        )

@pytest.mark.parametrize("stamp", [None, "valid", "corrupt", "symlink", "hardlink", "fifo", "oversized"])
def test_runtime_proof_script_refuses_untrusted_stamp(tmp_path, stamp):
    path = tmp_path / ".gptauto-runtime-sha"
    if stamp == "valid":
        path.write_text(COMMIT + "\n")
    elif stamp == "corrupt":
        path.write_text("not-a-sha")
    elif stamp == "symlink":
        target = tmp_path / "alias-target"
        target.write_text(COMMIT)
        path.symlink_to(target)
    elif stamp == "hardlink":
        target = tmp_path / "hardlink-target"
        target.write_text(COMMIT)
        os.link(target, path)
    elif stamp == "fifo":
        os.mkfifo(path)
    elif stamp == "oversized":
        path.write_text(COMMIT + " " * 1000)
    result = subprocess.run(
        [sys.executable, "-I", "-c", recovery.RUNTIME_PROOF_CODE.replace(
            "/app/.gptauto-runtime-sha", str(path),
        )],
        env=dict(os.environ, CHAT2API_BUILD_COMMIT=OLD_COMMIT),
        capture_output=True, text=True, timeout=5,
    )
    if stamp is None or stamp == "valid":
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {
            "sha": OLD_COMMIT if stamp is None else COMMIT,
            "source": "baked" if stamp is None else "stamp",
        }
    else:
        assert result.returncode != 0 and not result.stdout


@pytest.mark.parametrize("mode", ["success", "lost-stamp", "wrong-sha", "live-changed"])
def test_existing_stale_base_image_requires_exact_hotfix_rootfs(tmp_path, mode):
    calls = []
    exported = False

    def run(args, **kwargs):
        nonlocal exported
        calls.append(args)
        if args[:3] == ["docker", "inspect", "--format"]:
            return subprocess.CompletedProcess(args, 0, IMAGE_ID + " true", "")
        if args[:2] == ["docker", "exec"]:
            return proof(args, OLD_COMMIT if exported and mode == "live-changed" else COMMIT, "stamp")
        if args[:3] == ["docker", "image", "inspect"] and args[-1] == IMAGE_ID:
            return subprocess.CompletedProcess(args, 0, IMAGE_ID, "")
        if args[:2] == ["docker", "run"]:
            if args[args.index("--entrypoint") + 1] == "python":
                assert "--pull" in args and "never" in args
                assert "--network" in args and "none" in args and "--read-only" in args
                if IMAGE_ID in args:
                    return proof(args, OLD_COMMIT, "baked")
                assert NEW_BACKUP_ID in args
                if mode == "lost-stamp":
                    # Import config labels the snapshot with COMMIT, but a
                    # lost hotfix stamp does not establish recovered identity.
                    return proof(args, COMMIT, "baked")
                if mode == "wrong-sha":
                    return proof(args, OLD_COMMIT, "stamp")
                return proof(args, COMMIT, "stamp")
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[:3] == ["git", "-C", str(tmp_path)]:
            return subprocess.CompletedProcess(args, 0, API_DOCKERFILE, "")
        if args[:2] == ["docker", "export"]:
            exported = True
            Path(args[3]).write_bytes(b"hotfixed-rootfs")
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[:2] == ["docker", "import"]:
            return subprocess.CompletedProcess(args, 0, NEW_BACKUP_ID, "")
        if args[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(args, 0, NEW_BACKUP_ID, "")
        if args[:2] == ["docker", "tag"] or args[:3] == ["docker", "image", "rm"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(args)

    def recover():
        return recovery.ensure_image_available(
            IMAGE_ID, service="chat2api", release_version=VERSION, from_commit=COMMIT,
            container_id=CONTAINER_ID, backup_ref=BACKUP_REF, repo_dir=tmp_path,
            data_dir=tmp_path, run=run,
        )

    if mode == "success":
        assert recover() == {"backup_image_id": NEW_BACKUP_ID, "source": "container-export"}
        assert ["docker", "tag", NEW_BACKUP_ID, BACKUP_REF] in calls
        assert ["docker", "tag", IMAGE_ID, BACKUP_REF] not in calls
    else:
        with pytest.raises(recovery.ImageRecoveryError, match="runtime"):
            recover()
        assert not any(args[:2] == ["docker", "tag"] for args in calls)
        if mode == "live-changed":
            assert not any(args[:2] == ["docker", "import"] for args in calls)
    assert exported and not list(tmp_path.glob(".chat2api-rollback-*.tar"))


def test_live_commit_mismatch_is_rejected_before_tag_or_export(tmp_path):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[:3] == ["docker", "inspect", "--format"]:
            return subprocess.CompletedProcess(args, 0, IMAGE_ID + " true", "")
        if args[:2] == ["docker", "exec"]:
            return proof(args, OLD_COMMIT, "stamp")
        raise AssertionError(args)

    with pytest.raises(recovery.ImageRecoveryError, match="intended rollback commit"):
        recovery.ensure_image_available(
            IMAGE_ID, service="chat2api", release_version=VERSION, from_commit=COMMIT,
            container_id=CONTAINER_ID, backup_ref=BACKUP_REF, repo_dir=tmp_path,
            data_dir=tmp_path, run=run,
        )
    assert not any(args[:2] in (["docker", "tag"], ["docker", "export"]) for args in calls)
