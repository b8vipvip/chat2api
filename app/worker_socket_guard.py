"""Per-identity connection admission, called only after Worker authentication."""
from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field

logger = logging.getLogger("chat2api")


@dataclass
class WorkerSocketGuard:
    # Allow an ordinary restart and several immediate retries. Sustained
    # reconnects must earn another admission, without evicting a live socket.
    credits: float = 6
    updated: float | None = None
    warned: float = float("-inf")
    accepted: deque[float] = field(default_factory=lambda: deque(maxlen=20))
    generation: int = 0
    replacements: int = 0
    refused: int = 0
    last_heartbeat: float | None = None
    heartbeat_gap_ms: int | None = None

    def admit(self, client_id: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if self.updated is not None:
            self.credits = min(6, self.credits + (now - self.updated) / 5)
        self.updated = now
        while self.accepted and self.accepted[0] <= now - 60:
            self.accepted.popleft()
        if self.credits < 1:
            self.refused += 1
            if now - self.warned >= 30:
                logger.warning("Worker reconnect throttled client_id=%s accepted_60s=%d refused=%d replacements=%d",
                               client_id, len(self.accepted), self.refused, self.replacements)
                self.warned = now
            return False
        self.credits -= 1
        self.accepted.append(now)
        return True

    def opened(self, client_id: str, replacing: bool) -> int:
        self.generation += 1
        self.replacements += int(replacing)
        self.last_heartbeat = self.heartbeat_gap_ms = None
        logger.info("Worker connected client_id=%s generation=%d accepted_60s=%d replacements=%d",
                    client_id, self.generation, len(self.accepted), self.replacements)
        return self.generation

    def heartbeat(self) -> None:
        now = time.monotonic()
        if self.last_heartbeat is not None:
            self.heartbeat_gap_ms = round((now - self.last_heartbeat) * 1000)
        self.last_heartbeat = now
