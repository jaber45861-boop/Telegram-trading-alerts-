/*
 * الشراء السريع: تفضيلات محفوظة، تنفيذ ورقى فوري بسعر السوق مع فحص انزلاق،
 * وبيع سريع بنسب. لا يرسل هذا الملف أي معاملة ولا يوقّع شيئًا؛ وضع الوكيل
 * يجهّز عرض STON.fi فقط، والتنفيذ الحقيقي يبقى معطّلًا في lib/trade.js.
 */

import { store } from "./store.js";
import { escapeHtml, fmtUsd } from "./format.js";
import { toast } from "./ui.js";

export const QUICK_PRESETS = [0.5, 1, 5, 10];
export const SELL_PERCENTS = [25, 50, 100];
export const QUICK_SLIPPAGE_PRESETS = [0.01, 0.03, 0.05, 0.1];
export const EXECUTION_MODES = [
  { id: "instant", label: "محاكاة فورية", hint: "تعبئة ورقية فورية بسعر DEX الحالي" },
  { id: "agent", label: "تجهيز STON.fi", hint: "عرض سعر جاهز بدون إرسال" },
];
export const MIN_QUICK_TON = 0.05;
export const MAX_QUICK_TON = 10000;
export const MIN_QUICK_SLIPPAGE = 0.001;
export const MAX_QUICK_SLIPPAGE = 0.1;

const now = () => (typeof performance !== "undefined" && performance.now ? performance.now() : Date.now());

export function validateQuickAmount(value) {
  const amount = Number(value);
  if (!Number.isFinite(amount) || amount < MIN_QUICK_TON) {
    throw new Error(`أقل مبلغ للشراء السريع ${MIN_QUICK_TON} GRAM.`);
  }
  if (amount > MAX_QUICK_TON) {
    throw new Error(`أقصى مبلغ للشراء السريع ${MAX_QUICK_TON.toLocaleString("en-US")} GRAM.`);
  }
  return amount;
}

export function validateQuickSlippage(value) {
  const slippage = Number(value);
  if (!Number.isFinite(slippage) || slippage < MIN_QUICK_SLIPPAGE || slippage > MAX_QUICK_SLIPPAGE) {
    throw new Error("الانزلاق يجب أن يكون بين 0.1% و10%.");
  }
  return slippage;
}

export function priceDeviation(expectedPrice, executionPrice) {
  const expected = Number(expectedPrice);
  const execution = Number(executionPrice);
  if (!(expected > 0) || !(execution > 0)) return 0;
  return Math.abs(execution - expected) / expected;
}

/** حارس الانزلاق: يرفض التنفيذ إذا تحرك السعر أكثر من الحد المسموح. */
export function assertQuickSlippage({ expectedPrice, executionPrice, slippage }) {
  const limit = validateQuickSlippage(slippage);
  const deviation = priceDeviation(expectedPrice, executionPrice);
  if (deviation > limit + 1e-9) {
    throw new Error(
      `تغير السعر ${(deviation * 100).toFixed(2)}% يتجاوز حد الانزلاق ${(limit * 100).toFixed(2)}% — أُلغي الشراء.`,
    );
  }
  return deviation;
}

/** الكمية = مبلغ GRAM ÷ سعر العملة بالGRAM. */
export function computeQuickQuantity(amountTon, priceNative) {
  const amount = validateQuickAmount(amountTon);
  const price = Number(priceNative);
  if (!(price > 0)) throw new Error("لا يتوفر سعر GRAM حي لهذه العملة الآن.");
  return amount / price;
}

export function executeInstantBuy({
  token,
  amountTon,
  expectedPrice = null,
  executionPrice = null,
  slippage,
}) {
  const started = now();
  if (!token?.address) throw new Error("عنوان العملة غير صالح.");
  const amount = validateQuickAmount(amountTon);
  const deviation = assertQuickSlippage({
    expectedPrice: expectedPrice ?? token.priceNative,
    executionPrice: executionPrice ?? token.priceNative,
    slippage,
  });
  const quantity = computeQuickQuantity(amount, token.priceNative);
  const position = store.addQuickPosition({
    address: token.address,
    symbol: token.symbol || "—",
    name: token.name || token.symbol || "عملة",
    quantity,
    costTon: amount,
    priceNative: Number(token.priceNative),
    openedAt: Date.now(),
  });
  return {
    position,
    quantity,
    amountTon: amount,
    priceNative: Number(token.priceNative),
    priceUsd: Number(token.priceUsd) || 0,
    deviation,
    latencyMs: Math.max(0, Math.round((now() - started) * 10) / 10),
    mode: "instant",
  };
}

