// Bottom bar on phones: playlists and menu in sheets (SIP-0088).
//
// Everything is built with DOM nodes and textContent: playlist titles are
// typed by the author and never reach innerHTML.

const SVG = 'http://www.w3.org/2000/svg'

function icon(doc, name) {
  const svg = doc.createElementNS(SVG, 'svg')
  svg.setAttribute('aria-hidden', 'true')
  const use = doc.createElementNS(SVG, 'use')
  use.setAttribute('href', `/static/icons.svg#${name}`)
  svg.append(use)
  return svg
}

function format(template, title) {
  return (template || '{title}').replace('{title}', title)
}

export function initMobileNav(doc = document, win = window, fetcher = win.fetch?.bind(win)) {
  const nav = doc.querySelector('[data-mobile-nav]')
  if (!nav) return null
  const controller = new AbortController()
  const options = { signal: controller.signal }
  const sheets = [...doc.querySelectorAll('dialog[data-sheet]')]
  const playlistSheet = doc.querySelector('dialog[data-sheet="playlists"]')
  const list = playlistSheet?.querySelector('[data-sheet-playlists]')
  const status = playlistSheet?.querySelector('[data-sheet-status]')
  let collections = []

  function setStatus(text) {
    if (!status) return
    status.textContent = text || ''
    status.hidden = !text
  }

  function row(collection) {
    const labels = playlistSheet.dataset
    const href = `/raccolte#collection-${collection.id}`
    const tracks = collection.tracks || []
    const item = doc.createElement('li')
    item.className = 'sheet-playlist'
    if (tracks.some((track) => track.audio_url)) {
      const play = doc.createElement('a')
      play.className = 'sheet-play'
      play.href = href
      play.dataset.sheetPlay = String(collection.id)
      play.setAttribute('aria-label', format(labels.labelPlay, collection.title))
      play.append(icon(doc, 'play'))
      item.append(play)
    } else {
      const spacer = doc.createElement('span')
      spacer.className = 'sheet-play is-empty'
      spacer.setAttribute('aria-hidden', 'true')
      item.append(spacer)
    }
    const name = doc.createElement('a')
    name.className = 'sheet-name'
    name.href = href
    const title = doc.createElement('span')
    title.className = 'name'
    title.textContent = collection.title
    const count = doc.createElement('span')
    count.className = 'count'
    count.textContent = String(tracks.length)
    name.append(title, count)
    item.append(name)
    return item
  }

  async function loadPlaylists() {
    if (!list || !fetcher) return
    setStatus(playlistSheet.dataset.labelLoading)
    try {
      const response = await fetcher('/api/catalog/collections', {
        credentials: 'same-origin',
        headers: { Accept: 'application/json' },
      })
      if (!response.ok) throw new Error(String(response.status))
      collections = await response.json()
    } catch {
      setStatus(playlistSheet.dataset.labelError)
      return
    }
    list.replaceChildren(...collections.map(row))
    setStatus(collections.length ? '' : playlistSheet.dataset.labelEmpty)
  }

  function open(name) {
    const sheet = sheets.find((item) => item.dataset.sheet === name)
    if (!sheet || sheet.open) return
    if (name === 'playlists') loadPlaylists()
    if (name === 'menu') syncInstall(sheet)
    sheet.showModal?.()
    nav.querySelector(`[data-sheet-open="${name}"]`)?.setAttribute('aria-expanded', 'true')
  }

  function syncInstall(sheet) {
    const source = doc.querySelector('#pwa-install')
    const proxy = sheet.querySelector('[data-sheet-install]')
    if (proxy) proxy.hidden = !source || source.hidden
  }

  nav.addEventListener('click', (event) => {
    const opener = event.target.closest('[data-sheet-open]')
    if (opener) open(opener.dataset.sheetOpen)
  }, options)

  for (const sheet of sheets) {
    sheet.addEventListener('close', () => {
      nav.querySelector(`[data-sheet-open="${sheet.dataset.sheet}"]`)?.setAttribute('aria-expanded', 'false')
    }, options)
    sheet.addEventListener('click', (event) => {
      // A tap on the backdrop lands on the dialog itself, outside its card.
      if (event.target === sheet || event.target.closest('[data-sheet-close]')) {
        sheet.close()
        return
      }
      const install = event.target.closest('[data-sheet-install]')
      if (install) {
        sheet.close()
        doc.querySelector('#pwa-install')?.click()
        return
      }
      const play = event.target.closest('[data-sheet-play]')
      if (!play) return
      const collection = collections.find((item) => String(item.id) === play.dataset.sheetPlay)
      if (!collection) return
      // A page with a player takes the queue; elsewhere the link opens the playlist.
      const request = new win.CustomEvent('sonarpush:play-queue', {
        cancelable: true,
        detail: { id: collection.id, tracks: collection.tracks || [] },
      })
      if (!win.dispatchEvent(request)) {
        event.preventDefault()
        sheet.close()
      }
    }, options)
  }

  return { open, destroy: () => controller.abort() }
}
