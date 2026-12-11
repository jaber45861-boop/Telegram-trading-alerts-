"""Liquidity growth: pool depth is being added while price holds up.

Growing liquidity is one of the few signals that is hard to fake with wash
trading on the pair itself, but it says nothing about who added it or whether it
is locked. The signal states that limitation explicitly.
"""

from __future__ import annotations

from decimal import Decimal

from .base import BaseStrategy
from .models import Reason, Signal, StrategyContext, pct

MIN_GROWTH_PCT = Decimal("4")
MIN_SAMPLES = 4
MIN_STRENGTH = 55


class LiquidityGrowthStrategy(BaseStrategy):
    id = "liquidity_growth"
    label = "نمو السيولة"
    description = (
        "يقيس نمو عمق المجمع خلال نافذة الرصد ويشترط استقرار السعر معه، "
        "مع توضيح أن مصدر السيولة وقفلها غير معروفين."
    )

    def evaluate(self, context: StrategyContext) -> Signal | None:
        if not self._guard(context):
            return None

        series = context.ordered()
        if len(series) < MIN_SAMPLES:
            return None
        depths = [
            item.liquidity_usd for item in series if item.liquidity_usd is not None and item.liquidity_usd > 0
        ]
        if len(depths) < MIN_SAMPLES:
            return None

        first, last = depths[0], depths[-1]
        growth = pct(last, first)
        if growth is None or growth < MIN_GROWTH_PCT:
            return None

        price_change = context.window_change_pct()
        if price_change is not None and price_change < Decimal("-5"):
            return None

        strength = 45 + int(min(Decimal("25"), growth * Decimal("1.5")))
        reasons = [
            Reason(
                code="liquidity_growth",
                detail=(
                    f"نمت السيولة من {first:.0f}$ إلى {last:.0f}$ "
                    f"(+{growth:.2f}%) خلال {len(depths)} رصدات."
                ),
                weight=35,
                kind="positive",
                evidence={
                    "first_liquidity_usd": str(first),
                    "last_liquidity_usd": str(last),
                    "growth_pct": str(growth.quantize(Decimal("0.01"))),
                },
            )
        ]

        if price_change is not None:
            if price_change >= 0:
                strength += 10
                reasons.append(
                    Reason("price_stable", f"السعر لم يهبط خلال نفس النافذة ({price_change:.2f}%).", 10,
                           "positive", {"window_change_pct": str(price_change.quantize(Decimal("0.01")))})
                )
            else:
                reasons.append(
                    Reason("price_drift", f"السعر هبط ({price_change:.2f}%) مع نمو السيولة.", -5,
                           "risk", {"window_change_pct": str(price_change.quantize(Decimal("0.01")))})
                )
                strength -= 5

        buys, sells = context.snapshot.buys.get("h24"), context.snapshot.sells.get("h24")
        if buys is not None and sells is not None and (buys + sells) >= 20 and buys >= sells:
            strength += 8
            reasons.append(
                Reason("order_flow", f"عدد عمليات الشراء ({buys}) لا يقل عن البيع ({sells}).", 8,
                       "positive", {"buys_h24": buys, "sells_h24": sells})
            )

        reasons.append(
            Reason(
                code="unknown_liquidity_source",
                detail="مصدر السيولة وهل هي مقفلة أو محروقة غير معروف من بيانات السوق.",
                weight=0,
                kind="note",
            )
        )

        if strength < MIN_STRENGTH:
            return None
        return self._signal(
            context,
            strength=strength,
            reasons=reasons,
            invalidation=[
                "تراجع السيولة تحت مستوى بداية النافذة يلغي الإشارة.",
                "سحب كبير للسيولة (rug) يظهر كهبوط حاد في العمق.",
            ],
        )
