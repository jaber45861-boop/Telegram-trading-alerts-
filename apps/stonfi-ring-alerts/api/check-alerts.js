import { getJSON, setJSON } from './_lib/storage.js'
import { send, checkCron } from './_lib/http.js'
import { fetchAsset } from './_lib/stonfi.js'
import { evaluateRule, passesCooldown, buildAlertEvent } from './_lib/alerts.js'
import { dispatchAll } from './_lib/notify.js'

const HISTORY_KEY = 'history'
const HISTORY_MAX = 50
const SUBS_KEY = 'push_subs'

export default async function handler(req, res) {
  const url = new URL(req.url, 'http://localhost')
  const cron = checkCron(req, url)
  if (!cron.ok) return send(res, cron.status, { error: cron.error })

  const started = Date.now()
  const rules = (await getJSON('rules', [])) || []
  const channels = (await getJSON('channels', {})) || {}
  const subscriptions = (await getJSON(SUBS_KEY, [])) || []
  const history = (await getJSON(HISTORY_KEY, [])) || []
  const aggregated = (await getJSON('aggregated_prices', {})) || {}

  const enabled = rules.filter((r) => r.enabled && r.contractAddress)

  const results = await Promise.allSettled(
    enabled.map(async (rule) => {
      const agg = aggregated[rule.contractAddress]
      const fresh = agg && agg.updatedAt && (Date.now() - Date.parse(agg.updatedAt) < 3 * 60 * 1000)
      let price = null
      let dex = null
      if (fresh) {
        if (rule.targetBelow != null || rule.targetBuyPrice != null) {
          price = agg.bestBuy?.price ?? null
          dex = agg.bestBuy?.dex ?? null
        } else {
          price = agg.bestSell?.price ?? null
          dex = agg.bestSell?.dex ?? null
        }
      }
      if (price == null) {
        const asset = await fetchAsset(rule.contractAddress)
        price = asset.price
      }
      return { rule, price, dex }
    })
  )

  let triggered = 0
  let errors = 0
  const events = []
  const updated = new Map()

  for (const r of results) {
    if (r.status === 'rejected') {
      errors++
      continue
    }
    const { rule, price, dex } = r.value
    const now = Date.now()

    const next = { ...rule }
    next.lastPrice = price
    next.lastCheckedAt = new Date(now).toISOString()
    if (price != null && next.referencePrice == null) next.referencePrice = price

    const result = evaluateRule(next, price, now)
    if (result.triggered && passesCooldown(next, result.direction, now)) {
      const event = buildAlertEvent(next, result, price)
      events.push(event)
      triggered++
      next.lastTriggeredAt = event.triggeredAt
      next.lastDirection = result.direction
      next.referencePrice = price
    }
    updated.set(rule.id, next)
  }

  if (updated.size > 0) {
    const current = (await getJSON('rules', [])) || []
    const merged = current.map((r) => (updated.has(r.id) ? updated.get(r.id) : r))
    await setJSON('rules', merged)
  }

  if (events.length > 0) {
    const dispatchResults = await Promise.allSettled(
      events.map((ev) => dispatchAll(channels, subscriptions, ev))
    )
    const delivery = dispatchResults.map((d) =>
      d.status === 'fulfilled' ? d.value : [{ ok: false, error: d.reason?.message }]
    )
    events.forEach((ev, i) => {
      ev.delivery = delivery[i]
    })
    const mergedHistory = [...events].reverse().concat(history).slice(0, HISTORY_MAX)
    await setJSON(HISTORY_KEY, mergedHistory)
  }

  return send(res, 200, {
    checked: enabled.length,
    triggered,
    errors,
    timestamp: new Date(started).toISOString(),
    durationMs: Date.now() - started
  })
}