"""Core domain entities for LedgerMind Swarm.

Money is stored as integer minor units (cents / whole won) and converted with
``Decimal`` to avoid binary-float drift. Every object here is JSON-serialisable
because agent boundaries in this system are structured-JSON contracts, not
free-form text.
"""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Currency(str, enum.Enum):
    KRW = "KRW"
    USD = "USD"
    EUR = "EUR"
    JPY = "JPY"
    GBP = "GBP"


class Direction(str, enum.Enum):
    OUTFLOW = "outflow"
    INFLOW = "inflow"


class Severity(str, enum.Enum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return {
            Severity.INFO: 0,
            Severity.LOW: 1,
            Severity.MEDIUM: 2,
            Severity.HIGH: 3,
            Severity.CRITICAL: 4,
        }[self]

    def at_least(self, other: "Severity") -> bool:
        return self.rank >= other.rank


class Disposition(str, enum.Enum):
    APPROVE = "approve"  # straight-through processing
    HOLD = "hold"  # wait for documents / data quality fix
    ESCALATE = "escalate"  # human in the loop, dual control
    BLOCK = "block"  # never released without compliance sign-off

    @property
    def rank(self) -> int:
        return {
            Disposition.APPROVE: 0,
            Disposition.HOLD: 1,
            Disposition.ESCALATE: 2,
            Disposition.BLOCK: 3,
        }[self]

    @classmethod
    def strictest(cls, items: list["Disposition"]) -> "Disposition":
        return max(items, key=lambda d: d.rank) if items else cls.APPROVE


class StageName(str, enum.Enum):
    PREFLIGHT = "preflight"
    PARSING = "parsing"
    GUARDING = "guarding"
    TREASURY = "treasury"
    AUDIT = "audit"
    SETTLEMENT = "settlement"
    COMPLETED = "completed"


class RunStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    PARTIAL = "partial"
    COMPLETED = "completed"
    FAILED = "failed"


class RawDocument(BaseModel):
    """A single un-structured record as it arrives from a bank feed / inbox."""

    model_config = ConfigDict(extra="forbid")

    doc_id: str
    source: str = "batch-upload"
    body: str


class NormalizedTxn(BaseModel):
    """The parser's canonical contract. Consumers may rely on every field."""

    model_config = ConfigDict(extra="forbid")

    txn_id: str
    doc_id: str
    occurred_on: date
    value_on: date
    counterparty_raw: str
    counterparty_key: str
    counterparty_entity_id: str | None = None
    direction: Direction
    amount_minor: int
    currency: Currency
    amount_base_minor: int
    fx_rate: str  # KRW per 1 major unit, decimal string
    reference: str
    category: str
    confidence: float = Field(ge=0.0, le=1.0)
    issues: list[str] = Field(default_factory=list)
    raw_excerpt: str = ""
    native_format: str = "unknown"


class QuarantinedDoc(BaseModel):
    doc_id: str
    reason: str
    confidence: float
    excerpt: str


class Finding(BaseModel):
    finding_id: str
    rule_id: str
    severity: Severity
    txn_id: str | None = None
    counterparty_key: str | None = None
    title: str
    detail: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    source: Literal["deterministic_rule", "llm_advisory"] = "deterministic_rule"
    hard: bool = True  # hard findings can never be relaxed by an LLM proposal


class Decision(BaseModel):
    txn_id: str
    disposition: Disposition
    rationale: str
    confidence: float
    policy_refs: list[str] = Field(default_factory=list)
    finding_ids: list[str] = Field(default_factory=list)
    approvals_required: int = 1
    next_action: str = "release"
    llm_note: str | None = None
    divergence: dict[str, Any] | None = None


class HedgeProposal(BaseModel):
    proposal_id: str
    currency: Currency
    notional_minor: int
    tenor_days: int
    spot_rate: str
    forward_rate: str
    cost_base_minor: int
    trigger: str


class SettlementInstruction(BaseModel):
    instruction_id: str
    txn_id: str
    amount_minor: int
    currency: Currency
    beneficiary_key: str
    value_on: date
    idempotency_key: str


class Settlement(BaseModel):
    settlement_id: str
    instruction_id: str
    txn_id: str
    status: Literal["settled", "duplicate_suppressed", "failed"]
    attempts: int
    settled_at: datetime | None = None
    note: str = ""


class LLMSection(BaseModel):
    provider: str = "deterministic"
    model: str = "ledgermind-heuristic-v1"
    attempted: bool = False
    accepted: bool = False
    attempts: int = 0
    latency_ms: int = 0
    fallback_reason: str | None = None
    violations: list[str] = Field(default_factory=list)
    divergence: dict[str, Any] | None = None


class AgentReport(BaseModel):
    agent: str
    stage: StageName
    status: Literal["ok", "degraded", "failed"] = "ok"
    started_at: datetime
    finished_at: datetime
    duration_ms: int
    attempts: int = 1
    nodes: list[str] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    llm: LLMSection = Field(default_factory=LLMSection)


class TreasuryState(BaseModel):
    balances_minor: dict[str, int]
    cash_forecast_30d_base_minor: int
    committed_outflow_base_minor: int = 0
    min_buffer_base_minor: int = 0
    liquidity_ratio: float = 0.0
    projected_closing_base_minor: int = 0
    funding_actions: list[str] = Field(default_factory=list)
    hedges: list[HedgeProposal] = Field(default_factory=list)


class RunSummary(BaseModel):
    documents: int = 0
    quarantined: int = 0
    transactions: int = 0
    approve: int = 0
    hold: int = 0
    escalate: int = 0
    block: int = 0
    outflow_base_minor: int = 0
    released_base_minor: int = 0
    risk_score: float = 0.0
    findings_by_severity: dict[str, int] = Field(default_factory=dict)


class AuditRecord(BaseModel):
    seq: int
    ts: datetime
    run_id: str
    event_type: str
    actor: str
    payload: dict[str, Any]
    payload_hash: str
    prev_hash: str
    hash: str
    hmac: str


class ChainVerification(BaseModel):
    valid: bool
    records: int
    first_broken_seq: int | None = None
    reason: str = ""
    merkle_root: str = ""
    attested_at: datetime | None = None


class RunEvent(BaseModel):
    seq: int
    ts: datetime
    run_id: str
    type: str
    stage: str
    message: str
    severity: str = "info"
    data: dict[str, Any] = Field(default_factory=dict)


class StageStatus(BaseModel):
    stage: StageName
    status: Literal["pending", "running", "ok", "degraded", "failed", "skipped"] = "pending"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int = 0
    detail: str = ""


class RunSnapshot(BaseModel):
    run_id: str
    scenario_id: str
    status: RunStatus
    created_at: datetime
    updated_at: datetime
    stages: list[StageStatus] = Field(default_factory=list)
    summary: RunSummary | None = None
    transactions: list[NormalizedTxn] = Field(default_factory=list)
    quarantined: list[QuarantinedDoc] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    decisions: list[Decision] = Field(default_factory=list)
    treasury: TreasuryState | None = None
    settlements: list[Settlement] = Field(default_factory=list)
    agents: list[AgentReport] = Field(default_factory=list)
    audit: ChainVerification | None = None
    events: int = 0
    failure_reason: str | None = None


def severity_counts(findings: list[Finding]) -> dict[str, int]:
    counts = {s.value: 0 for s in Severity}
    for f in findings:
        counts[f.severity.value] += 1
    return counts


__all__ = [
    "AgentReport",
    "AuditRecord",
    "ChainVerification",
    "Currency",
    "Decision",
    "Direction",
    "Disposition",
    "Finding",
    "HedgeProposal",
    "LLMSection",
    "NormalizedTxn",
    "QuarantinedDoc",
    "RawDocument",
    "RunEvent",
    "RunSnapshot",
    "RunStatus",
    "RunSummary",
    "Severity",
    "Settlement",
    "SettlementInstruction",
    "StageName",
    "StageStatus",
    "TreasuryState",
    "severity_counts",
    "Decimal",
]
