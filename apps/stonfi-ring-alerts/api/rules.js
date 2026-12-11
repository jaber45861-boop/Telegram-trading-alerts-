import { getJSON, setJSON, delKey, storageMode } from './_lib/storage.js'
import { send, checkPin, readBody } from './_lib/http.js'
import { normalizeRule } from './_lib/alerts.js'

export default async function handler(req, res) {
  const url = new URL(req.url, 'http://localhost')

  if (req.method === 'GET') {
    const rules = (await getJSON('rules', [])) || []
    const channels = (await getJSON('channels', {})) || {}
    const history = (await getJSON('history', [])) || []
    return send(res, 200, { rules, channels, history, storage: storageMode() })
  }

  if (req.method === 'POST') {
    const pin = checkPin(req)
    if (!pin.ok) return send(res, pin.status, { error: pin.error })
    const body = await readBody(req)

    if (body.kind === 'channels') {
      const channels = body.channels || {}
      await setJSON('channels', channels)
      return send(res, 200, { ok: true, channels })
    }

    const rules = (await getJSON('rules', [])) || []
    const rule = normalizeRule(body)
    if (!rule.contractAddress) return send(res, 400, { error: 'contractAddress required' })

    const idx = rules.findIndex((r) => r.id === rule.id)
    if (idx >= 0) rules[idx] = { ...rules[idx], ...rule }
    else rules.push(rule)

    await setJSON('rules', rules)
    return send(res, 200, { ok: true, rule, rules })
  }

  if (req.method === 'DELETE') {
    const pin = checkPin(req)
    if (!pin.ok) return send(res, pin.status, { error: pin.error })
    const id = url.searchParams.get('id')
    if (!id) return send(res, 400, { error: 'id required' })
    let rules = (await getJSON('rules', [])) || []
    rules = rules.filter((r) => r.id !== id)
    await setJSON('rules', rules)
    return send(res, 200, { ok: true, rules })
  }

  return send(res, 405, { error: 'method not allowed' })
}