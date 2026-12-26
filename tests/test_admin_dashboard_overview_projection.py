import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_admin_dashboard_projection_preserves_full_auth_and_visible_data(tmp_path, monkeypatch):
    app = create_app(Settings(data_dir=tmp_path, api_key="synthetic-admin"))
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
