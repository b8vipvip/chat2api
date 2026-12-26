import asyncio

from app.telemetry import TelemetryStore
from app.web_chat_event_journal_v1 import WebChatEventJournal


def test_restart_recovery_keeps_full_bounded_partial_answer(tmp_path):
    async def scenario():
        journal = WebChatEventJournal(tmp_path)
        await journal.open()
        partial = "正文内容🙂" * 20_000
        # Worker deltas are intentionally bounded per event; a response may
        # span many durable checkpoints before the browser loses its stream.
        for offset in range(0, len(partial), 12_000):
            await journal.append_worker_event(
                "req_long_partial_1210",
                "owner-1210",
                {"type": "chat.delta", "delta": partial[offset:offset + 12_000]},
            )

        telemetry = TelemetryStore(tmp_path)
        await telemetry.upsert({
            "request_id": "req_long_partial_1210",
            "api_key_id": "owner-1210",
            "web_chat_mode": True,
            "status": "running",
            "response_text": "",
            "diagnostics": {},
        })

        # Reconstruct the store after durable persistence as in a real restart.
        telemetry = TelemetryStore(tmp_path)
        await telemetry.load()
        assert await telemetry.recover_running_after_restart(
            active_request_ids=set(), event_journal=journal,
        ) == 1
        recovering = telemetry.get("req_long_partial_1210")
        assert recovering["status"] == "recovering"
        assert recovering["response_text_available"] is False
        assert recovering["response_text_provisional"] == partial
        assert recovering["response_text_provisional_chars"] == len(partial)

        deadline = recovering["diagnostics"]["web_chat_recovery_deadline_at"]
        assert await telemetry.expire_recovering_after_restart(
            journal, now=deadline + 1,
        ) == 1
        stalled = telemetry.get("req_long_partial_1210")
        assert stalled["status"] == "stalled"
        assert stalled["response_text"] == ""
        assert stalled["response_text_available"] is False
        assert stalled["response_text_provisional"] == partial
        snapshot = await journal.snapshot("req_long_partial_1210", "owner-1210")
        assert snapshot["terminal_status"] == "stalled"
        assert snapshot["worker_partial_text"] == partial

    asyncio.run(scenario())


def test_truncated_terminal_does_not_erase_longer_worker_delta_checkpoint(tmp_path):
    async def scenario():
        journal = WebChatEventJournal(tmp_path)
        await journal.open()
        partial = "已收到的正文🙂" * 12_000
        for offset in range(0, len(partial), 12_000):
            await journal.append_worker_event(
                "req_terminal_trunc_1210",
                "owner-1210",
                {"type": "chat.delta", "delta": partial[offset:offset + 12_000]},
            )
        # The terminal event is intentionally bounded to 50k by the event
        # journal's forensic projection, while text_chars records the real size.
        await journal.append_worker_event(
            "req_terminal_trunc_1210",
            "owner-1210",
            {
                "type": "chat.completed",
                "text": partial[:50_000],
                "text_chars": len(partial),
            },
        )
        snapshot = await journal.snapshot("req_terminal_trunc_1210", "owner-1210")
        assert snapshot["worker_partial_text"] == partial
        assert snapshot["worker_text_truncated"] is True

    asyncio.run(scenario())


def test_stalled_terminal_keeps_more_than_50k_provisional_text(tmp_path):
    async def scenario():
        telemetry = TelemetryStore(tmp_path)
        await telemetry.upsert({
            "request_id": "req_provisional_1210",
            "api_key_id": "owner-1210",
            "web_chat_mode": True,
            "status": "running",
            "response_text": "",
            "diagnostics": {},
        })
        partial = "保留完整的中断正文🙂" * 10_000
        saved = await telemetry.upsert({
            "request_id": "req_provisional_1210",
            "status": "stalled",
            "response_text": partial,
            "diagnostics": {"web_chat_request_recovery": "broker-state-lost-after-restart-grace-expired"},
        })
        assert saved["status"] == "stalled"
        assert saved["response_text"] == ""
        assert saved["response_text_available"] is False
        assert saved["response_text_provisional"] == partial
        assert saved["response_text_provisional_chars"] == len(partial)

    asyncio.run(scenario())


