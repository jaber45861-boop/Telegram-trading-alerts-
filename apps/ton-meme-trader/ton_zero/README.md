# TON ZERO

A semi-autonomous TON meme-coin **research and paper-trading** agent. It scores
tokens, runs five explainable strategies, stores per-user signals, and simulates
fills. It has no wallet, no keys, no signing and no broadcast path: every fill is
recorded with `mode = "paper"`.

The package lives beside the existing miniapp and never modifies it. Nothing here
touches `src/`, `src/lib/trade.js`, the TON Connect flow, `netlify.toml` or the
uploaded `TON_ZERO_MVP.zip`.

## Layout

| Path | Purpose |
| --- | --- |
| `ton_zero/market/` | DexScreener adapter, TON pair selection, rate limiting, transport |
| `ton_zero/risk/` | 0–100 screening score with per-rule findings and confidence |
| `ton_zero/strategies/` | momentum, volume breakout, liquidity growth, pressure, reversal + sizing |
| `ton_zero/paper/` | Decimal-only simulated fills, limits, portfolio, order history |
| `ton_zero/signals/` | signal records, watchlists, persistence, generation service |
| `ton_zero/api/` | base HTTP API, and the additive strategy router |
| `ton_zero/agent/` | standalone scheduler and its executable entry point |
| `ton_zero/docs/` | API contract, scheduler behaviour, security model |
| `ton_zero/tests/` | offline test suite |

## Running

The agent is a separate process from the web app:

```bash
# Both required variables must be set; otherwise the process exits immediately:

export TON_ZERO_ENV=development
export TON_ZERO_SESSION_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"

python3 -m ton_zero                       # API including /api/v1/signals
python3 -m ton_zero.agent --dry-run        # validate configuration
python3 -m ton_zero.agent --once --json    # single scan, JSON summary
python3 -m ton_zero.agent                  # poll until SIGTERM/SIGINT
```

## Integration

Both process entry points are wired:

| File | Wiring | Effect |
| --- | --- | --- |
| `ton_zero/__main__.py` | imports `ton_zero.api.strategy_server` | `python3 -m ton_zero` serves `/api/v1/signals` and `/api/v1/watchlist` |
| `ton_zero/agent/__main__.py` | builds `RateAwareMarketService` | the agent pauses on a provider 429 instead of retrying it |

The HTTP handler also dispatches `DELETE`, so removing a watchlist entry works
over real HTTP and not only through direct `api.handle()` calls in tests.

## Dashboard

The miniapp exposes the agent panel at `#/zero`. It is a client of this service
only: no wallet, no signature, no order path.

* Build-time config: `VITE_TON_ZERO_API=https://<ton-zero-api-origin>` (absolute
  origin) or a same-origin path such as `/tz-api`. When it is unset the app uses
  the site origin, so the `/api` and `/ton_zero` rewrites (Vercel) or the Netlify
  `/tz-api/*` proxy carry the calls.
* Server CORS: add the dashboard origin to `TON_ZERO_ALLOWED_ORIGINS`.
* Session: an HttpOnly cookie issued by the API after email/password or Google
  sign-in (`#/login`, `#/register`). No token is written to `localStorage`,
  `sessionStorage`, or the URL; state-changing calls send `X-CSRF-Token`.
* Without `VITE_TON_ZERO_API` the page talks to the site origin (proxy rewrites)
  instead of showing setup instructions; without a session it links to
  `#/login?next=/zero`. It never fabricates data.

Authentication is independent of Telegram: see `docs/independent-auth.md` for
routes, Google Cloud setup, migration and rollback. It is also independent of
Telegram sessions, phone numbers and Telegram bot tokens.

See `docs/dashboard.md` for the panel contract and configuration.

### Startup dependency

The API and the agent now fail fast on missing or invalid configuration. Every
entry point — `python3 -m ton_zero`, `python3 -m ton_zero.agent`, and the
strategy server — checks `Settings.problems()` before binding any port and
returns exit code 2 (plus a human-readable message) if `TON_ZERO_ENV` is unset or
not one of `development`, `test`, `production`, or if
`TON_ZERO_SESSION_SECRET` is empty or shorter than 32 bytes. This applies
in development and test as well as production; the test suite is unaffected
because it builds its own `Settings` rather than reading the process environment.

