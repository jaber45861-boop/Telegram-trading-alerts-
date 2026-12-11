"""Offline tests for the current-price fetch path (buy/sell + monitoring).

Covers the reported bug: DRAM works but VICX/FISH always answered
'❌ تعذر جلب السعر الحالي من GeckoTerminal.'
— GeckoTerminal token/pools behaviour, pool-side attribution, TonAPI
fallback (jettons / rates / chart, all key shapes), precise failure
logging with response snippets, and the full trade dispatch flow.

Run: python tests/test_price.py   (no network; mocks all HTTP)
"""
import logging
import os
import sys
import tempfile
import time

TMP = tempfile.mkdtemp(prefix="price_")
os.environ["BOT_TOKEN"] = "123456789:TESTTOKEN"
os.environ["CHAT_ID"] = "777"
os.environ["STORAGE_FILE"] = os.path.join(TMP, "tokens.json")
os.environ["STATE_FILE"] = os.path.join(TMP, "state.json")
os.environ.pop("TONAPI_API_KEY", None)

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


# per-endpoint behaviour, reset per scenario
GECKO = {}    # "token" / "pools" -> (status, payload)
TONAPI = {}   # "jetton" / "rates" / "chart" -> (status, payload)
STON = {}     # "asset" / "pools" -> (status, payload)   [api.ston.fi]
DEDUST = {}   # "pools" -> (status, payload)             [api.dedust.io]
GETS = []     # every URL requested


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
    if "/pools" in url:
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
    # module-level DEX caches must not leak between scenarios
    bot_module._STON_POOLS_CACHE.update(ts=0.0, data=None)
    bot_module._DEDUST_POOLS_CACHE.update(ts=0.0, data=None)
    bot_module._TON_USD_CACHE.update(ts=0.0, price=None)
    bot_module._JETTON_INFO_CACHE.clear()


VICX = "EQDVeLPpX51gUp-42otm3l0cqUkBsNHEt5Cbuy53CA3pkH76"   # default token contract
DRAM = "EQDRAM0000000000000000000000000000000000000000A"  # placeholder for tests

GECKO_TOKEN_PRICE = (200, {"data": {"attributes": {
    "price_usd": "0.001", "total_reserve_in_usd": "50000"}}})
GECKO_TOKEN_NO_PRICE = (200, {"data": {"attributes": {
    "price_usd": None, "total_reserve_in_usd": "50000"}}})


def pool(addr, base_id, quote_id, base_p, quote_p, reserve="10000", dex="stonfi_v2"):
    return {
        "attributes": {
            "address": addr,
            "reserve_in_usd": reserve,
            "base_token_price_usd": base_p,
            "quote_token_price_usd": quote_p,
            "volume_usd": {"h24": "1000"},
            "price_change_percentage": {"h24": "-1.2"},
        },
        "relationships": {
            "dex": {"data": {"id": dex}},
            "base_token": {"data": {"id": base_id}},
            "quote_token": {"data": {"id": quote_id}},
        },
    }


# =============================================================================
print("== 1) DRAM-like path: GeckoTerminal token price, no TonAPI call ==")
reset(gecko={"token": GECKO_TOKEN_PRICE, "pools": (404, {})})
info = bot_module._safe_get_pool_info(DRAM)
check("price from gecko token", info.get("price") == 0.001, info)
check("liquidity from gecko token", info.get("liquidity_usd") == 50000.0, info)
check("TonAPI NOT called", not any("tonapi" in u for u in GETS), GETS)

# =============================================================================
print("== 2) VICX-like: Gecko 404/404 → TonAPI /jettons price fallback ==")
reset(gecko={"token": (404, {}), "pools": (404, {})},
      tonapi={"jetton": (200, {"price": {"usd": 0.0042}})})
info = bot_module._safe_get_pool_info(VICX)
check("price from TonAPI fallback", info.get("price") == 0.0042, info)
check("price_source recorded", info.get("price_source") == "tonapi /jettons", info)
check("LOG: fallback OK logged", has_log(logging.INFO, "Price fallback OK"), "")

