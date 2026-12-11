import os
import time
import json
import base64
import threading
import requests
import logging
import html  # ✅ Added for HTML escaping
import re
from flask import Flask
from telebot import TeleBot, types

from config import (
    BOT_TOKEN, CHAT_ID, GECKOTERMINAL_BASE_URL, NETWORK,
    CHECK_INTERVAL, COOLDOWN_PERIOD, RSI_PERIOD, RSI_TIMEFRAME,
    RSI_AGGREGATE, OHLCV_LIMIT, PORT, DEFAULT_TOKENS,
    BUY_DIP_PCTS_DEFAULT, SELL_TIER_PCTS_DEFAULT,
    POST_SELL_PULLBACK_PCT_DEFAULT, PULLBACK_AFTER_PROFIT_PCT_DEFAULT,
    TRAILING_PULLBACK_PCT_DEFAULT,
    TIER_COOLDOWN_PERIOD, SHARP_DROP_PCT_DEFAULT,
    MIN_LIQUIDITY_USD_DEFAULT, PRICE_IMPACT_REF_USD_DEFAULT, MAX_POOLS_TO_COMPARE
)
from storage import load_tokens, save_tokens, load_state, save_state, add_token, remove_token, reset_peak, STATE_FILE

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# --- tonzero_verify: official wallet attestation client (isolated) ----------
# Contract: tonverify/v1 — service api/verify.js + WalletVerifyClient, both
# adopted from TON-Meme-Trader integrations/ton_bot (see WALLET_VERIFY.md).
# The module is OPTIONAL at runtime: if tonzero_verify.py was not uploaded
# next to bot.py we disable the feature and keep running — an import failure
# must never take the bot down. The client never raises, caches verdicts and
# carries its own circuit breaker.
try:
    from tonzero_verify import WalletVerifyClient
except Exception as _tv_exc:  # pragma: no cover — defensive by design
    WalletVerifyClient = None
    logger.warning(
        "tonzero_verify unavailable (%s) — linked-wallet checks disabled",
        type(_tv_exc).__name__,
    )

_tv_client = None


def _get_tv_client():
    """Lazily build (once) the WalletVerifyClient from TON_VERIFY_* env."""
    global _tv_client
    if _tv_client is None and WalletVerifyClient is not None:
        _tv_client = WalletVerifyClient.from_env()
    return _tv_client


def _wallet_summary_lines() -> str:
    """Arabic summary lines appended to alert messages ('' when off/unset).

    Fully isolated: any failure → empty string, alerts never affected.
    """
    try:
        client = _get_tv_client()
        if client is None or not client.enabled or not client.wallets:
            return ""
        return "\n".join(client.summary_lines())
    except Exception:  # noqa: BLE001 — isolation is the whole point
        logger.warning("tonzero_verify summary skipped", exc_info=True)
        return ""

# Initialize bot and per-user state
bot = TeleBot(BOT_TOKEN, parse_mode='HTML')

# Per-chat conversation state: {chat_id: {"step": ..., "data": ...}}.
# Persisted to disk so a Hugging Face Space restart never loses an in-flight
# flow (e.g. waiting for the contract right after "➕ إضافة عملة").
_USER_STATES_FILE = os.path.join(
    os.path.dirname(os.path.abspath(STATE_FILE)) or ".", "user_states.json"
)
_user_states_lock = threading.Lock()


def _persist_user_states() -> None:
    """Best-effort save of user_states to disk (never raises)."""
    try:
        payload = {}
        now = time.time()
        for cid, st in user_states.items():
            if isinstance(st, dict) and "step" in st:
                entry = dict(st)
                entry["_ts"] = now
                payload[cid] = entry
        tmp = _USER_STATES_FILE + ".tmp"
        with _user_states_lock:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, _USER_STATES_FILE)
    except Exception as e:
        logger.warning("Could not persist conversation state: %s", e)


def _load_user_states() -> dict:
    """Load persisted conversation state; entries expire after 24 hours."""
    try:
        with open(_USER_STATES_FILE, encoding="utf-8") as f:
            raw = json.load(f) or {}
        now = time.time()
        clean = {}
        for cid, st in raw.items():
            if not isinstance(st, dict) or "step" not in st:
                continue
            try:
                age = now - float(st.get("_ts") or 0)
            except (TypeError, ValueError):
                continue
            if 0 <= age <= 86400:
                clean[str(cid)] = st
        return clean
    except FileNotFoundError:
        return {}
    except Exception as e:
        logger.warning("Could not load conversation state: %s", e)
        return {}


class _UserStates(dict):
    """dict that mirrors itself to disk on every mutation (auto-persist)."""

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        _persist_user_states()

    def pop(self, key, *args):
        result = super().pop(key, *args)
        _persist_user_states()
        return result


user_states = _UserStates()
for _cid, _st in _load_user_states().items():
    dict.__setitem__(user_states, _cid, _st)  # fill without re-writing the file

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


def to_plain_text(text: str) -> str:
    """Strip HTML tags and decode entities → readable plain text.

    Used as the last-resort payload when Telegram rejects a message with
    400 "can't parse entities": the message must still arrive, readable,
    without any markup showing as literal tags.
    """
    return html.unescape(re.sub(r"<[^>]*>", "", text or ""))


def is_entity_parse_error(exc) -> bool:
    """True when an exception is Telegram's 400 'can't parse entities' (or any 400)."""
    if getattr(exc, "error_code", None) == 400:
        return True
    text = str(exc)
    return "can't parse entities" in text or ("400" in text and "Bad Request" in text)


def send_telegram(msg: str, chat_id: str = None) -> bool:
    """Send a message via the Telegram Bot API (HTML parse mode).

    Keeps intentional HTML formatting (<b>, <code>, ...) intact. If Telegram
    rejects the message with 400 (can't parse entities / malformed HTML), it
    retries once as PLAIN TEXT (no parse_mode at all, tags stripped) so the
    alert is never lost and markup never shows literally.
    """
    target_chat = chat_id or CHAT_ID
    if not target_chat:
        logger.warning("CHAT_ID not configured, cannot send message")
        return False

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {"chat_id": target_chat, "text": msg, "parse_mode": "HTML"}
    try:
        response = requests.post(url, json=payload, timeout=10)
        if response.status_code == 200:
            return True
        if response.status_code == 400:
            # Entity/HTML parse failure → resend as plain text (NO parse_mode).
            logger.warning("sendMessage 400, retrying as plain text: %s", response.text[:200])
            plain_payload = {"chat_id": target_chat, "text": to_plain_text(msg)}
            retry = requests.post(url, json=plain_payload, timeout=10)
            if retry.status_code == 200:
                return True
            logger.error("Telegram plain-text retry failed: HTTP %s %s", retry.status_code, retry.text[:200])
            return False
        logger.error("Telegram Error: HTTP %s %s", response.status_code, response.text[:200])
        return False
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
    if not _ton_checksum_ok(str(contract)):
        # Corrupt stored contract (bad TEP-64 checksum) — every API answers
        # HTTP 400 for it. Log a clear diagnosis instead of repeated 400 noise.
        logger.warning(
            "Invalid TON address checksum for %s (contract=%s) — cannot fetch price; "
            "re-add the token with the correct contract address", name, contract)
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
        # ✅ Market first: STON.fi vs DeDust (price + liquidity + holders + swap link)
        market = fetch_dex_market(contract, str(token.get("side") or "SELL"))
        best = market.get("best") or {}
        price = _safe_float(best.get("price"), None)

        # ✅ GeckoTerminal/TonAPI context + price fallback (kept for continuity)
        pool_info = {}
        if price is None:
            pool_info = _safe_get_pool_info(contract)
            if pool_info and pool_info.get("priceUsd") is not None:
                price = float(pool_info["priceUsd"])
            elif pool_info and pool_info.get("price") is not None:
                price = _safe_float(pool_info["price"])

        # If no price found, log and exit early (no alert possible)
        if price is None:
            logger.info(f"No price for {name} (contract {contract[:12]}) from STON.fi/DeDust or fallback — skipping alert check")
            return

        # --- Liquidity: aggregated STON.fi + DeDust first, fallbacks after
        current_liquidity_usd = _safe_float(market.get("liquidity_usd"), 0.0) or 0.0
        if current_liquidity_usd <= 0 and pool_info:
            current_liquidity_usd = _safe_float(pool_info.get("liquidity_usd"), 0.0)
        if current_liquidity_usd <= 0:
            current_liquidity_usd = _safe_float(token.get("total_reserve"), 0.0)
        holders_count = market.get("holders_count")

        # --- Liquidity pull / rug detection vs the last stored reading
        prev_liq = _safe_float(state.get("last_liquidity_usd"), 0.0) or 0.0
        new_liq = current_liquidity_usd
        if prev_liq > 0 and 0 < new_liq < prev_liq:
            liq_drop = (prev_liq - new_liq) / prev_liq * 100.0
            threshold = float(LIQUIDITY_PULL_PCT or 45.0)
            if liq_drop >= threshold:
                last_liq_alert = _safe_float(state.get("last_liquidity_alert_ts"), 0.0) or 0.0
                if (now - last_liq_alert) > int(COOLDOWN_PERIOD or 600):
                    safe_name = html.escape(name)
                    _wl = _wallet_summary_lines()
                    rug_msg = (
                        f"🚨 <b>تحذير سحب سيولة (Liquidity Pull)</b> - {safe_name}\n"
                        f"📉 السيولة: <code>{_fmt_usd(prev_liq)}</code> ← <code>{_fmt_usd(new_liq)}</code> "
                        f"(−{liq_drop:.1f}%)\n"
                        f"⚖️ الحد الإعدادي: {threshold:g}%\n\n"
                        f"{_market_footer(market)}"
                        + (f"\n\n{_wl}" if _wl else "")
                    )
                    if send_telegram(rug_msg):
                        state["last_liquidity_alert_ts"] = now
                        logger.warning(
                            "Liquidity pull for %s (contract=%s): $%.0f -> $%.0f (-%.1f%%, threshold %.1f%%)",
                            name, contract[:12], prev_liq, new_liq, liq_drop, threshold,
                        )
                        notify_alert_site("liquidity_pull", {
                            "name": name, "contract": contract,
                            "previous_liquidity_usd": round(prev_liq, 2),
                            "liquidity_usd": round(new_liq, 2),
                            "drop_pct": round(liq_drop, 2),
                            "threshold_pct": threshold,
                            "holders_count": holders_count,
                            "swap_url": best.get("swap_url"),
                            "comparison": market.get("comparison"),
                        })

        # --- Drop calculation ---
        drop_from_peak = 0.0
        if state.get("peak_price", 0) > 0:
            drop_from_peak = ((state["peak_price"] - price) / state["peak_price"]) * 100.0

        is_sharp_drop = drop_from_peak >= float(SHARP_DROP_PCT_DEFAULT or 5.0)

        # --- Sharp drop alert ---
        sharp_cooldown_ok = (now - _safe_float(state.get("last_sharp_drop_alert_ts"))) > int(COOLDOWN_PERIOD or 600)

        # Skip the sharp-drop alert on known-thin liquidity pools. When liquidity
        # is unknown (0) we still alert — better too much than none.
        liquidity_ok = current_liquidity_usd <= 0 or current_liquidity_usd >= float(MIN_LIQUIDITY_USD_DEFAULT or 0)
        if not liquidity_ok:
            logger.info(
                "Skipping sharp-drop alert for %s: liquidity $%.0f < $%.0f minimum",
                name, current_liquidity_usd, float(MIN_LIQUIDITY_USD_DEFAULT or 0),
            )

        if is_sharp_drop and sharp_cooldown_ok and liquidity_ok:
            if not pool_info:
                pool_info = _safe_get_pool_info(contract)  # context only on alert (keeps loop light)
            holder_summary = _safe_fetch_holder_summary(contract)
            # ✅ Escape dynamic token name for Telegram HTML safety
            safe_name = html.escape(name)
            footer = _market_footer(market)
            _wl = _wallet_summary_lines()
            risk_msg = (
                f"⚡ <b>هبوط حاد - {safe_name}</b>\n"
                f"سعر: <code>{price}</code> | قمة: <code>{_safe_float(state.get('peak_price'))}</code> (-{drop_from_peak:.2f}%)\n\n"
                f"{build_market_context(token, state, pool_info)}\n\n"
                f"<b>تحليل الهبوط/السيولة:</b>\n{format_sharp_drop_analysis({'drop_from_peak': drop_from_peak, 'price': price, 'peak': _safe_float(state.get('peak_price')), 'liquidity_usd': current_liquidity_usd})}\n\n"
                f"<b>تركيز الحاملين/حركة المحافظ (تقديري):</b>\n{format_holder_risk_summary(holder_summary)}\n\n"
                f"📐 المستويات: {build_levels_compact(token, state, price)}"
                + (f"\n\n{_wl}" if _wl else "")
                + (f"\n{footer}" if footer else "")
            )
            if send_telegram(risk_msg):
                state["last_sharp_drop_alert_ts"] = now
                notify_alert_site("price_alert", {
                    "type": "sharp_drop", "name": name, "contract": contract,
                    "price": price, "peak_price": _safe_float(state.get("peak_price")),
                    "change_pct": round(-drop_from_peak, 2),
                    "liquidity_usd": current_liquidity_usd or None,
                    "holders_count": holders_count,
                    "swap_url": best.get("swap_url"),
                    "platform": best.get("platform"),
                    "comparison": market.get("comparison"),
                })

        # --- Tiered levels evaluation
        try:
            tier_changed = evaluate_tiered_levels(
                token, state, price, now, pool_info=pool_info, market=market)
        except Exception as e:
            logger.error(f"Tiered-level evaluation error for {name}: {e}")

        state["pool"] = pool_info.get("address") if pool_info else state.get("pool")
        state["last_pool_address"] = state.get("pool")
        state["last_dex_name"] = (pool_info.get("dex_name") if pool_info else None) or best.get("platform")
        if current_liquidity_usd > 0:
            state["last_liquidity_usd"] = current_liquidity_usd
            state["last_liquidity_ts"] = now
        if holders_count is not None:
            state["holders_count"] = holders_count
        _update_token_market_fields(contract, current_liquidity_usd or None, holders_count)

        state_changed = True
        if state_changed:
            save_state(monitoring_state)

    except Exception as e:
        logger.error(f"Error checking {name}: {e}")
        # ✅ Critical: do NOT re-raise - continue to next token


