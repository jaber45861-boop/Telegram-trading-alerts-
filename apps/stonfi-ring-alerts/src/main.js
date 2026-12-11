import './styles.css'
import { api, getPin, setPin } from './api-client.js'
import { startSiren, stopSiren } from './siren.js'
import { enableWebPush, pushSupported, getVapidKey } from './push.js'

const $ = (sel, root = document) => root.querySelector(sel)
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel))
const state = { rules: [], channels: {}, history: [], storageMode: 'memory', lastScan: null, unlocked: false, aggregated: {} }

function h(html) {
  const t = document.createElement('template')
  t.innerHTML = html.trim()
  return t.content.firstElementChild
}
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))
}
function fmtPrice(p) {
  if (p == null) return '—'
  if (p >= 1) return '$' + p.toFixed(4)
  if (p >= 0.01) return '$' + p.toFixed(6)
  return '$' + Number(p).toPrecision(6)
}
function fmtPct(v) {
  if (v == null) return ''
  return (v > 0 ? '+' : '') + v.toFixed(2) + '%'
}
function timeAgo(iso) {
  if (!iso) return '—'
  const s = Math.floor((Date.now() - Date.parse(iso)) / 1000)
  if (s < 60) return 'قبل ' + s + ' ث'
  if (s < 3600) return 'قبل ' + Math.floor(s / 60) + ' د'
  return 'قبل ' + Math.floor(s / 3600) + ' س'
}

let toastTimer = null
function toast(msg) {
  let el = $('.toast')
  if (!el) {
    el = h('<div class="toast"></div>')
    document.body.appendChild(el)
  }
  el.textContent = msg
  el.classList.add('show')
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => el.classList.remove('show'), 2600)
}

function renderShell() {
  const app = $('#app')
  app.innerHTML = `
    <header class="top">
      <div class="brand"><span class="dot"></span> منبّه STON.fi <small>رنين فوري</small></div>
      <div class="scan-line">
        <span class="live">نشط</span>
        <span id="scan-time">آخر فحص: —</span>
      </div>
      <div class="pin-bar" id="pin-bar">
        <input id="pin-input" type="password" inputmode="numeric" placeholder="رمز الإدارة (PIN)" />
        <button class="btn small" id="pin-btn">فتح</button>
        <span id="pin-state" class="unlocked" style="display:none">مفتوح ✓</span>
      </div>
    </header>
    <div id="notice"></div>
    <main>
      <div class="tabs">
        <button class="tab-btn active" data-tab="rules">العملات والشروط</button>
        <button class="tab-btn" data-tab="settings">إعدادات الرنين</button>
        <button class="tab-btn" data-tab="history">سجل التنبيهات</button>
      </div>
      <section class="view active" id="view-rules"></section>
      <section class="view" id="view-settings"></section>
      <section class="view" id="view-history"></section>
    </main>
    <footer class="bottom">
      <span class="mini">STON.fi • تنبيهات 24/7</span>
      <button class="btn small danger" id="siren-test-float">🚨 اختبار الرنين</button>
    </footer>
  `
  $$('.tab-btn').forEach((b) => b.addEventListener('click', () => switchTab(b.dataset.tab)))
  $('#pin-btn').addEventListener('click', tryUnlock)
  $('#pin-input').addEventListener('keydown', (e) => e.key === 'Enter' && tryUnlock())
  $('#siren-test-float').addEventListener('click', testSiren)
  if (getPin()) tryUnlock(true)
}

function switchTab(name) {
  $$('.tab-btn').forEach((b) => b.classList.toggle('active', b.dataset.tab === name))
  $$('.view').forEach((v) => v.classList.toggle('active', v.id === 'view-' + name))
  if (name === 'rules') renderRules()
  if (name === 'settings') renderSettings()
  if (name === 'history') renderHistory()
}

function tryUnlock(silent) {
  const pin = $('#pin-input').value.trim()
  if (!pin) {
    if (!silent) toast('أدخل رمز الإدارة أولاً')
    return
  }
  setPin(pin)
  state.unlocked = true
  $('#pin-state').style.display = 'inline'
  $('#pin-input').value = ''
  if (!silent) toast('تم فتح الإدارة')
  renderRules()
}

