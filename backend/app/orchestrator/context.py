"""Shared context threaded through every DAG node of a single run."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

from app.agents.rules import RuleContext
from app.audit.chain import AuditChain
from app.core.clock import Clock
from app.core.metrics import Metrics
from app.domain.models import (
    AgentReport,
    Decision,
    Finding,
    LLMSection,
    NormalizedTxn,
    QuarantinedDoc,
    RawDocument,
    RunSummary,
    Settlement,
    TreasuryState,
)
from app.domain.policy import Policy
from app.execution.adapters import SandboxBank, WebhookDispatcher
from app.llm.router import LLMRouter


@dataclass
class PipelineContext:
    run_id: str
    scenario_id: str
    policy: Policy
    clock: Clock
    documents: list[RawDocument]
    history: list[NormalizedTxn]
    balances_native: dict[str, int]
    today: date
    emit: Callable[..., None]
    metrics: Metrics
    llm: LLMRouter
    audit: AuditChain
    bank: SandboxBank
    webhooks: WebhookDispatcher
    faults: set[str] = field(default_factory=set)

    transactions: list[NormalizedTxn] = field(default_factory=list)
    quarantined: list[QuarantinedDoc] = field(default_factory=list)
    formats: dict[str, int] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    rule_results: dict[str, list[Finding]] = field(default_factory=dict)
    rule_errors: dict[str, str] = field(default_factory=dict)
    decisions: list[Decision] = field(default_factory=list)
    treasury: TreasuryState | None = None
    summary: RunSummary | None = None
    settlements: list[Settlement] = field(default_factory=list)
    webhook_records: list[dict] = field(default_factory=list)
    agent_reports: list[AgentReport] = field(default_factory=list)
    llm_sections: dict[str, LLMSection] = field(default_factory=dict)
    deferred: list[str] = field(default_factory=list)
    rule_ctx: RuleContext | None = None
    degraded: bool = False
    failures: dict[str, str] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)
    lock: threading.RLock = field(default_factory=threading.RLock)
    mark_stage: Callable[..., None] = staticmethod(lambda *a, **k: None)
    publish: Callable[["PipelineContext"], None] = staticmethod(lambda ctx: None)

    def emit_event(self, type: str, stage: str, message: str, *, severity: str = "info",
                   data: dict | None = None) -> None:
        self.emit(type=type, stage=stage, message=message, severity=severity, data=data or {})

    def note_failure(self, stage: str, message: str) -> None:
        with self.lock:
            self.degraded = True
            self.failures[stage] = message
            self.metrics.inc("agent_failures_total", 1, stage=stage)

    def add_report(self, report: AgentReport) -> None:
        with self.lock:
            self.agent_reports.append(report)


def emit_to(store, run_id: str):
    def _emit(*, type: str, stage: str, message: str, severity: str = "info", data: dict | None = None):
        store.add_event(
            run_id, type=type, stage=stage, message=message, severity=severity, data=data
        )

    return _emit


__all__ = ["PipelineContext", "emit_to"]
