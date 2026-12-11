const DEFAULT_TIMEOUT_MS = 2500;

function envValue(name) {
  try {
    if (typeof import.meta !== "undefined" && import.meta.env) {
      const value = import.meta.env[name];
      if (value) return String(value).trim();
    }
  } catch {}
  try {
    if (typeof process !== "undefined" && process.env) {
      const value = process.env[name];
      if (value) return String(value).trim();
    }
  } catch {}
  return "";
}

export async function notifyRingAlert(payload = {}) {
  const webhookUrl = envValue("VITE_RING_ALERT_WEBHOOK") || envValue("RING_ALERT_WEBHOOK");
  if (!webhookUrl) return { ok: false, skipped: true };

  const secret = envValue("VITE_RING_ALERT_SECRET") || envValue("RING_ALERT_SECRET");
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), DEFAULT_TIMEOUT_MS);

  try {
    const response = await fetch(webhookUrl, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        ...(secret ? { "x-ring-alert-secret": secret } : {}),
      },
      body: JSON.stringify({
        source: "ton-meme-trader",
        sentAt: new Date().toISOString(),
        ...payload,
      }),
      signal: controller.signal,
    });
    return { ok: response.ok, status: response.status };
  } catch (error) {
    return { ok: false, error: error?.message || "notify failed" };
  } finally {
    clearTimeout(timer);
  }
}