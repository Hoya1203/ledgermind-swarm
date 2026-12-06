"""DAG node implementations: the four agents assembled into one pipeline.

Stage map
---------
preflight        → policy digest, input digest, KYC/FX sanity
parsing          → Agent 1  (Parser & Normalizer)
guard.<rule> ×10 → Agent 2  (Compliance & Anomaly Guard) fan-out
guard.synthesize → Agent 2  join + model advisory under guardrails
treasury.plan    → Agent 3  (Treasury & FX Strategist)
audit.attest     → Agent 4  (Audit & Execution) hash-chain checkpoint
execute.settle   → Agent 4  idempotent settlement
execute.webhook  → Agent 4  retrying delivery
finalize         → close the run
"""

from __future__ import annotations

import time
from datetime import datetime

from app.agents.parser_agent import ParserAgent
from app.agents.rules import RULES, RuleContext, evaluate_rule
from app.agents.treasury_agent import TreasuryAgent
from app.audit.chain import canonical, sha256_hex
from app.core.errors import TransientSettlementError
from app.core.ids import content_hash
from app.core.money import convert_to_base
from app.core.retry import RetryPolicy, call_with_retry
from app.domain.models import (
    AgentReport,
    Decision,
    Disposition,
    Finding,
    LLMSection,
    Settlement,
    Severity,
    StageName,
)
from app.orchestrator.context import PipelineContext
from app.orchestrator.dag import Node


def _txn_facts(ctx: PipelineContext) -> list[dict]:
    return [t.model_dump(mode="json") for t in ctx.transactions]


def _start(ctx: PipelineContext):
    return ctx.clock.now(), time.perf_counter()


def _finish(
    ctx: PipelineContext,
    *,
    agent: str,
    stage: StageName,
    started: datetime,
    t0: float,
    summary: dict,
    nodes: list[str],
    status: str = "ok",
    warnings: list[str] | None = None,
) -> dict:
    section = ctx.llm_sections.get(stage.value, LLMSection())
    report = AgentReport(
        agent=agent,
        stage=stage,
        status=status,  # type: ignore[arg-type]
        started_at=started,
        finished_at=ctx.clock.now(),
        duration_ms=int((time.perf_counter() - t0) * 1000),
        nodes=nodes,
        summary=summary,
        warnings=warnings or [],
        llm=section,
    )
    ctx.add_report(report)
    ctx.metrics.observe("agent_duration_ms", report.duration_ms, agent=agent)
    ctx.metrics.inc("agent_runs_total", 1, agent=agent)
    return summary


# ---------------------------------------------------------------- preflight
def node_preflight(ctx: PipelineContext) -> dict:
    ctx.mark_stage(StageName.PREFLIGHT.value, "running")
    started, t0 = _start(ctx)
    if "preflight" in ctx.faults:
        raise RuntimeError("injected preflight fault")
    if not ctx.documents:
        raise ValueError("a run needs at least one document")
    missing_rates = [c for c in ctx.balances_native if c not in ctx.policy.fx_rates]
    if missing_rates:
        raise ValueError(f"no FX rate for balance currencies: {missing_rates}")
    input_digest = content_hash("\n".join(d.body for d in ctx.documents))
    ctx.extra["input_digest"] = input_digest
    ctx.audit.append(
        "run.created",
        "engine",
        {
            "run_id": ctx.run_id,
            "scenario": ctx.scenario_id,
            "policy_digest": ctx.policy.digest(),
            "input_digest": input_digest,
            "documents": len(ctx.documents),
            "balances": ctx.balances_native,
            "fx_rates": ctx.policy.fx_rates,
        },
    )
    ctx.emit_event(
        "run.started",
        StageName.PREFLIGHT.value,
        f"Run accepted: {len(ctx.documents)} documents, policy {ctx.policy.version}",
        data={"input_digest": input_digest, "policy_digest": ctx.policy.digest()},
    )
    ctx.mark_stage(StageName.PREFLIGHT.value, "ok", f"{len(ctx.documents)} documents")
    summary = _finish(
        ctx,
        agent="preflight",
        stage=StageName.PREFLIGHT,
        started=started,
        t0=t0,
        summary={"documents": len(ctx.documents), "input_digest": input_digest},
        nodes=["preflight"],
    )
    ctx.publish(ctx)
    return summary


