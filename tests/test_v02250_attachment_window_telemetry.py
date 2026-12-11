from __future__ import annotations

from pathlib import Path

from fastapi.responses import Response

from app.runtime_contract import RELEASE_VERSION as CURRENT_RELEASE_VERSION
from app.attachment_download_v82_patch import attachment_download_headers
from app.runtime_contract import CHROME_BRIDGE_BUNDLE_VERSION, SERVER_RUNTIME_VERSION, version_contract_payload
from fastapi import FastAPI


ROOT = Path(__file__).resolve().parents[1]


def text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_unicode_attachment_headers_are_http_safe_and_keep_extension() -> None:
    headers = attachment_download_headers("视觉测试图片-中文.png")
    for value in headers.values():
        value.encode("latin-1")
    response = Response(b"png", media_type="image/png", headers=headers)
    assert response.headers["x-chat2api-attachment-revision"] == "83"
    assert response.headers["x-chat2api-filename-encoding"] == "percent-utf8"
    assert response.headers["x-chat2api-filename"].endswith(".png")
    assert "%" in response.headers["x-chat2api-filename"]
    assert "filename*=UTF-8''" in response.headers["content-disposition"]
    assert 'filename="attachment.png"' in response.headers["content-disposition"]


def test_extension_download_route_is_replaced_by_v82_boundary() -> None:
    source = text("app/attachment_download_v82_patch.py")
    entry = text("app/entry.py")
    assert '_EXTENSION_FILE_PATH = "/api/extensions/files/{file_id}"' in source
    assert "app.router.routes[:]" in source
    assert "X-Chat2API-Filename-Encoding" in source
    assert "install_attachment_download_v82_patch(app)" in entry


def test_worker_window_denominator_never_falls_back_to_concurrency_limit() -> None:
    source = text("app/admin_extension_columns.js")
    assert "function truthByClient(payload)" in source
    assert "current_window_count" in source
    assert "liveVerified" in source
    assert 'data-chat2api-live-current-window-count="1"' in source
    occupancy = source.split("function occupancy(row, info = null)", 1)[1].split("function workerActions", 1)[0]
    assert "limit_units" not in occupancy
    assert "max_concurrency" not in occupancy
    assert "currentKnown" in occupancy
    assert "#22c55e" in occupancy


def test_runtime_identity_and_v82_features_are_current() -> None:
    assert SERVER_RUNTIME_VERSION
    assert CHROME_BRIDGE_BUNDLE_VERSION == CURRENT_RELEASE_VERSION
    payload = version_contract_payload(FastAPI(version=SERVER_RUNTIME_VERSION))
    assert payload["server"]["runtime_version"] == SERVER_RUNTIME_VERSION
    assert payload["features"]["unicode_attachment_download_v82"] is True
    assert payload["features"]["worker_live_window_count_v82"] is True
    assert payload["features"]["runtime_version_observability_v82"] is True
    runtime_source = text("app/runtime_contract.py")
    assert 'payload["server_version"] = SERVER_RUNTIME_VERSION' in runtime_source
    assert 'payload["server_version"] = PATCH_VERSION' not in text("app/v21_1_patch.py")
