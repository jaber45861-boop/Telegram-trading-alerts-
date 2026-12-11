"""Normalized market snapshot.

A snapshot only ever contains values the provider actually returned. Missing or
unparsable fields stay ``None`` and appear in ``unavailable_fields`` — TON ZERO
never invents market data.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Mapping, Sequence

from ..money import ZERO, dec, money_str, qty_str

TIMEFRAMES = ("m5", "h1", "h6", "h24")

#: Fields without which an analysis can only be LOW_CONFIDENCE.
ESSENTIAL_FIELDS = (
    "price_usd",
    "liquidity_usd",
    "volume_h24",
    "price_change_h24",
    "txns_h24",
    "pair_created_at",
    "pair_address",
    "dex_id",
)


def iso(ts: int | None) -> str | None:
    if ts is None:
        return None
    return _dt.datetime.fromtimestamp(int(ts), tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class HolderDistribution:
    """Holder data is optional: no default TON source can verify it."""

    top1_share: Decimal | None = None
    top5_share: Decimal | None = None
    top10_share: Decimal | None = None
    holder_count: int | None = None
    hhi: Decimal | None = None
    source: str = "unavailable"


@dataclass(frozen=True)
class ContractInfo:
    """Ownership/permission data is optional and must come from a verified source."""

    owner_address: str | None = None
    ownership_revoked: bool | None = None
    mintable: bool | None = None
    lp_locked: bool | None = None
    lp_burned: bool | None = None
    source: str = "unavailable"


@dataclass(frozen=True)
class PairSnapshot:
    source: str
    token_address: str
    token_address_key: str
    name: str
    symbol: str
    pair_address: str
    dex_id: str
    price_usd: Decimal | None
    liquidity_usd: Decimal | None
    volume_usd: Mapping[str, Decimal | None]
    price_change_pct: Mapping[str, Decimal | None]
    buys: Mapping[str, int | None]
    sells: Mapping[str, int | None]
    market_cap_usd: Decimal | None
    fdv_usd: Decimal | None
    pair_created_at: int | None
    observed_at: int
    base_symbol: str = ""
    quote_symbol: str = "TON"
    chain: str = "ton"
    pair_url: str = ""
    raw_volume_keys: tuple[str, ...] = ()
    unavailable_fields: tuple[str, ...] = field(default_factory=tuple)

    # --------------------------------------------------------------- derived

    def txns_h24(self) -> int | None:
        buys, sells = self.buys.get("h24"), self.sells.get("h24")
        if buys is None and sells is None:
            return None
        return int(buys or 0) + int(sells or 0)

    def buy_ratio(self) -> Decimal | None:
        buys, sells = self.buys.get("h24"), self.sells.get("h24")
        if buys is None or sells is None:
            return None
        total = buys + sells
        if total <= 0:
            return None
        return Decimal(int(buys)) / Decimal(total)

    def volume_to_liquidity(self) -> Decimal | None:
        volume = self.volume_usd.get("h24")
        if volume is None or not self.liquidity_usd or self.liquidity_usd <= ZERO:
            return None
        return volume / self.liquidity_usd

    def mcap_to_liquidity(self) -> Decimal | None:
        base = self.market_cap_usd if self.market_cap_usd and self.market_cap_usd > ZERO else self.fdv_usd
        if base is None or not self.liquidity_usd or self.liquidity_usd <= ZERO:
            return None
        return base / self.liquidity_usd

    def age_seconds(self, now: int | None = None) -> int | None:
        if self.pair_created_at is None:
            return None
        reference = self.observed_at if now is None else now
        return max(0, int(reference) - int(self.pair_created_at))

    def age_hours(self, now: int | None = None) -> Decimal | None:
        age = self.age_seconds(now)
        return None if age is None else Decimal(age) / Decimal(3600)

    def is_stale(self, now: int, max_age_seconds: int) -> bool:
        return (int(now) - int(self.observed_at)) > int(max_age_seconds)

    def data_age_seconds(self, now: int) -> int:
        return max(0, int(now) - int(self.observed_at))

    def completeness(self) -> tuple[float, tuple[str, ...]]:
        """Fraction of essential fields that carry a real value."""
        missing: list[str] = []
        for name in ESSENTIAL_FIELDS:
            if name == "volume_h24" and self.volume_usd.get("h24") is None:
                missing.append(name)
            elif name == "price_change_h24" and self.price_change_pct.get("h24") is None:
                missing.append(name)
            elif name == "txns_h24" and self.txns_h24() is None:
                missing.append(name)
            elif name == "price_usd" and not (self.price_usd and self.price_usd > ZERO):
                missing.append(name)
            elif name == "liquidity_usd" and not (self.liquidity_usd and self.liquidity_usd > ZERO):
                missing.append(name)
            elif name == "pair_created_at" and self.pair_created_at is None:
                missing.append(name)
            elif name == "pair_address" and not self.pair_address:
                missing.append(name)
            elif name == "dex_id" and not self.dex_id:
                missing.append(name)
        return (len(ESSENTIAL_FIELDS) - len(missing)) / len(ESSENTIAL_FIELDS), tuple(missing)

    # ------------------------------------------------------------------ json

    def market_block(self) -> dict[str, Any]:
        return {
            "price_usd": money_str(self.price_usd),
            "liquidity_usd": money_str(self.liquidity_usd),
            "volume_usd": {tf: money_str(self.volume_usd.get(tf)) for tf in TIMEFRAMES},
            "price_change_pct": {
                tf: (None if self.price_change_pct.get(tf) is None else str(self.price_change_pct[tf]))
                for tf in TIMEFRAMES
            },
            "txns": {
                tf: {"buys": self.buys.get(tf), "sells": self.sells.get(tf)} for tf in TIMEFRAMES
            },
            "market_cap_usd": money_str(self.market_cap_usd),
            "fdv_usd": money_str(self.fdv_usd),
            "volume_to_liquidity": (
                None if self.volume_to_liquidity() is None
                else str(self.volume_to_liquidity().quantize(Decimal("0.0001")))
            ),
            "mcap_to_liquidity": (
                None if self.mcap_to_liquidity() is None
                else str(self.mcap_to_liquidity().quantize(Decimal("0.0001")))
            ),
            "buy_ratio_h24": (
                None if self.buy_ratio() is None
                else str(self.buy_ratio().quantize(Decimal("0.0001")))
            ),
            "txns_h24": self.txns_h24(),
        }

    def as_dict(self, now: int | None = None) -> dict[str, Any]:
        reference = self.observed_at if now is None else int(now)
        age = self.age_seconds(reference)
        completeness, missing = self.completeness()
        return {
            "chain": self.chain,
            "token": {
                "address": self.token_address,
                "address_key": self.token_address_key,
                "name": self.name,
                "symbol": self.symbol,
            },
            "pair": {
                "address": self.pair_address,
                "dex": self.dex_id,
                "base_symbol": self.base_symbol,
                "quote_symbol": self.quote_symbol,
                "url": self.pair_url,
                "created_at": iso(self.pair_created_at),
                "age_seconds": age,
            },
            "market": self.market_block(),
            "provenance": {
                "source": self.source,
                "observed_at": iso(self.observed_at),
                "observed_at_epoch": self.observed_at,
                "data_age_seconds": self.data_age_seconds(reference),
                "completeness": round(completeness, 4),
                "unavailable_fields": list(self.unavailable_fields),
                "missing_essential_fields": list(missing),
                "verified": True,
                "estimated": False,
            },
        }


def holder_concentration(shares: Sequence[Decimal | float | int | str]) -> HolderDistribution:
    """Compute top-1/5/10 share and HHI from holder balances.

    Shares are normalized by the sum of the supplied balances, so callers can
    pass raw balances. Only holders that were supplied are counted; the caller
    must label the data source and must not present the result as complete.
    """
    values = [dec(value) for value in shares]
    values = [value for value in values if value > ZERO]
    total = sum(values, ZERO)
    if not values or total <= ZERO:
        return HolderDistribution()
    ordered = sorted(values, reverse=True)

    def share(count: int) -> Decimal:
        return (sum(ordered[:count], ZERO) / total).quantize(Decimal("0.0001"))

    hhi = sum(((value / total) ** 2 for value in ordered), ZERO).quantize(Decimal("0.000001"))
    return HolderDistribution(
        top1_share=share(1),
        top5_share=share(5),
        top10_share=share(10),
        holder_count=len(ordered),
        hhi=hhi,
        source="supplied",
    )


def qty_json(value: Decimal | None) -> str | None:
    return qty_str(value)
