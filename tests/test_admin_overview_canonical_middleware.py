"""Preserve the exact overview response while removing two redundant JSON passes."""
import asyncio
from types import SimpleNamespace

import httpx

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.testclient import TestClient

from app import live_voice_patch, v21_patch, v21_1_patch, v21_2_patch, v21_3_patch


def _payload():
    # Deliberately realistic payload size, but entirely synthetic evidence.
    return {
        "version": "fixture",
        "health": {"online_extensions": 2},
        "clients": [{"client_id": f"client-{i}", "metadata": {"notes": "x" * 19500}} for i in range(20)],
        "recent_requests": [{"request_id": f"request-{i}", "diagnostics": {"notes": "y" * 22500}} for i in range(20)],
        "recent_tests": [{"test_id": f"test-{i}", "output": "z" * 5400} for i in range(10)],
        "models": [{"id": "gpt-fixture", "capabilities": ["text"]}],
        "api_keys": [{"key_id": "fixture", "name": "中文"}],
        "telemetry": {"retained_requests": 20, "success_rate": 99.5},
        "capabilities": {"text": True},
    }


def _app(tmp_path, *, force_legacy=False, install_v211=True):
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)
    app.state.broker = SimpleNamespace()
    app.state.registry = SimpleNamespace(send=lambda *args: None, summaries=lambda: [])

    @app.get("/api/admin/overview")
    async def overview(request: Request):
        if request.headers.get("authorization") != "Bearer fixture":
            return JSONResponse({"detail": "unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})
        if request.query_params.get("malformed"):
            return Response(b"not-json", media_type="application/json")
        return JSONResponse(_payload(), headers={"X-Fixture": "preserved"})

    @app.get("/api/admin/other")
    async def other():
        return Response(b'{ "value" : 1 }', media_type="application/json")

    if install_v211:
        v21_1_patch.install_v21_1_patch(app)
    if force_legacy:
        # The old body-normalization branches are retained; clear only the
        # request-local optimization marker to force exactly those branches.
        @app.middleware("http")
        async def legacy(request, call_next):
            response = await call_next(request)
            request.state._v211_canonical_overview = False
            return response
    v21_2_patch.install_v21_2_patch(app)
    v21_3_patch.install_v21_3_patch(app)
    return app


def _preserve_globals(monkeypatch):
    # v21.1 historically sets these globals while installing admission hooks.
    for module, name in (
        (v21_patch, "CAPACITY_UNITS"),
        (v21_patch, "request_weight"),
        (live_voice_patch, "LIVE_CAPACITY_WEIGHT"),
    ):
        monkeypatch.setattr(module, name, getattr(module, name))


def test_successful_overview_exact_response_without_two_extra_passes(tmp_path, monkeypatch):
    _preserve_globals(monkeypatch)
    counts = [0, 0]

    def counter(original, index):
        async def wrapped(response):
            counts[index] += 1
            return await original(response)
        return wrapped

    monkeypatch.setattr(v21_2_patch, "_response_bytes", counter(v21_2_patch._response_bytes, 0))
    monkeypatch.setattr(v21_3_patch, "_response_bytes", counter(v21_3_patch._response_bytes, 1))
    with TestClient(_app(tmp_path, force_legacy=True)) as before, TestClient(_app(tmp_path)) as after:
        headers = {"Authorization": "Bearer fixture"}
        old = before.get("/api/admin/overview", headers=headers)
        assert counts == [1, 1]
        new = after.get("/api/admin/overview", headers=headers)
        assert counts == [1, 1]
    assert old.status_code == new.status_code == 200
    assert old.content == new.content
    assert old.headers.raw == new.headers.raw
    assert set(new.headers["cache-control"].replace(" ", "").split(",")) == {"no-store"}
    assert new.headers["x-fixture"] == "preserved"
    assert new.json()["capabilities"]["extension_max_concurrency"] == 3
    assert len(new.content) > 850000


def test_overview_auth_malformed_and_other_paths_keep_original_behavior(tmp_path, monkeypatch):
    _preserve_globals(monkeypatch)
    with TestClient(_app(tmp_path, force_legacy=True)) as before, TestClient(_app(tmp_path)) as after:
        for path, headers in (
            ("/api/admin/overview", {}),
            ("/api/admin/overview?malformed=1", {"Authorization": "Bearer fixture"}),
            ("/api/admin/other", {}),
        ):
            old, new = before.get(path, headers=headers), after.get(path, headers=headers)
            assert old.status_code == new.status_code
            assert old.content == new.content
            assert old.headers.raw == new.headers.raw
        denied = after.get("/api/admin/overview")
        assert denied.status_code == 401
        assert denied.headers["www-authenticate"] == "Bearer"


def test_standalone_layers_without_v211_still_reencode(tmp_path, monkeypatch):
    seen = []
    original = v21_2_patch._response_bytes

    async def counted(response):
        seen.append(True)
        return await original(response)

    monkeypatch.setattr(v21_2_patch, "_response_bytes", counted)
    with TestClient(_app(tmp_path, install_v211=False)) as client:
        response = client.get("/api/admin/overview", headers={"Authorization": "Bearer fixture"})
    assert response.status_code == 200
    assert set(response.headers["cache-control"].replace(" ", "").split(",")) == {"no-store"}
    assert seen == [True]


def test_overview_marker_is_request_local_under_concurrent_requests(tmp_path, monkeypatch):
    _preserve_globals(monkeypatch)
    counts = [0, 0]

    def counter(original, index):
        async def wrapped(response):
            counts[index] += 1
            return await original(response)
        return wrapped

    monkeypatch.setattr(v21_2_patch, "_response_bytes", counter(v21_2_patch._response_bytes, 0))
    monkeypatch.setattr(v21_3_patch, "_response_bytes", counter(v21_3_patch._response_bytes, 1))

    async def exercise():
        app = _app(tmp_path)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            tasks = []
            for _ in range(3):
                tasks.extend((
                    client.get("/api/admin/overview", headers={"Authorization": "Bearer fixture"}),
                    client.get("/api/admin/overview"),
                    client.get("/api/admin/overview?malformed=1", headers={"Authorization": "Bearer fixture"}),
                ))
            responses = await asyncio.gather(*tasks)
        for success, denied, malformed in zip(responses[::3], responses[1::3], responses[2::3]):
            assert success.status_code == 200 and len(success.content) > 850000
            assert denied.status_code == 401
            assert malformed.content == b"not-json"
        # Only the unauthorized and malformed responses pass through both
        # old serializers; simultaneous successes must not change the guard.
        assert counts == [6, 6]

    asyncio.run(exercise())
