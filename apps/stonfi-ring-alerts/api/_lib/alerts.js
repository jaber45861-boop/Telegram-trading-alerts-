export const DEFAULT_COOLDOWN_MIN = 5

export function makeId() {
  return 'r_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 8)
}

export function normalizeRule(input) {
  const r = input || {}
  const contractAddress = String(r.contractAddress || '').trim()
  const symbol = String(r.symbol || '').trim().toUpperCase()
  const name = String(r.name || symbol || '').trim()
  const baselinePrice = toNumOrNull(r.baselinePrice)
  const targetAbove = toNumOrNull(r.targetAbove)
  const targetBelow = toNumOrNull(r.targetBelow)
  const pumpPct = toNumOrNull(r.pumpPct)
  const dumpPct = toNumOrNull(r.dumpPct)
  let cooldownMinutes = Number(r.cooldownMinutes)
  if (!Number.isFinite(cooldownMinutes) || cooldownMinutes < 0) cooldownMinutes = DEFAULT_COOLDOWN_MIN
  return {
    id: r.id ? String(r.id) : makeId(),
    contractAddress,
    symbol,
    name,
    baselinePrice,
    targetAbove,
    targetBelow,
    pumpPct,
    dumpPct,
    cooldownMinutes,
    enabled: r.enabled !== false,
    lastPrice: toNumOrNull(r.lastPrice),
    referencePrice: toNumOrNull(r.referencePrice),
    lastCheckedAt: r.lastCheckedAt || null,
    lastTriggeredAt: r.lastTriggeredAt || null,
    lastDirection: r.lastDirection || null,
    // Optional override: where the notification action "التوجه للتنفيذ"
    // should send the user (their own execution/bot URL). https only.
    executionUrl: r.executionUrl && /^https:\/\//i.test(String(r.executionUrl).trim())
      ? String(r.executionUrl).trim()
      : null,
    createdAt: r.createdAt || new Date().toISOString()
  }
}

/**
 * Target execution URL for an alert:
 *  - rule.executionUrl override (https only) wins;
 *  - otherwise a STON.fi swap link pre-filled for the direction:
 *      down (dip → buy)  : TON → token
 *      up   (pump → exit): token → TON
 */
export function executionUrlFor(rule, direction) {
  if (rule && rule.executionUrl && /^https:\/\//i.test(rule.executionUrl)) return rule.executionUrl
  const contract = String((rule && rule.contractAddress) || '').trim()
  if (!contract) return '/'
  if (direction === 'down') return `https://app.ston.fi/swap?ft=TON&tt=${contract}`
  return `https://app.ston.fi/swap?ft=${contract}&tt=TON`
}

function toNumOrNull(v) {
  if (v === null || v === undefined || v === '') return null
  const n = Number(v)
  return Number.isFinite(n) ? n : null
}

export function pctChange(from, to) {
  if (from == null || to == null || from === 0) return null
  return ((to - from) / from) * 100
}

/**
 * Pure evaluation of a single rule against the current price.
 * Returns { triggered: bool, direction, reason, changePct, price }
 * Does NOT mutate the rule; cooldown handled by caller with timestamps.
 */
export function evaluateRule(rule, price, now = Date.now()) {
  const res = { triggered: false, direction: null, reason: null, changePct: null, price }
  if (!rule.enabled) return res
  if (price == null) return res

  if (rule.targetAbove != null && price >= rule.targetAbove) {
    res.triggered = true
    res.direction = 'up'
    res.reason = 'target_above'
    res.changePct = pctChange(rule.baselinePrice, price)
    return res
  }
  if (rule.targetBelow != null && price <= rule.targetBelow) {
    res.triggered = true
    res.direction = 'down'
    res.reason = 'target_below'
    res.changePct = pctChange(rule.baselinePrice, price)
    return res
  }

  const ref = rule.referencePrice != null ? rule.referencePrice : rule.baselinePrice
  const change = pctChange(ref, price)
  res.changePct = change

  if (rule.pumpPct != null && change != null && change >= Math.abs(rule.pumpPct)) {
    res.triggered = true
    res.direction = 'up'
    res.reason = 'pump'
    return res
  }
  if (rule.dumpPct != null && change != null && change <= -Math.abs(rule.dumpPct)) {
    res.triggered = true
    res.direction = 'down'
    res.reason = 'dump'
    return res
  }
  return res
}

/**
 * Decide whether an alert may fire given cooldown + last trigger info.
 * Opposite-direction alerts bypass cooldown.
 */
export function passesCooldown(rule, direction, now = Date.now()) {
  if (!rule.lastTriggeredAt) return true
  if (rule.lastDirection && direction && rule.lastDirection !== direction) return true
  const last = Date.parse(rule.lastTriggeredAt)
  if (!Number.isFinite(last)) return true
  const cooldownMs = (rule.cooldownMinutes ?? DEFAULT_COOLDOWN_MIN) * 60000
  return now - last >= cooldownMs
}

export function buildAlertEvent(rule, result, price) {
  return {
    id: makeId(),
    ruleId: rule.id,
    contractAddress: rule.contractAddress,
    symbol: rule.symbol,
    name: rule.name,
    direction: result.direction,
    reason: result.reason,
    price,
    baselinePrice: rule.baselinePrice,
    changePct: result.changePct != null ? round(result.changePct) : null,
    // Target execution URL opened by the notification action.
    url: executionUrlFor(rule, result.direction),
    triggeredAt: new Date().toISOString()
  }
}

export function round(n, d = 4) {
  if (n == null) return null
  const f = Math.pow(10, d)
  return Math.round(n * f) / f
}