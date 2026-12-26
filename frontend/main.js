import { createApp } from 'vue'
import TrackActions from './components/TrackActions.vue'
import AudioWorkbench from './components/AudioWorkbench.vue'
import { initUploadSurfaces } from './catalog-layout.js'
import { initTrackRows } from './track-rows.js'
import { initTrackListen } from './track-listen.js'
import { initMidiStems } from './midi-stems.js'
import { initMobileNav } from './mobile-nav.js'
import { initLogin } from './login.js'
import { initLogoutCleanup, initOffline, initSavedSource } from './offline.js'
import { initSavedTracks } from './saved-tracks.js'
import './styles/app.css'

window.addEventListener('sonarpush:navigate', (event) => {
  window.location.assign(event.detail)
})

const mounts = {
  'track-actions': TrackActions,
  'audio-workbench': AudioWorkbench,
}

document.querySelectorAll('[data-vue-island]').forEach((element) => {
  const component = mounts[element.dataset.vueIsland]
  if (!component) return
  const props = element.dataset.props ? JSON.parse(element.dataset.props) : {}
  createApp(component, props).mount(element)
})

initTrackRows(document.querySelector('#homepage, #collections-workspace'))
initMobileNav()
initLogin()
initOffline()
initLogoutCleanup()
initSavedSource()
initTrackListen(document.querySelector('audio[data-listen-queue]'))
initSavedTracks(document.querySelector('#saved-tracks'))
initUploadSurfaces()
initMidiStems()
