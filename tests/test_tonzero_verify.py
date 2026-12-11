"""اختبارات وحدة تحقق المحفظة للبوت — بلا شبكة إطلاقاً.

التشغيل من جذر مستودع البوت:
    python3 -m unittest discover -s tests -p "test_tonzero_verify.py" -v
أو مباشرة:
    python3 tests/test_tonzero_verify.py
"""

from __future__ import annotations

import json
import logging
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tonzero_verify import (  # noqa: E402
    SCHEMA,
    WalletVerifyClient,
    normalize_ton_address,
    parse_wallet_list,
)

VALID = "EQB3ncyBUTjZUA5EnFKR5_EnOMI9V1tTEAAPaiU71gc4TiUt"
CORRUPT = "EQB3ncyBUTjZUA5EnFKR5_EnOMI9V1tTEAAPaiU71gc4TiUA"
RAW = normalize_ton_address(VALID)


# --------------------------------------------------------------------------- #
# أدوات
# --------------------------------------------------------------------------- #

def _quiet_logger() -> logging.Logger:
    logger = logging.getLogger("test.verify")
    logger.handlers = [logging.NullHandler()]
    logger.propagate = False
    logger.setLevel(logging.CRITICAL)
    return logger


class Clock:
    def __init__(self, start: float = 1_000.0) -> None:
        self.value = start

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class Transport:
    """نقل مزيّف: يعيد ردوداً متتابعة ويسجّل كل استدعاء."""

    def __init__(self, *replies) -> None:
        self.replies = list(replies)
        self.calls: list[dict] = []

    def __call__(self, url, headers, timeout):
        self.calls.append({"url": url, "headers": dict(headers), "timeout": timeout})
        reply = self.replies[0] if len(self.replies) == 1 else self.replies.pop(0)
        return reply


def ok(payload: dict):
    return (200, json.dumps(payload).encode("utf-8"), None)


def http(status: int, body: dict | None = None):
    return (status, json.dumps(body or {}).encode("utf-8"), None)


def timeout():
    return (None, None, "timeout")


def provider_source(name: str = "tonapi.io") -> dict:
    return {"name": name, "url": "https://tonapi.io/v2/accounts/x", "fetched_at": 1_000_000, "kind": "provider"}


def make_payload(address: str = RAW, verdict: str = "clean", *, missing=None, aml_status="unavailable"):
    checks = [
        {"id": "address", "status": "ok",
         "source": {"name": "local/tep64", "url": None, "fetched_at": 1_000_000, "kind": "computed"},
         "detail": {"workchain": 0}},
        {"id": "account", "status": "ok", "source": provider_source(),
         "detail": {"is_wallet": True, "is_scam": False, "flags": []}},
        {"id": "jetton_verification", "status": "ok", "source": provider_source(),
         "detail": {"holdings": 1, "counts": {"whitelist": 1, "blacklist": 0, "none": 0, "unknown": 0},
                    "flags": []}},
        {"id": "aml", "status": aml_status, "source": None,
         "detail": {"reason": "no_aml_provider_configured"}},
    ]
    coverage = [check["id"] for check in checks if check["status"] != "unavailable"]
    return {
        "ok": True,
        "schema": SCHEMA,
        "scope": "wallet",
        "address": address,
        "verdict": verdict,
        "confidence": "high" if verdict in {"clean", "high_risk"} else "medium",
        "missing": list(missing or []),
        "coverage": coverage,
        "checks": checks,
        "facts": {"is_scam": False},
        "as_of": 1_000_000,
        "disclaimer": "…",
        "cache": {"hit": False, "ttl_seconds": 300},
    }


def build_client(transport, clock, **overrides) -> WalletVerifyClient:
    defaults = dict(
        enabled=True,
        url="https://verify.example.test/api/verify",
        secret="s3cret-value",
        timeout=2.0,
        cache_ttl=300.0,
        stale_ttl=3600.0,
        max_failures=3,
        cooldown=600.0,
        transport=transport,
        clock=clock,
        logger=_quiet_logger(),
    )
    defaults.update(overrides)
    return WalletVerifyClient(**defaults)


# --------------------------------------------------------------------------- #
# الاختبارات
# --------------------------------------------------------------------------- #

class AddressTests(unittest.TestCase):
    def test_valid_friendly(self):
        self.assertRegex(RAW or "", r"^0:[0-9a-f]{64}$")

    def test_corrupt_checksum(self):
        self.assertIsNone(normalize_ton_address(CORRUPT))
        self.assertIsNone(normalize_ton_address(VALID.replace("E", "U", 1)))

    def test_raw_forms(self):
        hexa = "ab" * 32
        self.assertEqual(normalize_ton_address(f"0:{hexa}"), f"0:{hexa}")
        self.assertEqual(normalize_ton_address(f"-1:{hexa}"), f"-1:{hexa}")
        self.assertEqual(normalize_ton_address(f"0x{hexa}"), f"0:{hexa}")

    def test_garbage(self):
        for value in ("", "hello", "EQ", None, 42, VALID + "00"):
            self.assertIsNone(normalize_ton_address(value), value)