# --- tonzero_verify: periodic background check (fully isolated) -------------
# Runs at most once every TONVERIFY_INTERVAL_SEC seconds, swallows EVERY
# exception, and only ever emits ONE alert when a wallet moves INTO the
# `high_risk` verdict (re-armed after it leaves that state). Disabled module /
# disabled env / misconfig → instant no-op, loop unaffected.
TONVERIFY_INTERVAL_SEC = 900  # background re-check every 15 minutes
_tv_state = {"last_ts": 0.0, "risk_wallets": set()}


def _tonverify_tick():
    """Background linked-wallet check — isolated from token monitoring.

    Hard guarantees: never raises, never blocks longer than the client
    timeout (TON_VERIFY_TIMEOUT, default 4s; verdicts cached 5 min), never
    sends anything unless a wallet enters the `high_risk` verdict.
    """
    if WalletVerifyClient is None:
        return
    try:
        client = _get_tv_client()
        if client is None or not client.enabled:
            return
        now = time.time()
        if now - _tv_state["last_ts"] < TONVERIFY_INTERVAL_SEC:
            return
        _tv_state["last_ts"] = now  # set BEFORE the call: a down service is retried in 15 min, not every loop
        verdicts = client.check_wallets()  # never raises (client guarantee)
        risk_now = {v.address for v in verdicts if v.verdict == "high_risk"}
        prev = _tv_state["risk_wallets"]
        new_risk = risk_now - prev
        _tv_state["risk_wallets"] = risk_now
        if new_risk:
            fresh = [v for v in verdicts if v.address in new_risk]
            logger.warning(
                "tonzero_verify: high_risk verdict for %s",
                ", ".join(sorted(str(w) for w in new_risk)),
            )
            send_telegram(
                "🛡 <b>تنبيه فحص المحفظة المرتبطة</b>\n"
                + "\n\n".join(v.format_line() for v in fresh)
            )
        else:
            logger.info("tonzero_verify: background check ok (%d wallet(s))", len(verdicts))
    except Exception as e:  # noqa: BLE001 — monitoring must survive anything
        logger.warning("tonzero_verify background check skipped: %s", type(e).__name__)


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
        # Linked-wallet safety check: own try/except (and the module never
        # raises) — a failure here can never stop token monitoring/alerts.
        try:
            _tonverify_tick()
        except Exception as e:  # noqa: BLE001 — belt and suspenders
            logger.warning("tonverify tick error (ignored): %s", type(e).__name__)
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
    if str(message.chat.id) == str(CHAT_ID):
        return True
    # Never fail silently: an auth mismatch would otherwise look like "the
    # bot is dead" (no reply, no traceback). This log pinpoints it instantly.
    logger.warning(
        "Message ignored — chat %s is not the authorized CHAT_ID (%r). "
        "Set the CHAT_ID env var to this chat's id to enable the bot here.",
        message.chat.id, CHAT_ID,
    )
    return False


def _get_trade_context(token: dict, side: str = None, arg_price: str = None) -> dict:
    """Resolve the trade price from the STON.fi vs DeDust comparison.

    BUY adopts the LOWEST valid trusted price, SELL the HIGHEST (price 0,
    untrusted/dead platforms and absurd outliers are excluded). Returns a dict:
    {price, note, market, swap_url, comparison, platform} — never raises.
    """
    side = str(side or token.get("side") or "BUY").upper()
    contract = str(token.get("contract") or "")
    out = {"price": None, "note": None, "market": {}, "swap_url": None,
           "comparison": None, "platform": None}
    if arg_price is not None:
        try:
            p = float(str(arg_price).replace(",", "."))
            if p <= 0:
                out["note"] = "❌ السعر يجب أن يكون أكبر من 0."
                return out
            out["price"] = p
            out["note"] = "يدوي"
            return out
        except ValueError:
            out["note"] = "❌ السعر يجب أن يكون رقماً صحيحاً"
            return out
    if not contract:
        out["note"] = "❌ لا يوجد عقد مرتبط بهذه العملة — أضف العقد أولاً."
        return out
    if not _ton_checksum_ok(contract):
        logger.warning(
            "Invalid TON address checksum for %s (contract=%s) — rejected before any API call",
            token.get("name"), contract,
        )
        out["note"] = ("❌ عنوان العقد غير صالح (checksum غير صحيح — عنوان محرف أو ناقص). "
                       "انسخ العقد الصحيح من المحفظة/المستكشف وأعد إضافته.")
        return out
    market = fetch_dex_market(contract, side)
    out["market"] = market
    best = market.get("best")
    if not best:
        # ✅ Trusted fallback: the GeckoTerminal/TonAPI chain — never lose a
        # price that IS available just because a DEX endpoint failed/400ed.
        pool_info = _safe_get_pool_info(contract)
        fprice = None
        if pool_info:
            if pool_info.get("priceUsd") is not None:
                fprice = float(pool_info["priceUsd"])
            elif pool_info.get("price") is not None:
                fprice = _safe_float(pool_info["price"])
        if fprice and fprice > 0:
            source = str(pool_info.get("price_source") or "GeckoTerminal/TonAPI")
            out["price"] = fprice
            out["platform"] = "fallback"
            out["note"] = f"سعر احتياطي موثوق ({source}) — بلا سعر من STON.fi/DeDust"
            logger.info("Trade price fallback OK for %s via %s: %s",
                        token.get("name"), source, fprice)
            return out
        logger.warning(
            "Trade price unavailable for %s (contract=%s) — platforms=%s reason=%s",
            token.get("name"), contract, list((market.get("platforms") or {}).keys()),
            market.get("reason"),
        )
        out["note"] = ("❌ تعذر جلب السعر من STON.fi/DeDust ومن المصدر الاحتياطي — "
                       "تحقق من العقد أو انعدام السيولة وأعد المحاولة.")
        return out
    out["price"] = float(best["price"])
    out["platform"] = best.get("platform")
    out["swap_url"] = best.get("swap_url")
    out["comparison"] = market.get("comparison")
    side_ar = market.get("side_ar") or ("أقل سعر" if side == "BUY" else "أعلى سعر")
    out["note"] = f"سعر السوق ({side_ar}) — {out['platform']}"
    if out["comparison"]:
        out["note"] += f" | {out['comparison']}"
    return out


def _resolve_trade_price(token: dict, arg_price: str = None, side: str = None):
    """Back-compat wrapper: return (price, source_note) or (None, error_message)."""
    ctx = _get_trade_context(token, side=side, arg_price=arg_price)
    return ctx["price"], ctx["note"]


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
                elif field in ("target_price", "target_sell_price"):
                    # Accept both the legacy name and the real token field name.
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
        contract = html.escape(str(t.get("contract", "")))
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

def _help_text() -> str:
    """Help message shared by /start, /help and the ℹ️ المساعدة button."""
    tokens = load_tokens()
    return (
        f"🤖 <b>TON Trading Alerts Bot</b>\n\n"
        f"📊 <b>الحالة:</b> يعمل ✅\n"
        f"🪙 <b>العملات المراقبة:</b> {len(tokens)}\n"
        f"⏱ <b>فترة الفحص:</b> {CHECK_INTERVAL} ثانية\n"
        f"🧊 <b>فترة التهدئة:</b> {COOLDOWN_PERIOD // 60} دقائق\n\n"
        f"<b>الأوامر الأساسية:</b>\n"
        f"/list - عرض جميع العملات والمستويات\n"
        f"/add [الاسم] [العقد] [السعر_الهدف] [نسبة_التراجع] - إضافة عملة\n"
        f"/remove [الاسم] - حذف عملة\n"
        f"/reset [الاسم] - إعادة ضبط أعلى قمة (تنبيه RSI/الهدف)\n"
        f"/help - عرض هذه الرسالة\n\n"
        f"<b>أوامر المستويات المتدرجة/التكيفية:</b>\n"
        f"/setref [الاسم] [السعر] - تعيين سعر مرجعي وبدء مراقبة تراجع الشراء\n"
        f"/buy [الاسم] [السعر] - تسجيل شراء وتفعيل شرائح بيع متدرجة\n"
        f"/sell [الاسم] [السعر] - تسجيل بيع وتفعيل تراجع تكيفي\n"
        f"/levels [الاسم] - عرض المستويات والحالة النشطة\n"
        f"/resetlevels [الاسم] - مسح حالة المستويات/آخر صفقة\n\n"
        f"/verify - فحص سلامة/حالة المحفظة المرتبطة (tonzero_verify)\n"
        f"<b>مثال:</b>\n"
        f"<code>/add MYTOKEN EQ... 0.001 5.0</code>\n"
        f"<code>/setref MYTOKEN 0.00100</code>"
    )


@bot.message_handler(commands=['start', 'help'])
def handle_start_help(message: types.Message):
    if not is_authorized(message):
        return

    chat_id = str(message.chat.id)
    user_states[chat_id] = {"step": 0, "data": {}}
    # NOTE: help text contains intentional HTML (<b>, <code>) only — placeholders
    # use [قوسين] so Telegram never sees a fake tag like <الاسم> (400 error).
    # _reply handles any residual 400 by retrying as plain text.
    _reply(message, _help_text(), MAIN_KEYBOARD)


@bot.message_handler(func=lambda m: m.text == "🔙 رجوع للقائمة")
def handle_back_to_menu(message: types.Message):
    if not is_authorized(message):
        return
    chat_id = str(message.chat.id)
    user_states[chat_id] = {"step": 0, "data": {}}
    _reply(message, "🏠 <b>القائمة الرئيسية:</b> اختر أمراً من الأزرار بالأسفل.", MAIN_KEYBOARD)


# ============ Commands & button flows (shared by polling & webhook modes) ============

BTN_ADD = "➕ إضافة عملة"
BTN_OVERVIEW = "📋 العملات والمستويات"
BTN_EDIT = "✏️ تعديل"
BTN_TRADE = "🎯 شراء / بيع"
BTN_RESET = "🔄 تصفير / مسح"
BTN_HELP = "ℹ️ المساعدة"
SIDE_BUY = "🟢 شراء"
SIDE_SELL = "🔴 بيع"
EDIT_NAME = "🏷️ تعديل الاسم"
EDIT_PRICE = "🎯 تعديل السعر الهدف"
EDIT_SIDE = "🔄 تعديل نوع العملية"

# State keys owned by the tiered-levels / trade logic (cleared by /resetlevels)
_LEVEL_STATE_KEYS = (
    "buy_ref", "buy_ref_ts", "last_trade_side", "sell_price", "sell_ts",
    "sell_tiers", "trail_active", "trail_peak", "levels_alert_ts",
)


def _reply(message: types.Message, text: str, keyboard=None) -> bool:
    """Reply safely: HTML first, plain-text fallback on 400, never raises.

    - Tries the message with the bot's HTML parse mode.
    - If Telegram answers 400 (can't parse entities / unsupported tag), the
      same message is retried as PLAIN TEXT (tags stripped, parse_mode
      disabled via parse_mode='' which telebot omits from the payload), so
      the handler never crashes and no reply is ever lost.
    """
    try:
        if keyboard is not None:
            bot.reply_to(message, text, reply_markup=keyboard)
        else:
            bot.reply_to(message, text)
        return True
    except Exception as e:
        if not is_entity_parse_error(e):
            logger.error("Reply failed: %s", e)
            return False
        try:
            plain = to_plain_text(text)
            kwargs = {"parse_mode": ""}  # "" → telebot omits parse_mode → plain text
            if keyboard is not None:
                kwargs["reply_markup"] = keyboard
            logger.warning("Reply HTML rejected (%s); retrying as plain text.", str(e)[:160])
            bot.reply_to(message, plain, **kwargs)
            return True
        except Exception as e2:
            logger.error("Plain-text reply failed: %s", e2)
            return False


def _safe_handler(fn):
    """Never let a handler crash vanish silently.

    telebot passes handler exceptions to bot.exception_handler when one is
    installed; app.py's handler logs them now, but the user would still get
    no reply. This wrapper guarantees: full traceback in the logs AND a
    visible Arabic error message instead of silence.
    """
    def wrapper(message):
        try:
            return fn(message)
        except Exception as e:
            chat_id = getattr(getattr(message, "chat", None), "id", "?")
            logger.exception("Handler %s crashed (chat=%s): %s", fn.__name__, chat_id, e)
            try:
                _reply(message, "⚠️ حدث خطأ داخلي أثناء معالجة رسالتك — أعد المحاولة.")
            except Exception:
                logger.error("Could not even send the error reply for %s", fn.__name__)
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


