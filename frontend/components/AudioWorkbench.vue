<script setup>
import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import antihissWorkletUrl from '../audio/antihiss-worklet.js?worker&url'

const props = defineProps({
  csrf: { type: String, required: true },
  trackId: { type: Number, required: true },
  studio: { type: Object, required: true },
  bands: { type: Array, default: () => [] },
  enabled: { type: Boolean, default: false },
  presets: { type: Array, default: () => [] },
  title: { type: String, default: '' },
})

// Parte dalla prop e puo' essere aggiornato senza ricaricare la pagina.
// Le regolazioni salvate dall'autore (SIP-0050): nessuna scritta dal codice.
const presets = ref([...props.presets])
const presetName = ref('')
const chosenPreset = ref('')
const studioNow = ref(props.studio)
const studio = computed(() => studioNow.value)
const originalAudio = ref(null)
const masteredAudio = ref(null)
const waveformCanvas = ref(null)
const spectrumCanvas = ref(null)
const mode = ref('original')
const gains = reactive(Object.fromEntries(props.bands.map((band) => [band.key, 0])))
const status = ref('In ascolto: originale')
const busy = ref(false)
const masterProgress = ref(0)
const denoise = ref(false)
const denoiseBusy = ref(false)
// Spettro e forma d'onda live passano il suono dentro Web Audio, e un
// elemento audio agganciato a Web Audio non si sgancia piu'. Su iPhone il
// contesto Web Audio si sospende a schermo spento, quindi l'ascolto si
// fermava anche quando si stava solo ascoltando. L'aggancio ora avviene solo
// quando serve davvero: visualizzatori accesi, EQ live o antifruscio.
const liveVisuals = ref(false)
let denoiseNode
let masteredSource
let originalSource
let highpass
let context
let dryGain
let wetGain
let filters = []
let originalAnalyser
let masteredAnalyser
let animationFrame
let pollTimer

const masteredLabel = computed(() => ({
  normalize: 'Normalizzata', remaster_24bit: '24 bit', mastering: 'Masterizzata', eq_master: 'Master equalizzato',
})[studio.value.mastered_kind] || 'Masterizzata')
// Cosa sta suonando, sempre scritto e non solo come messaggio di passaggio
// (SIP-0043): durante la riproduzione il contesto si perde subito.
const nowPlaying = computed(() => {
  if (mode.value === 'mastered' && studio.value.mastered) {
    return {
      name: masteredLabel.value,
      version: studio.value.mastered.version,
      lufs: lufs(studio.value.mastered),
      origin: `da v${studio.value.original.version}`,
    }
  }
  if (mode.value === 'live') {
    return {
      name: 'Equalizzatore live',
      version: studio.value.original.version,
      lufs: 'non normalizzato',
      origin: "anteprima, non e' il file finale",
    }
  }
  return {
    name: 'Originale',
    version: studio.value.original.version,
    lufs: lufs(studio.value.original),
    origin: 'file di partenza',
  }
})

const eqCurvePoints = computed(() => props.bands.map((band, index) => {
  const x = props.bands.length > 1 ? 4 + (index * 92 / (props.bands.length - 1)) : 50
  const y = 20 - (Number(gains[band.key]) * 1.35)
  return `${x},${y}`
}).join(' '))

function mediaUrl(media) { return `/api/catalog/media/${media.id}/preview` }
function lufs(media) { return media?.loudness ? `${media.loudness.integrated_lufs.toFixed(2)} LUFS` : 'LUFS da analizzare' }
function ensureContext() {
  if (context) return context
  const AudioContext = window.AudioContext || window.webkitAudioContext
  if (!AudioContext) throw new Error('Equalizzatore live non supportato da questo browser.')
  context = new AudioContext()
  return context
}

