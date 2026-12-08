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


def _estimate_price_impact_pct(liquidity_usd: float, ref_usd: float) -> float:
    """
    Rough AMM price-impact estimate for a reference trade size.
    Assumes ~50/50 pool depth and constant-product approximation: impact ~= ref / (liquidity/2) * 100.
    This is an estimate (not an execution quote).
    """
    liq = float(liquidity_usd or 0.0)
    ref = float(ref_usd or 0.0)
    if liq <= 0 or ref <= 0:
        return 9999.0
    side_depth = liq / 2.0
    if side_depth <= 0:
        return 9999.0
    return (ref / side_depth) * 100.0


def build_swap_url(dex_id: str, token_contract: str, pool_address: str = None, api_swap_url: str = None) -> str:
    """Build a direct swap URL that opens the token pair ready on the selected platform."""
    if api_swap_url:
        return api_swap_url
    dex = (dex_id or "").lower()
    if "ston" in dex:
        return f"https://app.ston.fi/swap?ft=TON&tt={token_contract}&chartVisible=false"
    if "dedust" in dex:
        return f"https://dedust.io/swap/TON/{token_contract}"
    if pool_address:
        return f"https://www.geckoterminal.com/ton/pools/{pool_address}"
    return f"https://www.geckoterminal.com/ton/tokens/{token_contract}"


def fetch_token_pools(contract: str) -> list:
    """Fetch available pools for a token from GeckoTerminal (best-effort)."""
    url = f"{GECKOTERMINAL_BASE_URL}/networks/{NETWORK}/tokens/{contract}/pools?page=1"
    try:
        response = requests.get(url, timeout=10)
        response.raise_for_status()
        data = response.json()
        pools = data.get("data", []) or []
        out = []
        for p in pools[:MAX_POOLS_TO_COMPARE]:
            attrs = p.get("attributes", {}) or {}
            rel = p.get("relationships", {}) or {}
            dex_id = ((rel.get("dex") or {}).get("data") or {}).get("id") or attrs.get("dex_id") or ""
            pool_address = attrs.get("address") or p.get("id")
            liquidity_usd = _safe_float(attrs.get("reserve_in_usd"), 0.0)
            price_usd = _safe_float(attrs.get("base_token_price_usd"), 0.0)
            api_swap_url = attrs.get("swap_url")
            out.append({
                "pool_address": pool_address,
                "dex_id": dex_id,
                "dex_name": _normalize_dex_name(dex_id),
                "price_usd": price_usd,
                "liquidity_usd": liquidity_usd,
                "reserve_in_usd": liquidity_usd,
                "api_swap_url": api_swap_url,
                "swap_url": build_swap_url(dex_id, contract, pool_address, api_swap_url),
            })
        return out
    except Exception as e:
        logger.error(f"Error fetching pools for {contract}: {e}")
        return []


def choose_best_pool(pools: list, min_liquidity_usd: float = None, ref_usd: float = None) -> dict | None:
    """
    Choose best pool by safety/execution quality.
    Filters very weak liquidity, then ranks by lower estimated impact, then higher liquidity.
    """
    min_liq = MIN_LIQUIDITY_USD_DEFAULT if min_liquidity_usd is None else float(min_liquidity_usd)
    ref = PRICE_IMPACT_REF_USD_DEFAULT if ref_usd is None else float(ref_usd)
    candidates = []
    for p in pools:
        liq = _safe_float(p.get("liquidity_usd"), 0.0)
        price = _safe_float(p.get("price_usd"), 0.0)
        if price <= 0 or liq < min_liq:
            continue
        impact = _estimate_price_impact_pct(liq, ref)
        enriched = dict(p)
        enriched["price_impact_pct_est"] = impact
        # score: lower impact is better; tie-breaker by higher liquidity
        enriched["score"] = (-impact, liq)
        candidates.append(enriched)

    if not candidates:
        # fallback: allow best-liquidity pool even if below min, as long as it has price
        priced = []
        for p in pools:
            price = _safe_float(p.get("price_usd"), 0.0)
            liq = _safe_float(p.get("liquidity_usd"), 0.0)
            if price <= 0:
                continue
            enriched = dict(p)
            enriched["price_impact_pct_est"] = _estimate_price_impact_pct(liq, ref)
            enriched["score"] = (-enriched["price_impact_pct_est"], liq)
            priced.append(enriched)
        candidates = priced

    if not candidates:
        return None
    candidates.sort(key=lambda x: x.get("score", (-999999, 0)), reverse=True)
    return candidates[0]


def get_top_pool_and_price(contract: str):
    """Backward-compatible wrapper: return (pool_address, price_usd) for best pool."""
    best = get_best_pool_info(contract)
    if not best:
        return None, None
    return best.get("pool_address"), best.get("price_usd")


def get_best_pool_info(contract: str, min_liquidity_usd: float = None, ref_usd: float = None) -> dict | None:
    """Fetch pools, compare them, and return best pool info (with swap link and impact estimate)."""
    min_liq = MIN_LIQUIDITY_USD_DEFAULT if min_liquidity_usd is None else float(min_liquidity_usd)
    ref = PRICE_IMPACT_REF_USD_DEFAULT if ref_usd is None else float(ref_usd)
    pools = fetch_token_pools(contract)
    if not pools:
        logger.warning(f"No pools found for contract: {contract}")
        return None
    best = choose_best_pool(pools, min_liquidity_usd=min_liq, ref_usd=ref)
    if not best:
        return None
    best["compared_pools_count"] = len(pools)
    # Keep a compact comparison summary (top 3) for alerts
    ranked = []
    for p in pools:
        liq = _safe_float(p.get("liquidity_usd"), 0.0)
        price = _safe_float(p.get("price_usd"), 0.0)
        if price <= 0:
            continue
        ranked.append({
            "dex_name": p.get("dex_name"),
            "pool_address": p.get("pool_address"),
            "liquidity_usd": liq,
            "price_usd": price,
            "price_impact_pct_est": _estimate_price_impact_pct(liq, ref),
            "swap_url": p.get("swap_url"),
        })
    ranked.sort(key=lambda x: (-(x["liquidity_usd"] < min_liq), x["price_impact_pct_est"], -x["liquidity_usd"]))
    best["top_pools"] = ranked[:3]
    best["min_liquidity_usd"] = min_liq
    best["price_impact_ref_usd"] = ref
    return best


