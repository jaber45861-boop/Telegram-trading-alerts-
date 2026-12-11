"use strict";

/*
 * /api/verify — شهادة تحقق (attestation) لمحفظة TON، للاستهلاك من البوت
 * (خادم → خادم) وليس من المتصفح.
 *
 * المبدأ الحاكم: لا نُصدر حكماً بلا مصدر.
 *   - كل فحص يحمل source = {name, url, fetched_at, kind}.
 *   - أي فحص إلزامي غير متاح (تعطل/مهلة/مزود غير مهيأ) يخفض الحكم إلى "unknown"
 *     ولا يُفسَّر غياب الدليل على أنه براءة.
 *   - "clean" مستحيل بلا مزوّد AML مُهيَّأ (VERIFY_REQUIRE_AML=true افتراضياً)،
 *     لأن TonAPI لا يقدّم فحص عقوبات/AML.
 *
 * المصادر المستخدمة هنا حصراً:
 *   1) حساب TEP-64 محلي (بلا شبكة): صلاحية العنوان + workchain.
 *   2) tonapi.io  GET /v2/accounts/{addr}            → status, is_wallet, is_scam, is_suspended, balance, last_activity
 *   3) tonapi.io  GET /v2/accounts/{addr}/jettons    → verification لكل عملة (whitelist|blacklist|none)
 *   4) مزوّد AML — غير مُنفَّذ عمداً؛ يبقى "unavailable" حتى يُهيَّأ،
 *      ولا يُدّعى وجوده.
 *
 * الخصوصية: لا يُسجَّل العنوان كاملاً في السجلات (يُسجَّل هاش قصير فقط)،
 * ولا يُخزَّن شيء على القرص. الكاش في الذاكرة فقط (TTL 5 دقائق، 500 عنوان).
 *
 * المصادقة: ترويسة مشتركة إلزامية (VERIFY_SHARED_SECRET). بلا سر → 503
 * (fail-closed) حتى لا يعمل كخدمة مفتوحة.
 */

const crypto = require("node:crypto");

const SCHEMA = "tonverify/v1";
const SUPPORTED_SCOPES = ["wallet"];
const VERDICTS = new Set(["clean", "caution", "high_risk", "unknown"]);
const STATUSES = new Set(["ok", "warn", "fail", "unavailable"]);

const TONAPI_BASE = "https://tonapi.io/v2";
const DEFAULT_TIMEOUT_MS = 2500;
const DEFAULT_TTL_MS = 300_000;
const CACHE_MAX = 500;
const RATE_MAX_KEYS = 500;
const RATE_WINDOW_MS = 60_000;

const DISCLAIMER =
  "الشهادة تصف ما أعلنته المصادر المذكورة في وقت الجلب فقط. "
  + "الحكم unknown يعني أن التحقق غير مكتمل ولا يعني أن المحفظة آمنة.";

/* --------------------------------- TEP-64 --------------------------------- */

function crc16Xmodem(bytes) {
  let crc = 0;
  for (const byte of bytes) {
    crc ^= byte << 8;
    for (let bit = 0; bit < 8; bit += 1) {
      crc = crc & 0x8000 ? ((crc << 1) ^ 0x1021) & 0xffff : (crc << 1) & 0xffff;
    }
  }
  return crc;
}

const RAW_ADDRESS = /^(-?\d{1,3}):([0-9a-fA-F]{64})$/;
const HEX_ADDRESS = /^0x([0-9a-fA-F]{64})$/;
const FRIENDLY_ADDRESS = /^[A-Za-z0-9_-]{48}$/;

/**
 * يتحقق من عنوان TON ويعيد صيغته الخام `workchain:hex`.
 * يقبل: `0:<64hex>` / `-1:<64hex>` / `0x<64hex>` / العنوان الودّي 48 حرفاً
 * بشرط سلامة checksum (TEP-64). أي شيء آخر → null.
 */