@bot.message_handler(commands=['list'])
def handle_list(message: types.Message):
    if not is_authorized(message):
        return
    _reply(message, build_tokens_overview_message(), MAIN_KEYBOARD)


@bot.message_handler(commands=['add'])
def handle_add(message: types.Message):
    if not is_authorized(message):
        return
    parts = (message.text or "").split()
    if len(parts) < 4:
        _reply(message, "⚠️ الصيغة: <code>/add الاسم العقد السعر_الهدف [نسبة_التراجع]</code>", MAIN_KEYBOARD)
        return
    name = parts[1].strip().upper()
    contract = parts[2].strip()
    try:
        target = float(parts[3].replace(",", "."))
    except ValueError:
        _reply(message, "❌ السعر الهدف يجب أن يكون رقماً صحيحاً.", MAIN_KEYBOARD)
        return
    if target <= 0:
        _reply(message, "❌ السعر الهدف يجب أن يكون أكبر من 0.", MAIN_KEYBOARD)
        return
    trailing = 4.0
    if len(parts) >= 5:
        try:
            trailing = float(parts[4].replace(",", "."))
            if trailing <= 0:
                raise ValueError("negative")
        except ValueError:
            _reply(message, "❌ نسبة التراجع يجب أن تكون رقماً موجباً.", MAIN_KEYBOARD)
            return

    with tokens_lock:
        tokens = load_tokens()
        existing = _find_token(tokens, name) or _find_token(tokens, contract)
        if existing:
            existing["name"] = name
            existing["contract"] = contract
            existing["target_sell_price"] = target
            existing["trailing_drop_pct"] = trailing
            action = "تم تحديث"
        else:
            tokens.append({
                "name": name,
                "contract": contract,
                "target_sell_price": target,
                "trailing_drop_pct": trailing,
                "rsi_overbought": 70.0,
                "side": "BUY",
            })
            action = "تمت إضافة"
        save_tokens(tokens)
    ensure_state(name)
    _reply(
        message,
        f"✅ {action} <b>{html.escape(name)}</b> — هدف <code>{target}</code>، تراجع <code>{trailing:g}%</code>.\n\n"
        + build_tokens_overview_message(),
        MAIN_KEYBOARD,
    )


@bot.message_handler(commands=['remove'])
def handle_remove(message: types.Message):
    if not is_authorized(message):
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        _reply(message, "⚠️ الصيغة: <code>/remove الاسم</code>", MAIN_KEYBOARD)
        return
    name = parts[1].strip()
    with tokens_lock:
        tokens = load_tokens()
        token = _find_token(tokens, name)
        canonical = (token.get("name") or name) if token else None
        if token:
            remove_token(tokens, canonical)
    if not canonical:
        _reply(message, f"❌ لا توجد عملة باسم <b>{html.escape(name)}</b>.", MAIN_KEYBOARD)
        return
    monitoring_state.pop(canonical, None)
    save_state(monitoring_state)
    _reply(message, f"🗑 تمت إزالة <b>{html.escape(canonical)}</b>.\n\n" + build_tokens_overview_message(), MAIN_KEYBOARD)


@bot.message_handler(commands=['reset'])
def handle_reset(message: types.Message):
    if not is_authorized(message):
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        _reply(message, "⚠️ الصيغة: <code>/reset الاسم</code>", MAIN_KEYBOARD)
        return
    name = parts[1].strip()
    token = _find_token(load_tokens(), name)
    canonical = (token or {}).get("name") or name
    reset_peak(load_state(), canonical)
    st = ensure_state(canonical)
    st["peak_price"] = 0.0
    save_state(monitoring_state)
    _reply(message, f"🔄 تمت إعادة تصفير القمة لـ <b>{html.escape(canonical)}</b>.", MAIN_KEYBOARD)


def _handle_record_trade(message: types.Message, side: str, cmd: str) -> None:
    """Shared body for /setref, /buy (side='BUY') and /sell (side='SELL')."""
    parts = (message.text or "").split()
    if len(parts) < 2:
        _reply(message, f"⚠️ الصيغة: <code>/{cmd} الاسم [السعر]</code>", MAIN_KEYBOARD)
        return
    name = parts[1].strip()
    token = _find_token(load_tokens(), name)
    if not token:
        _reply(message, f"❌ لا توجد عملة باسم <b>{html.escape(name)}</b>. اكتب /list.", MAIN_KEYBOARD)
        return
    arg_price = parts[2] if len(parts) >= 3 else None
    ctx = _get_trade_context(token, side=side, arg_price=arg_price)
    price, note = ctx["price"], ctx["note"]
    if price is None:
        _reply(message, note or "❌ تعذر جلب السعر.", MAIN_KEYBOARD)
        return
    market = ctx.get("market") or {}
    if side == "BUY":
        st = _apply_buy(token, price)
        tiers = st.get("sell_tiers") or []
        msg = (
            f"🟢 <b>تم تسجيل الشراء</b> - {html.escape(token['name'])}\n"
            f"السعر: <code>{price}</code> ({note})\n"
            f"📦 شرائح البيع المُفعّلة: {len(tiers)}"
        )
    else:
        _apply_sell(token, price)
        msg = (
            f"🔴 <b>تم تسجيل البيع</b> - {html.escape(token['name'])}\n"
            f"السعر: <code>{price}</code> ({note})"
        )
    footer = _market_footer(market)
    if footer:
        msg += f"\n{footer}"
    msg += f"\n\n📐 {build_levels_compact(token, ensure_state(token['name']), price)}"
    _reply(message, msg, MAIN_KEYBOARD)
    if not arg_price:  # market-priced trades only (manual prices are the user's own)
        notify_alert_site("trade", {
            "action": side, "name": token.get("name"),
            "contract": token.get("contract"), "price": price,
            "platform": ctx.get("platform"),
            "liquidity_usd": market.get("liquidity_usd"),
            "holders_count": market.get("holders_count"),
            "swap_url": ctx.get("swap_url"),
            "comparison": ctx.get("comparison"),
        })


@bot.message_handler(commands=['setref'])
def handle_setref(message: types.Message):
    if not is_authorized(message):
        return
    _handle_record_trade(message, "BUY", "setref")


@bot.message_handler(commands=['buy'])
def handle_buy(message: types.Message):
    if not is_authorized(message):
        return
    _handle_record_trade(message, "BUY", "buy")


@bot.message_handler(commands=['sell'])
def handle_sell(message: types.Message):
    if not is_authorized(message):
        return
    _handle_record_trade(message, "SELL", "sell")


@bot.message_handler(commands=['levels'])
def handle_levels(message: types.Message):
    if not is_authorized(message):
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        _reply(message, "⚠️ الصيغة: <code>/levels الاسم</code>", MAIN_KEYBOARD)
        return
    _reply(message, _build_levels_message(parts[1].strip()), MAIN_KEYBOARD)


@bot.message_handler(commands=['resetlevels'])
def handle_resetlevels(message: types.Message):
    if not is_authorized(message):
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        _reply(message, "⚠️ الصيغة: <code>/resetlevels الاسم</code>", MAIN_KEYBOARD)
        return
    token = _find_token(load_tokens(), parts[1].strip())
    canonical = (token or {}).get("name") or parts[1].strip()
    st = monitoring_state.get(canonical) or ensure_state(canonical)
    for key in _LEVEL_STATE_KEYS:
        st.pop(key, None)
    save_state(monitoring_state)
    _reply(message, f"🧹 تم مسح مستويات/حالة آخر صفقة لـ <b>{html.escape(canonical)}</b>.", MAIN_KEYBOARD)


@bot.message_handler(commands=['verify'])
@_safe_handler
def handle_verify(message: types.Message):
    """Live safety/status check of the linked wallet(s) via tonzero_verify.

    Fully isolated: module missing, feature disabled, timeout, bad config or
    any unexpected error → a clear Arabic reply, never a crash (the _safe_handler
    wrapper is a second net on top of the inner try/except).
    """
    if not is_authorized(message):
        return
    if WalletVerifyClient is None:
        _reply(
            message,
            "⚠️ وحدة فحص المحفظة (tonzero_verify) غير مثبتة مع هذا النشر — "
            "ارفع الملف <code>tonzero_verify.py</code> بجانب <code>bot.py</code> ثم أعد المحاولة.",
            MAIN_KEYBOARD,
        )
        return
    try:
        client = _get_tv_client()
        if client is None or not client.enabled:
            _reply(
                message,
                "ℹ️ <b>فحص المحفظة المرتبطة غير مفعّل</b>\n"
                "اضبط <code>TON_VERIFY_ENABLED=1</code> و<code>TON_VERIFY_URL</code> "
                "و<code>TON_VERIFY_SECRET</code> و<code>TON_VERIFY_WALLET</code> "
                "(العقد الكامل: <code>WALLET_VERIFY.md</code>).",
                MAIN_KEYBOARD,
            )
            return
        verdicts = client.check_wallets()
        if not verdicts:
            _reply(
                message,
                "ℹ️ لا توجد محفظة مربوطة — اضبط <code>TON_VERIFY_WALLET</code> "
                "أو <code>TON_VERIFY_WALLETS</code>.",
                MAIN_KEYBOARD,
            )
            return
        report = "🛡 <b>فحص المحفظة المرتبطة</b>\n\n" + "\n\n".join(
            v.format_block() for v in verdicts
        )
        _reply(message, report, MAIN_KEYBOARD)
    except Exception:  # noqa: BLE001 — user always gets an answer
        logger.exception("/verify failed")
        _reply(
            message,
            "❌ تعذر إكمال فحص المحفظة — تحقق من إعدادات <code>TON_VERIFY_*</code> وأعد المحاولة.",
            MAIN_KEYBOARD,
        )


# --- Reply-keyboard buttons ---

@bot.message_handler(func=lambda m: m.text == BTN_ADD)
@_safe_handler
def handle_btn_add(message: types.Message):
    if not is_authorized(message):
        return
    chat_id = str(message.chat.id)
    user_states[chat_id] = {"step": "add_contract", "data": {}}
    logger.info("Add-token flow: state set (chat=%s step=add_contract) — waiting for contract.", chat_id)
    _reply(message, "📎 أرسل <b>عقد التوكن</b> (Contract address) للعملة التي تريد مراقبتها:", BACK_KEYBOARD)


@bot.message_handler(func=lambda m: m.text == BTN_OVERVIEW)
def handle_btn_overview(message: types.Message):
    if not is_authorized(message):
        return
    _reply(message, build_tokens_overview_message(), MAIN_KEYBOARD)


@bot.message_handler(func=lambda m: m.text == BTN_HELP)
def handle_btn_help(message: types.Message):
    if not is_authorized(message):
        return
    _reply(message, _help_text(), MAIN_KEYBOARD)


@bot.message_handler(func=lambda m: m.text == BTN_EDIT)
def handle_btn_edit(message: types.Message):
    if not is_authorized(message):
        return
    if not load_tokens():
        _reply(message, "📭 لا توجد عملات بعد — أضف واحدة أولاً بزر ➕ إضافة عملة.", MAIN_KEYBOARD)
        return
    user_states[str(message.chat.id)] = {"step": "edit_pick_token", "data": {}}
    _reply(message, "اختر العملة التي تريد تعديلها:", build_edit_tokens_keyboard())


@bot.message_handler(func=lambda m: m.text == BTN_TRADE)
def handle_btn_trade(message: types.Message):
    if not is_authorized(message):
        return
    if not load_tokens():
        _reply(message, "📭 لا توجد عملات بعد — أضف واحدة أولاً بزر ➕ إضافة عملة.", MAIN_KEYBOARD)
        return
    user_states[str(message.chat.id)] = {"step": "trade_pick_token", "data": {}}
    _reply(message, "اختر العملة:", build_edit_tokens_keyboard())


@bot.message_handler(func=lambda m: m.text == BTN_RESET)
def handle_btn_reset(message: types.Message):
    if not is_authorized(message):
        return
    if not load_tokens():
        _reply(message, "📭 لا توجد عملات بعد.", MAIN_KEYBOARD)
        return
    user_states[str(message.chat.id)] = {"step": "reset_pick_token", "data": {}}
    _reply(message, "اختر العملة التي تريد تصفير قمتها ومستوياتها:", build_edit_tokens_keyboard())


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


TONAPI_BASE_URL = os.getenv("TONAPI_BASE_URL", "https://tonapi.io/v2")


def _token_id_matches(rel_id: str, contract: str) -> bool:
    """True when a GeckoTerminal relationship id refers to our token.

    Relationship ids look like 'ton_EQ…' / 'ton_0:hex' (network-prefixed) but
    may also be the bare address — match both forms.
    """
    if not rel_id or not contract:
        return False
    if rel_id == contract or rel_id.endswith(contract):
        return True
    tail = rel_id.split("_", 1)[-1]
    return tail.lower() == contract.lower()


