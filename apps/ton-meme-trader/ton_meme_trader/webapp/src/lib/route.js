export function normalizeRouteHash(hash) {
  const raw = String(hash || "").replace(/^#/, "");
  if (!raw || raw === "/") return "/";
  if (raw.startsWith("tgWebApp")) return "/";
  if (/tgWebApp(Data|Platform|Version|StartParam)/.test(raw)) return "/";
  const pathPart = raw.split("?")[0];
  const segments = pathPart.split("/").filter(Boolean);
  const route = segments[0] || "";
  const known = new Set(["", "explore", "presales", "token", "trade", "bot", "watchlist", "zero", "account", "login", "register"]);
  if (!known.has(route)) return "/";
  return raw;
}