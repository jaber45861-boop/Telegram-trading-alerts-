/*
 * مركز إشعارات المتابعة: جرس الترويسة، سجل الإشعارات، تسليم التنبيهات
 * (Toast + إشعارات المتصفح + نغمة اختيارية)، وحلقة الفحص الدورية.
 */

import "./alerts.css";
import {
  ALERT_TYPES,
  INTERVAL_OPTIONS,
  SENSITIVITY_OPTIONS,
  fmtAlertAge,
  fmtInterval,
  pruneCooldowns,
  runAlertScan,
} from "./alerts.js";
import { escapeHtml } from "./format.js";
import { store } from "./store.js";
import { toast } from "./ui.js";

const TOAST_BY_TONE = { up: "success", down: "error", warn: "info" };

let initialized = false;
let timer = null;
let scanning = false;
let audio = null;
let lastSignature = "";

let latestScan = {
  states: {},
  scannedAt: 0,
  errors: [],
  error: null,
  technicalCount: 0,
};

let bell = null;
let badge = null;
let panel = null;

export function getLatestScan() {
  return latestScan;
}

export function notificationPermission() {
  if (typeof window === "undefined" || !("Notification" in window)) return "unsupported";
  return Notification.permission;
}

function playChime() {
  try {
    const AudioCtor = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtor) return;
    audio ||= new AudioCtor();
    if (audio.state === "suspended") audio.resume();
    const start = audio.currentTime;
    [880, 1174.66].forEach((frequency, index) => {
      const oscillator = audio.createOscillator();
      const gain = audio.createGain();
      oscillator.type = "sine";
      oscillator.frequency.value = frequency;
      const at = start + index * 0.13;
      gain.gain.setValueAtTime(0.0001, at);
      gain.gain.exponentialRampToValueAtTime(0.08, at + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, at + 0.24);
      oscillator.connect(gain).connect(audio.destination);
      oscillator.start(at);
      oscillator.stop(at + 0.26);
    });
  } catch {
    /* الصوت تحسين اختياري: لا نكسر التنبيه إن لم يدعمه المتصفح. */
  }
}

export async function requestBrowserNotifications() {
  if (typeof window === "undefined" || !("Notification" in window)) {
    toast("هذا المتصفح لا يدعم إشعارات النظام.", "error");
    return "unsupported";
  }
  if (Notification.permission === "granted") {
    store.patchAlertSettings({ browserNotifications: true });
    toast("إشعارات المتصفح مفعّلة.", "success", 2600);
    return "granted";
  }
  if (Notification.permission === "denied") {
    toast("إشعارات المتصفح محظورة. اسمح بها من إعدادات الموقع في المتصفح.", "info", 5200);
    return "denied";
  }

  let permission = "default";
  try {
    permission = await Notification.requestPermission();
  } catch {
    permission = "default";
  }
  if (permission === "granted") {
    store.patchAlertSettings({ browserNotifications: true });
    toast("تم تفعيل إشعارات المتصفح.", "success", 2600);
  } else {
    toast("لم يُسمح بإشعارات المتصفح. يمكنك المحاولة لاحقاً من إعدادات الموقع.", "info", 4400);
  }
  return permission;
}

/* زر واحد يفعّل/يوقف إشعارات النظام دون سحب الإذن من المتصفح. */
export async function toggleBrowserNotifications() {
  const settings = store.alertSettings();
  if (settings.browserNotifications && notificationPermission() === "granted") {
    store.patchAlertSettings({ browserNotifications: false });
    toast("أُوقفت إشعارات المتصفح. ستبقى تنبيهات الصفحة تعمل.", "info", 3000);
    return;
  }
  await requestBrowserNotifications();
}

function openAlert(alert) {
  if (!alert?.address) return;
  store.markAlertsRead([alert.id]);
  closePanel();
  const pool = alert.pairAddress ? `?pool=${encodeURIComponent(alert.pairAddress)}` : "";
  window.location.hash = `#/token/${encodeURIComponent(alert.address)}${pool}`;
}

function deliver(alerts) {
  if (!alerts.length) return;
  const settings = store.alertSettings();

  alerts.slice(0, 3).forEach((alert, index) => {
    setTimeout(() => {
      toast(`${alert.title} — ${alert.message}`, TOAST_BY_TONE[alert.tone] || "info", 6500);
    }, index * 300);
  });

  if (settings.sound) playChime();

  if (
    settings.browserNotifications
    && typeof window !== "undefined"
    && "Notification" in window
    && Notification.permission === "granted"
  ) {
    for (const alert of alerts.slice(0, 3)) {
      try {
        const notification = new Notification(alert.title, {
          body: alert.message,
          tag: alert.key || alert.id,
          icon: "/icon-180.png",
          silent: true,
        });
        notification.onclick = () => {
          window.focus();
          openAlert(alert);
          notification.close();
        };
      } catch {
        /* بعض المتصفحات ترفض إنشاء الإشعار خارج سياق مسموح. */
      }
    }
  }
}

