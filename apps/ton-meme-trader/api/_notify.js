const RING_TIMEOUT_MS = 2500;
const TELEGRAM_TIMEOUT_MS = 2500;
const DEDUP_TTL_MS = 5 * 60 * 1000;

const cache = globalThis.__notifyDedup || (globalThis.__notifyDedup = new Map());

function safeText(value) {
  return String(value ?? "").replace(/[<>&]/g, (c) => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;" }[c]));
}

function normalizeEvent(input) {
  const event = input && typeof input === "object" ? input : {};
  const type = String(event.type || event.event || "").toUpperCase();
  if (!["BUY", "SELL", "SIGN_REQUEST"].includes(type)) return null;
  const network = String(event.network || "TON").trim() || "TON";
  const address = String(event.address || event.token || "").trim();
  if (type !== "SIGN_REQUEST" && !address) return null;
  const identity = type === "SIGN_REQUEST"
    ? `${network}:${address || "wallet"}:SIGN_REQUEST:${event.requestId == null || event.requestId === "" ? Date.now() : String(event.requestId)}`
    : `${network}:${address}:${type}`;
  return {
    type,
    network,
    address,
    symbol: String(event.symbol || "").trim() || "—",
    price: event.price === null || event.price === undefined || !Number.isFinite(Number(event.price)) ? null : Number(event.price),
    status: String(event.status || (type === "SIGN_REQUEST" ? "Awaiting wallet confirmation" : "Actionable signal")).trim(),
    link: String(event.link || "").trim(),
    requestId: event.requestId == null ? "" : String(event.requestId).trim(),
    identity,
  };
}

function dedupKey(event) {
  return event.identity;
}

async function dispatchNotification(event) {
  const normalized = normalizeEvent(event);
  if (!normalized) return { ok: false, error: "invalid_event" };

  const key = dedupKey(normalized);
  const now = Date.now();
  const existing = cache.get(key);
  if (existing && now - existing.ts < DEDUP_TTL_MS) {
    return { ok: true, deduplicated: true, key };
  }
  cache.set(key, { ts: now });

  const ringUrl = process.env.RING_ALERT_WEBHOOK || process.env.VITE_RING_ALERT_WEBHOOK;
  const ringSecret = process.env.RING_ALERT_SECRET || process.env.VITE_RING_ALERT_SECRET;
  const telegramToken = process.env.TELEGRAM_BOT_TOKEN;
  const telegramChatId = process.env.TELEGRAM_CHAT_ID;

  const message = [
    `${normalized.type} ${normalized.type === "SIGN_REQUEST" ? "REQUEST" : "SIGNAL"}`.replace(" REQUEST REQUEST", " REQUEST"),
    `Token: ${normalized.symbol}`,
    normalized.price !== null ? `Price: ${normalized.price}` : null,
    `Network: ${normalized.network}`,
    `Status: ${normalized.status}`,
    normalized.link ? `Open: ${normalized.link}` : null,
  ].filter(Boolean).join("\n");

  const tasks = [];

  if (ringUrl) {
    tasks.push((async () => {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), RING_TIMEOUT_MS);
      try {
        const res = await fetch(ringUrl, {
          method: "POST",
          headers: {
            "content-type": "application/json",
            ...(ringSecret ? { "x-ring-alert-secret": ringSecret } : {}),
          },
          body: JSON.stringify({ source: "ton-meme-trader", sentAt: new Date().toISOString(), type: normalized.type, message, url: normalized.link || "", ...normalized }),
          signal: controller.signal,
        });
        return { channel: "ring", ok: res.ok, status: res.status };
      } catch (error) {
        return { channel: "ring", ok: false, error: error?.message || "failed" };
      } finally {
        clearTimeout(timer);
      }
    })());
  }

  if (telegramToken && telegramChatId) {
    tasks.push((async () => {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), TELEGRAM_TIMEOUT_MS);
      try {
        const res = await fetch(`https://api.telegram.org/bot${telegramToken}/sendMessage`, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({
            chat_id: telegramChatId,
            text: safeText(message),
            disable_web_page_preview: true,
          }),
          signal: controller.signal,
        });
        const data = await res.json().catch(() => ({}));
        return { channel: "telegram", ok: res.ok && data?.ok !== false, status: res.status };
      } catch (error) {
        return { channel: "telegram", ok: false, error: error?.message || "failed" };
      } finally {
        clearTimeout(timer);
      }
    })());
  }

  const results = await Promise.all(tasks);
  return { ok: true, key, results };
}
module.exports = { normalizeEvent, dispatchNotification };