class WalletListTests(unittest.TestCase):
    def test_parse_mixed_forms(self):
        wallets = parse_wallet_list(f"{VALID}, 0:{'ab' * 32} {CORRUPT}")
        self.assertEqual(wallets, (RAW, f"0:{'ab' * 32}"))

    def test_cap_five(self):
        raw = ",".join(f"0:{index:02x}" + "ab" * 31 for index in range(8))
        self.assertEqual(len(parse_wallet_list(raw)), 5)

    def test_check_wallets_empty_never_calls_network(self):
        transport = Transport(ok(make_payload()))
        client = build_client(transport, Clock())
        self.assertEqual(client.check_wallets(), ())
        self.assertEqual(client.summary_lines(), ())
        self.assertEqual(transport.calls, [])

    def test_check_wallets_skips_invalid_and_dedupes(self):
        transport = Transport(ok(make_payload()))
        client = build_client(transport, Clock())
        verdicts = client.check_wallets([VALID, CORRUPT, VALID])
        self.assertEqual(len(verdicts), 2)
        self.assertIsNone(verdicts[0].error)
        self.assertEqual(verdicts[1].error, "invalid_address")
        self.assertEqual(len(transport.calls), 1, "الكاش يجب أن يمنع طلباً مكرراً")


class ClientTests(unittest.TestCase):
    def test_disabled_never_calls_network(self):
        transport = Transport(ok(make_payload()))
        client = build_client(transport, Clock(), enabled=False)
        verdict = client.check(VALID)
        self.assertEqual(verdict.verdict, "unknown")
        self.assertEqual(verdict.error, "disabled")
        self.assertEqual(transport.calls, [])
        self.assertIn("متوقفة", verdict.format_line())

    def test_not_configured(self):
        transport = Transport(ok(make_payload()))
        client = build_client(transport, Clock(), url="")
        verdict = client.check(VALID)
        self.assertEqual(verdict.error, "not_configured")
        self.assertEqual(transport.calls, [])

    def test_invalid_address_never_calls_network(self):
        transport = Transport(ok(make_payload()))
        client = build_client(transport, Clock())
        verdict = client.check(CORRUPT)
        self.assertEqual(verdict.error, "invalid_address")
        self.assertEqual(transport.calls, [])

    def test_clean_carries_sources(self):
        transport = Transport(ok(make_payload()))
        client = build_client(transport, Clock())
        verdict = client.check(VALID)
        self.assertEqual(verdict.verdict, "clean")
        self.assertTrue(verdict.is_clean)
        self.assertTrue(verdict.sources)
        self.assertIn("tonapi.io", verdict.sources_label())
        self.assertIn("لا ملاحظات", verdict.format_line())
        self.assertIn("بلا فحص AML", verdict.format_line())

    def test_unknown_is_not_safe(self):
        transport = Transport(ok(make_payload(verdict="unknown", missing=["aml"])))
        client = build_client(transport, Clock())
        verdict = client.check(VALID)
        line = verdict.format_line()
        self.assertEqual(verdict.verdict, "unknown")
        self.assertFalse(verdict.is_clean)
        self.assertIn("غير مُتحقَّق", line)
        self.assertIn("لا تُعتبر آمنة", line)
        self.assertNotIn("لا ملاحظات", line)

    def test_high_risk_shows_flags(self):
        payload = make_payload(verdict="high_risk")
        payload["checks"][1]["status"] = "fail"
        payload["checks"][1]["detail"]["flags"] = ["is_scam"]
        client = build_client(Transport(ok(payload)), Clock())
        verdict = client.check(VALID)
        self.assertEqual(verdict.verdict, "high_risk")
        self.assertIn("is_scam", verdict.format_line())
        self.assertIn("مخاطر", verdict.format_line())

    def test_missing_schema_rejected(self):
        payload = make_payload()
        payload.pop("schema")
        client = build_client(Transport(ok(payload)), Clock())
        verdict = client.check(VALID)
        self.assertEqual(verdict.verdict, "unknown")
        self.assertEqual(verdict.error, "schema_mismatch")

    def test_check_without_source_rejected(self):
        payload = make_payload()
        payload["checks"][1]["source"] = None  # فحص ناجح بلا مصدر
        client = build_client(Transport(ok(payload)), Clock())
        verdict = client.check(VALID)
        self.assertEqual(verdict.error, "missing_source")

    def test_address_mismatch_rejected(self):
        payload = make_payload(address="0:" + "11" * 32)
        payload["checks"][0]["status"] = "ok"
        client = build_client(Transport(ok(payload)), Clock())
        verdict = client.check(VALID)
        self.assertEqual(verdict.error, "address_mismatch")

    def test_clean_with_missing_rejected(self):
        payload = make_payload(verdict="clean", missing=["aml"])
        client = build_client(Transport(ok(payload)), Clock())
        verdict = client.check(VALID)
        self.assertEqual(verdict.error, "inconsistent_clean")

    def test_as_of_milliseconds_is_converted(self):
        clock = Clock()
        payload = make_payload()
        payload["as_of"] = int(clock.value * 1000) - 65_000  # قبل 65 ثانية
        client = build_client(Transport(ok(payload)), clock)
        verdict = client.check(VALID)
        self.assertIn("قبل 1 د", verdict.format_line(now=int(clock.value)))
        self.assertEqual(verdict.as_of, int(clock.value) - 65)

    def test_no_secret_in_verdict(self):
        client = build_client(Transport(ok(make_payload())), Clock())
        verdict = client.check(VALID)
        blob = json.dumps(verdict.as_dict(), ensure_ascii=False) + verdict.format_line() + verdict.format_block()
        self.assertNotIn("s3cret-value", blob)

    def test_401_then_circuit_opens(self):
        transport = Transport(http(401))
        client = build_client(transport, Clock())
        for _ in range(3):
            self.assertEqual(client.check(VALID).error, "unauthorized")
        calls = len(transport.calls)
        verdict = client.check(VALID)
        self.assertEqual(verdict.error, "circuit_open")
        self.assertEqual(len(transport.calls), calls, "circuit must stop network calls")
        self.assertIn("معطّلة مؤقتاً", verdict.format_line())

    def test_circuit_recovers_after_cooldown(self):
        clock = Clock()
        transport = Transport(http(401), http(401), http(401), ok(make_payload()))
        client = build_client(transport, clock)
        for _ in range(3):
            client.check(VALID)
        self.assertEqual(client.check(VALID).error, "circuit_open")
        clock.advance(601)
        verdict = client.check(VALID)
        self.assertEqual(verdict.verdict, "clean")
        self.assertTrue(verdict.is_clean)

    def test_timeout_uses_stale_cache_and_never_claims_clean(self):
        clock = Clock()
        transport = Transport(ok(make_payload()), timeout())
        client = build_client(transport, clock)
        first = client.check(VALID)
        self.assertEqual(first.verdict, "clean")

        clock.advance(301)  # انتهى TTL لكن داخل نافذة البيانات القديمة
        stale = client.check(VALID)
        self.assertTrue(stale.stale)
        self.assertEqual(stale.verdict, "clean")
        self.assertFalse(stale.is_clean, "بيانات قديمة لا تُعد تحققاً")
        self.assertIn("بيانات قديمة", stale.format_line())

    def test_timeout_without_cache_is_unknown(self):
        client = build_client(Transport(timeout()), Clock())
        verdict = client.check(VALID)
        self.assertEqual(verdict.verdict, "unknown")
        self.assertIn(verdict.error, {"network_error", "timeout"})
        self.assertIn("لا تُعتبر آمنة", verdict.format_line())

    def test_stale_expires(self):
        clock = Clock()
        transport = Transport(ok(make_payload()), timeout())
        client = build_client(transport, clock)
        client.check(VALID)
        clock.advance(4000)  # أبعد من stale_ttl
        verdict = client.check(VALID)
        self.assertEqual(verdict.verdict, "unknown")
        self.assertFalse(verdict.stale)

    def test_429_falls_back_to_stale(self):
        clock = Clock()
        transport = Transport(ok(make_payload()), http(429))
        client = build_client(transport, clock)
        client.check(VALID)
        clock.advance(301)
        verdict = client.check(VALID)
        self.assertTrue(verdict.stale)
        self.assertFalse(verdict.is_clean)

    def test_rejected_response_does_not_open_circuit(self):
        bad = make_payload()
        bad.pop("schema")
        transport = Transport(ok(bad), ok(bad), ok(bad), ok(make_payload()))
        client = build_client(transport, Clock())
        for _ in range(3):
            self.assertEqual(client.check(VALID).error, "schema_mismatch")
        verdict = client.check(VALID)
        self.assertEqual(verdict.verdict, "clean", "الخدمة تعمل؛ الرد السيئ لا يجب أن يفتح الدائرة")

    def test_cache_avoids_second_request(self):
        transport = Transport(ok(make_payload()))
        client = build_client(transport, Clock())
        client.check(VALID)
        client.check(VALID)
        self.assertEqual(len(transport.calls), 1)

    def test_refresh_bypasses_cache(self):
        transport = Transport(ok(make_payload()), ok(make_payload()))
        client = build_client(transport, Clock())
        client.check(VALID)
        client.check(VALID, refresh=True)
        self.assertEqual(len(transport.calls), 2)

    def test_request_uses_bearer_and_scope(self):
        transport = Transport(ok(make_payload()))
        client = build_client(transport, Clock())
        client.check(VALID)
        call = transport.calls[0]
        self.assertIn("address=", call["url"])
        self.assertEqual(call["headers"]["authorization"], "Bearer s3cret-value")
        self.assertLessEqual(call["timeout"], 2.0)

    def test_http_scheme_rejected_by_default(self):
        client = build_client(
            Transport(ok(make_payload())), Clock(), url="http://verify.example.test/api/verify"
        )
        self.assertEqual(client.check(VALID).error, "not_configured")


if __name__ == "__main__":
    unittest.main(verbosity=2)
