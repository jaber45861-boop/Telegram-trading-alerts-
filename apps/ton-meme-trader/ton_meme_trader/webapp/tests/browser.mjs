/*
 * اختبار متصفح آلي (Playwright) لواجهة TON Meme Trader.
 * يشغّل نسخة البناء من dist/ على خادم محلي مؤقت، ثم يتحقق من:
 *   - الصفحة الرئيسية (RTL، عنوان عربي، ملخص السوق، العملات الرائجة)
 *   - البحث على DexScreener وفتح نتيجة
 *   - صفحة العملة والرسم الفني (شموع مرسومة فعلياً، مؤشرات، فواصل زمنية)
 *   - قائمة المتابعة
 *   - صفحة التداول (عرض السعر + تعطيل التنفيذ)
 *   - التجاوب على مقاس هاتف دون تمرير أفقي
 *   - عدم وجود أخطاء JavaScript في الصفحة
 *
 * التشغيل: npm run test:browser  (يبني ثم يشغّل الاختبار)
 */
import { createServer } from "node:http";
import { existsSync } from "node:fs";
import { mkdir, readFile } from "node:fs/promises";
import { dirname, extname, join, normalize, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "../dist");
const SHOTS = resolve(dirname(fileURLToPath(import.meta.url)), "screenshots");
const TOKEN = "EQAvlWFDxGF2lXm67y4yzC17wYKD9A0guwPkMs1gOsM__NOT";
const TIMEOUT = 30_000;

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".woff2": "font/woff2",
  ".ico": "image/x-icon",
};

if (!existsSync(join(ROOT, "index.html"))) {
  console.error("✗ لم يُعثر على dist/index.html — شغّل npm run build أولاً.");
  process.exit(1);
}

function startStaticServer() {
  const server = createServer(async (req, res) => {
    try {
      const pathname = decodeURIComponent(new URL(req.url, "http://localhost").pathname);
      let filePath = normalize(join(ROOT, pathname));
      if (!filePath.startsWith(ROOT + sep) && filePath !== ROOT) {
        res.writeHead(403).end("forbidden");
        return;
      }
      if (!existsSync(filePath) || pathname.endsWith("/")) filePath = join(ROOT, "index.html");
      const body = await readFile(filePath);
      res.writeHead(200, {
        "content-type": MIME[extname(filePath)] || "application/octet-stream",
        "cache-control": "no-store",
      });
      res.end(body);
    } catch {
      res.writeHead(404).end("not found");
    }
  });
  return new Promise((done, fail) => {
    server.once("error", fail);
    server.listen(0, "127.0.0.1", () => done({ server, port: server.address().port }));
  });
}

const results = [];
let current = "";

function step(name) {
  current = name;
  process.stdout.write(`\n▸ ${name}\n`);
}

function check(condition, message) {
  if (!condition) throw new Error(message);
  console.log(`  ✓ ${message}`);
}

async function test(name, fn) {
  step(name);
  try {
    await fn();
    results.push({ name, ok: true });
  } catch (error) {
    console.log(`  ✗ ${error.message}`);
    results.push({ name, ok: false, error: error.message });
  }
}

function attachErrorLog(page, sink) {
  page.on("pageerror", (error) => sink.pageErrors.push(String(error?.stack || error)));
  page.on("console", (message) => {
    if (message.type() !== "error") return;
    const text = message.text();
    /* أخطاء الشبكة/CORS/حد الطلبات تُسجّل كتحذيرات: الواجهة تعرضها للمستخدم ولا تكسر الصفحة. */
    if (/^Failed to load resource/i.test(text) || /CORS policy|Failed to fetch|ERR_(FAILED|NETWORK)/i.test(text)) {
      sink.resourceErrors.push(text);
    } else {
      sink.consoleErrors.push(text);
    }
  });
}

async function retry(attempts, fn, delay = 2500) {
  let last;
  for (let i = 0; i < attempts; i += 1) {
    try {
      return await fn();
    } catch (error) {
      last = error;
      if (i < attempts - 1) await new Promise((done) => setTimeout(done, delay));
    }
  }
  throw last;
}

