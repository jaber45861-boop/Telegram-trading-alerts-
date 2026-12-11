/*
 * طبقة البيانات: DexScreener للأسعار/الأزواج، GeckoTerminal للشموع والاكتشاف،
 * STON.fi لـ quote/decimals. كل استدعاء يمر عبر كاش قصير + منع تكرار الطلبات.
 */

const DEX_ORIGIN = "https://api.dexscreener.com";
const DEX_BASE = `${DEX_ORIGIN}/latest/dex`;
const GECKO_BASE = "https://api.geckoterminal.com/api/v2";
const STONFI_BASE = "https://api.ston.fi/v1";
const GECKO_HEADERS = { accept: "application/json;version=20230302" };

/* عنوان Proxy TON الرسمي (pTON v1) وعنوان Router v1 الرسمي على Mainnet. */
export const OFFICIAL_PTON = "EQCM3B12QK1e4yZSf8GtBRT0aLMNyEsBc_DhVfRRtOEffLez";
export const OFFICIAL_ROUTER = "EQB3ncyBUTjZUA5EnFKR5_EnOMI9V1tTEAAPaiU71gc4TiUt";
export const TON_NATIVE = "ton";

/* كاش مشترك لصور العملات مفهرس بالعنوان والرمز (ذاكرة + localStorage). */
const TOKEN_LOGO_KEY = "__GRAM_LOGOS__";
const LEGACY_LOGO_KEY = "__TON_LOGOS__";
const GRAM_CACHE_VERSION = "GRAM_V2";

/* مسح تلقائي لبيانات المجمعات القديمة المخزنة في localStorage التي لا تزال تحمل "/ TON".
   يُشغَّل مرة واحدة عند تحميل الوحدة حتى ينعكس التحويل على هاتف المستخدم فوراً
   دون الحاجة لمسح بيانات المتصفح يدوياً. */
function clearLegacyTonCache() {
  if (typeof window === "undefined" || !window.localStorage) return;
  try {
    const keys = [];
    for (let i = 0; i < window.localStorage.length; i++) {
      const key = window.localStorage.key(i);
      if (key) keys.push(key);
    }
    let cleared = false;
    for (const key of keys) {
      const raw = window.localStorage.getItem(key);
      if (raw && /\/ ?TON\b/.test(raw)) {
        window.localStorage.removeItem(key);
        cleared = true;
      }
    }
    if (cleared || window.localStorage.getItem("__GRAM_CACHE_VERSION__") !== GRAM_CACHE_VERSION) {
      window.localStorage.setItem("__GRAM_CACHE_VERSION__", GRAM_CACHE_VERSION);
    }
  } catch {
    /* تجاهل أخطاء التخزين */
  }
}
clearLegacyTonCache();
function loadLogoStore() {
  if (typeof window === "undefined") return {};
  try {
    if (!window[TOKEN_LOGO_KEY]) {
      const saved = window.localStorage?.getItem(TOKEN_LOGO_KEY);
      let store = saved ? JSON.parse(saved) : {};
      /* ترحيل الكاش القديم من مفتاح TON إلى مفتاح GRAM ثم مسح المفتاح القديم. */
      const legacy = window.localStorage?.getItem(LEGACY_LOGO_KEY);
      if (legacy && !saved) {
        try { store = { ...store, ...JSON.parse(legacy) }; } catch {}
        try { window.localStorage?.removeItem(LEGACY_LOGO_KEY); } catch {}
      }
      window[TOKEN_LOGO_KEY] = store;
    }
  } catch {
    window[TOKEN_LOGO_KEY] = {};
  }
  return window[TOKEN_LOGO_KEY] || {};
}
export function rememberTokenLogo({ address, symbol, imageUrl } = {}) {
  if (!imageUrl || typeof window === "undefined") return;
  const store = loadLogoStore();
  let changed = false;
  if (address) { store[`a:${String(address).toLowerCase()}`] = imageUrl; changed = true; }
  if (symbol) { store[`s:${String(symbol).toUpperCase()}`] = imageUrl; changed = true; }
  if (changed) {
    try { window.localStorage?.setItem(TOKEN_LOGO_KEY, JSON.stringify(store)); } catch { /* تجاهل امتلاء التخزين */ }
  }
}
export function lookupTokenLogo({ address, symbol } = {}) {
  if (typeof window === "undefined") return null;
  const store = loadLogoStore();
  return (address && store[`a:${String(address).toLowerCase()}`])
    || (symbol && store[`s:${String(symbol).toUpperCase()}`])
    || null;
}

