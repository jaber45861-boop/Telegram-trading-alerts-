/*
 * عميل TON ZERO: يقرأ الإشارات وقائمة المتابعة من خدمة الوكيل المستقلة.
 *
 * - العنوان يُضبط وقت البناء عبر VITE_TON_ZERO_API (إعداد غير سري)، وإن غاب
 *   استُخدم نفس أصل الصفحة ("/" نسبي) فتمر الطلبات عبر rewrites /api و/ton_zero.
 * - الجلسة كوكي HttpOnly يصدرها الخادم بعد تسجيل الدخول المستقل (بريد/كلمة
 *   مرور أو Google)؛ لا يخزّن هذا الملف أي رمز جلسة في تخزين المتصفح.
 * - كل طلب يحمل credentials: "include"، والطلبات المغيّرة للحالة تحمل
 *   ترويسة X-CSRF-Token من كوكي tz_csrf.
 * - لا يتصل هذا الملف بأي محفظة ولا يوقّع ولا يرسل أي معاملة.
 */

import { CSRF_COOKIE, CSRF_HEADER, SAFE_METHODS } from "./auth-api.js";

const ENV = (typeof import.meta !== "undefined" && import.meta.env) || {};

export const API_BASE_ENV = "VITE_TON_ZERO_API";
export const SIGNAL_STATUSES = ["ACTIVE", "EXPIRED"];

/*
 * رموز 401 التي تعني أن الجلسة انتهت فعلًا (أو لم تعد موجودة). أي 401 آخر —
 * مثل invalid_credentials — لا يجوز أن يُحوّل المستخدم تلقائيًا.
 */
export const SESSION_ENDED_CODES = [
  "missing_session",
  "invalid_session",
  "session_expired",
  "session_revoked",
];

export function isSessionEnded(error) {
  if (!error || Number(error.status) !== 401) return false;
  return SESSION_ENDED_CODES.includes(String(error.code || ""));
}

function readCsrfCookie() {
  const cookie = String(globalThis.document?.cookie || "");
  if (!cookie) return "";
  for (const part of cookie.split(";")) {
    const [key, ...rest] = part.trim().split("=");
    if (key === CSRF_COOKIE) return decodeURIComponent(rest.join("="));
  }
  return "";
}

export class ZeroApiError extends Error {
  constructor(message, { status = 0, code = "network_error", details = {}, data = null } = {}) {
    super(message);
    this.name = "ZeroApiError";
    this.status = status;
    this.code = code;
    this.details = details;
    /* حمولة data كما أرسلها الخادم: تُستخدم لعرض حالة 503 (قاعدة البيانات)
       دون اعتبارها خطأ شبكة. */
    this.data = data;
  }
}

export function toNumber(value, fallback = null) {
  if (value === null || value === undefined || value === "") return fallback;
  const n = Number(value);
  return Number.isFinite(n) ? n : fallback;
}

/*
 * يقبل عنواناً مطلقاً (https:// أو http:// للتطوير المحلي) أو مساراً على نفس
 * أصل الموقع مثل /tz-api. المسار النسبي هو الخيار الآمن على Netlify: يبقى
 * الطلب على https://market-tasks.com فلا mixed content ولا حاجة لـ CORS.
 */
export function normalizeBaseUrl(value) {
  const text = String(value ?? "").trim().replace(/\/+$/, "");
  if (!text) return "";
  const absolute = /^https?:\/\/[^\s/]+/i.test(text);
  /* //evil.example عنوان بروتوكول-نسبي يخرج عن الأصل، لذلك يُرفض. */
  const sameOriginPath = /^\/(?!\/)[^\s]*$/.test(text);
  if (!absolute && !sameOriginPath) {
    throw new ZeroApiError(
      "عنوان خدمة TON ZERO يجب أن يبدأ بـ https:// (أو http:// للتطوير المحلي)، أو أن يكون مساراً على نفس الأصل مثل /tz-api.",
      { code: "invalid_base_url" },
    );
  }
  return text;
}

