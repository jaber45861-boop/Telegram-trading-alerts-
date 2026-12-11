"""Email/password registration: validation, duplicates, storage and cookies."""

from __future__ import annotations

import json
import time
import unittest

from ton_zero.api.passwords import hash_password, validate_email, validate_password
from ton_zero.tests.auth_harness import AuthHarness
from ton_zero.tests.helpers import make_settings, temp_db_path


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.harness = AuthHarness()

    def test_successful_registration_creates_user_session_and_paper_account(self):
        response = self.harness.register("New.User@Example.com", "longpassword1")
        self.assertEqual(response.status, 201)
        data = response.payload["data"]
        self.assertTrue(data["user"]["id"].startswith("usr_"))
        self.assertEqual(data["user"]["email"], "New.User@Example.com")
        self.assertTrue(data["csrf_token"])

        row = self.harness.db.get_user(data["user"]["id"])
        self.assertEqual(row["email_normalized"], "new.user@example.com")
        self.assertTrue(str(row["password_hash"]).startswith("scrypt$"))
        account = self.harness.db.get_account(data["user"]["id"])
        self.assertEqual(account["cash"], "1000")

        cookies = response.headers["Set-Cookie"]
        self.assertTrue(any("tz_session=" in item and "HttpOnly" in item for item in cookies))
        self.assertTrue(any(item.startswith("tz_csrf=") for item in cookies))

    def test_registering_another_account_retires_the_previous_session(self):
        first = self.harness.register("first@example.com", "longpassword1")
        self.assertEqual(first.status, 201)
        previous = self.harness.cookies["tz_session"]

        second = self.harness.register("second@example.com", "longpassword1")
        self.assertEqual(second.status, 201)
        self.assertNotEqual(self.harness.cookies["tz_session"], previous)

        stale = self.harness.request(
            "GET",
            "/api/v1/auth/me",
            headers={"cookie": f"tz_session={previous}"},
            send_cookies=False,
        )
        self.assertEqual(stale.status, 401)
        current = self.harness.me()
        self.assertEqual(current.status, 200)
        self.assertEqual(current.payload["data"]["user"]["email"], "second@example.com")

    def test_session_cookie_attributes(self):
        response = self.harness.register("attrs@example.com", "longpassword1")
        headers = response.headers["Set-Cookie"]
        session = next(item for item in headers if item.startswith("tz_session="))
        csrf = next(item for item in headers if item.startswith("tz_csrf="))

        for attribute in ("Path=/", "SameSite=Lax", "HttpOnly", "Max-Age="):
            self.assertIn(attribute, session)
        # Secure is development-only off; production forces it (see below).
        self.assertNotIn("Secure", session)
        self.assertNotIn("HttpOnly", csrf, "the CSRF cookie must stay readable")

    def test_session_cookie_is_secure_in_production(self):
        # Public registration is closed in production (see
        # test_registration_gate.py), so the account is created the way the
        # operator creates it: directly in the database, then a normal login.
        harness = AuthHarness(settings=make_settings(
            temp_db_path(),
            TON_ZERO_ENV="production",
            TON_ZERO_SESSION_SECRET="production-secret-" + "0" * 32,
            TON_ZERO_ALLOWED_ORIGINS="https://market-tasks.com",
        ))
        user_id = "usr_prod_cookie"
        harness.db.create_user(
            user_id=user_id,
            email="prod@example.com",
            email_normalized="prod@example.com",
            password_hash=hash_password("longpassword1"),
            now=int(time.time()),
        )
        harness.db.ensure_account(user_id, str(harness.settings.paper_start_balance), int(time.time()))

        # the public route stays closed even for this address
        blocked = harness.register("prod2@example.com", "longpassword1")
        self.assertEqual(blocked.status, 403)

        response = harness.login("prod@example.com", "longpassword1")
        self.assertEqual(response.status, 200)
        for header in response.headers["Set-Cookie"]:
            self.assertIn("Secure", header)

    def test_new_session_works_for_authenticated_endpoints(self):
        self.harness.register()
        response = self.harness.me()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.payload["data"]["user"]["email"], "user@example.com")
        self.assertEqual(response.payload["data"]["auth"]["telegram"], "removed")

    def test_duplicate_email_is_rejected_case_insensitively(self):
        self.harness.register("dup@example.com", "longpassword1")
        response = self.harness.register("DUP@example.com", "otherpassword1")
        self.assertEqual(response.status, 409)
        self.assertEqual(response.payload["error"]["code"], "email_taken")

    def test_invalid_email_is_rejected(self):
        for email in ("", "no-at-sign", "a@b", "a..b@example.com", "x@-bad.com"):
            with self.subTest(email=email):
                response = self.harness.register(email, "longpassword1")
                self.assertEqual(response.status, 400)
                self.assertEqual(response.payload["error"]["code"], "invalid_email")

    def test_weak_passwords_are_rejected(self):
        cases = {
            "short1": "short_password",
            "nodigit": "onlylettershere",
        }
        for _label, password in cases.items():
            with self.subTest(password=password):
                response = self.harness.register(f"{_label}@example.com", password)
                self.assertEqual(response.status, 400)
                self.assertEqual(response.payload["error"]["code"], "weak_password")

    def test_overlong_password_is_rejected(self):
        response = self.harness.register("long@example.com", "a1" * 150)
        self.assertEqual(response.status, 400)
        self.assertEqual(response.payload["error"]["code"], "weak_password")

    def test_non_string_password_is_rejected(self):
        response = self.harness.request(
            "POST", "/api/v1/auth/register", {"email": "x@example.com", "password": 12345678901}
        )
        self.assertEqual(response.status, 400)
        self.assertEqual(response.payload["error"]["code"], "invalid_password")

    def test_unknown_fields_are_rejected(self):
        response = self.harness.request(
            "POST",
            "/api/v1/auth/register",
            {"email": "x@example.com", "password": "longpassword1", "user_id": "tg:1"},
        )
        self.assertEqual(response.status, 400)
        self.assertEqual(response.payload["error"]["code"], "unknown_field")

    def test_response_never_contains_hash_or_salt(self):
        response = self.harness.register()
        blob = json.dumps(response.payload)
        self.assertNotIn("password_hash", blob)
        self.assertNotIn("scrypt$", blob)
        self.assertNotIn("salt", blob)

    def test_user_ids_are_unpredictable(self):
        first = AuthHarness().register("one@example.com", "longpassword1").payload["data"]["user"]["id"]
        second = AuthHarness().register("two@example.com", "longpassword1").payload["data"]["user"]["id"]
        self.assertNotEqual(first, second)
        self.assertGreaterEqual(len(first), 20)

    def test_email_and_password_validators(self):
        self.assertIsNone(validate_email("a.b+c@example.co.uk"))
        self.assertIsNotNone(validate_email("nope"))
        self.assertEqual(validate_password("longpassword1"), [])
        self.assertTrue(validate_password("short"))
        self.assertTrue(validate_password("nodigitshere"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
