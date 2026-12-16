import json
import uuid

import pytest

from app.dot_v1 import DotGoal, DotProactiveRule, DotStore, DotUserSettings


def make_goal(text, conversation_id=None, task_id=None, provider=""):
    return DotGoal(
        goal=text,
        model="default",
        idempotency_key=task_id or uuid.uuid4(),
        conversation_id=uuid.UUID(conversation_id) if conversation_id else None,
        provider=provider,
    )


def test_dot_conversation_history_is_persistent_and_owner_scoped(tmp_path):
    store = DotStore(tmp_path)
    conversation = store.create_conversation("owner-a", "项目修复")
    first = store.create("owner-a", make_goal("检查 CI 失败", conversation["id"]))
    claimed = store.claim("owner-a", first["id"])
    completed = store.finish(
        "owner-a", first["id"], claimed["request_id"], "completed", "已定位到测试断言问题"
    )
    assert completed["conversation_id"] == conversation["id"]

    second = store.create("owner-a", make_goal("按刚才的结论修复并验证", conversation["id"]))
    history = json.loads(second["conversation_context"])
    assert history == [
        {"role": "user", "content": "检查 CI 失败"},
        {"role": "assistant", "content": "已定位到测试断言问题"},
    ]

    summary = store.conversations("owner-a")
    assert summary[0]["id"] == conversation["id"]
    assert summary[0]["title"] == "项目修复"
    assert summary[0]["task_count"] == 2
    assert [row["id"] for row in store.conversation_tasks("owner-a", conversation["id"])] == [
        first["id"], second["id"]
    ]
    with pytest.raises(KeyError):
        store.conversation_tasks("owner-b", conversation["id"])
    with pytest.raises(KeyError):
        store.rename_conversation("owner-b", conversation["id"], "越权修改")

    renamed = store.rename_conversation("owner-a", conversation["id"], "主线修复")
    assert renamed["title"] == "主线修复"


def test_dot_conversation_id_is_bound_to_idempotency_key(tmp_path):
    store = DotStore(tmp_path)
    first_conversation = store.create_conversation("owner", "A")
    second_conversation = store.create_conversation("owner", "B")
    task_id = uuid.uuid4()
    first_body = make_goal("同一个请求", first_conversation["id"], task_id)
    first = store.create("owner", first_body)
    assert store.create("owner", first_body)["id"] == first["id"]
    with pytest.raises(ValueError, match="idempotency key already used"):
        store.create("owner", make_goal("同一个请求", second_conversation["id"], task_id))


def test_dot_user_settings_are_server_persisted_and_validated(tmp_path):
    store = DotStore(tmp_path)
    settings = DotUserSettings(
        default_model="default",
        default_provider="github",
        use_memory=True,
        multi_agent=True,
        dynamic_agents=True,
        proactive_enabled=False,
    )
    saved = store.user_settings("owner", settings)
    assert saved == {
        "default_model": "default",
        "default_provider": "github",
        "use_memory": True,
        "multi_agent": True,
        "dynamic_agents": True,
        "desktop_vision": False,
        "proactive_enabled": False,
    }
    assert DotStore(tmp_path).user_settings("owner") == saved
    with pytest.raises(ValueError, match="动态 Agent"):
        store.user_settings("other", DotUserSettings(dynamic_agents=True))
    desktop = store.user_settings("desktop-owner", DotUserSettings(
        default_provider="desktop_session", desktop_vision=True
    ))
    assert desktop["desktop_vision"] is True


def test_dot_legacy_tasks_are_migrated_to_individual_conversations(tmp_path):
    store = DotStore(tmp_path)
    task = store.create("owner", make_goal("历史任务"))
    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET conversation_id='' WHERE owner=? AND id=?", ("owner", task["id"]))
        db.execute("DELETE FROM dot_conversations WHERE owner=? AND id=?", ("owner", task["conversation_id"]))

    migrated = DotStore(tmp_path)
    rows = migrated.conversations("owner")
    assert len(rows) == 1
    assert rows[0]["id"] == task["id"]
    assert rows[0]["title"] == "历史任务"
    assert migrated.conversation_tasks("owner", task["id"])[0]["id"] == task["id"]

def test_dot_proactive_runs_share_a_persistent_conversation(tmp_path):
    store = DotStore(tmp_path)
    rule = store.create_proactive_rule(
        "owner",
        DotProactiveRule(goal="检查新的失败 Actions", model="default", interval_seconds=3600),
    )
    assert rule["conversation_id"]
    with store.tx() as db:
        db.execute("UPDATE dot_proactive_rules SET next_run=0 WHERE owner=? AND id=?", ("owner", rule["id"]))
    due = store.due_proactive_rules()
    assert any(item["id"] == rule["id"] for item in due)
    task = store.materialize_proactive_rule("owner", rule["id"])
    assert task["conversation_id"] == rule["conversation_id"]
    assert store.conversation_tasks("owner", rule["conversation_id"])[0]["id"] == task["id"]

    store.user_settings("owner", DotUserSettings(proactive_enabled=False))
    assert not any(item["id"] == rule["id"] for item in store.due_proactive_rules())


