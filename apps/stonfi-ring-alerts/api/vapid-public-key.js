import { send } from './_lib/http.js'

export default async function handler(req, res) {
  const key = process.env.VAPID_PUBLIC_KEY || null
  return send(res, 200, { key })
}