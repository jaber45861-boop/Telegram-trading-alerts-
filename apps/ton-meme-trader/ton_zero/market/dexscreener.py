"""DexScreener provider adapter.

Design notes
------------
* TON-only: every pair is filtered on ``chainId == "ton"`` and its token address
  is validated with the TON checksum parser before it is accepted.
* Timeouts, bounded retries with exponential backoff, ``Retry-After`` support,
  a token-bucket rate limit and a short TTL cache.
* Nothing is fabricated: unparsable fields become ``None`` and are listed in
  ``unavailable_fields``; pairs whose token address is invalid are dropped.
* DexScreener cannot prove contract safety, sellability, LP lock state or holder
  distribution. Those stay "unavailable" unless a separate adapter supplies them.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Mapping

from ..errors import ProviderError, ValidationError
from ..money import ZERO, dec
from ..ton import address_key, parse_ton_address
from .http import HttpResponse, TransportError, UrllibTransport
from .models import PairSnapshot
from .ratelimit import TokenBucket

LOG = logging.getLogger("ton_zero.market")

TON_CHAIN = "ton"
NATIVE_TON = "ton"
MAX_BACKOFF_SECONDS = 8.0
MIN_PAIR_CREATED_AT = 1_500_000_000  # sanity floor (2017): anything below is bogus


@dataclass(frozen=True)
class FetchResult:
    pairs: tuple[PairSnapshot, ...]
    from_cache: bool
    attempts: int
    fetched_at: int


def _decimal_or_none(value: Any, *, minimum: Decimal | None = None) -> Decimal | None:
    parsed = dec(value, default=Decimal("NaN"))
    if not parsed.is_finite():
        return None
    if minimum is not None and parsed < minimum:
        return None
    return parsed


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


class DexScreenerProvider:
    name = "dexscreener"
    base_url = "https://api.dexscreener.com/latest/dex"

    def __init__(
        self,
        transport: Any | None = None,
        *,
        timeout: float = 8.0,
        max_retries: int = 2,
        backoff_seconds: float = 0.75,
        cache_ttl_seconds: int = 20,
        rate_limit_per_minute: int = 60,
        now=time.time,
        monotonic=time.monotonic,
        sleep=time.sleep,
    ) -> None:
        self.transport = transport or UrllibTransport()
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self.backoff_seconds = backoff_seconds
        self.cache_ttl_seconds = max(0, int(cache_ttl_seconds))
        self.now = now
        self.sleep = sleep
        self._limiter = TokenBucket(rate_limit_per_minute, clock=monotonic)
        self._cache: dict[str, tuple[int, tuple[PairSnapshot, ...]]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ public

    def fetch_token_pairs(self, address: str) -> FetchResult:
        key = address_key(address)
        cached = self._cache_get(key)
        if cached is not None:
            return FetchResult(pairs=cached, from_cache=True, attempts=0, fetched_at=self.now_int())

        url = f"{self.base_url}/tokens/{_quote(address)}"
        response, attempts = self._request_with_retries(url)
        snapshots = self._parse_pairs(response, address)
        observed_at = self.now_int()
        snapshots = tuple(
            PairSnapshot(**{**snapshot.__dict__, "observed_at": observed_at}) for snapshot in snapshots
        )
        if self.cache_ttl_seconds:
            with self._lock:
                self._cache[key] = (observed_at, snapshots)
        return FetchResult(pairs=snapshots, from_cache=False, attempts=attempts, fetched_at=observed_at)

    def invalidate(self, address: str | None = None) -> None:
        with self._lock:
            if address is None:
                self._cache.clear()
            else:
                self._cache.pop(address_key(address), None)

    def now_int(self) -> int:
        return int(self.now())

    # ----------------------------------------------------------------- internals

    def _cache_get(self, key: str) -> tuple[PairSnapshot, ...] | None:
        if not self.cache_ttl_seconds:
            return None
        with self._lock:
            entry = self._cache.get(key)
        if not entry:
            return None
        fetched_at, snapshots = entry
        if self.now_int() - fetched_at > self.cache_ttl_seconds:
            return None
        return snapshots

    def _request_with_retries(self, url: str) -> tuple[HttpResponse, int]:
        last_error: ProviderError | None = None
        attempts = self.max_retries + 1
        for attempt in range(1, attempts + 1):
            wait = self._limiter.take()
            if wait > 0:
                self.sleep(min(wait, MAX_BACKOFF_SECONDS))

            try:
                response = self.transport.request(
                    url,
                    headers={
                        "Accept": "application/json",
                        "User-Agent": "TON-ZERO/1.0 (+https://market-tasks.com)",
                    },
                    timeout=self.timeout,
                )
            except TransportError as error:
                last_error = ProviderError(
                    f"تعذر الاتصال بمزود السوق: {error}",
                    kind="timeout" if "timeout" in str(error).lower() else "unavailable",
                    provider=self.name,
                )
                if attempt < attempts:
                    self.sleep(self._backoff(attempt))
                    continue
                raise last_error from error

            if response.status == 200:
                return response, attempt

            if response.status == 429:
                retry_after = _retry_after(response.headers)
                last_error = ProviderError(
                    "مزود السوق يحدّ الطلبات الآن (429). أعد المحاولة بعد قليل.",
                    kind="rate_limited",
                    provider=self.name,
                    retry_after=retry_after,
                    status=429,
                )
                if attempt < attempts:
                    self.sleep(min(retry_after or self._backoff(attempt), MAX_BACKOFF_SECONDS))
                    continue
                raise last_error

            if response.status >= 500:
                last_error = ProviderError(
                    f"مزود السوق أعاد خطأ خادم (HTTP {response.status}).",
                    kind="unavailable",
                    provider=self.name,
                    status=502,
                )
                if attempt < attempts:
                    self.sleep(self._backoff(attempt))
                    continue
                raise last_error

            if response.status == 404:
                raise ProviderError(
                    "مزود السوق لا يعرف هذا العنوان.",
                    kind="not_found",
                    provider=self.name,
                    status=404,
                )

            raise ProviderError(
                f"مزود السوق رفض الطلب (HTTP {response.status}).",
                kind="invalid_response",
                provider=self.name,
                status=502,
            )

        raise last_error or ProviderError("فشل الاتصال بمزود السوق.", provider=self.name)

    def _backoff(self, attempt: int) -> float:
        return min(MAX_BACKOFF_SECONDS, self.backoff_seconds * (2 ** (attempt - 1)))

    def _parse_pairs(self, response: HttpResponse, requested_address: str) -> list[PairSnapshot]:
        try:
            payload = response.json()
        except (ValueError, UnicodeDecodeError) as error:
            raise ProviderError(
                "استجابة مزود السوق غير صالحة (JSON).",
                kind="invalid_payload",
                provider=self.name,
            ) from error
        if not isinstance(payload, Mapping):
            raise ProviderError(
                "استجابة مزود السوق غير متوقعة.",
                kind="invalid_payload",
                provider=self.name,
            )
        raw_pairs = payload.get("pairs")
        if raw_pairs is None:
            return []
        if not isinstance(raw_pairs, list):
            raise ProviderError(
                "حقل pairs في استجابة المزود غير صالح.",
                kind="invalid_payload",
                provider=self.name,
            )

        requested_key = address_key(requested_address)
        snapshots: list[PairSnapshot] = []
        for raw in raw_pairs:
            snapshot = self._parse_pair(raw, requested_key)
            if snapshot is not None:
                snapshots.append(snapshot)
        return snapshots

    def _parse_pair(self, raw: Any, requested_key: str) -> PairSnapshot | None:
        if not isinstance(raw, Mapping):
            return None
        if str(raw.get("chainId", "")).lower() != TON_CHAIN:
            return None
        pair_address = str(raw.get("pairAddress") or "").strip()
        if not pair_address:
            return None
        token = _select_token(raw)
        if token is None:
            return None
        address = str(token.get("address") or "").strip()
        try:
            parsed_token = parse_ton_address(address)
        except ValidationError:
            LOG.warning("dropping dex pair with invalid TON token address: %s", pair_address)
            return None
        token_key = parsed_token.raw
        if requested_key and token_key != requested_key:
            # The provider returned a different asset than the one requested.
            return None

        unavailable: list[str] = []

        price = _decimal_or_none(raw.get("priceUsd"), minimum=ZERO)
        if price is None or price <= ZERO:
            unavailable.append("price_usd")
            price = None

        liquidity_block = raw.get("liquidity") if isinstance(raw.get("liquidity"), Mapping) else {}
        liquidity = _decimal_or_none(liquidity_block.get("usd"), minimum=ZERO)
        if liquidity is None:
            unavailable.append("liquidity_usd")

        volume_block = raw.get("volume") if isinstance(raw.get("volume"), Mapping) else {}
        volume: dict[str, Decimal | None] = {}
        for timeframe in ("m5", "h1", "h6", "h24"):
            value = _decimal_or_none(volume_block.get(timeframe), minimum=ZERO)
            volume[timeframe] = value
            if value is None and timeframe == "h24":
                unavailable.append("volume_h24")

        change_block = raw.get("priceChange") if isinstance(raw.get("priceChange"), Mapping) else {}
        changes: dict[str, Decimal | None] = {
            timeframe: _decimal_or_none(change_block.get(timeframe))
            for timeframe in ("m5", "h1", "h6", "h24")
        }
        if changes["h24"] is None:
            unavailable.append("price_change_h24")

        txns_block = raw.get("txns") if isinstance(raw.get("txns"), Mapping) else {}
        buys: dict[str, int | None] = {}
        sells: dict[str, int | None] = {}
        for timeframe in ("m5", "h1", "h6", "h24"):
            bucket = txns_block.get(timeframe) if isinstance(txns_block.get(timeframe), Mapping) else {}
            buys[timeframe] = _int_or_none(bucket.get("buys"))
            sells[timeframe] = _int_or_none(bucket.get("sells"))
        if buys["h24"] is None and sells["h24"] is None:
            unavailable.append("txns_h24")

        created_ms = _int_or_none(raw.get("pairCreatedAt"))
        created_at: int | None = None
        if created_ms is not None:
            seconds = created_ms // 1000 if created_ms > 10_000_000_000 else created_ms
            if seconds >= MIN_PAIR_CREATED_AT and seconds <= self.now_int() + 300:
                created_at = seconds
        if created_at is None:
            unavailable.append("pair_created_at")

        dex_id = str(raw.get("dexId") or "").strip()
        if not dex_id:
            unavailable.append("dex_id")

        # Snapshots with missing fields are kept on purpose: the risk engine needs
        # to see what is unavailable so it can lower confidence honestly.
        return PairSnapshot(
            source=self.name,
            token_address=address,
            token_address_key=token_key,
            name=str(token.get("name") or "").strip(),
            symbol=str(token.get("symbol") or "").strip(),
            pair_address=pair_address,
            dex_id=dex_id,
            price_usd=price,
            liquidity_usd=liquidity,
            volume_usd=volume,
            price_change_pct=changes,
            buys=buys,
            sells=sells,
            market_cap_usd=_decimal_or_none(raw.get("marketCap"), minimum=ZERO),
            fdv_usd=_decimal_or_none(raw.get("fdv"), minimum=ZERO),
            pair_created_at=created_at,
            observed_at=self.now_int(),
            base_symbol=str((raw.get("baseToken") or {}).get("symbol") or "").strip(),
            quote_symbol=str((raw.get("quoteToken") or {}).get("symbol") or "").strip(),
            pair_url=str(raw.get("url") or ""),
            raw_volume_keys=tuple(sorted(volume_block.keys())) if volume_block else (),
            unavailable_fields=tuple(unavailable),
        )


def _select_token(raw: Mapping[str, Any]) -> Mapping[str, Any] | None:
    base = raw.get("baseToken") if isinstance(raw.get("baseToken"), Mapping) else None
    quote = raw.get("quoteToken") if isinstance(raw.get("quoteToken"), Mapping) else None
    if base is None and quote is None:
        return None
    if base is not None and str(base.get("address", "")).lower() != NATIVE_TON:
        return base
    return quote


def _retry_after(headers: Mapping[str, str]) -> float | None:
    for key, value in (headers or {}).items():
        if str(key).lower() == "retry-after":
            try:
                parsed = float(str(value).strip())
            except (TypeError, ValueError):
                return None
            return parsed if parsed >= 0 else None
    return None


def _quote(value: str) -> str:
    from urllib.parse import quote

    return quote(str(value), safe="")


def describe_provider_error(error: ProviderError) -> dict[str, Any]:
    return {
        "code": error.code,
        "kind": error.kind,
        "provider": error.provider,
        "retry_after": error.retry_after,
        "message": error.message,
    }


__all__ = ["DexScreenerProvider", "FetchResult", "describe_provider_error"]
