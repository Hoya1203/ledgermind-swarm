"""Scenario-level invariants: the properties a treasury system must never break."""

from __future__ import annotations

import pytest

from app.domain.models import Disposition
from app.domain.scenarios import load_scenarios
from app.orchestrator.engine import RunRequest, SwarmEngine

SCENARIOS = [s.id for s in load_scenarios()]


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_every_scenario_completes_with_a_valid_chain(scenario_id):
    engine = SwarmEngine()
    snap = engine.snapshot(engine.run_sync(RunRequest(scenario_id=scenario_id)))
    assert snap.status.value == "completed"
    assert snap.audit is not None and snap.audit.valid
    assert snap.summary is not None
    assert snap.summary.transactions == len(snap.transactions)


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_no_blocked_item_is_ever_settled(scenario_id):
    engine = SwarmEngine()
    snap = engine.snapshot(engine.run_sync(RunRequest(scenario_id=scenario_id)))
    blocked = {d.txn_id for d in snap.decisions if d.disposition is Disposition.BLOCK}
    settled = {s.txn_id for s in snap.settlements if s.status == "settled"}
    assert blocked.isdisjoint(settled)


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_escalated_items_are_not_settled(scenario_id):
    engine = SwarmEngine()
    snap = engine.snapshot(engine.run_sync(RunRequest(scenario_id=scenario_id)))
    not_releasable = {
        d.txn_id for d in snap.decisions
        if d.disposition in (Disposition.ESCALATE, Disposition.HOLD, Disposition.BLOCK)
    }
    settled = {s.txn_id for s in snap.settlements if s.status == "settled"}
    assert not_releasable.isdisjoint(settled)


def test_sanctions_hits_are_blocked_in_every_scenario():
    engine = SwarmEngine()
    for scenario_id in SCENARIOS:
        snap = engine.snapshot(engine.run_sync(RunRequest(scenario_id=scenario_id)))
        sanctioned_txns = {
            f.txn_id for f in snap.findings if f.rule_id == "SANC-001" and f.hard
        }
        decisions = {d.txn_id: d.disposition for d in snap.decisions}
        assert all(decisions[t] is Disposition.BLOCK for t in sanctioned_txns)


def test_quarter_close_has_the_expected_mix():
    engine = SwarmEngine()
    snap = engine.snapshot(engine.run_sync(RunRequest(scenario_id="quarter-close")))
    assert snap.summary.approve == 4
    assert snap.summary.hold == 1
    assert snap.summary.escalate == 5
    assert snap.summary.block == 2
    assert snap.summary.findings_by_severity["critical"] == 2


def test_clean_run_stays_clean():
    engine = SwarmEngine()
    snap = engine.snapshot(engine.run_sync(RunRequest(scenario_id="clean-run")))
    assert snap.summary.block == 0
    assert snap.summary.escalate == 0
    assert snap.summary.approve == 3


def test_sanctions_stress_blocks_both_hits_and_clears_lookalike():
    engine = SwarmEngine()
    snap = engine.snapshot(engine.run_sync(RunRequest(scenario_id="sanctions-stress")))
    assert snap.summary.block == 2
    cleared = [t for t in snap.transactions if "northwind" in t.counterparty_key]
    assert cleared
    decision = next(d for d in snap.decisions if d.txn_id == cleared[0].txn_id)
    assert decision.disposition is Disposition.APPROVE
