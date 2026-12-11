# ربط البوت بخدمة "شهادة تحقق المحفظة" (`/api/verify`)

هذه الحزمة تجعل بوت التنبيهات (`Telegram-trading-alerts-`) يطلب **بيانات تحقق
دقيقة بمصدر معلن** من واجهة/API مشروع التداول، وعلى رأسها فحص المحفظة المرتبطة.

## القاعدة الحاكمة: لا مصدر = لا حكم

| الحالة | الحكم | ما يعرضه البوت |
|---|---|---|
| كل الفحوص الإلزامية متاحة وناجحة (+ AML إن كان مطلوباً) | `clean` | «لا ملاحظات» + اسم المصدر وعمر البيانات |
| فحص إلزامي غير متاح (مهلة/تعطل/مزوّد غير مهيأ) | `unknown` | «غير مُتحقَّق» + السبب + «لا تُعتبر آمنة» |
| تحذير (عملة غير موثّقة، الحساب غير نشط، ليس محفظة) | `caution` | «ملاحظات» + الأسباب |
| خطر (is_scam / is_suspended / عملة في القائمة السوداء) | `high_risk` | «مخاطر» + الأسباب |

**مهم:** لا يوجد في هذا المستودع مزوّد AML/عقوبات. لذلك `clean` **مستحيل افتراضياً**
(`VERIFY_REQUIRE_AML=true`)، وستحصل على `unknown` مع `missing: ["aml"]`.
هذا مقصود: غياب الدليل ليس دليلاً على البراءة. إن قرر المالك صراحةً أن تغطية
TonAPI كافية، يضبط `VERIFY_REQUIRE_AML=false` — وعندها تظهر `coverage` بلا
`aml` ويُطبع في رسالة البوت «بلا فحص AML (تغطية جزئية)».

## المصادر الدقيقة لكل معلومة

| المعلومة | المصدر | كيف تُثبت |
|---|---|---|
| صلاحية العنوان + workchain | حساب محلي TEP-64 (بلا شبكة) | CRC16-XMODEM على البايتات 0..34 |
| وجود الحساب وحالته (`active`/`uninit`/`nonexist`) | `tonapi.io` — `GET /v2/accounts/{addr}` | `status` + `source.url` + `fetched_at` |
| هل هو محفظة فعلاً | نفس الاستدعاء | `is_wallet` (إن كانت `false` → `caution`) |
| `is_scam` / `is_suspended` | نفس الاستدعاء | `fail` فوري عند `true` |
| الرصيد وآخر نشاط | نفس الاستدعاء | `balance`, `last_activity` |
| تصنيف العملات التي يحملها | `tonapi.io` — `GET /v2/accounts/{addr}/jettons` | `jetton.verification` = `whitelist` / `blacklist` / `none` |
| براءة AML/عقوبات | **لا شيء** | `unavailable` دائماً حتى يُهيَّأ مزوّد |

كل فحص في الاستجابة يحمل `source{name,url,fetched_at,kind}`. عميل البوت **يرفض**
أي استجابة فيها فحص ناجح بلا مصدر، أو بلا `schema`، أو بعنوان مختلف، أو تدّعي
`clean` مع `missing` غير فارغ.

## العقد (Contract)

`GET /api/verify?address=<TON>&scope=wallet`
`Authorization: Bearer <VERIFY_SHARED_SECRET>`

```json
{
  "ok": true,
  "schema": "tonverify/v1",
  "scope": "wallet",
  "address": "0:779d…",
  "verdict": "unknown",
  "confidence": "none",
  "missing": ["aml"],
  "coverage": ["address", "account", "jetton_verification"],
  "checks": [
    {
      "id": "account",
      "status": "ok",
      "source": { "name": "tonapi.io", "url": "https://tonapi.io/v2/accounts/0:…", "fetched_at": 1765420000000, "kind": "provider" },
      "detail": { "status": "active", "is_wallet": true, "is_scam": false, "flags": [] }
    },
    { "id": "aml", "status": "unavailable", "source": null, "detail": { "reason": "no_aml_provider_configured" } }
  ],
  "facts": { "is_scam": false, "jetton_holdings": 3 },
  "as_of": 1765420000000,
  "cache": { "hit": false, "ttl_seconds": 300 }
}
```

أخطاء: `400 invalid_address` · `401 unauthorized` · `405` · `429 rate_limited` ·
`503 verify_not_configured` (بلا سر). **أعطال المزوّد لا تُنتج 5xx**: تظهر كـ
`status:"unavailable"` داخل الفحص ويصبح الحكم `unknown`.

## متغيرات البيئة

