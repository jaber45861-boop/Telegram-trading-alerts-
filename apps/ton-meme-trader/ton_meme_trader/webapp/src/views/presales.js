/* إدراجات وبيع مسبق: مجمعات TON الجديدة، ما قبل السيولة، والقائمة المنسّقة. */

import "./presales.css";
import { openToken } from "../lib/components.js";
import {
  PRESALE_FILTERS,
  PRESALE_KINDS,
  filterListings,
  fmtCountdown,
  loadPresales,
} from "../lib/presales-api.js";
import { escapeHtml, fmtUsd, shortAddress } from "../lib/format.js";
import { bindQuickBuy, quickBarHtml, quickButtonHtml } from "../lib/quick-buy.js";
import { store } from "../lib/store.js";
import { copyText, emptyState, toast } from "../lib/ui.js";

const TON_FORMAT = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });

function skeletonCards(count = 4) {
  const card = `<div class="presale-card is-skeleton" aria-hidden="true">
    <span class="skeleton"></span>
    <span class="skeleton"></span>
    <span class="skeleton"></span>
    <span class="skeleton"></span>
  </div>`;
  return `<div class="presale-grid">${card.repeat(count)}</div>`;
}

function riskLines(item) {
  const lines = [];
  if (item.verified === false) lines.push("العقد غير موثّق في هذه القائمة.");
  if (item.liquidityLocked === false) lines.push("السيولة غير مقفلة بحسب المصدر.");
  if (!lines.length) lines.push("تحقق من العقد وقفل السيولة قبل المشاركة.");
  return lines.join(" ");
}

function progressBlock(item) {
  if (item.progress === null) return "";
  const pct = Math.round(item.progress * 1000) / 10;
  const foot = item.raise
    ? `${TON_FORMAT.format(item.raise.currentTon)} / ${TON_FORMAT.format(item.raise.targetTon)} GRAM`
    : `${fmtUsd(item.initialLiquidityUsd, { compact: true })} من ${fmtUsd(item.targetLiquidityUsd, { compact: true })}`;
  return `<div class="presale-progress">
    <div class="presale-progress-head">
      <span>نسبة الاكتمال</span>
      <strong class="mono">${pct}%</strong>
    </div>
    <div class="presale-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100"
      aria-valuenow="${pct}" aria-label="نسبة اكتمال البيع المسبق"><span style="inline-size:${pct}%"></span></div>
    <p class="presale-progress-foot">${escapeHtml(foot)}</p>
  </div>`;
}

function countdownBlock(item) {
  if (item.launchAt === null) return "";
  return `<div class="presale-countdown" data-launch="${item.launchAt}">
    <span class="presale-countdown-label">${item.launchAt > Date.now() ? "العد التنازلي للإدراج" : "وقت الإدراج"}</span>
    <strong class="presale-countdown-value mono" data-countdown>—</strong>
  </div>`;
}

function metricsBlock(item) {
  const rows = [];
  if (item.targetLiquidityUsd) rows.push(["السيولة المستهدفة", fmtUsd(item.targetLiquidityUsd, { compact: true })]);
  if (item.liquidityUsd) rows.push(["السيولة الحالية", fmtUsd(item.liquidityUsd, { compact: true })]);
  if (item.fdvUsd) rows.push(["FDV", fmtUsd(item.fdvUsd, { compact: true })]);
  const metrics = rows
    .map(([label, value]) => `<div><dt>${label}</dt><dd class="mono">${escapeHtml(value)}</dd></div>`)
    .join("");
  const address = item.address
    ? `<span class="mono" dir="ltr">${escapeHtml(shortAddress(item.address, 6, 6))}</span>
       <button type="button" class="btn-icon" data-copy="${escapeHtml(item.address)}"
         title="نسخ عنوان العقد" aria-label="نسخ عنوان العقد">⧉</button>`
    : `<span class="muted">لم يُعلن بعد</span>`;
  return `<dl class="presale-metrics">
    ${metrics}
    <div class="presale-contract">
      <div>
        <dt>العقد</dt>
        <dd class="presale-contract-row">${address}</dd>
      </div>
    </div>
  </dl>`;
}

