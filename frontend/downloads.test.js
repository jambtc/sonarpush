import { readFileSync } from 'node:fs'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'

const source = readFileSync('app/static/downloads.js', 'utf8')
const init = new Function(source)
let fetcher, status, share, close, dialog, browser, controllerSignal
const flush = () => new Promise(resolve => setTimeout(resolve, 0))
const click = link => {
  const event = new MouseEvent('click', { bubbles: true, cancelable: true })
  let intercepted
  document.addEventListener('click', event => { intercepted = event.defaultPrevented; event.preventDefault() }, { once: true })
  link.dispatchEvent(event)
  return intercepted
}
function response({ length = 3, disposition = 'attachment; filename="brano.jpg"', type = 'image/jpeg', ok = true, chunks = [new Uint8Array([1, 2, 3])] } = {}) {
  let index = 0
  return {
    ok, headers: new Headers({ 'Content-Length': String(length), 'Content-Disposition': disposition, 'Content-Type': type }),
    body: { getReader: () => ({ read: async () => index < chunks.length ? { value: chunks[index++], done: false } : { done: true } }) },
  }
}
beforeEach(() => {
  document.body.innerHTML = `<a id="download" href="/api/catalog/media/9/download">Scarica</a><a id="external" href="https://other.test/api/catalog/media/9/download">Esterno</a><dialog id="download-dialog"><p id="download-status"></p><button data-download-share disabled>Salva</button><a data-download-browser target="_blank" rel="noopener noreferrer" hidden>Browser</a><button data-download-close>Chiudi</button></dialog>`
  vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue('iPhone')
  Object.defineProperty(navigator, 'standalone', { configurable: true, value: true })
  vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: false })))
  Object.defineProperty(navigator, 'canShare', { configurable: true, value: vi.fn(() => true) })
  Object.defineProperty(navigator, 'share', { configurable: true, value: vi.fn(async () => {}) })
  const add = document.addEventListener.bind(document)
  vi.spyOn(document, 'addEventListener').mockImplementation((kind, fn, options) => {
    // Remove global delegated listeners between cases.
    const signal = new AbortController()
    listeners.push(signal)
    add(kind, fn, { ...options, signal: signal.signal })
  })
  HTMLDialogElement.prototype.showModal = vi.fn(function () { this.open = true })
  HTMLDialogElement.prototype.close = vi.fn(function () { this.open = false; this.dispatchEvent(new Event('close')) })
  fetcher = vi.fn(async (_url, options) => { controllerSignal = options.signal; return response() })
  vi.stubGlobal('fetch', fetcher)
  dialog = document.querySelector('dialog'); status = document.querySelector('#download-status')
  share = dialog.querySelector('[data-download-share]'); close = dialog.querySelector('[data-download-close]'); browser = dialog.querySelector('[data-download-browser]')
})
const listeners = []
afterEach(() => {
  listeners.splice(0).forEach(signal => signal.abort())
  delete window.sonarpushDownload; delete navigator.standalone; delete navigator.share; delete navigator.canShare
  vi.restoreAllMocks(); vi.unstubAllGlobals()
})

test('installed iPhone prepares file without navigating and shares only on second tap', async () => {
  init()
  expect(click(document.querySelector('#download'))).toBe(true)
  expect(dialog.open).toBe(true)
  await flush()
  expect(navigator.share).not.toHaveBeenCalled()
  expect(share.disabled).toBe(false)
  expect(status.textContent).toContain('brano.jpg pronto')
  share.click(); await flush()
  const file = navigator.share.mock.calls[0][0].files[0]
  expect(file.name).toBe('brano.jpg'); expect(file.type).toBe('image/jpeg'); expect(file.size).toBe(3)
  expect(fetcher.mock.calls[0][1]).toMatchObject({ credentials: 'same-origin', cache: 'no-store', redirect: 'error' })
  close.click()
  expect(dialog.open).toBe(false); expect(controllerSignal.aborted).toBe(true)
})

