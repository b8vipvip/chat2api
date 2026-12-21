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
        telemetry._remember({
            "request_id": "req_long_partial_1210",
            "api_key_id": "owner-1210",
            "web_chat_mode": True,
            "status": "running",
            "response_text": "",
            "diagnostics": {},
        })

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
        assert stalled["response_text"] == partial
        assert stalled["response_text_available"] is False
        snapshot = await journal.snapshot("req_long_partial_1210", "owner-1210")
        assert snapshot["terminal_status"] == "stalled"
        assert snapshot["worker_partial_text"] == partial

    asyncio.run(scenario())
