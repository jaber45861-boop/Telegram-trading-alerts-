"""Independent website sessions (no Telegram, no browser-supplied identity).

Model
-----
* A session is an opaque random token. Only a keyed hash of it is stored, so a
  database leak cannot be replayed as a live session.
* Sessions live in SQLite, which makes logout, rotation and revocation real
  server-side operations instead of a client-side illusion.
* The browser receives the token in an ``HttpOnly`` cookie. API clients may
  instead send ``Authorization: Bearer <token>``; both transports resolve to the
  same server-side row.
* A CSRF token is bound to each session (synchronizer token) and echoed in a
  readable ``tz_csrf`` cookie so the dashboard can send it as a header.

Nothing here reads, stores or transmits wallet keys; the wallet stays with the
separate TON Connect flow in the frontend.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from typing import Mapping

from ..errors import AuthError
from ..storage import Database

SESSION_COOKIE = "tz_session"
CSRF_COOKIE = "tz_csrf"
CSRF_HEADER = "x-csrf-token"
MAX_SESSION_TOKEN_LENGTH = 512
MAX_CSRF_TOKEN_LENGTH = 512
CLOCK_SKEW_SECONDS = 120


@dataclass(frozen=True)
class Identity:
    """A proven account identity. ``user_id`` is always server-generated."""

    user_id: str
    source: str
    email: str = ""
    issued_at: int = 0


@dataclass(frozen=True)
class Session:
    session_id: str
    user_id: str
    source: str
    issued_at: int
    expires_at: int
    token: str = ""
    #: Present only on freshly minted sessions; verification returns the hash.
    csrf_token: str = ""
    csrf_hash: str = field(default="", repr=False)


def parse_cookies(header: str | None) -> dict[str, str]:
    """Parse a ``Cookie`` header without raising on malformed input."""
    if not header:
        return {}
    jar = SimpleCookie()
    try:
        jar.load(str(header))
    except Exception:  # http.cookies.CookieError and defensive catch
        return {}
    return {key: morsel.value for key, morsel in jar.items()}


def header_value(headers: Mapping[str, str], name: str) -> str:
    for key, value in headers.items():
        if str(key).lower() == name.lower():
            return str(value or "").strip()
    return ""


def bearer_token(headers: Mapping[str, str]) -> str:
    """Return the bearer token, or an empty string when the header is absent."""
    value = header_value(headers, "authorization")
    if not value.lower().startswith("bearer "):
        return ""
    return value[7:].strip()


def cookie_token(headers: Mapping[str, str]) -> str:
    return parse_cookies(header_value(headers, "cookie")).get(SESSION_COOKIE, "").strip()


def request_token(headers: Mapping[str, str]) -> str:
    """Bearer wins over cookie so API clients never depend on CSRF."""
    return bearer_token(headers) or cookie_token(headers)


def _hash(value: str, secret: str) -> str:
    """Keyed hash of a session token. Fails closed when no secret is set.

    An unkeyed SHA-256 would let anyone with the database file mint a valid
    token hash, so a missing secret is a programming error, not a fallback.
    Startup already refuses to run without one (``Settings.problems``).
    """
    if not secret:
        raise RuntimeError("TON_ZERO_SESSION_SECRET is required to hash session tokens")
    digest = hmac.new(secret.encode("utf-8"), value.encode("utf-8"), hashlib.sha256)
    return digest.hexdigest()


class SessionManager:
    """Create, verify, rotate and revoke database-backed sessions."""

    def __init__(
        self,
        db: Database,
        *,
        secret: str = "",
        ttl_seconds: int = 43200,
        clock=time.time,
    ) -> None:
        self.db = db
        self.secret = str(secret or "")
        self.ttl_seconds = max(60, int(ttl_seconds))
        self.clock = clock

    # ------------------------------------------------------------------- tokens

    def token_hash(self, token: str) -> str:
        return _hash(token, self.secret)

    @staticmethod
    def csrf_hash(csrf_token: str) -> str:
        # The CSRF token is never a bearer credential on its own; a plain hash
        # is enough for the constant-time comparison below.
        return hashlib.sha256(str(csrf_token).encode("utf-8")).hexdigest()

    # ------------------------------------------------------------------ session

    def mint(self, identity: Identity) -> Session:
        user_id = str(identity.user_id or "").strip()
        if not user_id or len(user_id) > 64:
            raise AuthError("هوية الحساب غير صالحة.", code="invalid_identity")
        now = int(self.clock())
        # Keep the FK intact for operator/test identities that never signed up.
        self.db.ensure_user_stub(user_id, now)
        token = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        expires_at = now + self.ttl_seconds
        session_id = secrets.token_hex(16)
        self.db.create_session(
            session_id=session_id,
            user_id=user_id,
            token_hash=self.token_hash(token),
            csrf_hash=self.csrf_hash(csrf_token),
            source=str(identity.source or "password"),
            created_at=now,
            expires_at=expires_at,
        )
        return Session(
            session_id=session_id,
            user_id=user_id,
            source=str(identity.source or "password"),
            issued_at=now,
            expires_at=expires_at,
            token=token,
            csrf_token=csrf_token,
            csrf_hash=self.csrf_hash(csrf_token),
        )

    def verify(self, token: str, *, touch: bool = True) -> Session:
        raw = str(token or "").strip()
        if not raw:
            raise AuthError("تتطلب هذه البيانات جلسة موثّقة.", code="missing_session")
        if len(raw) > MAX_SESSION_TOKEN_LENGTH:
            raise AuthError("جلسة غير صالحة.", code="invalid_session")
        row = self.db.find_session(self.token_hash(raw))
        if row is None:
            raise AuthError("جلسة غير صالحة.", code="invalid_session")
        now = int(self.clock())
        if row["revoked_at"] is not None:
            raise AuthError("انتهت الجلسة؛ سجّل الدخول من جديد.", code="session_revoked")
        if int(row["expires_at"]) <= now:
            raise AuthError("انتهت صلاحية الجلسة؛ سجّل الدخول من جديد.", code="session_expired")
        if touch:
            self.db.touch_session(row["session_id"], now)
        return Session(
            session_id=row["session_id"],
            user_id=row["user_id"],
            source=row["source"],
            issued_at=int(row["created_at"]),
            expires_at=int(row["expires_at"]),
            token=raw,
            csrf_hash=row["csrf_hash"],
        )

    def resolve(self, headers: Mapping[str, str]) -> Session:
        """Resolve the calling session from bearer header or cookie."""
        token = request_token(headers)
        if not token:
            raise AuthError("تتطلب هذه البيانات جلسة موثّقة.", code="missing_session")
        return self.verify(token)

    def revoke(self, session: Session) -> None:
        self.db.revoke_session(session.session_id, int(self.clock()))

    def revoke_user(self, user_id: str) -> int:
        return self.db.revoke_user_sessions(str(user_id), int(self.clock()))

    def rotate(self, session: Session) -> Session:
        """Issue a fresh session and invalidate the previous one."""
        user_row = self.db.get_user(session.user_id)
        email = str(user_row["email"]) if user_row is not None else ""
        rotated = self.mint(
            Identity(user_id=session.user_id, source=session.source, email=email)
        )
        self.revoke(session)
        return rotated

    def csrf_matches(self, session: Session, presented: str) -> bool:
        candidate = str(presented or "").strip()
        if not candidate or len(candidate) > MAX_CSRF_TOKEN_LENGTH:
            return False
        expected = str(session.csrf_hash or "")
        if not expected:
            return False
        return hmac.compare_digest(expected, self.csrf_hash(candidate))

    def purge_expired(self) -> int:
        return self.db.purge_expired_sessions(int(self.clock()))


__all__ = [
    "CLOCK_SKEW_SECONDS",
    "CSRF_COOKIE",
    "CSRF_HEADER",
    "Identity",
    "MAX_CSRF_TOKEN_LENGTH",
    "MAX_SESSION_TOKEN_LENGTH",
    "SESSION_COOKIE",
    "Session",
    "SessionManager",
    "bearer_token",
    "cookie_token",
    "header_value",
    "parse_cookies",
    "request_token",
]
