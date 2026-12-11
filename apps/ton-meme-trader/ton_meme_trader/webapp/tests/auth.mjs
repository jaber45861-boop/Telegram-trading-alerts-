/*
 * اختبارات المصادقة المستقلة (Node، بلا DOM ولا شبكة):
 * عميل auth-api، حماية المسارات، صفحات الدخول/التسجيل، وكوكي CSRF.
 * التشغيل: node tests/auth.mjs
 */

import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import {
  AuthClient,
  AuthError,
  CSRF_COOKIE,
  CSRF_HEADER,
  csrfToken,
  isEmail,
  passwordIssues,
  passwordStrength,
  readCookie,
} from "../src/lib/auth-api.js";
import { DEFAULT_NEXT, nextHref, parseNext, safeNext } from "../src/views/auth-ui.js";

const WEBAPP_DIR = join(dirname(fileURLToPath(import.meta.url)), "..");
const BASE = "https://zero.example.com";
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
  return { ok: true, data, meta: {} };
}

function fakeDocument(cookie = "") {
  return { cookie };
}

/* ------------------------------ التحقق المحلي ----------------------------- */

await check("الحساب: تحقق البريد", () => {
  assert.equal(isEmail("a.b+c@example.co.uk"), true);
  for (const value of ["", "no-at", "a@b", "a..b@example.com", "x@-bad.com"]) {
    assert.equal(isEmail(value), false, value);
  }
});

await check("الحساب: سياسة كلمة المرور ومؤشر القوة", () => {
  assert.deepEqual(passwordIssues("longpassword1"), []);
  assert.ok(passwordIssues("short").length > 0);
  assert.ok(passwordIssues("onlylettershere").some((item) => item.includes("رقم")));
  assert.equal(passwordStrength("").score, 0);
  assert.ok(passwordStrength("Long-Password-1").score >= 3);
});

await check("CSRF: قراءة الكوكي غير السري فقط", () => {
  const doc = fakeDocument(`${CSRF_COOKIE}=abc%2B123; other=1`);
  assert.equal(readCookie(CSRF_COOKIE, doc), "abc+123");
  assert.equal(csrfToken(doc), "abc+123");
  assert.equal(csrfToken(fakeDocument("")), "");
});

/* --------------------------------- العميل -------------------------------- */

await check("العميل: بلا VITE_TON_ZERO_API يسجّل الدخول على نفس الأصل", async () => {
  const seen = [];
  const client = new AuthClient({
    baseUrl: "",
    fetchImpl: async (url, init = {}) => {
      seen.push({ url, init });
      return jsonResponse(
        envelope({ user: { id: "usr_1", email: "a@example.com" }, csrf_token: "csrf-1" }),
      );
    },
  });
  assert.equal(client.configured, true);
  await client.login({ email: "a@example.com", password: "longpassword1" });
  assert.equal(seen[0].url, "/api/v1/auth/login");
  assert.equal(seen[0].init.credentials, "include");
});

await check("العميل: عنوان http على صفحة https يستخدم الوكيل على نفس الأصل", async () => {
  const seen = [];
  const saved = globalThis.location;
  globalThis.location = { protocol: "https:" };
  try {
    const client = new AuthClient({
      baseUrl: "http://fr-one.enzonic.com:25528",
      fetchImpl: async (url) => {
        seen.push(url);
        return jsonResponse(envelope({ user: { id: "usr_1" }, csrf_token: "csrf-1" }));
      },
    });
    assert.equal(client.baseUrl, "");
    await client.login({ email: "a@example.com", password: "longpassword1" });
  } finally {
    globalThis.location = saved;
  }
  assert.equal(seen[0], "/api/v1/auth/login");
});

await check("العميل: تسجيل الدخول يرسل credentials ويحفظ CSRF", async () => {
  const seen = [];
  const client = new AuthClient({
    baseUrl: BASE,
    fetchImpl: async (url, init = {}) => {
      seen.push({ url, init });
      return jsonResponse(
        envelope({
          user: { id: "usr_1", email: "a@example.com" },
          csrf_token: "csrf-1",
          expires_at: 9999999999,
          source: "password",
        }),
      );
    },
  });

  const data = await client.login({ email: "a@example.com", password: "longpassword1" });
  assert.equal(data.user.id, "usr_1");
  assert.equal(client.authenticated, true);
  assert.equal(client.csrf, "csrf-1");

  assert.equal(seen[0].url, `${BASE}/api/v1/auth/login`);
  assert.equal(seen[0].init.method, "POST");
  assert.equal(seen[0].init.credentials, "include");
  assert.deepEqual(JSON.parse(seen[0].init.body), {
    email: "a@example.com",
    password: "longpassword1",
  });
  assert.equal(seen[0].init.headers[CSRF_HEADER], undefined);
});

