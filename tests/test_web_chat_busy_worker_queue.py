from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_web_chat_prefers_idle_worker_but_queues_when_all_healthy_workers_are_busy() -> None:
    source = (ROOT / "app/main.py").read_text(encoding="utf-8")
    start = source.index("def resolve_client_now(")
    end = source.index("async def resolve_client_with_reconnect_grace(", start)
    resolver = source[start:end]
    assert "available = [client_id for client_id in eligible if client_id not in busy]" in resolver
    assert "return secrets.choice(available)" in resolver
    # A busy Worker is still eligible for the canonical Broker FIFO. It must
    # not be rejected as unavailable before broker.create() can queue it.
    assert "if eligible:" in resolver
    assert "return secrets.choice(eligible)" in resolver
    assert "All ChatGPT-ready Workers are busy with other requests." not in resolver
    assert "state = await await_worker_admission_or_cancel(" in source
    assert "lambda: chat_request_service.reserve(request_id, client_id)" in source
    assert "discard_result=lambda acquired: broker.release(" in source


def test_worker_fifo_still_owns_busy_request_admission_and_release() -> None:
    source = (ROOT / "app/capacity_scheduler_v58.py").read_text(encoding="utf-8")
    assert "worker_queues[client_id]" in source
    assert "first_eligible(client_id) == request_id" in source
    assert "await base_release(request_id)" in source
    assert "condition.notify_all()" in source
