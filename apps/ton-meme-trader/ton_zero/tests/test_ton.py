"""TON address validation tests."""

from __future__ import annotations

import unittest

from ton_zero.errors import ValidationError
from ton_zero.ton import address_key, crc16_xmodem, is_valid_ton_address, parse_ton_address

from .helpers import TOKEN_ADDRESS, TOKEN_RAW, friendly_address


class AddressTests(unittest.TestCase):
    def test_bounceable_and_non_bounceable_friendly_addresses(self):
        for bounceable in (True, False):
            address = friendly_address(bounceable=bounceable)
            parsed = parse_ton_address(address)
            self.assertEqual(parsed.workchain, 0)
            self.assertEqual(parsed.bounceable, bounceable)
            self.assertFalse(parsed.testnet)
            self.assertEqual(parsed.raw, TOKEN_RAW)

    def test_raw_form_parses_and_matches_friendly_key(self):
        parsed = parse_ton_address(TOKEN_RAW)
        self.assertEqual(parsed.workchain, 0)
        self.assertEqual(parsed.hash_hex, "01" * 32)
        self.assertEqual(address_key(TOKEN_ADDRESS), address_key(TOKEN_RAW))

    def test_tampered_checksum_is_rejected(self):
        address = friendly_address()
        tampered = address[:-1] + ("A" if address[-1] != "A" else "B")
        with self.assertRaises(ValidationError):
            parse_ton_address(tampered)
        self.assertFalse(is_valid_ton_address(tampered))

    def test_testnet_address_is_rejected(self):
        with self.assertRaises(ValidationError) as ctx:
            parse_ton_address(friendly_address(testnet=True))
        self.assertIn("Testnet", str(ctx.exception))

    def test_non_zero_workchain_is_rejected(self):
        with self.assertRaises(ValidationError):
            parse_ton_address(friendly_address(workchain=1))

    def test_junk_inputs_are_rejected(self):
        for value in ("", "   ", "short", "EQ" + "!" * 46, "0:" + "z" * 64, "x" * 200, "0x1234"):
            with self.subTest(value=value[:16]):
                self.assertFalse(is_valid_ton_address(value))
                with self.assertRaises(ValidationError):
                    parse_ton_address(value)

    def test_address_key_falls_back_to_normalised_text(self):
        self.assertEqual(address_key("  NOT-AN-ADDRESS  "), "not-an-address")

    def test_crc16_xmodem_known_vector(self):
        # CRC16/XMODEM of "123456789" is 0x31C3.
        self.assertEqual(crc16_xmodem(b"123456789"), 0x31C3)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
