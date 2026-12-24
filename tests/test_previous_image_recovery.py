from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import chat2api_previous_image as recovery


COMMIT = "e733ba8015fd6c25019fa3496f2acebd1331230a"
VERSION = "0.22.408"
CONTAINER_ID = "0123456789abcdef"
BACKUP_REF = recovery.BACKUP_REFERENCES["chat2api"]
CONFIG = {
    "architecture": "amd64",
    "os": "linux",
    "config": {
        "WorkingDir": "/app",
        "Cmd": ["sh", "-c", "true"],
        "Env": ["PATH=/usr/local/bin:/usr/bin:/bin", "PYTHONUNBUFFERED=1"],
        "ExposedPorts": {"8765/tcp": {}},
    },
}
CONFIG_RAW = json.dumps(CONFIG, separators=(",", ":")).encode()
IMAGE_ID = "sha256:" + hashlib.sha256(CONFIG_RAW).hexdigest()
NEW_BACKUP_ID = "sha256:" + "d" * 64
CHILD_MANIFEST = {
    "schemaVersion": 2,
    "mediaType": "application/vnd.oci.image.manifest.v1+json",
    "config": {
        "mediaType": "application/vnd.oci.image.config.v1+json",
        "size": len(CONFIG_RAW),
        "digest": IMAGE_ID,
    },
    "layers": [],
}
CHILD_RAW = json.dumps(CHILD_MANIFEST, separators=(",", ":")).encode()
CHILD_DIGEST = "sha256:" + hashlib.sha256(CHILD_RAW).hexdigest()
INDEX = {
    "schemaVersion": 2,
    "mediaType": "application/vnd.oci.image.index.v1+json",
    "manifests": [{
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "size": len(CHILD_RAW),
        "digest": CHILD_DIGEST,
        "platform": {"architecture": "amd64", "os": "linux"},
    }],
}
INDEX_RAW = json.dumps(INDEX, separators=(",", ":")).encode()
INDEX_DIGEST = "sha256:" + hashlib.sha256(INDEX_RAW).hexdigest()


def manifest(service="chat2api", *, commit=COMMIT, version=VERSION, platform="linux/amd64"):
    registry = recovery.IMAGE_REPOSITORIES[service]
    return {
        "repository": recovery.REPOSITORY,
        "source_commit": commit,
        "release": "v" + version,
        "platform": platform,
        "images": {
            service: {"digest": INDEX_DIGEST, "reference": registry + "@" + INDEX_DIGEST}
        },
    }


def response_for(payload):
    return io.BytesIO(json.dumps(payload).encode("utf-8"))


def docker_run_existing(args, **kwargs):
    if args[0:3] == ["docker", "image", "inspect"] and args[-1] == IMAGE_ID:
        return subprocess.CompletedProcess(args, 0, IMAGE_ID + "\n", "")
    if args[0:2] == ["docker", "tag"]:
        return subprocess.CompletedProcess(args, 0, "", "")
    if args[0:3] == ["docker", "image", "inspect"] and args[-1] == BACKUP_REF:
        return subprocess.CompletedProcess(args, 0, IMAGE_ID + "\n", "")
    raise AssertionError(args)


def test_existing_exact_image_is_reused_and_tagged_without_network_or_pull(tmp_path):
    def no_network(*args, **kwargs):
        raise AssertionError("release metadata should not be fetched for an existing image")

    result = recovery.ensure_image_available(
        IMAGE_ID,
        service="chat2api",
        release_version=VERSION,
        from_commit=COMMIT,
        container_id=CONTAINER_ID,
        backup_ref=BACKUP_REF,
        data_dir=tmp_path,
        run=docker_run_existing,
        open_url=no_network,
    )
    assert result == {"backup_image_id": IMAGE_ID, "source": "local"}


def test_missing_image_is_pulled_from_exact_previous_release_digest(tmp_path):
    payload = manifest()
    expected = payload["images"]["chat2api"]["reference"]
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        if args[0:3] == ["docker", "image", "inspect"] and args[-1] == IMAGE_ID:
            return subprocess.CompletedProcess(args, 1, "", "No such image")
        if args[0:2] == ["docker", "pull"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0:3] == ["docker", "image", "inspect"] and args[-1] in (expected, BACKUP_REF):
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
        data_dir=tmp_path,
        run=run,
        open_url=lambda request, timeout: response_for(payload),
    )
    assert result == {"backup_image_id": IMAGE_ID, "source": "registry"}
    pull = next(item for item in calls if item[0][0:2] == ["docker", "pull"])
    assert pull[0] == ["docker", "pull", "--platform", "linux/amd64", expected]
    assert pull[1]["timeout"] == 240