def test_restart_grace_extends_delivered_prefix_and_persists_new_worker_deltas(tmp_path):
    async def scenario():
        request_id = "req_restart_prefix_1210"
        owner = "owner-restart-prefix"
        initial = "正文内容🙂" * 14_000
        suffix = "后续正文🌟" * 8_000
        journal = WebChatEventJournal(tmp_path)
        await journal.open()
        for i in range(0, len(initial), 12_000):
            await journal.append_worker_event(
                request_id, owner, {"type": "chat.delta", "delta": initial[i:i + 12_000]},
            )
        await journal.append_delivery(request_id, owner, initial[:4000])
        telemetry = TelemetryStore(tmp_path)
        await telemetry.upsert({
            "request_id": request_id,
            "api_key_id": owner,
            "web_chat_mode": True,
            "status": "running",
            "response_text": "",
            "response_text_provisional": initial[:1000],
            "diagnostics": {},
        })

        # Reconstruct the store after durable persistence as in a real restart.
        telemetry = TelemetryStore(tmp_path)
        await telemetry.load()
        assert await telemetry.recover_running_after_restart(set(), journal) == 1
        recovering = telemetry.get(request_id)
        assert recovering["status"] == "recovering"
        assert recovering["response_text_provisional"] == initial
        assert recovering["response_text_provisional_unverified"] is True
        assert recovering["response_text_available"] is False

        for i in range(0, len(suffix), 12_000):
            await journal.append_worker_event(
                request_id, owner, {"type": "chat.delta", "delta": suffix[i:i + 12_000]},
            )
        deadline = recovering["diagnostics"]["web_chat_recovery_deadline_at"]
        assert await telemetry.expire_recovering_after_restart(journal, now=deadline + 1) == 1

        restarted = TelemetryStore(tmp_path)
        await restarted.load()
        saved = restarted.get_archived(request_id)
        assert saved["status"] == "stalled"
        assert saved["response_text_provisional"] == initial + suffix
        assert saved["response_text_provisional_chars"] == len(initial + suffix)
        assert saved["response_text_provisional_unverified"] is True
        assert saved["response_text_available"] is False
        assert saved["response_text"] == ""
        assert (await journal.snapshot(request_id, owner))["terminal_status"] == "stalled"

    asyncio.run(scenario())


def test_restart_keeps_existing_conflicting_forensic_prefix(tmp_path):
    async def scenario():
        request_id = "req_conflicting_restart_1210"
        owner = "owner-restart-conflict"
        original = "原正文🙂" * 13_000
        journal = WebChatEventJournal(tmp_path)
        await journal.open()
        await journal.append_worker_event(
            request_id, owner, {"type": "chat.delta", "delta": "另一段不相容内容" * 8_000},
        )
        await journal.append_delivery(request_id, owner, "不相容的交付文本")
        telemetry = TelemetryStore(tmp_path)
        await telemetry.upsert({
            "request_id": request_id,
            "api_key_id": owner,
            "web_chat_mode": True,
            "status": "running",
            "response_text": "",
            "response_text_provisional": original,
            "diagnostics": {},
        })
        # Reconstruct the store after durable persistence as in a real restart.
        telemetry = TelemetryStore(tmp_path)
        await telemetry.load()
        assert await telemetry.recover_running_after_restart(set(), journal) == 1
        row = telemetry.get(request_id)
        assert row["response_text_provisional"] == original
        deadline = row["diagnostics"]["web_chat_recovery_deadline_at"]
        assert await telemetry.expire_recovering_after_restart(journal, now=deadline + 1) == 1
        assert telemetry.get(request_id)["response_text_provisional"] == original
        assert telemetry.get(request_id)["response_text_available"] is False

    asyncio.run(scenario())


def test_expiry_rechecks_deadline_after_journal_snapshot(tmp_path):
    async def scenario():
        request_id = "req_restart_deadline_1210"
        owner = "owner-restart-deadline"
        journal = WebChatEventJournal(tmp_path)
        await journal.open()
        telemetry = TelemetryStore(tmp_path)
        await telemetry.upsert({
            "request_id": request_id,
            "api_key_id": owner,
            "web_chat_mode": True,
            "status": "recovering",
            "response_text": "",
            "diagnostics": {"web_chat_recovery_deadline_at": 100.0},
        })

        class RenewingJournal:
            async def snapshot(self, request, key):
                snap = await journal.snapshot(request, key)
                await telemetry.merge_diagnostics(
                    request, {"web_chat_recovery_deadline_at": 300.0},
                )
                return snap

            async def append_terminal(self, *args, **kwargs):
                raise AssertionError("new recovery deadline must not be expired")

        assert await telemetry.expire_recovering_after_restart(
            RenewingJournal(), now=200.0,
        ) == 0
        assert telemetry.get(request_id)["status"] == "recovering"
        assert telemetry.get(request_id)["diagnostics"]["web_chat_recovery_deadline_at"] == 300.0
        assert (await journal.snapshot(request_id, owner))["terminal_status"] == ""

    asyncio.run(scenario())
