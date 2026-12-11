import { getJSON, setJSON } from './_lib/storage.js'
import { send, readBody } from './_lib/http.js'

const SUBS_KEY = 'push_subs'

export default async function handler(req, res) {
  if (req.method !== 'POST') return send(res, 405, { error: 'method not allowed' })
  const body = await readBody(req)
  const sub = body.subscription
  if (!sub || !sub.endpoint) return send(res, 400, { error: 'subscription required' })

  let subs = (await getJSON(SUBS_KEY, [])) || []
  const existing = subs.findIndex((s) => s.endpoint === sub.endpoint)
  if (existing >= 0) subs[existing] = sub
  else subs.push(sub)
  if (subs.length > 50) subs = subs.slice(-50)
  await setJSON(SUBS_KEY, subs)
  return send(res, 200, { ok: true, count: subs.length })
}