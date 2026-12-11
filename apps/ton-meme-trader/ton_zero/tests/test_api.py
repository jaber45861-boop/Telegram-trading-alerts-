"""HTTP API integration and security tests (offline provider)."""

from __future__ import annotations

import json
import sqlite3
import unittest
from unittest import mock

from ton_zero.api.auth import Identity
from ton_zero.api.server import TonZeroApi
from ton_zero.errors import ProviderError
from ton_zero.market.service import MarketService
from ton_zero.storage import SCHEMA_VERSION, Database

from .helpers import (
    FakeProvider,
    TOKEN_ADDRESS,
    TOKEN_ADDRESS_2,
    make_settings,
    make_snapshot,
    temp_db_path,
)

ORIGIN = "https://market-tasks.com"


class ApiTestBase(unittest.TestCase):
    snapshots: list = []
    provider_error: ProviderError | None = None

    def setUp(self):
        self.settings = make_settings(temp_db_path())
        self.provider = FakeProvider(list(self.snapshots), error=self.provider_error)
        self.db = Database(self.settings.db_path)
        self.db.migrate()
        self.api = TonZeroApi(
            self.settings,
            db=self.db,
            market=MarketService([self.provider]),
        )
        self.token = self.session_for("tg:1")

    # ----------------------------------------------------------------- helpers

    def session_for(self, user_id: str) -> str:
        return self.api.signer.mint(Identity(user_id=user_id, source="test")).token

    def call(self, method, path, *, token=None, body=None, headers=None, query=None, origin=None):
        merged = dict(headers or {})
        if token:
            merged["authorization"] = f"Bearer {token}"
        if origin:
            merged["origin"] = origin
        payload = b"" if body is None else (
            body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        )
        return self.api.handle(method, path, query or {}, merged, payload)