async function loadAll() {
  try {
    const data = await api.getRules()
    state.rules = data.rules || []
    state.channels = data.channels || {}
    state.history = data.history || []
  } catch (e) {
    toast('تعذر جلب البيانات: ' + e.message)
  }
  try {
    const r = await fetch('/api/prices', { headers: { 'Authorization': 'Bearer ' + (getPin() || '') } })
    if (r.ok) {
      const j = await r.json()
      state.aggregated = j.aggregated_prices || {}
    }
  } catch (_) {}
  updateScanTime()
  renderRules()
}

function updateScanTime() {
  const el = $('#scan-time')
  if (el) el.textContent = 'آخر فحص: ' + (state.lastScan ? timeAgo(state.lastScan) : '—')
}

function renderNotice() {
  const n = $('#notice')
  if (state.storageMode === 'memory') {
    n.innerHTML = `<div class="notice">⚠️ وضع التخزين المؤقت (بدون Redis): البيانات مؤقتة وتُفقد عند إعادة التشغيل. اضبط <b>UPSTASH_REDIS_REST_URL</b> و <b>UPSTASH_REDIS_REST_TOKEN</b> للحفظ الدائم.</div>`
  } else {
    n.innerHTML = ''
  }
}

/* ───────── Tab 1: Rules ───────── */
function renderRules() {
  const v = $('#view-rules')
  const canEdit = state.unlocked
  v.innerHTML = `
    <div class="card">
      <h3>➕ إضافة عملة للشروط</h3>
      <label class="field">عنوان العقد (TON Contract)
        <input id="f-address" placeholder="EQ... أو عقد STON.fi" />
      </label>
      <div class="row">
        <button class="btn secondary grow" id="btn-fetch">جلب السعر والرمز</button>
      </div>
      <div class="preview" id="preview" style="display:none">
        <div><div id="pv-name"></div><div class="rule-sub" id="pv-sym"></div></div>
        <div class="price" id="pv-price"></div>
      </div>
      <div id="form-fields" style="display:none">
        <div class="grid-2" style="margin-top:12px">
          <label class="field">أعلى من (سعر $)
            <input id="f-above" type="number" step="any" placeholder="مثال 2.5" />
          </label>
          <label class="field">أقل من (سعر $)
            <input id="f-below" type="number" step="any" placeholder="مثال 0.8" />
          </label>
          <label class="field">صعود % من المرجع
            <input id="f-pump" type="number" step="any" placeholder="مثال 5" />
          </label>
          <label class="field">هبوط % من المرجع
            <input id="f-dump" type="number" step="any" placeholder="مثال -5" />
          </label>
        </div>
        <label class="field">التهدئة بالدقائق (Cooldown)
          <input id="f-cooldown" type="number" min="0" value="5" />
        </label>
        <button class="btn block" id="btn-save" disabled>💾 حفظ الشرط</button>
      </div>
    </div>
    <h3 style="margin:4px 0 12px">📋 العملات المراقبة</h3>
    <div id="rules-list"></div>
  `
  const addr = $('#f-address')
  $('#btn-fetch').addEventListener('click', () => doFetch(addr.value.trim()))
  $('#btn-save').addEventListener('click', doSave)
  if (!canEdit) {
    $('#f-address').disabled = true
  }
  renderRulesList()
}

async function doFetch(address) {
  if (!address) return toast('أدخل عنوان العقد')
  const btn = $('#btn-fetch')
  btn.disabled = true
  btn.innerHTML = '<span class="spinner"></span> جلب...'
  try {
    const a = await api.price(address)
    state._pending = {
      contractAddress: a.contractAddress || address,
      symbol: a.symbol,
      name: a.name,
      baselinePrice: a.price
    }
    const pv = $('#preview')
    pv.style.display = 'flex'
    $('#pv-name').textContent = a.name || a.symbol || '—'
    $('#pv-sym').textContent = a.symbol || ''
    $('#pv-price').textContent = fmtPrice(a.price)
    $('#form-fields').style.display = 'block'
    $('#btn-save').disabled = !state.unlocked
  } catch (e) {
    toast('فشل الجلب: ' + e.message)
  } finally {
    btn.disabled = false
    btn.textContent = 'جلب السعر والرمز'
  }
}

