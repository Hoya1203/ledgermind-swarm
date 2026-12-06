# Architecture notes

This document is the long-form companion to the README: what each boundary
promises, why the order of operations is what it is, and where the system is
designed to fail.

## 1. Trust model

```
           ┌──────────────┐        facts        ┌────────────────┐
documents →│ deterministic │ ──────────────────→ │ model (optional)│
           │    engine     │ ←──── proposal ──── │  JSON only      │
           └──────┬───────┘                      └────────────────┘
                  │ validated decision                    │ rejected
                  ▼                                       ▼
            disposition  ──►  settlement          divergence logged
```

Three rules define the boundary:

1. **The engine computes first.** Every stage produces a complete deterministic
   result before any provider is called. If no provider exists, nothing changes.
2. **A proposal is data, not an instruction.** It is validated against the stage
   schema *and* against the deterministic result. One violation rejects all of it.
3. **Hard findings are unrelaxable.** Sanctions matches and confirmed duplicates
   are marked `hard=True` at the point of creation; the validator refuses any
   payload that lowers their severity or proposes release.

## 2. Contracts

Every agent boundary is a pydantic model, and every intermediate object is
JSON-serialisable. The important ones:

| Model | Produced by | Consumed by | Invariants |
|---|---|---|---|
| `RawDocument` | API / scenario | parser | `doc_id` unique within a run |
| `NormalizedTxn` | parser | every later stage | `amount_base_minor = round(minor × rate)`, `confidence ∈ [0,1]`, `issues` enumerates every penalty applied |
| `Finding` | rules | guard join, treasury, UI | `severity` ordered, `hard` only for sanctions/duplicates, `evidence` re-derives the trigger |
| `Decision` | treasury | execution, UI | `approvals_required` matches `policy_refs`; `disposition` is the strictest applicable |
| `Settlement` | execution | audit, UI | `attempts ≥ 1`; a repeated idempotency key never produces a second debit |
| `AuditRecord` | audit | verification | `hash = sha256(seq·ts·run_id·type·actor·payload_hash·prev_hash)` |

## 3. Disposition ladder

`TreasuryAgent.decide` is a total function evaluated top to bottom:

| Order | Condition | Disposition | Approvals | Next action |
|---|---|---|---|---|
| 1 | inflow | approve | — | reconcile receipt |
| 2 | hard critical finding | **block** | 0 | compliance review |
| 3 | any finding ≥ high | escalate | 1 | human approval |
| 4 | amount > dual-control limit | escalate | 2 | dual approval |
| 5 | amount > straight-through limit | escalate | 1 | human approval |
| 6 | parser confidence < 0.55 | hold | 0 | request documents |
| 7 | any medium finding | hold | 0 | manual clearance |
| 8 | otherwise | approve | — | release |

Because the ladder is ordered, "stricter wins" needs no separate reconciliation.
`Disposition.strictest()` exists for batch-level aggregation and is tested
against this table.

## 4. Failure taxonomy

| Failure | Detected by | System response | What the operator sees |
|---|---|---|---|
| malformed document | parser exception boundary | document quarantined, batch continues | `document.quarantined` event |
| low-confidence extraction | confidence < 0.35 | document quarantined | same, with the score |
| ambiguous extraction | confidence < 0.55 | transaction created, never releasable | `DOC-001` finding + hold |
| one rule crashes | DAG optional node | guard stage `degraded`, other rules stand | `rule.failed` event, run `partial` |
| parser crashes | stage boundary | empty batch, `partial` run | `agent.fallback` event |
| treasurer crashes | stage boundary | every item held (fail-closed) | `FAIL-CLOSED` policy ref |
| settlement rail timeout | bank adapter | one retry (idempotent), then `failed` | `settlement.retry` + failed settlement |
| webhook unreachable | dispatcher | 3 attempts, exponential backoff | delivery record with each attempt |
| provider 429/5xx | router | backoff + jitter, bounded attempts | `llm.error` per attempt |
| provider circuit open | breaker | skip provider | `llm.circuit_open` |
| invalid model JSON | router | one retry then fallback | `llm.fallback` |
| model violates policy | guardrails | whole payload rejected | `llm.guardrail_rejected` + divergence |
| audit chain tampered | verifier | run flagged, chain shows first broken seq | `verification.valid = false` |

## 5. Determinism guarantees

- **Identifiers** are `sha256` of the inputs that define the object, truncated to
  10 hex characters. Reprocessing the same document yields the same `txn_id`,
  which is what makes idempotent settlement possible.
- **Ordering**: rule results are stored by rule name and rejoined in graph order,
  so thread scheduling cannot change a decision. Findings sort by severity, rule
  id, then transaction id.
- **Money**: integer minor units everywhere; conversion multiplies by a `Decimal`
  rate and rounds half-up exactly once, at the boundary.
- **Time**: `Clock` is injected. Tests use a fixed clock; the audit record's
  timestamp is read once and reused for both the hash input and the record.
- **Replay**: `scripts/check_web_parity.py` asserts the browser mirror produces
  identical ids and dispositions for all three scenarios.

## 6. Audit chain format

```json
{
  "seq": 12,
  "ts": "2026-12-06T06:12:41.512Z",
  "run_id": "run_9sjqmqzqbj7an",
  "event_type": "decision.recorded",
  "actor": "treasury-agent",
  "payload": {"txn_id": "txn_…", "disposition": "block", "policy_refs": ["GUARD-HARD-BLOCK"]},
  "payload_hash": "b7c1…",
  "prev_hash": "92af…",
  "hash": "04d8…",
  "hmac": "e1c9…"
}
```

Verification recomputes `payload_hash`, `hash` and `hmac` for every record and
checks the `prev_hash` link. A Merkle root over all `hash` values is the export
unit for external WORM storage.

## 7. Extension points

- **New rule**: a pure function `RuleContext → list[Finding]` registered in
  `RULES`; it becomes a DAG node automatically, runs in parallel, and inherits
  degradation semantics.
- **New rail**: implement `submit(instruction)` with idempotency semantics and
  pass it to the engine; the settlement node is rail-agnostic.
- **New provider**: implement `generate(stage, facts, timeout_ms) → LLMResponse`;
  the router handles limits, retries, validation and fallback.
- **Policy change**: edit `Policy` (data) or pass `policy_overrides` per run; the
  digest changes and every record carries the new value.

## 8. Non-goals

- The settlement bank is a simulator: no real rails, no PCI scope.
- The audit chain is tamper-*evident*, not tamper-*proof*; it needs external
  anchoring (WORM bucket, notary) to be trustworthy against an operator with
  write access to the storage.
- The model is not used for extraction in the default path. Extraction is
  deterministic on purpose; a model that mis-reads an invoice number creates
  duplicate payments that look legitimate.