class HealthAndAuthTests(ApiTestBase):
    def test_liveness_is_public_and_declares_paper_mode(self):
        response = self.call("GET", "/health")
        self.assertEqual(response.status, 200)
        data = response.payload["data"]
        self.assertEqual(data["trading_mode"], "paper_only")
        self.assertEqual(data["live_execution"], "disabled")
        self.assertEqual(set(data), {"service", "version", "trading_mode", "live_execution"})
        self.assertNotIn("database", data)

    def test_liveness_is_independent_of_the_database(self):
        with mock.patch.object(self.db, "healthy", side_effect=sqlite3.OperationalError("locked")):
            response = self.call("GET", "/health")
        self.assertEqual(response.status, 200)
        self.assertNotIn("database", response.payload["data"])

    def test_liveness_status_code_self_mismatch_with_readiness(self):
        plain = self.call("GET", "/health")
        versioned = self.call("GET", "/api/v1/health")
        self.assertEqual(plain.status, 200)
        self.assertEqual(versioned.status, 200)
        # liveness carries no database section; readiness does when the database
        # is healthy (which it always is in the suite).
        self.assertNotIn("database", plain.payload["data"])
        self.assertIn("database", versioned.payload["data"])

    def test_readiness_200_when_database_healthy(self):
        response = self.call("GET", "/api/v1/health")
        self.assertEqual(response.status, 200)
        self.assertTrue(response.payload["data"]["database"]["ok"])
        self.assertEqual(response.payload["data"]["database"]["schema_version"], SCHEMA_VERSION)
        self.assertNotIn("Retry-After", response.headers)

    def test_versioned_health_exposes_no_secrets_or_accounts(self):
        self.db.create_user(
            user_id="usr_health",
            email="owner@example.com",
            email_normalized="owner@example.com",
            password_hash=None,
            now=1_700_000_000,
        )
        response = self.call("GET", "/api/v1/health")
        self.assertEqual(response.status, 200)
        body = json.dumps(response.payload)
        for marker in ("password", "secret", "session", "csrf", "cookie", "owner@example.com", "usr_health"):
            self.assertNotIn(marker, body.lower(), marker)
        self.assertEqual(
            set(response.payload["data"]),
            {"service", "version", "trading_mode", "live_execution", "uptime_seconds", "database", "providers"},
        )

    def test_readiness_503_when_database_unhealthy(self):
        self.db.create_user(
            user_id="usr_write",
            email="owner@example.com",
            email_normalized="owner@example.com",
            password_hash=None,
            now=1_700_000_000,
        )
        with mock.patch.object(self.db, "healthy", side_effect=sqlite3.OperationalError("unavailable")):
            response = self.call("GET", "/api/v1/health")
        self.assertEqual(response.status, 503)
        self.assertFalse(response.payload["data"]["database"]["ok"])
        self.assertIsNone(response.payload["data"]["database"]["schema_version"])
        self.assertEqual(response.headers.get("Retry-After"), "5")
        body = json.dumps(response.payload).lower()
        for marker in ("password", "secret", "session", "csrf", "cookie", "owner@example.com", "usr_write"):
            self.assertNotIn(marker, body, marker)
        self.assertIn("Retry-After", response.headers)

    def test_meta_requires_a_session(self):
        response = self.call("GET", "/api/v1/meta")
        self.assertEqual(response.status, 401)
        self.assertEqual(response.payload["error"]["code"], "missing_session")

    def test_browser_supplied_user_header_is_ignored(self):
        response = self.call(
            "GET", "/api/v1/meta", headers={"x-ton-zero-user": "tg:999", "x-user-id": "tg:999"}
        )
        self.assertEqual(response.status, 401)

    def test_meta_reports_no_wallet_access(self):
        response = self.call("GET", "/api/v1/meta", token=self.token)
        self.assertEqual(response.status, 200)
        data = response.payload["data"]
        self.assertEqual(data["wallet_access"], "none")
        self.assertEqual(data["user_scope"], "authenticated_session")
        self.assertNotIn("telegram_bot_token", json.dumps(data))

    def test_register_endpoint_creates_account_and_cookie(self):
        response = self.call(
            "POST", "/api/v1/auth/register",
            body={"email": "new@example.com", "password": "longpassword1"},
        )
        self.assertEqual(response.status, 201)
        data = response.payload["data"]
        self.assertTrue(data["csrf_token"])
        cookies = response.headers["Set-Cookie"]
        self.assertTrue(any(item.startswith("tz_session=") for item in cookies))
        self.assertTrue(any(item.startswith("tz_csrf=") for item in cookies))
        self.assertNotIn("password_hash", json.dumps(data))
        self.assertNotIn("scrypt$", json.dumps(data))

    def test_auth_endpoint_rejects_unknown_fields(self):
        response = self.call(
            "POST", "/api/v1/auth/register",
            body={"email": "x@example.com", "password": "longpassword1", "user_id": "tg:1"},
        )
        self.assertEqual(response.status, 400)
        self.assertEqual(response.payload["error"]["code"], "unknown_field")

    def test_expired_or_forged_session_is_rejected(self):
        response = self.call("GET", "/api/v1/meta", token="tz1.abc.def")
        self.assertEqual(response.status, 401)

    def test_users_are_isolated(self):
        other = self.session_for("tg:2")
        self.call("POST", "/api/v1/paper/orders", token=self.token,
                  body={"address": TOKEN_ADDRESS, "side": "buy", "usd_amount": 50})
        portfolio = self.call("GET", "/api/v1/paper/portfolio", token=other)
        self.assertEqual(portfolio.status, 200)
        self.assertEqual(portfolio.payload["data"]["open_positions"], 0)
        self.assertEqual(portfolio.payload["data"]["cash_usd"], "1000.00000000")


class CorsTests(ApiTestBase):
    def test_allowed_origin_is_echoed(self):
        response = self.call("GET", "/health", origin=ORIGIN)
        self.assertEqual(response.headers.get("Access-Control-Allow-Origin"), ORIGIN)

    def test_unlisted_origin_is_refused(self):
        response = self.call("GET", "/health", origin="https://evil.example")
        self.assertEqual(response.status, 403)
        self.assertEqual(response.payload["error"]["code"], "origin_not_allowed")
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)

    def test_preflight(self):
        response = self.call("OPTIONS", "/api/v1/paper/orders", origin=ORIGIN)
        self.assertEqual(response.status, 204)
        self.assertIn("POST", response.headers["Access-Control-Allow-Methods"])
        self.assertIn("Authorization", response.headers["Access-Control-Allow-Headers"])


