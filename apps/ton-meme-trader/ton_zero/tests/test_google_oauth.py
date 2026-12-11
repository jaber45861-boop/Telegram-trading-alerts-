"""Google Identity Services verification and account linking (offline, mocked)."""

from __future__ import annotations

import json
import unittest

from ton_zero.api.oauth import TOKENINFO_URL
from ton_zero.errors import AuthError
from ton_zero.tests.auth_harness import AuthHarness
from ton_zero.tests.helpers import make_settings, temp_db_path

CLIENT_ID = "test-client.apps.googleusercontent.com"
NOW = 1_700_000_000
HERO_TOKEN = "header.payload.signature"


def claims(**overrides) -> dict:
    payload = {
        "aud": CLIENT_ID,
        "iss": "https://accounts.google.com",
        "exp": NOW + 600,
        "iat": NOW - 5,
        "email": "gmail.user@example.com",
        "email_verified": "true",
        "sub": "google-subject-1",
        "name": "Gmail User",
    }
    payload.update(overrides)
    return payload


class FakeTransport:
    def __init__(self, payload=None, error: Exception | None = None) -> None:
        self.payload = json.dumps(payload if payload is not None else claims()).encode()
        self.error = error
        self.calls: list[tuple[str, float]] = []

    def __call__(self, url: str, timeout: float) -> bytes:
        self.calls.append((url, timeout))
        if self.error is not None:
            raise self.error
        return self.payload


def make_harness(*, transport=None, client_id: str = CLIENT_ID, **kwargs):
    settings = make_settings(
        temp_db_path(),
        TON_ZERO_GOOGLE_CLIENT_ID=client_id,
        TON_ZERO_ENV="development",
    )
    return AuthHarness(
        settings=settings,
        google_transport=transport or FakeTransport(),
        clock=lambda: NOW,
        **kwargs,
    )


class GoogleVerificationTests(unittest.TestCase):
    def test_valid_token_creates_an_account(self):
        harness = make_harness()
        response = harness.google_login(HERO_TOKEN)
        self.assertEqual(response.status, 201)
        data = response.payload["data"]
        self.assertEqual(data["source"], "google")
        self.assertEqual(data["user"]["email"], "gmail.user@example.com")
        self.assertIn("tz_session", harness.cookies)
        row = harness.db.find_oauth_identity("google", "google-subject-1")
        self.assertIsNotNone(row)
        self.assertEqual(row["user_id"], data["user"]["id"])

    def test_token_is_verified_against_googles_endpoint(self):
        transport = FakeTransport()
        harness = make_harness(transport=transport)
        harness.google_login(HERO_TOKEN)
        self.assertEqual(len(transport.calls), 1)
        url, timeout = transport.calls[0]
        self.assertTrue(url.startswith(TOKENINFO_URL.split("?")[0]))
        self.assertIn("payload.signature", url)
        self.assertGreater(timeout, 0)

    def test_second_login_reuses_the_same_account(self):
        harness = make_harness()
        first = harness.google_login(HERO_TOKEN).payload["data"]["user"]["id"]
        harness.cookies.clear()
        second = harness.google_login(HERO_TOKEN)
        self.assertEqual(second.status, 200)
        self.assertEqual(second.payload["data"]["user"]["id"], first)

    def test_google_login_retires_the_presented_session(self):
        """Same rotation invariant as password login (no stale session survives)."""
        harness = make_harness()
        harness.register("rotate@example.com", "longpassword1")
        previous = harness.cookies["tz_session"]

        response = harness.google_login(HERO_TOKEN)
        self.assertIn(response.status, (200, 201))
        self.assertNotEqual(harness.cookies["tz_session"], previous)

        stale = harness.request(
            "GET",
            "/api/v1/auth/me",
            headers={"cookie": f"tz_session={previous}"},
            send_cookies=False,
        )
        self.assertEqual(stale.status, 401)
        self.assertEqual(harness.me().status, 200)

    def test_wrong_audience_is_rejected(self):
        harness = make_harness(transport=FakeTransport(claims(aud="someone-else")))
        response = harness.google_login(HERO_TOKEN)
        self.assertEqual(response.status, 401)
        self.assertEqual(response.payload["error"]["code"], "invalid_google_audience")

    def test_invalid_issuer_is_rejected(self):
        harness = make_harness(transport=FakeTransport(claims(iss="https://evil.example")))
        response = harness.google_login(HERO_TOKEN)
        self.assertEqual(response.status, 401)
        self.assertEqual(response.payload["error"]["code"], "invalid_google_issuer")

    def test_expired_token_is_rejected(self):
        harness = make_harness(transport=FakeTransport(claims(exp=NOW - 600)))
        response = harness.google_login(HERO_TOKEN)
        self.assertEqual(response.status, 401)
        self.assertEqual(response.payload["error"]["code"], "google_token_expired")

    def test_token_issued_in_the_future_is_rejected(self):
        harness = make_harness(transport=FakeTransport(claims(iat=NOW + 600)))
        response = harness.google_login(HERO_TOKEN)
        self.assertEqual(response.status, 401)
        self.assertEqual(response.payload["error"]["code"], "invalid_google_token")

    def test_unverified_email_is_rejected(self):
        harness = make_harness(
            transport=FakeTransport(claims(email_verified="false"))
        )
        response = harness.google_login(HERO_TOKEN)
        self.assertEqual(response.status, 401)
        self.assertEqual(response.payload["error"]["code"], "google_email_unverified")

    def test_missing_subject_is_rejected(self):
        harness = make_harness(transport=FakeTransport(claims(sub="")))
        response = harness.google_login(HERO_TOKEN)
        self.assertEqual(response.status, 401)
        self.assertEqual(response.payload["error"]["code"], "invalid_google_token")

    def test_invalid_signature_fails_closed(self):
        # A rejected signature (Google's endpoint answers 4xx / transport error)
        # must never grant a session.
        harness = make_harness(transport=FakeTransport(error=ValueError("bad signature")))
        response = harness.google_login(HERO_TOKEN)
        self.assertEqual(response.status, 401)
        self.assertEqual(response.payload["error"]["code"], "google_verification_failed")

    def test_malformed_credential_never_reaches_the_network(self):
        transport = FakeTransport()
        harness = make_harness(transport=transport)
        response = harness.google_login("not-a-jwt")
        self.assertEqual(response.status, 401)
        self.assertEqual(response.payload["error"]["code"], "invalid_google_token")
        self.assertEqual(transport.calls, [])

    def test_nonce_mismatch_is_rejected(self):
        harness = make_harness(transport=FakeTransport(claims(nonce="server-nonce")))
        response = harness.request(
            "POST",
            "/api/v1/auth/google",
            {"credential": HERO_TOKEN, "nonce": "different-nonce"},
        )
        self.assertEqual(response.status, 401)
        self.assertEqual(response.payload["error"]["code"], "google_nonce_mismatch")

    def test_matching_nonce_is_accepted(self):
        harness = make_harness(transport=FakeTransport(claims(nonce="server-nonce")))
        response = harness.request(
            "POST",
            "/api/v1/auth/google",
            {"credential": HERO_TOKEN, "nonce": "server-nonce"},
        )
        self.assertEqual(response.status, 201)

    def test_unconfigured_google_fails_closed(self):
        harness = make_harness(client_id="")
        response = harness.google_login(HERO_TOKEN)
        self.assertEqual(response.status, 503)
        self.assertEqual(response.payload["error"]["code"], "google_not_configured")