// Solo l'originale: e' l'unico che passa per l'equalizzatore. Il master
// prodotto e' un file finito e resta un elemento audio semplice, che il
// telefono continua a suonare a schermo spento.
async function setupOriginal() {
  if (originalSource || !originalAudio.value) return
  ensureContext()
  const source = context.createMediaElementSource(originalAudio.value)
  originalSource = source
  dryGain = context.createGain()
  wetGain = context.createGain()
  originalAnalyser = context.createAnalyser()
  originalAnalyser.fftSize = 2048
  originalAnalyser.smoothingTimeConstant = 0.78
  originalAnalyser.minDecibels = -90
  originalAnalyser.maxDecibels = -10
  highpass = context.createBiquadFilter()
  highpass.type = 'highpass'
  highpass.frequency.value = 30
  source.connect(dryGain).connect(originalAnalyser)
  source.connect(highpass)
  let previous = highpass
  filters = props.bands.map((band) => {
    const filter = context.createBiquadFilter()
    filter.type = band.kind === 'shelf_low' ? 'lowshelf' : band.kind === 'shelf_high' ? 'highshelf' : 'peaking'
    filter.frequency.value = band.frequency
    if (filter.type === 'peaking') filter.Q.value = 1.4
    filter.gain.value = gains[band.key]
    previous.connect(filter)
    previous = filter
    return filter
  })
  previous.connect(wetGain).connect(originalAnalyser)
  originalAnalyser.connect(context.destination)
  setMix(mode.value === 'live')
}

// Il master si aggancia solo per i visualizzatori: e' l'unico motivo per farlo.
async function setupMastered() {
  if (masteredSource || !masteredAudio.value) return
  ensureContext()
  masteredSource = context.createMediaElementSource(masteredAudio.value)
  masteredAnalyser = context.createAnalyser()
  masteredAnalyser.fftSize = 2048
  masteredAnalyser.smoothingTimeConstant = 0.78
  masteredAnalyser.minDecibels = -90
  masteredAnalyser.maxDecibels = -10
  masteredSource.connect(masteredAnalyser).connect(context.destination)
}

function currentPlayer() {
  return mode.value === 'mastered' ? masteredAudio.value : originalAudio.value
}

function captured(player) {
  return (player === originalAudio.value && Boolean(originalSource))
    || (player === masteredAudio.value && Boolean(masteredSource))
}

async function toggleDenoise(event) {
  const checked = event.target.checked
  denoiseBusy.value = true
  try {
    if (checked) {
      await setupOriginal()
      if (!context?.audioWorklet || !window.AudioWorkletNode) {
        throw new Error('Antifruscio live non disponibile: usa un browser aggiornato su HTTPS o localhost.')
      }
      await context.resume()
      if (!denoiseNode) {
        await context.audioWorklet.addModule(antihissWorkletUrl)
        const node = new AudioWorkletNode(context, 'sonarpush-antihiss')
        node.onprocessorerror = () => {
          originalSource.disconnect(node)
          node.disconnect()
          originalSource.connect(highpass)
          denoiseNode = undefined
          denoise.value = false
          status.value = 'Antifruscio interrotto: disattivato anche per il master.'
        }
        originalSource.disconnect(highpass)
        originalSource.connect(node).connect(highpass)
        denoiseNode = node
      }
    }
    denoiseNode?.port.postMessage({ enabled: checked })
    denoise.value = checked
    await choose('live')
    status.value = checked ? 'EQ live · antifruscio leggero attivo' : 'EQ live · antifruscio disattivato'
  } catch (error) {
    denoise.value = false
    status.value = error.message || 'Antifruscio non disponibile.'
  } finally {
    denoiseBusy.value = false
    event.target.checked = denoise.value
  }
}

function resetDenoiseStream() {
  denoiseNode?.port.postMessage({ reset: true, enabled: denoise.value })
}

