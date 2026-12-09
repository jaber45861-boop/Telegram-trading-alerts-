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