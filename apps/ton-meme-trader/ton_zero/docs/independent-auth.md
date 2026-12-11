# TON ZERO — independent website authentication

TON ZERO no longer depends on Telegram. Users register and sign in on
`https://market-tasks.com` with an email/password account or with Google, and the
API trusts only a server-side session.

- Branch: `feature/ton-zero-agent`
- Base commit: `08016d7443cb57ed5707fccc0a6b155c64a0fe0b`
- Paper trading only: `TRADING_MODE = "paper_only"`, `EXECUTION_ENABLED = false`

## 1. Architecture

```
browser (#/login, #/register)
   │  POST /api/v1/auth/{register,login,google}   credentials + JSON
   ▼
TonZeroApi ── passwords.py (scrypt)  ── users table
   │       ── oauth.py (Google ID token) ── oauth_identities table
   │       ── SessionManager ── sessions table (hashes only)
   ▼
Set-Cookie: tz_session=<opaque>; HttpOnly; SameSite=Lax; Secure(prod)
Set-Cookie: tz_csrf=<opaque>; SameSite=Lax               (readable)
```

Every protected route resolves the caller with `SessionManager.resolve()`:

1. `Authorization: Bearer <token>` when present (API clients, tests).
2. Otherwise the `tz_session` cookie.

The resolved `user_id` always comes from the `sessions` row. `X-TON-ZERO-USER`,
`X-User-Id`, query parameters and JSON fields are ignored.

## 2. Passwords

`ton_zero/api/passwords.py`

- `hashlib.scrypt`, `N = 2**15`, `r = 8`, `p = 1`, `dklen = 64`, unique 16-byte
  salt per password.
- Stored form: `scrypt$N$r$p$<b64 salt>$<b64 hash>` (parameters travel with the
  hash, so the work factor can be raised later).
- Verification uses `hmac.compare_digest`.
- Unknown accounts run a dummy verification so timing does not reveal existence.
- Policy: 10–200 characters, at least one letter and one digit.
- Hashes and salts never appear in any response or log.

Registration creates a random `usr_<24 hex>` id and the paper account row with
the configured starting balance. The browser never supplies an id.

**Production has no public signup.** `Settings.signup_allowed` is always false
when `TON_ZERO_ENV=production`, so `POST /api/v1/auth/register` returns
`403 registration_closed` before the body is read (a closed deployment does not
reveal whether an address exists). `TON_ZERO_SIGNUP=open` in production is a
configuration problem: startup exits with code 2. The operator creates the
account on the server with `python3 -m ton_zero.admin create-user` and recovers
it with `python3 -m ton_zero.admin set-password`, which also revokes that user's
sessions. Passwords are read with `getpass`, never as arguments.

## 3. Sessions, cookies, CSRF

| Property | Value |
| --- | --- |
| Token | 32 random bytes (`secrets.token_urlsafe(32)`), opaque |
| At rest | HMAC-SHA256 of the token keyed by `TON_ZERO_SESSION_SECRET` |
| Lifetime | `TON_ZERO_SESSION_TTL` (default 43200 s) |
| Cookie | `tz_session`, `HttpOnly`, `SameSite=Lax`, `Path=/`, `Secure` in production |
| CSRF | session-bound token, echoed in readable `tz_csrf`, sent as `X-CSRF-Token` |
| Rotation | a new login revokes the presented cookie session |
| Logout | revokes the row, clears both cookies |
| Expiry | `expires_at` enforced on every request; expired rows purged on login |

CSRF is required for all state-changing requests authenticated by cookie.
`POST /api/v1/auth/{register,login,google}` are exempt because no session exists
yet; they are still origin-checked. Bearer requests are exempt because browsers
never attach the header automatically.

CORS echoes only allowlisted origins, always with
`Access-Control-Allow-Credentials: true`; a wildcard is never emitted.

### Deployment constraint: the API must live on the same site

Both cookies are host-only (`Path=/`, no `Domain=` attribute) and use
`SameSite=Lax`. Browsers only attach them when the request is **same-site** with
the page that made it, so:

| Dashboard | API | Works? |
| --- | --- | --- |
| `https://market-tasks.com` | `https://api.market-tasks.com` | ✅ same registrable domain |
| `http://localhost:5173` | `http://localhost:8787` | ✅ ports are not part of the cookie site |
| `https://market-tasks.com` | `https://ton-zero.onrender.com` | ❌ different site: cookies are third-party and `Lax` blocks them on POST |
| `https://ton-meme-trader.netlify.app` | `https://api.market-tasks.com` | ❌ different site (preview deployments) |

