# TON ZERO API — deployment package

Self-contained, paper-only deployment of the TON ZERO API. This archive is the
whole application: the `ton_zero/` runtime package, `requirements.txt`, a
production `Dockerfile`, and this README. Upload the ZIP to your host; extracting
it into the host root gives the layout below. No files need to be collected
individually.

```
ton_zero/                 runtime package (complete, no tests)
requirements.txt          standard-library only: installs nothing
Dockerfile                python:3.11-slim image, verified entry point
.dockerignore             keeps local state out of the image
README.md                 this file
MANIFEST.md               every file + its original source path + SHA-256
```

## Entry point

```bash
python -m ton_zero.api.strategy_server
```

This is the package's real module entry point. `python -m ton_zero` starts the
same server. The process validates configuration first and exits with code 2
before binding a port if configuration is invalid.

## Required configuration

| Variable | Required | Meaning |
| --- | --- | --- |
| `TON_ZERO_SESSION_SECRET` | **yes** | Session signing secret, at least **32 bytes**. Generate it once and keep it stable across restarts (changing it logs everyone out). **No value is included in this package.** |
| `TON_ZERO_ENV` | yes | Must be `production`. The Dockerfile sets it; keep it. |
| `TON_ZERO_HOST` | yes | `0.0.0.0` so the platform can reach the process. Set in the Dockerfile. |
| `PORT` | platform | The platform-provided port. Read before the app's own default (8787), so the platform's value wins. |
| `TON_ZERO_DB` | no | SQLite path, default `/data/ton_zero.sqlite3`. Put it on persistent storage if the platform offers one. |
| `TON_ZERO_ALLOWED_ORIGINS` | no | Comma-separated HTTPS origins allowed by CORS. Production refuses `http://`, `localhost` and wildcards. |
| `TON_ZERO_GOOGLE_CLIENT_ID` / `_SECRET` / `_REDIRECT_URI` | no | Only for Google sign-in. Leave unset to disable Google and use email + password only. |

`TON_ZERO_SIGNUP=closed` is set in the Dockerfile. This is a real variable read
by `ton_zero/config.py`, and `Settings.signup_allowed` returns `False` in
production regardless of it — public registration is closed by construction.
There is **no** `PAPER_ONLY` or `PUBLIC_REGISTRATION` variable in this codebase:
paper mode is a compile-time constant (`TRADING_MODE = "paper_only"` in
`ton_zero/__init__.py`) and cannot be switched on by configuration.

Secret values are provided by the hosting platform's environment/secret store.
Do not bake them into the image, do not commit them, and do not pass them on a
command line that other users on the host can read from `ps`.

## Start with Docker (recommended)

```bash
# from the directory containing this README
docker build -t ton-zero-api .

docker run -d --name ton-zero-api \
  -p 8080:8080 \
  -e TON_ZERO_SESSION_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  -e TON_ZERO_ALLOWED_ORIGINS="https://market-tasks.com,https://www.market-tasks.com" \
  -v ton_zero_data:/data \
  ton-zero-api
```

On a platform, set `TON_ZERO_SESSION_SECRET` (and any optional variables) in the
platform's environment settings and expose the container port `8080`; the
platform's `PORT` is picked up automatically.

## Start without Docker

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt          # no-op: stdlib only
export PYTHONPATH="$PWD"
export TON_ZERO_ENV=production
export TON_ZERO_HOST=0.0.0.0
export TON_ZERO_SIGNUP=closed
export TON_ZERO_DB="$PWD/data/ton_zero.sqlite3"
export TON_ZERO_SESSION_SECRET="<at least 32 random bytes>"
export PORT=8080
python -m ton_zero.api.strategy_server
```

## Health endpoints (the application's real ones)

| Route | Behaviour |
| --- | --- |
| `GET /health` | Liveness. `200`, never touches the database. |
| `GET /api/v1/health` | Readiness. `200` when SQLite is reachable and healthy, `503` with `Retry-After: 5` otherwise. The Dockerfile's `HEALTHCHECK` uses this route. |

```bash
curl -sS http://127.0.0.1:8080/health
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/api/v1/health
```

## Create the first account

Public registration is closed in production, so the first account (and every
later one) is created by the operator on the host. The CLI requires an
interactive terminal and never accepts a password as an argument:

```bash
docker exec -it ton-zero-api python -m ton_zero.admin create-user
# without Docker:
TON_ZERO_ENV=production TON_ZERO_DB=/data/ton_zero.sqlite3 python -m ton_zero.admin create-user
```

Reset a password the same way with `python -m ton_zero.admin set-password`.

## Security properties kept by this package

- Paper trading only: `TRADING_MODE = "paper_only"` is a module constant; no
  module can sign or send a transaction, and no wallet key is read.
- Live execution is rejected at the API boundary: order payloads carrying
  `boc`, `private_key`, `seed_phrase`, `wallet_address`, `signature` or
  `mode: live` fail with `live_execution_forbidden` (403) and are audited.
- Public registration closed in production; accounts come from the operator CLI.
- Session authentication (HttpOnly cookie + session-bound CSRF token for
  cookie-authenticated state changes, bearer sessions exempt), CORS allowlist,
  per-IP and per-user rate limits, per-user data isolation, server-side risk
  limits enforced by the paper engine.
- Configuration fails closed: missing/short `TON_ZERO_SESSION_SECRET`, an
  unknown `TON_ZERO_ENV`, `TON_ZERO_SIGNUP=open` in production, or HTTP/localhost
  origins abort startup with exit code 2.

## Persistence

SQLite lives at `TON_ZERO_DB`. If the container filesystem is replaced on
redeploy, mount a volume at `/data` (or point `TON_ZERO_DB` at a persistent
path); otherwise paper accounts and history are lost on each deploy. This
service is single-writer: run exactly one replica against one database file.

## Verify the package yourself

```bash
python3 -c "import ton_zero, ton_zero.api.strategy_server; print(ton_zero.TRADING_MODE)"
python3 -m compileall -q ton_zero && echo "compile ok"
TON_ZERO_ENV=production TON_ZERO_SESSION_SECRET=x python3 -m ton_zero.api.strategy_server; echo "exit=$?"   # expect 2: secret too short
```

`MANIFEST.md` lists every file with its original repository path and SHA-256, so
the archive can be checked against `feature/ton-zero-agent`.
