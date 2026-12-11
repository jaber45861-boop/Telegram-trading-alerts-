"""Strategy signals: persistence, generation and watchlists (paper only)."""

from __future__ import annotations

from .history import DEFAULT_MAX_PER_TOKEN, ObservationHistory
from .models import (
    DEFAULT_REFRESH_TOKENS,
    DEFAULT_SIGNAL_TTL_SECONDS,
    DEFAULT_WATCHLIST_LIMIT,
    MAX_SIGNALS_PER_TOKEN,
    REQUIRED_SIGNAL_KEYS,
    STRATEGY_VERSION,
    MarketGate,
    build_signal_payload,
    check_market,
    dedupe_key,
    expired_status,
)
from .service import SignalService, build_service
from .store import SCHEMA_VERSION, SignalStore

__all__ = [
    "DEFAULT_MAX_PER_TOKEN",
    "DEFAULT_REFRESH_TOKENS",
    "DEFAULT_SIGNAL_TTL_SECONDS",
    "DEFAULT_WATCHLIST_LIMIT",
    "MAX_SIGNALS_PER_TOKEN",
    "MarketGate",
    "ObservationHistory",
    "REQUIRED_SIGNAL_KEYS",
    "SCHEMA_VERSION",
    "STRATEGY_VERSION",
    "SignalService",
    "SignalStore",
    "build_service",
    "build_signal_payload",
    "check_market",
    "dedupe_key",
    "expired_status",
]