# -------------------------------------------------------------------- parse
def node_parse(ctx: PipelineContext) -> dict:
    ctx.mark_stage(StageName.PARSING.value, "running")
    started, t0 = _start(ctx)
    status = "ok"
    try:
        if "parser" in ctx.faults:
            raise RuntimeError("injected parser fault: upstream feed unavailable")
        result = ParserAgent(ctx.policy).parse(ctx.documents, ctx.today)
        ctx.transactions = result["transactions"]
        ctx.quarantined = result["quarantined"]
        ctx.formats = result["formats"]
    except Exception as exc:  # degraded: fall back to an explicit empty batch, never guess
        ctx.note_failure("parsing", str(exc))
        status = "degraded"
        ctx.transactions = []
        ctx.quarantined = []
        ctx.formats = {}
        ctx.emit_event(
            "agent.fallback",
            StageName.PARSING.value,
            f"Parser unavailable ({exc}); batch quarantined instead of guessed at.",
            severity="error",
        )

    facts = {
        "transactions": _txn_facts(ctx),
        "quarantined": [q.model_dump(mode="json") for q in ctx.quarantined],
        "formats": ctx.formats,
    }
    refinement = ctx.llm.refine("parser", facts)
    ctx.llm_sections[StageName.PARSING.value] = refinement.section
    narrative = (refinement.payload or {}).get("narrative", "")

    for txn in ctx.transactions:
        ctx.metrics.inc("transactions_parsed_total", 1, currency=txn.currency.value)
    for doc in ctx.quarantined:
        ctx.emit_event(
            "document.quarantined",
            StageName.PARSING.value,
            f"{doc.doc_id} quarantined: {doc.reason}",
            severity="warning",
            data={"doc_id": doc.doc_id, "confidence": doc.confidence},
        )
    ctx.audit.append(
        "parser.completed",
        "parser-agent",
        {
            "transactions": len(ctx.transactions),
            "quarantined": len(ctx.quarantined),
            "formats": ctx.formats,
            "txn_ids": [t.txn_id for t in ctx.transactions],
        },
    )
    ctx.emit_event(
        "stage.completed",
        StageName.PARSING.value,
        f"Normalised {len(ctx.transactions)} transactions, quarantined {len(ctx.quarantined)}",
        data={
            "transactions": len(ctx.transactions),
            "quarantined": len(ctx.quarantined),
            "formats": ctx.formats,
            "narrative": narrative,
        },
    )
    # The rule context is created here because the guard fan-out needs it.
    balances_base = {
        code: convert_to_base(native, code, ctx.policy.rate(code))
        for code, native in ctx.balances_native.items()
    }
    ctx.rule_ctx = RuleContext(
        policy=ctx.policy,
        transactions=ctx.transactions,
        history=ctx.history,
        balances_minor=balances_base,
        today=ctx.today,
    )
    ctx.mark_stage(
        StageName.PARSING.value, "ok" if status == "ok" else "degraded",
        f"{len(ctx.transactions)} txns / {len(ctx.quarantined)} quarantined",
    )
    warnings = []
    if refinement.section.fallback_reason:
        warnings.append(f"llm_fallback:{refinement.section.fallback_reason}")
    summary = _finish(
        ctx,
        agent="parser",
        stage=StageName.PARSING,
        started=started,
        t0=t0,
        summary={
            "transactions": len(ctx.transactions),
            "quarantined": len(ctx.quarantined),
            "formats": ctx.formats,
            "narrative": narrative,
        },
        nodes=["parse"],
        status=status,
        warnings=warnings,
    )
    ctx.publish(ctx)
    return summary


