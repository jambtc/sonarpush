import { readFileSync } from 'node:fs'
import { beforeEach, expect, test, vi } from 'vitest'
const source = readFileSync('app/static/catalog.js', 'utf8')
const body = "  document.querySelectorAll('[data-delete-stem-run]')" + source.split("  document.querySelectorAll('[data-delete-stem-run]')")[1].split("  document.querySelectorAll('[data-delete-media]')")[0]
const init = new Function('action', 'api', 'track', 'location', 'history', body)
let api, navigation, history, button
beforeEach(() => {
  document.body.innerHTML = '<button data-delete-stem-run="12"></button>'
  window.sonarpushConfirm = vi.fn(async () => true)
  api = vi.fn(async () => ({ ok: true }))
  navigation = { href: 'https://example.test/brani/3?stem_run=12&midi_run=12&release_id=9#audio-stem', reload: vi.fn() }
  history = { replaceState: vi.fn() }
  init((el, fn) => { el.onclick = fn }, api, 3, navigation, history)
  button = document.querySelector('button')
})
test('declining confirmation deletes nothing', async () => {
  window.sonarpushConfirm.mockResolvedValue(false)
  await button.onclick()
  expect(api).not.toHaveBeenCalled()
  expect(navigation.reload).not.toHaveBeenCalled()
})
test('deletes only selected run then keeps section and release', async () => {
  await button.onclick()
  expect(api).toHaveBeenCalledWith('/api/catalog/tracks/3/stem-runs/12', { confirm: true }, 'DELETE')
  const url = history.replaceState.mock.calls[0][2]
  expect(url.searchParams.has('stem_run')).toBe(false)
  expect(url.searchParams.has('midi_run')).toBe(false)
  expect(url.searchParams.get('release_id')).toBe('9')
  expect(url.hash).toBe('#audio-stem')
  expect(navigation.reload).toHaveBeenCalledOnce()
})
