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
    document.body.innerHTML = '<form><input name="release_id"><input name="title"><input name="kind"><input name="stores"><input name="genre"><select name="cover_media_id"><option value=""></option></select></form>'
    const form = document.querySelector('form')
    form.scrollIntoView = vi.fn()
    const activate = vi.fn()
    const api = vi.fn().mockResolvedValue({ release: { title: 'Singolo', kind: 'single',
      data: { stores: ['Spotify'], genre: 'Jazz', cover_media_id: null } }, tracks: [] })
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