### Private validation: the first account

Public registration is **always closed in production** (`Settings.signup_allowed`
is false there whatever `TON_ZERO_SIGNUP` says). Accounts are created by the
operator on the server, so no public signup path stays open:

```bash
python3 -m ton_zero.admin create-user   # asks for the email, then the password twice
python3 -m ton_zero.admin set-password  # recovery: new password + revokes that user's sessions
```

Both commands write to the database in `TON_ZERO_DB` and read the password with
`getpass`, so it never appears in the shell history, in the process list, in the
output, or in the audit table. They also require a real terminal: with no TTY
they exit with code 2 instead of letting `getpass` read a password from a pipe,
a file or a CI log. `TON_ZERO_SESSION_SECRET` is not required for
these commands (no session is created). `TON_ZERO_SIGNUP=open` in production is a
configuration problem and stops startup instead of being ignored.

## Tests

```bash
python3 -m unittest discover -s ton_zero/tests -t .
```

The suite is offline and deterministic: providers are scripted doubles, and no
test reaches the network. It includes an HTTP-level test that starts the real
`serve()` handler and exercises the `DELETE` watchlist route over a socket.

The dashboard has its own offline suite (no network, no DOM):

```bash
cd ton_meme_trader/webapp
npm ci
npm test            # runs smoke + zero + auth suites
```

## Configuration (environment)

| Variable | Default | Meaning |
| --- | --- | --- |
| `TON_ZERO_DB` | `./ton_zero_data/ton_zero.sqlite3` | SQLite file |
| `TON_ZERO_ENV` | **none** | `development`, `test` or `production`; unset/unknown is a startup error (exit 2) |
| `TON_ZERO_SIGNUP` | `closed` in production | `closed`/`open`; production ignores `open` and refuses it at startup — accounts are created with `python3 -m ton_zero.admin` |
| `TON_ZERO_SESSION_SECRET` | **none** | required in **every** environment, ≥ 32 random bytes; keep it stable across restarts |
| `TON_ZERO_GOOGLE_CLIENT_ID` | — | Google client id; unset disables Google sign-in (`503`) |
| `TON_ZERO_GOOGLE_CLIENT_SECRET` | — | optional; not required for the ID-token flow |
| `TON_ZERO_GOOGLE_REDIRECT_URI` | — | optional; only for a code flow |
| `TON_ZERO_COOKIE_SECURE` | `0` | force `Secure` cookies outside production; in production cookies are always Secure |
| `TON_ZERO_LOGIN_RATE_LIMIT` | `60` | credential requests per IP per minute |
| `TON_ZERO_LOGIN_MAX_FAILURES` | `8` | failed logins per email+IP per window |
| `TON_ZERO_ALLOWED_ORIGINS` | `https://market-tasks.com,...` | CORS allowlist |
| `TON_ZERO_AGENT_INTERVAL` | `60` | seconds between scans |
| `TON_ZERO_AGENT_CONCURRENCY` | `4` | parallel provider fetches (1–32) |
| `TON_ZERO_AGENT_MAX_TOKENS` | `25` | tokens per scan |
| `TON_ZERO_AGENT_PROVIDER_RATE_LIMIT` | `60` | provider calls per minute |
| `TON_ZERO_AGENT_RETRIES` | `2` | retries per token (0–5) |
| `TON_ZERO_AGENT_BACKOFF` | `1.0` | base backoff seconds |
| `TON_ZERO_AGENT_SIGNAL_TTL` | `900` | signal lifetime seconds |
| `VITE_TON_ZERO_API` | — | build-time origin of this API, used by the `#/zero` dashboard |

See `docs/strategy-api.md`, `docs/scheduler.md`, `docs/dashboard.md` and
`docs/security-model.md` for the full contracts.
