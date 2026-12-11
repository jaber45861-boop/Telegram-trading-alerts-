"""Offline tests for tonzero_verify + its isolated bot.py wiring.

Covers: disabled-by-default, config errors, clean/risk/unknown verdicts,
the "no acquittal without a trusted AML source" honesty rule, timeout /
HTTP / bad-JSON / exception-matrix isolation (never raises), multi-wallet
config, {wallet} URL substitution, bearer header without secret leakage,
and the bot-side integration: /verify handler registered, help text,
and _tonverify_tick() that can never break the monitoring loop (no-op when
disabled/missing, swallows failures, alerts only on a risk transition).

Run: python tests/test_tonzero_verify.py   (no network; mocks all HTTP)
"""
import os
import sys
import tempfile
import time

TMP = tempfile.mkdtemp(prefix="tv_")
os.environ["BOT_TOKEN"] = "123456789:TESTTOKEN"
os.environ["CHAT_ID"] = "777"
os.environ["STORAGE_FILE"] = os.path.join(TMP, "tokens.json")
os.environ["STATE_FILE"] = os.path.join(TMP, "state.json")
for _k in (
    "TON_VERIFY_ENABLED",
    "TON_VERIFY_URL",
    "TON_VERIFY_SECRET",
    "TON_VERIFY_WALLET",
    "TON_VERIFY_WALLETS",
):
    os.environ.pop(_k, None)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests  # noqa: E402
import tonzero_verify as tv  # noqa: E402
import bot as bot_module  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        failures.append(name)
        print(f"  FAIL {name} {detail}")


class FakeResp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload
        self.text = text

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeHTTP:
    """Stands in for requests.get inside tonzero_verify (monkeypatched)."""

    def __init__(self, resp=None, exc=None):
        self.resp = resp
        self.exc = exc
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(
            {"url": url, "params": params, "headers": dict(headers or {}), "timeout": timeout}
        )
        if self.exc is not None:
            raise self.exc
        return self.resp


def with_http(fake):
    """Context-manager-ish helper: swap tv.requests.get, always restore."""
    orig = tv.requests.get

    def _swap(fn):
        tv.requests.get = fn

    _swap(fake.get)
    return orig


def restore(orig):
    tv.requests.get = orig


def set_env(**kw):
    for k in (
        "TON_VERIFY_ENABLED",
        "TON_VERIFY_URL",
        "TON_VERIFY_SECRET",
        "TON_VERIFY_WALLET",
        "TON_VERIFY_WALLETS",
    ):
        os.environ.pop(k, None)
    for k, v in kw.items():
        os.environ[k] = v


WALLET = "EQDVeLPpX51gUp-42otm3l0cqUkBsNHEt5Cbuy53CA3pkH76"
WALLET2 = "EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs"

# =============================================================================
print("== 1) disabled by default: no HTTP, clear Arabic message ==")
set_env()
check("is_enabled False", tv.is_enabled() is False)
fake = FakeHTTP(resp=FakeResp(payload={}))
orig = with_http(fake)
res = tv.check()
restore(orig)
check("check().enabled False", res["enabled"] is False)
check("no results", res["results"] == [])
check("no HTTP call", len(fake.calls) == 0, fake.calls)
msg = tv.format_report(res)
check("message says غير مفعّل", "غير مفعّل" in msg, msg)
check("no absolute verdict when disabled", "بريء" not in msg and "سليم" not in msg)

# =============================================================================
print("== 2) enabled but missing URL / wallet → config error, no HTTP ==")
set_env(TON_VERIFY_ENABLED="1")
fake = FakeHTTP()
orig = with_http(fake)
res = tv.check()
restore(orig)
check("error names TON_VERIFY_URL", res["error"] is not None and "TON_VERIFY_URL" in res["error"], res["error"])
check("no HTTP without URL", len(fake.calls) == 0)
check("format shows the error", "تعذر فحص المحفظة" in tv.format_report(res))

set_env(TON_VERIFY_ENABLED="1", TON_VERIFY_URL="https://verify.example/api")
fake = FakeHTTP()
orig = with_http(fake)
res = tv.check()
restore(orig)
check("error names TON_VERIFY_WALLET", res["error"] is not None and "TON_VERIFY_WALLET" in res["error"], res["error"])
check("still no HTTP without wallet", len(fake.calls) == 0)

