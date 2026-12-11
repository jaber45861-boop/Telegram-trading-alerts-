import { test, after } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import {
  evaluateRule,
  passesCooldown,
  normalizeRule,
  pctChange,
  buildAlertEvent,
  executionUrlFor
} from '../api/_lib/alerts.js'
import { parseAsset } from '../api/_lib/stonfi.js'
import { buildMessage, buildPushPayload } from '../api/_lib/notify.js'
import ringIngest from '../api/ring-ingest.js'

const base = {
  id: 'r1',
  contractAddress: 'EQabc',
  symbol: 'TON',
  name: 'Toncoin',
  baselinePrice: 2.0,
  referencePrice: 2.0,
  targetAbove: null,
  targetBelow: null,
  pumpPct: null,
  dumpPct: null,
  cooldownMinutes: 5,
  enabled: true,
  lastTriggeredAt: null,
  lastDirection: null
}

test('target above triggers', () => {
  const r = { ...base, targetAbove: 2.5 }
  const res = evaluateRule(r, 2.6)
  assert.equal(res.triggered, true)
  assert.equal(res.direction, 'up')
  assert.equal(res.reason, 'target_above')
})

test('target below triggers', () => {
  const r = { ...base, targetBelow: 1.5 }
  const res = evaluateRule(r, 1.4)
  assert.equal(res.triggered, true)
  assert.equal(res.direction, 'down')
  assert.equal(res.reason, 'target_below')
})

test('target not reached does not trigger', () => {
  const r = { ...base, targetAbove: 3.0 }
  const res = evaluateRule(r, 2.5)
  assert.equal(res.triggered, false)
})

test('pump percent triggers on rise from baseline', () => {
  const r = { ...base, pumpPct: 5 }
  const res = evaluateRule(r, 2.2) // +10%
  assert.equal(res.triggered, true)
  assert.equal(res.direction, 'up')
  assert.equal(res.reason, 'pump')
})

test('pump percent does not trigger below threshold', () => {
  const r = { ...base, pumpPct: 5 }
  const res = evaluateRule(r, 2.05) // +2.5%
  assert.equal(res.triggered, false)
})

test('dump percent triggers on drop from baseline', () => {
  const r = { ...base, dumpPct: 5 }
  const res = evaluateRule(r, 1.8) // -10%
  assert.equal(res.triggered, true)
  assert.equal(res.direction, 'down')
  assert.equal(res.reason, 'dump')
})

test('dump percent uses negative input normalized to abs', () => {
  const r = { ...base, dumpPct: -5 }
  const res = evaluateRule(r, 1.85) // -7.5%
  assert.equal(res.triggered, true)
  assert.equal(res.direction, 'down')
})

test('pump/dump uses referencePrice when present', () => {
  const r = { ...base, referencePrice: 1.0, pumpPct: 5 }
  const res = evaluateRule(r, 1.1) // +10% from reference
  assert.equal(res.triggered, true)
  assert.equal(res.direction, 'up')
})

test('disabled rule never triggers', () => {
  const r = { ...base, enabled: false, targetAbove: 0.0001 }
  const res = evaluateRule(r, 100)
  assert.equal(res.triggered, false)
})

test('null price never triggers', () => {
  const r = { ...base, targetAbove: 0 }
  const res = evaluateRule(r, null)
  assert.equal(res.triggered, false)
})

test('cooldown blocks same-direction within window', () => {
  const now = Date.parse('2026-01-01T00:00:00Z')
  const r = { ...base, lastTriggeredAt: '2026-01-01T00:00:00Z', lastDirection: 'up', cooldownMinutes: 5 }
  // 1 minute later, same direction -> blocked
  assert.equal(passesCooldown(r, 'up', now + 60000), false)
})

test('cooldown allows after window elapses', () => {
  const now = Date.parse('2026-01-01T00:05:00Z')
  const r = { ...base, lastTriggeredAt: '2026-01-01T00:00:00Z', lastDirection: 'up', cooldownMinutes: 5 }
  assert.equal(passesCooldown(r, 'up', now), true)
})

