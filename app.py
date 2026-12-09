import threading
import gradio as gr
import spaces
import bot


def _run_telegram_bot():
    bot.start_monitoring()
    bot.bot.infinity_polling(none_stop=True, interval=0, timeout=30)


threading.Thread(target=_run_telegram_bot, daemon=True).start()


@spaces.GPU
def health_ping():
    return "Running"


with gr.Blocks() as demo:
    gr.Markdown("## 🚀 TON Trading Alerts Bot is Running!")

demo.launch(server_name="0.0.0.0", server_port=7860)