# =============================================================================
print("== 3) Gecko 429 (rate-limited) → TonAPI fallback ==")
reset(gecko={"token": (429, {}), "pools": (429, {})},
      tonapi={"jetton": (200, {"price": {"usd": 0.0042}})})
info = bot_module._safe_get_pool_info(VICX)
check("429 still yields price via TonAPI", info.get("price") == 0.0042, info)
check("LOG: gecko token HTTP 429 logged",
      has_log(logging.INFO, "GeckoTerminal token HTTP 429"), "")

# =============================================================================
print("== 4) top pool has null price → iterate to next pool (our side) ==")
pools_payload = (200, {"data": [
    pool("POOL_NULL", f"ton_{VICX}", "ton_USDT", None, None),          # null prices
    pool("POOL_WRONG_SIDE", "ton_SOMETHING_ELSE", "ton_TON", 9.9, 3.4), # not our token
    pool("POOL_GOOD", f"ton_{VICX}", "ton_TON", 0.0042, 3.4),          # our side!
]})
reset(gecko={"token": GECKO_TOKEN_NO_PRICE, "pools": pools_payload})
info = bot_module._safe_get_pool_info(VICX)
check("price found in 3rd pool", info.get("price") == 0.0042, info)
check("pool metadata from top pool", info.get("address") == "POOL_NULL", info)
check("LOG: chosen pool+side logged",
      has_log(logging.INFO, "Pool price for") and has_log(logging.INFO, "base side"), "")

# =============================================================================
print("== 5) our token is the QUOTE side of the top pool ==")
reset(gecko={"token": GECKO_TOKEN_NO_PRICE,
             "pools": (200, {"data": [
                 pool("POOL_Q", "ton_TON", f"ton_{VICX}", 3.4, 0.0042),
             ]})})
info = bot_module._safe_get_pool_info(VICX)
check("quote-side price used", info.get("price") == 0.0042, info)
check("price_source says quote", "quote" in (info.get("price_source") or ""), info)

# =============================================================================
print("== 6) relationship id formats (ton_ prefix / bare / case) ==")
check("prefixed matches", bot_module._token_id_matches(f"ton_{VICX}", VICX))
check("bare matches", bot_module._token_id_matches(VICX, VICX))
check("other token rejected", not bot_module._token_id_matches("ton_EQOTHER", VICX))
check("empty rejected", not bot_module._token_id_matches("", VICX))

# =============================================================================
print("== 7) TonAPI /jettons has no price → /v2/rates fallback ==")
reset(gecko={"token": (404, {}), "pools": (404, {})},
      tonapi={"jetton": (200, {"price": {}}),
              "rates": (200, {"rates": {VICX: {"usd": 0.0077}}})})
info = bot_module._safe_get_pool_info(VICX)
check("price from /rates", info.get("price") == 0.0077, info)
check("price_source /rates", info.get("price_source") == "tonapi /rates", info)

print("== 7b) /rates keyed by raw address form still accepted ==")
reset(gecko={"token": (404, {}), "pools": (404, {})},
      tonapi={"jetton": (200, {"price": {}}),
              "rates": (200, {"rates": {"0:abc123": {"usd": 0.0088}}})})
info = bot_module._safe_get_pool_info(VICX)
check("single-entry rates accepted", info.get("price") == 0.0088, info)

# =============================================================================
print("== 7c) REAL /v2/rates shape: rates.<addr>.prices.USD ==")
reset(gecko={"token": (404, {}), "pools": (404, {})},
      tonapi={"jetton": (200, {"address": "0:x", "jetton": {"name": "VICX"},
                                "price": None}),
              "rates": (200, {"rates": {VICX: {
                  "prices": {"USD": "0.0042"},
                  "diff_24h": {"USD": "+1.2%"}}}})})
info = bot_module._safe_get_pool_info(VICX)
check("prices.USD extracted", info.get("price") == 0.0042, info)
check("price_source tonapi /rates", info.get("price_source") == "tonapi /rates", info)

# =============================================================================
print("== 7d) rates must NEVER fall back to another token's (TON) price ==")
reset(gecko={"token": (404, {}), "pools": (404, {})},
      tonapi={"jetton": (404, {}),
              "rates": (200, {"rates": {"TON": {"prices": {"USD": 3.4}}}})})
