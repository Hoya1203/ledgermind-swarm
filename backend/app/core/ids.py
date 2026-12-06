"""Deterministic identifiers, trace ids and idempotency keys."""

from __future__ import annotations

import hashlib
import secrets

_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"


def stable_id(prefix: str, *parts: object, length: int = 10) -> str:
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()
    return f"{prefix}_{digest[:length]}"


def new_run_id() -> str:
    raw = secrets.token_bytes(8)
    num = int.from_bytes(raw, "big")
    out = []
    for _ in range(13):
        num, rem = divmod(num, 32)
        out.append(_ALPHABET[rem])
    return "run_" + "".join(reversed(out))


def idempotency_key(*parts: object) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).hexdigest()


def content_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


__all__ = ["content_hash", "idempotency_key", "new_run_id", "stable_id"]
