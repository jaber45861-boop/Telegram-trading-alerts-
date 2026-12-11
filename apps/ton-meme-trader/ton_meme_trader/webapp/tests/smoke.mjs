/*
 * اختبارات دخانية (Node) للمنطق النقي + تكامل حقيقي مع مزودي البيانات.
 * التشغيل: node tests/smoke.mjs
 * لا تتصل بأي محفظة ولا ترسل أي معاملة.
 */

import assert from "node:assert/strict";
import { readFile, stat } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const WEBAPP_DIR = join(dirname(fileURLToPath(import.meta.url)), "..");
const PUBLIC_DIR = join(WEBAPP_DIR, "public");
const PRODUCTION_ORIGIN = "https://market-tasks.com";

/* localStorage وهمي قبل تحميل store.js */
const memory = new Map();
globalThis.localStorage = {
  getItem: (key) => (memory.has(key) ? memory.get(key) : null),
  setItem: (key, value) => memory.set(key, String(value)),
  removeItem: (key) => memory.delete(key),
  clear: () => memory.clear(),
};

const { parseUnits, formatUnits, isTonAddress } = await import("../src/lib/format.js");
const { emaValues, rsiValues, macdValues, normalizeCandles } = await import("../src/indicators.js");
const { dex, gecko, OFFICIAL_ROUTER, OFFICIAL_PTON } = await import("../src/lib/api.js");
const {
  EXECUTION_ENABLED,
  validateAmount,
  validateSlippage,
  quoteSwap,
  buildSwapTransaction,
} = await import("../src/lib/trade.js");
const { store, migrate } = await import("../src/lib/store.js");
const { tokenRow } = await import("../src/lib/components.js");
const {
  BOT_MIN_CANDLES,
  DEFAULT_BOT_SETTINGS,
  MAX_BOT_AMOUNT_TON,
  MAX_STOP_LOSS_PCT,
  MAX_TAKE_PROFIT_PCT,
  MIN_STOP_LOSS_PCT,
  assertLiveReady,
  botCandlesFromRows,
  botTradeSummary,
  checkBotRisk,
  evaluateBotSignal,
  executionMode,
  normalizeBotSettings,
  paperFill,
} = await import("../src/lib/bot.js");
const {
  executeInstantBuy,
  sellQuickPosition,
  quickBarHtml,
  quickButtonHtml,
  quickStripHtml,
  assertQuickSlippage,
} = await import("../src/lib/quick-buy.js");
const {
  collectHistory,
  PAGE_LIMIT,
  RANGES,
  candleSeconds,
  mockCandles,
  rangeForTimeframe,
  MIN_CANDLES_PER_VIEW,
} = await import("../src/chart.js");
const {
  PRESALE_FILTERS,
  curatedListings,
  dedupeListings,
  filterListings,
  fmtCountdown,
  loadPresales,
  normalizeCurated,
  normalizeDexToken,
  normalizeGeckoPool,
} = await import("../src/lib/presales-api.js");
const {
  DEFAULT_ALERT_SETTINGS,
  INTERVAL_OPTIONS,
  MIN_CANDLES,
  SENSITIVITY_OPTIONS,
  TREND_LABELS,
  candleChanges,
  classifyTrend,
  cooldownKey,
  crossDirection,
  emaSeries,
  evaluateSnapshot,
  fmtAlertAge,
  fmtInterval,
  isCooling,
  normalizeAlertSettings,
  pruneCooldowns,
  rsiSeries,
  runAlertScan,
} = await import("../src/lib/alerts.js");

const results = [];
async function check(name, fn) {
  try {
    await fn();
    results.push({ name, ok: true });
    console.log(`✓ ${name}`);
  } catch (error) {
    results.push({ name, ok: false, error });
    console.log(`✗ ${name}\n   ${error?.message || error}`);
  }
}

const NOT = "EQAvlWFDxGF2lXm67y4yzC17wYKD9A0guwPkMs1gOsM__NOT";

/* 1) تحويل الوحدات والعناوين */
await check("parseUnits/formatUnits بدقة 9 منازل", () => {
  assert.equal(parseUnits("1.5", 9), 1500000000n);
  assert.equal(parseUnits("0.000000001", 9), 1n);
  assert.equal(formatUnits(1500000000n, 9), "1.5");
  assert.throws(() => parseUnits("1.2345678901", 9), /منازل عشرية/);
  assert.throws(() => parseUnits("-1", 9), /رقماً صحيحاً/);
  assert.throws(() => parseUnits("abc", 9), /رقماً صحيحاً/);
});

await check("التحقق من عناوين TON", () => {
  assert.equal(isTonAddress(NOT), true);
  assert.equal(isTonAddress("EQ123"), false);
  assert.equal(isTonAddress(OFFICIAL_ROUTER), true);
});

/* 2) المؤشرات الفنية */
await check("المؤشرات: EMA/RSI/MACD على بيانات صناعية", () => {
  const candles = Array.from({ length: 60 }, (_, index) => {
    const close = 100 + index * 0.5;
    return { time: 1600000000 + index * 60, open: close - 0.2, high: close + 0.4, low: close - 0.5, close };
  });
  const normalized = normalizeCandles(candles);
  assert.equal(normalized.length, 60);

  const ema = emaValues(normalized, 9);
  assert.equal(ema.length, 60 - 9 + 1);
  assert.ok(ema.at(-1).value > 0);

  const rsi = rsiValues(normalized, 14);
  assert.ok(rsi.length > 0);
  assert.ok(rsi.every((point) => point.value >= 0 && point.value <= 100));

  const macd = macdValues(normalized, 12, 26, 9);
  assert.ok(macd.macd.length > 0);
  assert.equal(macd.macd.length, macd.signal.length);
  assert.equal(macd.histogram.length, macd.signal.length);

  assert.deepEqual(emaValues(normalized.slice(0, 5), 9), []);
  assert.deepEqual(rsiValues(normalized.slice(0, 5), 14), []);
});

/* 3) البحث الحي في DexScreener */
let searchItems = [];
await check("DexScreener: البحث عن عملة TON", async () => {
  searchItems = await dex.search("NOT");
  assert.ok(searchItems.length > 0, "لا نتائج");
  assert.ok(searchItems.every((item) => item.chainId === "ton"));
  assert.ok(searchItems[0].token.address.startsWith("EQ"));
});

/* 4) الشموع الحية من GeckoTerminal */
let livePool = null;
await check("GeckoTerminal: جلب OHLCV لمجمع حي", async () => {
  const pools = await gecko.tokenPools(NOT);
  assert.ok(pools.length > 0, "لا مجمعات");
  livePool = pools[0].poolAddress;
  const { rows } = await gecko.ohlcv(livePool, "hour", 1, { limit: 30 });
  assert.ok(Array.isArray(rows) && rows.length > 0, "لا شموع");
  assert.equal(rows[0].length, 6);
  assert.ok(Number(rows.at(-1)[4]) > 0);
});

/* 4b) حد الطلب والترقيم العكسي لشموع التاريخ الكامل */
await check("GeckoTerminal: limit=1000 و before_timestamp في طلب OHLCV", async () => {
  const urls = [];
  const savedFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    urls.push(String(url));
    return { ok: true, status: 200, json: async () => ({ data: { attributes: { ohlcv_list: [] } }, meta: {} }) };
  };
  try {
    await gecko.ohlcv("pool-page-a", "hour", 1);
    await gecko.ohlcv("pool-page-b", "hour", 4, { beforeTimestamp: 1_700_000_000 });
  } finally {
    globalThis.fetch = savedFetch;
  }
  assert.equal(PAGE_LIMIT, 1000);
  /* وكيل Vercel (proxy) يُستدعى أولاً، ثم الطلب المباشر عند عدم وجود بيانات. */
  assert.ok(urls[0].includes("limit=1000") || urls[0].includes("limit%3D1000"));
  assert.equal(urls[0].includes("before_timestamp"), false);
  const directUrl = urls.find((u) => u.includes("geckoterminal.com") && u.includes("pool-page-b")) || urls[3];
  assert.ok(directUrl.includes("limit=1000"));
  assert.ok(directUrl.includes("before_timestamp=1700000000"));
  assert.ok(directUrl.includes("aggregate=4"));
});

