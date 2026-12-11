/* قائمة المتابعة: أسعار حية، حالة تريند، أهداف سعرية، وإعدادات الإشعارات. */

import "./watchlist.css";
import { dex } from "../lib/api.js";
import { store } from "../lib/store.js";
import { bindTokenInteractions, renderTokenLogo, watchButton } from "../lib/components.js";
import {
  INTERVAL_OPTIONS,
  SENSITIVITY_OPTIONS,
  TREND_LABELS,
  classifyTrend,
  fmtAlertAge,
  fmtInterval,
} from "../lib/alerts.js";
import {
  getLatestScan,
  notificationPermission,
  toggleBrowserNotifications,
} from "../lib/alert-center.js";
import { emptyState, skeletonTable, toast } from "../lib/ui.js";
import { bindQuickBuy, quickBarHtml, quickButtonHtml } from "../lib/quick-buy.js";
import { escapeHtml, fmtPct, fmtUsd, pctClass, shortAddress } from "../lib/format.js";

const lower = (value) => String(value || "").toLowerCase();

function targetsCell(address) {
  const targets = store.targetFor(address);
  const safe = escapeHtml(address);
  return `<div class="watch-targets">
    <label class="watch-target">
      <span>↑ هدف صعود</span>
      <input type="text" inputmode="decimal" data-target-above="${safe}"
        value="${targets.targetAbove ?? ""}" placeholder="—" aria-label="هدف الصعود السعري" />
    </label>
    <label class="watch-target">
      <span>↓ هدف هبوط</span>
      <input type="text" inputmode="decimal" data-target-below="${safe}"
        value="${targets.targetBelow ?? ""}" placeholder="—" aria-label="هدف الهبوط السعري" />
    </label>
    <button type="button" class="btn-icon watch-target-save" data-save-target="${safe}"
      title="حفظ الأهداف السعرية" aria-label="حفظ الأهداف السعرية">✓</button>
  </div>`;
}

function trendBadge(address, trend) {
  const state = TREND_LABELS[trend] ? trend : "flat";
  return `<span class="watch-trend is-${state}" data-trend-address="${escapeHtml(address)}">${TREND_LABELS[state]}</span>`;
}

