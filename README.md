---
title: TON Trading Alerts Bot
emoji: 🚀
colorFrom: blue
colorTo: green
sdk: gradio
sdk_version: 6.33.0
app_file: app.py
pinned: false
---

# TON Trading Alerts Bot

بوت تيليجرام احترافي لمراقبة مجمعات السيولة على شبكة TON عبر GeckoTerminal API، يرسل تنبيهات فورية عند وصول التوكنات إلى مرحلة تشبع الشراء وبداية الانعكاس من القمة، أو عند تحقيق السعر المستهدف.

## المميزات

- 🔍 **مراقبة دقيقة**: يستخدم نقطة نهاية GeckoTerminal الرسمية لأحدث الأسعار وبيانات الشموع
- 📊 **مؤشر RSI (14) على فريم 15 دقيقة**: حساب دقيق باستخدام بيانات OHLCV الحقيقية
- 🏔 **تتبع القمة المتحركة (Trailing Peak)**: يسجل أعلى سعر ويطلق تنبيه عند التراجع بنسبة محددة
- 🎯 **تنبيهات مزدوجة**: تشبع شراء + بداية انعكاس، أو وصول السعر للهدف
- ❄️ **فترة تهدئة (Cooldown)**: 10 دقائق لمنع تكرار الإشعارات
- 💾 **تخزين دائم**: حفظ حالة المراقبة في JSON لضمان عدم ضياع البيانات عند إعادة التشغيل
- 🌐 **خادم صحة (Health Check)**: Flask مدمج للنشر المجاني على Render/Railway
- 🤖 **أوامر تيليجرام تفاعلية**: إضافة/حذف/عرض/إعادة تعيين العملات من داخل المحادثة

## المتطلبات

- Python 3.10+
- توكن بوت تيليجرام (من @BotFather)
- معرف المحادثة (Chat ID)

## التثبيت المحلي

```bash
# استنساخ المستودع
git clone [https://github.com/yourusername/Telegram-trading-alerts.git](https://github.com/yourusername/Telegram-trading-alerts.git)
cd Telegram-trading-alerts

# إنشاء بيئة افتراضية
python -m venv venv
source venv/bin/activate  # Linux/Mac
# venv\Scripts\activate  # Windows

# تثبيت المتطلبات
pip install -r requirements.txt

# نسخ ملف البيئة وتعديله
cp .env.example .env
# قم بتعديل .env وأضف BOT_TOKEN و CHAT_ID

# تشغيل البوت
python bot.py

```

## 🔐 فحص سلامة المحفظة المرتبطة (tonzero_verify)

وحدة معزولة `tonzero_verify.py` تفحص حالة/سلامة المحفظة المرتبطة عبر خدمة
`tonzero_verify` الخاصة بك، وتُعرض النتيجة بأمر `/verify` داخل البوت (وكذلك
تنبيه واحد عند الانتقال إلى حالة مخاطر من خلفية المراقبة).

### المتغيرات (كلها اختيارية — الميزة مغلقة افتراضيًا)

| المتغير | الوصف |
|---|---|
| `TON_VERIFY_ENABLED` | `1` / `true` / `yes` لتفعيل الميزة |
| `TON_VERIFY_URL` | نقطة نهاية الخدمة — قد تحتوي على placeholder حرفي `{wallet}`، وإلا يُرسل المحفظة كمعامل `wallet` |
| `TON_VERIFY_SECRET` | رمز مصادقة اختياري → يُرسل فقط في ترويسة `Authorization: Bearer` (لا يظهر أبدًا في الرسائل/السجلات) |
| `TON_VERIFY_WALLET` | عنوان محفظة واحدة، و/أو |
| `TON_VERIFY_WALLETS` | قائمة محفظات مفصولة بفواصل (الحد الأقصى 10) |

### قواعد الأمان

- **لا يعطّل أبدًا:** كل الاستدعاءات داخل `try/except` مزدوج (الوحدة + نقطة
  الربط في `bot.py`) — خطأ/مهلة/تعطّل الخدمة لا يوقف حلقة المراقبة أو
  التنبيهات أو الأوامر.
- **لا حكم براءة تام:** عبارة «سليم» المؤهلة تظهر فقط عند وجود `trusted=true`
  أو مصدر AML موثوق؛ وإلا تُعرض «لا توجد إشارات مخاطر ظاهرة … هذا ليس حكم
  براءة».
- الميزة **مغلقة افتراضيًا**؛ وحدة غير مرفوعة (`tonzero_verify.py` مفقودة)
  → تحذير في السجل والبوت يستمر بالعمل.

### شكل الاستجابة المتوقع (المحلل يتسامح مع الأسماء البديلة)

```json
{"wallet": "EQ...", "verdict": "clean|risk|unknown", "source": "...",
 "trusted": true, "risk_score": 12, "details": "..."}
```

بدائل مقبولة: `status|result|risk_level` → verdict، `provider|aml_source` →
source، `score` → risk_score، `message|reason` → details (ويُقبل مصفوفة JSON
يُؤخذ أول عنصر منها).

### الاختبارات

```bash
python tests/test_tonzero_verify.py
```
