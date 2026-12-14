import { afterEach, expect, test, vi } from 'vitest'
import { initMidiStems, drawStemWaveform } from './midi-stems.js'

function fixture() {
  document.body.innerHTML = `<section data-midi-stem><canvas data-stem-waveform="/waveform"></canvas><p data-waveform-status></p><audio data-midi-audio src="/original"></audio><button data-midi-source="/original" aria-pressed="true"></button><button data-midi-source="/midi" aria-pressed="false"></button></section>`
  const context = { setTransform: vi.fn(), fillRect: vi.fn(), beginPath: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), stroke: vi.fn(), clearRect: vi.fn() }
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(context)
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ data: [[-.1, .1, 0, 0]], duration: 20 }) }))
  const audio = document.querySelector('audio')
  Object.defineProperty(audio, 'duration', { value: 20, configurable: true })
  Object.defineProperty(audio, 'paused', { value: false, configurable: true })
  vi.spyOn(audio, 'pause').mockImplementation(() => {})
  vi.spyOn(audio, 'load').mockImplementation(() => {})
  vi.spyOn(audio, 'play').mockResolvedValue()
  return { audio, canvas: document.querySelector('canvas'), context }
}

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); document.body.innerHTML = '' })

test('switch preserves listening time and playback, including rapid switches', () => {
  const { audio } = fixture()
  initMidiStems()
  audio.currentTime = 7.5
  document.querySelector('[data-midi-source="/midi"]').click()
  audio.currentTime = 0
  document.querySelector('[data-midi-source="/original"]').click()
  audio.dispatchEvent(new Event('loadedmetadata'))
  expect(audio.currentTime).toBe(7.5)
  expect(audio.play).toHaveBeenCalledOnce()
})

test('waveform preserves amplitude and zero signal', async () => {
  const { canvas, context } = fixture()
  initMidiStems()
  await vi.waitFor(() => expect(document.querySelector('[data-waveform-status]').textContent).toContain('Picco 10.0%'))
  drawStemWaveform(canvas, [0, 0])
  expect(context.moveTo).toHaveBeenCalledWith(0, 45)
  expect(context.lineTo).toHaveBeenCalledWith(0, 45)
})

test('waveform failure stays local to the affected stem', async () => {
  fixture()
  fetch.mockResolvedValue({ ok: false })
  initMidiStems()
  await vi.waitFor(() => expect(document.querySelector('[data-waveform-status]').textContent).toBe('Forma d’onda non disponibile.'))
})


test('stereo channels draw separately without cancelling opposite signals', () => {
  const { canvas, context } = fixture()
  drawStemWaveform(canvas, [[-.5, .5], [.5, -.5]])
  expect(context.moveTo).toHaveBeenCalledWith(0, 22.5 - .5 * 22.5 * .95)
  expect(context.moveTo).toHaveBeenCalledWith(0, 67.5 + .5 * 22.5 * .95)
})
