"""Signal generation and watchlist orchestration.

This is the single place that turns a market snapshot into stored, user-scoped
signals. Both the HTTP API (on-demand refresh) and the independent scheduler use
it, so the rules cannot drift between processes.

Security invariants
-------------------
* ``user_id`` is always supplied by the caller from a verified session; nothing
  here reads it from a request body or header.
* A watchlist entry is only stored after the address parses as a TON address and
  the market layer confirms a TON pair exists, so non-TON pairs are rejected.
* Signals are only generated from fresh, complete snapshots; anything else is
  reported as a skip instead of being filled with guesses.
"""

from __future__ import annotations

import secrets
import time
from decimal import Decimal
from typing import Any, Iterable, Sequence

from ..errors import NotFoundError, ProviderError, TonZeroError, ValidationError
from ..limits import RiskLimits
from ..market.models import PairSnapshot
from ..market.service import MarketService
from ..money import ZERO, dec, money_str
from ..paper.engine import PaperEngine
from ..risk.engine import RiskAssessment, RiskEngine
from ..strategies.engine import StrategyEngine, build_context
from ..strategies.models import BLOCKING_STATUSES, Signal
from ..strategies.sizing import size_for_signal
from ..ton import parse_ton_address
from .history import ObservationHistory
from .models import (
    DEFAULT_REFRESH_TOKENS,
    DEFAULT_SIGNAL_TTL_SECONDS,
    MAX_SIGNALS_PER_TOKEN,
    STRATEGY_VERSION,
    MarketGate,
    build_signal_payload,
    check_market,
    dedupe_key,
    summarise_reasons,
)
from .store import SignalStore


