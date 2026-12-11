"""Versioned strategy router for TON ZERO (signals + watchlist).

Why a new module instead of editing the existing server
-------------------------------------------------------
``ton_zero/api/server.py`` resolves routes from an overridable method
(``_build_routes``) and an overridable resolver (``_resolve``), so this module
subclasses ``TonZeroApi`` and adds routes without modifying a single existing
file. Everything else — session verification, CORS allowlist, IP throttling,
audit log, security headers, JSON envelope — is inherited unchanged.

Minimal integration point (requires human approval, not done here)
------------------------------------------------------------------
``ton_zero/__main__.py`` currently starts the base API. To expose these routes
from the existing process entry point, that one import would have to change to
``ton_zero.api.strategy_server``. Until then, run:

    python3 -m ton_zero.api.strategy_server

Routes added
------------
GET    /api/v1/signals
GET    /api/v1/signals/{signal_id}
GET    /api/v1/watchlist
POST   /api/v1/watchlist
DELETE /api/v1/watchlist/{token_address}
"""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Callable, Mapping
from urllib.parse import unquote

from .. import TRADING_MODE, __version__
from ..config import Settings
from ..errors import NotFoundError, TonZeroError, ValidationError
from ..market.ratelimit import TokenBucket
from ..market.service import MarketService
from ..paper.engine import PaperEngine
from ..risk.engine import RiskEngine
from ..signals.history import ObservationHistory
from ..signals.models import (
    DEFAULT_REFRESH_TOKENS,
    DEFAULT_SIGNAL_TTL_SECONDS,
    DEFAULT_WATCHLIST_LIMIT,
)
from ..signals.service import SignalService
from ..signals.store import SignalStore
from ..storage import Database
from ..strategies.engine import StrategyEngine
from .server import ApiResponse, TonZeroApi

LOG = logging.getLogger("ton_zero.api.strategy")

SIGNAL_ID_PATTERN = re.compile(r"^/api/v1/signals/(?P<signal_id>[A-Za-z0-9_\-]{4,80})$")
WATCHLIST_PATTERN = re.compile(r"^/api/v1/watchlist/(?P<token_address>[^/]{10,130})$")

WATCHLIST_FIELDS = frozenset({"address"})
VALID_STATUSES = frozenset({"ACTIVE", "EXPIRED"})
DEFAULT_SIGNALS_RATE_LIMIT = 60
MAX_USER_BUCKETS = 10_000


