const CACHE = 'stonfi-ring-alerts-v7'
const PRECACHE = ['/', '/index.html', '/manifest.webmanifest']

self.addEventListener('message', (e) => {
  if (e.data && e.data.type === 'SKIP_WAITING') self.skipWaiting()
})

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(PRECACHE)).then(() => self.skipWaiting()))
})

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  )
})

self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url)
  if (url.pathname.startsWith('/api/')) return
  if (e.request.method !== 'GET') return
  e.respondWith(
    caches.match(e.request).then((hit) => {
      const fetchPromise = fetch(e.request)
        .then((res) => {
          const copy = res.clone()
          caches.open(CACHE).then((c) => c.put(e.request, copy)).catch(() => {})
          return res
        })
        .catch(() => hit)
      return hit || fetchPromise
    })
  )
})

self.addEventListener('push', (e) => {
  let data = {
    title: '🚨 تنبيه سعر',
    body: 'تحرك سعري حاد على STON.fi',
    tag: 'stonfi-alert'
  }
  try {
    if (e.data) data = { ...data, ...e.data.json() }
  } catch (_) {
    if (e.data) data.body = e.data.text()
  }
  e.waitUntil(
    self.registration.showNotification(data.title, {
      body: data.body,
      tag: data.tag,
      requireInteraction: true,
      vibrate: [500, 150, 500, 150, 800],
      badge: '/icon-192.png',
      icon: '/icon-192.png',
      dir: 'rtl',
      lang: 'ar',
      data: { url: data.url || '/' }
    })
  )
})

self.addEventListener('notificationclick', (e) => {
  if (e.action === 'stop') {
    e.notification.close()
    e.waitUntil(
      clients.matchAll({ type: 'window', includeUncontrolled: true }).then((list) => {
        list.forEach((c) => c.postMessage({ type: 'STOP_SIREN' }))
      })
    )
    return
  }
  e.notification.close()
  const url = e.notification.data && e.notification.data.url ? e.notification.data.url : '/'
  e.waitUntil(
    clients.matchAll({ type: 'window', includeUncontrolled: true }).then((list) => {
      for (const c of list) {
        if (c.url === url && 'focus' in c) return c.focus()
      }
      return clients.openWindow(url)
    })
  )
})