class SignalService:
    def __init__(
        self,
        *,
        store: SignalStore,
        market: MarketService,
        risk: RiskEngine,
        strategies: StrategyEngine,
        paper: PaperEngine,
        limits: RiskLimits,
        history: ObservationHistory | None = None,
        ttl_seconds: int = DEFAULT_SIGNAL_TTL_SECONDS,
        max_signals_per_token: int = MAX_SIGNALS_PER_TOKEN,
        strategy_version: str = STRATEGY_VERSION,
        clock=time.time,
    ) -> None:
        self.store = store
        self.market = market
        self.risk = risk
        self.strategies = strategies
        self.paper = paper
        self.limits = limits
        self.history = history or ObservationHistory()
        self.ttl_seconds = max(60, int(ttl_seconds))
        self.max_signals_per_token = max(1, int(max_signals_per_token))
        self.strategy_version = strategy_version
        self.clock = clock

    # ------------------------------------------------------------------ market

    def fetch_snapshot(self, address: str) -> PairSnapshot:
        return self.market.get_snapshot(address)

    # ---------------------------------------------------------------- watchlist

    def add_watchlist(self, user_id: str, address: str, *, limit: int) -> dict[str, Any]:
        parsed = parse_ton_address(address)  # raises ValidationError for junk
        existing = self.store.watchlist_get(user_id, parsed.raw)
        if existing is not None:
            return {"item": existing, "created": False, "verified": True}

        count = self.store.watchlist_count(user_id)
        if count >= int(limit):
            raise TonZeroError(
                f"قائمة المتابعة وصلت إلى الحد الأقصى ({int(limit)} عملة).",
                code="watchlist_limit",
                status=422,
                details={"limit": int(limit), "current": count},
            )

        snapshot = self.market.get_snapshot(address)
        if snapshot.chain != "ton":
            raise ValidationError(
                "TON ZERO يتابع أزواج TON فقط.", code="non_ton_pair",
                details={"chain": snapshot.chain},
            )
        item, created = self.store.watchlist_add(
            user_id=user_id,
            token_key=snapshot.token_address_key,
            token_address=snapshot.token_address,
            pair_address=snapshot.pair_address,
            symbol=snapshot.symbol or None,
            name=snapshot.name or None,
            now=int(self.clock()),
        )
        return {
            "item": item,
            "created": created,
            "verified": True,
            "market": {
                "pair_address": snapshot.pair_address,
                "dex": snapshot.dex_id,
                "price_usd": money_str(snapshot.price_usd),
                "liquidity_usd": money_str(snapshot.liquidity_usd),
                "observed_at": snapshot.observed_at,
            },
        }

    def remove_watchlist(self, user_id: str, address: str) -> bool:
        parsed = parse_ton_address(address)
        return self.store.watchlist_remove(user_id, parsed.raw)

    def list_watchlist(self, user_id: str) -> list[dict[str, Any]]:
        return self.store.watchlist_list(user_id)

    # ---------------------------------------------------------------- generation

    def generate_for_token(
        self,
        user_id: str,
        snapshot: PairSnapshot,
        *,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Generate signals for one user and one snapshot.

        Returns ``{"created": [...], "duplicates": n, "skipped": {...}|None}``.
        """
        reference = int(now if now is not None else self.clock())
        gate: MarketGate = check_market(
            snapshot, now=reference, max_price_age_seconds=self.limits.max_price_age_seconds
        )
        if not gate.ok:
            return {
                "created": [],
                "duplicates": 0,
                "skipped": {"reason": gate.reason, "details": gate.details or {}},
            }

        key = snapshot.token_address_key
        previous = self.history.get(key)
        self.history.add(snapshot)

        assessment = self.risk.evaluate(snapshot, now=reference)
        if assessment.status in BLOCKING_STATUSES:
            return {
                "created": [],
                "duplicates": 0,
                "skipped": {
                    "reason": "risk_blocked",
                    "details": {"risk_status": assessment.status, "score": assessment.score},
                },
            }

        signals, suppressed = self._evaluate(snapshot, previous, assessment, user_id, reference)
        if not signals:
            return {
                "created": [],
                "duplicates": 0,
                "skipped": {
                    "reason": "no_signal",
                    "details": {"suppressed": suppressed[:self.max_signals_per_token]},
                },
            }

        portfolio = self.paper.portfolio(user_id, now=reference)
        created: list[dict[str, Any]] = []
        duplicates = 0
        for signal in signals[: self.max_signals_per_token]:
            payload = build_signal_payload(
                signal=signal,
                snapshot=snapshot,
                assessment=assessment,
                sizing=self._sizing(signal, portfolio, key),
                user_id=user_id,
                signal_id="sig_" + secrets.token_hex(12),
                now=reference,
                limits=self.limits,
                ttl_seconds=self.ttl_seconds,
                strategy_version=self.strategy_version,
            )
            inserted = self.store.insert_signal(
                signal_id=payload["signal_id"],
                dedupe_key=dedupe_key(
                    user_id=user_id,
                    token_key=key,
                    strategy_name=signal.strategy_id,
                    strategy_version=self.strategy_version,
                    source_timestamp=int(snapshot.observed_at),
                    ttl_seconds=self.ttl_seconds,
                ),
                user_id=user_id,
                token_key=key,
                token_address=snapshot.token_address,
                pair_address=snapshot.pair_address,
                strategy_name=signal.strategy_id,
                strategy_version=self.strategy_version,
                direction=signal.side,
                confidence=signal.confidence,
                risk_score=assessment.score,
                source_timestamp=int(snapshot.observed_at),
                generated_at=int(payload["generated_at"]),
                expires_at=int(payload["expires_at"]),
                payload=payload,
            )
            if inserted:
                created.append(payload)
            else:
                duplicates += 1
        return {"created": created, "duplicates": duplicates, "skipped": None}

    def refresh_user(self, user_id: str, *, max_tokens: int = DEFAULT_REFRESH_TOKENS,
                     now: int | None = None) -> dict[str, Any]:
        """Generate signals for the user's watched tokens (bounded, isolated)."""
        reference = int(now if now is not None else self.clock())
        watched = self.store.watchlist_list(user_id)[: max(1, int(max_tokens))]
        created: list[dict[str, Any]] = []
        duplicates = 0
        skipped: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for entry in watched:
            try:
                snapshot = self.fetch_snapshot(entry["token_address"])
            except (ProviderError, NotFoundError, ValidationError) as error:
                errors.append({"token": entry["token_address"], "code": getattr(error, "code", "error")})
                continue
            outcome = self.generate_for_token(user_id, snapshot, now=reference)
            created.extend(outcome["created"])
            duplicates += int(outcome["duplicates"])
            if outcome["skipped"]:
                skipped.append({"token": entry["token_address"], **outcome["skipped"]})
        return {
            "tokens_scanned": len(watched),
            "created": created,
            "created_count": len(created),
            "duplicates": duplicates,
            "skipped": skipped,
            "errors": errors,
            "skipped_summary": summarise_reasons(skipped),
            "generated_at": reference,
        }

    def expire(self, now: int | None = None) -> int:
        return self.store.expire_signals(int(now if now is not None else self.clock()))

    # ------------------------------------------------------------------ readers

    def list_signals(self, user_id: str, *, limit: int = 50, address: str | None = None,
                     status: str | None = None, now: int | None = None) -> list[dict[str, Any]]:
        reference = int(now if now is not None else self.clock())
        token_key = None
        if address:
            token_key = parse_ton_address(address).raw
        return self.store.list_signals(
            user_id, now=reference, limit=limit, token_key=token_key, status=status
        )

    def get_signal(self, user_id: str, signal_id: str, *, now: int | None = None) -> dict[str, Any]:
        reference = int(now if now is not None else self.clock())
        payload = self.store.get_signal(user_id, signal_id, now=reference)
        if payload is None:
            # Same response whether the id is unknown or belongs to someone else.
            raise NotFoundError("الإشارة غير موجودة.", code="signal_not_found")
        return payload

    # ----------------------------------------------------------------- internals

    def _evaluate(
        self,
        snapshot: PairSnapshot,
        previous: Sequence[PairSnapshot],
        assessment: RiskAssessment,
        user_id: str,
        now: int,
    ) -> tuple[list[Signal], list[dict[str, str]]]:
        """Run every strategy with per-strategy failure isolation."""
        context = build_context(
            snapshot=snapshot,
            history=tuple(previous),
            assessment=assessment,
            limits=self.limits,
            now=now,
        )
        blocking = context.blocking_note()
        signals: list[Signal] = []
        suppressed: list[dict[str, str]] = []
        for strategy in self.strategies.strategies:
            if blocking is not None:
                suppressed.append({"strategy_id": strategy.id, "reason": blocking})
                continue
            try:
                signal = strategy.evaluate(context)
            except Exception:  # one broken strategy must not hide the others
                suppressed.append(
                    {"strategy_id": strategy.id, "reason": "strategy_error"}
                )
                continue
            if signal is None:
                suppressed.append({"strategy_id": strategy.id, "reason": "no_signal"})
                continue
            signals.append(signal)
        signals.sort(key=lambda item: (-item.strength, item.strategy_id))
        return signals, suppressed

    def _sizing(self, signal: Signal, portfolio: dict[str, Any], token_key: str) -> dict[str, Any]:
        existing_cost = ZERO
        for position in portfolio.get("positions") or []:
            if position.get("token_key") == token_key:
                existing_cost = dec(position.get("cost_basis_usd"))
                break
        return size_for_signal(
            signal,
            equity_usd=dec(portfolio.get("equity_usd")),
            cash_usd=dec(portfolio.get("cash_usd")),
            limits=self.limits,
            existing_cost_usd=existing_cost,
            existing_exposure_usd=dec(portfolio.get("exposure_usd")),
        )


def build_service(
    *,
    store: SignalStore,
    market: MarketService,
    risk: RiskEngine,
    paper: PaperEngine,
    limits: RiskLimits,
    history: ObservationHistory | None = None,
    ttl_seconds: int = DEFAULT_SIGNAL_TTL_SECONDS,
    clock=time.time,
) -> SignalService:
    return SignalService(
        store=store,
        market=market,
        risk=risk,
        strategies=StrategyEngine(),
        paper=paper,
        limits=limits,
        history=history,
        ttl_seconds=ttl_seconds,
        clock=clock,
    )


def iter_reason_codes(signals: Iterable[Signal]) -> list[str]:
    return [reason.code for signal in signals for reason in signal.reasons]
