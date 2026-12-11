"""Operator CLI for TON ZERO: create the first account and reset passwords.

Public registration is closed in production, so the first account is created
here, on the server, by the operator. Passwords are read only through
:func:`getpass.getpass`: they are never accepted as arguments (so they cannot
end up in shell history or ``ps``), never printed, and never written to logs or
to the audit table. Only the salted hash reaches ``TON_ZERO_DB``.

Usage::

    python3 -m ton_zero.admin create-user
    python3 -m ton_zero.admin set-password

Both commands read ``TON_ZERO_ENV`` and ``TON_ZERO_DB`` from the environment
and write to that database only. ``TON_ZERO_SESSION_SECRET`` is not required:
no session is created here.

A terminal is required: without one the commands exit with code 2 instead of
falling back to ``stdin``, so a password can never be piped in from a script,
a file, a CI job or the shell history.
"""

from __future__ import annotations

import argparse
import getpass
import os
import secrets
import sqlite3
import sys
import time
from typing import Callable, Sequence, TextIO

from .api.passwords import hash_password, normalize_email, validate_email, validate_password
from .config import Settings
from .storage import Database

PROMPT_EMAIL = "البريد الإلكتروني: "
PROMPT_PASSWORD = "كلمة المرور: "
PROMPT_CONFIRM = "تأكيد كلمة المرور: "

ACTOR = "admin-cli"


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python3 -m ton_zero.admin",
        description="إدارة حسابات TON ZERO إدارياً — كلمات المرور تُقرأ تفاعلياً فقط.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    create = commands.add_parser("create-user", help="إنشاء حساب جديد في TON_ZERO_DB")
    create.add_argument(
        "--email",
        default="",
        help="البريد الإلكتروني (إن حُذف يُسأل عنه تفاعلياً)؛ ليس سراً",
    )

    reset = commands.add_parser("set-password", help="تعيين كلمة مرور جديدة وإبطال الجلسات")
    reset.add_argument("--email", default="", help="بريد الحساب؛ إن حُذف يُسأل عنه تفاعلياً")

    return parser.parse_args(argv)


def _terminal_available() -> bool:
    """True when a human can type a password without it being echoed.

    ``getpass`` falls back to reading ``stdin`` when it cannot open the
    terminal, which would happily accept a password piped in from a shell
    history or a CI log. That is exactly what must not happen here, so the
    commands refuse to run instead.
    """
    if os.name == "posix":
        try:
            with open("/dev/tty", "r+"):
                return True
        except OSError:
            return False
    return bool(getattr(sys.stdin, "isatty", lambda: False)())


def _settings(err: TextIO) -> Settings | None:
    """Load settings, ignoring only the session-secret requirement.

    The CLI writes user rows, not sessions, so it must work before the secret
    is configured; every other configuration problem still blocks it.
    """
    settings = Settings.from_env()
    problems = [item for item in settings.problems() if "SESSION_SECRET" not in item]
    if problems:
        for problem in problems:
            print(f"configuration problem: {problem}", file=err)
        return None
    return settings


def _ask_email(args: argparse.Namespace, prompt: Callable[[str], str], err: TextIO) -> str:
    email = (args.email or prompt(PROMPT_EMAIL)).strip()
    problem = validate_email(email)
    if problem:
        print(f"بريد غير صالح: {problem}", file=err)
        return ""
    return email


def _read_new_password(read_password: Callable[[str], str], err: TextIO) -> str:
    """Prompt twice, enforce the shared policy, return the password.

    Returns an empty string when the input is rejected; the caller must never
    echo the value, so failures are reported without it.
    """
    password = read_password(PROMPT_PASSWORD)
    confirm = read_password(PROMPT_CONFIRM)
    if password != confirm:
        print("كلمتا المرور غير متطابقتين.", file=err)
        return ""
    issues = validate_password(password)
    if issues:
        for issue in issues:
            print(f"كلمة مرور مرفوضة: {issue}", file=err)
        return ""
    return password


