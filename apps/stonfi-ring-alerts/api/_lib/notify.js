import webpush from 'web-push'

function directionMeta(direction) {
  if (direction === 'down') {
    return { arrow: '📉', tag: 'rotating_light,chart_with_downwards_trend', ar: 'هبوط' }
  }
  return { arrow: '📈', tag: 'rotating_light,chart_with_upwards_trend', ar: 'صعود' }
}

function fmtPrice(p) {
  if (p == null) return '—'
  if (p >= 1) return '$' + p.toFixed(4)
  if (p >= 0.01) return '$' + p.toFixed(6)
  return '$' + p.toPrecision(6)
}

export function buildMessage(event) {
  const meta = directionMeta(event.direction)
  // Sign requests (from ton-meme-trader) are not directional — own title.
  if (event.type === 'SIGN_REQUEST') {
    return {
      title: `✍️ ${event.symbol || event.name || 'طلب توقيع'}`,
      message: String(event.status || 'بانتظار توقيع المحفظة'),
      meta: { arrow: '✍️', tag: 'lock,hand', ar: 'توقيع' }
    }
  }
  const change = event.changePct != null ? `${event.changePct > 0 ? '+' : ''}${event.changePct.toFixed(2)}%` : ''
  const title = `${meta.arrow} ${event.symbol || event.name || 'تنبيه'} — ${meta.ar}`
  const message = `${event.name || event.symbol} | السعر ${fmtPrice(event.price)} | ${change}`.trim()
  return { title, message, meta }
}

async function safeFetch(url, opts, timeoutMs = 8000) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    const res = await fetch(url, { ...opts, signal: controller.signal })
    return { ok: res.ok, status: res.status }
  } catch (e) {
    return { ok: false, status: 0, error: e.name === 'AbortError' ? 'timeout' : e.message }
  } finally {
    clearTimeout(timer)
  }
}

export async function sendMacroDroid(channel, event) {
  if (!channel || !channel.url) return { channel: 'macrodroid', ok: false, skipped: true }
  const { title, message } = buildMessage(event)
  const url = new URL(channel.url)
  const params = {
    token: event.symbol || event.name || '',
    direction: event.direction || '',
    price: event.price != null ? String(event.price) : '',
    changePct: event.changePct != null ? event.changePct.toFixed(2) : '',
    title,
    message
  }
  for (const [k, v] of Object.entries(params)) url.searchParams.set(k, v)
  const method = (channel.method || 'GET').toUpperCase()
  const opts = { method, headers: { 'Content-Type': 'application/json' } }
  if (method !== 'GET' && method !== 'HEAD') opts.body = JSON.stringify(params)
  const r = await safeFetch(url.toString(), opts)
  return { channel: 'macrodroid', ok: r.ok, status: r.status, error: r.error }
}

export async function sendNtfy(channel, event) {
  if (!channel || !channel.topic) return { channel: 'ntfy', ok: false, skipped: true }
  const { title, message, meta } = buildMessage(event)
  const base = (channel.server || 'https://ntfy.sh').replace(/\/$/, '')
  const topic = String(channel.topic).replace(/^\/+/, '')
  const url = `${base}/${encodeURIComponent(topic)}`
  const opts = {
    method: 'POST',
    headers: {
      Title: title,
      Priority: 'urgent',
      Tags: meta.tag,
      'Content-Type': 'text/plain; charset=utf-8'
    },
    body: message
  }
  if (channel.token) opts.headers.Authorization = `Bearer ${channel.token}`
  const r = await safeFetch(url, opts)
  return { channel: 'ntfy', ok: r.ok, status: r.status, error: r.error }
}

function configureVapid() {
  const pub = process.env.VAPID_PUBLIC_KEY
  const priv = process.env.VAPID_PRIVATE_KEY
  const subject = process.env.VAPID_SUBJECT || 'mailto:admin@example.com'
  if (!pub || !priv) return null
  return { subject, publicKey: pub, privateKey: priv }
}

/**
 * Build the Web Push (and notification) payload for an alert.
 * `url` carries the target execution/sign URL so the Service Worker can
 * open it from the notification action "التوجه للتنفيذ" — falls back to
 * '/' when the event carries none.
 */
export function buildPushPayload(event) {
  const { title, message } = buildMessage(event)
  return {
    title,
    body: message,
    tag: 'stonfi-' + (event.symbol || 'alert'),
    url: typeof event.url === 'string' && event.url ? event.url : '/',
    direction: event.direction
  }
}

export async function sendWebPush(subscriptions, event) {
  const conf = configureVapid()
  if (!conf || !Array.isArray(subscriptions) || subscriptions.length === 0) {
    return { channel: 'webpush', ok: false, skipped: true }
  }
  webpush.setVapidDetails(conf.subject, conf.publicKey, conf.privateKey)
  const payload = JSON.stringify(buildPushPayload(event))
  const results = await Promise.allSettled(
    subscriptions.map((sub) =>
      webpush
        .sendNotification(sub, payload, { TTL: 3600, urgency: 'high' })
        .then(() => ({ ok: true }))
        .catch((e) => ({ ok: false, error: e.message, statusCode: e.statusCode }))
    )
  )
  const okCount = results.filter((r) => r.status === 'fulfilled' && r.value.ok).length
  return { channel: 'webpush', ok: okCount > 0, delivered: okCount, total: subscriptions.length }
}

export async function dispatchAll(channels, subscriptions, event) {
  const jobs = []
  if (channels.macroDroid && channels.macroDroid.enabled) jobs.push(sendMacroDroid(channels.macroDroid, event))
  if (channels.ntfy && channels.ntfy.enabled) jobs.push(sendNtfy(channels.ntfy, event))
  if (channels.webPush && channels.webPush.enabled) jobs.push(sendWebPush(subscriptions, event))
  const settled = await Promise.allSettled(jobs)
  return settled.map((s) => (s.status === 'fulfilled' ? s.value : { ok: false, error: s.reason?.message }))
}