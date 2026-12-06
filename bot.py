import os
import time
import json
import threading
import requests
import logging
from flask import Flask
from telebot import TeleBot, types

from config import (
    BOT_TOKEN, CHAT_ID, GECKOTERMINAL_BASE_URL, NETWORK,
    CHECK_INTERVAL, COOLDOWN_PERIOD, RSI_PERIOD, RSI_TIMEFRAME,
    RSI_AGGREGATE, OHLCV_LIMIT, PORT, DEFAULT_TOKENS
)
from storage import load_tokens, save_tokens, load_state, save_state, add_token, remove_token, reset_peak

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Initialize bot
bot = TeleBot(BOT_TOKEN, parse_mode='HTML')

# Flask app for health checks
app = Flask(__name__)

@app.route('/')
def health_check():
    return "Bot is running!", 200

@app.route('/health')
def health():
    return {"status": "ok", "monitored_tokens": len(load_tokens())}, 200

# Global state for monitoring
monitoring_state = {}
monitoring_thread = None
tokens_lock = threading.Lock()


def send_telegram(msg: str, chat_id: str = None) -> bool:
    """Send message via Telegram Bot API."""
    target_chat = chat_id or CHAT_ID
    if not target_chat:
        logger.warning("CHAT_ID not configured, cannot send message")
        return False
    
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        response = requests.post(
            url,
            json={"chat_id": target_chat, "text": msg, "parse_mode": "HTML"},
            timeout=10
        )
        response.raise_for_status()
        return True
    except Exception as e:
        logger.error(f"Telegram Error: {e}")
        return False


def get_top_pool_and_price(contract: str):
    """Get the top liquidity pool and current price for a token contract."""
    url = f"{GECKOTERMINAL_BASE_URL}/networks/{NETWORK}/tokens/{contract}/pools?page=1"
    try:
        response = requests.get(url, timeout=10)
        response.raise_for_status()
        data = response.json()
        pools = data.get("data", [])
        
        if not pools:
            logger.warning(f"No pools found for contract: {contract}")
            return None, None
        
        # Select the first pool (highest liquidity)
        top_pool = pools[0]
        pool_address = top_pool["attributes"]["address"]
        price = float(top_pool["attributes"]["base_token_price_usd"])
        
        return pool_address, price
    except Exception as e:
        logger.error(f"Error fetching pool data for {contract}: {e}")
        return None, None


def calculate_rsi(pool_address: str) -> float:
    """Calculate RSI (14) from 15-minute OHLCV candles."""
    url = f"{GECKOTERMINAL_BASE_URL}/networks/{NETWORK}/pools/{pool_address}/ohlcv/{RSI_TIMEFRAME}?aggregate={RSI_AGGREGATE}&limit={OHLCV_LIMIT}"
    
    try:
        response = requests.get(url, timeout=10)
        response.raise_for_status()
        data = response.json()
        ohlcv_list = data.get("data", {}).get("attributes", {}).get("ohlcv_list", [])
        
        if len(ohlcv_list) < RSI_PERIOD + 1:
            logger.warning(f"Insufficient OHLCV data for RSI calculation: {len(ohlcv_list)} candles")
            return None
        
        # Reverse to get chronological order (oldest first)
        ohlcv_list.reverse()
        closes = [float(candle[4]) for candle in ohlcv_list]
        
        gains, losses = [], []
        for i in range(1, len(closes)):
            diff = closes[i] - closes[i - 1]
            gains.append(max(diff, 0))
            losses.append(max(-diff, 0))
        
        avg_gain = sum(gains[-RSI_PERIOD:]) / RSI_PERIOD
        avg_loss = sum(losses[-RSI_PERIOD:]) / RSI_PERIOD
        
        if avg_loss == 0:
            return 100.0
        
        rs = avg_gain / avg_loss
        rsi = 100 - (100 / (1 + rs))
        return round(rsi, 2)
    except Exception as e:
        logger.error(f"Error calculating RSI for pool {pool_address}: {e}")
        return None


def format_price(price: float) -> str:
    """Format price with appropriate precision."""
    if price >= 1:
        return f"${price:.4f}"
    elif price >= 0.0001:
        return f"${price:.8f}"
    else:
        return f"${price:.12f}"


