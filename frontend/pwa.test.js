import { readFileSync } from 'node:fs'
import { expect, it, vi } from 'vitest'

const init = new Function('window', 'document', 'navigator', readFileSync('app/static/pwa.js', 'utf8'))

function setup({ userAgent = 'iPhone', platform = '', maxTouchPoints = 0, standalone = false } = {}) {
  const doc = document.implementation.createHTMLDocument()
  doc.body.innerHTML = '<button id="pwa-install" hidden></button><dialog id="pwa-install-help"></dialog>'
  const help = doc.querySelector('dialog')
  help.showModal = vi.fn()
  const navigator = { userAgent, platform, maxTouchPoints, standalone }
  const win = Object.assign(new EventTarget(), { navigator, matchMedia: () => ({ matches: false }) })
  init(win, doc, navigator)
  return { win, button: doc.querySelector('button'), help }
}

it.each([{ userAgent: 'iPhone' }, { userAgent: 'Safari', platform: 'MacIntel', maxTouchPoints: 5 }])(
  'shows manual Home Screen instructions for %o', device => {
    const { button, help } = setup(device)
    expect(button.hidden).toBe(false)
    expect(button.getAttribute('aria-controls')).toBe(help.id)
    button.click()
    expect(help.showModal).toHaveBeenCalledOnce()
  },
)

it('hides installation in standalone mode and on unsupported desktops', () => {
  expect(setup({ standalone: true }).button.hidden).toBe(true)
  expect(setup({ userAgent: 'Safari', platform: 'MacIntel' }).button.hidden).toBe(true)
})

it('uses a native installation offer only once', () => {
  const { win, button, help } = setup({ userAgent: 'Chrome' })
  const offer = Object.assign(new Event('beforeinstallprompt', { cancelable: true }), { prompt: vi.fn() })
  win.dispatchEvent(offer)
  expect(offer.defaultPrevented).toBe(true)
  expect(button.hidden).toBe(false)
  button.click()
  button.click()
  expect(offer.prompt).toHaveBeenCalledOnce()
  expect(help.showModal).not.toHaveBeenCalled()
  expect(button.hidden).toBe(true)
})
