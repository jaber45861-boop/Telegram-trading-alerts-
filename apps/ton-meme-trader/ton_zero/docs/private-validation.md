# Private validation phase (phase م‑1)

TON ZERO is prepared for a single closed operator account. This phase only
covers **who may sign in**: public registration is closed in production and the
first account is created from the server shell. Hosting, DNS, backups and Google
sign-in are **not** part of this phase.

## Guarantees

- `TON_ZERO_ENV=production` ⇒ `Settings.signup_allowed` is `False` regardless of
  `TON_ZERO_SIGNUP`. `POST /api/v1/auth/register` returns
  `403 registration_closed` before the request body is read, so a closed
  deployment never reveals whether an address exists.
- `TON_ZERO_SIGNUP=open` in production is a configuration problem and the
  process exits with code 2 — the server cannot be started in a state that
  contradicts the policy.
- `TON_ZERO_SIGNUP=closed` also closes signup in `development`/`test`, which is
  how the suite exercises the production behaviour.
- No allowlist and no secondary accounts in this phase.

## Environment

```
TON_ZERO_ENV=production
TON_ZERO_SESSION_SECRET=<32+ random bytes, stable across restarts>
TON_ZERO_DB=/var/data/ton_zero.sqlite3
TON_ZERO_ALLOWED_ORIGINS=https://market-tasks.com,https://www.market-tasks.com
TON_ZERO_SIGNUP=closed
```

## Create the first account (on the server)

Run where the database lives (for example a host shell, not a laptop pointing at
a copy):

```bash
python3 -m ton_zero.admin create-user
```

The command asks for the email, then the password twice through `getpass`:
no argument carries the password, nothing is echoed, and nothing is written to
stdout/stderr or the audit table. It writes to `TON_ZERO_DB` only, prints the
`usr_…` id and the database path, and refuses an address that already exists.
`TON_ZERO_SESSION_SECRET` is not required (no session is created), but every
other configuration problem still blocks the command.

### No terminal, no password

`getpass` normally falls back to reading `stdin` when it cannot open the
terminal — which would accept a password piped in from a script, a file, a CI
log or the shell history. Both commands therefore check for a real terminal
first and exit with code 2 **before** asking for the email, so nothing is read
and no database file is created:

```bash
printf 'owner@example.com\nsecret1\nsecret1\n' | python3 -m ton_zero.admin create-user
echo "exit=$?"   # 2
# خطأ: إدخال كلمة المرور يتطلب طرفية تفاعلية (TTY)...
```

### Manual check on a real TTY (once, on the server)

```bash
# 1. Run it from an interactive SSH session, not through a pipe:
python3 -m ton_zero.admin create-user
# 2. Type the email, then the password and its confirmation.
#    Expected: no characters appear (no echo), no GetPassWarning is printed,
#    and the command prints the usr_… id plus the database path.
# 3. Confirm the password left no trace:
history | tail -5                      # no password there
grep -c '<the-password>' "$TON_ZERO_DB" || echo "0 occurrences in the database file"
# 4. Confirm it works: sign in with it, then reset it:
python3 -m ton_zero.admin set-password  # must also show no echo
```

## Recover access

```bash
python3 -m ton_zero.admin set-password
```

Reads the email, asks for the new password twice with the same policy, stores a
new salted hash and **revokes all sessions of that user**. The audit table gets
`password_reset_admin` with the revoked-session count and no password material.

## Verify

```bash
# 1. registration is refused
curl -s -o /dev/null -w '%{http_code}\n' -X POST https://<api-host>/api/v1/auth/register \
  -H 'content-type: application/json' -d '{"email":"x@example.com","password":"longpassword1"}'
# 201 in development, 403 in production

# 2. the operator account can sign in and use the panel
curl -si -X POST https://<api-host>/api/v1/auth/login \
  -H 'content-type: application/json' -d '{"email":"<operator>","password":"<password>"}'
# 200 + tz_session/tz_csrf cookies; then GET /api/v1/auth/me with the cookies

# 3. the suite
python3 -m unittest discover -s ton_zero/tests -t .
```