def check_token(token: dict):
    """Check a single token for alert conditions."""
    name = token["name"]
    contract = token["contract"]
    target_price = token["target_sell_price"]
    trailing_drop = token["trailing_drop_pct"]
    rsi_overbought = token["rsi_overbought"]
    
    try:
        pool_addr, price = get_top_pool_and_price(contract)
        if not pool_addr or not price:
            return
        
        rsi = calculate_rsi(pool_addr)
        
        with tokens_lock:
            if name not in monitoring_state:
                monitoring_state[name] = {"peak_price": 0.0, "last_alert_time": 0, "pool": pool_addr}
            
            state = monitoring_state[name]
            current_peak = state["peak_price"]
            
            # Update peak price if current price is higher
            if price > current_peak:
                state["peak_price"] = price
                current_peak = price
                state["pool"] = pool_addr
            
            drop_from_peak = ((current_peak - price) / current_peak) * 100 if current_peak > 0 else 0
            now = time.time()
            
            is_overbought_reversal = (
                rsi is not None and 
                rsi >= rsi_overbought and 
                drop_from_peak >= trailing_drop
            )
            is_target_hit = price >= target_price
            
            if (is_overbought_reversal or is_target_hit) and (now - state["last_alert_time"] > COOLDOWN_PERIOD):
                reason = "🔥 تشبع شراء وبداية انعكاس من القمة!" if is_overbought_reversal else "🎯 السعر وصل للهدف المحدد!"
                
                msg = (
                    f"🚨 <b>فرصة بيع - {name}</b>\n\n"
                    f"📌 <b>السبب:</b> {reason}\n"
                    f"💵 <b>السعر الحالي:</b> <code>{format_price(price)}</code>\n"
                    f"🏔 <b>أعلى قمة مسجلة:</b> <code>{format_price(current_peak)}</code> (تراجع -{drop_from_peak:.2f}%)\n"
                    f"📊 <b>مؤشر RSI (15m):</b> {rsi if rsi else 'N/A'}\n"
                    f"🎯 <b>الهدف:</b> <code>{format_price(target_price)}</code>\n"
                    f"📉 <b>حد التراجع:</b> {trailing_drop}%"
                )
                
                send_telegram(msg)
                state["last_alert_time"] = now
                state["peak_price"] = price  # Reset peak after alert
                save_state(monitoring_state)
                logger.info(f"Alert sent for {name}: {reason}")
                
    except Exception as e:
        logger.error(f"Error checking {name}: {e}")


def monitoring_loop():
    """Main monitoring loop running in background thread."""
    logger.info("Monitoring loop started")
    
    while True:
        try:
            tokens = load_tokens()
            for token in tokens:
                check_token(token)
        except Exception as e:
            logger.error(f"Error in monitoring loop: {e}")
        
        time.sleep(CHECK_INTERVAL)


def start_monitoring():
    """Start the background monitoring thread."""
    global monitoring_thread, monitoring_state
    
    if monitoring_thread and monitoring_thread.is_alive():
        logger.warning("Monitoring thread already running")
        return
    
    # Load persisted state
    monitoring_state = load_state()
    
    monitoring_thread = threading.Thread(target=monitoring_loop, daemon=True)
    monitoring_thread.start()
    logger.info("Background monitoring started")


# ============ Telegram Command Handlers ============

def is_authorized(message: types.Message) -> bool:
    """Check if the message is from the authorized chat."""
    return str(message.chat.id) == str(CHAT_ID)


@bot.message_handler(commands=['start', 'help'])
def handle_start_help(message: types.Message):
    if not is_authorized(message):
        return
    
    tokens = load_tokens()
    msg = (
        f"🤖 <b>TON Trading Alerts Bot</b>\n\n"
        f"📊 <b>الحالة:</b> يعمل ✅\n"
        f"🪙 <b>العملات المراقبة:</b> {len(tokens)}\n"
        f"⏱ <b>فترة الفحص:</b> {CHECK_INTERVAL} ثانية\n"
        f"🧊 <b>فترة التهدئة:</b> {COOLDOWN_PERIOD // 60} دقائق\n\n"
        f"<b>الأوامر المتاحة:</b>\n"
        f"/list - عرض جميع العملات المراقبة\n"
        f"/add &lt;الاسم&gt; &lt;العقد&gt; &lt;السعر_الهدف&gt; [نسبة_التراجع] - إضافة عملة جديدة\n"
        f"/remove &lt;الاسم&gt; - حذف عملة\n"
        f"/reset &lt;الاسم&gt; - إعادة ضبط أعلى قمة\n"
        f"/help - عرض هذه الرسالة\n\n"
        f"<b>مثال إضافة:</b>\n"
        f"<code>/add MYTOKEN EQ... 0.001 5.0</code>"
    )
    bot.reply_to(message, msg)