function prepareCanvas(canvas) {
  if (!canvas) return null
  const width = Math.max(280, Math.floor(canvas.getBoundingClientRect().width || 900))
  const height = Number(canvas.dataset.height)
  const ratio = Math.min(window.devicePixelRatio || 1, 2)
  if (canvas.width !== width * ratio || canvas.height !== height * ratio) {
    canvas.width = width * ratio
    canvas.height = height * ratio
  }
  const drawing = canvas.getContext('2d')
  if (!drawing) return null
  drawing.setTransform(ratio, 0, 0, ratio, 0, 0)
  drawing.clearRect(0, 0, width, height)
  drawing.fillStyle = '#090b10'
  drawing.fillRect(0, 0, width, height)
  return { drawing, width, height }
}

function drawWaveform(analyser) {
  const target = prepareCanvas(waveformCanvas.value)
  if (!target || !analyser) return
  const values = new Uint8Array(analyser.fftSize)
  analyser.getByteTimeDomainData(values)
  target.drawing.beginPath()
  target.drawing.strokeStyle = '#35d8e6'
  target.drawing.lineWidth = 1.6
  values.forEach((value, index) => {
    const x = index * target.width / (values.length - 1)
    const y = value / 255 * target.height
    if (index === 0) target.drawing.moveTo(x, y)
    else target.drawing.lineTo(x, y)
  })
  target.drawing.stroke()
}

function drawSpectrum(analyser) {
  const target = prepareCanvas(spectrumCanvas.value)
  if (!target || !analyser) return
  const values = new Uint8Array(analyser.frequencyBinCount)
  analyser.getByteFrequencyData(values)
  const bars = Math.min(72, Math.floor(target.width / 7))
  const gap = 2
  const barWidth = target.width / bars - gap
  const minFrequency = 60
  const maxFrequency = Math.min(16000, context.sampleRate / 2)
  const gradient = target.drawing.createLinearGradient(0, target.height, 0, 0)
  gradient.addColorStop(0, '#6366f1')
  gradient.addColorStop(1, '#35d8e6')
  target.drawing.fillStyle = gradient
  for (let index = 0; index < bars; index += 1) {
    const frequency = minFrequency * (maxFrequency / minFrequency) ** (index / (bars - 1))
    const bin = Math.min(values.length - 1, Math.round(frequency / (context.sampleRate / 2) * values.length))
    const height = values[bin] / 255 * target.height
    target.drawing.fillRect(index * (barWidth + gap), target.height - height, barWidth, height)
  }
}

function drawVisuals() {
  if (animationFrame) window.cancelAnimationFrame(animationFrame)
  animationFrame = undefined
  const analyser = mode.value === 'mastered' ? masteredAnalyser : originalAnalyser
  drawWaveform(analyser)
  drawSpectrum(analyser)
  const player = mode.value === 'mastered' ? masteredAudio.value : originalAudio.value
  if (player && !player.paused && !player.ended) {
    animationFrame = window.requestAnimationFrame(drawVisuals)
  }
}

async function attachVisuals() {
  if (mode.value === 'mastered') await setupMastered()
  else await setupOriginal()
  await context.resume()
  if (animationFrame) window.cancelAnimationFrame(animationFrame)
  drawVisuals()
}

// Titolo e versione sulla schermata di blocco, con play e pausa da li'.
function updateSession(playing) {
  const session = navigator.mediaSession
  if (!session) return
  try {
    if (window.MediaMetadata) {
      session.metadata = new window.MediaMetadata({
        title: props.title || nowPlaying.value.name,
        artist: `${nowPlaying.value.name} · v${nowPlaying.value.version}`,
      })
    }
    session.playbackState = playing ? 'playing' : 'paused'
  } catch (_) { /* schermata di blocco non disponibile: l'ascolto non cambia */ }
}

async function onPlay(event) {
  updateSession(true)
  try {
    // Un elemento gia' agganciato suona solo se il contesto e' attivo: dopo
    // lo schermo spento iOS lo lascia sospeso, e senza ripresa sarebbe muto.
    if (captured(event.target)) await context.resume()
    if (liveVisuals.value) await attachVisuals()
  } catch (error) { status.value = error.message || 'Visualizzatore audio non disponibile.' }
}

