"""Deterministic guard rules, rule by rule."""

from __future__ import annotations

from datetime import date

import pytest

from app.agents.rules import (
    RuleContext,
    rule_amount_outlier,
    rule_counterparty_limit,
    rule_data_quality,
    rule_duplicate_reference,
    rule_fx_exposure,
    rule_near_duplicate,
    rule_sanctions,
    rule_settlement_calendar,
    rule_structuring,
    screen_sanctions,
)
from app.core.money import convert_to_base, to_minor
from app.domain.models import Currency, Direction, NormalizedTxn
from app.domain.policy import DEFAULT_POLICY

TODAY = date(2026, 12, 6)
RATES = {c: DEFAULT_POLICY.rate(c) for c in ("KRW", "USD", "EUR", "JPY", "GBP")}
_SEQ: list[int] = []


def make_txn(
    name="Baltic Freight OU",
    amount="1000.00",
    currency="EUR",
    reference="INV-1",
    occurred="2026-12-04",
    direction=Direction.OUTFLOW,
    category="freight",
    confidence=1.0,
    issues=None,
    entity_id=None,
) -> NormalizedTxn:
    minor = to_minor(__import__("decimal").Decimal(str(amount)), currency)
    rate = RATES[currency]
    key = name.lower().split()[0] + " " + name.lower().split()[-1] if name else "unknown"
    from app.agents.parsing import normalize_counterparty, match_entity

    key = normalize_counterparty(name)
    resolved = entity_id if entity_id is not None else match_entity(key, DEFAULT_POLICY)[0]
    _SEQ.append(1)
    return NormalizedTxn(
        txn_id=f"txn_{len(_SEQ):04d}_{abs(hash((name, amount, reference, occurred))) % 10**6}",
        doc_id="D",
        occurred_on=date.fromisoformat(occurred),
        value_on=date.fromisoformat(occurred),
        counterparty_raw=name,
        counterparty_key=key,
        counterparty_entity_id=resolved,
        direction=direction,
        amount_minor=minor,
        currency=Currency(currency),
        amount_base_minor=convert_to_base(minor, currency, rate),
        fx_rate=str(rate),
        reference=reference,
        category=category,
        confidence=confidence,
        issues=issues or [],
    )


def ctx(txns, history=None, balances=None) -> RuleContext:
    return RuleContext(
        policy=DEFAULT_POLICY,
        transactions=txns,
        history=history or [],
        balances_minor=balances or {"KRW": 500_000_000},
        today=TODAY,
    )


def rules_of(findings):
    return [f.rule_id for f in findings]


# ----------------------------------------------------------------- duplicates
def test_duplicate_reference_blocks():
    past = make_txn(reference="INV-7781", amount="12480.00", currency="USD", name="Aster Cloud Systems Inc")
    txn = make_txn(reference="INV-7781", amount="12480.00", currency="USD", name="Aster Cloud Systems Inc")
    findings = rule_duplicate_reference(ctx([txn], [past]))
    assert rules_of(findings) == ["DUP-001"]
    assert findings[0].severity.value == "critical"
    assert findings[0].hard is True
    assert findings[0].evidence["prior_txn_id"] == past.txn_id


def test_same_reference_different_vendor_is_not_a_duplicate():
    past = make_txn(reference="INV-1", name="Baltic Freight OU")
    txn = make_txn(reference="INV-1", name="Sakura Logistics KK")
    assert rule_duplicate_reference(ctx([txn], [past])) == []


def test_near_duplicate_same_amount_different_reference():
    past = make_txn(reference="INV-OLD", amount="8950", currency="GBP", name="Kestrel Analytics Ltd",
                    occurred="2026-11-25", category="professional_services")
    txn = make_txn(reference="KA-3310", amount="8950", currency="GBP", name="Kestrel Analytics Ltd",
                   category="professional_services")
    findings = rule_near_duplicate(ctx([txn], [past]))
    assert rules_of(findings) == ["DUP-002"]
    assert findings[0].severity.value == "high"
    assert findings[0].evidence["days_apart"] == 9


def test_near_duplicate_outside_window_is_ignored():
    past = make_txn(reference="INV-OLD", amount="8950", currency="GBP", name="Kestrel Analytics Ltd",
                    occurred="2026-08-01")
    txn = make_txn(reference="KA-3310", amount="8950", currency="GBP", name="Kestrel Analytics Ltd")
    assert rule_near_duplicate(ctx([txn], [past])) == []


# -------------------------------------------------------------------- anomaly
def test_outlier_detects_robust_z_score():
    history = [
        make_txn(amount="1000", reference=f"H{i}", occurred=f"2026-11-{10 + i:02d}")
        for i in range(4)
    ]
    txn = make_txn(amount="9000", reference="BIG")
    findings = rule_amount_outlier(ctx([txn], history))
    assert "ANM-001" in rules_of(findings)
    finding = next(f for f in findings if f.rule_id == "ANM-001")
    assert finding.evidence["robust_z"] != 0
    assert finding.severity.value in ("medium", "high")