@bot.message_handler(commands=['list'])
def handle_list(message: types.Message):
    if not is_authorized(message):
        return
    
    tokens = load_tokens()
    if not tokens:
        bot.reply_to(message, "📭 لا توجد عملات مراقبة حالياً. استخدم /add لإضافة واحدة.")
        return
    
    msg_lines = ["📋 <b>قائمة العملات المراقبة:</b>\n"]
    
    for token in tokens:
        name = token["name"]
        contract = token["contract"]
        target = token["target_sell_price"]
        drop = token["trailing_drop_pct"]
        rsi_ob = token["rsi_overbought"]
        
        # Get current data
        pool_addr, price = get_top_pool_and_price(contract)
        rsi = calculate_rsi(pool_addr) if pool_addr else None
        
        state = monitoring_state.get(name, {})
        peak = state.get("peak_price", 0.0)
        drop_pct = ((peak - price) / peak * 100) if peak > 0 and price else 0
        
        msg_lines.append(
            f"🪙 <b>{name}</b>\n"
            f"   📍 العقد: <code>{contract[:10]}...{contract[-6:]}</code>\n"
            f"   💵 السعر: <code>{format_price(price) if price else 'N/A'}</code>\n"
            f"   🏔 القمة: <code>{format_price(peak)}</code> ({drop_pct:.2f}%)\n"
            f"   📊 RSI: {rsi if rsi else 'N/A'}\n"
            f"   🎯 الهدف: <code>{format_price(target)}</code> | تراجع: {drop}% | RSI≥{rsi_ob}\n"
        )
    
    bot.reply_to(message, "\n".join(msg_lines))


@bot.message_handler(commands=['add'])
def handle_add(message: types.Message):
    if not is_authorized(message):
        return
    
    args = message.text.split()
    if len(args) < 4:
        bot.reply_to(
            message,
            "❌ <b>الاستخدام:</b> <code>/add &lt;الاسم&gt; &lt;العقد&gt; &lt;السعر_الهدف&gt; [نسبة_التراجع]</code>\n\n"
            "مثال: <code>/add MYTOKEN EQ... 0.001 5.0</code>"
        )
        return
    
    try:
        name = args[1].upper()
        contract = args[2]
        target_price = float(args[3])
        trailing_drop = float(args[4]) if len(args) > 4 else 4.0
        rsi_overbought = 70.0
        
        # Validate contract format (basic check)
        if not contract.startswith("EQ") or len(contract) != 48:
            bot.reply_to(message, "❌ تنسيق العقد غير صحيح. يجب أن يبدأ بـ EQ ويبلغ طوله 48 حرفاً.")
            return
        
        new_token = {
            "name": name,
            "contract": contract,
            "target_sell_price": target_price,
            "trailing_drop_pct": trailing_drop,
            "rsi_overbought": rsi_overbought
        }
        
        tokens = load_tokens()
        # Check for duplicates
        for t in tokens:
            if t["name"].lower() == name.lower() or t["contract"] == contract:
                bot.reply_to(message, f"❌ العملة <b>{t['name']}</b> موجودة بالفعل في قائمة المراقبة.")
                return
        
        tokens = add_token(tokens, new_token)
        
        # Initialize state for new token
        with tokens_lock:
            monitoring_state[name] = {"peak_price": 0.0, "last_alert_time": 0, "pool": None}
            save_state(monitoring_state)
        
        bot.reply_to(
            message,
            f"✅ تم إضافة <b>{name}</b> للمراقبة بنجاح!\n\n"
            f"📍 العقد: <code>{contract}</code>\n"
            f"🎯 الهدف: <code>{format_price(target_price)}</code>\n"
            f"📉 حد التراجع: {trailing_drop}%\n"
            f"📊 RSI تشبع: {rsi_overbought}"
        )
        logger.info(f"Added new token: {name} ({contract})")
        
    except ValueError:
        bot.reply_to(message, "❌ السعر ونسبة التراجع يجب أن يكونا أرقاماً صحيحة.")
    except Exception as e:
        logger.error(f"Error adding token: {e}")
        bot.reply_to(message, f"❌ حدث خطأ: {str(e)}")


