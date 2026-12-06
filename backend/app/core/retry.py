"""Retry with exponential backoff + jitter, and a circuit breaker.

Retries are only for *transient* failures. A retry that would repeat a
non-idempotent financial action is forbidden by design: settlement calls are
guarded by idempotency keys at the boundary, never by blind retry.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, TypeVar

from app.core.clock import Clock
from app.core.errors import CircuitOpen

T = TypeVar("T")


@dataclass
class RetryPolicy:
    attempts: int = 3
    base_delay: float = 0.05
    max_delay: float = 1.0
    jitter: float = 0.25
    retry_on: tuple[type[BaseException], ...] = (Exception,)

    def delay_for(self, attempt: int, rng: random.Random | None = None) -> float:
        """attempt is 1-based; the first retry sleeps base_delay.

        The base is capped at ``max_delay``; jitter adds at most +/-``jitter``
        of that base, so the worst case is ``max_delay * (1 + jitter)``.
        """
        raw = min(self.max_delay, self.base_delay * (2 ** (attempt - 1)))
        r = (rng or random).random()
        spread = raw * self.jitter
        return max(0.0, raw - spread + (2 * spread * r))


@dataclass
class RetryOutcome:
    value: object
    attempts: int
    delays: list[float] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def call_with_retry(
    fn: Callable[[], T],
    policy: RetryPolicy,
    *,
    on_retry: Callable[[int, BaseException, float], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
) -> RetryOutcome:
    if policy.attempts < 1:
        raise ValueError("attempts must be >= 1")
    delays: list[float] = []
    errors: list[str] = []
    last: BaseException | None = None
    for attempt in range(1, policy.attempts + 1):
        try:
            value = fn()
            return RetryOutcome(value=value, attempts=attempt, delays=delays, errors=errors)
        except policy.retry_on as exc:  # type: ignore[misc]
            last = exc
            errors.append(f"{type(exc).__name__}: {exc}")
            if attempt == policy.attempts:
                break
            delay = policy.delay_for(attempt, rng)
            delays.append(delay)
            if on_retry:
                on_retry(attempt, exc, delay)
            if delay:
                sleep(delay)
        except Exception:
            raise
    assert last is not None
    raise last


class CircuitBreaker:
    """Classic three-state breaker, deterministic under an injected clock."""

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int = 3,
        reset_after_s: float = 20.0,
        clock: Clock | None = None,
    ):
        self.name = name
        self.failure_threshold = failure_threshold
        self.reset_after_s = reset_after_s
        self._clock = clock or Clock()
        self._failures = 0
        self._opened_at: float | None = None
        self.state = "closed"

    def before_call(self) -> None:
        if self.state == "open":
            assert self._opened_at is not None
            if self._clock.monotonic() - self._opened_at >= self.reset_after_s:
                self.state = "half_open"
            else:
                raise CircuitOpen(f"circuit '{self.name}' is open")

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None
        self.state = "closed"

    def record_failure(self) -> None:
        self._failures += 1
        if self._failures >= self.failure_threshold:
            self.state = "open"
            self._opened_at = self._clock.monotonic()

    def snapshot(self) -> dict[str, object]:
        return {"name": self.name, "state": self.state, "failures": self._failures}


__all__ = ["CircuitBreaker", "RetryOutcome", "RetryPolicy", "call_with_retry", "Iterable"]
