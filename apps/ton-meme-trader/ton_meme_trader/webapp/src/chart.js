/* لوحة الرسم: شموع + حجم تداول + مؤشرات، مع إدارة الطلبات والفاصل الزمني. */

import { CandlestickSeries, HistogramSeries, createChart } from "lightweight-charts";
import { ChartIndicators } from "./indicators.js";
import { gecko } from "./lib/api.js";
import { PRICE_DECIMALS, fmtPrice } from "./lib/format.js";

export const TIMEFRAMES = [
  { id: "1m", label: "1د", timeframe: "minute", aggregate: 1 },
  { id: "5m", label: "5د", timeframe: "minute", aggregate: 5 },
  { id: "15m", label: "15د", timeframe: "minute", aggregate: 15 },
  { id: "1h", label: "1س", timeframe: "hour", aggregate: 1 },
  { id: "4h", label: "4س", timeframe: "hour", aggregate: 4 },
  { id: "1d", label: "1ي", timeframe: "day", aggregate: 1 },
];

/*
 * المدى الزمني المعروض: seconds = null يعني كامل التاريخ منذ إنشاء المجمع.
 * المدى الطويل يُحمّل عبر ترقيم عكسي (before_timestamp) بصفحات كاملة.
 */
export const RANGES = [
  /* 24س لا 1ي: وسم "1ي" محجوز لفاصل الشمعة اليومية، فلا يتكرر الزر نفسه مرتين. */
  { id: "1d", label: "24س", seconds: 86_400 },
  { id: "7d", label: "7ي", seconds: 7 * 86_400 },
  { id: "30d", label: "30ي", seconds: 30 * 86_400 },
  { id: "all", label: "كل التاريخ", seconds: null },
];

/* أدنى عدد شموع مرغوب في العرض قبل اعتبار المدى ضيّقاً على الفاصل المختار. */
export const MIN_CANDLES_PER_VIEW = 20;

const UNIT_SECONDS = { minute: 60, hour: 3_600, day: 86_400 };

/* طول الشمعة الواحدة بالثواني للفاصل المعطى. */
export function candleSeconds(timeframeId) {
  const config = TIMEFRAMES.find((tf) => tf.id === timeframeId) || TIMEFRAMES[0];
  return (UNIT_SECONDS[config.timeframe] || 60) * config.aggregate;
}

/*
 * يوسّع المدى عند اختيار فاصل كبير: اختيار شمعة يومية مع مدى 24س يعطي شمعة
 * واحدة، فتظهر لوحة شبه فارغة. نختار أصغر مدى يعرض MIN_CANDLES_PER_VIEW شمعة
 * على الأقل، ونترك "كل التاريخ" إن لم يكف أي مدى محدد.
 */
export function rangeForTimeframe(timeframeId, rangeId = "all") {
  const needed = candleSeconds(timeframeId) * MIN_CANDLES_PER_VIEW;
  const current = RANGES.find((item) => item.id === rangeId) || RANGES[0];
  if (current.seconds === null || current.seconds >= needed) return current.id;
  const fitted = RANGES.find((item) => item.seconds === null || item.seconds >= needed);
  return (fitted || RANGES[RANGES.length - 1]).id;
}

/* 1000 شمعة هي أقصى limit يقبله GeckoTerminal في الطلب الواحد. */
export const PAGE_LIMIT = 1000;
const MAX_HISTORY_PAGES = 12;
const MAX_CANDLES = PAGE_LIMIT * MAX_HISTORY_PAGES;

/* يدمج صفوف OHLCV الخام في خريطتين حسب الوقت (الصفحات قد تتقاطع). */
function ingestRows(rows, byTime, volumes) {
  for (const row of rows) {
    const time = Number(row[0]);
    const open = Number(row[1]);
    const high = Number(row[2]);
    const low = Number(row[3]);
    const close = Number(row[4]);
    const volume = Number(row[5]);
    if (![time, open, high, low, close].every(Number.isFinite)) continue;
    if (high < low) continue;
    byTime.set(time, { time, open, high, low, close });
    if (Number.isFinite(volume)) {
      volumes.set(time, {
        time,
        value: volume,
        color: close >= open ? "rgba(34,197,94,0.35)" : "rgba(239,68,68,0.35)",
      });
    }
  }
}

