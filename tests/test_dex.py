"""Offline tests for the round-6 DEX layer (STON.fi + DeDust only).

Covers: BUY=min / SELL=max adoption, zero/absurd/dead-pool rejection,
two-platform comparison, auto pair-swap links (both platforms, both
directions), aggregated USD liquidity, holders_count, the liquidity-pull
(rug) warning with configurable threshold + persistence, the optional
webhook (configured → sent with auth header, absent → silent no-op) and
the compact liquidity/holders indicator.

Run: python tests/test_dex.py   (no network; mocks all HTTP)
"""
import logging
import os
import sys
import tempfile
import time

TMP = tempfile.mkdtemp(prefix="dex_")
os.environ["BOT_TOKEN"] = "123456789:TESTTOKEN"
os.environ["CHAT_ID"] = "777"
os.environ["STORAGE_FILE"] = os.path.join(TMP, "tokens.json")
os.environ["STATE_FILE"] = os.path.join(TMP, "state.json")
os.environ.pop("TONAPI_API_KEY", None)
os.environ.pop("ALERT_SITE_WEBHOOK_URL", None)
os.environ.pop("ALERT_SITE_WEBHOOK_TOKEN", None)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot as bot_module  # noqa: E402
from telebot import types  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        failures.append(name)
        print(f"  FAIL {name} {detail}")


# --- log capture -------------------------------------------------------------
log_records = []


class _Cap(logging.Handler):
    def emit(self, record):
        log_records.append(record)


cap = _Cap()
bot_module.logger.addHandler(cap)
bot_module.logger.setLevel(logging.DEBUG)


def has_log(level, fragment):
    return any(r.levelno == level and fragment in r.getMessage() for r in log_records)


# --- network mock ------------------------------------------------------------
class Resp:
    def __init__(self, status, data=None):
        self.status_code = status
        self._data = data

    def json(self):
        return self._data or {}

    @property
    def text(self):
        # used by _dex_get_json for the short non-200 body excerpt
        return str(self._data) if self._data is not None else ""


GECKO = {}
TONAPI = {}
STON = {}
DEDUST = {}
GETS = []


def fake_get(url, *a, **k):
    GETS.append(url)
    if "api.ston.fi" in url and "/v1/assets/" in url:
        status, payload = STON.get("asset", (404, {}))
        return Resp(status, payload)
    if "api.ston.fi" in url and "/v1/pools" in url:
        status, payload = STON.get("pools", (404, {}))
        return Resp(status, payload)
    if "api.dedust.io" in url and "/v2/pools" in url:
        status, payload = DEDUST.get("pools", (404, {}))
        return Resp(status, payload)
    if "geckoterminal" in url and "/pools" in url:
        status, payload = GECKO.get("pools", (404, {}))
        return Resp(status, payload)
    if "geckoterminal" in url and "/tokens/" in url:
        status, payload = GECKO.get("token", (404, {}))
        return Resp(status, payload)
    if "tonapi" in url and "/rates/chart" in url:
        status, payload = TONAPI.get("chart", (404, {}))
        return Resp(status, payload)
    if "tonapi" in url and "/rates" in url:
        status, payload = TONAPI.get("rates", (404, {}))
        return Resp(status, payload)
    if "tonapi" in url and "/jettons/" in url:
        status, payload = TONAPI.get("jetton", (404, {}))
        return Resp(status, payload)
    raise AssertionError("unexpected GET: " + url)


bot_module.requests.get = fake_get


def reset(gecko=None, tonapi=None, ston=None, dedust=None):
    GECKO.clear(); GECKO.update(gecko or {})
    TONAPI.clear(); TONAPI.update(tonapi or {})
    STON.clear(); STON.update(ston or {})
    DEDUST.clear(); DEDUST.update(dedust or {})
    GETS.clear()
    bot_module._STON_POOLS_CACHE.update(ts=0.0, data=None)
    bot_module._DEDUST_POOLS_CACHE.update(ts=0.0, data=None)
    bot_module._TON_USD_CACHE.update(ts=0.0, price=None)
    bot_module._JETTON_INFO_CACHE.clear()