def _extract_usd_price(data, depth: int = 0):
    """Pull a positive USD price out of any known TonAPI payload shape.

    Handles (recursively, max depth 3): plain numbers/strings,
    {"usd": …} / {"USD": …} / {"price_usd": …}, {"price": {...}},
    {"prices": {"USD": …}} (the real /v2/rates entry shape), and
    JSON:API-ish {"data": {"attributes": …}} wraps. Returns float>0 or None.
    """
    if depth > 3 or data is None:
        return None
    if isinstance(data, (int, float, str)):
        p = _safe_float(data, None)
        return p if p and p > 0 else None
    if not isinstance(data, dict):
        return None
    for key in ("usd", "USD", "price_usd", "priceUSD"):
        p = _safe_float(data.get(key), None)
        if p and p > 0:
            return p
    for key in ("price", "prices", "data", "attributes", "jetton"):
        if key not in data:
            continue
        inner = data.get(key)
        if isinstance(inner, (dict, list)):
            if isinstance(inner, list):
                continue
            p = _extract_usd_price(inner, depth + 1)
            if p:
                return p
        else:
            p = _safe_float(inner, None)
            if p and p > 0:
                return p
    return None


def _extract_rates_usd(rates, contract: str):
    """Extract OUR token's USD price from a /v2/rates 'rates' mapping.

    Real shape: {"rates": {"<address>": {"prices": {"USD": 0.0042}, ...}}}.
    Never falls back to another token's price (e.g. TON) — that would be
    worse than no price at all.
    """
    if not isinstance(rates, dict) or not rates:
        return None
    # 1) exact key — the address exactly as we sent it
    if contract in rates:
        p = _extract_usd_price(rates[contract])
        if p:
            return p
    # 2) address-like keys that refer to our token (raw 0:… vs EQ… forms)
    for key, value in rates.items():
        if _token_id_matches(str(key), contract):
            p = _extract_usd_price(value)
            if p:
                return p
    # 3) single-entry response (we queried exactly one token) — but never
    #    accept the native-coin entry if that's all we got
    if len(rates) == 1:
        key = str(next(iter(rates)))
        if key.upper() not in ("TON", "GRAM"):
            p = _extract_usd_price(rates[next(iter(rates))])
            if p:
                return p
    # 4) flat currency map {"usd": 2.5, "eur": 2.3}
    for key in ("usd", "USD"):
        p = _safe_float(rates.get(key), None)
        if p and p > 0:
            return p
    return None


def _extract_chart_price(data):
    """Latest positive price from /v2/rates/chart {'points': [[ts, price], …]}."""
    if not isinstance(data, dict):
        return None
    points = data.get("points") or data.get("chart") or []
    if not isinstance(points, list):
        return None
    for pt in reversed(points):  # most recent first
        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            p = _safe_float(pt[1], None)
            if p and p > 0:
                return p
        elif isinstance(pt, dict):
            p = _extract_usd_price(pt)
            if p:
                return p
    return None


def _tonapi_snippet(data, limit: int = 200) -> str:
    """Compact, secret-free description of a response for the Logs.

    Shows the top-level keys plus a short raw-JSON excerpt so a missing
    price field is diagnosable without ever printing credentials
    (TonAPI responses contain no secrets).
    """
    try:
        if isinstance(data, dict):
            keys = list(data.keys())[:12]
        else:
            keys = type(data).__name__
        raw = json.dumps(data, ensure_ascii=False, default=str)[:limit]
        return f"keys={keys} raw={raw}"
    except Exception:
        return "<unserializable>"


def _fetch_price_from_tonapi(contract: str):
    """Fallback USD price from TonAPI. Returns (price_or_None, note). Never raises.

    Tries, in order (no API key required; optional TONAPI_API_KEY raises
    rate limits):
      1) GET /v2/jettons/{contract}   — many price shapes
      2) GET /v2/rates?tokens=…&currencies=usd — rates.<tok>.prices.USD
      3) GET /v2/rates/chart?token=…&currency=usd — last chart point
    When a 200 response carries no usable price, a short keys+raw snippet
    is appended to the note so the 'No price for …' warning explains WHY.
    """
    headers = {}
    api_key = os.getenv("TONAPI_API_KEY")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    notes = []

    # 1) jetton info
    try:
        resp = requests.get(f"{TONAPI_BASE_URL}/jettons/{contract}", headers=headers, timeout=10)
        if resp.status_code == 200:
            data = resp.json() or {}
            price = _extract_usd_price(data)
            if price:
                return price, "tonapi /jettons"
            notes.append(f"jetton 200 no price ({_tonapi_snippet(data)})")
        else:
            notes.append(f"jetton HTTP {resp.status_code}")
    except Exception as e:
        notes.append(f"jetton error: {e}")

    # 2) rates (real shape: rates.<address>.prices.USD)
    try:
        resp = requests.get(
            f"{TONAPI_BASE_URL}/rates",
            params={"tokens": contract, "currencies": "usd"},
            headers=headers,
            timeout=10,
        )
        if resp.status_code == 200:
            data = resp.json() or {}
            price = _extract_rates_usd(data.get("rates"), contract)
            if price:
                return price, "tonapi /rates"
            notes.append(f"rates 200 no price ({_tonapi_snippet(data)})")
        else:
            notes.append(f"rates HTTP {resp.status_code}")
    except Exception as e:
        notes.append(f"rates error: {e}")

    # 3) chart fallback — often works for tokens /rates 404s on
    try:
        resp = requests.get(
            f"{TONAPI_BASE_URL}/rates/chart",
            params={
                "token": contract,
                "currency": "usd",
                "start_date": int(time.time()) - 86400,
            },
            headers=headers,
            timeout=10,
        )
        if resp.status_code == 200:
            data = resp.json() or {}
            price = _extract_chart_price(data)
            if price:
                return price, "tonapi /rates/chart"
            notes.append(f"chart 200 no points ({_tonapi_snippet(data)})")
        else:
            notes.append(f"chart HTTP {resp.status_code}")
    except Exception as e:
        notes.append(f"chart error: {e}")

    return None, "; ".join(notes)


def _safe_get_pool_info(contract: str) -> dict:
    """Fetch price + top-pool info (GeckoTerminal, TonAPI fallback). NEVER raises.

    Returns a dict that may contain: priceUsd / price, liquidity_usd,
    address (pool contract), dex_id, dex_name, volume_usd_24h,
    price_change_24h, price_source. Returns {} when nothing could be fetched.

    Every failure path logs the precise reason (HTTP status of each call,
    pools seen, chosen pool/side, TonAPI note) so a 'تعذر جلب السعر' reply
    is always diagnosable from the Logs.
    """
    info = {}
    if not contract:
        return info

    token_http = pools_http = None
    pools_seen = 0

    try:
        # 1) Token level: authoritative USD price (+ total reserve as liquidity fallback)
        resp = requests.get(
            f"{GECKOTERMINAL_BASE_URL}/networks/{NETWORK}/tokens/{contract}",
            timeout=10,
        )
        token_http = resp.status_code
        if resp.status_code == 200:
            data = (resp.json() or {}).get("data") or {}
            attrs = data.get("attributes") or {}
            price = _safe_float(attrs.get("price_usd"), None)
            if price is None:
                price = _safe_float(attrs.get("price"), None)
            if price is not None and price > 0:
                info["priceUsd"] = price
                info["price"] = price
                info["price_source"] = "gecko token"
            reserve = _safe_float(attrs.get("total_reserve_in_usd"), None)
            if reserve is not None:
                info["liquidity_usd"] = reserve
        else:
            logger.info("GeckoTerminal token HTTP %s for %s", resp.status_code, contract)
    except Exception as e:
        logger.warning("_safe_get_pool_info token fetch failed for %s: %s", contract, e)

    try:
        # 2) Top pools: metadata from the top pool; price from the FIRST pool
        #    that attributes a non-null price to OUR side (base or quote).
        #    The old code inspected only pools[0] and blindly took the quote
        #    price when the base id didn't match — a null price on the top
        #    pool (or a side-mismatch) made the whole fetch fail.
        resp = requests.get(
            f"{GECKOTERMINAL_BASE_URL}/networks/{NETWORK}/tokens/{contract}/pools",
            params={"page": 1},
            timeout=10,
        )
        pools_http = resp.status_code
        if resp.status_code == 200:
            pools = (resp.json() or {}).get("data") or []
            if isinstance(pools, list) and pools:
                pools_seen = len(pools)

                # Metadata (pool address, liquidity, dex, volume) from the top pool
                top = pools[0] or {}
                t_attrs = top.get("attributes") or {}
                t_rel = top.get("relationships") or {}

                pool_addr = t_attrs.get("address")
                if pool_addr:
                    info["address"] = pool_addr

                reserve = _safe_float(t_attrs.get("reserve_in_usd"), None)
                if reserve is not None:
                    info["liquidity_usd"] = reserve

                dex_id = ((t_rel.get("dex") or {}).get("data") or {}).get("id")
                if dex_id:
                    info["dex_id"] = dex_id
                    info["dex_name"] = _normalize_dex_name(dex_id)

                vol24 = _safe_float((t_attrs.get("volume_usd") or {}).get("h24"), None)
                if vol24 is not None:
                    info["volume_usd_24h"] = vol24
                chg24 = _safe_float((t_attrs.get("price_change_percentage") or {}).get("h24"), None)
                if chg24 is not None:
                    info["price_change_24h"] = chg24

                # Price search across pools: our token as base OR quote side
                for idx, pool in enumerate(pools[:5]):
                    if not isinstance(pool, dict) or "priceUsd" in info:
                        break
                    p_attrs = pool.get("attributes") or {}
                    p_rel = pool.get("relationships") or {}
                    base_id = ((p_rel.get("base_token") or {}).get("data") or {}).get("id") or ""
                    quote_id = ((p_rel.get("quote_token") or {}).get("data") or {}).get("id") or ""
                    if _token_id_matches(base_id, contract):
                        side, raw = "base", p_attrs.get("base_token_price_usd")
                    elif _token_id_matches(quote_id, contract):
                        side, raw = "quote", p_attrs.get("quote_token_price_usd")
                    else:
                        continue  # cannot attribute this pool's price to our token
                    pool_price = _safe_float(raw, None)
                    if pool_price is not None and pool_price > 0:
                        p_addr = p_attrs.get("address") or f"#{idx + 1}"
                        info["priceUsd"] = pool_price
                        info["price"] = pool_price
                        info["price_source"] = f"pool {p_addr} ({side})"
                        logger.info(
                            "Pool price for %s: %s side = %s via %s (pool %s)",
                            contract, side, pool_price,
                            info.get("dex_name") or "top", p_addr,
                        )
                        break
        else:
            logger.info("GeckoTerminal pools HTTP %s for %s", resp.status_code, contract)
    except Exception as e:
        logger.warning("_safe_get_pool_info pools fetch failed for %s: %s", contract, e)

    # 3) TonAPI fallback — a token that HAS a pool/price on the network must
    #    not fail just because GeckoTerminal rate-limited us or lacks it.
    if "priceUsd" not in info:
        t_price, t_note = _fetch_price_from_tonapi(contract)
        if t_price:
            info["priceUsd"] = t_price
            info["price"] = t_price
            info["price_source"] = t_note
            logger.info("Price fallback OK for %s via %s: %s", contract, t_note, t_price)
        else:
            logger.warning(
                "No price for %s — gecko token HTTP=%s, pools HTTP=%s (pools seen=%s), tonapi: %s",
                contract, token_http, pools_http, pools_seen, t_note,
            )

    return info


def fetch_holder_risk_summary(contract: str) -> dict:
    """Fetch holder-concentration data from TonAPI. NEVER raises.

    Uses /v2/jettons/{contract} (holders_count, total_supply) plus
    /v2/jettons/{contract}/holders (top balances by size). Set TONAPI_API_KEY
    in the environment for higher rate limits (optional — works without it).
    """
    summary = {}
    if not contract:
        return summary
    headers = {}
    api_key = os.getenv("TONAPI_API_KEY")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        resp = requests.get(f"{TONAPI_BASE_URL}/jettons/{contract}", headers=headers, timeout=10)
        if resp.status_code == 200:
            data = resp.json() or {}
            jetton = data.get("jetton") or data.get("data") or {}
            holders_count = _safe_float(jetton.get("holders_count"), None)
            if holders_count is not None:
                summary["holders_count"] = int(holders_count)
            total_supply = _safe_float(jetton.get("total_supply"), None)
            if total_supply:
                summary["total_supply"] = total_supply
            decimals = _safe_float(jetton.get("decimals"), None)
            if decimals is not None:
                summary["decimals"] = int(decimals)
    except Exception as e:
        logger.warning("fetch_holder_risk_summary metadata failed for %s: %s", contract, e)

    try:
        resp = requests.get(
            f"{TONAPI_BASE_URL}/jettons/{contract}/holders",
            params={"limit": 20, "sort_by": "balance"},
            headers=headers,
            timeout=10,
        )
        if resp.status_code == 200:
            data = resp.json() or {}
            balances = data.get("balances")
            if balances is None and isinstance(data.get("data"), dict):
                balances = data["data"].get("balances")
            balances = balances or []
            amounts = []
            for entry in balances[:20]:
                if not isinstance(entry, dict):
                    continue
                value = _safe_float(entry.get("balance"), None)
                if value is not None and value > 0:
                    amounts.append(value)
            if amounts:
                summary["top_holders_sampled"] = len(amounts)
                total_supply = summary.get("total_supply") or 0
                if total_supply > 0:
                    # Share of TOTAL SUPPLY (same raw units on both sides)
                    summary["top1_pct"] = round(amounts[0] / total_supply * 100.0, 3)
                    summary["top10_pct"] = round(sum(amounts[:10]) / total_supply * 100.0, 3)
                    summary["top20_pct"] = round(sum(amounts[:20]) / total_supply * 100.0, 3)
    except Exception as e:
        logger.warning("fetch_holder_risk_summary holders failed for %s: %s", contract, e)

    # Concentration risk flag (only when supply-based percentages are known)
    top1 = summary.get("top1_pct")
    top10 = summary.get("top10_pct")
    if top10 is not None:
        if (top1 or 0) >= 30 or top10 >= 70:
            summary["risk"] = "مرتفع 🔴"
        elif (top1 or 0) >= 15 or top10 >= 50:
            summary["risk"] = "متوسط 🟡"
        else:
            summary["risk"] = "منخفض 🟢"
    return summary


