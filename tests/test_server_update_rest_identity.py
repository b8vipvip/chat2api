"""The existing REST fallback must report only validated main commit identity."""
import asyncio
from types import SimpleNamespace

from fastapi import FastAPI

import app.server_update_patch as update_patch


SHA = "a" * 40


def _fallback(monkeypatch, payload):
    requests = []

    class Client:
        def __init__(self, **kwargs):
            assert kwargs == {"timeout": 8.0, "follow_redirects": True}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def get(self, url, **_):
            requests.append(url)
            if url == update_patch.GITHUB_SMART_REFS:
                raise RuntimeError("fixture smart unavailable")
            assert url == update_patch.GITHUB_MAIN_API
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)

    monkeypatch.setattr(update_patch.httpx, "AsyncClient", Client)
    row = asyncio.run(update_patch._remote_main(FastAPI(), refresh=True))
    assert requests == [update_patch.GITHUB_SMART_REFS, update_patch.GITHUB_MAIN_API]
    return row


def test_rest_valid_sha_with_optional_missing_or_malformed_commit_metadata(monkeypatch):
    for commit in (None, {}, "invalid metadata", {"message": ""}, {"message": 12}):
        value = _fallback(monkeypatch, {"sha": SHA, "commit": commit})
        assert value["ok"] is True and value["sha"] == SHA
        assert value["short_sha"] == SHA[:12]
        assert value["message"] == "通过 GitHub REST API 检查 main"
        assert value["source"] == "github-rest-api"


def test_rest_rejects_unknown_commit_identity_even_if_message_present(monkeypatch):
    for bad in (None, "", "a" * 39, "g" * 40, 12, ["a" * 40], "A" * 40):
        value = _fallback(monkeypatch, {"sha": bad, "commit": {"message": "fixture"}})
        assert value["ok"] is False and value["sha"] == "" and value["short_sha"] == ""
        assert "valid main commit" in value["error"]


def test_rest_main_url_is_constructed_from_validated_sha(monkeypatch):
    value = _fallback(monkeypatch, {"sha": SHA, "commit": {"message": "normal"},
                                    "html_url": "https://example.invalid/unrelated"})
    assert value["ok"] is True
    assert value["url"] == f"https://github.com/{update_patch.GITHUB_REPOSITORY}/commit/{SHA}"
    assert value["message"] == "normal"


def test_rest_summary_is_bounded_and_invalid_response_remains_unavailable(monkeypatch):
    value = _fallback(monkeypatch, {"sha": SHA, "commit": {"message": "x" * 1000 + "\nsecond"}})
    assert value["ok"] is True and value["message"] == "x" * 240
    for payload in (None, [], "unrecognized"):
        value = _fallback(monkeypatch, payload)
        assert not value["ok"] and value["sha"] == ""
