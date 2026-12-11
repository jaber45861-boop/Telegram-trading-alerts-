"""Reversal: a sharp hourly dip inside an otherwise intact day.

Deliberately narrow: it only fires when the daily picture is not broken and the
pool depth held during the dip. A token in free fall is not a "reversal", it is a
falling knife, and this strategy refuses to call it one.
"""

from __future__ import annotations

from decimal import Decimal

from .base import BaseStrategy
from .models import Reason, Signal, StrategyContext

MAX_HOURLY_DROP = Decimal("-8")
MIN_DAILY_CHANGE = Decimal("0")
MIN_LIQUIDITY_RETENTION = Decimal("0.95")
MIN_STRENGTH = 55


class ReversalStrategy(BaseStrategy):
    id = "reversal"
    label = "ارتداد محتمل"
    description = (
        "يرصد هبوطاً حاداً في الساعة ضمن يوم ما زال متماسكاً، "
        "بشرط ثبات عمق السيولة وعدم كسر قاع النافذة."
    )

    def evaluate(self, context: StrategyContext) -> Signal | None:
        if not self._guard(context):
            return None

        snapshot = context.snapshot
        h1 = snapshot.price_change_pct.get("h1")
        h24 = snapshot.price_change_pct.get("h24")
        if h1 is None or h1 > MAX_HOURLY_DROP:
            return None
        if h24 is None or h24 < MIN_DAILY_CHANGE:
            return None

        series = context.ordered()
        depths = [
            item.liquidity_usd for item in series if item.liquidity_usd is not None and item.liquidity_usd > 0
        ]
        retention = None
        if len(depths) >= 2:
            retention = depths[-1] / depths[0]
            # Liquidity being pulled during a dip is a rug pattern, not an entry.
            if retention < MIN_LIQUIDITY_RETENTION:
                return None

        prices = context.prices()
        if len(prices) < 2:
            return None
        window_low = min(prices)
        if snapshot.price_usd is not None and snapshot.price_usd <= window_low * Decimal("0.995"):
            return None

        strength = 45 + int(min(Decimal("25"), abs(h1) * Decimal("1.2")))
        reasons = [
            Reason(
                code="hourly_dip",
                detail=f"هبوط حاد في الساعة الأخيرة ({h1:.2f}%) داخل يوم إيجابي ({h24:.2f}%).",
                weight=30,
                kind="positive",
                evidence={"change_h1": str(h1), "change_h24": str(h24)},
            ),
            Reason(
                code="daily_intact",
                detail="التغيّر اليومي ما زال غير سالب؛ الصورة العامة لم تنكسر.",
                weight=15,
                kind="positive",
                evidence={"change_h24": str(h24)},
            ),
        ]

        if retention is not None:
            strength += 8
            reasons.append(
                Reason(
                    code="liquidity_held",
                    detail=f"عمق السيولة محتفظ بـ {retention:.1%} من بداية النافذة أثناء الهبوط.",
                    weight=8,
                    kind="positive",
                    evidence={"retention": str(retention.quantize(Decimal("0.0001")))},
                )
            )

        if h1 < Decimal("-20"):
            strength -= 12
            reasons.append(
                Reason("deep_drop", f"الهبوط ({h1:.1f}%) أعمق من أن يُعد ارتداداً عادياً؛ خطر استمرار النزول.",
                       -12, "risk", {"change_h1": str(h1)})
            )

        ratio = snapshot.buy_ratio()
        if ratio is not None and ratio >= Decimal("0.55"):
            strength += 7
            reasons.append(
                Reason("buyers_present", f"المشترون ما زالوا أغلبية ({ratio:.0%}).", 7, "positive",
                       {"buy_ratio_h24": str(ratio.quantize(Decimal("0.0001")))})
            )

        if strength < MIN_STRENGTH:
            return None
        return self._signal(
            context,
            strength=strength,
            reasons=reasons,
            invalidation=[
                "كسر قاع نافذة الرصد يلغي فرضية الارتداد.",
                "استمرار سحب السيولة أثناء الهبوط.",
            ],
        )
