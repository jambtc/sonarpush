import { readFileSync } from 'node:fs'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'

const source = readFileSync('app/static/catalog.js', 'utf8')
const body = '  const youtubeForm =' + source.split('  const youtubeForm =')[1].split('  const promoForm =')[0]
const init = new Function('api', 'location', 'history', 'track', 'dirtyForms', body)
let api, location, history, form, selectors, context, dirtyForms
beforeEach(() => {
  document.body.innerHTML = `<form data-youtube-form data-artist="Artista" data-title="Titolo">
    <select data-youtube-image="1" data-image-url="/1"><option value="">Non usare</option><option value="central" selected>Centrale</option><option value="background">Sfondo</option></select>
    <select data-youtube-image="2" data-image-url="/2"><option value="">Non usare</option><option value="central">Centrale</option><option value="background" selected>Sfondo</option></select>
    <input type="color" name="color" value="#aabbcc"><input name="overlay_title" value="Titolo"><input type="range" name="background_blur" min="0" max="60" value="28"><output data-youtube-blur-value>28</output>
    <canvas data-youtube-preview></canvas><button type="submit" data-youtube-generate data-ready="true">Genera</button>
    <audio data-youtube-audio></audio><button type="button" data-youtube-play>Ascolta</button><span data-youtube-play-status></span><input type="range" min="0" max="15" step="0.01" value="0" data-youtube-seek><button type="button" data-youtube-mute aria-pressed="false"></button><p data-youtube-message></p><div data-youtube-pending hidden><strong data-youtube-start-timer>00:00</strong></div></form>`
  context = Object.fromEntries(['fillRect', 'save', 'restore', 'drawImage', 'strokeRect', 'fillText'].map(name => [name, vi.fn()]))
  context.measureText = vi.fn(() => ({ width: 120 }))
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {})
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
  vi.stubGlobal('requestAnimationFrame', vi.fn(() => 1)); vi.stubGlobal('cancelAnimationFrame', vi.fn())
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(context)
  vi.stubGlobal('Image', class { width = 1000; height = 500; set src(url) { this.url = url; queueMicrotask(() => this.onload()) } })
  api = vi.fn(async () => ({ id: 3 }))
  location = { href: 'https://example.test/brani/9?release_id=4#video-youtube', reload: vi.fn() }
  history = { replaceState: vi.fn() }
  form = document.querySelector('form')
  selectors = [...form.querySelectorAll('select')]
  dirtyForms = new Set([form])
  init(api, location, history, 9, dirtyForms)
})
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers() })
const flush = () => new Promise(resolve => setTimeout(resolve, 0))

test('preview draws both selected images and title with chosen color', async () => {
  await flush()
  expect(context.drawImage).toHaveBeenCalledTimes(3)
  expect(context.fillText).toHaveBeenCalledWith('Titolo', 960, 840)
  expect(context.fillStyle).toBe('#aabbcc')
})
test('each image role is unique and missing central image disables generation', () => {
  selectors[0].value = 'background'
  selectors[0].dispatchEvent(new Event('change'))
  expect(selectors[1].value).toBe('')
  expect(form.querySelector('button').disabled).toBe(true)
  expect(api).not.toHaveBeenCalled()
})
test('selection updates preview locally without navigation', async () => {
  selectors[1].value = 'central'
  selectors[1].dispatchEvent(new Event('change'))
  await flush()
  expect(selectors[0].value).toBe('')
  expect(location.reload).not.toHaveBeenCalled()
  expect(api).not.toHaveBeenCalled()
})
test('submission sends both images, title choice and color, retaining section', async () => {
  form.elements.overlay_title.value = ''
  form.dispatchEvent(new Event('submit', { cancelable: true }))
  expect(form.querySelector('[data-youtube-pending]').hidden).toBe(false)
  expect(form.querySelector('button').disabled).toBe(true)
  await flush()
  expect(api).toHaveBeenCalledWith('/api/catalog/tracks/9/youtube-video', { image_id: 1, sequence: 'single', background_image_id: 2, canvas_id: null, final_image_id: null, color: '#aabbcc', title: '', background_blur: 28 })
  const url = history.replaceState.mock.calls[0][2]
  expect(url.hash).toBe('#video-youtube')
  expect(url.searchParams.get('release_id')).toBe('4')
  expect(location.reload).toHaveBeenCalledOnce()
  expect(dirtyForms.has(form)).toBe(false)
})
test('request error remains in section and enables retry', async () => {
  api.mockRejectedValue(new Error('Master non disponibile'))
  form.dispatchEvent(new Event('submit', { cancelable: true }))
  await flush()
  expect(form.querySelector('[data-youtube-message]').textContent).toBe('Master non disponibile')
  expect(form.querySelector('button').disabled).toBe(false)
  expect(form.elements.color.disabled).toBe(false)
  expect(location.reload).not.toHaveBeenCalled()
})

