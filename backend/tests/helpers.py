"""Shared test doubles."""

from datetime import datetime, timezone

import pytest

from app.core.clock import Clock
from app.domain.models import Currency
from app.domain.policy import DEFAULT_POLICY, Policy
from app.llm.base import LLMResponse


class MonoClock(Clock):
    """Clock whose monotonic time advances only when told to."""

    def __init__(self, moment: datetime | None = None, start: float = 1000.0):
        self._moment = moment or datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc)
        self._mono = start

    def now(self) -> datetime:
        return self._moment

    def today(self):
        return self._moment.date()

    def monotonic(self) -> float:
        return self._mono

    def advance(self, seconds: float) -> None:
        self._mono += seconds


class ScriptedProvider:
    name = "scripted"
    model = "scripted-1"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0
        self.seen_facts: list[dict] = []

    def generate(self, stage: str, facts: dict, *, timeout_ms: int = 4000) -> LLMResponse:
        self.seen_facts.append(facts)
        index = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        item = self.responses[index]
        if isinstance(item, Exception):
            raise item
        return LLMResponse(payload=item, provider=self.name, model=self.model, latency_ms=5)


# fixture moved to conftest
# @pytest.fixture
def policy() -> Policy:
    return DEFAULT_POLICY


# fixture moved to conftest
# @pytest.fixture
def clock() -> MonoClock:
    return MonoClock()


# fixture moved to conftest
# @pytest.fixture
def scripted():
    return ScriptedProvider
