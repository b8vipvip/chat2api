import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.worker_text_model_management_v146_patch import install_worker_text_model_management_v146_patch


def make_settings(tmp_path: Path) -> Settings:
    return Settings(
        CHAT2API_API_KEY="test-key",
        CHAT2API_PAIRING_CODE="pair-code",
        CHAT2API_DATA_DIR=tmp_path,
        CHAT2API_REQUEST_TIMEOUT_SECONDS=10,
    )


def pair(client: TestClient) -> tuple[str, str]:
    response = client.post(
        "/api/extensions/register",
        headers={"X-Pairing-Code": "pair-code"},
        json={
            "name": "Integration Chrome",
            "version": "0.1.0",
            "metadata": {
                "chatgpt_login_state": "ready",
                "chatgpt_login_composer_ready": True,
                "model_validation_state": "discovered",
                "model_observed_choices": [{"id": "gpt-6-sol", "selectable": True}],
            },
        },
    )
    assert response.status_code == 200
    configured = client.patch(
        "/api/admin/text-model-minimum",
        headers={"Authorization": "Bearer test-key"},
        json={"model_id": "gpt-6-sol"},
    )
    assert configured.status_code == 200, configured.text
    return response.json()["client_id"], response.json()["token"]


def test_non_stream_bridge_round_trip(tmp_path: Path) -> None:
    with TestClient(install_worker_text_model_management_v146_patch(create_app(make_settings(tmp_path)))) as client:
        client_id, token = pair(client)
        with client.websocket_connect(f"/ws/extensions/{client_id}?token={token}") as websocket:
            assert websocket.receive_json()["type"] == "server.hello"
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(
                    client.post,
                    "/v1/chat/completions",
                    headers={"Authorization": "Bearer test-key"},
                    json={
                        "model": "chatgpt-web",
                        "client_id": client_id,
                        "messages": [{"role": "user", "content": "hello"}],
                    },
                )
                request = websocket.receive_json()
                assert request["type"] == "chat.request"
                assert request["prompt"] == "[User]\nhello"
                assert request["options"]["model"] == "default"
                assert request["options"]["server_requested_model"] == "chatgpt-web"
                assert request["options"]["server_default_model"] == "gpt-6-sol"
                assert request["options"]["model_authority"]["transport_model"] == "gpt-6-sol-wm"
                websocket.send_json({"type": "chat.delta", "request_id": request["request_id"], "delta": "Hi"})
                websocket.send_json({"type": "chat.completed", "request_id": request["request_id"], "text": "Hi there"})
                response = future.result(timeout=5)
            assert response.status_code == 200
            assert response.json()["choices"][0]["message"]["content"] == "Hi there"


@pytest.mark.parametrize(
    "provisional, final_answer",
    [
        (["A", "B"], "ABC"),
        (["我会先分析", "正在组织结构"], "# qnbot 最终报告\\n完整的正式正文与表格。"),
    ],
)
def test_stream_bridge_round_trip(tmp_path: Path, provisional: list[str], final_answer: str) -> None:
    with TestClient(install_worker_text_model_management_v146_patch(create_app(make_settings(tmp_path)))) as client:
        client_id, token = pair(client)
        with client.websocket_connect(f"/ws/extensions/{client_id}?token={token}") as websocket:
            websocket.receive_json()

            def make_stream_request() -> tuple[int, list[str]]:
                with client.stream(
                    "POST",
                    "/v1/chat/completions",
                    headers={"Authorization": "Bearer test-key"},
                    json={
                        "model": "chatgpt-web",
                        "client_id": client_id,
                        "messages": [{"role": "user", "content": "stream"}],
                        "stream": True,
                    },
                ) as response:
                    return response.status_code, list(response.iter_lines())

            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(make_stream_request)
                request = websocket.receive_json()
                assert request["type"] == "chat.request"
                assert request["options"]["model"] == "default"
                assert request["options"]["server_default_model"] == "gpt-6-sol"
                for provisional_delta in provisional:
                    websocket.send_json({
                        "type": "chat.delta",
                        "request_id": request["request_id"],
                        "delta": provisional_delta,
                    })
                websocket.send_json({
                    "type": "chat.completed",
                    "request_id": request["request_id"],
                    "text": final_answer,
                })
                status_code, lines = future.result(timeout=5)
            assert status_code == 200
            events = [
                json.loads(line.removeprefix("data: "))
                for line in lines
                if line.startswith("data: {")
            ]
            content = "".join(
                choice.get("delta", {}).get("content", "")
                for event in events
                for choice in event.get("choices", [])
            )
            assert content == final_answer
            assert "data: [DONE]" in lines
