"""Agent 1 — Parser & Normalizer.

Turns heterogeneous operational documents (JSON, CSV, pipe-delimited bank
exports, free-text invoices) into the canonical ``NormalizedTxn`` contract and
scores its own confidence. Low-confidence extractions are quarantined instead
of being guessed at: a treasury system that silently guesses is a treasury
system that silently pays the wrong party.
"""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal
from typing import Any

from app.agents.parsing import (
    detect_format,
    guess_category,
    match_entity,
    normalize_counterparty,
    parse_amount,
    parse_currency,
    parse_date,
    split_documents,
)
from app.core.ids import stable_id
from app.core.money import convert_to_base, to_minor
from app.domain.models import (
    Currency,
    Direction,
    NormalizedTxn,
    QuarantinedDoc,
    RawDocument,
)
from app.domain.policy import Policy

FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "counterparty": ("vendor", "supplier", "payee", "beneficiary", "counterparty", "from", "merchant"),
    "reference": (
        "invoice",
        "invoice_no",
        "invoice_number",
        "invoice_ref",
        "invoice_id",
        "ref",
        "reference",
        "po",
        "document",
    ),
    "amount": ("total", "amount", "gross", "value", "due", "total_due", "net"),
    "currency": ("currency", "ccy"),
    "date": ("date", "issued", "invoice_date", "due_date", "value_date", "booked"),
}

LABEL_PATTERNS: dict[str, re.Pattern[str]] = {
    "counterparty": re.compile(
        r"(?im)^[ \t]*(?:vendor|supplier|payee|beneficiary|counterparty|from|merchant)"
        r"[ \t]*[:\-][ \t]*(.+?)[ \t]*$"
    ),
    "reference": re.compile(
        r"(?m)\b(?i:invoice|reference|ref|po|document)[ \t]*(?i:no\.?|number|#)?[ \t]*"
        r"[:#\-]?[ \t]*([A-Z0-9][A-Z0-9][A-Z0-9\-_/]{1,})\b"
    ),
    "amount": re.compile(
        r"(?im)^[ \t]*(?:total due|amount due|total|amount|gross|value|due)[ \t]*[:\-]?[ \t]*"
        r"((?:[A-Z]{3}[ \t]*)?[₩$€¥£]?[ \t]*-?\d[\d.,' ]*\d|[₩$€¥£][ \t]*\d[\d.,]*)"
        r"[ \t]*([A-Z]{3})?[ \t]*$"
    ),
    "date": re.compile(
        r"(?im)^[ \t]*(?:date|issued|invoice date|due date|value date|booked)[ \t]*[:\-]?[ \t]*"
        r"(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/.]\d{1,2}[/.]\d{4}|"
        r"[A-Za-z]{3,9}\.?[ \t]*\d{1,2},?[ \t]*\d{4})[ \t]*$"
    ),
    "direction": re.compile(r"(?i)\b(credit note|refund|reimbursement|inbound|receipt)\b"),
}

PENALTIES = {
    "missing_amount": 0.55,
    "missing_counterparty": 0.30,
    "missing_reference": 0.10,
    "missing_date": 0.12,
    "ambiguous_date": 0.05,
    "ambiguous_number": 0.06,
    "unknown_currency": 0.22,
    "unregistered_entity": 0.06,
    "unknown_format": 0.10,
}