class StrategyApi(TonZeroApi):
    """Base API plus the strategy signal and watchlist endpoints."""

    def __init__(
        self,
        settings: Settings,
        *,
        db: Database | None = None,
        market: MarketService | None = None,
        risk: RiskEngine | None = None,
        paper: PaperEngine | None = None,
        signer=None,
        clock=time.time,
        store: SignalStore | None = None,
        service: SignalService | None = None,
        history: ObservationHistory | None = None,
        watchlist_limit: int = DEFAULT_WATCHLIST_LIMIT,
        refresh_tokens: int = DEFAULT_REFRESH_TOKENS,
        signals_rate_limit: int = DEFAULT_SIGNALS_RATE_LIMIT,
        ttl_seconds: int = DEFAULT_SIGNAL_TTL_SECONDS,
    ) -> None:
        super().__init__(
            settings, db=db, market=market, risk=risk, paper=paper, signer=signer, clock=clock
        )
        self.store = store or SignalStore(self.db)
        self.store.migrate()
        self.history = history or ObservationHistory()
        self.service = service or SignalService(
            store=self.store,
            market=self.market,
            risk=self.risk,
            strategies=StrategyEngine(),
            paper=self.paper,
            limits=settings.limits,
            history=self.history,
            ttl_seconds=ttl_seconds,
            clock=clock,
        )
        self.watchlist_limit = max(1, int(watchlist_limit))
        self.refresh_tokens = max(1, int(refresh_tokens))
        self.signals_rate_limit = max(1, int(signals_rate_limit))
        self._user_buckets: dict[str, TokenBucket] = {}
        self._user_bucket_lock = threading.Lock()

    # ------------------------------------------------------------------ routing

    def _build_routes(self) -> dict[tuple[str, str], Callable[..., ApiResponse]]:
        routes = dict(super()._build_routes())
        routes[("GET", "/api/v1/signals")] = self._signals_list
        routes[("GET", "/api/v1/watchlist")] = self._watchlist_list
        routes[("POST", "/api/v1/watchlist")] = self._watchlist_add
        return routes

    def _resolve(
        self, method: str, path: str
    ) -> Callable[[str, Mapping[str, Any], Mapping[str, str], bytes, str], ApiResponse] | None:
        handler = super()._resolve(method, path)
        if handler is not None:
            return handler
        normalized = "/" + str(path or "").strip("/")
        patterns: list[tuple[re.Pattern[str], str, Callable[..., ApiResponse]]] = [
            (SIGNAL_ID_PATTERN, "GET", self._signal_detail),
            (WATCHLIST_PATTERN, "DELETE", self._watchlist_remove),
        ]
        for pattern, verb, target in patterns:
            if verb != method.upper():
                continue
            match = pattern.fullmatch(normalized)
            if match is None:
                continue
            params = {name: unquote(value) for name, value in match.groupdict().items()}
            return self._bind_path(target, params)
        return None

    @staticmethod
    def _bind_path(
        handler: Callable[..., ApiResponse], params: dict[str, str]
    ) -> Callable[[str, Mapping[str, Any], Mapping[str, str], bytes, str], ApiResponse]:
        """Bind path parameters without mutating shared request state."""

        def route(request_id, query, headers, body, client_ip) -> ApiResponse:
            merged = dict(query or {})
            merged["_path_params"] = params
            return handler(request_id, merged, headers, body, client_ip)

        return route

    # ----------------------------------------------------------------- handlers

    def _signals_list(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        session = self._require_session(headers)
        self._throttle_user(session.user_id)
        now = int(self.clock())
        refresh_flag = self._flag(query, "refresh")

        refresh_summary = None
        if refresh_flag:
            if not self.service.list_watchlist(session.user_id):
                raise ValidationError(
                    "قائمة المتابعة فارغة؛ أضف عملة قبل طلب التوليد الفوري.",
                    code="empty_watchlist",
                )
            outcome = self.service.refresh_user(
                session.user_id, max_tokens=self.refresh_tokens, now=now
            )
            refresh_summary = {
                "tokens_scanned": outcome["tokens_scanned"],
                "created_count": outcome["created_count"],
                "duplicates": outcome["duplicates"],
                "skipped_summary": outcome["skipped_summary"],
                "errors": outcome["errors"],
            }

        address = self._single_query(query, "address") or None
        status = self._single_query(query, "status") or None
        if status is not None:
            status = status.upper()
            if status not in VALID_STATUSES:
                raise ValidationError(
                    "status يقبل ACTIVE أو EXPIRED فقط.", code="invalid_status"
                )
        items = self.service.list_signals(
            session.user_id,
            limit=self._int_query(query, "limit", 50),
            address=address,
            status=status,
            now=now,
        )
        self._audit(
            session.user_id,
            "signals_listed",
            "allowed",
            detail={"count": len(items), "refresh": refresh_flag, "status": status},
        )
        return self._ok(
            {
                "items": items,
                "count": len(items),
                "refresh": refresh_summary,
                "server_time": now,
                "execution": "paper_only",
                "live_execution": "disabled",
            },
            request_id,
        )

    def _signal_detail(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        session = self._require_session(headers)
        self._throttle_user(session.user_id)
        signal_id = self._path_param(query, "signal_id")
        if not signal_id:
            raise ValidationError("signal_id مطلوب.", code="missing_signal_id")
        payload = self.service.get_signal(session.user_id, signal_id, now=int(self.clock()))
        self._audit(session.user_id, "signal_viewed", "allowed", target=signal_id)
        return self._ok(payload, request_id)

    def _watchlist_list(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        session = self._require_session(headers)
        self._throttle_user(session.user_id)
        items = self.service.list_watchlist(session.user_id)
        return self._ok(
            {
                "items": items,
                "count": len(items),
                "limit": self.watchlist_limit,
                "execution": "paper_only",
            },
            request_id,
        )

    def _watchlist_add(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        session = self._require_session(headers)
        self._throttle_user(session.user_id)
        payload = self._json_body(body)
        # Rejects wallet identifiers, BOCs, keys and signatures outright.
        self._assert_paper_payload(payload)
        unknown = set(payload) - WATCHLIST_FIELDS
        if unknown:
            raise ValidationError(
                "حقول غير مدعومة في طلب قائمة المتابعة.",
                code="unknown_field",
                details={"fields": sorted(unknown)},
            )
        address = str(payload.get("address") or "").strip()
        if not address:
            raise ValidationError("أرسل عنوان Jetton في address.", code="missing_address")

        result = self.service.add_watchlist(
            session.user_id, address, limit=self.watchlist_limit
        )
        if result["created"]:
            self._audit(
                session.user_id,
                "watchlist_added",
                "allowed",
                target=result["item"]["token_key"],
                detail={"symbol": result["item"].get("symbol")},
            )
        return self._ok(
            {
                **result,
                "count": self.store.watchlist_count(session.user_id),
                "limit": self.watchlist_limit,
                "execution": "paper_only",
            },
            request_id,
        )

    def _watchlist_remove(self, request_id, query, headers, body, client_ip) -> ApiResponse:
        session = self._require_session(headers)
        self._throttle_user(session.user_id)
        address = self._path_param(query, "token_address")
        if not address:
            raise ValidationError("عنوان العملة مطلوب في المسار.", code="missing_address")
        removed = self.service.remove_watchlist(session.user_id, address)
        if not removed:
            raise NotFoundError(
                "العملة غير موجودة في قائمة المتابعة.", code="watchlist_entry_not_found"
            )
        self._audit(session.user_id, "watchlist_removed", "allowed", target=address[:12])
        return self._ok(
            {
                "removed": True,
                "count": self.store.watchlist_count(session.user_id),
                "limit": self.watchlist_limit,
            },
            request_id,
        )


    def _health_readiness(self, request_id: str, query, headers, body, client_ip) -> ApiResponse:
        response = super()._health_readiness(request_id, query, headers, body, client_ip)
        if response.status != 200:
            return response
        data: dict[str, Any] = dict(response.payload["data"])
        data["strategies"] = {"count": len(self.service.strategies.strategies)}
        data["signals"] = {
            "store_schema_version": self.store.schema_version(),
            "ttl_seconds": self.service.ttl_seconds,
        }
        data["scheduler"] = {"last_run": self.store.last_run()}
        return ApiResponse(
            status=response.status,
            payload={**response.payload, "data": data},
            headers=response.headers,
        )

    def _meta(self, request_id: str, query, headers, body, client_ip) -> ApiResponse:
        response = super()._meta(request_id, query, headers, body, client_ip)
        if response.status != 200:
            return response
        data = dict(response.payload["data"])
        data["strategies"] = self.service.strategies.catalog()
        data["signal_contract"] = {
            "ttl_seconds": self.service.ttl_seconds,
            "strategy_version": self.service.strategy_version,
            "execution": TRADING_MODE,
        }
        data["watchlist"] = {"limit": self.watchlist_limit}
        return ApiResponse(
            status=response.status,
            payload={**response.payload, "data": data},
            headers=response.headers,
        )

    # ------------------------------------------------------------------ helpers

    def _throttle_user(self, user_id: str) -> None:  # noqa: C901
        with self._user_bucket_lock:
            bucket = self._user_buckets.get(user_id)
            if bucket is None:
                if len(self._user_buckets) > MAX_USER_BUCKETS:
                    self._user_buckets.clear()
                bucket = TokenBucket(
                    self.signals_rate_limit, burst=max(1, min(self.signals_rate_limit, 10))
                )
                self._user_buckets[user_id] = bucket
        wait = bucket.take()
        if wait > 0:
            raise TonZeroError(
                "عدد طلبات الإشارات كبير؛ أعد المحاولة بعد لحظات.",
                code="rate_limited",
                status=429,
                details={"retry_after_seconds": round(wait, 2), "scope": "user"},
            )

    @staticmethod
    def _path_param(query: Mapping[str, Any], name: str) -> str:
        params = query.get("_path_params") or {}
        if not isinstance(params, Mapping):
            return ""
        return str(params.get(name) or "").strip()

    @staticmethod
    def _flag(query: Mapping[str, Any], name: str) -> bool:
        value = query.get(name)
        if isinstance(value, list):
            value = value[0] if value else ""
        return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def build_strategy_api(settings: Settings | None = None) -> StrategyApi:
    resolved = settings or Settings.from_env()
    database = Database(resolved.db_path)
    database.migrate()
    api = StrategyApi(resolved, db=database)
    api.store.migrate()
    return api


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
    api = build_strategy_api(settings)
    api.db.audit(
        actor="system",
        action="strategy_service_started",
        outcome="ok",
        detail={"env": settings.env, "mode": TRADING_MODE, "version": __version__},
    )
    api.serve()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = ["StrategyApi", "build_strategy_api", "main"]
