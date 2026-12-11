let ctx = null
let stopFn = null
let intervalId = null

function ac() {
  if (!ctx) ctx = new (window.AudioContext || window.webkitAudioContext)()
  if (ctx.state === 'suspended') ctx.resume()
  return ctx
}

function beep(context, freq, start, dur, gain = 0.4, type = 'square') {
  const osc = context.createOscillator()
  const g = context.createGain()
  osc.type = type
  osc.frequency.setValueAtTime(freq, start)
  g.gain.setValueAtTime(0.0001, start)
  g.gain.exponentialRampToValueAtTime(gain, start + 0.02)
  g.gain.exponentialRampToValueAtTime(0.0001, start + dur)
  osc.connect(g).connect(context.destination)
  osc.start(start)
  osc.stop(start + dur + 0.02)
}

const TONES = {
  siren(context) {
    const t = context.currentTime
    for (let i = 0; i < 8; i++) {
      const f = i % 2 === 0 ? 880 : 660
      beep(context, f, t + i * 0.28, 0.24, 0.5)
    }
    for (let i = 0; i < 3; i++) {
      beep(context, 1320, t + 2.4 + i * 0.16, 0.1, 0.45)
    }
  },
  alarm(context) {
    const t = context.currentTime
    for (let i = 0; i < 6; i++) {
      beep(context, 1000, t + i * 0.35, 0.18, 0.5, 'square')
    }
  },
  bell(context) {
    const t = context.currentTime
    beep(context, 1320, t, 0.15, 0.6, 'sine')
    beep(context, 990, t + 0.18, 0.2, 0.5, 'sine')
    beep(context, 1320, t + 0.4, 0.15, 0.6, 'sine')
  },
  pulse(context) {
    const t = context.currentTime
    for (let i = 0; i < 5; i++) {
      beep(context, 700, t + i * 0.22, 0.12, 0.55, 'triangle')
    }
  }
}

export function startSiren(toneType = 'siren') {
  stopSiren()
  const context = ac()
  const play = () => {
    const fn = TONES[toneType] || TONES.siren
    fn(context)
  }
  play()
  intervalId = setInterval(play, 3000)
  stopFn = () => {
    if (intervalId) clearInterval(intervalId)
    intervalId = null
    try { context.close() } catch (_) {}
    ctx = null
    stopFn = null
  }
  if (navigator.vibrate) navigator.vibrate([500, 150, 500, 150, 800])
  return stopFn
}

export function stopSiren() {
  if (stopFn) stopFn()
  if (navigator.vibrate) navigator.vibrate(0)
}

export function isPlaying() {
  return stopFn != null
}