function onPause() {
  updateSession(false)
  if (liveVisuals.value) drawVisuals()
}

async function toggleVisuals(event) {
  liveVisuals.value = event.target.checked
  if (!liveVisuals.value) {
    if (animationFrame) window.cancelAnimationFrame(animationFrame)
    animationFrame = undefined
    return
  }
  try {
    await attachVisuals()
  } catch (error) {
    liveVisuals.value = false
    event.target.checked = false
    status.value = error.message || 'Visualizzatore audio non disponibile.'
  }
}

function bindSessionActions() {
  const session = navigator.mediaSession
  if (!session?.setActionHandler) return
  const actions = {
    play: () => currentPlayer()?.play(),
    pause: () => currentPlayer()?.pause(),
  }
  Object.entries(actions).forEach(([action, handler]) => {
    try { session.setActionHandler(action, handler) } catch (_) { /* azione non supportata */ }
  })
}
bindSessionActions()

function setMix(wet) {
  if (!dryGain || !wetGain) return
  dryGain.gain.value = wet ? 0 : 1
  wetGain.gain.value = wet ? 1 : 0
}

async function switchElement(from, to) {
  if (!from || !to) return
  to.volume = from.volume
  to.muted = from.muted
  to.playbackRate = from.playbackRate
  if (to.readyState < 1) await new Promise((resolve, reject) => {
    to.addEventListener('loadedmetadata', resolve, { once: true })
    to.addEventListener('error', reject, { once: true })
    to.load()
  })
  const position = Number.isFinite(from.currentTime) ? from.currentTime : 0
  to.currentTime = Math.min(position, Number.isFinite(to.duration) ? to.duration : position)
  const wasPlaying = !from.paused && !from.ended
  if (wasPlaying) await to.play()
  from.pause()
}

async function choose(nextMode) {
  try {
    if (nextMode === 'mastered' && masteredAudio.value) {
      await switchElement(originalAudio.value, masteredAudio.value)
    } else {
      if (mode.value === 'mastered') await switchElement(masteredAudio.value, originalAudio.value)
      if (nextMode === 'live') {
        await setupOriginal()
        await context.resume()
      }
      setMix(nextMode === 'live')
    }
    mode.value = nextMode
    status.value = `In ascolto: ${nextMode === 'live' ? 'EQ live' : nextMode === 'mastered' ? masteredLabel.value : 'originale'}`
    if (liveVisuals.value) await attachVisuals()
  } catch (error) { status.value = error.message || 'Cambio ascolto non riuscito.' }
}

function resetBands() {
  props.bands.forEach((band, index) => {
    gains[band.key] = 0
    if (filters[index]) filters[index].gain.value = 0
  })
}

async function changeGain(index, band, value) {
  gains[band.key] = Number(value)
  await choose('live')
  if (filters[index]) filters[index].gain.value = gains[band.key]
}