async function doSave() {
  if (!state.unlocked) return toast('افتح الإدارة أولاً')
  const p = state._pending
  if (!p) return toast('اجلب العملة أولاً')
  const rule = {
    contractAddress: p.contractAddress,
    symbol: p.symbol,
    name: p.name,
    baselinePrice: p.baselinePrice,
    targetAbove: $('#f-above').value,
    targetBelow: $('#f-below').value,
    pumpPct: $('#f-pump').value,
    dumpPct: $('#f-dump').value,
    cooldownMinutes: $('#f-cooldown').value || 5,
    enabled: true
  }
  try {
    await api.saveRule(rule)
    toast('تم حفظ الشرط ✓')
    state._pending = null
    await loadAll()
  } catch (e) {
    toast('خطأ: ' + e.message)
  }
}

function renderRulesList() {
  const list = $('#rules-list')
  if (!state.rules.length) {
    list.innerHTML = `<div class="empty">لا توجد عملات مراقبة بعد. أضف عملة من الأعلى.</div>`
    return
  }
  list.innerHTML = ''
  for (const r of state.rules) {
    const price = r.lastPrice != null ? r.lastPrice : r.baselinePrice
    const base = r.baselinePrice
    const chg = price != null && base ? ((price - base) / base) * 100 : null
    const chgCls = chg == null ? '' : chg >= 0 ? 'up' : 'down'
    const card = h(`
      <div class="card rule-card">
        <div class="rule-head">
          <div>
            <div class="rule-title">${esc(r.symbol || r.name || 'عملة')} ${r.enabled ? '' : '⏸'}</div>
            <div class="rule-sub">${esc(r.contractAddress)}</div>
          </div>
          <div class="rule-price">
            <div class="p">${fmtPrice(price)}</div>
            <div class="chg ${chgCls}">${chg == null ? '' : fmtPct(chg)} <span style="color:var(--muted);font-weight:500">من الأساس</span></div>
          </div>
        </div>
        <div class="rule-tags">
          ${r.targetAbove != null ? `<span class="tag">▲ أعلى ${fmtPrice(r.targetAbove)}</span>` : ''}
          ${r.targetBelow != null ? `<span class="tag">▼ أقل ${fmtPrice(r.targetBelow)}</span>` : ''}
          ${r.pumpPct != null ? `<span class="tag">↑ صعود ${r.pumpPct}%</span>` : ''}
          ${r.dumpPct != null ? `<span class="tag">↓ هبوط ${r.dumpPct}%</span>` : ''}
          <span class="tag">⏱ تهدئة ${r.cooldownMinutes}د</span>
          <span class="tag ${r.enabled ? 'on' : 'off'}">${r.enabled ? 'ON' : 'OFF'}</span>
        </div>
        ${(() => {
          const a = (state.aggregated || {})[r.contractAddress]
          if (!a) return ''
          const prices = a.prices || {}
          const buyUrl = (a.bestBuy && a.bestBuy.url) || ('https://app.ston.fi/swap?chartVisible=false&ft=TON&tt=' + encodeURIComponent(r.contractAddress))
          return `
            <div class="rule-agg" style="margin-top:10px;font-size:13px">
              <div>STON.fi: $${prices.stonfi ?? '—'} | DeDust: $${prices.dedust ?? '—'} | RSI: ${a.rsi15m ?? '—'}</div>
              ${a.bestBuy ? `<span style="color:#16a34a;font-weight:700">أفضل شراء: $${a.bestBuy.price} (${a.bestBuy.dex})</span>` : ''}
              ${a.bestSell ? `<span style="color:#ea580c;font-weight:700;margin-inline-start:8px">أفضل بيع: $${a.bestSell.price} (${a.bestSell.dex})</span>` : ''}
              <div style="margin-top:8px"><a class="btn small" href="${buyUrl}" target="_blank" rel="noopener">تداول الآن</a></div>
            </div>
          `
        })()}
        <div class="row wrap" style="margin-top:12px">
          <label class="switch">
            <input type="checkbox" ${r.enabled ? 'checked' : ''} data-act="toggle" data-id="${esc(r.id)}" ${!state.unlocked ? 'disabled' : ''} />
            <span class="slider"></span>
          </label>
          <button class="btn secondary small" data-act="baseline" data-id="${esc(r.id)}" ${!state.unlocked ? 'disabled' : ''}>↺ إعادة الأساس</button>
          <button class="btn danger small" data-act="delete" data-id="${esc(r.id)}" ${!state.unlocked ? 'disabled' : ''}>🗑 حذف</button>
        </div>
      </div>
    `)
    card.querySelector('[data-act="toggle"]').addEventListener('change', (e) => toggleRule(r.id, e.target.checked))
    card.querySelector('[data-act="baseline"]').addEventListener('click', () => resetBaseline(r.id))
    card.querySelector('[data-act="delete"]').addEventListener('click', () => deleteRule(r.id))
    list.appendChild(card)
  }
}

