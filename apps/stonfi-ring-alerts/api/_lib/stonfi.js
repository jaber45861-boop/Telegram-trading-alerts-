const BASE = 'https://api.ston.fi/v1'

function num(v) {
  const n = typeof v === 'string' ? parseFloat(v) : v
  return Number.isFinite(n) ? n : null
}

export function parseAsset(raw) {
  if (!raw || typeof raw !== 'object') {
    throw new Error('stonfi: empty response')
  }
  const contractAddress = raw.contract_address || ''
  const symbol = raw.symbol || ''
  const displayName = raw.display_name || raw.name || symbol
  const decimals = num(raw.decimals) ?? 9
  let price = num(raw.dex_price_usd)
  if (price == null) price = num(raw.dex_usd_price)
  if (price == null) price = num(raw.price_usd)
  return {
    contractAddress,
    symbol,
    name: displayName,
    displayName,
    decimals,
    price
  }
}

export async function fetchAsset(contractAddress, { timeoutMs = 8000 } = {}) {
  if (!contractAddress || !/^[A-Za-z0-9_-]+$/.test(contractAddress)) {
    throw new Error('stonfi: invalid contract address')
  }
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    const res = await fetch(`${BASE}/assets/${encodeURIComponent(contractAddress)}`, {
      headers: { Accept: 'application/json' },
      signal: controller.signal
    })
    if (!res.ok) {
      throw new Error(`stonfi: HTTP ${res.status}`)
    }
    const json = await res.json()
    return parseAsset(json)
  } catch (e) {
    if (e.name === 'AbortError') throw new Error('stonfi: timeout')
    throw e
  } finally {
    clearTimeout(timer)
  }
}