/*
 * ترقيم عكسي (backfill): نطلب صفحة كاملة (limit=1000) ثم نتقهقر إلى ما قبل أقدم
 * شمعة عبر before_timestamp، حتى بداية المدى أو تاريخ إنشاء المجمع.
 * fetchPage({ beforeTimestamp }) يعيد { rows }.
 */
export async function collectHistory(
  fetchPage,
  { start = null, poolCreatedAt = null, pageLimit = PAGE_LIMIT, maxPages = MAX_HISTORY_PAGES } = {},
) {
  const limit = Math.min(Math.max(Number(pageLimit) || PAGE_LIMIT, 1), PAGE_LIMIT);
  const byTime = new Map();
  const volumes = new Map();
  let before = null;
  let oldest = null;
  let pages = 0;
  let hasOlder = true;

  while (pages < maxPages) {
    const { rows = [] } = await fetchPage(before);
    if (!rows.length) {
      hasOlder = false;
      break;
    }
    pages += 1;
    ingestRows(rows, byTime, volumes);

    const times = rows.map((row) => Number(row[0])).filter(Number.isFinite);
    if (!times.length) {
      hasOlder = false;
      break;
    }
    const pageOldest = Math.min(...times);
    /* بلا تقدم فعلي للخلف: نوقف الترقيم لتفادي تكرار نفس الصفحة. */
    if (oldest !== null && pageOldest >= oldest) {
      hasOlder = false;
      break;
    }
    oldest = pageOldest;
    /*
     * لا نعتبر الصفحة القصيرة نهاية للتاريخ: GeckoTerminal قد يعيد أقل من limit
     * ومع ذلك يملك شموعًا أقدم عبر before_timestamp. النهاية تُعرف بصفحة فارغة
     * أو بثبات أقدم شمعة (أعلاه).
     */
    if (start !== null && oldest <= start) {
      hasOlder = false;
      break;
    }
    if (poolCreatedAt && oldest <= poolCreatedAt) {
      hasOlder = false;
      break;
    }
    if (byTime.size >= MAX_CANDLES) break;
    before = oldest - 1;
  }

  return {
    candles: [...byTime.values()].sort((a, b) => a.time - b.time),
    volumes,
    hasOlder,
    pages,
  };
}

/*
 * بيانات عرض احتياطية: تظهر فقط عندما يتعذر جلب الشموع الحقيقية (فشل شبكة،
 * حد طلبات، أو مجمع بلا تاريخ). تُوسم دائماً في شريط الحالة بأنها ليست أسعار
 * سوق، فلا تختلط بأي بيانات حقيقية.
 */

const MOCK_SEED = 20261116;
const MOCK_CANDLE_COUNT = 180;

/* مولّد شبه عشوائي ثابت البذرة: نفس المدخلات تُعطي نفس الشموع (قابل للاختبار). */
function seededRandom(seed) {
  let state = (Number(seed) >>> 0) || 1;
  return () => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state / 4294967296;
  };
}

const round8 = (value) => Number(Number(value).toFixed(8));

/**
 * شموع تجريبية متوافقة مع الفاصل والمدى المختارين.
 * price مرساة السعر الأخير (سعر العملة بالدولار إن توفّر)، فيبقى الرسم بمقياس واقعي.
 * يُعيد { candles, volumes } بنفس شكل بيانات GeckoTerminal بعد التطبيع.
 */
