"""Exercise the production patch order with a Worker that has no validated models."""
import asyncio
import os
from pathlib import Path
import subprocess
import sys

import httpx


async def exercise_page_default():
    from app.entry import app

    registry = app.state.registry
    dispatched = []

    class WorkerSocket:
        async def send_json(self, message):
            if message["type"] == "chat.request":
                dispatched.append(message)

    client_id, _ = await registry.register("Unconfigured worker", "Chrome", "0.22.295", {})
    socket = WorkerSocket()
    await registry.attach(client_id, socket)
    await registry.touch(client_id, {
        "account_type": "paid",
        "account_detection_confidence": "high",
        "account_plan_confirmed": True,
        "chatgpt_login_state": "ready",
        "chatgpt_login_composer_ready": True,
        "model_validation_state": "pending",
        "model_validation_revision": 145,
        "models": [],
        "model_observed_choices": [],
    }, websocket=socket)
    key, token = await app.state.api_keys.create("routing test")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver",
        headers={"Authorization": "Bearer " + token},
    ) as client:
        for path, body in (
            ("/v1/chat/completions", {"messages": [{"role": "user", "content": "ping"}], "model": "default"}),
            ("/v1/responses", {"input": "ping", "model": "default"}),
        ):
            reply = await client.post(path, json=body)
            assert reply.status_code == 503, reply.text
            assert reply.json()["error"]["code"] == "default_model_not_configured"
        assert dispatched == []


def test_unconfigured_default_fails_closed_in_the_production_app(tmp_path):
    # The entrypoint installs process-global wrappers and holds a data-dir lock.
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [sys.executable, str(Path(__file__).resolve())], cwd=root, check=True, timeout=45,
        env={**os.environ, "PYTHONPATH": str(root), "CHAT2API_DATA_DIR": str(tmp_path)},
    )


def test_server_default_authority_keeps_logical_and_transport_model_separate():
    from app.model_observability_v144_patch import _authority, _trace

    trace = _trace(_authority({"model": "default"}), {
        "served_model": "gpt-6-sol", "default_model": "gpt-6-sol",
        "request_wire_model": "auto", "response_ok": True, "response_status": 200,
        "model_field": "resolved_model_slug", "evidence_source": "network_response_metadata",
    })
    assert trace["served_model"] == "gpt-6-sol"
    assert not trace["model_conflict"]
    assert not trace["model_default_profile_mismatch"]
    assert not trace["model_authority_violation"]
    assert trace["model_fallback_reason"] is None


if __name__ == "__main__":
    asyncio.run(exercise_page_default())
