"""Scheduler configuration (environment first, CLI overrides second)."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from typing import Any

from ..signals.models import DEFAULT_SIGNAL_TTL_SECONDS, DEFAULT_WATCHLIST_LIMIT


@dataclass(frozen=True)
class SchedulerConfig:
    interval_seconds: float = 60.0
    concurrency: int = 4
    max_tokens_per_run: int = 25
    provider_rate_limit_per_minute: int = 60
    fetch_retries: int = 2
    backoff_seconds: float = 1.0
    max_backoff_seconds: float = 8.0
    signal_ttl_seconds: int = DEFAULT_SIGNAL_TTL_SECONDS
    watchlist_limit: int = DEFAULT_WATCHLIST_LIMIT

    # ------------------------------------------------------------------ helpers

    def as_dict(self) -> dict[str, Any]:
        return {
            "interval_seconds": self.interval_seconds,
            "concurrency": self.concurrency,
            "max_tokens_per_run": self.max_tokens_per_run,
            "provider_rate_limit_per_minute": self.provider_rate_limit_per_minute,
            "fetch_retries": self.fetch_retries,
            "backoff_seconds": self.backoff_seconds,
            "max_backoff_seconds": self.max_backoff_seconds,
            "signal_ttl_seconds": self.signal_ttl_seconds,
            "watchlist_limit": self.watchlist_limit,
        }

    def validate(self) -> list[str]:
        problems: list[str] = []
        if not (0 < float(self.interval_seconds) <= 86_400):
            problems.append("TON_ZERO_AGENT_INTERVAL must be within (0, 86400] seconds")
        if not (1 <= int(self.concurrency) <= 32):
            problems.append("TON_ZERO_AGENT_CONCURRENCY must be within 1..32")
        if not (1 <= int(self.max_tokens_per_run) <= 500):
            problems.append("TON_ZERO_AGENT_MAX_TOKENS must be within 1..500")
        if not (1 <= int(self.provider_rate_limit_per_minute) <= 6000):
            problems.append("TON_ZERO_AGENT_PROVIDER_RATE_LIMIT must be within 1..6000")
        if not (0 <= int(self.fetch_retries) <= 5):
            problems.append("TON_ZERO_AGENT_RETRIES must be within 0..5")
        if float(self.backoff_seconds) < 0:
            problems.append("TON_ZERO_AGENT_BACKOFF must be >= 0")
        if float(self.max_backoff_seconds) < float(self.backoff_seconds):
            problems.append("TON_ZERO_AGENT_MAX_BACKOFF must be >= TON_ZERO_AGENT_BACKOFF")
        if not (60 <= int(self.signal_ttl_seconds) <= 86_400):
            problems.append("TON_ZERO_AGENT_SIGNAL_TTL must be within 60..86400 seconds")
        if not (1 <= int(self.watchlist_limit) <= 500):
            problems.append("TON_ZERO_AGENT_MAX_WATCHLIST must be within 1..500")
        return problems

    def with_overrides(self, **overrides: Any) -> "SchedulerConfig":
        clean = {key: value for key, value in overrides.items() if value is not None}
        return replace(self, **clean)

    # ------------------------------------------------------------------ factory

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "SchedulerConfig":
        source = dict(os.environ) if env is None else env

        def _int(name: str, default: int) -> int:
            try:
                return int(str(source.get(name, default)).strip())
            except (TypeError, ValueError):
                return default

        def _float(name: str, default: float) -> float:
            try:
                return float(str(source.get(name, default)).strip())
            except (TypeError, ValueError):
                return default

        return cls(
            interval_seconds=_float("TON_ZERO_AGENT_INTERVAL", cls.interval_seconds),
            concurrency=_int("TON_ZERO_AGENT_CONCURRENCY", cls.concurrency),
            max_tokens_per_run=_int("TON_ZERO_AGENT_MAX_TOKENS", cls.max_tokens_per_run),
            provider_rate_limit_per_minute=_int(
                "TON_ZERO_AGENT_PROVIDER_RATE_LIMIT", cls.provider_rate_limit_per_minute
            ),
            fetch_retries=_int("TON_ZERO_AGENT_RETRIES", cls.fetch_retries),
            backoff_seconds=_float("TON_ZERO_AGENT_BACKOFF", cls.backoff_seconds),
            max_backoff_seconds=_float("TON_ZERO_AGENT_MAX_BACKOFF", cls.max_backoff_seconds),
            signal_ttl_seconds=_int("TON_ZERO_AGENT_SIGNAL_TTL", cls.signal_ttl_seconds),
            watchlist_limit=_int("TON_ZERO_AGENT_MAX_WATCHLIST", cls.watchlist_limit),
        )
