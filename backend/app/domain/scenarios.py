"""Built-in scenario catalog.

Scenarios are data files under ``data/scenarios``. They deliberately contain
every input pathology the pipeline must survive: multi-row CSVs, a truncated
JSON document, single-line bank pipes, an OCR scan with no beneficiary, an
alias attack on a sanctioned entity, and a legitimate look-alike that must not
be blocked.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from app.agents.parsing import normalize_counterparty
from app.core.money import convert_to_base, to_minor
from app.domain.models import Direction, NormalizedTxn, RawDocument
from app.domain.policy import DEFAULT_POLICY, Policy

SCENARIO_DIR = Path(__file__).resolve().parents[3] / "data" / "scenarios"


@dataclass
class Scenario:
    id: str
    title: str
    blurb: str
    documents: list[RawDocument]
    history: list[NormalizedTxn]
    balances: dict[str, int]
    policy_overrides: dict

    @classmethod
    def from_dict(cls, payload: dict, policy: Policy) -> "Scenario":
        history: list[NormalizedTxn] = []
        for index, item in enumerate(payload.get("history", [])):
            currency = item["currency"]
            amount_minor = to_minor(_decimal(item["amount"]), currency)
            rate = policy.rate(currency)
            history.append(
                NormalizedTxn(
                    txn_id=f"hist_{payload['id']}_{index + 1:02d}",
                    doc_id=f"HIST-{index + 1:02d}",
                    occurred_on=date.fromisoformat(item["occurred_on"]),
                    value_on=date.fromisoformat(item["occurred_on"]),
                    counterparty_raw=item["counterparty"],
                    counterparty_key=normalize_counterparty(item["counterparty"]),
                    counterparty_entity_id=(policy.entity_registry.get(
                        normalize_counterparty(item["counterparty"]), {}
                    ).get("entity_id")),
                    direction=Direction(item.get("direction", "outflow")),
                    amount_minor=amount_minor,
                    currency=currency,
                    amount_base_minor=convert_to_base(amount_minor, currency, rate),
                    fx_rate=str(rate),
                    reference=item["reference"],
                    category=item.get("category", "general"),
                    confidence=1.0,
                    issues=[],
                    native_format="ledger",
                )
            )
        return cls(
            id=payload["id"],
            title=payload["title"],
            blurb=payload.get("blurb", ""),
            documents=[
                RawDocument(doc_id=d["doc_id"], source=d.get("source", "batch"), body=d["body"])
                for d in payload["documents"]
            ],
            history=history,
            balances={k: int(v) for k, v in payload.get("balances", {}).items()},
            policy_overrides=payload.get("policy_overrides", {}),
        )


def _decimal(raw: str):
    from decimal import Decimal

    return Decimal(str(raw))


def load_scenarios(directory: Path | None = None) -> list[Scenario]:
    folder = directory or SCENARIO_DIR
    scenarios: list[Scenario] = []
    for path in sorted(folder.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        scenarios.append(Scenario.from_dict(payload, DEFAULT_POLICY))
    return scenarios


def get_scenario(scenario_id: str, directory: Path | None = None) -> Scenario:
    for scenario in load_scenarios(directory):
        if scenario.id == scenario_id:
            return scenario
    raise KeyError(f"unknown scenario: {scenario_id}")


__all__ = ["SCENARIO_DIR", "Scenario", "get_scenario", "load_scenarios"]
