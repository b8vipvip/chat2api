from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.worker_text_model_management_v146_patch import install_worker_text_model_management_v146_patch
from app.voice_patch import install_voice_patch
from app.v7_patch import install_v7_patch
from app.v8_patch import install_v8_patch
from app.v9_patch import install_v9_patch
from app.v10_patch import install_v10_patch
from app.v11_patch import install_v11_patch
from app.v12_patch import install_v12_patch
from app.v13_patch import install_v13_patch


ROOT = Path(__file__).resolve().parents[1]


def settings(tmp_path: Path) -> Settings:
    return Settings(
        CHAT2API_API_KEY="master-key",
        CHAT2API_PAIRING_CODE="pair-code",
        CHAT2API_PUBLIC_URL="https://chat2api.example.test",
        CHAT2API_DATA_DIR=tmp_path,
        CHAT2API_REQUEST_TIMEOUT_SECONDS=10,
        CHAT2API_DESKTOP_WAKE_TIMEOUT_SECONDS=2,
    )


def headers() -> dict[str, str]:
    return {"Authorization": "Bearer master-key"}


def app_v13(tmp_path: Path, *, managed_default: bool = False):
    app = create_app(settings(tmp_path))
    install_voice_patch(app)
    install_v7_patch(app)
    install_v8_patch(app)
    install_v9_patch(app)
    install_v10_patch(app)
    install_v11_patch(app)
    install_v12_patch(app)
    install_v13_patch(app)
    if managed_default:
        install_worker_text_model_management_v146_patch(app)
    return app


def pair_extension(client: TestClient) -> tuple[str, str]:
    response = client.post(
        "/api/extensions/register",
        headers={"X-Pairing-Code": "pair-code"},
        json={"name": "Chrome", "version": "0.7.0", "metadata": {"chatgpt_login_state": "ready", "chatgpt_login_composer_ready": True, "model_validation_state": "discovered",
              "model_observed_choices": [{"id": "gpt-6-sol", "selectable": True}]}},
    )
    assert response.status_code == 200
    body = response.json()
    configured = client.patch("/api/admin/text-model-minimum", headers=headers(),
                              json={"model_id": "gpt-6-sol"})
    assert configured.status_code == 200, configured.text
    return body["client_id"], body["token"]


def complete_chat(websocket, request_id: str, text: str = "ok") -> None:
    websocket.send_json({"type": "chat.started", "request_id": request_id})
    websocket.send_json({"type": "chat.completed", "request_id": request_id, "text": text})


def test_v13_version_catalog_and_console(tmp_path: Path) -> None:
    with TestClient(app_v13(tmp_path)) as client:
        assert client.get("/").json()["version"] == "0.13.0"
        assert client.get("/healthz").json()["version"] == "0.13.0"
        catalog = client.get("/v1/models", headers=headers()).json()["data"]
        ids = [row["id"] for row in catalog]
        assert "gpt-5.6-sol" in ids
        assert "gpt-5.5" in ids
        assert "default" not in ids
        assert "chatgpt-web" not in ids
        text = {row["id"]: row for row in catalog}
        assert text["gpt-5.6-sol"]["reasoning_efforts"] == ["low", "medium", "high"]
        assert text["gpt-5.5"]["reasoning_labels"] == {"low": "极速", "medium": "中", "high": "高"}
        model = client.get("/v1/models/gpt-5.6-sol", headers=headers())
        assert model.status_code == 200
        assert model.json()["id"] == "gpt-5.6-sol"
        overview = client.get("/api/admin/overview", headers=headers()).json()
        assert overview["version"] == "0.13.0"
        assert overview["capabilities"]["openai_responses_api"] is True
        assert overview["capabilities"]["canonical_text_models"] == ["gpt-5.6-sol", "gpt-5.5"]
        html = client.get("/admin").text
        assert "/assets/chat2api-v13.js" in html
        script = client.get("/assets/chat2api-v13.js")
        assert script.status_code == 200
        assert "reasoning_effort" in script.text
        assert "gpt-5.6-sol" in script.text and "gpt-5.5" in script.text


