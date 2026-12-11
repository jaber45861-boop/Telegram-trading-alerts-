/* تخزين محلي: المتابعة، آخر عملة، الانزلاق، الشراء السريع، إعدادات الإشعارات، والفاصل الزمني. */

import { ALERT_HISTORY_LIMIT, normalizeAlertSettings } from "./alerts.js";
import {
  BOT_TRADES_LIMIT,
  DEFAULT_BOT_SETTINGS,
  normalizeBotSettings,
} from "./bot.js";

const STORAGE_KEY = "tmt.platform.v1";
const listeners = new Set();

/*
 * إصدار المخزن:
 * 2 — نقل المدى الافتراضي القديم من 24 ساعة إلى كامل التاريخ.
 * 3 — إعدادات إشعارات المتابعة والأهداف وسجل الإشعارات.
 */
const STORAGE_VERSION = 3;

const defaults = () => ({
  version: STORAGE_VERSION,
  watchlist: [],
  recent: [],
  slippage: 0.01,
  timeframe: "1m",
  quickBuyEnabled: true,
  quickBuyAmount: 1,
  quickBuySlippage: 0.03,
  executionMode: "instant",
  quickPositions: [],
  /* المدى الافتراضي كامل التاريخ: لا نحبس المستخدم في 24 ساعة عند أول فتح. */
  range: "all",
  alerts: normalizeAlertSettings(),
  alertHistory: [],
  alertCooldowns: {},
  targets: {},
  botSettings: { ...DEFAULT_BOT_SETTINGS },
  botPosition: null,
  botTrades: [],
});

const MODES = new Set(["instant", "agent"]);

function normalizePositions(raw) {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((item) => item && typeof item.address === "string" && item.address.trim())
    .map((item) => ({
      address: item.address,
      symbol: String(item.symbol || "—"),
      name: String(item.name || item.symbol || "عملة"),
      quantity: Number(item.quantity) > 0 ? Number(item.quantity) : 0,
      costTon: Number(item.costTon) > 0 ? Number(item.costTon) : 0,
      priceNative: Number(item.priceNative) > 0 ? Number(item.priceNative) : 0,
      openedAt: Number(item.openedAt) || 0,
    }))
    .filter((item) => item.quantity > 0);
}

/*
 * ترقية لمرة واحدة للنسخ المحفوظة قبل الإصدار 3. تحويل range من "1d" إلى
 * "all" يخصّ الإصدار 1 فقط: من اختار 24س بعد الإصدار 2 يبقى اختياره محفوظاً.
 */
export function migrate(raw) {
  if (!raw || typeof raw !== "object") return { value: raw, migrated: false };
  const version = Number(raw.version) || 1;
  if (version >= STORAGE_VERSION) return { value: raw, migrated: false };
  const value = { ...raw, version: STORAGE_VERSION };
  if (version < 2 && raw.range === "1d") value.range = "all";
  return { value, migrated: true };
}

function normalizeTargets(raw) {
  const out = {};
  if (!raw || typeof raw !== "object") return out;
  for (const [address, target] of Object.entries(raw).slice(0, 100)) {
    if (!target || typeof target !== "object") continue;
    const above = Number(target.targetAbove);
    const below = Number(target.targetBelow);
    const entry = {
      targetAbove: Number.isFinite(above) && above > 0 ? above : null,
      targetBelow: Number.isFinite(below) && below > 0 ? below : null,
    };
    if (entry.targetAbove === null && entry.targetBelow === null) continue;
    out[String(address).toLowerCase()] = entry;
  }
  return out;
}

function normalizeCooldowns(raw) {
  const out = {};
  if (!raw || typeof raw !== "object") return out;
  for (const [key, at] of Object.entries(raw)) {
    const stamp = Number(at);
    if (!Number.isFinite(stamp) || stamp <= 0) continue;
    out[key] = stamp;
  }
  return out;
}