def fetch_holder_risk_summary(contract: str) -> dict:
    """
    Best-effort holder/wallet concentration summary (public TonAPI).
    This is an estimate, not a definitive team-activity proof.
    """
    summary = {
        "ok": False,
        "holders_count": None,
        "top1_pct": None,
        "top5_pct": None,
        "top10_pct": None,
        "admin_address": None,
        "admin_in_top_holders": None,
        "top_holders": [],
        "notes": [],
        "source": "tonapi",
    }
    headers = {"Accept": "application/json"}
    try:
        info_resp = requests.get(f"https://tonapi.io/v2/jettons/{contract}", headers=headers, timeout=10)
        info = info_resp.json() if info_resp.ok else {}
    except Exception as e:
        info = {}
        summary["notes"].append(f"تعذر جلب بيانات الجيتون: {e}")

    try:
        holders_resp = requests.get(
            f"https://tonapi.io/v2/jettons/{contract}/holders",
            params={"limit": 10},
            headers=headers,
            timeout=10,
        )
        holders_data = holders_resp.json() if holders_resp.ok else {}
    except Exception as e:
        holders_data = {}
        summary["notes"].append(f"تعذر جلب قائمة الحاملين: {e}")

    total_supply = _safe_float(info.get("total_supply"), 0.0)
    holders_count = info.get("holders_count")
    admin = (info.get("admin") or {}).get("address") if isinstance(info.get("admin"), dict) else info.get("admin")
    summary["holders_count"] = holders_count
    summary["admin_address"] = admin

    addresses = holders_data.get("addresses") or holders_data.get("holders") or []
    parsed = []
    for h in addresses[:10]:
        owner = h.get("owner") or {}
        owner_addr = owner.get("address") if isinstance(owner, dict) else (h.get("address") or h.get("owner_address"))
        owner_name = owner.get("name") if isinstance(owner, dict) else None
        balance = _safe_float(h.get("balance"), 0.0)
        pct = (balance / total_supply * 100.0) if total_supply > 0 else None
        parsed.append({
            "address": owner_addr,
            "name": owner_name,
            "balance": balance,
            "pct": pct,
            "is_wallet": owner.get("is_wallet") if isinstance(owner, dict) else None,
        })

    summary["top_holders"] = parsed
    if parsed:
        pcts = [p["pct"] for p in parsed if p.get("pct") is not None]
        summary["top1_pct"] = pcts[0] if len(pcts) >= 1 else None
        summary["top5_pct"] = sum(pcts[:5]) if pcts else None
        summary["top10_pct"] = sum(pcts[:10]) if pcts else None
        if admin:
            admin_norm = str(admin)
            summary["admin_in_top_holders"] = any(str(x.get("address")) == admin_norm for x in parsed)
        summary["ok"] = True

    # Heuristic notes (explicitly non-conclusive)
    if summary["top1_pct"] is not None:
        if summary["top1_pct"] >= 20:
            summary["notes"].append(f"تركّز عالٍ: أكبر حامل يملك ~{summary['top1_pct']:.2f}% من الإمداد.")
        elif summary["top1_pct"] >= 10:
            summary["notes"].append(f"تركّز ملحوظ: أكبر حامل يملك ~{summary['top1_pct']:.2f}%.")
    if summary["top10_pct"] is not None and summary["top10_pct"] >= 50:
        summary["notes"].append(f"أعلى 10 حاملين يملكون ~{summary['top10_pct']:.2f}% (خطر تركز/تفريغ).")
    if summary["admin_in_top_holders"] is True:
        summary["notes"].append("عنوان admin/المُصدر يظهر ضمن كبار الحاملين (إشارة تقديرية فقط).")
    elif admin:
        summary["notes"].append("تم رصد عنوان admin/المُصدر من بيانات الجيتون (لا يثبت نشاط بيع/سحب).")

    # Best-effort: recent admin/issuer wallet activity (public, non-conclusive)
    if admin:
        try:
            ev_resp = requests.get(
                f"https://tonapi.io/v2/accounts/{admin}/events",
                params={"limit": 5},
                headers=headers,
                timeout=10,
            )
            ev_data = ev_resp.json() if ev_resp.ok else {}
            events = ev_data.get("events") or []
            if events:
                actions = []
                for ev in events[:5]:
                    for a in (ev.get("actions") or [])[:2]:
                        t = a.get("type") or a.get("simple_preview", {}).get("name")
                        if t:
                            actions.append(str(t))
                if actions:
                    uniq = []
                    for a in actions:
                        if a not in uniq:
                            uniq.append(a)
                    summary["notes"].append("حركة حديثة لمحفظة admin/المُصدر (تقديري): " + ", ".join(uniq[:4]))
                else:
                    summary["notes"].append("رُصدت أحداث حديثة لمحفظة admin/المُصدر (تفاصيل غير مصنفة).")
        except Exception:
            # Keep silent on best-effort enrichment failures
            pass

    if not summary["notes"]:
        summary["notes"].append("لم تتوفر مؤشرات تركّز كافية من المصادر العامة.")

    return summary


def format_holder_risk_summary(summary: dict) -> str:
    """Compact mobile-friendly holder/risk summary with explicit caveat."""
    if not summary:
        return "• تعذر تحليل الحاملين."
    lines = []
    hc = summary.get("holders_count")
    if hc is not None:
        lines.append(f"• عدد الحاملين: {hc}")
    t1 = summary.get("top1_pct")
    t5 = summary.get("top5_pct")
    t10 = summary.get("top10_pct")
    if t1 is not None:
        lines.append(f"• تركّز أعلى 1/5/10: {t1:.1f}% / {(t5 or 0):.1f}% / {(t10 or 0):.1f}%")
    admin = summary.get("admin_address")
    if admin:
        lines.append(f"• عنوان المُصدر/الإداري (تقديري): <code>{str(admin)[:6]}...{str(admin)[-4:]}</code>")
    notes = summary.get("notes") or []
    for n in notes[:3]:
        lines.append(f"• {n}")
    lines.append("• ⚠️ استنتاج نشاط الفريق/المُصدر تقديري من بيانات عامة وليس تأكيداً قاطعاً.")
    return "\n".join(lines)


def build_sharp_drop_analysis(state: dict, current_liquidity_usd: float, drop_from_peak_pct: float, sharp_drop_pct: float) -> dict:
    """
    Compare current liquidity with last recorded liquidity to flag possible liquidity pull.
    """
    prev_liq = _safe_float(state.get("last_liquidity_usd"), 0.0)
    prev_ts = int(_safe_float(state.get("last_liquidity_ts"), 0))
    liq_change_pct = None
    if prev_liq > 0:
        liq_change_pct = ((current_liquidity_usd - prev_liq) / prev_liq) * 100.0

    is_sharp = drop_from_peak_pct >= float(sharp_drop_pct)
    liquidity_pulled = (liq_change_pct is not None and liq_change_pct <= -20.0)
    return {
        "is_sharp_drop": is_sharp,
        "sharp_drop_pct_threshold": float(sharp_drop_pct),
        "drop_from_peak_pct": float(drop_from_peak_pct),
        "current_liquidity_usd": float(current_liquidity_usd or 0.0),
        "previous_liquidity_usd": float(prev_liq),
        "previous_liquidity_ts": prev_ts,
        "liquidity_change_pct": liq_change_pct,
        "possible_liquidity_pull": liquidity_pulled,
    }