/*
 * صفحة https لا تستطيع استدعاء خدمة http: المتصفح يحجب الطلب (mixed content)
 * قبل أن يصل إلى الشبكة. نكشف الحالة صراحةً بدل عرض "غير متصل" المضلّل.
 */
export function mixedContentBlocked(baseUrl, locationRef = globalThis.location) {
  const protocol = String(locationRef?.protocol || "");
  return protocol === "https:" && /^http:\/\//i.test(String(baseUrl || ""));
}

export function signalsQuery({ limit = 50, address = "", status = "", refresh = false } = {}) {
  const params = new URLSearchParams();
  const safeLimit = Math.max(1, Math.min(Number(limit) || 50, 200));
  params.set("limit", String(safeLimit));
  const cleanAddress = String(address || "").trim();
  if (cleanAddress) params.set("address", cleanAddress);
  const cleanStatus = String(status || "").trim().toUpperCase();
  if (cleanStatus) {
    if (!SIGNAL_STATUSES.includes(cleanStatus)) {
      throw new ZeroApiError("مرشّح الحالة يقبل ACTIVE أو EXPIRED فقط.", {
        code: "invalid_status",
      });
    }
    params.set("status", cleanStatus);
  }
  if (refresh) params.set("refresh", "1");
  return `/api/v1/signals?${params.toString()}`;
}

/* يحوّل استجابة الخادم إلى شكل ثابت للواجهة، بلا قيم مُختلقة. */
export function normalizeSignal(raw) {
  const entry = raw && typeof raw === "object" ? raw : {};
  const conditions = (list) =>
    (Array.isArray(list) ? list : [])
      .map((item) =>
        typeof item === "string" ? item : item?.condition || item?.detail || item?.code || "",
      )
      .map((text) => String(text).trim())
      .filter(Boolean);

  const takeProfit = Array.isArray(entry.take_profit_levels) ? entry.take_profit_levels : [];
  const sizing = entry.suggested_position_size || {};
  const warnings = (Array.isArray(entry.warnings) ? entry.warnings : [])
    .map((item) => (typeof item === "string" ? item : item?.message || item?.code || ""))
    .map((text) => String(text).trim())
    .filter(Boolean);

  return {
    signalId: String(entry.signal_id || ""),
    symbol: String(entry.symbol || ""),
    address: String(entry.token_address || ""),
    pairAddress: String(entry.pair_address || ""),
    strategyId: String(entry.strategy_name || ""),
    strategyLabel: String(entry.strategy_label || entry.strategy_name || ""),
    strategyVersion: String(entry.strategy_version || ""),
    direction: entry.direction === "buy" || entry.direction === "sell" ? entry.direction : "unknown",
    strength: Math.max(0, Math.min(toNumber(entry.signal_strength, 0) ?? 0, 100)),
    confidence: String(entry.confidence || "LOW").toUpperCase(),
    riskScore: toNumber(entry.risk_score, null),
    riskStatus: String(entry.risk_status || ""),
    priceUsd: toNumber(entry.price?.usd),
    liquidityUsd: toNumber(entry.liquidity?.usd),
    volume24hUsd: toNumber(entry.volume?.h24_usd),
    stopLossUsd: toNumber(entry.stop_loss?.price_usd),
    stopLossPct: toNumber(entry.stop_loss?.distance_pct),
    takeProfitUsd: toNumber(takeProfit[0]?.price_usd),
    takeProfitPct: toNumber(takeProfit[0]?.distance_pct),
    sizeUsd: toNumber(sizing.usd_amount),
    sizeActionable: Boolean(sizing.actionable),
    sizeConstraint: String(sizing.binding_constraint || ""),
    entries: conditions(entry.entry_conditions),
    invalidations: conditions(entry.invalidation_conditions),
    warnings,
    source: String(entry.market_source?.provider || ""),
    sourceUrl: String(entry.market_source?.pair_url || ""),
    generatedAt: toNumber(entry.generated_at, 0) ?? 0,
    expiresAt: toNumber(entry.expires_at, 0) ?? 0,
    status: entry.status === "EXPIRED" ? "EXPIRED" : "ACTIVE",
    execution: String(entry.execution || "paper_only"),
  };
}

