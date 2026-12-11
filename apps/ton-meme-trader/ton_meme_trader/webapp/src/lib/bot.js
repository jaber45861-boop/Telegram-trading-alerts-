/*
 * محرّك التداول الآلي: إعدادات، استراتيجيات (EMA/RSI/سعر مستهدف)، إدارة مخاطر،
 * وحاجز تنفيذ واحد بين الوضع الورقي والوضع المباشر.
 *
 * كل الدوال هنا نقية (بلا DOM ولا شبكة) كي تُختبر وحدها. التنفيذ الفعلي — ورقي
 * أو عبر المحفظة — يتم في bot-live.js والواجهة، ولا يمر إلا عبر executionMode()
 * وassertLiveReady(). الوضع الافتراضي ورقي دائماً.
 */

import {
  RSI_OVERBOUGHT,
  RSI_OVERSOLD,
  crossDirection,
  emaSeries,
  rsiSeries,
} from "./alerts.js";
import { EXECUTION_ENABLED } from "./execution-flag.js";

export const BOT_STRATEGIES = [
  {
    id: "ema",
    label: "تقاطع EMA 9/21",
    hint: "شراء عند تقاطع EMA السريع فوق البطيء، وبيع عند التقاطع الهابط.",
  },
  {
    id: "rsi",
    label: "RSI 14 (تشبع)",
    hint: "شراء عند التشبع البيعي 30 أو أقل، وبيع عند التشبع الشرائي 70 أو أعلى.",
  },
  {
    id: "target",
    label: "سعر دخول مستهدف",
    hint: "شراء عند وصول السعر إلى هدفك، والخروج بوقف الخسارة أو جني الأرباح.",
  },
];

export const BOT_STRATEGY_IDS = new Set(BOT_STRATEGIES.map((item) => item.id));

/* أقل عدد شموع يجعل EMA 21 و RSI 14 ذات معنى. */
export const BOT_MIN_CANDLES = 35;

export const MIN_BOT_AMOUNT_TON = 0.1;
export const MAX_BOT_AMOUNT_TON = 50;
export const MIN_STOP_LOSS_PCT = 1;
export const MAX_STOP_LOSS_PCT = 50;
export const MIN_TAKE_PROFIT_PCT = 1;
export const MAX_TAKE_PROFIT_PCT = 500;
export const BOT_POLL_OPTIONS = [30_000, 60_000, 120_000, 300_000];
export const DEFAULT_POLL_MS = 60_000;
export const BOT_COOLDOWN_MS = 3 * 60_000;
export const BOT_TRADES_LIMIT = 50;

export const DEFAULT_BOT_SETTINGS = {
  enabled: false,
  /* لا يُفعّل الوضع المباشر إلا بتأكيد صريح من المستخدم فوق متغير البيئة. */
  armed: false,
  strategy: "ema",
  address: "",
  symbol: "",
  amountTon: 1,
  stopLossPct: 8,
  takeProfitPct: 20,
  entryPrice: null,
  pollMs: DEFAULT_POLL_MS,
};

function clampNumber(value, min, max, fallback) {
  const number = Number(value);
  if (!Number.isFinite(number)) return fallback;
  return Math.min(Math.max(number, min), max);
}

function positiveOrNull(value) {
  const number = Number(value);
  return Number.isFinite(number) && number > 0 ? number : null;
}

