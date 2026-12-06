"""Deterministic offline provider.

This is the engine that makes the product work with zero API keys. It is not a
mock: it derives its output from the same facts the LLM would receive, using an
explicit, auditable template. It is slow-thinking in the good sense — the same
facts always produce the same sentence, which is what auditors want.
"""

from __future__ import annotations

import time
from typing import Any

from app.llm.base import LLMResponse


class DeterministicProvider:
    name = "deterministic"
    model = "ledgermind-heuristic-v1"

    def generate(self, stage: str, facts: dict[str, Any], *, timeout_ms: int = 4000) -> LLMResponse:
        started = time.perf_counter()
        payload = getattr(self, f"_{stage}")(facts)
        latency = int((time.perf_counter() - started) * 1000)
        return LLMResponse(
            payload=payload,
            provider=self.name,
            model=self.model,
            latency_ms=latency,
            attempts=1,
        )

    # ------------------------------------------------------------------ stages
    def _parser(self, facts: dict[str, Any]) -> dict[str, Any]:
        txns = facts.get("transactions", [])
        quarantined = facts.get("quarantined", [])
        formats = facts.get("formats", {})
        fmt = ", ".join(f"{k}×{v}" for k, v in sorted(formats.items())) or "none"
        low = [t for t in txns if t.get("confidence", 1) < 0.7]
        narrative = (
            f"Normalised {len(txns)} transactions from {fmt}. "
            f"{len(quarantined)} document(s) were quarantined rather than guessed at. "
        )
        if low:
            narrative += (
                f"{len(low)} item(s) carry confidence below 0.70 and stay out of straight-through "
                f"processing until documents are re-supplied."
            )
        else:
            narrative += "All extracted items cleared the 0.70 confidence line."
        return {
            "narrative": narrative,
            "quarantine_notes": [
                {"doc_id": q.get("doc_id", ""), "reason": q.get("reason", "")} for q in quarantined
            ],
        }

    def _guard(self, facts: dict[str, Any]) -> dict[str, Any]:
        counts = facts.get("counts", {})
        top = facts.get("top_findings", [])
        critical = counts.get("critical", 0)
        high = counts.get("high", 0)
        if critical:
            level = "critical"
        elif high:
            level = "high"
        elif counts.get("medium", 0):
            level = "medium"
        else:
            level = "low"
        parts = [f"{counts.get(k, 0)} {k}" for k in ("critical", "high", "medium", "low") if counts.get(k)]
        narrative = "Deterministic rule pass produced " + (", ".join(parts) or "no findings") + "."
        if top:
            narrative += " Highest-impact: " + "; ".join(
                f"{f['rule_id']} on {f.get('counterparty_key') or f.get('txn_id') or 'batch'}"
                for f in top[:3]
            ) + "."
        if critical:
            narrative += " Critical findings are hard blocks; no model output can release them."
        return {"risk_level": level, "narrative": narrative, "flags": []}

    def _treasury(self, facts: dict[str, Any]) -> dict[str, Any]:
        liquidity = facts.get("liquidity", {})
        hedges = [h.get("currency") for h in facts.get("hedges", [])]
        buffer_status = "below" if liquidity.get("projected_closing_base_minor", 0) < liquidity.get(
            "min_buffer_base_minor", 0
        ) else "above"
        narrative = (
            f"Projected 30-day closing cash is {liquidity.get('projected_closing_base_minor', 0):,} KRW, "
            f"{buffer_status} the {liquidity.get('min_buffer_base_minor', 0):,} KRW policy buffer "
            f"(liquidity ratio {liquidity.get('liquidity_ratio', 0):.2f})."
        )
        if hedges:
            narrative += f" Open positions outside policy: {', '.join(hedges)}."
        if facts.get("deferred"):
            narrative += f" Deferral of {len(facts['deferred'])} low-priority payment(s) recommended."
        return {"narrative": narrative, "hedge_currencies": hedges, "defer": facts.get("deferred", [])}

    def _audit(self, facts: dict[str, Any]) -> dict[str, Any]:
        return {
            "narrative": (
                f"Run {facts.get('run_id', '')} closed with {facts.get('records', 0)} chained "
                f"audit records, payload digest {facts.get('input_digest', '')[:24]}, "
                f"merkle root {facts.get('merkle_root', '')[:24]}, and "
                f"{facts.get('settlements', 0)} settlement instruction(s) executed under "
                f"idempotency control."
            )
        }


__all__ = ["DeterministicProvider"]