export function summarizeSignals(signals, now = Math.floor(Date.now() / 1000)) {
  const list = (Array.isArray(signals) ? signals : []).map(normalizeSignal);
  const active = list.filter((item) => item.status === "ACTIVE");
  const expired = list.filter((item) => item.status === "EXPIRED");
  const secondsLeft = (item) => (item.expiresAt ? Math.max(0, item.expiresAt - now) : 0);
  return {
    total: list.length,
    active: active.length,
    expired: expired.length,
    buys: active.filter((item) => item.direction === "buy").length,
    sells: active.filter((item) => item.direction === "sell").length,
    strongest: active.reduce(
      (best, item) => (best === null || item.strength > best.strength ? item : best),
      null,
    ),
    nearestExpiry: active.reduce(
      (soonest, item) => (soonest === null || secondsLeft(item) < secondsLeft(soonest) ? item : soonest),
      null,
    ),
  };
}

/*
 * بلا VITE_TON_ZERO_API نستخدم نفس الأصل (المسار النسبي ""): الوكيل على
 * Vercel/Netlify (rewrites /api و/ton_zero) يوصّل الطلب إلى المحرك، فيبقى على
 * https فلا mixed content، ولا حاجة لـ CORS، ولا تظهر شاشة إعداد.
 */
export function resolveBaseUrl(value) {
  return normalizeBaseUrl(value ?? "");
}

export class ZeroClient {
  constructor({ baseUrl = ENV[API_BASE_ENV] ?? "", fetchImpl = globalThis.fetch, skipAuth = false } = {}) {
    this.baseUrl = resolveBaseUrl(baseUrl);
    /*
     * صفحة https + عنوان http مطلق: المتصفح يحجب الطلب (mixed content) قبل أن
     * يصل إلى الشبكة. الوكيل على نفس الأصل (rewrites /api و/ton_zero) يوفّر نفس
     * الوصول، فنستخدمه بدل عنوان لا يمكن استخدامه أصلاً.
     */
    if (mixedContentBlocked(this.baseUrl)) this.baseUrl = "";
    /*
     * fetch الأصلي يتحقق من سياق الاستدعاء: استدعاؤه كأسلوب على هذا الكائن
     * يرمي "Illegal invocation" بلا أي طلب شبكي. نثبّته على globalThis.
     */
    this.fetchImpl = typeof fetchImpl === "function" ? fetchImpl.bind(globalThis) : null;
    /* حالة الجلسة تُقرأ من الخادم فقط؛ الكوكي HttpOnly ولا نلمسه. */
    this.user = null;
    this.expiresAt = 0;
    this.csrf = "";
    this.skipAuth = skipAuth;
  }

  /*
   * غياب VITE_TON_ZERO_API لم يعد يمنع التشغيل: المسار النسبي "" يعني نفس
   * الأصل، وهو عنوان صالح دائمًا. تبقى الشاشة الاحتياطية للعناوين المرفوضة فقط
   * (normalizeBaseUrl يرفع استثناءً قبل الوصول إلى هنا).
   */
  get configured() {
    return true;
  }

  get authenticated() {
    return Boolean(this.user) && (!this.expiresAt || this.expiresAt * 1000 > Date.now());
  }

  /* يجلب الحساب الحالي من جلسة الكوكي؛ يرمي missing_session عند غيابها. */
  async refreshSession({ signal } = {}) {
    const data = await this.#request("/api/v1/auth/me", { signal, auth: false });
    this.user = data?.user || null;
    this.csrf = String(data?.csrf_token || "");
    this.expiresAt = toNumber(data?.session?.expires_at, 0) ?? 0;
    if (!this.user) {
      throw new ZeroApiError("تتطلب هذه البيانات جلسة موثّقة.", { code: "missing_session" });
    }
    return data;
  }

