"""Strategy layer tests: firing rules, refusals, sizing and exit reviews."""

from __future__ import annotations

import json
import unittest
from decimal import Decimal

from ton_zero.limits import RiskLimits
from ton_zero.risk.engine import RiskEngine
from ton_zero.strategies import StrategyEngine, build_context
from ton_zero.strategies.engine import DEFAULT_STRATEGIES
from ton_zero.strategies.liquidity_growth import LiquidityGrowthStrategy
from ton_zero.strategies.models import Signal
from ton_zero.strategies.momentum import MomentumStrategy
from ton_zero.strategies.pressure import PressureStrategy
from ton_zero.strategies.reversal import ReversalStrategy
from ton_zero.strategies.sizing import size_for_signal
from ton_zero.strategies.volume_breakout import VolumeBreakoutStrategy

from .helpers import TOKEN_ADDRESS, make_snapshot

NOW = 1_700_000_000
D = Decimal
LIMITS = RiskLimits()


def series(*, prices, volumes=None, liquidity=None, change_h1="3", change_h24="18", buys=40,
           sells=25) -> tuple[list, object]:
    """Build (history, current snapshot) with an explicit observed window."""
    volumes = volumes or ["1000"] * len(prices)
    liquidity = liquidity or ["40000"] * len(prices)
    snapshots = [
        make_snapshot(
            address=TOKEN_ADDRESS,
            price=price,
            volume_h1=volumes[index],
            liquidity=liquidity[index],
            change_h1=change_h1,
            change_h24=change_h24,
            buys=buys,
            sells=sells,
            observed_at=NOW - (len(prices) - 1 - index) * 60,
        )
        for index, price in enumerate(prices)
    ]
    return snapshots[:-1], snapshots[-1]


def context(history, current, *, now=NOW, limits=LIMITS):
    assessment = RiskEngine().evaluate(current, now=now)
    return build_context(
        snapshot=current, history=history, assessment=assessment, limits=limits, now=now
    )


def make_signal(strength: int, confidence: str = "MEDIUM") -> Signal:
    return Signal(
        strategy_id="momentum",
        label="زخم السعر",
        side="buy",
        strength=strength,
        confidence=confidence,
        symbol="TST",
        token_address=TOKEN_ADDRESS,
        token_address_key="0:" + "01" * 32,
        pair_address="pair1",
        reasons=(),
        invalidation=(),
        data_timestamp=NOW,
        risk_status="NEUTRAL",
        observations=4,
    )


class MomentumTests(unittest.TestCase):
    def test_fires_on_sustained_uptrend(self):
        history, current = series(prices=["0.00100", "0.00102", "0.00104", "0.00108"])
        signal = MomentumStrategy().evaluate(context(history, current))
        self.assertIsNotNone(signal)
        self.assertEqual(signal.strategy_id, "momentum")
        self.assertEqual(signal.side, "buy")
        self.assertGreaterEqual(signal.strength, 55)
        self.assertIn("window_trend", {reason.code for reason in signal.reasons})
        self.assertTrue(signal.invalidation)

    def test_refuses_flat_or_falling_window(self):
        for prices in (["0.00100"] * 4, ["0.00100", "0.00099", "0.00098", "0.00097"]):
            with self.subTest(prices=prices[0]):
                history, current = series(prices=prices, change_h1="-4", change_h24="-10")
                self.assertIsNone(MomentumStrategy().evaluate(context(history, current)))

    def test_parabolic_move_is_penalised(self):
        history, current = series(prices=["0.00100", "0.00102", "0.00104", "0.00108"],
                                  change_h24="200", change_h1="25")
        signal = MomentumStrategy().evaluate(context(history, current))
        self.assertTrue(signal is None or signal.strength < 75)
        if signal is not None:
            self.assertIn("parabolic", {reason.code for reason in signal.reasons})


class VolumeBreakoutTests(unittest.TestCase):
    def test_fires_when_last_hour_volume_more_than_triples(self):
        history, current = series(
            prices=["0.00100", "0.00100", "0.00101", "0.00102"],
            volumes=["1000", "900", "1100", "3000"],
        )
        signal = VolumeBreakoutStrategy().evaluate(context(history, current))
        self.assertIsNotNone(signal)
        self.assertIn("volume_spike", {reason.code for reason in signal.reasons})

    def test_refuses_without_a_spike(self):
        history, current = series(
            prices=["0.00100", "0.00100", "0.00101", "0.00102"],
            volumes=["1000", "950", "1050", "1000"],
        )
        self.assertIsNone(VolumeBreakoutStrategy().evaluate(context(history, current)))

    def test_refuses_when_price_is_falling_despite_volume(self):
        history, current = series(
            prices=["0.00100", "0.00099", "0.00098", "0.00097"],
            volumes=["1000", "900", "1100", "3000"],
            change_h1="-5",
        )
        self.assertIsNone(VolumeBreakoutStrategy().evaluate(context(history, current)))

    def test_refuses_with_too_few_observations(self):
        history, current = series(prices=["0.00100", "0.00200"], volumes=["100", "9000"])
        self.assertIsNone(VolumeBreakoutStrategy().evaluate(context(history, current)))


