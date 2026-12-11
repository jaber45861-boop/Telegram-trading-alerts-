const KEY_PREFIX = 'stonfi:'

const mem = new Map()

function memGet(k) {
  const v = mem.get(k)
  return v === undefined ? null : v
}
function memSet(k, v) {
  mem.set(k, v)
  return 'OK'
}
function memDel(k) {
  mem.delete(k)
  return 1
}

function clean(v) {
  if (v == null) return ''
  let s = String(v).trim()
  // strip surrounding quotes (common when pasted into Vercel env UI)
  if ((s.startsWith('"') && s.endsWith('"')) || (s.startsWith("'") && s.endsWith("'"))) {
    s = s.slice(1, -1).trim()
  }
  return s
}

function pickEnv() {
  const url = clean(process.env.UPSTASH_REDIS_REST_URL)
  const token = clean(process.env.UPSTASH_REDIS_REST_TOKEN)
  if (url && token) return { mode: 'upstash', url, token }
  const kvUrl = clean(process.env.KV_REST_API_URL)
  const kvToken = clean(process.env.KV_REST_API_TOKEN)
  if (kvUrl && kvToken) return { mode: 'kv', url: kvUrl, token: kvToken }
  return { mode: 'memory' }
}

let cached = null
let cachedSig = ''
function backend() {
  const cfg = pickEnv()
  const sig = `${cfg.mode}:${cfg.url || ''}`
  if (cached && cachedSig === sig) return cached
  cachedSig = sig
  if (cfg.mode === 'memory') {
    cached = { mode: 'memory', get: memGet, set: memSet, del: memDel }
  } else {
    const base = cfg.url.replace(/\/$/, '')
    const headers = {
      Authorization: `Bearer ${cfg.token}`,
      'Content-Type': 'application/json'
    }
    const command = async (cmd) => {
      const res = await fetch(`${base}/${cmd}`, { headers })
      if (!res.ok) throw new Error(`storage ${cmd} failed: ${res.status}`)
      return res.json()
    }
    cached = {
      mode: cfg.mode,
      async get(k) {
        const r = await command(`get/${encodeURIComponent(k)}`)
        return r.result ?? null
      },
      async set(k, v) {
        await command(`set/${encodeURIComponent(k)}/${encodeURIComponent(JSON.stringify(v))}`)
        return 'OK'
      },
      async del(k) {
        await command(`del/${encodeURIComponent(k)}`)
        return 1
      }
    }
  }
  return cached
}

export function storageMode() {
  return backend().mode
}

export async function getJSON(key, fallback = null) {
  const k = KEY_PREFIX + key
  try {
    const raw = await backend().get(k)
    if (raw == null) return fallback
    return typeof raw === 'string' ? JSON.parse(raw) : raw
  } catch (e) {
    console.error('getJSON error', key, e.message)
    return fallback
  }
}

export async function setJSON(key, value) {
  const k = KEY_PREFIX + key
  try {
    await backend().set(k, value)
    return true
  } catch (e) {
    console.error('setJSON error', key, e.message)
    return false
  }
}

export async function delKey(key) {
  const k = KEY_PREFIX + key
  try {
    await backend().del(k)
    return true
  } catch (e) {
    console.error('delKey error', key, e.message)
    return false
  }
}