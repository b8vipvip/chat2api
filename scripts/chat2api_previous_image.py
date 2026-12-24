#!/usr/bin/env python3
"""Pin the exact previous image or reconstruct a rollback image from a live container."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

REPOSITORY = "b8vipvip/chat2api"
PLATFORM = "linux/amd64"
RELEASE_ASSET = "https://github.com/b8vipvip/chat2api/releases/download/v{version}/images.json"
IMAGE_REPOSITORIES = {
    "chat2api": "ghcr.io/b8vipvip/chat2api",
    "video-renderer": "ghcr.io/b8vipvip/chat2api-video-renderer",
}
BACKUP_REFERENCES = {
    "chat2api": "chat2api-rollback-api:previous",
    "video-renderer": "chat2api-rollback-renderer:previous",
}
SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
CONTAINER_ID = re.compile(r"^[0-9a-f]{12,64}$")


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


def _run_docker(
    args: list[str], *, run: Callable[..., Any], timeout: int = 30
) -> Any:
    try:
        result = run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ImageRecoveryError("Docker command could not complete") from exc
    if getattr(result, "returncode", 1) != 0:
        detail = str(getattr(result, "stderr", "") or "").strip()
        raise ImageRecoveryError(detail[:500] or "Docker command failed")
    return result


def _inspect_image(image_ref: str, *, run: Callable[..., Any]) -> str:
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


def _curl_bytes(
    url: str, headers: list[str], *, curl_run: Callable[..., Any], timeout: int = 35
) -> bytes:
    command = [
        "curl", "--fail", "--silent", "--show-error", "--location",
        "--connect-timeout", "10", "--max-time", str(timeout),
    ]
    for header in headers:
        command.extend(["-H", header])
    command.append(url)
    try:
        result = curl_run(
            command, capture_output=True, text=False, timeout=timeout + 5, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ImageRecoveryError("GHCR metadata request timed out") from exc
    if getattr(result, "returncode", 1) != 0:
        raise ImageRecoveryError("GHCR metadata request failed")
    payload = getattr(result, "stdout", b"") or b""
    return payload.encode() if isinstance(payload, str) else payload


def fetch_registry_config(
    reference: str,
    *,
    expected_image_id: str,
    curl_run: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    """Fetch and hash-verify the small OCI config blob without downloading image layers."""
    prefix = "ghcr.io/"
    if not reference.startswith(prefix) or "@" not in reference:
        raise ImageRecoveryError("previous image reference is not a GHCR digest")
    repository, manifest_digest = reference[len(prefix):].split("@", 1)
    if not SHA256.fullmatch(manifest_digest):
        raise ImageRecoveryError("previous image manifest digest is invalid")

    token_url = "https://ghcr.io/token?" + urlencode({
        "service": "ghcr.io",
        "scope": "repository:" + repository + ":pull",
    })
    common_headers = ["User-Agent: docker/27.0.3"]
    token_raw = _curl_bytes(
        token_url, common_headers + ["Accept: application/json"], curl_run=curl_run
    )
    try:
        token_data = json.loads(token_raw)
        token = token_data.get("token") or token_data.get("access_token")
    except (ValueError, AttributeError) as exc:
        raise ImageRecoveryError("GHCR token response is invalid") from exc
    if not isinstance(token, str) or not token:
        raise ImageRecoveryError("GHCR did not issue a pull token")

    auth_headers = common_headers + ["Authorization: Bearer " + token]
    index_raw = _curl_bytes(
        f"https://ghcr.io/v2/{repository}/manifests/{manifest_digest}",
        auth_headers + [
            "Accept: application/vnd.oci.image.index.v1+json, "
            "application/vnd.docker.distribution.manifest.list.v2+json, "
            "application/vnd.oci.image.manifest.v1+json, "
            "application/vnd.docker.distribution.manifest.v2+json"
        ],
        curl_run=curl_run,
    )
    if "sha256:" + hashlib.sha256(index_raw).hexdigest() != manifest_digest:
        raise ImageRecoveryError("GHCR manifest bytes do not match the release digest")
    try:
        manifest = json.loads(index_raw)
    except ValueError as exc:
        raise ImageRecoveryError("GHCR manifest JSON is invalid") from exc

    if isinstance(manifest.get("manifests"), list):
        matches = [
            item for item in manifest["manifests"]
            if item.get("platform", {}).get("os") == "linux"
            and item.get("platform", {}).get("architecture") == "amd64"
        ]
        if len(matches) != 1 or not SHA256.fullmatch(str(matches[0].get("digest", ""))):
            raise ImageRecoveryError("GHCR index has no unique linux/amd64 manifest")
        child_digest = matches[0]["digest"]
        child_raw = _curl_bytes(
            f"https://ghcr.io/v2/{repository}/manifests/{child_digest}",
            auth_headers + [
                "Accept: application/vnd.oci.image.manifest.v1+json, "
                "application/vnd.docker.distribution.manifest.v2+json"
            ],
            curl_run=curl_run,
        )
        if "sha256:" + hashlib.sha256(child_raw).hexdigest() != child_digest:
            raise ImageRecoveryError("GHCR platform manifest digest mismatch")
        manifest = json.loads(child_raw)

    config_digest = manifest.get("config", {}).get("digest")
    if not isinstance(config_digest, str) or not SHA256.fullmatch(config_digest):
        raise ImageRecoveryError("GHCR image config digest is invalid")
    if config_digest != expected_image_id:
        raise ImageRecoveryError("GHCR image config ID does not match the running container")
    config_raw = _curl_bytes(
        f"https://ghcr.io/v2/{repository}/blobs/{config_digest}",
        auth_headers,
        curl_run=curl_run,
    )
    if "sha256:" + hashlib.sha256(config_raw).hexdigest() != config_digest:
        raise ImageRecoveryError("GHCR image config bytes do not match its digest")
    try:
        config = json.loads(config_raw)
    except ValueError as exc:
        raise ImageRecoveryError("GHCR image config JSON is invalid") from exc
    if not isinstance(config, dict) or not isinstance(config.get("config"), dict):
        raise ImageRecoveryError("GHCR image config has no runtime configuration")
    return config


def _duration(ns: int) -> str:
    if ns % 1_000_000_000 == 0:
        return f"{ns // 1_000_000_000}s"
    if ns % 1_000_000 == 0:
        return f"{ns // 1_000_000}ms"
    return f"{ns}ns"


def docker_import_changes(image_config: dict[str, Any]) -> list[str]:
    """Translate OCI runtime config into supported docker import --change directives."""
    changes: list[str] = []
    for item in image_config.get("Env") or []:
        if isinstance(item, str) and "=" in item:
            key, value = item.split("=", 1)
            changes.append("ENV " + key + "=" + json.dumps(value, ensure_ascii=False))
    if image_config.get("WorkingDir"):
        changes.append("WORKDIR " + image_config["WorkingDir"])
    if image_config.get("User"):
        changes.append("USER " + image_config["User"])
    for port in sorted((image_config.get("ExposedPorts") or {}).keys()):
        changes.append("EXPOSE " + port)
    volumes = sorted((image_config.get("Volumes") or {}).keys())
    if volumes:
        changes.append("VOLUME " + json.dumps(volumes))
    for key, value in sorted((image_config.get("Labels") or {}).items()):
        changes.append("LABEL " + key + "=" + json.dumps(str(value), ensure_ascii=False))
    if image_config.get("Entrypoint") is not None:
        changes.append("ENTRYPOINT " + json.dumps(image_config["Entrypoint"], ensure_ascii=False))
    if image_config.get("Cmd") is not None:
        changes.append("CMD " + json.dumps(image_config["Cmd"], ensure_ascii=False))
    if image_config.get("StopSignal"):
        changes.append("STOPSIGNAL " + image_config["StopSignal"])
    for instruction in image_config.get("OnBuild") or []:
        if isinstance(instruction, str):
            changes.append("ONBUILD " + instruction)
    health = image_config.get("Healthcheck")
    if isinstance(health, dict):
        test = health.get("Test") or []
        if test == ["NONE"]:
            changes.append("HEALTHCHECK NONE")
        elif test:
            options = []
            for key, flag in (
                ("Interval", "--interval"),
                ("Timeout", "--timeout"),
                ("StartPeriod", "--start-period"),
                ("StartInterval", "--start-interval"),
            ):
                value = health.get(key)
                if isinstance(value, int) and value > 0:
                    options.append(flag + "=" + _duration(value))
            retries = health.get("Retries")
            if isinstance(retries, int) and retries > 0:
                options.append("--retries=" + str(retries))
            if test[0] == "CMD-SHELL" and len(test) > 1:
                command = "CMD-SHELL " + test[1]
            elif test[0] == "CMD" and len(test) > 1:
                command = "CMD " + json.dumps(test[1:], ensure_ascii=False)
            else:
                command = "CMD " + json.dumps(test, ensure_ascii=False)
            changes.append("HEALTHCHECK " + " ".join(options + [command]))
    return changes


def recover_from_container_export(
    container_id: str,
    *,
    image_id: str,
    backup_ref: str,
    service: str,
    config: dict[str, Any],
    data_dir: str | Path,
    run: Callable[..., Any] = subprocess.run,
    export_timeout: int = 180,
) -> str:
    if not CONTAINER_ID.fullmatch(container_id):
        raise ImageRecoveryError("running container ID is invalid")
    inspect = _run_docker(
        ["docker", "inspect", "--format", "{{.Image}} {{.State.Running}}", container_id],
        run=run,
    )
    fields = str(inspect.stdout or "").strip().split()
    if len(fields) != 2 or fields[0] != image_id or fields[1].lower() != "true":
        raise ImageRecoveryError("running container identity changed before rootfs export")

    data_path = Path(data_dir)
    data_path.mkdir(parents=True, exist_ok=True)
    fd, tar_path = tempfile.mkstemp(
        prefix=f".chat2api-rollback-{service}-", suffix=".tar", dir=data_path
    )
    os.close(fd)
    try:
        _run_docker(
            ["docker", "export", "--output", tar_path, container_id],
            run=run,
            timeout=export_timeout,
        )
        changes = docker_import_changes(config.get("config") or {})
        command = ["docker", "import"]
        for change in changes:
            command.extend(["--change", change])
        command.extend([tar_path, backup_ref])
        _run_docker(command, run=run, timeout=240)
        backup_id = _inspect_image(backup_ref, run=run)
        if not SHA256.fullmatch(backup_id):
            raise ImageRecoveryError("reconstructed rollback image ID is invalid")
        if service == "chat2api":
            _run_docker(
                [
                    "docker", "run", "--rm", "--network", "none",
                    "--entrypoint", "python", backup_ref,
                    "-c", "import app.entry",
                ],
                run=run,
                timeout=60,
            )
        return backup_id
    except Exception:
        try:
            run(
                ["docker", "image", "rm", backup_ref],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except Exception:
            pass
        raise
    finally:
        try:
            os.unlink(tar_path)
        except OSError:
            pass


def ensure_image_available(
    image_id: str,
    *,
    service: str,
    release_version: str,
    from_commit: str,
    container_id: str,
    backup_ref: str,
    data_dir: str | Path,
    run: Callable[..., Any] = subprocess.run,
    open_url: Callable[..., Any] = urlopen,
    curl_run: Callable[..., Any] = subprocess.run,
    pull_timeout: int = 240,
    export_timeout: int = 180,
) -> dict[str, str]:
    if not isinstance(image_id, str) or not SHA256.fullmatch(image_id):
        raise ImageRecoveryError("running container image ID is invalid")
    if service not in IMAGE_REPOSITORIES or backup_ref != BACKUP_REFERENCES[service]:
        raise ImageRecoveryError("previous image service or backup reference is invalid")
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
        _run_docker(["docker", "tag", image_id, backup_ref], run=run)
        if _inspect_image(backup_ref, run=run) != image_id:
            raise ImageRecoveryError("local rollback tag does not preserve the previous image ID")
        return {"backup_image_id": image_id, "source": "local"}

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
    pull_error = ""
    try:
        pulled = run(
            ["docker", "pull", "--platform", PLATFORM, reference],
            capture_output=True,
            text=True,
            timeout=int(pull_timeout),
            check=False,
        )
        if getattr(pulled, "returncode", 1) == 0:
            pulled_id = _inspect_image(reference, run=run)
            if pulled_id != image_id:
                raise ImageRecoveryError(
                    "pulled previous release image ID does not match the running container"
                )
            _run_docker(["docker", "tag", image_id, backup_ref], run=run)
            if _inspect_image(backup_ref, run=run) != image_id:
                raise ImageRecoveryError("rollback tag does not preserve the pulled image ID")
            return {"backup_image_id": image_id, "source": "registry"}
        pull_error = "docker pull returned a non-zero exit status"
    except subprocess.TimeoutExpired:
        pull_error = "docker pull exceeded the bounded timeout"
    except OSError:
        pull_error = "docker pull could not be started"

    # If large image layers cannot be fetched, recover the small OCI config blob
    # and the still-running container's mounted rootfs. Volumes are not exported.
    try:
        config = fetch_registry_config(
            reference, expected_image_id=image_id, curl_run=curl_run
        )
    except ImageRecoveryError as exc:
        raise ImageRecoveryError(
            pull_error + "; exact OCI config could not be verified for rootfs recovery"
        ) from exc
    backup_id = recover_from_container_export(
        container_id,
        image_id=image_id,
        backup_ref=backup_ref,
        service=service,
        config=config,
        data_dir=data_dir,
        run=run,
        export_timeout=export_timeout,
    )
    return {"backup_image_id": backup_id, "source": "container-export"}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--service", choices=tuple(IMAGE_REPOSITORIES), required=True)
    parser.add_argument("--release-version", required=True)
    parser.add_argument("--from-commit", required=True)
    parser.add_argument("--container-id", required=True)
    parser.add_argument("--backup-ref", required=True)
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--pull-timeout", type=int, default=240)
    parser.add_argument("--export-timeout", type=int, default=180)
    args = parser.parse_args()
    try:
        result = ensure_image_available(
            args.image_id,
            service=args.service,
            release_version=args.release_version,
            from_commit=args.from_commit,
            container_id=args.container_id,
            backup_ref=args.backup_ref,
            data_dir=args.data_dir,
            pull_timeout=args.pull_timeout,
            export_timeout=args.export_timeout,
        )
    except ImageRecoveryError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result | {"available": True}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