TOK = "EQDVeLPpX51gUp-42otm3l0cqUkBsNHEt5Cbuy53CA3pkH76"
USDT = bot_module.USDT_TON_CONTRACT


def ston_asset(price, tags=None):
    return (200, {"asset": {"contract_address": TOK, "symbol": "VICX",
                            "decimals": 9, "dex_price_usd": price,
                            "tags": tags or []}})


def ston_pools(tvl="200000", contain=True, counter="TON"):
    pool = {"address": "SP1", "token0_address": TOK,
            "token1_address": counter, "lp_total_supply_usd": tvl,
            "deprecated": False}
    if not contain:
        pool = dict(pool, token0_address="EQOTHER", token1_address="TON")
    return (200, {"pool_list": [pool]})


def dedust_pool(price_usd, counter="usdt"):
    """Build a DeDust pool whose implied price == price_usd (1000-token side)."""
    token_amount = "1000000000000"          # 1000 tokens @ 9 decimals
    if counter == "usdt":
        c_asset = {"type": "jetton", "address": USDT,
                   "metadata": {"symbol": "USDt", "decimals": 6}}
        c_amount = str(int(price_usd * 1000 * 10 ** 6))   # USDT 6 dec
    else:  # native TON @ 9 decimals — caller must also mock tonapi rates
        c_asset = {"type": "native", "metadata": {"symbol": "TON", "decimals": 9}}
        c_amount = str(int(price_usd * 1000 * 10 ** 9 / 3.4))  # TON=$3.4
    return (200, [{
        "address": "DP1",
        "assets": [
            {"type": "jetton", "address": TOK,
             "metadata": {"symbol": "VICX", "decimals": 9}},
            c_asset,
        ],
        "reserves": [token_amount, c_amount],
        "lastPrice": str(price_usd),
    }])


TON_RATES = (200, {"rates": {"TON": {"prices": {"USD": 3.4}}}})
HOLDERS = (200, {"holders_count": 1234})


# =============================================================================
print("== 1) swap URL builders: pair auto-open, both platforms, both sides ==")
url = bot_module._build_swap_url("STON.fi", TOK, "TON", "SELL")
check("STON sell: ft=token tt=counter", url == f"https://app.ston.fi/swap?ft={TOK}&tt=TON", url)
url = bot_module._build_swap_url("STON.fi", TOK, "TON", "BUY")
check("STON buy: ft=counter tt=token", url == f"https://app.ston.fi/swap?ft=TON&tt={TOK}", url)
url = bot_module._build_swap_url("DeDust", TOK, USDT, "SELL")
check("DeDust sell: /token/counter", url == f"https://dedust.io/swap/{TOK}/{USDT}", url)
url = bot_module._build_swap_url("DeDust", TOK, "TON", "BUY")
check("DeDust buy: /counter/token", url == f"https://dedust.io/swap/TON/{TOK}", url)
check("never a bare homepage", "https://dedust.io/swap" != url
      and "https://app.ston.fi/swap" != url, url)

# =============================================================================
print("== 2) BUY → lowest price, SELL → highest, comparison + liquidity sum ==")
reset(ston={"asset": ston_asset("0.004"), "pools": ston_pools("200000")},
      dedust={"pools": dedust_pool(0.0042)},
      tonapi={"jetton": HOLDERS})
m_buy = bot_module.fetch_dex_market(TOK, "BUY")
check("BUY adopts STON (lower)", m_buy["best"]["platform"] == "STON.fi"
      and abs(m_buy["best"]["price"] - 0.004) < 1e-12, m_buy["best"])
