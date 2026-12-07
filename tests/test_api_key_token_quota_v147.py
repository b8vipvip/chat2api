from __future__ import annotations

import asyncio

from app.api_keys import ApiKeyStore, ManagedApiKey
from app.telemetry import TelemetryStore


def test_key_quota_persistent_deduplicated_and_exhaustion(tmp_path):
    async def scenario():
        store = ApiKeyStore(tmp_path, "quota-secret")
        telemetry = TelemetryStore(tmp_path)
        telemetry.usage_accounting = store.account_completed_usage
        key, secret = await store.create("quota-test")
        key_id = key["key_id"]
        assert key["token_quota"] is None
        assert await store.authenticate(secret) is not None

        await store.update(key_id, token_quota=5)
        first = {"request_id": "req_first", "api_key_id": key_id,
                 "status": "completed", "usage": {"total_tokens": 3}}
        await telemetry.upsert(first)
        await telemetry.upsert(first)  # Upsert/retry must not double-charge.
        assert store.get_public(key_id)["tokens_used"] == 3
        await telemetry.upsert({"request_id": "req_fail", "api_key_id": key_id,
                                "status": "error", "usage": {"total_tokens": 200}})
        assert store.get_public(key_id)["tokens_used"] == 3
        await telemetry.upsert({"request_id": "req_second", "api_key_id": key_id,
                                "status": "completed", "usage": {"total_tokens": 2}})
        exhausted = store.get_public(key_id)
        assert exhausted["tokens_used"] == 5
        assert exhausted["tokens_remaining"] == 0
        assert exhausted["quota_exhausted"] is True
        assert exhausted["enabled"] is False
        assert await store.authenticate(secret) is None

        reloaded = ApiKeyStore(tmp_path, "quota-secret")
        await reloaded.load()
        assert reloaded.get_public(key_id)["tokens_used"] == 5
        await reloaded.update(key_id, token_quota=8)
        assert reloaded.get_public(key_id)["enabled"] is True
        await reloaded.update(key_id, token_quota=None)
        assert reloaded.get_public(key_id)["tokens_remaining"] is None
        assert await reloaded.authenticate(secret) is not None

    asyncio.run(scenario())


def test_zero_token_quota_disables_immediately(tmp_path):
    async def scenario():
        store = ApiKeyStore(tmp_path, "quota-secret")
        key, token = await store.create("zero")
        await store.update(key["key_id"], token_quota=0)
        assert store.get_public(key["key_id"])["enabled"] is False
        assert await store.authenticate(token) is None

    asyncio.run(scenario())



def test_replayed_usage_retry_persists_ledger_after_interrupted_save(tmp_path):
    async def scenario():
        store = ApiKeyStore(tmp_path, "quota-retry-secret")
        key, _ = await store.create("retry")
        key_id = key["key_id"]
        original_save = store.save
        failed = {"once": True}

        async def fail_first_save():
            if failed["once"]:
                failed["once"] = False
                raise OSError("simulated durable ledger write interruption")
            await original_save()

        store.save = fail_first_save
        record = {
            "request_id": "req_usage_retry",
            "api_key_id": key_id,
            "status": "completed",
            "usage": {"total_tokens": 17},
        }
        try:
            await store.account_completed_usage(record)
        except OSError:
            pass
        else:
            raise AssertionError("the first accounting persistence attempt should fail")

        # The first call mutated memory before the simulated save failure.
        assert store.keys[key_id].charged_requests["req_usage_retry"] == 17
        assert store.keys[key_id].tokens_used == 17

        # A duplicate completion must retry persistence without charging twice.
        await store.account_completed_usage(record)
        assert store.keys[key_id].tokens_used == 17

        reloaded = ApiKeyStore(tmp_path, "quota-retry-secret")
        await reloaded.load()
        assert reloaded.keys[key_id].charged_requests["req_usage_retry"] == 17
        assert reloaded.keys[key_id].tokens_used == 17

    asyncio.run(scenario())