test('opposite direction bypasses cooldown', () => {
  const now = Date.parse('2026-01-01T00:00:30Z')
  const r = { ...base, lastTriggeredAt: '2026-01-01T00:00:00Z', lastDirection: 'up', cooldownMinutes: 5 }
  assert.equal(passesCooldown(r, 'down', now), true)
})

test('no prior trigger always passes cooldown', () => {
  const r = { ...base, lastTriggeredAt: null }
  assert.equal(passesCooldown(r, 'up', Date.now()), true)
})

test('pctChange computes correctly', () => {
  assert.ok(Math.abs(pctChange(2.0, 2.2) - 10) < 1e-9)
  assert.ok(Math.abs(pctChange(2.0, 1.8) - -10) < 1e-9)
  assert.equal(pctChange(0, 5), null)
  assert.equal(pctChange(null, 5), null)
})

test('normalizeRule defaults and coercion', () => {
  const r = normalizeRule({ contractAddress: 'EQx', symbol: 'ton', cooldownMinutes: -3 })
  assert.equal(r.symbol, 'TON')
  assert.equal(r.cooldownMinutes, 5)
  assert.equal(r.enabled, true)
  assert.ok(r.id)
})

test('parseAsset extracts fields and usd price fallback', () => {
  const a = parseAsset({
    contract_address: 'EQx',
    symbol: 'TON',
    display_name: 'Toncoin',
    decimals: '9',
    dex_usd_price: '2.5'
  })
  assert.equal(a.symbol, 'TON')
  assert.equal(a.name, 'Toncoin')
  assert.equal(a.price, 2.5)
  assert.equal(a.decimals, 9)
})

test('parseAsset prefers dex_price_usd', () => {
  const a = parseAsset({
    contract_address: 'EQx',
    symbol: 'X',
    dex_price_usd: '1.11',
    dex_usd_price: '9.99'
  })
  assert.equal(a.price, 1.11)
})

test('parseAsset throws on empty', () => {
  assert.throws(() => parseAsset(null))
})

// ─────────────────────────────────────────────────────────────
// Round-13: execution URL in push payload + SW actions + ring-ingest
// ─────────────────────────────────────────────────────────────

test('buildPushPayload carries event url', () => {
  const p = buildPushPayload({
    symbol: 'STON',
    direction: 'down',
    url: 'https://app.ston.fi/swap?ft=TON&tt=EQx'
  })
  assert.equal(p.url, 'https://app.ston.fi/swap?ft=TON&tt=EQx')
  assert.equal(p.tag, 'stonfi-STON')
})

test('buildPushPayload falls back to / when no url', () => {
  assert.equal(buildPushPayload({ symbol: 'STON', direction: 'up' }).url, '/')
})

test('executionUrlFor builds STON.fi swap link by direction', () => {
  const rule = { contractAddress: 'EQabc' }
  assert.equal(executionUrlFor(rule, 'down'), 'https://app.ston.fi/swap?ft=TON&tt=EQabc')
  assert.equal(executionUrlFor(rule, 'up'), 'https://app.ston.fi/swap?ft=EQabc&tt=TON')
  assert.equal(executionUrlFor({ contractAddress: '' }, 'up'), '/')
})

test('executionUrlFor prefers https executionUrl override', () => {
  const rule = { contractAddress: 'EQabc', executionUrl: 'https://bot.example/run' }
  assert.equal(executionUrlFor(rule, 'up'), 'https://bot.example/run')
  assert.equal(
    executionUrlFor({ contractAddress: 'EQabc', executionUrl: 'http://bad' }, 'up'),
    'https://app.ston.fi/swap?ft=EQabc&tt=TON'
  )
})

test('normalizeRule keeps only https executionUrl', () => {
  assert.equal(normalizeRule({ executionUrl: 'https://x.example/y' }).executionUrl, 'https://x.example/y')
  assert.equal(normalizeRule({ executionUrl: 'http://x.example/y' }).executionUrl, null)
  assert.equal(normalizeRule({}).executionUrl, null)
})

test('buildAlertEvent includes execution url', () => {
  const ev = buildAlertEvent(
    { ...base, contractAddress: 'EQabc' },
    { direction: 'down', reason: 'pump', changePct: 1 },
    2.2
  )
  assert.equal(ev.url, 'https://app.ston.fi/swap?ft=TON&tt=EQabc')
})

