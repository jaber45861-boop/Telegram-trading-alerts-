"""Offline HTTP-level harness for the independent auth tests.

The harness keeps a cookie jar (like a browser), echoes the readable CSRF cookie
as ``X-CSRF-Token`` on state-changing calls, and never touches the network.
Google verification is injected through ``google_transport``.
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable, Mapping

from ton_zero.api.oauth import GoogleVerifier
from ton_zero.api.server import TonZeroApi
from ton_zero.api.strategy_server import StrategyApi
from ton_zero.config import Settings
from ton_zero.market.service import MarketService
from ton_zero.storage import Database

from .helpers import FakeProvider, make_settings, temp_db_path

ORIGIN = "https://market-tasks.com"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def parse_set_cookie(header: str) -> tuple[str, str]:
    pair = str(header).split(";", 1)[0]
    name, _, value = pair.partition("=")
    return name.strip(), value


class AuthHarness:
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        api_cls=TonZeroApi,
        snapshots: list | None = None,
        google_transport: Callable[[str, float], bytes] | None = None,
        clock: Callable[[], float] = time.time,
        **api_kwargs: Any,
    ) -> None:
        self.clock = clock
        self.settings = settings or make_settings(temp_db_path())
        self.db = Database(self.settings.db_path)
        self.db.migrate()
        self.cookies: dict[str, str] = {}
        self.google = GoogleVerifier(
            self.settings.google_client_id,
            transport=google_transport,
            clock=clock,
            library_verify=None,
        ) if google_transport is not None else None
        kwargs: dict[str, Any] = {"db": self.db, "clock": clock, **api_kwargs}
        if google_transport is not None:
            kwargs["google"] = self.google
        if snapshots is not None:
            kwargs["market"] = MarketService([FakeProvider(snapshots)])
        self.api = api_cls(self.settings, **kwargs)

    # ------------------------------------------------------------------ requests

    @property
    def csrf(self) -> str:
        return self.cookies.get("tz_csrf", "")

    def cookie_header(self) -> str:
        return "; ".join(f"{name}={value}" for name, value in self.cookies.items())

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        headers: Mapping[str, str] | None = None,
        csrf: bool = True,
        send_cookies: bool = True,
        client_ip: str = "127.0.0.1",
        origin: str | None = ORIGIN,
    ):
        merged = {str(key): str(value) for key, value in (headers or {}).items()}
        if origin is not None:
            merged.setdefault("origin", origin)
        if send_cookies and self.cookies:
            merged.setdefault("cookie", self.cookie_header())
        if csrf and method.upper() not in SAFE_METHODS and self.csrf:
            merged.setdefault("x-csrf-token", self.csrf)
        payload = b"" if body is None else json.dumps(body).encode("utf-8")
        response = self.api.handle(method, path, {}, merged, payload, client_ip)
        self._absorb_cookies(response)
        return response

    def _absorb_cookies(self, response) -> None:
        raw = response.headers.get("Set-Cookie")
        if not raw:
            return
        values = raw if isinstance(raw, (list, tuple)) else [raw]
        for header in values:
            name, value = parse_set_cookie(header)
            if not name:
                continue
            if value == "" or "Max-Age=0" in header:
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = value

    # ------------------------------------------------------------------ helpers

    def register(self, email: str = "user@example.com", password: str = "longpassword1", **kwargs):
        return self.request(
            "POST", "/api/v1/auth/register", {"email": email, "password": password}, **kwargs
        )

    def login(self, email: str = "user@example.com", password: str = "longpassword1", **kwargs):
        return self.request(
            "POST", "/api/v1/auth/login", {"email": email, "password": password}, **kwargs
        )

    def logout(self, **kwargs):
        return self.request("POST", "/api/v1/auth/logout", {}, **kwargs)

    def me(self, **kwargs):
        return self.request("GET", "/api/v1/auth/me", **kwargs)

    def google_login(self, credential: str = "header.payload.signature", **kwargs):
        return self.request("POST", "/api/v1/auth/google", {"credential": credential}, **kwargs)


class StrategyHarness(AuthHarness):
    """Auth harness wired to the strategy routes (signals + watchlist)."""

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("api_cls", StrategyApi)
        kwargs.setdefault("signals_rate_limit", 6000)
        kwargs.setdefault("watchlist_limit", 25)
        super().__init__(**kwargs)
