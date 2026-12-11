"""Password login, logout, rotation, expiry and throttling."""

from __future__ import annotations

import unittest

from ton_zero.storage import REVOKED_SESSION_RETENTION_SECONDS
from ton_zero.tests.auth_harness import AuthHarness
from ton_zero.tests.helpers import make_settings, temp_db_path

PASSWORD = "longpassword1"
EMAIL = "user@example.com"


class PasswordLoginTests(unittest.TestCase):
    def setUp(self):
        self.now = [1_700_000_000]
        settings = make_settings(temp_db_path(), TON_ZERO_SESSION_TTL="600")
        self.harness = AuthHarness(settings=settings, clock=lambda: self.now[0])
        self.harness.register(EMAIL, PASSWORD)
        # Fresh jar: start every test from the login page, not the signup session.
        self.harness.cookies.clear()

    def test_successful_login_sets_cookie_session(self):
        response = self.harness.login(EMAIL, PASSWORD)
        self.assertEqual(response.status, 200)
        self.assertTrue(response.payload["data"]["user"]["id"].startswith("usr_"))
        self.assertIn("tz_session", self.harness.cookies)
        self.assertEqual(self.harness.me().status, 200)

    def test_wrong_password_is_rejected(self):
        response = self.harness.login(EMAIL, "wrongpassword1")
        self.assertEqual(response.status, 401)
        self.assertEqual(response.payload["error"]["code"], "invalid_credentials")
        self.assertNotIn("tz_session", self.harness.cookies)

    def test_unknown_account_looks_identical_to_wrong_password(self):
        wrong = self.harness.login(EMAIL, "wrongpassword1")
        unknown = self.harness.login("nobody@example.com", "wrongpassword1")
        self.assertEqual(wrong.status, unknown.status)
        self.assertEqual(
            wrong.payload["error"]["message"], unknown.payload["error"]["message"]
        )
        self.assertEqual(wrong.payload["error"]["code"], unknown.payload["error"]["code"])

    def test_missing_password_is_a_validation_error(self):
        response = self.harness.request("POST", "/api/v1/auth/login", {"email": EMAIL})
        self.assertEqual(response.status, 400)
        self.assertEqual(response.payload["error"]["code"], "invalid_password")

    def test_login_rotates_the_previous_session(self):
        self.assertEqual(self.harness.login(EMAIL, PASSWORD).status, 200)
        first_cookie = self.harness.cookie_header()
        self.assertEqual(self.harness.login(EMAIL, PASSWORD).status, 200)
        self.assertNotEqual(first_cookie, self.harness.cookie_header())

        stale = self.harness.request(
            "GET", "/api/v1/auth/me", headers={"cookie": first_cookie}, send_cookies=False
        )
        self.assertEqual(stale.status, 401)
        self.assertEqual(stale.payload["error"]["code"], "session_revoked")

    def test_logout_revokes_the_session_server_side(self):
        self.harness.login(EMAIL, PASSWORD)
        live_cookie = self.harness.cookie_header()
        self.assertEqual(self.harness.logout().status, 200)
        self.assertNotIn("tz_session", self.harness.cookies)

        stale = self.harness.request(
            "GET", "/api/v1/auth/me", headers={"cookie": live_cookie}, send_cookies=False
        )
        self.assertEqual(stale.status, 401)
        self.assertEqual(stale.payload["error"]["code"], "session_revoked")

    def test_session_expires(self):
        self.harness.login(EMAIL, PASSWORD)
        self.assertEqual(self.harness.me().status, 200)
        self.now[0] += 601
        response = self.harness.me()
        self.assertEqual(response.status, 401)
        self.assertEqual(response.payload["error"]["code"], "session_expired")

    def test_login_purges_revoked_sessions_past_retention(self):
        self.harness.login(EMAIL, PASSWORD)
        stale_token = self.harness.cookies["tz_session"]
        self.assertEqual(self.harness.logout().status, 200)
        self.now[0] += REVOKED_SESSION_RETENTION_SECONDS + 1

        self.assertEqual(self.harness.login(EMAIL, PASSWORD).status, 200)
        self.assertIsNone(
            self.harness.db.find_session(self.harness.api.signer.token_hash(stale_token))
        )
        self.assertEqual(self.harness.me().status, 200)

    def test_repeated_failures_lock_the_account_for_the_window(self):
        settings = make_settings(
            temp_db_path(),
            TON_ZERO_LOGIN_MAX_FAILURES="3",
            TON_ZERO_LOGIN_FAILURE_WINDOW="900",
        )
        harness = AuthHarness(settings=settings, clock=lambda: self.now[0])
        harness.register(EMAIL, PASSWORD)
        harness.cookies.clear()
        for _ in range(3):
            self.assertEqual(harness.login(EMAIL, "wrongpassword1").status, 401)
        blocked = harness.login(EMAIL, PASSWORD)
        self.assertEqual(blocked.status, 429)
        self.assertEqual(blocked.payload["error"]["code"], "rate_limited")

    def test_successful_login_clears_previous_failures(self):
        settings = make_settings(
            temp_db_path(),
            TON_ZERO_LOGIN_MAX_FAILURES="3",
            TON_ZERO_LOGIN_FAILURE_WINDOW="900",
        )
        harness = AuthHarness(settings=settings, clock=lambda: self.now[0])
        harness.register(EMAIL, PASSWORD)
        harness.cookies.clear()
        harness.login(EMAIL, "wrongpassword1")
        harness.login(EMAIL, "wrongpassword1")
        self.assertEqual(harness.login(EMAIL, PASSWORD).status, 200)
        harness.cookies.clear()
        for _ in range(2):
            self.assertEqual(harness.login(EMAIL, "wrongpassword1").status, 401)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
