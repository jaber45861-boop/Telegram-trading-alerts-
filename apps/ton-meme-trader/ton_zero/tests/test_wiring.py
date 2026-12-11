"""Tests for the two approved entry-point wirings (phase 5).

Scope
-----
These tests assert *wiring* only; strategy, API and scheduler behaviour already
have their own suites:

* ``python3 -m ton_zero`` must serve the strategy router (not the base one).
* ``python3 -m ton_zero.agent`` must build ``RateAwareMarketService`` so a
  provider 429 stays visible as ``kind="rate_limited"``.
"""

from __future__ import annotations

import importlib
import json
import socket
import threading
import time
import unittest
import urllib.error
import urllib.request

from ton_zero.agent.config import SchedulerConfig
from ton_zero.agent.market import RateAwareMarketService
from ton_zero.api import strategy_server
from ton_zero.api.auth import Identity
from ton_zero.api.strategy_server import StrategyApi, build_strategy_api
from ton_zero.errors import ProviderError
from ton_zero.market.service import MarketService
from ton_zero.storage import Database

from .helpers import (
    FakeProvider,
    TOKEN_ADDRESS,
    make_settings,
    make_snapshot,
    temp_db_path,
)


class PackageEntryPointTests(unittest.TestCase):
    def test_package_entry_point_uses_strategy_router(self):
        module = importlib.import_module("ton_zero.__main__")
        self.assertIs(module.main, strategy_server.main)

    def test_strategy_router_exposes_signals_and_watchlist_routes(self):
        api = build_strategy_api(make_settings(temp_db_path()))
        routes = api._build_routes()

        for route in (
            ("GET", "/api/v1/signals"),
            ("GET", "/api/v1/watchlist"),
            ("POST", "/api/v1/watchlist"),
        ):
            self.assertIn(route, routes)
        self.assertIsNotNone(api._resolve("GET", "/api/v1/signals/sig_abcdef012345"))
        self.assertIsNotNone(api._resolve("DELETE", f"/api/v1/watchlist/{TOKEN_ADDRESS}"))

    def test_preflight_allows_watchlist_delete(self):
        """The dashboard removes a watched token with a cross-origin DELETE."""
        api = build_strategy_api(make_settings(temp_db_path()))
        response = api.handle(
            "OPTIONS",
            f"/api/v1/watchlist/{TOKEN_ADDRESS}",
            {},
            {
                "Origin": "https://market-tasks.com",
                "Access-Control-Request-Method": "DELETE",
            },
            b"",
        )

        self.assertEqual(response.status, 204)
        methods = response.headers["Access-Control-Allow-Methods"]
        self.assertIn("DELETE", [item.strip() for item in methods.split(",")])

    def test_strategy_router_keeps_inherited_routes(self):
        api = build_strategy_api(make_settings(temp_db_path()))
        routes = api._build_routes()

        for route in (
            ("GET", "/health"),
            ("GET", "/api/v1/health"),
            ("GET", "/api/v1/meta"),
            ("POST", "/api/v1/auth/register"),
            ("POST", "/api/v1/auth/login"),
            ("POST", "/api/v1/auth/logout"),
            ("GET", "/api/v1/auth/me"),
            ("GET", "/api/v1/auth/csrf"),
            ("POST", "/api/v1/auth/google"),
            ("GET", "/api/v1/analyze"),
            ("POST", "/api/v1/paper/orders"),
        ):
            self.assertIn(route, routes)


