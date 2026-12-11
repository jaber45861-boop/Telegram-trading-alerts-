"""Signal service tests: contract, gates, dedupe, expiry, isolation."""

from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal

from ton_zero.errors import NotFoundError, ProviderError, TonZeroError, ValidationError
from ton_zero.limits import RiskLimits
from ton_zero.market.models import PairSnapshot
from ton_zero.market.service import MarketService
from ton_zero.money import money_str
from ton_zero.paper.engine import PaperEngine
from ton_zero.risk.engine import RiskEngine
from ton_zero.signals.history import ObservationHistory
from ton_zero.signals.models import REQUIRED_SIGNAL_KEYS, STRATEGY_VERSION
from ton_zero.signals.service import SignalService
from ton_zero.signals.store import SignalStore
from ton_zero.storage import Database
from ton_zero.strategies.engine import StrategyEngine
from ton_zero.strategies.momentum import MomentumStrategy

from .helpers import (
    FakeProvider,
    TOKEN_ADDRESS,
    TOKEN_ADDRESS_2,
    TOKEN_RAW,
    make_settings,
    make_snapshot,
    temp_db_path,
)

NOW = 1_700_000_000
D = Decimal


class BrokenStrategy:
    """A strategy that raises, to prove failure isolation."""

    id = "broken"
    label = "استراتيجية معطوبة"
    description = "test double"

    def evaluate(self, context):
        raise RuntimeError("boom")


def warm(history: ObservationHistory, *, address: str = TOKEN_ADDRESS, end: int = NOW - 60) -> None:
    for index, price in enumerate(("0.00100", "0.00102", "0.00104")):
        history.add(
            make_snapshot(
                address=address,
                price=price,
                liquidity="40000",
                observed_at=end - (2 - index) * 60,
            )
        )


def build(
    *,
    provider: FakeProvider | None = None,
    ttl: int = 900,
    clock: int = NOW,
    strategies: StrategyEngine | None = None,
):
    settings = make_settings(temp_db_path())
    db = Database(settings.db_path)
    db.migrate()
    store = SignalStore(db)
    store.migrate()
    history = ObservationHistory()
    service = SignalService(
        store=store,
        market=MarketService([provider or FakeProvider([make_snapshot(observed_at=NOW)])]),
        risk=RiskEngine(stale_seconds=180),
        strategies=strategies or StrategyEngine(),
        paper=PaperEngine(db, RiskLimits()),
        limits=RiskLimits(),
        history=history,
        ttl_seconds=ttl,
        clock=lambda: clock,
    )
    return service, store, history


def current_snapshot(**overrides) -> PairSnapshot:
    defaults = dict(
        address=TOKEN_ADDRESS,
        price="0.0012",
        liquidity="52000",
        volume_h1="3000",
        volume_h24="24000",
        observed_at=NOW,
    )
    defaults.update(overrides)
    return make_snapshot(**defaults)