function actionsBlock(item) {
  const watch = store.inWatchlist(item.address);
  const buttons = [
    Number(item.priceNative) > 0 ? quickButtonHtml(item) : "",
    item.address
      ? `<button type="button" class="btn btn-ghost btn-sm" data-open-presale="${escapeHtml(item.address)}"
          data-pool="${escapeHtml(item.poolAddress || "")}">افتح في التحليل الفني</button>`
      : "",
    item.address
      ? `<button type="button" class="btn btn-ghost btn-sm" data-watch="${escapeHtml(item.address)}"
          data-symbol="${escapeHtml(item.symbol || item.name)}" aria-pressed="${watch}">${watch ? "★ في المتابعة" : "☆ أضف للمتابعة"}</button>`
      : "",
  ].join("");
  const links = (item.links || [])
    .map((link) => `<a class="presale-link" href="${escapeHtml(link.url)}" target="_blank"
      rel="noopener noreferrer">${escapeHtml(link.label)} ↗</a>`)
    .join("");
  if (!buttons && !links) return "";
  return `<footer class="presale-actions">${buttons}${links}</footer>`;
}

function card(item) {
  const kind = PRESALE_KINDS[item.kind] || PRESALE_KINDS.presale;
  const symbol = item.symbol ? escapeHtml(item.symbol) : escapeHtml(shortAddress(item.address, 4, 4));
  const initials = escapeHtml(String(item.symbol || item.name || "؟").slice(0, 3).toUpperCase());
  const logo = item.logo
    ? `<img data-logo src="${escapeHtml(item.logo)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer" />`
    : "";
  return `<article class="presale-card" data-card-kind="${kind.tone}">
    <header class="presale-card-head">
      <div class="presale-identity">
        <span class="presale-avatar" aria-hidden="true">${initials}${logo}</span>
        <div class="presale-titles">
          <p class="presale-symbol">${symbol}
            <span class="presale-platform">${escapeHtml(item.platform || "—")}</span>
            
          </p>
          <p class="presale-name" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</p>
        </div>
      </div>
      <span class="presale-status is-${kind.tone}">${kind.badge}</span>
    </header>

    ${progressBlock(item)}
    ${countdownBlock(item)}
    ${metricsBlock(item)}

    <p class="presale-warning">⚠ ${escapeHtml(riskLines(item))}</p>
    ${actionsBlock(item)}
  </article>`;
}

