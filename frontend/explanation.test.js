import { readFileSync } from 'node:fs'
import { afterEach, expect, it, vi } from 'vitest'

const source = readFileSync('app/static/catalog.js', 'utf8')
const start = source.indexOf("  document.querySelectorAll('[data-explain]')")
const end = source.indexOf('  // Confronto tra versioni', start)
const init = new Function('api', source.slice(start, end))

afterEach(() => document.body.replaceChildren())

it.each([false, true])('shows safe text and generation context for comparison=%s', async pair => {
  document.body.innerHTML = `<section data-explain="7" ${pair ? 'data-explain-url="/api/catalog/tracks/3/comparison-explanation" data-explain-body=\'{"a":7,"b":8}\'' : ''}>
    <p data-explain-context hidden></p><p data-explain-text hidden></p>
    <p data-explain-note hidden></p><button data-explain-run data-label-busy="Writing">Explain</button>
    <p data-explain-error hidden></p></section>`
  const text = '<img src=x onerror="alert(1)">'
  const context = pair ? 'Versioni v1 / v2 · Profilo sintetico · 31/12/2026 10:00' : 'Versione v1 · Profilo sintetico · 31/12/2026 10:00'
  const api = vi.fn(async () => ({ text, context_label: context }))
  init(api)
  const button = document.querySelector('button')
  button.click()
  await vi.waitFor(() => expect(button.disabled).toBe(false))
  const output = document.querySelector('[data-explain-text]')
  expect(output.textContent).toBe(text)
  expect(output.children).toHaveLength(0)
  expect(output.hidden).toBe(false)
  const metadata = document.querySelector('[data-explain-context]')
  expect(metadata.textContent).toBe(context)
  expect(metadata.hidden).toBe(false)
  expect(api).toHaveBeenCalledWith(pair ? '/api/catalog/tracks/3/comparison-explanation' : '/api/catalog/media/7/explanation', pair ? { a: 7, b: 8 } : {})
})
