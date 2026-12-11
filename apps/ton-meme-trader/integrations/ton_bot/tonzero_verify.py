"""عميل "شهادة تحقق المحفظة" للبوت — وحدة معزولة، stdlib فقط، قابلة للإيقاف.

الفكرة: البوت لا يخمّن ولا يستنتج براءة محفظة. يطلب شهادة من خدمة `/api/verify`
التي تُصدر حكماً صريحاً مع سجل مصادر. إن لم تتوفر الخدمة أو لم يكن الفحص مكتملاً
فالحكم ``unknown`` — ولا يُفسَّر ذلك أبداً على أنه أمان.

ضمانات التصميم:
  * ``check()`` لا يرفع استثناءً أبداً، ولا يحجب دورة المراقبة أكثر من المهلة.
  * كل نتيجة تحمل ``sources`` (اسم + رابط + وقت الجلب)؛ ورد بلا مصادر يُرفض.
  * ``clean`` لا يُقبل إن كان الرد نفسه يعلن فحوصاً ناقصة (تناقض → مرفوض).
  * قاطع دائرة + كاش TTL + خدمة نسخة قديمة عند تعطّل الخدمة (stale).
  * لا يُسجَّل العنوان كاملاً ولا السر في أي سجل.

الاستخدام:
    from tonzero_verify import WalletVerifyClient
    client = WalletVerifyClient.from_env()
    verdict = client.check("EQ...")
    print(verdict.format_line())
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Mapping, Optional, Sequence

SCHEMA = "tonverify/v1"
VERDICTS = frozenset({"clean", "caution", "high_risk", "unknown"})
STATUSES = frozenset({"ok", "warn", "fail", "unavailable"})
MANDATORY_CHECKS = frozenset({"address", "account", "jetton_verification"})

VERDICT_LABELS = {
    "clean": "لا ملاحظات",
    "caution": "ملاحظات",
    "high_risk": "مخاطر",
    "unknown": "غير مُتحقَّق",
}

REASON_LABELS = {
    "disabled": "الميزة متوقفة (TON_VERIFY_ENABLED غير مفعّل)",
    "not_configured": "لم يُضبط عنوان الخدمة أو السر",
    "invalid_address": "العنوان غير صالح (TEP-64)",
    "timeout": "انتهت مهلة الرد",
    "network_error": "تعذر الاتصال بخدمة التحقق",
    "unauthorized": "رفضت الخدمة المصادقة",
    "rate_limited": "حد الطلبات في الخدمة",
    "provider_error": "خطأ من الخدمة",
    "circuit_open": "الخدمة معطّلة مؤقتاً بعد إخفاقات متتالية",
    "unverified_response": "رد بلا مصدر موثوق — رُفض",
    "schema_mismatch": "إصدار رد غير معروف — رُفض",
    "address_mismatch": "الرد يخص عنواناً آخر — رُفض",
    "inconsistent_clean": "رد متناقض (نظيف مع فحوص ناقصة) — رُفض",
    "missing_source": "رد بلا سجل مصدر — رُفض",
    "malformed_response": "رد غير صالح البنية — رُفض",
    "internal_error": "خطأ داخلي في خدمة التحقق",
    # معرّفات الفحوص تظهر أيضاً كسبب نقص
    "aml": "فحص AML غير متاح (لا مزوّد مُهيَّأ)",
    "account": "بيانات الحساب على السلسلة غير متاحة",
    "jetton_verification": "تصنيف العملات المحمولة غير متاح",
    "address": "تعذر التحقق من العنوان",
}

Transport = Callable[[str, Mapping[str, str], float], "tuple[Optional[int], Optional[bytes], Optional[str]]"]

_LOG = logging.getLogger(__name__)

_RAW_RE = re.compile(r"^(-?\d{1,3}):([0-9a-fA-F]{64})$")
_HEX_RE = re.compile(r"^0x([0-9a-fA-F]{64})$")
_FRIENDLY_RE = re.compile(r"^[A-Za-z0-9_-]{48}$")


# --------------------------------------------------------------------------- #
# TEP-64
# --------------------------------------------------------------------------- #

def _crc16_xmodem(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def normalize_ton_address(value: object) -> Optional[str]:
    """يعيد العنوان بصيغته الخام ``workchain:hex`` أو ``None`` إن كان غير صالح.

    يقبل الصيغة الخام وصيغة ``0x`` والعنوان الودّي 48 حرفاً بشرط سلامة
    checksum (TEP-64). هذا يمنع إرسال عنوان تالف إلى الخدمة أصلاً.
    """
    text = str(value or "").strip()
    if not text or len(text) > 80:
        return None

    raw = _RAW_RE.match(text)
    if raw:
        workchain = int(raw.group(1))
        if workchain < -128 or workchain > 127:
            return None
        return f"{workchain}:{raw.group(2).lower()}"

    hexa = _HEX_RE.match(text)
    if hexa:
        return f"0:{hexa.group(1).lower()}"

    if not _FRIENDLY_RE.match(text):
        return None
    try:
        blob = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except Exception:
        return None
    if len(blob) != 36:
        return None
    if _crc16_xmodem(blob[0:34]) != int.from_bytes(blob[34:36], "big"):
        return None
    if (blob[0] & 0x3F) != 0x11:
        return None
    workchain = blob[1] - 256 if blob[1] > 127 else blob[1]
    return f"{workchain}:{blob[2:34].hex()}"


def parse_wallet_list(raw: object) -> "tuple[str, ...]":
    """يحوّل قائمة عناوين مفصولة بفواصل/مسافات إلى عناوين خام صالحة (بحد 5)."""
    parts = [part for part in re.split(r"[,\s]+", str(raw or "").strip()) if part]
    out: list[str] = []
    for part in parts:
        normalized = normalize_ton_address(part)
        if normalized and normalized not in out:
            out.append(normalized)
    return tuple(out[:5])


# --------------------------------------------------------------------------- #
# نماذج البيانات
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Source:
    name: str
    url: Optional[str] = None
    fetched_at: Optional[int] = None
    kind: str = "provider"

    def as_dict(self) -> dict:
        return {"name": self.name, "url": self.url, "fetched_at": self.fetched_at, "kind": self.kind}


@dataclass(frozen=True)
class Check:
    id: str
    status: str
    source: Optional[Source] = None
    detail: Mapping[str, object] = field(default_factory=dict)

    @property
    def flags(self) -> tuple[str, ...]:
        raw = self.detail.get("flags") if isinstance(self.detail, Mapping) else None
        if isinstance(raw, (list, tuple)):
            return tuple(str(item) for item in raw if str(item).strip())
        reason = self.detail.get("reason") if isinstance(self.detail, Mapping) else None
        return (str(reason),) if reason else ()

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "status": self.status,
            "source": self.source.as_dict() if self.source else None,
            "detail": dict(self.detail or {}),
        }


@dataclass(frozen=True)
class WalletVerdict:
    """شهادة محفظة. ``unknown`` يعني "لا نعرف" وليس "آمنة"."""

    address: str
    verdict: str = "unknown"
    confidence: str = "none"
    checks: tuple[Check, ...] = ()
    missing: tuple[str, ...] = ()
    coverage: tuple[str, ...] = ()
    as_of: int = 0
    stale: bool = False
    error: Optional[str] = None

    @property
    def sources(self) -> tuple[Source, ...]:
        return tuple(check.source for check in self.checks if check.source is not None)

    @property
    def is_verified(self) -> bool:
        return self.verdict != "unknown" and not self.stale and self.error is None

    @property
    def is_clean(self) -> bool:
        return self.verdict == "clean" and self.is_verified

    def flags(self) -> tuple[str, ...]:
        out: list[str] = []
        for check in self.checks:
            if check.status in {"warn", "fail"}:
                out.extend(check.flags)
        if not out and self.error:
            out.append(self.error)
        return tuple(dict.fromkeys(out))

    def as_dict(self) -> dict:
        return {
            "address": self.address,
            "verdict": self.verdict,
            "confidence": self.confidence,
            "checks": [check.as_dict() for check in self.checks],
            "missing": list(self.missing),
            "coverage": list(self.coverage),
            "as_of": self.as_of,
            "stale": self.stale,
            "error": self.error,
        }

    # ---------------------------------------------------------------- عرض
    def _age(self, now: Optional[int] = None) -> str:
        if not self.as_of:
            return "وقت غير معروف"
        reference = int(now if now is not None else time.time())
        seconds = max(0, reference - int(self.as_of))
        if seconds < 60:
            return f"قبل {seconds} ث"
        if seconds < 3600:
            return f"قبل {seconds // 60} د"
        if seconds < 86400:
            return f"قبل {seconds // 3600} س"
        return f"قبل {seconds // 86400} ي"

    def sources_label(self, now: Optional[int] = None) -> str:
        names = []
        for source in self.sources:
            if source.name not in names:
                names.append(source.name)
        if not names:
            return "بلا مصدر"
        return " · ".join(names) + f" ({self._age(now)})"

    def format_line(self, now: Optional[int] = None) -> str:
        """سطر عربي واحد جاهز للتنبيه. لا يقول "آمنة" أبداً لغير المُتحقَّق."""
        if self.verdict == "clean":
            head = "🛡️ فحص المحفظة: لا ملاحظات"
        elif self.verdict == "caution":
            head = "⚠️ فحص المحفظة: ملاحظات"
        elif self.verdict == "high_risk":
            head = "🚨 فحص المحفظة: مخاطر"
        else:
            head = "❔ فحص المحفظة: غير مُتحقَّق"

        parts = [head]

        flags = self.flags()
        if self.verdict in {"caution", "high_risk"} and flags:
            parts.append("(" + ", ".join(flags[:4]) + ")")

        if self.verdict == "unknown":
            reason = self.error or (self.missing[0] if self.missing else "سبب غير معروف")
            parts.append(f"— السبب: {REASON_LABELS.get(reason, reason)}")
            parts.append("— لا تُعتبر آمنة")
            if self.sources:
                parts.append(f"— {self.sources_label(now)}")
            return " ".join(parts)

        parts.append(f"— {self.sources_label(now)}")
        if self.stale:
            parts.append("· بيانات قديمة، أعد المحاولة لاحقاً")
        if "aml" not in self.coverage:
            parts.append("· بلا فحص AML (تغطية جزئية)")
        return " ".join(parts)

    def format_block(self, now: Optional[int] = None) -> str:
        """نص متعدد الأسطر للتفاصيل عند الطلب. كل سطر فحص + مصدره."""
        lines = [f"<b>فحص المحفظة:</b> {VERDICT_LABELS.get(self.verdict, self.verdict)}"]
        for check in self.checks:
            source = check.source.name if check.source else "بلا مصدر"
            flags = ", ".join(check.flags) if check.flags else check.status
            lines.append(f"• {check.id}: {flags} — {source}")
        missing = ", ".join(self.missing) if self.missing else "لا شيء"
        lines.append(f"<b>نواقص:</b> {missing}")
        if self.error:
            lines.append(f"<b>خطأ:</b> {REASON_LABELS.get(self.error, self.error)}")
        if self.as_of:
            lines.append(f"<b>وقت الفحص:</b> {self._age(now)}")
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# النقل الافتراضي (stdlib)
# --------------------------------------------------------------------------- #

def _urllib_transport(url: str, headers: Mapping[str, str], timeout: float):
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(getattr(response, "status", 200)), response.read(300_000), None
    except urllib.error.HTTPError as error:
        try:
            body = error.read(20_000)
        except Exception:
            body = b""
        return int(error.code), body, None
    except Exception as error:  # مهلة/شبكة/DNS — لا نرفع، نعيد السبب
        return None, None, type(error).__name__


# --------------------------------------------------------------------------- #
# العميل
# --------------------------------------------------------------------------- #

class WalletVerifyClient:
    """عميل معزول: كاش + قاطع دائرة + رفض الردود غير المُصدرة."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        url: str = "",
        secret: str = "",
        timeout: float = 4.0,
        cache_ttl: float = 300.0,
        stale_ttl: float = 3600.0,
        max_failures: int = 3,
        cooldown: float = 600.0,
        allow_http: bool = False,
        wallets: Optional[Sequence[str]] = None,
        transport: Optional[Transport] = None,
        clock: Callable[[], float] = time.time,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.enabled = bool(enabled)
        self.url = str(url or "").strip()
        self._secret = str(secret or "").strip()
        self.timeout = max(0.5, float(timeout))
        self.cache_ttl = max(0.0, float(cache_ttl))
        self.stale_ttl = max(self.cache_ttl, float(stale_ttl))
        self.max_failures = max(1, int(max_failures))
        self.cooldown = max(1.0, float(cooldown))
        self.allow_http = bool(allow_http)
        self.wallets: tuple[str, ...] = parse_wallet_list(",".join(str(w) for w in (wallets or ())))
        self._transport: Transport = transport or _urllib_transport
        self._clock = clock
        self._log = logger or _LOG

        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, WalletVerdict]] = {}
        self._failures = 0
        self._open_until = 0.0
        self._inflight: dict[str, threading.Event] = {}

    # ------------------------------------------------------------ الإعداد
    @classmethod
    def from_env(
        cls,
        env: Optional[Mapping[str, str]] = None,
        **overrides,
    ) -> "WalletVerifyClient":
        source = dict(os.environ) if env is None else dict(env)

        def flag(name: str, default: bool = False) -> bool:
            raw = str(source.get(name, "")).strip().lower()
            if not raw:
                return default
            return raw in {"1", "true", "yes", "on"}

        def number(name: str, default: float) -> float:
            try:
                return float(str(source.get(name, "")).strip() or default)
            except ValueError:
                return default

        kwargs = dict(
            enabled=flag("TON_VERIFY_ENABLED", False),
            url=str(source.get("TON_VERIFY_URL", "")).strip(),
            secret=str(source.get("TON_VERIFY_SECRET", "")).strip(),
            timeout=number("TON_VERIFY_TIMEOUT", 4.0),
            cache_ttl=number("TON_VERIFY_CACHE_TTL", 300.0),
            stale_ttl=number("TON_VERIFY_STALE_TTL", 3600.0),
            max_failures=int(number("TON_VERIFY_MAX_FAILURES", 3)),
            cooldown=number("TON_VERIFY_COOLDOWN", 600.0),
            allow_http=flag("TON_VERIFY_ALLOW_HTTP", False),
            wallets=parse_wallet_list(
                source.get("TON_VERIFY_WALLETS") or source.get("TON_VERIFY_WALLET") or ""
            ),
        )
        kwargs.update(overrides)
        return cls(**kwargs)

    def _configuration_error(self) -> Optional[str]:
        if not self.enabled:
            return "disabled"
        if not self.url or not self._secret:
            return "not_configured"
        parsed = urllib.parse.urlsplit(self.url)
        if parsed.scheme not in {"https"} and not (self.allow_http and parsed.scheme == "http"):
            return "not_configured"
        if not parsed.netloc or "@" in parsed.netloc:
            return "not_configured"
        return None

    # ------------------------------------------------------------ أدوات
    @staticmethod
    def _ref(address: str) -> str:
        return hashlib.sha256(address.encode("utf-8")).hexdigest()[:12]

    def _now(self) -> float:
        return float(self._clock())

    def _request_url(self, raw: str) -> str:
        separator = "&" if "?" in self.url else "?"
        query = urllib.parse.urlencode({"address": raw, "scope": "wallet"})
        return f"{self.url}{separator}{query}"

    def _fresh(self, address: str) -> Optional[WalletVerdict]:
        with self._lock:
            entry = self._cache.get(address)
            if not entry:
                return None
            stored_at, verdict = entry
            if self._now() - stored_at < self.cache_ttl:
                return verdict
            return None

    def _stale(self, address: str) -> Optional[WalletVerdict]:
        with self._lock:
            entry = self._cache.get(address)
            if not entry:
                return None
            stored_at, verdict = entry
            if self._now() - stored_at < self.stale_ttl:
                return WalletVerdict(
                    address=verdict.address,
                    verdict=verdict.verdict,
                    confidence=verdict.confidence,
                    checks=verdict.checks,
                    missing=verdict.missing,
                    coverage=verdict.coverage,
                    as_of=verdict.as_of,
                    stale=True,
                    error=None,
                )
            return None

    def _remember(self, address: str, verdict: WalletVerdict) -> None:
        with self._lock:
            if len(self._cache) > 500:
                self._cache.clear()
            self._cache[address] = (self._now(), verdict)

    def _unknown(self, address: str, reason: str, *, checks: Sequence[Check] = (), missing=()) -> WalletVerdict:
        return WalletVerdict(
            address=address,
            verdict="unknown",
            confidence="none",
            checks=tuple(checks),
            missing=tuple(missing) or (reason,),
            as_of=int(self._now()),
            stale=False,
            error=reason,
        )

    def _record_failure(self, reason: str, ref: str) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= self.max_failures:
                self._open_until = self._now() + self.cooldown
        self._log.warning(
            "wallet-verify failure ref=%s reason=%s failures=%s",
            ref, reason, self._failures,
        )

    def _record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._open_until = 0.0

    # ------------------------------------------------------------ التحليل
    def _parse(self, body: bytes, expected_raw: str) -> "tuple[Optional[WalletVerdict], Optional[str]]":
        try:
            payload = json.loads(body.decode("utf-8", "replace"))
        except Exception:
            return None, "malformed_response"
        if not isinstance(payload, dict):
            return None, "malformed_response"
        if payload.get("schema") != SCHEMA:
            return None, "schema_mismatch"
        if normalize_ton_address(payload.get("address")) != expected_raw:
            return None, "address_mismatch"

        verdict = payload.get("verdict")
        if verdict not in VERDICTS:
            return None, "unverified_response"

        raw_checks = payload.get("checks")
        if not isinstance(raw_checks, list) or not raw_checks:
            return None, "missing_source"

        checks: list[Check] = []
        for item in raw_checks:
            if not isinstance(item, dict):
                return None, "malformed_response"
            check_id = item.get("id")
            status = item.get("status")
            if not isinstance(check_id, str) or not check_id or status not in STATUSES:
                return None, "malformed_response"

            source = None
            raw_source = item.get("source")
            if isinstance(raw_source, dict) and str(raw_source.get("name") or "").strip():
                fetched_at = raw_source.get("fetched_at")
                source = Source(
                    name=str(raw_source["name"]).strip(),
                    url=raw_source.get("url") if isinstance(raw_source.get("url"), str) else None,
                    fetched_at=int(fetched_at) if isinstance(fetched_at, (int, float)) else None,
                    kind=str(raw_source.get("kind") or "provider"),
                )
            elif status != "unavailable":
                # فحص ناجح/محمّل بلا مصدر = لا قيمة له.
                return None, "missing_source"

            detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
            checks.append(Check(id=check_id, status=status, source=source, detail=detail))

        if not any(check.source for check in checks):
            return None, "missing_source"

        missing = payload.get("missing")
        missing_tuple = tuple(str(item) for item in missing) if isinstance(missing, list) else ()
        if verdict == "clean" and missing_tuple:
            return None, "inconsistent_clean"
        if verdict in {"clean", "caution"}:
            # فحص إلزامي غير متاح لا يجوز أن يُترجم إلى "نظيف".
            unavailable = [
                check.id for check in checks
                if check.id in MANDATORY_CHECKS and check.status == "unavailable"
            ]
            if unavailable and verdict == "clean":
                return None, "inconsistent_clean"

        coverage = payload.get("coverage")
        coverage_tuple = (
            tuple(str(item) for item in coverage)
            if isinstance(coverage, list)
            else tuple(check.id for check in checks if check.status != "unavailable")
        )
        as_of = payload.get("as_of")
        # الخدمة ترسل ميلي ثانية؛ الحكم والعرض يعملان بالثواني.
        as_of_seconds = 0
        if isinstance(as_of, (int, float)):
            # إذا كان الرقم أكبر بمئة مرة من ساعة العملية فهو ميلي ثانية.
            as_of_seconds = int(as_of / 1000) if as_of > self._now() * 100 else int(as_of)
        return (
            WalletVerdict(
                address=expected_raw,
                verdict=str(verdict),
                confidence=str(payload.get("confidence") or "none"),
                checks=tuple(checks),
                missing=missing_tuple,
                coverage=coverage_tuple,
                as_of=as_of_seconds or int(self._now()),
                stale=False,
                error=None,
            ),
            None,
        )

    # ------------------------------------------------------------ الواجهة
    def check(self, address: object, *, refresh: bool = False) -> WalletVerdict:
        """يعيد شهادة المحفظة. لا يرفع استثناءً ولا ينتظر أكثر من المهلة."""
        raw = normalize_ton_address(address)
        if raw is None:
            return self._unknown("", "invalid_address")

        config_error = self._configuration_error()
        if config_error:
            return self._unknown(raw, config_error)

        if not refresh:
            fresh = self._fresh(raw)
            if fresh is not None:
                return fresh

        now = self._now()
        with self._lock:
            open_until = self._open_until
        if now < open_until:
            stale = self._stale(raw)
            return stale if stale is not None else self._unknown(raw, "circuit_open")

        ref = self._ref(raw)
        owner = False
        with self._lock:
            event = self._inflight.get(raw)
            if event is None:
                event = threading.Event()
                self._inflight[raw] = event
                owner = True

        if not owner:
            event.wait(min(self.timeout, 1.0))
            fresh = self._fresh(raw)
            if fresh is not None:
                return fresh

        try:
            status, body, transport_error = self._transport(
                self._request_url(raw),
                {
                    "accept": "application/json",
                    "authorization": f"Bearer {self._secret}",
                    "user-agent": "ton-bot-verify/1.0",
                },
                self.timeout,
            )
        except Exception as error:  # نقل معطوب لا يكسر البوت
            status, body, transport_error = None, None, type(error).__name__
        finally:
            if owner:
                with self._lock:
                    self._inflight.pop(raw, None)
                event.set()

        if status is None:
            reason = "timeout" if (transport_error or "").lower() in {"timeout", "timedout", "timeouterror"} else "network_error"
            self._record_failure(reason, ref)
            stale = self._stale(raw)
            return stale if stale is not None else self._unknown(raw, reason)

        if status == 401 or status == 403:
            self._record_failure("unauthorized", ref)
            return self._unknown(raw, "unauthorized")
        if status == 429:
            self._record_failure("rate_limited", ref)
            stale = self._stale(raw)
            return stale if stale is not None else self._unknown(raw, "rate_limited")
        if status != 200:
            self._record_failure("provider_error", ref)
            stale = self._stale(raw)
            return stale if stale is not None else self._unknown(raw, "provider_error")

        verdict, reason = self._parse(body or b"", raw)
        if verdict is None:
            # رد غير موثوق: لا يُخزَّن ولا يُعتمد، ولا يُعطّل الدائرة بحدة.
            self._log.warning("wallet-verify rejected ref=%s reason=%s", ref, reason)
            stale = self._stale(raw)
            return stale if stale is not None else self._unknown(raw, reason or "unverified_response")

        self._record_success()
        self._remember(raw, verdict)
        return verdict

    def check_wallets(self, addresses: Optional[Sequence[str]] = None) -> "tuple[WalletVerdict, ...]":
        """يفحص المحافظ المُهيَّأة (أو الممرَّرة) ويعيد شهادة لكل واحدة.

        لا يرفع استثناءً، ولا يتصل بالشبكة إن كانت القائمة فارغة أو الميزة متوقفة.
        """
        targets = tuple(addresses) if addresses is not None else self.wallets
        seen: list[str] = []
        verdicts: list[WalletVerdict] = []
        for address in targets:
            key = normalize_ton_address(address) or str(address)
            if key in seen:
                continue
            seen.append(key)
            verdicts.append(self.check(address))
        return tuple(verdicts)

    def summary_lines(self, now: Optional[int] = None) -> "tuple[str, ...]":
        """أسطر جاهزة تُلحق برسالة التنبيه (فارغة إن لم تُهيَّأ محافظ)."""
        return tuple(verdict.format_line(now) for verdict in self.check_wallets())


