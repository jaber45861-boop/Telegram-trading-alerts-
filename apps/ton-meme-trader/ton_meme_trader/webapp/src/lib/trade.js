/*
 * منطق التداول: تحقق من المدخلات، quote رسمي من STON.fi، وبناء معاملة بدون توقيع.
 * لا يوقّع هذا الملف ولا يرسل أي معاملة؛ الإرسال قرار منفصل ومعطّل حتى استكمال الاختبارات.
 */

import { TonClient } from "@ton/ton";
import { DEX, pTON } from "@ston-fi/sdk";
import { ApiError, OFFICIAL_PTON, OFFICIAL_ROUTER, stonfi } from "./api.js";
import { formatUnits, parseUnits } from "./format.js";

export const NANO = 9;
export const MAX_BUY_TON = 10000;
export const MAX_PRICE_IMPACT = 0.05;
export const MAX_SLIPPAGE = 0.1;
export const SLIPPAGE_OPTIONS = [
  { value: 0.005, label: "0.5%" },
  { value: 0.01, label: "1%" },
  { value: 0.02, label: "2%" },
];

/*
 * التنفيذ الحقيقي يتحكم به متغير البيئة VITE_EXECUTION_ENABLED (= true فقط).
 * بلا هذا المتغير يبقى كل شيء ورقيًا: بناء quote + معاملة يعملان، لكن الإرسال
 * يتطلب أيضاً محفظة Mainnet وتأكيداً صريحاً من المستخدم داخل لوحة التداول الآلي.
 */
export { EXECUTION_ENABLED, EXECUTION_DISABLED_REASON } from "./execution-flag.js";

let tonClient = null;
const decimalsCache = new Map();

export function getTonClient() {
  if (!tonClient) {
    tonClient = new TonClient({
      endpoint: "https://toncenter.com/api/v2/jsonRPC",
      apiKey: undefined,
    });
  }
  return tonClient;
}

export async function getTokenDecimals(address, { signal } = {}) {
  const key = String(address).toLowerCase();
  if (decimalsCache.has(key)) return decimalsCache.get(key);
  const asset = await stonfi.asset(address, { signal });
  if (!asset || !Number.isInteger(asset.decimals) || asset.decimals < 0 || asset.decimals > 30) {
    throw new Error(
      "لم نتمكن من التحقق من decimals هذه العملة من STON.fi. التداول عليها معطّل حتى تتوفر بيانات موثوقة.",
    );
  }
  if (asset.blacklisted) {
    throw new Error("هذه العملة مصنّفة خطرة/محظورة لدى STON.fi، ولا يسمح التطبيق بالتداول عليها.");
  }
  const info = { decimals: asset.decimals, symbol: asset.symbol, imageUrl: asset.imageUrl };
  decimalsCache.set(key, info);
  return info;
}

export function validateAmount({ side, amount, tokenDecimals }) {
  const text = String(amount ?? "").trim();
  if (!text) throw new Error("أدخل المبلغ أولاً.");
  const decimals = side === "buy" ? NANO : tokenDecimals;
  if (!Number.isInteger(decimals)) {
    throw new Error("decimals العملة غير معروفة، تعذر تحويل المبلغ إلى وحدات صغرى.");
  }
  const units = parseUnits(text, decimals);
  if (side === "buy" && units > parseUnits(String(MAX_BUY_TON), decimals)) {
    throw new Error(`الحد الأقصى للشراء في الواجهة ${MAX_BUY_TON.toLocaleString("en-US")} GRAM.`);
  }
  if (side === "buy" && units < 50_000_000n) {
    throw new Error("أقل مبلغ شراء مسموح 0.05 GRAM (رسوم الشبكة قد تتجاوز القيمة).");
  }
  return { units, decimals, human: text };
}

export function validateSlippage(slippage) {
  const value = Number(slippage);
  if (!Number.isFinite(value) || value <= 0 || value > MAX_SLIPPAGE) {
    throw new Error("الانزلاق المسموح يجب أن يكون بين 0.1% و10%.");
  }
  return value;
}

function assertTrustedContracts(quote) {
  if (quote.routerAddress !== OFFICIAL_ROUTER) {
    throw new Error(
      `عنوان Router الذي أعاده المزود (${quote.routerAddress || "غير معروف"}) لا يطابق Router v1 الرسمي. أُلغي التداول.`,
    );
  }
  if (quote.ptonMasterAddress && quote.ptonMasterAddress !== OFFICIAL_PTON) {
    throw new Error(
      `عنوان Proxy GRAM الذي أعاده المزود (${quote.ptonMasterAddress}) لا يطابق pTON الرسمي. أُلغي التداول.`,
    );
  }
}

/**
 * quote كامل مع فحوص الأمان. يعيد أرقاماً قابلة للعرض + قيماً خام للبناء.
 */
