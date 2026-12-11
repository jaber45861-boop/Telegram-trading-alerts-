"""Strategy registry and signal aggregation.

The engine is read-only. It produces JSON-ready signal plans and an exit review
for an existing paper position; the caller decides whether to submit them to the
paper engine, which re-applies every risk limit itself.
"""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Any, Iterable, Sequence

from ..limits import RiskLimits
from ..market.models import iso
from ..money import ZERO, dec, money_str, qty_str
from .base import Strategy
from .liquidity_growth import LiquidityGrowthStrategy
from .models import DISCLAIMER, Signal, StrategyContext
from .momentum import MomentumStrategy
from .pressure import PressureStrategy
from .reversal import ReversalStrategy
from .sizing import size_for_signal
from .volume_breakout import VolumeBreakoutStrategy

DEFAULT_STRATEGIES: tuple[Strategy, ...] = (
    MomentumStrategy(),
    VolumeBreakoutStrategy(),
    LiquidityGrowthStrategy(),
    PressureStrategy(),
    ReversalStrategy(),
)

TAKE_PROFIT_PCT = Decimal("0.50")


class StrategyEngine:
    def __init__(self, strategies: Iterable[Strategy] | None = None) -> None:
        self.strategies: tuple[Strategy, ...] = tuple(
            strategies if strategies is not None else DEFAULT_STRATEGIES
        )

    # ---------------------------------------------------------------- registry

    def catalog(self) -> list[dict[str, str]]:
        return [
            {"id": strategy.id, "label": strategy.label, "description": strategy.description}
            for strategy in self.strategies
        ]

    # ------------------------------------------------------------------ signal

    def evaluate(
        self,
        context: StrategyContext,
        *,
        limits: RiskLimits | None = None,
        equity_usd: Decimal | None = None,
        cash_usd: Decimal | None = None,
        existing_cost_usd: Decimal = ZERO,
        existing_exposure_usd: Decimal = ZERO,
    ) -> dict[str, Any]:
        signals: list[Signal] = []
        suppressed: list[dict[str, str]] = []
        blocking = context.blocking_note()

        for strategy in self.strategies:
            if blocking is not None:
                suppressed.append({"strategy_id": strategy.id, "reason": blocking})
                continue
            try:
                signal = strategy.evaluate(context)
            except Exception:  # pragma: no cover - a broken strategy must not break the page
                suppressed.append({"strategy_id": strategy.id, "reason": "خطأ داخلي في الاستراتيجية."})
                continue
            if signal is None:
                suppressed.append(
                    {"strategy_id": strategy.id, "reason": "لم تتحقق شروط الإشارة في هذه النافذة."}
                )
                continue
            signals.append(signal)

        signals.sort(key=lambda item: (-item.strength, item.strategy_id))
        best = signals[0] if signals else None

        sizing = None
        if best is not None and limits is not None and equity_usd is not None and cash_usd is not None:
            sizing = size_for_signal(
                best,
                equity_usd=equity_usd,
                cash_usd=cash_usd,
                limits=limits,
                existing_cost_usd=existing_cost_usd,
                existing_exposure_usd=existing_exposure_usd,
            )

        status = "BLOCKED" if blocking is not None else ("SIGNAL" if signals else "NO_SIGNAL")
        return {
            "token": {
                "address": context.snapshot.token_address,
                "address_key": context.snapshot.token_address_key,
                "symbol": context.snapshot.symbol,
            },
            "status": status,
            "blocked_reason": blocking,
            "signal_count": len(signals),
            "signals": [signal.as_dict() for signal in signals],
            "best": best.as_dict() if best is not None else None,
            "suppressed": suppressed,
            "sizing": sizing,
            "context": {
                "observations": context.observations,
                "data_age_seconds": context.data_age_seconds,
                "risk_status": context.risk_status,
                "confidence": context.confidence,
                "generated_at": iso(int(context.now)),
                "data_timestamp": iso(context.snapshot.observed_at),
            },
            "execution": "paper_only",
            "disclaimer": DISCLAIMER,
        }

    # -------------------------------------------------------------------- exit

    def exit_review(
        self,
        *,
        snapshot,
        quantity: Decimal | str,
        average_cost_usd: Decimal | str,
        limits: RiskLimits,
        now: int | None = None,
        take_profit_pct: Decimal = TAKE_PROFIT_PCT,
    ) -> dict[str, Any] | None:
        """Stop-loss / take-profit review for a held paper position.

        Returns ``None`` when the position is inside both bounds. Depends only on
        the mark price and the average cost, both already stored server-side.
        """
        reference = int(now if now is not None else time.time())
        held = dec(quantity)
        cost = dec(average_cost_usd)
        price = snapshot.price_usd
        if held <= ZERO or cost <= ZERO or price is None or price <= ZERO:
            return None

        pnl_pct = price / cost - Decimal(1)
        stop = -limits.max_loss_per_trade_pct
        reasons: list[dict[str, Any]] = []
        kind = ""
        if pnl_pct <= stop:
            kind = "stop_loss"
            reasons.append(
                {
                    "code": "stop_loss",
                    "detail": (
                        f"العائد على المركز {pnl_pct:.1%} وقد بلغ حد الخسارة "
                        f"({stop:.1%}) المعتمد في إدارة المخاطر."
                    ),
                    "weight": 40,
                    "kind": "risk",
                    "evidence": {"pnl_pct": str(pnl_pct.quantize(Decimal("0.0001")))},
                }
            )
        elif pnl_pct >= take_profit_pct:
            kind = "take_profit"
            reasons.append(
                {
                    "code": "take_profit",
                    "detail": (
                        f"العائد على المركز {pnl_pct:.1%} وبلغ هدف جني الأرباح "
                        f"({take_profit_pct:.1%}) المعتمد."
                    ),
                    "weight": 30,
                    "kind": "positive",
                    "evidence": {"pnl_pct": str(pnl_pct.quantize(Decimal("0.0001")))},
                }
            )
        else:
            return None

        if snapshot.data_age_seconds(reference) > limits.max_price_age_seconds:
            reasons.append(
                {
                    "code": "stale_mark",
                    "detail": "سعر التقييم أقدم من الحد المسموح؛ راجع البيانات قبل أي تنفيذ تجريبي.",
                    "weight": 0,
                    "kind": "note",
                }
            )

        return {
            "kind": kind,
            "side": "sell",
            "token": {
                "address": snapshot.token_address,
                "address_key": snapshot.token_address_key,
                "symbol": snapshot.symbol,
            },
            "quantity": qty_str(held),
            "mark_price_usd": money_str(price),
            "average_cost_usd": money_str(cost),
            "pnl_pct": str(pnl_pct.quantize(Decimal("0.0001"))),
            "reasons": reasons,
            "invalidation": (
                ["عودة السعر فوق المستوى الحالي تلغي قرار وقف الخسارة."]
                if kind == "stop_loss"
                else ["تراجع السعر دون هدف الربح يلغي القرار."]
            ),
            "evaluated_at": iso(reference),
            "execution": "paper_only",
            "disclaimer": DISCLAIMER,
        }


def build_context(
    *,
    snapshot,
    history: Sequence | None = None,
    assessment=None,
    limits: RiskLimits,
    now: int | None = None,
) -> StrategyContext:
    reference = int(now if now is not None else time.time())
    return StrategyContext(
        snapshot=snapshot,
        history=tuple(history or ()),
        assessment=assessment,
        max_price_age_seconds=limits.max_price_age_seconds,
        min_liquidity_usd=limits.min_liquidity_usd,
        now=reference,
    )


__all__ = [
    "DEFAULT_STRATEGIES",
    "StrategyEngine",
    "build_context",
    "Signal",
    "StrategyContext",
]