def format_verdict_line(verdict: WalletVerdict, now: Optional[int] = None) -> str:
    """اختصار للاستخدام في bot.py."""
    return verdict.format_line(now)


# --------------------------------------------------------------------------- #
# أداة سطر أوامر للتحقق التشغيلي (بلا بوت)
# --------------------------------------------------------------------------- #

def _main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="يطلب شهادة تحقق محفظة من خدمة /api/verify ويطبعها مع مصادرها."
    )
    parser.add_argument("--address", action="append", default=[], help="عنوان TON (يمكن تكراره)")
    parser.add_argument("--json", action="store_true", help="اطبع الشهادة كاملة JSON")
    parser.add_argument("--block", action="store_true", help="اطبع تفصيل كل فحص")
    args = parser.parse_args(list(argv) if argv is not None else None)

    client = WalletVerifyClient.from_env()
    targets = list(args.address) or list(client.wallets)
    if not targets:
        print("لا يوجد عنوان: مرّر --address أو اضبط TON_VERIFY_WALLET(S).")
        return 2

    exit_code = 0
    for address in targets:
        verdict = client.check(address)
        if args.json:
            print(json.dumps(verdict.as_dict(), ensure_ascii=False, indent=2))
        elif args.block:
            print(verdict.format_block())
        else:
            print(verdict.format_line())
        if verdict.verdict == "high_risk":
            exit_code = max(exit_code, 3)
        elif not verdict.is_verified:
            exit_code = max(exit_code, 1)
    return exit_code


if __name__ == "__main__":  # pragma: no cover - أداة تشغيل
    raise SystemExit(_main())
