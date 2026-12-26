"""Dot must not promote Mode 1 HTTP fallback or another request into success."""
import asyncio
import uuid
from types import SimpleNamespace

import pytest
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app import dot_v1 as dot
from app.control_plane_v1_patch import install_control_plane_v1
from app.config import Settings
from app.main import create_app
from app.model_entitlement_v1_patch import install_model_entitlements
from app.tenant_membership import TenantMembershipStore
from app.user_console_v104_patch import install_user_console_v104_patch
from app.web_chat_integration_v1 import install_web_chat_features_v1


def test_real_mode1_adapter_offline_fallback_is_not_dot_completed(tmp_path):
    # Same composition as the existing Web Chat offline regression, but invoke
    # the actual Dot runtime with its own account session and request lease.
    app = create_app(Settings(CHAT2API_DATA_DIR=str(tmp_path)))
    install_control_plane_v1(app)
    install_user_console_v104_patch(app)
    app.state.tenant_memberships = TenantMembershipStore(tmp_path)
    install_model_entitlements(app)
    install_web_chat_features_v1(app)
    dot.install_dot_v1(app)
    shared, _ = asyncio.run(app.state.api_keys.create("dot-offline-fallback"))
    app.state.control_plane.update_client({
        "web_chat_enabled": True, "api_key_id": shared["key_id"],
    })
    app.state.worker_text_model_management_v146_snapshot = lambda: {
        "data": [{"id": "gpt-5.6-sol", "enabled": True, "custom": False}],
        "disabled": [], "default_model": "gpt-5.6-sol",
    }
    origin = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    with TestClient(app) as client:
        reg = client.post("/api/user/register", json={
            "email": "dot-offline@example.invalid", "password": "synthetic-password-123",
        })
        assert reg.status_code == 200
        owner = reg.json()["user"]["user_id"]
        session = client.get("/api/user/chat/session").json()
        key = session["key_id"]
        assert app.state.registry.online_client_ids() == []
        base = "/api/user/chat/dot"
        headers = {**origin, "X-Chat2API-User-ID": owner}
        response = client.post(base + "/tasks", headers=headers, json={
            "goal": "Harmless text-only test",
            "model": "default", "idempotency_key": str(uuid.uuid4()),
        })
        assert response.status_code == 200, response.text
        task = response.json()["data"]
        assert task["status"] == "queued"
        # Run exactly one scheduled lease, without racing the background poller.
        running = app.state.dot_store.claim(owner, task["id"])
        client.portal.call(app.state.dot_runtime.run, running)
        result = next(row for row in client.get(base).json()["tasks"] if row["id"] == task["id"])
        rid = running["request_id"]
        archived = app.state.telemetry.get(rid)
        assert archived["request_id"] == rid and archived["api_key_id"] == key
        assert archived["web_chat_mode"] is True and archived["status"] == "error"
        assert archived["web_chat_fallback_available"] is True
        assert archived["response_text_available"] is False
        assert result["status"] == "failed"
        assert result["result"] == ""
        assert result["request_id"] == rid
        assert app.state.dot_store.due() == []

        # The same ordinary user-facing transport still returns its visible
        # fallback (Dot—not Web Chat—owns the distinct autonomous state).
        ordinary = client.post("/api/user/chat/completions", headers={
            **origin, "X-Chat2API-User-Key-ID": key,
            "X-Chat2API-Request-ID": "req_" + uuid.uuid4().hex,
        }, json={"model": "default", "messages": [{"role": "user", "content": "test"}],
                 "stream": False})
        assert ordinary.status_code == 200
        assert ordinary.json()["chat2api"]["fallback"]["server_generated"] is True
        assert "当前没有可用的 Worker" in ordinary.json()["choices"][0]["message"]["content"]