class SignalContractTests(unittest.TestCase):
    def test_signal_contains_every_required_field(self):
        service, store, history = build()
        warm(history)
        outcome = service.generate_for_token("tg:1", current_snapshot())

        self.assertTrue(outcome["created"], outcome["skipped"])
        payload = outcome["created"][0]
        for key in REQUIRED_SIGNAL_KEYS:
            self.assertIn(key, payload)

        self.assertEqual(payload["user_id"], "tg:1")
        self.assertEqual(payload["strategy_version"], STRATEGY_VERSION)
        self.assertEqual(payload["status"], "ACTIVE")
        self.assertEqual(payload["direction"], "buy")
        self.assertEqual(payload["execution"], "paper_only")
        self.assertIsInstance(payload["risk_score"], int)
        self.assertEqual(payload["source_timestamp"], NOW)
        self.assertEqual(payload["expires_at"], payload["generated_at"] + 900)
        self.assertTrue(payload["entry_conditions"])
        self.assertTrue(payload["invalidation_conditions"])
        self.assertTrue(payload["warnings"])
        self.assertIn("strategy_findings", payload["reasoning"])
        self.assertTrue(store.count_signals("tg:1") >= 1)

    def test_numeric_values_come_from_the_snapshot(self):
        snapshot = current_snapshot()
        service, _, history = build()
        warm(history)
        payload = service.generate_for_token("tg:1", snapshot)["created"][0]

        self.assertEqual(payload["price"]["usd"], money_str(snapshot.price_usd))
        self.assertEqual(payload["liquidity"]["usd"], money_str(snapshot.liquidity_usd))
        self.assertEqual(payload["volume"]["h24_usd"], money_str(snapshot.volume_usd["h24"]))
        self.assertEqual(payload["pair_address"], snapshot.pair_address)
        self.assertEqual(payload["token_address"], snapshot.token_address)
        self.assertEqual(payload["suggested_position_size"]["caps"]["max_position_usd"], "250.00000000")

    def test_modelled_levels_are_labelled(self):
        service, _, history = build()
        warm(history)
        payload = service.generate_for_token("tg:1", current_snapshot())["created"][0]

        self.assertTrue(payload["stop_loss"]["modelled"])
        self.assertTrue(payload["take_profit_levels"][0]["modelled"])
        self.assertLess(D(payload["stop_loss"]["price_usd"]), D(payload["price"]["usd"]))
        self.assertGreater(D(payload["take_profit_levels"][0]["price_usd"]), D(payload["price"]["usd"]))

    def test_missing_checks_are_surfaced_as_warnings(self):
        service, _, history = build()
        warm(history)
        payload = service.generate_for_token("tg:1", current_snapshot())["created"][0]
        codes = {warning["code"] for warning in payload["warnings"]}
        self.assertIn("holder_concentration", codes)
        self.assertIn("honeypot_sellability", codes)
        self.assertIn("paper_only", codes)


class MarketGateTests(unittest.TestCase):
    def test_stale_data_is_rejected(self):
        service, store, history = build()
        warm(history)
        outcome = service.generate_for_token("tg:1", current_snapshot(observed_at=NOW - 600))
        self.assertEqual(outcome["created"], [])
        self.assertEqual(outcome["skipped"]["reason"], "stale_market_data")
        self.assertEqual(store.count_signals("tg:1"), 0)

    def test_missing_market_fields_are_rejected(self):
        service, _, history = build()
        warm(history)
        sparse = replace(current_snapshot(), volume_usd={}, liquidity_usd=None)
        outcome = service.generate_for_token("tg:1", sparse)
        self.assertEqual(outcome["skipped"]["reason"], "incomplete_market_data")
        self.assertIn("volume_h24", outcome["skipped"]["details"]["missing_fields"])
        self.assertIn("liquidity_usd", outcome["skipped"]["details"]["missing_fields"])

    def test_non_ton_pair_is_rejected(self):
        service, _, history = build()
        warm(history)
        outcome = service.generate_for_token(
            "tg:1", replace(current_snapshot(), chain="ethereum")
        )
        self.assertEqual(outcome["skipped"]["reason"], "non_ton_pair")

    def test_high_risk_pair_gets_no_signal(self):
        service, _, _ = build()
        risky = make_snapshot(liquidity="800", volume_h1="10", volume_h24="20", buys=1, sells=0,
                              observed_at=NOW)
        outcome = service.generate_for_token("tg:1", risky)
        self.assertEqual(outcome["created"], [])
        self.assertEqual(outcome["skipped"]["reason"], "risk_blocked")
        self.assertEqual(outcome["skipped"]["details"]["risk_status"], "HIGH_RISK")

    def test_short_history_yields_no_signal(self):
        service, _, _ = build()
        outcome = service.generate_for_token("tg:1", current_snapshot())
        self.assertEqual(outcome["created"], [])
        self.assertEqual(outcome["skipped"]["reason"], "no_signal")


