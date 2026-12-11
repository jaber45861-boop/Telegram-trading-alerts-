const CACHE = 'stonfi-ring-alerts-v8'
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

/**
 * Ask every open page to stop the in-page siren (AudioContext) — used by
 * every notification action so "stop the ringtone" always works even when
 * the siren was started by the page.
 */
function stopSirenEverywhere() {
  return clients
    .matchAll({ type: 'window', includeUncontrolled: true })
    .then((list) => {
      list.forEach((c) => c.postMessage({ type: 'STOP_SIREN' }))
    })
}

/** Open (or focus) the target execution/sign URL in a window. */
function openTarget(url) {
  return clients.matchAll({ type: 'window', includeUncontrolled: true }).then((list) => {
    for (const c of list) {
      if (c.url === url && 'focus' in c) return c.focus()
    }
    return clients.openWindow(url)
  })
}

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
      // Sticky notification with sound re-armed on every alert of the same
      // tag, plus two explicit actions:
      requireInteraction: true,
      renotify: true,
      actions: [
        { action: 'open', title: 'التوجه للتنفيذ' },
        { action: 'close', title: 'إغلاق الرنين' }
      ],
      vibrate: [500, 150, 500, 150, 800],
      badge: '/icon-192.png',
      icon: '/icon-192.png',
      dir: 'rtl',
      lang: 'ar',
      // url = target execution/sign URL carried in the push payload
      data: { url: data.url || '/' }
    })
  )
})

self.addEventListener('notificationclick', (e) => {
  const action = e.action || ''
  const target =
    (e.notification.data && e.notification.data.url) || '/'

  // "إغلاق الرنين" — stop the ringtone and dismiss the notification.
  if (action === 'close' || action === 'stop') {
    e.notification.close()
    e.waitUntil(stopSirenEverywhere())
    return
  }

  // "التوجه للتنفيذ" (action 'open') or a plain click on the body:
  // stop the ringtone, dismiss, then open/focus the execution URL.
  e.notification.close()
  e.waitUntil(stopSirenEverywhere().then(() => openTarget(target)))
})
