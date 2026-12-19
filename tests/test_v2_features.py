from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.worker_text_model_management_v146_patch import install_worker_text_model_management_v146_patch


def settings(tmp_path: Path) -> Settings:
    return Settings(
        CHAT2API_API_KEY="test-key",
        CHAT2API_PAIRING_CODE="pair-code",
        CHAT2API_PUBLIC_URL="https://chat2api.example.test",
        CHAT2API_DATA_DIR=tmp_path,
        CHAT2API_REQUEST_TIMEOUT_SECONDS=10,
        CHAT2API_DESKTOP_WAKE_TIMEOUT_SECONDS=2,
    )


def pair(client: TestClient, *, configure_default: bool = False, discover_model: bool = False) -> tuple[str, str]:
    metadata = {"chatgpt_login_state": "ready", "chatgpt_login_composer_ready": True}
    if configure_default or discover_model:
        metadata.update({
            "model_validation_state": "discovered",
            "model_observed_choices": [{"id": "gpt-6-sol", "selectable": True}],
        })
    response = client.post(
        "/api/extensions/register", headers={"X-Pairing-Code": "pair-code"},
        json={"name": "Chrome", "version": "0.4.0", "metadata": metadata},
    )
    assert response.status_code == 200
    body = response.json()
    if configure_default:
        configured = client.patch(
            "/api/admin/text-model-minimum",
            headers={"Authorization": "Bearer test-key"},
            json={"model_id": "gpt-6-sol"},
        )
        assert configured.status_code == 200, configured.text
    return body["client_id"], body["token"]


def test_desktop_runtime_is_removed(tmp_path: Path) -> None:
    with TestClient(create_app(settings(tmp_path))) as client:
        assert client.get("/api/desktop/bootstrap").status_code == 404
        health = client.get("/healthz").json()
        assert "online_desktop_agents" not in health


def test_dynamic_model_catalog_from_extension_status(tmp_path: Path) -> None:
    with TestClient(create_app(settings(tmp_path))) as client:
        client_id, token = pair(client)
        with client.websocket_connect(f"/ws/extensions/{client_id}?token={token}") as websocket:
            websocket.receive_json()
            websocket.send_json({"type": "extension.status", "metadata": {"chatgpt_login_state": "ready", "chatgpt_login_composer_ready": True, "models": [{"id": "gpt-5.6-sol-high", "label": "GPT-5.6 Sol / High", "family": "gpt-5.6-sol", "reasoning": "high", "capabilities": ["text"], "selected": True}], "current_model": "gpt-5.6-sol-high"}})
            response = client.get("/v1/models", headers={"Authorization": "Bearer test-key"})
            assert response.status_code == 200
            models = {item["id"]: item for item in response.json()["data"]}
            assert "default" in models
            assert "chatgpt-web" in models
            assert "gpt-image" in models
            assert "vision" in models["default"]["capabilities"]
            assert models["gpt-5.6-sol-high"]["clients"] == [client_id]
            assert models["gpt-5.6-sol-high"]["selected_on"] == client_id


def receive_worker_request(pool, websocket, request_future) -> dict:
    """Bound a missing dispatch; keep socket teardown inside the pool lifetime."""
    receive = pool.submit(websocket.receive_json)
    try:
        return receive.result(timeout=5)
    except TimeoutError as error:
        if request_future.done():
            response = request_future.result()
            raise AssertionError(
                f"Worker received no dispatch; HTTP {response.status_code}: {response.text[:300]}"
            ) from error
        raise AssertionError("Worker received no dispatch within 5 seconds") from error


def assert_managed_model(message: dict, requested: str) -> None:
    assert message["type"] == "chat.request"
    options = message["options"]
    assert options["model"] == "default"
    assert options["server_requested_model"] == requested
    assert options["server_default_model"] == "gpt-6-sol"
    authority = options["model_authority"]
    assert authority["requested_model"] == requested
    assert authority["routed_model"] == "gpt-6-sol"
    assert authority["transport_model"] == "gpt-6-sol-wm"
    assert authority["source"] == "server-model-management-default"


def complete_request(websocket, message: dict, text: str = "done") -> None:
    websocket.send_json({"type": "chat.completed", "request_id": message["request_id"], "text": text})


def test_requested_alias_is_preserved_but_worker_routes_to_admin_default(tmp_path: Path) -> None:
    with TestClient(install_worker_text_model_management_v146_patch(create_app(settings(tmp_path)))) as client:
        client_id, token = pair(client, configure_default=True)
        with ThreadPoolExecutor(max_workers=2) as pool, client.websocket_connect(
            f"/ws/extensions/{client_id}?token={token}"
        ) as websocket:
            websocket.receive_json()
            websocket.send_json({"type": "extension.status", "metadata": {"chatgpt_login_state": "ready", "chatgpt_login_composer_ready": True, "models": [{"id": "gpt-5.6-sol-high", "label": "High"}]}})

            def make_request():
                return client.post("/v1/chat/completions", headers={"Authorization": "Bearer test-key"}, json={"model": "gpt-5.6-sol-high", "messages": [{"role": "user", "content": "hello"}]})

            future = pool.submit(make_request)
            message = receive_worker_request(pool, websocket, future)
            complete_request(websocket, message)
            assert_managed_model(message, "gpt-5.6-sol-high")
            response = future.result(timeout=5)
            assert response.status_code == 200
            body = response.json()
            assert body["model"] == "gpt-5.6-sol-high"
            assert body["choices"][0]["message"]["content"] == "done"
            assert body["usage"]["total_tokens"] > 0
            assert body["chat2api"]["token_usage"]["estimated"] is True