/** بيع نسبة من مركز ورقى؛ يعيد الكمية والمتحصل بالGRAM والحالة المتبقية. */
export function sellQuickPosition({ address, percent, priceNative }) {
  const pos = store.quickPosition(address);
  if (!pos) throw new Error("لا تملك مركزًا ورقياً في هذه العملة.");
  const share = Number(percent);
  if (![25, 50, 100].includes(share)) throw new Error("نسبة البيع يجب أن تكون 25 أو 50 أو 100%.");
  const price = Number(priceNative) > 0 ? Number(priceNative) : pos.priceNative;
  if (!(price > 0)) throw new Error("لا يتوفر سعر GRAM حي للبيع الآن.");
  const quantity = pos.quantity * (share / 100);
  const proceedsTon = quantity * price;
  const result = store.reduceQuickPosition(address, quantity);
  return {
    quantity,
    proceedsTon,
    remaining: result?.remaining ?? 0,
    closed: Boolean(result?.closed),
    percent: share,
  };
}

/* ------------------------------- الواجهة -------------------------------- */

function amountLabel(value) {
  const number = Number(value);
  return Number.isFinite(number) ? String(Number(number.toFixed(4))) : "1";
}

export function quickBarHtml() {
  const prefs = store.quickPrefs();
  return `<section class="quick-buy ${prefs.enabled ? "" : "is-off"}" data-quick-bar aria-label="شريط الشراء السريع">
    <div class="qb-main">
      <button type="button" class="qb-toggle ${prefs.enabled ? "is-on" : ""}" data-quick-toggle
        aria-pressed="${prefs.enabled}" title="تشغيل/إيقاف الشراء السريع">
        <span aria-hidden="true">⚡</span> شراء سريع
      </button>
      <label class="qb-amount">
        <span class="qb-diamond" aria-hidden="true">💎</span>
        <input type="number" inputmode="decimal" min="${MIN_QUICK_TON}" step="0.1"
          value="${amountLabel(prefs.amount)}" data-quick-amount aria-label="مبلغ الشراء السريع بالGRAM" />
        <span class="qb-unit">GRAM</span>
      </label>
      <div class="qb-chips" role="group" aria-label="مبالغ سريعة">
        ${QUICK_PRESETS.map((value) => `<button type="button" class="qb-chip ${value === prefs.amount ? "is-active" : ""}"
          data-quick-preset="${value}" aria-pressed="${value === prefs.amount}">${value}</button>`).join("")}
      </div>
      <span class="qb-spacer"></span>
      <button type="button" class="qb-gear" data-quick-gear aria-expanded="false"
        aria-controls="quick-settings" title="إعدادات التنفيذ والانزلاق">⚙️</button>
    </div>
    <div class="qb-settings" id="quick-settings" data-quick-settings hidden>
      <div class="qb-field">
        <span class="qb-label">الانزلاق</span>
        <div class="qb-chips" role="group" aria-label="الانزلاق المسموح">
          ${QUICK_SLIPPAGE_PRESETS.map((value) => `<button type="button" class="qb-chip ${Math.abs(value - prefs.slippage) < 1e-9 ? "is-active" : ""}"
            data-quick-slip="${value}" aria-pressed="${Math.abs(value - prefs.slippage) < 1e-9}">${Math.round(value * 100)}%</button>`).join("")}
        </div>
        <label class="qb-custom">مخصص
          <input type="number" min="0.1" max="10" step="0.1" value="${(prefs.slippage * 100).toFixed(1)}"
            data-quick-slip-custom aria-label="انزلاق مخصص بالنسبة المئوية" />%
        </label>
      </div>
      <div class="qb-field">
        <span class="qb-label">وضع التنفيذ</span>
        ${EXECUTION_MODES.map((mode) => `<label class="qb-mode" title="${escapeHtml(mode.hint)}">
          <input type="radio" name="qb-mode" value="${mode.id}" data-quick-mode
            ${prefs.mode === mode.id ? "checked" : ""} /> ${escapeHtml(mode.label)}
        </label>`).join("")}
      </div>
      <p class="qb-note">التنفيذ الحقيقي معطّل: المحاكاة ورقية، ووضع STON.fi يجهّز العرض فقط دون توقيع أو إرسال.</p>
    </div>
  </section>`;
}

export function quickButtonHtml(item) {
  const address = String(item?.address || "");
  if (!address) return "";
  const prefs = store.quickPrefs();
  const held = store.quickPosition(address);
  if (held) {
    return `<button type="button" class="qb-row-btn is-held" data-quick-sell="100"
      data-address="${escapeHtml(address)}" data-symbol="${escapeHtml(item.symbol || held.symbol || "")}"
      data-price-native="${Number(item.priceNative) || held.priceNative || 0}"
      data-price-usd="${Number(item.priceUsd) || 0}"
      title="بيع فوري 100% من مركزك الورقي">⚡ بيع 100%</button>`;
  }
  if (!(Number(item.priceNative) > 0)) {
    return `<button type="button" class="qb-row-btn" disabled title="لا يتوفر سعر GRAM حي لهذه العملة">⚡</button>`;
  }
  return `<button type="button" class="qb-row-btn" data-quick-buy
    data-address="${escapeHtml(address)}" data-symbol="${escapeHtml(item.symbol || "")}"
    data-name="${escapeHtml(item.name || "")}" data-price-usd="${Number(item.priceUsd) || 0}"
    data-price-native="${Number(item.priceNative)}"
    title="شراء سريع ${amountLabel(prefs.amount)} GRAM">⚡ ${amountLabel(prefs.amount)}</button>`;
}

