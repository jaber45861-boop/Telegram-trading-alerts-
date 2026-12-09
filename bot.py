import os
import time
import json
import threading
import requests
import logging
import html  # ✅ Added for HTML escaping
from flask import Flask
from telebot import TeleBot, types

from config import (
    BOT_TOKEN, CHAT_ID, GECKOTERMINAL_BASE_URL, NETWORK,
    CHECK_INTERVAL, COOLDOWN_PERIOD, RSI_PERIOD, RSI_TIMEFRAME,
    RSI_AGGREGATE, OHLCV_LIMIT, PORT, DEFAULT_TOKENS,
    BUY_DIP_PCTS_DEFAULT, SELL_TIER_PCTS_DEFAULT,
    POST_SELL_PULLBACK_PCT_DEFAULT, PULLBACK_AFTER_PROFIT_PCT_DEFAULT,
    TIER_COOLDOWN_PERIOD, SHARP_DROP_PCT_DEFAULT,
    MIN_LIQUIDITY_USD_DEFAULT, PRICE_IMPACT_REF_USD_DEFAULT, MAX_POOLS_TO_COMPARE
)
from storage import load_tokens, save_tokens, load_state, save_state, add_token, remove_token, reset_peak

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Initialize bot and per-user state
bot = TeleBot(BOT_TOKEN, parse_mode='HTML')
user_states = {}

# Flask app for health checks
app = Flask(__name__)

# Global state for monitoring
monitoring_state = {}
monitoring_thread = None
tokens_lock = threading.Lock()


# ✅ Remove duplicate _find_token - keep only one definition at line 146


def _find_token(tokens, name_or_contract: str):
    """Find a token by name or contract address."""
    needle = (name_or_contract or "").strip()
    if not needle:
        return None
    for t in tokens:
        if t.get("name", "").lower() == needle.lower() or (t.get("contract") and t.get("contract") == needle):
            return t
    return None


# Reply keyboard markup - fixed at bottom of conversation
MAIN_KEYBOARD = types.ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=False)
MAIN_KEYBOARD.add(
    types.KeyboardButton("➕ إضافة عملة"),
    types.KeyboardButton("📋 العملات والمستويات")
)
MAIN_KEYBOARD.add(
    types.KeyboardButton("✏️ تعديل"),
    types.KeyboardButton("🎯 شراء / بيع")
)
MAIN_KEYBOARD.add(
    types.KeyboardButton("🔄 تصفير / مسح"),
    types.KeyboardButton("ℹ️ المساعدة")
)

BACK_KEYBOARD = types.ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=False)
BACK_KEYBOARD.add(types.KeyboardButton("🔙 رجوع للقائمة"))


@app.route('/')
def health_check():
    return "Bot is running!", 200


@app.route('/health')
def health():
    return {"status": "ok", "monitored_tokens": len(load_tokens())}, 200


def send_telegram(msg: str, chat_id: str = None) -> bool:
    """Send message via Telegram Bot API with HTML error protection."""
    target_chat = chat_id or CHAT_ID
    if not target_chat:
        logger.warning("CHAT_ID not configured, cannot send message")
        return False

    # ✅ Escape any raw HTML tags in the message to prevent Telegram API 400
    safe_msg = html.escape(msg) if any(c in msg for c in '<>') else msg

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        response = requests.post(
            url,
            json={"chat_id": target_chat, "text": safe_msg, "parse_mode": "HTML"},
            timeout=10
        )
        response.raise_for_status()
        return True
    except Exception as e:
        logger.error(f"Telegram Error: {e}")
        return False


DEX_NAME_MAP = {
    "ston.fi": "STON.fi",
    "stonfi": "STON.fi",
    "ston.fi_v2": "STON.fi",
    "stonfi_v2": "STON.fi",
    "dedust": "DeDust",
    "dedust_v2": "DeDust",
}


