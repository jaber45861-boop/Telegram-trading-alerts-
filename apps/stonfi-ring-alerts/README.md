# منبّه STON.fi — stonfi-ring-alerts

تنبيهات سعر فورية على مدار الساعة (24/7) لعملات TON من **STON.fi** مع **رنين هاتف عاجل** (بدون أي تكامل مع Telegram).

- الواجهة: Vite + JavaScript عنيف (Vanilla) بواجهة عربية RTL متجاوبة + دعم PWA.
- الخلفية: Vercel Serverless Functions داخل `/api` (Node.js ESM).
- التخزين: Upstash Redis / Vercel KV عبر REST، مع بديل في الذاكرة للتطوير المحلي.
- التسليم: MacroDroid Webhook + ntfy (urgent) + Web Push (VAPID) + صفّارة داخل التطبيق (Web Audio).

---

## 1) المتطلبات

- Node.js 20+ و npm.
- حساب [Vercel](https://vercel.com).
- (موصى به) [Upstash Redis](https://console.upstash.com/redis) أو Vercel KV.
- جهاز أندرويد + تطبيق [MacroDroid](https://www.macrodroid.com/) و/أو [ntfy](https://ntfy.sh).

## 2) التثبيت

```bash
npm install
cp .env.example .env      # ثم املأ القيم
npm run dev               # تطوير محلي (الواجهة فقط؛ /api يحتاج vercel dev)
```

> للتطوير المحلي الكامل مع الدوال السحابية استخدم `npx vercel dev` (يتطلب `vercel` CLI وتسجيل دخول).

## 3) متغيرات البيئة

| المتغير | الوصف |
|---|---|
| `UPSTASH_REDIS_REST_URL` / `UPSTASH_REDIS_REST_TOKEN` | تخزين Upstash Redis (مفضّل) |
| `KV_REST_API_URL` / `KV_REST_API_TOKEN` | بديل Vercel KV عند غياب Upstash |
| `ADMIN_PIN` | رمز لإضافة/تعديل/حذف القواعد من الواجهة |
| `CRON_SECRET` | يحمي `/api/check-alerts` (يضيفه Vercel Cron تلقائيًا) |
| `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` / `VAPID_SUBJECT` | مفاتيح Web Push |
| `RING_ALERT_SECRET` | مشترك مع `RING_ALERT_SECRET` في ton-meme-trader — يحمي `/api/ring-ingest` (يُترك فارغًا لتعطيل الاستقبال) |

توليد مفاتيح VAPID:

```bash
npx web-push generate-vapid-keys
```

إذا لم تُضبط متغيرات التخزين، يعمل التطبيق بوضع **الذاكرة** (تظهر رسالة تحذير في الواجهة وتُفقد البيانات عند إعادة التشغيل).

### استقبال تنبيهات ton-meme-trader (اختياري)

وجّه `RING_ALERT_WEBHOOK` في مشروع ton-meme-trader إلى:

```
https://<your-ring-domain>/api/ring-ingest
```

مع تمرير نفس قيمة `RING_ALERT_SECRET` في المشروعين (ترويسة `x-ring-alert-secret`). رابط التنفيذ/التوقيع (`link`) يُحمَّل في حمولة الإشعار ويُفتح مباشرة من زر **«التوجه للتنفيذ»**.

## 4) النشر على Vercel

1. ارفع المستودع إلى GitHub.
2. استورد المشروع في Vercel.
3. أضف متغيرات البيئة أعلاه في **Project Settings → Environment Variables**.
4. Deploy. إعدادات `vercel.json` تضبط البناء وإعادة كتابة SPA مع الحفاظ على `/api/*`.

### الجدولة المجانية (cron-job.org)

بسبب قيود خطة Vercel المجانية (لا تسمح بمهام cron أقل من يوم)، **لا** يوجد `crons` في `vercel.json`. استخدم خدمة مجانية مثل [cron-job.org](https://cron-job.org) لاستدعاء:

```
https://<your-app>.vercel.app/api/check-alerts?secret=<CRON_SECRET>
```

كل دقيقة.

## 5) إعداد قنوات الرنين

### MacroDroid (رنين مستمر)
1. أنشئ ماكرو: Trigger = **Webhook Received**.
2. Action = **تشغيل نغمة رنين / منبه متواصل** (أو Media + Repeat).
3. انسخ رابط الـWebhook وضعه في تبويب «إعدادات الرنين».

### ntfy
1. ثبّت تطبيق ntfy واشترك في موضوع سري (مثل `stonfi-abc123`).
2. ضع اسم الموضوع في الإعدادات. الإشعارات تُرسل بأولوية `urgent` مع نغمة طويلة تتجاوز Do Not Disturb.

### Web Push
1. اضبط مفاتيح VAPID.
2. من الواجهة اضغط «تفعيل Web Push» واسمح بالإشعارات.

الإشعار المُستقبَل مثبّت (`requireInteraction: true`) ويعيد الرنين عند كل تنبيه من نفس الوسوم (`renotify: true`)، ويحمل زرّين:

- **التوجه للتنفيذ** — يوقف الرنين ويفتح رابط التنفيذ/التوقيع الموجود في حمولة التنبيه (روابط STON.fi أو رابط ton-meme-trader).
- **إغلاق الرنين** — يوقف الرنين ويغلق الإشعار.

## 6) الاستخدام

- **تبويب العملات والشروط:** ألصق عنوان العقد → «جلب السعر والرمز» → حدّد أعلى/أقل/صعود%/هبوط%/التهدئة → «حفظ» (يتطلب فتح الإدارة بـPIN).
- **تبويب إعدادات الرنين:** اضبط القنوات واختبر الرنين فورًا.
- **تبويب سجل التنبيهات:** آخر 50 تنبيهًا مع السعر الدقيق ونسبة الحركة وحالة التسليم.

## 7) الاختبارات والبناء

```bash
npm test        # 33 اختبارًا: كشف الصعود/الهبوط، الأهداف، التهدئة، تحليل STON.fi، حمولة الإشعار، ring-ingest
npm run build   # بناء الإنتاج إلى dist/
npm run lint    # فحص صياغة الدوال
```

## 8) البنية

```
api/
  _lib/        storage.js · stonfi.js · notify.js · alerts.js · http.js
  price.js             GET  /api/price?address=
  rules.js             GET/POST/DELETE /api/rules
  check-alerts.js      GET  /api/check-alerts?secret=
  test-alert.js        POST /api/test-alert
  push-subscribe.js    POST /api/push-subscribe
  vapid-public-key.js  GET  /api/vapid-public-key
src/           main.js · api-client.js · siren.js · push.js · styles.css
public/        manifest.webmanifest · sw.js · icons
tests/         alerts.test.mjs
```

## الترخيص

MIT.