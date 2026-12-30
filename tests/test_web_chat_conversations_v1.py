from __future__ import annotations

import asyncio
import base64
from pathlib import Path
import json
import shutil
import sqlite3
import subprocess
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.config import Settings
from app.control_plane_v1_patch import install_control_plane_v1
from app.main import create_app
from app.user_commerce import USER_SESSION_COOKIE
from app.user_console_v104_patch import install_user_console_v104_patch
from app.web_chat_conversations_v1 import (
    WebChatConversationStoreV1, _limit_assistant_text, _normalize_content,
    _normalize_plugin_checkpoint, _normalize_tool_events, normalize_conversation,
)
from app.web_chat_integration_v1 import install_web_chat_features_v1


def _install_web_chat_test_features(app) -> None:
    install_control_plane_v1(app)
    shared_key, _shared_token = asyncio.run(app.state.api_keys.create("Web Chat conversation test shared"))
    app.state.control_plane.update_client({"api_key_id": shared_key["key_id"]})
    install_user_console_v104_patch(app)
    install_web_chat_features_v1(app)


def _conversation(conversation_id: str, *, title: str = "跨设备会话") -> dict:
    return {
        "id": conversation_id,
        "title": title,
        "model": "gpt-5.6-sol",
        "apiKeyId": "",
        "createdAt": "2026-11-20T00:00:00Z",
        "updatedAt": "2026-11-20T00:00:01Z",
        "messages": [
            {
                "id": "message_user_0001",
                "role": "user",
                "content": "请记住这个会话",
                "createdAt": "2026-11-20T00:00:00Z",
                "requestId": "",
                "pending": False,
                "recoveryStatus": "",
                "lastEventId": 0,
            },
            {
                "id": "message_assistant_01",
                "role": "assistant",
                "content": "已保存到服务端。",
                "createdAt": "2026-11-20T00:00:01Z",
                "requestId": "",
                "pending": False,
                "recoveryStatus": "completed",
                "lastEventId": 0,
            },
        ],
    }


def test_server_accepts_long_assistant_worker_output_with_bounded_message_limit() -> None:
    import pytest

    long_reply = "长" * 200_000
    normalized, has_attachments = _normalize_content(long_reply, "assistant")
    assert normalized == long_reply
    assert has_attachments is False
    with pytest.raises(ValueError, match="message content is too large"):
        _normalize_content("x" * 256_001, "assistant")
    bounded = _limit_assistant_text("x" * 300_000)
    assert len(bounded) == 256_000
    assert bounded.endswith("[回答超过 Web Chat 的 256,000 字符上限，后续内容未保存]")


def test_media_playback_checkpoint_is_owner_bound_persistent_and_non_regressing(tmp_path: Path) -> None:
    store = WebChatConversationStoreV1(tmp_path)
    conversation = _conversation("c2a_media_store_000001")
    request_id = "req_media_playback_0001"
    conversation["messages"][1]["requestId"] = request_id
    saved, row = store.upsert("usr_owner", conversation, 0)
    assert saved and row is not None and row["revision"] == 1
    saved, row = store.update_media_playback(
        "usr_owner", conversation["id"], "message_assistant_01",
        request_id, "gen_media_file_12345678", 42_000, 200,
    )
    assert saved and row is not None and row["revision"] == 2
    assert row["messages"][1]["mediaPlayback"][0]["positionMs"] == 42_000
    saved, row = store.update_media_playback(
        "usr_owner", conversation["id"], "message_assistant_01",
        request_id, "gen_media_file_12345678", 1_000, 199,
    )
    assert saved and row is not None and row["revision"] == 2
    assert row["messages"][1]["mediaPlayback"][0]["positionMs"] == 42_000
    # Duplicate and stale equal-timestamp checkpoints must not advance revisions.
    for position in (42_000, 1_000):
        saved, row = store.update_media_playback(
            "usr_owner", conversation["id"], "message_assistant_01",
            request_id, "gen_media_file_12345678", position, 200,
        )
        assert saved and row["revision"] == 2
        assert row["messages"][1]["mediaPlayback"][0]["positionMs"] == 42_000
    saved, row = store.update_media_playback(
        "usr_owner", conversation["id"], "message_assistant_01",
        request_id, "gen_media_file_12345678", 1_000, 201,
    )
    assert saved and row is not None and row["revision"] == 3
    assert row["messages"][1]["mediaPlayback"][0]["positionMs"] == 1_000
    denied, _ = store.update_media_playback(
        "usr_other", conversation["id"], "message_assistant_01",
        request_id, "gen_media_file_12345678", 5_000, 202,
    )
    assert denied is False
    wrong_request, _ = store.update_media_playback(
        "usr_owner", conversation["id"], "message_assistant_01",
        "req_other_playback_0001", "gen_media_file_12345678", 5_000, 203,
    )
    assert wrong_request is False
    reopened = WebChatConversationStoreV1(tmp_path)
    restored = reopened.list_for_user("usr_owner")[0]
    assert restored["messages"][1]["mediaPlayback"][0]["positionMs"] == 1_000


def test_conversation_store_persists_owner_scoped_rows_and_revision_tombstones(tmp_path: Path) -> None:
    store = WebChatConversationStoreV1(tmp_path)
    conversation = _conversation("c2a_persist_test_0001")
    saved, row = store.upsert("usr_owner", conversation, 0)
    assert saved is True
    assert row is not None
    assert row["revision"] == 1
    assert row["deleted"] is False

    # A new store instance models a process restart / another application worker.
    reopened = WebChatConversationStoreV1(tmp_path)
    owner_rows = reopened.list_for_user("usr_owner")
    assert len(owner_rows) == 1
    assert owner_rows[0]["messages"][1]["content"] == "已保存到服务端。"
    assert owner_rows[0]["revision"] == 1
    assert reopened.list_for_user("usr_other") == []

    stale_saved, latest = reopened.upsert("usr_owner", conversation, 0)
    assert stale_saved is False
    assert latest is not None and latest["revision"] == 1

    deleted, tombstone = reopened.delete("usr_owner", conversation["id"], 1)
    assert deleted is True
    assert tombstone is not None
    assert tombstone["deleted"] is True
    assert tombstone["revision"] == 2
    assert tombstone["messages"] == []
    assert reopened.list_for_user("usr_owner")[0]["deleted"] is True


