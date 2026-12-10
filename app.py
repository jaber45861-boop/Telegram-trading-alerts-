import logging
import os
import threading
import time

import gradio as gr
import spaces

import bot

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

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


def _run_telegram_bot():
    """Run monitoring + Telegram long-polling in a single background thread."""
    # Remove any stale webhook / pending updates before starting long polling.
    # A leftover webhook or pending getUpdates session can contribute to 409 conflicts.
    try:
        bot.bot.remove_webhook(drop_pending_updates=True)
        logger.info("Telegram webhook removed (drop_pending_updates=True).")
    except TypeError:
        # Older pyTelegramBotAPI versions may not accept drop_pending_updates.
        try:
            bot.bot.remove_webhook()
            logger.info("Telegram webhook removed.")
        except Exception:
            pass
    except Exception as e:
        logger.warning("remove_webhook failed before polling (continuing): %s", e)

    bot.start_monitoring()

    # infinity_polling already retries internally, but we keep a single controlled
    # outer loop as a safety net so the polling thread cannot die silently.
    # The singleton guards ensure this loop is never started twice.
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
