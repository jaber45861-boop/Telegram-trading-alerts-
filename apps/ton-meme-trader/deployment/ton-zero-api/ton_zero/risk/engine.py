"""Explainable scoring engine for TON meme coins.

The score is a *screening heuristic* built only from observed market data. It is
not a probability of profit, not a safety guarantee, and not a buy signal. Every
point added or removed is returned as a ``Finding`` with the values that caused
it, so a human can audit the result.

Statuses
--------
LOW_CONFIDENCE   data is stale or too incomplete to judge
HIGH_RISK        score < 30
WATCH            30 <= score < 50
NEUTRAL          50 <= score < 70
POSITIVE_SETUP   score >= 70 with at least MEDIUM confidence
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ..market.models import ContractInfo, HolderDistribution, PairSnapshot, iso
from ..money import ZERO, dec

RISK_STATUSES = ("LOW_CONFIDENCE", "HIGH_RISK", "WATCH", "NEUTRAL", "POSITIVE_SETUP")
CONFIDENCE_LEVELS = ("LOW", "MEDIUM", "HIGH")

BASE_SCORE = 50
FRESH_SECONDS = 60
STALE_SECONDS = 180

#: Checks that no DexScreener-only pipeline can perform.
UNAVAILABLE_CHECKS = {
    "holder_concentration": "توزيع المحفظيات وأكبر المحافظ (يتطلب مصدر on-chain).",
    "contract_ownership": "صلاحيات المالك وعقد الإدارة (يتطلب قراءة عقد Jetton).",
    "lp_lock_burn": "قفل/حرق سيولة المجمع (يتطلب تحقق on-chain).",
    "honeypot_sellability": "قابلية البيع وضريبة التحويل (لا يمكن إثباتها من بيانات السوق).",
    "transfer_taxes": "ضرائب الشراء/البيع الفعلية.",
}

MONITORING_BY_STATUS = {
    "LOW_CONFIDENCE": "NEEDS_DATA",
    "HIGH_RISK": "AVOID",
    "WATCH": "WATCH",
    "NEUTRAL": "MONITOR",
    "POSITIVE_SETUP": "MONITOR",
}

DISCLAIMER = (
    "درجة فحص آلية مبنية على بيانات السوق المتاحة فقط، وليست احتمال ربح ولا ضماناً لسلامة العملة. "
    "لا تفحص هذه الدرجة عقد العملة أو صلاحيات المالك أو الضرائب أو honeypot. "
    "POSITIVE_SETUP ليست توصية شراء."
)


@dataclass(frozen=True)
class Finding:
    code: str
    label: str
    points: int
    detail: str
    kind: str  # "positive" | "risk" | "note"
    evidence: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "label": self.label,
            "points": self.points,
            "detail": self.detail,
            "kind": self.kind,
            "evidence": self.evidence,
        }


@dataclass(frozen=True)
class RiskAssessment:
    token_address: str
    token_address_key: str
    symbol: str
    name: str
    pair_address: str
    dex_id: str
    score: int
    status: str
    confidence: str
    confidence_score: float
    monitoring_status: str
    findings: tuple[Finding, ...]
    missing_checks: tuple[str, ...]
    data_timestamp: int
    data_age_seconds: int
    stale: bool
    source: str
    disclaimer: str = DISCLAIMER

    @property
    def positives(self) -> tuple[Finding, ...]:
        return tuple(item for item in self.findings if item.kind == "positive")

    @property
    def risks(self) -> tuple[Finding, ...]:
        return tuple(item for item in self.findings if item.kind == "risk")

    def as_dict(self) -> dict[str, Any]:
        return {
            "token": {
                "address": self.token_address,
                "address_key": self.token_address_key,
                "symbol": self.symbol,
                "name": self.name,
            },
            "pair": {"address": self.pair_address, "dex": self.dex_id},
            "score": self.score,
            "score_scale": "0-100 screening score (higher = stronger observed fundamentals)",
            "status": self.status,
            "confidence": self.confidence,
            "confidence_score": round(self.confidence_score, 4),
            "monitoring_status": self.monitoring_status,
            "positives": [item.as_dict() for item in self.positives],
            "risks": [item.as_dict() for item in self.risks],
            "findings": [item.as_dict() for item in self.findings],
            "missing_checks": [
                {"code": code, "description": UNAVAILABLE_CHECKS.get(code, code)}
                for code in self.missing_checks
            ],
            "data": {
                "source": self.source,
                "timestamp": iso(self.data_timestamp),
                "timestamp_epoch": self.data_timestamp,
                "age_seconds": self.data_age_seconds,
                "stale": self.stale,
            },
            "disclaimer": self.disclaimer,
        }


def score_to_status(score: int, confidence: str, stale: bool) -> str:
    if stale or confidence == "LOW":
        return "LOW_CONFIDENCE"
    if score < 30:
        return "HIGH_RISK"
    if score < 50:
        return "WATCH"
    if score < 70:
        return "NEUTRAL"
    return "POSITIVE_SETUP"


class RiskEngine:
    """Deterministic, side-effect free scoring."""

    def __init__(self, *, fresh_seconds: int = FRESH_SECONDS, stale_seconds: int = STALE_SECONDS) -> None:
        self.fresh_seconds = fresh_seconds
        self.stale_seconds = stale_seconds

    # ------------------------------------------------------------------ public

    def evaluate(
        self,
        snapshot: PairSnapshot,
        *,
        holder: HolderDistribution | None = None,
        contract: ContractInfo | None = None,
        now: int | None = None,
    ) -> RiskAssessment:
        reference = int(now if now is not None else time.time())
        findings: list[Finding] = []

        findings.extend(self._liquidity(snapshot))
        findings.extend(self._volume(snapshot))
        findings.extend(self._volume_liquidity(snapshot))
        findings.extend(self._momentum(snapshot))
        findings.extend(self._pressure(snapshot))
        findings.extend(self._activity(snapshot))
        findings.extend(self._valuation(snapshot))
        findings.extend(self._age(snapshot, reference))
        findings.extend(self._anomaly(snapshot))
        findings.extend(self._holders(holder))
        findings.extend(self._contract(contract))

        score = BASE_SCORE + sum(item.points for item in findings)
        score = max(0, min(100, score))

        completeness, missing_essential = snapshot.completeness()
        age = snapshot.data_age_seconds(reference)
        stale = age > self.stale_seconds
        freshness = 1.0 if age <= self.fresh_seconds else (0.6 if not stale else 0.0)
        txns = snapshot.txns_h24()
        sample = 0.0 if txns is None else min(1.0, txns / 50.0)
        confidence_score = round(0.5 * completeness + 0.3 * freshness + 0.2 * sample, 4)
        confidence = (
            "HIGH" if confidence_score >= 0.75
            else "MEDIUM" if confidence_score >= 0.5
            else "LOW"
        )

        missing_checks = self._missing_checks(holder, contract)
        status = score_to_status(score, confidence, stale)

        if missing_essential:
            findings.append(
                Finding(
                    code="data_gaps",
                    label="بيانات ناقصة",
                    points=0,
                    detail="حقول أساسية غير متاحة: " + ", ".join(missing_essential),
                    kind="note",
                    evidence={"missing": list(missing_essential)},
                )
            )
        if stale:
            findings.append(
                Finding(
                    code="stale_data",
                    label="بيانات قديمة",
                    points=0,
                    detail=f"عمر البيانات {age} ثانية ويتجاوز الحد {self.stale_seconds} ثانية.",
                    kind="note",
                    evidence={"age_seconds": age, "limit": self.stale_seconds},
                )
            )

        return RiskAssessment(
            token_address=snapshot.token_address,
            token_address_key=snapshot.token_address_key,
            symbol=snapshot.symbol,
            name=snapshot.name,
            pair_address=snapshot.pair_address,
            dex_id=snapshot.dex_id,
            score=score,
            status=status,
            confidence=confidence,
            confidence_score=confidence_score,
            monitoring_status=MONITORING_BY_STATUS[status],
            findings=tuple(findings),
            missing_checks=missing_checks,
            data_timestamp=snapshot.observed_at,
            data_age_seconds=age,
            stale=stale,
            source=snapshot.source,
        )

    # --------------------------------------------------------------- components

    def _liquidity(self, snapshot: PairSnapshot) -> list[Finding]:
        liquidity = snapshot.liquidity_usd
        if liquidity is None:
            return [Finding("liquidity", "السيولة", 0, "السيولة غير متاحة من المزود.", "note")]
        if liquidity < Decimal("1000"):
            return [Finding("liquidity", "السيولة", -25,
                            f"سيولة ضحلة جداً ({liquidity:.0f}$)؛ الخروج قد يكون مستحيلاً عملياً.",
                            "risk", {"liquidity_usd": str(liquidity)})]
        if liquidity < Decimal("5000"):
            return [Finding("liquidity", "السيولة", -15,
                            f"سيولة منخفضة ({liquidity:.0f}$).", "risk",
                            {"liquidity_usd": str(liquidity)})]
        if liquidity < Decimal("20000"):
            return [Finding("liquidity", "السيولة", -6,
                            f"سيولة محدودة ({liquidity:.0f}$)؛ الانزلاق قد يكون مرتفعاً.", "risk",
                            {"liquidity_usd": str(liquidity)})]
        if liquidity >= Decimal("100000"):
            return [Finding("liquidity", "السيولة", 12,
                            f"سيولة جيدة ({liquidity:.0f}$).", "positive",
                            {"liquidity_usd": str(liquidity)})]
        return [Finding("liquidity", "السيولة", 8,
                        f"سيولة مقبولة ({liquidity:.0f}$).", "positive",
                        {"liquidity_usd": str(liquidity)})]

    def _volume(self, snapshot: PairSnapshot) -> list[Finding]:
        volume = snapshot.volume_usd.get("h24")
        if volume is None:
            return [Finding("volume", "حجم التداول", 0, "حجم 24 ساعة غير متاح.", "note")]
        if volume < Decimal("1000"):
            return [Finding("volume", "حجم التداول", -12,
                            f"حجم 24 ساعة ضعيف ({volume:.0f}$).", "risk",
                            {"volume_h24": str(volume)})]
        if volume < Decimal("10000"):
            return [Finding("volume", "حجم التداول", -4,
                            f"حجم 24 ساعة محدود ({volume:.0f}$).", "risk",
                            {"volume_h24": str(volume)})]
        if volume >= Decimal("100000"):
            return [Finding("volume", "حجم التداول", 8,
                            f"حجم 24 ساعة قوي ({volume:.0f}$).", "positive",
                            {"volume_h24": str(volume)})]
        return [Finding("volume", "حجم التداول", 4,
                        f"حجم 24 ساعة ملحوظ ({volume:.0f}$).", "positive",
                        {"volume_h24": str(volume)})]

    def _volume_liquidity(self, snapshot: PairSnapshot) -> list[Finding]:
        ratio = snapshot.volume_to_liquidity()
        if ratio is None:
            return []
        if ratio > Decimal("50"):
            return [Finding("volume_liquidity", "حجم/سيولة", -12,
                            f"نسبة الحجم إلى السيولة {ratio:.1f} مرتفعة بشكل غير معتاد؛ احتمال تداول وهمي.",
                            "risk", {"ratio": str(ratio.quantize(Decimal('0.01')))})]
        if ratio > Decimal("20"):
            return [Finding("volume_liquidity", "حجم/سيولة", -6,
                            f"نسبة الحجم إلى السيولة {ratio:.1f} مرتفعة.", "risk",
                            {"ratio": str(ratio.quantize(Decimal('0.01')))})]
        if ratio < Decimal("0.01"):
            return [Finding("volume_liquidity", "حجم/سيولة", -8,
                            f"نشاط تداول شبه معدوم مقارنة بالسيولة ({ratio:.4f}).", "risk",
                            {"ratio": str(ratio.quantize(Decimal('0.0001')))})]
        if Decimal("0.5") <= ratio <= Decimal("8"):
            return [Finding("volume_liquidity", "حجم/سيولة", 5,
                            f"نسبة الحجم إلى السيولة متوازنة ({ratio:.2f}).", "positive",
                            {"ratio": str(ratio.quantize(Decimal('0.01')))})]
        return []

    def _momentum(self, snapshot: PairSnapshot) -> list[Finding]:
        h24 = snapshot.price_change_pct.get("h24")
        h1 = snapshot.price_change_pct.get("h1")
        findings: list[Finding] = []
        if h24 is None:
            findings.append(Finding("momentum", "الزخم", 0, "تغير 24 ساعة غير متاح.", "note"))
        elif h24 > Decimal("150"):
            findings.append(Finding("momentum", "الزخم", -10,
                                    f"ارتفاع يومي حاد ({h24:.1f}%)؛ خطر مطاردة السعر.", "risk",
                                    {"change_h24": str(h24)}))
        elif h24 > Decimal("50"):
            findings.append(Finding("momentum", "الزخم", -4,
                                    f"ارتفاع يومي كبير ({h24:.1f}%).", "risk",
                                    {"change_h24": str(h24)}))
        elif h24 < Decimal("-30"):
            findings.append(Finding("momentum", "الزخم", -6,
                                    f"هبوط يومي حاد ({h24:.1f}%).", "risk",
                                    {"change_h24": str(h24)}))
        elif Decimal("5") <= h24 <= Decimal("50"):
            findings.append(Finding("momentum", "الزخم", 6,
                                    f"زخم إيجابي غير متطرف ({h24:.1f}%).", "positive",
                                    {"change_h24": str(h24)}))
        if h1 is not None and h1 > Decimal("40"):
            findings.append(Finding("momentum_1h", "زخم الساعة", -4,
                                    f"قفزة سعرية حادة خلال ساعة ({h1:.1f}%).", "risk",
                                    {"change_h1": str(h1)}))
        return findings

    def _pressure(self, snapshot: PairSnapshot) -> list[Finding]:
        ratio = snapshot.buy_ratio()
        txns = snapshot.txns_h24()
        if ratio is None or txns is None:
            return [Finding("pressure", "ضغط الشراء/البيع", 0, "عدد معاملات الشراء والبيع غير متاح.", "note")]
        if txns < 20:
            return [Finding("pressure", "ضغط الشراء/البيع", 0,
                            f"عدد المعاملات ({txns}) أقل من الحد الأدنى للاستدلال (20).", "note",
                            {"txns_h24": txns})]
        if ratio < Decimal("0.30"):
            return [Finding("pressure", "ضغط الشراء/البيع", -8,
                            f"ضغط بيع واضح (نسبة الشراء {ratio:.0%}).", "risk",
                            {"buy_ratio": str(ratio.quantize(Decimal('0.0001')))})]
        if ratio > Decimal("0.65"):
            return [Finding("pressure", "ضغط الشراء/البيع", 4,
                            f"نسبة شراء مرتفعة ({ratio:.0%}).", "positive",
                            {"buy_ratio": str(ratio.quantize(Decimal('0.0001')))})]
        return []

    def _activity(self, snapshot: PairSnapshot) -> list[Finding]:
        txns = snapshot.txns_h24()
        if txns is None:
            return []
        if txns < 10:
            return [Finding("activity", "نشاط المعاملات", -10,
                            f"عدد معاملات 24 ساعة منخفض جداً ({txns}).", "risk", {"txns_h24": txns})]
        if txns < 50:
            return [Finding("activity", "نشاط المعاملات", -4,
                            f"عدد معاملات 24 ساعة محدود ({txns}).", "risk", {"txns_h24": txns})]
        if txns >= 200:
            return [Finding("activity", "نشاط المعاملات", 5,
                            f"نشاط معاملات مرتفع ({txns}).", "positive", {"txns_h24": txns})]
        return []

    def _valuation(self, snapshot: PairSnapshot) -> list[Finding]:
        ratio = snapshot.mcap_to_liquidity()
        if ratio is None:
            return []
        if ratio > Decimal("300"):
            return [Finding("valuation", "القيمة السوقية/السيولة", -10,
                            f"القيمة السوقية {ratio:.0f}× السيولة؛ هشاشة سعرية عالية.", "risk",
                            {"ratio": str(ratio.quantize(Decimal('0.01')))})]
        if ratio > Decimal("100"):
            return [Finding("valuation", "القيمة السوقية/السيولة", -5,
                            f"القيمة السوقية {ratio:.0f}× السيولة.", "risk",
                            {"ratio": str(ratio.quantize(Decimal('0.01')))})]
        if ratio <= Decimal("20"):
            return [Finding("valuation", "القيمة السوقية/السيولة", 3,
                            f"القيمة السوقية {ratio:.1f}× السيولة (مدعومة نسبياً).", "positive",
                            {"ratio": str(ratio.quantize(Decimal('0.01')))})]
        return []

    def _age(self, snapshot: PairSnapshot, now: int) -> list[Finding]:
        age = snapshot.age_seconds(now)
        if age is None:
            return [Finding("age", "عمر المجمع", 0, "تاريخ إنشاء المجمع غير متاح.", "note")]
        hours = Decimal(age) / Decimal(3600)
        if hours < 1:
            return [Finding("age", "عمر المجمع", -8,
                            f"المجمع عمره أقل من ساعة ({age} ثانية)؛ مخاطر إطلاق عالية.", "risk",
                            {"age_seconds": age})]
        if hours < 24:
            return [Finding("age", "عمر المجمع", -4,
                            f"المجمع عمره {hours:.1f} ساعة فقط.", "risk", {"age_seconds": age})]
        if hours >= Decimal("720"):
            return [Finding("age", "عمر المجمع", 6,
                            f"المجمع عمره {hours / 24:.0f} يوماً.", "positive", {"age_seconds": age})]
        if hours >= Decimal("168"):
            return [Finding("age", "عمر المجمع", 4,
                            f"المجمع عمره {hours / 24:.0f} أيام.", "positive", {"age_seconds": age})]
        return []

    def _anomaly(self, snapshot: PairSnapshot) -> list[Finding]:
        h1 = snapshot.volume_usd.get("h1")
        h24 = snapshot.volume_usd.get("h24")
        if h1 is None or h24 is None or h24 <= ZERO:
            return []
        expected = h24 / Decimal(24)
        if expected > ZERO and h1 > expected * 4:
            return [Finding("volume_spike", "قفزة حجم", -5,
                            f"حجم الساعة الأخيرة {h1:.0f}$ يتجاوز 4× متوسط الساعة ({expected:.0f}$).",
                            "risk", {"volume_h1": str(h1), "hourly_average": str(expected.quantize(Decimal('0.01')))})]
        return []

    def _holders(self, holder: HolderDistribution | None) -> list[Finding]:
        if holder is None or holder.top10_share is None:
            return []
        top10 = dec(holder.top10_share)
        if top10 > Decimal("0.90"):
            return [Finding("holders", "تركّز المحافظ", -15,
                            f"أكبر 10 محافظ تملك {top10:.0%} من العرض.", "risk",
                            {"top10_share": str(top10), "source": holder.source})]
        if top10 > Decimal("0.70"):
            return [Finding("holders", "تركّز المحافظ", -8,
                            f"أكبر 10 محافظ تملك {top10:.0%} من العرض.", "risk",
                            {"top10_share": str(top10), "source": holder.source})]
        if top10 < Decimal("0.35"):
            return [Finding("holders", "تركّز المحافظ", 5,
                            f"توزيع المحافظ متوازن نسبياً (أكبر 10: {top10:.0%}).", "positive",
                            {"top10_share": str(top10), "source": holder.source})]
        return []

    def _contract(self, contract: ContractInfo | None) -> list[Finding]:
        if contract is None:
            return []
        findings: list[Finding] = []
        if contract.ownership_revoked is True:
            findings.append(Finding("ownership", "صلاحيات المالك", 5,
                                    "الملكية مسحوبة (revoked) حسب المصدر المرفق.", "positive",
                                    {"source": contract.source}))
        elif contract.ownership_revoked is False:
            findings.append(Finding("ownership", "صلاحيات المالك", -10,
                                    "الملكية غير مسحوبة؛ المالك يستطيع تعديل سلوك العقد.", "risk",
                                    {"source": contract.source}))
        if contract.lp_locked is True or contract.lp_burned is True:
            findings.append(Finding("lp", "سيولة المجمع", 5,
                                    "السيولة مقفلة أو محروقة حسب المصدر المرفق.", "positive",
                                    {"source": contract.source}))
        elif contract.lp_locked is False and contract.lp_burned is False:
            findings.append(Finding("lp", "سيولة المجمع", -8,
                                    "لا دليل على قفل أو حرق السيولة.", "risk",
                                    {"source": contract.source}))
        return findings

    def _missing_checks(self, holder: HolderDistribution | None,
                        contract: ContractInfo | None) -> tuple[str, ...]:
        missing: list[str] = []
        if holder is None or holder.top10_share is None:
            missing.append("holder_concentration")
        if contract is None or contract.ownership_revoked is None:
            missing.append("contract_ownership")
        if contract is None or (contract.lp_locked is None and contract.lp_burned is None):
            missing.append("lp_lock_burn")
        missing.extend(["honeypot_sellability", "transfer_taxes"])
        return tuple(missing)