# =============================================================================
print("== 3) success: clean + trusted AML source → qualified clean verdict ==")
set_env(
    TON_VERIFY_ENABLED="true",
    TON_VERIFY_URL="https://verify.example/api",
    TON_VERIFY_SECRET="s3cr3t-token",
    TON_VERIFY_WALLET=WALLET,
)
fake = FakeHTTP(
    resp=FakeResp(
        payload={
            "wallet": WALLET,
            "verdict": "clean",
            "source": "tonzero-aml",
            "trusted": True,
            "risk_score": 3,
            "details": "no exposure found",
        }
    )
)
orig = with_http(fake)
res = tv.check()
restore(orig)
r = res["results"][0]
check("ok", r["ok"] is True)
check("verdict clean", r["verdict"] == "clean", r["verdict"])
check("trusted", r["trusted"] is True)
check("source kept", r["source"] == "tonzero-aml")
check("one HTTP call", len(fake.calls) == 1)
check("bearer header set", fake.calls[0]["headers"].get("Authorization") == "Bearer s3cr3t-token")
check("wallet as query param", fake.calls[0]["params"] == {"wallet": WALLET})
msg = tv.format_report(res)
check("qualified clean shown", "سليم — حسب مصدر AML موثوق" in msg, msg)
check("source shown", "tonzero-aml" in msg)
check("score shown", "درجة المخاطر: 3" in msg)
check("secret NEVER in report", "s3cr3t-token" not in msg)

# =============================================================================
print("== 4) clean but UNTRUSTED source → no acquittal wording ==")
set_env(
    TON_VERIFY_ENABLED="1",
    TON_VERIFY_URL="https://verify.example/api",
    TON_VERIFY_WALLET=WALLET,
)
fake = FakeHTTP(
    resp=FakeResp(payload={"verdict": "clean", "source": "some-random-index"})
)
orig = with_http(fake)
res = tv.check()
restore(orig)
msg = tv.format_report(res)
check("no 'بريء' anywhere", "بريء" not in msg, msg)
check("no 'آمن تمامًا'", "آمن تمامًا" not in msg, msg)
check("explicitly not an acquittal", "ليس حكم براءة" in msg, msg)
check("untrusted source still shown", "some-random-index" in msg)
check("verdict recorded clean", res["results"][0]["verdict"] == "clean")
check("but trusted flag False", res["results"][0]["trusted"] is False)

# =============================================================================
print("== 5) clean with NO source → conservative wording ==")
set_env(TON_VERIFY_ENABLED="1", TON_VERIFY_URL="https://v.example/x", TON_VERIFY_WALLET=WALLET)
fake = FakeHTTP(resp=FakeResp(payload={"verdict": "ok"}))
orig = with_http(fake)
res = tv.check()
restore(orig)
msg = tv.format_report(res)
check("says no trusted AML source", "لا يوجد مصدر AML موثوق" in msg, msg)
check("still not an acquittal", "ليس حكم براءة" in msg and "بريء" not in msg)

# =============================================================================
print("== 6) risk verdict → warning + source + score ==")
set_env(TON_VERIFY_ENABLED="1", TON_VERIFY_URL="https://v.example/x", TON_VERIFY_WALLET=WALLET)
fake = FakeHTTP(
    resp=FakeResp(
        payload={
            "verdict": "suspicious",
            "provider": "chainalysis",
            "risk_score": 77,
            "reason": "mixer exposure",
        }
    )
)
orig = with_http(fake)
res = tv.check()
restore(orig)
r = res["results"][0]
check("verdict normalized to risk", r["verdict"] == "risk", r["verdict"])
msg = tv.format_report(res)
check("risk wording", "إشارات مخاطر" in msg, msg)
check("alias provider → source", "chainalysis" in msg)
check("score 77", "77" in msg)
check("details shown", "mixer exposure" in msg)

# =============================================================================
print("== 7) timeout / HTTP 500 / bad JSON → never raises, verdict unknown ==")
set_env(TON_VERIFY_ENABLED="1", TON_VERIFY_URL="https://v.example/x", TON_VERIFY_WALLET=WALLET)

fake = FakeHTTP(exc=requests.exceptions.Timeout("slow"))
orig = with_http(fake)
r = tv.verify_wallet(WALLET)
restore(orig)
check("timeout → no raise", r["verdict"] == "unknown")
check("timeout error mentions مهلة", "مهلة" in (r["error"] or ""), r["error"])