async function toggleRule(id, enabled) {
  const r = state.rules.find((x) => x.id === id)
  if (!r) return
  try {
    await api.saveRule({ ...r, enabled })
    r.enabled = enabled
    renderRulesList()
  } catch (e) {
    toast('خطأ: ' + e.message)
  }
}

async function resetBaseline(id) {
  const r = state.rules.find((x) => x.id === id)
  if (!r) return
  try {
    const a = await api.price(r.contractAddress)
    await api.saveRule({ ...r, baselinePrice: a.price, referencePrice: a.price })
    r.baselinePrice = a.price
    r.referencePrice = a.price
    toast('تمت إعادة الأساس إلى ' + fmtPrice(a.price))
    renderRulesList()
  } catch (e) {
    toast('خطأ: ' + e.message)
  }
}

async function deleteRule(id) {
  if (!confirm('حذف هذه العملة؟')) return
  try {
    await api.deleteRule(id)
    state.rules = state.rules.filter((r) => r.id !== id)
    renderRulesList()
    toast('تم الحذف')
  } catch (e) {
    toast('خطأ: ' + e.message)
  }
}

/* ───────── Tab 2: Settings ───────── */
function renderSettings() {
  const v = $('#view-settings')
  const c = state.channels || {}
  const md = c.macroDroid || {}
  const nt = c.ntfy || {}
  const wp = c.webPush || {}
  const canEdit = state.unlocked
  v.innerHTML = `
    <div class="card">
      <h3>📲 MacroDroid (رنين مستمر على أندرويد)</h3>
      <label class="field">Webhook URL
        <input id="s-md-url" placeholder="https://trigger.macrodroid.com/..." value="${esc(md.url || '')}" ${!canEdit ? 'disabled' : ''} />
      </label>
      <label class="field">الطريقة
        <select id="s-md-method" ${!canEdit ? 'disabled' : ''}>
          <option value="GET" ${(md.method || 'GET') === 'GET' ? 'selected' : ''}>GET</option>
          <option value="POST" ${md.method === 'POST' ? 'selected' : ''}>POST</option>
        </select>
      </label>
      <div class="hint">أنشئ ماكرو في MacroDroid باستخدام Trigger «Webhook Received» وAction «تشغيل نغمة رنين متواصلة». ضع رابط الـWebhook هنا.</div>
    </div>
    <div class="card">
      <h3>🔔 ntfy (إشعار عاجل يتجاوز عدم الإزعاج)</h3>
      <label class="field">اسم الموضوع (Topic)
        <input id="s-nt-topic" placeholder="stonfi-secret-abc123" value="${esc(nt.topic || '')}" ${!canEdit ? 'disabled' : ''} />
      </label>
      <label class="field">الخادم (اختياري)
        <input id="s-nt-server" placeholder="https://ntfy.sh" value="${esc(nt.server || 'https://ntfy.sh')}" ${!canEdit ? 'disabled' : ''} />
      </label>
      <div class="hint">ثبّت تطبيق ntfy واشترك في نفس الموضوع. الإشعارات تُرسل بأولوية urgent مع نغمة طويلة.</div>
    </div>
    <div class="card">
      <h3>📡 Web Push (إشعار المتصفح)</h3>
      <div class="row wrap">
        <button class="btn secondary" id="s-enable-push">${wp.enabled ? '✓ مفعّل — إعادة الاشتراك' : 'تفعيل Web Push'}</button>
      </div>
      <div class="hint">يسمح للمتصفح بإرسال إشعارات عاجلة مع اهتزاز متكرر حتى التفاعل.</div>
    </div>
    <div class="card">
      <button class="btn block ${canEdit ? '' : 'secondary'}" id="s-save" ${!canEdit ? 'disabled' : ''}>💾 حفظ الإعدادات</button>
      <label class="field">نوع نغمة الرنين
        <select id="s-tone" ${!canEdit ? 'disabled' : ''}>
          <option value="siren">صفارة إنذار متصاعدة</option>
          <option value="alarm">منبه رقمي متقطع</option>
          <option value="bell">جرس تنبيه حاد</option>
          <option value="pulse">نبضة طوارئ سريعة</option>
        </select>
      </label>
      <button class="btn block siren-btn" id="s-siren" style="margin-top:12px">🚨 اختبار صوت الرنين الآن</button>
      <button class="btn block danger" id="s-stop-siren" style="margin-top:8px">⏹ إيقاف الرنين</button>
      <button class="btn block danger" id="s-test-alert" style="margin-top:12px" ${!canEdit ? 'disabled' : ''}>📤 إرسال تنبيه تجريبي عبر القنوات</button>
    </div>
  `
  $('#s-save').addEventListener('click', saveSettings)
  const toneSel = $('#s-tone')
  if (toneSel) {
    toneSel.value = localStorage.getItem('stonfi:tone') || 'siren'
    toneSel.addEventListener('change', () => localStorage.setItem('stonfi:tone', toneSel.value))
    toneSel.addEventListener('input', () => localStorage.setItem('stonfi:tone', toneSel.value))
  }
  $('#s-siren').addEventListener('click', testSiren)
  $('#s-stop-siren').addEventListener('click', () => { stopSiren(); toast('تم إيقاف الرنين'); syncSirenBtn() })
  $('#s-test-alert').addEventListener('click', testAlert)
  $('#s-enable-push').addEventListener('click', doEnablePush)
}

