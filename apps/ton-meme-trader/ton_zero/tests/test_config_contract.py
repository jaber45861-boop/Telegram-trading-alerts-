"""Startup contract for ``TON_ZERO_ENV`` and ``TON_ZERO_SESSION_SECRET``.

The docs promise that a missing or misspelt environment variable stops the
service with exit code 2 instead of silently running in development mode.
These tests keep that promise honest, at the settings layer and at all three
process entry points.
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from ton_zero import config
from ton_zero.agent import __main__ as agent_main
from ton_zero.api import server as api_server
from ton_zero.api import strategy_server
from ton_zero.api.server import TonZeroApi

from .helpers import TEST_SESSION_SECRET, make_settings, temp_db_path

SECRET = TEST_SESSION_SECRET


def issues_for(**env: str) -> list[str]:
    return config.Settings.from_env(env).problems()


def env_issues(issues: list[str]) -> list[str]:
    return [issue for issue in issues if "TON_ZERO_ENV" in issue or "SESSION_SECRET" in issue]


class EnvironmentTests(unittest.TestCase):
    def test_missing_env_is_a_configuration_problem(self):
        settings = config.Settings.from_env({"TON_ZERO_SESSION_SECRET": SECRET})
        self.assertEqual(settings.env, "")
        self.assertIn("TON_ZERO_ENV is required", "\n".join(settings.problems()))

    def test_unknown_env_is_reported_and_never_becomes_development(self):
        settings = config.Settings.from_env(
            {"TON_ZERO_ENV": "pruduction", "TON_ZERO_SESSION_SECRET": SECRET}
        )
        self.assertEqual(settings.env, "pruduction")
        self.assertFalse(settings.is_production)
        message = "\n".join(settings.problems())
        self.assertIn("TON_ZERO_ENV must be one of", message)
        self.assertIn("'pruduction'", message)

    def test_only_the_three_environments_are_accepted(self):
        for value in ("development", "test", "production"):
            issues = env_issues(issues_for(TON_ZERO_ENV=value, TON_ZERO_SESSION_SECRET=SECRET))
            self.assertEqual(issues, [], value)
        # ``prod`` used to be an alias for production; it is now rejected like
        # any other unknown value. Case and surrounding spaces are normalised.
        for value in ("prod", "staging", "productionnn", "dev", ""):
            issues = env_issues(issues_for(TON_ZERO_ENV=value, TON_ZERO_SESSION_SECRET=SECRET))
            self.assertTrue(issues, value)

    def test_values_are_case_insensitive_but_trimmed(self):
        settings = config.Settings.from_env(
            {"TON_ZERO_ENV": "  Production  ", "TON_ZERO_SESSION_SECRET": SECRET}
        )
        self.assertEqual(settings.env, "production")
        self.assertTrue(settings.is_production)
        self.assertEqual(env_issues(settings.problems()), [])


class SessionSecretTests(unittest.TestCase):
    def test_secret_is_required_in_every_environment(self):
        for value in ("development", "test", "production"):
            issues = env_issues(issues_for(TON_ZERO_ENV=value))
            self.assertTrue(
                any("TON_ZERO_SESSION_SECRET is required" in issue for issue in issues), value
            )

    def test_whitespace_only_secret_counts_as_missing(self):
        issues = env_issues(issues_for(TON_ZERO_ENV="development", TON_ZERO_SESSION_SECRET="   "))
        self.assertTrue(any("is required" in issue for issue in issues), issues)

    def test_secret_shorter_than_32_bytes_is_rejected(self):
        issues = env_issues(issues_for(TON_ZERO_ENV="development", TON_ZERO_SESSION_SECRET="x" * 31))
        self.assertTrue(any("at least 32 bytes" in issue for issue in issues), issues)

    def test_secret_of_exactly_32_bytes_is_accepted(self):
        issues = env_issues(issues_for(TON_ZERO_ENV="development", TON_ZERO_SESSION_SECRET="x" * 32))
        self.assertEqual(issues, [])


class SecureCookieTests(unittest.TestCase):
    def test_production_cannot_disable_secure_cookies(self):
        settings = make_settings(
            temp_db_path(),
            TON_ZERO_ENV="production",
            TON_ZERO_COOKIE_SECURE="0",
        )
        self.assertTrue(settings.secure_cookies)
        header = TonZeroApi(settings)._cookie("tz_session", "tok", max_age=60, http_only=True)
        self.assertIn("; Secure", header)
        self.assertIn("HttpOnly", header)

    def test_development_defaults_to_non_secure_cookie(self):
        settings = make_settings(temp_db_path(), TON_ZERO_COOKIE_SECURE="0")
        self.assertFalse(settings.secure_cookies)
        header = TonZeroApi(settings)._cookie("tz_session", "tok", max_age=60, http_only=True)
        self.assertNotIn("Secure", header)


class EntryPointTests(unittest.TestCase):
    """All three processes must refuse to start with exit code 2."""

    def test_missing_env_stops_every_entry_point(self):
        with mock.patch.dict(os.environ, {"TON_ZERO_SESSION_SECRET": SECRET}, clear=True):
            with mock.patch.object(api_server, "build_api") as build_api:
                self.assertEqual(api_server.main(), 2)
                build_api.assert_not_called()
            with mock.patch.object(strategy_server, "build_strategy_api") as build_strategy:
                self.assertEqual(strategy_server.main(), 2)
                build_strategy.assert_not_called()
            self.assertEqual(agent_main.main(["--dry-run"]), 2)

    def test_missing_secret_stops_every_entry_point(self):
        with mock.patch.dict(os.environ, {"TON_ZERO_ENV": "development"}, clear=True):
            with mock.patch.object(api_server, "build_api") as build_api:
                self.assertEqual(api_server.main(), 2)
                build_api.assert_not_called()
            with mock.patch.object(strategy_server, "build_strategy_api") as build_strategy:
                self.assertEqual(strategy_server.main(), 2)
                build_strategy.assert_not_called()
            self.assertEqual(agent_main.main(["--dry-run"]), 2)

    def test_invalid_env_stops_every_entry_point(self):
        env = {"TON_ZERO_ENV": "pruduction", "TON_ZERO_SESSION_SECRET": SECRET}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(api_server.main(), 2)
            self.assertEqual(strategy_server.main(), 2)
            self.assertEqual(agent_main.main(["--dry-run"]), 2)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