function normalizeHistory(raw) {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((item) => item && typeof item.id === "string" && item.address)
    .slice(0, ALERT_HISTORY_LIMIT)
    .map((item) => ({
      id: item.id,
      key: typeof item.key === "string" ? item.key : null,
      type: typeof item.type === "string" ? item.type : "pump",
      title: typeof item.title === "string" ? item.title : "إشعار متابعة",
      message: typeof item.message === "string" ? item.message : "",
      tone: ["up", "down", "warn"].includes(item.tone) ? item.tone : "warn",
      icon: typeof item.icon === "string" ? item.icon : "🔔",
      label: typeof item.label === "string" ? item.label : "",
      address: item.address,
      symbol: item.symbol || "—",
      pairAddress: item.pairAddress || null,
      priceUsd: Number.isFinite(Number(item.priceUsd)) ? Number(item.priceUsd) : null,
      at: Number.isFinite(Number(item.at)) ? Number(item.at) : Date.now(),
      read: Boolean(item.read),
    }));
}

function normalizeBotPosition(raw) {
  if (!raw || typeof raw !== "object") return null;
  const address = typeof raw.address === "string" ? raw.address.trim() : "";
  const entryPriceUsd = Number(raw.entryPriceUsd);
  const amountTon = Number(raw.amountTon);
  if (!address || !(entryPriceUsd > 0) || !(amountTon > 0)) return null;
  return {
    address,
    symbol: String(raw.symbol || "—"),
    amountTon,
    entryPriceUsd,
    openedAt: Number(raw.openedAt) || Date.now(),
    /* تُملأ فقط بعد شراء مباشر ناجح: بيعها آلياً بلا كمية موثوقة ممنوع. */
    quantity: Number(raw.quantity) > 0 ? Number(raw.quantity) : null,
    mode: raw.mode === "live" ? "live" : "paper",
  };
}

function normalizeBotTrades(raw) {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((trade) => trade && typeof trade.id === "string" && (trade.side === "buy" || trade.side === "sell"))
    .slice(0, BOT_TRADES_LIMIT)
    .map((trade) => ({
      id: trade.id,
      side: trade.side,
      mode: trade.mode === "live" ? "live" : "paper",
      address: String(trade.address || ""),
      symbol: String(trade.symbol || "—"),
      amountTon: Number(trade.amountTon) || 0,
      priceUsd: Number(trade.priceUsd) || null,
      entryPriceUsd: Number(trade.entryPriceUsd) || null,
      pnlPct: Number.isFinite(Number(trade.pnlPct)) ? Number(trade.pnlPct) : null,
      pnlTon: Number.isFinite(Number(trade.pnlTon)) ? Number(trade.pnlTon) : null,
      reason: String(trade.reason || ""),
      txRef: typeof trade.txRef === "string" ? trade.txRef : null,
      at: Number(trade.at) || Date.now(),
    }));
}

function normalize(raw) {
  const base = defaults();
  if (!raw || typeof raw !== "object") return base;
  return {
    version: STORAGE_VERSION,
    watchlist: Array.isArray(raw.watchlist) ? raw.watchlist.filter((item) => item?.address) : [],
    recent: Array.isArray(raw.recent) ? raw.recent.filter((item) => item?.address).slice(0, 8) : [],
    slippage: Number(raw.slippage) > 0 ? Number(raw.slippage) : base.slippage,
    timeframe: typeof raw.timeframe === "string" ? raw.timeframe : base.timeframe,
    quickBuyEnabled: typeof raw.quickBuyEnabled === "boolean" ? raw.quickBuyEnabled : base.quickBuyEnabled,
    quickBuyAmount: Number(raw.quickBuyAmount) > 0 ? Number(raw.quickBuyAmount) : base.quickBuyAmount,
    quickBuySlippage: Number(raw.quickBuySlippage) > 0 ? Number(raw.quickBuySlippage) : base.quickBuySlippage,
    executionMode: MODES.has(raw.executionMode) ? raw.executionMode : base.executionMode,
    quickPositions: normalizePositions(raw.quickPositions),
    range: typeof raw.range === "string" ? raw.range : base.range,
    alerts: normalizeAlertSettings(raw.alerts),
    alertHistory: normalizeHistory(raw.alertHistory),
    alertCooldowns: normalizeCooldowns(raw.alertCooldowns),
    targets: normalizeTargets(raw.targets),
    botSettings: normalizeBotSettings(raw.botSettings),
    botPosition: normalizeBotPosition(raw.botPosition),
    botTrades: normalizeBotTrades(raw.botTrades),
  };
}