def test_web_chat_conversation_api_auth_ownership_sync_and_conflicts(tmp_path: Path) -> None:
    settings = Settings(
        CHAT2API_API_KEY="web-chat-conversation-master-key",
        CHAT2API_DATA_DIR=str(tmp_path),
    )
    app = create_app(settings)
    _install_web_chat_test_features(app)

    with TestClient(app) as client:
        client.headers.update({"Origin": "http://testserver"})
        unauthenticated = client.get("/api/user/chat/conversations")
        assert unauthenticated.status_code == 401
        assert unauthenticated.headers["cache-control"] == "private, no-store"
        assert "cookie" in {value.strip().lower() for value in unauthenticated.headers["vary"].split(",")}

        owner = client.post(
            "/api/user/register",
            headers={"Origin": "http://testserver"},
            json={"email": "conversation-owner@example.test", "password": "conversation-owner-password"},
        )
        assert owner.status_code == 200, owner.text
        owner_cookie = client.cookies.get(USER_SESSION_COOKIE)
        key = client.post(
            "/api/user/keys",
            headers={"Origin": "http://testserver"},
            json={"name": "conversation key"},
        )
        assert key.status_code == 200, key.text
        key_id = key.json()["key"]["key_id"]

        conversation_id = "c2a_sync_test_000001"
        conversation = _conversation(conversation_id)
        conversation["apiKeyId"] = key_id
        conversation["messages"][1]["lastEventId"] = 42
        conversation["messages"][1]["references"] = [
            {
                "id": f"turn0search{index}",
                "url": f"https://docs{index}.python.org/reference/",
                "title": f"Python source {index}",
                "snippet": f"Reference snippet {index}",
            }
            for index in range(8)
        ] + [{"id": "unsafe", "url": "javascript:alert(1)", "title": "Unsafe"}]
        conversation["messages"][1]["toolEvents"] = [{
            "toolName": "browser.search", "callId": "call-123",
            "resultId": "result-123", "status": "completed",
            "arguments": '{"query":"Mode 1"}',
            "output": "Found two relevant pages.",
            "resultPreview": json.dumps({"tool":"github.list_pull_review_threads",
                "results":[{"thread_id":"PRRT_42","comments_next_cursor":"x"*3000}]}),
            "references": [{
                "id": "turn0search0",
                "url": "https://docs.python.org/3/library/",
                "title": "Python documentation",
                "snippet": "Official library reference",
            }],
        }]
        created = client.put(
            f"/api/user/chat/conversations/{conversation_id}",
            json={"expected_revision": 0, "conversation": conversation},
        )
        assert created.status_code == 200, created.text
        assert created.json()["conversation"]["revision"] == 1
        assert created.json()["conversation"]["messages"][1]["toolEvents"][0]["toolName"] == "browser.search"
        assert created.json()["conversation"]["messages"][1]["toolEvents"][0]["output"] == "Found two relevant pages."
        assert created.json()["conversation"]["messages"][1]["toolEvents"][0]["resultPreview"] == conversation["messages"][1]["toolEvents"][0]["resultPreview"]
        assert created.json()["conversation"]["messages"][1]["toolEvents"][0]["references"][0]["id"] == "turn0search0"
        assert created.json()["conversation"]["messages"][1]["toolEvents"][0]["references"][0]["url"] == "https://docs.python.org/3/library/"
        assert created.json()["conversation"]["messages"][1]["lastEventId"] == 42
        persisted_references = created.json()["conversation"]["messages"][1]["references"]
        assert len(persisted_references) == 8
        assert persisted_references[0]["id"] == "turn0search0"
        assert persisted_references[-1]["id"] == "turn0search7"
        assert all(reference["url"].startswith("https://") for reference in persisted_references)
        assert created.headers["cache-control"] == "private, no-store"
        assert "cookie" in {value.strip().lower() for value in created.headers["vary"].split(",")}

        # A tiny owner-bound keepalive checkpoint is immediately visible in a
        # subsequent session on another device.
        playback_request_id = "req_media_playback_api_0001"
        asyncio.run(app.state.telemetry.upsert({
            "request_id": playback_request_id, "api_key_id": key_id,
            "status": "completed",
        }))
        playback_conversation_id = "c2a_media_api_000001"
        playback_conversation = _conversation(playback_conversation_id)
        playback_conversation["apiKeyId"] = key_id
        playback_conversation["messages"][1]["requestId"] = playback_request_id
        playback_created = client.put(
            f"/api/user/chat/conversations/{playback_conversation_id}",
            json={"expected_revision": 0, "conversation": playback_conversation},
        )
        assert playback_created.status_code == 200, playback_created.text
        playback_saved = client.post(
            f"/api/user/chat/conversations/{playback_conversation_id}/media-playback",
            json={
                "message_id": "message_assistant_01",
                "request_id": playback_request_id,
                "file_id": "gen_media_file_12345678",
                "position_ms": 42_000,
                "updated_at": int(time.time() * 1000),
            },
        )
        assert playback_saved.status_code == 200, playback_saved.text
        assert playback_saved.json()["revision"] == 2
        assert playback_saved.json()["mediaPlayback"][0]["positionMs"] == 42_000
        other_request = client.post(
            f"/api/user/chat/conversations/{playback_conversation_id}/media-playback",
            json={
                "message_id": "message_assistant_01",
                "request_id": "req_not_owned_0001",
                "file_id": "gen_media_file_12345678",
                "position_ms": 1_000,
                "updated_at": int(time.time() * 1000),
            },
        )
        assert other_request.status_code == 404
        playback_list = client.get("/api/user/chat/conversations")
        assert playback_list.status_code == 200
        saved_playback = next(row for row in playback_list.json()["data"] if row["id"] == playback_conversation_id)
        assert saved_playback["messages"][1]["mediaPlayback"][0]["positionMs"] == 42_000

        # A tool-only assistant message is still a valid persisted activity record.
        tool_only_id = "c2a_toolonly_000001"
        tool_only = _conversation(tool_only_id)
        tool_only["apiKeyId"] = key_id
        tool_only["messages"][1]["content"] = ""
        tool_only["messages"][1]["toolEvents"] = conversation["messages"][1]["toolEvents"]
        tool_only_saved = client.put(
            f"/api/user/chat/conversations/{tool_only_id}",
            json={"expected_revision": 0, "conversation": tool_only},
        )
        assert tool_only_saved.status_code == 200, tool_only_saved.text
        assert tool_only_saved.json()["conversation"]["messages"][1]["toolEvents"][0]["status"] == "completed"

        # Long assistant responses survive server-side conversation persistence,
        # while user input remains bounded by the composer limit.
        long_reply_id = "c2a_longreply_000001"
        long_reply = _conversation(long_reply_id)
        long_reply["apiKeyId"] = key_id
        long_reply_text = "长回答内容" * 4000
        long_reply["messages"][1]["content"] = long_reply_text
        long_reply_saved = client.put(
            f"/api/user/chat/conversations/{long_reply_id}",
            json={"expected_revision": 0, "conversation": long_reply},
        )
        assert long_reply_saved.status_code == 200, long_reply_saved.text
        assert long_reply_saved.json()["conversation"]["messages"][1]["content"] == long_reply_text
        long_reply_search = client.get(
            "/api/user/chat/conversations/search", params={"q": "长回答内容"}
        )
        assert long_reply_search.status_code == 200, long_reply_search.text
        assert any(row["id"] == long_reply_id for row in long_reply_search.json()["data"])

        too_long_reply = _conversation("c2a_longreply_bad_0001")
        too_long_reply["apiKeyId"] = key_id
        too_long_reply["messages"][1]["content"] = "x" * 256001
        rejected_reply = client.put(
            f"/api/user/chat/conversations/{too_long_reply['id']}",
            json={"expected_revision": 0, "conversation": too_long_reply},
        )
        assert rejected_reply.status_code == 422

        too_long_user = _conversation("c2a_longuser_bad_0001")
        too_long_user["apiKeyId"] = key_id
        too_long_user["messages"][0]["content"] = "x" * 8001
        rejected_user = client.put(
            f"/api/user/chat/conversations/{too_long_user['id']}",
            json={"expected_revision": 0, "conversation": too_long_user},
        )
        assert rejected_user.status_code == 422

        # Server history retains up to 500 ordered messages; the browser's
        # smaller offline cache must not impose the server-side conversation cap.
        long_history_id = "c2a_history_500_0001"
        long_history = _conversation(long_history_id)
        long_history["apiKeyId"] = key_id
        long_history["messages"] = [
            {
                "id": f"message_history_{index:04d}",
                "role": "user" if index % 2 == 0 else "assistant",
                "content": f"历史消息 {index}",
                "createdAt": f"2026-11-20T00:{index // 60:02d}:{index % 60:02d}Z",
                "requestId": "",
                "pending": False,
                "recoveryStatus": "",
                "lastEventId": 0,
            }
            for index in range(500)
        ]
        long_history_saved = client.put(
            f"/api/user/chat/conversations/{long_history_id}",
            json={"expected_revision": 0, "conversation": long_history},
        )
        assert long_history_saved.status_code == 200, long_history_saved.text
        assert len(long_history_saved.json()["conversation"]["messages"]) == 500
        assert long_history_saved.json()["conversation"]["messages"][0]["id"] == "message_history_0000"
        assert long_history_saved.json()["conversation"]["messages"][-1]["id"] == "message_history_0499"

        too_many_history = _conversation("c2a_history_501_0001")
        too_many_history["apiKeyId"] = key_id
        too_many_history["messages"] = [
            {
                "id": f"message_history_{index:04d}",
                "role": "user" if index % 2 == 0 else "assistant",
                "content": f"历史消息 {index}",
                "createdAt": "2026-11-20T00:00:00Z",
                "requestId": "",
                "pending": False,
                "recoveryStatus": "",
                "lastEventId": 0,
            }
            for index in range(501)
        ]
        rejected_history = client.put(
            f"/api/user/chat/conversations/{too_many_history['id']}",
            json={"expected_revision": 0, "conversation": too_many_history},
        )
        assert rejected_history.status_code == 422

        # A stale browser tab cannot silently overwrite a newer server revision.
        stale = client.put(
            f"/api/user/chat/conversations/{conversation_id}",
            json={"expected_revision": 0, "conversation": conversation},
        )
        assert stale.status_code == 409
        assert stale.json()["conversation"]["revision"] == 1

        updated_conversation = {**conversation, "title": "服务端最新标题"}
        updated = client.put(
            f"/api/user/chat/conversations/{conversation_id}",
            json={"expected_revision": 1, "conversation": updated_conversation},
        )
        assert updated.status_code == 200
        assert updated.json()["conversation"]["revision"] == 2

        # The owner boundary is the signed-in user, not a caller-supplied user ID.
        client.cookies.clear()
        other = client.post(
            "/api/user/register",
            headers={"Origin": "http://testserver"},
            json={"email": "conversation-other@example.test", "password": "conversation-other-password"},
        )
        assert other.status_code == 200, other.text
        assert client.get("/api/user/chat/conversations").json()["data"] == []
        cross_owner = client.put(
            f"/api/user/chat/conversations/{conversation_id}",
            json={"expected_revision": 0, "conversation": conversation},
        )
        assert cross_owner.status_code == 404

        client.cookies.set(USER_SESSION_COOKIE, owner_cookie)
        stale_delete = client.delete(
            f"/api/user/chat/conversations/{conversation_id}?expected_revision=1"
        )
        assert stale_delete.status_code == 409
        assert stale_delete.json()["conversation"]["revision"] == 2

        deleted = client.delete(
            f"/api/user/chat/conversations/{conversation_id}?expected_revision=2"
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["conversation"]["deleted"] is True
        assert deleted.json()["conversation"]["revision"] == 3
        listed = client.get("/api/user/chat/conversations")
        assert listed.status_code == 200
        listed_rows = listed.json()["data"]
        deleted_row = next(row for row in listed_rows if row["id"] == conversation_id)
        assert deleted_row["deleted"] is True
        assert any(row["id"] == tool_only_id and not row["deleted"] for row in listed_rows)


def test_conversation_api_rejects_foreign_api_key_and_invalid_pending_message(tmp_path: Path) -> None:
    settings = Settings(
        CHAT2API_API_KEY="web-chat-conversation-validation-key",
        CHAT2API_DATA_DIR=str(tmp_path),
    )
    app = create_app(settings)
    _install_web_chat_test_features(app)

    with TestClient(app) as client:
        client.headers.update({"Origin": "http://testserver"})
        first = client.post(
            "/api/user/register",
            headers={"Origin": "http://testserver"},
            json={"email": "conversation-key-owner@example.test", "password": "conversation-key-owner-password"},
        )
        assert first.status_code == 200
        owner_key = client.post("/api/user/keys", json={"name": "owner key"})
        assert owner_key.status_code == 200
        foreign_key_id = owner_key.json()["key"]["key_id"]

        client.cookies.clear()
        second = client.post(
            "/api/user/register",
            headers={"Origin": "http://testserver"},
            json={"email": "conversation-key-other@example.test", "password": "conversation-key-other-password"},
        )
        assert second.status_code == 200

        conversation = _conversation("c2a_foreign_key_0001")
        conversation["apiKeyId"] = foreign_key_id
        foreign_key = client.put(
            f"/api/user/chat/conversations/{conversation['id']}",
            json={"expected_revision": 0, "conversation": conversation},
        )
        assert foreign_key.status_code == 404

        pending = _conversation("c2a_pending_msg_0001")
        pending["messages"] = [{
            "id": "message_pending_0001",
            "role": "assistant",
            "content": "",
            "createdAt": "2026-11-20T00:00:00Z",
            "requestId": "req_pendingmessage1234",
            "pending": True,
            "recoveryStatus": "streaming",
        }]
        accepted = client.put(
            f"/api/user/chat/conversations/{pending['id']}",
            json={"expected_revision": 0, "conversation": pending},
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["conversation"]["messages"][0]["pending"] is True




def test_browser_conversation_merge_conflict_resolution() -> None:
    node = shutil.which("node")
    if node is None:
        return
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [node, "--test", "tests/web_chat_conversation_sync_v1.mjs"],
        cwd=root, check=False, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "conversation merge keeps remote messages" in result.stdout



def test_conversation_attachment_references_protect_files_until_last_cross_device_tombstone(tmp_path: Path, monkeypatch) -> None:
    app = create_app(Settings(
        CHAT2API_API_KEY="web-chat-conversation-files-master-key",
        CHAT2API_DATA_DIR=str(tmp_path),
    ))
    _install_web_chat_test_features(app)

    with TestClient(app) as client:
        client.headers.update({"Origin": "http://testserver"})
        registered = client.post(
            "/api/user/register",
            headers={"Origin": "http://testserver"},
            json={"email": "conversation-file-owner@example.test", "password": "conversation-file-password"},
        )
        assert registered.status_code == 200, registered.text
        owner_cookie = client.cookies.get(USER_SESSION_COOKIE)
        key = client.post("/api/user/keys", json={"name": "conversation attachment key"})
        assert key.status_code == 200, key.text
        token = key.json()["token"]
        key_id = key.json()["key"]["key_id"]

        image = client.post(
            "/v1/files",
            headers={
                "Authorization": "Bearer " + token,
                "X-Chat2API-Source": "web-chat",
            },
            json={
                "filename": "diagram.png", "mime_type": "image/png",
                "data_base64": base64.b64encode(b"image bytes").decode("ascii"),
                "purpose": "vision",
            },
        )
        document = client.post(
            "/v1/files",
            headers={
                "Authorization": "Bearer " + token,
                "X-Chat2API-Source": "web-chat",
            },
            json={
                "filename": "notes.txt", "mime_type": "text/plain",
                "data_base64": base64.b64encode(b"document bytes").decode("ascii"),
                "purpose": "assistants",
            },
        )
        assert image.status_code == 200, image.text
        assert document.status_code == 200, document.text
        image_id, document_id = image.json()["id"], document.json()["id"]
        assert app.state.file_store.get(image_id).source == "web_chat"
        assert app.state.file_store.get(document_id).source == "web_chat"

        first = _conversation("c2a_file_refs_0001")
        first["apiKeyId"] = key_id
        first["messages"][0]["content"] = [
            {"type": "text", "text": "请查看附件"},
            {"type": "image_url", "image_url": {"url": image_id}},
            {
                "type": "file", "file_id": document_id,
                "filename": "spoofed.txt", "mime_type": "text/plain", "size": 1,
            },
        ]
        saved_first = client.put(
            f"/api/user/chat/conversations/{first['id']}",
            json={"expected_revision": 0, "conversation": first},
        )
        assert saved_first.status_code == 200, saved_first.text
        normalized_file = saved_first.json()["conversation"]["messages"][0]["content"][2]
        assert normalized_file["filename"] == "notes.txt"
        assert normalized_file["size"] == len(b"document bytes")

        second = _conversation("c2a_file_refs_0002")
        second["apiKeyId"] = key_id
        second["messages"][0]["content"] = [
            {"type": "text", "text": "复用同一个文件"},
            {
                "type": "file", "file_id": document_id,
                "filename": "notes.txt", "mime_type": "text/plain",
                "size": len(b"document bytes"),
            },
        ]
        saved_second = client.put(
            f"/api/user/chat/conversations/{second['id']}",
            json={"expected_revision": 0, "conversation": second},
        )
        assert saved_second.status_code == 200, saved_second.text

        store = app.state.web_chat_conversations
        assert store.file_reference_count(image_id) == 1
        assert store.file_reference_count(document_id) == 2
        assert store.referenced_file_ids() >= {image_id, document_id}
        first_page = client.get("/api/user/chat/library?limit=1")
        assert first_page.status_code == 200, first_page.text
        page = first_page.json()
        assert len(page["data"]) == 1 and page["next_cursor"]
        second_page = client.get("/api/user/chat/library", params={"limit": 1, "after": page["next_cursor"]}).json()
        assert second_page["next_cursor"] is None
        indexed = {item["id"]: item for item in page["data"] + second_page["data"]}
        assert set(indexed) == {image_id, document_id}
        assert indexed[document_id]["reference_count"] == 2
        assert indexed[document_id]["filename"] == "notes.txt"
        assert client.get("/api/user/chat/library?limit=101").status_code == 422

        # Another signed-in account cannot attach a file owned by the first.
        client.cookies.clear()
        other = client.post(
            "/api/user/register",
            headers={"Origin": "http://testserver"},
            json={"email": "conversation-file-other@example.test", "password": "conversation-file-other-password"},
        )
        assert other.status_code == 200, other.text
        assert client.get("/api/user/chat/library").json()["data"] == []
        foreign = _conversation("c2a_file_foreign_0001")
        foreign["messages"][0]["content"] = [
            {"type": "text", "text": "不能引用别人的文件"},
            {
                "type": "file", "file_id": document_id,
                "filename": "notes.txt", "mime_type": "text/plain",
                "size": len(b"document bytes"),
            },
        ]
        denied = client.put(
            f"/api/user/chat/conversations/{foreign['id']}",
            json={"expected_revision": 0, "conversation": foreign},
        )
        assert denied.status_code == 404

        client.cookies.set(USER_SESSION_COOKIE, owner_cookie)
        blocked_api_delete = client.delete(
            f"/v1/files/{document_id}",
            headers={"Authorization": "Bearer " + token},
        )
        assert blocked_api_delete.status_code == 409
        blocked_session_delete = client.delete(
            f"/api/user/files/{document_id}",
            headers={"Origin": "http://testserver"},
        )
        assert blocked_session_delete.status_code == 409

        deleted_first = client.delete(
            f"/api/user/chat/conversations/{first['id']}?expected_revision=1"
        )
        assert deleted_first.status_code == 200, deleted_first.text
        assert deleted_first.json()["conversation"]["deleted"] is True
        assert store.file_reference_count(image_id) == 0
        assert store.file_reference_count(document_id) == 1
        assert client.get("/api/user/chat/library?scope=unreferenced").json()["data"] == []
        app.state.file_store.get(image_id).created_at = "2020-01-01T00:00:00+00:00"
        app.state.file_store.get(document_id).created_at = "2020-01-01T00:00:00+00:00"
        from contextlib import contextmanager
        guard_calls = []
        original_guard = store.file_reference_snapshot_guard

        @contextmanager
        def checked_reference_guard():
            # Save, delete, retention and library listing all take FileStore first.
            assert app.state.file_store.lock._is_owned()
            guard_calls.append(True)
            with original_guard() as referenced:
                yield referenced

        monkeypatch.setattr(store, "file_reference_snapshot_guard", checked_reference_guard)
        unused = client.get("/api/user/chat/library?scope=unreferenced").json()["data"]
        assert guard_calls == [True]
        assert [(item["id"], item["reference_count"]) for item in unused] == [(image_id, 0)]
        remaining = client.get("/api/user/chat/library").json()["data"]
        assert [(item["id"], item["reference_count"]) for item in remaining] == [(document_id, 1)]
        synced = client.get("/api/user/chat/conversations")
        assert any(row["id"] == first["id"] and row["deleted"] for row in synced.json()["data"])
        assert client.delete(
            f"/api/user/files/{image_id}",
            headers={"Origin": "http://testserver"},
        ).status_code == 200

        deleted_second = client.delete(
            f"/api/user/chat/conversations/{second['id']}?expected_revision=1"
        )
        assert deleted_second.status_code == 200, deleted_second.text
        assert store.file_reference_count(document_id) == 0
        assert client.get("/api/user/chat/library").json()["data"] == []
        assert client.delete(
            f"/api/user/files/{document_id}",
            headers={"Origin": "http://testserver"},
        ).status_code == 200
        assert app.state.file_store.get(document_id) is None



def test_conversation_attachment_reference_migration_backfills_legacy_rows(tmp_path: Path) -> None:
    database = tmp_path / "web_chat_conversations_v1.sqlite3"
    file_id = "file_legacyattachment1234"
    first = _conversation("c2a_legacy_ref_0001")
    first["messages"][0]["content"] = [
        {"type": "text", "text": "legacy attachment"},
        {"type": "image_url", "image_url": {"url": file_id}},
        {"type": "image_url", "image_url": {"url": file_id}},
    ]
    second = _conversation("c2a_legacy_ref_0002")
    second["messages"][0]["content"] = [
        {"type": "text", "text": "shared legacy attachment"},
        {"type": "file", "file_id": file_id, "filename": "legacy.txt",
         "mime_type": "text/plain", "size": 10},
    ]
    deleted = _conversation("c2a_legacy_ref_0003")
    deleted["messages"][0]["content"] = [
        {"type": "text", "text": "already deleted"},
        {"type": "file", "file_id": "file_deletedlegacy1234",
         "filename": "gone.txt", "mime_type": "text/plain", "size": 4},
    ]

    with sqlite3.connect(database) as connection:
        connection.execute("""
            CREATE TABLE web_chat_conversations (
                user_id TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                revision INTEGER NOT NULL,
                updated_at TEXT NOT NULL,
                deleted INTEGER NOT NULL DEFAULT 0,
                payload TEXT NOT NULL,
                PRIMARY KEY (user_id, conversation_id)
            )
        """)
        connection.execute("PRAGMA user_version=1")
        for conversation, is_deleted in ((first, 0), (second, 0), (deleted, 1)):
            connection.execute(
                """
                INSERT INTO web_chat_conversations
                    (user_id, conversation_id, revision, updated_at, deleted, payload)
                VALUES (?, ?, 1, ?, ?, ?)
                """,
                (
                    "legacy-user", conversation["id"], "2026-11-20T00:00:00Z",
                    is_deleted, json.dumps(conversation),
                ),
            )

    migrated = WebChatConversationStoreV1(tmp_path)
    assert migrated.file_reference_count(file_id, "legacy-user") == 2
    assert migrated.referenced_file_ids() == {file_id}
    with sqlite3.connect(database) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 4


def test_conversation_tool_events_preserve_unknown_and_missing_status_as_unknown() -> None:
    from app.web_chat_conversations_v1 import _normalize_tool_events

    unknown = _normalize_tool_events([{
        "toolName": "browser.search",
        "callId": "call-unknown-1",
        "status": "unknown",
        "arguments": "",
        "output": "",
    }], "assistant")
    assert unknown[0]["status"] == "unknown"

    missing = _normalize_tool_events([{
        "toolName": "browser.search",
        "callId": "call-unknown-2",
        "arguments": "",
        "output": "",
    }], "assistant")
    assert missing[0]["status"] == "unknown"

    for invalid in ("success-ish", "mystery", "future_untrusted_state"):
        import pytest
        with pytest.raises(ValueError):
            _normalize_tool_events([{
                "toolName": "browser.search",
                "callId": "call-invalid-1",
                "status": invalid,
            }], "assistant")


def test_stale_tab_account_header_cannot_write_to_replacement_session(tmp_path: Path):
    app = create_app(Settings(CHAT2API_DATA_DIR=str(tmp_path)))
    _install_web_chat_test_features(app)
    with TestClient(app) as client:
        owner = client.post("/api/user/register", json={
            "email": "stale-tab-owner@example.test", "password": "stale-tab-password"
        })
        assert owner.status_code == 200, owner.text
        owner_id = owner.json()["user"]["user_id"]
        client.cookies.clear()
        other = client.post("/api/user/register", json={
            "email": "replacement-session@example.test", "password": "stale-tab-password"
        })
        assert other.status_code == 200, other.text
        headers = {"Origin": "http://testserver", "X-Chat2API-User-ID": owner_id}
        conversation = _conversation("c2a_stale_tab_owner_0001")
        base = "/api/user/chat/conversations"
        assert client.get(base, headers=headers).status_code == 409
        assert client.get(base + "/search?q=test", headers=headers).status_code == 409
        saved = client.put(base + "/" + conversation["id"], headers=headers, json={
            "expected_revision": 0, "conversation": conversation,
        })
        assert saved.status_code == 409, saved.text
        deleted = client.delete(base + "/" + conversation["id"] + "?expected_revision=0", headers=headers)
        assert deleted.status_code == 409, deleted.text
        assert client.get(base).json()["data"] == []


def test_delta_returns_only_changed_owner_rows_and_old_tombstones(tmp_path: Path):
    store = WebChatConversationStoreV1(tmp_path)
    old = _conversation("c2a_delta_old_0001")
    assert store.upsert("owner", old, 0)[0]
    for index in range(20):
        assert store.upsert("owner", _conversation(f"c2a_delta_new_{index:04d}"), 0)[0]
    assert store.upsert("other", _conversation("c2a_delta_foreign_0001"), 0)[0]
    known = {row["id"]: row["revision"] for row in store.delta_for_user("owner", {})}
    known[old["id"]] = 1
    assert store.delta_for_user("owner", known) == []
    assert store.delete("owner", old["id"], 1)[0]
    changed = store.delta_for_user("owner", known)
    assert len(changed) == 1
    assert changed[0]["id"] == old["id"] and changed[0]["deleted"]
    assert not any(row["id"] == old["id"] for row in store.delta_for_user("other", known))


def test_change_generation_is_durable_and_owner_scoped(tmp_path: Path):
    a = WebChatConversationStoreV1(tmp_path)
    b = WebChatConversationStoreV1(tmp_path)
    row = _conversation("c2a_changes_0001")
    assert a.change_generation("alice") == 0
    assert a.upsert("alice", row, 0)[0]
    assert b.change_generation("alice") == 1
    assert b.change_generation("bob") == 0
    assert not b.upsert("alice", row, 0)[0]
    assert a.change_generation("alice") == 1
    assert b.delete("alice", row["id"], 1)[0]
    assert WebChatConversationStoreV1(tmp_path).change_generation("alice") == 2
    assert b.change_generation("bob") == 0


def test_plugin_task_lease_is_fenced_across_processes_and_restart(tmp_path: Path, monkeypatch):
    import app.web_chat_conversations_v1 as module
    now = [1000.0]
    monkeypatch.setattr(module.time, "time", lambda: now[0])
    a = WebChatConversationStoreV1(tmp_path)
    b = WebChatConversationStoreV1(tmp_path)
    cid, mid = "c2a_task_0001", "message_task_0001"
    assert a.plugin_task("alice", cid, mid, "claim", "holder_first")["granted"]
    assert b.plugin_task("alice", cid, mid, "status")["state"] == "running"
    assert not b.plugin_task("alice", cid, mid, "claim", "holder_second")["granted"]
    assert b.plugin_task("bob", cid, mid, "status")["state"] == "missing"
    now[0] += 100
    assert a.plugin_task("alice", cid, mid, "renew", "holder_first")["granted"]
    now[0] += 181
    assert b.plugin_task("alice", cid, mid, "status")["state"] == "interrupted"
    assert not a.plugin_task("alice", cid, mid, "renew", "holder_first")["granted"]
    assert not b.plugin_task("alice", cid, mid, "claim", "holder_second")["granted"]
    assert a.plugin_task("alice", cid, "message_task_0002", "claim", "holder_first")["granted"]
    assert b.plugin_task("alice", cid, "message_task_0002", "completed", "holder_first")["granted"]
    assert WebChatConversationStoreV1(tmp_path).plugin_task("alice", cid, "message_task_0002", "status")["state"] == "completed"

def test_plugin_checkpoint_survives_restart_and_is_fenced_and_deleted(tmp_path: Path, monkeypatch):
    import app.web_chat_conversations_v1 as module
    now = [1000.0]
    monkeypatch.setattr(module.time, "time", lambda: now[0])
    a = WebChatConversationStoreV1(tmp_path)
    cid, mid = "c2a_checkpoint_0001", "message_assistant_01"
    assert a.upsert("alice", _conversation(cid), 0)[0]
    assert a.plugin_task("alice", cid, mid, "claim", "holder_first")["granted"]
    first = {"rounds": 1, "tool_calls": 0, "tool_events": []}
    evidence = {"toolName": "GitHub", "callId": "call_1", "resultId": "call_1_result",
                "status": "completed", "arguments": "{}", "output": "done",
                "resultPreview": '{"tool":"github.list_issues","results":[{"number":42}]}'}
    second = {"rounds": 1, "tool_calls": 1, "tool_events": [evidence]}
    assert a.plugin_task("alice", cid, mid, "checkpoint", "holder_first", first)["granted"]
    assert a.plugin_task("alice", cid, mid, "checkpoint", "holder_first", second)["granted"]
    b = WebChatConversationStoreV1(tmp_path)
    assert not b.plugin_task("alice", cid, mid, "checkpoint", "holder_second", second)["granted"]
    assert not b.plugin_task("alice", cid, mid, "checkpoint", "holder_first", first)["granted"]
    assert b.plugin_task("alice", cid, mid, "checkpoint", "holder_first", second)["granted"]
    assert "checkpoint" not in b.plugin_task("alice", cid, mid, "status")
    assert "checkpoint" not in b.plugin_task("bob", cid, mid, "status")
    now[0] += 181
    saved = b.plugin_task("alice", cid, mid, "status")
    assert saved["state"] == "interrupted"
    assert saved["checkpoint"] == second
    assert not a.plugin_task("alice", cid, mid, "checkpoint", "holder_first", second)["granted"]
    assert b.delete("alice", cid, 1)[0]
    assert b.plugin_task("alice", cid, mid, "status")["state"] == "deleted"
    with sqlite3.connect(b.path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM web_chat_plugin_checkpoints").fetchone()[0] == 0

def test_generated_library_pagination_and_session_download_are_owner_scoped(tmp_path: Path):
    app = create_app(Settings(
        CHAT2API_API_KEY="generated-library-master-key",
        CHAT2API_DATA_DIR=str(tmp_path),
    ))
    _install_web_chat_test_features(app)
    with TestClient(app) as client:
        client.headers.update({"Origin": "http://testserver"})
        assert client.post("/api/user/register", json={
            "email": "generated-library-owner@example.test", "password": "generated-library-password",
        }).status_code == 200
        key = client.post("/api/user/keys", json={"name": "owner key"})
        assert key.status_code == 200, key.text
        owner_key = key.json()["key"]["key_id"]
        archive = app.state.generated_files
        first = archive.store(b"%PDF-1.7\nfirst", "one.pdf", "application/pdf", owner_key, "req_one")
        second = archive.store(b"%PDF-1.7\nsecond", "two.pdf", "application/pdf", owner_key, "req_two")
        foreign = archive.store(b"%PDF-1.7\nforeign", "foreign.pdf", "application/pdf", "foreign-key", "req_foreign")
        library = "/api/user/chat/library"
        response = client.get(library, params={"scope": "generated", "limit": 1})
        assert response.status_code == 200, response.text
        page = response.json()
        assert len(page["data"]) == 1 and page["next_cursor"]
        next_page = client.get(library, params={
            "scope": "generated", "limit": 1, "after": page["next_cursor"],
        }).json()
        assert next_page["next_cursor"] is None
        rows = page["data"] + next_page["data"]
        assert {row["id"] for row in rows} == {first["id"], second["id"]}
        assert all(row["source"] == "generated" for row in rows)
        assert all("token" not in row and "url" not in row and "owner" not in row for row in rows)
        assert client.get(library, params={"scope": "generated", "after": "file_12345678"}).status_code == 422
        url = f"/api/user/chat/generated-files/{first['id']}/download"
        download = client.get(url)
        assert download.status_code == 200 and download.content == b"%PDF-1.7\nfirst"
        assert "attachment" in download.headers["content-disposition"]
        assert download.headers["cache-control"] == "private, no-store"
        assert client.get(f"/api/user/chat/generated-files/{foreign['id']}/download").status_code == 404
        conversation = _conversation("c2a_generated_api_ref")
        conversation["messages"][1]["content"] = f"[file](/api/user/chat/generated-files/{first['id']}/download)"
        owner_id = app.state.user_accounts.owner_for_key(owner_key)
        assert owner_id
        store = app.state.web_chat_conversations
        assert store.upsert(owner_id, conversation, 0)[0]
        rows = client.get(library, params={"scope": "generated"}).json()["data"]
        assert next(row for row in rows if row["id"] == first["id"])["reference_count"] == 1
        admin_url = f"/api/admin/media-storage/generated-files/{first['id']}"
        assert client.delete(admin_url, headers={"Authorization": "Bearer generated-library-master-key"}).status_code == 409
        assert client.get(url).status_code == 200
        assert store.delete(owner_id, conversation["id"], 1)[0]
        assert client.delete(admin_url, headers={"Authorization": "Bearer generated-library-master-key"}).status_code == 200
        assert client.get(url).status_code == 404
        third = archive.store(b"%PDF-1.7\nthird", "three.pdf", "application/pdf", owner_key, "req_three")
        delete_url = f"/api/user/chat/generated-files/{third['id']}"
        assert client.delete(delete_url).status_code == 409
        assert client.delete(f"/api/user/chat/generated-files/{foreign['id']}").status_code == 404
        with sqlite3.connect(archive.db_path) as connection:
            connection.execute("UPDATE generated_files SET created_at=? WHERE id=?",
                               ("2020-01-01T00:00:00+00:00", third["id"]))
        assert client.delete(delete_url, headers={"Origin":"https://evil.example"}).status_code == 403
        assert client.delete(delete_url, headers={"X-Chat2API-User-ID":"old-user"}).status_code == 409
        rows = client.get(library, params={"scope": "generated"}).json()["data"]
        assert next(row for row in rows if row["id"] == third["id"])["deletable"] is True
        linked = _conversation("c2a_generated_guard_02")
        linked["messages"][1]["content"] = f"[file](/api/user/chat/generated-files/{third['id']}/download)"
        assert store.upsert(owner_id, linked, 0)[0]
        assert client.delete(delete_url).status_code == 409
        assert store.delete(owner_id, linked["id"], 1)[0]
        assert client.delete(delete_url).json()["deleted"] is True
        assert client.get(delete_url + "/download").status_code == 404
        client.cookies.clear()
        assert client.get(url).status_code == 401
        assert client.post("/api/user/register", json={
            "email": "generated-library-other@example.test", "password": "generated-library-password",
        }).status_code == 200
        assert client.get(library, params={"scope": "generated"}).json()["data"] == []
        assert client.get(f"/api/user/chat/generated-files/{second['id']}/download").status_code == 404


def test_generated_references_count_by_request_and_link_and_backfill(tmp_path: Path):
    store = WebChatConversationStoreV1(tmp_path)
    file_id = "gen_abcdefghijk123"
    request_id = "req_generated_12345"
    first = _conversation("c2a_generated_ref_01")
    first["messages"][1]["requestId"] = request_id
    first["messages"][1]["content"] = f"[file](/api/generated-files/{file_id}/opaque-token)"
    second = _conversation("c2a_generated_ref_02")
    second["messages"][1]["content"] = f"[file](/api/user/chat/generated-files/{file_id}/download)"
    assert store.upsert("alice", first, 0)[0]
    assert store.upsert("alice", second, 0)[0]
    assert store.upsert("bob", first, 0)[0]
    assert store.generated_reference_count("alice", file_id, request_id) == 2
    assert store.generated_reference_count("bob", file_id, request_id) == 1
    with store.generated_deletion_guard("alice", file_id, request_id) as allowed:
        assert not allowed
    with sqlite3.connect(store.path) as connection:
        connection.execute("DROP TABLE web_chat_generated_references")
        connection.execute("PRAGMA user_version=3")
    reopened = WebChatConversationStoreV1(tmp_path)
    assert reopened.generated_reference_count("alice", file_id, request_id) == 2
    assert reopened.delete("alice", first["id"], 1)[0]
    assert reopened.generated_reference_count("alice", file_id, request_id) == 1
    assert reopened.delete("alice", second["id"], 1)[0]
    with reopened.generated_deletion_guard("alice", file_id, request_id) as allowed:
        assert allowed
    assert reopened.generated_reference_count("bob", file_id, request_id) == 1


def test_plugin_takeover_only_expired_pending_tasks_and_fences_previous_holder(tmp_path: Path, monkeypatch):
    import app.web_chat_conversations_v1 as module
    now = [1000.0]
    monkeypatch.setattr(module.time, "time", lambda: now[0])
    a = WebChatConversationStoreV1(tmp_path)
    b = WebChatConversationStoreV1(tmp_path)
    cid, mid = "c2a_takeover_0001", "message_assistant_01"
    conversation = _conversation(cid)
    conversation["messages"][1].update(pending=True, recoveryStatus="tool_planning")
    assert a.upsert("alice", conversation, 0)[0]
    checkpoint = {"rounds": 1, "tool_calls": 0, "tool_events": []}
    assert a.plugin_task("alice", cid, mid, "claim", "holder_first")["granted"]
    assert a.plugin_task("alice", cid, mid, "checkpoint", "holder_first", checkpoint)["granted"]
    assert not b.plugin_task("alice", cid, mid, "takeover", "holder_second")["granted"]
    now[0] += 181
    assert not b.plugin_task("bob", cid, mid, "takeover", "holder_second")["granted"]
    assert not b.plugin_task("alice", cid, mid, "takeover", "holder_first")["granted"]
    resumed = b.plugin_task("alice", cid, mid, "takeover", "holder_second")
    assert resumed == {"state": "running", "granted": True, "checkpoint": checkpoint}
    assert not a.plugin_task("alice", cid, mid, "renew", "holder_first")["granted"]
    assert not a.plugin_task("alice", cid, mid, "completed", "holder_first")["granted"]
    assert not a.plugin_task("alice", cid, mid, "takeover", "holder_third")["granted"]
    assert b.plugin_task("alice", cid, mid, "interrupted", "holder_second")["granted"]
    now[0] += 181
    assert not a.plugin_task("alice", cid, mid, "takeover", "holder_third")["granted"]


def test_plugin_takeover_retry_budget_survives_restart(tmp_path: Path, monkeypatch):
    import app.web_chat_conversations_v1 as module
    now = [1000.0]
    monkeypatch.setattr(module.time, "time", lambda: now[0])
    store = WebChatConversationStoreV1(tmp_path)
    cid, mid = "c2a_takeover_0002", "message_assistant_01"
    conversation = _conversation(cid)
    conversation["messages"][1].update(pending=True, recoveryStatus="tool_planning")
    assert store.upsert("alice", conversation, 0)[0]
    assert store.plugin_task("alice", cid, mid, "claim", "holder_first")["granted"]
    assert store.plugin_task("alice", cid, mid, "checkpoint", "holder_first",
        {"rounds": 1, "tool_calls": 0, "tool_events": []})["granted"]
    for attempt in range(3):
        now[0] += 181
        store = WebChatConversationStoreV1(tmp_path)
        assert not store.plugin_task("alice", cid, mid, "takeover", "holder_first")["granted"]
        assert store.plugin_task("alice", cid, mid, "takeover", f"holder_{attempt:04d}")["granted"]
    now[0] += 181
    assert not store.plugin_task("alice", cid, mid, "takeover", "holder_fourth")["granted"]


def test_plugin_expired_holder_stop_before_takeover_is_terminal(tmp_path: Path, monkeypatch):
    import app.web_chat_conversations_v1 as module
    now = [1000.0]
    monkeypatch.setattr(module.time, "time", lambda: now[0])
    store = WebChatConversationStoreV1(tmp_path)
    cid, mid = "c2a_takeover_0003", "message_assistant_01"
    conversation = _conversation(cid)
    conversation["messages"][1].update(pending=True, recoveryStatus="tool_planning")
    assert store.upsert("alice", conversation, 0)[0]
    assert store.plugin_task("alice", cid, mid, "claim", "holder_first")["granted"]
    assert store.plugin_task("alice", cid, mid, "checkpoint", "holder_first",
        {"rounds": 1, "tool_calls": 0, "tool_events": []})["granted"]
    now[0] += 181
    assert store.plugin_task("alice", cid, mid, "interrupted", "holder_first")["granted"]
    assert not store.plugin_task("alice", cid, mid, "takeover", "holder_second")["granted"]

def test_generated_retention_only_removes_aged_unreferenced_internal_web_chat_files(tmp_path: Path):
    settings = Settings(CHAT2API_API_KEY="generated-retention-master-key", CHAT2API_DATA_DIR=str(tmp_path))
    app = create_app(settings)
    _install_web_chat_test_features(app)
    with TestClient(app) as client:
        client.headers.update({"Origin": "http://testserver"})
        assert client.post("/api/user/register", json={
            "email":"generated-retention-owner@example.test", "password":"generated-retention-password",
        }).status_code == 200
        session = client.get("/api/user/chat/session")
        assert session.status_code == 200, session.text
        internal_key = session.json()["key_id"]
        owner_id = app.state.user_accounts.owner_for_key(internal_key)
        mode2 = client.post("/api/user/keys", json={"name":"Mode 2 key"}).json()["key"]["key_id"]
        archive = app.state.generated_files
        def generated(name, key):
            return archive.store(b"%PDF-1.7\nexample", name + ".pdf", "application/pdf", key, "req_" + name + "_archive")
        orphan = generated("orphan", internal_key)
        referenced = generated("referenced", internal_key)
        external = generated("external", mode2)
        recent = generated("recent", internal_key)
        with sqlite3.connect(archive.db_path) as connection:
            connection.executemany("UPDATE generated_files SET created_at=? WHERE id=?",
                [("2020-01-01T00:00:00+00:00", row["id"]) for row in (orphan,referenced,external)])
        conversation = _conversation("c2a_generated_retention_ref")
        conversation["messages"][1]["requestId"] = "req_referenced_archive"
        assert app.state.web_chat_conversations.upsert(owner_id, conversation, 0)[0]
        app.state.web_chat_conversations.set_retention_days(30)
    # Fresh process startup invokes the real retention path against durable rows.
    reopened = create_app(settings)
    # The test installer creates a service key before lifespan loads keys.
    # Load persisted keys first so that creation cannot overwrite them.
    asyncio.run(reopened.state.api_keys.load())
    _install_web_chat_test_features(reopened)
    with TestClient(reopened):
        archive = reopened.state.generated_files
        assert archive.deletion_identity(orphan["id"]) is None
        assert archive.deletion_identity(referenced["id"]) is not None
        assert archive.deletion_identity(external["id"]) is not None
        assert archive.deletion_identity(recent["id"]) is not None

def test_plugin_checkpoint_preserves_normalized_plan_across_takeover(tmp_path: Path, monkeypatch):
    import app.web_chat_conversations_v1 as module
    import pytest
    now = [1000.0]
    monkeypatch.setattr(module.time, "time", lambda: now[0])
    store = WebChatConversationStoreV1(tmp_path)
    cid, mid = "c2a_durable_plan_0001", "message_assistant_01"
    conversation = _conversation(cid)
    conversation["messages"][1].update(pending=True, recoveryStatus="tool_planning")
    assert store.upsert("alice", conversation, 0)[0]
    assert store.plugin_task("alice", cid, mid, "claim", "holder_first")["granted"]
    plan = {"request_id": "req_planner_1234", "model": "gpt-6", "start_tool_calls": 0,
            "calls": [{"name": "github.list_issues", "arguments": {"repository":"owner/repo","page":1}}]}
    checkpoint = {"rounds":1,"tool_calls":0,"tool_events":[],"plan":plan}
    assert store.plugin_task("alice", cid, mid, "checkpoint", "holder_first", checkpoint)["granted"]
    bad = {**checkpoint,"plan":{**plan,"calls":[{"name":"unknown.write","arguments":{}}]}}
    with pytest.raises(ValueError):
        store.plugin_task("alice", cid, mid, "checkpoint", "holder_first", bad)
    now[0] += 181
    reopened = WebChatConversationStoreV1(tmp_path)
    resumed = reopened.plugin_task("alice", cid, mid, "takeover", "holder_second")
    assert resumed["granted"] and resumed["checkpoint"]["plan"] == plan

def test_plugin_provider_result_journal_recovers_full_response_and_fences_old_holder(tmp_path: Path, monkeypatch):
    import app.web_chat_conversations_v1 as module
    now = [1000.0]
    monkeypatch.setattr(module.time, "time", lambda: now[0])
    store = WebChatConversationStoreV1(tmp_path)
    cid, mid = "c2a_result_journal_001", "message_assistant_01"
    conversation = _conversation(cid)
    conversation["messages"][1].update(pending=True, recoveryStatus="tool_planning")
    assert store.upsert("alice", conversation, 0)[0]
    assert store.plugin_task("alice", cid, mid, "claim", "holder_first")["granted"]
    args = {"repository": "owner/repo", "page": 1}
    tool = "github.list_issues"
    second = {"repository": "owner/repo", "page": 2}
    checkpoint = {"rounds": 1, "tool_calls": 0, "tool_events": [],
        "plan": {"request_id": "req_planner_1234", "model": "gpt-6", "start_tool_calls": 0,
                 "calls": [{"name":tool,"arguments":args},{"name":tool,"arguments":second}]}}
    assert store.plugin_task("alice", cid, mid, "checkpoint", "holder_first", checkpoint)["granted"]
    first = ("alice", cid, mid, "holder_first", 1, tool)
    assert store.plugin_result(*first, {"repository":"other/repo"})["state"] == "denied"
    assert store.plugin_result(*first, args)["state"] == "claimed"
    assert store.plugin_result(*first, args)["state"] == "running"
    result = {"status": 200, "body": {"data":[{"body":"x"*12000}], "pagination":{"has_more":True}}}
    assert store.plugin_result(*first, args, result)["result"] == result
    assert store.plugin_result(*first, args)["result"] == result
    assert store.plugin_result(*first, second)["state"] == "claimed"
    now[0] += 181
    reopened = WebChatConversationStoreV1(tmp_path)
    assert reopened.plugin_result(*first, second, result)["state"] == "denied"
    assert not reopened.plugin_task("bob", cid, mid, "takeover", "holder_other")["granted"]
    resumed = reopened.plugin_task("alice", cid, mid, "takeover", "holder_second")
    assert resumed["granted"]
    assert resumed["tool_results"] == [{"round":1,"tool":tool,"arguments":args,"result":result}]
    successor = ("alice", cid, mid, "holder_second", 1, tool)
    assert reopened.plugin_result(*successor, args)["result"] == result
    assert reopened.plugin_result(*successor, second)["state"] == "claimed"
    assert reopened.plugin_result(*first, second, result)["state"] == "denied"
    assert reopened.plugin_result(*successor, second, result)["state"] == "completed"
    assert reopened.delete("alice", cid, 1)[0]
    with sqlite3.connect(reopened.path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM web_chat_plugin_results").fetchone()[0] == 0
    assert reopened.plugin_result(*successor, second)["state"] == "denied"


def test_extended_plugin_journal_supports_more_than_six_results_and_three_rounds(tmp_path: Path, monkeypatch):
    import app.web_chat_conversations_v1 as module
    now = [1000.0]
    monkeypatch.setattr(module.time, "time", lambda: now[0])
    store = WebChatConversationStoreV1(tmp_path)
    cid, mid, holder = "c2a_extended_plugin_0001", "message_assistant_01", "srv_extended"
    conversation = _conversation(cid)
    conversation["messages"][1].update(pending=True, recoveryStatus="tool_planning")
    assert store.upsert("alice", conversation, 0)[0]
    assert store.plugin_task("alice", cid, mid, "claim", holder)["granted"]

    for round_number in range(1, 8):
        if round_number > 1:
            reservation = store.reserve_plugin_planner("alice", cid, mid, holder, round_number)
            assert reservation and reservation["new"] is True
        args = {"page": round_number}
        plan = {
            "request_id": f"req_extended_plan_{round_number:02d}",
            "model": "gpt-6",
            "start_tool_calls": round_number - 1,
            "calls": [{"name":"github.list_user_repositories","arguments":args}],
        }
        checkpoint = {
            "rounds": round_number,
            "tool_calls": round_number - 1,
            "tool_events": [],
            "tool_event_limit": 36,
            "plan": plan,
            "auto_resume": True,
            "resume_connections": {"github":"a" * 64},
        }
        assert store.plugin_task("alice", cid, mid, "checkpoint", holder, checkpoint)["granted"]
        result_key = ("alice", cid, mid, holder, round_number, "github.list_user_repositories")
        assert store.plugin_result(*result_key, args)["state"] == "claimed"
        result = {"status":200,"body":{"data":[{"full_name":f"owner/repo-{round_number}"}]}}
        assert store.plugin_result(*result_key, args, result)["state"] == "completed"

    assert store.plugin_result(*result_key, args)["result"] == result
    with sqlite3.connect(store.path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM web_chat_plugin_results").fetchone()[0] == 7


def test_extended_plugin_checkpoint_persists_all_36_inventory_page_previews(tmp_path: Path):
    store = WebChatConversationStoreV1(tmp_path)
    cid, mid, holder = "c2a_inventory_previews_001", "message_assistant_01", "srv_inventory"
    conversation = _conversation(cid)
    conversation["messages"][1].update(pending=True, recoveryStatus="tool_planning")
    assert store.upsert("alice", conversation, 0)[0]
    assert store.plugin_task("alice", cid, mid, "claim", holder)["granted"]
    events = [{
        "toolName":"github.list_user_repositories",
        "callId":f"inventory-call-{index:02d}",
        "resultId":f"inventory-result-{index:02d}",
        "status":"completed",
        "arguments":json.dumps({"page":index + 1}),
        "output":"已读取仓库页",
        "resultPreview":"x" * 20000,
    } for index in range(36)]
    checkpoint = {
        "rounds":36,
        "tool_calls":36,
        "tool_events":events,
        "tool_event_limit":36,
        "plan":{
            "request_id":"req_inventory_preview_checkpoint",
            "model":"gpt-6",
            "start_tool_calls":36,
            "calls":[],
        },
        "auto_resume":True,
        "resume_connections":{"github":"a" * 64},
    }
    saved = store.plugin_task("alice", cid, mid, "checkpoint", holder, checkpoint)
    assert saved["granted"] is True
    with sqlite3.connect(store.path) as connection:
        saved = connection.execute(
            "SELECT payload FROM web_chat_plugin_checkpoints WHERE user_id=? AND conversation_id=? AND message_id=?",
            ("alice",cid,mid),
        ).fetchone()
    restored = json.loads(saved[0])
    assert len(restored["tool_events"]) == 36
    assert len(restored["tool_events"][-1]["resultPreview"]) == 20000


def test_completed_native_only_turn_is_preserved_and_owner_checked(tmp_path: Path):
    import pytest
    from types import SimpleNamespace
    from app.web_chat_conversations_v1 import normalize_conversation

    conversation = _conversation("c2a_native_only_0001")
    request_id = "req_native_only_123456"
    conversation["messages"][1].update(content="",requestId=request_id)
    accounts = SimpleNamespace(owns_key=lambda user,key: user=="owner" and key=="native-key")
    telemetry = {request_id:{"api_key_id":"native-key"}}
    row = normalize_conversation(conversation["id"],conversation,accounts=accounts,
                                 telemetry=telemetry,user_id="owner")
    assert row["messages"][1]["content"]==""
    assert row["messages"][1]["requestId"]==request_id
    store=WebChatConversationStoreV1(tmp_path)
    assert store.upsert("owner",row,0)[0]
    reopened=WebChatConversationStoreV1(tmp_path)
    assert reopened.list_for_user("owner")[0]["messages"][1]["requestId"]==request_id
    with pytest.raises(LookupError):
        normalize_conversation(conversation["id"],conversation,accounts=accounts,
                               telemetry=telemetry,user_id="other")
    without_telemetry = normalize_conversation(
        conversation["id"],conversation,accounts=accounts,telemetry={},user_id="owner"
    )
    assert [message["id"] for message in without_telemetry["messages"]] == [
        conversation["messages"][0]["id"]
    ]


def test_native_media_playback_is_owner_scoped_and_normalized():
    from types import SimpleNamespace
    from app.web_chat_conversations_v1 import normalize_conversation
    conversation=_conversation("c2a_native_playback_001")
    rid="req_native_playback_1234"
    conversation["messages"][1].update(requestId=rid,mediaPlayback=[
        {"fileId":"file_1234","positionMs":42000,"updatedAt":200,"url":"https://unsafe.example/token"},
        {"fileId":"file_1234","positionMs":1000,"updatedAt":300},
        {"fileId":"../unsafe","positionMs":5,"updatedAt":300},
    ])
    accounts=SimpleNamespace(owns_key=lambda user,key: user=="owner" and key=="native-key")
    row=normalize_conversation(conversation["id"],conversation,accounts=accounts,
                               telemetry={rid:{"api_key_id":"native-key"}},user_id="owner")
    assert row["messages"][1]["mediaPlayback"]==[{"fileId":"file_1234","positionMs":1000,"updatedAt":300}]
    row=normalize_conversation(conversation["id"],conversation,accounts=accounts,telemetry={},user_id="owner")
    assert "mediaPlayback" not in row["messages"][1]


def test_owned_empty_terminal_status_and_reference_only_reply_do_not_block_sync():
    from types import SimpleNamespace
    from app.web_chat_conversations_v1 import normalize_conversation
    import pytest

    conversation = _conversation("c2a_terminal_status_001")
    rid = "req_cancelled_123456"
    message = conversation["messages"][1]
    message.update(content="", requestId=rid, recoveryStatus="cancelled")
    accounts = SimpleNamespace(owns_key=lambda user,key: user=="owner" and key=="native-key")
    telemetry = {rid: {"api_key_id":"native-key"}}
    def normalize(user="owner", records=telemetry):
        return normalize_conversation(conversation["id"],conversation,accounts=accounts,
                                      telemetry=records,user_id=user)
    assert normalize()["messages"][1]["requestId"] == rid
    with pytest.raises(LookupError):
        normalize("other")
    without_owned_telemetry = normalize(records={})
    assert [row["id"] for row in without_owned_telemetry["messages"]] == [
        conversation["messages"][0]["id"]
    ]
    message.update(requestId="",recoveryStatus="completed",references=[
        {"url":"https://docs.python.org/3/","title":"Python"}])
    assert normalize()["messages"][1]["references"][0]["url"] == "https://docs.python.org/3/"
    message.update(references=[],content="   ")
    without_content = normalize()
    assert [row["id"] for row in without_content["messages"]] == [
        conversation["messages"][0]["id"]
    ]


def test_empty_conversation_is_rejected_as_a_durable_record():
    import pytest

    conversation = {
        "id": "c2a_empty_draft_0001",
        "title": "新对话",
        "model": "gpt-6",
        "apiKeyId": "",
        "createdAt": "2026-12-04T00:00:00Z",
        "updatedAt": "2026-12-04T00:00:00Z",
        "messages": [],
    }
    accounts = SimpleNamespace(owns_key=lambda _user, _key: False)
    with pytest.raises(ValueError, match="no persistable messages"):
        normalize_conversation(conversation["id"], conversation, accounts=accounts,
                               telemetry={}, user_id="owner")


def test_legacy_empty_conversation_rows_are_hidden_from_history_delta_and_search(tmp_path):
    store = WebChatConversationStoreV1(tmp_path)
    visible = _conversation("c2a_visible_history_001")
    assert store.upsert("owner", visible, 0)[0]

    empty_id = "c2a_legacy_empty_0001"
    empty = {
        "id": empty_id,
        "title": "legacy-empty-draft-marker-xyz",
        "model": "gpt-6",
        "apiKeyId": "",
        "createdAt": "2026-12-04T00:00:00Z",
        "updatedAt": "2026-12-04T00:00:01Z",
        "messages": [],
    }
    with sqlite3.connect(store.path) as connection:
        connection.execute(
            """INSERT INTO web_chat_conversations
               (user_id, conversation_id, revision, updated_at, deleted, payload)
               VALUES (?, ?, 1, ?, 0, ?)""",
            ("owner", empty_id, empty["updatedAt"], json.dumps(empty, ensure_ascii=False)),
        )

    assert [row["id"] for row in store.list_for_user("owner")] == [visible["id"]]
    assert empty_id not in {row["id"] for row in store.delta_for_user("owner", {})}
    assert empty_id not in {row["id"] for row in store.delta_for_user("owner", {empty_id: 1})}
    assert store.search_for_user("owner", "legacy-empty-draft-marker-xyz") == []


def test_native_video_worker_socket_restart_reopens_canvas_and_webgl_channels(tmp_path):
    from types import SimpleNamespace

    app=create_app(Settings(
        CHAT2API_API_KEY="native-video-worker-restart-master-key",
        CHAT2API_DATA_DIR=str(tmp_path),
    ))
    _install_web_chat_test_features(app)
    request_id="req_native_worker_restart_12345"
    client_id="worker-native-video-restart"
    owner_key_id="native-video-owner-key"
    old_socket=object()
    new_socket=object()
    registry=app.state.registry
    registry.sockets[client_id]=old_socket
    registry.native_interaction_routes[request_id]={
        "client_id":client_id,"websocket":old_socket,"expires_mono":time.monotonic()+600,
    }
    app.state.telemetry=SimpleNamespace(get=lambda candidate:{
        "status":"completed","client_id":client_id,"api_key_id":owner_key_id,
    } if candidate==request_id else None)
    store=app.state.native_video_streams
    channels=[{"index":0,"width":320,"height":240},{"index":1,"width":320,"height":240}]
    opened=store.create(request_id=request_id,owner_key_id=owner_key_id,client_id=client_id,
        websocket=old_socket,revision=7,canvases=channels,codec="vp8")
    old_stream_id=opened["stream_id"]

    async def send_frame(socket,stream_id,channel,sequence,timestamp,keyframe,batch):
        return await app.state.native_video_chunk_receiver(client_id,socket,{
            "type":"chat.native.video.chunk","request_id":request_id,"stream_id":stream_id,
            "revision":7,"codec":"vp8","canvas_index":channel,"width":320,"height":240,
            "batch_id":batch,"frames":[{"sequence":sequence,"timestamp_us":timestamp,
                "keyframe":keyframe,"data":base64.b64encode(b"encoded-frame-"+bytes([sequence])).decode()}],
        })

    first=asyncio.run(send_frame(old_socket,old_stream_id,0,0,1000,True,"a"*32))
    second=asyncio.run(send_frame(old_socket,old_stream_id,1,0,1000,True,"b"*32))
    assert first["accepted"] is True and second["accepted"] is True
    assert store.poll(stream_id=old_stream_id,owner_key_id=owner_key_id,request_id=request_id,
        canvas_index=0,after=-1)["frames"][0]["keyframe"] is True

    # The original Worker socket closes. The new Worker binds the same request
    # route but receives a fresh stream ID and must re-prime both decoders.
    assert store.close_socket(old_socket)==1
    registry.sockets[client_id]=new_socket
    registry.native_interaction_routes[request_id]={
        "client_id":client_id,"websocket":new_socket,"expires_mono":time.monotonic()+600,
    }
    reopened=store.create(request_id=request_id,owner_key_id=owner_key_id,client_id=client_id,
        websocket=new_socket,revision=7,canvases=channels,codec="vp8")
    new_stream_id=reopened["stream_id"]
    assert new_stream_id!=old_stream_id
    stale=asyncio.run(send_frame(old_socket,old_stream_id,0,1,2000,True,"c"*32))
    assert stale["accepted"] is False
    assert stale["reason"]=="request-or-socket-not-active"

    # A delta from the restarted encoder is rejected until its fresh keyframe.
    delta=asyncio.run(send_frame(new_socket,new_stream_id,0,0,1000,False,"d"*32))
    assert delta["accepted"] is False and delta["reason"]=="keyframe-required"
    canvas_key=asyncio.run(send_frame(new_socket,new_stream_id,0,1,2000,True,"e"*32))
    webgl_key=asyncio.run(send_frame(new_socket,new_stream_id,1,0,1000,True,"f"*32))
    assert canvas_key["accepted"] is True and webgl_key["accepted"] is True

    canvas_frames=store.poll(stream_id=new_stream_id,owner_key_id=owner_key_id,request_id=request_id,
        canvas_index=0,after=-1)["frames"]
    webgl_frames=store.poll(stream_id=new_stream_id,owner_key_id=owner_key_id,request_id=request_id,
        canvas_index=1,after=-1)["frames"]
    assert [(frame["sequence"],frame["keyframe"]) for frame in canvas_frames]==[(1,True)]
    assert [(frame["sequence"],frame["keyframe"]) for frame in webgl_frames]==[(0,True)]
    assert asyncio.run(app.state.native_video_heartbeat_receiver(client_id,new_socket,{
        "type":"chat.native.video.heartbeat","request_id":request_id,
        "stream_id":new_stream_id,"revision":7,
    })) is True
    assert registry.native_interaction_routes[request_id]["expires_mono"]>time.monotonic()+1700
    assert store.poll(stream_id=old_stream_id,owner_key_id=owner_key_id,request_id=request_id,
        canvas_index=0,after=-1) is None
    assert store.close_socket(new_socket)==1
    assert store.total_bytes==0,"all frame buffers must be released after the restarted Worker disconnects"

def test_deep_review_tool_event_limits_are_bounded_and_persisted():
    import pytest

    events = [{
        "toolName": "github.search_code",
        "callId": f"deep-call-{index}",
        "status": "completed",
        "arguments": "{}",
        "output": f"result-{index}",
    } for index in range(36)]
    assert len(_normalize_tool_events(events, "assistant", 36)) == 36
    repository_event = {
        **events[0],
        "toolName":"github.list_user_repositories",
        "resultPreview":"x" * 24000,
    }
    assert len(_normalize_tool_events([repository_event], "assistant", 36)[0]["resultPreview"]) == 24000
    with pytest.raises(ValueError, match="tool result preview is invalid"):
        _normalize_tool_events([{**repository_event,"resultPreview":"x" * 24001}], "assistant", 36)
    with pytest.raises(ValueError, match="message tool activity is invalid"):
        _normalize_tool_events(events[:7], "assistant")

    checkpoint = _normalize_plugin_checkpoint({
        "rounds": 36,
        "tool_calls": 36,
        "tool_events": events,
        "tool_event_limit": 36,
    })
    assert checkpoint["rounds"] == 36
    assert checkpoint["tool_calls"] == 36
    assert checkpoint["tool_event_limit"] == 36
    assert len(checkpoint["tool_events"]) == 36
    legacy_checkpoint = _normalize_plugin_checkpoint({
        "rounds": 3, "tool_calls": 9, "tool_events": events[:6],
    })
    assert "tool_event_limit" not in legacy_checkpoint
    with pytest.raises(ValueError, match="invalid plugin checkpoint counters"):
        _normalize_plugin_checkpoint({
            "rounds": 37, "tool_calls": 36, "tool_events": events,
            "tool_event_limit": 36,
        })
    with pytest.raises(ValueError, match="invalid plugin checkpoint counters"):
        _normalize_plugin_checkpoint({
            "rounds": 3, "tool_calls": 10, "tool_events": events[:6],
        })

    accounts = SimpleNamespace(owns_key=lambda *_args: True)
    telemetry = SimpleNamespace(get=lambda _request_id: None)
    raw = {
        "id": "conversation-deep-review",
        "title": "Deep review",
        "model": "gpt-6",
        "apiKeyId": "",
        "messages": [{
            "id": "message-deep-review",
            "role": "assistant",
            "content": "Deep review completed",
            "createdAt": "",
            "requestId": "",
            "pending": False,
            "toolEventLimit": 36,
            "toolEvents": events,
        }],
    }
    normalized = normalize_conversation(raw["id"], raw, accounts=accounts, telemetry=telemetry, user_id="user")
    assert normalized["messages"][0]["toolEventLimit"] == 36
    assert len(normalized["messages"][0]["toolEvents"]) == 36

    raw["messages"][0].pop("toolEventLimit")
    raw["messages"][0]["toolEvents"] = events[:7]
    with pytest.raises(ValueError, match="message tool activity is invalid"):
        normalize_conversation(raw["id"], raw, accounts=accounts, telemetry=telemetry, user_id="user")


def test_server_plugin_thinking_summary_is_durable_and_streamed_to_conversation_deltas(tmp_path: Path):
    store=WebChatConversationStoreV1(tmp_path)
    cid,mid="c2a_progress_summary_01","message_assistant_01"
    conversation=_conversation(cid)
    assistant=conversation["messages"][-1]
    assistant.update(content="",requestId="",pending=True,recoveryStatus="tool_planning",
                     toolEventLimit=36)
    binding="a"*64
    assert store.upsert("alice",conversation,0,plugin_start=(mid,{"github":binding}))[0]
    queued=store.plugin_task("alice",cid,mid,"status")
    assert queued["checkpoint"]["rounds"]==0
    holder="srv_progress_summary"
    assert store.plugin_task("alice",cid,mid,"takeover",holder)["granted"]
    before=store.get_for_user("alice",cid)
    checkpoint={
        **queued["checkpoint"],
        "thinking_summary":"正在读取 owner/repo PR #12 的变更文件。",
        "thinking_steps":[
            "已将插件任务提交给服务端。",
            "正在读取 owner/repo PR #12 的变更文件。",
        ],
        "progress_revision":1,
    }
    assert store.plugin_task("alice",cid,mid,"checkpoint",holder,checkpoint)["granted"]
    running=store.plugin_task("alice",cid,mid,"status")
    assert running["progress"]["thinking_summary"]==checkpoint["thinking_summary"]
    assert running["progress"]["thinking_steps"]==checkpoint["thinking_steps"]
    changed=store.delta_for_user("alice",{cid:before["revision"]})
    assert len(changed)==1
    delta_message=changed[0]["messages"][-1]
    assert delta_message["thinkingSummary"]==checkpoint["thinking_summary"]
    assert delta_message["thinkingSteps"]==checkpoint["thinking_steps"]

    generation_before_final = store.change_generation("alice")
    revision_before_final = store.get_for_user("alice",cid)["revision"]
    assert store.finish_plugin_recovery("alice",cid,mid,holder,"PR 审查完成。",success=True)
    saved=store.get_for_user("alice",cid)
    final_message=saved["messages"][-1]
    assert final_message["pending"] is False
    assert store.change_generation("alice") > generation_before_final
    final_delta = store.delta_for_user("alice",{cid:revision_before_final})
    assert len(final_delta) == 1
    assert final_delta[0]["messages"][-1]["content"] == "PR 审查完成。"
    assert final_delta[0]["messages"][-1]["pending"] is False
    assert final_delta[0]["messages"][-1]["recoveryStatus"] == "completed"
    assert final_message["thinkingSummary"]==checkpoint["thinking_summary"]
    assert final_message["thinkingSteps"]==checkpoint["thinking_steps"]
    normalized=normalize_conversation(
        cid,saved,accounts=SimpleNamespace(owns_key=lambda *_args:True),
        telemetry=SimpleNamespace(get=lambda _request_id:None),user_id="alice",
    )
    assert normalized["messages"][-1]["thinkingSummary"]==checkpoint["thinking_summary"]
    assert normalized["messages"][-1]["thinkingSteps"]==checkpoint["thinking_steps"]


def test_metadata_only_resync_keeps_recent_activity_order(tmp_path):
    store=WebChatConversationStoreV1(tmp_path)
    old=_conversation("c2a_recent_old_0001")
    ok,a=store.upsert("usr_owner",old,0)
    assert ok
    ok,b=store.upsert("usr_owner",_conversation("c2a_recent_new_0001"),0)
    assert ok
    old["messages"][1]["finishedAt"]="2026-11-20T00:00:02Z"
    ok,a2=store.upsert("usr_owner",old,a["revision"])
    assert ok and a2["updatedAt"]==a["updatedAt"]
    assert [row["id"] for row in store.list_for_user("usr_owner")][:2]==[b["id"],a["id"]]



def test_catalog_returns_metadata_keyset_pages_and_owner_isolation(tmp_path):
    store=WebChatConversationStoreV1(tmp_path)
    ids=[f"c2a_catalog_{i:04d}" for i in range(37)]
    for cid in ids:
        ok,_=store.upsert("usr_owner",_conversation(cid),0)
        assert ok
    store.upsert("usr_other",_conversation("c2a_catalog_private"),0)
    rows=[];cursor=""
    while True:
        page=store.catalog_for_user("usr_owner",limit=7,cursor=cursor)
        assert all("messages" not in row for row in page["data"])
        rows.extend(row["id"] for row in page["data"])
        cursor=page["next_cursor"]
        if not cursor:break
    assert rows==ids[::-1]
    assert store.get_for_user("usr_other",ids[0]) is None
    assert store.get_for_user("usr_owner",ids[0])["messages"]



def test_feedback_metadata_does_not_reorder_recent_history(tmp_path):
    store=WebChatConversationStoreV1(tmp_path)
    row=_conversation("c2a_feedback_0001")
    ok,saved=store.upsert("usr_owner",row,0)
    assert ok
    row["messages"][1]["feedback"]="up"
    row["messages"][1]["feedbackUpdatedAt"]=int(time.time()*1000)
    ok,updated=store.upsert("usr_owner",row,saved["revision"])
    assert ok and updated["updatedAt"]==saved["updatedAt"]
    assert store.get_for_user("usr_owner",row["id"])["messages"][1]["feedback"]=="up"



def test_reply_variants_select_only_one_answer_for_model_context():
    from app.web_chat_reply_variants import selected_reply_messages
    rows=[
        {"id":"user_1","role":"user","content":"question","selectedReplyId":"reply_1"},
        {"id":"reply_1","role":"assistant","content":"original"},
        {"id":"reply_2","role":"assistant","retryOf":"user_1","content":"regenerated"},
        {"id":"user_2","role":"user","content":"follow up"},
    ]
    assert [r["id"] for r in selected_reply_messages(rows)]==["user_1","reply_1","user_2"]
    rows[0]["selectedReplyId"]="reply_2"
    assert [r["id"] for r in selected_reply_messages(rows)]==["user_1","reply_2","user_2"]


def test_public_share_is_text_only_owner_scoped_and_revocable(tmp_path):
    store=WebChatConversationStoreV1(tmp_path)
    row=_conversation("c2a_share_0001")
    row["messages"][1]["content"]="answer https://chat.example/api/media/private_id/private_token [file](/api/generated-files/gen_abcdefgh/secret)"
    ok,_=store.upsert("usr_owner",row,0)
    assert ok
    import pytest
    with pytest.raises(LookupError):
        store.create_message_share("usr_other",row["id"],row["messages"][1]["id"])
    share=store.create_message_share("usr_owner",row["id"],row["messages"][1]["id"])
    token=share["share_url"].rsplit("/",1)[1]
    body=store.read_message_share(token)
    assert body.startswith("answer")
    assert "private_token" not in body and "/secret" not in body
    assert store.revoke_message_shares("usr_other",row["id"],row["messages"][1]["id"])==0
    assert store.read_message_share(token)==body
    assert store.revoke_message_shares("usr_owner",row["id"],row["messages"][1]["id"])==1
    assert store.read_message_share(token) is None


def test_conversation_organization_is_owner_scoped_and_survives_stale_body_writes(tmp_path):
    from app.web_chat_conversations_v1 import WebChatConversationStoreV1
    store = WebChatConversationStoreV1(tmp_path)
    row = _conversation("c2a_organization_0001")
    ok, saved = store.upsert("usr_owner", row, 0)
    assert ok
    cid = row["id"]
    import pytest
    with pytest.raises(LookupError):
        store.update_organization("usr_other", cid, {"locked": True})
    updated = store.update_organization("usr_owner", cid, {"pinned": True, "locked": True, "project": "demo"})
    assert updated["revision"] == 2
    ok, saved = store.upsert("usr_owner", row, 2)
    assert ok and saved["organization"]["pinned"]
    assert saved["organization"]["project"] == "demo"
    assert not store.delete("usr_owner", cid, saved["revision"])[0]
    catalog = store.catalog_for_user("usr_owner")
    assert catalog["pinned"][0]["id"] == cid
    assert catalog["data"][0]["organization"]["locked"]
    updated = store.update_organization("usr_owner", cid, {"archived": True, "locked": False})
    assert not store.catalog_for_user("usr_owner").get("pinned")
    assert store.get_for_user("usr_owner", cid)["organization"]["archived"]
    assert store.delete("usr_owner", cid, updated["revision"])[0]


def test_full_conversation_share_snapshot(tmp_path):
    from app.web_chat_conversations_v1 import WebChatConversationStoreV1, _CONVERSATION_SHARE_ID
    store = WebChatConversationStoreV1(tmp_path)
    row = _conversation("c2a_fullshare_0001")
    row["messages"][0]["content"] = "question"
    row["messages"][1]["content"] = "answer /api/files/private"
    assert store.upsert("usr_owner", row, 0)[0]
    link = store.create_message_share("usr_owner", row["id"], _CONVERSATION_SHARE_ID)
    token = link["share_url"].rsplit("/", 1)[-1]
    body = store.read_message_share(token)
    assert "question" in body and "answer" in body and "/api/files/private" not in body
    assert store.revoke_message_shares("usr_owner", row["id"], _CONVERSATION_SHARE_ID) == 1
    assert store.read_message_share(token) is None


def test_pinned_old_conversation_is_available_outside_recent_catalog_page(tmp_path):
    store = WebChatConversationStoreV1(tmp_path)
    for index in range(4):
        assert store.upsert("usr_owner", _conversation(f"c2a_pinned_page_{index:04d}"), 0)[0]
    first = "c2a_pinned_page_0000"
    store.update_organization("usr_owner", first, {"pinned": True})
    page = store.catalog_for_user("usr_owner", limit=1)
    assert page["data"][0]["id"] != first
    assert page["pinned"][0]["id"] == first
    assert not store.catalog_for_user("usr_other").get("pinned")


def test_exact_current_revision_resync_does_not_generate_a_new_revision(tmp_path):
    # The .486 dedicated test reached a completed owner row, but the server
    # still recorded repeated PUT 409/200 during client and final writeback.
    # An unchanged current-revision resync must not create revision churn.
    from copy import deepcopy
    store=WebChatConversationStoreV1(tmp_path)
    row=_conversation("c2a_exact_resync_0001")
    ok,saved=store.upsert("usr_owner",deepcopy(row),0)
    assert ok and saved["revision"]==1
    generation=store.change_generation("usr_owner")
    replay=deepcopy(row)
    replay["updatedAt"]="2026-12-29T09:46:20Z"
    ok,same=store.upsert("usr_owner",replay,1)
    assert ok and same==saved
    assert store.change_generation("usr_owner")==generation
    # Preserve strict CAS on stale expected revisions, even if body identical.
    ok,conflict=store.upsert("usr_owner",replay,0)
    assert not ok and conflict==saved
    assert store.change_generation("usr_owner")==generation
    # True metadata edits and user content remain mutations.
    replay["messages"][1]["feedback"]="up"
    replay["messages"][1]["feedbackUpdatedAt"]=int(time.time()*1000)
    ok,updated=store.upsert("usr_owner",replay,1)
    assert ok and updated["revision"]==2
    assert updated["messages"][1]["feedback"]=="up"
    assert store.change_generation("usr_owner")==generation+1
    ok,same=store.upsert("usr_owner",replay,2)
    assert ok and same==updated
    assert store.change_generation("usr_owner")==generation+1
    ok,foreign=store.upsert("usr_other",deepcopy(row),0)
    assert ok and foreign["revision"]==1
    assert store.get_for_user("usr_owner",row["id"])==updated
    assert store.get_for_user("usr_other",row["id"])==foreign


def test_pending_recovery_provenance_is_owner_bound_and_durable(tmp_path):
    import pytest
    conversation = _conversation("c2a_pending_recovery_1234")
    rid = "req_pending_recovery_1234"
    message = conversation["messages"][1]
    message.update(content="A😀B", requestId=rid, pending=True,
                   recoveryStatus="recovering", lastEventId=3, provisionalRecoveryText=True)
    accounts = SimpleNamespace(owns_key=lambda user,key: user=="owner" and key=="native-key")
    telemetry = {rid:{"api_key_id":"native-key"}}
    def normalized(user="owner", records=telemetry):
        return normalize_conversation(conversation["id"],conversation,accounts=accounts,
                                      telemetry=records,user_id=user)
    row = normalized()
    assert row["messages"][1]["provisionalRecoveryText"] is True
    assert row["messages"][1]["lastEventId"] == 3
    store = WebChatConversationStoreV1(tmp_path)
    assert store.upsert("owner",row,0)[0]
    reopened=WebChatConversationStoreV1(tmp_path)
    assert reopened.list_for_user("owner")[0]["messages"][1]["provisionalRecoveryText"] is True
    assert not reopened.list_for_user("other")
    with pytest.raises(LookupError):
        normalized("other")
    assert "provisionalRecoveryText" not in normalized(records={})["messages"][1]
    for changes in (
        {"pending":False,"recoveryStatus":"completed"},
        {"requestId":""},
        {"provisionalRecoveryText":"true"},
        {"content":""},
    ):
        previous=dict(message)
        message.update(changes)
        assert "provisionalRecoveryText" not in normalized()["messages"][1]
        message.clear()
        message.update(previous)
