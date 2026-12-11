"""TON ZERO HTTP API (stdlib only).

Security posture
----------------
* Authentication is independent of Telegram: email/password and Google
  Identity Services. Every paper/analysis endpoint requires a server-side
  session; a client-supplied user id is never trusted (the legacy
  ``X-TON-ZERO-USER`` header is ignored on purpose).
* The session token travels in an HttpOnly cookie (or as a bearer token for API
  clients) and only its keyed hash is stored server-side, so logout, rotation
  and revocation are real.
* State-changing cookie-authenticated requests require a session-bound CSRF
  token; bearer requests are not CSRF-able and are exempt.
* CORS is an explicit allowlist with credentials; unlisted origins get 403 and
  no ACAO header, and wildcard origins are never emitted.
* Per-client token-bucket rate limiting on every route, stricter on auth routes.
* Strict request validation: size cap, JSON object only, allowlisted fields.
* Payloads that look like live transactions (BOC, seed phrase, private key,
  signature, send/sign calls) are rejected with ``live_execution_forbidden``.
* Audit log for authentication, analyses, paper orders and rejections.
* Responses never echo secrets or Authorization headers.
"""

from __future__ import annotations

import json
import logging
import secrets
import signal
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, urlparse

from .. import TRADING_MODE, __version__
from ..config import Settings
from ..errors import (
    AuthError,
    ConflictError,
    ForbiddenError,
    LiveExecutionForbidden,
    TonZeroError,
    ValidationError,
)
from ..market.models import iso
from ..market.ratelimit import TokenBucket
from ..market.service import MarketService
from ..paper.engine import PaperEngine
from ..risk.engine import RiskEngine
from ..storage import Database
from .auth import (
    CSRF_COOKIE,
    CSRF_HEADER,
    SESSION_COOKIE,
    Identity,
    Session,
    SessionManager,
    bearer_token,
    cookie_token,
    header_value,
)
from .oauth import GoogleVerifier
from .passwords import (
    MAX_PASSWORD_LENGTH,
    PasswordPolicy,
    dummy_verify,
    hash_password,
    normalize_email,
    validate_email,
    validate_password,
    verify_password,
)

LOG = logging.getLogger("ton_zero.api")
ACCESS_LOG = logging.getLogger("ton_zero.access")

MAX_REQUEST_BYTES = 16_384
MAX_RATE_LIMIT_BUCKETS = 10_000

#: Routes that are state-changing but run before a session exists (or that
#: create one), so they cannot carry a CSRF token yet.
CSRF_EXEMPT_ROUTES = frozenset(
    {"/api/v1/auth/register", "/api/v1/auth/login", "/api/v1/auth/google"}
)
#: Stricter per-IP bucket for credential endpoints.
AUTH_RATE_LIMIT_ROUTES = frozenset(
    {
        "api/v1/auth/register",
        "api/v1/auth/login",
        "api/v1/auth/google",
        "api/v1/auth/google/link",
    }
)
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

REGISTER_FIELDS = frozenset({"email", "password"})
LOGIN_FIELDS = frozenset({"email", "password"})
GOOGLE_FIELDS = frozenset({"credential", "nonce"})
COOKIE_PATH = "/"

#: Receiving any of these keys means the caller is trying to do something the
#: agent is forbidden from doing. Rejection is logged and audited.
FORBIDDEN_PAYLOAD_KEYS = frozenset(
    {
        "boc",
        "body",
        "payload",
        "messages",
        "signed_boc",
        "signature",
        "private_key",
        "privatekey",
        "secret_key",
        "seed",
        "seed_phrase",
        "seedphrase",
        "mnemonic",
        "mnemonics",
        "send_transaction",
        "sendtransaction",
        "signdata",
        "sign_data",
        "wallet_address",
        "live",
    }
)

ORDER_FIELDS = frozenset(
    {"mode", "address", "side", "usd_amount", "token_quantity", "order_key", "strategy_id", "signal_id"}
)


@dataclass(frozen=True)
class ApiResponse:
    status: int
    payload: dict[str, Any] = field(default_factory=dict)
    #: Header values may be lists (multiple ``Set-Cookie`` lines).
    headers: Mapping[str, Any] = field(default_factory=dict)


def _payload_keys(value: Any, depth: int = 0) -> set[str]:
    found: set[str] = set()
    if depth > 4:
        return found
    if isinstance(value, Mapping):
        for key, item in value.items():
            found.add(str(key).strip().lower())
            found |= _payload_keys(item, depth + 1)
    elif isinstance(value, list):
        for item in value[:50]:
            found |= _payload_keys(item, depth + 1)
    return found


