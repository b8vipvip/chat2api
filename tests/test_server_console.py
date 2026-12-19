from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.worker_text_model_management_v146_patch import install_worker_text_model_management_v146_patch


def settings(tmp_path: Path) -> Settings:
    return Settings(
        CHAT2API_API_KEY="master-key",
        CHAT2API_PAIRING_CODE="pair-code",
        CHAT2API_PUBLIC_URL="https://chat2api.example.test",
        CHAT2API_DATA_DIR=tmp_path,
        CHAT2API_REQUEST_TIMEOUT_SECONDS=10,
        CHAT2API_DESKTOP_WAKE_TIMEOUT_SECONDS=2,
    )


def admin_headers() -> dict[str, str]:
    return {"Authorization": "Bearer master-key"}


def create_managed_key(client: TestClient, name: str = "Mobile App") -> tuple[dict, str]:
    response = client.post(
        "/api/admin/keys",
        headers=admin_headers(),
        json={"name": name, "expires_in_days": 30},
    )
    assert response.status_code == 200
    body = response.json()
    return body["key"], body["token"]


def pair_extension(client: TestClient) -> tuple[str, str]:
    response = client.post(
        "/api/extensions/register",
        headers={"X-Pairing-Code": "pair-code"},
        json={
            "name": "Chrome",
            "version": "0.4.0",
            "metadata": {
                "chatgpt_login_state": "ready",
                "chatgpt_login_composer_ready": True,
                "model_validation_state": "discovered",
                "model_observed_choices": [{"id": "gpt-6-sol", "selectable": True}],
            },
        },
    )
    assert response.status_code == 200
    body = response.json()
    return body["client_id"], body["token"]


def test_managed_api_key_lifecycle_secret_recovery_and_admin_boundary(tmp_path: Path) -> None:
    with TestClient(create_app(settings(tmp_path))) as client:
        key, token = create_managed_key(client)
        assert token.startswith("sk-chat2api-")
        assert key["key_id"].startswith("key_")
        assert key["enabled"] is True
        assert key["secret_recoverable"] is True

        listing = client.get("/api/admin/keys", headers=admin_headers())
        assert listing.status_code == 200
        serialized = listing.text
        assert token not in serialized
        assert "token_hash" not in serialized
        assert "token_ciphertext" not in serialized

        recovered = client.get(f"/api/admin/keys/{key['key_id']}/secret", headers=admin_headers())
        assert recovered.status_code == 200
        assert recovered.json()["token"] == token

        managed_headers = {"Authorization": f"Bearer {token}"}
        assert client.get("/v1/models", headers=managed_headers).status_code == 200
        assert client.get("/api/admin/overview", headers=managed_headers).status_code == 403
        assert client.get("/api/desktop/bootstrap", headers=managed_headers).status_code == 404

        disabled = client.patch(
            f"/api/admin/keys/{key['key_id']}",
            headers=admin_headers(),
            json={"enabled": False},
        )
        assert disabled.status_code == 200
        assert client.get("/v1/models", headers=managed_headers).status_code == 401

        enabled = client.patch(
            f"/api/admin/keys/{key['key_id']}",
            headers=admin_headers(),
            json={"enabled": True, "name": "Renamed App"},
        )
        assert enabled.status_code == 200
        assert client.get("/v1/models", headers=managed_headers).status_code == 200

        revoked = client.delete(f"/api/admin/keys/{key['key_id']}", headers=admin_headers())
        assert revoked.status_code == 200
        assert revoked.json()["key"]["revoked_at"]
        assert client.get("/v1/models", headers=managed_headers).status_code == 401
        assert client.get(f"/api/admin/keys/{key['key_id']}/secret", headers=admin_headers()).status_code == 409


def test_request_record_is_attributed_to_managed_key_and_filterable(tmp_path: Path) -> None:
    app = install_worker_text_model_management_v146_patch(create_app(settings(tmp_path)))
    with TestClient(app) as client:
        key, api_token = create_managed_key(client, "Integration Test")
        client_id, extension_token = pair_extension(client)
        configured = client.patch(
            "/api/admin/text-model-minimum", headers=admin_headers(),
            json={"model_id": "gpt-6-sol"},
        )
        assert configured.status_code == 200, configured.text

        with client.websocket_connect(f"/ws/extensions/{client_id}?token={extension_token}") as websocket:
            websocket.receive_json()

            def make_request():
                return client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {api_token}"},
                    json={
                        "model": "default",
                        "messages": [{"role": "user", "content": "hello record"}],
                        "stream": False,
                    },
                )

            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(make_request)
                message = websocket.receive_json()
                assert message["type"] == "chat.request"
                request_id = message["request_id"]
                websocket.send_json(
                    {
                        "type": "chat.diagnostics",
                        "request_id": request_id,
                        "diagnostics": {"actual_model": "default", "zero_op": True, "model_selection_ms": 0},
                    }
                )
                websocket.send_json({"type": "chat.completed", "request_id": request_id, "text": "recorded"})
                response = future.result(timeout=5)

            assert response.status_code == 200
            payload = response.json()
            assert payload["chat2api"]["api_key"]["key_id"] == key["key_id"]

        records = client.get(
            f"/api/admin/requests?key_id={key['key_id']}&status=completed",
            headers=admin_headers(),
        )
        assert records.status_code == 200
        body = records.json()
        assert body["total"] == 1
        row = body["data"][0]
        assert row["api_key_id"] == key["key_id"]
        assert row["api_key_name"] == "Integration Test"
        assert row["request_type"] == "text"
        assert row["attachments_count"] == 0
        assert row["prompt_chars"] > 0
        assert row["completion_chars"] == len("recorded")
        assert row["usage"]["total_tokens"] > 0

        detail = client.get(f"/api/admin/requests/{row['request_id']}", headers=admin_headers())
        assert detail.status_code == 200
        assert detail.json()["request_id"] == row["request_id"]


def test_console_developer_docs_and_test_lab_routes(tmp_path: Path) -> None:
    with TestClient(create_app(settings(tmp_path))) as client:
        admin = client.get("/admin")
        assert admin.status_code == 200
        for text in ("API Key", "请求记录", "开发文档", "测试场", "视觉理解", "文件理解", "图片生成", "语音生成", "语音对话", "全部测试"):
            assert text in admin.text
        assert "/v1/chat/completions" in admin.text
        assert "/v1/files" in admin.text
        assert "/v1/images/generations" in admin.text
        assert "复制 Key" in admin.text

        developers = client.get("/developers")
        assert developers.status_code == 200
        assert "const INITIAL_VIEW='docs'" in developers.text

        root = client.get("/").json()
        assert root["version"] == "0.5.0"
        assert root["developers"] == "/developers"

        overview = client.get("/api/admin/overview", headers=admin_headers()).json()
        assert overview["capabilities"]["desktop_agent"] is False
        assert overview["capabilities"]["image_generation"] is True
        assert overview["capabilities"]["voice_generation"] is False
