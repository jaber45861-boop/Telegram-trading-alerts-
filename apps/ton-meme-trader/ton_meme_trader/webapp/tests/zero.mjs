/*
 * اختبارات لوحة TON ZERO (Node): منطق العميل، حدود الأمان، وربط المسار.
 * التشغيل: node tests/zero.mjs
 * لا شبكة ولا DOM ولا محفظة: كل استدعاء fetch مُستبدل بدالة مُحاكاة.
 */

import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import {
  API_BASE_ENV,
  ZeroApiError,
  SESSION_ENDED_CODES,
  ZeroClient,
  isSessionEnded,
  mixedContentBlocked,
  normalizeBaseUrl,
  normalizeSignal,
  signalsQuery,
  summarizeSignals,
} from "../src/lib/zero-api.js";

const WEBAPP_DIR = join(dirname(fileURLToPath(import.meta.url)), "..");
const NOW = 1_700_000_000;
const TOKEN = "EQAvlWFDxGF2lXm67y4yzC17wYKD9A0guwPkMs1gOsM__NOT";

const results = [];
async function check(name, fn) {
  try {
    await fn();
    results.push({ name, ok: true });
    console.log(`✓ ${name}`);
  } catch (error) {
    results.push({ name, ok: false, error });
    console.log(`✗ ${name}\n   ${error?.message || error}`);
  }
}

function jsonResponse(payload, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => payload };
}

function envelope(data) {
  return { ok: true, data, meta: { server_time: NOW } };
}

function rawSignal(overrides = {}) {
  return {
    signal_id: "sig_0123456789abcdef",
    user_id: "tg:1",
    symbol: "TST",
    token_address: TOKEN,
    token_key: "0:" + "01".repeat(32),
    pair_address: "pair-tst",
    strategy_name: "momentum",
    strategy_label: "الزخم",
    strategy_version: "1.0.0",
    direction: "buy",
    signal_strength: "72",
    confidence: "HIGH",
    risk_score: 31,
    risk_status: "OK",
    entry_conditions: [{ code: "ema_cross", condition: "تقاطع صاعد فوق EMA" }],
    invalidation_conditions: [{ condition: "كسر آخر قاع" }],
    stop_loss: { price_usd: "0.0010", distance_pct: "0.02", modelled: true },
    take_profit_levels: [{ level: 1, price_usd: "0.0018", distance_pct: "0.5", modelled: true }],
    suggested_position_size: {
      actionable: true,
      usd_amount: "12.50",
      binding_constraint: "risk_per_trade",
      caps: {},
      notes: [],
    },
    liquidity: { usd: "52000", observed_at: "2023-11-14T00:00:00Z" },
    volume: { h1_usd: "1200", h24_usd: "24000", observed_at: "2023-11-14T00:00:00Z" },
    price: { usd: "0.0012", observed_at: "2023-11-14T00:00:00Z" },
    generated_at: NOW - 120,
    expires_at: NOW + 600,
    status: "ACTIVE",
    warnings: [{ code: "paper_only", message: "ورقي فقط" }],
    market_source: {
      provider: "dexscreener",
      pair_url: "https://dexscreener.com/ton/pair-tst",
      verified: true,
      estimated: false,
    },
    execution: "paper_only",
    ...overrides,
  };
}

/* 1) تطبيع عنوان الخدمة */
await check("عنوان الخدمة: HTTPS إلزامي وبلا شرطة نهائية", () => {
  assert.equal(normalizeBaseUrl("https://zero.example.com/"), "https://zero.example.com");
  assert.equal(normalizeBaseUrl("  http://127.0.0.1:8787  "), "http://127.0.0.1:8787");
  assert.equal(normalizeBaseUrl(""), "");
  assert.throws(() => normalizeBaseUrl("zero.example.com"), ZeroApiError);
  assert.throws(() => normalizeBaseUrl("javascript:alert(1)"), ZeroApiError);
  assert.equal(API_BASE_ENV, "VITE_TON_ZERO_API");
});

