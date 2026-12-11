"""Deterministic paper position sizing.

Sizing is a pure calculation: it returns a recommended USD notional and the
reason it stopped there. It never places an order and never bypasses the paper
engine's own limit checks (which run again at fill time).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from ..limits import RiskLimits
from ..money import ZERO, dec, money_str, quant_usd
from .models import Signal

#: strength floor -> fraction of ``max_position_usd``
STRENGTH_TIERS: tuple[tuple[int, Decimal], ...] = (
    (80, Decimal("1.00")),
    (65, Decimal("0.60")),
    (55, Decimal("0.35")),
)

MIN_PAPER_NOTIONAL = Decimal("5")


def tier_fraction(strength: int) -> Decimal:
    for floor, fraction in STRENGTH_TIERS:
        if strength >= floor:
            return fraction
    return ZERO


def size_for_signal(
    signal: Signal,
    *,
    equity_usd: Decimal,
    cash_usd: Decimal,
    limits: RiskLimits,
    existing_cost_usd: Decimal = ZERO,
    existing_exposure_usd: Decimal = ZERO,
) -> dict[str, Any]:
    equity = dec(equity_usd)
    cash = dec(cash_usd)
    cost = dec(existing_cost_usd)
    exposure = dec(existing_exposure_usd)
    fraction = tier_fraction(signal.strength)

    caps: list[tuple[str, Decimal]] = [
        ("strength_tier", quant_usd(limits.max_position_usd * fraction)),
        ("max_position_usd", max(ZERO, quant_usd(limits.max_position_usd - cost))),
        (
            "max_exposure_pct",
            max(ZERO, quant_usd(equity * limits.max_exposure_pct - exposure)),
        ),
        ("available_cash", max(ZERO, quant_usd(cash))),
    ]

    binding_code, amount = min(caps, key=lambda item: item[1])
    notes: list[str] = []
    if signal.confidence == "LOW":
        notes.append("ثقة منخفضة في البيانات: الحجم مقترح للفحص فقط.")
    if amount < MIN_PAPER_NOTIONAL:
        return {
            "actionable": False,
            "usd_amount": money_str(ZERO),
            "binding_constraint": binding_code,
            "strength_tier_fraction": str(fraction),
            "caps": {code: money_str(value) for code, value in caps},
            "notes": notes + ["أقل قيمة صفقة عملية؛ لا يوجد حجم مقترح الآن."],
        }
    return {
        "actionable": True,
        "usd_amount": money_str(amount),
        "binding_constraint": binding_code,
        "strength_tier_fraction": str(fraction),
        "caps": {code: money_str(value) for code, value in caps},
        "notes": notes,
    }
