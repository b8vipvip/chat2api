"""Validate release image metadata before any production container mutation."""
import json
import re
import sys

REPOSITORY = "b8vipvip/chat2api"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")


def validate_manifest(payload, commit, release):
    if not COMMIT.fullmatch(commit):
        raise ValueError("invalid expected commit")
    if not isinstance(payload, dict):
        raise ValueError("invalid manifest")
    if (payload.get("repository") != REPOSITORY
            or payload.get("source_commit") != commit
            or payload.get("release") != release
            or payload.get("platform") != "linux/amd64"):
        raise ValueError("manifest identity mismatch")
    images = payload.get("images")
    if not isinstance(images, dict) or set(images) != {"chat2api", "video-renderer"}:
        raise ValueError("invalid image set")
    refs = {}
    for service, suffix in (("chat2api", ""), ("video-renderer", "-video-renderer")):
        item = images[service]
        if not isinstance(item, dict):
            raise ValueError("invalid image metadata")
        digest = item.get("digest")
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError("invalid digest")
        expected = f"ghcr.io/{REPOSITORY}{suffix}@{digest}"
        if item.get("reference") != expected:
            raise ValueError("image reference mismatch")
        refs[service] = expected
    return refs


def main():
    if len(sys.argv) != 4:
        raise SystemExit("usage: chat2api_image_manifest.py FILE COMMIT RELEASE")
    try:
        with open(sys.argv[1], encoding="utf-8") as stream:
            payload = json.load(stream)
        print(json.dumps(validate_manifest(payload, sys.argv[2], sys.argv[3])))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"image manifest rejected: {exc}") from exc


if __name__ == "__main__":
    main()
