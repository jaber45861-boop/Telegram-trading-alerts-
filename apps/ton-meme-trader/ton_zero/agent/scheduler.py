"""Independent strategy scheduler.

Behaviour
---------
* ``run_once`` is the unit of work: it scans the watched tokens (distinct
  tokens, capped by ``max_tokens_per_run``), fetches each pair once, and then
  generates a separate user-scoped signal set for every watcher.
* Runs never overlap: a non-blocking lock turns a concurrent trigger into a
  recorded ``SKIPPED_OVERLAP`` run instead of a second scan.
* Provider calls are throttled by a token bucket; a provider ``rate_limited``
  error stops dispatch for that run and is reported, never retried in a tight
  loop.
* Transient provider failures retry with bounded exponential backoff, and one
  failing token never aborts the rest of the run.
* Every run is persisted (``strategy_scheduler_runs``) and logged as a JSON
  line, so the last-run status survives restarts.
* ``stop()`` is cooperative: the active run finishes its in-flight tokens, the
  remaining tokens are skipped, and ``serve`` exits.

It never trades: signal generation writes paper-only records.
"""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Callable

from ..errors import NotFoundError, ProviderError, TonZeroError, ValidationError
from ..market.models import iso
from ..market.ratelimit import TokenBucket
from ..signals.service import SignalService
from ..signals.store import SignalStore
from .config import SchedulerConfig

LOG_NAME = "ton_zero.agent"

STATUS_OK = "OK"
STATUS_PARTIAL = "PARTIAL"
STATUS_FAILED = "FAILED"
STATUS_IDLE = "IDLE"
STATUS_SKIPPED_OVERLAP = "SKIPPED_OVERLAP"
STATUS_STOPPED = "STOPPED"


@dataclass(frozen=True)
class TokenResult:
    token_key: str
    status: str  # ok | rate_limited | failed | stopped
    error: str | None
    created: int
    duplicates: int
    users: int
    user_errors: int = 0


