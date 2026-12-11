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

## 🔐 فحص سلامة المحفظة المرتبطة (tonverify/v1)

الخدمة والعميل مadopted رسمياً من مشروع TON-Meme-Trader
(`integrations/ton_bot`) — العقد الكامل في **`WALLET_VERIFY.md`**:

- الخدمة: `api/verify.js` (جذر) — تحقق TEP-64 محلي + tonapi.io + خانة AML،
  حكم `clean|caution|high_risk|unknown` مع مصدر لكل فحص، السر **إلزامي**
  (بلا `VERIFY_SHARED_SECRET` تعيد `503`).
- العميل: `tonzero_verify.py` — `WalletVerifyClient` (stdlib فقط): كاش 5 دقائق،
  قاطع دائرة، نسخة قديمة معلَّمة، لا يرفع استثناءً أبدًا، ويرفض أي رد بلا
  `schema`/مصادر. لا براءة بلا مصدر AML موثوق.
- يُعرض بأمر `/verify`، ويُلحق برسائل التنبيه عبر `summary_lines()`، وفحص خلفي
  كل 15 دقيقة يُنبّه عند `high_risk` فقط.

| المتغير | الوصف |
|---|---|
| `TON_VERIFY_ENABLED` | `1` لتفعيل الميزة (معطّل افتراضيًا) |
| `TON_VERIFY_URL` | الرابط الكامل `https://<host>/api/verify` (https فقط) |
| `TON_VERIFY_SECRET` | نفس قيمة `VERIFY_SHARED_SECRET` في الخدمة |
| `TON_VERIFY_WALLET` / `TON_VERIFY_WALLETS` | محفظة أو حتى 5 محافظ بفواصل |
| `TON_VERIFY_TIMEOUT` | مهلة الطلب بالثواني (افتراضي 4) |
| `TON_VERIFY_CACHE_TTL` / `TON_VERIFY_STALE_TTL` | كاش الرد / سماحية النسخة القديمة (300 / 3600) |
| `TON_VERIFY_MAX_FAILURES` / `TON_VERIFY_COOLDOWN` | قاطع الدائرة (3 / 600) | 
| `TON_VERIFY_ALLOW_HTTP` | `1` للتطوير المحلي فقط |

### الاختبارات

```bash
python3 tests/test_tonzero_verify.py   # عميل WalletVerifyClient (31)
node tests/verify.test.mjs             # الخدمة tonverify/v1 (25)
```
 