def format_sharp_drop_analysis(analysis: dict) -> str:
    lines = []
    drop = analysis.get("drop_from_peak_pct", 0.0)
    th = analysis.get("sharp_drop_pct_threshold", 0.0)
    lines.append(f"• هبوط من القمة: {drop:.2f}% (عتبة الحاد: {th:.2f}%)")
    cur = analysis.get("current_liquidity_usd", 0.0)
    prev = analysis.get("previous_liquidity_usd", 0.0)
    ch = analysis.get("liquidity_change_pct")
    if prev > 0:
        lines.append(f"• السيولة الآن/سابقاً: ${cur:,.0f} / ${prev:,.0f} ({ch:+.2f}%)")
    else:
        lines.append(f"• السيولة الآن: ${cur:,.0f} (لا توجد سيولة سابقة مسجلة للمقارنة)")
    if analysis.get("possible_liquidity_pull"):
        lines.append("• ⚠️ احتمال سحب سيولة: انخفاض سيولة ملحوظ مقارنة بآخر قراءة.")
    elif analysis.get("is_sharp_drop"):
        lines.append("• لم يُرصد انخفاض سيولة حاد بنفس النسبة (راقب الاستمرار).")
    return "\n".join(lines)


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


def _tier_key(pct: float) -> str:
    return f"{float(pct):g}"


def _tier_last_ts(triggered_map: dict, tier_pct: float):
    key = _tier_key(tier_pct)
    if key in triggered_map:
        return triggered_map.get(key)
    for k, v in (triggered_map or {}).items():
        try:
            if float(k) == float(tier_pct):
                return v
        except Exception:
            continue
    return None


def _tier_is_cooled_down(triggered_map: dict, tier_pct: float, now: float) -> bool:
    last = _tier_last_ts(triggered_map, tier_pct)
    if not last:
        return True
    try:
        return (now - float(last)) >= TIER_COOLDOWN_PERIOD
    except Exception:
        return True


def _mark_tier(triggered_map: dict, tier_pct: float, now: float):
    triggered_map[_tier_key(tier_pct)] = now


def ensure_state(name: str) -> dict:
    """Ensure monitoring_state[name] exists with all required keys (backward compatible)."""
    st = monitoring_state.setdefault(name, {})
    st.setdefault("peak_price", 0.0)
    st.setdefault("last_alert_time", 0)
    st.setdefault("pool", None)
    st.setdefault("last_trade_type", None)       # "buy" | "sell" | None
    st.setdefault("last_trade_price", 0.0)
    st.setdefault("reference_price", 0.0)        # reference for dip/buy calculations
    st.setdefault("mode", "idle")                 # "idle" | "watch_buy" | "watch_sell"
    st.setdefault("triggered_sell_tiers", {})     # {"1.0": timestamp}
    st.setdefault("triggered_buy_dips", {})       # {"1.0": timestamp}
    st.setdefault("active_buy_dip_pct", float(POST_SELL_PULLBACK_PCT_DEFAULT))
    st.setdefault("last_sell_profit_pct", None)
    # Liquidity / pool tracking for sharp-drop analysis
    st.setdefault("last_liquidity_usd", 0.0)
    st.setdefault("last_liquidity_ts", 0)
    st.setdefault("last_pool_address", None)
    st.setdefault("last_dex_name", None)
    st.setdefault("last_sharp_drop_alert_ts", 0)
    if not isinstance(st.get("triggered_sell_tiers"), dict):
        st["triggered_sell_tiers"] = {}
    if not isinstance(st.get("triggered_buy_dips"), dict):
        st["triggered_buy_dips"] = {}
    return st


def get_tier_config(token: dict) -> dict:
    def _as_float(v, default):
        try:
            return float(v)
        except Exception:
            return float(default)

    def _as_list(v, default):
        if isinstance(v, list) and v:
            out = []
            for x in v:
                try:
                    out.append(float(x))
                except Exception:
                    pass
            return out or list(default)
        if isinstance(v, str) and v.strip():
            out = []
            for x in v.split(","):
                x = x.strip()
                if not x:
                    continue
                try:
                    out.append(float(x))
                except Exception:
                    pass
            return out or list(default)
        return list(default)

    return {
        "buy_dip_pcts": _as_list(token.get("buy_dip_pcts"), BUY_DIP_PCTS_DEFAULT),
        "sell_tier_pcts": _as_list(token.get("sell_tier_pcts"), SELL_TIER_PCTS_DEFAULT),
        "post_sell_pullback_pct": _as_float(token.get("post_sell_pullback_pct", POST_SELL_PULLBACK_PCT_DEFAULT), POST_SELL_PULLBACK_PCT_DEFAULT),
        "pullback_after_profit_pct": _as_float(token.get("pullback_after_profit_pct", PULLBACK_AFTER_PROFIT_PCT_DEFAULT), PULLBACK_AFTER_PROFIT_PCT_DEFAULT),
        "sharp_drop_pct": _as_float(token.get("sharp_drop_pct", SHARP_DROP_PCT_DEFAULT), SHARP_DROP_PCT_DEFAULT),
        "min_liquidity_usd": _as_float(token.get("min_liquidity_usd", MIN_LIQUIDITY_USD_DEFAULT), MIN_LIQUIDITY_USD_DEFAULT),
        "price_impact_ref_usd": _as_float(token.get("price_impact_ref_usd", PRICE_IMPACT_REF_USD_DEFAULT), PRICE_IMPACT_REF_USD_DEFAULT),
    }


def record_buy_trade(state: dict, token: dict, price: float, now: float, source: str = "manual") -> str:
    """Record a buy and arm tiered sell levels (caller holds lock and persists state)."""
    cfg = get_tier_config(token)
    state["last_trade_type"] = "buy"
    state["last_trade_price"] = float(price)
    state["reference_price"] = float(price)
    state["last_trade_time"] = now
    state["mode"] = "watch_sell"
    state["triggered_sell_tiers"] = {}
    state["triggered_buy_dips"] = {}
    state["last_sell_profit_pct"] = None
    if not state.get("active_buy_dip_pct"):
        state["active_buy_dip_pct"] = cfg["post_sell_pullback_pct"]
    tiers = ", ".join(f"+{_tier_key(p)}%" for p in cfg["sell_tier_pcts"])
    return (
        f"✅ تم تسجيل شراء ({source}) عند <code>{format_price(price)}</code>\n"
        f"🎯 وضع المراقبة: <b>بيع متدرج</b>\n"
        f"📈 مستويات البيع: {tiers}"
    )


