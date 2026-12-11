"""Decimal-only money arithmetic.

Every financial value in TON ZERO is a ``Decimal``. Floats are never used for
amounts, prices, fees or PnL so that paper fills stay reproducible.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
from typing import Any

ZERO = Decimal("0")
ONE = Decimal("1")

#: 8 decimals for USD amounts, 18 for token quantities (simulation only).
USD_QUANT = Decimal("0.00000001")
QTY_QUANT = Decimal("0.000000000000000001")


def dec(value: Any, default: Decimal = ZERO) -> Decimal:
    """Parse ``value`` into a finite Decimal, returning ``default`` otherwise."""
    if isinstance(value, Decimal):
        return value if value.is_finite() else default
    if value is None or value == "":
        return default
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return default
    return result if result.is_finite() else default


def quant_usd(value: Decimal) -> Decimal:
    return value.quantize(USD_QUANT, rounding=ROUND_HALF_UP)


def quant_qty(value: Decimal) -> Decimal:
    """Token quantities round down: never credit simulated tokens we did not pay for."""
    return value.quantize(QTY_QUANT, rounding=ROUND_DOWN)


def bps_ratio(bps: int | Decimal) -> Decimal:
    """Convert basis points to a ratio: 100 bps -> 0.01."""
    return dec(bps) / Decimal(10000)


def is_positive(value: Decimal | None) -> bool:
    return value is not None and value > ZERO


def money_str(value: Decimal | None) -> str | None:
    """Serialise a Decimal for JSON without binary-float rounding."""
    if value is None:
        return None
    return format(quant_usd(value), "f")


def qty_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    text = format(value.normalize(), "f")
    return text if text not in {"-0", ""} else "0"