test('buildMessage gives SIGN_REQUEST its own title', () => {
  const m = buildMessage({ type: 'SIGN_REQUEST', symbol: 'XYZ', status: 'بانتظار التوقيع' })
  assert.ok(m.title.includes('✍️'))
  assert.ok(m.title.includes('XYZ'))
  assert.equal(m.message, 'بانتظار التوقيع')
})

test('sw.js has requireInteraction, renotify and the two Arabic actions', () => {
  const sw = readFileSync(new URL('../public/sw.js', import.meta.url), 'utf8')
  assert.ok(sw.includes('requireInteraction: true'))
  assert.ok(sw.includes('renotify: true'))
  assert.ok(sw.includes("{ action: 'open', title: 'التوجه للتنفيذ' }"))
  assert.ok(sw.includes("{ action: 'close', title: 'إغلاق الرنين' }"))
  assert.ok(sw.includes("action === 'close'"))
  assert.ok(sw.includes('STOP_SIREN'))
})

// ring-ingest — receiver of ton-meme-trader's RING_ALERT_WEBHOOK
function mockRes() {
  return {
    statusCode: 0,
    body: null,
    setHeader() {},
    end(b) {
      this.body = b
    }
  }
}

after(() => {
  delete process.env.RING_ALERT_SECRET
})

test('ring-ingest rejects when RING_ALERT_SECRET unset', async () => {
  delete process.env.RING_ALERT_SECRET
  const res = mockRes()
  await ringIngest({ method: 'POST', headers: {} }, res)
  assert.equal(res.statusCode, 500)
})

test('ring-ingest rejects wrong secret', async () => {
  process.env.RING_ALERT_SECRET = 'top-secret'
  const res = mockRes()
  await ringIngest(
    { method: 'POST', headers: { 'x-ring-alert-secret': 'nope' }, body: { type: 'BUY' } },
    res
  )
  assert.equal(res.statusCode, 401)
})

test('ring-ingest allows only POST', async () => {
  process.env.RING_ALERT_SECRET = 'top-secret'
  const res = mockRes()
  await ringIngest(
    { method: 'GET', headers: { 'x-ring-alert-secret': 'top-secret' } },
    res
  )
  assert.equal(res.statusCode, 405)
})

test('ring-ingest carries link as event url (SIGN_REQUEST)', async () => {
  process.env.RING_ALERT_SECRET = 'top-secret'
  const res = mockRes()
  await ringIngest(
    {
      method: 'POST',
      headers: { 'x-ring-alert-secret': 'top-secret' },
      body: {
        type: 'SIGN_REQUEST',
        symbol: 'XYZ',
        address: 'EQa',
        link: 'https://sign.example/x',
        status: 'بانتظار التوقيع'
      }
    },
    res
  )
  assert.equal(res.statusCode, 200)
  const out = JSON.parse(res.body)
  assert.equal(out.ok, true)
  assert.equal(out.event.url, 'https://sign.example/x')
  assert.equal(out.event.type, 'SIGN_REQUEST')
  assert.equal(out.event.direction, null)
})

test('ring-ingest BUY without link falls back to swap url', async () => {
  process.env.RING_ALERT_SECRET = 'top-secret'
  const res = mockRes()
  await ringIngest(
    {
      method: 'POST',
      headers: { 'x-ring-alert-secret': 'top-secret' },
      body: { type: 'BUY', symbol: 'ABC', address: 'EQb' }
    },
    res
  )
  assert.equal(res.statusCode, 200)
  const out = JSON.parse(res.body)
  assert.equal(out.event.direction, 'down')
  assert.equal(out.event.url, 'https://app.ston.fi/swap?ft=TON&tt=EQb')
})

test('ring-ingest invalid type → 400', async () => {
  process.env.RING_ALERT_SECRET = 'top-secret'
  const res = mockRes()
  await ringIngest(
    {
      method: 'POST',
      headers: { 'x-ring-alert-secret': 'top-secret' },
      body: { type: 'TRANSFER' }
    },
    res
  )
  assert.equal(res.statusCode, 400)
})