# -------------------------------------------------------------------- rules
def make_rule_node(rule_name: str):
    def _node(ctx: PipelineContext) -> dict:
        if ctx.rule_ctx is None:
            raise RuntimeError("rule context missing")
        try:
            if f"rule:{rule_name}" in ctx.faults:
                raise RuntimeError("injected rule fault")
            name, findings = evaluate_rule(rule_name, ctx.rule_ctx)
        except Exception as exc:  # noqa: BLE001 - a rule failing must not stop the batch
            with ctx.lock:
                ctx.rule_errors[rule_name] = str(exc)
            ctx.metrics.inc("rule_failures_total", 1, rule=rule_name)
            ctx.emit_event(
                "rule.failed",
                StageName.GUARDING.value,
                f"Rule {rule_name} unavailable: {exc}",
                severity="warning",
                data={"rule": rule_name},
            )
            return {"rule": rule_name, "error": str(exc), "findings": 0}
        with ctx.lock:
            ctx.rule_results[rule_name] = findings
        ctx.metrics.inc("rule_evaluations_total", 1, rule=rule_name)
        return {"rule": rule_name, "findings": len(findings)}

    return _node


def build_rule_nodes() -> list[Node]:
    nodes: list[Node] = []
    for name, _fn in RULES:
        nodes.append(
            Node(
                name=f"guard.{name}",
                fn=make_rule_node(name),
                depends_on=("parse",),
                optional=True,
                stage=StageName.GUARDING.value,
            )
        )
    return nodes


# ---------------------------------------------------------------- guard join
def node_guard_synthesize(ctx: PipelineContext) -> dict:
    ctx.mark_stage(StageName.GUARDING.value, "running")
    started, t0 = _start(ctx)
    findings: list[Finding] = []
    with ctx.lock:
        for rule_name, _fn in RULES:
            findings.extend(ctx.rule_results.get(rule_name, []))
    # deterministic ordering: severity, then rule, then txn
    findings.sort(key=lambda f: (-f.severity.rank, f.rule_id, f.txn_id or ""))
    deduped: dict[str, Finding] = {}
    for finding in findings:
        deduped.setdefault(finding.finding_id, finding)
    findings = list(deduped.values())

    counts = {s.value: 0 for s in Severity}
    for finding in findings:
        counts[finding.severity.value] += 1
    top = [
        {
            "rule_id": f.rule_id,
            "severity": f.severity.value,
            "txn_id": f.txn_id,
            "counterparty_key": f.counterparty_key,
            "title": f.title,
        }
        for f in findings[:5]
    ]
    facts = {
        "counts": counts,
        "top_findings": top,
        "transactions": [{"txn_id": t.txn_id} for t in ctx.transactions],
        "findings": [
            {"txn_id": f.txn_id, "severity": f.severity.value, "hard": f.hard}
            for f in findings
            if f.txn_id
        ],
    }
    refinement = ctx.llm.refine("guard", facts)
    ctx.llm_sections[StageName.GUARDING.value] = refinement.section
    payload = refinement.payload or {}
    applied_flags = 0
    if refinement.section.accepted:
        for flag in payload.get("flags", []):
            target = next((t for t in ctx.transactions if t.txn_id == flag["txn_id"]), None)
            if target is None:
                continue
            current = max(
                (f.severity.rank for f in findings if f.txn_id == target.txn_id), default=-1
            )
            if Severity(flag["severity"]).rank > current:
                findings.append(
                    Finding(
                        finding_id=f"llm_{target.txn_id}",
                        rule_id="LLM-ADV-001",
                        severity=Severity(flag["severity"]),
                        txn_id=target.txn_id,
                        counterparty_key=target.counterparty_key,
                        title="Model-raised flag",
                        detail=flag.get("reason", "raised by advisory model"),
                        evidence={"source": refinement.section.provider},
                        source="llm_advisory",
                        hard=False,
                    )
                )
                applied_flags += 1

    ctx.findings = findings
    for finding in findings:
        ctx.metrics.inc("findings_total", 1, severity=finding.severity.value)
        if finding.severity.rank >= Severity.HIGH.rank:
            ctx.audit.append(
                "finding.raised",
                "guard-agent",
                {
                    "finding_id": finding.finding_id,
                    "rule_id": finding.rule_id,
                    "severity": finding.severity.value,
                    "txn_id": finding.txn_id,
                    "hard": finding.hard,
                    "evidence": finding.evidence,
                },
            )
    ctx.audit.append(
        "guard.completed",
        "guard-agent",
        {
            "findings": len(findings),
            "counts": counts,
            "rules_evaluated": len(ctx.rule_results),
            "rules_failed": len(ctx.rule_errors),
            "llm_flags_applied": applied_flags,
        },
    )
    risk = payload.get("risk_level", "n/a")
    ctx.emit_event(
        "stage.completed",
        StageName.GUARDING.value,
        f"Guard pass: {counts['critical']} critical, {counts['high']} high across "
        f"{len(ctx.rule_results)} rules (risk {risk})",
        data={
            "counts": counts,
            "rules": len(ctx.rule_results),
            "failed_rules": list(ctx.rule_errors),
            "narrative": payload.get("narrative", ""),
        },
    )
    status = "ok" if not ctx.rule_errors else "degraded"
    if ctx.rule_errors:
        ctx.note_failure("guarding", f"{len(ctx.rule_errors)} rule(s) failed")
    ctx.mark_stage(StageName.GUARDING.value, status, f"{len(findings)} findings")
    summary = _finish(
        ctx,
        agent="guard",
        stage=StageName.GUARDING,
        started=started,
        t0=t0,
        summary={
            "findings": len(findings),
            "counts": counts,
            "risk_level": risk,
            "narrative": payload.get("narrative", ""),
            "rules": len(ctx.rule_results),
            "failed_rules": list(ctx.rule_errors),
            "llm_flags_applied": applied_flags,
        },
        nodes=[f"guard.{n}" for n, _ in RULES] + ["guard.synthesize"],
        status=status,
        warnings=[f"rule_failed:{k}" for k in ctx.rule_errors],
    )
    ctx.publish(ctx)
    return summary


