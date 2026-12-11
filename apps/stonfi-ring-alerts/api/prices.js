import { getJSON, setJSON } from './_lib/storage.js'
import { send } from './_lib/http.js'

const PIN = process.env.ADMIN_PIN

function authed(req, url) {
  const header = req.headers['authorization'] || ''
  const token = header.startsWith('Bearer ') ? header.slice(7).trim() : ''
  const qpin = url.searchParams.get('pin')
  const provided = token || qpin || ''
  if (!PIN) return false
  return provided === PIN
}

export default async function handler(req, res) {
  const url = new URL(req.url, 'http://localhost')

  if (req.method === 'GET') {
    const rules = (await getJSON('rules', [])) || []
    const aggregated = (await getJSON('aggregated_prices', {})) || {}
    return send(res, 200, { rules, aggregated_prices: aggregated })
  }

  if (req.method === 'POST') {
    if (!authed(req, url)) return send(res, 401, { error: 'unauthorized' })
    let body = ''
    req.on('data', (c) => { body += c })
    await new Promise((resolve) => req.on('end', resolve))
    let data = {}
    try { data = JSON.parse(body || '{}') } catch { data = {} }
    const list = Array.isArray(data.prices) ? data.prices : (Array.isArray(data) ? data : [])
    const agg = (await getJSON('aggregated_prices', {})) || {}
    for (const item of list) {
      if (!item || !item.tokenAddress) continue
      agg[item.tokenAddress] = {
        tokenAddress: item.tokenAddress,
        symbol: item.symbol,
        prices: item.prices || {},
        bestBuy: item.bestBuy || null,
        bestSell: item.bestSell || null,
        rsi15m: item.rsi15m ?? null,
        updatedAt: item.updatedAt || new Date().toISOString()
      }
    }
    await setJSON('aggregated_prices', agg)
    return send(res, 200, { ok: true, count: list.length })
  }

  return send(res, 405, { error: 'method not allowed' })
}