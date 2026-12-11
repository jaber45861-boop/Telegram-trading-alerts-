"""Strategy scheduler tests: overlap, isolation, rate limits, shutdown, logs."""

from __future__ import annotations

import json
import threading
import unittest
from dataclasses import replace

from ton_zero.agent.config import SchedulerConfig
from ton_zero.agent.market import RateAwareMarketService
from ton_zero.agent.scheduler import (
    STATUS_FAILED,
    STATUS_IDLE,
    STATUS_OK,
    STATUS_PARTIAL,
    STATUS_SKIPPED_OVERLAP,
    STATUS_STOPPED,
    StrategyScheduler,
)
from ton_zero.agent.service import SchedulerSignalService
from ton_zero.errors import NotFoundError, ProviderError
from ton_zero.limits import RiskLimits
from ton_zero.market.dexscreener import FetchResult
from ton_zero.market.service import MarketService
from ton_zero.paper.engine import PaperEngine
from ton_zero.risk.engine import RiskEngine
from ton_zero.signals.history import ObservationHistory
from ton_zero.signals.store import SignalStore
from ton_zero.storage import Database
from ton_zero.strategies.engine import StrategyEngine

from .helpers import (
    TOKEN_ADDRESS,
    TOKEN_ADDRESS_2,
    TOKEN_RAW,
    make_settings,
    make_snapshot,
    temp_db_path,
)

NOW = 1_700_000_000
TOKEN_2_KEY = "0:" + "02" * 32


class ScriptedProvider:
    """Provider double with per-address behaviours and call accounting."""

    name = "scripted"

    def __init__(self, snapshots: dict[str, object], behaviors: dict[str, list] | None = None):
        self.snapshots = dict(snapshots)
        self.behaviors = {key: list(value) for key, value in (behaviors or {}).items()}
        self.calls: list[str] = []
        self.on_call = None

    def fetch_token_pairs(self, address: str) -> FetchResult:
        self.calls.append(address)
        if self.on_call is not None:
            self.on_call(address)
        queue = self.behaviors.get(address)
        if queue:
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
        snapshot = self.snapshots.get(address)
        if snapshot is None:
            raise ProviderError("unknown token", kind="not_found", provider=self.name, status=404)
        return FetchResult(
            pairs=(snapshot,), from_cache=False, attempts=1, fetched_at=snapshot.observed_at
        )


class Harness:
    def __init__(
        self,
        *,
        snapshots: dict[str, object],
        users: tuple[str, ...] = ("tg:1",),
        config: SchedulerConfig | None = None,
        behaviors: dict[str, list] | None = None,
        market_factory=RateAwareMarketService,
    ) -> None:
        self.settings = make_settings(temp_db_path())
        self.db = Database(self.settings.db_path)
        self.db.migrate()
        self.store = SignalStore(self.db)
        self.store.migrate()
        self.history = ObservationHistory()
        self.clock = [NOW]
        self.sleeps: list[float] = []
        self.provider = ScriptedProvider(snapshots, behaviors)

        for snapshot in snapshots.values():
            for index, price in enumerate(("0.00100", "0.00102", "0.00104")):
                self.history.add(
                    replace(
                        snapshot,
                        price_usd=type(snapshot.price_usd)(price),
                        liquidity_usd=type(snapshot.liquidity_usd)("40000"),
                        observed_at=NOW - (3 - index) * 60,
                    )
                )

        self.config = config or SchedulerConfig(
            interval_seconds=30,
            concurrency=2,
            max_tokens_per_run=10,
            provider_rate_limit_per_minute=600,
            signal_ttl_seconds=900,
        )
        self.service = SchedulerSignalService(
            store=self.store,
            market=market_factory([self.provider]),
            risk=RiskEngine(stale_seconds=180),
            strategies=StrategyEngine(),
            paper=PaperEngine(self.db, RiskLimits()),
            limits=RiskLimits(),
            history=self.history,
            ttl_seconds=self.config.signal_ttl_seconds,
            clock=lambda: self.clock[0],
        )
        self.scheduler = StrategyScheduler(
            service=self.service,
            store=self.store,
            config=self.config,
            clock=lambda: self.clock[0],
            sleep=lambda seconds: self.sleeps.append(seconds),
        )
        for user in users:
            for snapshot in snapshots.values():
                self.store.watchlist_add(
                    user_id=user,
                    token_key=snapshot.token_address_key,
                    token_address=snapshot.token_address,
                    pair_address=snapshot.pair_address,
                    symbol=snapshot.symbol,
                    name="Test",
                    now=NOW,
                )


