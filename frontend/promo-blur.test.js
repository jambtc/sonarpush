import { readFileSync } from 'node:fs'
import { beforeEach, afterEach, expect, test, vi } from 'vitest'

const source = readFileSync('app/static/catalog.js', 'utf8')
const block = 'const refreshPromoPreview = ' + source.split('const refreshPromoPreview = ')[1].split("    promoForm.querySelectorAll('[name=\"promo_gradient\"]')")[0]
const create = new Function('promoForm', 'previewImage', 'previewBackdrop', 'preview', 'promoBlur', 'promoBlurValue', 'ctaText', 'imageRoles', block + ';return refreshPromoPreview')
let form, backdrop, slider, value, roles, refresh
beforeEach(() => {
  document.body.innerHTML = `<form><div data-preview></div><div data-backdrop></div><img data-central>
  <input type="range" value="28" min="0" max="60"><output></output>
  <select data-media-id="1" data-promo-preview-url="/1"><option value="central" selected>Centro</option></select>
  <select data-media-id="2" data-promo-preview-url="/2"><option value="background" selected>Sfondo</option><option value="none">Non usare</option></select></form>`
  form = document.querySelector('form')
  backdrop = form.querySelector('[data-backdrop]')
  slider = form.querySelector('input')
  value = form.querySelector('output')
  roles = [...form.querySelectorAll('select')]
  refresh = create(form, form.querySelector('img'), backdrop, form.querySelector('[data-preview]'), slider, value, null, roles)
})
test('promotional blur follows chosen slider value in preview', () => {
  slider.value = '60'
  refresh()
  expect(value.textContent).toBe('60')
  const blur = backdrop.style.filter.match(/blur\(([\d.]+)px\)/)
  expect(blur).not.toBeNull()
  expect(Number(blur[1])).toBeCloseTo(160 / 9, 4)
  expect(slider.disabled).toBe(false)
  slider.value = '0'
  refresh()
  expect(backdrop.style.filter).toContain('blur(0px)')
})
test('blur is disabled without a background image', () => {
  roles[1].value = 'none'
  refresh()
  expect(slider.disabled).toBe(true)
  expect(backdrop.classList.contains('has-image')).toBe(false)
})


afterEach(() => vi.restoreAllMocks())
test('normal video replaces photo in preview and retains portrait proportions', () => {
  const central = roles[0]
  central.dataset.promoVideoUrl = '/video'; central.dataset.width = '1280'; central.dataset.height = '720'
  const clip = document.createElement('video'); clip.dataset.promoPreviewVideo = ''
  Object.defineProperties(clip, { readyState: { value: 1 }, videoWidth: { value: 720 }, videoHeight: { value: 1280 } })
  const cover = document.createElement('div'); cover.className = 'promo-preview-cover'
  form.append(cover); cover.append(clip)
  vi.spyOn(clip, 'pause').mockImplementation(() => {})
  vi.spyOn(clip, 'play').mockResolvedValue()
  refresh()
  expect(clip.getAttribute('src')).toBe('/video')
  expect(clip.style.display).toBe('block')
  expect(cover.style.width).toBe('56.25%')
  central.value = 'none'; refresh()
  expect(clip.style.display).toBe('none')
})
