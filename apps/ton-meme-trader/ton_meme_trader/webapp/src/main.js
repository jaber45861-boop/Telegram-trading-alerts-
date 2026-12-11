/* نقطة الدخول: توجيه بالهاش، ربط المحفظة بالترويسة، وتحميل الصفحات عند الطلب. */

import "./polyfill.js";
import "./style.css";
import { copyText, errorState, spinner, toast } from "./lib/ui.js";
import { shortAddress } from "./lib/format.js";
import { AuthClient } from "./lib/auth-api.js";
import {
  connectWallet,
  disconnectWallet,
  getTonConnect,
  networkLabel,
  onWalletChange,
  syncWalletOnReturn,
} from "./lib/wallet.js";
import { initAlertCenter } from "./lib/alert-center.js";
import { normalizeRouteHash } from "./lib/route.js";
import { initBotRunner } from "./lib/bot-runner.js";

const viewEl = document.querySelector("#view");
const navEl = document.querySelector("#main-nav");
const walletChip = document.querySelector("#wallet-chip");
const walletConnect = document.querySelector("#wallet-connect");
const walletCopy = document.querySelector("#wallet-copy");
const walletNetwork = document.querySelector("#wallet-network");
const walletDisconnect = document.querySelector("#wallet-disconnect");

let cleanup = null;

const ROUTES = {
  "": () => import("./views/market.js"),
  explore: () => import("./views/explore.js"),
  presales: () => import("./views/presales.js"),
  token: () => import("./views/token.js"),
  trade: () => import("./views/trade.js"),
  bot: () => import("./views/bot.js"),
  watchlist: () => import("./views/watchlist.js"),
  zero: () => import("./views/zero.js"),
  account: () => import("./views/account.js"),
  login: () => import("./views/login.js"),
  register: () => import("./views/register.js"),
};

const PROTECTED_ROUTES = new Set([]);

function parseHash() {
  const normalized = normalizeRouteHash(window.location.hash);
  if (normalized !== window.location.hash.replace(/^#/, "")) {
    window.history.replaceState(null, "", `#${normalized}`);
  }
  const raw = normalized || "/";
  const [pathPart, queryPart] = raw.split("?");
  const segments = pathPart.split("/").filter(Boolean);
  return {
    route: segments[0] || "",
    param: segments[1] ? decodeURIComponent(segments[1]) : "",
    query: new URLSearchParams(queryPart || ""),
  };
}

function setActiveNav(route) {
  const key = route === "" ? "market" : route === "login" || route === "register" || route === "account" ? "account" : route;
  for (const link of navEl.querySelectorAll("[data-nav]")) {
    const isActive = link.dataset.nav === key;
    link.classList.toggle("is-active", isActive);
    if (isActive) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
}

async function renderRoute() {
  const parsed0 = parseHash();
  if (!ROUTES[parsed0.route]) {
    window.history.replaceState(null, "", "#/");
  }
  const { route, param, query } = parseHash();
  const loader = ROUTES[route];

  if (typeof cleanup === "function") {
    try {
      cleanup();
    } catch (error) {
      console.error("cleanup failed", error);
    }
  }
  cleanup = null;
  setActiveNav(route);

  if (!loader) {
    viewEl.innerHTML = errorState("الصفحة المطلوبة غير موجودة.");
    return;
  }

  if (PROTECTED_ROUTES.has(route) && !(await ensureAuthenticated(route))) return;

  viewEl.innerHTML = spinner("جارٍ تحضير الصفحة…");
  try {
    const module = await loader();
    if (parseHash().route !== route) return;
    viewEl.replaceChildren();
    cleanup = module.render(viewEl, { address: param, pool: query.get("pool"), query: query.get("q") || "" }) || null;
  } catch (error) {
    console.error(error);
    viewEl.innerHTML = errorState(error?.message || "تعذر تحميل الصفحة. أعد المحاولة.");
  }
  window.scrollTo({ top: 0, behavior: "instant" });
}

/* ------------------------------- المحفظة -------------------------------- */

function paintWallet(state) {
  const connected = Boolean(state.address);
  walletConnect.hidden = connected;
  walletChip.hidden = !connected;
  if (!connected) return;
  walletCopy.dataset.address = state.address;
  walletCopy.textContent = shortAddress(state.address, 6, 6);
  walletNetwork.textContent = networkLabel(state.chain);
  walletNetwork.classList.toggle("is-wrong", !state.isMainnet);
  walletNetwork.title = state.isMainnet
    ? "متصل بشبكة TON Mainnet"
    : "شبكة غير مدعومة للتداول — بدّل إلى Mainnet من محفظتك";
}

walletConnect.addEventListener("click", async () => {
  walletConnect.disabled = true;
  try {
    await connectWallet();
  } catch (error) {
    console.error(error);
    toast(error?.message || "تعذر فتح نافذة المحافظ. حاول مرة أخرى.", "error");
  } finally {
    walletConnect.disabled = false;
  }
});

walletDisconnect.addEventListener("click", async () => {
  try {
    await disconnectWallet();
    toast("تم فصل المحفظة.", "info", 2600);
  } catch {
    toast("تعذر فصل المحفظة.", "error");
  }
});

walletCopy.addEventListener("click", () => {
  const address = walletCopy.dataset.address;
  if (address) copyText(address, "تم نسخ عنوان المحفظة.");
});

onWalletChange(paintWallet);

/* استعادة جلسة TonConnect قبل التحقق من حالة المحفظة. */
getTonConnect().catch((e) => console.warn("tonconnect init failed", e));

/* مزامنة هادئة عند عودة الصفحة. */
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") syncWalletOnReturn();
});
window.addEventListener("pageshow", () => syncWalletOnReturn());

/* مركز إشعارات المتابعة يعمل على كل الصفحات ويراقب قائمة المتابعة دورياً. */
initAlertCenter();

/* محرّك التداول الآلي حلقة عالمية: يستمر في العمل أثناء التنقل بين الصفحات. */
initBotRunner();

// Telegram Mini App initialization (best-effort; never block the app bundle).
try {
  if (window.Telegram?.WebApp) {
    window.Telegram.WebApp.ready();
    window.Telegram.WebApp.expand();
    const start_param = window.Telegram.WebApp.initDataUnsafe?.start_param || "";
    if (start_param && ROUTES[start_param]) {
      window.location.hash = `#/${start_param}`;
    } else {
      window.location.hash = "#/";
    }
  }
} catch (e) {
  console.warn("telegram init failed", e);
}

/* -------------------------------- التشغيل -------------------------------- */

window.addEventListener("hashchange", renderRoute);

window.addEventListener("unhandledrejection", (event) => {
  console.error(event.reason);
  toast(event.reason?.message || "حدث خطأ غير متوقع.", "error");
});

if (!window.location.hash || normalizeRouteHash(window.location.hash) === "/") {
  /* replaceState لا يطلق hashchange، لذلك نرسم مرة واحدة فقط. */
  window.history.replaceState(null, "", "#/");
}

renderRoute();