def snapshot_one(**overrides):
    values = dict(address=TOKEN_ADDRESS, price="0.0012", liquidity="52000", volume_h1="3000",
                  observed_at=NOW)
    values.update(overrides)
    return make_snapshot(**values)


def snapshot_two(**overrides):
    values = dict(address=TOKEN_ADDRESS_2, price="0.0012", liquidity="52000", volume_h1="3000",
                  observed_at=NOW)
    values.update(overrides)
    return make_snapshot(**values)


class RunLifecycleTests(unittest.TestCase):
    def test_idle_run_when_nothing_is_watched(self):
        harness = Harness(snapshots={}, users=())
        summary = harness.scheduler.run_once()
        self.assertEqual(summary["status"], STATUS_IDLE)
        self.assertEqual(summary["tokens_scanned"], 0)
        self.assertEqual(harness.store.last_run()["status"], STATUS_IDLE)

    def test_successful_run_creates_and_persists(self):
        harness = Harness(snapshots={TOKEN_ADDRESS: snapshot_one()})
        summary = harness.scheduler.run_once()

        self.assertEqual(summary["status"], STATUS_OK)
        self.assertGreater(summary["signals_created"], 0)
        self.assertEqual(summary["tokens_ok"], 1)
        last = harness.store.last_run()
        self.assertEqual(last["status"], STATUS_OK)
        self.assertIsNotNone(last["id"])
        self.assertEqual(last["next_run_at"], summary["finished_at"] + 30)

    def test_second_run_is_idempotent(self):
        harness = Harness(snapshots={TOKEN_ADDRESS: snapshot_one()})
        first = harness.scheduler.run_once()
        stored = harness.store.count_signals("tg:1")
        second = harness.scheduler.run_once()

        self.assertEqual(second["signals_created"], 0)
        self.assertGreaterEqual(second["signals_duplicate"], first["signals_created"])
        self.assertEqual(harness.store.count_signals("tg:1"), stored)

    def test_overlapping_run_is_skipped_and_recorded(self):
        harness = Harness(snapshots={TOKEN_ADDRESS: snapshot_one()})
        harness.scheduler._run_lock.acquire()
        try:
            summary = harness.scheduler.run_once()
        finally:
            harness.scheduler._run_lock.release()

        self.assertEqual(summary["status"], STATUS_SKIPPED_OVERLAP)
        self.assertEqual(harness.store.last_run()["status"], STATUS_SKIPPED_OVERLAP)
        self.assertEqual(harness.provider.calls, [])

    def test_stop_before_serve_returns_immediately(self):
        harness = Harness(snapshots={TOKEN_ADDRESS: snapshot_one()})
        harness.scheduler.stop()
        result = harness.scheduler.serve(max_runs=3)
        self.assertEqual(result["runs"], 0)
        self.assertTrue(result["stopped"])
        self.assertEqual(harness.provider.calls, [])

    def test_serve_honours_max_runs(self):
        harness = Harness(
            snapshots={TOKEN_ADDRESS: snapshot_one()},
            config=SchedulerConfig(
                interval_seconds=0.01, concurrency=1, max_tokens_per_run=10,
                provider_rate_limit_per_minute=600,
            ),
        )
        result = harness.scheduler.serve(max_runs=2)
        self.assertEqual(result["runs"], 2)
        self.assertEqual(len(harness.store.runs()), 2)

    def test_stop_during_run_marks_remaining_tokens_stopped(self):
        harness = Harness(
            snapshots={TOKEN_ADDRESS: snapshot_one(), TOKEN_ADDRESS_2: snapshot_two()},
            config=SchedulerConfig(
                interval_seconds=30, concurrency=1, max_tokens_per_run=10,
                provider_rate_limit_per_minute=600,
            ),
        )
        harness.provider.on_call = lambda address: harness.scheduler.stop()
        summary = harness.scheduler.run_once()
        self.assertEqual(summary["status"], STATUS_STOPPED)
        self.assertTrue(any(item["status"] == "stopped" for item in summary["errors"]))

    def test_expired_signals_are_swept_during_a_run(self):
        harness = Harness(
            snapshots={TOKEN_ADDRESS: snapshot_one()},
            config=SchedulerConfig(
                interval_seconds=30, concurrency=1, max_tokens_per_run=10,
                provider_rate_limit_per_minute=600, signal_ttl_seconds=60,
            ),
        )
        harness.scheduler.run_once()
        harness.clock[0] = NOW + 600
        harness.provider.snapshots[TOKEN_ADDRESS] = snapshot_one(observed_at=NOW + 600)
        summary = harness.scheduler.run_once()
        self.assertGreater(summary["signals_expired"], 0)

    def test_last_run_is_readable_from_a_new_instance(self):
        harness = Harness(snapshots={TOKEN_ADDRESS: snapshot_one()})
        harness.scheduler.run_once()
        fresh = StrategyScheduler(
            service=harness.service, store=harness.store, config=harness.config,
            clock=lambda: NOW, sleep=lambda seconds: None,
        )
        self.assertIsNotNone(fresh.status()["last_run"])
        self.assertEqual(fresh.status()["last_run"]["status"], STATUS_OK)