def record_sell_trade(state: dict, token: dict, price: float, now: float, source: str = "manual") -> str:
    """Record a sell and arm adaptive buy-dip level (caller holds lock and persists state)."""
    cfg = get_tier_config(token)
    buy_price = float(state.get("last_trade_price") or 0.0)
    profit_pct = ((price - buy_price) / buy_price * 100) if buy_price > 0 else None
    state["last_trade_type"] = "sell"
    state["last_trade_price"] = float(price)
    state["reference_price"] = float(price)
    state["last_trade_time"] = now
    state["triggered_buy_dips"] = {}
    state["triggered_sell_tiers"] = {}
    state["last_sell_profit_pct"] = profit_pct

    adaptive = profit_pct is not None and profit_pct >= cfg["pullback_after_profit_pct"]
    if adaptive:
        state["active_buy_dip_pct"] = float(cfg["post_sell_pullback_pct"])
        next_dip = float(cfg["post_sell_pullback_pct"])
        mode_line = f"🧭 وضع المراقبة: <b>انتظار تراجع (تكيفي بعد ربح)</b> عند -{_tier_key(next_dip)}%"
    else:
        next_dip = float(state.get("active_buy_dip_pct") or cfg["post_sell_pullback_pct"])
        state["active_buy_dip_pct"] = next_dip
        mode_line = f"🧭 وضع المراقبة: <b>انتظار تراجع</b> عند -{_tier_key(next_dip)}%"

    state["mode"] = "watch_buy"

    profit_line = f"{profit_pct:+.2f}%" if profit_pct is not None else "N/A (لا يوجد سعر شراء مرجعي)"
    reason_line = " (تم تفعيل تراجع تكيفي)" if adaptive else ""
    return (
        f"✅ تم تسجيل بيع ({source}) عند <code>{format_price(price)}</code>\n"
        f"📊 الربح/التغير من آخر شراء: <b>{profit_line}</b>{reason_line}\n"
        f"{mode_line}\n"
        f"📍 المرجع الجديد: <code>{format_price(price)}</code>"
    )


def _fmt_usd(v: float) -> str:
    try:
        return f"${float(v):,.0f}"
    except Exception:
        return "N/A"


def build_levels_compact(token: dict, state: dict, price: float) -> str:
    cfg = get_tier_config(token)
    ref = _safe_float(state.get("reference_price"), 0.0)
    buy_price = _safe_float(state.get("last_trade_price"), 0.0)
    mode = state.get("mode", "idle")
    lines = []

    # Buy levels
    if mode == "watch_buy" and ref > 0:
        active_dip = float(state.get("active_buy_dip_pct") or cfg["post_sell_pullback_pct"])
        dips = sorted(set([float(x) for x in cfg["buy_dip_pcts"]] + [active_dip]))
        buy_parts = []
        for d in dips[:4]:
            lvl = ref * (1 - d / 100.0)
            mark = "*" if float(d) == float(active_dip) else ""
            buy_parts.append(f"-{_tier_key(d)}%{mark}:{format_price(lvl)}")
        lines.append("شراء: " + " | ".join(buy_parts))
    elif ref > 0:
        active_dip = float(state.get("active_buy_dip_pct") or cfg["post_sell_pullback_pct"])
        lvl = ref * (1 - active_dip / 100.0)
        lines.append(f"شراء: -{_tier_key(active_dip)}%:{format_price(lvl)} (مرجع {format_price(ref)})")
    else:
        lines.append("شراء: عيّن مرجع /setref")

    # Sell levels
    if buy_price > 0:
        sell_parts = []
        for p in sorted(float(x) for x in cfg["sell_tier_pcts"])[:6]:
            lvl = buy_price * (1 + p / 100.0)
            sell_parts.append(f"+{_tier_key(p)}%:{format_price(lvl)}")
        if len(cfg["sell_tier_pcts"]) > 6:
            sell_parts.append(f"...+{_tier_key(max(float(x) for x in cfg['sell_tier_pcts']))}%")
        lines.append("بيع: " + " | ".join(sell_parts))
    else:
        # show configured sell tiers relative hint
        sell_parts = [f"+{_tier_key(p)}%" for p in sorted(float(x) for x in cfg["sell_tier_pcts"])[:6]]
        lines.append("بيع: " + " ".join(sell_parts) + " (بعد تسجيل شراء)")

    return "\n".join(lines)


def build_market_context(token: dict, state: dict, pool_info: dict | None) -> str:
    cfg = get_tier_config(token)
    liq = _safe_float((pool_info or {}).get("liquidity_usd"), 0.0)
    dex = (pool_info or {}).get("dex_name") or "Unknown"
    impact = _safe_float((pool_info or {}).get("price_impact_pct_est"), 0.0)
    swap_url = (pool_info or {}).get("swap_url") or build_swap_url("", token.get("contract", ""), (pool_info or {}).get("pool_address"))
    weak = liq < float(cfg["min_liquidity_usd"])
    risk_bits = []
    if weak:
        risk_bits.append("سيولة ضعيفة")
    if impact >= 5:
        risk_bits.append(f"تأثير سعري عالي ~{impact:.2f}%")
    elif impact >= 2:
        risk_bits.append(f"تأثير سعري ملحوظ ~{impact:.2f}%")
    if not risk_bits:
        risk_bits.append("لا مؤشرات سيولة حرجة")
    return (
        f"🏦 السيولة: {_fmt_usd(liq)}" + (" ⚠️ضعيفة" if weak else "") + "\n"
        f"🏪 المنصة الأفضل: {dex} (تأثير تقريبي ${int(cfg['price_impact_ref_usd'])}: {impact:.2f}%)\n"
        f"🔗 Swap: {swap_url}\n"
        f"⚠️ مخاطر: {'، '.join(risk_bits)}"
    )


