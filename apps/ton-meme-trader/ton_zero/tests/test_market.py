"""Market data adapter tests (offline, scripted transport)."""

from __future__ import annotations

import json
import unittest
from decimal import Decimal

from ton_zero.errors import NotFoundError, ProviderError, ValidationError
from ton_zero.market.dexscreener import DexScreenerProvider
from ton_zero.market.http import HttpResponse, TransportError
from ton_zero.market.service import MarketService

from .helpers import (
    FakeProvider,
    FakeTransport,
    TOKEN_ADDRESS,
    TOKEN_ADDRESS_2,
    dexscreener_pair,
    make_snapshot,
)


def _provider(transport: FakeTransport, **kwargs) -> DexScreenerProvider:
    options = {
        "timeout": 1.0,
        "max_retries": 1,
        "cache_ttl_seconds": 0,
        "rate_limit_per_minute": 600,
        "sleep": lambda seconds: None,
    }
    options.update(kwargs)
    return DexScreenerProvider(transport=transport, **options)


class DexScreenerParsingTests(unittest.TestCase):
    def test_parses_ton_pair(self):
        transport = FakeTransport([{"pairs": [dexscreener_pair()]}])
        result = _provider(transport).fetch_token_pairs(TOKEN_ADDRESS)

        self.assertEqual(len(result.pairs), 1)
        pair = result.pairs[0]
        self.assertEqual(pair.chain, "ton")
        self.assertEqual(pair.symbol, "TST")
        self.assertEqual(pair.price_usd, Decimal("0.0012"))
        self.assertEqual(pair.liquidity_usd, Decimal("52000.25"))
        self.assertEqual(pair.volume_usd["h24"], Decimal("24000.5"))
        self.assertEqual(pair.txns_h24(), 1520)
        self.assertEqual(pair.unavailable_fields, ())
        self.assertTrue(pair.pair_created_at)
        self.assertIn("/tokens/", transport.calls[0]["url"])
        self.assertEqual(transport.calls[0]["headers"]["Accept"], "application/json")

    def test_non_ton_pairs_are_filtered_out(self):
        transport = FakeTransport([{"pairs": [dexscreener_pair(chainId="ethereum")]}])
        self.assertEqual(_provider(transport).fetch_token_pairs(TOKEN_ADDRESS).pairs, ())

    def test_pair_for_a_different_token_is_dropped(self):
        other = dexscreener_pair(
            baseToken={"address": TOKEN_ADDRESS_2, "name": "Other", "symbol": "OTH"}
        )
        transport = FakeTransport([{"pairs": [other]}])
        self.assertEqual(_provider(transport).fetch_token_pairs(TOKEN_ADDRESS).pairs, ())

    def test_pair_with_invalid_token_address_is_dropped(self):
        broken = dexscreener_pair(baseToken={"address": "EQnotarealaddress", "symbol": "BAD"})
        transport = FakeTransport([{"pairs": [broken]}])
        self.assertEqual(_provider(transport).fetch_token_pairs(TOKEN_ADDRESS).pairs, ())

    def test_missing_fields_are_reported_not_invented(self):
        raw = dexscreener_pair()
        for key in ("priceUsd", "liquidity", "volume", "txns", "fdv", "marketCap"):
            raw.pop(key, None)
        transport = FakeTransport([{"pairs": [raw]}])
        pair = _provider(transport).fetch_token_pairs(TOKEN_ADDRESS).pairs[0]

        self.assertIsNone(pair.price_usd)
        self.assertIsNone(pair.liquidity_usd)
        self.assertIsNone(pair.volume_usd["h24"])
        self.assertIsNone(pair.txns_h24())
        self.assertIn("price_usd", pair.unavailable_fields)
        self.assertIn("liquidity_usd", pair.unavailable_fields)
        self.assertIn("volume_h24", pair.unavailable_fields)
        self.assertIn("txns_h24", pair.unavailable_fields)
        completeness, missing = pair.completeness()
        self.assertLess(completeness, 1.0)
        self.assertTrue(missing)

    def test_empty_pairs_list_is_not_an_error(self):
        transport = FakeTransport([{"pairs": []}])
        self.assertEqual(_provider(transport).fetch_token_pairs(TOKEN_ADDRESS).pairs, ())


