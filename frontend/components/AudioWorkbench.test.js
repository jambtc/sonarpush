import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import AudioWorkbench from './AudioWorkbench.vue'

const studio = {
  original: { id: 1, version: 1, loudness: { integrated_lufs: -15.11, true_peak_dbtp: -1.4, lra_lu: 4.2, target_lufs: -14 } },
  mastered: { id: 2, version: 2, loudness: { integrated_lufs: -14.02 } },
  mastered_kind: 'eq_master',
}
const bands = [{ key: 'hz31', label: '31 Hz', frequency: 31, kind: 'shelf_low' }]

describe('AudioWorkbench', () => {
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })

  it('starts from original and queues a master with current gains', async () => {
    const fetch = vi.spyOn(window, 'fetch').mockResolvedValue({ ok: true, json: async () => ({ id: 7 }) })
    const wrapper = mount(AudioWorkbench, { props: { csrf: 'token', trackId: 9, studio, bands, enabled: true } })
    expect(wrapper.text()).toContain('Originale · v1')
    expect(wrapper.text()).toContain('-15.11 LUFS')
    expect(wrapper.text()).toContain('Master equalizzato · v2')
    expect(wrapper.text()).toContain("Forma d'onda live")
    expect(wrapper.text()).toContain('Spettro live')
    expect(wrapper.find('.eq-curve').element.closest('details')).toBeNull()
    expect(wrapper.find('.eq-curve polyline').attributes('points')).toBe('50,20')
    await wrapper.find('.button-primary').trigger('click')
    expect(fetch).toHaveBeenCalledWith('/api/catalog/media/1/eq-master', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ gains: { hz31: 0 }, denoise: false }),
    }))
  })

  function webAudio() {
    const drawing = {
      setTransform: vi.fn(), clearRect: vi.fn(), fillRect: vi.fn(),
      fillStyle: '', strokeStyle: '', lineWidth: 0, beginPath: vi.fn(),
      moveTo: vi.fn(), lineTo: vi.fn(), stroke: vi.fn(),
      createLinearGradient: vi.fn(() => ({ addColorStop: vi.fn() })),
    }
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(drawing)
    vi.spyOn(HTMLCanvasElement.prototype, 'getBoundingClientRect').mockReturnValue({ width: 600 })
    const node = (extra = {}) => ({ connect(target) { return target }, ...extra })
    const analyser = () => node({
      fftSize: 2048, frequencyBinCount: 1024, smoothingTimeConstant: 0,
      minDecibels: 0, maxDecibels: 0,
      getByteTimeDomainData: vi.fn((values) => values.fill(128)),
      getByteFrequencyData: vi.fn((values) => values.fill(64)),
    })
    const analysers = []
    const captured = []
    const resume = vi.fn(() => Promise.resolve())
    class AudioContext {
      constructor() { this.destination = {}; this.sampleRate = 44100; this.resume = resume }
      createMediaElementSource(element) { captured.push(element); return node() }
      createGain() { return node({ gain: { value: 1 } }) }
      createBiquadFilter() { return node({ frequency: { value: 0 }, gain: { value: 0 }, Q: { value: 0 } }) }
      createAnalyser() { const value = analyser(); analysers.push(value); return value }
      close() { return Promise.resolve() }
    }
    vi.stubGlobal('AudioContext', AudioContext)
    vi.stubGlobal('requestAnimationFrame', vi.fn(() => 1))
    vi.stubGlobal('cancelAnimationFrame', vi.fn())
    return { drawing, analysers, captured, resume }
  }

  it('keeps both graphs visible and analyses the version playing without a toggle', async () => {
    const { drawing, analysers, captured } = webAudio()
    const wrapper = mount(AudioWorkbench, { props: { csrf: 'token', trackId: 9, studio, bands, enabled: true } })
    expect(wrapper.find('.audio-visualizer').isVisible()).toBe(true)
    expect(wrapper.find('.live-visuals-toggle').exists()).toBe(false)
    expect(captured).toEqual([])
    const [original, mastered] = wrapper.findAll('audio')
    await original.trigger('play')
    await flushPromises()
    expect(captured).toEqual([original.element])
    expect(analysers[0].getByteTimeDomainData).toHaveBeenCalled()
    expect(analysers[0].getByteFrequencyData).toHaveBeenCalled()
    expect(drawing.stroke).toHaveBeenCalled()
    expect(drawing.fillRect).toHaveBeenCalled()
    Object.defineProperty(mastered.element, 'readyState', { value: 1 })
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {})
    await wrapper.findAll('.ab-choice').at(-1).trigger('click')
    await flushPromises()
    await mastered.trigger('play')
    await flushPromises()
    expect(captured).toEqual([original.element, mastered.element])
    expect(analysers[1].getByteFrequencyData).toHaveBeenCalled()
    wrapper.unmount()
  })

  it('resumes the context when a hooked element plays again', async () => {
    // Dopo lo schermo spento iOS lascia il contesto sospeso: un elemento
    // agganciato che riparte senza ripresa suonerebbe muto.
    const { resume } = webAudio()
    const wrapper = mount(AudioWorkbench, { props: { csrf: 'token', trackId: 9, studio, bands, enabled: true } })
    await wrapper.findAll('.ab-choice').find((button) => button.text() === 'EQ live').trigger('click')
    await flushPromises()
    resume.mockClear()
    await wrapper.findAll('audio')[0].trigger('play')
    await flushPromises()
    expect(resume).toHaveBeenCalled()
    wrapper.unmount()
  })

  it('puts title and version on the lock screen', async () => {
    const session = { setActionHandler: vi.fn(), metadata: null, playbackState: 'none' }
    vi.stubGlobal('navigator', { ...navigator, mediaSession: session })
    vi.stubGlobal('MediaMetadata', class { constructor(data) { Object.assign(this, data) } })
    const wrapper = mount(AudioWorkbench, { props: { csrf: 'token', trackId: 9, studio, bands, enabled: true, title: 'Corrente in Fa minore' } })
    // Mounting alone leaves the lock screen to the track page player.
    expect(session.setActionHandler).not.toHaveBeenCalled()
    await wrapper.findAll('audio')[0].trigger('play')
    await flushPromises()
    expect(session.setActionHandler).toHaveBeenCalledWith('play', expect.any(Function))
    expect(session.setActionHandler).toHaveBeenCalledWith('pause', expect.any(Function))
    expect(session.setActionHandler).toHaveBeenCalledWith('nexttrack', null)
    expect(session.metadata).toMatchObject({ title: 'Corrente in Fa minore', artist: 'Originale · v1' })
    expect(session.playbackState).toBe('playing')
    await wrapper.findAll('audio')[0].trigger('pause')
    expect(session.playbackState).toBe('paused')
    wrapper.unmount()
    expect(session.setActionHandler).toHaveBeenCalledWith('play', null)
  })

  it('shows the cover on the lock screen and in the car, only when there is one', async () => {
    const session = { setActionHandler: vi.fn(), metadata: null, playbackState: 'none' }
    vi.stubGlobal('navigator', { ...navigator, mediaSession: session })
    vi.stubGlobal('MediaMetadata', class { constructor(data) { Object.assign(this, data) } })
    const cover = '/api/tracks/9/artwork?thumbnail=1&v=5'
    let wrapper = mount(AudioWorkbench, { props: { csrf: 'token', trackId: 9, studio, bands, enabled: true, artwork: cover } })
    await wrapper.findAll('audio')[0].trigger('play')
    await flushPromises()
    expect(session.metadata.artwork).toEqual([{ src: cover, sizes: '640x640', type: 'image/jpeg' }])
    wrapper.unmount()
    wrapper = mount(AudioWorkbench, { props: { csrf: 'token', trackId: 9, studio, bands, enabled: true } })
    await wrapper.findAll('audio')[0].trigger('play')
    await flushPromises()
    expect(session.metadata.artwork).toEqual([])
    wrapper.unmount()
  })

  it('offers to activate the produced master, once confirmed', async () => {
    const fetch = vi.spyOn(window, 'fetch').mockResolvedValue({ ok: true, json: async () => ({ ok: true }) })
    vi.stubGlobal('sonarpushConfirm', vi.fn(async () => true))
    const reload = vi.fn()
    vi.spyOn(window, 'location', 'get').mockReturnValue({ reload })
    const wrapper = mount(AudioWorkbench, { props: { csrf: 'token', trackId: 9, studio, bands, enabled: true } })
    const master = wrapper.findAll('audio')[1].element
    Object.defineProperty(master, 'readyState', { value: 1 })
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {})
    await wrapper.findAll('.ab-choice').at(-1).trigger('click')
    await flushPromises()
    const activate = wrapper.findAll('.audio-actions button').find(
      (button) => button.text().includes('Conferma questo master'),
    )
    expect(activate).toBeTruthy()
    await activate.trigger('click')
    await Promise.resolve()
    expect(window.sonarpushConfirm).toHaveBeenCalled()
    expect(fetch).toHaveBeenCalledWith('/api/catalog/media/2/select-master', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ confirm: true }),
    }))
  })

  it('says nothing to activate when the master is already the delivered one', () => {
    const selected = { ...studio, original: { ...studio.original, selected_master: true, technical: { confirmed_master_id: 1 } } }
    const wrapper = mount(AudioWorkbench, { props: { csrf: 'token', trackId: 9, studio: selected, bands, enabled: true } })
    const labels = wrapper.findAll('.audio-actions button').map((b) => b.text())
    expect(labels.join(' ')).not.toContain('Conferma questo master')
    expect(wrapper.find('.audio-actions .state').text()).toBe('Master confermato · v1')
  })

  it('resets every band to zero', async () => {
    const wrapper = mount(AudioWorkbench, { props: { csrf: 'token', trackId: 9, studio, bands, enabled: true } })
    const slider = wrapper.find('.eq-band input[type="range"]')
    await slider.setValue('6')
    expect(wrapper.find('.eq-curve polyline').attributes('points')).not.toBe('50,20')
    await wrapper.findAll('.live-eq-toolbar button')[1].trigger('click')
    expect(wrapper.find('.eq-curve polyline').attributes('points')).toBe('50,20')
  })
})