/* يطبّع أي إعدادات محفوظة إلى نطاق آمن وقابل للاستخدام. */
export function normalizeBotSettings(raw = {}) {
  const source = raw && typeof raw === "object" ? raw : {};
  return {
    enabled: Boolean(source.enabled),
    armed: Boolean(source.armed),
    strategy: BOT_STRATEGY_IDS.has(source.strategy) ? source.strategy : DEFAULT_BOT_SETTINGS.strategy,
    address: typeof source.address === "string" ? source.address.trim() : "",
    symbol: typeof source.symbol === "string" ? source.symbol.slice(0, 24) : "",
    amountTon: clampNumber(source.amountTon, MIN_BOT_AMOUNT_TON, MAX_BOT_AMOUNT_TON, DEFAULT_BOT_SETTINGS.amountTon),
    stopLossPct: clampNumber(source.stopLossPct, MIN_STOP_LOSS_PCT, MAX_STOP_LOSS_PCT, DEFAULT_BOT_SETTINGS.stopLossPct),
    takeProfitPct: clampNumber(source.takeProfitPct, MIN_TAKE_PROFIT_PCT, MAX_TAKE_PROFIT_PCT, DEFAULT_BOT_SETTINGS.takeProfitPct),
    entryPrice: positiveOrNull(source.entryPrice),
    pollMs: BOT_POLL_OPTIONS.includes(Number(source.pollMs)) ? Number(source.pollMs) : DEFAULT_POLL_MS,
  };
}

/**
 * حاجز التنفيذ الوحيد: الوضع المباشر يتطلب متغير البيئة AND تأكيد المستخدم.
 * أي نقص في أحدهما يُرجع الوضع الورقي، فلا توجد طريقة لتجاوز الحاجز من الواجهة.
 */
export function executionMode({ enabled = EXECUTION_ENABLED, armed = false } = {}) {
  return Boolean(enabled) && Boolean(armed) ? "live" : "paper";
}

/* يرمي خطأ واضحاً إن حاول أحد تنفيذ صفقة مباشرة بلا شروطها كاملة. */
export function assertLiveReady({ mode, wallet } = {}) {
  if (mode !== "live") return;
  if (!EXECUTION_ENABLED) {
    throw new Error("التنفيذ الحقيقي معطّل: VITE_EXECUTION_ENABLED ليست true.");
  }
  /* محفظة المتصفح (TonConnect) اختيارية: البوت السحابي (api/cron.js) يعتمد
   * حصرياً على محفظة السيرفر (Server Mnemonic)، فيظل مفعّلاً حتى لو كانت
   * محفظة المتصفح غير متصلة. نرفض فقط المحفظة المتصلة على شبكة غير Mainnet. */
  if (wallet && !wallet.isMainnet) {
    throw new Error("المحفظة ليست على Mainnet؛ التداول المباشر مرفوض.");
  }
}

/* صفوف OHLCV من GeckoTerminal → شموع مرتّبة زمنياً كما تتوقعه المؤشرات. */
export function botCandlesFromRows(rows = []) {
  const map = new Map();
  for (const row of Array.isArray(rows) ? rows : []) {
    const time = Number(row?.[0]);
    const open = Number(row?.[1]);
    const high = Number(row?.[2]);
    const low = Number(row?.[3]);
    const close = Number(row?.[4]);
    if (![time, open, high, low, close].every(Number.isFinite)) continue;
    if (high < low || close <= 0) continue;
    map.set(time, { time, open, high, low, close });
  }
  return [...map.values()].sort((a, b) => a.time - b.time);
}

/**
 * قرار الدورة: بيع (خروج) يتقدّم دائماً على شراء (دخول)، ووقف الخسارة/جني
 * الأرباح يتقدّمان على إشارة الاستراتيجية.
 * position: { entryPriceUsd } أو null.
 */
