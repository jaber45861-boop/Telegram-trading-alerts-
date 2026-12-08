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
git clone https://github.com/yourusername/Telegram-trading-alerts.git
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

## النشر المجاني على Render

1. ادفع الكود إلى GitHub
2. أنشئ خدمة **Web Service** جديدة على Render
3. اربط المستودع
4. إعدادات البناء:
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `python bot.py`
5. أضف متغيرات البيئة:
   - `BOT_TOKEN`
   - `CHAT_ID`
6. انشر! Render سيمنحك URL للصحة (Health Check) تلقائياً

## النشر المجاني على Railway

1. ادفع الكود إلى GitHub
2. أنشئ مشروع جديد على Railway من GitHub
3. أضف متغيرات البيئة:
   - `BOT_TOKEN`
   - `CHAT_ID`
   - `PORT` (سيتم تعيينه تلقائياً)
4. انشر!

## النشر على VPS

```bash
# على الخادم
git clone https://github.com/yourusername/Telegram-trading-alerts.git
cd Telegram-trading-alerts

# تثبيت المتطلبات
pip install -r requirements.txt

# إعداد متغيرات البيئة
cp .env.example .env
nano .env  # أضف التوكنات

# تشغيل في الخلفية باستخدام systemd أو screen/tmux
# باستخدام screen:
screen -S trading-bot
python bot.py
# اضغط Ctrl+A ثم D للفصل

# أو باستخدام systemd (موصى به للإنتاج):
sudo nano /etc/systemd/system/trading-bot.service
```