/* مسار على نفس الأصل (إعداد Netlify) وكشف حجب mixed content */
await check("العنوان: مسار نفس الأصل /tz-api مقبول وبلا شرطة نهائية", () => {
  assert.equal(normalizeBaseUrl("/tz-api"), "/tz-api");
  assert.equal(normalizeBaseUrl("/tz-api/"), "/tz-api");
  assert.equal(normalizeBaseUrl("  /gateway/zero  "), "/gateway/zero");
  assert.throws(() => normalizeBaseUrl("tz-api"), ZeroApiError);
  assert.throws(() => normalizeBaseUrl("//evil.example"), ZeroApiError);
  assert.throws(() => normalizeBaseUrl("/tz api"), ZeroApiError);
});

await check("mixed content: صفحة https لا تستدعي خدمة http", () => {
  const https = { protocol: "https:" };
  const http = { protocol: "http:" };
  assert.equal(mixedContentBlocked("http://fr-one.enzonic.com:25528", https), true);
  assert.equal(mixedContentBlocked("https://fr-one.enzonic.com", https), false);
  assert.equal(mixedContentBlocked("/tz-api", https), false);
  assert.equal(mixedContentBlocked("http://127.0.0.1:8787", http), false);
  assert.equal(mixedContentBlocked("", https), false);
});

/* 2) بناء استعلام الإشارات */
await check("الاستعلام: limit مُقيّد وstatus مُتحقّق وrefresh=1", () => {
  assert.equal(signalsQuery(), "/api/v1/signals?limit=50");
  assert.equal(signalsQuery({ limit: 500 }), "/api/v1/signals?limit=200");
  assert.equal(signalsQuery({ limit: 0 }), "/api/v1/signals?limit=50");
  assert.equal(
    signalsQuery({ address: TOKEN, status: "active", refresh: true }),
    `/api/v1/signals?limit=50&address=${encodeURIComponent(TOKEN)}&status=ACTIVE&refresh=1`,
  );
  assert.throws(() => signalsQuery({ status: "PENDING" }), /ACTIVE أو EXPIRED/);
});

/* 3) تطبيع الإشارة: أرقام من نصوص، بلا اختلاق */
await check("تطبيع الإشارة: القيم والأسباب والتحذيرات", () => {
  const signal = normalizeSignal(rawSignal());
  assert.equal(signal.direction, "buy");
  assert.equal(signal.priceUsd, 0.0012);
  assert.equal(signal.liquidityUsd, 52000);
  assert.equal(signal.volume24hUsd, 24000);
  assert.equal(signal.stopLossUsd, 0.001);
  assert.equal(signal.takeProfitUsd, 0.0018);
  assert.equal(signal.sizeUsd, 12.5);
  assert.equal(signal.sizeActionable, true);
  assert.equal(signal.strength, 72);
  assert.equal(signal.confidence, "HIGH");
  assert.deepEqual(signal.entries, ["تقاطع صاعد فوق EMA"]);
  assert.deepEqual(signal.invalidations, ["كسر آخر قاع"]);
  assert.deepEqual(signal.warnings, ["ورقي فقط"]);
  assert.equal(signal.sourceUrl, "https://dexscreener.com/ton/pair-tst");
  assert.equal(signal.status, "ACTIVE");
});

await check("تطبيع الإشارة: الحقول المفقودة لا تُختلق", () => {
  const signal = normalizeSignal({ signal_id: "sig_1", direction: "hold" });
  assert.equal(signal.direction, "unknown");
  assert.equal(signal.priceUsd, null);
  assert.equal(signal.stopLossUsd, null);
  assert.equal(signal.sizeActionable, false);
  assert.equal(signal.status, "ACTIVE");
  assert.deepEqual(signal.entries, []);
  assert.deepEqual(normalizeSignal(null).warnings, []);
});

