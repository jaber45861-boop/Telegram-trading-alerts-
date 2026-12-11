/* التداول الآلي: إعداد الاستراتيجية، حالة المحرّك، والمركز وسجل الصفقات. */

import "./bot.css";
import { store } from "../lib/store.js";
import { botSnapshot, runBotTick, subscribeBot } from "../lib/bot-runner.js";
import {
  BOT_POLL_OPTIONS,
  BOT_STRATEGIES,
  MAX_BOT_AMOUNT_TON,
  MAX_STOP_LOSS_PCT,
  MAX_TAKE_PROFIT_PCT,
  MIN_BOT_AMOUNT_TON,
  MIN_STOP_LOSS_PCT,
  MIN_TAKE_PROFIT_PCT,
  botTradeSummary,
  executionMode,
  paperFill,
} from "../lib/bot.js";
import { EXECUTION_ENABLED } from "../lib/execution-flag.js";
import { connectWallet, currentWallet, onWalletChange } from "../lib/wallet.js";
import {
  dateLabel,
  escapeHtml,
  fmtPct,
  fmtPrice,
  fmtUsd,
  isTonAddress,
  pctClass,
  shortAddress,
} from "../lib/format.js";
import { emptyState, toast } from "../lib/ui.js";

const STATE_LABELS = {
  idle: { label: "متوقف", tone: "is-idle" },
  watching: { label: "يراقب السوق", tone: "is-watching" },
  scanning: { label: "يفحص الآن", tone: "is-scanning" },
  traded: { label: "نُفّذت صفقة", tone: "is-traded" },
  blocked: { label: "محجوب", tone: "is-blocked" },
  error: { label: "خطأ", tone: "is-error" },
};

const fmtInterval = (ms) => (Number(ms) >= 60_000 ? `${Math.round(Number(ms) / 60_000)} د` : `${Math.round(Number(ms) / 1000)} ث`);
const fmtTime = (at) => (at ? new Date(at).toLocaleTimeString("ar", { hour: "2-digit", minute: "2-digit" }) : "—");

let cloudData = null;

async function fetchCloudStatus() {
  try {
    const url = new URL(`${window.location.origin}/api/cron`);
    url.searchParams.set("dryRun", "true");
    try {
      const settings = store.botSettings();
      if (settings?.address && isTonAddress(settings.address)) url.searchParams.set("token", settings.address);
    } catch {}
    const res = await fetch(url.toString());
    const text = await res.text();
    let data = null;
    try { data = JSON.parse(text); } catch { data = null; }
    if (!res.ok) {
      cloudData = { ok: false, error: `HTTP ${res.status}: ${text.slice(0, 120).replace(/<[^>]*>/g, "").trim() || "Bad Gateway"}` };
      return cloudData;
    }
    cloudData = data || { ok: false, error: "استجابة غير صالحة من الخادم" };
    return cloudData;
  } catch (error) {
    cloudData = { ok: false, error: error?.message || "تعذر الوصول إلى الخادم" };
    return cloudData;
  }
}

function strategyById(id) {
  return BOT_STRATEGIES.find((item) => item.id === id) || BOT_STRATEGIES[0];
}

function tokenOptions(settings) {
  const options = store.watchlist().map((item) => ({
    address: item.address,
    label: `${item.symbol || "—"} · ${item.name || ""}`,
  }));
  if (settings.address && !options.some((item) => item.address.toLowerCase() === settings.address.toLowerCase())) {
    options.unshift({ address: settings.address, label: settings.symbol || shortAddress(settings.address, 6, 6) });
  }
  return options;
}

