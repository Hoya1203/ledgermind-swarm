"""Swarm engine: accepts a batch, drives the DAG, publishes state.

The engine is deliberately boring about concurrency: each run executes in its
own thread, mutating only its own ``PipelineContext`` and its own snapshot in
the store. Nothing is shared between runs except the read-only policy, the
metrics registry and the sandbox bank's accounts (which are protected by
idempotency keys, not by luck).
"""

from __future__ import annotations

import threading
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.audit.chain import AuditChain
from app.core.clock import Clock
from app.core.ids import new_run_id
from app.core.metrics import Metrics
from app.domain.models import (
    RawDocument,
    RunSnapshot,
    RunStatus,
    StageName,
    StageStatus,
)
from app.domain.policy import DEFAULT_POLICY, Policy
from app.domain.scenarios import Scenario, get_scenario
from app.execution.adapters import CaptureTransport, SandboxBank, WebhookDispatcher
from app.llm.base import LLMProvider
from app.llm.deterministic import DeterministicProvider
from app.llm.providers import AnthropicProvider, OpenAIProvider
from app.llm.router import LLMRouter
from app.orchestrator.context import PipelineContext
from app.orchestrator.dag import DAG, execute
from app.orchestrator.nodes import build_pipeline, build_rule_nodes
from app.orchestrator.state import RunStateMachine
from app.orchestrator.store import RunStore


class LLMConfig(BaseModel):
    provider: Literal["deterministic", "openai", "anthropic"] = "deterministic"
    api_key: str | None = Field(default=None, repr=False)
    model: str | None = None


class RunRequest(BaseModel):
    scenario_id: str | None = None
    documents: list[RawDocument] = Field(default_factory=list)
    balances: dict[str, int] | None = None
    policy_overrides: dict[str, Any] | None = None
    llm: LLMConfig = Field(default_factory=LLMConfig)
    webhook_url: str | None = None
    async_run: bool = True


