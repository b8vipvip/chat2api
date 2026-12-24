"""Behavioral tests for Worker auto-login dispatch, binding and acknowledgments."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.admin_auth import SESSION_COOKIE
from app.runtime_contract import CHROME_BRIDGE_BUNDLE_VERSION
from app.worker_auto_login_v153_patch import install_worker_auto_login_v153_patch


class FakeRegistry:
    def __init__(self) -> None:
        self.clients = {
            "windows-1": SimpleNamespace(connection_enabled=True, version=CHROME_BRIDGE_BUNDLE_VERSION, metadata={"extension_version": CHROME_BRIDGE_BUNDLE_VERSION}),
            "linux-bridge-1": SimpleNamespace(connection_enabled=True, version=CHROME_BRIDGE_BUNDLE_VERSION, metadata={"linux_worker_id": "linux-1", "extension_version": CHROME_BRIDGE_BUNDLE_VERSION}),
        }
        self.sockets = {
            name: SimpleNamespace(url=SimpleNamespace(scheme="wss"), client=SimpleNamespace(host="203.0.113.2"))
            for name in self.clients
        }
        self.sent: list[tuple[str, dict]] = []
        self.touched: list[tuple[str, dict | None]] = []

    def online_client_ids(self) -> list[str]:
        return list(self.sockets)

    async def send(self, client_id: str, payload: dict) -> None:
        self.sent.append((client_id, payload.copy()))

    async def touch(
        self, client_id: str, metadata: dict | None = None, *, websocket=None,
    ) -> bool:
        if websocket is not None and self.sockets.get(client_id) is not websocket:
            return False
        self.touched.append((client_id, metadata))
        return True


class FakeLinuxWorkers:
    def __init__(self) -> None:
        self.data = {"workers": {"linux-1": {"worker_id": "linux-1", "extension_client_id": "linux-bridge-1"}}}

    def worker_for_extension(self, client_id: str) -> dict | None:
        if client_id == "linux-bridge-1":
            return self.data["workers"]["linux-1"]
        return None


def make_client(data_dir: Path) -> tuple[TestClient, FastAPI, FakeRegistry, FakeLinuxWorkers]:
    app = FastAPI()
    registry = FakeRegistry()
    linux = FakeLinuxWorkers()
    app.state.settings = SimpleNamespace(data_dir=data_dir)
    app.state.registry = registry
    app.state.linux_workers = linux
    app.state.admin_sessions = SimpleNamespace(authenticate=lambda token: token == "test-admin")
    install_worker_auto_login_v153_patch(app)
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE, "test-admin")
    return client, app, registry, linux


def configured(client: TestClient, worker_id: str, *, totp: bool = True) -> None:
    payload = {
        "username": "example@example.com", "password": "dummy-test-password", "enabled": True,
    }
    if totp:
        payload["totp_secret"] = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    response = client.put(f"/api/admin/worker-login/{worker_id}", json=payload)
    assert response.status_code == 200, response.text


def test_worker_login_uses_persisted_registry_version_when_metadata_is_not_hydrated(tmp_path: Path) -> None:
    client, _app, registry, _linux = make_client(tmp_path)
    configured(client, "windows-1")
    registry.clients["windows-1"].metadata = {}
    registry.clients["windows-1"].version = CHROME_BRIDGE_BUNDLE_VERSION

    state = client.get("/api/admin/worker-login/windows-1").json()
    assert state["current_bridge_version"] == CHROME_BRIDGE_BUNDLE_VERSION
    assert state["bridge_compatible"] is True
    assert state["bridge_update_required"] is False

    response = client.post("/api/admin/worker-login/windows-1/trigger")
    assert response.status_code == 200, response.text
    assert registry.sent[-1][1]["type"] == "worker.login.start.v154"


def test_worker_login_refuses_stale_or_unknown_bridge_before_creating_attempt(tmp_path: Path) -> None:
    client, _app, registry, _linux = make_client(tmp_path)
    configured(client, "linux-1")
    registry.clients["linux-bridge-1"].metadata["extension_version"] = "0.22.402"

    state = client.get("/api/admin/worker-login/linux-1").json()
    assert state["current_bridge_version"] == "0.22.402"
    assert state["target_bridge_version"] == CHROME_BRIDGE_BUNDLE_VERSION
    assert state["bridge_compatible"] is False
    assert state["bridge_update_required"] is True

    response = client.post("/api/admin/worker-login/linux-1/trigger")
    assert response.status_code == 409
    assert "Worker Chrome Bridge 版本过旧" in response.json()["detail"]
    assert registry.sent == []
    assert client.get("/api/admin/worker-login/linux-1").json()["runtime"] == "idle"


def test_manual_required_handoff_survives_server_restart_and_blocks_auto_retry(tmp_path: Path) -> None:
    client, app, registry, _linux = make_client(tmp_path)
    configured(client, "windows-1")
    started = client.post("/api/admin/worker-login/windows-1/trigger")
    assert started.status_code == 200
    attempt_id = registry.sent[-1][1]["attempt_id"]
    asyncio.run(registry.touch("windows-1", {
        "worker_login_attempt_id": attempt_id,
        "worker_login_recovery_state": "manual_required",
        "worker_login_progress": "检测到额外验证，请人工完成",
    }))
    profile = app.state.worker_login_vault.get("windows-1")
    assert profile["manual_required_at"] > 0
    assert profile["manual_required_attempt_id"] == attempt_id

    # Simulate an upgrade from the previous release: the encrypted profile
    # predates the durable marker, but persisted Registry metadata remembers
    # that this Worker was handed to a human.
    profile.pop("manual_required_at", None)
    profile.pop("manual_required_attempt_id", None)
    app.state.worker_login_vault.put("windows-1", profile)
    checked = int(time.time() * 1000)
    new_registry = FakeRegistry()
    new_registry.clients["windows-1"].metadata.update({
        "worker_login_attempt_id": attempt_id,
        "worker_login_recovery_state": "manual_required",
        "chatgpt_login_state": "login_required",
        "chatgpt_login_confidence": "high",
        "chatgpt_login_checked_at_ms": checked,
    })
    new_app = FastAPI()
    new_app.state.settings = SimpleNamespace(data_dir=tmp_path)
    new_app.state.registry = new_registry
    new_app.state.linux_workers = FakeLinuxWorkers()
    new_app.state.admin_sessions = SimpleNamespace(authenticate=lambda token: token == "test-admin")
    install_worker_auto_login_v153_patch(new_app)
    restarted = TestClient(new_app)
    restarted.cookies.set(SESSION_COOKIE, "test-admin")
    migrated = new_app.state.worker_login_vault.get("windows-1")
    assert migrated["manual_required_at"] > 0
    login_required = {
        "chatgpt_login_state": "login_required",
        "chatgpt_login_confidence": "high",
        "chatgpt_login_checked_at_ms": checked,
    }
    asyncio.run(new_registry.touch("windows-1", login_required))
    asyncio.run(new_registry.touch("windows-1", {
        **login_required, "chatgpt_login_checked_at_ms": checked + 1,
    }))
    assert new_registry.sent == []
    state = restarted.get("/api/admin/worker-login/windows-1").json()
    assert state["runtime"] == "manual_required"
    assert state["progress"].startswith("上次自动登录已安全交由人工验证")
    assert state["recent_failures"] == 0

    # Explicit administrator retry clears the durable hand-off and dispatches.
    retry = restarted.post("/api/admin/worker-login/windows-1/trigger")
    assert retry.status_code == 200
    assert retry.json()["queued"] is True
    assert new_registry.sent[-1][1]["type"] == "worker.login.start.v154"
    assert "manual_required_at" not in new_app.state.worker_login_vault.get("windows-1")


def test_worker_login_secure_dispatch_and_secret_isolation(tmp_path: Path) -> None:
    client, _app, registry, _linux = make_client(tmp_path)
    configured(client, "windows-1")
    response = client.post("/api/admin/worker-login/windows-1/trigger")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "automating"
    assert response.json()["transport_secure"] is True
    assert response.json()["transport_scheme"] == "wss"
    assert response.json()["command_type"] == "worker.login.start.v154"
    target, message = registry.sent[-1]
    assert target == "windows-1"
    assert message["type"] == "worker.login.start.v154"
    assert message["username"] == "example@example.com"
    assert message["password"] == "dummy-test-password"
    assert "totp_secret" not in message
    assert "code" not in message
    assert "password" not in str(response.json())
    assert "totp_secret" not in str(client.get("/api/admin/worker-login/windows-1").json())
    attempt_id = message["attempt_id"]

    asyncio.run(registry.touch("windows-1", {
        "worker_login_attempt_id": attempt_id,
        "worker_login_recovery_state": "waiting_otp",
        "worker_login_totp_request_attempt_id": attempt_id,
    }))
    assert registry.sent[-1][1]["type"] == "worker.login.totp.v154"
    assert len(registry.sent[-1][1]["code"]) == 6
    assert "totp_secret" not in registry.sent[-1][1]
    state = client.get("/api/admin/worker-login/windows-1").json()
    assert state["runtime"] == "waiting_otp"

    # Wrong attempt ID must never be able to fetch another code.
    count = len(registry.sent)
    asyncio.run(registry.touch("windows-1", {
        "worker_login_totp_request_attempt_id": "wrong-id",
    }))
    assert len(registry.sent) == count


def test_remote_plaintext_socket_gets_manual_fallback_without_credentials(tmp_path: Path) -> None:
    client, _app, registry, _linux = make_client(tmp_path)
    registry.sockets["windows-1"] = SimpleNamespace(
        url=SimpleNamespace(scheme="ws"), client=SimpleNamespace(host="203.0.113.10")
    )
    configured(client, "windows-1")
    response = client.post("/api/admin/worker-login/windows-1/trigger")
    assert response.status_code == 200, response.text
    assert response.json()["transport_secure"] is False
    message = registry.sent[-1][1]
    assert message["type"] == "worker.login.open.v153"
    assert "username" not in message
    assert "password" not in message

    # Even manual fallback stays correlated to its real login task.
    asyncio.run(registry.touch("windows-1", {
        "worker_login_attempt_id": message["attempt_id"],
        "worker_login_recovery_state": "manual_required",
        "worker_login_progress": "检测到额外验证，请人工完成",
    }))
    state = client.get("/api/admin/worker-login/windows-1").json()
    assert state["runtime"] == "manual_required"
    assert state["progress"] == "检测到额外验证，请人工完成"
    assert state["recent_failures"] == 0

    # A terminal human hand-off must never be reclassified as a timeout,
    # and passive login probes must not launch another unattended attempt.
    import app.worker_auto_login_v153_patch as login_patch
    original = login_patch.time.monotonic
    monkeypatch_value = original() + 181
    login_patch.time.monotonic = lambda: monkeypatch_value
    try:
        later = client.get("/api/admin/worker-login/windows-1").json()
        assert later["runtime"] == "manual_required"
        assert later["recent_failures"] == 0
        checked = int(time.time() * 1000)
        asyncio.run(registry.touch("windows-1", {
            "chatgpt_login_state": "login_required",
            "chatgpt_login_confidence": "high",
            "chatgpt_login_checked_at_ms": checked,
        }))
        asyncio.run(registry.touch("windows-1", {
            "chatgpt_login_state": "login_required",
            "chatgpt_login_confidence": "high",
            "chatgpt_login_checked_at_ms": checked + 1,
        }))
        assert len(registry.sent) == 1
    finally:
        login_patch.time.monotonic = original

    # An explicit administrator retry remains possible after the hand-off.
    retry = client.post("/api/admin/worker-login/windows-1/trigger")
    assert retry.status_code == 200
    assert retry.json()["queued"] is True
    assert len(registry.sent) == 2


def test_linux_binding_is_authoritative_before_sending_secrets(tmp_path: Path) -> None:
    client, _app, registry, linux = make_client(tmp_path)
    configured(client, "linux-1")
    ok = client.post("/api/admin/worker-login/linux-1/trigger")
    assert ok.status_code == 200
    assert registry.sent[-1][0] == "linux-bridge-1"

    # After a binding change, no account credentials may go to the old Bridge.
    registry.sent.clear()
    linux.data["workers"]["linux-1"]["extension_client_id"] = "windows-1"
    bad = client.post("/api/admin/worker-login/linux-1/trigger")
    assert bad.status_code == 409
    assert not registry.sent


def test_recovery_ignores_duplicate_login_probes_and_stale_success(tmp_path: Path) -> None:
    client, _app, registry, _linux = make_client(tmp_path)
    configured(client, "windows-1")
    checked = int(time.time() * 1000) - 100
    login_required = {
        "chatgpt_login_state": "login_required",
        "chatgpt_login_confidence": "high",
        "chatgpt_login_checked_at_ms": checked,
    }
    asyncio.run(registry.touch("windows-1", login_required))
    asyncio.run(registry.touch("windows-1", login_required))
    assert registry.sent == []

    asyncio.run(registry.touch("windows-1", {**login_required, "chatgpt_login_checked_at_ms": checked + 1}))
    assert registry.sent[-1][1]["type"] == "worker.login.start.v154"
    attempt_id = registry.sent[-1][1]["attempt_id"]
    started = registry.sent[-1][1]["started_at_ms"]
    # An old ready observation must not confirm a new attempt.
    asyncio.run(registry.touch("windows-1", {
        "chatgpt_login_state": "ready",
        "chatgpt_login_composer_ready": True,
        "chatgpt_login_checked_at_ms": started - 1,
    }))
    assert client.get("/api/admin/worker-login/windows-1").json()["runtime"] == "automating"
    asyncio.run(registry.touch("windows-1", {
        "chatgpt_login_state": "ready",
        "chatgpt_login_composer_ready": True,
        "chatgpt_login_checked_at_ms": int(time.time() * 1000),
    }))
    assert client.get("/api/admin/worker-login/windows-1").json()["runtime"] == "logged_in"


def test_three_failed_logins_pause_automatic_retry_but_manual_trigger_is_allowed(tmp_path: Path) -> None:
    client, _app, registry, _linux = make_client(tmp_path)
    configured(client, "windows-1")
    for _ in range(3):
        result = client.post("/api/admin/worker-login/windows-1/trigger")
        assert result.status_code == 200, result.text
        attempt_id = registry.sent[-1][1]["attempt_id"]
        asyncio.run(registry.touch("windows-1", {
            "worker_login_attempt_id": attempt_id,
            "worker_login_recovery_state": "failed",
        }))
    assert client.get("/api/admin/worker-login/windows-1").json()["recent_failures"] == 3
    count = len(registry.sent)
    checked = int(time.time() * 1000) - 100
    for i in range(2):
        asyncio.run(registry.touch("windows-1", {
            "chatgpt_login_state": "login_required",
            "chatgpt_login_confidence": "high",
            "chatgpt_login_checked_at_ms": checked + i,
        }))
    assert len(registry.sent) == count
    assert client.get("/api/admin/worker-login/windows-1").json()["runtime"] == "paused"
    # A deliberate administrator-triggered retry remains possible.
    forced = client.post("/api/admin/worker-login/windows-1/trigger")
    assert forced.status_code == 200
    assert forced.json()["queued"] is True
    assert len(registry.sent) == count + 1


def test_missing_totp_uses_interactive_challenge_fallback(tmp_path: Path) -> None:
    client, _app, registry, _linux = make_client(tmp_path)
    configured(client, "windows-1", totp=False)
    result = client.post("/api/admin/worker-login/windows-1/trigger")
    assert result.status_code == 200
    attempt = registry.sent[-1][1]["attempt_id"]
    asyncio.run(registry.touch("windows-1", {
        "worker_login_attempt_id": attempt,
        "worker_login_recovery_state": "waiting_otp",
        "worker_login_totp_request_attempt_id": attempt,
    }))
    client_id, message = registry.sent[-1]
    assert client_id == "windows-1"
    assert message == {"type": "worker.login.totp_unavailable.v154", "attempt_id": attempt}


def test_manual_takeover_cancels_autofill_before_opening_interactive_window(tmp_path: Path) -> None:
    client, _app, registry, _linux = make_client(tmp_path)
    configured(client, "windows-1")
    original = client.post("/api/admin/worker-login/windows-1/trigger")
    assert original.status_code == 200
    attempt = original.json()["attempt_id"]
    manual = client.post("/api/admin/worker-login/windows-1/manual")
    assert manual.status_code == 200, manual.text
    assert manual.json()["attempt_id"] == attempt
    cancel, opening = [row[1] for row in registry.sent[-2:]]
    assert cancel == {"type": "worker.login.cancel.v154", "attempt_id": attempt}
    assert opening == {
        "type": "worker.login.open.v153",
        "worker_id": "windows-1",
        "attempt_id": attempt,
    }
    assert client.get("/api/admin/worker-login/windows-1").json()["runtime"] == "manual_required"



def test_worker_login_status_requires_fresh_ready_composer_evidence(tmp_path: Path) -> None:
    client, _app, registry, _linux = make_client(tmp_path)
    configured(client, "windows-1")
    registry.clients["windows-1"].metadata = {
        "extension_version": CHROME_BRIDGE_BUNDLE_VERSION,
        "chatgpt_login_state": "ready",
        "chatgpt_login_composer_ready": True,
        "chatgpt_login_checked_at_ms": int(time.time() * 1000),
    }
    assert client.get("/api/admin/worker-login/windows-1").json()["is_logged_in"] is True

    registry.clients["windows-1"].metadata["chatgpt_login_checked_at_ms"] = int(time.time() * 1000) - 60000
    stale = client.get("/api/admin/worker-login/windows-1").json()
    assert stale["is_logged_in"] is False
    assert stale["login_state"] == "stale"


def test_worker_account_logout_is_worker_scoped_and_correlated(tmp_path: Path) -> None:
    client, _app, registry, _linux = make_client(tmp_path)
    configured(client, "windows-1")
    registry.clients["windows-1"].metadata = {
        "extension_version": CHROME_BRIDGE_BUNDLE_VERSION,
        "chatgpt_login_state": "ready",
        "chatgpt_login_composer_ready": True,
        "chatgpt_login_checked_at_ms": int(time.time() * 1000),
    }

    response = client.post("/api/admin/worker-login/windows-1/logout")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "logging_out"
    target, command = registry.sent[-1]
    assert target == "windows-1"
    assert command["type"] == "worker.login.logout.v157"
    assert command["worker_id"] == "windows-1"
    assert command["attempt_id"] == response.json()["attempt_id"]
    assert "password" not in command
    assert "totp_secret" not in command
    assert "code" not in command

    asyncio.run(registry.touch("windows-1", {
        "worker_login_attempt_id": command["attempt_id"],
        "worker_login_recovery_state": "logging_out",
        "worker_login_progress": "已打开账户菜单，正在查找退出入口",
    }))
    state = client.get("/api/admin/worker-login/windows-1").json()
    assert state["runtime"] == "logging_out"
    assert state["progress"] == "已打开账户菜单，正在查找退出入口"

    asyncio.run(registry.touch("windows-1", {
        "worker_login_attempt_id": command["attempt_id"],
        "worker_login_recovery_state": "logged_out",
        "worker_login_progress": "Worker 已确认 ChatGPT 会话退出",
    }))
    assert client.get("/api/admin/worker-login/windows-1").json()["runtime"] == "logged_out"


def test_linux_worker_logout_targets_only_its_bound_extension(tmp_path: Path) -> None:
    client, _app, registry, _linux = make_client(tmp_path)
    configured(client, "linux-1")
    response = client.post("/api/admin/worker-login/linux-1/logout")
    assert response.status_code == 200, response.text
    target, command = registry.sent[-1]
    assert target == "linux-bridge-1"
    assert command["worker_id"] == "linux-1"
    assert command["type"] == "worker.login.logout.v157"



def test_worker_login_timeout_has_terminal_reason(tmp_path: Path, monkeypatch) -> None:
    import app.worker_auto_login_v153_patch as login_patch

    client, _app, registry, _linux = make_client(tmp_path)
    configured(client, "windows-1")
    response = client.post("/api/admin/worker-login/windows-1/trigger")
    assert response.status_code == 200
    before = client.get("/api/admin/worker-login/windows-1").json()
    assert before["runtime"] == "automating"

    original = login_patch.time.monotonic
    monkeypatch.setattr(login_patch.time, "monotonic", lambda: original() + 181)
    timed_out = client.get("/api/admin/worker-login/windows-1").json()
    assert timed_out["runtime"] == "timeout"
    assert "180 秒" in timed_out["progress"]
    assert timed_out["recent_failures"] == 1


def test_login_injection_failure_ack_is_visible_and_counted(tmp_path: Path) -> None:
    client, _app, registry, _linux = make_client(tmp_path)
    configured(client, "windows-1")
    response = client.post("/api/admin/worker-login/windows-1/trigger")
    assert response.status_code == 200
    attempt_id = response.json()["attempt_id"]

    asyncio.run(registry.touch("windows-1", {
        "worker_login_attempt_id": attempt_id,
        "worker_login_recovery_state": "failed",
        "worker_login_progress": "无法在登录标签页执行自动化脚本（Error），请检查 Worker 扩展权限或更新扩展",
    }))
    state = client.get("/api/admin/worker-login/windows-1").json()
    assert state["runtime"] == "failed"
    assert "自动化脚本" in state["progress"]
    assert state["recent_failures"] == 1