class FailureIsolationTests(unittest.TestCase):
    def test_provider_rate_limit_stops_the_run(self):
        harness = Harness(
            snapshots={TOKEN_ADDRESS: snapshot_one()},
            behaviors={TOKEN_ADDRESS: [ProviderError("429", kind="rate_limited", provider="scripted")]},
        )
        summary = harness.scheduler.run_once()

        self.assertEqual(summary["status"], STATUS_FAILED)
        self.assertEqual(summary["tokens_failed"], 1)
        self.assertEqual(summary["signals_created"], 0)
        self.assertEqual(summary["errors"][0]["error"], "rate_limited")

    def test_transient_failure_retries_with_bounded_backoff(self):
        harness = Harness(
            snapshots={TOKEN_ADDRESS: snapshot_one()},
            behaviors={TOKEN_ADDRESS: [ProviderError("down", kind="unavailable", provider="scripted")]},
        )
        summary = harness.scheduler.run_once()

        self.assertEqual(summary["status"], STATUS_OK)
        self.assertEqual(harness.sleeps, [1.0])
        self.assertEqual(len(harness.provider.calls), 2)
        self.assertGreater(summary["signals_created"], 0)

    def test_retries_are_bounded(self):
        harness = Harness(
            snapshots={TOKEN_ADDRESS: snapshot_one()},
            behaviors={TOKEN_ADDRESS: [ProviderError("down", kind="unavailable") for _ in range(5)]},
            config=SchedulerConfig(
                interval_seconds=30, concurrency=1, max_tokens_per_run=10,
                provider_rate_limit_per_minute=600, fetch_retries=2,
                backoff_seconds=1.0, max_backoff_seconds=8.0,
            ),
        )
        summary = harness.scheduler.run_once()
        self.assertEqual(summary["status"], STATUS_FAILED)
        self.assertEqual(harness.sleeps, [1.0, 2.0])
        self.assertEqual(len(harness.provider.calls), 3)

    def test_one_failing_token_does_not_stop_the_others(self):
        harness = Harness(
            snapshots={TOKEN_ADDRESS: snapshot_one()},
            behaviors={TOKEN_ADDRESS_2: [NotFoundError("gone", code="pair_not_found")] * 3},
            config=SchedulerConfig(
                interval_seconds=30, concurrency=1, max_tokens_per_run=10,
                provider_rate_limit_per_minute=600,
            ),
        )
        harness.store.watchlist_add(
            user_id="tg:1", token_key=TOKEN_2_KEY, token_address=TOKEN_ADDRESS_2,
            pair_address=None, symbol="T2", name="Token 2", now=NOW,
        )
        summary = harness.scheduler.run_once()

        self.assertEqual(summary["status"], STATUS_PARTIAL)
        self.assertEqual(summary["tokens_ok"], 1)
        self.assertEqual(summary["tokens_failed"], 1)
        self.assertGreater(summary["signals_created"], 0)

    def test_max_tokens_per_run_caps_the_scan(self):
        harness = Harness(
            snapshots={TOKEN_ADDRESS: snapshot_one()},
            config=SchedulerConfig(
                interval_seconds=30, concurrency=1, max_tokens_per_run=1,
                provider_rate_limit_per_minute=600,
            ),
        )
        harness.store.watchlist_add(
            user_id="tg:1", token_key=TOKEN_2_KEY, token_address=TOKEN_ADDRESS_2,
            pair_address=None, symbol="T2", name="Token 2", now=NOW,
        )
        summary = harness.scheduler.run_once()
        self.assertEqual(summary["tokens_scanned"], 1)
        self.assertEqual(len(harness.provider.calls), 1)


