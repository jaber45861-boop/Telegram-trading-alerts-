"""Signal records produced by TON ZERO strategies.

Design rules
------------
* Every value in a record comes from an observed market snapshot, the risk
  assessment, the strategy's own reasons, or the server-side paper account.
  Nothing is invented; if a required value is missing the record is not built at
  all (the caller records a skip instead).
* Stop-loss and take-profit prices are clearly labelled ``modelled`` because they
  are derived from configured risk limits, not from order-book data the provider
  cannot supply.
* ``signal_id`` is unique per record; ``dedupe_key`` is deterministic per
  (user, token, strategy, version, time bucket) so re-running a scan over the
  same snapshot cannot create duplicates.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Iterable

from ..errors import ValidationError
from ..limits import RiskLimits
from ..market.models import PairSnapshot, iso
from ..money import ZERO, dec, money_str
from ..risk.engine import UNAVAILABLE_CHECKS, RiskAssessment
from ..strategies.models import DISCLAIMER, Signal

#: Code version of the five strategies in this release.
STRATEGY_VERSION = "1.0.0"

DEFAULT_SIGNAL_TTL_SECONDS = 900
DEFAULT_WATCHLIST_LIMIT = 25
DEFAULT_REFRESH_TOKENS = 5
MAX_SIGNALS_PER_TOKEN = 5

#: Modelled take-profit distance above entry (not market data).
TAKE_PROFIT_PCT = Decimal("0.50")

#: Snapshot fields without which no signal may be produced.
REQUIRED_MARKET_FIELDS = ("price_usd", "liquidity_usd", "volume_h24", "pair_address")

#: Keys every serialised signal must expose (contract tested in the suite).
REQUIRED_SIGNAL_KEYS = (
    "signal_id",
    "user_id",
    "token_address",
    "pair_address",
    "strategy_name",
    "strategy_version",
    "direction",
    "confidence",
    "risk_score",
    "entry_conditions",
    "invalidation_conditions",
    "stop_loss",
    "take_profit_levels",
    "suggested_position_size",
    "liquidity",
    "volume",
    "price",
    "source_timestamp",
    "generated_at",
    "expires_at",
    "reasoning",
    "warnings",
    "status",
)


@dataclass(frozen=True)
class MarketGate:
    """Result of validating a snapshot before strategies may run."""

    ok: bool
    reason: str | None = None
    details: dict[str, Any] | None = None


def check_market(snapshot: PairSnapshot, *, now: int, max_price_age_seconds: int) -> MarketGate:
    """Reject non-TON, stale or incomplete snapshots before signal generation."""
    if snapshot.chain != "ton":
        return MarketGate(False, "non_ton_pair", {"chain": snapshot.chain})
    missing = []
    if snapshot.price_usd is None or snapshot.price_usd <= ZERO:
        missing.append("price_usd")
    if snapshot.liquidity_usd is None or snapshot.liquidity_usd <= ZERO:
        missing.append("liquidity_usd")
    if snapshot.volume_usd.get("h24") is None:
        missing.append("volume_h24")
    if not snapshot.pair_address:
        missing.append("pair_address")
    if not snapshot.token_address_key:
        missing.append("token_address")
    if missing:
        return MarketGate(False, "incomplete_market_data", {"missing_fields": missing})

    age = snapshot.data_age_seconds(now)
    if age > int(max_price_age_seconds):
        return MarketGate(
            False,
            "stale_market_data",
            {"age_seconds": age, "max_age_seconds": int(max_price_age_seconds)},
        )
    return MarketGate(True)


def dedupe_key(
    *,
    user_id: str,
    token_key: str,
    strategy_name: str,
    strategy_version: str,
    source_timestamp: int,
    ttl_seconds: int,
) -> str:
    """Deterministic bucket key: at most one signal per strategy per TTL window."""
    bucket = int(source_timestamp) // max(60, int(ttl_seconds))
    material = "|".join(
        [user_id, token_key, strategy_name, strategy_version, str(bucket)]
    ).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _modelled_levels(
    price: Decimal, limits: RiskLimits, direction: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    stop_pct = dec(limits.max_loss_per_trade_pct)
    tp_pct = TAKE_PROFIT_PCT
    if direction == "sell":
        stop_price = price * (Decimal(1) + stop_pct)
        tp_price = price * (Decimal(1) - tp_pct)
    else:
        stop_price = price * (Decimal(1) - stop_pct)
        tp_price = price * (Decimal(1) + tp_pct)
    stop_loss = {
        "price_usd": money_str(stop_price),
        "distance_pct": str(stop_pct),
        "basis": "limits.max_loss_per_trade_pct",
        "modelled": True,
    }
    take_profit = [
        {
            "level": 1,
            "price_usd": money_str(tp_price),
            "distance_pct": str(tp_pct),
            "basis": "signals.models.TAKE_PROFIT_PCT",
            "modelled": True,
        }
    ]
    return stop_loss, take_profit


def _warnings(assessment: RiskAssessment, signal: Signal) -> list[dict[str, str]]:
    warnings: list[dict[str, str]] = [
        {"code": "not_a_recommendation", "message": DISCLAIMER},
        {
            "code": "paper_only",
            "message": "الإشارة للإحصاء والمحاكاة فقط؛ لا تنفيذ حقيقي ولا توقيع ولا بث.",
        },
    ]
    for code in assessment.missing_checks:
        warnings.append(
            {
                "code": code,
                "message": UNAVAILABLE_CHECKS.get(code, "فحص غير متاح من مصدر البيانات الحالي."),
            }
        )
    if signal.confidence != "HIGH":
        warnings.append(
            {
                "code": "confidence",
                "message": f"ثقة البيانات {signal.confidence}؛ النتيجة أقل موثوقية.",
            }
        )
    if assessment.stale:
        warnings.append(
            {"code": "stale_data", "message": "البيانات المرصودة قديمة؛ الإشارة على وشك الانتهاء."}
        )
    return warnings


def build_signal_payload(
    *,
    signal: Signal,
    snapshot: PairSnapshot,
    assessment: RiskAssessment,
    sizing: dict[str, Any] | None,
    user_id: str,
    signal_id: str,
    now: int,
    limits: RiskLimits,
    ttl_seconds: int = DEFAULT_SIGNAL_TTL_SECONDS,
    strategy_version: str = STRATEGY_VERSION,
) -> dict[str, Any]:
    """Build the JSON contract for one signal, or raise ``ValidationError``."""
    price = snapshot.price_usd
    if price is None or price <= ZERO:
        raise ValidationError("لا يوجد سعر مرصود لبناء الإشارة.", code="price_unavailable")
    liquidity = snapshot.liquidity_usd
    if liquidity is None or liquidity <= ZERO:
        raise ValidationError("لا توجد سيولة مرصودة لبناء الإشارة.", code="liquidity_unavailable")
    volume_h24 = snapshot.volume_usd.get("h24")
    if volume_h24 is None:
        raise ValidationError("حجم 24 ساعة غير متاح لبناء الإشارة.", code="volume_unavailable")
    if not snapshot.pair_address:
        raise ValidationError("عنوان المجمع غير متاح لبناء الإشارة.", code="pair_unavailable")

    generated_at = int(now)
    expires_at = generated_at + max(60, int(ttl_seconds))
    stop_loss, take_profit_levels = _modelled_levels(dec(price), limits, signal.side)
    age = snapshot.data_age_seconds(generated_at)
    observed = iso(snapshot.observed_at)

    return {
        "signal_id": signal_id,
        "user_id": user_id,
        "symbol": snapshot.symbol or None,
        "token_address": snapshot.token_address,
        "token_key": snapshot.token_address_key,
        "pair_address": snapshot.pair_address,
        "strategy_name": signal.strategy_id,
        "strategy_label": signal.label,
        "strategy_version": strategy_version,
        "direction": signal.side,
        "signal_strength": signal.strength,
        "confidence": signal.confidence,
        "risk_score": assessment.score,
        "risk_status": assessment.status,
        "entry_conditions": [
            {"code": reason.code, "condition": reason.detail}
            for reason in signal.reasons
            if reason.kind == "positive"
        ],
        "invalidation_conditions": [
            {"condition": text} for text in signal.invalidation
        ],
        "stop_loss": stop_loss,
        "take_profit_levels": take_profit_levels,
        "suggested_position_size": (
            dict(sizing) if sizing is not None else {
                "actionable": False,
                "usd_amount": money_str(ZERO),
                "binding_constraint": "unavailable",
                "caps": {},
                "notes": ["حجم المركز غير محسوب: حساب الورق غير متاح."],
            }
        ),
        "liquidity": {"usd": money_str(liquidity), "observed_at": observed},
        "volume": {
            "h1_usd": money_str(snapshot.volume_usd.get("h1")),
            "h24_usd": money_str(volume_h24),
            "observed_at": observed,
        },
        "price": {"usd": money_str(price), "observed_at": observed},
        "source_timestamp": int(snapshot.observed_at),
        "source_timestamp_iso": observed,
        "generated_at": generated_at,
        "generated_at_iso": iso(generated_at),
        "expires_at": expires_at,
        "expires_at_iso": iso(expires_at),
        "reasoning": {
            "strategy_findings": [reason.as_dict() for reason in signal.reasons],
            "risk": {
                "score": assessment.score,
                "status": assessment.status,
                "confidence": assessment.confidence,
                "findings": [item.as_dict() for item in assessment.findings],
            },
            "context": {
                "observations": signal.observations,
                "risk_status": signal.risk_status,
                "data_age_seconds": age,
            },
        },
        "warnings": _warnings(assessment, signal),
        "status": "ACTIVE",
        "market_source": {
            "provider": snapshot.source,
            "dex": snapshot.dex_id,
            "pair_url": snapshot.pair_url or None,
            "observed_at": observed,
            "age_seconds": age,
            "verified": True,
            "estimated": False,
        },
        "execution": "paper_only",
        "disclaimer": DISCLAIMER,
    }


def expired_status(payload: dict[str, Any], now: int) -> dict[str, Any]:
    """Return the payload with an up-to-date ``status`` for ``now``."""
    fresh = dict(payload)
    expires_at = int(fresh.get("expires_at") or 0)
    expired = expires_at <= int(now) or fresh.get("status") == "EXPIRED"
    fresh["status"] = "EXPIRED" if expired else "ACTIVE"
    fresh["is_expired"] = expired
    return fresh


def summarise_reasons(skipped: Iterable[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in skipped:
        reason = str(item.get("reason") or "unknown")
        counts[reason] = counts.get(reason, 0) + 1
    return counts