export function quickStripHtml({ address, symbol, priceNative, priceUsd } = {}) {
  const held = store.quickPosition(address);
  return `<section class="quick-strip" data-quick-strip data-address="${escapeHtml(address || "")}"
    data-symbol="${escapeHtml(symbol || "")}" data-price-native="${Number(priceNative) || 0}"
    data-price-usd="${Number(priceUsd) || 0}" aria-label="شراء وبيع سريع">
    <span class="qs-title"><span aria-hidden="true">⚡</span> تداول سريع</span>
    <div class="qs-group" role="group" aria-label="شراء سريع">
      <span class="qs-label">شراء</span>
      ${[0.5, 1, 5].map((value) => `<button type="button" class="qb-chip qb-buy-chip" data-quick-strip-buy="${value}">${value} GRAM</button>`).join("")}
    </div>
    <div class="qs-group" role="group" aria-label="بيع سريع">
      <span class="qs-label">بيع</span>
      ${SELL_PERCENTS.map((value) => `<button type="button" class="qb-chip qb-sell-chip" data-quick-strip-sell="${value}"
        ${held ? "" : "disabled"}>${value}%</button>`).join("")}
    </div>
    <span class="qs-held">${held ? `المركز: ${held.quantity.toPrecision(6)} ${escapeHtml(held.symbol)}` : "لا مركز ورقي بعد"}</span>
  </section>`;
}

function addSellAction(toastEl, token, percent = 100) {
  if (!toastEl) return;
  const button = document.createElement("button");
  button.type = "button";
  button.className = "toast-action";
  button.textContent = "بيع فوري 100%";
  button.dataset.quickSell = String(percent);
  button.dataset.address = token.address;
  button.dataset.symbol = token.symbol || "";
  button.dataset.priceNative = String(Number(token.priceNative) || 0);
  toastEl.append(button);
}

async function prepareAgentOrder(token, amount, slippage) {
  const { quoteSwap } = await import("./trade.js");
  const quote = await quoteSwap({
    side: "buy",
    tokenAddress: token.address,
    amount: String(amount),
    slippage,
  });
  toast(
    `⚡ جهّز STON.fi: ${quote.receiveHuman} ${token.symbol || ""} مقابل ${amount} GRAM — الإرسال الحقيقي معطّل.`,
    "success",
    8000,
  );
}

function runQuickSell(token, percent) {
  try {
    const result = sellQuickPosition({
      address: token.address,
      percent,
      priceNative: token.priceNative,
    });
    toast(
      `⚡ تم بيع ${result.percent}% من ${token.symbol || "المركز"} مقابل ${result.proceedsTon.toFixed(4)} GRAM${result.closed ? " (أُغلق المركز)" : ""}.`,
      "success",
      7000,
    );
  } catch (error) {
    toast(error?.message || "تعذر البيع السريع.", "error", 5000);
  }
}

async function runQuickBuy(token, amountValue) {
  const prefs = store.quickPrefs();
  if (!prefs.enabled) {
    toast("شريط الشراء السريع موقوف. فعّله أولًا.", "info", 3000);
    return;
  }
  try {
    const amount = validateQuickAmount(amountValue ?? prefs.amount);
    if (prefs.mode === "agent") {
      await prepareAgentOrder(token, amount, prefs.slippage);
      return;
    }
    const result = executeInstantBuy({
      token,
      amountTon: amount,
      expectedPrice: Number(token.priceUsd) || null,
      executionPrice: Number(token.priceUsd) || null,
      slippage: prefs.slippage,
    });
    const toastEl = toast(
      `⚡ تم شراء ${result.quantity.toPrecision(6)} ${token.symbol || ""} بسعر ${fmtUsd(result.priceUsd)} خلال ${result.latencyMs} ms`,
      "success",
      8000,
    );
    addSellAction(toastEl, token, 100);
  } catch (error) {
    toast(error?.message || "تعذر الشراء السريع.", "error", 5000);
  }
}

/**
 * ربط شريط الشراء السريع وأزرار الصفوف/الشريط داخل جذر العرض.
 * context اختياري لصفحة العملة: { address, symbol, priceNative, priceUsd }.
 */