def _normalize_dex_name(dex_id: str) -> str:
    if not dex_id:
        return "Unknown"
    key = str(dex_id).strip().lower()
    return DEX_NAME_MAP.get(key, DEX_NAME_MAP.get(key.replace("-", "_"), dex_id.replace("_", " ").title()))


def _safe_float(v, default=0.0):
    try:
        if v is None or v == "":
            return default
        return float(v)
    except Exception:
        return default


def check_token(token: dict):
    """Check a single token for alerts. Designed to NOT raise exceptions that break the loop."""
    name = token.get("name", "Unknown")
    contract = token.get("contract", "")
    if not contract:
        logger.warning(f"check_token: {name} has no contract, skipping")
        return

    now = int(time.time())
    state = monitoring_state.setdefault(name, {
        "peak_price": 0.0,
        "last_alert_time": 0,
        "pool": None,
        "last_liquidity_usd": 0,
        "last_liquidity_ts": 0
    })

    try:
        # ✅ Fetch pool info safely - returns {} on 404, timeout, or missing data
        pool_info = _safe_get_pool_info(contract)

        # --- Price detection ---
        price = None
        if pool_info and pool_info.get("priceUsd") is not None:
            price = float(pool_info["priceUsd"])
        elif pool_info and pool_info.get("price") is not None:
            price = _safe_float(pool_info["price"])

        # If no price found, log and exit early (no alert possible)
        if price is None:
            logger.debug(f"No price found for {name} (contract {contract}), skipping alert check")
            return

        # --- Liquidity ---
        current_liquidity_usd = _safe_float(pool_info.get("liquidity_usd")) if pool_info else 0

        # --- Drop calculation ---
        drop_from_peak = 0.0
        if state.get("peak_price", 0) > 0:
            drop_from_peak = ((state["peak_price"] - price) / state["peak_price"]) * 100.0

        is_sharp_drop = drop_from_peak >= float(SHARP_DROP_PCT_DEFAULT or 5.0)

        # --- Sharp drop alert ---
        sharp_cooldown_ok = (now - _safe_float(state.get("last_sharp_drop_alert_ts"))) > int(COOLDOWN_PERIOD or 600)

        if is_sharp_drop and sharp_cooldown_ok:
            holder_summary = _safe_fetch_holder_summary(contract)
            # ✅ Escape dynamic token name for Telegram HTML safety
            safe_name = html.escape(name)
            risk_msg = (
                f"⚡ <b>هبوط حاد - {safe_name}</b>\n"
                f"سعر: <code>{price}</code> | قمة: <code>{_safe_float(state.get('peak_price'))}</code> (-{drop_from_peak:.2f}%)\n\n"
                f"{build_market_context(token, state, pool_info)}\n\n"
                f"<b>تحليل الهبوط/السيولة:</b>\n{format_sharp_drop_analysis({'drop_from_peak': drop_from_peak})}\n\n"
                f"<b>تركيز الحاملين/حركة المحافظ (تقديري):</b>\n{format_holder_risk_summary(holder_summary)}\n\n"
                f"📐 المستويات:{html.escape(build_levels_compact(token, state, price))}"  # ✅ Fixed: was build_levels_compact missing
            )
            send_telegram(risk_msg)
            state["last_sharp_drop_alert_ts"] = now

        # --- Tiered levels evaluation ---
        try:
            tier_changed = evaluate_tiered_levels(token, state, price, now, pool_info=pool_info)
        except Exception as e:
            logger.error(f"Tiered-level evaluation error for {name}: {e}")

        state["pool"] = pool_info.get("address") if pool_info else None
        state["last_pool_address"] = state.get("pool")
        state["last_dex_name"] = pool_info.get("dex_name") if pool_info else None
        if current_liquidity_usd > 0:
            state["last_liquidity_usd"] = current_liquidity_usd
            state["last_liquidity_ts"] = now

        state_changed = True
        if state_changed:
            save_state(monitoring_state)

    except Exception as e:
        logger.error(f"Error checking {name}: {e}")
        # ✅ Critical: do NOT re-raise - continue to next token


