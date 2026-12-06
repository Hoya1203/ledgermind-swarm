"""Normalisation primitives: the layer where messy money becomes integers."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.agents.parsing import (
    detect_format,
    fold,
    guess_category,
    match_entity,
    normalize_counterparty,
    parse_amount,
    parse_currency,
    parse_date,
    split_documents,
)
from app.domain.policy import DEFAULT_POLICY


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("12,480.00", Decimal("12480.00")),
        ("USD 92,000", Decimal("92000")),
        ("€ 1.234,56", Decimal("1234.56")),
        ("1,234,567.89", Decimal("1234567.89")),
        ("9,950,000 KRW", Decimal("9950000")),
        ("  148 900,00  ", Decimal("148900.00")),
        ("-450.00", Decimal("-450")),
    ],
)
def test_parse_amount_locales(raw, expected):
    value, _ambiguous = parse_amount(raw)
    assert value == expected


def test_parse_amount_flags_eu_locale():
    value, ambiguous = parse_amount("12.480,00")
    assert value == Decimal("12480.00")
    assert ambiguous is True


def test_parse_amount_rejects_text():
    assert parse_amount("see attached")[0] is None


@pytest.mark.parametrize(
    "text,code",
    [
        ("EUR 12,480.00", "EUR"),
        ("₩9,900", "KRW"),
        ("$1,200", "USD"),
        ("¥1,240,000", "JPY"),
        ("12,000 원", "KRW"),
        ("GBP 8,950", "GBP"),
    ],
)
def test_parse_currency(text, code):
    assert parse_currency(text)[0] == code


def test_parse_currency_unknown():
    assert parse_currency("12 apples")[0] is None


def test_parse_date_iso():
    assert parse_date("due 2026-12-09", date(2026, 1, 1))[0] == date(2026, 12, 9)


def test_parse_date_named_month():
    assert parse_date("Dec 9, 2026", date(2026, 1, 1))[0] == date(2026, 12, 9)
    assert parse_date("09 Dec 2026", date(2026, 1, 1))[0] == date(2026, 12, 9)


def test_parse_date_day_first_is_flagged():
    parsed, ambiguous = parse_date("03/12/2026", date(2026, 1, 1))
    assert parsed == date(2026, 12, 3)
    assert ambiguous is True


def test_parse_date_unambiguous_slash():
    parsed, ambiguous = parse_date("12/25/2026", date(2026, 1, 1))
    assert parsed == date(2026, 12, 25)
    assert ambiguous is False


def test_parse_date_missing_returns_default_and_flag():
    parsed, ambiguous = parse_date("no date here", date(2026, 6, 1))
    assert parsed == date(2026, 6, 1)
    assert ambiguous is True


@pytest.mark.parametrize(
    "name,expected",
    [
        ("Baltic Freight OU", "baltic freight"),
        ("Helios Components GmbH", "helios components"),
        ("Aster Cloud Systems Inc.", "aster cloud systems"),
        ("Kestrel Analytics Ltd", "kestrel analytics"),
        ("Sakura Logistics K.K.", "sakura logistics"),
        ("Nordwind Energie GmbH", "nordwind energie"),
    ],
)
def test_normalize_counterparty_strips_legal_suffix(name, expected):
    assert normalize_counterparty(name) == expected


def test_fold_unicode_nfkc():
    assert fold("  ＳＡＫＵＲＡ   Logistics ") == "SAKURA Logistics"


def test_match_entity_exact_and_fuzzy():
    entity, score = match_entity("baltic freight", DEFAULT_POLICY)
    assert entity == "ENT-BAL-0041"
    assert score == 1.0
    entity, score = match_entity("baltic freight co", DEFAULT_POLICY)
    assert entity == "ENT-BAL-0041"
    assert score >= 0.94


def test_match_entity_unknown_is_none():
    entity, score = match_entity("nonexistent trading", DEFAULT_POLICY)
    assert entity is None
    assert score < 0.94


@pytest.mark.parametrize(
    "body,expected",
    [
        ('{"vendor": "x"}', "json"),
        ("date,vendor,amount\n2026-01-01,Acme,100", "csv"),
        ("2026-12-05 | Acme | USD 100.00 | INV-1 | memo", "pipe"),
        ("Vendor: Acme\nAmount: USD 100", "keyvalue"),
        ("", "empty"),
    ],
)
def test_detect_format(body, expected):
    assert detect_format(body) == expected


def test_split_documents_respects_separators_only():
    raw = "Vendor: A\nAmount: USD 1\n\nmemo line\n---\nVendor: B\nAmount: USD 2"
    parts = split_documents(raw)
    assert len(parts) == 2
    assert parts[1].startswith("Vendor: B")


def test_guess_category():
    assert guess_category("Ocean freight 2 containers") == "freight"
    assert guess_category("Cloud subscription renewal") == "software"
    assert guess_category("Aluminium billet") == "materials"
    assert guess_category("something else") == "general"
