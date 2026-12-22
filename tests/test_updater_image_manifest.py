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
