"""Hash chain: append, verify, tamper detection, persistence, Merkle math."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.audit.chain import AuditChain, GENESIS, merkle_root, sha256_hex, verify_records
from app.core.clock import Clock


def chain(tmp_path: Path | None = None) -> AuditChain:
    return AuditChain("run_test", secret=b"secret", clock=Clock(), sink=tmp_path)


def test_empty_chain_is_valid_and_has_stable_root():
    c = chain()
    verification = c.verify()
    assert verification.valid is True
    assert verification.records == 0
    assert verification.merkle_root == sha256_hex("empty")


def test_append_builds_hash_links():
    c = chain()
    first = c.append("a", "tester", {"x": 1})
    second = c.append("b", "tester", {"x": 2})
    assert first.seq == 1
    assert first.prev_hash == GENESIS
    assert second.prev_hash == first.hash
    assert c.verify().valid is True


def test_payload_tamper_is_detected():
    c = chain()
    for i in range(5):
        c.append("event", "tester", {"i": i, "amount": i * 100})
    records = c.records
    records[2].payload = {"i": 2, "amount": 999_999_999}
    verification = verify_records(records, secret=b"secret", run_id="run_test")
    assert verification.valid is False
    assert verification.first_broken_seq == 3
    assert "payload hash" in verification.reason


def test_rehashed_but_unkeyed_tamper_is_detected_by_hmac():
    c = chain()
    for i in range(3):
        c.append("event", "tester", {"i": i})
    records = c.records
    target = records[1]
    target.payload = {"i": "forged"}
    target.payload_hash = sha256_hex(__import__("app.audit.chain", fromlist=["canonical"]).canonical(target.payload))
    body = "|".join(
        [str(target.seq), target.ts.isoformat(), target.run_id, target.event_type, target.actor,
         target.payload_hash, target.prev_hash]
    )
    target.hash = sha256_hex(body)
    verification = verify_records(records, secret=b"secret", run_id="run_test")
    assert verification.valid is False
    assert "HMAC" in verification.reason


def test_sequence_gap_is_detected():
    c = chain()
    for i in range(3):
        c.append("event", "tester", {"i": i})
    records = c.records
    del records[1]
    verification = verify_records(records, secret=b"secret")
    assert verification.valid is False
    assert "sequence gap" in verification.reason


def test_wrong_secret_fails():
    c = chain()
    c.append("event", "tester", {"i": 1})
    verification = verify_records(c.records, secret=b"different")
    assert verification.valid is False
    assert "HMAC" in verification.reason


def test_checkpoint_reports_head_and_root():
    c = chain()
    for i in range(4):
        c.append("event", "tester", {"i": i})
    checkpoint = c.checkpoint()
    assert checkpoint["records"] == 4
    assert checkpoint["head_hash"] == c.records[-1].hash
    assert len(checkpoint["merkle_root"]) == 64


def test_merkle_root_handles_odd_leaf_count():
    leaves = ["a", "b", "c"]
    root = merkle_root(leaves)
    assert len(root) == 64
    assert root == merkle_root(["a", "b", "c"])
    assert root != merkle_root(["a", "b", "d"])


def test_persistence_round_trip(tmp_path: Path):
    sink = tmp_path / "audit.jsonl"
    c = AuditChain("run_persist", secret=b"secret", sink=sink)
    for i in range(3):
        c.append("event", "tester", {"i": i})
    assert sink.exists()
    loaded = AuditChain.load(sink)
    assert len(loaded) == 3
    assert verify_records(loaded, secret=b"secret", run_id="run_persist").valid is True


def test_timestamps_are_used_verbatim():
    moment = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    c = chain()
    record = c.append("event", "tester", {"x": 1}, ts=moment)
    assert record.ts == moment
    assert c.verify().valid is True