await check("الترقيم العكسي: صفحات أقدم تُدمج وتتوقف عند أول شمعة", async () => {
  assert.deepEqual(RANGES.map((range) => range.id), ["1d", "7d", "30d", "all"]);
  /* وسم المدى اليومي 24س: لا يتكرر "1ي" مع فاصل الشمعة اليومية. */
  assert.deepEqual(RANGES.map((range) => range.label), ["24س", "7ي", "30ي", "كل التاريخ"]);
  const page = (startTime, count) => Array.from({ length: count }, (_, index) => {
    const time = startTime + index * 60;
    return [time, "1", "1.2", "0.9", "1.1", "10"];
  });
  const seen = [];
  const newestStart = 10_000_000;
  const fetchPage = async (beforeTimestamp) => {
    seen.push(beforeTimestamp);
    if (beforeTimestamp === null) return { rows: page(newestStart, PAGE_LIMIT) };
    /*
     * صفحة ثانية أصغر من limit ثم صفحة فارغة: GeckoTerminal قد يعيد أقل من
     * limit مع وجود تاريخ أقدم، فالنهاية تُعرف بالصفحة الفارغة فقط.
     */
    if (seen.length === 2) {
      const olderCount = PAGE_LIMIT - 100;
      return { rows: page(beforeTimestamp - olderCount * 60 + 60, olderCount) };
    }
    return { rows: [] };
  };

  const history = await collectHistory(fetchPage, { start: null });
  assert.equal(seen[0], null);
  assert.equal(seen.length, 3);
  assert.equal(history.pages, 2);
  assert.equal(history.hasOlder, false);
  assert.equal(history.candles.length, PAGE_LIMIT + (PAGE_LIMIT - 100));
  assert.equal(history.volumes.size, history.candles.length);
  assert.equal(history.candles[0].time < history.candles.at(-1).time, true);
  assert.equal(seen[1], newestStart - 1);

  /* تاريخ إنشاء المجمع يوقف الترقيم بعد الصفحة الأولى. */
  const capped = await collectHistory(async () => ({ rows: page(newestStart, PAGE_LIMIT) }), {
    poolCreatedAt: newestStart,
  });
  assert.equal(capped.pages, 1);
  assert.equal(capped.hasOlder, false);
});

/* 4b) المدى الافتراضي وتوسيعه تلقائياً مع الفواصل الكبيرة */
await check("الرسم: المدى الافتراضي كامل التاريخ وتوسيعه تلقائياً", async () => {
  assert.equal(store.get().range, "all");
  assert.equal(store.get().timeframe, "1m");

  assert.equal(candleSeconds("1m"), 60);
  assert.equal(candleSeconds("4h"), 4 * 3_600);
  assert.equal(candleSeconds("1d"), 86_400);
  assert.ok(MIN_CANDLES_PER_VIEW >= 10);

  /* أي مدى يبقى كما هو إن كان يعرض شموعاً كافية. */
  assert.equal(rangeForTimeframe("1m", "1d"), "1d");
  assert.equal(rangeForTimeframe("1h", "1d"), "1d");
  assert.equal(rangeForTimeframe("4h", "7d"), "7d");
  assert.equal(rangeForTimeframe("1d", "all"), "all");

  /* شمعة كبيرة + مدى 24س: يتوسع إلى أصغر مدى يكفي، أو كامل التاريخ. */
  assert.equal(rangeForTimeframe("4h", "1d"), "7d");
  assert.equal(rangeForTimeframe("1d", "1d"), "30d");
  /* 30 يوماً × شمعة يومية = 30 شمعة: يكفي فلا يتغير. */
  assert.equal(rangeForTimeframe("1d", "30d"), "30d");
  /* مدى غير معروف يُعامل كأول مدى بدل الرمي. */
  assert.equal(rangeForTimeframe("4h", "nope"), "7d");
});