m_sell = bot_module.fetch_dex_market(TOK, "SELL")
check("SELL adopts DeDust (higher)", m_sell["best"]["platform"] == "DeDust"
      and abs(m_sell["best"]["price"] - 0.0042) < 1e-12, m_sell["best"])
check("both platforms listed", sorted(m_sell["platforms"]) == ["DeDust", "STON.fi"],
      list(m_sell["platforms"]))
check("comparison string", m_sell["comparison"] ==
      "STON.fi: $0.004 | DeDust: $0.0042", m_sell["comparison"])
check("liquidity = STON 200k + DeDust 2×4.2",
      abs((m_sell["liquidity_usd"] or 0) - (200000 + 8.4)) < 0.01, m_sell["liquidity_usd"])
check("holders from TonAPI", m_sell["holders_count"] == 1234, m_sell["holders_count"])

# =============================================================================
print("== 3) zero price rejected (only the healthy platform counts) ==")
reset(ston={"asset": ston_asset("0"), "pools": ston_pools("200000")},
      dedust={"pools": dedust_pool(0.0042)},
      tonapi={"jetton": HOLDERS})
m = bot_module.fetch_dex_market(TOK, "SELL")
check("zero-price platform excluded", "STON.fi" not in m["platforms"], m["platforms"])
check("healthy platform still adopted", m["best"]["platform"] == "DeDust"
      and abs(m["best"]["price"] - 0.0042) < 1e-12, m["best"])

# =============================================================================
print("== 4) untrusted tags + dead (no live pools) rejected ==")
reset(ston={"asset": ston_asset("0.004", tags=["asset:blacklisted"]),
            "pools": ston_pools("200000")},
      tonapi={"jetton": HOLDERS})
m = bot_module.fetch_dex_market(TOK, "BUY")
check("blacklisted STON excluded", "STON.fi" not in m["platforms"], m["platforms"])
reset(ston={"asset": ston_asset("0.004"), "pools": ston_pools("200000", contain=False)},
      tonapi={"jetton": HOLDERS})
m = bot_module.fetch_dex_market(TOK, "BUY")
check("dead pool (token not in pools) excluded",
      "STON.fi" not in m["platforms"], m["platforms"])
check("LOG: dead pool noted", has_log(logging.INFO, "no live pools"), "")

# =============================================================================
print("== 5) absurd cross-platform outlier rejected (ratio > 100×) ==")
reset(ston={"asset": ston_asset("0.004"), "pools": ston_pools("200000")},
      dedust={"pools": dedust_pool(5.0)},
      tonapi={"jetton": HOLDERS})
m = bot_module.fetch_dex_market(TOK, "SELL")
check("outlier DeDust dropped", "DeDust" not in m["valid"], m["valid"])
check("SELL falls back to STON", m["best"]["platform"] == "STON.fi"
      and abs(m["best"]["price"] - 0.004) < 1e-12, m["best"])
check("LOG: outlier warning", has_log(logging.WARNING, "outlier rejected"), "")

# =============================================================================
print("== 6) DeDust TON-counter pool priced via TonAPI TON/USD rate ==")
reset(dedust={"pools": dedust_pool(0.01156, counter="ton")},
      tonapi={"jetton": HOLDERS, "rates": TON_RATES})
m = bot_module.fetch_dex_market(TOK, "SELL")
check("TON pool priced (3.4 TON × $3.4 / 1000 tok)",
      m["best"]["platform"] == "DeDust"
      and abs(m["best"]["price"] - 0.01156) < 1e-9, m["best"])
check("counter is TON", m["best"]["counter"] == "TON", m["best"])
check("TON USD from rates", bot_module._fetch_ton_usd() == 3.4,
      bot_module._fetch_ton_usd())