/* 4) ملخص الإشارات */
await check("الملخص: نشطة/منتهية وشراء/بيع وأقوى إشارة", () => {
  const summary = summarizeSignals([
    rawSignal({ signal_id: "sig_a", direction: "buy", signal_strength: "61", expires_at: NOW + 600 }),
    rawSignal({
      signal_id: "sig_b",
      direction: "sell",
      signal_strength: "80",
      status: "EXPIRED",
      expires_at: NOW - 10,
    }),
    rawSignal({ signal_id: "sig_c", direction: "sell", signal_strength: "45" }),
  ]);
  assert.equal(summary.total, 3);
  assert.equal(summary.active, 2);
  assert.equal(summary.expired, 1);
  assert.equal(summary.buys, 1);
  assert.equal(summary.sells, 1);
  assert.equal(summary.strongest.signalId, "sig_a");
});

/* 6) بلا VITE_TON_ZERO_API: نفس الأصل بدل شاشة الإعداد */
await check("العميل: بلا VITE_TON_ZERO_API يطلب /api/v1/health على نفس الأصل", async () => {
  const seen = [];
  const client = new ZeroClient({
    baseUrl: "",
    fetchImpl: async (url) => {
      seen.push(url);
      return jsonResponse(envelope({ database: { ok: true, schema_version: 2 } }));
    },
  });
  assert.equal(client.configured, true);
  await client.readiness();
  assert.equal(seen[0], "/api/v1/health");
});

await check("العميل: عنوان http على صفحة https يستخدم الوكيل على نفس الأصل", async () => {
  const seen = [];
  const saved = globalThis.location;
  globalThis.location = { protocol: "https:" };
  try {
    const client = new ZeroClient({
      baseUrl: "http://fr-one.enzonic.com:25528",
      fetchImpl: async (url) => {
        seen.push(url);
        return jsonResponse(envelope({ database: { ok: true, schema_version: 2 } }));
      },
    });
    assert.equal(client.baseUrl, "");
    await client.readiness();
  } finally {
    globalThis.location = saved;
  }
  assert.equal(seen[0], "/api/v1/health");
});

/* 6b) الجاهزية عبر مسار نفس الأصل، و503 لا يُخلط بخطأ الشبكة */
await check("العميل: /api/v1/health عبر /tz-api و503 يحفظ بيانات قاعدة البيانات", async () => {
  const seen = [];
  const okFetch = async (url) => {
    seen.push(url);
    return jsonResponse(
      envelope({
        service: "TON ZERO",
        version: "1.0.0",
        trading_mode: "paper_only",
        live_execution: "disabled",
        database: { ok: true, schema_version: 2 },
        strategies: { count: 5 },
        signals: { ttl_seconds: 900 },
        scheduler: { last_run: null },
      }),
    );
  };
  const client = new ZeroClient({ baseUrl: "/tz-api", fetchImpl: okFetch });
  const ready = await client.readiness();
  assert.equal(seen[0], "/tz-api/api/v1/health");
  assert.equal(ready.database.ok, true);
  assert.equal(ready.strategies.count, 5);
  assert.equal(ready.trading_mode, "paper_only");

  const downFetch = async () =>
    jsonResponse({ ok: false, data: { database: { ok: false, schema_version: null } } }, 503);
  const down = new ZeroClient({ baseUrl: "/tz-api", fetchImpl: downFetch });
  await assert.rejects(
    () => down.readiness(),
    (error) => {
      assert.equal(error.status, 503);
      assert.equal(error.data.database.ok, false);
      return true;
    },
  );
});

