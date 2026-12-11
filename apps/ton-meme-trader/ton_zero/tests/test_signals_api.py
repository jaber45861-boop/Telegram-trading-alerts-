"""HTTP tests for the strategy router (signals + watchlist)."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from decimal import Decimal

from ton_zero.api.auth import Identity
from ton_zero.api.strategy_server import StrategyApi
from ton_zero.market.service import MarketService
from ton_zero.signals.models import REQUIRED_SIGNAL_KEYS
from ton_zero.storage import Database

from .helpers import (
    FakeProvider,
    TOKEN_ADDRESS,
    TOKEN_ADDRESS_2,
    make_settings,
    make_snapshot,
    temp_db_path,
)

NOW = 1_700_000_000


class ApiHarness:
    def __init__(
        self,
        *,
        snapshots=None,
        watchlist_limit: int = 25,
        signals_rate_limit: int = 600,
    ) -> None:
        self.clock = [NOW]
        self.settings = make_settings(temp_db_path(), **{"TON_ZERO_API_RATE_LIMIT": "600"})
        self.db = Database(self.settings.db_path)
        self.db.migrate()
        self.provider = FakeProvider(
            snapshots
            if snapshots is not None
            else [
                make_snapshot(address=TOKEN_ADDRESS, price="0.0012", liquidity="52000",
                              volume_h1="3000", observed_at=NOW),
                make_snapshot(address=TOKEN_ADDRESS_2, price="0.0012", liquidity="52000",
                              volume_h1="3000", observed_at=NOW),
            ]
        )
        self.api = StrategyApi(
            self.settings,
            db=self.db,
            market=MarketService([self.provider]),
            clock=lambda: self.clock[0],
            watchlist_limit=watchlist_limit,
            signals_rate_limit=signals_rate_limit,
        )

    def token(self, user_id: str = "tg:1") -> str:
        return self.api.signer.mint(Identity(user_id=user_id, source="telegram")).token

    def warm(self, address: str = TOKEN_ADDRESS, end: int = NOW - 60) -> None:
        for index, price in enumerate(("0.00100", "0.00102", "0.00104")):
            self.api.history.add(
                make_snapshot(
                    address=address, price=price, liquidity="40000",
                    observed_at=end - (2 - index) * 60,
                )
            )

    def call(self, method, path, *, user="tg:1", body=None, query=None, headers=None):
        merged = dict(headers or {})
        if user is not None:
            merged["authorization"] = f"Bearer {self.token(user)}"
        payload = b"" if body is None else json.dumps(body).encode("utf-8")
        return self.api.handle(method, path, query or {}, merged, payload)


class UnauthorizedTests(unittest.TestCase):
    def test_every_strategy_endpoint_requires_a_session(self):
        harness = ApiHarness()
        for method, path in (
            ("GET", "/api/v1/signals"),
            ("GET", "/api/v1/signals/sig_abcdef123456"),
            ("GET", "/api/v1/watchlist"),
            ("POST", "/api/v1/watchlist"),
            ("DELETE", f"/api/v1/watchlist/{TOKEN_ADDRESS}"),
        ):
            with self.subTest(path=path):
                response = harness.call(method, path, user=None)
                self.assertEqual(response.status, 401)
                self.assertEqual(response.payload["error"]["code"], "missing_session")

    def test_browser_supplied_user_header_is_not_identity(self):
        harness = ApiHarness()
        response = harness.call(
            "GET", "/api/v1/watchlist", user=None,
            headers={"x-ton-zero-user": "tg:999", "x-user-id": "tg:999"},
        )
        self.assertEqual(response.status, 401)

    def test_wallet_identifier_in_body_is_refused(self):
        harness = ApiHarness()
        response = harness.call(
            "POST", "/api/v1/watchlist",
            body={"address": TOKEN_ADDRESS, "wallet_address": "UQ" + "a" * 46},
        )
        self.assertEqual(response.status, 403)
        self.assertEqual(response.payload["error"]["code"], "live_execution_forbidden")


class WatchlistApiTests(unittest.TestCase):
    def test_add_list_and_remove(self):
        harness = ApiHarness()
        added = harness.call("POST", "/api/v1/watchlist", body={"address": TOKEN_ADDRESS})
        self.assertEqual(added.status, 200)
        self.assertTrue(added.payload["data"]["created"])
        self.assertEqual(added.payload["data"]["count"], 1)
        self.assertEqual(added.payload["data"]["limit"], 25)

        listed = harness.call("GET", "/api/v1/watchlist")
        self.assertEqual(listed.payload["data"]["count"], 1)
        self.assertEqual(listed.payload["data"]["items"][0]["symbol"], "TST")

        duplicate = harness.call("POST", "/api/v1/watchlist", body={"address": TOKEN_ADDRESS})
        self.assertFalse(duplicate.payload["data"]["created"])
        self.assertEqual(duplicate.payload["data"]["count"], 1)

        removed = harness.call("DELETE", f"/api/v1/watchlist/{TOKEN_ADDRESS}")
        self.assertEqual(removed.status, 200)
        self.assertTrue(removed.payload["data"]["removed"])
        self.assertEqual(removed.payload["data"]["count"], 0)

        again = harness.call("DELETE", f"/api/v1/watchlist/{TOKEN_ADDRESS}")
        self.assertEqual(again.status, 404)
        self.assertEqual(again.payload["error"]["code"], "watchlist_entry_not_found")

    def test_invalid_ton_address_is_rejected(self):
        harness = ApiHarness()
        response = harness.call("POST", "/api/v1/watchlist", body={"address": "not-a-ton-address"})
        self.assertEqual(response.status, 400)
        self.assertEqual(response.payload["error"]["code"], "validation_error")
        self.assertEqual(harness.provider.calls, [])

    def test_non_ton_pair_is_rejected(self):
        harness = ApiHarness(
            snapshots=[make_snapshot(address=TOKEN_ADDRESS, observed_at=NOW)]
        )
        harness.provider.snapshots = [
            replace(harness.provider.snapshots[0], chain="ethereum")
        ]
        response = harness.call("POST", "/api/v1/watchlist", body={"address": TOKEN_ADDRESS})
        self.assertEqual(response.status, 400)
        self.assertEqual(response.payload["error"]["code"], "non_ton_pair")

    def test_unknown_field_is_rejected(self):
        harness = ApiHarness()
        response = harness.call(
            "POST", "/api/v1/watchlist", body={"address": TOKEN_ADDRESS, "notes": "hi"}
        )
        self.assertEqual(response.status, 400)
        self.assertEqual(response.payload["error"]["code"], "unknown_field")

    def test_watchlist_limit_is_enforced(self):
        harness = ApiHarness(watchlist_limit=1)
        first = harness.call("POST", "/api/v1/watchlist", body={"address": TOKEN_ADDRESS})
        self.assertEqual(first.status, 200)
        second = harness.call("POST", "/api/v1/watchlist", body={"address": TOKEN_ADDRESS_2})
        self.assertEqual(second.status, 422)
        self.assertEqual(second.payload["error"]["code"], "watchlist_limit")

    def test_watchlists_are_isolated_per_user(self):
        harness = ApiHarness()
        harness.call("POST", "/api/v1/watchlist", body={"address": TOKEN_ADDRESS})

        theirs = harness.call("GET", "/api/v1/watchlist", user="tg:2")
        self.assertEqual(theirs.payload["data"]["count"], 0)

        removal = harness.call(
            "DELETE", f"/api/v1/watchlist/{TOKEN_ADDRESS}", user="tg:2"
        )
        self.assertEqual(removal.status, 404)
        self.assertEqual(
            harness.call("GET", "/api/v1/watchlist").payload["data"]["count"], 1
        )


class SignalsApiTests(unittest.TestCase):
    def test_empty_list_before_any_generation(self):
        harness = ApiHarness()
        response = harness.call("GET", "/api/v1/signals")
        self.assertEqual(response.status, 200)
        data = response.payload["data"]
        self.assertEqual(data["items"], [])
        self.assertEqual(data["count"], 0)
        self.assertIsNone(data["refresh"])
        self.assertEqual(data["execution"], "paper_only")

    def test_refresh_without_watchlist_is_rejected(self):
        harness = ApiHarness()
        response = harness.call("GET", "/api/v1/signals", query={"refresh": ["1"]})
        self.assertEqual(response.status, 400)
        self.assertEqual(response.payload["error"]["code"], "empty_watchlist")

    def test_refresh_generates_signals_and_detail_matches_contract(self):
        harness = ApiHarness()
        harness.warm()
        harness.call("POST", "/api/v1/watchlist", body={"address": TOKEN_ADDRESS})

        generated = harness.call("GET", "/api/v1/signals", query={"refresh": ["1"]})
        self.assertEqual(generated.status, 200)
        data = generated.payload["data"]
        self.assertGreaterEqual(data["refresh"]["created_count"], 1)
        self.assertEqual(data["count"], data["refresh"]["created_count"])

        signal = data["items"][0]
        for key in REQUIRED_SIGNAL_KEYS:
            self.assertIn(key, signal)
        self.assertEqual(signal["user_id"], "tg:1")
        self.assertEqual(signal["status"], "ACTIVE")
        self.assertEqual(signal["execution"], "paper_only")

        detail = harness.call("GET", f"/api/v1/signals/{signal['signal_id']}")
        self.assertEqual(detail.status, 200)
        self.assertEqual(detail.payload["data"]["signal_id"], signal["signal_id"])

    def test_signal_detail_is_user_scoped(self):
        harness = ApiHarness()
        harness.warm()
        harness.call("POST", "/api/v1/watchlist", body={"address": TOKEN_ADDRESS})
        signal = harness.call(
            "GET", "/api/v1/signals", query={"refresh": ["1"]}
        ).payload["data"]["items"][0]

        theirs = harness.call("GET", f"/api/v1/signals/{signal['signal_id']}", user="tg:2")
        self.assertEqual(theirs.status, 404)
        self.assertEqual(theirs.payload["error"]["code"], "signal_not_found")

        unknown = harness.call("GET", "/api/v1/signals/sig_does_not_exist")
        self.assertEqual(unknown.status, 404)

    def test_signals_expire_with_time(self):
        harness = ApiHarness()
        harness.warm()
        harness.call("POST", "/api/v1/watchlist", body={"address": TOKEN_ADDRESS})
        harness.call("GET", "/api/v1/signals", query={"refresh": ["1"]})

        harness.clock[0] = NOW + 5000
        expired = harness.call("GET", "/api/v1/signals", query={"status": ["EXPIRED"]})
        self.assertEqual(expired.status, 200)
        self.assertGreaterEqual(expired.payload["data"]["count"], 1)
        self.assertTrue(all(item["status"] == "EXPIRED" for item in expired.payload["data"]["items"]))

        active = harness.call("GET", "/api/v1/signals", query={"status": ["ACTIVE"]})
        self.assertEqual(active.payload["data"]["count"], 0)

    def test_invalid_status_filter_is_rejected(self):
        harness = ApiHarness()
        response = harness.call("GET", "/api/v1/signals", query={"status": ["bogus"]})
        self.assertEqual(response.status, 400)
        self.assertEqual(response.payload["error"]["code"], "invalid_status")

    def test_address_filter_and_invalid_address(self):
        harness = ApiHarness()
        harness.warm(TOKEN_ADDRESS)
        harness.warm(TOKEN_ADDRESS_2)
        harness.call("POST", "/api/v1/watchlist", body={"address": TOKEN_ADDRESS})
        harness.call("POST", "/api/v1/watchlist", body={"address": TOKEN_ADDRESS_2})
        harness.call("GET", "/api/v1/signals", query={"refresh": ["1"]})

        filtered = harness.call("GET", "/api/v1/signals", query={"address": [TOKEN_ADDRESS]})
        self.assertEqual(filtered.status, 200)
        self.assertTrue(filtered.payload["data"]["items"])
        self.assertTrue(
            all(item["token_address"] == TOKEN_ADDRESS for item in filtered.payload["data"]["items"])
        )

        bad = harness.call("GET", "/api/v1/signals", query={"address": ["nope"]})
        self.assertEqual(bad.status, 400)

    def test_unknown_route_for_junk_signal_id(self):
        harness = ApiHarness()
        response = harness.call("GET", "/api/v1/signals/@@@")
        self.assertEqual(response.status, 404)


class ThrottleTests(unittest.TestCase):
    def test_per_user_throttle_returns_429(self):
        harness = ApiHarness(signals_rate_limit=2)
        statuses = [harness.call("GET", "/api/v1/watchlist").status for _ in range(3)]
        self.assertEqual(statuses[:2], [200, 200])
        self.assertEqual(statuses[2], 429)

    def test_other_users_are_not_affected_by_one_users_throttle(self):
        harness = ApiHarness(signals_rate_limit=1)
        first = harness.call("GET", "/api/v1/watchlist")
        blocked = harness.call("GET", "/api/v1/watchlist")
        other = harness.call("GET", "/api/v1/watchlist", user="tg:2")
        self.assertEqual(first.status, 200)
        self.assertEqual(blocked.status, 429)
        self.assertEqual(other.status, 200)


class HealthTests(unittest.TestCase):
    def test_health_reports_strategy_store_and_scheduler_state(self):
        harness = ApiHarness()
        response = harness.call("GET", "/api/v1/health")
        data = response.payload["data"]
        self.assertEqual(data["signals"]["store_schema_version"], 1)
        self.assertEqual(data["signals"]["ttl_seconds"], 900)
        self.assertIsNone(data["scheduler"]["last_run"])
        self.assertEqual(data["live_execution"], "disabled")

    def test_meta_lists_strategies(self):
        harness = ApiHarness()
        response = harness.call("GET", "/api/v1/meta")
        self.assertEqual(response.status, 200)
        ids = [item["id"] for item in response.payload["data"]["strategies"]]
        self.assertEqual(
            ids, ["momentum", "volume_breakout", "liquidity_growth", "pressure", "reversal"]
        )
        self.assertEqual(response.payload["data"]["signal_contract"]["execution"], "paper_only")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
