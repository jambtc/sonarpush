import { createApp } from 'vue'
import TrackActions from './components/TrackActions.vue'
import CommandPalette from './components/CommandPalette.vue'
import AudioWorkbench from './components/AudioWorkbench.vue'
import { initCatalogLayout, initUploadSurfaces } from './catalog-layout.js'
import { initMidiStems } from './midi-stems.js'
import './styles/app.css'

// Barra laterale riducibile: la scelta resta per questo browser, cosi' chi
// lavora stretto non la ripiega a ogni pagina. Se lo spazio locale non e'
// disponibile, la barra parte aperta e il comando funziona lo stesso.
const SIDEBAR_KEY = 'sonarpush:sidebar-compact'
function initSidebarToggle() {
  const shell = document.querySelector('.app-shell')
  const button = document.querySelector('[data-sidebar-toggle]')
  if (!shell || !button) return
  const apply = (compact) => {
    shell.classList.toggle('sidebar-compact', compact)
    button.setAttribute('aria-expanded', String(!compact))
    const label = compact ? 'Espandi la barra laterale' : 'Riduci la barra laterale'
    button.setAttribute('aria-label', label)
    button.setAttribute('title', label)
  }
  let stored = null
  try { stored = window.localStorage.getItem(SIDEBAR_KEY) } catch (_) { stored = null }
  apply(stored === '1')
  button.addEventListener('click', () => {
    const compact = !shell.classList.contains('sidebar-compact')
    apply(compact)
    try { window.localStorage.setItem(SIDEBAR_KEY, compact ? '1' : '0') } catch (_) { /* niente */ }
  })
}
initSidebarToggle()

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

initCatalogLayout(document.querySelector('#homepage'))
initUploadSurfaces()
initMidiStems()