/* 7) دورة كاملة: جلسة كوكي ثم إشارات ثم متابعة */
await check("العميل: جلسة الكوكي + إشارات + متابعة مع CSRF و credentials", async () => {
  const seen = [];
  const fetchImpl = async (url, init = {}) => {
    seen.push({ url, init });
    if (url.endsWith("/api/v1/auth/me")) {
      const expiresAt = Math.floor(Date.now() / 1000) + 3600;
      return jsonResponse(
        envelope({
          user: { id: "usr_1", email: "a@example.com" },
          session: { expires_at: expiresAt, source: "password" },
          csrf_token: "csrf-1",
        }),
      );
    }
    if (url.includes("/api/v1/signals?")) {
      return jsonResponse(envelope({ items: [rawSignal()], count: 1, server_time: NOW }));
    }
    if (url.endsWith("/api/v1/watchlist")) {
      return jsonResponse(envelope({ items: [], count: 0, limit: 25 }));
    }
    return jsonResponse({ ok: false, error: { code: "not_found", message: "?" } }, 404);
  };

  const client = new ZeroClient({ baseUrl: "https://zero.example.com/", fetchImpl });

  const session = await client.refreshSession();
  assert.equal(session.user.email, "a@example.com");
  assert.equal(client.authenticated, true);
  assert.equal(client.csrf, "csrf-1");

  const list = await client.listSignals({ limit: 99, refresh: true });
  assert.equal(list.items.length, 1);
  assert.equal(list.items[0].priceUsd, 0.0012);

  const watch = await client.watchlist();
  assert.equal(watch.limit, 25);

  assert.equal(seen[0].url, "https://zero.example.com/api/v1/auth/me");
  assert.equal(seen[1].url, "https://zero.example.com/api/v1/signals?limit=99&refresh=1");
  assert.ok(
    seen.every((call) => call.init.credentials === "include"),
    "كل طلب يحمل credentials: include",
  );
  assert.ok(
    seen.every((call) => !call.init.headers.authorization),
    "لا ترويسة Bearer في الواجهة",
  );
  assert.equal(seen[1].init.headers["X-CSRF-Token"], undefined, "GET لا يحمل CSRF");

  await client.addWatch("EQ" + "a".repeat(46));
  const write = seen[seen.length - 1];
  assert.equal(write.init.method, "POST");
  assert.equal(write.init.headers["X-CSRF-Token"], "csrf-1", "POST يحمل CSRF");
  assert.equal(write.init.credentials, "include");
});

/* 8) 401 يُسقط الجلسة */
await check("العميل: 401 يمسح حالة الجلسة ويعيد رسالة الخادم", async () => {
  let step = 0;
  const client = new ZeroClient({
    baseUrl: "https://zero.example.com",
    fetchImpl: async () => {
      step += 1;
      if (step === 1) {
        const expiresAt = Math.floor(Date.now() / 1000) + 3600;
        return jsonResponse(
          envelope({
            user: { id: "usr_1", email: "a@example.com" },
            session: { expires_at: expiresAt },
            csrf_token: "csrf-1",
          }),
        );
      }
      return jsonResponse(
        { ok: false, error: { code: "invalid_session", message: "الجلسة غير صالحة أو منتهية." } },
        401,
      );
    },
  });

  await client.refreshSession();
  await assert.rejects(() => client.listSignals(), /الجلسة غير صالحة/);
  assert.equal(client.user, null);
  assert.equal(client.authenticated, false);
});

/* 8.5) سياق استدعاء fetch الأصلي */
await check("العميل: fetch الأصلي يُستدعى بسياق صحيح (Illegal invocation)", async () => {
  const nativeLike = function nativeFetch() {
    if (this !== globalThis) throw new TypeError("Illegal invocation");
    return Promise.resolve(jsonResponse(envelope({ service: "TON ZERO" })));
  };
  const client = new ZeroClient({ baseUrl: "https://zero.example.com", fetchImpl: nativeLike });
  const health = await client.health();
  assert.equal(health.service, "TON ZERO");
});

/* 9) فشل الشبكة */
await check("العميل: فشل الشبكة برسالة عربية واضحة", async () => {
  const client = new ZeroClient({
    baseUrl: "https://zero.example.com",
    fetchImpl: async () => {
      throw new Error("boom");
    },
  });
  await assert.rejects(() => client.health(), /تعذر الوصول إلى خدمة TON ZERO/);
});

