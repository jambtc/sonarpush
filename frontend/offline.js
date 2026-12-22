// Save a track on the phone to judge the master before release (SIP-0094).
//
// A lossless copy (FLAC, or the master itself) and the cover go into their
// own Cache Storage bucket, with a small record per track. The service
// worker keeps this bucket across releases and serves a saved track from
// /__offline__/audio/{id}, so it plays from the phone, not from the server.

export const OFFLINE_CACHE = 'sonarpush-offline-v1'
export const recordKey = (trackId) => `/__offline__/tracks/${trackId}.json`
export const audioKey = (trackId) => `/__offline__/audio/${trackId}`

// Tracks saved on this phone with their current master, known synchronously
// so the player can pick the local copy inside the tap that starts it.
export const savedTracks = new Set()

export function offlineSource(trackId, win = window) {
  if (!trackId || !savedTracks.has(String(trackId))) return null
  // Only a page controlled by the service worker can reach the local copy.
  return win.navigator?.serviceWorker?.controller ? audioKey(trackId) : null
}

function labels(doc) {
  const source = doc.querySelector('[data-offline-labels]')?.dataset || {}
  return (kind, title) => (source[kind] || '').replace('{title}', title)
}

async function readAll(response, onProgress) {
  const total = Number(response.headers.get('content-length')) || 0
  if (!response.body?.getReader) return response.blob()
  const reader = response.body.getReader()
  const chunks = []
  let loaded = 0
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    chunks.push(value)
    loaded += value.byteLength
    if (total) onProgress(Math.min(99, Math.floor((loaded / total) * 100)))
  }
  return new Blob(chunks, { type: response.headers.get('content-type') || 'audio/flac' })
}

// The track page player takes the copy saved on the phone when there is one
// for the current master (SIP-0096), before anyone presses play.
export async function initSavedSource(doc = document, win = window) {
  const players = [...doc.querySelectorAll('audio[data-saved-source]')]
  if (!players.length || !win.caches || !win.navigator?.serviceWorker?.controller) return 0
  const cache = await win.caches.open(OFFLINE_CACHE)
  let switched = 0
  for (const audio of players) {
    const { trackId, offlineUrl } = audio.dataset
    const hit = trackId && offlineUrl ? await cache.match(recordKey(trackId)) : null
    const saved = hit ? await hit.json().catch(() => null) : null
    if (!saved || saved.audio !== offlineUrl || !audio.paused || audio.currentTime > 0) continue
    const network = audio.getAttribute('src')
    audio.src = audioKey(trackId)
    // If the local copy cannot be read, go back to the server copy.
    audio.addEventListener('error', () => { if (network) audio.src = network }, { once: true })
    switched += 1
  }
  return switched
}

// Signing out takes the saved tracks off the phone first (SIP-0095): they
// are unreleased masters. Signing out still happens if that fails.
export function initLogoutCleanup(doc = document, win = window) {
  const forms = [...doc.querySelectorAll('form[action="/logout"]')]
  for (const form of forms) {
    form.addEventListener('submit', async (event) => {
      if (form.dataset.offlineCleared) return
      event.preventDefault()
      try { await win.caches?.delete(OFFLINE_CACHE) } catch { /* Sign out anyway. */ }
      savedTracks.clear()
      form.dataset.offlineCleared = 'true'
      form.submit()
    })
  }
  return forms.length
}

export function initOffline(doc = document, win = window, fetcher = win.fetch?.bind(win)) {
  const buttons = [...doc.querySelectorAll('[data-offline-save]')]
  if (!buttons.length) return null
  const storage = win.caches
  if (!storage || !fetcher) {
    // Nothing to offer where the browser cannot keep files.
    buttons.forEach((button) => { button.hidden = true })
    return null
  }
  const label = labels(doc)
  const controller = new AbortController()
  let askedToPersist = false

  function paint(button, state, progress = 0) {
    button.style.setProperty('--progress', `${progress}%`)
    // Progress only moves the ring: redrawing icon and label at every chunk
    // made the arrow flicker while saving.
    if (button.dataset.offlineState === state && button.hasAttribute('data-offline-painted')) return
    button.setAttribute('data-offline-painted', '')
    const title = button.dataset.offlineTitle || ''
    button.dataset.offlineState = state
    if (state === 'saved') savedTracks.add(String(button.dataset.trackId))
    else savedTracks.delete(String(button.dataset.trackId))
    button.setAttribute('aria-pressed', String(state === 'saved'))
    button.toggleAttribute('aria-busy', state === 'saving')
    const text = label(state, title)
    if (text) {
      button.setAttribute('aria-label', text)
      button.title = text
    }
    const use = button.querySelector('use')
    if (use) use.setAttribute('href', `/static/icons.svg#${state === 'saved' ? 'check' : 'download'}`)
  }

  async function record(cache, trackId) {
    const hit = await cache.match(recordKey(trackId))
    return hit ? hit.json().catch(() => null) : null
  }

  async function forget(cache, saved) {
    if (!saved) return
    await cache.delete(saved.audio)
    if (saved.artwork) await cache.delete(saved.artwork)
    await cache.delete(recordKey(saved.track_id))
  }

  async function save(button) {
    const { trackId, offlineUrl: audio, offlineArtwork: artwork = '' } = button.dataset
    paint(button, 'saving', 0)
    const cache = await storage.open(OFFLINE_CACHE)
    try {
      const response = await fetcher(audio, { credentials: 'same-origin' })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      const blob = await readAll(response, (progress) => paint(button, 'saving', progress))
      if (!blob.size) throw new Error('empty')
      // A copy of an older master gives way to the new one.
      const previous = await record(cache, trackId)
      if (previous && previous.audio !== audio) await forget(cache, previous)
      await cache.put(audio, new Response(blob, {
        headers: { 'Content-Type': blob.type || 'audio/flac', 'Content-Length': String(blob.size) },
      }))
      let keptArtwork = ''
      if (artwork) {
        try {
          const cover = await fetcher(artwork, { credentials: 'same-origin' })
          if (cover.ok) { await cache.put(artwork, cover); keptArtwork = artwork }
        } catch { /* The track plays without its cover. */ }
      }
      await cache.put(recordKey(trackId), new Response(JSON.stringify({
        track_id: Number(trackId),
        title: button.dataset.offlineTitle || '',
        artist: button.dataset.offlineArtist || '',
        audio,
        artwork: keptArtwork,
        size: blob.size,
        saved_at: new Date().toISOString(),
      }), { headers: { 'Content-Type': 'application/json' } }))
      if (!askedToPersist) {
        askedToPersist = true
        try { await win.navigator?.storage?.persist?.() } catch { /* Best effort. */ }
      }
      paint(button, 'saved')
    } catch {
      // Never leave half a file behind.
      await cache.delete(audio)
      paint(button, 'error')
    }
  }

  async function remove(button) {
    const cache = await storage.open(OFFLINE_CACHE)
    await forget(cache, await record(cache, button.dataset.trackId))
    paint(button, 'idle')
  }

  async function refresh() {
    const cache = await storage.open(OFFLINE_CACHE)
    for (const button of buttons) {
      const saved = await record(cache, button.dataset.trackId)
      paint(button, saved && saved.audio === button.dataset.offlineUrl ? 'saved' : 'idle')
    }
  }

  for (const button of buttons) {
    button.addEventListener('click', (event) => {
      event.preventDefault()
      const state = button.dataset.offlineState
      if (state === 'saving') return
      if (state === 'saved') remove(button)
      else save(button)
    }, { signal: controller.signal })
  }
  const ready = refresh().catch(() => {})
  return { ready, destroy: () => controller.abort() }
}
