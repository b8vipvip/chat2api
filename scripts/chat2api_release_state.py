"""Fail-closed classification and proof for serialized immutable releases."""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

from chat2api_image_manifest import COMMIT, DIGEST, validate_manifest

MAX_MANIFEST_BYTES = 65536
TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")


def strict_json(data):
    def unique(entries):
        value = {}
        for key, item in entries:
            if key in value:
                raise ValueError("duplicate JSON key")
            value[key] = item
        return value
    def nonfinite(_value):
        raise ValueError("nonfinite JSON value")
    return json.loads(data.decode("utf-8"), object_pairs_hook=unique, parse_constant=nonfinite)


def positive_id(value):
    return type(value) is int and value > 0


def classify_releases(pages, tag):
    """GitHub authenticated release list includes both published and draft releases."""
    if not isinstance(tag, str) or not TAG.fullmatch(tag):
        raise ValueError("invalid formal release tag")
    if not isinstance(pages, list) or not pages or any(not isinstance(page, list) for page in pages):
        raise ValueError("invalid paginated release response")
    releases = [release for page in pages for release in page]
    if any(not isinstance(release, dict) or not isinstance(release.get("tag_name"), str) for release in releases):
        raise ValueError("invalid release identity")
    matches = [release for release in releases if release["tag_name"] == tag]
    if not matches:
        return {"action": "create"}
    if len(matches) != 1:
        raise ValueError("ambiguous release tag")
    release = matches[0]
    if (not positive_id(release.get("id")) or type(release.get("draft")) is not bool
            or release.get("prerelease") is not False):
        raise ValueError("invalid formal release state")
    published = release.get("published_at")
    if release["draft"]:
        if published is not None:
            raise ValueError("inconsistent draft publication state")
        action = "resume"
    else:
        if not isinstance(published, str) or not published:
            raise ValueError("missing publication evidence")
        action = "reuse"
    assets = release.get("assets")
    if not isinstance(assets, list) or any(not isinstance(item, dict) for item in assets):
        raise ValueError("invalid release asset list")
    manifests = [item for item in assets if item.get("name") == "images.json"]
    if len(manifests) != 1:
        raise ValueError("missing or ambiguous immutable image manifest; refusing publication mutation")
    asset = manifests[0]
    if (not positive_id(asset.get("id")) or asset.get("state") != "uploaded"
            or type(asset.get("size")) is not int or not 0 < asset["size"] <= MAX_MANIFEST_BYTES):
        raise ValueError("incomplete immutable image manifest asset")
    digest = asset.get("digest")
    if digest is not None and (not isinstance(digest, str) or not DIGEST.fullmatch(digest)):
        raise ValueError("invalid GitHub asset digest")
    return {"action": action, "release_id": release["id"], "asset_id": asset["id"],
            "asset_size": asset["size"], "asset_digest": digest}


def manifest_hash(raw, sha, tag, plan=None):
    if not isinstance(sha, str) or not COMMIT.fullmatch(sha) or not TAG.fullmatch(tag):
        raise ValueError("invalid expected release identity")
    if not 0 < len(raw) <= MAX_MANIFEST_BYTES:
        raise ValueError("invalid manifest size")
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    if plan is not None:
        if (plan.get("action") not in {"reuse", "resume"} or len(raw) != plan.get("asset_size")
                or (plan.get("asset_digest") is not None and plan["asset_digest"] != digest)):
            raise ValueError("downloaded release asset does not match metadata")
    data = strict_json(raw)
    if not isinstance(data, dict) or set(data) != {"repository", "source_commit", "release", "platform", "images"}:
        raise ValueError("unexpected manifest schema")
    validate_manifest(data, sha, tag)
    if any(set(item) != {"reference", "digest"} for item in data["images"].values()):
        raise ValueError("unexpected image metadata schema")
    return digest


def main():
    op, *args = sys.argv[1:]
    try:
        if op == "inspect":
            file, tag = args
            print(json.dumps(classify_releases(strict_json(Path(file).read_bytes()), tag)))
        elif op == "manifest":
            file, sha, tag = args
            print(manifest_hash(Path(file).read_bytes(), sha, tag))
        elif op == "asset":
            file, plan, sha, tag = args
            print(manifest_hash(Path(file).read_bytes(), sha, tag, strict_json(Path(plan).read_bytes())))
        else:
            raise ValueError("unknown release proof operation")
    except (OSError, TypeError, ValueError) as exc:
        print(f"Release proof rejected: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