def create_user(
    args: argparse.Namespace,
    settings: Settings,
    *,
    prompt: Callable[[str], str],
    read_password: Callable[[str], str],
    out: TextIO,
    err: TextIO,
) -> int:
    email_raw = _ask_email(args, prompt, err)
    if not email_raw:
        return 1
    normalized = normalize_email(email_raw)

    database = Database(settings.db_path)
    database.migrate()
    if database.find_user_by_email(normalized) is not None:
        print("هذا البريد مسجّل مسبقاً؛ استخدم set-password.", file=err)
        return 1

    password = _read_new_password(read_password, err)
    if not password:
        return 1

    now = int(time.time())
    user_id = f"usr_{secrets.token_hex(12)}"
    try:
        database.create_user(
            user_id=user_id,
            email=email_raw.strip(),
            email_normalized=normalized,
            password_hash=hash_password(password),
            now=now,
        )
    except sqlite3.IntegrityError:
        print("هذا البريد مسجّل مسبقاً؛ استخدم set-password.", file=err)
        return 1
    database.ensure_account(user_id, str(settings.paper_start_balance), now)
    database.audit(
        actor=ACTOR,
        action="account_created_admin",
        outcome="ok",
        target=user_id,
        detail={"email": normalized},
        now=now,
    )
    print(f"تم إنشاء الحساب: {user_id} <{normalized}>", file=out)
    print(f"قاعدة البيانات: {settings.db_path}", file=out)
    return 0


def set_password(
    args: argparse.Namespace,
    settings: Settings,
    *,
    prompt: Callable[[str], str],
    read_password: Callable[[str], str],
    out: TextIO,
    err: TextIO,
) -> int:
    email_raw = _ask_email(args, prompt, err)
    if not email_raw:
        return 1
    normalized = normalize_email(email_raw)

    database = Database(settings.db_path)
    database.migrate()
    row = database.find_user_by_email(normalized)
    if row is None:
        print("لا يوجد حساب بهذا البريد.", file=err)
        return 1

    password = _read_new_password(read_password, err)
    if not password:
        return 1

    now = int(time.time())
    user_id = str(row["user_id"])
    database.set_password_hash(user_id, hash_password(password), now)
    revoked = database.revoke_user_sessions(user_id, now)
    database.audit(
        actor=ACTOR,
        action="password_reset_admin",
        outcome="ok",
        target=user_id,
        detail={"email": normalized, "sessions_revoked": revoked},
        now=now,
    )
    print(f"تم تحديث كلمة المرور: {user_id} <{normalized}>", file=out)
    print(f"جلسات أُبطلت: {revoked}", file=out)
    print(f"قاعدة البيانات: {settings.db_path}", file=out)
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    prompt: Callable[[str], str] = input,
    read_password: Callable[[str], str] | None = None,
    out: TextIO = sys.stdout,
    err: TextIO = sys.stderr,
) -> int:
    args = parse_args(argv)
    if read_password is None:
        if not _terminal_available():
            print(
                "خطأ: إدخال كلمة المرور يتطلب طرفية تفاعلية (TTY)؛ "
                "لا يُقبل تمريرها عبر أنبوب أو ملف أو سجل أوامر.",
                file=err,
            )
            return 2
        read_password = getpass.getpass
    settings = _settings(err)
    if settings is None:
        return 2
    try:
        if args.command == "create-user":
            return create_user(
                args, settings, prompt=prompt, read_password=read_password, out=out, err=err
            )
        return set_password(
            args, settings, prompt=prompt, read_password=read_password, out=out, err=err
        )
    except (EOFError, KeyboardInterrupt):
        print("أُلغي الأمر.", file=err)
        return 1


if __name__ == "__main__":  # pragma: no cover - process entry point
    sys.exit(main())


__all__ = ["create_user", "main", "parse_args", "set_password"]