## Phase م‑2 — API on Render + `api.market-tasks.com`

Everything below is prepared in the repository, **nothing is deployed here**:
DNS, the Render service and the secrets need your explicit go-ahead.

### 1. DNS (manual)

| Record | Name | Value | TTL |
| --- | --- | --- | --- |
| CNAME | `api` | `<service-name>.onrender.com` | 300 |

Render issues the TLS certificate once the custom domain is added and the CNAME
resolves. Keep the panel on `market-tasks.com`: the API on a subdomain of the
same registrable domain keeps `SameSite=Lax` cookies working for
`fetch(credentials: "include")`.

### 2. Render service (manual)

`render.yaml` describes it: Python runtime, `0.5c-512mb` (legacy `starter`),
**one** instance, 1 GB disk at `/var/data`, `python3 -m ton_zero`,
health check `/api/v1/health`, auto-deploy off. Do not scale to two instances:
the disk and SQLite are single-writer.

### 3. Environment (names only)

| Key | Value |
| --- | --- |
| `TON_ZERO_ENV` | `production` |
| `TON_ZERO_HOST` | `0.0.0.0` |
| `TON_ZERO_DB` | `/var/data/ton_zero.sqlite3` |
| `TON_ZERO_ALLOWED_ORIGINS` | `https://market-tasks.com,https://www.market-tasks.com` |
| `TON_ZERO_SIGNUP` | `closed` |
| `TON_ZERO_SESSION_SECRET` | **secret** — ≥ 32 bytes, stable across restarts, entered in the dashboard |
| `TON_ZERO_GOOGLE_CLIENT_ID` | optional, secret-by-deployment — Google stays off in this phase |

No value is committed to git; `render.yaml` marks the secrets `sync: false`.

### 4. Cookies, CORS, CSRF

The code already enforces all three; this phase only verifies them over HTTPS:

- Cookies: `tz_session` `HttpOnly` + `SameSite=Lax` + `Secure` in production
  (`TON_ZERO_COOKIE_SECURE=0` cannot remove `Secure` there); `tz_csrf` readable
  by the panel; `Path=/`; no `Domain` attribute (host-only).
- CORS: the exact allowlisted origin is echoed with
  `Access-Control-Allow-Credentials: true` and `Vary: Origin`; never `*`.
- CSRF: double submit (`tz_csrf` + `X-CSRF-Token`); the token is also returned
  in the login/register body and by `GET /api/v1/auth/csrf`, so the subdomain
  never needs to read a cookie it cannot see.

### 5. Health probe (liveness vs readiness)

Two public probes, both return no session, no account data, no configuration
values, no secrets:

| Path | Role | Behaviour |
| --- | --- | --- |
| `GET /health` | **liveness** | always `200`; no database call (a DB hiccup must not restart the process); payload = `service`, `version`, `trading_mode`, `live_execution` |
| `GET /api/v1/health` | **readiness** | `200` when the database responds and is healthy (payload adds `uptime_seconds`, `database {ok, schema_version}`, `providers`); `503` otherwise, with `Retry-After: 5` |

Render's built-in HTTP check points at `/api/v1/health` (readiness).

### 6. Frontend

Set `VITE_TON_ZERO_API=https://api.market-tasks.com` in the Netlify build
environment and redeploy the static site. The value is public (not a secret).

### 7. Acceptance checks after the (separately approved) deploy

```bash
curl -s https://api.market-tasks.com/api/v1/health | python3 -m json.tool
curl -si -X POST https://api.market-tasks.com/api/v1/auth/register \
  -H 'content-type: application/json' -d '{"email":"x@example.com","password":"longpassword1"}' \
  | head -1                        # 403 registration_closed
curl -si -X OPTIONS https://api.market-tasks.com/api/v1/meta \
  -H 'origin: https://market-tasks.com' -H 'access-control-request-method: GET' \
  | grep -i 'access-control'
```

## Invariants that must stay true

- `TRADING_MODE == "paper_only"` and no live execution path.
- `EXECUTION_ENABLED === false` in the web app.
- No wallet keys, signatures or order submission anywhere in this phase.
