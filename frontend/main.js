import { createApp } from 'vue'
import TrackActions from './components/TrackActions.vue'
import CommandPalette from './components/CommandPalette.vue'
import AudioWorkbench from './components/AudioWorkbench.vue'
import { initUploadSurfaces } from './catalog-layout.js'
import { initTrackRows } from './track-rows.js'
import { initMidiStems } from './midi-stems.js'
import './styles/app.css'

window.addEventListener('sonarpush:navigate', (event) => {
  window.location.assign(event.detail)
})

const mounts = {
  'track-actions': TrackActions,
  'command-palette': CommandPalette,
  'audio-workbench': AudioWorkbench,
}

document.querySelectorAll('[data-vue-island]').forEach((element) => {
  const component = mounts[element.dataset.vueIsland]
  if (!component) return
  const props = element.dataset.props ? JSON.parse(element.dataset.props) : {}
  createApp(component, props).mount(element)
})

initTrackRows(document.querySelector('#homepage, #collections-workspace'))
initUploadSurfaces()
initMidiStems()
