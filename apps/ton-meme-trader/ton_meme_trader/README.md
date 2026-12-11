# TON Meme Trader

منصة ويب عربية، اتجاه النص من اليمين إلى اليسار (RTL)، لإطلاع المستخدمين على أسواق العملات الميم على شبكة TON، مع رصد الأسعار ورسم الشموع وتحليل السوق.

المصدر المعتمد الوحيد هو مجلد `webapp/`. الملفات الموجودة خارجه (مثل الأرشيفات، قواعد البيانات المحلية، أو نسخ احتياطية) ليست جزءًا من المصدر المعتمد ولا ترفع إلى المستودع.

## مزايا

- الصفحة الرئيسية: ملخص السوق حي من GeckoTerminal، وقائمة العملات الرائجة.
- استكشاف: بحث عن عنوان عقد عبر DexScreener.
- صفحة العملة: رسم شموع من GeckoTerminal ومؤشرات (EMA9 / EMA21 / RSI / MACD / Bollinger).
- التداول: عرض سعر quote حي من STON.fi، مع عرض Router وProxy، بدون تنفيذ معاملات حقيقية (التداول معطّل حاليًا).
- المتابعة: حفظ وإزالةCoins من قائمة المتابعة محليًا.
- ربط محفظة TON (TON Connect) للاستخدام المستقبلي، غير مطلوب للتصفح.

## البنية

```
TON-Meme-Trader/
└── webapp/
    ├── index.html
    ├── package.json
    ├── package-lock.json
    ├── public/
    │   ├── icon-180.png
    │   ├── privacy.html
    │   ├── terms.html
    │   └── tonconnect-manifest.json
    ├── src/
    │   ├── main.js
    │   ├── polyfill.js
    │   ├── style.css
    │   ├── chart.js
    │   ├── indicators.js
    │   ├── lib/
    │   │   ├── api.js
    │   │   ├── components.js
    │   │   ├── format.js
    │   │   ├── store.js
    │   │   ├── trade.js
    │   │   ├── ui.js
    │   │   └── wallet.js
    │   └── views/
    │       ├── explore.js
    │       ├── market.js
    │       ├── token.js
    │       ├── trade.js
    │       └── watchlist.js
    └── tests/
        ├── browser.mjs
        ├── smoke.mjs
        └── screenshots/
```

## المتطلبات

- Node.js 18 أو أعلى.
- تعريف `npm` و `npm ci`.

## التثبيت

من جذر المستودع:

```bash
cd webapp
npm ci
```

## التشغيل المحلي

لتشغيل خادم التطوير:

```bash
npm run dev
```

للتطوير بدون إعادة بناء تلقائي، أو للتحقق من الناتج الثابت، استخدم:

```bash
npm run build
npm run preview
```

## البناء

```bash
npm run build
```

الناتج يخرج إلى `webapp/dist/`. لا ترفع مجلد `dist/` إلى المستودع لأنه ناتج قابل لإعادة الإنشاء.

### ربط لوحة الوكيل بمحرك TON ZERO

عنوان الخدمة يُضبط وقت البناء عبر `VITE_TON_ZERO_API` (إعداد عام، لا أسرار):

```bash
VITE_TON_ZERO_API=/tz-api npm run build      # مسار على نفس الأصل عبر وكيل Netlify (الافتراضي في netlify.toml)
VITE_TON_ZERO_API=https://zero.example.com npm run build   # عنوان مطلق عند توفّر HTTPS للمحرك
```

صفحة `https://` لا تستطيع استدعاء خدمة `http://` (mixed content)؛ لذلك يستخدم `netlify.toml`
مسار `/tz-api` مع وكيل إلى المحرك. لا تُخزَّن أي أسرار في الواجهة: الجلسة كوكي `HttpOnly`
يصدرها الخادم، ورمز CSRF يُقرأ من كوكي `tz_csrf`. تعرض اللوحة حالة الاتصال والقاعدة
والاستراتيجيات كما يعيدها الخادم، وتشرح حالة الحجب إن حُجب الطلب.

### التداول الآلي ووضع التنفيذ

لوحة `#/bot` تشغّل محرّكًا محليًّا يقرأ شموع GeckoTerminal كل دقيقة، ويقيّم استراتيجية
(تقاطع EMA 9/21، RSI 14، أو سعر دخول مستهدف) مع وقف خسارة وجني أرباح، ثم ينفّذ.

الوضع الورقي هو الافتراضي: تُسجّل الصفقات والمراكز في `localStorage` بلا محفظة ولا توقيع.
لا يمرّ أي إرسال حقيقي إلا بثلاثة شروط معًا: `VITE_EXECUTION_ENABLED=true` وقت البناء،
تفعيل «الوضع المباشر» بتأكيد صريح في اللوحة، ومحفظة TON على Mainnet. عندها فقط تُبنى
معاملة STON.fi الرسمية وتُرسل عبر `tonConnect.sendTransaction` ليوافق عليها المستخدم
من محفظته؛ التطبيق لا يخزّن أي مفتاح.

```bash
VITE_EXECUTION_ENABLED=true npm run build   # يفتح خيار الوضع المباشر (يبقى ورقياً حتى التأكيد)
npm run build                              # بلا المتغير: ورقي بالكامل
```

## الاختبار

اختبار سريع (smoke):

```bash
npm test
```

اختبار المتصفح الآلي (يبني ثم يشغّل Playwright على نسخة dist):

```bash
npm run test:browser
```

## الخدمات الخارجية

- GeckoTerminal — أسعار السوق، العملات الرائجة، والشموع.
- DexScreener — بحث عن العناوين.
- STON.fi — عرض السعر (quote) والـ Router/Proxy.
- stonfi-ring-alerts (اختياري) — عبر `RING_ALERT_WEBHOOK` + `RING_ALERT_SECRET`: يُرسَل POST لكل إشارة BUY/SELL/SIGN_REQUEST ويشمل `url`/`link` لرابط التنفيذ/التوقيع.

التطبيق لا يجمع أو يخزن بيانات حساسة على الخادم؛ كل invoke يحدث من متصفح المستخدم.

## التداول الحقيقي

التداول الحقيقي **معطّل الآن**. التطبيق يعرض فقط quote وسعر ومسارات construction بدون إرسال المعاملات أو التوقيع. لإعادة تفعيل التنفيذ الفعلي، راجع إعدادات `webapp/src/lib/trade.js` و `webapp/src/lib/wallet.js` قبل النشر، وتأكد من تعريف مجال حقيقي في `webapp/public/tonconnect-manifest.json`.

## توثيق الملفات

للتحقق منintegrity الملفات، شغّل:

```bash
sha256sum -c MANIFEST.sha256
```

ملف `MANIFEST.sha256` هو قائمة بصمات لمصدر `webapp/` فقط. إذا غَيّرت أي ملف فيه، أعد توليد البصمات من `webapp/`.

## إصدار

دون إصدار رسمي حتى إعادة التفعيل والمراجعة النهائية.
