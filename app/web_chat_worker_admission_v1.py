"""Capacity-aware Worker admission for Web Chat requests."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any


def _used_units(broker: Any, client_id: str) -> int:
    getter = getattr(broker, "client_used_units", None)
    if callable(getter):
        try:
            return max(0, int(getter(client_id)))
        except Exception:
            pass
    active = getattr(broker, "client_active_requests", None)
    if isinstance(active, dict):
        rows = active.get(client_id, {})
        if isinstance(rows, dict):
            return len(rows)
        if isinstance(rows, (list, tuple, set)):
            return len(rows)
    legacy = getattr(broker, "client_requests", None)
    if isinstance(legacy, dict) and client_id in legacy:
        return 1
    return 0


def _can_accept(broker: Any, client_id: str) -> bool:
    checker = getattr(broker, "can_accept", None)
    if callable(checker):
        try:
            return bool(checker(client_id, 1))
        except Exception:
            return False
    # Compatibility fallback for older Broker implementations. It is
    # deliberately conservative: only an idle Worker is considered spare.
    return _used_units(broker, client_id) == 0


def select_web_chat_worker(
    registry: Any,
    broker: Any,
    *,
    chooser: Callable[[list[str]], str] | None = None,
) -> tuple[str | None, bool]:
    """Return (worker_id, must_queue); busy-but-ready Workers are not offline.

    A Worker with active requests remains eligible while its Broker account
    concurrency budget has spare units. If every eligible Worker is at its
    account limit, choose the least-loaded one and let Broker's FIFO queue
    enforce the limit instead of returning a false "no Worker" response.
    """
    online = registry.online_client_ids()
    if not isinstance(online, (list, tuple, set, frozenset)):
        online = list(online or [])
    eligible: list[str] = []
    remaining = getattr(registry, "rate_limit_remaining_seconds", None)
    for raw_id in online:
        client_id = str(raw_id or "").strip()
        if not client_id:
            continue
        try:
            if not registry.chatgpt_routing_ready(client_id):
                continue
            cooling = max(0.0, float(remaining(client_id))) if callable(remaining) else 0.0
        except Exception:
            # An unknown readiness/cooldown state is not safe to dispatch.
            continue
        if cooling <= 0:
            eligible.append(client_id)
    if not eligible:
        return None, False

    spare = [client_id for client_id in eligible if _can_accept(broker, client_id)]
    if spare:
        choose = chooser or (lambda values: values[0])
        return choose(spare), False

    selected = min(eligible, key=lambda client_id: (_used_units(broker, client_id), client_id))
    return selected, True
