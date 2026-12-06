"""Execution adapters: a sandbox settlement bank and a retrying webhook sink.

Both are deliberately boring. Financial actions are guarded by idempotency
keys, not by hope; the caller may retry a settlement submit freely and the
bank will return the original settlement instead of paying twice.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from app.core.clock import Clock
from app.core.errors import TransientSettlementError
from app.core.ids import idempotency_key, stable_id
from app.domain.models import Settlement, SettlementInstruction


@dataclass
class SandboxAccount:
    currency: str
    balance_minor: int


class SandboxBank:
    """Deterministic settlement simulator with idempotency and flake injection."""

    def __init__(
        self,
        accounts: dict[str, int] | None = None,
        *,
        flaky_beneficiaries: set[str] | None = None,
        clock: Clock | None = None,
    ):
        self.accounts = {
            code: SandboxAccount(currency=code, balance_minor=amount)
            for code, amount in (accounts or {}).items()
        }
        self.flaky = flaky_beneficiaries or set()
        self.clock = clock or Clock()
        self.settlements: dict[str, Settlement] = {}
        self._attempts: dict[str, int] = {}
        self.log: list[dict] = []

    def submit(self, instruction: SettlementInstruction) -> Settlement:
        existing = self.settlements.get(instruction.idempotency_key)
        if existing is not None:
            suppressed = existing.model_copy(
                update={"status": "duplicate_suppressed",
                        "note": "idempotency key already settled"}
            )
            self.log.append(
                {"event": "duplicate_suppressed", "instruction": instruction.instruction_id}
            )
            return suppressed

        attempts = self._attempts.get(instruction.idempotency_key, 0) + 1
        self._attempts[instruction.idempotency_key] = attempts
        if instruction.beneficiary_key in self.flaky and attempts == 1:
            self.log.append(
                {"event": "transient_failure", "instruction": instruction.instruction_id,
                 "attempt": attempts}
            )
            raise TransientSettlementError(
                f"rail timeout for {instruction.beneficiary_key} (attempt {attempts})"
            )

        account = self.accounts.get(instruction.currency.value)
        if account is not None and account.balance_minor < instruction.amount_minor:
            self.log.append({"event": "insufficient_funds", "instruction": instruction.instruction_id})
            return Settlement(
                settlement_id=stable_id("stl", instruction.instruction_id),
                instruction_id=instruction.instruction_id,
                txn_id=instruction.txn_id,
                status="failed",
                attempts=attempts,
                note="insufficient balance in sandbox account",
            )
        if account is not None:
            account.balance_minor -= instruction.amount_minor
        settlement = Settlement(
            settlement_id=stable_id("stl", instruction.idempotency_key),
            instruction_id=instruction.instruction_id,
            txn_id=instruction.txn_id,
            status="settled",
            attempts=attempts,
            settled_at=self.clock.now(),
            note="sandbox rail accepted",
        )
        self.settlements[instruction.idempotency_key] = settlement
        self.log.append({"event": "settled", "instruction": instruction.instruction_id})
        return settlement

    @staticmethod
    def build_instruction(
        txn_id: str, amount_minor: int, currency: str, beneficiary_key: str, value_on
    ) -> SettlementInstruction:
        key = idempotency_key("settle", txn_id, amount_minor, currency, value_on)
        return SettlementInstruction(
            instruction_id=stable_id("ins", txn_id),
            txn_id=txn_id,
            amount_minor=amount_minor,
            currency=currency,  # type: ignore[arg-type]
            beneficiary_key=beneficiary_key,
            value_on=value_on,
            idempotency_key=key,
        )


@dataclass
class DeliveryAttempt:
    attempt: int
    ok: bool
    detail: str


@dataclass
class DeliveryRecord:
    webhook: str
    event: str
    attempts: list[DeliveryAttempt] = field(default_factory=list)
    delivered: bool = False


class WebhookDispatcher:
    def __init__(
        self,
        endpoint: str | None,
        *,
        transport: Callable[[str, dict], None] | None = None,
        max_attempts: int = 3,
        backoff_s: float = 0.02,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.endpoint = endpoint
        self.transport = transport or (lambda url, payload: None)
        self.max_attempts = max_attempts
        self.backoff_s = backoff_s
        self.sleep = sleep
        self.records: list[DeliveryRecord] = []

    def dispatch(self, event: str, payload: dict) -> DeliveryRecord:
        record = DeliveryRecord(webhook=self.endpoint or "disabled", event=event)
        if not self.endpoint:
            record.attempts.append(DeliveryAttempt(0, True, "webhook disabled; no-op"))
            record.delivered = True
            self.records.append(record)
            return record
        delay = self.backoff_s
        for attempt in range(1, self.max_attempts + 1):
            try:
                self.transport(self.endpoint, {"event": event, "payload": payload})
                record.attempts.append(DeliveryAttempt(attempt, True, "2xx"))
                record.delivered = True
                break
            except Exception as exc:
                record.attempts.append(DeliveryAttempt(attempt, False, str(exc)))
                if attempt == self.max_attempts:
                    break
                self.sleep(delay)
                delay *= 2
        self.records.append(record)
        return record


class CaptureTransport:
    """In-memory transport used by tests and the demo harness."""

    def __init__(self, fail_times: int = 0):
        self.fail_times = fail_times
        self.deliveries: list[tuple[str, dict]] = []
        self.calls = 0

    def __call__(self, url: str, payload: dict) -> None:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise ConnectionError("sink unavailable (simulated 503)")
        self.deliveries.append((url, payload))


__all__ = [
    "CaptureTransport",
    "DeliveryAttempt",
    "DeliveryRecord",
    "SandboxBank",
    "WebhookDispatcher",
    "datetime",
]
