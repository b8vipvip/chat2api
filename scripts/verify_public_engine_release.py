"""Hosted-only acceptance of the real opt-in Engine path against official v0.22.418.

This is a fixed public, read-only release evidence lookup and two pulls into the
ephemeral CI runner. It never tags, starts containers, pushes, logs in, prunes,
or changes a release. It is intentionally not a production-network benchmark.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import time
from urllib.parse import parse_qs, urlsplit

from chat2api_image_manifest import (
    REPOSITORY,
    engine_pull_command,
    inspect_verified_image,
    pull_verified_images,
    pull_with_progress,
    validate_manifest,
)
from chat2api_release_state import manifest_hash, strict_json

SOURCE_SHA = "094e50f1d2d4e58833d4192d345268be05e473e7"
TAG = "v0.22.418"
RELEASE_ID = 498172359
ASSET_ID = 945192025
ASSET_SIZE = 667
ASSET_SHA = "sha256:2ddb8e03b5c3da7b616d3f314ee0ec98a320d0428b1c166f1648e6de98860ab2"
PUBLIC_API = "https://api.github.com/repos/" + REPOSITORY
PUBLIC_MANIFEST = f"https://github.com/{REPOSITORY}/releases/download/{TAG}/images.json"
ROOT = Path(__file__).resolve().parents[1]


def public_get(url, *, limit=1024 * 1024, metadata_token=""):
    # The ephemeral repository token may be used ONLY for fixed api.github.com
    # metadata GETs, never for redirects, asset downloads or the Docker daemon.
    metadata = url in (PUBLIC_API + "/releases/tags/" + TAG, PUBLIC_API + "/commits/" + TAG)
    if not metadata and url != PUBLIC_MANIFEST:
        raise ValueError("unexpected public evidence URL")
    args = ["curl", "--disable", "--noproxy", "*", "--proto", "=https",
            "--proto-redir", "=https", "--silent", "--show-error",
            "--fail", "--connect-timeout", "10", "--max-time", "45",
            "--max-filesize", str(limit)]
    config = b""
    if metadata:
        if not metadata_token:
            raise ValueError("missing scoped GitHub metadata token")
        # RFC 6750 bearer b64token includes dot (JWT), tilde, plus, slash
        # and optional padding. Reject any header/config injection characters.
        if not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", metadata_token):
            raise ValueError("unsupported character in scoped GitHub metadata token")
        # Header enters curl via stdin config, not process arguments/traceback.
        # Never follow a redirect for authenticated metadata.
        config = f'header = "Authorization: Bearer {metadata_token}"\n'.encode()
        args += ["--config", "-", "-H", "Accept: application/vnd.github+json"]
    else:
        args += ["--location", "-H", "Accept: application/octet-stream"]
    marker = b"\n__HTTP__"
    args += ["--write-out", "\\n__HTTP__%{http_code}:%header{x-ratelimit-remaining}\\n", url]
    result = subprocess.run(args, input=config, check=False, timeout=50, capture_output=True)
    body, separator, trailer = result.stdout.rpartition(marker)
    matched = re.fullmatch(rb"([0-9]{3}):([0-9]*)\n", trailer) if separator else None
    status = matched.group(1).decode() if matched else "unknown"
    remaining = matched.group(2).decode() if matched else ""
    if result.returncode or status != "200":
        # Never include curl config, response body or raw stderr in logs.
        detail = f"HTTP {status}, curl exit {result.returncode}"
        if remaining:
            detail += f", rate remaining {remaining}"
        raise ValueError(f"official {'metadata' if metadata else 'asset'} GET failed: {detail}")
    if metadata:
        print(f"Official release metadata HTTP {status}, rate remaining {remaining or 'unreported'}", flush=True)
    return body

def verify_public_manifest(get=public_get):
    release = strict_json(get(PUBLIC_API + "/releases/tags/" + TAG))
    if (not isinstance(release, dict) or release.get("id") != RELEASE_ID
            or release.get("tag_name") != TAG or release.get("draft") is not False
            or release.get("prerelease") is not False or not release.get("published_at")):
        raise ValueError("expected official v0.22.418 release unavailable")
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise ValueError("invalid release assets")
    matched = [asset for asset in assets if isinstance(asset, dict) and asset.get("name") == "images.json"]
    if len(matched) != 1:
        raise ValueError("missing or duplicate official image manifest")
    asset = matched[0]
    if (asset.get("id") != ASSET_ID or asset.get("size") != ASSET_SIZE
            or asset.get("digest") != ASSET_SHA or asset.get("state") != "uploaded"
            or asset.get("browser_download_url") != PUBLIC_MANIFEST):
        raise ValueError("official manifest asset identity changed")
    tag = strict_json(get(PUBLIC_API + "/commits/" + TAG))
    if not isinstance(tag, dict) or tag.get("sha") != SOURCE_SHA:
        raise ValueError("official release tag no longer points to expected source")
    raw = get(PUBLIC_MANIFEST, limit=ASSET_SIZE)
    if len(raw) != ASSET_SIZE or "sha256:" + hashlib.sha256(raw).hexdigest() != ASSET_SHA:
        raise ValueError("downloaded manifest bytes do not match pinned official asset")
    if manifest_hash(raw, SOURCE_SHA, TAG) != ASSET_SHA:
        raise ValueError("invalid official manifest")
    payload = strict_json(raw)
    return payload, validate_manifest(payload, SOURCE_SHA, TAG)


def check_production_helper():
    # The draft may add this acceptance harness but must execute byte-identical
    # production helpers from the exact released source, not a test copy.
    for path in ("scripts/chat2api_image_manifest.py", "scripts/chat2api_release_state.py"):
        original = subprocess.check_output(["git", "show", f"{SOURCE_SHA}:{path}"], cwd=ROOT, timeout=10)
        if (ROOT / path).read_bytes() != original:
            raise ValueError(f"acceptance helper differs from released source: {path}")


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise SystemExit("acceptance only runs on a GitHub-hosted ephemeral runner")
    if os.environ.get("CHAT2API_UPDATE_ENGINE_PROGRESS") != "1":
        raise ValueError("the optional Engine path must be explicitly enabled for this test")
    config = os.environ.get("DOCKER_CONFIG")
    if not config or not Path(config).is_dir() or any(Path(config).iterdir()):
        raise ValueError("acceptance requires a fresh empty Docker configuration")
    check_production_helper()
    # Pop token before any Docker command or asset request; only the fixed
    # metadata client closure retains it in process memory.
    metadata_token = os.environ.pop("GITHUB_API_METADATA_TOKEN", "")
    def metadata_get(url, **kwargs):
        return public_get(url, metadata_token=metadata_token if url != PUBLIC_MANIFEST else "", **kwargs)
    payload, references = verify_public_manifest(metadata_get)
    # This also enforces the exact default local Unix socket and rejects
    # explicit Docker host/context/TLS/API overrides via production code.
    engine_pull_command(references["chat2api"])
    version = subprocess.check_output(
        ["docker", "version", "--format", "{{.Server.Version}} API={{.Server.APIVersion}}"],
        text=True, timeout=10,
    ).strip()
    print(f"Hosted daemon: {version}; expected released source: {SOURCE_SHA}", flush=True)
    print(f"Official public asset {ASSET_ID}: {ASSET_SIZE} bytes verified {ASSET_SHA}", flush=True)

    expected = {reference.rsplit("@", 1)[1] for reference in references.values()}
    for name, reference in references.items():
        # Never delete an existing image to force a cold pull. If present, this
        # runner cannot prove this particular acceptance criterion.
        existing = subprocess.run(["docker", "image", "inspect", reference],
                                  timeout=30, capture_output=True)
        if existing.returncode == 0:
            raise ValueError(f"hosted acceptance did not start without exact {name} image")
        print(f"{name}: exact reference absent before pull: {reference}", flush=True)

    completed = []
    elapsed = {}

    def observe_real_pull(args, **kwargs):
        # Wrap, do not replace, the real production pull implementation. Check
        # that the optional branch actually selected local Engine, not CLI.
        digest = kwargs.get("engine_digest")
        if set(kwargs) != {"engine_digest"} or digest not in expected or digest in completed:
            raise ValueError("unexpected or repeated acceptance pull")
        if args[:4] != ["curl", "--disable", "--unix-socket", "/var/run/docker.sock"]:
            raise ValueError("acceptance attempted a nonlocal Engine path")
        query = parse_qs(urlsplit(args[-1]).query)
        if query.get("platform") != ["linux/amd64"] or query.get("fromImage") not in [
            [reference] for reference in references.values() if reference.endswith("@" + digest)
        ]:
            raise ValueError("acceptance selected a different immutable reference")
        start = time.monotonic()
        print(f"Starting actual anonymous Engine pull for {digest} (idle=240s, hard=900s)", flush=True)
        pull_with_progress(args, **kwargs)
        completed.append(digest)
        elapsed[digest] = round(time.monotonic() - start, 2)

    verified = pull_verified_images(payload, SOURCE_SHA, TAG, pull=observe_real_pull)
    if len(completed) != 2 or set(completed) != expected or set(verified) != set(references):
        raise ValueError("both exact immutable references must have actual Engine pull evidence")
    for name, reference in references.items():
        # Production helper already inspected after the pull; recheck here to
        # explicitly prove the exact daemon image ID remains associated.
        if inspect_verified_image(name, reference, SOURCE_SHA) != verified[name]:
            raise ValueError(f"{name} identity changed after verified Engine pull")
    # Confirm the public identity did not change while the two bounded pulls ran.
    final_payload, final_references = verify_public_manifest(metadata_get)
    if final_payload != payload or final_references != references:
        raise ValueError("official release manifest changed during hosted acceptance")
    print(json.dumps({"source": SOURCE_SHA, "release": TAG, "manifest": ASSET_SHA,
                      "verified_public_images": verified, "engine_pull_seconds": elapsed}, sort_keys=True))
    print("Hosted Engine protocol and both immutable image identities verified; not a production throughput claim.")


if __name__ == "__main__":
    main()
