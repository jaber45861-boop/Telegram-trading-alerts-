
import unittest
from decimal import Decimal
from pathlib import Path
import tempfile

from ton_meme_trader import Store, TokenMarket, to_decimal, valid_address


class UtilityTests(unittest.TestCase):
    def test_decimal(self):
        self.assertEqual(to_decimal("1.25"), Decimal("1.25"))
        self.assertEqual(to_decimal(None), Decimal("0"))
        self.assertEqual(to_decimal("bad"), Decimal("0"))

    def test_address_validation(self):
        self.assertTrue(valid_address("EQ1234567890abcdef"))
        self.assertFalse(valid_address("x"))
        self.assertFalse(valid_address("address with spaces"))


class PaperTradingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "test.sqlite3")
        self.market = TokenMarket(
            address="EQ1234567890abcdef",
            name="Example",
            symbol="EX",
            price_usd=Decimal("2"),
            liquidity_usd=Decimal("10000"),
            volume_24h=Decimal("2000"),
            change_24h=Decimal("1.5"),
            market_cap=Decimal("50000"),
            fdv=Decimal("60000"),
            dex_id="test",
            pair_address="pair",
            url="https://example.com",
            price_native="1",
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_buy_and_sell(self):
        qty = self.store.paper_buy(77, self.market, Decimal("100"))
        self.assertEqual(qty, Decimal("50"))
        qty_sold, pnl = self.store.paper_sell(77, self.market, Decimal("40"))
        self.assertEqual(qty_sold, Decimal("20"))
        self.assertEqual(pnl, Decimal("0"))
        balance, holdings = self.store.portfolio(77)
        self.assertEqual(balance, Decimal("940"))
        self.assertEqual(len(holdings), 1)

    def test_reject_overspend(self):
        with self.assertRaises(ValueError):
            self.store.paper_buy(77, self.market, Decimal("1001"))


if __name__ == "__main__":
    unittest.main()
