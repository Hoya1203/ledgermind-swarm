"""HTTP surface for LedgerMind Swarm.

Everything the dashboard shows is served from here, and the same objects are
reachable by an operator with curl. The browser bundle can run entirely without
this server (GitHub Pages build), but when it is running the dashboard streams
from the real engine instead of the embedded mirror.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app.core.errors import LedgerMindError, NotFound
from app.domain.models import AuditRecord
from app.domain.scenarios import load_scenarios
from app.orchestrator.engine import RunRequest, SwarmEngine
from app.orchestrator.state import STAGE_ORDER

WEB_DIR = Path(__file__).resolve().parents[3] / "web"


def create_app(engine: SwarmEngine | None = None) -> FastAPI:
    engine = engine or SwarmEngine()
    app = FastAPI(
        title="LedgerMind Swarm",
        version="1.0.0",
        description=(
            "Autonomous multi-agent treasury & risk operations. Deterministic guardrails "
            "first, model advisory second."
        ),
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.engine = engine

    @app.exception_handler(LedgerMindError)
    async def handle_ledgermind_error(_request, exc: LedgerMindError):
        return JSONResponse(status_code=exc.http_status, content=exc.as_dict())

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "engine": "ledgermind-swarm",
            "policy": engine.policy.version,
            "policy_digest": engine.policy.digest(),
            "runs": engine.store.stats(),
            "stages": [s.value for s in STAGE_ORDER],
        }

    @app.get("/api/policy")
    def policy() -> dict[str, Any]:
        return engine.policy_view()

    @app.get("/api/scenarios")
    def scenarios() -> list[dict[str, Any]]:
        return [
            {
                "id": s.id,
                "title": s.title,
                "blurb": s.blurb,
                "documents": len(s.documents),
                "balances": s.balances,
                "history": len(s.history),
            }
            for s in load_scenarios()
        ]

    @app.post("/api/runs", status_code=202)
    def create_run(request: RunRequest) -> dict[str, Any]:
        try:
            run_id = engine.submit(request)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"unknown scenario: {exc}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "run_id": run_id,
            "status": "queued",
            "poll": f"/api/runs/{run_id}",
            "events": f"/api/runs/{run_id}/events",
        }

    @app.get("/api/runs")
    def list_runs(limit: int = Query(default=20, ge=1, le=100)) -> list[dict[str, Any]]:
        return [
            {
                "run_id": snap.run_id,
                "scenario_id": snap.scenario_id,
                "status": snap.status.value,
                "created_at": snap.created_at.isoformat(),
                "summary": snap.summary.model_dump(mode="json") if snap.summary else None,
            }
            for snap in engine.store.recent(limit)
        ]

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        try:
            snapshot = engine.snapshot(run_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=exc.message) from exc
        payload = snapshot.model_dump(mode="json")
        payload["policy"] = engine.policy_view()
        return payload

    @app.get("/api/runs/{run_id}/events")
    def get_events(
        run_id: str, after: int = Query(default=0, ge=0), wait: float = Query(default=0, ge=0, le=30)
    ) -> dict[str, Any]:
        try:
            record = engine.store.get(run_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=exc.message) from exc
        events = (
            engine.store.wait_events(run_id, after=after, timeout=wait)
            if wait
            else record.events[after:]
        )
        return {
            "run_id": run_id,
            "events": [e.model_dump(mode="json") for e in events],
            "next": after + len(events),
            "done": record.done,
            "status": record.snapshot.status.value,
        }

    @app.get("/api/runs/{run_id}/audit")
    def get_audit(run_id: str, tamper_seq: int | None = Query(default=None, ge=1)) -> dict[str, Any]:
        try:
            record = engine.store.get(run_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=exc.message) from exc
        if record.audit is None:
            raise HTTPException(status_code=404, detail="run has no audit chain")
        verification = record.audit.verify()
        records = record.audit.records
        response: dict[str, Any] = {
            "run_id": run_id,
            "verification": verification.model_dump(mode="json"),
            "checkpoint": record.audit.checkpoint(),
            "records": [_audit_view(r) for r in records],
        }
        if tamper_seq is not None:
            if tamper_seq < 1 or tamper_seq > len(records):
                raise HTTPException(status_code=422, detail="tamper_seq out of range")
            tampered = [r.model_copy(deep=True) for r in records]
            target = tampered[tamper_seq - 1]
            target.payload = {**target.payload, "tampered": True}
            response["tamper_demo"] = {
                "seq": tamper_seq,
                "verification": __import__("app.audit.chain", fromlist=["verify_records"])
                .verify_records(tampered, secret=record.audit.secret, run_id=run_id)
                .model_dump(mode="json"),
            }
        return response

    @app.post("/api/runs/{run_id}/audit/verify")
    def verify_audit(run_id: str) -> dict[str, Any]:
        try:
            record = engine.store.get(run_id)
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=exc.message) from exc
        if record.audit is None:
            raise HTTPException(status_code=404, detail="run has no audit chain")
        return record.audit.verify().model_dump(mode="json")

    @app.get("/api/metrics", response_class=PlainTextResponse)
    def metrics() -> str:
        return engine.metrics.render_prometheus()

    @app.get("/api/stats")
    def stats() -> dict[str, Any]:
        return {
            "runs": engine.store.stats(),
            "metrics": engine.metrics.snapshot(),
        }

    if WEB_DIR.exists():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")

    return app


def _audit_view(record: AuditRecord) -> dict[str, Any]:
    return {
        "seq": record.seq,
        "ts": record.ts.isoformat(),
        "event_type": record.event_type,
        "actor": record.actor,
        "payload_hash": record.payload_hash,
        "prev_hash": record.prev_hash[:16] + "…",
        "hash": record.hash[:16] + "…",
        "payload": record.payload,
    }


app = create_app()


def main() -> None:  # pragma: no cover - process entry point
    import uvicorn

    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, reload=False)


if __name__ == "__main__":  # pragma: no cover
    main()
