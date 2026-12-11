/* صفحة الحساب: تعرض معلومات المحفظة المتصلة عبر TonConnect والرصيد بتصميم Tonkeeper. */

import "./auth.css";
import { currentWallet, onWalletChange, disconnectWallet } from "../lib/wallet.js";
import { escapeHtml, shortAddress } from "../lib/format.js";
import { emptyState, errorState, spinner, toast } from "../lib/ui.js";

const TONAPI_BASE = "https://tonapi.io/v2";
const STONFI_BASE = "https://api.ston.fi/v1";
const GECKO_BASE = "https://api.geckoterminal.com/api/v2";
const DEXSCREENER_BASE = "https://api.dexscreener.com/latest/dex";

// Build version for cache busting verification
const BUILD_VERSION = "v2.2.28";

// TON native token contract address (Friendly format for APIs)
const TON_CONTRACT_FRIENDLY = "EQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAM9c";

/**
 * Convert any TON address to Raw format (0:...) for consistent internal matching.
 */
function toRaw(address) {
  if (!address) return "";
  const addr = String(address).trim();
  if (/^[0-9]+:/.test(addr)) return addr.toLowerCase();
  try {
    // Using a simple conversion without @ton/ton dependency for now
    // In production, use Address.parse(addr).toRawString()
    return addr.toLowerCase();
  } catch {
    return addr.toLowerCase();
  }
}

/**
 * Normalize any TON address (EQ/UQ/raw) to raw lowercase (workchain:hex)
 * for consistent matching across price sources.
 */
function normalizeTonAddress(address) {
  if (!address) return "";
  const addr = String(address).trim();
  if (/^[0-9]+:[0-9a-fA-F]+$/.test(addr)) return addr.toLowerCase();
  try {
    const b64 = addr.replace(/-/g, "+").replace(/_/g, "/");
    const pad = b64.length % 4 === 0 ? "" : "=".repeat(4 - (b64.length % 4));
    const binary = atob(b64 + pad);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    if (bytes.length < 36) return addr.toLowerCase();
    const workchain = bytes[1] > 127 ? bytes[1] - 256 : bytes[1];
    const hash = bytes.slice(2, 34);
    const hex = Array.from(hash).map(b => b.toString(16).padStart(2, "0")).join("");
    return `${workchain}:${hex}`;
  } catch {
    return addr.toLowerCase();
  }
}

/**
 * Convert any TON address to Friendly format (EQ.../UQ...) for display and API calls.
 */
function crc16Ton(data) {
  let crc = 0x0000;
  for (let i = 0; i < data.length; i++) {
    crc ^= data[i] << 8;
    for (let j = 0; j < 8; j++) {
      if (crc & 0x8000) crc = ((crc << 1) ^ 0x1021) & 0xffff;
      else crc = (crc << 1) & 0xffff;
    }
  }
  return crc;
}

