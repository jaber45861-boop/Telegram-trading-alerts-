import { api } from './api-client.js'

function urlB64ToUint8Array(base64String) {
  const padding = '='.repeat((4 - (base64String.length % 4)) % 4)
  const base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/')
  const raw = atob(base64)
  const out = new Uint8Array(raw.length)
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i)
  return out
}

export async function pushSupported() {
  return 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window
}

export async function enableWebPush(publicKey) {
  if (!(await pushSupported())) throw new Error('المتصفح لا يدعم الإشعارات')
  const perm = await Notification.requestPermission()
  if (perm !== 'granted') throw new Error('تم رفض إذن الإشعارات')
  const reg = await navigator.serviceWorker.ready
  let sub = await reg.pushManager.getSubscription()
  if (!sub) {
    if (!publicKey) throw new Error('VAPID_PUBLIC_KEY غير مهيأ على الخادم')
    sub = await reg.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: urlB64ToUint8Array(publicKey)
    })
  }
  await api.pushSubscribe(sub.toJSON())
  return sub
}

export async function getVapidKey() {
  const res = await fetch('/api/vapid-public-key')
  if (!res.ok) return null
  const data = await res.json()
  return data.key || null
}