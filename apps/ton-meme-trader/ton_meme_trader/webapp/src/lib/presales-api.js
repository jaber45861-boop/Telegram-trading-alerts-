/*
 * إدراجات TON القادمة والبيع المسبق: تطبيع ثلاثة مصادر في شكل بطاقة واحد.
 * 1) القائمة المنسّقة (src/data/upcoming-ton.json) للبيع المسبق المجدول و TGE.
 * 2) GeckoTerminal new_pools: أحدث المجمعات = إدراج فعلي خلال الساعات الأخيرة.
 * 3) DexScreener profiles/boosts: عملات أُعلنت ولم يظهر لها مجمع سيولة بعد.
 * أي مصدر يفشل لا يُسقط الصفحة: تُعرض المصادر الناجحة ويُبلَّغ عن الفاشل.
 */

import curatedFeed from "../data/upcoming-ton.json" with { type: "json" };
import { dex, gecko } from "./api.js";
import { isTonAddress, shortAddress } from "./format.js";

export const JUST_LAUNCHED_MS = 60 * 60 * 1000;
export const RECENT_POOL_MS = 24 * 60 * 60 * 1000;
/* حد أعلى لعدد عملات ما قبل السيولة التي نتحقق من مجمعاتها بنداء واحد. */
export const PRE_LIQUIDITY_LIMIT = 12;

export const PRESALE_KINDS = {
  presale: { badge: "بيع مسبق نشط", tone: "presale" },
  upcoming: { badge: "قريباً على DEX", tone: "upcoming" },
  launched: { badge: "أُدرجت للتو", tone: "launched" },
  recent: { badge: "إدراج حديث", tone: "recent" },
};

export const PRESALE_FILTERS = [
  { id: "all", label: "الكل" },
  { id: "presale", label: "بيع مسبق / قيد التجميع" },
  { id: "upcoming", label: "إدراج قريب" },
  { id: "launched", label: "أُدرجت للتو (< 1 ساعة)" },
];

/* لا نعرض المجمعات المقوّمة بعملة مستقرة أو TON كعملة أساس. */
const STABLE_SYMBOLS = new Set(["TON", "USD₮", "USDT", "USDC", "JUSDT", "TSUSDE", "USDE", "USDD"]);

/* أسماء المنصات كما يعرضها GeckoTerminal في relationships.dex. */
const DEX_LABELS = {
  stonfi: "STON.fi",
  "stonfi-v2": "STON.fi",
  dedust: "DeDust",
  "dedust-v2": "DeDust",
  tonco: "TONCO",
  "tonco-v2": "TONCO",
};

export function dexLabel(id) {
  const key = String(id || "").trim().toLowerCase();
  if (!key) return "GeckoTerminal";
  return DEX_LABELS[key] || key;
}

/* يقبل ISO أو ثواني/مللي ثانية ويُعيد مللي ثانية أو null. */
export function parseTimeMs(value) {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "number") {
    if (!Number.isFinite(value) || value <= 0) return null;
    return value < 1e11 ? Math.round(value * 1000) : Math.round(value);
  }
  const parsed = Date.parse(String(value));
  return Number.isFinite(parsed) ? parsed : null;
}

