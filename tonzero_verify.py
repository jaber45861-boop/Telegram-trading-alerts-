"""tonzero_verify — linked-wallet safety/status check client (isolated).

Design rules (hard requirements):
  * NEVER raises: every public function catches its own exceptions and
    degrades to a structured "unknown" result, so the bot's monitoring
    loop, alerts and commands can never be disabled by this module.
  * NEVER logs or reports TON_VERIFY_SECRET (bearer token only travels
    in the Authorization header; it never appears in messages or logs).
  * Reads all configuration from the environment at CALL time (not at
    import time), so tests and runtime changes never require a reload.
  * No absolute "clean/acquittal" verdict: an unqualified clean statement
    is only produced when the service explicitly marks the source as a
    trusted AML source (``trusted=true`` or the source name is listed in
    TRUSTED_AML_SOURCES). Otherwise the report says "no risk signals
    visible" and clearly states it is NOT an acquittal.

Environment (feature is OFF unless TON_VERIFY_ENABLED is truthy):
  TON_VERIFY_ENABLED    "1" / "true" / "yes" / "on" → enable the feature
  TON_VERIFY_URL        service endpoint, e.g. https://verify.example/api/wallet
                        • may contain the literal {wallet} placeholder, which
                          is replaced per wallet; otherwise the wallet is sent
                          as the ``wallet`` query parameter.
  TON_VERIFY_SECRET     optional bearer token → Authorization: Bearer <secret>
  TON_VERIFY_WALLET     single wallet address, and/or
  TON_VERIFY_WALLETS    comma-separated wallet list (both may be set; the
                        combined unique list is checked, capped at 10)

Assumed response shape — the parser is tolerant of common aliases:
  {"wallet": "EQ...", "verdict": "clean|risk|unknown", "source": "...",
   "trusted": true, "risk_score": 12, "details": "..."}
  aliases accepted: status|result|risk_level → verdict
                    provider|aml_source     → source
                    score                   → risk_score
                    message|reason          → details
  A JSON array is accepted too (first object is used).
"""

import html
import logging
import os

import requests

logger = logging.getLogger("tonzero_verify")

# Single short timeout: a slow service must never stall the bot.
TIMEOUT = 5.0
MAX_WALLETS = 10

# Sources we are willing to call "trusted AML" for an unqualified clean
# verdict. Everything else → "no risk signals visible, not an acquittal".
TRUSTED_AML_SOURCES = {
    "tonzero",
    "tonzero_verify",
    "tonzero-verify",
    "tonzero aml",
    "chainalysis",
    "trm",
    "trm labs",
    "elliptic",
    "scorechain",
}


def _truthy(value) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on", "enabled"}


def _cfg() -> dict:
    """Read TON_VERIFY_* env vars at call time. Never raises."""
    try:
        raw_single = (os.getenv("TON_VERIFY_WALLET") or "").strip()
        raw_multi = (os.getenv("TON_VERIFY_WALLETS") or "").strip()
        wallets = []
        for part in (raw_single + "," + raw_multi).split(","):
            w = part.strip()
            if w and w not in wallets:
                wallets.append(w)
        return {
            "enabled": _truthy(os.getenv("TON_VERIFY_ENABLED")),
            "url": (os.getenv("TON_VERIFY_URL") or "").strip(),
            "secret": (os.getenv("TON_VERIFY_SECRET") or "").strip(),
            "wallets": wallets[:MAX_WALLETS],
        }
    except Exception:
        return {"enabled": False, "url": "", "secret": "", "wallets": []}


def is_enabled() -> bool:
    """True only when TON_VERIFY_ENABLED is truthy (config errors surface
    later, in check(), so /verify can show the user what is missing)."""
    try:
        return bool(_cfg()["enabled"])
    except Exception:
        return False


def _pick(data: dict, *keys, default=None):
    for k in keys:
        if k in data and data[k] is not None:
            return data[k]
    return default