class AnalysisTests(ApiTestBase):
    snapshots = [make_snapshot(address=TOKEN_ADDRESS, symbol="TST")]

    def test_analysis_returns_score_and_evidence(self):
        response = self.call("GET", "/api/v1/analyze", token=self.token,
                             query={"address": [TOKEN_ADDRESS]})
        self.assertEqual(response.status, 200)
        data = response.payload["data"]
        self.assertIn("analysis", data)
        self.assertIn("market", data)
        analysis = data["analysis"]
        self.assertIsInstance(analysis["score"], int)
        self.assertIn(analysis["status"],
                      {"LOW_CONFIDENCE", "HIGH_RISK", "WATCH", "NEUTRAL", "POSITIVE_SETUP"})
        self.assertTrue(analysis["disclaimer"])
        self.assertIn("missing_checks", analysis)
        self.assertTrue(data["market"]["provenance"]["verified"])
        self.assertFalse(data["market"]["provenance"]["estimated"])

    def test_analysis_is_stored_for_the_session_user_only(self):
        self.call("GET", "/api/v1/analyze", token=self.token, query={"address": [TOKEN_ADDRESS]})
        mine = self.call("GET", "/api/v1/analyses", token=self.token)
        theirs = self.call("GET", "/api/v1/analyses", token=self.session_for("tg:2"))
        self.assertEqual(len(mine.payload["data"]["items"]), 1)
        self.assertEqual(theirs.payload["data"]["items"], [])

    def test_invalid_address_is_rejected_before_any_provider_call(self):
        response = self.call("GET", "/api/v1/analyze", token=self.token,
                             query={"address": ["not-an-address"]})
        self.assertEqual(response.status, 400)
        self.assertEqual(response.payload["error"]["code"], "validation_error")
        self.assertEqual(self.provider.calls, [])

    def test_missing_address(self):
        response = self.call("GET", "/api/v1/analyze", token=self.token)
        self.assertEqual(response.status, 400)


class PaperOrderApiTests(ApiTestBase):
    snapshots = [make_snapshot(address=TOKEN_ADDRESS, price="0.001")]

    def test_buy_then_portfolio_then_sell(self):
        buy = self.call("POST", "/api/v1/paper/orders", token=self.token,
                        body={"address": TOKEN_ADDRESS, "side": "buy", "usd_amount": 100})
        self.assertEqual(buy.status, 200, buy.payload)
        self.assertEqual(buy.payload["data"]["mode"], "paper")
        quantity = buy.payload["data"]["quantity"]

        portfolio = self.call("GET", "/api/v1/paper/portfolio", token=self.token)
        self.assertEqual(portfolio.status, 200)
        data = portfolio.payload["data"]
        self.assertEqual(data["open_positions"], 1)
        self.assertTrue(data["positions"][0]["mark_price_usd"])
        self.assertTrue(data["unrealized_complete"])
        self.assertEqual(len(data["recent_orders"]), 1)

        sell = self.call("POST", "/api/v1/paper/orders", token=self.token,
                         body={"address": TOKEN_ADDRESS, "side": "sell", "token_quantity": quantity})
        self.assertEqual(sell.status, 200, sell.payload)
        self.assertTrue(sell.payload["data"]["position_closed"])

        orders = self.call("GET", "/api/v1/paper/orders", token=self.token)
        self.assertEqual(len(orders.payload["data"]["items"]), 2)
        self.assertEqual(orders.payload["data"]["items"][0]["side"], "sell")

    def test_live_mode_is_refused_and_audited(self):
        response = self.call("POST", "/api/v1/paper/orders", token=self.token,
                             body={"mode": "live", "address": TOKEN_ADDRESS,
                                   "side": "buy", "usd_amount": 10})
        self.assertEqual(response.status, 403)
        self.assertEqual(response.payload["error"]["code"], "live_execution_forbidden")
        audit = self.call("GET", "/api/v1/audit", token=self.token)
        self.assertEqual(audit.payload["data"]["items"], [])  # anonymous denial, not user data

    def test_signing_payload_is_refused(self):
        for field, value in (("boc", "te6ccgEBAQEAAgAAAA=="), ("private_key", "abc"),
                             ("mnemonic", ["a"] * 24), ("signature", "deadbeef")):
            with self.subTest(field=field):
                response = self.call("POST", "/api/v1/paper/orders", token=self.token,
                                     body={"address": TOKEN_ADDRESS, "side": "buy",
                                           "usd_amount": 10, field: value})
                self.assertEqual(response.status, 403)
                self.assertEqual(response.payload["error"]["code"], "live_execution_forbidden")

    def test_unknown_order_field_is_rejected(self):
        wallet = self.call("POST", "/api/v1/paper/orders", token=self.token,
                           body={"address": TOKEN_ADDRESS, "side": "buy",
                                 "usd_amount": 10, "wallet_address": "UQ" + "a" * 46})
        self.assertEqual(wallet.status, 403)
        self.assertEqual(wallet.payload["error"]["code"], "live_execution_forbidden")

        response = self.call("POST", "/api/v1/paper/orders", token=self.token,
                             body={"address": TOKEN_ADDRESS, "side": "buy",
                                   "usd_amount": 10, "leverage": 5})
        self.assertEqual(response.status, 400)
        self.assertEqual(response.payload["error"]["code"], "unknown_field")

    def test_invalid_side_and_missing_address(self):
        bad_side = self.call("POST", "/api/v1/paper/orders", token=self.token,
                             body={"address": TOKEN_ADDRESS, "side": "yolo", "usd_amount": 10})
        self.assertEqual(bad_side.status, 400)
        self.assertEqual(bad_side.payload["error"]["code"], "invalid_side")

        no_address = self.call("POST", "/api/v1/paper/orders", token=self.token,
                               body={"side": "buy", "usd_amount": 10})
        self.assertEqual(no_address.status, 400)

    def test_invalid_json_and_oversized_body(self):
        bad = self.call("POST", "/api/v1/paper/orders", token=self.token, body=b"{not json")
        self.assertEqual(bad.status, 400)
        self.assertEqual(bad.payload["error"]["code"], "invalid_json")

        huge = self.call("POST", "/api/v1/paper/orders", token=self.token, body=b"x" * 20_000)
        self.assertEqual(huge.status, 413)

    def test_audit_trail_records_paper_orders(self):
        self.call("POST", "/api/v1/paper/orders", token=self.token,
                  body={"address": TOKEN_ADDRESS, "side": "buy", "usd_amount": 10})
        audit = self.call("GET", "/api/v1/audit", token=self.token)
        actions = {item["action"] for item in audit.payload["data"]["items"]}
        self.assertIn("paper_order", actions)
        for item in audit.payload["data"]["items"]:
            self.assertEqual(item["actor"], "tg:1")