# =============================================================================
print("== 7) no contract / everything down → never raises, empty market ==")
try:
    m = bot_module.fetch_dex_market("", "BUY")
    check("empty contract → reason, no raise", m["reason"] == "no contract", m)
    reset()  # all endpoints 404
    m = bot_module.fetch_dex_market(TOK, "BUY")
    check("all down → best None + reason", m["best"] is None
          and "STON.fi" in (m["reason"] or ""), m)
    check("holders None tolerated", m["holders_count"] is None, m["holders_count"])
except Exception as e:  # pragma: no cover
    check("never raises", False, e)

# =============================================================================
print("== 8) trade context: note carries platform + comparison + swap link ==")
reset(ston={"asset": ston_asset("0.004"), "pools": ston_pools("200000")},
      dedust={"pools": dedust_pool(0.0042)},
      tonapi={"jetton": HOLDERS})
ctx = bot_module._get_trade_context({"name": "VICX", "contract": TOK}, side="BUY")
check("BUY context price = 0.004", abs(ctx["price"] - 0.004) < 1e-12, ctx["price"])
check("note names platform", "STON.fi" in ctx["note"], ctx["note"])
check("note carries comparison", "DeDust: $0.0042" in ctx["note"], ctx["note"])
check("swap_url present", ctx["swap_url"].startswith("https://app.ston.fi/swap?ft="),
      ctx["swap_url"])
check("footer renders link + comparison + liquidity",
      "app.ston.fi/swap?ft=" in bot_module._market_footer(ctx["market"])
      and "مقارنة المنصات" in bot_module._market_footer(ctx["market"])
      and "إجمالي السيولة" in bot_module._market_footer(ctx["market"]),
      bot_module._market_footer(ctx["market"]))

# =============================================================================
print("== 9) /buy command end-to-end: platform + comparison + auto link ==")
replies = []


def capture_reply(message, text, reply_markup=None, **kw):
    replies.append({"chat": message.chat.id, "text": text})
    return True


bot_module.bot.reply_to = capture_reply
bot_module.bot.threaded = False
bot_module.save_tokens([{"name": "VICX", "contract": TOK,
                         "target_sell_price": 0.01, "side": "BUY"}])
dict.clear(bot_module.user_states)

_seq = [7000]


def dispatch(chat_id, text):
    _seq[0] += 1
    update = types.Update.de_json({
        "update_id": _seq[0],
        "message": {
            "message_id": _seq[0], "date": int(time.time()),
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": chat_id, "is_bot": False, "first_name": "T"},
            "text": text,
        },
    })
    bot_module.bot.process_new_updates([update])


mark = len(replies)
dispatch(777, "/buy VICX")
r = [x["text"] for x in replies[mark:]]
check("buy reply registers purchase", any("تم تسجيل الشراء" in t for t in r), r)
check("buy reply shows winning platform", any("STON.fi" in t for t in r), r)
check("buy reply shows both-platform comparison",
      any("DeDust: $0.0042" in t for t in r), r)
check("buy reply has BUY-direction auto link (ft=TON&tt=<contract>)",
      any("app.ston.fi/swap?ft=TON&amp;tt=" in t for t in r), r)
check("buy reply shows liquidity+holders",
      any("إجمالي السيولة" in t and "الحامليين" in t for t in r), r)

# =============================================================================
print("== 10) liquidity indicator in compact levels ==")
line = bot_module.build_levels_compact(
    {"name": "VICX"}, {"last_liquidity_usd": 100000, "holders_count": 500}, 1.0)
check("compact shows liquidity", "💧 $100,000" in line, line)
check("compact shows holders", "👥 500" in line, line)
line = bot_module.build_levels_compact({"name": "VICX"},
                                       {"last_liquidity_usd": 100}, 1.0)
check("low liquidity warning", "⚠️ سيولة منخفضة" in line, line)
line = bot_module.build_levels_compact({"name": "VICX"}, {}, 1.0)
check("missing liquidity marked", "غير متوفرة" in line, line)