test('editing and clearing title updates the graphical preview', async () => {
  await flush()
  context.fillText.mockClear()
  form.elements.overlay_title.value = 'Titolo diverso'
  form.elements.overlay_title.dispatchEvent(new Event('input'))
  await flush()
  expect(context.fillText).toHaveBeenCalledWith('Titolo diverso', 960, 840)
  context.fillText.mockClear()
  form.elements.overlay_title.value = ''
  form.elements.overlay_title.dispatchEvent(new Event('input'))
  await flush()
  expect(context.fillText).not.toHaveBeenCalledWith(expect.any(String), 960, 840)
})

test('live audio preview supports pause, seek and mute and stops at fifteen seconds', async () => {
  await flush()
  vi.useFakeTimers()
  const audio = form.querySelector('audio')
  const play = form.querySelector('[data-youtube-play]')
  const pause = vi.spyOn(audio, 'pause').mockImplementation(() => {})
  vi.spyOn(audio, 'play').mockResolvedValue()
  let frame
  vi.stubGlobal('requestAnimationFrame', vi.fn(callback => { frame = callback; return 1 }))
  vi.stubGlobal('cancelAnimationFrame', vi.fn())
  const analyser = { fftSize: 2048, connect: vi.fn(), getByteFrequencyData: vi.fn(values => values.fill(100)), getByteTimeDomainData: vi.fn(values => values.fill(150)) }
  vi.stubGlobal('AudioContext', class { destination = {}; resume = vi.fn(async () => {}); close = vi.fn(); createAnalyser() { return analyser }; createMediaElementSource() { return { connect: vi.fn() } } })
  audio.currentTime = 8
  play.click()
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve()
  expect(audio.currentTime).toBe(0)
  expect(analyser.getByteFrequencyData).toHaveBeenCalled()
  expect(play.getAttribute('aria-label')).toBe('Pausa anteprima')
  const seek = form.querySelector('[data-youtube-seek]')
  seek.value = '4'; seek.dispatchEvent(new Event('input'))
  expect(audio.currentTime).toBe(4)
  play.click()
  expect(play.getAttribute('aria-pressed')).toBe('false')
  seek.value = '6'; seek.dispatchEvent(new Event('input'))
  play.click()
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve()
  expect(audio.currentTime).toBe(6)
  form.querySelector('[data-youtube-mute]').click()
  expect(audio.muted).toBe(true)
  audio.currentTime = 10; frame()
  expect(form.querySelector('[data-youtube-play-status]').textContent).toBe('0:10 / 0:15')
  audio.currentTime = 15; audio.dispatchEvent(new Event('timeupdate'))
  expect(seek.value).toBe('0')
  expect(pause).toHaveBeenCalled()
  expect(play.getAttribute('aria-label')).toBe('Ascolta anteprima')
  expect(cancelAnimationFrame).toHaveBeenCalled()
  vi.useRealTimers()
})

test('blur slider updates preview immediately and disables without background', async () => {
  const slider = form.elements.background_blur
  slider.value = '60'
  slider.dispatchEvent(new Event('input'))
  await flush()
  expect(context.filter).toBe('blur(60px) brightness(30%)')
  expect(form.querySelector('[data-youtube-blur-value]').textContent).toBe('60')
  selectors[1].value = ''
  selectors[1].dispatchEvent(new Event('change'))
  expect(slider.disabled).toBe(true)
})


test('optional canvas and final image are sent without changing image-only mode', async () => {
  const canvasChoice = document.createElement('select')
  canvasChoice.dataset.youtubeImage = '3'
  canvasChoice.innerHTML = '<option value="canvas" selected>Canvas</option>'
  const finalChoice = document.createElement('select')
  finalChoice.dataset.youtubeImage = '4'
  finalChoice.innerHTML = '<option value="final" selected>Finale</option>'
  form.append(canvasChoice, finalChoice)
  // Choices are captured at initialization, as with server-rendered media.
  document.body.innerHTML = form.outerHTML
  form = document.querySelector('form')
  init(api, location, history, 9, dirtyForms)
  form.dispatchEvent(new Event('submit', { cancelable: true }))
  await flush()
  expect(api).toHaveBeenCalledWith('/api/catalog/tracks/9/youtube-video', expect.objectContaining({ canvas_id: 3, final_image_id: 4 }))
})