def _safe_fetch_holder_summary(contract: str) -> dict:
    """Safe wrapper around fetch_holder_risk_summary — always returns a dict."""
    try:
        return fetch_holder_risk_summary(contract) or {}
    except Exception as e:
        logger.warning("_safe_fetch_holder_summary failed for %s: %s", contract, e)
        return {}


# ---- DEX market layer: STON.fi + DeDust ONLY (price + liquidity + swap links) ----
STON_API_BASE = "https://api.ston.fi"
DEDUST_API_BASE = "https://api.dedust.io"
TON_NATIVE_ID = "TON"  # native TON id used literally by BOTH swap URLs
# Native TON as it appears inside STON/DeDust pool asset lists (EQ-zero address).
TON_ZERO_ADDRESS = "EQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAM9c"
USDT_TON_CONTRACT = "EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs"
# Configurable liquidity-pull (rug) threshold: drop % vs last stored reading.
LIQUIDITY_PULL_PCT = float(os.getenv("LIQUIDITY_PULL_PCT") or 45.0)
# Cross-platform sanity: prices apart by more than this ratio → higher one is absurd.
DEX_PRICE_OUTLIER_RATIO = 100.0
_STON_POOLS_CACHE = {"ts": 0.0, "data": None}
_DEDUST_POOLS_CACHE = {"ts": 0.0, "data": None}
_TON_USD_CACHE = {"ts": 0.0, "price": None}
_JETTON_INFO_CACHE = {}   # contract -> (ts, {holders_count, decimals, symbol})
_DEX_CACHE_TTL = 300.0


def _dex_get_json(url: str, timeout: float = 6.0):
    """GET + .json() for DEX APIs — never raises. Non-200 logs status + a SHORT
    body excerpt (response shape only, no secrets) for field diagnosis."""
    try:
        resp = requests.get(url, timeout=timeout)
        if resp.status_code != 200:
            try:
                body = " ".join(str(resp.text or "")[:160].split())
            except Exception:
                body = ""
            logger.info("DEX/TONAPI HTTP %s for %s body=%s",
                        resp.status_code, url.split("?")[0], body)
            return None
        return resp.json()
    except Exception as e:
        logger.warning("DEX fetch failed for %s: %s", url.split("?")[0], type(e).__name__)
        return None


def _fmt_usd(v) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "غير متوفرة"
    if f >= 1:
        return f"${f:,.0f}"
    return f"${f:.6g}"


def _ston_pools_cached():
    """GET /v1/pools (full list) with a short TTL cache — never raises (None = unknown)."""
    now = time.time()
    if _STON_POOLS_CACHE["data"] is not None and now - _STON_POOLS_CACHE["ts"] < _DEX_CACHE_TTL:
        return _STON_POOLS_CACHE["data"]
    data = _dex_get_json(f"{STON_API_BASE}/v1/pools")
    pools = data.get("pool_list") if isinstance(data, dict) else None
    if isinstance(pools, list):
        _STON_POOLS_CACHE["data"] = pools
        _STON_POOLS_CACHE["ts"] = now
        return pools
    return None  # unknown this round (previous cache kept if any)


def _ston_pair_pools(contract: str):
    """Pools of `contract` vs TON and vs USDT via the lightweight by_market
    endpoint (small responses — the full /v1/pools list is multi-MB).

    Returns a list (possibly empty = authoritative "no TON/USDT pair") or
    None when the pair lookups themselves failed (network) so the caller can
    fall back to the full cached list.
    """
    seen, out, any_ok = set(), [], False
    for counter in (TON_ZERO_ADDRESS, USDT_TON_CONTRACT):
        data = _dex_get_json(f"{STON_API_BASE}/v1/pools/by_market/{contract}/{counter}")
        if isinstance(data, dict):
            any_ok = True
            for p in data.get("pool_list") or []:
                if isinstance(p, dict) and p.get("address") not in seen:
                    seen.add(p.get("address"))
                    out.append(p)
    if any_ok:
        return out
    pools = _ston_pools_cached()
    if isinstance(pools, list):
        return [p for p in pools
                if isinstance(p, dict)
                and contract in (p.get("token0_address"), p.get("token1_address"))]
    return None


def _fetch_ton_usd():
    """TON/USD via TonAPI rates (keyless) with TTL cache — never raises."""
    now = time.time()
    if _TON_USD_CACHE["price"] is not None and now - _TON_USD_CACHE["ts"] < _DEX_CACHE_TTL:
        return _TON_USD_CACHE["price"]
    data = _dex_get_json(f"{TONAPI_BASE_URL}/rates?tokens=ton&currencies=usd")
    price = None
    if isinstance(data, dict):
        price = _extract_rates_usd(data.get("rates") or {}, "ton")
    _TON_USD_CACHE["price"] = price
    _TON_USD_CACHE["ts"] = now
    return price


def _fetch_jetton_info(contract: str) -> dict:
    """TonAPI /v2/jettons/{contract} → {holders_count, decimals, symbol}.

    One cached call serves holders + decimals (for reserve-based pricing).
    Keyless, best effort, never raises — {} when unavailable.
    """
    if not contract:
        return {}
    now = time.time()
    hit = _JETTON_INFO_CACHE.get(contract)
    if hit and now - hit[0] < _DEX_CACHE_TTL:
        return hit[1]
    info = {}
    data = _dex_get_json(f"{TONAPI_BASE_URL}/jettons/{contract}")
    if isinstance(data, dict):
        jetton = data.get("jetton") if isinstance(data.get("jetton"), dict) else {}
        meta = {}
        for cand in (jetton.get("metadata"), data.get("metadata")):
            if isinstance(cand, dict):
                meta = cand
                break
        for src in (data, jetton, meta):
            if not isinstance(src, dict):
                continue
            if info.get("holders_count") is None and src.get("holders_count") is not None:
                try:
                    info["holders_count"] = int(src.get("holders_count"))
                except (TypeError, ValueError):
                    pass
            if info.get("decimals") is None and src.get("decimals") is not None:
                try:
                    info["decimals"] = int(src.get("decimals"))
                except (TypeError, ValueError):
                    pass
            if info.get("symbol") is None and src.get("symbol"):
                info["symbol"] = str(src.get("symbol"))
    _JETTON_INFO_CACHE[contract] = (now, info)
    return info


def _fetch_holders_count(contract: str):
    """Holders count from TonAPI /v2/jettons/{contract} — best effort, never raises."""
    try:
        return _fetch_jetton_info(contract).get("holders_count")
    except Exception:
        return None


def _build_swap_url(platform: str, token: str, counter: str, side: str = "SELL") -> str:
    """Direct pair-swap link that auto-opens the ACTUAL pair (no homepage/search).

    STON.fi: https://app.ston.fi/swap?ft=<pay>&tt=<receive>
    DeDust:  https://dedust.io/swap/<pay>/<receive>
    Native TON is the literal id 'TON' on both (the EQ-zero pool address is
    normalized to 'TON' — that is what both frontends document and accept).
    """
    def _swap_id(addr: str) -> str:
        return TON_NATIVE_ID if addr == TON_ZERO_ADDRESS else addr

    pay, recv = (counter, token) if str(side).upper() == "BUY" else (token, counter)
    pay, recv = _swap_id(pay), _swap_id(recv)
    if platform == "STON.fi":
        return f"https://app.ston.fi/swap?ft={pay}&tt={recv}"
    return f"https://dedust.io/swap/{pay}/{recv}"


def _ston_pool_price(pool: dict, contract: str, token_decimals):
    """Reserve-based USD price from a single STON pool (counter = TON or USDT).

    price = counter_value_usd / token_units — nano reserves → human units.
    Returns None when the pool/counter/decimals can't be valued.
    """
    if not pool:
        return None
    try:
        t0, t1 = pool.get("token0_address"), pool.get("token1_address")
        if contract == t0:
            t_idx, c_idx = 0, 1
        elif contract == t1:
            t_idx, c_idx = 1, 0
        else:
            return None
        c_addr = t1 if t_idx == 0 else t0
        # STON pools expose scalar reserve0/reserve1 (nano units) — not a
        # DeDust-style reserves[] array.
        reserves = [pool.get("reserve0"), pool.get("reserve1")]
        if c_addr == TON_ZERO_ADDRESS:
            c_dec, c_rate = 9, _fetch_ton_usd()
        elif c_addr == USDT_TON_CONTRACT:
            c_dec, c_rate = 6, 1.0
        else:
            return None  # exotic counter → cannot value in USD
        if not c_rate or token_decimals is None:
            return None
        t_units = float(reserves[t_idx]) / (10 ** int(token_decimals))
        c_units = float(reserves[c_idx]) / (10 ** c_dec)
        if t_units <= 0 or c_units <= 0:
            return None
        return (c_units * c_rate) / t_units
    except Exception:
        return None


def _fetch_ston_market(contract: str, side: str = "SELL") -> dict:
    """STON.fi market — resilient request chain (never aborts on one endpoint):

    1. GET /v1/assets/{contract} → trusted price + trust tags + decimals.
       HTTP 400/404 here (unlisted asset) does NOT stop the flow.
    2. GET /v1/pools/by_market/{contract}/{TON|USDT} → live pools for
       liquidity, pair counter and reserve-based price derivation.
    Excludes untrusted (blacklisted/fake/no-pools…) and dead (no live pools)
    tokens. Never raises; {} when unusable.
    """
    if not contract:
        return {}
    asset = {}
    data = _dex_get_json(f"{STON_API_BASE}/v1/assets/{contract}")
    if isinstance(data, dict):
        asset = data.get("asset") or {}
        tags = {str(t) for t in (asset.get("tags") or [])}
        bad_tags = {
            "asset:blacklisted", "asset:suspicious", "asset:fake",
            "asset:deprecated", "asset:no_pools", "asset:liquidity:no",
        }
        hits = sorted(tags & bad_tags)
        if hits:
            logger.info("STON.fi untrusted token %s tags=%s", contract[:12], hits)
            return {}
    else:
        logger.info("STON.fi /v1/assets unavailable for %s — falling back to pools by_market",
                    contract[:12])
    price = _safe_float(asset.get("dex_price_usd"), None)
    if price is None:
        price = _safe_float(asset.get("third_party_price_usd"), None)
    try:
        decimals = int(asset.get("decimals")) if asset.get("decimals") is not None else None
    except (TypeError, ValueError):
        decimals = None

    pools = _ston_pair_pools(contract)
    mine = []
    if isinstance(pools, list):
        mine = [
            p for p in pools
            if isinstance(p, dict) and not p.get("deprecated")
            and contract in (p.get("token0_address"), p.get("token1_address"))
        ]
        if not mine:
            logger.info("STON.fi token %s has no live pools (dead/no liquidity)", contract[:12])
            return {}

    liquidity = None
    counter = None
    best = None
    if mine:
        total = 0.0
        best_tvl = -1.0
        for p in mine:
            tvl = _safe_float(p.get("lp_total_supply_usd"), 0.0) or 0.0
            total += tvl
            if tvl > best_tvl:
                best, best_tvl = p, tvl
        liquidity = total if total > 0 else None
        if best:
            if best.get("token0_address") == contract:
                counter = best.get("token1_address")
            else:
                counter = best.get("token0_address")
            counter = counter or TON_NATIVE_ID
    elif pools is None:
        # pair lookups AND full list all failed (network) — keep asset price
        if price is None or price <= 0:
            return {}

    # No price from /v1/assets (400/404/0) → derive it from pool reserves.
    if price is None or price <= 0:
        if decimals is None:
            decimals = _fetch_jetton_info(contract).get("decimals")
        price = _ston_pool_price(best, contract, decimals)
        if price is None or price <= 0:
            logger.info("STON.fi price unavailable for %s (asset_data=%s pools=%s)",
                        contract[:12], bool(asset), len(mine))
            return {}
    return {
        "platform": "STON.fi",
        "price": price,
        "liquidity_usd": liquidity,
        "counter": counter or TON_NATIVE_ID,
        "symbol": asset.get("symbol"),
        "decimals": decimals,
        "swap_url": _build_swap_url("STON.fi", contract, counter or TON_NATIVE_ID, side),
    }


