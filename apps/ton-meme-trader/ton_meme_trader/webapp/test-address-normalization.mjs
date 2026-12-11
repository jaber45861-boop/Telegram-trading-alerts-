#!/usr/bin/env node
/* Test script: Verify address normalization and USD price reading */

import { Address } from "@ton/ton";

function normalizeToRaw(address) {
  if (!address) return "";
  const addr = String(address).trim();
  if (/^[0-9]+:/.test(addr)) return addr.toLowerCase();
  try {
    return Address.parse(addr).toRawString().toLowerCase();
  } catch {
    return addr.toLowerCase();
  }
}

function normalizeToFriendly(address) {
  if (!address) return "";
  const addr = String(address).trim();
  if (/^(EQ|UQ)/.test(addr)) return addr;
  try {
    return Address.parse(addr).toString({ bounceable: true, testOnly: false });
  } catch {
    return addr;
  }
}

// Test known token addresses
const testAddresses = {
  FISH: "EQATcUc69sGSCCMSadsVUKdGwM1BMKS-HKCWGPk60xZGgwsK",
  VICX: "EQDjplkzqXteTgrRYt7XtvXxoT-csLxhKtCbsGZmDAtmD4Ya",
  FROST: "EQATgZD-GqACWXxHz8w1lNsgBTkcrUizfaMtRffMtfCgVTKy",
  TON: "EQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAM9c",
};

console.log("=== Address Normalization Tests ===\n");
for (const [symbol, friendly] of Object.entries(testAddresses)) {
  const raw = normalizeToRaw(friendly);
  const backToFriendly = normalizeToFriendly(raw);
  console.log(`${symbol}:`);
  console.log(`  Friendly: ${friendly}`);
  console.log(`  Raw:      ${raw}`);
  console.log(`  Roundtrip: ${backToFriendly}`);
  console.log(`  Match: ${backToFriendly === friendly ? "✓" : "✗"}`);
  console.log();
}

// Simulate TonAPI response structure
console.log("=== Simulated TonAPI Response Processing ===\n");
const mockTonApiResponse = {
  balances: [
    {
      balance: "1000000000000", // 1000 FISH (9 decimals)
      jetton: {
        address: "0:1371473af6c19208231269db1550a746c0cd4130a4be1ca09618f93ad3164683", // Raw format
        symbol: "FISH",
        name: "Fish Token",
        decimals: 9,
        price: {
          prices: {
            USD: "0.000002016", // Direct USD price from TonAPI
            TON: "0.00000000248"
          }
        }
      }
    },
    {
      balance: "5000000000", // 5 VICX (9 decimals)
      jetton: {
        address: "0:2e8b9a7c3f1d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4a5b6c7d8e9f", // Raw format
        symbol: "VICX",
        name: "Vicx Token",
        decimals: 9,
        price: {
          prices: {
            USD: "0.0005688", // Direct USD price from TonAPI
            TON: "0.0000007"
          }
        }
      }
    }
  ]
};

const mockStonfiPrices = {
  tonUsd: 0.811,
  pricesUsd: {
    "0:1371473af6c19208231269db1550a746c0cd4130a4be1ca09618f93ad3164683": 0.00000202, // FISH
    "0:2e8b9a7c3f1d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4a5b6c7d8e9f": 0.00057, // VICX
  },
  pricesTon: {}
};

function formatJettonBalance(jetton, stonfiPrices, geckoPrices = {}, tonUsd = null) {
  const balance = BigInt(jetton.balance || "0");
  const decimals = Number(jetton.jetton?.decimals || 9);
  const symbol = jetton.jetton?.symbol || "—";
  const name = jetton.jetton?.name || "Unknown";
  const address = jetton.jetton?.address || "";
  const addrRaw = normalizeToRaw(address);

  // Priority 1: USD price directly from TonAPI response
  let priceUsd = jetton.jetton?.price?.prices?.USD ?? null;
  
  // Priority 2: USD price from STON.fi (using normalized Raw address)
  if (!priceUsd) {
    priceUsd = stonfiPrices.pricesUsd?.[addrRaw] ?? null;
  }
  
  // Priority 3: TON price -> convert via TON/USD
  let priceTon = 
    jetton.jetton?.price?.prices?.TON ||
    stonfiPrices.pricesTon?.[addrRaw] ||
    geckoPrices[addrRaw] ||
    null;
  if (!priceUsd && priceTon && tonUsd) {
    priceUsd = Number(priceTon) * tonUsd;
  }

  const balanceHuman = Number(balance) / 10 ** decimals;
  const valueUsd = balanceHuman > 0 && priceUsd ? balanceHuman * priceUsd : null;
  
  return {
    symbol,
    name,
    balance: balanceHuman,
    decimals,
    address,
    priceUsd,
    priceTon,
    valueUsd,
    verified: jetton.jetton?.verification === "whitelist",
  };
}

let totalJettonValueUsd = 0;
for (const jetton of mockTonApiResponse.balances) {
  const result = formatJettonBalance(jetton, mockStonfiPrices, {}, mockStonfiPrices.tonUsd);
  totalJettonValueUsd += result.valueUsd || 0;
  console.log(`${result.symbol}:`);
  console.log(`  Balance: ${result.balance.toLocaleString()} ${result.symbol}`);
  console.log(`  Address (Raw): ${result.address}`);
  console.log(`  Price USD: $${result.priceUsd}`);
  console.log(`  Value USD: $${result.valueUsd?.toFixed(4) || "—"}`);
  console.log(`  Price Source: ${result.priceUsd === Number(jetton.jetton?.price?.prices?.USD) ? "TonAPI" : "STON.fi fallback"}`);
  console.log();
}

// TON balance
const tonBalance = 4.869;
const tonValueUsd = tonBalance * mockStonfiPrices.tonUsd;
console.log(`TON:`);
console.log(`  Balance: ${tonBalance} TON`);
console.log(`  Price USD: $${mockStonfiPrices.tonUsd}`);
console.log(`  Value USD: $${tonValueUsd.toFixed(4)}`);
console.log();

const totalPortfolioUsd = tonValueUsd + totalJettonValueUsd;
console.log(`=== TOTAL PORTFOLIO: $${totalPortfolioUsd.toFixed(2)} ===`);
console.log(`  TON: $${tonValueUsd.toFixed(2)}`);
console.log(`  Jettons: $${totalJettonValueUsd.toFixed(2)}`);