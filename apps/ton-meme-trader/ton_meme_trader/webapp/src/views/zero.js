/*
 * لوحة TON ZERO داخل التطبيق: حالة الوكيل، إشارات الاستراتيجيات، وقائمة متابعة
 * الخادم. تقرأ فقط من واجهة TON ZERO الورقية — لا محفظة، لا توقيع، لا إرسال.
 */

import "./zero.css";
import {
  API_BASE_ENV,
  ZeroClient,
  isSessionEnded,
  mixedContentBlocked,
  summarizeSignals,
} from "../lib/zero-api.js";
import { AuthClient } from "../lib/auth-api.js";
import { currentWallet } from "../lib/wallet.js";
import { escapeHtml, fmtUsd, shortAddress, timeAgo } from "../lib/format.js";
import { emptyState, errorState, skeletonTable, spinner, toast } from "../lib/ui.js";

const AUTO_REFRESH_MS = 30_000;
const MAX_LISTED_SIGNALS = 50;
/*
 * حالات الاتصال المعروضة في اللوحة. لا نخمّن: كل حالة مشتقة من استجابة
 * الخادم أو من حجب المتصفح نفسه (mixed content).
 */
/* رموز تعني أن الطلب رُفض بسبب الهوية/الصلاحية، لا بسبب الشبكة. */
const AUTH_ERROR_STATUSES = [401, 403];

const CONNECTION = {
  checking: { label: "جارٍ التحقق", tone: "is-muted" },
  connected: { label: "متصل", tone: "is-ok" },
  degraded: { label: "متصل · قاعدة البيانات غير جاهزة", tone: "is-warn" },
  auth_error: { label: "خطأ مصادقة", tone: "is-bad" },
  blocked: { label: "محجوب (mixed content)", tone: "is-bad" },
  offline: { label: "غير متصل", tone: "is-bad" },
};
const CONFIDENCE_LABELS = { LOW: "منخفضة", MEDIUM: "متوسطة", HIGH: "عالية" };
const RUN_LABELS = {
  OK: "ناجح",
  PARTIAL: "جزئي",
  FAILED: "فاشل",
  IDLE: "خامل",
  SKIPPED_OVERLAP: "متخطّى (تداخل)",
  STOPPED: "متوقف",
};

