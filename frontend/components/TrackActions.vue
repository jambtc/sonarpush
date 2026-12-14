<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'

const props = defineProps({
  csrf: { type: String, required: true },
})

const dialog = ref(null)
const mode = ref('create')
const busy = ref(false)
const title = ref('')
const reason = ref('')
const trackId = ref(null)
const updatedAt = ref('')
const error = ref('')

function open(nextMode, trigger) {
  mode.value = nextMode
  trackId.value = trigger?.dataset.conclude || trigger?.dataset.reopen || trigger?.dataset.deleteTrack || null
  updatedAt.value = trigger?.dataset.updatedAt || ''
  title.value = ''
  reason.value = ''
  error.value = ''
  dialog.value?.showModal()
}

function close() {
  if (!busy.value) dialog.value?.close()
}

function onDocumentClick(event) {
  const trigger = event.target.closest('[data-new-track], [data-conclude], [data-reopen], [data-delete-track]')
  if (!trigger) return
  if (trigger.matches('[data-new-track]')) open('create', trigger)
  else if (trigger.matches('[data-conclude]')) open('conclude', trigger)
  else if (trigger.matches('[data-reopen]')) open('reopen', trigger)
  else {
    title.value = trigger.dataset.trackTitle || ''
    open('delete', trigger)
    title.value = trigger.dataset.trackTitle || ''
  }
}

async function request(url, body, method = 'POST') {
  const response = await fetch(url, {
    method,
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': props.csrf },
    body: JSON.stringify(body),
  })
  const data = await response.json()
  if (!response.ok) {
    throw new Error(typeof data.detail === 'string' ? data.detail : 'Operazione non riuscita.')
  }
  return data
}

async function submit() {
  busy.value = true
  error.value = ''
  try {
    if (mode.value === 'create') {
      const cleanTitle = title.value.trim()
      if (!cleanTitle) throw new Error('Inserisci titolo del brano.')
      const track = await request('/api/tracks', { title: cleanTitle })
      window.dispatchEvent(new CustomEvent('sonarpush:navigate', {
        detail: `/brani/${track.id}`,
      }))
      return
    }
    if (mode.value === 'conclude') {
      await request(`/api/tracks/${trackId.value}/conclude`, {
        reason: reason.value.trim(),
        expected_updated_at: updatedAt.value,
      })
    } else if (mode.value === 'reopen') {
      await request(`/api/tracks/${trackId.value}/reopen`, {
        expected_updated_at: updatedAt.value,
      })
    } else await request(`/api/tracks/${trackId.value}`, {
      expected_updated_at: updatedAt.value,
    }, 'DELETE')
    window.location.reload()
  } catch (problem) {
    error.value = problem.message
    busy.value = false
  }
}

onMounted(() => document.addEventListener('click', onDocumentClick))
onBeforeUnmount(() => document.removeEventListener('click', onDocumentClick))
</script>

<template>
  <dialog ref="dialog" class="dialog" @cancel.prevent="close">
    <form class="dialog-card" method="dialog" @submit.prevent="submit">
      <div class="dialog-head">
        <div>
          <p class="eyebrow">{{ mode === 'create' ? 'Nuovo progetto' : mode === 'delete' ? 'Eliminazione definitiva' : 'Stato lavorazione' }}</p>
          <h2 v-if="mode === 'create'">Crea nuovo brano</h2>
          <h2 v-else-if="mode === 'conclude'">Concludi lavorazione</h2>
          <h2 v-else-if="mode === 'reopen'">Riapri lavorazione</h2>
          <h2 v-else>Elimina brano</h2>
        </div>
        <button type="button" class="icon-button" aria-label="Chiudi" :disabled="busy" @click="close">×</button>
      </div>

      <label v-if="mode === 'create'" class="field">
        <span>Titolo brano</span>
        <input v-model="title" name="title" maxlength="255" autocomplete="off" autofocus>
      </label>
      <label v-else-if="mode === 'conclude'" class="field">
        <span>Nota facoltativa</span>
        <textarea v-model="reason" maxlength="1000" rows="3" placeholder="Perché questa lavorazione è conclusa?"></textarea>
      </label>
      <p v-else-if="mode === 'reopen'">Il brano tornerà fra lavorazioni aperte.</p>
      <p v-else>Eliminazione irreversibile: spariranno brano, documenti, audio, immagini, video, testi e dati collegati.</p>

      <p v-if="error" class="alert alert-danger" role="alert">{{ error }}</p>
      <div class="dialog-actions">
        <button type="button" class="button button-ghost" :disabled="busy" @click="close">Annulla</button>
        <button type="submit" class="button" :class="mode === 'delete' ? 'danger' : 'button-primary'" :disabled="busy">
          {{ busy ? 'Attendi…' : mode === 'create' ? 'Crea brano' : mode === 'conclude' ? 'Concludi' : mode === 'reopen' ? 'Riapri' : 'Elimina definitivamente' }}
        </button>
      </div>
    </form>
  </dialog>
</template>
