// Tracks saved on this phone, playable without network (SIP-0095).
//
// Everything comes from the phone's own Cache Storage: the server is never
// asked, so the page works offline once the service worker keeps it.
import { OFFLINE_CACHE, audioKey, recordKey } from './offline.js'
import { initTrackRows } from './track-rows.js'

const SVG = 'http://www.w3.org/2000/svg'

function icon(doc, name) {
  const svg = doc.createElementNS(SVG, 'svg')
  svg.setAttribute('aria-hidden', 'true')
  const use = doc.createElementNS(SVG, 'use')
  use.setAttribute('href', `/static/icons.svg#${name}`)
  svg.append(use)
  return svg
}

function megabytes(size) {
  return `${(Number(size || 0) / 1048576).toFixed(1).replace('.', ',')} MB`
}

export async function readSaved(cache) {
  const records = []
  for (const request of await cache.keys()) {
    const path = new URL(request.url ?? request, 'https://phone.local').pathname
    if (!path.startsWith('/__offline__/tracks/')) continue
    const hit = await cache.match(path)
    const record = hit ? await hit.json().catch(() => null) : null
    if (record?.track_id && record.audio) records.push(record)
  }
  return records.sort((a, b) => String(a.title).localeCompare(String(b.title), 'it'))
}

export async function initSavedTracks(root, win = window) {
  if (!root) return null
  const doc = root.ownerDocument
  const list = root.querySelector('[data-track-rows]')
  const empty = root.querySelector('[data-saved-empty]')
  const summary = root.querySelector('[data-saved-summary]')
  const labels = root.dataset
  const fill = (text, values) => Object.entries(values)
    .reduce((out, [key, value]) => out.replace(`{${key}}`, value), text || '')

  // Without network every page leads here: say why (SIP-0096).
  const offlineNote = root.querySelector('[data-saved-offline]')
  const showOffline = () => { if (offlineNote) offlineNote.hidden = win.navigator?.onLine !== false }
  showOffline()
  win.addEventListener?.('online', showOffline)
  win.addEventListener?.('offline', showOffline)

  if (!win.caches) {
    root.querySelector('[data-saved-unsupported]')?.removeAttribute('hidden')
    return null
  }
  const cache = await win.caches.open(OFFLINE_CACHE)
  const records = await readSaved(cache)

  function count() {
    const total = list.querySelectorAll('[data-track-row]').length
    if (empty) empty.hidden = total > 0
    if (summary && total) {
      summary.textContent = total === 1 ? labels.labelOne : fill(labels.labelMany, { count: total })
    }
  }

  for (const record of records) {
    const title = String(record.title || '')
    const artist = String(record.artist || '')
    const row = doc.createElement('li')
    row.className = 'track-row'
    row.dataset.trackRow = String(record.track_id)

    const play = doc.createElement('button')
    play.type = 'button'
    play.className = 'row-play'
    play.dataset.rowPlay = ''
    play.dataset.playUrl = audioKey(record.track_id)
    play.dataset.playTitle = title
    play.dataset.playArtist = artist
    play.dataset.playArtwork = record.artwork || ''
    play.dataset.labelPlay = fill(labels.labelListen, { title })
    play.dataset.labelPause = fill(labels.labelPause, { title })
    play.setAttribute('aria-label', play.dataset.labelPlay)
    play.append(icon(doc, 'play'))

    const cover = doc.createElement('span')
    cover.className = 'row-cover'
    cover.setAttribute('aria-hidden', 'true')
    if (record.artwork) {
      const img = doc.createElement('img')
      img.src = record.artwork
      img.alt = ''
      img.width = 96
      img.height = 96
      cover.append(img)
    } else {
      const blank = doc.createElement('span')
      blank.className = 'cover-empty'
      blank.append(icon(doc, 'music'))
      cover.append(blank)
    }

    const heading = doc.createElement('div')
    heading.className = 'track-heading'
    const h2 = doc.createElement('h2')
    const link = doc.createElement('a')
    link.href = `/brani/${Number(record.track_id)}`
    link.dataset.rowLink = ''
    link.textContent = title
    h2.append(link)
    const by = doc.createElement('p')
    by.textContent = artist || labels.labelNoArtist || ''
    heading.append(h2, by)

    const size = doc.createElement('span')
    size.className = 'row-duration'
    size.textContent = megabytes(record.size)

    const remove = doc.createElement('button')
    remove.type = 'button'
    remove.className = 'offline-save'
    remove.dataset.savedRemove = ''
    remove.dataset.offlineState = 'saved'
    remove.setAttribute('aria-label', fill(labels.labelRemove, { title }))
    remove.title = remove.getAttribute('aria-label')
    remove.append(icon(doc, 'check'))
    remove.addEventListener('click', async () => {
      remove.disabled = true
      await cache.delete(record.audio)
      if (record.artwork) await cache.delete(record.artwork)
      await cache.delete(recordKey(record.track_id))
      row.remove()
      count()
    })

    row.append(play, cover, heading, size, remove)
    list.append(row)
  }
  count()
  return { records, player: initTrackRows(root, win) }
}
