"""End-to-end orchestration: states, faults, determinism, audit closure."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.core.errors import InvalidTransition
from app.domain.models import Disposition, RunStatus
from app.domain.scenarios import load_scenarios
from app.orchestrator.engine import RunRequest, SwarmEngine
from app.orchestrator.state import RunStateMachine
from app.execution.adapters import SandboxBank


def test_full_run_completes_with_all_stages():
    engine = SwarmEngine()
    run_id = engine.run_sync(RunRequest(scenario_id="quarter-close"))
    snap = engine.snapshot(run_id)
    assert snap.status is RunStatus.COMPLETED
    assert all(stage.status in ("ok", "skipped") for stage in snap.stages)
    assert snap.summary is not None
    assert snap.audit is not None and snap.audit.valid


def test_agent_reports_cover_four_agents_plus_preflight():
    engine = SwarmEngine()
    run_id = engine.run_sync(RunRequest(scenario_id="quarter-close"))
    snap = engine.snapshot(run_id)
    agents = [r.agent for r in snap.agents]
    assert agents.count("parser") == 1
    assert agents.count("guard") == 1
    assert agents.count("treasury") == 1
    assert agents.count("audit") == 1
    assert agents.count("execution") == 2  # settle + webhook


def test_parser_fault_yields_partial_run_without_guessing():
    engine = SwarmEngine(faults={"parser"})
    run_id = engine.run_sync(RunRequest(scenario_id="quarter-close"))
    snap = engine.snapshot(run_id)
    assert snap.status is RunStatus.PARTIAL
    assert snap.transactions == []
    assert "parsing" in (snap.failure_reason or "")


def test_treasury_fault_fails_closed_to_hold():
    engine = SwarmEngine(faults={"treasury"})
    run_id = engine.run_sync(RunRequest(scenario_id="quarter-close"))
    snap = engine.snapshot(run_id)
    assert snap.status is RunStatus.PARTIAL
    assert snap.decisions
    assert all(d.disposition is Disposition.HOLD for d in snap.decisions)
    assert snap.settlements == []


def test_single_rule_fault_degrades_guard_but_keeps_running():
    engine = SwarmEngine(faults={"rule:sanctions.screen"})
    run_id = engine.run_sync(RunRequest(scenario_id="quarter-close"))
    snap = engine.snapshot(run_id)
    assert snap.status is RunStatus.PARTIAL
    assert any(r.agent == "guard" and r.status == "degraded" for r in snap.agents)
    assert not any(f.rule_id == "SANC-001" for f in snap.findings)


def test_same_batch_produces_identical_decisions():
    a, b = SwarmEngine(), SwarmEngine()
    first = a.snapshot(a.run_sync(RunRequest(scenario_id="quarter-close")))
    second = b.snapshot(b.run_sync(RunRequest(scenario_id="quarter-close")))
    left = [(d.txn_id, d.disposition.value, d.approvals_required) for d in first.decisions]
    right = [(d.txn_id, d.disposition.value, d.approvals_required) for d in second.decisions]
    assert left == right
    assert [f.finding_id for f in first.findings] == [f.finding_id for f in second.findings]


def test_settlements_are_idempotent_across_runs():
    bank = SandboxBank()
    engine = SwarmEngine(bank=bank)
    engine.run_sync(RunRequest(scenario_id="clean-run"))
    first = len(bank.settlements)
    engine.run_sync(RunRequest(scenario_id="clean-run"))
    assert len(bank.settlements) == first  # no double spend
    assert any(rec["event"] == "duplicate_suppressed" for rec in bank.log)


def test_async_submission_can_be_polled():
    engine = SwarmEngine()
    run_id = engine.submit(RunRequest(scenario_id="clean-run"))
    assert run_id.startswith("run_")
    snapshot = engine.wait(run_id, timeout=10)
    assert snapshot.status in (RunStatus.COMPLETED, RunStatus.PARTIAL)


def test_events_stream_in_order():
    engine = SwarmEngine()
    run_id = engine.run_sync(RunRequest(scenario_id="clean-run"))
    record = engine.store.get(run_id)
    assert [e.seq for e in record.events] == list(range(1, len(record.events) + 1))
    assert record.events[0].type == "run.queued"
    assert record.events[-1].type == "run.finished"


def test_audit_chain_closes_with_attestation_and_verification():
    engine = SwarmEngine()
    run_id = engine.run_sync(RunRequest(scenario_id="clean-run"))
    record = engine.store.get(run_id)
    types = [r.event_type for r in record.audit.records]
    assert types[0] == "run.created"
    assert "run.attestation" in types
    assert types[-1] == "run.closed"
    assert record.audit.verify().valid is True
    decision_records = [r for r in record.audit.records if r.event_type == "decision.recorded"]
    assert len(decision_records) == len(engine.snapshot(run_id).decisions)


def test_inline_documents_run():
    from app.domain.models import RawDocument

    engine = SwarmEngine()
    run_id = engine.run_sync(
        RunRequest(
            documents=[
                RawDocument(
                    doc_id="X1",
                    body='{"vendor":"Baltic Freight OU","invoice_no":"INV-9","amount":"1000",'
                    '"currency":"EUR","date":"2026-12-04","description":"freight"}',
                )
            ],
            balances={"KRW": 900_000_000, "EUR": 9_000_000},
        )
    )
    snap = engine.snapshot(run_id)
    assert snap.status is RunStatus.COMPLETED
    assert len(snap.transactions) == 1


def test_unknown_scenario_raises():
    engine = SwarmEngine()
    with pytest.raises(KeyError):
        engine.run_sync(RunRequest(scenario_id="does-not-exist"))


def test_policy_override_is_applied_and_audited():
    engine = SwarmEngine()
    run_id = engine.run_sync(
        RunRequest(scenario_id="clean-run", policy_overrides={"auto_approve_limit_base_minor": 1})
    )
    snap = engine.snapshot(run_id)
    assert snap.status is RunStatus.COMPLETED
    assert all(d.disposition is Disposition.ESCALATE for d in snap.decisions)


def test_bad_override_key_rejected():
    engine = SwarmEngine()
    with pytest.raises(ValueError):
        engine.run_sync(RunRequest(scenario_id="clean-run", policy_overrides={"nonsense": 1}))


# ------------------------------------------------------------------ state machine
def test_state_machine_happy_path():
    machine = RunStateMachine()
    now = datetime(2026, 12, 6, tzinfo=timezone.utc)
    machine.transition(RunStatus.RUNNING, now)
    machine.transition(RunStatus.COMPLETED, now)
    assert machine.terminal is True
    assert len(machine.history) == 2


def test_state_machine_rejects_skipping_running():
    machine = RunStateMachine()
    with pytest.raises(InvalidTransition):
        machine.transition(RunStatus.COMPLETED, datetime.now(timezone.utc))


def test_state_machine_rejects_leaving_terminal_state():
    machine = RunStateMachine()
    now = datetime.now(timezone.utc)
    machine.transition(RunStatus.RUNNING, now)
    machine.transition(RunStatus.FAILED, now)
    with pytest.raises(InvalidTransition):
        machine.transition(RunStatus.RUNNING, now)
