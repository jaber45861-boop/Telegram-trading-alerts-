# Strategy API (phase 4)

Five endpoints are added by `ton_zero/api/strategy_server.py`. They inherit the
base API's session verification, CORS allowlist, IP throttling, audit log and
JSON envelope, so authentication behaves exactly like the rest of TON ZERO.

## Endpoints

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| GET | `/api/v1/signals` | Bearer session | List the caller's signals |
| GET | `/api/v1/signals/{signal_id}` | Bearer session | One signal, owner only |
| GET | `/api/v1/watchlist` | Bearer session | List the caller's watched tokens |
| POST | `/api/v1/watchlist` | Bearer session | Verify and add a token |
| DELETE | `/api/v1/watchlist/{token_address}` | Bearer session | Remove a token |

`{token_address}` must be URL-encoded; both friendly (`EQ…`/`UQ…`) and raw
(`0:<64 hex>`) forms are accepted and normalised to the raw form as the key.

### GET /api/v1/signals

Query parameters:

| Name | Values | Notes |
| --- | --- | --- |
| `limit` | 1–200, default 50 | clamped server-side |
| `address` | TON address | filter to one token; invalid → 400 |
| `status` | `ACTIVE` / `EXPIRED` | anything else → 400 `invalid_status` |
| `refresh` | `1`/`true`/`yes`/`on` | generate for the caller's watchlist first |

`refresh=1` scans at most five watched tokens in-request, isolates per-token
failures, and returns counters. It needs a non-empty watchlist (400
`empty_watchlist`). Expiry is computed on read, so a listed signal is never
labelled active after `expires_at`.

Response `data`:

```json
{
  "items": [ /* signal objects, see below */ ],
  "count": 2,
  "refresh": {
    "tokens_scanned": 1,
    "created_count": 2,
    "duplicates": 0,
    "skipped_summary": {},
    "errors": []
  },
  "server_time": 1700000000,
  "execution": "paper_only",
  "live_execution": "disabled"
}
```

### Signal object

| Field | Type | Source |
| --- | --- | --- |
| `signal_id` | string `sig_…` | generated per record |
| `user_id` | string | session only (never a header or body) |
| `token_address`, `token_key`, `symbol` | string | market snapshot |
| `pair_address` | string | market snapshot; signal is not produced without it |
| `strategy_name`, `strategy_label` | string | strategy registry |
| `strategy_version` | string | code version (`1.0.0`) |
| `direction` | `buy` / `sell` | strategy signal |
| `signal_strength` | 0–100 | deterministic rule score, **not** a probability |
| `confidence` | `LOW`/`MEDIUM`/`HIGH` | inherited from the risk assessment |
| `risk_score`, `risk_status` | int, string | risk engine |
| `entry_conditions` | list of `{code, condition}` | positive findings only |
| `invalidation_conditions` | list of `{condition}` | strategy invalidation rules |
| `stop_loss` | `{price_usd, distance_pct, basis, modelled: true}` | derived from limits |
| `take_profit_levels` | list of the same shape | derived, `modelled: true` |
| `suggested_position_size` | `{actionable, usd_amount, binding_constraint, caps, notes}` | sizing on the server-side paper account |
| `liquidity` | `{usd, observed_at}` | snapshot |
| `volume` | `{h1_usd, h24_usd, observed_at}` | snapshot |
| `price` | `{usd, observed_at}` | snapshot |
| `source_timestamp`, `generated_at`, `expires_at` | epoch seconds | snapshot / server / TTL |
| `reasoning` | object | strategy findings + risk findings + context |
| `warnings` | list of `{code, message}` | unverifiable checks, confidence, paper-only |
| `status` | `ACTIVE` / `EXPIRED` | computed against `expires_at` |
| `market_source` | object | provider, dex, pair URL, data age, `verified: true`, `estimated: false` |
| `execution` | `paper_only` | constant |

Nothing is fabricated. If price, liquidity, 24h volume or the pair address is
missing, no record is built — the token is reported as a skip instead.

### POST /api/v1/watchlist

Body: `{"address": "<ton address>"}` — one field; unknown fields → 400.

Acceptance order:

1. the address must parse as a TON address (else 400 `validation_error`);
2. re-adding an existing token is idempotent (`created: false`);
3. the per-user limit (default 25) must not be exceeded (422 `watchlist_limit`);
4. the market layer must return a TON pair (404 `pair_not_found`, or 400
   `non_ton_pair` when the provider answers with another chain).

### Errors

| Status | Code | When |
| --- | --- | --- |
| 400 | `validation_error` | invalid address or query |
| 400 | `unknown_field` | body contains unsupported keys |
| 400 | `empty_watchlist` | `refresh=1` with nothing watched |
| 400 | `invalid_status` | unknown `status` filter |
| 400 | `non_ton_pair` | provider returned a non-TON pair |
| 401 | `missing_session` / `invalid_session` | no or forged Bearer token |
| 403 | `live_execution_forbidden` | wallet addresses, BOCs, keys, signatures |
| 403 | `origin_not_allowed` | origin outside the allowlist |
| 404 | `signal_not_found` | unknown id **or** another user's signal |
| 404 | `watchlist_entry_not_found` | nothing to delete for this user |
| 422 | `watchlist_limit` | watchlist full |
| 429 | `rate_limited` | per-IP (base) or per-user (60/min) throttle |

## Deduplication

Each signal carries a `dedupe_key = sha256(user, token, strategy, version,
floor(source_timestamp / ttl))`, backed by a unique index. Re-scanning the same
snapshot therefore returns existing rows instead of creating new ones, and one
strategy cannot emit twice inside a TTL window.

## Integration

`python3 -m ton_zero` serves these routes: `ton_zero/__main__.py` starts
`ton_zero.api.strategy_server`, which subclasses the base API without changing
session verification, CORS, throttling, audit logging or the JSON envelope.
Running `python3 -m ton_zero.api.strategy_server` directly is equivalent.

The HTTP server dispatches `DELETE` to the router, and the CORS preflight
advertises `GET, POST, OPTIONS, DELETE` together with the `Authorization`
header, so the dashboard can remove a watchlist entry cross-origin. Removal stays
user-scoped: another user's address returns the same
`404 watchlist_entry_not_found` as an absent entry.

## Browser client

`ton_meme_trader/webapp/src/views/zero.js` (hash route `#/zero`) consumes this
contract. It reads the API origin from `VITE_TON_ZERO_API` at build time, uses
the HttpOnly session cookie issued by independent sign-in (`#/login`,
`#/register`), and sends `X-CSRF-Token` on writes. It never sends a user id. See
`dashboard.md` and `independent-auth.md`.

## Known limitation

The on-demand `refresh` path keeps observation history in process memory. A
freshly restarted API needs a few polls (at least three observations per token)
before strategies have a window and can emit, exactly like a freshly started
scheduler.
