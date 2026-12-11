"""Momentum strategy: sustained upward drift over the observed window.

It looks at the *observed* price series (not just the provider's 24h change) and
requires a positive drift, a non-extreme daily move and trading activity that
supports it. Extended parabolic moves are penalised instead of chased.
"""

from __future__ import annotations

from decimal import Decimal

from .base import BaseStrategy
from .models import Reason, Signal, StrategyContext

WINDOW_MIN_CHANGE_PCT = Decimal("2")
MAX_DAILY_CHANGE_PCT = Decimal("150")
MIN_STRENGTH = 55


class MomentumStrategy(BaseStrategy):
    id = "momentum"
    label = "زخم السعر"
    description = (
        "يرصد تحركاً صاعداً متتابعاً في نافذة الرصد مع نشاط تداول داعم، "
        "ويستبعد القفزات الحادة التي تُشبه المطاردة."
    )

    def evaluate(self, context: StrategyContext) -> Signal | None:
        if not self._guard(context):
            return None
        window_change = context.window_change_pct()
        if window_change is None or window_change < WINDOW_MIN_CHANGE_PCT:
            return None

        snapshot = context.snapshot
        h1 = snapshot.price_change_pct.get("h1")
        h24 = snapshot.price_change_pct.get("h24")
        reasons: list[Reason] = [
            Reason(
                code="window_trend",
                detail=(
                    f"ارتفع السعر {window_change:.2f}% خلال {context.observations} رصدات "
                    "(بيانات مرصودة، لا تقديرات)."
                ),
                weight=25,
                kind="positive",
                evidence={
                    "window_change_pct": str(window_change.quantize(Decimal("0.01"))),
                    "observations": context.observations,
                },
            )
        ]
        strength = 30
        invalidation = [
            "الهبوط تحت سعر أول رصد في النافذة يُبطل الزخم.",
            "انقلاب تغيّر الساعة الأخيرة إلى قيمة سالبة.",
        ]

        if h1 is not None:
            if h1 >= Decimal("5"):
                strength += 18
                reasons.append(
                    Reason("hourly_push", f"زخم الساعة الأخيرة قوي ({h1:.2f}%).", 18, "positive",
                           {"change_h1": str(h1)})
                )
            elif h1 > 0:
                strength += 10
                reasons.append(
                    Reason("hourly_push", f"الساعة الأخيرة إيجابية ({h1:.2f}%).", 10, "positive",
                           {"change_h1": str(h1)})
                )
            else:
                strength -= 15
                reasons.append(
                    Reason("hourly_drag", f"الساعة الأخيرة سالبة ({h1:.2f}%) رغم صعود النافذة.", -15,
                           "risk", {"change_h1": str(h1)})
                )

        if h24 is not None:
            if h24 > MAX_DAILY_CHANGE_PCT:
                strength -= 25
                reasons.append(
                    Reason("parabolic", f"ارتفاع يومي مفرط ({h24:.1f}%)؛ خطر مطاردة السعر.", -25,
                           "risk", {"change_h24": str(h24)})
                )
            elif h24 >= Decimal("2"):
                strength += 12
                reasons.append(
                    Reason("daily_support", f"التغيّر اليومي يدعم الاتجاه ({h24:.1f}%).", 12,
                           "positive", {"change_h24": str(h24)})
                )
            elif h24 < 0:
                strength -= 10
                reasons.append(
                    Reason("daily_conflict", f"التغيّر اليومي سالب ({h24:.1f}%) ويعارض النافذة.", -10,
                           "risk", {"change_h24": str(h24)})
                )

        volume_h1 = snapshot.volume_usd.get("h1")
        volume_h24 = snapshot.volume_usd.get("h24")
        if volume_h1 is not None and volume_h24 and volume_h24 > 0:
            share = volume_h1 / volume_h24
            if share >= Decimal("0.10"):
                strength += 8
                reasons.append(
                    Reason("volume_support", f"حجم الساعة يمثل {share:.0%} من حجم اليوم.", 8,
                           "positive", {"volume_share_h1": str(share.quantize(Decimal("0.0001")))})
                )

        liquidity = snapshot.liquidity_usd or Decimal(0)
        if liquidity >= Decimal("100000"):
            strength += 10
            reasons.append(Reason("liquidity", f"سيولة جيدة ({liquidity:.0f}$).", 10, "positive",
                                  {"liquidity_usd": str(liquidity)}))
        elif liquidity >= Decimal("20000"):
            strength += 5
            reasons.append(Reason("liquidity", f"سيولة مقبولة ({liquidity:.0f}$).", 5, "positive",
                                  {"liquidity_usd": str(liquidity)}))

        buys_h1, sells_h1 = snapshot.buys.get("h1"), snapshot.sells.get("h1")
        if buys_h1 is not None and sells_h1 is not None and (buys_h1 + sells_h1) >= 10:
            if buys_h1 > sells_h1:
                strength += 7
                reasons.append(
                    Reason("buy_pressure", f"شراء {buys_h1} مقابل بيع {sells_h1} في الساعة الأخيرة.",
                           7, "positive", {"buys_h1": buys_h1, "sells_h1": sells_h1})
                )

        if strength < MIN_STRENGTH:
            return None
        return self._signal(context, strength=strength, reasons=reasons, invalidation=invalidation)
