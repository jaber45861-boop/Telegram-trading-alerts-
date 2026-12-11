import { timingSafeEqual } from 'node:crypto'
import { send, readBody } from './_lib/http.js'
import { getJSON, setJSON } from './_lib/storage.js'
import { dispatchAll } from './_lib/notify.js'
import { executionUrlFor } from './_lib/alerts.js'

const HISTORY_MAX = 50
const VALID_TYPES = ['BUY', 'SELL', 'SIGN_REQUEST']

function safeEqual(a, b) {
  const ba = Buffer.from(String(a))
  const bb = Buffer.from(String(b))
  if (ba.length !== bb.length) return false
  return timingSafeEqual(ba, bb)
}

function toNum(v) {
  const n = Number(v)
  return Number.isFinite(n) ? n : null
}

function str(v, max = 400) {
  return v == null ? '' : String(v).slice(0, max)
}

/**
 * POST /api/ring-ingest — receiver for ton-meme-trader's RING_ALERT_WEBHOOK.
 *
 * Body (sent by apps/ton-meme-trader/api/_notify.js):
 *   { source, sentAt, type: BUY|SELL|SIGN_REQUEST, message, link, address,
 *     symbol, price, status, requestId, identity, network }
 * Auth: x-ring-alert-secret header must equal RING_ALERT_SECRET (fail-closed).
 *
 * `link` (the execution/sign URL) is carried into the event as `url` so the
 * Web Push payload + Service Worker action "التوجه للتنفيذ" open it directly.
 */
export default async function handler(req, res) {
  if (req.method !== 'POST') return send(res, 405, { error: 'method_not_allowed' })

  const secret = process.env.RING_ALERT_SECRET
  if (!secret) return send(res, 500, { error: 'RING_ALERT_SECRET not configured' })
  const got = req.headers['x-ring-alert-secret']
  if (!got || !safeEqual(got, secret)) return send(res, 401, { error: 'unauthorized' })

  let body = req.body
  if (!body || typeof body !== 'object') body = await readBody(req)
  if (typeof body === 'string') {
    try {
      body = JSON.parse(body)
    } catch {
      body = {}
    }
  }

  const type = VALID_TYPES.includes(str(body.type, 20).toUpperCase())
    ? str(body.type, 20).toUpperCase()
    : null
  if (!type) return send(res, 400, { error: 'invalid_type', expected: VALID_TYPES })

  const symbol = str(body.symbol, 32) || 'TOKEN'
  const address = str(body.address || body.token, 80)
  const link = str(body.url || body.link, 500)
  const direction = type === 'SELL' ? 'up' : type === 'BUY' ? 'down' : null
  // Prefer the sender's execution/sign URL; otherwise pre-fill a STON.fi
  // swap link for BUY/SELL (SIGN_REQUEST without a link stays on '/').
  const targetUrl = link || (direction ? executionUrlFor({ contractAddress: address }, direction) : '/')

  const event = {
    id: 'ring_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 8),
    ruleId: 'ring',
    type,
    contractAddress: address,
    symbol,
    name: symbol,
    direction,
    reason: 'ring_' + type.toLowerCase(),
    price: toNum(body.price),
    baselinePrice: null,
    changePct: null,
    // Target execution/sign URL — this is what the notification action
    // "التوجه للتنفيذ" opens.
    url: targetUrl,
    source: str(body.source, 60) || 'ton-meme-trader',
    status: str(body.status, 200) || null,
    requestId: str(body.requestId, 60) || null,
    triggeredAt: new Date().toISOString()
  }

  const channels = (await getJSON('channels', {})) || {}
  const subscriptions = (await getJSON('push_subs', [])) || []
  const delivery = await dispatchAll(channels, subscriptions, event)

  const history = (await getJSON('history', [])) || []
  history.unshift(event)
  await setJSON('history', history.slice(0, HISTORY_MAX))

  return send(res, 200, { ok: true, event, delivery })
}