export function mockCandles({
  timeframeId = "1m",
  rangeId = "all",
  count = MOCK_CANDLE_COUNT,
  price = null,
  seed = MOCK_SEED,
  endTime = null,
} = {}) {
  const step = candleSeconds(timeframeId);
  const range = RANGES.find((item) => item.id === rangeId) || RANGES[RANGES.length - 1];
  const wanted = Math.max(Math.round(Number(count) || MOCK_CANDLE_COUNT), 24);
  /* المدى المحدد يحدّ عدد الشموع، فلا نرسم 180 شمعة داخل نافذة 24 ساعة للشمعة اليومية. */
  const span = range.seconds === null ? step * wanted : range.seconds;
  const total = Math.max(24, Math.min(wanted, Math.floor(span / step)));
  const stamp = Number.isFinite(Number(endTime)) ? Math.floor(Number(endTime)) : Math.floor(Date.now() / 1000);
  const lastTime = stamp - (stamp % step);
  const anchor = Number(price) > 0 ? Number(price) : 0.0012;
  const random = seededRandom(seed);

  /* مسار سعري نسبي ثم نُعيد تحجيمه كي يُطابق آخر إغلاق السعر المرجعي. */
  const path = [];
  let level = 1;
  for (let index = 0; index < total; index += 1) {
    level = Math.max(1e-6, level * (1 + (random() - 0.5) * 0.03));
    path.push(level);
  }
  const scale = anchor / path[path.length - 1];

  const candles = [];
  const volumes = new Map();
  for (let index = 0; index < total; index += 1) {
    const close = Math.max(round8(path[index] * scale), 1e-8);
    const previousClose = index === 0 ? close : Math.max(round8(path[index - 1] * scale), 1e-8);
    const open = Math.max(round8(previousClose * (1 + (random() - 0.5) * 0.004)), 1e-8);
    const high = Math.max(open, close, round8(Math.max(open, close) * (1 + random() * 0.006)));
    const low = Math.min(open, close, round8(Math.min(open, close) * (1 - random() * 0.006)));
    const time = lastTime - (total - 1 - index) * step;
    candles.push({ time, open, high, low, close });
    volumes.set(time, {
      time,
      value: Math.round(anchor * 1000 * (0.4 + random() * 1.6) * 100) / 100,
      color: close >= open ? "rgba(34,197,94,0.35)" : "rgba(239,68,68,0.35)",
    });
  }

  return { candles, volumes };
}

const CHART_THEME = {
  layout: {
    background: { color: "#0b111b" },
    textColor: "#8b9bb4",
    attributionLogo: true,
    fontFamily: "system-ui, -apple-system, 'Segoe UI', sans-serif",
  },
  grid: {
    vertLines: { color: "#141c29" },
    horzLines: { color: "#141c29" },
  },
  rightPriceScale: { borderColor: "#1e293b", scaleMargins: { top: 0.08, bottom: 0.08 } },
  timeScale: { borderColor: "#1e293b", timeVisible: true, secondsVisible: false, rightOffset: 4 },
  crosshair: {
    mode: 1,
    vertLine: { color: "#2c3b53", labelBackgroundColor: "#1b2536" },
    horzLine: { color: "#2c3b53", labelBackgroundColor: "#1b2536" },
  },
  localization: { locale: "en-US" },
};

export class ChartPanel {
  constructor({ container, indicatorContainer, statusEl, timeframe = "1m", range = "all", onState }) {
    this.container = container;
    this.indicatorContainer = indicatorContainer;
    this.statusEl = statusEl;
    this.onState = onState || (() => {});
    this.timeframe = timeframe;
    this.range = RANGES.some((item) => item.id === range) ? range : RANGES[0].id;
    this.pool = null;
    /* تاريخ إنشاء المجمع (ثواني) يحدّ "كل التاريخ" ويوقف الترقيم العكسي. */
    this.poolCreatedAt = null;
    this.chart = null;
    this.candleSeries = null;
    this.volumeSeries = null;
    this.indicators = null;
    this.resizeObserver = null;
    this.controller = null;
    this.requestId = 0;
    this.candles = [];
    this.volumes = new Map();
    this.hasOlder = false;
    this.loadingOlder = false;
    /* سعر مرجعي لتحجيم الشموع الاحتياطية، وعلامة أن المعروض بيانات عرض. */
    this.referencePrice = null;
    this.simulated = false;
    /* نؤجل fitContent حتى يعرف الرسم أبعاده الفعلية. */
    this.needsFit = false;
    this.size = { width: 0, height: 0 };
    this.onVisibleRange = (logicalRange) => {
      /* سحب لليسار بعد أقدم شمعة محمّلة: نجلب صفحة أقدم (backfill). */
      if (logicalRange && logicalRange.from < -1) this.loadOlder();
    };
  }

