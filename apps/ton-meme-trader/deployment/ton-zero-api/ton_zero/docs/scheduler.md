# Independent strategy scheduler

`ton_zero.agent` is a separate process. It is deliberately **not** started by the
web app or by `netlify.toml`: the static frontend and the scheduler deploy, scale
and fail independently.

## Entry point

```bash
python3 -m ton_zero.agent --dry-run            # validate env, print config, exit
python3 -m ton_zero.agent --once --json        # one scan, JSON summary
python3 -m ton_zero.agent --max-runs 3         # bounded loop (canary)
python3 -m ton_zero.agent                      # poll until SIGTERM/SIGINT
```

Flags: `--interval`, `--concurrency`, `--max-tokens`, `--retries`, `--backoff`,
`--rate-limit`, `--signal-ttl`, `--json`, `--dry-run`, `--once`, `--max-runs`.
Exit codes: `0` success, `1` a run ended `FAILED`, `2` invalid configuration.

## One run

1. Take the run lock **without blocking**. If it is held, persist a
   `SKIPPED_OVERLAP` run and return — runs never overlap.
2. Read the watchlist, grouped by token (`max_tokens_per_run` caps the scan).
3. For each token, consume a provider token-bucket permit; if the bucket is
   empty, sleep only up to `max_backoff_seconds`.
4. Fetch the pair once per token, in a `ThreadPoolExecutor` sized by
   `concurrency`, and fan the snapshot out to every user watching that token.
5. Generation applies the market gate (TON chain, complete fields, fresh data),
   the risk gate (`LOW_CONFIDENCE` and `HIGH_RISK` block entries), then runs all
   five strategies with per-strategy failure isolation.
6. Sweep expired signals (`status = EXPIRED`) and persist the run summary.

## Failure handling

| Situation | Behaviour |
| --- | --- |
| Provider 429 (`rate_limited`) | The rate-aware adapter preserves the kind: stop dispatching new tokens, record the token as failed, no retry storm |
| Transient provider error | Retry up to `fetch_retries` with `backoff * 2^(n-1)`, capped by `max_backoff_seconds` |
| One token fails | Recorded in the run `errors`; other tokens continue |
| One user's generation fails | Counted as `user_errors`; run becomes `PARTIAL` |
| Every token fails | Run status `FAILED` |
| `SIGTERM` / `SIGINT` | `stop()` is set; in-flight tokens finish, remaining tokens are marked `stopped`, `serve` exits |
| Database write fails during run persistence | Logged; scheduling continues |

`MarketService` collapses provider failures into `unavailable`, which hides a
429. `ton_zero.agent.market.RateAwareMarketService` repeats the same pair
selection while preserving `kind="rate_limited"`; the schedule/backoff tests and
the `RateLimitVisibilityTests` cover both behaviours.

`ton_zero/agent/__main__.py` builds `RateAwareMarketService`, so the running
agent pauses dispatch on a provider 429 instead of retrying it as a transient
error. `--dry-run`, throttling, overlap protection, isolation, persistence and
shutdown are unaffected.

## Idempotency and ordering

Signals are inserted with `INSERT OR IGNORE` against a unique `dedupe_key`, so
re-running a scan over the same snapshot creates no new rows; duplicates are
counted in the run summary. The scheduler's signal service also drops history
observations that are not strictly older than the current snapshot, so several
watchers of one token receive identical signals from the same data.

## Status and logs

Every run is written to `strategy_scheduler_runs`:

```json
{
  "id": 12, "status": "OK", "trigger": "timer",
  "started_at": 1700000000, "finished_at": 1700000001, "duration_ms": 812,
  "tokens_scanned": 4, "tokens_ok": 4, "tokens_failed": 0,
  "signals_created": 9, "signals_duplicate": 0, "signals_expired": 2,
  "errors": [], "next_run_at": 1700000061
}
```

`GET /health` on the strategy router exposes the latest run, so an operator can
verify liveness without tailing logs. Logs are JSON lines on the
`ton_zero.agent` logger (`scheduler_started`, `run_finished`, `run_skipped_overlap`,
`fetch_retry`, `token_failed`, `scheduler_stopped`).

## Deployment notes

* One scheduler process per database. The lock is process-local; two replicas
  scanning the same SQLite file would duplicate provider traffic (signals stay
  deduplicated, but the rate limit would be split).
* History is in-memory: a freshly started agent needs three observations per
  token before strategies can emit, so the first minutes are quiet by design.
* The provider budget belongs to the agent (`TON_ZERO_AGENT_PROVIDER_RATE_LIMIT`),
  not to the API.

## Configuration

| Variable | Default | Notes |
| --- | --- | --- |
| `TON_ZERO_AGENT_INTERVAL` | 60 | `(0, 86400]` seconds |
| `TON_ZERO_AGENT_CONCURRENCY` | 4 | 1–32 threads |
| `TON_ZERO_AGENT_MAX_TOKENS` | 25 | 1–500 per run |
| `TON_ZERO_AGENT_PROVIDER_RATE_LIMIT` | 60 | calls/minute |
| `TON_ZERO_AGENT_RETRIES` | 2 | 0–5 |
| `TON_ZERO_AGENT_BACKOFF` | 1.0 | seconds |
| `TON_ZERO_AGENT_MAX_BACKOFF` | 8.0 | cap |
| `TON_ZERO_AGENT_SIGNAL_TTL` | 900 | signal lifetime |
| `TON_ZERO_AGENT_MAX_WATCHLIST` | 25 | per-user cap exposed to the API |
