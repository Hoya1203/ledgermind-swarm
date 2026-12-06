"""Parser agent: contract fidelity, confidence scoring, quarantine behaviour."""

from __future__ import annotations

from datetime import date

import pytest

from app.agents.parser_agent import ParserAgent
from app.core.money import format_money
from app.domain.models import Direction, RawDocument
from app.domain.policy import DEFAULT_POLICY
from app.domain.scenarios import get_scenario

TODAY = date(2026, 12, 6)


@pytest.fixture
def agent():
    return ParserAgent(DEFAULT_POLICY)


def test_quarter_close_batch_shapes(agent):
    scenario = get_scenario("quarter-close")
    result = agent.parse(scenario.documents, TODAY)
    assert len(result["transactions"]) == 12
    assert len(result["quarantined"]) == 2
    assert result["formats"]["json"] >= 3
    assert result["formats"]["csv"] >= 1


def test_json_document_fields(agent):
    doc = RawDocument(
        doc_id="D1",
        body='{"vendor":"Baltic Freight OU","invoice_no":"INV-BF-8841","amount":"16,400.00",'
        '"currency":"EUR","date":"2026-12-04","description":"Ocean freight"}',
    )
    result = agent.parse([doc], TODAY)
    txn = result["transactions"][0]
    assert txn.currency.value == "EUR"
    assert txn.amount_minor == 1_640_000
    assert txn.reference == "INV-BF-8841"
    assert txn.counterparty_entity_id == "ENT-BAL-0041"
    assert txn.confidence == pytest.approx(1.0, abs=0.06)
    assert txn.amount_base_minor == int(16_400 * 1494.20)


def test_multi_row_csv_becomes_multiple_transactions(agent):
    doc = RawDocument(
        doc_id="D2",
        body="date,vendor,amount,currency,invoice_ref,description\n"
        "2026-12-02,Kestrel Analytics Ltd,8950,GBP,KA-3310,analytics\n"
        "2026-12-04,Kestrel Analytics Ltd,8950,GBP,KA-3311,analytics",
    )
    result = agent.parse([doc], TODAY)
    assert len(result["transactions"]) == 2
    assert {t.reference for t in result["transactions"]} == {"KA-3310", "KA-3311"}
    assert all(t.currency.value == "GBP" for t in result["transactions"])


def test_single_line_pipe_bank_feed(agent):
    doc = RawDocument(
        doc_id="D3", body="2026-12-05 | Nordwind Energie GmbH | USD 92,000.00 | INV-NW-4410 | Energy"
    )
    txn = agent.parse([doc], TODAY)["transactions"][0]
    assert txn.native_format == "pipe"
    assert txn.counterparty_key == "nordwind energie"
    assert txn.reference == "INV-NW-4410"
    assert txn.amount_minor == 9_200_000


def test_value_date_moves_off_weekend(agent):
    doc = RawDocument(
        doc_id="D4",
        body="{\"vendor\":\"Sakura Logistics KK\",\"invoice_no\":\"X-1\",\"amount\":\"1000\","
        '"currency":"JPY","date":"2026-12-06","description":"delivery"}',
    )
    txn = agent.parse([doc], TODAY)["transactions"][0]
    assert txn.occurred_on == date(2026, 12, 6)
    assert txn.value_on == date(2026, 12, 7)  # Sunday -> Monday


def test_truncated_json_is_quarantined_not_crashed(agent):
    doc = RawDocument(doc_id="D5", body='{"vendor": "Broken GmbH", "amount": ')
    result = agent.parse([doc], TODAY)
    assert result["transactions"] == []
    assert "unparseable" in result["quarantined"][0].reason


def test_document_without_money_is_quarantined(agent):
    doc = RawDocument(doc_id="D6", body="Batch control total: see attached statement.")
    result = agent.parse([doc], TODAY)
    assert result["quarantined"][0].reason == "no monetary payload detected"


def test_unidentified_beneficiary_lowers_confidence(agent):
    doc = RawDocument(
        doc_id="D7",
        body="PAYMENT CONFIRMATION\nAmount: USD 6,750.00\nDate: 2026-12-03\nBeneficiary redacted",
    )
    txn = agent.parse([doc], TODAY)["transactions"][0]
    assert "counterparty_missing" in txn.issues
    assert txn.confidence < DEFAULT_POLICY.min_parser_confidence
    assert txn.confidence >= DEFAULT_POLICY.quarantine_confidence


def test_inflow_detected_from_description(agent):
    doc = RawDocument(
        doc_id="D8",
        body='{"vendor":"Meridian Capital Pte Ltd","reference":"RF-1","amount":"45000",'
        '"currency":"USD","date":"2026-12-03","description":"Refund of overpayment"}',
    )
    txn = agent.parse([doc], TODAY)["transactions"][0]
    assert txn.direction is Direction.INFLOW


def test_negative_amount_kept_as_absolute_with_issue(agent):
    doc = RawDocument(
        doc_id="D9",
        body='{"vendor":"Baltic Freight OU","invoice_no":"CN-1","amount":"-1200.00",'
        '"currency":"EUR","date":"2026-12-04","description":"credit note"}',
    )
    txn = agent.parse([doc], TODAY)["transactions"][0]
    assert txn.amount_minor == 120_000
    assert "negative_amount" in txn.issues


def test_fx_conversion_uses_policy_rate(agent):
    doc = RawDocument(
        doc_id="D10",
        body='{"vendor":"Aster Cloud Systems Inc","invoice_no":"A-1","amount":"100.00",'
        '"currency":"USD","date":"2026-12-04","description":"cloud"}',
    )
    txn = agent.parse([doc], TODAY)["transactions"][0]
    assert txn.fx_rate == "1382.50"
    assert txn.amount_base_minor == 138_250


def test_ids_are_stable_across_replays(agent):
    doc = RawDocument(
        doc_id="D11",
        body="Vendor: Baltic Freight OU\nInvoice No: INV-BF-8841\nTotal Due: EUR 16,400.00\n"
        "Invoice Date: 2026-12-04\nDescription: Ocean freight",
    )
    first = agent.parse([doc], TODAY)["transactions"][0]
    second = agent.parse([doc], TODAY)["transactions"][0]
    assert first.txn_id == second.txn_id
    assert first.model_dump() == second.model_dump()


def test_money_formatting():
    assert format_money(1_640_000, "EUR") == "16,400.00 EUR"
    assert format_money(1_240_000, "JPY") == "1,240,000 JPY"