class ParserAgent:
    name = "parser"
    version = "1.4.0"

    def __init__(self, policy: Policy):
        self.policy = policy

    def parse(self, documents: list[RawDocument], today: date) -> dict[str, Any]:
        txns: list[NormalizedTxn] = []
        quarantined: list[QuarantinedDoc] = []
        formats: dict[str, int] = {}
        for doc in documents:
            blocks = split_documents(doc.body) or [doc.body]
            for index, block in enumerate(blocks):
                doc_id = doc.doc_id if len(blocks) == 1 else f"{doc.doc_id}#{index + 1}"
                native = detect_format(block)
                formats[native] = formats.get(native, 0) + 1
                try:
                    entries = self._extract_many(block, native)
                except Exception as exc:  # malformed document must never kill a batch
                    quarantined.append(
                        QuarantinedDoc(
                            doc_id=doc_id,
                            reason=f"unparseable document: {type(exc).__name__}",
                            confidence=0.0,
                            excerpt=block[:160],
                        )
                    )
                    continue
                for row_index, fields in enumerate(entries):
                    row_id = doc_id if len(entries) == 1 else f"{doc_id}-{row_index + 1:02d}"
                    if not fields.get("amount_raw") and not fields.get("counterparty_raw"):
                        quarantined.append(
                            QuarantinedDoc(
                                doc_id=row_id,
                                reason="no monetary payload detected",
                                confidence=0.1,
                                excerpt=block[:160],
                            )
                        )
                        continue
                    txn, confidence, issues = self._normalize(
                        fields, row_id, block, native, today
                    )
                    if confidence < self.policy.quarantine_confidence:
                        quarantined.append(
                            QuarantinedDoc(
                                doc_id=row_id,
                                reason="confidence below quarantine threshold ("
                                f"{confidence:.2f} < {self.policy.quarantine_confidence})",
                                confidence=round(confidence, 3),
                                excerpt=block[:160],
                            )
                        )
                        continue
                    txns.append(txn)
        return {
            "transactions": txns,
            "quarantined": quarantined,
            "formats": formats,
            "documents": len(documents),
        }

    # ------------------------------------------------------------------ extract
    def _extract_many(self, block: str, native: str) -> list[dict[str, Any]]:
        if native == "json":
            return self._from_json(json.loads(block))
        if native == "csv":
            return self._from_csv(block)
        if native == "pipe":
            return self._from_pipe(block)
        if native == "empty":
            return [{}]
        return [self._from_text(block)]

    def _from_json(self, payload: Any) -> list[dict[str, Any]]:
        objects = payload if isinstance(payload, list) else [payload]
        out: list[dict[str, Any]] = []
        for obj in objects:
            if not isinstance(obj, dict):
                raise ValueError("json document is not an object")
            lowered = {str(k).lower().replace(" ", "_"): v for k, v in obj.items()}
            fields: dict[str, Any] = {"native_format": "json"}
            for canonical, aliases in FIELD_ALIASES.items():
                for alias in aliases:
                    if alias in lowered:
                        fields[f"{canonical}_raw"] = str(lowered[alias])
                        break
            fields["counterparty_raw"] = fields.get("counterparty_raw") or str(
                lowered.get("name", "")
            )
            fields["description"] = str(lowered.get("description") or lowered.get("memo") or "")
            out.append(fields)
        return out or [{}]

    def _from_csv(self, block: str) -> list[dict[str, Any]]:
        lines = [ln for ln in block.strip().splitlines() if ln.strip()]
        header = [h.strip().lower().replace(" ", "_") for h in lines[0].split(",")]
        records: list[dict[str, Any]] = []
        for line in lines[1:]:
            cells = [c.strip().strip('"') for c in line.split(",")]
            record = dict(zip(header, cells, strict=False))
            fields: dict[str, Any] = {"native_format": "csv"}
            for canonical, aliases in FIELD_ALIASES.items():
                for alias in aliases:
                    if alias in record:
                        fields[f"{canonical}_raw"] = record[alias]
                        break
            fields["description"] = record.get("description", record.get("memo", ""))
            records.append(fields)
        return records

    def _from_pipe(self, block: str) -> list[dict[str, Any]]:
        lines = [ln for ln in block.strip().splitlines() if ln.strip()]
        cells: list[str] = []
        for line in lines[-1:]:
            cells = [c.strip() for c in line.split("|") if c.strip()]
        fields: dict[str, Any] = {"native_format": "pipe"}
        for cell in cells:
            if re.match(r"^(20\d{2}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/20\d{2})$", cell):
                fields.setdefault("date_raw", cell)
            elif re.search(r"(?i)\b(KRW|USD|EUR|JPY|GBP)\b|[₩$€¥£]", cell) and re.search(r"\d", cell):
                fields.setdefault("amount_raw", cell)
            elif re.fullmatch(r"[A-Z0-9][A-Z0-9\-_/]{3,}", cell) and re.search(r"\d", cell):
                fields.setdefault("reference_raw", cell)
            elif not fields.get("counterparty_raw") and re.search(r"[A-Za-z]{3}", cell):
                fields["counterparty_raw"] = cell
            else:
                fields["description"] = (fields.get("description", "") + " " + cell).strip()
        return [fields]

    def _from_text(self, block: str) -> dict[str, Any]:
        fields: dict[str, Any] = {"native_format": "keyvalue" if ":" in block else "freeform"}
        for canonical, pattern in LABEL_PATTERNS.items():
            if canonical == "direction":
                continue
            match = pattern.search(block)
            if match:
                value = match.group(1).strip()
                if canonical == "amount" and match.lastindex and match.lastindex >= 2:
                    trailing = match.group(2)
                    if trailing:
                        value = f"{value} {trailing}"
                fields[f"{canonical}_raw"] = value
        # Free-form fallback: any currency-prefixed token is the amount.
        if not fields.get("amount_raw"):
            money = re.search(r"(?:KRW|USD|EUR|JPY|GBP)\s*[\d][\d.,]*|[₩$€¥£]\s*[\d][\d.,]*", block)
            if money:
                fields["amount_raw"] = money.group(0)
        if not fields.get("counterparty_raw"):
            for line in block.splitlines():
                cleaned = line.strip(" -*")
                if not cleaned or ":" in cleaned:
                    continue
                if re.search(r"(?i)\b(gmbh|ltd|inc|llc|kk|ou|sarl|corp|plc|bv|ag)\b\.?", cleaned):
                    fields["counterparty_raw"] = cleaned
                    break
        fields["description"] = block[:400]
        return fields

    # ---------------------------------------------------------------- normalize
    def _normalize(
        self,
        fields: dict[str, Any],
        doc_id: str,
        block: str,
        native: str,
        today: date,
    ) -> tuple[NormalizedTxn, float, list[str]]:
        issues: list[str] = []
        confidence = 1.0
        description = fields.get("description", "")

        counterparty_raw = str(fields.get("counterparty_raw") or "").strip()
        if not counterparty_raw:
            confidence -= PENALTIES["missing_counterparty"]
            issues.append("counterparty_missing")
            counterparty_raw = "UNIDENTIFIED COUNTERPARTY"
        counterparty_key = normalize_counterparty(counterparty_raw)
        entity_id, match_score = match_entity(counterparty_key, self.policy)
        if entity_id is None:
            confidence -= PENALTIES["unregistered_entity"]
            issues.append("entity_not_in_registry")

        amount_raw = str(fields.get("amount_raw") or "").strip()
        amount, ambiguous_number = parse_amount(amount_raw)
        if amount is None:
            confidence -= PENALTIES["missing_amount"]
            issues.append("amount_missing")
            amount = Decimal("0")
        elif ambiguous_number:
            confidence -= PENALTIES["ambiguous_number"]
            issues.append("ambiguous_number_locale")
        if amount < 0:
            issues.append("negative_amount")

        currency_code, _ = parse_currency(
            f"{fields.get('currency_raw', '')} {amount_raw} {description[:120]}"
        )
        if not currency_code:
            if re.search(r"(?i)\b(krw|원|₩)\b", block):
                currency_code = "KRW"
            else:
                currency_code = Currency.KRW.value
                confidence -= PENALTIES["unknown_currency"]
                issues.append("currency_defaulted_to_base")

        date_raw = str(fields.get("date_raw") or "")
        occurred, ambiguous_date = parse_date(f"{date_raw} {description[:80]}", today)
        if not date_raw:
            confidence -= PENALTIES["missing_date"]
            issues.append("date_missing")
        elif ambiguous_date:
            confidence -= PENALTIES["ambiguous_date"]
            issues.append("ambiguous_date_format")

        reference = str(fields.get("reference_raw") or "").strip()
        if not reference:
            confidence -= PENALTIES["missing_reference"]
            issues.append("reference_missing")
            reference = f"NOREF-{stable_id('r', doc_id, length=6).split('_')[1]}"

        direction = Direction.INFLOW if LABEL_PATTERNS["direction"].search(
            f"{description} {counterparty_raw}"
        ) else Direction.OUTFLOW

        fx_rate: Decimal
        try:
            fx_rate = self.policy.rate(currency_code)
        except KeyError:
            fx_rate = Decimal("1")
            issues.append("fx_rate_missing_base_fallback")
            confidence -= 0.1

        amount_minor = to_minor(abs(amount), currency_code)
        amount_base = convert_to_base(amount_minor, currency_code, fx_rate)

        value_on = self._next_settlement_day(
            occurred if not date_raw else occurred, self.policy
        )

        confidence = max(0.0, min(1.0, confidence))
        if native in ("freeform", "unknown"):
            confidence = max(0.0, confidence - PENALTIES["unknown_format"])

        txn = NormalizedTxn(
            txn_id=stable_id("txn", doc_id, counterparty_key, amount_raw, reference),
            doc_id=doc_id,
            occurred_on=occurred,
            value_on=value_on,
            counterparty_raw=counterparty_raw,
            counterparty_key=counterparty_key,
            counterparty_entity_id=entity_id,
            direction=direction,
            amount_minor=amount_minor,
            currency=Currency(currency_code),
            amount_base_minor=amount_base,
            fx_rate=str(fx_rate),
            reference=reference,
            category=guess_category(f"{description} {counterparty_raw}"),
            confidence=round(confidence, 3),
            issues=issues,
            raw_excerpt=block.strip()[:280],
            native_format=native,
        )
        if match_score < 1.0 and entity_id:
            txn.issues.append("entity_fuzzy_match")
        return txn, confidence, issues

    @staticmethod
    def _next_settlement_day(day: date, policy: Policy) -> date:
        from datetime import timedelta

        probe = day
        for _ in range(7):
            if probe.weekday() in policy.settlement_weekdays:
                return probe
            probe += timedelta(days=1)
        return day


__all__ = ["FIELD_ALIASES", "PENALTIES", "ParserAgent"]