  async ensureSession() {
    if (this.skipAuth) return true;
    if (this.authenticated) return true;
    await this.refreshSession();
    return true;
  }

  health({ signal } = {}) {
    return this.#request("/health", { auth: false, signal });
  }

  /*
   * جاهزية الخدمة: تعيد database/schema وstrategies/signals/scheduler.
   * عند تعذّر قاعدة البيانات يعيد الخادم 503، فنرمي ZeroApiError مع data.
   */
  readiness({ signal } = {}) {
    return this.#request("/api/v1/health", { auth: false, signal });
  }

  meta({ signal } = {}) {
    return this.#request("/api/v1/meta", { signal });
  }

  async listSignals({ limit = 50, address = "", status = "", refresh = false, signal } = {}) {
    await this.ensureSession();
    const data = await this.#request(signalsQuery({ limit, address, status, refresh }), { signal });
    return {
      items: (Array.isArray(data?.items) ? data.items : []).map(normalizeSignal),
      count: toNumber(data?.count, 0) ?? 0,
      refresh: data?.refresh || null,
      serverTime: toNumber(data?.server_time, 0) ?? 0,
    };
  }

  async signal(signalId, { signal } = {}) {
    await this.ensureSession();
    const id = String(signalId || "").trim();
    if (!id) throw new ZeroApiError("معرّف الإشارة مطلوب.", { code: "missing_signal_id" });
    return normalizeSignal(await this.#request(`/api/v1/signals/${encodeURIComponent(id)}`, { signal }));
  }

  async watchlist({ signal } = {}) {
    await this.ensureSession();
    return this.#request("/api/v1/watchlist", { signal });
  }

  async addWatch(address, { signal } = {}) {
    await this.ensureSession();
    const value = String(address || "").trim();
    if (!value) throw new ZeroApiError("أرسل عنوان Jetton.", { code: "missing_address" });
    return this.#request("/api/v1/watchlist", { method: "POST", body: { address: value }, signal });
  }

  async removeWatch(address, { signal } = {}) {
    await this.ensureSession();
    const value = String(address || "").trim();
    if (!value) throw new ZeroApiError("عنوان العملة مطلوب.", { code: "missing_address" });
    return this.#request(`/api/v1/watchlist/${encodeURIComponent(value)}`, {
      method: "DELETE",
      signal,
    });
  }

  async #request(path, { method = "GET", body, auth = true, signal } = {}) {
    if (auth && !this.skipAuth && !this.user) {
      throw new ZeroApiError("تتطلب هذه البيانات جلسة موثّقة.", { code: "missing_session" });
    }

    const headers = { accept: "application/json" };
    if (body !== undefined) headers["content-type"] = "application/json";
    if (!SAFE_METHODS.includes(String(method).toUpperCase())) {
      const token = this.csrf || readCsrfCookie();
      if (token) headers[CSRF_HEADER] = token;
    }

    let response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}${path}`, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        credentials: "include",
        signal,
      });
    } catch (error) {
      if (error?.name === "AbortError") {
        throw new ZeroApiError("أُلغي الطلب.", { code: "aborted" });
      }
      throw new ZeroApiError(
        "تعذر الوصول إلى خدمة TON ZERO. تحقق من الشبكة ومن نشر الـBackend.",
        { code: "unreachable" },
      );
    }

    let payload = null;
    try {
      payload = await response.json();
    } catch {
      payload = null;
    }

    if (!response.ok || payload?.ok === false) {
      const failure = payload?.error || {};
      if (response.status === 401) this.user = null;
      throw new ZeroApiError(failure.message || `خدمة TON ZERO أعادت خطأ HTTP ${response.status}.`, {
        status: response.status,
        code: failure.code || "http_error",
        details: failure.details || {},
        data: payload?.data ?? null,
      });
    }

    return payload?.data ?? payload ?? {};
  }
}