fake = FakeHTTP(resp=FakeResp(status=500, text="oops"))
orig = with_http(fake)
r = tv.verify_wallet(WALLET)
restore(orig)
check("HTTP 500 → no raise", r["verdict"] == "unknown")
check("error names HTTP 500", "HTTP 500" in (r["error"] or ""), r["error"])
check("http_status recorded", r["http_status"] == 500)

fake = FakeHTTP(resp=FakeResp(payload=ValueError("no json"), text="<html>"))
orig = with_http(fake)
r = tv.verify_wallet(WALLET)
restore(orig)
check("bad JSON → no raise", r["verdict"] == "unknown")
check("error names JSON", "JSON" in (r["error"] or ""), r["error"])

# =============================================================================
print("== 8) exception matrix → verify_wallet/check never raise ==")
set_env(TON_VERIFY_ENABLED="1", TON_VERIFY_URL="https://v.example/x", TON_VERIFY_WALLET=WALLET)
boom = [
    ConnectionError("net"),
    ValueError("bad"),
    RuntimeError("boom"),
    TypeError("t"),
    AttributeError("a"),
    OSError("os"),
    KeyError("k"),
]
raised = []
for exc in boom:
    fake = FakeHTTP(exc=exc)
    orig = with_http(fake)
    try:
        r = tv.verify_wallet(WALLET)
        if r["verdict"] != "unknown" or not r["error"]:
            raised.append(f"bad-result:{type(exc).__name__}")
    except Exception as e:  # noqa: BLE001
        raised.append(f"raised:{type(exc).__name__}:{e}")
    restore(orig)
    try:
        res = tv.check()  # config-level path too
        if not isinstance(res, dict):
            raised.append("check-not-dict")
    except Exception as e:  # noqa: BLE001
        raised.append(f"check-raised:{type(e).__name__}")
check("matrix never raised", not raised, raised)

# =============================================================================
print("== 9) TON_VERIFY_WALLET + TON_VERIFY_WALLETS combined, unique, capped ==")
set_env(
    TON_VERIFY_ENABLED="1",
    TON_VERIFY_URL="https://v.example/x?w={wallet}",
    TON_VERIFY_WALLET=WALLET,
    TON_VERIFY_WALLETS=f"{WALLET}, {WALLET2}, {WALLET}",  # dup + spaces
)
fake = FakeHTTP(resp=FakeResp(payload={"verdict": "clean", "source": "tonzero", "trusted": True}))
orig = with_http(fake)
res = tv.check()
restore(orig)
check("two unique wallets", res["wallets"] == [WALLET, WALLET2], res["wallets"])
check("two results", len(res["results"]) == 2)
check(
    "{wallet} substituted",
    fake.calls[0]["url"] == f"https://v.example/x?w={WALLET}",
    fake.calls[0]["url"],
)
check("no params when placeholder used", fake.calls[0]["params"] is None)

many = ",".join(f"EQ{'A' * 40}{i}" for i in range(15))
set_env(TON_VERIFY_ENABLED="1", TON_VERIFY_URL="https://v.example/x", TON_VERIFY_WALLETS=many)
res = tv.check()
check("wallet list capped at 10", len(res["wallets"]) == 10, len(res["wallets"]))

# =============================================================================
print("== 10) bot wiring: import, /verify handler, help text ==")
check("bot imported the module", getattr(bot_module, "_tonverify", None) is tv)
handlers = getattr(bot_module.bot, "message_handlers", [])
verify_cmds = [
    h for h in handlers
    if h.get("filters", {}).get("commands") and "verify" in h["filters"]["commands"]
]
check("/verify command registered", len(verify_cmds) == 1, len(verify_cmds))
help_txt = bot_module._help_text()
check("help lists /verify", "/verify" in help_txt)