class StrategyScheduler:
    def __init__(
        self,
        *,
        service: SignalService,
        store: SignalStore,
        config: SchedulerConfig | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        limiter: TokenBucket | None = None,
        logger: Any | None = None,
    ) -> None:
        import logging

        self.service = service
        self.store = store
        self.config = config or SchedulerConfig()
        self.clock = clock
        self.sleep = sleep
        self.log = logger or logging.getLogger(LOG_NAME)
        self._limiter = limiter or TokenBucket(
            self.config.provider_rate_limit_per_minute,
            burst=max(1, min(self.config.provider_rate_limit_per_minute, 5)),
        )
        self._stop = threading.Event()
        self._run_lock = threading.Lock()
        self._runs = 0

    # ------------------------------------------------------------------ control

    def stop(self) -> None:
        """Ask the scheduler to finish the current token and exit."""
        self._stop.set()

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def status(self) -> dict[str, Any]:
        return {
            "config": self.config.as_dict(),
            "stopping": self._stop.is_set(),
            "runs_this_process": self._runs,
            "last_run": self.store.last_run(),
            "history_tokens": len(self.service.history.tokens()),
        }

    # -------------------------------------------------------------------- runs

    def run_once(self, trigger: str = "timer") -> dict[str, Any]:
        started_wall = int(self.clock())
        started_mono = time.monotonic()

        if not self._run_lock.acquire(blocking=False):
            summary = self._summary(
                status=STATUS_SKIPPED_OVERLAP,
                trigger=trigger,
                started_at=started_wall,
                started_mono=started_mono,
                tokens=[],
                results=[],
            )
            self._record(summary)
            self._log("run_skipped_overlap", summary)
            return summary

        try:
            if self._stop.is_set():
                summary = self._summary(
                    status=STATUS_STOPPED, trigger=trigger, started_at=started_wall,
                    started_mono=started_mono, tokens=[], results=[],
                )
                self._record(summary)
                return summary

            tokens = self.store.watchlist_tokens(limit=self.config.max_tokens_per_run)
            results: list[TokenResult] = []
            if tokens:
                results = self._dispatch(tokens, started_wall)
            summary = self._summary(
                status=self._overall_status(tokens, results),
                trigger=trigger,
                started_at=started_wall,
                started_mono=started_mono,
                tokens=tokens,
                results=results,
            )
            summary["signals_expired"] = self.service.expire(int(self.clock()))
            self._runs += 1
            self._record(summary)
            self._log("run_finished", summary)
            return summary
        finally:
            self._run_lock.release()

    def serve(self, *, max_runs: int | None = None) -> dict[str, Any]:
        """Poll until ``stop()`` (or ``max_runs``), then return a summary."""
        runs = 0
        last: dict[str, Any] | None = None
        self._log("scheduler_started", {"config": self.config.as_dict()})
        while not self._stop.is_set():
            last = self.run_once(trigger="timer")
            runs += 1
            if max_runs is not None and runs >= max_runs:
                break
            if self._stop.wait(max(0.0, float(self.config.interval_seconds))):
                break
        self._log("scheduler_stopped", {"runs": runs, "stop_requested": self._stop.is_set()})
        return {"runs": runs, "last": last, "stopped": self._stop.is_set()}

    # --------------------------------------------------------------- internals

    def _dispatch(self, tokens: list[dict[str, Any]], now: int) -> list[TokenResult]:
        results: list[TokenResult] = []
        rate_limited = False
        with ThreadPoolExecutor(
            max_workers=self.config.concurrency, thread_name_prefix="tz-strategy"
        ) as pool:
            futures: dict[Future, str] = {}
            for token in tokens:
                if self._stop.is_set() or rate_limited:
                    results.append(
                        TokenResult(token["token_key"], "stopped", "shutdown", 0, 0,
                                    len(token["users"]))
                    )
                    continue
                wait = self._limiter.take()
                if wait > 0:
                    self.sleep(min(float(wait), float(self.config.max_backoff_seconds)))
                futures[pool.submit(self._process_token, token, now)] = token["token_key"]

            for future in as_completed(futures):
                token_key = futures[future]
                try:
                    result = future.result()
                except Exception as error:  # per-token isolation boundary
                    result = TokenResult(token_key, "failed", type(error).__name__, 0, 0, 0)
                results.append(result)
                if result.status == "rate_limited":
                    rate_limited = True
                if result.status == "failed":
                    self._log(
                        "token_failed",
                        {"token": token_key[:12], "error": result.error},
                    )
        return results

    def _process_token(self, token: dict[str, Any], now: int) -> TokenResult:
        users: list[str] = list(token.get("users") or [])
        snapshot = None
        attempts = 0
        while True:
            if self._stop.is_set():
                return TokenResult(token["token_key"], "stopped", "shutdown", 0, 0, len(users))
            attempts += 1
            try:
                snapshot = self.service.fetch_snapshot(token["token_address"])
                break
            except ProviderError as error:
                if error.kind == "rate_limited":
                    return TokenResult(
                        token["token_key"], "rate_limited", "rate_limited", 0, 0, len(users)
                    )
                if attempts > int(self.config.fetch_retries):
                    return TokenResult(token["token_key"], "failed", error.kind, 0, 0, len(users))
                self.sleep(self._backoff(attempts))
                self._log(
                    "fetch_retry",
                    {"token": token["token_key"][:12], "attempt": attempts, "kind": error.kind},
                )
            except (NotFoundError, ValidationError, TonZeroError) as error:
                return TokenResult(
                    token["token_key"], "failed", getattr(error, "code", "error"), 0, 0, len(users)
                )
            except Exception as error:  # defensive: never kill the run
                return TokenResult(
                    token["token_key"], "failed", type(error).__name__, 0, 0, len(users)
                )

        created = 0
        duplicates = 0
        user_errors = 0
        for user_id in users:
            if self._stop.is_set():
                break
            try:
                outcome = self.service.generate_for_token(user_id, snapshot, now=now)
            except Exception:
                user_errors += 1
                continue
            created += len(outcome["created"])
            duplicates += int(outcome["duplicates"])

        if users and user_errors == len(users):
            return TokenResult(
                token["token_key"], "failed", "signal_generation_failed", 0, 0, len(users),
                user_errors,
            )
        return TokenResult(
            token["token_key"], "ok", None, created, duplicates, len(users), user_errors
        )

    def _backoff(self, attempt: int) -> float:
        raw = float(self.config.backoff_seconds) * (2 ** max(0, attempt - 1))
        return min(raw, float(self.config.max_backoff_seconds))

    def _overall_status(self, tokens: list[dict[str, Any]], results: list[TokenResult]) -> str:
        if not tokens:
            return STATUS_IDLE
        if self._stop.is_set() and any(item.status == "stopped" for item in results):
            return STATUS_STOPPED
        ok = sum(1 for item in results if item.status == "ok")
        failed = sum(1 for item in results if item.status in {"failed", "rate_limited"})
        if ok == 0 and failed > 0:
            return STATUS_FAILED
        if failed or any(item.user_errors for item in results):
            return STATUS_PARTIAL
        return STATUS_OK

    def _summary(
        self,
        *,
        status: str,
        trigger: str,
        started_at: int,
        started_mono: float,
        tokens: list[dict[str, Any]],
        results: list[TokenResult],
    ) -> dict[str, Any]:
        finished_at = int(self.clock())
        errors = [
            {"token": item.token_key, "status": item.status, "error": item.error}
            for item in results
            if item.status != "ok"
        ]
        return {
            "status": status,
            "trigger": trigger,
            "started_at": started_at,
            "finished_at": finished_at,
            "started_at_iso": iso(started_at),
            "finished_at_iso": iso(finished_at),
            "duration_ms": int((time.monotonic() - started_mono) * 1000),
            "tokens_scanned": len(tokens),
            "tokens_ok": sum(1 for item in results if item.status == "ok"),
            "tokens_failed": sum(1 for item in results if item.status in {"failed", "rate_limited"}),
            "signals_created": sum(item.created for item in results),
            "signals_duplicate": sum(item.duplicates for item in results),
            "signals_expired": 0,
            "errors": errors,
            "next_run_at": None
            if status == STATUS_STOPPED
            else finished_at + int(max(1, float(self.config.interval_seconds))),
        }

    def _record(self, summary: dict[str, Any]) -> None:
        try:
            summary["run_id"] = self.store.record_run(summary)
        except Exception:  # persistence must not break scheduling
            self.log.warning(
                json.dumps({"event": "run_persist_failed", "status": summary.get("status")})
            )

    def _log(self, event: str, fields: dict[str, Any]) -> None:
        payload = {"event": event, "service": "ton-zero-agent", "ts": iso(int(self.clock()))}
        for key, value in fields.items():
            if key in {"errors", "config"}:
                payload[key] = value
            elif isinstance(value, (str, int, float, bool)) or value is None:
                payload[key] = value
        self.log.info(json.dumps(payload, ensure_ascii=False, default=str))
