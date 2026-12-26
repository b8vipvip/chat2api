import os
import sys
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_admin_dashboard_projection_preserves_full_auth_and_visible_data(tmp_path, monkeypatch):
    app = create_app(Settings(CHAT2API_DATA_DIR=tmp_path, CHAT2API_API_KEY="synthetic-admin"))
    client_row = {
        "client_id": "worker", "name": "Fixture", "online": True, "busy": True,
        "version": "0.1", "metadata": {"capabilities": ["text"], "extra": "x" * 400_000},
    }
    row = {
        "recorded_at": "2026-12-01T00:00:00", "request_type": "text",
        "status": "completed", "api_key_name": "test", "requested_model": "gpt-fixture",
        "timings": {"first_token_ms": 15, "total_ms": 50, "hidden_timing": 1},
        "usage": {"total_tokens": 5, "prompt_tokens": 3},
        "diagnostics": {"extra": "y" * 22_000},
    }
    models = [{"id": "gpt-fixture", "capabilities": ["text"], "validated": True, "clients": ["worker"]}]
    monkeypatch.setattr(app.state.registry, "summaries", lambda: [client_row])
    monkeypatch.setattr(app.state.registry, "model_catalog", lambda *, online_only: models)
    monkeypatch.setattr(app.state.telemetry, "recent", lambda count: [row] * count)
    headers = {"Authorization": "Bearer synthetic-admin"}
    base = "/api/admin/overview"
    dashboard = base + "?view=dashboard"
    client = TestClient(app)
    for path in (base, dashboard):
        assert client.get(path).status_code == 401
    full = client.get(base, headers=headers)
    compact = client.get(dashboard, headers=headers)
    assert full.status_code == compact.status_code == 200
    assert full.content == client.get(base + "?view=unknown", headers=headers).content
    assert full.json()["clients"] == [client_row]
    assert full.json()["recent_requests"] == [row] * 20
    assert "api_keys" in full.json() and "recent_tests" in full.json()
    data = compact.json()
    assert data["version"] == full.json()["version"]
    assert data["health"] == full.json()["health"]
    assert data["telemetry"] == full.json()["telemetry"]
    assert data["models"] == models
    assert data["clients"] == [{**client_row, "metadata": {"capabilities": ["text"]}}]
    assert data["recent_requests"] == [{
        "recorded_at": row["recorded_at"], "request_type": "text", "status": "completed",
        "api_key_name": "test", "requested_model": "gpt-fixture",
        "timings": {"first_token_ms": 15, "total_ms": 50}, "usage": {"total_tokens": 5},
    }] * 20
    assert "api_keys" not in data and "recent_tests" not in data
    assert len(compact.content) < len(full.content) / 100
    assert "/api/admin/overview?view=dashboard" in client.get("/admin").text


def test_admin_dashboard_ui_refresh_contract():
    root = Path(__file__).resolve().parents[1]
    subprocess.run(["node", "tests/admin_dashboard_projection.mjs"], cwd=root, check=True)


def test_production_entry_dashboard_projection(tmp_path):
    root = Path(__file__).resolve().parents[1]
    script = r"""
from app.entry import app
from app.runtime_contract import SERVER_RUNTIME_VERSION
from fastapi.testclient import TestClient

client_row = {
    "client_id": "fixture-worker", "name": "Synthetic", "version": "1",
    "online": True, "busy": False, "metadata": {
        "capabilities": ["text"], "private_fixture": "private-worker-marker:" + "w" * 400_000,
    },
}
row = {
    "recorded_at": "2026-12-01T00:00:00", "request_type": "text",
    "status": "completed", "api_key_name": "fixture", "requested_model": "gpt-4o",
    "timings": {"first_token_ms": 100, "total_ms": 200},
    "usage": {"total_tokens": 9},
    "diagnostics": {"private_fixture": "private-request-marker:" + "r" * 22_000},
}
models = [{"id": "gpt-4o", "capabilities": ["text"], "validated": True, "clients": ["fixture-worker"]}]
app.state.registry.summaries = lambda: [client_row]
app.state.registry.model_catalog = lambda *, online_only: models
app.state.telemetry.recent = lambda limit: [row] * limit

base = "/api/admin/overview"
projected = base + "?view=dashboard"
client = TestClient(app)
for path in (base, projected):
    assert client.get(path).status_code == 401
login = client.post("/api/admin/auth/login", json={
    "username": "projection-root", "password": "synthetic-projection-password",
}, headers={"Origin": "http://testserver"})
assert login.status_code == 200, login.text
assert client.get("/api/admin/auth/session").json()["authenticated"] is True

full_response = client.get(base)
compact_response = client.get(projected)
assert full_response.status_code == compact_response.status_code == 200
assert full_response.content == client.get(base + "?view=unrecognized").content
full = full_response.json()
compact = compact_response.json()
assert full["version"] == compact["version"] == SERVER_RUNTIME_VERSION
assert full["health"] == compact["health"]
assert full["telemetry"] == compact["telemetry"]
assert full["models"] == compact["models"] == models
assert full["clients"] == [client_row]
expected_row = {**row, "recorded_at": "2026-12-01T00:00:00.000+08:00"}
assert full["recent_requests"] == [expected_row] * 20
assert "api_keys" in full and "recent_tests" in full
assert "api_keys" not in compact and "recent_tests" not in compact
assert compact["clients"] == [{**client_row, "metadata": {"capabilities": ["text"]}}]
assert compact["recent_requests"] == [{k: v for k, v in expected_row.items() if k != "diagnostics"}] * 20
assert b"private-worker-marker:" not in compact_response.content
assert b"private-request-marker:" not in compact_response.content
assert compact["capabilities"]["extension_configurable_concurrency"] is True
assert "no-store" in compact_response.headers["cache-control"]
assert len(compact_response.content) < len(full_response.content) / 100
print("production stack synthetic bytes:", len(full_response.content), len(compact_response.content))
"""
    env = os.environ.copy()
    env.update(
        CHAT2API_DATA_DIR=str(tmp_path / "entry-dashboard"),
        CHAT2API_API_KEY="synthetic-projection-master",
        CHAT2API_ADMIN_USERNAME="projection-root",
        CHAT2API_ADMIN_PASSWORD="synthetic-projection-password",
    )
    for name in ("WEB_CONCURRENCY", "UVICORN_WORKERS", "GUNICORN_WORKERS"):
        env.pop(name, None)
    result = subprocess.run([sys.executable, "-c", script], cwd=root, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
