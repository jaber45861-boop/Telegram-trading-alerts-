"""Buy/sell pressure: actual transaction counts, not price alone.

A pair can print a higher price on a handful of buys while most participants are
selling. This strategy requires a meaningful sample of transactions and a clear
imbalance before it fires.
"""

from __future__ import annotations

from decimal import Decimal

from .base import BaseStrategy
from .models import Reason, Signal, StrategyContext

MIN_TXNS = 30
MIN_RATIO = Decimal("0.58")
MIN_STRENGTH = 55


class PressureStrategy(BaseStrategy):
    id = "pressure"
    label = "ضغط الشراء"
    description = (
        "يعتمد على عدد معاملات الشراء مقابل البيع في الساعة و24 ساعة، "
        "ويرفض العينات الصغيرة التي لا تسمح باستنتاج."
    )

    def evaluate(self, context: StrategyContext) -> Signal | None:
        if not self._guard(context):
            return None

        snapshot = context.snapshot
        txns_h24 = snapshot.txns_h24()
        ratio_h24 = snapshot.buy_ratio()
        buys_h1, sells_h1 = snapshot.buys.get("h1"), snapshot.sells.get("h1")
        ratio_h1 = None
        if buys_h1 is not None and sells_h1 is not None and (buys_h1 + sells_h1) > 0:
            ratio_h1 = Decimal(buys_h1) / Decimal(buys_h1 + sells_h1)

        if txns_h24 is None or ratio_h24 is None or txns_h24 < MIN_TXNS:
            return None
        if ratio_h24 < MIN_RATIO:
            return None

        strength = 40 + int(min(Decimal("35"), (ratio_h24 - Decimal("0.5")) * Decimal("140")))
        reasons = [
            Reason(
                code="buy_dominance",
                detail=(
                    f"نسبة الشراء {ratio_h24:.0%} من {txns_h24} معاملة في 24 ساعة "
                    f"({snapshot.buys.get('h24')} شراء / {snapshot.sells.get('h24')} بيع)."
                ),
                weight=35,
                kind="positive",
                evidence={
                    "buy_ratio_h24": str(ratio_h24.quantize(Decimal("0.0001"))),
                    "txns_h24": txns_h24,
                },
            )
        ]

        if ratio_h1 is not None:
            if ratio_h1 >= Decimal("0.60"):
                strength += 12
                reasons.append(
                    Reason("hourly_pressure", f"الضغط الشرائي مستمر في الساعة الأخيرة ({ratio_h1:.0%}).",
                           12, "positive", {"buy_ratio_h1": str(ratio_h1.quantize(Decimal("0.0001")))})
                )
            elif ratio_h1 < Decimal("0.40"):
                strength -= 15
                reasons.append(
                    Reason("hourly_divergence", f"ضغط بيع في الساعة الأخيرة ({ratio_h1:.0%}) يعارض الإشارة.",
                           -15, "risk", {"buy_ratio_h1": str(ratio_h1.quantize(Decimal("0.0001")))})
                )

        change_h24 = snapshot.price_change_pct.get("h24")
        if change_h24 is not None and change_h24 < Decimal("-20"):
            strength -= 20
            reasons.append(
                Reason("falling_price", f"السعر يهبط بقوة ({change_h24:.1f}%) رغم كثرة الشراء.", -20,
                       "risk", {"change_h24": str(change_h24)})
            )

        volume_to_liquidity = snapshot.volume_to_liquidity()
        if volume_to_liquidity is not None and volume_to_liquidity > Decimal("50"):
            strength -= 12
            reasons.append(
                Reason("turnover_anomaly", "الحجم مقابل السيولة مرتفع بشكل غير معتاد؛ احتمال تداول وهمي.",
                       -12, "risk", {"ratio": str(volume_to_liquidity.quantize(Decimal("0.01")))})
            )

        if strength < MIN_STRENGTH:
            return None
        return self._signal(
            context,
            strength=strength,
            reasons=reasons,
            invalidation=[
                "انقلاب نسبة الشراء في الساعة الأخيرة إلى أقل من 40%.",
                "هبوط السعر تحت بداية النافذة.",
            ],
        )