def _num(value):
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _normalize_verdict(raw) -> str:
    """Map free-form service verdicts to clean | risk | unknown.

    Anything ambiguous (medium, pending, N/A, ...) → unknown — conservative
    by design: we never upgrade uncertainty into a clean statement.
    """
    s = str(raw or "").strip().lower()
    if s in {"clean", "ok", "safe", "clear", "low", "pass", "no_risk", "no risk"}:
        return "clean"
    if s in {
        "risk", "risky", "suspicious", "high", "flagged", "danger",
        "unsafe", "fail", "failed", "blacklist", "sanctioned", "blocked",
    }:
        return "risk"
    return "unknown"


def _new_result(wallet: str) -> dict:
    return {
        "wallet": wallet,
        "ok": False,
        "verdict": "unknown",
        "trusted": False,
        "source": "",
        "risk_score": None,
        "details": "",
        "error": None,
        "http_status": None,
    }


def verify_wallet(wallet: str, cfg: dict = None) -> dict:
    """Check ONE wallet against the service. Returns a structured result.

    Never raises: timeout, DNS failure, bad JSON, bad config — all become
    ``verdict="unknown"`` with a short Arabic ``error`` field.
    """
    out = _new_result(wallet or "")
    try:
        cfg = cfg or _cfg()
        if not cfg["url"]:
            out["error"] = "TON_VERIFY_URL غير مضبوط"
            return out
        if not wallet:
            out["error"] = "لا توجد محفظة مربوطة (TON_VERIFY_WALLET / TON_VERIFY_WALLETS)"
            return out

        req_url = cfg["url"]
        params = None
        if "{wallet}" in req_url:
            req_url = req_url.replace("{wallet}", wallet)
        else:
            params = {"wallet": wallet}

        headers = {"Accept": "application/json", "User-Agent": "tonzero-verify/1.0"}
        if cfg["secret"]:
            # Secret travels ONLY here — never in URLs, logs or messages.
            headers["Authorization"] = "Bearer " + cfg["secret"]

        resp = requests.get(req_url, params=params, headers=headers, timeout=TIMEOUT)
        out["http_status"] = resp.status_code
        if resp.status_code != 200:
            excerpt = (resp.text or "").replace("\n", " ").replace("\r", " ")[:160]
            out["error"] = f"HTTP {resp.status_code} من الخدمة" + (f" — {excerpt}" if excerpt else "")
            logger.warning("tonzero_verify HTTP %s (no body echoed)", resp.status_code)
            return out

        try:
            data = resp.json()
        except Exception:
            out["error"] = "استجابة غير JSON من الخدمة"
            return out
        if isinstance(data, list):
            data = data[0] if data else None
        if not isinstance(data, dict):
            out["error"] = "شكل استجابة غير متوقع من الخدمة"
            return out

        source = str(_pick(data, "source", "provider", "aml_source", default="") or "")
        trusted_flag = _pick(data, "trusted", "trusted_aml")
        out["verdict"] = _normalize_verdict(
            _pick(data, "verdict", "status", "result", "risk_level", "risk")
        )
        out["source"] = source
        out["risk_score"] = _num(_pick(data, "risk_score", "score"))
        out["details"] = str(_pick(data, "details", "message", "reason", default="") or "")
        out["trusted"] = bool(trusted_flag) or source.strip().lower() in TRUSTED_AML_SOURCES
        out["ok"] = True
        return out

    except requests.Timeout:
        out["error"] = f"انتهت مهلة الاتصال بالخدمة ({TIMEOUT:g} ث)"
        logger.warning("tonzero_verify timeout after %ss", TIMEOUT)
        return out
    except Exception as e:  # noqa: BLE001 — isolation is the whole point
        out["error"] = f"فشل الاتصال بالخدمة ({type(e).__name__})"
        logger.warning("tonzero_verify request failed: %s", type(e).__name__)
        return out


