import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from chat2api_image_manifest import validate_manifest

COMMIT = "a" * 40
TAG = "v1.0.0"


def manifest():
    images = {}
    for service, suffix, char in (("chat2api", "", "b"), ("video-renderer", "-video-renderer", "c")):
        digest = "sha256:" + char * 64
        images[service] = {"digest": digest, "reference": "ghcr.io/b8vipvip/chat2api" + suffix + "@" + digest}
    return {"repository": "b8vipvip/chat2api", "source_commit": COMMIT,
            "release": TAG, "platform": "linux/amd64", "images": images}


def test_valid_manifest():
    data = manifest()
    assert validate_manifest(data, COMMIT, TAG) == {
        key: value["reference"] for key, value in data["images"].items()
    }


@pytest.mark.parametrize("field,value", [
    ("repository", "other/chat2api"), ("source_commit", "b" * 40),
    ("release", "latest"), ("platform", "linux/arm64"), ("images", {}),
])
def test_reject_identity_mismatch(field, value):
    data = manifest()
    data[field] = value
    with pytest.raises(ValueError):
        validate_manifest(data, COMMIT, TAG)


@pytest.mark.parametrize("field,value", [
    ("digest", "sha256:short"), ("digest", None),
    ("reference", "ghcr.io/b8vipvip/chat2api:latest"),
    ("reference", "evil.example/chat2api@sha256:" + "b" * 64),
])
def test_reject_invalid_image(field, value):
    data = manifest()
    data["images"]["chat2api"][field] = value
    with pytest.raises(ValueError):
        validate_manifest(data, COMMIT, TAG)


@pytest.mark.parametrize("bad_field", [None, "Architecture", "RepoDigests", "revision", "source"])
def test_pull_preflight(bad_field):
    import json
    from types import SimpleNamespace
    from chat2api_image_manifest import pull_verified_images

    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if args[1] == "pull":
            return SimpleNamespace()
        record = {"Os": "linux", "Architecture": "amd64",
                  "RepoDigests": [args[-1]], "Id": "sha256:" + "d" * 64,
                  "Config": {"Labels": {
                      "org.opencontainers.image.revision": COMMIT,
                      "org.opencontainers.image.source": "https://github.com/b8vipvip/chat2api"}}}
        if bad_field in ("revision", "source"):
            record["Config"]["Labels"]["org.opencontainers.image." + bad_field] = "wrong"
        elif bad_field:
            record[bad_field] = "arm64" if bad_field == "Architecture" else []
        return SimpleNamespace(stdout=json.dumps([record]))

    if bad_field:
        with pytest.raises(ValueError):
            pull_verified_images(manifest(), COMMIT, TAG, run=run)
    else:
        assert len(pull_verified_images(manifest(), COMMIT, TAG, run=run)) == 2
        assert len(calls) == 4
    assert all(args[1] in ("pull", "image") for args in calls)


def test_pull_failure_stops_preflight():
    import subprocess
    from chat2api_image_manifest import pull_verified_images

    def run(args, **kwargs):
        raise subprocess.CalledProcessError(1, args)

    with pytest.raises(subprocess.CalledProcessError):
        pull_verified_images(manifest(), COMMIT, TAG, run=run)


def test_reject_renderer_digest_mismatch():
    data = manifest()
    data["images"]["video-renderer"]["reference"] = data["images"]["chat2api"]["reference"]
    with pytest.raises(ValueError):
        validate_manifest(data, COMMIT, TAG)


def test_pull_timeout_is_bounded_before_local_build_fallback():
    import subprocess
    from chat2api_image_manifest import pull_verified_images

    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        if args[1] == "pull":
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        raise AssertionError("image inspection must not run after a pull timeout")

    with pytest.raises(subprocess.TimeoutExpired):
        pull_verified_images(manifest(), COMMIT, TAG, run=run)

    assert len(calls) == 1
    assert calls[0][0][1] == "pull"
    assert calls[0][1]["timeout"] == 240