function parseTonAddress(value) {
  const text = String(value == null ? "" : value).trim();
  if (!text || text.length > 80) return null;

  const raw = RAW_ADDRESS.exec(text);
  if (raw) {
    const workchain = Number(raw[1]);
    if (!Number.isInteger(workchain) || workchain < -128 || workchain > 127) return null;
    return {
      raw: `${workchain}:${raw[2].toLowerCase()}`,
      workchain,
      bounceable: null,
      testnet: null,
      form: "raw",
    };
  }

  const hex = HEX_ADDRESS.exec(text);
  if (hex) {
    return {
      raw: `0:${hex[1].toLowerCase()}`,
      workchain: 0,
      bounceable: null,
      testnet: null,
      form: "raw_hex",
    };
  }

  if (!FRIENDLY_ADDRESS.test(text)) return null;
  let bytes;
  try {
    bytes = Buffer.from(text, "base64url");
  } catch {
    return null;
  }
  if (bytes.length !== 36) return null;
  if (crc16Xmodem(bytes.subarray(0, 34)) !== bytes.readUInt16BE(34)) return null;

  const tag = bytes[0];
  if ((tag & 0x3f) !== 0x11) return null; // 0x11 / 0x51 (+ testnet bits) فقط
  const workchain = bytes[1] > 127 ? bytes[1] - 256 : bytes[1];
  return {
    raw: `${workchain}:${bytes.subarray(2, 34).toString("hex")}`,
    workchain,
    bounceable: (tag & 0x40) === 0,
    testnet: (tag & 0x80) !== 0,
    form: "friendly",
  };
}

/* ---------------------------------- HTTP ---------------------------------- */

async function fetchJson(fetchImpl, url, headers, timeoutMs) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), Math.max(1, timeoutMs));
  try {
    const response = await fetchImpl(url, {
      method: "GET",
      headers: { accept: "application/json", ...headers },
      signal: controller.signal,
    });
    let payload = null;
    try {
      payload = await response.json();
    } catch {
      payload = null;
    }
    return { status: response.status, ok: Boolean(response.ok), payload };
  } catch (error) {
    return {
      status: 0,
      ok: false,
      payload: null,
      error: error && error.name === "AbortError" ? "timeout" : "network_error",
    };
  } finally {
    clearTimeout(timer);
  }
}

function providerSource(name, url, now, kind = "provider") {
  return { name, url, fetched_at: now, kind };
}

/* --------------------------------- الفحوص --------------------------------- */

function addressCheck(parsed, now) {
  return {
    id: "address",
    status: "ok",
    source: { name: "local/tep64", url: null, fetched_at: now, kind: "computed" },
    detail: {
      workchain: parsed.workchain,
      form: parsed.form,
      bounceable: parsed.bounceable,
      testnet: parsed.testnet,
    },
  };
}

function accountCheck(result, url, now) {
  if (!result.ok || !result.payload || typeof result.payload !== "object") {
    return {
      id: "account",
      status: "unavailable",
      source: providerSource("tonapi.io", url, now),
      detail: { reason: result.error || `http_${result.status}` },
    };
  }
  const account = result.payload;
  const detail = {
    status: typeof account.status === "string" ? account.status : null,
    is_wallet: typeof account.is_wallet === "boolean" ? account.is_wallet : null,
    is_scam: account.is_scam === true,
    is_suspended: account.is_suspended === true,
    balance_nano: String(account.balance ?? ""),
    last_activity: Number.isFinite(Number(account.last_activity)) ? Number(account.last_activity) : null,
    interfaces: Array.isArray(account.interfaces) ? account.interfaces.slice(0, 6).map(String) : [],
  };

  let status = "ok";
  const flags = [];
  if (detail.is_scam) {
    status = "fail";
    flags.push("is_scam");
  }
  if (detail.is_suspended) {
    status = "fail";
    flags.push("is_suspended");
  }
  if (status !== "fail" && detail.is_wallet === false) {
    status = "warn";
    flags.push("not_a_wallet");
  }
  if (status !== "fail" && detail.status && detail.status !== "active") {
    status = "warn";
    flags.push(`status_${detail.status}`);
  }
  return {
    id: "account",
    status,
    source: providerSource("tonapi.io", url, now),
    detail: { ...detail, flags },
  };
}

