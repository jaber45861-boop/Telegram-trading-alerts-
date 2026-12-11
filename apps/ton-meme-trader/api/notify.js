const { dispatchNotification } = require("./_notify.js");

module.exports = async function handler(req, res) {
  res.setHeader("Content-Type", "application/json");
  try {
    if (req.method !== "POST") {
      return res.status(405).json({ ok: false, error: "method_not_allowed" });
    }
    const body = typeof req.body === "string" ? JSON.parse(req.body || "{}") : (req.body || {});
    const result = await dispatchNotification(body);
    return res.status(200).json(result);
  } catch (error) {
    return res.status(200).json({ ok: false, error: error?.message || "notify_failed" });
  }
}