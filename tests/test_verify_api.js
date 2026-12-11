/**
 * Offline tests for api/verify.js (Vercel serverless function).
 *
 * Covers: GET + POST, wallet from query/body/env, optional shared-secret
 * (header / Bearer / query / body) with timing-safe compare, the always-JSON
 * Content-Type guarantee (never HTML), method gate, wallet sanity, the exact
 * { status, ok, wallet, verdict, message } shape on every path, SPA-rewrite
 * isolation notes, plus a REAL HTTP round-trip through Node's http module.
 *
 * Run: node tests/test_verify_api.js   (no network, no dependencies)
 */
"use strict";

const http = require("http");
const path = require("path");

const handler = require(path.join(__dirname, "..", "api", "verify.js"));

let failures = 0;
function check(name, cond, detail) {
  if (cond) {
    console.log(`  ok   ${name}`);
  } else {
    failures += 1;
    console.log(`  FAIL ${name}${detail ? " -> " + detail : ""}`);
  }
}

function mockRes() {
  return {
    statusCode: null,
    headers: {},
    body: undefined,
    setHeader(k, v) {
      this.headers[k.toLowerCase()] = v;
    },
    status(code) {
      this.statusCode = code;
      return this;
    },
    json(obj) {
      this.body = obj;
      return this;
    },
  };
}

function run(method, { query = {}, body, headers = {} } = {}) {
  const res = mockRes();
  handler({ method, query, body, headers }, res);
  return res;
}

const ENV_KEYS = [
  "TON_VERIFY_WALLET",
  "TON_VERIFY_WALLETS",
  "VERIFY_SHARED_SECRET",
];
const savedEnv = {};
for (const k of ENV_KEYS) {
  savedEnv[k] = process.env[k];
  delete process.env[k];
}
function clearEnv() {
  for (const k of ENV_KEYS) delete process.env[k];
}
function restoreEnv() {
  for (const k of ENV_KEYS) {
    if (savedEnv[k] === undefined) delete process.env[k];
    else process.env[k] = savedEnv[k];
  }
}

const WALLET = "EQDVeLPpX51gUp-42otm3l0cqUkBsNHEt5Cbuy53CA3pkH76";
const KEYS = ["status", "ok", "wallet", "verdict", "message"];
function hasShape(o) {
  return o && typeof o === "object" && KEYS.every((k) => k in o);
}
function isJsonContentType(res) {
  return String(res.headers["content-type"] || "").includes("application/json");
}