# ----------------------------------------------------------------- treasury
def node_treasury(ctx: PipelineContext) -> dict:
    ctx.mark_stage(StageName.TREASURY.value, "running")
    started, t0 = _start(ctx)
    agent = TreasuryAgent(ctx.policy)
    status = "ok"
    try:
        if "treasury" in ctx.faults:
            raise RuntimeError("injected treasury fault: forecast service unavailable")
        decisions = [agent.decide(txn, ctx.findings) for txn in ctx.transactions]
        plan = agent.plan(
            ctx.transactions,
            ctx.findings,
            decisions,
            ctx.balances_native,
            today=ctx.today,
        )
    except Exception as exc:
        ctx.note_failure("treasury", str(exc))
        status = "degraded"
        # Safe fallback: hold everything, never release without a treasury plan.
        decisions = [
            Decision(
                txn_id=t.txn_id,
                disposition=Disposition.HOLD,
                rationale="Treasury planner unavailable; fail-closed hold.",
                confidence=0.5,
                policy_refs=["FAIL-CLOSED"],
                approvals_required=0,
                next_action="manual_clearance",
            )
            for t in ctx.transactions
        ]
        plan = {
            "treasury": None,
            "summary": None,
            "deferred": [],
        }
        ctx.emit_event(
            "agent.fallback",
            StageName.TREASURY.value,
            f"Treasury planner unavailable ({exc}); all items fail-closed to HOLD.",
            severity="error",
        )
    ctx.decisions = decisions
    ctx.treasury = plan.get("treasury")
    ctx.summary = plan.get("summary")
    ctx.deferred = list(plan.get("deferred", []))

    facts = {
        "decisions": [
            {"txn_id": d.txn_id, "disposition": d.disposition.value} for d in ctx.decisions
        ],
        "hedges": [
            h.model_dump(mode="json") for h in (ctx.treasury.hedges if ctx.treasury else [])
        ],
        "liquidity": {
            "projected_closing_base_minor": ctx.treasury.projected_closing_base_minor
            if ctx.treasury
            else 0,
            "min_buffer_base_minor": ctx.treasury.min_buffer_base_minor if ctx.treasury else 0,
            "liquidity_ratio": ctx.treasury.liquidity_ratio if ctx.treasury else 0,
        },
        "deferred": ctx.deferred,
    }
    refinement = ctx.llm.refine("treasury", facts)
    ctx.llm_sections[StageName.TREASURY.value] = refinement.section
    payload = refinement.payload or {}
    if refinement.section.accepted and payload.get("defer"):
        extra_defer = [t for t in payload["defer"] if t not in ctx.deferred]
        ctx.deferred.extend(extra_defer)
        for decision in ctx.decisions:
            if decision.txn_id in extra_defer:
                decision.llm_note = "Model advisory recommended deferral"

    for decision in ctx.decisions:
        ctx.audit.append(
            "decision.recorded",
            "treasury-agent",
            {
                "txn_id": decision.txn_id,
                "disposition": decision.disposition.value,
                "approvals_required": decision.approvals_required,
                "policy_refs": decision.policy_refs,
                "rationale": decision.rationale,
            },
        )
    ctx.audit.append(
        "treasury.plan",
        "treasury-agent",
        {
            "committed_base_minor": plan.get("committed_base_minor", 0),
            "projected_closing_base_minor": ctx.treasury.projected_closing_base_minor
            if ctx.treasury
            else 0,
            "hedges": [h.model_dump(mode="json") for h in (ctx.treasury.hedges if ctx.treasury else [])],
            "deferred": ctx.deferred,
        },
    )
    counts = {}
    for decision in ctx.decisions:
        counts[decision.disposition.value] = counts.get(decision.disposition.value, 0) + 1
    ctx.emit_event(
        "stage.completed",
        StageName.TREASURY.value,
        "Dispositions: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())),
        data={
            "counts": counts,
            "projected_closing_base_minor": ctx.treasury.projected_closing_base_minor
            if ctx.treasury
            else None,
            "hedges": len(ctx.treasury.hedges) if ctx.treasury else 0,
            "narrative": payload.get("narrative", ""),
            "deferred": ctx.deferred,
        },
    )
    ctx.mark_stage(StageName.TREASURY.value, status, f"{len(ctx.decisions)} decisions")
    summary = _finish(
        ctx,
        agent="treasury",
        stage=StageName.TREASURY,
        started=started,
        t0=t0,
        summary={
            "decisions": counts,
            "liquidity_ratio": ctx.treasury.liquidity_ratio if ctx.treasury else None,
            "projected_closing_base_minor": ctx.treasury.projected_closing_base_minor
            if ctx.treasury
            else None,
            "hedge_count": len(ctx.treasury.hedges) if ctx.treasury else 0,
            "narrative": payload.get("narrative", ""),
        },
        nodes=["treasury.plan"],
        status=status,
    )
    ctx.publish(ctx)
    return summary