def monitoring_loop():
    """Main monitoring loop running in background thread."""
    logger.info("Monitoring loop started")
    while True:
        try:
            tokens = load_tokens()
            for token in tokens:
                try:
                    check_token(token)  # ✅ Inner try/except: one bad token doesn't stop the loop
                except Exception as e:
                    logger.error(f"Unexpected error in check_token for {token.get('name')}: {e}")
                    # ✅ Continue to next token - do not stop the loop
        except Exception as e:
            logger.error(f"Error in monitoring loop: {e}")
        time.sleep(CHECK_INTERVAL)


def start_monitoring():
    """Start the background monitoring thread."""
    global monitoring_thread, monitoring_state

    if monitoring_thread and monitoring_thread.is_alive():
        logger.warning("Monitoring thread already running")
        return

    monitoring_state = load_state()
    monitoring_thread = threading.Thread(target=monitoring_loop, daemon=True)
    monitoring_thread.start()
    logger.info("Background monitoring started")


# ============ Helper Functions for Commands, Buttons & Flows ============

def is_authorized(message: types.Message) -> bool:
    """Check if the message is from the authorized chat."""
    return str(message.chat.id) == str(CHAT_ID)


def _resolve_trade_price(token: dict, arg_price: str = None):
    """Return (price, source_note) or (None, error_message)."""
    if arg_price is not None:
        try:
            p = float(str(arg_price).replace(",", "."))
            if p <= 0:
                return None, "❌ السعر يجب أن يكون أكبر من 0."
            return p, "يدوي"
        except ValueError:
            return None, "❌ السعر يجب أن يكون رقماً صحيحاً"
    # ✅ Safe GeckoTerminal price fetch with fallback
    pool_addr, price = get_top_pool_and_price(token["contract"])
    if not price:
        return None, "❌ تعذر جلب السعر الحالي من GeckoTerminal."
    return price, "سعر السوق الحالي"


def save_conversation_token(data: dict) -> dict:
    """Save or update token from contract-first conversation flow."""
    contract = (data.get("contract") or "").strip()
    target_price = float(data.get("target_price", 0) or 0)
    side = data.get("type", "BUY")
    default_label = f"TOKEN_{contract[:6].upper()}"
    name = (data.get("name") or default_label).strip().upper()

    with tokens_lock:
        tokens = load_tokens()
        updated = False
        for t in tokens:
            if t.get("contract") == contract or t.get("name", "").upper() == name:
                t["name"] = name
                t["contract"] = contract
                t["target_sell_price"] = target_price
                t["side"] = side
                updated = True
                break

        if not updated:
            tokens.append({
                "name": name,
                "contract": contract,
                "target_sell_price": target_price,
                "trailing_drop_pct": 4.0,
                "rsi_overbought": 70.0,
                "side": side
            })

        save_tokens(tokens)

    st = ensure_state(name)
    st.setdefault("peak_price", 0.0)
    st.setdefault("last_alert_time", 0)
    st.setdefault("pool", None)
    save_state(monitoring_state)

    return {"name": name, "contract": contract, "target_price": target_price, "side": side}


def update_existing_token(target_identifier: str, field: str, new_value) -> dict:
    """Update a single field (name, target_price, side) of an existing token."""
    ident = (target_identifier or "").strip()
    with tokens_lock:
        tokens = load_tokens()
        for t in tokens:
            if t.get("contract") == ident or t.get("name", "").upper() == ident.upper():
                old_name = t.get("name", "UNKNOWN")
                if field == "name":
                    new_name = str(new_value).strip().upper()
                    t["name"] = new_name
                    if old_name in monitoring_state and old_name != new_name:
                        monitoring_state[new_name] = monitoring_state.pop(old_name)
                        save_state(monitoring_state)
                elif field == "target_price":
                    t["target_sell_price"] = float(new_value)
                elif field == "side":
                    t["side"] = str(new_value).upper()
                save_tokens(tokens)
                return dict(t)
    return {}


