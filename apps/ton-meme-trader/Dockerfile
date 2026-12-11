# TON ZERO API — paper-only. Back4App Containers builds this file from the
# repository root. Only the API runs here; the Netlify site stays as it is.
FROM python:3.11-slim

WORKDIR /app

# requirements.txt currently contains no third-party packages (the API is
# standard-library only). The step stays so a future dependency is installed by
# the same build instead of silently diverging from the Dockerfile.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8080

# Configuration read by ton_zero/config.py.
#
# PAPER_ONLY and PUBLIC_REGISTRATION from the original baseline are NOT read
# anywhere in this codebase: paper mode is a constant (TRADING_MODE in
# ton_zero/__init__.py) and public signup is enforced by TON_ZERO_SIGNUP plus
# the production gate in Settings.signup_allowed. Setting them here would only
# create false assurance, so the variables below are the real ones.
ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    TON_ZERO_ENV=production \
    TON_ZERO_HOST=0.0.0.0 \
    TON_ZERO_SIGNUP=closed \
    TON_ZERO_ALLOWED_ORIGINS=https://market-tasks.com,https://ton-meme-trader.netlify.app \
    TON_ZERO_DB=/data/ton_zero.sqlite3 \
    PORT=8080

# /data is created by the application on startup (Database.__init__). On
# Back4App the container filesystem is replaced on redeploy, so SQLite there is
# NOT durable; see docs/private-validation.md.

# TON_ZERO_SESSION_SECRET is deliberately absent: provide it as a platform
# secret (>= 32 bytes, stable across restarts). Without it the process exits
# with code 2 before binding a port.

CMD ["python", "-m", "ton_zero.api.strategy_server"]
