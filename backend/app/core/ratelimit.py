"""Token-bucket rate limiting shared across providers and tenants."""

from __future__ import annotations

import threading
from dataclasses import dataclass

from app.core.clock import Clock
from app.core.errors import RateLimited


@dataclass
class BucketState:
    tokens: float
    updated_at: float


class TokenBucket:
    """Thread-safe token bucket. Refill is continuous (leaky bucket smoothness)."""

    def __init__(
        self,
        rate_per_s: float,
        capacity: int | None = None,
        *,
        clock: Clock | None = None,
    ):
        if rate_per_s <= 0:
            raise ValueError("rate_per_s must be positive")
        self.rate = rate_per_s
        self.capacity = float(capacity or max(1, int(round(rate_per_s))))
        self._clock = clock or Clock()
        self._lock = threading.Lock()
        self._state = BucketState(tokens=self.capacity, updated_at=self._clock.monotonic())

    def _refill(self, now: float) -> None:
        elapsed = max(0.0, now - self._state.updated_at)
        self._state.tokens = min(self.capacity, self._state.tokens + elapsed * self.rate)
        self._state.updated_at = now

    def try_acquire(self, tokens: int = 1) -> bool:
        with self._lock:
            now = self._clock.monotonic()
            self._refill(now)
            if self._state.tokens >= tokens:
                self._state.tokens -= tokens
                return True
            return False

    def acquire(self, tokens: int = 1) -> None:
        if not self.try_acquire(tokens):
            raise RateLimited(
                "provider rate limit reached",
                detail={"rate_per_s": self.rate, "requested": tokens},
            )

    @property
    def available(self) -> float:
        with self._lock:
            self._refill(self._clock.monotonic())
            return round(self._state.tokens, 3)

    def snapshot(self) -> dict[str, float]:
        return {"rate_per_s": self.rate, "capacity": self.capacity, "available": self.available}


__all__ = ["TokenBucket"]
