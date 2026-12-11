"""Strategy interface.

A strategy is a pure function of a ``StrategyContext``: no I/O, no clock reads,
no execution. That keeps it testable and keeps live trading impossible.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .models import Signal, StrategyContext


@runtime_checkable
class Strategy(Protocol):
    id: str
    label: str
    description: str

    def evaluate(self, context: StrategyContext) -> Signal | None: ...


class BaseStrategy:
    """Shared plumbing: context guards and signal construction."""

    id: str = "base"
    label: str = "استراتيجية"
    description: str = ""

    def evaluate(self, context: StrategyContext) -> Signal | None:  # pragma: no cover - interface
        raise NotImplementedError

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _guard(context: StrategyContext) -> bool:
        return context.blocking_note() is None

    def _signal(self, context: StrategyContext, *, strength: int, reasons, invalidation) -> Signal:
        from .models import clamp_strength

        return Signal(
            strategy_id=self.id,
            label=self.label,
            side="buy",
            strength=clamp_strength(strength),
            confidence=context.confidence,
            symbol=context.snapshot.symbol or "???",
            token_address=context.snapshot.token_address,
            token_address_key=context.snapshot.token_address_key,
            pair_address=context.snapshot.pair_address,
            reasons=tuple(reasons),
            invalidation=tuple(invalidation),
            data_timestamp=context.snapshot.observed_at,
            risk_status=context.risk_status,
            observations=context.observations,
        )