def evaluate_tiered_levels(token: dict, state: dict, price: float, now: float, pool_info: dict | None = None) -> bool:
    """
    Evaluate tiered/adaptive buy/sell levels.
    Returns True if state changed (caller should save_state).
    Runs inside tokens_lock.
    """
    name = token["name"]
    cfg = get_tier_config(token)
    mode = state.get("mode", "idle")
    changed = False
    market_ctx = build_market_context(token, state, pool_info)
    levels_ctx = build_levels_compact(token, state, price)

    if mode == "watch_sell":
        buy_price = float(state.get("last_trade_price") or 0.0)
        if buy_price <= 0:
            return False

        for tier_pct in sorted(float(p) for p in cfg["sell_tier_pcts"]):
            target = buy_price * (1 + tier_pct / 100.0)
            if price < target:
                continue
            # No repeat for the same tier during cooldown (per-tier).
            if not _tier_is_cooled_down(state["triggered_sell_tiers"], tier_pct, now):
                continue

            profit_pct = ((price - buy_price) / buy_price * 100.0)
            _mark_tier(state["triggered_sell_tiers"], tier_pct, now)
            changed = True

            is_adaptive_exit = profit_pct >= float(cfg["pullback_after_profit_pct"])
            if is_adaptive_exit:
                summary = record_sell_trade(state, token, price, now, source=f"شريحة بيع +{_tier_key(tier_pct)}%")
                msg = (
                    f"🎯 <b>شريحة بيع (خروج تكيفي) - {name}</b>\n"
                    f"شريحة +{_tier_key(tier_pct)}% | سعر <code>{format_price(price)}</code> | ربح <b>{profit_pct:+.2f}%</b>\n\n"
                    f"{market_ctx}\n\n"
                    f"📐 المستويات:\n{build_levels_compact(token, state, price)}\n\n"
                    f"{summary}"
                )
                send_telegram(msg)
                logger.info(f"Tiered sell+adaptive reset for {name}: +{tier_pct}% at {price}")
                return True  # mode switched to watch_buy; stop this cycle

            msg = (
                f"🎯 <b>شريحة بيع - {name}</b>\n"
                f"شريحة +{_tier_key(tier_pct)}% | سعر <code>{format_price(price)}</code> | ربح <b>{profit_pct:+.2f}%</b>\n"
                f"مرجع الشراء: <code>{format_price(buy_price)}</code>\n\n"
                f"{market_ctx}\n\n"
                f"📐 المستويات:\n{levels_ctx}\n\n"
                f"ℹ️ لا تكيّف قبل +{_tier_key(cfg['pullback_after_profit_pct'])}%. الشرائح الأعلى ما زالت فعالة (بدون تكرار أثناء التهدئة)."
            )
            send_telegram(msg)
            logger.info(f"Tiered sell alert for {name}: +{tier_pct}% at {price}")

        return changed

    if mode == "watch_buy":
        reference = float(state.get("reference_price") or 0.0)
        if reference <= 0:
            return False

        dips = []
        for p in cfg["buy_dip_pcts"]:
            try:
                dips.append(float(p))
            except Exception:
                pass
        try:
            dips.append(float(state.get("active_buy_dip_pct") or cfg["post_sell_pullback_pct"]))
        except Exception:
            pass

        uniq = []
        seen = set()
        for d in dips:
            k = _tier_key(d)
            if k in seen:
                continue
            seen.add(k)
            uniq.append(d)

        candidates = []
        for dip_pct in uniq:
            target = reference * (1 - dip_pct / 100.0)
            if price <= target and _tier_is_cooled_down(state["triggered_buy_dips"], dip_pct, now):
                candidates.append(dip_pct)

        if not candidates:
            return False

        dip_pct = max(candidates)  # deepest reached level
        target = reference * (1 - dip_pct / 100.0)
        _mark_tier(state["triggered_buy_dips"], dip_pct, now)
        changed = True
        summary = record_buy_trade(state, token, price, now, source=f"تراجع -{_tier_key(dip_pct)}%")
        msg = (
            f"🟢 <b>تنبيه شراء (تراجع) - {name}</b>\n"
            f"مستوى -{_tier_key(dip_pct)}% | سعر <code>{format_price(price)}</code> | هدف <code>{format_price(target)}</code>\n"
            f"مرجع: <code>{format_price(reference)}</code>\n\n"
            f"{market_ctx}\n\n"
            f"📐 المستويات:\n{build_levels_compact(token, state, price)}\n\n"
            f"{summary}"
        )
        send_telegram(msg)
        logger.info(f"Tiered buy alert for {name}: -{dip_pct}% at {price}")
        return True

    return False


