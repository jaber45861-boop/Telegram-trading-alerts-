/* أدوات تنسيق مشتركة: أرقام، نسب، عناوين، ووحدات Jetton. */

const HTML_ESCAPES = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

export function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => HTML_ESCAPES[c]);
}

const toNumber = (value) => {
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
};

/* عملات TON Meme تُسعّر بكسور صغيرة جداً، لذا نحتاج حتى 8 منازل عشرية. */
export const PRICE_DECIMALS = 8;

function trimZeros(text) {
  if (!text.includes(".")) return text;
  return text.replace(/0+$/, "").replace(/\.$/, "");
}

/**
 * ينسّق سعراً/قيمة مؤشر بدقة تصل إلى 8 منازل عشرية بدون ترميز علمي.
 * القيم الأصغر من أصغر وحدة قابلة للعرض تُعرض كـ "<0.00000001".
 */
export function fmtPrice(value, { maxDecimals = PRICE_DECIMALS } = {}) {
  const n = toNumber(value);
  if (n === null) return "—";
  if (n === 0) return "0";
  const abs = Math.abs(n);
  const digits = abs >= 1 ? Math.min(4, maxDecimals) : maxDecimals;
  const text = trimZeros(abs.toFixed(digits));
  if (text === "0") return `<${(10 ** -digits).toFixed(digits)}`;
  if (!text.includes(".")) return `${text}.00`;
  return text.split(".")[1].length >= 2 ? text : `${text}0`;
}

export function fmtUsd(value, { compact = false } = {}) {
  const n = toNumber(value);
  if (n === null) return "—";
  if (compact) return `$${compactNumber(n)}`;
  if (n === 0) return "$0";
  const sign = n < 0 ? "-" : "";
  const abs = Math.abs(n);
  if (abs >= 1) {
    return `${sign}$${abs.toLocaleString("en-US", { maximumFractionDigits: 4 })}`;
  }
  const text = fmtPrice(abs);
  return text.startsWith("<") ? `${sign}<$${text.slice(1)}` : `${sign}$${text}`;
}

export function compactNumber(value) {
  const n = toNumber(value);
  if (n === null) return "—";
  const abs = Math.abs(n);
  if (abs >= 1e12) return `${(n / 1e12).toFixed(2)}T`;
  if (abs >= 1e9) return `${(n / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${(n / 1e6).toFixed(2)}M`;
  if (abs >= 1e3) return `${(n / 1e3).toFixed(2)}K`;
  return n.toFixed(abs >= 1 ? 2 : 4);
}

export function fmtPct(value, { signed = true } = {}) {
  const n = toNumber(value);
  if (n === null) return "—";
  const sign = signed && n > 0 ? "+" : "";
  return `${sign}${n.toFixed(2)}%`;
}

export function pctClass(value) {
  const n = toNumber(value);
  if (n === null || n === 0) return "flat";
  return n > 0 ? "up" : "down";
}

export function fmtAmount(value, decimals, { max = 6 } = {}) {
  const n = toNumber(value);
  if (n === null) return "—";
  const formatted = n.toLocaleString("en-US", { maximumFractionDigits: max });
  return decimals > 0 ? formatted : String(Math.round(n));
}

export function normalizeSymbol(symbol) {
  const value = String(symbol || "").trim().toUpperCase();
  return value === "TON" ? "GRAM" : value;
}

export function shortAddress(address, head = 4, tail = 4) {
  if (!address) return "—";
  const value = String(address);
  if (value.length <= head + tail + 1) return value;
  return `${value.slice(0, head)}…${value.slice(-tail)}`;
}

export function shortNumber(value, digits = 2) {
  const n = toNumber(value);
  return n === null ? "—" : n.toFixed(digits);
}

export function dateLabel(timestamp) {
  const n = toNumber(timestamp);
  if (n === null) return "—";
  return new Date(n).toLocaleDateString("ar", { day: "2-digit", month: "short", year: "numeric" });
}

/* عناوين TON: 48 حرفاً تبدأ بـ EQ/UQ (base64url) */
export const ADDRESS_PATTERN = /^(?:EQ|UQ)[A-Za-z0-9_-]{46}$/;

export function isTonAddress(value) {
  return ADDRESS_PATTERN.test(String(value || "").trim());
}

/**
 * يحوّل مبلغاً بشرياً ("1.5") إلى وحدات صغرى (bigint) بدقة تامة.
 * يرفض الصيغ غير الصحيحة أو الفواصل العشرية الزائدة بدل تدويرها.
 */
export function parseUnits(value, decimals) {
  const text = String(value ?? "").trim();
  if (!/^\d+(\.\d+)?$/.test(text)) {
    throw new Error("أدخل رقماً صحيحاً موجباً بدون رموز أو فواصل.");
  }
  const [whole, fraction = ""] = text.split(".");
  if (fraction.length > decimals) {
    throw new Error(`هذه العملة تقبل ${decimals} منازل عشرية كحد أقصى.`);
  }
  const digits = `${whole}${fraction.padEnd(decimals, "0")}`.replace(/^0+(?=\d)/, "");
  const units = BigInt(digits || "0");
  if (units <= 0n) throw new Error("يجب أن يكون المبلغ أكبر من صفر.");
  return units;
}

export function formatUnits(raw, decimals, { max = 6 } = {}) {
  try {
    const value = BigInt(raw);
    const base = 10n ** BigInt(decimals);
    const whole = value / base;
    const fraction = value % base;
    if (fraction === 0n) return whole.toLocaleString("en-US");
    const fractionText = fraction.toString().padStart(decimals, "0").slice(0, max).replace(/0+$/, "");
    return `${whole.toLocaleString("en-US")}${fractionText ? `.${fractionText}` : ""}`;
  } catch {
    return "—";
  }
}

export function timeAgo(seconds) {
  const n = toNumber(seconds);
  if (n === null) return "—";
  const diff = Math.max(0, Math.round(Date.now() / 1000 - n));
  if (diff < 60) return "الآن";
  if (diff < 3600) return `${Math.round(diff / 60)} د`;
  if (diff < 86400) return `${Math.round(diff / 3600)} س`;
  return `${Math.round(diff / 86400)} ي`;
}
