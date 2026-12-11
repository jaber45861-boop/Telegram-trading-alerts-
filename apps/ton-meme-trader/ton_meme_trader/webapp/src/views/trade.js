/* صفحة التداول: quote رسمي من STON.fi، معاينة معاملة بدون توقيع، وإرسال معطّل بوضوح. */

import { dex, gecko } from "../lib/api.js";
import { store } from "../lib/store.js";
import {
  EXECUTION_ENABLED,
  MAX_BUY_TON,
  SLIPPAGE_OPTIONS,
  buildSwapTransaction,
  describeApiError,
  getTokenDecimals,
  quoteSwap,
} from "../lib/trade.js";
import { currentWallet, getTonConnect, networkLabel, onWalletChange } from "../lib/wallet.js";
import { escapeHtml, fmtPct, fmtUsd, pctClass, shortAddress } from "../lib/format.js";
import { notifyRingAlert } from "../lib/ring-alert.js";
import { copyText, emptyState, setBusy, skeletonTable, toast } from "../lib/ui.js";
import { notifyUnified } from "../lib/unified-notify.js";

const TONAPI_BASE = "https://tonapi.io/v2";
const GAS_RESERVE_TON = 0.25;
const GAS_RESERVE_NANO = 250_000_000n;
const QUOTE_TTL_MS = 30_000;

