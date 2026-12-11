"""Shared test fixtures.

Everything here is synthetic and labelled as such: no test depends on the live
DexScreener API, so the suite is deterministic and offline.
"""

from __future__ import annotations

import base64
import json
import secrets
import tempfile
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping

from ton_zero.config import Settings
from ton_zero.errors import ProviderError
from ton_zero.market.dexscreener import FetchResult
from ton_zero.market.http import HttpResponse, TransportError
from ton_zero.market.models import PairSnapshot
from ton_zero.ton import crc16_xmodem

D = Decimal


def friendly_address(
    seed: bytes = b"\x01" * 32,
    *,
    bounceable: bool = True,
    testnet: bool = False,
    workchain: int = 0,
) -> str:
    """Build a checksum-correct user-friendly TON address for tests."""
    tag = 0x11 if bounceable else 0x51
    if testnet:
        tag |= 0x80
    body = bytes([tag]) + int(workchain).to_bytes(1, "big", signed=True) + seed
    payload = body + crc16_xmodem(body).to_bytes(2, "big")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


#: Real, checksum-valid mainnet addresses (not real tokens).
TOKEN_ADDRESS = friendly_address(b"\x01" * 32)
TOKEN_ADDRESS_2 = friendly_address(b"\x02" * 32)
TOKEN_RAW = "0:" + "01" * 32
TOKEN_RAW_2 = "0:" + "02" * 32


def make_snapshot(
    *,
    address: str = TOKEN_ADDRESS,
    symbol: str = "TST",
    price: str = "0.0010",
    liquidity: str = "50000",
    volume_h1: str = "1200",
    volume_h24: str = "24000",
    change_h1: str = "3",
    change_h24: str = "18",
    buys: int = 40,
    sells: int = 25,
    observed_at: int | None = None,
    age_seconds: int = 0,
    pair_created_at: int | None = None,
    source: str = "test",
) -> PairSnapshot:
    now = int(time.time()) if observed_at is None else int(observed_at)
    key = TOKEN_RAW if address == TOKEN_ADDRESS else TOKEN_RAW_2
    return PairSnapshot(
        source=source,
        token_address=address,
        token_address_key=key,
        name="Test Token",
        symbol=symbol,
        pair_address="pair-" + key[-6:],
        dex_id="stonfi",
        price_usd=D(price),
        liquidity_usd=D(liquidity),
        volume_usd={
            "m5": D(volume_h1) / 12,
            "h1": D(volume_h1),
            "h6": D(volume_h1) * 6,
            "h24": D(volume_h24),
        },
        price_change_pct={
            "m5": D("0.5"),
            "h1": D(change_h1),
            "h6": D("8"),
            "h24": D(change_h24),
        },
        buys={"m5": buys // 12, "h1": buys, "h6": buys * 6, "h24": buys * 24},
        sells={"m5": sells // 12, "h1": sells, "h6": sells * 6, "h24": sells * 24},
        market_cap_usd=D("600000"),
        fdv_usd=D("600000"),
        pair_created_at=pair_created_at if pair_created_at is not None else now - 86400 * 10,
        observed_at=now - int(age_seconds),
    )


#: One random secret per test process: random every run, but stable while the
#: suite reopens the same database (session token hashes must keep matching).
TEST_SESSION_SECRET = "test-" + secrets.token_hex(24)


def make_settings(db_path: str | Path | None = None, **overrides: str) -> Settings:
    env = {
        "TON_ZERO_ENV": "development",
        "TON_ZERO_SESSION_SECRET": TEST_SESSION_SECRET,
        "TON_ZERO_DB": str(db_path or Path(tempfile.mkdtemp()) / "ton_zero.sqlite3"),
        # Tests exercise many auth calls from 127.0.0.1; suite-specific limits
        # are asserted explicitly by the rate-limit tests.
        "TON_ZERO_LOGIN_RATE_LIMIT": "600",
    }
    env.update(overrides)
    return Settings.from_env(env)


def temp_db_path() -> Path:
    return Path(tempfile.mkdtemp(prefix="ton-zero-test-")) / "ton_zero.sqlite3"


class FakeTransport:
    """Queue of scripted responses; records every requested URL."""

    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def request(self, url: str, *, method: str = "GET", headers: Mapping[str, str] | None = None,
                timeout: float = 8.0) -> HttpResponse:
        self.calls.append({"url": url, "method": method, "headers": dict(headers or {})})
        if not self.responses:
            raise AssertionError("FakeTransport exhausted: unexpected extra HTTP call")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, HttpResponse):
            return item
        return HttpResponse(status=200, body=json.dumps(item).encode("utf-8"))


def dexscreener_pair(**overrides: Any) -> dict[str, Any]:
    pair: dict[str, Any] = {
        "chainId": "ton",
        "dexId": "stonfi",
        "url": "https://dexscreener.com/ton/pair123",
        "pairAddress": "pair123",
        "baseToken": {"address": TOKEN_ADDRESS, "name": "Test Token", "symbol": "TST"},
        "quoteToken": {"address": "ton", "name": "Toncoin", "symbol": "TON"},
        "priceUsd": "0.0012",
        "priceChange": {"m5": "0.4", "h1": "2.5", "h6": "7.1", "h24": "16.4"},
        "volume": {"h24": "24000.5", "h6": "6000.2", "h1": "1200.9", "m5": "100.1"},
        "txns": {
            "m5": {"buys": 6, "sells": 3},
            "h1": {"buys": 40, "sells": 22},
            "h6": {"buys": 240, "sells": 150},
            "h24": {"buys": 900, "sells": 620},
        },
        "liquidity": {"usd": "52000.25", "base": 21000000, "quote": 9000},
        "fdv": 700000,
        "marketCap": 650000,
        "pairCreatedAt": 1700000000000,
    }
    pair.update(overrides)
    return pair


class FakeProvider:
    """Market provider that returns a fixed snapshot list, or raises."""

    name = "fake"

    def __init__(self, snapshots: list[PairSnapshot] | None = None,
                 error: ProviderError | None = None) -> None:
        self.snapshots = list(snapshots or [])
        self.error = error
        self.calls: list[str] = []

    def fetch_token_pairs(self, address: str) -> FetchResult:
        self.calls.append(address)
        if self.error is not None:
            raise self.error
        return FetchResult(
            pairs=tuple(self.snapshots),
            from_cache=False,
            attempts=1,
            fetched_at=int(time.time()),
        )