def check() -> dict:
    """Check every configured wallet. Never raises.

    Returns {"enabled": bool, "wallets": [...], "results": [...], "error": str|None}
    """
    res = {"enabled": False, "wallets": [], "results": [], "error": None}
    try:
        cfg = _cfg()
        res["enabled"] = cfg["enabled"]
        if not cfg["enabled"]:
            return res
        if not cfg["url"]:
            res["error"] = "TON_VERIFY_ENABLED مضبوط لكن TON_VERIFY_URL غير مضبوط"
            return res
        if not cfg["wallets"]:
            res["error"] = (
                "TON_VERIFY_ENABLED مضبوط لكن لا توجد محفظة "
                "(TON_VERIFY_WALLET / TON_VERIFY_WALLETS)"
            )
            return res
        res["wallets"] = list(cfg["wallets"])
        for w in cfg["wallets"]:
            res["results"].append(verify_wallet(w, cfg))
        return res
    except Exception as e:  # noqa: BLE001
        res["error"] = f"خطأ داخلي في فحص المحفظة ({type(e).__name__})"
        logger.warning("tonzero_verify check failed: %s", type(e).__name__)
        return res


def format_report(res: dict) -> str:
    """Concise Arabic HTML report: verdict + source, never an acquittal
    without a trusted AML source. Never raises."""
    try:
        res = res or {}
        if not res.get("enabled"):
            return (
                "ℹ️ <b>فحص المحفظة المرتبطة غير مفعّل</b>\n"
                "اضبط <code>TON_VERIFY_ENABLED=1</code> و"
                "<code>TON_VERIFY_URL</code> و<code>TON_VERIFY_WALLET</code> "
                "لتفعيل الفحص."
            )
        if res.get("error"):
            return (
                "❌ <b>تعذر فحص المحفظة</b>\n"
                f"<code>{html.escape(str(res['error'])[:300])}</code>"
            )

        results = res.get("results") or []
        lines = ["🛡 <b>فحص المحفظة المرتبطة</b>"]
        if not results:
            lines.append("❓ لا توجد نتائج لعرضها.")
            return "\n".join(lines)

        for r in results:
            r = r or {}
            wallet = str(r.get("wallet") or "?")
            verdict = r.get("verdict")
            source = str(r.get("source") or "").strip()
            trusted = bool(r.get("trusted"))
            esc_src = html.escape(source)
            lines.append("")
            lines.append(f"👛 المحفظة: <code>{html.escape(wallet)}</code>")

            if verdict == "risk":
                head = "⚠️ الحكم: إشارات مخاطر"
                if trusted and source:
                    head += f" — حسب <b>{esc_src}</b> (مصدر موثوق)"
                lines.append(head)
            elif verdict == "clean":
                if trusted and source:
                    lines.append(
                        f"✅ الحكم: سليم — حسب مصدر AML موثوق: <b>{esc_src}</b>"
                    )
                elif source:
                    lines.append(
                        f"✅ لا توجد إشارات مخاطر ظاهرة من <b>{esc_src}</b> — "
                        "<i>هذا ليس حكم براءة</i> "
                        "(المصدر ليس AML موثوقًا)"
                    )
                else:
                    lines.append(
                        "✅ لا توجد إشارات مخاطر ظاهرة — "
                        "<i>هذا ليس حكم براءة</i> "
                        "(لا يوجد مصدر AML موثوق)"
                    )
            else:  # unknown / error
                err = str(r.get("error") or r.get("details") or "").strip()
                head = "❓ الحكم: غير معروف"
                if err:
                    head += f" — {html.escape(err[:160])}"
                lines.append(head)

            if source and verdict in ("clean", "risk"):
                lines.append(f"📡 المصدر: <code>{esc_src}</code>")
            score = r.get("risk_score")
            if score is not None:
                try:
                    lines.append(f"📊 درجة المخاطر: {float(score):g}")
                except (TypeError, ValueError):
                    pass
            if verdict in ("clean", "risk") and r.get("details"):
                lines.append(f"📝 {html.escape(str(r['details'])[:200])}")

        return "\n".join(lines)
    except Exception:  # noqa: BLE001 — report rendering must never crash
        logger.warning("tonzero_verify format_report failed", exc_info=True)
        return "❌ تعذر عرض نتيجة فحص المحفظة."