export function evaluateBotSignal({ strategy = "ema", candles = [], settings = {}, position = null, price = null } = {}) {
  const list = Array.isArray(candles) ? candles : [];
  const last = list[list.length - 1] || null;
  /* السعر الحي يتقدّم على إغلاق آخر شمعة (مهم لوقف الخسارة وجني الأرباح). */
  const livePrice = Number(price) > 0 ? Number(price) : null;
  const current = livePrice ?? (Number(last?.close) > 0 ? Number(last.close) : null);
  const indicators = { emaFast: null, emaSlow: null, rsi: null, cross: null };
  const base = { action: "hold", price: current, indicators, hasPosition: Boolean(position) };

  if (current === null) return { ...base, reason: "لا يتوفر سعر حالي لهذه العملة." };
  if (list.length < BOT_MIN_CANDLES) {
    return { ...base, reason: `شموع غير كافية للتقييم (${list.length}/${BOT_MIN_CANDLES}).` };
  }

  const closes = list.map((candle) => Number(candle.close)).filter(Number.isFinite);
  const fast = emaSeries(closes, 9);
  const slow = emaSeries(closes, 21);
  const rsi = rsiSeries(closes, 14);
  indicators.emaFast = Number.isFinite(fast.at(-1)) ? fast.at(-1) : null;
  indicators.emaSlow = Number.isFinite(slow.at(-1)) ? slow.at(-1) : null;
  indicators.rsi = Number.isFinite(rsi.at(-1)) ? rsi.at(-1) : null;
  indicators.cross = crossDirection(fast.at(-2), slow.at(-2), fast.at(-1), slow.at(-1));

  /* الخروج أولاً: وقف الخسارة ثم جني الأرباح. */
  if (position) {
    const entry = Number(position.entryPriceUsd);
    const stopLoss = Number(settings.stopLossPct);
    const takeProfit = Number(settings.takeProfitPct);
    if (entry > 0 && stopLoss > 0 && current <= entry * (1 - stopLoss / 100)) {
      return { ...base, action: "sell", reason: `وقف الخسارة ${stopLoss}%` };
    }
    if (entry > 0 && takeProfit > 0 && current >= entry * (1 + takeProfit / 100)) {
      return { ...base, action: "sell", reason: `جني الأرباح ${takeProfit}%` };
    }
  }

  if (strategy === "ema") {
    if (indicators.cross === "up") {
      return { ...base, action: "buy", reason: "تقاطع EMA صاعد (9 فوق 21)" };
    }
    if (position && indicators.cross === "down") {
      return { ...base, action: "sell", reason: "تقاطع EMA هابط (9 تحت 21)" };
    }
  }

  if (strategy === "rsi" && indicators.rsi !== null) {
    if (!position && indicators.rsi <= RSI_OVERSOLD) {
      return { ...base, action: "buy", reason: `RSI ${indicators.rsi.toFixed(1)} ≤ ${RSI_OVERSOLD} (تشبع بيعي)` };
    }
    if (position && indicators.rsi >= RSI_OVERBOUGHT) {
      return { ...base, action: "sell", reason: `RSI ${indicators.rsi.toFixed(1)} ≥ ${RSI_OVERBOUGHT} (تشبع شرائي)` };
    }
  }

  if (strategy === "target") {
    const target = Number(settings.entryPrice);
    if (!position && !(target > 0)) {
      return { ...base, reason: "حدّد سعر دخول مستهدفاً أكبر من صفر." };
    }
    if (!position && current <= target) {
      return { ...base, action: "buy", reason: `بلغ السعر هدف الدخول ${target}` };
    }
  }

  return {
    ...base,
    reason: position ? "لا إشارة خروج؛ الاحتفاظ بالمركز الورقي." : "لا إشارة دخول حالياً.",
  };
}

/*
 * فحص المخاطر قبل أي تنفيذ: حدود المبلغ، تطابق العملة، التهدئة بين الصفقات،
 * وشروط الوضع المباشر. يعيد سبباً واضحاً بدل الرمي كي يُسجّل في الواجهة.
 */
export function checkBotRisk({
  settings,
  mode = "paper",
  wallet = null,
  position = null,
  lastTradeAt = 0,
  now = Date.now(),
  action = "hold",
} = {}) {
  if (!settings?.address) return { ok: false, reason: "اختر عملة للتداول الآلي أولاً." };

  const amount = Number(settings.amountTon);
  if (!(amount >= MIN_BOT_AMOUNT_TON && amount <= MAX_BOT_AMOUNT_TON)) {
    return {
      ok: false,
      reason: `المبلغ لكل صفقة يجب أن يكون بين ${MIN_BOT_AMOUNT_TON} و${MAX_BOT_AMOUNT_TON} GRAM.`,
    };
  }

  if (position && position.address
    && String(position.address).toLowerCase() !== String(settings.address).toLowerCase()) {
    return { ok: false, reason: "يوجد مركز مفتوح في عملة أخرى؛ أغلقه أولاً." };
  }

  /* التهدئة تمنع تكرار الدخول، لكنها لا تمنع الخروج من مركز قائم. */
  if (action === "buy" && now - Number(lastTradeAt || 0) < BOT_COOLDOWN_MS) {
    const wait = Math.ceil((BOT_COOLDOWN_MS - (now - Number(lastTradeAt || 0))) / 1000);
    return { ok: false, reason: `تهدئة بعد آخر صفقة: ${wait} ثانية.` };
  }

  if (mode === "live") {
    try {
      assertLiveReady({ mode, wallet });
    } catch (error) {
      return { ok: false, reason: error.message };
    }
  }

  return { ok: true, reason: "" };
}

