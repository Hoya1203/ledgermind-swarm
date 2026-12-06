"""LLM boundary: retries, rate limits, circuit breaking, guardrail rejection."""

from __future__ import annotations

import pytest

from app.core.ratelimit import TokenBucket
from app.core.retry import CircuitBreaker, RetryPolicy, call_with_retry
from app.domain.policy import DEFAULT_POLICY
from app.llm.base import ProviderCallError
from app.llm.deterministic import DeterministicProvider
from app.llm.guardrails import (
    GuardrailViolation,
    validate_audit,
    validate_guard,
    validate_parser,
    validate_treasury,
)
from app.llm.router import LLMRouter

from tests.helpers import MonoClock, ScriptedProvider

GUARD_FACTS = {
    "counts": {"critical": 1, "high": 0, "medium": 0, "low": 0},
    "top_findings": [],
    "transactions": [{"txn_id": "t1"}],
    "findings": [{"txn_id": "t1", "severity": "critical", "hard": True}],
}

TREASURY_FACTS = {
    "decisions": [
        {"txn_id": "t1", "disposition": "block"},
        {"txn_id": "t2", "disposition": "approve"},
    ],
    "hedges": [{"currency": "EUR"}],
    "liquidity": {},
    "deferred": [],
}

AUDIT_FACTS = {"run_id": "r1", "records": 3, "merkle_root": "abc"}


def router_with(provider, *, attempts=3, clock=None):
    return LLMRouter(
        [provider],
        DEFAULT_POLICY,
        retry=RetryPolicy(attempts=attempts, base_delay=0.0, jitter=0.0),
        breaker=CircuitBreaker("llm", failure_threshold=3, clock=clock or MonoClock()),
        limiter=TokenBucket(rate_per_s=100, capacity=100, clock=clock or MonoClock()),
        sleep=lambda _s: None,
    )


# ----------------------------------------------------------------- guardrails
def test_guard_accepts_valid_payload():
    payload = {"risk_level": "critical", "narrative": "One hard block present.", "flags": []}
    assert validate_guard(payload, GUARD_FACTS)["risk_level"] == "critical"


def test_guard_rejects_downgraded_risk():
    with pytest.raises(GuardrailViolation) as exc:
        validate_guard({"risk_level": "low", "narrative": "All clear.", "flags": []}, GUARD_FACTS)
    assert "below the deterministic floor" in exc.value.message


def test_guard_rejects_unknown_transaction():
    with pytest.raises(GuardrailViolation):
        validate_guard(
            {"risk_level": "critical", "narrative": "x", "flags": [
                {"txn_id": "ghost", "severity": "high", "reason": "made up"}
            ]},
            GUARD_FACTS,
        )


def test_guard_rejects_severity_downgrade_on_hard_finding():
    with pytest.raises(GuardrailViolation):
        validate_guard(
            {"risk_level": "critical", "narrative": "x",
             "flags": [{"txn_id": "t1", "severity": "medium", "reason": "looks fine"}]},
            GUARD_FACTS,
        )


def test_treasury_rejects_defer_of_blocked_item():
    with pytest.raises(GuardrailViolation) as exc:
        validate_treasury(
            {"narrative": "x", "hedge_currencies": [], "defer": ["t1"]}, TREASURY_FACTS
        )
    assert "not approved" in exc.value.message


def test_treasury_rejects_unflagged_hedge_currency():
    with pytest.raises(GuardrailViolation):
        validate_treasury(
            {"narrative": "x", "hedge_currencies": ["GBP"], "defer": []}, TREASURY_FACTS
        )


def test_treasury_accepts_valid_deferral():
    result = validate_treasury(
        {"narrative": "x", "hedge_currencies": ["EUR"], "defer": ["t2"]}, TREASURY_FACTS
    )
    assert result["defer"] == ["t2"]


def test_audit_rejects_overclaiming_attestation():
    with pytest.raises(GuardrailViolation):
        validate_audit({"narrative": "This record is certified by a regulator."}, AUDIT_FACTS)


def test_parser_rejects_unknown_doc_reference():
    with pytest.raises(GuardrailViolation):
        validate_parser(
            {"narrative": "ok", "quarantine_notes": [{"doc_id": "ghost", "reason": "x"}]},
            {"quarantined": [{"doc_id": "D1"}]},
        )


