"""LLM routing: rate limit → circuit breaker → bounded retries → guardrails.

Failure policy (all of it observable in the run's audit trail):

    provider 429 / 5xx / timeout  -> exponential backoff + jitter, bounded retries
    circuit open                  -> skip provider, go straight to fallback
    invalid JSON                  -> one bounded retry, then fallback
    guardrail violation           -> reject payload, log divergence, deterministic wins
    no provider configured        -> deterministic provider (offline mode)

The deterministic result is always computed *first*. The model is invited to
refine a decision that already exists, which is why nothing in this system
depends on a model being available.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from app.core.errors import CircuitOpen, RateLimited
from app.core.metrics import Metrics
from app.core.ratelimit import TokenBucket
from app.core.retry import CircuitBreaker, RetryPolicy
from app.domain.models import LLMSection
from app.domain.policy import Policy
from app.llm.base import LLMProvider, ProviderCallError
from app.llm.deterministic import DeterministicProvider
from app.llm.guardrails import VALIDATORS, GuardrailViolation


@dataclass
class RefinementResult:
    section: LLMSection
    payload: dict[str, Any] | None = None
    violations: list[str] = field(default_factory=list)


class LLMRouter:
    def __init__(
        self,
        providers: list[LLMProvider],
        policy: Policy,
        *,
        metrics: Metrics | None = None,
        limiter: TokenBucket | None = None,
        breaker: CircuitBreaker | None = None,
        retry: RetryPolicy | None = None,
        emit: Callable[[str, str, dict], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.providers = providers
        self.policy = policy
        self.metrics = metrics or Metrics()
        self.limiter = limiter or TokenBucket(rate_per_s=4.0, capacity=4)
        self.breaker = breaker or CircuitBreaker("llm")
        self.retry = retry or RetryPolicy(
            attempts=policy.llm_max_attempts, base_delay=0.05, max_delay=0.4, jitter=0.5
        )
        self.emit = emit or (lambda *a, **k: None)
        self.sleep = sleep

    def refine(self, stage: str, facts: dict[str, Any]) -> RefinementResult:
        # The deterministic baseline is always produced. It is the answer unless
        # a provider earns the right to replace it.
        baseline_provider = DeterministicProvider()
        baseline_payload = baseline_provider.generate(stage, facts).payload
        section = LLMSection(
            provider=baseline_provider.name,
            model=baseline_provider.model,
            attempted=False,
        )
        if not self.policy.llm_enabled:
            section.fallback_reason = "llm_disabled_by_policy"
            return RefinementResult(section=section, payload=baseline_payload)

        if not self.providers:
            section.fallback_reason = "no_live_provider_configured"
            return RefinementResult(section=section, payload=baseline_payload)

        section.attempted = True
        last_error: str | None = None
        for provider in self.providers:
            try:
                self.breaker.before_call()
            except CircuitOpen as exc:
                last_error = f"circuit_open:{provider.name}"
                self.emit("llm.circuit_open", str(exc), {"provider": provider.name, "stage": stage})
                continue
            try:
                self.limiter.acquire()
            except RateLimited as exc:
                last_error = f"local_rate_limited:{provider.name}"
                self.emit("llm.rate_limited", exc.message, {"provider": provider.name, "stage": stage})
                continue

            response = None
            for attempt in range(1, self.retry.attempts + 1):
                section.attempts += 1
                started = time.perf_counter()
                try:
                    response = provider.generate(
                        stage, facts, timeout_ms=self.policy.llm_timeout_ms
                    )
                    self.metrics.observe(
                        "llm_latency_ms", response.latency_ms, provider=provider.name
                    )
                    self.breaker.record_success()
                    break
                except ProviderCallError as exc:
                    self.breaker.record_failure()
                    last_error = f"{provider.name}:{exc}"
                    self.metrics.inc(
                        "llm_calls_total", 1, provider=provider.name, outcome="error"
                    )
                    self.emit(
                        "llm.error",
                        f"{provider.name} attempt {attempt} failed: {exc}",
                        {"provider": provider.name, "stage": stage, "attempt": attempt,
                         "retryable": exc.retryable},
                    )
                    if not exc.retryable or attempt == self.retry.attempts:
                        break
                    delay = self.retry.delay_for(attempt)
                    self.sleep(delay)
                    self.metrics.inc("llm_retries_total", 1, provider=provider.name)
                except Exception as exc:  # pragma: no cover - defensive
                    self.breaker.record_failure()
                    last_error = f"{provider.name}:unexpected:{exc}"
                    break
                finally:
                    section.latency_ms += int((time.perf_counter() - started) * 1000)

            if response is None:
                continue

            try:
                validated = VALIDATORS[stage](response.payload, facts)
            except GuardrailViolation as violation:
                section.violations.append(violation.message)
                section.divergence = {
                    "rejected_payload": response.payload,
                    "reason": violation.message,
                    "winner": "deterministic",
                }
                section.accepted = False
                section.provider = response.provider
                section.model = response.model
                section.fallback_reason = "guardrail_violation"
                self.metrics.inc("llm_guardrail_rejections_total", 1, stage=stage)
                self.emit(
                    "llm.guardrail_rejected",
                    f"Proposal rejected: {violation.message}",
                    {"stage": stage, "provider": response.provider},
                )
                return RefinementResult(
                    section=section, payload=baseline_payload, violations=section.violations
                )
            except KeyError:
                section.fallback_reason = f"unknown_stage:{stage}"
                return RefinementResult(section=section, payload=baseline_payload)

            section.accepted = True
            section.provider = response.provider
            section.model = response.model
            section.fallback_reason = None
            self.metrics.inc("llm_calls_total", 1, provider=response.provider, outcome="ok")
            return RefinementResult(section=section, payload=validated)

        section.accepted = False
        section.fallback_reason = last_error or "all_providers_failed"
        self.emit(
            "llm.fallback",
            f"Falling back to deterministic engine: {section.fallback_reason}",
            {"stage": stage},
        )
        return RefinementResult(section=section, payload=baseline_payload)

    def status(self) -> dict[str, Any]:
        return {
            "providers": [{"name": p.name, "model": p.model} for p in self.providers],
            "breaker": self.breaker.snapshot(),
            "limiter": self.limiter.snapshot(),
        }


__all__ = ["LLMRouter", "RefinementResult"]