# =============================================================================
print("== 11) rug warning: drop ≥ threshold fires, small drop stays silent ==")
sent_msgs = []
orig_send = bot_module.send_telegram
bot_module.send_telegram = lambda msg, chat_id=None: (sent_msgs.append(msg), True)[1]


def run_check(ston_tvl, state_pre):
    reset(ston={"asset": ston_asset("0.004"), "pools": ston_pools(ston_tvl)},
          tonapi={"jetton": HOLDERS})
    bot_module.monitoring_state.clear()
    bot_module.monitoring_state["VICX"] = dict(
        {"peak_price": 0.0, "last_alert_time": 0, "pool": None,
         "last_liquidity_usd": 0, "last_liquidity_ts": 0}, **state_pre)
    del sent_msgs[:]
    bot_module.check_token({"name": "VICX", "contract": TOK, "side": "SELL"})
    st = bot_module.monitoring_state.get("VICX") or {}
    return st


# 100k → 40k = -60% ≥ default 45% → alert
st = run_check("40000", {"last_liquidity_usd": 100000})
check("60% drop → rug alert sent",
      any("سحب سيولة" in m for m in sent_msgs), sent_msgs)
check("rug alert shows before/after",
      any("$100,000" in m and "$40,000" in m for m in sent_msgs), sent_msgs)
check("LOG: liquidity pull warning",
      has_log(logging.WARNING, "Liquidity pull for VICX"), "")
check("alert cooldown stored", st.get("last_liquidity_alert_ts", 0) > 0, st)
check("last reading persisted (state)", abs(st.get("last_liquidity_usd") - 40000) < 0.01, st)
tok = [t for t in bot_module.load_tokens() if t.get("contract") == TOK]
check("last reading persisted (tokens.json)",
      tok and abs((tok[0].get("last_liquidity_usd") or 0) - 40000) < 0.01, tok)
check("holders persisted (state+tokens)",
      st.get("holders_count") == 1234 and tok and tok[0].get("holders_count") == 1234,
      (st.get("holders_count"), tok))

# cooldown: same drop again → no second alert
st2 = run_check("40000", {"last_liquidity_usd": 100000,
                          "last_liquidity_alert_ts": time.time()})
check("cooldown suppresses repeat alert",
      not any("سحب سيولة" in m for m in sent_msgs), sent_msgs)

# small drop: 100k → 95k = -5% < 45% → silent, but reading updates
st3 = run_check("95000", {"last_liquidity_usd": 100000})
check("5% drop stays silent", not any("سحب سيولة" in m for m in sent_msgs), sent_msgs)
check("reading updated after small drop",
      abs(st3.get("last_liquidity_usd") - 95000) < 0.01, st3)

bot_module.send_telegram = orig_send

# =============================================================================
print("== 12) configurable threshold (LIQUIDITY_PULL_PCT=20) ==")
old_th = bot_module.LIQUIDITY_PULL_PCT
bot_module.LIQUIDITY_PULL_PCT = 20.0
bot_module.send_telegram = lambda msg, chat_id=None: (sent_msgs.append(msg), True)[1]
st = run_check("80000", {"last_liquidity_usd": 100000})   # -20% ≥ 20%
check("20% drop alerts at threshold=20",
      any("سحب سيولة" in m for m in sent_msgs), sent_msgs)
st = run_check("85000", {"last_liquidity_usd": 100000})   # -15% < 20%
check("15% stays silent at threshold=20",
      not any("سحب سيولة" in m for m in sent_msgs), sent_msgs)
bot_module.LIQUIDITY_PULL_PCT = old_th
bot_module.send_telegram = orig_send

# =============================================================================
print("== 13) webhook: unset → silent no-op; configured → JSON + auth ==")
posts = []
orig_post = bot_module.requests.post


def rec_post(url, *a, **k):
    posts.append({"url": url, "json": k.get("json"), "headers": k.get("headers") or {}})

    class R:
        status_code = 200
    return R()


