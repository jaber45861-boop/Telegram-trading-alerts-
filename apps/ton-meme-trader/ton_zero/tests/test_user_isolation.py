"""Cross-user isolation and browser-security checks on the new session model."""

from __future__ import annotations

import unittest

from ton_zero.api.auth import Identity
from ton_zero.tests.auth_harness import StrategyHarness
from ton_zero.tests.helpers import TOKEN_ADDRESS, make_snapshot

NOW = 1_700_000_000
SIGNAL_ID = "sig_test_0001"


class IsolationBase(unittest.TestCase):
    def setUp(self):
        self.harness = StrategyHarness(
            snapshots=[make_snapshot(address=TOKEN_ADDRESS, symbol="TST", observed_at=NOW)],
            clock=lambda: NOW,
        )
        self.user_a = self._signup("a@example.com")
        self.user_b = self._signup("b@example.com")

    def _signup(self, email: str):
        response = self.harness.register(email, "longpassword1")
        self.assertIn(response.status, {201})
        cookie = self.harness.cookie_header()
        csrf = self.harness.cookies.get("tz_csrf", "")
        self.harness.cookies.clear()
        return {
            "id": response.payload["data"]["user"]["id"],
            "cookie": cookie,
            "csrf": csrf,
        }

    def call(self, user, method, path, body=None, *, csrf=True, extra_headers=None,
             origin="https://market-tasks.com"):
        headers = {"cookie": user["cookie"]}
        if csrf and method.upper() not in {"GET", "HEAD", "OPTIONS"}:
            headers["x-csrf-token"] = user["csrf"]
        headers.update(extra_headers or {})
        return self.harness.request(
            method,
            path,
            body,
            headers=headers,
            send_cookies=False,
            csrf=False,
            origin=origin,
        )

    # ------------------------------------------------------------------ helpers

    def buy(self, user, amount: float = 50, **kwargs):
        return self.call(
            user,
            "POST",
            "/api/v1/paper/orders",
            {"address": TOKEN_ADDRESS, "side": "buy", "usd_amount": amount},
            **kwargs,
        )


class SessionSecurityTests(IsolationBase):
    def test_protected_routes_require_a_session(self):
        for method, path in (
            ("GET", "/api/v1/meta"),
            ("GET", "/api/v1/auth/me"),
            ("GET", "/api/v1/paper/portfolio"),
            ("GET", "/api/v1/paper/orders"),
            ("GET", "/api/v1/watchlist"),
            ("GET", "/api/v1/signals"),
        ):
            with self.subTest(path=path):
                response = self.harness.request(method, path, send_cookies=False)
                self.assertEqual(response.status, 401)
                self.assertEqual(response.payload["error"]["code"], "missing_session")

    def test_forged_user_header_is_ignored(self):
        response = self.harness.request(
            "GET",
            "/api/v1/meta",
            send_cookies=False,
            headers={"x-ton-zero-user": self.user_a["id"], "x-user-id": self.user_a["id"]},
        )
        self.assertEqual(response.status, 401)

    def test_tampered_cookie_is_rejected(self):
        response = self.call(
            self.user_a, "GET", "/api/v1/meta", extra_headers={"cookie": "tz_session=forged-token"}
        )
        self.assertEqual(response.status, 401)
        self.assertEqual(response.payload["error"]["code"], "invalid_session")

    def test_cookie_write_without_csrf_is_refused(self):
        response = self.buy(self.user_a, csrf=False)
        self.assertEqual(response.status, 403)
        self.assertEqual(response.payload["error"]["code"], "csrf_failed")

    def test_cookie_write_with_wrong_csrf_is_refused(self):
        response = self.call(
            self.user_a,
            "POST",
            "/api/v1/paper/orders",
            {"address": TOKEN_ADDRESS, "side": "buy", "usd_amount": 50},
            extra_headers={"x-csrf-token": "not-the-token"},
        )
        self.assertEqual(response.status, 403)
        self.assertEqual(response.payload["error"]["code"], "csrf_failed")

    def test_unapproved_origin_is_refused_for_credentials(self):
        response = self.call(
            self.user_a, "GET", "/api/v1/meta", origin="https://evil.example"
        )
        self.assertEqual(response.status, 403)
        self.assertEqual(response.payload["error"]["code"], "origin_not_allowed")
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)

    def test_cors_never_returns_wildcard_with_credentials(self):
        response = self.call(self.user_a, "GET", "/api/v1/meta")
        self.assertEqual(
            response.headers["Access-Control-Allow-Origin"], "https://market-tasks.com"
        )
        self.assertEqual(
            response.headers["Access-Control-Allow-Credentials"], "true"
        )

    def test_preflight_allows_csrf_header(self):
        response = self.harness.request(
            "OPTIONS",
            "/api/v1/paper/orders",
            send_cookies=False,
            headers={"Access-Control-Request-Method": "POST"},
        )
        self.assertEqual(response.status, 204)
        self.assertIn("X-CSRF-Token", response.headers["Access-Control-Allow-Headers"])

    def test_bearer_token_needs_no_csrf(self):
        bearer = self.harness.api.signer.mint(
            Identity(user_id=self.user_a["id"], source="test")
        ).token
        response = self.harness.request(
            "POST",
            "/api/v1/paper/orders",
            {"address": TOKEN_ADDRESS, "side": "buy", "usd_amount": 25},
            send_cookies=False,
            headers={"authorization": f"Bearer {bearer}"},
        )
        self.assertEqual(response.status, 200)