# =============================================================================
print("== 11) _tonverify_tick: isolation + risk-transition alert ==")
sent = []
orig_send = bot_module.send_telegram
bot_module.send_telegram = lambda msg, chat_id=None: sent.append(msg) or True
orig_tv = bot_module._tonverify
try:
    # (a) module missing → instant no-op
    bot_module._tonverify = None
    bot_module._tv_state["last_ts"] = 0.0
    bot_module._tonverify_tick()
    check("missing module → no alert", sent == [])

    # (b) disabled → no-op, no HTTP
    bot_module._tonverify = tv
    set_env()  # TON_VERIFY_ENABLED unset
    bot_module._tv_state["last_ts"] = 0.0
    bot_module._tonverify_tick()
    check("disabled → no alert", sent == [])

    # (c) stub whose check() RAISES → swallowed, no alert, no crash
    class BoomStub:
        @staticmethod
        def is_enabled():
            return True

        @staticmethod
        def check():
            raise RuntimeError("service exploded")

        @staticmethod
        def format_report(res):
            return "never"

    bot_module._tonverify = BoomStub()
    bot_module._tv_state["last_ts"] = 0.0
    try:
        bot_module._tonverify_tick()
        crashed = False
    except Exception:  # noqa: BLE001
        crashed = True
    check("raising stub swallowed", crashed is False)
    check("raising stub → no alert", sent == [])

    # (d) risk transition → exactly one alert
    set_env(TON_VERIFY_ENABLED="1", TON_VERIFY_URL="https://v.example/x", TON_VERIFY_WALLET=WALLET)
    fake = FakeHTTP(
        resp=FakeResp(payload={"verdict": "risk", "source": "chainalysis", "risk_score": 90})
    )
    orig = with_http(fake)
    bot_module._tonverify = tv
    bot_module._tv_state["last_ts"] = 0.0
    bot_module._tv_state["risk_wallets"] = set()
    bot_module._tonverify_tick()
    restore(orig)
    check("risk transition → 1 alert", len(sent) == 1, sent)
    if sent:
        check("alert names verdict", "إشارات مخاطر" in sent[0], sent[0])
        check("alert shows wallet", WALLET in sent[0])

    # (e) still risk on next run → NO repeat alert
    fake = FakeHTTP(
        resp=FakeResp(payload={"verdict": "risk", "source": "chainalysis", "risk_score": 90})
    )
    orig = with_http(fake)
    bot_module._tv_state["last_ts"] = 0.0  # bypass interval for the test
    bot_module._tonverify_tick()
    restore(orig)
    check("persistent risk → no repeat alert", len(sent) == 1, sent)

    # (f) recovery then new risk → alert re-armed
    fake = FakeHTTP(resp=FakeResp(payload={"verdict": "clean", "trusted": True, "source": "tonzero"}))
    orig = with_http(fake)
    bot_module._tv_state["last_ts"] = 0.0
    bot_module._tonverify_tick()
    restore(orig)
    fake = FakeHTTP(resp=FakeResp(payload={"verdict": "risk", "source": "chainalysis"}))
    orig = with_http(fake)
    bot_module._tv_state["last_ts"] = 0.0
    bot_module._tonverify_tick()
    restore(orig)
    check("re-armed after recovery", len(sent) == 2, len(sent))

    # (g) interval guard: within TONVERIFY_INTERVAL_SEC → no HTTP
    set_env(TON_VERIFY_ENABLED="1", TON_VERIFY_URL="https://v.example/x", TON_VERIFY_WALLET=WALLET)
    fake = FakeHTTP(resp=FakeResp(payload={"verdict": "clean"}))
    orig = with_http(fake)
    bot_module._tv_state["last_ts"] = time.time()  # just ran
    bot_module._tonverify_tick()
    restore(orig)
    check("interval guard blocks HTTP", len(fake.calls) == 0, fake.calls)
finally:
    bot_module.send_telegram = orig_send
    bot_module._tonverify = orig_tv
    bot_module._tv_state["last_ts"] = 0.0
    bot_module._tv_state["risk_wallets"] = set()

# =============================================================================
print("== 12) formatting: tags balanced, wallet escaped, never raises ==")
set_env(TON_VERIFY_ENABLED="1", TON_VERIFY_URL="https://v.example/x", TON_VERIFY_WALLET=WALLET)
fake = FakeHTTP(
    resp=FakeResp(payload={"verdict": "clean", "source": "x<script>", "details": "a<b>c"})
)
orig = with_http(fake)
res = tv.check()
restore(orig)
msg = tv.format_report(res)
check("<script> escaped", "<script>" not in msg and "&lt;script&gt;" in msg, msg)
check("details escaped", "a<b>c" not in msg and "a&lt;b&gt;c" in msg, msg)
check("code tags balanced", msg.count("<code>") == msg.count("</code>"), msg)
try:
    tv.format_report(None)
    tv.format_report({})
    tv.format_report({"enabled": True, "results": [None, {}]})
    never = True
except Exception:  # noqa: BLE001
    never = False
check("format_report never raises on junk", never)

# =============================================================================
print()
if failures:
    print(f"FAILED: {len(failures)} -> {failures}")
    sys.exit(1)
print("TONZERO_VERIFY TESTS PASSED ✅")
