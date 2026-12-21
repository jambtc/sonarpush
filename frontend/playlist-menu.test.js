import { readFileSync } from 'node:fs'
import { expect, it, vi } from 'vitest'

it('opens a named dialog, filters and toggles membership without losing the track', async () => {
  document.body.innerHTML = `<script type="application/json" data-playlists>[{"id":18,"title":"Midnight","track_ids":[]},{"id":19,"title":"Studio","track_ids":[46]}]</script>
    <button data-playlist-menu="46" data-playlist-title="Good Morning">Playlists</button>`
  const fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => ({}) })
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  new Function('fetch', readFileSync('app/static/playlist-menu.js', 'utf8'))(fetch)
  const trigger = document.querySelector('[data-playlist-menu]')
  trigger.click()
  const dialog = document.querySelector('dialog')
  expect(dialog.open).toBe(true)
  expect(dialog.querySelector('.playlist-track-name').textContent).toBe('Good Morning')
  const filter = dialog.querySelector('input')
  filter.value = 'mid'
  filter.dispatchEvent(new Event('input'))
  expect(dialog.querySelectorAll('article')).toHaveLength(1)
  dialog.querySelector('article button').click()
  await vi.waitFor(() => expect(dialog.querySelector('article button').textContent).toBe('Rimuovi'))
  expect(fetch).toHaveBeenCalledWith('/api/catalog/collections/18/tracks', expect.objectContaining({ method: 'POST' }))
  dialog.querySelector('article button').click()
  await vi.waitFor(() => expect(dialog.querySelector('article button').textContent).toBe('Aggiungi'))
  expect(fetch).toHaveBeenCalledWith('/api/catalog/collections/18/tracks/46', expect.objectContaining({ method: 'DELETE' }))
  dialog.dispatchEvent(new Event('cancel', { cancelable: true }))
  expect(document.querySelector('dialog')).toBeNull()
  expect(document.activeElement).toBe(trigger)
})