class LiquidityGrowthTests(unittest.TestCase):
    def test_fires_when_depth_grows(self):
        history, current = series(
            prices=["0.00100", "0.00101", "0.00102", "0.00103"],
            liquidity=["40000", "42000", "46000", "52000"],
        )
        signal = LiquidityGrowthStrategy().evaluate(context(history, current))
        self.assertIsNotNone(signal)
        codes = {reason.code for reason in signal.reasons}
        self.assertIn("liquidity_growth", codes)
        # The strategy must state that the source/lock state is unknown.
        self.assertIn("unknown_liquidity_source", codes)

    def test_refuses_when_liquidity_is_withdrawn(self):
        history, current = series(
            prices=["0.00100", "0.00100", "0.00100", "0.00100"],
            liquidity=["60000", "58000", "55000", "50000"],
        )
        self.assertIsNone(LiquidityGrowthStrategy().evaluate(context(history, current)))


class PressureTests(unittest.TestCase):
    def test_fires_on_buy_dominance(self):
        history, current = series(
            prices=["0.00100", "0.00100", "0.00101", "0.00102"], buys=90, sells=40
        )
        signal = PressureStrategy().evaluate(context(history, current))
        self.assertIsNotNone(signal)
        self.assertIn("buy_dominance", {reason.code for reason in signal.reasons})

    def test_refuses_thin_sample(self):
        history, current = series(
            prices=["0.00100", "0.00100", "0.00101", "0.00102"], buys=1, sells=0
        )
        self.assertIsNone(PressureStrategy().evaluate(context(history, current)))

    def test_refuses_balanced_flow(self):
        history, current = series(
            prices=["0.00100", "0.00100", "0.00101", "0.00102"], buys=50, sells=50
        )
        self.assertIsNone(PressureStrategy().evaluate(context(history, current)))


class ReversalTests(unittest.TestCase):
    def test_fires_on_hourly_dip_with_intact_day(self):
        history, current = series(
            prices=["0.00100", "0.00100", "0.00100", "0.00092"],
            liquidity=["50000", "50000", "50000", "50000"],
            change_h1="-12",
            change_h24="6",
            buys=60,
            sells=55,
        )
        signal = ReversalStrategy().evaluate(context(history, current))
        self.assertIsNotNone(signal)
        self.assertIn("hourly_dip", {reason.code for reason in signal.reasons})

    def test_refuses_when_liquidity_is_pulled(self):
        history, current = series(
            prices=["0.00100", "0.00100", "0.00100", "0.00092"],
            liquidity=["50000", "48000", "45000", "40000"],
            change_h1="-12",
            change_h24="6",
        )
        self.assertIsNone(ReversalStrategy().evaluate(context(history, current)))

    def test_refuses_when_the_day_is_negative(self):
        history, current = series(
            prices=["0.00100", "0.00098", "0.00096", "0.00092"],
            change_h1="-12", change_h24="-18",
        )
        self.assertIsNone(ReversalStrategy().evaluate(context(history, current)))


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.engine = StrategyEngine()

    def test_catalog_lists_every_strategy(self):
        self.assertEqual(
            [item["id"] for item in self.engine.catalog()],
            ["momentum", "volume_breakout", "liquidity_growth", "pressure", "reversal"],
        )
        self.assertEqual(len(DEFAULT_STRATEGIES), 5)

    def test_aggregates_signals_and_picks_the_strongest(self):
        history, current = series(
            prices=["0.00100", "0.00102", "0.00104", "0.00108"],
            volumes=["1000", "900", "1100", "3000"],
            liquidity=["40000", "42000", "46000", "52000"],
            buys=90,
            sells=40,
        )
        result = self.engine.evaluate(
            context(history, current), limits=LIMITS, equity_usd=D("1000"), cash_usd=D("1000")
        )
        self.assertEqual(result["status"], "SIGNAL")
        self.assertGreaterEqual(result["signal_count"], 3)
        strengths = [signal["strength"] for signal in result["signals"]]
        self.assertEqual(strengths, sorted(strengths, reverse=True))
        self.assertEqual(result["best"]["strength"], strengths[0])
        self.assertIsNotNone(result["sizing"])
        self.assertEqual(result["execution"], "paper_only")
        json.dumps(result, allow_nan=False)

    def test_stale_data_blocks_every_strategy(self):
        history, current = series(prices=["0.00100", "0.00102", "0.00104", "0.00108"])
        result = self.engine.evaluate(context(history, current, now=NOW + 10_000), limits=LIMITS)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["signals"], [])
        self.assertTrue(result["blocked_reason"])
        self.assertEqual(len(result["suppressed"]), 5)

    def test_high_risk_blocks_entries(self):
        history, current = series(
            prices=["0.00100", "0.00100", "0.00100", "0.00100"],
            liquidity=["500", "400", "300", "200"],
            volumes=["10", "10", "10", "10"],
            buys=1,
            sells=0,
        )
        current = type(current)(**{**current.__dict__, "liquidity_usd": D("200")})
        result = self.engine.evaluate(context(history, current), limits=LIMITS)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("HIGH_RISK", result["blocked_reason"])

    def test_short_history_blocks_strings(self):
        history, current = series(prices=["0.00100"])
        self.assertEqual(history, [])
        self.assertEqual(current.observed_at, NOW)
        result = self.engine.evaluate(context(history, current), limits=LIMITS)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("الرصدات", result["blocked_reason"])


