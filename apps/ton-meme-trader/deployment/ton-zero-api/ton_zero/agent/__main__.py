"""Executable entry point for the standalone strategy agent.

    python3 -m ton_zero.agent --once          # one scan, JSON summary, exit
    python3 -m ton_zero.agent                 # poll forever until SIGTERM/SIGINT
    python3 -m ton_zero.agent --max-runs 3    # bounded loop (useful for canaries)

The web application never starts this process: deployment is a separate service
with its own command, so the static frontend and the scheduler scale and fail
independently.
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
from typing import Sequence

from ..config import Settings
from ..paper.engine import PaperEngine
from ..risk.engine import RiskEngine
from ..signals.history import ObservationHistory
from ..signals.store import SignalStore
from ..strategies.engine import StrategyEngine
from ..storage import Database
from .config import SchedulerConfig
from .market import RateAwareMarketService
from .scheduler import StrategyScheduler
from .service import SchedulerSignalService

LOG = logging.getLogger("ton_zero.agent")


def build_scheduler(settings: Settings, config: SchedulerConfig) -> StrategyScheduler:
    database = Database(settings.db_path)
    database.migrate()
    store = SignalStore(database)
    store.migrate()

    limits = settings.limits
    service = SchedulerSignalService(
        store=store,
        market=RateAwareMarketService(),
        risk=RiskEngine(stale_seconds=limits.max_price_age_seconds),
        strategies=StrategyEngine(),
        paper=PaperEngine(
            database,
            limits,
            fee_bps=settings.fee_bps,
            slippage_bps=settings.slippage_bps,
            start_balance=settings.paper_start_balance,
        ),
        limits=limits,
        history=ObservationHistory(),
        ttl_seconds=config.signal_ttl_seconds,
    )
    return StrategyScheduler(service=service, store=store, config=config)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python3 -m ton_zero.agent",
        description="TON ZERO strategy agent — generates paper-only signals for watched tokens.",
    )
    parser.add_argument("--once", action="store_true", help="run a single scan and exit")
    parser.add_argument("--max-runs", type=int, default=None, help="stop after N scans")
    parser.add_argument("--interval", type=float, default=None, help="seconds between scans")
    parser.add_argument("--concurrency", type=int, default=None, help="parallel provider fetches")
    parser.add_argument("--max-tokens", type=int, default=None, help="tokens per scan")
    parser.add_argument("--retries", type=int, default=None, help="provider retries per token")
    parser.add_argument("--backoff", type=float, default=None, help="base backoff seconds")
    parser.add_argument("--rate-limit", type=int, default=None, help="provider calls per minute")
    parser.add_argument("--signal-ttl", type=int, default=None, help="signal lifetime seconds")
    parser.add_argument("--json", action="store_true", help="pretty-print the summary JSON")
    parser.add_argument("--dry-run", action="store_true", help="validate configuration and exit")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    settings = Settings.from_env()
    config = SchedulerConfig.from_env().with_overrides(
        interval_seconds=args.interval,
        concurrency=args.concurrency,
        max_tokens_per_run=args.max_tokens,
        fetch_retries=args.retries,
        backoff_seconds=args.backoff,
        provider_rate_limit_per_minute=args.rate_limit,
        signal_ttl_seconds=args.signal_ttl,
    )

    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    problems = settings.problems() + config.validate()
    if problems:
        for problem in problems:
            print(f"configuration problem: {problem}", file=sys.stderr)
        return 2
    if args.dry_run:
        print(json.dumps({"ok": True, "config": config.as_dict()}, ensure_ascii=False))
        return 0

    scheduler = build_scheduler(settings, config)

    if args.once:
        summary = scheduler.run_once(trigger="cli")
        print(json.dumps(summary, ensure_ascii=False, indent=2 if args.json else None))
        return 0 if summary["status"] in {"OK", "IDLE", "PARTIAL"} else 1

    previous: dict[int, object] = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, lambda signum, _frame: _handle_signal(scheduler, signum))
    try:
        result = scheduler.serve(max_runs=args.max_runs)
    except KeyboardInterrupt:  # pragma: no cover - interactive stop
        scheduler.stop()
        result = {"runs": 0, "last": None, "stopped": True}
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    print(json.dumps(result, ensure_ascii=False, indent=2 if args.json else None, default=str))
    return 0


def _handle_signal(scheduler: StrategyScheduler, signum: int) -> None:
    LOG.info("shutdown signal received signum=%s", signum)
    scheduler.stop()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