def test_stale_catalog_does_not_override_admin_default(tmp_path: Path) -> None:
    with TestClient(install_worker_text_model_management_v146_patch(create_app(settings(tmp_path)))) as client:
        client_id, token = pair(client, configure_default=True)
        with ThreadPoolExecutor(max_workers=2) as pool, client.websocket_connect(
            f"/ws/extensions/{client_id}?token={token}"
        ) as websocket:
            websocket.receive_json()
            websocket.send_json({"type": "extension.status", "metadata": {"chatgpt_login_state": "ready", "chatgpt_login_composer_ready": True, "models": [{"id": "gpt-5.6-sol-high", "label": "High"}]}})

            def make_request():
                return client.post("/v1/chat/completions", headers={"Authorization": "Bearer test-key"}, json={"model": "gpt-5.5", "messages": [{"role": "user", "content": "hello"}]})

            future = pool.submit(make_request)
            message = receive_worker_request(pool, websocket, future)
            complete_request(websocket, message, "selected")
            assert_managed_model(message, "gpt-5.5")
            response = future.result(timeout=5)
            assert response.status_code == 200
            assert response.json()["choices"][0]["message"]["content"] == "selected"


def test_browser_diagnostics_are_returned_and_visible_in_admin_history(tmp_path: Path) -> None:
    with TestClient(install_worker_text_model_management_v146_patch(create_app(settings(tmp_path)))) as client:
        client_id, token = pair(client, configure_default=True)
        with ThreadPoolExecutor(max_workers=2) as pool, client.websocket_connect(
            f"/ws/extensions/{client_id}?token={token}"
        ) as websocket:
            websocket.receive_json()

            def make_request():
                return client.post("/v1/chat/completions", headers={"Authorization": "Bearer test-key"}, json={"model": "gpt-5.6-sol-high", "messages": [{"role": "user", "content": "hello diagnostics"}]})

            future = pool.submit(make_request)
            message = receive_worker_request(pool, websocket, future)
            websocket.send_json({"type": "chat.diagnostics", "request_id": message["request_id"], "diagnostics": {
                "logical_requested_model": "gpt-5.6-sol-high",
                "server_default_model": "gpt-6-sol",
                "model_selection_strategy": "server-default-no-ui",
                "model_selection_validated": False,
                "effective_model": None,
                "zero_op": True,
                "model_selection_ms": 0,
            }})
            websocket.send_json({"type": "chat.started", "request_id": message["request_id"]})
            websocket.send_json({"type": "chat.delta", "request_id": message["request_id"], "delta": "ok"})
            complete_request(websocket, message, "ok")
            assert_managed_model(message, "gpt-5.6-sol-high")
            response = future.result(timeout=5)

            body = response.json()
            assert body["chat2api"]["diagnostics"]["server_default_model"] == "gpt-6-sol"
            assert body["chat2api"]["diagnostics"]["model_selection_validated"] is False
            assert body["chat2api"]["diagnostics"]["effective_model"] is None
            assert body["chat2api"]["diagnostics"]["zero_op"] is True
            assert body["chat2api"]["timings"]["first_token_ms"] is not None

            overview = client.get("/api/admin/overview", headers={"Authorization": "Bearer test-key"})
            assert overview.status_code == 200
            history = overview.json()["recent_requests"]
            assert history[0]["diagnostics"]["model_selection_strategy"] == "server-default-no-ui"
            assert history[0]["diagnostics"]["logical_requested_model"] == "gpt-5.6-sol-high"
            assert history[0]["usage"]["estimated"] is True


def test_managed_request_without_default_fails_closed_even_with_ready_worker(tmp_path: Path, monkeypatch) -> None:
    app = install_worker_text_model_management_v146_patch(create_app(settings(tmp_path)))
    sent = []
    original_send = app.state.registry.send

    async def record_send(client_id, message):
        if message.get("type") == "chat.request":
            sent.append(message)
        return await original_send(client_id, message)

    monkeypatch.setattr(app.state.registry, "send", record_send)
    with TestClient(app) as client:
        client_id, token = pair(client, discover_model=True)
        with client.websocket_connect(f"/ws/extensions/{client_id}?token={token}") as websocket:
            assert websocket.receive_json()["type"] == "server.hello"
            response = client.post(
                "/v1/chat/completions", headers={"Authorization": "Bearer test-key"},
                json={"model": "gpt-6-sol", "messages": [{"role": "user", "content": "hello"}]},
            )
            assert response.status_code == 503, response.text
            assert response.json()["error"]["code"] == "default_model_not_configured"
            assert sent == []


def test_admin_page_is_public_shell_but_data_requires_key(tmp_path: Path) -> None:
    with TestClient(create_app(settings(tmp_path))) as client:
        assert client.get("/admin").status_code == 200
        assert client.get("/api/admin/overview").status_code == 401
