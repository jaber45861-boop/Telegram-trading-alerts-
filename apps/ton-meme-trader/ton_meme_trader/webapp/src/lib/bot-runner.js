/*
 * مشغّل التداول الآلي: حلقة فحص واحدة تعمل خارج صفحات التطبيق، فتبقى الإشارات
 * تُقيَّم أثناء التنقل. يقرأ الشموع من GeckoTerminal، يقيّم الاستراتيجية، ثم
 * ينفّذ عبر paperFill (افتراضياً) أو bot-live عند تحقّق كل شروط التنفيذ.
 */

import { gecko } from "./api.js";
import { store } from "./store.js";
import { currentWallet } from "./wallet.js";
import {
  botCandlesFromRows,
  botPositionView,
  checkBotRisk,
  evaluateBotSignal,
  executionMode,
  paperFill,
} from "./bot.js";
import { toast } from "./ui.js";
import { notifyUnified } from "./unified-notify.js";

const POOL_TTL_MS = 60_000;
const SNAPSHOT_KEYS = [
  "enabled", "mode", "state", "reason", "error", "priceUsd", "candles",
  "indicators", "position", "lastAt", "lastTradeAt",
];

let timer = null;
let ticking = false;
let lastConfigKey = "";
const poolCache = new Map();
const candleCache = new Map();
const listeners = new Set();

let snapshot = {
  enabled: false,
  mode: "paper",
  state: "idle",
  reason: "البوت متوقف.",
  error: null,
  priceUsd: null,
  candles: 0,
  indicators: { emaFast: null, emaSlow: null, rsi: null, cross: null },
  position: null,
  lastAt: null,
  lastTradeAt: null,
};

export function botSnapshot() {
  return snapshot;
}

export function subscribeBot(listener) {
  listeners.add(listener);
  listener(snapshot);
  return () => listeners.delete(listener);
}

function emit(partial = {}) {
  snapshot = { ...snapshot, ...partial };
  for (const key of Object.keys(snapshot)) {
    if (!SNAPSHOT_KEYS.includes(key)) delete snapshot[key];
  }
  for (const listener of listeners) {
    try {
      listener(snapshot);
    } catch (error) {
      console.error("bot listener failed", error);
    }
  }
}

/* مجمع التداول الأنسب: أعلى سيولة وله سعر حي. يُكاش دقيقة واحدة. */
async function resolvePool(address) {
  const key = String(address || "").toLowerCase();
  const cached = poolCache.get(key);
  if (cached && Date.now() - cached.at < POOL_TTL_MS) return cached.pool;
  const pools = await gecko.tokenPools(address);
  const pool = (pools || []).find((item) => item.poolAddress && Number(item.priceUsd) > 0) || null;
  poolCache.set(key, { at: Date.now(), pool });
  return pool;
}

function clearTimer() {
  if (timer) clearInterval(timer);
  timer = null;
}

/* يزامن الحلقة مع إعدادات المخزن: تتغير فقط عند تغيّر التشغيل أو الفاصل. */
function schedule(settings) {
  const key = `${settings.enabled ? "on" : "off"}:${settings.pollMs}:${settings.address}:${settings.strategy}:${settings.armed ? "live" : "paper"}`;
  if (key === lastConfigKey) return;
  lastConfigKey = key;
  clearTimer();
  emit({
    enabled: Boolean(settings.enabled),
    mode: executionMode({ armed: settings.armed }),
    state: settings.enabled ? (snapshot.state === "idle" ? "watching" : snapshot.state) : "idle",
    reason: settings.enabled ? snapshot.reason : "البوت متوقف.",
    position: botPositionView(store.botPosition(), snapshot.priceUsd),
  });
  if (!settings.enabled) return;
  runBotTick();
  timer = setInterval(() => {
    runBotTick().catch((error) => console.error("bot tick failed", error));
  }, settings.pollMs);
}

/**
 * دورة تقييم واحدة. force=true يتجاهل حالة الإيقاف (زر «تقييم الآن»)، لكنه
 * لا ينفّذ صفقة وهو متوقف — التنفيذ يحتاج تشغيلاً فعلياً.
 */
