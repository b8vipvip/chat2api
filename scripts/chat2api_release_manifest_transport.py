#!/usr/bin/env python3
"""Bounded public GitHub release-asset transport. No credentials or arbitrary endpoints."""
from __future__ import annotations

import hashlib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API_ROOT = "https://api.github.com/repos/b8vipvip/chat2api"
PUBLIC_ROOT = "https://github.com/b8vipvip/chat2api"
MAX_METADATA = 65536
MAX_MANIFEST = 4096


class InvalidEvidence(ValueError):
    pass


def _valid_https(url: str, hosts: set[str]) -> bool:
    try:
        value = urllib.parse.urlsplit(url)
        return (value.scheme == "https" and value.hostname in hosts
                and value.port in (None, 443) and value.username is None and value.password is None)
    except ValueError:
        return False


class _FixedRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, asset: bool) -> None:
        self.asset = asset

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not self.asset or not _valid_https(newurl, {"release-assets.githubusercontent.com"}):
            raise InvalidEvidence("unexpected redirect destination")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read_public(url: str, *, accept: str, limit: int, asset: bool) -> bytes:
    if not _valid_https(url, {"api.github.com"}) or not url.startswith(API_ROOT + "/"):
        raise InvalidEvidence("unexpected API endpoint")
    opener = urllib.request.build_opener(_FixedRedirect(asset))
    # Intentionally no Authorization header. The asset is public.
    request = urllib.request.Request(url, headers={
        "Accept": accept,
        "User-Agent": "chat2api-release-manifest",
    })
    with opener.open(request, timeout=8) as response:
        hosts = {"api.github.com", "release-assets.githubusercontent.com"} if asset else {"api.github.com"}
        if response.status != 200 or not _valid_https(response.geturl(), hosts):
            raise InvalidEvidence("invalid release response")
        data = response.read(limit + 1)
        if len(data) > limit:
            raise InvalidEvidence("release response exceeds bound")
        return data


def download_manifest(tag: str, commit: str, *, read=_read_public) -> bytes:
    if not re.fullmatch(r"v[0-9]+[.][0-9]+[.][0-9]+", tag) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise InvalidEvidence("invalid expected release identity")
    try:
        metadata = json.loads(read(
            f"{API_ROOT}/releases/tags/{tag}", accept="application/vnd.github+json",
            limit=MAX_METADATA, asset=False,
        ))
    except (ValueError, UnicodeError, RecursionError) as error:
        raise InvalidEvidence("invalid release metadata") from error
    if not isinstance(metadata, dict) or (
        metadata.get("tag_name") != tag or metadata.get("target_commitish") != commit
        or metadata.get("draft") is not False or metadata.get("prerelease") is not False
        or not isinstance(metadata.get("assets"), list)
    ):
        raise InvalidEvidence("release metadata identity mismatch")
    matches = [item for item in metadata["assets"] if isinstance(item, dict) and item.get("name") == "images.json"]
    if len(matches) != 1:
        raise InvalidEvidence("missing or ambiguous release manifest")
    item = matches[0]
    asset_id, size, digest = item.get("id"), item.get("size"), item.get("digest")
    if (type(asset_id) is not int or asset_id <= 0 or asset_id > 10**18
            or type(size) is not int or size < 1 or size > MAX_MANIFEST
            or not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
            or item.get("state") != "uploaded"
            or item.get("url") != f"{API_ROOT}/releases/assets/{asset_id}"
            or item.get("browser_download_url") != f"{PUBLIC_ROOT}/releases/download/{tag}/images.json"):
        raise InvalidEvidence("release asset metadata mismatch")
    payload = read(f"{API_ROOT}/releases/assets/{asset_id}",
                   accept="application/octet-stream", limit=size, asset=True)
    if len(payload) != size or hashlib.sha256(payload).hexdigest() != digest[7:]:
        raise InvalidEvidence("release asset digest or size mismatch")
    # The existing immutable manifest validator still checks its schema,
    # expected tag/commit, image refs, digests, platform and image labels.
    return payload


def main() -> int:
    if len(sys.argv) != 4:
        return 2
    tag, commit, output = sys.argv[1:]
    try:
        payload = download_manifest(tag, commit)
        Path(output).write_bytes(payload)
        return 0
    except InvalidEvidence as error:
        # Fixed error messages only, never show signed redirect URLs or payload.
        print(f"release manifest API invalid: {error}", file=sys.stderr)
        return 2
    except (OSError, urllib.error.URLError, TimeoutError):
        print("release manifest API unavailable", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
