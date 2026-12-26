"""Mode 1 failed stream checkpoints are never final answers."""
import asyncio
from fastapi.testclient import TestClient
from app.config import Settings
from app.quota_reservations import QuotaReservationStore
from app.quota_reservation_runtime_v1 import install_quota_reservation_runtime_v1
from app.main import create_app
from app.control_plane_v1_patch import install_control_plane_v1
from app.model_entitlement_v1_patch import install_model_entitlements
from app.tenant_membership import TenantMembershipStore
from app.user_console_v104_patch import install_user_console_v104_patch
from app.web_chat_integration_v1 import install_web_chat_features_v1

def test_failed_mode1_terminal_preserves_owner_checkpoint(tmp_path, monkeypatch):
    app = create_app(Settings(CHAT2API_DATA_DIR=str(tmp_path)))
    install_control_plane_v1(app)
    install_user_console_v104_patch(app)
    app.state.tenant_memberships = TenantMembershipStore(tmp_path)
    install_model_entitlements(app)
    install_web_chat_features_v1(app)
    app.state.quota_reservations = QuotaReservationStore(tmp_path)
    install_quota_reservation_runtime_v1(app)
    assert app.state.user_pricing.public()["billing_enabled"] is False
    shared, _ = asyncio.run(app.state.api_keys.create("mode1-failed-checkpoint"))
    app.state.control_plane.update_client({"web_chat_enabled": True, "api_key_id": shared["key_id"]})
    app.state.worker_text_model_management_v146_snapshot = lambda: {
        "data": [{"id": "gpt-5.6-sol", "enabled": True, "custom": False}],
        "disabled": [], "default_model": "gpt-5.6-sol",
    }
    app.state.registry.online_client_ids = lambda: ["idle-worker"]
    app.state.registry.chatgpt_routing_ready = lambda client_id: True
    app.state.registry.rate_limit_remaining_seconds = lambda client_id: 0.0
    rid = "req_failed_checkpoint_1210"
    partial = "Incomplete assistant checkpoint, not a verified answer."
    owner = []
    dispatched = []
    async def dispatch(client_id, **kwargs):
        state = app.state.broker.requests[rid]
        assert state.mode1_owner_key_id == owner[0]
        admission = app.state.user_billing.reservation_for_request(rid)
        assert admission["user_id"] == app.state.user_accounts.owner_for_key(owner[0])
        assert admission["state"] == "released"
        assert admission["release_reason"] == "billing_disabled_at_admission"
        dispatched.append(client_id)
        journal = app.state.web_chat_event_journal
        # Production ingress journals first, then Broker journals again using
        # the identical Worker outbox ID, which makes the two writes idempotent.
        delta = {"type": "chat.delta", "request_id": rid, "delta": partial,
                 "worker_event_id": rid + ":delta:1"}
        event_id = await journal.append_worker_event(rid, owner[0], delta)
        assert event_id
        assert await app.state.broker.publish(rid, {**delta, "event_id": event_id})
        checkpoint = await journal.snapshot(rid, owner[0])
        assert checkpoint["worker_partial_text"] == partial
        error = {"type": "chat.error", "request_id": rid,
                 "error": "ChatGPT network stream ended without a verified assistant completion",
                 "error_code": "network_stream_unverified_terminal",
                 "worker_event_id": rid + ":terminal:1"}
        assert await journal.append_worker_event(rid, owner[0], error)
        assert await app.state.broker.publish(rid, error)
    monkeypatch.setattr(app.state.chat_request_service, "dispatch", dispatch)
    origin = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    with TestClient(app) as client:
        registered = client.post("/api/user/register", json={
            "email": "failed-checkpoint@example.com", "password": "web-chat-password-123"})
        assert registered.status_code == 200, registered.text
        session = client.get("/api/user/chat/session")
        assert session.status_code == 200, session.text
        owner.append(session.json()["key_id"])
        response = client.post("/api/user/chat/completions",
            headers={**origin, "X-Chat2API-User-Key-ID": owner[0], "X-Chat2API-Request-ID": rid},
            json={"model": "default", "messages": [{"role": "user", "content": "Test checkpoint"}],
                  "stream": True})
        assert response.status_code == 200, response.text
        assert dispatched == ["idle-worker"]
        assert "data: [DONE]" in response.text
        assert partial not in response.text
        row = app.state.telemetry.get(rid)
        assert row["status"] == "error"
        assert row["completion_chars"] == 0
        assert row["response_text"] == ""
        assert row["response_text_available"] is False
        assert row["response_text_provisional"] == partial
        assert row["response_text_provisional_chars"] == len(partial)
        assert row["response_text_provisional_unverified"] is True
        assert partial not in row["web_chat_fallback_text"]
        recovered = client.get(f"/api/user/chat/requests/{rid}/recovery")
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["status"] == "error"
        assert recovered.json()["terminal"] is True
        assert recovered.json()["partial_text"] == partial
        assert recovered.json()["partial_text_available"] is True

        assert recovered.json()["partial_text_unverified"] is True
        assert recovered.json()["fallback_text_available"] is True
        assert recovered.json()["fallback_text"] != partial
        repeated = client.get(f"/api/user/chat/requests/{rid}/recovery")
        assert repeated.json() == recovered.json()
        replay = client.get(f"/api/user/chat/requests/{rid}/events")
        assert replay.status_code == 200, replay.text
        assert '"partial_text_unverified":true' in replay.text
        assert partial in replay.text
        assert '"fallback_text_available":true' in replay.text
        assert client.post("/api/user/logout").status_code == 200
        other = client.post("/api/user/register", json={
            "email": "other-checkpoint@example.com", "password": "web-chat-password-123"})
        assert other.status_code == 200, other.text
        assert client.get(f"/api/user/chat/requests/{rid}/recovery").status_code == 404
        assert client.get(f"/api/user/chat/requests/{rid}/events").status_code == 404