function schedule(delay = null) {
  clearTimeout(timer);
  const settings = store.alertSettings();
  if (!settings.enabled) return;
  const wait = delay === null ? settings.intervalMs : Math.max(1200, delay);
  timer = setTimeout(() => scan(), wait);
}

async function scan() {
  if (scanning) return;
  const settings = store.alertSettings();
  const tokens = store.watchlist();
  if (!settings.enabled) return;
  if (!tokens.length) {
    latestScan = { ...latestScan, scannedAt: Date.now() };
    paint();
    schedule();
    return;
  }

  scanning = true;
  try {
    const result = await runAlertScan({
      tokens,
      settings,
      targets: store.targets(),
      cooldowns: store.alertCooldowns(),
    });
    latestScan = {
      states: result.states,
      scannedAt: result.scannedAt,
      errors: result.errors,
      error: null,
      technicalCount: result.technicalCount,
    };

    if (result.alerts.length) {
      const cooldowns = { ...store.alertCooldowns() };
      for (const alert of result.alerts) cooldowns[alert.key] = alert.at;
      store.patchAlertCooldowns(pruneCooldowns(cooldowns, Date.now()));
      store.pushAlerts(result.alerts);
      deliver(result.alerts);
    }
  } catch (error) {
    latestScan = {
      ...latestScan,
      scannedAt: Date.now(),
      error: error?.message || "تعذر فحص المتابعة.",
    };
  } finally {
    scanning = false;
    paint();
    window.dispatchEvent(new CustomEvent("tmt:alert-scan", { detail: latestScan }));
    schedule();
  }
}

function renderItem(alert) {
  const type = ALERT_TYPES[alert.type];
  const icon = alert.icon || type?.icon || "🔔";
  return `<li class="alert-item ${alert.read ? "" : "is-unread"}">
    <button type="button" class="alert-item-btn" data-alert-open="${escapeHtml(alert.address)}"
      data-alert-id="${escapeHtml(alert.id)}" data-alert-pool="${escapeHtml(alert.pairAddress || "")}"
      title="فتح ${escapeHtml(alert.symbol)} في التحليل الفني">
      <span class="alert-item-icon is-${escapeHtml(alert.tone)}" aria-hidden="true">${escapeHtml(icon)}</span>
      <span class="alert-item-body">
        <span class="alert-item-title">
          <strong>${escapeHtml(alert.label || "إشعار")} · ${escapeHtml(alert.symbol || "—")}</strong>
          <span class="alert-item-age">${fmtAlertAge(alert.at)}</span>
        </span>
        <span class="alert-item-msg">${escapeHtml(alert.message)}</span>
      </span>
    </button>
  </li>`;
}

function permissionLabel(settings) {
  const permission = notificationPermission();
  if (permission === "unsupported") return "المتصفح لا يدعم الإشعارات";
  if (permission === "denied") return "إشعارات المتصفح محظورة";
  if (settings.browserNotifications && permission === "granted") return "إشعارات المتصفح مفعّلة";
  return "تفعيل إشعارات المتصفح";
}

function paint() {
  if (!bell || !panel || !badge) return;
  const settings = store.alertSettings();
  const history = store.alertHistory();
  const unread = store.unreadAlertCount();

  badge.hidden = unread === 0;
  badge.textContent = unread > 99 ? "99+" : String(unread);
  bell.classList.toggle("has-unread", unread > 0);
  bell.setAttribute(
    "aria-label",
    unread ? `سجل الإشعارات — ${unread} غير مقروء` : "سجل الإشعارات",
  );

  const lastScanLabel = latestScan.error
    ? `تعذر آخر فحص: ${latestScan.error}`
    : latestScan.scannedAt
      ? `آخر فحص ${fmtAlertAge(latestScan.scannedAt)}`
      : "لم يُنفّذ فحص بعد";

  panel.innerHTML = `
    <header class="alert-panel-head">
      <div class="alert-panel-title">
        <strong>سجل الإشعارات</strong>
        <span class="tag">${unread} غير مقروء</span>
      </div>
      <div class="alert-panel-actions">
        <button type="button" class="alert-mini" data-alert-scan title="فحص الآن">↻ فحص</button>
        <button type="button" class="alert-mini" data-alert-read-all ${unread ? "" : "disabled"}>قراءة الكل</button>
        <button type="button" class="alert-mini" data-alert-clear ${history.length ? "" : "disabled"}>تفريغ</button>
      </div>
    </header>

    <div class="alert-quick-settings">
      <label class="alert-field">حساسية
        <select data-alert-sensitivity aria-label="حساسية التريند">
          ${SENSITIVITY_OPTIONS.map((value) => `<option value="${value}" ${value === settings.sensitivity ? "selected" : ""}>${value}%</option>`).join("")}
        </select>
      </label>
      <label class="alert-field">الفحص
        <select data-alert-interval aria-label="فاصل الفحص التلقائي">
          ${INTERVAL_OPTIONS.map((value) => `<option value="${value}" ${value === settings.intervalMs ? "selected" : ""}>كل ${fmtInterval(value)}</option>`).join("")}
        </select>
      </label>
      <label class="alert-check">
        <input type="checkbox" data-alert-sound ${settings.sound ? "checked" : ""} />
        <span>نغمة</span>
      </label>
      <button type="button" class="alert-mini alert-notify-btn ${settings.browserNotifications ? "is-on" : ""}"
        data-alert-notify>${permissionLabel(settings)}</button>
    </div>

    <ul class="alert-list">
      ${history.length
        ? history.map(renderItem).join("")
        : `<li class="alert-empty">
            <span aria-hidden="true">🔔</span>
            <strong>لا إشعارات بعد</strong>
            <p>أضف عملات إلى المتابعة واضبط الأهداف. سيراقب النظام التريند والأهداف تلقائياً كل ${fmtInterval(settings.intervalMs)}.</p>
          </li>`}
    </ul>

    <footer class="alert-panel-foot">
      <span>${settings.enabled ? "الفحص التلقائي مفعّل" : "الفحص التلقائي متوقف"} · كل ${fmtInterval(settings.intervalMs)} · ${escapeHtml(lastScanLabel)}</span>
      <a class="link" href="#/watchlist" data-alert-settings-link>إعدادات المتابعة ←</a>
    </footer>
  `;
}

