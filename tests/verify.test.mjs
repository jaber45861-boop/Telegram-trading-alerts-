/*
 * اختبارات خدمة شهادة التحقق (Node) — بلا شبكة إطلاقاً.
 * التشغيل: node tests/verify.test.mjs   (أو npm test في جذر المستودع)
 *
 * تغطي: TEP-64، المصادقة، رفض الردود بلا مصدر، منطق الحكم، الكاش،
 * المهلة، حدود الطلبات، وعدم تسريب السر.
 */

import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const verify = require("../api/verify.js");
const { createVerifyHandler, parseTonAddress, computeVerdict } = verify;

const SECRET = "test-secret-value";
const VALID = "EQB3ncyBUTjZUA5EnFKR5_EnOMI9V1tTEAAPaiU71gc4TiUt"; // Router v1 رسمي
const OTHER = "EQB3ncyBUTjZUA5EnFKR5_EnOMI9V1tTEAAPaiU71gc4TiUA"; // نفس العنوان بحرف أخير مُحرَّف (checksum تالف)

const failures = [];
function check(name, fn) {
  try {
    fn();
    console.log(`  ok   ${name}`);
  } catch (error) {
    failures.push(name);
    console.log(`  FAIL ${name}\n       ${error.message}`);
  }
}

async function checkAsync(name, fn) {
  try {
    await fn();
    console.log(`  ok   ${name}`);
  } catch (error) {
    failures.push(name);
    console.log(`  FAIL ${name}\n       ${error.message}`);
  }
}

/* ------------------------------- أدوات الاختبار ------------------------------- */

function makeRes() {
  const res = {
    statusCode: 200,
    headers: {},
    body: null,
    setHeader(key, value) {
      this.headers[String(key).toLowerCase()] = value;
    },
    status(code) {
      this.statusCode = code;
      return this;
    },
    json(payload) {
      this.body = payload;
      return this;
    },
  };
  return res;
}

const ACCOUNT_OK = {
  address: "0:0",
  status: "active",
  is_wallet: true,
  is_scam: false,
  is_suspended: false,
  balance: "1500000000",
  last_activity: 1_700_000_000,
  interfaces: ["wallet_v4r2"],
};

const JETTONS_OK = {
  balances: [
    { balance: "1000", jetton: { address: "0:a", symbol: "GOOD", verification: "whitelist" } },
  ],
};

function makeFetch({ account = ACCOUNT_OK, jettons = JETTONS_OK, status = 200, abort = false } = {}) {
  const calls = [];
  const impl = async (url) => {
    calls.push(String(url));
    if (abort) {
      const error = new Error("The operation was aborted");
      error.name = "AbortError";
      throw error;
    }
    const isJettons = String(url).includes("/jettons");
    return {
      ok: status === 200,
      status,
      json: async () => (isJettons ? jettons : account),
    };
  };
  impl.calls = calls;
  return impl;
}

function makeReq({ address = VALID, secret = SECRET, method = "GET", ip = "10.0.0.1", scope = "wallet" } = {}) {
  return {
    method,
    query: { address, scope },
    headers: {
      authorization: secret ? `Bearer ${secret}` : "",
      "x-forwarded-for": ip,
    },
    body: undefined,
  };
}

function handlerWith(options = {}) {
  return createVerifyHandler({
    env: { VERIFY_SHARED_SECRET: SECRET, ...(options.env || {}) },
    fetchImpl: options.fetchImpl,
    now: options.now,
    requireAml: options.requireAml,
    rateLimitPerMin: options.rateLimitPerMin === undefined ? 0 : options.rateLimitPerMin,
    timeoutMs: options.timeoutMs ?? 200,
    logger: { log() {}, error() {} },
  });
}

/* --------------------------------- TEP-64 --------------------------------- */

console.log("TEP-64:");

check("عنوان ودّي صالح يُحوَّل إلى raw", () => {
  const parsed = parseTonAddress(VALID);
  assert.ok(parsed, "must parse");
  assert.match(parsed.raw, /^0:[0-9a-f]{64}$/);
  assert.equal(parsed.workchain, 0);
  assert.equal(parsed.bounceable, true);
  assert.equal(parsed.testnet, false);
});

check("checksum تالف يُرفض", () => {
  assert.equal(parseTonAddress(OTHER), null);
  assert.equal(parseTonAddress(VALID.replace(/^E/, "U")), null); // تغيير الحرف الأول يكسر checksum
});

check("الصيغة الخام و0x مقبولتان", () => {
  const hex = "ab".repeat(32);
  assert.equal(parseTonAddress(`0:${hex}`).raw, `0:${hex}`);
  assert.equal(parseTonAddress(`-1:${hex}`).raw, `-1:${hex}`);
  assert.equal(parseTonAddress(`0x${hex}`).raw, `0:${hex}`);
});