def test_web_chat_plugin_key_is_user_owned_mode2_scoped_and_reused(tmp_path):
    async def scenario():
        store = ApiKeyStore(tmp_path, "plugin-key-secret")
        first, token = await store.ensure_web_chat_plugin_key("user-plugin-1")
        assert first.kind == "managed"
        assert first.scopes == ("chat", "models")
        assert store.web_chat_plugin_keys["user-plugin-1"] == first.key_id
        assert store.keys[first.key_id].internal_owner_user_id is None
        assert store.get_public(first.key_id)["purpose"] == "web_chat_plugin"
        persisted = __import__("json").loads((tmp_path / "api_keys.json").read_text("utf-8"))
        assert all("plugin_owner_user_id" not in row and "plugin_purpose" not in row for row in persisted["keys"])
        index = __import__("json").loads((tmp_path / "web_chat_plugin_keys.json").read_text("utf-8"))
        assert index["users"]["user-plugin-1"] == first.key_id
        for row in persisted["keys"]:
            ManagedApiKey(**row)
        await store.save()
        reloaded_index = __import__("json").loads((tmp_path / "web_chat_plugin_keys.json").read_text("utf-8"))
        assert reloaded_index["users"]["user-plugin-1"] == first.key_id
        assert await store.authenticate(token) is not None

        # The dedicated key must not silently inherit broader scopes.
        store.keys[first.key_id].scopes.append("admin")
        await store.save()
        try:
            await store.ensure_web_chat_plugin_key("user-plugin-1")
        except ValueError as error:
            assert "limited to chat/models" in str(error)
        else:
            raise AssertionError("plugin API key must not gain broader API scopes")
        store.keys[first.key_id].scopes.remove("admin")
        await store.save()

        reloaded = ApiKeyStore(tmp_path, "plugin-key-secret")
        await reloaded.load()
        second, second_token = await reloaded.ensure_web_chat_plugin_key("user-plugin-1")
        assert second.key_id == first.key_id
        assert second_token == token
        other, _ = await reloaded.ensure_web_chat_plugin_key("user-plugin-2")
        assert other.key_id != first.key_id

        await reloaded.update(first.key_id, enabled=False)
        try:
            await reloaded.ensure_web_chat_plugin_key("user-plugin-1")
        except ValueError as error:
            assert "disabled" in str(error)
        else:
            raise AssertionError("a disabled plugin key must not be silently recreated or re-enabled")

    asyncio.run(scenario())



def test_web_chat_plugin_key_migrates_legacy_per_key_metadata_without_breaking_old_loader(tmp_path):
    async def scenario():
        store = ApiKeyStore(tmp_path, "plugin-key-legacy-secret")
        _, token = await store.create("legacy plugin key")
        payload = __import__("json").loads((tmp_path / "api_keys.json").read_text("utf-8"))
        key_id = payload["keys"][0]["key_id"]
        payload["keys"][0]["scopes"] = ["chat", "models"]
        payload["keys"][0]["plugin_owner_user_id"] = "legacy-user"
        payload["keys"][0]["plugin_purpose"] = "web_chat_plugin"
        (tmp_path / "api_keys.json").write_text(
            __import__("json").dumps(payload, ensure_ascii=False), encoding="utf-8"
        )

        migrated = ApiKeyStore(tmp_path, "plugin-key-legacy-secret")
        await migrated.load()
        assert migrated.web_chat_plugin_keys["legacy-user"] == key_id
        clean_payload = __import__("json").loads((tmp_path / "api_keys.json").read_text("utf-8"))
        assert all("plugin_owner_user_id" not in row and "plugin_purpose" not in row for row in clean_payload["keys"])
        for row in clean_payload["keys"]:
            ManagedApiKey(**row)
        index = __import__("json").loads((tmp_path / "web_chat_plugin_keys.json").read_text("utf-8"))
        assert index["users"]["legacy-user"] == key_id
        principal, recovered = await migrated.ensure_web_chat_plugin_key("legacy-user")
        assert principal.key_id == key_id
        assert recovered == token

    asyncio.run(scenario())
