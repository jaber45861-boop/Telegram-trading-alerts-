import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  evaluateRule,
  passesCooldown,
  normalizeRule,
  pctChange
} from '../api/_lib/alerts.js'
import { parseAsset } from '../api/_lib/stonfi.js'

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