/* واجهة مستخدم مشتركة: تنبيهات، حالات تحميل، وحالات خطأ/فراغ. */

const TOAST_KINDS = {
  info: { icon: "•", className: "toast-info" },
  success: { icon: "✓", className: "toast-success" },
  error: { icon: "!", className: "toast-error" },
};

export function toast(message, kind = "info", timeout = 4500) {
  const root = document.querySelector("#toasts");
  if (!root) return;
  const meta = TOAST_KINDS[kind] || TOAST_KINDS.info;
  const item = document.createElement("div");
  item.className = `toast ${meta.className}`;
  item.setAttribute("role", kind === "error" ? "alert" : "status");

  const icon = document.createElement("span");
  icon.className = "toast-icon";
  icon.textContent = meta.icon;

  const text = document.createElement("span");
  text.className = "toast-text";
  text.textContent = String(message);

  const close = document.createElement("button");
  close.className = "toast-close";
  close.type = "button";
  close.setAttribute("aria-label", "إغلاق التنبيه");
  close.textContent = "×";

  const remove = () => {
    item.classList.add("toast-out");
    setTimeout(() => item.remove(), 180);
  };
  close.addEventListener("click", remove);
  item.append(icon, text, close);
  root.append(item);

  if (timeout > 0) setTimeout(remove, timeout);
  return item;
}

export function setBusy(button, busy, busyLabel) {
  if (!button) return;
  if (busy) {
    button.dataset.label = button.textContent;
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    if (busyLabel) button.textContent = busyLabel;
  } else {
    button.disabled = false;
    button.removeAttribute("aria-busy");
    if (button.dataset.label) {
      button.textContent = button.dataset.label;
      delete button.dataset.label;
    }
  }
}

export function spinner(label = "جارٍ التحميل…") {
  return `<div class="state state-loading" role="status"><span class="spinner" aria-hidden="true"></span><span>${label}</span></div>`;
}

export function emptyState({ icon = "◇", title, hint = "", action = "" }) {
  return `<div class="state state-empty">
    <div class="state-icon" aria-hidden="true">${icon}</div>
    <p class="state-title">${title}</p>
    ${hint ? `<p class="state-hint">${hint}</p>` : ""}
    ${action}
  </div>`;
}

export function errorState(message, { retryId = "" } = {}) {
  return `<div class="state state-error" role="alert">
    <div class="state-icon" aria-hidden="true">!</div>
    <p class="state-title">تعذر إكمال العملية</p>
    <p class="state-hint">${message}</p>
    ${retryId ? `<button class="btn btn-ghost" id="${retryId}" type="button">إعادة المحاولة</button>` : ""}
  </div>`;
}

export function skeletonTable(rows = 6, cells = 5) {
  const row = `<tr>${Array.from({ length: cells }, () => `<td><span class="skeleton"></span></td>`).join("")}</tr>`;
  return `<div class="table-wrap"><table class="data-table"><tbody>${row.repeat(rows)}</tbody></table></div>`;
}

export async function copyText(text, successMessage = "تم النسخ.") {
  try {
    await navigator.clipboard.writeText(text);
    toast(successMessage, "success", 2500);
  } catch {
    toast("تعذر النسخ من المتصفح. انسخ العنوان يدوياً.", "error");
  }
}
