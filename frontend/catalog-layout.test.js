import { beforeEach, describe, expect, it } from 'vitest'
import { initUploadSurfaces } from './catalog-layout.js'

describe('upload surfaces', () => {
  beforeEach(() => { document.body.innerHTML = '' })

  it('keeps standard file input and adds drag surface', () => {
    document.body.innerHTML = '<form><input type="file"></form>'
    initUploadSurfaces()
    expect(document.querySelector('form').classList.contains('upload-surface')).toBe(true)
    expect(document.querySelector('input[type="file"]')).not.toBeNull()
  })
})
