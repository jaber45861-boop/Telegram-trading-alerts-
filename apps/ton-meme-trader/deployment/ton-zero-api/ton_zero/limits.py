"""Configurable paper-trading risk limits.

All limits are enforced server-side by the paper engine; the browser can read
them (``GET /api/v1/meta``) but cannot override them.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal

from .money import ZERO, dec


@dataclass(frozen=True)
class RiskLimits:
    max_position_usd: Decimal = Decimal("250")
    max_exposure_pct: Decimal = Decimal("0.60")
    max_open_positions: int = 8
    max_daily_loss_usd: Decimal = Decimal("100")
    max_loss_per_trade_pct: Decimal = Decimal("0.20")
    min_liquidity_usd: Decimal = Decimal("15000")
    max_slippage_bps: int = 300
    cooldown_after_losses: int = 3
    cooldown_seconds: int = 3600
    max_price_age_seconds: int = 180

    def as_dict(self) -> dict[str, object]:
        return {
            "max_position_usd": str(self.max_position_usd),
            "max_exposure_pct": str(self.max_exposure_pct),
            "max_open_positions": self.max_open_positions,
            "max_daily_loss_usd": str(self.max_daily_loss_usd),
            "max_loss_per_trade_pct": str(self.max_loss_per_trade_pct),
            "min_liquidity_usd": str(self.min_liquidity_usd),
            "max_slippage_bps": self.max_slippage_bps,
            "cooldown_after_losses": self.cooldown_after_losses,
            "cooldown_seconds": self.cooldown_seconds,
            "max_price_age_seconds": self.max_price_age_seconds,
        }

    def validate(self) -> list[str]:
        problems: list[str] = []
        if self.max_position_usd <= ZERO:
            problems.append("max_position_usd must be > 0")
        if not (ZERO < self.max_exposure_pct <= Decimal("1")):
            problems.append("max_exposure_pct must be in (0, 1]")
        if self.max_open_positions < 1:
            problems.append("max_open_positions must be >= 1")
        if self.max_slippage_bps < 0 or self.max_slippage_bps > 2000:
            problems.append("max_slippage_bps must be within 0..2000")
        if self.min_liquidity_usd < ZERO:
            problems.append("min_liquidity_usd must be >= 0")
        if self.max_price_age_seconds < 1:
            problems.append("max_price_age_seconds must be >= 1")
        return problems

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "RiskLimits":
        source = os.environ if env is None else env
        return cls(
            max_position_usd=dec(source.get("TON_ZERO_MAX_POSITION_USD"), cls.max_position_usd),
            max_exposure_pct=dec(source.get("TON_ZERO_MAX_EXPOSURE_PCT"), cls.max_exposure_pct),
            max_open_positions=int(source.get("TON_ZERO_MAX_OPEN_POSITIONS", "8") or 8),
            max_daily_loss_usd=dec(source.get("TON_ZERO_MAX_DAILY_LOSS_USD"), cls.max_daily_loss_usd),
            max_loss_per_trade_pct=dec(source.get("TON_ZERO_MAX_LOSS_PER_TRADE_PCT"), cls.max_loss_per_trade_pct),
            min_liquidity_usd=dec(source.get("TON_ZERO_MIN_LIQUIDITY_USD"), cls.min_liquidity_usd),
            max_slippage_bps=int(source.get("TON_ZERO_MAX_SLIPPAGE_BPS", "300") or 300),
            cooldown_after_losses=int(source.get("TON_ZERO_COOLDOWN_AFTER_LOSSES", "3") or 3),
            cooldown_seconds=int(source.get("TON_ZERO_COOLDOWN_SECONDS", "3600") or 3600),
            max_price_age_seconds=int(source.get("TON_ZERO_MAX_PRICE_AGE_SECONDS", "180") or 180),
        )
