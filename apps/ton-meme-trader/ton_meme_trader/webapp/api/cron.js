import { dispatchNotification } from "./_notify.js";

async function sendRingAlert(payload) {
  const url = process.env.RING_ALERT_WEBHOOK || process.env.VITE_RING_ALERT_WEBHOOK;
  if (!url) return;
  const secret = process.env.RING_ALERT_SECRET || process.env.VITE_RING_ALERT_SECRET;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 2000);
  try {
    await fetch(url, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        ...(secret ? { "x-ring-alert-secret": secret } : {}),
      },
      body: JSON.stringify({ source: "ton-meme-trader", sentAt: new Date().toISOString(), ...payload }),
      signal: controller.signal,
    });
  } catch {}
  finally { clearTimeout(timer); }
}

export default async function handler(req, res) {
  res.setHeader("Content-Type", "application/json");
  res.setHeader("Cache-Control", "public, s-maxage=60, stale-while-revalidate=120");

  try {
    const isReadOnly = req.query?.dryRun === "true" || req.query?.status === "true";

    const CACHE_TTL = 75000;
    globalThis.__cronCache = globalThis.__cronCache || { data: null, ts: 0 };

    if (!isReadOnly) {
      const cronSecret = process.env.CRON_SECRET;
      if (!cronSecret || req.query?.secret !== cronSecret) {
        return res.status(401).json({ ok: false, error: "Invalid or missing CRON_SECRET" });
      }
      return res.status(200).json({
        ok: true,
        mode: "vercel-serverless",
        message: "Cloud cron endpoint is live. Trade execution is disabled in this deployment.",
      });
    }

    const target = req.query?.token || req.query?.address || process.env.TARGET_TOKEN_ADDRESS || "EQANcW45W0Tp91bzvHayaPO6-6hf1Lm4XIWZ4rN6L5ofPWdb";

    function normalizeTonAddress(address) {
      if (!address) return "";
      const addr = String(address).trim();
      if (/^[0-9]+:[0-9a-fA-F]+$/.test(addr)) return addr.toLowerCase();
      try {
        const b64 = addr.replace(/-/g, "+").replace(/_/g, "/");
        const pad = b64.length % 4 === 0 ? "" : "=".repeat(4 - (b64.length % 4));
        const binary = atob(b64 + pad);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
        if (bytes.length < 36) return addr.toLowerCase();
        const workchain = bytes[1] > 127 ? bytes[1] - 256 : bytes[1];
        const hash = bytes.slice(2, 34);
        const hex = Array.from(hash).map((b) => b.toString(16).padStart(2, "0")).join("");
        return `${workchain}:${hex}`;
      } catch {
        return addr.toLowerCase();
      }
    }

    const normTarget = normalizeTonAddress(target);

    const now = Date.now();
    if (globalThis.__cronCache.data && now - globalThis.__cronCache.ts < CACHE_TTL) {
      return res.status(200).json({ ...globalThis.__cronCache.data, fromCache: true });
    }

    const missingEnv = [];
    if (!process.env.TARGET_TOKEN_ADDRESS && !req.query?.token && !req.query?.address) missingEnv.push("TARGET_TOKEN_ADDRESS (optional, default ATF used)");
    if (!process.env.UPSTASH_REDIS_REST_URL && !process.env.KV_REST_API_URL) missingEnv.push("UPSTASH_REDIS_REST_URL or KV_REST_API_URL (optional, in-memory cache used)");

    async function tryGecko() {
      const poolsRes = await fetch(`https://api.geckoterminal.com/api/v2/networks/ton/tokens/${target}/pools?page=1`, {
        headers: { accept: "application/json;version=20230302" },
      });
      if (!poolsRes.ok) throw new Error(`GeckoTerminal pools HTTP ${poolsRes.status}`);
      const poolsData = await poolsRes.json();
      if (!poolsData?.data?.length) throw new Error("No pools found for token");
      const poolAddress = poolsData.data[0].attributes.address;
      const ohlcvRes = await fetch(
        `https://api.geckoterminal.com/api/v2/networks/ton/pools/${poolAddress}/ohlcv/minute?aggregate=15&limit=30`,
        { headers: { accept: "application/json;version=20230302" } }
      );
      if (!ohlcvRes.ok) throw new Error(`GeckoTerminal OHLCV HTTP ${ohlcvRes.status}`);
      const ohlcvData = await ohlcvRes.json();
      const list = ohlcvData?.data?.attributes?.ohlcv_list || [];
      if (!list.length) throw new Error("No OHLCV data available");
      const closes = list.map((c) => Number(c[1])).filter((n) => Number.isFinite(n));

      function ema(prices, period) {
        if (prices.length < period) return null;
        const mult = 2 / (period + 1);
        let value = prices.slice(0, period).reduce((a, b) => a + b, 0) / period;
        for (let i = period; i < prices.length; i++) value = (prices[i] - value) * mult + value;
        return value;
      }
      function rsi(closes, period = 14) {
        if (closes.length < period + 1) return null;
        let gains = 0, losses = 0;
        for (let i = 1; i <= period; i++) {
          const change = closes[i] - closes[i - 1];
          if (change > 0) gains += change; else losses -= change;
        }
        let avgGain = gains / period;
        let avgLoss = losses / period;
        for (let i = period + 1; i < closes.length; i++) {
          const change = closes[i] - closes[i - 1];
          const gain = change > 0 ? change : 0;
          const loss = change < 0 ? -change : 0;
          avgGain = (avgGain * (period - 1) + gain) / period;
          avgLoss = (avgLoss * (period - 1) + loss) / period;
        }
        if (avgLoss === 0) return 100;
        const rs = avgGain / avgLoss;
        return 100 - 100 / (1 + rs);
      }

      const ema9 = ema(closes, 9);
      const ema21 = ema(closes, 21);
      const rsi14 = rsi(closes, 14);
      const currentPrice = closes.length ? closes[closes.length - 1] : null;

      let action = "HOLD";
      let reason = "";
      if (ema9 === null || ema21 === null) reason = "Insufficient data for indicator calculation";
      else if (ema9 > ema21 * 1.005) { action = "BUY"; reason = "EMA9 above EMA21 — bullish"; }
      else if (ema9 < ema21 * 0.995) { action = "SELL"; reason = "EMA9 below EMA21 — bearish"; }
      else reason = "EMA9 within threshold of EMA21 — neutral";

      return {
        ok: true,
        mode: "vercel-serverless",
        source: "geckoterminal",
        action,
        reason,
        status: action,
        price: currentPrice,
        ema9,
        ema21,
        rsi14,
        walletAddress: null,
        walletTonBalance: 0,
        walletTokenBalance: 0,
        timestamp: Date.now(),
        missingEnv,
      };
    }

    async function tryDexScreener() {
      const urls = [
        `https://api.dexscreener.com/latest/dex/tokens/${target}`,
        `https://api.dexscreener.com/tokens/v1/ton/${target}`,
      ];
      for (const url of urls) {
        const res = await fetch(url);
        if (!res.ok) continue;
        const data = await res.json();
        const pairs = Array.isArray(data) ? data : (data.pairs || []);
        const tonPairs = pairs.filter((p) => p.chainId === "ton");
        const pool = tonPairs.sort((a, b) => (Number(b.liquidity?.usd) || 0) - (Number(a.liquidity?.usd) || 0))[0];
        if (!pool) continue;
        return {
          ok: true,
          mode: "vercel-serverless",
          source: "dexscreener",
          action: "HOLD",
          reason: "DexScreener fallback (no OHLCV indicators)",
          status: "HOLD",
          price: Number(pool.priceUsd) || null,
          ema9: null,
          ema21: null,
          rsi14: null,
          walletAddress: null,
          walletTonBalance: 0,
          walletTokenBalance: 0,
          timestamp: Date.now(),
          missingEnv,
        };
      }
      throw new Error("No DexScreener pair");
    }

    async function tryStonfi() {
      try {
        const res = await fetch(`https://api.ston.fi/v1/assets/${encodeURIComponent(target)}`);
        if (res.ok) {
          const data = await res.json();
          const asset = data.asset || data;
          const price = Number(asset.dex_usd_price ?? asset.third_party_usd_price ?? asset.third_party_price_usd);
          if (Number.isFinite(price)) {
            return {
              ok: true,
              mode: "vercel-serverless",
              source: "stonfi",
              action: "HOLD",
              reason: "STON.fi fallback (no OHLCV indicators)",
              status: "HOLD",
              price,
              ema9: null,
              ema21: null,
              rsi14: null,
              walletAddress: null,
              walletTonBalance: 0,
              walletTokenBalance: 0,
              timestamp: Date.now(),
              missingEnv,
            };
          }
        }
      } catch {}

      const res = await fetch("https://api.ston.fi/v1/assets");
      if (!res.ok) throw new Error(`STON.fi HTTP ${res.status}`);
      const data = await res.json();
      const asset = (data.asset_list || []).find((a) => normalizeTonAddress(a.contract_address) === normTarget);
      if (!asset) throw new Error("Token not found in STON.fi assets");
      const price = Number(asset.dex_usd_price ?? asset.third_party_usd_price ?? asset.third_party_price_usd);
      if (!Number.isFinite(price)) throw new Error("No STON.fi price");
      return {
        ok: true,
        mode: "vercel-serverless",
        source: "stonfi",
        action: "HOLD",
        reason: "STON.fi fallback (no OHLCV indicators)",
        status: "HOLD",
        price,
        ema9: null,
        ema21: null,
        rsi14: null,
        walletAddress: null,
        walletTonBalance: 0,
        walletTokenBalance: 0,
        timestamp: Date.now(),
        missingEnv,
      };
    }

    async function tryTonApi() {
      const res = await fetch(`https://tonapi.io/v2/rates?tokens=${encodeURIComponent(target)}&currencies=usd`);
      if (!res.ok) throw new Error(`TonAPI HTTP ${res.status}`);
      const data = await res.json();
      const rates = data.rates?.ton || data.rates?.TON || Object.values(data.rates || {})[0];
      const price = Number(rates?.prices?.USD);
      if (!Number.isFinite(price)) throw new Error("No TonAPI price");
      return {
        ok: true,
        mode: "vercel-serverless",
        source: "tonapi",
        action: "HOLD",
        reason: "TonAPI fallback (no OHLCV indicators)",
        status: "HOLD",
        price,
        ema9: null,
        ema21: null,
        rsi14: null,
        walletAddress: null,
        walletTonBalance: 0,
        walletTokenBalance: 0,
        timestamp: Date.now(),
        missingEnv,
      };
    }

    const sources = [tryGecko, tryDexScreener, tryStonfi, tryTonApi];
    let lastError = null;
    for (const source of sources) {
      try {
        const result = await source();
        globalThis.__cronCache.data = result;
        globalThis.__cronCache.ts = Date.now();
        if (result.action === "BUY" || result.action === "SELL") {
          const lastRing = globalThis.__cronAlert || 0;
          if (Date.now() - lastRing > 300000) {
            globalThis.__cronAlert = Date.now();
            try { await sendRingAlert({ event: "cron_signal", source: result.source, action: result.action, reason: result.reason, price: result.price, target }); } catch {}
          }
          const lastNotify = globalThis.__cronNotify || 0;
          if (Date.now() - lastNotify > 300000) {
            globalThis.__cronNotify = Date.now();
            try { await dispatchNotification({ type: result.action, status: result.reason, price: result.price, address: target }); } catch {}
          }
        }
        return res.status(200).json(result);
      } catch (error) {
        lastError = error;
      }
    }

    if (globalThis.__cronCache.data) {
      return res.status(200).json({ ...globalThis.__cronCache.data, fromCache: true, stale: true });
    }

    return res.status(200).json({
      ok: true,
      mode: "vercel-serverless",
      action: "HOLD",
      reason: "سحابة غير متاحة مؤقتاً (429 أو فشل المصادر)",
      status: "HOLD",
      price: null,
      ema9: null,
      ema21: null,
      rsi14: null,
      walletAddress: null,
      walletTonBalance: 0,
      walletTokenBalance: 0,
      source: "none",
      timestamp: Date.now(),
      missingEnv,
      error: lastError?.message || "All sources failed",
    });
  } catch (error) {
    res.setHeader("Content-Type", "application/json");
    return res.status(200).json({
      ok: false,
      mode: "vercel-serverless",
      error: error?.message || "FUNCTION_INVOCATION_FAILED",
      status: "ERROR",
      source: "none",
      timestamp: Date.now(),
    });
  }
}