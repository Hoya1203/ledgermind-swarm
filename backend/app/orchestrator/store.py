"""Run store and event bus (in-process, thread-safe, replayable)."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime

from app.audit.chain import AuditChain
from app.core.errors import NotFound
from app.domain.models import RunEvent, RunSnapshot, RunStatus


@dataclass
class RunRecord:
    snapshot: RunSnapshot
    events: list[RunEvent] = field(default_factory=list)
    audit: AuditChain | None = None
    llm: object | None = None
    done: bool = False
    condition: threading.Condition = field(default_factory=lambda: threading.Condition())

    def public(self) -> RunSnapshot:
        return self.snapshot


class RunStore:
    def __init__(self, *, max_runs: int = 200):
        self._runs: dict[str, RunRecord] = {}
        self._order: list[str] = []
        self._lock = threading.RLock()
        self._max_runs = max_runs

    def create(self, snapshot: RunSnapshot, audit: AuditChain | None = None) -> RunRecord:
        record = RunRecord(snapshot=snapshot, audit=audit)
        with self._lock:
            self._runs[snapshot.run_id] = record
            self._order.append(snapshot.run_id)
            while len(self._order) > self._max_runs:
                stale = self._order.pop(0)
                self._runs.pop(stale, None)
        return record

    def get(self, run_id: str) -> RunRecord:
        with self._lock:
            record = self._runs.get(run_id)
        if record is None:
            raise NotFound(f"run {run_id} not found")
        return record

    def exists(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._runs

    def recent(self, limit: int = 20) -> list[RunSnapshot]:
        with self._lock:
            ids = list(reversed(self._order))[:limit]
            return [self._runs[i].snapshot for i in ids if i in self._runs]

    def add_event(
        self,
        run_id: str,
        *,
        type: str,
        stage: str,
        message: str,
        severity: str = "info",
        data: dict | None = None,
        at: datetime | None = None,
    ) -> RunEvent:
        record = self.get(run_id)
        with record.condition:
            event = RunEvent(
                seq=len(record.events) + 1,
                ts=at or record.snapshot.updated_at,
                run_id=run_id,
                type=type,
                stage=stage,
                message=message,
                severity=severity,
                data=data or {},
            )
            record.events.append(event)
            record.snapshot.events = len(record.events)
            record.condition.notify_all()
        return event

    def finish(self, run_id: str) -> None:
        record = self.get(run_id)
        with record.condition:
            record.done = True
            record.condition.notify_all()

    def wait_events(self, run_id: str, after: int = 0, timeout: float = 5.0) -> list[RunEvent]:
        record = self.get(run_id)
        with record.condition:
            if len(record.events) <= after and not record.done:
                record.condition.wait(timeout)
            return record.events[after:]

    def wait_done(self, run_id: str, timeout: float = 30.0) -> bool:
        record = self.get(run_id)
        with record.condition:
            record.condition.wait_for(lambda: record.done, timeout)
            return record.done

    def stats(self) -> dict[str, int]:
        with self._lock:
            runs = list(self._runs.values())
        counts: dict[str, int] = {}
        for record in runs:
            key = record.snapshot.status.value
            counts[key] = counts.get(key, 0) + 1
        return counts


__all__ = ["RunRecord", "RunStore", "RunStatus"]