describe('Antifruscio live', () => {
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })

  function audioSupport(fail = false) {
    const port = { postMessage: vi.fn() }
    const node = (extra = {}) => ({ connect(target) { return target }, disconnect: vi.fn(), ...extra })
    class Context {
      constructor() { this.destination = {}; this.sampleRate = 48000; this.audioWorklet = { addModule: fail ? vi.fn().mockRejectedValue(new Error('Filtro non disponibile')) : vi.fn().mockResolvedValue() } }
      createMediaElementSource() { return node() }
      createGain() { return node({ gain: { value: 1 } }) }
      createBiquadFilter() { return node({ frequency: { value: 0 }, gain: { value: 0 }, Q: { value: 0 } }) }
      createAnalyser() { return node({ fftSize: 2048, frequencyBinCount: 1024 }) }
      resume() { return Promise.resolve() }
      close() { return Promise.resolve() }
    }
    vi.stubGlobal('AudioContext', Context)
    vi.stubGlobal('AudioWorkletNode', class { constructor() { return node({ port }) } })
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
    return port
  }

  it('toggles without seeking and sends its current state to the master', async () => {
    const port = audioSupport()
    const fetch = vi.spyOn(window, 'fetch').mockResolvedValue({ ok: true, json: async () => ({ id: 7 }) })
    const wrapper = mount(AudioWorkbench, { props: { csrf: 'token', trackId: 9, studio, bands, enabled: true } })
    const audio = wrapper.find('audio').element
    audio.currentTime = 37
    const checkbox = wrapper.find('.antihiss-toggle input')
    expect(checkbox.element.checked).toBe(false)
    await checkbox.setValue(true)
    await flushPromises()
    expect(port.postMessage).toHaveBeenCalledWith({ enabled: true })
    expect(audio.currentTime).toBe(37)
    await wrapper.find('.button-primary').trigger('click')
    expect(fetch).toHaveBeenCalledWith('/api/catalog/media/1/eq-master', expect.objectContaining({ body: JSON.stringify({ gains: { hz31: 0 }, denoise: true }) }))
    await checkbox.setValue(false)
    await flushPromises()
    expect(port.postMessage).toHaveBeenLastCalledWith({ enabled: false })
    await wrapper.find('.button-primary').trigger('click')
    const requests = fetch.mock.calls.filter(([url]) => url.endsWith('/eq-master'))
    expect(JSON.parse(requests.at(-1)[1].body)).toEqual({ gains: { hz31: 0 }, denoise: false })
    wrapper.unmount()
  })

  it('unchecks after loading failure and keeps denoise out of the master', async () => {
    audioSupport(true)
    const fetch = vi.spyOn(window, 'fetch').mockResolvedValue({ ok: true, json: async () => ({ id: 7 }) })
    const wrapper = mount(AudioWorkbench, { props: { csrf: 'token', trackId: 9, studio, bands, enabled: true } })
    await wrapper.find('.antihiss-toggle input').setValue(true)
    await flushPromises()
    expect(wrapper.find('.antihiss-toggle input').element.checked).toBe(false)
    expect(wrapper.text()).toContain('Filtro non disponibile')
    await wrapper.find('.button-primary').trigger('click')
    expect(fetch).toHaveBeenCalledWith('/api/catalog/media/1/eq-master', expect.objectContaining({ body: JSON.stringify({ gains: { hz31: 0 }, denoise: false }) }))
    wrapper.unmount()
  })
})


it('names original and master downloads with the server filename', () => {
  const named = { ...studio,
    original: { ...studio.original, download_filename: 'Preludio 3-originale-v1.wav' },
    mastered: { ...studio.mastered, download_filename: 'Preludio 3-master-v2.wav' },
  }
  const wrapper = mount(AudioWorkbench, { props: { csrf: 'token', trackId: 9, studio: named } })
  expect(wrapper.find('a[href="/api/catalog/media/1/download"]').attributes('download')).toBe('Preludio 3-originale-v1.wav')
  expect(wrapper.find('a[href="/api/catalog/media/2/download"]').attributes('download')).toBe('Preludio 3-master-v2.wav')
  wrapper.unmount()
})
