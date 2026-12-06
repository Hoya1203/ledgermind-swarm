"""Typed error hierarchy. Every error carries a stable machine code."""

from __future__ import annotations


class LedgerMindError(Exception):
    code = "internal_error"
    http_status = 500

    def __init__(self, message: str, *, detail: dict | None = None):
        super().__init__(message)
        self.message = message
        self.detail = detail or {}

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "detail": self.detail}


class ValidationFailed(LedgerMindError):
    code = "validation_failed"
    http_status = 422


class NotFound(LedgerMindError):
    code = "not_found"
    http_status = 404


class RateLimited(LedgerMindError):
    code = "rate_limited"
    http_status = 429


class ProviderError(LedgerMindError):
    code = "provider_error"
    http_status = 502


class ProviderTimeout(ProviderError):
    code = "provider_timeout"
    http_status = 504


class CircuitOpen(ProviderError):
    code = "circuit_open"
    http_status = 503


class InvalidTransition(LedgerMindError):
    code = "invalid_transition"
    http_status = 409


class TransientSettlementError(LedgerMindError):
    code = "settlement_transient"
    http_status = 503


class AuditIntegrityError(LedgerMindError):
    code = "audit_integrity"
    http_status = 500


__all__ = [
    "AuditIntegrityError",
    "CircuitOpen",
    "InvalidTransition",
    "LedgerMindError",
    "NotFound",
    "ProviderError",
    "ProviderTimeout",
    "RateLimited",
    "TransientSettlementError",
    "ValidationFailed",
]