/* انتظار حتى يرضي تعبير الصفحة الشرط، مع رسالة فشل واضحة. */
async function waitFor(page, expression, { timeout = TIMEOUT, message, arg } = {}) {
  try {
    await page.waitForFunction(expression, arg, { timeout });
  } catch {
    throw new Error(message || `انتهت المهلة قبل تحقق الشرط: ${expression}`);
  }
}

const { server, port } = await startStaticServer();
const base = `http://127.0.0.1:${port}`;
await mkdir(SHOTS, { recursive: true });

const browser = await chromium.launch();
const desktop = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "ar" });
const page = await desktop.newPage();
const errors = { pageErrors: [], consoleErrors: [], resourceErrors: [] };
attachErrorLog(page, errors);

try {
  await test("الصفحة الرئيسية: عربية، RTL، وبيانات سوق حية", async () => {
    await page.goto(`${base}/`, { waitUntil: "domcontentloaded" });
    check((await page.title()).includes("TON"), `عنوان الصفحة: ${await page.title()}`);
    check((await page.getAttribute("html", "dir")) === "rtl", "اتجاه الصفحة rtl");
    check((await page.getAttribute("html", "lang")) === "ar", "لغة الصفحة ar");
    check((await page.locator("#main-nav [data-nav]").count()) === 5, "روابط التنقل الخمسة موجودة");
    check(await page.locator(".hero h1").first().isVisible(), "قسم البطل ظاهر");

    await waitFor(page, () => document.querySelectorAll("#market-summary .summary-value").length >= 4, {
      message: "ملخص السوق لم يُحمَّل من GeckoTerminal",
    });
    const summary = (await page.locator("#market-summary").innerText()).trim();
    check(summary.length > 10 && /\d/.test(summary), `بطاقات ملخص السوق تحتوي قيماً (${summary.split("\n")[1] ?? "—"})`);
    check((await page.locator("#summary-source").innerText()).includes("GeckoTerminal"), "المصدر مذكور في الواجهة");

    await waitFor(page, () => document.querySelectorAll("#trending tr[data-row-address]").length >= 3, {
      message: "قائمة العملات الرائجة فارغة",
    });
    console.log(`  ✓ ${await page.locator("#trending tr[data-row-address]").count()} عملة رائجة`);
    await page.screenshot({ path: join(SHOTS, "desktop-home.png"), fullPage: false });
  });

  await test("البحث: نتائج من DexScreener وفتح العملة", async () => {
    await page.click('[data-nav="explore"]');
    await page.waitForSelector("#explore-input");
    check(page.url().includes("#/explore"), "التنقل إلى الاستكشاف عبر الهيدر");

    await waitFor(page, () => document.querySelectorAll("#results tr[data-row-address]").length > 0, {
      message: "قائمة الاستكشاف لم تُحمَّل",
    });

    await page.fill("#explore-input", TOKEN);
    await page.click("#explore-submit");
    await waitFor(
      page,
      (address) => [...document.querySelectorAll("#results tr[data-row-address]")]
        .some((row) => row.dataset.rowAddress?.toUpperCase() === address.toUpperCase()),
      { message: "البحث عن عنوان العقد لم يُعد نتيجة", arg: TOKEN },
    );
    check((await page.locator("#results-source").innerText()).includes("DexScreener"), "مصدر نتائج البحث DexScreener");
    check((await page.locator("#results-title").innerText()).includes("نتائج البحث"), "عنوان النتائج يعكس البحث");
    await page.screenshot({ path: join(SHOTS, "desktop-search.png"), fullPage: false });

    await page.locator("#results tr[data-row-address] [data-open-token]").first().click();
    await waitFor(page, () => location.hash.startsWith("#/token/"), { message: "لم يُفتح رابط العملة" });
    check(page.url().includes("#/token/"), "الانتقال إلى صفحة العملة");
  });

  await test("الرسم الفني: شموع مرسومة + مؤشرات + فواصل زمنية", async () => {
    await page.waitForSelector("#chart canvas", { timeout: TIMEOUT });
    await waitFor(
      page,
      () => document.querySelector("#chart-status")?.dataset.kind === "success",
      { message: `تعذر تحميل الشموع: ${await page.locator("#chart-status").innerText().catch(() => "—")}` },
    );

    const status = await page.locator("#chart-status").innerText();
    check(/شمعة/.test(status), `حالة الرسم: ${status}`);
    check(/1د/.test(status), "الفاصل الافتراضي 1د");

    /* التحقق من أن الرسم ليس لوحة فارغة: عدد ألوان البكسل المرسومة. */
    const pixels = await page.evaluate(() => {
      const canvases = [...document.querySelectorAll("#chart canvas")];
      const canvas = canvases.sort((a, b) => b.width * b.height - a.width * a.height)[0];
      if (!canvas || !canvas.width) return { canvases: canvases.length, colors: 0 };
      const data = canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height).data;
      const colors = new Set();
      for (let i = 0; i < data.length; i += 4 * 53) colors.add(`${data[i]},${data[i + 1]},${data[i + 2]}`);
      return { canvases: canvases.length, colors: colors.size, width: canvas.width, height: canvas.height };
    });
    check(pixels.canvases > 0, `${pixels.canvases} لوحة canvas داخل الرسم`);
    check(pixels.colors > 30, `الرسم يحتوي ${pixels.colors} لوناً مرسوماً (${pixels.width}×${pixels.height})`);

    const toggles = page.locator("#indicator-toolbar [data-indicator]");
    check((await toggles.count()) === 5, `أزرار إظهار/إخفاء المؤشرات الخمسة موجودة (${await toggles.count()})`);

    const ema9 = page.locator('[data-indicator="ema9"]');
    check(await ema9.isChecked(), "EMA 9 ظاهر افتراضياً");
    await ema9.uncheck();
    check(!(await ema9.isChecked()), "إخفاء EMA 9 يعمل");
    await ema9.check();
    check(await ema9.isChecked(), "إعادة إظهار EMA 9 تعمل");

    await page.click('[data-timeframe="1h"]');
    check((await page.getAttribute('[data-timeframe="1h"]', "aria-pressed")) === "true", "تفعيل فاصل 1س");
    const switched = await retry(2, () =>
      page.waitForFunction(
        () => {
          const el = document.querySelector("#chart-status");
          return el?.dataset.kind === "success" && el.textContent.includes("1س");
        },
        undefined,
        { timeout: 20_000 },
      ).then(() => true), 5000).catch(() => false);

    if (switched) {
      console.log(`  ✓ ${await page.locator("#chart-status").innerText()}`);
    } else {
      /* GeckoTerminal يحدّ الطلبات (429) على عنوان IP مشترك؛ نتأكد أن الواجهة عرضت خطأً عربياً واضحاً بدل لوحة فارغة. */
      const kind = await page.getAttribute("#chart-status", "data-kind");
      const text = (await page.locator("#chart-status").innerText()).trim();
      check(kind === "error" || kind === "warn", `فاصل 1س لم يُحمَّل، والواجهة عرضت تنبيهاً (${kind}): ${text}`);
      check(text.length > 10, "رسالة خطأ الرسم واضحة بالعربية");
      console.log("  ! تحذير: فاصل 1س لم يأتِ من GeckoTerminal (حد طلبات) — تم التحقق من معالجة الخطأ فقط");
    }
    await page.screenshot({ path: join(SHOTS, "desktop-token-chart.png"), fullPage: false });
  });

  await test("المتابعة: إضافة العملة تظهر في قائمة المتابعة", async () => {
    const watch = page.locator("#token-watch");
    await watch.click();
    check((await watch.getAttribute("aria-pressed")) === "true", "زر المتابعة في حالة التفعيل");

    await page.click('[data-nav="watchlist"]');
    await page.waitForSelector(`#watch-body tr[data-row-address="${TOKEN}"]`, { timeout: TIMEOUT }).catch(async () => {
      const text = await page.locator("#view").innerText();
      throw new Error(`العملة لم تظهر في قائمة المتابعة: ${text.replace(/\n/g, " | ").slice(0, 120)}`);
    });
    check(await page.locator(`#watch-body tr[data-row-address="${TOKEN}"]`).isVisible(), "العملة ظاهرة في صف المتابعة");
    check(page.url().includes("#/watchlist"), "الانتقال إلى صفحة المتابعة");
    await page.screenshot({ path: join(SHOTS, "desktop-watchlist.png"), fullPage: false });
  });

  await test("التداول: عرض سعر حي مع تعطيل التنفيذ", async () => {
    await page.goto(`${base}/#/trade/${TOKEN}`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector("#amount-input", { timeout: TIMEOUT });
    check(await page.locator("#trade-body").isVisible(), "نموذج التداول ظاهر");

    await page.fill("#amount-input", "1");
    await page.click("#quote-button");
    await waitFor(
      page,
      () => document.querySelector("#quote-area .quote-card") !== null
        || document.querySelector("#quote-area .banner-error") !== null,
      { message: "لم ينتهِ طلب عرض السعر" },
    );

    const quoteError = await page.locator("#quote-area .banner-error").count();
    if (quoteError) {
      const text = await page.locator("#quote-area .banner-error").innerText();
      throw new Error(`عرض السعر من STON.fi فشل: ${text}`);
    }
    check(true, "عرض السعر (quote) ظهر من STON.fi");
    check((await page.locator("#quote-area").innerText()).includes("Router"), "تفاصيل العرض تتضمن Router");

    const banner = await page.locator(".banner-warning").first().innerText();
    check(banner.includes("معطّل"), "تنبيه تعطيل التداول ظاهر");
    check(banner.trim().length > 20, `سبب التعطيل معروض: ${banner.replace(/\n/g, " ").slice(0, 90)}…`);
    check((await page.locator("#trade-body button:not([disabled])").filter({ hasText: "إرسال" }).count()) === 0,
      "لا يوجد زر إرسال فعّال");
    await page.screenshot({ path: join(SHOTS, "desktop-trade.png"), fullPage: false });
  });

  await test("الهاتف: لا تمرير أفقي والتنقل يعمل", async () => {
    const mobileContext = await browser.newContext({
      viewport: { width: 390, height: 844 },
      locale: "ar",
      isMobile: true,
      hasTouch: true,
      deviceScaleFactor: 3,
    });
    const mobile = await mobileContext.newPage();
    const mobileErrors = { pageErrors: [], consoleErrors: [], resourceErrors: [] };
    attachErrorLog(mobile, mobileErrors);

    for (const route of ["#/", "#/explore"]) {
      await mobile.goto(`${base}/${route}`, { waitUntil: "domcontentloaded" });
      await mobile.waitForTimeout(1200);
      const overflow = await mobile.evaluate(() =>
        document.documentElement.scrollWidth - document.documentElement.clientWidth);
      check(overflow <= 1, `${route}: لا تمرير أفقي (فرق ${overflow}px)`);
      check(await mobile.locator("#main-nav").isVisible(), `${route}: التنقل ظاهر`);
    }

    await mobile.goto(`${base}/#/`, { waitUntil: "domcontentloaded" });
    await mobile.waitForTimeout(800);
    await mobile.screenshot({ path: join(SHOTS, "mobile-home.png"), fullPage: false });
    check(mobileErrors.pageErrors.length === 0, `لا أخطاء JavaScript على الهاتف (${mobileErrors.pageErrors.length})`);
    if (mobileErrors.consoleErrors.length) {
      console.log(`  ! أخطاء console على الهاتف: ${mobileErrors.consoleErrors.join(" | ")}`);
    }
    await mobileContext.close();
  });

  await test("لا أخطاء JavaScript أو console في الصفحات المفحوصة", async () => {
    check(errors.pageErrors.length === 0, `لا أخطاء صفحة غير معالجة (${errors.pageErrors.join(" | ") || "0"})`);
    check(errors.consoleErrors.length === 0, `لا أخطاء console (${errors.consoleErrors.join(" | ") || "0"})`);
    if (errors.resourceErrors.length) {
      console.log(`  ! موارد خارجية فشلت في التحميل: ${errors.resourceErrors.length}`);
    }
  });
} finally {
  await desktop.close();
  await browser.close();
  server.close();
}

const passed = results.filter((item) => item.ok).length;
console.log("\n" + "─".repeat(56));
for (const item of results) console.log(`${item.ok ? "✓" : "✗"} ${item.name}${item.ok ? "" : ` — ${item.error}`}`);
console.log(`\nالنتيجة: ${passed}/${results.length} اختباراً ناجحاً · اللقطات في tests/screenshots/`);
process.exit(passed === results.length ? 0 : 1);
