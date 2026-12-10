"""Isolated Telegram webhook endpoint for temporary testing on Vercel.

Design constraints (see VERCEL_TESTING.md):
- Vercel-only file. app.py (Hugging Face Space) NEVER imports this module,
  and this module NEVER imports app.py — the permanent polling + monitoring
  design stays untouched and ready for HF.
- Imports bot.py to reuse ALL of its registered handlers/helpers, then
  dispatches each incoming update synchronously. No polling thread, no
  monitoring loop here → nothing on Vercel can fight over getUpdates.
- JSON storage is redirected to /tmp (Vercel's bundle FS is read-only).
  Data on Vercel is ephemeral — fine for command testing.

Endpoints (after deploy):
  GET  https://<project>.vercel.app/api/webhook  → status JSON
  POST https://<project>.vercel.app/api/webhook  → Telegram updates
"""

import hmac
import json
import logging
import os
import sys
from http.server import BaseHTTPRequestHandler

# --- Make the project root importable & redirect JSON storage to /tmp -------
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

# Must be set BEFORE config/storage/bot are imported (load_dotenv never
# overrides existing environment variables).
os.environ.setdefault("STORAGE_FILE", "/tmp/tokens.json")
os.environ.setdefault("STATE_FILE", "/tmp/state.json")

from config import BOT_TOKEN, CHAT_ID  # noqa: E402
import bot as bot_module  # noqa: E402  (registers handlers; does NOT start polling)
from telebot import types  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger("vercel-webhook")

SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"


def _check_secret(headers) -> bool:
    """Validate Telegram's secret_token header when TELEGRAM_WEBHOOK_SECRET is set."""
    expected = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
    if not expected:
        return True  # secret not configured — accept (recommended: set it)
    provided = headers.get(SECRET_HEADER) or headers.get(SECRET_HEADER.lower()) or ""
    return hmac.compare_digest(str(provided), expected)


def process_update(payload: dict) -> None:
    """Dispatch one Telegram update through bot.py's registered handlers.

    Runs handlers SYNCHRONOUSLY (threaded=False) so replies are fully sent
    before the serverless function returns.
    """
    update = types.Update.de_json(payload)
    if update is None:
        logger.warning("Could not parse update payload.")
        return
    tele = bot_module.bot
    was_threaded = tele.threaded
    tele.threaded = False
    try:
        tele.process_new_updates([update])
    finally:
        tele.threaded = was_threaded


def status_payload() -> dict:
    return {
        "ok": True,
        "service": "telegram-webhook-isolated",
        "mode": "webhook (no polling, no monitoring loop)",
        "bot_configured": bool(BOT_TOKEN),
        "chat_configured": bool(CHAT_ID),
        "secret_configured": bool(os.environ.get("TELEGRAM_WEBHOOK_SECRET")),
        "note": "Pause the Hugging Face Space while this webhook is active.",
    }


class handler(BaseHTTPRequestHandler):
    """Vercel file-based Python function (enabled by vercel.json framework: null)."""

    def _send_json(self, status: int, obj: dict) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # status check from the browser or terminal
        self._send_json(200, status_payload())

    def do_POST(self):
        try:
            if not _check_secret(self.headers):
                self._send_json(403, {"ok": False, "error": "invalid secret token"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._send_json(400, {"ok": False, "error": "invalid JSON"})
                return
            try:
                process_update(payload)
            except Exception as e:
                # Never let handler bugs make Telegram re-send the update.
                logger.exception("Update processing failed: %s", e)
            self._send_json(200, {"ok": True})
        except Exception as e:
            logger.exception("Webhook request failed: %s", e)
            try:
                self._send_json(200, {"ok": False})
            except Exception:
                pass

    def log_message(self, fmt, *args):  # route access logs through logging
        logger.info("%s - %s", self.address_string(), fmt % args)
