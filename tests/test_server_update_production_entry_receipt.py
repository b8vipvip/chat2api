"""Verify image-preparation status through the composed production ASGI app."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def test_production_entry_server_update_receipts_are_authenticated_and_redacted(tmp_path: Path) -> None:
    repository_root = Path(__file__).resolve().parents[1]
    script = r"""
import json
from pathlib import Path
from app.entry import app
import app.server_update_patch as update
from app.runtime_contract import SERVER_RUNTIME_VERSION
from fastapi.testclient import TestClient

assert app.state.server_update_patch_installed is True
for path in ("/api/admin/server-update", "/api/admin/server-update/status"):
    matches = [route for route in app.routes if getattr(route, "path", None) == path
               and "GET" in (getattr(route, "methods", None) or set())]
    assert len(matches) == 1, (path, len(matches))

sha = "a" * 40
remote_sha = "b" * 40
api_id = "sha256:" + "1" * 64
renderer_id = "sha256:" + "2" * 64
api_ref = "ghcr.io/b8vipvip/chat2api@sha256:" + "3" * 64
renderer_ref = "ghcr.io/b8vipvip/chat2api-video-renderer@sha256:" + "4" * 64
private_receipt = {
    "source": "ghcr-verified",
    "images": {
        "chat2api": {"id": api_id, "reference": api_ref},
        "video-renderer": {"id": renderer_id, "reference": renderer_ref},
    },
}
deployment = {"commit": sha, "branch": "main", "repository": "b8vipvip/chat2api",
              "previous_commit": "c" * 40, "image_preparation": private_receipt}
data = Path(app.state.settings.data_dir)
data.mkdir(parents=True, exist_ok=True)
update._write_json_atomic(data / update.DEPLOYMENT_NAME, deployment)
update._write_json_atomic(data / update.UPDATER_MARKER_NAME,
                          {"installed": True, "mode": "systemd-path"})
calls = []

async def fake_remote(_app, *, refresh=False):
    # Avoid external GitHub access; actual entry, auth and serialization remain in use.
    calls.append(refresh)
    return {"ok": True, "sha": remote_sha, "short_sha": remote_sha[:12],
            "message": "synthetic remote", "url": "https://example.invalid/commit/" + remote_sha}

update._remote_main = fake_remote
update.active_runtime_code_sha = lambda: sha

status_path = data / update.UPDATE_STATUS_NAME
base_status = {"operation": "update", "request_id": "upd_" + "e" * 18,
               "target_commit": sha, "ci_status": "success",
               "rollback_result": "not_required", "rollback_succeeded": False,
               "image_preparation": private_receipt}
cases = [
    ("succeeded", "ghcr-verified", "ghcr-verified", "ghcr-verified", "ghcr-verified"),
    ("running", "ghcr-verified", "ghcr-verified", "ghcr-verified", ""),
    ("failed", "local-build-renderer-mirror-no-cache", "ghcr-verified",
     "local-build-renderer-mirror-no-cache", ""),
    ("succeeded", "local-build-cache", "local-build-cache", "local-build-cache", "local-build-cache"),
    ("succeeded", {"image": api_id}, renderer_ref, "", ""),
    ("succeeded", None, None, "", ""),
]

def assert_no_receipt(response):
    assert response.status_code == 200, response.text
    body = response.text
    for secret in (api_id, renderer_id, api_ref, renderer_ref, "image_preparation"):
        assert secret not in body, secret

with TestClient(app) as client:
    for url in ("/api/admin/server-update/status", "/api/admin/server-update?refresh=1"):
        denied = client.get(url)
        assert denied.status_code == 401, (url, denied.status_code, denied.text)
    assert not calls

    login = client.post(
        "/api/admin/auth/login",
        headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
        json={"username": "receipt-admin", "password": "receipt-test-password"},
    )
    assert login.status_code == 200, login.text

    for state, prepared, deployed, wanted_prepared, wanted_deployed in cases:
        raw = {**base_status, "status": state,
               "stage": "completed" if state == "succeeded" else "health",
               "percent": 100 if state == "succeeded" else 88}
        if prepared is not None:
            raw["prepared_image_source"] = prepared
        if deployed is not None:
            raw["deployed_image_source"] = deployed
        update._write_json_atomic(status_path, raw)
        status_response = client.get("/api/admin/server-update/status")
        overview_response = client.get("/api/admin/server-update?refresh=1")
        assert_no_receipt(status_response)
        assert_no_receipt(overview_response)
        status = status_response.json()
        overview = overview_response.json()
        # Composed middleware adds the server version to the standalone
        # response, but not to the nested overview status. Keep that contract.
        assert status["version"] == SERVER_RUNTIME_VERSION
        assert {key: value for key, value in status.items() if key != "version"} == overview["status"]
        assert status["status"] == state
        assert status["prepared_image_source"] == wanted_prepared
        assert status["deployed_image_source"] == wanted_deployed
        assert status["request_id"] == base_status["request_id"]
        assert status["ci_status"] == "success"
        assert status["rollback_result"] == "not_required"
        assert overview["deployed_commit"] == sha
        assert overview["runtime_code_sha"] == sha
        assert overview["remote"]["sha"] == remote_sha
        assert overview["update_available"] is True
        assert overview["updater"]["installed"] is True
        assert overview["deployment"] == {
            key: value for key, value in deployment.items() if key != "image_preparation"
        }
        # HTTP observation must not mutate the host-only stored receipt or status.
        assert update._read_json(status_path) == raw
        assert update._read_json(data / update.DEPLOYMENT_NAME) == deployment

    status_path.unlink()
    idle = client.get("/api/admin/server-update/status")
    assert_no_receipt(idle)
    assert idle.json()["status"] == "idle"
    assert idle.json()["prepared_image_source"] == idle.json()["deployed_image_source"] == ""
    assert idle.json()["use_engine_progress"] is False

    # The composed authenticated update endpoint may queue a per-request
    # opt-in, but cannot use it to bypass same-origin mutation controls.
    denied = client.post("/api/admin/server-update/start", json={"use_engine_progress": True})
    assert denied.status_code == 403, denied.text
    assert not (data / update.UPDATE_REQUEST_NAME).exists()
    queued = client.post("/api/admin/server-update/start",
                         headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
                         json={"use_engine_progress": True, "use_build_cache": True})
    assert queued.status_code == 202, queued.text
    assert queued.json()["use_engine_progress"] is True
    request = update._read_json(data / update.UPDATE_REQUEST_NAME)
    assert request["action"] == "update" and request["use_engine_progress"] is True
    assert client.get("/api/admin/server-update/status").json()["use_engine_progress"] is True

assert calls == [True] * len(cases)
print("production entry update receipt protection passed")
"""
    env = os.environ.copy()
    env["CHAT2API_DATA_DIR"] = str(tmp_path / "isolated-update-receipt-data")
    env["CHAT2API_API_KEY"] = "receipt-production-entry-test-key"
    env["CHAT2API_ADMIN_USERNAME"] = "receipt-admin"
    env["CHAT2API_ADMIN_PASSWORD"] = "receipt-test-password"
    for name in ("WEB_CONCURRENCY", "UVICORN_WORKERS", "GUNICORN_WORKERS"):
        env.pop(name, None)
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=repository_root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "production entry update receipt protection passed" in result.stdout