def test_real_mode1_adapter_owned_worker_terminal_completes_dot(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from app.worker_text_model_management_v146_patch import install_worker_text_model_management_v146_patch
    from app.quota_reservation_runtime_v1 import install_quota_reservation_runtime_v1
    from app.quota_reservation_admin_v1_patch import install_quota_reservation_admin_v1

    app = create_app(Settings(
        CHAT2API_API_KEY="synthetic-master-key",
        CHAT2API_PAIRING_CODE="synthetic-pair-code",
        CHAT2API_DATA_DIR=str(tmp_path),
        CHAT2API_REQUEST_TIMEOUT_SECONDS=10,
    ))
    install_control_plane_v1(app)
    install_user_console_v104_patch(app)
    app.state.tenant_memberships = TenantMembershipStore(tmp_path)
    install_model_entitlements(app)
    install_web_chat_features_v1(app)
    install_worker_text_model_management_v146_patch(app)
    install_quota_reservation_admin_v1(app)
    install_quota_reservation_runtime_v1(app)
    dot.install_dot_v1(app)
    shared, _ = asyncio.run(app.state.api_keys.create("dot-local-worker"))
    app.state.control_plane.update_client({
        "web_chat_enabled": True, "api_key_id": shared["key_id"],
    })
    origin = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    with TestClient(app) as client:
        paired = client.post("/api/extensions/register",
            headers={"X-Pairing-Code": "synthetic-pair-code"}, json={
                "name": "Local proof Worker", "version": "0.1.0",
                "metadata": {
                    "chatgpt_login_state": "ready",
                    "chatgpt_login_composer_ready": True,
                    "model_validation_state": "discovered",
                    "model_observed_choices": [{"id": "gpt-6-sol", "selectable": True}],
                },
            })
        assert paired.status_code == 200, paired.text
        worker_id, worker_token = paired.json()["client_id"], paired.json()["token"]
        configured = client.patch("/api/admin/text-model-minimum",
            headers={"Authorization": "Bearer synthetic-master-key", **origin},
            json={"model_id": "gpt-6-sol"})
        assert configured.status_code == 200, configured.text
        created = client.post("/api/user/register", json={
            "email": "dot-positive@example.invalid", "password": "synthetic-password-123",
        })
        assert created.status_code == 200, created.text
        owner = created.json()["user"]["user_id"]
        key = client.get("/api/user/chat/session").json()["key_id"]
        base = "/api/user/chat/dot"
        response = client.post(base + "/tasks", headers={
            **origin, "X-Chat2API-User-ID": owner,
        }, json={"goal": "Return the marker only", "model": "default",
                 "idempotency_key": str(uuid.uuid4())})
        assert response.status_code == 200, response.text
        task = response.json()["data"]
        running = app.state.dot_store.claim(owner, task["id"])
        rid = running["request_id"]
        with client.websocket_connect(f"/ws/extensions/{worker_id}?token={worker_token}") as ws:
            assert ws.receive_json()["type"] == "server.hello"
            assert worker_id in app.state.registry.online_client_ids()
            executor = ThreadPoolExecutor(max_workers=2)
            try:
                run = executor.submit(client.portal.call, app.state.dot_runtime.run, running)
                receive = executor.submit(ws.receive_json)
                request = receive.result(timeout=8)
                assert request["type"] == "chat.request" and request["request_id"] == rid
                ws.send_json({"type": "chat.delta", "request_id": rid, "delta": "DOT_"})
                ws.send_json({"type": "chat.completed", "request_id": rid,
                              "text": "DOT_VALID_LOCAL_WORKER"})
                run.result(timeout=12)
            finally:
                executor.shutdown(wait=False, cancel_futures=True)
        final = app.state.dot_store.get_task(owner, task["id"])
        row = app.state.telemetry.get(rid)
        assert final["request_id"] == row["request_id"] == rid
        assert row["api_key_id"] == key and row["client_id"] == worker_id
        assert row["web_chat_mode"] is True and row["status"] == "completed"
        assert row["execution_mode"] == "mode1"
        assert row["response_text_available"] is True
        assert not row.get("web_chat_fallback_available")
        assert final["status"] == "completed"
        assert final["result"] == row["response_text"] == "DOT_VALID_LOCAL_WORKER"


def _fixture(tmp_path, monkeypatch, *, multi=False):
    owner = "owner-a"
    key = "owned-key"
    principal = SimpleNamespace(key_id=key)
    rows = {}
    state = SimpleNamespace(
        telemetry=SimpleNamespace(get=rows.get,
            get_many_persisted=lambda ids: {rid: rows[rid] for rid in ids if rid in rows}),
        user_accounts=SimpleNamespace(owns_key=lambda user, kid: user == owner and kid == key),
    )
    store = dot.DotStore(tmp_path)
    task = store.create(owner, dot.DotGoal(
        goal="synthetic text-only proof", model="default",
        idempotency_key=uuid.uuid4(), multi_agent=multi))
    running = store.claim(owner, task["id"])
    runtime = dot.DotRuntime(SimpleNamespace(state=state), store)

    async def identity(app, uid):
        assert uid == owner
        return {"user_id": owner}, principal

    monkeypatch.setattr(dot, "resolve_dot_task_principal", identity)
    monkeypatch.setattr(dot, "check_dot_model", lambda *args: None)
    return runtime, store, running, rows, principal


def _terminal(rid, content, key="owned-key", **changes):
    return {"request_id": rid, "api_key_id": key, "web_chat_mode": True,
            "execution_mode": "mode1", "client_id": "worker-fixture",
            "status": "completed", "response_text_available": True,
            "response_text": content, **changes}


def _reply(rid, content, *, fallback=False):
    meta = {"request_id": rid, "api_key": {"key_id": "owned-key"}, "diagnostics": {}}
    if fallback:
        meta["fallback"] = {"kind": "worker_unavailable", "server_generated": True}
    return JSONResponse({"choices": [{"message": {"content": content}}], "chat2api": meta})


@pytest.mark.parametrize("case,expected", [
    ("real", "completed"),
    ("fallback", "failed"),
    ("fallback-contradiction", "failed"),
    ("cancel-during-fallback", "cancelled"),
    ("cancel-during-success", "cancelled"),
    ("failed-row", "failed"),
    ("wrong-request", "interrupted"),
    ("wrong-owner", "interrupted"),
    ("wrong-mode", "interrupted"),
    ("mode2", "interrupted"),
    ("missing-execution-mode", "interrupted"),
    ("missing-worker", "interrupted"),
    ("malformed-worker", "interrupted"),
    ("stale-receipt", "completed"),
    ("unavailable-text", "interrupted"),
    ("missing-row", "interrupted"),
])
def test_dot_runtime_never_copies_unowned_or_unverified_transport(
        tmp_path, monkeypatch, case, expected):
    runtime, store, task, rows, principal = _fixture(tmp_path, monkeypatch)
    rid = task["request_id"]
    calls = []
    fallback = case in {"fallback", "fallback-contradiction", "cancel-during-fallback"}
    text = "owned archive answer" if not fallback else "server fallback notice"

    async def adapter(body, request, unused, request_id, current_principal):
        assert request_id == rid and current_principal is principal
        calls.append(request_id)
        row = _terminal(rid, text)
        if case in {"fallback", "cancel-during-fallback"}:
            row.update(status="error", response_text="", response_text_available=False,
                       web_chat_fallback_available=True)
        elif case == "fallback-contradiction":
            row["web_chat_fallback_available"] = True
        elif case == "failed-row":
            row.update(status="error", response_text="", response_text_available=False)
        elif case == "wrong-request":
            row["request_id"] = "req_" + uuid.uuid4().hex
        elif case == "wrong-owner":
            row["api_key_id"] = "other-owner-key"
        elif case == "wrong-mode":
            row["web_chat_mode"] = False
        elif case == "mode2":
            row["execution_mode"] = "mode2"
        elif case == "missing-execution-mode":
            row.pop("execution_mode")
        elif case == "missing-worker":
            row.pop("client_id")
        elif case == "malformed-worker":
            row["client_id"] = {"id": "worker-fixture"}
        elif case == "unavailable-text":
            row["response_text_available"] = False
        if case != "missing-row":
            rows[rid] = row
        if case in {"cancel-during-fallback", "cancel-during-success"}:
            store.control(task["owner"], task["id"], "stop")
        # Even a different body of a valid success must not replace the exact
        # archived result. A forged notice is never a successful completion.
        return _reply("req_" + uuid.uuid4().hex if case == "stale-receipt" else rid,
                      "untrusted transport body", fallback=fallback)

    runtime.app.state.chat_completions_adapter = adapter
    asyncio.run(runtime.run(task))
    if store.get_task(task["owner"], task["id"])["status"] == "running":
        if case == "stale-receipt":
            assert asyncio.run(runtime.reconcile(task)) is True
        else:
            assert asyncio.run(runtime.reconcile(task)) is False
            monkeypatch.setattr(dot.time, "time", lambda: task["lease_until"] + 1)
            assert asyncio.run(runtime.reconcile(task)) is True
    final = store.get_task(task["owner"], task["id"])
    assert final["status"] == expected
    assert final["result"] == ("owned archive answer" if expected == "completed" else "")
    assert final["request_id"] == rid
    assert calls == [rid]
    assert store.due() == []


@pytest.mark.parametrize("mismatch", ["wrong-request", "fallback"])
def test_restart_reconciliation_rejects_wrong_id_and_fallback(tmp_path, monkeypatch, mismatch):
    runtime, store, task, rows, _ = _fixture(tmp_path, monkeypatch)
    rid = task["request_id"]
    if mismatch == "wrong-request":
        rows[rid] = _terminal("req_" + uuid.uuid4().hex, "private other task")
        assert asyncio.run(runtime.reconcile(task)) is False
        monkeypatch.setattr(dot.time, "time", lambda: task["lease_until"] + 1)
        expected = "interrupted"
    else:
        rows[rid] = _terminal(rid, "not model output", web_chat_fallback_available=True)
        expected = "failed"
    assert asyncio.run(runtime.reconcile(task)) is True
    final = store.get_task(task["owner"], task["id"])
    assert final["status"] == expected and final["result"] == ""
    assert final["request_id"] == rid and store.due() == []


@pytest.mark.parametrize("sub_fault", ["fallback", "wrong-request", "wrong-owner", "wrong-mode",
                                      "mode2", "missing-worker"])
@pytest.mark.parametrize("synthesis_fallback", [False, True])
def test_multi_agent_unowned_subrequest_not_used_as_finding_or_synthesis(
        tmp_path, monkeypatch, synthesis_fallback, sub_fault):
    runtime, store, task, rows, principal = _fixture(tmp_path, monkeypatch, multi=True)
    rid = task["request_id"]
    subids = runtime.agent_request_ids(task)[:3]
    calls = []

    async def adapter(body, request, unused, request_id, current_principal):
        calls.append(request_id)
        assert current_principal is principal
        if ((request_id == rid and synthesis_fallback)
                or (request_id == subids[0] and sub_fault == "fallback")):
            rows[request_id] = _terminal(request_id, "", status="error",
                                         response_text_available=False,
                                         web_chat_fallback_available=True)
            return _reply(request_id, "fake agent evidence", fallback=True)
        if request_id == subids[0]:
            row = _terminal(request_id, "fake agent evidence")
            if sub_fault == "wrong-request":
                row["request_id"] = subids[1]
            elif sub_fault == "wrong-owner":
                row["api_key_id"] = "other-owner-key"
            elif sub_fault == "mode2":
                row["execution_mode"] = "mode2"
            elif sub_fault == "missing-worker":
                row.pop("client_id")
            else:
                row["web_chat_mode"] = False
            rows[request_id] = row
            return _reply(request_id, "fake agent evidence")
        if request_id == rid:
            sent = str([m.content for m in body.messages])
            assert "fake agent evidence" not in sent
            text = "verified synthesis"
        else:
            text = "verified independent finding " + str(subids.index(request_id))
        rows[request_id] = _terminal(request_id, text)
        return _reply(request_id, text)

    runtime.app.state.chat_completions_adapter = adapter
    asyncio.run(runtime.run(task))
    final = store.get_task(task["owner"], task["id"])
    assert set(calls) == set(subids) | {rid} and len(calls) == 4
    assert final["status"] == ("failed" if synthesis_fallback else "completed")
    assert final["result"] == ("" if synthesis_fallback else "verified synthesis")
    with store.tx() as db:
        persisted = db.execute("SELECT content FROM dot_agent_partial_results WHERE owner=? AND task_id=?",
                               (task["owner"], task["id"])).fetchall()
    assert len(persisted) == 2
    assert all("fake agent evidence" not in row["content"] for row in persisted)


def test_stop_committed_at_model_fallback_failure_cas_wins(tmp_path, monkeypatch):
    runtime, store, task, rows, principal = _fixture(tmp_path, monkeypatch)
    rid = task["request_id"]
    original_finish = store.finish

    def racing_finish(owner, task_id, request_id, status, result="", error="", **kwargs):
        if status == "failed":
            store.control(owner, task_id, "stop")
        return original_finish(owner, task_id, request_id, status, result, error, **kwargs)

    monkeypatch.setattr(store, "finish", racing_finish)

    async def adapter(body, request, unused, request_id, current_principal):
        rows[rid] = _terminal(rid, "", status="error", response_text_available=False,
                              web_chat_fallback_available=True)
        return _reply(rid, "not a model answer", fallback=True)

    runtime.app.state.chat_completions_adapter = adapter
    asyncio.run(runtime.run(task))
    final = store.get_task(task["owner"], task["id"])
    assert final["status"] == "cancelled"
    assert final["result"] == "" and final["request_id"] == rid
