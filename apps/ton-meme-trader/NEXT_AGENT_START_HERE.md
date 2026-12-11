# NEXT AGENT — START HERE

## 1. Identity

TON Meme Trader — paper-only TON memecoin research/trading project.
Repo: `https://github.com/jaber45861-boop/TON-Meme-Trader`
Branch: **`feature/ton-zero-agent`** (never work on `main`).

## 2. Read first

1. `AGENT_HANDOFF.md` — verified state, known issues, pending decisions.
2. `ton_zero/README.md` and `ton_zero/docs/` — agent architecture and API contract.
3. `ton_meme_trader/README.md` — legacy bot + miniapp.

## 3. Current position

- HEAD: `cca164f` (merge of local fixes/docs with remote standalone auth work).
- Base: `origin/main` = `c37f672`; branch is 12 ahead / 0 behind, pushed and verified.
- Working tree clean.

## 4. Run and test

```bash
# agent suite (267 tests)
python3 -m unittest discover -s ton_zero/tests -t .

# legacy bot suite (4 tests) — isolate the sqlite side effect
DB_PATH="$(mktemp -d)/t.sqlite3" python3 -m unittest discover -s ton_meme_trader/tests -t .

# miniapp
cd ton_meme_trader/webapp
node tests/zero.mjs      # 13/13
node tests/auth.mjs      # 14/14
node tests/smoke.mjs     # 13/13
npm run build            # dist/
```

Claude/agent note: importing `ton_meme_trader` writes `./data/ton_meme_trader.sqlite3`
by design; that file is git-ignored.

## 5. What is incomplete

- Root `.gitignore` missing → `ton_zero/__pycache__/` dirties `git status`.
- Local bot has no stop-loss / take-profit / alert tests.
- `RiskLimits` defaults are 20% loss per trade, 60% exposure, $250 per position —
  **do not change without owner approval**.
- `ton_meme_trader/tonzero/` (the earlier "local implementation") is absent from
  this repository and its entire history; recovery is an owner decision.
- `ton_zero` and the miniapp are not merged; keep them independent.
- Session auth is HttpOnly cookie + `X-CSRF-Token` (`tz_csrf`); Google sign-in and
  password hashing live in `ton_zero/api/{oauth,passwords}.py`. Do not weaken it.

## 6. Do first

Small, safe, verified unit: add a root `.gitignore` covering `__pycache__/`,
`*.pyc` and `.pytest_cache/` (no code or trading behavior change), rerun both Python
suites, commit with a focused message, push the branch.

## 7. Do not

- Do not touch `main`, force push, rebase, reset, clean, delete branches/files, or
  extract/remove `TON_ZERO_MVP.zip`.
- Do not enable live trading, wallets, signing or broadcasting; keep
  `TRADING_MODE = "paper_only"` and `live_execution = disabled`.
- Do not change risk limits, auth/session design, or merge the two trees without
  explicit owner approval.
- Do not use `git add .` / `git add -A`; stage explicit paths only.
- Do not claim a test passed unless you ran it in this session.