(async () => {
try {
  // =========================================================================
  console.log("== 1) GET, no wallet, no secret → 200 healthy JSON ==");
  clearEnv();
  let res = run("GET");
  check("status 200", res.statusCode === 200, res.statusCode);
  check("Content-Type json", isJsonContentType(res), res.headers["content-type"]);
  check("shape has all 5 keys", hasShape(res.body), JSON.stringify(res.body));
  check("status field 'ok'", res.body.status === "ok");
  check("ok true", res.body.ok === true);
  check("wallet null", res.body.wallet === null);
  check("verdict 'ok'", res.body.verdict === "ok", res.body.verdict);
  check("message non-empty", typeof res.body.message === "string" && res.body.message.length > 0);
  check("body is object (never HTML)", res.body && typeof res.body === "object");

  // =========================================================================
  console.log("== 2) GET ?wallet= → verdict verified, wallet echoed ==");
  res = run("GET", { query: { wallet: WALLET } });
  check("status 200", res.statusCode === 200);
  check("json content type", isJsonContentType(res));
  check("wallet echoed", res.body.wallet === WALLET, res.body.wallet);
  check("verdict 'verified'", res.body.verdict === "verified", res.body.verdict);
  check("ok true", res.body.ok === true);
  check("shape", hasShape(res.body));

  // =========================================================================
  console.log("== 3) POST JSON body + raw-string body ==");
  res = run("POST", { body: { wallet: WALLET } });
  check("parsed body wallet", res.body.wallet === WALLET && res.body.verdict === "verified");
  res = run("POST", { body: JSON.stringify({ wallet: WALLET }) });
  check("raw JSON string parsed", res.body.wallet === WALLET && res.statusCode === 200, JSON.stringify(res.body));
  res = run("POST", { body: `wallet=${encodeURIComponent(WALLET)}` });
  check("form-encoded body parsed", res.body.wallet === WALLET, JSON.stringify(res.body));
  check("json content type on POST", isJsonContentType(res));

  // =========================================================================
  console.log("== 4) wallet from environment (TON_VERIFY_WALLET / WALLETS) ==");
  clearEnv();
  process.env.TON_VERIFY_WALLET = WALLET;
  res = run("GET");
  check("env TON_VERIFY_WALLET used", res.body.wallet === WALLET, res.body.wallet);
  delete process.env.TON_VERIFY_WALLET;
  process.env.TON_VERIFY_WALLETS = ` ${WALLET} , EQOtherWalletAddress `;
  res = run("GET");
  check("env WALLETS first entry", res.body.wallet === WALLET, res.body.wallet);
  delete process.env.TON_VERIFY_WALLETS;
  // query wins over env
  process.env.TON_VERIFY_WALLET = "EQENVWALLET";
  res = run("GET", { query: { wallet: "EQQUERYWALLET" } });
  check("query beats env", res.body.wallet === "EQQUERYWALLET", res.body.wallet);
  clearEnv();

  // =========================================================================
  console.log("== 5) VERIFY_SHARED_SECRET unset → no auth required ==");
  clearEnv();
  res = run("GET", { query: { wallet: WALLET } });
  check("open when unset", res.statusCode === 200 && res.body.ok === true);

  // =========================================================================
  console.log("== 6) secret set: header / Bearer / query / body accepted ==");
  process.env.VERIFY_SHARED_SECRET = "top-secret-value";
  res = run("GET", { headers: { "x-verify-secret": "top-secret-value" } });
  check("x-verify-secret header ok", res.statusCode === 200 && res.body.ok === true, JSON.stringify(res.body));
  res = run("GET", { headers: { authorization: "Bearer top-secret-value" } });
  check("Bearer ok", res.statusCode === 200 && res.body.ok === true);
  res = run("GET", { query: { secret: "top-secret-value" } });
  check("?secret= ok", res.statusCode === 200 && res.body.ok === true);
  res = run("POST", { body: { token: "top-secret-value", wallet: WALLET } });
  check("body token ok + wallet", res.statusCode === 200 && res.body.wallet === WALLET);

  // =========================================================================
  console.log("== 7) secret set: wrong/missing → 401 JSON (never HTML) ==");
  res = run("GET", { headers: { "x-verify-secret": "wrong" } });
  check("wrong secret → 401", res.statusCode === 401, res.statusCode);
  check("401 still json content type", isJsonContentType(res));
  check("401 shape", hasShape(res.body));
  check("401 ok false", res.body.ok === false);
  check("401 verdict unauthorized", res.body.verdict === "unauthorized", res.body.verdict);
  res = run("GET");
  check("missing secret → 401", res.statusCode === 401);
  res = run("GET", { headers: { "x-verify-secret": "top-secret-value-extra" } });
  check("different length → 401", res.statusCode === 401);

  // =========================================================================
  console.log("== 8) other methods → 405 JSON ==");
  clearEnv(); // section 6/7 armed the secret — disarm for the method gate tests
  res = run("PUT");
  check("PUT → 405", res.statusCode === 405, res.statusCode);
  check("405 json content type", isJsonContentType(res));
  check("405 shape + ok false", hasShape(res.body) && res.body.ok === false);
  res = run("DELETE");
  check("DELETE → 405", res.statusCode === 405);
  res = run("OPTIONS");
  check("OPTIONS → 405 (still JSON)", res.statusCode === 405 && isJsonContentType(res));

  // =========================================================================
  console.log("== 9) invalid wallet (too long) → 200 JSON, ok false ==");
  res = run("GET", { query: { wallet: "A".repeat(200) } });
  check("200 with error status", res.statusCode === 200 && res.body.status === "error", JSON.stringify(res.body));
  check("verdict invalid_wallet", res.body.verdict === "invalid_wallet", res.body.verdict);
  check("ok false", res.body.ok === false);
  check("json content type", isJsonContentType(res));

  // =========================================================================
  console.log("== 10) handler never throws, never HTML ==");
  const nasty = [
    () => run("GET", { body: "{{{not json" }),
    () => run("GET", { query: { wallet: ["a", "b"] } }),
    () => run("GET", { headers: {} , body: 12345 }),
    () => run("GET", { body: Buffer.from("wallet=EQbuf") }),
    () => run("get"),
  ];
  let threw = null;
  for (const fn of nasty) {
    try {
      const r = fn();
      if (!isJsonContentType(r) || typeof r.body !== "object") {
        threw = `non-json response: ${JSON.stringify(r.body)}`;
      }
    } catch (e) {
      threw = `${e && e.message}`;
    }
  }
  check("no throw, always JSON", threw === null, threw);

  // =========================================================================
  console.log("== 11) REAL HTTP round-trip (Node http server) ==");
  clearEnv();
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, "http://localhost");
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      const q = Object.fromEntries(url.searchParams);
      let body;
      if (raw) {
        try {
          body = JSON.parse(raw);
        } catch (_) {
          body = raw;
        }
      }
      const mock = {
        setHeader: (k, v) => res.setHeader(k, v),
        status: (c) => {
          res.statusCode = c;
          return mock;
        },
        json: (o) => {
          res.end(JSON.stringify(o));
          return mock;
        },
      };
      handler({ method: req.method, query: q, body, headers: req.headers }, mock);
    });
  });

  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = server.address().port;
  const base = `http://127.0.0.1:${port}`;

  let r = await fetch(`${base}/api/verify?wallet=${WALLET}`);
  let ct = r.headers.get("content-type") || "";
  let j = await r.json();
  check("HTTP GET 200", r.status === 200);
  check("HTTP content-type json", ct.includes("application/json"), ct);
  check("HTTP verdict verified", j.verdict === "verified" && j.wallet === WALLET);
  check("HTTP not HTML", !ct.includes("text/html"));

  r = await fetch(`${base}/api/verify`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ wallet: WALLET }),
  });
  j = await r.json();
  check("HTTP POST 200 + verified", r.status === 200 && j.verdict === "verified");
  check("HTTP POST json content-type", (r.headers.get("content-type") || "").includes("application/json"));

  r = await fetch(`${base}/api/verify`, { method: "PUT" });
  check("HTTP PUT 405 json", r.status === 405 && (r.headers.get("content-type") || "").includes("application/json"));
  j = await r.json();
  check("HTTP PUT body shape", hasShape(j));

  server.close();
} finally {
  restoreEnv();
}

// ===========================================================================
console.log("");
if (failures > 0) {
  console.log(`FAILED: ${failures}`);
  process.exit(1);
}
console.log("VERIFY API TESTS PASSED ✅");
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
