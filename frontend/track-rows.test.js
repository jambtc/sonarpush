import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { initTrackRows } from './track-rows.js'
import { savedTracks } from './offline.js'

function row(id, url) {
  const play = url
    ? `<button type="button" class="row-play" data-row-play data-play-url="${url}" data-play-title="Song ${id}" data-play-artist="Duo" data-label-play="Listen ${id}" data-label-pause="Pause ${id}"><svg><use href="/static/icons.svg#play"></use></svg></button>`
    : '<button type="button" class="row-play" disabled></button>'
  return `<li data-track-row="${id}">${play}<h2><a href="/brani/${id}" data-row-link>Song ${id}</a></h2><details class="row-menu"><summary>more</summary><button type="button">x</button></details></li>`
}

function page() {
  document.body.innerHTML = `<main id="homepage">
    <input type="search" data-list-search>
    <ol data-track-rows>${row(1, '/a.wav')}${row(2)}${row(3, '/c.wav')}</ol>
    <aside data-list-player hidden><button data-player-previous></button><button data-player-next></button><button data-player-repeat data-label-off="Off" data-label-one="Track" data-label-all="Playlist" data-label-all-list="List"><svg><use href="/static/icons.svg#repeat"></use></svg></button><strong data-list-player-title></strong><span data-list-player-artist></span><audio data-list-player-audio></audio></aside>
  </main>`
  return document.querySelector('#homepage')
}

function key(target, name) {
  const event = new KeyboardEvent('keydown', { key: name, bubbles: true, cancelable: true })
  target.dispatchEvent(event)
  return event
}

function repeatUntil(root, mode) {
  const button = root.querySelector('[data-player-repeat]')
  for (let i = 0; i < 3 && button.dataset.repeat !== mode; i += 1) button.click()
  expect(button.dataset.repeat).toBe(mode)
}

let api
beforeEach(() => {
  window.localStorage.clear()
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(function play() {
    Object.defineProperty(this, 'paused', { value: false, configurable: true })
    this.dispatchEvent(new Event('play'))
    return Promise.resolve()
  })
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(function pause() {
    Object.defineProperty(this, 'paused', { value: true, configurable: true })
    this.dispatchEvent(new Event('pause'))
  })
})
afterEach(() => { api?.destroy(); vi.restoreAllMocks() })

it('uses the queue audio for play, pause and seeking across tracks', () => {
  const root = page()
  const audio = root.querySelector('audio')
  audio.controls = true
  audio.insertAdjacentHTML('afterend', `<button data-player-toggle data-play="Play" data-pause="Pause"><svg><use/></svg></button>
    <input type="range" data-player-seek><span data-player-time></span><input type="range" data-player-volume>`)
  api = initTrackRows(root)
  const toggle = root.querySelector('[data-player-toggle]')
  const seek = root.querySelector('[data-player-seek]')
  root.querySelector('[data-row-play]').click()
  expect(audio.controls).toBe(false)
  expect(toggle.getAttribute('aria-label')).toBe('Pause')
  expect(toggle.querySelector('use').getAttribute('href')).toBe('/static/icons.svg#pause')
  toggle.click()
  expect(audio.paused).toBe(true)
  expect(toggle.getAttribute('aria-label')).toBe('Play')
  toggle.click()
  expect(audio.paused).toBe(false)
  const volume = root.querySelector('[data-player-volume]')
  volume.max = '1'
  volume.step = '0.01'
  volume.value = '0.5'
  volume.dispatchEvent(new Event('input'))
  expect(audio.volume).toBe(0.5)
  expect(seek.disabled).toBe(true)
  Object.defineProperty(audio, 'duration', { value: 125, configurable: true })
  audio.dispatchEvent(new Event('loadedmetadata'))
  seek.value = '64'
  seek.dispatchEvent(new Event('input'))
  expect(audio.currentTime).toBe(64)
  expect(seek.getAttribute('aria-valuetext')).toBe('1:04 / 2:05')
  root.querySelector('[data-player-next]').click()
  expect(audio.getAttribute('src')).toBe('/c.wav')
  expect(toggle.getAttribute('aria-label')).toBe('Pause')
})