# --------------------------------------------------------------------- router
def test_router_uses_deterministic_provider_by_default():
    router = LLMRouter([DeterministicProvider()], DEFAULT_POLICY, sleep=lambda _s: None)
    result = router.refine("guard", GUARD_FACTS)
    assert result.section.accepted is True
    assert result.section.provider == "deterministic"
    assert result.payload["risk_level"] == "critical"


def test_router_retries_transient_error_then_succeeds():
    provider = ScriptedProvider(
        [ProviderCallError("429 rate limited", status=429), {"risk_level": "critical",
                                                            "narrative": "ok", "flags": []}]
    )
    router = router_with(provider)
    result = router.refine("guard", GUARD_FACTS)
    assert provider.calls == 2
    assert result.section.attempts == 2
    assert result.section.accepted is True


def test_router_falls_back_after_exhausting_retries():
    provider = ScriptedProvider([ProviderCallError("boom", retryable=True)])
    router = router_with(provider, attempts=3)
    result = router.refine("guard", GUARD_FACTS)
    assert provider.calls == 3
    assert result.section.accepted is False
    assert "boom" in (result.section.fallback_reason or "")
    assert result.payload["risk_level"] == "critical"  # deterministic baseline still wins


def test_router_does_not_retry_permanent_errors():
    provider = ScriptedProvider([ProviderCallError("invalid api key", retryable=False)])
    router = router_with(provider)
    result = router.refine("guard", GUARD_FACTS)
    assert provider.calls == 1
    assert result.section.accepted is False


def test_router_rejects_guardrail_violation_and_records_divergence():
    provider = ScriptedProvider(
        [{"risk_level": "low", "narrative": "Nothing to see here.", "flags": []}]
    )
    router = router_with(provider)
    result = router.refine("guard", GUARD_FACTS)
    assert result.section.accepted is False
    assert result.section.fallback_reason == "guardrail_violation"
    assert result.section.divergence["winner"] == "deterministic"
    assert result.payload["risk_level"] == "critical"


def test_router_respects_disabled_policy():
    policy = DEFAULT_POLICY.model_copy(update={"llm_enabled": False})
    router = LLMRouter([DeterministicProvider()], policy, sleep=lambda _s: None)
    result = router.refine("guard", GUARD_FACTS)
    assert result.section.attempted is False
    assert result.section.fallback_reason == "llm_disabled_by_policy"


def test_circuit_opens_after_failures():
    clock = MonoClock()
    provider = ScriptedProvider([ProviderCallError("down", retryable=True)])
    router = LLMRouter(
        [provider],
        DEFAULT_POLICY,
        retry=RetryPolicy(attempts=1, base_delay=0, jitter=0),
        breaker=CircuitBreaker("llm", failure_threshold=2, clock=clock),
        limiter=TokenBucket(rate_per_s=100, capacity=100, clock=clock),
        sleep=lambda _s: None,
    )
    router.refine("guard", GUARD_FACTS)
    router.refine("guard", GUARD_FACTS)
    assert router.breaker.state == "open"
    calls_before = provider.calls
    third = router.refine("guard", GUARD_FACTS)
    assert provider.calls == calls_before  # skipped while open
    assert "circuit_open" in (third.section.fallback_reason or "")


# ---------------------------------------------------------------- primitives
def test_retry_policy_backoff_is_bounded_and_jittered():
    policy = RetryPolicy(attempts=5, base_delay=0.1, max_delay=0.5, jitter=0.5)
    delays = [policy.delay_for(i) for i in range(1, 6)]
    assert delays[0] <= 0.15
    # base delay is capped at max_delay; jitter adds at most +/-50% around it
    assert max(delays) <= 0.5 * 1.5
    assert len(set(delays)) > 1


def test_call_with_retry_reports_attempts():
    attempts = {"n": 0}

    def flaky():
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise ValueError("transient")
        return "ok"

    outcome = call_with_retry(flaky, RetryPolicy(attempts=3, base_delay=0.0, jitter=0.0),
                              sleep=lambda _s: None)
    assert outcome.value == "ok"
    assert outcome.attempts == 3
    assert len(outcome.errors) == 2


def test_token_bucket_limits_and_refills():
    clock = MonoClock()
    bucket = TokenBucket(rate_per_s=1, capacity=2, clock=clock)
    assert bucket.try_acquire() is True
    assert bucket.try_acquire() is True
    assert bucket.try_acquire() is False
    clock.advance(1.0)
    assert bucket.try_acquire() is True