def test_removed_browser_aliases_are_rejected_before_routing(tmp_path: Path) -> None:
    with TestClient(app_v13(tmp_path)) as client:
        for model in ("chatgpt-web", "gpt-image"):
            response = client.post(
                "/v1/chat/completions",
                headers=headers(),
                json={"model": model, "messages": [{"role": "user", "content": "hello"}]},
            )
            assert response.status_code == 400
            assert response.json()["error"]["type"] == "invalid_request_error"
        # The default alias parses successfully, but an app without a
        # configured concrete default must fail closed rather than dispatch.
        page_default = client.post(
            "/v1/chat/completions", headers=headers(),
            json={"model": "default", "reasoning_effort": "default",
                  "messages": [{"role": "user", "content": "hello"}]},
        )
        assert page_default.status_code == 503


def test_chat_completions_dispatches_managed_default_without_reasoning_override(tmp_path: Path) -> None:
    with TestClient(app_v13(tmp_path, managed_default=True)) as client:
        client_id, token = pair_extension(client)
        with client.websocket_connect(f"/ws/extensions/{client_id}?token={token}") as websocket:
            websocket.receive_json()

            def request():
                return client.post(
                    "/v1/chat/completions",
                    headers=headers(),
                    json={
                        "model": "gpt-5.5",
                        "reasoning_effort": "high",
                        "messages": [{"role": "user", "content": "hello"}],
                    },
                )

            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(request)
                message = websocket.receive_json()
                complete_chat(websocket, message["request_id"], "chat-ok")
                assert message["options"]["model"] == "default"
                assert message["options"]["server_requested_model"] == "gpt-5.5"
                assert message["options"]["server_default_model"] == "gpt-6-sol"
                assert message["options"]["model_authority"]["transport_model"] == "gpt-6-sol-wm"
                assert message["type"] == "chat.request"
                assert "reasoning_level" not in message["options"]
                assert "reasoning_effort" not in message["options"]
                assert "reasoning" not in message["options"]
                response = future.result(timeout=5)
        assert response.status_code == 200
        assert response.json()["model"] == "gpt-5.5"
        assert response.json()["choices"][0]["message"]["content"] == "chat-ok"


def test_explicit_page_default_model_and_effort_reach_worker_unchanged(tmp_path: Path) -> None:
    with TestClient(app_v13(tmp_path, managed_default=True)) as client:
        client_id, token = pair_extension(client)
        with client.websocket_connect(f"/ws/extensions/{client_id}?token={token}") as websocket:
            websocket.receive_json()
            for endpoint, body in (
                ("/v1/chat/completions", {
                    "model": "default", "reasoning_effort": "default",
                    "messages": [{"role": "user", "content": "Hello page default"}],
                }),
                ("/v1/responses", {
                    "model": "default", "reasoning": {"effort": "default"},
                    "input": "Hello Responses page default",
                }),
            ):
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(client.post, endpoint, headers=headers(), json=body)
                    message = websocket.receive_json()
                    complete_chat(websocket, message["request_id"], "Page-default-ok")
                    assert message["options"]["model"] == "default"
                    assert message["options"]["server_requested_model"] == "default"
                    assert message["options"]["server_default_model"] == "gpt-6-sol"
                    assert message["options"]["model_authority"]["transport_model"] == "gpt-6-sol-wm"
                    assert message["type"] == "chat.request"
                    assert "reasoning_level" not in message["options"]
                    assert "reasoning_effort" not in message["options"]
                    response = future.result(timeout=5)
                    assert response.status_code == 200, response.text


def test_omitted_reasoning_preserves_current_page_strength(tmp_path: Path) -> None:
    with TestClient(app_v13(tmp_path, managed_default=True)) as client:
        client_id, token = pair_extension(client)
        with client.websocket_connect(f"/ws/extensions/{client_id}?token={token}") as websocket:
            websocket.receive_json()

            def request():
                return client.post(
                    "/v1/chat/completions",
                    headers=headers(),
                    json={"model": "gpt-5.6-sol", "messages": [{"role": "user", "content": "hello"}]},
                )

            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(request)
                message = websocket.receive_json()
                complete_chat(websocket, message["request_id"])
                assert message["options"]["model"] == "default"
                assert message["options"]["server_requested_model"] == "gpt-5.6-sol"
                assert message["options"]["server_default_model"] == "gpt-6-sol"
                assert message["options"]["model_authority"]["transport_model"] == "gpt-6-sol-wm"
                assert "reasoning_level" not in message["options"]
                assert "reasoning_effort" not in message["options"]
                assert future.result(timeout=5).status_code == 200


