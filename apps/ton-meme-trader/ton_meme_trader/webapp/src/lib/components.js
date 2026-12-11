/* مكوّنات مشتركة: صفوف العملات، زر المتابعة، وروابط الفتح. */

import { escapeHtml, fmtPct, fmtUsd, pctClass, shortAddress } from "./format.js";
import { store } from "./store.js";
import { toast } from "./ui.js";
import { quickButtonHtml } from "./quick-buy.js";
import { lookupTokenLogo, rememberTokenLogo } from "./api.js";

export function renderTokenLogo({ address, symbol, imageUrl, size = 28 } = {}) {
  const fallback = String(symbol || "—").slice(0, 2).toUpperCase();
  let src = imageUrl || lookupTokenLogo({ address, symbol });
  if (!src && address) src = `https://dd.dexscreener.com/ds-data/tokens/ton/${address}.png`;
  if (src) rememberTokenLogo({ address, symbol, imageUrl: src });
  const style = `width:${size}px;height:${size}px;`;
  if (src) {
    return `<img src="${escapeHtml(src)}" alt="" loading="lazy" width="${size}" height="${size}" class="token-logo" style="${style}" onerror="this.style.display='none';this.nextElementSibling.style.display='flex';" /><span class="token-logo-fallback" style="display:none;width:${size}px;height:${size}px;">${escapeHtml(fallback)}</span>`;
  }
  return `<span class="token-logo-fallback" style="width:${size}px;height:${size}px;">${escapeHtml(fallback)}</span>`;
}

export function openToken(address, poolAddress) {
  const pool = poolAddress ? `?pool=${encodeURIComponent(poolAddress)}` : "";
  window.location.hash = `#/token/${encodeURIComponent(address)}${pool}`;
}

export function watchButton(address, { label = false } = {}) {
  const active = store.inWatchlist(address);
  return `<button type="button" class="btn-icon ${active ? "is-active" : ""}" data-watch-address="${escapeHtml(address)}"
    aria-pressed="${active}" title="${active ? "إزالة من المتابعة" : "إضافة إلى المتابعة"}"
    aria-label="${active ? "إزالة من المتابعة" : "إضافة إلى المتابعة"}">${active ? "★" : "☆"}${label ? `<span>${active ? "في المتابعة" : "متابعة"}</span>` : ""}</button>`;
}

export function tokenRow(item) {
  const change = item.change24h;
  const symbol = item.symbol || "—";
  const logoHtml = renderTokenLogo({ address: item.address, symbol, imageUrl: item.logo || item.image || item.imageUrl, size: 24 });
  const rawName = (item.name || "").replace(/\/\s*W?P?TON\b/gi, "/ GRAM").replace(/\bW?P?TON\s*\//gi, "GRAM /");
  const quote = rawName.includes("/") ? rawName.split("/").pop().trim() : "GRAM";
  const priceText = item.priceUsd == null
    ? "—"
    : (Number(item.priceUsd) >= 0.01 ? "$" + Number(item.priceUsd).toFixed(3) : "$" + Number(item.priceUsd).toFixed(6));
  return `<tr data-row-address="${escapeHtml(item.address || "")}">
    <td>
      <div class="cell-token">
        ${logoHtml}
        <button type="button" class="token-link" data-open-token="${escapeHtml(item.address || "")}"
          data-pool="${escapeHtml(item.pairAddress || "")}">
          <span class="token-symbol" style="display:none">${escapeHtml(symbol)}</span>
          <span class="token-name" style="display:none">${escapeHtml(rawName)}</span>
          <span class="token-pair" style="display:inline-flex;direction:rtl;align-items:baseline;gap:2px;white-space:nowrap;">
            <span dir="ltr" style="font-weight:700;color:#ffffff;font-size:12.5px;">${escapeHtml(symbol)}</span>
            <span style="color:#7f8ea3;font-size:11px;">/</span>
            <span dir="ltr" style="font-weight:400;color:#7f8ea3;font-size:11px;">${escapeHtml(quote)}</span>
          </span>
        </button>
      </div>
    </td>
    <td class="num mono" style="font-size:12px;font-variant-numeric:tabular-nums;">${priceText}</td>
    <td class="num"><span class="pill ${pctClass(change)} mono" dir="ltr" style="unicode-bidi:isolate;">${fmtPct(change)}</span></td>
    <td class="num mono">${fmtUsd(item.volume24h, { compact: true })}</td>
    <td class="num mono">${fmtUsd(item.liquidityUsd, { compact: true })}</td>
    <td class="cell-actions">
      ${quickButtonHtml(item)}
      ${watchButton(item.address)}
      <button type="button" class="btn btn-ghost btn-sm" data-open-token="${escapeHtml(item.address || "")}"
        data-pool="${escapeHtml(item.pairAddress || "")}">تحليل</button>
    </td>
  </tr>`;
}

export function tokensTable(items) {
  return `<div class="table-wrap">
    <table class="data-table">
      <thead>
        <tr>
          <th scope="col">العملة</th>
          <th scope="col" class="num">السعر</th>
          <th scope="col" class="num">24 ساعة</th>
          <th scope="col" class="num">حجم 24س</th>
          <th scope="col" class="num">السيولة</th>
          <th scope="col"><span class="sr-only">إجراءات</span></th>
        </tr>
      </thead>
      <tbody>${items.map(tokenRow).join("")}</tbody>
    </table>
  </div>`;
}

/* ربط واحد للأحداث على مستوى الصفحة: فتح عملة + تبديل المتابعة. */
export function bindTokenInteractions(root, { onChange } = {}) {
  const handler = (event) => {
    const openTarget = event.target.closest("[data-open-token]");
    if (openTarget) {
      openToken(openTarget.dataset.openToken, openTarget.dataset.pool);
      return;
    }

    const watch = event.target.closest("[data-watch-address]");
    if (watch) {
      const address = watch.dataset.watchAddress;
      const row = root.querySelector(`[data-row-address="${CSS.escape(address)}"]`);
      const symbol = row?.querySelector(".token-symbol")?.textContent || "";
      const active = store.toggleWatchlist({
        address,
        symbol,
        name: row?.querySelector(".token-name")?.textContent || symbol,
        pairAddress: null,
      });
      toast(active ? `أُضيفت ${symbol} إلى المتابعة.` : `أُزيلت ${symbol} من المتابعة.`, active ? "success" : "info", 2600);
      for (const button of root.querySelectorAll(`[data-watch-address="${CSS.escape(address)}"]`)) {
        button.classList.toggle("is-active", active);
        button.textContent = active ? "★" : "☆";
        button.setAttribute("aria-pressed", String(active));
        button.setAttribute("title", active ? "إزالة من المتابعة" : "إضافة إلى المتابعة");
        button.setAttribute("aria-label", active ? "إزالة من المتابعة" : "إضافة إلى المتابعة");
      }
      onChange?.(active, address);
    }
  };
  root.addEventListener("click", handler);
  return () => root.removeEventListener("click", handler);
}