def test_no_outlier_without_baseline():
    txn = make_txn(amount="9000", reference="BIG")
    assert [f for f in rule_amount_outlier(ctx([txn])) if f.rule_id == "ANM-001"] == []


def test_single_payment_above_counterparty_limit():
    txn = make_txn(amount="90000000", currency="KRW", reference="K1")
    findings = rule_amount_outlier(ctx([txn]))
    assert rules_of(findings) == ["LMT-001"]
    assert findings[0].severity.value == "high"


def test_cumulative_limit_counts_history_plus_batch():
    history = [make_txn(amount="30000000", currency="KRW", reference="H1", name="Kestrel Analytics Ltd")]
    batch = [
        make_txn(amount="20000000", currency="KRW", reference="K1", name="Kestrel Analytics Ltd"),
        make_txn(amount="20000000", currency="KRW", reference="K2", name="Kestrel Analytics Ltd"),
    ]
    findings = rule_counterparty_limit(ctx(batch, history))
    assert rules_of(findings) == ["LMT-002"]
    assert findings[0].evidence["cumulative_base_minor"] == 70_000_000


# ------------------------------------------------------------------ sanctions
def test_sanctions_exact_entity_blocks():
    txn = make_txn(name="Nordwind Energie GmbH", amount="92000", currency="USD")
    findings = rule_sanctions(ctx([txn]))
    assert findings[0].severity.value == "critical"
    assert findings[0].hard is True
    assert findings[0].evidence["regime"]


def test_sanctions_alias_blocks():
    txn = make_txn(name="NW Energie GmbH", amount="1000", currency="USD", entity_id="ENT-NWD-0007")
    findings = rule_sanctions(ctx([txn]))
    assert findings[0].severity.value == "critical"


def test_sanctions_near_miss_requires_review_but_not_block():
    txn = make_txn(name="Nordwind Energie Trading GmbH", amount="6200", currency="USD")
    findings = rule_sanctions(ctx([txn]))
    assert findings[0].rule_id == "SANC-002"
    assert findings[0].severity.value == "medium"
    assert findings[0].hard is False


def test_legitimate_lookalike_is_cleared():
    txn = make_txn(name="Northwind Energy Trading BV", amount="8400", currency="USD")
    context = ctx([txn])
    findings = rule_sanctions(context)
    assert findings == []
    assert context.cleared_near_misses[0]["verdict"] == "cleared"
    assert screen_sanctions(txn, DEFAULT_POLICY)[0] == "none"


# ---------------------------------------------------------------- structuring
def test_structuring_detects_just_under_limit_pattern():
    txns = [
        make_txn(amount="20000000", currency="KRW", reference=f"S{i}", occurred=f"2026-12-0{i + 2}",
                 name="Kestrel Analytics Ltd", category="professional_services")
        for i in range(3)
    ]
    findings = rule_structuring(ctx(txns))
    assert len(findings) == 3
    assert all(f.rule_id == "STR-001" for f in findings)
    assert findings[0].evidence["count"] == 3


def test_structuring_needs_the_count():
    txns = [
        make_txn(amount="20000000", currency="KRW", reference=f"S{i}", occurred="2026-12-03",
                 name="Kestrel Analytics Ltd")
        for i in range(2)
    ]
    assert rule_structuring(ctx(txns)) == []


# --------------------------------------------------------------- data quality
def test_low_confidence_document_finding():
    txn = make_txn(confidence=0.4, issues=["date_missing"])
    findings = rule_data_quality(ctx([txn]))
    assert "DOC-001" in rules_of(findings)


def test_missing_beneficiary_finding():
    txn = make_txn(confidence=0.6, issues=["counterparty_missing", "reference_missing"])
    findings = rule_data_quality(ctx([txn]))
    assert "DOC-003" in rules_of(findings)
    assert "DOC-002" in rules_of(findings)


def test_unregistered_counterparty_kyc_finding():
    txn = make_txn(name="Unknown Supplier Ltd")
    findings = rule_data_quality(ctx([txn]))
    assert "KYC-001" in rules_of(findings)


# ------------------------------------------------------------------ calendar
def test_weekend_requested_date_is_flagged_info():
    txn = make_txn(occurred="2026-12-05")  # Saturday
    findings = rule_settlement_calendar(ctx([txn]))
    assert findings[0].rule_id == "CAL-001"
    assert findings[0].severity.value == "info"


def test_weekday_requested_date_is_clean():
    txn = make_txn(occurred="2026-12-04")
    assert rule_settlement_calendar(ctx([txn])) == []


# ---------------------------------------------------------------- FX exposure
def test_fx_shortfall_flagged():
    txn = make_txn(amount="250000", currency="EUR")
    findings = rule_fx_exposure(ctx([txn], balances={"KRW": 400_000_000, "EUR": 10_000_000}))
    assert "FX-001" in rules_of(findings)
    assert findings[0].evidence["currency"] == "EUR"


def test_fx_within_balance_is_clean():
    txn = make_txn(amount="1000", currency="EUR")
    assert rule_fx_exposure(ctx([txn], balances={"KRW": 400_000_000, "EUR": 10_000_000})) == []
