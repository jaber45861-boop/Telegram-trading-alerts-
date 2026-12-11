/* صفحة إنشاء حساب مستقل: بريد/كلمة مرور أو Google، مع مؤشر قوة كلمة المرور. */

import "./auth.css";
import {
  AuthClient,
  isEmail,
  passwordIssues,
  passwordStrength,
} from "../lib/auth-api.js";
import { errorMessage, goAfterAuth, mountGoogleButton, nextHref } from "./auth-ui.js";

const TEMPLATE = `
  <section class="auth-page">
    <div class="auth-card panel">
      <header class="auth-head">
        <span class="eyebrow">TON ZERO · حساب مستقل</span>
        <h1>إنشاء حساب</h1>
        <p class="lede">حساب واحد يربط إشارات الوكيل وقائمة متابعتك ومحفظتك الورقية.</p>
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
              autocomplete="new-password" required aria-describedby="auth-password-error auth-strength" />
            <button class="btn-icon auth-reveal" type="button" data-reveal
              aria-label="إظهار كلمة المرور" aria-pressed="false">👁</button>
          </div>
          <div class="auth-strength" id="auth-strength" data-score="0" aria-live="polite">
            <span class="auth-strength-bar"><i></i></span>
            <span class="auth-strength-label">10 أحرف على الأقل، مع حرف ورقم.</span>
          </div>
          <em class="auth-field-error" id="auth-password-error" data-error="password"></em>
        </div>

        <div class="auth-field">
          <label for="auth-confirm">تأكيد كلمة المرور</label>
          <input id="auth-confirm" name="confirm" type="password" dir="ltr"
            autocomplete="new-password" required aria-describedby="auth-confirm-error" />
          <em class="auth-field-error" id="auth-confirm-error" data-error="confirm"></em>
        </div>

        <p class="auth-form-error" id="auth-form-error" role="alert" hidden></p>

        <button class="btn btn-primary auth-submit" type="submit" id="auth-submit">
          إنشاء الحساب
        </button>
      </form>

      <div class="auth-divider"><span>أو</span></div>
      <div class="auth-google" id="auth-google"></div>

      <p class="auth-alt">
        لديك حساب بالفعل؟ <a id="auth-login-link" href="#/login?next=%2Fzero">سجّل الدخول</a>
      </p>
      <p class="auth-legal muted small">
        بإنشاء الحساب تقرّ بأن التداول هنا ورقي بالكامل ولا يُنفّذ أي معاملة حقيقية.
        لا نطلب عبارة الاسترداد أو المفتاح الخاص.
      </p>
    </div>
  </section>
`;

const INPUTS = {
  email: "#auth-email",
  password: "#auth-password",
  confirm: "#auth-confirm",
};

export function render(root) {
  root.innerHTML = TEMPLATE;

  const client = new AuthClient();
  const form = root.querySelector("#auth-form");
  const submit = root.querySelector("#auth-submit");
  const formError = root.querySelector("#auth-form-error");
  const googleHost = root.querySelector("#auth-google");
  const reveal = root.querySelector("[data-reveal]");
  const loginLink = root.querySelector("#auth-login-link");
  /* الحفاظ على الوجهة الأصلية (?next=) عند الانتقال إلى صفحة الدخول. */
  if (loginLink) loginLink.setAttribute("href", nextHref("login"));
  const strength = root.querySelector("#auth-strength");
  const strengthLabel = strength?.querySelector(".auth-strength-label");
  const emailInput = root.querySelector(INPUTS.email);
  const passwordInput = root.querySelector(INPUTS.password);
  const confirmInput = root.querySelector(INPUTS.confirm);
  let busy = false;
  let disposeGoogle = () => {};
  let disposed = false;

  function fieldError(name, message) {
    const node = root.querySelector(`[data-error="${name}"]`);
    if (node) node.textContent = message || "";
    const input = root.querySelector(INPUTS[name] || "");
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
    submit.textContent = value ? "جارٍ إنشاء الحساب…" : "إنشاء الحساب";
    if (value) submit.setAttribute("aria-busy", "true");
    else submit.removeAttribute("aria-busy");
  }

  function paintStrength() {
    if (!strength || !strengthLabel) return;
    const value = String(passwordInput?.value || "");
    const { score, label } = passwordStrength(value);
    strength.dataset.score = String(score);
    strengthLabel.textContent = value
      ? `قوة كلمة المرور: ${label}`
      : "10 أحرف على الأقل، مع حرف ورقم.";
  }

  function validate() {
    const email = String(emailInput?.value || "").trim();
    const password = String(passwordInput?.value || "");
    const confirm = String(confirmInput?.value || "");
    let ok = true;

    if (!isEmail(email)) {
      fieldError("email", "أدخل بريداً إلكترونياً صحيحاً.");
      ok = false;
    }
    const issues = passwordIssues(password);
    if (issues.length) {
      fieldError("password", issues[0]);
      ok = false;
    }
    if (confirm !== password || !confirm) {
      fieldError("confirm", "كلمتا المرور غير متطابقتين.");
      ok = false;
    }
    return ok;
  }

  async function submitCredentials(event) {
    event.preventDefault();
    if (busy || disposed) return;
    showError("");
    for (const name of Object.keys(INPUTS)) fieldError(name, "");
    if (!client.configured) {
      showError(errorMessage({ code: "not_configured" }));
      return;
    }
    if (!validate()) return;

    setBusy(true);
    try {
      await client.register({
        email: String(emailInput.value).trim(),
        password: String(passwordInput.value),
      });
      if (!disposed) goAfterAuth();
    } catch (error) {
      if (disposed) return;
      if (error?.code === "email_taken") fieldError("email", "هذا البريد مسجّل مسبقاً.");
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

  function onInput(event) {
    if (event?.target === passwordInput || !event?.target) paintStrength();
    showError("");
    if (!event?.target || event.target === emailInput) fieldError("email", "");
    if (!event?.target || event.target === passwordInput) fieldError("password", "");
    if (!event?.target || event.target === confirmInput) fieldError("confirm", "");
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