bot_module.requests.post = rec_post
try:
    os.environ.pop("ALERT_SITE_WEBHOOK_URL", None)
    ok = bot_module.notify_alert_site("price_alert", {"name": "VICX"})
    time.sleep(0.2)
    check("URL unset → False, nothing sent", ok is False and not posts, (ok, posts))

    os.environ["ALERT_SITE_WEBHOOK_URL"] = "https://alerts.example.test/hook"
    os.environ["ALERT_SITE_WEBHOOK_TOKEN"] = "tok123"
    ok = bot_module.notify_alert_site("trade", {"action": "BUY", "name": "VICX",
                                                "price": 0.004,
                                                "swap_url": "https://app.ston.fi/swap?x=1"})
    deadline = time.time() + 3
    while not posts and time.time() < deadline:
        time.sleep(0.05)
    check("URL set → True + request fired", ok is True and len(posts) == 1, (ok, posts))
    if posts:
        body = posts[0]["json"] or {}
        check("payload has event/source/fields",
              body.get("event") == "trade" and body.get("source") == "ton-trading-alerts"
              and body.get("action") == "BUY" and body.get("price") == 0.004, body)
        check("Authorization header present",
              posts[0]["headers"].get("Authorization") == "Bearer tok123",
              posts[0]["headers"])
        check("target URL from env", posts[0]["url"] ==
              "https://alerts.example.test/hook", posts[0]["url"])
finally:
    bot_module.requests.post = orig_post
    os.environ.pop("ALERT_SITE_WEBHOOK_URL", None)
    os.environ.pop("ALERT_SITE_WEBHOOK_TOKEN", None)

# =============================================================================
print("== 14) webhook failures never propagate ==")
def boom(*a, **k):
    raise ConnectionError("down")


bot_module.requests.post = boom
try:
    os.environ["ALERT_SITE_WEBHOOK_URL"] = "https://alerts.example.test/hook"
    ok = bot_module.notify_alert_site("liquidity_pull", {"name": "VICX"})
    check("thread started despite post failure", ok is True, ok)
    time.sleep(0.3)  # let the daemon thread swallow the error
    check("no exception escaped", True)
finally:
    bot_module.requests.post = orig_post
    os.environ.pop("ALERT_SITE_WEBHOOK_URL", None)

# =============================================================================
print("== 15) STON /v1/assets HTTP 400 → price derived from by_market pool reserves ==")
TON_ZERO = bot_module.TON_ZERO_ADDRESS
reset(ston={"asset": (400, {"error": "asset not found"}),
            "pools": (200, {"pool_list": [
                {"address": "SP9", "token0_address": TOK, "token1_address": TON_ZERO,
                 "reserve0": "1000000000000", "reserve1": "3400000000",
                 "lp_total_supply_usd": "50000", "deprecated": False},
            ]})},
      tonapi={"jetton": (200, {"holders_count": 77, "decimals": 9}),
              "rates": TON_RATES})
m = bot_module.fetch_dex_market(TOK, "SELL")
check("asset-400 does not kill STON", m["best"]["platform"] == "STON.fi", m["best"])
check("reserve-derived price (3.4 TON × $3.4 / 1000 tok)",
      m["best"] and abs(m["best"]["price"] - 0.01156) < 1e-9, m.get("best"))
check("counter + liquidity from by_market pool",
      m["best"]["counter"] == TON_ZERO and m["liquidity_usd"] == 50000, m)
check("swap link normalizes native TON to literal TON",
      m["best"]["swap_url"] == f"https://app.ston.fi/swap?ft={TOK}&tt=TON",
      m["best"]["swap_url"])
check("LOG: asset fallback noted", has_log(logging.INFO, "falling back to pools by_market"), "")

# =============================================================================
print("== 16) both DEXes down → trusted GeckoTerminal/TonAPI fallback keeps the price ==")
reset(gecko={"token": (404, {}), "pools": (404, {})},
      tonapi={"jetton": (404, {}),
              "rates": (200, {"rates": {TOK: {"prices": {"USD": 0.0042}}}})})
