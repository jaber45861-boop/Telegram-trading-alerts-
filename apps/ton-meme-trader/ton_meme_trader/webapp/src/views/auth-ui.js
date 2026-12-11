/*
 * عناصر مشتركة بين صفحتَي الدخول والتسجيل: زر Google Identity Services،
 * التوجيه بعد النجاح، وقراءة رسائل الخطأ.
 */

import { googleClientId } from "../lib/auth-api.js";

const GSI_SRC = "https://accounts.google.com/gsi/client";
export const DEFAULT_NEXT = "/zero";

function loadGsi() {
  if (globalThis.google?.accounts?.id) return Promise.resolve(true);
  return new Promise((resolve) => {
    const existing = document.querySelector("script[data-gsi]");
    if (existing) {
      existing.addEventListener("load", () => resolve(true), { once: true });
      existing.addEventListener("error", () => resolve(false), { once: true });
      return;
    }
    const script = document.createElement("script");
    script.src = GSI_SRC;
    script.async = true;
    script.defer = true;
    script.dataset.gsi = "1";
    script.addEventListener("load", () => resolve(true), { once: true });
    script.addEventListener("error", () => resolve(false), { once: true });
    document.head.appendChild(script);
  });
}

/* يعرض زر Google إن كان VITE_GOOGLE_CLIENT_ID مضبوطاً، ويخفي القسم إن لم يكن. */
export async function mountGoogleButton(container, onCredential) {
  if (!container) return () => {};
  const clientId = googleClientId();
  if (!clientId) {
    container.hidden = true;
    return () => {};
  }
  const loaded = await loadGsi();
  if (!loaded || !globalThis.google?.accounts?.id) {
    container.innerHTML = `<p class="auth-hint">تعذر تحميل زر Google. أعد تحميل الصفحة أو استخدم البريد وكلمة المرور.</p>`;
    return () => {};
  }
  globalThis.google.accounts.id.initialize({
    client_id: clientId,
    auto_select: false,
    cancel_on_tap_outside: true,
    callback: (response) => {
      const credential = String(response?.credential || "");
      if (credential) onCredential(credential);
    },
  });
  container.replaceChildren();
  globalThis.google.accounts.id.renderButton(container, {
    type: "standard",
    theme: "outline",
    size: "large",
    shape: "pill",
    text: "continue_with",
    locale: "ar",
    width: 320,
  });
  return () => {
    try {
      globalThis.google?.accounts?.id?.disableAutoSelect?.();
    } catch {
      /* لا شيء: الزر قد لا يكون مهيّأً بعد */
    }
  };
}

/*
 * يمنع Open Redirect: مسار داخلي فقط يبدأ بـ/، وبلا // أو backslash أو محارف
 * تحكّم. أي قيمة أخرى تُرفض ويعود التوجيه إلى الوجهة الافتراضية.
 */
export function safeNext(value) {
  const text = String(value ?? "").trim();
  if (!text.startsWith("/") || text.startsWith("//")) return "";
  if (text.includes("\\") || /[\u0000-\u001f\u007f]/.test(text)) return "";
  return text;
}

export function parseNext(hash = "") {
  const raw = String(hash || "").replace(/^#/, "");
  const [, queryPart = ""] = raw.split("?");
  return safeNext(new URLSearchParams(queryPart).get("next") || "") || DEFAULT_NEXT;
}

export function nextTarget(hash = globalThis.location?.hash || "") {
  return parseNext(hash);
}

/* رابط داخلي يحافظ على الوجهة الحالية (مثل رابط إنشاء الحساب من صفحة الدخول). */
export function nextHref(route, hash = globalThis.location?.hash || "") {
  return `#/${route}?next=${encodeURIComponent(parseNext(hash))}`;
}

export function goAfterAuth() {
  window.location.hash = `#${nextTarget()}`;
}

export function errorMessage(error) {
  const code = String(error?.code || "");
  if (code === "email_taken") return "هذا البريد مسجّل مسبقاً. جرّب تسجيل الدخول.";
  if (code === "invalid_credentials") return "البريد الإلكتروني أو كلمة المرور غير صحيحة.";
  if (code === "account_link_required") {
    return "يوجد حساب بهذا البريد. سجّل الدخول بكلمة المرور ثم اربط Google من صفحة الحساب.";
  }
  if (code === "rate_limited") return "محاولات كثيرة. انتظر قليلاً ثم أعد المحاولة.";
  if (code === "csrf_failed") return "انتهت صلاحية الحماية الأمنية للصفحة. أعد التحميل.";
  if (code === "not_configured") {
    return "خدمة TON ZERO غير مضبوطة على هذه الواجهة (VITE_TON_ZERO_API).";
  }
  return String(error?.message || "تعذر إتمام الطلب. أعد المحاولة.");
}
