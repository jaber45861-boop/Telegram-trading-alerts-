import logging
import os
import threading
import time

import gradio as gr
import spaces
from telebot.apihelper import ApiException

import bot

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

# How long to wait (seconds) after a 409 Conflict before retrying getUpdates.
# Telegram keeps the previous long-poll "active" for a short while after a
# restart/overlap, so a brief cooldown is enough to let it release.
CONFLICT_COOLDOWN_SECONDS = 10

_POLLING_LOCK = threading.Lock()
_polling_started = False
_polling_lock_fd = None


def _acquire_process_polling_lock():
    """Prevent multiple processes from polling the same Telegram bot token.

    Returns an open file descriptor on success, or None if another process
    already owns the lock.
    """
    global _polling_lock_fd
    lock_path = os.environ.get("TELEGRAM_POLLING_LOCK_FILE", "/tmp/telegram_polling.lock")
    os.makedirs(os.path.dirname(lock_path) or "/tmp", exist_ok=True)
    fd = open(lock_path, "a+", encoding="utf-8")
    try:
        try:
            import fcntl  # Linux/Unix

            fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:
            # Non-Unix platforms: rely on the in-process guard below.
            pass
    except OSError:
        fd.close()
        return None

    try:
        fd.seek(0)
        fd.truncate()
        fd.write(str(os.getpid()))
        fd.flush()
    except Exception:
        # Lock ownership is what matters; PID write is best-effort.
        pass

    _polling_lock_fd = fd
    return fd


def _remove_webhook_before_polling(retries=3, delay=2.0):
    """Delete any leftover webhook (and pending updates) BEFORE long-polling.

    A stale webhook is one of the causes of 409 Conflict, so we try a few
    times and log exactly what happened instead of failing silently.
    """
    for attempt in range(1, retries + 1):
        try:
            bot.bot.remove_webhook(drop_pending_updates=True)
            logger.info("Telegram webhook removed (drop_pending_updates=True).")
            return True
        except TypeError:
            # Older pyTelegramBotAPI versions may not accept drop_pending_updates.
            try:
                bot.bot.remove_webhook()
                logger.info("Telegram webhook removed.")
                return True
            except Exception as e:
                logger.warning("remove_webhook attempt %d/%d failed: %s", attempt, retries, e)
        except Exception as e:
            logger.warning("remove_webhook attempt %d/%d failed: %s", attempt, retries, e)
        if attempt < retries:
            time.sleep(delay)
    logger.warning(
        "Could not confirm webhook removal; polling will still start — "
        "a 409 conflict will trigger the automatic cooldown handler."
    )
    return False


def _is_conflict_409(exception) -> bool:
    """True when a telebot exception is Telegram's 409 Conflict."""
    if getattr(exception, "error_code", None) == 409:
        return True
    text = str(exception)
    return "409" in text and "Conflict" in text


class ConflictCooldownHandler:
    """telebot exception_handler: cool down briefly on 409 Conflict.

    Returning True tells telebot the error is handled, so infinity_polling
    keeps running (singleton guard stays intact) — we simply wait
    CONFLICT_COOLDOWN_SECONDS before the next getUpdates attempt, giving
    Telegram time to release the previous session (restart overlap) or to
    clear a leftover webhook (which we also try to re-delete here).
    """

    def handle(self, exception) -> bool:
        if not _is_conflict_409(exception):
            # telebot routes EVERY handler/polling exception through this
            # callback when one is installed, and ignores the return value
            # (no default logger.error either). Without this line a non-409
            # error inside any message handler would vanish completely:
            # no traceback in the logs AND no reply to the user.
            logger.error(
                "Telegram exception (non-409) received by exception_handler: %r",
                exception,
                exc_info=True,
            )
            return False
        description = str(getattr(exception, "description", "") or exception)[:200]
        logger.warning(
            "409 Conflict from Telegram: %s — waiting %d seconds before retrying "
            "(single-instance guard still held).",
            description,
            CONFLICT_COOLDOWN_SECONDS,
        )
        # Best effort: a leftover webhook is a common cause — clear it again.
        try:
            bot.bot.remove_webhook(drop_pending_updates=True)
        except Exception:
            pass
        time.sleep(CONFLICT_COOLDOWN_SECONDS)
        return True