export function render(root) {
  const settings = store.botSettings();
  const options = tokenOptions(settings);

  root.innerHTML = `
    <section class="page-head bot-head">
      <div>
        <span class="eyebrow">محرّك محلي — ${EXECUTION_ENABLED ? "خيار مباشر متاح" : "ورقي فقط"}</span>
        <h1>التداول الآلي</h1>
        <p class="lede">يراقب شموع عملة واحدة، يقيس إشارة الاستراتيجية، وينفّذ صفقات ورقية تلقائياً.
          عند تفعيل <code class="mono" dir="ltr">VITE_EXECUTION_ENABLED=true</code> وتأكيد الوضع المباشر تمرّ الصفقة عبر محفظتك للموافقة.</p>
      </div>
      <div class="bot-head-actions">
        <span class="bot-mode ${EXECUTION_ENABLED ? "is-live-ready" : ""}" id="bot-mode">${EXECUTION_ENABLED ? "مباشر متاح" : "وضع ورقي"}</span>
        <button type="button" class="btn btn-primary bot-power" id="bot-toggle" aria-pressed="false">
          <span class="bot-power-dot" aria-hidden="true"></span>
          <span id="bot-toggle-label">تشغيل البوت</span>
        </button>
      </div>
    </section>

    <div class="bot-layout">
      <section class="panel bot-panel" aria-labelledby="bot-settings-title">
        <header class="bot-panel-head">
          <h2 id="bot-settings-title">إعداد الاستراتيجية</h2>
          <span class="tag">يُحفظ في هذا المتصفح</span>
        </header>

        <label class="bot-field">
          <span>العملة من قائمة المتابعة</span>
          <select id="bot-token">
            ${options.length
              ? options.map((item) => `<option value="${escapeHtml(item.address)}"
                ${item.address.toLowerCase() === settings.address.toLowerCase() ? "selected" : ""}>${escapeHtml(item.label)}</option>`).join("")
              : `<option value="">لا توجد عملات محفوظة</option>`}
          </select>
        </label>

        <label class="bot-field">
          <span>أو عنوان العقد (GRAM)</span>
          <input type="text" id="bot-address" dir="ltr" class="mono" placeholder="EQ… / UQ…"
            value="${escapeHtml(settings.address)}" autocomplete="off" spellcheck="false" />
        </label>

        <div class="bot-field">
          <span>الاستراتيجية</span>
          <div class="chips bot-strategies" role="group" aria-label="استراتيجية التداول الآلي" id="bot-strategy">
            ${BOT_STRATEGIES.map((item) => `<button type="button" class="chip ${item.id === settings.strategy ? "is-active" : ""}"
              data-bot-strategy="${item.id}" aria-pressed="${item.id === settings.strategy}"
              title="${escapeHtml(item.hint)}">${escapeHtml(item.label)}</button>`).join("")}
          </div>
          <p class="bot-hint" id="bot-strategy-hint"></p>
        </div>

        <div class="bot-fields">
          <label class="bot-field">
            <span>المبلغ لكل صفقة (GRAM)</span>
            <input type="number" id="bot-amount" min="${MIN_BOT_AMOUNT_TON}" max="${MAX_BOT_AMOUNT_TON}"
              step="0.1" value="${settings.amountTon}" />
          </label>
          <label class="bot-field">
            <span>وقف الخسارة %</span>
            <input type="number" id="bot-stop" min="${MIN_STOP_LOSS_PCT}" max="${MAX_STOP_LOSS_PCT}"
              step="0.5" value="${settings.stopLossPct}" />
          </label>
          <label class="bot-field">
            <span>جني الأرباح %</span>
            <input type="number" id="bot-take" min="${MIN_TAKE_PROFIT_PCT}" max="${MAX_TAKE_PROFIT_PCT}"
              step="1" value="${settings.takeProfitPct}" />
          </label>
          <label class="bot-field" id="bot-entry-field">
            <span>سعر الدخول المستهدف (USD)</span>
            <input type="number" id="bot-entry" min="0" step="any"
              value="${settings.entryPrice ?? ""}" placeholder="مثال: 0.0042" />
          </label>
          <label class="bot-field">
            <span>فاصل الفحص</span>
            <select id="bot-poll">
              ${BOT_POLL_OPTIONS.map((ms) => `<option value="${ms}" ${ms === settings.pollMs ? "selected" : ""}>${fmtInterval(ms)}</option>`).join("")}
            </select>
          </label>
        </div>

        <div class="bot-live-box">
          <label class="bot-arm">
            <input type="checkbox" id="bot-arm" ${settings.armed ? "checked" : ""} ${EXECUTION_ENABLED ? "" : "disabled"} />
            <span>الوضع المباشر (صفقات حقيقية)</span>
          </label>
          <p class="bot-hint" id="bot-live-hint"></p>
          <div class="bot-wallet" id="bot-wallet"></div>
        </div>
      </section>

      <section class="panel bot-panel" aria-labelledby="bot-status-title">
        <header class="bot-panel-head">
          <h2 id="bot-status-title">حالة المحرّك</h2>
          <span class="bot-state is-idle" id="bot-state">متوقف</span>
        </header>

        <dl class="bot-metrics">
          <div><dt>السعر</dt><dd class="mono" id="bot-price">—</dd></div>
          <div><dt>الشموع</dt><dd class="mono" id="bot-candles">—</dd></div>
          <div><dt>EMA 9 / 21</dt><dd class="mono" id="bot-ema">—</dd></div>
          <div><dt>RSI 14</dt><dd class="mono" id="bot-rsi">—</dd></div>
          <div><dt>آخر فحص</dt><dd class="mono" id="bot-last">—</dd></div>
        </dl>

        <div class="bot-cloud">
          <span class="bot-cloud-label">سحابة التداول:</span>
          <span class="bot-cloud-state" id="bot-cloud-state">—</span>
          <span class="bot-cloud-action" id="bot-cloud-action">—</span>
          <span class="bot-cloud-wallet" id="bot-cloud-wallet">—</span>
        </div>

        <p class="bot-reason" id="bot-reason" role="status">البوت متوقف.</p>
        <div class="bot-position" id="bot-position"></div>

        <div class="bot-actions">
          <button type="button" class="btn btn-ghost btn-sm" id="bot-evaluate">تقييم الآن</button>
          <button type="button" class="btn btn-ghost btn-sm danger" id="bot-close">إغلاق المركز</button>
        </div>
        <p class="bot-disclaimer">المحاكاة تفتح وتغلق مراكز ورقية داخل المتصفح فقط، وتقدّر المتحصل بافتراض ثبات سعر GRAM.
          لا يوجد توقيع أو إرسال إلا في الوضع المباشر بعد تأكيدك.</p>
      </section>

      <section class="panel bot-panel bot-log" aria-labelledby="bot-log-title">
        <header class="bot-panel-head">
          <h2 id="bot-log-title">سجل الصفقات</h2>
          <span class="bot-summary" id="bot-summary">—</span>
        </header>
        <div id="bot-trades"></div>
      </section>
    </div>
  `;

  const el = {
    toggle: root.querySelector("#bot-toggle"),
    toggleLabel: root.querySelector("#bot-toggle-label"),
    mode: root.querySelector("#bot-mode"),
    token: root.querySelector("#bot-token"),
    address: root.querySelector("#bot-address"),
    strategy: root.querySelector("#bot-strategy"),
    hint: root.querySelector("#bot-strategy-hint"),
    amount: root.querySelector("#bot-amount"),
    stop: root.querySelector("#bot-stop"),
    take: root.querySelector("#bot-take"),
    entry: root.querySelector("#bot-entry"),
    entryField: root.querySelector("#bot-entry-field"),
    poll: root.querySelector("#bot-poll"),
    arm: root.querySelector("#bot-arm"),
    liveHint: root.querySelector("#bot-live-hint"),
    wallet: root.querySelector("#bot-wallet"),
    state: root.querySelector("#bot-state"),
    price: root.querySelector("#bot-price"),
    candles: root.querySelector("#bot-candles"),
    ema: root.querySelector("#bot-ema"),
    rsi: root.querySelector("#bot-rsi"),
    last: root.querySelector("#bot-last"),
    reason: root.querySelector("#bot-reason"),
    position: root.querySelector("#bot-position"),
    summary: root.querySelector("#bot-summary"),
    trades: root.querySelector("#bot-trades"),
    cloudState: root.querySelector("#bot-cloud-state"),
    cloudAction: root.querySelector("#bot-cloud-action"),
    cloudWallet: root.querySelector("#bot-cloud-wallet"),
  };

  function paintSettings() {
    const current = store.botSettings();
    el.toggle.classList.toggle("is-on", current.enabled);
    el.toggle.setAttribute("aria-pressed", String(current.enabled));
    el.toggleLabel.textContent = current.enabled ? "إيقاف البوت" : "تشغيل البوت";
    el.hint.textContent = strategyById(current.strategy).hint;
    for (const chip of el.strategy.querySelectorAll("[data-bot-strategy]")) {
      const active = chip.dataset.botStrategy === current.strategy;
      chip.classList.toggle("is-active", active);
      chip.setAttribute("aria-pressed", String(active));
    }
    el.entryField.hidden = current.strategy !== "target";

    const mode = executionMode({ armed: current.armed });
    el.mode.textContent = mode === "live" ? "وضع مباشر" : "وضع ورقي";
    el.mode.classList.toggle("is-live", mode === "live");
    el.mode.classList.toggle("is-live-ready", EXECUTION_ENABLED && mode !== "live");

    if (!EXECUTION_ENABLED) {
      el.liveHint.textContent = "الوضع المباشر معطّل: VITE_EXECUTION_ENABLED ليست true، وكل الصفقات ورقية.";
    } else if (current.armed) {
      el.liveHint.textContent = "الوضع المباشر مفعّل: ستُرسل الصفقات إلى محفظتك للموافقة. تأكد من المبلغ وسيولة العملة.";
    } else {
      el.liveHint.textContent = "المتغير يسمح بالإرسال، لكنه يبقى ورقيًا حتى تفعّل الوضع المباشر هنا.";
    }
    if (el.arm.checked !== current.armed) el.arm.checked = current.armed;
    if (document.activeElement !== el.amount) el.amount.value = current.amountTon;
    if (document.activeElement !== el.stop) el.stop.value = current.stopLossPct;
    if (document.activeElement !== el.take) el.take.value = current.takeProfitPct;
    if (document.activeElement !== el.entry) el.entry.value = current.entryPrice ?? "";
    if (el.poll.value !== String(current.pollMs)) el.poll.value = String(current.pollMs);
    if (document.activeElement !== el.address) el.address.value = current.address;
  }

  function paintWallet(state) {
    const current = store.botSettings();
    if (state.address) {
      el.wallet.innerHTML = `<span class="mono tiny" dir="ltr">${escapeHtml(shortAddress(state.address, 6, 6))}</span>
        <span class="tag ${state.isMainnet ? "" : "is-warn"}">${state.isMainnet ? "Mainnet" : "شبكة غير مدعومة"}</span>`;
      return;
    }
    el.wallet.innerHTML = `<button type="button" class="btn btn-ghost btn-sm" id="bot-connect">اتصال المحفظة</button>
      <span class="muted tiny">${current.armed ? "مطلوبة للوضع المباشر" : "اختيارية في الوضع الورقي"}</span>`;
    el.wallet.querySelector("#bot-connect")?.addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        await connectWallet();
      } catch (error) {
        toast(error?.message || "تعذر فتح نافذة المحافظ.", "error");
      } finally {
        button.disabled = false;
      }
    });
  }

  async function paintStatus() {
    const snap = botSnapshot();
    const meta = STATE_LABELS[snap.state] || STATE_LABELS.idle;
    el.state.className = `bot-state ${meta.tone}`;
    el.state.textContent = meta.label;

    el.price.textContent = snap.priceUsd ? fmtUsd(snap.priceUsd) : "—";
    el.candles.textContent = snap.candles ? String(snap.candles) : "—";
    const fast = snap.indicators?.emaFast;
    const slow = snap.indicators?.emaSlow;
    el.ema.textContent = fast && slow ? `${fmtPrice(fast)} / ${fmtPrice(slow)}` : "—";
    el.rsi.textContent = Number.isFinite(snap.indicators?.rsi) ? snap.indicators.rsi.toFixed(1) : "—";
    el.last.textContent = snap.lastAt ? fmtTime(snap.lastAt) : "—";
    el.reason.textContent = snap.error ? `${snap.reason} (${snap.error})` : snap.reason || "—";

    /* حالة سحابة التداول (읽 فقط، لا تنفّذ صفقات) */
    await fetchCloudStatus();
    if (cloudData && cloudData.ok) {
      el.cloudState.className = "is-active";
      el.cloudState.textContent = "متصل";
      el.cloudAction.textContent = `${cloudData.source || "vercel"} · ${cloudData.action || cloudData.status || "—"} · ${cloudData.reason || cloudData.error || "—"}`;
      el.cloudWallet.textContent = `${cloudData.walletAddress || "—"} · ${walletBal} · ${new Date(cloudData.timestamp || Date.now()).toLocaleTimeString("ar", { hour: "2-digit", minute: "2-digit" })}`;
      const walletBal = cloudData.walletTonBalance > 0
        ? `${cloudData.walletTonBalance.toFixed(4)} GRAM`
        : "—";
      el.cloudWallet.textContent = `${cloudData.walletAddress || "—"} · ${walletBal}`;
      /* استخدام بيانات السحابة كبديل إذا تعرّض المحلّي للخطأ */
      if (snap.error) {
        if (cloudData.price) el.price.textContent = cloudData.price.toFixed(6);
        if (cloudData.ema9 !== null && cloudData.ema21 !== null)
          el.ema.textContent = `${fmtPrice(cloudData.ema9)} / ${fmtPrice(cloudData.ema21)}`;
        if (Number.isFinite(cloudData.rsi14)) el.rsi.textContent = cloudData.rsi14.toFixed(1);
      }
    } else {
      el.cloudState.className = "is-error";
      el.cloudState.textContent = "غير متاح";
      const rawError = String(cloudData?.error || "");
      if (/502|ROUTER_EXTERNAL_TARGET_CONNECTION_ERROR/i.test(rawError)) {
        el.cloudAction.textContent = "خادم السحابة متوقف حالياً أو غير متصل (502)";
      } else {
        el.cloudAction.textContent = rawError || "سحابة التداول غير مفعّلة: ينقص إعداد الخادم";
      }
      el.cloudWallet.textContent = "—";
    }

    const position = snap.position;
    if (!position) {
      el.position.innerHTML = `<p class="bot-empty">لا مركز مفتوح. الإشارة القادمة تفتح مركزًا ${snap.mode === "live" ? "مباشرًا" : "ورقيًا"} بالمبلغ المحدد.</p>`;
    } else {
      el.position.innerHTML = `<div class="bot-pos-card">
        <div class="bot-pos-head">
          <strong>${escapeHtml(position.symbol || "—")}</strong>
          <span class="pill ${pctClass(position.pnlPct)} mono" dir="ltr" style="unicode-bidi:isolate;">${position.pnlPct === null ? "—" : fmtPct(position.pnlPct)}</span>
        </div>
        <dl>
          <div><dt>دخل بـ</dt><dd class="mono">${fmtUsd(position.entryPriceUsd)}</dd></div>
          <div><dt>الآن</dt><dd class="mono">${position.priceUsd ? fmtUsd(position.priceUsd) : "—"}</dd></div>
          <div><dt>المبلغ</dt><dd class="mono">${Number(position.amountTon).toFixed(2)} GRAM</dd></div>
          <div><dt>المفتوح منذ</dt><dd class="mono">${fmtTime(position.openedAt)}</dd></div>
        </dl>
      </div>`;
    }
    paintLog();
  }

  function paintLog() {
    const trades = store.botTrades();
    const summary = botTradeSummary(trades);
    el.summary.textContent = trades.length
      ? `${summary.count} صفقة · فوز ${summary.winRate === null ? "—" : `${summary.winRate}%`} · صافي ${summary.pnlTon >= 0 ? "+" : ""}${summary.pnlTon} GRAM`
      : "لا صفقات بعد";

    if (!trades.length) {
      el.trades.innerHTML = emptyState({
        icon: "⚙️",
        title: "لا صفقات مسجّلة",
        hint: "شغّل البوت أو استخدم «تقييم الآن» بعد ضبط العملة والاستراتيجية.",
      });
      return;
    }

    el.trades.innerHTML = `<div class="table-wrap">
      <table class="data-table bot-table">
        <thead><tr>
          <th scope="col">الوقت</th><th scope="col">النوع</th><th scope="col">العملة</th>
          <th scope="col" class="num">السعر</th><th scope="col" class="num">GRAM</th>
          <th scope="col" class="num">الربح</th><th scope="col">السبب</th>
        </tr></thead>
        <tbody>
          ${trades.map((trade) => `<tr>
            <td class="mono tiny">${escapeHtml(dateLabel(trade.at))} · ${fmtTime(trade.at)}</td>
            <td><span class="pill ${trade.side === "buy" ? "up" : "down"}">${trade.side === "buy" ? "شراء" : "بيع"}</span>
              <span class="tag">${trade.mode === "live" ? "مباشر" : "ورقي"}</span></td>
            <td>${escapeHtml(trade.symbol || "—")}</td>
            <td class="num mono">${trade.priceUsd ? fmtUsd(trade.priceUsd) : "—"}</td>
            <td class="num mono">${Number(trade.amountTon).toFixed(2)}</td>
            <td class="num mono ${pctClass(trade.pnlPct)}">${trade.pnlPct === null ? "—" : fmtPct(trade.pnlPct)}</td>
            <td class="tiny">${escapeHtml(trade.reason || "")}</td>
          </tr>`).join("")}
        </tbody>
      </table>
    </div>`;
  }

  async function paintAll() {
    paintSettings();
    paintWallet(currentWallet());
    await paintStatus().catch((error) => console.error("paintStatus failed", error));
  }

  /* ------------------------------- الأحداث -------------------------------- */

  el.toggle.addEventListener("click", () => {
    const current = store.botSettings();
    if (!current.enabled) {
      if (!current.address || !isTonAddress(current.address)) {
        toast("اختر عملة صالحة قبل تشغيل البوت.", "error");
        return;
      }
      store.patchBotSettings({ enabled: true });
      toast("شُغّل التداول الآلي.", "info", 2600);
      return;
    }
    store.patchBotSettings({ enabled: false });
    toast("أُوقف التداول الآلي.", "info", 2600);
  });

  el.token.addEventListener("change", () => {
    const address = el.token.value;
    if (!address) return;
    const item = store.watchlist().find((entry) => entry.address === address);
    store.patchBotSettings({ address, symbol: item?.symbol || "" });
  });

  el.address.addEventListener("change", () => {
    const value = el.address.value.trim();
    if (!value) {
      store.patchBotSettings({ address: "", symbol: "" });
      return;
    }
    if (!isTonAddress(value)) {
      toast("عنوان العقد غير صالح: يجب أن يبدأ بـ EQ أو UQ ويتكون من 48 حرفاً.", "error");
      el.address.value = store.botSettings().address;
      return;
    }
    store.patchBotSettings({ address: value, symbol: "" });
  });

  el.strategy.addEventListener("click", (event) => {
    const chip = event.target.closest("[data-bot-strategy]");
    if (!chip) return;
    store.patchBotSettings({ strategy: chip.dataset.botStrategy });
  });

  const bindNumber = (input, key) => {
    input.addEventListener("change", () => {
      const next = store.patchBotSettings({ [key]: Number(input.value) });
      input.value = next[key];
    });
  };
  bindNumber(el.amount, "amountTon");
  bindNumber(el.stop, "stopLossPct");
  bindNumber(el.take, "takeProfitPct");

  el.entry.addEventListener("change", () => {
    store.patchBotSettings({ entryPrice: el.entry.value === "" ? null : Number(el.entry.value) });
  });

  el.poll.addEventListener("change", () => {
    store.patchBotSettings({ pollMs: Number(el.poll.value) });
  });

  el.arm.addEventListener("change", () => {
    if (el.arm.checked) {
      /* التفعيل يعتمد على محفظة السيرفر (Server Mnemonic) للبوت السحابي،
       * ولا يتطلب اتصال محفظة المتصفح TonConnect. */
      if (!window.confirm("ستُنفَّذ صفقات حقيقية بأموالك عند تحقق الإشارة. هل أنت متأكد؟")) {
        el.arm.checked = false;
        return;
      }
    }
    store.patchBotSettings({ armed: el.arm.checked });
  });

  root.querySelector("#bot-evaluate").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      await runBotTick({ force: true });
    } finally {
      button.disabled = false;
    }
  });

  function closePosition() {
    const position = store.botPosition();
    if (!position) {
      toast("لا مركز مفتوح لإغلاقه.", "info", 2600);
      return;
    }
    if (position.mode === "live") {
      toast("المركز المفتوح مباشر: أغلقه من لوحة التداول بعد مراجعة محفظتك.", "info", 5000);
      return;
    }
    const priceUsd = botSnapshot().priceUsd;
    if (!(Number(priceUsd) > 0)) {
      toast("لا يتوفر سعر حالي لإغلاق المركز؛ انتظر الفحص القادم.", "error");
      return;
    }
    const fill = paperFill({ side: "sell", settings: store.botSettings(), priceUsd, position, at: Date.now() });
    store.setBotPosition(null);
    store.recordBotTrade({ ...fill.trade, reason: "إغلاق يدوي ورقي" });
    toast(`أُغلق المركز ورقيًا عند ${fmtUsd(priceUsd)}.`, "success");
  }

  root.querySelector("#bot-close").addEventListener("click", closePosition);

  const unsubscribeStore = store.subscribe(() => paintAll().catch(() => {}));
  const unsubscribeBot = subscribeBot(() => paintStatus().catch(() => {}));
  const unsubscribeWallet = onWalletChange(paintWallet);

  paintAll().catch(() => {});

  return () => {
    unsubscribeStore();
    unsubscribeBot();
    unsubscribeWallet();
  };
}