class AgentEntryPointTests(unittest.TestCase):
    def _scheduler(self):
        from ton_zero.agent.__main__ import build_scheduler

        settings = make_settings(temp_db_path())
        return build_scheduler(settings, SchedulerConfig())

    def test_agent_builds_rate_aware_market_service(self):
        scheduler = self._scheduler()
        self.assertIsInstance(scheduler.service.market, RateAwareMarketService)

    def test_provider_429_reaches_the_scheduler_as_rate_limited(self):
        scheduler = self._scheduler()
        scheduler.service.market.providers = (
            FakeProvider(
                error=ProviderError("429", kind="rate_limited", provider="fake", status=429)
            ),
        )

        with self.assertRaises(ProviderError) as caught:
            scheduler.service.fetch_snapshot(TOKEN_ADDRESS)
        self.assertEqual(caught.exception.kind, "rate_limited")

    def test_base_market_service_would_hide_the_rate_limit(self):
        """Control case: proves the adapter changes behaviour, not just its type."""
        provider = FakeProvider(
            error=ProviderError("429", kind="rate_limited", provider="fake", status=429)
        )
        with self.assertRaises(ProviderError) as caught:
            MarketService([provider]).get_snapshot(TOKEN_ADDRESS)
        self.assertEqual(caught.exception.kind, "unavailable")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class HttpDeleteTests(unittest.TestCase):
    """The DELETE route must work through the real ``serve()`` HTTP handler.

    Calling ``api.handle()`` directly bypasses method dispatch, which is how the
    missing ``do_DELETE`` survived the unit suite; these tests use a socket.
    """

    ORIGIN = "https://market-tasks.com"

    def setUp(self) -> None:
        port = _free_port()
        self.settings = make_settings(
            temp_db_path(),
            TON_ZERO_PORT=str(port),
            TON_ZERO_API_RATE_LIMIT="6000",
        )
        database = Database(self.settings.db_path)
        database.migrate()
        self.api = StrategyApi(
            self.settings,
            db=database,
            market=MarketService(
                [
                    FakeProvider(
                        [make_snapshot(address=TOKEN_ADDRESS, observed_at=int(time.time()))]
                    )
                ]
            ),
            clock=time.time,
            signals_rate_limit=6000,
        )
        self.base = f"http://127.0.0.1:{port}"
        self.thread = threading.Thread(target=self.api.serve, name="tz-http-test", daemon=True)
        self.thread.start()
        self.addCleanup(self._shutdown)
        self.assertTrue(self._wait_ready(), "API did not start")

        self.owner = self.api.signer.mint(Identity(user_id="usr_owner", source="test")).token
        self.other = self.api.signer.mint(Identity(user_id="usr_other", source="test")).token

    def _shutdown(self) -> None:
        self.api.stop()
        self.thread.join(timeout=5)

    def _wait_ready(self) -> bool:
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"{self.base}/health", timeout=0.5) as response:
                    if response.status == 200:
                        return True
            except Exception:  # noqa: BLE001 - server not up yet
                time.sleep(0.05)
        return False

    def _request(self, method: str, path: str, *, body=None, token: str | None = None,
                 headers=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request_headers = {"Origin": self.ORIGIN}
        request_headers.update(headers or {})
        if token:
            request_headers["Authorization"] = f"Bearer {token}"
        if data is not None:
            request_headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            f"{self.base}{path}", data=data, headers=request_headers, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                payload = json.loads(response.read() or b"{}")
                return response.status, dict(response.headers), payload
        except urllib.error.HTTPError as error:
            payload = json.loads(error.read() or b"{}")
            return error.code, dict(error.headers), payload

    def test_preflight_advertises_delete_and_cors(self):
        status, headers, _ = self._request(
            "OPTIONS",
            f"/api/v1/watchlist/{TOKEN_ADDRESS}",
            headers={"Access-Control-Request-Method": "DELETE"},
        )

        self.assertEqual(status, 204)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), self.ORIGIN)
        methods = [item.strip() for item in headers.get("Access-Control-Allow-Methods", "").split(",")]
        self.assertIn("DELETE", methods)
        self.assertIn("GET", methods)
        self.assertIn("POST", methods)
        self.assertIn("Authorization", headers.get("Access-Control-Allow-Headers", ""))

    def test_delete_requires_a_session(self):
        status, headers, payload = self._request(
            "DELETE", f"/api/v1/watchlist/{TOKEN_ADDRESS}"
        )

        self.assertEqual(status, 401)
        self.assertEqual(payload["error"]["code"], "missing_session")
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), self.ORIGIN)

    def test_delete_is_user_scoped_over_http(self):
        status, _, payload = self._request(
            "POST", "/api/v1/watchlist", body={"address": TOKEN_ADDRESS}, token=self.owner
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["data"]["created"])

        status, _, payload = self._request(
            "DELETE", f"/api/v1/watchlist/{TOKEN_ADDRESS}", token=self.other
        )
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"]["code"], "watchlist_entry_not_found")

        _, _, payload = self._request("GET", "/api/v1/watchlist", token=self.owner)
        self.assertEqual(payload["data"]["count"], 1)

        status, _, payload = self._request(
            "DELETE", f"/api/v1/watchlist/{TOKEN_ADDRESS}", token=self.owner
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["data"]["removed"])

        status, _, payload = self._request(
            "DELETE", f"/api/v1/watchlist/{TOKEN_ADDRESS}", token=self.owner
        )
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"]["code"], "watchlist_entry_not_found")

    def test_live_execution_stays_disabled_over_http(self):
        status, headers, payload = self._request("GET", "/api/v1/meta", token=self.owner)
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["live_execution"], "disabled")
        self.assertEqual(payload["data"]["mode"], "paper_only")
        self.assertEqual(headers.get("X-TON-ZERO-Mode"), "paper_only")

        status, _, payload = self._request(
            "POST",
            "/api/v1/paper/orders",
            body={
                "mode": "live",
                "address": TOKEN_ADDRESS,
                "side": "buy",
                "usd_amount": "1",
            },
            token=self.owner,
        )
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "live_execution_forbidden")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