# -------------------------------------------------------------------- audit
def node_audit(ctx: PipelineContext) -> dict:
    ctx.mark_stage(StageName.AUDIT.value, "running")
    started, t0 = _start(ctx)
    checkpoint = ctx.audit.checkpoint()
    ctx.audit.append(
        "run.attestation",
        "audit-agent",
        {
            **checkpoint,
            "input_digest": ctx.extra.get("input_digest"),
            "policy_digest": ctx.policy.digest(),
            "summary": ctx.summary.model_dump(mode="json") if ctx.summary else {},
        },
    )
    facts = {
        "run_id": ctx.run_id,
        "records": checkpoint["records"],
        "merkle_root": checkpoint["merkle_root"],
        "input_digest": ctx.extra.get("input_digest", ""),
        "settlements": 0,
    }
    refinement = ctx.llm.refine("audit", facts)
    ctx.llm_sections[StageName.AUDIT.value] = refinement.section
    ctx.extra["attestation_narrative"] = (refinement.payload or {}).get("narrative", "")
    ctx.emit_event(
        "stage.completed",
        StageName.AUDIT.value,
        f"Attested {checkpoint['records']} records · merkle {checkpoint['merkle_root'][:16]}…",
        data=checkpoint,
    )
    ctx.mark_stage(StageName.AUDIT.value, "ok", f"{checkpoint['records']} records")
    summary = _finish(
        ctx,
        agent="audit",
        stage=StageName.AUDIT,
        started=started,
        t0=t0,
        summary={**checkpoint, "narrative": ctx.extra["attestation_narrative"]},
        nodes=["audit.attest"],
    )
    ctx.publish(ctx)
    return summary


