export async function notifyUnified(payload = {}) {
  try {
    const res = await fetch("/api/notify", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) return { ok: false, status: res.status };
    return await res.json().catch(() => ({ ok: false, error: "invalid_json" }));
  } catch (error) {
    return { ok: false, error: error?.message || "notify_failed" };
  }
}