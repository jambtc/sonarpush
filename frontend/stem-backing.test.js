import { readFileSync } from 'node:fs'
import { beforeEach, afterEach, expect, test, vi } from 'vitest'

const source = readFileSync('app/static/catalog.js', 'utf8')
const body = '  const backingRoot' + source.split('  const backingRoot')[1].split("  document.querySelector('[data-stem-run]')")[0]
const init = new Function('api', 'location', 'history', 'track', body)
let api, navigation, history, button, select
beforeEach(() => {
  document.body.innerHTML = '<section data-stem-backing data-run="7" data-source="3"><select data-backing-target><option value="">Completa</option><option value="piano">Senza piano</option></select><select data-backing-bits><option value="16">16 bit</option><option value="24">24 bit</option></select><select data-backing-speed><option value="100">100%</option><option value="75">75%</option></select><button data-backing-generate>Scarica completa</button><p data-backing-message></p><div data-backing-start hidden><strong data-backing-start-timer>00:00</strong></div></section>'
  api = vi.fn(async () => ({ id: 8 }))
  navigation = { href: 'https://example.test/brani/2?release_id=4#audio-stem', assign: vi.fn(), reload: vi.fn() }
  history = { replaceState: vi.fn() }
  button = document.querySelector('button')
  select = document.querySelector('select')
  init(api, navigation, history, 2)
})
afterEach(() => vi.useRealTimers())
const flush = () => new Promise(resolve => setTimeout(resolve, 0))

test('select changes action locally without navigation', () => {
  select.value = 'piano'
  select.dispatchEvent(new Event('change'))
  expect(button.textContent).toBe('Genera base')
  expect(navigation.assign).not.toHaveBeenCalled()
  expect(navigation.reload).not.toHaveBeenCalled()
})
test('complete copy downloads the actual separation source', () => {
  button.click()
  expect(navigation.assign).toHaveBeenCalledWith('/api/catalog/media/3/download')
  expect(api).not.toHaveBeenCalled()
})
test('generation keeps separation, section and release context', async () => {
  select.value = 'piano'
  button.click()
  expect(document.querySelector('[data-backing-start]').hidden).toBe(false)
  expect(button.disabled).toBe(true)
  await flush()
  expect(api).toHaveBeenCalledWith('/api/catalog/tracks/2/stem-backing', { run_id: 7, target: 'piano', bits: 16, speed_percent: 100 })
  const url = history.replaceState.mock.calls[0][2]
  expect(url.hash).toBe('#audio-stem')
  expect(url.searchParams.get('stem_run')).toBe('7')
  expect(url.searchParams.get('release_id')).toBe('4')
  expect(navigation.reload).toHaveBeenCalledOnce()
})
test('request error stays in section and permits retry', async () => {
  api.mockRejectedValue(new Error('Separazione non disponibile'))
  select.value = 'piano'
  button.click()
  await flush()
  expect(document.querySelector('[data-backing-message]').textContent).toBe('Separazione non disponibile')
  expect(document.querySelector('[data-backing-start]').hidden).toBe(true)
  expect(button.disabled).toBe(false)
  expect(navigation.reload).not.toHaveBeenCalled()
})

test('24 bit selection reaches API while full source download keeps native format', async () => {
  const bits = document.querySelector('[data-backing-bits]')
  expect(bits.disabled).toBe(true)
  select.value = 'piano'
  select.dispatchEvent(new Event('change'))
  expect(bits.disabled).toBe(false)
  bits.value = '24'
  button.click()
  await flush()
  expect(api).toHaveBeenCalledWith('/api/catalog/tracks/2/stem-backing', { run_id: 7, target: 'piano', bits: 24, speed_percent: 100 })
})

test('75% study applies only to the backing request', async () => {
  const speed = document.querySelector('[data-backing-speed]')
  expect(speed.disabled).toBe(true)
  select.value = 'piano'
  select.dispatchEvent(new Event('change'))
  expect(speed.disabled).toBe(false)
  speed.value = '75'
  button.click()
  await flush()
  expect(api).toHaveBeenCalledWith('/api/catalog/tracks/2/stem-backing', { run_id: 7, target: 'piano', bits: 16, speed_percent: 75 })
})