class DedupeAndExpiryTests(unittest.TestCase):
    def test_same_snapshot_cannot_duplicate(self):
        service, store, history = build()
        warm(history)
        first = service.generate_for_token("tg:1", current_snapshot())
        count_after_first = store.count_signals("tg:1")
        second = service.generate_for_token("tg:1", current_snapshot())

        self.assertTrue(first["created"])
        self.assertEqual(second["created"], [])
        # Every re-evaluated signal is rejected by the dedupe key, so no new row
        # is ever written for the same snapshot bucket.
        self.assertGreaterEqual(second["duplicates"], 1)
        self.assertEqual(store.count_signals("tg:1"), count_after_first)

    def test_new_observation_after_the_bucket_creates_new_signals(self):
        service, store, history = build(ttl=120)
        warm(history)
        service.generate_for_token("tg:1", current_snapshot())
        before = store.count_signals("tg:1")

        later = current_snapshot(observed_at=NOW + 130)
        service.history.add(later)
        outcome = service.generate_for_token("tg:1", later)
        self.assertTrue(outcome["created"])
        self.assertGreater(store.count_signals("tg:1"), before)

    def test_signal_expires_on_read(self):
        service, store, history = build(ttl=120)
        warm(history)
        payload = service.generate_for_token("tg:1", current_snapshot())["created"][0]
        signal_id = payload["signal_id"]

        active = service.get_signal("tg:1", signal_id, now=NOW + 60)
        self.assertEqual(active["status"], "ACTIVE")

        expired = service.get_signal("tg:1", signal_id, now=NOW + 121)
        self.assertEqual(expired["status"], "EXPIRED")
        self.assertTrue(expired["is_expired"])

    def test_expiry_sweep_marks_rows(self):
        service, store, history = build(ttl=120)
        warm(history)
        service.generate_for_token("tg:1", current_snapshot())
        self.assertEqual(service.expire(now=NOW + 60), 0)
        self.assertGreater(service.expire(now=NOW + 200), 0)
        self.assertEqual(service.list_signals("tg:1", status="EXPIRED", now=NOW + 200)[0]["status"],
                         "EXPIRED")


class VisibilityTests(unittest.TestCase):
    def test_signals_are_not_visible_across_users(self):
        service, _, history = build()
        warm(history)
        payload = service.generate_for_token("tg:1", current_snapshot())["created"][0]

        self.assertEqual(service.list_signals("tg:2"), [])
        with self.assertRaises(NotFoundError):
            service.get_signal("tg:2", payload["signal_id"])
        self.assertEqual(service.list_signals("tg:1", now=NOW)[0]["user_id"], "tg:1")

    def test_list_filters_by_address(self):
        service, _, history = build()
        warm(history)
        warm(history, address=TOKEN_ADDRESS_2)
        service.generate_for_token("tg:1", current_snapshot())
        service.generate_for_token(
            "tg:1", make_snapshot(address=TOKEN_ADDRESS_2, price="0.0012", liquidity="52000",
                                  observed_at=NOW)
        )
        items = service.list_signals("tg:1", address=TOKEN_ADDRESS)
        self.assertTrue(items)
        self.assertTrue(all(item["token_address"] == TOKEN_ADDRESS for item in items))

        other = service.list_signals("tg:1", address=TOKEN_ADDRESS_2)
        self.assertTrue(other)
        self.assertTrue(all(item["token_address"] == TOKEN_ADDRESS_2 for item in other))
        self.assertNotEqual(items[0]["token_key"], other[0]["token_key"])


class StrategyIsolationTests(unittest.TestCase):
    def test_one_broken_strategy_does_not_hide_the_others(self):
        engine = StrategyEngine([BrokenStrategy(), MomentumStrategy()])
        service, _, history = build(strategies=engine)
        warm(history)
        outcome = service.generate_for_token("tg:1", current_snapshot())
        self.assertTrue(outcome["created"])
        self.assertEqual({item["strategy_name"] for item in outcome["created"]}, {"momentum"})

    def test_all_strategies_broken_yields_no_signal_not_an_exception(self):
        service, _, history = build(strategies=StrategyEngine([BrokenStrategy()]))
        warm(history)
        outcome = service.generate_for_token("tg:1", current_snapshot())
        self.assertEqual(outcome["created"], [])
        self.assertEqual(outcome["skipped"]["reason"], "no_signal")
        self.assertEqual(outcome["skipped"]["details"]["suppressed"][0]["reason"], "strategy_error")


