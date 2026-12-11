"""Token-bucket rate limiting (provider side and API side)."""

from __future__ import annotations

import threading
import time


class TokenBucket:
    """Classic token bucket with an injectable monotonic clock."""

    def __init__(self, per_minute: int, burst: int | None = None, clock=time.monotonic) -> None:
        self.per_minute = max(1, int(per_minute))
        self.capacity = float(burst if burst is not None else max(1, min(self.per_minute, 10)))
        self.tokens = self.capacity
        self.rate_per_second = self.per_minute / 60.0
        self.clock = clock
        self.updated_at = clock()
        self.lock = threading.Lock()

    def _refill(self) -> None:
        now = self.clock()
        elapsed = max(0.0, now - self.updated_at)
        self.updated_at = now
        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate_per_second)

    def take(self, amount: float = 1.0) -> float:
        """Consume a token. Returns 0 when allowed, else the seconds to wait."""
        with self.lock:
            self._refill()
            if self.tokens >= amount:
                self.tokens -= amount
                return 0.0
            deficit = amount - self.tokens
            return deficit / self.rate_per_second
