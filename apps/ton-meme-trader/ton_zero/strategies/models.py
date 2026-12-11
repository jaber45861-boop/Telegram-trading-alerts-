"""Signal models shared by every TON ZERO strategy.

A strategy never trades. It returns a ``Signal`` that explains *why* it fired,
what would invalidate it and how confident it is. Execution stays in
``ton_zero.paper``, which only ever simulates.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Mapping

from ..market.models import PairSnapshot
from ..money import ZERO, dec
from ..risk.engine import RiskAssessment

STRATEGY_IDS = (
    "momentum",
    "volume_breakout",
    "liquidity_growth",
    "pressure",
    "reversal",
)

#: Below this many observations a strategy has nothing honest to say.
MIN_HISTORY = 3

#: Statuses that must block a new paper entry.
BLOCKING_STATUSES = frozenset({"HIGH_RISK", "LOW_CONFIDENCE"})

DISCLAIMER = (
    "إشارة استراتيجية آلية على بيانات سوق مرصودة، وليست توصية استثمارية ولا ضماناً للربح. "
    "التنفيذ تجريبي على الورق فقط."
)


@dataclass(frozen=True)
class Reason:
    code: str
    detail: str
    weight: int
    kind: str  # "positive" | "risk" | "note"
    evidence: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "detail": self.detail,
            "weight": self.weight,
            "kind": self.kind,
            "evidence": dict(self.evidence),
        }


@dataclass(frozen=True)
class Signal:
    strategy_id: str
    label: str
    side: str  # "buy" | "sell"
    strength: int  # 0..100, not a probability
    confidence: str  # LOW | MEDIUM | HIGH (inherited from the risk assessment)
    symbol: str
    token_address: str
    token_address_key: str
    pair_address: str
    reasons: tuple[Reason, ...]
    invalidation: tuple[str, ...]
    data_timestamp: int
    risk_status: str
    observations: int
    disclaimer: str = DISCLAIMER

    @property
    def key(self) -> str:
        return f"{self.strategy_id}:{self.token_address_key}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "strategy_id": self.strategy_id,
            "label": self.label,
            "side": self.side,
            "strength": self.strength,
            "strength_scale": "0-100 deterministic rule score (not a probability)",
            "confidence": self.confidence,
            "token": {
                "address": self.token_address,
                "address_key": self.token_address_key,
                "symbol": self.symbol,
            },
            "pair": self.pair_address,
            "reasons": [reason.as_dict() for reason in self.reasons],
            "invalidation": list(self.invalidation),
            "data_timestamp": self.data_timestamp,
            "risk_status": self.risk_status,
            "observations": self.observations,
            "execution": "paper_only",
            "disclaimer": self.disclaimer,
        }


@dataclass(frozen=True)
class StrategyContext:
    """Everything a strategy is allowed to look at."""

    snapshot: PairSnapshot
    history: tuple[PairSnapshot, ...] = ()
    assessment: RiskAssessment | None = None
    max_price_age_seconds: int = 180
    min_liquidity_usd: Decimal = Decimal("15000")
    now: int = field(default_factory=lambda: int(time.time()))
    min_history: int = MIN_HISTORY

    # ------------------------------------------------------------------ helpers

    def ordered(self) -> tuple[PairSnapshot, ...]:
        """History + current snapshot, oldest first, same token only."""
        series = [
            item
            for item in (*self.history, self.snapshot)
            if item.token_address_key == self.snapshot.token_address_key
        ]
        series.sort(key=lambda item: item.observed_at)
        return tuple(series)

    @property
    def observations(self) -> int:
        return len(self.ordered())

    @property
    def data_age_seconds(self) -> int:
        return max(0, int(self.now) - int(self.snapshot.observed_at))

    @property
    def fresh(self) -> bool:
        return self.data_age_seconds <= int(self.max_price_age_seconds)

    @property
    def risk_status(self) -> str:
        return self.assessment.status if self.assessment is not None else "UNKNOWN"

    @property
    def confidence(self) -> str:
        return self.assessment.confidence if self.assessment is not None else "LOW"

    @property
    def blocked_by_risk(self) -> bool:
        return self.risk_status in BLOCKING_STATUSES

    @property
    def ready(self) -> bool:
        return self.fresh and self.observations >= max(2, int(self.min_history))

    @property
    def liquidity_ok(self) -> bool:
        liquidity = self.snapshot.liquidity_usd
        return liquidity is not None and liquidity >= dec(self.min_liquidity_usd)

    def prices(self) -> tuple[Decimal, ...]:
        return tuple(
            item.price_usd for item in self.ordered() if item.price_usd is not None and item.price_usd > ZERO
        )

    def window_change_pct(self) -> Decimal | None:
        prices = self.prices()
        if len(prices) < 2 or prices[0] <= ZERO:
            return None
        return (prices[-1] / prices[0] - Decimal(1)) * Decimal(100)

    def blocking_note(self) -> str | None:
        """Why this context may not produce a signal (None when it may)."""
        if not self.fresh:
            return f"بيانات السعر عمرها {self.data_age_seconds} ثانية وتتجاوز الحد المسموح."
        if self.observations < max(2, int(self.min_history)):
            return (
                f"عدد الرصدات غير كافٍ ({self.observations}/{max(2, int(self.min_history))})."
            )
        if self.blocked_by_risk:
            return f"حالة المخاطر {self.risk_status} تمنع إشارات الدخول."
        if not self.liquidity_ok:
            return "السيولة أقل من الحد الأدنى المعتمد للاستراتيجيات."
        return None


def clamp_strength(value: int) -> int:
    return max(0, min(100, int(value)))


def mean(values: tuple[Decimal, ...] | list[Decimal]) -> Decimal | None:
    clean = [value for value in values if value is not None]
    if not clean:
        return None
    return sum(clean, ZERO) / Decimal(len(clean))


def pct(numerator: Decimal | None, denominator: Decimal | None) -> Decimal | None:
    if numerator is None or denominator is None or denominator <= ZERO:
        return None
    return (numerator / denominator - Decimal(1)) * Decimal(100)