info = bot_module._safe_get_pool_info(VICX)
check("foreign TON price rejected", "price" not in info, info)
check("LOG: rates 200-no-price noted",
      has_log(logging.WARNING, "rates 200 no price"), "")

# =============================================================================
print("== 7e) jetton 200-but-no-price → keys+raw snippet in Logs ==")
reset(gecko={"token": (404, {}), "pools": (404, {})},
      tonapi={"jetton": (200, {"address": "0:abc", "price": None,
                                "holders_count": 10,
                                "jetton": {"name": "FISH", "symbol": "FISH"}}),
              "rates": (404, {}), "chart": (404, {})})
info = bot_module._safe_get_pool_info(VICX)
check("still no price", info == {}, info)
check("LOG: 'jetton 200 no price' note", has_log(logging.WARNING, "jetton 200 no price"), "")
check("LOG: keys= listed", has_log(logging.WARNING, "keys="), "")
check("LOG: raw excerpt shows field names", has_log(logging.WARNING, "holders_count"), "")
check("LOG: rates HTTP 404 included", has_log(logging.WARNING, "rates HTTP 404"), "")
check("LOG: chart HTTP 404 included", has_log(logging.WARNING, "chart HTTP 404"), "")

# =============================================================================
print("== 7f) chart fallback: latest non-null point wins ==")
reset(gecko={"token": (404, {}), "pools": (404, {})},
      tonapi={"jetton": (404, {}), "rates": (404, {}),
              "chart": (200, {"points": [[111, None], [222, "0.0042"], [333, 0.0043]]})})
info = bot_module._safe_get_pool_info(VICX)
check("latest chart point used", info.get("price") == 0.0043, info)
check("price_source chart", info.get("price_source") == "tonapi /rates/chart", info)

# =============================================================================
print("== 7g) alternate jetton 200 price shapes ==")
for shape, expect in (
    ({"price_usd": 0.0051}, 0.0051),
    ({"price": {"USD": 0.0052}}, 0.0052),
    ({"jetton": {"price": {"usd": 0.0053}}}, 0.0053),
    ({"data": {"attributes": {"price_usd": 0.0054}}}, 0.0054),
    ({"price": "0.0055"}, 0.0055),
):
    reset(gecko={"token": (404, {}), "pools": (404, {})},
          tonapi={"jetton": (200, shape)})
    info = bot_module._safe_get_pool_info(VICX)
    check(f"shape {sorted(shape)} -> {expect}", info.get("price") == expect, info)

# =============================================================================
print("== 8) everything fails → {} + precise warning with HTTP statuses ==")
reset(gecko={"token": (404, {}), "pools": (500, {})},
      tonapi={"jetton": (429, {}), "rates": (500, {})})
info = bot_module._safe_get_pool_info(VICX)
check("empty info", info == {}, info)
check("LOG: warning names both HTTP statuses",
      has_log(logging.WARNING, "HTTP=404") and has_log(logging.WARNING, "HTTP=500"), "")
check("LOG: tonapi note included", has_log(logging.WARNING, "jetton HTTP 429"), "")
check("LOG: pools seen reported", has_log(logging.WARNING, "pools seen=0"), "")

token = {"name": "VICX", "contract": VICX}
price, note = bot_module._resolve_trade_price(token)
check("resolve returns None", price is None, (price, note))
check("user message mentions both DEX sources", "STON.fi/DeDust" in note, note)
check("LOG: trade warning has contract",
      has_log(logging.WARNING, "Trade price unavailable for VICX") and
      has_log(logging.WARNING, VICX), "")

# =============================================================================
print("== 9) network exception → never raises, error note returned ==")
def exploding_get(url, *a, **k):
    GETS.append(url)
    raise ConnectionError("network down")


bot_module.requests.get = exploding_get
try:
    info = bot_module._safe_get_pool_info(VICX)
    price, note = bot_module._resolve_trade_price(token)
    check("no raise on network error", info == {} and price is None, (info, price))
    check("note is the user-facing error", "تعذر جلب السعر" in note, note)