const cache = new Map();
const inflight = new Map();

export class ApiError extends Error {
  constructor(message, { status = 0, url = "" } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.url = url;
  }
}

async function request(url, { ttl = 20000, signal, init = {}, timeout = 6000, headers } = {}) {
  const cached = cache.get(url);
  if (cached && Date.now() - cached.at < ttl) return cached.value;
  if (inflight.has(url)) return inflight.get(url);

  const promise = (async () => {
    /* مزودو البيانات العامّون يحدّون الطلبات، فنعيد المحاولة مرة أو مرتين عند 429. */
    for (let attempt = 0; attempt <= 2; attempt += 1) {
      if (signal?.aborted) throw new ApiError("أُلغي الطلب.", { url });

      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeout);
      const abortFromCaller = () => controller.abort();
      signal?.addEventListener("abort", abortFromCaller, { once: true });

      let response;
      try {
        response = await fetch(url, {
          ...init,
          headers: { accept: "application/json", ...headers, ...(init.headers || {}) },
          signal: controller.signal,
        });
      } catch {
        if (controller.signal.aborted && !signal?.aborted) {
          throw new ApiError("انتهت مهلة الاتصال بمزود البيانات. تحقق من الشبكة وأعد المحاولة.", { url });
        }
        if (signal?.aborted) throw new ApiError("أُلغي الطلب.", { url });
        throw new ApiError("تعذر الوصول إلى مزود البيانات. تحقق من اتصال الإنترنت.", { url });
      } finally {
        clearTimeout(timer);
        signal?.removeEventListener("abort", abortFromCaller);
      }

      if (!response.ok) {
        if (response.status === 429 && attempt < 2) {
          const retryAfter = Number(response.headers.get("retry-after"));
          const wait = retryAfter > 0 ? Math.min(retryAfter * 1000, 5000) : 1200 * (attempt + 1);
          await new Promise((done) => setTimeout(done, wait));
          continue;
        }
        throw new ApiError(
          response.status === 429
            ? "مزود البيانات يحدّ الطلبات الآن (429). انتظر قليلاً ثم أعد المحاولة."
            : `مزود البيانات أعاد خطأ HTTP ${response.status}.`,
          { status: response.status, url },
        );
      }

      let payload;
      try {
        payload = await response.json();
      } catch {
        throw new ApiError("استجابة مزود البيانات غير صالحة.", { status: response.status, url });
      }
      cache.set(url, { at: Date.now(), value: payload });
      return payload;
    }

    throw new ApiError("مزود البيانات يحدّ الطلبات الآن (429). انتظر قليلاً ثم أعد المحاولة.", { status: 429, url });
  })().finally(() => inflight.delete(url));

  inflight.set(url, promise);
  return promise;
}

export function clearCache() {
  cache.clear();
}

/* ------------------------------- DexScreener ------------------------------ */

/* يعادل الرمز الأصلي للشبكة (TON / WTON / PTON) برمز GRAM للعرض. */
function normalizeTradeSymbol(symbol) {
  const value = String(symbol || "").trim().toUpperCase();
  if (value === "TON" || value === "WTON" || value === "PTON") return "GRAM";
  return value;
}