export function render(root, { address } = {}) {
  const controller = new AbortController();
  let pageUnsub = null;
  let walletUnsub = null;
  let quote = null;
  let quoteKey = "";
    let isSubmitting = false;
  let preview = null;
  let token = null;
  let pair = null;

  root.innerHTML = `<section class="page-head">
      <span class="eyebrow">STON.fi · GRAM Mainnet</span>
      <h1>شراء وبيع</h1>
      <p class="lede">احصل على عرض سعر رسمي، راجع تفاصيل المعاملة، ثم وقّعها بنفسك داخل محفظتك.</p>
    </section>
    ${address ? `<div id="trade-body">${skeletonTable(3, 3)}</div>` : `<section class="panel" id="trade-picker">
      <h2>اختر عملة للتداول</h2>
      <form class="search-bar" id="trade-search" role="search">
        <label class="sr-only" for="trade-search-input">بحث عن عملة</label>
        <input id="trade-search-input" type="search" autocomplete="off" placeholder="رمز العملة أو عنوان العقد…" />
        <button class="btn btn-primary" type="submit">بحث</button>
      </form>
      <div id="trade-picks" class="mini-list"></div>
    </section>`}
  `;

  if (!address) {
    mountPicker();
    return () => {
      controller.abort();
      walletUnsub?.();
    };
  }

  mountTrade(address);
  return () => {
    controller.abort();
    pageUnsub?.();
    walletUnsub?.();
  };

  /* ------------------------------ اختيار عملة ------------------------------ */

  function mountPicker() {
    const form = root.querySelector("#trade-search");
    const picks = root.querySelector("#trade-picks");
    let requestId = 0;

    picks.innerHTML = `<p class="muted small">جارٍ تحميل العملات الرائجة…</p>`;
    gecko.trendingTokens({ limit: 8, signal: controller.signal })
      .then((pools) => {
        if (controller.signal.aborted) return;
        if (!pools.length) {
          picks.innerHTML = `<p class="muted small">لا توجد عملات رائجة الآن. استخدم البحث أعلاه.</p>`;
          return;
        }
        picks.innerHTML = pools.map((pool) => `
          <a class="mini-row" href="#/trade/${encodeURIComponent(pool.baseTokenAddress)}">
            <span class="mini-symbol">${escapeHtml(pool.baseSymbol)}</span>
            <span class="mini-name">${fmtUsd(pool.priceUsd)} · ${fmtPct(pool.change24h)}</span>
            <span class="mini-action">تداول</span>
          </a>`).join("");
      })
      .catch(() => {
        picks.innerHTML = `<p class="muted small">تعذر تحميل القائمة. استخدم البحث أعلاه.</p>`;
      });

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const q = new FormData(event.currentTarget).get("q")?.toString().trim() || "";
      if (q.length < 2) {
        toast("أدخل حرفين على الأقل أو عنوان عقد كامل.", "info", 2600);
        return;
      }
      const id = ++requestId;
      picks.innerHTML = skeletonTable(3, 3);
      try {
        const items = await dex.search(q, { signal: controller.signal });
        if (id !== requestId) return;
        if (isAddress(q)) {
          window.location.hash = `#/trade/${encodeURIComponent(q)}`;
          return;
        }
        if (!items.length) {
          picks.innerHTML = `<p class="muted small">لا توجد نتائج على شبكة GRAM لهذا البحث.</p>`;
          return;
        }
        picks.innerHTML = items.slice(0, 8).map((item) => `
          <a class="mini-row" href="#/trade/${encodeURIComponent(item.token.address)}">
            <span class="mini-symbol">${escapeHtml(item.token.symbol)}</span>
            <span class="mini-name">${fmtUsd(item.priceUsd)} · سيولة ${fmtUsd(item.liquidityUsd, { compact: true })}</span>
            <span class="mini-action">تداول</span>
          </a>`).join("");
      } catch (error) {
        if (id !== requestId) return;
        picks.innerHTML = `<p class="muted small">${escapeHtml(describeApiError(error))}</p>`;
      }
    });
  }

  /* ------------------------------ صفحة العملة ------------------------------ */

  async function mountTrade(tokenAddress) {
    if (!isAddress(tokenAddress)) {
      root.querySelector("#trade-body").innerHTML = emptyState({
        icon: "!",
        title: "عنوان العملة غير صالح",
        hint: "يجب أن يبدأ العنوان بـ EQ أو UQ ويتكون من 48 حرفاً.",
      });
      return;
    }

    try {
      const [pairs, decimalsInfo] = await Promise.all([
        dex.tokenPairs(tokenAddress, { signal: controller.signal }),
        getTokenDecimals(tokenAddress).catch(() => null),
      ]);
      if (controller.signal.aborted) return;
      if (!pairs.length) {
        root.querySelector("#trade-body").innerHTML = emptyState({
          icon: "◇",
          title: "لا يوجد زوج سيولة مؤكد على GRAM",
          hint: "لن نعرض تداولاً لعملة لا يملكها زوج مؤكد في DexScreener.",
          action: `<a class="btn btn-ghost" href="#/explore">استكشاف العملات</a>`,
        });
        return;
      }
      pair = pairs[0];
      token = pair.token;
      const decimals = decimalsInfo?.decimals ?? null;
      store.rememberToken({ address: tokenAddress, symbol: token.symbol, name: token.name, pairAddress: pair.pairAddress });
      drawTrade({ decimals, decimalsOk: Boolean(decimalsInfo) });
    } catch (error) {
      if (controller.signal.aborted) return;
      root.querySelector("#trade-body").innerHTML = emptyState({
        icon: "!",
        title: "تعذر تحميل بيانات العملة",
        hint: escapeHtml(describeApiError(error)),
      });
    }
  }

  function unitsToDecimalString(units, decimals) {
    const base = 10n ** BigInt(decimals);
    const whole = units / base;
    const fraction = units % base;
    if (fraction === 0n) return whole.toString();
    const fractionText = fraction.toString().padStart(decimals, "0").replace(/0+$/, "");
    return `${whole}.${fractionText}`;
  }

  function drawTrade({ decimals, decimalsOk }) {
    const body = root.querySelector("#trade-body");
    const slippage = store.get().slippage;
    body.innerHTML = `
      <div class="trade-layout">
        <section class="panel trade-form" aria-labelledby="trade-token-title">
          <header class="trade-head">
            <div class="token-identity compact">
              ${token.imageUrl ? `<img class="token-avatar small" src="${escapeHtml(token.imageUrl)}" alt="" loading="lazy" onerror="this.style.display='none'; this.nextElementSibling.style.display='flex';" /><div class="token-avatar small" aria-hidden="true" style="display:none">${escapeHtml((token.symbol || "?").slice(0, 3))}</div>` : `<div class="token-avatar small" aria-hidden="true">${escapeHtml((token.symbol || "?").slice(0, 3))}</div>`}
              <div>
                <h2 id="trade-token-title">${escapeHtml(token.symbol)} <span class="muted small">${escapeHtml(token.name)}</span></h2>
                <div class="token-address">
                  <span class="mono small" dir="ltr">${escapeHtml(shortAddress(token.address, 8, 6))}</span>
                  <button class="btn-icon" type="button" id="copy-token" title="نسخ العنوان" aria-label="نسخ العنوان">⧉</button>
                </div>
              </div>
            </div>
            <div class="token-price compact">
              <strong class="mono">${fmtUsd(pair.priceUsd)}</strong>
              <span class="pill ${pctClass(pair.change24h)} mono" dir="ltr" style="unicode-bidi:isolate;">${fmtPct(pair.change24h)}</span>
            </div>
            <a class="link small" href="#/token/${encodeURIComponent(token.address)}">التحليل الفني ←</a>
          </header>

          <div class="segmented" role="tablist" aria-label="نوع العملية">
            <button type="button" class="segment is-active" data-side="buy" role="tab" aria-selected="true">شراء بـ GRAM</button>
            <button type="button" class="segment" data-side="sell" role="tab" aria-selected="false">بيع مقابل GRAM</button>
          </div>

          <label class="field">
            <span class="field-label" id="amount-label">المبلغ بـ GRAM</span>
            <span id="balance-indicator" class="balance-indicator">المتاح: —</span>
            <div class="input-wrap">
              <input id="amount-input" type="text" inputmode="decimal" autocomplete="off" placeholder="1.0" aria-describedby="amount-hint" />
              <button type="button" class="btn-max" id="max-button" disabled>الكل</button>
              <span class="input-suffix" id="amount-suffix">GRAM</span>
            </div>
            <span class="field-hint" id="amount-hint">الحد الأدنى 0.05 GRAM · الحد الأقصى ${MAX_BUY_TON.toLocaleString("en-US")} GRAM.</span>
          </label>

          <div class="chips" id="quick-amounts" aria-label="مبالغ سريعة">
            ${["1", "5", "10"].map((value) => `<button type="button" class="chip" data-amount="${value}">${value} GRAM</button>`).join("")}
          </div>

          <div class="field">
            <span class="field-label">الانزلاق المسموح</span>
            <div class="chips" id="slippage-chips" role="group" aria-label="الانزلاق">
              ${SLIPPAGE_OPTIONS.map((option) => `<button type="button" class="chip ${Math.abs(option.value - slippage) < 1e-9 ? "is-active" : ""}"
                data-slippage="${option.value}" aria-pressed="${Math.abs(option.value - slippage) < 1e-9}">${option.label}</button>`).join("")}
            </div>
            <span class="field-hint">الحد الأدنى للاستلام يُحسب من quote المزود وليس قيمة عشوائية.</span>
          </div>

          <button type="button" class="btn btn-primary btn-block" id="quote-button">احصل على عرض السعر</button>

          ${decimalsOk
            ? `<p class="ok-note">✓ تم التحقق من decimals العملة (${decimals}) عبر STON.fi.</p>`
            : `<p class="danger-note">تعذر التحقق من decimals العملة من STON.fi — التداول عليها غير آمن ومعطّل.</p>`}

          <div id="quote-area" class="quote-area"></div>
        </section>

        <aside class="panel trade-side" aria-labelledby="wallet-title">
          <h2 id="wallet-title">المحفظة والشبكة</h2>
          <div id="wallet-state" class="wallet-state"></div>

          <h3>حدود الأمان في هذه الصفحة</h3>
          <ul class="checklist">
            <li>لا نطلب أبداً Seed Phrase أو Private Key.</li>
            <li>لا توجد صفقات تلقائية؛ كل معاملة تحتاج توقيعك.</li>
            <li>الانزلاق والحد الأدنى للاستلام من quote رسمي.</li>
            <li>يُرفض أي Router أو Proxy GRAM لا يطابق العنوان الرسمي.</li>
            <li>${EXECUTION_ENABLED ? "الإرسال مفعّل بعد المراجعة." : "الإرسال إلى المحفظة معطّل في هذا الإصدار."}</li>
          </ul>

          <div class="safety-box">
            <strong>قبل أي توقيع</strong>
            <p>راجع عنوان العقد والشبكة (Mainnet) وقيمة الاستلام الدنيا داخل محفظتك. لا تتابع إذا ظهر عنوان مختلف.</p>
          </div>
        </aside>
      </div>
    `;

    let side = "buy";
    let slippageValue = slippage;

    const amountInput = body.querySelector("#amount-input");
    const amountLabel = body.querySelector("#amount-label");
    const amountSuffix = body.querySelector("#amount-suffix");
    const amountHint = body.querySelector("#amount-hint");
    const balanceIndicator = body.querySelector("#balance-indicator");
    const maxButton = body.querySelector("#max-button");
    const quoteButton = body.querySelector("#quote-button");
    const quoteArea = body.querySelector("#quote-area");
    const quickAmounts = body.querySelector("#quick-amounts");

    let tokenDecimals = decimals ?? null;
    let tonBalance = 0n;
    let tokenBalance = 0n;

    async function fetchTonBalance(address) {
      const res = await fetch(`${TONAPI_BASE}/accounts/${encodeURIComponent(address)}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      return BigInt(data.balance || "0");
    }

    async function fetchJettonBalance(address, tokenAddress) {
      const res = await fetch(`${TONAPI_BASE}/accounts/${encodeURIComponent(address)}/jettons?currencies=ton`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      const jetton = (data.balances || []).find((j) => j.jetton?.address?.toLowerCase() === tokenAddress.toLowerCase());
      return jetton ? BigInt(jetton.balance || "0") : 0n;
    }

    async function refreshBalances(address) {
      tonBalance = 0n;
      tokenBalance = 0n;
      if (!address) {
        updateBalanceDisplay();
        return;
      }
      try {
        const [t, j] = await Promise.all([fetchTonBalance(address), fetchJettonBalance(address, token.address)]);
        tonBalance = t;
        tokenBalance = j;
      } catch (e) {
        console.log("Failed to fetch trade balances:", e.message);
      }
      updateBalanceDisplay();
    }

    function updateBalanceDisplay() {
      if (!balanceIndicator || !maxButton) return;
      if (side === "buy") {
        const available = Math.max(0, Number(tonBalance) / 1e9 - GAS_RESERVE_TON);
        balanceIndicator.textContent = `المتاح: ${available.toFixed(4)} GRAM`;
        maxButton.disabled = tonBalance <= BigInt(Math.round(GAS_RESERVE_TON * 1e9));
      } else {
        const dec = Number(tokenDecimals) || 9;
        const human = Number(tokenBalance) / 10 ** dec;
        balanceIndicator.textContent = `المتاح: ${human.toLocaleString(undefined, { maximumFractionDigits: dec })} ${escapeHtml(token.symbol)}`;
        maxButton.disabled = tokenBalance <= 0n;
      }
    }

    function invalidate() {
      quote = null;
      quoteKey = "";
      preview = null;
      quoteArea.innerHTML = `<p class="muted small">عدّل المبلغ ثم اطلب عرض سعر جديد.</p>`;
    }

    function setSide(next) {
      side = next;
      for (const segment of body.querySelectorAll("[data-side]")) {
        const active = segment.dataset.side === side;
        segment.classList.toggle("is-active", active);
        segment.setAttribute("aria-selected", String(active));
      }
      amountLabel.textContent = side === "buy" ? "المبلغ بـ GRAM" : `المبلغ بـ ${token.symbol}`;
      amountSuffix.textContent = side === "buy" ? "GRAM" : token.symbol;
      amountHint.textContent = side === "buy"
        ? `الحد الأدنى 0.05 GRAM · الحد الأقصى ${MAX_BUY_TON.toLocaleString("en-US")} GRAM.`
        : `أدخل كمية ${token.symbol} التي تريد بيعها (${decimals ?? "?"} منازل عشرية).`;
      quickAmounts.hidden = side !== "buy";
      amountInput.value = "";
      updateBalanceDisplay();
      invalidate();
    }

    for (const segment of body.querySelectorAll("[data-side]")) {
      segment.addEventListener("click", () => setSide(segment.dataset.side));
    }

    for (const chip of quickAmounts.querySelectorAll("[data-amount]")) {
      chip.addEventListener("click", () => {
        amountInput.value = chip.dataset.amount;
        invalidate();
        amountInput.focus();
      });
    }

    maxButton.addEventListener("click", () => {
      if (side === "buy") {
        const available = tonBalance > GAS_RESERVE_NANO ? tonBalance - GAS_RESERVE_NANO : 0n;
        amountInput.value = unitsToDecimalString(available, NANO);
      } else {
        const dec = Number(tokenDecimals) || 9;
        amountInput.value = unitsToDecimalString(tokenBalance, dec);
      }
      invalidate();
      amountInput.focus();
    });

    for (const chip of body.querySelectorAll("[data-slippage]")) {
      chip.addEventListener("click", () => {
        slippageValue = Number(chip.dataset.slippage);
        store.patch({ slippage: slippageValue });
        for (const other of body.querySelectorAll("[data-slippage]")) {
          const active = other === chip;
          other.classList.toggle("is-active", active);
          other.setAttribute("aria-pressed", String(active));
        }
        invalidate();
      });
    }

    amountInput.addEventListener("input", invalidate);
    body.querySelector("#copy-token").addEventListener("click", () => copyText(token.address, "تم نسخ عنوان العملة."));

    quoteButton.addEventListener("click", async () => {
      if (isSubmitting) return;
      if (!decimalsOk) {
        toast("لا يمكن التسعير: decimals العملة غير مؤكدة لدى STON.fi.", "error");
        return;
      }
      isSubmitting = true;
      const amount = amountInput.value.trim();
      const key = `${side}:${amount}:${slippageValue}`;
      if (quote && quoteKey === key) return;
      setBusy(quoteButton, true, "جارٍ طلب عرض السعر…");
      quoteArea.innerHTML = `<div class="state state-loading"><span class="spinner" aria-hidden="true"></span><span>جارٍ التسعير عبر STON.fi…</span></div>`;
      try {
        const next = await quoteSwap({
          side,
          tokenAddress: token.address,
          amount,
          slippage: slippageValue,
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        quote = next;
        quoteKey = key;
        preview = null;
        drawQuote();
      } catch (error) {
        quote = null;
        quoteKey = "";
        quoteArea.innerHTML = `<div class="banner banner-error small" role="alert">${escapeHtml(describeApiError(error))}</div>`;
      } finally {
        isSubmitting = false;
if (!controller.signal.aborted) setBusy(quoteButton, false);
      }
    });

    function drawQuote() {
      if (!quote) return;
      const isBuy = quote.side === "buy";
      quoteArea.innerHTML = `
        <div class="quote-card">
          <header class="quote-head">
            <h3>عرض السعر (quote)</h3>
            <span class="tag">${isBuy ? "GRAM → " + escapeHtml(token.symbol) : escapeHtml(token.symbol) + " → GRAM"}</span>
          </header>
          <dl class="quote-list">
            <div><dt>تدفع</dt><dd class="mono">${escapeHtml(amountInput.value)} ${isBuy ? "GRAM" : escapeHtml(token.symbol)}</dd></div>
            <div><dt>تستلم (تقديري)</dt><dd class="mono">${quote.receiveHuman} ${isBuy ? escapeHtml(token.symbol) : "GRAM"}</dd></div>
            <div><dt>الحد الأدنى للاستلام</dt><dd class="mono emphasis">${quote.minReceiveHuman} ${isBuy ? escapeHtml(token.symbol) : "GRAM"}</dd></div>
            <div><dt>الانزلاق</dt><dd class="mono">${(quote.slippage * 100).toFixed(2)}%</dd></div>
            <div><dt>تأثير السعر</dt><dd class="mono">${quote.priceImpact === null ? "—" : `${(quote.priceImpact * 100).toFixed(4)}%`}</dd></div>
            <div><dt>رسوم المزود</dt><dd class="mono">${quote.feeHuman ? `${quote.feeHuman} ${isBuy ? escapeHtml(token.symbol) : "GRAM"}` : "—"}${quote.feePercent ? ` · ${(quote.feePercent * 100).toFixed(2)}%` : ""}</dd></div>
            <div><dt>Router</dt><dd class="mono tiny" dir="ltr">${escapeHtml(shortAddress(quote.routerAddress, 8, 6))}</dd></div>
            <div><dt>المجمع</dt><dd class="mono tiny" dir="ltr">${escapeHtml(shortAddress(quote.poolAddress, 8, 6))}</dd></div>
          </dl>
          ${quote.warnings.length ? `<ul class="warn-list">${quote.warnings.map((warning) => `<li>${escapeHtml(warning)}</li>`).join("")}</ul>` : ""}
          <p class="muted tiny">حُسب العرض ${new Date(quote.quotedAt).toLocaleTimeString("ar", { hour: "2-digit", minute: "2-digit" })} · صالح لوقت قصير، أعد التسعير إذا تغيّر السوق.</p>
          <button type="button" class="btn btn-ghost btn-block" id="preview-button">معاينة المعاملة (بدون توقيع)</button>
          <div id="preview-area"></div>
        </div>
      `;
      quoteArea.querySelector("#preview-button").addEventListener("click", async (event) => {
        const button = event.currentTarget;
        const state = currentWallet();
        if (!state.address) {
          toast("اتصل بمحفظتك أولاً لبناء معاينة المعاملة.", "error");
          return;
        }
        if (!state.isMainnet) {
          toast("الشبكة الحالية ليست Mainnet. بدّل الشبكة من محفظتك ثم أعد المحاولة.", "error");
          return;
        }
        if (Date.now() - quote.quotedAt > QUOTE_TTL_MS) {
          toast("انتهت صلاحية العرض. اطلب عرض سعر جديد.", "error");
          invalidate();
          return;
        }
        setBusy(button, true, "جارٍ بناء المعاملة…");
        try {
          const tx = await buildSwapTransaction({
            quote,
            walletAddress: state.address,
            askJettonWallet: quote.receiveJettonWallet,
            offerJettonWallet: quote.offerJettonWallet,
          });
          preview = tx;
          drawPreview();
        } catch (error) {
          quoteArea.querySelector("#preview-area").innerHTML =
            `<div class="banner banner-error small" role="alert">${escapeHtml(describeApiError(error))}</div>`;
        } finally {
          setBusy(button, false);
        }
      });
    }

    function drawPreview() {
      const area = quoteArea.querySelector("#preview-area");
      if (!area || !preview) return;
      const message = preview.messages[0];
      area.innerHTML = `
        <div class="tx-card">
          <h4>تفاصيل المعاملة قبل التوقيع</h4>
          <dl class="quote-list">
            <div><dt>الشبكة</dt><dd class="mono">GRAM Mainnet (${preview.network})</dd></div>
            <div><dt>المرسل إليه</dt><dd class="mono tiny" dir="ltr">${escapeHtml(message.address)}</dd></div>
            <div><dt>القيمة المرفقة</dt><dd class="mono">${preview.meta.valueTon} GRAM</dd></div>
            <div><dt>حجم الحمولة</dt><dd class="mono">${preview.meta.payloadBytes} بايت</dd></div>
            <div><dt>صالح حتى</dt><dd class="mono">${new Date(preview.validUntil * 1000).toLocaleTimeString("ar", { hour: "2-digit", minute: "2-digit" })}</dd></div>
          </dl>
          <p class="muted tiny">هذه معاينة فقط. لم يُوقَّع أي شيء ولم يُرسَل أي شيء إلى الشبكة.</p>
          <button type="button" class="btn btn-primary btn-block" id="execute-button">تأكيد وإرسال المعاملة</button>
          <span id="execute-status" class="execute-status muted small"></span>
        </div>
      `;
      area.querySelector("#execute-button").addEventListener("click", executeSwap);
    }

    async function executeSwap() {
      if (isSubmitting) return;
      const state = currentWallet();
      if (!state.address) {
        toast("اتصل بمحفظتك أولاً لتوقيع المعاملة.", "error");
        return;
      }
      if (!state.isMainnet) {
        toast("الشبكة الحالية ليست Mainnet. بدّل الشبكة من محفظتك ثم أعد المحاولة.", "error");
        return;
      }
      if (!preview || !quote) {
        toast("لا توجد معاملة معدة للإرسال. اطلب عرض سعر أولاً.", "error");
        return;
      }
      if (Date.now() - quote.quotedAt > QUOTE_TTL_MS) {
        toast("انتهت صلاحية عرض السعر، اضغط للحصول على عرض سعر جديد", "error");
        invalidate();
        return;
      }
      if (quote.side === "sell" && tonBalance < GAS_RESERVE_NANO) {
        toast("رصيد TON غير كافٍ لرسوم الشبكة؛ يلزم 0.25 TON على الأقل", "error");
        return;
      }
      isSubmitting = true;

      const btn = quoteArea.querySelector("#execute-button");
      const statusEl = quoteArea.querySelector("#execute-status");
      setBusy(btn, true, "جارٍ التنفيذ...");
      statusEl.textContent = "بانتظار تأكيد المعاملة في المحفظة…";
      void notifyRingAlert({ event: "trade_signature_requested", side: quote?.side, token: quote?.tokenAddress, amount: amountInput?.value }).catch(() => {});
      statusEl.className = "execute-status muted small";

      void notifyUnified({
        type: "SIGN_REQUEST",
        status: "Awaiting wallet confirmation",
        address: quote?.tokenAddress,
        symbol: token?.symbol || "—",
        amount: amountInput?.value,
      }).catch(() => {});

      try {
        const ui = await getTonConnect();
        const result = await ui.sendTransaction({
          validUntil: preview.validUntil,
          messages: preview.messages.map((message) => ({
            address: message.address,
            amount: String(message.amount),
            payload: message.payload,
          })),
        });

        statusEl.textContent = "تم إرسال المعاملة بنجاح إلى الشبكة!";
        statusEl.className = "execute-status ok-note small";
        toast("تم إرسال المعاملة بنجاح إلى الشبكة!", "success", 4000);
        void notifyRingAlert({ event: "trade_sent", side: quote?.side, token: quote?.tokenAddress, txRef: typeof result?.boc === "string" ? result.boc.slice(0, 24) : null }).catch(() => {});
        void notifyUnified({
          type: quote?.side === "buy" ? "BUY" : "SELL",
          status: "Trade sent",
          address: quote?.tokenAddress,
          symbol: token?.symbol || "—",
          txRef: typeof result?.boc === "string" ? result.boc.slice(0, 24) : null,
        }).catch(() => {});

        await refreshBalances(state.address);
      } catch (error) {
        statusEl.textContent = `فشل الإرسال: ${error.message}`;
        statusEl.className = "execute-status danger-note small";
        toast(error?.message || "فشل إرسال المعاملة.", "error", 5000);
        void notifyRingAlert({ event: "trade_failed", side: quote?.side, token: quote?.tokenAddress, error: error?.message }).catch(() => {});
        void notifyUnified({
          type: "SIGN_REQUEST",
          status: `Trade failed: ${error?.message || "unknown"}`,
          address: quote?.tokenAddress,
          symbol: token?.symbol || "—",
        }).catch(() => {});
      } finally {
        isSubmitting = false;
setBusy(btn, false);
      }
    }

    function paintWallet(state) {
      const el = body.querySelector("#wallet-state");
      if (!el) return;
      if (!state.address) {
        el.innerHTML = `<p class="muted small">لم يُتصل بأي محفظة. يمكنك التسعير ومعاينة المعاملة، لكن بناء المعاملة يتطلب اتصال محفظة على Mainnet.</p>
          <button type="button" class="btn btn-ghost btn-block" id="trade-connect">اتصال المحفظة</button>`;
        el.querySelector("#trade-connect")?.addEventListener("click", async () => {
          const { connectWallet } = await import("../lib/wallet.js");
          try {
            await connectWallet();
          } catch (error) {
            toast(error?.message || "تعذر فتح نافذة المحافظ.", "error");
          }
        });
        refreshBalances(null);
        return;
      }
      el.innerHTML = `<dl class="quote-list compact">
        <div><dt>العنوان</dt><dd class="mono tiny" dir="ltr">${escapeHtml(shortAddress(state.address, 8, 6))}</dd></div>
        <div><dt>الشبكة</dt><dd class="mono ${state.isMainnet ? "up" : "down"}" dir="ltr" style="unicode-bidi:isolate;">${escapeHtml(networkLabel(state.chain))}</dd></div>
      </dl>
      ${state.isMainnet ? `<p class="ok-note">✓ متصل بـ Mainnet — يمكن معاينة المعاملة.</p>`
        : `<p class="danger-note">الشبكة ليست Mainnet. معاينة المعاملة وبناؤها معطّلان حتى تبدّل الشبكة.</p>`}`;
      refreshBalances(state.address);
    }

    paintWallet(currentWallet());
    walletUnsub = onWalletChange(paintWallet);
  }
}

function isAddress(value) {
  return /^(EQ|UQ)[A-Za-z0-9_-]{46}$/.test(String(value || "").trim());
}