export function bindQuickBuy(root, { context = null, onExecuted = null } = {}) {
  if (!root) return () => {};
  const bar = root.querySelector("[data-quick-bar]");

  function syncBar() {
    if (!bar) return;
    const prefs = store.quickPrefs();
    bar.classList.toggle("is-off", !prefs.enabled);
    const toggle = bar.querySelector("[data-quick-toggle]");
    if (toggle) {
      toggle.classList.toggle("is-on", prefs.enabled);
      toggle.setAttribute("aria-pressed", String(prefs.enabled));
    }
    const amount = bar.querySelector("[data-quick-amount]");
    if (amount) amount.value = amountLabel(prefs.amount);
    for (const chip of bar.querySelectorAll("[data-quick-preset]")) {
      const active = Number(chip.dataset.quickPreset) === prefs.amount;
      chip.classList.toggle("is-active", active);
      chip.setAttribute("aria-pressed", String(active));
    }
    for (const chip of bar.querySelectorAll("[data-quick-slip]")) {
      const active = Math.abs(Number(chip.dataset.quickSlip) - prefs.slippage) < 1e-9;
      chip.classList.toggle("is-active", active);
      chip.setAttribute("aria-pressed", String(active));
    }
    const custom = bar.querySelector("[data-quick-slip-custom]");
    if (custom && document.activeElement !== custom) custom.value = (prefs.slippage * 100).toFixed(1);
    for (const radio of bar.querySelectorAll("[data-quick-mode]")) {
      radio.checked = radio.value === prefs.mode;
    }
  }

  const tokenFrom = (el) => ({
    address: el.dataset.address || context?.address,
    symbol: el.dataset.symbol || context?.symbol || "",
    name: el.dataset.name || context?.name || "",
    priceUsd: Number(el.dataset.priceUsd || context?.priceUsd) || 0,
    priceNative: Number(el.dataset.priceNative || context?.priceNative) || 0,
  });

  const onClick = (event) => {
    const target = event.target.closest(
      "[data-quick-toggle],[data-quick-preset],[data-quick-gear],[data-quick-slip],[data-quick-buy],[data-quick-sell],[data-quick-strip-buy],[data-quick-strip-sell]",
    );
    if (!target) return;

    if (target.matches("[data-quick-toggle]")) {
      store.setQuickPrefs({ enabled: !store.quickPrefs().enabled });
      syncBar();
      return;
    }
    if (target.matches("[data-quick-preset]")) {
      store.setQuickPrefs({ amount: Number(target.dataset.quickPreset) });
      store.setQuickPrefs({ enabled: true });
      syncBar();
      return;
    }
    if (target.matches("[data-quick-gear]")) {
      const panel = root.querySelector("[data-quick-settings]");
      if (!panel) return;
      panel.hidden = !panel.hidden;
      target.setAttribute("aria-expanded", String(!panel.hidden));
      return;
    }
    if (target.matches("[data-quick-slip]")) {
      store.setQuickPrefs({ slippage: Number(target.dataset.quickSlip) });
      syncBar();
      return;
    }
    if (target.matches("[data-quick-buy]")) {
      runQuickBuy(tokenFrom(target), store.quickPrefs().amount).then(() => onExecuted?.());
      return;
    }
    if (target.matches("[data-quick-sell]")) {
      runQuickSell(tokenFrom(target), Number(target.dataset.quickSell) || 100);
      onExecuted?.();
      return;
    }
    if (target.matches("[data-quick-strip-buy]")) {
      if (!context) return;
      runQuickBuy({ ...context, ...tokenFrom(target) }, Number(target.dataset.quickStripBuy)).then(() => onExecuted?.());
      return;
    }
    if (target.matches("[data-quick-strip-sell]")) {
      if (!context) return;
      runQuickSell({ ...context, ...tokenFrom(target) }, Number(target.dataset.quickStripSell));
      onExecuted?.();
    }
  };

  const onChange = (event) => {
    const el = event.target;
    if (el.matches("[data-quick-amount]")) {
      const value = Number(el.value);
      if (Number.isFinite(value) && value >= MIN_QUICK_TON) store.setQuickPrefs({ amount: value });
      syncBar();
      return;
    }
    if (el.matches("[data-quick-slip-custom]")) {
      const percent = Number(el.value);
      if (Number.isFinite(percent) && percent >= 0.1 && percent <= 10) {
        store.setQuickPrefs({ slippage: percent / 100 });
      }
      syncBar();
      return;
    }
    if (el.matches("[data-quick-mode]")) {
      store.setQuickPrefs({ mode: el.value === "agent" ? "agent" : "instant" });
      syncBar();
    }
  };

  root.addEventListener("click", onClick);
  root.addEventListener("change", onChange);
  syncBar();

  return () => {
    root.removeEventListener("click", onClick);
    root.removeEventListener("change", onChange);
  };
}
