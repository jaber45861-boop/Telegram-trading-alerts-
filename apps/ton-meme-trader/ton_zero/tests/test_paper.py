"""Paper trading engine: math, limits, isolation, no live paths."""

from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal

from ton_zero.errors import ConflictError, RiskLimitError, ValidationError
from ton_zero.limits import RiskLimits
from ton_zero.paper.engine import PaperEngine
from ton_zero.storage import Database

from .helpers import TOKEN_ADDRESS, TOKEN_ADDRESS_2, make_snapshot, temp_db_path

NOW = 1_700_000_000
D = Decimal


def build_engine(**limit_overrides) -> tuple[PaperEngine, Database]:
    db = Database(temp_db_path())
    db.migrate()
    limits = RiskLimits(**limit_overrides) if limit_overrides else RiskLimits()
    engine = PaperEngine(db, limits, fee_bps=30, slippage_bps=100,
                         start_balance=D("1000"), clock=lambda: NOW)
    return engine, db


class PaperMathTests(unittest.TestCase):
    def test_buy_applies_slippage_and_deducts_fee_from_cash_first(self):
        engine, _ = build_engine()
        snapshot = make_snapshot(observed_at=NOW, price="0.001")

        result = engine.buy("tg:1", snapshot, "100", now=NOW)

        fill = D("0.00101")
        fee = (D("100") * D("0.003") / D("1.003")).quantize(D("0.00000001"))
        notional = D("100") - fee
        quantity = (notional / fill).quantize(D("0.000000000000000001"), rounding="ROUND_DOWN")

        self.assertEqual(D(result["fill_price_usd"]), fill)
        self.assertEqual(D(result["fee_usd"]), fee)
        self.assertEqual(D(result["notional_usd"]), notional)
        self.assertEqual(D(result["quantity"]), quantity)
        self.assertEqual(D(result["cash_after_usd"]), D("900.00000000"))
        self.assertEqual(result["mode"], "paper")
        self.assertIn("لم تُنشأ", result["note"])

    def test_sell_realises_profit_against_fee_inclusive_cost(self):
        engine, _ = build_engine()
        entry = make_snapshot(observed_at=NOW, price="0.001")
        buy = engine.buy("tg:1", entry, "100", now=NOW)
        later = replace(entry, price_usd=D("0.002"), observed_at=NOW + 60)

        result = engine.sell("tg:1", later, token_quantity=buy["quantity"], now=NOW + 60)

        fill = D("0.002") * (D("1") - D("0.01"))
        gross = (D(buy["quantity"]) * fill).quantize(D("0.00000001"))
        fee = (gross * D("0.003")).quantize(D("0.00000001"))
        net = gross - fee
        cost_removed = D("100")
        self.assertEqual(D(result["realized_pnl_usd"]),
                         (net - cost_removed).quantize(D("0.00000001")))
        self.assertTrue(result["position_closed"])
        self.assertGreater(D(result["cash_after_usd"]), D("900"))

    def test_partial_sell_keeps_remaining_cost_basis(self):
        engine, _ = build_engine()
        entry = make_snapshot(observed_at=NOW, price="0.001")
        buy = engine.buy("tg:1", entry, "100", now=NOW)
        half = str((D(buy["quantity"]) / 2).quantize(D("0.000000000000000001")))

        result = engine.sell("tg:1", entry, token_quantity=half, now=NOW)

        self.assertFalse(result["position_closed"])
        self.assertLess(D(result["position"]["cost_basis_usd"]), D("100"))
        self.assertGreater(D(result["position"]["quantity"]), D("0"))

    def test_portfolio_reports_unpriced_positions_honestly(self):
        engine, _ = build_engine()
        entry = make_snapshot(observed_at=NOW, price="0.001")
        engine.buy("tg:1", entry, "100", now=NOW)

        without_mark = engine.portfolio("tg:1", now=NOW)
        self.assertFalse(without_mark["unrealized_complete"])
        self.assertIsNone(without_mark["positions"][0]["mark_price_usd"])
        self.assertEqual(without_mark["positions"][0]["valuation"], "cost_basis")

        with_mark = engine.portfolio("tg:1", marks={entry.token_address_key: D("0.002")}, now=NOW)
        self.assertTrue(with_mark["unrealized_complete"])
        self.assertGreater(D(with_mark["equity_usd"]), D("1000"))