await check("العميل: التسجيل يستخدم /auth/register ويعيد 201", async () => {
  const seen = [];
  const client = new AuthClient({
    baseUrl: BASE,
    fetchImpl: async (url, init = {}) => {
      seen.push({ url, init });
      return jsonResponse(
        envelope({ user: { id: "usr_2", email: "b@example.com" }, csrf_token: "c2" }),
        201,
      );
    },
  });
  await client.register({ email: "b@example.com", password: "longpassword1" });
  assert.equal(seen[0].url, `${BASE}/api/v1/auth/register`);
  assert.equal(client.csrf, "c2");
});

await check("العميل: الطلبات المغيّرة تحمل X-CSRF-Token من الكوكي", async () => {
  const seen = [];
  const client = new AuthClient({
    baseUrl: BASE,
    documentRef: fakeDocument(`${CSRF_COOKIE}=cookie-csrf`),
    fetchImpl: async (url, init = {}) => {
      seen.push({ url, init });
      return jsonResponse(envelope({ logged_out: true }));
    },
  });
  await client.logout();
  assert.equal(seen[0].url, `${BASE}/api/v1/auth/logout`);
  assert.equal(seen[0].init.headers[CSRF_HEADER], "cookie-csrf");
  assert.equal(seen[0].init.credentials, "include");
  assert.equal(client.user, null);
});

await check("العميل: الخروج يعمل حين يتعذر قراءة كوكي CSRF (أصل مختلف)", async () => {
  const seen = [];
  const client = new AuthClient({
    baseUrl: BASE,
    /* كوكي الخادم مضبوط على نطاق الـAPI، فلا يظهر في document.cookie للواجهة. */
    documentRef: fakeDocument(""),
    fetchImpl: async (url, init = {}) => {
      seen.push({ url, init });
      return jsonResponse(envelope({ logged_out: true }));
    },
  });
  await client.logout({ csrf: "csrf-from-auth-me" });
  assert.equal(seen[0].init.headers[CSRF_HEADER], "csrf-from-auth-me");
  assert.equal(client.user, null);
});

await check("العميل: Google يرسل credential فقط", async () => {
  const seen = [];
  const client = new AuthClient({
    baseUrl: BASE,
    fetchImpl: async (url, init = {}) => {
      seen.push({ url, init });
      return jsonResponse(envelope({ user: { id: "usr_3", email: "g@example.com" }, csrf_token: "c3" }));
    },
  });
  await client.google({ credential: "jwt-token" });
  assert.equal(seen[0].url, `${BASE}/api/v1/auth/google`);
  assert.deepEqual(JSON.parse(seen[0].init.body), { credential: "jwt-token" });
});

await check("العميل: 401 يمسح الحساب ويرفع خطأ الخادم", async () => {
  let step = 0;
  const client = new AuthClient({
    baseUrl: BASE,
    fetchImpl: async () => {
      step += 1;
      if (step === 1) {
        return jsonResponse(
          envelope({ user: { id: "usr_1", email: "a@example.com" }, csrf_token: "c1", session: {} }),
        );
      }
      return jsonResponse(
        { ok: false, error: { code: "session_expired", message: "انتهت صلاحية الجلسة." } },
        401,
      );
    },
  });
  await client.me();
  assert.equal(client.authenticated, true);
  await assert.rejects(() => client.me(), /انتهت صلاحية الجلسة/);
  assert.equal(client.user, null);
});

await check("العميل: تكرار البريد يصل كخطأ مفهوم", async () => {
  const client = new AuthClient({
    baseUrl: BASE,
    fetchImpl: async () =>
      jsonResponse(
        { ok: false, error: { code: "email_taken", message: "هذا البريد مسجّل مسبقاً." } },
        409,
      ),
  });
  await assert.rejects(
    () => client.register({ email: "a@example.com", password: "longpassword1" }),
    (error) => {
      assert.ok(error instanceof AuthError);
      assert.equal(error.status, 409);
      assert.equal(error.code, "email_taken");
      return true;
    },
  );
});

await check("العميل: فشل الشبكة برسالة عربية", async () => {
  const client = new AuthClient({
    baseUrl: BASE,
    fetchImpl: async () => {
      throw new Error("boom");
    },
  });
  await assert.rejects(() => client.me(), /تعذر الوصول إلى خدمة TON ZERO/);
});

/* ------------------------------- الوجهات -------------------------------- */

await check("الوجهة: مسار داخلي فقط ورفض Open Redirect", () => {
  assert.equal(safeNext("/zero"), "/zero");
  assert.equal(safeNext("/explore?q=dogs"), "/explore?q=dogs");
  for (const bad of [
    "",
    "zero",
    "//evil.com",
    "https://evil.com",
    "/\\evil.com",
    "/zero\tx",
    "javascript:alert(1)",
  ]) {
    assert.equal(safeNext(bad), "", JSON.stringify(bad));
  }
});

