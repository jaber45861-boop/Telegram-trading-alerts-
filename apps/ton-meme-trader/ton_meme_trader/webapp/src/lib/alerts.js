/*
 * محرك إشعارات المتابعة: يكتشف التريند الصاعد/الهابط، تقاطع EMA9/EMA21،
 * تشبع RSI، انفجار الحجم، والأهداف السعرية. منطق نقي بلا DOM ليكون قابلاً
 * للاختبار، مع جلب مجمّع للأسعار وشموع 5 دقائق لكل عملة متابعة.
 */

import { dex, gecko } from "./api.js";
import { fmtUsd, shortAddress } from "./format.js";

export const ALERT_HISTORY_LIMIT = 50;
export const MAX_TECHNICAL_TOKENS = 10;
export const MAX_WATCHED_TOKENS = 50;
export const VOLUME_SPIKE_RATIO = 2.5;
export const RSI_OVERBOUGHT = 70;
export const RSI_OVERSOLD = 30;
export const MIN_CANDLES = 35;

export const DEFAULT_ALERT_SETTINGS = {
  enabled: true,
  sensitivity: 5,
  intervalMs: 45_000,
  cooldownMs: 15 * 60_000,
  sound: false,
  browserNotifications: false,
};

/* حساسية التريند المتاحة في الواجهة: نسبة تغيير السعر في 5 دقائق/ساعة. */
export const SENSITIVITY_OPTIONS = [3, 5, 10];

/* فترات الفحص المتاحة في الواجهة (الافتراضي 45 ثانية). */
export const INTERVAL_OPTIONS = [30_000, 45_000, 120_000, 300_000];

export const ALERT_TYPES = {
  targetAbove: { label: "وصول لهدف الصعود", icon: "🎯", tone: "up" },
  targetBelow: { label: "وصول لهدف الهبوط", icon: "🎯", tone: "down" },
  pump: { label: "تريند صاعد", icon: "🚀", tone: "up" },
  dump: { label: "تريند هابط", icon: "⚠️", tone: "down" },
  emaBull: { label: "تقاطع EMA صاعد", icon: "📈", tone: "up" },
  emaBear: { label: "تقاطع EMA هابط", icon: "📉", tone: "down" },
  rsiOverbought: { label: "تشبع شرائي", icon: "📊", tone: "warn" },
  rsiOversold: { label: "تشبع بيعي", icon: "📊", tone: "warn" },
  volumeSpike: { label: "انفجار في الحجم", icon: "🔊", tone: "warn" },
};

export const TREND_LABELS = { up: "صاعد", down: "هابط", flat: "محايد" };

