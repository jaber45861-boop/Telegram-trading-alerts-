"""Session token, cookie and CSRF primitives (no Telegram anywhere)."""

from __future__ import annotations

import secrets
import unittest

from ton_zero.api.auth import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    Identity,
    SessionManager,
    bearer_token,
    cookie_token,
    parse_cookies,
    request_token,
)
from ton_zero.errors import AuthError
from ton_zero.storage import REVOKED_SESSION_RETENTION_SECONDS, Database

from .helpers import temp_db_path

#: Random per test run, stable while the run reopens the same database.
SESSION_SECRET = "session-secret-" + secrets.token_hex(16)
NOW = 1_700_000_000


class CookieParsingTests(unittest.TestCase):
    def test_parses_multiple_cookies(self):
        cookies = parse_cookies(f"{SESSION_COOKIE}=abc; {CSRF_COOKIE}=xyz")
        self.assertEqual(cookies[SESSION_COOKIE], "abc")
        self.assertEqual(cookies[CSRF_COOKIE], "xyz")

    def test_missing_or_malformed_header_is_empty(self):
        for value in (None, "", "not-a-cookie"):
            self.assertEqual(parse_cookies(value), {})

    def test_bearer_header_is_case_insensitive(self):
        self.assertEqual(bearer_token({"Authorization": "Bearer abc"}), "abc")
        self.assertEqual(bearer_token({"authorization": "bearer xyz"}), "xyz")
        for headers in ({}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer "}):
            self.assertEqual(bearer_token(headers), "")

    def test_bearer_wins_over_cookie(self):
        headers = {
            "authorization": "Bearer bearer-token",
            "cookie": f"{SESSION_COOKIE}=cookie-token",
        }
        self.assertEqual(request_token(headers), "bearer-token")
        self.assertEqual(cookie_token(headers), "cookie-token")


class SessionManagerTests(unittest.TestCase):
    def setUp(self):
        self.clock = [NOW]
        self.db = Database(temp_db_path())
        self.db.migrate()
        self.manager = SessionManager(
            self.db, secret=SESSION_SECRET, ttl_seconds=600, clock=lambda: self.clock[0]
        )
        self.session = self.manager.mint(
            Identity(user_id="usr_test", source="password", email="a@example.com")
        )

    def test_minted_session_verifies(self):
        verified = self.manager.verify(self.session.token)
        self.assertEqual(verified.user_id, "usr_test")
        self.assertEqual(verified.source, "password")
        self.assertEqual(verified.expires_at, NOW + 600)

    def test_missing_secret_cannot_hash_tokens(self):
        """No unkeyed SHA-256 fallback: startup requires a secret."""
        manager = SessionManager(self.db, secret="", clock=lambda: self.clock[0])
        with self.assertRaises(RuntimeError):
            manager.token_hash("token")

    def test_token_is_not_stored_in_plaintext(self):
        row = self.db.find_session(self.manager.token_hash(self.session.token))
        self.assertIsNotNone(row)
        blob = " ".join(str(value) for value in tuple(row))
        self.assertNotIn(self.session.token, blob)
        self.assertEqual(row["token_hash"], self.manager.token_hash(self.session.token))

    def test_unknown_token_is_rejected(self):
        with self.assertRaises(AuthError) as caught:
            self.manager.verify("nope")
        self.assertEqual(caught.exception.code, "invalid_session")

    def test_empty_token_reports_missing_session(self):
        with self.assertRaises(AuthError) as caught:
            self.manager.verify("")
        self.assertEqual(caught.exception.code, "missing_session")

    def test_expired_session_is_rejected(self):
        self.clock[0] = NOW + 601
        with self.assertRaises(AuthError) as caught:
            self.manager.verify(self.session.token)
        self.assertEqual(caught.exception.code, "session_expired")

    def test_revoked_session_is_rejected(self):
        self.manager.revoke(self.session)
        with self.assertRaises(AuthError) as caught:
            self.manager.verify(self.session.token)
        self.assertEqual(caught.exception.code, "session_revoked")

    def test_rotation_invalidates_the_previous_token(self):
        rotated = self.manager.rotate(self.session)
        self.assertNotEqual(rotated.token, self.session.token)
        self.assertEqual(self.manager.verify(rotated.token).user_id, "usr_test")
        with self.assertRaises(AuthError) as caught:
            self.manager.verify(self.session.token)
        self.assertEqual(caught.exception.code, "session_revoked")

    def test_csrf_token_is_bound_to_the_session(self):
        self.assertTrue(self.manager.csrf_matches(self.session, self.session.csrf_token))
        self.assertFalse(self.manager.csrf_matches(self.session, "forged"))
        self.assertFalse(self.manager.csrf_matches(self.session, ""))

    def test_purge_removes_expired_sessions(self):
        self.clock[0] = NOW + 601
        self.assertGreaterEqual(self.manager.purge_expired(), 1)
        with self.assertRaises(AuthError):
            self.manager.verify(self.session.token)

    def test_two_minted_sessions_are_independent(self):
        second = self.manager.mint(Identity(user_id="usr_other", source="google"))
        self.manager.revoke(second)
        self.assertEqual(self.manager.verify(self.session.token).user_id, "usr_test")


class SessionCleanupTests(unittest.TestCase):
    """Safe, repeatable removal of sessions that can never authenticate again."""

    def setUp(self):
        self.clock = [NOW]
        self.db = Database(temp_db_path())
        self.db.migrate()
        self.manager = SessionManager(
            self.db, secret=SESSION_SECRET, ttl_seconds=600, clock=lambda: self.clock[0]
        )

    def test_expired_session_is_deleted(self):
        session = self.manager.mint(Identity(user_id="usr_a", source="password"))
        self.clock[0] = NOW + 601

        self.assertEqual(self.db.purge_stale_sessions(self.clock[0]), 1)
        self.assertIsNone(self.db.find_session(self.manager.token_hash(session.token)))
        with self.assertRaises(AuthError) as caught:
            self.manager.verify(session.token)
        self.assertEqual(caught.exception.code, "invalid_session")

    def test_revoked_session_is_kept_within_retention(self):
        session = self.manager.mint(Identity(user_id="usr_a", source="password"))
        self.manager.revoke(session)
        self.clock[0] = NOW + 60

        self.db.purge_stale_sessions(self.clock[0])
        self.assertIsNotNone(self.db.find_session(self.manager.token_hash(session.token)))
        with self.assertRaises(AuthError) as caught:
            self.manager.verify(session.token)
        self.assertEqual(caught.exception.code, "session_revoked")

    def test_revoked_session_is_deleted_after_retention(self):
        session = self.manager.mint(Identity(user_id="usr_a", source="password"))
        self.manager.revoke(session)
        self.clock[0] = NOW + REVOKED_SESSION_RETENTION_SECONDS

        self.assertEqual(self.db.purge_stale_sessions(self.clock[0]), 1)
        self.assertIsNone(self.db.find_session(self.manager.token_hash(session.token)))

    def test_valid_session_survives_cleanup(self):
        session = self.manager.mint(Identity(user_id="usr_a", source="password"))

        self.assertEqual(self.db.purge_stale_sessions(self.clock[0]), 0)
        self.assertIsNotNone(self.db.find_session(self.manager.token_hash(session.token)))
        self.assertEqual(self.manager.verify(session.token).user_id, "usr_a")

    def test_cleanup_never_deletes_another_users_valid_session(self):
        long_lived = SessionManager(
            self.db, secret=SESSION_SECRET, ttl_seconds=30 * 24 * 60 * 60,
            clock=lambda: self.clock[0],
        )
        revoked = long_lived.mint(Identity(user_id="usr_a", source="password"))
        kept = long_lived.mint(Identity(user_id="usr_b", source="google"))
        long_lived.revoke(revoked)
        self.clock[0] = NOW + REVOKED_SESSION_RETENTION_SECONDS + 1

        self.db.purge_stale_sessions(self.clock[0])
        self.assertIsNone(self.db.find_session(long_lived.token_hash(revoked.token)))
        self.assertIsNotNone(self.db.find_session(long_lived.token_hash(kept.token)))
        self.assertEqual(long_lived.verify(kept.token).user_id, "usr_b")

    def test_cleanup_is_idempotent(self):
        session = self.manager.mint(Identity(user_id="usr_a", source="password"))
        self.clock[0] = NOW + 601
        self.assertEqual(self.db.purge_stale_sessions(self.clock[0]), 1)
        self.assertEqual(self.db.purge_stale_sessions(self.clock[0]), 0)
        self.assertIsNone(self.db.find_session(self.manager.token_hash(session.token)))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