class DexScreenerFailureTests(unittest.TestCase):
    def test_rate_limit_is_retried_and_retry_after_is_honoured(self):
        sleeps: list[float] = []
        transport = FakeTransport([
            HttpResponse(status=429, body=b"{}", headers={"Retry-After": "1"}),
            {"pairs": [dexscreener_pair()]},
        ])
        provider = _provider(transport, sleep=lambda seconds: sleeps.append(seconds))
        result = provider.fetch_token_pairs(TOKEN_ADDRESS)

        self.assertEqual(result.attempts, 2)
        self.assertEqual(len(result.pairs), 1)
        self.assertEqual(sleeps, [1.0])

    def test_server_error_is_retried_then_raised(self):
        transport = FakeTransport([
            HttpResponse(status=503, body=b""),
            HttpResponse(status=503, body=b""),
        ])
        with self.assertRaises(ProviderError) as ctx:
            _provider(transport).fetch_token_pairs(TOKEN_ADDRESS)
        self.assertEqual(ctx.exception.kind, "unavailable")
        self.assertEqual(ctx.exception.status, 502)

    def test_timeout_is_reported(self):
        transport = FakeTransport([TransportError("timeout"), TransportError("timeout")])
        with self.assertRaises(ProviderError) as ctx:
            _provider(transport).fetch_token_pairs(TOKEN_ADDRESS)
        self.assertEqual(ctx.exception.kind, "timeout")

    def test_malformed_json_is_rejected(self):
        transport = FakeTransport([HttpResponse(status=200, body=b"<html>not json</html>")])
        with self.assertRaises(ProviderError) as ctx:
            _provider(transport).fetch_token_pairs(TOKEN_ADDRESS)
        self.assertEqual(ctx.exception.kind, "invalid_payload")

    def test_unexpected_payload_shape_is_rejected(self):
        transport = FakeTransport([HttpResponse(status=200, body=json.dumps([1, 2, 3]).encode())])
        with self.assertRaises(ProviderError):
            _provider(transport).fetch_token_pairs(TOKEN_ADDRESS)

    def test_404_is_reported_as_not_found(self):
        transport = FakeTransport([HttpResponse(status=404, body=b"{}")])
        with self.assertRaises(ProviderError) as ctx:
            _provider(transport).fetch_token_pairs(TOKEN_ADDRESS)
        self.assertEqual(ctx.exception.kind, "not_found")


class DexScreenerCacheTests(unittest.TestCase):
    def test_cache_prevents_duplicate_calls_within_ttl(self):
        clock = [1000.0]
        transport = FakeTransport([{"pairs": [dexscreener_pair()]}])
        provider = _provider(
            transport,
            cache_ttl_seconds=20,
            now=lambda: clock[0],
            monotonic=lambda: clock[0],
        )
        first = provider.fetch_token_pairs(TOKEN_ADDRESS)
        second = provider.fetch_token_pairs(TOKEN_ADDRESS)

        self.assertFalse(first.from_cache)
        self.assertTrue(second.from_cache)
        self.assertEqual(len(transport.calls), 1)

        clock[0] += 21
        transport.responses.append({"pairs": [dexscreener_pair()]})
        third = provider.fetch_token_pairs(TOKEN_ADDRESS)
        self.assertFalse(third.from_cache)
        self.assertEqual(len(transport.calls), 2)

    def test_invalidate_clears_cache(self):
        transport = FakeTransport([{"pairs": [dexscreener_pair()]}, {"pairs": [dexscreener_pair()]}])
        provider = _provider(transport, cache_ttl_seconds=60)
        provider.fetch_token_pairs(TOKEN_ADDRESS)
        provider.invalidate(TOKEN_ADDRESS)
        result = provider.fetch_token_pairs(TOKEN_ADDRESS)
        self.assertFalse(result.from_cache)


class MarketServiceTests(unittest.TestCase):
    def test_deepest_pair_wins(self):
        shallow = make_snapshot(liquidity="10000")
        deep = make_snapshot(liquidity="90000")
        service = MarketService([FakeProvider([shallow, deep])])
        self.assertEqual(service.get_snapshot(TOKEN_ADDRESS).liquidity_usd, Decimal("90000"))

    def test_invalid_address_never_reaches_the_provider(self):
        provider = FakeProvider([make_snapshot()])
        service = MarketService([provider])
        with self.assertRaises(ValidationError):
            service.get_snapshot("not-an-address")
        self.assertEqual(provider.calls, [])

    def test_missing_pair_raises_not_found(self):
        service = MarketService([FakeProvider([])])
        with self.assertRaises(NotFoundError) as ctx:
            service.get_snapshot(TOKEN_ADDRESS)
        self.assertEqual(ctx.exception.code, "pair_not_found")

    def test_all_providers_failing_is_a_provider_error(self):
        service = MarketService([
            FakeProvider(error=ProviderError("down", kind="timeout")),
            FakeProvider(error=ProviderError("down", kind="unavailable")),
        ])
        with self.assertRaises(ProviderError) as ctx:
            service.get_snapshot(TOKEN_ADDRESS)
        self.assertEqual(ctx.exception.status, 503)

    def test_one_provider_failure_falls_back_to_the_other(self):
        service = MarketService([
            FakeProvider(error=ProviderError("down", kind="timeout")),
            FakeProvider([make_snapshot()]),
        ])
        self.assertEqual(service.get_snapshot(TOKEN_ADDRESS).symbol, "TST")

    def test_safe_variant_returns_error_code_instead_of_raising(self):
        service = MarketService([FakeProvider(error=ProviderError("down", kind="timeout"))])
        snapshot, error = service.get_snapshot_safe(TOKEN_ADDRESS)
        self.assertIsNone(snapshot)
        self.assertEqual(error, "provider_error")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
