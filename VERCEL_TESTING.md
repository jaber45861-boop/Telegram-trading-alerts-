# مسار الاختبار المعزول على Vercel (مؤقت)

هذا الدليل يشرح كيف تختبر أوامر البوت على Vercel **دون 409 Conflict** و**دون المساس** بتصميم
`app.py` / `bot.py` الدائم المخصص لمنصة Hugging Face Space (polling + حلقة مراقبة مستمرة).

## البنية

| الملف | المنصة | الدور |
|---|---|---|
| `app.py` | Hugging Face Space | يشغّل polling + المراقبة عند الاستيراد (حارس أحادي + إزالة webhook + تهدئة 409) |
| `bot.py` | كلاهما | كل الدوال والمعالجات (لم تُحذف أي دالة، وأُضيفت الناقصة) |
| `api/webhook.py` | Vercel فقط | يستورد معالجات `bot.py` ويستقبل Updates عبر Webhook — **بدون polling وبدون حلقة مراقبة** |
| `vercel.json` | Vercel فقط | `"framework": null` لتفعيل ملفات `/api` كدوال مستقلة |

نقاط عزل مهمة:

- `api/webhook.py` **لا يستورد `app.py` إطلاقاً** (استيراد `app.py` هو ما يشغّل polling) —
  وتم التحقق من ذلك في الاختبارات (`no app.py import`).
- على Vercel تُوجَّه ملفات التخزين إلى `/tmp` (`STORAGE_FILE`, `STATE_FILE`) لأن نظام الملفات
  للحزم للقراءة فقط — **بيانات الاختبار على Vercel مؤقتة** (تختفي مع الحجم البارد).
- المعالجات تعمل **متزامنة** داخل Webhook (`threaded=False`) حتى تُرسل الردود قبل انتهاء الطلب.

## خطوات النشر والاختبار

### 1) النشر على Vercel

1. ادفع الفرع إلى GitHub ثم استورد المستودع في Vercel
   (أو: `vercel --prod` من الطرفية عبر Vercel CLI).
2. `vercel.json` يفرض `"framework": null` — تأكد في
   **Project → Settings → Build and Development Settings → Framework Preset** أنه **Other**.
3. أضف متغيرات البيئة في **Project → Settings → Environment Variables** ثم أعد النشر:
   - `BOT_TOKEN` — نفس توكن البوت (إلزامي)
   - `CHAT_ID` — نفس معرف المحادثة (إلزامي — بدونه لن يرد البوت على أحد)
   - `TELEGRAM_WEBHOOK_SECRET` — نص عشوائي قوي (موصى به): يُتحقق منه في كل طلب
   - `TONAPI_API_KEY` — اختياري (حد أعلى لطلبات بيانات الملاك)

### 4) أوقف Hugging Face Space مؤقتاً (مهم)

توكن واحد = مستهلك واحد فقط. قبل تفعيل الـ Webhook:

- أوقف/أوقف مؤقتاً الـ Space (**Settings → Pause**)، وإلا سيحدث ازدحام:
  أثناء نشاط الـ Webhook سيحصل الـ Space على 409، وإذا أعاد الـ Space تشغيل نفسه
  فسيحذف الـ Webhook الخاص بـ Vercel (`remove_webhook` عند إقلاعه).

### 5) اربط Webhook على تيليجرام (من الطرفية)

```bash
# استبدل القيم:
TOKEN="123456789:YOUR_BOT_TOKEN"
DOMAIN="https://<your-project>.vercel.app"
SECRET="your-random-secret"          # نفس TELEGRAM_WEBHOOK_SECRET في Vercel

# تسجيل الـ webhook:
curl "https://api.telegram.org/bot${TOKEN}/setWebhook" \
  -d "url=${DOMAIN}/api/webhook" \
  -d "secret_token=${SECRET}"

# التحقق (يجب أن يظهر الـ URL و pending_update_count = 0):
curl "https://api.telegram.org/bot${TOKEN}/getWebhookInfo"
```

### 6) الاختبار من الطرفية

**أ — حالة الخدمة:**

```bash
curl "https://<your-project>.vercel.app/api/webhook"
# → {"ok":true,"service":"telegram-webhook-isolated","bot_configured":true,...}
```

**ب — محاكاة Update مباشرة من الطرفية (بدون تيليجرام):**

```bash
curl -X POST "https://<your-project>.vercel.app/api/webhook" \
  -H "Content-Type: application/json" \
  -H "X-Telegram-Bot-Api-Secret-Token: ${SECRET}" \
  -d '{
    "update_id": 100001,
    "message": {
      "message_id": 1,
      "date": 1765000000,
      "chat": {"id": YOUR_CHAT_ID, "type": "private"},
      "from": {"id": YOUR_CHAT_ID, "is_bot": false, "first_name": "Test"},
      "text": "/start"
    }
  }'
```

