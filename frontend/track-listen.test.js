import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { initTrackListen } from './track-listen.js'

const queue = [
  { id: 1, title: 'Uno', artist: 'Duo', audio_url: '/a1.mp3', artwork_url: '/api/tracks/1/artwork?thumbnail=1&v=1' },
  { id: 2, title: 'Due', artist: 'Duo', audio_url: '/a2.mp3', artwork_url: null },
  { id: 3, title: 'Tre', artist: 'Duo', audio_url: '/a3.mp3', artwork_url: null },
]

function setup(trackId = 2) {
  document.body.innerHTML = '<audio controls src="/a' + trackId + '.mp3"></audio>'
  const audio = document.querySelector('audio')
  audio.dataset.trackId = String(trackId)
  audio.dataset.listenQueue = JSON.stringify(queue)
  const actions = {}
  const mediaSession = {
    metadata: null,
    playbackState: 'none',
    setActionHandler: vi.fn((action, handler) => { actions[action] = handler }),
  }
  const win = {
    navigator: { mediaSession },
    MediaMetadata: class { constructor(data) { Object.assign(this, data) } },
  }
  const player = initTrackListen(audio, win)
  return { audio, actions, mediaSession, player }
}

beforeEach(() => {
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(() => Promise.resolve())
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {})
})
afterEach(() => vi.restoreAllMocks())

describe('track page player', () => {
  it('takes the lock screen when it starts, with previous and next', () => {
    const { audio, actions, mediaSession } = setup()
    expect(mediaSession.setActionHandler).not.toHaveBeenCalled()
    audio.dispatchEvent(new Event('play'))
    expect(Object.keys(actions)).toEqual(expect.arrayContaining(['play', 'pause', 'previoustrack', 'nexttrack']))
    expect(mediaSession.metadata).toMatchObject({ title: 'Due', artist: 'Duo' })
    expect(mediaSession.playbackState).toBe('playing')
    audio.dispatchEvent(new Event('pause'))
    expect(mediaSession.playbackState).toBe('paused')
  })

  it('moves to the next track of the list on the same element', () => {
    const { audio, actions, mediaSession } = setup()
    audio.dispatchEvent(new Event('play'))
    actions.nexttrack()
    expect(audio.getAttribute('src')).toBe('/a3.mp3')
    expect(mediaSession.metadata.title).toBe('Tre')
    // The last track of the list stays where it is.
    actions.nexttrack()
    expect(audio.getAttribute('src')).toBe('/a3.mp3')
  })

  it('goes back a track near the start, otherwise restarts the track', () => {
    const { audio, actions, mediaSession } = setup()
    audio.dispatchEvent(new Event('play'))
    audio.currentTime = 10
    actions.previoustrack()
    expect(audio.getAttribute('src')).toBe('/a2.mp3')
    expect(audio.currentTime).toBe(0)
    actions.previoustrack()
    expect(audio.getAttribute('src')).toBe('/a1.mp3')
    expect(mediaSession.metadata.artwork[0].src).toBe('/api/tracks/1/artwork?thumbnail=1&v=1')
  })

  it('plays and pauses the page player from the lock screen', () => {
    const { audio, actions } = setup()
    audio.dispatchEvent(new Event('play'))
    actions.pause()
    expect(HTMLMediaElement.prototype.pause).toHaveBeenCalled()
    actions.play()
    expect(HTMLMediaElement.prototype.play).toHaveBeenCalled()
  })

  it('ignores a broken queue', () => {
    document.body.innerHTML = '<audio data-track-id="2" data-listen-queue="{oops"></audio>'
    const player = initTrackListen(document.querySelector('audio'), { navigator: {} })
    expect(player.current()).toBeNull()
    player.forward()
    expect(document.querySelector('audio').getAttribute('src')).toBeNull()
  })
})