function jettonCheck(result, url, now) {
  if (!result.ok || !result.payload || !Array.isArray(result.payload.balances)) {
    return {
      id: "jetton_verification",
      status: "unavailable",
      source: providerSource("tonapi.io", url, now),
      detail: { reason: result.error || `http_${result.status}` },
    };
  }
  const balances = result.payload.balances;
  const counts = { whitelist: 0, blacklist: 0, none: 0, unknown: 0 };
  const risky = [];
  for (const entry of balances) {
    if (!entry || typeof entry !== "object") continue;
    const jetton = entry.jetton && typeof entry.jetton === "object" ? entry.jetton : {};
    const verification = String(jetton.verification || "none").toLowerCase();
    const bucket = verification in counts ? verification : "unknown";
    counts[bucket] += 1;
    if (bucket === "blacklist" && risky.length < 3) {
      risky.push({
        symbol: String(jetton.symbol || "").slice(0, 24),
        address: String(jetton.address || ""),
        verification,
      });
    }
    if (jetton.is_scam === true && bucket !== "blacklist" && risky.length < 3) {
      risky.push({
        symbol: String(jetton.symbol || "").slice(0, 24),
        address: String(jetton.address || ""),
        verification: "is_scam",
      });
    }
  }

  let status = "ok";
  const flags = [];
  if (counts.blacklist > 0) {
    status = "fail";
    flags.push("blacklisted_jetton_held");
  } else if (counts.none > 0 || counts.unknown > 0) {
    status = "warn";
    flags.push("unverified_jetton_held");
  }
  if (balances.length === 0) flags.push("no_jetton_balances");
  return {
    id: "jetton_verification",
    status,
    source: providerSource("tonapi.io", url, now),
    detail: { holdings: balances.length, counts, sample: risky, flags },
  };
}

function amlCheck(requireAml) {
  return {
    id: "aml",
    status: "unavailable",
    source: null,
    detail: {
      reason: "no_aml_provider_configured",
      required: Boolean(requireAml),
      note: "لا يوجد مزود AML/عقوبات مُهيَّأ في هذا النشر؛ لا يمكن الجزم ببراءة المحفظة.",
    },
  };
}

function computeVerdict(checks, requireAml) {
  const mandatory = new Set(["address", "account", "jetton_verification"]);
  if (requireAml) mandatory.add("aml");

  if (checks.some((check) => check.status === "fail")) {
    return { verdict: "high_risk", confidence: "high", missing: [] };
  }
  const missing = checks
    .filter((check) => mandatory.has(check.id) && check.status === "unavailable")
    .map((check) => check.id);
  if (missing.length > 0) {
    return { verdict: "unknown", confidence: "none", missing };
  }
  if (checks.some((check) => check.status === "warn")) {
    return { verdict: "caution", confidence: "medium", missing: [] };
  }
  return { verdict: "clean", confidence: requireAml ? "high" : "medium", missing: [] };
}

function buildFacts(parsed, checks) {
  const byId = Object.fromEntries(checks.map((check) => [check.id, check]));
  const account = byId.account && byId.account.status !== "unavailable" ? byId.account.detail : null;
  const jettons = byId.jetton_verification && byId.jetton_verification.status !== "unavailable"
    ? byId.jetton_verification.detail
    : null;
  return {
    workchain: parsed.workchain,
    account_status: account ? account.status : null,
    is_wallet: account ? account.is_wallet : null,
    is_scam: account ? account.is_scam : null,
    balance_nano: account ? account.balance_nano : null,
    last_activity: account ? account.last_activity : null,
    jetton_holdings: jettons ? jettons.holdings : null,
    jetton_verification: jettons ? jettons.counts : null,
    aml: "unavailable",
  };
}

/* -------------------------------- الخدمة ---------------------------------- */