Consequences to plan for:

- Put the API on a subdomain of the dashboard's registrable domain
  (`api.market-tasks.com`), not on an unrelated host. Anything else needs
  `SameSite=None; Secure` plus third-party-cookie allowances, which this service
  deliberately does not implement.
- `TON_ZERO_ALLOWED_ORIGINS` must list the exact dashboard origin
  (`https://market-tasks.com`), and the Google authorised JavaScript origin must
  match it too.
- Because the readable `tz_csrf` cookie also belongs to the API host, JavaScript
  on the dashboard origin cannot read it through `document.cookie`. The token is
  returned by `GET /api/v1/auth/me` and must be sent as `X-CSRF-Token`; the
  dashboard passes it explicitly (`AuthClient.logout({ csrf })`).
- Production cookies are `Secure`, so both origins must be HTTPS; an `http://`
  dashboard cannot authenticate against an HTTPS API.
- A Netlify preview such as `ton-meme-trader.netlify.app` is a different site
  from `market-tasks.com`. Point previews at a preview API on the same site (or
  test locally) instead of the production API, or login will appear to succeed
  and then fail with `401 missing_session` on the next request.

## 4. Google Identity Services

`ton_zero/api/oauth.py` verifies the ID token (the `credential` returned by
Google) on the server:

1. `google-auth` (`google.oauth2.id_token.verify_oauth2_token`) when installed.
2. Otherwise Google's official tokeninfo endpoint
   (`https://oauth2.googleapis.com/tokeninfo`).

Both paths then enforce: `aud == TON_ZERO_GOOGLE_CLIENT_ID`, issuer is
`accounts.google.com` / `https://accounts.google.com`, `exp` not past (120 s
skew), `iat` not in the future, `email_verified` true, non-empty `sub`, and an
optional `nonce` equality check when the client sends one.

### Google Cloud Console setup

1. **APIs & Services → OAuth consent screen**: External, app name `TON ZERO`,
   support email, authorised domains `market-tasks.com` and
   `www.market-tasks.com`. Add scopes `openid`, `.../auth/userinfo.email`,
   `.../auth/userinfo.profile`.
2. **Credentials → Create credentials → OAuth client ID → Web application.**
3. **Authorised JavaScript origins:**
   - `https://market-tasks.com`
   - `https://www.market-tasks.com`
   - `http://localhost:5173` (local Vite only)
4. **Authorised redirect URIs:** only needed for a code flow. The ID-token flow
   used here does not require one; leave it empty unless you add a code flow.
5. Copy the **client ID** into:
   - server: `TON_ZERO_GOOGLE_CLIENT_ID`
   - build: `VITE_GOOGLE_CLIENT_ID` (public value; the button is hidden when
     empty)
6. The **client secret** is not required for this flow and must never be placed
   in Vite variables. If a future code flow needs it, set
   `TON_ZERO_GOOGLE_CLIENT_SECRET` server-side only.

### Account linking

- The stable identity is `(provider="google", subject)`, unique in
  `oauth_identities`; one Google identity maps to at most one user.
- A matching email does **not** auto-link. If a password account already owns the
  email, Google sign-in is refused with `409 account_link_required`.
- Explicit linking: sign in with the password account, then
  `POST /api/v1/auth/google/link` with the Google credential. The verified email
  must equal the account email; the Google subject must not belong to another
  user.

## 5. API contract

All responses keep the `{ ok, data, meta }` envelope.

| Method | Path | Auth | Success | Notes |
| --- | --- | --- | --- | --- |
| `POST` | `/api/v1/auth/register` | none (origin-checked) | `201` | `{user, csrf_token, expires_at, source}` + cookies |
| `POST` | `/api/v1/auth/login` | none (origin-checked) | `200` | same body, rotates any presented session |
| `POST` | `/api/v1/auth/google` | none (origin-checked) | `200`/`201` | `{credential, nonce?}` |
| `POST` | `/api/v1/auth/google/link` | session + CSRF | `200` | links Google to the current account |
| `POST` | `/api/v1/auth/logout` | session + CSRF | `200` | revokes and clears cookies |
| `GET` | `/api/v1/auth/me` | session | `200` | user, expiry, CSRF token, provider flags |
| `GET` | `/api/v1/auth/csrf` | session | `200` | rotates/returns a CSRF token |
| `GET` | `/health` | none | `200` | version, mode, schema version |

