// Experimental MIDI: reuse private peak endpoint and HTML audio playback.
export function drawStemWaveform(canvas, peaks, position = 0) {
  const context = canvas.getContext('2d')
  if (!context || !peaks?.length) return
  const width = canvas.clientWidth || 900
  const height = canvas.clientHeight || 90
  const ratio = window.devicePixelRatio || 1
  canvas.width = Math.round(width * ratio)
  canvas.height = Math.round(height * ratio)
  context.setTransform(ratio, 0, 0, ratio, 0, 0)
  context.fillStyle = '#111521'
  context.fillRect(0, 0, width, height)
  context.strokeStyle = '#7c83ff'
  context.lineWidth = 1
  context.beginPath()
  const channels = Array.isArray(peaks[0]) ? peaks : [peaks]
  const channelHeight = height / channels.length
  channels.forEach((channel, channelIndex) => {
    const columns = Math.floor(channel.length / 2)
    const middle = channelHeight * (channelIndex + .5)
    for (let index = 0; index < columns; index += 1) {
      const x = index / Math.max(1, columns - 1) * width
      context.moveTo(x, middle + channel[index * 2] * channelHeight / 2 * .95)
      context.lineTo(x, middle + channel[index * 2 + 1] * channelHeight / 2 * .95)
    }
  })
  context.stroke()
  context.strokeStyle = '#35d8e6'
  context.beginPath()
  context.moveTo(position * width, 0)
  context.lineTo(position * width, height)
  context.stroke()
}

export function initMidiStems(root = document) {
  root.querySelectorAll('[data-midi-stem]').forEach(row => {
    const canvas = row.querySelector('[data-stem-waveform]')
    const audio = row.querySelector('[data-midi-audio]')
    const status = row.querySelector('[data-waveform-status]')
    let peaks = null
    let duration = 0
    let pendingSwitch = null
    let loading = false
    const draw = () => drawStemWaveform(canvas, peaks, duration ? audio.currentTime / duration : 0)
    async function loadWaveform() {
      if (loading) return
      loading = true
      try {
        const response = await fetch(canvas.dataset.stemWaveform)
        if (!response.ok) throw new Error('Forma d’onda non disponibile.')
        const data = await response.json()
        peaks = data.data
        duration = data.duration
        draw()
        // No per-stem normalization: a weak or empty stem stays visually weak.
        const peak = peaks.flat().reduce((maximum, value) => Math.max(maximum, Math.abs(value)), 0)
        status.textContent = `Picco ${(peak * 100).toFixed(1)}% · clicca sulla forma d’onda per ascoltare da quel punto`
      } catch (error) { status.textContent = error.message }
    }
    if (window.IntersectionObserver) {
      const observer = new IntersectionObserver(entries => {
        if (entries.some(entry => entry.isIntersecting)) { loadWaveform(); observer.disconnect() }
      })
      observer.observe(canvas)
    } else loadWaveform()
    if (window.ResizeObserver) new ResizeObserver(draw).observe(canvas)
    audio.addEventListener('timeupdate', draw)
    audio.addEventListener('play', () => {
      root.querySelectorAll('[data-midi-audio]').forEach(other => { if (other !== audio) other.pause() })
    })
    canvas.addEventListener('click', event => {
      if (!duration) return
      const rect = canvas.getBoundingClientRect()
      const time = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width)) * duration
      if (audio.readyState >= 1) audio.currentTime = time
      else {
        pendingSwitch = { time, playing: false }
        audio.load()
      }
      draw()
    })
    audio.addEventListener('loadedmetadata', () => {
      if (!pendingSwitch) return
      audio.currentTime = Math.min(pendingSwitch.time, Math.max(0, audio.duration - .01))
      const playing = pendingSwitch.playing
      pendingSwitch = null
      if (playing) audio.play()?.catch(() => {})
      draw()
    })
    row.querySelectorAll('[data-midi-source]').forEach(button => button.addEventListener('click', () => {
      if (button.getAttribute('aria-pressed') === 'true') return
      pendingSwitch = { time: pendingSwitch?.time ?? audio.currentTime, playing: pendingSwitch?.playing ?? !audio.paused }
      audio.pause()
      audio.src = button.dataset.midiSource
      row.querySelectorAll('[data-midi-source]').forEach(other => other.setAttribute('aria-pressed', String(other === button)))
      audio.load()
    }))
  })
}
