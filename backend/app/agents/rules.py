"""Deterministic guard rules.

Design constraints that make this more than an LLM wrapper:

* Every rule is a pure function of (transaction, history, policy). No sampling,
  no temperature, no silent fallback to "looks fine".
* Rules produce *evidence*, not prose: each finding carries the exact numbers
  that triggered it so a human reviewer can re-derive the outcome.
* Findings are tagged ``hard`` when they encode a non-negotiable prohibition
  (sanctions, confirmed duplicate). Hard findings can never be relaxed by any
  model output, by construction (see ``llm/guardrails.py``).
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date
from difflib import SequenceMatcher

from app.agents.parsing import normalize_counterparty
from app.core.ids import stable_id
from app.core.money import format_money
from app.domain.models import Currency, Direction, Finding, NormalizedTxn, Severity
from app.domain.policy import Policy


@dataclass
class RuleContext:
    policy: Policy
    transactions: list[NormalizedTxn]
    history: list[NormalizedTxn]
    balances_minor: dict[str, int]
    today: date
    cleared_near_misses: list[dict] = field(default_factory=list)


def _finding(
    rule_id: str,
    severity: Severity,
    title: str,
    detail: str,
    *,
    txn: NormalizedTxn | None = None,
    counterparty_key: str | None = None,
    evidence: dict | None = None,
    hard: bool = False,
) -> Finding:
    return Finding(
        finding_id=stable_id("fnd", rule_id, txn.txn_id if txn else counterparty_key, detail),
        rule_id=rule_id,
        severity=severity,
        txn_id=txn.txn_id if txn else None,
        counterparty_key=counterparty_key or (txn.counterparty_key if txn else None),
        title=title,
        detail=detail,
        evidence=evidence or {},
        hard=hard,
    )


# ---------------------------------------------------------------- duplicates
def rule_duplicate_reference(ctx: RuleContext) -> list[Finding]:
    out: list[Finding] = []
    seen: dict[tuple[str, str], NormalizedTxn] = {}
    for past in ctx.history:
        seen[(past.counterparty_key, past.reference.upper())] = past
    for txn in ctx.transactions:
        key = (txn.counterparty_key, txn.reference.upper())
        prior = seen.get(key)
        if prior and prior.txn_id != txn.txn_id:
            out.append(
                _finding(
                    "DUP-001",
                    Severity.CRITICAL,
                    "Duplicate invoice reference",
                    f"Invoice {txn.reference} from {txn.counterparty_raw} was already settled "
                    f"on {prior.occurred_on.isoformat()} for {format_money(prior.amount_minor, prior.currency)}.",
                    txn=txn,
                    evidence={
                        "reference": txn.reference,
                        "prior_txn_id": prior.txn_id,
                        "prior_settled_on": prior.occurred_on.isoformat(),
                        "prior_amount": format_money(prior.amount_minor, prior.currency),
                    },
                    hard=True,
                )
            )
        seen[key] = txn
    return out


def rule_near_duplicate(ctx: RuleContext) -> list[Finding]:
    out: list[Finding] = []
    window = ctx.policy.duplicate_window_days
    for txn in ctx.transactions:
        for past in ctx.history:
            if past.counterparty_key != txn.counterparty_key:
                continue
            if past.reference.upper() == txn.reference.upper():
                continue
            if (past.amount_minor, past.currency) != (txn.amount_minor, txn.currency):
                continue
            delta = abs((txn.occurred_on - past.occurred_on).days)
            if delta <= window:
                out.append(
                    _finding(
                        "DUP-002",
                        Severity.HIGH,
                        "Same amount, same counterparty, inside duplicate window",
                        f"{format_money(txn.amount_minor, txn.currency)} to "
                        f"{txn.counterparty_raw} repeats a payment from "
                        f"{past.occurred_on.isoformat()} ({delta}d apart) under a different "
                        f"reference ({txn.reference} vs {past.reference}).",
                        txn=txn,
                        evidence={
                            "window_days": window,
                            "days_apart": delta,
                            "prior_reference": past.reference,
                        },
                    )
                )
                break
    return out


# ------------------------------------------------------------------ anomaly
def rule_amount_outlier(ctx: RuleContext) -> list[Finding]:
    out: list[Finding] = []
    for txn in ctx.transactions:
        if txn.direction == Direction.INFLOW:
            continue
        history_amounts = [
            h.amount_base_minor
            for h in ctx.history
            if h.counterparty_key == txn.counterparty_key
            and h.currency == txn.currency
            and h.direction == Direction.OUTFLOW
        ]
        limit = ctx.policy.counterparty_limit(txn.counterparty_key)
        if len(history_amounts) >= 3:
            median = statistics.median(history_amounts)
            deviations = [abs(a - median) for a in history_amounts]
            mad = statistics.median(deviations) or 1.0
            z = 0.6745 * (txn.amount_base_minor - median) / mad
            if abs(z) > ctx.policy.outlier_mad_multiplier:
                out.append(
                    _finding(
                        "ANM-001",
                        Severity.MEDIUM if z < 8 else Severity.HIGH,
                        "Amount deviates from counterparty baseline",
                        f"{format_money(txn.amount_minor, txn.currency)} is a robust z-score of "
                        f"{z:.1f} against the {txn.counterparty_raw} baseline "
                        f"(median {median:,.0f} KRW, MAD {mad:,.0f}); policy threshold is "
                        f"{ctx.policy.outlier_mad_multiplier}.",
                        txn=txn,
                        evidence={
                            "robust_z": round(z, 2),
                            "median_base_minor": int(median),
                            "mad_base_minor": int(mad),
                            "samples": len(history_amounts),
                        },
                    )
                )
        if txn.amount_base_minor > limit:
            out.append(
                _finding(
                    "LMT-001",
                    Severity.HIGH,
                    "Single payment above counterparty limit",
                    f"{format_money(txn.amount_minor, txn.currency)} "
                    f"({txn.amount_base_minor:,} KRW) exceeds the "
                    f"{limit:,} KRW limit for {txn.counterparty_raw}.",
                    txn=txn,
                    evidence={"limit_base_minor": limit, "amount_base_minor": txn.amount_base_minor},
                )
            )
    return out


def rule_counterparty_limit(ctx: RuleContext) -> list[Finding]:
    out: list[Finding] = []
    totals: dict[str, int] = {}
    for past in ctx.history:
        if past.direction == Direction.OUTFLOW:
            totals[past.counterparty_key] = totals.get(past.counterparty_key, 0) + past.amount_base_minor
    batch_totals: dict[str, int] = {}
    for txn in ctx.transactions:
        if txn.direction == Direction.OUTFLOW:
            batch_totals[txn.counterparty_key] = (
                batch_totals.get(txn.counterparty_key, 0) + txn.amount_base_minor
            )
    for key, batch_total in batch_totals.items():
        cumulative = totals.get(key, 0) + batch_total
        limit = ctx.policy.counterparty_limit(key)
        if cumulative > limit and len([t for t in ctx.transactions if t.counterparty_key == key]) > 1:
            out.append(
                _finding(
                    "LMT-002",
                    Severity.HIGH,
                    "Cumulative exposure above counterparty limit",
                    f"Rolling 45-day exposure to {key} reaches {cumulative:,} KRW "
                    f"(history {totals.get(key, 0):,} + batch {batch_total:,}) against a "
                    f"{limit:,} KRW limit.",
                    counterparty_key=key,
                    evidence={
                        "cumulative_base_minor": cumulative,
                        "history_base_minor": totals.get(key, 0),
                        "batch_base_minor": batch_total,
                        "limit_base_minor": limit,
                    },
                )
            )
    return out


# ---------------------------------------------------------------- sanctions
def _name_score(a: str, b: str) -> float:
    a_norm = normalize_counterparty(a)
    b_norm = normalize_counterparty(b)
    if a_norm == b_norm:
        return 1.0
    ratio = SequenceMatcher(None, a_norm, b_norm).ratio()
    ta, tb = set(a_norm.split()), set(b_norm.split())
    jaccard = len(ta & tb) / len(ta | tb) if ta and tb else 0.0
    return round(max(ratio, jaccard), 3)


def screen_sanctions(txn: NormalizedTxn, policy: Policy) -> tuple[str, dict]:
    best_score = 0.0
    best_entry = None
    for entry in policy.sanctions:
        if txn.counterparty_entity_id and txn.counterparty_entity_id == entry.entity_id:
            return "match", {"entity_id": entry.entity_id, "regime": entry.regime, "score": 1.0,
                             "matched_name": entry.name, "basis": "entity_id"}
        for name in [entry.name, *entry.aliases]:
            score = _name_score(txn.counterparty_raw, name)
            if score > best_score:
                best_score, best_entry = score, (entry, name)
    if best_entry and best_score >= 0.88:
        entry, name = best_entry
        return "match", {"entity_id": entry.entity_id, "regime": entry.regime,
                         "score": best_score, "matched_name": name, "basis": "name_similarity"}
    if best_entry and best_score >= 0.78:
        entry, name = best_entry
        return "near_miss", {"entity_id": entry.entity_id, "regime": entry.regime,
                             "score": best_score, "matched_name": name}
    return "none", {"score": best_score}


def rule_sanctions(ctx: RuleContext) -> list[Finding]:
    out: list[Finding] = []
    for txn in ctx.transactions:
        status, detail = screen_sanctions(txn, ctx.policy)
        if status == "match":
            out.append(
                _finding(
                    "SANC-001",
                    Severity.CRITICAL,
                    "Sanctions / export-control match",
                    f"{txn.counterparty_raw} matches '{detail['matched_name']}' under "
                    f"{detail['regime']} (score {detail['score']:.2f}, basis {detail['basis']}).",
                    txn=txn,
                    evidence=detail,
                    hard=True,
                )
            )
        elif status == "near_miss":
            out.append(
                _finding(
                    "SANC-002",
                    Severity.MEDIUM,
                    "Sanctions near-miss requires manual clearance",
                    f"{txn.counterparty_raw} scores {detail['score']:.2f} against "
                    f"'{detail['matched_name']}' — below the block threshold (0.88) but inside "
                    f"the review band (0.78).",
                    txn=txn,
                    evidence=detail,
                )
            )
        elif txn.counterparty_entity_id:
            ctx.cleared_near_misses.append(
                {
                    "txn_id": txn.txn_id,
                    "counterparty": txn.counterparty_raw,
                    "best_score": detail["score"],
                    "verdict": "cleared",
                }
            )
    return out


# --------------------------------------------------------------- structuring
def rule_structuring(ctx: RuleContext) -> list[Finding]:
    out: list[Finding] = []
    limit = ctx.policy.auto_approve_limit_base_minor
    low = int(limit * ctx.policy.structuring_threshold_pct)
    groups: dict[str, list[NormalizedTxn]] = {}
    for txn in ctx.transactions:
        if txn.amount_base_minor >= low and txn.amount_base_minor < limit:
            groups.setdefault(txn.counterparty_key, []).append(txn)
    for key, items in groups.items():
        items.sort(key=lambda t: t.occurred_on)
        span = (items[-1].occurred_on - items[0].occurred_on).days if items else 0
        if len(items) >= ctx.policy.structuring_count and span <= ctx.policy.structuring_window_days:
            total = sum(t.amount_base_minor for t in items)
            for item in items:
                out.append(
                    _finding(
                        "STR-001",
                        Severity.HIGH,
                        "Possible structuring below the auto-approval limit",
                        f"{len(items)} payments to {key} in {span} days, each between "
                        f"{low:,} and {limit:,} KRW (total {total:,} KRW): the pattern stays just "
                        f"under straight-through-processing limits.",
                        counterparty_key=key,
                        txn=item,
                        evidence={
                            "count": len(items),
                            "span_days": span,
                            "total_base_minor": total,
                            "window_days": ctx.policy.structuring_window_days,
                            "txn_ids": [t.txn_id for t in items],
                        },
                    )
                )
    return out


# ------------------------------------------------------------- data quality
def rule_data_quality(ctx: RuleContext) -> list[Finding]:
    out: list[Finding] = []
    for txn in ctx.transactions:
        if "counterparty_missing" in txn.issues:
            out.append(
                _finding(
                    "DOC-003",
                    Severity.MEDIUM,
                    "Beneficiary not identified",
                    "No counterparty could be extracted; paying an unidentified beneficiary is not "
                    "permitted under the disbursement policy.",
                    txn=txn,
                    evidence={"raw_excerpt": txn.raw_excerpt[:120]},
                )
            )
        if txn.confidence < ctx.policy.min_parser_confidence:
            out.append(
                _finding(
                    "DOC-001",
                    Severity.MEDIUM,
                    "Extraction confidence below release threshold",
                    f"Parser confidence {txn.confidence:.2f} is under "
                    f"{ctx.policy.min_parser_confidence:.2f} ({', '.join(txn.issues) or 'no detail'}).",
                    txn=txn,
                    evidence={"confidence": txn.confidence, "issues": txn.issues},
                )
            )
        if "reference_missing" in txn.issues:
            out.append(
                _finding(
                    "DOC-002",
                    Severity.LOW,
                    "Invoice reference missing",
                    "No reference could be extracted; duplicate screening is degraded for this item.",
                    txn=txn,
                    evidence={"issues": txn.issues},
                )
            )
        if txn.counterparty_entity_id is None:
            out.append(
                _finding(
                    "KYC-001",
                    Severity.LOW,
                    "Counterparty not in KYC registry",
                    f"'{txn.counterparty_raw}' has no registered entity; bank details are unverified.",
                    txn=txn,
                    evidence={"counterparty_key": txn.counterparty_key},
                )
            )
    return out


def rule_settlement_calendar(ctx: RuleContext) -> list[Finding]:
    out: list[Finding] = []
    for txn in ctx.transactions:
        if txn.occurred_on.weekday() not in ctx.policy.settlement_weekdays:
            out.append(
                _finding(
                    "CAL-001",
                    Severity.INFO,
                    "Requested date is not a settlement day",
                    f"{txn.occurred_on.isoformat()} falls on a non-settlement weekday; the "
                    f"payment was re-dated to {txn.value_on.isoformat()}.",
                    txn=txn,
                    evidence={
                        "requested": txn.occurred_on.isoformat(),
                        "adjusted": txn.value_on.isoformat(),
                    },
                )
            )
    return out


def rule_round_amount(ctx: RuleContext) -> list[Finding]:
    out: list[Finding] = []
    for txn in ctx.transactions:
        major = txn.amount_base_minor
        if major >= 50_000_000 and major % 10_000_000 == 0:
            out.append(
                _finding(
                    "ANM-002",
                    Severity.LOW,
                    "Large round-number payment",
                    f"{major:,} KRW is an exact multiple of 10,000,000 KRW — a weak fraud signal "
                    f"kept as advisory only.",
                    txn=txn,
                    evidence={"amount_base_minor": major},
                )
            )
    return out


# ------------------------------------------------------------ FX exposure
def rule_fx_exposure(ctx: RuleContext) -> list[Finding]:
    out: list[Finding] = []
    total_cash = sum(ctx.balances_minor.values()) or 1
    exposure: dict[str, int] = {}
    for txn in ctx.transactions:
        if txn.direction != Direction.OUTFLOW:
            continue
        exposure[txn.currency.value] = exposure.get(txn.currency.value, 0) + txn.amount_base_minor
    for code, committed in exposure.items():
        if code == ctx.policy.base_currency.value:
            continue
        balance = ctx.balances_minor.get(code, 0)
        net = balance - committed
        if net < 0 and -net / total_cash * 100 > ctx.policy.fx_exposure_limit_pct:
            out.append(
                _finding(
                    "FX-001",
                    Severity.MEDIUM,
                    f"Open {code} position exceeds FX policy",
                    f"Committed {code} outflow of {committed:,} KRW against a "
                    f"{balance:,} KRW balance leaves a {-net:,} KRW shortfall "
                    f"({-net / total_cash * 100:.1f}% of cash vs "
                    f"{ctx.policy.fx_exposure_limit_pct}% limit). Hedge required before release.",
                    counterparty_key=None,
                    evidence={
                        "currency": code,
                        "balance_base_minor": balance,
                        "committed_base_minor": committed,
                        "shortfall_base_minor": -net,
                        "limit_pct": ctx.policy.fx_exposure_limit_pct,
                    },
                )
            )
    return out


RULES = [
    ("duplicates.reference", rule_duplicate_reference),
    ("duplicates.near", rule_near_duplicate),
    ("anomaly.outlier", rule_amount_outlier),
    ("limits.counterparty", rule_counterparty_limit),
    ("sanctions.screen", rule_sanctions),
    ("limits.structuring", rule_structuring),
    ("quality.parse", rule_data_quality),
    ("calendar.settlement", rule_settlement_calendar),
    ("anomaly.round", rule_round_amount),
    ("treasury.fx_exposure", rule_fx_exposure),
]


def evaluate_rule(name: str, ctx: RuleContext) -> tuple[str, list[Finding]]:
    fn = dict(RULES)[name]
    return name, fn(ctx)


__all__ = [
    "RULES",
    "RuleContext",
    "evaluate_rule",
    "rule_amount_outlier",
    "rule_counterparty_limit",
    "rule_data_quality",
    "rule_duplicate_reference",
    "rule_fx_exposure",
    "rule_near_duplicate",
    "rule_round_amount",
    "rule_sanctions",
    "rule_settlement_calendar",
    "rule_structuring",
    "screen_sanctions",
    "Currency",
]
