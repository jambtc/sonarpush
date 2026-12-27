import { readFileSync } from 'node:fs'
import { describe, expect, it, vi } from 'vitest'

// Execute the actual dossier function: hidden release form must be opened,
// while automatic hydration must not change the current distribution phase.
const source = readFileSync('app/static/catalog.js', 'utf8')
const body = source.split('async function editRelease(id, reveal = false) {')[1]
  .split("  document.querySelectorAll('[data-edit-release]')")[0]
  .trim().slice(0, -1)
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor
const edit = new AsyncFunction('id', 'reveal', 'api', 'releaseForm', 'releaseMembers',
  'updateReleaseMode', 'activateTab', 'let releaseExtra;\n' + body)

describe('release edit', () => {
  it.each([true, false])('hydrates fields and opens data only for user edit: %s', async reveal => {
    document.body.innerHTML = '<form data-worldwide="Tutto il mondo"><input name="territories"><input name="release_id"><input name="title"><input name="kind"><input name="stores"><input name="genre"><select name="cover_media_id"><option value=""></option></select></form>'
    const form = document.querySelector('form')
    form.scrollIntoView = vi.fn()
    const activate = vi.fn()
    const api = vi.fn().mockResolvedValue({ release: { title: 'Singolo', kind: 'single',
      data: { stores: ['Spotify'], genre: 'Jazz', territories: 'Worldwide', cover_media_id: null } }, tracks: [] })
    if (reveal) {
      const button = document.createElement('button')
      button.dataset.editRelease = '8'
      document.body.append(button)
      let clicked
      const binding = source.split('\n').find(line => line.includes("document.querySelectorAll('[data-edit-release]')"))
      new Function('action', 'editRelease', binding)(
        (el, fn) => el.addEventListener('click', () => { clicked = fn() }),
        (id, open) => edit(id, open, api, form, [], vi.fn(), activate),
      )
      button.click()
      await clicked
    } else {
      await edit(8, false, api, form, [], vi.fn(), activate)
    }
    expect(form.elements.title.value).toBe('Singolo')
    expect(form.elements.genre.value).toBe('Jazz')
    expect(form.elements.territories.value).toBe('Tutto il mondo')
    expect(form.elements.release_id.value).toBe('8')
    if (reveal) {
      expect(activate).toHaveBeenCalledWith('release-data')
      expect(location.hash).toBe('#release-data')
      expect(form.scrollIntoView).toHaveBeenCalled()
    } else {
      expect(activate).not.toHaveBeenCalled()
      expect(form.scrollIntoView).not.toHaveBeenCalled()
    }
  })
})

describe('delivery date', () => {
  const selector = "document.querySelectorAll('.receipt-form')"
  const binding = selector + source.split(selector)[1].split("document.querySelectorAll('.state-form')")[0]
  it.each([true, false])('shows a local error for a future date, detected on client: %s', async client => {
    document.body.innerHTML = `<form class="receipt-form" data-package="1">
      <input type="datetime-local" name="submitted_at" data-future-error="Future date">
      <p data-form-error></p></form>`
    const date = document.querySelector('input')
    date.value = client ? '2099-01-01T10:00' : '2020-01-01T10:00'
    const api = vi.fn().mockRejectedValue({ field: 'submitted_at', code: 'future_delivery' })
    let submit
    new Function('action', 'api', binding)((form, fn) => { submit = fn }, api)
    await expect(submit()).rejects.toThrow('Future date')
    expect(api).toHaveBeenCalledTimes(client ? 0 : 1)
    expect(date.getAttribute('aria-invalid')).toBe('true')
    date.dispatchEvent(new Event('input'))
    expect(date.hasAttribute('aria-invalid')).toBe(false)
    expect(document.querySelector('[data-form-error]').hidden).toBe(true)
  })
})

it('only applies selected suggestions and ignores stale ISRC responses', async () => {
  const block = source.split('  function bindStoreLookup(form) {')[1].split('  const formSpotifyWasSet')[0]
  document.body.innerHTML = `<form>
    <input data-code="isrc" value="ITB252400001">
    <label>Spotify<input data-code="spotify_track" value="existing"></label>
    <label>Apple Music<input data-code="apple_music"></label>
    <button type="button" data-find-links></button>
    <div data-lookup data-found="Check" data-use="Use"></div>
  </form>`
  const form = document.querySelector('form')
  const api = vi.fn().mockResolvedValue({ links: { spotify_track: 'other', apple_music: 'https://music.apple.com/it/song/1' } })
  new Function('form', 'api', 'track', 'validateCodeInput', 'function bindStoreLookup(form) {' + block + 'bindStoreLookup(form)')(form, api, 1, () => true)
  const button = form.querySelector('[data-find-links]')
  const isrc = form.querySelector('[data-code=isrc]')
  const apple = form.querySelector('[data-code=apple_music]')
  button.click()
  isrc.dispatchEvent(new Event('input'))
  await Promise.resolve()
  expect(form.querySelector('[data-lookup] button')).toBeNull()
  button.click()
  await Promise.resolve()
  expect(form.querySelectorAll('[data-lookup] button')).toHaveLength(1)
  expect(apple.value).toBe('')
  form.querySelector('[data-lookup] button').click()
  expect(apple.value).toBe('https://music.apple.com/it/song/1')
  expect(form.querySelector('[data-code=spotify_track]').value).toBe('existing')
})
