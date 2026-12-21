import { readFileSync } from 'node:fs'
import { expect, test, vi } from 'vitest'

const source = readFileSync('app/static/catalog.js', 'utf8')
const init = new Function('action', 'api', 'location', 'dirtyForms', source.slice(
  source.indexOf("  document.querySelectorAll('[data-cover-adapt-form]')"),
  source.indexOf("  document.querySelectorAll('[data-ab-player]')"),
))

function editor(width, height) {
  document.body.innerHTML = `<div id="copertina" data-selected="">
    <span data-art-status></span><div data-cover-edit>
    <button data-art-source="9"></button><button data-delete-media></button>
    <form data-cover-adapt-form><button type="submit"></button><button data-cover-reset></button>
    <p data-form-error></p><div data-art-color></div><div data-art-sliders></div>
    <div class="cover-editor-stage"><img></div>
    <select name="mode"><option>crop</option><option>contain</option></select>
    <input name="background" value="#181b24">
    <input name="focal_x" value="0.5"><output></output><input name="focal_y" value="0.5"><output></output>
    <input name="zoom" value="1"><output data-cover-zoom></output><p data-cover-hint></p>
  </form></div></div>`
  const form = document.querySelector('form')
  const image = form.querySelector('img')
  const api = vi.fn()
  let save
  init((_, submit) => { save = submit }, api, { reload: vi.fn() }, new Set())
  Object.defineProperties(image, { complete: { value: true }, naturalWidth: { value: width }, naturalHeight: { value: height } })
  image.dispatchEvent(new Event('load'))
  const change = (key, value) => {
    form.elements[key].value = value
    form.dispatchEvent(new Event('input'))
  }
  return { form, image, change, save, api }
}

test('portrait can pan horizontally after zoom, with matching server focal point', async () => {
  const { form, image, change, save, api } = editor(800, 1200)
  expect(form.elements.focal_x.disabled).toBe(true)
  expect(form.elements.focal_y.disabled).toBe(false)
  change('zoom', '2')
  expect(form.elements.focal_x.disabled).toBe(false)
  change('focal_x', '0')
  expect(image.style.left).toBe('0%')
  change('focal_x', '1')
  change('focal_y', '0.25')
  expect(image.style.left).toBe('-100%')
  expect(image.style.top).toBe('-50%')
  await save()
  expect(api).toHaveBeenCalledWith('/api/catalog/media/9/adapt-cover', {
    confirm: true, mode: 'crop', zoom: 2, background: '#181b24', focal_x: 0.75, focal_y: 1 / 3,
  })
})

test('landscape moves at 1x and contain resets the frame', async () => {
  const { form, image, change, save, api } = editor(1200, 800)
  change('focal_x', '1')
  expect(image.style.left).toBe('-50%')
  expect(form.elements.focal_y.disabled).toBe(true)
  change('zoom', '2')
  change('mode', 'contain')
  expect(image.style.width).toBe('100%')
  expect(form.elements.zoom.disabled).toBe(true)
  await save()
  expect(api.mock.calls[0][1]).toMatchObject({ mode: 'contain', zoom: 1, focal_x: 0.5, focal_y: 0.5 })
})
