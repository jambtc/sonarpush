// The player on a track page: lock-screen previous and next move along the
// track list, on the same audio element so playback goes on with the screen off.
import { offlineSource } from './offline.js'
import { RESTART_AFTER } from './track-rows.js'

function readQueue(audio) {
  try {
    const queue = JSON.parse(audio.dataset.listenQueue || '[]')
    return Array.isArray(queue) ? queue.filter((track) => track?.audio_url) : []
  } catch { return [] }
}

export function initTrackListen(audio, win = window) {
  if (!audio) return null
  const session = win.navigator?.mediaSession
  const queue = readQueue(audio)
  let index = queue.findIndex((track) => String(track.id) === audio.dataset.trackId)

  function describe() {
    const track = queue[index]
    if (!track || !session || !win.MediaMetadata) return
    try {
      session.metadata = new win.MediaMetadata({
        title: track.title || '',
        artist: track.artist || '',
        album: 'sonarpush',
        artwork: track.artwork_url ? [{ src: track.artwork_url, sizes: '640x640', type: 'image/jpeg' }] : [],
      })
    } catch { /* Metadata support varies by browser. */ }
  }

  function load(at) {
    index = at
    const track = queue[index]
    audio.src = offlineSource(track.id, win) || track.audio_url
    describe()
    audio.play()?.catch(() => { /* The page controls stay available. */ })
  }

  // Near the start, previous goes to the track before; later, back to the start.
  function back() {
    if (index > 0 && audio.currentTime < RESTART_AFTER) { load(index - 1); return }
    audio.currentTime = 0
    if (audio.paused) audio.play()?.catch(() => {})
  }

  function forward() {
    if (index >= 0 && index < queue.length - 1) load(index + 1)
  }

  const handlers = {
    play: () => { audio.play()?.catch(() => {}) },
    pause: () => audio.pause(),
    previoustrack: back,
    nexttrack: forward,
  }

  // Other players on the page (the audio workbench) may hold the lock screen:
  // whichever starts last takes it.
  function claim() {
    if (!session?.setActionHandler) return
    for (const [action, handler] of Object.entries(handlers)) {
      try { session.setActionHandler(action, handler) } catch { /* Unsupported action. */ }
    }
    describe()
  }

  audio.addEventListener('play', () => {
    claim()
    try { if (session) session.playbackState = 'playing' } catch { /* Optional. */ }
  })
  audio.addEventListener('pause', () => {
    try { if (session) session.playbackState = 'paused' } catch { /* Optional. */ }
  })
  return { back, forward, current: () => queue[index] || null }
}
