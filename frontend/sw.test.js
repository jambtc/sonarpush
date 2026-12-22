import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'

// The service worker is a classic script: load it with a stand-in `self`
// and take out the range parser the offline player depends on (SIP-0094).
function loadWorker() {
  const source = readFileSync('app/static/sw.js', 'utf8')
  const self = { addEventListener() {}, location: { origin: 'https://example.test' } }
  return new Function('self', `${source}\nreturn { byteRange, pageAssets };`)(self)
}

describe('service worker byte ranges for saved tracks', () => {
  const { byteRange } = loadWorker()

  it('answers a whole file without a range', () => {
    expect(byteRange(null, 100)).toBeNull()
    expect(byteRange('bytes=-', 100)).toBeNull()
  })

  it('reads start-end, open end and suffix ranges', () => {
    expect(byteRange('bytes=0-1', 100)).toEqual({ start: 0, end: 1 })
    expect(byteRange('bytes=10-', 100)).toEqual({ start: 10, end: 99 })
    expect(byteRange('bytes=-20', 100)).toEqual({ start: 80, end: 99 })
    expect(byteRange('bytes=90-500', 100)).toEqual({ start: 90, end: 99 })
  })

  it('refuses a range past the end', () => {
    expect(byteRange('bytes=100-', 100)).toEqual({ invalid: true })
    expect(byteRange('bytes=50-10', 100)).toEqual({ invalid: true })
  })
})

describe('files the saved tracks page needs offline (SIP-0095)', () => {
  const { pageAssets } = loadWorker()

  it('keeps the page styles, script, icons and manifest, once each', () => {
    const html = `<link rel="stylesheet" href="/static/dist/assets/main-AB12.css">
      <link rel="manifest" href="/manifest.webmanifest"><link rel="apple-touch-icon" href="/static/icons/apple-touch-icon.png">
      <use href="/static/icons.svg#music"></use><use href="/static/icons.svg#play"></use>
      <script src="/static/pwa.js"></script><script type="module" src="/static/dist/assets/main-CD34.js"></script>
      <a href="/">home</a><a href="/brani/3">track</a><img src="https://cdn.example/x.png">`
    expect(pageAssets(html).sort()).toEqual([
      '/manifest.webmanifest',
      '/static/dist/assets/main-AB12.css',
      '/static/dist/assets/main-CD34.js',
      '/static/icons.svg',
      '/static/icons/apple-touch-icon.png',
      '/static/pwa.js',
    ])
  })
})