- غيّر `YOUR_CHAT_ID` بمعرّح محادثتك (يجب أن يطابق `CHAT_ID` وإلا تجاهله البوت).
- بدّل `"text"` لاختبار أي أمر: `/list`، `/add MYTOKEN EQ... 0.001`، `/levels MYTOKEN`…
- أو أرسل نصاً زرّياً مثل `"➕ إضافة عملة"` لاختبار تدفّق الأزرار.
- استجابة `{"ok":true}` تعني أن التحديث نُفّذ (رد البوت يصل إلى تيليجرام فعلياً).

**ج — من تيليجرام نفسه:** افتح البوت وأرسل `/start` أو استخدم الأزرار، ثم راقب سجلات
Vercel (**Logs** في لوحة المشروع أو `vercel logs`).

### 7) سجلات مفيدة

- `vercel-webhook - INFO - ... "POST /api/webhook HTTP/1.1" 200` ← طلب سليم.
- `403` ← هيدر السر غير صحيح (تحقق من `SECRET`).
- أخطاء المعالجات تظهر كـ `Update processing failed` — الطلب يبقى 200 حتى لا يعيد
  تيليجرام الإرسال.

## العودة إلى Hugging Face Space (polling + المراقبة)

عند انتهاء الاختبار:

```bash
# 1) احذف الـ webhook مع تجاهل التحديثات المعلّقة:
curl "https://api.telegram.org/bot${TOKEN}/deleteWebhook?drop_pending_updates=true"

# 2) تأكيد الحذف:
curl "https://api.telegram.org/bot${TOKEN}/getWebhookInfo"
# → "url": "" و لا يوجد webhook نشط
```

ثم:

3. أعد تشغيل/تشغيل الـ Space (**Resume/Restart**).
4. `app.py` عند الاستيراد يقوم تلقائياً بـ:
   - إزالة أي webhook أولاً (مع 3 محاولات) — `Telegram webhook removed (drop_pending_updates=True)`
   - تثبيت حارس `ConflictCooldownHandler` (انتظار 10 ثوانٍ عند 409 قبل إعادة المحاولة)
   - بدء المراقة — `Monitoring loop started` / `Background monitoring started`
   - بدء البولينج — `Starting TeleBot infinity_polling (single guarded instance)`
5. تحقق من السجلات: **لا** يظهر خطأ 409 بعد الإقلاع (يظهر فقط عند تداخل قصير فيعيد المحاولة بعد 10 ثوانٍ تلقائياً).
6. (اختياري) احذف مشروع Vercel أو أوقفه — حتى بدون حذفه، لن يستقبل أي شيء بعد
   `deleteWebhook`، لكن حذف الـ Webhook كافٍ لضمان عدم تعارضه مستقبلاً.

## ملاحظات

- لا تشغّل الـ Space أثناء نشاط الـ Webhook، ولا تسجّل Webhook أثناء تشغيل الـ Space.
- اختبارات الاختبار غير المتصلة بالشبكة تُنفَّذ عبر:
  `python /tmp/test_bot.py`, `/tmp/test_webhook.py`, `/tmp/test_app.py` (تستعمل HTTP وهمياً).
- دوال المراقبة المستمرة (`monitoring_loop`) **لا تعمل على Vercel** عمداً (بيئة serverless
  قصيرة العمر) — اختبار وظائف المراقبة عبر الأوامر (`/levels`، التنبيهات تُحاكى عبر
  `check_token`) أو على HF مباشرة.

## نقطة `/api/verify` (api/verify.js)

endpoint serverless منفصل (Node.js) يعيد **دائمًا JSON** (`Content-Type:
application/json`) ولا يعيد HTML أبدًا — مصمم للاستدعاء كخدمة فحص محفظة
اختيارية من البوت أو من أي عميل خارجي.

| المتغير | الوصف |
|---|---|
| `TON_VERIFY_WALLET` / `TON_VERIFY_WALLETS` | مصدر المحفظة من البيئة (أو عبر `?wallet=` أو جسم POST) |
| `VERIFY_SHARED_SECRET` | اختياري — إذا ضُبط واجب إرسال القيمة نفسها في `x-verify-secret` أو `Authorization: Bearer` أو `?secret=`/`?token=` أو جسم الطلب (مقارنة آمنة زمنيًا؛ الخطأ → **401** JSON) |

- **الطرق:** `GET` و`POST` فقط (غيرها → `405` JSON).
- **شكل الرد دائمًا:** `{ status, ok, wallet, verdict, message }` — نجاح
  GET/POST عبر `res.status(200).json(...)`؛ مع المحفظة → `verdict: "verified"`،
  بدونها → `verdict: "ok"` (صحة الخدمة).
- **عزل `/api/*` عن أي SPA rewrite:** `vercel.json` **لا يحتوي أي**
  `rewrites`/`routes` إطلاقًا (لا يوجد SPA في هذا المشروع)، وVercel يطابق
  ملفات `/api/*` من الـ filesystem **قبل** مرحلة الـ rewrites — فلا يمكن
  أي قاعدة fallback اعتراضها. إن أضفت rewrite مستقبلاً استبعد `/api/` صراحةً:
  `{"source": "/((?!api/).*)", "destination": "/index.html"}`.
- **الاختبار:** `node tests/test_verify_api.js` (Mock + جولة HTTP حقيقية
  عبر Node http — بلا شبكة).