export async function runBotTick({ force = false } = {}) {
  const settings = store.botSettings();
  if (!settings.enabled && !force) return snapshot;
  if (ticking) return snapshot;
  if (!settings.address) {
    emit({ state: "error", error: "لم تُحدَّد عملة", reason: "اختر عملة للتداول الآلي." });
    return snapshot;
  }

  if (!store.inWatchlist(settings.address)) {
    emit({ state: "blocked", reason: "العملة غير موجودة في قائمة المتابعة؛ أضفها أولاً." });
    return snapshot;
  }

  ticking = true;
  emit({ state: "scanning", error: null, reason: "جارٍ قراءة الشموع من GeckoTerminal…", mode: executionMode({ armed: settings.armed }) });

  try {
    const pool = await resolvePool(settings.address);
    if (!pool) {
      emit({
        state: "error",
        error: "لا يوجد مجمع حي",
        reason: "لم يُعثر على مجمع تداول حي لهذه العملة على GeckoTerminal.",
        lastAt: Date.now(),
      });
      return snapshot;
    }

    let rows = null;
    try {
      const result = await gecko.ohlcv(pool.poolAddress, "minute", 5, { limit: 300 });
      rows = result.rows || result;
      candleCache.set(pool.poolAddress, { at: Date.now(), rows });
    } catch (error) {
      const cached = candleCache.get(pool.poolAddress);
      if (cached?.rows) rows = cached.rows;
      else {
        emit({ state: "error", error: "لا شموع", reason: "تعذر جلب شموع GeckoTerminal. أعد المحاولة لاحقاً.", lastAt: Date.now() });
        ticking = false;
        return snapshot;
      }
    }
    const candles = botCandlesFromRows(rows);
    const priceUsd = Number(pool.priceUsd) > 0
      ? Number(pool.priceUsd)
      : (candles.at(-1)?.close || null);
    const position = store.botPosition();
    const signal = evaluateBotSignal({ strategy: settings.strategy, candles, settings, position, price: priceUsd });

    emit({
      enabled: Boolean(settings.enabled),
      priceUsd,
      candles: candles.length,
      indicators: signal.indicators,
      reason: signal.reason,
      position: botPositionView(position, priceUsd),
      lastAt: Date.now(),
      state: signal.action === "hold" ? (settings.enabled ? "watching" : "idle") : snapshot.state,
    });

    if (signal.action === "hold") return snapshot;
    if (!settings.enabled) {
      emit({ state: "blocked", reason: `${signal.reason} — التنفيذ يحتاج تشغيل البوت.` });
      return snapshot;
    }

    const mode = executionMode({ armed: settings.armed });
    const wallet = currentWallet();
    const lastTradeAt = store.botTrades()[0]?.at || 0;
    const risk = checkBotRisk({
      settings,
      mode,
      wallet,
      position,
      lastTradeAt,
      action: signal.action,
      now: Date.now(),
    });
    if (!risk.ok) {
      emit({ state: "blocked", reason: risk.reason });
      return snapshot;
    }

    const at = Date.now();
    if (mode === "paper") {
      const fill = paperFill({ side: signal.action, settings, priceUsd, position, at });
      store.setBotPosition(fill.position);
      store.recordBotTrade({ ...fill.trade, at, reason: signal.reason });
      emit({
        state: "traded",
        lastTradeAt: at,
        position: botPositionView(fill.position, priceUsd),
        reason: `${signal.action === "buy" ? "شراء" : "بيع"} ورقي — ${signal.reason}`,
      });
      toast(
        signal.action === "buy"
          ? `⚙️ شراء ورقي: ${settings.amountTon} GRAM من ${settings.symbol || "العملة"} — ${signal.reason}`
          : `⚙️ بيع ورقي: ${signal.reason}`,
        "success",
        6000,
      );
      void notifyUnified({
        type: signal.action === "buy" ? "BUY" : "SELL",
        status: `Paper ${signal.action}`,
        address: settings.address,
        symbol: settings.symbol || "—",
        price: priceUsd,
      }).catch(() => {});
      return snapshot;
    }

    /* الوضع المباشر: يُحمّل المحوّل عند الحاجة فقط، ويطلب موافقة المحفظة. */
    const { executeLiveTrade } = await import("./bot-live.js");
    const live = await executeLiveTrade({ side: signal.action, settings, wallet, position, priceUsd });
    store.setBotPosition(live.position);
    store.recordBotTrade({ ...live.trade, reason: signal.reason });
    emit({
      state: "traded",
      lastTradeAt: at,
      position: botPositionView(live.position, priceUsd),
      reason: `${signal.action === "buy" ? "شراء" : "بيع"} مباشر — ${signal.reason}`,
    });
    toast("تم إرسال الصفقة إلى محفظتك للموافقة.", "success", 6000);
    return snapshot;
  } catch (error) {
    emit({
      state: "error",
      error: error?.message || "خطأ غير متوقع",
      reason: error?.message || "تعذر تنفيذ دورة التداول الآلي.",
      lastAt: Date.now(),
    });
    return snapshot;
  } finally {
    ticking = false;
  }
}

/* يبدأ المراقبة حسب الإعدادات المحفوظة، ويستمع لمسح إشعارات المتابعة. */
export function initBotRunner() {
  store.subscribe((state) => {
    schedule(state.botSettings);
    emit({ position: botPositionView(state.botPosition, snapshot.priceUsd) });
  });
  window.addEventListener("tmt:alert-scan", () => {
    if (store.botSettings().enabled) {
      runBotTick().catch((error) => console.error("bot alert tick failed", error));
    }
  });
  schedule(store.botSettings());
  return () => clearTimer();
}

export function stopBotLoop() {
  clearTimer();
  lastConfigKey = "";
}
