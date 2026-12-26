import { readFileSync } from 'node:fs'
import { afterEach, expect, it, vi } from 'vitest'

const source = readFileSync('app/static/catalog.js', 'utf8')
const init = new Function('csrf', 'window',
  source.slice(source.indexOf('  async function api('), source.indexOf('  function upload(')) +
  source.slice(source.indexOf('  const whenVisible'), source.lastIndexOf('})();')))

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  document.body.replaceChildren()
})

it.each(['timeout', 'invalid', 'success'])('settles both visible analysis panels on %s', async mode => {
  vi.useFakeTimers()
  document.body.innerHTML = `
    <section data-spectrum="2"><dl data-spectrum-bands></dl>
      <p data-spectrum-status data-error="unavailable">loading</p></section>
    <section data-peak-panel="2" data-text-none="clear" data-threshold="1">
      <p data-peak-status data-error="unavailable">loading</p></section>`
  const fetchPanel = vi.fn((url, { signal }) => {
    if (mode === 'timeout') return new Promise((resolve, reject) =>
      signal?.addEventListener('abort', () => reject(signal.reason)))
    const data = url.endsWith('/spectrum')
      ? { curve: [[20, -5]], sample_rate: 48000, nyquist_hz: 24000, window: {}, bands: [] }
      : { data: [[0, 0]], duration: 5 }
    return Promise.resolve({ ok: true, json: async () => mode === 'invalid' ? null : data })
  })
  vi.stubGlobal('fetch', fetchPanel)
  init('', { addEventListener: vi.fn() })
  await vi.advanceTimersByTimeAsync(61000)
  expect(fetchPanel).toHaveBeenCalledTimes(2)
  const [band, wave] = document.querySelectorAll('p')
  expect(band.textContent).toContain(mode === 'success' ? '48.0 kHz' : 'unavailable')
  expect(wave.textContent).toBe(mode === 'success' ? 'clear' : 'unavailable')
  expect(vi.getTimerCount()).toBe(0)
})
