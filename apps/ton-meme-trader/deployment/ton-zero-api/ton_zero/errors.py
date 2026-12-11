"""Typed errors shared by the TON ZERO service."""

from __future__ import annotations

from typing import Any


class TonZeroError(Exception):
    """Base class for every error the service maps to a JSON response."""

    code = "internal_error"
    status = 500

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None,
                 details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status:
            self.status = status
        self.details = details or {}


class ValidationError(TonZeroError):
    code = "validation_error"
    status = 400


class NotFoundError(TonZeroError):
    code = "not_found"
    status = 404


class ConflictError(TonZeroError):
    """Duplicate order / duplicate signal key."""

    code = "duplicate_order"
    status = 409


class AuthError(TonZeroError):
    code = "unauthorized"
    status = 401


class ForbiddenError(TonZeroError):
    code = "forbidden"
    status = 403


class LiveExecutionForbidden(ForbiddenError):
    """Raised when a payload looks like a live transaction request."""

    code = "live_execution_forbidden"


class RiskLimitError(TonZeroError):
    code = "risk_limit_reached"
    status = 422


class RateLimitedError(TonZeroError):
    code = "rate_limited"
    status = 429


class ProviderError(TonZeroError):
    """Market data provider failure. ``kind`` drives retry/caching decisions."""

    code = "provider_error"
    status = 502

    def __init__(self, message: str, *, kind: str = "unavailable", provider: str = "",
                 retry_after: float | None = None, status: int | None = None) -> None:
        super().__init__(message, status=status)
        self.kind = kind
        self.provider = provider
        self.retry_after = retry_after


class ConfigError(TonZeroError):
    code = "configuration_error"
    status = 500