def _dedust_pools_cached():
    """GET /v2/pools (full list) with a short TTL cache — the list is large,
    so the monitoring loop must not re-download it per token per cycle.
    Never raises; returns None when never fetched successfully."""
    now = time.time()
    if _DEDUST_POOLS_CACHE["data"] is not None and now - _DEDUST_POOLS_CACHE["ts"] < _DEX_CACHE_TTL:
        return _DEDUST_POOLS_CACHE["data"]
    data = _dex_get_json(f"{DEDUST_API_BASE}/v2/pools")
    if isinstance(data, list):
        _DEDUST_POOLS_CACHE["data"] = data
        _DEDUST_POOLS_CACHE["ts"] = now
        return data
    return _DEDUST_POOLS_CACHE["data"]  # stale-if-any, else None


def _fetch_dedust_market(contract: str, side: str = "SELL") -> dict:
    """DeDust market: price from the deepest pool whose counter is USDT or TON
    (nano reserves → human units → USD), liquidity ≈ 2× counter-side value.
    Never raises; {} when no valued pool exists."""
    if not contract:
        return {}
    pools = _dedust_pools_cached()
    if not isinstance(pools, list):
        return {}
    ton_usd = None
    ton_usd_tried = False
    best = None
    for p in pools:
        if not isinstance(p, dict):
            continue
        assets = p.get("assets") or []
        if len(assets) != 2:
            continue
        idx = None
        for i, a in enumerate(assets):
            if isinstance(a, dict) and a.get("type") == "jetton" and a.get("address") == contract:
                idx = i
        if idx is None:
            continue
        c = 1 - idx
        ca, ta = assets[c], assets[idx]
        if ca.get("type") == "native":
            counter_id = TON_NATIVE_ID
            if not ton_usd_tried:
                ton_usd = _fetch_ton_usd()
                ton_usd_tried = True
            counter_price = ton_usd
        elif ca.get("type") == "jetton" and ca.get("address") == USDT_TON_CONTRACT:
            counter_id = USDT_TON_CONTRACT
            counter_price = 1.0
        else:
            continue  # exotic counter we cannot value in USD → skip pool
        if not counter_price or counter_price <= 0:
            continue
        # Counter decimals are known by definition: TON=9, USDt=6.
        c_dec = 9 if ca.get("type") == "native" else 6
        # Our token's decimals: pool metadata first — DeDust ships `metadata:null`
        # for non-whitelisted jettons — then TonAPI metadata; skip if unknown
        # (guessing 0 would misprice the token by 10^decimals).
        t_meta = (ta.get("metadata") or {}).get("decimals")
        if t_meta is None:
            t_meta = _fetch_jetton_info(contract).get("decimals")
        if t_meta is None:
            logger.info("DeDust pool %s skipped for %s: token decimals unknown",
                        str(p.get("address"))[:12], contract[:12])
            continue
        try:
            t_dec = int(t_meta)
            reserves = p.get("reserves") or []
            c_units = float(reserves[c]) / (10 ** c_dec)
            t_units = float(reserves[idx]) / (10 ** t_dec)
        except Exception:
            continue
        if c_units <= 0 or t_units <= 0:
            continue
        c_usd = c_units * counter_price
        price = c_usd / t_units
        if price <= 0:
            continue
        if best is None or c_usd > best["counter_usd"]:
            best = {"price": price, "counter_usd": c_usd, "counter": counter_id,
                    "pool_address": p.get("address")}
    if best is None:
        return {}
    return {
        "platform": "DeDust",
        "price": best["price"],
        "liquidity_usd": 2.0 * best["counter_usd"],
        "counter": best["counter"],
        "pool_address": best.get("pool_address"),
        "swap_url": _build_swap_url("DeDust", contract, best["counter"], side),
    }


def fetch_dex_market(contract: str, side: str = "SELL") -> dict:
    """Compare STON.fi + DeDust: adopted best price for `side` (BUY=min, SELL=max),
    summed USD liquidity, holders_count and a two-platform comparison string.
    Rejects price≤0, untrusted/dead platforms and absurd cross-platform outliers.
    Never raises."""
    out = {"contract": contract, "side": side, "platforms": {}, "valid": {},
           "best": None, "liquidity_usd": None, "holders_count": None,
           "comparison": None, "reason": None, "side_ar": None}
    if not contract:
        out["reason"] = "no contract"
        return out
    if not _ton_checksum_ok(contract):
        # Corrupt/truncated EQ… address — every API answers HTTP 400 for it,
        # so fail fast with a clear reason instead of burning requests.
        out["reason"] = "invalid address checksum"
        logger.warning("Invalid TON address checksum for %s — skipping DEX queries",
                       contract)
        return out
    for fetcher in (_fetch_ston_market, _fetch_dedust_market):
        try:
            entry = fetcher(contract, side)
        except Exception:
            entry = {}
            logger.warning("DEX fetch failed in %s for %s", fetcher.__name__, contract[:12], exc_info=True)
        if isinstance(entry, dict) and isinstance(entry.get("price"), (int, float)) and entry["price"] > 0:
            out["platforms"][entry["platform"]] = entry
    valid = {
        k: v for k, v in out["platforms"].items()
        if v.get("liquidity_usd") is None or v["liquidity_usd"] > 0
    }
    out["valid"] = valid
    if len(valid) >= 2:
        prices = sorted(v["price"] for v in valid.values())
        if prices[0] > 0 and prices[-1] / prices[0] > DEX_PRICE_OUTLIER_RATIO:
            hi = max(valid, key=lambda k: valid[k]["price"])
            logger.warning(
                "DEX outlier rejected for %s: %s=$%.6g vs min=$%.6g (> %gx)",
                contract[:12], hi, valid[hi]["price"], prices[0], DEX_PRICE_OUTLIER_RATIO)
            valid.pop(hi, None)
            out["valid"] = valid
    if not valid:
        out["reason"] = "no trusted price from STON.fi/DeDust"
        return out
    if str(side).upper() == "BUY":
        best_key = min(valid, key=lambda k: valid[k]["price"])
        side_ar = "أقل سعر"
    else:
        best_key = max(valid, key=lambda k: valid[k]["price"])
        side_ar = "أعلى سعر"
    out["best"] = dict(valid[best_key])
    liqs = [v["liquidity_usd"] for v in valid.values() if v.get("liquidity_usd") is not None]
    out["liquidity_usd"] = sum(liqs) if liqs else None
    out["holders_count"] = _fetch_holders_count(contract)
    if len(valid) >= 2:
        out["comparison"] = " | ".join(f"{k}: ${v['price']:.6g}" for k, v in valid.items())
    out["side_ar"] = side_ar
    return out


def _market_footer(market: dict) -> str:
    """HTML footer for replies/alerts: auto pair-swap link + platform comparison
    + liquidity/holders indicator."""
    if not market:
        return ""
    lines = []
    best = market.get("best") or {}
    url, plat = best.get("swap_url"), best.get("platform")
    if url and plat:
        lines.append(
            f'🔗 <a href="{html.escape(str(url), quote=True)}">افتح الزوج تلقائياً على {html.escape(str(plat))}</a>'
        )
    comp = market.get("comparison")
    if comp:
        lines.append(f"📊 مقارنة المنصات: {html.escape(str(comp))}")
    liq = market.get("liquidity_usd")
    if liq is not None:
        lines.append(f"💧 إجمالي السيولة: {_fmt_usd(liq)}")
    holders = market.get("holders_count")
    if holders is not None:
        try:
            lines.append(f"👥 عدد الحامليين: {int(holders):,}")
        except (TypeError, ValueError):
            pass
    return "\n".join(lines)


def notify_alert_site(event: str, payload: dict = None) -> bool:
    """Optional isolated webhook (non-blocking, short timeout, tight try/except).

    Reads ALERT_SITE_WEBHOOK_URL / ALERT_SITE_WEBHOOK_TOKEN from env at call time.
    URL unset → silent no-op (False). Never raises, never blocks the bot.
    """
    try:
        url = (os.getenv("ALERT_SITE_WEBHOOK_URL") or "").strip()
        if not url:
            return False
        token = (os.getenv("ALERT_SITE_WEBHOOK_TOKEN") or "").strip()
        body = {"event": event, "ts": int(time.time()), "source": "ton-trading-alerts"}
        if isinstance(payload, dict):
            for k, v in payload.items():
                if v is not None:
                    body[k] = v

        def _post():
            try:
                headers = {"Content-Type": "application/json"}
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                requests.post(url, json=body, headers=headers, timeout=3)
            except Exception:
                logger.debug("ALERT_SITE webhook post failed", exc_info=True)

        threading.Thread(target=_post, daemon=True).start()
        return True
    except Exception:
        return False


def _update_token_market_fields(contract: str, liquidity_usd=None, holders_count=None) -> None:
    """Persist last liquidity / holders onto the token dict in tokens.json (best effort)."""
    try:
        if not contract:
            return
        toks = load_tokens()
        changed = False
        for t in toks:
            if str(t.get("contract") or "") != contract:
                continue
            try:
                new_liq = float(liquidity_usd) if liquidity_usd else 0.0
                if new_liq > 0 and abs(_safe_float(t.get("last_liquidity_usd"), 0.0) - new_liq) > 0.01:
                    t["last_liquidity_usd"] = new_liq
                    changed = True
            except (TypeError, ValueError):
                pass
            if holders_count is not None:
                try:
                    new_h = int(holders_count)
                    if t.get("holders_count") != new_h:
                        t["holders_count"] = new_h
                        changed = True
                except (TypeError, ValueError):
                    pass
        if changed:
            save_tokens(toks)
    except Exception:
        logger.warning("Failed updating token market fields for %s", contract[:12], exc_info=True)


# ============ Alert message builders (HTML) ============

def build_market_context(token, state, pool_info) -> str:
    """Compact market snapshot used inside alert messages."""
    lines = []
    pool_info = pool_info or {}
    state = state or {}
    price = _safe_float(pool_info.get("priceUsd"), None)
    if price is None:
        price = _safe_float(pool_info.get("price"), None)
    if price:
        lines.append(f"💰 السعر: <code>{price}</code>")
    liquidity = _safe_float(pool_info.get("liquidity_usd"))
    if liquidity > 0:
        note = " ⚠️ منخفضة" if liquidity < float(MIN_LIQUIDITY_USD_DEFAULT or 0) else ""
        lines.append(f"💧 السيولة: ${liquidity:,.0f}{note}")
    volume = _safe_float(pool_info.get("volume_usd_24h"))
    if volume > 0:
        lines.append(f"📊 حجم 24س: ${volume:,.0f}")
    change = pool_info.get("price_change_24h")
    if change is not None:
        lines.append(f"📈 تغيّر 24س: {change:+.2f}%")
    dex_name = str(pool_info.get("dex_name") or "غير معروف")
    pool_addr = html.escape(str(pool_info.get("address") or "N/A")[:20])
    lines.append(f"🏦 {html.escape(dex_name)} | حوض: <code>{pool_addr}</code>")
    peak = _safe_float(state.get("peak_price"))
    if peak > 0 and price:
        drop = (peak - price) / peak * 100.0
        lines.append(f"🏔 القمة: <code>{peak}</code> (-{drop:.2f}%)")
    return "\n".join(lines)


def format_sharp_drop_analysis(sharp_analysis) -> str:
    """Human-readable lines for the sharp-drop alert."""
    sharp_analysis = sharp_analysis or {}
    drop = _safe_float(sharp_analysis.get("drop_from_peak"))
    lines = [f"📉 تراجع حاد <b>{drop:.2f}%</b> من القمة"]
    peak = _safe_float(sharp_analysis.get("peak"))
    price = _safe_float(sharp_analysis.get("price"))
    if peak > 0 and price > 0:
        lines.append(f"القمة: <code>{peak}</code> ← الآن: <code>{price}</code>")
    liquidity = _safe_float(sharp_analysis.get("liquidity_usd"))
    if liquidity > 0:
        lines.append(f"💧 السيولة وقت الفحص: ${liquidity:,.0f}")
    lines.append("⚠️ تحقق من الحجم والسيولة قبل أي قرار")
    return "\n".join(lines)


def format_holder_risk_summary(holder_summary) -> str:
    """Format the holder-concentration dict for alert messages (HTML)."""
    if not holder_summary:
        return "👥 بيانات الملاك: غير متاح حالياً"
    lines = []
    holders_count = holder_summary.get("holders_count")
    if holders_count:
        lines.append(f"👥 عدد الملاك: <b>{holders_count}</b>")
    top1 = holder_summary.get("top1_pct")
    if top1 is not None:
        lines.append(f"🐋 أكبر محفظة: {top1:.2f}%")
    top10 = holder_summary.get("top10_pct")
    if top10 is not None:
        lines.append(f"🐳 أعلى 10 محافظ: {top10:.2f}%")
    risk = holder_summary.get("risk")
    if risk:
        lines.append(f"🧭 تركّز الملاك: <b>{risk}</b>")
    return "\n".join(lines) if lines else "👥 بيانات الملاك: غير متاح حالياً"


