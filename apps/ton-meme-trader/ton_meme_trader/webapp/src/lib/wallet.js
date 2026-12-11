/* اتصال محفظة TON عبر TON Connect — بدون طلب أو تخزين أي مفاتيح/عبارات سرية. */

import { TonConnectUI, THEME } from "@tonconnect/ui";

export const MAINNET_CHAIN = "-239";
export const MANIFEST_URL = `${window.location.origin}/tonconnect-manifest.json`;

let uiPromise = null;
let wallet = null;
const listeners = new Set();

function emit() {
  const snapshot = {
    wallet,
    address: wallet?.account?.address || null,
    chain: wallet?.account?.chain || null,
    isMainnet: wallet?.account?.chain === MAINNET_CHAIN,
  };
  for (const listener of listeners) listener(snapshot);
  return snapshot;
}

export function currentWallet() {
  return {
    wallet,
    address: wallet?.account?.address || null,
    chain: wallet?.account?.chain || null,
    isMainnet: wallet?.account?.chain === MAINNET_CHAIN,
  };
}

export function onWalletChange(listener) {
  listeners.add(listener);
  listener(currentWallet());
  return () => listeners.delete(listener);
}

export async function getTonConnect() {
  if (!uiPromise) {
    uiPromise = (async () => {
      const ui = new TonConnectUI({
        manifestUrl: MANIFEST_URL,
        language: "en",
        uiPreferences: { theme: THEME.DARK, borderRadius: "s" },
      });
      await ui.connectionRestored;
      ui.onStatusChange((nextWallet) => {
        wallet = nextWallet || null;
        emit();
      });
      if (ui.wallet && !wallet) {
        wallet = ui.wallet;
        emit();
      }
      return ui;
    })();
  }
  const ui = await uiPromise;
  if (ui.wallet && !wallet) {
    wallet = ui.wallet;
    emit();
  }
  return ui;
}

/* مزامنة هادئة عند عودة الصفحة (visibility/pageshow) دون مسح الجلسة. */
export async function syncWalletOnReturn() {
  try {
    const ui = await getTonConnect();
    if (ui.wallet && !wallet) {
      wallet = ui.wallet;
      emit();
    } else if (!ui.wallet && wallet) {
      // لا نمسح فوراً؛ نعتمد على connectionRestored
    }
  } catch (e) {
    console.warn("wallet sync failed", e);
  }
}

export async function connectWallet() {
  const ui = await getTonConnect();
  await ui.openModal();
}

/* Bind globally at module load so it exists before any async call can fail. */
window.connectWallet = connectWallet;
window.disconnectWallet = disconnectWallet;

export async function disconnectWallet() {
  const ui = await getTonConnect();
  await ui.disconnect();
  wallet = null;
  emit();
}

export function isMainnet(walletState) {
  return walletState?.account?.chain === MAINNET_CHAIN;
}

export function networkLabel(chain) {
  if (chain === MAINNET_CHAIN) return "Mainnet";
  if (chain === "-3") return "Testnet";
  return chain ? String(chain) : "غير معروفة";
}
