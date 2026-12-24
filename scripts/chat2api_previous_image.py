#!/usr/bin/env python3
"""Restore a missing running-container image from its exact previous release digest.

This helper is host-updater-only. It never changes containers or Compose tags:
it only ensures that the exact image config ID already referenced by a running
container is available locally, so the updater can pin a durable rollback tag.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from typing import Any, Callable
from urllib.error import URLError
from urllib.request import Request, urlopen

REPOSITORY = "b8vipvip/chat2api"
PLATFORM = "linux/amd64"
RELEASE_ASSET = (
    "https://github.com/b8vipvip/chat2api/releases/download/"
    "v{version}/images.json"
)
IMAGE_REPOSITORIES = {
    "chat2api": "ghcr.io/b8vipvip/chat2api",
    "video-renderer": "ghcr.io/b8vipvip/chat2api-video-renderer",
}
SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
VERSION = re.compile(r"^[0-9]+\\.[0-9]+\\.[0-9]+$")


class ImageRecoveryError(RuntimeError):
    pass


def reference_from_manifest(
    manifest: Any, *, service: str, release_version: str, from_commit: str
) -> str:
    if service not in IMAGE_REPOSITORIES:
        raise ImageRecoveryError("unknown previous image service")
    if not VERSION.fullmatch(release_version):
        raise ImageRecoveryError("previous runtime release version is invalid")
    if not re.fullmatch(r"[0-9a-f]{40}", from_commit):
        raise ImageRecoveryError("previous source commit is invalid")
    if not isinstance(manifest, dict):
        raise ImageRecoveryError("previous release image manifest is not an object")
    if manifest.get("repository") != REPOSITORY:
        raise ImageRecoveryError("previous release manifest repository mismatch")
    if manifest.get("source_commit") != from_commit:
        raise ImageRecoveryError("previous release manifest source commit mismatch")
    if manifest.get("release") != "v" + release_version:
        raise ImageRecoveryError("previous release manifest tag mismatch")
    if manifest.get("platform") != PLATFORM:
        raise ImageRecoveryError("previous release manifest platform mismatch")
    images = manifest.get("images")
    image = images.get(service) if isinstance(images, dict) else None
    if not isinstance(image, dict):
        raise ImageRecoveryError("previous release manifest has no requested image")
    digest = image.get("digest")
    reference = image.get("reference")
    if not isinstance(digest, str) or not SHA256.fullmatch(digest):
        raise ImageRecoveryError("previous release image digest is invalid")
    expected = IMAGE_REPOSITORIES[service] + "@" + digest
    if reference != expected:
        raise ImageRecoveryError("previous release image reference does not match its digest")
    return expected


def _inspect_image(
    image_ref: str, *, run: Callable[..., Any]
) -> str:
    try:
        result = run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image_ref],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ImageRecoveryError("Docker image inspection failed") from exc
    if getattr(result, "returncode", 1) != 0:
        return ""
    return str(getattr(result, "stdout", "") or "").strip()


def ensure_image_available(
    image_id: str,
    *,
    service: str,
    release_version: str,
    from_commit: str,
    run: Callable[..., Any] = subprocess.run,
    open_url: Callable[..., Any] = urlopen,
    pull_timeout: int = 240,
) -> str | None:
    """Return the pulled release reference, or None if the exact image is local."""
    if not isinstance(image_id, str) or not SHA256.fullmatch(image_id):
        raise ImageRecoveryError("running container image ID is invalid")
    if service not in IMAGE_REPOSITORIES:
        raise ImageRecoveryError("unknown previous image service")
    if not VERSION.fullmatch(release_version):
        raise ImageRecoveryError("previous runtime release version is invalid")
    if not re.fullmatch(r"[0-9a-f]{40}", from_commit):
        raise ImageRecoveryError("previous source commit is invalid")
    if not 1 <= int(pull_timeout) <= 240:
        raise ImageRecoveryError("previous image pull timeout is outside the safe bound")

    local_id = _inspect_image(image_id, run=run)
    if local_id:
        if local_id != image_id:
            raise ImageRecoveryError("local image ID does not match running container")
        return None

    url = RELEASE_ASSET.format(version=release_version)
    request = Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "chat2api-previous-image-recovery/1",
        },
    )
    try:
        with open_url(request, timeout=35) as response:
            manifest = json.load(response)
    except (OSError, ValueError, URLError) as exc:
        raise ImageRecoveryError("could not fetch previous release image manifest") from exc

    reference = reference_from_manifest(
        manifest,
        service=service,
        release_version=release_version,
        from_commit=from_commit,
    )
    try:
        pulled = run(
            ["docker", "pull", "--platform", PLATFORM, reference],
            capture_output=True,
            text=True,
            timeout=int(pull_timeout),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ImageRecoveryError(
            "previous release image pull exceeded the bounded timeout"
        ) from exc
    except OSError as exc:
        raise ImageRecoveryError("could not start Docker image pull") from exc
    if getattr(pulled, "returncode", 1) != 0:
        raise ImageRecoveryError("previous release image pull failed")

    pulled_id = _inspect_image(reference, run=run)
    if pulled_id != image_id:
        raise ImageRecoveryError(
            "pulled previous release image ID does not match the running container"
        )
    return reference


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--service", choices=tuple(IMAGE_REPOSITORIES), required=True)
    parser.add_argument("--release-version", required=True)
    parser.add_argument("--from-commit", required=True)
    parser.add_argument("--pull-timeout", type=int, default=240)
    args = parser.parse_args()
    try:
        reference = ensure_image_available(
            args.image_id,
            service=args.service,
            release_version=args.release_version,
            from_commit=args.from_commit,
            pull_timeout=args.pull_timeout,
        )
    except ImageRecoveryError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps({
        "available": True,
        "restored": reference is not None,
        "reference": reference or "",
        "image_id": args.image_id,
    }, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
