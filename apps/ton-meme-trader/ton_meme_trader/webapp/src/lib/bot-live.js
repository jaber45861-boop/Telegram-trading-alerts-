/*
 * محوّل التنفيذ المباشر للتداول الآلي — معزول عن بقية الواجهة.
 *
 * لا يُنفّذ شيئاً إلا إذا تحققت الشروط الثلاثة معاً:
 *   1) VITE_EXECUTION_ENABLED = "true" (EXECUTION_ENABLED).
 *   2) المستخدم فعّل «الوضع المباشر» صراحةً (armed) في لوحة التداول الآلي.
 *   3) محفظة TON متصلة على Mainnet.
 *
 * المسار: quote رسمي من STON.fi → بناء معاملة verified عبر Router/pTON الرسميين
 * → tonConnect.sendTransaction الذي يطلب موافقة المستخدم من المحفظة نفسها.
 * التطبيق لا يرى ولا يخزّن أي مفتاح أو عبارة سرية.
 */

import { assertLiveReady, executionMode } from "./bot.js";
import { EXECUTION_ENABLED } from "./execution-flag.js";
import { notifyRingAlert } from "./ring-alert.js";
import { notifyUnified } from "./unified-notify.js";
import { store } from "./store.js";

export const BOT_LIVE_SLIPPAGE = 0.03;
const QUOTE_TTL_MS = 30_000;

function assertLive(wallet) {
  if (!EXECUTION_ENABLED) {
    throw new Error("VITE_EXECUTION_ENABLED ليست true؛ التنفيذ المباشر مرفوض.");
  }
  const mode = executionMode({ armed: true });
  assertLiveReady({ mode, wallet });
  return mode;
}

export function liveExecutionAvailable() {
  return EXECUTION_ENABLED;
}

/**
 * ينفّذ صفقة مباشرة واحدة. يعيد سجل الصفقة + المركز الجديد (أو null بعد البيع).
 * أي خطأ قبل الإرسال يوقف العملية بلا معاملة؛ ولا يُعاد المحاولة تلقائياً.
 */
export async function executeLiveTrade({ side, settings, wallet, position = null, priceUsd = null, signal } = {}) {
  assertLive(wallet);
  if (!settings?.address) throw new Error("لا توجد عملة محددة للتنفيذ المباشر.");
  if (!store.inWatchlist(settings.address)) throw new Error("التداول المباشر متاح فقط للعملات في قائمة المتابعة.");
  if (side === "sell" && !(Number(position?.quantity) > 0)) {
    throw new Error("لا توجد كمية موثوقة في المركز؛ بيع مباشر آلي مرفوض — أغلق المركز يدوياً.");
  }

  const { quoteSwap, buildSwapTransaction } = await import("./trade.js");
  const amount = side === "buy"
    ? String(settings.amountTon)
    : String(position.quantity);

  const quote = await quoteSwap({
    side,
    tokenAddress: settings.address,
    amount,
    slippage: BOT_LIVE_SLIPPAGE,
    signal,
  });

  if (Date.now() - quote.quotedAt > QUOTE_TTL_MS) {
    throw new Error("انتهت صلاحية عرض السعر، اطلب عرض سعر جديد.");
  }

  const tx = await buildSwapTransaction({
    quote,
    walletAddress: wallet.address,
    askJettonWallet: quote.receiveJettonWallet,
    offerJettonWallet: quote.offerJettonWallet,
  });

  const { getTonConnect } = await import("./wallet.js");
  const ui = await getTonConnect();
  let result;
  try {
    result = await ui.sendTransaction({
      validUntil: tx.validUntil,
      messages: tx.messages.map((message) => ({
        address: message.address,
        amount: String(message.amount),
        payload: message.payload,
      })),
    });
    void notifyRingAlert({ event: "bot_live_sent", side, token: settings.address, txRef: typeof result?.boc === "string" ? result.boc.slice(0, 24) : null }).catch(() => {});
    void notifyUnified({
      type: side === "buy" ? "BUY" : "SELL",
      status: "Live trade sent",
      address: settings.address,
      symbol: settings.symbol || "—",
      txRef: typeof result?.boc === "string" ? result.boc.slice(0, 24) : null,
    }).catch(() => {});
  } catch (error) {
    void notifyRingAlert({ event: "bot_live_failed", side, token: settings.address, error: error?.message }).catch(() => {});
    void notifyUnified({
      type: side === "buy" ? "BUY" : "SELL",
      status: `Live trade failed: ${error?.message || "unknown"}`,
      address: settings.address,
      symbol: settings.symbol || "—",
    }).catch(() => {});
    throw error;
  }

  const at = Date.now();
  const fillPrice = Number(priceUsd) > 0 ? Number(priceUsd) : null;
  const entry = Number(position?.entryPriceUsd);
  const pnlPct = side === "sell" && entry > 0 && fillPrice > 0
    ? Math.round((fillPrice / entry - 1) * 10000) / 100
    : null;

  return {
    trade: {
      id: `bot-${at}-${side}-live`,
      side,
      mode: "live",
      address: settings.address,
      symbol: settings.symbol || "—",
      amountTon: side === "buy" ? Number(settings.amountTon) : Number(position?.amountTon) || 0,
      priceUsd: fillPrice,
      entryPriceUsd: side === "buy" ? fillPrice : entry || null,
      pnlPct,
      pnlTon: null,
      reason: side === "buy" ? "دخول مباشر عبر STON.fi" : "خروج مباشر عبر STON.fi",
      txRef: typeof result?.boc === "string" ? result.boc.slice(0, 24) : null,
      at,
    },
    position: side === "buy"
      ? {
        address: settings.address,
        symbol: settings.symbol || "—",
        amountTon: Number(settings.amountTon),
        entryPriceUsd: fillPrice,
        openedAt: at,
        quantity: Number(quote.receiveHuman.replace(/,/g, "")) || null,
        mode: "live",
      }
      : null,
    quote,
  };
}