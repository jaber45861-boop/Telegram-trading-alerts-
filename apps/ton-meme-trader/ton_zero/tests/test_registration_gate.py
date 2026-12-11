"""Public registration is closed in production; the gate and its contract.

Production must refuse every public signup by default, without revealing
whether an address already exists, and must refuse to start at all if someone
tries to force it open.
"""

from __future__ import annotations

import unittest
from unittest import mock

from ton_zero import config
from ton_zero.api import server as api_server
from ton_zero.api.passwords import hash_password
from ton_zero.tests.auth_harness import AuthHarness
from ton_zero.tests.helpers import make_settings, temp_db_path

PRODUCTION_ORIGIN = "https://market-tasks.com"


def production_settings(**overrides):
    return make_settings(
        temp_db_path(), TON_ZERO_ENV="production", TON_ZERO_ALLOWED_ORIGINS=PRODUCTION_ORIGIN,
        **overrides,
    )


def development_settings(**overrides):
    return make_settings(temp_db_path(), **overrides)


class ProductionGateTests(unittest.TestCase):
    def setUp(self):
        self.harness = AuthHarness(settings=production_settings())

    def test_registration_is_closed_by_default_in_production(self):
        self.assertFalse(self.harness.settings.signup_allowed)
        response = self.harness.register("stranger@example.com", "longpassword1")
        self.assertEqual(response.status, 403)
        self.assertEqual(response.payload["error"]["code"], "registration_closed")
        self.assertIsNone(self.harness.db.find_user_by_email("stranger@example.com"))

    def test_blocked_attempt_is_audited(self):
        self.harness.register("stranger@example.com", "longpassword1")
        actions = [row["action"] for row in self.harness.db.list_audit(None, 20)]
        self.assertIn("registration_blocked", actions)

    def test_closed_gate_does_not_reveal_existing_accounts(self):
        """A registered address must look exactly like an unknown one: 403."""
        self.harness.db.create_user(
            user_id="usr_existing",
            email="taken@example.com",
            email_normalized="taken@example.com",
            password_hash=hash_password("longpassword1"),
            now=1_700_000_000,
        )
        response = self.harness.register("Taken@Example.com", "longpassword1")
        self.assertEqual(response.status, 403)
        self.assertEqual(response.payload["error"]["code"], "registration_closed")

    def test_body_is_not_even_parsed_when_closed(self):
        response = self.harness.request("POST", "/api/v1/auth/register", {"nonsense": True})
        self.assertEqual(response.status, 403)
        self.assertEqual(response.payload["error"]["code"], "registration_closed")

    def test_login_still_works_while_registration_is_closed(self):
        self.harness.db.create_user(
            user_id="usr_owner",
            email="owner@example.com",
            email_normalized="owner@example.com",
            password_hash=hash_password("longpassword1"),
            now=1_700_000_000,
        )
        self.harness.db.ensure_account("usr_owner", "1000", 1_700_000_000)
        response = self.harness.login("owner@example.com", "longpassword1")
        self.assertEqual(response.status, 200)


class SignupSwitchTests(unittest.TestCase):
    def test_explicit_closed_blocks_development_too(self):
        harness = AuthHarness(settings=development_settings(TON_ZERO_SIGNUP="closed"))
        self.assertFalse(harness.settings.signup_allowed)
        self.assertEqual(harness.register("someone@example.com").status, 403)

    def test_development_default_stays_open(self):
        harness = AuthHarness(settings=development_settings())
        self.assertTrue(harness.settings.signup_allowed)
        self.assertEqual(harness.register("someone@example.com").status, 201)

    def test_open_in_production_is_a_configuration_problem(self):
        settings = config.Settings.from_env({
            "TON_ZERO_ENV": "production",
            "TON_ZERO_SESSION_SECRET": "x" * 32,
            "TON_ZERO_ALLOWED_ORIGINS": PRODUCTION_ORIGIN,
            "TON_ZERO_SIGNUP": "open",
        })
        self.assertFalse(settings.signup_allowed)
        message = "\n".join(settings.problems())
        self.assertIn("TON_ZERO_SIGNUP=open is not allowed in production", message)

    def test_open_in_production_stops_the_entry_point(self):
        env = {
            "TON_ZERO_ENV": "production",
            "TON_ZERO_SESSION_SECRET": "x" * 32,
            "TON_ZERO_ALLOWED_ORIGINS": PRODUCTION_ORIGIN,
            "TON_ZERO_SIGNUP": "open",
        }
        with mock.patch.dict("os.environ", env, clear=True):
            with mock.patch.object(api_server, "build_api") as build_api:
                self.assertEqual(api_server.main(), 2)
                build_api.assert_not_called()

    def test_unknown_signup_value_is_reported(self):
        settings = config.Settings.from_env({
            "TON_ZERO_ENV": "development",
            "TON_ZERO_SESSION_SECRET": "x" * 32,
            "TON_ZERO_SIGNUP": "opne",
        })
        self.assertIn("TON_ZERO_SIGNUP must be 'closed' or 'open'", "\n".join(settings.problems()))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