def build_levels_compact(token, state, price) -> str:
    """Compact view of the active levels (HTML-safe numbers only).

    One item per LINE: long one-line ` | ` chains of Arabic text + numbers +
    arrows get scrambled by Telegram's RTL bidi algorithm (tiers ran into each
    other and stray glyphs appeared next to the `%`). Each tier now renders on
    its own clean line.
    """
    state = state or {}
    parts = []
    side = state.get("last_trade_side")
    ref = _safe_float(state.get("buy_ref"))
    sell_price = _safe_float(state.get("sell_price"))

    if side == "SELL" and sell_price > 0:
        parts.append(f"🔴 بيع عند <code>{sell_price}</code>")
        pct = float(POST_SELL_PULLBACK_PCT_DEFAULT or 3.0)
        parts.append(f"🔁 إعادة شراء ≤ <code>{sell_price * (1 - pct / 100.0)}</code>")
    if ref > 0:
        parts.append(f"🟢 مرجع شراء <code>{ref}</code>")
        for tier in (state.get("sell_tiers") or [])[:6]:
            if not isinstance(tier, dict):
                continue
            mark = "✅" if tier.get("done") else "⏳"
            parts.append(
                f"{mark} {_safe_float(tier.get('pct')):g}% → <code>{_safe_float(tier.get('price'))}</code>"
            )
    peak = _safe_float(state.get("peak_price"))
    if peak > 0:
        parts.append(f"🏔 قمة <code>{peak}</code>")
    if price and ref > 0:
        change = (price - ref) / ref * 100.0
        parts.append(f"📈 {change:+.2f}% من المرجع")
    if state.get("trail_active"):
        parts.append("🐘 تراجع بعد الربح: مفعّل")
    liq = _safe_float(state.get("last_liquidity_usd"))
    if liq > 0:
        note = " ⚠️ سيولة منخفضة" if liq < float(MIN_LIQUIDITY_USD_DEFAULT or 0) else ""
        parts.append(f"💧 {_fmt_usd(liq)}{note}")
    else:
        parts.append("💧 سيولة: غير متوفرة ⚠️")
    try:
        holders = state.get("holders_count")
        if holders is not None:
            parts.append(f"👥 {int(holders):,}")
    except (TypeError, ValueError):
        pass
    return "\n".join(parts) if parts else "— لا توجد مستويات محددة —"


# ============ Tiered levels / trade state ============

def _generate_sell_tiers(ref: float) -> list:
    """Build the sequential sell-tier ladder above a buy reference."""
    tiers = []
    for pct in (SELL_TIER_PCTS_DEFAULT or [5.0, 10.0, 20.0, 30.0]):
        pct = float(pct)
        tiers.append({
            "pct": pct,
            "price": ref * (1.0 + pct / 100.0),
            "done": False,
            "done_ts": 0,
        })
    return tiers


def _level_cooldown_ok(state: dict, now: int) -> bool:
    period = int(TIER_COOLDOWN_PERIOD or 600)
    return (now - _safe_float(state.get("levels_alert_ts"))) > period


def _mark_level_alert(state: dict, now: int) -> None:
    state["levels_alert_ts"] = int(now)


def _apply_buy(token: dict, price: float) -> dict:
    """Record a buy reference and (re)arm the sell-tier ladder."""
    name = token.get("name") or "UNKNOWN"
    st = ensure_state(name)
    st["buy_ref"] = float(price)
    st["buy_ref_ts"] = int(time.time())
    st["last_trade_side"] = "BUY"
    st.pop("sell_price", None)
    st.pop("sell_ts", None)
    st["trail_active"] = False
    st["trail_peak"] = 0.0
    st["sell_tiers"] = _generate_sell_tiers(float(price))
    save_state(monitoring_state)
    return st


def _apply_sell(token: dict, price: float) -> dict:
    """Record a sell execution and arm the post-sell pullback watch."""
    name = token.get("name") or "UNKNOWN"
    st = ensure_state(name)
    st["last_trade_side"] = "SELL"
    st["sell_price"] = float(price)
    st["sell_ts"] = int(time.time())
    st["trail_active"] = False
    st["trail_peak"] = 0.0
    save_state(monitoring_state)
    return st


def evaluate_tiered_levels(token, state, price, now, pool_info=None, market=None) -> bool:
    """Evaluate tiered sell levels, buy-dip, trailing-profit and post-sell
    pullback alerts. Sends at most one alert per TIER_COOLDOWN_PERIOD.

    All progress is stored inside `state` (persisted by check_token).
    Returns True when an alert was sent.
    """
    if not price or price <= 0:
        return False
    name = token.get("name") or "UNKNOWN"
    safe_name = html.escape(name)
    ref = _safe_float(state.get("buy_ref"))
    side = state.get("last_trade_side")
    sent = False
    market = market or {}

    def _alert(title: str, body: str) -> bool:
        nonlocal sent
        if not _level_cooldown_ok(state, now):
            return False
        footer = _market_footer(market)
        msg = (
            f"{title}\n\n{body}\n\n"
            f"📐 المستويات: {build_levels_compact(token, state, price)}"
            + (f"\n{footer}" if footer else "")
        )
        if send_telegram(msg):
            _mark_level_alert(state, now)
            sent = True
            best = market.get("best") or {}
            notify_alert_site("price_alert", {
                "type": "level", "title": title, "name": name,
                "contract": token.get("contract"), "price": price,
                "liquidity_usd": market.get("liquidity_usd"),
                "holders_count": market.get("holders_count"),
                "swap_url": best.get("swap_url"),
                "platform": best.get("platform"),
                "comparison": market.get("comparison"),
            })
            return True
        return False

    # ---------- After a recorded SELL: wait for pullback to re-entry ----------
    if side == "SELL":
        sell_price = _safe_float(state.get("sell_price"))
        if sell_price > 0:
            pct = float(POST_SELL_PULLBACK_PCT_DEFAULT or 3.0)
            trigger = sell_price * (1.0 - pct / 100.0)
            if price <= trigger:
                _alert(
                    f"🔁 <b>تراجع بعد البيع - {safe_name}</b>",
                    f"سعر البيع: <code>{sell_price}</code> | الآن: <code>{price}</code>\n"
                    f"نقطة إعادة الشراء المتوقعة: ≤ <code>{trigger}</code> "
                    f"(تراجع {pct:g}% من سعر البيع)",
                )
        return sent

    # ---------- Buy side (or plain reference monitoring) ----------
    if ref <= 0:
        return False

    # Arm / track the trailing "retreat after profit" watch.
    arm_pct = float(PULLBACK_AFTER_PROFIT_PCT_DEFAULT or 10.0)
    if price >= ref * (1.0 + arm_pct / 100.0):
        state["trail_active"] = True
    if state.get("trail_active"):
        trail_peak = max(_safe_float(state.get("trail_peak")), price)
        state["trail_peak"] = trail_peak
        retreat_pct = float(TRAILING_PULLBACK_PCT_DEFAULT or 4.0)
        if trail_peak > ref and price <= trail_peak * (1.0 - retreat_pct / 100.0):
            profit_pct = (trail_peak - ref) / ref * 100.0
            if _alert(
                f"🏔 <b>تراجع بعد الربح - {safe_name}</b>",
                f"قمة الربح: <code>{trail_peak}</code> | الآن: <code>{price}</code>\n"
                f"تراجع {retreat_pct:g}% من القمة بعد ربح {profit_pct:.1f}% من المرجع "
                f"<code>{ref}</code>",
            ):
                state["trail_active"] = False
                state["trail_peak"] = 0.0

    # Buy-dip alert (price well below the recorded reference).
    dip_pct = float(BUY_DIP_PCTS_DEFAULT or 5.0)
    dip_trigger = ref * (1.0 - dip_pct / 100.0)
    if price <= dip_trigger:
        below = (ref - price) / ref * 100.0
        _alert(
            f"🛒 <b>فرصة شراء عند التراجع - {safe_name}</b>",
            f"السعر: <code>{price}</code> | مرجع الشراء: <code>{ref}</code>\n"
            f"تراجع {below:.2f}% عن المرجع (حد التنبيه {dip_pct:g}%)",
        )

    # Sequential sell tiers above the reference.
    tiers = state.get("sell_tiers")
    if not tiers:
        tiers = _generate_sell_tiers(ref)
        state["sell_tiers"] = tiers
    for tier in tiers:
        if not isinstance(tier, dict) or tier.get("done"):
            continue
        tier_price = _safe_float(tier.get("price"))
        tier_pct = _safe_float(tier.get("pct"))
        if tier_price > 0 and price >= tier_price:
            if _alert(
                f"💸 <b>بيع شريحة {tier_pct:g}% - {safe_name}</b>",
                f"السعر بلغ <code>{price}</code> ≥ هدف الشريحة <code>{tier_price}</code>\n"
                f"من مرجع الشراء <code>{ref}</code> — ربح الشريحة {tier_pct:g}%",
            ):
                tier["done"] = True
                tier["done_ts"] = int(now)

    return sent


def _build_levels_message(name: str) -> str:
    """Detailed /levels report for one token (HTML)."""
    token = _find_token(load_tokens(), name)
    if not token:
        return f"❌ لا توجد عملة باسم <b>{html.escape(name or '')}</b>. اكتب /list لعرض العملات."
    tname = token.get("name") or "UNKNOWN"
    st = ensure_state(tname)
    lines = [f"📊 <b>المستويات - {html.escape(tname)}</b>"]
    contract = str(token.get("contract") or "")
    if contract:
        lines.append(f"🔗 العقد: <code>{html.escape(contract)}</code>")
    target = _safe_float(token.get("target_sell_price"))
    if target > 0:
        lines.append(f"🏁 السعر الهدف المحفوظ: <code>{target}</code>")

    side = st.get("last_trade_side")
    if side == "SELL":
        lines.append("الحالة: 🔴 بعد البيع (مراقبة التراجع لإعادة شراء)")
    elif side == "BUY":
        lines.append("الحالة: 🟢 بعد الشراء (مراقبة شرائح البيع)")
    else:
        lines.append("الحالة: ⚪ لا توجد صفقة مسجلة (استخدم /buy أو /setref)")

    ref = _safe_float(st.get("buy_ref"))
    if ref > 0:
        lines.append(f"🎯 مرجع الشراء: <code>{ref}</code>")
    sell_price = _safe_float(st.get("sell_price"))
    if sell_price > 0:
        lines.append(f"💸 سعر البيع: <code>{sell_price}</code>")

    tiers = st.get("sell_tiers") or []
    if tiers:
        lines.append("📦 شرائح البيع:")
        for tier in tiers:
            if not isinstance(tier, dict):
                continue
            status = "✅" if tier.get("done") else "⏳"
            lines.append(
                f"  {status} {_safe_float(tier.get('pct')):g}% → <code>{_safe_float(tier.get('price'))}</code>"
            )

    peak = _safe_float(st.get("peak_price"))
    if peak > 0:
        lines.append(f"🏔 أعلى قمة مسجلة: <code>{peak}</code>")
    if st.get("trail_active"):
        trail_peak = _safe_float(st.get("trail_peak"))
        lines.append(f"🐘 مراقبة التراجع بعد الربح: مفعّلة (القمة <code>{trail_peak}</code>)")
    liquidity = _safe_float(st.get("last_liquidity_usd"))
    if liquidity > 0:
        lines.append(f"💧 آخر سيولة معروفة: ${liquidity:,.0f}")
        if liquidity < float(MIN_LIQUIDITY_USD_DEFAULT or 0):
            lines.append("⚠️ تحذير: سيولة منخفضة")
    else:
        lines.append("💧 السيولة: غير متوفرة ⚠️")
    holders = st.get("holders_count")
    try:
        if holders is not None and int(holders) >= 0:
            lines.append(f"👥 عدد الحامليين: {int(holders):,}")
        else:
            lines.append("👥 عدد الحامليين: غير متوفر")
    except (TypeError, ValueError):
        lines.append("👥 عدد الحامليين: غير متوفر")
    dex_name = st.get("last_dex_name")
    if dex_name:
        lines.append(f"🏦 المصدر: {html.escape(str(dex_name))}")

    ctx = _get_trade_context(token)
    price, note = ctx["price"], ctx["note"]
    if price:
        lines.append(f"💱 السعر الحالي: <code>{price}</code> ({note})")
    else:
        lines.append(f"💱 السعر الحالي: {note or 'غير متاح'}")
    footer = _market_footer(ctx.get("market") or {})
    if footer:
        lines.append(footer)

    now = int(time.time())
    last_alert = _safe_float(st.get("levels_alert_ts"))
    remaining = int(TIER_COOLDOWN_PERIOD or 600) - int(now - last_alert)
    if remaining > 0:
        lines.append(f"⏸ التنبيهات التالية بعد: {remaining} ثانية (مهلة التهدئة)")
    return "\n".join(lines)


def get_top_pool_and_price(contract: str):
    """Return (top_pool_address, current_price_usd) — or (None, None).

    Backed by _safe_get_pool_info so it can never raise. The first element is
    the pool contract address (used by _resolve_trade_price), the second the
    current USD price of the token.
    """
    info = _safe_get_pool_info(contract)
    if not info:
        return None, None
    price = info.get("priceUsd")
    if price is None:
        price = info.get("price")
    if not price:
        return None, None
    return info.get("address"), price


# ============ Contract validation (add-token flow) ============
_TON_RAW_RE = re.compile(r"^(0x)?[0-9a-fA-F]{64}$")     # raw hex address
_TON_USER_RE = re.compile(r"^[A-Za-z0-9_-]{48}$")      # user-friendly EQ/UQ/... base64url