await check("الوجهة: parseNext يستخرج next ويستبدل غير الصالح بالافتراضي", () => {
  assert.equal(parseNext("#/login?next=%2Fexplore%3Fq%3Ddogs"), "/explore?q=dogs");
  assert.equal(parseNext("#/login"), DEFAULT_NEXT);
  assert.equal(parseNext("#/login?next=%2F%2Fevil.com"), DEFAULT_NEXT);
  assert.equal(parseNext("#/login?next=https%3A%2F%2Fevil.com"), DEFAULT_NEXT);
  assert.equal(parseNext("#/login?next=%2Fzero%5Cevil"), DEFAULT_NEXT);
});

await check("الوجهة: التنقل بين الدخول والتسجيل يحافظ على next في الاتجاهين", () => {
  assert.equal(nextHref("register", "#/login?next=%2Fexplore"), "#/register?next=%2Fexplore");
  assert.equal(
    nextHref("login", "#/register?next=%2Fexplore%3Fq%3Ddogs"),
    "#/login?next=%2Fexplore%3Fq%3Ddogs",
  );
  /* وجهات غير صالحة تُرفض في الاتجاهين. */
  assert.equal(nextHref("login", "#/register?next=%2F%2Fevil.com"), "#/login?next=%2Fzero");
  assert.equal(
    nextHref("register", "#/login?next=javascript%3Aalert(1)"),
    "#/register?next=%2Fzero",
  );
});

/* ------------------------- الصفحات وحماية المسارات ------------------------ */

await check("الواجهة: مسارا الدخول والتسجيل وحماية #/zero", async () => {
  const main = await readFile(join(WEBAPP_DIR, "src", "main.js"), "utf8");
  assert.match(main, /login:\s*\(\)\s*=>\s*import\("\.\/views\/login\.js"\)/);
  assert.match(main, /register:\s*\(\)\s*=>\s*import\("\.\/views\/register\.js"\)/);
  assert.match(main, /PROTECTED_ROUTES\s*=\s*new Set\(\["zero"\]\)/);
  assert.match(main, /#\/login\?next=/);

  const html = await readFile(join(WEBAPP_DIR, "index.html"), "utf8");
  assert.match(html, /href="#\/login"[^>]*data-nav="account"/);
});

await check("الواجهة: صفحات الدخول والتسجيل تحتوي الحقول وزر Google", async () => {
  for (const [file, extra] of [
    ["login.js", /تسجيل الدخول/],
    ["register.js", /إنشاء الحساب/],
  ]) {
    const source = await readFile(join(WEBAPP_DIR, "src", "views", file), "utf8");
    assert.match(source, /auth-email/);
    assert.match(source, /auth-password/);
    assert.match(source, /auth-google/);
    assert.match(source, /data-reveal/);
    assert.match(source, /import "\.\/auth\.css"/);
    assert.match(source, extra);
  }

  const login = await readFile(join(WEBAPP_DIR, "src", "views", "login.js"), "utf8");
  assert.match(login, /nextHref\("register"\)/);

  const register = await readFile(join(WEBAPP_DIR, "src", "views", "register.js"), "utf8");
  assert.match(register, /nextHref\("login"\)/);
  assert.ok(!/next=\/zero/.test(register), "لا رابط ثابت يفقد الوجهة");
  assert.match(register, /auth-confirm/);
  assert.match(register, /passwordStrength/);

  const css = await readFile(join(WEBAPP_DIR, "src", "views", "auth.css"), "utf8");
  assert.match(css, /@media \(max-width: 560px\)/);
});

await check("الواجهة: لا أسرار ولا تخزين لجلسة في ملفات المصادقة", async () => {
  for (const file of ["lib/auth-api.js", "views/login.js", "views/register.js", "views/auth-ui.js"]) {
    const source = await readFile(join(WEBAPP_DIR, "src", file), "utf8");
    assert.ok(!/localStorage|sessionStorage/.test(source), `${file}: لا تخزين محلي`);
    assert.ok(!/GOOGLE_CLIENT_SECRET|TON_ZERO_SESSION_SECRET/.test(source), `${file}: لا أسرار`);
    assert.ok(!/initData|Telegram\.WebApp|TelegramWebApp/.test(source), `${file}: لا Telegram`);
  }
});

/* --------------------------------- الملخص --------------------------------- */

const failed = results.filter((item) => !item.ok);
console.log(`\n${results.length - failed.length}/${results.length} اختباراً ناجحاً`);
if (failed.length) {
  console.log(`فشل: ${failed.map((item) => item.name).join(" · ")}`);
  process.exitCode = 1;
}
