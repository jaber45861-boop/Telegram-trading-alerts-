# AGENT HANDOFF — TON Meme Trader

_Last updated: 2026-11-13 (after merge commit `cca164f`)._

This file records **verified** state only. Anything that could not be reproduced is
listed as unverified rather than repeated as fact.

## 1. Repository state

| Item | Value |
| --- | --- |
| Root | `/home/daytona/codebase` |
| Remote | `https://github.com/jaber45861-boop/TON-Meme-Trader.git` |
| Working branch | `feature/ton-zero-agent` |
| HEAD | `cca164f` — merge of local fixes/docs with remote auth work |
| Base (`origin/main`) | `c37f672` — feature branch is 12 ahead / 0 behind (no divergence) |
| Tracked files | 122 |
| Working tree | clean |

`main` must not be changed directly. Do not force push, merge, rebase, reset,
delete branches, or remove untracked files.

Reported hashes `b6f9371…`, `ef56bc7…`, `365276b…` **do not exist** in this clone's
history. Do not treat them as present.

## 2. Implementations present

Two code trees exist; they are independent and must not be merged without owner approval.

### `ton_zero/` — TON ZERO agent (Python, stdlib only)

Research + paper-trading agent: `market/` (DexScreener adapter, rate limits),
`risk/` (0–100 screening score), `strategies/` (five explainable strategies),
`paper/` (Decimal fills, limits, portfolio), `signals/` (records, watchlists,
generation), `api/` (`server.py` HTTP base + `strategy_server.py` router,
`auth.py` sessions, `oauth.py` Google ID tokens, `passwords.py` hashing),
`agent/` (scheduler, CLI entry point), `storage.py`.
Docs in `ton_zero/docs/{strategy-api,scheduler,security-model,dashboard,independent-auth}.md`.

Sessions are HttpOnly cookies from the standalone email/Google auth flow (merged
from `365276b`); state-changing requests require `X-CSRF-Token` from the `tz_csrf` cookie.

### `ton_meme_trader/` — legacy Telegram bot + miniapp

- `ton_meme_trader/ton_meme_trader.py` (803 lines): single-file Telegram bot
  (`telebot`, `sqlite3`), DexScreener market data, **paper** buy/sell in `Store`,
  price alerts. No wallet, no signing, no broadcast, no risk-limit layer.
- `ton_meme_trader/webapp/`: Vite miniapp (TON Connect, charts, trade view) with
  the TON ZERO dashboard in `src/views/zero.js` + `src/lib/zero-api.js`, plus
  email/password and Google sign-in in `src/views/{login,register,auth-ui}.js`
  and `src/lib/auth-api.js`.
- `ton_meme_trader/__init__.py`: package marker added in `68ba548`; re-exports
  `Store`, `TokenMarket`, `to_decimal`, `valid_address` for the test suite.

**Missing tree:** `ton_meme_trader/tonzero/` does not exist in the working tree or
in any commit of this clone (`git log --all -- '*tonzero*'` is empty). The earlier
"local implementation" described in the handoff prompt cannot be inspected here.

`TON_ZERO_MVP.zip` is a tracked 9-file archive of an older MVP
(`ton_zero_agent/…`). It is preserved and not extracted.

## 3. Verified test results (run 2026-11-13)

```bash
python3 -m unittest discover -s ton_zero/tests -t .
# Ran 267 tests — OK

DB_PATH="$(mktemp -d)/t.sqlite3" python3 -m unittest discover -s ton_meme_trader/tests -t .
# Ran 4 tests — OK
```

Frontend (from `ton_meme_trader/webapp`):

```bash
node tests/zero.mjs   # 13/13
node tests/auth.mjs   # 14/14
node tests/smoke.mjs  # 13/13
npm run build         # Vite production build succeeds
```

`zero.mjs` went from 14 to 13 checks because the merged auth work replaced the
Telegram `readInitData` session test (the helper no longer exists) with cookie +
CSRF session coverage; the native `fetch` regression test is still present.

Chromium cross-origin QA (desktop 1440×900 + mobile 390×844: session from
`initData`, GET/POST/DELETE watchlist, CORS, no console errors) passed 9/9 in the
previous session using a temporary harness that was **deleted, not committed**.

Previously reported "146 Python tests / 6 stop-price failures" remain **not
reproducible** here: the local suite contains 4 tests and `ton_meme_trader.py` has
no `stop_price` code. The reported "267 tests" figure is now confirmed for
after the auth merge.

## 4. Security / trading invariants

- `ton_zero/__init__.py`: `TRADING_MODE = "paper_only"`.
- Live execution is refused with `live_execution_forbidden` (see
  `ton_zero/errors.py`, `ton_zero/tests/test_api.py`,
  `ton_zero/tests/test_wiring.py`); API reports `live_execution: "disabled"`.
- No wallet, seed phrase, private key, signing or broadcast path exists in either tree.
- Keep authentication, session handling, CSRF protection and risk checks intact.
- Secrets stay in environment variables; never commit `.env*` or tokens.

## 5. Known issues (verified)

1. **Import side effect:** importing `ton_meme_trader` creates
   `./data/ton_meme_trader.sqlite3` relative to the current directory
   (`store = Store(DB_PATH)` at module import). `ton_meme_trader/.gitignore` covers
   `*.sqlite3`, so the file is ignored, but tests still write to disk. Prefer
   `DB_PATH` pointing at a temp directory when running the suite.
2. **No root `.gitignore`:** `ton_zero/__pycache__/` shows up as untracked after
   running Python tests. `ton_meme_trader/.gitignore` only covers that subtree.
3. **Risk defaults in `ton_zero/limits.py`:** `max_position_usd=250`,
   `max_exposure_pct=0.60`, `max_loss_per_trade_pct=0.20`. These are high for a
   paper product and differ from the previously reported local values; changing
   them is a product decision awaiting owner approval.
4. **Local bot coverage:** only 4 tests; no tests for stop-loss/take-profit or
   alert behaviour.
5. **Deployment config:** `netlify.toml` builds `ton_meme_trader/webapp` → `dist`
   (Node 22). Live site: `https://market-tasks.com` / `https://ton-meme-trader.netlify.app`.

## 6. Decisions awaiting the owner

- Whether to recover the missing `tonzero/` implementation, or treat
  `ton_meme_trader/ton_meme_trader.py` as the canonical local tree.
- Whether to tighten `RiskLimits` defaults (requires approval; trading risk).
- Whether `ton_zero` and the miniapp should ever share an auth/session model.

## 7. Last completed task

`cca164f` — merged `origin/feature/ton-zero-agent` (`365276b`, standalone
email/Google auth) into the local branch without conflicts, preserving local
commits `68ba548` (`ton_meme_trader/__init__.py` test fix) and `c8e9878` (handoff
docs). All suites re-run green after the merge; branch pushed and verified at
`cca164f` on GitHub.

## 8. Next concrete step

Read `NEXT_AGENT_START_HERE.md`, then continue with a small verified unit:
add a root `.gitignore` for `__pycache__/`/`*.pyc` (hygiene, no behavior change),
and keep the local suite green. Do not start risk-limit or merge work without approval.
