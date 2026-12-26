import { afterEach, describe, expect, it, vi } from 'vitest'
import { initSavedTracks } from './saved-tracks.js'
import { OFFLINE_CACHE, recordKey } from './offline.js'

function page() {
  document.body.innerHTML = `
    <main id="saved-tracks" data-label-listen="Listen {title}" data-label-pause="Pause {title}" data-label-remove="Remove {title}"
      data-label-no-artist="No artist" data-label-one="One saved" data-label-many="{count} saved">
      <p data-saved-summary>Intro</p>
      <p data-saved-unsupported hidden>Unsupported</p>
      <section data-saved-empty hidden>Empty</section>
      <ol data-track-rows></ol>
      <aside data-list-player hidden><button data-player-previous></button><button data-player-next></button><strong data-list-player-title></strong><span data-list-player-artist></span><audio data-list-player-audio></audio></aside>
    </main>`
  return document.querySelector('#saved-tracks')
}

function fakeCaches(records = []) {
  const store = new Map()
  for (const record of records) {
    store.set(recordKey(record.track_id), new Response(JSON.stringify(record)))
    store.set(record.audio, new Response('audio'))
    if (record.artwork) store.set(record.artwork, new Response('img'))
  }
  const cache = {
    store,
    async keys() { return [...store.keys()].map((key) => ({ url: `https://phone.local${key}` })) },
    async match(key) { const hit = store.get(key); return hit ? hit.clone() : undefined },
    async delete(key) { return store.delete(key) },
  }
  return { cache, async open(name) { expect(name).toBe(OFFLINE_CACHE); return cache } }
}

const RECORDS = [
  { track_id: 7, title: 'Zeta', artist: 'Duo', audio: '/api/catalog/media/70/lossless', artwork: '/api/tracks/7/artwork?thumbnail=1&v=1', size: 26214400 },
  { track_id: 3, title: '<b onclick="x()">Alba</b>', artist: '', audio: '/api/catalog/media/30/preview', artwork: '', size: 1048576 },
]

let result
afterEach(() => { result?.player?.destroy?.(); result = null; vi.restoreAllMocks() })

describe('tracks saved on this phone (SIP-0095)', () => {
  it('lists saved tracks by title with their phone copy, safely', async () => {
    const root = page()
    result = await initSavedTracks(root, { caches: fakeCaches(RECORDS), navigator: {} })
    const rows = [...root.querySelectorAll('[data-track-row]')]
    expect(rows.map((row) => row.dataset.trackRow)).toEqual(['3', '7'])
    expect(rows[0].querySelector('b')).toBeNull()
    expect(rows[0].querySelector('h2 a').textContent).toBe('<b onclick="x()">Alba</b>')
    expect(rows[0].querySelector('p').textContent).toBe('No artist')
    const play = rows[1].querySelector('[data-row-play]')
    expect(play.dataset.playUrl).toBe('/__offline__/audio/7')
    expect(play.dataset.playArtwork).toBe('/api/tracks/7/artwork?thumbnail=1&v=1')
    expect(play.getAttribute('aria-label')).toBe('Listen Zeta')
    expect(rows[1].querySelector('.row-duration').textContent).toBe('25,0 MB')
    expect(root.querySelector('[data-saved-summary]').textContent).toBe('2 saved')
    expect(root.querySelector('[data-saved-empty]').hidden).toBe(true)
  })

  it('plays a saved track from the phone with the list player', async () => {
    const root = page()
    result = await initSavedTracks(root, { caches: fakeCaches(RECORDS), navigator: {} })
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(() => Promise.resolve())
    root.querySelector('[data-track-row="7"] [data-row-play]').click()
    expect(root.querySelector('audio').getAttribute('src')).toBe('/__offline__/audio/7')
    expect(root.querySelector('[data-list-player-title]').textContent).toBe('Zeta')
  })

  it('removes a track from the phone and updates the summary', async () => {
    const root = page()
    const caches = fakeCaches(RECORDS)
    result = await initSavedTracks(root, { caches, navigator: {} })
    root.querySelector('[data-track-row="7"] [data-saved-remove]').click()
    await vi.waitFor(() => expect(root.querySelector('[data-track-row="7"]')).toBeNull())
    expect(caches.cache.store.has('/api/catalog/media/70/lossless')).toBe(false)
    expect(caches.cache.store.has('/api/tracks/7/artwork?thumbnail=1&v=1')).toBe(false)
    expect(caches.cache.store.has(recordKey(7))).toBe(false)
    expect(caches.cache.store.has(recordKey(3))).toBe(true)
    expect(root.querySelector('[data-saved-summary]').textContent).toBe('One saved')
  })

  it('says when nothing is saved', async () => {
    const root = page()
    result = await initSavedTracks(root, { caches: fakeCaches(), navigator: {} })
    expect(root.querySelector('[data-saved-empty]').hidden).toBe(false)
    expect(root.querySelector('[data-saved-summary]').textContent).toBe('Intro')
  })

  it('says it is offline, since every page leads here without network', async () => {
    const root = page()
    root.insertAdjacentHTML('afterbegin', '<p data-saved-offline hidden>Offline</p>')
    result = await initSavedTracks(root, { caches: fakeCaches(), navigator: { onLine: false } })
    expect(root.querySelector('[data-saved-offline]').hidden).toBe(false)
    const online = page()
    online.insertAdjacentHTML('afterbegin', '<p data-saved-offline hidden>Offline</p>')
    await initSavedTracks(online, { caches: fakeCaches(), navigator: { onLine: true } })
    expect(online.querySelector('[data-saved-offline]').hidden).toBe(true)
  })

  it('says when the browser cannot keep tracks', async () => {
    const root = page()
    expect(await initSavedTracks(root, {})).toBeNull()
    expect(root.querySelector('[data-saved-unsupported]').hidden).toBe(false)
  })
})

it('sizes the back icon outside the signed-in app bar', async () => {
  const { readFileSync } = await import('node:fs')
  const template = readFileSync('app/templates/saved.html', 'utf8')
  document.body.innerHTML = template.match(/<header[\s\S]*?<\/header>/)[0]
  const style = document.createElement('style')
  style.textContent = readFileSync('frontend/styles/app.css', 'utf8')
  document.head.append(style)
  try {
    const icon = getComputedStyle(document.querySelector('.app-back svg'))
    expect(icon.width).toBe('19px')
    expect(icon.height).toBe('19px')
  } finally {
    style.remove()
  }
})