async function saveSettings() {
  if (!state.unlocked) return toast('افتح الإدارة أولاً')
  const channels = {
    macroDroid: { enabled: true, url: $('#s-md-url').value.trim(), method: $('#s-md-method').value },
    ntfy: { enabled: true, topic: $('#s-nt-topic').value.trim(), server: $('#s-nt-server').value.trim() || 'https://ntfy.sh' },
    webPush: { enabled: !!(state.channels.webPush && state.channels.webPush.enabled) }
  }
  try {
    await api.saveChannels(channels)
    state.channels = channels
    toast('تم حفظ الإعدادات ✓')
  } catch (e) {
    toast('خطأ: ' + e.message)
  }
}

async function doEnablePush() {
  try {
    if (!(await pushSupported())) return toast('المتصفح لا يدعم Web Push')
    const key = await getVapidKey()
    if (!key) return toast('VAPID_PUBLIC_KEY غير مهيأ على الخادم')
    await enableWebPush(key)
    state.channels.webPush = { enabled: true }
    if (state.unlocked) await api.saveChannels(state.channels)
    toast('تم تفعيل Web Push ✓')
    renderSettings()
  } catch (e) {
    toast('خطأ: ' + e.message)
  }
}

function currentTone() {
  const sel = $('#s-tone')
  return (sel && sel.value) || localStorage.getItem('stonfi:tone') || 'siren'
}

