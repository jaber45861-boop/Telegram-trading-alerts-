"""Decimal money helpers must never fall back to binary floats."""

from __future__ import annotations

import unittest
from decimal import Decimal

from ton_zero.money import (
    ZERO,
    bps_ratio,
    dec,
    money_str,
    qty_str,
    quant_qty,
    quant_usd,
)


class MoneyTests(unittest.TestCase):
    def test_dec_parses_valid_values(self):
        self.assertEqual(dec("1.25"), Decimal("1.25"))
        self.assertEqual(dec(3), Decimal("3"))
        self.assertEqual(dec(Decimal("0.1")), Decimal("0.1"))

    def test_dec_rejects_non_finite_and_junk(self):
        for value in (None, "", "abc", "NaN", "Infinity", "-Infinity", [], {}):
            self.assertEqual(dec(value), ZERO)
        self.assertEqual(dec("bad", Decimal("7")), Decimal("7"))

    def test_quant_usd_rounds_half_up(self):
        self.assertEqual(quant_usd(Decimal("1.000000005")), Decimal("1.00000001"))
        self.assertEqual(quant_usd(Decimal("1.000000004")), Decimal("1.00000000"))

    def test_quant_qty_rounds_down(self):
        # Never credit simulated tokens that were not paid for.
        self.assertEqual(
            quant_qty(Decimal("1.999999999999999999")),
            Decimal("1.999999999999999999"),
        )
        self.assertLess(
            quant_qty(Decimal("0.0000000000000000009")),
            Decimal("0.000000000000000001"),
        )

    def test_bps_ratio(self):
        self.assertEqual(bps_ratio(100), Decimal("0.01"))
        self.assertEqual(bps_ratio(0), Decimal("0"))
        self.assertEqual(bps_ratio(Decimal("30")), Decimal("0.003"))

    def test_json_serialisation_keeps_precision(self):
        self.assertEqual(money_str(Decimal("12.5")), "12.50000000")
        self.assertIsNone(money_str(None))
        self.assertEqual(qty_str(Decimal("1000.000")), "1000")
        self.assertEqual(qty_str(None), None)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