/* 10) المرجعية: بدون جلسة لا تُرسل طلبات محمية */
await check("العميل: لا يرسل طلبًا محميًا بلا جلسة", async () => {
  let calls = 0;
  const client = new ZeroClient({
    baseUrl: "https://zero.example.com",
    fetchImpl: async () => {
      calls += 1;
      return jsonResponse(envelope({}));
    },
  });
  await assert.rejects(() => client.listSignals(), /جلسة موثّقة/);
  /* طلب واحد فقط: محاولة قراءة الجلسة، ثم لا طلبات محمية. */
  assert.equal(calls, 1);
});

/* 11) الربط داخل التطبيق + حدود الأمان */
await check("الربط: مسار #/zero ورابط التنقل وملف الأنماط", async () => {
  const mainJs = await readFile(join(WEBAPP_DIR, "src", "main.js"), "utf8");
  assert.match(mainJs, /zero:\s*\(\)\s*=>\s*import\("\.\/views\/zero\.js"\)/);

  const html = await readFile(join(WEBAPP_DIR, "index.html"), "utf8");
  assert.match(html, /href="#\/zero"[^>]*data-nav="zero"/);

  const view = await readFile(join(WEBAPP_DIR, "src", "views", "zero.js"), "utf8");
  assert.match(view, /import "\.\/zero\.css"/);
  assert.match(view, /data-zero-refresh/);
  assert.match(view, /data-zero-remove/);
});

await check("الأمان: لا تخزين لجلسة ولا مفاتيح في ملفات اللوحة", async () => {
  const view = await readFile(join(WEBAPP_DIR, "src", "views", "zero.js"), "utf8");
  const client = await readFile(join(WEBAPP_DIR, "src", "lib", "zero-api.js"), "utf8");

  for (const source of [view, client]) {
    assert.ok(!/\b(?:local|session)Storage\s*[.[]/.test(source), "لا تخزين دائم أو مؤقت للجلسة");
    assert.ok(!/TON_ZERO_SESSION_SECRET|TON_ZERO_TELEGRAM_BOT_TOKEN/.test(source), "لا أسرار خادم");
    assert.ok(!/privateKey|mnemonic|seedPhrase/i.test(source), "لا مفاتيح محفظة");
    assert.ok(!/initData|Telegram/.test(source), "لا اعتماد على Telegram");
  }
  /* الكوكي الوحيد المقروء من JS هو رمز CSRF غير السري. */
  assert.ok(!/tz_session/.test(client), "لا يقرأ رمز الجلسة HttpOnly");
  assert.match(client, /credentials:\s*"include"/);
});

/* انتهاء الجلسة مقابل 401 غير متعلق بها */
await check("الجلسة: 401 لا يُحوّل إلا عند انتهاء الجلسة فعلًا", () => {
  for (const code of SESSION_ENDED_CODES) {
    assert.equal(isSessionEnded({ status: 401, code }), true, code);
  }
  assert.equal(isSessionEnded({ status: 401, code: "invalid_credentials" }), false);
  assert.equal(isSessionEnded({ status: 401 }), false);
  assert.equal(isSessionEnded({ status: 403, code: "csrf_failed" }), false);
  assert.equal(isSessionEnded({ status: 500, code: "internal_error" }), false);
  assert.equal(isSessionEnded(null), false);
});

await check("الجلسة: لوحة الوكيل تحوّل إلى الدخول مع next وتحفظ غير ذلك", async () => {
  const view = await readFile(join(WEBAPP_DIR, "src", "views", "zero.js"), "utf8");
  assert.match(view, /isSessionEnded\(error\)/);
  assert.match(view, /#\/login\?next=\$/);
  assert.match(view, /encodeURIComponent\("\/zero"\)/);
  /* لا يبقى أي تحويل مباشر على status === 401 بلا فحص الرمز. */
  assert.ok(!/status === 401/.test(view), "لا يوجد فحص 401 خام في اللوحة");
});

/* الملخص */
const failed = results.filter((item) => !item.ok);
console.log(`\n${results.length - failed.length}/${results.length} اختباراً ناجحاً`);
if (failed.length) {
  console.log(`فشل: ${failed.map((item) => item.name).join(" · ")}`);
  process.exitCode = 1;
}
