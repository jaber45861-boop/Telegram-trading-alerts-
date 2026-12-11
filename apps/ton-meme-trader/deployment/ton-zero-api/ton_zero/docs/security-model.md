# TON ZERO security model

## No live trading, structurally

There is no code path in `ton_zero/` that can build, sign, or broadcast a TON
transaction. The package never reads a mnemonic, private key, or wallet file.
Every fill is written with `orders.mode = 'paper'` (enforced by a table
`CHECK`), and responses carry `execution: "paper_only"` and
`live_execution: "disabled"`.

The existing miniapp keeps its own invariant (`EXECUTION_ENABLED = false`); this
phase does not touch it.

## Identity

* Identity comes from a server-side session created by email/password or by a
  verified Google ID token. Telegram authentication has been removed.
* Passwords are stored as scrypt hashes (`N=2**15`, `r=8`, `p=1`) with a unique
  16-byte salt per password and checked in constant time. Unknown accounts spend
  the same work against a dummy hash, so the response does not reveal whether an
  email exists.
* Google ID tokens are verified server-side (signature via `google-auth` when
  installed, otherwise Google's official tokeninfo endpoint) and must pass
  audience, issuer, expiry, issued-at, nonce and verified-email checks.
* Sessions are opaque random tokens. Only a keyed hash of the token is stored in
  `sessions`, so a database leak cannot be replayed. Logout, rotation and
  revocation are database operations, not client-side state.
* The browser receives the session in an `HttpOnly; SameSite=Lax` cookie
  (`Secure` in production). API clients may send
  `Authorization: Bearer <token>` instead; bearer requests are exempt from CSRF
  because browsers never attach them automatically.
* State-changing cookie requests require the session-bound `X-CSRF-Token`
  (synchronizer token, echoed in the readable `tz_csrf` cookie). Missing or
  mismatched tokens are `403 csrf_failed`.
* `X-TON-ZERO-USER`, `X-User-Id`, query parameters and JSON fields are ignored
  for identity. A request carrying only those is answered with `401
  missing_session`.
* Wallet addresses are not authentication. A body containing `wallet_address`,
  `boc`, `private_key`, `mnemonic`, `signature`, `seed`, `send_transaction` and
  similar keys is rejected with `403 live_execution_forbidden` before any
  handler logic runs.
* Session tokens and signing material never reach the browser as JavaScript
  state; no server secret is exposed.

## Isolation

Every persisted row carries `user_id` and every query filters on it:

| Surface | Isolation |
| --- | --- |
| Signals list | `WHERE user_id = ?` |
| Signal detail | `WHERE user_id = ? AND signal_id = ?`; another user's id returns the same `404 signal_not_found` as an unknown id, so existence does not leak |
| Watchlist list / delete | `user_id` scoped; deleting another user's entry is `404` |
| Paper portfolio / orders | existing engine, `user_id` scoped |
| Audit log | `actor = user_id` |

Tests assert each of these, including cross-user reads and deletes.

## Network and throttling

* CORS is an explicit allowlist (`TON_ZERO_ALLOWED_ORIGINS`); an unlisted origin
  receives `403 origin_not_allowed` and no `Access-Control-Allow-Origin`.
* Per-IP token bucket on every route (`TON_ZERO_API_RATE_LIMIT`).
* Per-user token bucket on the strategy endpoints (`signals_rate_limit`, default
  60/min), so one client cannot exhaust another's budget.
* Provider credentials: none exist for market data. Outbound calls are the public
  DexScreener endpoint and, only for Google sign-in, Google's tokeninfo endpoint
  (or its JWKS when `google-auth` is installed); no key or token is logged or
  returned.
* The agent throttles provider calls itself
  (`TON_ZERO_AGENT_PROVIDER_RATE_LIMIT`) and pauses dispatch on a 429.

## Dashboard client

The `#/zero` dashboard (`ton_meme_trader/webapp/src/views/zero.js` and
`src/lib/zero-api.js`) is a read/write client of this API and nothing more:

* The session lives in an `HttpOnly` cookie set by the API; JavaScript never
  reads or stores it (`localStorage`/`sessionStorage` are unused). The only
  cookie the client reads is the non-secret `tz_csrf`, echoed as a header.
* All requests use `credentials: "include"`; unauthenticated `#/zero` visits are
  redirected to `#/login?next=/zero`.
* No server secret or provider credential is present in the bundle; only the
  public API origin (`VITE_TON_ZERO_API`) is compiled in.
* Cross-origin `DELETE` is allowed by the CORS preflight and remains subject to
  the same Bearer session and per-user scoping as every other route.
* The dashboard has no wallet connection, signing or order path.

## Input validation

* Token addresses are parsed with a CRC16-checked TON parser; testnet, wrong
  workchain, and malformed inputs are rejected before any provider call.
* Non-TON pairs are rejected on both the watchlist path and the generation path
  (`non_ton_pair`).
* Request bodies are capped at 16 KiB, must be a JSON object, and are allowlisted
  per endpoint (unknown fields → `unknown_field`).
* Signals are produced only from fresh, complete snapshots. Stale data
  (`stale_market_data`) and missing price/liquidity/24h-volume/pair fields
  (`incomplete_market_data`) are reported as skips — never filled with guesses.

## Residual risks and limits

* **Unverifiable on-chain facts.** Holder concentration, ownership, LP lock,
  honeypot behaviour and taxes cannot be proven from DexScreener data. Every
  signal lists them under `warnings` and `missing_checks`; the score is a
  screening heuristic, not a safety guarantee.
* **SQLite concurrency.** One agent process per database is assumed. The
  overlap lock is in-process only; signals remain deduplicated across processes
  by unique keys, but provider traffic would not be.
* **In-memory history.** Strategy windows reset on restart, so signals are
  absent, not fabricated, until enough observations exist.
* **Rate-limit visibility.** `MarketService` reports a provider 429 as
  `unavailable`, so `ton_zero.agent.market.RateAwareMarketService` preserves the
  original kind. It is wired into `ton_zero/agent/__main__.py`; the agent pauses
  dispatch on a 429 instead of retrying it.
* **No CSP on the static page.** The miniapp does not ship a
  `Content-Security-Policy` header. A strict policy (with `connect-src` for the
  API origin) should be set by the CDN or reverse proxy that serves it.
* **No CSRF token.** Authentication uses a Bearer header (not cookies), which is
  not attached automatically by browsers; combined with the origin allowlist this
  covers the practical risk for the miniapp.