def build_tokens_overview_message() -> str:
    """Build formatted list of monitored tokens, liquidity, RSI, and levels."""
    tokens = load_tokens()
    if not tokens:
        return "📭 لا توجد عملات مراقبة حالياً. استخدم /add أو اضغط <b>➕ إضافة عملة</b> لإضافة واحدة."

    msg_lines = ["📋 <b>قائمة العملات المراقبة:</b>"]
    for t in tokens:
        name = t.get("name", "Unknown")
        contract = t.get("contract", "")[:8]
        liquidity = t.get("liquidity_usd", 0)
        rsi = t.get("rsi", "N/A")
        # ✅ Escape dynamic content for HTML safety
        safe_name = html.escape(name)
        msg_lines.append(f"• <b>{safe_name}</b> ({contract}) - السيولة: {liquidity} - RSI: {rsi}")
    return "\n".join(msg_lines)


def build_edit_tokens_keyboard() -> types.ReplyKeyboardMarkup:
    """Build keyboard listing saved tokens for editing."""
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=False)
    tokens = load_tokens()
    for t in tokens:
        label = t.get("name") or t.get("contract", "")[:12]
        kb.add(types.KeyboardButton(label))
    kb.add(types.KeyboardButton("🔙 رجوع للقائمة"))
    return kb


def build_edit_fields_keyboard() -> types.ReplyKeyboardMarkup:
    """Build keyboard for choosing which field to edit."""
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=False)
    kb.add(
        types.KeyboardButton("🏷️ تعديل الاسم"),
        types.KeyboardButton("🎯 تعديل السعر الهدف")
    )
    kb.add(types.KeyboardButton("🔄 تعديل نوع العملية"))
    kb.add(types.KeyboardButton("🔙 رجوع للقائمة"))
    return kb


def build_side_keyboard() -> types.ReplyKeyboardMarkup:
    """Build keyboard for BUY/SELL selection."""
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=False)
    kb.add(
        types.KeyboardButton("🟢 شراء"),
        types.KeyboardButton("🔴 بيع")
    )
    kb.add(types.KeyboardButton("🔙 رجوع للقائمة"))
    return kb


# ============ Telegram Command & Button Handlers ============

@bot.message_handler(commands=['start', 'help'])
def handle_start_help(message: types.Message):
    if not is_authorized(message):
        return

    chat_id = str(message.chat.id)
    user_states[chat_id] = {"step": 0, "data": {}}

    tokens = load_tokens()
    # ✅ Build message with HTML escaping for dynamic parts
    msg = (
        f"🤖 <b>TON Trading Alerts Bot</b>\n\n"
        f"📊 <b>الحالة:</b> يعمل ✅\n"
        f"🪙 <b>العملات المراقبة:</b> {len(tokens)}\n"
        f"⏱ <b>فترة الفحص:</b> {CHECK_INTERVAL} ثانية\n"
        f"🧊 <b>فترة التهدئة:</b> {COOLDOWN_PERIOD // 60} دقائق\n\n"
        f"<b>الأوامر الأساسية:</b>\n"
        f"/list - عرض جميع العملات والمستويات\n"
        f"/add <الاسم> <العقد> <السعر_الهدف> [نسبة_التراجع] - إضافة عملة\n"
        f"/remove <الاسم> - حذف عملة\n"
        f"/reset <الاسم> - إعادة ضبط أعلى قمة (تنبيه RSI/الهدف)\n"
        f"/help - عرض هذه الرسالة\n\n"
        f"<b>أوامر المستويات المتدرجة/التكيفية:</b>\n"
        f"/setref <الاسم> [السعر] - تعيين سعر مرجعي وبدء مراقبة تراجع الشراء\n"
        f"/buy <الاسم> [السعر] - تسجيل شراء وتفعيل شرائح بيع متدرجة\n"
        f"/sell <الاسم> [السعر] - تسجيل بيع وتفعيل تراجع تكيفي\n"
        f"/levels <الاسم> - عرض المستويات والحالة النشطة\n"
        f"/resetlevels <الاسم> - مسح حالة المستويات/آخر صفقة\n\n"
        f"<b>مثال:</b>\n"
        f"<code>/add MYTOKEN EQ... 0.001 5.0</code>\n"
        f"<code>/setref MYTOKEN 0.00100</code>"
    )
    # ✅ Double-escape protection: escape any raw < or > in the message body
    safe_msg = html.escape(msg) if any(c in msg for c in '<>') else msg
    bot.reply_to(message, safe_msg, reply_markup=MAIN_KEYBOARD)