function watchTable(rows) {
  return `<div class="table-wrap">
    <table class="data-table watch-table">
      <thead>
        <tr>
          <th scope="col">العملة</th>
          <th scope="col" class="num">السعر</th>
          <th scope="col" class="num">24 ساعة</th>
          <th scope="col" class="num">التريند</th>
          <th scope="col">الأهداف السعرية</th>
          <th scope="col"><span class="sr-only">إجراءات</span></th>
        </tr>
      </thead>
      <tbody>
        ${rows.map((row) => `<tr data-row-address="${escapeHtml(row.address)}">
          <td>
            <div class="cell-token">
              ${renderTokenLogo({ address: row.address, symbol: row.symbol, imageUrl: row.imageUrl, size: 28 })}
              <button type="button" class="token-link" data-open-token="${escapeHtml(row.address)}"
                data-pool="${escapeHtml(row.pairAddress || "")}">
                <span class="token-symbol">${escapeHtml(row.symbol || "—")}</span>
                <span class="token-name">${escapeHtml((row.name || "").replace(/\/\s*W?P?TON\b/gi, "/ GRAM").replace(/\bW?P?TON\s*\//gi, "GRAM /"))}</span>
              </button>
              <span class="addr mono" dir="ltr">${escapeHtml(shortAddress(row.address, 4, 4))}</span>
            </div>
          </td>
          <td class="num mono">${fmtUsd(row.priceUsd)}</td>
          <td class="num"><span class="pill ${pctClass(row.change24h)} mono">${fmtPct(row.change24h)}</span></td>
          <td class="num">${trendBadge(row.address, row.trend)}</td>
          <td>${targetsCell(row.address)}</td>
          <td class="cell-actions">
            ${quickButtonHtml(row)}
            ${watchButton(row.address)}
            <button type="button" class="btn btn-ghost btn-sm" data-open-token="${escapeHtml(row.address)}"
              data-pool="${escapeHtml(row.pairAddress || "")}">تحليل</button>
          </td>
        </tr>`).join("")}
      </tbody>
    </table>
  </div>`;
}

function parseTarget(value) {
  const text = String(value ?? "").trim();
  if (!text) return null;
  const n = Number(text);
  return Number.isFinite(n) && n > 0 ? n : Number.NaN;
}

export function render(root) {
  const controller = new AbortController();
  let requestId = 0;
  let rows = [];

  root.innerHTML = `
    <section class="page-head">
      <div>
        <span class="eyebrow">محفوظة في هذا المتصفح</span>
        <h1>قائمة المتابعة</h1>
        <p class="lede">العملات التي أضفتها بالنجمة، مع أسعارها الحية من DexScreener وحالة التريند وأهدافك السعرية.</p>
      </div>
      <div class="page-actions">
        <button type="button" class="btn btn-ghost" id="watch-refresh">تحديث الأسعار</button>
        <button type="button" class="btn btn-ghost danger" id="watch-clear">إفراغ القائمة</button>
      </div>
    </section>

    ${quickBarHtml()}

    <section class="panel watch-alert-bar" aria-label="إعدادات إشعارات المتابعة">
      <div class="watch-alert-head">
        <div>
          <strong>🔔 إشعارات التريند والأهداف</strong>
          <p>تنبيهات عند صعود أو هبوط حاد، تقاطع EMA، تشبع RSI، وصول السعر لهدفك، أو انفجار في الحجم.</p>
        </div>
        <span class="tag" id="watch-alert-status">—</span>
      </div>
      <div class="watch-alert-controls">
        <button type="button" class="btn btn-ghost btn-sm" id="watch-notify" aria-pressed="false">تفعيل إشعارات المتصفح</button>
        <div class="watch-sensitivity" role="group" aria-label="حساسية التريند">
          <span>حساسية التريند:</span>
          <div class="chips" id="watch-sensitivity"></div>
        </div>
        <button type="button" class="btn btn-ghost btn-sm" id="watch-sound" aria-pressed="false">🔇 الصوت</button>
        <label class="watch-interval">كل
          <select id="watch-interval" aria-label="فاصل الفحص التلقائي">
            ${INTERVAL_OPTIONS.map((value) => `<option value="${value}">${fmtInterval(value)}</option>`).join("")}
          </select>
        </label>
      </div>
      <p class="watch-alert-note" id="watch-alert-note"></p>
    </section>

    <section class="panel" aria-live="polite">
      <div id="watch-body">${skeletonTable(4, 6)}</div>
      <footer class="panel-foot" id="watch-foot"></footer>
    </section>
  `;

  const body = root.querySelector("#watch-body");
  const foot = root.querySelector("#watch-foot");
  const refreshBtn = root.querySelector("#watch-refresh");
  const clearBtn = root.querySelector("#watch-clear");
  const notifyBtn = root.querySelector("#watch-notify");
  const soundBtn = root.querySelector("#watch-sound");
  const intervalSelect = root.querySelector("#watch-interval");
  const sensitivityEl = root.querySelector("#watch-sensitivity");
  const statusEl = root.querySelector("#watch-alert-status");
  const noteEl = root.querySelector("#watch-alert-note");

  const unbind = bindTokenInteractions(root, {
    onChange: (active) => {
      if (!active) paint();
    },
  });
  const unbindQuick = bindQuickBuy(root);

  function trendFor(address, live) {
    const scanned = getLatestScan().states[lower(address)];
    /* نفضّل نتيجة آخر فحص إن كانت حديثة، وإلا نحسبها من أسعار الصفحة نفسها. */
    if (scanned?.trend && scanned.scannedAt && Date.now() - scanned.scannedAt < 10 * 60_000) {
      return scanned.trend;
    }
    return classifyTrend(
      { change5m: live?.change5m, change1h: live?.change1h },
      store.alertSettings().sensitivity,
    );
  }

  function paintControls() {
    const settings = store.alertSettings();
    sensitivityEl.innerHTML = SENSITIVITY_OPTIONS.map((value) => `<button type="button"
      class="chip ${value === settings.sensitivity ? "is-active" : ""}" data-sensitivity="${value}"
      aria-pressed="${value === settings.sensitivity}">${value}%</button>`).join("");

    const permission = notificationPermission();
    const enabled = settings.browserNotifications && permission === "granted";
    notifyBtn.textContent = enabled
      ? "إشعارات المتصفح مفعّلة"
      : permission === "denied"
        ? "إشعارات المتصفح محظورة"
        : "تفعيل إشعارات المتصفح";
    notifyBtn.classList.toggle("is-active", enabled);
    notifyBtn.setAttribute("aria-pressed", String(enabled));

    soundBtn.textContent = settings.sound ? "🔊 الصوت مفعّل" : "🔇 الصوت";
    soundBtn.classList.toggle("is-active", settings.sound);
    soundBtn.setAttribute("aria-pressed", String(settings.sound));

    if (String(settings.intervalMs) !== intervalSelect.value) {
      intervalSelect.value = String(settings.intervalMs);
      if (!intervalSelect.value) {
        intervalSelect.selectedIndex = 0;
        store.patchAlertSettings({ intervalMs: Number(intervalSelect.value) });
      }
    }

    const latest = getLatestScan();
    statusEl.textContent = latest.error
      ? "تعذر آخر فحص"
      : settings.enabled
        ? `مفعّل · كل ${fmtInterval(settings.intervalMs)}`
        : "الفحص متوقف";
    statusEl.classList.toggle("is-error", Boolean(latest.error));
  }

  function paintAlertNote() {
    const latest = getLatestScan();
    const settings = store.alertSettings();
    const scanned = latest.scannedAt ? `آخر فحص ${fmtAlertAge(latest.scannedAt)}` : "لم يُنفّذ فحص بعد";
    const technical = latest.technicalCount ? ` · مؤشرات ${latest.technicalCount} عملة (EMA/RSI/الحجم)` : "";
    const error = latest.error ? ` · تعذر: ${latest.error}` : "";
    noteEl.textContent = `${settings.enabled ? "الفحص التلقائي يعمل" : "الفحص التلقائي متوقف"} — ${scanned}${technical}${error}. `
      + "الأسعار لكل القائمة، والمؤشرات لأول 10 عملات لها مجمع تداول.";
  }

  function paintEmpty() {
    rows = [];
    body.innerHTML = emptyState({
      icon: "★",
      title: "قائمة المتابعة فارغة",
      hint: "افتح أي عملة من الاستكشاف واضغط النجمة لإضافتها هنا. تُحفظ القائمة والأهداف في متصفحك فقط.",
      action: `<a class="btn btn-primary" href="#/explore">استكشاف العملات</a>`,
    });
    foot.textContent = "";
    refreshBtn.disabled = true;
    clearBtn.disabled = true;
  }

  async function paint() {
    const items = store.watchlist();
    if (!items.length) {
      paintEmpty();
      paintAlertNote();
      return;
    }

    const id = ++requestId;
    refreshBtn.disabled = true;
    body.innerHTML = skeletonTable(Math.min(items.length, 6), 6);
    foot.textContent = "جارٍ تحديث الأسعار…";

    let pairs = new Map();
    try {
      pairs = await dex.pairsForAddresses(items.map((item) => item.address), { signal: controller.signal });
    } catch (error) {
      if (controller.signal.aborted || id !== requestId) return;
      toast(error?.message || "تعذر تحديث الأسعار.", "error");
    }
    if (controller.signal.aborted || id !== requestId) return;

    rows = items.map((item) => {
      const live = pairs.get(lower(item.address));
      return {
        address: item.address,
        symbol: live?.token?.symbol || item.symbol,
        name: live?.token?.name || item.name,
        imageUrl: live?.token?.imageUrl || item.imageUrl || null,
        pairAddress: live?.pairAddress || item.pairAddress || null,
        priceUsd: live?.priceUsd ?? null,
        priceNative: live?.priceNative ?? null,
        change24h: live?.change24h ?? null,
        change5m: live?.change5m ?? null,
        change1h: live?.change1h ?? null,
        trend: trendFor(item.address, live),
      };
    });

    body.innerHTML = watchTable(rows);
    const missing = rows.filter((row) => row.priceUsd === null).length;
    foot.innerHTML = `${rows.length} عملة · حُدّثت ${new Date().toLocaleTimeString("ar", { hour: "2-digit", minute: "2-digit" })}
      ${missing ? ` · ${missing} بلا زوج حي الآن` : ""}`;
    refreshBtn.disabled = false;
    clearBtn.disabled = false;
    paintControls();
    paintAlertNote();
  }

  function saveTarget(address) {
    const aboveInput = root.querySelector(`[data-target-above="${CSS.escape(address)}"]`);
    const belowInput = root.querySelector(`[data-target-below="${CSS.escape(address)}"]`);
    const above = parseTarget(aboveInput?.value);
    const below = parseTarget(belowInput?.value);

    if (Number.isNaN(above) || Number.isNaN(below)) {
      toast("أدخل هدفاً سعرياً موجباً أو اتركه فارغاً.", "error");
      const saved = store.targetFor(address);
      if (aboveInput) aboveInput.value = saved.targetAbove ?? "";
      if (belowInput) belowInput.value = saved.targetBelow ?? "";
      return;
    }

    const current = store.targetFor(address);
    /* الحفظ يحدث أيضاً عند مغادرة الحقل؛ لا نكرر التنبيه لنفس القيم. */
    if (current.targetAbove === above && current.targetBelow === below) return;

    store.setTarget(address, { targetAbove: above, targetBelow: below });
    toast(above === null && below === null ? "أُزيلت أهداف هذه العملة." : "حُفظت الأهداف السعرية.", "success", 2400);
  }

  const onClick = (event) => {
    const save = event.target.closest("[data-save-target]");
    if (save) {
      saveTarget(save.dataset.saveTarget);
      return;
    }
    const sensitivity = event.target.closest("[data-sensitivity]");
    if (sensitivity) {
      store.patchAlertSettings({ sensitivity: Number(sensitivity.dataset.sensitivity) });
    }
  };

  const onChange = (event) => {
    const input = event.target.closest("[data-target-above], [data-target-below]");
    if (input) saveTarget(input.dataset.targetAbove || input.dataset.targetBelow);
  };

  const onKeydown = (event) => {
    if (event.key !== "Enter") return;
    const input = event.target.closest("[data-target-above], [data-target-below]");
    if (!input) return;
    event.preventDefault();
    saveTarget(input.dataset.targetAbove || input.dataset.targetBelow);
    input.blur();
  };

  const onScan = (event) => {
    const states = event.detail?.states || {};
    for (const el of root.querySelectorAll("[data-trend-address]")) {
      const state = states[lower(el.dataset.trendAddress)];
      if (!state?.trend) continue;
      el.className = `watch-trend is-${state.trend}`;
      el.textContent = TREND_LABELS[state.trend] || TREND_LABELS.flat;
    }
    paintControls();
    paintAlertNote();
  };

  notifyBtn.addEventListener("click", async () => {
    await toggleBrowserNotifications();
    paintControls();
  });

  soundBtn.addEventListener("click", () => {
    store.patchAlertSettings({ sound: !store.alertSettings().sound });
  });

  intervalSelect.addEventListener("change", () => {
    store.patchAlertSettings({ intervalMs: Number(intervalSelect.value) });
    paintControls();
    paintAlertNote();
  });

  refreshBtn.addEventListener("click", () => paint());

  clearBtn.addEventListener("click", () => {
    if (!store.watchlist().length) return;
    if (!window.confirm("هل تريد إزالة كل العملات من قائمة المتابعة؟")) return;
    store.patch({ watchlist: [], targets: {} });
    toast("تم إفراغ قائمة المتابعة.", "info", 2600);
    paintEmpty();
  });

  root.addEventListener("click", onClick);
  root.addEventListener("change", onChange);
  root.addEventListener("keydown", onKeydown);
  window.addEventListener("tmt:alert-scan", onScan);
  const unsubscribe = store.subscribe(() => {
    paintControls();
    paintAlertNote();
  });

  paintControls();
  paintAlertNote();
  paint();

  return () => {
    requestId += 1;
    controller.abort();
    unsubscribe();
    unbind();
    unbindQuick();
    window.removeEventListener("tmt:alert-scan", onScan);
    root.removeEventListener("click", onClick);
    root.removeEventListener("change", onChange);
    root.removeEventListener("keydown", onKeydown);
  };
}
