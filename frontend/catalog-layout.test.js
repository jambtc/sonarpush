import { beforeEach, describe, expect, it } from 'vitest'
import { initCatalogLayout, initUploadSurfaces } from './catalog-layout.js'

describe('catalog layout', () => {
  beforeEach(() => { document.body.innerHTML = ''; localStorage.clear() })

  it('restores and changes dense list preference accessibly', () => {
    document.body.innerHTML = '<main id="home"><button data-catalog-layout="grid"></button><button data-catalog-layout="list"></button><ul class="track-grid"></ul></main>'
    localStorage.setItem('sonarpush:catalog-layout', 'list')
    const root = document.querySelector('#home')
    initCatalogLayout(root)
    expect(root.querySelector('.track-grid').dataset.layout).toBe('list')
    expect(root.querySelector('[data-catalog-layout="list"]').getAttribute('aria-pressed')).toBe('true')
    root.querySelector('[data-catalog-layout="grid"]').click()
    expect(localStorage.getItem('sonarpush:catalog-layout')).toBe('grid')
  })

  it('keeps standard file input and adds drag surface', () => {
    document.body.innerHTML = '<form><input type="file"></form>'
    initUploadSurfaces()
    expect(document.querySelector('form').classList.contains('upload-surface')).toBe(true)
    expect(document.querySelector('input[type="file"]')).not.toBeNull()
  })
})