export function render(root) {
  const controller = new AbortController();
  let requestId = 0;
  let items = [];
  let sources = [];
  let filter = "all";
  let ticker = null;

  root.innerHTML = `
    <section class="page-head">
      <div>
        <span class="eyebrow">GeckoTerminal · DexScreener · قائمة منسّقة</span>
        <h1>إدراجات وبيع مسبق</h1>
        <p class="lede">أحدث مجمعات TON، والعملات التي أُعلنت قبل ظهور سيولتها، ومواعيد البيع المسبق و TGE.</p>
      </div>
      <div class="page-actions">
        <button type="button" class="btn btn-ghost" id="presales-refresh">تحديث</button>
      </div>
    </section>

    <section class="presale-risk-banner" role="note">
      <span class="presale-risk-icon" aria-hidden="true">⚠</span>
      <div>
        <strong>تحقق قبل أي مشاركة</strong>
        <p>البيع المسبق عالي المخاطر: تأكد من العقد الرسمي وقفل السيولة وتاريخ الإدراج من حسابات المنصة الرسمية.
          لا يوجد هنا أي توصية استثمارية، والتداول الحقيقي يبقى معطلاً في هذه الواجهة.</p>
      </div>
    </section>

    <section class="panel" aria-label="تصفية الإدراجات">
      <div class="chips presale-filters" role="tablist" id="presale-filters" aria-label="تصنيف الإدراجات"></div>
      <div class="presale-sources" id="presale-sources" aria-live="polite"></div>
    </section>

    ${quickBarHtml()}

    <section class="section">
      <header class="section-head">
        <h2 id="presale-title">الكل</h2>
        <span class="tag" id="presale-count">—</span>
      </header>
      <div id="presale-grid" aria-live="polite">${skeletonCards(4)}</div>
    </section>
  `;

  const grid = root.querySelector("#presale-grid");
  const filtersEl = root.querySelector("#presale-filters");
  const sourcesEl = root.querySelector("#presale-sources");
  const titleEl = root.querySelector("#presale-title");
  const countEl = root.querySelector("#presale-count");
  const refresh = root.querySelector("#presales-refresh");

  function wireImages() {
    for (const img of root.querySelectorAll("img[data-logo]")) {
      img.addEventListener("error", () => img.remove(), { once: true });
    }
  }

  function paintCountdowns() {
    const stamp = Date.now();
    for (const el of root.querySelectorAll("[data-launch]")) {
      const launch = Number(el.dataset.launch);
      const value = el.querySelector("[data-countdown]");
      if (!value || !Number.isFinite(launch)) continue;
      value.textContent = fmtCountdown(launch - stamp);
      el.classList.toggle("is-past", launch <= stamp);
    }
  }

  function paintFilters() {
    filtersEl.innerHTML = PRESALE_FILTERS.map((item) => {
      const count = filterListings(items, item.id).length;
      return `<button type="button" class="chip ${item.id === filter ? "is-active" : ""}" role="tab"
        aria-selected="${item.id === filter}" data-filter="${item.id}">${item.label}
        <span class="chip-count mono">${count}</span></button>`;
    }).join("");
  }

  function paintSources() {
    if (!sources.length) {
      sourcesEl.innerHTML = "";
      return;
    }
    const failed = sources.filter((source) => !source.ok);
    const visibleSources = sources.filter((source) => !(source.id === "curated" && !(source.count > 0)));
    sourcesEl.innerHTML = visibleSources.map((source) => `<span
      class="presale-source ${source.ok ? "" : "is-failed"}"
      title="${escapeHtml(source.error || `${source.count} عنصر`)}">
      ${source.ok ? "●" : "!"} ${escapeHtml(source.label)}${source.ok ? ` · ${source.count}` : ""}
    </span>`).join("") + (failed.length
      ? `<p class="presale-source-note">تعذّر تحميل ${failed.length} مصدر؛ تُعرض بقية المصادر المتاحة.</p>`
      : "");
  }

  function paintGrid() {
    const current = PRESALE_FILTERS.find((item) => item.id === filter) || PRESALE_FILTERS[0];
    const visible = filterListings(items, filter);
    titleEl.textContent = current.label;
    countEl.textContent = `${visible.length} عنصر`;
    if (!visible.length) {
      grid.innerHTML = emptyState({
        icon: "◇",
        title: "لا توجد عناصر في هذا التصنيف الآن",
        hint: "المصادر الحية تتغير كل دقائق. جرّب «الكل» أو اضغط تحديث بعد قليل.",
      });
      return;
    }
    grid.innerHTML = `<div class="presale-grid">${visible.map(card).join("")}</div>`;
    wireImages();
    paintCountdowns();
  }

  function toggleWatch(button) {
    const address = button.dataset.watch;
    const symbol = button.dataset.symbol || "";
    const active = store.toggleWatchlist({ address, symbol, name: symbol });
    toast(active ? `أُضيفت ${symbol} إلى المتابعة.` : `أُزيلت ${symbol} من المتابعة.`, active ? "success" : "info", 2600);
    for (const other of root.querySelectorAll(`[data-watch="${CSS.escape(address)}"]`)) {
      other.setAttribute("aria-pressed", String(active));
      other.textContent = active ? "★ في المتابعة" : "☆ أضف للمتابعة";
    }
  }

  async function load() {
    const id = ++requestId;
    refresh.disabled = true;
    grid.innerHTML = skeletonCards(4);
    try {
      const result = await loadPresales({ signal: controller.signal });
      if (id !== requestId) return;
      items = result.items;
      sources = result.sources;
      paintSources();
      paintFilters();
      paintGrid();
    } catch (error) {
      if (id !== requestId) return;
      sources = [];
      paintSources();
      grid.innerHTML = emptyState({
        icon: "!",
        title: "تعذر تحميل الإدراجات",
        hint: escapeHtml(error?.message || "لم يستجب أي مصدر للبيانات."),
        action: `<button class="btn btn-ghost" type="button" data-retry>إعادة المحاولة</button>`,
      });
    } finally {
      if (id === requestId) refresh.disabled = false;
    }
  }

  const onRootClick = (event) => {
    const copy = event.target.closest("[data-copy]");
    if (copy) {
      copyText(copy.dataset.copy, "تم نسخ عنوان العقد.");
      return;
    }
    const open = event.target.closest("[data-open-presale]");
    if (open) {
      openToken(open.dataset.openPresale, open.dataset.pool || undefined);
      return;
    }
    const watch = event.target.closest("[data-watch]");
    if (watch) {
      toggleWatch(watch);
      return;
    }
    const chip = event.target.closest("[data-filter]");
    if (chip) {
      filter = chip.dataset.filter;
      paintFilters();
      paintGrid();
      return;
    }
    if (event.target.closest("[data-retry]")) load();
  };

  const unbindQuick = bindQuickBuy(root, { onExecuted: () => paintGrid() });

  root.addEventListener("click", onRootClick);
  refresh.addEventListener("click", load);

  paintFilters();
  paintSources();
  ticker = setInterval(paintCountdowns, 1000);
  load();

  return () => {
    requestId += 1;
    controller.abort();
    clearInterval(ticker);
    unbindQuick();
    root.removeEventListener("click", onRootClick);
  };
}
