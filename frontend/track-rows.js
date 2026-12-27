// Track list rows: keyboard shortcuts and the list player (SIP-0084).
import { offlineSource } from './offline.js'

const EDITABLE = 'input, textarea, select, [contenteditable=""], [contenteditable="true"]'

function typing(target) {
  return Boolean(target?.closest?.(EDITABLE))
}

export function clock(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return '–:––'
  return Math.floor(seconds / 60) + ':' + String(Math.floor(seconds % 60)).padStart(2, '0')
}

function setIcon(button, name) {
  const use = button.querySelector('use')
  if (use) use.setAttribute('href', `/static/icons.svg#${name}`)
}

// Previous restarts the track once it has played this long (seconds).
export const RESTART_AFTER = 3
// One button, three states in sequence: off, repeat track, repeat all.
export const REPEAT_MODES = ['off', 'one', 'all']
const REPEAT_KEY = 'sonarpush.repeat'

function storedRepeat(win) {
  try {
    const saved = win.localStorage?.getItem(REPEAT_KEY)
    return REPEAT_MODES.includes(saved) ? saved : 'off'
  } catch { return 'off' }
}

export function initTrackRows(root, win = window) {
  if (!root) return null
  const sort = root.querySelector('select[name="ordina"]')
  sort?.addEventListener('change', () => sort.form.requestSubmit())
  const collections = root.id === 'collections-workspace'
  const list = collections ? root : root.querySelector('[data-track-rows]')
  if (!list) return null
  const doc = root.ownerDocument
  const rows = () => [...list.querySelectorAll('[data-track-row]')]
  // A playlist started from the bottom sheet brings its own queue (SIP-0088).
  const playable = () => {
    const queue = current?.closest('[data-play-queue]') || (collections ? null : list)
    return queue ? [...queue.querySelectorAll('[data-play-url]:not([disabled])')] : []
  }
  const bar = root.querySelector('[data-list-player]')
  const audio = root.querySelector('[data-list-player-audio]')
  const titleOut = root.querySelector('[data-list-player-title]')
  const artistOut = root.querySelector('[data-list-player-artist]')
  if (!audio) return null
  let current = null
  let playingLocal = false
  let advancedAtBoundary = false
  const previous = bar.querySelector('[data-player-previous]')
  const next = bar.querySelector('[data-player-next]')
  const playButton = bar.querySelector('[data-player-toggle]')
  const repeatButton = bar.querySelector('[data-player-repeat]')
  let repeat = storedRepeat(win)
  const nav = win.navigator
  const mediaSession = nav?.mediaSession
  const iosApp = nav?.standalone === true || (
    (/iPhone|iPad|iPod/i.test(nav?.userAgent) || (nav?.platform === 'MacIntel' && nav.maxTouchPoints > 1))
    && win.matchMedia?.('(display-mode: standalone)').matches
  )
  let lastPosition = 0
  const controller = new AbortController()
  const options = { signal: controller.signal }

  function neighbor(delta) {
    const buttons = playable()
    const index = buttons.indexOf(current)
    if (index < 0) return null
    // Off stops at either end; repeat track and repeat all wrap around.
    return buttons[repeat === 'off' ? index + delta : (index + delta + buttons.length) % buttons.length]
  }

  // In an installed iOS app WebKit can suspend playback between sources.
  // Keep the native player running across the boundary, never cut the tail.
  function syncLoop() {
    // Repeat track is the native loop: it keeps going in the background too.
    if (repeat === 'one') { audio.loop = true; return }
    if (!iosApp) { audio.loop = false; return }
    audio.loop = doc.hidden && !audio.paused && Boolean(neighbor(1))
  }

  // Near the start, previous goes to the track before; later, back to the start.
  function back() {
    if (!current) return
    const target = audio.currentTime >= RESTART_AFTER ? null : neighbor(-1)
    if (target) { start(target); return }
    lastPosition = 0
    audio.currentTime = 0
    if (audio.paused) resume()
  }

  function paintRepeat() {
    if (!repeatButton) return
    const playlist = collections || Boolean(current?.closest('[data-sheet-queue]'))
    const label = repeat === 'all' && !playlist ? 'allList' : repeat
    repeatButton.dataset.repeat = repeat
    repeatButton.setAttribute('aria-pressed', String(repeat !== 'off'))
    const text = repeatButton.dataset[`label${label[0].toUpperCase()}${label.slice(1)}`]
    if (text) {
      repeatButton.setAttribute('aria-label', text)
      repeatButton.title = text
    }
    setIcon(repeatButton, repeat === 'one' ? 'repeat-one' : 'repeat')
  }

  function cycleRepeat() {
    repeat = REPEAT_MODES[(REPEAT_MODES.indexOf(repeat) + 1) % REPEAT_MODES.length]
    try { win.localStorage?.setItem(REPEAT_KEY, repeat) } catch { /* Private mode. */ }
    syncLoop()
    paint()
  }

  function move(delta) {
    const target = neighbor(delta)
    if (target) start(target)
    else paint()
  }

  function resume() {
    const track = current
    audio.play()?.catch(error => {
      if (track !== current || error.name === 'AbortError') return
      paint()
      const warning = bar.querySelector('[data-player-warning]')
      if (warning) warning.hidden = false
    })
  }

  function paint() {
    const on = Boolean(current && audio && !audio.paused)
    if (playButton) {
      playButton.setAttribute('aria-label', on ? playButton.dataset.pause : playButton.dataset.play)
      setIcon(playButton, on ? 'pause' : 'play')
    }
    if (previous) previous.disabled = !current
    if (next) next.disabled = !neighbor(1)
    paintRepeat()
    list.querySelectorAll('[data-row-play][data-play-url]').forEach((button) => {
      const mine = button === current
      const playing = mine && on
      button.closest('[data-track-row]')?.classList.toggle('is-playing', mine)
      button.setAttribute('aria-pressed', String(playing))
      button.setAttribute('aria-label', playing ? button.dataset.labelPause : button.dataset.labelPlay)
      setIcon(button, playing ? 'pause' : 'play')
    })
    try {
      if (mediaSession) mediaSession.playbackState = on ? 'playing' : 'paused'
    } catch { /* Optional OS controls. */ }
  }

  function start(button) {
    if (!audio || !button?.dataset.playUrl) return
    lastPosition = 0
    audio.loop = repeat === 'one'
    current = button
    try {
      if (win.navigator?.audioSession) win.navigator.audioSession.type = 'playback'
    } catch { /* Native playback also works without Audio Session support. */ }
    // A track saved on the phone plays from there (SIP-0094).
    const trackId = button.dataset.trackId
      || button.closest('[data-track-row]')?.dataset.trackRow
      || button.closest('[data-track-id]')?.dataset.trackId
    const local = offlineSource(trackId, win)
    playingLocal = Boolean(local)
    audio.src = local || button.dataset.playUrl
    if (bar) bar.hidden = false
    if (titleOut) titleOut.textContent = button.dataset.playTitle || ''
    if (artistOut) artistOut.textContent = button.dataset.playArtist || ''
    // Keep the same native element and start immediately, even in a hidden page.
    resume()
    try {
      if (mediaSession && win.MediaMetadata) {
        // CarPlay, Android Auto and the lock screen show this, not file tags.
        const cover = button.dataset.playArtwork
        mediaSession.metadata = new win.MediaMetadata({
          title: button.dataset.playTitle || '',
          artist: button.dataset.playArtist || '',
          album: 'sonarpush',
          artwork: cover ? [{ src: cover, sizes: '640x640', type: 'image/jpeg' }] : [],
        })
      }
    } catch { /* Metadata support varies by browser. */ }
    paint()
  }

  function toggle(button) {
    if (!audio || !button || button.disabled) return
    if (button === current) {
      if (audio.paused) {
        resume()
      } else {
        audio.pause()
      }
      paint()
      return
    }
    start(button)
  }

  list.addEventListener('click', (event) => {
    const button = event.target.closest('[data-row-play]')
    if (button && list.contains(button)) toggle(button)
  }, options)

  const handlers = {
    play: () => { if (current) resume() },
    pause: () => audio.pause(),
    previoustrack: () => back(),
    nexttrack: () => move(1),
  }
  if (iosApp) {
    // Scrubbing back to zero on the lock screen is not a native loop.
    handlers.seekto = ({ seekTime }) => {
      if (!Number.isFinite(seekTime) || !Number.isFinite(audio.duration)) return
      lastPosition = Math.max(0, Math.min(seekTime, audio.duration))
      audio.currentTime = lastPosition
    }
    doc.addEventListener('visibilitychange', () => {
      lastPosition = audio.currentTime
      syncLoop()
    }, options)
  }
  function bindSession(active) {
    if (!mediaSession?.setActionHandler) return
    for (const [action, handler] of Object.entries(handlers)) {
      try { mediaSession.setActionHandler(action, active ? handler : null) } catch { /* Unsupported action. */ }
    }
  }
  // The bottom sheet asks to play a playlist. Building the queue and starting
  // happen inside the same tap, which iPhone requires to allow sound.
  function playQueue(event) {
    const tracks = (event.detail?.tracks || []).filter((track) => track?.audio_url)
    if (!tracks.length) return
    event.preventDefault()
    root.querySelector('[data-sheet-queue]')?.remove()
    const queue = doc.createElement('ol')
    queue.hidden = true
    queue.dataset.playQueue = ''
    queue.dataset.sheetQueue = ''
    for (const track of tracks) {
      const button = doc.createElement('button')
      button.type = 'button'
      button.dataset.playUrl = track.audio_url
      button.dataset.trackId = String(track.id ?? '')
      button.dataset.playTitle = track.title || ''
      button.dataset.playArtist = track.artist || ''
      button.dataset.playArtwork = track.artwork_url || ''
      queue.append(button)
    }
    root.append(queue)
    start(queue.querySelector('button'))
  }
  win.addEventListener?.('sonarpush:play-queue', playQueue, options)
  if (playButton) {
    const seek = bar.querySelector('[data-player-seek]')
    const time = bar.querySelector('[data-player-time]')
    const volume = bar.querySelector('[data-player-volume]')
    function updatePosition() {
      const ready = Number.isFinite(audio.duration) && audio.duration > 0
      seek.disabled = !ready
      seek.max = ready ? audio.duration : 0
      seek.value = audio.currentTime
      const label = clock(audio.currentTime) + ' / ' + clock(audio.duration)
      if (time.textContent !== label) {
        time.textContent = label
        seek.setAttribute('aria-valuetext', label)
      }
    }
    playButton.addEventListener('click', () => toggle(current), options)
    seek.addEventListener('input', () => {
      if (!seek.disabled) audio.currentTime = seek.valueAsNumber
      updatePosition()
    }, options)
    for (const event of ['loadedmetadata', 'durationchange', 'timeupdate', 'emptied']) {
      audio.addEventListener(event, updatePosition, options)
    }
    volume.value = audio.volume
    volume.addEventListener('input', () => { audio.volume = volume.valueAsNumber }, options)
    audio.addEventListener('volumechange', () => { volume.value = audio.volume }, options)
    updatePosition()
    audio.controls = false
  }
  previous?.addEventListener('click', handlers.previoustrack, options)
  next?.addEventListener('click', handlers.nexttrack, options)
  repeatButton?.addEventListener('click', cycleRepeat, options)
  paintRepeat()
  audio.addEventListener('play', () => {
    syncLoop()
    const warning = bar.querySelector('[data-player-warning]')
    if (warning) warning.hidden = true
    paint()
  }, options)
  audio.addEventListener('pause', () => {
    syncLoop()
    if (!audio.ended) paint()
  }, options)
  // Some background players suspend the page before delivering 'ended'.
  // Change source on the same element at the final timeupdate when possible.
  audio.addEventListener('timeupdate', () => {
    if (!doc.hidden || audio.paused || audio.seeking || !Number.isFinite(audio.duration)) return
    if (audio.loop) {
      if (repeat === 'one') return
      // A looping element does not emit ended. Detect its return to the start.
      const position = audio.currentTime
      const edge = Math.min(3, audio.duration / 3)
      const wrapped = lastPosition >= audio.duration - edge && position < edge
      lastPosition = position
      if (wrapped && neighbor(1) !== current) move(1)
      return
    }
    if (audio.duration > 0 && audio.currentTime >= audio.duration && neighbor(1)) {
      advancedAtBoundary = true
      move(1)
    }
  }, options)
  // A local copy that cannot be read falls back to the server.
  audio.addEventListener('error', () => {
    if (!playingLocal || !current?.dataset.playUrl) return
    playingLocal = false
    audio.src = current.dataset.playUrl
    resume()
  }, options)
  audio.addEventListener('ended', () => {
    // A queued event from the previous source must not skip the new one.
    if (!advancedAtBoundary || audio.ended) move(1)
    advancedAtBoundary = false
  }, options)
  bindSession(true)
  const destroyPlayer = () => {
    controller.abort()
    audio.loop = false
    bindSession(false)
  }
  if (collections) return { toggle, destroy: destroyPlayer }

  function focusRow(index) {
    const all = rows()
    if (!all.length) return
    const row = all[Math.max(0, Math.min(all.length - 1, index))]
    row.querySelector('[data-row-link]')?.focus()
  }

  // One row menu open at a time; a click elsewhere or Escape closes it.
  const menus = () => [...list.querySelectorAll('details.row-menu[open]')]
  function placeMenu(menu) {
    const panel = menu.querySelector('.row-menu-panel')
    if (!panel) return
    const { top, bottom } = menu.getBoundingClientRect()
    const above = top - 12
    const below = win.innerHeight - bottom - 12
    const up = below < panel.scrollHeight + 2 && above > below
    menu.classList.toggle('opens-up', up)
    panel.style.maxHeight = Math.max(0, up ? above : below) + 'px'
  }
  const reposition = () => menus().forEach(placeMenu)
  win.addEventListener?.('resize', reposition)
  list.addEventListener('toggle', (event) => {
    const opened = event.target
    if (!opened.matches?.('details.row-menu') || !opened.open) return
    menus().forEach((menu) => { if (menu !== opened) menu.open = false })
    placeMenu(opened)
  }, true)
  function onClick(event) {
    menus().forEach((menu) => { if (!menu.contains(event.target)) menu.open = false })
  }
  doc.addEventListener('click', onClick)

  function onKey(event) {
    if (event.key === 'Escape') {
      const open = menus()
      if (open.length) {
        open.forEach((menu) => { menu.open = false })
        open[0].querySelector('summary')?.focus()
      }
      return
    }
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return
    if (typing(event.target)) return
    if (doc.querySelector('dialog[open]')) return
    const row = event.target?.closest?.('[data-track-row]')
    const all = rows()
    if (event.key === '/') {
      const search = root.querySelector('[data-list-search]')
      if (!search) return
      event.preventDefault()
      search.focus()
      search.select?.()
      return
    }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      if (event.target?.closest?.('details[open]')) return
      event.preventDefault()
      const at = row ? all.indexOf(row) : -1
      focusRow(event.key === 'ArrowDown' ? at + 1 : at < 0 ? all.length - 1 : at - 1)
      return
    }
    if (event.key === ' ' && row) {
      // Buttons and menus already react to Space on their own.
      if (event.target.closest('button, summary')) return
      const button = row.querySelector('[data-row-play]')
      if (!button || button.disabled) return
      event.preventDefault()
      toggle(button)
    }
  }
  doc.addEventListener('keydown', onKey)

  return {
    toggle,
    destroy: () => {
      destroyPlayer()
      win.removeEventListener?.('resize', reposition)
      doc.removeEventListener('keydown', onKey)
      doc.removeEventListener('click', onClick)
    },
  }
}
