from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("release_manifest_transport", ROOT / "scripts/chat2api_release_manifest_transport.py")
transport = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)
TAG = "v0.22.447"
SHA = "a" * 40
ASSET = b'{"fixture":"immutable-manifest"}'
ASSET_ID = 123


def metadata():
    return {
        "tag_name": TAG, "target_commitish": SHA, "draft": False, "prerelease": False,
        "assets": [{
            "name": "images.json", "id": ASSET_ID, "size": len(ASSET), "state": "uploaded",
            "digest": "sha256:" + hashlib.sha256(ASSET).hexdigest(),
            "url": f"{transport.API_ROOT}/releases/assets/{ASSET_ID}",
            "browser_download_url": f"{transport.PUBLIC_ROOT}/releases/download/{TAG}/images.json",
        }],
    }


def fake(meta, payload=ASSET):
    calls = []
    def read(url, *, accept, limit, asset):
        calls.append((url, accept, limit, asset))
        return payload if asset else json.dumps(meta).encode()
    return read, calls


def test_exact_public_asset_transport_uses_fixed_metadata_and_digest():
    read, calls = fake(metadata())
    assert transport.download_manifest(TAG, SHA, read=read) == ASSET
    assert calls == [
        (f"{transport.API_ROOT}/releases/tags/{TAG}", "application/vnd.github+json", transport.MAX_METADATA, False),
        (f"{transport.API_ROOT}/releases/assets/{ASSET_ID}", "application/octet-stream", len(ASSET), True),
    ]


@pytest.mark.parametrize("mutation", ["wrong_commit", "draft", "prerelease", "duplicate",
                                      "wrong_asset_url", "wrong_browser_url", "missing_digest",
                                      "negative_id", "oversize", "unfinished"])
def test_invalid_metadata_never_downloads_asset(mutation):
    meta = metadata()
    item = meta["assets"][0]
    if mutation == "wrong_commit": meta["target_commitish"] = "b" * 40
    elif mutation == "draft": meta["draft"] = True
    elif mutation == "prerelease": meta["prerelease"] = True
    elif mutation == "duplicate": meta["assets"].append(dict(item))
    elif mutation == "wrong_asset_url": item["url"] = "https://example.invalid/arbitrary"
    elif mutation == "wrong_browser_url": item["browser_download_url"] = "https://example.invalid/arbitrary"
    elif mutation == "missing_digest": item.pop("digest")
    elif mutation == "negative_id": item["id"] = -1
    elif mutation == "oversize": item["size"] = transport.MAX_MANIFEST + 1
    elif mutation == "unfinished": item["state"] = "starter"
    read, calls = fake(meta)
    with pytest.raises(transport.InvalidEvidence):
        transport.download_manifest(TAG, SHA, read=read)
    assert len(calls) == 1 and calls[0][-1] is False


@pytest.mark.parametrize("payload",[b"bad", b"x"*len(ASSET)])
def test_wrong_asset_size_or_digest_is_not_returned(payload):
    read, calls = fake(metadata(), payload)
    with pytest.raises(transport.InvalidEvidence):
        transport.download_manifest(TAG, SHA, read=read)
    assert len(calls) == 2


def test_redirects_are_restricted_and_never_send_authentication():
    import urllib.request
    request = urllib.request.Request(transport.API_ROOT + "/releases/assets/123")
    for url in ("http://release-assets.githubusercontent.com/a", "https://example.invalid/x",
                "https://release-assets.githubusercontent.com:444/a",
                "https://user@release-assets.githubusercontent.com/a"):
        with pytest.raises(transport.InvalidEvidence):
            transport._FixedRedirect(True).redirect_request(request, None, 302, "Found", {}, url)
    with pytest.raises(transport.InvalidEvidence):
        transport._FixedRedirect(False).redirect_request(request, None, 302, "Found", {},
                                                        "https://release-assets.githubusercontent.com/a")
    result = transport._FixedRedirect(True).redirect_request(request, None, 302, "Found", {},
                                                             "https://release-assets.githubusercontent.com/a")
    assert result.full_url == "https://release-assets.githubusercontent.com/a"
    assert not result.has_header("Authorization")