function read() {
  try {
    const { value, migrated } = migrate(JSON.parse(localStorage.getItem(STORAGE_KEY) || "null"));
    const next = normalize(value);
    /* تُكتب النتيجة المرقّاة مرة واحدة فقط: لا كتابة مع كل تحميل. */
    if (migrated) {
      try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
      } catch {
        /* التخزين قد يكون معطلاً في وضع التصفح الخاص. */
      }
    }
    return next;
  } catch {
    return defaults();
  }
}

let state = read();

function persist() {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  } catch {
    /* التخزين قد يكون معطلاً في وضع التصفح الخاص. */
  }
  for (const listener of listeners) listener(state);
}

export const store = {
  get() {
    return state;
  },
  subscribe(listener) {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  patch(partial) {
    state = { ...state, ...partial };
    persist();
  },
  watchlist() {
    return state.watchlist;
  },
  inWatchlist(address) {
    return state.watchlist.some((item) => item.address.toLowerCase() === String(address).toLowerCase());
  },
  addToWatchlist(token) {
    if (!token?.address) return false;
    if (this.inWatchlist(token.address)) return false;
    const entry = {
      address: token.address,
      symbol: token.symbol || "—",
      name: token.name || token.symbol || "عملة",
      pairAddress: token.pairAddress || null,
      chainId: "ton",
      addedAt: Date.now(),
    };
    this.patch({ watchlist: [entry, ...state.watchlist].slice(0, 100) });
    return true;
  },
  removeFromWatchlist(address) {
    const target = String(address).toLowerCase();
    const next = state.watchlist.filter((item) => item.address.toLowerCase() !== target);
    if (next.length === state.watchlist.length) return false;
    const targets = { ...state.targets };
    delete targets[target];
    this.patch({ watchlist: next, targets });
    return true;
  },
  toggleWatchlist(token) {
    if (this.inWatchlist(token.address)) {
      this.removeFromWatchlist(token.address);
      return false;
    }
    this.addToWatchlist(token);
    return true;
  },
  rememberToken(token) {
    if (!token?.address) return;
    const target = String(token.address).toLowerCase();
    const rest = state.recent.filter((item) => item.address.toLowerCase() !== target);
    this.patch({
      recent: [{
        address: token.address,
        symbol: token.symbol || "—",
        name: token.name || token.symbol || "عملة",
        pairAddress: token.pairAddress || null,
      }, ...rest].slice(0, 8),
    });
  },
  recent() {
    return state.recent;
  },
  selectedToken() {
    return state.recent[0] || null;
  },

  /* ---------------------------- الشراء السريع ---------------------------- */

  quickPrefs() {
    return {
      enabled: state.quickBuyEnabled,
      amount: state.quickBuyAmount,
      slippage: state.quickBuySlippage,
      mode: state.executionMode,
    };
  },
  setQuickPrefs(partial) {
    this.patch({
      ...(partial.amount !== undefined ? { quickBuyAmount: partial.amount } : {}),
      ...(partial.slippage !== undefined ? { quickBuySlippage: partial.slippage } : {}),
      ...(partial.enabled !== undefined ? { quickBuyEnabled: partial.enabled } : {}),
      ...(partial.mode !== undefined ? { executionMode: partial.mode } : {}),
    });
  },
  quickPositions() {
    return state.quickPositions;
  },
  quickPosition(address) {
    const target = String(address || "").toLowerCase();
    return state.quickPositions.find((item) => item.address.toLowerCase() === target) || null;
  },
  addQuickPosition(position) {
    const target = String(position.address || "").toLowerCase();
    const existing = this.quickPosition(target);
    const next = existing
      ? state.quickPositions.map((item) => item.address.toLowerCase() === target
        ? {
          ...item,
          quantity: item.quantity + position.quantity,
          costTon: item.costTon + position.costTon,
          priceNative: (item.costTon + position.costTon) / (item.quantity + position.quantity),
          symbol: position.symbol || item.symbol,
          name: position.name || item.name,
        }
        : item)
      : [...state.quickPositions, position];
    this.patch({ quickPositions: next });
    return this.quickPosition(target);
  },
  reduceQuickPosition(address, quantity) {
    const target = String(address || "").toLowerCase();
    const existing = this.quickPosition(target);
    if (!existing) return null;
    const sold = Math.min(Math.max(Number(quantity) || 0, 0), existing.quantity);
    const remaining = existing.quantity - sold;
    const ratio = existing.quantity > 0 ? sold / existing.quantity : 0;
    const next = remaining > 1e-12
      ? state.quickPositions.map((item) => item.address.toLowerCase() === target
        ? { ...item, quantity: remaining, costTon: item.costTon * (1 - ratio) }
        : item)
      : state.quickPositions.filter((item) => item.address.toLowerCase() !== target);
    this.patch({ quickPositions: next });
    return { sold, remaining, closed: remaining <= 1e-12 };
  },

  /* ---------------------------- إشعارات المتابعة --------------------------- */

  alertSettings() {
    return state.alerts;
  },
  patchAlertSettings(partial) {
    const next = normalizeAlertSettings({ ...state.alerts, ...(partial || {}) });
    this.patch({ alerts: next });
    return next;
  },
  alertHistory() {
    return state.alertHistory;
  },
  unreadAlertCount() {
    return state.alertHistory.filter((item) => !item.read).length;
  },
  pushAlerts(items) {
    const list = (Array.isArray(items) ? items : [])
      .filter((item) => item?.id && item?.address)
      .map((item) => ({ ...item, read: false }));
    if (!list.length) return false;
    this.patch({ alertHistory: [...list, ...state.alertHistory].slice(0, ALERT_HISTORY_LIMIT) });
    return true;
  },
  markAlertsRead(ids) {
    const wanted = Array.isArray(ids) ? new Set(ids) : null;
    const next = state.alertHistory.map((item) => {
      if (item.read) return item;
      if (wanted && !wanted.has(item.id)) return item;
      return { ...item, read: true };
    });
    if (next.every((item, index) => item.read === state.alertHistory[index].read)) return false;
    this.patch({ alertHistory: next });
    return true;
  },
  clearAlertHistory() {
    if (!state.alertHistory.length) return false;
    this.patch({ alertHistory: [] });
    return true;
  },
  alertCooldowns() {
    return state.alertCooldowns;
  },
  patchAlertCooldowns(cooldowns) {
    this.patch({ alertCooldowns: cooldowns && typeof cooldowns === "object" ? cooldowns : {} });
  },
  targets() {
    return state.targets;
  },
  targetFor(address) {
    return state.targets[String(address || "").toLowerCase()] || { targetAbove: null, targetBelow: null };
  },
  /* ---------------------------- التداول الآلي ---------------------------- */

  botSettings() {
    return state.botSettings;
  },
  patchBotSettings(partial) {
    const next = normalizeBotSettings({ ...state.botSettings, ...(partial || {}) });
    this.patch({ botSettings: next });
    return next;
  },
  botPosition() {
    return state.botPosition;
  },
  setBotPosition(position) {
    this.patch({ botPosition: position ? normalizeBotPosition(position) : null });
    return state.botPosition;
  },
  botTrades() {
    return state.botTrades;
  },
  recordBotTrade(trade) {
    const [entry] = normalizeBotTrades([trade]);
    if (!entry) return null;
    this.patch({ botTrades: [entry, ...state.botTrades].slice(0, BOT_TRADES_LIMIT) });
    return entry;
  },
  clearBotTrades() {
    if (!state.botTrades.length) return false;
    this.patch({ botTrades: [] });
    return true;
  },

  setTarget(address, { targetAbove = null, targetBelow = null } = {}) {
    if (!address) return null;
    const key = String(address).toLowerCase();
    const above = Number(targetAbove);
    const below = Number(targetBelow);
    const entry = {
      targetAbove: Number.isFinite(above) && above > 0 ? above : null,
      targetBelow: Number.isFinite(below) && below > 0 ? below : null,
    };
    const targets = { ...state.targets };
    if (entry.targetAbove === null && entry.targetBelow === null) delete targets[key];
    else targets[key] = entry;
    this.patch({ targets });
    return entry;
  },
};

export default store;
