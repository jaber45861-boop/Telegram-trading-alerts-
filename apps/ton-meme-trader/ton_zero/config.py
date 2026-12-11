"""Environment configuration.

Secrets are read once from the environment and never echoed: ``redacted()`` is
what the service logs and what ``GET /api/v1/meta`` may expose.

Authentication is now independent of Telegram: email/password plus Google
Identity Services. Telegram bot credentials are no longer read at all.

Configuration fails closed: ``TON_ZERO_ENV`` and ``TON_ZERO_SESSION_SECRET``
are required in *every* environment, and an unset or unknown environment is a
configuration problem rather than an implicit ``development``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .limits import RiskLimits
from .money import dec

DEFAULT_ORIGINS = ("https://market-tasks.com", "https://www.market-tasks.com")
#: Only these values are accepted for ``TON_ZERO_ENV``. Anything else (a typo,
#: an alias such as ``prod``, a trailing space) is a startup error.
VALID_ENVS = ("development", "test", "production")
#: ``TON_ZERO_SIGNUP=closed`` refuses every public signup. Empty means "open
#: outside production"; production is always closed, so ``open`` there is a
#: configuration problem rather than a silently ignored value.
VALID_SIGNUP_MODES = ("", "closed", "open")
MIN_SECRET_LENGTH = 32


@dataclass(frozen=True)
class Settings:
    #: Always taken from ``TON_ZERO_ENV``; never defaulted to ``development``.
    env: str = ""
    #: ``TON_ZERO_SIGNUP``; see :attr:`signup_allowed`.
    signup: str = ""
    host: str = "127.0.0.1"
    port: int = 8787
    db_path: Path = Path("./ton_zero_data/ton_zero.sqlite3")
    allowed_origins: tuple[str, ...] = DEFAULT_ORIGINS
    session_secret: str = ""
    session_ttl_seconds: int = 43200
    #: Cookies are always HttpOnly + SameSite=Lax; ``Secure`` is on in
    #: production and can be forced in development for HTTPS tunnels.
    cookie_secure: bool = False
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = ""
    login_rate_limit_per_minute: int = 60
    login_max_failures_per_window: int = 8
    login_failure_window_seconds: int = 900
    paper_start_balance: Decimal = Decimal("1000")
    fee_bps: int = 30
    slippage_bps: int = 100
    provider_timeout_seconds: float = 8.0
    provider_max_retries: int = 2
    provider_cache_ttl_seconds: int = 20
    provider_rate_limit_per_minute: int = 60
    api_rate_limit_per_minute: int = 120
    log_level: str = "INFO"
    limits: RiskLimits = field(default_factory=RiskLimits.from_env)

    # ------------------------------------------------------------------ helpers

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def signup_allowed(self) -> bool:
        """Public signup switch: permanently closed in production.

        Accounts in production are created with ``python3 -m ton_zero.admin``.
        Outside production the default is open so the suite and local
        development keep working; ``TON_ZERO_SIGNUP=closed`` closes it there
        too, which lets tests exercise the production behaviour.
        """
        if self.is_production:
            return False
        return self.signup != "closed"

    @property
    def secure_cookies(self) -> bool:
        """Production cookies are always Secure, regardless of the env flag.

        ``TON_ZERO_COOKIE_SECURE=0`` can only *add* ``Secure`` outside
        production; it can never remove it here.
        """
        return self.is_production or bool(self.cookie_secure)

    def redacted(self) -> dict[str, object]:
        return {
            "env": self.env,
            "host": self.host,
            "port": self.port,
            "allowed_origins": list(self.allowed_origins),
            "session_ttl_seconds": self.session_ttl_seconds,
            "session_secret_configured": bool(self.session_secret),
            "cookie_secure": self.secure_cookies,
            "auth": {
                "providers": ["password", "google"],
                "telegram": "removed",
                "google_client_id_configured": bool(self.google_client_id),
                "google_client_secret_configured": bool(self.google_client_secret),
            },
            "paper_start_balance": str(self.paper_start_balance),
            "fee_bps": self.fee_bps,
            "slippage_bps": self.slippage_bps,
            "provider": {
                "name": "dexscreener",
                "timeout_seconds": self.provider_timeout_seconds,
                "max_retries": self.provider_max_retries,
                "cache_ttl_seconds": self.provider_cache_ttl_seconds,
                "rate_limit_per_minute": self.provider_rate_limit_per_minute,
            },
            "limits": self.limits.as_dict(),
        }

    def problems(self) -> list[str]:
        """Configuration problems that must block startup (fail closed)."""
        issues: list[str] = []
        if not self.env:
            issues.append(
                "TON_ZERO_ENV is required and must be one of " + ", ".join(VALID_ENVS)
            )
        elif self.env not in VALID_ENVS:
            issues.append(
                f"TON_ZERO_ENV must be one of {', '.join(VALID_ENVS)} "
                f"(got {self.env!r})"
            )
        if self.signup not in VALID_SIGNUP_MODES:
            issues.append(
                "TON_ZERO_SIGNUP must be 'closed' or 'open' "
                f"(got {self.signup!r})"
            )
        elif self.is_production and self.signup == "open":
            issues.append(
                "TON_ZERO_SIGNUP=open is not allowed in production; "
                "accounts are created with the operator CLI"
            )
        if not (0 < self.port < 65536):
            issues.append("TON_ZERO_PORT must be a valid TCP port")
        secret_bytes = len(self.session_secret.encode("utf-8"))
        if not self.session_secret:
            issues.append(
                "TON_ZERO_SESSION_SECRET is required in every environment "
                f"(at least {MIN_SECRET_LENGTH} bytes)"
            )
        elif secret_bytes < MIN_SECRET_LENGTH:
            issues.append(
                f"TON_ZERO_SESSION_SECRET must be at least {MIN_SECRET_LENGTH} bytes "
                f"(got {secret_bytes})"
            )
        if self.is_production:
            if not self.allowed_origins:
                issues.append("TON_ZERO_ALLOWED_ORIGINS must list the production origin")
            if any("localhost" in origin or "127.0.0.1" in origin for origin in self.allowed_origins):
                issues.append("localhost origins are not allowed in production")
            if any(origin.startswith("http://") for origin in self.allowed_origins):
                issues.append("production origins must use https://")
        if not (0 <= self.fee_bps <= 2000):
            issues.append("TON_ZERO_FEE_BPS must be within 0..2000")
        if self.paper_start_balance <= dec("0"):
            issues.append("TON_ZERO_PAPER_BALANCE must be > 0")
        if self.google_client_secret and not self.google_client_id:
            issues.append("TON_ZERO_GOOGLE_CLIENT_ID is required when a client secret is set")
        issues.extend(self.limits.validate())
        return issues

    # ------------------------------------------------------------------ factory

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Settings":
        source = dict(os.environ) if env is None else env

        origins_raw = source.get("TON_ZERO_ALLOWED_ORIGINS", ",".join(DEFAULT_ORIGINS))
        origins = tuple(
            origin.strip().rstrip("/")
            for origin in origins_raw.split(",")
            if origin.strip()
        )

        def _int(name: str, default: int) -> int:
            try:
                return int(source.get(name, str(default)) or default)
            except ValueError:
                return default

        def _float(name: str, default: float) -> float:
            try:
                return float(source.get(name, str(default)) or default)
            except ValueError:
                return default

        def _flag(name: str) -> bool:
            return (source.get(name, "") or "").strip().lower() in {"1", "true", "yes", "on"}

        return cls(
            # No default: an unset or unknown environment must fail closed.
            env=(source.get("TON_ZERO_ENV", "") or "").strip().lower(),
            signup=(source.get("TON_ZERO_SIGNUP", "") or "").strip().lower(),
            host=(source.get("TON_ZERO_HOST", "127.0.0.1") or "127.0.0.1").strip(),
            # Hosting platforms inject PORT; TON_ZERO_PORT still wins when set.
            port=_int("TON_ZERO_PORT", _int("PORT", 8787)),
            db_path=Path(source.get("TON_ZERO_DB", "./ton_zero_data/ton_zero.sqlite3")),
            allowed_origins=origins,
            session_secret=(source.get("TON_ZERO_SESSION_SECRET", "") or "").strip(),
            session_ttl_seconds=_int("TON_ZERO_SESSION_TTL", 43200),
            cookie_secure=_flag("TON_ZERO_COOKIE_SECURE"),
            google_client_id=(source.get("TON_ZERO_GOOGLE_CLIENT_ID", "") or "").strip(),
            google_client_secret=(source.get("TON_ZERO_GOOGLE_CLIENT_SECRET", "") or "").strip(),
            google_redirect_uri=(source.get("TON_ZERO_GOOGLE_REDIRECT_URI", "") or "").strip(),
            login_rate_limit_per_minute=_int("TON_ZERO_LOGIN_RATE_LIMIT", 60),
            login_max_failures_per_window=_int("TON_ZERO_LOGIN_MAX_FAILURES", 8),
            login_failure_window_seconds=_int("TON_ZERO_LOGIN_FAILURE_WINDOW", 900),
            paper_start_balance=dec(source.get("TON_ZERO_PAPER_BALANCE"), Decimal("1000")),
            fee_bps=_int("TON_ZERO_FEE_BPS", 30),
            slippage_bps=_int("TON_ZERO_SLIPPAGE_BPS", 100),
            provider_timeout_seconds=_float("TON_ZERO_PROVIDER_TIMEOUT", 8.0),
            provider_max_retries=_int("TON_ZERO_PROVIDER_RETRIES", 2),
            provider_cache_ttl_seconds=_int("TON_ZERO_CACHE_TTL", 20),
            provider_rate_limit_per_minute=_int("TON_ZERO_PROVIDER_RATE_LIMIT", 60),
            api_rate_limit_per_minute=_int("TON_ZERO_API_RATE_LIMIT", 120),
            log_level=(source.get("LOG_LEVEL", "INFO") or "INFO").upper(),
            limits=RiskLimits.from_env(source),
        )
