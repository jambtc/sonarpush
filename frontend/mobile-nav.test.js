import { afterEach, describe, expect, it, vi } from 'vitest'
import { initMobileNav } from './mobile-nav.js'

function page() {
  document.body.innerHTML = `
    <button id="pwa-install" hidden></button>
    <nav data-mobile-nav>
      <a href="/">Brani</a>
      <button type="button" data-sheet-open="playlists" aria-expanded="false">Playlist</button>
      <button type="button" data-sheet-open="menu" aria-expanded="false">Menu</button>
    </nav>
    <dialog data-sheet="playlists" data-label-play="Ascolta: {title}" data-label-empty="Nessuna" data-label-error="Errore" data-label-loading="Carico">
      <div><button type="button" data-sheet-close>x</button><p data-sheet-status hidden></p><ul data-sheet-playlists></ul></div>
    </dialog>
    <dialog data-sheet="menu"><div><button type="button" data-sheet-install hidden>Installa</button></div></dialog>`
  for (const dialog of document.querySelectorAll('dialog')) {
    dialog.showModal = function showModal() { this.open = true }
    dialog.close = function close() { this.open = false; this.dispatchEvent(new Event('close')) }
  }
}

const COLLECTIONS = [
  { id: 4, title: '<b onclick="x()">Notte</b>', tracks: [{ title: 'Uno', audio_url: '/api/catalog/media/1/listen' }] },
  { id: 5, title: 'Vuota', tracks: [] },
]

function fetcher(body = COLLECTIONS, ok = true) {
  return vi.fn(async () => ({ ok, status: ok ? 200 : 500, json: async () => body }))
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0))

let api
afterEach(() => { api?.destroy(); api = null; vi.restoreAllMocks() })

describe('bottom bar sheets', () => {
  it('opens the playlist sheet and lists playlists with count and safe titles', async () => {
    page()
    const fetch = fetcher()
    api = initMobileNav(document, window, fetch)
    document.querySelector('[data-sheet-open="playlists"]').click()
    await flush()
    const sheet = document.querySelector('[data-sheet="playlists"]')
    expect(sheet.open).toBe(true)
    expect(fetch).toHaveBeenCalledWith('/api/catalog/collections', expect.objectContaining({ credentials: 'same-origin' }))
    expect(document.querySelector('[data-sheet-open="playlists"]').getAttribute('aria-expanded')).toBe('true')
    const rows = sheet.querySelectorAll('.sheet-playlist')
    expect(rows).toHaveLength(2)
    expect(rows[0].querySelector('.name').textContent).toBe('<b onclick="x()">Notte</b>')
    expect(sheet.querySelector('b, [onclick]')).toBeNull()
    expect(rows[0].querySelector('.count').textContent).toBe('1')
    expect(rows[0].querySelector('[data-sheet-play]').getAttribute('aria-label')).toBe('Ascolta: <b onclick="x()">Notte</b>')
    expect(rows[1].querySelector('[data-sheet-play]')).toBeNull()
    expect(rows[1].querySelector('.sheet-name').getAttribute('href')).toBe('/raccolte#collection-5')
  })

  it('hands the queue to the page player and closes', async () => {
    page()
    api = initMobileNav(document, window, fetcher())
    const received = []
    const listener = (event) => { received.push(event.detail); event.preventDefault() }
    window.addEventListener('sonarpush:play-queue', listener)
    document.querySelector('[data-sheet-open="playlists"]').click()
    await flush()
    const play = document.querySelector('[data-sheet-play="4"]')
    const click = new MouseEvent('click', { bubbles: true, cancelable: true })
    play.dispatchEvent(click)
    window.removeEventListener('sonarpush:play-queue', listener)
    expect(received[0].tracks[0].audio_url).toBe('/api/catalog/media/1/listen')
    expect(click.defaultPrevented).toBe(true)
    expect(document.querySelector('[data-sheet="playlists"]').open).toBe(false)
  })

  it('follows the link when the page has no player', async () => {
    page()
    api = initMobileNav(document, window, fetcher())
    document.querySelector('[data-sheet-open="playlists"]').click()
    await flush()
    const click = new MouseEvent('click', { bubbles: true, cancelable: true })
    document.querySelector('[data-sheet-play="4"]').dispatchEvent(click)
    expect(click.defaultPrevented).toBe(false)
  })

  it('says when there are no playlists or they cannot be loaded', async () => {
    page()
    api = initMobileNav(document, window, fetcher([]))
    document.querySelector('[data-sheet-open="playlists"]').click()
    await flush()
    expect(document.querySelector('[data-sheet-status]').textContent).toBe('Nessuna')
    document.querySelector('[data-sheet="playlists"]').close()
    api.destroy()
    page()
    api = initMobileNav(document, window, fetcher(null, false))
    document.querySelector('[data-sheet-open="playlists"]').click()
    await flush()
    expect(document.querySelector('[data-sheet-status]').textContent).toBe('Errore')
  })

  it('closes on a backdrop tap and on the close button', () => {
    page()
    api = initMobileNav(document, window, fetcher())
    const sheet = document.querySelector('[data-sheet="playlists"]')
    document.querySelector('[data-sheet-open="playlists"]').click()
    sheet.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    expect(sheet.open).toBe(false)
    expect(document.querySelector('[data-sheet-open="playlists"]').getAttribute('aria-expanded')).toBe('false')
    document.querySelector('[data-sheet-open="playlists"]').click()
    sheet.querySelector('[data-sheet-close]').click()
    expect(sheet.open).toBe(false)
  })

  it('shows install in the menu only when the browser offers it', () => {
    page()
    api = initMobileNav(document, window, fetcher())
    const menu = document.querySelector('[data-sheet="menu"]')
    document.querySelector('[data-sheet-open="menu"]').click()
    expect(menu.querySelector('[data-sheet-install]').hidden).toBe(true)
    menu.close()
    const source = document.querySelector('#pwa-install')
    source.hidden = false
    const clicked = vi.fn()
    source.addEventListener('click', clicked)
    document.querySelector('[data-sheet-open="menu"]').click()
    const install = menu.querySelector('[data-sheet-install]')
    expect(install.hidden).toBe(false)
    install.click()
    expect(clicked).toHaveBeenCalled()
    expect(menu.open).toBe(false)
  })
})