class PaperLimitTests(unittest.TestCase):
    def test_rejects_zero_and_negative_amounts(self):
        engine, _ = build_engine()
        snapshot = make_snapshot(observed_at=NOW)
        for amount in ("0", "-5", "0.5", "abc", None):
            with self.subTest(amount=amount):
                with self.assertRaises(ValidationError):
                    engine.buy("tg:1", snapshot, amount, now=NOW)

    def test_rejects_amount_above_max_position(self):
        engine, _ = build_engine(max_position_usd=D("50"))
        with self.assertRaises(RiskLimitError) as ctx:
            engine.buy("tg:1", make_snapshot(observed_at=NOW), "60", now=NOW)
        self.assertEqual(ctx.exception.code, "position_size_limit")

    def test_rejects_insufficient_cash(self):
        engine, _ = build_engine(max_position_usd=D("5000"), max_exposure_pct=D("1"))
        with self.assertRaises(RiskLimitError) as ctx:
            engine.buy("tg:1", make_snapshot(observed_at=NOW), "1500", now=NOW)
        self.assertEqual(ctx.exception.code, "insufficient_balance")

    def test_rejects_stale_price(self):
        engine, _ = build_engine()
        stale = make_snapshot(observed_at=NOW - 600)
        with self.assertRaises(ValidationError) as ctx:
            engine.buy("tg:1", stale, "10", now=NOW)
        self.assertEqual(ctx.exception.code, "stale_price_data")

    def test_rejects_low_liquidity(self):
        engine, _ = build_engine(min_liquidity_usd=D("30000"))
        thin = make_snapshot(observed_at=NOW, liquidity="5000")
        with self.assertRaises(RiskLimitError) as ctx:
            engine.buy("tg:1", thin, "10", now=NOW)
        self.assertEqual(ctx.exception.code, "liquidity_below_minimum")

    def test_rejects_when_max_open_positions_reached(self):
        engine, _ = build_engine(max_open_positions=1, max_exposure_pct=D("1"))
        engine.buy("tg:1", make_snapshot(observed_at=NOW), "10", now=NOW)
        with self.assertRaises(RiskLimitError) as ctx:
            engine.buy("tg:1", make_snapshot(address=TOKEN_ADDRESS_2, observed_at=NOW), "10", now=NOW)
        self.assertEqual(ctx.exception.code, "max_open_positions")

    def test_rejects_exposure_above_limit(self):
        engine, _ = build_engine(max_exposure_pct=D("0.05"), max_position_usd=D("500"))
        with self.assertRaises(RiskLimitError) as ctx:
            engine.buy("tg:1", make_snapshot(observed_at=NOW), "80", now=NOW)
        self.assertEqual(ctx.exception.code, "exposure_limit")

    def test_daily_loss_limit_blocks_new_buys(self):
        engine, db = build_engine(max_daily_loss_usd=D("5"), cooldown_after_losses=0)
        entry = make_snapshot(observed_at=NOW, price="0.001")
        buy = engine.buy("tg:1", entry, "20", now=NOW)
        crash = replace(entry, price_usd=D("0.0001"), observed_at=NOW + 60)
        engine.sell("tg:1", crash, token_quantity=buy["quantity"], now=NOW + 60)

        with self.assertRaises(RiskLimitError) as ctx:
            engine.buy("tg:1", entry, "10", now=NOW + 120)
        self.assertEqual(ctx.exception.code, "daily_loss_limit")

    def test_cooldown_after_consecutive_losses(self):
        engine, _ = build_engine(cooldown_after_losses=1, cooldown_seconds=3600,
                                 max_daily_loss_usd=D("1000"))
        entry = make_snapshot(observed_at=NOW, price="0.001")
        buy = engine.buy("tg:1", entry, "10", now=NOW)
        crash = replace(entry, price_usd=D("0.0002"), observed_at=NOW + 60)
        engine.sell("tg:1", crash, token_quantity=buy["quantity"], now=NOW + 60)

        with self.assertRaises(RiskLimitError) as ctx:
            engine.buy("tg:1", entry, "10", now=NOW + 120)
        self.assertEqual(ctx.exception.code, "cooldown_active")

    def test_duplicate_order_key_is_rejected(self):
        engine, _ = build_engine()
        snapshot = make_snapshot(observed_at=NOW)
        engine.buy("tg:1", snapshot, "10", order_key="sig-1", now=NOW)
        with self.assertRaises(ConflictError):
            engine.buy("tg:1", snapshot, "10", order_key="sig-1", now=NOW)

    def test_invalid_order_key_characters_are_rejected(self):
        engine, _ = build_engine()
        with self.assertRaises(ValidationError):
            engine.buy("tg:1", make_snapshot(observed_at=NOW), "10", order_key="bad key!", now=NOW)

    def test_sell_without_position_is_rejected(self):
        engine, _ = build_engine()
        with self.assertRaises(RiskLimitError) as ctx:
            engine.sell("tg:1", make_snapshot(observed_at=NOW), token_quantity="1", now=NOW)
        self.assertEqual(ctx.exception.code, "no_position")

    def test_selling_more_than_held_is_rejected(self):
        engine, _ = build_engine()
        snapshot = make_snapshot(observed_at=NOW)
        engine.buy("tg:1", snapshot, "10", now=NOW)
        with self.assertRaises(RiskLimitError) as ctx:
            engine.sell("tg:1", snapshot, token_quantity="999999", now=NOW)
        self.assertEqual(ctx.exception.code, "insufficient_quantity")


class PaperIsolationTests(unittest.TestCase):
    def test_users_cannot_see_or_sell_each_others_positions(self):
        engine, _ = build_engine()
        snapshot = make_snapshot(observed_at=NOW)
        engine.buy("tg:1", snapshot, "50", now=NOW)

        self.assertEqual(engine.portfolio("tg:2", now=NOW)["open_positions"], 0)
        self.assertEqual(engine.portfolio("tg:2", now=NOW)["cash_usd"], "1000.00000000")
        self.assertEqual(engine.orders("tg:2"), [])
        with self.assertRaises(RiskLimitError):
            engine.sell("tg:2", snapshot, token_quantity="1", now=NOW)

    def test_duplicate_order_key_is_scoped_per_user(self):
        engine, _ = build_engine()
        snapshot = make_snapshot(observed_at=NOW)
        engine.buy("tg:1", snapshot, "10", order_key="shared", now=NOW)
        other = engine.buy("tg:2", snapshot, "10", order_key="shared", now=NOW)
        self.assertEqual(other["mode"], "paper")

    def test_every_order_stored_in_paper_mode(self):
        engine, db = build_engine()
        engine.buy("tg:1", make_snapshot(observed_at=NOW), "10", now=NOW)
        with db.reader() as connection:
            modes = {row["mode"] for row in connection.execute("SELECT mode FROM orders")}
        self.assertEqual(modes, {"paper"})


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
