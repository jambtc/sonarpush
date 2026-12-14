import { readFileSync } from 'node:fs'
import { beforeEach, afterEach, expect, test, vi } from 'vitest'
const source = readFileSync('app/static/catalog.js', 'utf8')
const body = source.split('  // SIP-0073: extract and frame')[1].split('  const youtubeForm =')[0]
const init = new Function('action', 'api', 'location', 'show', '// extract and frame' + body)
let form, video, api, location
beforeEach(() => {
  document.body.innerHTML = '<details open><form data-canvas-adapt="9" data-duration="20"><input name="start" type="range" min="0" max="14" step=".1" value="0"><select name="duration"><option value="3">3</option><option value="6" selected>6</option><option value="8">8</option></select><select name="mode"><option value="crop">Crop</option><option value="contain">Contain</option></select><input name="focal_x" type="range" min="0" max="1" step=".01" value=".5"><input name="focal_y" type="range" min="0" max="1" step=".01" value=".5"><output data-adapt-start></output><video data-adapt-preview></video><button type="button" data-adapt-play>Anteprima</button><button type="submit">Genera</button></form></details>'
  form = document.querySelector('form'); video = document.querySelector('video')
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {})
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {})
  api = vi.fn(async () => ({ id: 2 })); location = { hash: '', reload: vi.fn() }
  const action = (form, submit) => form.addEventListener('submit', event => { event.preventDefault(); submit() })
  init(action, api, location, vi.fn())
})
afterEach(async () => {
  vi.useRealTimers()
  document.querySelectorAll('details').forEach(details => { details.open = false })
  await new Promise(resolve => setTimeout(resolve, 0))
  vi.restoreAllMocks()
})
test('changing duration clamps extract and updates framing without navigation', () => {
  form.elements.start.value = '14'
  form.elements.duration.value = '8'; form.dispatchEvent(new Event('change'))
  expect(form.elements.start.max).toBe('12'); expect(form.elements.start.value).toBe('12')
  form.elements.mode.value = 'contain'; form.elements.focal_x.value = '.2'; form.dispatchEvent(new Event('input'))
  expect(video.style.objectFit).toBe('contain'); expect(video.style.objectPosition).toBe('50% 50%')
  expect(form.elements.focal_x.disabled).toBe(true)
  form.elements.mode.value = 'crop'; form.dispatchEvent(new Event('change'))
  expect(video.style.objectPosition).toBe('20% 50%')
  expect(location.reload).not.toHaveBeenCalled()
})
test('preview stops at end of selected extract', async () => {
  vi.useFakeTimers()
  form.elements.start.value = '4'; form.dispatchEvent(new Event('input'))
  form.querySelector('[data-adapt-play]').click()
  await Promise.resolve()
  expect(video.currentTime).toBe(4)
  await vi.advanceTimersByTimeAsync(6000)
  expect(video.pause).toHaveBeenCalled()
})
test('generation sends recipe and retains video files section', async () => {
  form.dispatchEvent(new Event('submit', { cancelable: true }))
  await Promise.resolve(); await Promise.resolve()
  expect(api).toHaveBeenCalledWith('/api/catalog/media/9/adapt-canvas', { start: 0, duration: 6, mode: 'crop', focal_x: .5, focal_y: .5 })
  expect(location.hash).toBe('video-files'); expect(location.reload).toHaveBeenCalledOnce()
})

test('metadata arriving after Play does not cancel the first preview', async () => {
  form.querySelector('[data-adapt-play]').click()
  await Promise.resolve()
  video.pause.mockClear()
  video.dispatchEvent(new Event('loadedmetadata'))
  expect(video.pause).not.toHaveBeenCalled()
  video.currentTime = 6; video.dispatchEvent(new Event('timeupdate'))
})