def test_responses_nonstream_preserves_reasoning_compatibility_without_worker_override(tmp_path: Path) -> None:
    with TestClient(app_v13(tmp_path, managed_default=True)) as client:
        client_id, token = pair_extension(client)
        with client.websocket_connect(f"/ws/extensions/{client_id}?token={token}") as websocket:
            websocket.receive_json()

            def request():
                return client.post(
                    "/v1/responses",
                    headers=headers(),
                    json={
                        "model": "gpt-5.6-sol",
                        "reasoning": {"effort": "medium"},
                        "input": "Respond once",
                    },
                )

            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(request)
                message = websocket.receive_json()
                complete_chat(websocket, message["request_id"], "responses-ok")
                assert message["options"]["model"] == "default"
                assert message["options"]["server_requested_model"] == "gpt-5.6-sol"
                assert message["options"]["server_default_model"] == "gpt-6-sol"
                assert message["options"]["model_authority"]["transport_model"] == "gpt-6-sol-wm"
                assert message["type"] == "chat.request"
                assert "reasoning_level" not in message["options"]
                assert "reasoning_effort" not in message["options"]
                assert "reasoning" not in message["options"]
                response = future.result(timeout=5)
        assert response.status_code == 200
        body = response.json()
        assert body["object"] == "response"
        assert body["status"] == "completed"
        assert body["output_text"] == "responses-ok"
        assert body["output"][0]["content"][0]["text"] == "responses-ok"
        # Legacy API compatibility reports the parsed request, not an observed Worker setting.
        assert body["reasoning"]["effort"] == "medium"


def test_legacy_completions_nonstream_compatibility(tmp_path: Path) -> None:
    with TestClient(app_v13(tmp_path, managed_default=True)) as client:
        client_id, token = pair_extension(client)
        with client.websocket_connect(f"/ws/extensions/{client_id}?token={token}") as websocket:
            websocket.receive_json()

            def request():
                return client.post(
                    "/v1/completions",
                    headers=headers(),
                    json={"model": "gpt-5.5", "prompt": "legacy", "reasoning_effort": "low"},
                )

            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(request)
                message = websocket.receive_json()
                complete_chat(websocket, message["request_id"], "legacy-ok")
                assert message["options"]["model"] == "default"
                assert message["options"]["server_requested_model"] == "gpt-5.5"
                assert message["options"]["server_default_model"] == "gpt-6-sol"
                assert message["options"]["model_authority"]["transport_model"] == "gpt-6-sol-wm"
                assert "reasoning_level" not in message["options"]
                assert "reasoning_effort" not in message["options"]
                assert "reasoning" not in message["options"]
                response = future.result(timeout=5)
        assert response.status_code == 200
        body = response.json()
        assert body["object"] == "text_completion"
        assert body["choices"][0]["text"] == "legacy-ok"


def test_v13_source_contains_responses_stream_events_and_entry_order() -> None:
    source = (ROOT / "app" / "v13_patch.py").read_text(encoding="utf-8")
    for event in (
        "response.created",
        "response.output_item.added",
        "response.content_part.added",
        "response.output_text.delta",
        "response.output_text.done",
        "response.output_item.done",
        "response.completed",
    ):
        assert event in source
    entry = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    assert "from .v13_patch import install_v13_patch" in entry
    assert entry.index("install_v12_patch(app)") < entry.index("install_v13_patch(app)")

def test_v13_dynamic_model_id_parser_does_not_use_historical_static_allowlist() -> None:
    from app.v13_patch import _target_from_payload
    assert _target_from_payload({"model": "gpt-6"})["model"] == "gpt-6"
    assert _target_from_payload({"model": "gpt-5.6-sol"})["model"] == "gpt-5.6-sol"
    assert _target_from_payload({"model": "gpt-5.5-mini"})["model"] == "gpt-5.5-mini"
    assert _target_from_payload({"model": "o3"})["model"] == "o3"