export async function quoteSwap({ side, tokenAddress, amount, slippage = 0.01, signal }) {
  const safeSlippage = validateSlippage(slippage);
  const tokenInfo = await getTokenDecimals(tokenAddress, { signal });
  const { units: offerUnits } = validateAmount({
    side,
    amount,
    tokenDecimals: tokenInfo.decimals,
  });

  const offerAddress = side === "buy" ? OFFICIAL_PTON : tokenAddress;
  const askAddress = side === "buy" ? tokenAddress : OFFICIAL_PTON;

  const quote = await stonfi.quote({
    offerAddress,
    askAddress,
    units: offerUnits,
    slippage: safeSlippage,
    signal,
  });

  assertTrustedContracts(quote);

  if (quote.offerAddress !== offerAddress || quote.askAddress !== askAddress) {
    throw new Error("الـ quote لا يطابق زوج العملات المطلوب. أُلغي الطلب.");
  }
  if (quote.askUnits <= 0n) {
    throw new Error("المزود أعاد كمية استلام صفرية. قد تكون السيولة غير كافية حالياً.");
  }
  if (quote.minAskUnits <= 0n || quote.minAskUnits > quote.askUnits) {
    throw new Error("الحد الأدنى للاستلام غير صالح في الـ quote. أُلغي الطلب.");
  }

  const impact = quote.priceImpact;
  const warnings = [];
  if (impact !== null && impact > MAX_PRICE_IMPACT) {
    throw new Error(
      `تأثير السعر المتوقع ${(impact * 100).toFixed(2)}% يتجاوز الحد الآمن ${(MAX_PRICE_IMPACT * 100).toFixed(0)}%. قلّل المبلغ.`,
    );
  }
  if (impact !== null && impact > 0.02) {
    warnings.push(`تأثير سعر مرتفع نسبياً: ${(impact * 100).toFixed(2)}%.`);
  }
  if (quote.recommendedSlippage && safeSlippage > Number(quote.recommendedSlippage) * 3) {
    warnings.push("الانزلاق المختار أعلى بكثير من توصية المزود.");
  }

  const receiveDecimals = side === "buy" ? tokenInfo.decimals : NANO;

  return {
    side,
    tokenAddress,
    tokenInfo,
    offerUnits,
    offerAddress,
    askAddress,
    askUnits: quote.askUnits,
    minAskUnits: quote.minAskUnits,
    recommendedMinAskUnits: quote.recommendedMinAskUnits,
    slippage: safeSlippage,
    recommendedSlippage: quote.recommendedSlippage,
    receiveDecimals,
    receiveHuman: formatUnits(quote.askUnits, receiveDecimals),
    minReceiveHuman: formatUnits(quote.minAskUnits, receiveDecimals),
    feeHuman: quote.feeUnits ? formatUnits(quote.feeUnits, receiveDecimals) : null,
    feePercent: quote.feePercent,
    swapRate: quote.swapRate,
    priceImpact: impact,
    routerAddress: quote.routerAddress,
    ptonMasterAddress: quote.ptonMasterAddress,
    poolAddress: quote.poolAddress,
    receiveJettonWallet: quote.askJettonWallet,
    offerJettonWallet: quote.offerJettonWallet,
    warnings,
    quotedAt: Date.now(),
  };
}

/**
 * يبني رسالة المعاملة (بدون توقيع وبدون إرسال) من quote سبق التحقق منه.
 */
export async function buildSwapTransaction({ quote, walletAddress, askJettonWallet, offerJettonWallet }) {
  if (!/^(EQ|UQ)[A-Za-z0-9_-]{46}$/.test(String(walletAddress || ""))) {
    throw new Error("عنوان المحفظة غير صالح لبناء المعاملة.");
  }
  const client = getTonClient();
  const router = client.open(new DEX.v1.Router());
  const proxyTon = new pTON.v1();

  const params = quote.side === "buy"
    ? await router.getSwapTonToJettonTxParams({
      userWalletAddress: walletAddress,
      proxyTon,
      askJettonAddress: quote.tokenAddress,
      offerAmount: quote.offerUnits,
      minAskAmount: quote.minAskUnits,
      ...(askJettonWallet ? { askJettonWalletAddress: askJettonWallet } : {}),
    })
    : await router.getSwapJettonToTonTxParams({
      userWalletAddress: walletAddress,
      proxyTon,
      offerJettonAddress: quote.tokenAddress,
      offerAmount: quote.offerUnits,
      minAskAmount: quote.minAskUnits,
      ...(offerJettonWallet ? { offerJettonWalletAddress: offerJettonWallet } : {}),
    });

  if (!params?.to || !params?.value || !params?.body) {
    throw new Error("لم نتمكن من بناء معاملة صالحة من هذا الـ quote.");
  }

  const to = params.to.toString();
  if (to !== OFFICIAL_ROUTER && to !== OFFICIAL_PTON && !/^(EQ|UQ)[A-Za-z0-9_-]{46}$/.test(to)) {
    throw new Error("عنوان وجهة المعاملة غير صالح. أُلغي البناء.");
  }

  return {
    network: "-239",
    validUntil: Math.floor(Date.now() / 1000) + 300,
    messages: [{
      address: to,
      amount: params.value.toString(),
      payload: params.body.toBoc().toString("base64"),
    }],
    meta: {
      router: OFFICIAL_ROUTER,
      pton: OFFICIAL_PTON,
      pool: quote.poolAddress,
      valueTon: (Number(params.value.toString()) / 1e9).toFixed(4),
      payloadBytes: params.body.toBoc().length,
      builtAt: Date.now(),
    },
  };
}

export function describeApiError(error) {
  if (error instanceof ApiError) return error.message;
  return error?.message || "حدث خطأ غير متوقع.";
}
