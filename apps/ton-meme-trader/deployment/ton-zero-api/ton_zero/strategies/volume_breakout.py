"""Volume breakout: the last hour trades far above the window's own average.

The comparison baseline comes from the observed series, never from an assumed
"normal" volume, so a token with a permanently high baseline does not look like
a breakout.
"""

from __future__ import annotations

from decimal import Decimal

from .base import BaseStrategy
from .models import Reason, Signal, StrategyContext, mean

MIN_RATIO = Decimal("1.6")
MIN_SAMPLES = 4
MIN_STRENGTH = 55


class VolumeBreakoutStrategy(BaseStrategy):
    id = "volume_breakout"
    label = "اختراق حجم التداول"
    description = (
        "يقارن حجم الساعة الأخيرة بمتوسط حجم الساعات المرصودة سابقاً، "
        "ويشترط أن يرافقه تحرك سعري إيجابي."
    )

    def evaluate(self, context: StrategyContext) -> Signal | None:
        if not self._guard(context):
            return None

        series = context.ordered()
        if len(series) < MIN_SAMPLES:
            return None
        volumes = tuple(
            item.volume_usd.get("h1")
            for item in series
            if item.volume_usd.get("h1") is not None
        )
        usable = tuple(value for value in volumes if value is not None)
        if len(usable) < MIN_SAMPLES:
            return None

        latest = usable[-1]
        baseline = mean(list(usable[:-1]))
        if latest is None or baseline is None or baseline <= 0:
            return None
        ratio = latest / baseline
        if ratio < MIN_RATIO:
            return None

        h1_change = context.snapshot.price_change_pct.get("h1")
        if h1_change is None or h1_change <= 0:
            return None

        boost = min(Decimal("35"), (ratio - MIN_RATIO) * Decimal("12"))
        strength = 45 + int(boost)
        reasons = [
            Reason(
                code="volume_spike",
                detail=(
                    f"حجم الساعة الأخيرة {latest:.0f}$ يساوي {ratio:.2f}× متوسط "
                    f"{len(usable) - 1} رصدات سابقة ({baseline:.0f}$)."
                ),
                weight=35,
                kind="positive",
                evidence={
                    "ratio": str(ratio.quantize(Decimal("0.01"))),
                    "latest_h1_volume_usd": str(latest),
                    "baseline_h1_volume_usd": str(baseline.quantize(Decimal("0.01"))),
                    "samples": len(usable),
                },
            ),
            Reason(
                code="price_confirmation",
                detail=f"التحرك السعري في الساعة يدعم الاختراق ({h1_change:.2f}%).",
                weight=15,
                kind="positive",
                evidence={"change_h1": str(h1_change)},
            ),
        ]

        volume_h24 = context.snapshot.volume_usd.get("h24")
        if volume_h24 and baseline > 0 and latest / volume_h24 >= Decimal("0.15"):
            strength += 8
            reasons.append(
                Reason("material_share", "حجم الساعة يشكل نسبة ملموسة من حجم اليوم.", 8,
                       "positive", {"share_of_day": str((latest / volume_h24).quantize(Decimal("0.0001")))})
            )

        txns_h24 = context.snapshot.txns_h24()
        if txns_h24 is not None and txns_h24 < 30:
            strength -= 10
            reasons.append(
                Reason("thin_sample", f"عدد معاملات اليوم محدود ({txns_h24})؛ الاختراق أقل موثوقية.",
                       -10, "risk", {"txns_h24": txns_h24})
            )

        if strength < MIN_STRENGTH:
            return None
        return self._signal(
            context,
            strength=strength,
            reasons=reasons,
            invalidation=[
                "عودة حجم الساعة إلى متوسط النافذة تلغي الاختراق.",
                "هبوط السعر تحت سعر بداية النافذة.",
            ],
        )