def _crc16_xmodem(data: bytes) -> int:
    """CRC16-XMODEM (poly 0x1021, init 0) — the TEP-64 address checksum."""
    crc = 0
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def _ton_checksum_ok(text: str) -> bool:
    """TEP-64 checksum verification for the user-friendly form.

    Raw hex (0x…) has no embedded checksum → format-valid is enough.
    Returns False for corrupt/truncated EQ… addresses (they are rejected by
    STON.fi / TonAPI with HTTP 400, so catch them BEFORE any API call).
    """
    if not text:
        return False
    if _TON_RAW_RE.match(text):
        return True
    if not _TON_USER_RE.match(text):
        return False
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        if len(raw) != 36:
            return False
        return _crc16_xmodem(raw[0:34]) == int.from_bytes(raw[34:36], "big")
    except Exception:
        return False


def _is_valid_ton_address(text: str) -> bool:
    """Accept raw hex (0x + 64 hex chars) or user-friendly base64url (48 chars)
    WITH a valid TEP-64 checksum (strengthened — corrupt addresses that used
    to slip through format-only checks are rejected by every API with HTTP 400)."""
    if not text or len(text) > 200:
        return False
    if not (_TON_RAW_RE.match(text) or _TON_USER_RE.match(text)):
        return False
    return _ton_checksum_ok(text)


def _fetch_token_preview(contract: str):
    """Live API check of the contract against GeckoTerminal.

    Returns (ok, error_message_arabic, symbol). NEVER raises — network and
    API failures become a clear user-facing message instead of silence.
    """
    try:
        resp = requests.get(
            f"{GECKOTERMINAL_BASE_URL}/networks/{NETWORK}/tokens/{contract}",
            timeout=10,
        )
        if resp.status_code == 200:
            attrs = ((resp.json() or {}).get("data") or {}).get("attributes") or {}
            symbol = str(attrs.get("symbol") or attrs.get("name") or "").strip()
            return True, "", symbol
        if resp.status_code == 404:
            return False, "❌ العقد غير موجود على شبكة TON أو لا توجد له بيانات في المصدر بعد.", ""
        return False, f"❌ تعذر التحقق من العقد (رمز الخدمة {resp.status_code}) — أعد المحاولة لاحقاً.", ""
    except Exception as e:
        logger.error("Contract API request failed for %s: %s", contract, e)
        return False, "❌ تعذر جلب بيانات العقد من API — تحقق من الاتصال وأعد إرسال العقد.", ""


# ============ Free-text / conversation router (registered LAST) ============
# telebot runs the FIRST matching handler only, so everything registered above
# keeps priority; this router only sees free text and unknown commands.

@bot.message_handler(func=lambda m: True, content_types=['text'])
@_safe_handler
def handle_free_text(message: types.Message):
    if not is_authorized(message):
        return
    chat_id = str(message.chat.id)
    text = (message.text or "").strip()
    state = user_states.get(chat_id) or {}
    step = state.get("step")
    data = state.get("data") or {}
    logger.debug("Free-text router: chat=%s step=%r text=%.60r", chat_id, step, text)

    # ---- Conversation: add token (contract → name → price → side) ----
    if step == "add_contract":
        logger.info("Contract handler entered: chat=%s step=add_contract text=%.80r", chat_id, text)
        if not _is_valid_ton_address(text):
            if _TON_USER_RE.match(text):
                # 48 chars but checksum fails → corrupt/truncated address
                logger.warning("Contract rejected (bad checksum): chat=%s text=%.80r", chat_id, text)
                _reply(
                    message,
                    "❌ <b>checksum العنوان غير صحيح</b> — العنوان محرف أو ناقص (48 رمزاً لكن "
                    "بصمة CRC لا تطابق).\n"
                    "انسخ العقد <b>كاملاً</b> من المحفظة أو المستكشف (tonviewer/tonscan) وأعد الإرسال.\n"
                    "أو اضغط 🔙 رجوع للقائمة.",
                    BACK_KEYBOARD,
                )
                return
            logger.warning("Contract rejected (bad format): chat=%s text=%.80r", chat_id, text)
            _reply(
                message,
                "❌ <b>عنوان العقد غير صالح</b> — أرسل عنوان TON صحيح:\n"
                "• صيغة المستخدم: <code>EQ…</code> (48 رمزاً) أو\n"
                "• الصيغة الخام: <code>0x</code> + 64 خانة.\n"
                "أعد الإرسال أو اضغط 🔙 رجوع للقائمة.",
                BACK_KEYBOARD,
            )
            return
        ok, err, symbol = _fetch_token_preview(text)
        if not ok:
            logger.error("Contract API check failed: chat=%s contract=%s → %s", chat_id, text, err)
            _reply(message, err + "\n\nأعد إرسال العقد بعد التأكد، أو اضغط 🔙 رجوع للقائمة.", BACK_KEYBOARD)
            return
        logger.info("Contract accepted: chat=%s contract=%s symbol=%s", chat_id, text, symbol or "?")
        data["contract"] = text
        state["data"] = data
        state["step"] = "add_name"
        user_states[chat_id] = state
        if symbol:
            hint = f"🏷️ أرسل <b>اسم العملة</b> (المقترح: <code>{html.escape(symbol)}</code>):"
        else:
            hint = "🏷️ أرسل <b>اسم العملة</b> (مثال: VICX):"
        _reply(message, hint, BACK_KEYBOARD)
        return

    if step == "add_name":
        if not text or len(text) > 64:
            _reply(message, "❌ الاسم غير صالح — أعد الإرسال.", BACK_KEYBOARD)
            return
        data["name"] = text
        state["data"] = data
        state["step"] = "add_price"
        user_states[chat_id] = state
        _reply(message, "💰 أرسل <b>السعر الهدف</b> (رقم أكبر من صفر):", BACK_KEYBOARD)
        return

    if step == "add_price":
        try:
            price = float(text.replace(",", "."))
        except ValueError:
            _reply(message, "❌ السعر يجب أن يكون رقماً صحيحاً — أعد الإرسال.", BACK_KEYBOARD)
            return
        if price <= 0:
            _reply(message, "❌ السعر يجب أن يكون أكبر من صفر.", BACK_KEYBOARD)
            return
        data["target_price"] = price
        state["data"] = data
        state["step"] = "add_side"
        user_states[chat_id] = state
        _reply(message, "🎯 نوع العملية:", build_side_keyboard())
        return

    if step == "add_side":
        if text == SIDE_BUY:
            data["type"] = "BUY"
        elif text == SIDE_SELL:
            data["type"] = "SELL"
        else:
            _reply(message, "اختر نوع العملية من الأزرار:", build_side_keyboard())
            return
        try:
            saved = save_conversation_token(data)
        except Exception as e:
            logger.error("save_conversation_token failed: %s", e)
            _reply(message, "❌ حفظ العملة فشل — أعد المحاولة.", MAIN_KEYBOARD)
            return
        user_states.pop(chat_id, None)
        _reply(
            message,
            f"✅ تمت إضافة <b>{html.escape(saved.get('name', ''))}</b> — هدف <code>{saved.get('target_price')}</code>.\n\n"
            + build_tokens_overview_message(),
            MAIN_KEYBOARD,
        )
        return

    # ---- Conversation: edit token ----
    if step == "edit_pick_token":
        token = _find_token(load_tokens(), text)
        if not token:
            _reply(message, "❌ لا توجد عملة بهذا الاسم — اختر من القائمة:", build_edit_tokens_keyboard())
            return
        data["target"] = token.get("name")
        state["data"] = data
        state["step"] = "edit_field"
        user_states[chat_id] = state
        _reply(message, f"✏️ تعديل <b>{html.escape(token.get('name', ''))}</b> — اختر الحقل:", build_edit_fields_keyboard())
        return

    if step == "edit_field":
        if text == EDIT_NAME:
            data["field"] = "name"
            state["data"] = data
            state["step"] = "edit_value"
            user_states[chat_id] = state
            _reply(message, "🏷️ أرسل <b>الاسم الجديد</b>:", BACK_KEYBOARD)
        elif text == EDIT_PRICE:
            data["field"] = "target_sell_price"
            state["data"] = data
            state["step"] = "edit_value"
            user_states[chat_id] = state
            _reply(message, "🎯 أرسل <b>السعر الهدف الجديد</b>:", BACK_KEYBOARD)
        elif text == EDIT_SIDE:
            state["step"] = "edit_side"
            user_states[chat_id] = state
            _reply(message, "🔄 اختر نوع العملية:", build_side_keyboard())
        else:
            _reply(message, "اختر حقلًا من الأزرار:", build_edit_fields_keyboard())
        return

    if step == "edit_side":
        if text == SIDE_BUY:
            value = "BUY"
        elif text == SIDE_SELL:
            value = "SELL"
        else:
            _reply(message, "اختر نوع العملية من الأزرار:", build_side_keyboard())
            return
        updated = update_existing_token(data.get("target"), "side", value)
        user_states.pop(chat_id, None)
        if not updated:
            _reply(message, "❌ لم يتم العثور على العملة.", MAIN_KEYBOARD)
            return
        _reply(message, f"✅ تم تحديث نوع العملية لـ <b>{html.escape(updated.get('name', ''))}</b> → <b>{value}</b>.", MAIN_KEYBOARD)
        return

    if step == "edit_value":
        field = data.get("field")
        target = data.get("target")
        if field == "name":
            value = text
        else:
            try:
                value = float(text.replace(",", "."))
            except ValueError:
                _reply(message, "❌ الرقم غير صالح — أعد الإرسال.", BACK_KEYBOARD)
                return
            if value <= 0:
                _reply(message, "❌ الرقم يجب أن يكون أكبر من صفر.", BACK_KEYBOARD)
                return
        updated = update_existing_token(target, field, value)
        user_states.pop(chat_id, None)
        if not updated:
            _reply(message, "❌ لم يتم العثور على العملة.", MAIN_KEYBOARD)
            return
        _reply(message, f"✅ تم تحديث <b>{html.escape(updated.get('name', ''))}</b> بنجاح.", MAIN_KEYBOARD)
        return

    # ---- Conversation: quick buy/sell (market price) ----
    if step == "trade_pick_token":
        token = _find_token(load_tokens(), text)
        if not token:
            _reply(message, "❌ لا توجد عملة بهذا الاسم — اختر من القائمة:", build_edit_tokens_keyboard())
            return
        data["target"] = token.get("name")
        state["data"] = data
        state["step"] = "trade_side"
        user_states[chat_id] = state
        _reply(message, f"🎯 <b>{html.escape(token.get('name', ''))}</b> — اختر العملية:", build_side_keyboard())
        return

    if step == "trade_side":
        if text not in (SIDE_BUY, SIDE_SELL):
            _reply(message, "اختر العملية من الأزرار:", build_side_keyboard())
            return
        token = _find_token(load_tokens(), data.get("target") or "")
        if not token:
            user_states.pop(chat_id, None)
            _reply(message, "❌ لم يتم العثور على العملة.", MAIN_KEYBOARD)
            return
        trade_side = "BUY" if text == SIDE_BUY else "SELL"
        ctx = _get_trade_context(token, side=trade_side)
        price, note = ctx["price"], ctx["note"]
        if price is None:
            user_states.pop(chat_id, None)
            _reply(message, note or "❌ تعذر جلب السعر الحالي.", MAIN_KEYBOARD)
            return
        market = ctx.get("market") or {}
        if trade_side == "BUY":
            st = _apply_buy(token, price)
            result = (
                f"🟢 <b>تم تسجيل شراء</b> {html.escape(token.get('name', ''))} عند <code>{price}</code> ({note})\n"
                f"📦 شرائح البيع المُفعّلة: {len(st.get('sell_tiers') or [])}"
            )
        else:
            _apply_sell(token, price)
            result = (
                f"🔴 <b>تم تسجيل بيع</b> {html.escape(token.get('name', ''))} عند <code>{price}</code> ({note})"
            )
        footer = _market_footer(market)
        if footer:
            result += f"\n{footer}"
        user_states.pop(chat_id, None)
        result += f"\n\n📐 {build_levels_compact(token, ensure_state(token.get('name')), price)}"
        _reply(message, result, MAIN_KEYBOARD)
        notify_alert_site("trade", {
            "action": trade_side, "name": token.get("name"),
            "contract": token.get("contract"), "price": price,
            "platform": ctx.get("platform"),
            "liquidity_usd": market.get("liquidity_usd"),
            "holders_count": market.get("holders_count"),
            "swap_url": ctx.get("swap_url"),
            "comparison": ctx.get("comparison"),
        })
        return

    # ---- Conversation: reset peak + levels ----
    if step == "reset_pick_token":
        token = _find_token(load_tokens(), text)
        if not token:
            _reply(message, "❌ لا توجد عملة بهذا الاسم — اختر من القائمة:", build_edit_tokens_keyboard())
            return
        canonical = token.get("name") or text
        st = ensure_state(canonical)
        st["peak_price"] = 0.0
        for key in _LEVEL_STATE_KEYS:
            st.pop(key, None)
        st.pop("last_sharp_drop_alert_ts", None)
        save_state(monitoring_state)
        user_states.pop(chat_id, None)
        _reply(message, f"🔄 تمت إعادة تصفير القمة والمستويات لـ <b>{html.escape(canonical)}</b>.", MAIN_KEYBOARD)
        return

    # ---- Nothing matched ----
    if text.startswith("/"):
        _reply(message, "❓ أمر غير معروف — اكتب /help لعرض قائمة الأوامر.", MAIN_KEYBOARD)
    else:
        _reply(message, "استخدم الأزرار بالأسفل أو اكتب /help لعرض الأوامر.", MAIN_KEYBOARD)
