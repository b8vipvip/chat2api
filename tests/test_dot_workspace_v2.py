import json
import uuid

import pytest

from app.dot_v1 import DotGoal, DotProactiveRule, DotStore, DotUserSettings


def make_goal(text, conversation_id=None, task_id=None):
    return DotGoal(
        goal=text,
        model="default",
        idempotency_key=task_id or uuid.uuid4(),
        conversation_id=uuid.UUID(conversation_id) if conversation_id else None,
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
        "proactive_enabled": False,
    }
    assert DotStore(tmp_path).user_settings("owner") == saved
    with pytest.raises(ValueError, match="动态 Agent"):
        store.user_settings("other", DotUserSettings(dynamic_agents=True))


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

    with store.tx() as db:
        db.execute("UPDATE dot_user_settings SET proactive_enabled=0 WHERE owner=?", ("owner",))
    assert not any(item["id"] == rule["id"] for item in store.due_proactive_rules())
