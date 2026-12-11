#!/usr/bin/env node
/* Test script: Verify portfolio USD valuation with live API data */

const TONAPI_BASE = "https://tonapi.io/v2";
const STONFI_BASE = "https://api.ston.fi/v1";
const GECKO_BASE = "https://api.geckoterminal.com/api/v2";
const TON_CONTRACT = "EQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAM9c";

// Test with a known wallet that has tokens (or use a public one)
const TEST_ADDRESS = "EQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAM9c"; // placeholder, replace with real

async function fetchJson(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`HTTP ${res.status} for ${url}`);
  return res.json();
}

async function fetchStonfiPrices() {
  const data = await fetchJson(`${STONFI_BASE}/assets`);
  const pricesTon = {};
  const pricesUsd = {};
  let tonUsd = null;
  for (const asset of data.asset_list || []) {
    const addr = asset.contract_address?.toLowerCase();
    if (!addr) continue;
    const usdPrice = asset.dex_usd_price ?? asset.third_party_usd_price ?? asset.third_party_price_usd;
    if (usdPrice) pricesUsd[addr] = Number(usdPrice);
    if (asset.price?.prices?.TON) pricesTon[addr] = Number(asset.price.prices.TON);
    if (addr === TON_CONTRACT.toLowerCase() && usdPrice) tonUsd = Number(usdPrice);
  }
  return { tonUsd, pricesTon, pricesUsd };
}

async function fetchGeckoPrices(addresses) {
  const list = [...new Set(addresses.filter(Boolean))].slice(0, 30);
  if (!list.length) return {};
  const data = await fetchJson(`${GECKO_BASE}/networks/ton/tokens/multi/${list.join(",")}`);
  const prices = {};
  for (const item of data.data || []) {
    const rawId = String(item.id || "");
    const addr = rawId.replace(/^ton:/, "").replace(/^ton_/, "");
    const priceTon = Number(item.attributes?.price_token) || null;
    if (addr && priceTon) prices[addr.toLowerCase()] = priceTon;
  }
  return prices;
}

function formatJettonBalance(jetton, stonfiPrices, geckoPrices, tonUsd) {
  const balance = BigInt(jetton.balance || "0");
  const decimals = Number(jetton.jetton?.decimals || 9);
  const symbol = jetton.jetton?.symbol || "—";
  const name = jetton.jetton?.name || "Unknown";
  const address = jetton.jetton?.address || "";
  const addrLower = address.toLowerCase();

  let priceUsd = stonfiPrices.pricesUsd?.[addrLower] ?? null;
  let priceTon = 
    jetton.jetton?.price?.prices?.TON ||
    stonfiPrices.pricesTon?.[addrLower] ||
    geckoPrices[addrLower] ||
    null;
  if (!priceUsd && priceTon && tonUsd) {
    priceUsd = Number(priceTon) * tonUsd;
  }

  const balanceHuman = Number(balance) / 10 ** decimals;
  const valueUsd = balanceHuman > 0 && priceUsd ? balanceHuman * priceUsd : null;
  
  return {
    symbol, name, balance: balanceHuman, decimals, address,
    priceUsd, priceTon, valueUsd,
    verified: jetton.jetton?.verification === "whitelist",
  };
}

async function testPortfolio(address) {
  console.log(`\n=== Testing portfolio for ${address} ===\n`);
  
  const [account, jettonsData, stonfiPrices] = await Promise.all([
    fetchJson(`${TONAPI_BASE}/accounts/${encodeURIComponent(address)}`),
    fetchJson(`${TONAPI_BASE}/accounts/${encodeURIComponent(address)}/jettons?currencies=ton,usd`),
    fetchStonfiPrices(),
  ]);

  const tonBalance = BigInt(account.balance || "0");
  const tonBalanceHuman = Number(tonBalance) / 1e9;
  const tonUsd = stonfiPrices.tonUsd;
  const tonValueUsd = tonUsd ? tonBalanceHuman * tonUsd : null;

  console.log(`TON Balance: ${tonBalanceHuman.toFixed(4)} TON`);
  console.log(`TON/USD Price: $${tonUsd?.toFixed(4) ?? "N/A"}`);
  console.log(`TON Value: ${tonValueUsd ? "$" + tonValueUsd.toFixed(2) : "N/A"}`);

  const missingPriceAddresses = (jettonsData.balances || [])
    .filter((j) => !j.jetton?.price?.prices?.TON && !stonfiPrices.pricesTon?.[j.jetton?.address?.toLowerCase()])
    .map((j) => j.jetton?.address)
    .filter(Boolean);
  const geckoPrices = await fetchGeckoPrices(missingPriceAddresses);

  const jettons = (jettonsData.balances || [])
    .map((j) => formatJettonBalance(j, stonfiPrices, geckoPrices, tonUsd))
    .filter(j => j.balance > 0)
    .sort((a, b) => (b.valueUsd || 0) - (a.valueUsd || 0));

  console.log(`\n--- Jetton Balances (${jettons.length} tokens) ---`);
  let totalJettonValueUsd = 0;
  for (const j of jettons) {
    const priceInfo = j.priceUsd ? `$${j.priceUsd.toFixed(8)}` : (j.priceTon ? `${j.priceTon.toFixed(8)} TON` : "no price");
    const valueInfo = j.valueUsd ? `$${j.valueUsd.toFixed(2)}` : "—";
    console.log(`${j.symbol.padEnd(10)} ${j.balance.toLocaleString(undefined, {maximumFractionDigits:4})} ${j.symbol} @ ${priceInfo} = ${valueInfo}`);
    totalJettonValueUsd += j.valueUsd || 0;
  }

  const totalValueUsd = (tonValueUsd || 0) + totalJettonValueUsd;
  console.log(`\n=== TOTAL PORTFOLIO VALUE: $${totalValueUsd.toFixed(2)} ===`);
  console.log(`   TON: $${(tonValueUsd || 0).toFixed(2)}`);
  console.log(`   Jettons: $${totalJettonValueUsd.toFixed(2)}`);
  
  return { tonBalanceHuman, tonUsd, tonValueUsd, jettons, totalValueUsd };
}

// Test with a known active wallet
// You can replace this with any TON address that has tokens
const testAddresses = [
  "EQD4rLVKyExrFegZVrjdsyqdu11z1zaVsj6xXk1ZV_JWZreF", // USDH holder
  "EQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAM9c", // placeholder
];

async function main() {
  // Try to find a wallet with tokens by checking a few known ones
  // For now, let's use a known whale address or one from the test suite
  console.log("Fetching STON.fi prices to verify TON/USD rate...");
  const prices = await fetchStonfiPrices();
  console.log(`TON/USD from STON.fi: $${prices.tonUsd}`);
  console.log(`Sample USD prices: FISH=${prices.pricesUsd['eqatcu69sgscmsadsvukdgwm1bmks-hkcwgp60xzgws']}, VICX=${prices.pricesUsd['eqdjplkzqxtetgrryt7xtvxxot-cslxhktcbsgzmda4ya']}`);
  
  // Test with a known address that should have tokens
  // Let's check if there's a way to find one
  try {
    await testPortfolio("EQD4rLVKyExrFegZVrjdsyqdu11z1zaVsj6xXk1ZV_JWZreF");
  } catch (e) {
    console.log("Test address failed:", e.message);
  }
}

main().catch(console.error);