test('final scene previews selected final image instead of initial image', async () => {
  await flush()
  const finalChoice = document.createElement('select')
  finalChoice.dataset.youtubeImage = '4'; finalChoice.dataset.imageUrl = '/4'
  finalChoice.innerHTML = '<option value="final" selected>Finale</option>'
  const scenes = document.createElement('select'); scenes.dataset.youtubeScene = ''
  scenes.innerHTML = '<option value="intro">Inizio</option><option value="canvas">Canvas</option><option value="outro" selected>Finale</option>'
  form.append(finalChoice, scenes)
  document.body.innerHTML = form.outerHTML
  init(api, location, history, 9, dirtyForms)
  await flush()
  expect(context.drawImage.mock.calls.some(([image]) => image.url === '/4')).toBe(true)
})

test('final audio preview seeks to last ten seconds and stops at song end', async () => {
  await flush()
  const scenes = document.createElement('select'); scenes.dataset.youtubeScene = ''
  scenes.innerHTML = '<option value="intro">Inizio</option><option value="canvas">Canvas</option><option value="outro" selected>Finale</option>'
  form.append(scenes)
  document.body.innerHTML = form.outerHTML
  form = document.querySelector('form')
  const audio = form.querySelector('audio')
  Object.defineProperty(audio, 'duration', { value: 120 })
  vi.spyOn(audio, 'play').mockResolvedValue()
  vi.stubGlobal('requestAnimationFrame', vi.fn(() => 1))
  vi.stubGlobal('cancelAnimationFrame', vi.fn())
  const analyser = { connect: vi.fn(), getByteFrequencyData: vi.fn(), getByteTimeDomainData: vi.fn() }
  vi.stubGlobal('AudioContext', class { destination = {}; resume = vi.fn(async () => {}); close = vi.fn(); createAnalyser() { return analyser }; createMediaElementSource() { return { connect: vi.fn() } } })
  init(api, location, history, 9, dirtyForms)
  await flush()
  form.querySelector('[data-youtube-play]').click()
  await flush()
  expect(form.querySelector('[data-youtube-seek]').max).toBe('10')
  expect(audio.currentTime).toBe(110)
  audio.currentTime = 120
  audio.dispatchEvent(new Event('timeupdate'))
  expect(form.querySelector('[data-youtube-play]').getAttribute('aria-label')).toBe('Ascolta anteprima')
})


test('canvas scene previews muted loop and starts audio from second fifteen', async () => {
  await flush()
  const canvasChoice = document.createElement('select')
  canvasChoice.dataset.youtubeImage = '3'; canvasChoice.dataset.videoUrl = '/canvas'
  canvasChoice.innerHTML = '<option value="canvas" selected>Canvas</option>'
  const scenes = document.createElement('select'); scenes.dataset.youtubeScene = ''
  scenes.innerHTML = '<option value="intro">Inizio</option><option value="canvas">Canvas</option><option value="outro">Finale</option>'
  form.append(canvasChoice, scenes)
  document.body.innerHTML = form.outerHTML
  form = document.querySelector('form')
  let clip
  const create = document.createElement.bind(document)
  vi.spyOn(document, 'createElement').mockImplementation(tag => {
    const element = create(tag)
    if (tag === 'video') {
      clip = element
      Object.defineProperties(clip, { readyState: { value: 2 }, videoWidth: { value: 720 }, videoHeight: { value: 1280 } })
    }
    return element
  })
  const audio = form.querySelector('audio')
  Object.defineProperty(audio, 'duration', { value: 120 })
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
  vi.stubGlobal('requestAnimationFrame', vi.fn(() => 1)); vi.stubGlobal('cancelAnimationFrame', vi.fn())
  const analyser = { connect: vi.fn(), getByteFrequencyData: vi.fn(), getByteTimeDomainData: vi.fn() }
  vi.stubGlobal('AudioContext', class { destination = {}; resume = vi.fn(async () => {}); close = vi.fn(); createAnalyser() { return analyser }; createMediaElementSource() { return { connect: vi.fn() } } })
  init(api, location, history, 9, dirtyForms)
  const picker = form.querySelector('[data-youtube-scene]')
  picker.value = 'canvas'; picker.dispatchEvent(new Event('change'))
  clip.dispatchEvent(new Event('loadeddata'))
  await flush()
  expect(clip.muted).toBe(true); expect(clip.loop).toBe(true)
  expect(context.drawImage.mock.calls.some(([image]) => image === clip)).toBe(true)
  form.querySelector('[data-youtube-play]').click()
  await flush()
  expect(audio.currentTime).toBe(15)
  const seek = form.querySelector('[data-youtube-seek]')
  seek.value = '7'; seek.dispatchEvent(new Event('input'))
  expect(audio.currentTime).toBe(22)
  picker.value = 'intro'; picker.dispatchEvent(new Event('change'))
  expect(form.querySelector('[data-youtube-play]').getAttribute('aria-label')).toBe('Ascolta anteprima')
})


