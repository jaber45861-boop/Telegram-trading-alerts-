/* الاستكشاف: بحث DexScreener عن أزواج TON + قوائم GeckoTerminal الرائجة/الأعلى حجماً. */

import { dex, gecko } from "../lib/api.js";
import { bindTokenInteractions, tokensTable } from "../lib/components.js";
import { emptyState, skeletonTable, toast } from "../lib/ui.js";
import { bindQuickBuy, quickBarHtml } from "../lib/quick-buy.js";
import { escapeHtml, isTonAddress } from "../lib/format.js";

const MODES = [
  { id: "trending", label: "رائجة", hint: "أعلى المجمعات نشاطاً على TON." },
  { id: "volume", label: "أعلى حجم تداول", hint: "مرتبة حسب حجم 24 ساعة على TON." },
];

function mapPool(pool) {
  return {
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
  };
}

export function render(root, { query } = {}) {
  const controller = new AbortController();
  let requestId = 0;
  let mode = "trending";

  root.innerHTML = `
    <section class="page-head">
      <div>
        <span class="eyebrow">DexScreener · شبكة TON</span>
        <h1>استكشاف العملات</h1>
        <p class="lede">ابحث بالاسم أو الرمز أو عنوان العقد. تُعرض فقط الأزواج المؤكدة على شبكة TON.</p>
      </div>
    </section>

    ${quickBarHtml()}

    <section class="panel" aria-label="البحث والتصفية">
      <form class="search-bar" id="explore-search" role="search">
        <label class="sr-only" for="explore-input">بحث عن عملة</label>
        <input id="explore-input" name="q" type="search" autocomplete="off" spellcheck="false"
          placeholder="مثال: NOT، DOGS، أو عنوان العقد EQ…" value="${escapeHtml(query || "")}" />
        <button class="btn btn-primary" type="submit" id="explore-submit">بحث</button>
      </form>
      <div class="chips" role="tablist" aria-label="قوائم السوق">
        ${MODES.map((item) => `<button type="button" class="chip ${item.id === mode ? "is-active" : ""}"
          role="tab" aria-selected="${item.id === mode}" data-mode="${item.id}">${item.label}</button>`).join("")}
        <span class="chips-note" id="explore-note">${escapeHtml(MODES[0].hint)}</span>
      </div>
    </section>

    <section class="section" aria-live="polite">
      <header class="section-head">
        <h2 id="results-title">${query ? "نتائج البحث" : "عملات رائجة"}</h2>
        <span class="tag" id="results-source">GeckoTerminal</span>
      </header>
      <div id="results">${skeletonTable(6, 6)}</div>
    </section>
  `;

  const input = root.querySelector("#explore-input");
  const form = root.querySelector("#explore-search");
  const submit = root.querySelector("#explore-submit");
  const resultsEl = root.querySelector("#results");
  const titleEl = root.querySelector("#results-title");
  const sourceEl = root.querySelector("#results-source");
  const noteEl = root.querySelector("#explore-note");

  const unbind = bindTokenInteractions(root);
  const unbindQuick = bindQuickBuy(root);

  function setLoading() {
    resultsEl.innerHTML = skeletonTable(6, 6);
  }

  async function loadDiscovery(nextMode = mode) {
    mode = nextMode;
    const id = ++requestId;
    setLoading();
    submit.disabled = true;
    titleEl.textContent = MODES.find((item) => item.id === mode).label;
    sourceEl.textContent = "GeckoTerminal";
    try {
      const pools = mode === "trending"
        ? await gecko.trendingPools({ signal: controller.signal })
        : await gecko.topPools({ signal: controller.signal });
      if (id !== requestId) return;
      const items = pools
        .filter((pool) => pool.baseTokenAddress)
        .slice(0, 25)
        .map(mapPool);
      if (!items.length) {
        resultsEl.innerHTML = emptyState({
          icon: "◇",
          title: "لا توجد نتائج في هذه القائمة",
          hint: "جرّب البحث المباشر باسم العملة أو عنوانها.",
        });
        return;
      }
      resultsEl.innerHTML = tokensTable(items);
    } catch (error) {
      if (id !== requestId) return;
      resultsEl.innerHTML = emptyState({
        icon: "!",
        title: "تعذر تحميل القائمة",
        hint: escapeHtml(error?.message || "مزود البيانات لم يستجب."),
        action: `<button class="btn btn-ghost" type="button" id="retry-results">إعادة المحاولة</button>`,
      });
      root.querySelector("#retry-results")?.addEventListener("click", () => loadDiscovery(mode));
    } finally {
      if (id === requestId) submit.disabled = false;
    }
  }

  async function search(value) {
    const q = String(value || "").trim();
    const id = ++requestId;
    titleEl.textContent = `نتائج البحث عن «${q}»`;
    sourceEl.textContent = "DexScreener · GRAM";
    setLoading();
    submit.disabled = true;
    try {
      if (isTonAddress(q)) {
        const pairs = await dex.tokenPairs(q, { signal: controller.signal });
        if (id !== requestId) return;
        if (!pairs.length) {
          resultsEl.innerHTML = emptyState({
            icon: "◇",
            title: "لا يوجد زوج GRAM لهذا العنوان",
            hint: "تأكد أن العنوان عقد Jetton على شبكة TON وأنه يملك مجمع سيولة.",
          });
          return;
        }
        const best = pairs[0];
        resultsEl.innerHTML = tokensTable([{
          address: best.token.address,
          symbol: best.token.symbol,
          name: best.token.name,
          pairAddress: best.pairAddress,
          priceUsd: best.priceUsd,
          priceNative: best.priceNative,
          change24h: best.change24h,
          volume24h: best.volume24h,
          liquidityUsd: best.liquidityUsd,
        }, ...pairs.slice(1).map((pair) => ({
          address: pair.token.address,
          symbol: pair.token.symbol,
          name: pair.token.name,
          pairAddress: pair.pairAddress,
          priceUsd: pair.priceUsd,
          priceNative: pair.priceNative,
          change24h: pair.change24h,
          volume24h: pair.volume24h,
          liquidityUsd: pair.liquidityUsd,
        }))]);
        return;
      }

      const items = await dex.search(q, { signal: controller.signal });
      if (id !== requestId) return;
      if (!items.length) {
        resultsEl.innerHTML = emptyState({
          icon: "◇",
          title: "لا توجد نتائج على شبكة TON",
          hint: "جرّب رمز العملة باللاتينية، أو الصق عنوان العقد (يبدأ بـ EQ أو UQ).",
        });
        return;
      }
      resultsEl.innerHTML = tokensTable(items.map((pair) => ({
        address: pair.token.address,
        symbol: pair.token.symbol,
        name: pair.token.name,
        pairAddress: pair.pairAddress,
        priceUsd: pair.priceUsd,
        priceNative: pair.priceNative,
        change24h: pair.change24h,
        volume24h: pair.volume24h,
        liquidityUsd: pair.liquidityUsd,
        logo: pair.token?.logo || pair.info?.imageUrl || null,
      })));
    } catch (error) {
      if (id !== requestId) return;
      resultsEl.innerHTML = emptyState({
        icon: "!",
        title: "فشل البحث",
        hint: escapeHtml(error?.message || "تحقق من الشبكة وأعد المحاولة."),
        action: `<button class="btn btn-ghost" type="button" id="retry-search">إعادة المحاولة</button>`,
      });
      root.querySelector("#retry-search")?.addEventListener("click", () => search(q));
    } finally {
      if (id === requestId) submit.disabled = false;
    }
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const value = input.value.trim();
    if (!value) {
      loadDiscovery(mode);
      return;
    }
    if (value.length < 2) {
      toast("أدخل حرفين على الأقل، أو عنوان عقد كاملاً.", "info", 2600);
      return;
    }
    search(value);
  });

  input.addEventListener("search", () => {
    if (!input.value.trim()) loadDiscovery(mode);
  });

  for (const chip of root.querySelectorAll("[data-mode]")) {
    chip.addEventListener("click", () => {
      for (const other of root.querySelectorAll("[data-mode]")) {
        const active = other === chip;
        other.classList.toggle("is-active", active);
        other.setAttribute("aria-selected", String(active));
      }
      noteEl.textContent = MODES.find((item) => item.id === chip.dataset.mode)?.hint || "";
      input.value = "";
      loadDiscovery(chip.dataset.mode);
    });
  }

  if (query && query.trim().length >= 2) search(query);
  else loadDiscovery(mode);

  return () => {
    controller.abort();
    unbind();
    unbindQuick();
  };
}
