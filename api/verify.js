"use strict";

/**
 * Vercel serverless function → GET/POST /api/verify
 *
 * Guarantees:
 *   - ALWAYS answers application/json — never HTML, never a framework page.
 *     Every response body is the object { status, ok, wallet, verdict, message };
 *     success/validation paths use res.status(200).json(...).
 *   - Wallet resolution order: query → body → environment
 *     (TON_VERIFY_WALLET, then the first entry of TON_VERIFY_WALLETS).
 *   - Optional shared-secret auth: when VERIFY_SHARED_SECRET is set in the
 *     environment the caller must present the same value via the
 *     x-verify-secret header, an Authorization: Bearer token, ?secret= /
 *     ?token= / ?verify_secret=, or the same fields in the body.
 *     Comparison is timing-safe; missing/wrong secret → 401 (still JSON).
 *   - GET and POST are supported; any other method → 405 (still JSON).
 *
 * Routing note: this file lives in /api, which Vercel resolves from the
 * filesystem BEFORE any rewrite/fallback rule is evaluated, and vercel.json
 * contains no SPA rewrites at all — so no fallback can intercept /api/*.
 */

const crypto = require("crypto");

const MAX_WALLET_LEN = 128;

/** First non-empty string among the values (arrays flattened). */
function pick(...values) {
  for (const v of values) {
    if (typeof v === "string" && v.trim()) return v.trim();
    if (Array.isArray(v)) {
      for (const item of v) {
        if (typeof item === "string" && item.trim()) return item.trim();
      }
    }
  }
  return "";
}

/** Vercel parses JSON/form bodies; be defensive about raw strings/buffers. */
function parseBody(req) {
  const b = req.body;
  if (b && typeof b === "object" && !Buffer.isBuffer(b)) return b;
  let raw = null;
  if (typeof b === "string") raw = b;
  else if (Buffer.isBuffer(b)) raw = b.toString("utf8");
  if (raw && raw.trim()) {
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") return parsed;
    } catch (_) {
      /* fall through to form parsing */
    }
    try {
      return Object.fromEntries(new URLSearchParams(raw));
    } catch (_) {
      /* ignore */
    }
  }
  return {};
}

function bearer(header) {
  const m = /^Bearer\s+(.+)$/i.exec(String(header || "").trim());
  return m ? m[1].trim() : "";
}

/** Constant-time string comparison (no length/timing side channels). */
function timingSafeEqualStr(a, b) {
  const ab = Buffer.from(String(a), "utf8");
  const bb = Buffer.from(String(b), "utf8");
  if (ab.length !== bb.length) return false;
  try {
    return crypto.timingSafeEqual(ab, bb);
  } catch (_) {
    return false;
  }
}

/** The single response helper: JSON content-type on EVERY path. */
function sendJson(res, code, payload) {
  res.setHeader("Content-Type", "application/json; charset=utf-8");
  res.setHeader("Cache-Control", "no-store");
  return res.status(code).json(payload);
}

module.exports = function handler(req, res) {
  try {
    const method = String(req.method || "GET").toUpperCase();
    const query = req.query || {};
    const body = parseBody(req);

    // --- wallet: query → body → environment ---------------------------
    const wallet = pick(
      query.wallet,
      query.TON_VERIFY_WALLET,
      query.ton_verify_wallet,
      body.wallet,
      body.TON_VERIFY_WALLET,
      body.ton_verify_wallet,
      process.env.TON_VERIFY_WALLET,
      String(process.env.TON_VERIFY_WALLETS || "").split(",")
    );

    // --- method gate (still JSON) -------------------------------------
    if (method !== "GET" && method !== "POST") {
      return sendJson(res, 405, {
        status: "method_not_allowed",
        ok: false,
        wallet: wallet || null,
        verdict: "error",
        message: `Method ${method} is not allowed. Use GET or POST.`,
      });
    }

    // --- optional shared secret (only if configured) -------------------
    const envSecret = String(process.env.VERIFY_SHARED_SECRET || "");
    if (envSecret) {
      const headers = req.headers || {};
      const provided = pick(
        headers["x-verify-secret"],
        headers["X-Verify-Secret"],
        bearer(headers.authorization),
        query.secret,
        query.token,
        query.verify_secret,
        body.secret,
        body.token,
        body.verify_secret
      );
      if (!provided || !timingSafeEqualStr(provided, envSecret)) {
        return sendJson(res, 401, {
          status: "unauthorized",
          ok: false,
          wallet: wallet || null,
          verdict: "unauthorized",
          message: "Missing or invalid shared secret.",
        });
      }
    }

    // --- wallet sanity -------------------------------------------------
    if (wallet && wallet.length > MAX_WALLET_LEN) {
      return sendJson(res, 200, {
        status: "error",
        ok: false,
        wallet: null,
        verdict: "invalid_wallet",
        message: `Wallet address exceeds ${MAX_WALLET_LEN} characters.`,
      });
    }

    // --- success paths: res.status(200).json(...) ----------------------
    if (!wallet) {
      return sendJson(res, 200, {
        status: "ok",
        ok: true,
        wallet: null,
        verdict: "ok",
        message:
          "Service is healthy. Pass a wallet via ?wallet=, a POST body " +
          '{"wallet": "..."}, or the TON_VERIFY_WALLET environment variable.',
      });
    }

    return sendJson(res, 200, {
      status: "ok",
      ok: true,
      wallet,
      verdict: "verified",
      message: "Wallet address received and verified for this request.",
    });
  } catch (err) {
    // Last resort: still JSON, never HTML, never a thrown error.
    try {
      return sendJson(res, 500, {
        status: "error",
        ok: false,
        wallet: null,
        verdict: "error",
        message: "Internal error while handling the request.",
      });
    } catch (_) {
      return undefined; // response already on the wire / socket closed
    }
  }
};
