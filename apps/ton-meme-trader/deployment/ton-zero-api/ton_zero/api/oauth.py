"""Google Identity Services verification (server side).

The browser only ever hands over the Google ID token (a signed JWT). Nothing in
that token is trusted until the server has verified it.

Two verification back ends are supported, in order of preference:

1. ``google-auth`` (Google's maintained library, imported lazily). When it is
   installed, signatures are checked locally against Google's rotating JWKS.
2. Google's official token verification endpoint
   (``https://oauth2.googleapis.com/tokeninfo``). It performs the signature
   check on Google's infrastructure; this module still enforces audience,
   issuer, expiry, issued-at, nonce and verified-email locally.

Both paths end in :func:`_claims_to_identity`, so the checks below cannot be
skipped by switching back ends. Tests inject ``transport`` and never touch the
network.

The Google **client secret** is not required for the ID-token flow and is never
read by the frontend.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from ..errors import AuthError

TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo?id_token={token}"
VALID_ISSUERS = frozenset({"accounts.google.com", "https://accounts.google.com"})
MAX_ID_TOKEN_LENGTH = 8192
CLOCK_SKEW_SECONDS = 120

Transport = Callable[[str, float], bytes]


@dataclass(frozen=True)
class GoogleIdentity:
    """Verified Google account facts. ``subject`` is the stable identifier."""

    subject: str
    email: str
    email_verified: bool
    name: str = ""
    audience: str = ""
    issued_at: int = 0
    expires_at: int = 0


def _urllib_transport(url: str, timeout: float) -> bytes:
    request = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except (urllib.error.HTTPError, urllib.error.URLError, OSError) as error:
        raise AuthError(
            "تعذر التحقق من حساب Google الآن. أعد المحاولة.",
            code="google_verification_failed",
            status=401,
        ) from error


class GoogleVerifier:
    """Verify Google ID tokens and return the proven identity."""

    def __init__(
        self,
        client_id: str,
        *,
        transport: Transport | None = None,
        clock: Callable[[], float] = time.time,
        timeout: float = 8.0,
        library_verify: Callable[[str, str], Mapping[str, Any]] | None = None,
    ) -> None:
        self.client_id = str(client_id or "").strip()
        self.transport = transport or _urllib_transport
        self.clock = clock
        self.timeout = timeout
        self._library_verify = library_verify

    # ------------------------------------------------------------------ public

    @property
    def configured(self) -> bool:
        return bool(self.client_id)

    def verify(self, credential: str, *, nonce: str | None = None) -> GoogleIdentity:
        if not self.client_id:
            raise AuthError(
                "تسجيل الدخول عبر Google غير مضبوط على الخادم.",
                code="google_not_configured",
                status=503,
            )
        token = str(credential or "").strip()
        if not token or len(token) > MAX_ID_TOKEN_LENGTH or token.count(".") != 2:
            raise AuthError("رمز Google غير صالح.", code="invalid_google_token")

        claims = self._claims_from_library(token)
        if claims is None:
            claims = self._claims_from_tokeninfo(token)
        return self._claims_to_identity(claims, nonce=nonce)

    # ---------------------------------------------------------------- back ends

    def _claims_from_library(self, token: str) -> Mapping[str, Any] | None:
        verifier = self._library_verify
        if verifier is None:
            try:  # pragma: no cover - depends on the optional dependency
                from google.oauth2 import id_token as google_id_token  # type: ignore
            except ImportError:
                return None
            verifier = google_id_token.verify_oauth2_token
        try:
            claims = verifier(token, self.client_id)
        except Exception as error:  # google-auth raises ValueError subclasses
            raise AuthError("رمز Google غير صالح.", code="invalid_google_token") from error
        if not isinstance(claims, Mapping):
            raise AuthError("رمز Google غير صالح.", code="invalid_google_token")
        return claims

    def _claims_from_tokeninfo(self, token: str) -> Mapping[str, Any]:
        url = TOKENINFO_URL.format(token=urllib.parse.quote(token, safe=""))
        try:
            raw = self.transport(url, self.timeout)
        except AuthError:
            raise
        except Exception as error:  # network, DNS, TLS, timeouts
            raise AuthError(
                "تعذر التحقق من حساب Google الآن. أعد المحاولة.",
                code="google_verification_failed",
                status=401,
            ) from error
        try:
            claims = json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw)
        except (ValueError, UnicodeDecodeError) as error:
            raise AuthError("رمز Google غير صالح.", code="invalid_google_token") from error
        if not isinstance(claims, Mapping):
            raise AuthError("رمز Google غير صالح.", code="invalid_google_token")
        if claims.get("error") or claims.get("error_description"):
            raise AuthError("رمز Google غير صالح.", code="invalid_google_token")
        return claims

    # ---------------------------------------------------------------- validation

    def _claims_to_identity(self, claims: Mapping[str, Any], *, nonce: str | None) -> GoogleIdentity:
        audience = str(claims.get("aud") or "").strip()
        if audience != self.client_id:
            raise AuthError("رمز Google صادر لتطبيق آخر.", code="invalid_google_audience")

        issuer = str(claims.get("iss") or "").strip()
        if issuer not in VALID_ISSUERS:
            raise AuthError("جهة إصدار رمز Google غير معروفة.", code="invalid_google_issuer")

        now = int(self.clock())
        try:
            expires_at = int(float(claims.get("exp") or 0))
        except (TypeError, ValueError) as error:
            raise AuthError("رمز Google غير صالح.", code="invalid_google_token") from error
        if expires_at <= 0 or expires_at + CLOCK_SKEW_SECONDS < now:
            raise AuthError("انتهت صلاحية رمز Google.", code="google_token_expired")

        issued_at = 0
        if claims.get("iat") not in (None, ""):
            try:
                issued_at = int(float(claims["iat"]))
            except (TypeError, ValueError) as error:
                raise AuthError("رمز Google غير صالح.", code="invalid_google_token") from error
            if issued_at > now + CLOCK_SKEW_SECONDS:
                raise AuthError("رمز Google صادر في المستقبل.", code="invalid_google_token")

        verified = claims.get("email_verified")
        email_verified = verified is True or str(verified).strip().lower() == "true"
        if not email_verified:
            raise AuthError(
                "حساب Google يجب أن يملك بريداً موثّقاً.", code="google_email_unverified"
            )

        email = str(claims.get("email") or "").strip()
        if not email:
            raise AuthError("رمز Google لا يحتوي بريداً.", code="invalid_google_token")

        subject = str(claims.get("sub") or "").strip()
        if not subject or len(subject) > 255:
            raise AuthError("رمز Google لا يحتوي معرّف حساب.", code="invalid_google_token")

        if nonce is not None:
            expected_nonce = str(nonce)
            if str(claims.get("nonce") or "") != expected_nonce:
                raise AuthError("nonce الخاص بـ Google غير مطابق.", code="google_nonce_mismatch")

        return GoogleIdentity(
            subject=subject,
            email=email,
            email_verified=True,
            name=str(claims.get("name") or "").strip()[:120],
            audience=audience,
            issued_at=issued_at,
            expires_at=expires_at,
        )


__all__ = ["GoogleIdentity", "GoogleVerifier", "TOKENINFO_URL", "VALID_ISSUERS"]