class CrossUserDataTests(IsolationBase):
    def test_portfolio_and_orders_are_per_user(self):
        self.assertEqual(self.buy(self.user_a, 50).status, 200)
        mine = self.call(self.user_a, "GET", "/api/v1/paper/portfolio")
        other = self.call(self.user_b, "GET", "/api/v1/paper/portfolio")
        self.assertEqual(mine.status, 200)
        self.assertEqual(other.status, 200)
        self.assertEqual(mine.payload["data"]["open_positions"], 1)
        self.assertEqual(other.payload["data"]["open_positions"], 0)
        self.assertEqual(other.payload["data"]["cash_usd"], "1000.00000000")

        a_orders = self.call(self.user_a, "GET", "/api/v1/paper/orders")
        b_orders = self.call(self.user_b, "GET", "/api/v1/paper/orders")
        self.assertEqual(len(a_orders.payload["data"]["items"]), 1)
        self.assertEqual(b_orders.payload["data"]["items"], [])

    def test_watchlist_is_per_user(self):
        added = self.call(
            self.user_a, "POST", "/api/v1/watchlist", {"address": TOKEN_ADDRESS}
        )
        self.assertEqual(added.status, 200)
        mine = self.call(self.user_a, "GET", "/api/v1/watchlist")
        other = self.call(self.user_b, "GET", "/api/v1/watchlist")
        self.assertEqual(mine.payload["data"]["count"], 1)
        self.assertEqual(other.payload["data"]["count"], 0)

    def test_signals_are_per_user(self):
        self.harness.api.store.insert_signal(
            signal_id=SIGNAL_ID,
            dedupe_key="dedupe-isolation",
            user_id=self.user_a["id"],
            token_key="0:" + "01" * 32,
            token_address=TOKEN_ADDRESS,
            pair_address="pair-isolation",
            strategy_name="momentum",
            strategy_version="1",
            direction="buy",
            confidence="MEDIUM",
            risk_score=40,
            source_timestamp=NOW,
            generated_at=NOW,
            expires_at=NOW + 3600,
            payload={
                "signal_id": SIGNAL_ID,
                "status": "ACTIVE",
                "symbol": "TST",
                "expires_at": NOW + 3600,
            },
        )
        mine = self.call(self.user_a, "GET", "/api/v1/signals")
        other = self.call(self.user_b, "GET", "/api/v1/signals")
        self.assertEqual(mine.payload["data"]["count"], 1)
        self.assertEqual(other.payload["data"]["count"], 0)

        blocked = self.call(self.user_b, "GET", f"/api/v1/signals/{SIGNAL_ID}")
        self.assertEqual(blocked.status, 404)
        self.assertEqual(blocked.payload["error"]["code"], "signal_not_found")

    def test_removing_another_users_watchlist_entry_fails(self):
        self.call(self.user_a, "POST", "/api/v1/watchlist", {"address": TOKEN_ADDRESS})
        response = self.call(
            self.user_b, "DELETE", f"/api/v1/watchlist/{TOKEN_ADDRESS}"
        )
        self.assertEqual(response.status, 404)
        still_there = self.call(self.user_a, "GET", "/api/v1/watchlist")
        self.assertEqual(still_there.payload["data"]["count"], 1)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
