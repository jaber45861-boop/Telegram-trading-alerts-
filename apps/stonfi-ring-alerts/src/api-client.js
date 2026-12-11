const PIN_KEY = 'stonfi_pin'

export function getPin() {
  return localStorage.getItem(PIN_KEY) || ''
}
export function setPin(pin) {
  localStorage.setItem(PIN_KEY, pin)
}
export function clearPin() {
  localStorage.removeItem(PIN_KEY)
}

async function req(path, opts = {}) {
  const pin = getPin()
  const headers = { 'Content-Type': 'application/json', ...(opts.headers || {}) }
  if (pin) headers['x-admin-pin'] = pin
  const res = await fetch(path, { ...opts, headers })
  let data = null
  try {
    data = await res.json()
  } catch (_) {}
  if (!res.ok) {
    const err = new Error((data && data.error) || `HTTP ${res.status}`)
    err.status = res.status
    throw err
  }
  return data
}

export const api = {
  price: (address) => req(`/api/price?address=${encodeURIComponent(address)}`),
  getRules: () => req('/api/rules'),
  saveRule: (rule) => req('/api/rules', { method: 'POST', body: JSON.stringify(rule) }),
  deleteRule: (id) => req(`/api/rules?id=${encodeURIComponent(id)}`, { method: 'DELETE' }),
  saveChannels: (channels) =>
    req('/api/rules', { method: 'POST', body: JSON.stringify({ kind: 'channels', channels }) }),
  testAlert: (body) => req('/api/test-alert', { method: 'POST', body: JSON.stringify(body || {}) }),
  pushSubscribe: (subscription) =>
    req('/api/push-subscribe', { method: 'POST', body: JSON.stringify({ subscription }) })
}