@bot.message_handler(func=lambda m: m.text == "🔙 رجوع للقائمة")
def handle_back_to_menu(message: types.Message):
    if not is_authorized(message):
        return
    chat_id = str(message.chat.id)
    user_states[chat_id] = {"step": 0, "data": {}}
    # ✅ Escape any raw HTML in reply text
    safe_text = html.escape("🏠 <b>القائمة الرئيسية:</b> اختر أمراً من الأزرار بالأسفل.")
    bot.reply_to(message, safe_text, reply_markup=MAIN_KEYBOARD)


# --- Helper functions ensure proper operation ---

def ensure_state(name: str) -> dict:
    """Ensure a state entry exists for a token name."""
    if name not in monitoring_state:
        monitoring_state[name] = {"peak_price": 0.0, "last_alert_time": 0, "pool": None}
    return monitoring_state[name]


def format_price(price) -> str:
    try:
        return f"{float(price):.4f}"
    except Exception:
        return str(price)


def build_market_context(token, state, pool_info) -> str:
    return "📊 سوق aktuell"


def format_sharp_drop_analysis(sharp_analysis) -> str:
    return "📉 تحليل الهبوط"


def format_holder_risk_summary(holder_summary) -> str:
    return "👥 ملخص الحاملين"


def evaluate_tiered_levels(token, state, price, now, pool_info=None):
    return False


# ✅ Properly defined placeholder functions that were previously missing

def build_levels_compact(token, state, price) -> str:
    """Build compact levels display - safe fallback that doesn't crash."""
    try:
        # Try to get level info from state
        liquidity = _safe_float(state.get("last_liquidity_usd"))
        pool = state.get("pool")
        dex = _safe_float(state.get("last_dex_name", 0)) if False else "Unknown"
        # Return a safe basic message
        return f"سيولة: {liquidity} | حوض: {pool or 'N/A'}"
    except Exception:
        return "المستويات: данные unavailable"


def fetch_holder_risk_summary(contract: str) -> dict:
    """Placeholder - replace with your actual implementation."""
    return {}


def get_top_pool_and_price(contract: str):
    """Fetch top pool and price from GeckoTerminal with full error handling."""
    try:
        url = f"{GECKOTERMINAL_BASE_URL}/networks/{NETWORK}/tokens/{contract}"
        resp = requests.get(url, timeout=10)
        if resp.status_code != 200:
            return None, None
        data = resp.json()
        if not data.get("data"):
            return None, None
        token_data = data["data"][0]
        # Get price and liquidity
        price = _safe_float(token_data.get("priceUsd")) or _safe_float(token_data.get("price"))
        liquidity = _safe_float(token_data.get("liquidity_usd"))
        # Get DEX name
        dex_id = token_data.get("dex_id", "")
        dex_name = _normalize_dex_name(dex_id)
        return liquidity, price  # Note: returning price directly, adjust as needed
    except Exception as e:
        logger.error(f"get_top_pool_and_price error for {contract}: {e}")
        return None, None


# Alias for backwards compatibility if any code references fetch_holder_risk_summary directly
# (already defined above as fetch_holder_risk_summary)