@bot.message_handler(commands=['remove'])
def handle_remove(message: types.Message):
    if not is_authorized(message):
        return
    
    args = message.text.split()
    if len(args) < 2:
        bot.reply_to(message, "❌ <b>الاستخدام:</b> <code>/remove &lt;الاسم&gt;</code>")
        return
    
    name = args[1].upper()
    tokens = load_tokens()
    
    # Check if token exists
    token_exists = any(t["name"].lower() == name.lower() for t in tokens)
    if not token_exists:
        bot.reply_to(message, f"❌ العملة <b>{name}</b> غير موجودة في قائمة المراقبة.")
        return
    
    tokens = remove_token(tokens, name)
    
    # Remove from monitoring state
    with tokens_lock:
        if name in monitoring_state:
            del monitoring_state[name]
            save_state(monitoring_state)
    
    bot.reply_to(message, f"✅ تم حذف <b>{name}</b> من قائمة المراقبة.")
    logger.info(f"Removed token: {name}")


@bot.message_handler(commands=['reset'])
def handle_reset(message: types.Message):
    if not is_authorized(message):
        return
    
    args = message.text.split()
    if len(args) < 2:
        bot.reply_to(message, "❌ <b>الاستخدام:</b> <code>/reset &lt;الاسم&gt;</code>")
        return
    
    name = args[1].upper()
    tokens = load_tokens()
    
    # Check if token exists
    token_exists = any(t["name"].lower() == name.lower() for t in tokens)
    if not token_exists:
        bot.reply_to(message, f"❌ العملة <b>{name}</b> غير موجودة في قائمة المراقبة.")
        return
    
    monitoring_state = reset_peak(monitoring_state, name)
    
    bot.reply_to(message, f"✅ تم إعادة ضبط أعلى قمة لعملة <b>{name}</b>.")
    logger.info(f"Reset peak for token: {name}")


# Error handler
@bot.message_handler(func=lambda m: True)
def handle_unknown(message: types.Message):
    if not is_authorized(message):
        return
    bot.reply_to(message, "❓ أمر غير معروف. استخدم /help لعرض الأوامر المتاحة.")


def run_flask():
    """Run Flask app in a separate thread."""
    app.run(host='0.0.0.0', port=PORT, debug=False, use_reloader=False)


def main():
    """Main entry point."""
    # Validate configuration
    if not BOT_TOKEN:
        logger.error("BOT_TOKEN not set! Please configure .env file.")
        return
    
    if not CHAT_ID:
        logger.error("CHAT_ID not set! Please configure .env file.")
        return
    
    logger.info("Starting TON Trading Alerts Bot...")
    
    # Start Flask health check server in background
    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()
    logger.info(f"Flask server started on port {PORT}")
    
    # Start monitoring loop in background
    start_monitoring()
    
    # Send startup notification
    tokens = load_tokens()
    startup_msg = (
        f"🤖 <b>TON Trading Alerts Bot Started</b>\n\n"
        f"✅ البوت يعمل الآن\n"
        f"🪙 يراقب {len(tokens)} عملة\n"
        f"⏱ فترة الفحص: {CHECK_INTERVAL} ثانية"
    )
    send_telegram(startup_msg)
    
    # Start polling (blocking)
    try:
        logger.info("Starting Telegram bot polling...")
        bot.infinity_polling(timeout=60, long_polling_timeout=30)
    except KeyboardInterrupt:
        logger.info("Bot stopped by user")
    except Exception as e:
        logger.error(f"Bot polling error: {e}")
    finally:
        send_telegram("🛑 <b>TON Trading Alerts Bot Stopped</b>")


if __name__ == "__main__":
    main()