function dexPair(pair) {
  const base = pair.baseToken || {};
  const quote = pair.quoteToken || {};
  const tonIsBase = base.address === TON_NATIVE;
  const token = tonIsBase ? quote : base;
  const tokenSymbol = normalizeTradeSymbol(token.symbol);
  const quoteSymbol = normalizeTradeSymbol(quote.symbol);
  const result = {
    chainId: pair.chainId,
    dexId: pair.dexId,
    pairAddress: pair.pairAddress,
    url: pair.url,
    priceUsd: Number(pair.priceUsd) || 0,
    priceNative: Number(pair.priceNative) > 0 ? Number(pair.priceNative) : null,
    liquidityUsd: Number(pair.liquidity?.usd) || 0,
    volume24h: Number(pair.volume?.h24) || 0,
    volume6h: Number(pair.volume?.h6) || 0,
    change24h: pair.priceChange?.h24 ?? null,
    change1h: pair.priceChange?.h1 ?? null,
    change5m: pair.priceChange?.m5 ?? null,
    marketCap: Number(pair.marketCap) || null,
    fdv: Number(pair.fdv) || null,
    pairCreatedAt: pair.pairCreatedAt ?? null,
    token: { address: token.address, name: token.name, symbol: tokenSymbol, imageUrl: pair.info?.imageUrl || null },
    quote: { address: quote.address, name: quote.name, symbol: quoteSymbol },
    name: `${tokenSymbol} / ${quoteSymbol}`
      .replace(/\/\s*W?P?TON\b/gi, "/ GRAM")
      .replace(/\bW?P?TON\s*\//gi, "GRAM /"),
    isTonBase: tonIsBase,
  };
  rememberTokenLogo({ address: token.address, symbol: tokenSymbol, imageUrl: pair.info?.imageUrl });
  return result;
}

export const dex = {
  async search(query, { signal } = {}) {
    const q = String(query || "").trim();
    if (!q) return [];
    const data = await request(`${DEX_BASE}/search?q=${encodeURIComponent(q)}`, { signal, ttl: 15000 });
    const pairs = (data.pairs || []).filter((p) => p.chainId === "ton");
    return dedupeTokens(pairs.map(dexPair)).sort((a, b) => b.liquidityUsd - a.liquidityUsd);
  },

  async tokenPairs(address, { signal } = {}) {
    const data = await request(`${DEX_BASE}/tokens/${encodeURIComponent(address)}`, { signal, ttl: 15000 });
    const pairs = (data.pairs || []).filter((p) => p.chainId === "ton");
    return pairs.map(dexPair).sort((a, b) => b.liquidityUsd - a.liquidityUsd);
  },

  /*
   * إعلانات DexScreener (ملفات العملات + الدفعات الترويجية): مصدر عام لما قبل
   * السيولة، لأن المجمع لم يكن موجوداً بعد حينها. لا يحتوي الاسم/الرمز، فقط
   * العقد والوصف والروابط.
   */
  async tokenProfiles({ signal } = {}) {
    const data = await request(`${DEX_ORIGIN}/token-profiles/latest/v1`, { signal, ttl: 30000 });
    return (Array.isArray(data) ? data : []).filter((item) => item?.chainId === "ton");
  },

  async tokenBoosts({ signal } = {}) {
    const data = await request(`${DEX_ORIGIN}/token-boosts/latest/v1`, { signal, ttl: 30000 });
    return (Array.isArray(data) ? data : []).filter((item) => item?.chainId === "ton");
  },

  async pairsForAddresses(addresses, { signal } = {}) {
    const list = [...new Set(addresses.filter(Boolean))].slice(0, 30);
    if (!list.length) return new Map();
    const data = await request(`${DEX_BASE}/tokens/${list.map(encodeURIComponent).join(",")}`, {
      signal,
      ttl: 20000,
    });
    const map = new Map();
    for (const raw of data.pairs || []) {
      if (raw.chainId !== "ton") continue;
      const pair = dexPair(raw);
      const key = pair.token.address?.toLowerCase();
      const current = map.get(key);
      if (!current || current.liquidityUsd < pair.liquidityUsd) map.set(key, pair);
    }
    return map;
  },
};

function dedupeTokens(pairs) {
  const map = new Map();
  for (const pair of pairs) {
    const key = pair.token.address?.toLowerCase();
    if (!key) continue;
    const current = map.get(key);
    if (!current || current.liquidityUsd < pair.liquidityUsd) map.set(key, pair);
  }
  return [...map.values()];
}

/* ------------------------------ GeckoTerminal ----------------------------- */

const STABLE_SYMBOLS = new Set(["USD₮", "USDT", "USDC", "JUSDT", "TSUSDE", "USDE", "USDD"]);

function normalizeNativeToken(symbol) {
  const value = String(symbol || "").trim().toUpperCase();
  return value === "TON" ? "GRAM" : value;
}

function geckoPool(pool, includedMap = {}) {
  const attributes = pool.attributes || {};
  const [rawBase = "", rawQuote = ""] = String(attributes.name || "").split("/").map((part) => part.trim());
  const baseSymbol = normalizeNativeToken(rawBase.split(" ")[0]);
  const quoteSymbol = normalizeNativeToken((rawQuote.split(" ")[0] || "").replace(/\s*\d+(\.\d+)?%$/, ""));
  const baseId = pool.relationships?.base_token?.data?.id || "";
  const rawImage = includedMap[baseId]?.attributes?.image_url || null;
  const includedImage = rawImage && !String(rawImage).includes("missing.png") ? rawImage : null;
  const quoteId = pool.relationships?.quote_token?.data?.id || "";
  const result = {
    poolAddress: attributes.address,
    name: `${baseSymbol} / ${quoteSymbol}`
      .replace(/\/\s*W?P?TON\b/gi, "/ GRAM")
      .replace(/\bW?P?TON\s*\//gi, "GRAM /"),
    baseSymbol,
    quoteSymbol,
    baseTokenAddress: baseId.replace(/^ton_/, ""),
    quoteTokenAddress: quoteId.replace(/^ton_/, ""),
    priceUsd: Number(attributes.base_token_price_usd) || 0,
    priceNative: Number(attributes.base_token_price_native_currency) > 0
      ? Number(attributes.base_token_price_native_currency)
      : null,
    quotePriceUsd: Number(attributes.quote_token_price_usd) || 0,
    change24h: Number(attributes.price_change_percentage?.h24) || 0,
    change1h: Number(attributes.price_change_percentage?.h1) || 0,
    volume24h: Number(attributes.volume_usd?.h24) || 0,
    liquidityUsd: Number(attributes.reserve_in_usd) || 0,
    fdvUsd: Number(attributes.fdv_usd) || 0,
    marketCapUsd: Number(attributes.market_cap_usd) || 0,
    createdAt: attributes.pool_created_at || null,
    dexId: pool.relationships?.dex?.data?.id || null,
    logo: includedImage,
  };
  rememberTokenLogo({ address: baseId.replace(/^ton_/, ""), symbol: baseSymbol, imageUrl: includedImage });
  return result;
}

export const gecko = {
  async trendingPools({ signal } = {}) {
    const data = await request(`${GECKO_BASE}/networks/ton/trending_pools?page=1&include=base_token,quote_token`, {
      signal,
      ttl: 30000,
      headers: GECKO_HEADERS,
    });
    const included = {};
    for (const item of (data.included || [])) {
      if (item?.id) included[item.id] = item;
    }
    return (data.data || []).map((pool) => geckoPool(pool, included));
  },

  /* أحدث مجمعات TON لحظة بلحظة: تُغذّي تبويب "أُدرجت للتو" في صفحة الإدراجات. */
  async newPools({ signal } = {}) {
    const data = await request(`${GECKO_BASE}/networks/ton/new_pools?page=1&include=base_token,quote_token`, {
      signal,
      ttl: 15000,
      headers: GECKO_HEADERS,
    });
    const included = {};
    for (const item of (data.included || [])) {
      if (item?.id) included[item.id] = item;
    }
    return (data.data || []).map((pool) => geckoPool(pool, included));
  },

  async topPools({ signal } = {}) {
    const data = await request(`${GECKO_BASE}/networks/ton/pools?page=1&sort=h24_volume_usd_desc&include=base_token,quote_token`, {
      signal,
      ttl: 30000,
      headers: GECKO_HEADERS,
    });
    const included = {};
    for (const item of (data.included || [])) {
      if (item?.id) included[item.id] = item;
    }
    return (data.data || []).map((pool) => geckoPool(pool, included));
  },

  /* مجمعات GeckoTerminal الخاصة بعملة معينة — عناوينها هي ما يقبله مسار OHLCV. */
  async tokenPools(tokenAddress, { signal } = {}) {
    const data = await request(
      `${GECKO_BASE}/networks/ton/tokens/${encodeURIComponent(tokenAddress)}/pools?page=1&include=base_token,quote_token`,
      { signal, ttl: 30000, headers: GECKO_HEADERS },
    );
    const included = {};
    for (const item of (data.included || [])) { if (item?.id) included[item.id] = item; }
    return (data.data || []).map((pool) => geckoPool(pool, included)).sort((a, b) => b.liquidityUsd - a.liquidityUsd);
  },

  /*
   * شموع OHLCV: limit=1000 هو أقصى ما يسمح به GeckoTerminal في الطلب الواحد.
   * before_timestamp يرجع الشموع الأقدم من تلك اللحظة، وهو ما يبني الترقيم العكسي.
   */
  
async ohlcv(pool, timeframe, aggregate, { limit = 1000, beforeTimestamp, signal } = {}) {
    // try proxy first via Vercel edge function
    const innerParams = new URLSearchParams({
      aggregate: String(aggregate ?? 1),
      limit: String(limit),
      currency: "usd",
      token: "base",
    });
    if (Number.isFinite(Number(beforeTimestamp)) && Number(beforeTimestamp) > 0) {
      innerParams.set("before_timestamp", String(Math.floor(Number(beforeTimestamp))));
    }
    const proxyPath = `/api/gecko?path=${encodeURIComponent(
      "/networks/ton/pools/" + encodeURIComponent(pool) + "/ohlcv/" + timeframe + "?" + innerParams.toString()
    )}`;

    let rows = [];
    let meta = {};

    try {
      const proxyRes = await fetch(proxyPath, {
        headers: { accept: "application/json;version=20230302" },
      });
      if (proxyRes.ok) {
        const proxyData = await proxyRes.json();
        rows = proxyData.data?.attributes?.ohlcv_list || [];
        meta = proxyData.meta || {};
      } else {
        throw new Error("Proxy failed");
      }
    } catch (proxyError) {
      // fallback: request direct
      console.warn("GeckoProxy fallback to direct request", proxyError);
    }

    // if proxy failed or returned no data, try direct request
    if (!rows.length) {
      const params = new URLSearchParams({
        aggregate: String(aggregate),
        limit: String(limit),
        currency: "usd",
        token: "base",
      });
      if (Number.isFinite(Number(beforeTimestamp)) && Number(beforeTimestamp) > 0) {
        params.set("before_timestamp", String(Math.floor(Number(beforeTimestamp))));
      }
      const url = `${GECKO_BASE}/networks/ton/pools/${encodeURIComponent(pool)}/ohlcv/${timeframe}?${params.toString()}`;
      try {
        const data = await request(url, { signal, ttl: 10000, headers: GECKO_HEADERS });
        rows = data.data?.attributes?.ohlcv_list || [];
        meta = data.meta;
      } catch (directError) {
        console.error("Gecko direct request failed:", directError);
        rows = [];
        meta = {};
      }
    }

    return { rows, meta };
  },async marketSummary({ signal } = {}) {
    const pools = await this.topPools({ signal });
    const tonPool = pools.find((pool) => pool.baseSymbol === "TON" || pool.baseSymbol === "GRAM");
    if (tonPool) {
      return {
        price: tonPool.priceUsd,
        change24h: tonPool.change24h,
        volume24h: tonPool.volume24h,
        liquidityUsd: tonPool.liquidityUsd,
        source: "GRAM / USD₮ — GeckoTerminal",
      };
    }
    const stablePool = pools.find((pool) => pool.quoteSymbol === "GRAM");
    if (!stablePool) return null;
    return {
      price: stablePool.quotePriceUsd,
      change24h: null,
      volume24h: stablePool.volume24h,
      liquidityUsd: stablePool.liquidityUsd,
      source: "USD₮ / GRAM — GeckoTerminal",
    };
  },

  /* العملات الرائجة: نستبعد المستقرة و TON ونكرر حسب عنوان العملة. */
  async trendingTokens({ limit = 8, signal } = {}) {
    const pools = await this.trendingPools({ signal });
    const seen = new Set();
    const result = [];
    for (const pool of pools) {
      const symbol = pool.baseSymbol?.toUpperCase();
      if (!symbol || STABLE_SYMBOLS.has(symbol) || symbol === "TON" || symbol === "GRAM") continue;
      if (!pool.baseTokenAddress || seen.has(pool.baseTokenAddress)) continue;
      if (pool.liquidityUsd < 2000) continue;
      seen.add(pool.baseTokenAddress);
      result.push(pool);
      if (result.length >= limit) break;
    }
    return result;
  },
};

/* --------------------------------- STON.fi -------------------------------- */

export const stonfi = {
  async asset(address, { signal } = {}) {
    try {
      const data = await request(`${STONFI_BASE}/assets/${encodeURIComponent(address)}`, {
        signal,
        ttl: 60000,
      });
      const asset = data.asset || {};
      return {
        address: asset.contract_address,
        symbol: asset.symbol,
        name: asset.display_name,
        decimals: Number(asset.decimals),
        imageUrl: asset.image_url || null,
        kind: asset.kind,
        blacklisted: Boolean(asset.blacklisted),
        deprecated: Boolean(asset.deprecated),
        taxable: Boolean(asset.taxable),
      };
    } catch (error) {
      /* 400/404 تعني أن STON.fi لا يعرف هذا العقد كأصل قابل للتداول. */
      if (error instanceof ApiError && (error.status === 404 || error.status === 400)) return null;
      throw error;
    }
  },

  /**
   * quote رسمي من STON.fi. المبالغ بوحدات صغرى، والانزلاق كنسبة عشرية ("0.01").
   * يعيد router/pool/min-out/fees/price impact كما حسبها المزود.
   */
  async quote({ offerAddress, askAddress, units, slippage, signal }) {
    const params = new URLSearchParams({
      offer_address: offerAddress,
      ask_address: askAddress,
      units: String(units),
      slippage_tolerance: String(slippage),
      referral_address: "",
      referral_fee: "0",
    });
    const data = await request(`${STONFI_BASE}/swap/simulate?${params.toString()}`, {
      init: { method: "POST" },
      signal,
      ttl: 5000,
    });
    return {
      offerAddress: data.offer_address,
      askAddress: data.ask_address,
      askUnits: BigInt(data.ask_units),
      minAskUnits: BigInt(data.min_ask_units),
      recommendedMinAskUnits: BigInt(data.recommended_min_ask_units ?? data.min_ask_units),
      recommendedSlippage: data.recommended_slippage_tolerance ?? null,
      swapRate: Number(data.swap_rate) || null,
      priceImpact: data.price_impact === null || data.price_impact === undefined
        ? null
        : Number(data.price_impact),
      feeUnits: data.fee_units ? BigInt(data.fee_units) : null,
      feePercent: data.fee_percent ? Number(data.fee_percent) : null,
      routerAddress: data.router_address,
      ptonMasterAddress: data.router?.pton_master_address || null,
      ptonWalletAddress: data.router?.pton_wallet_address || null,
      poolAddress: data.pool_address,
      offerJettonWallet: data.offer_jetton_wallet ?? null,
      askJettonWallet: data.ask_jetton_wallet ?? null,
    };
  },
};