function fingerprint(rawAddress) {
  return crypto.createHash("sha256").update(String(rawAddress)).digest("hex").slice(0, 16);
}

function safeEqual(left, right) {
  const a = Buffer.from(String(left == null ? "" : left));
  const b = Buffer.from(String(right == null ? "" : right));
  if (a.length !== b.length || a.length === 0) return false;
  return crypto.timingSafeEqual(a, b);
}

function readSecret(req) {
  const headers = req && req.headers ? req.headers : {};
  const authorization = String(headers.authorization || headers.Authorization || "");
  if (authorization.toLowerCase().startsWith("bearer ")) return authorization.slice(7).trim();
  return String(headers["x-verify-secret"] || "").trim();
}

function readAddress(req) {
  const query = req && req.query ? req.query : {};
  const fromQuery = typeof query.address === "string" ? query.address : "";
  if (fromQuery) return fromQuery;
  const body = req && req.body;
  if (body && typeof body === "object" && typeof body.address === "string") return body.address;
  if (typeof body === "string" && body.trim().startsWith("{")) {
    try {
      const parsed = JSON.parse(body);
      if (parsed && typeof parsed.address === "string") return parsed.address;
    } catch {
      return "";
    }
  }
  return "";
}

function send(res, status, payload) {
  res.setHeader("content-type", "application/json; charset=utf-8");
  res.setHeader("cache-control", "no-store");
  res.setHeader("x-content-type-options", "nosniff");
  res.status(status).json(payload);
}