def _run_telegram_bot():
    """Run monitoring + Telegram long-polling in a single background thread."""
    # 1) Remove any stale webhook / pending updates before starting long polling.
    #    A leftover webhook or pending getUpdates session can contribute to 409 conflicts.
    _remove_webhook_before_polling()

    # 2) On 409 Conflict: wait a short cooldown before retrying (see handler).
    bot.bot.exception_handler = ConflictCooldownHandler()

    # 3) Start the continuous monitoring loop (internally guarded against duplicates).
    bot.start_monitoring()

    # infinity_polling already retries internally (with its own exponential
    # backoff); we keep a single controlled outer loop as a safety net so the
    # polling thread cannot die silently. The singleton guards ensure this
    # loop is never started twice.
    while True:
        try:
            logger.info("Starting Telegram infinity_polling (single guarded instance).")
            bot.bot.infinity_polling(
                timeout=30,
                long_polling_timeout=30,
                logger_level=logging.INFO,
                skip_pending=False,
            )
            # infinity_polling should block forever; if it returns, log and restart.
            logger.warning("infinity_polling returned unexpectedly; restarting in 5s.")
        except ApiException as e:
            # Safety net: normally the ConflictCooldownHandler already deals
            # with 409 inside telebot; this catches it if it ever escapes.
            if _is_conflict_409(e):
                logger.warning(
                    "409 Conflict caught at polling loop; cooling down %d seconds before retry.",
                    CONFLICT_COOLDOWN_SECONDS,
                )
                time.sleep(CONFLICT_COOLDOWN_SECONDS)
            else:
                logger.error("infinity_polling ApiException: %s. Restarting in 5s...", e)
                time.sleep(5)
        except Exception as e:
            logger.error("infinity_polling crashed: %s. Restarting in 5s...", e)
            time.sleep(5)


def start_polling_once():
    """Start Telegram polling at most once per process, and at most once per container.

    Guards against:
    - repeated calls in the same module
    - duplicate module imports in the same process (module-level globals duplicated)
    - two processes in the same container trying to poll the same bot token
    """
    global _polling_started
    with _POLLING_LOCK:
        if _polling_started:
            logger.info("Telegram polling already started in this process; skipping duplicate start.")
            return False

        # Cross-module-duplicate guard (same process, different module object).
        env_flag = "TELEGRAM_POLLING_STARTED_PID"
        started_pid = os.environ.get(env_flag)
        if started_pid == str(os.getpid()):
            logger.info("Telegram polling already marked started in pid=%s; skipping duplicate start.", started_pid)
            _polling_started = True
            return False

        lock_fd = _acquire_process_polling_lock()
        if lock_fd is None:
            logger.warning(
                "Telegram polling lock is held by another process; skipping polling start in pid=%s.",
                os.getpid(),
            )
            return False

        os.environ[env_flag] = str(os.getpid())
        _polling_started = True
        t = threading.Thread(target=_run_telegram_bot, daemon=True, name="telegram-polling")
        t.start()
        logger.info("Telegram polling thread started (pid=%s).", os.getpid())
        return True


# Start once at import time, but guarded so repeated imports do not spawn
# duplicate polling threads (which would cause Telegram 409 getUpdates conflicts).
start_polling_once()


@spaces.GPU
def health_ping():
    return "Running"


with gr.Blocks() as demo:
    gr.Markdown("## \u2605\ufe0f TON Trading Alerts Bot is Running!")


if __name__ == "__main__":
    demo.launch(server_name="0.0.0.0", server_port=7860)