export function render(root) {
  const controller = new AbortController();
  const auth = new AuthClient();
  const state = {
    signals: [],
    watchlist: [],
    watchLimit: 25,
    health: null,
    meta: null,
    conn: { status: "checking", detail: "" },
    filter: { direction: "all", status: "all" },
    open: new Set(),
    loaded: false,
    busy: false,
    lastLoadedAt: 0,
  };
  let autoTimer = null;
  let leaving = false;
  let client = null;

  root.innerHTML = `
    <section class="page-head zero-head">
      <div>
        <span class="eyebrow">TON ZERO · وكيل ورقي بالكامل</span>
        <h1>لوحة الوكيل</h1>
        <p class="lede">
          إشارات خمس استراتيجيات على عملات TON من قائمة متابعتك، مع أسباب الدخول وشروط الإبطال
          وأحجام مراكز تجريبية. الوكيل لا يملك محفظة ولا يوقّع ولا ينفّذ أي صفقة حقيقية.
        </p>
      </div>
      <div class="zero-head-badges">
        <span class="zero-badge is-paper">Paper only</span>
        <span class="zero-badge is-muted">تنفيذ حقيقي معطّل</span>
      </div>
    </section>
    <div id="zero-body"></div>
  `;

  const body = root.querySelector("#zero-body");
  const signalInput = (id) => root.querySelector(id);

  /* ------------------------------- الحالات ------------------------------- */

  function showState(html) {
    body.innerHTML = html;
  }

  function showSetup() {
    showState(`
      <section class="panel zero-setup">
        <div class="zero-setup-icon" aria-hidden="true">◎</div>
        <h2>اربط اللوحة بخدمة TON ZERO</h2>
        <p class="lede">
          اللوحة واجهة فقط: تقرأ الإشارات من خدمة الـBackend المستقلة في <code class="mono">ton_zero/</code>،
          ولا تتصل بالمحفظة إطلاقًا.
        </p>
        <ol class="zero-steps">
          <li><strong>العنوان:</strong> اضبط <code class="mono">${API_BASE_ENV}</code> على أصل خدمة TON ZERO
            (مثال: <code class="mono" dir="ltr">https://zero.example.com</code>) وقت البناء.</li>
          <li><strong>السماح بالمصدر:</strong> أضف أصل هذه الواجهة إلى
            <code class="mono">TON_ZERO_ALLOWED_ORIGINS</code> على الخادم.</li>
          <li><strong>الجلسة:</strong> تُصدر بعد تسجيل الدخول (بريد/كلمة مرور أو Google) في كوكي
            <code class="mono">HttpOnly</code>، ولا يلمسها JavaScript.</li>
        </ol>
        <p class="muted small">
          لا تُخزَّن أي أسرار أو مفاتيح في هذه الواجهة، ولا يوجد أي مسار لتنفيذ صفقة حقيقية.
        </p>
        <button class="btn btn-ghost" type="button" data-zero-retry>أعد المحاولة</button>
      </section>
    `);
  }

  function showFatal(message) {
    showState(`<section class="panel zero-setup">${errorState(escapeHtml(message))}
      <button class="btn btn-ghost" type="button" data-zero-retry>إعادة المحاولة</button>
    </section>`);
  }

  /*
   * الحالة الوحيدة التي لا يمكن إصلاحها من الواجهة: صفحة https تريد استدعاء
   * خدمة http. المتصفح يحجبها، لذا نشرح السبب والحل بدل رسالة "تعذر الاتصال".
   */
  function showBlocked() {
    state.conn = { status: "blocked", detail: client.baseUrl };
    showState(`
      <section class="panel zero-setup zero-blocked">
        <div class="zero-setup-icon" aria-hidden="true">⚠</div>
        <h2>المتصفح يحجب الاتصال بالخدمة</h2>
        <p class="lede">
          هذه الصفحة تعمل على <code class="mono" dir="ltr">https://</code> والخدمة المضبوطة
          <code class="mono" dir="ltr">${escapeHtml(client.baseUrl)}</code> تعمل على
          <code class="mono" dir="ltr">http://</code>، فيمنع المتصفح الطلب قبل وصوله إلى الشبكة
          (mixed content). هذا قيد أمني في المتصفح، ولا يجوز تجاوزه بإلغاء تحقق الشهادة.
        </p>
        <ol class="zero-steps">
          <li><strong>الحل المفضل:</strong> وفّر HTTPS للخدمة (نطاق + شهادة على Enzonic)،
            ثم اضبط <code class="mono">${API_BASE_ENV}</code> على عنوان <code class="mono" dir="ltr">https://…</code>.</li>
          <li><strong>أو:</strong> اترك <code class="mono">${API_BASE_ENV}</code> مساراً على نفس الأصل
            (<code class="mono" dir="ltr">/tz-api</code>) مع وكيل Netlify المضبوط في <code class="mono">netlify.toml</code>،
            فيبقى الطلب على https://market-tasks.com.</li>
        </ol>
        <p class="muted small">
          لم يُخفَّف أي تحقق: CORS وCSRF والمصادقة على الخادم كما هي، والتداول الورقي فقط.
        </p>
        <button class="btn btn-ghost" type="button" data-zero-retry>أعد المحاولة</button>
      </section>
    `);
  }

  /* ------------------------------- الهيكل -------------------------------- */

  function paintDashboard() {
    body.innerHTML = `
      <section class="zero-account" id="zero-account">
        <div class="zero-account-id">
          <span class="zero-badge is-muted">الحساب</span>
          <strong dir="auto" id="zero-account-email"></strong>
        </div>
        <div class="zero-account-actions">
          <span class="zero-badge is-muted" id="zero-conn" role="status" aria-live="polite">جارٍ التحقق</span>
          <button class="btn btn-ghost btn-sm" type="button" data-zero-logout>تسجيل الخروج</button>
        </div>
      </section>

      <section class="zero-kpis" id="zero-kpis" aria-label="حالة الوكيل"></section>

      <section class="zero-strategies" id="zero-strategies-panel" aria-label="استراتيجيات الوكيل"></section>

      <section class="zero-toolbar">
        <div class="zero-chips" role="group" aria-label="تصفية الإشارات">
          ${chip("direction", "all", "الكل")}
          ${chip("direction", "buy", "شراء")}
          ${chip("direction", "sell", "بيع")}
          <span class="zero-divider" aria-hidden="true"></span>
          ${chip("status", "all", "كل الحالات")}
          ${chip("status", "ACTIVE", "نشطة")}
          ${chip("status", "EXPIRED", "منتهية")}
        </div>
        <div class="zero-toolbar-actions">
          <label class="zero-auto">
            <input type="checkbox" id="zero-auto" />
            <span>تحديث تلقائي</span>
          </label>
          <button class="btn btn-ghost btn-sm" type="button" data-zero-reload>تحديث</button>
          <button class="btn btn-primary btn-sm" type="button" data-zero-refresh>توليد إشارات الآن</button>
        </div>
      </section>

      <div class="zero-grid">
        <section class="panel zero-panel">
          <div class="panel-head">
            <div>
              <h2>إشارات الوكيل</h2>
              <p class="muted small" id="zero-signal-meta">جارٍ التحميل…</p>
            </div>
            <span class="zero-badge is-muted" id="zero-strategies"></span>
          </div>
          <div id="zero-signal-list" class="zero-signal-list" aria-live="polite">
            ${skeletonTable(3, 3)}
          </div>
          <footer class="panel-foot" id="zero-signal-foot"></footer>
        </section>

        <aside class="panel zero-panel">
          <div class="panel-head">
            <div>
              <h2>قائمة متابعة الوكيل</h2>
              <p class="muted small">محفوظة في قاعدة الخادم لحسابك</p>
            </div>
            <span class="zero-badge is-muted" id="zero-watch-count"></span>
          </div>
          <form class="zero-add" id="zero-watch-form" autocomplete="off">
            <label class="sr-only" for="zero-watch-address">عنوان عملة TON</label>
            <input class="zero-input mono" id="zero-watch-address" name="address" dir="ltr"
              placeholder="EQ… / UQ… / 0:…" spellcheck="false" required />
            <button class="btn btn-primary" type="submit" id="zero-watch-submit">إضافة</button>
          </form>
          <div id="zero-watch-list" class="zero-watch-list"></div>
          <footer class="panel-foot" id="zero-watch-foot"></footer>
        </aside>
      </div>
    `;
  }

  /* -------------------------------- البيانات ------------------------------ */

  /*
   * يقرأ الجاهزية (/api/v1/health): قاعدة البيانات، الاستراتيجيات، الإشارات،
   * والمجدول. إن كانت قاعدة البيانات غير جاهزة يعيد الخادم 503 مع data،
   * فنعرضها كحالة تحذير لا كخطأ شبكة.
   */
  async function loadHealth() {
    state.conn = { status: "checking", detail: "" };
    try {
      state.health = await client.readiness({ signal: controller.signal });
      const healthData = state.health?.data || state.health || {};
      state.conn = {
        status: healthData?.database?.ok ? "connected" : "degraded",
        detail: "",
      };
    } catch (error) {
      if (controller.signal.aborted) return;
      state.health = error?.data || null;
      state.conn = connectionFailure(error);
    }
    paintKpis();
    paintConnection();
    paintStrategyBadge();
  }

  /* يحوّل خطأ الطلب إلى حالة اتصال معروضة بدل تخمين. */
  function connectionFailure(error) {
    if (mixedContentBlocked(client.baseUrl)) return { status: "blocked", detail: client.baseUrl };
    const status = Number(error?.status) || 0;
    if (AUTH_ERROR_STATUSES.includes(status)) {
      return { status: "auth_error", detail: String(error?.code || "") };
    }
    if (status === 503 && error?.data) return { status: "degraded", detail: "database" };
    return { status: "offline", detail: String(error?.code || "unreachable") };
  }

  async function loadMeta() {
    try {
      state.meta = await client.meta({ signal: controller.signal });
      const limit = state.meta?.watchlist?.limit;
      if (Number(limit) > 0) state.watchLimit = Number(limit);
      paintStrategyBadge();
      paintStrategies();
    } catch {
      state.meta = null;
    }
  }

  async function loadData({ refresh = false } = {}) {
    if (state.busy) return;
    state.busy = true;
    setToolbarBusy(true);
    try {
      const result = await client.listSignals({
        limit: MAX_LISTED_SIGNALS,
        refresh,
        signal: controller.signal,
      });
      const watch = await client.watchlist({ signal: controller.signal });
      state.signals = result.items;
      state.watchlist = Array.isArray(watch?.items) ? watch.items : [];
      if (Number(watch?.limit) > 0) state.watchLimit = Number(watch.limit);
      state.loaded = true;
      state.lastLoadedAt = Date.now();
      paintAll();

      if (result.refresh) {
        const summary = result.refresh;
        const created = Number(summary.created_count) || 0;
        const errors = Array.isArray(summary.errors) ? summary.errors.length : 0;
        toast(
          `تم فحص ${Number(summary.tokens_scanned) || 0} عملة · ${created} إشارة جديدة` +
            `${errors ? ` · ${errors} خطأ` : ""}`,
          created > 0 ? "success" : "info",
        );
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      /* 401 يعني انتهاء الجلسة فقط إذا كان رمزه أحد رموز الجلسة. */
      if (isSessionEnded(error) && !client?.skipAuth) {
        redirectToLogin();
        return;
      }
      state.conn = connectionFailure(error);
      paintConnection();
      if (state.loaded) toast(error?.message || "تعذر تحديث الإشارات.", "error");
      else showFatal(error?.message || "تعذر الاتصال بخدمة TON ZERO.");
    } finally {
      state.busy = false;
      setToolbarBusy(false);
    }
  }

  function setToolbarBusy(busy) {
    for (const button of root.querySelectorAll("[data-zero-refresh], [data-zero-reload]")) {
      button.disabled = busy;
      if (busy) button.setAttribute("aria-busy", "true");
      else button.removeAttribute("aria-busy");
    }
  }

  /* --------------------------------- الرسم -------------------------------- */

  function paintAll() {
    paintAccount();
    paintConnection();
    paintKpis();
    paintStrategies();
    paintSignals();
    paintWatchlist();
  }

  function paintConnection() {
    const host = signalInput("#zero-conn");
    if (!host) return;
    const entry = CONNECTION[state.conn.status] || CONNECTION.checking;
    host.textContent = entry.label;
    host.className = `zero-badge ${entry.tone}`;
    host.dataset.state = state.conn.status;
    host.title = state.conn.detail ? String(state.conn.detail) : entry.label;
  }

  /*
   * قائمة الاستراتيجيات من /api/v1/meta (كتالوج الخادم). تُعرض كوسوم تحمل
   * المعرّف والإصدار فقط؛ لا أسماء ولا معاملات داخلية ولا أي قيمة حسابية.
   */
  function paintStrategies() {
    const host = signalInput("#zero-strategies-panel");
    if (!host) return;
    const catalog = Array.isArray(state.meta?.strategies) ? state.meta.strategies : [];
    if (!catalog.length) {
      host.innerHTML = "";
      host.hidden = true;
      return;
    }
    host.hidden = false;
    host.innerHTML = `
      <span class="zero-strategies-label">الاستراتيجيات النشطة</span>
      <ul class="zero-strategies-list">${catalog
        .map(
          (item) => `<li class="zero-strategy" title="${escapeHtml(
            String(item.description || item.id || ""),
          )}">
            <strong>${escapeHtml(String(item.label || item.id || "—"))}</strong>
            <span class="mono tiny" dir="ltr">${escapeHtml(
              String(item.id || "") + (item.version ? ` v${item.version}` : ""),
            )}</span>
          </li>`,
        )
        .join("")}</ul>
    `;
  }

  function paintAccount() {
    const host = signalInput("#zero-account-email");
    if (host) host.textContent = String(client.user?.email || "");
  }

  function paintKpis() {
    const host = signalInput("#zero-kpis");
    if (!host) return;
    const summary = summarizeSignals(state.signals);
    const rawHealth = state.health || {};
    const health = rawHealth.data || rawHealth;
    const meta = rawHealth.meta || state.meta || {};
    const lastRun = health?.scheduler?.last_run || null;
    const serviceValue = meta?.version ? `v${meta.version}` : (health?.version ? `v${health.version}` : "غير متاحة");
    const serviceTone = health ? "is-ok" : "is-bad";
    const database = health?.database || null;
    const databaseValue = !database ? "غير معروفة" : database.ok ? "جاهزة" : "غير جاهزة";
    const databaseTone = !database ? "is-bad" : database.ok ? "is-ok" : "is-bad";
    const databaseHint = database
      ? `${database.ok ? "SQLite متصلة" : "قاعدة البيانات لا تستجيب"} · مخطط v${database.schema_version ?? "—"}`
      : "تعذر قراءة حالة قاعدة البيانات";
    const strategyCount = state.meta?.strategies?.length || health?.strategies?.count || 0;
    const runValue = lastRun ? RUN_LABELS[lastRun.status] || lastRun.status : "لم يعمل بعد";
    const runHint = lastRun
      ? `${timeAgo(lastRun.finished_at)} · ${Number(lastRun.tokens_scanned) || 0} عملة`
      : "المجدول المستقل لم ينفّذ أي مسح بعد";

    host.innerHTML = [
      kpi({
        label: "الخدمة",
        value: serviceValue,
        hint: health ? `${meta?.trading_mode || health?.trading_mode || "paper"} · تنفيذ حقيقي معطّل` : "تعذر قراءة /health",
        tone: serviceTone,
      }),
      kpi({
        label: "قاعدة البيانات",
        value: databaseValue,
        hint: databaseHint,
        tone: databaseTone,
      }),
      kpi({
        label: "الاستراتيجيات",
        value: strategyCount ? String(strategyCount) : "—",
        hint: health?.signals?.ttl_seconds
          ? `صلاحية الإشارة ${Math.round(health.signals.ttl_seconds / 60)} دقيقة`
          : "كتالوج الاستراتيجيات من الخادم",
        tone: strategyCount ? "is-ok" : "is-warn",
      }),
      kpi({
        label: "آخر تشغيل للمجدول",
        value: runValue,
        hint: runHint,
        tone: lastRun ? (lastRun.status === "OK" ? "is-ok" : "is-warn") : "is-warn",
      }),
      kpi({
        label: "إشارات نشطة",
        value: String(summary.active),
        hint: `${summary.total} إشارة محمّلة · ${summary.buys} شراء · ${summary.sells} بيع`,
        tone: summary.active > 0 ? "is-ok" : "",
      }),
      kpi({
        label: "قائمة المتابعة",
        value: `${state.watchlist.length}/${state.watchLimit}`,
        hint: "عملات يراقبها الوكيل على الخادم",
        tone: "",
      }),
    ].join("");
  }

  function paintStrategyBadge() {
    const host = signalInput("#zero-strategies");
    if (!host) return;
    const catalog = state.meta?.strategies || [];
    const count = catalog.length || state.health?.strategies?.count || 0;
    host.textContent = count ? `${count} استراتيجيات` : "";
    host.title = catalog.map((item) => item.label || item.id).join(" · ");
  }

  function paintSignals() {
    const host = signalInput("#zero-signal-list");
    const meta = signalInput("#zero-signal-meta");
    const foot = signalInput("#zero-signal-foot");
    if (!host) return;

    const summary = summarizeSignals(state.signals);
    const ttl = state.health?.signals?.ttl_seconds;
    if (meta) {
      meta.textContent = summary.total
        ? `${summary.active} نشطة · ${summary.expired} منتهية${ttl ? ` · صلاحية الإشارة ${Math.round(ttl / 60)} د` : ""}`
        : "لا إشارات لهذا الحساب بعد";
    }

    const visible = state.signals.filter((item) => {
      if (state.filter.direction !== "all" && item.direction !== state.filter.direction) return false;
      if (state.filter.status !== "all" && item.status !== state.filter.status) return false;
      return true;
    });

    if (!visible.length) {
      host.innerHTML = state.signals.length
        ? emptyState({
            icon: "⌕",
            title: "لا إشارات مطابقة للمرشّح",
            hint: "غيّر المرشّح أو أعد التوليد ببيانات حديثة.",
          })
        : emptyState({
            icon: "◎",
            title: "لا إشارات بعد",
            hint: state.watchlist.length
              ? "الاستراتيجيات تحتاج ثلاث ملاحظات سوق على الأقل لكل عملة. أعد التوليد بعد قليل، أو انتظر دورة المجدول."
              : "أضف عملة إلى قائمة متابعة الوكيل أولًا، ثم اطلب التوليد الفوري.",
            action: state.watchlist.length
              ? `<button class="btn btn-primary" type="button" data-zero-refresh>توليد الآن</button>`
              : `<a class="btn btn-primary" href="#/explore">استكشاف العملات</a>`,
          });
    } else {
      host.innerHTML = visible.map((signal) => signalCard(signal, state.open)).join("");
    }

    if (foot) {
      foot.innerHTML = state.lastLoadedAt
        ? `<span>آخر تحديث ${new Date(state.lastLoadedAt).toLocaleTimeString("ar", {
            hour: "2-digit",
            minute: "2-digit",
          })}</span><span class="muted small">الإشارات تُحسب على الخادم؛ قوة الإشارة ليست احتمال ربح.</span>`
        : "";
    }
  }

  function paintWatchlist() {
    const host = signalInput("#zero-watch-list");
    const count = signalInput("#zero-watch-count");
    const foot = signalInput("#zero-watch-foot");
    if (!host) return;

    if (count) count.textContent = `${state.watchlist.length}/${state.watchLimit}`;

    if (!state.watchlist.length) {
      host.innerHTML = emptyState({
        icon: "★",
        title: "قائمة متابعة الوكيل فارغة",
        hint: "أضف عنوان Jetton ليبدأ الوكيل بتوليد إشارات ورقية لهذه العملة.",
      });
    } else {
      host.innerHTML = `<ul class="zero-watch-items">${state.watchlist
        .map((item) => watchItem(item))
        .join("")}</ul>`;
    }

    if (foot) {
      foot.textContent = `حد القائمة ${state.watchLimit} عملة · إضافة عملة تتحقق من وجود زوج GRAM على الخادم.`;
    }
  }

  /* -------------------------------- الأحداث ------------------------------- */

  const onClick = (event) => {
    const retry = event.target.closest("[data-zero-retry]");
    if (retry) {
      boot();
      return;
    }

    const chip = event.target.closest("[data-zero-filter]");
    if (chip) {
      const group = chip.dataset.zeroFilter;
      if (state.filter[group] === chip.dataset.value) return;
      state.filter[group] = chip.dataset.value;
      paintChips();
      paintSignals();
      return;
    }

    if (event.target.closest("[data-zero-refresh]")) {
      loadData({ refresh: true });
      return;
    }

    if (event.target.closest("[data-zero-reload]")) {
      loadData();
      return;
    }

    if (event.target.closest("[data-zero-logout]")) {
      logout();
      return;
    }

    const remove = event.target.closest("[data-zero-remove]");
    if (remove) {
      removeWatch(remove.dataset.zeroRemove);
      return;
    }

    const summary = event.target.closest("summary");
    if (summary?.parentElement?.classList.contains("zero-details")) {
      const details = summary.parentElement;
      const id = details.closest("[data-signal-id]")?.dataset.signalId;
      if (!id) return;
      requestAnimationFrame(() => {
        if (details.open) state.open.add(id);
        else state.open.delete(id);
      });
    }
  };

  const onSubmit = (event) => {
    if (event.target.id !== "zero-watch-form") return;
    event.preventDefault();
    const input = root.querySelector("#zero-watch-address");
    addWatch(input?.value || "", event.target.querySelector("#zero-watch-submit"));
  };

  const onChange = (event) => {
    if (event.target.id !== "zero-auto") return;
    if (event.target.checked) startAutoRefresh();
    else stopAutoRefresh();
  };

  root.addEventListener("click", onClick);
  root.addEventListener("submit", onSubmit);
  root.addEventListener("change", onChange);

  async function addWatch(address, button) {
    const value = String(address || "").trim();
    if (!value) {
      toast("أدخل عنوان عملة TON.", "error");
      return;
    }
    if (button) button.disabled = true;
    try {
      const result = await client.addWatch(value);
      if (result?.created === false) {
        toast("العملة موجودة بالفعل في قائمة متابعة الوكيل.", "info");
      } else {
        toast(`أُضيفت ${result?.item?.symbol || "العملة"} إلى قائمة المتابعة.`, "success");
      }
      const input = root.querySelector("#zero-watch-address");
      if (input) input.value = "";
      await loadData();
    } catch (error) {
      if (isSessionEnded(error) && !client?.skipAuth) {
        redirectToLogin();
        return;
      }
      toast(error?.message || "تعذر إضافة العملة.", "error");
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function removeWatch(address) {
    try {
      await client.removeWatch(address);
      toast("أُزيلت العملة من قائمة متابعة الوكيل.", "info", 2400);
      await loadData();
    } catch (error) {
      if (isSessionEnded(error) && !client?.skipAuth) {
        redirectToLogin();
        return;
      }
      toast(error?.message || "تعذر إزالة العملة.", "error");
    }
  }

  async function logout() {
    const button = root.querySelector("[data-zero-logout]");
    if (button) button.disabled = true;
    try {
      /* client.csrf جاء من /auth/me؛ الكوكي غير قابل للقراءة من أصل آخر. */
      await auth.logout({ csrf: client.csrf });
      toast("تم تسجيل الخروج.", "info", 2600);
      window.location.hash = "#/login";
    } catch (error) {
      if (isSessionEnded(error) && !client?.skipAuth) {
        redirectToLogin();
        return;
      }
      if (button) button.disabled = false;
      toast(error?.message || "تعذر تسجيل الخروج.", "error");
    }
  }

  /*
   * انتهاء الجلسة أثناء الاستخدام: تحويل إلى الدخول مع إبقاء الوجهة (/zero)
   * في ?next=. غير ذلك من أخطاء 401 يُعرض كما هو ولا يُحوّل تلقائيًا.
   */
  function redirectToLogin() {
    if (leaving) return;
    leaving = true;
    stopAutoRefresh();
    controller.abort();
    const next = encodeURIComponent("/zero");
    window.location.hash = `#/login?next=${next}`;
  }

  function startAutoRefresh() {
    stopAutoRefresh();
    autoTimer = setInterval(() => {
      if (document.visibilityState === "hidden" || state.busy) return;
      loadData();
    }, AUTO_REFRESH_MS);
  }

  function stopAutoRefresh() {
    if (autoTimer !== null) {
      clearInterval(autoTimer);
      autoTimer = null;
    }
  }

  function paintChips() {
    for (const chipEl of root.querySelectorAll("[data-zero-filter]")) {
      const active = state.filter[chipEl.dataset.zeroFilter] === chipEl.dataset.value;
      chipEl.classList.toggle("is-active", active);
      chipEl.setAttribute("aria-pressed", String(active));
    }
  }

  /* -------------------------------- التشغيل ------------------------------- */

  async function boot() {
    state.loaded = false;
    
    /* التحقق من وجود محفظة TonConnect متصلة لتجاوز متطلب الجلسة. */
    const tonConnectWallet = currentWallet();
    const hasTonConnect = Boolean(tonConnectWallet.address);
    
    client = new ZeroClient({ skipAuth: hasTonConnect });
    
    if (!client.configured) {
      showSetup();
      return;
    }
    /* صفحة https + خدمة http: لا فائدة من محاولة الطلب، المتصفح يحجبه. */
    if (mixedContentBlocked(client.baseUrl)) {
      showBlocked();
      return;
    }
    
    if (hasTonConnect) {
      /* محفظة TonConnect متصلة: تجاوز التحقق من الجلسة والسماح بالوصول. */
      paintDashboard();
      paintChips();
      await Promise.all([loadHealth(), loadMeta()]);
      await loadData();
      return;
    }
    
    body.innerHTML = spinner("جارٍ التحقق من الجلسة…");
    try {
      await client.refreshSession({ signal: controller.signal });
    } catch (error) {
      if (controller.signal.aborted) return;
      if (isSessionEnded(error) && !client?.skipAuth) {
        redirectToLogin();
        return;
      }
      state.conn = connectionFailure(error);
      showFatal(error?.message || "تعذر الاتصال بخدمة TON ZERO.");
      return;
    }

    paintDashboard();
    paintChips();
    await Promise.all([loadHealth(), loadMeta()]);
    await loadData();
  }

  boot();

  return () => {
    controller.abort();
    stopAutoRefresh();
    root.removeEventListener("click", onClick);
    root.removeEventListener("submit", onSubmit);
    root.removeEventListener("change", onChange);
  };
}

/* ------------------------------- مكوّنات -------------------------------- */

function chip(group, value, label) {
  /* paintChips() يضبط الحالة الفعلية بعد الرسم اعتمادًا على state.filter. */
  const active = value === "all";
  return `<button class="zero-chip${active ? " is-active" : ""}" type="button"
    data-zero-filter="${group}" data-value="${value}" aria-pressed="${active}">${label}</button>`;
}

function kpi({ label, value, hint, tone = "" }) {
  return `<article class="zero-kpi ${tone}">
    <span class="zero-kpi-label">${escapeHtml(label)}</span>
    <strong class="zero-kpi-value">${escapeHtml(value)}</strong>
    <span class="zero-kpi-hint">${escapeHtml(hint)}</span>
  </article>`;
}

function metric(label, value, { ltr = true } = {}) {
  return `<div class="zero-metric">
    <dt>${escapeHtml(label)}</dt>
    <dd class="mono"${ltr ? ' dir="ltr"' : ""}>${value}</dd>
  </div>`;
}

function signalCard(signal, open) {
  const expired = signal.status === "EXPIRED";
  const isBuy = signal.direction === "buy";
  const isSell = signal.direction === "sell";
  const directionLabel = isBuy ? "شراء" : isSell ? "بيع" : "—";
  const conf = CONFIDENCE_LABELS[signal.confidence] || signal.confidence;
  const openAttr = open.has(signal.signalId) ? " open" : "";
  const sourceUrl = signal.sourceUrl.startsWith("https://") ? signal.sourceUrl : "";
  const expiry = expiryLabel(signal);

  return `<article class="zero-signal ${isBuy ? "is-buy" : isSell ? "is-sell" : ""}${expired ? " is-expired" : ""}"
    data-signal-id="${escapeHtml(signal.signalId)}">
    <header class="zero-signal-head">
      <div class="zero-symbol">
        <strong dir="ltr">$${escapeHtml(signal.symbol || "—")}</strong>
        <span class="mono tiny" dir="ltr">${escapeHtml(shortAddress(signal.address, 5, 5))}</span>
      </div>
      <div class="zero-badges">
        <span class="zero-badge ${isBuy ? "is-buy" : isSell ? "is-sell" : "is-muted"}">${directionLabel}</span>
        <span class="zero-badge">${escapeHtml(signal.strategyLabel || signal.strategyId)}</span>
        <span class="zero-badge is-conf-${escapeHtml(signal.confidence.toLowerCase())}">ثقة ${escapeHtml(conf)}</span>
        <span class="zero-badge">مخاطر ${signal.riskScore === null ? "—" : escapeHtml(String(signal.riskScore))}</span>
        ${expired ? `<span class="zero-badge is-muted">منتهية</span>` : ""}
      </div>
      <div class="zero-strength" aria-label="قوة الإشارة ${Math.round(signal.strength)} من 100">
        <span class="zero-strength-bar"><i style="width:${signal.strength}%"></i></span>
        <b class="mono" dir="ltr">${Math.round(signal.strength)}</b>
      </div>
    </header>

    <dl class="zero-metrics">
      ${metric("السعر", fmtUsd(signal.priceUsd))}
      ${metric("السيولة", fmtUsd(signal.liquidityUsd, { compact: true }))}
      ${metric("حجم 24 ساعة", fmtUsd(signal.volume24hUsd, { compact: true }))}
      ${metric("وقف الخسارة", `${fmtUsd(signal.stopLossUsd)} <em class="zero-tag">نموذجي</em>`)}
      ${metric("هدف الربح", `${fmtUsd(signal.takeProfitUsd)} <em class="zero-tag">نموذجي</em>`)}
      ${metric(
        "حجم المركز",
        signal.sizeUsd === null
          ? "—"
          : `${fmtUsd(signal.sizeUsd)}${signal.sizeActionable ? "" : ` <em class="zero-tag">غير قابل للتنفيذ</em>`}`,
      )}
    </dl>

    <details class="zero-details"${openAttr}>
      <summary>الأسباب والشروط والتحذيرات</summary>
      <div class="zero-details-body">
        <section>
          <h4>شروط الدخول</h4>
          ${bulletList(signal.entries)}
        </section>
        <section>
          <h4>شروط الإبطال</h4>
          ${bulletList(signal.invalidations)}
        </section>
        <section>
          <h4>تحذيرات</h4>
          ${bulletList(signal.warnings)}
        </section>
      </div>
    </details>

    <footer class="zero-signal-foot">
      <span>${escapeHtml(expiry)} · أُنشئت ${escapeHtml(timeAgo(signal.generatedAt))}</span>
      <span class="zero-foot-links">
        ${sourceUrl ? `<a class="link small" href="${escapeHtml(sourceUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(signal.source || "المصدر")}</a>` : ""}
        <a class="link small" href="#/token/${encodeURIComponent(signal.address)}">تحليل العملة</a>
      </span>
    </footer>
  </article>`;
}

function watchItem(item) {
  const address = String(item.token_address || "");
  const symbol = item.symbol ? `$${item.symbol}` : shortAddress(address, 6, 6);
  return `<li class="zero-watch-item">
    <div class="zero-watch-main">
      <a class="zero-watch-symbol" href="#/token/${encodeURIComponent(address)}" dir="auto">${escapeHtml(symbol)}</a>
      <span class="mono tiny muted" dir="ltr">${escapeHtml(shortAddress(address, 6, 6))}</span>
      ${item.name ? `<span class="zero-watch-name">${escapeHtml(item.name)}</span>` : ""}
    </div>
    <div class="zero-watch-actions">
      <span class="tiny muted">${escapeHtml(timeAgo(item.added_at))}</span>
      <button class="btn-icon" type="button" data-zero-remove="${escapeHtml(address)}"
        aria-label="إزالة من قائمة متابعة الوكيل" title="إزالة">×</button>
    </div>
  </li>`;
}

function bulletList(items) {
  const list = (Array.isArray(items) ? items : []).filter(Boolean);
  if (!list.length) return `<p class="muted small">لا يوجد.</p>`;
  return `<ul class="zero-list">${list.map((text) => `<li>${escapeHtml(text)}</li>`).join("")}</ul>`;
}

function expiryLabel(signal) {
  if (signal.status !== "ACTIVE") return "منتهية الصلاحية";
  const left = Math.max(0, (signal.expiresAt || 0) - Math.floor(Date.now() / 1000));
  if (left <= 0) return "انتهت الآن";
  if (left < 60) return `تنتهي خلال ${left} ثانية`;
  if (left < 3600) return `تنتهي خلال ${Math.round(left / 60)} دقيقة`;
  return `تنتهي خلال ${Math.round(left / 3600)} ساعة`;
}
