/* الصفحة الرئيسية: ملخص السوق، العملات الرائجة، ومختصر المتابعة. */

import { gecko } from "../lib/api.js";
import { store } from "../lib/store.js";
import { bindTokenInteractions, tokensTable } from "../lib/components.js";
import { emptyState, skeletonTable, toast } from "../lib/ui.js";
import { bindQuickBuy, quickBarHtml } from "../lib/quick-buy.js";
import { escapeHtml, fmtPct, fmtUsd, pctClass } from "../lib/format.js";

function summarySkeleton() {
  return `<div class="summary-grid">
    ${Array.from({ length: 4 }, () => `<div class="summary-card"><span class="skeleton skeleton-line"></span><span class="skeleton skeleton-line short"></span></div>`).join("")}
  </div>`;
}

function summaryCard({ label, value, hint = "", tone = "" }) {
  return `<article class="summary-card">
    <span class="summary-label">${escapeHtml(label)}</span>
    <strong class="summary-value mono ${tone}">${value}</strong>
    <span class="summary-hint">${hint}</span>
  </article>`;
}

export function render(root, { query } = {}) {
  const controller = new AbortController();
  root.innerHTML = `
    <section class="hero">
      <div class="hero-copy">
        <span class="eyebrow">منصة TON للتحليل والتداول</span>
        <h1>اكتشف عملات GRAM، حلّل الشموع، وتابع محفظتك من المتصفح.</h1>
        <p class="lede">أسعار وأزواج مباشرة من DexScreener، شموع من GeckoTerminal، ومؤشرات فنية احترافية — دون أي اعتماد على بوت Telegram.</p>
        <form class="search-bar" id="market-search" role="search">
          <label class="sr-only" for="market-search-input">ابحث عن عملة على شبكة TON</label>
          <input id="market-search-input" name="q" type="search" autocomplete="off" spellcheck="false"
            placeholder="ابحث بالاسم أو الرمز أو عنوان العقد…" value="${escapeHtml(query || "")}" />
          <button class="btn btn-primary" type="submit">بحث</button>
        </form>
        <div class="hero-actions">
          <a class="btn btn-primary" href="#/explore">استكشف العملات</a>
          <a class="btn btn-ghost" href="#/watchlist">قائمة المتابعة</a>
        </div>
        <p class="fine-print">شبكة TON فقط · لا نطلب العبارة السرية · التداول الحقيقي يظهر بوضوح عند تعطيله.</p>
      </div>
      <aside class="panel market-panel" aria-label="ملخص السوق">
        <header class="panel-head">
          <h2>ملخص السوق</h2>
          <span class="tag" id="summary-source">GeckoTerminal</span>
        </header>
        <div id="market-summary" aria-live="polite">${summarySkeleton()}</div>
        <footer class="panel-foot" id="summary-updated">جارٍ تحميل بيانات GRAM…</footer>
      </aside>
    </section>

    ${quickBarHtml()}

    <section class="section" aria-labelledby="trending-title">
      <header class="section-head">
        <div>
          <h2 id="trending-title">عملات رائجة الآن</h2>
          <p class="muted">أعلى المجمعات نشاطاً على TON خلال 24 ساعة.</p>
        </div>
        <a class="link" href="#/explore">عرض الكل ←</a>
      </header>
      <div id="trending">${skeletonTable(6, 6)}</div>
    </section>

    <section class="section grid-2">
      <article class="panel" aria-labelledby="watch-preview-title">
        <header class="panel-head">
          <h2 id="watch-preview-title">قائمة المتابعة</h2>
          <a class="link" href="#/watchlist">إدارة</a>
        </header>
        <div id="watch-preview" class="mini-list"></div>
      </article>
      <article class="panel" aria-labelledby="recent-title">
        <header class="panel-head">
          <h2 id="recent-title">آخر ما فتحت</h2>
        </header>
        <div id="recent-list" class="mini-list"></div>
      </article>
    </section>
  `;

  const summaryEl = root.querySelector("#market-summary");
  const sourceEl = root.querySelector("#summary-source");
  const updatedEl = root.querySelector("#summary-updated");
  const trendingEl = root.querySelector("#trending");
  const watchEl = root.querySelector("#watch-preview");
  const recentEl = root.querySelector("#recent-list");

  root.querySelector("#market-search").addEventListener("submit", (event) => {
    event.preventDefault();
    const value = new FormData(event.currentTarget).get("q")?.toString().trim() || "";
    if (value.length < 2) {
      toast("أدخل حرفين على الأقل للبحث.", "info", 2600);
      return;
    }
    window.location.hash = `#/explore?q=${encodeURIComponent(value)}`;
  });

  const unbind = bindTokenInteractions(root, {
    onChange: () => paintWatchPreview(),
  });
  const unbindQuick = bindQuickBuy(root);

  function paintWatchPreview() {
    const items = store.watchlist().slice(0, 5);
    if (!items.length) {
      watchEl.innerHTML = `<p class="muted small">لا توجد عملات في المتابعة بعد. افتح أي عملة واضغط النجمة لإضافتها.</p>`;
      return;
    }
    watchEl.innerHTML = items.map((item) => `
      <a class="mini-row" href="#/token/${encodeURIComponent(item.address)}">
        <span class="mini-symbol">${escapeHtml(item.symbol)}</span>
        <span class="mini-name">${escapeHtml(item.name)}</span>
        <span class="mini-action">تحليل</span>
      </a>`).join("");
  }

  function paintRecent() {
    const items = store.recent().slice(0, 5);
    if (!items.length) {
      recentEl.innerHTML = `<p class="muted small">لم تفتح أي عملة بعد. ابدأ من قائمة الاستكشاف أو البحث أعلاه.</p>`;
      return;
    }
    recentEl.innerHTML = items.map((item) => `
      <a class="mini-row" href="#/token/${encodeURIComponent(item.address)}">
        <span class="mini-symbol">${escapeHtml(item.symbol)}</span>
        <span class="mini-name">${escapeHtml(item.name)}</span>
        <span class="mini-action">فتح</span>
      </a>`).join("");
  }

  async function loadSummary() {
    try {
      const summary = await gecko.marketSummary({ signal: controller.signal });
      if (controller.signal.aborted) return;
      if (!summary) {
        summaryEl.innerHTML = emptyState({
          icon: "≈",
          title: "ملخص السوق غير متاح الآن",
          hint: "تعذر العثور على مجمع GRAM الرئيسي في رد GeckoTerminal.",
        });
        updatedEl.textContent = "لم تُحدَّث البيانات.";
        return;
      }
      summaryEl.innerHTML = `<div class="summary-grid">
        ${summaryCard({ label: "سعر GRAM", value: fmtUsd(summary.price), hint: escapeHtml(summary.source) })}
        ${summaryCard({
          label: "تغير GRAM / 24س",
          value: fmtPct(summary.change24h),
          hint: "مقارنة بـ 24 ساعة",
          tone: pctClass(summary.change24h),
        })}
        ${summaryCard({ label: "حجم 24س", value: fmtUsd(summary.volume24h, { compact: true }), hint: "أعلى مجمع GRAM" })}
        ${summaryCard({ label: "سيولة المجمع", value: fmtUsd(summary.liquidityUsd, { compact: true }), hint: "احتياطي بالدولار" })}
      </div>`;
      sourceEl.textContent = "GeckoTerminal · GRAM";
      updatedEl.textContent = `حُدّث ${new Date().toLocaleTimeString("ar", { hour: "2-digit", minute: "2-digit" })}`;
    } catch (error) {
      if (controller.signal.aborted) return;
      summaryEl.innerHTML = emptyState({
        icon: "!",
        title: "تعذر تحميل ملخص السوق",
        hint: escapeHtml(error?.message || "تحقق من الاتصال ثم أعد تحميل الصفحة."),
      });
      updatedEl.textContent = "فشل التحديث.";
    }
  }

  async function loadTrending() {
    try {
      const pools = await gecko.trendingTokens({ limit: 8, signal: controller.signal });
      if (controller.signal.aborted) return;
      if (!pools.length) {
        trendingEl.innerHTML = emptyState({
          icon: "◇",
          title: "لا توجد عملات رائجة حالياً",
          hint: "جرّب صفحة الاستكشاف للبحث المباشر عبر DexScreener.",
          action: `<a class="btn btn-ghost" href="#/explore">فتح الاستكشاف</a>`,
        });
        return;
      }
      trendingEl.innerHTML = tokensTable(pools.map((pool) => ({
        address: pool.baseTokenAddress,
        symbol: pool.baseSymbol,
        name: pool.name
          .replace(/\/\s*W?P?TON\b/gi, "/ GRAM")
          .replace(/\bW?P?TON\s*\//gi, "GRAM /"),
        pairAddress: pool.poolAddress,
        priceUsd: pool.priceUsd,
        priceNative: pool.priceNative,
        change24h: pool.change24h,
        volume24h: pool.volume24h,
        liquidityUsd: pool.liquidityUsd,
        logo: pool.logo,
      })));
    } catch (error) {
      if (controller.signal.aborted) return;
      trendingEl.innerHTML = emptyState({
        icon: "!",
        title: "تعذر تحميل العملات الرائجة",
        hint: escapeHtml(error?.message || "مزود البيانات لم يستجب."),
        action: `<button class="btn btn-ghost" type="button" id="retry-trending">إعادة المحاولة</button>`,
      });
      root.querySelector("#retry-trending")?.addEventListener("click", () => {
        trendingEl.innerHTML = skeletonTable(6, 6);
        loadTrending();
      });
    }
  }

  paintWatchPreview();
  paintRecent();
  loadSummary();
  loadTrending();

  return () => {
    controller.abort();
    unbind();
    unbindQuick();
  };
}
