import { getJSON } from './_lib/storage.js'
import { send, checkPin, readBody } from './_lib/http.js'
import { dispatchAll } from './_lib/notify.js'

export default async function handler(req, res) {
  if (req.method !== 'POST') return send(res, 405, { error: 'method not allowed' })
  const pin = checkPin(req)
  if (!pin.ok) return send(res, pin.status, { error: pin.error })

  const body = await readBody(req)
  const channels = (await getJSON('channels', {})) || {}
  const subscriptions = (await getJSON('push_subs', [])) || []

  const event = {
    id: 'test_' + Date.now().toString(36),
    ruleId: 'test',
    contractAddress: '',
    symbol: body.symbol || 'TEST',
    name: body.name || 'اختبار',
    direction: body.direction === 'down' ? 'down' : 'up',
    reason: 'test',
    price: body.price != null ? Number(body.price) : 1.234,
    baselinePrice: body.price != null ? Number(body.price) : 1.0,
    changePct: body.changePct != null ? Number(body.changePct) : 5.0,
    url: typeof body.url === 'string' && /^https?:\/\//.test(body.url) ? body.url : '/',
    triggeredAt: new Date().toISOString()
  }

  const results = await dispatchAll(channels, subscriptions, event)
  return send(res, 200, { ok: true, event, delivery: results })
}