async function testSiren() {
  if (!isSirenPlaying()) {
    const tone = currentTone()
    localStorage.setItem('stonfi:tone', tone)
    startSiren(tone)
    toast('🚨 الرنين يعمل — اضغط لإيقافه')
    $('#siren-test-float').textContent = '⏹ إيقاف الرنين'
    if ('Notification' in window) {
      try {
        if (Notification.permission === 'default') await Notification.requestPermission()
        if (Notification.permission === 'granted' && navigator.serviceWorker) {
          const reg = await navigator.serviceWorker.ready
          reg.showNotification('🚨 تنبيه سعر STON.fi', {
            body: 'رنين مستمر — اضغط إيقاف',
            requireInteraction: true,
            actions: [{ action: 'stop', title: 'إيقاف الرنين' }]
          })
        }
      } catch (_) {}
    }
  } else {
    stopSiren()
    toast('تم إيقاف الرنين')
    $('#siren-test-float').textContent = '🚨 اختبار الرنين'
  }
}
function isSirenPlaying() {
  return $('#siren-test-float').textContent.includes('إيقاف')
}

// stop from service worker
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.addEventListener('message', (e) => {
    if (e.data && e.data.type === 'STOP_SIREN') {
      stopSiren()
      const btn = document.querySelector('#siren-test-float')
      if (btn) btn.textContent = '🚨 اختبار الرنين'
    }
  })
}

async function testAlert() {
  try {
    const r = await api.testAlert({})
    const ok = (r.delivery || []).filter((d) => d.ok).length
    toast(`تم إرسال التنبيه التجريبي (${ok} قناة نجحت)`)
  } catch (e) {
    toast('خطأ: ' + e.message)
  }
}

/* ───────── Tab 3: History ───────── */
function renderHistory() {
  const v = $('#view-history')
  if (!state.history.length) {
    v.innerHTML = `<div class="card"><div class="empty">لا توجد تنبيهات بعد. ستظهر هنا عند تحقق أي شرط.</div></div>`
    return
  }
  v.innerHTML = `<div class="card"><h3>🗂 آخر ${state.history.length} تنبيه</h3><div id="log-list"></div></div>`
  const list = $('#log-list')
  for (const ev of state.history) {
    const dir = ev.direction === 'down' ? 'down' : 'up'
    const arrow = dir === 'down' ? '📉' : '📈'
    const deliv = (ev.delivery || []).map((d) => {
      const name = d.channel || 'قناة'
      return d.skipped ? '' : `<span class="${d.ok ? 'badge-ok' : 'badge-fail'}">${d.ok ? '✓' : '✗'} ${esc(name)}</span>`
    }).filter(Boolean).join(' ')
    const item = h(`
      <div class="log-item ${dir}">
        <div class="log-top">
          <b>${arrow} ${esc(ev.symbol || ev.name || '')}</b>
          <span>${esc(timeAgo(ev.triggeredAt))}</span>
        </div>
        <div class="log-meta">السعر ${fmtPrice(ev.price)} · ${ev.changePct == null ? '' : fmtPct(ev.changePct)} · ${esc(ev.reason || '')}</div>
        <div class="log-deliv">${deliv || '—'}</div>
      </div>
    `)
    list.appendChild(item)
  }
}

/* ───────── Boot ───────── */
async function boot() {
  renderShell()
  renderNotice()
  // detect storage mode via a probe
  try {
    const r = await fetch('/api/rules')
    if (r.ok) {
      const j = await r.json()
      state.storageMode = j.storage || 'memory'
      renderNotice()
    }
  } catch (_) {}
  await loadAll()
  setInterval(updateScanTime, 20000)
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js').then((reg) => {
      reg.addEventListener('updatefound', () => {
        const nw = reg.installing
        if (!nw) return
        nw.addEventListener('statechange', () => {
          if (nw.state === 'installed' && navigator.serviceWorker.controller) {
            nw.postMessage({ type: 'SKIP_WAITING' })
            window.location.reload()
          }
        })
      })
    }).catch(() => {})
  }
}

// expose storage in rules GET
boot()