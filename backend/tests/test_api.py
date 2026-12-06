"""HTTP contract tests against the real engine."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.orchestrator.engine import SwarmEngine


@pytest.fixture
def client():
    return TestClient(create_app(SwarmEngine()))


def run(client, scenario="quarter-close"):
    response = client.post("/api/runs", json={"scenario_id": scenario, "async_run": False})
    assert response.status_code == 202
    return response.json()["run_id"]


def test_health(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["policy"].startswith("2026.")


def test_policy_exposes_limits_without_secrets(client):
    body = client.get("/api/policy").json()
    assert body["auto_approve_limit_base_minor"] == 25_000_000
    assert body["sanctions_count"] >= 2
    assert "api_key" not in str(body).lower()


def test_scenarios_listing(client):
    ids = [s["id"] for s in client.get("/api/scenarios").json()]
    assert ids == ["clean-run", "quarter-close", "sanctions-stress"]


def test_create_and_fetch_run(client):
    run_id = run(client)
    snapshot = client.get(f"/api/runs/{run_id}").json()
    assert snapshot["status"] == "completed"
    assert snapshot["summary"]["transactions"] == 12
    assert snapshot["summary"]["quarantined"] == 2
    assert len(snapshot["transactions"]) == 12
    assert snapshot["policy"]["version"]


def test_events_endpoint_pages_by_cursor(client):
    run_id = run(client)
    first = client.get(f"/api/runs/{run_id}/events", params={"after": 0}).json()
    second = client.get(f"/api/runs/{run_id}/events", params={"after": first["next"]}).json()
    assert first["events"]
    assert second["events"] == []
    assert first["done"] is True


def test_audit_endpoint_verifies_and_demo_tampers(client):
    run_id = run(client)
    body = client.get(f"/api/runs/{run_id}/audit").json()
    assert body["verification"]["valid"] is True
    assert body["records"][0]["event_type"] == "run.created"
    tampered = client.get(f"/api/runs/{run_id}/audit", params={"tamper_seq": 4}).json()
    assert tampered["tamper_demo"]["verification"]["valid"] is False
    assert tampered["tamper_demo"]["verification"]["first_broken_seq"] == 4


def test_audit_verify_endpoint(client):
    run_id = run(client, "clean-run")
    assert client.post(f"/api/runs/{run_id}/audit/verify").json()["valid"] is True


def test_unknown_run_returns_404(client):
    assert client.get("/api/runs/run_missing").status_code == 404
    assert client.get("/api/runs/run_missing/events").status_code == 404


def test_unknown_scenario_returns_404(client):
    response = client.post("/api/runs", json={"scenario_id": "nope"})
    assert response.status_code == 404


def test_invalid_request_body_returns_422(client):
    assert client.post("/api/runs", json={"scenario_id": "clean-run", "llm": {"provider": "x"}}).status_code == 422


def test_metrics_endpoint_is_prometheus_text(client):
    run(client, "clean-run")
    text = client.get("/api/metrics").text
    assert "runs_total" in text
    assert "agent_duration_ms_count" in text


def test_list_runs(client):
    run(client, "clean-run")
    runs = client.get("/api/runs").json()
    assert runs[0]["scenario_id"] == "clean-run"
    assert runs[0]["status"] == "completed"
