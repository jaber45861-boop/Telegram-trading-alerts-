/* صفحة العملة: هوية العملة، بيانات الزوج، والرسم الفني بالمؤشرات. */

import { dex, gecko } from "../lib/api.js";
import { store } from "../lib/store.js";
import { ChartPanel, RANGES, TIMEFRAMES } from "../chart.js";
import { copyText, emptyState, errorState, toast } from "../lib/ui.js";
import { bindQuickBuy, quickStripHtml } from "../lib/quick-buy.js";
import { renderTokenLogo } from "../lib/components.js";
import {
  dateLabel,
  escapeHtml,
  fmtPct,
  fmtUsd,
  isTonAddress,
  pctClass,
  shortAddress,
} from "../lib/format.js";

function stat({ label, value, tone = "" }) {
  return `<div class="stat">
    <span class="stat-label">${escapeHtml(label)}</span>
    <strong class="stat-value mono ${tone}">${value}</strong>
  </div>`;
}

export function render(root, { address, pool } = {}) {
  const cleanAddress = String(address || "").trim();

  if (!cleanAddress) {
    root.innerHTML = `<section class="page-head">
        <span class="eyebrow">التحليل الفني</span>
        <h1>اختر عملة للتحليل</h1>
        <p class="lede">ابحث عن عملة على شبكة TON ثم افتح صفحتها لعرض الشموع والمؤشرات.</p>
      </section>
      <section class="panel">
        <form class="search-bar" id="token-search" role="search">
          <label class="sr-only" for="token-search-input">بحث عن عملة</label>
          <input id="token-search-input" name="q" type="search" autocomplete="off" placeholder="رمز العملة أو عنوان العقد…" />
          <button class="btn btn-primary" type="submit">بحث</button>
        </form>
        ${store.watchlist().length ? `<div class="mini-list compact">
          ${store.watchlist().slice(0, 8).map((item) => `<a class="mini-row" href="#/token/${encodeURIComponent(item.address)}">
            <span class="mini-symbol">${escapeHtml(item.symbol)}</span>
            <span class="mini-name">${escapeHtml(item.name)}</span>
            <span class="mini-action">تحليل</span>
          </a>`).join("")}
        </div>` : `<p class="muted small">لا توجد عملات محفوظة. استخدم <a class="link" href="#/explore">الاستكشاف</a> للبدء.</p>`}
      </section>`;
    root.querySelector("#token-search").addEventListener("submit", (event) => {
      event.preventDefault();
      const q = new FormData(event.currentTarget).get("q")?.toString().trim() || "";
      if (q.length < 2) {
        toast("أدخل حرفين على الأقل أو عنوان عقد كامل.", "info", 2600);
        return;
      }
      window.location.hash = isTonAddress(q)
        ? `#/token/${encodeURIComponent(q)}`
        : `#/explore?q=${encodeURIComponent(q)}`;
    });
    return () => {};
  }

  if (!isTonAddress(cleanAddress)) {
    root.innerHTML = `<div class="container-inner">${errorState("عنوان العقد غير صالح. يجب أن يبدأ بـ EQ أو UQ ويتكون من 48 حرفاً.")}</div>`;
    return () => {};
  }

  const controller = new AbortController();
  let chart = null;
  let unbindQuick = null;

  root.innerHTML = `<section class="view-loading">${emptyState({ icon: "≈", title: "جارٍ تحميل بيانات العملة…", hint: "DexScreener + GeckoTerminal" })}</section>`;

  async function boot() {
    let pairs = [];
    let pools = [];
    try {
      [pairs, pools] = await Promise.all([
        dex.tokenPairs(cleanAddress, { signal: controller.signal }),
        gecko.tokenPools(cleanAddress, { signal: controller.signal }).catch(() => []),
      ]);
    } catch (error) {
      if (controller.signal.aborted) return;
      root.innerHTML = errorState(
        escapeHtml(error?.message || "تعذر تحميل بيانات العملة."),
        { retryId: "retry-token" },
      );
      root.querySelector("#retry-token")?.addEventListener("click", boot);
      return;
    }
    if (controller.signal.aborted) return;

    if (!pairs.length) {
      root.innerHTML = errorState(
        "لا يوجد زوج سيولة مؤكد على شبكة TON لهذا العنوان في DexScreener. لن نعرض بيانات غير مؤكدة.",
        { retryId: "retry-token" },
      );
      root.querySelector("#retry-token")?.addEventListener("click", boot);
      return;
    }

    const pair = pairs[0];
    const token = pair.token;
    const chosenPool = pools.find((item) => item.poolAddress === pool) || pools[0] || null;
    store.rememberToken({ address: cleanAddress, symbol: token.symbol, name: token.name, pairAddress: pair.pairAddress });

    const isWatched = store.inWatchlist(cleanAddress);
    root.innerHTML = `
      <nav class="breadcrumb" aria-label="مسار التنقل">
        <a href="#/">السوق</a><span aria-hidden="true">/</span>
        <a href="#/explore">استكشاف</a><span aria-hidden="true">/</span>
        <span>${escapeHtml(token.symbol || "عملة")}</span>
      </nav>

      <section class="panel token-head">
        <div class="token-identity">
          <div class="token-avatar" aria-hidden="true">${renderTokenLogo({ address: cleanAddress, symbol: token.symbol, imageUrl: token.imageUrl || pair.info?.imageUrl, size: 44 })}</div>
          <div>
            <h1>${escapeHtml(token.name || token.symbol || "عملة")} <span class="token-tag mono">${escapeHtml(token.symbol || "")}</span></h1>
            <div class="token-address">
              <span class="mono" dir="ltr">${escapeHtml(shortAddress(cleanAddress, 10, 8))}</span>
              <button class="btn-icon" type="button" id="copy-contract" title="نسخ عنوان العقد" aria-label="نسخ عنوان العقد">⧉</button>
              <span class="dot">•</span>
              <span class="tag">GRAM · ${escapeHtml(pair.dexId || "DEX")}</span>
            </div>
          </div>
        </div>

        <div class="token-price">
          <strong class="price mono">${fmtUsd(pair.priceUsd)}</strong>
          <span class="pill ${pctClass(pair.change24h)} mono">${fmtPct(pair.change24h)} / 24س</span>
        </div>

        <div class="token-actions">
          <button type="button" class="btn ${isWatched ? "btn-ghost" : "btn-ghost"} ${isWatched ? "is-active" : ""}"
            id="token-watch" aria-pressed="${isWatched}">${isWatched ? "★ في المتابعة" : "☆ متابعة"}</button>
          <a class="btn btn-primary" href="#/trade/${encodeURIComponent(cleanAddress)}">شراء / بيع</a>
          <a class="btn btn-ghost" href="${escapeHtml(pair.url)}" target="_blank" rel="noopener noreferrer">DexScreener ↗</a>
        </div>

        <div class="stat-grid">
          ${stat({ label: "السيولة", value: fmtUsd(pair.liquidityUsd, { compact: true }) })}
          ${stat({ label: "حجم 24س", value: fmtUsd(pair.volume24h, { compact: true }) })}
          ${stat({ label: "تغير 1س", value: fmtPct(pair.change1h), tone: pctClass(pair.change1h) })}
          ${stat({ label: "القيمة السوقية", value: pair.marketCap ? fmtUsd(pair.marketCap, { compact: true }) : "—" })}
          ${stat({ label: "FDV", value: pair.fdv ? fmtUsd(pair.fdv, { compact: true }) : "—" })}
          ${stat({ label: "تاريخ إنشاء الزوج", value: pair.pairCreatedAt ? dateLabel(pair.pairCreatedAt) : "—" })}
        </div>
      </section>

      ${quickStripHtml({
        address: cleanAddress,
        symbol: token.symbol,
        priceNative: pair.priceNative,
        priceUsd: pair.priceUsd,
      })}

      <section class="panel chart-panel" aria-labelledby="chart-title">
        <header class="chart-head">
          <div>
            <h2 id="chart-title">التحليل الفني</h2>
            <p class="muted small">شموع يابانية + حجم + EMA 9/21/50 + RSI 14 + MACD 12/26/9.</p>
          </div>
          <div class="chart-controls">
            <div class="chart-group">
              <span class="chart-group-label" id="chart-timeframe-label">الشمعة:</span>
              <div class="chips timeframes" role="group" aria-labelledby="chart-timeframe-label">
                ${TIMEFRAMES.map((tf) => `<button type="button" class="chip ${tf.id === store.get().timeframe ? "is-active" : ""}"
                  data-timeframe="${tf.id}" aria-pressed="${tf.id === store.get().timeframe}">${tf.label}</button>`).join("")}
              </div>
            </div>
            <span class="chart-divider" role="separator" aria-orientation="vertical" aria-hidden="true"></span>
            <div class="chart-group">
              <span class="chart-group-label" id="chart-range-label">المدى:</span>
              <div class="chips timeframes ranges" role="group" aria-labelledby="chart-range-label">
                ${RANGES.map((range) => `<button type="button" class="chip ${range.id === store.get().range ? "is-active" : ""}"
                  data-range="${range.id}" aria-pressed="${range.id === store.get().range}">${range.label}</button>`).join("")}
              </div>
            </div>
            <button type="button" class="btn btn-ghost btn-sm" id="chart-refresh">تحديث</button>
          </div>
        </header>
        <div id="indicator-toolbar" class="chart-indicator-toolbar" aria-label="إظهار وإخفاء المؤشرات"></div>
        <div id="chart" class="chart-canvas"></div>
        <p class="chart-status" id="chart-status" role="status"></p>
        <footer class="chart-foot">
          <span>المصدر: GeckoTerminal${chosenPool ? ` · ${escapeHtml(chosenPool.name || "")}` : ""}</span>
          <span>${chosenPool ? `سيولة المجمع ${fmtUsd(chosenPool.liquidityUsd, { compact: true })}` : "لم يُعثر على مجمع على GeckoTerminal"}</span>
        </footer>
      </section>
    `;

    if (!store.get().timeframe || !TIMEFRAMES.some((tf) => tf.id === store.get().timeframe)) {
      store.patch({ timeframe: "1m" });
    }
    if (!store.get().range || !RANGES.some((range) => range.id === store.get().range)) {
      store.patch({ range: "all" });
    }

    unbindQuick = bindQuickBuy(root, {
      context: {
        address: cleanAddress,
        symbol: token.symbol,
        name: token.name,
        priceNative: pair.priceNative,
        priceUsd: pair.priceUsd,
      },
      onExecuted: () => {
        const strip = root.querySelector("[data-quick-strip]");
        if (!strip) return;
        const held = store.quickPosition(cleanAddress);
        strip.querySelectorAll("[data-quick-strip-sell]").forEach((button) => {
          button.disabled = !held;
        });
        const label = strip.querySelector(".qs-held");
        if (label) {
          label.textContent = held
            ? `المركز: ${held.quantity.toPrecision(6)} ${held.symbol}`
            : "لا مركز ورقي بعد";
        }
      },
    });

    root.querySelector("#copy-contract").addEventListener("click", () => copyText(cleanAddress, "تم نسخ عنوان العقد."));

    const watchBtn = root.querySelector("#token-watch");
    watchBtn.addEventListener("click", () => {
      const active = store.toggleWatchlist({
        address: cleanAddress,
        symbol: token.symbol,
        name: token.name,
        pairAddress: pair.pairAddress,
      });
      watchBtn.textContent = active ? "★ في المتابعة" : "☆ متابعة";
      watchBtn.classList.toggle("is-active", active);
      watchBtn.setAttribute("aria-pressed", String(active));
      toast(active ? `أُضيفت ${token.symbol} إلى المتابعة.` : `أُزيلت ${token.symbol} من المتابعة.`, active ? "success" : "info", 2600);
    });

    /* تحديث شرائح المدى عند توسيع المدى تلقائياً بعد اختيار شمعة كبيرة. */
    const paintRangeChips = (activeId) => {
      for (const chip of root.querySelectorAll("[data-range]")) {
        const active = chip.dataset.range === activeId;
        chip.classList.toggle("is-active", active);
        chip.setAttribute("aria-pressed", String(active));
      }
    };

    chart = new ChartPanel({
      container: root.querySelector("#chart"),
      indicatorContainer: root.querySelector("#indicator-toolbar"),
      statusEl: root.querySelector("#chart-status"),
      timeframe: store.get().timeframe,
      range: store.get().range,
      onState: (next) => {
        if (!next?.range) return;
        store.patch({ range: next.range });
        paintRangeChips(next.range);
      },
    });
    chart.mount();

    if (chosenPool) {
      /* createdAt يحدّ مدى "كل التاريخ" ويوقف الترقيم العكسي عند أول شمعة. */
      await chart.setPool(chosenPool.poolAddress, {
        createdAt: chosenPool.createdAt,
        priceUsd: chosenPool.priceUsd || pair.priceUsd,
      });
    } else {
      chart.showFallback(chart.timeframeConfig(), "لا يوجد مجمع GeckoTerminal لهذه العملة");
    }

    for (const chip of root.querySelectorAll("[data-timeframe]")) {
      chip.addEventListener("click", () => {
        for (const other of root.querySelectorAll("[data-timeframe]")) {
          const active = other === chip;
          other.classList.toggle("is-active", active);
          other.setAttribute("aria-pressed", String(active));
        }
        store.patch({ timeframe: chip.dataset.timeframe });
        chart.setTimeframe(chip.dataset.timeframe);
      });
    }

    for (const chip of root.querySelectorAll("[data-range]")) {
      chip.addEventListener("click", () => {
        paintRangeChips(chip.dataset.range);
        store.patch({ range: chip.dataset.range });
        chart.setRange(chip.dataset.range);
      });
    }

    root.querySelector("#chart-refresh").addEventListener("click", () => chart?.load());
  }

  boot();

  return () => {
    controller.abort();
    unbindQuick?.();
    chart?.destroy();
    chart = null;
  };
}