/* روابط خارجية فقط: لا javascript: ولا مسارات نسبية من بيانات خارجية. */
export function safeUrl(value) {
  const text = String(value ?? "").trim();
  if (/^ipfs:\/\//i.test(text)) {
    const path = text.replace(/^ipfs:\/\//i, "").replace(/^ipfs\//i, "");
    return `https://ipfs.io/ipfs/${path}`;
  }
  return /^https?:\/\/[^\s]+$/i.test(text) ? text : null;
}

function ratio(current, target) {
  const value = Number(current);
  const goal = Number(target);
  if (!Number.isFinite(value) || !Number.isFinite(goal) || goal <= 0) return null;
  return Math.min(1, Math.max(0, value / goal));
}

function scannerLinks({ address, poolAddress }) {
  const links = [];
  if (address) {
    links.push({ id: "tonviewer", label: "Tonviewer", url: `https://tonviewer.com/${encodeURIComponent(address)}` });
    links.push({ id: "dyor", label: "DYOR.io", url: `https://dyor.io/token/${encodeURIComponent(address)}` });
  }
  if (poolAddress) {
    links.push({
      id: "geckoterminal",
      label: "GeckoTerminal",
      url: `https://www.geckoterminal.com/ton/pools/${encodeURIComponent(poolAddress)}`,
    });
  } else if (address) {
    links.push({ id: "dexscreener", label: "DexScreener", url: `https://dexscreener.com/ton/${encodeURIComponent(address)}` });
  }
  return links;
}

/* مجمع جديد من GeckoTerminal: بلا عقد بيع مسبق، لكن عمره يحدّد نوعه. */
export function normalizeGeckoPool(pool, { now = Date.now() } = {}) {
  if (!pool) return null;
  const poolAddress = pool.poolAddress || null;
  const address = pool.baseTokenAddress || null;
  if (!poolAddress && !address) return null;
  const createdAt = parseTimeMs(pool.createdAt);
  const ageMs = createdAt === null ? null : Math.max(0, now - createdAt);
  const kind = ageMs !== null && ageMs < JUST_LAUNCHED_MS ? "launched" : "recent";
  const symbol = String(pool.baseSymbol || "").trim() || "—";
  return {
    id: `gecko:${poolAddress || address}`,
    source: "gecko",
    kind,
    name: String(pool.name || symbol).replace(/\s+/g, " ").trim(),
    symbol,
    address,
    poolAddress,
    logo: pool.logo || null,
    platform: dexLabel(pool.dexId),
    priceUsd: Number(pool.priceUsd) || null,
    priceNative: Number(pool.priceNative) > 0 ? Number(pool.priceNative) : null,
    fdvUsd: Number(pool.fdvUsd) || null,
    liquidityUsd: Number(pool.liquidityUsd) || null,
    initialLiquidityUsd: null,
    targetLiquidityUsd: null,
    progress: null,
    raise: null,
    launchAt: null,
    createdAt,
    ageMs,
    verified: false,
    liquidityLocked: null,
    sample: false,
    note: "",
    links: scannerLinks({ address, poolAddress }),
  };
}

/* إعلان DexScreener: قد يملك مجمعاً أو لا؛ الاسم/الرمز غير متاحين فيه. */
export function normalizeDexToken(entry, { now = Date.now() } = {}) {
  const address = entry?.tokenAddress || null;
  if (!address || !isTonAddress(address)) return null;
  const description = String(entry?.description || "").replace(/\s+/g, " ").trim();
  const name = description ? description.slice(0, 72) : `عملة ${shortAddress(address, 4, 4)}`;
  const extra = (Array.isArray(entry?.links) ? entry.links : [])
    .map((link) => {
      const url = safeUrl(link?.url);
      if (!url) return null;
      const type = String(link?.type || "").toLowerCase();
      const label = link?.label || (type === "twitter" ? "X" : type === "telegram" ? "Telegram" : type === "website" ? "الموقع" : null);
      return label ? { id: `link:${type || label}`, label, url } : null;
    })
    .filter(Boolean)
    .slice(0, 3);
  return {
    id: `dex:${address}`,
    source: "dexscreener",
    kind: "presale",
    name,
    symbol: null,
    address,
    poolAddress: null,
    logo: safeUrl(entry?.icon),
    platform: "DexScreener",
    priceUsd: null,
    fdvUsd: null,
    liquidityUsd: null,
    initialLiquidityUsd: null,
    targetLiquidityUsd: null,
    progress: null,
    raise: null,
    launchAt: null,
    createdAt: null,
    ageMs: null,
    verified: false,
    liquidityLocked: null,
    sample: false,
    note: "",
    links: [...extra, ...scannerLinks({ address })],
  };
}

/*
 * عنصر من القائمة المنسّقة. kind اختياري: يُشتق من وقت الإدراج إن غاب.
 * العناصر المعلّمة sample=true تظهر بشارة "نموذج" ولا تُقدَّم كمشاريع حقيقية.
 */
export function normalizeCurated(item, { now = Date.now() } = {}) {
  if (!item || typeof item !== "object") return null;
  const isDemo = item.sample === true || item.isDemo === true || item.demo === true || item.isSample === true;
  if (isDemo) return null;
  if (/demo|sample/i.test(String(item.id || "")) || /demo/i.test(String(item.name || "")) || /demo/i.test(String(item.symbol || ""))) return null;
  const launchAt = parseTimeMs(item.launchAt)
    ?? (Number.isFinite(Number(item.launchInMinutes))
      ? Math.round(now + Number(item.launchInMinutes) * 60_000)
      : null);
  const declared = PRESALE_KINDS[item.kind] ? item.kind : null;
  const kind = declared || (launchAt === null
    ? "presale"
    : launchAt > now
      ? "upcoming"
      : now - launchAt < JUST_LAUNCHED_MS
        ? "launched"
        : "recent");
  /* قائمة منسّقة قديمة جداً ولا وقت إدراج قادم لها: لا فائدة من عرضها. */
  if (!declared && kind === "recent" && launchAt !== null && now - launchAt > RECENT_POOL_MS) return null;

  const address = isTonAddress(item.address) ? item.address : null;
  const poolAddress = isTonAddress(item.poolAddress) ? item.poolAddress : null;
  const currentTon = Number(item.raise?.currentTon);
  const targetTon = Number(item.raise?.targetTon);
  const raise = Number.isFinite(currentTon) && Number.isFinite(targetTon) && targetTon > 0
    ? { currentTon, targetTon }
    : null;
  const initialLiquidityUsd = Number(item.liquidity?.initialUsd);
  const targetLiquidityUsd = Number(item.liquidity?.targetUsd);
  const progress = (raise ? ratio(raise.currentTon, raise.targetTon) : null)
    ?? (kind === "presale" ? ratio(initialLiquidityUsd, targetLiquidityUsd) : null);
  const links = (Array.isArray(item.links) ? item.links : [])
    .map((link, index) => {
      const url = safeUrl(link?.url);
      return url ? { id: `curated:${index}`, label: link?.label || "الموقع", url } : null;
    })
    .filter(Boolean);

  return {
    id: `curated:${item.id || item.symbol || launchAt || address || "item"}`,
    source: "curated",
    kind,
    name: String(item.name || item.symbol || "—").trim(),
    symbol: String(item.symbol || "").trim() || null,
    address,
    poolAddress,
    logo: safeUrl(item.logo),
    platform: String(item.platform || "Presale").trim(),
    priceUsd: Number(item.priceUsd) || null,
    fdvUsd: Number(item.fdvUsd) || null,
    liquidityUsd: Number.isFinite(initialLiquidityUsd) ? initialLiquidityUsd : null,
    initialLiquidityUsd: Number.isFinite(initialLiquidityUsd) ? initialLiquidityUsd : null,
    targetLiquidityUsd: Number.isFinite(targetLiquidityUsd) && targetLiquidityUsd > 0 ? targetLiquidityUsd : null,
    progress,
    raise,
    launchAt,
    createdAt: launchAt,
    ageMs: launchAt === null ? null : Math.max(0, now - launchAt),
    verified: Boolean(item.verified),
    liquidityLocked: typeof item.liquidityLocked === "boolean" ? item.liquidityLocked : null,
    sample: Boolean(item.sample),
    note: String(item.note || "").slice(0, 180),
    links: [...links, ...scannerLinks({ address, poolAddress })],
  };
}

/* ثراء العنصر: نفضّل ما يملك مجمعاً حقيقياً على إعلان بلا سيولة. */
function richness(item) {
  return (item.poolAddress ? 3 : 0) + (item.address ? 1 : 0) + (item.progress !== null ? 1 : 0);
}

export function dedupeListings(items) {
  const map = new Map();
  for (const item of items) {
    if (!item) continue;
    const key = item.address ? `addr:${String(item.address).toLowerCase()}` : `id:${item.id}`;
    const current = map.get(key);
    if (!current || richness(item) > richness(current)) map.set(key, item);
  }
  return [...map.values()];
}

const KIND_RANK = { upcoming: 0, presale: 1, launched: 2, recent: 3 };

/* الأقرب إدراجاً أولاً، ثم الأعلى اكتمالاً، ثم الأحدث مجمعاً. */
export function sortListings(items) {
  return [...items].sort((a, b) => {
    const rank = (KIND_RANK[a.kind] ?? 9) - (KIND_RANK[b.kind] ?? 9);
    if (rank !== 0) return rank;
    if (a.kind === "upcoming") {
      const left = a.launchAt ?? Infinity;
      const right = b.launchAt ?? Infinity;
      if (left !== right) return left - right;
    } else if (a.kind === "presale") {
      const left = a.progress ?? -1;
      const right = b.progress ?? -1;
      if (left !== right) return right - left;
    }
    return (b.createdAt ?? 0) - (a.createdAt ?? 0);
  });
}

export function filterListings(items, filterId = "all") {
  const safe = (items || []).filter((item) => !item?.sample && !item?.isDemo && !item?.demo);
  if (!filterId || filterId === "all") return safe;
  return safe.filter((item) => item.kind === filterId);
}

/* عدّاد نصوصي: أيام للبعيد، وساعات/دقائق/ثوانٍ للأقرب. */
export function fmtCountdown(ms) {
  const delta = Number(ms);
  if (!Number.isFinite(delta)) return "—";
  if (delta <= 0) return "بدأ الآن";
  const total = Math.floor(delta / 1000);
  const days = Math.floor(total / 86_400);
  const hours = Math.floor((total % 86_400) / 3_600);
  const minutes = Math.floor((total % 3_600) / 60);
  const seconds = total % 60;
  const pad = (value) => String(value).padStart(2, "0");
  if (days > 0) return `${days}ي ${pad(hours)}س ${pad(minutes)}د`;
  if (hours > 0) return `${pad(hours)}:${pad(minutes)}:${pad(seconds)}`;
  return `${pad(minutes)}:${pad(seconds)}`;
}

function sourceError(error) {
  return String(error?.message || "تعذّر الاتصال بالمصدر.").slice(0, 140);
}

/* قائمة العملات المنسّقة الجاهزة للعرض (اختبارات وواجهة). */
export function curatedListings({ now = Date.now(), feed = curatedFeed } = {}) {
  const items = Array.isArray(feed?.items) ? feed.items : [];
  return items.map((item) => normalizeCurated(item, { now })).filter(Boolean);
}

/*
 * تجميع مرن: كل مصدر يُحلّ على حدة، والفشل يُبلَّغ عنه في sources بدل رمي استثناء.
 * fetchers قابلة للحقن كي تختبر الاختبارات الفشل الجزئي والكلي بلا شبكة.
 */
export async function loadPresales({ signal, now = Date.now(), fetchers = {}, feed = curatedFeed } = {}) {
  const newPools = fetchers.newPools || ((options) => gecko.newPools(options));
  const profiles = fetchers.profiles || ((options) => dex.tokenProfiles(options));
  const boosts = fetchers.boosts || ((options) => dex.tokenBoosts(options));
  const pairs = fetchers.pairs || ((addresses, options) => dex.pairsForAddresses(addresses, options));

  const curatedItems = curatedListings({ now, feed });
  const sources = [{ id: "curated", label: "قائمة منسّقة", ok: true, count: curatedItems.length, error: null }];

  const [poolsResult, profilesResult, boostsResult] = await Promise.allSettled([
    newPools({ signal }),
    profiles({ signal }),
    boosts({ signal }),
  ]);

  const poolItems = [];
  if (poolsResult.status === "fulfilled") {
    for (const pool of poolsResult.value || []) {
      const symbol = String(pool?.baseSymbol || "").toUpperCase();
      if (!pool?.baseTokenAddress || STABLE_SYMBOLS.has(symbol)) continue;
      const item = normalizeGeckoPool(pool, { now });
      if (!item) continue;
      if (item.ageMs !== null && item.ageMs > RECENT_POOL_MS) continue;
      poolItems.push(item);
    }
    sources.push({ id: "gecko", label: "GeckoTerminal · مجمعات جديدة", ok: true, count: poolItems.length, error: null });
  } else {
    sources.push({ id: "gecko", label: "GeckoTerminal · مجمعات جديدة", ok: false, count: 0, error: sourceError(poolsResult.reason) });
  }

  /* ندمج الملفات والدفعات ثم نُبقي إعلاناً واحداً لكل عنوان (الملف أغنى). */
  const announcementMap = new Map();
  for (const [result, id, label] of [
    [profilesResult, "profiles", "DexScreener · ملفات عملات"],
    [boostsResult, "boosts", "DexScreener · دفعات ترويجية"],
  ]) {
    if (result.status !== "fulfilled") {
      sources.push({ id, label, ok: false, count: 0, error: sourceError(result.reason) });
      continue;
    }
    let accepted = 0;
    for (const entry of result.value || []) {
      const item = normalizeDexToken(entry, { now });
      if (!item) continue;
      const key = item.address.toLowerCase();
      /* الملفات تُعالج قبل الدفعات، وأول إعلان لكل عنوان هو الأغنى. */
      if (announcementMap.has(key)) continue;
      announcementMap.set(key, item);
      accepted += 1;
    }
    sources.push({ id, label, ok: true, count: accepted, error: null });
  }

  const knownAddresses = new Set(poolItems.map((item) => String(item.address).toLowerCase()));
  const candidates = [...announcementMap.values()]
    .filter((item) => !knownAddresses.has(item.address.toLowerCase()))
    .slice(0, PRE_LIQUIDITY_LIMIT);

  let pairMap = null;
  if (candidates.length) {
    try {
      pairMap = await pairs(candidates.map((item) => item.address), { signal });
      sources.push({ id: "pairs", label: "تحقق المجمعات · DexScreener", ok: true, count: pairMap?.size || 0, error: null });
    } catch (error) {
      pairMap = null;
      sources.push({ id: "pairs", label: "تحقق المجمعات · DexScreener", ok: false, count: 0, error: sourceError(error) });
    }
  }

  const preLiquidity = [];
  for (const candidate of candidates) {
    /* له مجمع تداول فعلاً: يظهر في تبويب المجمعات الجديدة لا هنا. */
    if (pairMap?.has(candidate.address.toLowerCase())) continue;
    preLiquidity.push({
      ...candidate,
      note: pairMap
        ? "أُعلنت على DexScreener ولم يظهر لها مجمع سيولة بعد."
        : "تعذّر التحقق من وجود مجمع؛ تحقق يدوياً قبل أي مشاركة.",
    });
  }

  return {
    items: sortListings(dedupeListings([...curatedItems, ...poolItems, ...preLiquidity]))
      .filter((item) => !item?.sample && !item?.isDemo && !item?.demo),
    sources,
    updatedAt: now,
  };
}
