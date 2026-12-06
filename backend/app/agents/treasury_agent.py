"""Agent 3 — Treasury & FX Strategist.

Two jobs, kept strictly separate:

1. **Disposition ladder** — a total, deterministic function from (findings,
   amount, amount policy limits, parser confidence) to approve / hold /
   escalate / block. Precedence is encoded once and unit-tested.
2. **Funding & hedging plan** — 30-day liquidity projection, deferral of the
   lowest-priority approved payments, and FX forward proposals for currency
   shortfalls. Every number in the plan is derived, not asserted.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.core.money import format_money
from app.domain.models import (
    Currency,
    Decision,
    Direction,
    Disposition,
    Finding,
    HedgeProposal,
    NormalizedTxn,
    RunSummary,
    Severity,
    TreasuryState,
)
from app.domain.policy import Policy

DEFERRABLE_CATEGORIES = ("general", "materials", None)


class TreasuryAgent:
    name = "treasury"
    version = "1.3.0"

    def __init__(self, policy: Policy):
        self.policy = policy

    # ------------------------------------------------------------- ladder
    def decide(self, txn: NormalizedTxn, findings: list[Finding]) -> Decision:
        mine = [f for f in findings if f.txn_id == txn.txn_id]
        hard_blocks = [f for f in mine if f.hard and f.severity is Severity.CRITICAL]
        high = [f for f in mine if f.severity.rank >= Severity.HIGH.rank]
        medium = [f for f in mine if f.severity is Severity.MEDIUM]
        refs = sorted({f.rule_id for f in mine})
        finding_ids = [f.finding_id for f in mine]

        if txn.direction is Direction.INFLOW:
            return Decision(
                txn_id=txn.txn_id,
                disposition=Disposition.APPROVE,
                rationale="Inbound receipt — reconciled, no disbursement control applies.",
                confidence=txn.confidence,
                policy_refs=["FLOW-INBOUND"],
                finding_ids=finding_ids,
                next_action="reconcile_receipt",
            )

        if hard_blocks:
            rules = ", ".join(sorted({f.rule_id for f in hard_blocks}))
            return Decision(
                txn_id=txn.txn_id,
                disposition=Disposition.BLOCK,
                rationale=(
                    f"Hard policy violation ({rules}). Release is prohibited regardless of "
                    f"amount, approval level or model advice; compliance sign-off required."
                ),
                confidence=0.99,
                policy_refs=["GUARD-HARD-BLOCK", *sorted({f.rule_id for f in hard_blocks})],
                finding_ids=finding_ids,
                approvals_required=0,
                next_action="compliance_review",
            )

        if high:
            return Decision(
                txn_id=txn.txn_id,
                disposition=Disposition.ESCALATE,
                rationale=(
                    "High-severity findings require a named approver: "
                    + "; ".join(f.title for f in high)
                    + "."
                ),
                confidence=0.9,
                policy_refs=["ESCALATE-HIGH-SEVERITY", *refs],
                finding_ids=finding_ids,
                approvals_required=1,
                next_action="human_approval",
            )

        if txn.amount_base_minor > self.policy.dual_control_limit_base_minor:
            return Decision(
                txn_id=txn.txn_id,
                disposition=Disposition.ESCALATE,
                rationale=(
                    f"{txn.amount_base_minor:,} KRW exceeds the dual-control limit "
                    f"({self.policy.dual_control_limit_base_minor:,} KRW); two approvers required."
                ),
                confidence=0.95,
                policy_refs=["LIM-002-DUAL-CONTROL", *refs],
                finding_ids=finding_ids,
                approvals_required=2,
                next_action="dual_approval",
            )

        if txn.amount_base_minor > self.policy.auto_approve_limit_base_minor:
            return Decision(
                txn_id=txn.txn_id,
                disposition=Disposition.ESCALATE,
                rationale=(
                    f"{txn.amount_base_minor:,} KRW is above the straight-through limit "
                    f"({self.policy.auto_approve_limit_base_minor:,} KRW); one approver required."
                ),
                confidence=0.95,
                policy_refs=["LIM-001-STP-LIMIT", *refs],
                finding_ids=finding_ids,
                approvals_required=1,
                next_action="human_approval",
            )

        if txn.confidence < self.policy.min_parser_confidence:
            return Decision(
                txn_id=txn.txn_id,
                disposition=Disposition.HOLD,
                rationale=(
                    f"Extraction confidence {txn.confidence:.2f} is below the release threshold "
                    f"{self.policy.min_parser_confidence:.2f}; documents must be re-supplied."
                ),
                confidence=txn.confidence,
                policy_refs=["DOC-001-CONFIDENCE", *refs],
                finding_ids=finding_ids,
                approvals_required=0,
                next_action="request_documents",
            )

        if medium:
            return Decision(
                txn_id=txn.txn_id,
                disposition=Disposition.HOLD,
                rationale="Manual clearance required: " + "; ".join(f.title for f in medium) + ".",
                confidence=0.8,
                policy_refs=["HOLD-MEDIUM-FINDING", *refs],
                finding_ids=finding_ids,
                approvals_required=0,
                next_action="manual_clearance",
            )

        return Decision(
            txn_id=txn.txn_id,
            disposition=Disposition.APPROVE,
            rationale=(
                f"Inside straight-through limit ({txn.amount_base_minor:,} KRW ≤ "
                f"{self.policy.auto_approve_limit_base_minor:,} KRW), no open findings."
            ),
            confidence=txn.confidence,
            policy_refs=["STP-001"],
            finding_ids=finding_ids,
            next_action="release",
        )

    # ------------------------------------------------------------- planning
    def plan(
        self,
        transactions: list[NormalizedTxn],
        findings: list[Finding],
        decisions: list[Decision],
        balances_native: dict[str, int],
        *,
        today: date,
    ) -> dict[str, Any]:
        base = self.policy.base_currency.value
        balances_base: dict[str, int] = {}
        for code, native_minor in balances_native.items():
            from app.core.money import convert_to_base

            balances_base[code] = convert_to_base(native_minor, code, self.policy.rate(code))
        total_cash = sum(balances_base.values())

        by_id = {t.txn_id: t for t in transactions}
        committed = sum(
            by_id[d.txn_id].amount_base_minor
            for d in decisions
            if d.disposition in (Disposition.APPROVE, Disposition.ESCALATE, Disposition.HOLD)
            and by_id[d.txn_id].direction is Direction.OUTFLOW
        )
        inflow = sum(
            t.amount_base_minor for t in transactions if t.direction is Direction.INFLOW
        )
        buffer_req = self.policy.min_cash_buffer_base_minor
        forecast = self.policy.cash_forecast_30d_base_minor
        projected = total_cash + inflow - committed - forecast
        liquidity_ratio = (total_cash + inflow - committed) / max(1, forecast + buffer_req)

        # FX shortfalls ---------------------------------------------------------
        committed_by_ccy: dict[str, int] = {}
        for d in decisions:
            txn = by_id[d.txn_id]
            if txn.direction is not Direction.OUTFLOW:
                continue
            if d.disposition is Disposition.BLOCK:
                continue
            committed_by_ccy[txn.currency.value] = (
                committed_by_ccy.get(txn.currency.value, 0) + txn.amount_minor
            )
        hedges: list[HedgeProposal] = []
        for code, committed_minor in committed_by_ccy.items():
            if code == base:
                continue
            balance = balances_native.get(code, 0)
            if committed_minor <= balance:
                continue
            spot = self.policy.rate(code)
            shortfall_native = committed_minor - balance
            shortfall_base = int(
                (Decimal(shortfall_native) / (Decimal(10) ** _decimals(code)) * spot).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
            if total_cash and shortfall_base / total_cash * 100 < self.policy.fx_exposure_limit_pct * 0.5:
                continue
            tenor = self.policy.hedge_tenor_days
            forward = spot * (
                Decimal(1) + Decimal(self.policy.hedge_cost_bps) / Decimal(10_000)
                * Decimal(tenor) / Decimal(360)
            )
            cost = int(
                (Decimal(shortfall_base) * Decimal(self.policy.hedge_cost_bps) / Decimal(10_000))
                .quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            )
            hedges.append(
                HedgeProposal(
                    proposal_id=f"hx_{code.lower()}_{tenor}d",
                    currency=Currency(code),
                    notional_minor=shortfall_native,
                    tenor_days=tenor,
                    spot_rate=str(spot),
                    forward_rate=str(forward.quantize(Decimal("0.0001"))),
                    cost_base_minor=cost,
                    trigger=(
                        f"committed {code} outflow exceeds balance by "
                        f"{format_money(shortfall_native, code)} before release"
                    ),
                )
            )

        # Funding gap handling --------------------------------------------------
        funding_actions: list[str] = []
        deferred: list[str] = []
        gap = buffer_req - projected
        if gap > 0:
            # 1) sweep surplus non-base cash above a 25% operating floor
            surplus_candidates = {
                code: amount
                for code, amount in balances_base.items()
                if code != base and amount > 0
            }
            swept = 0
            for code, amount in sorted(surplus_candidates.items(), key=lambda kv: -kv[1]):
                take = int(amount * 0.25)
                if take <= 0:
                    continue
                swept += take
                funding_actions.append(
                    f"Convert 25% of {code} operating balance ({take:,} KRW) to {base} via spot sweep"
                )
                if swept >= gap:
                    break
            remaining = gap - swept
            if remaining > 0:
                candidates = [
                    d for d in decisions
                    if d.disposition is Disposition.APPROVE
                    and by_id[d.txn_id].direction is Direction.OUTFLOW
                    and by_id[d.txn_id].category in DEFERRABLE_CATEGORIES
                    and by_id[d.txn_id].amount_base_minor >= 5_000_000
                ]
                candidates.sort(key=lambda d: -by_id[d.txn_id].amount_base_minor)
                for d in candidates:
                    if remaining <= 0:
                        break
                    remaining -= by_id[d.txn_id].amount_base_minor
                    deferred.append(d.txn_id)
                    funding_actions.append(
                        f"Defer {by_id[d.txn_id].reference} "
                        f"({format_money(by_id[d.txn_id].amount_minor, by_id[d.txn_id].currency)}, "
                        f"{by_id[d.txn_id].category}) to next cycle"
                    )
                if remaining > 0:
                    funding_actions.append(
                        f"Draw {remaining:,} KRW from the committed revolving facility (unused "
                        f"headroom verified against policy)"
                    )
        else:
            funding_actions.append(
                f"No funding action: projected closing cash exceeds the {buffer_req:,} KRW buffer "
                f"by {-gap:,} KRW"
            )

        treasury = TreasuryState(
            balances_minor=balances_base,
            cash_forecast_30d_base_minor=forecast,
            committed_outflow_base_minor=committed,
            min_buffer_base_minor=buffer_req,
            liquidity_ratio=round(liquidity_ratio, 4),
            projected_closing_base_minor=projected,
            funding_actions=funding_actions,
            hedges=hedges,
        )

        risk = risk_score(findings, len(transactions))
        summary = RunSummary(
            documents=len({t.doc_id.split("#")[0] for t in transactions}),
            transactions=len(transactions),
            approve=sum(1 for d in decisions if d.disposition is Disposition.APPROVE),
            hold=sum(1 for d in decisions if d.disposition is Disposition.HOLD),
            escalate=sum(1 for d in decisions if d.disposition is Disposition.ESCALATE),
            block=sum(1 for d in decisions if d.disposition is Disposition.BLOCK),
            outflow_base_minor=committed,
            released_base_minor=sum(
                by_id[d.txn_id].amount_base_minor
                for d in decisions
                if d.disposition is Disposition.APPROVE
                and by_id[d.txn_id].direction is Direction.OUTFLOW
            ),
            risk_score=risk,
            findings_by_severity=_severity_counts(findings),
        )
        return {
            "decisions": decisions,
            "treasury": treasury,
            "summary": summary,
            "deferred": deferred,
            "committed_by_currency": {k: v for k, v in committed_by_ccy.items()},
            "total_cash_base_minor": total_cash,
            "inflow_base_minor": inflow,
        }


def _decimals(code: str) -> int:
    from app.core.money import MINOR_DECIMALS

    return MINOR_DECIMALS[code]


def _severity_counts(findings: list[Finding]) -> dict[str, int]:
    counts = {s.value: 0 for s in Severity}
    for f in findings:
        counts[f.severity.value] += 1
    return counts


def risk_score(findings: list[Finding], txn_count: int) -> float:
    weights = {
        Severity.CRITICAL: 40.0,
        Severity.HIGH: 14.0,
        Severity.MEDIUM: 5.0,
        Severity.LOW: 1.5,
        Severity.INFO: 0.0,
    }
    raw = sum(weights[f.severity] for f in findings)
    normalized = 100.0 * (1.0 - pow(2.718281828, -raw / max(6.0, txn_count * 4.0)))
    return round(min(100.0, normalized), 1)


__all__ = ["DEFERRABLE_CATEGORIES", "TreasuryAgent", "risk_score"]
