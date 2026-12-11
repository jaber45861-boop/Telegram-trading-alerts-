"""Offline end-to-end test of the Add-Token flow in bot.py.

Covers: button ➕ إضافة عملة → contract message → name → price → side,
plus every failure path (bad format, API 404/500/network error, lost state,
unauthorized chat, handler crash) — all with real telebot dispatch
(process_new_updates), no network, no real Telegram.

Run: python tests/test_addflow.py
"""
import logging
import os
import sys
import tempfile
import time

TMP = tempfile.mkdtemp(prefix="addflow_")
os.environ["BOT_TOKEN"] = "123456789:TESTTOKEN"
os.environ["CHAT_ID"] = "777"
os.environ["STORAGE_FILE"] = os.path.join(TMP, "tokens.json")
os.environ["STATE_FILE"] = os.path.join(TMP, "state.json")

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


# --- log capture (bot.py logger) --------------------------------------------
log_records = []


class _Cap(logging.Handler):
    def emit(self, record):
        log_records.append(record)


cap = _Cap()
bot_module.logger.addHandler(cap)
bot_module.logger.setLevel(logging.DEBUG)


def has_log(level, fragment):
    return any(r.levelno == level and fragment in r.getMessage() for r in log_records)


# --- reply capture + sync dispatch ------------------------------------------
replies = []


def capture_reply(message, text, reply_markup=None, **kw):
    replies.append({"chat": message.chat.id, "text": text})
    return True


bot_module.bot.reply_to = capture_reply
bot_module.bot.threaded = False  # run handlers synchronously (like webhook mode)

_seq = [5000]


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


# --- API mock ----------------------------------------------------------------
class Resp:
    def __init__(self, status, data=None):
        self.status_code = status
        self._data = data

    def json(self):
        return self._data or {}


API = {"mode": "ok", "symbol": "VICX"}


def fake_get(url, *a, **k):
    if "/tokens/" in url and "geckoterminal" in url:
        if API["mode"] == "ok":
            return Resp(200, {"data": {"attributes": {"symbol": API["symbol"]}}})
        if API["mode"] == "404":
            return Resp(404, {})
        if API["mode"] == "500":
            return Resp(500, {})
        if API["mode"] == "raise":
            raise ConnectionError("network down")
    if "/pools" in url:
        return Resp(404, {})
    if "tonapi" in url:
        return Resp(404, {})
    raise AssertionError("unexpected GET: " + url)


bot_module.requests.get = fake_get

CHAT = 777
CONTRACT = "EQDjplkzqXteTgrRYt7XtvXxoT-csLxhKtCbsGZmDAtmD4Ya"
BTN = "➕ إضافة عملة"
SIDE_BUY = "🟢 شراء"


def clear_state():
    dict.clear(bot_module.user_states)
    try:
        os.remove(bot_module._USER_STATES_FILE)
    except FileNotFoundError:
        pass


def state_for(chat=CHAT):
    return bot_module.user_states.get(str(chat)) or {}


def replies_since(mark):
    return [r["text"] for r in replies[mark:]]


# =============================================================================
print("== 1) full happy path: button → contract → name → price → side ==")
clear_state()
bot_module.save_tokens(list(bot_module.load_tokens()))  # materialize file
mark = len(replies)

dispatch(CHAT, "/start")
r = replies_since(mark)
check("/start replied with help", any("TON Trading Alerts Bot" in t for t in r), r)
check("/start reset state to step 0", state_for().get("step") == 0, state_for())

mark = len(replies)
dispatch(CHAT, BTN)
r = replies_since(mark)
check("button → contract prompt", any("عقد التوكن" in t for t in r), r)
check("state = add_contract", state_for().get("step") == "add_contract", state_for())
check("state key is str", all(isinstance(k, str) for k in bot_module.user_states),
      list(bot_module.user_states))
check("state persisted to disk", os.path.exists(bot_module._USER_STATES_FILE))

mark = len(replies)
dispatch(CHAT, CONTRACT)
r = replies_since(mark)
check("contract → name prompt (suggests VICX)",
      any("اسم العملة" in t and "VICX" in t for t in r), r)
check("state advanced to add_name", state_for().get("step") == "add_name", state_for())
check("contract stored in data", state_for().get("data", {}).get("contract") == CONTRACT,
      state_for())
check("INFO log: contract handler entered",
      has_log(logging.INFO, "Contract handler entered"), "")
check("INFO log: state set on button",
      has_log(logging.INFO, "state set (chat="), "")

mark = len(replies)
dispatch(CHAT, "ADDFLOWTEST")
r = replies_since(mark)
check("name → price prompt", any("السعر الهدف" in t for t in r), r)
check("state = add_price", state_for().get("step") == "add_price", state_for())

mark = len(replies)
dispatch(CHAT, "0.0042")
r = replies_since(mark)
check("price → side keyboard", any("نوع العملية" in t for t in r), r)
check("state = add_side", state_for().get("step") == "add_side", state_for())

mark = len(replies)
dispatch(CHAT, SIDE_BUY)
r = replies_since(mark)
check("side → success message", any("تمت إضافة" in t for t in r), r)
check("state cleared after save", str(CHAT) not in bot_module.user_states,
      list(bot_module.user_states))
