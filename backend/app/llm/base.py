"""Provider-independent LLM contract.

An LLM is *one optional source of advisory structure* in this system, never the
authority. Providers implement a single method and nothing else, which keeps
the swap surface tiny: deterministic heuristic ↔ OpenAI ↔ Anthropic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


class ProviderCallError(Exception):
    def __init__(self, message: str, *, retryable: bool = True, status: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status = status


class ProviderTimeout(ProviderCallError):
    def __init__(self, message: str = "provider timeout"):
        super().__init__(message, retryable=True)


@dataclass
class LLMResponse:
    payload: dict[str, Any]
    provider: str
    model: str
    latency_ms: int
    attempts: int = 1
    raw_text: str = ""
    usage: dict[str, int] = field(default_factory=dict)


@runtime_checkable
class LLMProvider(Protocol):
    name: str
    model: str

    def generate(self, stage: str, facts: dict[str, Any], *, timeout_ms: int) -> LLMResponse:
        ...


STAGE_SCHEMAS: dict[str, dict[str, Any]] = {
    "parser": {
        "narrative": "string (<=600 chars)",
        "quarantine_notes": "array of {doc_id: string, reason: string}",
    },
    "guard": {
        "risk_level": "one of low|medium|high|critical",
        "narrative": "string (<=800 chars)",
        "flags": "array of {txn_id: string, severity: one of info|low|medium|high|critical, reason: string}",
    },
    "treasury": {
        "narrative": "string (<=800 chars)",
        "hedge_currencies": "array of ISO currency codes",
        "defer": "array of txn_id strings recommended for deferral",
    },
    "audit": {
        "narrative": "string (<=600 chars)",
    },
}

STAGE_SYSTEM_PROMPTS: dict[str, str] = {
    "parser": (
        "You are the Parser & Normalizer agent in LedgerMind Swarm, a treasury "
        "operations system. You receive facts extracted deterministically from a batch of "
        "invoices and bank records. Return STRICT JSON only, matching the schema in the user "
        "message. Never invent document ids. Never state that a document was parsed if it "
        "was quarantined."
    ),
    "guard": (
        "You are the Compliance & Anomaly Guard agent. Deterministic rules have already "
        "produced findings with severities. Return STRICT JSON only. You may ONLY raise "
        "severity, never lower it, and you may never recommend releasing a transaction that "
        "carries a hard finding (sanctions or confirmed duplicate)."
    ),
    "treasury": (
        "You are the Treasury & FX Strategist agent. You receive computed liquidity, FX "
        "exposure and per-transaction dispositions. Return STRICT JSON only. You may only "
        "propose deferrals of transactions that were already approved, and hedges in "
        "currencies that the deterministic engine flagged. Never approve a held, escalated "
        "or blocked item."
    ),
    "audit": (
        "You are the Audit & Execution agent. You write a factual attestation narrative for "
        "a hash-chained audit record. Return STRICT JSON only. Do not claim any verification "
        "result that is not present in the facts."
    ),
}


__all__ = [
    "LLMProvider",
    "LLMResponse",
    "ProviderCallError",
    "ProviderTimeout",
    "STAGE_SCHEMAS",
    "STAGE_SYSTEM_PROMPTS",
]