class SizingTests(unittest.TestCase):
    def test_tier_cap(self):
        plan = size_for_signal(make_signal(88), equity_usd=D("1000"), cash_usd=D("1000"),
                               limits=LIMITS)
        self.assertTrue(plan["actionable"])
        self.assertEqual(D(plan["usd_amount"]), D("250"))

    def test_cash_cap(self):
        plan = size_for_signal(make_signal(88), equity_usd=D("1000"), cash_usd=D("40"),
                               limits=LIMITS)
        self.assertEqual(D(plan["usd_amount"]), D("40"))
        self.assertEqual(plan["binding_constraint"], "available_cash")

    def test_existing_position_headroom(self):
        plan = size_for_signal(make_signal(88), equity_usd=D("1000"), cash_usd=D("1000"),
                               limits=LIMITS, existing_cost_usd=D("240"))
        self.assertEqual(D(plan["usd_amount"]), D("10"))
        self.assertEqual(plan["binding_constraint"], "max_position_usd")

    def test_exposure_cap_can_zero_the_size(self):
        plan = size_for_signal(make_signal(88), equity_usd=D("1000"), cash_usd=D("1000"),
                               limits=LIMITS, existing_exposure_usd=D("600"))
        self.assertFalse(plan["actionable"])
        self.assertEqual(D(plan["usd_amount"]), D("0"))

    def test_below_tier_floor_is_not_actionable(self):
        plan = size_for_signal(make_signal(40), equity_usd=D("1000"), cash_usd=D("1000"),
                               limits=LIMITS)
        self.assertFalse(plan["actionable"])

    def test_low_confidence_is_flagged(self):
        plan = size_for_signal(make_signal(70, confidence="LOW"), equity_usd=D("1000"),
                               cash_usd=D("1000"), limits=LIMITS)
        self.assertTrue(plan["notes"])


class ExitReviewTests(unittest.TestCase):
    def setUp(self):
        self.engine = StrategyEngine()

    def review(self, price: str):
        snapshot = make_snapshot(price=price, observed_at=NOW)
        return self.engine.exit_review(
            snapshot=snapshot, quantity="1000", average_cost_usd="0.0020",
            limits=LIMITS, now=NOW,
        )

    def test_stop_loss(self):
        plan = self.review("0.00150")
        self.assertEqual(plan["kind"], "stop_loss")
        self.assertEqual(plan["side"], "sell")
        self.assertEqual(plan["pnl_pct"], "-0.2500")

    def test_take_profit(self):
        plan = self.review("0.00320")
        self.assertEqual(plan["kind"], "take_profit")

    def test_inside_bounds_returns_none(self):
        self.assertIsNone(self.review("0.00210"))

    def test_stale_mark_is_flagged_in_notes(self):
        snapshot = make_snapshot(price="0.00150", observed_at=NOW - 900)
        plan = self.engine.exit_review(
            snapshot=snapshot, quantity="1000", average_cost_usd="0.0020",
            limits=LIMITS, now=NOW,
        )
        self.assertIn("stale_mark", {reason["code"] for reason in plan["reasons"]})


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