class TonZeroApi:
    def __init__(
        self,
        settings: Settings,
        *,
        db: Database | None = None,
        market: MarketService | None = None,
        risk: RiskEngine | None = None,
        paper: PaperEngine | None = None,
        signer: SessionManager | None = None,
        google: GoogleVerifier | None = None,
        clock=time.time,
    ) -> None:
        self.settings = settings
        self.clock = clock
        self.db = db or Database(settings.db_path)
        self.market = market or MarketService()
        self.risk = risk or RiskEngine(stale_seconds=settings.limits.max_price_age_seconds)
        self.paper = paper or PaperEngine(
            self.db,
            settings.limits,
            fee_bps=settings.fee_bps,
            slippage_bps=settings.slippage_bps,
            start_balance=settings.paper_start_balance,
            clock=clock,
        )
        self.signer = signer or SessionManager(
            self.db,
            secret=settings.session_secret,
            ttl_seconds=settings.session_ttl_seconds,
            clock=clock,
        )
        self.google = google or GoogleVerifier(settings.google_client_id, clock=clock)
        self.passwords = PasswordPolicy()
        self.started_at = int(clock())
        self._buckets: dict[str, TokenBucket] = {}
        self._bucket_lock = threading.Lock()
        self._stop = threading.Event()

    # ------------------------------------------------------------------ routing

    def handle(
        self,
        method: str,
        path: str,
        query: Mapping[str, Any],
        headers: Mapping[str, str],
        body: bytes,
        client_ip: str = "127.0.0.1",
    ) -> ApiResponse:
        request_id = secrets.token_hex(8)
        started = time.monotonic()
        lower_headers = {str(key).lower(): str(value) for key, value in dict(headers).items()}
        origin = lower_headers.get("origin")

        if origin and not self._origin_allowed(origin):
            response = self._error(
                ForbiddenError("المصدر (Origin) غير مسموح له بالوصول إلى TON ZERO.", code="origin_not_allowed"),
                request_id,
            )
            self._access_log(request_id, method, path, 403, client_ip, started, note="cors_rejected")
            return response

        cors = self._cors_headers(origin)
        if method.upper() == "OPTIONS":
            return ApiResponse(
                status=204,
                payload={},
                headers={
                    **cors,
                    "Access-Control-Allow-Methods": "GET, POST, OPTIONS, DELETE",
                    "Access-Control-Allow-Headers": "Authorization, Content-Type, X-CSRF-Token",
                    "Access-Control-Max-Age": "600",
                },
            )

        try:
            self._enforce_csrf(method, path, lower_headers)
            self._check_rate_limit(client_ip, path)
            route = self._resolve(method, path)
            if route is None:
                raise TonZeroError("المسار غير موجود.", code="not_found", status=404)
            response = route(request_id, query, lower_headers, body, client_ip)
        except TonZeroError as error:
            response = self._error(error, request_id)
            if isinstance(error, LiveExecutionForbidden):
                self._audit("anonymous", "live_execution_attempt", "denied", target=path,
                            detail={"code": error.code})
        except Exception:  # pragma: no cover - defensive
            LOG.exception("unhandled error request_id=%s path=%s", request_id, path)
            response = self._error(
                TonZeroError("حدث خطأ داخلي.", code="internal_error", status=500), request_id
            )

        merged_headers = {**cors, **dict(response.headers)}
        self._access_log(
            request_id, method, path, response.status, client_ip, started,
            note=("ok" if response.status < 400 else response.payload.get("error", {}).get("code", "")),
        )
        return ApiResponse(status=response.status, payload=response.payload, headers=merged_headers)

    def _resolve(
        self, method: str, path: str
    ) -> Callable[[str, Mapping[str, Any], Mapping[str, str], bytes, str], ApiResponse] | None:
        normalized = "/" + path.strip("/")
        if not hasattr(self, "_route_table"):
            self._route_table = self._build_routes()
        return self._route_table.get((method.upper(), normalized))

    def _build_routes(self) -> dict[tuple[str, str], Callable[..., ApiResponse]]:
        return {
            ("GET", "/health"): self._health_liveness,
            # Public readiness probe for the hosting platform. Returns 200 only
            # when the database is reachable and healthy; 503 otherwise (with
            # Retry-After). No session, no account data, no configuration values.
            ("GET", "/api/v1/health"): self._health_readiness,
            ("GET", "/api/v1/meta"): self._meta,
            ("POST", "/api/v1/auth/register"): self._auth_register,
            ("POST", "/api/v1/auth/login"): self._auth_login,
            ("POST", "/api/v1/auth/logout"): self._auth_logout,
            ("GET", "/api/v1/auth/me"): self._auth_me,
            ("GET", "/api/v1/auth/csrf"): self._auth_csrf,
            ("POST", "/api/v1/auth/google"): self._auth_google,
            ("POST", "/api/v1/auth/google/link"): self._auth_google_link,
            ("GET", "/api/v1/analyze"): self._analyze,
            ("GET", "/api/v1/analyses"): self._analyses,
            ("GET", "/api/v1/paper/portfolio"): self._portfolio,
            ("GET", "/api/v1/paper/orders"): self._orders_list,
            ("POST", "/api/v1/paper/orders"): self._orders_create,
            ("GET", "/api/v1/audit"): self._audit_log,
        }

    # ------------------------------------------------------------------ handlers

    def _health_liveness(self, request_id: str, query, headers, body, client_ip) -> ApiResponse:
        """Liveness probe for the platform: the process is alive.

        This must never reach the database — a transient database hiccup must not
        restart the process. It returns the same minimal, non-secret fields as a
        healthy readiness probe but without any database section.
        """
        payload = {
            "service": "TON ZERO",
            "version": __version__,
            "trading_mode": TRADING_MODE,
            "live_execution": "disabled",
        }
        return self._ok(payload, request_id)

    def _health_readiness(self, request_id: str, query, headers, body, client_ip) -> ApiResponse:
        """Readiness probe for the platform: the database is reachable and healthy.

        Returns 200 when the database responds and is healthy, 503 otherwise. No
        session, no account data, no configuration values.
        """
        payload: dict[str, Any] = {
            "service": "TON ZERO",
            "version": __version__,
            "trading_mode": TRADING_MODE,
            "live_execution": "disabled",
            "uptime_seconds": max(0, int(self.clock()) - self.started_at),
            "database": {"ok": False, "schema_version": None},
            "providers": self.market.provider_names(),
        }
        schema_version: int | None = None
        try:
            if bool(self.db.healthy()):
                payload["database"] = {
                    "ok": True,
                    "schema_version": self.db.current_version(),
                }
        except Exception:
            pass

        if payload["database"]["ok"]:
            status = 200
        else:
            status = 503
        headers: dict[str, str] = dict(self._security_headers())
        if status == 503:
            headers["Retry-After"] = "5"
        return ApiResponse(
            status=status,
            payload={"ok": bool(payload["database"]["ok"]), "data": payload, "meta": self._meta_block(request_id)},
            headers=headers,
        )

    def _meta(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        session = self._require_session(headers)
        return self._ok(
            {
                "mode": TRADING_MODE,
                "live_execution": "disabled",
                "wallet_access": "none",
                "user_scope": "authenticated_session",
                "session_expires_at": session.expires_at,
                "config": self.settings.redacted(),
                "paper": self.paper.config(),
                "server_time": int(self.clock()),
            },
            request_id,
        )

    # ---------------------------------------------------------------------- auth

    def _auth_register(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        # Refuse before reading the body: a closed deployment must not even
        # reveal whether an address is already registered.
        if not self.settings.signup_allowed:
            self._audit("anonymous", "registration_blocked", "denied",
                        detail={"reason": "signup_closed"})
            raise ForbiddenError(
                "التسجيل العام مغلق في هذه المرحلة؛ تُنشأ الحسابات إدارياً.",
                code="registration_closed",
            )
        payload = self._json_body(body)
        self._reject_unknown_fields(payload, REGISTER_FIELDS, "حقول غير مدعومة في طلب التسجيل.")
        email_raw = str(payload.get("email") or "").strip()
        password = payload.get("password")

        problem = validate_email(email_raw)
        if problem:
            raise ValidationError(problem, code="invalid_email")
        if not isinstance(password, str):
            raise ValidationError("كلمة المرور مطلوبة.", code="invalid_password")
        issues = validate_password(password)
        if issues:
            raise ValidationError(issues[0], code="weak_password", details={"issues": issues})

        normalized = normalize_email(email_raw)
        if self.db.find_user_by_email(normalized) is not None:
            raise ConflictError("هذا البريد مسجّل مسبقاً؛ جرّب تسجيل الدخول.", code="email_taken")

        now = int(self.clock())
        user_id = f"usr_{secrets.token_hex(12)}"
        password_hash = hash_password(password)
        try:
            self.db.create_user(
                user_id=user_id,
                email=email_raw,
                email_normalized=normalized,
                password_hash=password_hash,
                now=now,
            )
        except sqlite3.IntegrityError as error:
            raise ConflictError(
                "هذا البريد مسجّل مسبقاً؛ جرّب تسجيل الدخول.", code="email_taken"
            ) from error
        self.db.ensure_account(user_id, str(self.settings.paper_start_balance), now)
        # A newly created account must not inherit a stale session (shared device).
        self._retire_presented_session(headers)
        session = self.signer.mint(
            Identity(user_id=user_id, source="password", email=email_raw)
        )
        self._audit(user_id, "account_registered", "allowed", detail={"provider": "password"})
        return self._session_response(
            session, status=201, request_id=request_id,
            user_id=user_id, email=email_raw, created_at=now,
        )

    def _auth_login(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        payload = self._json_body(body)
        self._reject_unknown_fields(payload, LOGIN_FIELDS, "حقول غير مدعومة في طلب الدخول.")
        email_raw = str(payload.get("email") or "").strip()
        password = payload.get("password")
        if not isinstance(password, str) or not password:
            raise ValidationError("كلمة المرور مطلوبة.", code="invalid_password")
        if len(password) > MAX_PASSWORD_LENGTH:
            raise AuthError("البريد الإلكتروني أو كلمة المرور غير صحيحة.", code="invalid_credentials")

        normalized = normalize_email(email_raw)
        self._guard_login_attempts(normalized, client_ip)
        row = self.db.find_user_by_email(normalized) if normalized else None
        if row is None:
            # Same work and same message as a wrong password: no account oracle.
            dummy_verify(password)
        if row is None or not verify_password(password, row["password_hash"]):
            self._record_login_failure(normalized, client_ip)
            self._audit("anonymous", "login_failed", "denied",
                        detail={"provider": "password"})
            raise AuthError(
                "البريد الإلكتروني أو كلمة المرور غير صحيحة.", code="invalid_credentials"
            )

        now = int(self.clock())
        self._clear_login_failures(normalized, client_ip)
        self._retire_presented_session(headers)
        self.db.purge_stale_sessions(now)
        session = self.signer.mint(
            Identity(user_id=row["user_id"], source="password", email=str(row["email"]))
        )
        self._audit(row["user_id"], "login_succeeded", "allowed",
                    detail={"provider": "password"})
        return self._session_response(
            session, status=200, request_id=request_id,
            user_id=row["user_id"], email=str(row["email"]), created_at=int(row["created_at"]),
        )

    def _auth_google(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        payload = self._json_body(body)
        self._reject_unknown_fields(payload, GOOGLE_FIELDS, "حقول غير مدعومة في طلب Google.")
        identity = self._verified_google_identity(payload)
        now = int(self.clock())
        normalized = normalize_email(identity.email)

        linked = self.db.find_oauth_identity("google", identity.subject)
        if linked is not None:
            row = self.db.get_user(linked["user_id"])
            if row is None:
                raise AuthError("تعذر العثور على الحساب المرتبط.", code="account_missing")
            self.db.touch_oauth_identity("google", identity.subject, identity.email, now)
            # Same rotation invariant as password login: no stale session survives.
            self._retire_presented_session(headers)
            session = self.signer.mint(
                Identity(user_id=row["user_id"], source="google", email=str(row["email"]))
            )
            self._audit(row["user_id"], "login_succeeded", "allowed",
                        detail={"provider": "google"})
            return self._session_response(
                session, status=200, request_id=request_id,
                user_id=row["user_id"], email=str(row["email"]),
                created_at=int(row["created_at"]),
            )

        # Never auto-link on a matching email: that is the account-takeover path.
        if self.db.find_user_by_email(normalized) is not None:
            raise ConflictError(
                "يوجد حساب بهذا البريد. سجّل الدخول بكلمة المرور ثم اربط Google من صفحة الحساب.",
                code="account_link_required",
            )

        user_id = f"usr_{secrets.token_hex(12)}"
        try:
            self.db.create_user(
                user_id=user_id,
                email=identity.email,
                email_normalized=normalized,
                password_hash=None,
                now=now,
                display_name=identity.name or None,
            )
            self.db.insert_oauth_identity(
                provider="google", subject=identity.subject, user_id=user_id,
                email=identity.email, now=now,
            )
        except sqlite3.IntegrityError as error:
            raise ConflictError("تعذر إنشاء الحساب؛ أعد المحاولة.", code="account_conflict") from error
        self.db.ensure_account(user_id, str(self.settings.paper_start_balance), now)
        self._retire_presented_session(headers)
        session = self.signer.mint(
            Identity(user_id=user_id, source="google", email=identity.email)
        )
        self._audit(user_id, "account_registered", "allowed", detail={"provider": "google"})
        return self._session_response(
            session, status=201, request_id=request_id,
            user_id=user_id, email=identity.email, created_at=now,
        )

    def _auth_google_link(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        """Explicit account linking: an authenticated session plus a verified token."""
        session = self._require_session(headers)
        payload = self._json_body(body)
        self._reject_unknown_fields(payload, GOOGLE_FIELDS, "حقول غير مدعومة في طلب ربط Google.")
        identity = self._verified_google_identity(payload)
        row = self.db.get_user(session.user_id)
        if row is None:
            raise AuthError("الحساب غير موجود.", code="account_missing")
        if normalize_email(identity.email) != str(row["email_normalized"]):
            raise ForbiddenError(
                "بريد Google لا يطابق بريد هذا الحساب.", code="google_email_mismatch"
            )
        existing = self.db.find_oauth_identity("google", identity.subject)
        if existing is not None and existing["user_id"] != session.user_id:
            raise ConflictError(
                "حساب Google مرتبط بمستخدم آخر.", code="google_identity_taken"
            )
        if existing is None:
            try:
                self.db.insert_oauth_identity(
                    provider="google", subject=identity.subject, user_id=session.user_id,
                    email=identity.email, now=int(self.clock()),
                )
            except sqlite3.IntegrityError as error:
                raise ConflictError(
                    "هذا الحساب مرتبط بحساب Google آخر مسبقاً.", code="google_already_linked"
                ) from error
        self._audit(session.user_id, "google_linked", "allowed")
        return self._ok({"linked": True}, request_id)

    def _auth_logout(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        session = self._require_session(headers)
        self.signer.revoke(session)
        self._audit(session.user_id, "logout", "allowed")
        return ApiResponse(
            status=200,
            payload={"ok": True, "data": {"logged_out": True},
                     "meta": self._meta_block(request_id)},
            headers={
                **self._security_headers(),
                "Set-Cookie": self._cleared_cookie_headers(),
            },
        )

    def _auth_me(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        session = self._require_session(headers)
        row = self.db.get_user(session.user_id)
        csrf_token, rotated = self._csrf_token_for(session, headers)
        data = {
            "user": {
                "id": session.user_id,
                "email": str(row["email"]) if row is not None else "",
                "created_at": int(row["created_at"]) if row is not None else None,
            },
            "session": {"expires_at": session.expires_at, "source": session.source},
            "csrf_token": csrf_token,
            "auth": {
                "providers": ["password", "google"],
                "google_enabled": self.google.configured,
                "telegram": "removed",
            },
            "password_policy": self.passwords.as_dict(),
        }
        headers_out = {**self._security_headers()}
        if rotated:
            headers_out["Set-Cookie"] = [self._csrf_cookie(csrf_token)]
        return ApiResponse(
            status=200,
            payload={"ok": True, "data": data, "meta": self._meta_block(request_id)},
            headers=headers_out,
        )

    def _auth_csrf(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        session = self._require_session(headers)
        csrf_token, _ = self._csrf_token_for(session, headers)
        return ApiResponse(
            status=200,
            payload={"ok": True, "data": {"csrf_token": csrf_token},
                     "meta": self._meta_block(request_id)},
            headers={**self._security_headers(), "Set-Cookie": [self._csrf_cookie(csrf_token)]},
        )

    def _analyze(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        session = self._require_session(headers)
        address = self._single_query(query, "address")
        if not address:
            raise ValidationError("أرسل عنوان Jetton في address.", code="missing_address")

        snapshot = self.market.get_snapshot(address)
        assessment = self.risk.evaluate(snapshot, now=int(self.clock()))
        record_payload = {"analysis": assessment.as_dict(), "market": snapshot.as_dict(int(self.clock()))}
        self.db.insert_analysis(
            {
                "user_id": session.user_id,
                "token_key": assessment.token_address_key,
                "token_address": assessment.token_address,
                "symbol": assessment.symbol,
                "score": assessment.score,
                "status": assessment.status,
                "confidence": assessment.confidence,
                "observed_at": assessment.data_timestamp,
                "payload": record_payload,
                "created_at": int(self.clock()),
            }
        )
        self._audit(session.user_id, "analysis_created", "allowed",
                    target=assessment.token_address_key,
                    detail={"status": assessment.status, "score": assessment.score})
        return self._ok(record_payload, request_id)

    def _analyses(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        session = self._require_session(headers)
        limit = self._int_query(query, "limit", 20)
        return self._ok({"items": self.db.list_analyses(session.user_id, limit)}, request_id)

    def _portfolio(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        session = self._require_session(headers)
        now = int(self.clock())
        marks: dict[str, Any] = {}
        for position in self.db.list_positions(session.user_id):
            snapshot, error = self.market.get_snapshot_safe(position["token_address"])
            if snapshot is None or snapshot.price_usd is None:
                marks[position["token_key"]] = None
                LOG.info("portfolio mark unavailable user=%s token=%s error=%s",
                         session.user_id, position["token_key"][:12], error)
                continue
            if snapshot.is_stale(now, self.settings.limits.max_price_age_seconds):
                marks[position["token_key"]] = None
                continue
            marks[position["token_key"]] = snapshot.price_usd

        portfolio = self.paper.portfolio(session.user_id, marks=marks, now=now)
        portfolio["recent_orders"] = self.paper.orders(session.user_id, 10)
        return self._ok(portfolio, request_id)

    def _orders_list(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        session = self._require_session(headers)
        limit = self._int_query(query, "limit", 50)
        return self._ok({"items": self.paper.orders(session.user_id, limit)}, request_id)

    def _orders_create(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        session = self._require_session(headers)
        payload = self._json_body(body)
        self._assert_paper_payload(payload)
        unknown = set(payload) - ORDER_FIELDS
        if unknown:
            raise ValidationError(
                "حقول غير مدعومة في طلب الصفقة.", code="unknown_field",
                details={"fields": sorted(unknown)},
            )
        mode = str(payload.get("mode", "paper")).lower()
        if mode != "paper":
            raise LiveExecutionForbidden(
                "TON ZERO ينفذ التداول التجريبي فقط؛ الطلبات الحقيقية مرفوضة.",
                code="live_execution_forbidden",
            )

        address = str(payload.get("address") or "").strip()
        side = str(payload.get("side") or "").strip().lower()
        if side not in {"buy", "sell"}:
            raise ValidationError("side يجب أن يكون buy أو sell.", code="invalid_side")
        if not address:
            raise ValidationError("أرسل عنوان Jetton في address.", code="missing_address")

        snapshot = self.market.get_snapshot(address)
        now = int(self.clock())
        common = {
            "order_key": payload.get("order_key"),
            "strategy_id": payload.get("strategy_id"),
            "signal_id": payload.get("signal_id"),
            "now": now,
        }
        if side == "buy":
            result = self.paper.buy(session.user_id, snapshot, payload.get("usd_amount"), **common)
        else:
            result = self.paper.sell(
                session.user_id,
                snapshot,
                token_quantity=payload.get("token_quantity"),
                usd_amount=payload.get("usd_amount"),
                **common,
            )

        self._audit(session.user_id, "paper_order", "allowed",
                    target=snapshot.token_address_key,
                    detail={
                        "side": side,
                        "order_id": result["order_id"],
                        "symbol": result["symbol"],
                        "quantity": result["quantity"],
                        "cash_delta_usd": result["cash_delta_usd"],
                    })
        return self._ok(result, request_id)

    def _audit_log(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        session = self._require_session(headers)
        limit = self._int_query(query, "limit", 50)
        return self._ok({"items": self.db.list_audit(session.user_id, limit)}, request_id)

    # --------------------------------------------------------------------- auth

    def _require_session(self, headers: Mapping[str, str]) -> Session:
        try:
            return self.signer.resolve(headers)
        except AuthError as error:
            self._audit("anonymous", "session_rejected", "denied", detail={"code": error.code})
            raise

    def _enforce_csrf(
        self, method: str, path: str, headers: Mapping[str, str]
    ) -> None:
        """Synchronizer-token check for cookie-authenticated writes.

        Bearer tokens are not attached automatically by browsers, so they are
        not CSRF-able and are exempt. Behavior is otherwise fail-closed.
        """
        if method.upper() in SAFE_METHODS:
            return
        normalized = "/" + str(path or "").strip("/")
        if normalized in CSRF_EXEMPT_ROUTES:
            return
        if bearer_token(headers):
            return
        token = cookie_token(headers)
        if not token:
            return  # no session yet: the handler rejects with 401
        session = self.signer.verify(token, touch=False)
        presented = header_value(headers, CSRF_HEADER)
        if not self.signer.csrf_matches(session, presented):
            self._audit(session.user_id, "csrf_rejected", "denied", target=normalized)
            raise ForbiddenError(
                "رمز CSRF مفقود أو غير صالح؛ أعد تحميل الصفحة وحاول مجدداً.",
                code="csrf_failed",
            )

    def _csrf_token_for(self, session: Session, headers: Mapping[str, str]) -> tuple[str, bool]:
        """Return a usable CSRF token, rotating it when the cookie is missing."""
        presented = ""
        raw_cookie = header_value(headers, "cookie")
        if raw_cookie:
            from .auth import parse_cookies

            presented = parse_cookies(raw_cookie).get(CSRF_COOKIE, "")
        if presented and self.signer.csrf_matches(session, presented):
            return presented, False
        fresh = secrets.token_urlsafe(32)
        self.db.set_csrf_hash(session.session_id, self.signer.csrf_hash(fresh))
        return fresh, True

    def _verified_google_identity(self, payload: Mapping[str, Any]):
        credential = payload.get("credential")
        if not isinstance(credential, str) or not credential.strip():
            raise ValidationError(
                "أرسل credential من Google Identity Services.", code="missing_google_credential"
            )
        nonce = payload.get("nonce")
        if nonce is not None and not isinstance(nonce, str):
            raise ValidationError("nonce غير صالح.", code="invalid_nonce")
        return self.google.verify(credential, nonce=nonce or None)

    @staticmethod
    def _reject_unknown_fields(
        payload: Mapping[str, Any], allowed: frozenset[str], message: str
    ) -> None:
        unknown = set(payload) - allowed
        if unknown:
            raise ValidationError(
                message, code="unknown_field", details={"fields": sorted(unknown)}
            )

    # ------------------------------------------------------- login throttling

    @staticmethod
    def _login_bucket(normalized_email: str, client_ip: str) -> str:
        return f"{client_ip}|{normalized_email or '-'}"[:280]

    def _guard_login_attempts(self, normalized_email: str, client_ip: str) -> None:
        now = int(self.clock())
        window = max(60, self.settings.login_failure_window_seconds)
        self.db.prune_login_attempts(now - 86400)
        failures = self.db.count_login_attempts(
            self._login_bucket(normalized_email, client_ip), now - window
        )
        if failures >= max(1, self.settings.login_max_failures_per_window):
            raise TonZeroError(
                "محاولات دخول كثيرة؛ أعد المحاولة بعد قليل.",
                code="rate_limited",
                status=429,
                details={"retry_after_seconds": window},
            )

    def _retire_presented_session(self, headers: Mapping[str, str]) -> None:
        """Rotate away an existing cookie session on login (no fixation)."""
        token = cookie_token(headers)
        if not token:
            return
        try:
            self.signer.revoke(self.signer.verify(token, touch=False))
        except AuthError:
            return

    def _record_login_failure(self, normalized_email: str, client_ip: str) -> None:
        self.db.record_login_attempt(
            self._login_bucket(normalized_email, client_ip), int(self.clock())
        )

    def _clear_login_failures(self, normalized_email: str, client_ip: str) -> None:
        self.db.clear_login_attempts(self._login_bucket(normalized_email, client_ip))

    # ---------------------------------------------------------------- cookies

    def _cookie(self, name: str, value: str, *, max_age: int, http_only: bool) -> str:
        parts = [
            f"{name}={value}",
            f"Path={COOKIE_PATH}",
            f"Max-Age={max(0, int(max_age))}",
            "SameSite=Lax",
        ]
        if http_only:
            parts.append("HttpOnly")
        if self.settings.secure_cookies:
            parts.append("Secure")
        return "; ".join(parts)

    def _session_cookie_headers(self, session: Session) -> list[str]:
        ttl = max(0, session.expires_at - int(self.clock()))
        return [
            self._cookie(SESSION_COOKIE, session.token, max_age=ttl, http_only=True),
            self._cookie(CSRF_COOKIE, session.csrf_token, max_age=ttl, http_only=False),
        ]

    def _csrf_cookie(self, token: str) -> str:
        return self._cookie(
            CSRF_COOKIE, token, max_age=self.settings.session_ttl_seconds, http_only=False
        )

    def _cleared_cookie_headers(self) -> list[str]:
        return [
            self._cookie(SESSION_COOKIE, "", max_age=0, http_only=True),
            self._cookie(CSRF_COOKIE, "", max_age=0, http_only=False),
        ]

    def _session_response(
        self,
        session: Session,
        *,
        status: int,
        request_id: str,
        user_id: str,
        email: str,
        created_at: int | None,
    ) -> ApiResponse:
        data = {
            "user": {"id": user_id, "email": email, "created_at": created_at},
            "csrf_token": session.csrf_token,
            "expires_at": session.expires_at,
            "source": session.source,
        }
        return ApiResponse(
            status=status,
            payload={"ok": True, "data": data, "meta": self._meta_block(request_id)},
            headers={
                **self._security_headers(),
                "Set-Cookie": self._session_cookie_headers(session),
            },
        )

    # ------------------------------------------------------------------ guards

    def _assert_paper_payload(self, payload: Any) -> None:
        keys = _payload_keys(payload)
        offending = sorted(keys & FORBIDDEN_PAYLOAD_KEYS)
        if offending:
            raise LiveExecutionForbidden(
                "الطلب يحتوي حقول تنفيذ حقيقي أو مفاتيح/توقيعات؛ TON ZERO لا يقبلها.",
                code="live_execution_forbidden",
                details={"rejected_fields": offending},
            )

    def _json_body(self, body: bytes) -> dict[str, Any]:
        if not body:
            raise ValidationError("الطلب يحتاج جسم JSON.", code="missing_body")
        if len(body) > MAX_REQUEST_BYTES:
            raise ValidationError("حجم الطلب كبير جداً.", code="request_too_large", status=413)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as error:
            raise ValidationError("جسم الطلب ليس JSON صالحاً.", code="invalid_json") from error
        if not isinstance(payload, dict):
            raise ValidationError("جسم الطلب يجب أن يكون JSON object.", code="invalid_json")
        return payload

    def _check_rate_limit(self, client_ip: str, path: str) -> None:
        normalized = path.strip("/")
        is_auth = normalized in AUTH_RATE_LIMIT_ROUTES
        per_minute = (
            max(1, self.settings.login_rate_limit_per_minute)
            if is_auth
            else self.settings.api_rate_limit_per_minute
        )
        burst = None
        key = f"{client_ip}|{'auth' if is_auth else 'api'}"
        with self._bucket_lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                if len(self._buckets) > MAX_RATE_LIMIT_BUCKETS:
                    self._buckets.clear()
                bucket = TokenBucket(per_minute, burst=burst)
                self._buckets[key] = bucket
        wait = bucket.take()
        if wait > 0:
            raise TonZeroError(
                "عدد الطلبات كبير؛ أعد المحاولة بعد لحظات.",
                code="rate_limited",
                status=429,
                details={"retry_after_seconds": round(wait, 2)},
            )

    def _origin_allowed(self, origin: str) -> bool:
        return origin.rstrip("/") in {item.rstrip("/") for item in self.settings.allowed_origins}

    def _cors_headers(self, origin: str | None) -> dict[str, str]:
        """Echo an allowlisted origin; never a wildcard, always credentialed."""
        if not origin:
            return {}
        return {
            "Access-Control-Allow-Origin": origin.rstrip("/"),
            "Access-Control-Allow-Credentials": "true",
            "Vary": "Origin",
        }

    # ----------------------------------------------------------------- responses

    def _meta_block(self, request_id: str) -> dict[str, Any]:
        return {
            "request_id": request_id,
            "server_time": int(self.clock()),
            "server_time_iso": iso(int(self.clock())),
            "version": __version__,
            "trading_mode": TRADING_MODE,
        }

    def _ok(self, data: Any, request_id: str) -> ApiResponse:
        return ApiResponse(
            status=200,
            payload={"ok": True, "data": data, "meta": self._meta_block(request_id)},
            headers=self._security_headers(),
        )

    def _error(self, error: TonZeroError, request_id: str) -> ApiResponse:
        headers = self._security_headers()
        if isinstance(error, TonZeroError) and error.code == "rate_limited":
            retry = error.details.get("retry_after_seconds")
            if retry:
                headers["Retry-After"] = str(max(1, int(float(retry))))
        return ApiResponse(
            status=error.status,
            payload={
                "ok": False,
                "error": {
                    "code": error.code,
                    "message": error.message,
                    "details": error.details,
                },
                "meta": self._meta_block(request_id),
            },
            headers=headers,
        )

    @staticmethod
    def _security_headers() -> dict[str, str]:
        return {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "X-TON-ZERO-Mode": TRADING_MODE,
        }

    @staticmethod
    def _single_query(query: Mapping[str, Any], key: str) -> str:
        value = query.get(key)
        if isinstance(value, list):
            value = value[0] if value else ""
        return str(value or "").strip()

    def _int_query(self, query: Mapping[str, Any], key: str, default: int) -> int:
        raw = self._single_query(query, key)
        if not raw:
            return default
        try:
            return max(1, min(int(raw), 200))
        except ValueError:
            return default

    # -------------------------------------------------------------------- audit

    def _audit(self, actor: str, action: str, outcome: str, target: str | None = None,
               detail: dict[str, Any] | None = None) -> None:
        try:
            self.db.audit(actor=actor, action=action, outcome=outcome, target=target,
                          detail=detail, now=int(self.clock()))
        except Exception:  # pragma: no cover - auditing must never break a request
            LOG.warning("audit write failed action=%s", action)

    def _access_log(self, request_id: str, method: str, path: str, status: int,
                    client_ip: str, started: float, note: str = "") -> None:
        ACCESS_LOG.info(json.dumps({
            "request_id": request_id,
            "method": method,
            "path": path,
            "status": status,
            "client": client_ip,
            "duration_ms": round((time.monotonic() - started) * 1000, 2),
            "note": note,
            "mode": TRADING_MODE,
        }, ensure_ascii=False))

    # ------------------------------------------------------------------- server

    def serve(self, host: str | None = None, port: int | None = None) -> None:
        api = self
        bind_host = host or self.settings.host
        bind_port = int(port if port is not None else self.settings.port)

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = f"TON-ZERO/{__version__}"
            sys_version = ""

            def do_GET(self) -> None:  # noqa: N802
                self._dispatch("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._dispatch("POST")

            def do_DELETE(self) -> None:  # noqa: N802
                self._dispatch("DELETE")

            def do_OPTIONS(self) -> None:  # noqa: N802
                self._dispatch("OPTIONS")

            def _dispatch(self, method: str) -> None:
                parsed = urlparse(self.path)
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                if length > MAX_REQUEST_BYTES:
                    self._write(ApiResponse(413, {"ok": False, "error": {
                        "code": "request_too_large", "message": "حجم الطلب كبير جداً.", "details": {}}}))
                    return
                body = self.rfile.read(length) if length > 0 else b""
                response = api.handle(
                    method,
                    parsed.path,
                    parse_qs(parsed.query, keep_blank_values=True),
                    dict(self.headers),
                    body,
                    client_ip=str(self.client_address[0]) if self.client_address else "unknown",
                )
                self._write(response)

            def _write(self, response: ApiResponse) -> None:
                payload = b"" if response.status == 204 else json.dumps(
                    response.payload, ensure_ascii=False).encode("utf-8")
                self.send_response(response.status)
                headers = dict(response.headers)
                headers.setdefault("Content-Type", "application/json; charset=utf-8")
                headers["Content-Length"] = str(len(payload))
                for key, value in headers.items():
                    if isinstance(value, (list, tuple)):
                        for item in value:
                            self.send_header(key, str(item))
                    else:
                        self.send_header(key, str(value))
                self.end_headers()
                if payload:
                    self.wfile.write(payload)

            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
                LOG.debug("http %s - %s", self.address_string(), fmt % args)

        server = ThreadingHTTPServer((bind_host, bind_port), Handler)
        server.daemon_threads = True

        def _handle_signal(signum, _frame):  # pragma: no cover - signal path
            LOG.info("shutdown signal received signum=%s", signum)
            self._stop.set()

        previous = {}
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGINT):
                previous[sig] = signal.getsignal(sig)
                signal.signal(sig, _handle_signal)

        watcher = threading.Thread(target=self._watch_shutdown, args=(server,), name="tz-shutdown", daemon=True)
        watcher.start()
        LOG.info("TON ZERO listening on %s:%s mode=%s", bind_host, bind_port, TRADING_MODE)
        try:
            server.serve_forever(poll_interval=0.4)
        finally:
            self._stop.set()
            server.server_close()
            self._audit("system", "service_stopped", "ok", detail={"host": bind_host, "port": bind_port})
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            LOG.info("TON ZERO stopped cleanly")

    def _watch_shutdown(self, server: ThreadingHTTPServer) -> None:
        self._stop.wait()
        try:
            server.shutdown()
        except Exception:  # pragma: no cover
            LOG.debug("shutdown call failed", exc_info=True)

    def stop(self) -> None:
        self._stop.set()


def build_api(settings: Settings | None = None) -> TonZeroApi:
    resolved = settings or Settings.from_env()
    database = Database(resolved.db_path)
    database.migrate()
    return TonZeroApi(resolved, db=database)


def main() -> int:  # pragma: no cover - process entry point
    settings = Settings.from_env()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    problems = settings.problems()
    if problems:
        for problem in problems:
            LOG.error("configuration problem: %s", problem)
        return 2
    api = build_api(settings)
    api.db.audit(actor="system", action="service_started", outcome="ok",
                 detail={"env": settings.env, "mode": TRADING_MODE})
    api.serve()
    return 0


__all__ = ["ApiResponse", "TonZeroApi", "build_api", "main"]