ctx = bot_module._get_trade_context({"name": "VICX", "contract": TOK}, side="SELL")
check("fallback price adopted", ctx["price"] is not None
      and abs(ctx["price"] - 0.0042) < 1e-12, ctx)
check("note marks trusted fallback", "احتياطي" in (ctx["note"] or ""), ctx["note"])
check("platform = fallback", ctx["platform"] == "fallback", ctx["platform"])
check("LOG: fallback recorded",
      has_log(logging.INFO, "Trade price fallback OK for VICX"), "")

# =============================================================================
print("== 17) corrupt address (bad TEP-64 checksum) → clear error, zero API calls ==")
FISH_BAD = "EQATcUc96sSGSCmsadSvUKdGwM1BMKS-HKCWGpK60xZGg1Bp"
check("validator rejects corrupt EQ", not bot_module._is_valid_ton_address(FISH_BAD))
check("validator accepts real VICX", bot_module._is_valid_ton_address(TOK))
check("validator accepts raw hex", bot_module._is_valid_ton_address("ab" * 32))
reset()
GETS.clear()
ctx = bot_module._get_trade_context({"name": "FISH", "contract": FISH_BAD})
check("ctx error names the checksum problem", "checksum" in (ctx["note"] or ""), ctx["note"])
check("no API calls burned on corrupt address", len(GETS) == 0, GETS)
m = bot_module.fetch_dex_market(FISH_BAD, "BUY")
check("fetch_dex fast reason", m["reason"] == "invalid address checksum", m)
check("LOG: checksum warning", has_log(logging.WARNING, "Invalid TON address checksum"), "")
del GETS[:]

# =============================================================================
print("== 18) DeDust metadata:null → decimals from TonAPI (never misprice) ==")
null_pool = (200, [{
    "address": "DP9",
    "assets": [
        {"type": "jetton", "address": TOK, "metadata": None},
        {"type": "jetton", "address": USDT,
         "metadata": {"symbol": "USDt", "decimals": 6}},
    ],
    "reserves": ["1000000000000", "4200000"],   # 1000 tok @9dec, 4.2 USDT
}])
reset(dedust={"pools": null_pool},
      tonapi={"jetton": (200, {"decimals": 9, "holders_count": 44})})
m = bot_module.fetch_dex_market(TOK, "SELL")
check("priced via TonAPI decimals", m["best"]["platform"] == "DeDust"
      and abs(m["best"]["price"] - 0.0042) < 1e-12, m.get("best"))
reset(dedust={"pools": null_pool}, tonapi={"jetton": (404, {})})
m = bot_module.fetch_dex_market(TOK, "SELL")
check("unknown decimals → pool skipped (no bogus price)", m["best"] is None, m)

# =============================================================================
print("== 19) non-200 DEX responses log a short body excerpt ==")
reset(ston={"asset": (400, {"error": "invalid asset address"})})
bot_module.fetch_dex_market(TOK, "BUY")
check("body= excerpt in log", has_log(logging.INFO, "body=")
      and has_log(logging.INFO, "invalid asset address"), "")

# =============================================================================
print("== 20) native TON (EQ-zero) normalized to literal TON in both swap URLs ==")
u = bot_module._build_swap_url("STON.fi", TOK, TON_ZERO, "SELL")
check("STON sell link", u == f"https://app.ston.fi/swap?ft={TOK}&tt=TON", u)
u = bot_module._build_swap_url("DeDust", TOK, TON_ZERO, "BUY")
check("DeDust buy link", u == f"https://dedust.io/swap/TON/{TOK}", u)

print()
if failures:
    print(f"FAILED: {len(failures)} -> {failures}")
    sys.exit(1)
print("DEX TESTS PASSED ✅")
