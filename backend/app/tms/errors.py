"""TMS error types and shared helpers."""

from __future__ import annotations

import hashlib
from typing import Any

from app.tms.rules import RuleError  # re-exported for convenience


class TmsError(Exception):
    """Base error for TMS integration."""


class TmsUnavailable(TmsError):
    """TMS could not be reached or kept failing after all retries."""


class TmsNotFound(TmsError):
    def __init__(self, message: str = "not found"):
        super().__init__(message)


class TmsValidationError(TmsError):
    """A 4xx answer from the TMS. Not retryable."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message


class TmsAmbiguousWrite(TmsError):
    """The write may or may not have been applied (timeout / 5xx after sending)."""

    def __init__(self, message: str, last_status: int | None = None):
        super().__init__(message)
        self.last_status = last_status


def tenant_id_from_key(api_key: str) -> str:
    """Stable, non-reversible tenant identifier derived from a TMS API key."""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]


def canonical_json(payload: dict[str, Any]) -> str:
    import json

    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def payload_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def idempotency_key_for(tenant_id: str, awb: str, action: str, payload: dict[str, Any]) -> str:
    """Deterministic key from (tenant, awb, action, payload hash)."""
    digest = hashlib.sha256(
        f"{tenant_id}|{awb}|{action}|{payload_hash(payload)}".encode("utf-8")
    ).hexdigest()
    return f"idem_{digest[:40]}"


__all__ = [
    "RuleError",
    "TmsAmbiguousWrite",
    "TmsError",
    "TmsNotFound",
    "TmsUnavailable",
    "TmsValidationError",
    "canonical_json",
    "idempotency_key_for",
    "payload_hash",
    "tenant_id_from_key",
]
