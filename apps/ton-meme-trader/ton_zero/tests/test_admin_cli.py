"""Operator CLI: create the first account, reset a password, never leak it.

The password is read through ``getpass`` in real use; these tests inject the
prompt functions so the flow is exercised end to end without a TTY, and then
assert that the password never appears in stdout, stderr, the audit table or
the database in clear text.
"""

from __future__ import annotations

import io
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ton_zero import admin
from ton_zero.api.auth import Identity, SessionManager
from ton_zero.api.passwords import hash_password, verify_password
from ton_zero.storage import Database

PASSWORD = "longpassword1"
NEW_PASSWORD = "evenlongerpassword2"
EMAIL = "owner@example.com"
ORIGIN = "https://market-tasks.com"
NOW = 1_700_000_000


def cli_env(db_path: Path, **overrides: str) -> dict[str, str]:
    values = {
        "TON_ZERO_ENV": "production",
        "TON_ZERO_ALLOWED_ORIGINS": ORIGIN,
        "TON_ZERO_DB": str(db_path),
    }
    values.update(overrides)
    return values


class AdminCliTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="ton-zero-admin-"))
        self.db_path = self.dir / "ton_zero.sqlite3"

    def run_cli(
        self,
        args: list[str],
        *,
        email: str = EMAIL,
        passwords: tuple[str, ...] = (PASSWORD, PASSWORD),
        env_extra: dict[str, str] | None = None,
        env: dict[str, str] | None = None,
    ) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        supplied = iter(passwords)
        values = env if env is not None else cli_env(self.db_path, **(env_extra or {}))
        with mock.patch.dict(os.environ, values, clear=True):
            code = admin.main(
                args,
                prompt=lambda _label: email,
                read_password=lambda _label: next(supplied),
                out=out,
                err=err,
            )
        return code, out.getvalue(), err.getvalue()

    def database(self, path: Path | None = None) -> Database:
        database = Database(path or self.db_path)
        database.migrate()
        return database

    # ------------------------------------------------------------- create-user

    def test_create_user_writes_to_the_configured_database_only(self):
        code, out, err = self.run_cli(["create-user"])
        self.assertEqual(code, 0, err)
        self.assertIn("تم إنشاء الحساب", out)
        self.assertIn(str(self.db_path), out)

        database = self.database()
        row = database.find_user_by_email(EMAIL)
        self.assertIsNotNone(row)
        self.assertTrue(str(row["password_hash"]).startswith("scrypt$"))
        self.assertTrue(verify_password(PASSWORD, row["password_hash"]))
        self.assertEqual(database.get_account(row["user_id"])["cash"], "1000")

    def test_create_user_uses_the_other_database_when_env_points_elsewhere(self):
        first, second = self.dir / "one.sqlite3", self.dir / "two.sqlite3"
        code, _, err = self.run_cli(
            ["create-user"], env_extra={"TON_ZERO_DB": str(second)}
        )
        self.assertEqual(code, 0, err)
        self.assertFalse(first.exists())
        self.assertIsNotNone(self.database(second).find_user_by_email(EMAIL))
        self.assertIsNone(self.database(second).find_user_by_email("nobody@example.com"))

    def test_duplicate_email_is_refused_without_creating_a_second_user(self):
        self.assertEqual(self.run_cli(["create-user"])[0], 0)
        code, out, err = self.run_cli(["create-user"], email="OWNER@Example.com")
        self.assertEqual(code, 1)
        self.assertIn("مسجّل مسبقاً", err)
        self.assertNotIn("تم إنشاء الحساب", out)
        rows = sqlite3.connect(str(self.db_path)).execute("SELECT COUNT(*) FROM users").fetchone()[0]
        self.assertEqual(rows, 1)

    def test_mismatched_confirmation_creates_nothing(self):
        code, out, err = self.run_cli(
            ["create-user"], passwords=("longpassword1", "longpassword2")
        )
        self.assertEqual(code, 1)
        self.assertIn("غير متطابقتين", err)
        self.assertNotIn("تم إنشاء الحساب", out)
        database = self.database()
        self.assertIsNone(database.find_user_by_email(EMAIL))

    def test_weak_password_is_rejected(self):
        code, _, err = self.run_cli(["create-user"], passwords=("short1", "short1"))
        self.assertEqual(code, 1)
        self.assertIn("كلمة مرور مرفوضة", err)
        self.assertIsNone(self.database().find_user_by_email(EMAIL))

    def test_invalid_email_is_rejected(self):
        code, _, err = self.run_cli(["create-user"], email="not-an-email")
        self.assertEqual(code, 1)
        self.assertIn("بريد غير صالح", err)

    def test_create_user_works_without_a_session_secret(self):
        """The CLI writes users, not sessions, so the secret is not required."""
        env = cli_env(self.db_path)
        self.assertNotIn("TON_ZERO_SESSION_SECRET", env)
        code, _, err = self.run_cli(["create-user"], env=env)
        self.assertEqual(code, 0, err)
        self.assertIsNotNone(self.database().find_user_by_email(EMAIL))

    def test_missing_environment_blocks_the_cli(self):
        code, out, err = self.run_cli(["create-user"], env={"TON_ZERO_DB": str(self.db_path)})
        self.assertEqual(code, 2)
        self.assertIn("configuration problem", err)
        self.assertEqual(out, "")
        self.assertFalse(self.db_path.exists())

    def test_open_signup_in_production_blocks_the_cli(self):
        code, _, err = self.run_cli(
            ["create-user"], env_extra={"TON_ZERO_SIGNUP": "open"}
        )
        self.assertEqual(code, 2)
        self.assertIn("not allowed in production", err)

    # ------------------------------------------------------------ set-password

    def test_set_password_rotates_the_hash_and_revokes_sessions(self):
        self.assertEqual(self.run_cli(["create-user"])[0], 0)
        database = self.database()
        row = database.find_user_by_email(EMAIL)
        user_id = str(row["user_id"])
        manager = SessionManager(database, secret="x" * 32, clock=lambda: NOW)
        session = manager.mint(Identity(user_id=user_id, source="password", email=EMAIL))

        code, out, err = self.run_cli(
            ["set-password"], passwords=(NEW_PASSWORD, NEW_PASSWORD)
        )
        self.assertEqual(code, 0, err)
        self.assertIn("تم تحديث كلمة المرور", out)

        updated = database.get_user(user_id)
        self.assertTrue(verify_password(NEW_PASSWORD, updated["password_hash"]))
        self.assertFalse(verify_password(PASSWORD, updated["password_hash"]))
        stored = database.find_session(manager.token_hash(session.token))
        self.assertIsNotNone(stored["revoked_at"])
        self.assertIn("جلسات أُبطلت: 1", out)

    def test_set_password_refuses_unknown_email(self):
        code, _, err = self.run_cli(["set-password"], email="nobody@example.com")
        self.assertEqual(code, 1)
        self.assertIn("لا يوجد حساب", err)

    # ---------------------------------------------------------------- tty guard

    def test_missing_terminal_fails_closed_before_reading_anything(self):
        """No TTY: exit 2, no prompt, no stdin read, no database writes."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, cli_env(self.db_path), clear=True):
            with mock.patch.object(admin, "_terminal_available", return_value=False):
                code = admin.main(
                    ["create-user"],
                    prompt=lambda _label: self.fail("email must not be prompted"),
                    out=out,
                    err=err,
                )
        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("طرفية تفاعلية", err.getvalue())
        self.assertFalse(self.db_path.exists())

    def test_set_password_also_refuses_without_a_terminal(self):
        with mock.patch.dict(os.environ, cli_env(self.db_path), clear=True):
            with mock.patch.object(admin, "_terminal_available", return_value=False):
                code = admin.main(["set-password"], err=io.StringIO())
        self.assertEqual(code, 2)

    def test_injected_reader_is_used_when_no_terminal_exists(self):
        """Tests inject the reader; that path is explicit and bypasses getpass."""
        with mock.patch.object(admin, "_terminal_available", return_value=False):
            code, out, _ = self.run_cli(["create-user"])
        self.assertEqual(code, 0)
        self.assertIn("تم إنشاء الحساب", out)

    # ------------------------------------------------------------- no leakage

    def test_password_never_appears_in_output_or_audit_log(self):
        code, out, err = self.run_cli(["create-user"])
        self.assertEqual(code, 0, err)
        for channel in (out, err):
            self.assertNotIn(PASSWORD, channel)
        database = self.database()
        self.assertNotIn(
            PASSWORD,
            str([row["detail"] for row in database.list_audit(None, 20)]),
        )
        row = database.find_user_by_email(EMAIL)
        self.assertNotIn(PASSWORD, str(row["password_hash"]))

    def test_password_is_not_accepted_as_an_argument(self):
        with self.assertRaises(SystemExit):
            admin.parse_args(["create-user", "--password", PASSWORD])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