def test_dot_workspace_api_scopes_conversations_and_settings(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import app.dot_v1 as module

    async def identity(request):
        owner = request.headers.get("x-test-owner")
        if not owner:
            from fastapi import HTTPException
            raise HTTPException(401)
        return {"user_id": owner, "is_guest": False}, SimpleNamespace(key_id=owner)

    monkeypatch.setattr(module, "resolve_web_chat_principal", identity)
    monkeypatch.setattr(module, "web_chat_model_decision", lambda *args: {"allowed": True})
    monkeypatch.setattr(module, "selection_binding", lambda app, owner, provider: "test-binding" if provider else "")
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)
    module.install_dot_v1(app)
    client = TestClient(app)
    a = {"x-test-owner": "owner-a", "X-Chat2API-User-ID": "owner-a", "Origin": "http://testserver"}
    b = {"x-test-owner": "owner-b", "X-Chat2API-User-ID": "owner-b", "Origin": "http://testserver"}
    base = "/api/user/chat/dot"

    settings = {
        "default_model": "default",
        "default_provider": "",
        "use_memory": True,
        "multi_agent": False,
        "dynamic_agents": False,
        "proactive_enabled": True,
    }
    assert client.put(base + "/settings", headers=a, json=settings).status_code == 200
    assert client.get(base + "/settings", headers=a).json()["use_memory"] is True
    assert client.get(base + "/settings", headers=b).json()["use_memory"] is False

    created = client.post(base + "/conversations", headers=a, json={"title": "测试对话"})
    assert created.status_code == 200
    conversation_id = created.json()["data"]["id"]
    body = {
        "goal": "检查一个问题",
        "model": "default",
        "idempotency_key": str(uuid.uuid4()),
        "conversation_id": conversation_id,
    }
    task = client.post(base + "/tasks", headers=a, json=body)
    assert task.status_code == 200
    assert task.json()["data"]["conversation_id"] == conversation_id
    assert client.get(base + "/conversations/" + conversation_id, headers=a).json()["data"][0]["goal"] == "检查一个问题"
    assert client.get(base + "/conversations/" + conversation_id, headers=b).status_code == 404
    assert client.get(base + "/conversations", headers=b).json()["data"] == []

    desktop_settings = {
        "default_model": "default",
        "default_provider": "desktop_session",
        "use_memory": False,
        "multi_agent": False,
        "dynamic_agents": False,
        "desktop_vision": True,
        "proactive_enabled": True,
    }
    assert client.put(base + "/settings", headers=a, json=desktop_settings).status_code == 200
    desktop_body = {
        "goal": "检查桌面画面",
        "model": "default",
        "provider": "desktop_session",
        "desktop_vision": True,
        "idempotency_key": str(uuid.uuid4()),
        "conversation_id": conversation_id,
    }
    monkeypatch.delenv("CHAT2API_DOT_DESKTOP_VISION_ENABLED", raising=False)
    desktop_task = client.post(base + "/tasks", headers=a, json=desktop_body)
    assert desktop_task.status_code == 409  # Per-user preference cannot bypass the server-wide safety gate.

    monkeypatch.setenv("CHAT2API_DOT_DESKTOP_VISION_ENABLED", "1")
    desktop_task = client.post(base + "/tasks", headers=a, json=desktop_body)
    assert desktop_task.status_code == 200
    assert desktop_task.json()["data"]["desktop_vision"] is True



def test_dot_workspace_exposes_only_persisted_file_save_and_download_controls():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    source = (root / "app" / "dot_workspace_v2.js").read_text(encoding="utf-8")
    runner = (root / "scripts" / "dot_compute_runner.py").read_text(encoding="utf-8")
    adapter = (root / "app" / "dot_compute_v1.py").read_text(encoding="utf-8")
    assert "保存工作区" in source
    assert "保存并关闭桌面" in source
    assert "state.fileConfigByTask[task.id]===true" in source
    assert "loadWorkspaceFiles" in source
    assert "for(const task of desktopTasks)" in source
    assert "Promise.all(desktopTasks.map" not in source
    assert "/files/download?path=" in source
    assert "此工作空间尚无独立文件附件" not in source
    assert '"list_workspace","download_workspace_file"' in runner
    assert '"list_workspace","download_workspace_file"' in adapter
    assert 'const manual=task.status==="paused"&&!task.stop_requested&&(!desktop||!!task.has_frame);' in source
    assert "正在执行当前人工操作，请等待完成后再继续接管。" in source
    assert "const keepBottom=root.scrollHeight-root.scrollTop-root.clientHeight<80;" in source
    assert 'window.addEventListener("pageshow"' in source
    assert 'document.addEventListener("visibilitychange"' in source



def test_dot_conversation_context_never_crosses_tool_provider_boundaries(tmp_path):
    store = DotStore(tmp_path)
    conversation = store.create_conversation("owner", "多工具对话")
    gmail_task = store.create("owner", make_goal("读取客户邮件", conversation["id"], provider="gmail"))
    claimed = store.claim("owner", gmail_task["id"])
    store.finish("owner", gmail_task["id"], claimed["request_id"], "completed", "邮件中包含私有客户资料")

    github_task = store.create("owner", make_goal("检查仓库 CI", conversation["id"], provider="github"))
    assert json.loads(github_task["conversation_context"]) == []

    next_gmail_task = store.create("owner", make_goal("继续总结同一邮件", conversation["id"], provider="gmail"))
    history = json.loads(next_gmail_task["conversation_context"])
    assert history == [
        {"role": "user", "content": "读取客户邮件"},
        {"role": "assistant", "content": "邮件中包含私有客户资料"},
    ]



def test_dot_workspace_conversation_list_exposes_owner_scoped_rename_action():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "dot_workspace_v2.js").read_text(encoding="utf-8")
    assert "重命名对话" in source
    assert 'api(base+"/conversations/"+encodeURIComponent(item.id),"PATCH"' in source