export function openPanel() {
  if (!panel || !bell) return;
  paint();
  panel.hidden = false;
  bell.setAttribute("aria-expanded", "true");
}

export function closePanel() {
  if (!panel || !bell) return;
  panel.hidden = true;
  bell.setAttribute("aria-expanded", "false");
}

function togglePanel() {
  if (!panel) return;
  if (panel.hidden) openPanel();
  else closePanel();
}

function handlePanelChange(event) {
  const target = event.target;
  if (target.matches("[data-alert-sensitivity]")) {
    store.patchAlertSettings({ sensitivity: Number(target.value) });
    return;
  }
  if (target.matches("[data-alert-interval]")) {
    store.patchAlertSettings({ intervalMs: Number(target.value) });
    scheduleSoon();
    return;
  }
  if (target.matches("[data-alert-sound]")) {
    store.patchAlertSettings({ sound: target.checked });
    if (target.checked) playChime();
  }
}

function handlePanelClick(event) {
  const open = event.target.closest("[data-alert-open]");
  if (open) {
    const alert = store.alertHistory().find((item) => item.id === open.dataset.alertId);
    if (alert) openAlert(alert);
    return;
  }
  if (event.target.closest("[data-alert-read-all]")) {
    store.markAlertsRead();
    return;
  }
  if (event.target.closest("[data-alert-clear]")) {
    store.clearAlertHistory();
    toast("تم تفريغ سجل الإشعارات.", "info", 2400);
    return;
  }
  if (event.target.closest("[data-alert-scan]")) {
    scan();
    toast("جارٍ فحص المتابعة الآن…", "info", 2200);
    return;
  }
  if (event.target.closest("[data-alert-notify]")) {
    toggleBrowserNotifications();
    return;
  }
  const settingsLink = event.target.closest("[data-alert-settings-link]");
  if (settingsLink) closePanel();
}

function scheduleSoon() {
  schedule(1500);
}

function signatureOf() {
  const settings = store.alertSettings();
  return JSON.stringify([
    store.watchlist().map((item) => item.address),
    settings.enabled,
    settings.intervalMs,
  ]);
}

export function initAlertCenter() {
  if (initialized) return;
  bell = document.querySelector("#alert-bell");
  badge = document.querySelector("#alert-badge");
  panel = document.querySelector("#alert-panel");
  if (!bell || !badge || !panel) return;

  initialized = true;
  lastSignature = signatureOf();

  bell.addEventListener("click", (event) => {
    event.stopPropagation();
    togglePanel();
  });
  panel.addEventListener("click", handlePanelClick);
  panel.addEventListener("change", handlePanelChange);

  document.addEventListener("click", (event) => {
    if (panel.hidden) return;
    if (event.target.closest("#alert-center")) return;
    closePanel();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !panel.hidden) {
      closePanel();
      bell.focus();
    }
  });

  store.subscribe(() => {
    paint();
    const signature = signatureOf();
    if (signature !== lastSignature) {
      lastSignature = signature;
      scheduleSoon();
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    const settings = store.alertSettings();
    if (!settings.enabled) return;
    if (Date.now() - latestScan.scannedAt >= settings.intervalMs) scheduleSoon();
  });

  paint();
  schedule();
  /* فحص أولي بعد الإقلاع كي تظهر شارات التريند دون انتظار الدورة الأولى. */
  setTimeout(() => scan(), 1200);
}