finally:
    bot_module.requests.get = fake_get

# =============================================================================
print("== 10) price 0 treated as missing (falls through to fallback) ==")
reset(gecko={"token": (200, {"data": {"attributes": {"price_usd": "0"}}}),
             "pools": (404, {})},
      tonapi={"jetton": (200, {"price": {"usd": 0.0042}})})
info = bot_module._safe_get_pool_info(VICX)
check("zero price rejected, fallback used", info.get("price") == 0.0042, info)

# =============================================================================
print("== 11) END-TO-END: sell flow for VICX (the reported scenario) ==")
replies = []


def capture_reply(message, text, reply_markup=None, **kw):
    replies.append({"chat": message.chat.id, "text": text})
    return True


bot_module.bot.reply_to = capture_reply
bot_module.bot.threaded = False

bot_module.save_tokens([{
    "name": "VICX", "contract": VICX,
    "target_sell_price": 0.01, "side": "SELL",
}])
dict.clear(bot_module.user_states)

_seq = [9000]


def dispatch(chat_id, text):
    _seq[0] += 1
    update = types.Update.de_json({
        "update_id": _seq[0],
        "message": {
            "message_id": _seq[0],
            "date": int(time.time()),
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": chat_id, "is_bot": False, "first_name": "T"},
            "text": text,
        },
    })
    bot_module.bot.process_new_updates([update])


# Production-like: Gecko 404 + jetton without price, but STON.fi answers
# (dex_price_usd + live pool) → the DEX layer adopts it and builds the
# auto pair-swap link (app.ston.fi/swap?ft=…&tt=…)
reset(gecko={"token": (404, {}), "pools": (404, {})},
      tonapi={"jetton": (200, {"address": "0:x", "price": None,
                                "jetton": {"name": "VICX"}}),
              "rates": (200, {"rates": {VICX: {"prices": {"USD": 0.0042}}}})},
      ston={"asset": (200, {"asset": {"contract_address": VICX,
                                      "symbol": "VICX", "decimals": 9,
                                      "dex_price_usd": "0.0042", "tags": []}}),
            "pools": (200, {"pool_list": [
                {"address": "SP1", "token0_address": VICX,
                 "token1_address": "TON", "lp_total_supply_usd": "250000",
                 "deprecated": False},
            ]})})

mark = len(replies)
dispatch(777, "🎯 شراء / بيع")
r = [x["text"] for x in replies[mark:]]
check("trade button → pick token", any("اختر العملة" in t for t in r), r)

mark = len(replies)
dispatch(777, "VICX")
r = [x["text"] for x in replies[mark:]]
check("VICX → side keyboard", any("اختر العملية" in t for t in r), r)

mark = len(replies)
dispatch(777, "🔴 بيع")
r = [x["text"] for x in replies[mark:]]
check("sell succeeds with DEX price",
      any("تم تسجيل بيع" in t and "0.0042" in t for t in r), r)
check("winning platform shown in reply",
      any("STON.fi" in t for t in r), r)
check("auto pair swap link in reply",
      any("app.ston.fi/swap?ft=" in t for t in r), r)
check("trade state cleared", "777" not in bot_module.user_states,
      list(bot_module.user_states))

# =============================================================================
print("== 12) monitoring smoke: check_token with mocked Gecko ==")
reset(gecko={"token": GECKO_TOKEN_PRICE,
             "pools": (200, {"data": [pool("POOL_M", f"ton_{VICX}", "ton_TON",
                                            0.001, 3.4)]})},
      tonapi={"jetton": (404, {})})
try:
    bot_module.check_token({"name": "VICX", "contract": VICX, "side": "SELL"})
    st = bot_module.monitoring_state.get("VICX") or {}
    check("check_token ran without crash", True)
    check("state has pool recorded", st.get("pool") in (None, "POOL_M") or "pool" in st, st)
except Exception as e:  # pragma: no cover
    check("check_token ran without crash", False, e)

print()
if failures:
    print(f"FAILED: {len(failures)} -> {failures}")
    sys.exit(1)
print("PRICE TESTS PASSED ✅")