/* Number(null) و Number("") يساويان صفراً، وهذا خطر على الأسعار والأهداف. */
const num = (value) => {
  if (value === null || value === undefined || value === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
};

const positive = (value) => {
  const n = num(value);
  return n !== null && n > 0 ? n : null;
};

const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
const lower = (value) => String(value || "").toLowerCase();

export function normalizeAlertSettings(raw = {}) {
  const source = raw && typeof raw === "object" ? raw : {};
  const sensitivity = num(source.sensitivity);
  return {
    enabled: source.enabled === undefined ? DEFAULT_ALERT_SETTINGS.enabled : Boolean(source.enabled),
    sensitivity: SENSITIVITY_OPTIONS.includes(sensitivity)
      ? sensitivity
      : sensitivity !== null && sensitivity >= 1 && sensitivity <= 50
        ? sensitivity
        : DEFAULT_ALERT_SETTINGS.sensitivity,
    intervalMs: clamp(
      num(source.intervalMs) || DEFAULT_ALERT_SETTINGS.intervalMs,
      20_000,
      900_000,
    ),
    cooldownMs: clamp(
      num(source.cooldownMs) || DEFAULT_ALERT_SETTINGS.cooldownMs,
      60_000,
      86_400_000,
    ),
    sound: Boolean(source.sound),
    browserNotifications: Boolean(source.browserNotifications),
  };
}

export function fmtInterval(ms) {
  const seconds = Math.round(num(ms) / 1000);
  if (!Number.isFinite(seconds) || seconds <= 0) return "—";
  if (seconds < 60) return `${seconds} ثانية`;
  const minutes = Math.round(seconds / 60);
  if (minutes === 1) return "دقيقة";
  if (minutes === 2) return "دقيقتان";
  if (minutes <= 10) return `${minutes} دقائق`;
  return `${minutes} دقيقة`;
}

export function fmtAlertAge(at, now = Date.now()) {
  const stamp = num(at);
  if (stamp === null) return "—";
  const diff = Math.max(0, now - stamp);
  if (diff < 60_000) return "الآن";
  const minutes = Math.floor(diff / 60_000);
  if (minutes < 60) return `قبل ${minutes} د`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `قبل ${hours} س`;
  return `قبل ${Math.floor(hours / 24)} ي`;
}

export function cooldownKey(address, type) {
  return `${lower(address)}:${type}`;
}

/* الإشعار متاح إذا لم يُطلق خلال نافذة التهدئة نفسها. */
export function isCooling(cooldowns, key, cooldownMs, now = Date.now()) {
  const last = Number(cooldowns?.[key]);
  if (!Number.isFinite(last)) return false;
  return now - last < Math.max(0, Number(cooldownMs) || 0);
}

/* ترمي مفاتيح التهدئة القديمة كي لا يتضخم التخزين المحلي. */
export function pruneCooldowns(cooldowns, now = Date.now(), maxAge = 7 * 86_400_000) {
  const out = {};
  for (const [key, at] of Object.entries(cooldowns || {})) {
    const stamp = Number(at);
    if (!Number.isFinite(stamp) || stamp <= 0) continue;
    if (now - stamp > maxAge) continue;
    out[key] = stamp;
  }
  return out;
}

/* يتعامل مع صفوف GeckoTerminal [t,o,h,l,c,v] وكائنات الشموع معاً. */
export function normalizeCandles(rows) {
  if (!Array.isArray(rows)) return [];
  const map = new Map();
  for (const row of rows) {
    const time = num(Array.isArray(row) ? row[0] : row?.time);
    const open = num(Array.isArray(row) ? row[1] : row?.open);
    const high = num(Array.isArray(row) ? row[2] : row?.high);
    const low = num(Array.isArray(row) ? row[3] : row?.low);
    const close = num(Array.isArray(row) ? row[4] : row?.close);
    const volume = num(Array.isArray(row) ? row[5] : row?.volume) ?? 0;
    if (time === null || open === null || high === null || low === null || close === null) continue;
    if (close <= 0 || high < low) continue;
    map.set(time, { time, open, high, low, close, volume });
  }
  return [...map.values()].sort((a, b) => a.time - b.time);
}

/*
 * تغيّر السعر من الشموع: بعض أزواج TON منخفضة النشاط لا تعيد m5/h1 في
 * DexScreener، فنستنتجها من شموع 5 دقائق مع رفض الشموع القديمة.
 */
export function candleChanges(candles, now = Date.now()) {
  const list = normalizeCandles(candles);
  if (!list.length) return { change5m: null, change1h: null };

  const latest = list.at(-1);
  const lastMs = latest.time > 1e12 ? latest.time : latest.time * 1000;
  const percent = (barsAgo) => {
    if (list.length <= barsAgo) return null;
    const previous = list.at(-1 - barsAgo).close;
    if (!(previous > 0) || !(latest.close > 0)) return null;
    return ((latest.close - previous) / previous) * 100;
  };

  return {
    change5m: lastMs > now - 15 * 60_000 ? percent(1) : null,
    change1h: lastMs > now - 2 * 3_600_000 ? percent(12) : null,
  };
}

/* EMA مطابق لحساب المؤشرات في الواجهة (نفس بذرة SMA ونفس ألفا). */
export function emaSeries(values, period) {
  const list = (Array.isArray(values) ? values : []).map(Number);
  const length = Math.max(1, Math.floor(Number(period) || 0));
  if (list.length < length || length < 1 || list.some((value) => !Number.isFinite(value))) return [];
  const alpha = 2 / (length + 1);
  let previous = list.slice(0, length).reduce((sum, value) => sum + value, 0) / length;
  const out = [previous];
  for (let index = length; index < list.length; index += 1) {
    previous = list[index] * alpha + previous * (1 - alpha);
    out.push(previous);
  }
  return out;
}

/* RSI-14 بطريقة Wilder، مطابق لـ rsiValues في indicators.js. */
export function rsiSeries(values, period = 14) {
  const list = (Array.isArray(values) ? values : []).map(Number);
  const length = Math.max(1, Math.floor(Number(period) || 14));
  if (list.length <= length || list.some((value) => !Number.isFinite(value))) return [];

  let gains = 0;
  let losses = 0;
  for (let index = 1; index <= length; index += 1) {
    const change = list[index] - list[index - 1];
    gains += Math.max(change, 0);
    losses += Math.max(-change, 0);
  }

  let averageGain = gains / length;
  let averageLoss = losses / length;
  const value = () => {
    if (averageLoss === 0) return averageGain === 0 ? 50 : 100;
    return 100 - 100 / (1 + averageGain / averageLoss);
  };

  const out = [value()];
  for (let index = length + 1; index < list.length; index += 1) {
    const change = list[index] - list[index - 1];
    averageGain = (averageGain * (length - 1) + Math.max(change, 0)) / length;
    averageLoss = (averageLoss * (length - 1) + Math.max(-change, 0)) / length;
    out.push(value());
  }
  return out;
}

export function crossDirection(previousFast, previousSlow, fast, slow) {
  const values = [previousFast, previousSlow, fast, slow].map(num);
  if (values.some((value) => value === null)) return null;
  const previous = values[0] - values[1];
  const current = values[2] - values[3];
  if (previous <= 0 && current > 0) return "up";
  if (previous >= 0 && current < 0) return "down";
  return null;
}

/* حالة التريند المعروضة في صفوف المتابعة: صاعد / هابط / محايد. */
export function classifyTrend({ change5m, change1h, emaBull } = {}, sensitivity = 5) {
  const threshold = Math.max(0.5, Number(sensitivity) || 5);
  const m5 = num(change5m);
  const h1 = num(change1h);

  if ((m5 !== null && m5 >= threshold) || (h1 !== null && h1 >= threshold)) return "up";
  if ((m5 !== null && m5 <= -threshold) || (h1 !== null && h1 <= -threshold)) return "down";

  /* حركة أضعف من العتبة تبقى اتجاه تريند فقط إذا اتفقت مع موضع EMA9. */
  if (emaBull === true && (h1 ?? 0) >= 0 && (m5 ?? 0) >= 0) return "up";
  if (emaBull === false && (h1 ?? 0) <= 0 && (m5 ?? 0) <= 0) return "down";
  return "flat";
}

function moveLabel(value) {
  const n = num(value) || 0;
  return `${n > 0 ? "+" : ""}${n.toFixed(1)}%`;
}

/**
 * يقيّم لقطة واحدة (سعر + تغييرات + شموع + أهداف) ويعيد الإشعارات الجديدة
 * بعد تطبيق التهدئة، مع مؤشرات الحالة لشارة التريند.
 */
export function evaluateSnapshot(snapshot = {}, {
  sensitivity = DEFAULT_ALERT_SETTINGS.sensitivity,
  cooldownMs = DEFAULT_ALERT_SETTINGS.cooldownMs,
  now = Date.now(),
  cooldowns = {},
} = {}) {
  const address = snapshot.address;
  const alerts = [];
  const price = num(snapshot.priceUsd);
  const candles = normalizeCandles(snapshot.candles);
  const derived = candleChanges(candles, now);
  const change5m = num(snapshot.change5m) ?? derived.change5m;
  const change1h = num(snapshot.change1h) ?? derived.change1h;
  /* إشارات الشموع القديمة (عملة راكدة) لا تُعتبر ترينداً حالياً. */
  const lastCandle = candles.at(-1);
  const lastCandleMs = lastCandle
    ? lastCandle.time > 1e12 ? lastCandle.time : lastCandle.time * 1000
    : 0;
  const freshCandles = lastCandleMs > now - 45 * 60_000;
  const targetAbove = positive(snapshot.targetAbove);
  const targetBelow = positive(snapshot.targetBelow);
  const closes = candles.map((candle) => candle.close);

  const ema9 = emaSeries(closes, 9);
  const ema21 = emaSeries(closes, 21);
  const fast = ema9.length ? ema9.at(-1) : null;
  const slow = ema21.length ? ema21.at(-1) : null;
  const fastPrevious = ema9.length > 1 ? ema9.at(-2) : null;
  const slowPrevious = ema21.length > 1 ? ema21.at(-2) : null;
  const rsi = rsiSeries(closes, 14);
  const rsiLast = rsi.length ? rsi.at(-1) : null;
  const rsiPrevious = rsi.length > 1 ? rsi.at(-2) : null;
  const emaBull = freshCandles && Number.isFinite(fast) && Number.isFinite(slow) ? fast > slow : null;

  const symbol = snapshot.symbol || shortAddress(address, 4, 4);
  const threshold = Math.max(0.5, Number(sensitivity) || DEFAULT_ALERT_SETTINGS.sensitivity);

  if (!address) {
    return {
      alerts,
      trend: "flat",
      indicators: { priceUsd: price, change5m, change1h, rsi: rsiLast, ema9: fast, ema21: slow, emaBull, volumeRatio: null },
    };
  }

  const push = (type, message, extra = {}) => {
    const meta = ALERT_TYPES[type];
    if (!meta) return;
    const key = cooldownKey(address, type);
    if (isCooling(cooldowns, key, cooldownMs, now)) return;
    alerts.push({
      id: `${key}:${now}`,
      key,
      type,
      title: `${meta.icon} ${meta.label} · ${symbol}`,
      message,
      tone: extra.tone || meta.tone,
      icon: meta.icon,
      label: meta.label,
      address,
      symbol,
      pairAddress: snapshot.pairAddress || null,
      priceUsd: price,
      at: now,
      meta: extra.meta || {},
    });
  };

  /* 1) الأهداف السعرية المخصّصة: أولوية أعلى لأنها قرار المستخدم نفسه. */
  if (price !== null && price > 0 && targetAbove !== null && price >= targetAbove) {
    push("targetAbove", `${symbol} وصل ${fmtUsd(price)} وتجاوز هدف الصعود ${fmtUsd(targetAbove)}.`);
  }
  if (price !== null && price > 0 && targetBelow !== null && price <= targetBelow) {
    push("targetBelow", `${symbol} هبط إلى ${fmtUsd(price)} ووصل هدف الهبوط ${fmtUsd(targetBelow)}.`);
  }

  /* 2) صعود/هبوط حاد في 5 دقائق أو ساعة. */
  const surge5 = change5m !== null && change5m >= threshold;
  const surge1h = change1h !== null && change1h >= threshold;
  if (surge5 || surge1h) {
    const use5m = surge5 && (!surge1h || Math.abs(change5m) >= Math.abs(change1h));
    push("pump", `${symbol} ارتفع ${moveLabel(use5m ? change5m : change1h)} خلال ${use5m ? "آخر 5 دقائق" : "آخر ساعة"}.`);
  }

  const drop5 = change5m !== null && change5m <= -threshold;
  const drop1h = change1h !== null && change1h <= -threshold;
  if (drop5 || drop1h) {
    const use5m = drop5 && (!drop1h || Math.abs(change5m) >= Math.abs(change1h));
    push("dump", `${symbol} هبط ${moveLabel(use5m ? change5m : change1h)} خلال ${use5m ? "آخر 5 دقائق" : "آخر ساعة"}.`);
  }

  /* 3) تقاطع EMA9 مع EMA21 على شموع 5 دقائق حديثة. */
  if (freshCandles && candles.length >= MIN_CANDLES) {
    const cross = crossDirection(fastPrevious, slowPrevious, fast, slow);
    if (cross === "up") {
      push("emaBull", `تقاطع EMA9 فوق EMA21 عند ${price !== null ? fmtUsd(price) : "السعر الحالي"} — زخم صاعد قصير المدى.`);
    } else if (cross === "down") {
      push("emaBear", `تقاطع EMA9 تحت EMA21 عند ${price !== null ? fmtUsd(price) : "السعر الحالي"} — زخم هابط قصير المدى.`);
    }
  }

  /* 4) تشبع RSI عند عبور 70 أو 30. */
  if (freshCandles && rsiPrevious !== null && rsiLast !== null) {
    if (rsiPrevious < RSI_OVERBOUGHT && rsiLast >= RSI_OVERBOUGHT) {
      push("rsiOverbought", `RSI-14 بلغ ${rsiLast.toFixed(1)} — تشبع شرائي واحتمال تصحيح.`);
    } else if (rsiPrevious > RSI_OVERSOLD && rsiLast <= RSI_OVERSOLD) {
      push("rsiOversold", `RSI-14 هبط إلى ${rsiLast.toFixed(1)} — تشبع بيعي واحتمال ارتداد.`);
    }
  }

  /* 5) انفجار حجم: آخر شمعة 5 دقائق مقابل متوسط 20 شمعة سابقة. */
  let volumeRatio = null;
  if (freshCandles && candles.length >= 6) {
    const last = candles.at(-1);
    const window = candles.slice(-21, -1);
    const average = window.reduce((sum, candle) => sum + candle.volume, 0) / window.length;
    volumeRatio = average > 0 ? last.volume / average : null;
    if (volumeRatio !== null && volumeRatio >= VOLUME_SPIKE_RATIO && last.volume > 0) {
      push("volumeSpike", `حجم آخر 5 دقائق ${volumeRatio.toFixed(1)}× متوسطه (${fmtUsd(last.volume, { compact: true })}).`,
        { tone: last.close >= last.open ? "up" : "down", meta: { ratio: volumeRatio } });
    }
  }

  return {
    alerts,
    trend: classifyTrend({ change5m, change1h, emaBull }, threshold),
    indicators: {
      priceUsd: price,
      change5m,
      change1h,
      rsi: rsiLast,
      ema9: fast,
      ema21: slow,
      emaBull,
      volumeRatio,
    },
  };
}

/* جلب مجمّع واحد للأسعار ثم شموع 5 دقائق لعدد محدود من العملات. */
async function defaultPairs(addresses, { signal } = {}) {
  return dex.pairsForAddresses(addresses, { signal });
}

async function defaultPools(address, { signal } = {}) {
  return gecko.tokenPools(address, { signal });
}

async function defaultCandles(pool, { signal } = {}) {
  const { rows } = await gecko.ohlcv(pool, "minute", 5, { limit: 120, signal });
  return rows;
}

async function mapLimit(items, limit, worker) {
  const queue = [...items];
  const runners = Array.from({ length: Math.min(limit, queue.length) }, async () => {
    while (queue.length) {
      const item = queue.shift();
      await worker(item);
    }
  });
  await Promise.all(runners);
}

/**
 * فحص دورة كاملة: أسعار كل المتابعة دفعة واحدة، ثم مؤشرات فنية لأول
 * maxTechnical عملة لها مجمع. الأعطال تُجمع في errors ولا تُسقط الدورة.
 */
export async function runAlertScan({
  tokens = [],
  settings = {},
  targets = {},
  cooldowns = {},
  now = Date.now(),
  signal,
  fetchers = {},
  maxTechnical = MAX_TECHNICAL_TOKENS,
} = {}) {
  const config = normalizeAlertSettings(settings);
  const list = (Array.isArray(tokens) ? tokens : [])
    .filter((token) => token?.address)
    .slice(0, MAX_WATCHED_TOKENS);
  const errors = [];

  if (!list.length) {
    return { alerts: [], states: {}, scannedAt: now, errors, technicalCount: 0 };
  }

  let pairs;
  try {
    pairs = await (fetchers.pairs || defaultPairs)(list.map((token) => token.address), { signal });
  } catch (error) {
    return {
      alerts: [],
      states: {},
      scannedAt: now,
      errors: [{ stage: "prices", message: error?.message || "تعذر جلب أسعار المتابعة." }],
      technicalCount: 0,
    };
  }
  if (!(pairs instanceof Map)) pairs = new Map(Object.entries(pairs || {}));

  const technical = list
    .filter((token) => pairs.get(lower(token.address))?.pairAddress)
    .slice(0, Math.max(0, maxTechnical));

  const poolFor = fetchers.pools || defaultPools;
  const candlesFor = fetchers.candles || defaultCandles;
  const candleMap = new Map();

  await mapLimit(technical, 3, async (token) => {
    const key = lower(token.address);
    try {
      const pools = await poolFor(token.address, { signal });
      const pool = Array.isArray(pools) ? pools.find((item) => item?.poolAddress) : pools;
      if (!pool?.poolAddress) return;
      const rows = await candlesFor(pool.poolAddress, { signal });
      candleMap.set(key, normalizeCandles(rows));
    } catch (error) {
      errors.push({
        stage: "candles",
        address: token.address,
        message: error?.message || "تعذر جلب شموع العملة.",
      });
    }
  });

  const alerts = [];
  const states = {};

  for (const token of list) {
    const key = lower(token.address);
    const live = pairs.get(key) || null;
    const target = targets[key] || targets[token.address] || {};
    const snapshot = {
      address: token.address,
      symbol: token.symbol,
      pairAddress: live?.pairAddress || token.pairAddress || null,
      priceUsd: live?.priceUsd ?? null,
      change5m: live?.change5m ?? null,
      change1h: live?.change1h ?? null,
      targetAbove: target.targetAbove ?? null,
      targetBelow: target.targetBelow ?? null,
      candles: candleMap.get(key) || [],
    };

    const result = evaluateSnapshot(snapshot, {
      sensitivity: config.sensitivity,
      cooldownMs: config.cooldownMs,
      now,
      cooldowns,
    });

    alerts.push(...result.alerts);
    states[key] = {
      ...result.indicators,
      trend: result.trend,
      symbol: token.symbol || "—",
      scannedAt: now,
    };
  }

  return { alerts, states, scannedAt: now, errors, technicalCount: technical.length };
}