def check_token(token: dict):
    """Check a single token for alert conditions."""
    name = token["name"]
    contract = token["contract"]
    target_price = token["target_sell_price"]
    trailing_drop = token["trailing_drop_pct"]
    rsi_overbought = token["rsi_overbought"]

    try:
        cfg = get_tier_config(token)
        pool_info = get_best_pool_info(
            contract,
            min_liquidity_usd=cfg.get("min_liquidity_usd", MIN_LIQUIDITY_USD_DEFAULT),
            ref_usd=cfg.get("price_impact_ref_usd", PRICE_IMPACT_REF_USD_DEFAULT),
        )
        if not pool_info:
            return
        pool_addr = pool_info.get("pool_address")
        price = _safe_float(pool_info.get("price_usd"), 0.0)
        if not pool_addr or not price:
            return

        rsi = calculate_rsi(pool_addr)

        with tokens_lock:
            if name not in monitoring_state:
                monitoring_state[name] = {"peak_price": 0.0, "last_alert_time": 0, "pool": pool_addr}

            state = ensure_state(name)
            current_peak = _safe_float(state.get("peak_price"), 0.0)

            # Update peak price if current price is higher
            if price > current_peak:
                state["peak_price"] = price
                current_peak = price
                state["pool"] = pool_addr

            # Track pool/liquidity (used for sharp-drop / liquidity-pull analysis)
            current_liquidity_usd = _safe_float(pool_info.get("liquidity_usd"), 0.0)

            drop_from_peak = ((current_peak - price) / current_peak) * 100 if current_peak > 0 else 0
            now = time.time()

            is_overbought_reversal = (
                rsi is not None and
                rsi >= rsi_overbought and
                drop_from_peak >= trailing_drop
            )
            is_target_hit = price >= target_price

            state_changed = False
            sharp_drop_pct = float(cfg.get("sharp_drop_pct", SHARP_DROP_PCT_DEFAULT))

            # Sharp drop analysis (liquidity comparison + holder/wallet summary)
            sharp_analysis = build_sharp_drop_analysis(state, current_liquidity_usd, drop_from_peak, sharp_drop_pct)
            is_sharp_drop = bool(sharp_analysis.get("is_sharp_drop"))
            sharp_cooldown_ok = (now - float(state.get("last_sharp_drop_alert_ts") or 0)) > COOLDOWN_PERIOD

            if (is_overbought_reversal or is_target_hit) and (now - state["last_alert_time"] > COOLDOWN_PERIOD):
                reason = "🔥 تشبع شراء وبداية انعكاس من القمة!" if is_overbought_reversal else "🎯 السعر وصل للهدف المحدد!"

                msg = (
                    f"🚨 <b>فرصة بيع - {name}</b>\n"
                    f"سبب: {reason}\n"
                    f"سعر: <code>{format_price(price)}</code> | قمة: <code>{format_price(current_peak)}</code> (-{drop_from_peak:.2f}%)\n"
                    f"RSI(15m): {rsi if rsi is not None else 'N/A'} | هدف: <code>{format_price(target_price)}</code> | تراجع قمة: {trailing_drop}%\n\n"
                    f"{build_market_context(token, state, pool_info)}\n\n"
                    f"📐 المستويات:\n{build_levels_compact(token, state, price)}"
                )

                if is_sharp_drop:
                    holder_summary = fetch_holder_risk_summary(contract)
                    msg += (
                        f"\n\n⚡ <b>تحليل هبوط حاد</b>\n"
                        f"{format_sharp_drop_analysis(sharp_analysis)}\n"
                        f"<b>الحاملون/المحافظ:</b>\n{format_holder_risk_summary(holder_summary)}"
                    )
                    state["last_sharp_drop_alert_ts"] = now

                send_telegram(msg)
                state["last_alert_time"] = now
                state["peak_price"] = price  # Reset peak after alert
                state_changed = True
                logger.info(f"Alert sent for {name}: {reason}")

            # Independent sharp-drop risk alert (when no sell alert fired this cycle)
            elif is_sharp_drop and sharp_cooldown_ok:
                holder_summary = fetch_holder_risk_summary(contract)
                risk_msg = (
                    f"⚡ <b>هبوط حاد - {name}</b>\n"
                    f"سعر: <code>{format_price(price)}</code> | قمة: <code>{format_price(current_peak)}</code> (-{drop_from_peak:.2f}%)\n\n"
                    f"{build_market_context(token, state, pool_info)}\n\n"
                    f"<b>تحليل الهبوط/السيولة:</b>\n{format_sharp_drop_analysis(sharp_analysis)}\n\n"
                    f"<b>تركيز الحاملين/حركة المحافظ (تقديري):</b>\n{format_holder_risk_summary(holder_summary)}\n\n"
                    f"📐 المستويات:\n{build_levels_compact(token, state, price)}"
                )
                send_telegram(risk_msg)
                state["last_sharp_drop_alert_ts"] = now
                state_changed = True
                logger.info(f"Sharp-drop alert sent for {name}: drop={drop_from_peak:.2f}%")

            # Tiered / adaptive levels (additive; does not replace existing guards)
            try:
                tier_changed = evaluate_tiered_levels(token, state, price, now, pool_info=pool_info)
                state_changed = state_changed or tier_changed
            except Exception as e:
                logger.error(f"Tiered-level evaluation error for {name}: {e}")

            # Persist latest pool/liquidity snapshot for next comparison
            state["pool"] = pool_addr
            state["last_pool_address"] = pool_addr
            state["last_dex_name"] = pool_info.get("dex_name")
            if current_liquidity_usd > 0:
                state["last_liquidity_usd"] = current_liquidity_usd
                state["last_liquidity_ts"] = int(now)
            state_changed = True  # keep rolling liquidity snapshot fresh

            if state_changed:
                save_state(monitoring_state)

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
        f"<b>الأوامر الأساسية:</b>\n"
        f"/list - عرض جميع العملات والمستويات\n"
        f"/add &lt;الاسم&gt; &lt;العقد&gt; &lt;السعر_الهدف&gt; [نسبة_التراجع] - إضافة عملة\n"
        f"/remove &lt;الاسم&gt; - حذف عملة\n"
        f"/reset &lt;الاسم&gt; - إعادة ضبط أعلى قمة (تنبيه RSI/الهدف)\n"
        f"/help - عرض هذه الرسالة\n\n"
        f"<b>أوامر المستويات المتدرجة/التكيفية:</b>\n"
        f"/setref &lt;الاسم&gt; [السعر] - تعيين سعر مرجعي وبدء مراقبة تراجع الشراء\n"
        f"/buy &lt;الاسم&gt; [السعر] - تسجيل شراء وتفعيل شرائح بيع متدرجة\n"
        f"/sell &lt;الاسم&gt; [السعر] - تسجيل بيع وتفعيل تراجع تكيفي\n"
        f"/levels &lt;الاسم&gt; - عرض المستويات والحالة النشطة\n"
        f"/resetlevels &lt;الاسم&gt; - مسح حالة المستويات/آخر صفقة\n\n"
        f"<b>مثال:</b>\n"
        f"<code>/add MYTOKEN EQ... 0.001 5.0</code>\n"
        f"<code>/setref MYTOKEN 0.00100</code>"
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

        mode = state.get("mode", "idle")
        ref = float(state.get("reference_price") or 0.0)
        last_trade = state.get("last_trade_type")
        last_trade_price = float(state.get("last_trade_price") or 0.0)
        active_dip = state.get("active_buy_dip_pct", POST_SELL_PULLBACK_PCT_DEFAULT)
        cfg = get_tier_config(token)

        mode_label = {
            "idle": "خامل (لم يتم تعيين مرجع)",
            "watch_buy": "انتظار شراء (تراجع)",
            "watch_sell": "انتظار بيع (شرائح)",
        }.get(mode, mode)

        msg_lines.append(
            f"🪙 <b>{name}</b>\n"
            f"   📍 العقد: <code>{contract[:10]}...{contract[-6:]}</code>\n"
            f"   💵 السعر: <code>{format_price(price) if price else 'N/A'}</code>\n"
            f"   🏔 القمة: <code>{format_price(peak)}</code> ({drop_pct:.2f}%)\n"
            f"   📊 RSI: {rsi if rsi else 'N/A'}\n"
            f"   🎯 الهدف: <code>{format_price(target)}</code> | تراجع قمة: {drop}% | RSI≥{rsi_ob}\n"
            f"   🧭 وضع المستويات: <b>{mode_label}</b>\n"
            f"   📌 المرجع: <code>{format_price(ref) if ref else 'N/A'}</code> | آخر صفقة: {last_trade or 'لا يوجد'} @ <code>{format_price(last_trade_price) if last_trade_price else 'N/A'}</code>\n"
            f"   📉 تراجع شراء نشط: -{_tier_key(active_dip)}% | شرائح بيع: {', '.join('+' + _tier_key(p) + '%' for p in cfg['sell_tier_pcts'])}\n"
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
            st = ensure_state(name)
            st["peak_price"] = 0.0
            st["last_alert_time"] = 0
            st["pool"] = None
            # keep tier state defaults (idle) unless already configured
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
    token = _find_token(tokens, name)
    if not token:
        bot.reply_to(message, f"❌ العملة <b>{name}</b> غير موجودة في قائمة المراقبة.")
        return

    canonical_name = token["name"]
    with tokens_lock:
        st = ensure_state(canonical_name)
        st["peak_price"] = 0.0
        save_state(monitoring_state)

    bot.reply_to(message, f"✅ تم إعادة ضبط أعلى قمة لعملة <b>{canonical_name}</b>.")
    logger.info(f"Reset peak for token: {canonical_name}")


def _find_token(tokens, name: str):
    for t in tokens:
        if t["name"].lower() == name.lower():
            return t
    return None


def _resolve_trade_price(token: dict, arg_price: str = None):
    """Return (price, source_note) or (None, error_message)."""
    if arg_price is not None:
        try:
            p = float(arg_price)
            if p <= 0:
                return None, "❌ السعر يجب أن يكون أكبر من 0."
            return p, "يدوي"
        except ValueError:
            return None, "❌ السعر يجب أن يكون رقماً صحيحاً."
    pool_addr, price = get_top_pool_and_price(token["contract"])
    if not price:
        return None, "❌ تعذر جلب السعر الحالي من GeckoTerminal."
    return price, "سعر السوق الحالي"


@bot.message_handler(commands=['setref'])
def handle_setref(message: types.Message):
    if not is_authorized(message):
        return
    args = message.text.split()
    if len(args) < 2:
        bot.reply_to(message, "❌ <b>الاستخدام:</b> <code>/setref &lt;الاسم&gt; [السعر]</code>\nمثال: <code>/setref VICX 0.00075</code>")
        return

    name = args[1].upper()
    tokens = load_tokens()
    token = _find_token(tokens, name)
    if not token:
        bot.reply_to(message, f"❌ العملة <b>{name}</b> غير موجودة.")
        return
    name = token["name"]

    price, err_or_note = _resolve_trade_price(token, args[2] if len(args) > 2 else None)
    if price is None:
        bot.reply_to(message, err_or_note)
        return

    cfg = get_tier_config(token)
    with tokens_lock:
        st = ensure_state(name)
        st["reference_price"] = float(price)
        st["mode"] = "watch_buy"
        st["triggered_buy_dips"] = {}
        # keep active dip (or default)
        if not st.get("active_buy_dip_pct"):
            st["active_buy_dip_pct"] = cfg["post_sell_pullback_pct"]
        save_state(monitoring_state)

    dips = sorted(set([float(st.get("active_buy_dip_pct", cfg["post_sell_pullback_pct"]))] + [float(x) for x in cfg["buy_dip_pcts"]]))
    dip_lines = "\n".join(
        f"   • -{_tier_key(d)}% → <code>{format_price(price * (1 - d / 100.0))}</code>"
        for d in dips
    )
    bot.reply_to(
        message,
        f"✅ تم تعيين السعر المرجعي لـ <b>{name}</b>\n\n"
        f"📍 المرجع ({err_or_note}): <code>{format_price(price)}</code>\n"
        f"🧭 الوضع: <b>انتظار شراء عند تراجع</b>\n"
        f"📉 مستويات الشراء المراقبة:\n{dip_lines}\n\n"
        f"عند الوصول لأي مستوى (وحسب التهدئة) سيتم تسجيل شراء وتنشيط شرائح البيع."
    )


@bot.message_handler(commands=['buy'])
def handle_buy(message: types.Message):
    if not is_authorized(message):
        return
    args = message.text.split()
    if len(args) < 2:
        bot.reply_to(message, "❌ <b>الاستخدام:</b> <code>/buy &lt;الاسم&gt; [السعر]</code>\nمثال: <code>/buy VICX 0.00070</code>")
        return

    name = args[1].upper()
    tokens = load_tokens()
    token = _find_token(tokens, name)
    if not token:
        bot.reply_to(message, f"❌ العملة <b>{name}</b> غير موجودة.")
        return
    name = token["name"]

    price, err_or_note = _resolve_trade_price(token, args[2] if len(args) > 2 else None)
    if price is None:
        bot.reply_to(message, err_or_note)
        return

    with tokens_lock:
        st = ensure_state(name)
        summary = record_buy_trade(st, token, price, time.time(), source=f"يدوي/{err_or_note}")
        save_state(monitoring_state)

    cfg = get_tier_config(token)
    tier_lines = "\n".join(
        f"   • +{_tier_key(p)}% → <code>{format_price(price * (1 + p / 100.0))}</code>"
        for p in sorted(float(x) for x in cfg["sell_tier_pcts"])
    )
    bot.reply_to(
        message,
        f"🟢 <b>تسجيل شراء - {name}</b>\n\n{summary}\n\n"
        f"📈 شرائح البيع المتدرجة:\n{tier_lines}\n\n"
        f"لن يتم تكرار نفس الشريحة خلال فترة التهدئة ({TIER_COOLDOWN_PERIOD // 60} دقيقة)."
    )


@bot.message_handler(commands=['sell'])
def handle_sell(message: types.Message):
    if not is_authorized(message):
        return
    args = message.text.split()
    if len(args) < 2:
        bot.reply_to(message, "❌ <b>الاستخدام:</b> <code>/sell &lt;الاسم&gt; [السعر]</code>\nمثال: <code>/sell VICX 0.00080</code>")
        return

    name = args[1].upper()
    tokens = load_tokens()
    token = _find_token(tokens, name)
    if not token:
        bot.reply_to(message, f"❌ العملة <b>{name}</b> غير موجودة.")
        return
    name = token["name"]

    price, err_or_note = _resolve_trade_price(token, args[2] if len(args) > 2 else None)
    if price is None:
        bot.reply_to(message, err_or_note)
        return

    with tokens_lock:
        st = ensure_state(name)
        summary = record_sell_trade(st, token, price, time.time(), source=f"يدوي/{err_or_note}")
        save_state(monitoring_state)

    next_dip = float(st.get("active_buy_dip_pct", get_tier_config(token)["post_sell_pullback_pct"]))
    ref = float(st.get("reference_price") or price)
    bot.reply_to(
        message,
        f"🔴 <b>تسجيل بيع - {name}</b>\n\n{summary}\n\n"
        f"📉 مستوى الشراء التالي (تراجع): -{_tier_key(next_dip)}% → <code>{format_price(ref * (1 - next_dip / 100.0))}</code>"
    )


@bot.message_handler(commands=['levels'])
def handle_levels(message: types.Message):
    if not is_authorized(message):
        return
    args = message.text.split()
    if len(args) < 2:
        bot.reply_to(message, "❌ <b>الاستخدام:</b> <code>/levels &lt;الاسم&gt;</code>")
        return

    name = args[1].upper()
    tokens = load_tokens()
    token = _find_token(tokens, name)
    if not token:
        bot.reply_to(message, f"❌ العملة <b>{name}</b> غير موجودة.")
        return
    name = token["name"]

    cfg = get_tier_config(token)
    pool_info = get_best_pool_info(
        token["contract"],
        min_liquidity_usd=cfg.get("min_liquidity_usd", MIN_LIQUIDITY_USD_DEFAULT),
        ref_usd=cfg.get("price_impact_ref_usd", PRICE_IMPACT_REF_USD_DEFAULT),
    )
    price = _safe_float((pool_info or {}).get("price_usd"), 0.0)
    with tokens_lock:
        st = ensure_state(name)
        st_snapshot = json.loads(json.dumps(st))

    mode = st_snapshot.get("mode", "idle")
    ref = float(st_snapshot.get("reference_price") or 0.0)
    last_trade_type = st_snapshot.get("last_trade_type")
    last_trade_price = float(st_snapshot.get("last_trade_price") or 0.0)
    active_dip = float(st_snapshot.get("active_buy_dip_pct") or cfg["post_sell_pullback_pct"])
    sell_tiers = sorted(float(x) for x in cfg["sell_tier_pcts"])
    buy_dips = sorted(set([float(x) for x in cfg["buy_dip_pcts"]] + [active_dip]))

    mode_label = {
        "idle": "خامل",
        "watch_buy": "انتظار شراء (تراجع)",
        "watch_sell": "انتظار بيع (شرائح)",
    }.get(mode, mode)

    lines = [
        f"📐 <b>مستويات {name}</b>\n",
        f"🧭 الوضع: <b>{mode_label}</b>",
        f"💵 السعر الحالي: <code>{format_price(price) if price else 'N/A'}</code>",
        f"📍 المرجع: <code>{format_price(ref) if ref else 'N/A'}</code>",
        f"🧾 آخر صفقة: {last_trade_type or 'لا يوجد'} @ <code>{format_price(last_trade_price) if last_trade_price else 'N/A'}</code>",
        f"📉 تراجع الشراء النشط: -{_tier_key(active_dip)}%",
        f"⚙️ تكيف بعد ربح: +{_tier_key(cfg['pullback_after_profit_pct'])}% → يفعّل -{_tier_key(cfg['post_sell_pullback_pct'])}%",
        f"⚡ عتبة الهبوط الحاد: { _tier_key(cfg.get('sharp_drop_pct', SHARP_DROP_PCT_DEFAULT)) }%",
        "",
        "<b>مستويات الشراء (تراجع):</b>",
    ]

    if ref > 0:
        for d in buy_dips:
            lvl = ref * (1 - d / 100.0)
            marker = " (نشط)" if float(d) == float(active_dip) else ""
            hit = " ✅" if price and price <= lvl else ""
            lines.append(f"   • -{_tier_key(d)}%{marker} → <code>{format_price(lvl)}</code>{hit}")
    else:
        lines.append("   • (عيّن مرجعاً أولاً عبر /setref)")

    lines.append("")
    lines.append("<b>شرائح البيع (فوق سعر الشراء):</b>")
    if last_trade_price > 0:
        triggered = st_snapshot.get("triggered_sell_tiers", {}) or {}
        for p in sell_tiers:
            lvl = last_trade_price * (1 + p / 100.0)
            last_ts = _tier_last_ts(triggered, p)
            cooled = _tier_is_cooled_down(triggered, p, time.time())
            status = "جاهز"
            if last_ts and not cooled:
                status = "مفعّل/تهدئة"
            elif last_ts and cooled:
                status = "تمت سابقاً (يمكن إعادة التفعيل بعد تحقق السعر)"
            hit = " ✅" if price and price >= lvl else ""
            lines.append(f"   • +{_tier_key(p)}% → <code>{format_price(lvl)}</code> [{status}]{hit}")
    else:
        for p in sell_tiers:
            lines.append(f"   • +{_tier_key(p)}% (سجّل شراء أولاً عبر /buy)")

    if pool_info:
        lines.append("")
        lines.append("<b>أفضل منصة/مجمع (مقارنة):</b>")
        lines.append(f"   • المنصة: {pool_info.get('dex_name')} | سيولة: {_fmt_usd(_safe_float(pool_info.get('liquidity_usd'), 0.0))}")
        lines.append(f"   • تأثير تقريبي (${int(cfg.get('price_impact_ref_usd', PRICE_IMPACT_REF_USD_DEFAULT))}): {_safe_float(pool_info.get('price_impact_pct_est'), 0.0):.2f}%")
        lines.append(f"   • Swap: {pool_info.get('swap_url')}")
        top_pools = pool_info.get("top_pools") or []
        for p in top_pools[:3]:
            lines.append(
                f"   - {p.get('dex_name')}: سيولة {_fmt_usd(p.get('liquidity_usd', 0.0))} | سعر {format_price(_safe_float(p.get('price_usd'), 0.0))} | تأثير {p.get('price_impact_pct_est', 0.0):.2f}%"
            )

    lines.append("")
    lines.append(f"🧊 تهدئة الشرائح: {TIER_COOLDOWN_PERIOD // 60} دقيقة (لكل شريحة مستقلة)")

    bot.reply_to(message, "\n".join(lines))


@bot.message_handler(commands=['resetlevels'])
def handle_resetlevels(message: types.Message):
    if not is_authorized(message):
        return
    args = message.text.split()
    if len(args) < 2:
        bot.reply_to(message, "❌ <b>الاستخدام:</b> <code>/resetlevels &lt;الاسم&gt;</code>")
        return

    name = args[1].upper()
    tokens = load_tokens()
    token = _find_token(tokens, name)
    if not token:
        bot.reply_to(message, f"❌ العملة <b>{name}</b> غير موجودة.")
        return
    name = token["name"]

    cfg = get_tier_config(token)
    with tokens_lock:
        st = ensure_state(name)
        st["last_trade_type"] = None
        st["last_trade_price"] = 0.0
        st["reference_price"] = 0.0
        st["mode"] = "idle"
        st["triggered_sell_tiers"] = {}
        st["triggered_buy_dips"] = {}
        st["active_buy_dip_pct"] = float(cfg["post_sell_pullback_pct"])
        st["last_sell_profit_pct"] = None
        save_state(monitoring_state)

    bot.reply_to(message, f"✅ تم مسح حالة المستويات/آخر صفقة لـ <b>{name}</b>. (لم يتم تغيير قمة تنبيه RSI/الهدف)")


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