tokens = bot_module.load_tokens()
check("token saved with contract",
      any(t.get("contract") == CONTRACT and t.get("name") == "ADDFLOWTEST" for t in tokens),
      [t.get("name") for t in tokens])

# =============================================================================
print("== 2) invalid contract format → clear error, state kept, then recovery ==")
clear_state()
mark = len(replies)
dispatch(CHAT, BTN)
check("button set add_contract", state_for().get("step") == "add_contract", state_for())

mark = len(replies)
dispatch(CHAT, "hello world")
r = replies_since(mark)
check("bad format → explicit error", any("غير صالح" in t for t in r), r)
check("bad format → state NOT advanced", state_for().get("step") == "add_contract",
      state_for())
check("WARN log: contract rejected", has_log(logging.WARNING, "Contract rejected"), "")

mark = len(replies)
dispatch(CHAT, CONTRACT)
r = replies_since(mark)
check("recovery: valid contract accepted after error",
      any("اسم العملة" in t for t in r), r)
check("recovery: state = add_name", state_for().get("step") == "add_name", state_for())

# =============================================================================
print("== 3) API failures → clear Arabic error, state stays add_contract ==")
for mode, expect in (("404", "غير موجود"), ("500", "500"), ("raise", "تعذر جلب بيانات العقد")):
    clear_state()
    API["mode"] = mode
    dispatch(CHAT, BTN)
    mark = len(replies)
    dispatch(CHAT, CONTRACT)
    r = replies_since(mark)
    check(f"API {mode} → user error message", any(expect in t for t in r), r)
    check(f"API {mode} → state stays add_contract",
          state_for().get("step") == "add_contract", state_for())
    check(f"API {mode} → ERROR logged", has_log(logging.ERROR, "Contract API"), "")
API["mode"] = "ok"

# =============================================================================
print("== 4) lost state → still replies (never silence) ==")
clear_state()
mark = len(replies)
dispatch(CHAT, CONTRACT)
r = replies_since(mark)
check("no state → generic guidance reply",
      any("الأزرار" in t or "/help" in t for t in r), r)

# =============================================================================
print("== 5) unauthorized chat → no reply BUT warning logged ==")
clear_state()
mark = len(replies)
dispatch(999, CONTRACT)
r = replies_since(mark)
check("unauthorized gets no reply", r == [], r)
check("WARN log names the chat", has_log(logging.WARNING, "not the authorized CHAT_ID"), "")

# =============================================================================
print("== 6) state survives a restart (persisted to disk) ==")
clear_state()
dispatch(CHAT, BTN)
check("pre-restart state add_contract", state_for().get("step") == "add_contract",
      state_for())
# simulate Space restart: fresh dict rebuilt only from the disk file
fresh = bot_module._UserStates()
for k, v in bot_module._load_user_states().items():
    dict.__setitem__(fresh, k, v)
old_states = bot_module.user_states
bot_module.user_states = fresh
try:
    mark = len(replies)
    dispatch(CHAT, CONTRACT)
    r = replies_since(mark)
    check("post-restart contract still routed to add_name",
          any("اسم العملة" in t for t in r), r)
    check("post-restart state = add_name", state_for().get("step") == "add_name",
          state_for())
finally:
    bot_module.user_states = old_states

# =============================================================================
print("== 7) handler crash → visible error reply + logged traceback ==")
clear_state()
dispatch(CHAT, BTN)
real_fetch = bot_module._fetch_token_preview


def exploding_fetch(contract):
    raise RuntimeError("simulated-crash")


bot_module._fetch_token_preview = exploding_fetch
try:
    mark = len(replies)
    dispatch(CHAT, CONTRACT)
    r = replies_since(mark)
    check("crash → user gets Arabic error reply",
          any("⚠️" in t and "خطأ داخلي" in t for t in r), r)
    check("crash → ERROR log with handler name",
          has_log(logging.ERROR, "Handler handle_free_text crashed"), "")
    check("crash → exception recorded (traceback available)",
          any(r_.exc_info for r_ in log_records if r_.levelno == logging.ERROR), "")
finally:
    bot_module._fetch_token_preview = real_fetch

# =============================================================================
print("== 8) format validator unit checks ==")
check("EQ 48-char valid", bot_module._is_valid_ton_address(CONTRACT))
check("raw 0x hex valid",
      bot_module._is_valid_ton_address("0x" + "ab" * 32))
check("raw hex without 0x valid",
      bot_module._is_valid_ton_address("ab" * 32))
check("random text invalid", not bot_module._is_valid_ton_address("hello"))
check("empty invalid", not bot_module._is_valid_ton_address(""))
check("short EQ invalid", not bot_module._is_valid_ton_address("EQshort"))
check("too long invalid", not bot_module._is_valid_ton_address("A" * 49))
# TEP-64 checksum (strengthened validator): corrupt48-char EQ must be rejected
check("corrupt EQ (bad checksum) rejected",
      not bot_module._is_valid_ton_address(
          "EQATcUc96sSGSCmsadSvUKdGwM1BMKS-HKCWGpK60xZGg1Bp"))
check("real VICX EQ accepted",
      bot_module._is_valid_ton_address(
          "EQDVeLPpX51gUp-42otm3l0cqUkBsNHEt5Cbuy53CA3pkH76"))

print()
if failures:
    print(f"FAILED: {len(failures)} -> {failures}")
    sys.exit(1)
print("ADD-FLOW TESTS PASSED ✅")