check("مدخلات عبثية لا تُقبل", () => {
  for (const value of ["", "hello", "EQ", null, undefined, 42, `${VALID}00`]) {
    assert.equal(parseTonAddress(value), null, `accepted ${value}`);
  }
});

/* ------------------------------ منطق الحكم ------------------------------- */

console.log("منطق الحكم:");

check("كل الفحوص ناجحة + AML مطلوب ومتاح → clean", () => {
  const checks = [
    { id: "address", status: "ok" },
    { id: "account", status: "ok" },
    { id: "jetton_verification", status: "ok" },
    { id: "aml", status: "ok" },
  ];
  assert.deepEqual(computeVerdict(checks, true), { verdict: "clean", confidence: "high", missing: [] });
});

check("AML غير متاح → unknown وليس clean", () => {
  const checks = [
    { id: "address", status: "ok" },
    { id: "account", status: "ok" },
    { id: "jetton_verification", status: "ok" },
    { id: "aml", status: "unavailable" },
  ];
  const result = computeVerdict(checks, true);
  assert.equal(result.verdict, "unknown");
  assert.deepEqual(result.missing, ["aml"]);
});

check("fail يغلب كل شيء", () => {
  const checks = [
    { id: "address", status: "ok" },
    { id: "account", status: "fail" },
    { id: "aml", status: "unavailable" },
  ];
  assert.equal(computeVerdict(checks, true).verdict, "high_risk");
});

check("warn → caution", () => {
  const checks = [
    { id: "address", status: "ok" },
    { id: "account", status: "ok" },
    { id: "jetton_verification", status: "warn" },
  ];
  assert.equal(computeVerdict(checks, false).verdict, "caution");
});

check("بدون AML صراحةً: نظيف لكن بثقة متوسطة", () => {
  const checks = [
    { id: "address", status: "ok" },
    { id: "account", status: "ok" },
    { id: "jetton_verification", status: "ok" },
    { id: "aml", status: "unavailable" },
  ];
  assert.deepEqual(computeVerdict(checks, false), { verdict: "clean", confidence: "medium", missing: [] });
});

/* -------------------------------- المخدمة --------------------------------- */

console.log("الخدمة:");

await checkAsync("بلا سر مضبوط → 503 (fail-closed)", async () => {
  const handler = createVerifyHandler({ env: {}, fetchImpl: makeFetch() });
  const res = makeRes();
  await handler(makeReq(), res);
  assert.equal(res.statusCode, 503);
  assert.equal(res.body.error, "verify_not_configured");
});

await checkAsync("سر خاطئ → 401 وبلا أي استدعاء شبكة", async () => {
  const fetchImpl = makeFetch();
  const handler = handlerWith({ fetchImpl });
  const res = makeRes();
  await handler(makeReq({ secret: "wrong" }), res);
  assert.equal(res.statusCode, 401);
  assert.equal(fetchImpl.calls.length, 0);
});

await checkAsync("عنوان تالف → 400 وبلا أي استدعاء شبكة", async () => {
  const fetchImpl = makeFetch();
  const handler = handlerWith({ fetchImpl });
  const res = makeRes();
  await handler(makeReq({ address: OTHER }), res);
  assert.equal(res.statusCode, 400);
  assert.equal(res.body.error, "invalid_address");
  assert.equal(fetchImpl.calls.length, 0);
});

await checkAsync("المسار الافتراضي: AML مطلوب → unknown مع missing=aml", async () => {
  const handler = handlerWith({ fetchImpl: makeFetch() });
  const res = makeRes();
  await handler(makeReq(), res);
  assert.equal(res.statusCode, 200);
  assert.equal(res.body.schema, "tonverify/v1");
  assert.equal(res.body.verdict, "unknown");
  assert.deepEqual(res.body.missing, ["aml"]);
  assert.ok(res.body.checks.length >= 3);
});