describe('playlist from the bottom sheet (SIP-0088)', () => {
  function ask(tracks) {
    const request = new CustomEvent('sonarpush:play-queue', { cancelable: true, detail: { tracks } })
    window.dispatchEvent(request)
    return request
  }

  it('plays the playlist queue in the list player and moves along it', () => {
    const root = page()
    api = initTrackRows(root, window)
    const request = ask([
      { title: 'P1', artist: 'Duo', audio_url: '/p1.mp3' },
      { title: 'Muta', artist: 'Duo', audio_url: null },
      { title: 'P2', artist: 'Duo', audio_url: '/p2.mp3' },
    ])
    expect(request.defaultPrevented).toBe(true)
    const audio = root.querySelector('audio')
    expect(audio.getAttribute('src')).toBe('/p1.mp3')
    expect(root.querySelector('[data-list-player-title]').textContent).toBe('P1')
    root.querySelector('[data-player-next]').click()
    expect(audio.getAttribute('src')).toBe('/p2.mp3')
    expect(root.querySelector('[data-player-next]').disabled).toBe(true)
  })

  it('gives each playlist track its cover for the lock screen and the car', () => {
    const root = page()
    const metadata = []
    const mediaSession = { setActionHandler() {}, set metadata(value) { metadata.push(value) } }
    const win = Object.assign(Object.create(window), {
      navigator: { mediaSession },
      MediaMetadata: function MediaMetadata(data) { Object.assign(this, data) },
      addEventListener: window.addEventListener.bind(window),
    })
    api = initTrackRows(root, win)
    ask([
      { title: 'P1', audio_url: '/p1.mp3', artwork_url: '/api/tracks/1/artwork?thumbnail=1&v=1' },
      { title: 'P2', audio_url: '/p2.mp3', artwork_url: null },
    ])
    expect(metadata.at(-1).artwork).toEqual([{ src: '/api/tracks/1/artwork?thumbnail=1&v=1', sizes: '640x640', type: 'image/jpeg' }])
    root.querySelector('[data-player-next]').click()
    expect(metadata.at(-1).title).toBe('P2')
    expect(metadata.at(-1).artwork).toEqual([])
  })

  it('gives a track list row its cover too', () => {
    const root = page()
    const mediaSession = { setActionHandler() {}, metadata: null }
    const win = { navigator: { mediaSession }, MediaMetadata: function MediaMetadata(data) { Object.assign(this, data) } }
    api = initTrackRows(root, win)
    const button = root.querySelector('[data-track-row="1"] [data-row-play]')
    button.dataset.playArtwork = '/api/tracks/1/artwork?thumbnail=1&v=2'
    button.click()
    expect(mediaSession.metadata.artwork[0].src).toBe('/api/tracks/1/artwork?thumbnail=1&v=2')
  })

  it('replaces an earlier playlist queue instead of stacking them', () => {
    const root = page()
    api = initTrackRows(root, window)
    ask([{ title: 'A', audio_url: '/a.mp3' }])
    ask([{ title: 'B', audio_url: '/b.mp3' }])
    expect(root.querySelectorAll('[data-sheet-queue]')).toHaveLength(1)
    expect(root.querySelector('audio').getAttribute('src')).toBe('/b.mp3')
  })

  it('leaves a playlist without audio to the link', () => {
    const root = page()
    api = initTrackRows(root, window)
    expect(ask([{ title: 'Muta', audio_url: null }]).defaultPrevented).toBe(false)
    expect(root.querySelector('[data-list-player]').hidden).toBe(true)
  })
})

