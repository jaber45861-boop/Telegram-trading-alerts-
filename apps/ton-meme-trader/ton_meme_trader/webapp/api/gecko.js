import { GECKO_BASE } from "../lib/api.js";

export default async function handler(req, res) {
  try {
    const { path, aggregate, limit, currency, token, before_timestamp } = req.query;

    // sécurité: only allow /networks/ton/ paths
    if (!path || !path.startsWith("/networks/ton/")) {
      return res.status(400).json({ error: "Invalid path" });
    }

    // construire l'URL cible
    const base = new URL(path, GECKO_BASE);
    const params = new URLSearchParams();

    if (aggregate !== undefined) params.set("aggregate", String(aggregate));
    if (limit !== undefined) params.set("limit", String(Math.min(Number(limit) || 300, 1000)));
    if (currency !== undefined) params.set("currency", String(currency));
    if (token !== undefined) params.set("token", String(token));
    if (before_timestamp !== undefined)
      params.set("before_timestamp", String(before_timestamp));

    base.search = params.toString();

    const targetUrl = base.toString();

    const response = await fetch(targetUrl, {
      headers: {
        accept:
          "application/json;version=20230302",
        ...(req.headers["x-vercel-ip"] ? {} : {}),
      },
    });

    // إعادة الاستجابة مع رؤوس كاش
    const body = await response.clone().text();
    res.setHeader("Cache-Control", "s-maxage=15, stale-while-revalidate=30");
    res.setHeader("Content-Type", "application/json");
    res.status(response.status).send(body);
  } catch (error) {
    console.error("GeckoProxy error:", error);
    res.status(500).json({ error: "Internal Proxy Error" });
  }
}