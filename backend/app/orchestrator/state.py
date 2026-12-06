"""Run lifecycle state machine.

Only the transitions below are legal. Anything else raises, which means a run
can never silently jump from ``queued`` to ``completed`` without the stages in
between having actually executed.
"""

from __future__ import annotations

from datetime import datetime

from app.core.errors import InvalidTransition
from app.domain.models import RunStatus, StageName


ALLOWED_TRANSITIONS: dict[RunStatus, set[RunStatus]] = {
    RunStatus.QUEUED: {RunStatus.RUNNING, RunStatus.FAILED},
    RunStatus.RUNNING: {RunStatus.COMPLETED, RunStatus.PARTIAL, RunStatus.FAILED},
    RunStatus.COMPLETED: set(),
    RunStatus.PARTIAL: set(),
    RunStatus.FAILED: set(),
}

STAGE_ORDER: list[StageName] = [
    StageName.PREFLIGHT,
    StageName.PARSING,
    StageName.GUARDING,
    StageName.TREASURY,
    StageName.AUDIT,
    StageName.SETTLEMENT,
    StageName.COMPLETED,
]


class RunStateMachine:
    def __init__(self, status: RunStatus = RunStatus.QUEUED):
        self.status = status
        self.history: list[tuple[RunStatus, RunStatus, datetime]] = []

    def transition(self, target: RunStatus, at: datetime) -> RunStatus:
        if target not in ALLOWED_TRANSITIONS[self.status]:
            raise InvalidTransition(
                f"illegal run transition {self.status.value} -> {target.value}",
                detail={"allowed": sorted(s.value for s in ALLOWED_TRANSITIONS[self.status])},
            )
        self.history.append((self.status, target, at))
        self.status = target
        return self.status

    @property
    def terminal(self) -> bool:
        return not ALLOWED_TRANSITIONS[self.status]


__all__ = ["ALLOWED_TRANSITIONS", "STAGE_ORDER", "RunStateMachine"]
