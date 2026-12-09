import threading
import time
import logging
import gradio as gr
import spaces
import bot

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


def _run_telegram_bot():
    try:
        bot.bot.remove_webhook()
    except Exception:
        pass
    bot.start_monitoring()
    while True:
        try:
            bot.bot.infinity_polling(none_stop=True, interval=0, timeout=30)
        except Exception as e:
            logger.error(f"infinity_polling stopped: {e}. Restarting in 5s...")
            time.sleep(5)


threading.Thread(target=_run_telegram_bot, daemon=True).start()


@spaces.GPU
def health_ping():
    return "Running"


with gr.Blocks() as demo:
    gr.Markdown("## \u2605\ufe0f TON Trading Alerts Bot is Running!")


demo.launch(server_name="0.0.0.0", server_port=7860)
