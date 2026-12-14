import { readFileSync } from 'node:fs'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const source = readFileSync('app/static/catalog.js', 'utf8')
const body = source.split('  async function startStems(el) {')[1]
  .split("  document.querySelectorAll('[data-stems]')")[0].trim().slice(0, -1)
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor
const start = new AsyncFunction('el', 'info', 'api', 'history', 'location', body)
let button, pending, navigation, history
beforeEach(() => {
  document.body.innerHTML = '<section id="audio-stem"><select data-stems-quality="1"><option value="accurate">Accurata</option></select><button data-stems="1"></button><div data-stems-start hidden><span data-stems-start-phase></span><strong data-stems-start-timer></strong></div></section><div id="catalog-message"></div>'
  button = document.querySelector('button')
  pending = document.querySelector('[data-stems-start]')
  navigation = { href: 'https://example.test/brani/1?stem_run=5&midi_run=5#audio-stem', reload: vi.fn() }
  history = { replaceState: vi.fn() }
  vi.stubGlobal('sonarpushConfirm', vi.fn(async () => true))
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

describe('stem separation start', () => {
  it('shows local status immediately then reloads even on the same section', async () => {
    vi.useFakeTimers()
    let release
    const api = vi.fn(() => new Promise(resolve => { release = resolve }))
    const task = start(button, { stem_runs: [] }, api, history, navigation)
    await Promise.resolve()
    expect(pending.hidden).toBe(false)
    expect(document.querySelector('[data-stems-start-phase]').textContent).toBe('Avvio separazione…')
    vi.advanceTimersByTime(2000)
    expect(document.querySelector('[data-stems-start-timer]').textContent).toBe('00:02')
    release({ id: 9, phase: 'In coda' })
    await task
    expect(api).toHaveBeenCalledWith('/api/catalog/media/1/stems', { quality: 'accurate', regenerate_after: null })
    expect(navigation.reload).toHaveBeenCalledOnce()
    const url = history.replaceState.mock.calls[0][2]
    expect(url.hash).toBe('#audio-stem')
    expect(url.searchParams.has('stem_run')).toBe(false)
    expect(url.searchParams.has('midi_run')).toBe(false)
    expect(document.querySelector('#catalog-message').textContent).toBe('')
    expect(vi.getTimerCount()).toBe(0)
  })
  it('shows enqueue errors inside the section without reloading', async () => {
    await start(button, { stem_runs: [] }, vi.fn().mockRejectedValue(new Error('Worker non disponibile')), history, navigation)
    const phase = document.querySelector('[data-stems-start-phase]')
    expect(phase.textContent).toContain('Worker non disponibile')
    expect(phase.classList.contains('error')).toBe(true)
    expect(navigation.reload).not.toHaveBeenCalled()
  })
  it('cancel keeps status hidden and does not enqueue', async () => {
    window.sonarpushConfirm.mockResolvedValue(false)
    const api = vi.fn()
    await start(button, { stem_runs: [] }, api, history, navigation)
    expect(pending.hidden).toBe(true)
    expect(api).not.toHaveBeenCalled()
  })
})
