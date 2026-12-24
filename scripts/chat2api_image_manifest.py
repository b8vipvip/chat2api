"""Validate release image metadata before any production container mutation."""
import json
import re
import sys
import subprocess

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



def pull_verified_images(payload, commit, release, run=subprocess.run):
    """Pull both immutable references without changing Compose or running containers."""
    refs = validate_manifest(payload, commit, release)
    verified = {}
    for service, reference in refs.items():
        run(["docker", "pull", "--platform", "linux/amd64", reference],
            check=True, timeout=240, stdout=sys.stderr)
        result = run(["docker", "image", "inspect", reference],
                     check=True, timeout=30, capture_output=True, text=True)
        records = json.loads(result.stdout)
        if not isinstance(records, list) or len(records) != 1:
            raise ValueError("unexpected Docker inspect result")
        record = records[0]
        labels = (record.get("Config") or {}).get("Labels") or {}
        if (record.get("Os") != "linux" or record.get("Architecture") != "amd64"
                or reference not in (record.get("RepoDigests") or [])
                or labels.get("org.opencontainers.image.revision") != commit
                or labels.get("org.opencontainers.image.source") != "https://github.com/" + REPOSITORY):
            raise ValueError(f"pulled image identity mismatch: {service}")
        image_id = record.get("Id")
        if not isinstance(image_id, str) or not DIGEST.fullmatch(image_id):
            raise ValueError("invalid local image ID")
        verified[service] = {"reference": reference, "id": image_id}
    return verified


def main():
    if len(sys.argv) not in (4, 5) or (len(sys.argv) == 5 and sys.argv[4] != "--pull"):
        raise SystemExit("usage: chat2api_image_manifest.py FILE COMMIT RELEASE [--pull]")
    try:
        with open(sys.argv[1], encoding="utf-8") as stream:
            payload = json.load(stream)
        operation = pull_verified_images if len(sys.argv) == 5 else validate_manifest
        print(json.dumps(operation(payload, sys.argv[2], sys.argv[3])))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"image manifest rejected: {exc}") from exc


if __name__ == "__main__":
    main()