async function api(url, body, method = 'POST') {
  const response = await fetch(url, { method, headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': props.csrf }, body: body === undefined ? undefined : JSON.stringify(body) })
  const data = await response.json()
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Operazione non riuscita.')
  return data
}

async function saveMaster() {
  busy.value = true
  try {
    const job = await api(`/api/catalog/media/${studio.value.original.id}/eq-master`, { gains: { ...gains }, denoise: denoise.value })
    status.value = 'Master in elaborazione. La versione originale resta invariata.'
    masterProgress.value = 10
    pollMaster(job.id)
  } catch (error) { status.value = error.message } finally { busy.value = false }
}

function applyPreset(id) {
  // I cursori si spostano subito e la pagina non si ricarica: contiene la
  // regolazione in corso, che finche' non e' salvata e' l'unica copia.
  const preset = presets.value.find((row) => String(row.id) === String(id))
  if (!preset) return
  // Tutte e dieci insieme, poi un solo passaggio all'ascolto equalizzato:
  // dieci passaggi separati interromperebbero la riproduzione in corso.
  props.bands.forEach((band, index) => {
    gains[band.key] = Number(preset.gains?.[band.key] ?? 0)
    if (filters[index]) filters[index].gain.value = gains[band.key]
  })
  choose('live')
  status.value = `Regolazione «${preset.name}» applicata.`
}

async function savePreset() {
  const name = presetName.value.trim()
  if (!name) { status.value = 'Il preset ha bisogno di un nome.'; return }
  const existing = presets.value.find((row) => row.name === name)
  if (existing) {
    const question = `Esiste gia' una regolazione «${name}». Sovrascriverla?`
    const agreed = window.sonarpushConfirm ? await window.sonarpushConfirm(question) : window.confirm(question)
    if (!agreed) return
  }
  busy.value = true
  try {
    const saved = await api('/api/catalog/eq-presets', { name, gains: { ...gains } })
    const at = presets.value.findIndex((row) => row.id === saved.id)
    if (at >= 0) presets.value.splice(at, 1, saved)
    else presets.value.push(saved)
    presets.value.sort((a, b) => a.name.localeCompare(b.name))
    chosenPreset.value = String(saved.id)
    presetName.value = saved.name
    status.value = `Regolazione «${saved.name}» salvata.`
  } catch (error) { status.value = error.message } finally { busy.value = false }
}

async function activateMaster() {
  // Il master equalizzato nasce come versione in piu': diventa quello
  // consegnato solo se lo chiedi, da qui invece che dall'elenco dei file.
  const question = 'Usare questa versione master per nuovi video e pacchetti di distribuzione? I pacchetti già approvati restano invariati.'
  const agreed = window.sonarpushConfirm ? await window.sonarpushConfirm(question) : window.confirm(question)
  if (!agreed) return
  busy.value = true
  try {
    await api(`/api/catalog/media/${studio.value.mastered.id}/select-master`, { confirm: true })
    status.value = 'Master attivo. Ricarico la scheda.'
    window.location.reload()
  } catch (error) { status.value = error.message } finally { busy.value = false }
}

async function pollMaster(jobId) {
  if (document.hidden) {
    pollTimer = window.setTimeout(() => pollMaster(jobId), 5000)
    return
  }
  try {
    const response = await fetch(`/api/catalog/tracks/${props.trackId}`)
    const data = await response.json()
    const job = data.jobs.find((item) => item.id === jobId)
    if (!job || !['queued', 'running', 'cancel_requested'].includes(job.state)) {
      masterProgress.value = 100
      if (job?.state === 'succeeded' && data.audio_studio?.mastered) {
        // Il master nuovo entra nel riproduttore da solo: chiedere di
        // ricaricare butterebbe le posizioni dei cursori, che sono il lavoro
        // appena fatto (SIP-0048).
        studioNow.value = data.audio_studio
        status.value = 'Master pronto: è nel riproduttore qui sopra.'
      } else {
        status.value = job?.error || 'Elaborazione terminata.'
      }
      return
    }
    masterProgress.value = job.state === 'running' ? 65 : 25
    status.value = job.phase || 'Master in elaborazione…'
  } catch (_) { status.value = 'Master in elaborazione…' }
  pollTimer = window.setTimeout(() => pollMaster(jobId), 2000)
}

onBeforeUnmount(() => {
  const session = navigator.mediaSession
  if (session?.setActionHandler) {
    ['play', 'pause'].forEach((action) => {
      try { session.setActionHandler(action, null) } catch (_) { /* non supportata */ }
    })
  }
  if (animationFrame) window.cancelAnimationFrame(animationFrame)
  denoiseNode?.disconnect()
  context?.close()
  if (pollTimer) window.clearTimeout(pollTimer)
})
</script>

<template>
  <article class="audio-workbench">

    <header class="audio-workbench-head"><div><p class="eyebrow">Studio audio</p><h3>Originale ed equalizzatore live</h3><p>Regola mentre ascolti. Il file originale non viene modificato.</p></div><div class="lufs-chip"><small>Originale</small><strong>{{ lufs(studio.original) }}</strong></div></header>
    <section v-if="enabled" class="live-eq" aria-labelledby="live-eq-title">
      <div class="live-eq-toolbar"><button type="button" class="ghost" @click="choose('original')">Ascolta originale</button><button type="button" class="ghost" @click="resetBands">Riporta a zero</button></div>
      <div class="eq-curve" aria-label="Curva di equalizzazione impostata"><span>Curva EQ</span><svg viewBox="0 0 100 40" preserveAspectRatio="none" role="img" aria-label="Guadagno delle dieci bande da meno dodici a più dodici decibel"><line x1="0" y1="20" x2="100" y2="20"/><polyline :points="eqCurvePoints"/></svg></div>
      <div class="eq-rack">
        <div class="eq-scale" aria-hidden="true"><span>+12</span><span>+6</span><span>0</span><span>&minus;6</span><span>&minus;12</span></div>
        <div id="live-eq-title" class="eq-bands">
          <label v-for="(band, index) in bands" :key="band.key" class="eq-band" :class="{ 'eq-band-moved': Number(gains[band.key]) !== 0 }"><output>{{ Number(gains[band.key]).toFixed(1) }}</output><input :value="gains[band.key]" type="range" min="-12" max="12" step="0.5" orient="vertical" :aria-label="band.label" @input="changeGain(index, band, $event.target.value)"><span>{{ band.label }}</span></label>
        </div>
      </div>
      <label class="antihiss-toggle"><input type="checkbox" :checked="denoise" :disabled="denoiseBusy" @change="toggleDenoise($event)"><span>Antifruscio live · leggero</span></label>
      <p class="sub">Se attivo, riduce il fruscio anche nel master generato.</p>
      <div class="eq-presets">
        <label><span>Le mie regolazioni</span>
          <select v-model="chosenPreset" :disabled="!presets.length" @change="applyPreset(chosenPreset)">
            <option value="">{{ presets.length ? 'Scegli una regolazione…' : 'Nessuna salvata' }}</option>
            <option v-for="preset in presets" :key="preset.id" :value="String(preset.id)">{{ preset.name }}</option>
          </select>
        </label>
        <label><span>Salva questa con il nome</span>
          <input v-model="presetName" maxlength="80" placeholder="Es. il mio scuro" @keydown.enter.prevent="savePreset">
        </label>
        <button type="button" class="ghost" :disabled="busy" @click="savePreset">Salva</button>
      </div>
      <p class="sub">Anteprima Web Audio immediata: fa sentire solo l'equalizzazione. Il file finale viene renderizzato con FFmpeg e normalizzato al profilo configurato, quindi non suona identico a questa anteprima.</p>
    </section>
    <dl v-if="studio.original.loudness" class="audio-metrics"><div><dt>Integrato</dt><dd>{{ studio.original.loudness.integrated_lufs.toFixed(2) }} LUFS</dd></div><div><dt>True peak</dt><dd>{{ studio.original.loudness.true_peak_dbtp.toFixed(2) }} dBTP</dd></div><div><dt>LRA</dt><dd>{{ studio.original.loudness.lra_lu.toFixed(2) }} LU</dd></div><div><dt>Target</dt><dd>{{ studio.original.loudness.target_lufs }} LUFS</dd></div></dl>
    <p v-else class="notice">Analisi LUFS non ancora disponibile per l'originale.</p>
    <p class="now-playing" role="status" aria-live="polite"><span class="now-playing-dot" aria-hidden="true"></span><strong>{{ nowPlaying.name }}</strong><span>v{{ nowPlaying.version }}</span><span>{{ nowPlaying.lufs }}</span><span class="now-playing-origin">{{ nowPlaying.origin }}</span></p>
    <div class="ab-choices" role="group" aria-label="Versione da ascoltare">
      <button type="button" class="ab-choice" :class="{ active: mode === 'original' }" :aria-pressed="mode === 'original'" @click="choose('original')">Originale · v{{ studio.original.version }}</button>
      <button v-if="enabled" type="button" class="ab-choice" :class="{ active: mode === 'live' }" :aria-pressed="mode === 'live'" @click="choose('live')">EQ live</button>
      <button v-if="studio.mastered" type="button" class="ab-choice" :class="{ active: mode === 'mastered' }" :aria-pressed="mode === 'mastered'" @click="choose('mastered')">{{ masteredLabel }} · v{{ studio.mastered.version }} · {{ lufs(studio.mastered) }}</button>
    </div>
    <audio ref="originalAudio" controls preload="metadata" :src="mediaUrl(studio.original)" :hidden="mode === 'mastered'" @play="onPlay" @pause="onPause" @seeking="resetDenoiseStream">Il browser non supporta l'ascolto audio.</audio>
    <audio v-if="studio.mastered" ref="masteredAudio" controls preload="metadata" :src="mediaUrl(studio.mastered)" :hidden="mode !== 'mastered'" @play="onPlay" @pause="onPause">Il browser non supporta l'ascolto audio.</audio>
    <label class="antihiss-toggle live-visuals-toggle"><input type="checkbox" :checked="liveVisuals" @change="toggleVisuals($event)"><span>Spettro e forma d'onda live</span></label>
    <p class="sub">Spettro live, EQ live e antifruscio fanno passare l'ascolto dentro la pagina: a schermo spento si ferma, fino al ricaricamento. Il master creato suona anche a schermo spento, se lo spettro live è spento.</p>
    <section v-show="liveVisuals" class="audio-visualizer" aria-label="Analisi visuale del segnale in ascolto">
      <div><span>Forma d'onda live</span><canvas ref="waveformCanvas" data-height="76" width="900" height="76">Forma d'onda del segnale audio.</canvas></div>
      <div><span>Spettro live</span><canvas ref="spectrumCanvas" data-height="112" width="900" height="112">Spettro delle frequenze audio.</canvas><div class="spectrum-scale" aria-hidden="true"><span>60 Hz</span><span>250 Hz</span><span>1 kHz</span><span>4 kHz</span><span>16 kHz</span></div></div>
    </section>
    <p class="audio-status" role="status" aria-live="polite">{{ status }}</p>
    <div v-if="masterProgress" class="stem-progress" role="progressbar" aria-label="Avanzamento creazione master" :aria-valuenow="masterProgress" aria-valuemin="0" aria-valuemax="100"><span :style="{ '--progress': `${masterProgress}%` }"></span><strong>{{ masterProgress }}%</strong></div>
    <div class="audio-actions">
      <button v-if="enabled" type="button" class="button button-primary" :disabled="busy || denoiseBusy" @click="saveMaster">{{ busy ? 'Attendi…' : 'Crea master da questa EQ' }}</button>
      <a class="button button-ghost" :href="`/api/catalog/media/${studio.original.id}/download`" :download="studio.original.download_filename">Scarica originale</a>
      <a v-if="studio.mastered" class="button button-ghost" :href="`/api/catalog/media/${studio.mastered.id}/download`" :download="studio.mastered.download_filename">Scarica master</a>
      <button v-if="studio.mastered && !studio.mastered.selected_master" type="button" class="button" :disabled="busy" @click="activateMaster">Rendi attivo per la consegna</button>
      <span v-else-if="studio.mastered" class="state state-accepted">Attivo per la consegna</span>
    </div>
  </article>
</template>
