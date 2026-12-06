"""Treasury policy: the deterministic contract every agent is bound to.

The policy is data, not code. It is versioned, hashed into every audit record,
and can be overridden per run (the override itself becomes an audit entry).
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

from app.domain.models import Currency


class SanctionEntry(BaseModel):
    name: str
    entity_id: str
    aliases: list[str] = Field(default_factory=list)
    regime: str = "EU-CFSP"


class Policy(BaseModel):
    version: str = "2026.12.1"
    base_currency: Currency = Currency.KRW
    fx_rates: dict[str, str] = Field(default_factory=dict)
    auto_approve_limit_base_minor: int = 25_000_000
    dual_control_limit_base_minor: int = 150_000_000
    min_cash_buffer_base_minor: int = 45_000_000
    cash_forecast_30d_base_minor: int = 268_000_000
    default_counterparty_limit_base_minor: int = 60_000_000
    counterparty_limits_base_minor: dict[str, int] = Field(default_factory=dict)
    fx_exposure_limit_pct: float = 18.0
    duplicate_window_days: int = 45
    outlier_mad_multiplier: float = 4.0
    structuring_threshold_pct: float = 0.5
    structuring_count: int = 3
    structuring_window_days: int = 7
    settlement_weekdays: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])
    hedge_cost_bps: int = 12
    hedge_tenor_days: int = 30
    min_parser_confidence: float = 0.55
    quarantine_confidence: float = 0.35
    sanctions: list[SanctionEntry] = Field(default_factory=list)
    entity_registry: dict[str, dict[str, str]] = Field(default_factory=dict)
    llm_min_confidence_for_relaxation: float = 0.8
    llm_enabled: bool = True
    llm_provider: str = "deterministic"
    llm_model: str = "ledgermind-heuristic-v1"
    llm_timeout_ms: int = 4000
    llm_max_attempts: int = 3

    def rate(self, currency: Currency | str) -> Decimal:
        code = currency.value if isinstance(currency, Currency) else currency
        raw = self.fx_rates.get(code)
        if raw is None:
            raise KeyError(f"no FX rate configured for {code}")
        return Decimal(raw)

    def counterparty_limit(self, key: str) -> int:
        from app.agents.parsing import normalize_counterparty

        normalized = normalize_counterparty(key)
        for candidate, limit in self.counterparty_limits_base_minor.items():
            if normalize_counterparty(candidate) == normalized:
                return limit
        return self.default_counterparty_limit_base_minor

    def digest(self) -> str:
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return "sha256:" + hashlib.sha256(payload.encode()).hexdigest()

    def apply_overrides(self, overrides: dict[str, Any] | None) -> "Policy":
        if not overrides:
            return self
        unknown = set(overrides) - set(Policy.model_fields)
        if unknown:
            raise ValueError(f"unknown policy override keys: {sorted(unknown)}")
        return self.model_copy(update=overrides)


DEFAULT_POLICY = Policy(
    fx_rates={"KRW": "1", "USD": "1382.50", "EUR": "1494.20", "JPY": "9.12", "GBP": "1748.30"},
    counterparty_limits_base_minor={
        "baltic freight": 45_000_000,
        "sakura logistics": 38_000_000,
        "aster cloud systems": 12_000_000,
    },
    entity_registry={
        "baltic freight": {"entity_id": "ENT-BAL-0041", "country": "EE"},
        "helios components": {"entity_id": "ENT-HEL-0117", "country": "DE"},
        "nordwind energie": {"entity_id": "ENT-NWD-0007", "country": "RU"},
        "aster cloud systems": {"entity_id": "ENT-AST-0301", "country": "US"},
        "sakura logistics": {"entity_id": "ENT-SAK-0222", "country": "JP"},
        "kestrel analytics": {"entity_id": "ENT-KES-0142", "country": "GB"},
        "orion metals": {"entity_id": "ENT-ORI-0063", "country": "FR"},
        "meridian capital": {"entity_id": "ENT-MER-0088", "country": "SG"},
        "northwind energy trading": {"entity_id": "ENT-NWX-0912", "country": "NL"},
    },
    sanctions=[
        SanctionEntry(
            name="Nordwind Energie GmbH",
            entity_id="ENT-NWD-0007",
            aliases=["Nordwind Energie", "NW Energie GmbH", "Nordwind Energie G.m.b.H."],
            regime="EU-CFSP 2026/1184",
        ),
        SanctionEntry(
            name="Volga Industrial Trust",
            entity_id="ENT-VOL-0011",
            aliases=["Volga Industrial", "VIT Trust"],
            regime="OFAC-SDN",
        ),
    ],
)
