import { afterEach, describe, expect, it, vi } from 'vitest'
import { initLogoutCleanup, initOffline, initSavedSource, OFFLINE_CACHE, offlineSource, recordKey, savedTracks } from './offline.js'

function page(url = '/api/catalog/media/7/listen', artwork = '/api/tracks/3/artwork?thumbnail=1&v=1') {
  document.body.innerHTML = `
    <span hidden data-offline-labels data-idle="Save {title}" data-saving="Saving {title}" data-saved="Saved {title}" data-error="Failed {title}"></span>
    <button type="button" data-offline-save data-offline-state="idle" data-track-id="3" data-offline-url="${url}"
      data-offline-artwork="${artwork}" data-offline-title="Libertà" data-offline-artist="Duo"><svg><use href="/static/icons.svg#download"></use></svg></button>`
  return document.querySelector('[data-offline-save]')
}

function fakeCaches() {
  const buckets = new Map()
  return {
    buckets,
    async open(name) {
      if (!buckets.has(name)) buckets.set(name, new Map())
      const store = buckets.get(name)
      return {
        store,
        async match(key) { const hit = store.get(key); return hit ? hit.clone() : undefined },
        async put(key, response) { store.set(key, response) },
        async delete(key) { return store.delete(key) },
      }
    },
  }
}

function audioResponse(bytes = 1000, ok = true) {
  return new Response(ok ? new Uint8Array(bytes) : 'no', {
    status: ok ? 200 : 500,
    headers: { 'Content-Type': 'audio/mpeg', 'Content-Length': String(bytes) },
  })
}

const flush = async () => { for (let i = 0; i < 20; i += 1) await new Promise((resolve) => setTimeout(resolve, 0)) }

let api
afterEach(() => { api?.destroy(); api = null; savedTracks.clear(); vi.restoreAllMocks() })

