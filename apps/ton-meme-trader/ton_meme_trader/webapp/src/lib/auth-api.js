/*
 * عميل المصادقة المستقلة: بريد/كلمة مرور + Google Identity Services.
 *
 * - الجلسة تعيش في كوكي HttpOnly يصدره الخادم؛ لا يقرأها هذا الملف ولا يخزّنها.
 * - الطلبات تحمل credentials: "include" لتُرسل الكوكي مع كل استدعاء.
 * - الطلبات المغيّرة للحالة تحمل ترويسة X-CSRF-Token من كوكي tz_csrf القابل للقراءة.
 * - لا مفاتيح سرية هنا: معرّف عميل Google عام، والسر يبقى على الخادم.
 */

const ENV = (typeof import.meta !== "undefined" && import.meta.env) || {};

export const API_BASE_ENV = "VITE_TON_ZERO_API";
export const GOOGLE_CLIENT_ID_ENV = "VITE_GOOGLE_CLIENT_ID";
export const CSRF_COOKIE = "tz_csrf";
export const CSRF_HEADER = "X-CSRF-Token";
export const SAFE_METHODS = ["GET", "HEAD", "OPTIONS"];

export class AuthError extends Error {
  constructor(message, { status = 0, code = "network_error", details = {} } = {}) {
    super(message);
    this.name = "AuthError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

/*
 * بلا VITE_TON_ZERO_API نستخدم نفس الأصل (المسار النسبي ""): rewrites /api و
 * /ton_zero على Vercel/Netlify تصل الطلب بالمحرك، فلا mixed content ولا CORS.
 */
export function resolveBaseUrl(value) {
  return normalizeBaseUrl(value ?? "");
}

/* عنوان مطلق (https/http) أو مسار على نفس أصل الموقع مثل /tz-api. */
export function normalizeBaseUrl(value) {
  const text = String(value ?? "").trim().replace(/\/+$/, "");
  if (!text) return "";
  const absolute = /^https?:\/\/[^\s/]+/i.test(text);
  /* //evil.example عنوان بروتوكول-نسبي يخرج عن الأصل، لذلك يُرفض. */
  const sameOriginPath = /^\/(?!\/)[^\s]*$/.test(text);
  if (!absolute && !sameOriginPath) {
    throw new AuthError(
      "عنوان خدمة TON ZERO يجب أن يبدأ بـ https:// (أو http:// للتطوير المحلي)، أو أن يكون مساراً على نفس الأصل مثل /tz-api.",
      { code: "invalid_base_url" },
    );
  }
  return text;
}

/* صفحة https تستدعي http: المتصفح يحجب الطلب (mixed content). */
export function mixedContentBlocked(baseUrl, locationRef = globalThis.location) {
  const protocol = String(locationRef?.protocol || "");
  return protocol === "https:" && /^http:\/\//i.test(String(baseUrl || ""));
}

export function readCookie(name, documentRef = globalThis.document) {
  const cookie = String(documentRef?.cookie || "");
  if (!cookie) return "";
  for (const part of cookie.split(";")) {
    const [key, ...rest] = part.trim().split("=");
    if (key === name) return decodeURIComponent(rest.join("="));
  }
  return "";
}

export function csrfToken(documentRef = globalThis.document) {
  return readCookie(CSRF_COOKIE, documentRef);
}

export function googleClientId() {
  return String(ENV[GOOGLE_CLIENT_ID_ENV] || "").trim();
}

export function passwordIssues(password, { minLength = 10, requiresLetter = true, requiresDigit = true } = {}) {
  const value = String(password || "");
  const issues = [];
  if (value.length < minLength) issues.push(`كلمة المرور يجب أن تكون ${minLength} أحرف على الأقل.`);
  if (requiresLetter && value && !/[A-Za-z\u0600-\u06FF]/.test(value)) {
    issues.push("أضف حرفاً واحداً على الأقل.");
  }
  if (requiresDigit && value && !/[0-9]/.test(value)) issues.push("أضف رقماً واحداً على الأقل.");
  return issues;
}

export function passwordStrength(password, { minLength = 10 } = {}) {
  const value = String(password || "");
  if (!value) return { score: 0, label: "فارغة" };
  let score = 0;
  if (value.length >= minLength) score += 1;
  if (value.length >= minLength + 4) score += 1;
  if (/[A-Z]/.test(value) && /[a-z]/.test(value)) score += 1;
  if (/[^A-Za-z0-9]/.test(value)) score += 1;
  const labels = ["ضعيفة", "ضعيفة", "مقبولة", "جيدة", "قوية"];
  return { score, label: labels[Math.min(score, labels.length - 1)] };
}

export function isEmail(value) {
  const text = String(value || "").trim();
  if (!text || text.length > 254 || text.includes("..")) return false;
  return /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$/.test(
    text,
  );
}

export class AuthClient {
  constructor({
    baseUrl = ENV[API_BASE_ENV] ?? "",
    fetchImpl = globalThis.fetch,
    documentRef = globalThis.document,
  } = {}) {
    this.baseUrl = resolveBaseUrl(baseUrl);
    /* عنوان http على صفحة https محجوب من المتصفح؛ نستخدم الوكيل على نفس الأصل. */
    if (mixedContentBlocked(this.baseUrl)) this.baseUrl = "";
    /*
     * fetch الأصلي يتحقق من سياق الاستدعاء؛ تثبيته على globalThis يمنع
     * "Illegal invocation" دون أي طلب شبكي.
     */
    this.fetchImpl = typeof fetchImpl === "function" ? fetchImpl.bind(globalThis) : null;
    this.documentRef = documentRef;
    this.user = null;
    this.csrf = "";
  }

  /* المسار النسبي "" (نفس الأصل) إعداد صالح، فلا شاشة "غير مضبوطة". */
  get configured() {
    return true;
  }

  get googleEnabled() {
    return Boolean(googleClientId());
  }

  get authenticated() {
    return Boolean(this.user);
  }

  register({ email, password } = {}) {
    return this.#session("/api/v1/auth/register", { email, password }, "POST");
  }

  login({ email, password } = {}) {
    return this.#session("/api/v1/auth/login", { email, password }, "POST");
  }

  google({ credential, nonce = "" } = {}) {
    const body = { credential };
    if (nonce) body.nonce = nonce;
    return this.#session("/api/v1/auth/google", body, "POST");
  }

  linkGoogle({ credential } = {}) {
    return this.#request("/api/v1/auth/google/link", { method: "POST", body: { credential } });
  }

  /*
   * ``csrf`` lets a caller pass a token obtained from ``/auth/me`` (JSON).
   * On a cross-origin dashboard the readable tz_csrf cookie belongs to the API
   * host, so document.cookie cannot see it and logout would 403 without this.
   */
  async logout({ csrf = "" } = {}) {
    try {
      await this.#request("/api/v1/auth/logout", { method: "POST", body: {}, csrf });
    } finally {
      this.user = null;
      this.csrf = "";
    }
    return { logged_out: true };
  }

  async me({ signal } = {}) {
    const data = await this.#request("/api/v1/auth/me", { signal });
    this.user = data?.user || null;
    this.csrf = String(data?.csrf_token || this.csrf || csrfToken(this.documentRef) || "");
    return data;
  }

  async csrf() {
    const data = await this.#request("/api/v1/auth/csrf");
    this.csrf = String(data?.csrf_token || this.csrf || "");
    return this.csrf;
  }

  async #session(path, body, method) {
    const data = await this.#request(path, { method, body });
    this.user = data?.user || null;
    this.csrf = String(data?.csrf_token || csrfToken(this.documentRef) || "");
    return data;
  }

  async #request(path, { method = "GET", body, csrf = "", signal } = {}) {
    if (!this.fetchImpl) {
      throw new AuthError("هذا المتصفح لا يدعم fetch.", { code: "unsupported" });
    }

    const headers = { accept: "application/json" };
    if (body !== undefined) headers["content-type"] = "application/json";
    if (!SAFE_METHODS.includes(method.toUpperCase())) {
      const token = this.csrf || csrf || csrfToken(this.documentRef);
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
        throw new AuthError("أُلغي الطلب.", { code: "aborted" });
      }
      throw new AuthError(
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
      if (response.status === 401) {
        this.user = null;
        this.csrf = "";
      }
      throw new AuthError(
        failure.message || `خدمة TON ZERO أعادت خطأ HTTP ${response.status}.`,
        {
          status: response.status,
          code: failure.code || "http_error",
          details: failure.details || {},
        },
      );
    }

    return payload?.data ?? payload ?? {};
  }
}