describe('track list rows', () => {
  it('moves between rows with the arrows and focuses search with slash', () => {
    const root = page()
    api = initTrackRows(root)
    key(document.body, 'ArrowDown')
    expect(document.activeElement.getAttribute('href')).toBe('/brani/1')
    key(document.activeElement, 'ArrowDown')
    expect(document.activeElement.getAttribute('href')).toBe('/brani/2')
    key(document.activeElement, 'ArrowUp')
    expect(document.activeElement.getAttribute('href')).toBe('/brani/1')
    const slash = key(document.activeElement, '/')
    expect(slash.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(root.querySelector('[data-list-search]'))
  })

  it('never acts while typing in a field', () => {
    const root = page()
    api = initTrackRows(root)
    const search = root.querySelector('[data-list-search]')
    search.focus()
    expect(key(search, '/').defaultPrevented).toBe(false)
    expect(key(search, 'ArrowDown').defaultPrevented).toBe(false)
    expect(document.activeElement).toBe(search)
  })

  it('plays the focused row with Space and shows the player with its metadata', () => {
    const root = page()
    const mediaSession = { metadata: null, playbackState: 'none' }
    const win = { navigator: { mediaSession }, MediaMetadata: function MediaMetadata(data) { Object.assign(this, data) } }
    api = initTrackRows(root, win)
    const link = root.querySelector('[href="/brani/1"]')
    link.focus()
    expect(key(link, ' ').defaultPrevented).toBe(true)
    const audio = root.querySelector('audio')
    expect(audio.getAttribute('src')).toBe('/a.wav')
    expect(root.querySelector('[data-list-player]').hidden).toBe(false)
    expect(root.querySelector('[data-list-player-title]').textContent).toBe('Song 1')
    expect(mediaSession.metadata).toMatchObject({ title: 'Song 1', artist: 'Duo' })
    const button = root.querySelector('[data-track-row="1"] [data-row-play]')
    expect(button.getAttribute('aria-pressed')).toBe('true')
    expect(button.getAttribute('aria-label')).toBe('Pause 1')
    expect(button.querySelector('use').getAttribute('href')).toContain('#pause')
    key(link, ' ')
    expect(audio.paused).toBe(true)
    expect(button.getAttribute('aria-label')).toBe('Listen 1')
  })

  it('does nothing with Space on a row without a master', () => {
    const root = page()
    api = initTrackRows(root)
    const link = root.querySelector('[href="/brani/2"]')
    link.focus()
    expect(key(link, ' ').defaultPrevented).toBe(false)
    expect(root.querySelector('audio').getAttribute('src')).toBeNull()
  })

  it('opens above a low trigger and repositions on resize', () => {
    const root = page()
    api = initTrackRows(root)
    const menu = root.querySelector('details')
    const panel = menu.querySelector('button')
    panel.className = 'row-menu-panel'
    Object.defineProperty(panel, 'scrollHeight', { value: 140 })
    menu.getBoundingClientRect = () => ({ top: window.innerHeight - 100, bottom: window.innerHeight - 56 })
    menu.open = true
    menu.dispatchEvent(new Event('toggle'))
    expect(menu.classList.contains('opens-up')).toBe(true)
    menu.getBoundingClientRect = () => ({ top: 50, bottom: 94 })
    window.dispatchEvent(new Event('resize'))
    expect(menu.classList.contains('opens-up')).toBe(false)
  })

  it('closes the row menu with a click elsewhere or Escape', () => {
    const root = page()
    api = initTrackRows(root)
    const menu = root.querySelector('[data-track-row="1"] details')
    menu.open = true
    document.body.click()
    expect(menu.open).toBe(false)
    menu.open = true
    menu.querySelector('button').click()
    expect(menu.open).toBe(true)
    key(menu.querySelector('button'), 'Escape')
    expect(menu.open).toBe(false)
    expect(document.activeElement).toBe(menu.querySelector('summary'))
  })

  it('goes on to the next track with a master and stops after the last', () => {
    const root = page()
    api = initTrackRows(root)
    root.querySelector('[data-track-row="1"] [data-row-play]').click()
    const audio = root.querySelector('audio')
    audio.dispatchEvent(new Event('ended'))
    expect(audio.getAttribute('src')).toBe('/c.wav')
    const calls = HTMLMediaElement.prototype.play.mock.calls.length
    audio.dispatchEvent(new Event('ended'))
    expect(HTMLMediaElement.prototype.play.mock.calls.length).toBe(calls)
  })
})

it('submits the current filters when changing sort even on an empty page', () => {
  document.body.innerHTML = '<div id="homepage"><form><select name="ordina"></select></form></div>'
  const root = document.querySelector('#homepage')
  const submit = vi.spyOn(root.querySelector('form'), 'requestSubmit').mockImplementation(() => {})
  initTrackRows(root)
  root.querySelector('select').dispatchEvent(new Event('change'))
  expect(submit).toHaveBeenCalledOnce()
})

it('controls a single playlist with native buttons and lock-screen actions', () => {
  const root = page()
  root.id = 'collections-workspace'
  root.querySelector('ol').setAttribute('data-play-queue', '')
  root.insertAdjacentHTML('beforeend', `<ol data-play-queue>${row(4, '/other.wav')}</ol>`)
  const actions = {}
  const mediaSession = { setActionHandler(name, handler) { actions[name] = handler } }
  const audioSession = {}
  api = initTrackRows(root, { navigator: { mediaSession, audioSession } })
  const audio = root.querySelector('audio')
  repeatUntil(root, 'all')
  root.querySelector('[data-row-play]').click()
  expect(root.querySelector('[data-list-player]').hidden).toBe(false)
  expect(root.querySelector('[data-row-play] use').getAttribute('href')).toContain('#pause')
  expect(root.querySelector('[data-row-play]').getAttribute('aria-label')).toBe('Pause 1')
  expect(audioSession.type).toBe('playback')
  actions.previoustrack()
  expect(audio.getAttribute('src')).toBe('/c.wav')
  actions.nexttrack()
  expect(audio.getAttribute('src')).toBe('/a.wav')
  root.querySelector('[data-player-next]').click()
  expect(audio.getAttribute('src')).toBe('/c.wav')
  audio.dispatchEvent(new Event('ended'))
  expect(audio.getAttribute('src')).toBe('/a.wav')
  actions.pause()
  expect(audio.paused).toBe(true)
  actions.play()
  expect(audio.paused).toBe(false)
  api.destroy()
  expect(actions.nexttrack).toBeNull()
})

it('advances from the last time update in the background without waiting for ended', () => {
  const root = page()
  api = initTrackRows(root)
  const audio = root.querySelector('audio')
  root.querySelector('[data-row-play]').click()
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
  Object.defineProperty(audio, 'duration', { value: 120 })
  audio.currentTime = 120
  audio.dispatchEvent(new Event('timeupdate'))
  audio.dispatchEvent(new Event('ended'))
  expect(audio.getAttribute('src')).toBe('/c.wav')
  expect(root.querySelector('[data-player-next]').disabled).toBe(true)
  // A new source starts at zero in the browser; jsdom keeps the old time.
  audio.currentTime = 0
  root.querySelector('[data-player-previous]').click()
  expect(audio.getAttribute('src')).toBe('/a.wav')
})

function backgroundPlayer(collections = false, repeat = 'off') {
  const root = page()
  if (collections) {
    root.id = 'collections-workspace'
    root.querySelector('ol').setAttribute('data-play-queue', '')
  }
  const actions = {}
  const mediaSession = { setActionHandler(name, handler) { actions[name] = handler } }
  const visibility = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
  api = initTrackRows(root, { navigator: { standalone: true, mediaSession } })
  const audio = root.querySelector('audio')
  Object.defineProperty(audio, 'duration', { value: 120 })
  repeatUntil(root, repeat)
  root.querySelector('[data-row-play]').click()
  function tick(position) {
    audio.currentTime = position
    audio.dispatchEvent(new Event('timeupdate'))
  }
  function hide(hidden) {
    visibility.mockReturnValue(hidden)
    document.dispatchEvent(new Event('visibilitychange'))
  }
  return { audio, tick, hide, actions }
}

it('keeps installed iOS playback active through the last sample and advances only on wrap', () => {
  const { audio, tick, hide } = backgroundPlayer()
  expect(audio.loop).toBe(false)
  hide(true)
  expect(audio.loop).toBe(true)
  tick(119.98)
  tick(120)
  expect(audio.getAttribute('src')).toBe('/a.wav')
  tick(0.1)
  expect(audio.getAttribute('src')).toBe('/c.wav')
  expect(audio.loop).toBe(false)
  expect(audio.play).toHaveBeenCalledTimes(2)
})

it('preserves the playlist boundary and disables looping on pause or return to foreground', () => {
  const { audio, tick, hide, actions } = backgroundPlayer(true, 'all')
  hide(true)
  actions.nexttrack()
  tick(119.9)
  tick(0)
  expect(audio.getAttribute('src')).toBe('/a.wav')
  expect(audio.loop).toBe(true)
  actions.pause()
  expect(audio.loop).toBe(false)
  actions.play()
  expect(audio.loop).toBe(true)
  hide(false)
  expect(audio.loop).toBe(false)
  hide(true)
  api.destroy()
  expect(audio.loop).toBe(false)
})

it('does not interpret a lock-screen seek or manual track change as a loop', () => {
  const { audio, tick, hide, actions } = backgroundPlayer(true)
  hide(true)
  tick(119.9)
  actions.seekto({ seekTime: 0 })
  tick(0)
  expect(audio.getAttribute('src')).toBe('/a.wav')
  tick(119.9)
  actions.nexttrack()
  tick(0)
  expect(audio.getAttribute('src')).toBe('/c.wav')
})

describe('tracks saved on the phone (SIP-0094)', () => {
  afterEach(() => savedTracks.clear())

  it('plays a saved track from the phone and falls back to the server', () => {
    const root = page()
    savedTracks.add('1')
    api = initTrackRows(root, { navigator: { serviceWorker: { controller: {} } } })
    const audio = root.querySelector('audio')
    root.querySelector('[data-track-row="1"] [data-row-play]').click()
    expect(audio.getAttribute('src')).toBe('/__offline__/audio/1')
    audio.dispatchEvent(new Event('error'))
    expect(audio.getAttribute('src')).toBe('/a.wav')
    // Not saved: straight from the server.
    root.querySelector('[data-track-row="3"] [data-row-play]').click()
    expect(audio.getAttribute('src')).toBe('/c.wav')
  })

  it('uses the server when no service worker controls the page', () => {
    const root = page()
    savedTracks.add('1')
    api = initTrackRows(root, { navigator: {} })
    root.querySelector('[data-track-row="1"] [data-row-play]').click()
    expect(root.querySelector('audio').getAttribute('src')).toBe('/a.wav')
  })
})

describe('previous and repeat', () => {
  function playing() {
    const root = page()
    const actions = {}
    const mediaSession = { setActionHandler(name, handler) { actions[name] = handler } }
    api = initTrackRows(root, { navigator: { mediaSession }, localStorage: window.localStorage })
    const audio = root.querySelector('audio')
    Object.defineProperty(audio, 'duration', { value: 120, configurable: true })
    return { root, audio, actions }
  }

  it('goes to the track before only near the start, otherwise restarts', () => {
    const { root, audio, actions } = playing()
    root.querySelector('[data-track-row="3"] [data-row-play]').click()
    audio.currentTime = 1
    root.querySelector('[data-player-previous]').click()
    expect(audio.getAttribute('src')).toBe('/a.wav')
    root.querySelector('[data-track-row="3"] [data-row-play]').click()
    audio.currentTime = 40
    actions.previoustrack()
    expect(audio.getAttribute('src')).toBe('/c.wav')
    expect(audio.currentTime).toBe(0)
  })

  it('restarts the first track instead of doing nothing', () => {
    const { root, audio } = playing()
    root.querySelector('[data-row-play]').click()
    audio.currentTime = 1
    const previous = root.querySelector('[data-player-previous]')
    expect(previous.disabled).toBe(false)
    previous.click()
    expect(audio.getAttribute('src')).toBe('/a.wav')
    expect(audio.currentTime).toBe(0)
  })

  it('cycles off, repeat track, repeat all with its icon and label', () => {
    const { root } = playing()
    const button = root.querySelector('[data-player-repeat]')
    expect(button.dataset.repeat).toBe('off')
    expect(button.getAttribute('aria-pressed')).toBe('false')
    expect(button.getAttribute('aria-label')).toBe('Off')
    button.click()
    expect(button.dataset.repeat).toBe('one')
    expect(button.getAttribute('aria-label')).toBe('Track')
    expect(button.querySelector('use').getAttribute('href')).toContain('#repeat-one')
    button.click()
    expect(button.dataset.repeat).toBe('all')
    expect(button.getAttribute('aria-pressed')).toBe('true')
    // On the track list, repeat all repeats the list.
    expect(button.getAttribute('aria-label')).toBe('List')
    expect(button.querySelector('use').getAttribute('href')).toContain('#repeat')
    button.click()
    expect(button.dataset.repeat).toBe('off')
  })

  it('repeats the track with the native loop and never moves on', () => {
    const { root, audio } = playing()
    repeatUntil(root, 'one')
    root.querySelector('[data-row-play]').click()
    expect(audio.loop).toBe(true)
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
    audio.currentTime = 119.9
    audio.dispatchEvent(new Event('timeupdate'))
    audio.currentTime = 0
    audio.dispatchEvent(new Event('timeupdate'))
    expect(audio.getAttribute('src')).toBe('/a.wav')
  })

  it('repeats all by going from the last track back to the first', () => {
    const { root, audio } = playing()
    repeatUntil(root, 'all')
    root.querySelector('[data-track-row="3"] [data-row-play]').click()
    expect(root.querySelector('[data-player-next]').disabled).toBe(false)
    audio.dispatchEvent(new Event('ended'))
    expect(audio.getAttribute('src')).toBe('/a.wav')
  })

  it('stops after the last track of a playlist when repeat is off', () => {
    const root = page()
    root.id = 'collections-workspace'
    root.querySelector('ol').setAttribute('data-play-queue', '')
    api = initTrackRows(root, { navigator: {} })
    root.querySelector('[data-track-row="3"] [data-row-play]').click()
    const audio = root.querySelector('audio')
    const calls = HTMLMediaElement.prototype.play.mock.calls.length
    audio.dispatchEvent(new Event('ended'))
    expect(HTMLMediaElement.prototype.play.mock.calls.length).toBe(calls)
    expect(root.querySelector('[data-player-repeat]').getAttribute('aria-label')).toBe('Off')
  })

  it('remembers the choice for the next page', () => {
    const first = playing()
    repeatUntil(first.root, 'one')
    api.destroy()
    const { root } = playing()
    expect(root.querySelector('[data-player-repeat]').dataset.repeat).toBe('one')
  })
})