describe('save for offline listening', () => {
  it('saves the listening copy and the cover, then shows the check', async () => {
    const button = page()
    const caches = fakeCaches()
    const persist = vi.fn(async () => true)
    const fetcher = vi.fn(async (url) => (url.includes('artwork')
      ? new Response('img', { headers: { 'Content-Type': 'image/jpeg' } })
      : audioResponse(2048)))
    api = initOffline(document, { caches, navigator: { storage: { persist } } }, fetcher)
    await api.ready
    expect(button.getAttribute('aria-label')).toBe('Save Libertà')
    button.click()
    expect(button.dataset.offlineState).toBe('saving')
    expect(button.hasAttribute('aria-busy')).toBe(true)
    await flush()
    const store = caches.buckets.get(OFFLINE_CACHE)
    expect(store.has('/api/catalog/media/7/listen')).toBe(true)
    expect(store.has('/api/tracks/3/artwork?thumbnail=1&v=1')).toBe(true)
    const record = await store.get(recordKey(3)).clone().json()
    expect(record).toMatchObject({ track_id: 3, title: 'Libertà', artist: 'Duo', audio: '/api/catalog/media/7/listen', size: 2048 })
    expect(fetcher).toHaveBeenCalledWith('/api/catalog/media/7/listen', { credentials: 'same-origin' })
    expect(button.dataset.offlineState).toBe('saved')
    expect(button.getAttribute('aria-pressed')).toBe('true')
    expect(button.getAttribute('aria-label')).toBe('Saved Libertà')
    expect(button.querySelector('use').getAttribute('href')).toContain('#check')
    expect(persist).toHaveBeenCalledOnce()
  })

  it('removes the saved track with another tap', async () => {
    const button = page()
    const caches = fakeCaches()
    api = initOffline(document, { caches }, vi.fn(async () => audioResponse()))
    await api.ready
    button.click()
    await flush()
    button.click()
    await flush()
    const store = caches.buckets.get(OFFLINE_CACHE)
    expect(store.size).toBe(0)
    expect(button.dataset.offlineState).toBe('idle')
    expect(button.querySelector('use').getAttribute('href')).toContain('#download')
  })

  it('recognises a track saved earlier', async () => {
    const caches = fakeCaches()
    const cache = await caches.open(OFFLINE_CACHE)
    await cache.put(recordKey(3), new Response(JSON.stringify({ track_id: 3, audio: '/api/catalog/media/7/listen' })))
    const button = page()
    api = initOffline(document, { caches }, vi.fn())
    await api.ready
    expect(button.dataset.offlineState).toBe('saved')
  })

  it('offers the arrow again for a new master and replaces the old copy', async () => {
    const caches = fakeCaches()
    const cache = await caches.open(OFFLINE_CACHE)
    await cache.put('/api/catalog/media/5/listen', audioResponse())
    await cache.put(recordKey(3), new Response(JSON.stringify({ track_id: 3, audio: '/api/catalog/media/5/listen', artwork: '' })))
    const button = page('/api/catalog/media/7/listen', '')
    api = initOffline(document, { caches }, vi.fn(async () => audioResponse()))
    await api.ready
    expect(button.dataset.offlineState).toBe('idle')
    button.click()
    await flush()
    expect(cache.store.has('/api/catalog/media/5/listen')).toBe(false)
    expect(cache.store.has('/api/catalog/media/7/listen')).toBe(true)
    expect(button.dataset.offlineState).toBe('saved')
  })

  it('leaves nothing behind when the download fails', async () => {
    const button = page()
    const caches = fakeCaches()
    api = initOffline(document, { caches }, vi.fn(async () => audioResponse(10, false)))
    await api.ready
    button.click()
    await flush()
    expect(caches.buckets.get(OFFLINE_CACHE).size).toBe(0)
    expect(button.dataset.offlineState).toBe('error')
    expect(button.getAttribute('aria-label')).toBe('Failed Libertà')
  })

  it('ignores taps while saving', async () => {
    const button = page()
    let release
    const fetcher = vi.fn((url) => (url.includes('artwork')
      ? Promise.resolve(new Response('img'))
      : new Promise((resolve) => { release = () => resolve(audioResponse()) })))
    api = initOffline(document, { caches: fakeCaches() }, fetcher)
    await api.ready
    button.click()
    await flush()
    button.click()
    expect(fetcher).toHaveBeenCalledTimes(1)
    release()
    await vi.waitFor(() => expect(button.dataset.offlineState).toBe('saved'))
  })

  it('lets the player find a saved track, only through the service worker', async () => {
    const button = page()
    api = initOffline(document, { caches: fakeCaches() }, vi.fn(async (url) => (url.includes('artwork') ? new Response('i') : audioResponse())))
    await api.ready
    const controlled = { navigator: { serviceWorker: { controller: {} } } }
    expect(offlineSource(3, controlled)).toBeNull()
    button.click()
    await vi.waitFor(() => expect(button.dataset.offlineState).toBe('saved'))
    expect(offlineSource(3, controlled)).toBe('/__offline__/audio/3')
    expect(offlineSource(3, { navigator: {} })).toBeNull()
    button.click()
    await vi.waitFor(() => expect(button.dataset.offlineState).toBe('idle'))
    expect(offlineSource(3, controlled)).toBeNull()
  })

  it('does not redraw icon and label at every progress step', async () => {
    const button = page()
    const use = button.querySelector('use')
    let release
    const fetcher = vi.fn((url) => (url.includes('artwork')
      ? Promise.resolve(new Response('img'))
      : new Promise((resolve) => { release = resolve })))
    api = initOffline(document, { caches: fakeCaches() }, fetcher)
    await api.ready
    button.click()
    await vi.waitFor(() => expect(release).toBeTypeOf('function'))
    const draws = vi.spyOn(use, 'setAttribute')
    const chunks = [new Uint8Array(100), new Uint8Array(100), new Uint8Array(100), new Uint8Array(100)]
    release(new Response(new ReadableStream({ pull(controller) { const next = chunks.shift(); if (next) controller.enqueue(next); else controller.close() } }), {
      headers: { 'Content-Type': 'audio/flac', 'Content-Length': '400' },
    }))
    await vi.waitFor(() => expect(button.dataset.offlineState).toBe('saved'))
    // One redraw only: from the arrow to the check, none while saving.
    expect(draws).toHaveBeenCalledTimes(1)
    expect(draws).toHaveBeenCalledWith('href', '/static/icons.svg#check')
  })

  it('lets the track page player use the copy saved for its master', async () => {
    document.body.innerHTML = `<audio data-saved-source data-track-id="3" data-offline-url="/api/catalog/media/7/lossless" src="/api/catalog/media/7/listen"></audio>
      <audio data-saved-source data-track-id="4" data-offline-url="/api/catalog/media/9/lossless" src="/api/catalog/media/9/listen"></audio>`
    const caches = fakeCaches()
    const cache = await caches.open(OFFLINE_CACHE)
    await cache.put(recordKey(3), new Response(JSON.stringify({ track_id: 3, audio: '/api/catalog/media/7/lossless' })))
    // An older master saved for track 4 does not replace the current one.
    await cache.put(recordKey(4), new Response(JSON.stringify({ track_id: 4, audio: '/api/catalog/media/8/lossless' })))
    const win = { caches, navigator: { serviceWorker: { controller: {} } } }
    expect(await initSavedSource(document, win)).toBe(1)
    const [first, second] = document.querySelectorAll('audio')
    expect(first.getAttribute('src')).toBe('/__offline__/audio/3')
    expect(second.getAttribute('src')).toBe('/api/catalog/media/9/listen')
    first.dispatchEvent(new Event('error'))
    expect(first.getAttribute('src')).toBe('/api/catalog/media/7/listen')
    expect(await initSavedSource(document, { caches, navigator: {} })).toBe(0)
  })

  it('signs out only after taking the saved tracks off the phone', async () => {
    document.body.innerHTML = '<form action="/logout" method="post"><button>Esci</button></form>'
    const form = document.querySelector('form')
    const submit = vi.spyOn(form, 'submit').mockImplementation(() => {})
    const order = []
    const caches = { delete: vi.fn(async (name) => { order.push(`delete ${name}`); return true }) }
    submit.mockImplementation(() => order.push('submit'))
    savedTracks.add('3')
    expect(initLogoutCleanup(document, { caches })).toBe(1)
    const event = new Event('submit', { cancelable: true })
    form.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(true)
    await vi.waitFor(() => expect(submit).toHaveBeenCalledOnce())
    expect(order).toEqual([`delete ${OFFLINE_CACHE}`, 'submit'])
    expect(savedTracks.size).toBe(0)
  })

  it('signs out even when the saved tracks cannot be removed', async () => {
    document.body.innerHTML = '<form action="/logout" method="post"></form>'
    const form = document.querySelector('form')
    const submit = vi.spyOn(form, 'submit').mockImplementation(() => {})
    initLogoutCleanup(document, { caches: { delete: vi.fn(async () => { throw new Error('busy') }) } })
    form.dispatchEvent(new Event('submit', { cancelable: true }))
    await vi.waitFor(() => expect(submit).toHaveBeenCalledOnce())
  })

  it('hides the arrow where the browser cannot keep files', () => {
    const button = page()
    expect(initOffline(document, {}, vi.fn())).toBeNull()
    expect(button.hidden).toBe(true)
  })
})