class StaleDataApiTests(ApiTestBase):
    snapshots = [make_snapshot(address=TOKEN_ADDRESS, age_seconds=900)]

    def test_stale_market_data_blocks_paper_orders(self):
        response = self.call("POST", "/api/v1/paper/orders", token=self.token,
                             body={"address": TOKEN_ADDRESS, "side": "buy", "usd_amount": 10})
        self.assertEqual(response.status, 400)
        self.assertEqual(response.payload["error"]["code"], "stale_price_data")


class ProviderDownApiTests(ApiTestBase):
    provider_error = ProviderError("down", kind="unavailable")

    def test_provider_failure_is_a_503_and_not_fake_data(self):
        response = self.call("GET", "/api/v1/analyze", token=self.token,
                             query={"address": [TOKEN_ADDRESS]})
        self.assertEqual(response.status, 503)
        self.assertEqual(response.payload["error"]["code"], "provider_error")


class RateLimitTests(unittest.TestCase):
    def test_login_endpoint_is_rate_limited(self):
        settings = make_settings(temp_db_path(), TON_ZERO_LOGIN_RATE_LIMIT="3")
        db = Database(settings.db_path)
        db.migrate()
        api = TonZeroApi(settings, db=db,
                         market=MarketService([FakeProvider([make_snapshot()])]))
        body = json.dumps({"email": "nobody@example.com", "password": "wrongpassword1"}).encode()
        statuses = [api.handle("POST", "/api/v1/auth/login", {}, {}, body).status for _ in range(4)]
        self.assertEqual(statuses[-1], 429)
        self.assertEqual(statuses[0], 401)


class UnknownRouteTests(ApiTestBase):
    def test_unknown_route(self):
        response = self.call("GET", "/api/v1/nope", token=self.token)
        self.assertEqual(response.status, 404)
        self.assertEqual(response.payload["error"]["code"], "not_found")

    def test_post_to_get_only_route(self):
        response = self.call("POST", "/health")
        self.assertEqual(response.status, 404)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
