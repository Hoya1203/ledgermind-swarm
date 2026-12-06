"""Injectable clock so that every timing-sensitive test is deterministic."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone


class Clock:
    def now(self) -> datetime:
        return datetime.now(tz=timezone.utc)

    def today(self) -> date:
        return self.now().date()

    def monotonic(self) -> float:
        import time

        return time.monotonic()


class FixedClock(Clock):
    def __init__(self, moment: datetime):
        self._moment = moment
        self._offset = timedelta(0)

    def now(self) -> datetime:
        return self._moment + self._offset

    def advance(self, **kwargs) -> None:
        self._offset += timedelta(**kwargs)

    def monotonic(self) -> float:
        return self._offset.total_seconds()


__all__ = ["Clock", "FixedClock"]