class GoogleAccountLinkingTests(unittest.TestCase):
    def test_existing_password_account_is_not_auto_linked(self):
        harness = make_harness()
        harness.register("gmail.user@example.com", "longpassword1")
        harness.cookies.clear()
        response = harness.google_login(HERO_TOKEN)
        self.assertEqual(response.status, 409)
        self.assertEqual(response.payload["error"]["code"], "account_link_required")
        self.assertIsNone(harness.db.find_oauth_identity("google", "google-subject-1"))

    def test_explicit_link_then_google_login_uses_the_linked_account(self):
        harness = make_harness()
        registered = harness.register("gmail.user@example.com", "longpassword1")
        user_id = registered.payload["data"]["user"]["id"]

        linked = harness.request(
            "POST", "/api/v1/auth/google/link", {"credential": HERO_TOKEN}
        )
        self.assertEqual(linked.status, 200)
        self.assertTrue(linked.payload["data"]["linked"])

        harness.logout()
        login = harness.google_login(HERO_TOKEN)
        self.assertEqual(login.status, 200)
        self.assertEqual(login.payload["data"]["user"]["id"], user_id)

    def test_linking_a_different_email_is_refused(self):
        harness = make_harness()
        harness.register("owner@example.com", "longpassword1")
        response = harness.request(
            "POST", "/api/v1/auth/google/link", {"credential": HERO_TOKEN}
        )
        self.assertEqual(response.status, 403)
        self.assertEqual(response.payload["error"]["code"], "google_email_mismatch")

    def test_identity_cannot_be_linked_to_two_users(self):
        harness = make_harness()
        harness.google_login(HERO_TOKEN)  # creates google-subject-1
        harness.logout()
        harness.register("other@example.com", "longpassword1")
        response = harness.request(
            "POST", "/api/v1/auth/google/link", {"credential": HERO_TOKEN}
        )
        self.assertIn(response.status, {403, 409})
        self.assertIn(
            response.payload["error"]["code"],
            {"google_email_mismatch", "google_identity_taken"},
        )

    def test_google_link_requires_csrf(self):
        harness = make_harness()
        harness.register("gmail.user@example.com", "longpassword1")
        response = harness.request(
            "POST",
            "/api/v1/auth/google/link",
            {"credential": HERO_TOKEN},
            csrf=False,
            headers={"cookie": harness.cookie_header()},
        )
        self.assertEqual(response.status, 403)
        self.assertEqual(response.payload["error"]["code"], "csrf_failed")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
