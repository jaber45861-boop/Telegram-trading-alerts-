export function send(res, status, body) {
  res.statusCode = status
  res.setHeader('Content-Type', 'application/json; charset=utf-8')
  res.setHeader('Cache-Control', 'no-store')
  res.end(JSON.stringify(body))
}

export function getPin(req) {
  return req.headers['x-admin-pin'] || ''
}

export function checkPin(req) {
  const expected = process.env.ADMIN_PIN
  if (!expected) return { ok: false, status: 500, error: 'ADMIN_PIN not configured' }
  if (getPin(req) !== expected) return { ok: false, status: 401, error: 'unauthorized' }
  return { ok: true }
}

export function checkCron(req, url) {
  const expected = process.env.CRON_SECRET
  if (!expected) return { ok: false, status: 500, error: 'CRON_SECRET not configured' }
  const secret = url.searchParams.get('secret') || req.headers['x-cron-secret']
  if (secret !== expected) return { ok: false, status: 401, error: 'unauthorized' }
  return { ok: true }
}

export function readBody(req) {
  return new Promise((resolve) => {
    let data = ''
    req.on('data', (c) => {
      data += c
      if (data.length > 1e6) req.destroy()
    })
    req.on('end', () => {
      if (!data) return resolve({})
      try {
        resolve(JSON.parse(data))
      } catch {
        resolve({})
      }
    })
    req.on('error', () => resolve({}))
  })
}