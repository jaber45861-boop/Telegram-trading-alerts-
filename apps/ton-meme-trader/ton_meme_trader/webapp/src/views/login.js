/* صفحة تسجيل الدخول المستقلة: بريد/كلمة مرور أو Google. */

import "./auth.css";
import { AuthClient, isEmail } from "../lib/auth-api.js";
import { errorMessage, goAfterAuth, mountGoogleButton, nextHref } from "./auth-ui.js";

const TEMPLATE = `
  <section class="auth-page">
    <div class="auth-card panel">
      <header class="auth-head">
        <span class="eyebrow">TON ZERO · حساب مستقل</span>
        <h1>تسجيل الدخول</h1>
        <p class="lede">ادخل إلى لوحة الوكيل الورقية بحسابك على market-tasks.com — بلا Telegram.</p>
      </header>

      <form id="auth-form" class="auth-form" novalidate autocomplete="on">
        <div class="auth-field">
          <label for="auth-email">البريد الإلكتروني</label>
          <input id="auth-email" name="email" type="email" dir="ltr" inputmode="email"
            autocomplete="email" spellcheck="false" required aria-describedby="auth-email-error" />
          <em class="auth-field-error" id="auth-email-error" data-error="email"></em>
        </div>

        <div class="auth-field">
          <label for="auth-password">كلمة المرور</label>
          <div class="auth-password">
            <input id="auth-password" name="password" type="password" dir="ltr"
              autocomplete="current-password" required aria-describedby="auth-password-error" />
            <button class="btn-icon auth-reveal" type="button" data-reveal
              aria-label="إظهار كلمة المرور" aria-pressed="false">👁</button>
          </div>
          <em class="auth-field-error" id="auth-password-error" data-error="password"></em>
        </div>

        <p class="auth-form-error" id="auth-form-error" role="alert" hidden></p>

        <button class="btn btn-primary auth-submit" type="submit" id="auth-submit">
          تسجيل الدخول
        </button>
      </form>

      <div class="auth-divider"><span>أو</span></div>
      <div class="auth-google" id="auth-google"></div>

      <p class="auth-alt">
        ليس لديك حساب؟ <a id="auth-register-link" href="#/register?next=%2Fzero">أنشئ حساباً جديداً</a>
      </p>
      <p class="auth-legal muted small">
        الجلسة محفوظة في كوكي HttpOnly آمن. لا نطلب أي عبارة سرية أو مفتاح محفظة، والتداول ورقي فقط.
      </p>
    </div>
  </section>
`;

export function render(root) {
  root.innerHTML = TEMPLATE;

  const client = new AuthClient();
  const form = root.querySelector("#auth-form");
  const emailInput = root.querySelector("#auth-email");
  const passwordInput = root.querySelector("#auth-password");
  const submit = root.querySelector("#auth-submit");
  const formError = root.querySelector("#auth-form-error");
  const googleHost = root.querySelector("#auth-google");
  const reveal = root.querySelector("[data-reveal]");
  const registerLink = root.querySelector("#auth-register-link");
  /* الحفاظ على الوجهة الأصلية (?next=) بدل تثبيت /zero. */
  if (registerLink) registerLink.setAttribute("href", nextHref("register"));
  let busy = false;
  let disposeGoogle = () => {};
  let disposed = false;

  function fieldError(name, message) {
    const node = root.querySelector(`[data-error="${name}"]`);
    if (node) node.textContent = message || "";
    const input = name === "email" ? emailInput : passwordInput;
    if (input) {
      if (message) input.setAttribute("aria-invalid", "true");
      else input.removeAttribute("aria-invalid");
    }
  }

  function showError(message) {
    if (!formError) return;
    formError.textContent = message || "";
    formError.hidden = !message;
  }

  function setBusy(value) {
    busy = value;
    if (!submit) return;
    submit.disabled = value;
    submit.textContent = value ? "جارٍ الدخول…" : "تسجيل الدخول";
    if (value) submit.setAttribute("aria-busy", "true");
    else submit.removeAttribute("aria-busy");
  }

  function validate() {
    const email = String(emailInput?.value || "").trim();
    const password = String(passwordInput?.value || "");
    let ok = true;
    if (!isEmail(email)) {
      fieldError("email", "أدخل بريداً إلكترونياً صحيحاً.");
      ok = false;
    }
    if (!password) {
      fieldError("password", "أدخل كلمة المرور.");
      ok = false;
    }
    return ok;
  }

  async function submitCredentials(event) {
    event.preventDefault();
    if (busy || disposed) return;
    showError("");
    fieldError("email", "");
    fieldError("password", "");
    if (!client.configured) {
      showError(errorMessage({ code: "not_configured" }));
      return;
    }
    if (!validate()) return;

    setBusy(true);
    try {
      await client.login({
        email: String(emailInput.value).trim(),
        password: String(passwordInput.value),
      });
      if (!disposed) goAfterAuth();
    } catch (error) {
      if (disposed) return;
      if (error?.code === "invalid_credentials") {
        fieldError("password", "البريد أو كلمة المرور غير صحيحة.");
      }
      showError(errorMessage(error));
    } finally {
      if (!disposed) setBusy(false);
    }
  }

  async function continueWithGoogle(credential) {
    if (busy || disposed) return;
    showError("");
    setBusy(true);
    try {
      await client.google({ credential });
      if (!disposed) goAfterAuth();
    } catch (error) {
      if (!disposed) showError(errorMessage(error));
    } finally {
      if (!disposed) setBusy(false);
    }
  }

  function onClick(event) {
    if (event.target.closest("[data-reveal]")) {
      const hidden = passwordInput.type === "password";
      passwordInput.type = hidden ? "text" : "password";
      reveal.setAttribute("aria-pressed", String(hidden));
      reveal.setAttribute("aria-label", hidden ? "إخفاء كلمة المرور" : "إظهار كلمة المرور");
    }
  }

  function onInput() {
    showError("");
    fieldError("email", "");
    fieldError("password", "");
  }

  form.addEventListener("submit", submitCredentials);
  root.addEventListener("click", onClick);
  root.addEventListener("input", onInput);

  mountGoogleButton(googleHost, continueWithGoogle).then((dispose) => {
    if (disposed) {
      dispose?.();
      return;
    }
    disposeGoogle = dispose || (() => {});
  });

  /* جلسة نشطة؟ لا داعي لعرض النموذج: انتقل إلى الوجهة المطلوبة. */
  client
    .me()
    .then(() => {
      if (!disposed) goAfterAuth();
    })
    .catch(() => {
      /* 401 متوقّع لمن لا يملك جلسة. */
    });

  return () => {
    disposed = true;
    form.removeEventListener("submit", submitCredentials);
    root.removeEventListener("click", onClick);
    root.removeEventListener("input", onInput);
    try {
      disposeGoogle();
    } catch {
      /* تجاهل: تحرير الزر ليس حرجاً */
    }
  };
}