Request bodies (allowlisted, unknown fields are `400 unknown_field`):
`{"email","password"}` for register/login, `{"credential","nonce"}` for Google.

Status codes: `400` invalid input, `401` unauthenticated/invalid credentials,
`403` CSRF/origin/forbidden, `404` unknown route or resource, `409` duplicate
email / linking conflict, `429` rate limited, `500` unexpected, `503` provider
not configured (Google). Error bodies are
`{ok:false, error:{code, message, details}}` with Arabic user-facing messages and
no internal details.

Removed: `POST /api/v1/session` (Telegram `initData`).

## 6. Environment

| Variable | Required | Meaning |
| --- | --- | --- |
| `TON_ZERO_ENV` | **always** | `development`, `test` or `production` only; unset or unknown is a startup error (exit 2) |
| `TON_ZERO_DB` | no | SQLite path (default `./ton_zero_data/ton_zero.sqlite3`) |
| `TON_ZERO_SESSION_SECRET` | **always** | ≥ 32 random bytes; keys the session token hash; startup fails without it |
| `TON_ZERO_SIGNUP` | no | `closed` refuses public signup everywhere; production is closed regardless, and `open` there stops startup |
| `TON_ZERO_ALLOWED_ORIGINS` | prod | comma-separated exact origins |
| `TON_ZERO_GOOGLE_CLIENT_ID` | for Google | server-side audience check |
| `TON_ZERO_GOOGLE_CLIENT_SECRET` | no | only for a code flow |
| `TON_ZERO_GOOGLE_REDIRECT_URI` | no | only for a code flow |
| `TON_ZERO_COOKIE_SECURE` | no | force `Secure` cookies outside production |
| `TON_ZERO_SESSION_TTL` | no | session lifetime seconds (default 43200) |
| `TON_ZERO_LOGIN_RATE_LIMIT` | no | credential requests per IP per minute (60) |
| `TON_ZERO_LOGIN_MAX_FAILURES` | no | failed logins per email+IP (8) |
| `TON_ZERO_LOGIN_FAILURE_WINDOW` | no | failure window seconds (900) |
| `TON_ZERO_PORT` / `PORT` | host | bind port; `PORT` is used when `TON_ZERO_PORT` is unset |
| `LOG_LEVEL` | no | logging level |

Removed requirement: `TON_ZERO_TELEGRAM_BOT_TOKEN` (no longer read).
`TON_ZERO_ALLOW_DEV_SESSIONS` / `TON_ZERO_DEV_USER_ID` are gone as well.

Build-time front-end values (public, no secrets): `VITE_TON_ZERO_API`,
`VITE_GOOGLE_CLIENT_ID`.

Generate secrets outside the repository, e.g.
`python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.

## 7. Database migration and rollback

Migration **2** is additive (`storage.py: MIGRATION_2`) and creates `users`,
`sessions`, `oauth_identities`, `login_attempts` plus indexes. Existing tables
(`accounts`, `positions`, `orders`, `analyses`, `audit_log`, signal tables,
watchlists) are untouched, so old accounts and paper trades are preserved.

- Foreign keys are enabled per connection; `sessions` and `oauth_identities`
  cascade on user deletion.
- Email uniqueness is enforced on `email_normalized` (lower-cased, trimmed).
- Only session-token hashes are stored.
- Existing Telegram-era `accounts` rows keep their `user_id` and are never
  reassigned. There are no Telegram-only users in this codebase, so no password
  account is fabricated for any legacy id. If an operator has legacy ids, they
  must be claimed deliberately (create a user row + set `password_hash`, or link
  a Google identity) — never silently.

**Backup before migrating**

```bash
cp ton_zero_data/ton_zero.sqlite3 ton_zero_data/ton_zero.sqlite3.bak-$(date +%Y%m%d%H%M)
# if the file is live, also copy -wal/-shm or use: sqlite3 db ".backup out.db"
```

The migration runs inside `BEGIN IMMEDIATE` with `PRAGMA foreign_keys=ON`,
`busy_timeout=5000` and WAL retained, so a failure rolls back completely.

**Rollback**

1. Stop the service.
2. Restore the backup file (and remove stale `-wal`/`-shm`).
3. Optionally drop the new tables instead of restoring:

```sql
DROP TABLE IF EXISTS login_attempts;
DROP TABLE IF EXISTS oauth_identities;
DROP TABLE IF EXISTS sessions;
DROP TABLE IF EXISTS users;
DELETE FROM schema_version WHERE version = 2;
```

Never drop trading tables during a rollback.

## 8. Frontend

| File | Role |
| --- | --- |
| `src/lib/auth-api.js` | credentialed client, CSRF helper, validation, error mapping |
| `src/views/login.js` | sign-in form, show/hide password, Google |
| `src/views/register.js` | registration, confirm field, strength meter, Google |
| `src/views/auth-ui.js` | shared Google Identity Services button + redirects |
| `src/views/auth.css` | responsive auth styling (existing design tokens) |
| `src/lib/zero-api.js` | dashboard client: `credentials: "include"`, CSRF header |
| `src/main.js` | `#/login`, `#/register` routes and `#/zero` guard |
| `src/views/zero.js` | dashboard uses the session; shows account email + logout |

