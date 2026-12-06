"""Append-only hash-chained audit log with Merkle checkpoints.

Guarantees the design leans on:

* Each record commits to the previous record's hash, so mutating *any* earlier
  payload invalidates every later record (tamper-evident, not tamper-proof).
* A per-run Merkle root summarises all leaf hashes into one 32-byte value that
  can be exported to an external system (WORM bucket, notarisation service).
* An HMAC keyed by the run secret binds the chain to this deployment, which
  catches naive re-forging of the chain without the key.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from app.core.clock import Clock
from app.domain.models import AuditRecord, ChainVerification

GENESIS = "0" * 64


def canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def merkle_root(leaves: Iterable[str]) -> str:
    level = [leaf for leaf in leaves]
    if not level:
        return sha256_hex("empty")
    while len(level) > 1:
        if len(level) % 2 == 1:
            level.append(level[-1])
        level = [sha256_hex(level[i] + level[i + 1]) for i in range(0, len(level), 2)]
    return level[0]


class AuditChain:
    def __init__(
        self,
        run_id: str,
        *,
        secret: bytes | None = None,
        clock: Clock | None = None,
        sink: Path | None = None,
    ):
        self.run_id = run_id
        self.secret = secret or b"ledgermind-dev-secret"
        self.clock = clock or Clock()
        self.sink = sink
        self._records: list[AuditRecord] = []
        if sink is not None:
            sink.parent.mkdir(parents=True, exist_ok=True)
            sink.write_text("", encoding="utf-8")

    # -------------------------------------------------------------- writing
    def append(
        self,
        event_type: str,
        actor: str,
        payload: dict[str, Any],
        *,
        ts: datetime | None = None,
    ) -> AuditRecord:
        seq = len(self._records) + 1
        prev_hash = self._records[-1].hash if self._records else GENESIS
        moment_dt = ts or self.clock.now()
        moment = moment_dt.isoformat()
        payload_hash = sha256_hex(canonical(payload))
        body = "|".join([str(seq), moment, self.run_id, event_type, actor, payload_hash, prev_hash])
        record_hash = sha256_hex(body)
        mac = hmac.new(self.secret, record_hash.encode(), hashlib.sha256).hexdigest()
        record = AuditRecord(
            seq=seq,
            ts=moment_dt,
            run_id=self.run_id,
            event_type=event_type,
            actor=actor,
            payload=payload,
            payload_hash=payload_hash,
            prev_hash=prev_hash,
            hash=record_hash,
            hmac=mac,
        )
        self._records.append(record)
        if self.sink is not None:
            with self.sink.open("a", encoding="utf-8") as handle:
                handle.write(canonical(record.model_dump(mode="json")) + "\n")
        return record

    # -------------------------------------------------------------- reading
    @property
    def records(self) -> list[AuditRecord]:
        return list(self._records)

    def leaf_hashes(self) -> list[str]:
        return [r.hash for r in self._records]

    def checkpoint(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "records": len(self._records),
            "merkle_root": merkle_root(self.leaf_hashes()),
            "head_hash": self._records[-1].hash if self._records else GENESIS,
            "attested_at": self.clock.now().isoformat(),
        }

    # ---------------------------------------------------------- verification
    def verify(self) -> ChainVerification:
        return verify_records(self._records, secret=self.secret, run_id=self.run_id)

    @staticmethod
    def load(path: Path) -> list[AuditRecord]:
        return [
            AuditRecord.model_validate(json.loads(line))
            for line in Path(path).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]


def verify_records(
    records: list[AuditRecord], *, secret: bytes, run_id: str | None = None
) -> ChainVerification:
    prev = GENESIS
    expected_seq = 1
    for record in records:
        if record.seq != expected_seq:
            return ChainVerification(
                valid=False,
                records=len(records),
                first_broken_seq=record.seq,
                reason=f"sequence gap: expected {expected_seq}, found {record.seq}",
                merkle_root=merkle_root([r.hash for r in records]),
            )
        if record.prev_hash != prev:
            return ChainVerification(
                valid=False,
                records=len(records),
                first_broken_seq=record.seq,
                reason="previous-hash link does not match",
                merkle_root=merkle_root([r.hash for r in records]),
            )
        if run_id and record.run_id != run_id:
            return ChainVerification(
                valid=False,
                records=len(records),
                first_broken_seq=record.seq,
                reason=f"record belongs to {record.run_id}, expected {run_id}",
                merkle_root=merkle_root([r.hash for r in records]),
            )
        recomputed_payload = sha256_hex(canonical(record.payload))
        if recomputed_payload != record.payload_hash:
            return ChainVerification(
                valid=False,
                records=len(records),
                first_broken_seq=record.seq,
                reason="payload hash mismatch — record was modified",
                merkle_root=merkle_root([r.hash for r in records]),
            )
        body = "|".join(
            [
                str(record.seq),
                record.ts.isoformat(),
                record.run_id,
                record.event_type,
                record.actor,
                record.payload_hash,
                record.prev_hash,
            ]
        )
        if sha256_hex(body) != record.hash:
            return ChainVerification(
                valid=False,
                records=len(records),
                first_broken_seq=record.seq,
                reason="record hash mismatch — hash chain re-forged without payload change",
                merkle_root=merkle_root([r.hash for r in records]),
            )
        expected_mac = hmac.new(secret, record.hash.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_mac, record.hmac):
            return ChainVerification(
                valid=False,
                records=len(records),
                first_broken_seq=record.seq,
                reason="HMAC mismatch — chain was re-forged without the run secret",
                merkle_root=merkle_root([r.hash for r in records]),
            )
        prev = record.hash
        expected_seq += 1
    return ChainVerification(
        valid=True,
        records=len(records),
        reason="all records verified",
        merkle_root=merkle_root([r.hash for r in records]),
    )


__all__ = ["AuditChain", "GENESIS", "canonical", "merkle_root", "sha256_hex", "verify_records"]
