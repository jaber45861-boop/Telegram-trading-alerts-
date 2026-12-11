"""Email/password credentials: policy, scrypt hashing, constant-time checking.

Design notes
------------
* ``hashlib.scrypt`` (stdlib) is used with a unique 16-byte random salt per
  password. No plaintext and no reversible representation is ever stored.
* The stored form is ``scrypt$n$r$p$<b64 salt>$<b64 derived key>`` so the work
  factor can be raised later without breaking existing hashes.
* Verification uses :func:`hmac.compare_digest` (constant time). Unknown
  accounts are checked against a dummy hash so the response time does not
  reveal whether an email exists.
* Password hashes and salts never leave this module: API responses only ever
  carry the public user record.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass

#: scrypt work factor. N=2**15 with r=8 costs roughly 32 MiB and ~80 ms on the
#: reference server, which is a sensible interactive-login cost.
SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 64
SALT_BYTES = 16
MAX_PASSWORD_LENGTH = 200

MIN_PASSWORD_LENGTH = 10
#: Deliberately conservative, whitespace-safe: any printable non-space run.
EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")


class PasswordError(ValueError):
    """Raised when a password hash cannot be parsed."""


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _maxmem(n: int, r: int, p: int) -> int:
    # CPython requires strictly more than 128 * n * r * p bytes.
    return 128 * n * r * p * 2 + 1024 * 1024


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    """Return a self-describing scrypt hash string for ``password``."""
    if not isinstance(password, str) or not password:
        raise ValueError("password must be a non-empty string")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError("password is too long")
    material = password.encode("utf-8")
    used_salt = salt if salt is not None else secrets.token_bytes(SALT_BYTES)
    derived = hashlib.scrypt(
        material,
        salt=used_salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
        maxmem=_maxmem(SCRYPT_N, SCRYPT_R, SCRYPT_P),
    )
    return "$".join(
        ["scrypt", str(SCRYPT_N), str(SCRYPT_R), str(SCRYPT_P),
         _b64encode(used_salt), _b64encode(derived)]
    )


def verify_password(password: str, stored: str | None) -> bool:
    """Constant-time check of ``password`` against a stored hash string."""
    if not stored or not isinstance(password, str) or not password:
        return False
    if len(password) > MAX_PASSWORD_LENGTH:
        return False
    try:
        scheme, n_raw, r_raw, p_raw, salt_raw, hash_raw = stored.split("$")
        if scheme != "scrypt":
            return False
        n, r, p = int(n_raw), int(r_raw), int(p_raw)
        if n < 2**12 or r < 1 or p < 1:
            return False
        salt = _b64decode(salt_raw)
        expected = _b64decode(hash_raw)
    except (ValueError, TypeError):
        return False
    try:
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected) or SCRYPT_DKLEN,
            maxmem=_maxmem(n, r, p),
        )
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(derived, expected)


#: Hash of an unguessable random value; used to equalize timing for unknown
#: accounts. Computed lazily once per process.
_DUMMY_HASH: str | None = None


def dummy_verify(password: str) -> bool:
    """Spend the same work as a real verification, always returning False."""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password(secrets.token_urlsafe(32))
    verify_password(password, _DUMMY_HASH)
    return False


def normalize_email(email: str) -> str:
    return str(email or "").strip().lower()


def validate_email(email: str) -> str | None:
    """Return an error message, or ``None`` when the address is acceptable."""
    value = str(email or "").strip()
    if not value:
        return "البريد الإلكتروني مطلوب."
    if len(value) > 254:
        return "البريد الإلكتروني طويل جداً."
    if not EMAIL_RE.match(value):
        return "صيغة البريد الإلكتروني غير صحيحة."
    local, _, domain = value.rpartition("@")
    if not local or domain.startswith(".") or ".." in value:
        return "صيغة البريد الإلكتروني غير صحيحة."
    return None


def validate_password(password: str) -> list[str]:
    """Return a list of policy violations (empty means acceptable)."""
    issues: list[str] = []
    value = password if isinstance(password, str) else ""
    if len(value) < MIN_PASSWORD_LENGTH:
        issues.append(f"كلمة المرور يجب أن تكون {MIN_PASSWORD_LENGTH} أحرف على الأقل.")
    if len(value) > MAX_PASSWORD_LENGTH:
        issues.append(f"كلمة المرور يجب ألا تتجاوز {MAX_PASSWORD_LENGTH} حرفاً.")
    if value and not any(char.isalpha() for char in value):
        issues.append("أضف حرفاً واحداً على الأقل إلى كلمة المرور.")
    if value and not any(char.isdigit() for char in value):
        issues.append("أضف رقماً واحداً على الأقل إلى كلمة المرور.")
    return issues


@dataclass(frozen=True)
class PasswordPolicy:
    """Public description of the policy, safe to send to the browser."""

    min_length: int = MIN_PASSWORD_LENGTH
    max_length: int = MAX_PASSWORD_LENGTH
    requires_letter: bool = True
    requires_digit: bool = True

    def as_dict(self) -> dict[str, object]:
        return {
            "min_length": self.min_length,
            "max_length": self.max_length,
            "requires_letter": self.requires_letter,
            "requires_digit": self.requires_digit,
        }


__all__ = [
    "MAX_PASSWORD_LENGTH",
    "MIN_PASSWORD_LENGTH",
    "PasswordPolicy",
    "dummy_verify",
    "hash_password",
    "normalize_email",
    "validate_email",
    "validate_password",
    "verify_password",
]