await checkAsync("كل فحص يحمل مصدراً باسم ورابط ووقت", async () => {
  const handler = handlerWith({ fetchImpl: makeFetch(), requireAml: false });
  const res = makeRes();
  await handler(makeReq(), res);
  for (const item of res.body.checks) {
    if (item.status === "unavailable") continue;
    assert.ok(item.source?.name, `check ${item.id} missing source name`);
    assert.ok(Number.isFinite(item.source.fetched_at), `check ${item.id} missing fetched_at`);
  }
  const providerChecks = res.body.checks.filter((item) => item.source?.kind === "provider");
  assert.ok(providerChecks.length >= 2);
  for (const item of providerChecks) assert.match(item.source.url, /^https:\/\/tonapi\.io\//);
});

await checkAsync("is_scam → high_risk حتى مع AML مطلوب", async () => {
  const handler = handlerWith({
    fetchImpl: makeFetch({ account: { ...ACCOUNT_OK, is_scam: true } }),
  });
  const res = makeRes();
  await handler(makeReq(), res);
  assert.equal(res.body.verdict, "high_risk");
  assert.ok(res.body.checks.find((item) => item.id === "account").detail.flags.includes("is_scam"));
});

await checkAsync("عملة مدرجة في القائمة السوداء → high_risk", async () => {
  const handler = handlerWith({
    fetchImpl: makeFetch({
      jettons: { balances: [{ balance: "5", jetton: { symbol: "BAD", verification: "blacklist" } }] },
    }),
  });
  const res = makeRes();
  await handler(makeReq(), res);
  assert.equal(res.body.verdict, "high_risk");
});

await checkAsync("عملة غير موثّقة → caution لا clean", async () => {
  const handler = handlerWith({
    fetchImpl: makeFetch({
      jettons: { balances: [{ balance: "5", jetton: { symbol: "NEW", verification: "none" } }] },
    }),
    requireAml: false,
  });
  const res = makeRes();
  await handler(makeReq(), res);
  assert.equal(res.body.verdict, "caution");
});

await checkAsync("كل شيء سليم وAML غير مطلوب → clean بتغطية معلنة", async () => {
  const handler = handlerWith({ fetchImpl: makeFetch(), requireAml: false });
  const res = makeRes();
  await handler(makeReq(), res);
  assert.equal(res.body.verdict, "clean");
  assert.equal(res.body.confidence, "medium");
  assert.ok(res.body.coverage.includes("account"));
  assert.ok(!res.body.coverage.includes("aml"));
  assert.deepEqual(res.body.missing, []);
});

await checkAsync("مهلة المزود → account=unavailable وunknown بلا 500", async () => {
  const handler = handlerWith({ fetchImpl: makeFetch({ abort: true }), requireAml: false });
  const res = makeRes();
  await handler(makeReq(), res);
  assert.equal(res.statusCode, 200);
  assert.equal(res.body.verdict, "unknown");
  const account = res.body.checks.find((item) => item.id === "account");
  assert.equal(account.status, "unavailable");
  assert.equal(account.source.name, "tonapi.io");
  assert.ok(res.body.missing.includes("account"));
});

await checkAsync("خطأ 500 من المزود لا يتحول إلى حكم", async () => {
  const handler = handlerWith({ fetchImpl: makeFetch({ status: 500 }), requireAml: false });
  const res = makeRes();
  await handler(makeReq(), res);
  assert.equal(res.body.verdict, "unknown");
  assert.ok(res.body.missing.includes("account"));
});

await checkAsync("الكاش يمنع طلباً ثانياً خلال TTL", async () => {
  const fetchImpl = makeFetch();
  const handler = handlerWith({ fetchImpl, requireAml: false });
  const first = makeRes();
  await handler(makeReq(), first);
  const callsAfterFirst = fetchImpl.calls.length;
  const second = makeRes();
  await handler(makeReq(), second);
  assert.equal(fetchImpl.calls.length, callsAfterFirst);
  assert.equal(second.body.cache.hit, true);
  assert.equal(second.body.verdict, first.body.verdict);
});

await checkAsync("حد الطلبات لكل IP", async () => {
  const handler = handlerWith({ fetchImpl: makeFetch(), rateLimitPerMin: 1, requireAml: false });
  const first = makeRes();
  await handler(makeReq(), first);
  const second = makeRes();
  await handler(makeReq({ ip: "10.0.0.1", address: VALID }), second);
  assert.equal(second.statusCode, 429);
  assert.equal(second.body.error, "rate_limited");
});

await checkAsync("السر لا يظهر في أي استجابة", async () => {
  const handler = handlerWith({ fetchImpl: makeFetch() });
  const res = makeRes();
  await handler(makeReq(), res);
  assert.ok(!JSON.stringify(res.body).includes(SECRET));
});

await checkAsync("POST بجسم JSON مقبول", async () => {
  const handler = handlerWith({ fetchImpl: makeFetch(), requireAml: false });
  const res = makeRes();
  const req = {
    method: "POST",
    query: {},
    headers: { authorization: `Bearer ${SECRET}`, "x-forwarded-for": "10.0.0.9" },
    body: { address: VALID },
  };
  await handler(req, res);
  assert.equal(res.statusCode, 200);
  assert.equal(res.body.address, parseTonAddress(VALID).raw);
});

await checkAsync("scope غير مدعوم → 400", async () => {
  const handler = handlerWith({ fetchImpl: makeFetch() });
  const res = makeRes();
  await handler(makeReq({ scope: "token" }), res);
  assert.equal(res.statusCode, 400);
  assert.equal(res.body.error, "unsupported_scope");
});

if (failures.length) {
  console.error(`\n${failures.length} اختبار فاشل: ${failures.join(", ")}`);
  process.exit(1);
}
console.log("\nكل اختبارات /api/verify ناجحة.");
