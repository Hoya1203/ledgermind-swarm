"""Guardrails: the wall between model output and money movement.

Every model payload is validated against (a) the stage schema, (b) the
deterministic result it is allowed to comment on. Any violation rejects the
*entire* payload — we never partially apply a model's advice.
"""

from __future__ import annotations

from typing import Any

from app.domain.models import Disposition, Severity

ALLOWED_RISK = {"low": 0, "medium": 1, "high": 2, "critical": 3}
ALLOWED_SEVERITY = {s.value: s.rank for s in Severity}


class GuardrailViolation(Exception):
    def __init__(self, message: str):
        # Keep ``message`` on the args list (Exception.__init__) so that naive
        # callers can still read it as a plain string.
        super().__init__(message)
        self.message = message


def _require(cond: bool, message: str) -> None:
    if not cond:
        raise GuardrailViolation(message)


def validate_parser(payload: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    _require(isinstance(payload.get("narrative"), str) and payload["narrative"].strip() != "",
             "narrative must be a non-empty string")
    _require(len(payload["narrative"]) <= 1200, "narrative exceeds 1200 characters")
    known_docs = {q["doc_id"] for q in facts.get("quarantined", [])}
    notes = payload.get("quarantine_notes", [])
    _require(isinstance(notes, list), "quarantine_notes must be a list")
    for note in notes:
        _require(isinstance(note, dict), "quarantine note must be an object")
        _require(note.get("doc_id") in known_docs, f"unknown doc_id in quarantine note: {note.get('doc_id')}")
    return {"narrative": payload["narrative"], "quarantine_notes": notes}


def validate_guard(payload: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    _require(payload.get("risk_level") in ALLOWED_RISK, "risk_level must be low|medium|high|critical")
    _require(isinstance(payload.get("narrative"), str) and payload["narrative"].strip() != "",
             "narrative must be a non-empty string")
    floor = facts["counts"]
    floor_level = "critical" if floor.get("critical") else "high" if floor.get("high") else (
        "medium" if floor.get("medium") else "low"
    )
    _require(
        ALLOWED_RISK[payload["risk_level"]] >= ALLOWED_RISK[floor_level],
        f"risk_level '{payload['risk_level']}' is below the deterministic floor '{floor_level}'",
    )
    known_txns = {t["txn_id"] for t in facts.get("transactions", [])}
    flags = payload.get("flags", [])
    _require(isinstance(flags, list), "flags must be a list")
    severity_of = {f["txn_id"]: f["severity"] for f in facts.get("findings", []) if f.get("txn_id")}
    hard_txns = {f["txn_id"] for f in facts.get("findings", []) if f.get("hard") and f.get("txn_id")}
    for flag in flags:
        _require(isinstance(flag, dict), "flag must be an object")
        _require(flag.get("txn_id") in known_txns, f"unknown txn_id in flag: {flag.get('txn_id')}")
        _require(flag.get("severity") in ALLOWED_SEVERITY, "flag severity invalid")
        current = severity_of.get(flag["txn_id"], 0)
        _require(
            ALLOWED_SEVERITY[flag["severity"]] >= ALLOWED_SEVERITY.get(current, 0),
            f"flag would downgrade severity of {flag['txn_id']}",
        )
        if flag["txn_id"] in hard_txns:
            _require(
                ALLOWED_SEVERITY[flag["severity"]] >= Severity.CRITICAL.rank,
                f"hard finding on {flag['txn_id']} cannot be anything but critical",
            )
    return {"risk_level": payload["risk_level"], "narrative": payload["narrative"], "flags": flags}


def validate_treasury(payload: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    _require(isinstance(payload.get("narrative"), str) and payload["narrative"].strip() != "",
             "narrative must be a non-empty string")
    hedge_currencies = payload.get("hedge_currencies", [])
    allowed_hedges = {h["currency"] for h in facts.get("hedges", [])}
    _require(allowed_hedges.issuperset(hedge_currencies),
             "hedge_currencies contains a currency the engine did not flag")
    dispositions = {d["txn_id"]: d["disposition"] for d in facts.get("decisions", [])}
    defer = payload.get("defer", [])
    _require(isinstance(defer, list), "defer must be a list")
    for txn_id in defer:
        _require(txn_id in dispositions, f"unknown txn_id in defer: {txn_id}")
        _require(
            Disposition(dispositions[txn_id]) is Disposition.APPROVE,
            f"defer references {txn_id} which is {dispositions[txn_id]}, not approved",
        )
    return {"narrative": payload["narrative"], "hedge_currencies": hedge_currencies, "defer": defer}


def validate_audit(payload: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    _require(isinstance(payload.get("narrative"), str) and payload["narrative"].strip() != "",
             "narrative must be a non-empty string")
    _require(len(payload["narrative"]) <= 1200, "narrative exceeds 1200 characters")
    forbidden = ("verified signature", "notarized", "certified by a regulator")
    lowered = payload["narrative"].lower()
    _require(not any(term in lowered for term in forbidden),
             "narrative claims an attestation the system does not perform")
    return {"narrative": payload["narrative"]}


VALIDATORS = {
    "parser": validate_parser,
    "guard": validate_guard,
    "treasury": validate_treasury,
    "audit": validate_audit,
}

__all__ = [
    "ALLOWED_RISK",
    "ALLOWED_SEVERITY",
    "GuardrailViolation",
    "VALIDATORS",
    "validate_audit",
    "validate_guard",
    "validate_parser",
    "validate_treasury",
]