function createVerifyHandler(options = {}) {
  const env = options.env || process.env;
  const fetchImpl = options.fetchImpl || globalThis.fetch;
  const now = options.now || (() => Date.now());
  const timeoutMs = Number(options.timeoutMs ?? env.VERIFY_TIMEOUT_MS ?? DEFAULT_TIMEOUT_MS);
  const ttlMs = Number(options.ttlMs ?? env.VERIFY_CACHE_TTL_MS ?? DEFAULT_TTL_MS);
  const rateLimit = Number.isFinite(Number(options.rateLimitPerMin))
    ? Number(options.rateLimitPerMin)
    : Number(env.VERIFY_RATE_LIMIT_PER_MIN ?? 30);
  const requireAml = options.requireAml !== undefined
    ? Boolean(options.requireAml)
    : String(env.VERIFY_REQUIRE_AML ?? "true").trim().toLowerCase() !== "false";
  const tonapiKey = String(env.TONAPI_API_KEY || "").trim();
  const logger = options.logger || console;

  const cache = new Map();
  const buckets = new Map();

  function allowed(clientIp) {
    if (!(rateLimit > 0)) return true;
    const at = now();
    let bucket = buckets.get(clientIp);
    if (!bucket || at >= bucket.resetAt) {
      if (buckets.size > RATE_MAX_KEYS) buckets.clear();
      bucket = { count: 0, resetAt: at + RATE_WINDOW_MS };
      buckets.set(clientIp, bucket);
    }
    if (bucket.count >= rateLimit) return false;
    bucket.count += 1;
    return true;
  }

  async function attest(parsed) {
    const key = fingerprint(parsed.raw);
    const at = now();
    const cached = cache.get(key);
    if (cached && at - cached.at < ttlMs) {
      return { ...cached.payload, cache: { hit: true, ttl_seconds: Math.round(ttlMs / 1000) } };
    }

    const headers = tonapiKey ? { authorization: `Bearer ${tonapiKey}` } : {};
    const accountUrl = `${TONAPI_BASE}/accounts/${encodeURIComponent(parsed.raw)}`;
    const jettonsUrl = `${TONAPI_BASE}/accounts/${encodeURIComponent(parsed.raw)}/jettons?limit=64&currencies=usd`;

    const [accountResult, jettonResult] = await Promise.all([
      fetchJson(fetchImpl, accountUrl, headers, timeoutMs),
      fetchJson(fetchImpl, jettonsUrl, headers, timeoutMs),
    ]);

    const checks = [
      addressCheck(parsed, at),
      accountCheck(accountResult, accountUrl, at),
      jettonCheck(jettonResult, jettonsUrl, at),
      amlCheck(requireAml),
    ];
    const verdict = computeVerdict(checks, requireAml);
    const payload = {
      ok: true,
      schema: SCHEMA,
      scope: "wallet",
      address: parsed.raw,
      verdict: verdict.verdict,
      confidence: verdict.confidence,
      missing: verdict.missing,
      coverage: checks.filter((check) => check.status !== "unavailable").map((check) => check.id),
      checks,
      facts: buildFacts(parsed, checks),
      as_of: at,
      disclaimer: DISCLAIMER,
      cache: { hit: false, ttl_seconds: Math.round(ttlMs / 1000) },
    };

    if (cache.size > CACHE_MAX) cache.clear();
    cache.set(key, { at, payload });
    return payload;
  }

  return async function handler(req, res) {
    const method = String((req && req.method) || "GET").toUpperCase();
    if (method !== "GET" && method !== "POST") {
      return send(res, 405, { ok: false, error: "method_not_allowed" });
    }

    const secret = String(env.VERIFY_SHARED_SECRET || "").trim();
    if (!secret) {
      return send(res, 503, {
        ok: false,
        error: "verify_not_configured",
        message: "VERIFY_SHARED_SECRET غير مضبوط؛ الخدمة معطّلة (fail-closed).",
      });
    }
    if (!safeEqual(readSecret(req), secret)) {
      return send(res, 401, { ok: false, error: "unauthorized" });
    }

    const headers = (req && req.headers) || {};
    const forwarded = String(headers["x-forwarded-for"] || "").split(",")[0].trim();
    const clientIp = forwarded || String(headers["x-real-ip"] || "unknown");
    if (!allowed(clientIp)) {
      res.setHeader("retry-after", "60");
      return send(res, 429, { ok: false, error: "rate_limited" });
    }

    const scope = String((req && req.query && req.query.scope) || "wallet").toLowerCase();
    if (!SUPPORTED_SCOPES.includes(scope)) {
      return send(res, 400, { ok: false, error: "unsupported_scope", supported: SUPPORTED_SCOPES });
    }

    const parsed = parseTonAddress(readAddress(req));
    if (!parsed) {
      return send(res, 400, {
        ok: false,
        error: "invalid_address",
        message: "العنوان ليس عنوان TON صالحاً (TEP-64 checksum).",
      });
    }

    try {
      const payload = await attest(parsed);
      logger.log(JSON.stringify({
        event: "wallet_verify",
        ref: fingerprint(parsed.raw),
        verdict: payload.verdict,
        missing: payload.missing,
        cache_hit: payload.cache.hit,
      }));
      return send(res, 200, payload);
    } catch (error) {
      // لا نُصدر حكماً عند خطأ غير متوقع، ولا نكشف تفاصيل داخلية.
      logger.error(JSON.stringify({ event: "wallet_verify_failed", ref: fingerprint(parsed.raw) }));
      return send(res, 200, {
        ok: true,
        schema: SCHEMA,
        scope: "wallet",
        address: parsed.raw,
        verdict: "unknown",
        confidence: "none",
        missing: ["internal_error"],
        coverage: [],
        checks: [{
          id: "internal_error",
          status: "unavailable",
          source: null,
          detail: { reason: "internal_error" },
        }],
        facts: null,
        as_of: now(),
        disclaimer: DISCLAIMER,
        cache: { hit: false, ttl_seconds: 0 },
      });
    }
  };
}

const handler = createVerifyHandler();
module.exports = handler;
module.exports.createVerifyHandler = createVerifyHandler;
module.exports.parseTonAddress = parseTonAddress;
module.exports.computeVerdict = computeVerdict;
module.exports.buildChecks = { addressCheck, accountCheck, jettonCheck, amlCheck };
module.exports.constants = { SCHEMA, VERDICTS, STATUSES, SUPPORTED_SCOPES };