class SwarmEngine:
    def __init__(
        self,
        *,
        policy: Policy = DEFAULT_POLICY,
        clock: Clock | None = None,
        metrics: Metrics | None = None,
        store: RunStore | None = None,
        bank: SandboxBank | None = None,
        webhook_transport=None,
        audit_dir: Path | None = None,
        faults: set[str] | None = None,
        max_workers: int = 4,
    ):
        self.policy = policy
        self.clock = clock or Clock()
        self.metrics = metrics or Metrics()
        self.store = store or RunStore()
        self.bank = bank or SandboxBank(clock=self.clock)
        self.webhook_transport = webhook_transport
        self.audit_dir = audit_dir
        self.faults = faults or set()
        self.max_workers = max_workers

    # -------------------------------------------------------------- requests
    def _scenario_for(self, request: RunRequest) -> tuple[str, list[RawDocument], dict[str, int]]:
        if request.documents:
            return "inline", request.documents, request.balances or {"KRW": 500_000_000}
        if not request.scenario_id:
            raise ValueError("provide scenario_id or documents")
        scenario: Scenario = get_scenario(request.scenario_id)
        return scenario.id, scenario.documents, scenario.balances

    def submit(self, request: RunRequest) -> str:
        scenario_id, documents, balances = self._scenario_for(request)
        overrides: dict[str, Any] = {}
        history: list = []
        if request.scenario_id:
            scenario = get_scenario(request.scenario_id)
            overrides.update(scenario.policy_overrides)
            history = scenario.history
        if request.policy_overrides:
            overrides.update(request.policy_overrides)
        policy = self.policy.apply_overrides(overrides)
        run_id = new_run_id()
        snapshot = RunSnapshot(
            run_id=run_id,
            scenario_id=scenario_id,
            status=RunStatus.QUEUED,
            created_at=self.clock.now(),
            updated_at=self.clock.now(),
            stages=[StageStatus(stage=stage) for stage in StageName],
        )
        sink = (self.audit_dir / f"{run_id}.jsonl") if self.audit_dir else None
        audit = AuditChain(run_id, clock=self.clock, sink=sink)
        record = self.store.create(snapshot, audit=audit)
        record.llm = self._build_router(request.llm, run_id)
        self.store.add_event(
            run_id,
            type="run.queued",
            stage=StageName.PREFLIGHT.value,
            message=f"Run queued for scenario '{scenario_id}'",
            at=self.clock.now(),
        )
        payload = {
            "run_id": run_id,
            "scenario_id": scenario_id,
            "documents": documents,
            "history": history,
            "balances": balances,
            "policy": policy,
            "request": request,
        }
        if request.async_run:
            thread = threading.Thread(
                target=self._execute, kwargs=payload, name=f"ledgermind-{run_id}", daemon=True
            )
            thread.start()
        else:
            self._execute(**payload)
        return run_id

    def run_sync(self, request: RunRequest) -> str:
        request = request.model_copy(update={"async_run": False})
        return self.submit(request)

    def _build_router(self, config: LLMConfig, run_id: str) -> LLMRouter:
        providers: list[LLMProvider] = []
        if config.provider == "openai" and config.api_key:
            providers.append(OpenAIProvider(config.api_key, config.model or "gpt-4o-mini"))
        elif config.provider == "anthropic" and config.api_key:
            providers.append(
                AnthropicProvider(config.api_key, config.model or "claude-3-5-haiku-latest")
            )
        else:
            providers.append(DeterministicProvider())
        return LLMRouter(
            providers,
            self.policy,
            metrics=self.metrics,
            emit=lambda type, message, data: self.store.add_event(
                run_id, type=type, stage="llm", message=message, severity="warning", data=data
            ),
        )

    # ------------------------------------------------------------- execution
    def _execute(
        self,
        *,
        run_id: str,
        scenario_id: str,
        documents: list[RawDocument],
        history: list,
        balances: dict[str, int],
        policy: Policy,
        request: RunRequest,
    ) -> None:
        record = self.store.get(run_id)
        snapshot = record.snapshot
        state = RunStateMachine()
        state.transition(RunStatus.RUNNING, self.clock.now())
        snapshot.status = RunStatus.RUNNING
        snapshot.updated_at = self.clock.now()

        def mark_stage(stage: str, status: str, detail: str = "") -> None:
            for entry in snapshot.stages:
                if entry.stage.value == stage:
                    entry.status = status  # type: ignore[assignment]
                    if status == "running":
                        entry.started_at = self.clock.now()
                    if status in ("ok", "degraded", "failed"):
                        entry.finished_at = self.clock.now()
                        entry.detail = detail
                    break

        def publish(ctx: PipelineContext) -> None:
            snapshot.transactions = list(ctx.transactions)
            snapshot.quarantined = list(ctx.quarantined)
            snapshot.findings = list(ctx.findings)
            snapshot.decisions = list(ctx.decisions)
            snapshot.treasury = ctx.treasury
            snapshot.summary = ctx.summary
            snapshot.settlements = list(ctx.settlements)
            snapshot.agents = list(ctx.agent_reports)
            snapshot.updated_at = self.clock.now()

        def emit(*, type: str, stage: str, message: str, severity: str = "info",
                 data: dict | None = None) -> None:
            self.store.add_event(
                run_id, type=type, stage=stage, message=message, severity=severity,
                data=data or {}, at=self.clock.now(),
            )

        transport = self.webhook_transport or CaptureTransport()
        webhooks = WebhookDispatcher(request.webhook_url, transport=transport)
        context = PipelineContext(
            run_id=run_id,
            scenario_id=scenario_id,
            policy=policy,
            clock=self.clock,
            documents=documents,
            history=history,
            balances_native=balances,
            today=self.clock.today(),
            emit=emit,
            metrics=self.metrics,
            llm=record.llm or self._build_router(LLMConfig(), run_id),
            audit=record.audit or AuditChain(run_id, clock=self.clock),
            bank=self.bank,
            webhooks=webhooks,
            faults=self.faults,
        )
        context.mark_stage = mark_stage
        context.publish = publish

        dag = DAG()
        for node in build_pipeline(build_rule_nodes()):
            dag.add(node)

        try:
            result = execute(dag, context, max_workers=self.max_workers)
            for node, error in result.failures.items():
                context.note_failure(node, error)
            for node in result.skipped:
                context.note_failure(node, "skipped: upstream dependency failed")
            if result.failures:
                self.metrics.inc("dag_node_failures_total", len(result.failures))

            if "finalize" in result.results:
                final = RunStatus.PARTIAL if context.degraded else RunStatus.COMPLETED
            elif context.decisions:
                final = RunStatus.PARTIAL
            else:
                final = RunStatus.FAILED
            state.transition(final, self.clock.now())
            snapshot.status = final
            snapshot.failure_reason = (
                "; ".join(f"{k}: {v}" for k, v in context.failures.items()) or None
            )
            if context.summary is not None:
                context.summary.quarantined = len(context.quarantined)
            snapshot.audit = record.audit.verify() if record.audit else None
            emit(
                type="run.finished",
                stage=StageName.COMPLETED.value,
                message=f"Run {final.value} in {result.duration_ms} ms "
                f"({result.max_parallelism} parallel nodes)",
                severity="info" if final is RunStatus.COMPLETED else "warning",
                data={
                    "duration_ms": result.duration_ms,
                    "max_parallelism": result.max_parallelism,
                    "skipped": result.skipped,
                    "degraded": context.degraded,
                },
            )
        except Exception as exc:  # noqa: BLE001 - a run must never take the process down
            snapshot.status = RunStatus.FAILED
            snapshot.failure_reason = f"{type(exc).__name__}: {exc}"
            emit(
                type="run.failed",
                stage="engine",
                message=f"Run failed: {exc}",
                severity="error",
            )
        finally:
            snapshot.updated_at = self.clock.now()
            self.metrics.inc("runs_total", 1, status=snapshot.status.value)
            self.store.finish(run_id)

    # -------------------------------------------------------------- accessors
    def snapshot(self, run_id: str) -> RunSnapshot:
        return self.store.get(run_id).snapshot

    def wait(self, run_id: str, timeout: float = 30.0) -> RunSnapshot:
        self.store.wait_done(run_id, timeout)
        return self.snapshot(run_id)

    def policy_view(self) -> dict:
        return {
            "version": self.policy.version,
            "digest": self.policy.digest(),
            "base_currency": self.policy.base_currency.value,
            "fx_rates": self.policy.fx_rates,
            "auto_approve_limit_base_minor": self.policy.auto_approve_limit_base_minor,
            "dual_control_limit_base_minor": self.policy.dual_control_limit_base_minor,
            "min_cash_buffer_base_minor": self.policy.min_cash_buffer_base_minor,
            "fx_exposure_limit_pct": self.policy.fx_exposure_limit_pct,
            "duplicate_window_days": self.policy.duplicate_window_days,
            "outlier_mad_multiplier": self.policy.outlier_mad_multiplier,
            "min_parser_confidence": self.policy.min_parser_confidence,
            "quarantine_confidence": self.policy.quarantine_confidence,
            "sanctions_count": len(self.policy.sanctions),
            "settlement_weekdays": self.policy.settlement_weekdays,
            "llm": {
                "enabled": self.policy.llm_enabled,
                "provider": self.policy.llm_provider,
                "model": self.policy.llm_model,
                "min_confidence_for_relaxation": self.policy.llm_min_confidence_for_relaxation,
            },
        }


def today_or(fallback: date) -> date:
    return fallback


__all__ = ["LLMConfig", "RunRequest", "SwarmEngine", "today_or"]
