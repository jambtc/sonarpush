<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

const dialog = ref(null)
const input = ref(null)
const query = ref('')
const tracks = ref([])
const actions = computed(() => {
  const fixed = [
    { label: 'Nuovo brano', href: '#new', kind: 'Azione' },
    { label: 'Elenco brani', href: '/', kind: 'Navigazione' },
    { label: 'Archivio', href: '/archivio', kind: 'Navigazione' },
  ]
  const needle = query.value.trim().toLocaleLowerCase('it')
  return [...tracks.value, ...fixed].filter((item) => !needle || item.label.toLocaleLowerCase('it').includes(needle)).slice(0, 8)
})

async function open() {
  query.value = ''
  dialog.value?.showModal()
  await nextTick()
  input.value?.focus()
}
function close() { dialog.value?.close() }
function choose(item) {
  close()
  if (item.href === '#new') document.querySelector('[data-new-track]')?.click()
  else window.dispatchEvent(new CustomEvent('sonarpush:navigate', { detail: item.href }))
}
function shortcut(event) {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    open()
  }
}
onMounted(() => {
  const links = document.querySelectorAll('[data-track-row] .track-heading a, #track-switch option')
  tracks.value = [...links].map((element) => ({
    label: element.textContent.trim(),
    href: element.href ? new URL(element.href).pathname : `/brani/${element.value}`,
    kind: 'Brano',
  }))
  document.addEventListener('keydown', shortcut)
})
onBeforeUnmount(() => document.removeEventListener('keydown', shortcut))
</script>

<template>
  <button class="command-trigger" type="button" aria-label="Apri ricerca rapida" @click="open">Cerca <kbd>⌘ K</kbd></button>
  <dialog ref="dialog" class="dialog command-dialog" @cancel="close">
    <section class="command-card">
      <label><span class="sr-only">Cerca brano o azione</span><input ref="input" v-model="query" type="search" placeholder="Cerca brano o azione…"></label>
      <ul v-if="actions.length"><li v-for="item in actions" :key="`${item.href}-${item.label}`"><button type="button" @click="choose(item)"><span>{{ item.label }}</span><small>{{ item.kind }}</small></button></li></ul>
      <p v-else class="empty">Nessun risultato.</p>
    </section>
  </dialog>
</template>