function addSequenceForm(mode, initial = 'central') {
  const source = form.querySelector('[data-youtube-image="1"]'); source.value = initial
  source.insertAdjacentHTML('beforeend', '<option value="final">Finale</option>')
  const clip = document.createElement('select')
  clip.dataset.youtubeImage = '3'; clip.dataset.videoUrl = '/canvas'; clip.dataset.posterUrl = '/poster'; clip.dataset.videoWidth = '720'; clip.dataset.videoHeight = '1280'
  clip.innerHTML = '<option value="">Non usare</option><option value="canvas" selected>Canvas</option>'
  const modes = document.createElement('select'); modes.name = 'sequence'
  modes.innerHTML = ['single', 'image_canvas', 'canvas_image', 'image_canvas_image'].map(value => `<option value="${value}" ${value === mode ? 'selected' : ''}>${value}</option>`).join('')
  const scenes = document.createElement('select'); scenes.dataset.youtubeScene = ''
  scenes.innerHTML = '<option value="intro">Inizio</option><option value="canvas">Canvas</option><option value="outro">Finale</option>'
  form.append(clip, modes, scenes)
  document.body.innerHTML = form.outerHTML; form = document.querySelector('form')
  init(api, location, history, 9, dirtyForms)
}

test('single canvas enables generation without initial image and previews tight portrait', async () => {
  addSequenceForm('single')
  await flush()
  expect(form.querySelector('[data-youtube-image="1"]').value).toBe('')
  expect(form.querySelector('[data-youtube-generate]').disabled).toBe(false)
  expect(form.querySelector('[data-youtube-scene]').value).toBe('canvas')
  expect(form.querySelector('[data-youtube-scene]').selectedOptions[0].textContent).toContain('tutto il brano')
  expect(context.strokeRect).toHaveBeenCalledWith(757, 108, 406, 704)
  form.dispatchEvent(new Event('submit', { cancelable: true })); await flush()
  expect(api).toHaveBeenCalledWith('/api/catalog/tracks/9/youtube-video', expect.objectContaining({ sequence: 'single', image_id: null, canvas_id: 3 }))
})

test.each(['image_canvas', 'canvas_image', 'image_canvas_image'])('sequence %s keeps background optional and sends selected roles', async mode => {
  addSequenceForm(mode)
  await flush()
  expect(form.querySelector('[data-youtube-generate]').disabled).toBe(false)
  const backdrop = form.querySelector('[data-youtube-image="2"]')
  backdrop.value = ''; backdrop.dispatchEvent(new Event('change'))
  form.dispatchEvent(new Event('submit', { cancelable: true })); await flush()
  expect(api).toHaveBeenCalledWith('/api/catalog/tracks/9/youtube-video', expect.objectContaining({ sequence: mode, background_image_id: null, canvas_id: 3, image_id: mode === 'canvas_image' ? null : 1, final_image_id: mode === 'canvas_image' ? 1 : null }))
})


test('canvas poster stays inside portrait and disappears when live frame is ready', async () => {
  addSequenceForm('single')
  await flush()
  const posterCalls = context.drawImage.mock.calls.filter(([image]) => image.url === '/poster')
  expect(posterCalls.length).toBeGreaterThan(0)
  for (const call of posterCalls) expect(call.slice(-4)).toEqual([769, 120, 382, 680])
  const clip = [...form.querySelectorAll('video')].at(-1)
  Object.defineProperties(clip, { readyState: { value: 2 }, videoWidth: { value: 720 }, videoHeight: { value: 1280 } })
  context.drawImage.mockClear()
  clip.dispatchEvent(new Event('loadeddata'))
  expect(context.drawImage).toHaveBeenCalledWith(clip, 769, 120, 382, 680)
  expect(context.drawImage.mock.calls.some(([image]) => image.url === '/poster')).toBe(false)
})