ملف systemd service:
```ini
[Unit]
Description=TON Trading Alerts Bot
After=network.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/home/ubuntu/Telegram-trading-alerts
Environment=PATH=/home/ubuntu/Telegram-trading-alerts/venv/bin
ExecStart=/home/ubuntu/Telegram-trading-alerts/venv/bin/python bot.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

ثم:
```bash
sudo systemctl daemon-reload
sudo systemctl enable trading-bot
sudo systemctl start trading-bot
sudo systemctl status trading-bot
```

## أوامر البوت

| الأمر | الوصف |
|--------|--------|
| `/start` أو `/help` | عرض حالة البوت والأوامر المتاحة |
| `/list` | عرض جميع العملات المراقبة مع السعر الحالي، القمة، و RSI والمستويات |
| `/add <name> <contract> <target_price> [drop_pct]` | إضافة عملة جديدة للمراقبة |
| `/remove <name>` | حذف عملة من المراقبة |
| `/reset <name>` | إعادة ضبط أعلى قمة مسجلة لعملة معينة (تنبيه RSI/الهدف) |
| `/setref <name> [price]` | تعيين سعر مرجعي وبدء مراقبة تراجع الشراء (إن لم يُحدد السعر يُستخدم سعر السوق الحالي) |
| `/buy <name> [price]` | تسجيل شراء يدوياً وتفعيل شرائح بيع متدرجة فوق سعر الشراء |
| `/sell <name> [price]` | تسجيل بيع يدوياً وتفعيل وضع انتظار التراجع (تكيّفي إذا الربح ≥ الحد) |
| `/levels <name>` | عرض وضع المستويات الحالي، المرجع، آخر صفقة، والشرائح |
| `/resetlevels <name>` | مسح حالة المستويات/آخر صفقة (بدون تغيير قمة RSI/الهدف) |

### مثال إضافة عملة:
```
/add MYTOKEN EQDVeLPpX51gUp-42otm3l0cqUkBsNHEt5Cbuy53CA3pkH76 0.001 5.0
```

## آلية العمل

### اختيار مجمع السيولة
البوت يستعلم `GET /networks/ton/tokens/{contract}/pools?page=1` ويختار **أول مجمع** (الأعلى سيولة) تلقائياً لضمان مطابقة السعر للشارت الحقيقي على GeckoTerminal.

### حساب RSI
- يسحب بيانات OHLCV لفريم 15 دقيقة (`aggregate=15`) من `GET /networks/ton/pools/{pool}/ohlcv/minute`
- يستخدم 19 شمعة (14 فترة + 5 احتياطية) لحساب RSI(14) بدقة
- الصيغة: `RSI = 100 - (100 / (1 + RS))` حيث `RS = متوسط المكاسب / متوسط الخسائر`

### شروط التنبيه
يتم إطلاق تنبيه بيع فوري عند تحقق **أحد** الشرطين:

1. **تشبع شراء + بداية انعكاس**: `RSI >= 70` **و** تراجع السعر من القمة المسجلة ≥ `trailing_drop_pct` (افتراضياً 4%)
2. **تحقيق الهدف**: السعر الحالي ≥ `target_sell_price`

### إدارة الحالة
- `peak_price`: أعلى سعر وصله التوكن أثناء الصعود (يتم تحديثه ديناميكياً)
- `last_alert_time`: وقت آخر تنبيه (لتنفيذ فترة التهدئة 10 دقائق)
- `pool`: عنوان مجمع السيولة الحالي (يتم تحديثه عند تغير السيولة)

بعد إطلاق التنبيه، يتم **إعادة ضبط القمة** للسعر الحالي لبدء دورة مراقبة جديدة.

### المستويات المتدرجة / التكيّفية (Tiered / Adaptive Levels)

هذه الطبقة **إضافية** ولا تعطل حواجز البيع الحالية (RSI/الهدف + cooldown).

- **مرجع السعر**: يتم تعيينه عبر `/setref` أو تلقائياً عند تسجيل شراء/بيع.
- **وضع انتظار الشراء (`watch_buy`)**: عند انخفاض السعر بنسبة `-X%` من المرجع يتم إرسال تنبيه شراء وتسجيل شراء تلقائياً (أو يدوياً عبر `/buy`) ثم تفعيل شرائح البيع.
- **وضع انتظار البيع (`watch_sell`)**: بعد تسجيل شراء، يتم مراقبة شرائح بيع متدرجة `+X%` فوق سعر الشراء. كل شريحة مستقلة ولها تهدئة خاصة بها (لا تتكرر نفس الشريحة خلال `TIER_COOLDOWN_PERIOD`).
- **التكيّف بعد ربح**: إذا تم تسجيل بيع (يدوي أو شريحة) بربح >= `PULLBACK_AFTER_PROFIT_PCT_DEFAULT` (افتراضي 5%)، يتم ضبط المستوى التالي تلقائياً إلى تراجع `POST_SELL_PULLBACK_PCT_DEFAULT` (افتراضي -1%) أسفل سعر البيع لتجنب المطاردة بعد القفزة.
- **الاستمرارية**: تُحفظ حالة آخر صفقة/المستوى النشط/الشرائح المُفعّلة في `state.json` وتُستعاد تلقائياً بعد إعادة التشغيل.

الإعدادات الافتراضية (قابلة للتعديل في `config.py` أو عبر متغيرات البيئة):
- `BUY_DIP_PCTS` (افتراضي `1.0,2.0`)
- `SELL_TIER_PCTS` (افتراضي `1.0,2.0,3.0,5.0,8.0,12.0,15.0,20.0`)
- `POST_SELL_PULLBACK_PCT` (افتراضي `1.0`)
- `PULLBACK_AFTER_PROFIT_PCT` (افتراضي `5.0`)
- `SHARP_DROP_PCT` (افتراضي `15.0`) عتبة الهبوط الحاد
- `TIER_COOLDOWN_PERIOD` (افتراضي = `COOLDOWN_PERIOD`)
- `MIN_LIQUIDITY_USD` (افتراضي `500`) لاستبعاد المجمعات ضعيفة السيولة
- `PRICE_IMPACT_REF_USD` (افتراضي `100`) حجم مرجعي لتقدير التأثير السعري

### مقارنة المجمعات والمنصة الأفضل
- يجلب البوت أحواض التوكن من GeckoTerminal ويقارن السعر/السيولة/التأثير السعري التقريبي.
- يستبعد الأحواض ضعيفة السيولة جداً (حسب `MIN_LIQUIDITY_USD`).
- يختار أفضل مجمع للتنفيذ ويولّد رابط Swap مباشر (STON.fi / DeDust / رابط GeckoTerminal كاحتياط).

### تحليل الهبوط الحاد
- عند تجاوز هبوط السعر من القمة عتبة `SHARP_DROP_PCT` يتم إرفاق تحليل مخاطر.
- يقارن السيولة الحالية مع آخر سيولة مسجلة في `state.json` لرصد سحب سيولة محتمل.
- يضيف ملخص تركّز الحاملين/كبار الملاك وحركة محفظة admin/المُصدر (إن توفرت) مع تنبيه صريح: **الاستنتاج تقديري وليس تأكيداً قاطعاً**.

## هيكل الملفات

```
Telegram-trading-alerts/
├── bot.py           # الملف الرئيسي: البوت + حلقة المراقبة + Flask
├── config.py        # الإعدادات ومتغيرات البيئة
├── storage.py       # حفظ/قراءة التوكنات والحالة من JSON
├── requirements.txt # المتطلبات
├── .env.example     # نموذج متغيرات البيئة
├── tokens.json      # قائمة العملات المراقبة (ينشأ تلقائياً)
├── state.json       # حالة المراقبة (قمة، وقت آخر تنبيه) (ينشأ تلقائياً)
└── README.md        # هذا الملف
```

## العملات الافتراضية

البوت يأتي مع عملتين مُعدتين مسبقاً في `tokens.json`:

| الاسم | العقد | الهدف | التراجع |
|-------|--------|-------|---------|
| VICX | `EQDVeLPpX51gUp-42otm3l0cqUkBsNHEt5Cbuy53CA3pkH76` | $0.00075 | 4% |
| FISH | `EQATcUc69sGSCCMSadsVUKdGwM1BMKS-HKCWGPk60xZGg1bP` | $0.0000000025 | 4% |

## استكشاف الأخطاء

### البوت لا يرسل رسائل
- تأكد من صحة `BOT_TOKEN` و `CHAT_ID`
- تأكد من أن البوت مضاف للمجموعة (إذا كان CHAT_ID مجموعة)
- تحقق من السجلات (logs) للأخطاء

### خطأ في جلب بيانات GeckoTerminal
- API عام له حد معدل (Rate Limit) - البوت يفحص كل 45 ثانية وهو آمن
- تأكد من اتصال الإنترنت بالخادم

### النشر على Render يتوقف
- تأكد من أن `PORT` مضاف في متغيرات البيئة
- Flask يعمل على `0.0.0.0:$PORT` لاجتياز فحوصات الصحة

## الترخيص

MIT License - حر للاستخدام والتعديل.

## المساهمة

مرحباً بالمساهمات! يرجى فتح Issue أو Pull Request.

---

**⚠️ تنبيه مهم**: هذا البوت لأغراض إعلامية فقط. لا يشكل نصيحة مالية. التداول في العملات الرقمية ينطوي على مخاطر عالية. استخدم بمسؤولية.