# --------------------------------------------------------------- execution
def node_settle(ctx: PipelineContext) -> dict:
    ctx.mark_stage(StageName.SETTLEMENT.value, "running")
    started, t0 = _start(ctx)
    settlements: list[Settlement] = []
    by_id = {t.txn_id: t for t in ctx.transactions}
    for decision in ctx.decisions:
        txn = by_id[decision.txn_id]
        if decision.disposition is not Disposition.APPROVE:
            continue
        if txn.direction.value != "outflow":
            continue
        if txn.txn_id in ctx.deferred:
            ctx.audit.append(
                "settlement.deferred", "execution-agent", {"txn_id": txn.txn_id}
            )
            continue
        instruction = ctx.bank.build_instruction(
            txn.txn_id,
            txn.amount_minor,
            txn.currency.value,
            txn.counterparty_key,
            txn.value_on,
        )
        try:
            outcome = call_with_retry(
                lambda instruction=instruction: ctx.bank.submit(instruction),
                RetryPolicy(attempts=2, base_delay=0.01, max_delay=0.05, jitter=0.0),
                on_retry=lambda attempt, exc, delay, txn=txn: ctx.emit_event(
                    "settlement.retry",
                    StageName.SETTLEMENT.value,
                    f"Transient rail error on {txn.reference} (attempt {attempt}): {exc}",
                    severity="warning",
                    data={"txn_id": txn.txn_id, "attempt": attempt},
                ),
            )
            settlement = outcome.value
        except TransientSettlementError as exc:
            settlement = Settlement(
                settlement_id=f"stl_failed_{txn.txn_id[-6:]}",
                instruction_id=instruction.instruction_id,
                txn_id=txn.txn_id,
                status="failed",
                attempts=2,
                note=str(exc),
            )
        settlements.append(settlement)
        ctx.metrics.inc("settlements_total", 1, status=settlement.status)
        ctx.audit.append(
            f"settlement.{settlement.status}",
            "execution-agent",
            {
                "settlement_id": settlement.settlement_id,
                "txn_id": settlement.txn_id,
                "amount_minor": instruction.amount_minor,
                "currency": instruction.currency.value,
                "idempotency_key": instruction.idempotency_key,
                "attempts": settlement.attempts,
            },
        )
        ctx.emit_event(
            "settlement.executed",
            StageName.SETTLEMENT.value,
            f"{settlement.status.replace('_', ' ')} · {txn.reference} "
            f"{instruction.amount_minor:,} {instruction.currency.value} (attempt {settlement.attempts})",
            severity="info" if settlement.status == "settled" else "warning",
            data=settlement.model_dump(mode="json"),
        )
    ctx.settlements = settlements
    status = "ok" if all(s.status != "failed" for s in settlements) else "degraded"
    if status == "degraded":
        ctx.note_failure("settlement", "one or more settlements failed")
    ctx.mark_stage(
        StageName.SETTLEMENT.value, status, f"{len(settlements)} instructions"
    )
    summary = _finish(
        ctx,
        agent="execution",
        stage=StageName.SETTLEMENT,
        started=started,
        t0=t0,
        summary={
            "settlements": len(settlements),
            "settled": sum(1 for s in settlements if s.status == "settled"),
            "failed": sum(1 for s in settlements if s.status == "failed"),
            "deferred": len(ctx.deferred),
        },
        nodes=["execute.settle"],
        status=status,
    )
    ctx.publish(ctx)
    return summary