class WatchlistTests(unittest.TestCase):
    def provider(self) -> FakeProvider:
        return FakeProvider([
            make_snapshot(address=TOKEN_ADDRESS, observed_at=NOW),
            make_snapshot(address=TOKEN_ADDRESS_2, observed_at=NOW),
        ])

    def test_add_is_verified_and_idempotent(self):
        service, store, _ = build(provider=self.provider())
        first = service.add_watchlist("tg:1", TOKEN_ADDRESS, limit=5)
        second = service.add_watchlist("tg:1", TOKEN_ADDRESS, limit=5)

        self.assertTrue(first["created"])
        self.assertTrue(first["verified"])
        self.assertFalse(second["created"])
        self.assertEqual(store.watchlist_count("tg:1"), 1)
        self.assertEqual(first["item"]["token_key"], TOKEN_RAW)

    def test_invalid_address_is_rejected(self):
        service, store, _ = build(provider=self.provider())
        with self.assertRaises(ValidationError):
            service.add_watchlist("tg:1", "not-a-ton-address", limit=5)
        self.assertEqual(store.watchlist_count("tg:1"), 0)

    def test_non_ton_pair_is_rejected(self):
        provider = FakeProvider([replace(make_snapshot(observed_at=NOW), chain="ethereum")])
        service, store, _ = build(provider=provider)
        with self.assertRaises(ValidationError) as ctx:
            service.add_watchlist("tg:1", TOKEN_ADDRESS, limit=5)
        self.assertEqual(ctx.exception.code, "non_ton_pair")
        self.assertEqual(store.watchlist_count("tg:1"), 0)

    def test_unknown_pair_is_rejected(self):
        service, _, _ = build(provider=FakeProvider([]))
        with self.assertRaises(NotFoundError) as ctx:
            service.add_watchlist("tg:1", TOKEN_ADDRESS, limit=5)
        self.assertEqual(ctx.exception.code, "pair_not_found")

    def test_limit_is_enforced(self):
        service, _, _ = build(provider=self.provider())
        service.add_watchlist("tg:1", TOKEN_ADDRESS, limit=1)
        with self.assertRaises(TonZeroError) as ctx:
            service.add_watchlist("tg:1", TOKEN_ADDRESS_2, limit=1)
        self.assertEqual(ctx.exception.code, "watchlist_limit")

    def test_watchlist_is_user_scoped(self):
        service, store, _ = build(provider=self.provider())
        service.add_watchlist("tg:1", TOKEN_ADDRESS, limit=5)
        self.assertEqual(service.list_watchlist("tg:2"), [])
        self.assertFalse(service.remove_watchlist("tg:2", TOKEN_ADDRESS))
        self.assertTrue(service.remove_watchlist("tg:1", TOKEN_ADDRESS))
        self.assertEqual(store.watchlist_count("tg:1"), 0)

    def test_refresh_isolates_token_failures(self):
        provider = FakeProvider([make_snapshot(address=TOKEN_ADDRESS, observed_at=NOW)])
        service, _, history = build(provider=provider)
        warm(history)
        service.add_watchlist("tg:1", TOKEN_ADDRESS, limit=5)
        # A second token is stored directly (no verification call) and fails on fetch.
        service.store.watchlist_add(
            user_id="tg:1", token_key="0:" + "ff" * 32, token_address=TOKEN_ADDRESS_2,
            pair_address=None, symbol="BAD", name="Bad", now=NOW,
        )
        provider.error = ProviderError("down", kind="unavailable")
        outcome = service.refresh_user("tg:1", max_tokens=5, now=NOW)
        self.assertEqual(outcome["tokens_scanned"], 2)
        self.assertEqual(len(outcome["errors"]), 2)
        self.assertEqual(outcome["created_count"], 0)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
