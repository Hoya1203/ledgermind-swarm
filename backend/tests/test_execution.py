"""Execution adapters: idempotency, transient failures, webhook retries."""

from __future__ import annotations

from datetime import date

import pytest

from app.core.errors import TransientSettlementError
from app.execution.adapters import (
    CaptureTransport,
    SandboxBank,
    WebhookDispatcher,
)


def instruction(txn_id="txn_1", amount=100_000, currency="KRW", beneficiary="baltic freight"):
    return SandboxBank.build_instruction(txn_id, amount, currency, beneficiary, date(2026, 12, 7))


def test_settlement_succeeds_and_debits_balance():
    bank = SandboxBank({"KRW": 1_000_000})
    settlement = bank.submit(instruction(amount=200_000))
    assert settlement.status == "settled"
    assert bank.accounts["KRW"].balance_minor == 800_000


def test_same_instruction_is_never_paid_twice():
    bank = SandboxBank({"KRW": 1_000_000})
    first = bank.submit(instruction())
    second = bank.submit(instruction())
    assert first.settlement_id == second.settlement_id
    assert second.status == "duplicate_suppressed"
    assert bank.accounts["KRW"].balance_minor == 900_000


def test_different_value_date_creates_new_idempotency_key():
    bank = SandboxBank({"KRW": 1_000_000})
    a = SandboxBank.build_instruction("t", 100_000, "KRW", "x", date(2026, 12, 7))
    b = SandboxBank.build_instruction("t", 100_000, "KRW", "x", date(2026, 12, 8))
    assert a.idempotency_key != b.idempotency_key


def test_transient_failure_on_first_attempt_then_succeeds():
    bank = SandboxBank({"KRW": 1_000_000}, flaky_beneficiaries={"flaky co"})
    with pytest.raises(TransientSettlementError):
        bank.submit(instruction(beneficiary="flaky co"))
    settlement = bank.submit(instruction(beneficiary="flaky co"))
    assert settlement.status == "settled"
    assert settlement.attempts == 2


def test_insufficient_funds_returns_failed_settlement():
    bank = SandboxBank({"KRW": 10})
    settlement = bank.submit(instruction(amount=1_000))
    assert settlement.status == "failed"
    assert "insufficient" in settlement.note


def test_webhook_retries_until_delivered():
    transport = CaptureTransport(fail_times=2)
    dispatcher = WebhookDispatcher("https://sink.example/hook", transport=transport,
                                   max_attempts=3, sleep=lambda _s: None)
    record = dispatcher.dispatch("run.completed", {"run_id": "r1"})
    assert record.delivered is True
    assert len(record.attempts) == 3
    assert [a.ok for a in record.attempts] == [False, False, True]
    assert transport.deliveries[0][1]["event"] == "run.completed"


def test_webhook_gives_up_after_max_attempts():
    transport = CaptureTransport(fail_times=99)
    dispatcher = WebhookDispatcher("https://sink.example/hook", transport=transport,
                                   max_attempts=2, sleep=lambda _s: None)
    record = dispatcher.dispatch("run.completed", {})
    assert record.delivered is False
    assert len(record.attempts) == 2


def test_webhook_disabled_is_a_noop():
    dispatcher = WebhookDispatcher(None, transport=CaptureTransport())
    record = dispatcher.dispatch("run.completed", {})
    assert record.delivered is True
    assert record.attempts[0].detail.startswith("webhook disabled")