test('canceling native share leaves dossier and save button available', async () => {
  navigator.share.mockRejectedValue(new DOMException('Cancelled', 'AbortError'))
  init(); window.sonarpushDownload('/api/catalog/media/9/download'); await flush()
  share.click(); await flush()
  expect(status.textContent).toContain('annullata')
  expect(dialog.open).toBe(true); expect(share.disabled).toBe(false)
})

test('closing during transfer aborts and prevents late results reopening dialog', async () => {
  let resolve
  fetcher.mockImplementation((_url, options) => { controllerSignal = options.signal; return new Promise(done => { resolve = done }) })
  init(); window.sonarpushDownload('/api/catalog/media/9/download')
  close.click(); resolve(response()); await flush()
  expect(controllerSignal.aborted).toBe(true); expect(dialog.open).toBe(false); expect(share.disabled).toBe(true)
})

test('large videos use separate browser fallback without buffering body', async () => {
  const res = response({ length: 100 * 1024 * 1024, type: 'video/mp4' })
  const reader = vi.spyOn(res.body, 'getReader')
  fetcher.mockResolvedValue(res)
  init(); window.sonarpushDownload('/api/catalog/media/9/download'); await flush()
  expect(reader).not.toHaveBeenCalled(); expect(browser.hidden).toBe(false)
  expect(share.disabled).toBe(true); expect(browser.target).toBe('_blank')
  expect(click(browser)).toBe(false)
})

test('unknown-size streams stop at memory limit', async () => {
  fetcher.mockResolvedValue(response({ length: 0, chunks: [new Uint8Array(64 * 1024 * 1024 + 1)] }))
  init(); window.sonarpushDownload('/api/catalog/media/9/download'); await flush()
  expect(controllerSignal.aborted).toBe(true); expect(browser.hidden).toBe(false); expect(share.disabled).toBe(true)
})

test('unsupported file sharing and HTTP errors offer browser, never native file navigation', async () => {
  navigator.canShare.mockReturnValue(false)
  init(); window.sonarpushDownload('/api/assets/2/export'); await flush()
  expect(browser.hidden).toBe(false); expect(status.textContent).toContain('Formato non condivisibile')
  fetcher.mockResolvedValue(response({ ok: false }))
  window.sonarpushDownload('/api/catalog/media/9/download'); await flush()
  expect(status.textContent).toContain('File non disponibile')
})

test('server UTF-8 filename is preserved safely as text', async () => {
  fetcher.mockResolvedValue(response({ disposition: "attachment; filename*=UTF-8''Caff%C3%A8%20%3Cimg%3E.jpg" }))
  init(); window.sonarpushDownload('/api/catalog/media/9/download'); await flush()
  expect(status.textContent).toContain('Caffè <img>.jpg')
  expect(status.querySelector('img')).toBeNull()
})

test('external, preview and unrelated URLs are ignored', () => {
  init()
  expect(window.sonarpushDownload('https://other.test/api/catalog/media/9/download')).toBe(false)
  expect(window.sonarpushDownload('/api/catalog/media/9/preview')).toBe(false)
  expect(window.sonarpushDownload('javascript:alert(1)')).toBe(false)
  expect(fetcher).not.toHaveBeenCalled()
})

test('desktop and iPhone browser retain existing downloads', () => {
  Object.defineProperty(navigator, 'standalone', { configurable: true, value: false })
  init()
  expect(window.sonarpushDownload).toBeUndefined()
  expect(click(document.querySelector('#download'))).toBe(false)
  expect(fetcher).not.toHaveBeenCalled()
})


test('installed desktop app is not affected by the iOS workaround', () => {
  vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue('Mozilla/5.0 X11 Linux x86_64')
  init()
  expect(window.sonarpushDownload).toBeUndefined()
  expect(fetcher).not.toHaveBeenCalled()
})