`#/zero` calls `GET /api/v1/auth/me`; `401` redirects to
`#/login?next=/zero`. Login/register land on `next` (default `/zero`).

## 9. Tests

```bash
python3 -m unittest discover -s ton_zero/tests -t .     # 267 tests
cd ton_meme_trader/webapp && npm test                    # smoke + zero + auth
cd ton_meme_trader/webapp && npm run build
```

New Python suites: `test_password_auth.py`, `test_registration.py`,
`test_google_oauth.py`, `test_user_isolation.py` (plus the rewritten
`test_auth.py` covering session/cookie/CSRF primitives). New front-end suite:
`tests/auth.mjs`.

Google verification is exercised with an injected transport — **mocked, not
verified with real Google credentials**. Database migration is tested with
synthetic databases that already contain accounts and orders.

## 10. Deployment

**API (Render or any Python host)**

- Build command: `pip install -r requirements.txt` (the service is stdlib-only
  today; keep the file if you add `google-auth`).
- Start command: `python3 -m ton_zero.api.strategy_server`
- Environment: `TON_ZERO_ENV=production`, `TON_ZERO_DB=/var/data/ton_zero.sqlite3`
  (persistent disk), `TON_ZERO_SESSION_SECRET`, `TON_ZERO_ALLOWED_ORIGINS`,
  `TON_ZERO_GOOGLE_CLIENT_ID`, optional `TON_ZERO_GOOGLE_CLIENT_SECRET`,
  `TON_ZERO_HOST=0.0.0.0` (Render injects `PORT`, which the service reads).
- Health check path: `/health`.
- Do not deploy with `TON_ZERO_ALLOW_DEV_SESSIONS` (removed) and never commit
  secrets.

**Web app (Netlify)**

`netlify.toml` builds `ton_meme_trader/webapp` with `npm run build` and publishes
`dist`. Set `VITE_TON_ZERO_API=https://<api-origin>` and
`VITE_GOOGLE_CLIENT_ID=<public client id>` in the site environment, then rebuild.

`<api-origin>` must be on the same site as the site's primary domain (see
"Deployment constraint" in §3), e.g. `https://api.market-tasks.com` for
`https://market-tasks.com`. Deploy previews against a preview API on the same
site; otherwise cookie-based sessions cannot work.

## 11. Known limitations

- Google OAuth is verified with a mocked transport in tests; it has **not** been
  verified against real Google credentials.
- Password reset / email verification are not implemented. Until they are, an
  account recovery flow is manual and must be handled by an operator.
- The ID-token flow does not require a client secret; if you switch to a code
  flow, implement and test it separately.
- `nonce` is checked when the client supplies one; Google Identity Services does
  not enforce nonces by default.
- Login throttling is in SQLite and per process, not a distributed limiter.
- Audit log records actions with `user_id`; it is not an immutable append-only
  store.
- Existing Telegram-era rows are left as-is; no automatic conversion is offered.

## 12. Backups of modified files

Original versions of every pre-existing file touched by this change are stored
outside the deployable trees in `_auth_backup/2026-11-09/` at the repository
root (not deployed, not committed):

`auth.py`, `server.py`, `strategy_server.py`, `storage.py`, `config.py`,
`zero-api.js`, `main.js`, `zero.js`, `test_auth.py`, `test_api.py`,
`test_signals_api.py`, `test_wiring.py`.
