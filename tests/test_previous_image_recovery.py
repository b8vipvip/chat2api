from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import chat2api_previous_image as recovery


IMAGE_ID = "sha256:" + "c" * 64
COMMIT = "e733ba8015fd6c25019fa3496f2acebd1331230a"
VERSION = "0.22.408"


def manifest(service="chat2api", *, commit=COMMIT, version=VERSION, platform="linux/amd64"):
    digest = "sha256:" + ("8" if service == "chat2api" else "6") * 64
    registry = recovery.IMAGE_REPOSITORIES[service]
    return {
        "repository": recovery.REPOSITORY,
        "source_commit": commit,
        "release": "v" + version,
        "platform": platform,
        "images": {
            service: {"digest": digest, "reference": registry + "@" + digest}
        },
    }


def response_for(payload):
    return io.BytesIO(json.dumps(payload).encode("utf-8"))


def test_existing_exact_image_is_reused_without_network_or_pull():
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, IMAGE_ID + "\n", "")

    def no_network(*args, **kwargs):
        raise AssertionError("manifest should not be fetched for an existing image")

    assert recovery.ensure_image_available(
        IMAGE_ID, service="chat2api", release_version=VERSION,
        from_commit=COMMIT, run=run, open_url=no_network,
    ) is None
    assert len(calls) == 1
    assert calls[0][-1] == IMAGE_ID


def test_missing_image_is_pulled_from_exact_previous_release_digest():
    payload = manifest()
    expected = payload["images"]["chat2api"]["reference"]
    calls = []
    urls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        if args[0:3] == ["docker", "image", "inspect"] and args[-1] == IMAGE_ID:
            return subprocess.CompletedProcess(args, 1, "", "No such image")
        if args[0:2] == ["docker", "pull"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0:3] == ["docker", "image", "inspect"] and args[-1] == expected:
            return subprocess.CompletedProcess(args, 0, IMAGE_ID + "\n", "")
        raise AssertionError(args)

    def open_url(request, timeout):
        urls.append((request.full_url, timeout))
        return response_for(payload)

    restored = recovery.ensure_image_available(
        IMAGE_ID, service="chat2api", release_version=VERSION,
        from_commit=COMMIT, run=run, open_url=open_url, pull_timeout=240,
    )
    assert restored == expected
    assert urls == [(recovery.RELEASE_ASSET.format(version=VERSION), 35)]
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
def test_invalid_previous_release_manifest_is_rejected_before_pull(bad_manifest):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 1, "", "No such image")

    with pytest.raises(recovery.ImageRecoveryError):
        recovery.ensure_image_available(
            IMAGE_ID, service="chat2api", release_version=VERSION,
            from_commit=COMMIT, run=run,
            open_url=lambda request, timeout: response_for(bad_manifest),
        )
    assert not any(args[0:2] == ["docker", "pull"] for args in calls)


def test_pulled_image_must_match_running_container_image_id():
    payload = manifest()
    expected = payload["images"]["chat2api"]["reference"]

    def run(args, **kwargs):
        if args[0:3] == ["docker", "image", "inspect"] and args[-1] == IMAGE_ID:
            return subprocess.CompletedProcess(args, 1, "", "No such image")
        if args[0:2] == ["docker", "pull"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[-1] == expected:
            return subprocess.CompletedProcess(args, 0, "sha256:" + "d" * 64, "")
        raise AssertionError(args)

    with pytest.raises(recovery.ImageRecoveryError, match="does not match"):
        recovery.ensure_image_available(
            IMAGE_ID, service="chat2api", release_version=VERSION,
            from_commit=COMMIT, run=run,
            open_url=lambda request, timeout: response_for(payload),
        )


def test_pull_timeout_fails_closed_before_any_container_mutation():
    payload = manifest()

    def run(args, **kwargs):
        if args[0:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(args, 1, "", "No such image")
        if args[0:2] == ["docker", "pull"]:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        raise AssertionError(args)

    with pytest.raises(recovery.ImageRecoveryError, match="bounded timeout"):
        recovery.ensure_image_available(
            IMAGE_ID, service="chat2api", release_version=VERSION,
            from_commit=COMMIT, run=run,
            open_url=lambda request, timeout: response_for(payload),
        )


def test_pull_timeout_cannot_be_configured_above_four_minutes():
    with pytest.raises(recovery.ImageRecoveryError, match="safe bound"):
        recovery.ensure_image_available(
            IMAGE_ID, service="chat2api", release_version=VERSION,
            from_commit=COMMIT, run=lambda *a, **k: None,
            open_url=lambda *a, **k: response_for(manifest()),
            pull_timeout=241,
        )