/* 4c) شموع احتياطية عند فشل الجلب: حتمية، صالحة، وبمقياس المدى والفاصل */
await check("الرسم: شموع احتياطية صالحة وحتمية عند فشل جلب البيانات", async () => {
  const fixedEnd = 1_790_000_000;
  const first = mockCandles({ timeframeId: "5m", rangeId: "1d", price: 0.00045, endTime: fixedEnd });
  const again = mockCandles({ timeframeId: "5m", rangeId: "1d", price: 0.00045, endTime: fixedEnd });
  assert.deepEqual(first.candles, again.candles, "نفس البذرة يجب أن تُعطي نفس الشموع");
  assert.equal(first.candles.length, 180);
  assert.equal(first.volumes.size, first.candles.length);

  first.candles.forEach((candle, index) => {
    assert.ok(Number.isFinite(candle.open) && Number.isFinite(candle.close));
    assert.ok(candle.low > 0 && candle.high > 0);
    assert.ok(candle.low <= Math.min(candle.open, candle.close));
    assert.ok(candle.high >= Math.max(candle.open, candle.close));
    if (index) assert.ok(candle.time > first.candles[index - 1].time, "الزمن تصاعدي حصراً");
  });
  /* فاصل الشمعة يحترم الفاصل المختار والزمن الأخير محاذى له. */
  assert.equal(first.candles[1].time - first.candles[0].time, candleSeconds("5m"));
  assert.equal(first.candles.at(-1).time % candleSeconds("5m"), 0);
  /* آخر إغلاق يطابق السعر المرجعي فتتحجّم اللوحة على سعر واقعي. */
  assert.ok(Math.abs(first.candles.at(-1).close - 0.00045) < 1e-9);

  /* المدى يحدّ عدد الشموع، مع حد أدنى يملأ اللوحة. */
  assert.equal(mockCandles({ timeframeId: "1d", rangeId: "1d" }).candles.length, 24);
  assert.equal(mockCandles({ timeframeId: "1d", rangeId: "all" }).candles.length, 180);

  /* بذرة مختلفة = مسار مختلف، وبلا سعر مرجعي يبقى الرسم موجباً. */
  const other = mockCandles({ timeframeId: "5m", rangeId: "1d", seed: 7, endTime: fixedEnd });
  assert.notDeepEqual(other.candles, first.candles);
  const plain = mockCandles({ timeframeId: "1h", rangeId: "7d", endTime: fixedEnd });
  assert.ok(plain.candles.every((candle) => candle.close > 0));

  /* المسار البديل مربوط فعلاً بفشل الجلب ويُوسم كبيانات عرض في شريط الحالة. */
  const source = await readFile(join(WEBAPP_DIR, "src", "chart.js"), "utf8");
  assert.match(source, /showFallback\(/, "لا يوجد مسار احتياطي عند فشل الجلب");
  assert.match(source, /بيانات عرض تجريبية \(ليست أسعار سوق\)/);
  assert.match(source, /fitContent\(\)/, "التحجيم بعد وصول البيانات مفقود");
});

await check("المخزن: ترقية لمرة واحدة تحوّل المدى القديم 1d إلى all", async () => {
  const legacy = migrate({ range: "1d", timeframe: "1h", slippage: 0.02 });
  assert.equal(legacy.migrated, true);
  assert.equal(legacy.value.range, "all");
  assert.equal(legacy.value.version, 3);
  /* بقية الحقول المحفوظة تبقى كما هي. */
  assert.equal(legacy.value.timeframe, "1h");
  assert.equal(legacy.value.slippage, 0.02);

  /* الإصدار 3 يعني اختياراً واعياً لـ 24س: يبقى محفوظاً ولا يُرقّى ثانية. */
  const current = migrate({ version: 3, range: "1d" });
  assert.equal(current.migrated, false);
  assert.equal(current.value.range, "1d");

  /* ترقية 2 → 3 تضيف حقول الإشعارات ولا تعيد تحويل اختيار 24س في الإصدار 2. */
  const upgraded = migrate({ version: 2, range: "1d", alerts: { sensitivity: 10 } });
  assert.equal(upgraded.migrated, true);
  assert.equal(upgraded.value.version, 3);
  assert.equal(upgraded.value.range, "1d");
  assert.equal(upgraded.value.alerts.sensitivity, 10);

  /* مدى قديم آخر ونسخة بلا مدى محفوظ: يُثبّت الإصدار بلا تغيير المدى. */
  assert.equal(migrate({ range: "7d" }).value.range, "7d");
  assert.equal(migrate({ timeframe: "1m" }).value.version, 3);
  assert.equal(migrate(null).migrated, false);

  /* قراءة فعلية من localStorage: الحالة المحفوظة تُرقّى وتُكتب مرة واحدة. */
  memory.set("tmt.platform.v1", JSON.stringify({
    range: "1d",
    timeframe: "1m",
    slippage: 0.01,
    watchlist: [],
    recent: [],
  }));
  const reloaded = await import("../src/lib/store.js?legacy=1");
  assert.equal(reloaded.store.get().range, "all");
  const stored = JSON.parse(memory.get("tmt.platform.v1"));
  assert.equal(stored.range, "all");
  assert.equal(stored.version, 3);
});

await check("الرسم: وسمان وفاصل رأسي بين الشمعة والمدى في الواجهة", async () => {
  const token = await readFile(join(WEBAPP_DIR, "src", "views", "token.js"), "utf8");
  assert.match(token, /الشمعة:/);
  assert.match(token, /المدى:/);
  assert.match(token, /class="chart-divider"/);
  assert.match(token, /paintRangeChips/);
  /* لا تحديث مباشر لشرائح المدى خارج الدالة المشتركة. */
  assert.equal((token.match(/data-range="/g) || []).length, 1);

  const storeSource = await readFile(join(WEBAPP_DIR, "src", "lib", "store.js"), "utf8");
  assert.match(storeSource, /range: "all"/);
  const chart = await readFile(join(WEBAPP_DIR, "src", "chart.js"), "utf8");
  assert.match(chart, /range = "all"/);
  assert.equal(chart.includes('label: "1ي", seconds: 86_400'), false);
});

/* 4c) الإدراجات والبيع المسبق: المسار، التطبيع، والتراجع الآمن */
await check("الإدراجات: مسار #/presales وتبويب الترويسة", async () => {
  const main = await readFile(join(WEBAPP_DIR, "src", "main.js"), "utf8");
  assert.match(main, /presales: \(\) => import\("\.\/views\/presales\.js"\)/);
  const html = await readFile(join(WEBAPP_DIR, "index.html"), "utf8");
  assert.match(html, /href="#\/presales" data-nav="presales">إدراجات وبيع مسبق</);
  const view = await readFile(join(WEBAPP_DIR, "src", "views", "presales.js"), "utf8");
  assert.match(view, /PRESALE_FILTERS/);
  assert.match(view, /نسبة الاكتمال/);
  assert.match(view, /العد التنازلي للإدراج/);
  assert.match(view, /تحقق قبل أي مشاركة/);
});

await check("الإدراجات: تصنيفات التصفية وتطبيع المجمعات والإعلانات", () => {
  assert.deepEqual(PRESALE_FILTERS.map((item) => item.id), ["all", "presale", "upcoming", "launched"]);
  assert.deepEqual(PRESALE_FILTERS.map((item) => item.label), [
    "الكل", "بيع مسبق / قيد التجميع", "إدراج قريب", "أُدرجت للتو (< 1 ساعة)",
  ]);
  const kinds = [{ kind: "presale" }, { kind: "upcoming" }, { kind: "launched" }, { kind: "recent" }];
  assert.equal(filterListings(kinds, "all").length, 4);
  assert.equal(filterListings(kinds, "presale").length, 1);
  assert.equal(filterListings(kinds, "nope").length, 0);
  assert.equal(filterListings(kinds, "").length, 4);

  const now = Date.parse("2026-11-16T12:00:00Z");
  const pool = {
    poolAddress: "EQQPoolAddressForTests00000000000000000000000000000",
    baseTokenAddress: NOT,
    baseSymbol: "FRESH",
    name: "FRESH / TON 0.1%",
    priceUsd: 0.5,
    fdvUsd: 500_000,
    liquidityUsd: 18_000,
    dexId: "stonfi",
    createdAt: new Date(now - 10 * 60_000).toISOString(),
  };
  const fresh = normalizeGeckoPool(pool, { now });
  assert.equal(fresh.kind, "launched");
  assert.equal(fresh.platform, "STON.fi");
  assert.equal(normalizeGeckoPool({ ...pool, dexId: "dedust-v2" }, { now }).platform, "DeDust");
  assert.equal(fresh.progress, null);
  assert.equal(fresh.symbol, "FRESH");
  assert.ok(fresh.links.some((link) => link.id === "tonviewer"));
  assert.ok(fresh.links.some((link) => link.id === "geckoterminal"));
  assert.equal(normalizeGeckoPool({ ...pool, createdAt: new Date(now - 3 * 3_600_000).toISOString() }, { now }).kind, "recent");
  assert.equal(normalizeGeckoPool(null), null);

  const presale = normalizeCurated({
    id: "p1",
    name: "Presale",
    symbol: "PS",
    kind: "presale",
    platform: "Tonraffles",
    launchInMinutes: 120,
    raise: { currentTon: 3000, targetTon: 6000 },
    liquidity: { targetUsd: 100_000 },
    fdvUsd: 500_000,
    links: [{ label: "خبيث", url: "javascript:alert(1)" }],
  }, { now });
  assert.equal(presale.kind, "presale");
  assert.equal(presale.progress, 0.5);
  assert.equal(presale.launchAt, now + 120 * 60_000);
  assert.equal(presale.address, null);
  assert.ok(presale.links.every((link) => link.url.startsWith("https://")));
  assert.equal(normalizeCurated({ name: "Up", symbol: "UP", launchInMinutes: 60 }, { now }).kind, "upcoming");
  assert.equal(normalizeCurated({ name: "Old", symbol: "OLD", launchInMinutes: -60 * 24 * 30 }, { now }), null);

  /* القائمة المنسّقة لم تعد تحتوي على عناصر توضيحية (demo/sample). */
  const curated = curatedListings({ now });
  assert.equal(curated.length, 0);

  const announcement = normalizeDexToken({
    tokenAddress: NOT,
    chainId: "ton",
    description: "  مشروع   جديد  ",
    icon: "https://cdn.example/logo.png",
    links: [
      { type: "twitter", url: "https://x.com/project" },
      { type: "telegram", url: "javascript:bad()" },
    ],
  }, { now });
  assert.equal(announcement.kind, "presale");
  assert.equal(announcement.symbol, null);
  assert.equal(announcement.name, "مشروع جديد");
  assert.equal(announcement.logo, "https://cdn.example/logo.png");
  assert.equal(announcement.links.filter((link) => link.id === "link:twitter").length, 1);
  assert.ok(!announcement.links.some((link) => link.url.startsWith("javascript")));
  assert.equal(normalizeDexToken({ tokenAddress: "bad" }), null);

  assert.equal(fmtCountdown(90 * 60_000), "01:30:00");
  assert.equal(fmtCountdown(3 * 86_400_000), "3ي 00س 00د");
  assert.equal(fmtCountdown(0), "بدأ الآن");
  assert.equal(fmtCountdown(Number.NaN), "—");

  /* نفس العملة من مصدرين: يبقى الإدخال الأغنى (الذي يملك مجمعاً). */
  const merged = dedupeListings([
    { id: "a", address: NOT, poolAddress: null, progress: null },
    { id: "b", address: NOT.toLowerCase(), poolAddress: "EQPool", progress: null },
  ]);
  assert.equal(merged.length, 1);
  assert.equal(merged[0].poolAddress, "EQPool");
});

await check("الإدراجات: تراجع آمن عند فشل المصادر", async () => {
  const now = Date.parse("2026-11-16T12:00:00Z");
  const OTHER = `UQ${"A".repeat(46)}`;
  const failing = async () => {
    throw new Error("boom");
  };

  /* فشل DexScreener فقط: تبقى مجمعات GeckoTerminal والقائمة المنسّقة. */
  const partial = await loadPresales({
    now,
    fetchers: {
      newPools: async () => [{
        poolAddress: "EQPoolPartial",
        baseTokenAddress: NOT,
        baseSymbol: "PART",
        name: "PART / TON",
        liquidityUsd: 9000,
        dexId: "dedust",
        createdAt: new Date(now - 5 * 60_000).toISOString(),
      }],
      profiles: failing,
      boosts: failing,
      pairs: async () => new Map(),
    },
  });
  assert.equal(partial.sources.find((source) => source.id === "gecko").ok, true);
  assert.equal(partial.sources.find((source) => source.id === "profiles").ok, false);
  assert.match(partial.sources.find((source) => source.id === "profiles").error, /boom/);
  assert.ok(partial.items.some((item) => item.symbol === "PART" && item.kind === "launched"));
  /* الأقرب إدراجاً أولاً: عنصر المجمع (PART) يتقدّم. */
  assert.equal(partial.items[0].symbol, "PART");

  /* فشل كل المصادر الحية: القائمة المنسّقة تبقى بدل صفحة خطأ. */
  const offline = await loadPresales({
    now,
    fetchers: { newPools: failing, profiles: failing, boosts: failing, pairs: failing },
  });
  assert.equal(offline.items.length, 0);
  assert.equal(offline.sources.find((source) => source.id === "curated").ok, true);
  assert.equal(offline.sources.filter((source) => !source.ok).length, 3);

  /* الإعلانات التي لها مجمع تداول فعلاً لا تُعرض كبيع مسبق. */
  const checked = await loadPresales({
    now,
    fetchers: {
      newPools: async () => [],
      profiles: async () => [
        { tokenAddress: NOT, chainId: "ton", description: "قبل السيولة" },
        { tokenAddress: OTHER, chainId: "ton", description: "لديه مجمع" },
      ],
      boosts: async () => [],
      pairs: async () => new Map([[OTHER.toLowerCase(), { liquidityUsd: 10 }]]),
    },
  });
  const preLiquidity = checked.items.filter((item) => item.source === "dexscreener");
  assert.equal(preLiquidity.length, 1);
  assert.equal(preLiquidity[0].address, NOT);
  assert.match(preLiquidity[0].note, /مجمع سيولة/);
  assert.equal(checked.sources.find((source) => source.id === "pairs").ok, true);
});

/* 5) رفض المدخلات غير الصالحة قبل أي اتصال شبكي */
await check("التداول: رفض المبالغ الناقصة/غير الصالحة", () => {
  assert.throws(() => validateAmount({ side: "buy", amount: "", tokenDecimals: 9 }), /أدخل المبلغ/);
  assert.throws(() => validateAmount({ side: "buy", amount: "0", tokenDecimals: 9 }), /أكبر من صفر/);
  assert.throws(() => validateAmount({ side: "buy", amount: "0.01", tokenDecimals: 9 }), /0.05 GRAM/);
  assert.throws(() => validateAmount({ side: "sell", amount: "1", tokenDecimals: undefined }), /decimals/);
  assert.throws(() => validateSlippage(0.5), /الانزلاق/);
  assert.throws(() => validateSlippage(0), /الانزلاق/);
});

/* 6) quote حي + فحوص الأمان */
let quote = null;
await check("STON.fi: quote حي مع Router/Proxy رسمي", async () => {
  quote = await quoteSwap({ side: "buy", tokenAddress: NOT, amount: "0.5", slippage: 0.01 });
  assert.equal(quote.routerAddress, OFFICIAL_ROUTER);
  if (quote.ptonMasterAddress) assert.equal(quote.ptonMasterAddress, OFFICIAL_PTON);
  assert.ok(quote.askUnits > 0n);
  assert.ok(quote.minAskUnits > 0n && quote.minAskUnits <= quote.askUnits);
  assert.ok(Number(quote.receiveHuman.replace(/,/g, "")) > 0);
});

/* 7) بناء معاملة بدون توقيع أو إرسال */
await check("بناء معاملة swap بدون توقيع (TON → Jetton)", async () => {
  assert.equal(EXECUTION_ENABLED, false, "الإرسال يجب أن يبقى معطلاً");
  const tx = await buildSwapTransaction({ quote, walletAddress: NOT });
  assert.equal(tx.messages.length, 1);
  assert.ok(tx.messages[0].payload.length > 40);
  assert.equal(typeof tx.validUntil, "number");
  assert.ok(BigInt(tx.messages[0].amount) > 0n);
});

await check("بناء المعاملة يرفض عنوان محفظة غير صالح", async () => {
  await assert.rejects(() => buildSwapTransaction({ quote, walletAddress: "not-an-address" }), /غير صالح/);
});

/* 8) قائمة المتابعة */
await check("قائمة المتابعة: إضافة/إزالة/حفظ", () => {
  store.patch({ watchlist: [] });
  assert.equal(store.addToWatchlist({ address: NOT, symbol: "NOT", name: "Notcoin" }), true);
  assert.equal(store.inWatchlist(NOT.toLowerCase()), true);
  assert.equal(store.addToWatchlist({ address: NOT, symbol: "NOT" }), false);
  assert.equal(store.watchlist().length, 1);
  const saved = JSON.parse(memory.get("tmt.platform.v1"));
  assert.equal(saved.watchlist.length, 1);
  assert.equal(store.toggleWatchlist({ address: NOT }), false);
  assert.equal(store.inWatchlist(NOT), false);
  assert.equal(store.watchlist().length, 0);
});

/* 8ب) إشعارات المتابعة: المؤشرات، كشف التريند، التهدئة، والمسح المجمّع */
await check("الإشعارات: EMA/RSI يطابقان مؤشرات الرسم ودوال التنسيق", async () => {
  const candles = Array.from({ length: 80 }, (_, index) => {
    const close = 100 + Math.sin(index / 5) * 6 + index * 0.15;
    return { time: 1_700_000_000 + index * 300, open: close - 0.1, high: close + 0.4, low: close - 0.5, close };
  });
  const closes = candles.map((candle) => candle.close);
  const normalized = normalizeCandles(candles);

  assert.deepEqual(emaSeries(closes, 9), emaValues(normalized, 9).map((point) => point.value));
  assert.deepEqual(rsiSeries(closes, 14), rsiValues(normalized, 14).map((point) => point.value));
  assert.deepEqual(emaSeries([1, 2], 9), []);
  assert.deepEqual(rsiSeries([1, 2], 14), []);

  assert.equal(crossDirection(1, 2, 3, 2), "up");
  assert.equal(crossDirection(3, 2, 1, 2), "down");
  assert.equal(crossDirection(2, 2, 3, 2), "up");
  assert.equal(crossDirection(3, 2, 4, 2), null);
  assert.equal(crossDirection(null, 2, 4, 2), null);

  assert.equal(DEFAULT_ALERT_SETTINGS.intervalMs, 45_000);
  assert.deepEqual(SENSITIVITY_OPTIONS, [3, 5, 10]);
  assert.deepEqual(INTERVAL_OPTIONS, [30_000, 45_000, 120_000, 300_000]);
  assert.equal(TREND_LABELS.up, "صاعد");
  assert.equal(TREND_LABELS.down, "هابط");
  assert.equal(TREND_LABELS.flat, "محايد");

  assert.equal(normalizeAlertSettings({ intervalMs: 1_000 }).intervalMs, 20_000);
  assert.equal(normalizeAlertSettings({ intervalMs: 10_000_000 }).intervalMs, 900_000);
  assert.equal(normalizeAlertSettings({ cooldownMs: 1 }).cooldownMs, 60_000);
  assert.equal(normalizeAlertSettings({ sensitivity: 7 }).sensitivity, 7);
  assert.equal(normalizeAlertSettings(null).sensitivity, 5);

  assert.equal(fmtInterval(45_000), "45 ثانية");
  assert.equal(fmtInterval(120_000), "دقيقتان");
  assert.equal(fmtInterval(300_000), "5 دقائق");
  assert.equal(fmtAlertAge(Date.now() - 30_000), "الآن");
  assert.equal(fmtAlertAge(Date.now() - 3 * 60_000), "قبل 3 د");
});

await check("الإشعارات: كشف الصعود والهبوط وRSI وEMA", () => {
  const now = Date.parse("2026-11-16T12:00:00Z");
  const base = { address: NOT, symbol: "NOT", pairAddress: "EQPool", priceUsd: 0.5, candles: [] };

  assert.equal(classifyTrend({ change5m: 5.1, change1h: 0 }, 5), "up");
  assert.equal(classifyTrend({ change5m: -6, change1h: 0 }, 5), "down");
  assert.equal(classifyTrend({ change5m: 1, change1h: 1, emaBull: true }, 5), "up");
  assert.equal(classifyTrend({ change5m: null, change1h: null, emaBull: false }, 5), "down");
  assert.equal(classifyTrend({ change5m: 1, change1h: 0.5, emaBull: null }, 5), "flat");

  /* صعود حاد في 5 دقائق: إشعار واحد ونوع pump وشارة صاعد. */
  const upResult = evaluateSnapshot({ ...base, change5m: 6.4, change1h: 2 }, { sensitivity: 5, now });
  assert.equal(upResult.alerts.length, 1);
  assert.equal(upResult.alerts[0].type, "pump");
  assert.match(upResult.alerts[0].message, /6\.4%/);
  assert.equal(upResult.trend, "up");

  /* هبوط حاد: dump وشارة هابط. */
  const downResult = evaluateSnapshot({ ...base, change5m: -7.2, change1h: -3 }, { sensitivity: 5, now });
  assert.equal(downResult.alerts.length, 1);
  assert.equal(downResult.alerts[0].type, "dump");
  assert.match(downResult.alerts[0].message, /-7\.2%/);
  assert.equal(downResult.trend, "down");

  /* حساسية 10% تتجاهل حركة 6%. */
  const tolerant = evaluateSnapshot({ ...base, change5m: 6, change1h: 2 }, { sensitivity: 10, now });
  assert.equal(tolerant.alerts.length, 0);
  assert.notEqual(tolerant.trend, "up");

  /* بناء شموع يعبر فيها EMA9 فوق/تحت EMA21 في الشمعة الأخيرة. */
  const crossingCandles = (direction) => {
    const closes = Array.from({ length: 40 }, (_, index) => (
      direction === "up" ? 100 - index * 0.5 : 100 + index * 0.5
    ));
    const step = direction === "up" ? 1 : -1;
    for (let index = 0; index < 80; index += 1) {
      closes.push(closes.at(-1) + step * (index + 1) * 0.8);
      const fast = emaSeries(closes, 9);
      const slow = emaSeries(closes, 21);
      if (fast.length > 1 && slow.length > 1
        && crossDirection(fast.at(-2), slow.at(-2), fast.at(-1), slow.at(-1)) === direction) break;
    }
    const start = Math.floor(now / 1000) - (closes.length - 1) * 300;
    return closes.map((close, index) => ({
      time: start + index * 300,
      open: close,
      high: close + 0.5,
      low: close - 0.5,
      close,
      volume: 100,
    }));
  };

  const bullCandles = crossingCandles("up");
  assert.ok(bullCandles.length >= MIN_CANDLES);
  const bull = evaluateSnapshot({
    ...base, priceUsd: bullCandles.at(-1).close, change5m: 0, change1h: 0, candles: bullCandles,
  }, { now });
  assert.ok(bull.alerts.some((alert) => alert.type === "emaBull"));

  const bearCandles = crossingCandles("down");
  const bear = evaluateSnapshot({
    ...base, priceUsd: bearCandles.at(-1).close, change5m: 0, change1h: 0, candles: bearCandles,
  }, { now });
  assert.ok(bear.alerts.some((alert) => alert.type === "emaBear"));

  /* RSI: نضيف شموعاً صاعدة حتى يعبر RSI-14 فوق 70 في الشمعة الأخيرة. */
  const rsiCandles = (direction) => {
    const closes = Array.from({ length: 40 }, (_, index) => (
      direction === "overbought" ? 100 + (index % 2) : 100 - (index % 2)
    ));
    const sign = direction === "overbought" ? 1 : -1;
    for (let index = 0; index < 80; index += 1) {
      closes.push(closes.at(-1) + sign * (index % 2 === 0 ? 3 : -1));
      const series = rsiSeries(closes, 14);
      if (series.length > 1) {
        if (direction === "overbought" && series.at(-2) < 70 && series.at(-1) >= 70) break;
        if (direction === "oversold" && series.at(-2) > 30 && series.at(-1) <= 30) break;
      }
    }
    const start = Math.floor(now / 1000) - (closes.length - 1) * 300;
    return closes.map((close, index) => ({
      time: start + index * 300,
      open: close,
      high: close + 0.5,
      low: close - 0.5,
      close,
      volume: 100,
    }));
  };

  const overboughtCandles = rsiCandles("overbought");
  const overbought = evaluateSnapshot({
    ...base, priceUsd: overboughtCandles.at(-1).close, change5m: 0, change1h: 0, candles: overboughtCandles,
  }, { now });
  assert.ok(overbought.alerts.some((alert) => alert.type === "rsiOverbought"));

  const oversoldCandles = rsiCandles("oversold");
  const oversold = evaluateSnapshot({
    ...base, priceUsd: oversoldCandles.at(-1).close, change5m: 0, change1h: 0, candles: oversoldCandles,
  }, { now });
  assert.ok(oversold.alerts.some((alert) => alert.type === "rsiOversold"));

  /* انفجار الحجم: آخر شمعة 5× متوسط ما قبلها. */
  const volumeStart = Math.floor(now / 1000) - 25 * 300;
  const volumeCandles = Array.from({ length: 26 }, (_, index) => ({
    time: volumeStart + index * 300,
    open: 100,
    high: 101,
    low: 99,
    close: 100.5,
    volume: index === 25 ? 500 : 100,
  }));
  const volume = evaluateSnapshot({ ...base, candles: volumeCandles }, { now });
  const spike = volume.alerts.find((alert) => alert.type === "volumeSpike");
  assert.ok(spike);
  assert.equal(spike.tone, "up");
  assert.equal(Math.round(volume.indicators.volumeRatio), 5);

  /* شموع قديمة (ساعتان): لا إشارات EMA/RSI/حجم من بيانات راكدة. */
  const staleCandles = volumeCandles.map((candle) => ({ ...candle, time: candle.time - 7200 }));
  const stale = evaluateSnapshot({ ...base, candles: staleCandles }, { now });
  assert.equal(stale.alerts.some((alert) => alert.type === "volumeSpike"), false);
  assert.equal(stale.indicators.emaBull, null);
});

await check("الإشعارات: استنتاج تغيّر السعر من الشموع عند غياب priceChange", () => {
  const now = Date.parse("2026-11-16T12:00:00Z");
  const seconds = Math.floor(now / 1000);
  const closes = Array.from({ length: 30 }, (_, index) => 100 + index);
  const candles = closes.map((close, index) => ({
    time: seconds - (29 - index) * 300,
    open: close,
    high: close + 1,
    low: close - 1,
    close,
    volume: 100,
  }));

  const derived = candleChanges(candles, now);
  assert.equal(derived.change5m.toFixed(2), "0.78");
  assert.equal(derived.change1h.toFixed(2), "10.26");

  /* DexScreener بلا m5/h1: الشموع تكفي لإطلاق تريند صاعد. */
  const result = evaluateSnapshot({ address: NOT, symbol: "NOT", priceUsd: 129, candles }, { now, sensitivity: 5 });
  assert.ok(result.alerts.some((alert) => alert.type === "pump"));
  assert.equal(result.indicators.change1h.toFixed(2), "10.26");
  assert.equal(result.trend, "up");

  /* شمعة أخيرة قديمة: لا نستنتج تغيّر 5 دقائق من بيانات راكدة. */
  const stale = candles.map((candle) => ({ ...candle, time: candle.time - 3600 }));
  const staleChanges = candleChanges(stale, now);
  assert.equal(staleChanges.change5m, null);
  assert.equal(staleChanges.change1h.toFixed(2), "10.26");
  assert.deepEqual(candleChanges([], now), { change5m: null, change1h: null });
});

await check("الإشعارات: الأهداف السعرية والتهدئة تمنع التكرار", () => {
  const now = Date.parse("2026-11-16T12:00:00Z");
  const base = { address: NOT, symbol: "NOT", pairAddress: "EQPool", change5m: 0, change1h: 0 };

  const above = evaluateSnapshot({ ...base, priceUsd: 1.25, targetAbove: 1.2 }, { now });
  assert.equal(above.alerts.length, 1);
  assert.equal(above.alerts[0].type, "targetAbove");
  assert.match(above.alerts[0].message, /1\.25/);
  assert.match(above.alerts[0].title, /🎯/);

  const below = evaluateSnapshot({ ...base, priceUsd: 0.4, targetBelow: 0.5 }, { now });
  assert.equal(below.alerts.length, 1);
  assert.equal(below.alerts[0].type, "targetBelow");

  /* السعر بين الهدفين لا يطلق شيئاً. */
  const safe = evaluateSnapshot({ ...base, priceUsd: 0.9, targetAbove: 1.2, targetBelow: 0.5 }, { now });
  assert.equal(safe.alerts.length, 0);

  /* نفس التنبيه لا يتكرر خلال نافذة التهدئة، ويعود بعدها. */
  const pump = { ...base, priceUsd: 0.5, change5m: 6.4 };
  const first = evaluateSnapshot(pump, { now, cooldownMs: 15 * 60_000 });
  assert.equal(first.alerts.length, 1);
  const key = cooldownKey(NOT, "pump");
  assert.equal(first.alerts[0].key, key);
  assert.equal(isCooling({ [key]: now }, key, 15 * 60_000, now + 60_000), true);

  const cooldowns = { [key]: now };
  const blocked = evaluateSnapshot(pump, { now: now + 5 * 60_000, cooldownMs: 15 * 60_000, cooldowns });
  assert.equal(blocked.alerts.length, 0);

  const released = evaluateSnapshot(pump, { now: now + 16 * 60_000, cooldownMs: 15 * 60_000, cooldowns });
  assert.equal(released.alerts.length, 1);

  const pruned = pruneCooldowns({ [key]: now, stale: now - 30 * 86_400_000 }, now);
  assert.deepEqual(Object.keys(pruned), [key]);
});

await check("الإشعارات: مسح مجمّع متسامح مع فشل الشموع والمصدر", async () => {
  const now = Date.parse("2026-11-16T12:00:00Z");
  const tokens = [{ address: NOT, symbol: "NOT" }];
  const pair = {
    pairAddress: "EQPool", priceUsd: 0.5, change5m: 6.2, change1h: 1, change24h: 4,
  };

  const scan = await runAlertScan({
    tokens,
    now,
    settings: { sensitivity: 5, intervalMs: 45_000 },
    fetchers: {
      pairs: async () => new Map([[NOT.toLowerCase(), pair]]),
      pools: async () => [{ poolAddress: "EQGeckoPool" }],
      candles: async () => [],
    },
  });
  assert.equal(scan.alerts.length, 1);
  assert.equal(scan.alerts[0].type, "pump");
  assert.equal(scan.states[NOT.toLowerCase()].trend, "up");
  assert.equal(scan.technicalCount, 1);
  assert.deepEqual(scan.errors, []);

  /* فشل الشموع لا يلغي تنبيه السعر. */
  const partial = await runAlertScan({
    tokens,
    now,
    fetchers: {
      pairs: async () => new Map([[NOT.toLowerCase(), pair]]),
      pools: async () => { throw new Error("pool down"); },
    },
  });
  assert.equal(partial.alerts.length, 1);
  assert.equal(partial.errors.length, 1);
  assert.match(partial.errors[0].message, /pool down/);

  /* فشل مصدر الأسعار كلياً: لا رمي، مع خطأ واضح. */
  const offline = await runAlertScan({
    tokens,
    now,
    fetchers: { pairs: async () => { throw new Error("offline"); } },
  });
  assert.equal(offline.alerts.length, 0);
  assert.deepEqual(offline.states, {});
  assert.match(offline.errors[0].message, /offline/);

  /* قائمة فارغة لا تطلق أي طلب. */
  let called = false;
  const empty = await runAlertScan({
    tokens: [],
    fetchers: { pairs: async () => { called = true; return new Map(); } },
  });
  assert.equal(called, false);
  assert.equal(empty.alerts.length, 0);
});

await check("المتابعة: حفظ إعدادات الإشعارات والأهداف وسجل التنبيهات", () => {
  store.clearAlertHistory();
  store.patchAlertSettings({ sensitivity: 10, intervalMs: 120_000, sound: true, browserNotifications: true });
  assert.equal(store.alertSettings().sensitivity, 10);
  assert.equal(store.alertSettings().intervalMs, 120_000);
  assert.equal(store.alertSettings().sound, true);

  /* قيمة حساسية مخصّصة داخل النطاق تبقى، والفاصل يُقيَّد بحدّه الأدنى. */
  store.patchAlertSettings({ sensitivity: 7 });
  assert.equal(store.alertSettings().sensitivity, 7);
  store.patchAlertSettings({ intervalMs: 1_000 });
  assert.equal(store.alertSettings().intervalMs, 20_000);

  store.setTarget(NOT, { targetAbove: 1.5, targetBelow: 0.2 });
  assert.deepEqual(store.targetFor(NOT.toLowerCase()), { targetAbove: 1.5, targetBelow: 0.2 });
  store.setTarget(NOT, { targetAbove: 0, targetBelow: null });
  assert.deepEqual(store.targetFor(NOT), { targetAbove: null, targetBelow: null });

  const alert = {
    id: "alert-1", key: cooldownKey(NOT, "pump"), type: "pump",
    title: "🚀 تريند صاعد · NOT", message: "ارتفع 6.4%", tone: "up",
    icon: "🚀", label: "تريند صاعد", address: NOT, symbol: "NOT", at: Date.now(), priceUsd: 0.5,
  };
  assert.equal(store.pushAlerts([alert]), true);
  assert.equal(store.unreadAlertCount(), 1);
  assert.equal(store.markAlertsRead(), true);
  assert.equal(store.unreadAlertCount(), 0);
  assert.equal(store.markAlertsRead(), false);

  const saved = JSON.parse(memory.get("tmt.platform.v1"));
  assert.equal(saved.version, 3);
  assert.equal(saved.alertHistory.length, 1);
  assert.equal(saved.alertHistory[0].read, true);
  assert.equal(saved.alerts.sound, true);
  assert.deepEqual(saved.targets, {});

  store.patchAlertCooldowns({ [alert.key]: Date.now() });
  assert.equal(typeof store.alertCooldowns()[alert.key], "number");
  assert.equal(store.clearAlertHistory(), true);
  assert.equal(store.alertHistory().length, 0);
  assert.equal(store.clearAlertHistory(), false);
});

await check("الإشعارات: الجرس في الترويسة وربط شريط المتابعة", async () => {
  const html = await readFile(join(WEBAPP_DIR, "index.html"), "utf8");
  assert.match(html, /id="alert-bell"/);
  assert.match(html, /id="alert-badge"[^>]*hidden/);
  assert.match(html, /id="alert-panel"/);

  const main = await readFile(join(WEBAPP_DIR, "src", "main.js"), "utf8");
  assert.match(main, /initAlertCenter\(\)/);

  const center = await readFile(join(WEBAPP_DIR, "src", "lib", "alert-center.js"), "utf8");
  assert.match(center, /Notification\.requestPermission\(\)/);
  assert.match(center, /data-alert-settings-link/);
  assert.match(center, /createOscillator/);

  const view = await readFile(join(WEBAPP_DIR, "src", "views", "watchlist.js"), "utf8");
  assert.match(view, /حساسية التريند:/);
  assert.match(view, /تفعيل إشعارات المتصفح/);
  assert.match(view, /هدف صعود/);
  assert.match(view, /هدف هبوط/);
  assert.match(view, /tmt:alert-scan/);

  const storeSource = await readFile(join(WEBAPP_DIR, "src", "lib", "store.js"), "utf8");
  assert.match(storeSource, /STORAGE_VERSION = 3/);
  assert.match(storeSource, /patchAlertSettings/);
});

/* 9) حدّ التداول عند العملات غير المؤكدة */
await check("التداول: رفض عملة بلا decimals موثوقة", async () => {
  await assert.rejects(
    () => quoteSwap({ side: "sell", tokenAddress: "EQB3ncyBUTjZUA5EnFKR5_EnOMI9V1tTEAAPaiU71gc4TiUt", amount: "1" }),
    /decimals|خطرة|محظورة/,
  );
});

/* 10) مانيفست TON Connect: دومين الإنتاج وروابط HTTPS مطلقة */
await check("TON Connect: المانيفست يستخدم دومين الإنتاج بلا Placeholders", async () => {
  const raw = await readFile(join(PUBLIC_DIR, "tonconnect-manifest.json"), "utf8");
  assert.ok(!/YOUR-DOMAIN|example\.(com|org|net)/i.test(raw), "المانيفست يحتوي دوميناً تجريبياً");
  const manifest = JSON.parse(raw);

  // Accept both market-tasks.com and www.market-tasks.com
  const validOrigins = ["https://market-tasks.com", "https://www.market-tasks.com"];
  assert.ok(validOrigins.includes(manifest.url), `url يجب أن يكون أصل الإنتاج: ${validOrigins.join(" أو ")}`);
  assert.equal(typeof manifest.name, "string");
  assert.ok(manifest.name.trim().length > 0);

  for (const key of ["iconUrl", "termsOfUseUrl", "privacyPolicyUrl"]) {
    assert.equal(typeof manifest[key], "string", `${key} مفقود`);
    assert.ok(validOrigins.some(origin => manifest[key].startsWith(`${origin}/`)), `${key} يجب أن يكون على دومين الإنتاج`);
    assert.ok(manifest[key].endsWith(".png") || manifest[key].endsWith(".html"), `${key} بامتداد غير متوقع`);
  }

  // Accept either origin for exact matches
  assert.ok(validOrigins.some(origin => manifest.iconUrl === `${origin}/icon-180.png`));
  assert.ok(validOrigins.some(origin => manifest.termsOfUseUrl === `${origin}/terms.html`));
  assert.ok(validOrigins.some(origin => manifest.privacyPolicyUrl === `${origin}/privacy.html`));
});

/* 11) الأصول القانونية والأيقونة في public/ (تُنسخ إلى dist عند البناء) */
await check("الأصول: privacy.html وterms.html وicon-180.png جاهزة للنشر", async () => {
  for (const name of ["privacy.html", "terms.html"]) {
    const path = join(PUBLIC_DIR, name);
    const info = await stat(path);
    assert.ok(info.size > 0, `${name} فارغ`);
    const html = await readFile(path, "utf8");
    assert.match(html, /<h1>[^<]+<\/h1>/, `${name} لا يحتوي عنواناً`);
  }

  const icon = await readFile(join(PUBLIC_DIR, "icon-180.png"));
  assert.deepEqual([...icon.subarray(0, 8)], [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a], "الأيقونة ليست PNG");
  assert.equal(icon.readUInt32BE(16), 180, "عرض الأيقونة يجب أن يكون 180");
  assert.equal(icon.readUInt32BE(20), 180, "ارتفاع الأيقونة يجب أن يكون 180");
});

/* 12) الشراء السريع: التخزين، الحساب، الانزلاق، البيع، والواجهة */
const QUICK_TOKEN = {
  address: NOT,
  symbol: "NOT",
  name: "Notcoin",
  priceUsd: 2,
  priceNative: 0.002,
};

function resetQuick() {
  store.patch({ quickPositions: [] });
  store.setQuickPrefs({ amount: 1, slippage: 0.03, enabled: true, mode: "instant" });
}

await check("الشراء السريع: حفظ التفضيلات وإعادة قراءتها من localStorage", async () => {
  resetQuick();
  store.setQuickPrefs({ amount: 5, slippage: 0.05, enabled: false, mode: "agent" });
  const saved = JSON.parse(memory.get("tmt.platform.v1"));
  assert.equal(saved.quickBuyAmount, 5);
  assert.equal(saved.quickBuySlippage, 0.05);
  assert.equal(saved.quickBuyEnabled, false);
  assert.equal(saved.executionMode, "agent");

  const fresh = await import("../src/lib/store.js?quickbuy=1");
  assert.deepEqual(fresh.store.quickPrefs(), { enabled: false, amount: 5, slippage: 0.05, mode: "agent" });
  resetQuick();
});

await check("الشراء السريع: تعبئة فورية وكمية وقياس زمن", () => {
  resetQuick();
  const result = executeInstantBuy({ token: QUICK_TOKEN, amountTon: 1, slippage: 0.03 });
  assert.ok(Math.abs(result.quantity - 500) < 1e-6, `الكمية ${result.quantity}`);
  assert.ok(result.latencyMs >= 0 && result.latencyMs < 500, `الزمن ${result.latencyMs}`);
  assert.equal(result.mode, "instant");
  const held = store.quickPosition(NOT);
  assert.ok(held && Math.abs(held.quantity - 500) < 1e-6);
  assert.ok(Math.abs(held.costTon - 1) < 1e-9);
});

await check("الشراء السريع: حارس الانزلاق يرفض تجاوز الحد ويقبل ضمنه", () => {
  assert.doesNotThrow(() => assertQuickSlippage({ expectedPrice: 0.002, executionPrice: 0.00202, slippage: 0.03 }));
  assert.throws(
    () => assertQuickSlippage({ expectedPrice: 0.002, executionPrice: 0.0021, slippage: 0.03 }),
    /الانزلاق/,
  );
  assert.throws(() => executeInstantBuy({
    token: { ...QUICK_TOKEN, priceNative: 0 },
    amountTon: 1,
    expectedPrice: 0.002,
    executionPrice: 0.002,
    slippage: 0.03,
  }), /سعر GRAM/);
});

await check("البيع السريع: نسب 25/50/100 والمتحصل بالTON", () => {
  resetQuick();
  executeInstantBuy({ token: QUICK_TOKEN, amountTon: 1, slippage: 0.03 });
  const quarter = sellQuickPosition({ address: NOT, percent: 25, priceNative: 0.002 });
  assert.ok(Math.abs(quarter.quantity - 125) < 1e-6);
  assert.ok(Math.abs(quarter.proceedsTon - 0.25) < 1e-9);
  assert.ok(!quarter.closed);
  assert.ok(Math.abs(store.quickPosition(NOT).quantity - 375) < 1e-6);

  const half = sellQuickPosition({ address: NOT, percent: 50, priceNative: 0.002 });
  assert.ok(Math.abs(half.proceedsTon - 0.375) < 1e-9);
  const rest = sellQuickPosition({ address: NOT, percent: 100, priceNative: 0.002 });
  assert.equal(rest.closed, true);
  assert.equal(store.quickPosition(NOT), null);
});

await check("الشراء السريع: واجهة الشريط وأزرار الصفوف وشريط الرسم", () => {
  resetQuick();
  const bar = quickBarHtml();
  assert.match(bar, /data-quick-toggle/);
  assert.match(bar, /data-quick-amount/);
  for (const preset of [0.5, 1, 5, 10]) assert.match(bar, new RegExp(`data-quick-preset="${preset}"`));
  assert.match(bar, /data-quick-mode/);
  assert.match(bar, /data-quick-slip/);

  const row = tokenRow({
    address: NOT, symbol: "NOT", name: "Notcoin", priceUsd: 2, priceNative: 0.002,
    change24h: 1, volume24h: 10, liquidityUsd: 100,
  });
  assert.match(row, /data-quick-buy/);
  assert.match(row, /data-price-native="0.002"/);

  /* زر البيع في الصفوف يجب أن يحمل عنوان العملة، وإلا فشل البيع الفوري. */
  executeInstantBuy({ token: { address: NOT, symbol: "NOT", name: "Notcoin", priceNative: 0.002, priceUsd: 2 }, amountTon: 1, slippage: 0.03 });
  const heldRow = tokenRow({
    address: NOT, symbol: "NOT", name: "Notcoin", priceUsd: 2, priceNative: 0.002,
    change24h: 1, volume24h: 10, liquidityUsd: 100,
  });
  assert.match(heldRow, /data-quick-sell="100"/);
  assert.match(heldRow, new RegExp(`data-address="${NOT}"`));
  store.patch({ quickPositions: [] });

  const strip = quickStripHtml({ address: NOT, symbol: "NOT", priceNative: 0.002, priceUsd: 2 });
  for (const value of [0.5, 1, 5]) assert.match(strip, new RegExp(`data-quick-strip-buy="${value}"`));
  for (const percent of [25, 50, 100]) assert.match(strip, new RegExp(`data-quick-strip-sell="${percent}"`));
  assert.match(strip, /qs-held/);
});

await check("الشراء السريع: مربوط في السوق والاستكشاف والمتابعة والإدراجات وصفحة العملة", async () => {
  for (const view of ["market", "explore", "watchlist", "presales", "token"]) {
    const source = await readFile(join(WEBAPP_DIR, "src", "views", `${view}.js`), "utf8");
    assert.match(source, /bindQuickBuy/, `${view}.js لا يربط الشراء السريع`);
  }
  const source = await readFile(join(WEBAPP_DIR, "src", "lib", "quick-buy.js"), "utf8");
  assert.doesNotMatch(source, /sendTransaction|signTransaction/, "الشراء السريع يجب ألا يوقّع أو يرسل");
  resetQuick();
});

/* 13) التداول الآلي: الإعدادات، الإشارات، الحاجز، والتنفيذ الورقي */
const makeCandles = (closes) => closes.map((close, index) => ({
  time: 1_700_000_000 + index * 300,
  open: index ? closes[index - 1] : close,
  high: Math.max(close, index ? closes[index - 1] : close) * 1.002,
  low: Math.min(close, index ? closes[index - 1] : close) * 0.998,
  close,
}));

await check("التداول الآلي: تطبيع الإعدادات وحدودها", () => {
  assert.deepEqual(normalizeBotSettings({}), DEFAULT_BOT_SETTINGS);

  const clamped = normalizeBotSettings({
    amountTon: 9999,
    stopLossPct: 0,
    takeProfitPct: 9999,
    strategy: "nope",
    pollMs: 1234,
    entryPrice: -5,
  });
  assert.equal(clamped.amountTon, MAX_BOT_AMOUNT_TON);
  assert.equal(clamped.stopLossPct, MIN_STOP_LOSS_PCT);
  assert.equal(clamped.takeProfitPct, MAX_TAKE_PROFIT_PCT);
  assert.equal(clamped.strategy, "ema");
  assert.equal(clamped.pollMs, 60_000);
  assert.equal(clamped.entryPrice, null);
  assert.equal(clamped.enabled, false);
  assert.equal(clamped.armed, false);
  assert.ok(MAX_STOP_LOSS_PCT >= MIN_STOP_LOSS_PCT);
});

await check("التداول الآلي: حاجز VITE_EXECUTION_ENABLED + تأكيد المستخدم", () => {
  /* في بيئة الاختبار لا يوجد المتغير: كل المسارات ورقية. */
  assert.equal(EXECUTION_ENABLED, false);
  assert.equal(executionMode(), "paper");
  assert.equal(executionMode({ enabled: false, armed: true }), "paper");
  assert.equal(executionMode({ enabled: true, armed: false }), "paper");
  assert.equal(executionMode({ enabled: true, armed: true }), "live");

  assert.doesNotThrow(() => assertLiveReady({ mode: "paper" }));
  assert.throws(() => assertLiveReady({ mode: "live" }), /VITE_EXECUTION_ENABLED/);

  const settings = normalizeBotSettings({ address: NOT, amountTon: 1 });
  const blocked = checkBotRisk({
    settings,
    mode: "live",
    wallet: { address: NOT, isMainnet: true },
    action: "buy",
  });
  assert.equal(blocked.ok, false);
  assert.match(blocked.reason, /VITE_EXECUTION_ENABLED/);

  const paper = checkBotRisk({ settings, mode: "paper", action: "buy" });
  assert.equal(paper.ok, true);
});

await check("التداول الآلي: إشارات EMA و RSI والأهداف ووقف الخسارة", () => {
  const base = normalizeBotSettings({ address: NOT, symbol: "NOT", amountTon: 1 });

  /* تقاطع EMA صاعد → شراء. */
  const upCloses = [
    ...Array.from({ length: 45 }, (_, i) => 100 - i * 0.3),
    ...Array.from({ length: 8 }, (_, i) => 87 + i * 0.5),
    200,
  ];
  const buy = evaluateBotSignal({ strategy: "ema", candles: makeCandles(upCloses), settings: base, position: null });
  assert.equal(buy.action, "buy");
  assert.equal(buy.indicators.cross, "up");

  /* تقاطع EMA هابط مع مركز قائم → بيع، بشرط ألا يسبقه وقف/هدف. */
  const downCloses = [
    ...Array.from({ length: 45 }, (_, i) => 100 + i * 0.3),
    ...Array.from({ length: 8 }, (_, i) => 113 - i * 0.5),
    60,
  ];
  const sellTrend = evaluateBotSignal({
    strategy: "ema",
    candles: makeCandles(downCloses),
    settings: base,
    position: { entryPriceUsd: 60 },
  });
  assert.equal(sellTrend.action, "sell");
  assert.equal(sellTrend.indicators.cross, "down");

  /* RSI: هبوط متواصل → تشبع بيعي → شراء. */
  const decline = Array.from({ length: 60 }, (_, i) => 100 - i * 0.8);
  const rsiBuy = evaluateBotSignal({ strategy: "rsi", candles: makeCandles(decline), settings: base, position: null });
  assert.equal(rsiBuy.action, "buy");
  assert.ok(rsiBuy.indicators.rsi <= 30);

  /* RSI: صعود متواصل مع مركز → تشبع شرائي → بيع. */
  const climb = Array.from({ length: 60 }, (_, i) => 100 + i * 0.8);
  const rsiSell = evaluateBotSignal({
    strategy: "rsi",
    candles: makeCandles(climb),
    settings: base,
    position: { entryPriceUsd: climb.at(-1) },
  });
  assert.equal(rsiSell.action, "sell");
  assert.ok(rsiSell.indicators.rsi >= 70);

  /* سعر دخول مستهدف: يُنفّذ فقط عند بلوغ السعر، ويطلب هدفاً إن غاب. */
  const priceNow = decline.at(-1);
  const targetHit = evaluateBotSignal({
    strategy: "target",
    candles: makeCandles(decline),
    settings: normalizeBotSettings({ address: NOT, entryPrice: priceNow + 1 }),
    position: null,
  });
  assert.equal(targetHit.action, "buy");
  const targetMissing = evaluateBotSignal({
    strategy: "target",
    candles: makeCandles(decline),
    settings: normalizeBotSettings({ address: NOT, entryPrice: priceNow - 1 }),
    position: null,
  });
  assert.equal(targetMissing.action, "hold");
  const noTarget = evaluateBotSignal({
    strategy: "target",
    candles: makeCandles(decline),
    settings: base,
    position: null,
  });
  assert.match(noTarget.reason, /هدف/);

  /* وقف الخسارة يتقدّم على أي إشارة أخرى. */
  const flat = Array.from({ length: 60 }, () => 100);
  const stopped = evaluateBotSignal({
    strategy: "ema",
    candles: makeCandles(flat),
    settings: normalizeBotSettings({ address: NOT, stopLossPct: 5, takeProfitPct: 20 }),
    position: { entryPriceUsd: 110 },
  });
  assert.equal(stopped.action, "sell");
  assert.match(stopped.reason, /وقف الخسارة/);

  /* جني الأرباح يليه. */
  const profited = evaluateBotSignal({
    strategy: "ema",
    candles: makeCandles(flat),
    settings: normalizeBotSettings({ address: NOT, stopLossPct: 5, takeProfitPct: 20 }),
    position: { entryPriceUsd: 80 },
  });
  assert.equal(profited.action, "sell");
  assert.match(profited.reason, /جني الأرباح/);

  /* بيانات ناقصة: لا قرار. */
  const thin = evaluateBotSignal({ strategy: "ema", candles: makeCandles([1, 2, 3]), settings: base });
  assert.equal(thin.action, "hold");
  assert.match(thin.reason, new RegExp(String(BOT_MIN_CANDLES)));
});

await check("التداول الآلي: تنفيذ ورقي وحساب الربح والمخاطر", () => {
  const settings = normalizeBotSettings({ address: NOT, symbol: "NOT", amountTon: 2 });
  const opened = paperFill({ side: "buy", settings, priceUsd: 0.5, at: 1_000 });
  assert.equal(opened.trade.mode, "paper");
  assert.equal(opened.position.amountTon, 2);
  assert.equal(opened.position.entryPriceUsd, 0.5);

  const closed = paperFill({ side: "sell", settings, priceUsd: 0.6, position: opened.position, at: 2_000 });
  assert.equal(closed.position, null);
  assert.ok(Math.abs(closed.trade.pnlPct - 20) < 1e-9);
  assert.ok(Math.abs(closed.trade.pnlTon - 0.4) < 1e-9);
  assert.throws(() => paperFill({ side: "sell", settings, priceUsd: 1, position: null }), /مركز/);

  /* التهدئة تمنع الدخول المتكرر ولا تمنع الخروج. */
  const cooling = checkBotRisk({ settings, action: "buy", lastTradeAt: Date.now() - 1000 });
  assert.equal(cooling.ok, false);
  assert.match(cooling.reason, /تهدئة/);
  assert.equal(checkBotRisk({ settings, action: "sell", lastTradeAt: Date.now() - 1000 }).ok, true);

  /* صفوف OHLCV تُطبَّع وتُصفّف وترفض الفاسد. */
  const rows = [[3, 3, 4, 2, 3.5, 10], [1, 1, 2, 0.5, 1.5, 5], [9, 1, 0, 2, 1, 1]];
  const parsed = botCandlesFromRows(rows);
  assert.equal(parsed.length, 2);
  assert.equal(parsed[0].time, 1);
  assert.equal(parsed[1].time, 3);

  const summary = botTradeSummary([opened.trade, closed.trade]);
  assert.equal(summary.closed, 1);
  assert.equal(summary.wins, 1);
  assert.equal(summary.winRate, 100);
});

await check("التداول الآلي: المخزن والواجهة والمسار", async () => {
  store.patchBotSettings({ amountTon: 3, strategy: "rsi" });
  assert.equal(store.botSettings().amountTon, 3);
  assert.equal(store.botSettings().strategy, "rsi");

  store.setBotPosition({ address: NOT, symbol: "NOT", amountTon: 3, entryPriceUsd: 0.4, openedAt: 5 });
  assert.equal(store.botPosition().address, NOT);
  store.setBotPosition(null);
  assert.equal(store.botPosition(), null);

  store.recordBotTrade({ id: "t1", side: "buy", address: NOT, symbol: "NOT", amountTon: 1, priceUsd: 1, at: 1 });
  store.recordBotTrade({ id: "t2", side: "sell", address: NOT, symbol: "NOT", amountTon: 1, priceUsd: 2, pnlPct: 100, pnlTon: 1, at: 2 });
  assert.equal(store.botTrades()[0].id, "t2");
  store.clearBotTrades();
  assert.equal(store.botTrades().length, 0);

  const main = await readFile(join(WEBAPP_DIR, "src", "main.js"), "utf8");
  assert.match(main, /bot: \(\) => import\("\.\/views\/bot\.js"\)/);
  assert.match(main, /initBotRunner\(\)/);
  const html = await readFile(join(WEBAPP_DIR, "index.html"), "utf8");
  assert.match(html, /href="#\/bot"/);
  assert.match(html, /التداول الآلي/);

  /* المحرّك النقي لا يرسل أو يوقّع شيئاً؛ الإرسال محصور في المحوّل المباشر. */
  const engine = await readFile(join(WEBAPP_DIR, "src", "lib", "bot.js"), "utf8");
  assert.doesNotMatch(engine, /sendTransaction|signTransaction/);
  const live = await readFile(join(WEBAPP_DIR, "src", "lib", "bot-live.js"), "utf8");
  assert.match(live, /sendTransaction/);
  assert.match(live, /EXECUTION_ENABLED/);
  assert.match(live, /Mainnet|isMainnet/);

  const view = await readFile(join(WEBAPP_DIR, "src", "views", "bot.js"), "utf8");
  assert.match(view, /runBotTick/);
  assert.match(view, /الوضع المباشر/);
  assert.match(view, /وقف الخسارة/);
});

/* الملخص */
const failed = results.filter((item) => !item.ok);
console.log(`\n${results.length - failed.length}/${results.length} اختباراً ناجحاً`);
if (failed.length) {
  console.log(`فشل: ${failed.map((item) => item.name).join(" · ")}`);
  process.exitCode = 1;
}