function toFriendly(address) {
  if (!address) return "";
  const addr = String(address).trim();
  if (/^(EQ|UQ)/.test(addr)) return addr;
  const m = addr.match(/^(-?\d+):([0-9a-fA-F]{64})$/);
  if (!m) return addr;
  const wc = parseInt(m[1], 10);
  const hash = m[2];
  const bytes = new Uint8Array(36);
  bytes[0] = 0x11; // bounceable
  bytes[1] = wc < 0 ? wc + 256 : wc;
  for (let i = 0; i < 32; i++) bytes[2 + i] = parseInt(hash.slice(i * 2, i * 2 + 2), 16);
  const crc = crc16Ton(bytes.slice(0, 34));
  bytes[34] = crc >> 8;
  bytes[35] = crc & 0xff;
  let bin = "";
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/**
 * Shorten Friendly address for display (UQAb...xyz1)
 */
function shortenFriendly(address, prefix = 4, suffix = 4) {
  const addr = toFriendly(address);
  if (addr.length <= prefix + suffix + 1) return addr;
  return `${addr.slice(0, prefix)}…${addr.slice(-suffix)}`;
}

/**
 * Format balance compactly: 1e9→B, 1e6→M, 1e3→K, else 2 decimals max
 */
function formatCompactBalance(num) {
  if (num === null || num === undefined || isNaN(num)) return "—";
  if (num >= 1e9) return (num / 1e9).toFixed(2).replace(/\.00$/, "") + "B";
  if (num >= 1e6) return (num / 1e6).toFixed(2).replace(/\.00$/, "") + "M";
  if (num >= 1e3) return (num / 1e3).toFixed(2).replace(/\.00$/, "") + "K";
  if (num >= 100) return num.toFixed(0);
  if (num >= 1) return num.toFixed(2).replace(/\.?0+$/, "");
  if (num > 0) return num.toFixed(4).replace(/\.?0+$/, "");
  return "0";
}

/**
 * Smart USD formatting based on value magnitude
 */
function formatSmartUsd(val) {
  if (val === null || val === undefined || isNaN(val)) return "— $";
  if (val === 0) return "0 $";
  if (val > 0 && val < 0.01) return "<$0.01";
  if (val >= 1) return "$" + val.toFixed(2);
  if (val >= 0.01) return "$" + val.toFixed(2);
  return "$" + val.toFixed(2);
}

/**
 * Parse a 24h percent change value that may be a string like "−2.45%" or "+5.12%"
 * into a finite number. Returns null when no valid number is present.
 */
function parsePercentChange(val) {
  if (val === null || val === undefined) return null;
  if (typeof val === "number") return Number.isFinite(val) ? val : null;
  let s = String(val).trim();
  if (!s) return null;
  // Normalize unicode minuses/en-dashes and strip +, %, spaces
  s = s.replace(/[\u2212\u2013\u2014]/g, "-");
  s = s.replace(/%/g, "").replace(/\+/g, "").trim();
  if (!s) return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

/**
 * Format 24h change with color
 */
function formatChange24h(change) {
  if (change === null || change === undefined || isNaN(change)) return "";
  const n = Number(change);
  if (n === 0) {
    return `<span dir="ltr" style="color:#9ca3af;white-space:nowrap;unicode-bidi:isolate">0.00%</span>`;
  }
  const sign = n > 0 ? "+" : "";
  const color = n > 0 ? "#22c55e" : "#ef4444";
  return `<span dir="ltr" style="color:${color};white-space:nowrap;unicode-bidi:isolate">${sign}${n.toFixed(2)}%</span>`;
}

/**
 * Fetch native GRAM price and 24h change with multiple fallbacks
 * Returns { priceUsd, change24h }
 */
async function fetchNativePrice() {
  // Priority 1: TonAPI rates
  try {
    const res = await fetch(`${TONAPI_BASE}/rates?tokens=ton&currencies=usd`);
    if (res.ok) {
      const data = await res.json();
      const rates = data.rates?.ton || data.rates?.TON;
      if (rates?.prices?.USD) {
        return {
          priceUsd: Number(rates.prices.USD),
          change24h: parsePercentChange(rates.diff_24h?.USD),
          source: "TonAPI"
        };
      }
    }
  } catch {}

  // Priority 2: STON.fi
  try {
    const res = await fetch(`${STONFI_BASE}/assets`);
    if (res.ok) {
      const data = await res.json();
      for (const asset of data.asset_list || []) {
        if (asset.contract_address?.toLowerCase() === TON_CONTRACT_FRIENDLY.toLowerCase()) {
          const price = asset.dex_usd_price ?? asset.third_party_usd_price ?? asset.third_party_price_usd;
          if (price) {
            return {
              priceUsd: Number(price),
              change24h: parsePercentChange(asset.price_change_24h ?? asset.price_change_percent_24h),
              source: "STON.fi"
            };
          }
        }
      }
    }
  } catch {}

  // Priority 3: DexScreener search for TON/USDT
  try {
    const res = await fetch(`${DEXSCREENER_BASE}/search?q=TON`);
    if (res.ok) {
      const data = await res.json();
      for (const pair of data.pairs || []) {
        if (pair.chainId !== "ton") continue;
        const base = pair.baseToken?.address;
        const quote = pair.quoteToken?.address;
        const isTonBase = base === "ton";
        const isTonQuote = quote === "ton";
        const stableSymbol = isTonBase ? pair.quoteToken?.symbol : pair.baseToken?.symbol;
        if ((isTonBase || isTonQuote) && stableSymbol && /USDT|USDC|USD/.test(stableSymbol)) {
          return {
            priceUsd: Number(pair.priceUsd),
            change24h: parsePercentChange(pair.priceChange?.h24),
            source: "DexScreener"
          };
        }
      }
    }
  } catch {}

  // Priority 4: GeckoTerminal trending pools
  try {
    const res = await fetch(`${GECKO_BASE}/networks/ton/trending_pools?page=1&include=base_token,quote_token`, {
      headers: { accept: "application/json;version=20230302" }
    });
    if (res.ok) {
      const data = await res.json();
      for (const pool of data.data || []) {
        const attrs = pool.attributes || {};
        const name = attrs.name || "";
        const parts = name.split("/").map(s => s.trim().toUpperCase());
        if ((parts[0] === "TON" || parts[0] === "GRAM") && /USDT|USDC|USD/.test(parts[1])) {
          return {
            priceUsd: Number(attrs.base_token_price_usd),
            change24h: parsePercentChange(attrs.price_change_percentage?.h24),
            source: "GeckoTerminal"
          };
        }
        if ((parts[1] === "TON" || parts[1] === "GRAM") && /USDT|USDC|USD/.test(parts[0])) {
          return {
            priceUsd: Number(attrs.quote_token_price_usd),
            change24h: parsePercentChange(attrs.price_change_percentage?.h24),
            source: "GeckoTerminal"
          };
        }
      }
    }
  } catch {}

  return { priceUsd: null, change24h: null, source: "none" };
}

/**
 * Fetch STON.fi prices and 24h changes for jettons (returns map by Raw address)
 */
async function fetchStonfiJettonData() {
  try {
    const res = await fetch(`${STONFI_BASE}/assets`);
    if (!res.ok) return { prices: {}, changes: {} };
    const data = await res.json();
    const prices = {};
    const changes = {};
    for (const asset of data.asset_list || []) {
      const rawAddr = normalizeTonAddress(asset.contract_address);
      if (!rawAddr) continue;
      const price = asset.dex_usd_price ?? asset.third_party_usd_price ?? asset.third_party_price_usd;
      if (price) prices[rawAddr] = Number(price);
      const change = asset.price_change_24h ?? asset.price_change_percent_24h;
      if (change !== undefined && change !== null) changes[rawAddr] = Number(change);
    }
    return { prices, changes };
  } catch {
    return { prices: {}, changes: {} };
  }
}

/**
 * Fetch DexScreener batch prices and 24h changes for multiple tokens
 * Returns { prices: {rawAddr: priceUsd}, changes: {rawAddr: change24h} }
 */
async function fetchDexScreener(addresses) {
  try {
    const friendlyAddrs = addresses
      .map(toFriendly)
      .filter(Boolean)
      .slice(0, 30);
    if (!friendlyAddrs.length) return { prices: {}, changes: {} };

    const res = await fetch(`${DEXSCREENER_BASE}/tokens/${friendlyAddrs.join(",")}`);
    if (!res.ok) return { prices: {}, changes: {} };
    const data = await res.json();

    const prices = {};
    const changes = {};
    for (const pair of data.pairs || []) {
      if (pair.chainId !== "ton") continue;
      const baseAddr = pair.baseToken?.address;
      const quoteAddr = pair.quoteToken?.address;
      const priceUsd = Number(pair.priceUsd);
      const change24h = pair.priceChange?.h24;
      const liquidityUsd = Number(pair.liquidity?.usd || 0);
      if (!baseAddr || !priceUsd || liquidityUsd < 100) continue;

      const jettonAddr = baseAddr === "ton" ? quoteAddr : baseAddr;
      if (!jettonAddr || jettonAddr === "ton") continue;

      const rawAddr = normalizeTonAddress(jettonAddr);
      // Keep highest liquidity pair
      if (!prices[rawAddr] || liquidityUsd > prices[rawAddr].liquidity) {
        prices[rawAddr] = { priceUsd, liquidity: liquidityUsd };
        if (change24h !== undefined && change24h !== null) {
          const parsed = parsePercentChange(change24h);
          if (parsed !== null) changes[rawAddr] = parsed;
        }
      }
    }

    const resultPrices = {};
    const resultChanges = {};
    for (const [addr, data] of Object.entries(prices)) {
      resultPrices[addr] = data.priceUsd;
    }
    for (const [addr, change] of Object.entries(changes)) {
      resultChanges[addr] = change;
    }
    return { prices: resultPrices, changes: resultChanges };
  } catch {
    return { prices: {}, changes: {} };
  }
}

/**
 * Fetch GeckoTerminal multi-token prices (fallback)
 * Returns { prices: {rawAddr: priceUsd} }
 */
async function fetchGeckoTerminal(addresses) {
  try {
    const list = [...new Set(addresses.filter(Boolean))].slice(0, 30);
    if (!list.length) return { prices: {}, changes: {} };
    const res = await fetch(`${GECKO_BASE}/networks/ton/tokens/multi/${list.join(",")}`, {
      headers: { accept: "application/json" }
    });
    if (!res.ok) return { prices: {}, changes: {} };
    const data = await res.json();
    const prices = {};
    const changes = {};
    for (const item of data.data || []) {
      const rawId = String(item.id || "");
      const addr = rawId.replace(/^ton:/, "").replace(/^ton_/, "");
      const priceUsd = Number(item.attributes?.price_usd) || null;
      const norm = normalizeTonAddress(addr);
      if (addr && priceUsd) prices[norm] = priceUsd;
      const ch = parsePercentChange(item.attributes?.price_change_percentage?.h24 ?? item.attributes?.price_change_24h);
      if (ch !== null) changes[norm] = ch;
    }
    return { prices, changes };
  } catch {
    return { prices: {}, changes: {} };
  }
}

/**
 * Fetch account info from TonAPI
 */
async function fetchAccount(address) {
  const res = await fetch(`${TONAPI_BASE}/accounts/${encodeURIComponent(address)}`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

/**
 * Fetch jettons with USD prices from TonAPI
 */
async function fetchJettons(address) {
  const res = await fetch(`${TONAPI_BASE}/accounts/${encodeURIComponent(address)}/jettons?currencies=usd`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

/**
 * Build token row data with all price sources merged
 */
function buildTokenRow(jetton, nativePriceUsd, stonfiData, dexData, geckoData) {
  const balance = BigInt(jetton.balance || "0");
  const decimals = Number(jetton.jetton?.decimals || 9);
  const symbol = jetton.jetton?.symbol || "—";
  const name = jetton.jetton?.name || "Unknown";
  const address = jetton.jetton?.address || "";
  const image = jetton.jetton?.image || null;
  const verification = jetton.jetton?.verification || "none";
  const rawAddr = normalizeTonAddress(address);
  const balanceHuman = Number(balance) / 10 ** decimals;

  // Price priority: TonAPI → STON.fi → DexScreener → GeckoTerminal
  let priceUsd = jetton.jetton?.price?.prices?.USD ?? null;
  let priceSource = "TonAPI";
  let change24h = parsePercentChange(jetton.jetton?.price?.diff_24h?.USD);

  if (priceUsd === null) {
    priceUsd = stonfiData.prices[rawAddr] ?? null;
    if (priceUsd) priceSource = "STON.fi";
    const stonfiChange = parsePercentChange(stonfiData.changes[rawAddr]);
    if (stonfiChange !== null) change24h = stonfiChange;
  }

  if (priceUsd === null || change24h === null) {
    const dexPrice = dexData.prices[rawAddr] ?? null;
    if (dexPrice !== null) {
      if (priceUsd === null) {
        priceUsd = dexPrice;
        priceSource = "DexScreener";
      }
    }
    const dexChange = parsePercentChange(dexData.changes[rawAddr]);
    if (dexChange !== null) change24h = dexChange;
  }

  if (priceUsd === null || change24h === null) {
    const geckoPrice = geckoData.prices[rawAddr] ?? null;
    if (geckoPrice !== null && priceUsd === null) {
      priceUsd = geckoPrice;
      priceSource = "GeckoTerminal";
    }
    const geckoChange = parsePercentChange(geckoData.changes?.[rawAddr]);
    if (geckoChange !== null) change24h = geckoChange;
  }

  const valueUsd = balanceHuman > 0 && priceUsd ? balanceHuman * priceUsd : 0;
  const hasPrice = priceUsd !== null && priceUsd > 0 && valueUsd > 0;

  return {
    symbol,
    name,
    address,
    image,
    verification,
    balance: balanceHuman,
    balanceRaw: balanceHuman,
    decimals,
    priceUsd,
    change24h,
    valueUsd,
    hasPrice,
    priceSource,
    isNative: false
  };
}

/**
 * Build native GRAM row data
 */
function buildNativeRow(tonBalanceHuman, nativePrice) {
  const valueUsd = tonBalanceHuman > 0 && nativePrice.priceUsd ? tonBalanceHuman * nativePrice.priceUsd : 0;
  return {
    symbol: "GRAM",
    name: "GRAM",
    address: TON_CONTRACT_FRIENDLY,
    image: null, // Will use default GRAM icon
    verification: "whitelist",
    balance: tonBalanceHuman,
    balanceRaw: tonBalanceHuman,
    decimals: 9,
    priceUsd: nativePrice.priceUsd,
    change24h: nativePrice.change24h,
    valueUsd,
    hasPrice: nativePrice.priceUsd !== null && nativePrice.priceUsd > 0 && valueUsd > 0,
    priceSource: nativePrice.source,
    isNative: true
  };
}

/**
 * Render a single token row
 */
function renderTokenRow(token, index) {
  const isNative = token.isNative;
  const iconHtml = isNative
    ? `<div class="token-icon gram-icon" aria-hidden="true"><svg width="32" height="32" viewBox="0 0 32 32" fill="none" xmlns="http://www.w3.org/2000/svg"><circle cx="16" cy="16" r="16" fill="url(#gramGrad)"/><path d="M10 16L14 20L22 12" stroke="white" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/><defs><linearGradient id="gramGrad" x1="0" y1="0" x2="32" y2="32" gradientUnits="userSpaceOnUse"><stop offset="0%" stop-color="#00D4AA"/><stop offset="100%" stop-color="#0066FF"/></linearGradient></defs></svg></div>`
    : token.image
      ? `<img class="token-icon" src="${escapeHtml(token.image)}" alt="" loading="lazy" onerror="this.style.display='none'; this.nextElementSibling.style.display='flex';"><div class="token-icon fallback" style="display:none">${escapeHtml(token.symbol.charAt(0))}</div>`
      : `<div class="token-icon fallback">${escapeHtml(token.symbol.charAt(0))}</div>`;

  const changeHtml = token.change24h !== null && token.change24h !== undefined
    ? formatChange24h(token.change24h)
    : `<span class="muted" dir="ltr" style="unicode-bidi:isolate">–</span>`;

  const priceUsdStr = token.priceUsd !== null
    ? "$" + (token.priceUsd >= 0.01 ? token.priceUsd.toFixed(3) : token.priceUsd.toFixed(6))
    : "—";

  return `
    <div class="token-row" data-address="${escapeHtml(token.address)}" style="display:flex;align-items:center;gap:8px;padding:0.6rem 0.75rem;">
      <div class="token-icon-wrap" style="flex-shrink:0;">${iconHtml}</div>
      <div class="token-info" style="flex:1;min-width:0;text-align:right;">
        <div class="token-symbol" style="font-weight:600;">${escapeHtml(token.symbol)}${token.verification === "whitelist" ? ' <span class="verified-dot" title="موثق">●</span>' : ""}</div>
        <div class="token-price-row" dir="rtl" style="display:flex;flex-wrap:wrap;align-items:center;justify-content:flex-start;gap:4px 6px;font-size:12px;margin-top:2px;font-variant-numeric:tabular-nums;">
          <span class="token-unit-price" style="color:#9ca3af;">${priceUsdStr}</span>
          <span class="token-change" style="flex-shrink:0;unicode-bidi:isolate;" dir="ltr">${changeHtml}</span>
        </div>
      </div>
      <div class="token-right" style="flex:0 0 auto;text-align:left;min-width:0;" dir="ltr">
        <div class="token-balance">${formatCompactBalance(token.balance)}</div>
        <div class="token-value" style="font-variant-numeric:tabular-nums;">${formatSmartUsd(token.valueUsd)}</div>
      </div>
    </div>
  `;
}

async function paintBalances(root, address) {
  const totalUsdEl = root.querySelector("#account-total-usd");
  const subtitleEl = root.querySelector("#account-subtitle");
  const listEl = root.querySelector("#token-list");
  const otherAssetsEl = root.querySelector("#other-assets");
  const otherAssetsListEl = root.querySelector("#other-assets-list");
  const loadingEl = root.querySelector("#account-loading");
  const errorEl = root.querySelector("#account-error");
  const refreshBtn = root.querySelector("#account-refresh");

  loadingEl.hidden = false;
  errorEl.hidden = true;
  totalUsdEl.textContent = "—";
  subtitleEl.textContent = "جارٍ التحديث...";
  listEl.innerHTML = "";
  otherAssetsListEl.innerHTML = "";
  otherAssetsEl.hidden = true;
  refreshBtn.disabled = true;
  refreshBtn.textContent = "جارٍ التحديث…";

  try {
    // Step 1: fetch account, native price, stonfi map, and jettons data first
    const [account, nativePrice, stonfiData, jettonsData] = await Promise.all([
      fetchAccount(address),
      fetchNativePrice(),
      fetchStonfiJettonData(),
      fetchJettons(address)
    ]);

    // Step 2: extract token addresses (friendly format) then price them
    const tokenAddresses = (jettonsData.balances || [])
      .map(j => toFriendly(j.jetton?.address))
      .filter(Boolean);

    const [dexData, geckoData] = await Promise.all([
      fetchDexScreener(tokenAddresses),
      fetchGeckoTerminal(tokenAddresses)
    ]);

    const tonBalance = BigInt(account.balance || "0");
    const tonBalanceHuman = Number(tonBalance) / 1e9;

    // Build native GRAM row (always first)
    const nativeRow = buildNativeRow(tonBalanceHuman, nativePrice);

    // Build jetton rows
    const jettonRows = (jettonsData.balances || [])
      .filter(j => Number(j.balance || "0") > 0)
      .map(j => buildTokenRow(j, nativePrice.priceUsd, stonfiData, dexData, geckoData));

    // Sort jettons by USD value descending
    jettonRows.sort((a, b) => (b.valueUsd || 0) - (a.valueUsd || 0));

    // Separate priced vs unpriced/zero-value tokens
    const pricedTokens = jettonRows.filter(t => t.hasPrice);
    const otherTokens = jettonRows.filter(t => !t.hasPrice);

    // Calculate total portfolio USD
    const nativeValueUsd = nativeRow.valueUsd || 0;
    const jettonValueUsd = pricedTokens.reduce((sum, t) => sum + (t.valueUsd || 0), 0);
    const totalUsd = nativeValueUsd + jettonValueUsd;

    // Update header
    totalUsdEl.textContent = formatSmartUsd(totalUsd).replace(" $", " $"); // Already formatted
    // Make total USD large and bold via CSS class

    // Update subtitle with wallet address (copyable)
    const shortAddr = shortenFriendly(address);
    subtitleEl.innerHTML = `
      <span class="wallet-address-copy" dir="ltr" title="انقر للنسخ" data-address="${escapeHtml(address)}">${shortAddr}</span>
      <span class="copy-toast" hidden>تم النسخ</span>
    `;

    // Add copy functionality
    const copySpan = subtitleEl.querySelector(".wallet-address-copy");
    const copyToast = subtitleEl.querySelector(".copy-toast");
    copySpan.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(address);
        copyToast.hidden = false;
        setTimeout(() => { copyToast.hidden = true; }, 1500);
      } catch {}
    });

    // Render priced tokens (GRAM first, then sorted jettons)
    const allPricedTokens = [nativeRow, ...pricedTokens];
    listEl.innerHTML = allPricedTokens.map((t, i) => renderTokenRow(t, i)).join("");

    // Render other assets (collapsible, collapsed by default, hidden when none)
    if (otherTokens.length > 0) {
      otherAssetsEl.hidden = false;
      otherAssetsEl.removeAttribute("open");
      const summaryEl = otherAssetsEl.querySelector(".other-assets-summary");
      if (summaryEl) summaryEl.textContent = `أصول أخرى (${otherTokens.length})`;
      otherAssetsListEl.innerHTML = otherTokens.map((t, i) => renderTokenRow(t, i)).join("");
      otherAssetsListEl.style.display = "none";
      // Toggle collapse on summary click
      if (summaryEl && !summaryEl.dataset.bound) {
        summaryEl.dataset.bound = "1";
        summaryEl.addEventListener("click", () => {
          const open = otherAssetsListEl.style.display !== "none";
          otherAssetsListEl.style.display = open ? "none" : "flex";
          otherAssetsEl.toggleAttribute("open", !open);
        });
      }
    } else {
      otherAssetsEl.hidden = true;
    }

  } catch (error) {
    console.error("Failed to fetch balances:", error);
    errorEl.textContent = `تعذر جلب الأرصدة: ${error.message}`;
    errorEl.hidden = false;
    subtitleEl.textContent = "خطأ في التحميل";
  } finally {
    loadingEl.hidden = true;
    refreshBtn.disabled = false;
    refreshBtn.textContent = "تحديث";
  }
}

export function render(root) {
  const walletState = currentWallet();

  root.innerHTML = `
    <section class="auth-page account-page">
      <div class="auth-card panel account-card">
        <header class="auth-head">
          <span class="eyebrow">TON Connect</span>
          <h1>الحساب</h1>
          <p class="lede">معلومات المحفظة المتصلة والأرصدة الحية من شبكة TON.</p>
        </header>
        
        <section class="account-section" id="account-connected" ${walletState.address ? "" : "hidden"}>
          <!-- Tonkeeper-style Header: Total USD + Wallet Address -->
          <div class="account-header" dir="ltr">
            <div id="account-total-usd" class="account-total-usd">—</div>
            <div id="account-subtitle" class="account-subtitle">جارٍ التحديث...</div>
          </div>

          <!-- Tokens Card -->
          <div class="tokens-card panel">
            <h3 class="tokens-card-title">العملات الرقمية</h3>
            <div id="token-list" class="token-list"></div>
            
            <!-- Collapsible Other Assets -->
            <details id="other-assets" class="other-assets" hidden>
              <summary class="other-assets-summary">أصول أخرى (${0})</summary>
              <div id="other-assets-list" class="token-list"></div>
            </details>
          </div>

          <div id="account-loading" class="account-loading">${spinner("جارٍ جلب الأرصدة…")}</div>
          <div id="account-error" class="auth-form-error" role="alert" hidden></div>
          <button class="btn btn-ghost btn-sm" type="button" id="account-refresh">تحديث الأرصدة</button>
          
          <div class="account-actions">
            <button class="btn btn-danger" type="button" id="account-disconnect">فصل المحفظة</button>
          </div>
          <div class="account-build" dir="ltr">Build: ${BUILD_VERSION}</div>
        </section>
        
        <section class="account-section" id="account-disconnected" ${walletState.address ? "hidden" : ""}>
          ${emptyState({
            icon: "🔗",
            title: "لم يتم الاتصال بالمحفظة",
            hint: "اضغط على \"اتصال المحفظة\" في الشريط العلوي لربط محفظة TonConnect وعرض الأرصدة.",
            action: `<button class="btn btn-primary" type="button" id="account-connect-prompt">اتصال المحفظة</button>`,
          })}
        </section>
      </div>
    </section>
  `;

  const connectedSection = root.querySelector("#account-connected");
  const disconnectedSection = root.querySelector("#account-disconnected");
  const refreshBtn = root.querySelector("#account-refresh");
  const disconnectBtn = root.querySelector("#account-disconnect");
  const connectPromptBtn = root.querySelector("#account-connect-prompt");

  let disposed = false;

  const unsubscribe = onWalletChange((state) => {
    if (disposed) return;
    if (state.address) {
      connectedSection.hidden = false;
      disconnectedSection.hidden = true;
      paintBalances(root, state.address);
    } else {
      connectedSection.hidden = true;
      disconnectedSection.hidden = false;
    }
  });

  if (walletState.address) {
    paintBalances(root, walletState.address);
  }

  async function handleRefresh() {
    if (disposed) return;
    const state = currentWallet();
    if (!state.address) return;
    refreshBtn.disabled = true;
    refreshBtn.textContent = "جارٍ التحديث…";
    try {
      await paintBalances(root, state.address);
      toast("تم تحديث الأرصدة.", "success", 2000);
    } catch (error) {
      toast(error?.message || "تعذر التحديث.", "error");
    } finally {
      if (!disposed) {
        refreshBtn.disabled = false;
        refreshBtn.textContent = "تحديث الأرصدة";
      }
    }
  }

  async function handleDisconnect() {
    if (disposed) return;
    disconnectBtn.disabled = true;
    try {
      await disconnectWallet();
      toast("تم فصل المحفظة.", "info", 2600);
    } catch (error) {
      toast(error?.message || "تعذر فصل المحفظة.", "error");
    } finally {
      if (!disposed) disconnectBtn.disabled = false;
    }
  }

  async function handleConnectPrompt() {
    if (disposed) return;
    const { connectWallet } = await import("../lib/wallet.js");
    connectPromptBtn.disabled = true;
    connectPromptBtn.textContent = "جارٍ الفتح…";
    try {
      await connectWallet();
    } catch (error) {
      toast(error?.message || "تعذر فتح نافذة المحافظ.", "error");
    } finally {
      if (!disposed) {
        connectPromptBtn.disabled = false;
        connectPromptBtn.textContent = "اتصال المحفظة";
      }
    }
  }

  refreshBtn?.addEventListener("click", handleRefresh);
  disconnectBtn?.addEventListener("click", handleDisconnect);
  connectPromptBtn?.addEventListener("click", handleConnectPrompt);

  return () => {
    disposed = true;
    unsubscribe();
    refreshBtn?.removeEventListener("click", handleRefresh);
    disconnectBtn?.removeEventListener("click", handleDisconnect);
    connectPromptBtn?.removeEventListener("click", handleConnectPrompt);
  };
}