/* تنفيذ ورقي: لا شبكة ولا محفظة ولا معاملة — فقط حساب ومركز محلي. */
export function paperFill({ side, settings, priceUsd, position = null, at = Date.now() }) {
  const price = Number(priceUsd);
  if (!(price > 0)) throw new Error("سعر غير صالح للتنفيذ الورقي.");
  const amountTon = Number(settings.amountTon);

  if (side === "buy") {
    if (!(amountTon > 0)) throw new Error("مبلغ الصفقة غير صالح.");
    return {
      trade: {
        id: `bot-${at}-buy`,
        side: "buy",
        mode: "paper",
        address: settings.address,
        symbol: settings.symbol || "—",
        amountTon,
        priceUsd: price,
        entryPriceUsd: price,
        pnlPct: null,
        pnlTon: null,
        reason: "دخول ورقي",
        at,
      },
      position: {
        address: settings.address,
        symbol: settings.symbol || "—",
        amountTon,
        entryPriceUsd: price,
        openedAt: at,
      },
    };
  }

  if (!position) throw new Error("لا يوجد مركز مفتوح للبيع.");
  const entry = Number(position.entryPriceUsd);
  const pnlPct = entry > 0 ? (price / entry - 1) * 100 : null;
  /* المحاكاة تفترض ثبات سعر GRAM، فالمتحصل يتبع تغيّر سعر العملة فقط. */
  const proceedsTon = Number(position.amountTon) * (entry > 0 ? price / entry : 1);
  return {
    trade: {
      id: `bot-${at}-sell`,
      side: "sell",
      mode: "paper",
      address: position.address,
      symbol: position.symbol || "—",
      amountTon: Number(position.amountTon),
      priceUsd: price,
      entryPriceUsd: entry,
      pnlPct: pnlPct === null ? null : Math.round(pnlPct * 100) / 100,
      pnlTon: Math.round((proceedsTon - Number(position.amountTon)) * 1e6) / 1e6,
      releasedTon: Math.round(proceedsTon * 1e6) / 1e6,
      reason: "خروج ورقي",
      at,
    },
    position: null,
  };
}

/* ملخص أداء المركز الحالي/المغلق للعرض في اللوحة. */
export function botPositionView(position, priceUsd) {
  if (!position) return null;
  const entry = Number(position.entryPriceUsd);
  const price = Number(priceUsd);
  const pnlPct = entry > 0 && price > 0 ? (price / entry - 1) * 100 : null;
  return {
    ...position,
    priceUsd: price > 0 ? price : null,
    pnlPct: pnlPct === null ? null : Math.round(pnlPct * 100) / 100,
  };
}

export function botTradeSummary(trades = []) {
  const list = Array.isArray(trades) ? trades : [];
  const closed = list.filter((trade) => trade.side === "sell" && Number.isFinite(Number(trade.pnlTon)));
  const wins = closed.filter((trade) => Number(trade.pnlTon) > 0).length;
  return {
    count: list.length,
    closed: closed.length,
    wins,
    winRate: closed.length ? Math.round((wins / closed.length) * 100) : null,
    pnlTon: Math.round(closed.reduce((sum, trade) => sum + Number(trade.pnlTon), 0) * 1e6) / 1e6,
  };
}
