# TON ZERO API — paper-only deployment image.
#
# Build from the directory that contains this file (the archive root):
#   docker build -t ton-zero-api .
# Run:
#   docker run -p 8080:8080 -e TON_ZERO_SESSION_SECRET=<32+ random bytes> -v ton_zero_data:/data ton-zero-api
#
# The entry point is the verified module entry point of this package:
#   python -m ton_zero.api.strategy_server
FROM python:3.11-slim

WORKDIR /app

# PYTHONPATH=/app makes `python -m ton_zero...` importable from any working
# directory, including a platform that starts the process somewhere else.
# TON_ZERO_ENV/TON_ZERO_SIGNUP are the real configuration variables read by
# ton_zero/config.py; there are no PAPER_ONLY or PUBLIC_REGISTRATION variables
# in this codebase (paper mode is a constant, see ton_zero/__init__.py).
ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TON_ZERO_ENV=production \
    TON_ZERO_HOST=0.0.0.0 \
    TON_ZERO_SIGNUP=closed \
    TON_ZERO_DB=/data/ton_zero.sqlite3 \
    TON_ZERO_ALLOWED_ORIGINS=https://market-tasks.com,https://www.market-tasks.com \
    PORT=8080

# requirements.txt currently lists no third-party packages; the step stays so a
# future dependency is installed by the same build instead of silently diverging
# from the image. Keep it before COPY so the layer is cacheable.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Only the runtime package is copied. No tests, no docs-only tooling, no
# database, no secrets.
COPY ton_zero ./ton_zero

# The database directory is created by the application at startup if missing.
RUN mkdir -p /data

EXPOSE 8080

# Readiness probe: 200 only when SQLite is reachable and healthy, 503 otherwise.
# This is the application's real endpoint (GET /api/v1/health), not a synthetic one.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os,sys,urllib.request; url='http://127.0.0.1:%s/api/v1/health' % os.environ.get('PORT','8080'); sys.exit(0 if urllib.request.urlopen(url, timeout=4).status==200 else 1)" || exit 1

# TON_ZERO_ENV=production is read by config.py; the process refuses to start
# without TON_ZERO_SESSION_SECRET (>= 32 bytes) and exits with code 2 before
# binding a port. Provide it as a platform secret — never inside this image.
CMD ["python", "-m", "ton_zero.api.strategy_server"]
