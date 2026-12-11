# TON ZERO dashboard

The miniapp exposes the agent panel at hash route `#/zero` (nav label «الوكيل»).
It is a client of the TON ZERO HTTP API and nothing else: no wallet connection,
no signing, no order path, and no way to enable live execution.

Files:

| Path | Purpose |
| --- | --- |
| `ton_meme_trader/webapp/src/views/zero.js` | route view, state machine, rendering |
| `ton_meme_trader/webapp/src/views/zero.css` | scoped styles built on the app's tokens |
| `ton_meme_trader/webapp/src/lib/zero-api.js` | API client, session handling, normalisation |
| `ton_meme_trader/webapp/tests/zero.mjs` | offline client + wiring tests |

## States

The panel renders one of three states and never invents data:

| State | Condition | What it shows |
| --- | --- | --- |
| Invalid base URL | `VITE_TON_ZERO_API` is set to something that is neither `https://`/`http://` nor a same-origin path | setup steps naming the build variable and `TON_ZERO_ALLOWED_ORIGINS`; no network calls |
| Session required | API configured, but there is no valid session | gate linking to `#/login?next=/zero` and `#/register` |
| Live data | session minted | KPIs, signal cards and the server-side watchlist |

## What is shown

* **KPIs:** service version/mode from `GET /health`, the scheduler's last run,
  active/expired signal counts, watchlist usage against the server limit.
* **Signals:** strategy label, direction, strength, confidence, risk score,
  price, liquidity, 24h volume, modelled stop-loss/take-profit, suggested paper
  size, entry conditions, invalidation conditions and warnings (expandable).
* **Watchlist:** the server-side list for the session user, with add and remove.

Filters (direction, status) are applied in the browser to the loaded page of
signals; the list is capped at 50 items per request.

## Configuration

| Name | Side | Meaning |
| --- | --- | --- |
| `VITE_TON_ZERO_API` | build-time (Vite) | origin of this API, e.g. `https://zero.example.com` or the same-origin path `/tz-api`; unset means the site origin (rewrites `/api`, `/ton_zero`) |
| `TON_ZERO_ALLOWED_ORIGINS` | server | must include the dashboard origin |

`VITE_TON_ZERO_API` is compiled into the bundle, so changing it requires a
rebuild. It is a public origin, not a secret. No server secret is ever compiled
into the miniapp.

## Session model

1. The visitor signs in at `#/login` or `#/register` (email/password or Google).
2. The API answers with `Set-Cookie: tz_session=…; HttpOnly; SameSite=Lax` plus a
   readable `tz_csrf` cookie.
3. Every request sends `credentials: "include"`; state-changing calls add
   `X-CSRF-Token` from `tz_csrf`. No token is written to `localStorage`,
   `sessionStorage`, or the URL.
4. `#/zero` calls `GET /api/v1/auth/me` first; `401` redirects to
   `#/login?next=/zero`.

The API resolves the user from the server-side session row only, so the panel
cannot read another user's signals or watchlist.

## Endpoints used

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | service version, mode, scheduler last run (no auth) |
| `POST` | `/api/v1/auth/login` | email/password sign-in |
| `POST` | `/api/v1/auth/register` | create an account |
| `POST` | `/api/v1/auth/logout` | revoke the current session |
| `GET` | `/api/v1/auth/me` | current account + CSRF token |
| `GET` | `/api/v1/meta` | strategy catalogue and watchlist limit |
| `GET` | `/api/v1/signals` | list signals; `refresh=1` generates for watched tokens |
| `GET` | `/api/v1/watchlist` | list watched tokens |
| `POST` | `/api/v1/watchlist` | verify and add a token |
| `DELETE` | `/api/v1/watchlist/{address}` | remove a token (user-scoped) |

## Behaviour notes

* **Refresh now** calls `GET /api/v1/signals?refresh=1`, which scans at most five
  watched tokens in-request. It requires a non-empty watchlist.
* **Auto-refresh** is off by default; when enabled it polls every 30 seconds and
  pauses while the tab is hidden.
* The agent's strategy history lives in server memory, so a freshly started
  service needs a few observations per token before signals appear. An empty
  list is a valid state, not an error.

## Verification

```bash
cd ton_meme_trader/webapp
npm ci
npm test                 # smoke + zero + auth suites (offline)
npm run build            # production bundle
```

The auth suite checks the credentialed client, CSRF headers, route protection and
the login/register pages. A Chromium pass against the built bundle still covers
cross-origin `GET`/`POST`, CORS preflight for `DELETE`, real `DELETE` removal,
desktop (1440×900) and mobile (390×844) layout, and console cleanliness.

## Limits

* Google sign-in needs `VITE_GOOGLE_CLIENT_ID` and a server-side
  `TON_ZERO_GOOGLE_CLIENT_ID`; without them the Google button is hidden and the
  route answers `503 google_not_configured`.
* Password reset / email verification are not implemented; see
  `independent-auth.md`.
* Signals are listed, never executed. `execution` is `paper_only` and
  `live_execution` is `disabled` at the API contract level.
* The panel does not export data or place paper orders; it reads signals and
  manages the agent watchlist.
