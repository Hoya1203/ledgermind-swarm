"""Treasury ladder precedence and funding/hedging arithmetic."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.agents.treasury_agent import TreasuryAgent, risk_score
from app.core.money import convert_to_base, to_minor
from app.domain.models import (
    Currency,
    Decision,
    Direction,
    Disposition,
    Finding,
    NormalizedTxn,
    Severity,
)
from app.domain.policy import DEFAULT_POLICY

TODAY = date(2026, 12, 6)


def txn(amount="1000000", currency="KRW", direction=Direction.OUTFLOW, confidence=1.0) -> NormalizedTxn:
    minor = to_minor(Decimal(str(amount)), currency)
    rate = DEFAULT_POLICY.rate(currency)
    return NormalizedTxn(
        txn_id=f"txn_{abs(hash((amount, currency, confidence))) % 10**8}",
        doc_id="D",
        occurred_on=TODAY,
        value_on=TODAY,
        counterparty_raw="Baltic Freight OU",
        counterparty_key="baltic freight",
        counterparty_entity_id="ENT-BAL-0041",
        direction=direction,
        amount_minor=minor,
        currency=Currency(currency),
        amount_base_minor=convert_to_base(minor, currency, rate),
        fx_rate=str(rate),
        reference="INV-1",
        category="freight",
        confidence=confidence,
    )


def finding(severity: Severity, hard: bool = False, txn_id: str | None = None) -> Finding:
    return Finding(
        finding_id=f"fnd_{severity.value}_{hard}_{txn_id}",
        rule_id="TEST-001",
        severity=severity,
        txn_id=txn_id,
        title=f"{severity.value} test finding",
        detail="test",
        hard=hard,
    )


@pytest.fixture
def agent():
    return TreasuryAgent(DEFAULT_POLICY)


def test_hard_critical_blocks(agent):
    t = txn("100000")
    decision = agent.decide(t, [finding(Severity.CRITICAL, hard=True, txn_id=t.txn_id)])
    assert decision.disposition is Disposition.BLOCK
    assert decision.approvals_required == 0
    assert decision.next_action == "compliance_review"


def test_critical_that_is_not_hard_still_escalates(agent):
    t = txn("100000")
    decision = agent.decide(t, [finding(Severity.CRITICAL, hard=False, txn_id=t.txn_id)])
    assert decision.disposition is Disposition.ESCALATE


def test_high_severity_escalates_before_amount_rules(agent):
    t = txn("10")
    decision = agent.decide(t, [finding(Severity.HIGH, txn_id=t.txn_id)])
    assert decision.disposition is Disposition.ESCALATE
    assert decision.policy_refs[0] == "ESCALATE-HIGH-SEVERITY"


def test_dual_control_above_150m(agent):
    t = txn("200000000")
    decision = agent.decide(t, [])
    assert decision.disposition is Disposition.ESCALATE
    assert decision.approvals_required == 2
    assert "LIM-002-DUAL-CONTROL" in decision.policy_refs


def test_single_approval_between_stp_and_dual(agent):
    t = txn("30000000")
    decision = agent.decide(t, [])
    assert decision.disposition is Disposition.ESCALATE
    assert decision.approvals_required == 1


def test_confidence_hold(agent):
    t = txn("1000000", confidence=0.4)
    decision = agent.decide(t, [])
    assert decision.disposition is Disposition.HOLD
    assert decision.next_action == "request_documents"


def test_medium_finding_holds(agent):
    t = txn("1000000")
    decision = agent.decide(t, [finding(Severity.MEDIUM, txn_id=t.txn_id)])
    assert decision.disposition is Disposition.HOLD
    assert decision.next_action == "manual_clearance"


def test_info_and_low_findings_do_not_stop_stp(agent):
    t = txn("1000000")
    decision = agent.decide(t, [finding(Severity.INFO, txn_id=t.txn_id), finding(Severity.LOW, txn_id=t.txn_id)])
    assert decision.disposition is Disposition.APPROVE


def test_inflow_is_approved_regardless_of_amount(agent):
    t = txn("900000000", direction=Direction.INFLOW)
    decision = agent.decide(t, [])
    assert decision.disposition is Disposition.APPROVE
    assert decision.next_action == "reconcile_receipt"


def test_strictest_disposition_helper():
    assert Disposition.strictest([Disposition.APPROVE, Disposition.HOLD]) is Disposition.HOLD
    assert Disposition.strictest([Disposition.HOLD, Disposition.BLOCK]) is Disposition.BLOCK
    assert Disposition.strictest([]) is Disposition.APPROVE


# --------------------------------------------------------------------- planning
def plan_for(agent, txns, decisions, balances, policy=None):
    return agent.plan(txns, [], decisions, balances, today=TODAY)


def test_plan_detects_funding_gap_and_sweeps(agent):
    t1 = txn("20000000")
    t2 = txn("20000000", currency="USD")
    decisions = [
        Decision(txn_id=t1.txn_id, disposition=Disposition.APPROVE, rationale="", confidence=1.0),
        Decision(txn_id=t2.txn_id, disposition=Disposition.ESCALATE, rationale="", confidence=1.0),
    ]
    plan = plan_for(agent, [t1, t2], decisions, {"KRW": 50_000_000, "USD": 10_000_000})
    assert plan["treasury"].projected_closing_base_minor < 0
    assert any("Convert 25%" in a for a in plan["treasury"].funding_actions)
    assert plan["treasury"].liquidity_ratio < 1


def test_plan_defers_low_priority_approved_payments(agent):
    t1 = txn("40000000", currency="KRW")
    t1.category = "general"
    decisions = [
        Decision(txn_id=t1.txn_id, disposition=Disposition.APPROVE, rationale="", confidence=1.0)
    ]
    plan = plan_for(agent, [t1], decisions, {"KRW": 40_000_000})
    assert plan["deferred"] == [t1.txn_id]
    assert any("Defer" in a for a in plan["treasury"].funding_actions)


def test_plan_proposes_fx_hedge_for_shortfall(agent):
    t = txn("250000", currency="EUR")
    decisions = [Decision(txn_id=t.txn_id, disposition=Disposition.ESCALATE, rationale="", confidence=1.0)]
    plan = plan_for(agent, [t], decisions, {"KRW": 400_000_000, "EUR": 9_000_000})
    hedges = plan["treasury"].hedges
    assert len(hedges) == 1
    assert hedges[0].currency is Currency.EUR
    assert Decimal(hedges[0].forward_rate) > Decimal(hedges[0].spot_rate)
    assert hedges[0].cost_base_minor > 0


def test_plan_no_hedge_when_balance_covers_commitment(agent):
    t = txn("1000", currency="EUR")
    decisions = [Decision(txn_id=t.txn_id, disposition=Disposition.APPROVE, rationale="", confidence=1.0)]
    plan = plan_for(agent, [t], decisions, {"KRW": 400_000_000, "EUR": 9_000_000})
    assert plan["treasury"].hedges == []


def test_plan_summary_counts(agent):
    t1 = txn("1000")
    t2 = txn("1000", currency="EUR")
    t3 = txn("1000", currency="USD")
    decisions = [
        Decision(txn_id=t1.txn_id, disposition=Disposition.APPROVE, rationale="", confidence=1.0),
        Decision(txn_id=t2.txn_id, disposition=Disposition.BLOCK, rationale="", confidence=1.0),
        Decision(txn_id=t3.txn_id, disposition=Disposition.HOLD, rationale="", confidence=1.0),
    ]
    plan = plan_for(agent, [t1, t2, t3], decisions, {"KRW": 900_000_000})
    summary = plan["summary"]
    assert summary.approve == 1
    assert summary.block == 1
    assert summary.hold == 1
    assert summary.transactions == 3


def test_risk_score_is_bounded_and_monotonic():
    none = risk_score([], 10)
    some = risk_score([finding(Severity.HIGH)], 10)
    many = risk_score([finding(Severity.CRITICAL)] * 5, 10)
    assert 0 <= none < some < many <= 100