### جهة الخدمة (Vercel — المستودع الحالي)
| المتغير | إلزامي | الافتراضي | المعنى |
|---|---|---|---|
| `VERIFY_SHARED_SECRET` | **نعم** | — | بلا ضبطه تعيد الخدمة 503 (fail-closed) |
| `VERIFY_REQUIRE_AML` | لا | `true` | `false` = اقبل تغطية TonAPI وحدها |
| `VERIFY_TIMEOUT_MS` | لا | `2500` | مهلة كل استدعاء مزوّد |
| `VERIFY_CACHE_TTL_MS` | لا | `300000` | كاش داخل النسخة |
| `VERIFY_RATE_LIMIT_PER_MIN` | لا | `30` | حد لكل IP |
| `TONAPI_API_KEY` | لا | — | يرفع حدود tonapi.io |

### جهة البوت
| المتغير | إلزامي | الافتراضي | المعنى |
|---|---|---|---|
| `TON_VERIFY_ENABLED` | نعم | `false` | مفتاح التشغيل (معطّل افتراضياً) |
| `TON_VERIFY_URL` | نعم | — | الرابط الكامل: `https://<host>/api/verify` (https فقط) |
| `TON_VERIFY_SECRET` | نعم | — | نفس `VERIFY_SHARED_SECRET` |
| `TON_VERIFY_WALLET` / `TON_VERIFY_WALLETS` | لا | — | محفظة أو حتى 5 محافظ مفصولة بفواصل |
| `TON_VERIFY_TIMEOUT` | لا | `4` | مهلة الطلب بالثواني |
| `TON_VERIFY_CACHE_TTL` | لا | `300` | كاش الرد |
| `TON_VERIFY_STALE_TTL` | لا | `3600` | كم يُسمح بخدمة نسخة قديمة عند التعطل |
| `TON_VERIFY_MAX_FAILURES` / `TON_VERIFY_COOLDOWN` | لا | `3` / `600` | قاطع الدائرة |
| `TON_VERIFY_ALLOW_HTTP` | لا | `false` | للتطوير المحلي فقط |

## التركيب في `bot.py` (3 مواضع فقط)

```python
# 1) أعلى الملف، بعد الاستيرادات
from tonzero_verify import WalletVerifyClient
WALLET_VERIFY = WalletVerifyClient.from_env()

# 2) داخل check_token، قبل send_telegram للتنبيه فقط (وليس كل دورة)
wallet_lines = "\n".join(WALLET_VERIFY.summary_lines())

# 3) ألحِقها بالرسالة
risk_msg = f"...{wallet_lines}"
```

لماذا قبل الإرسال فقط؟ لأن `check_token` تعمل كل 45 ثانية لكل عملة، والفحص
يُستدعى مرة واحدة لكل محفظة كل 5 دقائق (كاش) وبمهلة قصوى 4 ثوانٍ. إن تعطّلت
الخدمة، يعيد العميل `unknown` فوراً أو نسخة قديمة معلَّمة، ولا يرمي استثناءً
ولا يوقف حلقة المراقبة.

لا توجد اليوم محفظة مرتبطة بالبوت؛ لذلك إما `TON_VERIFY_WALLET` في البيئة، أو
إضافة أمر `/wallet` يخزّن العنوان في `state.json` (خطوة لاحقة).

## تشغيل الخدمة

الملف `api/verify.js` في جذر المستودع، ويُخدم على Vercel مثل `api/notify.js`.
**ملاحظة نشر:** `netlify.toml` لا يفعّل Netlify Functions، لذلك `/api/*` يعمل
على نشر Vercel وليس على `market-tasks.com` الحالي. البوت يجب أن يشير إلى
`https://<vercel-host>/api/verify`.

## الاختبارات

```bash
# خدمة الـ API (Node، بلا شبكة)
node tests/verify.test.mjs            # 25 اختباراً
npm test                              # نفس الأمر

# عميل البوت (Python، بلا شبكة)
python3 integrations/ton_bot/tests/test_tonzero_verify.py   # 31 اختباراً
```

## الملفات المطلوب رفعها

| الملف | إلى أين | الدور |
|---|---|---|
| `api/verify.js` | **مستودع التداول الحالي** (جذر Vercel) | الخدمة |
| `tests/verify.test.mjs` | مستودع التداول — `tests/` | اختبارات الخدمة |
| `integrations/ton_bot/tonzero_verify.py` | **مستودع البوت** — الجذر | العميل |
| `integrations/ton_bot/tests/test_tonzero_verify.py` | مستودع البوت — `tests/` | اختبارات العميل |
| هذا الملف (`README.md`) | مستودع البوت — للتوثيق | مرجع العقد والضبط |

العميل stdlib فقط (لا `requests`)، فلا يضيف أي تبعية إلى `requirements.txt`.

## القيود المعروفة

- **لا AML/عقوبات** حتى يُهيَّأ مزوّد؛ `clean` غير قابل للوصول افتراضياً.
- `tonapi.io` هو مصدر بيانات ثالث؛ يرى عنوان المحفظة (بيانات عامة على السلسلة).
- الكاش في ذاكرة كل نسخة Vercel (قد تتعدد النسخ) — الكاش في البوت هو الفعّال.
- لا تُدعم إلا `scope=wallet`؛ فحص التوكنات يبقى في مسار `bot.py` الحالي.