@pytest.mark.parametrize("bad_manifest", [
    manifest(commit="0" * 40),
    manifest(version="0.22.407"),
    manifest(platform="linux/arm64"),
    {**manifest(), "repository": "attacker/repo"},
    {**manifest(), "images": {"chat2api": {
        "digest": "sha256:invalid",
        "reference": "ghcr.io/b8vipvip/chat2api@sha256:invalid",
    }}},
])
def test_invalid_previous_release_manifest_is_rejected_before_pull(bad_manifest, tmp_path):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 1, "", "No such image")

    with pytest.raises(recovery.ImageRecoveryError):
        recovery.ensure_image_available(
            IMAGE_ID,
            service="chat2api",
            release_version=VERSION,
            from_commit=COMMIT,
            container_id=CONTAINER_ID,
            backup_ref=BACKUP_REF,
            data_dir=tmp_path,
            run=run,
            open_url=lambda request, timeout: response_for(bad_manifest),
        )
    assert not any(args[0:2] == ["docker", "pull"] for args in calls)


def registry_curl_run(args, **kwargs):
    url = args[-1]
    if url.startswith("https://ghcr.io/token?"):
        payload = {"token": "test-public-pull-token"}
    elif url.endswith("/manifests/" + INDEX_DIGEST):
        return subprocess.CompletedProcess(args, 0, INDEX_RAW, b"")
    elif url.endswith("/manifests/" + CHILD_DIGEST):
        return subprocess.CompletedProcess(args, 0, CHILD_RAW, b"")
    elif url.endswith("/blobs/" + IMAGE_ID):
        return subprocess.CompletedProcess(args, 0, CONFIG_RAW, b"")
    else:
        raise AssertionError(url)
    return subprocess.CompletedProcess(args, 0, json.dumps(payload).encode(), b"")


def test_pull_timeout_reconstructs_rollback_image_from_running_container_rootfs(tmp_path):
    payload = manifest()
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        if args[0:3] == ["docker", "image", "inspect"] and args[-1] == IMAGE_ID:
            return subprocess.CompletedProcess(args, 1, "", "No such image")
        if args[0:2] == ["docker", "pull"]:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        if args[0:3] == ["docker", "inspect", "--format"] and args[-1] == CONTAINER_ID:
            return subprocess.CompletedProcess(args, 0, IMAGE_ID + " true", "")
        if args[0:2] == ["docker", "export"]:
            tar_path = args[3]
            Path(tar_path).write_bytes(b"exported-rootfs")
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0:2] == ["docker", "import"]:
            return subprocess.CompletedProcess(args, 0, NEW_BACKUP_ID, "")
        if args[0:3] == ["docker", "image", "inspect"] and args[-1] == BACKUP_REF:
            return subprocess.CompletedProcess(args, 0, NEW_BACKUP_ID + "\n", "")
        if args[0:2] == ["docker", "run"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(args)

    result = recovery.ensure_image_available(
        IMAGE_ID,
        service="chat2api",
        release_version=VERSION,
        from_commit=COMMIT,
        container_id=CONTAINER_ID,
        backup_ref=BACKUP_REF,
        data_dir=tmp_path,
        run=run,
        open_url=lambda request, timeout: response_for(payload),
        curl_run=registry_curl_run,
    )
    assert result == {"backup_image_id": NEW_BACKUP_ID, "source": "container-export"}
    export = next(args for args, _ in calls if args[0:2] == ["docker", "export"])
    assert export[-1] == CONTAINER_ID
    imported = next(args for args, _ in calls if args[0:2] == ["docker", "import"])
    assert "--change" in imported
    assert "WORKDIR /app" in imported
    assert any(value.startswith("CMD ") for value in imported)
    assert not list(tmp_path.glob("*.tar"))


def test_pulled_image_must_match_running_container_image_id(tmp_path):
    payload = manifest()
    expected = payload["images"]["chat2api"]["reference"]

    def run(args, **kwargs):
        if args[0:3] == ["docker", "image", "inspect"] and args[-1] == IMAGE_ID:
            return subprocess.CompletedProcess(args, 1, "", "No such image")
        if args[0:2] == ["docker", "pull"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[-1] == expected:
            return subprocess.CompletedProcess(args, 0, NEW_BACKUP_ID, "")
        raise AssertionError(args)

    with pytest.raises(recovery.ImageRecoveryError, match="does not match"):
        recovery.ensure_image_available(
            IMAGE_ID,
            service="chat2api",
            release_version=VERSION,
            from_commit=COMMIT,
            container_id=CONTAINER_ID,
            backup_ref=BACKUP_REF,
            data_dir=tmp_path,
            run=run,
            open_url=lambda request, timeout: response_for(payload),
        )


def test_pull_timeout_cannot_be_configured_above_four_minutes(tmp_path):
    with pytest.raises(recovery.ImageRecoveryError, match="safe bound"):
        recovery.ensure_image_available(
            IMAGE_ID,
            service="chat2api",
            release_version=VERSION,
            from_commit=COMMIT,
            container_id=CONTAINER_ID,
            backup_ref=BACKUP_REF,
            data_dir=tmp_path,
            run=lambda *a, **k: None,
            open_url=lambda *a, **k: response_for(manifest()),
            pull_timeout=241,
        )