class RateLimitVisibilityTests(unittest.TestCase):
    """Why the agent uses RateAwareMarketService instead of the base service."""

    def persistent(self):
        return {TOKEN_ADDRESS: [ProviderError("429", kind="rate_limited", provider="scripted")
                                for _ in range(10)]}

    def test_rate_aware_adapter_preserves_the_429_kind(self):
        harness = Harness(
            snapshots={TOKEN_ADDRESS: snapshot_one()},
            behaviors=self.persistent(),
            config=SchedulerConfig(
                interval_seconds=30, concurrency=1, max_tokens_per_run=10,
                provider_rate_limit_per_minute=600,
            ),
        )
        summary = harness.scheduler.run_once()
        self.assertEqual(summary["errors"][0]["error"], "rate_limited")
        self.assertEqual(len(harness.provider.calls), 1)  # no retry storm

    def test_base_market_service_collapses_the_429_kind(self):
        harness = Harness(
            snapshots={TOKEN_ADDRESS: snapshot_one()},
            behaviors=self.persistent(),
            market_factory=MarketService,
            config=SchedulerConfig(
                interval_seconds=30, concurrency=1, max_tokens_per_run=10,
                provider_rate_limit_per_minute=600,
            ),
        )
        summary = harness.scheduler.run_once()
        # Documents the gap: the base service reports "unavailable", so the
        # scheduler would retry instead of pausing.
        self.assertEqual(summary["errors"][0]["error"], "unavailable")
        self.assertEqual(len(harness.provider.calls), 3)


class MultiUserTests(unittest.TestCase):
    def test_token_is_fetched_once_but_signals_are_per_user(self):
        harness = Harness(snapshots={TOKEN_ADDRESS: snapshot_one()}, users=("tg:1", "tg:2"))
        summary = harness.scheduler.run_once()

        self.assertEqual(len(harness.provider.calls), 1)
        self.assertEqual(summary["tokens_ok"], 1)
        first = harness.store.list_signals("tg:1", now=NOW)
        second = harness.store.list_signals("tg:2", now=NOW)
        self.assertEqual(len(first), len(second))
        self.assertTrue(all(item["user_id"] == "tg:1" for item in first))
        self.assertTrue(all(item["user_id"] == "tg:2" for item in second))
        self.assertEqual(
            {item["strategy_name"] for item in first},
            {item["strategy_name"] for item in second},
        )

    def test_signals_stay_invisible_to_other_users(self):
        harness = Harness(snapshots={TOKEN_ADDRESS: snapshot_one()})
        harness.scheduler.run_once()
        mine = harness.store.list_signals("tg:1", now=NOW)
        self.assertTrue(mine)
        self.assertEqual(harness.store.list_signals("tg:unsafe", now=NOW), [])
        self.assertIsNone(
            harness.store.get_signal("tg:unsafe", mine[0]["signal_id"], now=NOW)
        )