def node_webhook(ctx: PipelineContext) -> dict:
    started, t0 = _start(ctx)
    payload = {
        "run_id": ctx.run_id,
        "summary": ctx.summary.model_dump(mode="json") if ctx.summary else {},
        "settlements": [s.model_dump(mode="json") for s in ctx.settlements],
    }
    record = ctx.webhooks.dispatch("ledgermind.run.completed", payload)
    ctx.webhook_records.append(
        {
            "event": record.event,
            "delivered": record.delivered,
            "attempts": [a.__dict__ for a in record.attempts],
        }
    )
    ctx.audit.append(
        "webhook.delivery",
        "execution-agent",
        {
            "endpoint": ctx.webhooks.endpoint,
            "delivered": record.delivered,
            "attempts": len(record.attempts),
        },
    )
    ctx.emit_event(
        "webhook.dispatched",
        StageName.SETTLEMENT.value,
        f"Webhook {'delivered' if record.delivered else 'failed'} "
        f"after {len(record.attempts)} attempt(s)",
        severity="info" if record.delivered else "warning",
    )
    summary = _finish(
        ctx,
        agent="execution",
        stage=StageName.SETTLEMENT,
        started=started,
        t0=t0,
        summary={"delivered": record.delivered, "attempts": len(record.attempts)},
        nodes=["execute.webhook"],
    )
    ctx.publish(ctx)
    return summary


def node_finalize(ctx: PipelineContext) -> dict:
    if ctx.summary is not None:
        ctx.summary.quarantined = len(ctx.quarantined)
        ctx.summary.documents = len(ctx.documents)
    ctx.audit.append(
        "run.closed",
        "engine",
        {
            "status": "partial" if ctx.degraded else "completed",
            "failures": ctx.failures,
            "settlements": len(ctx.settlements),
        },
    )
    verification = ctx.audit.verify()
    ctx.extra["chain_verification"] = verification.model_dump(mode="json")
    ctx.emit_event(
        "run.verified",
        StageName.COMPLETED.value,
        f"Audit chain verified ({verification.records} records, "
        f"{'intact' if verification.valid else 'BROKEN'})",
        severity="info" if verification.valid else "error",
        data={"merkle_root": verification.merkle_root, "valid": verification.valid},
    )
    ctx.mark_stage(
        StageName.COMPLETED.value, "ok",
        f"{verification.records} chained records",
    )
    ctx.publish(ctx)
    return verification.model_dump(mode="json")


def build_pipeline(rule_nodes: list[Node]) -> "list[Node]":
    return [
        Node("preflight", node_preflight, (), stage=StageName.PREFLIGHT.value),
        Node("parse", node_parse, ("preflight",), stage=StageName.PARSING.value),
        *rule_nodes,
        Node(
            "guard.synthesize",
            node_guard_synthesize,
            tuple(n.name for n in rule_nodes),
            stage=StageName.GUARDING.value,
        ),
        Node("treasury.plan", node_treasury, ("guard.synthesize",), stage=StageName.TREASURY.value),
        Node("audit.attest", node_audit, ("treasury.plan",), stage=StageName.AUDIT.value),
        Node("execute.settle", node_settle, ("audit.attest",), stage=StageName.SETTLEMENT.value),
        Node("execute.webhook", node_webhook, ("execute.settle",), stage=StageName.SETTLEMENT.value),
        Node("finalize", node_finalize, ("execute.webhook",), stage=StageName.COMPLETED.value),
    ]


__all__ = [
    "build_pipeline",
    "build_rule_nodes",
    "node_audit",
    "node_finalize",
    "node_guard_synthesize",
    "node_parse",
    "node_preflight",
    "node_settle",
    "node_treasury",
    "node_webhook",
    "canonical",
    "sha256_hex",
]