  setStatus(message, kind = "info") {
    if (!this.statusEl) return;
    this.statusEl.textContent = message;
    this.statusEl.dataset.kind = kind;
  }

  mount() {
    if (!this.container || this.chart) return;
    this.chart = createChart(this.container, {
      ...CHART_THEME,
      width: this.container.clientWidth || 600,
      height: this.container.clientHeight || 420,
    });

    this.candleSeries = this.chart.addSeries(CandlestickSeries, {
      upColor: "#22c55e",
      downColor: "#ef4444",
      borderUpColor: "#22c55e",
      borderDownColor: "#ef4444",
      wickUpColor: "#22c55e",
      wickDownColor: "#ef4444",
      priceLineVisible: false,
      priceFormat: {
        type: "price",
        precision: PRICE_DECIMALS,
        minMove: 10 ** -PRICE_DECIMALS,
      },
    });

    this.volumeSeries = this.chart.addSeries(HistogramSeries, {
      priceFormat: { type: "volume" },
      priceScaleId: "",
      lastValueVisible: false,
      priceLineVisible: false,
    });
    this.volumeSeries.priceScale().applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });

    this.indicators = new ChartIndicators({
      chart: this.chart,
      candleSeries: this.candleSeries,
      container: this.indicatorContainer,
    });

    this.resizeObserver = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect;
      if (!rect || rect.width <= 0 || rect.height <= 0) return;
      this.resize(rect.width, rect.height);
      /* أول أبعاد صالحة بعد وصول البيانات: نضبط المقياس مرة واحدة. */
      if (this.needsFit) this.fitView();
    });
    this.resizeObserver.observe(this.container);
    this.chart.timeScale().subscribeVisibleLogicalRangeChange(this.onVisibleRange);
  }

  setTimeframe(id) {
    if (!TIMEFRAMES.some((tf) => tf.id === id)) return;
    this.timeframe = id;
    /* وسّع المدى إن كان سيُظهر شمعتين فقط؛ نبلغ الواجهة كي تُحدّث الشرائح. */
    const fitted = rangeForTimeframe(id, this.range);
    if (fitted !== this.range) {
      this.range = fitted;
      this.onState?.({ range: fitted, rangeAdjusted: true });
    }
    if (this.pool) this.load();
    else this.refreshFallback();
  }

  setRange(id) {
    if (!RANGES.some((item) => item.id === id)) return;
    this.range = id;
    if (this.pool) this.load();
    else this.refreshFallback();
  }

  /* بلا مجمع حقيقي: نعيد توليد شموع العرض لتناسب الفاصل/المدى الجديد. */
  refreshFallback(reason = "لا يوجد مجمع تداول لهذه العملة") {
    if (!this.chart) return;
    this.showFallback(this.timeframeConfig(), reason);
  }

  async setPool(pool, { createdAt, priceUsd = null } = {}) {
    this.pool = pool;
    const created = createdAt ? Date.parse(createdAt) : NaN;
    this.poolCreatedAt = Number.isFinite(created) ? Math.floor(created / 1000) : null;
    this.referencePrice = Number(priceUsd) > 0 ? Number(priceUsd) : null;
    this.mount();
    await this.load();
  }

  /* يضبط أبعاد الرسم من القياس الفعلي ويتذكرها لتفادي تكرار لا معنى له. */
  resize(width, height) {
    if (!this.chart) return false;
    const w = Math.floor(Number(width) || 0);
    const h = Math.floor(Number(height) || 0);
    if (!(w > 0) || !(h > 0)) return false;
    if (w === this.size.width && h === this.size.height) return true;
    this.size = { width: w, height: h };
    this.chart.applyOptions({ width: w, height: h });
    return true;
  }

  /* عرض اللوحة قد يكون صفراً قبل التخطيط؛ نعيد المحاولة عند أول قياس صالح. */
  ensureSize() {
    const w = this.container?.clientWidth || 0;
    const h = this.container?.clientHeight || 0;
    return this.resize(w, h);
  }

  /*
   * تحجيم الرسم بعد كل تحديث بيانات: fitContent يضم الشموع كلها داخل العرض.
   * إن لم تُقس اللوحة بعد، نترك العلامة حتى يصل أول قياس من ResizeObserver.
   */
  fitView() {
    if (!this.chart || !this.candles.length) return;
    if (!this.ensureSize()) {
      this.needsFit = true;
      return;
    }
    this.needsFit = false;
    this.chart.timeScale().fitContent();
  }

  timeframeConfig() {
    return TIMEFRAMES.find((tf) => tf.id === this.timeframe) || TIMEFRAMES[0];
  }

  rangeConfig() {
    return RANGES.find((item) => item.id === this.range) || RANGES[0];
  }

  /* بداية المدى بالثواني: للمدى الكامل نستخدم تاريخ إنشاء المجمع إن توفّر. */
  rangeStart() {
    const range = this.rangeConfig();
    if (range.seconds === null) return this.poolCreatedAt;
    return Math.floor(Date.now() / 1000) - range.seconds;
  }

  applySeries() {
    this.candleSeries?.setData(this.candles);
    this.volumeSeries?.setData([...this.volumes.values()].sort((a, b) => a.time - b.time));
    this.indicators?.setData(this.candles);
  }

  /* يرسم البيانات الحالية ثم يضبط المقياس الزمني/السعري عليها. */
  renderCandles() {
    this.applySeries();
    this.fitView();
  }

  /*
   * عرض بيانات الشموع الاحتياطية عند فشل الجلب، مع توضيح السبب في شريط الحالة
   * كي لا يُفهم أنها أسعار سوق حقيقية.
   */
  showFallback(config = this.timeframeConfig(), reason = "") {
    const generated = mockCandles({
      timeframeId: this.timeframe,
      rangeId: this.range,
      price: this.referencePrice,
    });
    this.simulated = true;
    this.hasOlder = false;
    this.loadingOlder = false;
    this.candles = generated.candles;
    this.volumes = generated.volumes;
    this.renderCandles();
    this.setStatus(
      `بيانات عرض تجريبية (ليست أسعار سوق) · ${this.candles.length} شمعة · ${config.label}`
        + (reason ? ` — تعذر جلب الشموع: ${reason}` : ""),
      "warn",
    );
    this.onState?.({ loading: false, simulated: true, count: this.candles.length, reason });
    return this.candles;
  }

  paintStatus(config = this.timeframeConfig()) {
    const last = this.candles[this.candles.length - 1];
    if (!last) return;
    const clock = new Date().toLocaleTimeString("ar", { hour: "2-digit", minute: "2-digit" });
    const more = this.hasOlder ? " · اسحب لليسار لمزيد من التاريخ" : "";
    this.setStatus(
      `${this.candles.length} شمعة · ${config.label} · ${this.rangeConfig().label}`
        + ` · آخر سعر ${fmtPrice(last.close)} · حُدّث ${clock}${more}`,
      "success",
    );
  }

  async load() {
    if (!this.pool) {
      this.setStatus("لم يتم تحديد مجمع تداول لهذه العملة.");
      /* بلا مجمع: نعرض بيانات عرض بدل مساحة فارغة. */
      this.showFallback(this.timeframeConfig(), "لا يوجد مجمع تداول لهذه العملة");
      return;
    }
    this.mount();
    const config = this.timeframeConfig();
    const range = this.rangeConfig();
    const requestId = ++this.requestId;
    this.controller?.abort();
    this.controller = new AbortController();
    this.hasOlder = true;
    this.loadingOlder = false;
    this.setStatus(`جارٍ تحميل شموع ${config.label} · ${range.label}…`, "info");
    this.onState?.({ loading: true });

    const start = this.rangeStart();

    try {
      /* كل صفحة 1000 شمعة، ثم نتقهقر بـ before_timestamp حتى بداية المدى. */
      const history = await collectHistory(
        (beforeTimestamp) => gecko.ohlcv(this.pool, config.timeframe, config.aggregate, {
          limit: PAGE_LIMIT,
          beforeTimestamp,
          signal: this.controller.signal,
        }),
        { start, poolCreatedAt: this.poolCreatedAt },
      );
      if (requestId !== this.requestId || !this.chart) return;

      if (!history.candles.length) {
        this.showFallback(config, "لا تتوفر شموع تاريخية لهذا المجمع أو لهذا الفاصل على GeckoTerminal");
        return;
      }

      this.simulated = false;
      this.candles = history.candles;
      this.volumes = history.volumes;
      this.hasOlder = history.hasOlder;
      this.renderCandles();
      this.paintStatus(config);
      this.onState?.({ loading: false, empty: false, count: this.candles.length, pages: history.pages });
    } catch (error) {
      if (error?.name === "AbortError" || requestId !== this.requestId) return;
      const isMissing = /HTTP 404|غير صالح/.test(error?.message || "");
      this.showFallback(
        config,
        isMissing ? "المزود لا يدعم هذا المجمع" : error?.message || "تعذر تحميل الشموع",
      );
    }
  }

  /*
   * صفحة أقدم عند سحب الرسم لليسار: نطلب ما قبل أقدم شمعة محمّلة، ندمجها، ثم
   * نعيد موضع العرض بمقدار الشموع المضافة كي لا يقفز الرسم.
   */
  async loadOlder() {
    if (!this.pool || this.simulated) return;
    if (!this.chart || this.loadingOlder || !this.hasOlder || !this.candles.length) return;
    const config = this.timeframeConfig();
    const requestId = this.requestId;
    const before = this.candles[0].time - 1;
    const previous = this.chart.timeScale().getVisibleLogicalRange();
    this.loadingOlder = true;
    this.setStatus(`جارٍ تحميل شموع أقدم · ${config.label}…`, "info");

    try {
      const { rows } = await gecko.ohlcv(this.pool, config.timeframe, config.aggregate, {
        limit: PAGE_LIMIT,
        beforeTimestamp: before,
        signal: this.controller?.signal,
      });
      if (requestId !== this.requestId || !this.chart) return;
      if (!rows.length) {
        this.hasOlder = false;
        this.paintStatus(config);
        return;
      }

      const byTime = new Map(this.candles.map((candle) => [candle.time, candle]));
      const volumes = new Map(this.volumes);
      ingestRows(rows, byTime, volumes);
      const merged = [...byTime.values()].sort((a, b) => a.time - b.time);
      const added = merged.length - this.candles.length;
      this.candles = merged;
      this.volumes = volumes;

      if (this.poolCreatedAt && merged[0].time <= this.poolCreatedAt) this.hasOlder = false;

      this.applySeries();
      if (previous && added > 0 && this.ensureSize()) {
        this.chart.timeScale().setVisibleLogicalRange({
          from: previous.from + added,
          to: previous.to + added,
        });
      } else {
        this.fitView();
      }
      this.paintStatus(config);
      this.onState?.({ loading: false, empty: false, count: merged.length });
    } catch (error) {
      if (error?.name === "AbortError" || requestId !== this.requestId) return;
      this.setStatus(error?.message || "تعذر تحميل شموع أقدم.", "warn");
    } finally {
      this.loadingOlder = false;
    }
  }

  clearData() {
    this.candles = [];
    this.volumes = new Map();
    this.hasOlder = false;
    this.simulated = false;
    this.needsFit = false;
    this.candleSeries?.setData([]);
    this.volumeSeries?.setData([]);
    this.indicators?.setData([]);
  }

  destroy() {
    this.requestId += 1;
    this.controller?.abort();
    this.resizeObserver?.disconnect();
    this.resizeObserver = null;
    this.indicators?.destroy();
    this.indicators = null;
    this.chart?.timeScale().unsubscribeVisibleLogicalRangeChange(this.onVisibleRange);
    this.chart?.remove();
    this.chart = null;
    this.candleSeries = null;
    this.volumeSeries = null;
    this.container = null;
  }
}