class LoggingTests(unittest.TestCase):
    def test_runs_emit_structured_json_logs(self):
        harness = Harness(snapshots={TOKEN_ADDRESS: snapshot_one()})
        with self.assertLogs("ton_zero.agent", level="INFO") as captured:
            harness.scheduler.run_once()
        events = []
        for line in captured.output:
            start = line.find("{")
            if start == -1:
                continue
            events.append(json.loads(line[start:]))
        self.assertTrue(any(item["event"] == "run_finished" for item in events))
        finished = next(item for item in events if item["event"] == "run_finished")
        self.assertEqual(finished["service"], "ton-zero-agent")
        self.assertIn("status", finished)
        self.assertIn("tokens_scanned", finished)


class ConfigTests(unittest.TestCase):
    def test_env_overrides_are_parsed(self):
        config = SchedulerConfig.from_env({
            "TON_ZERO_AGENT_INTERVAL": "15",
            "TON_ZERO_AGENT_CONCURRENCY": "2",
            "TON_ZERO_AGENT_MAX_TOKENS": "7",
            "TON_ZERO_AGENT_RETRIES": "1",
            "TON_ZERO_AGENT_BACKOFF": "0.5",
            "TON_ZERO_AGENT_PROVIDER_RATE_LIMIT": "30",
        })
        self.assertEqual(config.interval_seconds, 15.0)
        self.assertEqual(config.concurrency, 2)
        self.assertEqual(config.max_tokens_per_run, 7)
        self.assertEqual(config.fetch_retries, 1)
        self.assertEqual(config.backoff_seconds, 0.5)
        self.assertEqual(config.validate(), [])

    def test_invalid_configuration_is_rejected(self):
        problems = SchedulerConfig(
            interval_seconds=0, concurrency=0, max_tokens_per_run=0,
            provider_rate_limit_per_minute=0, fetch_retries=9, backoff_seconds=10,
            max_backoff_seconds=1, signal_ttl_seconds=10, watchlist_limit=0,
        ).validate()
        self.assertGreaterEqual(len(problems), 8)

    def test_overrides_ignore_none(self):
        config = SchedulerConfig().with_overrides(interval_seconds=None, concurrency=3)
        self.assertEqual(config.concurrency, 3)
        self.assertEqual(config.interval_seconds, SchedulerConfig().interval_seconds)


class LockTests(unittest.TestCase):
    def test_lock_is_released_after_a_run(self):
        harness = Harness(snapshots={TOKEN_ADDRESS: snapshot_one()})
        harness.scheduler.run_once()
        self.assertFalse(harness.scheduler._run_lock.locked())
        harness.scheduler.run_once()
        self.assertFalse(harness.scheduler._run_lock.locked())

    def test_concurrent_run_from_another_thread_is_rejected(self):
        harness = Harness(snapshots={TOKEN_ADDRESS: snapshot_one()})
        entered = threading.Event()
        release = threading.Event()

        def blocking_call(address: str) -> None:
            entered.set()
            release.wait(timeout=5)

        harness.provider.on_call = blocking_call
        worker = threading.Thread(target=harness.scheduler.run_once)
        worker.start()
        try:
            self.assertTrue(entered.wait(timeout=5))
            summary = harness.scheduler.run_once()
            self.assertEqual(summary["status"], STATUS_SKIPPED_OVERLAP)
        finally:
            release.set()
            worker.join(timeout=5)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
